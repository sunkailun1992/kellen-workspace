"""端到端冒烟里装在一台服务器上的那一半：敲的是不是说明里的那一条命令，模型填在哪里，装好以后怎么调它的编排。不起任何容器。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'e2e'))
import install
from common import SERVICES, StepFailed, Workdir, image

# 冒充 utils 里上游模型的替身：只说自己收到了哪些参数。
FAKE_STAND_IN = 'import json, sys\nprint(json.dumps(sys.argv[1:]))\n'
PARAMETERS = 'MW_ADVERTISE_HOST=198.51.100.7\n' + ''.join(
    f'# {name} 的说明\nMW_{name}_API_KEY=\nMW_{name}_BASE_URL=https://{name.lower()}.example/v1\n' for name in ('QWEN', 'DEEPSEEK'))


class InstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work, self.commands = Workdir(temporary.name), []
        for name, value in (('primary_address', lambda: '198.51.100.7'),
                            ('stream', lambda command, **options: self.commands.append([str(part) for part in command]))):
            patch = mock.patch.object(install, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def command(self, *arguments):
        """说明里的那一条：三个开关都要带，工作目录里外同一个路径。"""
        fleet = str(self.work.fleet)
        return ['docker', 'run', '--rm', '--network', 'host', '--volume', '/var/run/docker.sock:/var/run/docker.sock',
                '--volume', f'{fleet}:{fleet}', 'localhost/fleet/fleet-installer:e2e', '--work-dir', fleet, *arguments]

    def test_the_command_is_the_one_from_the_installation_guide(self):
        """除了用哪些镜像，不多给一个参数：第一次装的人还没有模型的密钥。"""
        for target, groups, others in (('server', 'monitoring,web', ['admin-web']),
                                       ('rag', 'vector,graph,ai,engine,web', ['admin-web', 'rag-engine', 'rag-ocr'])):
            with self.subTest(target=target):
                install.install(self.work, target)
                manifest = self.work.fleet / 'own-images.env'
                self.assertEqual(self.commands.pop(), self.command(
                    '--env', 'github-ci', '--host-type', 'linux', '--advertise-host', '198.51.100.7', '--profiles', groups,
                    '--images', str(manifest), '--admin', 'alice'))
                self.assertEqual(self.work.fleet.stat().st_mode & 0o777, 0o700)
                lines = manifest.read_text(encoding='utf-8').splitlines()
                self.assertEqual([line.partition('=')[2] for line in lines], [image(name) for name in (*SERVICES, *others)])
                self.assertIn('FLEET_AI_MEMORY_IMAGE=localhost/fleet/ai-memory:e2e', lines)

    def test_the_console_is_only_opened_on_the_address_of_the_machine(self):
        """执行器自带的程序占着 127.0.0.2:443 的时候，开在全部地址上起不来。先写在服务目录里，安装程序照着用。"""
        install.install(self.work, 'server')
        file = self.work.services / '.env'
        self.assertEqual((file.read_text(encoding='utf-8'), file.stat().st_mode & 0o777), ('FLEET_WEB_PUBLISH=198.51.100.7:443\n', 0o600))

    def test_the_models_are_filled_in_where_the_guide_says_and_the_command_is_run_again(self):
        self.work.middleware.mkdir(parents=True)
        parameters = self.work.middleware / '.env'
        parameters.write_text(PARAMETERS, encoding='utf-8')
        with mock.patch.object(install, 'start_stand_in', lambda work: 'its-key'), \
                mock.patch.object(install, 'middleware_parameters', lambda work: {'MW_ADVERTISE_HOST': '198.51.100.7'}):
            install.fill_models(self.work)
        self.assertEqual(self.commands, [self.command()])
        self.assertEqual(parameters.stat().st_mode & 0o777, 0o600)
        expected = PARAMETERS.replace('_API_KEY=', '_API_KEY=its-key')
        for name in ('qwen', 'deepseek'):
            expected = expected.replace(f'https://{name}.example/v1', 'http://198.51.100.7:18181/v1')
        self.assertEqual(parameters.read_text(encoding='utf-8'), expected)

    def test_a_setting_that_is_not_there_exactly_once_stops_the_run(self):
        """改了名字却照样往下走，后面看到的就是“对话答不上来”，离原因很远。"""
        for text in ('', 'MW_QWEN_API_KEY=\nMW_QWEN_API_KEY=\n', '# MW_QWEN_API_KEY=\n'):
            with self.subTest(text=text), self.assertRaisesRegex(StepFailed, 'MW_QWEN_API_KEY 应当恰好有一行'):
                install.edited(text, {'MW_QWEN_API_KEY': 'value'})

    def test_the_stand_in_gets_its_key_from_a_private_file(self):
        script = self.work.root / 'utils/ops/tests/fake_model_api.py'
        script.parent.mkdir(parents=True)
        script.write_text(FAKE_STAND_IN, encoding='utf-8')
        started, real = [], install.subprocess.Popen

        def popen(*arguments, **options):
            started.append(real(*arguments, **options))
            return started[-1]

        with mock.patch.object(install, 'UTILS', self.work.root / 'utils'), mock.patch.object(install.subprocess, 'Popen', popen):
            key = install.start_stand_in(self.work)
        self.assertEqual(started[0].wait(30), 0)
        self.assertEqual(json.loads(self.work.stand_in_log.read_text(encoding='utf-8')),
                         ['--port', '18181', '--key-file', str(self.work.stand_in_key)])
        self.assertEqual((self.work.stand_in_key.read_text(encoding='utf-8'), self.work.stand_in_key.stat().st_mode & 0o777), (key, 0o600))
        self.assertRegex(key, r'^e2e-[0-9a-f]{32}$')


class ServicesTests(unittest.TestCase):
    def compose(self):
        """调一次编排，返回 (命令, 在哪个目录, 比原来多出来的环境变量)。"""
        given = {}
        with mock.patch.dict(os.environ, {'PATH': '/bin'}, clear=True), \
                mock.patch.object(install, 'run', lambda command, **options: given.update(options, command=command)):
            install.compose(Workdir('/work'), 'ps')
        return given['command'], given['cwd'], {name: value for name, value in given['env'].items() if name != 'PATH'}

    def test_the_deployment_is_used_from_the_directory_the_installer_wrote(self):
        """叠哪几份、内存上限多少，都照装好的来：在这里另给一份，测的就不是要上线的那一套。"""
        command, directory, given = self.compose()
        self.assertEqual((command, directory), (['docker', 'compose', 'ps'], Workdir('/work').fleet / 'services'))
        self.assertEqual([name for name in given if not name.endswith('_CANARY_IMAGE')], [])

    def test_every_canary_gets_its_own_image_setting_and_only_the_gateway_has_none(self):
        """utils 的编排按服务各有一个灰度镜像变量，没给时用一个取不到的占位镜像。"""
        self.assertEqual(self.compose()[2], {f'FLEET_{service.upper().replace("-", "_")}_CANARY_IMAGE': image(service)
                                             for service in SERVICES if service != 'gateway'})

    def test_what_counts_as_a_container_that_will_not_start(self):
        fine = {'oomKilled': False, 'restarts': 0, 'status': 'running', 'health': 'starting', 'exitCode': 0}
        self.assertIsNone(install.container_problem(fine))
        self.assertIsNone(install.container_problem({**fine, 'status': 'created', 'health': ''}))
        for change, expected in (({'restarts': 2}, '重启过 2 次'), ({'oomKilled': True}, '内存'),
                                 ({'status': 'exited', 'exitCode': 1}, '退出码 1'), ({'health': ''}, '没有健康检查')):
            with self.subTest(change=change):
                self.assertIn(expected, install.container_problem({**fine, **change}))
        self.assertIn('没有这个容器', install.container_problem(None))

    def test_services_that_are_not_healthy_yet_are_named(self):
        def state(service, **change):
            return {'service': service, 'oomKilled': False, 'restarts': 0, 'status': 'running', 'health': 'healthy', 'exitCode': 0, **change}

        checks = mock.Mock(container_states=lambda docker, project: [state('user'), state('rag', health='starting'), state('ai', restarts=1)])
        with mock.patch.object(install, 'utils_checks', lambda: checks):
            self.assertEqual(install.pending_containers(None, ('user',)), '')
            self.assertEqual(install.pending_containers(None, ('user', 'rag')), 'rag（starting）')
            with self.assertRaisesRegex(StepFailed, 'ai 起不来：重启过 1 次'):
                install.pending_containers(None, ('user', 'ai'))


if __name__ == '__main__':
    unittest.main()
