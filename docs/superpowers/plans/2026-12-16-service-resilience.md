# 服务间熔断、并发上限与超时 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 一个依赖卡住或不可用时，只影响用到它的功能：失败来得快、说得清，对方恢复后自动好。

**Architecture:**
- 新子项目 `utils/fleet-resilience` 是唯一的核心，管配置、三档开关、熔断、并发计数和指标。utils 和网关都引它，网关仍不依赖 utils。
- 接在四处：Dubbo 过滤器（调用方两个、提供方一个）、utils 的内部 HTTP 客户端、rag 的引擎和 Qdrant 客户端、网关的全局过滤器。
- 缺的超时逐处补上。流式对话靠心跳判断对方是否还活着。
- 顺序：utils 做完并发布 → kellen-workspace 接上新子项目 → 8 个服务 → 网关 → 上线。上线先用 `observe`，当天切 `enforce` 并演练。

**Tech Stack:** Java 21、Gradle 9.9.1、Spring Boot 4.1.3、Spring Cloud 2025.1.5（网关 5.0.5、Resilience4j 2.3.0）、Spring Security 7.1.3、Dubbo 3.3.7、Redisson 4.8.0、Reactor、Micrometer、Testcontainers 2.0.5（含 `testcontainers-toxiproxy`）、MockWebServer、promtool 3.16.0。

**Spec:** `docs/superpowers/specs/2026-12-15-service-resilience-design.md`，维护者 2026-12-16 10:45 批准。数值以设计稿为准；本计划补充的见下一节。设计补充 `docs/superpowers/specs/2026-12-16-provider-exception-transport-design.md`（提供方异常的出口整形），维护者 2026-12-17 00:59 批准，对应 Task 11a。

**完成：** 2026-12-23（新加坡时间）。Task 1–21 在 12-22 合入各仓库主干并发布 utils 2.5.1；Task 22–24 在 12-23 做完：02:16 起上线（先 `observe`），02:50 切到 `enforce`，03:05 前做完故障演练，03:31 逐条验收。逐条结果与没有实机结果的几项记在 LLM-Wiki 的上线证据页；下面各步的勾选框没有回填，进度以该页为准。

**批准：** 维护者 2026-12-16 13:52 批准。执行方式：每个仓库一个线程，用 superpowers:executing-plans 从头做到尾；合入前派一个没参与过的审稿者看整个分支。

## 计划层面的补充（相对设计稿，请维护者审）

**设计稿漏掉的**

1. **告警规则和看板要部署到 NAS 的监控上。** 设计稿的“上线”没写这一步，放进 Task 22。
2. **关掉“慢调用”判定。** Resilience4j 默认把超过 60 秒的成功调用算作慢调用，5 个就打开熔断。rag 解析和 Qdrant 上传本来就可能这么久。
3. **rag 调 Qdrant 的超时要管到正文。** JDK 自带的 HTTP 客户端只限到响应头：实测设 1 秒超时，对方发完头就停住，等了 6 秒，直到对方断开才返回。
4. **网关校验令牌再包一层 5 秒总限。** 首次校验要先取元数据再取公钥，每次各 5 秒，加起来会超过设计稿说的“整体 5 秒”。
5. **OpenBao 的 1 秒、2 秒对整个签名会话生效。** 签名前可能要先登录，两步用同一个会话。只限签名那一步的话，登录仍会等 10 秒。领证书不变。
6. **“本地拒绝”不止一处。** 除了接口不在策略表里，还有取不到事务令牌、对方身份没核对上。三处都没有发出请求，都不计入熔断。
7. **utils 的测试夹具也有一份连接池设置**（`ServiceDataSourceBlock`，与各服务相同），`max-wait` 一起改。

**设计稿没说死，我定的**

8. 打开满 10 秒自动转成试探，所有目标都这样，不只网关。否则没有流量时，指标会一直显示“打开”。
9. 试探状态最长 150 秒，到点回到“打开”重来。正常情况下名额都会归还；这是防止名额意外丢失、熔断从此一直拒绝。
10. `observe` 档里，每个目标达到阈值只报一次，改了配置再重新计。它不统计“本来会拒绝多少次”。
11. 配置里写错的键名：忽略，记 WARN 并点名。值不合法：沿用旧值；启动时就不合法，按 `off` 启动并记 ERROR。
12. 上游证书不对时，网关回 502，不计入熔断。设计稿的出错表里没有这一种。
13. Redisson 的重发设置同时管单机、哨兵和集群三种部署方式，本地化部署可能用到后两种。
14. ai 的 `ai.agent-client.timeout` 删掉：改完没有地方用它，Nacos 里也没有这个键。
15. 演练多一步：冻结 ai-agent 约 50 秒，核对验收第 9 条。设计稿的演练只写了 ai-memory 和 rag。

**执行上的**

16. 开发用外盘上的独立工作树。IDEA 直接运行主检出的源码，在主检出里改会影响正在跑的服务。
17. kellen-workspace 的组合构建加 `com:fleet-resilience` 的替换。要等 utils 主干有了这个子项目再推。
18. 网关第一次有容器测试，所以一并带上检查脚本副本、CI 步骤和测试规范里的一节。
19. rag 引擎图谱的超时在 Nacos 里已有旧值 10000，平常的渲染会保留远端旧值。发布时先在远端副本里改成 7000 再渲染。

## Global Constraints

- **数值**（设计稿原值）：
  - 熔断：窗口最近 10 次、最少 5 次、失败率 50%、打开 10 秒、试探 1 个。
  - 并发：调用方每个目标 50，提供方每个进程 32，都不排队。
  - 内部 HTTP：连接 2 秒；`RestClient` 读 5 秒；`WebClient` 等响应头 8 秒、两次数据间隔 45 秒、50 条连接、排队 1 秒。
  - 对话：心跳 15 秒；模型无返回 180 秒；ai 校验附件合计 45 秒；ai-agent 取附件连接 5 秒、读 15 秒。
  - rag：引擎图谱 7 秒；Qdrant 连接 2 秒，列表、切片、删除、图谱每次 7 秒，上传和校验不变。
  - 网关：缺省 9 秒；对话 60 秒、上传 590 秒、校验 110 秒、图谱同步 290 秒；连接 2 秒；Keycloak 元数据和公钥整体 5 秒。
  - Redis 命令 1 秒、连接 2 秒；Redisson 重发 1 次、间隔 100–200 毫秒；`max-wait` 1000 毫秒。
  - Keycloak 公钥和管理接口：连接 2 秒、读 5 秒。OpenBao 签名会话：连接 1 秒、读 2 秒。
- **反目标**（设计稿原文，出现任一条，测试全过也算失败）：
  - 熔断把小故障放大：因为业务报错，或者一个接口出错，就把整个服务断开。
  - 熔断打开后悄悄给出错误或过期的数据。已有的降级照旧，不新增。
  - 身份校验因为熔断或 Redis 故障而放行。
  - 重试和熔断叠在一起，反而打得更多。
  - 灰度请求因为熔断落回稳定实例。
  - 提供方重启几秒，就把原本能等到的调用判成失败。
  - 出了问题，说不清当前生效的是哪一组阈值。
- **版本**（推送前按远端顺延，到 9 进位，每个仓库本批只升一次）：
  - utils `2.4.0 → 2.5.0`，fleet-resilience `1.0.0`（新），fleet-identity `1.1.1 → 1.2.0`，fleet-test-support `1.0.2 → 1.1.0`。fleet-observability `0.1.5`、traffic-canary `0.1.1` 不发版。
  - gateway `1.4.2 → 1.5.0`，user `1.7.1 → 1.7.2`，message `1.6.0 → 1.6.1`，report `1.4.8 → 1.4.9`，mcp `1.5.8 → 1.5.9`，ai `2.1.5 → 2.1.6`，ai-agent `0.6.4 → 0.6.5`，ai-memory `1.4.8 → 1.4.9`，rag `1.6.4 → 1.6.5`。
  - 每个仓库的 README 加一段版本说明：改了什么、对使用方的影响、怎么回滚。
- **范围**：
  - 改 utils、gateway、8 个业务服务、kellen-workspace，以及 NAS 监控里的告警规则和看板。不改 rpc-api、admin-web。
  - NAS 不新增容器。共用的 Redis 不停，Redis 故障只在容器测试里验。
  - 美联 kellen 只读参考，不向它的服务发请求。
  - 不管 LiteLLM、Keycloak、OpenBao、对象存储的熔断，不新增降级逻辑。
- **先后与并行**（一个仓库同一时间只由一个人改）：
  - utils 是一条线，Task 2 到 12 依次做。
  - Task 12 合入后先做 Task 13。Task 14–18 和网关的 19 → 20 → 21 各改各的仓库，可以并行。
  - Task 22 等全部合入后再做，然后 23、24。
- **在哪里做**（后续开发可能转到云端项目）：
  - 只能在维护者的 Mac 上做：Task 1 的 Step 3、4，Task 12 的 Step 5（发布），Task 13 的 IDEA 核对，Task 22–24，以及合入主干。它们要用私有工具、私服凭据、Nacos、NAS、IDEA 和本机的 Wiki。
  - 其余是写代码和看 CI，云端也能做。云端没有私服凭据，编译照各仓库的 `ci.yml`：检出 utils 的固定提交，再 `publishToMavenLocal`。
  - 云端会话只推 `codex/service-resilience`，由本机会话合入（各仓库 `AGENTS.md` 的规定）。台账在被忽略的目录里，云端看不到：云端把提交号、CI 结论和 `Ruling:` 行写进交付说明，本机会话补进台账。
- **新增或改过的超时都要能在 Nacos 里改**，改后重启对应服务生效。
- **日志与指标**：标签只有目标、泳道、原因、档位和状态。不带用户、地址或请求内容。配置不合法时只写键名，不写取值。
- **凭据与输出**：
  - 不打印凭据、私有配置值和 IPv4 地址（回环地址除外），9 位以上的数字串遮掉，仓库属主名遮掉。命令输出一律过 `M`：

    ```bash
    M(){ sed -E 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/<IP>/g; s/[0-9]{9,}/<NUM>/g; s#(repository: )[^/ ]+/#\1<OWNER>/#g; s#(github\.com[:/]|ghcr\.io/)[^/ ]+/#\1<OWNER>/#g'; }
    ```
  - 看提交用 `git log/show --format=…`，不用不带格式的 `git show`。
  - 服务日志只看计数，或用 `idea_log_tally.py` 按日志器分类统计。私有工具和测试日志只放行状态行，不整段打印。
  - NAS 只经 `ssh -o BatchMode=yes qw-nas` 和 `sudo -n docker`，列容器时只取 `^orb` 开头的。编排文件用解析器读，只输出结构与键名，`command` 只给长度。
  - 代理、VPN、组网相关的配置、端口、网段和日志一律不碰。
- **路径变量**（本机实际值只记在台账，个人绝对路径不进 Git）：

  ```bash
  G=<12 个仓库的父目录>
  TW=<外盘任务临时工作区>/service-resilience      # 日志、工作树、临时文件
  WT=$TW/wt                                        # 每个仓库一个工作树：$WT/utils、$WT/gateway……
  KT=~/.config/kellen-github/tools                 # 私有工具
  BR=codex/service-resilience
  OWNER=$(git -C $G/utils remote get-url origin | sed -E 's#.*github.com[:/]([^/]+)/.*#\1#')   # 只在命令里用，不打印
  ```
- **Git**：
  - 开工、提交前、推送前都 `git fetch`。远端前进就 rebase，并重跑本任务的验证。不强推，不用 `stash` 和 `reset`。
  - 合入：在工作树里 `git rebase origin/main && git push origin "$BR":main`，再 `git -C $G/<仓库> pull --ff-only`。全部做完后删工作树和短分支。
  - `git add` 只加本任务的文件。提交前在 `$G` 下跑密钥扫描，再跑 `git diff --cached --check`。
  - 提交信息用简体中文，结尾一行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- **触发 CI 与读回**（`R` 仓库，`REF` 分支或 `main`，`SHA` 那个提交）：

  ```bash
  gh workflow run CI --ref "$REF" --repo "$OWNER/$R"          # 推 main 后先查有没有自动触发的运行，没有才手动触发
  RUN=$(gh run list --repo "$OWNER/$R" --workflow CI --branch "$REF" --json databaseId,headSha --jq ".[] | select(.headSha==\"$SHA\") | .databaseId" | head -1)
  gh run watch "$RUN" --repo "$OWNER/$R" --exit-status > /dev/null; echo rc=$?     # 放后台跑
  gh run view "$RUN" --repo "$OWNER/$R" --log | grep -oE '[A-Za-z0-9]+IT: tests=[0-9]+ skipped=[0-9]+ failures=[0-9]+ errors=[0-9]+'
  ```
  遇到 Maven Central 429：等整个运行结束，再 `gh run rerun "$RUN" --failed --repo "$OWNER/$R"`。
- **测试**：
  - 先写失败的测试，看着它失败，再实现。测试结果只由输入决定：超时类用例用可调的短时限或虚拟时间，等状态用“条件成立为止”加上限，不用固定 `sleep`。
  - 偶发失败按缺陷查原因，不加重试、不跳过。新增的并发、网络、超时类单元测试，本机先连跑三轮：`./gradlew test --rerun --tests '<类名>'`。
  - 容器测试放 `src/integrationTest`，类名以 `IT` 结尾，标 `@Testcontainers(disabledWithoutDocker = true)`，只在 CI 实际跑。本机不装 Docker，也不装中间件。
  - 碰到容器、网络、并发或超时的改动，合入前在分支上连跑三次 CI，全绿才合。
- **服务收尾**（Task 14–18 的每个仓库都做，网关见 Task 21）：
  1. `build.gradle`：`com:utils` 改 `2.5.0`，`com:fleet-test-support` 改 `1.1.0`；user、rag 的 `fleetIdentityVersion` 改 `1.2.0`；本仓库版本照上面的表。
  2. `src/main/resources/application.yml:39` 的 `max-wait` 从 3000 改 1000，旁边的注释跟着改。
  3. `.github/workflows/ci.yml` 检出 utils 的 `ref` 换成 Task 12 的 `U_SHA`，两处写着版本号的注释改成 `2.5.0`。
  4. README 加版本说明；新增的键写进本仓库的 `docs/ai-coding/ENVIRONMENT_CONFIG_SPEC.md`。
  5. `./gradlew clean build > $TW/logs/<仓库>.log 2>&1; echo rc=$?`，Expected `rc=0`。
  6. 提交，推分支，三连绿，合入，读回主干 CI。
- **IDEA**（工程 `kellen-workspace`）：
  - 运行配置：`UserApplication`、`AiMemoryApplication`、`RagApplication`、`MessageApplication`、`ReportApplication`、`McpApplication`、`AiAgentApplication`、`AiApplication`、`GatewayApplication`。
  - 重启由代理自己做：IDEA MCP 的 `xdebug_control_session` STOP，再 `xdebug_start_debugger_session` 按名启动，不传覆盖参数，不用 `execute_run_configuration`。编译后第一个启动的要等 2–6 分钟，看会话状态，不重复启动。
  - 加了子项目或改了依赖，先用 `get_project_modules` 看 IDEA 有没有自动同步；没有就请维护者重新加载 Gradle。
- **询问**：计划内的步骤（推送、发布、Nacos、重启、NAS 监控、演练）照做，不逐步问。计划外或破坏性的动作先用选择对话框问。
- **台账**：`kellen-workspace/.superpowers/sdd/2026-12-16-service-resilience/progress.md`，记提交号、CI 结论、耗时和 `Ruling:` 行。
- **时间**：一律写新加坡时间。CI、Prometheus 和容器日志是 UTC，要换算。

## Review Focus

1. **Nacos 推了一份写错的配置**：键名拼错、数值超范围、`off` 没加引号、`targets: {}`。期望：拼错的点名，不合法的整组不换，没加引号的 `off` 就是关。Task 2 的 `unquotedYamlOffIsOff`、`misspelledKeysAreNamed`，Task 3 的 `aBadPushKeepsTheOldSettings`，Task 11 的 `deployedTemplateReadsAsTheDesignSays`。
2. **试探请求被取消**：用户关掉页面，恰好是那一个试探。期望：名额归还，下一个请求接着试探，熔断不会卡住。Task 3 的 `cancelledProbeGivesItsPermitBack`，Task 6 和 Task 19 各一例。
3. **浏览器收得慢**：对话流的心跳不能在内存里越积越多，文字不能丢、不能乱序。Task 7 的 `aSlowReaderLosesBeatsButNoText`。
4. **同一路径、不同方法**：`GET /api/rag/documents` 是文档列表，不能跟着 `POST` 上传用 590 秒。Task 19 的 `getOnAnUploadPathUsesTheDefaultTimeout`。
5. **统一出错处理改掉了不该改的响应**：灰度没有实例的 503、身份不符的 502、上游自己回的 5xx。期望：原样不变。Task 19 的 `upstreamErrorsPassThroughAndNeverOpen`，加上两个现有用例保持不改。
6. **提供方的异常传给调用方**：业务异常的原消息、原类名和栈不应出现在调用方收到的异常里；`RESOURCE_EXHAUSTED` 穿过一跳后调用方仍判为“过载”、不重试；一个调用出错不连累同一连接上的其他调用。Task 11a 的 `businessExceptionsBecomeOneFixedSentence`、`aFailingCallLeavesTheOthersOnTheConnectionAlone`。

---

### Task 1: 准备：台账、工作树、基线

**Files:**
- Create（不进 Git）：`kellen-workspace/.superpowers/sdd/2026-12-16-service-resilience/progress.md`

**Interfaces:**
- Produces：每个仓库一个工作树 `$WT/<仓库>`，分支都叫 `codex/service-resilience`；台账里有各仓库的起点提交（BASE）。

- [ ] **Step 1: 核对起点**

```bash
for R in utils gateway user message report mcp ai ai-agent ai-memory rag rpc-api admin-web kellen-workspace; do
  git -C $G/$R fetch -q origin
  echo "$R $(git -C $G/$R rev-parse --short HEAD) $(git -C $G/$R rev-list --left-right --count HEAD...origin/main) 改动=$(git -C $G/$R status --porcelain -uno | wc -l | tr -d ' ')"
done
```
Expected：每行都是 `0	0 改动=0`。写计划时的起点：utils `1a72eaf`、gateway `254e129`、user `826f0c3`、message `aef666c`、report `d17af22`、mcp `70b3e03`、ai `fba93a3`、ai-agent `ae93992`、ai-memory `38107f2`、rag `9a6915c`。有仓库前进了，先看多了什么，影响到本计划的写进台账。

- [ ] **Step 2: 建工作树**

```bash
mkdir -p "$WT" "$TW/logs"
for R in utils gateway user message report mcp ai ai-agent ai-memory rag kellen-workspace; do git -C $G/$R worktree add -b "$BR" "$WT/$R" origin/main; done
git -C $G/utils worktree list | wc -l
```
Expected：11 个工作树都建好。之后所有改动都在 `$WT` 下做，主检出只在合入后 `pull --ff-only`。

- [ ] **Step 3: 复查两个测试镜像的摘要**

```bash
crane digest redis:7.4.7; crane digest ghcr.io/shopify/toxiproxy:2.13.0
```
Expected：`sha256:976ab0f0939b78c06d802bcd3bea44c5142ea9a756a57b861e08819817f768c8`、`sha256:5d3dae09bc185dcc5ff6cf43abf6062a4a720aff0c4306a471e773acdcd107aa`。连不上镜像仓库就跳过：CI 拉取时会按摘要核对。

- [ ] **Step 4: 记基线**

Run：`python3 -I $KT/run_chain_verify.py | M`
Expected：39 行全部通过。把通过行数和耗时写进台账，上线后拿它对照。

### Task 2: fleet-resilience：子项目骨架和配置读取

**Files:**
- Create: `utils/fleet-resilience/build.gradle`（照 `utils/fleet-identity/build.gradle` 写）
- Create: `utils/fleet-resilience/src/main/java/com/kellen/resilience/{ResilienceMode,ResilienceSettings,InvalidResilienceSettingsException}.java`
- Modify: `utils/settings.gradle:18-23`、`utils/build.gradle:182-186`（`api project(':fleet-resilience')`）、`utils/build.gradle:303-304,378-387`（`test`、`check`、`publishToMavenLocal` 三处依赖清单）
- Modify: `utils/.github/workflows/ci.yml:63-73`（上传路径加 `fleet-resilience/build/test-results/`、`fleet-resilience/build/reports/tests/`）
- Test: `utils/fleet-resilience/src/test/java/com/kellen/resilience/{ResilienceSettingsTest,FleetResilienceClasspathTest}.java`

**Interfaces:**
- Produces：

```java
package com.kellen.resilience;

public enum ResilienceMode { OFF, OBSERVE, ENFORCE }

public record ResilienceSettings(ResilienceMode mode, Limits defaults, int maxConcurrentRequests, Map<String, Limits> targets) {
    public enum WindowType { COUNT, TIME }
    public record Limits(WindowType windowType, int windowSize, int minimumCalls, float failureRate,
                         Duration openDuration, int maxConcurrentCalls) {}
    public static final ResilienceSettings DISABLED;                 // OFF，其余是设计稿的缺省值
    public static ResilienceSettings read(Environment environment);  // 不合法抛 InvalidResilienceSettingsException
    public static List<String> unknownKeys(Environment environment); // fleet.resilience 下认不得的键名，排好序
    public Limits limitsFor(String target);                          // 没有单独设置的目标返回 defaults
}
```

- 单独设置目标时，写法与全局相同：`targets."[目标名]".breaker.*` 和 `targets."[目标名]".max-concurrent-calls`，没写的项继承全局。
- 取值范围：`window-size` 1–1000；`minimum-calls` 1–1000，按次数统计时不超过 `window-size`；`failure-rate` 大于 0、不超过 100；`open-duration` 100 毫秒–10 分钟；两个并发上限 1–10000。异常消息只写键名，不写收到的值。

- [ ] **Step 1: 建骨架**

- 依赖：`api` 用 `io.github.resilience4j:resilience4j-circuitbreaker`、`resilience4j-micrometer`（版本由 Spring Cloud 清单管）、`io.micrometer:micrometer-core`、`spring-boot-autoconfigure`；`implementation` 用 `slf4j-api`；`compileOnly` 用 `spring-cloud-context`。测试另加 `spring-cloud-context`、`io.projectreactor.netty:reactor-netty-http`。
- 照 `utils/fleet-observability/build.gradle` 的 `verifyLightweightPublication` 加一个同名任务，挂到 `check`：运行时依赖里不能有名字含 `servlet`、`reactor`、`netty`、`dubbo`、`redis`、`jdbc` 的包。网关引它时不能因此多带东西。

Run：`cd $WT/utils && ./gradlew -q :fleet-resilience:dependencies --configuration runtimeClasspath | grep -oE 'resilience4j-[a-z]+(:[0-9.]+)?( -> [0-9.]+)?' | sort -u`
Expected：全部解析到 `2.3.0`。

- [ ] **Step 2: 写失败的测试**

`environment(String yaml)` 用 `YamlPropertySourceLoader` 读进 `StandardEnvironment`，与 Nacos 推送走的是同一种解析。

```java
@Test void absentConfigurationMeansOff() {
    assertThat(read(environment("other: 1"))).isEqualTo(ResilienceSettings.DISABLED);
}
@Test void readsTheDesignedValues() {              // 输入是设计稿“开关与配置”里的整段 YAML
    ResilienceSettings settings = read(environment(DESIGN_YAML));
    assertThat(settings.mode()).isEqualTo(ResilienceMode.ENFORCE);
    assertThat(settings.defaults()).isEqualTo(new Limits(WindowType.COUNT, 10, 5, 50f, Duration.ofSeconds(10), 50));
    assertThat(settings.maxConcurrentRequests()).isEqualTo(32);
    assertThat(settings.targets()).isEmpty();      // targets: {} 也能读
}
@Test void unquotedYamlOffIsOff() {                // YAML 把没加引号的 off 读成布尔 false
    assertThat(read(environment("fleet.resilience.mode: off")).mode()).isEqualTo(ResilienceMode.OFF);
}
@Test void aTargetOverridesOnlyWhatItSets() {      // "[com.kellen.user.UserRpcService]".breaker.open-duration: 30s
    assertThat(settings.limitsFor("com.kellen.user.UserRpcService"))
            .isEqualTo(new Limits(WindowType.COUNT, 10, 5, 50f, Duration.ofSeconds(30), 50));
    assertThat(settings.limitsFor("other")).isEqualTo(settings.defaults());
}
@ParameterizedTest void badValuesAreRejectedByKeyNameOnly(String key, String value) {
    assertThatThrownBy(() -> read(environment(key + ": " + value)))
            .isInstanceOf(InvalidResilienceSettingsException.class).hasMessageContaining(key).hasMessageNotContaining(value);
}
@Test void misspelledKeysAreNamed() {
    assertThat(unknownKeys(environment("fleet.resilience.breaker.open-durration: 10s")))
            .containsExactly("fleet.resilience.breaker.open-durration");
}
```
`badValuesAreRejectedByKeyNameOnly` 的输入（键省去前缀）：`mode` 给 `on`、`fast`；`breaker.window-size` 给 `0`、`1001`；`breaker.minimum-calls` 给 `11`（窗口是 10）；`breaker.failure-rate` 给 `0`、`101`、`NaN`；`breaker.open-duration` 给 `99ms`、`11m`；`max-concurrent-calls` 给 `0`；`max-concurrent-requests` 给 `10001`。

`FleetResilienceClasspathTest` 照 `FleetIdentityClasspathTest` 写：类路径上没有 `org.apache.dubbo.rpc.model.FrameworkModel` 和 `jakarta.servlet.Filter`。

- [ ] **Step 3: 运行，确认失败**

Run：`./gradlew :fleet-resilience:test`
Expected：FAIL，编译报找不到 `ResilienceSettings`。

- [ ] **Step 4: 实现三个类**

用 Spring Boot 的 `Binder` 绑定前缀 `fleet.resilience`。`unknownKeys` 用 `NoUnboundElementsBindHandler` 找出没绑上的键名。写计划时用 Spring Boot 4.1.3 的包试过：拼错的键能点名，`targets: {}` 和带点的目标名不会误报，没加引号的 `off` 读成 `OFF`。

- [ ] **Step 5: 运行，确认通过**

Run：`./gradlew :fleet-resilience:check`
Expected：PASS。

- [ ] **Step 6: 提交**

`feat(resilience): 新建 fleet-resilience 子项目，读取三档开关和阈值`

### Task 3: fleet-resilience：熔断、并发计数、指标和热刷新

**Files:**
- Create: `utils/fleet-resilience/src/main/java/com/kellen/resilience/{FleetResilience,ConcurrencyPermit,AttemptPermit,CallRejectedException,HttpFailures,FleetResilienceAutoConfiguration}.java`
- Create: `utils/fleet-resilience/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports`
- Test: `utils/fleet-resilience/src/test/java/com/kellen/resilience/{FleetResilienceTest,HttpFailuresTest,FleetResilienceAutoConfigurationTest}.java`

**Interfaces:**
- Consumes：Task 2 的 `ResilienceSettings`、`ResilienceMode`。
- Produces（后面所有任务都用这一组）：

```java
public final class FleetResilience {                                    // Bean 名 fleetResilience
    public static FleetResilience disabled();                           // 永远放行，什么也不记
    public FleetResilience(ResilienceSettings settings, MeterRegistry meters);
    FleetResilience(ResilienceSettings settings, MeterRegistry meters, LongSupplier nanoTime, Duration halfOpenLimit); // 测试用
    public ResilienceSettings settings();
    public void apply(ResilienceSettings settings);
    public ConcurrencyPermit enterCall(String target, String lane);     // 调用方并发；满了抛 CALLER_LIMIT
    public AttemptPermit enterAttempt(String target, String lane);      // 熔断；打开时抛 BREAKER
    public ConcurrencyPermit enterRequest();                            // 提供方并发；满了抛 PROVIDER_LIMIT
    public void requireNotOpen(String target, String lane);             // 网关长接口：只在 OPEN 时抛 BREAKER，不占试探名额
    public void recordUnsentCall(String target, String lane);           // 整个调用等满了仍没发出去，记一次失败
}
public interface ConcurrencyPermit extends AutoCloseable { void close(); }    // 重复 close 只归还一次
public interface AttemptPermit { void succeeded(); void failed(String category); void ignored(); }   // 只认第一次
public final class CallRejectedException extends RuntimeException {     // 不带堆栈
    public enum Reason { BREAKER, CALLER_LIMIT, PROVIDER_LIMIT }
    public Reason reason(); public String target(); public String lane();
    public Duration retryAfter();                                       // BREAKER 是打开时长，其余是 ZERO
}
public final class HttpFailures {
    public static boolean countsAsFailure(int status);                  // 429、502、503、504
    public static Optional<String> category(Throwable failure);         // connect | timeout | disconnected；空表示不计
}
```

- 失败类别只用五个词：`timeout`、`disconnected`、`connect`、`overloaded`、`unsent`。
- 指标（Micrometer 名）：
  - `fleet.resilience.transitions{target,lane,mode,state}`，`state` 取 `open`、`half_open`、`closed`、`would_open`（`observe` 档达到阈值）；
  - `fleet.resilience.rejections{target,lane,mode,reason}`，`reason` 取 `breaker`、`caller_limit`、`provider_limit`；提供方那一条的 `target` 是 `provider`，`lane` 是 `all`；
  - `fleet.resilience.requests.active`：提供方正在处理的请求数；
  - Resilience4j 自带的一套，熔断名是 `<目标>@<泳道>`，另带 `target`、`lane` 标签。
- 计数器在目标第一次用到时、每次换配置后，都先以 0 登记。提供方那一条在创建和换配置时登记。

- [ ] **Step 1: 写失败的测试 `FleetResilienceTest`**

`enforce()` 是设计稿的配置，`openDuration` 改成 200 毫秒；`await` 是“条件成立为止，最多 5 秒”。

```java
@Test void fiveFailuresOpenAndTheSixthIsRejectedWithin50Millis() {
    for (int i = 0; i < 5; i++) resilience.enterAttempt("t", "stable").failed("timeout");
    long started = System.nanoTime();
    assertThatThrownBy(() -> resilience.enterAttempt("t", "stable"))
            .isInstanceOfSatisfying(CallRejectedException.class, rejected -> {
                assertThat(rejected.reason()).isEqualTo(Reason.BREAKER);
                assertThat(rejected.retryAfter()).isEqualTo(OPEN_DURATION);
            });
    assertThat(Duration.ofNanos(System.nanoTime() - started)).isLessThan(Duration.ofMillis(50));
    assertThat(transitions("t", "stable", "open")).isEqualTo(1);
    assertThat(rejections("t", "stable", "breaker")).isEqualTo(1);
    assertThatCode(() -> resilience.enterAttempt("t", "canary-a")).doesNotThrowAnyException();   // 泳道分开
}
@Test void itProbesOnceByItselfAndRecovers() {            // 打开后没有任何调用，也会自己转成试探
    open("t");
    await(() -> transitions("t", "stable", "half_open") == 1);
    AttemptPermit probe = resilience.enterAttempt("t", "stable");
    assertRejected(() -> resilience.enterAttempt("t", "stable"), Reason.BREAKER);                // 只放一个
    probe.succeeded();
    resilience.enterAttempt("t", "stable").succeeded();
    assertThat(transitions("t", "stable", "closed")).isEqualTo(1);
}
@Test void cancelledProbeGivesItsPermitBack() {           // Review Focus 2
    halfOpen("t"); resilience.enterAttempt("t", "stable").ignored();
    assertThatCode(() -> resilience.enterAttempt("t", "stable")).doesNotThrowAnyException();
}
@Test void theThirtyThirdRequestIsRejectedAndTheSlotComesBack() {
    List<ConcurrencyPermit> held = IntStream.range(0, 32).mapToObj(i -> resilience.enterRequest()).toList();
    assertRejected(resilience::enterRequest, Reason.PROVIDER_LIMIT);
    held.getFirst().close(); held.getFirst().close();     // 关两次只归还一个
    resilience.enterRequest(); assertRejected(resilience::enterRequest, Reason.PROVIDER_LIMIT);
}
@Test void observeCountsButNeverRejects() {
    for (int i = 0; i < 10; i++) observing.enterAttempt("t", "stable").failed("timeout");
    for (int i = 0; i < 51; i++) observing.enterCall("t", "stable");
    assertThat(transitions("t", "stable", "would_open")).isEqualTo(1);
    assertThat(rejections("t", "stable", "caller_limit")).isEqualTo(1);                           // 第 51 个只记不拒
}
```
其余用例：

| 名称 | 断言 |
|---|---|
| `twentyOrdinaryAnswersAndFourFailuresStayClosed` | 4 次失败不够 5 次；另一目标 20 次 `succeeded` 加 20 次 `ignored`，`open` 为 0 |
| `aLostProbeDoesNotBlockForEver` | `halfOpenLimit` 给 300 毫秒，拿了试探名额不归还，5 秒内又能拿到名额 |
| `theFiftyFirstCallIsRejectedAndTheSlotComesBack` | 同一目标 50 个 `enterCall` 后第 51 个抛 `CALLER_LIMIT`；关掉一个再试成功；别的目标不受影响 |
| `fiveSuccessesOfSeventySecondsStayClosed` | 用假时钟走 5 次 70 秒的成功调用，`open` 为 0（补充 2） |
| `requireNotOpenOnlyRejectsWhileOpen` | 打开时抛 `BREAKER`；试探状态下不抛，也不占那一个名额 |
| `fiveUnsentCallsOpen` | `recordUnsentCall` 5 次后打开 |
| `countersStartAtZero` | 目标第一次用到后，`transitions{state=open}` 和三种拒绝原因里的前两种都能查到，值是 0；`provider_limit` 创建时就有 |
| `offKeepsNothing` | `OFF` 档调用多少次都放行，没有带 `target` 标签的指标 |
| `equalSettingsChangeNothing`、`newSettingsStartFromClosed` | 相同配置再 `apply`，打开的仍打开；换了阈值，从关闭重新统计，已占的并发名额不清零；换下来的熔断器到点还会自己转状态，这时不计数、不写日志 |
| `switchingOffRemovesTheGauges` | `ENFORCE` 换 `OFF` 后，各目标的熔断状态指标消失 |
| `openingWarnsAndRecoveringInforms` | 打开一行 WARN，含目标、泳道、失败率和 `timeout`；恢复一行 INFO；`observe` 档达到阈值也记一行 WARN |

- [ ] **Step 2: 写失败的测试 `HttpFailuresTest` 和 `FleetResilienceAutoConfigurationTest`**

`HttpFailuresTest`，用真实的异常类，按下面的顺序判断（先命中先用）：

| 异常（自己或原因链上任何一层） | 归类 |
|---|---|
| `CallRejectedException`；连接池的 `PoolAcquireTimeoutException`、`PoolAcquirePendingLimitException` | 空 |
| `CertificateException`、`SSLPeerUnverifiedException` | 空 |
| `ConnectException`、`HttpConnectTimeoutException`、`UnknownHostException`、`NoRouteToHostException` | `connect` |
| `HttpTimeoutException`、`SocketTimeoutException`、`java.util.concurrent.TimeoutException`、Netty 的 `ReadTimeoutException` | `timeout` |
| `SSLException`，原因是 `EOFException`、`SocketException` 或 `ClosedChannelException`；Netty 的 `SslClosedEngineException`、`StacklessSSLHandshakeException`（握手途中断开） | `disconnected` |
| 其余 `SSLException`（收到对方的告警） | 空 |
| 其余 `IOException`；reactor-netty 的 `AbortedException` | `disconnected` |
| 其余 | 空 |

状态码：429、502、503、504 为真；200、302、400、401、403、404、409、500、501 为假。

`FleetResilienceAutoConfigurationTest`（`ApplicationContextRunner`）：

| 名称 | 断言 |
|---|---|
| `aPushTakesEffectWithoutRestart` | 改属性并发布 `EnvironmentChangeEvent`，`settings().mode()` 由 `OBSERVE` 变 `ENFORCE`，INFO 一行写明生效的数值 |
| `aBadPushKeepsTheOldSettings` | 推 `failure-rate: 500`：配置不变；ERROR 一行含键名，不含 `500` |
| `badSettingsAtStartupMeanOff` | 启动照常，档位是 `OFF`，ERROR 一行 |
| `misspelledKeysAreWarnedAbout` | WARN 一行含拼错的键名，其余配置照常生效 |
| `unrelatedPushesAreIgnored` | 变化的键不以 `fleet.resilience.` 开头时，不重新读 |
| `worksWithoutARegistryOrSpringCloud` | 没有 `MeterRegistry` Bean 时用全局注册表；用 `FilteredClassLoader` 去掉 `spring-cloud-context` 也能启动 |

- [ ] **Step 3: 运行，确认失败**

Run：`./gradlew :fleet-resilience:test`
Expected：FAIL，编译报找不到 `FleetResilience`。

- [ ] **Step 4: 实现**

- 熔断器按 `CircuitBreakerConfig` 建：`slidingWindowType/Size`、`minimumNumberOfCalls`、`failureRateThreshold`、`waitDurationInOpenState`、`permittedNumberOfCallsInHalfOpenState(1)`、`automaticTransitionFromOpenToHalfOpenEnabled(true)`、`maxWaitDurationInHalfOpenState`（缺省 150 秒，比最长的计数调用 120 秒长）、`slowCallDurationThreshold(1 天)`。
- `observe` 档用 `transitionToMetricsOnlyState()`。
- 指标用 `TaggedCircuitBreakerMetrics`。换配置时逐个 `registry.replace`，换 `OFF` 时逐个 `registry.remove`。
- 并发用自己的计数器，不用 Resilience4j 的 bulkhead：`observe` 档要能只计不拒。
- Netty、reactor-netty 的类按全限定名比对，不加依赖。
- 热刷新照 `utils/src/main/java/com/kellen/security/txn/FleetUserContextAutoConfiguration.java` 的 `ModesRefresher` 写，前缀 `fleet.resilience.`。

- [ ] **Step 5: 运行，确认通过**

Run：`./gradlew :fleet-resilience:check`
Expected：PASS。再连跑 5 次 `./gradlew :fleet-resilience:test --rerun`，次次都过：这里有定时转换，偶发失败要当场查清。

- [ ] **Step 6: 提交**

`feat(resilience): 熔断、并发计数、指标和热刷新`

### Task 4: Dubbo 调用方：并发上限和熔断

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/{CallerLimitClusterFilter,CircuitBreakerClusterFilter,LocalRejection,DubboCalls}.java`
- Modify: `utils/src/main/java/com/kellen/config/dubbo/{ConsumerRetryClusterFilter,DubboFailureClassifier,DubboFailureCategory}.java`
- Modify: `utils/src/main/java/com/kellen/config/dubbo/tls/{ServerExpectationFilter,TxnTokenConsumerFilter,ServerIdentityClientStreamFactory}.java`（分别在第 53、66、106 行，第 88 行，第 78–124 行抛本地拒绝的地方加标记）
- Modify: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.cluster.filter.ClusterFilter`（加 `kellenCallerLimit`、`kellenCircuitBreaker`）
- Test: Create `utils/src/test/java/com/kellen/config/dubbo/{CircuitBreakerClusterFilterTest,CallerLimitClusterFilterTest,CircuitBreakerTripleIntegrationTest}.java`；Modify 同目录的 `DubboFailureClassifierTest`、`ConsumerRetryClusterFilterDeadlineTest`、`InterruptingTcpProxy`，以及 `tls/` 下的 `ServerExpectationFilterTest`、`TxnTokenConsumerFilterTest`、`ServerIdentityClientStreamFactoryTest`；Modify `utils/src/test/java/com/kellen/security/oauth2/FleetResourceServerTest.java`

**Interfaces:**
- Consumes：Task 3 的 `FleetResilience`、`AttemptPermit`、`CallRejectedException`。
- Produces：

```java
public final class LocalRejection {                       // 标在 Invocation 的本地属性上，不随请求发出
    public static void mark(Invocation invocation);       // 在抛出本地拒绝之前调
    public static boolean isMarked(Invocation invocation);
    static void clear(Invocation invocation);             // 熔断过滤器在每次尝试前清掉
}
final class DubboCalls {                                  // 前三个从 ConsumerRetryClusterFilter 的私有方法搬出来
    static RpcException failureIn(Result result);
    static boolean awaitingRecheck(Invoker<?> invoker);
    static long ownTimeoutMillis(Invoker<?> invoker, Invocation invocation);  // 这个调用自己的超时，不看上游剩多少
    static String lane(Invocation invocation);            // 灰度过滤器写在 invocation 上的 TAG_KEY 附件，空白即 "stable"
    static RpcException overloaded(String description);   // RESOURCE_EXHAUSTED 的 Triple 状态异常
}
@Activate(group = CommonConstants.CONSUMER, order = 90_000)  public class CallerLimitClusterFilter implements ClusterFilter
@Activate(group = CommonConstants.CONSUMER, order = 110_000) public class CircuitBreakerClusterFilter implements ClusterFilter
// 两者和 ConsumerRetryClusterFilter 都有 setFleetResilience(FleetResilience)，Dubbo 按 Bean 名注入；没注入时按 disabled()
```

- `overloaded` 写成 `TriRpcStatus.fromCode(TriRpcStatus.Code.RESOURCE_EXHAUSTED).withDescription(…).asException()`：`TriRpcStatus` 没有这个常量。
- `DubboFailureCategory` 加 `OVERLOADED`；`DubboFailureClassifier` 把 `RESOURCE_EXHAUSTED` 归到它。重试层不用加分支：不是 `UNPROCESSED`、`SENT_TRANSIENT` 的类别本来就立即放弃。
- 只管同步调用，异步的原样放过，判断方法与重试层相同。

- [ ] **Step 1: 写失败的单元测试 `CircuitBreakerClusterFilterTest`**

用 `RetryFixtures` 搭“重试 → 熔断 → 目录”的链，配置为 `enforce`，打开时长 200 毫秒。`categoryOf(failure)` 就是 `DubboFailureClassifier.classify((RpcException) failure, false, false)`：经过网络的状态异常会被 Dubbo 再包一层，要沿原因链看。

```java
@Test void aBrokenIdempotentCallCountsThreeTimes() {
    provider.failsWith(unavailableAfterSend());
    assertThatThrownBy(() -> invoke("read")).isInstanceOf(RpcException.class);
    assertThat(calls("failed")).isEqualTo(3);
}
@Test void anOpenBreakerEndsTheRetryLoopAtOnce() {
    open(INTERFACE);
    long started = System.nanoTime();
    assertThatThrownBy(() -> invoke("read")).satisfies(failure -> assertThat(categoryOf(failure)).isEqualTo(OVERLOADED));
    assertThat(elapsedMillis(started)).isLessThan(50);
    assertThat(provider.calls()).isZero();
}
@Test void unsentAttemptsDoNotCountButAWholeUnsentCallDoes() {   // 连接一直不可用，调用等满自己的超时
    for (int i = 1; i <= 5; i++) { assertThatThrownBy(() -> invoke("write")); assertThat(calls("failed")).isEqualTo(i); }
    assertThat(transitions("open")).isEqualTo(1);
}
```

| 名称 | 断言 |
|---|---|
| `fiveTimeoutsOpen` | 5 次等满超时后 `open` 为 1，类别 `timeout` |
| `twentyBusinessErrorsAndRefusalsStayClosed` | 业务异常 20 次、对端 `PERMISSION_DENIED` 20 次，`open` 为 0，都记成功 |
| `aShortUpstreamDeadlineIsNotHeldAgainstTheProvider` | 自己超时 1000 毫秒、上游只剩 400 毫秒：超时 5 次，`open` 为 0；上游剩 600 毫秒：5 次后打开 |
| `theSameHalfRuleAppliesToUnsentCalls` | 上游只剩 400 毫秒且一直没发出去，不记 |
| `missingProvidersAreNotCounted` | 目录为空、灰度没有匹配，各 10 次，不记 |
| `locallyRejectedCallsAreNotCounted` | 标了 `LocalRejection` 的 `FORBIDDEN` 10 次，不记；下一次尝试前标记已清掉 |
| `canaryAndStableAreSeparate` | 带标签 `canary-a` 的打开后，稳定调用照常；灰度调用被拒，没有落到稳定实例 |
| `asyncCallsPassThrough` | 异步调用不记、不拒 |
| `withoutTheBeanNothingIsCounted` | 没注入 `FleetResilience` 时照常调用 |

`CallerLimitClusterFilterTest`：`theFiftyFirstCallIsToldNotToRetry`（50 个调用占住时，第 51 个在 50 毫秒内收到 `RESOURCE_EXHAUSTED`，提供方没收到它）；`theSlotIsReturnedAfterSuccessFailureAndThrow`。

- [ ] **Step 2: 改现有测试，加新的断言**

- `DubboFailureClassifierTest`：`RESOURCE_EXHAUSTED` 归 `OVERLOADED`，裹两层 `RpcException` 后也一样。
- `ServerExpectationFilterTest`（三种拒绝）、`TxnTokenConsumerFilterTest`、`ServerIdentityClientStreamFactoryTest`：本地拒绝后 `LocalRejection.isMarked(invocation)` 为真；正常放行时为假。
- `FleetResourceServerTest.anOverloadedUserServiceIsStill503`：取登录上下文时收到 `RESOURCE_EXHAUSTED`，请求回 503，没有放行（反目标之一）。
- `InterruptingTcpProxy` 加两对方法：`pause()`/`resume()` 停住和恢复两个方向的转发；`refuse()`/`accept()` 断开并关掉监听，再在同一端口重新监听。

- [ ] **Step 3: 写失败的真实 Triple 测试 `CircuitBreakerTripleIntegrationTest`**

照 `ConsumerRetryTripleIntegrationTest` 搭提供方和代理。

| 名称 | 断言 |
|---|---|
| `aFrozenProviderFailsFastAndRecoversByItself` | 代理 `pause()`，超时 300 毫秒的调用 5 次都等满；第 6 次 50 毫秒内被拒；`resume()` 后，打开时长一过就恢复成功 |
| `aRestartBackBeforeTheFirstReconnectIsWaitedOut` | 代理 `refuse()`，连接断开后发起调用（超时 5 秒），在 Dubbo 第一次重连前 `accept()`：调用成功返回，`open` 为 0 |
| `aTwoSecondRestartOutlastsTheCallWithoutOpening` | 代理 `refuse()` 2 秒再 `accept()`：Dubbo 3.3.7 下一次重连要等约 60 秒，期间发起的调用（超时 5 秒）到截止时间以“没有可用提供方”失败，只记 1 次失败，`open` 为 0。原为 `aTwoSecondRestartIsWaitedOut`（调用成功），12-16 16:10 维护者定按实际行为改写，快速重连另立项 |

- [ ] **Step 4: 运行，确认失败**

Run：`./gradlew test --tests 'com.kellen.config.dubbo.*'`
Expected：FAIL，编译报找不到新类。

- [ ] **Step 5: 实现**

熔断过滤器对一次尝试的记法：

| `DubboFailureClassifier` 的类别 | 记 |
|---|---|
| 正常返回、业务异常，`OTHER` 且没有本地拒绝标记 | `succeeded()` |
| `SENT_TRANSIENT` | `failed("disconnected")` |
| `TIMEOUT`，这次尝试实际等了自己超时的一半以上 | `failed("timeout")` |
| `OVERLOADED` | `failed("overloaded")` |
| `TIMEOUT` 不到一半；`UNPROCESSED`；`NO_WAITABLE_PROVIDER`；有本地拒绝标记；抛出的不是 `RpcException` | `ignored()` |

`ConsumerRetryClusterFilter` 只加一处：以 `deadline` 放弃、最后一次类别是 `UNPROCESSED`、且这个调用实际等了自己超时的一半以上时，调 `recordUnsentCall`。

- [ ] **Step 6: 运行，确认通过**

```bash
./gradlew test --tests 'com.kellen.config.dubbo.*' > $TW/logs/dubbo.log 2>&1; echo rc=$?
./gradlew tlsTest > $TW/logs/tls.log 2>&1; echo rc=$?
```
Expected：两行 `rc=0`。重试层原有的用例一条不改、全部通过。

- [ ] **Step 7: 提交**

`feat(dubbo): 调用方按接口和泳道熔断，并限制并发`

### Task 5: Dubbo 提供方：并发上限

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/ProviderLimitFilter.java`
- Modify: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.Filter`（加 `kellenProviderLimit`）
- Test: `utils/src/test/java/com/kellen/config/dubbo/{ProviderLimitFilterTest,ProviderLimitTripleIntegrationTest}.java`

**Interfaces:**
- Consumes：`FleetResilience.enterRequest()`；Task 4 的 `DubboCalls.overloaded(String)`。
- Produces：`@Activate(group = CommonConstants.PROVIDER, order = -15_000) public class ProviderLimitFilter implements Filter`，同样用 `setFleetResilience` 注入。

- [ ] **Step 1: 写失败的测试**

`ProviderLimitFilterTest`：

| 名称 | 断言 |
|---|---|
| `theSlotIsHeldUntilTheResultCompletes` | 方法返回一个没完成的 `AsyncRpcResult`，`requests.active` 是 1；完成后是 0 |
| `theSlotIsReturnedWhenTheCallThrows` | 抛异常后 `requests.active` 是 0 |
| `itSitsBetweenIdentityAndContext` | 提供方过滤器链里，次序是 `kellenServiceIdentity`、`kellenProviderLimit`、`kellenContextPropagation`、`kellenTxnTokenProvider`：没通过身份校验的请求不占名额 |

`ProviderLimitTripleIntegrationTest`（真实 Triple，提供方和调用方在同一个 JVM）：

```java
@Test void theThirtyThirdCallerIsRefusedOnceAndQuickly() {
    occupyAllSlots(32);                                             // 32 个调用停在提供方方法里
    long started = System.nanoTime();
    assertThatThrownBy(() -> service.read("33rd")).satisfies(failure -> assertThat(categoryOf(failure)).isEqualTo(OVERLOADED));
    assertThat(elapsedMillis(started)).isLessThan(100);
    assertThat(rejections("provider", "all", "provider_limit")).isEqualTo(1);   // read 是幂等方法，也没有重发
    assertThat(provider.calls("33rd")).isZero();
    releaseAll(); assertThat(service.read("again")).isNotNull();
}
```

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew test --tests '*ProviderLimit*'`
Expected：FAIL，编译报找不到 `ProviderLimitFilter`。

- [ ] **Step 3: 实现**

名额在 `result.whenCompleteWithContext` 里归还；下一层直接抛异常时在 `catch` 里归还。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test --tests 'com.kellen.config.dubbo.*'`
Expected：PASS。

- [ ] **Step 5: 提交**

`feat(dubbo): 提供方按进程限制并发，超出回“别重试”`

### Task 6: 内部 HTTP：熔断、并发和超时

**Files:**
- Create: `utils/src/main/java/com/kellen/http/internal/{CallRejectedIOException,FleetInternalHttpProperties}.java`
- Modify: `utils/src/main/java/com/kellen/http/internal/{FleetInternalHttp,FleetInternalHttpAutoConfiguration}.java`
- Modify: `utils/src/main/java/com/kellen/security/oauth2/client/FleetOAuth2Clients.java`（`webClientConfiguration`）
- Test: Create `utils/src/test/java/com/kellen/http/internal/FleetInternalHttpResilienceTest.java`；Modify 同目录的 `FleetInternalHttpTest.java`（`tls` 标签）、`utils/src/test/java/com/kellen/security/oauth2/client/FleetOAuth2ClientTest.java`

**Interfaces:**
- Consumes：`FleetResilience`、`HttpFailures`、`CallRejectedException`。
- Produces：

```java
public final class CallRejectedIOException extends IOException { public CallRejectedIOException(CallRejectedException cause); }

@ConfigurationProperties("fleet.http.internal")
public record FleetInternalHttpProperties(
        @DefaultValue("2s") Duration connectTimeout, @DefaultValue("5s") Duration readTimeout,
        @DefaultValue("8s") Duration responseHeaderTimeout, @DefaultValue("45s") Duration bodyGapTimeout,
        @DefaultValue("50") int maxConnections, @DefaultValue("1s") Duration acquireTimeout) {}

public FleetInternalHttp(CanaryTargetResolver canary, ReactiveLoadBalancer.Factory<ServiceInstance> loadBalancers,
                         LoadBalancerClient loadBalancer, WorkloadIdentitySource identity, String trustDomain,
                         FleetResilience resilience, FleetInternalHttpProperties properties)
```

- `webClient(service)`、`restClient(service)`、`restClient(service, Duration)` 的签名不变。`restClient(service)` 现在等于 `restClient(service, properties.readTimeout())`。
- 目标是稳定服务名，泳道由灰度过滤器写进请求属性，没有就是 `stable`。

- [ ] **Step 1: 写失败的测试 `FleetInternalHttpResilienceTest`**

用明文的 MockWebServer（不带 `tls` 标签，`test` 里跑），超时都调短：等响应头 200 毫秒、正文间隔 300 毫秒、读 300 毫秒、连接池 2 条、排队 100 毫秒。

| 名称 | 断言 |
|---|---|
| `aStuckServerOpensTheBreaker` | `WebClient` 5 次等满响应头超时，第 6 次 50 毫秒内失败，服务端只收到 5 个请求；`RestClient` 同样 |
| `unavailableCountsButInternalErrorDoesNot` | 429、502、503、504 各 5 次，都打开；500、501、404 各 20 次，都不打开 |
| `rejectionsLookLikeIoFailures` | 打开后，`WebClient` 抛 `WebClientRequestException`，`RestClient` 抛 `ResourceAccessException`，原因都是 `CallRejectedIOException` |
| `aMissingInstanceIsNotCounted` | 负载均衡返回空 10 次，不记 |
| `aCancelledProbeIsGivenBack` | 试探请求还没等到响应头就取消，下一个请求能接着试探（Review Focus 2） |
| `aStreamThatGoesQuietEnds` | 发两段后停住，300 毫秒后流以超时结束；熔断记的是一次成功：只看到响应头为止 |
| `aBusyPoolRejectsAfterTheAcquireTimeout` | 2 条流占住时，第 3 个在 100 毫秒左右失败，不计入熔断 |
| `blockingCallsHoldTheirSlotUntilTheBodyIsClosed` | 上限设 1：响应没关时第二个被拒，关掉后成功 |
| `aSlowTokenEndpointIsNotHeldAgainstTheTarget` | 取访问令牌卡住 5 次，目标服务的熔断不记 |

`FleetInternalHttpTest` 加两条（真实 TLS）：`aWrongIdentityIsNotCounted`（身份不符 10 次，不打开，请求没有送到）；`anOpenCanaryLeavesStableAlone`（灰度打开后，灰度调用被拒且没有落到稳定实例，稳定调用成功）。

`FleetOAuth2ClientTest` 加一条：`theTokenFilterRunsOutsideTheOthers`，对已有一个过滤器的 `WebClient.Builder` 应用 `webClientConfiguration` 后，令牌过滤器排第一个。

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew test --tests '*FleetInternalHttp*' --tests '*FleetOAuth2ClientTest*'`
Expected：FAIL，编译报找不到 `FleetInternalHttpProperties`。

- [ ] **Step 3: 实现**

- `WebClient`：在负载均衡过滤器之后、身份核对之前加一层。`Mono.defer` 里 `enterAttempt`；`exchange` 外套 `timeout(responseHeaderTimeout)`；拿到响应头按 `HttpFailures.countsAsFailure` 判；出错按 `HttpFailures.category` 判；取消记 `ignored()`。本层自己抛的拒绝和超时都包成 `WebClientRequestException`。正文用 `response.mutate().body(flux -> flux.timeout(bodyGapTimeout))`。
- `RestClient`：同一位置加拦截器，先 `enterCall` 再 `enterAttempt`。熔断在响应头到时就记，并发名额到响应关闭才还。
- 连接池用 `ConnectionProvider.builder(…).maxConnections(50).pendingAcquireTimeout(1s)`；连接超时两种客户端都取 `connectTimeout`。
- `webClientConfiguration` 改成 `filters(list -> list.add(0, filter))`。`AiAgentClient` 之后还会把事务令牌过滤器插到最前，次序就是事务令牌 → 访问令牌 → 灰度 → 选实例 → 熔断 → 核对身份。
- 更新 `FleetInternalHttp` 和 `webClientConfiguration` 的 Javadoc，写明新的次序和超时。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test tlsTest`
Expected：PASS，`FleetInternalHttpTest` 原有用例不改。

- [ ] **Step 5: 提交**

`feat(http): 内部 HTTP 加熔断、并发上限和各段超时`

### Task 7: SSE 心跳工具

**Files:**
- Create: `utils/src/main/java/com/kellen/http/sse/SseHeartbeat.java`
- Modify: `utils/build.gradle`（`testImplementation 'io.projectreactor:reactor-test'`，版本由 Spring Boot 清单管）
- Test: `utils/src/test/java/com/kellen/http/sse/SseHeartbeatTest.java`

**Interfaces:**
- Produces：

```java
public final class SseHeartbeat {
    public static <T> Flux<ServerSentEvent<T>> keepAlive(Flux<ServerSentEvent<T>> source);       // 每 15 秒
    static <T> Flux<ServerSentEvent<T>> keepAlive(Flux<ServerSentEvent<T>> source, Duration interval, Scheduler scheduler);
}
```
心跳是只有注释的事件：`comment("keep-alive")`，没有 `data`。

- [ ] **Step 1: 写失败的测试（虚拟时间）**

```java
@Test void beatsAtOnceAndThenEveryFifteenSeconds() {
    StepVerifier.withVirtualTime(() -> SseHeartbeat.keepAlive(Flux.<ServerSentEvent<String>>never()).take(3))
            .expectNextMatches(this::isBeat)
            .expectNoEvent(Duration.ofSeconds(15)).expectNextMatches(this::isBeat)
            .expectNoEvent(Duration.ofSeconds(15)).expectNextMatches(this::isBeat).verifyComplete();
}
@Test void aSlowReaderLosesBeatsButNoText() {      // Review Focus 3：10 分钟不读，文字一段不少，心跳最多积 2 行
    assertThat(texts).containsExactly("a", "b", "c");
    assertThat(beats).hasSizeLessThanOrEqualTo(2);
}
```

| 名称 | 断言 |
|---|---|
| `beatsStartAfterTheSourcePreparedItself` | `source` 在订阅时同步做准备；第一行心跳出现时准备已完成 |
| `aFailedPreparationSendsNoBeat` | 准备阶段抛错：只有错误，没有心跳 |
| `beatsStopWithTheSource` | `source` 正常结束、报错各一例，之后 60 秒没有任何事件 |
| `cancellingReachesTheSource` | 下游取消后，`source` 收到取消 |

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew test --tests '*SseHeartbeatTest*'`
Expected：FAIL，编译报找不到 `SseHeartbeat`。

- [ ] **Step 3: 实现**

```java
return Flux.defer(() -> {
    Sinks.Empty<Void> done = Sinks.empty();
    Flux<ServerSentEvent<T>> beats = Flux.interval(Duration.ZERO, interval, scheduler).onBackpressureDrop()
            .map(tick -> ServerSentEvent.<T>builder().comment("keep-alive").build())
            .takeUntilOther(done.asMono());
    // 先订阅 source：它在订阅线程上同步做完准备，第一行心跳才发。每路只预取 1 个，读得慢也不会积压。
    return Flux.merge(1, source.doFinally(signal -> done.tryEmitEmpty()), beats);
});
```

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test --tests '*SseHeartbeatTest*'`
Expected：PASS。

- [ ] **Step 5: 提交**

`feat(http): SSE 心跳工具`

### Task 8: Redisson 重发、取公钥的超时、测试夹具的连接池设置

**Files:**
- Create: `utils/src/main/java/com/kellen/config/redis/RedissonRetryAutoConfiguration.java`
- Modify: `utils/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports`
- Modify: `utils/src/main/java/com/kellen/security/oauth2/FleetOAuth2Properties.java`、`FleetResourceServerAutoConfiguration.java:188`（`fleetJwsAlgorithmsCustomizer`）
- Modify: `utils/src/testFixtures/java/com/kellen/config/datasource/ServiceDataSourceBlock.java:19`（`max-wait` 1000）
- Test: Create `utils/src/test/java/com/kellen/config/redis/RedissonRetryAutoConfigurationTest.java`、`utils/src/test/java/com/kellen/security/oauth2/FleetResourceServerKeyTimeoutTest.java`；Modify `FleetOAuth2PropertiesTest.java`

**Interfaces:**
- Produces：
  - Bean `RedissonAutoConfigurationCustomizer`：重发 1 次，间隔 `new EqualJitterDelay(Duration.ofMillis(200), Duration.ofMillis(200))`，也就是 100–200 毫秒。
  - `FleetOAuth2Properties.JwkSet getJwkSet()`（嵌套类，写法同现有的 `TokenEndpoint`），键是 `fleet.security.oauth2.jwk-set.connect-timeout`（2 秒）和 `.read-timeout`（5 秒）。user 的 Task 17 复用它。

- [ ] **Step 1: 写失败的测试**

- `RedissonRetryAutoConfigurationTest.singleSentinelAndClusterRetryOnce`（参数化三种）：定制之后 `getRetryAttempts()` 是 1，`getRetryDelay().calcDelay(0)` 连取 100 次都在 100–200 毫秒之间。
- `FleetOAuth2PropertiesTest.keySetTimeoutsHaveTheDesignedDefaults`：2 秒、5 秒。
- `FleetResourceServerKeyTimeoutTest`（MockWebServer 扮 Keycloak，读超时调成 300 毫秒）：
  - `stuckKeysAnswer401Quickly`：公钥接口只发响应头就停住，请求在 1 秒内回 401；
  - `stuckMetadataAnswers401Quickly`：元数据接口停住，同上；
  - `itRecoversByItself`：接口恢复后，同一个令牌的下一次请求通过。

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew test --tests '*RedissonRetry*' --tests '*FleetOAuth2PropertiesTest*' --tests '*KeyTimeout*'`
Expected：FAIL。

- [ ] **Step 3: 实现**

- Redisson 定制按 `config.isSingleConfig()`、`isSentinelConfig()`、`isClusterConfig()` 分别取 `useSingleServer()`、`useSentinelServers()`、`useClusterServers()`。命令超时和连接超时不在这里设：starter 会从 `spring.data.redis.timeout`、`connect-timeout` 带过去。
- 取公钥在现有的定制里加 `builder.restOperations(…)`，元数据和公钥都走它。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test`
Expected：PASS。

- [ ] **Step 5: 提交**

`feat: Redisson 只重发一次，取 Keycloak 公钥限 5 秒`

### Task 9: fleet-identity：OpenBao 签名会话单独设超时

**Files:**
- Modify: `utils/fleet-identity/src/main/java/com/kellen/security/identity/IdentityProperties.java`（`OpenBao` 加嵌套的 `Transit`）
- Modify: `utils/fleet-identity/src/main/java/com/kellen/security/identity/openbao/{OpenBaoSettings,OpenBaoTransit,OpenBaoTlsClients}.java`
- Test: Modify `utils/fleet-identity/src/test/java/com/kellen/security/identity/openbao/{OpenBaoTransitTest,OpenBaoCertificateAuthorityClientTest}.java`；Create 同目录的 `OpenBaoTlsClientsTest.java`

**Interfaces:**
- Produces：键 `fleet.security.identity.openbao.transit.connect-timeout`（1 秒）和 `.read-timeout`（2 秒）；`static OpenBaoSettings forTransit(IdentityProperties.OpenBao, String trustDomain)`，只有 `OpenBaoTransit.login` 用它。`OpenBaoSettings.from` 和证书客户端照旧 5 秒、10 秒。

- [ ] **Step 1: 写失败的测试**

| 名称 | 断言 |
|---|---|
| `OpenBaoTransitTest.signingGivesUpAfterItsOwnReadTimeout` | 签名接口停住，Transit 读超时给 300 毫秒、全局给 10 秒：1 秒内失败 |
| `OpenBaoTransitTest.aLoginInsideSigningUsesTheSameLimit` | 会话过期、登录接口停住：同样 1 秒内失败 |
| `OpenBaoCertificateAuthorityClientTest.issuingKeepsTheGeneralTimeouts` | 领证书用的仍是全局的 5 秒、10 秒 |
| `OpenBaoTlsClientsTest.waitingForAPooledConnectionEndsWithTheConnectTimeout` | 池里连接全占住时，取连接在连接超时内失败，不等库默认的 3 分钟 |

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew :fleet-identity:test --tests '*openbao*'`
Expected：FAIL。

- [ ] **Step 3: 实现**

`OpenBaoTlsClients` 的请求配置加 `setConnectionRequestTimeout(connectTimeout)`。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew :fleet-identity:check`
Expected：PASS（本机没有 Docker，容器测试整类跳过）。

- [ ] **Step 5: 提交**

`feat(identity): OpenBao 签名会话单独设超时，缺省连接 1 秒、读 2 秒`

### Task 10: Redis 与 Toxiproxy 夹具，utils 的 Redis 容器测试

**Files:**
- Modify: `utils/fleet-test-support/build.gradle`（`api 'org.testcontainers:testcontainers-toxiproxy'`）、`utils/fleet-test-support/README.md`
- Modify: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/TestImages.java`（`REDIS` 7.4.7、`TOXIPROXY` 2.13.0，摘要见 Task 1 Step 3）
- Create: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/SharedRedis.java`
- Create: `utils/fleet-test-support/src/integrationTest/java/com/kellen/test/containers/SharedRedisIT.java`
- Create: `utils/src/integrationTest/java/com/kellen/config/redis/RedisFailureIT.java`
- Test: Modify `utils/fleet-test-support/src/test/java/com/kellen/test/containers/{TestImagesTest,ConnectionRecordsTest}.java`

**Interfaces:**
- Produces（照 `SharedPostgres` 的写法：静态共享、记住启动失败、不开 reuse、`toString` 不带口令）：

```java
public record SharedRedis(String host, int port, int proxiedPort, String password, Proxy proxy) {
    public static synchronized SharedRedis shared();   // 同一个 Docker 网络里起 Redis 和 Toxiproxy
    public void heal();                                // 去掉全部故障，每个用例结束后调
}
```
`Proxy` 是 `eu.rekawek.toxiproxy.Proxy`。卡住用 `proxy.toxics().timeout("stuck", ToxicDirection.DOWNSTREAM, 0)`，断开用 `proxy.disable()`。

- [ ] **Step 1: 写单元测试和容器测试**

- 单元：`TestImagesTest` 补两个镜像；`ConnectionRecordsTest` 补 `SharedRedis` 的口令不外露。
- `SharedRedisIT`：`bothPortsReachTheSameRedis`、`healRemovesEveryFault`。
- `RedisFailureIT`（Redisson 用 Nacos 模板的值：命令 1 秒、连接 2 秒，加 Task 8 的定制）：

| 名称 | 断言 |
|---|---|
| `aStuckCommandEndsWithinThreeSeconds` | 卡住后读一个键，3 秒内失败（按参数算约 2.2 秒）；实测毫秒数用 `System.out` 打一行 |
| `aCutConnectionFailsWithinTheSameBound` | 断开后读一个键，同样 3 秒内失败 |
| `theUserCacheFallsBackToItsLoader` | 卡住时 `SecurityUserCache` 返回加载器给的用户 |
| `itWorksAgainAfterHealing` | `heal()` 后 10 秒内读写恢复 |

- [ ] **Step 2: 运行**

Run：`./gradlew :fleet-test-support:check integrationTest`
Expected：单元测试先 FAIL（没有 `TestImages.REDIS`），实现后 PASS；容器测试本机整类跳过，到 Task 12 的分支 CI 才实际跑。

- [ ] **Step 3: 提交**

`test: Redis 与 Toxiproxy 夹具，Redisson 故障耗时的容器测试`

### Task 11: Nacos 模板、告警和看板

**Files:**
- Modify: `utils/ops/github-dev/nacos/DEFAULT_GROUP/{traffic-governance,redis,gateway-spring,rag-spring}.yaml`
- Modify: `utils/ops/github-dev/observability/alerts.yaml`、`utils/ops/github-dev/observability/grafana/dashboards/fleet.json`、`utils/ops/github-dev/observability/dashboard-promql-tests.json`
- Create: `utils/ops/github-dev/observability/alerts-promql-tests.json`
- Modify: `utils/.github/workflows/observability-config.yml`（多跑一条 `promtool test rules alerts-promql-tests.json`）、`utils/build.gradle:307-309`（把 `traffic-governance.yaml` 也声明成测试输入）
- Test: Create `utils/src/test/java/com/kellen/resilience/ResilienceTemplateTest.java`；Modify `utils/ops/github-dev/tests/{test_observability_configuration,test_gateway_bff_template,test_verify_configuration}.py`、`utils/ops/github-dev/observability/test_provisioning.py`

**Interfaces:**
- Consumes：Task 3 的指标名；gateway 的 `userKeyResolver`（Task 20）和路由元数据 `response-timeout`、`long-running`（Task 19）。
- Produces：下面的配置值。模板先写 `mode: observe`，Task 23 再改成 `enforce`。

- [ ] **Step 1: 写失败的测试**

- `ResilienceTemplateTest.deployedTemplateReadsAsTheDesignSays`：用 `YamlPropertySourceLoader` 读真实的 `traffic-governance.yaml`，`ResilienceSettings.read` 得到设计稿的阈值，`unknownKeys` 为空（Review Focus 1）。
- `test_gateway_bff_template.py`：限流键是 `#{@userKeyResolver}`；四条长接口的次序、方法、超时和 `long-running` 与下表一致；`GET /api/rag/documents` 仍落到 `github-rag`。
- `test_observability_configuration.py`：三条新告警的表达式、`severity: warning`、摘要不为空、没有 `for`。
- `alerts-promql-tests.json`：每条告警三种输入，计数不变时不响、增加时响、计数器第一次出现就大于 0 时也响。
- `test_provisioning.py` 和 `dashboard-promql-tests.json`：新面板的每条查询都有用例。

- [ ] **Step 2: 运行，确认失败**

```bash
./gradlew test --tests '*ResilienceTemplateTest*'; python3 -m unittest discover -s ops/github-dev/tests; (cd ops/github-dev/observability && python3 -m unittest discover -s . -p 'test_*.py')
```
Expected：新用例都 FAIL。

- [ ] **Step 3: 改模板**（每行配置都要有注释，`test_nacos_comments.py` 会查）

- `traffic-governance.yaml`：加设计稿“开关与配置”那一段，`mode: observe`；文件头的用途补上这一项。
- `redis.yaml`：`spring.data.redis.timeout: 1s`、`connect-timeout: 2s`。
- `rag-spring.yaml`：`rag.engine.graph-timeout-millis` 10000 → 7000。
- `gateway-spring.yaml`：`spring.cloud.gateway.server.webflux.httpclient` 加 `connect-timeout: 2000`、`response-timeout: 9s`；限流键改 `#{@userKeyResolver}`，并写 `spring.cloud.gateway.server.webflux.filter.request-rate-limiter.throw-on-limit: true`；在 `github-rag` 之前插四条路由：

| order | id | 断言 | 目标 | `metadata` |
|---|---|---|---|---|
| 7 | `github-ai-chat` | `Path=/api/ai/chat`，`Method=POST` | `lb://ai` | `response-timeout: 60000`，`long-running: true` |
| 8 | `github-rag-upload` | `Path=/api/rag/documents`，`Method=POST` | `lb://rag` | `590000`，`true` |
| 9 | `github-rag-validation` | `Path=/api/rag/documents/*/validation`，`Method=POST` | `lb://rag` | `110000`，`true` |
| 10 | `github-rag-graph-sync` | `Path=/api/rag/graphs/sync`，`Method=POST` | `lb://rag` | `290000`，`true` |
| 11、12 | `github-rag`、`github-ai` | 不变 | 不变 | 无 |

- [ ] **Step 4: 加告警**

```yaml
- alert: FleetCircuitBreakerOpened
  expr: sum by(application,target,lane) (increase(fleet_resilience_transitions_total{state="open"}[5m])) > 0 or sum by(application,target,lane) (fleet_resilience_transitions_total{state="open"} unless fleet_resilience_transitions_total{state="open"} offset 5m) > 0
- alert: FleetProviderConcurrencyLimited
  expr: sum by(application,mode) (increase(fleet_resilience_rejections_total{reason="provider_limit"}[5m])) > 0 or sum by(application,mode) (fleet_resilience_rejections_total{reason="provider_limit"} unless fleet_resilience_rejections_total{reason="provider_limit"} offset 5m) > 0
- alert: FleetGatewayRedisUnavailable
  expr: sum by(source) (increase(fleet_gateway_redis_unavailable_total[5m])) > 0 or sum by(source) (fleet_gateway_redis_unavailable_total unless fleet_gateway_redis_unavailable_total offset 5m) > 0
```
用次数，不用状态：打开只有 10 秒，抓取可能错过。`or` 后面那半接住“计数器第一次被抓到时已经大于 0”。

- [ ] **Step 5: 加看板一行**

`fleet.json` 在 `y=37` 加四个面板，`id` 10–13，各宽 6、高 8：

| 面板 | 查询（都 `by(application,target,lane)`） |
|---|---|
| 服务间调用量 | `rate(resilience4j_circuitbreaker_calls_seconds_count[5m])` 求和 |
| 服务间平均耗时 | `rate(…_calls_seconds_sum[5m])` 除以 `rate(…_calls_seconds_count[5m])` |
| 服务间失败率 | `kind="failed"` 的速率除以全部的速率 |
| 熔断状态与拒绝 | `max(resilience4j_circuitbreaker_state{state="open"})`；另一条是 `increase(fleet_resilience_rejections_total[5m])`，按 `target,reason` |

- [ ] **Step 6: 运行，确认通过**

Run：Step 2 的三条命令。
Expected：全部 PASS。`promtool` 的两条要 Docker，到 Task 12 的 `Observability configuration` 工作流里跑。

- [ ] **Step 7: 提交**

`feat(ops): 熔断开关、Redis 与网关超时的模板，三条告警和看板一行`

### Task 11a: Dubbo 提供方：出口异常整形

> 设计补充 `docs/superpowers/specs/2026-12-16-provider-exception-transport-design.md`，维护者 2026-12-17 00:59 批准。排在 Task 12 前面，2.5.0 的文档一并覆盖，版本号不另升。实施中另加 `ProviderTraceContextCapture`（日志的 trace_id，维护者 12-17 09:23 在选择框确认），全新审稿后补兜底与边界，见设计补充开头的“实施后修订”。

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/ProviderExceptionFilter.java`、`utils/src/main/java/com/kellen/config/dubbo/ExceptionFilterExclusion.java`、`utils/src/main/java/com/kellen/config/dubbo/ProviderTraceContextCapture.java`
- Modify: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.Filter`（加 `kellenProviderException`、`kellenProviderTraceContextCapture`）、`utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.config.ConfigPostProcessor`（加 `kellenExceptionFilterExclusion`）、`utils/src/main/resources/security/serialize.allowlist`（注释）、`utils/src/main/java/com/kellen/config/dubbo/ProviderLimitFilter.java`（审稿意见：下一层偷偷抛出受检异常时也还名额）、`utils/docs/ai-coding/{RPC_API_CODING_SPEC,UTILS_TOOL_CATALOG}.md`、`utils/README.md`、`utils/ops/github-dev/observability/agent-extension/README.md`（升级 agent 时核对过滤器顺序）
- Test: `utils/src/test/java/com/kellen/config/dubbo/{ProviderExceptionFilterTest,ExceptionFilterExclusionTest,ProviderExceptionTripleIntegrationTest,ProviderLimitFilterTest}.java`；`ConsumerRetryTripleIntegrationTest` 的业务异常不重试一例，调用方收到的改成那句固定的话

**Interfaces:**
- Consumes：`TriRpcStatus.limitSizeTo1KB`；`SecurityPropagationExclusion.append`；OTel API 的 `Context`、`Scope`。
- Produces：`@Activate(group = CommonConstants.PROVIDER, order = -200_000) public class ProviderExceptionFilter implements Filter`；`@Activate public class ExceptionFilterExclusion implements ConfigPostProcessor`，给每个 `ServiceConfig` 的 `filter` 追加 `-exception`，引用不动；`@Activate(group = CommonConstants.PROVIDER, order = 0) public class ProviderTraceContextCapture implements Filter`，在 agent 的服务端 span 里把 `Context.current()` 存进这次调用的属性，`ProviderExceptionFilter` 记日志时恢复。

- [ ] **Step 1: 写失败的测试**

`ProviderExceptionFilterTest`：

| 名称 | 断言 |
|---|---|
| `businessExceptionsBecomeOneFixedSentence` | 方法抛 `NoSuchElementException("row-42")`：结果里的异常恰好是 `RuntimeException`，消息是 `Internal error processing RetryProbeService#read`，不含 `row-42`；没有原因、没有被抑制的异常，栈为空 |
| `statusKeepsItsCodeAndDescription` | `RESOURCE_EXHAUSTED` 状态异常带一个原因：整形后同码、同描述，没有原因 |
| `rpcExceptionKeepsItsCode` | `FORBIDDEN` 的 `RpcException`，原因是 `ExecutionException`：整形后恰好是 `RpcException`，同码、同消息，没有原因 |
| `longMessagesAreCut` | 5,000 字的描述截到 1,024 字 |
| `allThreePathsAreShaped` | 里层同步抛出、结果里带异常、结果以 `CompletionException` 完成：三种都整形；第三种变成正常完成 |
| `theShapesSerializeUnderStrict` | 三种形状用 Dubbo 的 hessian2 在 STRICT 下都能序列化；没整形的 `NoSuchElementException` 作对照，序列化报错 |
| `methodExceptionsAreLoggedOnce` | 方法抛出的：一行 ERROR，带接口、方法和原异常的类与栈；过滤器同步抛出的、不带原因的 `RpcException`：没有 ERROR |
| `surprisesAreLoggedOnce` | 里层同步抛出的非 `RpcException`、带原因的 `RpcException`、以异常完成的：各一行 ERROR，后者记剥掉 `CompletionException` 的原因 |
| `successfulResultsPassThrough` | 正常结果原样返回，不记日志 |
| `aFailureWhileLoggingStillShapes` | 原异常取消息就抛错（logback 记日志时要取）：三条路仍回固定的话、不以异常完成，日志退一步只记类名；取不到消息的 `RpcException` 也回固定的话 |
| `aResultThatFailsWhenReadIsStillShaped` | 结果对象一问有没有异常就抛错：完成回调仍正常完成，换成带固定那句话的新结果；普通 `AppResponse` 同样 |
| `aLaterCompletionLogsTheCallersOwnLabels` | 稍后在别的线程上以异常完成：日志写的是调用进来时线程上的调用方，不是完成它的线程上别的调用的 |
| `logsCarryTheServerSpan` | 照 agent 的做法在里层开服务端 span：三条路的日志都带这个 span，记完恢复原来的上下文 |
| `itIsOutermostAndDubbosExceptionFilterIsGone` | 按 `ExceptionFilterExclusion` 处理过的服务配置取提供方链：`ProviderExceptionFilter` 在 Dubbo 的指标里、在 Echo、身份、并发上限、记下上下文、事务令牌外；按顺序值在 agent 的服务端过滤器（−1）外，`ProviderTraceContextCapture` 在它里；链里没有 `ExceptionFilter`；调用方链里两个都没有 |

`ExceptionFilterExclusionTest`：服务原有的 `filter` 配置保留在前面，`-exception` 只加一次；引用的 `filter` 不变。

`ProviderExceptionTripleIntegrationTest`（真实 Triple，提供方和调用方在同一个 JVM，结构照 `ProviderLimitTripleIntegrationTest`）：

```java
@ParameterizedTest @EnumSource(Thrown.class)   // 背景表里断连接的 5 种，加 Spring 异常、Error、取消息就抛错的业务异常、带原因的状态异常
void aFailingCallLeavesTheOthersOnTheConnectionAlone(Thrown thrown) {
    holdEight();                                                   // 同一连接上 8 个调用停在提供方方法里
    assertThatThrownBy(() -> service.fail(thrown.name())).satisfies(thrown::expectedAtTheCaller);
    release();
    assertThat(heldResults()).containsOnly("held");                // 改之前：NoSuchElementException 等 5 种，8 个都 CANCELLED
}
```

`expectedAtTheCaller`：业务异常与 `Error` 是恰好 `RuntimeException`、消息固定、不含原消息；`RpcException` 同码；状态异常仍被 `DubboFailureClassifier` 判为 `OVERLOADED`。

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew :test --tests '*ProviderException*' --tests '*ExceptionFilterExclusion*'`
Expected：FAIL，编译报找不到 `ProviderExceptionFilter`。

- [ ] **Step 3: 实现**

- 同步抛出：`catch` 后抛整形后的异常。
- 结果：`AsyncRpcResult` 用 `setResponseFuture(getResponseFuture().handle(...))` 换掉原来的完成阶段：结果里带异常的，就地换成整形后的；以异常完成的，剥掉 `CompletionException`，改成正常完成、结果里带整形后的异常。
- 日志按设计补充的“日志”一节；接口、方法与调用方在 `invoke` 里取好；`ProviderTraceContextCapture` 存下的上下文在记日志时恢复。
- 先整形、后记日志；读原异常、记日志、完成回调各自兜底，完成回调不以异常完成（设计补充“三条路都管”）。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew :test --tests 'com.kellen.config.dubbo.*'`
Expected：PASS，原有 Dubbo 用例（含 `ProviderLimitTripleIntegrationTest`）照常通过。

- [ ] **Step 5: 文档**

- `RPC_API_CODING_SPEC.md`：提供方抛出的异常过 utils 的出口整形，调用方只拿到 `RpcException`（码和消息）、状态异常（码和描述）或一句固定的 `RuntimeException`；原异常的类、消息、原因和栈只记在提供方日志。要让调用方区分的失败，用返回值里的字段或 `RpcException` 的码表达，不靠异常类型和消息。
- 白名单注释补一句：提供方出口只发这三类异常。
- RPC 规范再补：只管经过提供方过滤器链的异常（链外的错、流式调用的 `onError` 不在内，injvm 同样整形）；`RpcException` 的消息原样发出，不要拼进别的异常。
- README（2.5.0 一节与回滚）、`UTILS_TOOL_CATALOG.md` 三个类；agent 扩展的 README 写升级 agent 时怎么核对它的 Dubbo 服务端过滤器顺序。

- [ ] **Step 6: 提交**

`fix(dubbo): 提供方出口统一整形异常，替换 Dubbo 的 ExceptionFilter，传不出去的异常不再断连接`

全新审稿后另一个提交：`fix(dubbo): 审稿意见：整形与记日志自己出错也回固定的话，后完成的调用记对调用方，并发上限名额不漏`

### Task 12: utils 收尾：文档、版本、三连绿、合入、发布

**Files:**
- Modify: `utils/build.gradle`（`2.5.0`）、`utils/fleet-identity/build.gradle`（`1.2.0`）、`utils/fleet-test-support/build.gradle`（`1.1.0`）
- Create: `utils/fleet-resilience/README.md`（接入方法、开关、指标、怎么读日志）
- Modify: `utils/README.md`（2.5.0 版本说明；第 116 行的 `./gradlew publish` 改成 `:publish`，与版本规范一致）
- Modify: `utils/docs/ai-coding/{VERSIONING_SPEC,UTILS_TOOL_CATALOG,RPC_API_CODING_SPEC,ENVIRONMENT_CONFIG_SPEC}.md`

**Interfaces:**
- Produces：私服上的 `com:fleet-resilience:1.0.0`、`com:fleet-identity:1.2.0`、`com:fleet-test-support:1.1.0`、`com:utils:2.5.0`；utils 主干上的发布提交 `U_SHA`，后面各仓库的 CI 固定在它上面。

- [ ] **Step 1: 写文档，升版本**

- `VERSIONING_SPEC.md`“子制品”加 2.5.0 一行；`UTILS_TOOL_CATALOG.md` 加 `fleet-resilience`、`SseHeartbeat`。
- `RPC_API_CODING_SPEC.md` 写明：调用方每个接口并发 50、提供方每个进程 32，过载回 `RESOURCE_EXHAUSTED`，不重试；业务异常不计入熔断。
- `ENVIRONMENT_CONFIG_SPEC.md` 列出这一轮新增的键、缺省值和改后是否要重启（只有 `fleet.resilience.*` 不用）。

提交 `docs: 服务韧性说明；版本 2.5.0、fleet-resilience 1.0.0、fleet-identity 1.2.0、fleet-test-support 1.1.0`。

- [ ] **Step 2: 本机全量验证**

```bash
./gradlew clean build > $TW/logs/u-build.log 2>&1; echo rc=$?
python3 -m unittest discover -s scripts/tests 2>&1 | tail -1; python3 -m unittest discover -s ops/github-dev/tests 2>&1 | tail -1
```
Expected：`rc=0`，两行 `OK`。

- [ ] **Step 3: 分支 CI 三次，另跑一次监控配置的工作流**

推 `$BR`，连续触发三次 `CI`，再触发一次 `Observability configuration`。
Expected：四次都 `rc=0`；汇总行里 `SharedRedisIT: tests=2 skipped=0`、`RedisFailureIT: tests=4 skipped=0`。把 `RedisFailureIT` 打出的实测毫秒数记进台账，和设计稿估的 2.2 秒对照；测试超时就回到 Task 8 查原因，不放宽上限。

- [ ] **Step 4: 合入主干**

照 Global Constraints 的合入办法，读回主干上这个提交的 CI，记 `U_SHA`。随后马上做 Task 13：主检出更新后，IDEA 的组合构建会用到新子项目。

从这时起到 Task 22，**不要单独重启 ai**。它在 IDEA 里会直接用上新的 utils，等响应头最多 8 秒；而正在跑的 ai-agent 还没有心跳，模型超过 8 秒没出字的对话会被切断。非重启不可时，先把 ai-agent 换成新版。

- [ ] **Step 5: 发布**

```bash
for A in fleet-resilience:1.0.0 fleet-identity:1.2.0 fleet-test-support:1.1.0 utils:2.5.0; do python3 -I $KT/maven-probe.py "${A%%:*}" "${A##*:}" | M; done
(set -a; source ~/.config/kellen-github/maven-release.env; set +a; ./gradlew :fleet-resilience:publish :fleet-identity:publish :fleet-test-support:publish :publish --no-daemon) > $TW/logs/u-publish.log 2>&1; echo rc=$?
python3 -I $KT/maven-readback.py fleet-resilience 1.0.0 $WT/utils/fleet-resilience | M
python3 -I $KT/maven-readback.py fleet-identity 1.2.0 $WT/utils/fleet-identity | M
python3 -I $KT/maven-readback.py fleet-test-support 1.1.0 $WT/utils/fleet-test-support | M
python3 -I $KT/maven-readback.py utils 2.5.0 $WT/utils | M
```
Expected：先是四个 404，再 `rc=0`，再四个 `READBACK OK`。重试撞上 409 时，先读 `maven-finish-publish.py` 的说明，用它补完，不改版本号重发。

### Task 13: kellen-workspace：组合构建接上 fleet-resilience

**Files:**
- Modify: `kellen-workspace/settings.gradle:41-47`（照 `fleet-identity` 加一行替换）、`kellen-workspace/build.gradle`（日志行，约第 26 行）、`kellen-workspace/README.md`（子项目清单）
- Test: `kellen-workspace/tests/test_composite.py`（`create_builds` 给 utils 造 `fleet-resilience` 子项目，并新增一个用例）

**Interfaces:**
- Consumes：utils 主干已有 `fleet-resilience`（Task 12 Step 4）。
- Produces：IDEA 里各仓库对 `com:fleet-resilience` 的依赖换成 utils 的源码子项目。

- [ ] **Step 1: 写失败的测试**

`test_fleet_resilience_uses_utils_subproject_without_maven_local`：照 `test_fleet_test_support_uses_utils_subproject_without_maven_local` 写，gateway 夹具依赖 `com:fleet-resilience:999.0`，断言解析到 `:fleet-resilience`。

- [ ] **Step 2: 运行，确认失败**

Run：`cd $WT/kellen-workspace && WORKSPACE_GRADLE_TESTS=1 python3 -m unittest tests.test_composite -v`（不带这个变量，用到 Gradle 的用例会整批跳过）
Expected：新用例 FAIL，其余 ok。

- [ ] **Step 3: 加替换、日志行和 README**

Run：`WORKSPACE_GRADLE_TESTS=1 python3 -m unittest discover -s tests > $TW/logs/ws.log 2>&1; echo rc=$?`
Expected：`rc=0`。

- [ ] **Step 4: 提交、合入、读回 CI**

`build: 组合构建把 com:fleet-resilience 换成 utils 子项目`。合入后在主检出上用 `get_project_modules` 看 IDEA 是否已认出 `fleet-resilience`；没有就请维护者重新加载 Gradle。

### Task 14: ai-agent：心跳、换线程、模型无返回的时限、取附件的超时

**Files:**
- Modify: `ai-agent/src/main/java/com/kellen/agent/controller/AgentController.java`、`ai-agent/src/main/java/com/kellen/agent/service/{PatientAnalysisAgentService,AiModelCallObserver}.java`、`ai-agent/src/main/java/com/kellen/agent/config/AgentProperties.java`
- Create: `ai-agent/src/main/java/com/kellen/agent/service/TimeoutUrlResource.java`
- Modify: `ai-agent/build.gradle`（另加 `testImplementation 'io.projectreactor:reactor-test'`）
- Test: Create `ai-agent/src/test/java/com/kellen/agent/service/{PatientAnalysisHeartbeatHttpTest,TimeoutUrlResourceTest}.java`；Modify 同目录的 `AiModelCallObserverTests`、`PatientAnalysisCancellationHttpTest`、`PatientAnalysisErrorHttpTest`

**Interfaces:**
- Consumes：`SseHeartbeat.keepAlive`（Task 7）。
- Produces：
  - 流式接口收到请求就发响应头和第一行心跳，ai（Task 15）靠它判断 ai-agent 是否还活着；
  - 键 `ai.agent.model-idle-timeout`（180 秒）、`ai.agent.attachment.connect-timeout`（5 秒）、`ai.agent.attachment.read-timeout`（15 秒）；
  - `AiModelCallObserver(MeterRegistry, AgentProperties)` 给 Spring 用；现有两个构造方法保留，时限取 180 秒；加 `(MeterRegistry, Tracer, Duration)` 给测试用。

- [ ] **Step 1: 写失败的测试**

| 名称 | 断言 |
|---|---|
| `PatientAnalysisHeartbeatHttpTest.theFirstLineArrivesWhileMemoryIsStillLoading` | 取记忆的替身卡住：1 秒内收到 200 和以 `:` 开头的第一行；放开后正文照常 |
| `PatientAnalysisHeartbeatHttpTest.identityAndTraceSurviveTheThreadSwitch` | 取记忆时拿到的身份、租户和链路编号与请求的一致 |
| `AiModelCallObserverTests.sixtySilentSecondsAreFine`、`threeSilentMinutesEndTheCall` | 虚拟时间：静默 60 秒后继续；静默 180 秒以 `TimeoutException` 结束，指标记 `failure`，上游收到取消 |
| `AiModelCallObserverTests.thinkingCountsAsActivity` | 只有思考内容、没有正文的块每 100 秒来一个，走 10 分钟不结束 |
| `TimeoutUrlResourceTest.aSilentAttachmentEndsWithTheReadTimeout` | 读超时给 300 毫秒，1 秒内失败 |

现有两个 HTTP 测试只改读取方式：先跳过以 `:` 开头的行和空行，再断言原来的内容。出错时仍是一条 `event: error`。

- [ ] **Step 2: 运行，确认失败**

Run：`cd $WT/ai-agent && ./gradlew test --tests 'com.kellen.agent.service.*'`
Expected：新用例 FAIL。

- [ ] **Step 3: 实现**

- 控制器：`SseHeartbeat.keepAlive(events.subscribeOn(Schedulers.boundedElastic()))`，放在 `onErrorResume` 之后。`stream(request)` 仍在接口线程上调用，身份、灰度和链路在那里取好。
- 时限加在模型的原始流上（`scoped`），在取文字之前，所以思考内容也算。
- `TimeoutUrlResource extends UrlResource`，覆盖 `customizeConnection(URLConnection)` 设两个超时。`googleHttpClient()` 不动。

- [ ] **Step 4: 运行，确认通过**

Run：同 Step 2。Expected：PASS。

- [ ] **Step 5: 服务收尾**

提交 `feat: 流式接口每 15 秒一次心跳，模型 180 秒无返回就结束；utils 2.5.0；版本 0.6.5`，其余照 Global Constraints 的“服务收尾”。

### Task 15: ai：心跳、附件校验总时限、查模型的限时

**Files:**
- Modify: `ai/src/main/java/com/kellen/conversation/AiDialogueController.java`、`ai/src/main/java/com/kellen/agent/AiAgentClient.java`、`ai/src/main/java/com/kellen/file/MediaInputValidator.java`、`ai/src/main/java/com/kellen/config/{AiProperties,AiAgentClientProperties}.java`
- Test: Create `ai/src/test/java/com/kellen/conversation/AiDialogueHeartbeatHttpTest.java`；Modify `ai/src/test/java/com/ai/file/MediaInputValidatorTests.java`、`ai/src/test/java/com/ai/agent/AiAgentStreamProtocolHttpTests.java`，以及构造 `AiAgentClientProperties` 或 `DialogueProperties` 的七个测试

**Interfaces:**
- Consumes：`SseHeartbeat.keepAlive`；`FleetInternalHttp` 的 8 秒等响应头、45 秒数据间隔和熔断（Task 6）。
- Produces：键 `ai.dialogue.media-validation-timeout`（45 秒）。`AiAgentClientProperties` 只剩 `defaultProvider`。

- [ ] **Step 1: 写失败的测试**

| 名称 | 断言 |
|---|---|
| `AiDialogueHeartbeatHttpTest.beatsStartAfterThePreparation` | 取知识库的替身没返回前，一行都不发；返回后先发心跳，再发正文 |
| `AiDialogueHeartbeatHttpTest.aSilentAgentEndsTheDialogueWithAMessage` | ai-agent 发两段后停住（间隔调成 300 毫秒）：对话以现有的出错提示结束，不是断线 |
| `AiDialogueHeartbeatHttpTest.aFrozenAgentIsReportedQuickly` | ai-agent 不回响应头（调成 200 毫秒）：1 秒内给出提示；第 6 次立刻给出 |
| `AiAgentStreamProtocolHttpTests.commentsAreSkipped` | 上游夹着注释行，正文不多不少 |
| `MediaInputValidatorTests.allAttachmentsShareOneDeadline` | 总时限给 500 毫秒，两个附件各慢慢吐 400 毫秒：整次校验 1 秒内失败 |
| `AiAgentClientTest.theModelLookupIsCountedByTheBreaker` | 查模型名卡住 5 次，第 6 次立刻失败 |

- [ ] **Step 2: 运行，确认失败**

Run：`cd $WT/ai && ./gradlew test`
Expected：新用例 FAIL。

- [ ] **Step 3: 实现**

- 控制器：`SseHeartbeat.keepAlive(events)`，不换线程，放在 `onErrorResume` 之后。
- 校验附件：一次请求一个截止时间。每次连接和读的超时取“原来的值”与“剩余时间”中较小的；正文改成分块读，每块之后看一次截止时间。
- 删掉 `model(provider)` 末尾的 `.timeout(properties.timeout())` 和 `AiAgentClientProperties.timeout`。改 `AiAgentClient` 类注释里过滤器的次序。

- [ ] **Step 4: 运行，确认通过**

Run：同 Step 2。Expected：PASS。

- [ ] **Step 5: 服务收尾**

提交 `feat: 对话心跳，附件校验合计 45 秒，查模型的限时移进熔断；utils 2.5.0；版本 2.1.6`。

### Task 16: rag：引擎和 Qdrant 的熔断与超时

**Files:**
- Create: `rag/src/main/java/com/kellen/rag/client/VectorWorkload.java`
- Modify: `rag/src/main/java/com/kellen/rag/client/{JsonHttpSupport,QdrantVectorStoreClient,QwenEmbeddingClient,RagEngineClient,VectorStoreClient}.java`
- Modify: `rag/src/main/java/com/kellen/rag/config/{RagVectorProperties,RagEngineProperties}.java`、`rag/src/main/java/com/kellen/rag/service/impl/{DefaultRagDocumentService,DefaultRagKnowledgeGraphService}.java`
- Test: Create `rag/src/test/java/com/kellen/rag/client/{QdrantResilienceTest,RagEngineResilienceTest}.java`；Modify 构造这两个客户端的现有测试

**Interfaces:**
- Consumes：`FleetResilience.enterCall/enterAttempt`、`HttpFailures`。
- Produces：

```java
public enum VectorWorkload { INTERACTIVE, BULK }        // 目标名 qdrant.interactive、qdrant.bulk
// VectorStoreClient 的每个方法都在最前面多一个 VectorWorkload 参数：同一个 scroll、setPayload，两边都在用
```
- 键：`rag.vector.connect-timeout-millis`（2000）、`rag.vector.interactive-timeout-millis`（7000）；`rag.engine.graph-timeout-millis` 缺省改 7000。
- 归属：`DefaultRagDocumentService` 的上传、`validate` 和 `reconcileVersions` 用 `BULK`；列表、切片、删除，以及 `DefaultRagKnowledgeGraphService` 的全部调用用 `INTERACTIVE`。

- [ ] **Step 1: 写失败的测试**

| 名称 | 断言 |
|---|---|
| `QdrantResilienceTest.aStuckListingEndsAtItsLimit` | 交互类限时给 300 毫秒，Qdrant 不答：1 秒内抛 `ExternalServiceException` |
| `QdrantResilienceTest.aStalledBodyEndsAtTheSameLimit` | 先发响应头再停住，同样 1 秒内失败（补充 3） |
| `QdrantResilienceTest.interactiveAndBulkOpenSeparately` | 交互类 5 次超时后，第 6 次 50 毫秒内失败；上传照常 |
| `QdrantResilienceTest.ordinaryErrorsDoNotOpen` | 400、404、409、500 各 20 次，不打开 |
| `QdrantResilienceTest.embeddingHasNoBreaker` | 向量化连续失败 20 次，每次都真的发了请求 |
| `RagEngineResilienceTest.retrievalGraphAndParseOpenSeparately` | 图谱打开后，检索和解析照常 |
| `RagEngineResilienceTest.anOpenEngineAnswersEmptyForStableAndFailsForCanary` | 稳定请求得到“暂时不可用”的空结果，灰度请求报错 |
| `RagEngineResilienceTest.aMissingTokenIsNotCounted` | 取引擎令牌失败 10 次，不打开 |

- [ ] **Step 2: 运行，确认失败**

Run：`cd $WT/rag && ./gradlew test --tests '*ResilienceTest*'`
Expected：FAIL，编译报找不到 `VectorWorkload`。

- [ ] **Step 3: 实现**

- `JsonHttpSupport` 的连接超时改成构造参数：Qdrant 2 秒，向量化仍是 10 秒。发送改成 `sendAsync(…).get(timeout)`，超时后取消，做法照 `RagEngineClient.request`。
- 熔断加在 `QdrantVectorStoreClient` 和 `RagEngineClient.request`。引擎的目标按路径分：`/v1/graphs/` 是 `rag-engine.graph`，`/v1/parses` 是 `rag-engine.parse`，其余是 `rag-engine.retrieval`。泳道取 `CanaryContext`，没有就是 `stable`。
- 在原始异常被包成 `ExternalServiceException` 之前归类。`CallRejectedException` 换成 `ExternalServiceException.connectionFailure(…)`。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test`
Expected：PASS。

- [ ] **Step 5: 服务收尾**

提交 `feat: 引擎与 Qdrant 按操作熔断，交互类每次 7 秒；utils 2.5.0；版本 1.6.5`。

### Task 17: user：Keycloak 管理接口和主体令牌公钥的超时

**Files:**
- Modify: `user/src/main/java/com/kellen/auth/keycloak/{KeycloakAdminProperties,KeycloakAccountConfiguration}.java`、`user/src/main/java/com/kellen/auth/tts/{SubjectTokenValidator,TtsConfiguration}.java`
- Test: Create `user/src/test/java/com/kellen/auth/keycloak/KeycloakAccountTimeoutTest.java`；Modify `user/src/test/java/com/kellen/auth/tts/{SubjectTokenValidatorTest,TokenExchangeControllerTest,TtsRouteWhitelistTest}.java`

**Interfaces:**
- Consumes：`FleetOAuth2Properties.getJwkSet()`（Task 8）；OpenBao 签名的超时随 `fleet-identity` 1.2.0 生效，user 不用写代码。
- Produces：键 `fleet.keycloak.admin.connect-timeout`（2 秒）、`.read-timeout`（5 秒）；`SubjectTokenValidator(TtsProperties, String jwkSetUri, String issuer, FleetOAuth2Properties.JwkSet timeouts)`。

- [ ] **Step 1: 写失败的测试**

- `KeycloakAccountTimeoutTest.aStuckAdminApiEndsAtTheReadTimeout`：读超时给 300 毫秒，管理接口不答，1 秒内失败。
- `SubjectTokenValidatorTest.stuckKeysAreReportedAsUnavailable`：公钥接口不答，1 秒内按现有的“取不到公钥”处理。

- [ ] **Step 2: 运行，确认失败**

Run：`cd $WT/user && ./gradlew test --tests 'com.kellen.auth.*'`
Expected：FAIL。

- [ ] **Step 3: 实现，运行，确认通过**

Run：同 Step 2。Expected：PASS。

- [ ] **Step 4: 服务收尾**

提交 `feat: Keycloak 管理接口与公钥限 5 秒，签名限 2 秒；utils 2.5.0；版本 1.7.2`。

### Task 18: message、report、mcp、ai-memory：跟 utils 版本

**Files（四个仓库相同）:**
- Modify: `<仓库>/build.gradle`、`<仓库>/src/main/resources/application.yml:39`、`<仓库>/.github/workflows/ci.yml`、`<仓库>/README.md`、`<仓库>/docs/ai-coding/ENVIRONMENT_CONFIG_SPEC.md`

**Interfaces:**
- Consumes：`com:utils:2.5.0`、`com:fleet-test-support:1.1.0`、`U_SHA`。

- [ ] **Step 1: 四个仓库逐个做服务收尾**

提交 `build: utils 2.5.0，等数据库连接最多 1 秒；版本 <新版本>`。
Expected：每个仓库本机 `rc=0`，分支 CI 三次 `rc=0`，容器测试 `skipped=0`。

- [ ] **Step 2: 核对 8 个服务都改到了**

```bash
for R in user message report mcp ai ai-agent ai-memory rag; do echo "$R $(git -C $G/$R show origin/main:src/main/resources/application.yml | grep -cE 'max-wait: 1000') $(git -C $G/$R show origin/main:build.gradle | grep -cE "2\.5\.0")"; done
```
Expected：每行都是 `1 1`（写了多处版本号的仓库第二个数可以更大，不能是 0）。

### Task 19: 网关：熔断、超时和统一的出错响应

**Files:**
- Modify: `gateway/build.gradle`（加 `com:fleet-resilience:1.0.0`，`fleetIdentityVersion` 改 `1.2.0`）
- Create: `gateway/src/main/java/com/kellen/config/resilience/{GatewayBreakerFilter,GatewayErrorHandler,UpstreamCallException,RateLimiterUnavailableException}.java`
- Modify: `gateway/src/main/java/com/kellen/config/security/GatewayErrorResponses.java`（改成 `public`，加一个重载）
- Test: Create `gateway/src/test/java/com/kellen/config/resilience/{GatewayBreakerIntegrationTest,GatewayErrorHandlerTest}.java`

**Interfaces:**
- Consumes：`FleetResilience.enterAttempt/requireNotOpen`、`HttpFailures.category`、`CallRejectedException.retryAfter()`。
- Produces：

```java
public class GatewayBreakerFilter implements GlobalFilter, Ordered        // 次序 10200：选实例（10150）之后
public final class UpstreamCallException extends RuntimeException {        // 熔断关着时也照样归类
    public enum Kind { UNREACHABLE, DISCONNECTED, TIMEOUT, UNTRUSTED }
    public Kind kind();
}
public class GatewayErrorHandler implements WebExceptionHandler, Ordered  // 次序 −2
public final class RateLimiterUnavailableException extends RuntimeException    // Task 20 抛
public static Mono<Void> write(ServerWebExchange exchange, HttpStatus status, String code, String message, Duration retryAfter); // GatewayErrorResponses
```
- 路由元数据：`response-timeout`（毫秒，网关自带）、`long-running: true`（长接口）。
- 计数器 `fleet.gateway.redis.unavailable{source=rate_limiter|session}`，启动时以 0 登记，由 `GatewayErrorHandler` 累加。

- [ ] **Step 1: 写失败的测试**

`GatewayErrorHandlerTest`，每种异常对应的响应：

| 异常 | 状态码、业务码、`Retry-After` | 提示 |
|---|---|---|
| `HttpClientErrorException` 429 | 429、A0501、1 | 请求太频繁，请稍后再试 |
| `RateLimiterUnavailableException`、`DataAccessException`、Lettuce 的 `RedisException` | 503、C0230、5 | 服务暂时不可用，请稍后再试 |
| `CallRejectedException`（`BREAKER`） | 503、B0220、10 | 同上 |
| `NotFoundException`、`UNREACHABLE` | 503、C0001、5 | 同上 |
| `DISCONNECTED`、`UNTRUSTED` | 502、C0001、不带 | 同上 |
| `TIMEOUT` | 504、B0100、不带 | 处理超时，请稍后再试 |

429 和 503 都带 `Cache-Control: no-store`。`Retry-After` 按秒向上取整。认不得的异常、已经开始写的响应，原样往后交。

`GatewayBreakerIntegrationTest`（真实网关加 MockWebServer，缺省超时 300 毫秒、长接口 5 秒、打开 500 毫秒）：

| 名称 | 断言 |
|---|---|
| `aStuckUpstreamAnswers504ThenFailsFast` | 5 次 504 JSON；第 6 次 100 毫秒内回 503 `B0220`，带 `Retry-After`；上游只收到 5 个 |
| `itRecoversWhileAnUploadIsRunning` | 一个长接口正在等响应头，打开期过后，别的接口照样试探成功并恢复 |
| `longRoutesFailFastOnlyWhileOpen` | 打开时长接口立刻 503；试探状态下放行，它的结果不影响熔断 |
| `getOnAnUploadPathUsesTheDefaultTimeout` | `GET /api/rag/documents` 300 毫秒回 504；`POST` 同一路径等得更久（Review Focus 4） |
| `upstreamErrorsPassThroughAndNeverOpen` | 上游回 500、502、503、504 各 10 次，状态码和正文原样，不打开（Review Focus 5） |
| `aRefusedConnectionAnswers503`、`aCutConnectionAnswers502` | 连不上回 503；收到请求后断开回 502，不带 `Retry-After` |
| `aMissingInstanceAnswers503` | 没有实例回 503 `C0001`，不计入熔断 |
| `aCancelledRequestGivesTheProbeBack` | 试探请求被浏览器取消，下一个请求接着试探（Review Focus 2） |
| `timeoutsAnswerJsonEvenWhenTheBreakerIsOff` | `mode: off` 时仍回 504 JSON，第 6 次照样等满 |
| `canaryAndStableAreSeparate` | 灰度服务打开后，稳定服务照常 |

现有的 `CanaryRoutingIntegrationTest.returnsUnavailableWhenCanaryIsAbsentWithoutFallingBack` 和 `GatewayUpstreamMtlsTest.upstreamWithTheWrongIdentityReceivesNoRequest` 一条不改。后者旁边加 `aWrongIdentityIsNotCounted`。

- [ ] **Step 2: 运行，确认失败**

Run：`cd $WT/gateway && ./gradlew test --tests 'com.kellen.config.resilience.*'`
Expected：FAIL，编译报找不到新类。

- [ ] **Step 3: 实现**

- 目标和泳道从选中实例的服务名拆：`<服务>-canary-<标签>` 拆成服务和标签，其余是服务名和 `stable`。
- 过滤器包住 `chain.filter(exchange)`：正常完成就是收到了响应头，记 `succeeded()`；出错先归类再记；取消记 `ignored()`。长接口只先调 `requireNotOpen`，出错照样归类，不记。
- `HttpFailures.category` 的 `connect`、`timeout`、`disconnected` 对应 `UNREACHABLE`、`TIMEOUT`、`DISCONNECTED`；证书异常是 `UNTRUSTED`，不记；`UpstreamIdentityMismatchException` 和认不得的异常不包装。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test`
Expected：PASS。

- [ ] **Step 5: 提交**

`feat: 网关按上游服务熔断，超时与出错统一回 JSON`

### Task 20: 网关：按用户限流、Redis 故障不放行、Keycloak 超时

**Files:**
- Create: `gateway/src/main/java/com/kellen/config/resilience/FailClosedRedisRateLimiter.java`
- Modify: `gateway/src/main/java/com/kellen/config/CurrentLimitingConfig.java`（`ipKeyResolver` 换成 `userKeyResolver`，登记限流器）
- Modify: `gateway/src/main/java/com/kellen/config/security/{GatewaySecurityConfig,SupplierReactiveClientRegistrationRepository,FailClosedReactiveJwtDecoder}.java`
- Test: Create `gateway/src/test/java/com/kellen/config/{CurrentLimitingConfigTest,resilience/FailClosedRedisRateLimiterTest}.java`；Modify `gateway/src/test/java/com/kellen/config/security/{GatewayKeycloakUnavailableTest,SupplierReactiveClientRegistrationRepositoryTest}.java`

**Interfaces:**
- Consumes：`RateLimiterUnavailableException`、`GatewayErrorHandler`（Task 19）。
- Produces：
  - Bean `userKeyResolver`：会话和 Bearer 都取令牌主体，键是 `user:<sub>`；没有登录信息是 `ip:<地址>`，取不到地址是 `ip:unknown`。算出的键放进请求属性，供安全日志取摘要。
  - `FailClosedRedisRateLimiter extends RedisRateLimiter`：剩余额度是 −1（Redis 出错）时抛 `RateLimiterUnavailableException`。
  - 键 `gateway.oauth2.metadata-timeout`（5 秒）、`gateway.oauth2.jwk-set.connect-timeout`（2 秒）、`.response-timeout`（5 秒）。

- [ ] **Step 1: 写失败的测试**

| 名称 | 断言 |
|---|---|
| `CurrentLimitingConfigTest.sessionAndTokenShareOneKey` | 同一个 `sub` 用会话和用 Bearer，键相同；两个用户不同；没登录按 IP |
| `FailClosedRedisRateLimiterTest.aFailingRedisIsNeverAPass` | 脚本报错、连接异常同步抛出、超时三种，都是 `RateLimiterUnavailableException`；`include-headers: false` 时也一样 |
| `FailClosedRedisRateLimiterTest.ordinaryAnswersAreUntouched` | 有额度放行，没额度不放行 |
| `GatewayErrorHandlerTest.aLimitedRequestIsLoggedWithoutTheUser` | 一行 `[SECURITY]` 日志，含路由和键的 SHA-256 前 12 位，不含 `sub` 和令牌 |
| `SupplierReactiveClientRegistrationRepositoryTest.aStuckLookupEndsAndIsNotRemembered` | 取元数据卡住：限时（给 300 毫秒）内抛 `ClientRegistrationUnavailableException`；恢复后下一次成功 |
| `GatewayKeycloakUnavailableTest.aStuckKeycloakAnswers401ForTokens` | 公钥接口不答：带令牌的请求在整体限时内回 401，恢复后通过 |

- [ ] **Step 2: 运行，确认失败**

Run：`./gradlew test --tests '*CurrentLimitingConfigTest*' --tests '*RateLimiterTest*' --tests '*KeycloakUnavailableTest*' --tests '*RegistrationRepositoryTest*'`
Expected：FAIL。

- [ ] **Step 3: 实现**

- 限流器覆盖 `getHeaders(Config, Long)` 认出 −1；`isAllowed` 外面包 `Mono.defer`，接住同步抛出的异常。
- 元数据：`timeout` 放在 `onErrorMap` 和 `cache` 之前，失败不缓存。
- 公钥：在 `gatewayJwsAlgorithmsCustomizer` 里加 `builder.webClient(…)`，连接 2 秒、响应 5 秒；`FailClosedReactiveJwtDecoder` 给整个 `decode` 套 5 秒（补充 4）。

- [ ] **Step 4: 运行，确认通过**

Run：`./gradlew test`
Expected：PASS。

- [ ] **Step 5: 提交**

`feat: 网关按登录用户限流，Redis 不可用时回 503，取 Keycloak 元数据与公钥限 5 秒`

### Task 21: 网关：容器测试、CI、文档、版本、合入

**Files:**
- Modify: `gateway/build.gradle`（`1.5.0`；`java-test-fixtures` 插件；`integrationTest` 套件照 `user/build.gradle:100-130`）
- Move: `gateway/src/test/java/com/kellen/config/security/FakeKeycloak.java`、`gateway/src/test/java/com/kellen/config/StubBackend.java` → `gateway/src/testFixtures/java/` 下同包（`StubBackend` 改 `public`）
- Create: `gateway/src/integrationTest/java/com/kellen/config/GatewayRedisIT.java`、`gateway/scripts/check-integration-tests.py`（utils 的副本，`cmp` 一致）
- Modify: `gateway/.github/workflows/ci.yml`、`gateway/README.md`、`gateway/AGENTS.md:52`、`gateway/docs/ai-coding/{GATEWAY_CODING_SPEC,SECURITY_CODING_SPEC,TESTING_SPEC,ENVIRONMENT_CONFIG_SPEC}.md`

**Interfaces:**
- Consumes：`SharedRedis`（Task 10）；Task 19、20 的全部行为；`U_SHA`。
- Produces：网关主干上的 1.5.0。

- [ ] **Step 1: 写容器测试 `GatewayRedisIT`**

网关接真实 Redis，中间隔着 Toxiproxy；命令超时 1 秒、连接 2 秒；限流参数用模板的 10/20/1。

| 名称 | 断言 |
|---|---|
| `aBurstBeyondTwentyIsLimited` | 同一用户一口气发 40 个：至少一个 429 `A0501`，`Retry-After: 1`、`no-store`、JSON |
| `twoUsersHaveTheirOwnQuota` | 甲用完额度时，乙照常 200 |
| `aStuckRedisIsRefused`、`aCutRedisIsRefused` | 每个请求 1.5 秒内回 503 `C0230`，`Retry-After: 5`；上游一个请求都没收到；计数器 `source=rate_limiter` 增加 |
| `anUnreadableSessionAnswers503` | 带会话 Cookie、Redis 卡住：503 `C0230`，计数器 `source=session` 增加 |
| `itWorksAgainAfterHealing` | `heal()` 后 10 秒内恢复 200 |

- [ ] **Step 2: 改 CI**

- utils 检出的 `ref` 换成 `U_SHA`，注释改 `# utils 2.5.0`；发布到本地的清单加 `:fleet-resilience:publishToMavenLocal :fleet-test-support:publishToMavenLocal`。
- job 加 `timeout-minutes: 30`。
- `Test` 之后照 `user/.github/workflows/ci.yml:72-91` 加三步：`Integration tests`、`Integration test summary`、`Upload test reports`。

- [ ] **Step 3: 改文档**

- `GATEWAY_CODING_SPEC.md` 第 22、31、56–57 行：超时、熔断、长接口怎么加、出错响应表。
- `SECURITY_CODING_SPEC.md` 第 25、54、67 行：限流按用户，Redis 故障回 503。
- `TESTING_SPEC.md`“外部环境”一节：照 `utils/docs/ai-coding/TESTING_SPEC.md` 的同名一节改成容器测试的写法。
- README 加 1.5.0 说明，写明**新版要配新的 `gateway-spring.yaml`，旧模板里的 `ipKeyResolver` 已经没有了**；回滚时两样一起退。

- [ ] **Step 4: 本机验证，提交，三连绿，合入**

Run：`./gradlew clean build > $TW/logs/gateway.log 2>&1; echo rc=$?`
Expected：`rc=0`。提交 `test: 网关第一套容器测试；版本 1.5.0`；分支 CI 三次都有 `GatewayRedisIT: tests=6 skipped=0 failures=0 errors=0`；合入并读回主干 CI。

### Task 22: 上线：先用 observe

**Files:**
- 无仓库改动。Nacos 备份在 `~/.config/kellen-github/nacos-backups/`，NAS 编排备份在原文件旁边。

**Interfaces:**
- Consumes：所有仓库的主干都已合入、CI 已读回；Task 11 的模板。
- Produces：9 个服务跑在新版本上，档位 `observe`；NAS 监控有 12 条规则和新看板。

- [ ] **Step 1: 准备 Nacos 候选**

```bash
B=~/.config/kellen-github/nacos-backups/$(date -u +%Y%m%dT%H%M%SZ)-service-resilience; mkdir -m 700 "$B"
python3 -I $KT/nacos_inventory.py "$B/snapshot" | M
python3 -I $KT/nacos_prepare_previous.py "$B/snapshot" "$B/remote" | M
cp -R "$B/remote" "$B/overlay"        # 只在 overlay 里把 rag.engine.graph-timeout-millis 由 10000 改成 7000
cd $G/utils && python3 ops/github-dev/scripts/render_nacos.py --remote "$B/overlay/DEFAULT_GROUP" --keep-remote ai-agent-spring.yaml --keep-remote rag-spring.yaml --output "$B/candidate/DEFAULT_GROUP" | M
cp "$B/candidate/DEFAULT_GROUP/gateway-spring.yaml" "$B/gateway-new.yaml"
cp "$B/remote/DEFAULT_GROUP/gateway-spring.yaml" "$B/candidate/DEFAULT_GROUP/gateway-spring.yaml"     # 网关文件等 Step 4 再发
```
期望清单 `$B/expected.txt`：`traffic-governance.yaml` 的 `fleet.resilience.*` 各项新增，`redis.yaml` 的 `spring.data.redis.timeout`、`connect-timeout` 新增，`~rag-spring.yaml:rag.engine.graph-timeout-millis`。

Run：`python3 -I $KT/nacos_verify_candidate.py "$B/candidate/DEFAULT_GROUP" "$B/remote/DEFAULT_GROUP" "$B/expected.txt" | M`
Expected：通过，没有清单以外的差异。

- [ ] **Step 2: 发布业务服务的配置**

```bash
python3 ops/github-dev/scripts/sync_nacos.py --directory "$B/candidate/DEFAULT_GROUP" --previous "$B/remote/DEFAULT_GROUP" --publish | M
python3 ops/github-dev/scripts/sync_nacos.py --directory "$B/candidate/DEFAULT_GROUP" | M
```
Expected：发布成功，再比对没有差异。正在跑的旧版本会忽略新键。

- [ ] **Step 3: 逐个重启业务服务**

先看 IDEA 的模块清单里有 `fleet-resilience`。次序：user、ai-memory、rag、message、report、mcp、ai-agent、ai。每个都等会话状态正常再做下一个。
Expected：8 个都起来；Prometheus 里 `count(fleet_resilience_rejections_total{target="provider",mode="observe"})` 是 8。

- [ ] **Step 4: 换网关**

停 `GatewayApplication`，重新取一份快照作 `--previous`，把 `$B/gateway-new.yaml` 放回候选目录，按 Step 1、2 的办法核对并发布，再启动。期望清单：`httpclient` 两项、`throw-on-limit` 新增，`routes` 和 `default-filters` 变化。
Expected：网关起来；上一条查询变成 9。

- [ ] **Step 5: 部署告警和看板到 NAS**

照 Wiki `个人区/编程/wiki/queries/2026-12-08-个人Java服务身份第三期用户上下文令牌上线与收尾记忆.md` “发布与部署”一节“NAS 告警”的做法：
1. 用解析器在内存里改 `fleet-observability-init` 的内嵌 `alerts.yaml`、`fleet.json` 和它们的 sha256，先核对全部内嵌文件的旧校验值都对得上；`$` 写成 `$$`，单块小于 131072 字节。
2. 确认只有这一个 `command` 变了，`docker compose config -q` 通过；备份后用临时容器写回。
3. 只重建 init，退出码 0；逐个比对输出文件；给 Prometheus 发 SIGHUP。init 失败先 `docker start orb-prometheus`。

Expected：`promtool check rules` 成功；Prometheus 里 12 条规则，全部 `health: ok`；看板多一行，有数据。

- [ ] **Step 6: 全链路核对**

Run：`python3 -I $KT/run_chain_verify.py | M`，再 `KW_PATIENT_ANALYSIS=1 python3 -I $KT/run_chain_verify.py | M`
Expected：
- 第一条 39 行全部通过；第二条多出的病情分析也通过。
- Prometheus 里 `sum(fleet_resilience_transitions_total{state="would_open"})` 和 `sum(fleet_resilience_rejections_total)` 都是 0。不是 0 就先查原因，不进 Task 23。
- `count by(application,target)(resilience4j_circuitbreaker_calls_seconds_count)` 能列出用到的每个 Dubbo 接口和内部服务。

### Task 23: 切到 enforce，演练，验收

**Files:**
- Modify: `utils/ops/github-dev/nacos/DEFAULT_GROUP/traffic-governance.yaml`（`mode: enforce`）
- Create（私有，不进 Git）：`$KT/resilience_drill.py`，复用 `chain-verify.py` 的登录和请求函数；冻结用 `kill -STOP <pid>`，放开用 `kill -CONT <pid>`，写在 `finally` 里

**Interfaces:**
- Consumes：Task 22 的运行环境。只冻结 ai-memory、rag、ai-agent 三个由 IDEA 启动的进程。

- [ ] **Step 1: 换档，并试一次错误的推送**

1. 模板改 `enforce`，提交 `chore(ops): 熔断切到 enforce`，推 utils 主干，按 Task 22 的办法发布。
   Expected：10 秒内 9 个服务各有一行生效日志；`count(fleet_resilience_rejections_total{target="provider",mode="enforce"})` 是 9，没有重启任何服务。
2. 推一份 `breaker.failure-rate: 500`，看到 9 行 ERROR 后马上恢复。
   Expected：档位和阈值没变，日志里没有 `500`。

- [ ] **Step 2: 再核对一遍全链路**

Run：`python3 -I $KT/run_chain_verify.py | M`
Expected：39 行全部通过。

- [ ] **Step 3: 故障演练**

每次冻结不超过 15 秒（ai-agent 那次 50 秒）：冻久了 Nacos 会摘掉实例，看到的就是“没有实例”，不是超时。

| 场景 | 做法 | 期望 |
|---|---|---|
| 网关 → ai-memory | 冻结后并发 5 个只读请求，再发第 6 个 | 5 个约 9 秒回 504 JSON；第 6 个立刻 503 `B0220`，`Retry-After: 10` |
| 放开 ai-memory | 每秒发一个 | 10 秒左右恢复 200 |
| ai → rag（Dubbo） | 冻结后并发 5 个对话，再发第 6 个 | 对话照常回答，知识库为空；检索接口的熔断打开 1 次；第 6 个没有再等 5 秒 |
| 放开 rag | 再发对话 | 10 秒左右检索恢复 |
| 冻结 ai-agent 50 秒 | 冻结前开一个对话，冻结后再开一个 | 新对话 15 秒内给出提示；进行中的 45 秒内结束并给出提示；放开后恢复 |
| 告警 | 查 `ALERTS{alertname="FleetCircuitBreakerOpened"}` | 演练期间是 `firing` |

对话会真的调用模型，一共约 10 次。演练完确认三个进程都已放开、Nacos 里实例齐全，再跑一遍全链路核对。

- [ ] **Step 4: 逐条验收**

| 设计稿的验收 | 由谁证明 |
|---|---|
| 1 依赖卡住后快速失败、自动恢复 | Task 3、4；Step 3 |
| 2 灰度与稳定分开 | Task 4 `canaryAndStableAreSeparate`、Task 6 `anOpenCanaryLeavesStableAlone` |
| 3 提供方重启 2 秒 | Task 4 `aRestartBackBeforeTheFirstReconnectIsWaitedOut`、`aTwoSecondRestartOutlastsTheCallWithoutOpening`（按 12-16 16:10 的决定） |
| 4 第 33 个请求被拒 | Task 5 `theThirtyThirdCallerIsRefusedOnceAndQuickly` |
| 5 业务异常、拒绝和 500 不打开 | Task 4、Task 6 |
| 6 网关 504、503、上传时也能恢复 | Task 19；Step 3 |
| 7、8 Redis 故障不放行、用户各用各的额度 | Task 21 `GatewayRedisIT` |
| 9 对话的几种停顿 | Task 14、15；Step 3 的 ai-agent |
| 10 Qdrant 卡住 | Task 16 `QdrantResilienceTest`；网关不断开整个 rag 由“上游回的 5xx 不计”保证（Task 19） |
| 11 换档与错误推送 | Step 1 |
| 12 指标与告警 | Task 22 Step 5、6；Step 3 |
| 13 `enforce` 下 39 行 | Step 2 |
| 14 CI 全绿、没有跳过 | 各任务的主干 CI 读回 |

Expected：14 条都有实测结果，写进台账。没过的一条写明现状，不改验收口径。

### Task 24: 归档 Wiki，清理

**Files:**
- LLM-Wiki（本机记忆库，不在本仓库）：路线页、utils 与各服务的仓库页、NAS 中间件清单、待复核清单、交接页
- Modify: 本计划的批准行和设计稿的状态行（写上完成时间）

**Interfaces:**
- Consumes：台账（提交号、CI 结论、`Ruling:` 行、实测耗时、演练和验收结果）。

- [ ] **Step 1: 按 `llm-wiki-archive` 技能归档**

证据页把编译、测试（CI）、IDE 导入、发布、部署、运行期验收分开写，收进台账里的 `Ruling:` 行、Redis 卡住的实测耗时和演练结果。不写端口拓扑、密钥或私网地址。待复核补两条：提供方上限 32 按指标校正；Dubbo 3.3.8 上 Maven 后再看要不要升。

- [ ] **Step 2: 清理**

删 `$WT` 下的工作树、本地和远端的短分支；`$TW` 里的日志确认没用后删掉。
Expected：`git worktree list` 每个仓库只剩主检出。以“已提交推送 <hash>”的回执收口。

## 出错时

- **Nacos 发布后 `would_open` 或拒绝不是 0**：先 `mode: off`，立即生效，再查。不调大阈值来掩盖。
- **超时太短，正常请求被切断**：在 Nacos 改那一项，重启对应服务；同时把实测耗时记进台账。
- **网关起不来，报找不到 `ipKeyResolver` 或 `userKeyResolver`**：网关版本和 `gateway-spring.yaml` 没配对。停网关，两样一起退或一起进。
- **`TaggedCircuitBreakerMetrics`、`StepVerifier` 等类找不到**：先看依赖是不是被清单压了版本，不在单个模块里写死版本号。
- **容器测试偶发失败**：用 systematic-debugging 查到原因再改；不加重试、不放宽总时限、不跳过。三连绿从修好后重新数。
- **拉镜像限流**（日志里有 `toomanyrequests`）：隔一段时间重跑；反复撞上，用选择对话框问维护者。
- **NAS 监控的 init 失败**：先 `docker start orb-prometheus` 恢复采集，再用备份恢复编排。不动 orb-litellm。
- **演练时进程放不开**：`kill -CONT` 后仍没响应，就用 IDEA MCP 重启那一个服务。
- **远端前进**：rebase，重跑本任务的验证和分支 CI，再合入。
- **回滚**：按设计稿“回滚”那张表。utils 2.5.0 和服务要退时，各仓库分别退回上一个版本；Nacos 多出来的键旧版会忽略，`gateway-spring.yaml` 必须跟着网关一起退。
