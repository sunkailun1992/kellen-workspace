#!/usr/bin/env python3
"""灰度：给 user 与 message 各加一个灰度实例，核对谁走灰度、谁走正常，以及灰度实例不在的时候会怎样。冒烟通过之后跑。

两个人：甲在名单里，乙不在。乙就是冒烟建的那个用户，甲在这里另建一个。
走的是哪种实例靠行为判断：把一个实例停掉，谁的请求跟着失败，谁走的就是它。第四步例外，还要看 message 自己的选路记录：
它去 user 有两跳，先经内部 HTTP 换事务令牌，再发 Dubbo，光看成败分不清标记丢在哪一跳。

  一  名单里有甲、灰度实例还没起来：甲的请求回 503，不悄悄落到正常实例；乙照常，自己带一个灰度凭据头也照常
  二  灰度实例起来：甲恢复，乙照常
  三  停掉 message 的灰度实例：甲触发的消息留着等它，它回来后处理；乙触发的消息照常由正常实例处理；每人都只有一封
  四  规则里只留 user：甲的请求经过正常的 message 再去 user 时，灰度标记不丢，Dubbo 那一跳选的也是灰度实例
  五  user 的灰度实例停着，清空名单：甲立刻恢复
  六  比例调到 100：乙也走灰度，灰度实例不在，所以回 503
  七  规则全部清空：两个人都正常

乙在前五步里一次都不许失败，也不重试。跑完再核对 9 个正常实例还是原来那一批，没有重启也没有被换掉。
规则与做法见 utils 的 docs/ai-coding/CANARY_SPEC.md。
"""
import argparse
import json
import re
import secrets
import sys
import time

from cluster import kubectl, kubectl_json
from common import (ENVIRONMENT, IMAGE_TAG, READY_TIMEOUT_SECONDS, SERVICES, UTILS, StepFailed, Workdir, guarded,
                    middleware_parameters, run, utils_checks, wait_until, write_private)
from deploy import (ROUTE_LOG, SERVICES_PROJECT, chart_overrides, compose, deployments_by_service, install_chart, pending_containers,
                    pending_deployments, selects)
from net import request
from smoke import RESOURCES, SEED_TENANT, UNREAD_COUNT, authenticated_calls, authorized, gateway, plant, psql, user_token

GROUP = 'DEFAULT_GROUP'
CALLS = {'user': RESOURCES, 'message': '/message' + UNREAD_COUNT}
ACCOUNTS = '/auth/manage/users'
# message 收到后经 RPC 向 user 查这个用户，两边都不缓存，所以看得出第二跳去了哪种实例。
SECOND_HOP = '/message/messages/rpc-test/users/{}?tenantId=' + SEED_TENANT
GRANT_HEADER = 'X-Traffic-Canary-Grant'
# 规则推送、实例上下线都要几秒才人人知道。
SETTLE_SECONDS = 90
# 正常实例收到不归它的消息会马上跳过；多看这么久，确认真的没有人处理。
QUIET_SECONDS = 10
TOKEN_SECONDS = 60

pause = time.sleep


# ---------- 判断 ----------

def succeeded(reply):
    return reply.status == 200 and reply.json().get('success') is True


def until(condition, label):
    """反复核对到 condition 返回空为止；它返回的是还差什么。"""
    wait_until(condition, label, SETTLE_SECONDS, interval=2)


def recovers(person, path, label):
    until(lambda: None if succeeded(reply := person.send(path)) else f'一次成功（最近一次是 HTTP {reply.status}）', label)


def is_unavailable(person, path, label):
    until(lambda: None if (reply := person.send(path)).status == 503 else f'HTTP 503（最近一次是 {reply.status}）', label)


def stays_down(person, path, label):
    """等到第一次失败，再看它是不是一直失败：失败过一次就改去正常实例，也是落回。"""
    until(lambda: '一次失败' if succeeded(person.send(path)) else None, label)
    for _ in range(3):
        pause(2)
        if succeeded(person.send(path)):
            raise StepFailed(f'{label}：失败过一次之后又成功了')


def dubbo_lanes(log):
    """结构化日志里，这个实例发出去的 Dubbo 调用依次选了哪种实例。最后一行可能正写到一半，不看。"""
    records = [json.loads(line) for line in log.split('\n')[:-1] if line]
    return [record['traffic_route_mode'] for record in records
            if (record.get('event'), record.get('traffic_route_hop'), record.get('traffic_route_decision'))
            == ('traffic.route.decision', 'dubbo_consumer', 'selected')]


def unaffected(person, path, label, **options):
    """只发一次，不成功就算没通过：重试会把“偶尔走错”盖过去。"""
    reply = person.send(path, **options)
    if not succeeded(reply):
        raise StepFailed(f'{label}：不在名单里的人不该受影响，实际 HTTP {reply.status}', reply.body.decode('utf-8', errors='replace'))
    return reply.json().get('data')


# ---------- 七步 ----------

def rehearse(fleet, listed, other):
    """跑完七步，再核对 9 个正常实例还是原来那一批：最后还就绪不够，中途重启过、被换掉过也算没通过。"""
    before = fleet.instances()
    play(fleet, listed, other)
    waiting = fleet.pending()
    if waiting:
        raise StepFailed('灰度跑完之后，这些正常实例不就绪了：' + waiting)
    after = fleet.instances()
    replaced = [service for service in SERVICES if after[service] != before[service]]
    if replaced:
        raise StepFailed('跑灰度期间，这些正常实例被重启或换掉过：' + '、'.join(replaced))


def play(fleet, listed, other):
    # 名单里故意写成大写：登录名不分大小写。
    names = (listed.name.upper(),)

    label = '灰度实例没起来'
    for path in CALLS.values():
        unaffected(other, path, label + '，规则还没发布')
    fleet.rules(('message', 'user'), names)
    for service, path in CALLS.items():
        is_unavailable(listed, path, f'{label}：名单里的人调 {service}')
        unaffected(other, path, label)
        unaffected(other, path, label + '，自己带灰度凭据头', headers={GRANT_HEADER: 'forged'})
    print('一通过：灰度实例没起来，名单里的人调 user 与 message 都回 503；别人不受影响，自己带凭据头也进不了灰度')

    label = '灰度实例起来之后'
    fleet.start('user', 'message')
    for service, path in CALLS.items():
        recovers(listed, path, f'{label}：名单里的人调 {service}')
        unaffected(other, path, label)
    print('二通过：灰度实例起来后名单里的人恢复，别人照常')

    label = '消息'
    fleet.stop('message')
    is_unavailable(listed, CALLS['message'], f'{label}：message 的灰度实例停掉之后')
    held, usual = created(listed, label), created(other, label)
    until(lambda: None if fleet.letters(usual) else '别人触发的欢迎信', f'{label}：正常实例应照常处理')
    pause(QUIET_SECONDS)
    if fleet.letters(held):
        raise StepFailed(f'{label}：灰度实例停着，归它的消息不该由正常实例处理')
    fleet.start('message')
    until(lambda: None if fleet.letters(held) else '名单里的人触发的欢迎信', f'{label}：灰度实例回来后应处理留下的消息')
    pause(QUIET_SECONDS)
    counts = fleet.letters(held), fleet.letters(usual)
    if counts != (1, 1):
        raise StepFailed(f'{label}：两封欢迎信都应恰好一封，实际 {counts[0]} 与 {counts[1]}')
    print('三通过：灰度实例停着时归它的消息留着，回来后由它处理；别人的消息照常；每人都只有一封')

    label = '标记'
    path = SECOND_HOP.format(other.user_id)
    fleet.rules(('user',), names)   # 先从规则里去掉，再停实例
    fleet.stop('message')
    before = fleet.dubbo_lanes().count('canary')
    recovers(listed, path, f'{label}：message 不再有灰度实例，名单里的人应经正常的 message 去灰度的 user')
    until(lambda: None if fleet.dubbo_lanes().count('canary') > before else '一条选了灰度实例的记录',
          f'{label}：正常的 message 发 Dubbo 时把标记弄丢了')
    fleet.stop('user')
    stays_down(listed, path, f'{label}：停掉 user 的灰度实例后应一直失败')
    unaffected(other, path, label)
    print('四通过：灰度标记经过正常的 message 之后还在，去 user 的 Dubbo 调用选的也是灰度实例')

    label = '清空名单'
    fleet.rules(('user',))
    recovers(listed, CALLS['user'], f'{label}：灰度实例停着，名单里的人应立刻回到正常实例')
    unaffected(other, CALLS['user'], label)
    print('五通过：清空名单立刻生效，不用重启')

    label = '比例'
    fleet.rules(('user',), percent=100)
    is_unavailable(other, CALLS['user'], f'{label}：调到 100 之后，不在名单里的人也应走灰度')
    print('六通过：比例 100 时所有登录的人都走灰度')

    label = '全部清空'
    fleet.rules()
    for person in (listed, other):
        for service, path in CALLS.items():
            recovers(person, path, f'{label}：调 {service}')
    fleet.remove()
    print('七通过：规则清空后都走正常实例，灰度实例已收回')


def created(person, label):
    """建一个账号，返回它的 ID；user 随后发一条“账号已创建”，message 收到后写一封欢迎信。"""
    suffix = secrets.token_hex(6)
    reply = person.send(ACCOUNTS, payload={'tenantId': SEED_TENANT, 'username': f'e2e-new-{suffix}', 'nickname': 'E2E',
                                           'password': 'E2e-' + secrets.token_urlsafe(24)})
    user_id = reply.json().get('data')
    if not succeeded(reply) or not user_id:
        raise StepFailed(f'{label}：建不了账号，HTTP {reply.status}，code={reply.json().get("code")}',
                         reply.body.decode('utf-8', errors='replace'))
    return str(user_id)


# ---------- 发请求 ----------

class Caller:
    """一个登录用户。令牌只用一分钟就换：灰度实例要起几分钟，一张撑不到最后。"""

    def __init__(self, work, base, seed_file, clock=time.monotonic):
        self.work, self.base, self.seed_file, self.clock = work, base, seed_file, clock
        seed = json.loads(seed_file.read_text(encoding='utf-8'))
        self.name, self.user_id = seed['username'], seed['userId']
        self.token, self.renew_at = None, 0

    def send(self, path, payload=None, headers=None):
        if self.token is None or self.clock() >= self.renew_at:
            self.token, self.renew_at = user_token(self.work, self.seed_file), self.clock() + TOKEN_SECONDS
        return request('GET' if payload is None else 'POST', self.base + path, payload=payload, timeout=60,
                       headers={**authorized(self.token), **(headers or {})})


# ---------- 规则与灰度实例 ----------

def publish(work, services=(), users=(), percent=0):
    """改灰度规则，走的是装环境时同样的路：改环境参数文件，渲染，按上次发布的那份核对远端之后发布，再留下新的一份。"""
    environment = ['--env', ENVIRONMENT]
    rendered, published = (work.fleet / kind / ENVIRONMENT / GROUP for kind in ('rendered', 'published'))
    source = [*environment, '--env-file', work.environment_file, '--group', GROUP]
    # 三项每次都给全，不给就会留着上一次的值。
    values = {'SERVICES': ','.join(services), 'USERS': ','.join(users), 'PERCENT': percent}
    run([sys.executable, work.middleware / 'bootstrap.py', 'env-file', *environment, '--out', work.environment_file,
         *(part for name, value in values.items() for part in ('--set', f'GITHUB_CANARY_{name}={value}'))],
        cwd=UTILS, label='改环境参数文件里的灰度规则')
    run([sys.executable, UTILS / 'ops/scripts/render_nacos.py', *source, '--output', rendered], cwd=UTILS, label='渲染配置')
    run([sys.executable, UTILS / 'ops/scripts/sync_nacos.py', *source, '--directory', rendered, '--publish', '--previous', published],
        cwd=UTILS, label='发布配置')
    for file in sorted(rendered.iterdir()):
        write_private(published / file.name, file.read_text(encoding='utf-8'))


def letters(work, user_id):
    """message 库里写给这个用户的站内信有几封。"""
    if not re.fullmatch(r'[A-Za-z0-9-]{1,48}', user_id):
        raise StepFailed('新账号的 ID 只能是 48 位以内的字母、数字与连字符')
    result = psql(work, middleware_parameters(work), 'message',
                  f"SELECT count(*) FROM message_user_message WHERE receiver_user_id = '{user_id}';",
                  '--tuples-only', '--no-align', label='数欢迎信')
    return int(result.stdout.strip())


class Fleet:
    """正在跑的 9 个服务，加上可以起停的灰度实例。"""

    def __init__(self, work):
        self.work = work

    def rules(self, services=(), users=(), percent=0):
        publish(self.work, services, users, percent)

    def letters(self, user_id):
        return letters(self.work, user_id)


def workloads(services):
    return [f'{service}-canary' for service in services]


class Server(Fleet):
    """服务器编排：用的就是 utils/ops/compose/services/README.md 里写的命令。"""

    def __init__(self, work):
        super().__init__(work)
        self.started = []

    def canary(self, *arguments, label):
        compose(self.work, '--profile', 'canary', *arguments, label=label)

    def start(self, *services):
        names = workloads(services)
        self.canary('up', '--detach', '--no-deps', '--wait', '--wait-timeout', READY_TIMEOUT_SECONDS, *names,
                    label='起灰度实例 ' + '、'.join(names))
        waiting = pending_containers(self.work, names)
        if waiting:
            raise StepFailed('灰度实例还没就绪：' + waiting)
        self.started += [name for name in names if name not in self.started]

    def stop(self, service):
        self.canary('stop', *workloads([service]), label=f'停 {service} 的灰度实例')

    def remove(self):
        self.canary('rm', '--stop', '--force', *self.started, label='收回灰度实例')

    def pending(self):
        return pending_containers(self.work, SERVICES)

    def instances(self):
        checks = utils_checks()
        snapshot = checks.container_snapshot(checks.container_states(checks.Docker(), SERVICES_PROJECT))
        return {service: snapshot[service] for service in SERVICES}

    def dubbo_lanes(self):
        return dubbo_lanes(compose(self.work, 'exec', '-T', 'message', 'cat', ROUTE_LOG, label='读 message 的选路记录').stdout)


class Cluster(Fleet):
    """kind 集群：灰度实例由 chart 加出来，停和起只改它的副本数。"""

    def __init__(self, work):
        super().__init__(work)
        self.installed = set()

    def install(self, services):
        """现场每个服务已经放大到 1 个副本；helm 会照值文件改回去，所以值文件也写 1。"""
        overrides = chart_overrides()
        overrides['defaults']['replicas'] = 1
        for service in services:
            overrides['services'][service]['canary'] = {'image': {'tag': IMAGE_TAG, 'digest': ''}, 'replicas': 1}
        install_chart(self.work, overrides)
        self.installed = set(services)

    def start(self, *services):
        names = workloads(services)
        if self.installed.issuperset(services):
            for name in names:
                kubectl(self.work, 'scale', 'deployment', name, '--replicas=1')
        else:
            self.install(self.installed | set(services))
        wait_until(lambda: pending_deployments(self.work, names), '起灰度实例 ' + '、'.join(names), READY_TIMEOUT_SECONDS)

    def stop(self, service):
        name, = workloads([service])
        kubectl(self.work, 'scale', 'deployment', name, '--replicas=0')
        wait_until(lambda: name if any(pod['metadata'].get('labels', {}).get('app.kubernetes.io/name') == name
                                       for pod in kubectl_json(self.work, 'get', 'pods')['items']) else None,
                   f'等 {name} 的 Pod 退出', SETTLE_SECONDS)

    def remove(self):
        self.install(())

    def pending(self):
        return pending_deployments(self.work, SERVICES)

    def instances(self):
        deployments = deployments_by_service(kubectl_json(self.work, 'get', 'deployments'))
        pods = kubectl_json(self.work, 'get', 'pods')['items']
        return {service: sorted(pod['metadata']['uid'] for pod in pods if selects(deployments[service], pod)) for service in SERVICES}

    def dubbo_lanes(self):
        return dubbo_lanes(kubectl(self.work, 'exec', 'deployment/message', '--', 'cat', ROUTE_LOG).stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('target', choices=('kind', 'server'))
    target = parser.parse_args().target
    work = Workdir.current()
    fleet = {'kind': Cluster, 'server': Server}[target](work)
    plant(work, work.canary_seed)
    with gateway(work, target) as base:
        rehearse(fleet, Caller(work, base, work.canary_seed), Caller(work, base, work.seed))
        authenticated_calls(base, user_token(work))
    print(f'灰度跑完：{len(SERVICES)} 个正常实例还是原来那一批，没有重启也没有被换掉')


if __name__ == '__main__':
    guarded(main)
