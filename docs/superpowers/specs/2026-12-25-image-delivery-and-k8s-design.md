# 镜像交付与 Kubernetes 支持（设计）

- 日期：2026-12-25（新加坡时间）
- 状态：维护者 2026-12-24 23:07 定“k8s 暂时没有，但需要支持”，23:13 定“不要询问了，直接完成”。本稿不等逐项确认；执行会话自己定的选择列在“执行者定的事”。实施计划：`docs/superpowers/plans/2026-12-25-environment-image-k8s.md`（三份设计稿共用一份）
- 已定：2026-12-08 22:5x 维护者批准四个缺口的顺序，本稿是第四项（镜像交付），并把当时留到“以后”的 k8s 一并做到“产物能直接装上去，CI 每次装一遍验证”。现在没有集群，所以不部署任何集群，也不在 NAS 上加容器。
- 配套：环境名与各类资源的取名见 `2026-12-25-environment-isolation-design.md`（下称“环境契约”）。
- 前情：12-08 的主流调研记在 LLM-Wiki `个人区/编程/wiki/queries/2026-12-08-个人Java补一轮兼容性实测与6阶段外缺口主流调研记忆.md`。

## 意图

9 个服务现在只能在 IDEA 里或用 `java -jar` 跑。交付物是 jar，谁部署谁自己配 JDK、探针、证书目录和启动参数。仓库里有 6 个四行的 Dockerfile 和 5 个云效式的 `deploy.sh`，都过时了：以 root 运行、不分层、基础镜像不锁版本，`deploy.sh` 用明文探健康检查，在 strict 模式下必然等满 300 秒后报失败。

做完以后，交付物是镜像：每次合入 `main` 自动出一个多架构镜像，带物料清单和可验证的来源证明。部署到 k8s 用一份 Helm chart，换一份环境配置就是另一个环境。现在没有集群，靠 CI 每次在临时集群里从零装一遍来保证这条路是通的。

## 背景

### 已有的

- rag 的 Python 组件（引擎、OCR）已经在 CI 里构建镜像并推到 GHCR，按提交打标签；没有物料清单、签名和多架构。
- 服务身份：每个服务启动时向 OpenBao 领 24 小时的 SPIFFE 证书。证书缺失或过期时用 AppRole 凭据（磁盘上的 `approle.json`）首次取证，之后凭当前证书续期。信任包与私钥在 0700 的私有目录里。
- 内部 HTTP 是 strict 模式的双向 TLS：服务端要求调用方出示证书，按策略文件核对身份。Actuator 的健康检查不要运维令牌，但同样要调用方证书。
- OTel Java agent 2.33.1 与自研的隐私扩展由 kellen-workspace 的启动脚本挂到本机 JVM 上，文件由 utils 的 `agent-extension` 子工程产出并核对 SHA-256。
- 容器集成测试用到的中间件镜像都按多架构摘要锁定（`fleet-test-support` 的 `TestImages`）。

### 缺的

| 缺口 | 后果 |
|---|---|
| ai、ai-agent、rag 的 Java 服务没有 Dockerfile，其余 6 个不可用 | 没有可交付的镜像 |
| k8s 上没有人能往私有目录里放 `approle.json` | 服务拿不到身份，起不来 |
| kubelet 的探针不带客户端证书 | strict 模式下健康检查被 403，Pod 永远不就绪 |
| 信任包只能从私有目录读 | 得靠初始化容器拷文件 |
| 没有部署清单 | 每个环境手写 |
| Keycloak 的证书是私有 CA 签的，JVM 默认不信任 | 网关取不到发现文档，起不来 |
| 没有“整套服务在一个全新环境里启动”的验证 | 环境契约只是纸面上的 |

## 目标

1. 9 个服务每次合入 `main` 产出 `linux/amd64` 与 `linux/arm64` 的镜像：分层、非 root、基础镜像按摘要锁定、不含任何环境的配置。
2. 每个镜像带物料清单（SBOM）和构建来源证明。来源证明有签名，能用公开工具验证“这个摘要是哪个仓库的哪次提交、用哪套构建步骤出的”；物料清单随镜像存放，被签过名的镜像摘要覆盖。
3. 一份 Helm chart 装全部 9 个服务，满足 Pod 安全标准的 restricted 档。环境差异全部来自一份 values 和几个已有的 Secret。
4. k8s 上服务身份的首次取证不用任何预先放好的秘密，由平台证明身份（ServiceAccount 令牌）。
5. strict 模式下 kubelet 能做存活与就绪探测，而其它 Actuator 端点和业务接口的身份要求一条都不放松。
6. CI 在 kind 里从零建一个环境、装起全部服务并做冒烟请求，每次改到相关文件都跑。
7. dev 不变：本机 IDEA 的启动方式、AppRole 取证、策略文件的行为都和现在一样。

## 非目标

- 现在部署任何集群，或在 NAS 上加镜像仓库、k3s。
- 把中间件搬上 k8s 的生产做法（高可用、持久化、备份）。CI 里的中间件是一次性的。
- 把服务发现和配置从 Nacos 换成 k8s 自身，把身份签发从 OpenBao 换成 SPIRE。两项都留着接口，理由见“两项连带决定”。
- admin-web 的镜像与部署。
- 自动发布到环境（CD、GitOps）。
- 弹性伸缩、多副本下的会话与灰度验证。chart 里副本数可配，CI 只验证单副本。

## 镜像

### 做法

一份 Dockerfile 放在 `utils/ops/image/Dockerfile`，9 个服务共用。输入是已经构建好的 bootJar，不在镜像构建里跑 Gradle。

- 第一阶段跑在构建机自己的架构上，用 Spring Boot 的 `java -Djarmode=tools -jar application.jar extract --layers --destination extracted` 把 jar 拆成四层：`dependencies`、`spring-boot-loader`、`snapshot-dependencies`、`application`。这是 Spring Boot 4.1 文档给的写法；旧的 `layertools` 模式 4.1 已经移除。
- 第二阶段只有 `COPY`，没有 `RUN`，所以出 arm64 镜像不需要模拟器。四层按变化频率从低到高排，改业务代码只重传最后一层。启动的是解包后的 `application.jar`，不是整个大 jar。
- 运行用户是数字 UID 10001，不是 root。
- 基础镜像 `eclipse-temurin:21-jre-noble`（Ubuntu 24.04），按多架构摘要锁定；`ARG` 可覆盖，内网构建时换成内网镜像的地址。
- OTel agent 与隐私扩展放进镜像的 `/opt/otel/`，构建时核对 SHA-256。镜像里不启用，由部署清单用 `JAVA_TOOL_OPTIONS` 打开。
- 镜像里没有地址、口令、证书和环境名。JVM 参数、时区、Nacos 地址都在部署时给。
- 保留基础镜像自带的入口脚本，启动命令是 `java -jar application.jar`。那个脚本只做一件事：部署时打开 `USE_SYSTEM_CA_CERTS` 就把挂进来的额外 CA 并入 JVM 的信任库，然后 `exec` 启动命令，信号仍直接到 JVM。

### 构建与发布

构建逻辑集中在 utils 的一个可复用工作流 `.github/workflows/service-image.yml`，9 个服务的 CI 各加一个任务调用它，按提交 SHA 引用。它自己检出调用方的提交和锁定的 rpc-api、utils，构建 bootJar 和 agent 文件，再构建镜像。

- 拉取请求与分支：只构建 `linux/amd64`，不推送，用来验证 Dockerfile 没坏。
- `main`：构建两个架构，推到 `ghcr.io/<属主>/<服务>`，打两个标签：服务版本号和 `sha-<提交>`。部署时按摘要引用。
- 物料清单与构建记录由 BuildKit 在构建时生成（`sbom: true`、`provenance: mode=max`），作为附加清单挂在镜像索引里，跟着镜像走。
- 来源证明由 GitHub 的 `actions/attest` 对镜像索引的摘要签发（Sigstore 公共实例，写公开透明日志），同时推到镜像仓库。镜像索引的摘要覆盖了上一条的附加清单，所以按摘要拉镜像时，物料清单的完整性也在签名之内。
- 动作都按完整提交 SHA 固定。服务仓库调用可复用工作流也写完整 SHA。

来源证明放在可复用工作流里签发，签名身份就是这一个工作流。验证时用 `gh attestation verify oci://… --signer-workflow` 指定它，等于确认“镜像是用这套集中维护的构建步骤出的”，不是哪个仓库自己改过的步骤。GitHub 的文档把“构建和签发都放进可复用工作流、与调用方隔离”列为达到 SLSA Build L3 的途径；只用制品证明是 L2。

这一轮不加漏洞扫描器，理由见“执行者定的事”。

旧的 6 个 Dockerfile 和 5 个 `deploy.sh` 删除。

### 做法对比

| 做法 | 说明 | 取舍 |
|---|---|---|
| A. 分层 Dockerfile（选） | Spring Boot 官方两条路之一 | 基础镜像和镜像里的每个文件都看得见、能锁定；内网只需镜像一个基础镜像；agent 文件直接 `COPY`；多架构不用模拟器 |
| B. Cloud Native Buildpacks（`bootBuildImage`） | 官方另一条路 | 不用写 Dockerfile，但构建时要拉 builder 与 buildpack 镜像，内网要整套镜像过去；往镜像里加自己的文件要写 buildpack 或绑定；要改 9 个仓库的构建脚本 |
| C. Jib | 不需要 Docker 守护进程 | 同样要改 9 个仓库的构建脚本；分层规则是它自己的一套，不是 Spring Boot 的 |

参考项目里三种都有人用（petclinic-microservices 用 Buildpacks，JHipster 用 Jib，Online Boutique 与 OTel Demo 用 Dockerfile）。这里选 A 主要因为内网可控和单一来源。

### 没做的优化

CDS 与 AOT 缓存能缩短启动时间，但要在构建时把应用上下文启动一遍。这些服务启动就要连 Nacos 读必需的配置，构建机上没有，所以不做。代价是启动时间和本机一样，没有变快。

## 部署清单（Helm chart）

位置 `utils/ops/k8s/fleet/`。一份 chart，`values.yaml` 里 `defaults` 放公共默认值，`services` 是按服务名的一张表（map），模板对它循环，每个服务出一个 ServiceAccount 和一个 Deployment；只有网关多一个 Service。spring-petclinic-microservices 和 OTel Demo 的 chart 都是这个写法。chart 要求 Kubernetes 1.34 及以上（用到 1.34 转正的 preStop `sleep`），用 Helm 4 检查，Helm 3 也能装（chart API 仍是 v2）。

### 环境差异从哪里来

| 来源 | 内容 |
|---|---|
| values | 环境名、Spring profile、Nacos 地址与命名空间、信任包（根证书，公开内容）与它的 SHA-256、镜像仓库与各服务镜像摘要、资源配额、副本数 |
| 已有的 Secret（chart 只引用名字，不创建） | 全部服务共用的一个：Nacos 应用账号；各服务自己的一个：Nacos 里只放占位符、要由进程环境给的那几项（Keycloak 客户端密钥、模型密钥、存储主密钥等） |
| Nacos | 其余全部配置，和现在一样按环境名渲染发布。其它中间件的地址（含 Keycloak 签发方、RocketMQ、OpenBao）都在该环境的共享地址表里，见《快速部署设计》第二节；OpenBao 地址可以用 values 覆盖 |

环境变量的名字与本机三种入口完全相同（kellen-workspace `docs/service-environment.md` 的表），不新增只有容器才认的配置名。chart 对必填项做非空校验，并附 `values.schema.json`。

### Pod

- 安全上下文按 restricted 档：非 root、只读根文件系统、去掉全部 capabilities、不许提权、seccomp 用运行时默认。
- 可写的地方只有两个内存盘：`/tmp`，和放私钥与证书的身份目录。`user.home` 指到 `/tmp`，Nacos、Dubbo、RocketMQ 客户端的本地缓存和日志落在那里。
- JVM 参数由 `JAVA_TOOL_OPTIONS` 给：堆按容器内存的百分比、内存溢出即退出、时区 `Asia/Singapore`（与本机一致）。
- 不自动挂载 ServiceAccount 的默认令牌。另挂一个投射令牌，受众是 OpenBao，10 分钟有效，kubelet 自动轮换，只用来向 OpenBao 证明身份。
- 额外的 CA（Keycloak 用的私有 CA）从 ConfigMap 挂到 `/certificates`，并设 `USE_SYSTEM_CA_CERTS=1`，由基础镜像的入口脚本并入 JVM 的信任库。Temurin 的镜像说明写了非 root 运行时的处理办法；只读根文件系统下能不能用，在 kind 里用私有 CA 签的 Keycloak 验证。
- 探针：启动、存活、就绪三种都用 HTTPS 的 `httpGet`，打 `/actuator/health/liveness` 与 `/actuator/health/readiness`。这两个端点由部署清单显式打开（`management.endpoint.health.probes.enabled=true`），不依赖框架默认值，也不放进 Nacos 的公共配置；本机 IDEA 不需要探针。启动探针给足时间（每 5 秒一次，最多 60 次）。gateway 与 ai-agent 打各自的独立管理端口，其余打主端口。
- 停机：见“停机顺序”。
- 可选项（默认关）：OTel agent。
- 不带的：NetworkPolicy、PodDisruptionBudget、入口路由（Ingress 或 Gateway API）。理由见“已知边界”。

### 服务发现与端口

Pod 把自己的 IP 注册到 Nacos，Dubbo 与内部 HTTP 都是 Pod 直连，和本机一样走双向 TLS。k8s 的 Service 只有网关入口这一个。Dubbo 端口在 k8s 上固定下来（values 里每个提供方一个），以后写网络策略时有确定的端口可写。

## k8s 上的服务身份

### 首次取证：平台证明

fleet-identity 加一种首次取证方式。

- 配置项 `fleet.security.identity.openbao.bootstrap`：`approle`（缺省，现在的做法）或 `kubernetes`。
- `kubernetes` 时，读投射令牌文件，向 OpenBao 的认证挂载点登录（请求体是角色名加令牌），拿到一个 5 分钟的令牌，签自己的 CSR，用完即吊销。角色名就是服务名，挂载点和令牌文件路径可配。
- 续期不变：凭当前证书做证书认证。证书过期了就再走一次首次取证。
- OpenBao 一侧（Terraform，`enable_kubernetes_auth` 打开时）：每个服务一个角色，绑定“命名空间 + 同名 ServiceAccount”，策略只许签自己的角色。别的服务的令牌登录不上这个角色，登录上了也签不了别人的证书。

这样 k8s 上没有任何预先放好的长期秘密：没有 `approle.json`，没有 `secret_id`。

OpenBao 的 Kubernetes 认证与 JWT 认证登录请求相同，客户端两种都能用，差别在 OpenBao 怎么验令牌：前者回调集群的 TokenReview（OpenBao 要能访问集群 API），后者用集群的公钥离线验（OpenBao 在集群外也行，但令牌吊销要等过期）。Terraform 先做前者；容器集成测试里没有集群，用后者验证客户端。

### 信任包与私有目录

- 加配置项 `fleet.security.identity.bundle.file`：给了就从这个文件读信任包（k8s 上是 ConfigMap 挂载的路径），不给就照旧从私有目录读。SHA-256 核对不变。
- `kubernetes` 方式下私有目录里的子目录不存在时由服务自己建（0700）。`approle` 方式下保持现在的行为：目录不存在就报“本服务还没登记”，因为那确实是没登记。
- 加配置项 `fleet.security.identity.openbao.namespace`（环境隔离设计稿第 7 节用）。

### 探针

kubelet 的 HTTP 探针不能带客户端证书。用 HTTPS 探测时它不校验服务端证书，握手能成；现在卡在应用层的身份核对上。

做法：策略文件（`FLEET_SECURITY` 分组，服务自己改不了）加一个开关 `fleet.security.http.anonymous-probes`，缺省 `false`。打开后，只有“GET 存活或就绪这两个路径”的请求可以不带调用方身份；这两个路径只回 `UP` 或 `DOWN`。其余所有请求照旧核对。

- utils 的 servlet 过滤器 `HttpPeerIdentityFilter` 与网关的 `SensitiveEndpointBlockFilter`（管理端口）各加这一条判断：没有对端身份、请求属于管理路由、方法是 GET、路径原样等于 `/actuator/health/liveness` 或 `/actuator/health/readiness`。不做解码、前缀或模式匹配，免得路径混淆；改了 Actuator 基础路径的服务等于没放行。出示了证书的调用方在这两个路径上照旧按名单核对。
- 放行记一条指标，原因是“匿名探针”，和按身份放行分开计。
- 模板里这个开关写成缺省关的占位符，哪个环境要开由它的私有环境文件给 `true`。dev 不设，渲染出来是带引号的 `"false"`（渲染器把占位符的取值写成带引号的标量，策略校验只认小写的 `"true"`、`"false"`），行为不变。

不选的做法：

| 做法 | 为什么不选 |
|---|---|
| TCP 探针 | 只知道端口开着。应用在排空、就绪状态为拒绝流量时也算通过 |
| exec 探针，在容器里用自己的证书调自己 | 每次探测起一个 JVM，或者往镜像里加 curl 和取证书的脚本 |
| 另开一个明文的健康检查端口 | strict 模式的承诺是内部 HTTP 没有明文口；多一个口就多一处要解释、要防护的地方 |
| 在 k8s 上自动放行，不要开关 | 放行条件藏在“检测到平台”里，审计时看不见；写在策略文件里有据可查 |

## 停机顺序

已核实的部分照 Spring Boot 文档做：

- Spring Boot 4 的 `server.shutdown` 默认就是 `graceful`，每个停机阶段最多等 30 秒。不改这两个默认值。
- `terminationGracePeriodSeconds` 设 60 秒，比 30 秒长，留出余量。
- 网关是唯一经 k8s 的 Service 收流量的。删 Pod 时，应用开始停机和负载均衡摘掉这个端点是同时发生的，中间还会有新请求进来；Spring Boot 文档的办法是加 preStop `sleep`，等端点摘掉再开始停机。网关设 10 秒，其余服务不设。

没核实的部分不承诺：其余 8 个服务的流量是别的服务按 Nacos 里登记的 Pod 地址直连过来的，preStop 对它们没用。要不丢请求，得先从 Nacos 注销、等调用方刷新、再停止接收。Spring Cloud Alibaba 的注销发生在停机的哪一步、Dubbo 自己的优雅停机默认怎么排，这次没查到官方说法，也没有集群可以测。写进“已知边界”，有集群时做一次滚动升级的丢请求测试再定。

## CI：在 kind 里从零装一遍

工作流放在 kellen-workspace（它已经会把 12 个仓库都检出来并做组合构建），可以指定分支名：有这个分支的仓库用分支，没有的用 `main`。这样改动能在合入前验证。

步骤：

0. 起集群：kind 0.33.0，节点镜像 Kubernetes 1.37（按摘要固定），都是 GitHub 托管 runner 预装的版本。装服务的命名空间打上 `pod-security.kubernetes.io/enforce: restricted`，不合规的 Pod 会被集群直接拒绝。
1. 组合构建出 9 个 bootJar 和 agent 文件，用同一份 Dockerfile 构建 9 个镜像，装进 kind。不从 GHCR 拉，所以不依赖镜像包是否公开。
2. 中间件不放进集群：在同一台 runner 上用 `utils/ops/compose/middleware/` 那份 Compose 从零起核心七个（PostgreSQL、Redis、Nacos、Keycloak、RocketMQ、Seata、OpenBao），就是服务器部署用的同一份定义，kind 里的 Pod 经宿主机地址连它们。Keycloak 与 OpenBao 的证书由 `bootstrap.py init` 当场生成的私有 CA 签发；服务身份的根由 OpenBao 自己的 PKI 出，对应 dev 的两套信任。
3. 用同一套置备脚本从零建 `github-ci`：生成环境参数文件，建 Nacos 命名空间与账号，建库与角色，建 OpenBao 的 PKI 并用 Terraform 配角色与 Kubernetes 认证，用 Terraform 建 Keycloak 的域，渲染并发布 Nacos 配置。
4. 由环境文件生成 Secret，`helm install`，等全部 Pod 就绪。
5. 冒烟：9 个 Pod 全部就绪；经网关带令牌调一个要登录的接口成功，这一条走过网关到服务的双向 TLS、令牌校验和服务到 user 的 Dubbo 调用；不带证书直接调服务的业务接口被拒；别的服务的 ServiceAccount 令牌领不到这个服务的证书。
6. 失败时把各 Pod 的描述、事件和日志存成构建产物。

公开仓库用的 GitHub 托管 runner 是 4 核、16 GB 内存、14 GB 磁盘。9 个 JVM 各限 768 MiB，加中间件和集群自身约 11 GB，装得下但不宽裕，所以 Pod 分批启动；磁盘先清出空间再拉镜像。

中间件目录自己也有一条从零演练，放在 utils 的 CI，不带集群：全新 runner 上 `init` → `up` → 生成环境参数文件 → 置备 → 渲染发布 → 逐份读回（就是 `ops/scripts/fresh_environment.py` 这一条命令，跑两遍，第二遍必须无变更）。它证明“换一台 Linux 服务器直接初始化”这条路，比 kind 那一轮快，改中间件定义时先看它。

kellen-workspace 的工作流里另有一个 `server` 任务，不建集群：用 `ops/compose/services/` 在执行器上起服务（AppRole 取证，身份目录由 `ops/openbao/enroll_service.py` 登记），做同样的冒烟。它证明没有集群的服务器这条路。

依赖外部服务的几项（模型接口、向量库、检索引擎、日志索引）在 CI 里没有。哪些是启动时的硬依赖要在 CI 里试出来；起不来的给假值或关掉对应功能，逐项记在计划和验收结果里，不把“用假值起来了”写成“验证过功能”。

chart 本身另有一层快检查，放在 utils 的 CI：`helm lint --strict`、渲染后用 kubeconform 按 k8s 的结构校验，再用一组测试核对几条不变量（每个 Pod 都满足 restricted 档、清单里没有任何秘密的值、探针都是 HTTPS、必填项缺了渲染就失败）。测试的写法沿用仓库里已有的办法（Python `unittest`，YAML 交给 `ruby -ryaml` 解析），不另装 helm-unittest 插件。

## 两项连带决定

12-08 留了两个问题到“k8s 之后”，现在定下来：

1. **服务发现与配置继续用 Nacos。** Dubbo 的注册、配置的热更新、灰度泳道都建在 Nacos 上，换成 k8s 自身等于重做这三样，而且现在没有集群可以验证。代价：k8s 的 Service、EndpointSlice 只用在入口；Nacos 是集群里必须有的一个依赖。
2. **身份签发继续用 OpenBao，首次取证改用 Kubernetes 认证。** `CertificateAuthorityClient` 这个接口留着，以后接 SPIRE 是加一个实现。代价：客户端说的是 OpenBao 的接口，不是 SPIFFE Workload API；集群里（或集群够得着的地方）要有 OpenBao。

## 主流依据

下面各条是 2026-12-24 至 25 读官方页面后的转述，不是原文；括号里是页面标的版本或日期。没读到原文的列在最后，不当依据。

| 本稿的做法 | 依据 | 来源 |
|---|---|---|
| 两阶段、四层的 Dockerfile，启动解包后的 jar | Spring Boot 4.1 文档的 Dockerfile 写法：`-Djarmode=tools … extract --layers`，四条 `COPY`，`ENTRYPOINT ["java","-jar","application.jar"]`；`layertools` 模式 4.1 移除 | https://docs.spring.io/spring-boot/4.1/reference/packaging/container-images/dockerfiles.html ；https://docs.spring.io/spring-boot/4.1/reference/packaging/container-images/efficient-images.html （4.1.3）；4.1 发布说明 |
| 不做 CDS 训练 | 同一份文档：JDK 21 用 CDS，训练要把应用启动到上下文刷新，期间应用可能连远程服务，需要用配置避免 | https://docs.spring.io/spring-boot/4.1/reference/packaging/aot-cache.html （4.1.3） |
| 基础镜像按摘要固定、非 root、多阶段 | Docker 构建最佳实践：可以按摘要固定基础镜像；不需要特权的服务改用非 root 用户；用多阶段构建减小镜像 | https://docs.docker.com/build/building/best-practices/ |
| 基础镜像选 Temurin 21 JRE 的 Ubuntu 变体，自己设非 root 的 UID | Temurin 官方镜像不预置非 root 用户，说明里讲了以非 root UID 运行时的证书处理；变体有 `noble`、`resolute`、`alpine` 等 | https://hub.docker.com/_/eclipse-temurin ；https://raw.githubusercontent.com/adoptium/containers/main/21/jre/ubuntu/noble/Dockerfile |
| 不选 Buildpacks | Spring Boot 4.1 的默认 builder 是 `paketobuildpacks/builder-noble-java-tiny:latest`，内网要另配依赖镜像站；这个 builder 的 `latest` 2026-10 出过只有 arm64 的事故；4.2 又换了默认 builder 与 run 镜像，要可复现得同时固定两者 | https://docs.spring.io/spring-boot/4.1/gradle-plugin/packaging-oci-image.html ；https://paketo.io/docs/howto/configuration/ ；https://github.com/paketo-buildpacks/builder-noble-java-tiny/issues/344 ；4.2 发布说明 |
| 构建与签发放进可复用工作流，验证时指定签名的工作流 | SLSA 1.2 构建等级：L2 要求托管平台生成并签名来源证明，L3 要求各次构建隔离、用户步骤碰不到签名密钥。GitHub 文档：制品证明本身是 Build L2，把构建放进可复用工作流、与调用方隔离是到 L3 的途径；验证时用 `--signer-workflow` 锁定 | https://slsa.dev/spec/v1.2/build-track-basics ；https://docs.github.com/en/actions/concepts/security/artifact-attestations ；https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/increase-security-rating |
| 用 `actions/attest` 签发并推到镜像仓库 | v4 起来源证明与 SBOM 证明都并入 `actions/attest`；`push-to-registry` 可把证明同时推到镜像仓库；公开仓库在所有套餐可用，用 Sigstore 公共实例并写公开透明日志 | https://github.com/actions/attest （v4.2.2） |
| 物料清单与构建记录由 BuildKit 附在镜像上 | Docker 文档：`sbom: true` 生成 SPDX 物料清单，公开仓库默认带 `mode=max` 的来源记录，都存为镜像索引里的附加清单；`mode=max` 会带出构建参数的值，所以机密不能走构建参数 | https://docs.docker.com/build/ci/github-actions/attestations/ ；https://docs.docker.com/build/metadata/attestations/slsa-provenance/ ；https://docs.docker.com/build/metadata/attestations/attestation-storage/ |
| 动作按完整提交 SHA 固定 | GitHub 安全使用指南要求把动作固定到提交 SHA（2026-10 起另有锁文件可选，它不锁可复用工作流的调用）。2026-03 Trivy 的官方动作被改写 76 个标签，官方事后的建议也是固定到完整 SHA | https://docs.github.com/en/actions/reference/security/secure-use ；https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23 |
| 机密不进镜像层、不进 chart | OWASP CI/CD 十大风险 CICD-SEC-6：镜像层、二进制、Helm chart 里不能残留机密。OWASP ASVS 5.0 13.3.1：后端机密由机密管理方案管理，不得进源码或构建产物 | https://owasp.github.io/www-project-top-10-ci-cd-security-risks/CICD-SEC-06-Insufficient-Credential-Hygiene ；https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x22-V13-Configuration.md |
| k8s 上首次取证不用预置的长期凭据 | OWASP ASVS 5.0 13.2.1：后端组件之间用短期令牌或证书认证，不用长期不变的凭据。Kubernetes 文档：投射的 ServiceAccount 令牌可指定受众，最短 600 秒，kubelet 自动轮换 | 同上；https://kubernetes.io/docs/concepts/storage/projected-volumes/ |
| 一份 chart，对服务表循环 | spring-petclinic-microservices 的 `charts/petclinic`：`defaults` 加 `services.<名>`，`range` 出每个服务的 Deployment。OTel Demo 的 chart：对 `components` 做 `range`，默认值放 `default` | https://github.com/spring-petclinic/spring-petclinic-microservices/tree/main/charts/petclinic ；https://github.com/open-telemetry/opentelemetry-helm-charts/tree/main/charts/opentelemetry-demo |
| values 用 map 不用 list、键用小驼峰、标签用 `app.kubernetes.io/*`、附 `values.schema.json` | Helm chart 最佳实践与文档：map 便于 `--set` 覆盖；推荐标签四项；`values.schema.json` 在安装、升级、lint、渲染时都会校验 | https://helm.sh/docs/chart_best_practices/values/ ；https://helm.sh/docs/chart_best_practices/labels/ ；https://helm.sh/docs/topics/charts/ （4.3.3） |
| Pod 非 root、只读根文件系统、去掉全部 capabilities、seccomp 运行时默认；命名空间强制 restricted | petclinic 的 chart 与 Online Boutique 的清单都这样设；petclinic 的 kind 测试给命名空间强制 `restricted`。Pod Security Admission 1.25 转正，用命名空间标签设置 | 上面两个仓库；https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/main/kubernetes-manifests/adservice.yaml ；https://kubernetes.io/docs/concepts/security/pod-security-admission/ |
| 探针打 Actuator 的存活与就绪端点，启动探针放宽 | Spring Boot 文档：两个端点 4.0 起默认启用（本稿不依赖这个默认值，部署清单显式打开）；存活检查不应依赖外部系统；启动慢时让启动探针用存活端点。petclinic 的探针走管理端口，启动探针 60 次、间隔 5 秒 | https://docs.spring.io/spring-boot/4.1/reference/actuator/endpoints.html ；petclinic `templates/services-deployment.yaml` |
| 优雅停机用默认值，网关加 preStop `sleep` | Spring Boot 文档：`server.shutdown` 默认 `graceful`、每阶段 30 秒；删 Pod 时停机与摘端点并行，所以加 preStop `sleep`；Kubernetes 1.32 起可直接写 `preStop.sleep`。Kubernetes 特性门控表：该特性 1.30 默认开启、1.34 转正 | https://docs.spring.io/spring-boot/4.1/how-to/deployment/cloud.html ；https://kubernetes.io/docs/reference/command-line-tools-reference/feature-gates/ |
| OTel agent 烤进镜像，用 `JAVA_TOOL_OPTIONS` 打开 | OTel Demo 的两个 JVM 服务都在构建时放进 agent、用 `JAVA_TOOL_OPTIONS` 挂上 | https://raw.githubusercontent.com/open-telemetry/opentelemetry-demo/main/src/ad/Dockerfile |
| CI 用 kind 装一遍 | petclinic：kind 上 `helm install --wait` 再测；OTel 的 chart 仓库在 kind 上装 demo。GitHub 托管 runner 预装 kind 0.33.0、Helm 4.3.3、kubectl 1.37.4；kind 0.33.0 的默认节点是 1.37.0 | https://github.com/spring-petclinic/spring-petclinic-microservices/blob/main/.github/workflows/helm-kind-test.yml ；https://github.com/open-telemetry/opentelemetry-helm-charts/blob/main/.github/workflows/demo-test.yaml ；https://github.com/actions/runner-images ；https://github.com/kubernetes-sigs/kind/releases |
| 继续用 Nacos 时客户端要能直连 gRPC 端口 | Nacos 部署文档：客户端还要连 9848，经代理时只能做 TCP 转发；`nacos-k8s` 仓库的 chart 对应 3.3.0，默认单机、内嵌存储 | https://nacos.io/en/docs/latest/manual/admin/deployment/deployment-overview/ ；https://github.com/nacos-group/nacos-k8s |
| 内网搬镜像连证明一起搬；可以改用自己保管的密钥签名 | cosign 的 `copy` 已弃用，官方替代是 `oras copy -r`（连引用该镜像的制品一起复制）。`gh attestation` 支持离线验证：先下载证明与可信根，再用 `--bundle` 与 `--custom-trusted-root`。cosign 3.0.6 起支持 `openbao://` 的 transit 密钥 | https://github.com/sigstore/cosign/pull/4681 ；https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/verify-attestations-offline ；https://docs.sigstore.dev/cosign/key_management/overview/ |

没读到原文、不当依据的：NIST SP 800-190 与 SP 800-204D 的具体条目；Pod 安全标准 restricted 档的条文（本稿按参考项目的清单和集群的实际准入结果做，不按记忆里的条文）；OpenBao 的 Kubernetes 认证文档；服务网格对探针的处理；zot、Distribution、Harbor 的现状；Dubbo 在 k8s 上的服务发现方式与优雅下线；Spring Cloud Alibaba 的注销时机。其中 OpenBao 的 Kubernetes 认证由容器集成测试和 kind 里的真实登录来验证，不靠文档记忆。

## 本地化部署怎么做

- **镜像**：内网放一个符合 OCI 规范的仓库（zot 或 Distribution，单个二进制，内存占用小）。用 `skopeo copy --all` 或 `oras cp -r` 把镜像连同证明一起搬进去，chart 的镜像仓库地址改成内网的。也可以在内网直接构建：Dockerfile 的基础镜像地址可覆盖，Gradle 依赖走内网的 Maven 代理。
- **验证**：来源证明是 Sigstore 格式的包，可以连同信任根一起带进内网离线验证。完全不想依赖公网的签名服务时，改用自己保管密钥的 cosign 签名，代价是要保管和轮换这把密钥。
- **集群**：chart 不依赖具体发行版。单机用 k3s 就够，镜像仓库地址在它的 `registries.yaml` 里配。
- **中间件**：放在集群外时用《快速部署设计》的 Compose 部署目录（NAS 或普通 Linux 服务器，拷过去一条命令初始化）；也可以用各项目自己的 chart 或 operator 装进集群，本稿不替它们选。
- **机密的初始交付**：服务身份不需要预置秘密（平台证明）。Nacos 账号、数据库口令这些 Secret 由发布流水线创建，或者用 External Secrets 从 OpenBao 同步，后者是可选项。
- **时间同步**：证书 24 小时有效，投射令牌 10 分钟有效，节点必须对时。
- **信任根**：每个部署自己的根证书和信任域，根证书通过 values 进 ConfigMap，SHA-256 另给一份用于核对。

## 上线步骤

1. 第一批（要重启才生效的）：utils 里 fleet-identity 的三项改动与探针开关，升版本；9 个服务依赖升到新的 utils，gateway 另改探针判断。本机验证，推分支看 CI，与环境隔离的改动一起合入 `main`，从 `main` 发布 utils 的 Maven 制品，统一重启一次（步骤见环境隔离设计稿）。dev 的策略文件多了一个值为 `"false"` 的键，按 CAS 发布并读回。
2. 第二批（不改运行中的服务）：utils 的 Dockerfile、可复用工作流、chart 与静态检查、Compose 部署目录、置备脚本、Terraform 的参数化与 Kubernetes 认证；9 个服务删旧 Dockerfile 与 `deploy.sh`、CI 加镜像任务。合入后不为它重启。
3. utils 的中间件从零演练与 kellen-workspace 的 kind 工作流跑到全绿。它们只动运维文件；如果暴露出服务代码的缺陷，修复攒成一批，最后再发一次版、统一重启一次。
4. 读回各服务 `main` 的 CI：镜像已推送，证明能用公开工具验证。

## 回滚

- 服务代码与 utils：退回合入前的提交和上一个 utils 版本，统一重启。新加的配置项都有缺省值，旧代码不认识的键会被忽略。
- 策略文件：把 `anonymous-probes` 那一行去掉重新发布（或留着，旧代码忽略它）。
- 镜像与 chart：不影响 dev。已推送的镜像留在仓库里，不删。

## 验收

1. 9 个服务 `main` 的 CI 都推出了两个架构的镜像；镜像以 UID 10001 运行；`docker history` 里是四层加 agent。
2. 任取一个镜像摘要，用 `gh attestation verify` 验证来源证明通过，签名身份是 utils 的可复用工作流；镜像索引里能取到物料清单。
3. fleet-identity 的单元测试与容器集成测试通过：平台证明登录成功、角色不符被拒、令牌文件缺失报清楚的原因、信任包从文件读且 SHA-256 不符时拒绝。
4. 探针：开关关着时匿名请求存活与就绪路径回 403；开着时回 200，同一个请求换成别的 Actuator 路径或业务路径仍是 403。servlet 与网关各有用例。
5. chart：`helm lint` 通过，9 个服务渲染结果过 kubeconform，不变量检查通过。
6. kind 工作流全绿，冒烟各条通过；外部依赖用假值的项逐条列明。
7. dev：统一重启后全链路对照与重启前逐行相同，Prometheus 目标全部在线、无告警。

## 已知边界

- 现在没有真实集群，多节点、持久化、滚动升级、网络策略的实际效果都没有验证过。
- CI 的 kind 是单节点、单副本、一次性中间件，证明的是“装得上、起得来、链路通”，不是容量和高可用。
- 滚动升级时不丢请求这件事没有验证，见“停机顺序”。
- gateway 与 ai-agent 的探针打的是独立管理端口。Spring Boot 文档提醒过：管理端口单独开时，探针通过不代表主端口还能接请求。
- chart 不带 NetworkPolicy、PodDisruptionBudget 和入口路由。服务之间已经有双向 TLS 和按身份的授权；网络策略能不能生效取决于集群的网络插件，默认拒绝出站还会连 DNS 一起拦掉，没有集群验证就不写。入口由部署的人按集群选（Kubernetes 文档现在建议用 Gateway API，Ingress NGINX 2026-03 已经停止维护），指向网关的 Service 即可。
- chart 只放在仓库里，没有作为 OCI 制品发布。
- 镜像包在 GHCR 上默认是私有的，改成公开要在网页上操作，留给维护者；chart 支持拉取凭据。
- 基础镜像按摘要锁定后不会自动更新，要定期手工换摘要（做法写在 `ops/image/README.md`）。这一轮也没有漏洞扫描，基础镜像新出的漏洞没人自动提醒。
- 物料清单是 BuildKit 对镜像扫出来的（SPDX），不是 Gradle 按依赖关系算出来的。Spring Boot 另有官方的做法（CycloneDX 插件，把清单打进 jar），要改 9 个仓库的构建脚本，这一轮没做。

## 执行者定的事

维护者说了不要询问，下面这些没有问他。每条写了为什么，以及定错了要付的代价。

1. **用分层 Dockerfile，不用 Buildpacks 或 Jib。** 为什么见“做法对比”。代价：Dockerfile 和基础镜像的摘要要自己维护。
2. **一份 Dockerfile、一个可复用工作流放在 utils，9 个服务调用它。** 为什么：构建步骤只有一处可改，来源证明的签名身份也只有一个。代价：改构建步骤后 9 个服务的 CI 要跟着改引用的提交号。
3. **镜像推到 GHCR。** 为什么：仓库都在 GitHub，rag 的 Python 组件已经在用，不用另建账号。代价：包默认私有，要维护者在网页上改一次可见性；换仓库时改一个变量。
4. **基础镜像用 `21-jre-noble`，不用现在不带后缀的默认 `resolute`（Ubuntu 26.04）。** 为什么：24.04 出了两年多，参考项目用的也是它。代价：以后要自己换到 26.04。
5. **这一轮不加漏洞扫描器。** 为什么：扫描器的官方动作今年 3 月出过被改写标签的供应链事故，要加就得放进权限独立的任务里另外设计；物料清单已经随镜像交付，以后可以对着清单扫。代价：基础镜像新出的漏洞这段时间没人自动提醒。
6. **物料清单用 BuildKit 生成，签名只签来源证明。** 为什么：镜像索引的摘要已经覆盖物料清单，不用再引入一个生成清单的工具。代价：清单本身没有独立的签名，脱离镜像单独流转时验证不了。
7. **OTel agent 烤进镜像。** 为什么：本地化部署时不用再装 Operator。代价：换 agent 版本要重出 9 个镜像。
8. **不做 CDS 与 AOT 缓存。** 为什么：训练要连上 Nacos。代价：启动没有变快。
9. **首次取证用 OpenBao 的 Kubernetes 认证，不上 SPIRE；服务发现继续用 Nacos。** 为什么见“两项连带决定”。代价也在那里。
10. **探针免身份做成策略文件里的开关，缺省关。** 为什么：放行条件要写在看得见、服务自己改不了的地方。代价：部署到 k8s 时要记得在该环境的策略里打开，否则 Pod 一直不就绪（chart 的说明里写了）。
11. **chart 只带必需的东西。** 为什么与代价见“已知边界”里不带的三样。
12. **kind 验证放在 kellen-workspace 的 CI，按分支名取各仓库。** 为什么：它已经会检出全部仓库并做组合构建。代价：一轮约 30 分钟；它验证的是各仓库的分支或主干，不是已发布的镜像。
13. **改动分两批合入。** 第一批只带要重启才生效的改动（环境参数化、共享地址表、身份与探针代码），合入后统一重启一次；第二批是镜像流水线、chart 与静态检查、Compose 部署目录、置备脚本和两条 CI 演练，不改运行中的服务。为什么：重启只做一次，而且额度用完时主干上已经有可用的成果。代价：第一批重启时 Kubernetes 取证这条路只有单元测试与容器集成测试的证据；CI 演练如果暴露出服务代码的缺陷，要再发一次版、再统一重启一次。
14. **删掉 6 个旧 Dockerfile 和 5 个 `deploy.sh`。** 为什么：前者被单一来源的 Dockerfile 取代；后者在 strict 模式下必然失败，12-24 只在注释里写了限制，当时留给维护者定。代价：还想用云效那条部署路的话要从 Git 历史里找回来再改。
15. **本机装 `helm` 与 `kubeconform`（Homebrew）。** 为什么：chart 的检查在本机跑比每次等 CI 快得多。代价：本机多两个工具，已登记进工具清单。
16. **admin-web 不在这一轮。** 为什么：它是前端，构建与交付方式不同，值得单独一份设计。代价：k8s 上暂时没有管理界面的部署清单。
