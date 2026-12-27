#!/usr/bin/env python3
"""把 9 个服务装起来，分批等到全部就绪。

  kind     先写 Secret，再用 helm 装 utils 的 chart；先 0 副本，按批放大
  server   给每个服务登记 AppRole 身份，再用 utils 的服务器编排按批启动

已经确定起不来的（容器退出过、镜像取不到、Pod 建不出来）立刻报是哪个服务、什么原因，不等到超时。
"""
import argparse
import json
import os
import sys

from cluster import kubectl, kubectl_json
from common import (BATCHES, ENVIRONMENT, IMAGE_REGISTRY, IMAGE_TAG, MEMORY_LIMIT_MIB, READY_TIMEOUT_SECONDS, SERVICES, UTILS,
                    StepFailed, Workdir, environment_values, guarded, image, run, utils_checks, wait_until, write_private)

RELEASE = 'fleet'
CHART = UTILS / 'ops/k8s/fleet'
SERVICES_PROJECT = 'fleet-services'
SERVICES_COMPOSE = UTILS / 'ops/compose/services/compose.yaml'
# 镜像里固定的运行用户；fleet-identity 要求身份目录恰好属于它。
SERVICE_USER = '10001:10001'
# 出现这些原因就不会自己好了。
FATAL_REASONS = {'CrashLoopBackOff', 'CreateContainerConfigError', 'CreateContainerError', 'ErrImageNeverPull', 'ErrImagePull',
                 'ImagePullBackOff', 'InvalidImageName', 'RunContainerError'}
# 正常的 message 另写一份结构化日志，灰度那一步从里面看它去 user 的 Dubbo 调用选了哪种实例；控制台那份是普通文本，没有选路字段。
ROUTE_LOG = '/tmp/routes.json'
ROUTE_LOGGING = {'logging.file.name': ROUTE_LOG, 'logging.structured.format.file': 'ecs', 'fleet.observability.enabled': 'true'}
# chart 里 defaults.javaToolOptions 的缺省值。服务自己写了就整串替换，所以要照抄一遍再往后加。
CHART_JAVA_OPTIONS = ('-XX:MaxRAMPercentage=50.0', '-XX:+ExitOnOutOfMemoryError', '-Duser.timezone=Asia/Singapore')


def start_in_batches(start, pending):
    """逐批启动，上一批全部就绪才起下一批。"""
    for batch in BATCHES:
        start(batch)
        wait_until(lambda: pending(batch), '、'.join(batch), READY_TIMEOUT_SECONDS)
        print('已就绪：' + '、'.join(batch))


# ---------- kind ----------

def chart_overrides():
    """只在这台执行器上才需要的差别：用本地装进去的镜像标签；先不起副本；内存与 CPU 请求压到一台机器放得下；message 另写选路日志。"""
    services = {service: {'image': {'tag': IMAGE_TAG, 'digest': ''}} for service in SERVICES}
    services['message']['javaToolOptions'] = ' '.join(
        (*CHART_JAVA_OPTIONS, *(f'-D{name}={value}' for name, value in ROUTE_LOGGING.items())))
    return {
        'image': {'registry': IMAGE_REGISTRY},
        'defaults': {
            'replicas': 0,
            'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'memory': f'{MEMORY_LIMIT_MIB}Mi'}},
        },
        'services': services,
    }


def deployments_by_service(listing):
    """按 ServiceAccount 认出每个服务的 Deployment：OpenBao 的角色绑的就是这个名字，Deployment 叫什么由 chart 定。

    灰度实例与正常实例用同一个 ServiceAccount，另按自己的名字 <服务>-canary 收，不占正常实例的位置。"""
    found, canaries = {}, {}
    for item in listing['items']:
        name = item['metadata']['name']
        if name.endswith('-canary'):
            canaries[name] = item
        else:
            found[item['spec']['template']['spec'].get('serviceAccountName')] = item
    missing = [service for service in SERVICES if service not in found]
    if missing:
        raise StepFailed('chart 没有装出这些服务：' + '、'.join(missing))
    return {**{service: found[service] for service in SERVICES}, **canaries}


def selects(deployment, pod):
    labels = pod['metadata'].get('labels') or {}
    return all(labels.get(key) == value for key, value in deployment['spec']['selector']['matchLabels'].items())


def deployment_problem(deployment):
    """Pod 建不出来的原因，例如被 restricted 拦下。"""
    for condition in (deployment.get('status') or {}).get('conditions') or []:
        if condition.get('type') == 'ReplicaFailure' and condition.get('status') == 'True':
            return 'Pod 建不出来：' + condition.get('message', '')
    return None


def pod_problem(pod):
    """Pod 已经起不来的原因；还在正常启动就返回空。重启过一次也算没起来：冒烟要的是一次启动成功。"""
    for status in (pod.get('status') or {}).get('containerStatuses') or []:
        state = status.get('state') or {}
        ended = state.get('terminated') or (status.get('lastState') or {}).get('terminated')
        if ended:
            return f'容器退出过，退出码 {ended.get("exitCode")}（{ended.get("reason")}）'
        reason = (state.get('waiting') or {}).get('reason')
        if reason in FATAL_REASONS:
            return reason
    return None


def pending_deployments(work, services):
    """还没就绪的服务，都就绪了返回空串；确定起不来的抛错。"""
    deployments = deployments_by_service(kubectl_json(work, 'get', 'deployments'))
    pods = kubectl_json(work, 'get', 'pods')['items']
    waiting = []
    for service in services:
        deployment = deployments.get(service)
        if deployment is None:
            raise StepFailed(f'chart 没有装出 {service}')
        own = [pod for pod in pods if selects(deployment, pod)]
        problem = deployment_problem(deployment) or next(filter(None, map(pod_problem, own)), None)
        if problem:
            raise StepFailed(f'{service} 起不来：{problem}')
        if (deployment.get('status') or {}).get('readyReplicas', 0) < 1:
            waiting.append(service)
    return '、'.join(waiting)


def install_chart(work, overrides):
    """装上 chart，已经装过就更新；overrides 盖在 utils 裁好的值文件上面。"""
    file = work.kube / 'overrides.json'
    write_private(file, json.dumps(overrides))
    run(['helm', 'upgrade', '--install', RELEASE, CHART, '--kubeconfig', work.kubeconfig, '--namespace', ENVIRONMENT,
         '--values', work.service_env / 'k8s/values.yaml', '--values', file], label='helm 装 chart')


def deploy_kind(work):
    # 服务端应用：不会把 Secret 的内容再抄一份进 last-applied 注解。
    kubectl(work, 'apply', '--server-side', f'--filename={work.service_env / "k8s/secrets.yaml"}', label='写入 Secret')
    install_chart(work, chart_overrides())
    names = {service: item['metadata']['name']
             for service, item in deployments_by_service(kubectl_json(work, 'get', 'deployments')).items()}
    # 上面已经要了 0 副本；chart 如果把 0 当成“没给”退回缺省值，这里再压一次，分批才算数。
    kubectl(work, 'scale', 'deployment', *names.values(), '--replicas=0')
    start_in_batches(
        lambda batch: kubectl(work, 'scale', 'deployment', *(names[service] for service in batch), '--replicas=1'),
        lambda batch: pending_deployments(work, batch))


# ---------- server ----------

def operator_token(files):
    """OpenBao 初始化产出里的管理令牌：JSON 里的 root_token，或者名字里有 root 与 token 的单值文件。"""
    for text in files.values():
        try:
            document = json.loads(text)
        except ValueError:
            continue
        if isinstance(document, dict) and document.get('root_token'):
            return document['root_token']
    for name, text in files.items():
        if 'root' in name.lower() and 'token' in name.lower() and len(text.split()) == 1:
            return text.strip()
    raise StepFailed('OpenBao 的初始化产出里没有管理令牌，现有文件：' + ('、'.join(sorted(files)) or '一个都没有'))


def server_override(config):
    """叠在服务器编排上的差别：每个实例的内存上限，灰度实例也算；正常的 message 另写选路日志。

    上限原来写在哪个键就覆盖哪个键：两个键同时有值而不相等，Compose 会拒绝。环境变量按名字并进编排里原有的。"""
    missing = [service for service in SERVICES if service not in config.get('services', {})]
    if missing:
        raise StepFailed('服务器编排里没有这些服务：' + '、'.join(missing))
    limit = f'{MEMORY_LIMIT_MIB}m'
    services = {}
    for service, settings in config['services'].items():
        limits = ((settings.get('deploy') or {}).get('resources') or {}).get('limits') or {}
        services[service] = ({'deploy': {'resources': {'limits': {'memory': limit}}}} if 'memory' in limits
                             else {'mem_limit': limit})
    services['message']['environment'] = {name.replace('.', '_').upper(): value for name, value in ROUTE_LOGGING.items()}
    return {'services': services}


def compose(work, *arguments, **options):
    """调服务器编排。五个变量加上每个灰度实例各自的镜像，就是 utils/ops/compose/services 对外的全部参数。

    灰度实例要带 --profile canary 才会出现；这里只验证分流，所以用的是和正常实例同一个镜像。"""
    override = work.server / 'override.json'
    files = ['--file', SERVICES_COMPOSE, *(['--file', override] if override.exists() else [])]
    environment = {**os.environ, 'FLEET_IMAGE_REGISTRY': IMAGE_REGISTRY, 'FLEET_IMAGE_TAG': IMAGE_TAG,
                   'FLEET_SERVICE_ENV_DIR': str(work.service_env / 'compose'), 'FLEET_IDENTITY_ROOT': str(work.identity),
                   'FLEET_EXTRA_CA_FILE': str(work.public / 'bootstrap-ca.pem'),
                   **{f'FLEET_{service.upper().replace("-", "_")}_CANARY_IMAGE': image(service)
                      for service in SERVICES if service != 'gateway'}}
    return run(['docker', 'compose', '--project-name', SERVICES_PROJECT, *files, *arguments], env=environment, **options)


def container_problem(state):
    """容器已经起不来的原因；还在正常启动就返回空。state 是 utils 的 container_state 给的那几项。"""
    if state is None:
        return '没有这个容器'
    if state['oomKilled']:
        return '内存超过上限被结束'
    if state['restarts']:
        return f'重启过 {state["restarts"]} 次'
    if state['status'] not in ('created', 'running'):
        return f'容器已是 {state["status"]}，退出码 {state["exitCode"]}'
    if state['status'] == 'running' and not state['health']:
        return '编排里没有健康检查，判断不了是不是就绪'
    return None


def pending_containers(work, services):
    """还没健康的服务，都健康了返回空串；确定起不来的抛错。"""
    checks = utils_checks()
    states = {state['service']: state for state in checks.container_states(checks.Docker(), SERVICES_PROJECT)}
    waiting = []
    for service in services:
        problem = container_problem(states.get(service))
        if problem:
            raise StepFailed(f'{service} 起不来：{problem}')
        if states[service]['health'] != 'healthy':
            waiting.append(f'{service}（{states[service]["health"]}）')
    return '、'.join(waiting)


def register_identities(work):
    """用 OpenBao 的管理令牌给 9 个服务各领一份 AppRole 凭据；令牌只在这一步落盘，用完就删。"""
    token = work.server / 'openbao-token'
    write_private(token, operator_token(utils_checks().read_private_tree(work.operator)))
    try:
        # 身份目录要改成镜像里的运行用户所有，所以用 root 跑。
        run(['sudo', '-n', sys.executable, UTILS / 'ops/openbao/enroll_service.py', '--trust-domain', ENVIRONMENT,
             *(part for service in SERVICES for part in ('--service', service)),
             '--identity-root', work.identity, '--addr', environment_values(work)['GITHUB_OPENBAO_URI'],
             '--ca-file', work.public / 'trust-bundle.pem', '--token-file', token, '--owner', SERVICE_USER],
            label='登记服务身份')
    finally:
        token.unlink()


def deploy_server(work):
    register_identities(work)
    config = json.loads(compose(work, '--profile', 'canary', 'config', '--format', 'json', label='读服务器编排').stdout)
    write_private(work.server / 'override.json', json.dumps(server_override(config)))
    start_in_batches(lambda batch: compose(work, 'up', '--detach', '--no-deps', *batch, label='启动 ' + '、'.join(batch)),
                     lambda batch: pending_containers(work, batch))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('target', choices=('kind', 'server'))
    {'kind': deploy_kind, 'server': deploy_server}[parser.parse_args().target](Workdir.current())


if __name__ == '__main__':
    guarded(main)
