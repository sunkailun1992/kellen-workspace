# 容器化集成测试，以及用 RustFS 替换 MinIO Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用到中间件的测试全部改在 CI 里起临时容器实际跑，不再连 NAS，也不再要私有测试凭据。同时删掉 MinIO：S3 兼容存储改用 AWS SDK v2，RustFS 部署到 NAS 并接进存储控制台。OSS、COS 不动，新上传的默认平台仍是 OSS。

**Architecture:**
- 公共测试支撑放进 utils 的新子项目 fleet-test-support：镜像目录、各中间件的共用容器、随机凭据、PostgreSQL 夹具、测试 realm。
- 9 个仓库各加一个 Gradle JVM 测试套件 `integrationTest`。起容器的测试类以 `IT` 结尾，放进这个套件，标 `@Testcontainers(disabledWithoutDocker = true)`。本机没有 Docker 时整类跳过；CI 里由汇总检查兜底，没真跑就判失败。
- 顺序照设计稿“执行顺序”：
  1. utils 先在分支 CI 上跑通三件最没把握的事，再做完其余部分。三连绿后合入，发三个制品。
  2. 紧接着做 ai：删 MinIO 类型、S3 兼容改用 AWS SDK v2、V9 数据迁移。ai 上线后再做 admin-web。
  3. NAS 部署 RustFS，接进控制台。
  4. 其余服务逐个做：message → user → ai-agent → ai-memory → rag（连同 Python 引擎）→ mcp → report。
  5. 全部稳定后，逐项问过维护者，再退役私有工具、清理 NAS 测试资源。最后归档 Wiki。
- **怎么先红后绿**：
  - 容器测试本机跑不了，在分支 CI 上看（`workflow_dispatch`）。
  - 纯逻辑部分照常在本机先写失败的测试：镜像目录、地址改写、汇总检查脚本、存储适配的“不支持”、realm 模板、TestPki、ai 的类型与客户端构建、admin-web 的解码。

**Tech Stack:**
- JDK 21、Gradle 9.9.1。
- Spring Boot 4.1.3，它管的 Testcontainers 2.0.5；dasniko `testcontainers-keycloak` 4.4.0。
- 存储：
  - AWS SDK for Java v2 BOM 2.60.2：`s3` 与 `apache-client`，排除 `netty-nio-client`；
  - X File Storage 2.3.0 `x-file-storage-core`：`AmazonS3V2FileStorage`，以及 `AmazonS3V2FileStorageClientFactory.AmazonS3V2Client` 的 `setClient`、`setPresigner`。
- 镜像（Task 1 取摘要）：
  - 测试用：`postgres:18.x`、`apache/rocketmq:5.5.0`、`nacos/nacos-server:v3.3.0`、`apache/seata-server`（2.7.0 或 2.6.0，Task 1 定）、`quay.io/keycloak/keycloak:26.8.2`、`openbao/openbao:2.7.3`、`rustfs/rustfs:1.0.7`；
  - rag 工作流另锁：`neo4j:5.26.33-community`、`qdrant/qdrant:v1.20.0`。
- admin-web：pnpm、vitest、Playwright。rag 引擎：uv 0.13.7、Python 3.12、pytest。
- 不变：rocketmq-client 5.5.1、nacos-client 3.3.0、Seata 客户端 2.6.0、Dubbo 3.3.7、OSS 与 COS 的 SDK。

**Spec:** `docs/superpowers/specs/2026-12-09-container-integration-tests-design.md`（kellen-workspace `67f331d`），维护者 2026-12-09 17:3x 批准。
- 本计划覆盖设计稿全部内容。
- 与设计稿不同的地方列在下一节，每条写了理由。

**批准：** 待维护者批准，批准时一并选执行方式。

## 计划层面的补充（相对设计稿，请维护者审）

1. **设计稿的笔误随本计划一起改正**（与本计划同一个提交）：
   - “utils PostgreSQL 7”改为 5，共两处：背景表第 58 行、验收表第 535 行。12-09 审读已改成“4 类 5 例”，这两处没跟上。
   - 版本表第 406 行 message `1.5.9 → 1.5.10` 改为 `1.5.9 → 1.6.0`。message 的 `VERSIONING_SPEC.md` 规定补丁位到 9 就进位（`x.y.9 -> x.(y + 1).0`）。
   - 状态行改为“已批准”。
2. **5 个仓库先在 main 上补 `workflow_dispatch`**：utils、ai-agent、ai-memory、mcp、report。
   - 原因：GitHub 文档只说工作流文件要在默认分支上，没说默认分支那份必须带这个触发器。
   - 做法：各推一个只加这一行的 `ci:` 提交到 main。工作流不是构建脚本，不升版本。然后在分支上用 `gh workflow run CI --ref codex/container-integration-tests` 触发。
3. **TestPki 加 `issueTlsServer`**：Keycloak 的 HTTPS 证书要带 `localhost` 与 `127.0.0.1`。TestPki 的中间 CA 带关键的名称约束，签不出这两个名字，所以新方法直接用根 CA 签。见 Task 7。
4. **Keycloak 的随机密钥在导入时替换**（设计稿留给实施者定）：
   - realm 文件里写 Keycloak 导入支持的 `${环境变量}` 占位符，容器启动时由环境变量填入。
   - 占位符：`REALM_GATEWAY_CLIENT_SECRET`、`REALM_AI_CLIENT_SECRET`、`REALM_USER_ADMIN_CLIENT_SECRET`、`REALM_TEST_USER_PASSWORD`。
5. **RocketMQ 测试账号用 ACL 2.0 的初始超级用户**：
   - broker 的 `initAuthenticationUser` 与 `innerClientAuthenticationCredentials` 每次随机生成，测试客户端用这个账号。
   - 现有 5 例只测认证（含“错误密钥被拒”），不测按主题授权，所以不另建普通用户。
6. **汇总检查多管两件事**：
   - `src/test/java` 下不许有 `*IT.java`：留在 `test` 里的 IT 不进汇总，被跳过也发现不了。
   - 服务 CI 检出的依赖目录（`.ci-utils/`、`.ci-rpc-api/`）不算本仓库的 IT。
7. **ai V9 的停止情形多测几种**：
   - 设计稿要求 2 例：成功一例，被文件引用就停一例。
   - 另加 3 种停止情形，与“被文件引用”合成一个参数化用例：MinIO 是默认平台；历史映射指向 MinIO，但有平台为空的文件；MinIO 配置有进行中的探针。见 Review Focus 1。
   - 另外，在 NAS 上只读预检 V9 的前提（Task 11）。如果 github-dev 那条 MinIO 配置留有清理状态为失败或未知的旧探针，V9 会停下，ai 就起不来；所以合入前先查。
8. **跳过演示的办法**：
   - 先照设计稿，把 `DOCKER_HOST` 指到不存在的地址。
   - Testcontainers 会依次尝试几种连接方式，可能退回本机套接字照常运行。报告里容器测试没被跳过时，改为在该步骤前停掉 Docker 服务。
9. **RustFS 初始化脚本单独提交，不进 utils 2.4.0**：脚本只有在 NAS 上才能验证，所以放在 Task 14 写，跑通后作为 utils 的运维提交推送。`ops/` 不进制品，按 utils 版本规则不升版本。
10. **kellen-workspace 组合构建加 `com:fleet-test-support` 的替换**：
    - 照 fleet-identity 的写法加一行，并补一个组合构建测试。
    - utils 主干有了这个子项目以后才能推，否则工作区在配置阶段就失败。
11. **kellen-workspace 的 CI 会红一段**：
    - 工作区 CI（每天 04:00 与推送时）用 utils 主干源码编译全部服务。utils 删掉 MinIO 客户端后，ai 合入前 ai 编译不过。
    - 做法：utils 合入后马上做 ai，尽量避开 04:00。工作区自己的提交等 ai 合入后再推。台账记下这段，以 ai 合入后那次 CI 为准。
    - IDEA 的组合构建同样用 utils 主干源码：这段时间不在 IDEA 里重启 ai（设计稿“执行顺序”第 2 步）。
12. **ai-agent 的 Nacos 测试里写死的私网 IPv4 默认值删掉**：它在公开仓库里，改用容器时一并删。
13. **kellen-workspace `scripts/database/README.md` 第 93 行**：“显式提供 `FLEET_PG_TEST_*` 时还跑 NAS 回归”那段，改写为已退役。
14. **其余 8 个仓库的 `TESTING_SPEC.md` 没有“外部环境”一节**：在“必跑命令”之后新加这一节，文字与 utils 相同（Task 8 给出）。
15. **分支上连跑几次**：
    - 设计稿要求涉及网络、并发、超时的容器测试三连绿。
    - 按这条：utils、ai、message、user、ai-agent、rag 连跑三次；ai-memory、mcp、report 只有表结构测试，跑一次。
16. **admin-web 版本**：根 `1.2.6 → 1.2.7`，`apps/ai` `1.2.5 → 1.2.7`。照 `8178b24` 的做法：改了哪个子应用，它就与根取同一个新版本。推送前按远端顺延。
17. **测试改名对照**（`git mv`，包名不变；路径从 `src/test/java/com/` 之后写）：

    | 仓库 | 原类 | 改成（放进 `src/integrationTest/java`） |
    |---|---|---|
    | utils | `kellen/config/datasource/FreshDatabaseStartupLiveTest` | `FreshDatabaseStartupIT` |
    | utils | `kellen/config/datasource/NativeDynamicDataSourceTest`（只移 Seata 代理那 1 例） | 新类 `NativeDynamicDataSourceSeataIT`；另 2 例留在 `test` |
    | utils | `kellen/config/flyway/FlywayMybatisOrderingLiveTest` | `FlywayMybatisOrderingIT` |
    | utils | `kellen/config/mybatis/PostgresqlLiveContractTest` | `PostgresqlContractIT` |
    | utils | `kellen/config/mq/RocketMqLiveTest` | `RocketMqIT` |
    | utils | `kellen/config/seata/SeataDubboPostgresqlLiveContractTest` | `SeataDubboPostgresqlIT`（`SeataProbeNode` 跟着移） |
    | utils | `kellen/security/oauth2/KeycloakContainerIT`、`KeycloakEndToEndTestSupport` | 同名移；新增 `KeycloakTlsContainerIT`；删 `KeycloakLiveTest` |
    | utils | `kellen/storage/MinioStorageSmokeTest` | 删；新增 `S3CompatibleStorageIT` |
    | fleet-identity | `kellen/security/identity/openbao/OpenBaoContainerIT` | 同名移 |
    | user | `kellen/database/PostgresqlSchemaLiveTest`、`kellen/auth/keycloak/KeycloakAccountLiveTest` | `PostgresqlSchemaIT`、`KeycloakAccountIT` |
    | ai-agent | `kellen/agent/database/PostgresqlSchemaLiveTest`、`ai/agent/service/NacosAiAgentCardRegistrarIT` | `PostgresqlSchemaIT`；后者同名移 |
    | ai | `kellen/database/PostgresqlSchemaLiveTest` | `PostgresqlSchemaIT`；新增 `kellen/storageconfig/StorageS3CompatibleIT`、`kellen/database/StorageMinioRetirementMigrationIT` |
    | ai-memory | `kellen/database/PostgresqlSchemaLiveTest` | `PostgresqlSchemaIT` |
    | rag、mcp、report | `kellen/database/FlywayMigrationLiveTest` | `FlywayMigrationIT` |
    | message | `kellen/database/PostgresqlSchemaLiveTest`、`kellen/message/mq/UserAccountCreatedConsumerLiveTest`、`kellen/message/service/query/UserMessageQueryLiveTest` | `PostgresqlSchemaIT`、`UserAccountCreatedConsumerIT`、`UserMessageQueryIT` |
18. **Spring 上下文测试一律用 `@DynamicPropertySource` 接共用容器**：设计稿允许它与 `@ServiceConnection` 二选一。共用容器只对外给连接信息，不暴露容器对象；`@ServiceConnection` 要拿到容器对象，而 `@Container` 会在测试类结束时把 JVM 共用的容器停掉。
19. **utils 的对象存储集成测试保持 1 例**：与设计稿验收表的“对象存储 1”对应，一例里按顺序走完上传、存在、签名读回、拒绝匿名与改签、删除。

## Global Constraints

- **版本**（设计稿版本表；message 按补充 1 改正）：
  - fleet-test-support `1.0.0`（新）。utils `2.3.0 → 2.4.0`，fleet-identity `1.1.0 → 1.1.1`。fleet-observability、traffic-canary 不发版。
  - 服务：
    - user `1.7.0 → 1.7.1`
    - ai-agent `0.6.3 → 0.6.4`
    - ai `2.1.4 → 2.1.5`
    - ai-memory `1.4.7 → 1.4.8`
    - rag `1.6.3 → 1.6.4`
    - mcp `1.5.7 → 1.5.8`
    - report `1.4.7 → 1.4.8`
    - message `1.5.9 → 1.6.0`
  - admin-web 见补充 16。
  - 推送前按远端顺延。每个仓库本批只升一次，README 的版本说明加一段：改了什么、对消费者的影响、怎么回滚。
  - 依赖：AWS SDK v2 BOM 写 `2.60.2`。Testcontainers 不单写版本，用 Boot BOM 管的。
- **范围**：
  - 要改的：utils（含 fleet-identity 和新子项目 fleet-test-support）、8 个服务、admin-web、kellen-workspace，以及 NAS 上新增的 `orb-rustfs`。
  - 不改：gateway、rpc-api；服务 CI 里 rpc-api 的固定提交不变。
  - 美联 kellen 只读参考，不向它的服务发请求。
  - 台账：`kellen-workspace/.superpowers/sdd/2026-12-09-container-integration-tests/progress.md`，记提交号、CI 结论、`Ruling:` 行与耗时。
- **反目标**（设计稿原文，出现任一条，测试全过也算失败）：
  - CI 里有容器测试被跳过，却显示绿色；
  - 测试还连 NAS 或任何共用的外部状态；
  - 用固定 `sleep` 赌时序，或靠执行顺序在测试之间传状态；
  - 仓库或 CI 日志里出现凭据；
  - 为了让容器测试在本机能跑，另写一套只在本机生效的逻辑；
  - 删完以后，代码、依赖、配置或现行文档里还把 MinIO 当作可选项（历史记录和“已删除”的说明除外）；
  - 应用用 RustFS 的根密钥访问存储；
  - OSS、COS 的代码、测试或配置被改动，或它们的读写因本次改动出问题；
  - 任何密钥出现在对话、日志、Git 或 Wiki 里。
- **OSS、COS 不动**：每个碰到存储代码的任务，提交前跑一次：

  ```bash
  git diff -U0 "$BASE" -- src | grep -nE '^[-+].*(AliyunOss|TencentCos|ALIYUN_OSS|TENCENT_COS|COSSigner|PolicyConditions)'
  ```
  Expected：只出现“去掉 MinIO 那一项、OSS 与 COS 原样”的行。具体是：
  - utils `configured()` 与 `requiredStorage()` 的类型判断各一行；
  - ai `StorageValidation` 的类型集合一行。

  其余命中一律算违反。另外，`TencentCosPrivateStorageTest`、`TencentCosSdkWireTest` 的 diff 必须为空。
- **连 NAS 的开关清零**：每个仓库做完，下面的扫描在 `src`、`docs`、`README.md`、`.github` 里为 0。历史设计稿与历史验证记录除外，命中要逐条说明。

  ```bash
  SWITCHES='FLEET_PG_TEST_|FLEET_MQ_TEST_|FLEET_SEATA_LIVE|FLEET_KC_TEST_|XFS_SMOKE_|NACOS_A2A_IT'
  ```
- **凭据与输出**：
  - 测试凭据一律由 `TestSecrets` 在运行时生成。仓库和 CI 都不加测试密钥。
  - 不打印凭据、私有配置值和 IPv4 地址（回环地址除外）。9 位以上的数字串遮掉，CI 的 run 编号也算。`repository:` 行里的属主名遮掉。

    ```bash
    M(){ sed -E 's/[0-9]{1,3}(\.[0-9]{1,3}){3}/<IP>/g; s/[0-9]{9,}/<NUM>/g; s#(repository: *)[^/ ]+/#\1<OWNER>/#g'; }
    ```
  - 服务日志、容器日志只看计数，或按日志器分类统计。
  - NAS 只经 `ssh -o BatchMode=yes qw-nas` 和 `sudo -n docker` 操作，文件操作用临时容器。编排读改都用解析器，只输出结构与键名，command 只给长度。编排路径不写进 Git、Wiki 和回复。改编排前先备份，执行时固定 `-p orb_env`，不动 orb-litellm。
  - 代理、VPN、组网相关的配置、端口、网段和日志一律不碰。
- **意外的生产改动**：除存储相关的改动外，为接上容器而不得不改的生产代码（例如 Nacos 客户端参数），单独提交。该仓库合入后在 IDEA 里重启这个服务，跑一遍全链路核对。
- **测试辅助类与资源**（设计稿“fleet-test-support”一节）：只被集成测试用的，跟着测试移进 `src/integrationTest`；单元测试和集成测试都要用的，放进该仓库的 testFixtures（没有就加 `java-test-fixtures` 插件），不复制。
- **路径变量**（各任务沿用）：

  ```bash
  G=<12 个仓库的父目录>                                     # 本机在外盘
  TW=<外盘任务临时工作区>/container-integration-tests      # 日志、备份副本、临时文件
  KT=~/.config/kellen-github/tools                          # 私有工具
  MR=~/Dev/maven/repository                                 # Maven 本地仓库
  BR=codex/container-integration-tests                      # 每个仓库的工作分支
  OWNER=$(git -C $G/utils remote get-url origin | sed -E 's#.*github.com[:/]([^/]+)/.*#\1#')
  ```
  - 前两个按本机实际路径填，实际值只记在台账里，个人绝对路径不进 Git。
  - `$OWNER` 只在命令里用，不打印。
  - 需要 `TMPDIR` 的命令，单次设为 `$TW/tmp`。
- **触发 CI 与读回**：同一套写法，`R` 是仓库，`REF` 是分支或 `main`，`SHA` 是那个提交。

  ```bash
  gh workflow run CI --ref "$REF" --repo "$OWNER/$R"
  RUN=$(gh run list --repo "$OWNER/$R" --workflow CI --branch "$REF" --json databaseId,headSha --jq ".[] | select(.headSha==\"$SHA\") | .databaseId" | head -1)
  gh run watch "$RUN" --repo "$OWNER/$R" --exit-status > /dev/null; echo rc=$?
  gh run view "$RUN" --repo "$OWNER/$R" --log | grep -oE '[A-Za-z0-9]+IT: tests=[0-9]+ skipped=[0-9]+ failures=[0-9]+ errors=[0-9]+'
  ```
  - `gh run list` 刚触发时可能还查不到，隔一会儿再查。
  - `gh run watch` 超过 2 分钟的放后台跑，结束会通知，不要轮询。
  - user、ai、message 推 main 不触发 CI，推完用同一写法在 `main` 上手动触发。
  - 遇到 Maven Central 429，用 `gh run rerun "$RUN" --failed --repo "$OWNER/$R"` 重跑失败的作业。
- **Git**：
  - 每个仓库开工、提交前、推送前都 `git fetch`。远端前进就 rebase，重跑该仓库本任务的验证。不强推。
  - 工作分支一律 `$BR`。合入用 `git merge --ff-only`，推完删掉本地和远端的短分支。
  - `git add` 只加本任务列出的文件，未跟踪的 IDE 文件不动。
  - 提交信息用简体中文，结尾一行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- **汇总检查脚本**：
  - 规范的一份在 utils `scripts/check-integration-tests.py`，带单元测试。
  - 其余 8 个服务各放一份字节相同的副本，合入前 `cmp` 核对。
  - rag 的 Python 引擎另有自己的检查脚本，判据相同。
- **IDEA**（工程 `kellen-workspace`）：
  - 9 个运行配置：`UserApplication`、`AiMemoryApplication`、`RagApplication`、`MessageApplication`、`ReportApplication`、`McpApplication`、`AiApplication`、`AiAgentApplication`、`GatewayApplication`。
  - 重启用 IDEA MCP：`xdebug_control_session` STOP，再 `xdebug_start_debugger_session` 按名启动，不传覆盖参数，不用 `execute_run_configuration`。
  - 编译后第一个启动的服务要等启动前工具 2–6 分钟。看会话状态，不重复启动。
  - 运行配置不挂 JVM 参数，`.idea/workspace.xml` 不改。
  - 改了依赖、加了源码集，要请维护者在 IDEA 里重新加载 Gradle。
- **询问**：
  - 计划内的步骤照做，不逐步问。推送、发布、NAS 部署各步、改私有 JSON 里的一个键，都算计划内。
  - 用选择对话框问：
    - 计划外或破坏性的动作；
    - 要维护者亲手做的事：重新加载 Gradle，在 admin-web 新建配置、跑探针；
    - Task 3 闸门没过的时候；
    - Task 21 的退役，逐项问。
- **时间**：一律写新加坡时间。

## Review Focus

1. **ai V9 遇到删不掉的 MinIO 配置**：
   - 设计稿只测了“被文件引用就停”一种。
   - 还有三种情形也要停：MinIO 配置是默认平台；历史映射指向它，但有平台为空的文件；它有进行中的探针。
   - 期望：迁移停下，而且什么都没改，因为 Flyway 的事务整体回滚。
   - Task 11 的 `minioConfigThatCannotBeRetiredStopsMigration` 把四种情形都参数化覆盖。
2. **汇总检查认错报告**：
   - IT 类只有 `@Nested` 用例时，外层类没有报告文件；参数化用例一次调用算一个；`*IT.java` 留在 `src/test/java`；服务检出的 `.ci-utils/` 里有 utils 的 IT 源码。
   - 这几种都要判对：前两种照常计数，后两种分别判失败和忽略。
   - Task 2 的 `test_nested_only_class_counts_inner_reports`、`test_parameterized_invocations_count`、`test_it_class_left_in_test_source_set_fails`、`test_ci_dependency_checkouts_are_ignored`。
3. **admin-web 碰上旧版 ai**：
   - ai 退回 2.1.4 后，类型列表里还会有 `MINIO`。
   - 期望：“文件存储”页照常打开，MinIO 被过滤掉，不报错。
   - Task 13 的 `decodeStorageCapabilities drops MINIO from an older ai`。
4. **Keycloak HTTPS 测试改了 JVM 默认 TLS 设置**：
   - 没换回来的话，同一个 JVM 里后面的测试会悄悄信任测试根证书。
   - Task 7 的 `KeycloakTlsContainerIT` 在 `@AfterAll` 里断言：`SSLContext.getDefault()` 与 `HttpsURLConnection.getDefaultSSLSocketFactory()` 都换回了原来的对象。
5. **Seata 探针子 JVM 的库口令出现在命令行**：
   - 子进程的命令行会出现在进程列表里，测试失败时还可能进 CI 日志。
   - 期望：口令经环境变量传，命令行里没有。
   - Task 6 的 `SeataDubboPostgresqlIT` 断言两个子进程的命令行不含任何 `TestSecrets` 生成的值。

---

### Task 1: 准备：台账、版本核对与镜像摘要

**Files:**
- Create: `kellen-workspace/.superpowers/sdd/2026-12-09-container-integration-tests/progress.md`（被忽略，不提交）
- Create: `$TW/logs/`、`$TW/backup/`

**Interfaces:**
- Produces：
  - 台账里的镜像表，每项一行“仓库名、版本、多架构摘要”。Task 2 的 `TestImages` 与 Task 19 的 rag 工作流照抄。
  - Seata 用哪个版本，PostgreSQL 的小版本。
  - 各仓库开工时 main 的 HEAD（记作该仓库的 `BASE`）。

- [ ] **Step 1: 建台账与工作目录**

台账第一行写 `# SDD ledger — plan: docs/superpowers/plans/2026-12-09-container-integration-tests.md`。各仓库先 `git fetch`，确认工作区干净、在 main 上、不落后于远端，再记下 HEAD。

- [ ] **Step 2: 只读核对 NAS 上的版本**

```bash
ssh -o BatchMode=yes qw-nas "sudo -n docker ps --format '{{.Image}}'" \
  | grep -E 'postgres|rocketmq|nacos|seata|keycloak|openbao|neo4j|qdrant' | sort -u | M
```
Expected：
- PostgreSQL 是 18.x（记下小版本）；
- RocketMQ 5.5.x，Nacos v3.3.0，Seata 2.7.0，Keycloak 26.8.2，OpenBao 2.7.3；
- Neo4j 5.26.33-community，Qdrant v1.20.0。

除 PostgreSQL 的小版本与 Seata 外，任一项与设计稿镜像表不一致，就停下回报。

- [ ] **Step 3: 定 Seata 版本**

设计稿要求先核对 NAS 镜像的来源。看 Step 2 输出里 NAS 的 Seata 镜像出自哪个仓库，再查那个仓库有没有 2.7.0：

```bash
crane ls <NAS 镜像的仓库名> | grep -cx '2.7.0'
```
- 输出 `1`，且这个仓库公开可拉：用它的 2.7.0。
- 否则用 `apache/seata-server:2.6.0`（与客户端同版本），`TestImages` 的注释里写明与 NAS 的差异。

- [ ] **Step 4: 取多架构摘要**

```bash
for r in postgres:<小版本> apache/rocketmq:5.5.0 nacos/nacos-server:v3.3.0 apache/seata-server:<Step 3> \
         quay.io/keycloak/keycloak:26.8.2 openbao/openbao:2.7.3 rustfs/rustfs:1.0.7 \
         neo4j:5.26.33-community qdrant/qdrant:v1.20.0; do
  printf '%s %s ' "$r" "$(crane digest "$r")"
  crane manifest "$r" | python3 -c 'import json,sys; m=json.load(sys.stdin); print(sorted({p["platform"]["os"]+"/"+p["platform"]["architecture"] for p in m.get("manifests",[])}))'
done
```
Expected：
- 每项都是多架构清单，至少含 `linux/amd64` 与 `linux/arm64`；
- OpenBao 的摘要与 utils `OpenBaoContainerIT` 里现有的一致。不一致就停下查原因。

- [ ] **Step 5: 记台账**

镜像表、Seata 结论、各仓库的 `BASE`。

### Task 2: utils：手动触发、integrationTest 套件、汇总检查、fleet-test-support 骨架

**Files:**
- Modify: `utils/.github/workflows/ci.yml`
  - 先在 main 上单独提交，只加 `workflow_dispatch:`；
  - 再在分支上替换“Container test summary”。
- Create: `utils/scripts/check-integration-tests.py`、`utils/scripts/tests/test_check_integration_tests.py`
- Modify: `utils/settings.gradle`（`include 'fleet-test-support'`）
- Modify: `utils/build.gradle`
  - 加根项目的 `integrationTest` 套件；
  - `check` 依赖 `:fleet-test-support:check`；
  - `publishToMavenLocal` 依赖 `:fleet-test-support:publishToMavenLocal`。
- Modify: `utils/fleet-identity/build.gradle`（加 `integrationTest` 套件）
- Move（`git mv`）：
  - `utils/src/test/java/com/kellen/security/oauth2/{KeycloakContainerIT,KeycloakEndToEndTestSupport}.java` → `utils/src/integrationTest/java/com/kellen/security/oauth2/`；
  - `utils/src/test/resources/keycloak/github-dev-realm.json` → `utils/src/integrationTest/resources/keycloak/`；
  - `utils/fleet-identity/src/test/java/com/kellen/security/identity/openbao/OpenBaoContainerIT.java` → `utils/fleet-identity/src/integrationTest/java/com/kellen/security/identity/openbao/`。
- Create: `utils/fleet-test-support/build.gradle`
- Create: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/{TestImages,TestSecrets,FleetImageNameSubstitutor}.java`
- Create: `utils/fleet-test-support/src/main/resources/testcontainers.properties`
- Test: `utils/fleet-test-support/src/test/java/com/kellen/test/containers/{TestImagesTest,TestSecretsTest,FleetImageNameSubstitutorTest}.java`

**Interfaces:**
- Consumes：Task 1 的镜像表。
- Produces：
  - `python3 scripts/check-integration-tests.py [仓库根，默认当前目录]`：
    - 退出码 0 表示通过，1 表示不通过；
    - 每个 IT 类打印一行 `<类名>: tests=N skipped=0 failures=0 errors=0`；
    - 不通过时，往 stderr 每个问题写一行：缺报告、有跳过、有失败或错误、用例数为 0、放错源码集、整个仓库没有 IT。
  - 报告的规则：
    - `<模块>/src/integrationTest/java/<包路径>/<类>IT.java` 对应 `<模块>/build/test-results/integrationTest/TEST-<包>.<类>IT.xml`；
    - 外层类与 `TEST-<包>.<类>IT$*.xml`（嵌套类）的计数合在一起算；
    - 名字以 `.` 开头的目录、`build`、`.gradle`、`node_modules` 都不扫。
  - `enum TestImages { POSTGRESQL, ROCKETMQ, NACOS, SEATA, KEYCLOAK, OPENBAO, RUSTFS; String reference(); DockerImageName imageName(); }`：`reference()` 是 `仓库名:版本@sha256:摘要`。
  - `final class TestSecrets`：
    - `static String password()`：32 位字母数字，`SecureRandom`；
    - `static String token(int bytes)`：Base64 编码的随机字节；
    - `static String name(String prefix)`：前缀加 12 位小写十六进制，可作桶名、用户名、主题名；
    - `static void assertAbsent(String text)`：`password()`、`token()` 发出过的任何值出现在 `text` 里就抛 `AssertionError`，消息里不带那个值。`name()` 不算机密，不登记。
  - `FleetImageNameSubstitutor extends ImageNameSubstitutor`：
    - 环境变量 `FLEET_TEST_REGISTRY_PREFIX` 为空时，原样返回；
    - 不为空时，改成 `<前缀>/<去掉原镜像仓库主机的仓库名>:<版本>@<摘要>`；
    - 由 classpath 上的 `testcontainers.properties` 一行 `image.substitutor=com.kellen.test.containers.FleetImageNameSubstitutor` 注册。

- [ ] **Step 1: main 上补 `workflow_dispatch`**

在 `on:` 下加一行 `workflow_dispatch:`，提交 `ci: 允许手动触发 CI`。fetch 后推 main，读回这个提交的 CI。
Expected：`rc=0`。

- [ ] **Step 2: 开分支 `$BR`**

- [ ] **Step 3: 写汇总检查的失败测试**

`scripts/tests/test_check_integration_tests.py` 用临时目录造源码和报告，再用 `importlib` 载入脚本。用例：
- `test_passing_report_prints_counts`
- `test_missing_report_fails`
- `test_skipped_case_fails`
- `test_zero_tests_fails`
- `test_failures_or_errors_fail`
- `test_nested_only_class_counts_inner_reports`：外层没有报告、`$Inner` 报告 tests=2，判通过并打印 tests=2
- `test_parameterized_invocations_count`：一个方法 4 次调用、报告 tests=4，判通过
- `test_it_class_left_in_test_source_set_fails`
- `test_ci_dependency_checkouts_are_ignored`：`.ci-utils/src/integrationTest/java/x/FooIT.java` 没有报告，不影响结果
- `test_subproject_reports_are_found`：`fleet-identity/src/integrationTest/...` 对应 `fleet-identity/build/test-results/integrationTest/`
- `test_repository_without_it_classes_fails`

- [ ] **Step 4: 运行，确认失败**

Run: `cd $G/utils && python3 -m unittest discover -s scripts/tests -v`
Expected：FAIL，找不到脚本。

- [ ] **Step 5: 实现 `scripts/check-integration-tests.py`**

只用标准库，`main(root: Path) -> int`。报告用 `xml.etree.ElementTree` 读 `testsuite` 的属性，不用正则。

- [ ] **Step 6: 运行，确认通过**

同 Step 4。Expected：11 个用例全部 OK。

- [ ] **Step 7: 写 fleet-test-support 的失败测试**

- `TestImagesTest`：
  - `everyImageIsPinnedToVersionAndDigest`：每个 `reference()` 都匹配 `^[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$`；
  - `versionsMatchSpec`：POSTGRESQL 以 `18.` 开头；ROCKETMQ `5.5.0`；NACOS `v3.3.0`；SEATA 取 Task 1 结论；KEYCLOAK `26.8.2`；OPENBAO `2.7.3`；RUSTFS `1.0.7`；
  - `imageNameKeepsDigest`：`imageName().asCanonicalNameString()` 含 `@sha256:`。
- `TestSecretsTest`：
  - `passwordsAreLongAndDistinct`：32 位、只有字母数字，1000 次不重复；
  - `tokenDecodesToRequestedBytes`；
  - `namesAreBucketSafe`：匹配 `^[a-z0-9-]{3,63}$`，并以前缀开头；
  - `assertAbsentNeverEchoesTheValue`：含口令的文本抛 `AssertionError`，消息里没有口令；干净文本通过。
- `FleetImageNameSubstitutorTest`（用包内可见的构造函数注入环境）：
  - `unchangedWithoutPrefix`；
  - `dockerHubImageGetsPrefix`：`postgres` → `<前缀>/postgres`；
  - `quayImageDropsRegistryHost`：`quay.io/keycloak/keycloak` → `<前缀>/keycloak/keycloak`；
  - `ryukImageGetsPrefix`：`testcontainers/ryuk` → `<前缀>/testcontainers/ryuk`；
  - `digestIsKept`；
  - `registeredForTestcontainers`：classpath 的 `testcontainers.properties` 含注册行。`TestcontainersConfiguration.getInstance().getImageSubstitutorClassName()` 是公开 API 的话，再断言它返回本类全名。

- [ ] **Step 8: 运行，确认失败**

Run: `./gradlew :fleet-test-support:test`
Expected：FAIL，子项目或类不存在。

- [ ] **Step 9: 实现骨架**

- `fleet-test-support/build.gradle`：
  - 插件：`java-library`、`maven-publish`、`io.spring.dependency-management`；
  - `group = 'com'`，`version = '1.0.0'`；
  - BOM 导入与发布块（`versionMapping`、`privateRelease` 仓库）照 fleet-identity 的写法。
  - 依赖：
    - `api`：
      - `org.testcontainers:testcontainers`、`org.testcontainers:testcontainers-junit-jupiter`、`org.testcontainers:testcontainers-postgresql`
      - `com.github.dasniko:testcontainers-keycloak:${rootProject.testcontainersKeycloakVersion}`
      - `org.junit.jupiter:junit-jupiter-api`、`org.assertj:assertj-core`
      - `org.flywaydb:flyway-core`、`org.springframework:spring-jdbc`
    - `runtimeOnly`：`org.flywaydb:flyway-database-postgresql`、`org.postgresql:postgresql`
    - 测试：`spring-boot-starter-test`
  - 不依赖 utils 和 fleet-identity。
- 根项目和 fleet-identity 的 `integrationTest` 套件：
  - 套件依赖：`implementation project()`、`implementation project(':fleet-test-support')`；`integrationTestImplementation`、`integrationTestRuntimeOnly` 分别继承 `testImplementation`、`testRuntimeOnly`（写法同 Task 15 Step 2），测试依赖与 fleet-identity 的 testFixtures 随之带上。
  - `targets.all.testTask`：`maxParallelForks = 1`，`shouldRunAfter(tasks.named('test'))`；根项目再加 `shouldRunAfter(tlsTest)`。
  - `check` 依赖 `testing.suites.integrationTest`。
  - 并发：utils 现有的 `fleetTestPorts` 构建服务对所有 `Test` 任务生效，新套件自动排队，不用另加。
- 移过去的两个 IT 原样能编译，不改主代码的依赖范围。
- fleet-test-support 自己也加 `integrationTest` 套件，供 Task 3 起的容器测试用。

- [ ] **Step 10: 本机验证**

```bash
cd $G/utils && ./gradlew :fleet-test-support:test > $TW/logs/u-fts-test.log 2>&1; echo rc=$?
./gradlew clean build > $TW/logs/u-build.log 2>&1; echo rc=$?
grep -hoE 'tests="[0-9]+" skipped="[0-9]+"' build/test-results/integrationTest/TEST-*.xml fleet-identity/build/test-results/integrationTest/TEST-*.xml
```
Expected：两个 `rc=0`；两个报告里 tests 与 skipped 相等（本机跳过）。

- [ ] **Step 11: 改 CI**

- 删掉“Container test summary”，在“TLS integration tests”之后加三步：
  - `Integration tests`：`./gradlew integrationTest`
  - `Integration test summary`：`python3 scripts/check-integration-tests.py`
  - `Integration test summary checker`：`python3 -m unittest discover -s scripts/tests -v`
- “Upload test reports”的路径加上三个模块的 `build/reports/tests/integrationTest/` 与 `build/test-results/integrationTest/`。
- job 加 `timeout-minutes: 30`。

- [ ] **Step 12: 提交并在分支 CI 上看**

两个提交：
- `feat(fleet-test-support): 新子项目：镜像目录、随机凭据、镜像地址改写`
- `test: 加 integrationTest 套件与汇总检查，两个容器测试移进套件`

推 `$BR`，按 Global Constraints 的写法在 `$BR` 上触发 CI 并读回。
Expected：`rc=0`；汇总行有 `KeycloakContainerIT: tests=3 skipped=0 failures=0 errors=0` 与 `OpenBaoContainerIT: tests=8 skipped=0 failures=0 errors=0`。

### Task 3: utils 探针：RocketMQ、Nacos、RustFS（闸门）

**Files:**
- Create: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/{SharedRocketMq,SharedNacos,SharedRustFs}.java`
- Create: `utils/fleet-test-support/src/integrationTest/java/com/kellen/test/containers/{SharedRocketMqIT,SharedNacosIT,SharedRustFsIT}.java`
- Modify: `utils/fleet-test-support/build.gradle`
  - 只加 `integrationTest` 套件的依赖：`rocketmq-client`、`nacos-client`、AWS SDK v2 BOM 2.60.2 的 `s3` 与 `apache-client`、`x-file-storage-core` 2.3.0；
  - rocketmq-client、nacos-client 的版本与 utils 根项目解析到的一致。

**Interfaces:**
- Consumes：`TestImages`、`TestSecrets`（Task 2）。
- Produces（三者都是每个 JVM 一份，静态懒启动，线程安全，不开 reuse，由 Ryuk 清理；`static String logs()` 返回容器日志供断言）：
  - `SharedRocketMq.shared() -> RocketMqConnection(String nameServer, String accessKey, String secretKey)`
    - namesrv 与 broker 在同一个 Docker 网络里；
    - broker 的 `brokerIP1=127.0.0.1`、`listenPort=P`。P 是一个空闲端口，宿主上同号映射；
    - ACL 2.0 开，自动建主题开；
    - `nameServer` 是 `127.0.0.1:<映射后的 9876>`。
  - `SharedNacos.shared() -> NacosConnection(String serverAddr, int grpcPortOffset, String username, String password)`
    - 单机模式，鉴权开；令牌密钥与身份键值随机；
    - 管理员口令经 `POST /nacos/v3/auth/user/admin` 初始化；
    - `grpcPortOffset` 是映射后的 9848 减映射后的 8848，可以为负。
  - `SharedRustFs.shared() -> RustFsConnection(String endpoint, String accessKey, String secretKey, String region)`
    - `endpoint` 是 `http://127.0.0.1:<映射后的 9000>`，`region` 是 `us-east-1`；
    - 网页控制台关，等 `/health/ready` 就绪。

- [ ] **Step 1: 写三个 IT，实现先放桩**

三个类都标 `@Testcontainers(disabledWithoutDocker = true)`。三个 `shared()` 先抛 `UnsupportedOperationException`。
- `SharedRocketMqIT`：
  - `messageReachesConsumerThroughRegisteredBrokerAddress`：带 `AclClientRPCHook` 的生产者发到 `TestSecrets.name("it-")` 主题，消费者在 60 秒的总时限内收到，内容一致；
  - `wrongSecretIsRejected`：错的密钥发送失败；
  - `containerLogsCarryNoSecret`：`TestSecrets.assertAbsent(SharedRocketMq.logs())`。
- `SharedNacosIT`：
  - `instanceRegisteredWithAuthIsDiscoverable`：客户端属性带 `serverAddr`、账号口令，以及 `nacos.server.grpc.port.offset` = `grpcPortOffset`。注册一个实例，30 秒总时限内查得到；
  - `wrongPasswordIsRejected`；
  - `containerLogsCarryNoSecret`。
- `SharedRustFsIT`：
  - `fileStorageRoundTripWithPresignedGet`：
    - 用 AWS SDK v2 建 `S3Client` 和 `S3Presigner`：路径式访问、`endpointOverride`、静态凭据；
    - 包进 `AmazonS3V2FileStorageClientFactory.AmazonS3V2Client`（`setClient`、`setPresigner`），交给 `AmazonS3V2FileStorage`；
    - 经 `FileStorageService` 依次做：上传、存在、生成 GET 预签名地址并用 `HttpClient` 读回原文、删除、不存在。
  - `anonymousAndTamperedRequestsAreDenied`：不带签名的 GET，与改过 `X-Amz-Signature` 的预签名地址，都返回 403。
  - `sdkDefaultChecksumUploadIsAccepted`：SDK 默认的 `requestChecksumCalculation` 下 `putObject` 成功。
  - `containerLogsCarryNoSecret`。

- [ ] **Step 2: 分支 CI 看它红**

提交 `test(fleet-test-support): RocketMQ、Nacos、RustFS 探针测试（实现为桩）`，推送并触发。
Expected：
- `rc` 不为 0，失败在“Integration test summary”；
- 三个 `Shared*IT` 行的 failures 或 errors 大于 0；
- Keycloak、OpenBao 两行照常通过。

这一步同时证明：新套件在 CI 上真的跑了，汇总检查也拦得住失败。

- [ ] **Step 3: 读 NAS broker 的鉴权键名**

只读键名，不读值：

```bash
ssh -o BatchMode=yes qw-nas "sudo -n docker ps --format '{{.Names}}'" | grep -i broker | M
```
找到 broker 容器后，在 NAS 上用临时容器读它的配置文件，只输出键名里含 `auth`、`acl`、`Credentials` 的那几个键。

- [ ] **Step 4: 实现 `SharedRocketMq`**

- 两个 `GenericContainer`：namesrv 跑 `sh mqnamesrv`；broker 跑 `sh mqbroker -n <namesrv 别名>:9876 -c <配置>`。
- broker 的配置用 `withCopyToContainer` 写入：键名照 Step 3，值用 `TestSecrets`。
- 就绪条件：两个容器的日志都出现 boot success，总时限 120 秒。

- [ ] **Step 5: 实现 `SharedNacos`**

- 环境变量：`MODE=standalone`、`NACOS_AUTH_ENABLE=true`、`NACOS_AUTH_TOKEN=TestSecrets.token(32)`、`NACOS_AUTH_IDENTITY_KEY`、`NACOS_AUTH_IDENTITY_VALUE`。
- 暴露 8848、9848。
- 就绪接口以 3.3.0 的文档为准；就绪后初始化管理员口令。

- [ ] **Step 6: 实现 `SharedRustFs`**

- 环境变量：`RUSTFS_ACCESS_KEY`、`RUSTFS_SECRET_KEY` 随机生成，`RUSTFS_CONSOLE_ENABLE=false`。
- 暴露 9000，用 `Wait.forHttp("/health/ready").forPort(9000)` 等就绪。

- [ ] **Step 7: 分支 CI 看它绿**

提交 `feat(fleet-test-support): RocketMQ、Nacos、RustFS 共用容器`，推送并触发。
Expected：`rc=0`；`SharedRocketMqIT: tests=3`、`SharedNacosIT: tests=3`、`SharedRustFsIT: tests=4`，skipped、failures、errors 都是 0。

- [ ] **Step 8: 闸门**

三件都绿：台账记“探针通过”，记下各自的启动耗时，继续。

哪件经系统排查后仍不行，就停下，用选择对话框问维护者。选项至少有：
- RustFS 不行：按设计稿换 SeaweedFS 再试；
- RocketMQ 或 Nacos 不行：说明卡在哪，给出可选做法；
- 本项暂缓，其余继续。

默认上传校验和不兼容时，不算闸门失败。这时：
- `sdkDefaultChecksumUploadIsAccepted` 改名为 `checksumWhenRequiredUploadIsAccepted`，客户端设 `requestChecksumCalculation(WHEN_REQUIRED)`；
- Task 4、Task 10 的客户端照同样设置；
- 台账记 `Ruling:`。

### Task 4: utils：删 MinIO，S3 兼容走 AWS SDK v2

**Files:**
- Modify: `utils/build.gradle`
  - 删 `minioVersion` 与 `api "io.minio:minio:…"`；
  - `x-file-storage-spring` 换成 `x-file-storage-core`；
  - BOM 导入 `software.amazon.awssdk:bom:2.60.2`；
  - `api 'software.amazon.awssdk:s3'`（排除 `netty-nio-client`），`api 'software.amazon.awssdk:apache-client'`。
- Modify: `utils/src/main/java/com/kellen/storage/PrivateObjectStorageService.java`
- Delete: `utils/src/main/java/com/kellen/storage/ObjectStorageConfig.java`（12-09 核对：它没有登记在自动装配清单里）
- Delete: `utils/src/test/java/com/kellen/storage/{ObjectStorageConfigTest,MinioStorageSmokeTest}.java`
- Modify: `utils/src/test/java/com/kellen/storage/{PrivateObjectStorageServiceTest,OssSpecificCodeRemovedTest}.java`
- Create: `utils/src/integrationTest/java/com/kellen/storage/S3CompatibleStorageIT.java`

**Interfaces:**
- Consumes：`SharedRustFs`、`TestSecrets`（Task 3）。
- Produces（ai 在 Task 10 用）：
  - `new PrivateObjectStorageService(FileStorageService files)`：不再是 Spring bean。
  - 支持三种平台：`AmazonS3V2FileStorage`、`AliyunOssFileStorage`、`TencentCosFileStorage`。
  - `createUploadPolicy(...)` 对 S3 兼容平台抛 `UnsupportedOperationException`，消息含“不支持”。这个判断写在 `try` 之前，不会被包成“无法生成对象存储上传策略”。
  - utils 的 `api` 对外带出 `software.amazon.awssdk:s3`、`apache-client` 与 `x-file-storage-core`。

- [ ] **Step 1: 记依赖树基线**

```bash
cd $G/utils && ./gradlew -q dependencies --configuration runtimeClasspath > $TW/logs/u-deps-before.txt
```

- [ ] **Step 2: 写失败的测试**

- `PrivateObjectStorageServiceTest`：
  - `s3CompatibleUploadPolicyIsUnsupported`：
    - 默认平台是一个 `AmazonS3V2FileStorage`，它的客户端指向 `http://127.0.0.1:9`，不会真被调用；
    - 断言 `createUploadPolicy(...)` 抛 `UnsupportedOperationException`，消息含“不支持”。
  - `s3CompatiblePlatformIsConfigured`：`configured()` 为 true。
  - 原来两个 MinIO 用例（非表单签名）改用 S3 兼容平台，断言不变。
  - 只测 MinIO 表单签名的那个用例删掉。
- `OssSpecificCodeRemovedTest` 按新边界改写，保留它原来守着的其余断言：
  - `minioIsNotOnTheClasspath`：`Class.forName("io.minio.MinioClient")` 抛 `ClassNotFoundException`；
  - `springAssemblyIsGone`：`com.kellen.storage.ObjectStorageConfig` 不存在；
  - `adapterIsNotASpringBean`：`PrivateObjectStorageService` 没有 `@Service`。

- [ ] **Step 3: 运行，确认失败**

Run: `./gradlew test --tests 'com.kellen.storage.*'`
Expected：FAIL，原因是编译错误或上面的断言不成立。

- [ ] **Step 4: 改依赖与实现**

- `configured()`、`requiredStorage()`、`basePath()` 里的 `MinioFileStorage` 换成 `AmazonS3V2FileStorage`。
- `createUploadPolicy` 里删掉 MinIO 分支和 `minioUploadHost`，在 `requiredStorage(platform())` 之后、`try` 之前加 S3 兼容的“不支持”判断。
- COS 分支与 OSS 那段一字不动。
- 删 `import io.minio.PostPolicy` 和 `@Service`。

- [ ] **Step 5: 运行，确认通过，并核对依赖树**

```bash
./gradlew test --tests 'com.kellen.storage.*' > $TW/logs/u-storage-test.log 2>&1; echo rc=$?
./gradlew -q dependencies --configuration runtimeClasspath > $TW/logs/u-deps-after.txt
grep -cE 'io\.minio|netty-nio-client|x-file-storage-spring' $TW/logs/u-deps-after.txt
diff $TW/logs/u-deps-before.txt $TW/logs/u-deps-after.txt | grep -E '^[<>]' | sed -E 's/[| \\+-]+//' | sort -u | head -60
```
Expected：
- `rc=0`，计数为 0；
- diff 里删掉的只有 MinIO 客户端及其独有的传递依赖，和 X File Storage 的 Spring 集成；
- 新增的只有 AWS SDK v2 的模块。

有别的依赖被带掉，查明是否有代码在用；在用就显式声明。

- [ ] **Step 6: 写 `S3CompatibleStorageIT`**

类上标 `@Testcontainers(disabledWithoutDocker = true)`。一例 `storageRoundTripOnRustFs`（补充 19），按顺序断言：
1. 建一个随机名的桶；写入之前先断言平台的桶就是本次生成的那个（代替原来“桶名必须是 kellen-github-dev”的保护）；
2. `putObject` 之后 `verifyObjectExists` 通过；
3. `signedViewUri` 读回的内容与上传一致；
4. 不带签名的 GET、改过 `X-Amz-Signature` 的签名地址，都返回 403；
5. 经 `FileStorageService` 删除后，`verifyObjectExists` 抛 `IllegalArgumentException`，消息是“文件尚未上传成功”。

- [ ] **Step 7: 分支 CI**

提交 `feat!: 删 MinIO，S3 兼容存储改用 AWS SDK v2，去掉没人用的 Spring 装配`，推送并触发。
Expected：`rc=0`；`S3CompatibleStorageIT: tests=1 skipped=0 failures=0 errors=0`。提交前跑 Global Constraints 里的 OSS、COS 核对。

### Task 5: utils：PostgreSQL 共用容器与夹具，5 例移进 integrationTest

**Files:**
- Create: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/{SharedPostgres,PostgresqlSchemaFixture}.java`
- Create: `utils/fleet-test-support/src/integrationTest/java/com/kellen/test/containers/SharedPostgresIT.java`
- Move: 补充 17 表里 utils 的 PostgreSQL 那几行（4 个类）
- Create: `utils/src/integrationTest/java/com/kellen/config/datasource/NativeDynamicDataSourceSeataIT.java`
- Modify: `utils/src/test/java/com/kellen/config/datasource/NativeDynamicDataSourceTest.java`（删 Seata 代理那 1 例）

**Interfaces:**
- Consumes：`TestImages.POSTGRESQL`、`TestSecrets`。
- Produces（Task 6、Task 10–20 用）：
  - `SharedPostgres.shared() -> PostgresConnection(String jdbcUrl, String username, String password)`：
    - 库名 `fleet_pg_test_container`，满足夹具的库名守卫；
    - 用户名 `fleet_test`，口令随机。
  - `SharedPostgres.createDatabase(String name) -> String`：在同一个容器里建库，返回它的 JDBC 地址。Seata 的两个业务库用它建。
  - `com.kellen.test.containers.PostgresqlSchemaFixture`：
    - public abstract 类，以 message 那份为准；
    - protected 方法原样：`createIsolatedSchema`、`removeOnlyOwnSchema`、`script(Resource)`、`migrate(String)`、`appliedVersions()`、`columns(String)`、`strings(String)`、`execute(String)`、`number(String)`；
    - 连接信息改从 `SharedPostgres.shared()` 取，库名守卫、版本守卫、每个测试独占 schema 都不变。
- Spring 上下文测试用 `@DynamicPropertySource` 接 `SharedPostgres`。不用 `@Container`：它会在类结束时停掉共用容器。

- [ ] **Step 1: 写 `SharedPostgresIT`，实现先放桩**

- `eachTestGetsItsOwnSchema`：继承夹具，两个用例各在自己的 schema 里建同名表，互不冲突；
- `createdDatabaseIsReachable`；
- `containerLogsCarryNoSecret`。

- [ ] **Step 2: 分支 CI 看它红**

Expected：`SharedPostgresIT` 行有 errors。

- [ ] **Step 3: 实现 `SharedPostgres` 与夹具**

镜像用 `TestImages.POSTGRESQL.imageName().asCompatibleSubstituteFor("postgres")`。

- [ ] **Step 4: 移动 4 个类，拆出 `NativeDynamicDataSourceSeataIT`**

- 每个类：删掉 `FLEET_PG_TEST_*` 开关和启用条件，类上标 `@Testcontainers(disabledWithoutDocker = true)`，连接信息改从 `SharedPostgres` 取。
- 本机跑 `./gradlew clean build`，Expected `rc=0`。

- [ ] **Step 5: 分支 CI 看它绿**

提交 `test: utils 的 PostgreSQL 测试改在 CI 起容器`，推送并触发。
Expected：
- `FreshDatabaseStartupIT: tests=1`
- `FlywayMybatisOrderingIT: tests=1`
- `PostgresqlContractIT: tests=2`
- `NativeDynamicDataSourceSeataIT: tests=1`
- `SharedPostgresIT: tests=3`

全部 skipped、failures、errors 为 0。

### Task 6: utils：RocketMQ 与 Seata 的测试迁移

**Files:**
- Move: `RocketMqLiveTest` → `RocketMqIT`；`SeataDubboPostgresqlLiveContractTest` → `SeataDubboPostgresqlIT`；`SeataProbeNode` 跟着移（见补充 17）
- Create: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/SharedSeata.java`

**Interfaces:**
- Consumes：`SharedRocketMq`（Task 3）、`SharedPostgres.createDatabase`（Task 5）。
- Produces：`SharedSeata.shared() -> SeataConnection(String grouplist)`。TC 用 file 模式，`grouplist` 是 `127.0.0.1:<映射后的 8091>`。

- [ ] **Step 1: `RocketMqIT`**

- 连接属性从 `SharedRocketMq` 取。
- 主题常量 `TOPIC`、`ORDERLY_TOPIC` 改成每次运行用 `TestSecrets.name("utils-it-")` 生成。
- 5 例全部保留：“错误密钥被拒”照旧要求 ACL 真的开着；“延时”那例用有总时限的条件等待，不用 `sleep`。

- [ ] **Step 2: `SharedSeata` 与 `SeataDubboPostgresqlIT`**

- 两个业务库用 `SharedPostgres.createDatabase` 建，表与 `undo_log` 照原测试建。
- 两个探针 JVM：`service.default.grouplist` 取 `SharedSeata`，库的地址、账号、口令经环境变量传入。
- 去掉 `SeataProbeNode` 里的 `FLEET_SEATA_LIVE` 开关。
- 原用例里加一组断言（Review Focus 5）：两个子进程的完整命令行，都通过 `TestSecrets.assertAbsent`。

- [ ] **Step 3: 分支 CI**

提交 `test: RocketMQ 与 Seata 的测试改在 CI 起容器`，推送并触发。
Expected：`RocketMqIT: tests=5`、`SeataDubboPostgresqlIT: tests=1`，skipped、failures、errors 都是 0。

### Task 7: utils：Keycloak 随机密钥与 HTTPS；退役 KeycloakLiveTest

**Files:**
- Move: `utils/src/integrationTest/resources/keycloak/github-dev-realm.json` → `utils/fleet-test-support/src/main/resources/fleet-test-support/keycloak/github-dev-realm.json`
- Create: `utils/fleet-test-support/src/main/java/com/kellen/test/containers/SharedKeycloak.java`
- Create: `utils/fleet-test-support/src/test/java/com/kellen/test/containers/RealmTemplateTest.java`
- Create: `utils/fleet-test-support/src/integrationTest/java/com/kellen/test/containers/SharedKeycloakIT.java`
- Modify: `utils/fleet-identity/src/testFixtures/java/com/kellen/security/identity/TestPki.java`
- Test: `utils/fleet-identity/src/test/java/com/kellen/security/identity/TestPkiTlsServerTest.java`
- Modify: `utils/src/integrationTest/java/com/kellen/security/oauth2/KeycloakContainerIT.java`
- Create: `utils/src/integrationTest/java/com/kellen/security/oauth2/KeycloakTlsContainerIT.java`
- Delete: `utils/src/test/java/com/kellen/security/oauth2/KeycloakLiveTest.java`

**Interfaces:**
- Consumes：`KeycloakEndToEndTestSupport` 现有接口：`register(DynamicPropertyRegistry, Supplier<String> issuer, Supplier<String> aiClientSecret)`、`abstract Account account()`、`record Account(issuer, username, password, userId, gatewayClientSecret)`。
- Produces：
  - `TestPki.issueTlsServer(List<String> dnsNames, List<String> ipAddresses) -> IssuedIdentity`：
    - 由根 CA 直接签，SAN 就是给的 DNS 名与 IP；
    - EKU 为 serverAuth；
    - 有效期与根证书相同；
    - 私钥是 PKCS#8。
  - `SharedKeycloak.shared() -> KeycloakConnection(String issuer, String gatewayClientSecret, String aiClientSecret, String userAdminClientSecret, String testUsername, String testPassword, String testUserId)`：
    - realm `github-dev`，issuer 是 `http://localhost:<端口>/realms/github-dev`；
    - 测试用户名与编号沿用 `fleet-live-test`、`live-test-0001`。
  - `SharedKeycloak.startTls(String certificatePem, String privateKeyPem) -> TlsKeycloak`：
    - `record TlsKeycloak(KeycloakConnection connection) implements AutoCloseable`；
    - issuer 走 `https://localhost:<端口>`；
    - 每次调用起一个新容器，不共用。
  - user 在 Task 16 用 `userAdminClientSecret`。

- [ ] **Step 1: TestPki 的失败测试**

`TestPkiTlsServerTest`：
- `rootSignsServerCertificateForLocalhost`：
  - 签发者是根证书，用根公钥验签通过；
  - SAN 含 DNS `localhost` 和 IP `127.0.0.1`；
  - EKU 含 `1.3.6.1.5.5.7.3.1`；
- `pkixAcceptsChainWithRootAsTrustAnchor`。

Run: `./gradlew :fleet-identity:test --tests '*TestPkiTlsServerTest'`。Expected：FAIL，方法不存在。

- [ ] **Step 2: 实现 `issueTlsServer`，运行，确认通过**

Expected：2 个用例通过；`./gradlew :fleet-identity:test` 全过。

- [ ] **Step 3: realm 模板的失败测试**

`RealmTemplateTest`：
- `secretsAreOnlyPlaceholders`：每个客户端的 `secret`、用户凭据的 `value`，都只能是 `${REALM_…}` 占位符；
- `userAdminClientMatchesTerraform`：
  - `github-user-admin` 是机密客户端，开服务账号，关标准流程与直接授权；
  - 服务账号的 `realm-management` 角色正好是 `manage-users`、`view-users`；
  - 默认作用域与 `ops/github-dev/keycloak/terraform` 里的定义一致。

运行，Expected：FAIL。

- [ ] **Step 4: 改 realm，运行，确认通过**

- 写入补充 4 的四个占位符，加上 `github-user-admin`。
- terraform 里 `kc-admin-api` 如果是自定义作用域，realm 里照 terraform 一并定义。

- [ ] **Step 5: `SharedKeycloak` 与 `SharedKeycloakIT`**

- 镜像取 `TestImages.KEYCLOAK.reference()`，导入模板 realm，四个占位符的环境变量用 `TestSecrets` 生成。
- HTTPS 版：把证书与私钥拷进容器，设 `KC_HTTPS_CERTIFICATE_FILE`、`KC_HTTPS_CERTIFICATE_KEY_FILE`，暴露 8443。
- `SharedKeycloakIT`：
  - `testUserGetsTokenThroughGatewayClient`；
  - `containerLogsCarryNoSecret`。

- [ ] **Step 6: `KeycloakContainerIT` 改用 `SharedKeycloak`，新增 `KeycloakTlsContainerIT`**

`KeycloakTlsContainerIT`：
- `@BeforeAll`：
  - `TestPki.create(...)` 后签 `issueTlsServer(List.of("localhost"), List.of("127.0.0.1"))`；
  - PEM 文本用 `IssuedIdentity.writeTo` 写到临时目录再读回；
  - 起 `startTls`；
  - 记下原来的 `SSLContext.getDefault()` 与 `HttpsURLConnection.getDefaultSSLSocketFactory()`；
  - 换成信任“JDK 默认信任库加测试根证书”的上下文。
- `@AfterAll`：
  - 换回原对象，并断言换回的就是原对象（Review Focus 4）；
  - 关掉容器。
- 继承合约基类的 3 例。

删 `KeycloakLiveTest`，以及所有 `FLEET_KC_TEST_*` 引用。

- [ ] **Step 7: 分支 CI**

提交 `test: Keycloak 测试改用随机密钥，HTTPS 下再跑一遍合约；退役 KeycloakLiveTest`，推送并触发。
Expected：`KeycloakContainerIT: tests=3`、`KeycloakTlsContainerIT: tests=3`、`SharedKeycloakIT: tests=2`，skipped、failures、errors 都是 0。

### Task 8: utils 收尾：OpenBao、文档、版本、跳过演示、三连绿、合入、发布

**Files:**
- Modify: `utils/fleet-identity/src/integrationTest/java/com/kellen/security/identity/openbao/OpenBaoContainerIT.java`（镜像改用 `TestImages.OPENBAO.imageName()`）
- Modify: `utils/build.gradle`（`version = '2.4.0'`）、`utils/fleet-identity/build.gradle`（`version = '1.1.1'`）
- Modify: `utils/README.md`（2.4.0 版本说明：删了哪些公开类和依赖、X File Storage 换包、消费者只有 ai、回滚办法；fleet-identity 1.1.1）
- Create: `utils/fleet-test-support/README.md`
- Modify:
  - `utils/docs/ai-coding/TESTING_SPEC.md`（“外部环境”一节）
  - `utils/docs/ai-coding/MQ_SPEC.md`（“测试”一节）
  - `utils/docs/ai-coding/AUTH_SPEC.md:196`
  - `utils/docs/postgresql-fleet-foundation.md:32`
  - `utils/docs/seata-live-contract.md:20`
  - `utils/ops/github-dev/README.md:48`
  - `utils/UTILS_TOOL_CATALOG.md`

**Interfaces:**
- Produces：
  - 私服上的 `com:fleet-test-support:1.0.0`、`com:utils:2.4.0`、`com:fleet-identity:1.1.1`，读回都是 `READBACK OK`；
  - utils main 上 2.4.0 的发布提交 `U_SHA`。Task 10–20 的 CI 检出 utils 时固定在它上面。
  - “外部环境”一节的文字，Task 10–20 照抄：

    > ## 外部环境
    > - 用到中间件的测试一律是 `src/integrationTest` 里以 `IT` 结尾的容器测试，由 fleet-test-support 起临时容器，只在 CI 上实际跑；本机没有 Docker 时整类跳过。
    > - 不再有连 NAS 的环境变量开关，也不需要测试凭据。
    > - 涉及网络、并发、超时的容器测试，合入前在分支上用 `workflow_dispatch` 连跑三次，全绿才合（代替本机连续三轮）。

- [ ] **Step 1: OpenBao、版本与文档**

- `fleet-test-support/README.md` 写清：
  - 镜像目录的规矩：版本加摘要，NAS 升级时在同一次改动里改；
  - 镜像地址改写的前缀变量；
  - 不开 reuse；
  - 各容器对外给什么。
- 其余文档里的 MinIO 改成“S3 兼容（RustFS）”或删掉，历史审计记录不改。

提交 `docs: 容器集成测试与 S3 兼容存储的说明；版本 2.4.0、fleet-identity 1.1.1`。

- [ ] **Step 2: 扫描与本机验证**

```bash
cd $G/utils && grep -rniE 'minio' --include='*.java' --include='*.gradle' --include='*.md' --include='*.yml' --include='*.yaml' . | grep -v '/build/' | M
grep -rnE "$SWITCHES" src fleet-identity/src fleet-test-support/src docs README.md .github | M
./gradlew clean build > $TW/logs/u-build-final.log 2>&1; echo rc=$?
```
Expected：
- MinIO 只出现在历史记录和“已删除”的说明里，逐条记进台账；
- 开关扫描为 0；
- `rc=0`。

- [ ] **Step 3: 跳过演示（补充 8）**

1. 加一个临时提交：给 `Integration tests` 步骤设 `env: DOCKER_HOST: tcp://127.0.0.1:1`。推送并触发。
   Expected：`rc` 不为 0，失败在 “Integration test summary”，stderr 说有跳过。
2. 报告里容器测试没被跳过的话，把临时提交改成在该步骤前加一步 `sudo systemctl stop docker.socket docker`，再推送触发。
3. 演示完用 `git revert` 撤掉临时提交，台账记两次 run 的结论。

- [ ] **Step 4: 三连绿**

撤掉之后的那次算第一次，再触发两次。三次 Expected 都是：`rc=0`，汇总行与 Task 2–7 合起来一致：
- `KeycloakContainerIT 3`、`KeycloakTlsContainerIT 3`、`OpenBaoContainerIT 8`
- `S3CompatibleStorageIT 1`
- `FreshDatabaseStartupIT 1`、`FlywayMybatisOrderingIT 1`、`PostgresqlContractIT 2`、`NativeDynamicDataSourceSeataIT 1`
- `RocketMqIT 5`、`SeataDubboPostgresqlIT 1`
- `Shared*IT` 六个

台账记三次的耗时。最长的超过 20 分钟，就把 `timeout-minutes` 调到 45。

- [ ] **Step 5: 合入 main**

fetch。远端前进就 rebase，重跑 Step 2，再触发一次分支 CI。然后：

```bash
git checkout main && git merge --ff-only "$BR" && git push origin main
```
读回 main 上这个提交的 CI，Expected `rc=0`。记 `U_SHA=$(git rev-parse HEAD)`。之后 Task 9 与 Task 10 马上做（补充 11）。

- [ ] **Step 6: 发布前核对**

```bash
python3 -I $KT/maven-probe.py fleet-test-support 1.0.0 | M
python3 -I $KT/maven-probe.py utils 2.4.0 | M
python3 -I $KT/maven-probe.py fleet-identity 1.1.1 | M
```
Expected：三个都是 404。

- [ ] **Step 7: 发布**

```bash
cd $G/utils && (set -a; source ~/.config/kellen-github/maven-release.env; set +a; ./gradlew :fleet-test-support:publish :fleet-identity:publish :publish --no-daemon) > $TW/logs/u-publish.log 2>&1; echo rc=$?
grep -E 'BUILD (SUCCESSFUL|FAILED)' $TW/logs/u-publish.log
```
Expected：`rc=0`。

重试时撞上 409：先读 `maven-finish-publish.py` 的说明，用它补完，不改版本号重发。

- [ ] **Step 8: 读回**

```bash
python3 -I $KT/maven-readback.py fleet-test-support 1.0.0 $G/utils/fleet-test-support | M
python3 -I $KT/maven-readback.py fleet-identity 1.1.1 $G/utils/fleet-identity | M
python3 -I $KT/maven-readback.py utils 2.4.0 $G/utils | M
```
Expected：三个都是 `READBACK OK`。删掉短分支。

### Task 9: kellen-workspace：组合构建替换 fleet-test-support；迁移工具连 NAS 的那一例退役

**Files:**
- Modify: `kellen-workspace/settings.gradle:41-44`：照 fleet-identity 那行，加 `substitute module('com:fleet-test-support') using project(':fleet-test-support')`
- Modify: `kellen-workspace/build.gradle:26`：日志行加 `com:fleet-test-support -> :utils:fleet-test-support`
- Modify: `kellen-workspace/tests/test_composite.py`：`create_builds` 给 utils 造 `fleet-test-support` 子项目，并新增一个用例
- Modify: `kellen-workspace/tests/test_database_migration.py:51-66`：删 `test_nas_postgresql_roundtrip`
- Delete: `kellen-workspace/tests/database/MigrationPostgresqlTest.java`
- Modify: `kellen-workspace/scripts/database/README.md:93`（补充 13）

**Interfaces:**
- Consumes：utils main 上已有 `fleet-test-support` 子项目（Task 8 Step 5）。
- Produces：IDEA 组合构建里，服务对 `com:fleet-test-support` 的依赖换成 utils 的源码子项目。

- [ ] **Step 1: 写失败的组合构建测试**

`test_fleet_test_support_uses_utils_subproject_without_maven_local`：照 `test_fleet_identity_uses_utils_subproject_without_maven_local` 写。gateway 夹具依赖 `com:fleet-test-support:999.0`，断言解析到 `:fleet-test-support`，并打印 `VERIFIED fleet-test-support source subproject`。

- [ ] **Step 2: 运行，确认失败**

Run: `cd $G/kellen-workspace && python3 -m unittest tests.test_composite -v`
Expected：新用例 FAIL。

- [ ] **Step 3: 加替换与日志行，运行，确认通过**

Expected：`test_composite` 全过。

- [ ] **Step 4: 迁移工具那一例退役**

删用例、删 Java 文件、改 README。

```bash
python3 -m unittest discover -s tests -v > $TW/logs/ws-tests.log 2>&1; echo rc=$?
grep -rnE 'FLEET_PG_TEST_' tests scripts | M
```
Expected：`rc=0`，扫描为 0。

- [ ] **Step 5: 提交，先不推**

两个提交：
- `build: 组合构建把 com:fleet-test-support 换成 utils 子项目`
- `test: 迁移工具连 NAS 的往返回归退役`

推送放到 Task 11 Step 7，即 ai 合入之后（补充 11）。

### Task 10: ai：删 MinIO 类型，S3 兼容改用 AWS SDK v2

**Files:**
- Modify: `ai/build.gradle`（utils `2.4.0`；`integrationTest` 套件，写法同 Task 15 Step 2）
- Modify: `ai/src/main/java/com/kellen/storageconfig/StorageValidation.java:13`（类型集合去掉 `"MINIO"`）
- Modify: `ai/src/main/java/com/kellen/storageconfig/StorageConfigurationService.java:39`（删 MinIO 的 `Provider` 条目）
- Modify: `ai/src/main/java/com/kellen/storageconfig/StorageNativeFactory.java:31-45`（S3 兼容分支）
- Modify（测试里的 `MINIO` 改为 `S3_COMPATIBLE`）：`ai/src/test/java/com/kellen/storageconfig/{StorageRuntimeRegistryTest,StorageCredentialCipherTest,StorageValidationTest,StorageConfigurationHttpTest,StorageNativeWireTest,StorageRepositoryTest,StorageConfigurationServiceTest}.java`、`ai/src/test/java/com/ai/file/PrivateStorageMetadataPersistenceTest.java`
- Create: `ai/src/integrationTest/java/com/kellen/storageconfig/StorageS3CompatibleIT.java`

**Interfaces:**
- Consumes：
  - utils 2.4.0：`new PrivateObjectStorageService(FileStorageService)`，AWS SDK v2 由 utils 的 `api` 带出；
  - fleet-test-support 1.0.0：`SharedRustFs`、`TestSecrets`。
- Produces：
  - 控制台类型：`S3_COMPATIBLE`、`ALIYUN_OSS`、`TENCENT_COS`；`MINIO` 与未知类型一样被拒。
  - `StorageNativeFactory.open(row, credentials)` 对 `S3_COMPATIBLE` 返回的句柄，`write`、`exists`、`read`、`anonymousDenied`、`delete` 都能连 RustFS 用。

- [ ] **Step 1: 写失败的单元测试**

- `StorageValidationTest.minioIsRejectedLikeAnUnknownProvider`；
- `StorageConfigurationServiceTest.providerListHasNoMinio`：类型清单正好是剩下三种，顺序不变；
- `StorageNativeWireTest` 的 S3 兼容用例，断言：
  - 路径式访问：请求路径以 `/<桶>/` 开头；
  - 签名是 `AWS4-HMAC-SHA256`，区域为空时签名范围里是 `us-east-1`；
  - 服务端回 500 时只发一次请求（不重试）；
  - 回 301 时不跟随。

- [ ] **Step 2: 运行，确认失败**

Run: `cd $G/ai && ./gradlew test --tests 'com.kellen.storageconfig.*'`
Expected：FAIL。

- [ ] **Step 3: 实现**

- `case "S3_COMPATIBLE"`：
  - `S3Client`：`endpointOverride(URI.create(row.endpoint))`、`forcePathStyle(true)`；区域为空用 `us-east-1`；`StaticCredentialsProvider`；`ApacheHttpClient` 连接 3 秒、读写 5 秒；不重试（`maxAttempts` 为 1）；不跟随重定向。
  - `S3Presigner`：同样的地址、区域和凭据，开路径式访问。
  - Task 3 定了 `WHEN_REQUIRED` 的话，两者都照设。
- `FileStorageProperties.AmazonS3V2Config`：platform、endPoint、bucketName、region、accessKey、secretKey，`basePath` 为空。
- 客户端工厂：
  - `AmazonS3V2Client` 用 `setClient`、`setPresigner` 装入上面两个对象；
  - `close()` 关掉两者；
  - 放进 `properties.setAmazonS3V2(List.of(config))`。
- 删 `case "MINIO"`、`io.minio` 的引用和 OkHttp 客户端。
- `ALIYUN_OSS`、`TENCENT_COS` 两个分支一字不动。

- [ ] **Step 4: 运行，确认通过**

```bash
./gradlew test > $TW/logs/ai-test.log 2>&1; echo rc=$?
grep -rn 'io\.minio' src | wc -l
./gradlew -q dependencies --configuration runtimeClasspath | grep -c 'io\.minio'
```
Expected：`rc=0`；两个计数都是 0。

- [ ] **Step 5: 写 `StorageS3CompatibleIT`**

`probeRoundTripOnRustFs`：
- 用测试里自建的 `S3Client` 建一个随机名的桶；
- 拼一条 `S3_COMPATIBLE` 的配置行（区域留空）；
- `factory.open(...)` 后依次做：`write`、`exists` 为真、`read` 的 SHA-256 与写入的一致、`anonymousDenied` 为真、`delete`、`exists` 为假。

- [ ] **Step 6: 提交**

提交 `feat!: 存储控制台去掉 MinIO 类型，S3 兼容改用 AWS SDK v2`。跑 OSS、COS 核对。CI 放到 Task 11 一起改、一起跑。

### Task 11: ai：V9 数据迁移、表结构测试迁移、CI、合入

**Files:**
- Create: `ai/src/main/resources/db/migration/V9__retire_minio_storage_configuration.sql`
- Create: `ai/src/integrationTest/java/com/kellen/database/StorageMinioRetirementMigrationIT.java`
- Move: `ai/src/test/java/com/kellen/database/PostgresqlSchemaLiveTest.java` → `ai/src/integrationTest/java/com/kellen/database/PostgresqlSchemaIT.java`
- Delete: `ai/src/test/java/com/kellen/database/PostgresqlSchemaFixture.java`
- Create: `ai/scripts/check-integration-tests.py`（副本）
- Modify: `ai/.github/workflows/ci.yml`（改法同 Task 15 Step 5）
- Modify: `ai/build.gradle`（`version` 改为 `2.1.5`）
- Modify: `ai/README.md`：
  - MinIO 改成“S3 兼容（RustFS）”；
  - 第 146 行“真实 PG 结构回归”；
  - 2.1.5 的说明：V9 做什么、AGENTS.md“历史映射稳定、被映射的配置不许删”的一次性例外、回滚。
- Modify: `ai/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：`PostgresqlSchemaFixture.migrate(String target)`、`appliedVersions()`、`execute`、`number`、`strings`（Task 5）。
- Produces：V9。它只改数据、不改表结构，整体在一个事务里，任何一步失败都整体回滚。

- [ ] **Step 1: NAS 上只读预检 V9 的前提**

用 `$KT` 里连 NAS 库的现成只读做法（见其 README），只输出下面 4 个计数或是否：
1. 未删除的 `provider='MINIO'` 配置数；
2. 历史映射是否指向其中一条；
3. `storage_platform IS NULL` 的文件数；
4. 这条配置的进行中探针数，判据照 `StorageOperationRepository` 的 `activeProbes`。

Expected：1、是、0、0。任一项不同，就停下，用选择对话框问维护者。V9 会在 NAS 上停下，ai 就起不来。

- [ ] **Step 2: 写失败的迁移测试**

`StorageMinioRetirementMigrationIT extends PostgresqlSchemaFixture`，标 `@Testcontainers(disabledWithoutDocker = true)`。每例先 `migrate("8")`，造好数据，再 `migrate(null)`。造数据时：
- 一条 OSS 配置 `oss-main`；
- 一条 MinIO 配置 `minio-private`；
- 设置行 `id='PLATFORM'` 的 `default_platform`、`legacy_null_platform` 按情形设；
- 非空列按 V1 的约束填占位值。

用例：
- `unreferencedMinioConfigIsRetiredAndLegacyMappingMovesToDefault`：
  - 情形：默认平台是 `oss-main`，历史映射是 `minio-private`，没有文件，没有探针。
  - 迁移后：
    - 历史映射是 `oss-main`，设置行的 `version` 加 1；
    - MinIO 配置 `is_deleted=true`、`version` 加 1；
    - 未删除的 MinIO 配置数为 0；
    - 默认平台仍是 `oss-main`，OSS 配置的 `version` 没变；
    - `appliedVersions()` 的最后一项是 `9`。
- `@ParameterizedTest minioConfigThatCannotBeRetiredStopsMigration`，四种情形：
  - `REFERENCED_BY_FILE`：一条文件的 `storage_platform` 是 `minio-private`；
  - `DEFAULT_PLATFORM`：默认平台是 `minio-private`；
  - `LEGACY_WITH_NULL_PLATFORM_FILES`：历史映射是 `minio-private`，还有一条 `storage_platform` 为空的文件；
  - `ACTIVE_PROBE`：历史映射指向 `oss-main`，`minio-private` 有一条 `action='PROBE'`、`status='PENDING'` 的操作。

  每种都断言：
  - `migrate(null)` 抛 `FlywayException`，消息含 `MINIO_CONFIG_REMAINS`；
  - `appliedVersions()` 的最后一项仍是 `8`；
  - MinIO 配置与设置行都没变（`is_deleted`、`version`、两个平台字段）。

- [ ] **Step 3: 移 `PostgresqlSchemaIT`，改 CI，推分支看它红**

- `PostgresqlSchemaIT` 继承 `com.kellen.test.containers.PostgresqlSchemaFixture`，里面的 `MINIO` 改为 `S3_COMPATIBLE`。删本地夹具。
- 复制汇总检查脚本，并用 `cmp` 核对。
- 推 `$BR` 并触发。

Expected：`StorageMinioRetirementMigrationIT` 行有 failures（还没有 V9）；`PostgresqlSchemaIT: tests=10` 与 `StorageS3CompatibleIT: tests=1` 通过。

- [ ] **Step 4: 写 V9**

```sql
-- 一次性例外：AGENTS.md 要求历史空平台映射稳定、被映射的配置不许删。这里只在映射指向的 MinIO 服务端已不存在、
-- 且没有任何平台为空的文件时，把映射改成当前默认平台；规则本身不变。只改数据，不改表结构；失败整体回滚。
DO $$
DECLARE
    s ai_storage_setting%ROWTYPE;
BEGIN
    SELECT * INTO s FROM ai_storage_setting WHERE id = 'PLATFORM';
    IF FOUND AND s.default_platform IS NOT NULL
       AND EXISTS (SELECT 1 FROM ai_storage_configuration
                   WHERE platform = s.legacy_null_platform AND provider = 'MINIO' AND NOT is_deleted)
       AND NOT EXISTS (SELECT 1 FROM ai_file_object WHERE storage_platform IS NULL) THEN
        UPDATE ai_storage_setting
           SET legacy_null_platform = s.default_platform, version = version + 1, update_time = CURRENT_TIMESTAMP
         WHERE id = 'PLATFORM';
        SELECT * INTO s FROM ai_storage_setting WHERE id = 'PLATFORM';
    END IF;

    -- 条件照 StorageConfigurationService.delete()：不是默认平台或历史映射、没有文件引用、没有进行中的探针。
    UPDATE ai_storage_configuration c
       SET is_deleted = true, version = version + 1, update_time = CURRENT_TIMESTAMP
     WHERE c.scope = 'PLATFORM' AND NOT c.is_deleted AND c.provider = 'MINIO'
       AND c.platform IS DISTINCT FROM s.default_platform
       AND c.platform IS DISTINCT FROM s.legacy_null_platform
       AND NOT EXISTS (SELECT 1 FROM ai_file_object f
                       WHERE f.storage_platform = c.platform
                          OR (f.storage_platform IS NULL AND c.platform = s.legacy_null_platform))
       AND NOT EXISTS (SELECT 1 FROM ai_storage_operation o
                       WHERE o.scope = 'PLATFORM' AND o.configuration_id = c.id AND o.action = 'PROBE'
                         AND (o.status IN ('PENDING', 'RUNNING') OR o.cleanup_status IN ('PENDING', 'FAILED', 'UNKNOWN')));

    IF EXISTS (SELECT 1 FROM ai_storage_configuration WHERE provider = 'MINIO' AND NOT is_deleted) THEN
        RAISE EXCEPTION 'MINIO_CONFIG_REMAINS';
    END IF;
END $$;
```

- [ ] **Step 5: 本机验证，三连绿**

```bash
cd $G/ai && ./gradlew clean build > $TW/logs/ai-build.log 2>&1; echo rc=$?
grep -rnE "$SWITCHES" src docs README.md .github | M
```
Expected：`rc=0`，开关扫描为 0。

提交两个：
- `feat: V9 软删除失效的 MinIO 配置，历史空平台映射改为默认平台`
- `test: 表结构测试改在 CI 起容器；版本 2.1.5`

推送后连续触发三次。三次 Expected：`rc=0`；`PostgresqlSchemaIT: tests=10`、`StorageS3CompatibleIT: tests=1`、`StorageMinioRetirementMigrationIT: tests=5`。

- [ ] **Step 6: 合入 main**

fetch，`merge --ff-only`，推 main，在 `main` 上手动触发 CI 并读回。Expected：`rc=0`。

- [ ] **Step 7: 推 kellen-workspace**

推 Task 9 的两个提交，在 `main` 上手动触发工作区 CI（`R=kellen-workspace`），读回。Expected：`rc=0`。台账记下补充 11 的红窗口从哪个 run 到哪个 run。

### Task 12: ai 上线：备份、重新加载 Gradle、重启、全链路与读回

**Files:**
- 无仓库改动。备份放 NAS，台账记大小与表数。

**Interfaces:**
- Consumes：ai main 的 V9（Task 11）、utils 主干（IDEA 组合构建用它）。
- Produces：NAS 的 ai 库已执行 V9；全部服务跑在新代码上。

- [ ] **Step 1: 备份三张存储表**

在 NAS 上用临时容器跑 `pg_dump -t ai_storage_configuration -t ai_storage_setting -t ai_storage_operation`，备份写在 NAS 上只有属主能读的目录。只输出文件大小和表数。
Expected：表数为 3。

- [ ] **Step 2: 请维护者重新加载 Gradle**

用选择对话框问：
- 问题：“请在 IDEA 里重新加载 Gradle（kellen-workspace 工程）；重新加载后，各仓库的 integrationTest 是否显示为测试源码集？”
- 选项：已重新加载，显示正常 / 已重新加载，显示不对 / 稍后再做。

“显示不对”时记下哪个仓库，查套件写法。

- [ ] **Step 3: 重启全部服务**

按 Global Constraints 的 IDEA 做法，按运行配置的顺序逐个 STOP 再启动，看会话状态确认都起来了。ai 起不来时，看 Flyway 的那一类日志计数，转“出错时”。

- [ ] **Step 4: 全链路核对**

Run: `python3 -I $KT/run_chain_verify.py | M`
Expected：通过。

- [ ] **Step 5: 读回迁移结果**

只输出计数和是否：
- 未删除的 MinIO 配置数为 0；
- 历史映射等于默认平台，默认平台那条配置的类型是 `ALIYUN_OSS`；
- `flyway_schema_history` 里有成功的版本 9。

### Task 13: admin-web：删 MinIO 类型

**Files:**
- Modify: `admin-web/apps/ai/src/services/types.ts:59-60`（`StorageProvider` 去掉 `MINIO`）
- Modify: `admin-web/apps/ai/src/pages/ConfigurationStorage/storageModel.ts:25-26`（`STORAGE_PROVIDERS` 去掉 `MINIO`）
- Modify: `admin-web/apps/ai/test/unit/storageModel.test.ts`、`admin-web/apps/ai/test/pages/configuration-storage.test.tsx`、`admin-web/apps/ai/test/fixtures.ts`、`admin-web/e2e/fixtures/ai.json`
- Modify: `admin-web/README.md`、`admin-web/package.json`（`1.2.7`）、`admin-web/apps/ai/package.json`（`1.2.7`）

**Interfaces:**
- Consumes：ai 2.1.5 已上线、V9 已执行（Task 12）。
- Produces：
  - 类型清单只剩三种；
  - `decodeStorageConfiguration` 遇到 `MINIO` 照旧报 `INVALID_STORAGE_PROVIDER`；
  - `decodeStorageCapabilities` 过滤掉它。

- [ ] **Step 1: 写失败的测试**

在 `storageModel.test.ts` 里：
- `STORAGE_PROVIDERS has no MINIO`：正好是 `S3_COMPATIBLE`、`ALIYUN_OSS`、`TENCENT_COS`；
- `decodeStorageCapabilities drops MINIO from an older ai`（Review Focus 3）：输入四种，输出三种，不报错；
- `decodeStorageConfiguration rejects MINIO`：报 `INVALID_STORAGE_PROVIDER`。

- [ ] **Step 2: 运行，确认失败**

Run: `cd $G/admin-web/apps/ai && pnpm vitest run test/unit/storageModel.test.ts`
Expected：FAIL。

- [ ] **Step 3: 实现，并改夹具**

- 去掉两处 `MINIO`。
- 页面测试与 e2e 夹具里的 MinIO 数据改成 S3 兼容；只为 MinIO 写的用例删掉。
- OSS、COS 的数据与用例不动。

- [ ] **Step 4: 全套验证**

```bash
cd $G/admin-web && pnpm format:check && pnpm lint && pnpm typecheck && pnpm test && pnpm build:dev && pnpm test:e2e > $TW/logs/aw.log 2>&1; echo rc=$?
grep -rnE 'MINIO|MinIO|minio' --exclude-dir=node_modules --exclude-dir=dist . | grep -v 'docs/superpowers/specs/2026-11-11' | M
```
Expected：`rc=0`；扫描为 0。

- [ ] **Step 5: 版本、提交、合入**

- README 加版本说明。
- 提交 `feat(ai): 存储类型去掉 MinIO（1.2.7）`。
- 推 `$BR`，看分支 CI（PR 或手动触发，照该仓库现有触发方式），绿了合入 main，读回 CI。

- [ ] **Step 6: 重启 admin-web**

按它现在的本机运行方式重启（台账记下是哪种）。页面验收放在 Task 14 Step 9，与维护者新建配置一起做。

### Task 14: NAS 部署 RustFS，接进控制台

**Files:**
- Create: `utils/ops/github-dev/rustfs/init-github-dev.sh`、`utils/ops/github-dev/rustfs/app-policy.json`
- Test: `utils/ops/github-dev/tests/test_rustfs_policy.py`
- Modify: `utils/ops/github-dev/README.md`（RustFS 一节：服务、端口、证书、初始化脚本、应用用户、回滚）
- NAS（不进 Git）：合并编排加服务 `orb-rustfs`；编排目录下新增 `rustfs_data`、`rustfs_tls`
- 私有（不进 Git）：ai 的私有 JSON 里的 `AI_STORAGE_ALLOWED_ORIGINS`；一次性的应用密钥文件

**Interfaces:**
- Consumes：Task 1 的 RustFS 摘要；ai 2.1.5 已上线（Task 12）。
- Produces：
  - github-dev 的 S3 兼容存储：桶 `github-dev-files`，应用用户 `github-dev-ai`；
  - 控制台里一条“S3 兼容存储”配置，“允许新写入”关；
  - 三条配置的探针都通过。

- [ ] **Step 1: 只读准备**

- 核对 NAS 的可用内存、磁盘空间，以及候选宿主端口（18xxx）没被占用。
- 比对时钟：Mac 与 NAS 各取一次 `date +%s`，差不超过 5 秒。超过就停下回报。
- 核对 admin-web 怎样打开文件查看地址。如果是脚本跨域读取，桶要配 CORS，只放行 admin-web 的地址；台账记结论。
- 核对 IDEA 运行 ai 用的 JDK，默认信任库里有没有 mkcert 的根证书（`keytool -list -cacerts`，按证书主题查，只输出有无）。有就不用另配；没有就在 Step 10 之前，照 ai 信任 Keycloak 的方式配好（设计稿“本地化部署”的 TLS 一条）。

- [ ] **Step 2: 镜像进 NAS**

在 Mac 上用 crane 按 `rustfs/rustfs:1.0.7@sha256:<摘要>` 拉取 `linux/amd64`，存成 tar，经 ssh 管道 `docker load` 进 NAS。核对 NAS 上的镜像 ID 等于 `crane config` 的摘要。

- [ ] **Step 3: 证书**

照 Keycloak、OpenBao 网页界面的做法，用 mkcert 签证书（同一个 CA、同一个主机名）。放进编排目录的 `rustfs_tls`，文件名照 RustFS 文档。私钥只有属主能读。

- [ ] **Step 4: 改编排**

先备份编排，再在临时容器里用解析器加服务 `orb-rustfs`：
- 镜像：版本加摘要；
- 重启策略：与其他中间件相同；
- 环境变量：`RUSTFS_CONSOLE_ENABLE=false`、`RUSTFS_TLS_PATH=/opt/tls`；根密钥两项在临时容器里随机生成，只写进编排；
- 挂载：`./rustfs_data:/data`（属主 `10001:10001`）、`./rustfs_tls:/opt/tls:ro`；
- 端口：只发布 S3 端口；
- 健康检查：照官方 `docker-compose-simple.yml`；
- 内存上限 512 MiB。

只输出服务的结构与键名。

- [ ] **Step 5: 启动与就绪**

```bash
ssh -o BatchMode=yes qw-nas "sudo -n docker compose -p orb_env -f <编排> up -d --no-deps orb-rustfs" 2>&1 | wc -l
```
- 两分钟内 `docker inspect` 的健康状态是 `healthy`。
- `docker stats --no-stream` 记内存实占。
- 从 Mac 用 `curl` 访问 `https://<主机>:<端口>/health/ready`，只打印状态码。Expected：200，证书校验通过。

Mac 连不上时，不改任何组网配置，停下回报。

- [ ] **Step 6: 初始化脚本的失败测试**

`test_rustfs_policy.py`：
- `test_app_policy_is_bucket_scoped`：`app-policy.json` 里每个 Resource 只能是 `arn:aws:s3:::github-dev-files` 或 `arn:aws:s3:::github-dev-files/*`；
- `test_app_policy_actions`：动作正好是 `s3:GetObject`、`s3:PutObject`、`s3:DeleteObject`、`s3:ListBucket`。

Run: `cd $G/utils && python3 -m unittest discover -s ops/github-dev/tests -v`
Expected：FAIL，文件不存在。写好 `app-policy.json` 后 PASS。

- [ ] **Step 7: 写初始化脚本，在 NAS 上跑**

`init-github-dev.sh` 在一次性容器里跑，可以重复执行。命令行工具用 RustFS 的 rustfs/cli，按版本加摘要取。
- 根凭据：在 NAS 上从 `orb-rustfs` 的容器环境经标准输入交给脚本，不落盘、不进命令行。
- 建桶 `github-dev-files`：私有，不配匿名策略。
- 建用户 `github-dev-ai`，绑定 `app-policy.json`。只在新建时生成应用密钥，以 `{"accessKey":…,"secretKey":…}` 写到标准输出。
- 自查：用应用凭据在自己的桶里读、写、删都成功；建桶被拒；读另一个临时哨兵桶被拒，查完删掉哨兵桶。只输出每项 PASS 或 FAIL。

```bash
umask 077; ssh -o BatchMode=yes qw-nas '<在 NAS 上跑初始化>' > ~/.config/kellen-github/private/rustfs-app.json
stat -f '%Lp' ~/.config/kellen-github/private/rustfs-app.json
python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' ~/.config/kellen-github/private/rustfs-app.json
```
Expected：权限 `600`，键数 2，自查各项 PASS。

做不到“只限一个桶”，就停下回报，不退回去用根密钥。

- [ ] **Step 8: 地址白名单，重启 ai**

- 备份 ai 的私有 JSON，即 `docs/service-environment.md` 绑定的那份。
- 用解析器只改 `AI_STORAGE_ALLOWED_ORIGINS`：加 RustFS 的地址，去掉旧 MinIO 的地址。只输出改前、改后的项数，以及是否含新地址、旧地址。
- 不碰 `service.env`。
- 用 IDEA MCP 重启 `AiApplication`，看会话状态确认起来。

- [ ] **Step 9: 维护者新建配置并跑三条探针**

用选择对话框请维护者在 admin-web 的“文件存储”页：
1. 确认类型列表里没有 MinIO，默认平台仍是 OSS；
2. 新建“S3 兼容存储”：地址填 RustFS 的 HTTPS 地址，桶 `github-dev-files`，区域留空，“允许新写入”关，密钥从上面的私有文件复制；
3. 对新配置、OSS、COS 各跑一次探针。

维护者确认保存后，删掉本机的密钥文件，确认它已不存在。

- [ ] **Step 10: 读回探针与日志**

- 从 ai 库读三条配置最新一次探针的状态，只看状态。Expected：三条都成功。
- 新配置的探针报 TLS 错误时：照 ai 信任 Keycloak 的方式配置信任，重启 ai 后重跑。
- 日志计数：在 NAS 上数 `orb-rustfs` 日志里根密钥出现的次数；从 Mac 经管道数应用密钥出现的次数。Expected：都是 0。

- [ ] **Step 11: 提交 utils 运维改动**

在 utils main 上提交 `ops: RustFS 的初始化脚本、应用策略与运维说明`。不升版本（补充 9）。推送后读回 CI，Expected `rc=0`。

### Task 15: message

**Files:**
- Modify: `message/build.gradle`（utils `2.4.0`、`integrationTest` 套件、`version = '1.6.0'`）
- Move: 补充 17 表里 message 那一行的 3 个类。只被它们用的 `src/test` 辅助类与资源跟着移；两边都用的按 Step 2 处理。
- Delete: `message/src/test/java/com/kellen/database/PostgresqlSchemaFixture.java`
- Create: `message/scripts/check-integration-tests.py`（副本）
- Modify: `message/.github/workflows/ci.yml`、`message/README.md`（版本说明，以及第 102 行）、`message/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：`com:fleet-test-support:1.0.0` 的 `PostgresqlSchemaFixture`、`SharedPostgres`；`com:utils:2.4.0`；`U_SHA`（Task 8）。
- Produces：服务改法模板，Task 16–20 照用 Step 2–9。

- [ ] **Step 1: 开分支**

fetch，开 `$BR`。

- [ ] **Step 2: 加 `integrationTest` 套件**

```groovy
testing {
    suites {
        integrationTest(JvmTestSuite) {
            useJUnitJupiter()
            dependencies {
                implementation project()
                implementation 'com:fleet-test-support:1.0.0'
            }
            targets {
                all {
                    testTask.configure {
                        maxParallelForks = 1
                        shouldRunAfter(tasks.named('test'))
                    }
                }
            }
        }
    }
}
configurations {
    integrationTestImplementation.extendsFrom testImplementation
    integrationTestRuntimeOnly.extendsFrom testRuntimeOnly
}
tasks.named('check') { dependsOn testing.suites.integrationTest }
```
- 移过去的类里有 `manual-rpc` 标签的用例，套件也排除这个标签。
- 单元测试也要用的辅助类与资源，按 Global Constraints 的“测试辅助类与资源”放进 testFixtures。

- [ ] **Step 3: 移类**

- 改继承 `com.kellen.test.containers.PostgresqlSchemaFixture`；
- 每个具体类标 `@Testcontainers(disabledWithoutDocker = true)`；
- 删 `FLEET_PG_TEST_*` 开关；
- 删本地夹具。

- [ ] **Step 4: 本机验证**

```bash
cd $G/message && ./gradlew clean build > $TW/logs/message-build.log 2>&1; echo rc=$?
grep -hoE 'tests="[0-9]+" skipped="[0-9]+"' build/test-results/integrationTest/TEST-*.xml
```
Expected：`rc=0`；3 个报告的 tests 与 skipped 相等。

- [ ] **Step 5: 改 CI**

- 删掉 `services:` 和 job 级 `env:`，即 `FLEET_PG_TEST_*`。
- job 加 `timeout-minutes: 30`。
- utils 检出的 `ref:` 换成 `U_SHA`，注释改为 `# com:utils 2.4.0`。
- `Test` 之后加三步：
  - `Integration tests`：`./gradlew integrationTest`
  - `Integration test summary`：`python3 scripts/check-integration-tests.py`
  - `Upload test reports`：`if: failure()`，`actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2`，路径 `build/reports/tests/` 与 `build/test-results/`，保留 7 天。
- 复制脚本：`cp $G/utils/scripts/check-integration-tests.py scripts/ && cmp $G/utils/scripts/check-integration-tests.py scripts/check-integration-tests.py`。

- [ ] **Step 6: 文档与扫描**

- `TESTING_SPEC.md`：在“必跑命令”之后加 Task 8 的“外部环境”一节。
- README：加 1.6.0 的说明，改第 102 行。
- 开关扫描 `grep -rnE "$SWITCHES" src docs README.md .github`，Expected 为 0。

- [ ] **Step 7: 提交**

提交 `test: PostgreSQL 测试改在 CI 起容器；utils 2.4.0；版本 1.6.0`。

- [ ] **Step 8: 分支 CI 三次**

推 `$BR`，连续触发三次。三次 Expected：`rc=0`；`PostgresqlSchemaIT: tests=6`、`UserAccountCreatedConsumerIT: tests=4`、`UserMessageQueryIT: tests=3`。

- [ ] **Step 9: 合入**

fetch，`merge --ff-only`，推 main，在 `main` 上手动触发 CI 并读回。Expected：`rc=0`。删短分支。

### Task 16: user

**Files:**
- Modify: `user/build.gradle`（`version = '1.7.1'`）
- Move: `PostgresqlSchemaLiveTest` → `PostgresqlSchemaIT`，`KeycloakAccountLiveTest` → `KeycloakAccountIT`
- Delete: `user/src/test/java/com/kellen/database/PostgresqlSchemaFixture.java`
- Create: `user/scripts/check-integration-tests.py`
- Modify: `user/.github/workflows/ci.yml`、`user/README.md`（第 391 行）、`user/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：Task 15 的改法；`SharedKeycloak.shared()` 的 `issuer`、`userAdminClientSecret`（Task 7）。

- [ ] **Step 1: 照 Task 15 的 Step 1–7 做**

差别只在 `KeycloakAccountIT`：
- `fleet.keycloak.admin.issuer-uri` 与 `github-user-admin` 的客户端密钥从 `SharedKeycloak` 取，经 `@DynamicPropertySource` 注入；
- 测试账号用每次生成的名字。

- [ ] **Step 2: 分支 CI 三次，合入**

照 Task 15 的 Step 8–9。三次 Expected：`PostgresqlSchemaIT: tests=9`、`KeycloakAccountIT: tests=1`。

### Task 17: ai-agent

**Files:**
- Modify: `ai-agent/.github/workflows/ci.yml`。先在 main 上单独提交，只加 `workflow_dispatch:`（补充 2）；再在分支上照 Task 15 的 Step 5 改。它原来没有 PostgreSQL 服务容器，没有要删的。
- Modify: `ai-agent/build.gradle`（`version = "0.6.4"`）
- Move: `com/kellen/agent/database/PostgresqlSchemaLiveTest` → `PostgresqlSchemaIT`；`com/ai/agent/service/NacosAiAgentCardRegistrarIT` 同名移
- Create: `ai-agent/scripts/check-integration-tests.py`
- Modify: `ai-agent/README.md`、`ai-agent/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：Task 15 的改法；`SharedNacos.shared()`（Task 3）。

- [ ] **Step 1: main 上补 `workflow_dispatch`，推送并读回**

- [ ] **Step 2: 照 Task 15 的 Step 1–7 做**

- `PostgresqlSchemaIT`：原来是自己的写法，改成继承公共夹具，或直接取 `SharedPostgres`，选改动小的那种。
- `NacosAiAgentCardRegistrarIT`：
  - 连接信息与 `nacos.server.grpc.port.offset` 从 `SharedNacos` 取；
  - 删 `NACOS_A2A_IT` 开关和写死的私网地址默认值（补充 12）；
  - 注册用的名字每次生成。
- 如果生产代码的注册器传不进偏移属性，就照“意外的生产改动”做：单独提交；合入后重启 `AiAgentApplication`，跑全链路。

- [ ] **Step 3: 分支 CI 三次，合入**

照 Task 15 的 Step 8–9。三次 Expected：`PostgresqlSchemaIT: tests=1`（第一次在 CI 上跑）、`NacosAiAgentCardRegistrarIT: tests=1`。

### Task 18: ai-memory

**Files:**
- Modify: `ai-memory/.github/workflows/ci.yml`（先在 main 上补 `workflow_dispatch:`）
- Modify: `ai-memory/build.gradle`（`version = '1.4.8'`）
- Move: `PostgresqlSchemaLiveTest` → `PostgresqlSchemaIT`
- Delete: 本地夹具
- Create: `ai-memory/scripts/check-integration-tests.py`
- Modify: `ai-memory/README.md`（第 111 行）、`ai-memory/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：Task 15 的改法。

- [ ] **Step 1: main 上补 `workflow_dispatch`，推送并读回**

- [ ] **Step 2: 照 Task 15 的 Step 1–7 做**

- [ ] **Step 3: 分支 CI 一次（补充 15），合入**

Expected：`PostgresqlSchemaIT: tests=8`。

### Task 19: rag（Java 与 Python 引擎）

**Files:**
- Modify: `rag/build.gradle`（`version = '1.6.4'`）
- Move: `FlywayMigrationLiveTest` → `FlywayMigrationIT`
- Delete: 本地夹具
- Create: `rag/scripts/check-integration-tests.py`
- Create: `rag/engine/scripts/check_live_pytest_report.py`
- Test: `rag/engine/tests/test_check_live_pytest_report.py`
- Modify: `rag/.github/workflows/ci.yml`（Java 作业照 Task 15 的 Step 5；`engine-evaluation` 作业见 Step 4）
- Modify: `rag/engine/README.md:206`、`rag/docs/neo4j-graph-design.md:17`、`rag/README.md`、`rag/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：Task 15 的改法；Task 1 的 Neo4j、Qdrant 摘要。
- Produces：
  - `python scripts/check_live_pytest_report.py <junit.xml> <模块>...`：
    - 每个模块至少 1 个用例，全体 skipped、failures、errors 都是 0，才退出 0；
    - 打印一行 `live pytest: tests=N skipped=0 failures=0 errors=0`。
  - 模块名是 pytest 报告里 `testcase` 的 `classname` 前缀：`tests.test_qdrant_live`、`tests.test_graph_neo4j_live`、`tests.test_graph_submission_neo4j_live`。

- [ ] **Step 1: Java 部分**

照 Task 15 的 Step 1–6 做。`engineContractTest` 不动。

- [ ] **Step 2: Python 检查脚本的失败测试**

`test_check_live_pytest_report.py`：
- `test_all_modules_present_and_clean_passes`
- `test_skipped_case_fails`
- `test_missing_module_fails`
- `test_failure_or_error_fails`
- `test_missing_report_fails`

Run: `cd $G/rag/engine && uv run --frozen pytest -q tests/test_check_live_pytest_report.py`
Expected：FAIL。

- [ ] **Step 3: 实现脚本，运行，确认通过**

```bash
uv run --frozen pytest -q tests/test_check_live_pytest_report.py
uv run --frozen ruff check src tests scripts
uv run --frozen ruff format --check src tests scripts
uv run --frozen pytest -q
```
Expected：全过。本机那 3 个文件仍显示为跳过。

- [ ] **Step 4: `engine-evaluation` 作业**

- 作业加 `timeout-minutes: 30`。
- 在 “Engine tests and static checks” 之后加一步：

```yaml
      - name: Live Qdrant and Neo4j tests
        working-directory: engine
        run: |
          set -euo pipefail
          NEO4J_PASSWORD="$(openssl rand -hex 24)"
          echo "::add-mask::$NEO4J_PASSWORD"
          docker run -d --name rag-qdrant -p 127.0.0.1:6333:6333 "qdrant/qdrant:v1.20.0@sha256:<Task 1>"
          NEO4J_AUTH="neo4j/$NEO4J_PASSWORD" docker run -d --name rag-neo4j -p 127.0.0.1:7687:7687 \
            -e NEO4J_AUTH -e NEO4J_PLUGINS='["apoc"]' "neo4j:5.26.33-community@sha256:<Task 1>"
          # 有总时限的就绪等待（各 120 秒）：Qdrant 看 /readyz；Neo4j 在容器里用 cypher-shell 跑 RETURN 1，口令经 -e 传入。
          export RAG_TEST_QDRANT_URL=http://127.0.0.1:6333
          for p in RAG_ENGINE_NEO4J_LIVE RAG_GRAPH_SUBMISSION_NEO4J; do
            export "${p}_URL=bolt://127.0.0.1:7687" "${p}_USERNAME=neo4j" "${p}_PASSWORD=$NEO4J_PASSWORD" "${p}_DATABASE=neo4j"
          done
          uv run --frozen pytest -q tests/test_qdrant_live.py tests/test_graph_neo4j_live.py \
            tests/test_graph_submission_neo4j_live.py --junitxml=build/live-pytest.xml
          uv run --frozen python scripts/check_live_pytest_report.py build/live-pytest.xml \
            tests.test_qdrant_live tests.test_graph_neo4j_live tests.test_graph_submission_neo4j_live
```
- 口令不进命令行：`NEO4J_AUTH` 用 `-e 变量名` 从环境继承。
- 就绪等待的写法由实施者定，但要有总时限，不用固定 `sleep`。

- [ ] **Step 5: 提交，分支 CI 三次，合入**

提交 `test: PostgreSQL 测试改在 CI 起容器；Python 引擎的 Qdrant、Neo4j 测试在 CI 作业里起容器跑；版本 1.6.4`。三次 Expected：
- `rc=0`；
- `FlywayMigrationIT: tests=2`；
- `live pytest: tests=9 skipped=0 failures=0 errors=0`。

合入照 Task 15 的 Step 9。

### Task 20: mcp、report

**Files:**（两个仓库各一份，逐个做，前一个合入后再做后一个）
- Modify: `<仓库>/.github/workflows/ci.yml`（先在 main 上补 `workflow_dispatch:`）
- Modify: `<仓库>/build.gradle`（mcp `1.5.8`、report `1.4.8`）
- Move: `FlywayMigrationLiveTest` → `FlywayMigrationIT`
- Delete: 本地夹具
- Create: `<仓库>/scripts/check-integration-tests.py`
- Modify: `<仓库>/README.md`、`<仓库>/docs/ai-coding/TESTING_SPEC.md`

**Interfaces:**
- Consumes：Task 15 的改法。

- [ ] **Step 1: mcp**

main 上补 `workflow_dispatch` 并读回。照 Task 15 的 Step 1–7 做，分支 CI 跑一次，合入。
Expected：`FlywayMigrationIT: tests=2`。

- [ ] **Step 2: report**

同 Step 1。Expected：`FlywayMigrationIT: tests=2`。

- [ ] **Step 3: 全体核对**

- 9 个仓库 main 上最新提交的 CI 都是 `rc=0`。
- 9 份汇总检查脚本都与 utils 那份 `cmp` 相同（rag 的 Python 脚本另算）。
- 10 个仓库的开关扫描都为 0。
- 用例数与设计稿验收表逐项对照，台账记一张总表。

### Task 21: 退役：私有工具与 NAS 测试资源（逐项问）

**Files:**
- 私有工具目录 `$KT` 里只为旧测试服务的脚本和 env 文件（不进 Git）
- NAS 上的测试资源

**Interfaces:**
- Consumes：Task 20 Step 3 全部通过。在此之前这一任务不开始（设计稿“退役”第 2、3 步）。

- [ ] **Step 1: 列出候选私有工具**

候选：`run_pg_tests.py`、`run_pg_kc.sh`、`live_extra.py`、`fleet-mq-test.env`、`fleet-kc-test.env`，以及其他只设本计划删掉的开关的文件。
- 逐个用 `grep` 核对没有别的引用；
- `run_chain_verify.py` 这类运行期验收工具不在候选里。

- [ ] **Step 2: 逐项问，删除**

用选择对话框，每次最多 4 项，选项为“删 / 留”。只删维护者选了“删”的，台账逐项记。

- [ ] **Step 3: 列出 NAS 测试资源**

候选：测试库与测试角色、RocketMQ 测试账号与 `github-dev-utils-live-test*` 主题、Keycloak 测试用户、Nacos 里测试留下的注册、Neo4j 与 Qdrant 里测试留下的数据、对象存储冒烟测试原来连的桶。
- 逐项核对有没有别的使用方，例如全链路核对用的测试用户；
- 只输出名称类别与计数。

- [ ] **Step 4: 逐项问，备份后清理**

用选择对话框逐项问。删前按 NAS 规矩先备份；只清选了“删”的。对象存储那个桶只记下“不再被测试使用”，删不删由维护者定。

### Task 22: 归档 Wiki

**Files:**
- LLM-Wiki（本机记忆库，不在本仓库）：路线页、NAS 中间件清单、文件存储主题页、utils 与各服务的仓库页、待复核

**Interfaces:**
- Consumes：台账（提交号、CI 结论、`Ruling:` 行、读回结果、内存实占）。

- [ ] **Step 1: 按 llm-wiki-archive 技能归档**

- 证据页写清各层分开的结论：编译、测试（CI）、IDE 导入、发布、部署、运行期验收。
- 不写端口拓扑、密钥或私网地址。
- 待复核补两条：RustFS 内存上限按实测调整；NAS 上 PostgreSQL 的 `fleet_general_ci` 排序规则版本不一致告警，可作后续。

- [ ] **Step 2: 收口**

以“已提交推送 <hash>”的回执为准。

## 出错时

- **分支 CI 撞上 Docker Hub 限流**（日志里有 `toomanyrequests`）：
  - 隔一段时间重跑；
  - 反复撞上，就用选择对话框问维护者要不要加一个只读令牌作 CI secret。设计稿说“现在不预先加”。
- **Maven Central 429**：`gh run rerun "$RUN" --failed`。
- **容器测试偶发失败**：
  - 按缺陷处理，用 systematic-debugging 查到原因再改；
  - 不加重试、不放宽总时限、不跳过；
  - 三连绿从修好后重新数。
- **Task 3 闸门没过**：停下，按 Task 3 Step 8 问维护者。其余任务不开始。
- **V9 在 NAS 上报 `MINIO_CONFIG_REMAINS`，ai 起不来**：
  - 库没有变化（迁移在事务里，失败整体回滚）。
  - 停下回报维护者。回滚做法见设计稿“回滚”：utils 2.3.0 与 ai 2.1.4 一起退回；IDEA 组合构建要退回 utils 主干源码。
  - 不手工改库。
- **RustFS 的端口从 Mac 连不上**：停下回报。不改组网配置，也不碰代理、VPN 相关的东西。
- **初始化工具做不到“只限一个桶”**：停下回报，不退回用根密钥。按设计稿，可以换 SeaweedFS，由维护者定。
- **远端前进**：rebase，重跑该仓库本任务的验证与分支 CI，再合入。不强推。
- **IDEA 重启超时**：看会话状态，按规矩等，不重复启动。启动失败只看日志器分类计数，不打印原文。
- **回滚**：各仓库、utils 与 ai、admin-web、NAS 上的 RustFS、测试资源，一律按设计稿“回滚”一节做。
