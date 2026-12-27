# 服务启动凭据边界

本入口仅为清单中的九个个人 Java 服务准备启动输入，不读取公司配置。源码接线、私有配置生成、IDE 内存刷新、真实 Run/Debug、目标 JVM 生效分别验收；本文不表示任何本机绑定、IDE 或运行进程已修改。

## 现行归属

- 存储连接与业务凭据由 AI DB 控制面管理。`GITHUB_MINIO_*`、OSS/COS/S3/storage 家族及旧 Aliyun 存储 access key 不再写入任何服务的受管 application.properties。
- 公开模板中的 Google/DeepSeek/Qwen 变量只分发给 ai-agent；RAG Qwen embedding/Engine 变量只分发给 rag。没有声明消费者的 `GITHUB_*_API_KEY` 默认不广播。数据库、JWT/HMAC 及其它现行基础配置本批保持原行为，不宣称已完成所有凭据的独立治理。
- `AI_STORAGE_KEK_B64`、`AI_STORAGE_KEK_ID`、`AI_STORAGE_ALLOWED_ORIGINS` 和 `AI_MODELCONTROLPLANE_APIBASEURL`、`AI_MODELCONTROLPLANE_APIKEY`、`AI_MODELCONTROLPLANE_CONSOLEBASEURL` 只允许 AI 的私有 OS 环境输入。KEK 不进入 application.properties、JVM `-D`、业务参数、IDE XML 值、Git 或启动回执。
- `AI_MODELCONTROLPLANE_VERIFICATIONFILE` 可为 AI 指定本机脱敏验收文件的绝对路径。页面将历史结果和时间关联到同一模型部署，文件应通过实际验收生成。
- 环境文件可以提供当前消费方的真实 provider key 或 LiteLLM 应用 key；入口不执行模型调用、不自动更改 Nacos、不推定业务已切换到 LiteLLM。

- 服务专属凭据（2026-11-20 第5阶段）：`GITHUB_KEYCLOAK_GATEWAY_CLIENT_SECRET` 只给 gateway，`GITHUB_KEYCLOAK_AI_CLIENT_SECRET` 只给 ai，`GITHUB_KEYCLOAK_RAG_CLIENT_SECRET` 只给 rag，`GITHUB_KEYCLOAK_USER_ADMIN_CLIENT_SECRET` 只给 user；`GITHUB_ROCKETMQ_USER_*` 只给 user，`GITHUB_ROCKETMQ_MESSAGE_*` 只给 message；`GITHUB_NACOS_ADMIN_*` 只给运维脚本、不进任何服务。`GITHUB_ROCKETMQ_HOST/PORT` 这类地址与服务用的 `GITHUB_NACOS_USERNAME/PASSWORD` 照常分发给全部服务（地址在发布时渲染进 Nacos 的共享地址表，见下）。
- 运行时环境键（2026-11-21 第5阶段；2026-12-25 随 utils 2.6.0 调整）：Nacos 里只放占位符的四个 Keycloak 客户端密钥与四个模型 key（`GITHUB_GOOGLE_API_KEY`、`GITHUB_DEEPSEEK_API_KEY`、`GITHUB_QWEN_API_KEY` 只给 ai-agent，`GITHUB_RAG_QWEN_API_KEY` 只给 rag），以及登录 Nacos 用的 `GITHUB_NACOS_USERNAME/PASSWORD`，只能由服务进程环境提供。地址不在此列：Keycloak 签发地址、OpenBao 地址、模型入口地址、RAG 引擎地址、网关对外地址等都在发布时从环境的私有输入渲染进 Nacos 的共享地址表 `reuse-configuration.yaml`，换服务器只改那一处再重新发布。例外是 OpenBao 地址：私有 JSON 里还留着 `FLEET_SECURITY_IDENTITY_OPENBAO_URI` 的服务会盖过地址表，换地址时要一并删掉或改掉（见「每服务私有 JSON」）。Jar/CLI 经受管 application.properties 拿到；IDEA 原生入口不挂 JVM 参数、不加载该文件，改由每服务原生 env 文件提供，范围与 application.properties 相同（客户端密钥只给各自服务，没有声明消费者的 Keycloak 键不进任何 env 文件）。连哪个环境由 Nacos 的地址（`GITHUB_NACOS_SERVER_ADDR`）、命名空间（`GITHUB_NACOS_NAMESPACE`）、分组（`GITHUB_NACOS_GROUP`）、账号与口令这五个变量决定：给了就以变量为准，没给的用服务仓库那份 `application-prod.yml` 里的缺省值（分组不给就是 `DEFAULT_GROUP`，见「三种启动入口用同一组变量名」）；本机托管入口另外核对 dev.env 里写明 `GITHUB_NACOS_NAMESPACE=github-dev`。要临时改连别处，改 dev.env 里的这几个键；服务仓库根目录被 Git 忽略的 `config/application-*.yml` 不再用，有就移走，Spring 仍会读它。

代码策略在 `scripts/service_runtime_environment.py`。名称区别于本机临时运维 helper，避免动态导入时与其它同名 `service_environment` 模块冲突。

## 每服务私有 JSON

在 Git 外创建独立文件，由当前启动用户持有，普通文件、0600、单硬链接、绝对路径，整条路径不得经过 symlink。大小不超过 64 KiB。只接受 UTF-8 JSON 对象；重复键、未知键、空对象、非字符串、控制字符、无效编码或并发漂移均拒绝，不执行 shell。

AI 文件示意（仅键与占位符；真实值不能粘进对话或 Git）：

```json
{
  "AI_STORAGE_KEK_B64": "<32-byte-random-master-key-in-base64>",
  "AI_STORAGE_KEK_ID": "v1",
  "AI_STORAGE_ALLOWED_ORIGINS": "<approved-storage-origin>",
  "AI_MODELCONTROLPLANE_APIBASEURL": "<catalog-api-base-url>",
  "AI_MODELCONTROLPLANE_APIKEY": "<catalog-read-key>",
  "AI_MODELCONTROLPLANE_CONSOLEBASEURL": "<native-console-base-url>",
  "AI_MODELCONTROLPLANE_VERIFICATIONFILE": "/secure/model-verification.json"
}
```

字段按实际部署需要提供；空 DB/缺 KEK 的 AI 行为仍由服务的 typed unconfigured 合同决定。不要把样例占位符当成有效配置。

ai-agent 写在这里生效的可选键是三个模型 key：`GITHUB_GOOGLE_API_KEY`、`GITHUB_DEEPSEEK_API_KEY`、`GITHUB_QWEN_API_KEY`；rag 是 `GITHUB_RAG_QWEN_API_KEY`。三个模型名 `GITHUB_GOOGLE_CHAT_MODEL`、`GITHUB_DEEPSEEK_MODEL`、`GITHUB_QWEN_CHAT_MODEL`，以及各 `*_BASE_URL` 与 `GITHUB_RAG_ENGINE_URL` 仍被接受（旧文件不用改），但写在这里不生效：它们在发布时就从环境的私有输入渲染成具体值（模型名在 `ai-agent-spring.yaml`，私有输入没给就用模板缺省；地址自 utils 2.6.0 起在共享地址表），服务从 Nacos 拿到的不再是占位符。要换模型或地址，改私有输入文件再重新发布（引擎的共享密钥 `GITHUB_RAG_ENGINE_API_KEY` 第5阶段退役，rag 改用 Keycloak 客户端凭证）。其余六个服务除下面的服务身份键外没有额外 OS 键，不接受 AI 的文件。

服务身份（2026-12-02 第一期，utils 2.1.3 起；2026-12-03 第二期起网关也要）：9 个服务（8 个 Dubbo 服务与 gateway）的私有 JSON 都收下面三个键，经 Spring 宽松绑定落到 `fleet.security.identity.*`。gateway 不走 Dubbo，第二期起它的出站 mTLS 与管理端口 HTTPS 也用本机身份（`com:fleet-identity`）。入口给了哪项核哪项的格式，不对或留空串按 `SERVICE_ENV_VALUES_INVALID` 拒；不核有没有写全。

- 信任根，9 份都要写：`FLEET_SECURITY_IDENTITY_DIRECTORY`（私有目录，绝对路径，落到 `fleet.security.identity.directory`）与 `FLEET_SECURITY_IDENTITY_BUNDLE_SHA256`（信任包根证书 DER 的 SHA-256，64 位小写十六进制，落到 `fleet.security.identity.bundle.sha256`）。值不是秘密，但每台机器不同，只认进程环境，不放进 Nacos；缺了哪项，安全模式不是 `off` 的服务就启动失败，报错点名缺的配置键。
- OpenBao 地址，可选：自 utils 2.6.0 起开发机也用 Nacos 里的值，即共享地址表 `reuse-configuration.yaml` 的 `custom.openbao-uri`，由 `FLEET_SECURITY/fleet-security-policy.yaml` 引用成 `fleet.security.identity.openbao.uri`。私有 JSON 不写 `FLEET_SECURITY_IDENTITY_OPENBAO_URI`（必须 `https`）时，入口照常准备和启动，也不往进程环境里补这个变量；写了就原样传给进程并盖过 Nacos，只改地址表对这个服务不起作用。

换 OpenBao 地址时，先发布并读回地址表，再把 9 份私有 JSON 里还留着的这一项整个删掉（或改成新地址），然后重启服务：续期证书用的地址在启动时就定了，不会跟着 Nacos 变。入口不清理父环境里的同名变量，shell、IDE 或 `--runtime-env` 指向的私有文件里设过的也要去掉。

文件同时用于 CLI 与原生 IDE，值须能被 JetBrains 原生 parser 无损表示：拒绝开头空白、美元符号、双引号和控制字符，不裁剪或改写秘密。支持的 `#`、单引号、反斜线和 Unicode 以受管双引号格式写入 `.env`；不使用 `shlex.quote`，不执行变量展开。若实际凭据超出该格式，停止并调整受支持的输入方案，不能静默转义成另一个值。

## 持久绑定与 CLI

既有 launch.json 的 runtime_env/dev_env/state_dir 三键继续有效；新可选 service_envs 只保存每服务文件路径，不保存值：

```bash
python3 scripts/prepare-observed.py configure \
  --runtime-env /secure/observability.env --dev-env /secure/github-dev.env \
  --service-env ai=/secure/ai.environment.private.json \
  --service-env ai-agent=/secure/agent.environment.private.json \
  --service-env rag=/secure/rag.environment.private.json
```

显式提供的 service map 是完整替换；普通三键 configure 刷新保留已有 map。`--clear-service-envs` 仅在 configure 中显式清除。未配置额外环境的旧三键绑定不需要升级。

`run-observed.py ai` 和原生 IDE 运行前任务每次通过绑定重新读取、校验输入。Jar 不指定 runtime/dev 时也读取绑定；显式提供目标服务器 runtime/dev 时，应同时显式提供其私有文件，避免隐式复制本机绑定：

```bash
python3 scripts/run-observed-jar.py ai /deploy/ai.jar \
  --runtime-env /secure/observability.env --dev-env /secure/github-dev.env \
  --state-dir /secure/observability-runtime \
  --service-env-file /secure/ai.environment.private.json --dry-run
```

实际执行前再去掉 dry-run。部署脚本须同时带上 `observability_runtime.py`、`service_runtime_environment.py` 与 Jar 入口。dry-run 不写产物、不启动 JVM；回执只含路径、键名和摘要。真正 exec 前按预检 SHA 再读该 JSON，变化即拒绝。父环境中的旧受控键被移除，只有已校验的本服务键加入目标 OS 环境；同名受信 OS 模型 key 会从 application.properties 剔除，不让旧 shared raw key 仍作为低优先级属性留在该 JVM。

兼容 bootRun 的入口使用 `--no-daemon`。Gradle 的父 OS 环境没有这些 key；只有目标 JavaExec 在 doFirst 根据预检摘要读取本服务文件并设置目标 OS 环境，不传给编译、测试或其它服务任务。与 Python/IDE 等启动器一样，该 Gradle 启动进程会短暂在自身内存处理目标值，不能宣称只有服务进程接触过值；不会把它们写成 `-D` 或打印。

## 原生 IDEA 的 plan/CAS

IntelliJ IDEA 官方支持 Application/Spring Boot 的原生 env 文件，无需安装 EnvFile 插件。候选只为九个已核个人仓库的现有原生配置添加路径：

```xml
<option name="envFilePaths">
  <option value="/secure/observability-runtime/prepared/ai/service.env" />
</option>
```

这是 XCollection v1 形状，不是 list wrapper。每服务生成独立 0600 `.env`：本服务私有 JSON 的键，加上 dev.env 中本服务的运行时环境键（见上）；网关的那份另有三项本机差别：只听 `127.0.0.1`、不登记到 Nacos、开放接口文档。XML 中不出现环境值；不会写入 `.sh`/`.bat` 等可执行 env 脚本。

沿用 `configure-idea-observed.py --dry-run` 生成完整候选，再用当前 workspace/tools SHA 做 CAS。可通过重复 `--service-env service=/absolute/file.json` 提供本次 map；实际路径、IDE XML 和绑定不在本次源码任务中应用。既有 envFilePaths 若指向未知用户文件、脚本或多文件组合，会保留原文件并拒绝迁移，不读取或接管这些文件。等价受管路径的 IDEA 宏形式保留。

原有 PASS_PARENT_ENVS 设置保持，不静默改变用户其它继承变量。运行前任务发现父环境或显式 env 中有受控配置/密钥，会失败关闭；清除遗留全局变量后再规划，不能靠把空值或同值写进 XML 绕过。此方案不扫描任意命名的秘密，约束范围为已声明的业务和观测命名空间。

内置 Before launch External Tool 使用独立命令行并继承 IDE 父环境，不自动读取目标 Run Configuration 的 envFilePaths；已从本机公开安装包核对这一调用链。第三方 ToolsCustomizer 可能更改命令行环境，本轮未读取实际扩展状态，不把此结论扩大到所有插件。

每次 Before launch 准备后校验 envFilePaths、受管内容摘要、owner/mode/link 身份，拒绝显式 env/VM/业务参数覆盖。脚本成功写入不代表 IDE 已重载，更不代表真实 Run/Debug 已验证。IDE 打开时应保存/关闭工作区，再按最新 SHA 规划与应用，重开后独立核对。

## 三种启动入口用同一组变量名

| 入口 | 运行时环境键从哪里来 |
|---|---|
| IDEA 原生 Run/Debug | 每服务原生 env 文件，Before launch 每次从 dev.env 重新生成；私有 JSON 的键与网关的三项本机差别也写在这份文件里 |
| `run-observed.py` / `run-observed-jar.py` | 受管 application.properties（`-Dspring.config.additional-location`），网关的三项本机差别也写在里面；私有 JSON 的键进目标 OS 环境 |
| 容器镜像（服务器上的 Compose、Kubernetes） | 同名 OS 环境变量（compose `env_file` / `secrets`、Kubernetes Secret），不新增镜像专用的配置名 |

Nacos 里的 `${GITHUB_KEYCLOAK_*_CLIENT_SECRET}`、模型 key 与应用 yml 里的 `${GITHUB_NACOS_SERVER_ADDR}`、`${GITHUB_NACOS_NAMESPACE}`、`${GITHUB_NACOS_USERNAME}` 等占位符在三种入口里按同一个名字解析，本机文件只是给这些名字赋值，不引入只有本机才认的配置键。

2026-12-27 起每个服务只有一份引导配置 `application-prod.yml`（`APP_ENV` 缺省 `prod`；灰度实例用 `prod,canary`，在同一份文件里），地址、命名空间、账号、口令都带缺省值，拉下代码就能启动；服务器上由部署清单给同名变量改连自己的环境。本机入口给的同名变量优先于缺省值，所以只改 yml 里的缺省值时要同时改掉私有的那一份。没有缺省值的变量缺了时不一定有点名变量的报错：Spring 在加载配置、绑定属性时遇到解析不了的占位符会原样留着，Nacos 客户端拿到的是 `${…}` 这段字面量。地址、命名空间、账号或口令缺了，服务连不上 Nacos 或取配置被拒，启动失败；看到这类间接的报错，先核对这几个变量给没给。分组不给就是 `DEFAULT_GROUP`。变量设成空串不算没给：不报错，Nacos 客户端把空地址回落到本机的 8848 端口、把空命名空间当成 public，所以私有文件与环境里不要留空的键。`application-*.yml` 里 `${GITHUB_NACOS_USERNAME:nacos}` 这类默认值已在第5阶段任务 23 删除；现在的缺省账号是各环境的应用账号 `<环境名>-app`，不是管理员。

Keycloak 的 HTTPS 证书由 mkcert 本地 CA 签发：网关第一次登录或校验令牌时取发现文档，资源服务器首个请求取公钥，运行服务的 JDK 必须信任这个根证书。本机 Zulu 21 已由 `mkcert -install` 写入；Jar 换到别的机器时，要把同一个根证书导入那里的 JDK 信任库，或改用正式 CA 证书。容器里不做进镜像：把根证书挂到 `/certificates` 下（文件名以 `crt` 结尾）、设 `USE_SYSTEM_CA_CERTS=1`，基础镜像的入口脚本启动时把它并入信任库；utils 的 `ops/compose/services` 与 `ops/k8s/fleet` 已经这样做。根证书不是配置键，同样跟着部署环境走。

## 公开依据与验证边界

- [The Twelve-Factor App：配置](https://12factor.net/config)、[OWASP Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)：密钥与随部署变化的地址由环境注入，单一私有来源，不进配置中心明文与 Git。
- [Spring Boot 外部化配置](https://docs.spring.io/spring-boot/reference/features/external-config.html)：OS 环境变量优先于 jar 内外的 application 配置文件，占位符从全部属性源解析；[Docker Compose 环境变量](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/)：容器入口的同名注入方式。

- [JetBrains 官方环境变量说明](https://www.jetbrains.com/help/idea/program-arguments-and-environment-variables.html)：原生 env 文件入口。
- [固定公开源码的 JVM options](https://github.com/JetBrains/intellij-community/blob/668585bc697eb098ac6472f436d924665dabe206/java/execution/impl/src/com/intellij/execution/application/JvmMainMethodRunConfigurationOptions.kt)、[XCollection 序列化](https://github.com/JetBrains/intellij-community/blob/668585bc697eb098ac6472f436d924665dabe206/platform/util/src/com/intellij/util/xmlb/annotations/XCollection.java)：精确 XML 形状。
- [EnvFileParser](https://github.com/JetBrains/intellij-community/blob/668585bc697eb098ac6472f436d924665dabe206/platform/execution-impl/src/com/intellij/execution/envFile/EnvFileParser.kt)、[合并顺序](https://github.com/JetBrains/intellij-community/blob/668585bc697eb098ac6472f436d924665dabe206/platform/execution-impl/src/com/intellij/execution/util/ProgramParametersConfigurator.java)：文件后被显式 env 覆盖，之后仍有美元及 IDE 宏展开，不能当成 shell dotenv。

公开源码 ref 不是本机 build 的对应 tag；已另只读核对本机公开安装包 IU 2026.3/build 263.7307.200 的同一关键 API/bytecode。没有读取实际 IDE 私有状态或应用配置。离线 Python/Java/Gradle 子进程与 XML 夹具不替代真实 IDE、服务重启和密钥边界验收；已运行的旧 JVM、旧生成文件和远端 Nacos 不会因为源码已更新就自动清除。
