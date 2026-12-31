#!/usr/bin/env python3
"""要用的镜像都从这次检出的源码构建，不从镜像仓库拉。

  jars          用根组合构建打出 9 个可部署的 jar。utils、rpc-api 因此也取这次检出的源码，而不是制品库里已发布的版本：
                跨仓库的分支要一起验
  build         逐个构建镜像，按用在哪里打成三个包
  load 包名…    把点名的几个包装进本机 Docker
"""
import argparse
import shutil
import tempfile
from pathlib import Path

from common import SERVICES, UTILS, WORKSPACE, StepFailed, Workdir, guarded, image, run, stream

PLATFORM = 'linux/amd64'
AGENT_PROJECT = 'ops/observability/agent-extension'
# 9 个服务之外的镜像：(构建上下文, 上下文里的 Dockerfile, 从同名环境变量取的构建参数)。
OTHERS = {
    'fleet-installer': (UTILS, 'ops/installer/Dockerfile', ('MAVEN_CENTRAL_MIRROR',)),
    'admin-web': (WORKSPACE / 'admin-web', 'Dockerfile', ()),
    'rag-engine': (WORKSPACE / 'rag/engine', 'Dockerfile', ()),
    'rag-ocr': (WORKSPACE / 'rag/engine/ocr', 'Dockerfile', ()),
}
# 集群只要第一个包；装在一台服务器上的加第二个；连 RAG 一起装的三个都要。
BUNDLES = {'services': SERVICES, 'server': ('fleet-installer', 'admin-web'), 'rag': ('rag-engine', 'rag-ocr')}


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


def build_image(name, context, dockerfile, arguments=()):
    # 不带来源证明与物料清单：带了就成了多份清单的索引，kind 导入时会去找没有打包进来的那几份。
    stream(['docker', 'build', '--platform', PLATFORM, '--provenance=false', '--sbom=false',
            *(part for argument in arguments for part in ('--build-arg', argument)),
            '--file', dockerfile, '--tag', image(name), context], label=f'构建 {name} 镜像')


def build(work):
    agent = UTILS / AGENT_PROJECT / 'build/runtime'
    work.images.mkdir(parents=True, exist_ok=True)
    for service in SERVICES:
        with tempfile.TemporaryDirectory(dir=work.images) as context:
            prepare_context(bootable_jar(WORKSPACE / service / 'build/libs'), agent, Path(context))
            build_image(service, context, UTILS / 'ops/image/Dockerfile')
    for name, (context, dockerfile, arguments) in OTHERS.items():
        build_image(name, context, context / dockerfile, arguments)
    for bundle, names in BUNDLES.items():
        archive = work.archive(bundle)
        run(['docker', 'image', 'save', '--platform', PLATFORM, '--output', archive, *map(image, names)], label=f'打包 {bundle}')
        print(f'{bundle}，{archive.stat().st_size // 2 ** 20} MiB：' + '、'.join(names))


def load(work, bundles):
    for bundle in bundles:
        archive = work.archive(bundle)
        run(['docker', 'image', 'load', '--input', archive], label=f'装入 {bundle}')
        for name in BUNDLES[bundle]:
            run(['docker', 'image', 'inspect', image(name)], label=f'核对 {name} 镜像')
        archive.unlink()
        print('都已装进本机 Docker：' + '、'.join(BUNDLES[bundle]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest='action', required=True)
    for action in ('jars', 'build'):
        actions.add_parser(action)
    actions.add_parser('load').add_argument('bundles', nargs='+', choices=BUNDLES)
    args = parser.parse_args()
    if args.action == 'jars':
        jars()
    elif args.action == 'build':
        build(Workdir.current())
    else:
        load(Workdir.current(), args.bundles)


if __name__ == '__main__':
    guarded(main)
