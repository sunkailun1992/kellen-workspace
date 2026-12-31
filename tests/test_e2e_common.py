"""端到端冒烟里不需要 Docker 与集群就能验的部分：批次、等待、遮值的失败关闭、占位输入、镜像上下文，以及工作流的不变量。"""
import contextlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'e2e'))
import common
import environment
import images
import prepare_runner
from common import StepFailed

WORKFLOW = (ROOT / '.github/workflows/e2e.yml').read_text(encoding='utf-8')
DOCUMENT = (ROOT / 'docs/e2e.md').read_text(encoding='utf-8')

# 冒充 utils 的核对脚本：记下要遮的位置，把 PRIVATE 当成唯一的私有值。
FAKE_CHECKS = '''
class Layout:
    def __init__(self, work, environment):
        self.work, self.environment = work, environment

def private_values(layout, extra):
    assert layout.environment == "github-ci" and layout.work.name == "fleet"
    return {"PRIVATE": "names:" + ",".join(path.name for path in extra)}

class Redactor:
    def __init__(self, values):
        self.values = values
    def clean(self, text):
        return text.replace("PRIVATE", "[" + self.values["PRIVATE"] + "]")
'''


class TemporaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()


class BatchTests(unittest.TestCase):
    def test_batches_cover_every_java_service_exactly_once(self):
        manifest = json.loads((ROOT / 'repos.json').read_text(encoding='utf-8'))
        declared = [repo['name'] for repo in manifest['repositories'] if repo['kind'] == 'java-service']
        self.assertEqual(sorted(common.SERVICES), sorted(declared))

    def test_user_starts_alone_gateway_starts_last_and_no_batch_is_large(self):
        self.assertEqual(common.BATCHES[0], ('user',))
        self.assertIn('gateway', common.BATCHES[-1])
        self.assertLessEqual(max(map(len, common.BATCHES)), 3)


class WaitTests(unittest.TestCase):
    """时钟与睡眠都换成假的：每睡一次就把时间往前推。"""

    def wait(self, answers, timeout):
        self.now, answers = 0, iter(answers)

        def sleep(seconds):
            self.now += seconds

        common.wait_until(lambda: next(answers), '启动', timeout, interval=5, clock=lambda: self.now, sleep=sleep)

    def test_it_returns_as_soon_as_nothing_is_pending(self):
        self.wait(['user', 'user', ''], timeout=60)
        self.assertEqual(self.now, 10)

    def test_the_timeout_says_what_was_still_missing(self):
        with self.assertRaisesRegex(StepFailed, '启动：等了 10 秒，还差 rag、mcp'):
            self.wait(['user', 'user', 'rag、mcp', ''], timeout=10)

    def test_an_error_from_the_check_ends_the_wait_at_once(self):
        def failing():
            raise StepFailed('rag 起不来')
        with self.assertRaisesRegex(StepFailed, '^rag 起不来$'):
            common.wait_until(failing, '启动', 60, sleep=lambda seconds: self.fail('不该再等'))


class CommandTests(TemporaryTests):
    def test_a_failed_command_keeps_its_output_out_of_the_summary(self):
        with self.assertRaises(StepFailed) as raised:
            common.run([sys.executable, '-c', 'import sys; print("PRIVATE"); sys.exit(3)'], label='写入 Secret')
        self.assertEqual(str(raised.exception), '写入 Secret 失败（退出码 3）')
        self.assertIn('PRIVATE', raised.exception.detail)

    def test_an_expected_failure_is_returned_when_not_checked(self):
        self.assertEqual(common.run([sys.executable, '-c', 'raise SystemExit(4)'], check=False).returncode, 4)

    def test_private_files_are_0600_even_when_they_replace_an_open_one(self):
        path = self.base / 'nested' / 'seed.json'
        path.parent.mkdir()
        path.write_text('old')
        path.chmod(0o644)
        common.write_private(path, '新内容')
        self.assertEqual((path.read_text(encoding='utf-8'), path.stat().st_mode & 0o777), ('新内容', 0o600))

    def test_the_working_directory_must_be_given_as_an_absolute_path(self):
        for value in ('', 'relative/path'):
            with self.subTest(value=value), mock.patch.dict('os.environ', {'FLEET_E2E_ROOT': value}):
                with self.assertRaisesRegex(StepFailed, 'FLEET_E2E_ROOT'):
                    common.Workdir.current()


class RedactionTests(TemporaryTests):
    """遮值规则在 utils 里；这里钉住的是接得对不对，以及接不上时什么都不显示。"""

    def setUp(self):
        super().setUp()
        checks = self.base / 'utils' / 'ops' / 'tests'
        checks.mkdir(parents=True)
        self.checks = checks / 'rehearsal_checks.py'
        for patch in (mock.patch.object(common, 'UTILS', self.base / 'utils'), mock.patch.object(sys, 'path', list(sys.path)),
                      mock.patch.dict(sys.modules), mock.patch.dict('os.environ', {'FLEET_E2E_ROOT': str(self.base / 'run')})):
            patch.start()
            self.addCleanup(patch.stop)
        sys.modules.pop('rehearsal_checks', None)

    def failure_output(self):
        def failing():
            raise StepFailed('helm 装 chart 失败（退出码 1）', 'value PRIVATE in output')
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            common.guarded(failing)
        self.assertEqual(raised.exception.code, 1)
        return errors.getvalue()

    def test_details_are_redacted_with_everything_private_that_is_kept_outside_the_installation(self):
        """两个测试用户、审核令牌、管理员改好的口令、模型替身的密钥。安装目录里的那些，utils 自己会算进去。"""
        self.checks.write_text(FAKE_CHECKS, encoding='utf-8')
        self.assertEqual(self.failure_output(), '没有通过：helm 装 chart 失败（退出码 1）\n'
                                                'value [names:seed.json,canary-seed.json,reviewer.jwt,password,key] in output\n')

    def test_details_are_withheld_when_utils_is_not_there(self):
        output = self.failure_output()
        self.assertIn('细节没有显示：遮值清单读不全，ModuleNotFoundError', output)
        self.assertNotIn('PRIVATE', output)

    def test_details_are_withheld_when_a_private_file_cannot_be_read(self):
        self.checks.write_text(FAKE_CHECKS.replace(
            'return {"PRIVATE"', 'raise RuntimeError("列不出 operator")\n    return {"PRIVATE"'), encoding='utf-8')
        output = self.failure_output()
        self.assertIn('细节没有显示：遮值清单读不全，RuntimeError', output)
        self.assertNotIn('PRIVATE', output)


class AddressTests(unittest.TestCase):
    def test_the_address_is_the_one_this_machine_sends_from(self):
        self.assertEqual(common.route_source(
            '192.0.2.1 via 198.51.100.1 dev eth0 src 198.51.100.7 uid 1001 \n    cache \n'), '198.51.100.7')
        with self.assertRaises(StepFailed):
            common.route_source('unreachable 192.0.2.1\n')


class EnvironmentTests(unittest.TestCase):
    def test_every_placeholder_is_passed_on_and_openbao_is_told_about_the_cluster(self):
        work = common.Workdir('/work')
        arguments = environment.fresh_arguments('198.51.100.7', work, 'https://198.51.100.7:6443')
        self.assertEqual(arguments[:9], ['--env', 'github-ci', '--host-type', 'linux', '--advertise-host', '198.51.100.7',
                                         '--work-dir', str(work.fleet), '--set'])
        given = {arguments[index + 1] for index, name in enumerate(arguments) if name == '--set'}
        self.assertEqual(given, {f'{name}={value}' for name, value in environment.PLACEHOLDER_INPUTS.items()})
        self.assertEqual(arguments[-9:], [
            '--kubernetes-auth', '--kubernetes-host', 'https://198.51.100.7:6443', '--kubernetes-ca-file', str(work.cluster_ca),
            '--token-reviewer-jwt-file', str(work.reviewer_token), '--kubernetes-namespace', 'github-ci'])

    def test_placeholders_can_never_reach_a_real_service(self):
        for name, value in environment.PLACEHOLDER_INPUTS.items():
            with self.subTest(name=name):
                self.assertTrue(value.endswith('.invalid') or value == environment.NO_MODEL_KEY)

    def test_middleware_addresses_are_left_to_utils(self):
        """中间件的主机与端口是派生键：utils 的 bootstrap.py env-file 见到用 --set 给它们就以 2 退出。"""
        for name in environment.PLACEHOLDER_INPUTS:
            with self.subTest(name=name):
                self.assertNotRegex(name, r'_(HOST|PORT|SERVER_ADDR|ISSUER_URI)$|^GITHUB_OPENBAO_URI$')

    def test_every_placeholder_is_declared_in_the_document(self):
        for name in environment.PLACEHOLDER_INPUTS:
            with self.subTest(name=name):
                self.assertIn(f'`{name}`', DOCUMENT)


class ImageTests(TemporaryTests):
    def test_the_deployable_jar_must_be_unique(self):
        for name in ('user.jar', 'user-plain.jar', 'user-test-fixtures.jar'):
            (self.base / name).touch()
        self.assertEqual(images.bootable_jar(self.base).name, 'user.jar')
        (self.base / 'user-1.0.jar').touch()
        with self.assertRaisesRegex(StepFailed, '实际 2 个'):
            images.bootable_jar(self.base)

    def test_the_build_context_holds_the_renamed_jar_and_the_agent_files(self):
        jar, agent, context = self.base / 'user.jar', self.base / 'runtime', self.base / 'context'
        jar.write_bytes(b'jar')
        agent.mkdir()
        (agent / 'SHA256SUMS').write_text('sums')
        context.mkdir()
        images.prepare_context(jar, agent, context)
        self.assertEqual({str(path.relative_to(context)) for path in context.rglob('*') if path.is_file()},
                         {'application.jar', 'otel/SHA256SUMS'})

    def record(self, name):
        """记下 images 里这个函数每次收到的命令，不真的跑。"""
        commands = []
        patch = mock.patch.object(images, name, lambda command, **options: commands.append([str(part) for part in command]))
        patch.start()
        self.addCleanup(patch.stop)
        return commands

    def test_everything_a_server_needs_is_built_from_the_checkout(self):
        """安装镜像、管理后台、引擎与 OCR 也从源码构建：从镜像仓库拉的，验的就不是这个分支。"""
        services = [mock.patch.object(images, name, value) for name, value in (
            ('SERVICES', ()), ('BUNDLES', {'server': ('fleet-installer', 'admin-web')}), ('UTILS', self.base / 'utils'))]
        for patch in services:
            patch.start()
            self.addCleanup(patch.stop)
        built, saved, work = self.record('stream'), self.record('run'), common.Workdir(self.base)
        work.images.mkdir()
        work.archive('server').touch()   # 打包那条命令是假的，后面要看它多大
        with contextlib.redirect_stdout(io.StringIO()):
            images.build(work)
        contexts = {command[command.index('--tag') + 1]: (command[command.index('--file') + 1], command[-1]) for command in built}
        root = images.WORKSPACE
        self.assertEqual(contexts, {
            'localhost/fleet/fleet-installer:e2e': (str(root / 'utils/ops/installer/Dockerfile'), str(root / 'utils')),
            'localhost/fleet/admin-web:e2e': (str(root / 'admin-web/Dockerfile'), str(root / 'admin-web')),
            'localhost/fleet/rag-engine:e2e': (str(root / 'rag/engine/Dockerfile'), str(root / 'rag/engine')),
            'localhost/fleet/rag-ocr:e2e': (str(root / 'rag/engine/ocr/Dockerfile'), str(root / 'rag/engine/ocr'))})
        installer = next(command for command in built if 'localhost/fleet/fleet-installer:e2e' in command)
        self.assertEqual(installer[installer.index('--build-arg') + 1], 'MAVEN_CENTRAL_MIRROR')
        self.assertEqual([command[-2:] for command in saved], [['localhost/fleet/fleet-installer:e2e', 'localhost/fleet/admin-web:e2e']])

    def test_every_image_is_in_exactly_one_bundle(self):
        packed = [name for names in images.BUNDLES.values() for name in names]
        self.assertEqual(sorted(packed), sorted((*common.SERVICES, *images.OTHERS)))

    def test_only_the_bundles_asked_for_are_loaded(self):
        commands, work = self.record('run'), common.Workdir(self.base)
        work.images.mkdir()
        for bundle in images.BUNDLES:
            work.archive(bundle).touch()
        with contextlib.redirect_stdout(io.StringIO()):
            images.load(work, ('server',))
        self.assertEqual(commands[0], ['docker', 'image', 'load', '--input', str(work.archive('server'))])
        self.assertEqual([command[-1] for command in commands[1:]], [common.image(name) for name in images.BUNDLES['server']])
        # 装完就删：几个包加起来有好几个 GB，磁盘还要留给后面。
        self.assertEqual(sorted(path.name for path in work.images.iterdir()), ['rag.tar', 'services.tar'])


class RunnerTests(unittest.TestCase):
    def test_the_cleanup_refuses_to_run_anywhere_but_on_a_hosted_runner(self):
        for variables in ({}, {'GITHUB_ACTIONS': 'true'}, {'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'self-hosted'}):
            with self.subTest(variables=variables), mock.patch.dict('os.environ', variables, clear=True), \
                    mock.patch.object(prepare_runner, 'run') as run:
                with self.assertRaisesRegex(StepFailed, 'GitHub 托管'):
                    prepare_runner.main()
                run.assert_not_called()


class WorkflowTests(unittest.TestCase):
    def test_actions_are_pinned_to_full_commits(self):
        references = re.findall(r'^\s*(?:- )?uses: (\S+)', WORKFLOW, re.M)
        self.assertGreater(len(references), 0)
        for reference in references:
            with self.subTest(reference=reference):
                self.assertRegex(reference, r'@[0-9a-f]{40}$|^<待填:.+@.+>$')

    def test_inputs_reach_the_shell_only_through_the_environment(self):
        """`run` 里不出现任何 ${{ }}：分支名是外面给的，直接拼进命令就能改写命令。"""
        lines, inside = WORKFLOW.splitlines(), None
        for number, line in enumerate(lines, 1):
            indent = len(line) - len(line.lstrip())
            if inside is not None and line.strip() and indent <= inside:
                inside = None
            if re.match(r'\s*(?:- )?run:', line):
                inside = indent
            if inside is not None:
                self.assertNotIn('${{', line, f'第 {number} 行')

    def test_every_script_it_calls_exists(self):
        scripts = set(re.findall(r'scripts/e2e/\w+\.py', WORKFLOW))
        self.assertGreater(len(scripts), 0)
        self.assertEqual([script for script in scripts if not (ROOT / script).is_file()], [])

    @staticmethod
    def jobs():
        """任务名对应它那一段正文。"""
        parts = re.split(r'(?m)^  (\w+):\n(?=    name: )', WORKFLOW.partition('\njobs:\n')[2])
        return dict(zip(parts[1::2], parts[2::2]))

    def test_every_deployment_uses_the_utils_commit_the_images_were_built_from(self):
        jobs = self.jobs()
        self.assertEqual(list(jobs), ['build', 'kind', 'server', 'rag'])
        for name in ('kind', 'server', 'rag'):
            with self.subTest(job=name):
                self.assertIn('    needs: build\n', jobs[name])
                self.assertIn('UTILS_COMMIT: ${{ needs.build.outputs.utils-commit }}\n', jobs[name])
                self.assertIn('git -C utils checkout --quiet --detach "$UTILS_COMMIT"\n', jobs[name])

    def test_a_server_is_installed_with_nothing_but_docker(self):
        """说明里写的是“只装了 Docker 的服务器”：流水线里多装了 Java 或 Terraform，少了哪样就看不出来。"""
        for name in ('server', 'rag'):
            with self.subTest(job=name):
                job = self.jobs()[name]
                self.assertEqual(set(re.findall(r'uses: (\S+?)@', job)),
                                 {'actions/checkout', 'actions/download-artifact', 'actions/upload-artifact'})
                self.assertIn(f'scripts/e2e/install.py {name}\n', job)

    def test_each_deployment_is_walked_through_to_the_end(self):
        """少了哪一步流水线都照样是绿的，而 docs/e2e.md 里写着验过：三个任务各跑哪些脚本、先后怎样，在这里钉住。收集现场的不算。"""
        walked = {
            'kind': ['prepare_runner.py', 'cluster.py create', 'environment.py', 'cluster.py preflight', 'cluster.py load-images', 'deploy.py',
                     'smoke.py kind', 'negative.py', 'canary.py kind'],
            'server': ['prepare_runner.py', 'images.py load services server', 'install.py server', 'rehearsal_login.py', 'smoke.py server', 'canary.py server'],
            'rag': ['prepare_runner.py', 'images.py load services server rag', 'install.py rag', 'rehearsal_login.py', 'install.py models', 'rehearsal_use.py'],
        }
        for name, scripts in walked.items():
            with self.subTest(job=name):
                called = re.findall(r'python3 (?:scripts/e2e|utils/ops/tests)/(\w+\.py(?: [a-z][a-z -]*)?)', self.jobs()[name])
                self.assertEqual([script.strip() for script in called if not script.startswith('collect.py')], scripts)

    def test_each_deployment_loads_the_images_it_needs(self):
        """上传的名字、下载的写法、装进去的包，三处要对得上。"""
        uploaded = re.findall(r'          name: images-(\w+)\n          path: \$\{\{ runner\.temp \}\}/e2e/images/(\w+)\.tar\n', self.jobs()['build'])
        self.assertEqual(uploaded, [(name, name) for name in images.BUNDLES])
        for name, pattern, bundles in (('server', 'images-{services,server}', 'services server'), ('rag', 'images-*', 'services server rag')):
            with self.subTest(job=name):
                self.assertIn(f'pattern: "{pattern}"\n', self.jobs()[name])
                self.assertIn(f'scripts/e2e/images.py load {bundles}\n', self.jobs()[name])
        self.assertIn('          name: images-services\n', self.jobs()['kind'])

    def test_a_job_outlasts_its_steps(self):
        """整个任务超时算取消，收集日志的几步就不会跑了。"""
        for name, job in self.jobs().items():
            whole, *steps = (int(minutes) for minutes in re.findall(r'(?m)^ +timeout-minutes: (\d+)$', job))
            with self.subTest(job=name):
                self.assertGreater(whole, sum(steps))

    def test_it_needs_no_repository_secrets(self):
        self.assertNotIn('secrets.', WORKFLOW)
        self.assertRegex(WORKFLOW, r'(?m)^permissions:\n  contents: read$')


if __name__ == '__main__':
    unittest.main()
