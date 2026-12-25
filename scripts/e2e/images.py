#!/usr/bin/env python3
"""9 个服务的镜像：jars 用根组合构建打出可部署的 jar，build 逐个构建并打成一个包，load 把包装进本机 Docker。

用根组合构建是为了让 utils、rpc-api 取这次检出的源码，而不是制品库里已发布的版本：跨仓库的分支要一起验。
"""
import argparse
import shutil
import tempfile
from pathlib import Path

from common import SERVICES, UTILS, WORKSPACE, StepFailed, Workdir, guarded, image, run, stream

PLATFORM = 'linux/amd64'
AGENT_PROJECT = 'ops/observability/agent-extension'


def bootable_jar(directory):
    """build/libs 里唯一可部署的 jar；判断方法与 utils 的 start_service.py 相同。"""
    jars = sorted(path for path in directory.glob('*.jar') if not path.name.endswith(('-plain.jar', '-test-fixtures.jar')))
    if len(jars) != 1:
        raise StepFailed(f'{directory} 里应该恰好有一个可部署的 jar，实际 {len(jars)} 个')
    return jars[0]


def prepare_context(jar, agent, destination):
    """utils/ops/image/Dockerfile 要的构建上下文：application.jar，以及 otel/ 下的 agent、隐私扩展和 SHA256SUMS。

    上下文的样子只在这一处写；Dockerfile 那边改了，改这里。"""
    shutil.copyfile(jar, destination / 'application.jar')
    shutil.copytree(agent, destination / 'otel')


def jars():
    stream(['./gradlew', '--no-daemon', *(f':{service}:bootJar' for service in SERVICES)], cwd=WORKSPACE, label='bootJar')
    # agent 与隐私扩展不属于任何服务，由 utils 里单独的 Gradle 工程准备并写出校验文件。
    stream(['sh', './gradlew', '--no-daemon', '-p', AGENT_PROJECT, 'runtimeChecksums'], cwd=UTILS, label='准备观测 agent')


def build(work):
    agent = UTILS / AGENT_PROJECT / 'build/runtime'
    work.images.mkdir(parents=True, exist_ok=True)
    for service in SERVICES:
        with tempfile.TemporaryDirectory(dir=work.images) as context:
            prepare_context(bootable_jar(WORKSPACE / service / 'build/libs'), agent, Path(context))
            # 不带来源证明与物料清单：带了就成了多份清单的索引，kind 导入时会去找没有打包进来的那几份。
            stream(['docker', 'build', '--platform', PLATFORM, '--provenance=false', '--sbom=false',
                    '--file', UTILS / 'ops/image/Dockerfile', '--tag', image(service), context], label=f'构建 {service} 镜像')
    run(['docker', 'image', 'save', '--platform', PLATFORM, '--output', work.image_archive, *map(image, SERVICES)],
        label='打包镜像')
    print(f'9 个镜像打成一个包：{work.image_archive.stat().st_size // 2 ** 20} MiB')


def load(work):
    run(['docker', 'image', 'load', '--input', work.image_archive], label='装入镜像')
    for service in SERVICES:
        run(['docker', 'image', 'inspect', image(service)], label=f'核对 {service} 镜像')
    work.image_archive.unlink()
    print('9 个镜像都已装进本机 Docker')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('jars', 'build', 'load'))
    action = parser.parse_args().action
    if action == 'jars':
        jars()
    elif action == 'build':
        build(Workdir.current())
    else:
        load(Workdir.current())


if __name__ == '__main__':
    guarded(main)
