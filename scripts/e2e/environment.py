#!/usr/bin/env python3
"""从零装一套中间件、置备 github-ci 环境、发布全部配置：调 utils 的 fresh_environment.py，加上这条流水线的占位输入。"""
import argparse
import re
import sys

from common import ENVIRONMENT, UTILS, StepFailed, Workdir, guarded, run, stream

# 没有缺省值或者在这里没有真东西可给的外部输入。都不是凭据，也都指不到任何真实的地方：.invalid 是保留域名，
# 永远解析不出来，流水线因此不会向外部模型服务发出一个请求。每一项对应 docs/e2e.md 里“没证明什么”的一行。
# 中间件的主机与端口不在这里给：那些是派生键，由 utils 按服务器参数文件算出来，用 --set 给会被拒。
NO_MODEL_SERVICE = 'https://models.invalid'
NO_MODEL_KEY = 'e2e-placeholder-not-a-key'
PLACEHOLDER_INPUTS = {
    'GITHUB_GATEWAY_PUBLIC_URL': 'https://gateway.invalid',
    'GITHUB_ADMIN_WEB_ORIGINS': 'https://admin.invalid',
    'GITHUB_GOOGLE_BASE_URL': NO_MODEL_SERVICE,
    'GITHUB_DEEPSEEK_BASE_URL': NO_MODEL_SERVICE,
    'GITHUB_QWEN_BASE_URL': NO_MODEL_SERVICE,
    'GITHUB_RAG_QWEN_BASE_URL': NO_MODEL_SERVICE,
    'GITHUB_GOOGLE_API_KEY': NO_MODEL_KEY,
    'GITHUB_DEEPSEEK_API_KEY': NO_MODEL_KEY,
    'GITHUB_QWEN_API_KEY': NO_MODEL_KEY,
    'GITHUB_RAG_QWEN_API_KEY': NO_MODEL_KEY,
}
# 探针与健康检查匿名打两个健康端点，要先放开这个开关再发布策略文件。
SWITCHES = {'GITHUB_FLEET_HTTP_ANONYMOUS_PROBES': 'true'}


def route_source(text):
    """`ip -4 route get` 输出里本机用来发包的地址。"""
    found = re.search(r'\bsrc (\d+(?:\.\d+){3})\b', text)
    if not found:
        raise StepFailed('取不到这台机器主网卡的 IPv4 地址')
    return found.group(1)


def primary_address():
    # 192.0.2.1 是文档保留地址：这里只查路由表，不发任何包。
    return route_source(run(['ip', '-4', 'route', 'get', '192.0.2.1'], label='查主网卡地址').stdout)


def fresh_arguments(address, work, kubernetes_host=None):
    """fresh_environment.py 的参数。给了 kubernetes_host 就让 OpenBao 同时接受这个集群的 ServiceAccount 令牌。"""
    arguments = ['--env', ENVIRONMENT, '--host-type', 'linux', '--advertise-host', address,
                 '--work-dir', str(work.fleet), '--profile', 'test']
    for name, value in {**PLACEHOLDER_INPUTS, **SWITCHES}.items():
        arguments += ['--set', f'{name}={value}']
    if kubernetes_host:
        arguments += ['--kubernetes-auth', '--kubernetes-host', kubernetes_host,
                      '--kubernetes-ca-file', str(work.cluster_ca),
                      '--token-reviewer-jwt-file', str(work.reviewer_token),
                      '--kubernetes-namespace', ENVIRONMENT]
    return arguments


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kubernetes', action='store_true',
                        help='同时配好 OpenBao 的 Kubernetes 认证；要先跑过 cluster.py create')
    args = parser.parse_args()
    work = Workdir.current()
    host = None
    if args.kubernetes:
        from cluster import api_server
        host = api_server(work)
    # 它的输出按约定只有步骤名与状态，可以直接进日志。
    stream([sys.executable, UTILS / 'ops/scripts/fresh_environment.py', *fresh_arguments(primary_address(), work, host)],
           cwd=UTILS, label='fresh_environment.py')


if __name__ == '__main__':
    guarded(main)
