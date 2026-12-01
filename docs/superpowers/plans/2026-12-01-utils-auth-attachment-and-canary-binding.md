# utils 2.1.2：关掉 Dubbo 认证附件、认证前写入灰度授权、业务上下文缓存按灰度和稳定分开 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 本计划要做到三件事：

1. 资源服务器发出的 Dubbo 调用不再携带调用方的认证对象。
2. 带有效灰度授权的请求在认证阶段就带上灰度标签和流量治理上下文。
3. 业务上下文缓存按灰度和稳定分开。

做完后发布 utils 2.1.2，8 个服务升级，在本机验证。

**Architecture:** 三处改动都在 utils 主模块，各自独立。

- **第一处（Dubbo）**：加一个 Dubbo `ConfigPostProcessor`，在每个引用和服务的 `filter` 上追加排除项。
- **第二处（灰度授权）**：加一个排在 Spring Security 之前的 Servlet 过滤器，只写入有效授权，不拒绝请求。授权核验和流量治理上下文抽成一处共用逻辑，`ReqInterceptor` 改为调用它，行为不变。
- **第三处（缓存）**：`SecurityUserCache#get` 加路由参数，键里带上路由段；转换器从 `CanaryContext` 取路由。

先在 utils 一个分支里完成三处改动和文档，复查后发布，再升级调用方。

**Tech Stack:** JDK 21、Gradle 9.9.1、Spring Boot 4.0.9、Spring Security 7、Apache Dubbo 3.3.7（Triple）、Caffeine、Spring Data Redis（`StringRedisTemplate`）、JUnit 5、AssertJ、Mockito。

**Spec:** `docs/superpowers/specs/2026-12-01-utils-auth-attachment-and-canary-binding-design.md`（维护者 2026-12-01 12:31 批准，127b200）

## Global Constraints

- **范围**：
  - utils 主模块，涉及三个包：`com.kellen.config.dubbo`、`com.kellen.config.web`、`com.kellen.security.oauth2`。traffic-canary、fleet-observability 两个子模块不动。
  - 8 个服务：只升 utils、升版本、改 CI 固定提交，并把现状描述里的版本号改到 2.1.2。
  - kellen-workspace：放本计划。
  - 不改 Dubbo 源码、gateway、Nacos 取值，也不改 ai-agent 的代码。
- **设计定死的值**：
  - Dubbo 排除项：调用端 `-authenticationPrepare,-contextHolderParametersSelectedTransfer`；提供方 `-authenticationResolver,-authenticationExceptionTranslator`。追加时保留原值、不重复。
  - 灰度过滤器：顺序 `Ordered.HIGHEST_PRECEDENCE + 14`，派发类型 `REQUEST`，路径 `/*`，只经 `FilterRegistrationBean` 注册一次，过滤器本身不声明为 Bean。
    - 只写入有效授权；没带授权或授权无效时什么都不写、不拒绝、不记观测。
    - 流量治理上下文与 `ReqInterceptor` 同一逻辑。
    - `finally` 里恢复进入时的 `CanaryContext`、`TrafficGovernanceContext`。
  - 缓存键：
    - Redis：`fleet:security:ctx:<路由段>:<用户>:<版本>:<租户或_>`。
    - 本地：`<用户>:<租户或_>:<路由段>`。
    - 路由段：`stable`，或 `canary-<授权标签>`。
    - 版本键：`fleet:security:ctx:v:<用户>` 不变，两路共用。
  - 不变：
    - `ReqInterceptor` 的对外行为；
    - 租户上下文的建立位置；
    - 拒绝时机与状态码（没带或无效授权仍是认证之后 403，不带令牌直连仍是 401）；
    - `SecurityUserCache#bumpVersion(String)`。
- **写计划时定的**（执行时台账各记一条 `Ruling:`）：
  - 类名与包：
    - `com.kellen.config.dubbo.SecurityPropagationExclusion`，SPI 登记名 `kellenSecurityPropagationExclusion`；
    - `com.kellen.config.web.CanaryRequestContext`（包内工具类）；
    - `com.kellen.config.web.CanaryGrantBindingFilter`。
  - 路由取值写在 `SecurityUserCache#route(String canaryTag)`（静态）：标签为空返回 `stable`，否则返回 `canary-<标签>`。缓存本身不读 `CanaryContext`。
  - utils 短分支 `codex/auth-attachment-canary-binding`；各服务短分支 `codex/utils-2.1.2`。
- **版本**：推送前按远端 main 顺延，补丁位到 9 进位。

  | 仓库 | 版本 |
  |---|---|
  | utils | 2.1.1→2.1.2 |
  | user | 1.6.0→1.6.1 |
  | message | 1.4.9→1.5.0 |
  | ai | 1.9.8→1.9.9 |
  | ai-agent | 0.4.7→0.4.8 |
  | ai-memory | 1.3.7→1.3.8 |
  | rag | 1.4.7→1.4.8 |
  | mcp | 1.4.7→1.4.8 |
  | report | 1.3.7→1.3.8 |

  - 各服务 CI 里固定的 utils 提交从 `3153ae5`（2.1.1）改为 2.1.2 的发布提交，注释写 `# com:utils 2.1.2`。
  - utils 版本沿用各仓库的写法：多数是 `utilsVersion`，ai 与 ai-agent 是 `versions.utils`。
- **测试**（utils `docs/ai-coding/TESTING_SPEC.md`）：
  - 先写测试，看它失败再实现；结果只由输入决定；网络测试本机连跑三轮。
  - 只跑部分测试时用 `./gradlew :test --tests …`（只跑根项目，原因见上一份台账 Task 1）。
  - Dubbo 测试每个用例新建、结束即销毁 `FrameworkModel`。
  - 签发灰度授权时，有效期照 `CanaryRequestTest` 取 30 秒；超过上限的会被拒。
- **安全与日志**：
  - 不把令牌、授权原文、附件写进日志或测试输出。
  - 合成令牌只用固定的假值。
  - 对话与台账里不出现 IPv4 地址，也不出现 9 位以上的数字串。
- **代码与文档**：Javadoc 和注释用简体中文，照 utils `docs/ai-coding/AI_COMMENT_STYLE_GUIDE.md`；仓库文件里不写个人绝对路径。
- **Git**：
  - 开工、提交前、推送前都 `git fetch`。
  - 每个仓库从最新 `origin/main` 建短分支（`--no-track`）。本机验证全过后快进合入 `main` 并推送，读回精确提交的 CI，再删短分支。不强推。
  - user、message、ai 推送后不会自动跑 CI，需手动 `gh workflow run CI --ref main`，并确认 run 的 headSha 等于推送的提交。
  - 提交信息以 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` 结尾；提交前跑 `bash scripts/check-secrets.sh`。
- **制品**：utils 合入 main 且 CI 全绿后，从 main 用 `~/.config/kellen-github/observability-20261106/run-maven-release.py <日志> :publish` 发布，只发根项目。不在 main 上时只 `publishToMavenLocal`。
- **运行态**：9 个服务由用户在 IDEA 里启停；读控制台需要 Debug 方式启动。不用 IDEA MCP 的 `execute_run_configuration`。
- **时间与台账**：时间写新加坡时间。台账放在 utils 的 `.superpowers/sdd/2026-12-01-utils-auth-attachment-and-canary-binding/progress.md`，用 executing-plans 的工作区脚本生成。

## Review Focus

1. **异步请求与 ASYNC 派发**：ai 的对话流（SSE）一类请求会再派发一次。要求：
   - 认证不会再做一次，业务上下文不会再查一次；
   - 请求结束后，线程上的灰度和流量治理上下文为空。
   - 对应测试：任务 2 `asyncDispatchDoesNotResolveAgainAndLeavesNoContext`。
2. **ERROR 派发**：控制器抛异常、转到 `/error` 时，同样不能再认证一次，也不能留下上下文。对应测试：任务 2 `errorDispatchDoesNotResolveAgainAndLeavesNoContext`。
3. **取缓存与 `resolve` 的路由一致**：同一请求里，选缓存键用的路由，必须等于 `resolve` 调用时 `CanaryContext` 里的标签。对应测试：任务 3 `cacheRouteMatchesTheRouteSeenByResolve`。
4. **滚动升级混跑**：2.1.1 和 2.1.2 的实例同时读写 Redis 时，新旧格式的键必须不同，而且 `bumpVersion` 对两路都生效。对应测试：任务 3 `newKeyFormatDiffersFromTheOldFormat`、`bumpVersionInvalidatesEveryRoute`。
5. **懒引用与服务自己的 filter**：
   - `init = false` 的引用第一次使用时同样拿到排除项；
   - 服务写了 `dubbo.consumer.filter=-kellenConsumerRetry` 时，它与排除项同时生效。
   - 对应测试：任务 1 `lazyReferenceGetsTheExclusions`、`consumerLevelFilterIsKeptAlongsideExclusions`。

---

### Task 1: 关掉 Dubbo 自带的认证传递

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/SecurityPropagationExclusion.java`
- Create: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.config.ConfigPostProcessor`，内容一行：`kellenSecurityPropagationExclusion=com.kellen.config.dubbo.SecurityPropagationExclusion`
- Test: `utils/src/test/java/com/kellen/config/dubbo/SecurityPropagationTripleIntegrationTest.java`
- Test: `utils/src/test/java/com/kellen/config/dubbo/SecurityPropagationExclusionTest.java`

**Interfaces:**
- Produces:
  - `@Activate public class SecurityPropagationExclusion implements ConfigPostProcessor`
  - `static final String CONSUMER_EXCLUSIONS = "-authenticationPrepare,-contextHolderParametersSelectedTransfer"`
  - `static final String PROVIDER_EXCLUSIONS = "-authenticationResolver,-authenticationExceptionTranslator"`
  - `static String append(String filter, String exclusions)`

- [ ] **Step 1: 先写集成测试，看它失败。**
  - 照 `ConsumerRetryTripleIntegrationTest` 的搭法（真实 Triple、进程内、每例新建 `FrameworkModel`），写 `SecurityPropagationTripleIntegrationTest#consumerCallCarriesNoAuthenticationAttachment`。
  - 调用端线程的 `SecurityContextHolder` 放一个合成的 `FleetAuthenticationToken`（`Jwt.withTokenValue("synthetic-token")`，用户 `u1`）。
  - 调用提供方测试桩，桩在方法里记下 `RpcContext.getServerAttachment().getAttachment("security_authentication_context")`。
  - 断言为 null；`finally` 里清掉 `SecurityContextHolder`。
- [ ] **Step 2: 运行。**
  - Run: `./gradlew :test --tests com.kellen.config.dubbo.SecurityPropagationTripleIntegrationTest`
  - Expected: FAIL，附件不为 null（Dubbo 自带集成正在传）。
- [ ] **Step 3: 写单元测试 `SecurityPropagationExclusionTest`。**
  - `append(null, X)` 与 `append("", X)` 等于 `X`。
  - `append("-kellenConsumerRetry", X)` 等于 `"-kellenConsumerRetry," + X`。
  - `append("-authenticationPrepare", CONSUMER_EXCLUSIONS)` 里每一项恰好出现一次。
  - 对同一个值连续 `append` 两次，结果不变。
  - `postProcessReferConfig` 把 `ReferenceConfig#getFilter` 改成 `append(原值, CONSUMER_EXCLUSIONS)`。
  - `postProcessServiceConfig` 对 `ServiceConfig` 用 `PROVIDER_EXCLUSIONS`。
  - `extensionIsActivatedBySpi`：新建 `FrameworkModel` 的模块里，`getActivateExtension(URL.valueOf("configPostProcessor://"), (String[]) null)` 含本类。
- [ ] **Step 4: 运行。**Run: `./gradlew :test --tests com.kellen.config.dubbo.SecurityPropagationExclusionTest`；Expected: 编译失败，类不存在。
- [ ] **Step 5: 实现类并登记 SPI。**
  - 类的 Javadoc 写清三点：为什么排这四个；依据 RFC 9700 §4.9.3，以及 OWASP 的身份传递速查表；身份改走 `resolve(userId)` 或令牌交换。
- [ ] **Step 6: 补两条组件测试（Review Focus 5），写在 `SecurityPropagationExclusionTest` 里。**
  - `lazyReferenceGetsTheExclusions`：建一个 `init = false`、`lazy = true` 的直连引用（参照 `FleetSecurityContextDroppedConnectionTest` 的引用写法），第一次 `get()` 后，引用参数里的 `reference.filter` 含 `CONSUMER_EXCLUSIONS`。
  - `consumerLevelFilterIsKeptAlongsideExclusions`：`ConsumerConfig#setFilter("-kellenConsumerRetry")` 之后，最终的 `reference.filter` 里两者都在；按该 URL 取激活的 `ClusterFilter`，不含 `ConsumerRetryClusterFilter`，也不含 `ContextHolderAuthenticationPrepareFilter`。
  - `activatedFiltersExcludeOnlySpringSecurityOnes`：消费端激活列表不含 `ContextHolderAuthenticationPrepareFilter`、`ContextHolderParametersSelectedTransferFilter`，仍含 `DubboCanaryClusterFilter`、`ConsumerRetryClusterFilter`、`UnprocessedRequestFilter`、`DubboContextPropagationFilter`；提供端不含 `ContextHolderAuthenticationResolverFilter`、`AuthenticationExceptionTranslatorFilter`。
- [ ] **Step 7: 运行。**
  - Run: `./gradlew :test --tests com.kellen.config.dubbo.*`
  - Expected: PASS，含 Step 1 的集成测试。
- [ ] **Step 8: 提交。**`git commit -m "feat(dubbo): 关掉 Dubbo 自带的 Spring Security 认证传递"`（正文写依据，结尾带 Co-Authored-By）。

### Task 2: 灰度授权在认证之前写入

**Files:**
- Create: `utils/src/main/java/com/kellen/config/web/CanaryRequestContext.java`
- Create: `utils/src/main/java/com/kellen/config/web/CanaryGrantBindingFilter.java`
- Modify: `utils/src/main/java/com/kellen/config/web/ReqInterceptor.java`（`bindCanaryGrant`、`initTrafficGovernanceContext` 改为调用共用逻辑）
- Modify: `utils/src/main/java/com/kellen/config/web/ReqConfig.java`（加 `@Bean FilterRegistrationBean<CanaryGrantBindingFilter> canaryGrantBindingFilter()`）
- Test: `utils/src/test/java/com/kellen/config/web/CanaryGrantBindingFilterTest.java`
- Test: `utils/src/test/java/com/kellen/security/oauth2/FleetResourceServerCanaryBindingTest.java`
- 回归：`CanaryRequestTest`、`ReqInterceptorTraceTest`、`FleetResourceServerTest` 不改，必须全绿。

**Interfaces:**
- Produces:
  - `final class CanaryRequestContext`：
    - `record Check(boolean accepted, CanaryContext.Snapshot snapshot)`
    - `static Check check(HttpServletRequest request, TrafficGovernanceProperties.Canary config)`：没带授权头时，`accepted = !requireGrant`、`snapshot = null`；授权有效时，`accepted = true` 并带上快照；其余情况 `accepted = false`、`snapshot = null`。核验条件与现在的 `bindCanaryGrant` 逐条相同。
    - `static TrafficGovernanceContext.Snapshot trafficSnapshot(HttpServletRequest request, TrafficGovernanceProperties properties)`：流量治理关闭时返回 null；灰度标签取自调用时的 `CanaryContext.get()`。
  - `public class CanaryGrantBindingFilter extends OncePerRequestFilter`：
    - 构造方法 `(TrafficGovernanceProperties)`；
    - `public static final int ORDER = Ordered.HIGHEST_PRECEDENCE + 14`。
- Consumes: `CanaryGrant.verify(token, signingKey, now)`，`CanaryContext.get/set/clear`，`TrafficGovernanceContext.get/set/clear`。

- [ ] **Step 1: 先写 Spring Boot 测试，看它失败。**`FleetResourceServerCanaryBindingTest` 的搭法：
  - 照 `FleetResourceServerTest`：`FakeIssuer` 签令牌，`SecurityContextRpcService` 换成记录型桩，记下每次 `resolve` 时的 `CanaryContext.get()`、`TrafficGovernanceContext.get()`，以及调用次数。
  - 灰度配置照 `CanaryRequestTest#configureCanary`：开启，`requireGrant = true`，服务名与 `httpTag` 固定，签名密钥用 32 字节全零的测试值。
  - 请求必须按真实的过滤器注册顺序执行：用 `@AutoConfigureMockMvc` 或等价做法，把全部 `FilterRegistrationBean` 和安全链都挂上。不能像 `FleetResourceServerTest` 那样只挂安全链。
  - 先写 `validGrantIsBoundBeforeResolve`：有效令牌 + 有效授权 + 请求头 `X-Traffic-Lane: blue` 时，`resolve` 那一刻 `CanaryContext` 的标签等于 `httpTag`，`TrafficGovernanceContext` 的泳道是 `blue`，响应 200。
- [ ] **Step 2: 运行。**
  - Run: `./gradlew :test --tests com.kellen.security.oauth2.FleetResourceServerCanaryBindingTest`
  - Expected: FAIL，`resolve` 时 `CanaryContext` 为 null。
- [ ] **Step 3: 写其余用例。**`FleetResourceServerCanaryBindingTest`：
  - `invalidGrantIsNotBoundAndStillForbidden`：签名不对或已过期时，`resolve` 时为 null，响应 403。
  - `missingRequiredGrantIsStillForbidden`：带令牌、不带授权，响应 403。
  - `noTokenNoGrantIsStillUnauthorized`：响应 401。
  - `contextsAreEmptyAfterTheRequest`：请求返回后，测试线程上两种上下文都为空。
  - `canaryBindingRunsBeforeSecurityAndAfterObservation`：注册 Bean 的顺序等于 `CanaryGrantBindingFilter.ORDER`，小于 `SecurityFilterProperties.DEFAULT_FILTER_ORDER`（-100），大于 `Ordered.HIGHEST_PRECEDENCE + 1`；派发类型只有 REQUEST。
  - `asyncDispatchDoesNotResolveAgainAndLeavesNoContext`（Review Focus 1）：测试控制器返回 `Callable`，一次请求里 `resolve` 只调用一次，结束后上下文为空。
  - `errorDispatchDoesNotResolveAgainAndLeavesNoContext`（Review Focus 2）：测试控制器抛异常，`resolve` 只调用一次，结束后上下文为空。
- [ ] **Step 4: 写单元测试 `CanaryGrantBindingFilterTest`。**用 `MockHttpServletRequest` 和 `MockFilterChain`，在链里记下当时的上下文：
  - `validGrantIsVisibleInsideTheChain`
  - `absentOrInvalidGrantBindsNothingAndDoesNotReject`：响应状态仍是 200，链被调用。
  - `previousContextsAreRestored`：进入前先放一个旧快照，返回后恢复它。
  - `trafficSnapshotTakesHeadersAndGrantTag`
- [ ] **Step 5: 运行两份新测试。**Expected: FAIL，类不存在，或断言失败。
- [ ] **Step 6: 实现。**
  - 抽出 `CanaryRequestContext`，`ReqInterceptor` 改为调用它，对外行为逐字不变。
  - 写 `CanaryGrantBindingFilter`。
  - `ReqConfig` 用 `FilterRegistrationBean` 注册：`setOrder(ORDER)`、`setDispatcherTypes(DispatcherType.REQUEST)`、`addUrlPatterns("/*")`。过滤器实例在注册方法里 `new` 出来。
  - Javadoc 写明：为什么必须排在安全链之前；只写入、不拒绝；与 ai-agent `AgentCanaryFilter`（+15）的先后。
- [ ] **Step 7: 运行。**
  - Run: `./gradlew :test --tests com.kellen.config.web.* --tests com.kellen.security.oauth2.*`
  - Expected: PASS，`CanaryRequestTest`、`ReqInterceptorTraceTest`、`FleetResourceServerTest` 也都通过。
  - 如果 Step 3 的派发用例显示 ASYNC 或 ERROR 派发会再次认证：给过滤器加上该派发类型，补清理用例，台账记 `Ruling:`。
- [ ] **Step 8: 提交。**`git commit -m "fix(canary): 灰度授权在认证之前写入，认证阶段的 Dubbo 调用按灰度路由"`

### Task 3: 业务上下文缓存按灰度和稳定分开

**Files:**
- Modify: `utils/src/main/java/com/kellen/security/oauth2/SecurityUserCache.java`
- Modify: `utils/src/main/java/com/kellen/security/oauth2/FleetJwtAuthenticationConverter.java`（`load` 里用 `SecurityUserCache.route(...)` 取路由并传给缓存）
- Modify: `utils/src/test/java/com/kellen/security/oauth2/SecurityUserCacheTest.java`
- Modify: `utils/src/test/java/com/kellen/security/oauth2/FleetJwtAuthenticationConverterTest.java`

**Interfaces:**
- Consumes：任务 2 保证认证时 `CanaryContext` 已写入。
- Produces：
  - `public SecurityContextResult get(String userId, String tenantId, String route, Supplier<SecurityContextResult> loader)`：`route` 不得为 null。三参数的旧版本删除。
  - `public static String route(String canaryTag)`
  - `static final String STABLE_ROUTE = "stable"`
  - `static final String CANARY_ROUTE_PREFIX = "canary-"`

- [ ] **Step 1: 写失败测试。**
  - `SecurityUserCacheTest`，沿用现有写法，用 Mockito 模拟 `StringRedisTemplate`：
    - `routesAreCachedSeparately`：同一用户、同一租户，`stable` 与 `canary-gray` 各加载一次；每一路的第二次都命中缓存。
    - `redisKeysCarryTheRouteSegment`：写入的键分别是 `fleet:security:ctx:stable:u1:0:t1` 和 `fleet:security:ctx:canary-gray:u1:0:t1`。
    - `newKeyFormatDiffersFromTheOldFormat`（Review Focus 4）：新键不等于 `fleet:security:ctx:u1:0:t1`。
    - `bumpVersionInvalidatesEveryRoute`（Review Focus 4）：`bumpVersion("u1")` 之后，两路都重新加载；版本键只自增一次。
    - `routeNeverCollidesWithTheVersionKey`：`route("v")` 等于 `canary-v`，对应的键不以 `fleet:security:ctx:v:` 开头。
    - 把现有用例改成新签名，路由用 `stable`，断言不变。
  - `FleetJwtAuthenticationConverterTest`，用真实的 `SecurityUserCache(null, Duration.ofSeconds(30))` 加计数型 `SecurityContextRpcService` 桩：
    - `canaryAndStableRequestsLoadSeparately`：同一 Jwt，在 `CanaryContext` 为 gray 时转换一次、为空时转换一次，加载两次；各再来一次，不再加载。
    - `cacheRouteMatchesTheRouteSeenByResolve`（Review Focus 3）：桩在 `resolve` 里记下 `CanaryContext` 的标签，等于选键时用的路由（gray 对应 `canary-gray`，空对应 `stable`）。
- [ ] **Step 2: 运行。**
  - Run: `./gradlew :test --tests com.kellen.security.oauth2.SecurityUserCacheTest --tests com.kellen.security.oauth2.FleetJwtAuthenticationConverterTest`
  - Expected: 编译失败，新签名还不存在。
- [ ] **Step 3: 实现。**改键的格式、加路由参数，转换器传路由。类的 Javadoc 写明键的格式、为什么分开，以及滚动升级期间新旧格式互不读取。
- [ ] **Step 4: 运行。**
  - Run: `./gradlew :test --tests com.kellen.security.oauth2.*`
  - Expected: PASS。
- [ ] **Step 5: 提交。**`git commit -m "fix(security): 业务上下文缓存按灰度和稳定分开"`

### Task 4: 文档、版本与 utils 全量验证

**Files:**
- Modify: `utils/build.gradle`（`version = '2.1.2'`）
- Modify: `utils/README.md`，加 2.1.2 一节：三处改动，以及“回滚就是退回 2.1.1”。
- Modify: `utils/docs/ai-coding/AUTH_SPEC.md`：
  - “缓存”一行改成新的键格式和路由段；
  - 写明灰度授权在认证之前写入（只写入、不拒绝）；
  - 写明 Dubbo 调用不带认证对象；
  - “服务间调用”表下注明：Dubbo 调用的服务身份与用户上下文校验另起设计。
- Modify: `utils/docs/ai-coding/RPC_API_CODING_SPEC.md`：新增一节“Dubbo 调用不带认证对象（2.1.2 起）”，写明身份走 `resolve(userId)` 或令牌交换，以及四个过滤器的排除。
- Modify: `utils/docs/ai-coding/UTILS_TOOL_CATALOG.md`：登记三个新类。

- [ ] **Step 1: 改文档与版本。**
- [ ] **Step 2: 全量验证。**依次跑 `./gradlew clean build`、`./gradlew publishToMavenLocal`、`bash scripts/check-secrets.sh`。Expected：全部通过。
- [ ] **Step 3: 网络测试连跑三轮。**
  - Run: `./gradlew :test --tests com.kellen.config.dubbo.* --tests com.kellen.security.oauth2.* --rerun`，跑三次。
  - Expected：三次都通过。
- [ ] **Step 4: 提交。**`git commit -m "docs: utils 2.1.2 文档与版本"`

### Task 5: utils 整体复查、合入、发布 2.1.2

- [ ] **Step 1: 整体复查。**
  - 按 `superpowers:executing-plans` 的 Final Review，对 `origin/main..codex/auth-attachment-canary-binding` 打复查包，派最强模型的全新审阅代理。附上本计划的 Review Focus 和台账里的 `Ruling:` 行。
  - Critical 与 Important 问题一轮修完，每条先写复现测试，看它失败再修；修完后全量测试要全绿。
- [ ] **Step 2: 合入。**
  - `git fetch`；远端前进了就 rebase，重跑 `./gradlew clean build`。
  - 然后 `git switch main && git merge --ff-only codex/auth-attachment-canary-binding && git push origin main`。
  - Expected：推送成功。
- [ ] **Step 3: 读回 CI。**用 `gh run list --commit <SHA>` 查到运行完成。Expected：success，headSha 一致。红了马上修。
- [ ] **Step 4: 发布。**
  - 发布前用 `~/.config/kellen-github/tools/maven-versions.py` 确认远程私库还没有 `com:utils:2.1.2`。
  - 从 main 跑 `run-maven-release.py`，gradle 参数用 `:publish`，只发根项目。traffic-canary（0.1.1）与 fleet-observability（0.1.4）不重发。
  - 用 `~/.config/kellen-github/tools/maven-readback.py` 读回 `com:utils:2.1.2`（含 test-fixtures 分类器），并确认两个子模块在远程私库里都在。
  - Expected：制品齐全，jar 与本地构建一致。
  - 删除本地短分支。

### Task 6: 8 个服务升级 utils 2.1.2

**Files（各仓库）:**
- `build.gradle`：服务版本，以及 utils 2.1.2。
- `.github/workflows/ci.yml`：utils 固定提交。
- 现状描述：今天改成 2.1.1 的那些行（AGENTS.md、README、VERSIONING_SPEC，rag 的 `docs/security-architecture-sync.md`）改成 2.1.2；rag README 的当前 Java 版本改成 1.4.8。按版本记的历史条目不动。

- [ ] **Step 1:** 每个仓库建分支，改上面三类内容。
- [ ] **Step 2:** 跑 `./gradlew clean build` 与 `bash scripts/check-secrets.sh`，并用 grep 确认现状描述里没有 2.1.1 了。Expected：都通过。
- [ ] **Step 3:** 提交，信息为 `chore(deps): 升 utils 2.1.2，关掉 Dubbo 认证附件、认证前写入灰度授权（<新版本>）`。然后合入、推送、读回 CI（user、message、ai 手动触发）、删分支。

### Task 7: 本机运行验证、收尾复查与交付

- [ ] **Step 1:** 请用户在 IDEA 里用 Debug 方式重启 9 个服务。
- [ ] **Step 2:** 趁缓存还冷，立即跑两遍 `python3 ~/.config/kellen-github/tools/run_chain_verify.py`。Expected：两遍 36 项全部通过。
- [ ] **Step 3: 读控制台**（交只读子代理按行提取，遮挡规则同上一份计划）。Expected：
  - 没有 `SecurityContextRpcService` 的 “No provider available after route”；
  - 没有 `FleetSecurityErrorHandler` 的 503；
  - user、rag 提供方没有 ObjectMapperCodec 0-23 告警。
- [ ] **Step 4（可选）:** Redis 里只按路由段统计业务上下文键的个数，不打印键名和值。Expected：新写入的键都带 `canary-kellen-local`。连不上 Redis 就记为未覆盖。
- [ ] **Step 5（可选）:** 请用户用浏览器登录 admin-web，打开 AI 页与站内信页。Expected：不出 503。
- [ ] **Step 6: 收尾复查。**把任务 6 在 8 个仓库的改动交给全新的审阅代理复查；有 Critical 或 Important 就修。
- [ ] **Step 7: 交付说明。**按 utils `docs/ai-coding/AI_ENGINEERING_GUARDRAILS.md` 写，包括：
  - 风险分级（认证与公共调用链路，高）、完成标准、测试证据、安全检查、风险与回滚；
  - 各仓库的提交与 CI、制品、运行验证结果、未覆盖项；
  - 台账里全部的 `Ruling:`，以及推迟处理的小问题。
