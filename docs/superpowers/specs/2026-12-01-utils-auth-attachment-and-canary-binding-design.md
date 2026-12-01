# utils 2.1.2：关掉 Dubbo 自带的认证附件，灰度授权在认证之前写入，业务上下文缓存按灰度和稳定分开（设计）

- 日期：2026-12-01（新加坡时间）
- 状态：维护者 2026-12-01 12:31 批准
- 已定：维护者 10:57 选“都按推荐”。认证附件按方案 A（关掉这套传递）；灰度按方案 A（utils 加一个排在 Spring Security 之前的 Servlet 过滤器）。
- 已定：维护者 12:04 选“分开”：业务上下文缓存按灰度和稳定分开。这是构建者检查提出的问题，见第三部分。
- 前情：这两处问题都是在 Dubbo 调用端统一重试（`2026-11-24-dubbo-consumer-retry-design.md`）任务 10 的运行验证里发现的，证据记在 utils 台账 `.superpowers/sdd/2026-11-24-dubbo-consumer-retry/progress.md` 的“后续”几行。两处都改 utils，合在一次发布里。

## 背景

### 一、Dubbo 自带的认证附件

dubbo-3.3.7.jar 自带一套 Spring Security 集成（包 `org.apache.dubbo.spring.security`）。只要类路径上有 `SecurityContextHolder`、Spring Security 的 `CoreJackson2Module` 和 Jackson 2，它就自动生效，没有开关。这些过滤器登记在 jar 的 `META-INF/dubbo/internal` 里：

| 名字 | 种类 | 哪一侧 | 做什么 |
|---|---|---|---|
| `authenticationPrepare` | ClusterFilter | 调用端 | 每次调用都把 `SecurityContextHolder` 里的认证对象用 Jackson 序列化，放进附件 `security_authentication_context` |
| `contextHolderParametersSelectedTransfer` | ClusterFilter | 调用端 | 当前线程正在处理一个带这个附件的入站 Dubbo 请求时，把附件原样转给下一跳；没有类路径条件 |
| `authenticationResolver` | Filter | 提供方 | 把附件反序列化成认证对象，放进提供方线程的 `SecurityContextHolder`，调用结束时清掉 |
| `authenticationExceptionTranslator` | Filter | 提供方 | 提供方方法抛出 Spring Security 的认证或拒绝异常时，改成 `RpcException`（AUTHORIZATION_EXCEPTION） |

2026-12-01 用合成令牌实测：我们的 `FleetAuthenticationToken`（继承 `JwtAuthenticationToken`）序列化后约 2 KB。令牌原文出现 3 次，因为 `principal`、`credentials`、`token` 都是完整的 Jwt；另外还带着全部声明（`tokenAttributes`）和业务上下文（`user`）。提供方反序列化时，Spring Security 的 Jackson 白名单拒收 `FleetAuthenticationToken`，`ObjectMapperCodec` 记一条 WARN（error code 0-23）后就忽略这个附件。运行验证里，user、rag 两个提供方每一遍都记了这条告警。

核查结果：8 个服务和 Nacos 模板都没给 Dubbo 配过 `filter`；所有 `@DubboService` 实现都不用方法级鉴权，也不读 `SecurityContextHolder`；utils 的 Dubbo 代码同样不读它。这套传递没有任何使用方。

### 二、本机灰度 503

- 网关在 dev 环境的本机回环入口（gateway 的 `LocalCanaryIngress`）会给本机浏览器请求签一张 45 秒有效的灰度授权，标签是 `kellen-local`。随后 `CanaryRoutingFilter` 把请求转到 `<服务>-canary-kellen-local`，并带上授权头。
- 8 个服务的 dev 配置都开了 `traffic.governance.canary.require-grant: true`。
- utils 的 `ReqInterceptor` 是 Spring MVC 拦截器，由 `ReqConfig` 以 `/**` 注册。它在 `preHandle` 里核验授权、写入 `CanaryContext`，再建立租户上下文和流量治理上下文。拦截器在 DispatcherServlet 里执行，晚于整条 Spring Security 过滤器链（Spring Boot 4.0.9 的 `SecurityFilterProperties.DEFAULT_FILTER_ORDER = -100`）。
- 资源服务器认证时，`FleetJwtAuthenticationConverter` 按“本地缓存 → Redis（5 分钟）→ 用 Dubbo 调 user 的 `resolve`”的顺序取业务上下文。缓存没命中时，这次调用发生在 `ReqInterceptor` 之前，此时 `CanaryContext` 为空，`DubboCanaryClusterFilter` 就按稳定流量处理、不打标签。本机的 user 提供方带着 `dubbo.tag=kellen-local`，TagStateRouter 把唯一的提供方过滤掉（1→0），调用以“选路后无提供方”（错误码 6）失败，`FleetSecurityErrorHandler` 返回 503。
- 2026-12-01 第一遍全链路里，ai 出现了 4 轮、message 出现了 1 轮这样的 503，都是 admin-web 页面自己发起的请求；第二遍缓存已经热了，没有复现。2.1.0 的旧重试只重发远程调用、不重新查缓存，同样会 503，所以这和统一重试无关。
- 会不会出错与请求来源无关，只看缓存是否命中。在有稳定实例的环境里，同一个缺陷会让灰度用户的认证查询落到稳定版 user 上，违背网关“走灰度且不回落稳定实例”的设计。
- ai-agent 从 2026-11-13（`3a18025`）起有自己的 `AgentCanaryFilter`：继承 `OncePerRequestFilter`，顺序为 `Ordered.HIGHEST_PRECEDENCE + 15`，读的是同一组 `traffic.governance.canary` 配置，在认证之前核验并写入授权，只管 `/api/agents/**`。所以 ai-agent 的 `resolve` 成功了；其余 7 个服务没有这个过滤器。
- 租户上下文取自认证后的用户（`UserContextHolder`），必须留在认证之后。流量治理上下文（发布版本、泳道、灰度权重）只来自请求头和 `CanaryContext`，现在在认证阶段同样还没有建立。

## 目标、非目标与反目标

目标：

1. 资源服务器发出的 Dubbo 调用不再携带调用方的认证对象，提供方不再为它记告警。
2. 带有效灰度授权的 HTTP 请求，在认证阶段发出的 Dubbo 调用就带上灰度标签和流量治理上下文，按灰度路由。
3. 本机 dev 环境下经网关的请求，不再因为认证阶段选不到提供方而返回 503。
4. 灰度和稳定不共用业务上下文的缓存副本：灰度代码算出的权限和活动租户不会被稳定实例拿去用，反过来也一样。

非目标：

- 不改灰度授权的拒绝时机和状态码：没带授权或授权无效，仍由 `ReqInterceptor` 在认证之后拒绝（403）；不带令牌直连仍返回 401。
- 不改租户上下文的建立位置。
- 不改 ai-agent 的 `AgentCanaryFilter`。它对 `/api/agents/**` 有更严格的规则：只有患者分析流式接口接收授权，没带授权就拒绝。
- 不提供按服务重新打开 Dubbo 认证传递的开关。
- 各仓库 README 里按版本记的说明有缺失，另行处理。

反目标（即使做到了也算失败）：

- 灰度流量回落到稳定实例，或者给本机加“没有灰度就走稳定”的回退。
- 无效的授权被写进上下文，影响路由。
- 把令牌换个形式继续传，比如删掉令牌字段、仍然传用户信息。
- 上下文在线程复用时串到下一个请求。
- 新过滤器拦住管理端点、Prometheus 抓取，或者改变任何现有的状态码。
- 灰度算出的业务上下文被稳定实例使用，或者反过来。
- user 改动用户、角色、权限之后，灰度或稳定任一路的缓存没有跟着失效。

## 方案比较

认证附件：

| 方案 | 做法 | 取舍 |
|---|---|---|
| A（选定） | 统一排除这四个过滤器 | 令牌不离开收到它的服务，提供方行为不变；以后要做方法级鉴权，得另行设计 |
| B | 给 `FleetAuthenticationToken` 注册反序列化规则，让提供方拿到认证对象（官方示例的用法） | 令牌被原样、明文转给不是它受众的服务，违背 RFC 9700 §2.3 和 §4.9.3；与现有“`resolve(userId)` 加令牌交换”的身份设计重复 |
| C | 自定义序列化，只传用户 ID 和租户 | 多出一条身份通道，与 `resolve(userId)` 重复，而且没有使用方 |

灰度上下文：

| 方案 | 做法 | 取舍 |
|---|---|---|
| A（选定） | utils 加一个排在 Spring Security 之前的过滤器，写入有效授权和流量治理上下文 | 认证阶段的所有调用都带上下文；与 ai-agent 已有的做法一致 |
| B | 只在 `FleetJwtAuthenticationConverter` 里读授权头，用 `CanaryContext.callWith` 包住 `resolve` | 改动小，但核验逻辑多出一份，认证阶段的其它调用和泳道上下文照样没有 |
| C | 本机提供方也接收无标签的调用（稳定回退） | 掩盖缺陷，并破坏“灰度不回落稳定实例”的隔离 |

## 设计

### 第一部分：关掉 Dubbo 自带的认证传递

组成：utils 新增一个 `ConfigPostProcessor` 实现。这是 Dubbo 官方的 SPI，`@SPI(scope = MODULE)`。实现类加 `@Activate`，登记在 `src/main/resources/META-INF/dubbo/org.apache.dubbo.config.ConfigPostProcessor`。

行为：

- `postProcessReferConfig`：在引用的 `filter` 上追加 `-authenticationPrepare,-contextHolderParametersSelectedTransfer`。
- `postProcessServiceConfig`：在服务的 `filter` 上追加 `-authenticationResolver,-authenticationExceptionTranslator`。
- 追加时保留原有值，用逗号拼接；已经有的项不重复加。
- 时机：按 Dubbo 3.3.7 源码，`ReferenceConfig` 和 `ServiceConfig` 在属性绑定（refresh）之后，于 `checkAndUpdateSubConfigs()` 的末尾调用 `postProcessConfig()`，并通过 `getActivateExtension` 加载后处理器；这之后才拼引用参数、导出 URL。`init = false` 的懒引用在第一次使用时才初始化，同样会经过这一步。
- 合并：`AbstractReferenceConfig#getFilter` 和 `AbstractServiceConfig#getFilter` 都标了 `@Parameter(..., append = true)`，全局的 `dubbo.consumer.filter`、`dubbo.provider.filter` 会和单个引用、服务上的值拼在一起。服务按 utils 文档写的 `-kellenUnprocessedRequest,-kellenConsumerRetry`（关掉重试）照样生效，不会被冲掉。
- 作用范围：本进程内所有引用和服务，包括 utils 自己的 `SecurityContextRpcService` 引用和 Dubbo 内部的 MetadataService；排除这几项对它们没有影响。

为什么四个都要排除：

- 去掉 `authenticationResolver` 之后，附件就不再被读取。
- `authenticationExceptionTranslator` 只翻译提供方方法抛出的 Spring Security 异常，而现在没有提供方会抛。
- `contextHolderParametersSelectedTransfer` 没有类路径条件，只排除 `authenticationPrepare` 时，它仍会转发入站附件。

所以四个都排除，才算把整套传递关掉。

### 第二部分：灰度授权在认证之前写入

组成：

- utils 新增一个 Servlet 过滤器，继承 `OncePerRequestFilter`，在 `ReqConfig` 里用 `FilterRegistrationBean` 注册：顺序 `Ordered.HIGHEST_PRECEDENCE + 14`，派发类型 `REQUEST`，路径 `/*`。过滤器实例在注册方法里创建，本身不再单独声明为 Bean，只注册一次。Spring Security 文档提醒过：过滤器如果另外声明成 Bean，Spring Boot 会再把它注册进容器，导致执行两次，而且顺序不同。
- 授权核验和流量治理上下文的建立抽成一处共用逻辑，`ReqInterceptor` 和新过滤器都调用它，避免两份实现各自演变；`ReqInterceptor` 的对外行为逐字不变。

新过滤器的行为：

1. 记下进入时的 `CanaryContext` 和 `TrafficGovernanceContext`，然后清空。
2. 授权：用与 `ReqInterceptor#bindCanaryGrant` 同一套核验——灰度已开启、恰好一个授权头、签名与有效期通过、`service` 和 `httpTag` 一致。有效才写入 `CanaryContext`。没带或无效时，什么都不写、不拒绝、也不记观测。
3. 流量治理：用与 `ReqInterceptor#initTrafficGovernanceContext` 同一套逻辑——版本、泳道按允许的字符模式清洗；灰度标签取自刚写入的授权；权重按配置决定是否接收。
4. 放行；在 `finally` 里恢复进入时的值。

保持不变的部分：

- `ReqInterceptor` 照旧在认证之后清空、核验、拒绝（403）、写入，记“selected/rejected”观测，建立租户和流量治理上下文，并在请求完成和异步开始时清理。它用同一份授权重新写入，结果与新过滤器写入的相同。
- 无授权、无效授权的状态码与现在相同；不带令牌直连，仍由资源服务器先返回 401。
- ai-agent 的 `AgentCanaryFilter`（+15）排在新过滤器之后，对 `/api/agents/**` 仍有最终决定权。

顺序依据：

- Spring Security 过滤器链的顺序是 -100（Spring Boot 4.0.9 的 `SecurityFilterProperties.DEFAULT_FILTER_ORDER`，可用 `spring.security.filter.order` 修改），新过滤器的顺序必须小于它。
- Spring Boot 的观测过滤器（`ServerHttpObservationFilter`）是 `HIGHEST_PRECEDENCE + 1`。新过滤器排在它之后，这样执行时当前 span 已经建立。
- ai-agent 的 `AgentCanaryFilter` 是 `HIGHEST_PRECEDENCE + 15`。新过滤器取 +14，让 `AgentCanaryFilter` 排在后面、保留最终决定权。

派发类型：只处理 REQUEST。实施者要用测试确认，Spring Security 7 在 ASYNC、ERROR 派发上不会再次认证、不会再发 `resolve`。如果会，过滤器也要覆盖该派发类型，并保证清理正确。

### 第三部分：业务上下文缓存按灰度和稳定分开

问题：`SecurityUserCache` 的 Redis 键是 `fleet:security:ctx:<用户>:<版本>:<租户>`，不含路由维度。稳定实例和灰度实例连同一个 Redis 时，会共用这些副本。第二部分完成后，灰度服务在缓存未命中时会去调灰度 user，算出的结果写进共用的 Redis；5 分钟内，稳定实例会直接用这份灰度结果，反过来也一样。

路由取值：

- 请求已写入灰度授权时，取授权里的标签（例如 `kellen-local`）；没有授权时取 `stable`。
- 路由由 `FleetJwtAuthenticationConverter` 从 `CanaryContext` 读出，传给缓存。第二部分保证认证时上下文已经写入，所以取缓存和随后的 `resolve` 用的是同一个路由。
- 不要求授权的实例（稳定实例）上，不带授权的请求落在 `stable` 一路。
- 灰度核验没通过、随后会被拒绝的请求（没带授权而本实例要求授权，或授权无效）不读也不写缓存。灰度实例按约定都要求授权；user 的灰度实例上，业务上下文的提供方就是本实例，这类请求没有灰度上下文，结果却由灰度代码算出，按 `stable` 记下会被稳定实例使用。`CanaryGrantBindingFilter` 核验没通过时在请求上留标记，转换器见到标记就直接 `resolve`。（2026-12-01 整体复查 I1 补。）

键的格式：

- Redis 键：`fleet:security:ctx:<路由段>:<用户>:<版本>:<租户>`。路由段是 `stable` 或 `canary-<标签>`；加 `canary-` 前缀，是为了避免与版本键 `fleet:security:ctx:v:<用户>` 撞名。标签已由 `CanaryGrant` 校验过字符集，可以直接放进键里。
- 本地键：`<用户>:<租户>:<路由段>`。用户放在最前面，`bumpVersion` 现在按“用户:”前缀删除本地条目的逻辑不用改。
- 版本键 `fleet:security:ctx:v:<用户>` 不变，两路共用。user 改动后调 `bumpVersion`，灰度和稳定两份缓存会一起失效。

接口：

- `SecurityUserCache#get` 增加路由参数，三参数的旧版本去掉（只有转换器在用）。
- `bumpVersion(userId)` 不变，user 的 `AuthSecurityContextInvalidator` 不用改。

升级的影响：

- 旧格式的键不再被读写，5 分钟内自然过期；各服务升级后，每个用户第一次请求会重新加载一次。
- 滚动升级期间，2.1.1 的服务读写旧格式的键，2.1.2 的服务读写新格式的键，两者互不读取；版本键共用，所以 user 改动对两种格式都生效。

### 发布与回滚

- utils 按小步补丁规则从 2.1.1 升到 2.1.2。按 utils 规范：建短分支，全量构建，合入 main，推送后读回 CI，从 main 发布到私服，再读回制品。
- 8 个服务把 utils 升到 2.1.2，各自升一个补丁号（推送前按远端核对版本号是否已被占用）：user 1.6.1、message 1.5.0、ai 1.9.9、ai-agent 0.4.8、ai-memory 1.3.8、rag 1.4.8、mcp 1.4.8、report 1.3.8。CI 固定到新的 utils 发布提交。服务代码不改，ai-agent 也不改。
- 文档：
  - utils README：加 2.1.2 一节。
  - `AUTH_SPEC`：写明灰度授权在认证之前写入；Dubbo 自带的认证传递已关闭；业务上下文缓存按路由分开，以及键的格式。
  - `RPC_API_CODING_SPEC`：写明 Dubbo 调用不带认证对象，身份走 `resolve(userId)` 或令牌交换。
  - `UTILS_TOOL_CATALOG`：登记新增的类。
- 回滚：调用方把 utils 退回 2.1.1。三处改动都不设开关。回滚后服务改回读写旧格式的键，新格式的键 5 分钟内自然过期。

## 测试

第一部分：

1. 单元：后处理器追加排除项。覆盖四种情况：`filter` 为空、已有别的值、已含其中一项、被调用两次。
2. 组件（参照 `UnprocessedRequestFilterTest#filterIsInnermostAmongConsumerFilters`）：在真实的 `FrameworkModel` 里初始化引用和服务，不连网。
   - URL 的 `reference.filter`、`service.filter` 含排除项。
   - 按该 URL 取激活的过滤器，不含这四个 Spring Security 过滤器；utils 自己的（`kellenContextPropagation`、`kellenUnprocessedRequest`、`kellenConsumerRetry`、灰度过滤器）仍在。
   - 服务写了 `dubbo.consumer.filter=-kellenConsumerRetry` 时，两者同时生效。
3. 集成（真实 Triple、进程内，参照 `ConsumerRetryTripleIntegrationTest`）：在调用端线程放一个合成的 `FleetAuthenticationToken`，调用提供方测试桩，桩记下服务端附件，断言其中不含 `security_authentication_context`。先在没有后处理器时跑这一例，看它失败。

第二部分：用 Spring Boot 测试，资源服务器加上 utils 测试夹具 `FakeIssuer`；`SecurityContextRpcService` 用记录型桩，记下 `resolve` 被调用那一刻的 `CanaryContext` 和 `TrafficGovernanceContext`；每例开始前清空缓存。

4. 有效授权 + 有效令牌：`resolve` 时授权已写入，标签等于 `httpTag`，泳道和版本取自请求头。修改前这一例应当失败。
5. 授权签名不对或已过期：`resolve` 时没有授权；响应仍是 403（与现在相同）。
6. `require-grant=true`，带令牌、不带授权：响应仍是 403。
7. 不带令牌、不带授权：仍是 401。
8. 请求结束后，同一线程的 `CanaryContext`、`TrafficGovernanceContext` 为空。
9. 顺序：注册顺序小于 `SecurityFilterProperties.DEFAULT_FILTER_ORDER`，大于观测过滤器的顺序。
10. 派发类型：按上文确认的结果补上对应用例。

第三部分：

11. 单元（`SecurityUserCache`，Redis 用现有测试里的替身或嵌入式实现，按现有测试的做法）：
    - 同一用户、同一租户，`stable` 和 `canary-<标签>` 两路各自加载，互不命中；
    - `bumpVersion` 之后两路都失效，本地和 Redis 都是；
    - 键的格式符合上文，路由段不会和版本键撞名。
12. 转换器：已写入授权的请求用 `canary-<标签>` 这一路，没有授权的请求用 `stable`；同一用户先以灰度、再以稳定访问，加载器各调用一次。

运行验证（发布并升级之后）：

13. 9 个服务以 Debug 方式重启，在缓存还是冷的时候立即跑两遍全链路。要求：
    - 两遍 36 项全部通过；
    - ai、message 等控制台没有 `SecurityContextRpcService` 的“No provider available after route”，也没有 503；
    - user、rag 提供方没有 ObjectMapperCodec 的 0-23 告警；
    - Redis 里新写入的业务上下文键都带 `canary-kellen-local` 路由段，没有新写入的旧格式键。只按前缀统计键的个数，不读值。

    可选：用浏览器登录 admin-web，打开 AI 页和站内信页，不出 503。

## 已知边界

- 没带授权或授权无效的请求，在缓存未命中时，认证阶段的查询仍按稳定流量走。本机没有稳定实例，所以仍可能返回 503，这与现在相同；只有缓存命中时，请求才会走到 `ReqInterceptor`，得到 403。
- ai-agent 的 `/api/agents/**` 上，授权会被核验三次：新过滤器、`AgentCanaryFilter`、`ReqInterceptor` 各一次，开销可以忽略。
- Dubbo 的认证传递不能按服务重新打开。以后提供方要做方法级鉴权，应另行设计（用受众限定的机器令牌或令牌交换），不恢复令牌转发。
- 缓存分开后，灰度和稳定的命中率各算各的：同一用户在两路各加载一次。
- 网关是 WebFlux，不依赖 utils，不受影响。
- Dubbo 调用缺少可验证的服务身份和可验证的用户上下文：Triple 是明文，提供方信任内部调用方传来的用户 ID。这一缺口另起设计（维护者 2026-12-01 12:31），本次不处理。本次关掉认证附件，不妨碍以后补上；IETF 交易令牌草案本身就要求内部调用不带原始访问令牌。

## 留给实施者

- 类名、包的位置，以及共用逻辑的形式（静态工具或包内组件）。前提是 `ReqInterceptor` 的对外行为逐字不变。
- 第一部分的登记名（建议 `kellenSecurityPropagationExclusion`），以及追加时字符串的规整方式（空格、大小写保持不变）。
- 测试夹具的复用（`RetryFixtures`、`FakeIssuer`）。

## 主流依据

依据只取国际主流开源项目、国际标准和机构文献：维护者 2026-12-01 明确，全部按国际主流方案，国内框架只算小案例，不作依据。下列页面都读过原文。读不到原文的不作依据，例如 Lyft 的 staging overrides 博客和它的 InfoQ 转述。

### 第一部分：内部调用不转发用户的访问令牌

| 来源 | 原文要点 | 与本设计的关系 |
|---|---|---|
| [Envoy `jwt_authn`](https://www.envoyproxy.io/docs/envoy/latest/api-v3/extensions/filters/http/jwt_authn/v3/config.proto)（`JwtProvider.forward`） | 默认为 false，此时 "the JWT is removed in the request after a success verification"；设为 true 才保留 | 网格的默认行为是验证后不再把令牌往后带 |
| [Istio 1.32 RequestAuthentication](https://istio.io/latest/docs/reference/config/security/request_authentication/)（`JWTRule.forwardOriginalToken`） | 默认为 false；设为 true 才把原始令牌留给上游请求 | 同上 |
| [Netflix 技术博客《Edge Authentication and Token-Agnostic Identity Propagation》（2021）](https://noise.getoto.net/2021/02/09/edge-authentication-and-token-agnostic-identity-propagation/)（原站返回 403，读的是注明出处的转载） | 认证收到边缘做，"tokens never traverse past the Edge gateway / EAS boundary"；下游拿到的是每个请求一份的短期身份结构 Passport，用 HMAC 保证完整性 | 内部服务不拿原始令牌 |
| [OWASP Identity Propagation Patterns Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Identity_Propagation_Patterns_Cheat_Sheet.html) | 转发外部令牌，只在令牌本来就面向接收方时才成立，"Do not widen token audiences merely to make forwarding work"；推荐由受信签发方出具内部断言（以 Transaction Tokens 为例），或用 RFC 8693 做令牌交换；只发送接收方需要的属性，传输中要保护令牌 | 现在的附件把令牌、全部声明和业务上下文明文发给用不上它们的提供方；ai-agent 的交换令牌还会被转给不是它受众的服务 |
| [IETF Transaction Tokens 草案第 11 版](https://datatracker.ietf.org/doc/draft-ietf-oauth-transaction-tokens/)（2026-07，工作组已达成共识，拟走标准轨道） | 入口用 RFC 8693 把外部令牌换成交易令牌；内部调用链只带交易令牌，放在 `Txn-Token` 头里，不得用 `Authorization`；§13.4 规定交易令牌里不得包含外部访问令牌，以防被提取后重放 | 以后提供方如果需要调用方身份，按这个方向设计，不恢复令牌转发 |
| [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html) §2.3、§4.9.3；[RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html)；[RFC 8693](https://www.rfc-editor.org/rfc/rfc8693.html) | 令牌限定受众、权限最小化（SHOULD）；资源服务器不得明文存储或传输访问令牌（MUST）；受众限定与令牌交换 | 同上 |
| [OpenTelemetry Baggage](https://opentelemetry.io/docs/concepts/signals/baggage/) | "Don't put credentials in Baggage."；Baggage 没有完整性保护，不能用于认证、授权决策 | 自动随调用传播的上下文里不该放凭据 |
| Apache Dubbo：[过滤器文档](https://cn.dubbo.apache.org/zh-cn/overview/mannual/java-sdk/tasks/framework/filter/)、3.3.7 源码（`ConfigPostProcessor` SPI、`@Parameter(append = true)`）、[Spring Security 集成示例](https://github.com/apache/dubbo-samples/tree/master/2-advanced/dubbo-samples-spring-security)、[issue #12073](https://github.com/apache/dubbo/issues/12073) | 用 `-名字` 排除默认激活的过滤器；这套集成本来是给提供方做方法级鉴权用的；自定义认证对象反序列化失败的问题，最后以 not planned 关闭 | 用官方扩展点和官方写法把它关掉 |

### 第二部分：路由上下文在请求入口写入

| 来源 | 原文要点 | 与本设计的关系 |
|---|---|---|
| [Spring Security 架构](https://docs.spring.io/spring-security/reference/servlet/architecture.html)（7.2） | 安全过滤器链经 `DelegatingFilterProxy`、`FilterChainProxy` 挂进 Servlet 过滤器链；过滤器只影响排在它后面的过滤器和 Servlet（即 DispatcherServlet），顺序 "extremely important"；过滤器若另外声明为 Bean，可能被注册两次，应使用 `FilterRegistrationBean` | 拦截器在 DispatcherServlet 里执行，晚于整条安全链；新过滤器只注册一次 |
| Spring Boot [issue #33444](https://github.com/spring-projects/spring-boot/issues/33444)（3.0.1 修复），以及 4.0.9 jar 实测 | 观测过滤器排在安全过滤器之前，4.0.9 里是 `HIGHEST_PRECEDENCE + 1`；安全链默认顺序 -100（`SecurityFilterProperties.DEFAULT_FILTER_ORDER`） | 请求级上下文要覆盖认证阶段，就必须在 -100 之前建立 |
| [OpenTelemetry Baggage](https://opentelemetry.io/docs/concepts/signals/baggage/) | 适合传 "typically available only at the start of a request" 的值；"Instrumentation propagates Baggage automatically." | 灰度和泳道都是请求入口才知道的值，入口写入后，每次调用（包括认证阶段）都要带上 |
| Apache Dubbo [标签路由规则](https://cn.dubbo.apache.org/zh-cn/overview/what/core-features/traffic/tag-rule/)、[环境隔离教程](https://cn.dubbo.apache.org/zh-cn/overview/mannual/java-sdk/tasks/traffic-management/isolation/) | 请求上下文里的 `dubbo.tag` 决定请求落到哪组实例；入口网关可以识别流量并打标；全链路传递要借助追踪上下文、扩展 Filter；`force=true` 时找不到对应实例就报“无提供方” | 认证阶段的 `resolve` 也是调用链的一环，此时标签必须已经写入；本机的 503 正是 force 的结果 |
| 本仓先例：ai-agent 的 `AgentCanaryFilter`（2026-11-13） | 在认证之前写入灰度授权 | 推广到 utils |

### 第三部分：灰度与稳定不共用缓存

| 来源 | 原文要点 | 与本设计的关系 |
|---|---|---|
| [Google SRE Workbook 第 16 章《Canarying Releases》](https://sre.google/workbook/canarying-releases/)，“Dependencies and Isolation”一节 | 灰度组与对照组可能共用后端、数据存储等基础设施，"a bad canary could negatively impact the control"；同一份工作应固定落在灰度池或对照池其中一边，两组分开监控 | 业务上下文缓存是两组共用的状态，按路由分开后，灰度的结果不再流进稳定 |
| [Google Cloud 博客《How to partition cloud applications to avoid global outages》（2025-01）](https://cloud.google.com/blog/products/devops-sre/how-to-partition-cloud-applications-to-avoid-global-outages) | 一次事故里，"canaried changes corrupted data used by all the servers in the deployment"；对策是分区隔离，并在单个分区里做灰度 | 灰度写出的数据不能被全体实例共用 |
| [Cloudflare Workers：Cache keys](https://developers.cloudflare.com/workers/cache/cache-keys/) | "By default, the currently invoked Worker version is part of the cache key."；灰度期间新旧版本各写各的缓存，要共享须显式开启 `cross_version_cache`；理由是最容易推断，代价是每次部署后命中率要从头积累 | 缓存键默认带版本维度，与本设计按路由分键是同一做法 |
