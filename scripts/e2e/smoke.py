#!/usr/bin/env python3
"""逐层冒烟，前一层不过就不往下走。

  第一层  9 个服务全部就绪，启动以来没有重启过
  第二层  不带令牌经网关调受保护接口，回 401
  第三层  建一个临时客户端和一个测试用户，换到受众为 github-api 的令牌，经网关调成功两个接口：
          user 的“当前用户的资源”，和 message 的“当前用户未读数”（message 要再经 RPC 向 user 取用户上下文）
  第四层  只在服务器上，那里开着监控：拿最后那个响应里的链路号，在 Jaeger 与日志库里都找得到网关、message 与 user

第三层的种子每次随机生成，先写进工作目录的 seed.json（0600）再使用，收集日志时一起遮掉。做法与出处见 docs/e2e.md。
"""
import argparse
import contextlib
import json
import re
import secrets
import shlex

from cluster import PortForward, kubectl_json
from common import (ENVIRONMENT, SERVICES, StepFailed, Workdir, environment_values, guarded, middleware_parameters,
                    middleware_project, run, utils_checks, wait_until, write_private)
from deploy import pending_deployments
from install import compose, pending_containers
from net import claims, request, trust

GATEWAY_PORT = 7100
RESOURCES = '/auth/current/resources'
UNREAD_COUNT = '/messages/user-messages/current/unread-count?tenantId=100'
AUDIENCE = 'github-api'
# user 的基线迁移自带的租户、管理员角色，以及那个角色已有的权限。
SEED_TENANT = '100'
SEED_ROLE = 'r_admin_100'
SEED_PERMISSION = 'user:auth:resources'
# 网关对浏览器导航会改走登录跳转；带上这两个头，它才按接口调用回 401。
API_CLIENT = {'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'}
# 刚就绪时网关的实例缓存与服务发现可能还没跟上，这几个状态等一等再发；别的状态都算定论。
TRANSIENT = {502, 503, 504}
# 取未读数那一次请求经过的服务。
PASSED_THROUGH = ('gateway', 'message', 'user')
# 链路与日志都是攒一批再报，日志库还要过几秒才查得到刚写进去的。
RECORDED_SECONDS = 180


# ---------- 网关在哪 ----------

def only_service(listing):
    """chart 只给网关建 Service：返回它的名字与 HTTP 端口。"""
    items = listing['items']
    if len(items) != 1:
        raise StepFailed('应该只有网关有 Service，实际：' + ('、'.join(item['metadata']['name'] for item in items) or '一个都没有'))
    ports = items[0]['spec']['ports']
    ports = [port for port in ports if port.get('name') == 'http'] or ports
    if len(ports) != 1:
        raise StepFailed('网关的 Service 有多个端口，又没有一个叫 http')
    return items[0]['metadata']['name'], ports[0]['port']


def published_address(text):
    """`docker compose port` 的输出换成能连的地址；没有发布时返回空。"""
    found = re.search(r'^(.*):([1-9]\d*)$', text, re.M)
    if not found:
        return None
    host = found.group(1)
    return f'{"127.0.0.1" if host in ("0.0.0.0", "[::]") else host}:{found.group(2)}'


def server_gateway(work):
    address = published_address(compose(work, 'port', 'gateway', GATEWAY_PORT, check=False).stdout)
    if address:
        return address
    print('服务器编排没有把网关端口发布到宿主机，改为直连容器')
    container = compose(work, 'ps', '--quiet', 'gateway').stdout.split()[0]
    networks = json.loads(run(['docker', 'inspect', container]).stdout)[0]['NetworkSettings']['Networks']
    return f'{next(iter(networks.values()))["IPAddress"]}:{GATEWAY_PORT}'


@contextlib.contextmanager
def gateway(work, target):
    if target == 'server':
        yield 'http://' + server_gateway(work)
        return
    name, port = only_service(kubectl_json(work, 'get', 'services'))
    with PortForward(work, f'service/{name}', port) as local:
        yield f'http://127.0.0.1:{local}'


# ---------- 种子 ----------

def keycloak_base(issuer):
    """签发地址是 <Keycloak>/realms/<环境>，去掉后半段就是管理接口与 master 域的前缀。"""
    base, _, realm = issuer.rstrip('/').rpartition('/realms/')
    if not base or realm != ENVIRONMENT:
        raise StepFailed('Keycloak 签发地址不是 <地址>/realms/' + ENVIRONMENT)
    return base


def keycloak(work):
    return keycloak_base(environment_values(work)['GITHUB_KEYCLOAK_ISSUER_URI']), trust(work.public / 'bootstrap-ca.pem')


def new_seed():
    suffix = secrets.token_hex(6)
    return {'clientId': f'fleet-e2e-{suffix}', 'clientSecret': secrets.token_urlsafe(32), 'username': f'e2e-{suffix}',
            'password': 'E2e-' + secrets.token_urlsafe(24), 'userId': f'e2e{suffix}'}


def client_document(seed):
    """临时的机密客户端，只开密码模式。

    仓库里的 Terraform 不给任何客户端开密码模式，所以不借用它们。显式给出 defaultClientScopes 就不会再带上缺省的那几个，
    basic 必须写进去：Keycloak 25 起 sub 声明由它给。profile 给登录名，网关按它认灰度名单，正式的网关客户端也带着。"""
    return {'clientId': seed['clientId'], 'secret': seed['clientSecret'], 'protocol': 'openid-connect', 'enabled': True,
            'publicClient': False, 'directAccessGrantsEnabled': True, 'standardFlowEnabled': False,
            'implicitFlowEnabled': False, 'serviceAccountsEnabled': False, 'fullScopeAllowed': False,
            'defaultClientScopes': ['basic', 'profile', AUDIENCE], 'optionalClientScopes': []}


def user_document(seed):
    """资料给全、不留待办动作：缺一样 Keycloak 就会在密码模式下回“账号还没设置完”。"""
    return {'username': seed['username'], 'enabled': True, 'email': f'{seed["username"]}@example.invalid',
            'emailVerified': True, 'firstName': 'E2E', 'lastName': 'Smoke', 'requiredActions': [],
            'attributes': {'user_id': [seed['userId']]},
            'credentials': [{'type': 'password', 'value': seed['password'], 'temporary': False}]}


def seed_sql(seed):
    """user 库里的测试用户：绑定 Keycloak 主体，缺省租户是基线自带的 100，角色是该租户的管理员。"""
    user, name, subject = seed['userId'], seed['username'], seed['subject']
    if not all(re.fullmatch(r'[A-Za-z0-9-]{1,48}', value) for value in (user, name, subject)):
        raise StepFailed('种子里的标识只能是 48 位以内的字母、数字与连字符')
    return f"""BEGIN;
INSERT INTO auth_user (id, username, nickname, admin_type, state, tenant_id, idp_subject, create_by, update_by)
VALUES ('{user}', '{name}', 'E2E', 'TENANT_ADMIN', 1, '{SEED_TENANT}', '{subject}', 'e2e', 'e2e');
INSERT INTO auth_user_tenant (id, user_id, relation_tenant_id, default_tenant, state, tenant_id, create_by, update_by)
VALUES ('{user}-t', '{user}', '{SEED_TENANT}', true, 1, '{SEED_TENANT}', 'e2e', 'e2e');
INSERT INTO auth_user_role (id, user_id, role_id, state, tenant_id, create_by, update_by)
VALUES ('{user}-r', '{user}', '{SEED_ROLE}', 1, '{SEED_TENANT}', 'e2e', 'e2e');
COMMIT;
"""


def token_from(base, tls, realm, form, who):
    reply = request('POST', f'{base}/realms/{realm}/protocol/openid-connect/token', tls=tls, form=form)
    document = reply.json()
    if reply.status != 200 or not document.get('access_token'):
        raise StepFailed(f'{who}换不到令牌（HTTP {reply.status}，{document.get("error")}）',
                         str(document.get('error_description') or ''))
    return document['access_token']


def create_in_keycloak(base, tls, token, kind, document):
    """返回新建对象的 ID，取自 Location 响应头。"""
    reply = request('POST', f'{base}/admin/realms/{ENVIRONMENT}/{kind}', tls=tls, payload=document,
                    headers={'Authorization': f'Bearer {token}'})
    if reply.status != 201:
        raise StepFailed(f'Keycloak 建不了 {kind}（HTTP {reply.status}）', reply.body.decode('utf-8', errors='replace'))
    return reply.headers.get('location', '').rstrip('/').rpartition('/')[2]


def psql(work, parameters, service, sql, *options, label):
    """在中间件的 postgres 容器里，对一个服务的库执行 SQL。"""
    # 项目名写明：编排文件里没写 name 时，Compose 会拿目录名当项目名，就找不到已经起来的容器。
    return run([*shlex.split(parameters.get('MW_DOCKER') or 'docker'), 'compose', '--project-name', middleware_project(parameters),
                'exec', '-T', 'postgres', 'psql', '-v', 'ON_ERROR_STOP=1', *options, '-U', 'postgres',
                '-d', f'{ENVIRONMENT}_{service}'.replace('-', '_')],
               cwd=work.middleware, input=sql, label=label)


def plant(work, seed_file=None):
    """建临时客户端、Keycloak 用户和 user 库里对应的业务用户；种子记在 seed_file，不给就是冒烟用的那一份。"""
    seed_file = seed_file or work.seed
    seed = new_seed()
    write_private(seed_file, json.dumps(seed))
    parameters = middleware_parameters(work)
    base, tls = keycloak(work)
    admin = token_from(base, tls, 'master', {'grant_type': 'client_credentials', 'client_id': 'fleet-bootstrap',
                                             'client_secret': parameters['MW_KEYCLOAK_BOOTSTRAP_CLIENT_SECRET']}, '引导客户端')
    create_in_keycloak(base, tls, admin, 'clients', client_document(seed))
    seed['subject'] = create_in_keycloak(base, tls, admin, 'users', user_document(seed))
    write_private(seed_file, json.dumps(seed))
    psql(work, parameters, 'user', seed_sql(seed), label='写入测试用户')


def check_claims(found, seed):
    audiences = found.get('aud')
    audiences = audiences if isinstance(audiences, list) else [audiences]
    right = {'aud': AUDIENCE in audiences, 'sub': found.get('sub') == seed['subject'],
             'user_id': found.get('user_id') == seed['userId'],
             'preferred_username': found.get('preferred_username') == seed['username']}
    wrong = [name for name, matches in right.items() if not matches]
    if wrong:
        raise StepFailed('测试用户的令牌里这些声明不对：' + '、'.join(wrong))


def user_token(work, seed_file=None):
    """用种子用户换一张新令牌，先核对声明再拿去用：声明不对时，后面的 401 会让人找错地方。"""
    seed = json.loads((seed_file or work.seed).read_text(encoding='utf-8'))
    base, tls = keycloak(work)
    token = token_from(base, tls, ENVIRONMENT, {
        'grant_type': 'password', 'client_id': seed['clientId'], 'client_secret': seed['clientSecret'],
        'username': seed['username'], 'password': seed['password']}, '测试用户')
    check_claims(claims(token), seed)
    return token


# ---------- 调接口 ----------

def authorized(token):
    return {**API_CLIENT, 'Authorization': f'Bearer {token}'}


def settled(send, label, timeout=120, interval=3):
    """发到有定论为止，并说清楚前面等了几次。"""
    replies = []

    def pending():
        replies.append(send())
        return f'一个有定论的响应（最近一次是 HTTP {replies[-1].status}）' if replies[-1].status in TRANSIENT else None

    wait_until(pending, label, timeout, interval)
    if len(replies) > 1:
        print(f'{label}：前 {len(replies) - 1} 次是 ' + '、'.join(sorted({str(reply.status) for reply in replies[:-1]})))
    return replies[-1]


def successful_data(reply, label):
    document = reply.json()
    if reply.status != 200 or document.get('success') is not True:
        raise StepFailed(f'{label}：应该成功，实际 HTTP {reply.status}，code={document.get("code")}',
                         reply.body.decode('utf-8', errors='replace'))
    return document.get('data')


def is_count(value):
    """Long 在响应里可能是数字，也可能是数字字符串。"""
    return (isinstance(value, int) and not isinstance(value, bool) and value >= 0) or (
        isinstance(value, str) and value.isdecimal())


def authenticated_calls(base, token):
    """两个接口都要调成功；返回后一个响应里的链路号，它那一次请求经过三个服务。"""
    label = '经网关取当前用户的资源'
    data = successful_data(settled(lambda: request('GET', base + RESOURCES, headers=authorized(token)), label), label)
    if not isinstance(data, dict) or SEED_PERMISSION not in (data.get('permissions') or []):
        raise StepFailed(f'{label}：响应里没有种子角色的权限 {SEED_PERMISSION}')
    label = '经网关取当前用户的未读数'
    reply = settled(lambda: request('GET', f'{base}/message{UNREAD_COUNT}', headers=authorized(token)), label)
    if not is_count(successful_data(reply, label)):
        raise StepFailed(f'{label}：响应里的 data 不是一个数')
    return reply.json().get('traceId')


# ---------- 留下的记录 ----------

def missing_records(work, trace):
    """一次请求经过的每个服务，链路与日志都要有；返回还缺哪几样，齐了返回空串。"""
    checks, parameters = utils_checks(), middleware_parameters(work)
    layout = checks.Layout(work.fleet, ENVIRONMENT)
    traced = checks.traced_services(layout, parameters, trace)
    return '、'.join((*(f'{service} 的链路' for service in PASSED_THROUGH if service not in traced),
                     *(f'{service} 的日志' for service in PASSED_THROUGH if not checks.count_logs(
                         layout, parameters, f'trace_id:"{trace}" AND Resource.service.name:"{service}"'))))


def recorded(work, trace):
    if not re.fullmatch(r'[0-9a-f]{32}', trace or ''):
        raise StepFailed('第四层：响应里没有链路号')
    wait_until(lambda: missing_records(work, trace), '第四层：按响应里的链路号找那一次请求的记录', RECORDED_SECONDS)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('target', choices=('kind', 'server'))
    target = parser.parse_args().target
    work = Workdir.current()
    waiting = (pending_deployments if target == 'kind' else pending_containers)(work, SERVICES)
    if waiting:
        raise StepFailed('第一层：这些服务又不就绪了：' + waiting)
    print(f'第一层通过：{len(SERVICES)} 个服务全部就绪，没有重启过')
    with gateway(work, target) as base:
        status = settled(lambda: request('GET', base + RESOURCES, headers=API_CLIENT), '不带令牌的请求').status
        if status != 401:
            raise StepFailed(f'第二层：不带令牌经网关调受保护接口应回 401，实际 {status}')
        print('第二层通过：不带令牌经网关调受保护接口回 401')
        plant(work)
        trace = authenticated_calls(base, user_token(work))
        print('第三层通过：带令牌经网关调成功 user 与 message 各一个接口')
    if target == 'server':
        recorded(work, trace)
        print(f'第四层通过：拿响应里的链路号，在 Jaeger 与日志库里都找得到 {"、".join(PASSED_THROUGH)}')


if __name__ == '__main__':
    guarded(main)
