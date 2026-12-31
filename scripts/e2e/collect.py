#!/usr/bin/env python3
"""没通过之后收集现场：中间件与服务的状态、事件、日志末尾，写到工作目录的 diagnostics/。

全部遮过私有值再落盘；遮值清单读不全时只留一句说明，不留没遮过的内容。收集本身出错不影响别的文件。
"""
import argparse

from cluster import kubectl
from common import (ENVIRONMENT, StepFailed, Workdir, guarded, middleware_parameters, middleware_project, redactor,
                    utils_checks)
from deploy import ROUTE_LOG
from install import MESSAGE_LOG, SERVICES_PROJECT, TARGETS

TAIL = 2000
# 文件名：命名空间（空表示整个集群）与 kubectl 参数。
CLUSTER_COMMANDS = {
    'pods.txt': (None, 'get', 'pods', '--all-namespaces', '--output=wide'),
    'events.txt': (None, 'get', 'events', '--all-namespaces', '--sort-by=.metadata.creationTimestamp'),
    'nodes.txt': (None, 'describe', 'nodes'),
    'describe.txt': (ENVIRONMENT, 'describe', 'deployments,replicasets,pods,services'),
    # 只写在容器文件里的那份选路日志，灰度没通过时要看它。
    'logs/message-routes.log': (ENVIRONMENT, 'exec', 'deployment/message', '--', 'tail', '-n', str(TAIL), ROUTE_LOG),
}


def log_commands(pods):
    """每个 Pod 当前与上一次容器的日志；pods 是 `kubectl get pods --output=name` 的输出。"""
    commands = {}
    for pod in pods.split():
        name = pod.rpartition('/')[2]
        arguments = (ENVIRONMENT, 'logs', pod, '--all-containers', '--timestamps', f'--tail={TAIL}')
        commands[f'logs/{name}.log'] = arguments
        commands[f'logs/{name}.previous.log'] = (*arguments, '--previous')
    return commands


def collect_cluster(work, output, clean, write):
    pods = kubectl(work, 'get', 'pods', '--output=name', check=False).stdout
    for name, (namespace, *arguments) in {**CLUSTER_COMMANDS, **log_commands(pods)}.items():
        result = kubectl(work, *arguments, namespace=namespace, check=False)
        if result.returncode and name.endswith('.previous.log'):
            continue   # 没有重启过就没有上一次的日志
        yield write(output, name, clean(result.stdout + result.stderr))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('target', choices=('kind', *TARGETS))
    target = parser.parse_args().target
    work = Workdir.current()
    checks = utils_checks()
    try:
        masked = redactor(work)
    except (OSError, ValueError, RuntimeError) as error:
        checks.write_collected(work.diagnostics, 'not-collected.txt', f'没有收集日志：{error}\n')
        raise StepFailed('遮值清单读不全，没有收集日志') from None
    docker = checks.Docker()
    parameters = middleware_parameters(work) if (work.middleware / '.env').is_file() else {}
    written = checks.collect(checks.Layout(work.fleet, ENVIRONMENT), work.diagnostics / 'middleware', docker,
                             middleware_project(parameters), TAIL, extra=work.private_files)
    services = work.diagnostics / 'services'
    if target == 'kind':
        written += collect_cluster(work, services, masked.clean, checks.write_collected)
    else:
        # 灰度那一步看的选路记录只在这份文件里；没开监控的那个任务没有它。
        only_in_a_file = {'message': MESSAGE_LOG} if 'monitoring' in TARGETS[target][0] else {}
        written += checks.collect_containers(services, masked, docker, SERVICES_PROJECT, TAIL, file_logs=only_in_a_file)
    if work.stand_in_log.is_file():
        written.append(checks.write_collected(work.diagnostics, 'stand-in.log',
                                              masked.clean(work.stand_in_log.read_text(encoding='utf-8', errors='replace'))))
    print(f'已收集 {len(written)} 个文件，私有值都已遮掉')


if __name__ == '__main__':
    guarded(main)
