"""个人 JVM 三种启动入口共用的制品校验与私有配置准备。"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile
from urllib.parse import unquote_to_bytes, urlsplit
import zipfile
import service_runtime_environment as service_env

ROOT = Path(__file__).resolve().parents[1]
PINNED_AGENT_SHA256 = "e43a270df53c6f423e0ab157be9c27ccc01d5dc3232e162fe54777573db2f149"
SERVICES = {
    "gateway": "com.kellen.GatewayApplication", "user": "com.kellen.UserApplication",
    "ai-agent": "com.kellen.agent.AiAgentApplication", "ai": "com.kellen.AiApplication",
    "ai-memory": "com.kellen.AiMemoryApplication", "rag": "com.kellen.RagApplication",
    "mcp": "com.kellen.McpApplication", "message": "com.kellen.MessageApplication",
    "report": "com.kellen.ReportApplication",
}
# Dubbo 自动端口只在单个 JVM 内缓存，不能给并行启动的独立提供方保留 socket。
RPC_PORTS = {"user": 27500, "rag": 27200, "ai-memory": 27301}
RPC_PORT_PROPERTY_NAMES = frozenset({"dubboprotocolport", "dubboprotocolstriport", "dubboporttobind",
                                     "tridubboporttobind", "dubboporttoregistry", "tridubboporttoregistry"})
SAFE_FIELDS = ",".join((
    "@timestamp", "log", "log.level", "service", "service.name", "service.version", "service.environment",
    "event", "summary", "duration_ms", "outcome", "stage", "error_type", "error_code", "trace_id", "span_id",
    "traffic_route_hop", "traffic_route_mode", "traffic_route_decision",
    "http_method", "http_route", "http_status", "request_bytes", "response_bytes", "request_body", "response_body",
    "request_body_complete", "response_body_complete", "request_body_omitted", "response_body_omitted",
    "ai_operation", "ai_provider", "ai_model", "ai_response_model", "ai_prompt_key", "ai_prompt_version",
    "ai_prompt_source", "ai_input_tokens", "ai_output_tokens", "ai_reasoning_tokens", "ai_usage_available",
    "ai_reasoning_kind", "ai_reasoning_present", "ai_input_summary", "ai_output_summary",
    "ai_finish_reason", "ai_input_characters", "ai_output_characters", "ai_message_count", "ai_document_count",
))
CONTROLLED_ENV_PREFIXES = ("OTEL_", "MANAGEMENT_SERVER_", "LOGGING_", "GITHUB_")
CONTROLLED_ENV_NAMES = {"JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "APP_ENV",
                        "SECURITY_ACTUATOR_TOKEN", "SPRING_APPLICATION_VERSION", "SPRING_APPLICATION_JSON",
                        "SPRING_CONFIG_ADDITIONAL_LOCATION", "SPRING_PROFILES_ACTIVE"}
# 现在只有一套环境，名字沿用最早的 github-dev（也是 Nacos 命名空间与信任域），本机托管入口在这里显式固定并核对；服务器与 Kubernetes
# 由那边的部署参数给。各服务的引导配置给地址、命名空间、账号、口令带缺省值（2026-12-25 起），本入口给的同名变量优先于缺省值；分组不给就是 DEFAULT_GROUP。
PERSONAL_ENVIRONMENT = "github-dev"
# 仓库里的引导配置按服务器写。网关在本机有三处不同：主端口只听本机、不登记到 Nacos、开放接口文档。
LOCAL_PROPERTIES = {"gateway": {"server.address": "127.0.0.1", "spring.cloud.nacos.discovery.register-enabled": "false",
                                "gateway.exposure.api-docs-enabled": "true"}}
# 灰度实例的 profile：在正常实例那一份之上再加 canary 段。
CANARY_PROFILES = "prod,canary"
IDE_IDENTITY_ENV_NAMES = frozenset({"GITHUB_ACTUATOR_TOKEN", "GITHUB_NACOS_SERVER_ADDR", "GITHUB_NACOS_NAMESPACE",
                                   "GITHUB_NACOS_GROUP", "GITHUB_NACOS_USERNAME", "GITHUB_NACOS_PASSWORD"})
# 源码工作目录的私有引导 yml 只决定 Nacos 地址与分组这类非机密连接信息。第5阶段 Nacos 开鉴权后，服务账号口令
# 只有 dev.env 一个私有来源，照常进 application.properties（CLI）与原生 env 文件（IDEA），不在各仓库引导 yml 各存一份。
LOCAL_NACOS_CONNECTION_KEYS = frozenset({"GITHUB_NACOS_SERVER_ADDR", "GITHUB_NACOS_GROUP"})
REASON_CODES = frozenset({"LAUNCH_BINDING_MISSING", "LAUNCH_BINDING_INVALID", "RUNTIME_PREFLIGHT_FAILED",
                          "IDE_PATH_MACRO_UNSUPPORTED", "IDE_PATH_INVALID", "IDE_FILE_URI_INVALID",
                          "IDE_REFERENCE_MISSING", "IDE_REFERENCE_MISMATCH", "IDE_REFERENCE_DUPLICATE",
                          "IDE_REFERENCE_SYNTAX_INVALID", "IDE_MODULE_MISMATCH",
                          "IDE_VM_ARGUMENTS_INVALID", "IDE_VM_OVERRIDE", "IDE_ENV_OVERRIDE",
                          "IDE_APPLICATION_ARGS_OVERRIDE", "IDE_APPLICATION_MISSING", "IDE_CONFIGURATION_INVALID",
                          "IDE_REPOSITORY_MISMATCH", "IDE_METADATA_CHANGED", "IDE_PREFLIGHT_CONFLICT",
                          "IDE_ENV_FILE_CONFLICT", "IDE_ENV_FILE_CHANGED", "IDE_PROFILE_INVALID"}) | service_env.REASON_CODES


class RuntimeValidationError(ValueError):
    """Only a fixed diagnostic code may escape validation; never include user values."""
    def __init__(self, reason_code):
        self.reason_code = reason_code if reason_code in REASON_CODES else "RUNTIME_PREFLIGHT_FAILED"
        super().__init__(self.reason_code)


def failure_reason(error):
    return error.reason_code if isinstance(error, (RuntimeValidationError,service_env.EnvironmentError)) else "RUNTIME_PREFLIGHT_FAILED"


def failure_hint(reason):
    if reason.startswith("LAUNCH_BINDING_"):
        return "check the restricted private launch binding; values omitted"
    if reason.startswith("SERVICE_ENV_"):
        return "check the owner-only per-service JSON environment and key scope; values omitted"
    if reason == "IDE_PROFILE_INVALID":
        return "clear Active profiles in the IDEA run configuration; dev and test were merged into the default prod profile"
    if reason.startswith("IDE_"):
        return "check the IDEA Application references, parameters and environment; values omitted"
    return "check private runtime inputs, artifacts and output permissions; values omitted"


def canonical_idea_path(value, root=ROOT, file_uri=False, forbidden=""):
    """Resolve only supported IDEA macros and a local file reference, then compare targets."""
    macros = {"$PROJECT_DIR$": str(root.resolve()), "$USER_HOME$": str(Path.home().resolve())}
    for macro, target in macros.items():
        value = value.replace(macro, target)
    if "$" in value:
        raise RuntimeValidationError("IDE_PATH_MACRO_UNSUPPORTED")
    if any(char in value for char in forbidden):
        raise RuntimeValidationError("IDE_REFERENCE_SYNTAX_INVALID")
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in value):
        raise RuntimeValidationError("IDE_FILE_URI_INVALID" if file_uri else "IDE_PATH_INVALID")
    try:
        if file_uri:
            parsed = urlsplit(value)
            if value[:5].lower() != "file:" or parsed.scheme != "file" or parsed.netloc or "?" in value or "#" in value:
                raise RuntimeValidationError("IDE_FILE_URI_INVALID")
            if re.search(r"%(?![0-9A-Fa-f]{2})", parsed.path):
                raise RuntimeValidationError("IDE_FILE_URI_INVALID")
            value = unquote_to_bytes(parsed.path).decode("utf-8", errors="strict")
            if "$" in value:
                raise RuntimeValidationError("IDE_PATH_MACRO_UNSUPPORTED")
            if any(char in value for char in forbidden):
                raise RuntimeValidationError("IDE_REFERENCE_SYNTAX_INVALID")
            if any(ord(char) < 0x20 or ord(char) == 0x7f for char in value):
                raise RuntimeValidationError("IDE_FILE_URI_INVALID")
        path = Path(value)
        if not path.is_absolute():
            raise RuntimeValidationError("IDE_PATH_INVALID")
        return path.resolve()
    except RuntimeValidationError:
        raise
    except (ValueError, OSError, UnicodeError):
        raise RuntimeValidationError("IDE_FILE_URI_INVALID" if file_uri else "IDE_PATH_INVALID") from None


def idea_reference(argument, receipt, root=ROOT):
    """Return a controlled reference key, or None for an unrelated VM argument."""
    # 这些值是各自启动协议中的单文件引用。先拒绝 options/list/group 语法，
    # 不能让 resolve('rogue.jar=/../controlled.jar') 折掉实际会执行的前缀。
    references = (("-javaagent:", "agent", False, "="),
                  ("-Dotel.javaagent.extensions=", "privacy", False, ",;"),
                  ("-Dotel.javaagent.configuration-file=", "agent_config", False, ""),
                  ("-Dspring.config.additional-location=", "app_config", True, ",;"))
    for prefix, key, file_uri, forbidden in references:
        if argument.startswith(prefix):
            actual = canonical_idea_path(argument[len(prefix):], root, file_uri, forbidden)
            if actual != Path(receipt[key]).resolve():
                raise RuntimeValidationError("IDE_REFERENCE_MISMATCH")
            return key
    return None


def idea_vm_arguments(value):
    try:
        return shlex.split(value)
    except ValueError:
        raise RuntimeValidationError("IDE_VM_ARGUMENTS_INVALID") from None


def controlled_environment(environment, service=None):
    return {key: value for key, value in environment.items()
            if not controlled_env_name(key, service)}


def local_environment(service):
    """本机差别写成进程环境变量的名字：IDEA 入口不加载 application.properties，只认这个。"""
    return {re.sub(r"[.-]", "_", name).upper(): value for name, value in LOCAL_PROPERTIES.get(service, {}).items()}


def managed_property(name, service=None):
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return (service_env.controlled_service_name(name) or (service in RPC_PORTS and normalized in RPC_PORT_PROPERTY_NAMES)
            or normalized in {re.sub(r"[^a-z0-9]", "", key) for key in LOCAL_PROPERTIES.get(service, {})}
            or (service == "gateway" and normalized == "gatewayobservabilityclientspanenabled")
            or normalized.startswith(("otel", "management", "securityactuator", "logging", "github", "appenv", "fleetobservability",
                                      "springapplicationversion", "springapplicationname", "springapplicationjson",
                                      "springconfig", "springprofiles")))


def controlled_env_name(name, service=None):
    return managed_property(name, service) or name in {"JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"}


def ide_controlled_env_name(name, receipt):
    """IDE inherits shell tooling too; only actual project GitHub keys are overrides."""
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    if service_env.controlled_service_name(name):
        return True
    if normalized.startswith("github"):
        project_names = receipt.get("project_environment_names", ())
        protected = {re.sub(r"[^a-z0-9]", "", key.lower())
                     for key in (*IDE_IDENTITY_ENV_NAMES, *project_names) if isinstance(key, str)}
        return normalized in protected
    return controlled_env_name(name, receipt.get("service"))


def validate_idea_application_args(arguments, receipt):
    if any(argument.startswith("--") and ide_controlled_env_name(argument[2:].split("=", 1)[0], receipt)
           for argument in arguments):
        raise RuntimeValidationError("IDE_APPLICATION_ARGS_OVERRIDE")


def private_output(path):
    """生成配置不得落入可跟踪的 Git 路径；不依赖调用者碰巧使用默认 build/。"""
    path = Path(path).absolute()
    for ancestor in path.parents:
        if (ancestor / ".git").exists():
            result = subprocess.run(["git", "-C", str(ancestor), "check-ignore", "--quiet", "--", str(path)],
                                    capture_output=True)
            if result.returncode:
                raise ValueError("private output must be outside Git or explicitly ignored")
            break


def validate_application_args(arguments, service=None):
    if any(argument.startswith("--") and managed_property(argument[2:].split("=", 1)[0], service) for argument in arguments):
        raise ValueError("application argument overrides private runtime configuration")


def private_file(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("private input must be a regular file")
    info = path.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 1024 * 1024:
        raise ValueError("private input owner, permissions or size invalid")
    return path


def validate_private_bootstrap(repo):
    """私有引导文件可以没有：引导配置里有缺省值。有就只核归属和 Git 边界，由 Spring 读取实际值。"""
    repo = repo.resolve()
    config = repo / "config"
    if config.is_symlink():
        raise ValueError("service private bootstrap directory must not be a symlink")
    files = [config / name for name in ("application-prod.properties", "application-prod.yml", "application-prod.yaml")]
    present = [path for path in files if path.exists() or path.is_symlink()]
    if not present:
        return []
    from workspace import git
    top = git(repo, "rev-parse", "--show-toplevel", optional=True)
    if top.returncode or Path(top.stdout.strip()).resolve() != repo:
        raise ValueError("service private bootstrap must belong to the service Git root")
    for path in present:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in {0o400, 0o600} or info.st_nlink != 1):
            raise ValueError("service private bootstrap must be an owner-only regular file")
        ignored = git(repo, "check-ignore", "--quiet", "--", str(path.relative_to(repo)), optional=True)
        if ignored.returncode:
            raise ValueError("service private bootstrap must be ignored and untracked")
    return present


def private_env(path, prefixes):
    values = {}
    for line in private_file(path).read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        if not key.startswith(prefixes) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in values:
            raise ValueError("private environment key invalid")
        parsed = shlex.split(value)
        if len(parsed) > 1 or any(c in value for c in ("\x00", "\r", "\n")):
            raise ValueError("private environment value invalid")
        values[key] = parsed[0] if parsed else ""
    return values


def verified_jar(path_key, digest_key, version, environment=None):
    environment = os.environ if environment is None else environment
    path = Path(environment[path_key]).resolve(strict=True)
    digest = environment[digest_key]
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("runtime jar checksum mismatch")
    if path_key == "OTEL_JAVAAGENT_PATH" and digest != PINNED_AGENT_SHA256:
        raise ValueError("agent is not the pinned official artifact")
    with zipfile.ZipFile(path) as jar:
        manifest = jar.read("META-INF/MANIFEST.MF").decode("utf-8").replace("\r\n ", "").replace("\n ", "")
    fields = dict(line.split(": ", 1) for line in manifest.splitlines() if ": " in line)
    if fields.get("Implementation-Version") != version:
        raise ValueError("runtime jar version mismatch")
    if path_key == "FLEET_PRIVACY_EXTENSION_PATH" and fields.get("Fleet-Agent-Version") != "2.33.1":
        raise ValueError("privacy extension agent version mismatch")
    return path


def runtime_inputs(runtime_env, dev_env):
    environment = private_env(dev_env, ("GITHUB_",))
    environment.update(private_env(runtime_env, ("OTEL_", "FLEET_")))
    if not environment.get("GITHUB_ACTUATOR_TOKEN") or environment.get("GITHUB_NACOS_NAMESPACE") != PERSONAL_ENVIRONMENT:
        raise ValueError("personal namespace or actuator token invalid")
    agent = verified_jar("OTEL_JAVAAGENT_PATH", "OTEL_JAVAAGENT_SHA256", "2.33.1", environment)
    privacy = verified_jar("FLEET_PRIVACY_EXTENSION_PATH", "FLEET_PRIVACY_EXTENSION_SHA256", "0.1.2", environment)
    endpoint = urlsplit(environment["OTEL_EXPORTER_OTLP_ENDPOINT"])
    if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise ValueError("collector endpoint invalid")
    ratio = environment.get("FLEET_TRACE_RATIO", "0.1")
    if not re.fullmatch(r"(?:0(?:\.\d+)?|1(?:\.0+)?)", ratio):
        raise ValueError("trace ratio invalid")
    return environment, agent, privacy


def secure_directory(path, create=True):
    path = Path(path)
    private_output(path / ".private-output-probe")
    # 不允许已存在的父级 symlink 把受限输出导向其它位置。
    for item in (path, *path.parents):
        if item.is_symlink() and item.lstat().st_uid != 0:
            raise ValueError("private output path must not traverse a symlink")
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.exists() and (path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077):
        raise ValueError("private output directory must be owner-only")
    return path


def write_private(path, data):
    path = Path(path)
    private_output(path)
    secure_directory(path.parent)
    if path.exists() or path.is_symlink():
        private_file(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".prepare-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(data)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def properties(values):
    def escape(value):
        result = []
        for char in str(value):
            if char in "\\=:#! ":
                result.append("\\" + char)
            elif char in "\r\n\t":
                result.append({"\r": "\\r", "\n": "\\n", "\t": "\\t"}[char])
            elif not 0x20 <= ord(char) <= 0x7e:
                encoded = char.encode("utf-16-be")
                result.extend("\\u" + encoded[i:i + 2].hex() for i in range(0, len(encoded), 2))
            else:
                result.append(char)
        return "".join(result)
    return "".join(f"{escape(key)}={escape(value)}\n" for key, value in values.items())


def checkout_version(service, root=ROOT):
    text = (root / service / "build.gradle").read_text()
    match = re.search(r"(?m)^version\s*=\s*['\"]([^'\"]+)['\"]", text)
    if not match:
        raise ValueError("service version must be explicit")
    return match.group(1)


def binding_path(root=ROOT):
    return root / "build/observability-runtime/launch.json"


def load_binding(root=ROOT):
    path = binding_path(root)
    if not path.exists():
        raise RuntimeValidationError("LAUNCH_BINDING_MISSING")
    try:
        result = json.loads(private_file(path).read_text(),object_pairs_hook=service_env._pairs)
        if not {"runtime_env", "dev_env", "state_dir"} <= set(result) or set(result)-{"runtime_env","dev_env","state_dir","service_envs"}:
            raise ValueError("local launch binding invalid")
        refs=service_env.binding_references(result.pop("service_envs",{}))
        loaded={key:Path(value) for key,value in result.items()}
        if refs:loaded["service_envs"]=refs
        return loaded
    except (ValueError, TypeError, OSError):
        raise RuntimeValidationError("LAUNCH_BINDING_INVALID") from None


def configure_binding(runtime_env, dev_env, state_dir, root=ROOT, service_envs=None):
    runtime_inputs(runtime_env, dev_env)
    result = {"runtime_env": str(Path(runtime_env).absolute()), "dev_env": str(Path(dev_env).absolute()),
              "state_dir": str(Path(state_dir).absolute())}
    if service_envs is None and binding_path(root).exists():
        service_envs=load_binding(root).get("service_envs",{})
    refs=service_env.binding_references(service_envs or {})
    for name,path in refs.items():service_env.load_service_environment(path,name)
    if refs:result["service_envs"]={name:str(path) for name,path in refs.items()}
    write_private(binding_path(root), json.dumps(result, indent=2) + "\n")


def prepare(service, version, runtime_env, dev_env, state_dir, write=True, service_envs=None,
            service_env_file=None, local_repo=None, canary=False):
    """canary=True 准备的是和正常实例同机的灰度实例：文件与日志另放一份，不占正常实例固定的 Dubbo 端口与管理端口。"""
    if service not in SERVICES or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}", version):
        raise ValueError("service or version invalid")
    if canary and service == "gateway":
        raise ValueError("gateway routes the traffic and has no canary instance")
    instance = f"{service}-canary" if canary else service
    environment, agent, privacy = runtime_inputs(runtime_env, dev_env)
    overrides,env_metadata=service_env.select_environment(service,service_envs,service_env_file)
    # 原生 env 文件是 IDEA 入口唯一的进程环境来源：本服务私有 JSON 的键、dev.env 中只能由进程环境提供的运行时键，加上本机与服务器的差别。
    native_contents=service_env.native_env_contents({**local_environment(service),**service_env.runtime_environment(environment,service),**overrides})
    # Server Jar 没有服务源码工作目录，继续使用独立的私有 env。
    bootstrap = validate_private_bootstrap(local_repo) if local_repo is not None else []
    local_nacos_yaml = bool(bootstrap) and all(path.suffix in {".yml", ".yaml"} for path in bootstrap)
    state = Path(state_dir).absolute()
    directory = state / "prepared" / instance
    logs = state / "logs"
    secure_directory(state, create=write)
    secure_directory(directory, create=write)
    secure_directory(logs, create=write)
    app = service_env.github_environment(environment,service)
    for key in overrides:app.pop(key,None)
    if local_nacos_yaml:
        for key in LOCAL_NACOS_CONNECTION_KEYS:
            app.pop(key, None)
    app.update({**LOCAL_PROPERTIES.get(service, {}), "GITHUB_NACOS_NAMESPACE": PERSONAL_ENVIRONMENT,
                "security.actuator.token": environment["GITHUB_ACTUATOR_TOKEN"],
                "spring.application.version": version, "logging.file.name": str(logs / f"{instance}.json"),
                "logging.structured.format.file": "ecs", "logging.structured.format.console": "ecs",
                "logging.structured.json.include": SAFE_FIELDS,
                # 固定 SPI 逐键合并安全字段，避免 agent MDC 与业务 KVP 重名使 ECS 整条丢失。
                "logging.structured.json.context.include": "false",
                "logging.logback.rollingpolicy.max-file-size": "10MB",
                "logging.logback.rollingpolicy.max-history": "3",
                "logging.logback.rollingpolicy.total-size-cap": "40MB",
                "fleet.observability.enabled": "true",
                "fleet.observability.max-body-bytes": "8192",
                "fleet.observability.max-ai-content-characters": "2048",
                "fleet.observability.ai-content-enabled": "false"})
    # 灰度实例的 Dubbo 端口由系统现分（Nacos 里写的 -1），也不另开管理端口：两种固定端口都被正常实例占着。
    rpc_port = None if canary else RPC_PORTS.get(service)
    if rpc_port is not None:
        app["dubbo.protocol.port"] = str(rpc_port)
    if service in {"gateway", "ai-agent"} and not canary:
        address = ipaddress.ip_address(environment["FLEET_MANAGEMENT_BIND_ADDRESS"])
        if not address.is_private or address.is_unspecified or address.is_loopback:
            raise ValueError("management interface must be an explicit private address")
        app.update({"management.server.address": str(address),
                    "management.server.port": "17100" if service == "gateway" else "17310"})
    telemetry = {"otel.javaagent.extensions": str(privacy), "otel.service.name": service,
                 "otel.resource.attributes": f"service.version={version},deployment.environment.name={PERSONAL_ENVIRONMENT}",
                 "otel.exporter.otlp.protocol": "http/protobuf",
                 "otel.exporter.otlp.endpoint": environment["OTEL_EXPORTER_OTLP_ENDPOINT"],
                 "otel.exporter.otlp.headers": environment.get("OTEL_EXPORTER_OTLP_HEADERS", ""),
                 "otel.traces.exporter": "otlp", "otel.metrics.exporter": "none", "otel.logs.exporter": "none",
                 "otel.propagators": "tracecontext", "otel.span.event.count.limit": "0",
                 # 本入口限定个人开发环境；不让远端sampled=0或旧比例静默丢请求。
                 "otel.traces.sampler": "always_on",
                 "otel.bsp.max.queue.size": "256", "otel.bsp.max.export.batch.size": "32",
                 "otel.exporter.otlp.timeout": "1000"}
    if service == "gateway":
        # 精确停用 2.33.1 的 Reactor Netty 客户端模块；不能用 reactor-netty/netty 总开关停掉 SERVER。
        # 公共 HTTP Instrumenter 与 Reactor bridge 抑制底层重复 CLIENT，接管整段 body 终态。
        telemetry["otel.instrumentation.reactor-netty-1.0.enabled"] = "false"
        app["gateway.observability.client-span-enabled"] = "true"
    agent_config, app_config = directory / "agent.properties", directory / "application.properties"
    service_config=directory/"service.env"
    for path in (agent_config, app_config,service_config):
        if path.exists() or path.is_symlink():
            private_file(path)
    if write:
        write_private(agent_config, properties(telemetry))
        write_private(app_config, properties(app))
        write_private(service_config,native_contents)
    # 回执只有文件路径、版本、固定开关和项目配置键名；令牌、地址等值不回显。
    return {"service": service, "version": version, "canary": canary, "rpc_port": rpc_port, "files_written": write,
            "agent": str(agent), "privacy": str(privacy),
            "agent_config": str(agent_config), "app_config": str(app_config),
            "service_env_config":str(service_config),"service_env_sha256":hashlib.sha256(native_contents.encode("utf-8")).hexdigest(),
            "service_environment":env_metadata, "local_nacos_yaml": local_nacos_yaml,
            "project_environment_names": sorted({key for key in (*environment,*overrides) if key.startswith("GITHUB_")}),
            "jvm_arguments": [f"-javaagent:{agent}", f"-Dotel.javaagent.extensions={privacy}",
                              f"-Dotel.javaagent.configuration-file={agent_config}",
                              f"-Dspring.config.additional-location={app_config.as_uri()}"]}


def launch_environment(base, service, receipt):
    """CLI 仅把已校验的本服务键放入目标 OS 环境，不经参数或公共 JSON 传值。"""
    if receipt.get("service")!=service:raise service_env.EnvironmentError("SERVICE_ENV_SCOPE_INVALID")
    metadata=receipt.get("service_environment")
    overrides=service_env.load_service_environment(metadata["path"],service,metadata["sha256"])[0] if metadata else {}
    environment=service_env.process_environment(controlled_environment(base,service),service,overrides)
    # 终端里带来的 APP_ENV 上面已经去掉；起的是不是灰度实例，只由启动器的开关决定。
    return {**environment,"APP_ENV":CANARY_PROFILES} if receipt.get("canary") else environment


def idea_service_environment(config, receipt, root=ROOT, update=False):
    """原生 envFilePaths 的精确受管引用；未知用户文件保留并拒绝接管。"""
    paths=config.findall("option[@name='envFilePaths']")
    if len(paths)>1:raise RuntimeValidationError("IDE_ENV_FILE_CONFLICT")
    if not paths:
        if not update:raise RuntimeValidationError("IDE_ENV_FILE_CONFLICT")
        import xml.etree.ElementTree as ET
        outer=ET.SubElement(config,"option",name="envFilePaths")
        ET.SubElement(outer,"option",value=receipt["service_env_config"])
    else:
        outer=paths[0]
        if outer.attrib!={"name":"envFilePaths"}or len(outer)!=1:
            raise RuntimeValidationError("IDE_ENV_FILE_CONFLICT")
        item=outer[0]
        if item.tag!="option"or set(item.attrib)!={"value"}or len(item):raise RuntimeValidationError("IDE_ENV_FILE_CONFLICT")
        if canonical_idea_path(item.get("value",""),root)!=Path(receipt["service_env_config"]).resolve():
            raise RuntimeValidationError("IDE_ENV_FILE_CONFLICT")
    if not update:
        try:service_env.private_bytes(receipt["service_env_config"],receipt["service_env_sha256"],allow_system_aliases=True)
        except service_env.EnvironmentError:raise RuntimeValidationError("IDE_ENV_FILE_CHANGED")from None


def check_idea_runtime(service, receipt, root=ROOT):
    """IDE 每次运行前拒绝用户 VM/env 中会覆盖受控配置的值，不输出其内容。"""
    import workspace
    if any(ide_controlled_env_name(key, receipt) for key in os.environ):
        raise RuntimeValidationError("IDE_ENV_OVERRIDE")
    try:
        tree = workspace.parse_idea_xml(root / ".idea/workspace.xml")
    except Exception:
        raise RuntimeValidationError("IDE_CONFIGURATION_INVALID") from None
    matched = False
    for config in tree.getroot().findall("./component[@name='RunManager']/configuration"):
        if config.get("type") not in {"SpringBootApplicationConfigurationType", "Application"}:
            continue
        options = {item.get("name"): item.get("value", "") for item in config.findall("option")}
        main = options.get("SPRING_BOOT_MAIN_CLASS", options.get("MAIN_CLASS_NAME"))
        if main != SERVICES[service]:
            continue
        module = config.find("module")
        if module is None or module.get("name") not in {service, f"{service}.main"}:
            raise RuntimeValidationError("IDE_MODULE_MISMATCH")
        # 只剩缺省的 prod：还写着 dev 或 test 时 Nacos 配置不会导入，服务起不来，在这里先说清楚。
        if options.get("ACTIVE_PROFILES", "") not in {"", "prod"}:
            raise RuntimeValidationError("IDE_PROFILE_INVALID")
        if receipt.get("local_nacos_yaml"):
            workdir = options.get("WORKING_DIRECTORY", "")
            if not workdir:
                raise RuntimeValidationError("IDE_PATH_INVALID")
            # IDEA 原生 Spring Boot 配置把工作目录存成 file: URI；与其它受控引用同样规范化后再比较。
            if canonical_idea_path(workdir, root, file_uri=workdir[:5].lower() == "file:") != (root / service).resolve():
                raise RuntimeValidationError("IDE_PATH_INVALID")
        arguments = idea_vm_arguments(options.get("VM_PARAMETERS", ""))
        references = set()
        for argument in arguments:
            reference = idea_reference(argument, receipt, root)
            if reference is not None:
                if reference in references:
                    raise RuntimeValidationError("IDE_REFERENCE_DUPLICATE")
                references.add(reference)
                continue
            if argument.startswith("-javaagent:") or (argument.startswith("-D") and ide_controlled_env_name(argument[2:].split("=", 1)[0], receipt)):
                raise RuntimeValidationError("IDE_VM_OVERRIDE")
        # 观测可选：完全不挂探针与观测配置时按不开观测放行（service.env 仍照常刷新）；只挂一部分视为配错。
        if references and references != {"agent", "privacy", "agent_config", "app_config"}:
            raise RuntimeValidationError("IDE_REFERENCE_MISSING")
        try:
            validate_idea_application_args(idea_vm_arguments(options.get("PROGRAM_PARAMETERS", "")), receipt)
        except ValueError:
            raise RuntimeValidationError("IDE_APPLICATION_ARGS_OVERRIDE") from None
        for item in config.findall("./envs/env"):
            key = item.get("name", "")
            if ide_controlled_env_name(key, receipt):
                raise RuntimeValidationError("IDE_ENV_OVERRIDE")
        idea_service_environment(config,receipt,root)
        matched = True
    if not matched:
        raise RuntimeValidationError("IDE_APPLICATION_MISSING")
