# 容器化集成测试，以及用 RustFS 替换 MinIO（设计）

- 日期：2026-12-09（新加坡时间）
- 状态：已批准（2026-12-09 17:3x，维护者选“批准（推荐）”）。写实施计划时改正三处笔误：utils 的 PostgreSQL 用例数 7 → 5（两处）；message 的新版本 1.5.10 → 1.6.0（message 的版本规则是补丁位到 9 就进位）。实施计划见 `docs/superpowers/plans/2026-12-09-container-integration-tests.md`。
- 已定：
  - 2026-12-08 22:5x：维护者批准 6 阶段之外四个缺口的顺序：容器化集成测试 → 服务间熔断限流 → 环境隔离 → 镜像交付与 k8s。本稿是第一项。
  - 2026-12-09 15:32：维护者定，中间件不再装在本机，都装在 NAS 上。
  - 2026-12-09 15:4x：维护者在选择框里选“测试容器只在 CI 起（推荐）”。选项里写明：本机和 NAS 都不为测试装东西；NAS 上的测试库、测试账号等不再需要，最后逐项问过维护者再清理。
  - 2026-12-09 15:57：维护者说“RustFS 你评估一下，如果比 SeaweedFS 强，就使用 RustFS”。按“主流依据”里的对比，本稿用 RustFS；选择框里原选的 SeaweedFS 留作备选。
  - 2026-12-09 16:09：维护者说“改用的话把 MinIO 删了吧，改用新的”，并说明存储由控制台统一管理，不再走配置文件。
  - 2026-12-09 16:2x：维护者在选择框里定了两件事：
    - 浏览器表单直传的上传签名删掉，以后要再设计；
    - RustFS 这次一起部署到 NAS，接进存储控制台，用控制台探针做运行验收。
  - 2026-12-09 16:57：维护者说 OSS、COS 不要删、不要改，都要能正常上传下载，默认都是 OSS。据此收窄 16:2x 的第一条：表单签名只随 MinIO 删掉 MinIO 那一种，OSS、COS 的照旧；S3 兼容（RustFS）改用 AWS SDK v2 后没有表单签名，按 16:2x 的意见以后再设计。
  - 2026-12-09 17:1x：构建者检查后，维护者定：（1）rag 的 Python 引擎里 3 个连真实中间件的测试（Qdrant 1、Neo4j 2）一起改成在 CI 里起容器；（2）kellen-workspace 七库迁移工具连 NAS 的那一例往返回归退役，工具和 3 例合成数据测试保留。
- 前情：12-08 的主流调研记在 LLM-Wiki `个人区/编程/wiki/queries/2026-12-08-个人Java补一轮兼容性实测与6阶段外缺口主流调研记忆.md`。当时推荐本机装 Colima、live 测试改 Testcontainers、CI 留在 GitHub 托管机。12-09 复查：Testcontainers 与 Spring Boot 的做法没变；有四处变了，见“主流依据”的复查结论。
- 审读：12-09 构建者检查。核实后改正了 4 处与代码不符的写法：admin-web 写死了 MinIO；ai 的环境输入走受管路径，要改私有 JSON；服务 CI 按固定提交取 utils，utils 合入后不用暂停推送；`NativeDynamicDataSourceTest` 只有 1 例连库，utils 连 PostgreSQL 的是 5 例。它提的两个范围问题由维护者定，见“已定”17:1x 那条。

## 背景

### 现在怎么测中间件

12 个仓库里，9 个牵涉中间件测试：utils（含子项目 fleet-identity）、user、ai-agent、ai、ai-memory、rag、mcp、report、message。gateway 与 rpc-api 不涉及。

已经用容器的有两类，都在 `test` 任务里，本机没有 Docker 时整类跳过：

- utils 的 `KeycloakContainerIT`：起 Keycloak 26.8.2，导入测试 realm，跑合约基类 `KeycloakEndToEndTestSupport` 的 3 例。
- fleet-identity 的 `OpenBaoContainerIT`：8 例，OpenBao 2.7.3，镜像按摘要锁定。

utils 的 CI 有一步“Container test summary”：这两类的报告缺了或有跳过，就判失败。

其余测试连 NAS 上的真实中间件。它们靠环境变量开关，连接信息和测试账号放在本机私有的 env 文件里。CI 里没有这些变量，整类跳过：

- utils：
  - PostgreSQL 4 类 5 例（`FLEET_PG_TEST_*`）。`NativeDynamicDataSourceTest` 的 3 例里只有 Seata 代理那一例连库。
  - `RocketMqLiveTest` 5 例：上下文透传、灰度过滤、延时、顺序、错误密钥被拒。
  - `SeataDubboPostgresqlLiveContractTest` 1 例：真实 TC、两个 JVM、Triple、两个 PostgreSQL 库。
  - `KeycloakLiveTest`：同一合约的 3 例，连 NAS 的 Keycloak，经 mkcert 签发的证书走 HTTPS。
  - `MinioStorageSmokeTest` 1 例：表单上传、对象存在、签名下载，以及换 owner、错 MIME、超大小被拒。
- user：`KeycloakAccountLiveTest` 1 例，经 `github-user-admin` 客户端调 Admin REST API。
- ai-agent：`NacosAiAgentCardRegistrarIT` 1 例（开关 `NACOS_A2A_IT`）。

Java 之外还有两处，12-09 构建者检查时发现：

- rag 的 Python 引擎：`engine/tests` 里有 3 个连真实中间件的测试，Qdrant 1 个（开关 `RAG_TEST_QDRANT_URL`），Neo4j 2 个（`RAG_ENGINE_NEO4J_LIVE_*`、`RAG_GRAPH_SUBMISSION_NEO4J_*`）。CI 的 `engine-evaluation` 作业里一直跳过，本机私有工具里也没有设这些变量的。它们已各自隔离数据：Qdrant 用唯一命名的集合，Neo4j 用唯一的标签前缀或文档编号。
- kellen-workspace：七库迁移工具 `scripts/database/migrate.py` 有 4 例测试，其中 1 例连 NAS 测试库做往返回归（开关 `FLEET_PG_TEST_URL`），CI 里跳过。这个工具是一次性的，迁移早已做完。

PostgreSQL 表结构与迁移测试：

| 仓库 | 用例 | CI 里跑没跑 |
|---|---|---|
| user | 9 | 跑（CI 起了 `postgres:18` 服务容器） |
| ai | 10 | 跑 |
| ai-memory | 8 | 跑 |
| message | 13（3 类） | 跑 |
| rag、mcp、report | 各 2 | 跑 |
| ai-agent | 1 | 从没跑过（CI 没起 PostgreSQL） |
| utils | 5（4 类） | 从没跑过（CI 没起 PostgreSQL） |

7 个服务（user、ai、ai-memory、rag、mcp、report、message）各带一份 129 行的 `PostgresqlSchemaFixture`。其中 6 份相同；message 那份把类改成 public、两个生命周期方法改成 protected，供别的包继承。

### 对象存储现状（12-09 只读核对）

- **配置在哪**：对象存储由 ai 的存储控制台（admin-web 的“文件存储”页）管理。配置存在 ai 库，凭据用 AES-GCM 加密，不走 Nacos 或配置文件。控制台有四种类型：MinIO、S3 兼容、阿里云 OSS、腾讯云 COS。
- **地址白名单**：MinIO 和 S3 兼容类型的地址，必须列在 ai 的 OS 环境变量 `AI_STORAGE_ALLOWED_ORIGINS` 里。它由 `StorageBootstrap` 读取，按 kellen-workspace `docs/service-environment.md` 放在 ai 的私有 JSON 里。IDEA 运行配置的 `envFilePaths` 指向受管的 `service.env`，每次启动前由准备步骤按私有 JSON 重新生成（12-09 核对：ai 的运行配置走这条受管路径）。
- **MinIO 和 S3 兼容是同一套实现**：
  - ai 的 `StorageNativeFactory` 对这两种类型，都用 MinIO 的 Java 客户端 `io.minio:minio`（utils 现用 8.6.0）构建 X File Storage 的 `MinioFileStorage`。
  - utils 的 `PrivateObjectStorageService` 也用这个客户端生成表单签名。
- **github-dev 里的配置**：一共三条。OSS 是新上传的默认，另有 COS 一条、MinIO 一条（`minio-private`，私网地址）。
  - NAS 上 44 个容器和本机都没有 MinIO 服务端，所以 MinIO 这条已经失效。
  - “历史空平台”映射到的正是这条 MinIO 配置。控制台规则不许删被映射的配置，映射本身也只能在设置初建时改。
  - 文件表 `ai_file_object` 为 0 行。
- **表单直传现在没有入口**：`createUploadPolicy` 唯一的入口 `ManagedPrivateStorage.upload()` 没有调用方。普通用户的直传接口早已退役，ai 的 AGENTS.md 也写明不提供。
- **“允许新写入”开关**：每条配置上有 `upload_enabled`（列注释“仅控制新写入”）。只有打开它的配置，才能设成新上传的默认平台；控制台探针不看它。
- **utils 的 Spring 装配也没人用**：没有服务再配置 `dromara.x-file-storage`（`storage.yaml` 已退役），所以 `ObjectStorageConfig`（`@EnableFileStorage`）没有用处。ai 按每条配置自己构建 X File Storage 实例；全部仓库里引用 `FileStorageService` 的，只有 ai 的 `StorageNativeFactory` 和 utils 的适配类。
- **MinIO 本身**：社区版服务端已停更，仓库已归档。MinIO 的 Java 客户端还在维护（9.0.4，2026-10-30 发布），但 README 里的 API 文档链接已经指向商业版 AIStor。

### 问题

1. **中间件回归靠人记着跑**：连 NAS 的测试在 CI 里不跑（CI 连不到 NAS），本机跑又要私有 env 和测试账号。
2. **测试互相影响**：它们共用 NAS 上的测试库、账号和主题，状态会残留，还占用 NAS 本来就紧的内存。
3. **凭据难维护**：测试凭据放在本机私有文件里，换机、轮换都要处理。
4. **夹具重复**：同一个 PostgreSQL 夹具有 7 份。
5. **对象存储没法测，MinIO 也该删**：
   - MinIO 服务端停更，官方镜像匿名拉不到，CI 里起不来测试用的服务端；
   - github-dev 那条 MinIO 配置已经失效；
   - 控制台还提供 MinIO 类型，代码里两种类型也都绑在 MinIO 的客户端上。

## 目标、非目标与反目标

### 目标

1. **CI 里实际跑**：凡是用到中间件的测试，都在 CI 里实际跑。PostgreSQL、RocketMQ、Nacos、Seata、Keycloak、OpenBao、S3 兼容对象存储，以及 rag 的 Python 引擎用的 Qdrant、Neo4j，每次起新的临时容器，跑完即删。
2. **不依赖 NAS 和私有凭据**：测试凭据在运行时随机生成，仓库和 CI 都不需要测试密钥。
3. **结果确定**：结果只由代码和镜像决定。镜像按“版本 + 摘要”锁定在一处；每个测试用自己的库（或 schema）、主题、命名空间、用户和桶。
4. **本机照常工作**：本机没有 Docker，`./gradlew test`、`build`、`publishToMavenLocal` 照常通过，容器测试的源码照常编译。
5. **没真跑就失败**：CI 里容器测试被跳过、报告缺失或用例数为零，都判失败。
6. **夹具合一**：7 份 PostgreSQL 夹具合成一份公共的。
7. **删掉 MinIO**：
   - 控制台去掉 MinIO 类型，ai 与 admin-web 两边都去掉；
   - S3 兼容类型改用 AWS SDK for Java v2；
   - utils 和 ai 都不再依赖 `io.minio:minio`；
   - 失效的 `minio-private` 配置删掉。
8. **RustFS 上 NAS**：RustFS 部署到 NAS，作为 github-dev 的 S3 兼容存储接进控制台，控制台探针通过。
9. **OSS、COS 不删不改**：两者的代码、测试、配置和表单签名都保持原样，新上传的默认平台仍是 OSS。运行验收时对两者各跑一次探针，确认照常读写。
10. **删掉没人用的 Spring 装配**：utils 里 X File Storage 的 Spring 装配（`ObjectStorageConfig`）没有服务在用，删掉。
11. **迁移工具那一例退役**：kellen-workspace 七库迁移工具连 NAS 的那一例往返回归删掉，连同只给它用的 `tests/database/MigrationPostgresqlTest.java`；工具本身和 3 例合成数据测试保留。

### 非目标

- 本机装容器运行时（维护者规定中间件不装本机）。
- 多个服务一起起的系统测试或端到端测试（等第四项“镜像交付”之后）。
- Redis、Toxiproxy 测试夹具（第二项“熔断限流”时做）。
- 开发期容器、环境隔离（第三项）。
- 改运行期验收工具：全链路核对 `run_chain_verify.py` 照旧连真实环境。
- `GatewayClientTracingAgentTest`（javaagent 开关，与中间件无关）不动。
- 改 OSS、COS 的任何东西，包括新上传的默认平台（仍是 OSS）。
- RustFS 网页控制台这次关掉。以后要开，按 OpenBao 网页界面的做法：mkcert 证书、Keycloak OIDC 登录、只放管理组。
- RustFS 这次不接 NAS 的观测组件。对象数据不做备份，与 NAS 上 PostgreSQL 的现状一致（维护者定过先不做备份）。
- 存储适配现在只有 ai 在用，按 utils 规则也许该挪进 ai，这次不挪。
- S3 兼容（RustFS）的表单直传以后真要做，另行设计。

### 反目标（技术上能跑，但出现就算失败）

- CI 里有容器测试被跳过，却显示绿色。
- 测试还连 NAS 或任何共用的外部状态。
- 用固定 `sleep` 赌时序，或靠执行顺序在测试之间传状态。
- 仓库或 CI 日志里出现凭据。这 12 个仓库都是公开仓库，CI 日志谁都能看。
- 为了让容器测试在本机能跑，另写一套只在本机生效的逻辑。
- 删完以后，代码、依赖、配置或现行文档里还把 MinIO 当作可选项（历史记录和“已删除”的说明除外）。
- 应用用 RustFS 的根密钥访问存储。
- OSS、COS 的代码、测试或配置被改动，或它们的读写因本次改动出问题。
- 任何密钥出现在对话、日志、Git 或 Wiki 里。

## 方案比较

### 容器在哪起

| 做法 | 要点 | 结论 |
|---|---|---|
| A. 测试代码里用 Testcontainers 起，只在 GitHub 托管机上跑 | 每个测试按需起临时容器；Spring Boot 官方文档的做法；托管机自带 Docker | 维护者 12-09 选定 |
| B. 扩大 CI 的服务容器（现在 PostgreSQL 的做法） | 配置写在工作流里，与测试分开；服务容器在检出代码之前启动，读不到仓库里的 realm 与 broker 配置；测试类没法各用各的配置；RocketMQ、Nacos 的地址问题照样要解决 | 不选 |
| C. CI 里用 Docker Compose 起整套 | 适合多服务的系统测试（DolphinScheduler 的 api-test 就这样做）；对单仓库的集成测试偏重，也与测试代码分开 | 留给以后的系统测试 |
| D. 保留连 NAS 的测试 | CI 连不到 NAS；共用状态；要私有凭据 | 维护者选退役 |
| E. Testcontainers 远程用 NAS 的 Docker | NAS 登录用户要有 Docker 权限（等同 root）；占 NAS 内存；链路慢 | 维护者未选 |
| F. 本机装 Colima、Docker Desktop 或 Podman | 12-08 调研的推荐 | 与 12-09 维护者的规定冲突，不选 |

### 对象存储服务端用什么

| 候选 | 许可证 | 情况 | 结论 |
|---|---|---|---|
| MinIO 社区版 | AGPL-3.0 | 2025-10 发了最后一版，仓库已归档，官方镜像匿名拉不到 | 删除 |
| AIStor Free | 商业许可 | MinIO 的商业版，不开源；免费档只许单节点，要申请许可证密钥 | 不选（不开源） |
| RustFS | Apache-2.0 | 对比见“主流依据” | 选用：测试与 NAS 用同一版本 |
| SeaweedFS | Apache-2.0 | 最成熟（2014 年起），其余各项不如 RustFS | 备选 |
| Silo | AGPL-3.0 | MinIO 的社区分支，2025-10 才分出来 | 不选 |
| Garage | AGPL-3.0 | 定位中小规模自建，热度低一档（约 5 千星） | 不选 |
| Ceph（k8s 上用 Rook） | LGPL | 大规模多机的主流；对 NAS 单机和测试都太重 | 不选 |

### S3 兼容存储用什么 Java 客户端

| 做法 | 要点 | 结论 |
|---|---|---|
| AWS SDK for Java v2 | AWS 官方，Apache-2.0。Apache Iceberg 的集成测试就用它连 RustFS（`endpointOverride` 加 `forcePathStyle(true)`）。X File Storage 2.3.0 已有对接实现 `AmazonS3V2FileStorage`，可以传入自建的客户端工厂 | 选用 |
| 继续用 MinIO 的 Java 客户端 | 是通用 S3 客户端，还在维护；但属于 MinIO 公司，文档已指向商业版，维护者要求删掉 MinIO | 不选 |
| AWS SDK for Java v1（X File Storage 的 `AmazonS3FileStorage`） | 2025-12-31 已停止支持 | 不选 |

### 浏览器表单直传

- **OSS、COS**：维护者 16:57 定，保留不动。
- **MinIO**：随 MinIO 一起删。
- **S3 兼容（RustFS）**：这次不提供，以后要再设计（维护者 16:2x 的意见）。理由：
  - 原来靠 MinIO 的 Java 客户端生成；
  - AWS SDK for Java v2 不支持生成表单签名：需求 aws-sdk-java-v2#1493 在 2019-10-31 提出，至今未关闭；
  - 要做就得自己写一段签名算法。

  对 S3 兼容平台请求表单签名，明确报“不支持”，不静默失败。以后真要做，再按当时的主流设计：用预签名 PUT，或者等 SDK 支持表单签名。

### RustFS 网页控制台（我的决定，可改）

这次用 `RUSTFS_CONSOLE_ENABLE` 关掉网页控制台，端口也不发布。理由：

- 建桶、建用户、设策略都是一次性工作，用一次性容器跑脚本就能完成，脚本还能留在仓库里重复执行。
- 控制台一对外，就要一并接 Keycloak 登录和管理组，否则只能靠根密钥登录。

以后要网页管理，按 OpenBao 网页界面的做法再开。

### rag 的 Python 测试怎么起容器（我的决定，可改）

| 做法 | 结论 |
|---|---|
| 在 CI 作业里用 `docker run` 起容器，连接信息经环境变量交给测试 | 选用。Neo4j 官方的 neo4j-graphrag-python、qdrant-client 都这样做；rag 这 3 个测试本来就按环境变量取连接信息，测试代码基本不用改 |
| 测试自己起容器（testcontainers-python） | 不选。它是 Testcontainers 官方的 Python 版，Qdrant 官方文档也列了它；但上面几个同类项目都没用它。它的 neo4j 附加项还要求 Neo4j 驱动 6 以上，rag 锁定的是 5.28.8 |
| GitHub 的服务容器（`services:`） | 不选。服务容器在所有步骤之前创建，用不上步骤里随机生成的口令，只能写固定口令或关掉鉴权：前者把口令放进仓库，后者测不到带鉴权的连接 |

这与 Java 侧不同：Java 侧由测试自己起容器（Testcontainers），那是 Java 这边的多数做法。两边各按本生态的多数做法来。

维护者 17:1x 选“一起改”时，选项里写的是用 testcontainers-python；核对同类项目后，改成上面的做法。

## 设计

### 总体

- **测试套件**：每个用到中间件的仓库加一个 Gradle JVM 测试套件 `integrationTest`。
  - 源码放 `src/integrationTest/java`，资源放 `src/integrationTest/resources`。
  - 起容器的测试都放这里，类名以 `IT` 结尾；不起容器的留在 `test`。抽象基类和支撑类不以 `IT` 结尾。
  - `check` 依赖 `integrationTest`，排在 `test` 之后（`shouldRunAfter`）。这与 Gradle 文档的示例、Spring Boot 自己的 `dockerTest` 一致；fleet-identity 的 `tlsTest` 已经是这种 JVM 测试套件。
- **本机跳过、CI 必跑**：容器测试类标 `@Testcontainers(disabledWithoutDocker = true)`，Spring Boot 自己的 Docker 测试也这样写。
  - 本机没有 Docker，这些类整类跳过，`build` 照常通过。
  - CI 有 Docker，必须实际跑，由 CI 的汇总检查兜底（见“CI”）。
- **公共测试支撑**：utils 仓库加子项目 `fleet-test-support`（坐标 `com:fleet-test-support`），放镜像目录、各中间件的容器和 PostgreSQL 夹具。各仓库的 `integrationTest` 依赖它。Spring Boot 也把这类东西单独放在 `spring-boot-docker-test-support` 模块里。
- **退役 NAS 路径**：去掉所有连 NAS 的环境变量开关和私有 env 依赖。NAS 上的测试资源最后逐项问过维护者再清。
- **删掉 MinIO，RustFS 上 NAS**：见下面两节。OSS、COS 不动。

### fleet-test-support

utils 仓库的新子项目，第一版 1.0.0，发布方式同 fleet-identity。内容：

- `TestImages`：枚举，每项一个镜像（仓库名、版本、摘要），给出 `DockerImageName`。写法照 Spring Boot 的 `TestImage`，多锁一个摘要（理由见“主流依据”）。
- 各中间件的容器：每个 JVM 共用一份，第一次用到时启动，JVM 退出后由 Ryuk 清掉。对外只给连接信息和本次生成的凭据。不开 Testcontainers 的复用（reuse）开关。
- `PostgresqlSchemaFixture`：以 message 那份为准（public 类，protected 生命周期方法）。连接信息改从共用的 PostgreSQL 容器取，不再读 `FLEET_PG_TEST_*`；“每个测试独占 schema”的做法不变。
- 测试 realm：`github-dev-realm.json` 从 utils 的测试资源移进来，补上 `github-user-admin` 客户端，权限照 `ops/github-dev/keycloak/terraform` 里的定义。
- 镜像地址改写：一个 Testcontainers `ImageNameSubstitutor`，默认不生效；设了私有镜像仓库前缀，才把全部镜像（含 Ryuk）改到私有仓库。给本地化部署用，见下。

依赖方向：fleet-test-support 不依赖 utils 和 fleet-identity；utils、fleet-identity、各服务的 `integrationTest` 依赖它。

集成测试要用的支撑类（如 `KeycloakEndToEndTestSupport`、`SeataProbeNode`）跟着测试移进 `integrationTest`。单元测试和集成测试都要用的，放进现有的 testFixtures。

服务 CI 取 utils 的方式不变：检出 utils，再跑 `publishToMavenLocal`。utils 根项目的 `publishToMavenLocal` 现在依赖两个子项目，要加上 fleet-test-support。8 个服务的 CI 检出 utils 时都固定在一个提交上，注释写着对应的 utils 版本（12-09 核对）。某个服务升到 utils 2.4.0 时，在同一次改动里换成 2.4.0 的发布提交。

### 镜像目录

| 中间件 | 镜像 | 版本怎么取 |
|---|---|---|
| PostgreSQL | `postgres:18.x` | 与 NAS 同一小版本 |
| RocketMQ | `apache/rocketmq:5.5.0` | 与 NAS 同版本（NAS 是 5.5 线） |
| Nacos | `nacos/nacos-server:v3.3.0` | 与 NAS 同版本 |
| Seata | `apache/seata-server` | 见下 |
| Keycloak | `quay.io/keycloak/keycloak:26.8.2` | 与 NAS 同版本（现有测试已在用） |
| OpenBao | `openbao/openbao:2.7.3` | 与 NAS 同版本（现有测试已按摘要锁定） |
| RustFS | `rustfs/rustfs:1.0.7` | 与 NAS 同版本（这次一起部署，用当前最新正式版，2026-11-26 发布） |

规矩：

- 每一项都写成“版本@sha256:摘要”。摘要取多架构清单的摘要（amd64 与 arm64 共用一个），实施时从镜像仓库取。
- NAS 上的中间件升级时，在同一次改动里更新这里。
- 与 NAS 的版本对照在实施时只读核对：只输出“是否一致”，不打印编排里的值。
- Seata：Wiki 记 NAS 跑的是 2.7.0，但公共仓库的 `apache/seata-server` 最高只有 2.6.0。实施时先核对 NAS 镜像的来源：拿得到同版本就用同版本；拿不到就用 2.6.0（与客户端同版本），并在目录里注明差异。
- Ryuk 用 Testcontainers 自带的版本，不另锁。

### 各中间件的容器要点

- **PostgreSQL**
  - 一个 JVM 共用一个容器，`PostgresqlSchemaFixture` 继续给每个测试一个独占 schema。
  - Spring 上下文测试按 Spring Boot 文档接入：`@ServiceConnection`（Boot 4.1.3 支持 PostgreSQL）或 `@DynamicPropertySource`，按测试要不要独占 schema 选。
  - utils 的 Seata 测试要的两个业务库也建在这个容器里。
- **RocketMQ**
  - namesrv 与 broker 用同一个镜像。Testcontainers 没有 RocketMQ 模块，用 `GenericContainer`。
  - 开 ACL 2.0，测试账号和密钥每次随机生成。鉴权配置项照 NAS 上 broker 配置的键名写：只读键名，值用测试值。
  - broker 登记到 namesrv 的，必须是测试 JVM 连得到的地址（宿主地址加映射端口）；否则客户端拿到的是容器内地址。
  - 现有 5 例全部保留。“错误密钥被拒”要求 ACL 真的开着；“延时”用有总时限的条件等待。
- **Nacos**
  - 单机模式。Testcontainers 没有 Nacos 模块，用 `GenericContainer`。
  - 开鉴权（NAS 从 11-21 起开了客户端鉴权），管理员口令和令牌密钥每次随机生成。
  - 客户端按“HTTP 端口 + 1000”找 gRPC 端口。映射成随机端口后，差值不再是 1000，所以用 nacos-client 3.3.0 认的 `nacos.server.grpc.port.offset`，把偏移设成映射后的实际差值。
- **Seata**
  - TC 用 file 模式，与 NAS 一致。
  - 两个探针 JVM 的 `service.default.grouplist` 指向宿主上的映射端口。
- **Keycloak**
  - 沿用现在的社区模块（dasniko `testcontainers-keycloak`），realm 从 fleet-test-support 导入。
  - 客户端密钥和测试用户口令每次随机生成。导入前替换还是导入后经 Admin API 设，由实施者定。
  - `KeycloakLiveTest` 退役。它比容器测试多核对的一点，是 issuer 走 HTTPS、证书由私有 CA 签发；改成给容器 Keycloak 开 TLS，证书由测试夹具 `TestPki` 当场签发，合约的 3 例在 HTTPS 下也跑一遍。
- **OpenBao**：现有的 `OpenBaoContainerIT` 移进 `integrationTest`，镜像改从目录取。
- **RustFS**
  - Testcontainers 没有 RustFS 模块（需求 2026-12-04 才提），用 `GenericContainer`，写法与 Apache Druid、Apache Iceberg 相同：
    - S3 端口 9000；
    - 访问密钥经 `RUSTFS_ACCESS_KEY`、`RUSTFS_SECRET_KEY` 传入，每次随机生成；
    - 等 `/health/ready` 就绪。
  - 测试里走明文 HTTP。HTTPS 由 NAS 上的探针验收覆盖。
  - 每个测试建一个随机名的桶。
  - utils 的 `MinioStorageSmokeTest` 改成 `S3CompatibleStorageIT`：
    - 在测试里自建 AWS SDK v2 客户端（路径式访问、`endpointOverride`），测 utils 的适配层；
    - 核对：服务端上传成功、对象存在；签名下载读回的内容与上传一致；不带签名、改过签名的访问都被拒；删除以后对象不存在；
    - 原来“桶名必须是 kellen-github-dev”的保护，改成“桶名必须是本次随机生成的那个”。
  - ai 新增 `StorageS3CompatibleIT`：用生产的客户端构建代码连同一种容器，走一遍控制台探针，即写入、存在、读回比对内容摘要、匿名访问被拒、清理。

#### Qdrant、Neo4j（rag 的 Python 引擎）

- 在 rag 的 `engine-evaluation` 作业里，跑 pytest 之前用 `docker run` 起一个 Qdrant、一个 Neo4j，等就绪后，把连接信息写进那 3 个测试原有的环境变量。测试代码基本不动，沿用现有的唯一命名隔离。
- 镜像与 NAS 对齐，按“版本 + 摘要”写在这个工作流里（12-09 NAS：`neo4j:5.26.33-community`、`qdrant/qdrant:v1.20.0`）。这两个镜像只有 rag 用，所以仍只锁在一处。
- Neo4j：
  - 口令在作业里每次随机生成，先用 `::add-mask::` 遮掉，再交给容器（`NEO4J_AUTH`）和测试。
  - 与 NAS 一样用 `NEO4J_PLUGINS` 启用 APOC。官方镜像自带 APOC 核心包（12-09 在 NAS 上核对：labs 目录里有 `apoc-5.26.33-core.jar`），入口脚本发现本地已有就直接装，不联网下载。
  - 社区版只有一个用户库，测试沿用现有的标签前缀与文档编号隔离。
- Qdrant 端口只绑运行机本地，不设访问密钥，与现在测试的连法一致。
- 没真跑就失败：这 3 个测试单独一步跑，输出 JUnit 报告；判据与 Java 侧相同，缺报告、有跳过、用例数为 0，都判失败。
- 本机没有这些环境变量，照旧显示为跳过。
- 完全在内网跑：把这两个镜像同步到自建镜像仓库，改工作流里这一处的镜像地址。

### 删掉 MinIO

#### utils

- `build.gradle`：
  - 删 `minioVersion` 和 `io.minio:minio`。
  - X File Storage 从 `x-file-storage-spring` 换成核心包 `x-file-storage-core`。构建器 `FileStorageServiceBuilder`、`AmazonS3V2FileStorage`，以及 OSS、COS 的实现类都在核心包里（已核对 2.3.0 制品），本稿不再需要它的 Spring 集成。换包后用依赖树核对，没有丢掉别处在用的传递依赖。
  - 加 AWS SDK for Java v2：BOM 加 `s3`，用 `api` 暴露（ai 构建客户端要用到）。BOM 取当前最新版（12-09 为 2.60.2）。只用同步 HTTP 客户端，依赖树里有异步的 Netty 客户端就排除。
- `PrivateObjectStorageService`：
  - 支持的平台从“MinIO、OSS、COS”改为“S3 兼容（`AmazonS3V2FileStorage`）、OSS、COS”。
  - `createUploadPolicy` 删掉 MinIO 分支和 `minioUploadHost`；OSS、COS 分支不动；S3 兼容平台明确报“不支持”。
  - 其余方法（核对属主、核对存在、签名查看地址、服务端写入）让 S3 兼容也能用，OSS、COS 的逻辑不动。
  - 去掉 `@Service`，改为由调用方传入 `FileStorageService` 构造。ai 现在已经是这样用的。
- 删 `ObjectStorageConfig`（`@EnableFileStorage`）。
- 测试：
  - 删 `MinioStorageSmokeTest`（换成集成测试 `S3CompatibleStorageIT`）、`ObjectStorageConfigTest`，以及只测 MinIO 的用例。
  - OSS、COS 的测试一行不改，照常通过。
  - 新增一例：S3 兼容平台请求表单签名时报“不支持”。
  - `OssSpecificCodeRemovedTest` 这类守卫测试按新边界改写，例如断言类路径上没有 `io.minio`。
- 文档：README、`UTILS_TOOL_CATALOG.md`、`ops/github-dev` 里提到 MinIO 的现行内容，改成“S3 兼容（RustFS）”或删掉。历史审计记录不改。
- 版本 2.3.0 → 2.4.0：删了公开类和 MinIO 依赖、换了 X File Storage 的包，按 utils 的版本规则升次版本，并写清迁移做法、对消费者的影响和回滚。消费者只有 ai。

#### ai

- **控制台类型**：去掉 `MINIO`，保留 `S3_COMPATIBLE`（显示名“S3 兼容存储”，RustFS 按它配置）、`ALIYUN_OSS`、`TENCENT_COS`。类型清单、校验、工厂三处同步改；OSS、COS 的条目和分支不动。
- **`StorageNativeFactory` 的 S3 兼容分支**：改用 AWS SDK v2 构建 `S3Client` 和 `S3Presigner`，经自建的客户端工厂交给 X File Storage 的 `AmazonS3V2FileStorage`。
  - 两者都用路径式访问，`endpointOverride` 用配置里的地址。
  - 区域为空时用 `us-east-1`（SDK 要求有区域）。
  - 超时、不重试、不跟随重定向，都沿用现在的设置：连接 3 秒，读写 5 秒。
- **数据迁移**：新增一个 Flyway 版本，按顺序做三步：
  1. 如果“历史空平台”映射到一条 MinIO 配置，且文件表里没有平台为空的文件，就把映射改成当前的默认平台，设置行的版本号加 1。github-dev 里会改成 OSS，这也符合文件表平台列注释的原意：“空值为迁移前 OSS”。
  2. 软删除 MinIO 配置，做法与控制台的删除接口相同（标记删除、版本号加 1）。条件照控制台删除接口的检查：不是默认平台或历史映射、没有文件引用、没有进行中的探针。
  3. 如果还剩未删除的 MinIO 配置（例如它是默认平台，或有文件引用），迁移报错停下，交给维护者决定。github-dev 不会走到这一步。

  补充三点：
  - 迁移前，在 NAS 上用 `pg_dump -t` 备份三张存储表。
  - ai 的 AGENTS.md 要求“历史空平台映射必须稳定、被映射的配置不许删”。这次是一次性例外：映射到的 MinIO 服务端已经不存在，也没有任何文件依赖这条映射。规则本身不改，例外写进迁移脚本的注释和 ai 的变更说明。
  - 迁移只改数据，不改表结构。
- **测试**：
  - MinIO 相关的单元测试改成 S3 兼容；OSS、COS 的测试不改。
  - 集成测试新增 `StorageS3CompatibleIT`（见上一节），以及迁移测试 2 例：先迁到上一版、造好数据，再迁到本版。
    - 一条没被引用的 MinIO 配置，加上指向它的历史映射：迁移后映射改为默认平台，配置被软删除。
    - 一条被文件引用的 MinIO 配置：迁移必须报错。
- **版本** 2.1.4 → 2.1.5。ai 的版本规则是破坏性改动也按同一进位顺序编号，另写迁移与回滚，见“回滚”。
- **文档**：README 里的 MinIO 改成“S3 兼容（RustFS）”。11-11 的存储控制台设计稿是历史记录，不改。

#### admin-web

只删 MinIO，OSS、COS 不动：

- 类型定义 `apps/ai/src/services/types.ts` 的 `StorageProvider`，和存储模型 `storageModel.ts` 的 `STORAGE_PROVIDERS`，都去掉 `MINIO`。
- 单元测试、页面测试和 e2e 夹具里的 MinIO 数据改用 S3 兼容；只为 MinIO 写的用例删掉（12-09 扫描：连同上面两处共 6 个文件）。
- 上线要等 ai 的迁移跑完：admin-web 解码配置列表时，遇到不认识的类型直接报错（`INVALID_STORAGE_PROVIDER`），先上线会让“文件存储”页打不开。类型列表里不认识的类型它会过滤掉，所以 ai 退回旧版时，新版 admin-web 照常能用。
- 版本按 admin-web 自己的规则顺延（12-09：根 1.2.6，ai 子应用 1.2.5）。

### RustFS 部署到 NAS

在 ai 合入并重启之后做。改 NAS 的步骤都按现有规矩：先备份；编排读改都用解析器，只输出结构与键名；改编排用临时容器；执行时固定 `-p orb_env`；不动 orb-litellm；不打印任何值。

1. **准备**（只读）
   - 核对 NAS 的可用内存、磁盘空间，以及候选宿主端口是否空闲。
   - 比对 NAS 与 Mac 的时钟（各取一次 Unix 时间）。差得多就停下回报，原因见“本地化部署”的时间同步。
   - 镜像按摘要在 Mac 上用 crane 下载，再 `docker load` 进 NAS。NAS 直接拉 Docker Hub 常失败，这是第 5 阶段起的做法。
2. **编排**：新增服务 `orb-rustfs`。
   - 镜像 `rustfs/rustfs:1.0.7@sha256:…`，与测试镜像目录用同一项。
   - 数据目录放在编排目录下，叫 `rustfs_data`，属主 `10001:10001`（镜像以非 root 用户 10001 运行）。绑定挂载的权限按 NAS 的规矩处理（属主或 `user:`）。
   - S3 接口走 HTTPS：
     - 证书由 mkcert 签发，CA 和主机名与 Keycloak、OpenBao 网页界面相同；
     - 证书挂到 `/opt/tls`，并设 `RUSTFS_TLS_PATH`；
     - 宿主端口按 NAS 现有的 18xxx 习惯，选一个空闲的。
   - 网页控制台用 `RUSTFS_CONSOLE_ENABLE` 关掉，端口不发布。
   - 根密钥在 NAS 上的临时容器里随机生成，只写进编排，不离开 NAS。
   - 健康检查照官方 `docker-compose-simple.yml` 的写法：开了 TLS 会自动改走 HTTPS。
   - 日志走容器标准输出。内存上限先设 512 MiB，按实测调整。重启策略与其他中间件一致。
   - 用 `up -d --no-deps orb-rustfs` 启动。
   - 新端口如果从 Mac 连不上，不改任何组网配置，停下回报维护者。
3. **初始化**：用一次性容器执行。脚本放在 utils 的 `ops/github-dev/rustfs/`，可以重复执行。
   - 建 github-dev 用的桶：私有，不配匿名策略。
   - 建应用用户，并给它一条只限这个桶的策略（读、写、删、列）。
   - 应用密钥只经 ssh 管道，在 NAS 的初始化容器和本机一个 0600 的私有文件之间传递，放在仓库之外。不经过对话，不打印。
   - 如果做不到“只限一个桶”的权限，就停下回报，不退回去用根密钥。
4. **接进控制台**
   - 改 ai 的私有 JSON（按 `docs/service-environment.md` 绑定的那份）里的 `AI_STORAGE_ALLOWED_ORIGINS`：加上 RustFS 的地址，去掉旧 MinIO 的地址。改前备份；用解析器只改这一个键，不打印取值。
   - 不要改 `envFilePaths` 指向的 `service.env`：它在每次启动前按私有 JSON 重新生成，直接改会被覆盖。
   - 然后用 IDEA MCP 重启 ai，启动前的准备步骤会带上新值。地址白名单只在新建配置时检查，所以这一步要在维护者新建配置之前做完。
   - 维护者在 admin-web 的“文件存储”页新建一条“S3 兼容存储”配置：
     - 地址填 RustFS 的 HTTPS 地址，区域留空；
     - “允许新写入”关着：它没有表单直传，不作新上传的默认平台（默认仍是 OSS），探针也不看这个开关；
     - 密钥从上面那个私有文件复制。

     保存后，删掉本机的密钥文件。从此应用密钥只在 RustFS 和 ai 库（密文）里。
   - 维护者在页面上跑这条配置的探针，我读回探针结果（只看状态）。默认平台不动，仍是 OSS。

### 各仓库的改动

| 仓库 | 移进 `integrationTest` 的测试 | 另外 | 版本（推送前按远端顺延） |
|---|---|---|---|
| utils | PostgreSQL 5 例、RocketMQ 5 例、Seata 1 例、Keycloak 合约 3 例（明文、HTTPS 各一遍）、对象存储 1 例 | 新子项目 fleet-test-support；删 MinIO（含它的表单签名分支）和 Spring 装配；RustFS 初始化脚本；OSS、COS 不动 | 2.3.0 → 2.4.0；fleet-test-support 1.0.0 |
| fleet-identity | OpenBao 8 例 | — | 1.1.0 → 1.1.1 |
| user | PostgreSQL 9 例、Keycloak 账号 1 例 | 删本地夹具 | 1.7.0 → 1.7.1 |
| ai-agent | PostgreSQL 1 例（第一次在 CI 上跑）、Nacos 1 例 | — | 0.6.3 → 0.6.4 |
| ai | PostgreSQL 10 例；新增 S3 兼容存储 1 例、迁移 2 例 | 删 MinIO 类型、S3 兼容改用 AWS SDK v2、数据迁移、删本地夹具；OSS、COS 不动 | 2.1.4 → 2.1.5 |
| ai-memory | PostgreSQL 8 例 | 删本地夹具 | 1.4.7 → 1.4.8 |
| rag | PostgreSQL 2 例 | 删本地夹具；Python 引擎的 Qdrant 1 个、Neo4j 2 个测试改在 `engine-evaluation` 作业里起容器跑；`engineContractTest` 不动 | 1.6.3 → 1.6.4 |
| mcp | PostgreSQL 2 例 | 删本地夹具 | 1.5.7 → 1.5.8 |
| report | PostgreSQL 2 例 | 删本地夹具 | 1.4.7 → 1.4.8 |
| message | PostgreSQL 13 例（3 类） | 删本地夹具；`manual-rpc` 标签照旧排除 | 1.5.9 → 1.6.0 |
| admin-web | — | 删 MinIO 类型（类型定义、存储模型、测试与夹具）；OSS、COS 不动 | 按 admin-web 的规则顺延 |
| kellen-workspace | — | 迁移工具连 NAS 的那一例退役，连同 `tests/database/MigrationPostgresqlTest.java`；本设计稿与计划 | — |

补充说明：

- **utils 依赖**：8 个服务的 utils 依赖随各自的改动升到 2.4.0，同一次改动里把 CI 检出 utils 的固定提交换成 2.4.0 的发布提交。服务 CI 按固定提交取 utils，utils 主干前进不影响它们，所以 utils 合入后不用暂停往服务主干推送。IDEA 的组合构建用的是 utils 主干源码，见“执行顺序”第 2 步。
- **服务版本**：服务只升修订号，依据是 utils 的 AGENTS.md：构建脚本改了就升版本。ai 另有生产改动，同样只升一次。
- **测试改名**：整类都连中间件的测试类（`*LiveTest` 等）改成 `*IT`，用 `git mv` 保留历史。`NativeDynamicDataSourceTest` 的 3 例里只有 Seata 代理那一例连库：把这一例移到新类 `NativeDynamicDataSourceSeataIT`，另外两例留在 `test`。
- **意外的生产改动**：除存储相关的改动外，如果哪里必须改生产代码才能接上容器（例如 Nacos 客户端参数），单独提交，并在该仓库补做运行期验收。

### CI

9 个仓库的 CI 都这样改：

- 删掉 `services: postgres` 和 job 级的 `FLEET_PG_TEST_*`。
- 在 `Test` 之后加一步 `./gradlew integrationTest`。
- 加一步汇总检查，替换 utils 现有的“Container test summary”：
  - `src/integrationTest/java` 下每个 `*IT.java`，都要有对应报告，用例数大于 0，跳过、失败、错误都为 0。
  - 任一条不满足就判失败。这同时兜住“本机跳过”的写法在 CI 上漏跑。
- 上传 `integrationTest` 的报告，供失败时排查。报告里不含凭据。
- 没有 `workflow_dispatch` 的仓库补上（utils、ai-agent、ai-memory、mcp、report），便于在分支上手动跑完整 CI。
- 给 job 设总时限，防止卡住的容器一直占着机器。建议 30 分钟，utils 按实测定。
- 运行机保持 `ubuntu-latest`，现在是 Ubuntu 26.04，带 Docker 29.4.2。这 12 个仓库都是公开仓库，GitHub 标准托管机对公开仓库免费。
- Docker Hub 匿名拉取每 6 小时限 100 次（按 IP）。一次 CI 最多拉 8 个镜像，通常够用。真被限流，再加一个只读令牌，作为 CI secret 登录用；现在不预先加。

rag 另外改 `engine-evaluation` 作业：起 Qdrant、Neo4j，跑那 3 个测试，加同样的汇总检查（见“Qdrant、Neo4j（rag 的 Python 引擎）”）。kellen-workspace 的 CI 不用改。

### 本机怎么验证

- 本机没有 Docker。`./gradlew build` 会编译 `integrationTest` 的源码，容器测试显示为跳过；`test`、`publishToMavenLocal` 不受影响。
- 容器测试的结果以 CI 为准。仍按现在的规矩：本机验证后合入 main，再读回那个精确提交的 CI。
- 新增或修改涉及网络、并发、超时的容器测试，合入前先在分支上用 `workflow_dispatch` 连跑三次，全绿才合。这一条代替 TESTING_SPEC 里的“本机连续三轮”。
- utils 改了依赖，各仓库也新增了源码集，所以要请维护者在 IDEA 里重新加载 Gradle。
- admin-web 本机构建与测试通过，它不涉及容器。

### 退役 NAS 上的测试路径

1. 删掉测试里所有连 NAS 的开关：`FLEET_PG_TEST_*`、`FLEET_MQ_TEST_*`、`FLEET_SEATA_LIVE`、`FLEET_KC_TEST_*`、`XFS_SMOKE_*`、`NACOS_A2A_IT`，以及 kellen-workspace 迁移测试里的 `FLEET_PG_TEST_URL`。rag 那 3 个测试的开关（`RAG_TEST_QDRANT_URL` 等）保留，改由 CI 作业指向临时容器。随各仓库的改动一起做。
2. 本机私有工具：列出只为这些测试服务的脚本和 env 文件（如 `run_pg_tests.py`、`run_pg_kc.sh`、`fleet-mq-test.env`、`fleet-kc-test.env`），逐个确认没有别的用途，问过维护者后删除。`run_chain_verify.py` 这类运行期验收工具保留。
3. NAS 上的测试资源：测试库与测试角色、RocketMQ 测试账号与主题、Keycloak 测试用户、Nacos 里测试留下的注册，以及 Neo4j、Qdrant 上测试留下的数据等。
   - 逐项核对还有没有别的使用方，例如全链路核对用的测试用户。
   - 用选择框逐项问过维护者再清。
   - 清之前按 NAS 的规矩先备份。
4. 对象存储冒烟测试原来连的桶：只记下它不再被测试使用，删不删由维护者定。

第 2、3 步在所有仓库的 CI 都稳定之后才做。

### 文档

- 9 个仓库 `docs/ai-coding/TESTING_SPEC.md` 的“外部环境”一节改写：
  - 集成测试一律用容器，只在 CI 起；
  - 不再有环境变量开关；
  - 三轮稳定性改在 CI 上做。

  “必跑命令”一节不变。
- utils 的 `MQ_SPEC.md` 的“测试”一节同步改。
- utils 加 fleet-test-support 的说明，写清镜像目录的维护规矩：NAS 升级时一起改。
- utils 的 `ops/github-dev` 运维说明加一节 RustFS：服务、端口、证书、初始化脚本、应用用户、回滚。
- LLM-Wiki：路线页、NAS 中间件清单、文件存储主题页、utils 与各服务的仓库页、待复核。按 llm-wiki-archive 归档。

### 执行顺序

1. **utils**，分两步：
   1. 先在分支的 CI 上，把最没把握的三件跑通：
      - RocketMQ 的地址登记；
      - Nacos 的 gRPC 偏移；
      - 经 X File Storage 用 AWS SDK v2 连 RustFS：路径式访问、预签名下载、匿名被拒，以及 SDK 默认的上传校验和与 RustFS 兼容（不兼容就把 `requestChecksumCalculation` 设成 `WHEN_REQUIRED`）。

      哪件不行就停下来，回来定。例如 RustFS 不满足，就换 SeaweedFS 再试。
   2. 再完成 fleet-test-support、删 MinIO、utils 与 fleet-identity 的测试迁移、CI 和文档。分支 CI 连续三次全绿后合入，然后把 fleet-test-support 1.0.0、utils 2.4.0、fleet-identity 1.1.1 发到私有 Maven。这次 utils 要发三个制品，与平时“只发根项目”不同。
2. **ai 与 admin-web** 紧接着做。utils 2.4.0 去掉了 ai 在用的 MinIO 客户端，而 IDEA 的组合构建用的是 utils 源码，所以在 ai 合入之前，不要在 IDEA 里重启 ai。
   1. ai 做完控制台类型、S3 兼容客户端、数据迁移、测试迁移，CI 绿了合入。
   2. 重启 ai 之前，在 NAS 上备份三张存储表。
   3. 请维护者在 IDEA 重新加载 Gradle，再用 IDEA MCP 重启全部服务。
   4. 跑一遍 `run_chain_verify.py`，并核对 ai 的迁移结果（见“验收”）。
   5. admin-web 删 MinIO 类型，CI 绿了合入，按它现在的运行方式重启。要等 ai 重启、迁移跑完之后再上线（原因见上面 admin-web 一节）。
3. **NAS 部署 RustFS，接进控制台**：做法见上一节，最后跑三条配置的探针。
4. **其余服务**逐个做，每个仓库 CI 绿了再做下一个：
   - 先 message：PostgreSQL 用例最多，它的夹具是其余几份的超集。
   - 再 user（Keycloak 账号）、ai-agent（Nacos，以及第一次在 CI 上跑的 PostgreSQL 用例）。
   - 最后 ai-memory、rag（连同 Python 引擎的 3 个测试）、mcp、report。
   - kellen-workspace 退役迁移工具连 NAS 的那一例：不依赖其他步骤，随时可做。
5. **退役**：全部绿了、运行验收也过了之后，先退役私有工具，再清理 NAS 测试资源，都逐项问维护者。
6. **归档 Wiki**。

### 回滚

- **各仓库**：改动是独立提交，可以单独回退。已发布的制品不可变，有问题就发新版本。
- **utils 与 ai**：一起退回 utils 2.3.0、ai 2.1.4。
  - 库不用动：迁移只软删了 MinIO 配置、改了历史映射，没有改表结构，旧版照常读写。
  - 旧版 ai 处理 S3 兼容类型用的是 MinIO 的 Java 客户端。它是通用 S3 客户端，应能连 RustFS；回退后跑一次探针确认。
  - 被软删的 MinIO 配置不必恢复，它指向的服务端已经不存在。真要恢复，用迁移前的备份。
- **admin-web**：可以单独退回，也可以不退。新版遇到旧版 ai 时，会把类型列表里的 MinIO 过滤掉；被软删的 MinIO 配置，旧版 ai 也不会再列出。
- **NAS 上的 RustFS**：
  1. 先删控制台里的 RustFS 配置。它不是默认平台、没有文件引用时可以删。
  2. 再恢复编排备份，停掉并移除服务；`AI_STORAGE_ALLOWED_ORIGINS` 恢复改前的备份。
  3. 数据目录保留，删不删由维护者定。
- **测试资源**：所有仓库的 CI 稳定之前，NAS 上的测试资源和私有工具都不动；回退后，旧的连 NAS 路径还能用。NAS 测试资源清掉以后再想回到旧路径，要重建测试账号。这可以接受，因为那时容器路径已经验证过。

## 本地化部署

- **镜像与插件**
  - 所有镜像都是开源镜像，来自 Docker Hub 和 quay.io。
  - 要完全在内网跑：把镜像目录里的镜像连同 Ryuk，同步到自建镜像仓库（例如 Harbor 或 CNCF Distribution，按规矩部署在 NAS 上，到时另立项），再设好镜像地址改写的前缀，代码不用改。
  - NAS 上的 RustFS 镜像现在就是这样进内网的：在 Mac 上用 crane 按摘要下载，再 `docker load`。
  - Gradle 插件和 Maven 依赖沿用现有的私有 Maven，AWS SDK v2 也从那里取。
- **CI 运行机**：现在用 GitHub 托管机。完全本地化时换成自托管 runner（例如 GitHub Actions 自托管 runner 或 Forgejo Actions），机器上要有 Docker；放在哪台机器到时另定。
- **时间同步**
  - 测试里，容器和测试 JVM 用同一台机器的内核时钟，令牌和签名的校验没有钟差。要控制时间的测试照旧注入 `Clock`。
  - 运行机的系统时间，现在由 GitHub 托管机维护；自托管时由运行机的 NTP 维护。
  - 生产里，签名地址由 ai（Mac）生成、RustFS（NAS）校验，两边时钟要一致。现在 Keycloak 令牌的签发时间校验（容差 60 秒）已经要求两边一致，RustFS 沿用；部署前只读比对一次。
- **初始密钥**
  - 测试：没有长期密钥。各容器的口令、访问密钥、令牌密钥和客户端密钥，都在测试 JVM 里每次随机生成，同时交给容器和客户端。仓库和 CI 都不需要测试密钥；只有遇到 Docker Hub 限流时，才加一个只读令牌。
  - NAS 上的 RustFS：
    - 根密钥在 NAS 上生成，只在编排里，不离开 NAS。
    - 应用密钥在 NAS 上生成，经私有文件交给维护者，由维护者填进 admin-web，最终以密文存进 ai 库。私有文件用完即删。
    - 不建 1Password 条目，与“轮换后的新值只放消费方”的规矩一致。
- **TLS**：RustFS 的 S3 接口用 mkcert 证书，与 Keycloak、OpenBao 网页界面相同。ai 连 Keycloak 时已经信任这个 CA。仓库里的代码和 Nacos 模板都没配专门的信任库，看来用的是 JDK 默认信任库；实施时核对。如果确实如此，AWS SDK 的同步 HTTP 客户端也会用它，不用另配；不是的话，照 ai 信任 Keycloak 的方式配置。

## 验收

按 kellen-workspace 的规矩，各层分开记：

- **编译**：本机 `./gradlew build` 通过，包括编译 `integrationTest` 的源码；容器测试显示为跳过。
- **测试**：每个仓库的 CI 都实际跑了 `integrationTest`，汇总检查通过。用例数不少于迁移前：

  | 仓库 | 至少 |
  |---|---|
  | utils | PostgreSQL 5、RocketMQ 5、Seata 1、对象存储 1、Keycloak 合约 3 × 2 |
  | fleet-identity | OpenBao 8 |
  | user | 10 |
  | ai-agent | 2 |
  | ai | PostgreSQL 10、S3 兼容存储 1、迁移 2 |
  | ai-memory | 8 |
  | rag、mcp、report | 各 2 |
  | message | 13 |

- **MinIO 删干净**：
  - utils、ai 的依赖树里没有 `io.minio`，用 `./gradlew dependencies` 核对。
  - 代码、配置与现行文档里不再把 MinIO 当作可选项。用扫描计数核对，历史记录除外。
- **OSS、COS 没动**：两者专属的测试文件改动为空；共用文件里两者的代码分支逐行不变（审 diff 时核对）；它们的测试照常通过。
- **跳过就失败**：在 utils 的分支上演示一次。CI 里把 `DOCKER_HOST` 指向不存在的地址，容器测试整类跳过，汇总检查必须判失败。演示完删掉这个改动。
- **稳定性**：utils、ai 和 message 在分支上用 `workflow_dispatch` 连跑三次，都要全绿。
- **IDE 导入**：维护者在 IDEA 重新加载 Gradle 后，`integrationTest` 显示为测试源码集。
- **发布**：三个制品在私有 Maven 上能解析到（读回核对）。
- **运行期验收**：
  - 全部服务在 IDEA 重启后，`run_chain_verify.py` 通过。
  - ai 的新迁移已执行：未删除的配置里没有 MinIO 类型；历史空平台映射为 OSS，默认平台仍是 OSS；控制台的类型列表里没有 MinIO。
  - RustFS 这条配置的探针通过。OSS、COS 也各跑一次探针（写入、读回、删除），确认照常读写。
- **部署**：
  - NAS 上的 `orb-rustfs` 健康，内存实占记下来。
  - 应用用户只能访问自己的桶：用应用密钥建桶、读别的桶都要被拒。
  - 根密钥和应用密钥都没有出现在日志、Git、Wiki 和对话里。日志只看计数。

## 已知边界

- **配置漂移**：测试环境和 NAS 不再是同一套，配置漂移（例如 NAS 上 broker 的鉴权配置、Keycloak 的 realm）测试发现不了。补偿办法：
  - 镜像版本与 NAS 对齐，NAS 升级时一起改；
  - Keycloak 的 realm 以 terraform 为准；
  - 真实环境由全链路核对覆盖。
- **本机跑不了容器测试**：要等 CI 出结果（几分钟）。
- **Seata 版本差**：如果 NAS 用的 2.7.0 在公共仓库里拿不到，测试只能用 2.6.0。
- **依赖 GitHub 托管机和外网**：完全本地化的做法写在上面，这次不搭。
- **测试专用调整**：RocketMQ 的地址登记、Nacos 的 gRPC 偏移，生产环境不这样配。
- **RustFS 还年轻**：正式版才出来三个月，这次就上 NAS。现在 github-dev 文件表是 0 行，默认平台也仍是 OSS，出问题影响有限。
- **RustFS 数据没有备份**：只在 NAS 的一块机械盘上，与 PostgreSQL 现状一样。
- **S3 兼容没有表单直传**：AWS SDK v2 不支持表单签名，RustFS 这条只能服务端写入和签名下载，所以它的“允许新写入”关着、不作新上传默认。以后要给它浏览器直传，用预签名 PUT，或等 SDK 支持。
- **NAS 内存**：可用约 4.9 GB（12-09 读数），RustFS 再占一份。部署后看实占，必要时调上限。
- **两边起容器的方式不同**：Java 侧由测试自己起（Testcontainers），rag 的 Python 测试由 CI 作业起，各按本生态的多数做法。Python 这边的镜像写在 rag 的工作流里，不在 fleet-test-support 的镜像目录里。

## 留给实施者

- Gradle 写法（Groovy DSL）；`integrationTest` 与 `test`、`tlsTest` 的先后，三者不并发（沿用 utils 现有的约束）。
- fleet-test-support 的包名和类名（建议 `com.kellen.test.containers`），各容器的启动等待策略和超时。
- RocketMQ 地址登记的具体做法和 ACL 配置项；Nacos 鉴权初始化，gRPC 偏移用系统属性还是客户端属性；Seata TC 的 file 模式配置。
- Keycloak 随机密钥的注入方式；`github-user-admin` 的角色照 terraform 抄。
- 汇总检查的写法，可以抽成仓库里的脚本文件。
- rag 工作流里等 Neo4j、Qdrant 就绪的写法；pytest 汇总检查与 Java 侧用同一判据，脚本各写各的。
- 各镜像的摘要值和 PostgreSQL 的小版本，实施时取。
- AWS SDK v2 用哪种同步 HTTP 客户端；X File Storage 客户端工厂的写法。
- ai 迁移的 SQL 写法：删除条件照 `StorageConfigurationService.delete()` 的检查；迁移测试怎样“先迁到上一版再造数据”。
- RustFS 的宿主端口、桶名、应用用户名与策略写法；初始化用 RustFS 自己的命令行工具（rustfs/cli）还是别的工具，按哪个能完成“只限一个桶”的权限来定；证书文件在 `/opt/tls` 里的文件名照 RustFS 文档。
- 核对 admin-web 怎样打开文件查看地址：如果是脚本跨域读取，就要给桶配 CORS，只放行 admin-web 的地址。

## 主流依据

### 12-09 复查结论

12-08 的调研大部分仍成立：

- Testcontainers 2.0.5 仍是最新版，也是 Boot 4.1.3 管理的版本。
- Spring Boot 的接入方式（`@ServiceConnection`、`@DynamicPropertySource`、`@ImportTestcontainers`）没变。
- 主流项目把容器测试和单元测试分开的做法没变。

变了四处：

1. MinIO 社区版停更：仓库已归档，README 写明不再维护；Docker Hub 上的 `minio/minio` 匿名已查不到标签。
2. GitHub 的 `ubuntu-latest` 现在是 Ubuntu 26.04（Docker 29.4.2）。
3. 维护者 12-09 定本机不装中间件，12-08 推荐的“本机装 Colima”作废。
4. 小版本更新：Boot 4.2.0 已发布，但仍用 Testcontainers 2.0.5；dasniko 的 Keycloak 模块到了 4.4.1。不影响本稿。

### 测试怎么组织

- Gradle 文档的 JVM Test Suite 示例：注册 `integrationTest` 套件，`check` 依赖它。
- Spring Boot 自己的构建：
  - `DockerTestPlugin` 建 `dockerTest` 源码集和任务，`check` 依赖 `dockerTest`，`shouldRunAfter(test)`。
  - Docker 测试类写 `@Testcontainers(disabledWithoutDocker = true)`，例如 Redis 的 Docker 测试。
  - 测试支撑模块 `spring-boot-docker-test-support` 里还有 `@DisabledIfDockerUnavailable`：探不到 Docker 就禁用。
- 读过的 7 个项目里，5 个把容器测试和单元测试分开：
  - Spring Boot（`dockerTest`）；
  - JHipster（`integrationTest`，类名 `*IT`）；
  - Elasticsearch（`javaRestTest`，`*IT`）；
  - Spring AI（failsafe，`*IT`，单独的工作流）；
  - DolphinScheduler（单独的 api-test 模块）。

  另 2 个（spring-petclinic、Conductor）放在普通 `test` 里。
- 类名以 `IT` 结尾：JHipster、Elasticsearch、Spring AI 都这样写，utils 现有的两个容器测试也是。

### 容器的生命周期与接入

- Spring Boot 参考文档的 Testcontainers 一章：
  - `@ServiceConnection` 支持 PostgreSQL、Redis 等常见容器，其余用 `@DynamicPropertySource`。
  - JUnit 扩展在测试类结束时停容器，而 Spring 的测试上下文会被缓存复用。文档提醒两者冲突，建议把容器声明成 bean，或用 `@ImportTestcontainers`。
  - 本稿用“每个 JVM 共用一份、由 Ryuk 清理”，避开这个冲突。
- Testcontainers 文档：
  - 复用（reuse）是实验性功能，不适合 CI；
  - 手动控制生命周期的单例容器写法；
  - Ryuk 负责清理。
- Conductor 的测试基类用静态单例，JHipster 用静态容器。

### 只在 CI 起与 CI 机型

- Testcontainers 文档（Supported Docker environment）：支持 GitHub Actions 的 Linux 托管机。
- GitHub 文档（GitHub Actions 计费）：公开仓库使用标准托管机免费。
- GitHub runner-images：`ubuntu-latest` 现为 Ubuntu 26.04，Docker 29.4.2。

### 镜像按摘要锁定（与多数做法不同）

- 读过的 7 个项目都只锁版本号、不锁摘要；Spring Boot 的 `TestImage` 也只写版本号。
- 本稿多锁摘要，理由有三：
  - kellen-workspace 的 AGENTS.md 要求测试结果确定；
  - OpenSSF Scorecard 的 Pinned-Dependencies 检查，把“锁到具体哈希”当作保证检查与部署用同一份软件、降低依赖被篡改风险的做法；
  - utils 的 OpenBao 容器测试已经这样锁了。
- 代价：升级镜像时要同时换摘要。

### Docker Hub 限流

- Docker 文档（Docker Hub usage and limits）：匿名拉取每 6 小时 100 次，按 IPv4 地址或 IPv6 的 /64 计；登录的个人账号 200 次。

### 镜像地址改写

- Testcontainers 文档（Image name substitution）：`hub.image.name.prefix` 只改 Docker Hub 上的镜像。要改别的仓库的镜像，用自定义 `ImageNameSubstitutor`，经 `image.substitutor` 配置或 ServiceLoader 注册。

### 有哪些现成模块

- Maven Central（12-09 查）：
  - Testcontainers 2.0.5 有 postgresql、minio、vault、toxiproxy 等模块；
  - 没有 RocketMQ、Nacos、Seata、RustFS 模块；
  - Keycloak 用社区模块 dasniko `testcontainers-keycloak`（最新 4.4.1，utils 现用 4.4.0）。
- Boot 4.1.3 的依赖管理：Testcontainers 2.0.5，testcontainers-redis 2.2.4。

### Nacos 的 gRPC 端口偏移

- nacos-client 3.3.0 认 `nacos.server.grpc.port.offset`。12-08 调研在 `DefaultGrpcClientConfig$Builder`、`GrpcClusterClient`、`GrpcSdkClient` 里查到。

### 对象存储：为什么用 RustFS

12-09 从 GitHub 和 Docker Hub 查的数据：

| 比较项 | RustFS | SeaweedFS |
|---|---|---|
| GitHub 星数 | 37,072 | 36,483 |
| GitHub 上的 YAML 文件引用镜像 | 7,440 | 6,048 |
| Java 代码引用镜像 | 170 | 162 |
| Apache 基金会项目里引用镜像 | 44 | 17 |
| Docker Hub 累计拉取 | 3,148 万 | 5,291 万 |
| 起始 | 2023-11 建仓，1.0.0 正式版 2026-09-16 | 2014-07 建仓，当前 4.57 |
| 近一年提交 | 9,686 次，第一名作者占 36% | 8,176 次，第一名作者占 46% |
| 打开的 issue | 81 | 622 |
| 标题含 data loss / corrupt、仍打开的 issue | 0 / 0 | 5 / 5 |
| 已公开的安全公告 | 44 条（critical 4、high 17） | 57 条（critical 19、high 24） |
| 镜像大小（压缩后，amd64） | 139 MB | 297 MB |
| 表单上传的条件检查 | 有；端到端测试覆盖“字段不在策略里返回 403” | 有；`CheckPostPolicy` 检查 eq、starts-with、content-length-range |
| 许可证 | Apache-2.0 | Apache-2.0 |
| 与 MinIO 的关系 | 定位为 MinIO 的替代，端口相同（9000/9001），MinIO 磁盘格式兼容为预览功能 | 独立实现的 S3 网关 |

结论：

- 热度与采用（尤其国际开源项目）、维护响应、高危公告数量、镜像体积、与 MinIO 行为的接近程度，RustFS 都占优。
- SeaweedFS 只在年头和累计拉取量上领先，累计拉取量主要是年头攒下的。
- 应用代码只用 S3 接口。换成 SeaweedFS，主要改镜像目录、NAS 编排和初始化脚本，应用代码不用改。

其他依据：

- minio/minio 的 README 写明不再维护。
- MinIO 定价页：AIStor Free 免费，但只许单节点部署。
- Rook 的 README：CNCF 毕业项目。
- Garage 的 README：定位中小规模自建。
- SeaweedFS 的 README：`weed mini` 可用于单节点生产。
- Testcontainers 主线的 MinIO 模块加了对 Silo 镜像的兼容（未发版）。
- Elasticsearch 的测试用 `chainguard/minio` 镜像替代。

### 测试里怎么起 RustFS

- Apache Iceberg `aws/src/integration/java/org/apache/iceberg/aws/s3/ObjectStoreUtil.java`：
  - 用 `GenericContainer` 起 `rustfs/rustfs:1.0.0`；
  - 访问密钥经 `RUSTFS_ACCESS_KEY`、`RUSTFS_SECRET_KEY` 传入，等 `/health/ready` 就绪；
  - 客户端是 AWS SDK v2 的 `S3Client`，用 `endpointOverride` 加 `forcePathStyle(true)`。
- Apache Druid `extensions-core/s3-extensions/src/test/java/org/apache/druid/storage/s3/RustFSContainer.java`：同样的镜像、端口、就绪检查和环境变量。
- GitHub 代码检索（12-09）：Java 代码里用 `GenericContainer` 起 `rustfs/rustfs` 的有 152 处，包括 Graylog、Jenkins 的 S3 制品插件、Aiven 的 Kafka 分层存储等。
- Testcontainers 还没有 RustFS 专用模块：需求 testcontainers-java#12199 于 2026-12-04 提出，未关闭。

### S3 兼容存储的 Java 客户端

- aws-sdk-java 的 README：AWS SDK for Java 1.x 已于 2025-12-31 停止支持，不再有更新。
- aws-sdk-java-v2#1493“Support Presigned POST URL Generator with policy document”：2019-10-31 提出，182 人点赞，未关闭。
- X File Storage 2.3.0：核心包自带 `AmazonS3V2FileStorage` 和 `AmazonS3V2FileStorageClientFactory`，构建器 `FileStorageServiceBuilder` 和 OSS、COS 的实现类也在核心包；`@EnableFileStorage` 和自动配置在 spring 包（列过两个 2.3.0 制品的内容）。
- minio-java 的 README：可连“任何 Amazon S3 兼容的对象存储”，API 文档链接指向 AIStor。

### RustFS 部署到 NAS

- AWS IAM 安全最佳实践：用最小权限（Apply least-privilege permissions），保护根用户凭据。所以应用用只限一个桶的用户，不用根密钥。
- RustFS 的 README：
  - IAM 与策略为正式可用（✅ Available）；
  - 容器以非 root 用户 10001 运行，挂载目录要对它可写；
  - 开 TLS 时证书挂到 `/opt/tls`。
- RustFS 官方的 `docker-compose-simple.yml`：
  - TLS 靠挂载 `/opt/tls` 并设 `RUSTFS_TLS_PATH` 开启；
  - 健康检查在开了 TLS 后自动改走 HTTPS；
  - 网页控制台由 `RUSTFS_CONSOLE_ENABLE` 控制。
- RustFS 官方有自己的命令行客户端（rustfs/cli）。
- 本项目先例：
  - Keycloak 用 mkcert 证书的 HTTPS 宿主端口，HTTP 和管理接口只在编排内网；
  - OpenBao 网页界面用 mkcert 证书，经 Keycloak OIDC 登录；
  - NAS 的镜像在 Mac 上用 crane 按摘要下载后 `docker load`。

### rag 的 Python 测试怎么起容器

- Neo4j 官方的 neo4j-graphrag-python（GitHub 1348 星）：CI 工作流 `pr-e2e-tests.yaml` 用 `docker run` 起 Neo4j（带 `NEO4J_PLUGINS='["apoc"]'`）、Qdrant 和 Weaviate，再 `uv run pytest ./tests/e2e`。
- qdrant-client（GitHub 1382 星）：CI 工作流 `integration-tests.yml` 调 `tests/integration-tests.sh`，按 `QDRANT_VERSION` 起 Qdrant；只有 macOS 那份工作流提到 testcontainers。
- llama_index（GitHub 53205 星）：Neo4j 图存储的测试（`llama-index-graph-stores-neo4j/tests`）按环境变量 `NEO4J_URI` 等连库，没给就 `skipif` 跳过，与 rag 现在的写法相同；代码搜索在仓库里找不到 testcontainers。
- testcontainers-python（Testcontainers 官方组织，GitHub 2340 星，最新 4.15.0，2026-07-24）：`src/testcontainers/community/` 下有 `qdrant`、`neo4j` 模块，旧路径 `testcontainers.qdrant`、`testcontainers.neo4j` 已标为弃用；`neo4j` 附加项要求 `neo4j>=6`。Qdrant 官方文档的“Testcontainers”页（qdrant/landing_page 仓库）列了它的用法。
- 结论：同类 Python 项目多数在 CI 作业里起容器、用环境变量交连接信息，这里按多数做。
- Neo4j 官方镜像的入口脚本（neo4j/docker-neo4j 仓库 `docker-image-src/5/coredb/docker-entrypoint.sh`）：`NEO4J_PLUGINS` 里的插件，镜像里已有本地文件就从本地装（`load_plugin_from_location`），没有才联网下载（`load_plugin_from_url`）。
