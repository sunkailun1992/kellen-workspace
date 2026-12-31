"""端到端冒烟各脚本共用的约定：服务、批次、目录，以及跑命令、等待、遮值这几个小工具。

脚本都由 .github/workflows/e2e.yml 在一次性的执行器上调用，只用 Python 标准库。中间件、镜像、chart 与服务器编排
全部取自旁边检出的 utils；一次运行的产出都放在环境变量 FLEET_E2E_ROOT 指的目录里。
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import time

WORKSPACE = Path(__file__).resolve().parents[2]
UTILS = WORKSPACE / 'utils'
ENVIRONMENT = 'github-ci'

# 分批启动：4 核的执行器上 9 个 JVM 一起启动会互相拖到超时。
# user 单独先起，别的服务要向它取用户上下文；网关放最后，它起来时后面的服务都已登记。
BATCHES = (('user',), ('message', 'rag', 'ai-memory'), ('report', 'mcp', 'ai'), ('ai-agent', 'gateway'))
SERVICES = tuple(service for batch in BATCHES for service in batch)
READY_TIMEOUT_SECONDS = 480

# 只在这次运行里用的本地镜像名，不推送也不从任何仓库拉。
IMAGE_REGISTRY = 'localhost/fleet'
IMAGE_TAG = 'e2e'


def image(service):
    return f'{IMAGE_REGISTRY}/{service}:{IMAGE_TAG}'


class StepFailed(RuntimeError):
    """一步没通过。说明里只有名字与状态；detail 是外部命令的输出，可能带私有值，只由 guarded 遮过再显示。"""

    def __init__(self, summary, detail=''):
        super().__init__(summary)
        self.detail = detail


class Workdir:
    """一次运行的全部产出，跟着执行器一起销毁。"""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.fleet = self.root / 'fleet'                          # fresh_environment.py 与安装镜像的 --work-dir
        self.middleware = self.fleet / 'middleware'
        self.services = self.fleet / 'services'
        self.environment_file = self.fleet / 'env' / f'{ENVIRONMENT}.env'
        self.service_env = self.fleet / 'service-env'
        self.public = self.fleet / 'data' / 'public'
        self.images = self.root / 'images'
        self.kube = self.root / 'kube'
        self.kubeconfig = self.kube / 'config'
        self.cluster_ca = self.kube / 'ca.crt'
        self.reviewer_token = self.kube / 'reviewer.jwt'
        self.password = self.root / 'administrator' / 'password'  # 第一个管理员改好的口令，utils 的 rehearsal_login.py 写的
        self.stand_in_key = self.root / 'stand-in' / 'key'        # 上游模型的替身认哪个密钥
        self.stand_in_log = self.root / 'stand-in' / 'log'
        self.seed = self.root / 'seed.json'
        self.canary_seed = self.root / 'canary-seed.json'
        self.diagnostics = self.root / 'diagnostics'

    def archive(self, bundle):
        """一个镜像包放在哪里；有哪几个包见 images.py。"""
        return self.images / f'{bundle}.tar'

    @property
    def private_files(self):
        """不在安装目录里的私有材料，遮值时一起算进去。"""
        return self.seed, self.canary_seed, self.reviewer_token, self.password, self.stand_in_key

    @classmethod
    def current(cls):
        root = os.environ.get('FLEET_E2E_ROOT', '')
        if not os.path.isabs(root):
            raise StepFailed('要先把环境变量 FLEET_E2E_ROOT 设成一个绝对路径，放在任何 Git 仓库之外')
        return cls(root)


# ---------- 跑命令与等待 ----------

def run(command, *, label=None, check=True, **options):
    """跑一条命令并返回结果，输出不进日志；失败时输出放进 StepFailed 的 detail。"""
    command = [str(part) for part in command]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                            errors='replace', **options)
    if check and result.returncode:
        raise StepFailed(f'{label or Path(command[0]).name} 失败（退出码 {result.returncode}）',
                         result.stdout + result.stderr)
    return result


def stream(command, *, label=None, **options):
    """输出直接进日志；只用于输出里没有私有值的命令。"""
    command = [str(part) for part in command]
    result = subprocess.run(command, **options)
    if result.returncode:
        raise StepFailed(f'{label or Path(command[0]).name} 失败（退出码 {result.returncode}）')


def wait_until(pending, label, timeout, interval=5, clock=time.monotonic, sleep=time.sleep):
    """反复问 pending() 还在等什么，直到它说没有；超时就报还差的那一句。pending 自己抛错表示不用再等。"""
    deadline = clock() + timeout
    while True:
        waiting = pending()
        if not waiting:
            return
        if clock() >= deadline:
            raise StepFailed(f'{label}：等了 {timeout} 秒，还差 {waiting}')
        sleep(interval)


def write_private(path, text):
    """先建成 0600 再写内容，中间没有别人能读到的一刻。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as target:
        target.write(text)


# ---------- 这台机器的地址 ----------

def route_source(text):
    """`ip -4 route get` 输出里本机用来发包的地址。"""
    found = re.search(r'\bsrc (\d+(?:\.\d+){3})\b', text)
    if not found:
        raise StepFailed('取不到这台机器主网卡的 IPv4 地址')
    return found.group(1)


def primary_address():
    # 192.0.2.1 是文档保留地址：这里只查路由表，不发任何包。
    return route_source(run(['ip', '-4', 'route', 'get', '192.0.2.1'], label='查主网卡地址').stdout)


# ---------- 旁边的 utils ----------

def utils_checks():
    """utils 的 ops/tests/rehearsal_checks.py。参数文件解析、容器状态、遮值与日志收集只有那一份实现。"""
    directory = str(UTILS / 'ops' / 'tests')
    if directory not in sys.path:
        # 放在末尾：这个目录里的模块不会盖住同名的 e2e 模块。
        sys.path.append(directory)
    import rehearsal_checks
    return rehearsal_checks


def middleware_parameters(work):
    return utils_checks().compose_parameters((work.middleware / '.env').read_text(encoding='utf-8'))


def middleware_project(parameters):
    """中间件那份编排的项目名；参数文件里没写时用 utils 约定的缺省值。"""
    return parameters.get('MW_PROJECT') or 'fleet-mw'


def environment_values(work):
    return utils_checks().private_environment(work.environment_file)


def redactor(work):
    checks = utils_checks()
    return checks.Redactor(checks.private_values(checks.Layout(work.fleet, ENVIRONMENT), work.private_files))


def shown(text, limit=8000):
    """遮掉这次运行全部私有值之后的末尾一段；遮值清单读不全时不显示原文。"""
    try:
        return redactor(Workdir.current()).clean(text)[-limit:]
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        return f'（细节没有显示：遮值清单读不全，{type(error).__name__}）'


def guarded(main):
    """脚本入口：没通过就先说是哪一步，再给遮过私有值的细节，以 1 退出。"""
    try:
        main()
    except RuntimeError as error:   # StepFailed，以及 utils 核对脚本自己的 CheckFailed
        print(f'没有通过：{error}', file=sys.stderr)
        detail = getattr(error, 'detail', '').strip()
        if detail:
            print(shown(detail), file=sys.stderr)
        raise SystemExit(1) from None
