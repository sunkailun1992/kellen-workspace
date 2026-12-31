"""端到端冒烟第二到第四层的纯逻辑：网关地址怎么定、种子长什么样、什么算成功、什么时候该等、留下的记录齐不齐。对端是本地 HTTP 服务。"""
import base64
import contextlib
import functools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import parse_qsl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'e2e'))
import net
import smoke
from common import StepFailed, Workdir, wait_until


def token(claims):
    """没有签名的 JWT：这里只读声明，不验签。"""
    def part(document):
        return base64.urlsafe_b64encode(json.dumps(document).encode()).decode().rstrip('=')
    return part({'alg': 'none'}) + '.' + part(claims) + '.'


def answered(status, document=None, **headers):
    return status, headers, b'' if document is None else json.dumps(document).encode()


class Peer:
    """本地 HTTP 对端：answer(请求) 给出 (状态, 响应头, 响应体)，收到的请求按顺序记在 requests 里。"""

    def __init__(self, answer):
        self.requests = requests = []

        class Handler(BaseHTTPRequestHandler):
            def handle_request(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode()
                seen = {'path': self.path, 'headers': self.headers, 'body': body}
                requests.append(seen)
                status, headers, content = answer(seen)
                self.send_response(status)
                for name, value in {**headers, 'Content-Length': str(len(content))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_POST = handle_request

            def log_message(self, *arguments):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class PeerTests(unittest.TestCase):
    def peer(self, answer):
        peer = Peer(answer)
        self.addCleanup(peer.close)
        return peer


class HttpClientTests(PeerTests):
    def test_every_status_is_returned_and_redirects_are_not_followed(self):
        peer = self.peer(lambda seen: answered(302, Location='/elsewhere'))
        reply = net.request('GET', peer.base + '/start?x=1')
        self.assertEqual((reply.status, reply.headers['location']), (302, '/elsewhere'))
        self.assertEqual([seen['path'] for seen in peer.requests], ['/start?x=1'])

    def test_form_and_json_bodies_are_labelled(self):
        peer = self.peer(lambda seen: answered(200))
        net.request('POST', peer.base, form={'a': 'x&y'})
        net.request('POST', peer.base + '/json', payload={'a': '中文'})
        form, document = peer.requests
        self.assertEqual((form['path'], form['headers']['Content-Type'], parse_qsl(form['body'])),
                         ('/', 'application/x-www-form-urlencoded', [('a', 'x&y')]))
        self.assertEqual((document['headers']['Content-Type'], json.loads(document['body'])), ('application/json', {'a': '中文'}))

    def test_a_peer_that_does_not_answer_is_a_failure(self):
        peer = self.peer(lambda seen: answered(200))
        peer.close()
        with self.assertRaisesRegex(StepFailed, 'GET /x 没有得到响应'):
            net.request('GET', peer.base + '/x')

    def test_https_is_refused_without_a_root_to_trust(self):
        with self.assertRaisesRegex(ValueError, '信任的根'):
            net.request('GET', 'https://127.0.0.1:1/')

    def test_only_a_json_object_counts_as_a_document(self):
        for body in (b'[1]', b'"text"', b'<html>', b''):
            with self.subTest(body=body):
                self.assertEqual(net.Reply(200, {}, body).json(), {})

    def test_claims_are_read_from_the_payload(self):
        self.assertEqual(net.claims(token({'sub': 'x', 'aud': ['a', 'b']})), {'sub': 'x', 'aud': ['a', 'b']})
        for text in ('opaque', 'a.%%%.c'):
            with self.subTest(text=text), self.assertRaisesRegex(StepFailed, '不是 JWT'):
                net.claims(text)


class AddressTests(unittest.TestCase):
    def test_a_published_port_becomes_an_address_that_can_be_reached(self):
        for text, expected in (('0.0.0.0:7100\n', '127.0.0.1:7100'), ('[::]:32768\n', '127.0.0.1:32768'),
                               ('198.51.100.7:7100\n', '198.51.100.7:7100'), ('', None), (':0\n', None), ('invalid IP:0\n', None)):
            with self.subTest(text=text):
                self.assertEqual(smoke.published_address(text), expected)

    def service(self, name, *ports):
        return {'metadata': {'name': name}, 'spec': {'ports': list(ports)}}

    def test_the_gateway_is_the_only_service_in_the_namespace(self):
        http, other = {'name': 'http', 'port': 80}, {'name': 'management', 'port': 17100}
        self.assertEqual(smoke.only_service({'items': [self.service('gateway', {'port': 7100})]}), ('gateway', 7100))
        self.assertEqual(smoke.only_service({'items': [self.service('gateway', other, http)]}), ('gateway', 80))
        for items, reason in (([], '一个都没有'), ([self.service('gateway', http), self.service('user', http)], 'gateway、user'),
                              ([self.service('gateway', {'name': 'a', 'port': 1}, {'name': 'b', 'port': 2})], '多个端口')):
            with self.subTest(reason=reason), self.assertRaisesRegex(StepFailed, reason):
                smoke.only_service({'items': items})

    def test_the_keycloak_address_is_the_issuer_without_the_realm(self):
        self.assertEqual(smoke.keycloak_base('https://198.51.100.7:8443/realms/github-ci'), 'https://198.51.100.7:8443')
        for issuer in ('https://198.51.100.7:8443', 'https://198.51.100.7:8443/realms/another'):
            with self.subTest(issuer=issuer), self.assertRaises(StepFailed):
                smoke.keycloak_base(issuer)


class SeedTests(unittest.TestCase):
    def test_every_run_has_its_own_names_and_a_password_the_realm_accepts(self):
        seed = smoke.new_seed()
        self.assertEqual(set(seed.values()) & set(smoke.new_seed().values()), set())
        # 域的口令策略：至少 12 位，不等于用户名。
        self.assertGreaterEqual(len(seed['password']), 12)
        self.assertNotEqual(seed['password'], seed['username'])

    def test_the_temporary_client_can_only_use_the_password_grant(self):
        document = smoke.client_document(smoke.new_seed())
        self.assertEqual([key for key, value in document.items() if value is True], ['enabled', 'directAccessGrantsEnabled'])
        self.assertEqual((document['defaultClientScopes'], document['optionalClientScopes']), (['basic', 'profile', 'github-api'], []))

    def test_the_user_has_nothing_left_to_complete_at_the_first_login(self):
        seed = smoke.new_seed()
        document = smoke.user_document(seed)
        self.assertEqual((document['requiredActions'], document['credentials'][0]['temporary']), ([], False))
        self.assertEqual(document['attributes'], {'user_id': [seed['userId']]})
        self.assertTrue(document['email'].endswith('.invalid'))

    def test_the_rows_are_written_together_and_hold_no_credentials(self):
        seed = {**smoke.new_seed(), 'subject': '7d1c2f6a-0000-4000-8000-000000000001'}
        sql = smoke.seed_sql(seed)
        self.assertEqual(re.findall(r'INSERT INTO (\w+)', sql), ['auth_user', 'auth_user_tenant', 'auth_user_role'])
        self.assertTrue(sql.startswith('BEGIN;\n') and sql.endswith('COMMIT;\n'))
        self.assertEqual(sql.count(seed['subject']), 1)
        self.assertNotIn(seed['password'], sql)
        self.assertNotIn(seed['clientSecret'], sql)

    def test_an_identifier_that_could_change_the_statement_is_refused(self):
        for subject in ('', "x'; DROP TABLE auth_user; --", 'x' * 49, 'a\nb'):
            with self.subTest(subject=subject), self.assertRaises(StepFailed):
                smoke.seed_sql({**smoke.new_seed(), 'subject': subject})


class PlantTests(PeerTests):
    """建种子的整条路：对端冒充 Keycloak，写库那条命令只记下来不执行。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Workdir(temporary.name)
        self.seed_file = self.work.seed
        self.claims, self.client_status, self.commands = {}, 201, []
        self.parameters = {'MW_DOCKER': 'sudo -n docker', 'MW_PROJECT': 'rehearsal',
                           'MW_KEYCLOAK_BOOTSTRAP_CLIENT_SECRET': 'bootstrap-value'}
        self.keycloak = self.peer(self.answer)
        for name, value in (('keycloak', lambda work: (self.keycloak.base, None)),
                            ('middleware_parameters', lambda work: self.parameters),
                            ('run', lambda command, **options: self.commands.append((command, options)))):
            patch = mock.patch.object(smoke, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def seed(self, file=None):
        return json.loads((file or self.seed_file).read_text(encoding='utf-8'))

    def answer(self, seen):
        # 种子还没落盘时这里读不到、不回话：先写下来再使用，后面任何一步出错，日志都遮得干净。
        seed = self.seed()
        objects = self.keycloak.base + '/admin/realms/github-ci/'
        claims = {'aud': ['github-api', 'github-ai'], 'sub': seed.get('subject'), 'user_id': seed['userId'],
                  'preferred_username': seed['username'], **self.claims}
        return {
            '/realms/master/protocol/openid-connect/token': answered(200, {'access_token': 'admin-token'}),
            '/admin/realms/github-ci/clients': answered(self.client_status, Location=objects + 'clients/client-1'),
            '/admin/realms/github-ci/users': answered(201, Location=objects + 'users/keycloak-user-1'),
            '/realms/github-ci/protocol/openid-connect/token': answered(200, {'access_token': token(claims)}),
        }[seen['path']]

    def test_the_user_ends_up_in_keycloak_and_in_the_user_database(self):
        smoke.plant(self.work)
        seed = self.seed()
        admin, client, user = self.keycloak.requests
        self.assertEqual(dict(parse_qsl(admin['body'])), {
            'grant_type': 'client_credentials', 'client_id': 'fleet-bootstrap', 'client_secret': 'bootstrap-value'})
        self.assertEqual([seen['headers']['Authorization'] for seen in (client, user)], ['Bearer admin-token'] * 2)
        self.assertEqual(json.loads(client['body']), smoke.client_document(seed))
        self.assertEqual(json.loads(user['body']), smoke.user_document(seed))
        self.assertEqual((seed['subject'], self.work.seed.stat().st_mode & 0o777), ('keycloak-user-1', 0o600))
        (command, options), = self.commands
        self.assertEqual(command, ['sudo', '-n', 'docker', 'compose', '--project-name', 'rehearsal', 'exec', '-T', 'postgres',
                                   'psql', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', '-d', 'github_ci_user'])
        self.assertEqual((options['cwd'], options['input']), (self.work.middleware, smoke.seed_sql(seed)))

    def test_the_docker_command_and_the_project_fall_back_to_the_middleware_defaults(self):
        del self.parameters['MW_DOCKER'], self.parameters['MW_PROJECT']
        smoke.plant(self.work)
        self.assertEqual(self.commands[0][0][:5], ['docker', 'compose', '--project-name', 'fleet-mw', 'exec'])

    def test_a_refusal_stops_before_the_database_and_names_no_credential(self):
        self.client_status = 403
        with self.assertRaisesRegex(StepFailed, r'^Keycloak 建不了 clients（HTTP 403）$'):
            smoke.plant(self.work)
        self.assertEqual(self.commands, [])

    def test_a_user_token_is_handed_out_only_when_its_claims_are_right(self):
        smoke.plant(self.work)
        self.assertEqual(net.claims(smoke.user_token(self.work))['sub'], 'keycloak-user-1')
        for wrong, names in (({'aud': 'account'}, 'aud'), ({'user_id': None}, 'user_id'), ({'aud': [], 'sub': 'x'}, 'aud、sub'),
                             ({'preferred_username': None}, 'preferred_username')):
            self.claims = wrong
            with self.subTest(names=names), self.assertRaisesRegex(StepFailed, f'声明不对：{names}$'):
                smoke.user_token(self.work)

    def test_a_second_user_lives_beside_the_first(self):
        """灰度那一步要另一个人；先前那个人的种子不能被盖掉。"""
        smoke.plant(self.work)
        first = self.seed()
        self.seed_file = self.work.canary_seed
        smoke.plant(self.work, self.work.canary_seed)
        self.assertEqual(self.seed(self.work.seed), first)
        self.assertNotEqual(self.seed()['username'], first['username'])
        self.assertEqual(net.claims(smoke.user_token(self.work, self.work.canary_seed))['user_id'], self.seed()['userId'])

    def test_an_audience_given_as_a_single_string_is_accepted(self):
        smoke.plant(self.work)
        self.claims = {'aud': 'github-api'}
        self.assertTrue(smoke.user_token(self.work))


class SettledTests(unittest.TestCase):
    def settled(self, *statuses, **options):
        remaining = list(statuses)
        with contextlib.redirect_stdout(io.StringIO()) as output, \
                mock.patch.object(smoke, 'wait_until', functools.partial(wait_until, sleep=lambda seconds: None)):
            reply = smoke.settled(lambda: net.Reply(remaining.pop(0), {}, b''), '调用', **options)
        return reply.status, remaining, output.getvalue()

    def test_a_gateway_that_is_not_ready_yet_is_waited_for_and_reported(self):
        self.assertEqual(self.settled(503, 502, 200), (200, [], '调用：前 2 次是 502、503\n'))

    def test_any_other_status_is_final(self):
        for status in (200, 401, 403, 404, 500):
            with self.subTest(status=status):
                self.assertEqual(self.settled(status, 503), (status, [503], ''))

    def test_it_gives_up_with_the_last_status(self):
        with self.assertRaisesRegex(StepFailed, '最近一次是 HTTP 503'):
            self.settled(503, timeout=0)


class CallTests(PeerTests):
    def call(self, **changed):
        answers = {'resources': answered(200, {'success': True, 'data': {'permissions': ['user:auth:resources']}, 'traceId': 'a' * 32}),
                   'unread': answered(200, {'success': True, 'data': '0', 'traceId': 'b' * 32}), **changed}
        paths = {smoke.RESOURCES: 'resources', '/message' + smoke.UNREAD_COUNT: 'unread'}
        self.gateway = self.peer(lambda seen: answers[paths[seen['path']]])
        return smoke.authenticated_calls(self.gateway.base, 'user-token')

    def test_the_trace_of_the_call_that_goes_through_three_services_is_handed_on(self):
        self.assertEqual(self.call(), 'b' * 32)

    def test_both_interfaces_are_called_as_an_api_client_with_the_token(self):
        self.call()
        self.assertEqual([seen['path'] for seen in self.gateway.requests], [
            '/auth/current/resources', '/message/messages/user-messages/current/unread-count?tenantId=100'])
        for seen in self.gateway.requests:
            self.assertEqual((seen['headers']['Authorization'], seen['headers']['X-Requested-With']),
                             ('Bearer user-token', 'XMLHttpRequest'))

    def test_a_rejection_is_reported_at_once(self):
        with self.assertRaisesRegex(StepFailed, '实际 HTTP 401，code=401'):
            self.call(resources=answered(401, {'success': False, 'code': 401}))
        self.assertEqual(len(self.gateway.requests), 1)

    def test_success_needs_more_than_a_200(self):
        for changed in ({'resources': answered(200, {'success': False, 'code': 500})}, {'resources': answered(200)},
                        {'resources': answered(200, {'success': True, 'data': {'permissions': ['other']}})},
                        {'resources': answered(200, {'success': True})}, {'unread': answered(200, {'success': True})},
                        {'unread': answered(200, {'success': True, 'data': 'many'})}):
            with self.subTest(changed=changed), self.assertRaises(StepFailed):
                self.call(**changed)

    def test_a_count_may_be_a_number_or_a_decimal_string(self):
        for value in (0, 7, '0', '12'):
            self.assertTrue(smoke.is_count(value), value)
        for value in (True, -1, 1.5, '', '-1', 'x', None):
            self.assertFalse(smoke.is_count(value), value)


class RecordTests(unittest.TestCase):
    """第四层：页面上报错时人看得到的就是响应里的那个链路号，拿着它要在两个地方都找得到经过的每个服务。"""

    TRACE = 'c' * 32

    def recorded(self, trace, traced, logged):
        """traced 与 logged 是一次次查到的服务名；返回等了几次。"""
        self.queries, waits = [], []

        def count_logs(layout, parameters, query):
            self.queries.append(query)
            return int(any(f'"{service}"' in query for service in logged[min(len(waits), len(logged) - 1)]))

        checks = mock.Mock(Layout=lambda work, environment: (work, environment), count_logs=count_logs,
                           traced_services=lambda layout, parameters, trace: set(traced[min(len(waits), len(traced) - 1)]))
        ticks = iter(range(0, 10000, 60))
        with mock.patch.object(smoke, 'utils_checks', lambda: checks), mock.patch.object(smoke, 'middleware_parameters', lambda work: {}), \
                mock.patch.object(smoke, 'wait_until', functools.partial(wait_until, clock=lambda: next(ticks), sleep=waits.append)):
            smoke.recorded(Workdir('/work'), trace)
        return len(waits)

    def test_it_waits_until_every_service_is_found_in_both_places(self):
        """刚报上去的要过一会儿才查得到。"""
        everyone = ('gateway', 'message', 'user')
        self.assertEqual(self.recorded(self.TRACE, [('gateway',), everyone], [(), ('gateway', 'user'), everyone]), 2)
        self.assertEqual(self.queries[-3:], [f'trace_id:"{self.TRACE}" AND Resource.service.name:"{service}"' for service in everyone])

    def test_the_service_that_left_nothing_is_named(self):
        with self.assertRaisesRegex(StepFailed, '第四层.*还差 user 的链路、message 的日志$'):
            self.recorded(self.TRACE, [('gateway', 'message')], [('gateway', 'user')])

    def test_an_answer_without_a_trace_is_not_waited_for(self):
        for trace in (None, '', 'not-a-trace', 'D' * 32):
            with self.subTest(trace=trace), self.assertRaisesRegex(StepFailed, '没有链路号'):
                self.recorded(trace, [()], [()])


if __name__ == '__main__':
    unittest.main()
