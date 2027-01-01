# 服务间调用的服务身份与用户上下文校验（设计）

- 日期：2026-12-01（新加坡时间）
- 状态：维护者 2026-12-01 18:21 批准；12-02 09:07 批准第四轮修订（签发方改为 OpenBao，补本地化部署）
- 规模：项目级，分三期实施，每期一份实施计划：
  - 第一期：服务身份与 Dubbo mTLS。
  - 第二期：内部 HTTP mTLS。
  - 第三期：用户上下文令牌。
- 已定：
  - 维护者 14:34 选方案 A：通道用 mTLS 认服务身份，用户上下文用集中签发的短时效签名令牌。理由是最符合国际主流做法。
  - 维护者当日下午选“现在做 mTLS，带过渡补丁”，不等 Dubbo 3.3.8。
  - 维护者 16:50 定“不要简化，以国际主流方案完成”。初稿里偏离主流的地方都已改掉，见“修订记录”。
  - 维护者 17:14 指出不用 Dubbo 时灰度路由要重做，17:17 定“不要大规模改 Dubbo，否则以后 Dubbo 原生支持了升级麻烦”。所以保留 Dubbo，对它的定制只做薄适配，见“设计原则”。
  - 维护者 18:21 定中间 CA 私钥：dev 先按密码加密放在 NAS 上，正式环境再上硬件密钥或云 KMS。与主流的差距见“已知边界”。（21:21 起由下一条取代）
  - 维护者 12-02 01:29 要求整个项目的升级都考虑完全本地化部署（自建机房、可能与公网隔离）的可能性。本设计的组件都能自建，见“以后上正式环境与本地化部署”。
  - 维护者 12-02 09:07 批准第四轮修订，选 OpenBao；根私钥、恢复密钥与封印密钥的备份放 1Password 与一块平时不插的移动盘；“完全本地化部署”写进项目规则（kellen-workspace `AGENTS.md`、utils `AI_DESIGN_PATTERN_GUIDE.md`）。
  - 维护者 21:21 定“直接把密钥放入密钥库”，理由是不然以后还要改：签发方改用专门的密钥库（Vault 这一路的接口），不再用 step-ca；中间 CA 私钥在库内生成、不导出；第三期的签名钥也放进库里，签名在库内完成。
- 前情：utils 2.1.2 的设计与 `utils/docs/ai-coding/AUTH_SPEC.md` 都写明“Dubbo 调用的服务身份与用户上下文校验另起设计”，就是这一份。
- 依据：多轮只读调研与一次实测，原文都读过或实跑过，见文末“主流依据”与“实测记录”。NIST SP 800-207、800-204A/B、800-57 与 Netflix 的文章没读到原文，不作依据。

## 背景

### 现在的服务间调用

2026-12-01 盘点（8 个服务、`rpc-api`、`utils`，均为 utils 2.1.2）。

Dubbo：

| 接口 | 提供方 | 生产里的调用方 | 调用发生在 |
|---|---|---|---|
| `com.kellen.security.oauth2.SecurityContextRpcService`（`resolve`） | user | ai、ai-agent、ai-memory、mcp、message、rag、report（utils 资源服务器的认证过程） | HTTP 请求的认证阶段 |
| `com.kellen.rpc.user.UserRpcService`（`getUserById`） | user | message（`UserRpcTestController`） | HTTP 请求 |
| `com.kellen.rpc.rag.RagRetrievalRpcService`（`retrieve`） | rag | ai（`RagRetrievalClient`） | HTTP 请求，在响应式流里执行 |
| `com.kellen.rpc.memory.MemoryRetrievalRpcService`（`retrieve`） | ai-memory | ai-agent（`DubboMemoryAgentClient`） | HTTP 请求，在响应式流里执行 |
| `MemoryCandidateRpcService`、`MemoryGovernanceRpcService`、`MemoryShortMemoryRpcService` | ai-memory | 没有 | — |

- 4 个调用点全部发生在 HTTP 请求里。消息消费、定时任务、提供方线程里都没有 Dubbo 调用。

内部 HTTP：

| 链路 | 现在的认证 | 传输 |
|---|---|---|
| 网关 → 8 个服务 | 网关 `TokenRelay` 转发用户访问令牌（`Authorization: Bearer`） | 明文 |
| ai → ai-agent | RFC 8693 令牌交换；灰度时 ai 重签授权、绕回网关的本机地址 | 明文 |
| rag → 检索引擎（Python，NAS） | 客户端凭证令牌 | 明文 |
| Prometheus → 各服务管理端口、引擎 `/metrics` | Actuator 运维令牌、客户端凭证令牌 | 明文 |

所有仓库都没有 Dubbo 或 HTTP 的 TLS 配置。

### 信任缺口

1. **`resolve` 对谁都给结果。** 提供方完全信任传进来的 `userId` 和租户，返回权限码、角色、数据范围、可访问租户和 Keycloak 用户 ID。任何能连上 user 的 Triple 端口的进程，都能拿到任意用户的业务上下文。
2. **`getUserById` 的租户由调用方说了算。** 提供方用参数里的 `tenantId` 覆盖租户上下文，message 的控制器把查询参数原样传过去。
3. **rag 的租户只来自附件。** 这个附件没有认证，rag 再拿它当 `X-Tenant-Id` 去调检索引擎。
4. **ai-memory 的“授权”只检查字段非空。** `caller` 是调用方自己填的；另外三个含写操作的接口已经导出，却没有合法调用方。
5. **附件一律照收。** 提供方按附件切换租户、数据源并绑定 Seata 事务号，不管调用方是谁。
6. **灰度的 `rpc-sources` 不算调用方认证。** 它只在 dev、只在请求带灰度授权时检查，签名密钥是网关和各服务共用的对称密钥。
7. **用户访问令牌走明文。** 网关把访问令牌经明文 HTTP 转给各服务。

### Dubbo 3.3.7 的 mTLS 支持（2026-12-01 实测与读源码）

在本项目真实依赖上实跑：Netty 4.2.19.Final、JDK 21、没有 tcnative。

| 能力 | 3.3.7 | 说明 |
|---|---|---|
| 通道加密、双向验证证书 | 原生 | `dubbo.ssl.*` 配置，或公共扩展点 `CertProvider` |
| 严格与宽松模式 | 部分 | 扩展点有 `AuthPolicy`；`dubbo.ssl.*` 只有严格一档，宽松要自写 `CertProvider` |
| 提供方换证书不重启 | 原生 | 每条新连接都重新取证书、重建 `SslContext` |
| 消费方握手 | 有缺陷 | 默认失败：`Hostname or IP address is undefined`。Netty 4.2 默认开启主机名校验，Dubbo 建 TLS 引擎时不带主机名 |
| 提供方知道对面是谁 | 不支持 | Triple 没有公共接口取对端证书 |
| 消费方核对对面是不是该找的服务 | 不支持 | 只验证证书链 |
| 按身份授权 | 不支持 | Dubbo 安全文档写明鉴权只支持配合 Istio |
| 消费方换证书不重启 | 不支持 | 证书只在建连接客户端时读一次 |

实测还确认：

- 内置的 `SSLConfigCertProvider` 读证书失败时返回空，提供方随即静默接受明文（失败即放行）。
- 握手失败对调用方只表现为 `No provider available`，没有 cause。
- TLS 下 utils 的统一重试照常工作。

上游：

- 握手缺陷已确认（apache/dubbo#16589），11-20 修在 3.3 分支（#16590）。
- 11-29 合入原生 Istio xDS 集成（#16618），含 Triple mTLS、证书身份核对、按身份的允许与拒绝规则，依赖 Istio 下发证书和策略。
- 11-29 合入 TCP TLS 证书刷新（#16640，含 #16631）：新连接用最新的有效证书，已建立的连接保留原 TLS 会话；自定义 `CertProvider` 仍由自己取证书。
- 三者都没发版，最新仍是 3.3.7。

### 为什么保留 Dubbo

国际上内部调用的主流是 gRPC（CNCF 项目）和 HTTP，Dubbo 主要在国内用；Istio 的协议列表里没有 Dubbo。但换掉 Dubbo 代价不小：

- 服务之间的灰度靠 Dubbo 的标签路由加强制标签：选不到灰度实例就失败，不回落稳定实例。
- HTTP 这边没有等价物。ai → ai-agent 的灰度是借道入口网关实现的；Spring Cloud 的按提示路由，选不到时默认回落到全部实例。
- utils 里的统一重试、截止时间、上下文透传也都建在 Dubbo 上，已经验证过。

Dubbo 的“标签路由加强制标签”，与服务网格的“按请求头路由到实例子集”是同一种模式。所以这次保留 Dubbo：安全做法照主流，对 Dubbo 的定制做薄。是否改用 gRPC 或 HTTP，另行评估，不在本设计内。

### 运行环境

- dev 环境是一台 Mac 上的 9 个 JVM，同一个系统用户，由 IDEA 原生启动；中间件和检索引擎在 NAS 的 Docker 里；没有 Kubernetes 和服务网格。
- 同一个用户下的进程彼此没有隔离，本机各服务的私钥文件彼此都读得到。所以在 dev 里，服务身份挡住的是没有凭据的进程和局域网里的其它机器，不是服务之间的隔离。架构按可以搬到多机部署来设计。

## 设计原则：对 Dubbo 的定制要薄

1. 只用 Dubbo 的公共扩展点和它自己的配置键。证书路径同时写进 `dubbo.ssl.*`：以后去掉我们的证书提供器，Dubbo 内置实现就能接管。
2. 过渡补丁统一放在 utils 的一个适配包里，各自藏在一个小接口后面。类注释写明对应的上游问题和删除条件，每处都有守护测试：Dubbo 升级后行为一变，测试就失败。
3. 不改现有的 Dubbo 过滤器（统一重试、灰度路由、上下文透传、认证附件排除），只规定新过滤器排在它们前后的位置。
4. 证书的签发与续期做成与 Dubbo 无关的“身份来源”组件。Dubbo、Spring 的 HTTP 服务端和客户端都从它取证书；以后换成 SPIRE，只换这一层。
5. 不做需要深入 Dubbo 内部、而主流也只列为可选调优的功能，例如连接最长寿命。

## 目标、非目标与反目标

目标：

1. 服务之间的每次 Dubbo 调用和内部 HTTP 调用都走双向 TLS；切到严格模式后，明文连接一律被拒。
2. 提供方从对端证书得知调用方是哪个服务，按接口的调用方白名单放行，没列出的一律拒绝。
3. 消费方在发出任何请求之前，确认对面确实是它要找的那个服务。
4. 证书短时效、自动续期，两端都不用重启就能换上新证书。
5. 业务上下文只发给持有该用户有效事务令牌的调用方。
6. 下游从签名令牌里取用户和租户，不再相信调用方自己填的参数和附件；提供方按方法做授权。
7. Dubbo 原生支持到位后，补丁可以逐个删除，不需要迁移。
8. 能完全本地化部署（含与公网隔离）：组件都能自建，不依赖公有云的托管服务；公有云托管只作可选项。

非目标：

- 不改网关对浏览器的入口，也不改 admin-web。
- 不部署服务网格，不升级 Dubbo，不换掉 Dubbo。
- 不管中间件连接（Redis、PostgreSQL、Nacos、RocketMQ、Keycloak）的加密。这是另一个主题。
- 不改灰度授权（`rpc-sources`、网关签授权）。它管的是哪个入口的灰度流量可以到达，不是调用方身份。
- 不实现后台任务的令牌申请客户端，只在令牌服务里定好规则并默认拒绝。现在没有这样的调用点。

反目标（即使做到了也算失败）：

- 任何一处失败即放行：证书读不到就接受明文、认不出调用方就放行、没带令牌就当匿名放行。
- 关掉 Netty 的主机名校验却不用服务身份核对顶上，或者因此削弱到外部模型厂商的 HTTPS。
- 把用户访问令牌发给令牌服务以外的任何服务，或者在明文连接上发送。
- 令牌、私钥出现在日志、Redis、Nacos、Git 里。
- 用对端能自己声明的东西当身份，例如请求头、附件、`tri-consumer-appname`、请求体里的 `caller`。
- 过渡补丁散落在 utils 各处，或者改动现有的 Dubbo 过滤器。

## 方案比较

### 总体方案（已定 A）

| 方案 | 做法 | 取舍 |
|---|---|---|
| A（选定） | 通道 mTLS 认服务身份；用户上下文用集中签发的短时效签名令牌，原样下传、每跳验证 | 与 BeyondProd、Istio/SPIFFE、Txn-Token 草案、OWASP 的多数做法一致；工作量最大 |
| B | 全走 OAuth2：服务身份用 Keycloak 客户端凭证令牌，用户上下文每跳做 RFC 8693 令牌交换 | 现成组件多；但 Keycloak 进入每条调用链，令牌是不记名凭据，通道加密照样要做 |
| C | 只加应用层签名的调用方声明，用户上下文继续信任调用方 | 最便宜；共享密钥不是服务身份，一个服务被攻破就能冒充任意用户 |

### 一、内部调用框架（已定：保留 Dubbo）

| 做法 | 取舍 |
|---|---|
| 保留 Dubbo，薄适配（选定） | 灰度、重试、截止时间都不动；3.3.7 要几处过渡补丁，3.3.8 起逐步删除 |
| 换成 HTTP 服务客户端 | 与内部 HTTP 合成一套安全栈；服务之间的灰度路由要重做，Spring Cloud 的按提示路由选不到时会回落 |
| 换成 gRPC | CNCF 标准；要写 protobuf，Nacos 发现与灰度路由要自己接，内部 HTTP 仍要另一套 |

### 二、签发方与密钥库（维护者 21:21 定用密钥库，12-02 批准 OpenBao；身份格式按 SPIFFE）

先排除两种：

- SPIRE（CNCF 毕业项目）：官方只支持 Linux 和 Windows，macOS 只算开发用，没有预编译包。对普通进程的身份证明只看系统用户、用户组和可执行文件路径，本机 9 个 JVM 分不出来。现在不用；以后服务进容器时接入，把下面选定的密钥库当作它的上游 CA（SPIRE 的 Vault 上游插件写明兼容 OpenBao），只换“身份来源”一层。
- 离线 CA 脚本：证书只能长有效期、手工更换，不符合主流的短时效自动轮换。

在线签发方原定 step-ca。维护者问到专门的密钥中间件，补读 Vault 与 OpenBao 的原文后，三者并排如下（2026-12-01 读取，来源见“主流依据”）：

| 问题 | step-ca | Vault | OpenBao |
|---|---|---|---|
| 许可与治理 | Apache-2.0，Smallstep 公司维护；最新正式版 v0.30.2（2026-03-23） | 1.15.0（2023-09）起 BUSL 1.1，许可方 IBM；最新 v2.2.2（2026-11-12） | MPL-2.0；在 Vault 改许可证之前分叉（1.14.8 之后）；Linux 基金会旗下 OpenSSF 的沙箱项目；最新 v2.7.3（2026-11-20） |
| 主流项目怎么对接 | 只有 cert-manager 的一个外部签发器 | Consul、SPIRE、cert-manager 原生对接；Istio、Linkerd 的文档举它作生产级 CA | SPIRE 写明兼容；其他项目没提，接口与 Vault 相同 |
| 中间 CA 私钥 | 文件，按密码加密；生产指南建议放 HSM 或 KMS | 在库内生成（`internal`）后取不回；v2.x 另有加密导出接口，要 root 或 sudo | 在库内生成，只能在生成时导出 |
| 重启后怎么恢复 | 读密码文件 | 重启后封存；社区版要无人值守，得用云 KMS 或另一套 Vault（transit），HSM 只在企业版 | 重启后封存；开源版有 static 封印（2.4.0 起，密钥放文件或环境变量）、PKCS#11、云 KMS |
| 服务只能拿到自己的身份 | 首次的一次性令牌写死 SAN，续期沿用；策略限不到 `/<服务名>` | 每次签发都过角色检查，角色能把 URI SAN 限成一个确定值；限不了“必须带、只带一个” | 同 Vault；另有 CEL 角色（2.3.1 起），文档没写 URI SAN 的写法 |
| 续期 | 凭当前证书 mTLS 调 `/rekey`，一步 | 先凭当前证书登录（证书认证），再交 CSR 签发 | 同 Vault；2.4.0 起可用内联认证把登录并进同一请求 |
| 证书过期以后 | 打开“过期后续期”，过期多久都能续 | 过期证书登录不了（读代码推断），要另配 AppRole 或重新登记 | 同 Vault |
| 名字约束 | 支持 | 签中间 CA 时支持 DNS、IP、email、URI（1.19 起）；1.18.3 起签叶证书时校验 | 只认 DNS，URI 约束被忽略（issue #4104，未关闭） |
| 吊销 | 被动；CRL 是实验功能 | 社区版有 CRL、delta CRL、OCSP 和自动清理 | 同 Vault |
| Java 客户端 | 没有官方的 | Spring Vault 4.1.2（Spring Framework 7.0.11）：PKI 签发、证书认证、AppRole、令牌续期 | 用同一套 Spring Vault；官方没写对 OpenBao 的兼容，要实测 |
| 非 Java 进程续期 | step CLI 守护进程 | Vault Agent：证书认证登录，`pkiCert` 模板到期前重取，内容变了执行命令 | OpenBao Agent，同上 |
| 第三期的签名钥 | 不提供 | Transit：ECDSA P-256，`jws` 格式签名，缺省不可导出 | 同 Vault |
| 存储 | 内置 Badger，单实例 | 推荐集成存储（Raft），强烈不建议单节点用于生产 | Raft 与 PostgreSQL 都可用于生产，新用户推荐 PostgreSQL；单节点 Raft 也不建议；2.7.0 删了文件存储 |

结论：

- 维护者 21:21 定用密钥库，不用 step-ca：主流项目对接最多的是 Vault 这一套接口；OWASP 要求密钥放在 HSM 或隔离的加密服务里；第三期的签名钥也能放进去，以后不用再搬。
- 我定 OpenBao，维护者 12-02 批准：
  - 开源许可，基金会治理，接口与 Vault 相同。
  - 本环境没有云 KMS，也没有 HSM。Vault 社区版重启后要人工解封，或者另起一套 Vault 来解封；OpenBao 的 static 封印能无人值守重启。以后换 HSM 或云 KMS，只改封印配置，开源版就支持。
  - 代价：名字约束只认 DNS；Spring Vault 没写对它的兼容，实施第一步先实测；static 封印的用法超出官方推荐，见“已知边界”。
- 本设计只用 Vault 与 OpenBao 都有的接口：证书认证、AppRole、PKI 的 `sign`、Transit 的签名与读公钥。批准时改选 Vault，服务代码不变，但部署与可用性会变：社区版只能人工解封或接云 KMS（transit 解封要另一套 Vault，那一套同样要解封）。人工解封时，NAS 每次重启后，续期与签令牌都要等维护者解封，“留 8 小时余量”不再成立。

### 三、令牌服务放在哪里（我定：user 服务）

| 位置 | 取舍 |
|---|---|
| user 服务（选定） | 它本来就是用户、租户、权限的权威；业务上下文的查询也在这里 |
| 网关 | 不知道用户属于哪些租户，也没有业务上下文 |
| 新建一个服务 | 多一个要部署和认证的组件，数据还是得回 user 查 |
| Keycloak | 标准令牌交换只支持同域内部换受众，不能带租户等业务声明，也没有 Txn-Token 实现 |

## 设计

### 总览

```
浏览器 ─▶ 网关 ══mTLS＋访问令牌══▶ 服务 X（资源服务器，照旧校验访问令牌）

服务 X ══mTLS══▶ user 令牌端点（HTTP）  访问令牌 ─▶ 事务令牌（每个外部请求一张）
服务 X ══mTLS══▶ user（Dubbo）          事务令牌 ─▶ 业务上下文
服务 X ══mTLS══▶ 提供方 Y（Dubbo）      附件带事务令牌
                 提供方 Y：对端证书 ─▶ 调用方是谁 ─▶ 白名单 ─▶ 验事务令牌 ─▶ 用户上下文 ─▶ 按方法授权
```

三期的关系：

- 第一期交付服务身份、Dubbo 的双线（══）以及调用方白名单。
- 第二期把内部 HTTP 也换成双线，user 的令牌端点从此可用。
- 第三期交付事务令牌与下游授权。它以前两期都切到严格模式为前提：访问令牌只能在双向认证的加密连接上发给 user。

### 第一期：服务身份与 Dubbo mTLS

#### 1. 身份

- 信任域按环境取名，dev 是 `github-dev`，与 Nacos 命名空间同名。
- 每个服务一个身份：`spiffe://github-dev/<服务名>`，服务名取 `spring.application.name`，不是 Dubbo 应用名 `github-dev-<服务名>`。稳定实例和灰度实例是同一个身份。
- OpenBao 自己的服务器身份 `spiffe://github-dev/openbao`，见第 2 节。
- 另有三个第二期才用到的身份：
  - `spiffe://github-dev/gateway`：网关；
  - `spiffe://github-dev/rag-engine`：检索引擎；
  - `spiffe://github-dev/prometheus`。
  第二期还有一个只在 dev 用的开发工具身份，见第二期。
- 证书格式照 SPIFFE 的 X.509-SVID：
  - 恰好一个 URI SAN，值是上面的身份。
  - 另带一个 DNS SAN `<服务名>.github-dev.internal`，留给 Dubbo 3.3.8 之后的原生主机名校验。
  - 密钥用途 `digitalSignature`，扩展用途同时含 `serverAuth` 和 `clientAuth`。
  - EC P-256。

#### 2. 签发与续期：OpenBao 与“身份来源”

- OpenBao 跑在 NAS 的 Docker 里，用官方镜像，单节点：
  - 存储用 NAS 上已有的 PostgreSQL，单独建库和账号。OpenBao 文档把 PostgreSQL 与 Raft 都列为可用于生产，并向新用户推荐 PostgreSQL；单节点 Raft 两家文档都不建议；2.7.0 已删除文件存储。存储在 OpenBao 的加密屏障之外，被当作不可信，写进去的数据都先加密。以后要高可用，加 OpenBao 节点即可。
  - 封印用 static：一把 32 字节的密钥，放在 NAS 上只给 OpenBao 容器读的文件里，重启后自动解封。官方只建议在已有可信来源（例如外部密钥管理器）时用它。本环境没有，这样用与维护者 18:21 定的“dev 先把中间 CA 私钥加密放在 NAS 上”是同一个信任层次，差距见“已知边界”。正式环境改用 HSM 或云 KMS，只改封印配置，再做一次封印迁移。
  - 初始化给出的恢复密钥和根私钥一样离线保存两份（可按持有人用 PGP 加密）。root token 只用于初始设置，之后吊销，需要时再生成（Vault 生产加固指南；OpenBao 的令牌页同样要求）。维护者日常管理用 Keycloak 登录（OpenBao 的 OIDC 认证），只给管理需要的策略；登录只放 `openbao-admin` 组的成员（`bound_claims`），Terraform 也用这条管理登录运行，不留专用的长期管理凭据（第七轮）。
  - 开文件审计，记下每次登录、签发和拒绝；审计日志里的敏感值记为加盐哈希。
  - 每天备份一次（导出 OpenBao 在 PostgreSQL 里的库），放到 NAS 以外；封印密钥、恢复密钥与备份分开放。实施时做一次恢复演练。
- 密钥仪式与管理操作（我定）：
  - 由脚本完成，生成的秘密直接写进权限 0600 的文件，不在终端或会话里显示；脚本只输出指纹与结果。
  - 要口令的步骤（根私钥的加密口令、用根私钥给中间 CA 签名）由维护者在自己的终端里输入。
  - 维护者亲手做的：把根私钥、恢复密钥、封印密钥的副本放到两处彼此独立的离线位置：1Password 一份、平时不插的移动盘一份，根私钥的口令只存在 1Password（维护者 12-02 定）；在浏览器里用 Keycloak 登录 OpenBao。
  - 每日备份放在 Mac 的外置盘上，与封印密钥分开。
- 两级 CA：
  - 根私钥在维护者的 Mac 上离线生成，至少两份放在不同位置，不进 OpenBao，只用来给中间 CA 签名。根离线或放在集群外，是 Istio、Linkerd 与 step-ca 生产指南的共同建议。
  - 中间 CA 在 OpenBao 里用 `internal` 方式生成，私钥不出库；CSR 拿到离线根上签名，签好的证书导回 OpenBao。一个 PKI 挂载可以有多个签发者，换发中间 CA 时新旧并存。签名时加名字约束，见下。
- 服务证书 24 小时。CN 取服务名：OpenBao 的证书认证用 CN 作身份，没有 CN 的证书登录不了（openbao/openbao#1687）。
- OpenBao 自己的服务器证书也由中间 CA 签发，身份是 `spiffe://github-dev/openbao`，有效期 30 天。NAS 上给它配一个 OpenBao Agent，到期前续签，续好后让 OpenBao 重新加载。各服务按信任包和这个身份核对 OpenBao，与服务之间互相核对的方式相同。
- 谁能拿到哪个身份：每个身份一套配置，每次签发都要过检查。
  - PKI 角色 `<服务名>`：URI SAN 只允许 `spiffe://github-dev/<服务名>`；CN 与 DNS SAN 只允许服务名和 `<服务名>.github-dev.internal`；EC P-256；24 小时；同时可作服务端与客户端证书。签出的证书入库，便于审计和按序列号吊销；过期的自动清理。
  - 两种登录方式，拿到的令牌都只带一条策略：只能调本服务角色的 `sign`（第三期 user 另加 Transit 的权限）。令牌寿命以分钟计，用完即吊销。
    - 证书认证：只认本环境的根，URI SAN 必须是本服务的身份。日常续期走它。
    - AppRole：首次登记和证书过期后用。
  - 角色限不住“必须带 URI SAN、只带一个”，两家文档都没有这个字段。所以身份来源拿到新证书先核对，不符就不用；对端在握手后也核对（第 4 节）。
  - 名字约束作纵深防御：离线根给中间 CA 签名时，DNS 限在 `github-dev.internal` 下，URI 限在 `github-dev` 下。OpenBao 签发时不认 URI 约束（openbao/openbao#4104），由验证方在校验证书链时检查。`github-dev` 是单标签名，RFC 5280 要求 URI 约束写完整域名，能否生效要实测；不生效就只加 DNS 约束，URI 的信任域由验证方核对。
- 首次登记：维护者给服务生成一份 AppRole 凭据，连同信任包写进它的私有目录。服务启动时发现还没有证书，就在本地生成密钥，用 AppRole 登录，把 CSR 交给 `sign`，拿到第一张证书。
  - dev：凭据不设到期、不限次数，留着在证书过期后重新取证（见下）。
  - 正式环境：凭据只能用一次、时效很短，经响应包裹交付，登记完就失效；证书过期了就重新登记。
- 续期由 utils 新增的“身份来源”组件在服务进程内完成：
  - 时机照 step CLI：寿命过 2/3 时续期，加寿命 1/20 以内的随机抖动。失败按分钟重试，每次失败都告警。
  - 每次续期：在本地生成新密钥；用当前证书做 mTLS，经证书认证登录；把新密钥的 CSR 交给 `sign`，拿到新证书链。私钥只在服务本机产生，每次都换新的。不用 `issue`：它在 OpenBao 那边生成私钥再传回来。工作负载自己生成私钥、只交 CSR，Istio 与 Linkerd 都这样做。
  - 新证书和私钥各自先写临时文件并刷盘、再原子改名并刷目录（先私钥后证书；两次改名之间崩溃会留下新私钥配旧证书，下次启动按“不配对”重新取证，utils 2.1.7），然后通知订阅方。
  - 客户端用 Spring Vault：`VaultPkiOperations.signCertificateRequest`、`ClientCertificateAuthentication`、`AppRoleAuthentication`，不手写 HTTP。Spring Vault 4.1 的 `CertificateContainer` 不用：我们要本地生成密钥、原子落盘、通知订阅方，还要能换成 SPIRE，这些由身份来源自己做。
  - Spring Vault 没写对 OpenBao 的兼容。实施第一步先对真实的 OpenBao 跑通登录和签发；不通就停下，由维护者在“改用 Vault”和“身份来源直接调这几个接口”之间选。
- 吊销是被动的：要吊销某个身份，就停用它的证书认证和 AppRole，不再给它签发；已签的证书最长 24 小时后失效，必要时再按序列号吊销。证书只在握手时核对，已建立的连接不受证书过期影响：要立刻切断一个可疑身份，停用之后还要重启与它相连的服务（第七轮）。各服务不查 CRL 或 OCSP；OpenBao 开源版两样都有，以后要主动吊销时再接。
- 服务停机期间证书过期：
  - 证书认证用不了过期的证书（Vault 的登录代码用 Go 的 `x509.Verify`，没有另设时间）。
  - dev 的 Mac 会休眠，服务会停几天。所以 dev 的服务用私有目录里的 AppRole 凭据登录，取一张新证书，之后照常续期。用 AppRole 时信任包是这条连接唯一的信任锚、从磁盘重读，先按配置的指纹核对，不符就不连（utils 2.1.7；之前只在启动时核对）。
  - 代价：私有目录被盗时，凭这份凭据能为该身份取证，直到维护者作废它。退役的身份要作废凭据、停用角色。正式环境不留长期凭据。
- 身份来源对外是一个小接口，提供：
  - 当前证书链、私钥、信任包，以及“证书已更换”的订阅；
  - 动态的密钥管理器与信任管理器，每次握手时取当前证书，供第二期的 HTTP 客户端使用。
  实现目前只有 OpenBao 一种；以后接 SPIRE 时，再加一个 Workload API 的实现。
- 文件位置：

  ```
  <私有目录>/<信任域>/            例如 ~/.config/kellen-github/pki/github-dev/
    bundle.pem                    信任包（根证书）
    <服务名>/cert.pem              当前证书链（叶子加中间）
    <服务名>/key.pem               当前私钥
    <服务名>/approle.json          AppRole 凭据（只在 dev）
  ```

  - 目录 0700，文件 0600，不进 Git 和 Nacos。
  - 私有目录、OpenBao 地址、信任包指纹都是每台机器不同的值。它们按工作区现有的服务环境变量机制给出：kellen-workspace 的 `scripts/service_runtime_environment.py` 加键，`docs/service-environment.md` 同步说明。维护者要重新生成一次 IDEA 的环境文件。
- 启动时检查，任何一项不满足就启动失败并说明原因：
  - 证书缺失、已过期，或私钥与证书不匹配（换证书中途崩溃，utils 2.1.7 起）：私有目录里有 AppRole 凭据就用它取一张新证书，没有凭据或取不到就启动失败；
  - 证书能链到信任包，信任包的指纹与配置一致；
  - 恰好一个 URI SAN，且等于本服务的身份。
- 指标：证书剩余寿命、续期次数与失败次数。剩余不足 1/3 而续期仍在失败时告警。

#### 3. 策略表

一张表管两个方向，放在 8 个服务都导入的共享配置里：

```yaml
fleet:
  security:
    rpc:
      mode: strict                # off | permissive | strict，含义见第 6 节
      trust-domain: github-dev
      services:
        "[com.kellen.security.oauth2.SecurityContextRpcService]":
          provider: user
          callers: [ai, ai-agent, ai-memory, mcp, message, rag, report]
        "[com.kellen.rpc.user.UserRpcService]":
          provider: user
          callers: [message]
        "[com.kellen.rpc.rag.RagRetrievalRpcService]":
          provider: rag
          callers: [ai]
        "[com.kellen.rpc.memory.MemoryRetrievalRpcService]":
          provider: ai-memory
          callers: [ai-agent]
```

- `provider`：消费方期望对面是谁。对端证书的身份不是它，就不发请求。期望身份来自这张表，不取注册中心里对方自己登记的应用名。
- `callers`：提供方允许谁调。对端证书的身份不在名单里就拒绝。
- 表里没有的接口：提供方拒绝所有调用方，消费方拒绝发起调用。ai-memory 那三个没有调用方的接口因此不可达。
- Dubbo 框架自带的接口（应用级服务发现用的元数据服务等）不进这张表，规则固定为“同一信任域内任何通过认证的服务都可以调、也都可以被调”。具体有哪些接口由实施时核实。
- 白名单每次调用都按当前配置判断，改了配置立即生效。`mode` 的变化只影响新连接，已有连接要等它断开或服务重启。
- 策略不能让受它约束的服务自己改：
  - 现状：服务账号 `github-dev-app` 对整个 `github-dev` 命名空间可读写；Nacos 内置鉴权只有“允许”规则，没有“拒绝”。
  - 做法：安全策略（本节和第二、三期的策略表）放进单独的配置分组。服务账号的写权限从“整个命名空间”收窄到它实际要写的资源，对策略分组只给读；策略由维护者账号发布。
  - 现有写入要逐项回归：ai-agent 的 Prompt 同步与 A2A 注册、mcp 的注册、各服务的服务注册。
  - 权限的具体写法按 Nacos 3.3 的鉴权模型定；按分组收窄做不到时，改为单独的命名空间。改权限前先备份，改后逐项读回。

#### 4. utils 里的组件

| 组件 | 用到的 Dubbo 扩展点 | 职责 |
|---|---|---|
| 证书提供器 | `CertProvider`（公共 SPI） | 从身份来源取当前证书，按模式给出 `AuthPolicy`。只要模式不是 `off` 就绝不返回空 |
| 服务身份过滤器（提供方） | `Filter`（公共 SPI） | 取对端身份，查白名单。排在现有上下文透传过滤器之前：没通过认证的调用不会绑定租户、数据源和事务号 |
| 服务端身份核对（消费方） | `ClientStreamFactory`（公共 SPI，签名里有内部类型） | 建流之前核对对端身份等于策略表里的 `provider` |
| 对端身份读取 | 内部类 | 见第 5 节，补丁 2 |
| 消费端 TLS 上下文 | 内部类 | 见第 5 节，补丁 3（utils 2.7.1 起直接交给 Dubbo，换证书不用另外刷新） |

- 身份只来自 TLS 握手验过的证书。
- 过滤器把调用方服务名放进调用上下文，业务代码可以读。
- 拒绝时抛 `RpcException`（禁止访问类错误码），统一重试把它归为不可重试。
- 连接未就绪不是拒绝（utils 2.1.7）：消费方建流时取不到连接、连接已断开、TLS 握手没在本次调用的剩余时间内完成（封顶 3 秒）、握手途中连接断开或读写失败，都还没发请求帧，标“未发出”，统一重试按 gRFC A6 的透明重试处理，不记身份判定；只有 TLS 层报错（证书不受信任、对端报警、对端回的不是 TLS 数据）按握手失败拒绝；对端不回话就关连接（如提供方还是明文）也算连接未就绪，与 gRPC 归为 UNAVAILABLE 一致。
- injvm 调用不出进程（utils 2.1.7）：提供方记“放行（本地）”，调用方是本服务自己；消费方不求期望。消费方引用不是 Triple 协议族（`tri`、`grpc`）的远程协议（如 `dubbo`）时两种模式都拒绝：只有它们在建流前核对服务端证书；没写协议的引用由守卫限定为 `tri,grpc`，提供方同时导出别的协议时不会被随机选到。
- `CertProvider` 是框架级扩展点，由 Dubbo 自己创建，拿不到 Spring 的 Bean。身份来源要在 Dubbo 启动之前装进一个静态持有器。
- 证书路径同时写进 `dubbo.ssl.*`，指向身份来源写出的文件。现在我们的证书提供器优先；`off` 模式下要确保 Dubbo 内置实现不会接管，由实施时按 `CertManager` 的取用顺序核实。

#### 5. 过渡补丁与删除条件

utils 2.7.1（2027-01-01，Dubbo 3.3.8）撤掉了补丁 1 和补丁 3 原来的做法，下表按撤掉以后写；补丁 2、4 还在。

| 补丁 | 做法 | 删除条件 | 守护测试 |
|---|---|---|---|
| 1. 关掉 Netty 默认主机名校验（2.7.1 已撤） | 以前改整个 JVM 的 Netty 缺省值。现在只有交给 Dubbo 的那一个客户端上下文不核主机名，握手时核对方在本信任域里；同一 JVM 里别的 Netty 客户端照缺省核主机名 | 已撤 | 同一份只有服务名的证书：交我们的上下文能连上，交普通证书因主机名不符连不上 |
| 2. 读对端证书 | 按远端地址在 `PortUnificationExchanger.getServers()` 里找服务端，取连接，反射调 `getNioChannel()`，读通道属性 `ssl-session`。任何一步取不到都按“没有身份”处理 | 上游给 Triple 暴露 TLS 会话的公共接口 | 真实 Triple 加 TLS，提供方看到的身份等于调用方证书里的身份 |
| 3. 消费端更换证书（2.7.1 换了做法） | 以前证书一换就用反射重建各连接客户端的 `SslContext`。现在由 `FleetClientTls` 把我们自己的长期上下文直接交给 Dubbo，每次握手现取证书与信任包，之后新建的连接（含断线重连）出示新证书；已建立的连接不动。这个类放在 Dubbo 的包里，因为它用的 `PreparedClientCert` 只在包内可见 | Dubbo 让自定义证书提供器给的证书也能更新，或者把直接给上下文的做法公开。3.3.8 自带的更新（#16640，`dubbo.ssl.refresh-interval-ms`）只管它自己读的证书文件，又按实例地址核证书，用不上 | 提供器给普通证书时，断线重连仍出示原证书（上游改了这条会失败，提醒重看）；用我们的上下文，已建立的连接不变，断线重连出示新证书 |
| 4. 不经过滤器链的调用求服务端期望 | 消费方建流时调用线程上没有期望的，只认 Dubbo 取提供方元数据时自己建的引用（`MetadataService`、`MetadataServiceV2`：3.3.7 的 `MetadataUtils#referMetadataService` 取协议时不要包装，开了 auth 也只挂 `-default,consumersign`，没有消费方过滤器）：反射读 `TripleClientCall` 的 `requestMetadata.service` 得到接口名（3.3.7 在调建流工厂前已赋值），是这两个才按框架接口的规则求期望；其余不经过滤器链的调用（接口名取自 URL 路径，应用级服务发现时由对端提供）与读不到接口名的，两种模式都按“没有期望”拒绝（utils 2.1.4 加、2.1.5 收窄，第七轮） | Dubbo 取元数据的引用改为带过滤器链，或 Dubbo 提供核对服务端证书身份的扩展点（与服务端身份核对同删） | 真实 Triple 加 TLS，照 `MetadataUtils` 建不带过滤器链的引用：元数据接口在信任域内放行；业务接口、路径写成框架包名的调用两种模式都按“没有期望”拒绝；补丁所读的内部字段另有守护 |

身份过滤器不能被配置去掉（utils 2.1.5，第七轮）：白名单与服务端期望都在两个 Dubbo 过滤器里执行，而 Dubbo 的 filter 配置能去掉它们（`-名字`、`-default`）。启动模式不是 `off` 时，服务或引用最终的 filter 配置（提供方、消费方配置与服务、引用自己的按 Dubbo 拼 URL 的口径合起来，含配置中心的外部配置）去掉了身份过滤器，就在导出或引用之前启动失败；显式列回的照常。Dubbo 自己在内部模块导出的 `MetadataService`、`MetadataServiceV2` 除外（utils 2.1.6，第八轮）：Dubbo 建它们时固定 `filter=-default`（框架接口不经过滤器链），这两个接口正是消费端不经过滤器链时只认的两个，调用方仍要过 mTLS 握手（框架接口接受信任域内任意身份）；业务模块里的同名接口、Dubbo 其他内部服务（指标服务、MCP 等）照常核对，要打开那些服务先定身份怎么核对。共享 `dubbo.yaml` 设 `dubbo.registry.use-as-config-center: false`：没配配置中心时 Dubbo 会把注册中心当配置中心、读注册分组里的 `dubbo.properties`，而服务账号对注册分组有写权限。本服务群不用 Dubbo 的动态配置与治理规则，灰度路由靠静态标签。

- 消费端的 Dubbo 连接不核主机名，靠握手时核信任域、建流前核服务端身份顶上。3.3.8 建连接时把实例地址交给 Netty，缺省要和证书对得上，而我们的证书里只有服务名（2027-01-01 实测：只升版本、不给我们自己的上下文，TLS 用例 15 个里 11 个失败）。
- 服务端身份核对用的是公共扩展点。3.3.8 有 `ssl.server-name`，但只能在代码里逐条连接设，配不到每个引用上，所以没有改用原生主机名校验去核对 DNS SAN。
- 握手失败时调用方只看到“没有可用提供方”。交付文档要写明排查入口：消费端日志里 `NettyConnectionClient` 的 WARN “Failed to start NettyConnectionClient …: TLS handshake failed”（原因写在它的 Caused by 里），之后每次重连失败打 ERROR “Failed to connect to server”；提供方日志里 `NettyPortUnificationServerHandler` 的 ERROR “Port unification TLS handshake failed”（3.3.8 实测）。

#### 6. 模式与切换

| 模式 | 提供方 | 消费方 |
|---|---|---|
| `off` | 明文，行为同现在 | 明文 |
| `permissive` | TLS 和明文都接受；身份和白名单只记录“本该拒绝”，不拒绝 | 走 TLS，核对服务端身份 |
| `strict` | 只接受 TLS，且要客户端证书；没有身份或不在白名单就拒绝 | 走 TLS，核对服务端身份 |

- 从 `off` 切到 `permissive`：还没重启的旧提供方不认 TLS，消费方会失败到它重启为止。dev 里 9 个服务一起重启，窗口是几秒。
- 在 `permissive` 下跑全链路验证，确认指标里每个调用都带身份、没有“本该拒绝”，再切 `strict` 并重启。

### 第二期：内部 HTTP mTLS

- 各服务的 HTTP 端口（含管理端口）改成 HTTPS，`strict` 下要求客户端证书（模式见本节末）：
  - 服务端证书由 Spring Boot 的 SSL 证书包从身份来源写出的文件读取，打开 `reload-on-update`。Spring 文档写明 Tomcat 与 Netty 服务端支持这种热重载。
  - 身份校验在 Spring Security 里做：取对端证书的 URI SAN，按策略表的 HTTP 部分放行。
- 调用方带客户端证书：
  - Spring 文档没有保证出站 HTTP 客户端会跟着证书包重载。所以出站客户端的 TLS 上下文都用身份来源的动态密钥管理器与信任管理器构建：每次握手取当前证书，新连接自动用上新证书。java-spiffe 也是这个做法。
  - 网关：转发到各服务的 HTTP 客户端照上面构建。浏览器入口不变。
  - rag → 检索引擎：JDK 客户端照上面构建。
  - Prometheus：抓取配置加客户端证书。它的证书由 NAS 上的 OpenBao Agent 签发和续签：Agent 的 `pkiCert` 模板让 OpenBao 生成私钥交给 Agent 写盘，OpenBao 不保存；续好后由 Agent 执行命令通知它重新加载。它是否每次连接都重读证书文件，实施时核实。
- 服务之间的 HTTP 调用改用 utils 新增的内部 HTTP 客户端：
  - 经 Nacos 服务发现选实例。现在只有网关用服务发现；服务之间的 HTTP 没有，ai → ai-agent 是借道网关的浏览器入口实现灰度的。
  - 灰度照网关现有的做法：请求带有效灰度授权时，把目标服务名换成 `<服务>-canary-<标签>`；选不到实例就失败，不回落稳定实例（从来不查稳定服务名）。
  - 带客户端证书；核对对端证书的身份等于目标服务。
  - 用于第三期的令牌端点和公钥集合，以及 ai → ai-agent。
- ai → ai-agent 改为直连：
  - ai 用内部 HTTP 客户端直接调 ai-agent，不再经网关。
  - 灰度授权照旧由 ai 重签给 ai-agent，只是不再绕回网关。
  - ai-agent 在 Nacos AI Registry 里登记的 AgentCard 地址不变，仍是网关的公开地址，供外部客户端使用。
- 检索引擎（Python，NAS）：开启 TLS，按同样的模式要求客户端证书；它的证书同样由 NAS 上的 OpenBao Agent 签发和续签，续好后让引擎重新加载。
- 策略表加 HTTP 部分：

  ```yaml
  fleet:
    security:
      http:
        mode: strict
        callers:
          default: [gateway]                 # 业务接口只允许网关来调
          management: [prometheus]           # 管理端口只允许 Prometheus 来抓
          ai-agent-stream: [gateway, ai]     # ai 直连 ai-agent 的接口
          user-token-endpoint: [ai, ai-agent, ai-memory, mcp, message, rag, report]   # 令牌端点与公钥集合
  ```

  键名与粒度由实施者定，语义按上面的例子。
- 开发调试：
  - 再签发一个开发工具身份 `spiffe://github-dev/dev-tools`，只在 dev 的白名单里出现。
  - 本机直接调服务端口（curl、全链路验证脚本）时用它。
  - 脚本运行前先取一张新证书：本地生成密钥，用私有目录里的 AppRole 凭据登录，把 CSR 交给 `sign`。
- 原有的应用层认证（访问令牌、运维令牌、客户端凭证令牌）全部保留，mTLS 是在它们之下多加的一层。
- 模式：

  | 模式 | 服务端 | 调用方 |
  |---|---|---|
  | `off` | 明文 HTTP，同现在 | 明文 |
  | `permissive` | HTTPS，客户端证书可选；没出示证书或身份不在白名单的只记录“本该拒绝” | HTTPS，带客户端证书，核对对端身份 |
  | `strict` | HTTPS，必须出示客户端证书；身份不在白名单就拒绝 | 同上 |

  - 与第一期不同，HTTP 的宽松模式不收明文。Spring Boot 的端口用属性只能配成 HTTP 或 HTTPS 之一，两者并存要编程另加连接器（Web 服务器 how-to）；Istio 的宽松模式则在同一端口上两种都收。
  - 所以从 `off` 切到 `permissive` 时，调用方要同时改用 HTTPS。dev 里各服务、网关、Prometheus、引擎一起切，窗口是几秒，与第一期从 `off` 切到 `permissive` 相当。
  - 以后多机部署、不能一起切时，迁移期间另开一个 HTTPS 连接器，调用方逐个切过去，最后关掉明文连接器。
  - 先在 `permissive` 下观察，确认没有“本该拒绝”，再切 `strict`。

### 第三期：用户上下文令牌

#### 1. 令牌服务：user 的 HTTP 令牌端点

照 `draft-ietf-oauth-transaction-tokens-11` 第 11 节：

- 各服务经第二期的内部 HTTP 客户端找到 user：走服务发现，按灰度选实例，选不到不回落。令牌端点与公钥集合都在 user 的内部 mTLS 端口上，路径固定。
- `POST` 到 user 的令牌端点，表单编码，参数：
  - `grant_type=urn:ietf:params:oauth:grant-type:token-exchange`
  - `requested_token_type=urn:ietf:params:oauth:token-type:txn_token`
  - `audience=github-dev`（信任域）
  - `scope`
  - `subject_token` 为用户的访问令牌，`subject_token_type=urn:ietf:params:oauth:token-type:access_token`
  - `request_details` 带请求的活动租户
  - `request_context` 带来源地址与认证方式
- 调用方用 mTLS 客户端证书认证，照 RFC 8705 第 2.1 节的 `tls_client_auth`：
  - 每个请求带 `client_id`，取服务名。
  - user 为每个调用方登记 `tls_client_auth_san_uri`，值是它的身份 `spiffe://github-dev/<服务名>`。
  - 证书的 URI SAN 与登记值对不上，或者没出示证书，回 `invalid_client`。
- 处理顺序：
  1. 调用方必须在令牌端点的白名单里（第二期的策略表）。
  2. 校验访问令牌：Keycloak 的签名、签发方、有效期；受众必须是该调用方登记的受众之一。
  3. 照现在 `resolve` 的规则：用户存在且启用；用户登记的 Keycloak 用户 ID 等于令牌的 `sub`；请求的租户在用户可访问的租户里。
  4. 请求的 `scope` 不得超过该调用方登记的范围；超过或无法确定时拒绝。
  5. 签发事务令牌。响应照 RFC 8693 第 2.2.1 节与草案第 11.4 节：`access_token` 是事务令牌，`token_type` 为 `N_A`，`issued_token_type` 为 txn_token 类型，带 `expires_in`，不含刷新令牌；签发的 `scope` 与请求的不同时写明 `scope`。错误照 RFC 8693 第 2.2.2 节，格式同 RFC 6749 第 5.2 节：请求无效用 `invalid_request`，不能为所请求的受众签发用 `invalid_target`。
- 内部发起的请求（`subject_token_type` 为 `self_signed` 或 `unsigned_json`）照草案支持，但由策略决定，缺省一律拒绝。现在没有这样的调用方。
- 调用方登记表放在 user 自己的配置里：

  ```yaml
  fleet:
    security:
      tts:
        token-lifetime: 300s
        requesters:
          ai:        { audiences: [github-api], scopes: [fleet.rpc] }
          ai-agent:  { audiences: [github-ai-agent], scopes: [fleet.rpc] }
          message:   { audiences: [github-api], scopes: [fleet.rpc] }
          ai-memory: { audiences: [github-api], scopes: [fleet.context] }
          mcp:       { audiences: [github-mcp], scopes: [fleet.context] }
          rag:       { audiences: [github-api], scopes: [fleet.context] }
          report:    { audiences: [github-api], scopes: [fleet.context] }
  ```

  - 键名就是 `client_id`。每个调用方的 `tls_client_auth_san_uri` 固定为 `spiffe://<信任域>/<键名>`，由键名得出，不另写。
  - `fleet.context` 只能用来取本服务自己的业务上下文。
  - `fleet.rpc` 还能带着去调下游。
  - 受众的值以各服务资源服务器配置里的受众为准，实施时逐个核对。
- 公钥：
  - 在固定路径发布公钥集合（RFC 7517），只在内部 mTLS 端口上提供。每把钥写明 `kty: EC`、`crv: P-256`、`x`、`y`、`kid`、`use: sig`、`alg: ES256`；换钥期间新旧 `kid` 并存。
  - 不发布 RFC 8414 元数据：它要求签发方是能用 DNS 解析的 https 地址，再从它推出元数据地址；本环境的实例地址是动态的，没有内部 DNS。各服务改经服务发现找到公钥集合，与 Istio 的 `RequestAuthentication` 直接配置 `jwksUri` 是同一类做法。
  - 令牌的 `iss` 是 `spiffe://github-dev/user`，验证方按配置的期望值核对。
- 签名钥：
  - 放在 OpenBao 的 Transit 引擎里，类型 `ecdsa-p256`，不开导出（缺省就不可导出，开了关不掉）。user 调 Transit 的 `sign`：输入是 JWS 的签名输入，哈希用 SHA-256，`marshaling_algorithm=jws` 直接得到 JWS 要的签名格式，并用 `key_version` 指定哪一版。私钥不出库。
  - 公钥集合由 Transit 各版本的公钥生成，`kid` 取钥名加版本号。
  - user 用自己的服务证书经证书认证登录 OpenBao，策略只允许签名和读公钥。令牌到期前续期；证书更换后用新证书重新登录。
  - 自动轮换照 OIDC Core 第 10.1.1 节：Transit 新建一个版本，先发布进公钥集合，过一段时间才开始用它签名；旧版本停用后再保留一个令牌寿命，然后从公钥集合移除。周期与重叠时长由实施者定。
  - 多个 user 实例（稳定与灰度）共用同一把 Transit 密钥。
  - 每签一张令牌都要调一次 OpenBao，多一个网络来回，dev 里的耗时实施时实测。OpenBao 不可用时签不出新令牌，外部请求失败并告警。SPIRE 的 `hashicorp_vault` 密钥管理插件也把签名钥放在 Transit 里。
  - JWS 里的 ES256 签名是 64 字节的 R‖S（RFC 7518 第 3.4 节），而 JDK 的 `SHA256withECDSA` 输出 DER。所以令牌的组装和验证都用 JOSE 库（Spring Security 的 JWT 支持用的是 Nimbus JOSE+JWT），签名这一步交给 Transit，不手写。

#### 2. 令牌格式

```
头：{ "typ": "txntoken+jwt", "alg": "ES256", "kid": "<钥编号>" }
体：{
  "iss": "spiffe://github-dev/user",
  "aud": "github-dev",
  "iat": <签发时间>, "exp": <签发时间加 300 秒>,
  "txn": "<事务编号>",
  "sub": "<user_id>",
  "scope": "fleet.rpc",
  "req_wl": "spiffe://github-dev/<申请令牌的服务>",
  "tctx": { "tenant_id": "<经 user 核实的活动租户>", "idp_sub": "<Keycloak 用户 ID>" },
  "rctx": { "req_ip": "<浏览器来源地址>", "authn": "keycloak", "transport": "https" }
}
```

- 不放权限码、角色和数据范围，也不放访问令牌。
- 草案还没定稿，历史上改过声明的名字。声明名和 `typ` 集中定义在一个类里。

#### 3. 调用方：每个外部请求一张

- 事务令牌按草案的语义对应一次事务：一个外部请求最多申请一张，在请求结束时丢弃，不跨请求复用。
- 按需申请：请求处理中第一次需要它时才去申请，没用到就不申请。需要它的时机有两种：
  - 取业务上下文时缓存没命中；
  - 要调下游 Dubbo。
- 业务上下文：
  - 照旧走两级缓存（本地加 Redis，按灰度或稳定分开）。
  - 缓存没命中时，带事务令牌调 user 的业务上下文接口。接口不再接收 `userId` 参数：用户和租户取自令牌，见第 5 节。
  - user 返回的业务上下文由它签名，缓存里存的是签名后的形式，读出时验签，防止共享 Redis 里的副本被篡改。
- 事务令牌只放在本请求的内存里，不进 Redis，不进日志，日志只记 `txn`。认证结果对象可以带着它，但不参与序列化，打印时遮掉。
- 调用端过滤器：当前线程绑定了事务令牌、且目标接口要求用户上下文时，把它放进附件 `txn-token`。Triple 的附件就是 HTTP/2 头，与草案规定的 `Txn-Token` 头一致。HTTP 调用用 `Txn-Token` 头。
- ai 和 ai-agent 的 Dubbo 调用在响应式流里执行，线程不一定是请求线程。它们已有的身份对象（`AiRequestIdentity`、`AgentRequestIdentity`）要带上事务令牌，在绑定用户的同一处绑定令牌。utils 提供绑定用的工具。
- 访问令牌只发给 user 的令牌端点，不进任何附件。
- ai → ai-agent 的直连 HTTP 调用：
  - 照旧做 RFC 8693 令牌交换，取 ai-agent 的访问令牌（ai-agent 是资源服务器）。
  - 同时在 `Txn-Token` 头带上事务令牌。
  - ai-agent 收到后核对两者属于同一用户，然后直接沿用这张事务令牌调 ai-memory，不必再申请。
- 网关剥掉外部请求自带的 `Txn-Token` 头：草案要求事务令牌不得在信任域之外被接受。ai → ai-agent 已不经网关，网关可以对所有入站请求一律剥掉。

#### 4. 提供方：验证与授权

策略表给要求用户上下文的接口加两项：

```yaml
"[com.kellen.rpc.rag.RagRetrievalRpcService]":
  provider: rag
  callers: [ai]
  user-context: required
  methods:
    retrieve: { authority: "rag:retrieval:use" }
```

- `UserRpcService`、`MemoryRetrievalRpcService`、业务上下文接口同样标 `required`。
- `methods` 里每个方法可以要求一个权限码；不写就只要求有效的用户上下文。权限码由实施时逐个确认。

提供方过滤器排在服务身份过滤器之后：

1. 取附件 `txn-token`。接口标了 `required` 而没带，拒绝。
2. 验证：
   - 签名：公钥集合由内部 HTTP 客户端从 user 的固定路径取得并缓存；遇到不认识的 `kid` 才重取（OIDC Core 第 10.1.1 节），重取有频率上限。
   - `typ` 是 `txntoken+jwt`，算法在白名单里。
   - `aud` 等于本信任域，没过期，必需的声明齐全。
3. 建立用户上下文：
   - 用令牌里的用户和租户取业务上下文，走同一套签名缓存。
   - 写进 `UserContextHolder` 与 `TenantContextHolder`，和 HTTP 请求一样。审计字段因此填上真实用户，数据权限也在提供方生效。
   - 附件里也带了租户而与令牌不一致时，拒绝。
4. 方法要求权限码而用户没有，拒绝。
5. 调用结束后清理。

两点说明：

- 不要求 `req_wl` 等于直接调用方。事务令牌按草案原样沿调用链下传；直接调用方由第一期的 mTLS 身份给出。
- 在提供方线程上写入用户上下文，会让数据权限和审计字段开始生效。实施计划要逐个列出受影响的查询，并给出前后对比的测试。

用户上下文的校验单独有一个开关，取值也是 `off`、`permissive`、`strict`，方便分步切换；它不是 `off` 时，要求第一、二期的模式已经是 `strict`。

#### 5. 各服务要改的地方

| 仓库 | 改动 |
|---|---|
| utils | 三期的全部组件，含第二期的内部 HTTP 客户端；`AUTH_SPEC.md`、`RPC_API_CODING_SPEC.md` 更新 |
| user | 令牌端点、公钥集合、签名钥的轮换（钥在 OpenBao 的 Transit 里）；业务上下文接口改为凭事务令牌取；`getUserById` 的租户必须等于令牌里的租户，平台超级管理员除外；调用方登记表 |
| ai | 第二期：调 ai-agent 改为内部 HTTP 客户端直连；第三期：`AiRequestIdentity` 带上并绑定事务令牌，调 ai-agent 时带 `Txn-Token` 头；`SECURITY_CODING_SPEC.md` 第 19 行“服务身份签名”的过时写法改掉 |
| ai-agent | `AgentRequestIdentity` 带上并绑定事务令牌，核对它与访问令牌属于同一用户；`DubboMemoryAgentClient` 去掉手工写租户附件 |
| ai-memory | `caller` 不再取请求体：发起方取事务令牌的 `req_wl`，直接调用方取 mTLS 身份，两个都记，新增一列（Flyway 迁移）；请求里的用户、租户必须等于验证过的值 |
| rag | 租户照旧从租户上下文取，来源变成令牌 |
| message、mcp、report | 升级依赖 |
| gateway | 第二期：转发到各服务的 HTTP 客户端带证书；第三期：剥掉入站请求的 `Txn-Token` 头 |
| 检索引擎 | 第二期：TLS 与客户端证书 |
| kellen-workspace | 第一期：服务环境变量加键与说明 |
| Nacos（运维） | 第一期：安全策略单独分组，服务账号写权限收窄 |
| admin-web | 不改 |

- 业务上下文接口改为凭事务令牌后，旧的 `resolve(userId, 租户)` 先从策略表删掉，接口就不可达；下一次发版从代码里删除。

#### 6. 与草案不一致的地方

- 草案里向令牌服务申请的是外部入口。这里是每个资源服务器：网关是令牌中继，用户访问令牌最先在资源服务器被验证，它们就是草案说的外部入口。
- 草案没规定公钥怎么发布。这里在 user 内部端口的固定路径发布 RFC 7517 公钥集合，各服务经服务发现取得；轮换照 OIDC Core 第 10.1.1 节。
- 草案只规定 HTTP 头。Dubbo 上用附件 `txn-token`，它在 Triple 上就是 HTTP/2 头。

### 观测与排障

- 指标：
  - 身份与白名单的判定次数，按链路、接口、结果（放行、拒绝、本该拒绝）、原因分；
  - 证书剩余寿命、续期次数与失败次数；
  - 事务令牌的签发、验证通过、拒绝次数；
  - Transit 签名的次数、失败次数与耗时；
  - 签名钥轮换事件。
- 日志：拒绝时记链路、接口、调用方身份、原因、`txn`。不记令牌、私钥和证书内容。
- 调用方看到的错误：
  - 身份或令牌被拒：禁止访问类错误。
  - 资源服务器在认证阶段拿不到事务令牌或业务上下文：按“业务上下文暂不可用”回 503，并记错误日志，因为这说明配置不一致。

### 发布与回滚

- 第一期：
  1. 在 NAS 部署 OpenBao：建库、static 封印、初始化、离线根签中间 CA、角色与策略、审计与备份。改编排前先备份。
  2. utils 发版（不兼容的配置变化，版本按 `VERSIONING_SPEC.md` 评估），kellen-workspace 加环境变量键，共享配置加策略表，模式先 `off`。
  3. 给 8 个服务生成 AppRole 凭据、登记首张证书，各服务升级，重新生成 IDEA 环境文件。
  4. 模式改 `permissive`，重启，跑全链路验证并看指标。
  5. 模式改 `strict`，重启，再跑一遍，外加反向用例。
  6. 观察一个完整的证书续期周期（24 小时）：两端都续上了新证书，消费端刷新计数增加；旧证书过期后已建立的连接照常可用，新连接与断线重连出示新证书。
- 第二期：网关、各服务、检索引擎、Prometheus 按 `off`、`permissive`、`strict` 依次切。
- 第三期：
  1. utils 再发版（新增与修改 RPC 契约）。
  2. user、ai、ai-agent、ai-memory、rag 改代码，其余只升级。
  3. 用户上下文开关依次切。
  4. 从策略表删掉旧的 `resolve`，下一次发版从代码里删除。
- 回滚：把对应的模式改回上一档并重启；或者各服务退回上一版本。证书、钥与 OpenBao 留着不影响旧版本。

### Dubbo 原生支持之后

| 时机 | 动作 |
|---|---|
| 升到含 #16590 的版本（预计 3.3.8） | 删除补丁 1；评估用原生主机名校验加期望服务器名核对 DNS SAN，可行则删除服务端身份核对 |
| 上游给 Triple 暴露 TLS 会话的公共接口 | 删除补丁 2，改用公共接口 |
| 升到含 #16640 的版本（预计 3.3.8） | 删除补丁 3（守护测试“不刷新时重连仍出示原证书”会先失败提醒） |
| 内置 `CertProvider` 支持宽松模式且读不到证书时不再放行 | 删除我们的证书提供器，由 `dubbo.ssl.*` 接管 |

调用方白名单和事务令牌的过滤器保留：Dubbo 原生的按身份授权只随 Istio 提供。

### 以后上正式环境与本地化部署

维护者 12-02 问正式环境用什么密钥库，并要求整个项目的升级都考虑完全本地化部署（自建机房，可能与公网隔离）。按调研过的主流项目、OpenBao 文档与 OWASP，走向如下，都不用改服务代码：

| 方面 | dev（本设计） | 正式环境：公有云 | 正式环境：本地化部署 |
|---|---|---|---|
| 密钥库 | OpenBao 单节点 | OpenBao 集群，Raft 或 PostgreSQL 高可用；Vault 文档给的生产基线是 5 个节点 | 同左 |
| 解封 | static 封印，密钥在 NAS 的文件里 | 用所在云的 KMS（OpenBao 支持 AWS、Azure、GCP、OCI、阿里云） | 用机房的 HSM（PKCS#11，开源版可用）。没有 HSM 时只能二选一：多人各持一份解封密钥，重启后人工解封；或像 dev 一样用 static 封印，代价同 dev |
| 根 CA | 离线保存两份 | 离线，或放进 HSM | 同左 |
| 工作负载身份 | 身份来源直接找 OpenBao 签发 | 服务进容器后加 SPIRE，OpenBao 作它的上游 CA（SPIRE 的 Vault 上游插件写明兼容 OpenBao），只换身份来源一层 | 同左；SPIRE 的节点证明有 5 种不依赖公有云：`join_token`、`x509pop`、`tpm_devid`、`k8s_psat`、`sshpop` |
| 镜像与插件 | 从公网拉取 | 从公网或云上的镜像仓库拉取 | 放进内网镜像仓库。2.7.0 起云 KMS 与 PKCS#11 封印是外部插件，可写 OCI 镜像自动下载，也可把插件文件放进插件目录；不能上网时用后一种（文档没写离线做法，这是推断） |
| 时间 | 本机时钟 | 云上的时间服务 | 内网 NTP；证书有效期靠时钟判断 |
| 信任域 | `github-dev` | 每个环境一个 | 每个部署一个信任域、一套根，彼此不互信 |
| 备份与审计 | 每日导出到 Mac 的外置盘；文件审计 | 快照异地保存；审计日志集中保存、防篡改（OWASP） | 同左，异地指机房以外的介质 |

每个环境要放什么：

| 东西 | 放在哪里 | 是不是机密 | 怎么到位 |
|---|---|---|---|
| 中间 CA 私钥、第三期的签名钥 | 只在 OpenBao 里，不出库 | 是 | 在库内生成 |
| 根私钥 | 离线介质或 HSM | 是 | 部署时做一次密钥仪式 |
| 封印密钥或解封份额 | HSM、云 KMS，或按封印方式由持有人保管 | 是 | 部署时一次 |
| 信任包（根证书） | 每个服务的私有目录 | 不是 | 随部署分发 |
| 每个服务自己的私钥与证书 | 服务本机 | 是 | 服务自己生成，24 小时自动换，不用人放 |
| 服务的初始凭据 | 见下 | 是 | 见下 |

- 服务的初始凭据就是业界说的“第一个秘密”。有三种交付方式：
  - 平台证明身份，什么都不用放：服务跑在 Kubernetes 上时，OpenBao 的 Kubernetes 认证凭 Pod 自带的服务账号令牌登录，由 OpenBao 向 Kubernetes 核对；或者由 SPIRE 证明节点与工作负载。
  - 发布流水线交付：Vault 官方推荐的 AppRole 做法是由可信的编排方取一个响应包裹的 `secret_id` 转交，应用自己拆开。包裹令牌只能拆一次、有时效，被人抢先拆开时应用会拆不开、能发现异常；`role_id` 走另一条渠道。
  - 人工交付：只用于 dev，即本设计的长期 AppRole 凭据。
- 所以正式环境与本地化部署都不需要给每个服务手工放密钥：机密只在 OpenBao 和离线介质里，服务的私钥自己生成，初始凭据由平台或流水线解决。
- 另一条路：正式环境只在一家公有云上、又不想自己运维密钥库时，用那家的托管服务，例如 AWS KMS 加 AWS Private CA，或 Google Cloud KMS 加 Certificate Authority Service。SPIRE 与 cert-manager 都能对接这两家的私有 CA。代价是绑定那家云，本地化部署用不了，身份来源还要为它另写一个实现。
- 需要厂商支持或合规认证时，可以换成 Vault 企业版：接口相同；PKCS#11 封印、封印高可用这些功能，在 Vault 里只有企业版才有。

## 测试

第一期：

1. 身份来源：
   - 到 2/3 寿命（加抖动）续期；每次续期后私钥都是新的，证书的 SAN 不变；
   - 续期失败按分钟重试并告警；
   - 原子替换文件；
   - 新证书不是恰好一个 URI SAN、或身份不符时不用它，并告警；
   - 证书过期：dev 用 AppRole 凭据取到新证书；没有凭据时启动失败；
   - 身份被停用后续期失败并告警。
   单元测试用测试替身；另用 Testcontainers 起真实的 OpenBao 跑登录与签发，做法同现有的 Keycloak 端到端测试（本机没有 Docker 时只在 CI 跑）。
2. 证书提供器：三种模式下返回的策略；模式不是 `off` 时绝不返回空。
3. 真实 Triple 加 TLS 的集成测试：
   - 调用方 A 的调用，提供方看到的身份是 A；换成 B 就是 B；并发时不串。
   - 明文客户端：`permissive` 下能调通并被记为“本该拒绝”，`strict` 下被拒，提供方的业务方法没有被调到。
   - 证书身份不在白名单：`strict` 下被拒。
   - 另一个根签发的证书：握手失败。
   - 服务端证书的身份不是策略表里的 `provider`：消费方不发请求，提供方调用次数为 0。
   - 策略表里没有的接口：两个方向都拒绝。
   - 框架自带接口在严格模式下可用，应用级服务发现正常。
   - 提供方与消费方各自换证书后，新连接用上新证书，服务不重启；已建立的连接与进行中的请求不受影响（慢请求在途时换证书，慢请求照常完成，其余调用不等待）。
   - 白名单改动不重启即生效。
4. 启动检查：证书缺失、过期且取不到新证书、身份不符、私钥不匹配，各自启动失败并给出原因。
5. 四处补丁的守护测试，见第一期第 5 节。
6. 统一重试、灰度路由在 TLS 下的现有用例照常通过。
7. 本机运行验证：`strict` 下全链路 36 项通过；用明文客户端直连各服务的 Dubbo 端口被拒；跨过一次证书续期后照常通过。
8. 签发控制，对 NAS 上的 OpenBao 实跑一次，记进运行验证：
   - Spring Vault 的证书认证、AppRole 登录与 `sign` 都能用；
   - 用 A 的令牌签 B 的角色被拒；CSR 里带别的服务的 URI SAN、CN 或 DNS SAN 被拒；
   - 过期证书做证书认证被拒；
   - 停用某个身份的证书认证与 AppRole 后，它续不上；
   - OpenBao 重启后自动解封，续期照常；
   - 名字约束：JDK 校验带约束的证书链通过；单标签 URI 约束的实测结论记下来。

第二期：

1. 各服务 HTTP 端口：
   - `permissive` 下不带客户端证书能调通，记为“本该拒绝”；`strict` 下不带客户端证书被拒；
   - 身份不在白名单，`strict` 下被拒；
   - 证书更换后不重启：服务端由证书包重载，出站客户端由动态密钥管理器，新连接都用上新证书。
2. 内部 HTTP 客户端：
   - 带灰度授权时只选 `<服务>-canary-<标签>` 的实例，选不到就失败、不回落；
   - 对端证书身份不是目标服务时不发请求。
3. 网关、ai → ai-agent（直连）、rag → 引擎、Prometheus 各条链路在 `strict` 下打通。
4. 全链路验证脚本改用开发工具身份后通过。

第三期：

1. 令牌端点：
   - 访问令牌无效、过期、受众不是该调用方登记的、`sub` 与用户登记的不一致、用户停用、租户不可访问，各自拒绝；
   - 调用方不在白名单、`scope` 超出登记范围，各自拒绝；
   - 没带 `client_id`、`client_id` 与证书的 URI SAN 对不上、没出示证书，各自回 `invalid_client`；
   - 内部发起的请求缺省被拒；
   - 响应与错误格式符合 RFC 8693 与 RFC 6749。
2. 公钥集合的内容；签名钥轮换的各阶段：新钥先发布、再启用、旧钥保留一个令牌寿命后移除。网关剥掉入站请求的 `Txn-Token` 头。
3. 事务令牌验证：签名不对、`typ` 不对、算法不在白名单、`aud` 是别的信任域、过期、缺必需声明，各自拒绝；不认识的 `kid` 触发一次重取。
4. 每个外部请求最多申请一张；没用到不申请；请求结束后不残留。
5. 标了 `required` 的接口不带令牌被拒；附件里的租户与令牌不一致被拒；方法要求的权限码缺失被拒。
6. 提供方线程上的用户上下文：审计字段、数据权限的前后对比，逐个覆盖受影响的查询。
7. `getUserById`：参数租户不等于令牌租户被拒，平台超级管理员放行。ai-memory：请求里的用户、租户与验证过的不一致被拒；审计里同时记下发起方与直接调用方。
8. 响应式流里的调用带得上令牌（ai 调 rag、ai-agent 调 ai-memory）；ai-agent 沿用 ai 带来的事务令牌。
9. 业务上下文缓存的签名：篡改过的 Redis 副本读出时被拒并重新加载。
10. 事务令牌不出现在日志和 Redis 里。
11. 本机运行验证：全链路通过；不带访问令牌直接调令牌端点被拒。

测试用的证书与签名钥在测试运行时生成，不把私钥提交进仓库。

## 已知边界

- dev 里 9 个服务同机同用户，私钥文件彼此可读，服务身份不构成服务之间的隔离。
- 四处过渡补丁依赖 Dubbo 3.3.7 的内部实现。Netty 的默认主机名校验在整个 JVM 里被关掉，靠服务身份核对和守护测试兜住；以后同一个 JVM 里新增直接使用 Netty 的 TLS 客户端时，必须显式打开主机名校验。
- 握手失败在调用方只表现为“没有可用提供方”，排查入口见第一期第 5 节。
- 不设连接最长寿命：模式收紧与消费端换证书都只对新连接生效，已有连接沿用握手时的 TLS 会话（证书有效期只在握手时核对，旧证书过期后照常可用，身份不变），要等断开或重启。主流的 gRPC 与 Envoy 也把连接最长寿命列为可选项，缺省不开。
- 事务令牌是不记名凭据，有效期内（5 分钟）可以被信任域内拿到它的服务重放。草案自己也这样说明。
- Txn-Token 还是草案，本设计与它的 3 处不一致已经列出。
- OpenBao 跑在 NAS 上，单节点：NAS 长时间不可达时，证书续不上，到期后服务之间的调用会失败；第三期起还签不出新的事务令牌。续期从寿命 2/3 开始，留有 8 小时余量，并会告警。
- static 封印（与主流有差距；沿用维护者 18:21 定的“dev 先放在 NAS 上，正式环境再上硬件密钥或云 KMS”）：
  - 官方只建议在已有可信来源（例如外部密钥管理器）时用 static 封印。本环境没有，封印密钥只能放在 NAS 的文件里。
  - 代价：同时拿到 NAS 上的封印密钥和 OpenBao 存储的人，能解开整个库，签出 `github-dev` 下的任意身份，也能用第三期的签名钥。
  - 要补上，得加 HSM 或云 KMS。OpenBao 开源版支持这两种，换的时候改封印配置并做一次迁移。
- dev 留着长期有效的 AppRole 凭据：私有目录被盗时，凭它能为该身份取证，直到维护者作废。退役的身份要作废凭据、停用角色。
- 吊销是被动的：停用之后不再签发，但已签的证书在剩余寿命内仍然有效，最长 24 小时；已建立的连接在证书过期后也照常可用，要立刻切断就重启与它相连的服务。各服务不查 CRL 或 OCSP。
- OpenBao 的角色限不住“必须带 URI SAN、只带一个”，由身份来源和验证方核对；它签发时也不认 URI 名字约束（openbao/openbao#4104）。
- 第二期 NAS 上的 Prometheus 与检索引擎，私钥由 OpenBao 生成后交给 Agent 写盘（`pkiCert` 的做法），OpenBao 不保存；这与 Java 服务在本机生成私钥不同。
- 第三期每签一张令牌都要调一次 OpenBao，多一个网络来回。
- 本地化部署的机房没有 HSM 时，解封只能人工（多人各持一份，重启后要人到场），或者用 static 封印（代价同 dev）。
- HTTP 的宽松模式不收明文，与 Istio 不同，切换时调用方要同时改用 HTTPS（见第二期）。
- 中间件连接仍是明文，不在本设计内。

## 留给实施者

- 类名、包名、配置键的最终写法，指标名，测试的组织方式。
- 策略表放进 `dubbo.yaml` 还是新建一个共享 dataId，按 `NACOS_CONFIG_SPEC.md` 定。
- Dubbo 框架自带接口具体有哪些，严格模式下各需要什么规则。
- 补丁 1 的设置点放在启动流程的哪一步，才能保证早于任何 Netty `SslContext` 的加载。
- `CertProvider` 怎么在 Dubbo 启动之前拿到身份来源；`off` 模式下怎么确保内置实现不接管。
- 补丁 3 重建 `SslContext` 的具体做法。
- OpenBao 的部署细节：镜像版本（取实施时的最新稳定版并锁定摘要）、PostgreSQL 存储的建库与连接参数、static 封印密钥的生成与注入、审计的写法、备份与恢复演练。
- OpenBao 首次启动时它自己的服务器证书怎么引导（那时中间 CA 还没有）；它的 Agent 用什么方式登录、在寿命多少时续签（OpenBao 的页面没写比例，Vault 是 90%）。
- 挂载路径、角色与策略的具体参数：CN 怎么校验、令牌寿命与使用次数。
- 离线根用什么工具（openssl 或 step CLI），根与中间 CA 的有效期；单标签的 URI 名字约束能否写出、JDK 是否校验。
- Spring Vault 的版本跟随项目的 Spring Cloud 版本管理；证书更换后客户端怎么用上新证书（文档没写热重载）。
- 维护者登录 OpenBao 的 OIDC 配置（Keycloak 客户端与管理策略）。
- Transit：`rotate` 是否适用于 `ecdsa-p256`，文档有歧义；不适用就每次轮换新建一把钥，`kid` 用钥名。各版本公钥从哪个接口读、是否要求可导出，实施时实测。
- Spring Boot 文档里没读到、实施时核实的：`server.ssl.client-auth` 与管理端口 SSL 的写法；证书包重载静默期 `spring.ssl.bundle.watch.file.quiet-period` 的取值；信任包文件是否也被监视。
- 签名钥的轮换周期与重叠时长。
- 附件 `txn-token` 的大小与 Triple 头部上限的余量。
- user 校验各种受众的访问令牌时，解码器怎么配：它自己的资源服务器默认只收 `github-api`。
- 第二期 HTTP 策略的键名与粒度。
- 内部 HTTP 客户端用 Spring Cloud LoadBalancer 还是直接用 Nacos 的服务发现接口。
- Nacos 权限按分组收窄的具体写法，以及哪些资源是服务必须写的。

## 主流依据

### 服务身份与通道

| 来源 | 原文要点 | 与本设计的关系 |
|---|---|---|
| [Google BeyondProd](https://docs.cloud.google.com/docs/security/beyondprod) | 服务之间相互认证并加密，身份绑在服务上；后端核对调用方身份 | 通道层认服务身份 |
| [Istio 安全概念](https://istio.io/latest/docs/concepts/security/) | `STRICT` 只收 mTLS，`PERMISSIVE` 兼收明文，用于迁移；授权策略按对端身份写，须先开 mTLS | 三种模式与按身份的白名单 |
| [SPIFFE X.509-SVID](https://github.com/spiffe/spiffe/blob/main/standards/X509-SVID.md)、[SPIFFE 概念](https://spiffe.io/docs/latest/spiffe-about/spiffe-concepts/) | 身份放在证书的 URI SAN 里，恰好一个；能用 X.509 就用 | 身份与证书格式 |
| [SPIRE 支持的系统](https://github.com/spiffe/spire/blob/v1.16.0/doc/supported_operating_systems.md)、[unix 工作负载证明](https://github.com/spiffe/spire/blob/v1.16.0/doc/plugin_agent_workloadattestor_unix.md) | 官方支持 Linux 与 Windows，macOS 仅开发用；选择器是用户、组、可执行文件路径与摘要 | 现在不用 SPIRE 的原因 |
| [step-ca 续期](https://smallstep.com/docs/step-ca/renewal/)、[`step ca renew`](https://smallstep.com/docs/step-cli/reference/ca/renew/) | 默认 24 小时证书；守护进程在寿命 2/3 前续期，加寿命 1/20 以内的随机抖动，CA 不可达时每分钟重试；默认用当前证书做 mTLS；短时效证书带来定期换钥与被动吊销 | 续期时机与重试 |
| step-ca 源码 v0.30.2：[`api/renew.go`](https://github.com/smallstep/certificates/blob/v0.30.2/api/renew.go)、[`api/rekey.go`](https://github.com/smallstep/certificates/blob/v0.30.2/api/rekey.go)、[`authority/tls.go`](https://github.com/smallstep/certificates/blob/v0.30.2/authority/tls.go) | `/renew` 用 TLS 对端证书或续期令牌认证，沿用旧公钥；`/rekey` 只走 mTLS，提交新密钥的 CSR；续期原样复制旧证书的 SAN，只复检中间 CA 的名字约束，不复检签发策略 | 签发方比较（未选） |
| [step-ca 配置](https://smallstep.com/docs/step-ca/configuration/)、[`DefaultAuthorizeRenew`](https://github.com/smallstep/certificates/blob/v0.30.2/authority/provisioner/controller.go)（v0.30.2） | “过期后续期”是签发配置级开关，缺省关闭，配置页标为有安全风险；打开后过期多久都能续，直到被吊销；续期页建议只用于间歇联网的设备、尽量缩小范围 | 签发方比较（未选） |
| [step-ca 吊销](https://smallstep.com/docs/step-ca/revocation/) | 缺省被动吊销：吊销后续期被拒，证书在剩余有效期内仍有效；被动吊销适合内部 PKI | 签发方比较（未选） |
| [签发配置](https://smallstep.com/docs/step-ca/provisioners/)、[`step ca token`](https://smallstep.com/docs/step-cli/reference/ca/token/)、[签发校验](https://github.com/smallstep/certificates/blob/master/authority/provisioner/sign_options.go)与[续期令牌](https://github.com/smallstep/certificates/blob/master/authority/authorize.go)源码（master） | JWK 一次性令牌里的 `sans` 是被授权的 SAN，CSR 必须与之一一对应，可用 `cnf` 把令牌绑到密钥；续期令牌头部带证书链、由证书私钥签名、`sub` 等于 CN、一次性 | 签发方比较（未选） |
| [step-ca 签发策略](https://smallstep.com/docs/step-ca/policies/) | URI 规则只按域名标签匹配，scheme 与路径不参与 | 签发方比较（未选） |
| [step-ca 生产部署](https://smallstep.com/docs/step-ca/certificate-authority-server-production/) | 根钥离线、至少两份放在不同位置；中间钥建议放在线 HSM 或云 KMS；缺省的 Badger 数据库不支持多实例 | 根离线、至少两份；签发方比较 |
| [模板](https://smallstep.com/docs/step-ca/templates/)、[step-ca 发布](https://github.com/smallstep/certificates/releases/tag/v0.30.2) | 模板可写 URI SAN；macOS 与 Linux 都有官方包与镜像 | 签发方比较（未选） |
| [java-spiffe](https://github.com/spiffe/java-spiffe/blob/v0.9.0/java-spiffe-provider/README.md) | 证书由 Workload API 推送更新，握手时取当前证书 | 以后接 SPIRE 时的身份来源；出站客户端每次握手取当前证书的做法 |
| [Spring Boot SSL](https://docs.spring.io/spring-boot/reference/features/ssl.html)、[`SslBundles`](https://docs.spring.io/spring-boot/api/java/org/springframework/boot/ssl/SslBundles.html)、[HTTP 客户端](https://docs.spring.io/spring-boot/4.0/reference/io/rest-client.html)、[Web 服务器](https://docs.spring.io/spring-boot/4.0/how-to/webserver.html) | PEM 证书包可开 `reload-on-update`，文档列出的热重载组件只有 Tomcat 与 Netty 服务端；讲客户端用证书包的页面没提重载；用属性不能同时配 HTTP 与 HTTPS 两个连接器 | 服务端热重载；出站客户端用动态密钥管理器；HTTP 宽松模式的取舍 |
| [OWASP 微服务安全备忘单](https://cheatsheetseries.owasp.org/cheatsheets/Microservices_Security_Cheat_Sheet.html) | 服务间认证有 mTLS 与令牌两种既有模式，难点是密钥发放、引导信任、吊销和轮换；服务级授权：“Each service must enforce access to its protected operations, including internal calls.”；网关检查只是补充；校验无法完成时应拒绝 | 白名单；提供方按方法授权；失败即拒绝 |
| [apache/dubbo#16640](https://github.com/apache/dubbo/pull/16640)、[`docs/tcp-tls-rotation.md`](https://github.com/apache/dubbo/blob/3.3/docs/tcp-tls-rotation.md)（3.3 分支） | 新接受或新建的连接用最新的有效证书上下文，已建立的连接保留原 TLS 会话；自定义 `CertProvider` 自己取证书；11-29 合入，未发版 | 补丁 3 只对新连接生效；删除条件 |
| [gRPC Java `AdvancedTlsX509KeyManager`](https://grpc.github.io/grpc-java/javadoc/io/grpc/util/AdvancedTlsX509KeyManager.html) | 证书按代更新，握手时取当前一代；上一代只保留到进行中的握手完成 | 换证书作用于之后的握手，不动已建立的连接 |
| [Dubbo 安全概览](https://dubbo.apache.org/en/overview/what/core-features/security/) | 通道认证给出服务身份，请求认证给出终端用户，后者以前者为前提；鉴权只支持配合 Istio | 两层的划分与先后；白名单需自写 |
| [apache/dubbo#16589](https://github.com/apache/dubbo/issues/16589)、[#16590](https://github.com/apache/dubbo/pull/16590)、[#16618](https://github.com/apache/dubbo/pull/16618) | 握手缺陷已修于 3.3 分支；原生 xDS mTLS 与按身份授权已合入；都未发版 | 过渡补丁与删除条件 |
| [gRPC 认证指南](https://grpc.io/docs/guides/auth/) | 通道凭证加每次调用的凭证；多数实现拒绝在不加密的通道上发送凭证 | 令牌只在 TLS 上发送 |
| [Istio 协议选择](https://istio.io/latest/docs/ops/configuration/traffic-management/protocol-selection/)、[CNCF：gRPC](https://www.cncf.io/projects/grpc/) | Istio 明确支持 HTTP、gRPC、TCP 等，未提 Dubbo；gRPC 是 CNCF 项目 | “为什么保留 Dubbo”一节的取舍 |

### 签发方与密钥库

| 来源 | 原文要点 | 与本设计的关系 |
|---|---|---|
| [Consul 证书](https://developer.hashicorp.com/consul/docs/secure-mesh/certificate)与其 [Vault 页](https://developer.hashicorp.com/consul/docs/secure-mesh/certificate/vault)、SPIRE v1.16.0 的[服务端文档](https://github.com/spiffe/spire/blob/v1.16.0/doc/spire_server.md)与 [`upstreamauthority.go`](https://github.com/spiffe/spire/blob/v1.16.0/pkg/server/catalog/upstreamauthority.go)、[cert-manager 签发器](https://cert-manager.io/docs/configuration/issuers/)、[Istio 插入 CA 证书](https://istio.io/latest/docs/tasks/security/cert-management/plugin-ca-cert/)、Linkerd 的[生成证书](https://linkerd.io/2/tasks/generate-certificates/)与[自动轮换](https://linkerd.io/2/tasks/automatically-rotating-control-plane-tls-credentials/) | Consul、SPIRE、cert-manager 原生对接 Vault；Istio、Linkerd 的文档举 Vault 作生产级或外部 CA；step-ca 只有 cert-manager 的一个外部签发器；根 CA 离线或放在集群外，在线组件只持有中间 CA；SPIRE 与 cert-manager 也能对接 AWS、Google 的托管私有 CA | 用 Vault 这一套接口；根离线；正式环境的另一条路 |
| SPIRE v1.16.0 的 [Vault 上游插件](https://github.com/spiffe/spire/blob/v1.16.0/doc/plugin_server_upstreamauthority_vault.md)与 [`hashicorp_vault` 密钥管理插件](https://github.com/spiffe/spire/blob/v1.16.0/doc/plugin_server_keymanager_hashicorp_vault.md) | 上游插件经 PKI 引擎签中间 CA；密钥管理插件把签名钥放在 Transit；两者都写明兼容 OpenBao | 以后接 SPIRE 时沿用 OpenBao；第三期签名钥放 Transit |
| [Istio 安全概念](https://istio.io/latest/docs/concepts/security/)、[Linkerd 自动 mTLS](https://linkerd.io/2/features/automatic-mtls/) | 工作负载一侧生成私钥和 CSR，只把 CSR 发给 CA | 身份来源本地生成密钥，用 `sign` 不用 `issue` |
| [OWASP 机密管理备忘单](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)、[OWASP 密钥管理备忘单](https://cheatsheetseries.owasp.org/cheatsheets/Key_Management_Cheat_Sheet.html) | 集中管理、最小权限、审计、自动轮换，点名 Vault 等产品；密钥放 HSM 或隔离的加密服务；CA 签名私钥泄露就能伪造证书和 CRL | 用密钥库；开审计；每个身份最小权限 |
| [Vault 许可证](https://github.com/hashicorp/vault/blob/main/LICENSE)、[hashicorp/vault#22290](https://github.com/hashicorp/vault/pull/22290)、[v1.15.0](https://github.com/hashicorp/vault/releases/tag/v1.15.0)；[openbao/openbao#282](https://github.com/openbao/openbao/issues/282)、[openbao.org](https://openbao.org/)；[CNCF 项目](https://www.cncf.io/projects/) | Vault 自 1.15.0 起用 BUSL 1.1；OpenBao 用 MPL-2.0，在改许可证之前分叉，是 OpenSSF 的沙箱项目；三者都不是 CNCF 项目 | 选 OpenBao 的理由之一 |
| Vault 的 [PKI 接口](https://developer.hashicorp.com/vault/api-docs/secret/pki)、[注意事项](https://developer.hashicorp.com/vault/docs/secrets/pki/considerations)、[`path_roles.go`](https://github.com/hashicorp/vault/blob/main/builtin/logical/pki/path_roles.go)；OpenBao 的 [PKI 接口](https://openbao.org/docs/api/secret/pki/)、[注意事项](https://openbao.org/docs/secrets/pki/considerations/) | `internal` 生成的私钥取不回；`sign` 收 CSR、不返回私钥，`issue` 在服务端生成私钥；`allowed_uri_sans` 可设确定值，没有限制个数或要求必须出现的字段；`ttl` 不超过 `max_ttl`；一个挂载可有多个签发者；社区版有 CRL、OCSP 与自动清理 | 每个身份一个角色；只交 CSR；身份来源核对 URI SAN；中间 CA 换发时新旧并存 |
| [hashicorp/vault#29245](https://github.com/hashicorp/vault/pull/29245)、[#31627](https://github.com/hashicorp/vault/issues/31627)、[openbao/openbao#4104](https://github.com/openbao/openbao/issues/4104) | Vault 1.19 起签中间 CA 时可加 URI 等名字约束，URI 约束只写主机名；OpenBao 只认 DNS 约束，URI 约束被忽略（未关闭） | 名字约束由离线根加，作纵深防御 |
| Vault 的[封印](https://developer.hashicorp.com/vault/docs/concepts/seal)、[PKCS#11](https://developer.hashicorp.com/vault/docs/configuration/seal/pkcs11)、[transit 封印](https://developer.hashicorp.com/vault/docs/configuration/seal/transit)；OpenBao 的[封印](https://openbao.org/docs/concepts/seal/)、[static 封印](https://openbao.org/docs/configuration/seal/static/)、[2.4.0](https://openbao.org/community/release-notes/2-4-0/) 与 [2.7.0](https://openbao.org/community/release-notes/2-7-0/) 发布说明 | 重启后都处于封存状态；Vault 的 PKCS#11 要企业版，transit 封印各版本都有；OpenBao 2.4.0 起有 static 封印，32 字节密钥经文件或环境变量给出，官方只建议在已有可信来源时用；PKCS#11 开源可用，2.7.0 起与云 KMS 改为插件 | static 封印及其差距；选 OpenBao |
| Vault 的[存储](https://developer.hashicorp.com/vault/docs/configuration/storage)与[集成存储](https://developer.hashicorp.com/vault/docs/internals/integrated-storage)；OpenBao 的[存储](https://openbao.org/docs/configuration/storage/)、[集成存储](https://openbao.org/docs/internals/integrated-storage/)与[架构](https://openbao.org/docs/internals/architecture/) | Vault 推荐集成存储，强烈不建议单节点用于生产；OpenBao 的 Raft 与 PostgreSQL 都可用于生产，新用户推荐 PostgreSQL，2.7.0 删了文件存储；存储在加密屏障之外、被当作不可信 | 存储用 NAS 上的 PostgreSQL |
| Vault 的[生产加固](https://developer.hashicorp.com/vault/docs/concepts/production-hardening)与 [PGP 加密](https://developer.hashicorp.com/vault/docs/concepts/pgp-gpg-keybase)；OpenBao 的[令牌](https://openbao.org/docs/concepts/tokens/)、[审计](https://openbao.org/docs/audit/)、[JWT/OIDC 认证](https://openbao.org/docs/auth/jwt/) | 初始 root token 只用于初始设置，之后吊销；份额可按持有人用 PGP 加密；有文件审计，敏感值记为加盐哈希；支持 OIDC 浏览器登录 | 初始化、审计与维护者登录 |
| Vault 的[证书认证](https://developer.hashicorp.com/vault/docs/auth/cert)与 [`path_login.go`](https://github.com/hashicorp/vault/blob/main/builtin/credential/cert/path_login.go)；OpenBao 的[证书认证接口](https://openbao.org/docs/api/auth/cert/)与 [#1687](https://github.com/openbao/openbao/issues/1687)；AppRole 接口（[Vault](https://developer.hashicorp.com/vault/api-docs/auth/approle)、[OpenBao](https://openbao.org/docs/api/auth/approle/)） | 证书认证要客户端证书带 ClientAuth 用途，可按 URI SAN 限定，身份取 CN，校验用 `x509.Verify`、不另设时间；没有 CN 的证书在 OpenBao 登录不了；AppRole 的 `secret_id` 可限时效与次数 | 日常续期走证书认证；首次登记与过期后走 AppRole；CN 取服务名 |
| Agent 模板（[Vault](https://developer.hashicorp.com/vault/docs/agent-and-proxy/agent/template)、[OpenBao](https://openbao.org/docs/agent-and-proxy/agent/template/)）、证书自动认证（[Vault](https://developer.hashicorp.com/vault/docs/agent-and-proxy/autoauth/methods/cert)、[OpenBao](https://openbao.org/docs/agent-and-proxy/autoauth/methods/cert/)） | `pkiCert` 在证书缺失或快到期时重取，Vault 在寿命的 90%；内容变了才执行命令；证书自动认证每次登录前重读证书文件 | OpenBao 自己的证书；第二期 NAS 上的两个进程 |
| Spring Vault 的 [4.1.2 发布](https://github.com/spring-projects/spring-vault/releases/tag/4.1.2)、[`VaultPkiOperations`](https://docs.spring.io/spring-vault/reference/api/java/org/springframework/vault/core/VaultPkiOperations.html)、[认证](https://docs.spring.io/spring-vault/reference/vault/authentication.html)、[`LifecycleAwareSessionManager`](https://docs.spring.io/spring-vault/reference/api/java/org/springframework/vault/authentication/LifecycleAwareSessionManager.html)、[`CertificateContainer`](https://docs.spring.io/spring-vault/reference/api/java/org/springframework/vault/core/certificate/CertificateContainer.html) | 4.1.2 用 Spring Framework 7.0.11；有 `signCertificateRequest`，支持 URI SAN；支持证书认证与 AppRole；令牌到期前续期，被拒就重新登录；4.1 起有自动轮换证书的容器 | 身份来源与第三期的客户端 |
| [OpenBao Kubernetes 认证](https://openbao.org/docs/auth/kubernetes/)、[响应包裹](https://openbao.org/docs/concepts/response-wrapping/)、[Vault AppRole 推荐做法](https://developer.hashicorp.com/vault/docs/auth/approle/approle-pattern) | Kubernetes 认证凭服务账号令牌登录，OpenBao 经 TokenReview 核对；响应包裹令牌只能拆一次、有独立时效，被抢先拆开时原接收方拆不开；AppRole 推荐由可信的编排方转交包裹过的 `secret_id`，`role_id` 走另一条渠道 | 服务的初始凭据 |
| SPIRE v1.16.0 [服务端文档](https://github.com/spiffe/spire/blob/v1.16.0/doc/spire_server.md)里的节点证明插件 | 共 9 种；`aws_iid`、`azure_imds`、`azure_msi`、`gcp_iit` 依赖公有云，`join_token`、`x509pop`、`tpm_devid`、`k8s_psat`、`sshpop` 不依赖 | 本地化部署接 SPIRE |
| [OpenBao 插件](https://openbao.org/docs/plugins/)、[插件安装](https://openbao.org/docs/plugins/plugin-installation/) | 外部插件放进插件目录，或写 OCI 镜像自动下载；封印插件只能在配置里声明式注册；文档没写离线做法 | 本地化部署的封印插件 |
| Transit 接口（[Vault](https://developer.hashicorp.com/vault/api-docs/secret/transit)、[OpenBao](https://openbao.org/docs/api/secret/transit/)）与 [`path_keys.go`](https://github.com/hashicorp/vault/blob/main/builtin/logical/transit/path_keys.go) | 支持 `ecdsa-p256`；`marshaling_algorithm=jws` 输出 JWS 用的签名；可指定 `key_version`；Vault 读取密钥时各版本带公钥；`exportable` 缺省关闭、开了关不掉；`rotate` 是否适用于签名钥，文档有歧义 | 第三期签名钥 |

### 用户上下文

| 来源 | 原文要点 | 与本设计的关系 |
|---|---|---|
| [Transaction Tokens 草案 -11](https://www.ietf.org/archive/id/draft-ietf-oauth-transaction-tokens-11.txt) | 用 RFC 8693 向令牌服务申请，表单编码；`typ` 为 `txntoken+jwt`；必需声明 `iat`、`aud`、`exp`、`txn`、`sub`、`scope`、`req_wl`；`aud` 是信任域；分钟级有效期，只用于一次外部或内部调用；接收方验签并原样下传；不是认证凭据；申请方与令牌服务须双向认证；不得内嵌外部访问令牌；完整令牌不得写日志 | 令牌格式、申请、验证与每个请求一张；不一致之处已列出 |
| [Google BeyondProd](https://docs.cloud.google.com/docs/security/beyondprod) | 终端用户上下文票据由中心服务签发、防篡改、可转发，每个中间服务都校验 | 集中签发、每跳验证 |
| [OWASP 身份传播模式备忘单](https://cheatsheetseries.owasp.org/cheatsheets/Identity_Propagation_Patterns_Cheat_Sheet.html) | 用户上下文要以下游能验证的形式传递；内部断言要限定接收方和寿命 | `aud` 限定信任域、5 分钟有效期 |
| [OWASP 微服务安全备忘单](https://cheatsheetseries.owasp.org/cheatsheets/Microservices_Security_Cheat_Sheet.html) | 用户上下文以各服务可验证的形式下传，调用方服务另行认证；令牌校验不能取代服务级授权；本地验签看不到到期前的吊销，除非令牌寿命短 | 每跳验证；事务令牌 5 分钟 |
| [RFC 8693](https://www.rfc-editor.org/rfc/rfc8693.html) | §2.1 请求参数；§2.2.1 成功响应必需 `access_token`、`issued_token_type`、`token_type`，推荐 `expires_in`，签发物不是访问令牌时 `token_type` 为 `N_A`；§2.2.2 错误用 `invalid_request`、`invalid_target`，格式按 RFC 6749 §5.2 | 令牌端点 |
| [RFC 8705](https://www.rfc-editor.org/rfc/rfc8705.html) | §2：令牌端点的连接必须双向认证，每个请求带 `client_id`，证书缺失或不匹配回 `invalid_client`；§2.1：`tls_client_auth` 依赖验证过的证书链，每个客户端只登记一个名字，可用 `tls_client_auth_san_uri` | 令牌端点认调用方 |
| [RFC 7517](https://www.rfc-editor.org/rfc/rfc7517.html) | §4.5 `kid` 用于在公钥集合里选钥，主要用于换钥；§5 公钥集合必须有 `keys` | 公钥发布 |
| [RFC 7518](https://www.rfc-editor.org/rfc/rfc7518.html) | ES256 是 P-256 配 SHA-256；§3.4 签名是 64 字节的 R‖S；§6.2 EC 公钥须有 `kty`、`crv`、`x`、`y` | 签名钥与公钥字段 |
| [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html) | 元数据要求签发方是 https 地址，元数据地址由它推出 | 不采用的原因：本环境没有内部 DNS |
| RFC 9700 §4.9.3 | 不得明文传输访问令牌 | 第三期以前两期严格模式为前提 |
| [RFC 8725 §3.11](https://www.rfc-editor.org/rfc/rfc8725) | 新的 JWT 用显式类型 | 验证 `typ`，设算法白名单 |
| [OIDC Core §10.1.1](https://openid.net/specs/openid-connect-core-1_0.html) | 用 `kid` 轮换签名钥，验证方遇到不认识的 `kid` 重取公钥集合 | 签名钥轮换 |
| [Keycloak 令牌交换](https://www.keycloak.org/securing-apps/token-exchange) | 标准令牌交换限同域内部、只能收窄受众 | 不用 Keycloak 签发事务令牌的原因 |

没读到原文、不作依据的，列在“留给实施者”里。

## 修订记录

初稿（2026-12-01 下午）之后改了五轮。

第一轮：维护者 16:50 要求“不要简化”，初稿里偏离主流的地方改为：

| 初稿 | 改为 |
|---|---|
| 证书 90 天、离线脚本签发、靠重启更换 | step-ca 签发 24 小时证书，进程内自动续期，两端不重启热换 |
| 事务令牌经 Dubbo 申请 | 照草案走 HTTP 令牌端点，mTLS 客户端认证 |
| 事务令牌按用户复用 5 分钟 | 每个外部请求最多一张，按需申请 |
| 公钥经 Dubbo 方法发布，手工换钥 | RFC 8414 元数据加 RFC 7517 公钥集合，签名钥自动轮换（元数据在第二轮去掉） |
| 提供方只拿用户 ID，不做授权 | 提供方建立完整的用户上下文，按方法授权 |
| 白名单与模式要重启才生效 | 白名单立即生效；模式变化对新连接生效 |
| 只管 Dubbo | 内部 HTTP 一起做 mTLS（第二期） |
| 业务上下文缓存不防篡改 | 缓存存 user 签名后的形式，读出时验签 |

同一轮里，维护者 17:17 要求不要大规模改 Dubbo：对 Dubbo 的定制压到最少，只用公共扩展点和 Dubbo 自己的配置键；补丁集中、带删除条件和守护测试；不改现有 Dubbo 过滤器；不做连接最长寿命。

第二轮：构建者检查提出的问题，我定为：

| 问题 | 定为 |
|---|---|
| ai-memory 的 `caller` 必须等于直接调用方，ai-agent 转调时会被拒 | 发起方取令牌的 `req_wl`，直接调用方取 mTLS 身份，两个都记 |
| 私有目录、step-ca 地址、信任包指纹每台机器不同，怎么给 | 按工作区现有的服务环境变量机制 |
| ai → ai-agent 经网关的浏览器入口 | 改用内部 HTTP 客户端直连（服务发现、按灰度选实例、不回落）；网关剥掉入站的 `Txn-Token` |
| 令牌服务发布 RFC 8414 元数据 | 不发布（本环境没有内部 DNS），公钥集合经服务发现取得 |
| 策略完整性只写“服务账号只读，实施时核实” | 安全策略单独分组，服务账号写权限收窄，现有写入逐项回归 |

第三轮：逐条读原文核对后改正：

| 原写法 | 改为 | 依据 |
|---|---|---|
| “过期后续期”有上限，超过就重新登记 | 没有上限；只在单独的 dev 签发配置上打开，正式环境关闭；退役身份必须吊销 | step-ca 配置页、续期页、`DefaultAuthorizeRenew` |
| 签发策略把 URI SAN 限定为 `spiffe://github-dev/<服务名>` | 策略只能限到信任域；改由一次性令牌精确限定 SAN，续期沿用旧 SAN，中间 CA 名字约束兜底 | step-ca 策略页、`step ca token`、`authority/tls.go` |
| 续期调 step-ca 的续期接口，做法同 `step ca renew` | 每次续期都换新密钥（`/rekey`），普通续期沿用旧公钥；过期证书先用续期令牌做普通续期，再换钥 | `api/renew.go`、`api/rekey.go`、`authority/authorize.go` |
| 寿命 2/3 时续期 | 加寿命 1/20 以内的随机抖动 | `step ca renew` |
| 出站 HTTP 客户端用证书包 | 用身份来源的动态密钥管理器，每次握手取当前证书 | Spring Boot 只写明 Tomcat 与 Netty 服务端热重载 |
| HTTP 照第一期的三种模式 | HTTP 的宽松模式不收明文，切换时调用方同时改用 HTTPS | Spring Boot 一个连接器一种协议 |
| 令牌端点只写 `tls_client_auth` | 每个请求带 `client_id`，按 `tls_client_auth_san_uri` 登记，对不上回 `invalid_client` | RFC 8705 §2、§2.1 |
| 响应照 RFC 8693 §2.2 | 写明必需字段、`expires_in`、`scope` 与 §2.2.2 的错误码 | RFC 8693 |
| 公钥集合只写格式 | 写明 JWK 字段；ES256 签名是 64 字节 R‖S，用 JOSE 库 | RFC 7517、7518 |
| 根钥离线 | 至少两份放在不同位置；中间钥与 HSM、KMS 的差距列进“已知边界”，维护者定 dev 先加密放 NAS | step-ca 生产部署页 |

第四轮：维护者 21:21 定“直接把密钥放入密钥库”，签发方改为 OpenBao（维护者 12-02 09:07 批准）：

| 原写法 | 改为 | 依据 |
|---|---|---|
| step-ca 作在线 CA | OpenBao，只用与 Vault 相同的接口 | 主流项目的对接；OWASP 两份备忘单；许可与治理 |
| 中间 CA 私钥按密码加密，放在 CA 的卷上 | 在 OpenBao 里生成、不出库；OpenBao 用 static 封印无人值守重启，差距列进“已知边界” | PKI 接口；OpenBao static 封印页 |
| Badger 数据库 | NAS 上已有的 PostgreSQL | OpenBao 存储页；单节点 Raft 两家都不建议 |
| 首次登记用一次性 JWK 令牌 | AppRole：dev 的凭据长期有效，兼作过期后的取证；正式环境只能用一次 | AppRole 接口 |
| 续期调 `/rekey` | 凭当前证书经证书认证登录，把本地新密钥的 CSR 交给 `sign` | 证书认证与 PKI 接口；Istio、Linkerd 在工作负载侧生成私钥 |
| 过期后用续期令牌续上 | 过期证书登录不了，dev 用 AppRole 凭据取新证书 | `path_login.go` |
| 名字约束兜底 | 每次签发都过角色检查；名字约束由离线根加，作纵深防御 | PKI 接口、openbao/openbao#4104 |
| 被动吊销靠拒绝续期 | 停用该身份的两种登录；各服务仍不查 CRL 或 OCSP | PKI 注意事项 |
| Prometheus、检索引擎用 step CLI 守护进程续期 | 用 OpenBao Agent | Agent 模板页 |
| 签名钥存在 user 的库里，主密钥来自环境变量 | 放在 OpenBao 的 Transit 里，私钥不出库 | Transit 接口；SPIRE 的 `hashicorp_vault` 插件；OWASP 密钥管理备忘单 |
| 没写正式环境与本地化部署 | 新增“以后上正式环境与本地化部署”：OpenBao 集群；云 KMS、HSM 或人工解封；根离线或进 HSM；进容器后加 SPIRE；内网镜像、插件与时间；每个环境要放什么；云托管与 Vault 企业版是另两条路 | 维护者 12-02 的提问与要求；OpenBao 封印、存储、插件、Kubernetes 认证与响应包裹页；Vault 集成存储页与 AppRole 推荐做法；SPIRE 节点证明；cert-manager 签发器列表；OWASP |

第五轮：实施与整支复查（12-02）发现的问题，维护者 12-02 选定消费端换证书只对新连接生效：

| 原写法 | 改为 | 依据 |
|---|---|---|
| 补丁 3：重建 `SslContext` 后关掉当前连接让它重连 | 只重建 `SslContext`，之后新建的连接（含断线重连）出示新证书，已建立的连接不动；删除条件改为升到含 #16640 的 Dubbo | 实测：计划写的重建加公开 `reconnect()` 会每秒换一条连接、停不下来；改成“摘下、关完再重连”后，整支复查实测旧连接要等进行中的请求收尾（最长约 10 秒），这段时间新请求没有连接可用，且一次摘下全部连接。上游 #16640（11-29 合入）的做法是只对新连接生效 |
| 统一重试见到“没有可用提供方”就按无提供方失败 | 这次尝试开始时目录正在复查，就仍按未发出重试 | 实测：目录复查恰在抛出与判类之间把提供方放回 |
| 握手失败的排查入口：消费端 `NettyConnectionHandler` 的 TLS 报错 | 消费端 `SslClientTlsHandler` 的 ERROR 加 `NettyConnectionHandler` 的 “Channel error”，提供方 `SslServerTlsHandler` 的 ERROR | Dubbo 3.3.7 源码 |


第六轮：实施 Task 15 第 4 步（12-02 晚）发现的问题，维护者 12-02 选“修成 2.1.4 再验收”：

| 原写法 | 改为 | 依据 |
|---|---|---|
| 消费方建流前取期望过滤器放在调用线程上的期望，取不到就按“没有期望”拒绝 | 取不到时按调用自带的接口名用同一规则求期望（补丁 4）；接口名也读不到才拒绝 | 实测：strict 冷启动后 ai、ai-agent、message 取提供方元数据的调用每分钟各被拒十几次；Dubbo 3.3.7 `MetadataUtils#referProxy` 与 `TripleClientCall#start` 源码 |


第七轮：第一期补审（12-02 晚，全新上下文复查上次整支复查之后的改动），维护者选“全部修”：

| 原写法 | 改为 | 依据 |
|---|---|---|
| 补丁 4：不经过滤器链的调用按调用自带的接口名求期望 | 只认 Dubbo 取元数据的 `MetadataService`、`MetadataServiceV2`，其余按“没有期望”拒绝 | 复查：应用级服务发现时那个接口名取自对端提供的 URL 路径；身份过滤器被配置去掉时，2.1.4 会按它放行 |
| （没写）身份过滤器能被 filter 配置去掉 | 去掉了就在导出或引用前启动失败；`dubbo.yaml` 关掉“注册中心兼作配置中心” | 复查探针：服务账号可写注册分组，一行 `dubbo.provider.filter` 就能关掉白名单；设计要求策略不能让受它约束的服务自己改 |
| （没写）策略推送的绑定 | 策略由快照自己绑定与校验（信任域与服务名要能构成 SPIFFE ID），不注册成 `@ConfigurationProperties` bean；环境后处理器刷新时不再读环境 | 复查：写错的推送在 Spring Cloud 刷新里抛错，全服务群的 Nacos 刷新停下，拒收计数也走不到 |
| 吊销：已签证书最长 24 小时失效 | 补上“已建立的连接不受证书过期影响，要立刻切断就重启与之相连的服务” | 证书只在握手时核对（本设计第五轮的换证书做法同理） |
| Terraform 用专用 AppRole | Terraform 只用维护者的管理登录；OIDC 只放 `openbao-admin` 组 | 复查：那个 AppRole 能改策略与认证方式、能签任意身份，`secret_id` 永不过期，实际是长期管理员凭据；Vault 生产加固要求不留长期管理凭据 |

第八轮：2.1.5 上线复验（12-02 晚，8 个服务升 2.1.5 后经 IDEA 重启）发现守卫拦下了 Dubbo 自己的元数据服务：

| 原写法 | 改为 | 依据 |
|---|---|---|
| 最终 filter 去掉身份过滤器就启动失败（不分服务） | Dubbo 在内部模块导出的 `MetadataService`、`MetadataServiceV2` 除外；业务模块里的同名接口、Dubbo 其他内部服务照常核对 | Dubbo 3.3.7 `InternalServiceConfigBuilder` 在应用的内部模块里建这些服务、固定 `filter=-default`；三个提供方启动时元数据服务被拒（`DefaultApplicationDeployer` ERROR，错误码 5-14），消费方靠本地元数据缓存才没断，缓存未命中就找不到服务 |

第九轮：第一期结项时收掉推迟的 7 条小问题（utils 2.1.7，12-03）：

| 原写法 | 改为 | 依据 |
|---|---|---|
| 建流时取不到连接、握手超时都按握手失败拒绝；握手固定等 3 秒 | 连接未就绪标“未发出”交给统一重试、不记身份判定；握手最多等本次调用剩余时间（封顶 3 秒）；只有 TLS 层报错才按握手失败拒绝 | 还没发请求帧，按 gRFC A6 透明重试（与 `UnprocessedRequestFilter` 同口径）；Netty 4.2 把写 TLS 控制帧失败包成 `SSLException`、原因才是 IO 异常，按原因链区分 |
| （没写）injvm 调用与非 Triple 协议 | injvm 提供方记“放行（本地）”、消费方不求期望；非 Triple 协议族（`tri`、`grpc` 以外）的远程协议两种模式都拒绝，没写协议的引用限定为 `tri,grpc` | 补审：injvm 没有对端证书，严格模式会被当无身份拒绝；非 Triple 协议没有建流核对，核对会被绕过；2.1.7 整体复查：不限定协议的引用会按负载均衡随机选到别的协议的实例（`ProtocolServiceKey` 空协议匹配全部），`grpc` 是 `TripleProtocol` 子类 |
| 换证书先写临时文件再原子改名；启动时只在缺失、过期时用 AppRole | 临时文件刷盘、改名后刷目录；启动时私钥与证书不匹配也用 AppRole | Lucene `IOUtils.fsync`、Kafka `Utils.atomicMoveWithFallback`；两次改名之间崩溃是可自愈的状态 |
| 信任包指纹只在启动时核对 | 运行中改用 AppRole 时也核对重读的信任包 | 信任包是 AppRole 连接唯一的信任锚，不核对就可能把凭据交给换过根证书的一端 |
| 补丁 3 反射调 `initBootstrap` | 刷新前后保住 `channelInitializedPromiseRef` 原引用 | `initBootstrap` 换掉这个字段，与 Dubbo 不拿锁的断线重连并发时那次重连失败 |

## 实测记录

- 实测代码在临时工作树 `任务临时工作区/dubbo-tls-spike/utils`（基于 utils `83ca8f8`），是一次性代码，不合入；实施计划写完后删除。
- 两段可行的写法摘在这里，供实施参考。

提供方读对端身份（在提供方 `Filter` 里）：

```java
InetSocketAddress remote = RpcContext.getServiceContext().getRemoteAddress();
RemotingServer server = PortUnificationExchanger.getServers().get(invoker.getUrl().getAddress());
Channel channel = server.getChannel(remote);                        // 实际类型是包内类 NettyChannel
Method getNioChannel = channel.getClass().getMethod("getNioChannel");
getNioChannel.setAccessible(true);
SSLSession session = ((io.netty.channel.Channel) getNioChannel.invoke(channel))
        .attr(AttributeKey.<SSLSession>valueOf(Constants.SSL_SESSION_KEY)).get();
// session 为空是明文连接；getPeerCertificates() 在对端没出示证书时抛 SSLPeerUnverifiedException
```

消费方核对服务端身份（`ClientStreamFactory`，`@Activate(order = -200)`，排在 Dubbo 自带的工厂之前）：

```java
SslHandler ssl = client.getChannel(true).pipeline().get(SslHandler.class);   // 消费端的通道属性 ssl-session 始终为空
if (ssl == null) throw new SecurityException("plaintext");
if (!ssl.handshakeFuture().awaitUninterruptibly(3, SECONDS) || !ssl.handshakeFuture().isSuccess()) throw new SecurityException("handshake");
// 取 ssl.engine().getSession().getPeerCertificates() 的 URI SAN 与期望身份比对，不符就抛异常；相符返回 null，交给默认工厂
```

- 消费端更换证书：实测里反射调用 `NettyConnectionClient#initBootstrap()` 后再断开连接，重连就用上了新证书。只重建引用不够：同一地址的所有引用共用一个连接客户端。
- 实测里没有覆盖的：
  - 经 Spring Boot 与 Nacos 注册发现的真实启动方式；
  - 流式与异步调用；
  - RSA 或加密私钥、中间 CA、吊销；
  - 长连接期间证书过期；
  - 每条连接重建 `SslContext` 的开销。

- 2026-12-02 实施 Task 15 第 4 步：strict 冷启动后全链路通过，但 ai、ai-agent、message 每分钟各记十几次消费方“没有期望”的拒绝（`fleet_rpc_identity_decisions{reason="no_expectation",service="unknown"}`），原因是 Dubbo 取提供方元数据的引用没有过滤器链；permissive 冷启动时各消费方都命中本地元数据缓存，没有暴露。utils 2.1.4 修好后，清掉 ai 的元数据缓存再起，它经 RPC 取元数据（`MetadataServiceV2`）被放行、缓存重新生成，全链路与反向用例照常通过。
