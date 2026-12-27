"""端到端灰度的编排与判断：用一个照规格写的小模型冒充整套服务。规格里的行为要能走完全程，故意弄坏一处就要停在对应的那一步。"""
from collections import Counter
import contextlib
import functools
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'e2e'))
import canary
import common
import deploy
from common import SERVICES, StepFailed, Workdir, wait_until
from net import Reply


def answered(status, document=None):
    return Reply(status, {}, json.dumps(document or {}).encode())


class Fleet:
    """整套服务的小模型：规则、灰度实例在不在、标记传不传、消息归谁。flaws 里点到的那几处故意做错。"""

    def __init__(self, *flaws):
        self.flaws, self.events = set(flaws), []
        self.running, self.services, self.users, self.percent = set(), (), (), 0
        self.accounts, self.received, self.waiting = {}, Counter(), []
        self.normal, self.lanes, self.failed_once = dict.fromkeys(SERVICES, '第一个'), [], False

    # ---------- 与真实部署相同的几个动作 ----------

    def rules(self, services=(), users=(), percent=0):
        self.events.append(('规则', tuple(services), len(users), percent))
        if 'rules-need-a-restart' not in self.flaws or not self.services:
            self.services, self.users, self.percent = tuple(services), tuple(users), percent

    def start(self, *services):
        self.events.append(('起', *services))
        self.running |= set(services)
        if 'replaces-a-normal-instance' in self.flaws:
            self.normal['rag'] = '第二个'
        if 'message' in services:
            arrived, self.waiting = self.waiting, []
            self.received.update(arrived * (2 if 'delivers-twice' in self.flaws else 1))

    def stop(self, service):
        self.events.append(('停', service))
        self.running.discard(service)

    def remove(self):
        self.events.append(('收回',))
        self.running.clear()

    def letters(self, user_id):
        return self.received[user_id]

    def pending(self):
        return 'rag' if 'a-normal-instance-goes-down' in self.flaws else ''

    def instances(self):
        return dict(self.normal)

    def dubbo_lanes(self):
        return list(self.lanes)

    # ---------- 请求 ----------

    def chosen(self, name):
        listed = name in self.users if 'names-are-case-sensitive' in self.flaws else name in {user.lower() for user in self.users}
        return listed or (self.percent >= 100 and 'percent-is-ignored' not in self.flaws)

    def lane(self, service, marked):
        """这一跳去哪种实例；该去灰度而灰度不在时返回空。"""
        if not marked or service not in self.services:
            return 'stable'
        if service in self.running:
            return 'canary'
        if 'falls-back-after-one-failure' in self.flaws and ('停', 'user') in self.events:
            self.failed_once, again = True, self.failed_once
            return 'stable' if again else None
        return 'stable' if 'falls-back' in self.flaws else None

    def send(self, name, path, payload=None, headers=None):
        marked = self.chosen(name)
        if headers and 'client-header-is-kept' in self.flaws:
            return answered(403)
        service = 'message' if path.startswith('/message/') else 'user'
        lane = self.lane(service, marked)
        if lane is None:
            return answered(503)
        if path.endswith('/auth/manage/users'):
            return self.create(marked, payload)
        if '/rpc-test/users/' in path:
            # 去 user 有两跳：先经内部 HTTP 换事务令牌，再发 Dubbo。
            if lane == 'stable' and 'mark-is-lost' in self.flaws:
                marked = False
            if self.lane('user', marked) is None:
                return answered(200, {'success': False, 'code': 500})
            if lane == 'stable':
                self.lanes.append(self.lane('user', marked and 'dubbo-loses-the-mark' not in self.flaws))
            return answered(200, {'success': True, 'data': {'id': path.split('/users/')[1].split('?')[0]}})
        return answered(200, {'success': True, 'data': '0'})

    def create(self, marked, payload):
        user_id = f'id{len(self.accounts) + 1}'
        self.accounts[user_id] = payload
        if not marked or 'message' not in self.services or 'stable-takes-everything' in self.flaws:
            self.received[user_id] += 1
        elif 'message' in self.running:
            self.received[user_id] += 1
        elif 'dropped-while-down' not in self.flaws:
            self.waiting.append(user_id)
        return answered(200, {'success': True, 'data': user_id})


class Person:
    def __init__(self, fleet, name):
        self.fleet, self.name, self.user_id = fleet, name, f'{name}-id'

    def send(self, path, payload=None, headers=None):
        return self.fleet.send(self.name, path, payload, headers)


class ScenarioTests(unittest.TestCase):
    def play(self, *flaws):
        self.now, self.fleet = 0, Fleet(*flaws)

        def sleep(seconds):
            self.now += seconds

        with contextlib.redirect_stdout(io.StringIO()) as output, mock.patch.object(canary, 'pause', sleep), \
                mock.patch.object(canary, 'wait_until', functools.partial(wait_until, clock=lambda: self.now, sleep=sleep)):
            canary.rehearse(self.fleet, Person(self.fleet, 'listed'), Person(self.fleet, 'other'))
        return output.getvalue()

    def test_the_specified_behaviour_goes_all_the_way(self):
        output = self.play()
        self.assertEqual(output.count('通过：'), 7)
        self.assertEqual(self.fleet.events[-2:], [('规则', (), 0, 0), ('收回',)])
        self.assertEqual((self.fleet.running, len(self.fleet.accounts)), (set(), 2))

    def test_the_documented_order_is_followed_when_an_instance_goes_away_for_good(self):
        """先从规则里去掉，再停实例：反过来就会有请求落空。"""
        self.play()
        events = self.fleet.events
        self.assertLess(events.index(('规则', ('user',), 1, 0)), len(events) - 1 - events[::-1].index(('停', 'message')))

    def test_every_defect_stops_the_run_at_the_step_that_is_about_it(self):
        for flaw, step in (('falls-back', '灰度实例没起来'), ('names-are-case-sensitive', '灰度实例没起来'),
                           ('client-header-is-kept', '灰度实例没起来'), ('stable-takes-everything', '消息'),
                           ('dropped-while-down', '消息'), ('delivers-twice', '消息'), ('mark-is-lost', '标记'),
                           ('dubbo-loses-the-mark', '标记.*Dubbo'), ('falls-back-after-one-failure', '标记.*又成功了'),
                           ('rules-need-a-restart', '标记|清空名单'), ('percent-is-ignored', '比例'),
                           ('a-normal-instance-goes-down', '灰度跑完之后.*rag'), ('replaces-a-normal-instance', '跑灰度期间.*rag')):
            with self.subTest(flaw=flaw), self.assertRaisesRegex(StepFailed, f'^({step})'):
                self.play(flaw)

    def test_the_other_person_is_never_allowed_a_single_failure(self):
        """对照的那个人一次都不能失败，也不重试：重试会把“偶尔走错”盖过去。"""
        calls = []

        class Flaky(Person):
            def send(self, path, payload=None, headers=None):
                calls.append(path)
                return answered(503)

        fleet = Fleet()
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(StepFailed, '不在名单里的人'):
            canary.play(fleet, Person(fleet, 'listed'), Flaky(fleet, 'other'))
        self.assertEqual(len(calls), 1)


def route_record(hop, mode, decision):
    return json.dumps({'event': 'traffic.route.decision', 'traffic_route_hop': hop, 'traffic_route_mode': mode,
                       'traffic_route_decision': decision}) + '\n'


class OutcomeTests(unittest.TestCase):
    def test_a_200_without_success_is_not_a_success(self):
        self.assertTrue(canary.succeeded(answered(200, {'success': True})))
        for reply in (answered(200, {'success': False}), answered(200), answered(503, {'success': True})):
            self.assertFalse(canary.succeeded(reply))

    def test_only_dubbo_calls_that_really_went_out_count(self):
        """别的跳、没发出去的、别的日志都不算；正写到一半的最后一行也不能让它出错。"""
        log = json.dumps({'log': {'level': 'INFO'}}) + '\n' + ''.join(route_record(*fields) for fields in (
            ('http_provider', 'canary', 'selected'), ('dubbo_consumer', 'stable', 'selected'),
            ('dubbo_consumer', 'canary', 'unavailable'), ('dubbo_consumer', 'canary', 'selected')))
        self.assertEqual(canary.dubbo_lanes(log + '{"event": "traffic.rou'), ['stable', 'canary'])
        self.assertEqual(canary.dubbo_lanes(''), [])


class PublishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work, self.commands = Workdir(temporary.name), []
        self.rendered = self.work.fleet / 'rendered/github-ci/DEFAULT_GROUP'
        self.published = self.work.fleet / 'published/github-ci/DEFAULT_GROUP'
        for directory in (self.rendered, self.published):
            directory.mkdir(parents=True)
        (self.published / 'canary.yaml').write_text('old')

        def run(command, **options):
            self.commands.append([str(part) for part in command])
            if 'render_nacos.py' in str(command[1]):
                (self.rendered / 'canary.yaml').write_text('new')

        patch = mock.patch.object(canary, 'run', run)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_rules_take_the_same_way_as_the_first_installation(self):
        canary.publish(self.work, ('message', 'user'), ('E2E-1',), 5)
        names = [Path(command[1]).name for command in self.commands]
        self.assertEqual(names, ['bootstrap.py', 'render_nacos.py', 'sync_nacos.py'])
        self.assertEqual(self.commands[0][-6:], ['--set', 'GITHUB_CANARY_SERVICES=message,user', '--set', 'GITHUB_CANARY_USERS=E2E-1',
                                                 '--set', 'GITHUB_CANARY_PERCENT=5'])
        self.assertEqual(self.commands[2][-3:], ['--publish', '--previous', str(self.published)])
        for command in self.commands:
            self.assertIn('github-ci', command)

    def test_no_rules_means_empty_values_not_missing_ones(self):
        """不给就会留着上一次的值。"""
        canary.publish(self.work)
        self.assertEqual(self.commands[0][-6:], ['--set', 'GITHUB_CANARY_SERVICES=', '--set', 'GITHUB_CANARY_USERS=', '--set',
                                                 'GITHUB_CANARY_PERCENT=0'])

    def test_the_snapshot_follows_so_that_the_next_publication_can_compare(self):
        canary.publish(self.work)
        snapshot = self.published / 'canary.yaml'
        self.assertEqual((snapshot.read_text(), snapshot.stat().st_mode & 0o777), ('new', 0o600))


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Workdir(temporary.name)

    def record(self, target, name, answer=None):
        calls = []

        def recorded(work, *arguments, **options):
            calls.append([str(part) for part in arguments])
            return answer(*arguments) if answer else None

        patch = mock.patch.object(target, name, recorded)
        patch.start()
        self.addCleanup(patch.stop)
        return calls

    def test_the_server_uses_the_commands_from_the_deployment_guide(self):
        compose = self.record(canary, 'compose')
        self.record(canary, 'pending_containers', lambda services: '')
        fleet = canary.Server(self.work)
        fleet.start('user', 'message')
        fleet.stop('message')
        fleet.remove()
        self.assertEqual(compose, [
            ['--profile', 'canary', 'up', '--detach', '--no-deps', '--wait', '--wait-timeout', '480', 'user-canary', 'message-canary'],
            ['--profile', 'canary', 'stop', 'message-canary'],
            ['--profile', 'canary', 'rm', '--stop', '--force', 'user-canary', 'message-canary']])

    def cluster(self, pods=()):
        self.values = []
        remaining = list(pods)
        self.kubectl = self.record(canary, 'kubectl')
        self.record(canary, 'kubectl_json', lambda *arguments: {'items': remaining.pop(0) if remaining else []})
        self.record(canary, 'pending_deployments', lambda services: '')
        patch = mock.patch.object(canary, 'install_chart', lambda work, overrides: self.values.append(overrides))
        patch.start()
        self.addCleanup(patch.stop)
        return canary.Cluster(self.work)

    def test_the_chart_gets_the_canaries_and_keeps_every_service_at_one_replica(self):
        fleet = self.cluster()
        fleet.start('user', 'message')
        overrides, = self.values
        # helm 会把手工放大过的副本数改回值文件里的数，所以这里必须与现场一致。
        self.assertEqual(overrides['defaults']['replicas'], 1)
        self.assertEqual({service for service in SERVICES if 'canary' in overrides['services'][service]}, {'user', 'message'})
        self.assertEqual(overrides['services']['user']['canary'], {'image': {'tag': 'e2e', 'digest': ''}, 'replicas': 1})

    def test_an_instance_that_was_only_stopped_is_scaled_up_again(self):
        fleet = self.cluster()
        fleet.start('user', 'message')
        fleet.stop('message')
        fleet.start('message')
        self.assertEqual(len(self.values), 1)
        self.assertEqual([command[-2:] for command in self.kubectl], [['message-canary', '--replicas=0'], ['message-canary', '--replicas=1']])

    def test_stopping_waits_until_the_pod_is_gone(self):
        pod = {'metadata': {'labels': {'app.kubernetes.io/name': 'message-canary'}}}
        other = {'metadata': {'labels': {'app.kubernetes.io/name': 'message'}}}
        fleet = self.cluster(pods=([pod, other], [other]))
        waits = []
        with mock.patch.object(canary, 'wait_until', functools.partial(wait_until, sleep=waits.append)):
            fleet.stop('message')
        self.assertEqual(len(waits), 1)

    def test_the_route_records_come_from_the_normal_message_instance(self):
        log = mock.Mock(stdout=route_record('dubbo_consumer', 'canary', 'selected'))
        commands = [self.record(canary, name, lambda *arguments: log) for name in ('compose', 'kubectl')]
        self.assertEqual([fleet(self.work).dubbo_lanes() for fleet in (canary.Server, canary.Cluster)], [['canary'], ['canary']])
        self.assertEqual(commands, [[['exec', '-T', 'message', 'cat', deploy.ROUTE_LOG]],
                                    [['exec', 'deployment/message', '--', 'cat', deploy.ROUTE_LOG]]])

    def test_a_replaced_container_is_another_instance_and_canaries_do_not_count(self):
        states = [{'service': name, 'id': name + '-1'} for name in (*SERVICES, 'user-canary')]
        checks = mock.Mock(container_states=lambda docker, project: states,
                           container_snapshot=lambda states: {state['service']: state['id'] for state in states})
        with mock.patch.object(canary, 'utils_checks', lambda: checks):
            before = canary.Server(self.work).instances()
            states[SERVICES.index('rag')]['id'] = 'rag-2'
            after = canary.Server(self.work).instances()
        self.assertEqual(before, {service: service + '-1' for service in SERVICES})
        self.assertEqual([service for service in SERVICES if after[service] != before[service]], ['rag'])

    def test_a_replaced_pod_is_another_instance_and_canaries_do_not_count(self):
        names = (*SERVICES, 'user-canary')
        deployments = [{'metadata': {'name': name}, 'spec': {
            'selector': {'matchLabels': {'app.kubernetes.io/name': name}},
            'template': {'spec': {'serviceAccountName': name.removesuffix('-canary')}}}} for name in names]
        pods = [{'metadata': {'uid': name + '-1', 'labels': {'app.kubernetes.io/name': name}}} for name in names]
        self.record(canary, 'kubectl_json', lambda verb, kind: {'items': {'deployments': deployments, 'pods': pods}[kind]})
        before = canary.Cluster(self.work).instances()
        pods[SERVICES.index('rag')]['metadata']['uid'] = 'rag-2'
        after = canary.Cluster(self.work).instances()
        self.assertEqual(before, {service: [service + '-1'] for service in SERVICES})
        self.assertEqual([service for service in SERVICES if after[service] != before[service]], ['rag'])

    def test_removing_installs_the_chart_without_them(self):
        fleet = self.cluster()
        fleet.start('user', 'message')
        fleet.remove()
        self.assertEqual([service for service in SERVICES if 'canary' in self.values[-1]['services'][service]], [])
        self.assertEqual(self.values[-1]['defaults']['replicas'], 1)


class LetterTests(unittest.TestCase):
    def test_letters_are_counted_by_receiver_and_the_id_cannot_change_the_statement(self):
        asked = []

        def psql(work, parameters, service, sql, *options, label):
            asked.append((service, sql, options))
            return mock.Mock(stdout='3\n')

        with mock.patch.object(canary, 'psql', psql), mock.patch.object(canary, 'middleware_parameters', lambda work: {}):
            self.assertEqual(canary.letters(None, '184467'), 3)
            with self.assertRaises(StepFailed):
                canary.letters(None, "1' OR '1'='1")
        (service, sql, options), = asked
        self.assertEqual((service, options), ('message', ('--tuples-only', '--no-align')))
        self.assertIn("receiver_user_id = '184467'", sql)


class CallerTests(unittest.TestCase):
    def test_a_token_is_renewed_before_it_can_expire(self):
        """灰度实例要起几分钟，一张令牌撑不到最后。"""
        issued, sent, now = [], [], [0]
        with tempfile.TemporaryDirectory() as directory:
            work = Workdir(directory)
            common.write_private(work.seed, json.dumps({'userId': 'e2e1', 'username': 'e2e-1'}))
            with mock.patch.object(canary, 'user_token', lambda work, seed: issued.append(seed) or f'token-{len(issued)}'), \
                    mock.patch.object(canary, 'request', lambda method, url, **options: sent.append((method, url, options)) or answered(200)):
                caller = canary.Caller(work, 'http://gateway', work.seed, clock=lambda: now[0])
                caller.send('/a')
                caller.send('/b', payload={'x': 1}, headers={'X-Extra': 'y'})
                now[0] = 61
                caller.send('/c')
        self.assertEqual((caller.user_id, issued), ('e2e1', [work.seed, work.seed]))
        self.assertEqual([(method, url) for method, url, _ in sent],
                         [('GET', 'http://gateway/a'), ('POST', 'http://gateway/b'), ('GET', 'http://gateway/c')])
        self.assertEqual([options['headers']['Authorization'] for _, _, options in sent],
                         ['Bearer token-1', 'Bearer token-1', 'Bearer token-2'])
        self.assertEqual((sent[1][2]['payload'], sent[1][2]['headers']['X-Extra']), ({'x': 1}, 'y'))


if __name__ == '__main__':
    unittest.main()
