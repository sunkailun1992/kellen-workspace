#!/usr/bin/env python3
"""给 GitHub 托管的执行器腾磁盘、放宽 inotify 上限，再打印会用到的工具版本。

会删掉预装的工具目录，所以只认 GitHub 托管的一次性机器；自托管执行器和自己的电脑一律拒绝。
"""
import os
import shutil

from common import StepFailed, guarded, run, stream

# 这条流水线用不到的大件（安卓 SDK、.NET、vcpkg、Homebrew、CodeQL）。目录随执行器镜像变，没有的跳过。
REMOVABLE = ('/usr/local/lib/android', '/usr/share/dotnet', '/usr/local/share/vcpkg', '/home/linuxbrew',
             '/opt/hostedtoolcache/CodeQL')
# kind 官方“已知问题”一节的数值：一个节点里几十个容器，缺省上限会报 too many open files。
INOTIFY = {'fs.inotify.max_user_watches': 524288, 'fs.inotify.max_user_instances': 512}
VERSIONS = (('docker', 'version', '--format', 'docker {{.Server.Version}}'), ('docker', 'compose', 'version'),
            ('kind', 'version'), ('kubectl', 'version', '--client'), ('helm', 'version', '--short'), ('ruby', '--version'),
            ('java', '-version'))


def free_gib():
    return shutil.disk_usage('/').free // 2 ** 30


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise StepFailed('这一步会删掉机器上预装的工具，只在 GitHub 托管的执行器上跑')
    before = free_gib()
    run(['sudo', '-n', 'rm', '-rf', *(path for path in REMOVABLE if os.path.isdir(path))], label='删除预装工具')
    run(['docker', 'image', 'prune', '--all', '--force'], label='清掉预拉的镜像')
    print(f'根分区可用空间：{before} GiB → {free_gib()} GiB')
    run(['sudo', '-n', 'sysctl', *(f'{name}={value}' for name, value in INOTIFY.items())], label='放宽 inotify 上限')
    for command in VERSIONS:
        stream(command)


if __name__ == '__main__':
    guarded(main)
