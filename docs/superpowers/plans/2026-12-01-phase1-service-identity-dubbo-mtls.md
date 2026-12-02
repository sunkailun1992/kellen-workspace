# 第一期：服务身份与 Dubbo mTLS Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 8 个服务之间的 Dubbo 调用全部走双向 TLS：服务凭 OpenBao 签的 SPIFFE 身份证书互认，提供方按接口白名单放行调用方，消费方建流前核对服务端身份；证书 24 小时、进程内自动换钥续期、两端不重启热换；按 off → permissive → strict 切到严格模式，发 utils 2.1.3。

**Architecture:** utils 加三层。最底层是与 Dubbo 无关的身份来源（`com.kellen.security.identity`）：身份文件、校验、CSR、续期调度、OpenBao 客户端（Spring Vault）、动态密钥管理器。中间是策略（`com.kellen.security.rpc`）：模式、调用方白名单、期望的服务端身份，每次调用读当前配置。最上层是 Dubbo 薄适配（`com.kellen.config.dubbo.tls`）：证书提供器、提供方身份过滤器、消费方期望过滤器与建流核对；三处过渡补丁集中在 `patch` 子包，各带上游问题、删除条件与守护测试。启动早期由环境后处理器按模式关掉 Netty 默认主机名校验并补 `dubbo.ssl.*`。安全策略放 Nacos 单独分组，服务账号对它只读。OpenBao 跑在 NAS 的 Docker 里，配置照 Keycloak 的先例用 Terraform 管理。

**Tech Stack:** JDK 21、Gradle 9.9.1、Spring Boot 4.0.9（`org.springframework.boot.EnvironmentPostProcessor`、`@ConfigurationProperties`）、Spring Cloud Alibaba（Nacos 配置导入与刷新）、Apache Dubbo 3.3.7（Triple；`CertProvider`、`Filter`、`ClientStreamFactory`）、Netty 4.2.19.Final、BouncyCastle `bcpkix-jdk18on`（CSR 与测试证书）、Micrometer（`Metrics.globalRegistry`）、JUnit 5、AssertJ；签发方 OpenBao 2.7.x（官方镜像，PostgreSQL 存储，static 封印），配置用 Terraform 与 `hashicorp/vault` provider；客户端 Spring Vault `spring-vault-core`（版本由 Spring Cloud 2025.1.4 的 BOM 管理）加 Apache HttpClient 5；集成测试用 Testcontainers 起 OpenBao。

**Spec:** `docs/superpowers/specs/2026-12-01-dubbo-service-identity-and-user-context-design.md`（维护者 2026-12-01 18:21 批准，12-02 09:07 批准第四轮修订，kellen-workspace d2b3dc7；本计划只覆盖其中“第一期：服务身份与 Dubbo mTLS”）

## Global Constraints

- 范围：
  - utils：主模块（新包见下）、`build.gradle`、`ops/github-dev`（Nacos 模板与脚本、OpenBao 部署模板与 Terraform、Keycloak 的 `openbao` 客户端）、`docs/ai-coding`、README。
  - 8 个服务（user、message、ai、ai-agent、ai-memory、rag、mcp、report）：升 utils、加 Nacos 导入。gateway 不用 Dubbo，第一期不改。
  - kellen-workspace：服务环境变量键与说明、本计划与台账。
  - NAS：OpenBao 与它的 Agent、OpenBao 用的 PostgreSQL 库（改编排前先备份；文件操作用临时容器；编排路径不打印）。Nacos：安全策略分组与服务账号权限。
  - 本机：离线根的密钥仪式；私有工具放 `~/.config/kellen-github/tools/`（不进 Git）；每日备份作业。
  - 不升级、不修改 Dubbo；不改现有 Dubbo 过滤器（`ConsumerRetryClusterFilter`、`DubboContextPropagationFilter`、`UnprocessedRequestFilter`、`SecurityPropagationExclusion`），只规定新过滤器排在它们前后的位置。
- 对 Dubbo 的定制要薄（设计“设计原则”5 条）：只用 Dubbo 的公共扩展点和它自己的配置键；补丁集中在一个包、各藏在一个小类后面，类注释写上游问题与删除条件，各有守护测试；不做连接最长寿命。
- 主流规则：实现选择以 GitHub 多个主流项目的多数做法与官方文档、RFC 为依据；偏离设计或主流做法，台账写 `Ruling:` 并附依据。
- 身份与证书（设计第一期第 1、2 节）：
  - 信任域 `github-dev`；身份 `spiffe://github-dev/<spring.application.name>`；恰好一个 URI SAN；另带 DNS SAN `<服务名>.github-dev.internal`；CN 取服务名；密钥用途 `digitalSignature`，扩展用途 `serverAuth` 与 `clientAuth`；EC P-256。
  - 证书 24 小时；寿命过 2/3 时续期，提前量是寿命 1/20 以内的随机抖动；失败每分钟重试，每次失败记 WARN；剩余不足 1/3 且仍失败记 ERROR。
  - 每次续期都换新密钥：本地生成密钥，凭当前证书经 OpenBao 证书认证登录，把 CSR 交给 `pki/sign/<服务名>`；证书已过期时改用 AppRole 登录。新证书先核对（恰好一个 URI SAN、身份相符、链到信任包）再用；先写临时文件再原子改名，然后通知订阅方。
  - 文件：`<私有目录>/<信任域>/bundle.pem`、`<私有目录>/<信任域>/<服务名>/cert.pem`（叶子加中间）、`<服务名>/key.pem`（PKCS#8）、`<服务名>/approle.json`（AppRole 凭据，只在 dev）；目录 0700、文件 0600；不进 Git、Nacos。
  - 启动检查（任一不满足就启动失败并写明原因）：证书缺失或已过期时，私有目录里有 AppRole 凭据就用它取新证书，没有或取不到就失败；私钥与证书匹配；链到信任包，信任包指纹与配置一致；恰好一个 URI SAN 且等于本服务身份。
- 模式（设计第一期第 6 节）：

  | 模式 | 提供方 | 消费方 |
  |---|---|---|
  | `off` | 明文，行为同现在 | 明文 |
  | `permissive` | TLS 与明文都收（`AuthPolicy.NONE`，客户端证书可选）；身份与白名单只记录“本该拒绝” | 走 TLS，核对服务端身份 |
  | `strict` | 只收 TLS 且要客户端证书（`AuthPolicy.CLIENT_AUTH`）；没有身份或不在白名单就拒绝 | 走 TLS，核对服务端身份 |

- 策略（设计第一期第 3 节）：`fleet.security.rpc.{mode, trust-domain, services}`；`services` 的键是接口全名，值有 `provider`（消费方期望的服务名）与 `callers`（提供方允许的服务名）。表里没有的接口：提供方拒绝所有调用方，消费方拒绝发起调用。Dubbo 框架自带接口（`org.apache.dubbo.` 开头）：信任域内任何已认证的服务都可以调、也都可以被调。白名单每次调用按当前配置判断。
- 失败即拒绝（设计反目标）：读不到证书不得退回明文；认不出调用方不得放行；身份只来自 TLS 握手验过的证书，不取请求头、附件、`tri-consumer-appname`、注册中心登记的应用名。
- 私钥、证书内容、令牌不进日志、Redis、Nacos、Git；拒绝日志只记链路、接口、调用方身份、原因。
- 测试稳定（utils `TESTING_SPEC.md`）：结果只由输入决定；不依赖真实时间（时钟与调度器可注入）、执行顺序、连接复用；偶发失败按缺陷处理。测试证书在测试运行时生成，私钥不提交。
- Git：utils 从最新 `origin/main` 的确定 SHA 建短分支 `codex/service-identity-phase1`，工作树放 外盘任务临时工作区下的 `service-identity-phase1/utils`；不在 IDEA 用的主检出里切分支。提交前、推送前 fetch；完整交付 main 后清理短分支；推送后读回精确提交的 CI。各服务仓库同样从最新 main 建短分支。
- 验证命令（utils `AGENTS.md`）：`./gradlew clean build`、`./gradlew publishToMavenLocal`、`bash scripts/check-secrets.sh`；改了公共 API 与认证，消费者 `./gradlew clean compileJava -x test`。版本从 main 发布时 `./gradlew publish`。
- 写计划时定的（执行时台账各记一条 `Ruling:`）：
  1. **包：**身份来源 `com.kellen.security.identity`；策略 `com.kellen.security.rpc`；Dubbo 适配 `com.kellen.config.dubbo.tls`；补丁 `com.kellen.config.dubbo.tls.patch`。依据：现有 `com.kellen.security.*` 管认证，`com.kellen.config.dubbo` 管 Dubbo 扩展。
  2. **顺序（Dubbo `@Activate` 的 order 越小越靠外、越先执行）：**
     - 证书提供器 `-1000`：在内置 `DubboCertProvider`（0）与 `SSLConfigCertProvider`（`Integer.MAX_VALUE - 10000`）之前。
     - 提供方身份过滤器 `-20_000`：在 `DubboContextPropagationFilter`（0）之前，没通过认证的调用不会绑定租户、数据源、事务号。
     - 消费方期望过滤器 `-20_000`。
     - 建流核对 `-200`：在内置 `http2`、`http3`、`adaptive` 建流工厂（缺省 0）之前。
  3. **消费方怎么知道本次调用的接口：**期望过滤器按 `invoker.getInterface()` 查出期望身份，放进线程局部变量，建流工厂读取后核对。依据：Dubbo 3.3.7 `TripleInvoker#doInvoke` 的一元、服务端流、双向流三条路径都在调用线程上同步执行 `TripleClientCall#start`，而 `start` 在同一线程里调各建流工厂（源码已读）。非 `off` 时取不到期望就拒绝。守护测试见任务 8。代价：Dubbo 改成异步建流时，守护测试失败，届时改为从调用元数据取接口。
  4. **宽松模式的消费方：**表里没有的接口记“本该拒绝”，期望改为“信任域内任意已认证身份”，照常调用；服务端身份与期望不符，两种模式都拒绝（不放宽对服务端的认证）。依据：设计里宽松模式只放宽授权判定、照常核对服务端身份。
  5. **运行中切换模式：**`off` 与非 `off` 之间要重启（补丁 1 与身份来源只在启动时装上）；`permissive` 与 `strict` 之间对新连接生效；启动时非 `off`、运行中改成 `off`，按 `permissive` 处理并记一次 WARN。依据：设计“模式的变化只影响新连接”，发布步骤每次改模式都重启。
  6. **`dubbo.ssl.*` 由环境后处理器在启动模式非 `off` 时补上，`off` 时不写。**依据：Dubbo `CertManager` 在前一个提供器返回空时落到下一个；`off` 时若配了 `dubbo.ssl.*`，内置 `SSLConfigCertProvider` 会接管并打开 TLS。
  7. **证书提供器在非 `off` 时取不到有效证书就抛异常，不返回空**（返回空同样会落到内置提供器，而它读证书失败会接受明文）。
  8. **身份桥按 `ApplicationModel` 安装，生产装缺省项。**依据：测试里一个 JVM 同时跑提供方与消费方、两个身份；实测代码也是按 `ApplicationModel` 取设置。
  9. **每台机器不同的值走 OS 环境变量，用 Spring 宽松绑定**：`FLEET_SECURITY_IDENTITY_DIRECTORY` 绑到 `fleet.security.identity.directory`；OpenBao 地址与信任包指纹见 Task 12。服务的 yml 不加占位符。
  10. **策略放 dataId `fleet-security-policy.yaml`、分组 `FLEET_SECURITY`，服务必需导入（不加 `optional:`）。**依据：可选导入读不到时模式缺省 `off`，严格环境里的提供方会以明文启动，违反“失败即拒绝”；必需导入读不到就启动失败。
  11. **TLS 集成测试单独跑：**打 JUnit 标签 `tls`，在新的 Gradle 任务 `tlsTest`（单独 JVM，启动时设 `io.netty.handler.ssl.defaultEndpointVerificationAlgorithm=NONE`）里执行；默认 `test` 排除该标签；`check` 依赖 `tlsTest`。依据：这个系统属性对整个 JVM 生效，混在普通测试里会让结果依赖执行顺序。
  12. **测试证书用 BouncyCastle 在测试里现生成**，不调 openssl 命令（实测代码的做法依赖本机命令）。
  13. **依赖：**`api 'org.bouncycastle:bcpkix-jdk18on:<版本>'`，版本与运行时类路径上已解析的 `bcprov-jdk18on` 相同（2026-12-01 解析为 1.85.2，执行时用 `./gradlew dependencies --configuration runtimeClasspath` 核对）。服务要在进程内生成 CSR，JDK 没有公开的 PKCS#10 接口。另加 `implementation 'org.springframework.vault:spring-vault-core'`（版本由 Spring Cloud BOM 管理，执行时用 `./gradlew dependencyInsight --dependency spring-vault-core` 核对）、`implementation 'org.apache.httpcomponents.client5:httpclient5'`（运行时已有 5.5.2，由 Spring Boot BOM 管理，这里显式声明），测试加 `testImplementation 'org.testcontainers:testcontainers'`。
  14. **版本 2.1.3：**新增功能缺省 `off`，现有消费者行为不变，按 `VERSIONING_SPEC.md` 补丁递增。
  15. **指标（注册在 `Metrics.globalRegistry`，标签值都是有限集合）：**
      - `fleet.rpc.identity.decisions`：标签 `side`（`provider`、`consumer`）、`service`（接口全名）、`result`（`allowed`、`rejected`、`would_reject`）、`reason`（见任务 2 的 `RpcAccessReason`，小写）。
      - `fleet.identity.certificate.remaining`：剩余寿命，秒。
      - `fleet.identity.renewals`：标签 `method`（`cert`：证书认证续期；`approle`：首次登记或过期后取证）、`result`（`success`、`failure`）。
      - `fleet.rpc.identity.consumer.refreshes`：补丁 3 每次刷新，标签 `result`。
  16. **拒绝的错误码：**提供方与消费方期望过滤器都抛 `RpcException(RpcException.FORBIDDEN_EXCEPTION, …)`；建流核对失败在 `createClientStream` 里抛，Dubbo 包成 `TriRpcStatus.INTERNAL`，统一重试归为 OTHER，不重试（`DubboFailureClassifier` 现状，任务 7、8 有测试钉住）。
  17. **连 OpenBao 的 HTTP 客户端用 Apache HttpClient 5**（`HttpComponentsClientHttpRequestFactory` 交给 Spring Vault）：关掉主机名校验（`NoopHostnameVerifier`），由信任管理器按信任包校验链，再要求服务器证书恰好一个 URI SAN 且等于 `spiffe://<信任域>/openbao`。依据：设计第一期第 2 节“各服务按信任包和这个身份核对 OpenBao”；HttpClient 5 能按客户端设置主机名校验，运行时类路径上已有 5.5.2。证书认证登录时 SSL 上下文带当前证书，AppRole 登录时不带；每次续期按当时的证书新建客户端（Spring Vault 文档没写换证后热重载）。
  18. **OpenBao 的配置照 Keycloak 的先例用 Terraform 管理**：放 `utils/ops/github-dev/openbao/terraform/`，provider `hashicorp/vault`，状态放仓库外的私有目录，由私有工具 `~/.config/kellen-github/tools/bao_terraform.py` 组装环境后运行。AppRole 的 `secret_id` 不进 Terraform（状态文件会存下它），由登记工具直接写进各服务的私有目录。依据：utils 现有 `ops/github-dev/keycloak/terraform`。provider 对 OpenBao 的兼容性先在 Task 13 第 1 步试跑；不兼容就停下记 `Ruling:`，改为脚本调 HTTP 接口。
  19. **秘密不进会话：**封印密钥、恢复密钥、root token、PostgreSQL 口令、`secret_id`、根私钥都由脚本直接写进 0600 文件（NAS 上用临时容器写），脚本只输出指纹与结果；要口令的步骤由维护者在自己的终端里输入；离线副本由维护者放进 1Password 与平时不插的移动盘，根私钥的口令只存 1Password（设计第一期第 2 节，维护者 12-02 定）。root token 只用于初始设置，管理登录配好后吊销。
  20. **OpenBao 的固定值：**镜像 `openbao/openbao` 的 2.7.x 最新补丁版，在 Task 5 选定并按摘要锁定，Task 13 部署用同一个；挂载 `pki`（PKI）、`cert`（证书认证）、`approle`（AppRole）、`oidc`（维护者登录）；审计 `file`；服务器身份 `spiffe://github-dev/openbao`，DNS SAN `openbao.github-dev.internal`，30 天；每个身份一个 PKI 角色、一个证书认证角色、一个 AppRole、一条 `<名>-sign` 策略，名字都用服务名。

## Review Focus

1. **运行中从 Nacos 删掉一个接口或一个调用方：**不重启就要生效。Spring Cloud 重绑定 `Map` 属性时可能留下旧条目，删掉的规则还在放行。任务 2 加测试 `removingAnInterfaceOrCallerTakesEffectAfterRefresh`。
2. **换证书时正在进行的调用：**补丁 3 关掉当前连接让它重连，在途调用不应失败；最多出现统一重试能透明重试的“未发出”。任务 9 加测试 `callsDuringConsumerRotationDoNotFail`。
3. **宽松模式下走 TLS 却不出示客户端证书：**`getPeerCertificates()` 会抛 `SSLPeerUnverifiedException`，要按“没有身份”记录“本该拒绝”，不能变成内部错误。任务 7 加测试 `tlsWithoutClientCertificateIsNoIdentityInPermissive`。
4. **同一 JVM 里有多个 `FrameworkModel` 与 `ApplicationModel`：**身份桥按模型取，补丁 3 要刷新全部模型的连接。任务 6、9 各加测试。
5. **启动时证书已过期、OpenBao 又连不上：**要在有限时间内启动失败并写明原因，不能挂住启动。任务 10 加测试 `expiredCertificateWithUnreachableAuthorityFailsFastWithReason`。

---

### Task 1: 依赖、SPIFFE 身份与测试证书工具

**Files:**
- Modify: `utils/build.gradle`（加 bcpkix、spring-vault-core、httpclient5、testcontainers 依赖；加 `tlsTest` 任务；默认 `test` 排除 `tls` 标签；`check` 依赖 `tlsTest`）
- Create: `utils/src/main/java/com/kellen/security/identity/SpiffeId.java`
- Create: `utils/src/test/java/com/kellen/security/identity/TestPki.java`
- Test: `utils/src/test/java/com/kellen/security/identity/SpiffeIdTest.java`、`TestPkiTest.java`

**Interfaces:**
- Produces:
  - `public record SpiffeId(String trustDomain, String path)`；`static SpiffeId parse(String value)`（不合法抛 `IllegalArgumentException`）；`static SpiffeId forService(String trustDomain, String serviceName)`；`String serviceName()`（路径恰好一段时返回该段，否则抛 `IllegalStateException`）；`static Optional<SpiffeId> fromCertificate(X509Certificate certificate)`（恰好一个 URI SAN 且是合法 SPIFFE ID 时有值，其余为空）；`toString()` 返回 `spiffe://<trustDomain><path>`。
  - 测试工具 `TestPki`：`static TestPki create(String trustDomain)`（根 CA 加中间 CA，中间 CA 带名字约束：URI 只许 `<trustDomain>`，DNS 只许 `<trustDomain>.internal`）；`IssuedIdentity issue(String serviceName, Duration lifetime)`；`IssuedIdentity issue(String serviceName, Instant notBefore, Instant notAfter)`；`IssuedIdentity issueWithUris(String commonName, List<String> uris)`；`TestPki otherRoot()`（另一套根，用于“别的根签的证书”）；`X509Certificate root()`。`IssuedIdentity` 是 record：`chain`（叶子加中间）、`privateKey`、`keyPair`；`void writeTo(Path directory)` 写出 `cert.pem`、`key.pem`；`TestPki#writeBundle(Path file)` 写 `bundle.pem`；`byte[] intermediatePemBundle()`（中间 CA 证书加私钥，只给 Task 5 的容器测试导入 OpenBao）。

- [ ] **Step 1: 写失败的测试**

```java
class SpiffeIdTest {
    @Test void parsesServiceIdentity() {
        assertThat(SpiffeId.parse("spiffe://github-dev/user")).isEqualTo(new SpiffeId("github-dev", "/user"));
        assertThat(SpiffeId.forService("github-dev", "ai-memory").toString()).isEqualTo("spiffe://github-dev/ai-memory");
        assertThat(SpiffeId.parse("spiffe://github-dev/ai-memory").serviceName()).isEqualTo("ai-memory");
    }
    @ParameterizedTest
    @ValueSource(strings = {"https://github-dev/user", "spiffe://GitHub-Dev/user", "spiffe://github-dev",
            "spiffe://github-dev/", "spiffe://github-dev/a//b", "spiffe://github-dev/user?x=1",
            "spiffe://github-dev/user#f", "spiffe://u@github-dev/user", "spiffe://github-dev:443/user",
            "spiffe://github-dev/../user", "spiffe://github-dev/us%20er"})
    void rejectsInvalidIds(String value) {
        assertThatThrownBy(() -> SpiffeId.parse(value)).isInstanceOf(IllegalArgumentException.class);
    }
    @Test void readsExactlyOneUriSanFromCertificate() {
        TestPki pki = TestPki.create("github-dev");
        assertThat(SpiffeId.fromCertificate(pki.issue("user", Duration.ofHours(24)).chain().get(0)))
                .contains(SpiffeId.parse("spiffe://github-dev/user"));
        assertThat(SpiffeId.fromCertificate(pki.issueWithUris("x", List.of("spiffe://github-dev/a", "spiffe://github-dev/b")).chain().get(0))).isEmpty();
        assertThat(SpiffeId.fromCertificate(pki.issueWithUris("x", List.of()).chain().get(0))).isEmpty();
        assertThat(SpiffeId.fromCertificate(pki.issueWithUris("x", List.of("https://github-dev/a")).chain().get(0))).isEmpty();
    }
}
class TestPkiTest {
    @Test void issuedLeafMatchesTheSpecProfile() throws Exception {
        TestPki pki = TestPki.create("github-dev");
        X509Certificate leaf = pki.issue("user", Duration.ofHours(24)).chain().get(0);
        assertThat(leaf.getSubjectX500Principal().getName()).isEqualTo("CN=user");
        assertThat(leaf.getSubjectAlternativeNames()).extracting(n -> n.get(1))
                .containsExactlyInAnyOrder("spiffe://github-dev/user", "user.github-dev.internal");
        assertThat(leaf.getExtendedKeyUsage()).containsExactlyInAnyOrder("1.3.6.1.5.5.7.3.1", "1.3.6.1.5.5.7.3.2");
        assertThat(leaf.getKeyUsage()[0]).isTrue();                       // digitalSignature
        assertThat(((ECPublicKey) leaf.getPublicKey()).getParams().getCurve().getField().getFieldSize()).isEqualTo(256);
    }
    @Test void jdkEnforcesTheTrustDomainNameConstraints() {
        TestPki pki = TestPki.create("github-dev");
        assertThatCode(() -> pkixValidate(pki, pki.issue("user", Duration.ofHours(24)))).doesNotThrowAnyException();
        assertThatThrownBy(() -> pkixValidate(pki, pki.issueWithUris("x", List.of("spiffe://other-domain/x"))))
                .isInstanceOf(CertPathValidatorException.class);
    }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.security.identity.SpiffeIdTest' --tests 'com.kellen.security.identity.TestPkiTest'`
Expected: FAIL，编译错误：`SpiffeId`、`TestPki` 不存在。

- [ ] **Step 3: 实现**
  - `build.gradle`：加依赖（见全局约束 13）；新增 `tlsTest`（`Test` 类型，`testClassesDirs`、`classpath` 取 `sourceSets.test`，`useJUnitPlatform { includeTags 'tls' }`，`systemProperty 'io.netty.handler.ssl.defaultEndpointVerificationAlgorithm', 'NONE'`，`maxParallelForks = 1`）；现有 `test` 改 `useJUnitPlatform { excludeTags 'tls' }`；`check` 加 `dependsOn tlsTest`。
  - `SpiffeId`：校验照 SPIFFE ID 标准：scheme 必须 `spiffe`；信任域只含小写字母、数字、`.`、`-`、`_`；不得有端口、用户信息、查询、片段；路径非空、各段非空、不是 `.` 或 `..`、只含字母数字与 `.-_`；总长不超过 2048。
  - `TestPki`：BouncyCastle `X509v3CertificateBuilder`、`JcaContentSignerBuilder("SHA256withECDSA")`；名字约束用 `NameConstraints` 扩展（URI 段用 `GeneralName.uniformResourceIdentifier`，值为信任域；DNS 段为 `<信任域>.internal`）。
  - 名字约束的结论：JDK 若连带单标签 URI 约束的链都建不起来，或不按它拒绝别的信任域，TestPki 与 Task 13 的中间 CA 都只加 DNS 约束，本测试改为断言 DNS 约束（DNS SAN `x.other.internal` 被拒），台账记 `Ruling:`（设计第一期第 2 节）。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add build.gradle src/main/java/com/kellen/security/identity/SpiffeId.java src/test/java/com/kellen/security/identity/
git commit -m "feat: SPIFFE 身份与测试证书工具，TLS 集成测试单独跑"
```

### Task 2: 安全策略：模式、白名单与期望身份

**Files:**
- Create: `utils/src/main/java/com/kellen/security/rpc/RpcSecurityMode.java`、`RpcSecurityProperties.java`、`RpcAccessPolicy.java`、`RpcAccessReason.java`、`CallerDecision.java`、`ServerExpectation.java`
- Test: `utils/src/test/java/com/kellen/security/rpc/RpcAccessPolicyTest.java`、`RpcSecurityPropertiesRefreshTest.java`

**Interfaces:**
- Consumes: Task 1 `SpiffeId`。
- Produces:
  - `enum RpcSecurityMode { OFF, PERMISSIVE, STRICT }`；`static RpcSecurityMode effective(RpcSecurityMode startup, RpcSecurityMode live)`（全局约束 5 的规则）。
  - `@ConfigurationProperties("fleet.security.rpc") class RpcSecurityProperties`：`RpcSecurityMode mode = OFF`；`String trustDomain`；`Map<String, ServiceRule> services`（setter 每次复制成新的 `LinkedHashMap`）；`ServiceRule { String provider; List<String> callers = List.of(); }`。
  - `enum RpcAccessReason { ALLOWED, NO_IDENTITY, FOREIGN_TRUST_DOMAIN, INTERFACE_NOT_IN_POLICY, CALLER_NOT_ALLOWED, NO_TLS, HANDSHAKE_FAILED, SERVER_MISMATCH, NO_EXPECTATION }`。
  - `record CallerDecision(boolean allowed, RpcAccessReason reason, Optional<SpiffeId> caller)`。
  - `sealed interface ServerExpectation`：`record Exact(SpiffeId id)`、`record AnyInTrustDomain(String trustDomain)`、`record NotInPolicy(String interfaceName)`。
  - `class RpcAccessPolicy`：构造 `RpcAccessPolicy(Supplier<RpcSecurityProperties> properties)`；`RpcSecurityMode liveMode()`；`CallerDecision checkCaller(String interfaceName, Optional<SpiffeId> peer)`；`ServerExpectation expectedServer(String interfaceName)`；`RpcAccessReason checkServer(ServerExpectation expectation, Optional<SpiffeId> actual)`（相符返回 `ALLOWED`）；`static boolean isFrameworkInterface(String interfaceName)`（`org.apache.dubbo.` 开头）。

- [ ] **Step 1: 写失败的测试**

```java
class RpcAccessPolicyTest {
    // 策略：SecurityContextRpcService provider=user callers=[ai, rag]；trust-domain=github-dev
    @Test void listedCallerIsAllowed() {
        assertThat(policy.checkCaller(SECURITY_CONTEXT, Optional.of(id("ai")))).isEqualTo(new CallerDecision(true, ALLOWED, Optional.of(id("ai"))));
    }
    @Test void rejectsByReason() {
        assertThat(policy.checkCaller(SECURITY_CONTEXT, Optional.empty()).reason()).isEqualTo(NO_IDENTITY);
        assertThat(policy.checkCaller(SECURITY_CONTEXT, Optional.of(SpiffeId.parse("spiffe://other/ai"))).reason()).isEqualTo(FOREIGN_TRUST_DOMAIN);
        assertThat(policy.checkCaller(SECURITY_CONTEXT, Optional.of(id("mcp"))).reason()).isEqualTo(CALLER_NOT_ALLOWED);
        assertThat(policy.checkCaller("com.kellen.rpc.Unknown", Optional.of(id("ai"))).reason()).isEqualTo(INTERFACE_NOT_IN_POLICY);
    }
    @Test void frameworkInterfacesAcceptAnyAuthenticatedServiceInTheTrustDomain() {
        assertThat(policy.checkCaller("org.apache.dubbo.metadata.MetadataService", Optional.of(id("mcp"))).allowed()).isTrue();
        assertThat(policy.checkCaller("org.apache.dubbo.metadata.MetadataService", Optional.empty()).reason()).isEqualTo(NO_IDENTITY);
        assertThat(policy.expectedServer("org.apache.dubbo.metadata.MetadataService")).isEqualTo(new AnyInTrustDomain("github-dev"));
    }
    @Test void expectedServerComesFromThePolicyTable() {
        assertThat(policy.expectedServer(SECURITY_CONTEXT)).isEqualTo(new Exact(id("user")));
        assertThat(policy.expectedServer("com.kellen.rpc.Unknown")).isEqualTo(new NotInPolicy("com.kellen.rpc.Unknown"));
        assertThat(policy.checkServer(new Exact(id("user")), Optional.of(id("rag")))).isEqualTo(SERVER_MISMATCH);
        assertThat(policy.checkServer(new AnyInTrustDomain("github-dev"), Optional.of(SpiffeId.parse("spiffe://other/x")))).isEqualTo(SERVER_MISMATCH);
    }
    @Test void effectiveModeFollowsTheRestartRule() {
        assertThat(RpcSecurityMode.effective(OFF, STRICT)).isEqualTo(OFF);
        assertThat(RpcSecurityMode.effective(STRICT, OFF)).isEqualTo(PERMISSIVE);
        assertThat(RpcSecurityMode.effective(PERMISSIVE, STRICT)).isEqualTo(STRICT);
    }
}
class RpcSecurityPropertiesRefreshTest {
    // ApplicationContextRunner + spring-cloud-context 的 ConfigurationPropertiesRebinder：
    // 改环境里的属性源后发布 EnvironmentChangeEvent，等同 Nacos 推送后的刷新
    @Test void removingAnInterfaceOrCallerTakesEffectAfterRefresh() {
        // 初始：两个接口，SecurityContextRpcService callers=[ai, rag]
        // 刷新后：只剩 SecurityContextRpcService，callers=[ai]
        assertThat(policy.checkCaller(SECURITY_CONTEXT, Optional.of(id("rag"))).reason()).isEqualTo(CALLER_NOT_ALLOWED);
        assertThat(policy.checkCaller(USER_RPC, Optional.of(id("message"))).reason()).isEqualTo(INTERFACE_NOT_IN_POLICY);
    }
    @Test void bindsBracketedInterfaceNames() {
        // fleet.security.rpc.services.[com.kellen.security.oauth2.SecurityContextRpcService].provider=user
        assertThat(properties.getServices()).containsKey("com.kellen.security.oauth2.SecurityContextRpcService");
    }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.security.rpc.*'`
Expected: FAIL，编译错误：策略类不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型。`RpcAccessPolicy` 不缓存：每次调用从 `Supplier` 取当前属性。`spring-cloud-context` 若不在 utils 的测试类路径上，以 `testImplementation` 加入（台账记 Ruling）。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/security/rpc/ src/test/java/com/kellen/security/rpc/
git commit -m "feat: 服务间调用的安全策略：模式、调用方白名单与期望身份"
```

### Task 3: 身份文件、校验与 CSR

**Files:**
- Create: `utils/src/main/java/com/kellen/security/identity/WorkloadIdentity.java`、`Pem.java`、`IdentityFileStore.java`、`WorkloadIdentityValidator.java`、`InvalidWorkloadIdentityException.java`、`CertificateSigningRequests.java`、`AppRoleCredential.java`
- Test: `utils/src/test/java/com/kellen/security/identity/IdentityFileStoreTest.java`、`WorkloadIdentityValidatorTest.java`、`CertificateSigningRequestsTest.java`

**Interfaces:**
- Consumes: Task 1 `SpiffeId`、`TestPki`。
- Produces:
  - `record WorkloadIdentity(SpiffeId id, List<X509Certificate> chain, PrivateKey privateKey, List<X509Certificate> trustBundle)`；`Instant notBefore()`、`Instant notAfter()`、`Duration lifetime()`；`byte[] chainPem()`、`byte[] privateKeyPem()`（PKCS#8）、`byte[] trustBundlePem()`。
  - `final class Pem`：`static List<X509Certificate> certificates(byte[] pem)`、`static PrivateKey privateKey(byte[] pem)`、`static byte[] encodeCertificates(List<X509Certificate>)`、`static byte[] encodePrivateKey(PrivateKey)`。
  - `class IdentityFileStore`：构造 `(Path root, String trustDomain, String serviceName)`；`Path bundleFile()`、`certificateFile()`、`privateKeyFile()`；`WorkloadIdentity load(SpiffeId expected)`（文件缺失抛 `InvalidWorkloadIdentityException(MISSING)`）；`void store(WorkloadIdentity identity)`：先写同目录临时文件（0600），`Files.move(…, ATOMIC_MOVE, REPLACE_EXISTING)`，先私钥后证书；目录缺失时建为 0700；`Path appRoleFile()`；`Optional<AppRoleCredential> loadAppRole()`（文件不存在为空；存在就解析 JSON 的 `role_id` 与 `secret_id`）。
  - `record AppRoleCredential(String roleId, String secretId)`：`toString()` 不输出 `secretId`。
  - `class InvalidWorkloadIdentityException extends RuntimeException`：`Reason reason()`；`enum Reason { MISSING, KEY_MISMATCH, UNTRUSTED_CHAIN, EXPIRED, NOT_YET_VALID, URI_SAN_COUNT, IDENTITY_MISMATCH, BUNDLE_FINGERPRINT_MISMATCH, INSECURE_PERMISSIONS }`。
  - `class WorkloadIdentityValidator`：`void validate(WorkloadIdentity identity, SpiffeId expected, Instant now)`；`void validatePermissions(IdentityFileStore store)`（目录不是 0700，或证书、私钥、`approle.json` 不是 0600，抛 `INSECURE_PERMISSIONS`）；`void validateBundle(List<X509Certificate> bundle, String expectedSha256)`（信任包里根证书 DER 的 SHA-256 十六进制小写不等于配置值，抛 `BUNDLE_FINGERPRINT_MISMATCH`；防止信任包文件被换掉）。链校验用 JDK `CertPathValidator`（PKIX，信任锚取信任包，关掉吊销检查），时间点用传入的 `now`。
  - `final class CertificateSigningRequests`：`static byte[] pem(KeyPair keyPair, SpiffeId id, String dnsName, String commonName)`（PKCS#10，`SHA256withECDSA`，扩展请求里恰好一个 URI SAN 与一个 DNS SAN）；`static KeyPair newKeyPair()`（EC `secp256r1`）。

- [ ] **Step 1: 写失败的测试**

```java
class IdentityFileStoreTest {
    @Test void storesAndLoadsWithPrivatePermissions(@TempDir Path root) {
        store.store(identity);                     // TestPki 签的 user
        assertThat(store.load(id("user"))).usingRecursiveComparison().isEqualTo(identity);
        assertThat(Files.getPosixFilePermissions(store.privateKeyFile())).isEqualTo(PosixFilePermissions.fromString("rw-------"));
        assertThat(Files.getPosixFilePermissions(store.certificateFile().getParent())).isEqualTo(PosixFilePermissions.fromString("rwx------"));
    }
    @Test void replacementIsAtomicAndLeavesNoTemporaryFiles(@TempDir Path root) {
        // 并发：一个线程反复 store(新证书)，另一个反复 load；每次读到的私钥都与同次读到的证书匹配
        assertThat(mismatchedReads).isZero();
        assertThat(Files.list(store.certificateFile().getParent())).extracting(p -> p.getFileName().toString())
                .containsExactlyInAnyOrder("cert.pem", "key.pem");
    }
    @Test void missingFilesAreReported(@TempDir Path root) {
        assertThatThrownBy(() -> store.load(id("user"))).isInstanceOf(InvalidWorkloadIdentityException.class)
                .extracting("reason").isEqualTo(MISSING);
    }
    @Test void readsTheAppRoleCredentialWithoutPrintingTheSecret(@TempDir Path root) {
        // approle.json：{"role_id":"r-1","secret_id":"s-1"}，0600
        assertThat(store.loadAppRole()).hasValueSatisfying(c -> {
            assertThat(c.roleId()).isEqualTo("r-1");
            assertThat(c.toString()).doesNotContain("s-1");
        });
    }
}
class WorkloadIdentityValidatorTest {
    // 各取一个 Reason：私钥换成另一把 → KEY_MISMATCH；otherRoot() 签的 → UNTRUSTED_CHAIN；
    // now 晚于 notAfter → EXPIRED；早于 notBefore → NOT_YET_VALID；两个 URI SAN → URI_SAN_COUNT；
    // 期望 rag 而证书是 user → IDENTITY_MISMATCH；目录 0755 → INSECURE_PERMISSIONS；
    // 信任包换成 otherRoot() 的根、指纹仍配原值 → BUNDLE_FINGERPRINT_MISMATCH；approle.json 为 0644 → INSECURE_PERMISSIONS
}
class CertificateSigningRequestsTest {
    @Test void csrCarriesExactlyTheIdentitySans() {
        PKCS10CertificationRequest csr = parse(CertificateSigningRequests.pem(keyPair, id("user"), "user.github-dev.internal", "user"));
        assertThat(csr.isSignatureValid(verifier(keyPair.getPublic()))).isTrue();
        assertThat(uriSans(csr)).containsExactly("spiffe://github-dev/user");
        assertThat(dnsSans(csr)).containsExactly("user.github-dev.internal");
        assertThat(csr.getSubject().toString()).isEqualTo("CN=user");
    }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.security.identity.*'`
Expected: FAIL，编译错误：新类型不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS（Task 1 的测试仍通过）。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/security/identity/ src/test/java/com/kellen/security/identity/
git commit -m "feat: 身份文件的原子存取、启动校验与 CSR"
```

### Task 4: 续期调度、身份来源与动态密钥管理器

**Files:**
- Create: `utils/src/main/java/com/kellen/security/identity/RenewalSchedule.java`、`CertificateAuthorityClient.java`、`CertificateAuthorityException.java`、`WorkloadIdentitySource.java`、`RenewingWorkloadIdentitySource.java`、`DynamicX509KeyManager.java`、`DynamicX509TrustManager.java`、`IdentityMetrics.java`
- Test: `utils/src/test/java/com/kellen/security/identity/RenewalScheduleTest.java`、`RenewingWorkloadIdentitySourceTest.java`、`DynamicManagersTest.java`

**Interfaces:**
- Consumes: Task 3 全部类型。
- Produces:
  - `final class RenewalSchedule`：`static Instant nextRenewal(Instant notBefore, Instant notAfter, RandomGenerator random)`：`notBefore + 寿命×2/3 − 抖动`，抖动在 `[0, 寿命/20]` 均匀取；`static final Duration RETRY_INTERVAL = Duration.ofMinutes(1)`。
  - `interface CertificateAuthorityClient`：`WorkloadIdentity renew(WorkloadIdentity current, KeyPair next)`（凭当前证书经证书认证登录，提交 `next` 的 CSR）；`WorkloadIdentity bootstrap(KeyPair next)`（凭私有目录里的 AppRole 凭据登录，提交 `next` 的 CSR）。
  - `class CertificateAuthorityException extends RuntimeException`：`Reason reason()`；`enum Reason { UNREACHABLE, LOGIN_DENIED, SIGN_DENIED, BAD_RESPONSE, NO_BOOTSTRAP_CREDENTIAL }`。
  - `interface WorkloadIdentitySource`：`WorkloadIdentity current()`；`AutoCloseable subscribe(Consumer<WorkloadIdentity> listener)`；`X509ExtendedKeyManager keyManager()`；`X509ExtendedTrustManager trustManager()`。
  - `class RenewingWorkloadIdentitySource implements WorkloadIdentitySource, AutoCloseable`：构造 `(IdentityFileStore store, SpiffeId expected, String dnsName, CertificateAuthorityClient authority, WorkloadIdentityValidator validator, Clock clock, ScheduledExecutorService scheduler, RandomGenerator random, IdentityMetrics metrics)`。
    - `void start()`：加载并校验；证书缺失（`MISSING`）或已过期（`EXPIRED`）时调 `bootstrap`，新证书校验通过才写入；`bootstrap` 失败就抛 `InvalidWorkloadIdentityException`，原因沿用 `MISSING` 或 `EXPIRED`，`getCause()` 是 `CertificateAuthorityException`；然后排第一次续期。
    - 每次续期：当前时刻早于 `notAfter` 调 `renew`，否则调 `bootstrap`（Mac 休眠跨过了到期）。新证书先 `validate`（恰好一个 URI SAN、身份相符、链到信任包、未过期），不符就丢弃、记 WARN、按失败处理。
    - `close()` 停调度。
  - `DynamicX509KeyManager`、`DynamicX509TrustManager`：每次握手从 `WorkloadIdentitySource#current()` 取证书与信任包。
  - `class IdentityMetrics`：`void remaining(Duration)`、`void renewal(String method, boolean success)`，`method` 是 `cert` 或 `approle`（指标名见全局约束 15）。

- [ ] **Step 1: 写失败的测试**

```java
class RenewalScheduleTest {
    @Test void renewsAtTwoThirdsMinusAtMostOneTwentiethOfTheLifetime() {
        Instant nb = Instant.parse("2026-12-01T00:00:00Z"), na = nb.plus(Duration.ofHours(24));
        assertThat(RenewalSchedule.nextRenewal(nb, na, fixed(0.0))).isEqualTo(nb.plus(Duration.ofHours(16)));
        assertThat(RenewalSchedule.nextRenewal(nb, na, fixed(0.999999))).isAfter(nb.plus(Duration.ofMinutes(16 * 60 - 72)));
    }
}
class RenewingWorkloadIdentitySourceTest {
    // 可控时钟与调度器（手动推进）；假 CertificateAuthorityClient 用 TestPki 签发，并记下每次调的是 renew 还是 bootstrap
    @Test void renewsAtTheScheduledTimeWithANewKeyAndTheSameSans() {
        assertThat(source.current().privateKey()).isNotEqualTo(oldKey);
        assertThat(source.current().id()).isEqualTo(oldId);
        assertThat(sanList(source.current().chain().get(0))).isEqualTo(sanList(oldLeaf));
        assertThat(authority.calls()).containsExactly("renew");
    }
    @Test void failedRenewalRetriesEveryMinuteAndWarnsEachTime() {
        // 假签发方先失败两次再成功：调度时间依次为 计划时刻、+1 分钟、+2 分钟；WARN 两条；renewals{method=cert,result=failure} == 2
    }
    @Test void errorWhenLessThanAThirdRemainsAndStillFailing() { /* 记一条 ERROR */ }
    @Test void subscribersAreNotifiedAfterTheFilesAreReplaced() {
        // 订阅方回调里读 store.load(...) 得到的就是新证书
    }
    @Test void missingOrExpiredAtStartBootstrapsWithAppRole() {
        // 两种起始状态各跑一次：authority.calls() == ["bootstrap"]；文件里是新证书；renewals{method=approle,result=success} == 1
    }
    @Test void expiredAtStartWithoutBootstrapCredentialFailsWithReason() {
        // 假签发方的 bootstrap 抛 NO_BOOTSTRAP_CREDENTIAL
        assertThatThrownBy(source::start).isInstanceOf(InvalidWorkloadIdentityException.class)
                .extracting("reason").isEqualTo(EXPIRED);
    }
    @Test void expiredWhileAsleepFallsBackToAppRole() {
        // 时钟直接推到 notAfter 之后再触发计划的续期：调的是 bootstrap，不是 renew
    }
    @Test void certificateWithTheWrongIdentityIsDiscarded() {
        // 假签发方返回 rag 的证书：current() 仍是旧证书；WARN 一条；1 分钟后重试
    }
}
class DynamicManagersTest {
    @Test void handshakeUsesTheCurrentCertificateWithoutRebuildingTheSslContext() {
        // 同一个 SSLContext：握手一次，换证书后再握手一次；对端两次看到的叶子证书序列号不同
    }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.security.identity.*'`
Expected: FAIL，编译错误：新类型不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型。调度只用注入的 `Clock` 与 `ScheduledExecutorService`，不直接调 `Instant.now()`。日志不打印证书与私钥内容，只打印身份、序列号、到期时间。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/security/identity/ src/test/java/com/kellen/security/identity/
git commit -m "feat: 身份来源：按寿命 2/3 加抖动换钥续期、过期改用 AppRole 取证、失败每分钟重试、动态密钥管理器"
```

### Task 5: OpenBao 客户端

**Files:**
- Create: `utils/src/main/java/com/kellen/security/identity/openbao/OpenBaoSettings.java`、`OpenBaoCertificateAuthorityClient.java`、`OpenBaoTlsClients.java`、`SpiffeServerTrustManager.java`
- Test: `utils/src/test/java/com/kellen/security/identity/openbao/SpiffeServerTrustManagerTest.java`、`OpenBaoCertificateAuthorityClientTest.java`（Spring 的 `MockRestServiceServer` 拦截 Spring Vault 发出的请求，按 Spring Vault 实际用的 `RestTemplate` 或 `RestClient` 绑定）、`OpenBaoContainerIT.java`（`@Testcontainers(disabledWithoutDocker = true)`，与现有 `KeycloakContainerIT` 同样做法）

**Interfaces:**
- Consumes: Task 3 `IdentityFileStore`、`AppRoleCredential`、`CertificateSigningRequests`、`WorkloadIdentity`、`Pem`；Task 4 `CertificateAuthorityClient`、`CertificateAuthorityException`。
- Produces:
  - `record OpenBaoSettings(URI uri, String pkiMount, String certAuthMount, String appRoleMount, SpiffeId serverIdentity, Duration connectTimeout, Duration readTimeout)`。
  - `final class SpiffeServerTrustManager extends X509ExtendedTrustManager`：构造 `(List<X509Certificate> trustBundle, SpiffeId expected)`；先用 PKIX（信任锚取信任包，不查吊销）校验链，再要求叶子恰好一个 URI SAN 且等于 `expected`，否则抛 `CertificateException`；只作客户端用，`checkClientTrusted` 一律抛异常。
  - `final class OpenBaoTlsClients`：`static ClientHttpRequestFactory forCertificateLogin(OpenBaoSettings settings, WorkloadIdentity current)`（SSL 上下文带当前证书与私钥）；`static ClientHttpRequestFactory anonymous(OpenBaoSettings settings, List<X509Certificate> trustBundle)`（不带客户端证书）。两者都用 `HttpComponentsClientHttpRequestFactory`、`NoopHostnameVerifier` 与 `SpiffeServerTrustManager`，超时取设置值（全局约束 17）。
  - `class OpenBaoCertificateAuthorityClient implements CertificateAuthorityClient`：构造 `(OpenBaoSettings settings, IdentityFileStore store, SpiffeId self, String dnsName, String commonName)`。
    - `renew(current, next)`：`ClientCertificateAuthentication` 登录 `auth/<certAuthMount>/login`（角色名为服务名）拿令牌 → `VaultPkiOperations.signCertificateRequest(<服务名>, csr, request)` → 吊销本次令牌（`auth/token/revoke-self`）。
    - `bootstrap(next)`：`store.loadAppRole()` 为空就抛 `NO_BOOTSTRAP_CREDENTIAL`，不发请求；否则 `AppRoleAuthentication` 登录 `auth/<appRoleMount>/login` → 同样签发 → 吊销令牌。
    - 签发请求：`common_name` 为服务名，`alt_names` 为 DNS 名，`uri_sans` 为身份，`ttl` 为 `24h`，`format` 为 `pem`，`exclude_cn_from_sans` 为 `true`（否则服务名会被加成一个 DNS SAN）。
    - 返回的 `WorkloadIdentity`：私钥是 `next` 的；链是叶子加返回的签发者链；信任包沿用 `store` 里的。
    - 错误映射：连接失败或超时 → `UNREACHABLE`；登录 4xx → `LOGIN_DENIED`；签发 4xx → `SIGN_DENIED`；响应缺字段或证书解析失败 → `BAD_RESPONSE`。异常信息不带令牌、`secret_id`、私钥。

- [ ] **Step 1: 写失败的测试**

```java
class SpiffeServerTrustManagerTest {
    @Test void acceptsTheExpectedServerIdentity() { /* TestPki.issue("openbao") → 不抛 */ }
    @Test void rejectsAnotherIdentityAnotherRootOrTwoUris() {
        // issue("user") → CertificateException；otherRoot().issue("openbao") → CertificateException；
        // issueWithUris("x", 两个 URI) → CertificateException
    }
}
class OpenBaoCertificateAuthorityClientTest {
    @Test void signRequestCarriesTheIdentityAndExcludesTheCommonNameFromSans() {
        // POST /v1/pki/sign/user：CSR 里恰好 URI SAN spiffe://github-dev/user 与 DNS SAN user.github-dev.internal；
        // 请求体 common_name=user、uri_sans=spiffe://github-dev/user、alt_names=user.github-dev.internal、ttl=24h、exclude_cn_from_sans=true
    }
    @Test void bootstrapWithoutCredentialFailsWithReason() { /* NO_BOOTSTRAP_CREDENTIAL，没有发出任何请求 */ }
    @Test void tokenIsRevokedAfterSigning() { /* 签发之后有一次 POST /v1/auth/token/revoke-self */ }
    @Test void errorsDoNotLeakSecrets() { /* 登录回 400 → LOGIN_DENIED；异常信息不含 secret_id 与令牌 */ }
}
@Tag("openbao")
@Testcontainers(disabledWithoutDocker = true)
class OpenBaoContainerIT {
    // 容器：openbao/openbao（本任务选定的摘要），开发模式，另加一个 TLS 监听，证书是 TestPki 签的 openbao；
    // 准备（用 root token 调 HTTP 接口）：pki 挂载导入 TestPki 的中间 CA；角色 user、rag；cert 认证信任 TestPki 的根，
    // 角色 user 限 URI SAN spiffe://github-dev/user；approle 角色 user；策略 user-sign 只许 pki/sign/user。
    @Test void bootstrapThenRenewWithCertificateLogin() { /* 先用 AppRole 取证，再用它做证书认证续期；两次私钥不同，身份相同 */ }
    @Test void cannotSignAnotherServicesRole() { /* user 的令牌签 pki/sign/rag → SIGN_DENIED */ }
    @Test void csrWithAnotherIdentityIsRejected() { /* user 角色签 spiffe://github-dev/rag → SIGN_DENIED */ }
    @Test void expiredCertificateCannotLogIn() {
        // TestPki 签一张已过期的 user 证书：登录失败、签不出证书；原因码按实测写死（监听层或认证层拒绝都算）
    }
    @Test void serverWithTheWrongIdentityIsRefused() { /* 期望 spiffe://github-dev/other → UNREACHABLE（握手失败） */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.security.identity.openbao.*'`
Expected: FAIL，编译错误：新类型不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型。选定镜像摘要（全局约束 20）。`VaultTemplate` 每次调用都按当时的证书新建（全局约束 17）；会话用 Spring Vault 的 `SimpleSessionManager`，不做后台续期，令牌用完即吊销。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS。本机没有 Docker 时 `OpenBaoContainerIT` 跳过，以 CI 为准：推送后在 CI 日志里确认它跑过且通过。查明是 Spring Vault 与 OpenBao 不兼容时停下，交维护者在“改用 Vault”与“身份来源直接调这几个接口”之间选（设计第一期第 2 节）。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/security/identity/openbao/ src/test/java/com/kellen/security/identity/openbao/
git commit -m "feat: OpenBao 客户端：证书认证续期、AppRole 首次登记、按 SPIFFE 身份核对服务器"
```

### Task 6: 早期启动：补丁 1、`dubbo.ssl.*`、证书提供器与身份桥

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/patch/NettyEndpointVerificationPatch.java`
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/FleetRpcSecurityEnvironmentPostProcessor.java`
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/DubboIdentityBridge.java`、`FleetCertProvider.java`
- Modify: `utils/src/main/resources/META-INF/spring.factories`（加 `org.springframework.boot.EnvironmentPostProcessor`）
- Create: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.common.ssl.CertProvider`（`kellenFleet=com.kellen.config.dubbo.tls.FleetCertProvider`）
- Test: `utils/src/test/java/com/kellen/config/dubbo/tls/FleetRpcSecurityEnvironmentPostProcessorTest.java`、`FleetCertProviderTest.java`、`patch/NettyEndpointVerificationPatchGuardTest.java`（`@Tag("tls")`）

**Interfaces:**
- Consumes: Task 2 `RpcSecurityMode`、`RpcAccessPolicy`；Task 4 `WorkloadIdentitySource`；Task 3 `WorkloadIdentity`。
- Produces:
  - `final class NettyEndpointVerificationPatch`（类注释：apache/dubbo#16589，修复 #16590 合入 3.3 分支未发版；删除条件：升到含 #16590 的 Dubbo）：`static void apply(Properties system)`（键未设置时设为 `NONE`，已设置且不是 `NONE` 时抛 `IllegalStateException`）；`static void selfCheck(Supplier<String> probe)`（`probe` 返回 Netty 客户端 `SSLEngine` 的端点识别算法；不是空就抛 `IllegalStateException`，写明“Netty SslContext 在补丁之前已加载”）；`static String probeNetty()`（`SslContextBuilder.forClient().build().newEngine(ByteBufAllocator.DEFAULT).getSSLParameters().getEndpointIdentificationAlgorithm()`）。
  - `class FleetRpcSecurityEnvironmentPostProcessor implements EnvironmentPostProcessor, Ordered`：order `ConfigDataEnvironmentPostProcessor.ORDER + 10`（在 Nacos 导入之后）；读 `fleet.security.rpc.mode`；非 `off` 时调补丁 1 与自检，并以最低优先级加属性源 `fleetDubboSsl`：`dubbo.ssl.server-key-cert-chain-path`、`server-private-key-path`、`server-trust-cert-collection-path`、`client-key-cert-chain-path`、`client-private-key-path`、`client-trust-cert-collection-path`，指向 `IdentityFileStore` 的三个文件（目录取 `fleet.security.identity.directory`，服务名取 `spring.application.name`）；`off` 时什么都不做。
  - `final class DubboIdentityBridge`：`record Installed(WorkloadIdentitySource source, RpcAccessPolicy policy, RpcSecurityMode startupMode)`；`static void installDefault(Installed)`；`static void install(ApplicationModel model, Installed)`；`static Optional<Installed> forModel(ApplicationModel model)`（先查该模型，再查缺省）；`static void clear()`（测试用）。
  - `@Activate(order = -1000) class FleetCertProvider implements CertProvider`：`isSupport(URL)` 与 `isSupport(URL, SocketAddress)`：该模型有安装且启动模式非 `off`；`getProviderConnectionConfig(URL, SocketAddress)`：`new ProviderCert(chainPem, privateKeyPem, trustBundlePem, 有效模式 == STRICT ? AuthPolicy.CLIENT_AUTH : AuthPolicy.NONE)`；`getConsumerConnectionConfig(URL)`：`new Cert(chainPem, privateKeyPem, trustBundlePem)`；当前身份无效时抛 `IllegalStateException`，从不返回空。

- [ ] **Step 1: 写失败的测试**

```java
class FleetRpcSecurityEnvironmentPostProcessorTest {
    @Test void offModeTouchesNothing() {
        assertThat(environment.getPropertySources().contains("fleetDubboSsl")).isFalse();
        assertThat(systemProperties).doesNotContainKey("io.netty.handler.ssl.defaultEndpointVerificationAlgorithm");
    }
    @Test void nonOffModeAppliesThePatchAndPointsDubboSslAtTheIdentityFiles() {
        assertThat(systemProperties).containsEntry("io.netty.handler.ssl.defaultEndpointVerificationAlgorithm", "NONE");
        assertThat(environment.getProperty("dubbo.ssl.server-key-cert-chain-path")).isEqualTo(root.resolve("github-dev/user/cert.pem").toString());
        assertThat(environment.getProperty("dubbo.ssl.client-trust-cert-collection-path")).isEqualTo(root.resolve("github-dev/bundle.pem").toString());
    }
    @Test void selfCheckFailsWhenNettyWasLoadedFirst() {
        assertThatThrownBy(() -> NettyEndpointVerificationPatch.selfCheck(() -> "HTTPS")).isInstanceOf(IllegalStateException.class);
    }
    // 系统属性用注入的 Properties，不改本 JVM 的真实系统属性
}
class FleetCertProviderTest {
    @Test void strictRequiresClientCertificatesAndPermissiveAcceptsPlaintext() {
        assertThat(provider.getProviderConnectionConfig(url, remote).getAuthPolicy()).isEqualTo(AuthPolicy.CLIENT_AUTH);   // live=STRICT
        assertThat(permissiveProvider.getProviderConnectionConfig(url, remote).getAuthPolicy()).isEqualTo(AuthPolicy.NONE);
    }
    @Test void neverReturnsNullWhenNotOff() {
        assertThatThrownBy(() -> providerWithInvalidIdentity.getConsumerConnectionConfig(url)).isInstanceOf(IllegalStateException.class);
    }
    @Test void picksUpTheCurrentIdentityOnEveryCall() { /* 身份来源换证书后，getProviderConnectionConfig 返回的链字节变化 */ }
    @Test void eachApplicationModelGetsItsOwnIdentity() { /* 两个模型分别安装 user 与 ai，各取各的（Review Focus 4） */ }
    @Test void offOrNotInstalledIsNotSupported() { assertThat(provider.isSupport(urlOfUninstalledModel)).isFalse(); }
}
@Tag("tls")
class NettyEndpointVerificationPatchGuardTest {
    @Test void nettyDefaultIsDisabledInThisJvm() { assertThat(NettyEndpointVerificationPatch.probeNetty()).isNullOrEmpty(); }
    @Test void reactorNettyHttpClientStillRejectsHostnameMismatch() { /* 本地 HTTPS 服务的证书只含 other.example；reactor-netty 信任测试根，请求 https://localhost 失败，原因链含 SSLHandshakeException */ }
    @Test void jdkHttpClientStillRejectsHostnameMismatch() { /* 同上，用 java.net.http.HttpClient */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.config.dubbo.tls.*'` 与 `./gradlew tlsTest --tests 'com.kellen.config.dubbo.tls.patch.NettyEndpointVerificationPatchGuardTest'`
Expected: FAIL，编译错误：新类型不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型与注册文件。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/config/dubbo/tls/ src/main/resources/META-INF/ src/test/java/com/kellen/config/dubbo/tls/
git commit -m "feat: Dubbo 证书提供器、身份桥与启动早期的端点校验补丁"
```

### Task 7: 提供方：补丁 2 与服务身份过滤器

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/patch/TriplePeerCertificatesPatch.java`
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/ServiceIdentityFilter.java`、`RpcIdentityDecisions.java`
- Create: `utils/src/main/java/com/kellen/security/rpc/RpcCallerContext.java`
- Modify: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.Filter`（加 `kellenServiceIdentity=com.kellen.config.dubbo.tls.ServiceIdentityFilter`）
- Create (test): `utils/src/test/java/com/kellen/config/dubbo/tls/TlsDubboHarness.java`（每个用例新建、结束即销毁 `FrameworkModel`；提供方、消费方各一个 `ApplicationModel` 并各自安装身份；沿用 `RetryProbeService`、`RetryProbeProvider`、`InterruptingTcpProxy`）
- Test: `utils/src/test/java/com/kellen/config/dubbo/tls/ServiceIdentityTlsIntegrationTest.java`、`patch/TriplePeerCertificatesPatchGuardTest.java`（都 `@Tag("tls")`）

**Interfaces:**
- Consumes: Task 2 策略；Task 6 `DubboIdentityBridge`、`FleetCertProvider`。
- Produces:
  - `final class TriplePeerCertificatesPatch`（类注释：Triple 没有公共接口取对端证书；删除条件：上游给 Triple 暴露 TLS 会话的公共接口）：`static Optional<List<X509Certificate>> peerChain(String providerAddress, InetSocketAddress remote)`。做法照设计“实测记录”：`PortUnificationExchanger.getServers().get(providerAddress)` → `getChannel(remote)` → 反射 `getNioChannel()` → 通道属性 `Constants.SSL_SESSION_KEY`；任何一步取不到，以及 `SSLPeerUnverifiedException`，都返回空。
  - `@Activate(group = PROVIDER, order = -20_000) class ServiceIdentityFilter implements Filter`：未安装或启动模式 `off` 直接放行；否则取对端身份 → `policy.checkCaller(接口, 身份)` → 放行时把调用方绑进 `RpcCallerContext` 再调用、`finally` 清除；`strict` 拒绝时抛 `RpcException(FORBIDDEN_EXCEPTION, "Service identity rejected: <接口> <原因>")`；`permissive` 记“本该拒绝”后放行。
  - `final class RpcCallerContext`：`static Optional<SpiffeId> current()`（业务代码读调用方身份；只在提供方同步执行期间有值）。
  - `final class RpcIdentityDecisions`：`static void record(String side, String service, String result, RpcAccessReason reason)`，计 `fleet.rpc.identity.decisions`，拒绝与本该拒绝各记一条 WARN（链路、接口、调用方身份、原因）。

- [ ] **Step 1: 写失败的测试**

```java
@Tag("tls")
class ServiceIdentityTlsIntegrationTest {
    @Test void providerSeesTheCallerIdentity() { /* 消费方证书 ai → 提供方 RpcCallerContext 读到 spiffe://github-dev/ai；换成 rag 就是 rag */ }
    @Test void concurrentCallersDoNotMix() { /* 两个消费方（ai、rag）各 50 次交错调用，提供方逐次记录的身份与调用方一致 */ }
    @Test void plaintextClientPassesButIsRecordedInPermissive() {
        assertThat(decisions("provider", "would_reject", "no_identity")).isEqualTo(1.0);
        assertThat(provider.invocations()).isEqualTo(1);
    }
    @Test void plaintextClientIsRejectedInStrict() { assertThat(provider.invocations()).isZero(); }
    @Test void tlsWithoutClientCertificateIsNoIdentityInPermissive() {   // Review Focus 3
        assertThat(decisions("provider", "would_reject", "no_identity")).isEqualTo(1.0);
        assertThat(outcome.succeeded()).isTrue();
    }
    @Test void callerOutsideTheWhitelistIsRejectedInStrict() {
        assertThat(failure).isInstanceOf(RpcException.class);
        assertThat(provider.invocations()).isZero();
    }
    @Test void certificateFromAnotherRootFailsTheHandshake() { assertThat(provider.invocations()).isZero(); }
    @Test void interfaceNotInThePolicyIsRejected() { assertThat(provider.invocations()).isZero(); }
    @Test void frameworkInterfaceIsCallableByAnyAuthenticatedService() { /* $echo 或直接引用 org.apache.dubbo.metadata.MetadataService：mcp 身份可调 */ }
    @Test void whitelistChangeTakesEffectWithoutRestart() { /* 改属性后的下一次调用即按新名单判定 */ }
    @Test void rejectionIsNotRetried() {
        assertThat(provider.invocations()).isZero();
        assertThat(counter("dubbo.consumer.retries")).isZero();
    }
    @Test void rejectionLogCarriesNoCertificateOrKeyMaterial() {
        assertThat(logs).noneMatch(line -> line.contains("BEGIN") || line.contains("MII"));
    }
}
@Tag("tls")
class TriplePeerCertificatesPatchGuardTest {
    @Test void providerReadsThePeerChainFromTheTlsSession() { /* 真实 Triple + TLS：peerChain 的叶子即消费方证书 */ }
    @Test void plaintextConnectionHasNoPeerChain() { /* permissive 下明文调用：peerChain 为空 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew tlsTest --tests 'com.kellen.config.dubbo.tls.ServiceIdentityTlsIntegrationTest' --tests 'com.kellen.config.dubbo.tls.patch.TriplePeerCertificatesPatchGuardTest'`
Expected: FAIL，编译错误：新类型不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型与注册。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，再跑 `./gradlew test --tests 'com.kellen.config.dubbo.*'`（现有 Dubbo 用例照常通过）。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/config/dubbo/tls/ src/main/java/com/kellen/security/rpc/RpcCallerContext.java src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.Filter src/test/java/com/kellen/config/dubbo/tls/
git commit -m "feat: 提供方按对端证书身份与接口白名单放行调用方"
```

### Task 8: 消费方：期望过滤器与建流核对

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/ServerExpectationFilter.java`、`ServerExpectationHolder.java`、`ServerIdentityClientStreamFactory.java`
- Modify: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.Filter`（加 `kellenServerExpectation=com.kellen.config.dubbo.tls.ServerExpectationFilter`）
- Create: `utils/src/main/resources/META-INF/dubbo/org.apache.dubbo.rpc.protocol.tri.stream.ClientStreamFactory`（`kellenServerIdentity=com.kellen.config.dubbo.tls.ServerIdentityClientStreamFactory`）
- Test: `utils/src/test/java/com/kellen/config/dubbo/tls/ServerIdentityTlsIntegrationTest.java`（`@Tag("tls")`）

**Interfaces:**
- Consumes: Task 2 `RpcAccessPolicy#expectedServer`、`#checkServer`；Task 6 身份桥；Task 7 `RpcIdentityDecisions`、`TlsDubboHarness`。
- Produces:
  - `@Activate(group = CONSUMER, order = -20_000) class ServerExpectationFilter implements Filter`：未安装或启动模式 `off` 直接放行；按 `invoker.getInterface().getName()` 求期望；`NotInPolicy` 在 `strict` 下抛 `RpcException(FORBIDDEN_EXCEPTION, …)`（不建连接、不发请求），在 `permissive` 下记“本该拒绝”并改用 `AnyInTrustDomain`；把期望放进 `ServerExpectationHolder`，`finally` 清除。
  - `final class ServerExpectationHolder`：`static void set(ServerExpectation)`、`static Optional<ServerExpectation> get()`、`static void clear()`。
  - `@Activate(order = -200) class ServerIdentityClientStreamFactory implements ClientStreamFactory`：未安装或启动模式 `off` 返回 `null`；否则取期望（没有 → `NO_EXPECTATION`）；`client.getChannel(true)`；管道里没有 `SslHandler` → `NO_TLS`；等握手最多 3 秒，失败 → `HANDSHAKE_FAILED`；取 `engine.getSession().getPeerCertificates()` 的身份，`policy.checkServer` 不是 `ALLOWED` 就抛 `RpcException(FORBIDDEN_EXCEPTION, …)`；相符返回 `null`，交给内置建流工厂。两种模式都拒绝不符的服务端（全局约束 4）。

- [ ] **Step 1: 写失败的测试**

```java
@Tag("tls")
class ServerIdentityTlsIntegrationTest {
    @Test void serverWithTheWrongIdentityReceivesNoRequest() {
        // 策略期望 user，提供方实际是 rag 的证书
        assertThat(provider.invocations()).isZero();
        assertThat(decisions("consumer", "rejected", "server_mismatch")).isEqualTo(1.0);
        assertThat(counter("dubbo.consumer.retries")).isZero();
    }
    @Test void expectationReachesTheStreamFactoryForSyncAsyncAndServerStreamCalls() {
        // 守护测试（全局约束 3）：三种调用各一次，建流工厂都取到了与接口对应的期望
        assertThat(seenExpectations).containsExactly(exact("user"), exact("user"), exact("user"));
    }
    @Test void unlistedInterfaceIsRejectedBeforeConnectingInStrict() { assertThat(proxy.acceptedConnections()).isZero(); }
    @Test void unlistedInterfaceCallsAnyAuthenticatedServerInPermissive() {
        assertThat(outcome.succeeded()).isTrue();
        assertThat(decisions("consumer", "would_reject", "interface_not_in_policy")).isEqualTo(1.0);
    }
    @Test void plaintextProviderFailsForAPermissiveConsumer() { /* 提供方 off，消费方 permissive：调用失败，提供方调用次数为 0 */ }
}
@Tag("tls")
class RetryAndCanaryUnderTlsTest {
    // 设计测试第一期第 6 条：统一重试、灰度路由在 TLS 下照常
    @Test void unprocessedRequestIsRetriedTransparentlyUnderTls() { /* 同 ConsumerRetryTripleIntegrationTest 的“连接断开后未发出”场景，换成 TLS 夹具：调用成功，provider 调用 1 次 */ }
    @Test void timeoutIsStillNotRetriedUnderTls() { /* 同现有 timeoutIsNotRetried：两种超时形态都接受，重试计数为 0 */ }
    @Test void canaryTaggedProviderIsSelectedUnderTls() { /* 同 DubboCanaryRoutingTest 的强制标签选择：只选到灰度实例，选不到就失败 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew tlsTest --tests 'com.kellen.config.dubbo.tls.ServerIdentityTlsIntegrationTest' --tests 'com.kellen.config.dubbo.tls.RetryAndCanaryUnderTlsTest'`
Expected: FAIL，编译错误：新类型不存在。

- [ ] **Step 3: 实现**上面 Produces 列出的类型与注册。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，再跑 `./gradlew tlsTest`（全部 TLS 用例）。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/config/dubbo/tls/ src/main/resources/META-INF/dubbo/ src/test/java/com/kellen/config/dubbo/tls/
git commit -m "feat: 消费方建流前核对服务端身份等于策略表里的提供方"
```

### Task 9: 补丁 3：消费端换证书

**Files:**
- Create: `utils/src/main/java/com/kellen/config/dubbo/tls/patch/ConsumerSslContextRefreshPatch.java`
- Test: `utils/src/test/java/com/kellen/config/dubbo/tls/ConsumerCertificateRotationTlsIntegrationTest.java`、`patch/ConsumerSslContextRefreshPatchGuardTest.java`（都 `@Tag("tls")`）

**Interfaces:**
- Consumes: Task 4 `WorkloadIdentitySource#subscribe`；Task 7 `TlsDubboHarness`。
- Produces: `final class ConsumerSslContextRefreshPatch`（类注释：消费端只在建连接客户端时读一次证书；删除条件：上游支持消费端证书热换）：`static int refreshAll(Collection<FrameworkModel> frameworks)`：对每个框架取 `ConnectionManager`（`MultiplexProtocolConnectionManager.NAME`），`forEachConnection` 逐个反射调 `NettyConnectionClient#initBootstrap()`，再调公开的 `AbstractClient#reconnect()`；返回刷新数；单个失败记 WARN 并计 `fleet.rpc.identity.consumer.refreshes{result=failure}`，不中断其余。

- [ ] **Step 1: 写失败的测试**

```java
@Tag("tls")
class ConsumerCertificateRotationTlsIntegrationTest {
    @Test void providerSeesTheNewConsumerCertificateWithoutRestart() { /* 换证书 → refreshAll → 下一次调用提供方看到的序列号是新的 */ }
    @Test void providerRotationAppliesToNewConnections() { /* 提供方换证书后，新连接拿到新证书（每条新连接取证书） */ }
    @Test void callsDuringConsumerRotationDoNotFail() {   // Review Focus 2
        // 4 个线程持续调用 2 秒，期间 refreshAll 一次：失败数为 0
        assertThat(failures).isZero();
    }
    @Test void refreshCoversEveryFrameworkModel() {   // Review Focus 4
        assertThat(ConsumerSslContextRefreshPatch.refreshAll(FrameworkModel.getAllInstances())).isEqualTo(2);
    }
}
@Tag("tls")
class ConsumerSslContextRefreshPatchGuardTest {
    @Test void initBootstrapThenReconnectPresentsTheNewCertificate() { /* 实测里验证过 initBootstrap 加复位；这里钉住 initBootstrap 加 reconnect() */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew tlsTest --tests 'com.kellen.config.dubbo.tls.ConsumerCertificateRotationTlsIntegrationTest' --tests 'com.kellen.config.dubbo.tls.patch.ConsumerSslContextRefreshPatchGuardTest'`
Expected: FAIL，编译错误：`ConsumerSslContextRefreshPatch` 不存在。

- [ ] **Step 3: 实现** `ConsumerSslContextRefreshPatch`。

- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。Expected: PASS。`callsDuringConsumerRotationDoNotFail` 若出现失败，先查失败类别：只允许统一重试能透明重试的“未发出”，其余按缺陷处理（不加重试掩盖）。

- [ ] **Step 5: 提交**

```bash
git add src/main/java/com/kellen/config/dubbo/tls/patch/ src/test/java/com/kellen/config/dubbo/tls/
git commit -m "feat: 消费端证书更换后重建 SslContext 并重连（过渡补丁）"
```

### Task 10: 自动配置、启动检查、指标与文档；发 utils 2.1.3

**Files:**
- Create: `utils/src/main/java/com/kellen/security/identity/IdentityProperties.java`（`@ConfigurationProperties("fleet.security.identity")`：`Path directory`；`String trustBundleSha256`（启动时调 `validateBundle`）；`OpenBao openbao`：`URI uri`（必填，`https`）、`String pkiMount = "pki"`、`String certAuthMount = "cert"`、`String appRoleMount = "approle"`、`String serverIdentity`（缺省 `spiffe://<信任域>/openbao`）、`Duration connectTimeout = 5s`、`Duration readTimeout = 10s`）
- Create: `utils/src/main/java/com/kellen/security/identity/FleetServiceIdentityAutoConfiguration.java`、`FleetServiceIdentityFailureAnalyzer.java`
- Modify: `utils/src/main/resources/META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports`、`META-INF/spring.factories`（加 FailureAnalyzer）
- Modify: `utils/build.gradle`（`version = '2.1.3'`）
- Modify: `utils/README.md`（2.1.3 段落与坐标行）、`docs/ai-coding/AUTH_SPEC.md`（服务身份一节）、`docs/ai-coding/RPC_API_CODING_SPEC.md`（新增 Dubbo 接口必须同时登记到策略表，否则严格模式下不可达）、`docs/ai-coding/UTILS_TOOL_CATALOG.md`（三个新包）、`docs/ai-coding/TESTING_SPEC.md`（`tls` 标签与 `tlsTest`）
- Test: `utils/src/test/java/com/kellen/security/identity/FleetServiceIdentityAutoConfigurationTest.java`

**Interfaces:**
- Consumes: Task 2–9 全部。
- Produces: 自动配置：
  - 总是注册 `RpcSecurityProperties` 与 `RpcAccessPolicy`。
  - 启动模式（取自环境，与 Task 6 相同）非 `off` 时：建 `IdentityFileStore`、`OpenBaoCertificateAuthorityClient`、`RenewingWorkloadIdentitySource` 并 `start()`（失败即启动失败）；`DubboIdentityBridge.installDefault(...)`；订阅身份更换 → `ConsumerSslContextRefreshPatch.refreshAll(FrameworkModel.getAllInstances())`；注册指标。
  - `off` 时不建身份来源、不装桥。
  - `FleetServiceIdentityFailureAnalyzer`：把 `InvalidWorkloadIdentityException` 的原因翻成“原因与做法”（例如 `MISSING` → 私有目录里既没有证书也没有 AppRole 凭据，按交付文档登记；`EXPIRED` → 证书过期又取不到新证书，查 OpenBao 是否可达、AppRole 凭据是否还有效）。

- [ ] **Step 1: 写失败的测试**

```java
class FleetServiceIdentityAutoConfigurationTest {
    @Test void offModeCreatesNoIdentitySource() {
        runner.withPropertyValues("fleet.security.rpc.mode=off").run(ctx -> {
            assertThat(ctx).doesNotHaveBean(WorkloadIdentitySource.class);
            assertThat(DubboIdentityBridge.forModel(ApplicationModel.defaultModel())).isEmpty();
        });
    }
    @Test void permissiveWithValidFilesInstallsTheBridge() { /* TestPki 写出 user 的文件 → bridge 有值，启动模式 PERMISSIVE */ }
    @Test void missingFilesFailStartupWithTheReason() {
        runner.withPropertyValues("fleet.security.rpc.mode=strict", ...).run(ctx ->
                assertThat(ctx).hasFailed().getFailure().hasRootCauseInstanceOf(InvalidWorkloadIdentityException.class));
    }
    @Test void expiredCertificateWithUnreachableAuthorityFailsFastWithReason() {   // Review Focus 5
        // OpenBao 地址指向不监听的端口，私有目录里有 AppRole 凭据；连接超时取 5 秒以内：上下文启动失败，原因 EXPIRED，整体耗时 < 15 秒
    }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.security.identity.FleetServiceIdentityAutoConfigurationTest'`
Expected: FAIL，编译错误：自动配置类不存在。

- [ ] **Step 3: 实现**自动配置、FailureAnalyzer、版本号与文档。

- [ ] **Step 4: 全量验证**

Run: `./gradlew clean build`（含 `tlsTest`）、`bash scripts/check-secrets.sh`、`./gradlew publishToMavenLocal`；任选两个消费者（user、ai）`./gradlew clean compileJava -x test`（用本地 2.1.3）。
Expected: 全部 BUILD SUCCESSFUL；密钥扫描无命中。

- [ ] **Step 5: 提交**

```bash
git add -A src/ build.gradle README.md docs/ai-coding/
git commit -m "feat: 服务身份与 Dubbo mTLS 自动配置，发 utils 2.1.3"
```

### Task 11: Nacos 安全策略分组与权限收窄

**Files:**
- Create: `utils/ops/github-dev/nacos/FLEET_SECURITY/fleet-security-policy.yaml`（注释照 `NACOS_COMMENT_SPEC.md`；`mode: off`；`trust-domain: github-dev`；4 个接口的 `provider`、`callers` 照设计第一期第 3 节）
- Modify: `utils/ops/github-dev/nacos/catalog.json`、`README.md`；`utils/ops/github-dev/scripts/render_nacos.py`、`sync_nacos.py`、`verify_configuration.py`、`maintain_nacos_catalog.py`（支持第二个分组 `FLEET_SECURITY`，其余分组仍拒绝）；`utils/ops/github-dev/tests/` 对应用例；`utils/docs/ai-coding/NACOS_CONFIG_SPEC.md`（活跃 dataId 21 → 22，`FLEET_SECURITY` 是唯一的跨分组特例）
- Modify（8 个服务仓库各自）：`src/main/resources/application-dev.yml`、`application-test.yml`、`application-prod.yml` 加必需导入 `nacos:fleet-security-policy.yaml?group=FLEET_SECURITY&refreshEnabled=true`
- Nacos（运维）：发布策略 dataId；收窄服务账号 `github-dev-app` 的权限

**Interfaces:**
- Consumes: Task 2 的属性键。
- Produces: Nacos `github-dev / FLEET_SECURITY / fleet-security-policy.yaml`；服务账号对 `FLEET_SECURITY` 只读。

- [ ] **Step 1: 写失败的测试**：`ops/github-dev/tests` 里加用例：`verify_configuration.py` 认 `FLEET_SECURITY` 分组的模板、catalog 与 8 个服务的导入严格相等；第三个分组仍被拒绝；`render_nacos.py`、`sync_nacos.py` 按分组写到 `nacos-rendered/<分组>/`。
- [ ] **Step 2: 跑测试，确认失败**

Run: `python3 -m pytest ops/github-dev/tests -q`（按该目录现有的运行方式）
Expected: FAIL：新分组未被支持。

- [ ] **Step 3: 实现**脚本改动、模板、catalog、规范；8 个服务的导入（每个仓库一个提交，暂不推送，与 Task 15 一起推）。
- [ ] **Step 4: 跑测试与校验**

Run: `python3 -m pytest ops/github-dev/tests -q`、`python3 ops/github-dev/scripts/verify_configuration.py`
Expected: 全部通过；校验输出 9 个服务、27 个 profile、22 个活跃 dataId。

- [ ] **Step 5: 发布策略并收窄权限（运维，先备份后读回）**
  1. 读回 Nacos 当前权限与配置作私有快照（Git 外）。
  2. 用现有 CAS 发布流程发布 `FLEET_SECURITY/fleet-security-policy.yaml`（`mode: off`），逐项读回。
  3. 权限改动由维护者用维护者账号操作（执行者不经手口令）：服务账号的读写从整个 `github-dev` 收窄为 `DEFAULT_GROUP` 读写，`FLEET_SECURITY` 只读；Nacos 3.3 的资源写法在操作前用只读接口核对现有权限条目的格式，按分组收窄做不到时改为单独命名空间（设计第一期第 3 节）。
  4. 回归：服务注册、ai-agent 的 Prompt 同步与 A2A 注册、mcp 的注册，逐项在服务日志与 Nacos 控制台确认；用服务账号写 `FLEET_SECURITY` 被拒。
  5. 台账记录快照位置（不记内容）与读回结论。
- [ ] **Step 6: 提交 utils 的 ops 与文档改动**

```bash
git add ops/github-dev/ docs/ai-coding/NACOS_CONFIG_SPEC.md
git commit -m "ops: 服务间调用安全策略放 Nacos 单独分组 FLEET_SECURITY"
```

### Task 12: kellen-workspace 环境变量键

**Files:**
- Modify: `kellen-workspace/scripts/service_runtime_environment.py`（8 个服务的 `SERVICE_KEYS` 加 `FLEET_SECURITY_IDENTITY_DIRECTORY`（绝对路径）、`FLEET_SECURITY_IDENTITY_TRUST_BUNDLE_SHA256`（64 位小写十六进制）、`FLEET_SECURITY_IDENTITY_OPENBAO_URI`（`https` 地址））
- Modify: `kellen-workspace/docs/service-environment.md`
- Test: `kellen-workspace/tests/test_service_environment.py`

- [ ] **Step 1: 写失败的测试**：`test_identity_keys_allowed_for_dubbo_services_only`：8 个服务接受这些键，gateway 拒绝（`SERVICE_ENV_FIELDS_INVALID`）；目录不是绝对路径、指纹不是 64 位十六进制、地址不是 `https`，各自被拒。
- [ ] **Step 2: 跑测试，确认失败**

Run: `python3 -m pytest tests/test_service_environment.py -q`
Expected: FAIL：键不在允许清单。

- [ ] **Step 3: 实现**允许清单与说明。
- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，再跑 `python3 -m pytest tests -q`。Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add scripts/service_runtime_environment.py docs/service-environment.md tests/test_service_environment.py
git commit -m "feat: 服务环境变量允许服务身份目录、信任包指纹与 OpenBao 地址"
```

### Task 13: OpenBao 部署、离线根与配置

**Files:**
- Create: `utils/ops/github-dev/openbao/README.md`（部署、密钥仪式、日常操作与恢复；不写私有值）、`openbao/config/openbao.hcl.template`（监听、存储、封印、插件目录与审计，私有值用占位）、`openbao/agent/agent.hcl.template` 与 `openbao/agent/server-cert.tpl`、`openbao/ca/intermediate-ext.cnf`（离线根给中间 CA 签名用：`basicConstraints=critical,CA:TRUE,pathlen:0`、`keyUsage=critical,keyCertSign,cRLSign`、名字约束）
- Create: `utils/ops/github-dev/openbao/terraform/`：`versions.tf`（provider `hashicorp/vault`，`backend "local" {}`）、`provider.tf`、`variables.tf`、`pki.tf`（自动清理与 9 个角色）、`auth.tf`（`cert`、`approle`、`oidc` 与各角色）、`policies.tf`（每个身份一条 `<名>-sign`，另有 `admin`）、`audit.tf`、`outputs.tf`
- Modify: `utils/ops/github-dev/keycloak/terraform/clients.tf`（`openbao` 客户端，给维护者的 OIDC 登录用）
- Create（私有，不进 Git）：`~/.config/kellen-github/tools/bao_terraform.py`（照 `kc_terraform.py`：从私有 env 组装 `TF_VAR_*` 与 `VAULT_*`，状态与插件目录放私有目录）
- NAS（运维）：编排加 `orb-openbao` 与 `orb-openbao-agent`；PostgreSQL 建 `github_dev_openbao` 库与同名角色

**Interfaces:**
- Consumes: Task 5 选定的镜像摘要；Task 1 关于名字约束的结论。
- Produces: NAS 上可自动解封的 OpenBao；`pki` 挂载里由离线根签的中间 CA；9 个 PKI 角色（8 个服务与 `openbao`）及对应的证书认证角色、AppRole、策略；维护者的 OIDC 登录；文件审计；OpenBao 自己的服务器证书由 Agent 续签。

- [ ] **Step 1: 准备与核对**
  - 读 NAS 现有编排与 PostgreSQL 建库流程（私有工具）；照现有做法备份编排（临时容器 `cp -p`），台账记备份位置，不打印编排路径。
  - 按 OpenBao 文档核对三件事，各记一条 `Ruling:`：PostgreSQL 存储要不要先手工建表（https://openbao.org/docs/configuration/storage/postgresql/）；监听证书收到 `SIGHUP` 是否重载；`hashicorp/vault` provider 能否对 OpenBao 做 plan 与 apply，以及能否用 `VAULT_TLS_SERVER_NAME` 指定服务器名（在 NAS 上起一个不映射宿主端口的临时开发模式容器试，试完删除）。
  - 镜像用 Task 5 选定的摘要；NAS 拉不到时按现有做法在本机下载再导入。
  - 本机工具：Terraform 已有（Keycloak 在用）；`openssl` 用 Homebrew 的 openssl@3，没有就先请维护者同意再装，并登记进记忆库的工具清单。
  Expected: 三条核对结论都记进台账；备份文件存在且大小与原文件一致。
- [ ] **Step 2: 建库、封印密钥与首次启动**（这一步只开容器内回环地址上的明文监听）
  - 用现有建库流程建 `github_dev_openbao` 库与同名角色，口令只写进 NAS 上 0600 的环境文件。
  - 用临时容器在 OpenBao 的卷里生成 32 字节随机封印密钥（`file://` 方式给出），0600，属主为容器用户；只输出它的 SHA-256。
  - `orb-openbao`：PostgreSQL 存储、static 封印、插件目录、文件审计目录；第一次启动只开 `127.0.0.1` 上的明文监听，不映射宿主端口。
  - 在容器里执行 `bao operator init`：恢复密钥与 root token 直接写进卷里 0600 的文件，不显示。
  Expected: `bao status` 显示已初始化、已解封、封印类型 static、存储 postgresql。
- [ ] **Step 3: 离线根与中间 CA**（要口令的步骤由维护者在自己的终端里做）
  - 在容器里用 root token 启用 `pki`，生成中间 CA 的 CSR（`internal`，EC P-256），把 CSR 拷到本机。
  - 维护者：用 openssl 生成根私钥（EC P-256，按口令加密）与根证书（10 年，`CA:TRUE`，`keyCertSign`、`cRLSign`）；用 `intermediate-ext.cnf` 给中间 CA 签名（5 年），名字约束 `permitted;DNS:github-dev.internal` 与 `permitted;URI:github-dev`。Task 1 若已定 JDK 不认单标签 URI 约束，这里只加 DNS 约束。
  - 签好的中间 CA 证书导回 OpenBao（`intermediate/set-signed`），设为缺省签发者。
  - 维护者把根私钥、根证书、恢复密钥、封印密钥各放一份进 1Password 与平时不插的移动盘（根私钥的口令只存 1Password），再删掉本机与 NAS 临时位置上不再需要的副本；执行者只核对指纹。
  Expected: 用根证书校验中间 CA 通过；证书里有名字约束与 `pathlen:0`；两处离线副本的指纹一致。
- [ ] **Step 4: OpenBao 自己的证书与对外 TLS 监听**
  - 建 `openbao` 角色，签发服务器证书（身份 `spiffe://github-dev/openbao`，DNS SAN `openbao.github-dev.internal`，30 天），写进 TLS 卷，0600。
  - 改监听：开对外 TLS 监听（宿主端口照 NAS 现有中间件的 18xxx 习惯选一个空闲的，执行时核对占用），去掉明文监听；重启后自动解封。
  - 管理端（`bao`、Terraform）设 TLS 服务器名 `openbao.github-dev.internal`，CA 用根证书。
  Expected: 本机按根证书与这个服务器名访问 `sys/health` 成功；不设服务器名时证书校验失败（证明没有放宽校验）。
- [ ] **Step 5: Terraform 配置与管理登录**
  - `bao_terraform.py init`、`plan`、`apply`（首次用 root token）：`pki` 的自动清理与 9 个角色；`cert`、`approle`、`oidc` 认证与各角色；策略；文件审计。
    - PKI 角色照设计第一期第 2 节：URI SAN 只允许本服务身份；CN 与 DNS SAN 只允许服务名与 `<服务名>.github-dev.internal`；EC P-256；`ttl` 与 `max_ttl` 都是 24 小时（`openbao` 为 30 天）；服务端与客户端用途都开；证书入库。
    - 证书认证角色信任根证书，`allowed_uri_sans` 为本服务身份；两种登录的令牌寿命都是 5 分钟。
  - Keycloak 加 `openbao` 客户端（`kc_terraform.py apply`）；OpenBao 的 `oidc` 认证接 `github-dev` 域，组 `openbao-admin` 映射到 `admin` 策略。维护者在 Keycloak 控制台把自己加进这个组（执行者不经手口令）。
  - 维护者在浏览器里用 OIDC 登录一次，确认能管理；之后执行者吊销 root token。Terraform 以后用维护者登录得到的令牌，或照 Keycloak 的 `terraform-admin` 另建一个只给 Terraform 用的 AppRole（台账记选择）。
  Expected: `plan -detailed-exitcode` 为 0；user 的 AppRole 只能签 `pki/sign/user`，签别的角色回 403；CSR 里带别的服务身份被拒；停用 user 的证书认证角色后它登录被拒（演示完恢复）；root token 已失效。
- [ ] **Step 6: OpenBao 的 Agent**
  - `orb-openbao-agent`：AppRole 登录（角色 `openbao`，策略只许 `pki/issue/openbao`；它的 `secret_id` 由管理令牌在容器里生成，直接写进 Agent 卷里 0600 的文件）；`pkiCert` 模板渲染服务器证书与私钥；与 OpenBao 共用进程命名空间（compose 的 `pid: "service:orb-openbao"`），续好后 `kill -HUP` 让它重载（以第 1 步的核对结论为准）。
  Expected: 删掉证书文件后 Agent 重新渲染、OpenBao 重载，`sys/health` 照常；审计日志里有 Agent 的登录与签发记录。
- [ ] **Step 7: 提交 utils 的 ops 改动**

```bash
git add ops/github-dev/openbao/ ops/github-dev/keycloak/terraform/clients.tf
git commit -m "ops: OpenBao 部署模板、离线根签中间 CA 的扩展与 Terraform 配置"
```

### Task 14: 登记工具、每日备份与恢复演练

**Files:**
- Create（私有，不进 Git）：`~/.config/kellen-github/tools/bao_enroll.py`、`~/.config/kellen-github/tools/bao_backup.py`、本机 launchd 作业 `com.kellen.github.openbao-backup`
- Modify: `utils/ops/github-dev/openbao/README.md`（登记、作废、备份与恢复的做法；不写私有值）

**Interfaces:**
- Consumes: Task 13 的 AppRole 与管理登录。
- Produces: 8 个服务各自的 `approle.json` 与 `bundle.pem`；每日备份；一次恢复演练的结论。

- [ ] **Step 1: 登记工具**：`bao_enroll.py <服务名>` 用管理令牌给该服务生成 `secret_id`（dev：不设到期、不限次数），连同 `role_id` 写进 `<私有目录>/github-dev/<服务名>/approle.json`（0600），把根证书写成同目录上一级的 `bundle.pem`；只输出“已写入”与信任包指纹，不输出凭据。`--revoke` 作废该服务的全部 `secret_id`。
  Expected: 8 个服务各一份，权限 0600；对一个服务先 `--revoke` 再用旧凭据登录被拒，然后重新登记。
- [ ] **Step 2: 每日备份**：`bao_backup.py` 在 NAS 上用临时容器 `pg_dump -Fc` 导出 `github_dev_openbao`，经 `ssh` 拉到本机外置盘的备份目录（按日期命名，保留 30 份）；只输出文件大小与 SHA-256。launchd 每天跑一次，Mac 休眠错过的在唤醒后补跑。
  Expected: 手动触发一次，备份文件出现在外置盘、大小非零；launchd 列表里有这个作业。
- [ ] **Step 3: 恢复演练**：在 NAS 上起临时 PostgreSQL 与临时 OpenBao 容器（不映射宿主端口），导入最新备份；封印密钥由维护者从 1Password 放到临时位置；确认自动解封、能读出 `user` 角色。演练完删除临时容器与临时密钥文件。
  Expected: 解封成功，角色读回与 Terraform 配置一致；台账记演练时间与结论。
- [ ] **Step 4: 提交 README**

```bash
git add ops/github-dev/openbao/README.md
git commit -m "docs: OpenBao 的登记、作废、备份与恢复做法"
```

### Task 15: 8 个服务升级与模式切换

**Files:**
- Modify（8 个服务仓库各自）：`build.gradle`（`com:utils:2.1.3`）、CI 里的 utils 固定提交、README 版本说明；Task 11 的导入改动一并推送

- [ ] **Step 1: 升级并推送**：每个服务从最新 main 建短分支，改依赖，`./gradlew clean build`，合入 main 推送，读回精确提交的 CI 为 success。
- [ ] **Step 2: `off` 下运行验证**：维护者在 IDEA 里重启 8 个服务；执行者跑全链路验证脚本。
  Expected: 36/36 通过；各服务日志无 `fleet.security` 相关 ERROR。
- [ ] **Step 3: 改 `permissive`**：发布策略 `mode: permissive`；维护者重新生成 IDEA 环境文件并重启 8 个服务；跑全链路。
  Expected: 各服务启动时用 AppRole 首次登记成功（`fleet.identity.renewals{method="approle",result="success"}` 为 1，私有目录里出现 `cert.pem`、`key.pem`）；36/36 通过；`fleet.rpc.identity.decisions{result="would_reject"}` 为 0；每个服务的 `fleet.identity.certificate.remaining` 有值。
- [ ] **Step 4: 改 `strict`**：发布 `mode: strict`，重启，跑全链路，外加反向用例：
  - 明文客户端直连每个服务的 Dubbo 端口：被拒；
  - 用一个不在名单里的服务身份调 `UserRpcService#getUserById`（例如 ai 的身份）：被拒，提供方日志有拒绝记录。
  Expected: 36/36 通过；反向用例全部被拒。
- [ ] **Step 5: 观察一个续期周期（24 小时）**：两端都换上了新证书（证书序列号变化，`fleet.identity.renewals{method="cert",result="success"}` 增加），其间与之后全链路照常通过。其间让一个服务停机超过 24 小时（或等 Mac 休眠一夜）再启动：它用 AppRole 取到新证书后照常工作。OpenBao 重启一次：自动解封，续期照常。
- [ ] **回滚（任一步出问题时）**：把策略的 `mode` 改回上一档并重启 8 个服务；仍不行就各服务退回上一版本（utils 2.1.2）并去掉 Task 11 的导入。证书、密钥与 OpenBao 留着，不影响旧版本（设计“发布与回滚”）。
- [ ] **Step 6: 收尾**：utils 与各服务的短分支清理；交付说明写明排查入口（握手失败在调用方只表现为“没有可用提供方”，看消费端日志里 `NettyConnectionHandler` 的 TLS 报错）；确认实测工作树（任务临时工作区下的 `dubbo-tls-spike/utils`）已在计划定稿后删除（设计“实测记录”）。
