#!/usr/bin/env python3
"""照 utils 的 ops/installer/README.md 那一条命令，把整套装到这台机器上：中间件、9 个服务、管理后台、第一个管理员，最后自检。

  server   开监控与管理后台
  rag      开向量库、图库、AI 网关、RAG 引擎与管理后台
  models   rag 装好以后，填上模型的密钥再跑一遍。流水线里没有真密钥，站在上游位置的是本机的一个替身

机器上只要有 Docker。和人照着装的差两处：镜像是这次从源码构建的，不从镜像仓库拉；管理后台只开在这台机器自己的地址上。
安装镜像以 root 跑，装出来的都归 root，所以这个脚本、还有后面要读那些文件的，都用 root 跑。
"""
import argparse
import os
import re
import secrets
import subprocess
import sys

from common import (ENVIRONMENT, SERVICES, UTILS, StepFailed, Workdir, guarded, image, middleware_parameters, primary_address, run,
                    stream, utils_checks, write_private)

ADMINISTRATOR = 'alice'
# 开哪些可选分组，以及 9 个服务之外还要哪几个镜像。
TARGETS = {
    'server': ('monitoring,web', ('admin-web',)),
    'rag': ('vector,graph,ai,engine,web', ('admin-web', 'rag-engine', 'rag-ocr')),
}
# 服务目录那份编排的项目名，写在它自己里面。
SERVICES_PROJECT = 'fleet-services'
# 带着监控时每个服务另写一份结构化日志给采集容器读，灰度那一步从 message 的这一份里看它选了哪种实例。
MESSAGE_LOG = '/logs/message.json'
STAND_IN_PORT = 18181


def variable(name, suffix):
    """utils 的服务编排与镜像清单里，某个镜像的变量名。"""
    return f'FLEET_{name.upper().replace("-", "_")}_{suffix}'


# ---------- 装 ----------

def installer(work, *arguments):
    """安装镜像的命令行。装好以后重跑，只带要改的那几项。"""
    return ['docker', 'run', '--rm', '--network', 'host', '--volume', '/var/run/docker.sock:/var/run/docker.sock',
            '--volume', f'{work.fleet}:{work.fleet}', image('fleet-installer'), '--work-dir', str(work.fleet), *map(str, arguments)]


def install(work, target):
    """除了用哪些镜像，不多给一个参数：模型的密钥这时都空着，也要装得完。"""
    (groups, others), address = TARGETS[target], primary_address()
    manifest = work.fleet / 'own-images.env'
    work.fleet.mkdir(mode=0o700, parents=True, exist_ok=True)
    manifest.write_text(''.join(f'{variable(name, "IMAGE")}={image(name)}\n' for name in (*SERVICES, *others)), encoding='utf-8')
    # GitHub 的执行器有一部分开机就有自带的程序占着 127.0.0.2:443，开在全部地址上会起不来（actions/runner-images 的议题 15496）。
    # 人先写在服务目录的 .env 里的，安装程序照着用。
    write_private(work.services / '.env', f'FLEET_WEB_PUBLISH={address}:443\n')
    # 它的输出按约定只有步骤名、键名、路径与状态，可以直接进日志。
    stream(installer(work, '--env', ENVIRONMENT, '--host-type', 'linux', '--advertise-host', address, '--profiles', groups,
                     '--images', manifest, '--admin', ADMINISTRATOR), label='安装')


# ---------- 填上模型 ----------

def start_stand_in(work):
    """起上游模型的替身，返回它认的密钥。它一直跑到这台机器被收走。"""
    key = 'e2e-' + secrets.token_hex(16)
    write_private(work.stand_in_key, key)
    with open(work.stand_in_log, 'wb') as log:
        subprocess.Popen([sys.executable, str(UTILS / 'ops/tests/fake_model_api.py'), '--port', str(STAND_IN_PORT),
                          '--key-file', str(work.stand_in_key)],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return key


def edited(text, values):
    """服务器参数文件的正文，点名的几项换成新的值，别的一个字不动。"""
    for name, value in values.items():
        text, count = re.subn(rf'(?m)^{name}=.*$', f'{name}={value}', text)
        if count != 1:
            raise StepFailed(f'服务器参数文件里 {name} 应当恰好有一行，实际 {count} 行')
    return text


def fill_models(work):
    key, address = start_stand_in(work), middleware_parameters(work)['MW_ADVERTISE_HOST']
    values = {}
    for provider in ('QWEN', 'DEEPSEEK'):
        values.update({f'MW_{provider}_API_KEY': key, f'MW_{provider}_BASE_URL': f'http://{address}:{STAND_IN_PORT}/v1'})
    parameters = work.middleware / '.env'
    write_private(parameters, edited(parameters.read_text(encoding='utf-8'), values))
    stream(installer(work), label='填上模型以后重跑安装')


# ---------- 装好以后的 9 个服务 ----------

def compose(work, *arguments, **options):
    """在装好的服务目录里调 Compose：叠哪几份、用哪些镜像与目录，都在它的 .env 里，和人在那里敲的一样。

    灰度实例要带 --profile canary 才会出现，各要一个镜像；这里只验证分流，所以用的是和正常实例同一个。"""
    canaries = {variable(service, 'CANARY_IMAGE'): image(service) for service in SERVICES if service != 'gateway'}
    return run(['docker', 'compose', *arguments], cwd=work.services, env={**os.environ, **canaries}, **options)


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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=(*TARGETS, 'models'))
    action = parser.parse_args().action
    work = Workdir.current()
    if action == 'models':
        fill_models(work)
    else:
        install(work, action)


if __name__ == '__main__':
    guarded(main)
