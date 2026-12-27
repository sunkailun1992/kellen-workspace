"""端到端冒烟里装集群、装服务这一段的纯逻辑：清单怎么生成，什么算“起不来”，反向用例的 Pod 改了哪里。不连任何集群。"""
import contextlib
import copy
import functools
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'e2e'))
import cluster
import collect
import common
import deploy
import negative
from common import BATCHES, SERVICES, StepFailed, image, wait_until


def deployment(service, ready=0, conditions=(), name=None):
    return {'metadata': {'name': name or service},
            'spec': {'selector': {'matchLabels': {'app': service}},
                     'template': {'metadata': {'labels': {'app': service}}, 'spec': {
                         'serviceAccountName': service,
                         'containers': [{'name': service, 'env': [
                             {'name': 'APP_ENV', 'value': 'prod'},
                             {'name': 'GITHUB_NACOS_NAMESPACE', 'value': 'github-ci'},
                             {'name': 'GITHUB_NACOS_PASSWORD', 'valueFrom': {'secretKeyRef': {'name': 'fleet-nacos'}}}],
                             'startupProbe': {}, 'livenessProbe': {}, 'readinessProbe': {}}]}}},
            'status': {'readyReplicas': ready, 'conditions': list(conditions)}}


def pod(service, **status):
    return {'metadata': {'labels': {'app': service, 'pod-template-hash': 'x'}},
            'status': {'containerStatuses': [status] if status else []}}


class ManifestTests(unittest.TestCase):
    def test_the_api_listens_where_containers_outside_the_cluster_can_reach_it(self):
        self.assertEqual(cluster.cluster_config('198.51.100.7')['networking'],
                         {'apiServerAddress': '198.51.100.7', 'apiServerPort': 6443})

    def test_the_node_image_is_pinned_or_still_waiting_to_be_filled_in(self):
        self.assertRegex(cluster.NODE_IMAGE, r'^kindest/node:v1\.\d+\.\d+@sha256:([0-9a-f]{64}|<待填:.+>)$')

    def test_an_unfilled_node_image_stops_the_run_before_anything_is_created(self):
        with mock.patch.object(cluster, 'NODE_IMAGE', 'kindest/node:v1.37.0@sha256:<待填:摘要>'), \
                mock.patch.object(cluster, 'stream') as stream:
            with self.assertRaisesRegex(StepFailed, 'NODE_IMAGE'):
                cluster.create(None)
            stream.assert_not_called()

    def test_services_live_in_a_namespace_that_enforces_the_restricted_profile(self):
        namespaces = {item['metadata']['name']: item['metadata'].get('labels', {})
                      for item in cluster.setup_manifests()['items'] if item['kind'] == 'Namespace'}
        self.assertEqual(namespaces['github-ci']['pod-security.kubernetes.io/enforce'], 'restricted')

    def test_the_token_reviewer_is_out_of_reach_of_the_services(self):
        items = {item['kind']: item for item in cluster.setup_manifests()['items'] if item['kind'] != 'Namespace'}
        self.assertNotEqual(items['ServiceAccount']['metadata']['namespace'], 'github-ci')
        self.assertEqual(items['ClusterRoleBinding']['roleRef']['name'], 'system:auth-delegator')
        self.assertEqual(items['ClusterRoleBinding']['subjects'], [
            {'kind': 'ServiceAccount', **{key: items['ServiceAccount']['metadata'][key] for key in ('name', 'namespace')}}])

    def test_images_missing_from_the_node_are_named(self):
        listing = {'images': [{'repoTags': [image(service)]} for service in SERVICES if service != 'rag'] + [{'repoTags': None}]}
        self.assertEqual(cluster.missing_images(listing), ['localhost/fleet/rag:e2e'])
        self.assertEqual(len(cluster.missing_images({'images': None})), len(SERVICES))

    def test_the_forwarded_port_is_read_from_the_ipv4_line(self):
        self.assertIsNone(cluster.forwarded_port('error: lost connection'))
        self.assertEqual(cluster.forwarded_port('Forwarding from 127.0.0.1:41234 -> 7100\nForwarding from [::1]:41234 -> 7100\n'),
                         41234)


class PreflightTests(unittest.TestCase):
    """docker 换成假的：连接目标出现在 broken 里的那几次算连不上。"""

    PARAMETERS = {'MW_ADVERTISE_HOST': '198.51.100.7',
                  **{f'MW_{name}_PORT': str(port) for port, name in enumerate(cluster.MIDDLEWARE_PORTS, 9000)}}

    def preflight(self, *broken):
        self.commands = []

        def run(command, label=None, check=True):
            self.commands.append(list(command))
            failed = command[-1].endswith(broken) if broken else False
            if failed and check:
                raise StepFailed(label)
            return subprocess.CompletedProcess(command, int(failed), 'openbao-container\n', '')

        with mock.patch.object(cluster, 'run', run), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(cluster, 'middleware_parameters', lambda work: self.PARAMETERS):
            cluster.preflight(None)

    def test_every_middleware_port_is_checked_including_the_derived_one(self):
        ports = cluster.endpoints(self.PARAMETERS)
        self.assertEqual(ports['NACOS_GRPC'], ports['NACOS'] + 1000)
        self.preflight()
        dialled = [command[-1] for command in self.commands if command[:3] == ['docker', 'exec', 'fleet-e2e-control-plane']]
        self.assertEqual(dialled, [f'exec 3<>/dev/tcp/198.51.100.7/{port}' for port in ports.values()])
        self.assertEqual(len(dialled), len(cluster.MIDDLEWARE_PORTS) + 1)

    def test_all_unreachable_ports_are_named_at_once(self):
        with self.assertRaisesRegex(StepFailed, r'REDIS\(9001\)、NACOS_GRPC\(10002\)'):
            self.preflight('/9001', '/10002')

    def test_openbao_must_reach_the_api_from_its_own_network(self):
        self.preflight()
        self.assertEqual(self.commands[-1][:5], ['docker', 'run', '--rm', '--network', 'container:openbao-container'])
        self.assertEqual(self.commands[-1][-1], 'exec 3<>/dev/tcp/198.51.100.7/6443')
        with self.assertRaisesRegex(StepFailed, 'OpenBao 的网络连集群 API'):
            self.preflight('/6443')

    def test_a_missing_or_malformed_port_is_an_error(self):
        for broken in ({**self.PARAMETERS, 'MW_REDIS_PORT': ''},
                       {key: value for key, value in self.PARAMETERS.items() if key != 'MW_REDIS_PORT'}):
            with self.assertRaises(StepFailed):
                cluster.endpoints(broken)


class ChartTests(unittest.TestCase):
    def test_the_overrides_hold_only_what_this_runner_needs(self):
        overrides = deploy.chart_overrides()
        self.assertEqual(set(overrides), {'image', 'defaults', 'services'})
        self.assertEqual(overrides['defaults']['replicas'], 0)
        self.assertEqual(overrides['defaults']['resources']['limits'], {'memory': '768Mi'})
        options = overrides['services']['message'].pop('javaToolOptions')
        self.assertEqual(overrides['services'], {service: {'image': {'tag': 'e2e', 'digest': ''}} for service in SERVICES})
        # 整串替换：chart 的三个缺省参数要照抄，漏一个，message 的堆或时区就和别的服务不一样。
        self.assertEqual(options, '-XX:MaxRAMPercentage=50.0 -XX:+ExitOnOutOfMemoryError -Duser.timezone=Asia/Singapore'
                                  f' -Dlogging.file.name={deploy.ROUTE_LOG} -Dlogging.structured.format.file=ecs'
                                  ' -Dfleet.observability.enabled=true')

    def test_deployments_are_recognised_by_their_service_account(self):
        listing = {'items': [deployment(service, name='fleet-' + service) for service in SERVICES]}
        self.assertEqual(deploy.deployments_by_service(listing)['ai']['metadata']['name'], 'fleet-ai')
        listing['items'].pop()
        with self.assertRaisesRegex(StepFailed, SERVICES[-1]):
            deploy.deployments_by_service(listing)

    def test_a_canary_keeps_out_of_the_way_of_the_service_it_belongs_to(self):
        """两个 Deployment 用同一个 ServiceAccount，不能互相盖掉。"""
        listing = {'items': [deployment(service) for service in SERVICES] + [deployment('user', name='user-canary')]}
        found = deploy.deployments_by_service(listing)
        self.assertEqual([found[name]['metadata']['name'] for name in ('user', 'user-canary')], ['user', 'user-canary'])

    def test_a_canary_that_was_not_installed_is_named(self):
        with self.assertRaisesRegex(StepFailed, 'chart 没有装出 user-canary'):
            self.pending([deployment(service, ready=1) for service in SERVICES], [], ('user-canary',))

    def test_a_pod_that_is_only_slow_is_not_a_problem(self):
        for status in ({}, {'state': {'waiting': {'reason': 'ContainerCreating'}}}, {'state': {'running': {}}, 'lastState': {}}):
            with self.subTest(status=status):
                self.assertIsNone(deploy.pod_problem(pod('user', **status)))

    def test_a_pod_that_cannot_start_or_has_restarted_is_a_problem(self):
        ended = {'terminated': {'exitCode': 137, 'reason': 'OOMKilled'}}
        for status, expected in (({'state': {'waiting': {'reason': 'ImagePullBackOff'}}}, 'ImagePullBackOff'),
                                 ({'state': ended}, 'OOMKilled'),
                                 ({'state': {'running': {}}, 'lastState': ended}, '137')):
            with self.subTest(status=status):
                self.assertIn(expected, deploy.pod_problem(pod('user', **status)))

    def pending(self, deployments, pods, services):
        answers = {'deployments': {'items': deployments}, 'pods': {'items': pods}}
        with mock.patch.object(deploy, 'kubectl_json', lambda work, verb, kind: answers[kind]):
            return deploy.pending_deployments(None, services)

    def test_only_services_without_a_ready_replica_are_pending(self):
        deployments = [deployment(service, ready=service != 'rag') for service in SERVICES]
        self.assertEqual(self.pending(deployments, [pod('rag')], ('message', 'rag')), 'rag')
        self.assertEqual(self.pending(deployments, [], ('message',)), '')

    def test_a_restart_fails_the_batch_even_when_the_service_is_ready_again(self):
        deployments = [deployment(service, ready=1) for service in SERVICES]
        restarted = pod('rag', state={'running': {}}, lastState={'terminated': {'exitCode': 1, 'reason': 'Error'}})
        with self.assertRaisesRegex(StepFailed, 'rag 起不来：容器退出过，退出码 1'):
            self.pending(deployments, [restarted], ('message', 'rag'))
        self.assertEqual(self.pending(deployments, [restarted], ('message',)), '')

    def test_a_pod_rejected_by_the_restricted_profile_is_reported_with_the_reason(self):
        rejected = {'type': 'ReplicaFailure', 'status': 'True', 'message': 'violates PodSecurity "restricted:latest"'}
        deployments = [deployment(service, conditions=[rejected] if service == 'mcp' else []) for service in SERVICES]
        with self.assertRaisesRegex(StepFailed, 'mcp 起不来：.*restricted'):
            self.pending(deployments, [], ('mcp',))

    def test_the_next_batch_starts_only_after_the_previous_one_is_ready(self):
        events, answers = [], {batch: ['还没好', ''] for batch in BATCHES}

        def pending(batch):
            events.append(('问', batch))
            return answers[batch].pop(0)

        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(deploy, 'wait_until', functools.partial(wait_until, sleep=lambda seconds: None)):
            deploy.start_in_batches(lambda batch: events.append(('起', batch)), pending)
        self.assertEqual(events, [event for batch in BATCHES for event in (('起', batch), ('问', batch), ('问', batch))])


class ServerTests(unittest.TestCase):
    def test_the_operator_token_is_found_in_json_or_in_a_file_named_after_it(self):
        self.assertEqual(deploy.operator_token({'operator/init.json': json.dumps({'recovery_keys': ['k'], 'root_token': 's.a'})}), 's.a')
        self.assertEqual(deploy.operator_token({'operator/recovery-key': 'k\n', 'operator/root-token': 's.b\n'}), 's.b')
        with self.assertRaisesRegex(StepFailed, 'operator/recovery-key'):
            deploy.operator_token({'operator/recovery-key': 'k\n'})

    def test_the_memory_limit_is_overridden_in_the_key_the_file_already_uses(self):
        config = {'services': {service: {'mem_limit': '1073741824'} for service in (*SERVICES, 'user-canary')}}
        config['services']['rag'] = {'deploy': {'resources': {'limits': {'memory': '1073741824'}}}}
        services = deploy.server_override(config)['services']
        self.assertEqual((services['user'], services['user-canary']), ({'mem_limit': '768m'}, {'mem_limit': '768m'}))
        self.assertEqual(services['rag'], {'deploy': {'resources': {'limits': {'memory': '768m'}}}})
        del config['services']['rag']
        with self.assertRaisesRegex(StepFailed, 'rag'):
            deploy.server_override(config)

    def test_only_the_normal_message_instance_writes_route_records_to_a_file(self):
        services = deploy.server_override({'services': {name: {'mem_limit': '1'} for name in (*SERVICES, 'message-canary')}})['services']
        self.assertEqual([name for name, settings in services.items() if 'environment' in settings], ['message'])
        self.assertEqual(services['message'], {'mem_limit': '768m', 'environment': {
            'LOGGING_FILE_NAME': deploy.ROUTE_LOG, 'LOGGING_STRUCTURED_FORMAT_FILE': 'ecs', 'FLEET_OBSERVABILITY_ENABLED': 'true'}})

    def test_every_canary_gets_its_own_image_setting_and_only_the_gateway_has_none(self):
        """utils 的编排按服务各有一个灰度镜像变量，没给时用一个取不到的占位镜像。"""
        given = {}
        with mock.patch.object(deploy, 'run', lambda command, env, **options: given.update(env)):
            deploy.compose(common.Workdir('/work'), 'ps')
        self.assertEqual({name: value for name, value in given.items() if name.endswith('_CANARY_IMAGE')},
                         {f'FLEET_{service.upper().replace("-", "_")}_CANARY_IMAGE': image(service)
                          for service in SERVICES if service != 'gateway'})

    def test_what_counts_as_a_container_that_will_not_start(self):
        fine = {'oomKilled': False, 'restarts': 0, 'status': 'running', 'health': 'starting', 'exitCode': 0}
        self.assertIsNone(deploy.container_problem(fine))
        self.assertIsNone(deploy.container_problem({**fine, 'status': 'created', 'health': ''}))
        for change, expected in (({'restarts': 2}, '重启过 2 次'), ({'oomKilled': True}, '内存'),
                                 ({'status': 'exited', 'exitCode': 1}, '退出码 1'), ({'health': ''}, '没有健康检查')):
            with self.subTest(change=change):
                self.assertIn(expected, deploy.container_problem({**fine, **change}))
        self.assertIn('没有这个容器', deploy.container_problem(None))


class NegativeCaseTests(unittest.TestCase):
    def test_the_failing_pod_differs_from_the_real_one_only_where_it_must(self):
        original = deployment('report')
        untouched = copy.deepcopy(original)
        manifest = negative.wrong_namespace_pod(original)
        self.assertEqual(original, untouched)
        container = manifest['spec']['containers'][0]
        self.assertEqual(container['env'], [
            {'name': 'APP_ENV', 'value': 'prod'}, {'name': 'GITHUB_NACOS_NAMESPACE', 'value': 'fleet-e2e-missing'},
            {'name': 'GITHUB_NACOS_PASSWORD', 'valueFrom': {'secretKeyRef': {'name': 'fleet-nacos'}}}])
        self.assertEqual(set(container), {'name', 'env'})
        self.assertEqual((manifest['spec']['serviceAccountName'], manifest['spec']['restartPolicy']), ('report', 'Never'))
        self.assertFalse(deploy.selects(original, manifest))

    def test_the_namespace_is_added_when_the_template_does_not_spell_it_out(self):
        original = deployment('report')
        original['spec']['template']['spec']['containers'][0]['env'] = []
        self.assertEqual(negative.wrong_namespace_pod(original)['spec']['containers'][0]['env'],
                         [{'name': 'GITHUB_NACOS_NAMESPACE', 'value': 'fleet-e2e-missing'}])

    def test_only_an_exit_caused_by_a_required_import_counts(self):
        log = "Config data resource '[dataId=actuator.yaml]' via location 'nacos:actuator.yaml' does not exist"
        self.assertEqual(negative.missing_import(1, log), ['actuator.yaml'])
        self.assertEqual(negative.missing_import(0, log), [])
        self.assertEqual(negative.missing_import(137, 'Load config[dataId=actuator.yaml] success'), [])
        self.assertEqual(negative.missing_import(1, "Config data resource 'optional.yaml' does not exist"), [])

    def test_the_exit_code_is_only_known_once_the_container_has_ended(self):
        self.assertIsNone(negative.exit_code({'status': {}}))
        self.assertIsNone(negative.exit_code(pod('report', state={'running': {}})))
        self.assertEqual(negative.exit_code(pod('report', state={'terminated': {'exitCode': 1}})), 1)


class CollectTests(unittest.TestCase):
    def test_current_and_previous_logs_are_asked_for_every_pod(self):
        commands = collect.log_commands('pod/user-1\npod/rag-2\n')
        self.assertEqual(set(commands), {'logs/user-1.log', 'logs/user-1.previous.log', 'logs/rag-2.log', 'logs/rag-2.previous.log'})
        self.assertEqual(commands['logs/rag-2.previous.log'][:3], ('github-ci', 'logs', 'pod/rag-2'))
        self.assertIn('--previous', commands['logs/rag-2.previous.log'])
        self.assertNotIn('--previous', commands['logs/rag-2.log'])

    def test_no_command_prints_a_secret_object(self):
        for name, arguments in {**collect.CLUSTER_COMMANDS, **collect.log_commands('pod/user-1')}.items():
            with self.subTest(name=name):
                self.assertFalse(re.search(r'\bsecrets?\b', ' '.join(map(str, arguments))))

    def test_the_route_records_of_message_are_kept_on_both_sides(self):
        """灰度那一步没通过时要看它，而它只在容器的文件里，跟着执行器一起没了。"""
        self.assertEqual(collect.CLUSTER_COMMANDS['logs/message-routes.log'],
                         ('github-ci', 'exec', 'deployment/message', '--', 'tail', '-n', '2000', deploy.ROUTE_LOG))
        checks = mock.Mock(**{'collect.return_value': [], 'collect_containers.return_value': []})
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, FLEET_E2E_ROOT=root), \
                mock.patch.object(sys, 'argv', ['collect.py', 'server']), mock.patch.object(collect, 'utils_checks', lambda: checks), \
                mock.patch.object(collect, 'redactor', lambda work: None), contextlib.redirect_stdout(io.StringIO()):
            collect.main()
        self.assertEqual(checks.collect_containers.call_args.kwargs, {'file_logs': {'message': deploy.ROUTE_LOG}})


if __name__ == '__main__':
    unittest.main()
