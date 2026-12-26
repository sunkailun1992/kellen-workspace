#!/usr/bin/env python3
"""三条反向用例，在 kind 里冒烟通过之后跑。

  一  不带客户端证书直连 message 的业务接口，被拒
  二  message 的 ServiceAccount 令牌领不到 user 的证书
  三  Nacos 命名空间写错的服务起不来

每条都带正向对照：只看到“被拒”，说明不了是因为该拒的那个原因（地址写错、令牌过期、接口不存在都会被拒）。
"""
import copy
import json

from cluster import PortForward, kubectl, kubectl_json, service_account_token
from common import ENVIRONMENT, StepFailed, Workdir, environment_values, guarded, wait_until
from deploy import deployments_by_service
from net import request, trust
from smoke import UNREAD_COUNT, authorized, user_token

MESSAGE_PORT = 7400
NAMESPACE_KEY = 'GITHUB_NACOS_NAMESPACE'
MISSING_NAMESPACE = 'fleet-e2e-missing'
WRONG_POD = 'wrong-namespace'
# application-prod.yml 里只有这几份配置的导入不带 optional:，命名空间写错就该倒在它们上面。
REQUIRED_IMPORTS = ('actuator.yaml', 'fleet-security-policy.yaml', 'canary.yaml')
# Spring Boot 报“必需的配置取不到”时的字样（异常类名，或启动失败分析里的那句话）。
IMPORT_FAILURES = ('ConfigDataResourceNotFoundException', 'Config data resource')


def without_client_certificate(work):
    """用户令牌是好的，只差调用方的证书：同一个接口经网关刚刚成功过，直连就该被拒。"""
    tls = trust(work.public / 'trust-bundle.pem')
    message = deployments_by_service(kubectl_json(work, 'get', 'deployments'))['message']['metadata']['name']
    with PortForward(work, f'deployment/{message}', MESSAGE_PORT) as local:
        def send(path, headers=None):
            return request('GET', f'https://127.0.0.1:{local}{path}', tls=tls, headers=headers,
                           server_name=f'message.{ENVIRONMENT}.internal').status

        control = send('/actuator/health/liveness')
        if control != 200:
            raise StepFailed(f'第一条的对照不成立：同样不带证书，存活探针应回 200，实际 {control}')
        status = send(UNREAD_COUNT, authorized(user_token(work)))
    if status != 403:
        raise StepFailed(f'第一条：不带证书直连业务接口应回 403，实际 {status}')
    print('第一条通过：不带证书直连业务接口被拒（同一条连接方式打存活探针能通）')


def with_another_account(work):
    base = environment_values(work)['GITHUB_OPENBAO_URI'].rstrip('/')
    tls = trust(work.public / 'trust-bundle.pem')
    account = service_account_token(work, 'message', '10m', audience='openbao')

    def send(path, payload, headers=None):
        return request('POST', f'{base}/v1/{path}', tls=tls, server_name=f'openbao.{ENVIRONMENT}.internal',
                       payload=payload, headers=headers)

    own = send('auth/kubernetes/login', {'role': 'message', 'jwt': account})
    token = (own.json().get('auth') or {}).get('client_token')
    if own.status != 200 or not token:
        raise StepFailed(f'第二条的对照不成立：message 的令牌登录 message 角色应成功，实际 HTTP {own.status}',
                         own.body.decode('utf-8', errors='replace'))
    foreign = send('auth/kubernetes/login', {'role': 'user', 'jwt': account})
    if not 400 <= foreign.status < 500 or foreign.json().get('auth'):
        raise StepFailed(f'第二条：message 的令牌登录 user 角色应被拒，实际 HTTP {foreign.status}')

    # 再往里一层：登录成自己之后，也签不出别人的证书。两次给的都是同一份无效的证书请求，
    # 所以“过了授权”回 400，“没过授权”回 403，谁也不会真的拿到证书。
    def sign(service):
        return send(f'pki/sign/{service}', {'csr': 'not-a-certificate-request'}, {'X-Vault-Token': token}).status

    control, status = sign('message'), sign('user')
    if control != 400:
        raise StepFailed(f'第二条的对照不成立：无效请求签自己的证书应回 400，实际 {control}')
    if status != 403:
        raise StepFailed(f'第二条：message 签 user 的证书应回 403，实际 {status}')
    print('第二条通过：message 的令牌既登录不了 user 的角色，也签不出 user 的证书（登录和签自己的都过得了授权）')


def wrong_namespace_pod(deployment):
    """照抄 report 的 Pod 模板，只把 Nacos 命名空间换成不存在的那个。

    去掉探针、不重启：要看它自己退出，而不是被 kubelet 结束。换掉标签：别让它混进原来的 Deployment。"""
    spec = copy.deepcopy(deployment['spec']['template']['spec'])
    spec['restartPolicy'] = 'Never'
    container = spec['containers'][0]
    for probe in ('startupProbe', 'livenessProbe', 'readinessProbe'):
        container.pop(probe, None)
    wrong = {'name': NAMESPACE_KEY, 'value': MISSING_NAMESPACE}
    entries = container.get('env') or []
    container['env'] = [wrong if entry['name'] == NAMESPACE_KEY else entry for entry in entries]
    if wrong not in container['env']:
        container['env'].append(wrong)
    return {'apiVersion': 'v1', 'kind': 'Pod',
            'metadata': {'name': WRONG_POD, 'labels': {'app.kubernetes.io/part-of': 'fleet-e2e'}}, 'spec': spec}


def exit_code(pod):
    """容器已经退出就返回退出码，还没有就返回空。"""
    for status in (pod.get('status') or {}).get('containerStatuses') or []:
        ended = (status.get('state') or {}).get('terminated')
        if ended:
            return ended['exitCode']
    return None


def missing_import(code, log):
    """因为必需的配置取不到而退出：返回日志点到的那几份配置；别的退出原因（例如内存超限）返回空。"""
    if not code or not any(text in log for text in IMPORT_FAILURES):
        return []
    return [name for name in REQUIRED_IMPORTS if name in log]


def with_wrong_namespace(work):
    """对照是正在跑的 report 本身：同一份模板、同一个账号，命名空间写对就已经就绪。"""
    report = deployments_by_service(kubectl_json(work, 'get', 'deployments'))['report']
    kubectl(work, 'apply', '--filename=-', input=json.dumps(wrong_namespace_pod(report)), label='起命名空间写错的 Pod')
    codes = []

    def pending():
        codes.append(exit_code(kubectl_json(work, 'get', 'pod', WRONG_POD)))
        return '它自己退出' if codes[-1] is None else None

    wait_until(pending, '第三条：命名空间写错的服务应该起不来', 300)
    log = kubectl(work, 'logs', WRONG_POD, '--tail=500').stdout
    named = missing_import(codes[-1], log)
    if not named:
        raise StepFailed(f'第三条：应因为必需的配置取不到而退出，实际退出码 {codes[-1]}，日志里没有这个原因', log)
    kubectl(work, 'delete', 'pod', WRONG_POD, '--wait=false')
    print(f'第三条通过：命名空间写错的服务以 {codes[-1]} 退出，取不到的必需配置：' + '、'.join(named))


def main():
    work = Workdir.current()
    without_client_certificate(work)
    with_another_account(work)
    with_wrong_namespace(work)


if __name__ == '__main__':
    guarded(main)
