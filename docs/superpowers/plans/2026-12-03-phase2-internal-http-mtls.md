# 第二期：内部 HTTP mTLS Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** fleet 内部所有 HTTP 调用都走双向 TLS。网关到各服务、ai 直连 ai-agent、rag 到检索引擎、Prometheus 到各服务，调用方都出示 SPIFFE 证书。服务端按策略表的 HTTP 部分核对调用方身份；网关 7100 的浏览器入口不变。模式按 off → permissive → strict 切换，证书换新后两端都不用重启。

**Architecture:**
- **身份核心拆出来**：第一期的身份核心从 utils 主模块拆到新子项目 `fleet-identity`。它不依赖 Dubbo 和 Servlet，网关（WebFlux、不依赖 utils）也能用。
- **服务端**：`fleet-identity` 管 HTTP 策略、启动模式与证书包，并用 Spring Boot 的 `SslBundleRegistry` 在换证后从内存更新证书包。servlet 服务由 utils 在两条安全链里各加一个身份过滤器，网关由它自己的代码在管理端口上核对。
- **出站**：网关、utils 的内部 HTTP 客户端、rag 都用动态密钥管理器加新写的 `SpiffeTrustManager`，按目标服务的 SPIFFE ID 核对对端。内部客户端经 Spring Cloud LoadBalancer 加 Nacos 选实例。
- **非 Java 一端**：检索引擎由 Envoy 边车终止 TLS；引擎与 Prometheus 的证书由 OpenBao Agent 写盘。

**Tech Stack:**
- JDK 21、Gradle 9.9.1。
- Spring Boot 4.0.9：`SslBundleRegistrar`、`SslBundleRegistry#updateBundle`、`server.ssl.bundle`、`management.server.ssl.*`。
- Spring Security 7、Spring Cloud 2025.1.4：LoadBalancer、Gateway Server WebFlux 5.0.4 的 `HttpClientCustomizer`。
- SCA 2025.1.0.0：Nacos discovery，`spring.cloud.nacos.discovery.secure`。
- Netty 4.2.19（`SslContextBuilder#keyManager/trustManager`）、JDK `HttpClient`。
- OpenBao 2.7.3 与它的 Agent（`pkiCert`、`exec`）、Envoy（RBAC、文件型 SDS）、Prometheus v3.16（`tls_config`）。

**Spec:** `docs/superpowers/specs/2026-12-01-dubbo-service-identity-and-user-context-design.md`（第九轮，kellen-workspace `19ba910`；本计划只覆盖其中“第二期：内部 HTTP mTLS”）。第一期已于 2026-12-03 结项，utils 2.1.7，8 个服务以 strict 运行。

**批准：** 维护者 2026-12-03 17:14 选“新会话内联执行”，视为批准本计划，含开头 12 条取舍。执行方式：superpowers:executing-plans 在新会话内联执行，最后由全新上下文的子代理复查整个分支。

## 计划层面的取舍（相对设计稿，请维护者审）

依据都已核对官方文档或上游源码（12-03 调研）。实施时写进台账的 `Ruling:` 行。

1. **身份核心拆成子项目 `fleet-identity`**：
   - 原因：网关不依赖 utils；utils 以 `api` 带进 Dubbo 与 servlet starter，网关一引就会变成 servlet 应用。
   - 写法照 utils 已有的 `traffic-canary`、`fleet-observability` 子项目。
   - 信任域改用共用的 `fleet.security.trust-domain`（原 `fleet.security.rpc.trust-domain`），RPC 与 HTTP 都读它。
2. **服务端证书包由身份来源从内存更新，不靠文件监视**：
   - 设计稿写的是 `reload-on-update`。Spring Boot 4.0 的文件监视有 10 秒静默期。身份来源两次改名之间若隔了超过 10 秒，会先重建出“新私钥配旧证书”。
   - 改为用官方公共接口 `SslBundleRegistrar` 注册，换证后 `SslBundleRegistry#updateBundle` 成对更新。Tomcat 与 Netty 都注册了更新处理器。
3. **permissive 与 strict 的端口都用 `client-auth: want`，由应用层按实时模式拒绝**：
   - `client-auth` 在启动时定死；这样运行中 permissive ↔ strict 可以经 Nacos 互换，与第一期 RPC 一致。
   - 代价：strict 下没证书的连接能完成握手，再被应用回 403。
4. **身份核对用同一个过滤器加进 utils 的两条安全链（Actuator 链与资源服务器链），不用 `x509()`**：
   - `x509()` 会把证书当成认证主体，而这里的主体是用户令牌。
   - Spring Security 7 也没有按 URI SAN 取身份的内置提取器。
5. **出站一律用 `SpiffeTrustManager`（动态信任包加期望身份，不做主机名校验）**：
   - 证书只有 URI SAN 与 `<服务>.github-dev.internal`，不许 IP SAN，而调用方按 Nacos 实例 IP 连。
   - 做法同 java-spiffe 的 `SpiffeTrustManager`。
6. **内部 HTTP 客户端**：
   - 用 Spring Cloud LoadBalancer：网关解析 `lb://` 用的就是它；nacos-discovery 把它标为 optional，要自己引入。
   - 灰度照网关：在负载均衡之前把目标名改成 `<服务>-canary-<标签>`，并按 `CanaryContext` 给目标重签授权（与 Dubbo 灰度一样自动），选不到不回落。
   - 设计稿留给实施者的“LoadBalancer 还是直接用 Nacos 接口”按此定。
7. **网关**：
   - 出站：`HttpClientCustomizer` 装动态证书与只认信任域的 `SpiffeTrustManager`；每个请求在 `doOnRequest` 里按路由的稳定服务名核对对端，与第一期消费方建流前核对同一思路。
   - 主端口 7100 是浏览器入口，保持 HTTP；管理端口 17100 改 HTTPS，只许 prometheus、dev-tools。
8. **检索引擎由 Envoy 边车终止 TLS**：
   - 设计稿原写“引擎开启 TLS，续好后让引擎重新加载”。但 uvicorn 0.54、Hypercorn 0.18、Granian 2.8 都不把客户端证书交给应用（ASGI TLS 扩展没人实现），uvicorn 单进程也不热加载证书。
   - SPIFFE/SPIRE 官方对不懂 SPIFFE 的工作负载给的是 Envoy 方案：Envoy 按 URI SAN 做 RBAC，文件型 SDS 监视证书目录自动重载。
   - 引擎的调用方名单写在它的 Envoy 配置里（Envoy 读不到 Nacos）。
9. **Agent 管理的证书（引擎、Prometheus）按 OpenBao Agent 的续期时机**：源码约在 90% 寿命（87–93% 抖动）续期。Java 服务仍是 2/3。
10. **HTTP 的判定指标单独命名**：`fleet.http.identity.decisions`，不改第一期的 `fleet.rpc.identity.decisions`。
11. **ai 直连 ai-agent**：
    - 删掉 ai 的 `AiAgentCanaryRoute`、按 AgentCard 取地址的路由与 `ai.agent-client.canary.*`，改由内部客户端经 Nacos 发现 `ai-agent`。
    - `AgentCanaryFilter` 去掉“`public-base-url` 非空”的要求，并放行带授权的 `GET /api/agents/model`。直连后它也要按灰度走，否则会落到稳定实例。
    - AgentCard 地址不变。
12. **不在本期**：引擎到 rag-ocr 是同一编排内网、共享密钥，记入已知边界（同“中间件连接仍是明文”）。

## Global Constraints

- **范围**：
  - utils：新子项目 `fleet-identity`；主模块（`com.kellen.security.http.servlet`、`com.kellen.http.internal`、Dubbo 身份接线）；`ops/github-dev` 的 Nacos 模板、OpenBao Terraform、observability、`verify_configuration.py`；`docs/ai-coding`、README。
  - gateway、ai、ai-agent、rag（Java 与 `engine/`）改代码；user、message、ai-memory、mcp、report 只升级。
  - kellen-workspace：环境变量键、`manage-observed.py`、文档、本计划与台账。
  - NAS：引擎编排加 Envoy 与 OpenBao Agent，observability 编排加 OpenBao Agent。改编排前先备份；文件操作用临时容器；编排路径不打印。
  - 私有工具在 `~/.config/kellen-github/tools/`，不进 Git。
- **设计第二期的硬要求**：
  - 各服务 HTTP 端口（含管理端口）改 HTTPS，strict 下要求客户端证书。
  - 身份取对端证书的 URI SAN，按策略表的 HTTP 部分放行。
  - 原有的应用层认证（访问令牌、运维令牌 `actuatorReq`、客户端凭证令牌）全部保留，mTLS 是在它们之下多加的一层。
  - 浏览器入口不变。
- **模式（设计第二期末）**：

  | 模式 | 服务端 | 调用方 |
  |---|---|---|
  | `off` | 明文 HTTP，同现在 | 明文 |
  | `permissive` | HTTPS，客户端证书可选；没出示证书或身份不在白名单的只记录“本该拒绝” | HTTPS，带客户端证书，核对对端身份 |
  | `strict` | HTTPS，必须出示客户端证书；身份不在白名单就拒绝 | 同上 |

  - HTTP 的宽松模式不收明文：从 `off` 切到 `permissive` 时，调用方要同时改用 HTTPS。dev 里各服务、网关、Prometheus、引擎一起切。
  - 启动模式按 JVM 锁定，同第一期：
    - 启动时 off 的 JVM 一直是明文；
    - 启动时不是 off 的，运行中 permissive 与 strict 可经 Nacos 互换，改成 off 按 permissive 处理。
- **策略表的 HTTP 部分**（设计稿给的语义；键名是本计划定的，放 Nacos `FLEET_SECURITY/fleet-security-policy.yaml`）：

  ```yaml
  fleet:
    security:
      trust-domain: github-dev
      http:
        mode: off
        management-callers: [prometheus, dev-tools]
        default-callers: [gateway, dev-tools]
        routes:
          ai-agent-api: {service: ai-agent, paths: ["/api/agents/**"], callers: [gateway, ai, dev-tools]}
  ```

  - 管理路由指 Actuator 端点，用 Spring Boot 的 `EndpointRequest` 判定；独立管理端口上的请求都算管理路由。
  - 第三期再加 `user-token-endpoint`。
  - `dev-tools` 只出现在 dev（`github-dev` 命名空间）的策略里。
- **身份**：
  - `spiffe://github-dev/<服务名>`；新增 gateway、rag-engine、prometheus、dev-tools 四个身份。
  - 服务端证书带 DNS SAN `<名>.github-dev.internal`，不带 IP SAN；24 小时。
  - 灰度实例的身份仍是稳定服务名：`ai-agent-canary-<标签>` 出示 `spiffe://github-dev/ai-agent`。
- **失败即拒绝**：
  - strict 下没有证书或身份不符就拒绝，读不到证书不退回明文；
  - 出站核对不符就不发请求；
  - 身份只来自 TLS 握手验过的证书，不取请求头。
- **不设连接最长寿命**（设计已知边界）：换证书与收紧模式只对新连接生效。
- **其余照第一期**：
  - 主流规则：按 GitHub 多个主流项目的多数做法与官方文档、RFC；偏离写 `Ruling:` 并附依据。
  - 私钥、证书内容、令牌不进日志、Redis、Nacos、Git。
  - 不打印 IPv4 地址与 9 位以上数字串。
  - IDEA 运行配置不挂 JVM 参数；重启用 IDEA MCP 的 Debug 停止加按名启动，不传覆盖参数。
- **Git 与发布**：
  - 开工、提交前、推送前 `git fetch`，远端前进就 rebase、重跑验证；不强推。
  - 新功能分支用 `codex/` 前缀（kellen-workspace `AGENTS.md`），完整交付 main 后清理。
  - 推送后读回精确提交的 CI；user、ai、message 手动触发 CI。
  - utils 发版用 `./gradlew :publish` 只发根项目，子项目各自发（版本没变的子项目再发会被私服 409 挡下）；发布前后用 `maven-probe.py` 与 `maven-readback.py`。
- **版本**：
  - utils 2.2.0：新子项目、配置键迁移、新功能，按 `VERSIONING_SPEC.md` 评估。
  - `com:fleet-identity:1.0.0`。
  - gateway、ai、ai-agent、rag 各升次版本；其余服务升补丁版本；检索引擎 0.5.0。

## Review Focus

1. **长连接跨过换证书**：ai → ai-agent 的 SSE 流、网关到服务的 keep-alive 连接，换证书时照常；之后的新连接用新证书。任务 4 加测试 `connectionsOpenedBeforeRotationKeepWorkingAndNewOnesSeeTheNewCertificate`。
2. **灰度实例按稳定服务名核对**：内部客户端与网关遇到 `<服务>-canary-<标签>` 实例，期望身份仍是 `<服务>`；身份写成灰度名就拒绝。任务 6 加 `canaryInstanceIsVerifiedAgainstTheStableServiceIdentity`，任务 8 加 `canaryRouteExpectsTheStableServiceIdentity`。
3. **独立管理端口**（网关 17100、ai-agent 17310）：同样 HTTPS 加客户端证书，只许 prometheus、dev-tools，运维令牌照旧。任务 4 加 `separateManagementPortUsesTheIdentityBundleWithWantClientAuth`，任务 5 加 `managementRouteOnASeparatePortOnlyAcceptsManagementCallers`。
4. **启动 off 的 JVM 被推成 strict**：端口仍是明文，身份过滤器不启用，不能半开；启动非 off、运行中推成 off，按 permissive 处理。任务 3 加 `startupOffStaysOffWhenNacosLaterSaysStrict`，任务 4 加 `aJvmThatStartedOffServesPlainHttp`。
5. **运维探测在 strict 下的表现**：没证书的请求握手照常完成、得到 403，不是连接失败；`manage-observed.py` 与私有工具的断言按此改。任务 5 加 `strictWithoutClientCertificateIs403AfterTheHandshake`，任务 14 改断言。

---

### Task 1: `fleet-identity` 子项目：身份核心迁出 utils 主模块

**Files:**
- Create：
  - `utils/fleet-identity/build.gradle`：照 `traffic-canary`，`java-library` 加 `maven-publish`，`group = 'com'`、`version = '1.0.0'`，带 `java-test-fixtures`。
  - `utils/fleet-identity/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports`。
  - `utils/fleet-identity/src/main/resources/META-INF/spring.factories`：失败分析器。
- Move（`git mv`，包名不变）：
  - `utils/src/main/java/com/kellen/security/identity/**`（含 `openbao/`）→ `utils/fleet-identity/src/main/java/com/kellen/security/identity/**`。
  - 对应测试 → `utils/fleet-identity/src/test/java/...`。
  - `TestPki`、`FakeIdentitySource`、`MutableClock`、`ManualScheduler` → `utils/fleet-identity/src/testFixtures/java/com/kellen/security/identity/`。
- Create：`fleet-identity/src/main/java/com/kellen/security/identity/SecurityMode.java`、`SecurityStartupModes.java`、`FleetWorkloadIdentityAutoConfiguration.java`。
- Modify：
  - `utils/settings.gradle`：`include 'fleet-identity'`。
  - `utils/build.gradle`：`api project(':fleet-identity')`；测试用 `testImplementation(testFixtures(project(':fleet-identity')))`；bcpkix、spring-vault、httpclient5 挪到子项目（主模块别处仍用的保留）。
  - `utils/src/main/java/com/kellen/security/identity/FleetServiceIdentityAutoConfiguration.java` → 改名并挪到 `utils/src/main/java/com/kellen/config/dubbo/tls/FleetDubboIdentityAutoConfiguration.java`。
  - `FleetRpcSecurityEnvironmentPostProcessor.java`、`RpcSecurityProperties.java`、`FleetRpcSecurityPolicyAutoConfiguration.java`：信任域改读 `fleet.security.trust-domain`。
  - `utils/ops/github-dev/nacos/FLEET_SECURITY/fleet-security-policy.yaml`：加 `fleet.security.trust-domain`；旧键留到任务 15 删。

**Interfaces:**
- Consumes：第一期的 `WorkloadIdentitySource`、`RenewingWorkloadIdentitySource`、`IdentityProperties`、`OpenBaoCertificateAuthorityClient`、`IdentityMetrics`。
- Produces：
  - `enum SecurityMode { OFF, PERMISSIVE, STRICT }`：
    - `static SecurityMode parse(String value)`：空值为 `OFF`，其余不分大小写。
    - `static SecurityMode effective(SecurityMode startup, SecurityMode live)`：语义同第一期 `RpcSecurityMode#effective`。
  - `final class SecurityStartupModes`，按链路名（`"rpc"`、`"http"`）记 JVM 启动模式：
    - `static void record(String link, SecurityMode mode)`：每个链路先记先得；
    - `static Optional<SecurityMode> of(String link)`；
    - `static boolean anyNotOff()`；
    - `static void resetForTests()`。
  - `@AutoConfiguration class FleetWorkloadIdentityAutoConfiguration`：
    - 条件：`SecurityStartupModes.anyNotOff()`。
    - 照第一期的启动检查产出 `WorkloadIdentitySource` bean：`start()`，关闭时 `close()`。
    - 必填：`spring.application.name`、`fleet.security.trust-domain`、`fleet.security.identity.{directory, bundle.sha256, openbao.uri}`。
    - 不引用任何 Dubbo、servlet 类型。
  - utils `FleetDubboIdentityAutoConfiguration`：只在 RPC 启动模式不是 off 时生效。注入 `WorkloadIdentitySource`，装 `DubboIdentityBridge`，订阅换证后 `ConsumerSslContextRefreshPatch.refreshAll`。
  - `FleetRpcSecurityEnvironmentPostProcessor`：锁定 RPC 启动模式时另调 `SecurityStartupModes.record("rpc", …)`。

- [ ] **Step 1: 写失败的测试**

```java
// fleet-identity
class FleetWorkloadIdentityAutoConfigurationTest {   // 由第一期 FleetServiceIdentityAutoConfigurationTest 迁来，原用例照旧
    @Test void startsForHttpDemandAlone() {          // 只记 http=permissive，没有 rpc
        SecurityStartupModes.record("http", SecurityMode.PERMISSIVE);
        runner.run(ctx -> assertThat(ctx).hasSingleBean(WorkloadIdentitySource.class));
    }
    @Test void noDemandCreatesNoIdentity() { runner.run(ctx -> assertThat(ctx).doesNotHaveBean(WorkloadIdentitySource.class)); }
    @Test void readsTheSharedTrustDomainKey() { /* 只配 fleet.security.trust-domain：身份为 spiffe://github-dev/user */ }
}
class FleetIdentityClasspathTest {
    @Test void moduleRunsWithoutDubboOrServletOnTheClasspath() {
        assertThatThrownBy(() -> Class.forName("org.apache.dubbo.rpc.model.FrameworkModel")).isInstanceOf(ClassNotFoundException.class);
        assertThatThrownBy(() -> Class.forName("jakarta.servlet.Filter")).isInstanceOf(ClassNotFoundException.class);
    }
}
// utils：第一期全部 test 与 tlsTest 用例改用测试夹具后照旧通过；另加
class FleetDubboIdentityAutoConfigurationTest {
    @Test void rpcOffWithHttpOnInstallsNoDubboBridge() { /* rpc=off、http=permissive：有身份来源，DubboIdentityBridge.forModel 为空 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :fleet-identity:test :test --tests '*IdentityAutoConfiguration*'`
Expected: FAIL，子项目与新类型不存在。

- [ ] **Step 3: 实现**：按 Files 迁移；实现 Produces 列出的类型。`FleetWorkloadIdentityAutoConfiguration` 的条件用自定义 `Condition` 读 `SecurityStartupModes`。

- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew clean build`（含 `:fleet-identity:test`、`:test`、`:tlsTest`）
Expected: PASS；utils 的 test 与 tlsTest 用例数不少于迁移前。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "refactor: 身份核心拆到 fleet-identity 子项目，信任域改用 fleet.security.trust-domain"
```

### Task 2: mTLS 基件：`SpiffeTrustManager` 与客户端 TLS 上下文

**Files:**
- Create：`utils/fleet-identity/src/main/java/com/kellen/security/mtls/SpiffeTrustManager.java`、`FleetTlsContexts.java`
- Test：`utils/fleet-identity/src/test/java/com/kellen/security/mtls/SpiffeTrustManagerTest.java`、`FleetTlsContextsTest.java`

**Interfaces:**
- Consumes：任务 1 的 `WorkloadIdentitySource`（`keyManager()`、`current().trustBundle()`）、`SpiffeId`。
- Produces：
  - `final class SpiffeTrustManager extends X509ExtendedTrustManager`：
    - 构造：`SpiffeTrustManager(Supplier<List<X509Certificate>> trustBundle, Predicate<SpiffeId> acceptedPeer)`。
    - 每次校验按当前信任包做 PKIX；信任包换了就重建底层 JDK 信任管理器。
    - 对端必须恰好一个 SPIFFE URI SAN，且被 `acceptedPeer` 接受，否则抛 `CertificateException`。
    - 带 `SSLEngine`/`Socket` 的重载不做主机名校验。
    - 服务端（`checkClientTrusted`）同样核对。
  - `final class FleetTlsContexts`：
    - `static SSLContext jdkClient(WorkloadIdentitySource source, Predicate<SpiffeId> acceptedServer)`；
    - `static io.netty.handler.ssl.SslContext nettyClient(WorkloadIdentitySource source, Predicate<SpiffeId> acceptedServer)`：`SslContextBuilder.forClient().keyManager(source.keyManager()).trustManager(new SpiffeTrustManager(...)).endpointIdentificationAlgorithm(null)`；
    - `static Predicate<SpiffeId> exactly(SpiffeId expected)`；
    - `static Predicate<SpiffeId> inTrustDomain(String trustDomain)`。
  - `fleet-identity` 引入 `compileOnly 'io.netty:netty-handler'`。测试另用 MockWebServer。

- [ ] **Step 1: 写失败的测试**

```java
class SpiffeTrustManagerTest {
    @Test void acceptsTheExpectedIdentityChainingToTheCurrentBundle() { tm.checkServerTrusted(chainOf("user"), "EC", engineConnectingTo("<ip 字面量>")); }
    @Test void rejectsAnotherServiceInTheSameTrustDomain() { assertThatThrownBy(() -> check(chainOf("rag"))).isInstanceOf(CertificateException.class); }
    @Test void rejectsAChainFromAnotherRoot() { assertThatThrownBy(() -> check(otherRoot.chainOf("user"))).isInstanceOf(CertificateException.class); }
    @Test void picksUpARotatedBundleWithoutBeingRebuilt() { bundle.set(List.of(newRoot)); check(newRoot.chainOf("user")); }
    @Test void hostnameIsNeverCheckedEvenWhenTheEngineAsksForHttpsEndpointIdentification() { /* engine.getSSLParameters().getEndpointIdentificationAlgorithm()=="HTTPS"，按 IP 连：通过 */ }
}
class FleetTlsContextsTest {   // 本机 MockWebServer，服务端要求客户端证书
    @Test void jdkClientPresentsTheCurrentCertificateAndVerifiesTheServer() { assertThat(status(get(serverAs("user"), exactly("user")))).isEqualTo(200); }
    @Test void serverWithTheWrongIdentityReceivesNoRequest() {
        assertThatThrownBy(() -> get(serverAs("rag"), exactly("user"))).hasRootCauseInstanceOf(CertificateException.class);
        assertThat(server.getRequestCount()).isZero();
    }
    @Test void nettyClientBehavesTheSame() { /* reactor-netty HttpClient.secure(nettyClient(...))：同上两条 */ }
    @Test void aNewConnectionAfterClientRotationPresentsTheNewCertificate() { /* 首个连接的客户端证书序列号与 rotate 后新连接的不同 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :fleet-identity:test --tests 'com.kellen.security.mtls.*'`
Expected: FAIL，类型不存在。

- [ ] **Step 3: 实现** Produces 列出的两个类。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，连跑三轮（`--rerun`）。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add fleet-identity && git commit -m "feat: SpiffeTrustManager 与客户端 TLS 上下文（动态证书、按 SPIFFE ID 核对、不做主机名校验）"
```

### Task 3: HTTP 安全策略与启动模式

**Files:**
- Create：`utils/fleet-identity/src/main/java/com/kellen/security/http/`
  - `HttpSecurityPolicy.java`、`HttpRoute.java`
  - `HttpSecurityPolicySource.java`、`HttpAccessPolicy.java`、`HttpAccessReason.java`、`HttpAccessDecision.java`
  - `HttpIdentityDecisions.java`
  - `FleetHttpSecurityEnvironmentPostProcessor.java`（本任务只做模式锁定，TLS 属性在任务 4）
  - `FleetHttpSecurityAutoConfiguration.java`
- Modify：`fleet-identity/src/main/resources/META-INF/spring.factories`（环境后处理器）、`AutoConfiguration.imports`
- Test：`utils/fleet-identity/src/test/java/com/kellen/security/http/HttpAccessPolicyTest.java`、`HttpSecurityPolicySourceTest.java`

**Interfaces:**
- Consumes：任务 1 的 `SecurityMode`、`SecurityStartupModes`、`SpiffeId`。
- Produces：
  - `record HttpRoute(String name, String service, List<String> paths, Set<String> callers)`。
  - `record HttpSecurityPolicy(SecurityMode mode, String trustDomain, Set<String> managementCallers, Set<String> defaultCallers, List<HttpRoute> routes)`：
    - 由 `static HttpSecurityPolicy bind(Environment environment)` 用 `Binder` 现绑；
    - 校验：调用方要能与信任域构成合法 SPIFFE ID，路由名唯一，路径能被 Spring `PathPatternParser` 解析。
  - `class HttpSecurityPolicySource`：
    - 不可变快照，`HttpSecurityPolicy current()`；
    - 监听 `EnvironmentChangeEvent`，键以 `fleet.security.http` 或 `fleet.security.trust-domain` 开头就整份重绑；
    - 不合法就保留上一份，并计 `fleet.http.identity.policy.updates{result=applied|rejected}`；
    - 启动模式不是 off 而策略不合法时启动失败。
  - `enum HttpAccessReason { ALLOWED, NO_IDENTITY, FOREIGN_TRUST_DOMAIN, CALLER_NOT_ALLOWED, SERVER_MISMATCH }`；`SERVER_MISMATCH` 只用于调用方一侧（出站核对对端不符）。
  - `record HttpAccessDecision(String route, HttpAccessReason reason, Optional<SpiffeId> peer)`，`boolean allowed()`。
  - `class HttpAccessPolicy(HttpSecurityPolicySource source)`：
    - `String routeOf(String service, String path, boolean managementRequest)`：管理请求为 `management`；否则取第一个 `service` 相符、`paths` 命中的路由名；都不中为 `default`。
    - `HttpAccessDecision check(String route, Optional<SpiffeId> peer)`。
    - `SecurityMode effectiveMode()`：`SecurityMode.effective(启动模式, 快照模式)`。
  - `final class HttpIdentityDecisions`：`static void record(String side, HttpAccessDecision decision, String result)`。
    - 指标 `fleet.http.identity.decisions{side=server|client, route, result=allowed|rejected|would_reject, reason}`，原因取小写。
    - 非 allowed 的记 WARN，只写链路、路由、调用方身份、原因。
  - `FleetHttpSecurityEnvironmentPostProcessor`：
    - 顺序在 ConfigData 之后；
    - 第一次运行时把 `fleet.security.http.mode` 记进 `SecurityStartupModes.record("http", …)`，之后刷新复用。

- [ ] **Step 1: 写失败的测试**

```java
class HttpAccessPolicyTest {
    @Test void defaultRouteAllowsOnlyTheDefaultCallers() {
        assertThat(policy.check(policy.routeOf("user", "/api/users/1", false), peer("gateway")).allowed()).isTrue();
        assertThat(policy.check("default", peer("rag")).reason()).isEqualTo(CALLER_NOT_ALLOWED);
    }
    @Test void namedRouteMatchesByServiceAndPath() {
        assertThat(policy.routeOf("ai-agent", "/api/agents/model", false)).isEqualTo("ai-agent-api");
        assertThat(policy.routeOf("ai", "/api/agents/model", false)).isEqualTo("default");
    }
    @Test void managementRequestsUseTheManagementCallers() { assertThat(policy.check(policy.routeOf("user", "/actuator/prometheus", true), peer("prometheus")).allowed()).isTrue(); }
    @Test void noCertificateIsNoIdentity() { assertThat(policy.check("default", Optional.empty()).reason()).isEqualTo(NO_IDENTITY); }
    @Test void foreignTrustDomainIsRejected() { assertThat(policy.check("default", Optional.of(SpiffeId.parse("spiffe://other/gateway"))).reason()).isEqualTo(FOREIGN_TRUST_DOMAIN); }
}
class HttpSecurityPolicySourceTest {
    @Test void removingARouteOrCallerTakesEffectAfterRefresh() { /* 推送删掉 ai-agent-api 的 ai：EnvironmentChangeEvent 后 ai 被拒 */ }
    @Test void invalidPushKeepsThePreviousPolicyAndCountsRejected() { assertThat(counter("rejected")).isEqualTo(1.0); }
    @Test void startupOffStaysOffWhenNacosLaterSaysStrict() { assertThat(SecurityStartupModes.of("http")).contains(SecurityMode.OFF); }
    @Test void invalidPolicyFailsStartupWhenTheStartupModeIsNotOff() { /* ApplicationContextRunner：hasFailed */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :fleet-identity:test --tests 'com.kellen.security.http.*'`
Expected: FAIL，类型不存在。

- [ ] **Step 3: 实现** Produces 列出的类型与注册。`fleet-identity` 引入 `compileOnly 'org.springframework.cloud:spring-cloud-context'`（`EnvironmentChangeEvent`）与 `compileOnly 'org.springframework:spring-web'`（`PathPatternParser`）。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add fleet-identity && git commit -m "feat: HTTP 安全策略、启动模式锁定与判定指标"
```

### Task 4: 服务端 TLS 接线：证书包、`client-auth: want` 与注册 `secure`

**Files:**
- Modify：`utils/fleet-identity/src/main/java/com/kellen/security/http/FleetHttpSecurityEnvironmentPostProcessor.java`
- Create：`utils/fleet-identity/src/main/java/com/kellen/security/http/FleetIdentitySslBundleRegistrar.java`
- Modify：`FleetHttpSecurityAutoConfiguration.java`（注册 registrar bean）
- Test：
  - `utils/fleet-identity/src/test/java/com/kellen/security/http/FleetHttpServerTlsTest.java`（`@Tag("tls")`，Tomcat）
  - `FleetHttpReactiveServerTlsTest.java`（`@Tag("tls")`，Netty）
  - `fleet-identity/build.gradle` 加与 utils 相同的 `tlsTest` 任务

**Interfaces:**
- Consumes：任务 1 的 `WorkloadIdentitySource#subscribe`；任务 3 的模式锁定。
- Produces：
  - `FleetHttpSecurityEnvironmentPostProcessor`：HTTP 启动模式不是 off 时，以**最高优先级**加属性源 `fleetHttpTls`：
    - `server.ssl.bundle=fleet-identity`、`server.ssl.client-auth=want`，除非 `fleet.security.http.server-tls=false`（网关用）。
    - `management.server.port` 已配且不同于 `server.port` 时，加 `management.server.ssl.bundle=fleet-identity`、`management.server.ssl.client-auth=want`。
    - 主端口走 TLS 时，加 `spring.cloud.nacos.discovery.secure=true`。
    - 显式配了 `server.ssl.enabled=false` 就启动失败，并写明原因。
  - `class FleetIdentitySslBundleRegistrar implements SslBundleRegistrar`（依赖 `WorkloadIdentitySource` bean，因而早于 Web 服务器建好，身份文件已就位）：
    - `registerBundles(SslBundleRegistry registry)`：按当前身份在内存建 PKCS12 密钥库（别名带叶子序列号）与信任库（信任包），注册为 `fleet-identity`；
    - 订阅换证：`registry.updateBundle("fleet-identity", bundleOf(renewed))`。

- [ ] **Step 1: 写失败的测试**

```java
@Tag("tls")
@SpringBootTest(webEnvironment = RANDOM_PORT)
class FleetHttpServerTlsTest {
    @Test void startupModePermissiveServesHttpsWithWantClientAuth() {
        assertThat(get(noClientCert(), "/probe").status()).isEqualTo(200);
        assertThat(get(clientCert("gateway"), "/probe").peerSeenByServer()).contains(id("gateway"));
    }
    @Test void aJvmThatStartedOffServesPlainHttp() { /* 启动 off，之后环境推 strict：仍是 http://，https 握手失败 */ }
    @Test void connectionsOpenedBeforeRotationKeepWorkingAndNewOnesSeeTheNewCertificate() {
        var kept = openKeepAlive();
        source.rotate("user");
        assertThat(kept.get("/probe").status()).isEqualTo(200);
        assertThat(newConnection().serverSerial()).isEqualTo(source.current().leaf().getSerialNumber());
    }
    @Test void separateManagementPortUsesTheIdentityBundleWithWantClientAuth() { /* management.server.port=随机：管理端口握手出示本服务证书 */ }
    @Test void nacosDiscoveryRegistersSecureInstances() { assertThat(env.getProperty("spring.cloud.nacos.discovery.secure")).isEqualTo("true"); }
    @Test void explicitlyDisabledServerSslFailsStartup() { /* server.ssl.enabled=false：启动失败，报错写明原因 */ }
}
@Tag("tls")
class FleetHttpReactiveServerTlsTest {
    @Test void nettyServerAlsoPicksUpTheRotatedBundle() { /* WebFlux 应用，同上“新连接见新证书” */ }
    @Test void mainPortStaysPlainWhenServerTlsIsDisabledButManagementPortIsTls() { /* fleet.security.http.server-tls=false：网关的形态 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :fleet-identity:tlsTest --tests 'com.kellen.security.http.*'`
Expected: FAIL，registrar 不存在，端口仍是明文。

- [ ] **Step 3: 实现** Produces 列出的行为。密钥库用 `KeyStore.getInstance("PKCS12")` 现建；证书包用 `SslBundle.of(SslStoreBundle.of(keyStore, password, trustStore))`，口令随机、只在内存。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，连跑三轮。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add fleet-identity && git commit -m "feat: HTTP 端口按身份证书走 TLS，client-auth want，换证后内存更新证书包"
```

### Task 5: utils：servlet 身份过滤器

**Files:**
- Create：`utils/src/main/java/com/kellen/security/http/servlet/HttpPeerIdentityFilter.java`、`HttpCallerIdentity.java`
- Modify：
  - `utils/src/main/java/com/kellen/security/config/ActuatorSecurityConfig.java`
  - `utils/src/main/java/com/kellen/security/oauth2/FleetResourceServerAutoConfiguration.java`
  - 两条链都在 HTTP 启动模式不是 off 时 `addFilterBefore(httpPeerIdentityFilter, SecurityContextHolderFilter.class)`。
- Test：`utils/src/test/java/com/kellen/security/http/servlet/HttpPeerIdentityTlsTest.java`（`@Tag("tls")`，用 `FakeIssuer` 签访问令牌）

**Interfaces:**
- Consumes：任务 3 的 `HttpAccessPolicy`、`HttpIdentityDecisions`；任务 4 的 TLS 端口；`FleetSecurityErrorHandler`（403 报文格式）。
- Produces：
  - `class HttpPeerIdentityFilter extends OncePerRequestFilter`：
    1. 从 `jakarta.servlet.request.X509Certificate` 取对端链，`SpiffeId.fromCertificate(chain[0])`。
    2. 定路由：管理请求用 `EndpointRequest.toAnyEndpoint().matches(request)`；请求落在独立管理端口上的也算管理。否则用 `policy.routeOf(spring.application.name, 请求路径, false)`。
    3. 判定后按 `effectiveMode()` 处理：
       - strict 不放行：交给 `FleetSecurityErrorHandler#handle`，回 403；
       - permissive 不放行：记 `would_reject` 后继续；
       - 放行：记 `allowed`，并把身份放进请求属性。
  - `final class HttpCallerIdentity`：`static Optional<SpiffeId> of(HttpServletRequest request)`。第三期令牌端点用它核对 `client_id`。

- [ ] **Step 1: 写失败的测试**

```java
@Tag("tls")
class HttpPeerIdentityTlsTest {   // 真实 Tomcat TLS 加 JDK 客户端
    @Test void permissiveWithoutClientCertificateIsAllowedAndRecordedAsWouldReject() {
        assertThat(get(noClientCert(), "/actuator/health").status()).isEqualTo(200);
        assertThat(decisions("server", "would_reject", "no_identity")).isEqualTo(1.0);
    }
    @Test void strictWithoutClientCertificateIs403AfterTheHandshake() {
        var response = get(noClientCert(), "/api/probe");
        assertThat(response.handshakeCompleted()).isTrue();
        assertThat(response.status()).isEqualTo(403);
    }
    @Test void strictCallerNotInTheRouteIs403() { assertThat(get(clientCert("rag"), "/api/probe").status()).isEqualTo(403); }
    @Test void gatewayIdentityStillNeedsAnAccessToken() {
        assertThat(get(clientCert("gateway"), "/api/probe").status()).isEqualTo(401);
        assertThat(get(clientCert("gateway"), "/api/probe", bearer(fakeIssuer.token())).status()).isEqualTo(200);
    }
    @Test void prometheusCanScrapeManagementButNotBusinessRoutes() {
        assertThat(get(clientCert("prometheus"), "/actuator/prometheus", actuatorToken()).status()).isEqualTo(200);
        assertThat(get(clientCert("prometheus"), "/api/probe", bearer(token)).status()).isEqualTo(403);
    }
    @Test void managementRouteOnASeparatePortOnlyAcceptsManagementCallers() { /* management.server.port 随机：gateway 证书 403，prometheus 200 */ }
    @Test void callerIdentityIsAvailableToTheApplication() { assertThat(probeController.lastCaller()).contains(id("gateway")); }
    @Test void liveSwitchFromPermissiveToStrictTakesEffectWithoutRestart() { /* 推送 http.mode=strict 后同一无证书请求变 403 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :tlsTest --tests 'com.kellen.security.http.servlet.*'`
Expected: FAIL，过滤器不存在。

- [ ] **Step 3: 实现**：Produces 列出的过滤器与接线。启动模式 off 时不注册过滤器，两条链不变。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，再跑 `./gradlew :test :tlsTest`。
Expected: PASS；第一期全部用例照旧通过。

- [ ] **Step 5: 提交**

```bash
git add src && git commit -m "feat: servlet 服务按策略表核对 HTTP 调用方身份（两条安全链）"
```

### Task 6: utils：内部 HTTP 客户端

**Files:**
- Modify：`utils/build.gradle`（`api 'org.springframework.cloud:spring-cloud-starter-loadbalancer'`）
- Create：`utils/src/main/java/com/kellen/http/internal/FleetInternalHttp.java`、`CanaryTargetResolver.java`、`FleetInternalHttpAutoConfiguration.java`
- Modify：`utils/fleet-observability/src/main/java/com/kellen/observability/fleet/TrafficRouteObservation.java`（加跳 `http_consumer`）
- Test：`utils/src/test/java/com/kellen/http/internal/FleetInternalHttpTest.java`（`@Tag("tls")`）

**Interfaces:**
- Consumes：
  - 任务 2 的 `FleetTlsContexts.nettyClient`、`jdkClient`、`exactly`；任务 3 的 HTTP 启动模式。
  - `CanaryContext.get()`、`CanaryGrant.issue(service, tag, expiresAt, signingKey)`、`TrafficGovernanceProperties.Canary#getSigningKey`。
  - Spring Cloud LoadBalancer（`ReactorLoadBalancerExchangeFilterFunction`、`LoadBalancerInterceptor`）。
- Produces：
  - `record CanaryTarget(String discoveryName, Optional<String> grantHeader)`。
  - `class CanaryTargetResolver`：`CanaryTarget resolve(String service)`。
    - 线程上有有效授权（标签 T、到期 E）时：返回 `service + "-canary-" + T`，以及 `CanaryGrant.issue(service, T, E, 签名钥)`；
    - 否则返回 `service` 与空；
    - 调用方传进来的授权头一律先剥掉。
  - `class FleetInternalHttp`，两个方法：
    - `WebClient.Builder webClient(String service)`；
    - `RestClient.Builder restClient(String service)`。
  - 两者共同的行为：
    - 基址 `https://<service>`；HTTP 启动模式 off 时用 `http://`。
    - 每个目标服务一个连接池，TLS 用 `exactly(spiffe://<信任域>/<service>)`。
    - 过滤器顺序：先按 `CanaryTargetResolver` 改主机名、设或删 `X-Traffic-Canary-Grant` 头，再交给 LoadBalancer。
    - 选不到实例就失败，不回落。
    - 调用方再按需叠加 `FleetOAuth2Clients#webClientFilter` 或 `#interceptor`。
    - 请求因握手时身份不符失败（原因链上有 `SpiffeTrustManager` 抛的 `CertificateException`）时，记 `HttpIdentityDecisions`（`side=client`、路由为目标服务名、原因 `server_mismatch`）。

- [ ] **Step 1: 写失败的测试**

```java
@Tag("tls")
class FleetInternalHttpTest {   // SimpleDiscoveryClient 登记稳定与灰度实例，各为一个出示指定身份的 TLS MockWebServer
    @Test void stableCallSelectsOnlyStableInstances() { call("ai-agent"); assertThat(canary.getRequestCount()).isZero(); }
    @Test void canaryContextSelectsOnlyTheCanaryInstancesAndResignsTheGrantForTheTarget() {
        withCanary("ai", "kellen-local", () -> call("ai-agent"));
        RecordedRequest request = canary.takeRequest();
        assertThat(CanaryGrant.verify(request.getHeader("X-Traffic-Canary-Grant"), key, now()).service()).isEqualTo("ai-agent");
        assertThat(stable.getRequestCount()).isZero();
    }
    @Test void noCanaryInstanceFailsWithoutFallingBackToStable() {
        assertThatThrownBy(() -> withCanary("ai", "missing", () -> call("ai-agent")));
        assertThat(stable.getRequestCount()).isZero();
    }
    @Test void canaryInstanceIsVerifiedAgainstTheStableServiceIdentity() { /* 灰度实例出示 ai-agent：通过；出示 ai-agent-canary-kellen-local：拒绝且请求数 0 */ }
    @Test void serverWithTheWrongIdentityReceivesNoRequest() { /* 实例出示 rag：失败，请求数 0 */ }
    @Test void restClientBehavesTheSame() { /* 上面五条里的前两条，用 restClient */ }
    @Test void offModeUsesPlainHttpThroughTheLoadBalancer() { /* 明文 MockWebServer：200 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :tlsTest --tests 'com.kellen.http.internal.*'`
Expected: FAIL，类型不存在。

- [ ] **Step 3: 实现** Produces 列出的类型与自动配置。`FleetInternalHttp` 只在有 `DiscoveryClient` 时生效。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，连跑三轮；再跑 `./gradlew :test :tlsTest`。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add build.gradle src fleet-observability && git commit -m "feat: 内部 HTTP 客户端（Nacos 加 LoadBalancer 选实例、灰度不回落、按目标服务核对身份）"
```

### Task 7: utils 2.2.0 与 fleet-identity 1.0.0：文档、Nacos 模板、配置核对与发布

**Files:**
- Modify：
  - `utils/ops/github-dev/nacos/FLEET_SECURITY/fleet-security-policy.yaml`：加 `http` 一节，`mode: off`，内容见 Global Constraints。
  - `utils/ops/github-dev/scripts/verify_configuration.py` 与 `ops/github-dev/tests/`：认新键；`http` 的调用方都要能构成合法 SPIFFE ID；路由名唯一。
  - `utils/README.md`（2.2.0 说明）、`docs/ai-coding/AUTH_SPEC.md`（“内部 HTTP mTLS”一节：接入、判定、排查、回滚）、`UTILS_TOOL_CATALOG.md`、`TESTING_SPEC.md`、`VERSIONING_SPEC.md`。
  - `utils/build.gradle`：`version = '2.2.0'`。
- Test：`ops/github-dev/tests/test_verify_configuration.py`

**Interfaces:**
- Consumes：任务 1–6。
- Produces：私有 Maven 上的 `com:fleet-identity:1.0.0` 与 `com:utils:2.2.0`（POM 依赖 `com:fleet-identity:1.0.0`）。

- [ ] **Step 1: 写失败的测试**：`test_http_policy_callers_must_be_valid_spiffe_names`、`test_http_route_names_are_unique`、`test_shared_trust_domain_key_is_present`。
- [ ] **Step 2: 跑测试，确认失败**

Run: `python3 -m pytest ops/github-dev/tests -q`
Expected: FAIL。

- [ ] **Step 3: 实现**：改模板、脚本与文档，版本号改 2.2.0。

- [ ] **Step 4: 全量验证**

Run: `python3 -m pytest ops/github-dev/tests -q`、`python3 ops/github-dev/scripts/verify_configuration.py`、`./gradlew clean build`
Expected: 全部 PASS。

- [ ] **Step 5: 合入、发布与读回**：
  1. 快进合入 main 并推送。
  2. `maven-probe.py fleet-identity 1.0.0` 与 `maven-probe.py utils 2.2.0` 都是 404。
  3. 发布：`./gradlew :fleet-identity:publish :publish`。
  4. `maven-readback.py fleet-identity 1.0.0 <fleet-identity 目录>`、`maven-readback.py utils 2.2.0 <utils 目录>` 都是 `READBACK OK`。
  5. 读回 utils 这次提交的 CI 为 success。

### Task 8: 网关：出站 mTLS、按路由核对上游身份、管理端口 HTTPS

**Files:**
- Modify：
  - `gateway/build.gradle`：`implementation 'com:fleet-identity:1.0.0'`；版本升次版本。
  - `gateway/src/main/resources/application-dev.yml`（及 test、prod）：导入 `optional:nacos:fleet-security-policy.yaml?group=FLEET_SECURITY&refreshEnabled=true`；`fleet.security.http.server-tls: false`。
- Create：`gateway/src/main/java/com/kellen/config/security/GatewayUpstreamTlsCustomizer.java`、`GatewayUpstreamIdentityFilter.java`
- Modify：`gateway/src/main/java/com/kellen/config/SensitiveEndpointBlockFilter.java`（管理端口加对端身份核对）
- Test：`gateway/src/test/java/com/kellen/config/security/GatewayUpstreamMtlsTest.java`、`GatewayManagementMtlsTest.java`

**Interfaces:**
- Consumes：
  - 任务 2 的 `FleetTlsContexts.nettyClient`、`inTrustDomain`；
  - 任务 3 的 `HttpAccessPolicy`、`HttpIdentityDecisions`；
  - 任务 4 的环境后处理器（只给管理端口上 TLS）；
  - 任务 1 的 `WorkloadIdentitySource`。
- Produces：
  - `class GatewayUpstreamIdentityFilter implements GlobalFilter, Ordered`：
    - 取 `GATEWAY_ROUTE_ATTR` 里路由本身 `lb://<服务>` 的主机作期望身份 `spiffe://<信任域>/<服务>`：灰度只改写 `GATEWAY_REQUEST_URL_ATTR`，路由本身不变，所以取到的总是稳定名，与过滤器先后无关；
    - 写进 Reactor Context 键 `GatewayUpstreamIdentityFilter.EXPECTED_PEER`。
  - `class GatewayUpstreamTlsCustomizer implements HttpClientCustomizer`，HTTP 启动模式不是 off 时：
    - `httpClient.secure(spec -> spec.sslContext(nettyClient(source, inTrustDomain(td))))`；
    - `.doOnRequest((request, connection) -> …)`：从 `SslHandler` 会话取对端 SPIFFE ID，与 Context 里的期望比对。不符就抛 `UpstreamIdentityMismatchException`，请求不发出、回 502，并记 `HttpIdentityDecisions`（`side=client`、路由为目标服务名、原因 `server_mismatch`）。
  - `SensitiveEndpointBlockFilter`：
    - 管理端口上的请求按 `management` 路由判定：调用方须在 `management-callers` 里；strict 拒、permissive 记 `would_reject`。
    - 原有的 `actuatorReq` 检查照旧；主端口逻辑不变。

- [ ] **Step 1: 写失败的测试**

```java
class GatewayUpstreamMtlsTest {   // 两个 TLS MockWebServer 作上游，SimpleDiscoveryClient 登记
    @Test void routeToAiReachesAnUpstreamPresentingAi() { assertThat(client.get().uri("/api/ai/x").exchange().expectStatus().isOk()); }
    @Test void upstreamWithTheWrongIdentityReceivesNoRequest() {   // lb://ai 的实例出示 rag
        client.get().uri("/api/ai/x").exchange().expectStatus().isEqualTo(502);
        assertThat(upstream.getRequestCount()).isZero();
    }
    @Test void canaryRouteExpectsTheStableServiceIdentity() { /* 带授权改写到 ai-canary-x，实例出示 ai：200 */ }
    @Test void browserEntryStaysPlainHttp() { /* 主端口是 http://，没有握手 */ }
}
class GatewayManagementMtlsTest {
    @Test void prometheusWithTokenCanScrape() { /* prometheus 证书加 actuatorReq：200 */ }
    @Test void strictRejectsOtherCallersOnTheManagementPort() { /* gateway 自己的证书或无证书：403 */ }
    @Test void permissiveRecordsWouldReject() { /* 无证书：200，would_reject/no_identity 计 1 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd gateway && ./gradlew test --tests 'com.kellen.config.security.Gateway*Mtls*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的类型与配置。依赖私有 Maven 上的 `com:fleet-identity:1.0.0`（任务 7 已发布）；IDEA 组合构建里自动换成源码。

- [ ] **Step 4: 跑测试，确认通过**

Run: `cd gateway && ./gradlew clean build`
Expected: PASS；网关原有用例照旧通过。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 网关出站 mTLS 并按路由核对上游身份，管理端口改 HTTPS"
```

### Task 9: ai 直连 ai-agent

**Files:**
- Modify：
  - `ai/src/main/java/com/kellen/agent/AiAgentClient.java`：用 `FleetInternalHttp#webClient("ai-agent")` 加 `FleetOAuth2Clients#webClientFilter("github-ai-agent")`；`patientAnalysisStream` 与 `model()` 都走它。
  - `ai/src/main/java/com/kellen/agent/AiAgentClientProperties.java`、`ai/src/main/resources/application-dev.yml`：删 `canary.*`。
  - `utils/ops/github-dev/nacos/DEFAULT_GROUP/ai-spring.yaml`：删路由用的 `ai.agent-registry.*`，AgentCard 读取若别处不用就一并删。
  - `utils/ops/github-dev/scripts/verify_configuration.py`：删对 `LOCAL_CANARY_GATEWAY_BASE_URL` 默认值的钉住。
  - `ai-agent/src/main/java/com/kellen/agent/security/AgentCanaryFilter.java`：去掉 `registry.publicBaseUrl().isBlank()` 条件；放行带授权的 `GET /api/agents/model` 与原有 `POST` 流接口。
  - ai、ai-agent 的 README 与版本号。
- Delete：`ai/src/main/java/com/kellen/agent/AiAgentCanaryRoute.java`；`NacosAiAgentRegistryClient` 若只用于路由也删。
- Test：`ai/src/test/java/com/kellen/agent/AiAgentClientTest.java`、`ai-agent/src/test/java/com/kellen/agent/security/AgentCanaryFilterTest.java`

**Interfaces:**
- Consumes：任务 6 的 `FleetInternalHttp`、`CanaryTargetResolver`；utils 的 `FleetOAuth2Clients#webClientFilter`。
- Produces：ai 不再读 AgentCard 地址，也不再调网关；ai-agent 的 AgentCard 地址与发布照旧，供外部客户端用。

- [ ] **Step 1: 写失败的测试**

```java
class AiAgentClientTest {   // 内部客户端换成登记好实例的测试替身
    @Test void streamGoesToTheDiscoveredAgentWithAnExchangedToken() { /* 请求到 ai-agent 实例，Authorization 为 token-exchange 的令牌 */ }
    @Test void canaryStreamAndModelBothGoToTheCanaryAgent() { /* CanaryContext(ai, kellen-local)：两类请求都到 ai-agent-canary-kellen-local，授权的 service 为 ai-agent */ }
    @Test void missingCanaryAgentFailsInsteadOfUsingStable() { /* 稳定实例请求数 0 */ }
    @Test void noGatewayUrlIsConfiguredAnyMore() { /* 绑定 ai.agent-client：只有 timeout 一项 */ }
}
class AgentCanaryFilterTest {
    @Test void modelRequestWithAValidGrantIsAccepted() { /* GET /api/agents/model，授权 service=ai-agent、标签相符：放行，CanaryContext 已设 */ }
    @Test void blankPublicBaseUrlNoLongerRejectsCanaryRequests() { /* public-base-url 为空：仍放行 */ }
    @Test void grantForAnotherServiceIsStillRejected() { /* service=ai：403 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd ai && ./gradlew test --tests 'com.kellen.agent.AiAgentClientTest'`；`cd ai-agent && ./gradlew test --tests 'com.kellen.agent.security.AgentCanaryFilterTest'`
Expected: FAIL。

- [ ] **Step 3: 实现**：按 Files 改。utils 里的 Nacos 模板与 `verify_configuration.py` 改动不属于制品，单独提交到 utils main，在任务 15 第 2 步发布 Nacos 之前合入。

- [ ] **Step 4: 跑测试，确认通过**

Run: 两个仓库各 `./gradlew clean build`。
Expected: PASS。

- [ ] **Step 5: 提交**：两个仓库各一笔，例如 `feat: ai 经内部 HTTP 客户端直连 ai-agent（灰度不回落）`。

### Task 10: rag → 检索引擎（Java 侧）

**Files:**
- Modify：`rag/src/main/java/com/kellen/rag/client/RagEngineClient.java`、`RagEngineProperties.java`；README 与版本号。
- Test：`rag/src/test/java/com/kellen/rag/client/RagEngineClientTlsTest.java`

**Interfaces:**
- Consumes：任务 2 的 `FleetTlsContexts.jdkClient`、`exactly`；任务 1 的 `WorkloadIdentitySource`（`ObjectProvider`，模式 off 时不存在）。
- Produces：
  - HTTP 启动模式不是 off 时，`HttpClient` 带 `sslContext(jdkClient(source, exactly(spiffe://<信任域>/rag-engine)))`；`rag.engine.base-url` 必须是 `https://`，否则启动失败。
  - off 时行为不变。

- [ ] **Step 1: 写失败的测试**

```java
class RagEngineClientTlsTest {
    @Test void retrievalReachesAnEnginePresentingRagEngine() { /* TLS MockWebServer 出示 rag-engine：200，请求带客户端证书 */ }
    @Test void engineWithTheWrongIdentityReceivesNoRequest() { /* 出示 rag：失败，请求数 0 */ }
    @Test void plainHttpBaseUrlIsRejectedWhenTheModeIsNotOff() { /* http:// 启动失败 */ }
    @Test void offModeKeepsTheCurrentPlainClient() { /* 明文：200 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd rag && ./gradlew test --tests 'com.kellen.rag.client.RagEngineClientTlsTest'`
Expected: FAIL。

- [ ] **Step 3: 实现**：按 Produces 改。

- [ ] **Step 4: 跑测试，确认通过**

Run: `cd rag && ./gradlew clean build`
Expected: PASS。

- [ ] **Step 5: 提交**：`feat: rag 调检索引擎改走 mTLS，按 rag-engine 身份核对`

### Task 11: OpenBao 身份、网关登记与工作区环境键

**Files:**
- Modify：
  - `utils/ops/github-dev/openbao/terraform/locals.tf`、`pki.tf`、`auth.tf`、`policies.tf`：
    - 加 gateway（同 8 个服务：证书认证加 AppRole）；
    - 加 rag-engine、prometheus（只给各自的 Agent 一个 AppRole）；
    - 加 dev-tools（本机 AppRole）。
    - 都是 24 小时；URI SAN 恰好 `spiffe://github-dev/<名>`；DNS SAN 只许 `<名>.github-dev.internal`；`allow_ip_sans=false`。
  - `kellen-workspace/scripts/service_runtime_environment.py`：身份三键也发给 gateway。
  - `kellen-workspace/docs/service-environment.md`；`kellen-workspace` 的测试。
- 私有：`~/.config/kellen-github/tools/bao_enroll.py`，支持 gateway 与 dev-tools 登记，以及为 Agent 生成 AppRole 凭据。
- Test：`kellen-workspace/tests/test_service_runtime_environment.py`（gateway 收得到身份键）；Terraform 用 `bao_terraform.py plan`。

**Interfaces:**
- Consumes：第一期的 Terraform 与 `bao_terraform.py`、`bao_enroll.py`。
- Produces：
  - OpenBao 角色 `gateway`、`rag-engine`、`prometheus`、`dev-tools`；
  - gateway 私有目录里的身份文件与 AppRole 凭据；
  - dev-tools 的 AppRole 凭据（`~/.config/kellen-github/pki/github-dev/dev-tools/approle.json`，0600）；
  - 两个 Agent 的 AppRole 凭据，放进 NAS 上对应编排的私有目录，用临时容器写入、0600。

- [ ] **Step 1: 写失败的测试**：`test_gateway_receives_identity_keys`。
- [ ] **Step 2: 跑测试，确认失败**

Run: `cd kellen-workspace && python3 -m pytest tests -q -k identity`
Expected: FAIL。

- [ ] **Step 3: 实现**：
  1. 改 workspace 键与文档。
  2. 改 Terraform：`bao_terraform.py plan` 只新增上述资源，不改不删已有资源；然后 `apply`。
  3. 登记：`bao_enroll.py gateway`、`bao_enroll.py dev-tools`，以及两个 Agent 的 AppRole。
- [ ] **Step 4: 核对**：
  - workspace 测试 PASS；
  - 每个新角色用自己的凭据签一张本角色证书成功；
  - 用 A 的令牌签 B 的角色被拒；
  - CSR 带 IP SAN 被拒。
  - 结果只记状态码与序列号前 16 位。
- [ ] **Step 5: 提交**：utils（Terraform）与 kellen-workspace 各一笔，推送并读回 CI。

### Task 12: 检索引擎：Envoy 边车终止 TLS

**Files:**
- Modify：`rag/engine/compose.nas.yaml`，在 compose profile `mtls` 下：
  - 加 `openbao-agent` 服务：rag-engine 身份，模板写 `/certs/{cert.pem,key.pem,ca.pem}`；
  - 加 `envoy` 服务：镜像锁定摘要，宿主端口 18091 绑原接口，转发到引擎容器内网的 8091；
  - 引擎本身不再映射宿主端口。
- Create：
  - `rag/engine/envoy/envoy.yaml.tmpl`、`rag/engine/envoy/render.py`（按 `RAG_ENGINE_TLS_MODE=permissive|strict` 渲染）；
  - `rag/engine/openbao-agent/agent.hcl.tmpl`。
- Modify：`rag/engine/README.md`、引擎版本 0.5.0。
- Test：`rag/engine/tests/test_envoy_config.py`

**Interfaces:**
- Consumes：任务 11 的 `rag-engine` 角色与 Agent 凭据；设计第二期“检索引擎”一条。
- Produces，Envoy 监听 TLS：
  - 证书走文件型 SDS（`watched_directory` 指向 `/certs`），Agent 换证后自动生效。
  - `validation_context` 信任 `ca.pem`。
  - strict 时 `require_client_certificate: true`，permissive 时 `false`。
  - RBAC 按 URI SAN 授权：

    | 路径 | 允许的身份 |
    |---|---|
    | `/v1/` 前缀 | `spiffe://github-dev/rag` |
    | `/metrics` | `spiffe://github-dev/prometheus` |
    | `/health` | rag、prometheus、dev-tools |

    permissive 用 `shadow_rules`，只计数、不拒绝。
  - 以 `forward_client_cert_details: SANITIZE_SET` 加 `set_current_client_cert_details: {uri: true}` 把调用方身份带给引擎（只记日志）。
  - 引擎原有的令牌校验（`azp` 为 `github-rag` 或 `github-prometheus`）照旧。

- [ ] **Step 1: 写失败的测试**

```python
def test_strict_requires_client_certificates(): assert rendered("strict")["...require_client_certificate"] is True
def test_permissive_uses_shadow_rules_only(): assert "rules" not in rbac("permissive") and "shadow_rules" in rbac("permissive")
def test_v1_only_allows_rag(): assert principals(rbac("strict"), "/v1/") == ["spiffe://github-dev/rag"]
def test_metrics_only_allows_prometheus(): ...
def test_certificates_come_from_a_watched_directory(): assert sds(rendered("strict"))["watched_directory"]["path"] == "/certs"
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd rag/engine && python3 -m pytest tests/test_envoy_config.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**：模板、渲染脚本、编排与 Agent 配置。Envoy 与 Agent 的镜像都锁定摘要，取实施时的最新稳定版。

- [ ] **Step 4: 跑测试，确认通过**：同 Step 2，再跑引擎原有测试。NAS 部署放到任务 15。
- [ ] **Step 5: 提交**：`feat: 检索引擎由 Envoy 边车终止 mTLS，按 SPIFFE 身份授权（0.5.0）`

### Task 13: Prometheus：HTTPS 抓取与自己的客户端证书

**Files:**
- Modify：
  - `utils/ops/github-dev/observability/render.py`：`targets.json` 增 `http_mtls: true` 时，每个 `fleet-<服务>` job 加 `scheme: https` 与 `tls_config`，内容为 `ca_file`、`cert_file`、`key_file`，以及 `server_name: <服务>.github-dev.internal`；引擎 job 用 `server_name: rag-engine.github-dev.internal`。
  - `utils/ops/github-dev/observability/compose.yaml`：加 `openbao-agent`（prometheus 身份，模板写 `/etc/prometheus/certs/`），Prometheus 只读挂载。
  - `README.md`、`targets.example.json`。
- Test：`utils/ops/github-dev/observability/tests/test_render.py`

**Interfaces:**
- Consumes：任务 11 的 `prometheus` 角色与 Agent 凭据。
- Produces：抓取配置。Prometheus 自 2.9 起每次握手读证书文件、文件变了就重建连接，不用重载命令。`actuatorReq` 与引擎的 `oauth2` 照旧。

- [ ] **Step 1: 写失败的测试**：`test_mtls_jobs_use_https_and_the_service_dns_name`、`test_engine_job_uses_the_engine_dns_name`、`test_plain_targets_unchanged_without_the_flag`。
- [ ] **Step 2: 跑测试，确认失败**

Run: `python3 -m pytest ops/github-dev/observability/tests -q`
Expected: FAIL。

- [ ] **Step 3: 实现**：按 Files 改。
- [ ] **Step 4: 跑测试，确认通过**：同 Step 2。部署放到任务 15。
- [ ] **Step 5: 提交**：`feat: Prometheus 改 HTTPS 抓取，证书由 OpenBao Agent 签发`

### Task 14: 开发工具身份与运维脚本

**Files:**
- 私有（`~/.config/kellen-github/tools/`，不进 Git）：
  - Create：
    - `dev_tools_cert.py`：本机生成密钥与 CSR，用 dev-tools 的 AppRole 登录，签 `pki/sign/dev-tools`；写 `pki/github-dev/dev-tools/{cert,key}.pem`（0600）；连 OpenBao 时核对 `spiffe://github-dev/openbao`。
    - `fleet_https.py`：给脚本用的 `ssl.SSLContext`，内容是 dev-tools 证书加信任包、`check_hostname=False`，握手后核对对端 URI SAN 等于目标服务。
  - Modify：
    - `chain-verify.py`：直连探测改 https 加 dev-tools，仍期望 401；另加“无证书期望 403”。
    - `fleet_metrics.py`、`identity_decisions.py`、`identity_negative.py`：Actuator 改 https 加 dev-tools。
    - `README.md`。
- kellen-workspace：`scripts/manage-observed.py`：健康与指标改 https 加 dev-tools；strict 下无证书的断言改为 403。配套测试同步改。

**Interfaces:**
- Consumes：任务 11 的 dev-tools 凭据；任务 5 的 403 行为。
- Produces：
  - 所有私有工具在三种模式下都能用。off 时退回 http，按 `fleet.security.http.mode` 的当前值判断，从 Nacos 读回或由参数给出。
  - 设计要求“脚本运行前先取一张新证书”：各工具开头检查 dev-tools 证书，剩余不足 1 小时就先调 `dev_tools_cert.py`。

- [ ] **Step 1: 写失败的测试**（kellen-workspace）：`test_manage_observed_uses_https_with_the_dev_tools_identity_when_mtls_is_on`、`test_missing_certificate_is_expected_to_be_403_in_strict`。
- [ ] **Step 2: 跑测试，确认失败**

Run: `cd kellen-workspace && python3 -m pytest tests -q -k observed`
Expected: FAIL。

- [ ] **Step 3: 实现**：按 Files 改。私有工具改完用 `python3 -I <工具> --help` 或空跑检查语法。
- [ ] **Step 4: 跑测试，确认通过**：同 Step 2。私有工具的实跑放到任务 15。
- [ ] **Step 5: 提交**：kellen-workspace 一笔；私有工具在 README 记变更。

### Task 15: 升级与模式切换（off → permissive → strict）

**Files:**
- Modify：
  - 8 个服务的 `build.gradle`（utils 2.2.0、版本号）与 CI 固定的 utils 检出提交，照第一期升级提交的改法。
  - gateway、ai、ai-agent、rag 已在任务 8–10 改过代码，这里只对齐 utils 版本与 CI。
  - Nacos `FLEET_SECURITY/fleet-security-policy.yaml`：`http.mode` 逐档改；最后删旧键 `fleet.security.rpc.trust-domain`。
  - 用 `utils/ops/github-dev` 的同步脚本发布，按 CAS 写入并读回。
  - NAS：引擎编排与 observability 编排。改前备份；文件操作用临时容器；编排路径不打印。

**Interfaces:**
- Consumes：任务 1–14 的全部产出。
- Produces：服务身份第二期上线。

- [ ] **Step 1: 发布前准备**：
  - 备份 Nacos `FLEET_SECURITY` 快照、两份 NAS 编排；
  - 8 个服务加网关各自 clean build；
  - `verify_configuration.py` PASS；
  - 推送并读回各提交 CI。
- [ ] **Step 2: off 下上线新版本**：
  - Nacos 发布带 `trust-domain` 与 `http.mode: off` 的策略；
  - 经 IDEA MCP 重启 9 个服务（网关也换新版）；
  - 全链路 `run_chain_verify.py` 36 行 OK，第一期反向用例照旧；
  - HTTP 端口仍是明文。
- [ ] **Step 3: 切 permissive，在同一个维护窗口里**：
  1. NAS：引擎以 profile `mtls`、`RAG_ENGINE_TLS_MODE=permissive` 起；Prometheus 以 `http_mtls: true` 重新渲染并重启；两个 Agent 写出证书。
  2. rag 的 `GITHUB_RAG_ENGINE_URL` 改 `https://`。
  3. Nacos `http.mode: permissive`。
  4. 重启 9 个服务。
  - 核对：
    - 全链路 36 行 OK；
    - Prometheus 全部目标 up；
    - `fleet_http_identity_decisions_total` 只有 `allowed`；出现 `would_reject` 就先查清来源再继续；
    - ai → ai-agent 直连，灰度两类请求都到灰度实例；
    - 引擎 `/v1` 经 rag 调通。
- [ ] **Step 4: 切 strict**：
  1. Nacos `http.mode: strict`，不用重启。
  2. 引擎换 `RAG_ENGINE_TLS_MODE=strict`，只重启 Envoy。
  - 核对：
    - 全链路 36 行 OK；
    - 反向用例：
      - 无证书 curl 任一服务端口 → 403；
      - rag 身份调 user 的业务路由 → 403；
      - prometheus 身份调业务路由 → 403；
      - 无证书连引擎 → 握手失败；
      - rag 以外的身份调引擎 `/v1` → 403。
    - 判定计数与原因相符。
- [ ] **Step 5: 收尾**：
  1. 从 Nacos 删 `fleet.security.rpc.trust-domain` 并读回，全链路再跑一遍。
  2. 第二天上午跨过一次续期后核对：
     - 服务端证书不重启就换新：新连接见新序列号；
     - 网关与内部客户端的出站证书已换；
     - 引擎与 Prometheus 由 Agent 续上；
     - 全链路仍 OK。
  3. 归档 Wiki，以“已提交推送 <hash>”为准。
