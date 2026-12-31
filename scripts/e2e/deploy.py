#!/usr/bin/env python3
"""把 9 个服务装进 kind 集群，分批等到全部就绪：先写 Secret，再用 helm 装 utils 的 chart；先 0 副本，按批放大。装在一台服务器上的走
安装镜像，见 install.py。

已经确定起不来的（容器退出过、镜像取不到、Pod 建不出来）立刻报是哪个服务、什么原因，不等到超时。
"""
import json

from cluster import kubectl, kubectl_json
from common import (BATCHES, ENVIRONMENT, IMAGE_REGISTRY, IMAGE_TAG, READY_TIMEOUT_SECONDS, SERVICES, UTILS, StepFailed, Workdir,
                    guarded, run, wait_until, write_private)

RELEASE = 'fleet'
CHART = UTILS / 'ops/k8s/fleet'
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


def chart_overrides():
    """只在这台执行器上才需要的差别：用本地装进去的镜像标签；先不起副本；内存与 CPU 的申请量压到一台机器放得下；message 另写选路日志。

    内存上限不动，测的才是要上线的那一组值；服务器那边也一样。"""
    services = {service: {'image': {'tag': IMAGE_TAG, 'digest': ''}} for service in SERVICES}
    services['message']['javaToolOptions'] = ' '.join(
        (*CHART_JAVA_OPTIONS, *(f'-D{name}={value}' for name, value in ROUTE_LOGGING.items())))
    return {
        'image': {'registry': IMAGE_REGISTRY},
        'defaults': {
            'replicas': 0,
            'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}},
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


def main():
    work = Workdir.current()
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


if __name__ == '__main__':
    guarded(main)
