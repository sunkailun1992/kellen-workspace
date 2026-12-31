#!/usr/bin/env python3
"""给 kind 集群备好集群外的那一套：从零装中间件，置备 github-ci 环境，发布全部配置，并让 OpenBao 接受这个集群的 ServiceAccount 令牌。

直接跑 utils 检出里的 fresh_environment.py，加上这条流水线的占位输入；要先跑过 cluster.py create。装在服务器上的走安装镜像，见
install.py。
"""
import sys

from cluster import api_server
from common import ENVIRONMENT, UTILS, Workdir, guarded, primary_address, stream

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


def fresh_arguments(address, work, kubernetes_host):
    """fresh_environment.py 的参数；--kubernetes-auth 起的几项让 OpenBao 接受这个集群的令牌。"""
    arguments = ['--env', ENVIRONMENT, '--host-type', 'linux', '--advertise-host', address, '--work-dir', str(work.fleet)]
    for name, value in PLACEHOLDER_INPUTS.items():
        arguments += ['--set', f'{name}={value}']
    return arguments + ['--kubernetes-auth', '--kubernetes-host', kubernetes_host, '--kubernetes-ca-file', str(work.cluster_ca),
                        '--token-reviewer-jwt-file', str(work.reviewer_token), '--kubernetes-namespace', ENVIRONMENT]


def main():
    work = Workdir.current()
    # 它的输出按约定只有步骤名与状态，可以直接进日志。
    stream([sys.executable, UTILS / 'ops/scripts/fresh_environment.py', *fresh_arguments(primary_address(), work, api_server(work))],
           cwd=UTILS, label='fresh_environment.py')


if __name__ == '__main__':
    guarded(main)
