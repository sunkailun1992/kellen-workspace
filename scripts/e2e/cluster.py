#!/usr/bin/env python3
"""冒烟用的一次性 kind 集群。

  create       建集群、服务用的命名空间，以及给 OpenBao 审核令牌的账号（在装中间件之前跑，OpenBao 要知道集群在哪）
  preflight    试连两个方向：集群节点到每个中间件端口，OpenBao 回到集群 API（在装中间件之后跑）。
               连不通时在这里就说清楚，不等 9 个服务一起报错
  load-images  把打包好的镜像装进节点，并核对一个不少
"""
import argparse
import base64
import json
import re
import subprocess

from common import (ENVIRONMENT, SERVICES, StepFailed, Workdir, guarded, image, middleware_parameters, middleware_project, run,
                    stream, wait_until, write_private)
from environment import primary_address

CLUSTER = 'fleet-e2e'
NODE = CLUSTER + '-control-plane'
API_PORT = 6443
# 节点镜像与 kind 的版本配套，摘要取该版本 kind 发布说明里列的那一个；换版本时两样一起换。
NODE_IMAGE = 'kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5'
REVIEWER = 'openbao-token-reviewer'
REVIEWER_NAMESPACE = 'fleet-token-review'
MIDDLEWARE_PORTS = ('POSTGRES', 'REDIS', 'NACOS', 'ROCKETMQ_NAMESRV', 'ROCKETMQ_BROKER', 'SEATA', 'KEYCLOAK', 'OPENBAO')


# ---------- 清单 ----------

def cluster_config(address):
    """kind 的集群配置（JSON 就是合法的 YAML）。

    API 监听在执行器主网卡的地址上：OpenBao 跑在集群外的容器里，要连回来做 TokenReview，缺省的 127.0.0.1 它够不着。
    kind 会把 apiServerAddress 写进 API 证书的 SAN，不用再给 certSANs。"""
    return {
        'kind': 'Cluster',
        'apiVersion': 'kind.x-k8s.io/v1alpha4',
        'networking': {'apiServerAddress': address, 'apiServerPort': API_PORT},
        'nodes': [{'role': 'control-plane'}],
    }


def setup_manifests():
    """服务用的命名空间与审核账号。

    命名空间强制 restricted：不合格的 Pod 直接建不出来。审核账号放在单独的命名空间，业务 Pod 挂不到它的令牌。"""
    return {'apiVersion': 'v1', 'kind': 'List', 'items': [
        {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': ENVIRONMENT, 'labels': {
            'pod-security.kubernetes.io/enforce': 'restricted',
            'pod-security.kubernetes.io/enforce-version': 'latest'}}},
        {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': REVIEWER_NAMESPACE}},
        {'apiVersion': 'v1', 'kind': 'ServiceAccount',
         'metadata': {'name': REVIEWER, 'namespace': REVIEWER_NAMESPACE}, 'automountServiceAccountToken': False},
        {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'ClusterRoleBinding', 'metadata': {'name': REVIEWER},
         'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole', 'name': 'system:auth-delegator'},
         'subjects': [{'kind': 'ServiceAccount', 'name': REVIEWER, 'namespace': REVIEWER_NAMESPACE}]},
    ]}


def endpoints(parameters):
    """集群里的服务要连的中间件端口，都在同一个对外地址上。Nacos 的 gRPC 口固定是主端口加 1000。"""
    try:
        ports = {name: int(parameters[f'MW_{name}_PORT']) for name in MIDDLEWARE_PORTS}
    except (KeyError, ValueError) as error:
        raise StepFailed(f'中间件参数文件里的端口缺少或写错：{error}') from None
    return {**ports, 'NACOS_GRPC': ports['NACOS'] + 1000}


def missing_images(listing):
    """节点里还没有的服务镜像；listing 是 `crictl images -o json` 的输出。"""
    present = {tag for item in listing.get('images') or [] for tag in item.get('repoTags') or []}
    return [image(service) for service in SERVICES if image(service) not in present]


# ---------- kubectl ----------

def kubectl(work, *arguments, namespace=ENVIRONMENT, label=None, **options):
    scope = ['--namespace', namespace] if namespace else []
    return run(['kubectl', '--kubeconfig', work.kubeconfig, *scope, *arguments],
               label=label or 'kubectl ' + ' '.join(map(str, arguments[:2])), **options)


def kubectl_json(work, *arguments, **options):
    return json.loads(kubectl(work, *arguments, '--output=json', **options).stdout)


def service_account_token(work, account, duration, namespace=ENVIRONMENT, audience=None):
    audiences = [f'--audience={audience}'] if audience else []
    return kubectl(work, 'create', 'token', account, f'--duration={duration}', *audiences,
                   namespace=namespace, label=f'取 {account} 的令牌').stdout.strip()


def api_server(work):
    """集群外访问 API 的地址，取自 kind 写的 kubeconfig。"""
    return json.loads(kubectl(work, 'config', 'view', '--minify', '--output=json', namespace=None).stdout
                      )['clusters'][0]['cluster']['server']


def forwarded_port(text):
    found = re.search(r'Forwarding from 127\.0\.0\.1:(\d+) -> ', text)
    return int(found.group(1)) if found else None


class PortForward:
    """`kubectl port-forward` 到一个随机的本地端口；进入时给出端口号，退出时只结束自己起的这个进程。"""

    def __init__(self, work, resource, port):
        self.work, self.resource, self.port = work, resource, port
        self.log = work.kube / f'port-forward-{resource.replace("/", "-")}.log'
        self.local = None

    def __enter__(self):
        with open(self.log, 'wb') as output:
            self.process = subprocess.Popen(
                ['kubectl', '--kubeconfig', str(self.work.kubeconfig), '--namespace', ENVIRONMENT, 'port-forward',
                 '--address=127.0.0.1', self.resource, f':{self.port}'],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
        try:
            wait_until(self._pending, f'到 {self.resource} 的端口转发', 60, interval=0.5)
        except BaseException:
            self._stop()
            raise
        return self.local

    def _pending(self):
        text = self.log.read_text(encoding='utf-8', errors='replace')
        if self.process.poll() is not None:
            raise StepFailed(f'到 {self.resource} 的端口转发退出了', text)
        self.local = forwarded_port(text)
        return None if self.local else '本地端口'

    def _stop(self):
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def __exit__(self, *unused):
        self._stop()


# ---------- 三个动作 ----------

def create(work):
    if '<待填' in NODE_IMAGE:
        raise StepFailed('cluster.py 的 NODE_IMAGE 还没有填节点镜像的摘要')
    config = work.kube / 'cluster.json'
    write_private(config, json.dumps(cluster_config(primary_address())))
    stream(['kind', 'create', 'cluster', '--name', CLUSTER, '--image', NODE_IMAGE, '--config', config,
            '--kubeconfig', work.kubeconfig, '--wait', '180s'], label='建 kind 集群')
    kubectl(work, 'apply', '--filename=-', namespace=None, input=json.dumps(setup_manifests()), label='建命名空间与审核账号')
    cluster = json.loads(kubectl(work, 'config', 'view', '--minify', '--raw', '--output=json',
                                 namespace=None).stdout)['clusters'][0]['cluster']
    work.cluster_ca.write_bytes(base64.b64decode(cluster['certificate-authority-data']))
    write_private(work.reviewer_token, service_account_token(work, REVIEWER, '4h', namespace=REVIEWER_NAMESPACE))
    print(f'集群已就绪，命名空间 {ENVIRONMENT} 按 restricted 强制')


def dial(address, port):
    """在容器里试连一个 TCP 端口，最多等 5 秒。用 bash 自带的 /dev/tcp：节点镜像里有 bash，不一定有 nc。"""
    return 'timeout', '5', 'bash', '-c', f'exec 3<>/dev/tcp/{address}/{port}'


def preflight(work):
    parameters = middleware_parameters(work)
    address = parameters.get('MW_ADVERTISE_HOST', '')
    unreachable = [f'{name}({port})' for name, port in endpoints(parameters).items()
                   if run(['docker', 'exec', NODE, *dial(address, port)], check=False).returncode]
    if unreachable:
        raise StepFailed('集群节点连不上中间件：' + '、'.join(unreachable) + '。先看 Docker 有没有关掉 userland-proxy')
    print('集群节点连得上全部中间件端口')
    openbao = run(['docker', 'ps', '--quiet', '--filter', 'label=com.docker.compose.project=' + middleware_project(parameters),
                   '--filter', 'label=com.docker.compose.service=openbao'], label='找 OpenBao 容器').stdout.strip()
    # 用已经在本机的节点镜像起一个临时容器，共用 OpenBao 的网络：走的路由和 OpenBao 自己连出去时一样。
    program, *arguments = dial(address, API_PORT)
    run(['docker', 'run', '--rm', '--network', f'container:{openbao}', '--entrypoint', program, NODE_IMAGE, *arguments],
        label='从 OpenBao 的网络连集群 API')
    print('OpenBao 连得上集群 API')


def load_images(work):
    run(['kind', 'load', 'image-archive', work.image_archive, '--name', CLUSTER], label='把镜像装进节点')
    missing = missing_images(json.loads(run(['docker', 'exec', NODE, 'crictl', 'images', '--output', 'json']).stdout))
    if missing:
        raise StepFailed('装完之后节点里还没有：' + '、'.join(missing))
    work.image_archive.unlink()
    print(f'{len(SERVICES)} 个镜像都已装进节点')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = {'create': create, 'preflight': preflight, 'load-images': load_images}
    parser.add_argument('action', choices=actions)
    actions[parser.parse_args().action](Workdir.current())


if __name__ == '__main__':
    guarded(main)
