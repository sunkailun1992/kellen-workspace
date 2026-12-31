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
import install
from common import SERVICES, StepFailed, Workdir, wait_until
from net import Reply


def answered(status, document=None):
    return Reply(status, {}, json.dumps(document or {}).encode())


class Fleet:
    """整套服务的小模型：规则、灰度实例在不在、标记传不传、消息归谁。flaws 里点到的那几处故意做错。"""

    # 规则发布后网关马上换上，正常的 message 慢几秒：真实环境里各收各的推送，先后没有保证。
    PUSH_SECONDS = 5
    # 停掉的实例在调用方的实例列表里还会留这么久。
    LISTED_SECONDS = 35

    def __init__(self, *flaws, clock=lambda: 0):
        self.flaws, self.events, self.clock = set(flaws), [], clock
        self.running, self.services, self.users, self.percent = set(), (), (), 0
        self.superseded, self.published_at, self.stopped_at = (), 0, {}
        self.accounts, self.received, self.waiting = {}, Counter(), []
        self.normal, self.lanes, self.failures = dict.fromkeys(SERVICES, '第一个'), [], Counter()

    # ---------- 与真实部署相同的几个动作 ----------

    def rules(self, services=(), users=(), percent=0):
        self.events.append(('规则', tuple(services), len(users), percent))
        if 'rules-need-a-restart' not in self.flaws or not self.services:
            self.superseded, self.published_at = self.canaries_known_to_message(), self.clock()
            self.services, self.users, self.percent = tuple(services), tuple(users), percent

    def canaries_known_to_message(self):
        return set(self.services if self.clock() - self.published_at >= self.PUSH_SECONDS else self.superseded)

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
        self.stopped_at[service] = self.clock()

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

    def memory(self):
        """每个正常实例用到过的最多内存与上限，MiB。"""
        return {service: (1300 if service == 'message' and 'nearly-out-of-memory' in self.flaws else 700, 1536) for service in SERVICES}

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
        return 'stable' if self.falls_back(service) else None

    def falls_back(self, service):
        """灰度实例不在时悄悄换成正常实例，三种换法：每次都换；失败过一次就换；实例列表过期以后才换。"""
        self.failures[service] += 1
        stopped_at = self.stopped_at.get(service)
        return ('falls-back' in self.flaws
                or 'falls-back-after-one-failure' in self.flaws and self.failures[service] > 1
                or 'falls-back-once-the-instance-list-expires' in self.flaws and stopped_at is not None
                and self.clock() - stopped_at > self.LISTED_SECONDS)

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
            # 去 user 有三跳：认证时经 Dubbo 查一次业务上下文，经内部 HTTP 换事务令牌，再发业务那次 Dubbo。
            if lane == 'stable' and 'mark-is-lost' in self.flaws:
                marked = False
            looked_up = self.lane('user', marked)
            if looked_up is None:
                return answered(200, {'success': False, 'code': 500})
            if lane == 'stable':
                self.lanes += [looked_up, self.lane('user', marked and 'dubbo-loses-the-mark' not in self.flaws)]
            return answered(200, {'success': True, 'data': {'id': path.split('/users/')[1].split('?')[0]}})
        return answered(200, {'success': True, 'data': '0'})

    def create(self, marked, payload):
        """正常的 message 按它自己手里的规则判断这条消息归谁，不看网关换到了哪一组。"""
        user_id = f'id{len(self.accounts) + 1}'
        self.accounts[user_id] = payload
        if not marked or 'stable-takes-everything' in self.flaws:
            self.received[user_id] += 1
        elif 'message' not in self.canaries_known_to_message():
            self.received[user_id] += 'skipped-with-no-canary-left' not in self.flaws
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
        self.now, self.fleet = 0, Fleet(*flaws, clock=lambda: self.now)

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
        self.assertEqual(self.fleet.running, set())
        # 三个账号各一封：灰度实例在的时候两封，它从规则里去掉以后再一封。
        self.assertEqual(list(self.fleet.received.values()), [1, 1, 1])
        # 内存每次都列出来，不只在没通过的时候：余量是一点点变少的。
        self.assertEqual(output.count(' 700/1536'), len(SERVICES))

    def test_the_documented_order_is_followed_when_an_instance_goes_away_for_good(self):
        """先从规则里去掉，再停实例：反过来就会有请求落空。"""
        self.play()
        events = self.fleet.events
        self.assertLess(events.index(('规则', ('user',), 1, 0)), len(events) - 1 - events[::-1].index(('停', 'message')))

    def test_every_defect_stops_the_run_at_the_step_that_is_about_it(self):
        for flaw, step in (('falls-back', '灰度实例没起来'), ('names-are-case-sensitive', '灰度实例没起来'),
                           ('client-header-is-kept', '灰度实例没起来'), ('stable-takes-everything', '消息'),
                           ('dropped-while-down', '消息'), ('delivers-twice', '消息'), ('mark-is-lost', '标记'),
                           ('dubbo-loses-the-mark', '标记.*Dubbo'), ('skipped-with-no-canary-left', '标记.*欢迎信'),
                           ('falls-back-after-one-failure', '灰度实例没起来.*又成功了'),
                           ('falls-back-once-the-instance-list-expires', '标记.*又成功了'),
                           ('rules-need-a-restart', '标记|清空名单'), ('percent-is-ignored', '比例'),
                           ('a-normal-instance-goes-down', '灰度跑完之后.*rag'), ('replaces-a-normal-instance', '跑灰度期间.*rag'),
                           ('nearly-out-of-memory', '离内存上限太近.*：message 1300/1536 MiB$')):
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

    def test_the_rules_in_use_are_the_last_ones_that_were_accepted(self):
        """写错的一组不会换上，所以报错的那一行不算。句子是 utils 的 CanaryAutoConfiguration 写的。"""
        started = 'INFO 1 --- 灰度规则：总开关开，标签 gray，灰度服务 []，名单 0 人，其余 0%，本实例是正常实例\n'
        switched = 'INFO 1 --- 灰度规则换上新的一组：总开关开，标签 gray，灰度服务 [message, user]，名单 1 人，其余 0%，本实例是正常实例\n'
        refused = 'ERROR 1 --- 新的灰度规则不合法（traffic.governance.canary.percent），保留原来的一组\n'
        self.assertIsNone(canary.known_canaries('INFO 1 --- Starting\n'))
        self.assertEqual(canary.known_canaries(started), set())
        self.assertEqual(canary.known_canaries(started + switched + refused), {'message', 'user'})

    def test_memory_is_too_tight_only_above_eight_tenths_of_the_limit(self):
        with contextlib.redirect_stdout(io.StringIO()):
            canary.within_memory({'user': (1228, 1536)})
            with self.assertRaisesRegex(StepFailed, 'user 1229/1536'):
                canary.within_memory({'user': (1229, 1536)})

    def test_a_wait_that_fails_keeps_the_last_answer_for_the_log(self):
        """只有状态码看不出是谁、为什么不行。正文可能带私有值，只放进 detail，由 guarded 遮过再显示。"""
        class Stuck:
            def __init__(self, status, document):
                self.reply = answered(status, document)

            def send(self, path):
                return self.reply

        for check, person in ((canary.recovers, Stuck(500, {'code': 'X0001'})), (canary.is_unavailable, Stuck(500, {'code': 'X0001'})),
                              (canary.stays_down, Stuck(200, {'success': True, 'code': 'X0001'}))):
            ticks = iter(range(0, 1000, 50))
            instant = functools.partial(wait_until, clock=lambda: next(ticks), sleep=lambda seconds: None)
            with self.subTest(check=check.__name__), mock.patch.object(canary, 'wait_until', instant), \
                    self.assertRaises(StepFailed) as raised:
                check(person, '/a', '标签')
            self.assertIn('X0001', raised.exception.detail)
            self.assertNotIn('X0001', str(raised.exception))


class PublishTests(unittest.TestCase):
    """集群那边改规则：装的时候直接跑的 utils 脚本，改的时候也是。"""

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

    def test_the_rules_of_a_server_are_changed_by_running_the_installation_again(self):
        """和说明里写的一样：重跑只带要改的那几项。三项每次都给全，不给就会留着上一次的值。"""
        commands = []
        with mock.patch.object(canary, 'run', lambda command, **options: commands.append(command)), \
                mock.patch.object(canary, 'publish', lambda *arguments: self.fail('服务器上没有 Java，发布不了')):
            canary.Server(self.work).rules(('message', 'user'), ('E2E-1',), 5)
            canary.Server(self.work).rules()
        self.assertEqual(commands, [
            install.installer(self.work, '--set', 'GITHUB_CANARY_SERVICES=message,user', '--set', 'GITHUB_CANARY_USERS=E2E-1',
                              '--set', 'GITHUB_CANARY_PERCENT=5'),
            install.installer(self.work, '--set', 'GITHUB_CANARY_SERVICES=', '--set', 'GITHUB_CANARY_USERS=',
                              '--set', 'GITHUB_CANARY_PERCENT=0')])

    def test_the_rules_of_a_cluster_are_published_from_the_checkout(self):
        published = []
        with mock.patch.object(canary, 'publish', lambda work, *rules: published.append(rules)):
            canary.Cluster(self.work).rules(('user',), percent=100)
        self.assertEqual(published, [(('user',), (), 100)])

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
        self.assertEqual(commands, [[['exec', '-T', 'message', 'cat', install.MESSAGE_LOG]],
                                    [['exec', 'deployment/message', '--', 'cat', deploy.ROUTE_LOG]]])

    def test_the_memory_is_what_the_kernel_counted_for_each_normal_instance(self):
        counted = mock.Mock(stdout=f'{700 * 2 ** 20 + 4096}\n{1536 * 2 ** 20}\n')
        commands = [self.record(canary, name, lambda *arguments: counted) for name in ('compose', 'kubectl')]
        for fleet in (canary.Server, canary.Cluster):
            self.assertEqual(fleet(self.work).memory(), dict.fromkeys(SERVICES, (700, 1536)))
        files = ['/sys/fs/cgroup/memory.peak', '/sys/fs/cgroup/memory.max']
        self.assertEqual(commands, [[['exec', '-T', service, 'cat', *files] for service in SERVICES],
                                    [['exec', 'deployment/' + service, '--', 'cat', *files] for service in SERVICES]])

    def test_an_instance_without_a_memory_limit_is_named(self):
        """这时内核写的是 max，不是数字。"""
        self.record(canary, 'kubectl', lambda *arguments: mock.Mock(stdout=f'{700 * 2 ** 20}\nmax\n'))
        with self.assertRaisesRegex(StepFailed, f'^{SERVICES[0]} 没有内存上限'):
            canary.Cluster(self.work).memory()

    def test_the_rules_in_use_come_from_the_console_of_the_normal_message_instance(self):
        """结构化那份日志按白名单只留固定字段，没有正文，要看控制台那份。"""
        log = mock.Mock(stdout='灰度规则换上新的一组：总开关开，标签 gray，灰度服务 [user]，名单 1 人，其余 0%，本实例是正常实例\n')
        commands = [self.record(canary, name, lambda *arguments: log) for name in ('compose', 'kubectl')]
        self.assertEqual([fleet(self.work).canaries_known_to_message() for fleet in (canary.Server, canary.Cluster)], [{'user'}, {'user'}])
        self.assertEqual(commands, [[['logs', '--no-log-prefix', 'message']], [['logs', 'deployment/message']]])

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
