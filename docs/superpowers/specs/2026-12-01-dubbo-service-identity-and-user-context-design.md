# 服务间调用的服务身份与用户上下文校验（设计）

- 日期：2026-12-01（新加坡时间）
- 状态：维护者 2026-12-01 18:21 批准
- 规模：项目级，分三期实施，每期一份实施计划：
  - 第一期：服务身份与 Dubbo mTLS。
  - 第二期：内部 HTTP mTLS。
  - 第三期：用户上下文令牌。
- 已定：
  - 维护者 14:34 选方案 A：通道用 mTLS 认服务身份，用户上下文用集中签发的短时效签名令牌。理由是最符合国际主流做法。
  - 维护者当日下午选“现在做 mTLS，带过渡补丁”，不等 Dubbo 3.3.8。
  - 维护者 16:50 定“不要简化，以国际主流方案完成”。初稿里偏离主流的地方都已改掉，见“修订记录”。
  - 维护者 17:14 指出不用 Dubbo 时灰度路由要重做，17:17 定“不要大规模改 Dubbo，否则以后 Dubbo 原生支持了升级麻烦”。所以保留 Dubbo，对它的定制只做薄适配，见“设计原则”。
  - 维护者 18:21 定中间 CA 私钥：dev 先按密码加密放在 NAS 上，正式环境再上硬件密钥或云 KMS。与主流的差距见“已知边界”。
- 前情：utils 2.1.2 的设计与 `utils/docs/ai-coding/AUTH_SPEC.md` 都写明“Dubbo 调用的服务身份与用户上下文校验另起设计”，就是这一份。
- 依据：多轮只读调研与一次实测，原文都读过或实跑过，见文末“主流依据”与“实测记录”。NIST SP 800-207、800-204A/B 与 Netflix 的文章没读到原文，不作依据。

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
- 两者都没发版，最新仍是 3.3.7。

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

### 二、证书由谁签发（我定：step-ca，身份格式按 SPIFFE）

| 签发方 | 在这个环境里的事实 | 结论 |
|---|---|---|
| SPIRE（CNCF 毕业项目） | 官方只支持 Linux 和 Windows，macOS 只算开发用，没有预编译包。对普通进程的身份证明只看系统用户、用户组和可执行文件路径，本机 9 个 JVM 分不出来 | 现在不用；以后服务进容器时接入，只换“身份来源”一层 |
| step-ca（选定） | macOS、Linux 都有官方包与 Docker 镜像；默认 24 小时证书，按寿命 2/3 续期，续期与换钥续期都用当前证书做 mTLS；模板能写 URI SAN；缺省被动吊销 | 放在 NAS 的 Docker 里，作为本环境的在线 CA |
| 离线 CA 脚本 | 证书只能长有效期、手工更换 | 不符合主流的短时效自动轮换，不用 |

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

#### 2. 签发与续期：step-ca 与“身份来源”

- step-ca 跑在 NAS 的 Docker 里，用官方镜像，两级 CA（根与中间）：
  - 根私钥离线保存，至少两份放在不同位置，不放进 CA 容器；中间 CA 签发服务证书。这是 step-ca 生产部署指南的建议。
  - 中间 CA 私钥按密码加密，放在 CA 的持久卷上。生产部署指南建议放在线 HSM 或云 KMS，本环境两者都没有；维护者定 dev 先这样，正式环境再上硬件密钥或云 KMS。差距与代价见“已知边界”。
  - 服务证书 24 小时（step-ca 缺省）。证书的 CN 取服务名：过期证书的续期令牌要求 `sub` 等于 CN。
  - CA 的数据库用缺省的 Badger，单实例，放在持久卷上。Badger 不支持多实例，以后要多实例时改用 PostgreSQL。
- 谁能拿到哪个身份，分三层管住：
  - 首次登记：维护者用 JWK 签发配置给某个服务开一次性令牌，令牌里写死这个服务的 URI SAN 与 DNS SAN，并绑定服务生成的密钥。服务用令牌加 CSR 换到第一张证书，CSR 里的 SAN 必须与令牌一一对应。签发配置的私钥只在维护者手里。
  - 续期：step-ca 续期时原样沿用旧证书的 SAN，身份在之后不能改。
  - 兜底：step-ca 的签发策略只能把 URI SAN 限到信任域 `github-dev`，限不到 `/<服务名>` 这一段，而且续期时不再检查。所以在中间 CA 上加名字约束：URI 只能在 `github-dev` 下，DNS 只能在 `github-dev.internal` 下。名字约束续期时也会检查。
- 续期由 utils 新增的“身份来源”组件在服务进程内完成：
  - 每次续期都换新密钥：在本地生成新密钥，用当前证书做 mTLS 认证，调 step-ca 的换钥续期接口（`/rekey`），提交新密钥的 CSR。step-ca 普通续期（`/renew`）沿用旧公钥，达不到定期换钥。
  - 时机照 step CLI：寿命过 2/3 时续期，加寿命 1/20 以内的随机抖动。失败按分钟重试，每次失败都告警。
  - 新证书和私钥先写临时文件、再原子改名，然后通知订阅方。
  - 被吊销的证书不能续期，证书本身到期才失效：step-ca 的被动吊销靠短时效证书加拒绝续期，吊销最长 24 小时后生效，不用 CRL/OCSP。
- 服务停机期间证书过期：
  - step-ca 的“过期后续期”开关一旦打开，过期多久都能续，直到被吊销；官方建议只用在会间歇断网的设备上，并尽量缩小范围。
  - dev 的 Mac 会休眠、服务会停一夜，所以单独建一个只给 dev 用的签发配置，只在它上面打开这个开关。正式环境的签发配置保持关闭，过期了就重新登记。
  - 换钥续期只走 mTLS，过期证书用不了。照 step CLI 的做法：先用续期令牌（用旧私钥签名、头部带证书链的一次性 JWT）调普通续期接口拿到新证书，紧接着用新证书做一次换钥续期。
  - 代价：私钥被盗时，过期的证书也能续上。退役的服务身份必须吊销。
- 身份来源对外是一个小接口，提供：
  - 当前证书链、私钥、信任包，以及“证书已更换”的订阅；
  - 动态的密钥管理器与信任管理器，每次握手时取当前证书，供第二期的 HTTP 客户端使用。
  实现目前只有 step-ca 一种；以后接 SPIRE 时，再加一个 Workload API 的实现。
- 文件位置：

  ```
  <私有目录>/<信任域>/            例如 ~/.config/kellen-github/pki/github-dev/
    bundle.pem                    信任包（根证书）
    <服务名>/cert.pem              当前证书链（叶子加中间）
    <服务名>/key.pem               当前私钥
  ```

  - 目录 0700，文件 0600，不进 Git 和 Nacos。
  - 私有目录、step-ca 地址、信任包指纹都是每台机器不同的值。它们按工作区现有的服务环境变量机制给出：kellen-workspace 的 `scripts/service_runtime_environment.py` 加键，`docs/service-environment.md` 同步说明。维护者要重新生成一次 IDEA 的环境文件。
- 启动时检查，任何一项不满足就启动失败并说明原因：
  - 文件存在，私钥与证书匹配；
  - 证书能链到信任包；
  - 没有过期；在 dev 签发配置上过期了，就按上面的做法续上，续不上就启动失败；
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
| 消费端证书更换 | 内部类 | 见第 5 节，补丁 3 |

- 身份只来自 TLS 握手验过的证书。
- 过滤器把调用方服务名放进调用上下文，业务代码可以读。
- 拒绝时抛 `RpcException`（禁止访问类错误码），统一重试把它归为不可重试。
- `CertProvider` 是框架级扩展点，由 Dubbo 自己创建，拿不到 Spring 的 Bean。身份来源要在 Dubbo 启动之前装进一个静态持有器。
- 证书路径同时写进 `dubbo.ssl.*`，指向身份来源写出的文件。现在我们的证书提供器优先；`off` 模式下要确保 Dubbo 内置实现不会接管，由实施时按 `CertManager` 的取用顺序核实。

#### 5. 过渡补丁与删除条件

| 补丁 | 做法 | 删除条件 | 守护测试 |
|---|---|---|---|
| 1. 关掉 Netty 默认主机名校验 | 模式不是 `off` 时，在任何 Netty `SslContext` 加载之前，由代码设置 `io.netty.handler.ssl.defaultEndpointVerificationAlgorithm=NONE`，随即自检 | 升到含 #16590 的 Dubbo（预计 3.3.8） | 属性生效时，reactor-netty 与 JDK 的 HTTP 客户端遇到主机名不符的证书仍然拒绝；自检失败就启动失败 |
| 2. 读对端证书 | 按远端地址在 `PortUnificationExchanger.getServers()` 里找服务端，取连接，反射调 `getNioChannel()`，读通道属性 `ssl-session`。任何一步取不到都按“没有身份”处理 | 上游给 Triple 暴露 TLS 会话的公共接口 | 真实 Triple 加 TLS，提供方看到的身份等于调用方证书里的身份 |
| 3. 消费端更换证书 | 身份来源通知证书已更换时，按 Dubbo 内部结构重建各连接客户端的 `SslContext`，再关掉当前连接让它重连 | 上游支持消费端证书热换 | 换证书后重连，提供方看到的是新证书 |

- 补丁 1 关掉的是整个 JVM 的 Netty 默认主机名校验，靠服务端身份核对顶上。已读源码确认：reactor-netty 的 HTTP 客户端会在每个连接上显式打开主机名校验；rag 调引擎用的是 JDK 客户端，不走 Netty。
- 服务端身份核对用的是公共扩展点。3.3.8 起，如果能为每个引用配置期望的服务器名，就可以改用原生主机名校验去核对 DNS SAN，届时再评估删除。
- 握手失败时调用方只看到“没有可用提供方”。交付文档要写明排查入口：看消费端日志里 `NettyConnectionHandler` 的 TLS 报错。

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
  - Prometheus：抓取配置加客户端证书。它的证书由 step CLI 的续期守护进程续期，续期后用守护进程的 `--exec` 或 `--signal` 通知它重新加载；它是否每次连接都重读证书文件，实施时核实。
- 服务之间的 HTTP 调用改用 utils 新增的内部 HTTP 客户端：
  - 经 Nacos 服务发现选实例。现在只有网关用服务发现；服务之间的 HTTP 没有，ai → ai-agent 是借道网关的浏览器入口实现灰度的。
  - 灰度照网关现有的做法：请求带有效灰度授权时，把目标服务名换成 `<服务>-canary-<标签>`；选不到实例就失败，不回落稳定实例（从来不查稳定服务名）。
  - 带客户端证书；核对对端证书的身份等于目标服务。
  - 用于第三期的令牌端点和公钥集合，以及 ai → ai-agent。
- ai → ai-agent 改为直连：
  - ai 用内部 HTTP 客户端直接调 ai-agent，不再经网关。
  - 灰度授权照旧由 ai 重签给 ai-agent，只是不再绕回网关。
  - ai-agent 在 Nacos AI Registry 里登记的 AgentCard 地址不变，仍是网关的公开地址，供外部客户端使用。
- 检索引擎（Python，NAS）：开启 TLS，按同样的模式要求客户端证书；它自己的证书由 step-ca 签发，用 step CLI 的续期守护进程续期，续期后同样经 `--exec` 或 `--signal` 让引擎重新加载证书。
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
  - 脚本运行前先续期它的证书，做法同服务：没过期就换钥续期，过期了先续期再换钥。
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
  - EC P-256，存在 user 的库里。私钥用一把来自 user 进程环境变量的主密钥加密（AES-GCM），做法同 ai 服务的存储凭据。
  - 自动轮换照 OIDC Core 第 10.1.1 节：新钥先发布进公钥集合，过一段时间才开始用它签名；旧钥停用后再保留一个令牌寿命，然后移除。周期与重叠时长由实施者定。
  - 多个 user 实例（稳定与灰度）共用库里的同一组钥。
  - JWS 里的 ES256 签名是 64 字节的 R‖S（RFC 7518 第 3.4 节），而 JDK 的 `SHA256withECDSA` 输出 DER。所以签发和验证都用 JOSE 库（Spring Security 的 JWT 支持用的是 Nimbus JOSE+JWT），不手写。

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
| user | 令牌端点、公钥集合、签名钥的存储与轮换；业务上下文接口改为凭事务令牌取；`getUserById` 的租户必须等于令牌里的租户，平台超级管理员除外；调用方登记表 |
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
  - 签名钥轮换事件。
- 日志：拒绝时记链路、接口、调用方身份、原因、`txn`。不记令牌、私钥和证书内容。
- 调用方看到的错误：
  - 身份或令牌被拒：禁止访问类错误。
  - 资源服务器在认证阶段拿不到事务令牌或业务上下文：按“业务上下文暂不可用”回 503，并记错误日志，因为这说明配置不一致。

### 发布与回滚

- 第一期：
  1. 在 NAS 部署 step-ca，改编排前先备份。
  2. utils 发版（不兼容的配置变化，版本按 `VERSIONING_SPEC.md` 评估），kellen-workspace 加环境变量键，共享配置加策略表，模式先 `off`。
  3. 给 8 个服务登记首张证书，各服务升级，重新生成 IDEA 环境文件。
  4. 模式改 `permissive`，重启，跑全链路验证并看指标。
  5. 模式改 `strict`，重启，再跑一遍，外加反向用例。
  6. 观察一个完整的证书续期周期（24 小时），确认两端都换上了新证书。
- 第二期：网关、各服务、检索引擎、Prometheus 按 `off`、`permissive`、`strict` 依次切。
- 第三期：
  1. utils 再发版（新增与修改 RPC 契约）。
  2. user、ai、ai-agent、ai-memory、rag 改代码，其余只升级。
  3. 用户上下文开关依次切。
  4. 从策略表删掉旧的 `resolve`，下一次发版从代码里删除。
- 回滚：把对应的模式改回上一档并重启；或者各服务退回上一版本。证书、钥与 step-ca 留着不影响旧版本。

### Dubbo 原生支持之后

| 时机 | 动作 |
|---|---|
| 升到含 #16590 的版本（预计 3.3.8） | 删除补丁 1；评估用原生主机名校验加期望服务器名核对 DNS SAN，可行则删除服务端身份核对 |
| 上游给 Triple 暴露 TLS 会话的公共接口 | 删除补丁 2，改用公共接口 |
| 上游支持消费端证书热换 | 删除补丁 3 |
| 内置 `CertProvider` 支持宽松模式且读不到证书时不再放行 | 删除我们的证书提供器，由 `dubbo.ssl.*` 接管 |

调用方白名单和事务令牌的过滤器保留：Dubbo 原生的按身份授权只随 Istio 提供。

## 测试

第一期：

1. 身份来源：
   - 到 2/3 寿命（加抖动）续期；每次续期后私钥都是新的，证书的 SAN 不变；
   - 续期失败按分钟重试并告警；
   - 原子替换文件；
   - 过期后续期：dev 签发配置上先续期再换钥，成功；正式环境的签发配置上被拒；
   - 被吊销后续期失败。
   测试里用本地起的 step-ca 或它的测试替身，由实施者定。
2. 证书提供器：三种模式下返回的策略；模式不是 `off` 时绝不返回空。
3. 真实 Triple 加 TLS 的集成测试：
   - 调用方 A 的调用，提供方看到的身份是 A；换成 B 就是 B；并发时不串。
   - 明文客户端：`permissive` 下能调通并被记为“本该拒绝”，`strict` 下被拒，提供方的业务方法没有被调到。
   - 证书身份不在白名单：`strict` 下被拒。
   - 另一个根签发的证书：握手失败。
   - 服务端证书的身份不是策略表里的 `provider`：消费方不发请求，提供方调用次数为 0。
   - 策略表里没有的接口：两个方向都拒绝。
   - 框架自带接口在严格模式下可用，应用级服务发现正常。
   - 提供方与消费方各自换证书后，新连接用上新证书，服务不重启。
   - 白名单改动不重启即生效。
4. 启动检查：证书缺失、过期且不能续期、身份不符、私钥不匹配，各自启动失败并给出原因。
5. 三处补丁的守护测试，见第一期第 5 节。
6. 统一重试、灰度路由在 TLS 下的现有用例照常通过。
7. 本机运行验证：`strict` 下全链路 36 项通过；用明文客户端直连各服务的 Dubbo 端口被拒；跨过一次证书续期后照常通过。
8. 签发控制，对 NAS 上的 step-ca 实跑一次，记进运行验证：
   - CSR 的 SAN 与一次性令牌不一致，签发被拒；同一个令牌用第二次被拒；
   - CSR 不带 SAN 时，签出证书的 SAN 只能是令牌里的那些；
   - 名字约束之外的 URI 或 DNS 签不出来；
   - 吊销后续期被拒。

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
- 三处过渡补丁依赖 Dubbo 3.3.7 的内部实现。Netty 的默认主机名校验在整个 JVM 里被关掉，靠服务身份核对和守护测试兜住；以后同一个 JVM 里新增直接使用 Netty 的 TLS 客户端时，必须显式打开主机名校验。
- 握手失败在调用方只表现为“没有可用提供方”。
- 不设连接最长寿命：模式收紧只对新连接生效，已有连接要等断开或重启。主流的 gRPC 与 Envoy 也把它列为可选项，缺省不开。
- 事务令牌是不记名凭据，有效期内（5 分钟）可以被信任域内拿到它的服务重放。草案自己也这样说明。
- Txn-Token 还是草案，本设计与它的 3 处不一致已经列出。
- step-ca 跑在 NAS 上：NAS 长时间不可达时，证书续不上，到期后服务之间的调用会失败。续期从寿命 2/3 开始，留有 8 小时余量，并会告警。
- 中间 CA 私钥（与主流有差距，维护者 18:21 定 dev 先这样，正式环境再上硬件密钥或云 KMS）：
  - step-ca 生产部署指南建议放在线 HSM 或云 KMS。本环境两者都没有，只能按密码加密放在 NAS 的持久卷上。
  - CA 要能无人值守重启，密码也得放在 NAS 上（具体按官方镜像的用法核实），所以加密主要防的是备份外泄。
  - 代价：同时拿到私钥文件和密码的人，能签出 `github-dev` 下的任意身份。
  - 要补上，得加硬件密钥或云 KMS，需另做调研。
- dev 签发配置开着“过期后续期”：私钥被盗时，过期证书也能续上，直到被吊销。退役的服务身份必须吊销。
- 吊销是被动的：吊销后续期被拒，但证书在剩余寿命内仍然有效，最长 24 小时。不提供 CRL 或 OCSP；step-ca 文档认为内部 PKI 用被动吊销合适。
- HTTP 的宽松模式不收明文，与 Istio 不同，切换时调用方要同时改用 HTTPS（见第二期）。
- 中间件连接仍是明文，不在本设计内。

## 留给实施者

- 类名、包名、配置键的最终写法，指标名，测试的组织方式。
- 策略表放进 `dubbo.yaml` 还是新建一个共享 dataId，按 `NACOS_CONFIG_SPEC.md` 定。
- Dubbo 框架自带接口具体有哪些，严格模式下各需要什么规则。
- 补丁 1 的设置点放在启动流程的哪一步，才能保证早于任何 Netty `SslContext` 的加载。
- `CertProvider` 怎么在 Dubbo 启动之前拿到身份来源；`off` 模式下怎么确保内置实现不接管。
- 补丁 3 重建 `SslContext` 的具体做法。
- step-ca 的接口细节。官网没有 HTTP 接口参考，按源码定：
  - 已读到：`/rekey` 的请求体是 `{"csr": "<PEM>"}`；`/renew` 用 TLS 对端证书或续期令牌认证；成功都回 201 和 `SignResponse`。
  - 没读到：`SignResponse` 的 JSON 键名，续期令牌各声明的确切要求。
- 实施前还要先读的 step-ca 文档：官方镜像的用法（初始化、密码文件、持久卷），中间 CA 名字约束的写法（模板页对应小节），签发策略里 URI 规则的键名。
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
| step-ca 源码 v0.30.2：[`api/renew.go`](https://github.com/smallstep/certificates/blob/v0.30.2/api/renew.go)、[`api/rekey.go`](https://github.com/smallstep/certificates/blob/v0.30.2/api/rekey.go)、[`authority/tls.go`](https://github.com/smallstep/certificates/blob/v0.30.2/authority/tls.go) | `/renew` 用 TLS 对端证书或续期令牌认证，沿用旧公钥；`/rekey` 只走 mTLS，提交新密钥的 CSR；续期原样复制旧证书的 SAN，只复检中间 CA 的名字约束，不复检签发策略 | 每次续期换钥；身份续期后不能改；名字约束兜底 |
| [step-ca 配置](https://smallstep.com/docs/step-ca/configuration/)、[`DefaultAuthorizeRenew`](https://github.com/smallstep/certificates/blob/v0.30.2/authority/provisioner/controller.go)（v0.30.2） | “过期后续期”是签发配置级开关，缺省关闭，配置页标为有安全风险；打开后过期多久都能续，直到被吊销；续期页建议只用于间歇联网的设备、尽量缩小范围 | 只在单独的 dev 签发配置上打开 |
| [step-ca 吊销](https://smallstep.com/docs/step-ca/revocation/) | 缺省被动吊销：吊销后续期被拒，证书在剩余有效期内仍有效；被动吊销适合内部 PKI | 吊销最长 24 小时生效 |
| [签发配置](https://smallstep.com/docs/step-ca/provisioners/)、[`step ca token`](https://smallstep.com/docs/step-cli/reference/ca/token/)、[签发校验](https://github.com/smallstep/certificates/blob/master/authority/provisioner/sign_options.go)与[续期令牌](https://github.com/smallstep/certificates/blob/master/authority/authorize.go)源码（master） | JWK 一次性令牌里的 `sans` 是被授权的 SAN，CSR 必须与之一一对应，可用 `cnf` 把令牌绑到密钥；续期令牌头部带证书链、由证书私钥签名、`sub` 等于 CN、一次性 | 首次登记；过期证书的续期 |
| [step-ca 签发策略](https://smallstep.com/docs/step-ca/policies/) | URI 规则只按域名标签匹配，scheme 与路径不参与 | 策略管不到 `/<服务名>`，靠令牌与名字约束 |
| [step-ca 生产部署](https://smallstep.com/docs/step-ca/certificate-authority-server-production/) | 根钥离线、至少两份放在不同位置；中间钥建议放在线 HSM 或云 KMS；缺省的 Badger 数据库不支持多实例 | CA 部署；中间钥的差距列在“已知边界” |
| [模板](https://smallstep.com/docs/step-ca/templates/)、[step-ca 发布](https://github.com/smallstep/certificates/releases/tag/v0.30.2) | 模板可写 URI SAN；macOS 与 Linux 都有官方包与镜像 | 签发方选型 |
| [java-spiffe](https://github.com/spiffe/java-spiffe/blob/v0.9.0/java-spiffe-provider/README.md) | 证书由 Workload API 推送更新，握手时取当前证书 | 以后接 SPIRE 时的身份来源；出站客户端每次握手取当前证书的做法 |
| [Spring Boot SSL](https://docs.spring.io/spring-boot/reference/features/ssl.html)、[`SslBundles`](https://docs.spring.io/spring-boot/api/java/org/springframework/boot/ssl/SslBundles.html)、[HTTP 客户端](https://docs.spring.io/spring-boot/4.0/reference/io/rest-client.html)、[Web 服务器](https://docs.spring.io/spring-boot/4.0/how-to/webserver.html) | PEM 证书包可开 `reload-on-update`，文档列出的热重载组件只有 Tomcat 与 Netty 服务端；讲客户端用证书包的页面没提重载；用属性不能同时配 HTTP 与 HTTPS 两个连接器 | 服务端热重载；出站客户端用动态密钥管理器；HTTP 宽松模式的取舍 |
| [OWASP 微服务安全备忘单](https://cheatsheetseries.owasp.org/cheatsheets/Microservices_Security_Cheat_Sheet.html) | 服务间认证有 mTLS 与令牌两种既有模式，难点是密钥发放、引导信任、吊销和轮换；服务级授权：“Each service must enforce access to its protected operations, including internal calls.”；网关检查只是补充；校验无法完成时应拒绝 | 白名单；提供方按方法授权；失败即拒绝 |
| [Dubbo 安全概览](https://dubbo.apache.org/en/overview/what/core-features/security/) | 通道认证给出服务身份，请求认证给出终端用户，后者以前者为前提；鉴权只支持配合 Istio | 两层的划分与先后；白名单需自写 |
| [apache/dubbo#16589](https://github.com/apache/dubbo/issues/16589)、[#16590](https://github.com/apache/dubbo/pull/16590)、[#16618](https://github.com/apache/dubbo/pull/16618) | 握手缺陷已修于 3.3 分支；原生 xDS mTLS 与按身份授权已合入；都未发版 | 过渡补丁与删除条件 |
| [gRPC 认证指南](https://grpc.io/docs/guides/auth/) | 通道凭证加每次调用的凭证；多数实现拒绝在不加密的通道上发送凭证 | 令牌只在 TLS 上发送 |
| [Istio 协议选择](https://istio.io/latest/docs/ops/configuration/traffic-management/protocol-selection/)、[CNCF：gRPC](https://www.cncf.io/projects/grpc/) | Istio 明确支持 HTTP、gRPC、TCP 等，未提 Dubbo；gRPC 是 CNCF 项目 | “为什么保留 Dubbo”一节的取舍 |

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

初稿（2026-12-01 下午）之后改了三轮。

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
