# 第三期：用户上下文令牌 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用户身份在 fleet 内部改由 user 签发的事务令牌（`draft-ietf-oauth-transaction-tokens-11`）下传。资源服务器每个外部请求最多向 user 申请一张；Dubbo 调用放附件 `txn-token`，HTTP 调用放 `Txn-Token` 头。提供方验签后按令牌里的用户与租户建立用户上下文，审计字段与数据权限在提供方也生效。业务上下文改为凭令牌取，由 user 签名后再进缓存。用户上下文开关按 off → permissive → strict 经 Nacos 切换，不用重启；最后从策略表删掉旧的 `resolve`。

**Architecture:**
- **令牌服务在 user**：
  - 端点是自写的 Spring MVC 端点，照草案第 11 节、RFC 8693 与 RFC 8705 的 `tls_client_auth`。
  - JWT 用 Nimbus 组装。签名交给自写的 `JWSSigner`，背后是 OpenBao Transit 的 `ecdsa-p256` 钥，私钥不出库。
  - 公钥集合由 Transit 各版本的公钥生成。轮换阶段按各版本的创建时间算出，多个 user 实例不用互相协调。
- **utils 新包 `com.kellen.security.txn`**：
  - 验证：显式核对 `typ`、算法白名单，按 `kid` 选钥；遇到不认识的 `kid` 限频重取。
  - 申请方：请求级会话（懒申请、至多一次）、线程绑定工具、Dubbo 消费方过滤器。
  - 提供方：过滤器按令牌写 `UserContextHolder` 与 `TenantContextHolder`，并按策略表核对范围、租户与方法权限码。
  - 资源服务器：认证时凭令牌取 user 签名的业务上下文，两级缓存里只存签名后的形式。
- **fleet-identity**：加 OpenBao 会话（证书认证、续期、换证后重新登录）与 Transit 客户端，供 user 用。
- **策略与开关**：放在已有的 `FLEET_SECURITY/fleet-security-policy.yaml`；调用方登记表放 user 自己的 `user-spring.yaml`。

**Tech Stack:**
- JDK 21、Gradle 9.9.1、Spring Boot 4.0.9、Spring Security 7.0.9（资源服务器的 `NimbusJwtDecoder`）、Spring Cloud 2025.1.4。
- Nimbus JOSE+JWT 10.4：`JWSSigner`、`ECDSAVerifier`、`JWKSourceBuilder`。
- Spring Vault 4.0.5：`VaultOperations#write`、`LifecycleAwareSessionManager`、证书认证。
- OpenBao 2.7.3 的 Transit 引擎；Terraform provider `hashicorp/vault ~> 5.14`（`vault_mount`、`vault_transit_secret_backend_key`）。
- Dubbo 3.3.7 Triple：附件即 HTTP/2 头，键要小写，头部上限缺省 32768 字节。
- MyBatis-Plus（审计字段、数据权限）、Flyway（ai-memory V7）、Testcontainers（OpenBao）。

**Spec:** `docs/superpowers/specs/2026-12-01-dubbo-service-identity-and-user-context-design.md`（第九轮，kellen-workspace `19ba910`）。本计划只覆盖“第三期：用户上下文令牌”，以及“观测与排障”“发布与回滚”“测试”“已知边界”“留给实施者”里第三期的部分。
- 第一期 2026-12-03 结项。
- 第二期 2026-12-04 以 strict 上线完成，现为 utils 2.2.4（fleet-identity 1.0.2）。

**批准：** 维护者 2026-12-07 16:41 选“本会话内联执行”，视为批准本计划，含开头 22 条取舍。第 13 条选“先不要求”：`retrieve` 不写方法权限码。执行方式：用 superpowers:executing-plans 在写计划的同一会话内联执行，最后由全新上下文的子代理复查整个分支。

## 计划层面的取舍（相对设计稿，请维护者审）

依据都已核对官方文档或上游源码（12-07 调研）：草案 -11 仍是最新稿；OpenBao 2.7.3、Spring Vault 4.0.5、Spring Security 7.0.9、Nimbus 10.4、Dubbo 3.3.7 各读了文档与源码。实施时写进台账的 `Ruling:` 行。

1. **令牌端点在 user 里自写，不用 Spring Authorization Server（SAS）**：
   - SAS 与设计稿有三处冲突：
     - 它的令牌交换只签发访问令牌，不收 `requested_token_type=…:txn_token`；
     - `subject_token` 只在它自己的授权存储里查，收不了 Keycloak 签发的访问令牌；
     - 它的 `tls_client_auth` 只比对证书的主题 DN，不认 URI SAN。
   - 对照过 5 个开源实现，没有一个用 SAS：
     - tokenetes（原 SGNL tratteria）、aramase/kontxt、authgent 是独立的专用服务；
     - keycloak-tts（Keycloak SPI 插件）与 Janssen 内置在授权服务器里。
   - 端点用 Spring MVC 写，JWT 由 Nimbus 组装与验证，签名一步交给 Transit，不手写 JOSE。
2. **Transit 签名走通用写接口**：
   - Spring Vault 4.0.5 的 `VaultTransitOperations#sign` 与 `VaultSignRequest` 没有 `marshaling_algorithm` 与 `key_version`，返回值也丢掉 `key_version`。
   - 改用 `VaultOperations#write("transit/sign/fleet-txn-token", body)`。body 四项：
     - `input`：签名输入的标准 Base64；
     - `hash_algorithm=sha2-256`；
     - `marshaling_algorithm=jws`；
     - 显式的 `key_version`。
   - 返回的 `signature` 形如 `vault:v<N>:<Base64URL 的 R‖S>`：
     - 去掉前缀直接作 JWS 第三段，不做 DER 转码。
     - `N` 与返回的 `key_version` 都要等于请求的版本，解码后必须正好 64 字节。
   - Spring Vault 跟随 Spring Cloud 管理的 4.0.x，不单独升级。
3. **签名钥轮换的参数与做法**：
   - Transit 自动轮换：`auto_rotate_period=168h`（每周一版）。OpenBao 每小时检查一次，周期最短 1 小时。
   - user 按各版本的 `creation_time` 无状态地算出阶段，稳定与灰度实例算出的结果相同：
     - 新版本一出现就发布进公钥集合，创建满 `publish-lead`（10 分钟）后才用它签名。10 分钟大于 Nimbus 缺省的 5 分钟缓存加 60 秒时钟偏差。
     - 接替者启用后，被接替的版本再保留“令牌寿命 300 秒加 60 秒偏差”，然后移出公钥集合。签名的业务上下文寿命也是 5 分钟，同样够用。
   - 不提高 `min_decryption_version`，也不 `trim`：
     - 提高前者会让旧公钥从读钥接口消失；`trim` 删除后不可恢复。
     - 代价是版本数每周加一，读钥接口的响应随之变长，记进已知边界。
   - 设计稿留给实施者的两点按实测定：`rotate` 是否适用于 `ecdsa-p256`，读各版本公钥是否要求可导出。
     - 上游文档与源码在这两点上说法相反。任务 1 的 Testcontainers 用例与任务 2 的 NAS 读回各验一次。
     - 不成立就停下问维护者，按设计稿的退路改成“每次轮换新建一把钥，`kid` 用钥名”。
4. **user 用单独的证书认证角色 `user-tts` 登录 OpenBao**：
   - 不给现有的 `user` 角色加权限：那个角色给身份续期用，令牌寿命只有 300 秒，只能签自己的证书。
   - `user-tts` 的设置：
     - `allowed_uri_sans` 为 `spiffe://github-dev/user`；
     - 令牌寿命 900 秒、最长 3600 秒；
     - 策略 `user-tts` 只有 `transit/sign/fleet-txn-token` 的 `update` 与 `transit/keys/fleet-txn-token` 的 `read`：不能 `rotate`，不能读别的钥。
   - 会话用 Spring Vault 的 `LifecycleAwareSessionManager`：到期前续期，被拒就重新登录。
   - 换证书后用新证书重新登录（设计稿“证书更换后用新证书重新登录”）：
     - 用新身份重建连 OpenBao 的客户端与会话管理器并登录，替换成功后吊销旧令牌、关闭旧客户端。
     - 不在原客户端里换密钥管理器，因为连接池里的旧连接握手时出示的仍是旧证书。
   - Spring Vault 只在 fleet-identity 内部用，它是 `implementation` 依赖。对外只给 `TransitOperations`，user 不直接接触 `VaultOperations`。
5. **令牌端点的调用方认证（RFC 8705 §2.1 `tls_client_auth`）**：
   - 第一道是第二期的 HTTP 策略：路由 `user-tts` 只许登记表里的 7 个服务与 `dev-tools`。
   - 端点里再核三项：`client_id` 必填；它必须在登记表里；`spiffe://<信任域>/<client_id>` 必须等于第二期过滤器从 TLS 握手取得的对端身份（`HttpCallerIdentity`）。
   - 任何一项不符回 401 `invalid_client`。
   - `dev-tools` 能过第一道但不在登记表里，运行验证用它做反向用例。
6. **错误响应**：
   - 照 RFC 8693 §2.2.2 与 RFC 6749 §5.2 回 400，`error` 取值：
     - `unsupported_grant_type`：`grant_type` 不对；
     - `invalid_request`：参数缺失或不对，或者主体令牌无效、按策略不收；
     - `invalid_target`：`audience` 不是本信任域；
     - `invalid_scope`：`scope` 缺失或超出登记。
   - 调用方认证失败回 401 `invalid_client`。
   - `error_description` 只放 ASCII 原因码，不放用户数据。原因码有：`user_not_found`、`user_disabled`、`tenant_denied`、`subject_mismatch`、`bad_subject_token`、`wrong_audience`、`no_user`、`subject_type_not_allowed`。
   - 成功与失败的响应都带 `Cache-Control: no-store`、`Pragma: no-cache`。
   - Transit 不可用时回 503，这不是 RFC 6749 的错误码。申请方按“暂不可用”处理，见第 11 条。
7. **`fleet.rpc` 与 `fleet.context` 的落地**：
   - `fleet.rpc` 包含 `fleet.context`。
   - 策略表里标了 `required` 的行可写 `scope`：不写就是 `fleet.rpc`，业务上下文接口写 `fleet.context`。
   - 令牌只有 `fleet.context` 时，提供方要求 `req_wl` 等于直接调用方（第一期的 mTLS 身份）。这条落实设计稿“`fleet.context` 只能用来取本服务自己的业务上下文”；`fleet.rpc` 的令牌照设计稿不要求。
   - 申请方要哪个范围由策略表推出：它是某个 `fleet.rpc` 接口的调用方就要 `fleet.rpc`，否则要 `fleet.context`。
   - `verify_configuration.py` 核对两件事：user 的登记表与上述推导一致；登记的受众与各服务资源服务器配置的受众一致（设计稿“实施时逐个核对”）。
8. **业务上下文的新契约**：
   - 新接口 `com.kellen.security.oauth2.UserContextRpcService#current()`：没有参数，返回 `SignedSecurityContext`（状态加 JWS）。
   - 旧的 `SecurityContextRpcService#resolve` 留给 `off` 模式。任务 18 从策略表删掉，下一次发版删代码。rpc-api 不变。
   - 业务上下文的 JWS 用同一把 Transit 钥签，`typ` 为 `fleet-ctx+jwt`，寿命 5 分钟。两种 JWT 靠显式类型区分，互不接受（RFC 8725 §3.11）。
   - 缓存：
     - Redis 前缀 `fleet:security:sctx:`；
     - 版本键 `fleet:security:ctx:v:<userId>` 与旧格式共用，`bumpVersion` 两种都作废；
     - 请求不带租户头时缓存键尾是 `_`，读出只核用户；带了租户头的还核租户。
9. **事务令牌会话挂在请求上**：
   - `FleetAuthenticationToken` 带一个不参与序列化的 `TxnTokenSession`。`FleetSecurityContextFilter` 在请求期间把它绑到线程，请求结束即丢弃。
   - 会话懒申请，一个请求至多一次；并发的首次使用也只申请一次。
   - 会话创建时记下灰度快照与来源地址。申请可能发生在响应式线程上，也要按原请求的灰度选 user 实例。
   - 取公钥集合不看灰度，在 `CanaryContext.callWith(null, …)` 里固定取稳定 user：公钥缓存是全局的，不能随触发它的那个请求走灰度；各实例共用一把钥，取到的内容相同。
10. **资源服务器接受入站的 `Txn-Token` 头**：
    - 写在 utils 的认证转换器里，各服务通用；ai-agent 收 ai 的调用时用到。
    - 核对五项：
      - 验签通过；
      - 范围含 `fleet.rpc`；
      - `sub` 等于访问令牌的 `user_id`；
      - `tctx.idp_sub` 等于访问令牌的 `sub`；
      - 有租户头时，租户头等于 `tctx.tenant_id`。
    - 都通过就沿用这张，不再申请。网关剥掉外部请求的这个头，所以只有信任域内的调用方能带它。
11. **permissive 与 strict 的具体行为**：
    - 提供方与入站头：验不过时，permissive 记“本该拒绝”并照常执行，但不建立用户上下文；strict 拒绝。
    - 资源服务器取上下文时遇到令牌服务或 RPC 的技术故障：permissive 退回旧的 `resolve` 并记“本该拒绝”；strict 回 503。
    - 令牌服务明确拒绝（停用、租户不可访问等）：两档都不退回，用现有的 403 文案。
    - 开关经 Nacos 实时生效，哪个方向都能切。它只在应用层，不涉及端口与握手，所以不像前两期那样按启动锁定。
    - 不是 `off` 时，要求同一次配置快照里 RPC 与 HTTP 的实际模式都是 `strict`。不满足时这次的用户上下文模式不生效，保持原值并记错误日志；启动时不满足则直接失败。
12. **提供方过滤器的位置与范围**：
    - 注解 `@Activate(group = PROVIDER, order = 100)`，排在服务身份过滤器（-20000）与上下文传递过滤器（0）之后。令牌里的租户覆盖附件写入的租户，结束时恢复原值。
    - 读完就从服务端上下文删掉附件，不往下游转。消费方过滤器也先删掉调用上可能残留的附件，再按绑定的会话写入。
    - 对 `UserContextRpcService` 只验证并绑定令牌，不在过滤器里建业务上下文，否则会自己调自己。
    - 带了令牌就验，处置按模式。
    - 两个新过滤器的名字加进 `IdentityFilterGuard`：被 `-kellenTxnTokenConsumer` 一类配置排除时启动失败。
    - 附件大小：令牌约 1 KB，Triple 头部上限 32768 字节。集成测试断言令牌不超过 4 KB。
13. **`RagRetrievalRpcService#retrieve` 先不要求权限码（维护者 12-07 16:41 选定）**：
    - 设计稿的示例写的是 `rag:retrieval:use`。这个权限码现在只授给管理类角色，而对话对所有登录用户开放；照抄会让普通用户的 RAG 检索全部被拒。
    - `methods` 机制照做，用测试接口验证。
    - 另外两个做法：写一个迁移，把这个权限码授给普通角色；或者照示例写上。
14. **user 的两处修正**：
    - `getUserById` 用 `TenantBoundary.canAccess(参数租户)` 判断，交给 `UserContextGuard` 处置：租户必须等于令牌租户，平台超级管理员除外。
    - `AuthGrantServiceImpl#findResourcesByUserId` 的 `finally` 原来是 `DataPermissionContextHolder.clear()`：
      - 它会清掉外层 `AuthQueryScope.inTenant` 设的忽略标记，随后的 `rolesOf` 就受数据权限限制了。
      - 提供方线程开始带用户上下文后，这个潜在缺陷会显出来。
      - 改为恢复进入前的状态。
15. **受影响的查询**：逐个列在 Global Constraints 的表里，每项都有前后对比的测试。
16. **ai-memory 的调用方记录**：
    - `caller` 记发起方，取事务令牌 `req_wl` 的服务名；没有令牌（`off`）时取直接调用方。
    - 新列 `direct_caller` 记直接调用方（mTLS 身份），加在检索时写入的 `ai_memory_event`、`ai_memory_retrieval_eval` 两张表（V7）。
    - 请求体里的 `caller` 不再读取，也不再必填。rpc-api 不改。
17. **版本：各仓都升补丁版本**：
    - 依据：`VERSIONING_SPEC.md` 规定兼容的修复与增强升补丁，不兼容的 API、数据库、配置、RPC 契约变化才评估次版本。
    - 本期都向后兼容：
      - 契约与配置键都是新增，开关缺省 `off`，旧接口下一次发版才删；
      - ai-memory 只加可空列；
      - `FleetAuthenticationToken`、`SecurityUserCache` 都是加构造方法，原有的保留。
    - 版本号：
      - utils 2.2.5、fleet-identity 1.0.3；
      - 改代码的服务：user 1.6.8、ai 2.1.2、ai-agent 0.6.1、ai-memory 1.4.5、gateway 1.4.1；
      - 只升级的服务：rag 1.6.1、message 1.5.7、mcp 1.5.5、report 1.4.5；
      - rpc-api 2.0.0 不变。
    - 和第二期不同：第二期升次版本（utils 2.2.0），是因为迁了配置键，属不兼容。下一次发版删旧 `resolve` 属不兼容的 RPC 契约变化，届时再评估次版本。
18. **Git 模板与运行中一致**：
    - `fleet-security-policy.yaml` 的 `http.mode` 改 `strict`：运行中早已是 strict，模板还写着 off。
    - 删掉旧键 `fleet.security.rpc.trust-domain`：第二期已从 Nacos 删掉。
    - 改模板前先从 Nacos 读回核对。
    - `verify_configuration.py` 补上 RPC 一节的检查。
19. **告警**：`alerts.yaml` 加 `FleetTransitSignFailures`，条件 `increase(fleet_identity_transit_sign_seconds_count{result="failure"}[5m]) > 0`。依据是设计稿“OpenBao 不可用时签不出新令牌，外部请求失败并告警”。
20. **`rctx` 与 `txn` 的取值**：
    - `req_ip` 用 `IpUtils.getClientIp(request)`，只作记录，不参与判断。
    - `transport` 取 `X-Forwarded-Proto` 的最后一个值；没有这个头就取请求的 scheme，dev 里是 `http`。
    - `authn` 固定为 `keycloak`；`txn` 用随机 UUID。
21. **令牌端点的路径不要访问令牌**：
    - user 的 `fleet.security.oauth2.permit-paths` 加 `/internal/tts/**`。这两个路径靠 mTLS 策略与端点自己的调用方认证保护。
    - Spring Boot 绑定列表时整体替换，要连同缺省的四项写全。
22. **user 怎么校验各种受众的主体令牌**（设计稿留给实施者）：
    - 另建一个解码器，`jwk-set-uri` 与签发方同 user 的资源服务器，受众按调用方登记表逐个核对。
    - user 自己的资源服务器仍只收 `github-api`，配置不改。

## Global Constraints

- **范围**：
  - utils：
    - 主模块：新包 `com.kellen.security.txn`，以及 `security.oauth2`、`security.rpc`、`config.dubbo.tls`；
    - 子项目 `fleet-identity` 的 `identity.openbao`；
    - `ops/github-dev` 的 Nacos 模板、OpenBao Terraform、observability、`verify_configuration.py` 与测试；
    - `docs/ai-coding`、README。
  - 服务：
    - user、ai、ai-agent、ai-memory、gateway 改代码；
    - rag 只加一个测试并升级；message、mcp、report 只升级；
    - rpc-api、admin-web、检索引擎不改。
  - kellen-workspace：本计划与台账。台账放 `.superpowers/sdd/phase3/`，该目录被忽略。
  - NAS：只经 Terraform 改 OpenBao（Transit 挂载、钥、策略、角色），不改编排。
  - 私有工具在 `~/.config/kellen-github/tools/`，不进 Git。
- **设计第三期的硬要求**：
  - 令牌端点照草案 -11 第 11 节、RFC 8693、RFC 8705 §2.1。处理顺序：白名单 → 访问令牌 → `resolve` 的规则 → 范围 → 签发。
  - 令牌格式照设计稿第 2 节：
    - `typ` 为 `txntoken+jwt`，`alg` 为 ES256；
    - `iss` 为 `spiffe://github-dev/user`，`aud` 为 `github-dev`，寿命 300 秒；
    - 不放权限码、角色、数据范围，也不放访问令牌；
    - 声明名与 `typ` 集中在 `TxnTokens` 一个类里。
  - 一个外部请求至多一张：用到才申请，请求结束即丢弃，不跨请求复用。
  - 事务令牌只在本请求的内存里，不进 Redis、日志、Nacos、Git；日志只记 `txn`。
  - 访问令牌只发给令牌端点，不进任何附件。
  - 提供方先验证再建立用户上下文：
    - 附件里的租户与令牌不一致就拒绝；
    - 不要求 `req_wl` 等于直接调用方，`fleet.context` 令牌除外（取舍 7）。
  - 签名钥只在 OpenBao Transit 里，类型 `ecdsa-p256`，不可导出。公钥集合只在内部 mTLS 端口上提供。
  - 网关对所有入站请求剥掉 `Txn-Token` 头。
  - 测试用的证书与签名钥在测试运行时生成，不把私钥提交进仓库。
- **用户上下文模式**（键 `fleet.security.user-context.mode`）：

  | 模式 | 资源服务器 | Dubbo 消费方 | Dubbo 提供方 |
  |---|---|---|---|
  | `off` | 照旧用 `resolve(userId, 租户)` 取业务上下文，不申请事务令牌 | 不带 `txn-token` | 不读不验，附件照样删掉 |
  | `permissive` | 凭事务令牌取签名的业务上下文。技术故障时退回 `resolve`，记“本该拒绝”；令牌服务的拒绝照常回 403 | 要求用户上下文的接口带 `txn-token`；拿不到就照常调用，记“本该拒绝” | 带了就验，验过就建立用户上下文；没带或验不过就记“本该拒绝”、不建用户上下文、照常执行 |
  | `strict` | 同上，但技术故障不退回，回 503 | 拿不到令牌就不发请求 | 没带、验不过、权限码缺失都拒绝 |

  - 开关实时生效，哪个方向都能切（取舍 11）。
  - 不是 `off` 时，同一次配置快照里 RPC 与 HTTP 的实际模式都必须是 `strict`。
- **策略表**：放 Nacos `FLEET_SECURITY/fleet-security-policy.yaml`。下面是目标形态，只列改动，其余不变：

  ```yaml
  fleet:
    security:
      trust-domain: github-dev
      user-context:
        mode: off                       # 任务 18 逐档改
      rpc:
        mode: "strict"
        services:
          "[com.kellen.security.oauth2.UserContextRpcService]":
            provider: user
            callers: [ai, ai-agent, ai-memory, mcp, message, rag, report]
            user-context: required
            scope: fleet.context
          "[com.kellen.security.oauth2.SecurityContextRpcService]":   # 旧接口：任务 18 第 5 步删
            provider: user
            callers: [ai, ai-agent, ai-memory, mcp, message, rag, report]
          "[com.kellen.rpc.user.UserRpcService]":
            provider: user
            callers: [message]
            user-context: required
          "[com.kellen.rpc.rag.RagRetrievalRpcService]":
            provider: rag
            callers: [ai]
            user-context: required      # 不写 methods，见取舍 13
          "[com.kellen.rpc.memory.MemoryRetrievalRpcService]":
            provider: ai-memory
            callers: [ai-agent]
            user-context: required
      http:
        mode: "strict"
        routes:
          user-tts: {service: user, paths: ["/internal/tts/**"], callers: [ai, ai-agent, ai-memory, mcp, message, rag, report, dev-tools]}
  ```

  - `scope` 不写就是 `fleet.rpc`。
  - `methods.<方法名>.authority` 可选，本期没有接口用到。
- **调用方登记表**：放 user 的 `user-spring.yaml`。照设计稿原样，另加签名钥与 OpenBao 角色两项：

  ```yaml
  fleet:
    security:
      tts:
        token-lifetime: 300s
        openbao-role: user-tts
        signing-key:
          name: fleet-txn-token
          publish-lead: 10m
        requesters:
          ai:        { audiences: [github-api], scopes: [fleet.rpc] }
          ai-agent:  { audiences: [github-ai-agent], scopes: [fleet.rpc] }
          message:   { audiences: [github-api], scopes: [fleet.rpc] }
          ai-memory: { audiences: [github-api], scopes: [fleet.context] }
          mcp:       { audiences: [github-mcp], scopes: [fleet.context] }
          rag:       { audiences: [github-api], scopes: [fleet.context] }
          report:    { audiences: [github-api], scopes: [fleet.context] }
  ```

  12-07 已核对：上面的受众与各服务 `*-spring.yaml` 的 `audiences` 一致。
- **受影响的查询**：设计第三期第 4 节要求逐个列出。“之前”指提供方线程上没有用户上下文。

  | 服务 | 入口 | 涉及的查询或写入 | 之前 | 之后 | 前后对比的测试 |
  |---|---|---|---|---|---|
  | user | `UserRpcService#getUserById` | 按 ID 查 `auth_user`（受数据权限约束） | 数据权限不生效 | 按调用用户的数据范围限制；参数租户须等于令牌租户，平台超管除外 | 任务 12 |
  | user | 业务上下文计算（新接口、令牌端点、本地来源） | 用户、角色、资源、数据范围（`AuthQueryScope` 包着） | 忽略租户与数据权限 | 相同。另修 `findResourcesByUserId` 清掉外层忽略标记的缺陷 | 任务 12 |
  | ai-memory | `MemoryRetrievalRpcService#retrieve` | 写 `ai_memory_event`、`ai_memory_retrieval_eval` | `create_by`、`update_by` 为空；`caller` 取请求体 | 填真实用户；`caller` 记发起方，新列 `direct_caller` 记直接调用方 | 任务 15 |
  | ai-memory | 同上 | 按租户读记忆 | 租户取附件 | 租户取令牌，与附件不一致就拒绝 | 任务 15 |
  | rag | `RagRetrievalRpcService#retrieve` | 不用 MyBatis，租户取租户上下文 | 取自附件 | 取自令牌 | 任务 16 |

- **指标**（名字是本计划定的）：
  - `fleet.identity.transit.sign`：Timer，标签 `result`，开百分位直方图（fleet-identity）。
  - `fleet.tts.tokens`：标签 `requester`、`result`、`reason`（user）。
  - `fleet.tts.signing.key.active.version`：仪表（user）。
  - `fleet.user.context.decisions`：标签 `link`、`side`、`service`、`result`、`reason`（utils）。
  - `fleet.txn.token.acquisitions`：标签 `result`（utils）。
  - `fleet.txn.jwks.fetches`：标签 `result`（utils）。
- **其余照第一、二期**：
  - 主流规则：按 GitHub 多个主流项目的多数做法与官方文档、RFC；偏离写 `Ruling:` 并附依据。
  - 私钥、证书内容、令牌不进日志、Redis、Nacos、Git。
  - 不打印 IPv4 地址与 9 位以上数字串；私有工具只输出计数、状态码与服务名。
  - IDEA 运行配置不挂 JVM 参数。重启用 IDEA MCP 的 Debug 停止加按名启动，不传覆盖参数；改了依赖先请维护者在 IDEA 重新加载 Gradle。
- **Git 与发布**：
  - 开工、提交前、推送前都 `git fetch`；远端前进就 rebase、重跑验证；不强推。
  - 分支与工作树：
    - 各仓在工作树里开 `codex/phase3-user-context` 分支，工作树放外盘任务临时工作区下本任务的目录（维护者的全局规则）；
    - 每个仓库交付时快进合入 main 并推送，然后删掉分支与工作树。
  - 推送后读回精确提交的 CI。user、ai、message、gateway 用 `gh workflow run CI --ref main` 手动触发；遇到 Maven Central 429 就重跑失败的作业。
  - utils 发布：
    - 用 `./gradlew :fleet-identity:publish :publish`：fleet-identity 这次换了版本，所以两个都发。
    - 发布前后用 `maven-probe.py` 与 `maven-readback.py`。
  - 提交信息结尾加 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- **回滚**：
  - 开关改回上一档，实时生效；或者各服务退回上一版本。Transit 钥与策略留着，不影响旧版本。
  - 任务 18 删掉旧接口那一行之后，要回到 `off` 得先把它加回。
- **版本**：见取舍 17。

## Review Focus

1. **同一请求里并发首次用到令牌**：ai 的流式对话里，RAG 检索与 ai-agent 调用可能同时第一次用到令牌，也只申请一张。任务 5 加 `concurrentFirstUseAcquiresOnce`。
2. **灰度请求**：申请令牌按原请求的灰度走，选不到不回落；取公钥集合不看灰度，始终取稳定 user。任务 5 加 `acquisitionRunsUnderTheCanaryCapturedAtCreation`，任务 3 加 `jwksFetchIgnoresTheRequestCanary`。
3. **不带租户头的请求**：令牌里的租户由 user 定为缺省租户，缓存键用 `_`，读出只核用户；带了租户头的按租户核。任务 6 加 `defaultTenantRequestCachesUnderUnderscoreAndVerifies`。
4. **轮换边界**：新钥启用后，旧钥签的令牌到期前仍能验过；新 `kid` 第一次出现时，验证方重取一次公钥集合。任务 10 加 `tokenSignedWithTheRetiringKeyVerifiesUntilItExpires`。
5. **Redis 不可用或副本损坏**：绕过 Redis 或重新加载，绝不当成用户被拒。任务 6 加 `redisDownStillLoadsAndVerifies`、`tamperedRedisCopyIsReloaded`。

---

### Task 1: fleet-identity：OpenBao 会话与 Transit 客户端

**Files:**
- Create（`utils/fleet-identity/src/main/java/com/kellen/security/identity/openbao/`）：`TransitOperations.java`、`OpenBaoTransit.java`、`OpenBaoSession.java`（包内可见）、`TransitKey.java`、`TransitKeyVersion.java`、`TransitUnavailableException.java`。
- Create：`utils/fleet-identity/src/testFixtures/java/com/kellen/security/identity/openbao/FakeTransit.java`。
- Modify：
  - `IdentityProperties.java`：`OpenBao` 一节加 `transit-mount`，缺省 `transit`。
  - `utils/fleet-identity/build.gradle`：`version = '1.0.3'`。依赖不变，`spring-vault-core` 已经在。
- Test：`utils/fleet-identity/src/test/java/com/kellen/security/identity/openbao/OpenBaoTransitTest.java`、`OpenBaoSessionTest.java`；`OpenBaoContainerIT.java` 加用例。

**Interfaces:**
- Consumes：
  - 第一、二期的 `IdentityProperties`；
  - `WorkloadIdentitySource#current()` 与 `#subscribe(Consumer<WorkloadIdentity>)`；
  - `OpenBaoTlsClients.forCertificateLogin(OpenBaoSettings, WorkloadIdentity)`：登录用的客户端，绑定传入的那张证书；
  - Spring Vault 的 `VaultTemplate`、`LifecycleAwareSessionManager`、`ClientCertificateAuthentication`：都只在包内用，不进公开签名。
- Produces：
  - `interface TransitOperations`：
    - `byte[] signJws(String key, int version, byte[] signingInput)`：返回 64 字节的 R‖S。
    - `TransitKey readKey(String key)`。
  - `record TransitKey(String name, int latestVersion, SortedMap<Integer, TransitKeyVersion> versions)`。
  - `record TransitKeyVersion(int version, Instant createdAt, ECPublicKey publicKey)`。
  - `final class OpenBaoTransit implements TransitOperations, AutoCloseable`：
    - `static OpenBaoTransit login(IdentityProperties properties, WorkloadIdentitySource source, String role, MeterRegistry registry)`：
      - 以证书认证登录指定角色；
      - 挂载点取 `transit-mount`；
      - 生产环境的 `registry` 传 `Metrics.globalRegistry`，同 `IdentityMetrics`。
    - 包内构造 `(Supplier<VaultOperations> operations, String mount, MeterRegistry registry)`，给单元测试用。
    - 签名记 Timer `fleet.identity.transit.sign`，标签 `result` 取 `success` 或 `failure`。
    - `void close()`：吊销令牌并关闭客户端。
  - 包内的 `OpenBaoSession`：
    - 持有当前的 `VaultTemplate` 与 `LifecycleAwareSessionManager`：到期前续期，续不上就重新登录。
    - 订阅换证事件：用新身份经 `forCertificateLogin` 重建客户端与会话管理器并登录；替换成功后吊销旧令牌、关闭旧客户端（取舍 4）。
    - `VaultOperations operations()`：总是返回当前那一份。
  - `class TransitUnavailableException extends RuntimeException`：网络错误、非 2xx 响应、返回的版本或长度不对时抛出。
  - 测试夹具 `FakeTransit implements TransitOperations`：
    - 构造 `(Clock clock)`；内存里每个版本一把 P-256 钥。
    - `int rotate()`、`void failNextSign()`。
    - 签名用 JDK 的 `SHA256withECDSAinP1363Format`。

- [ ] **Step 1: 写失败的测试**

```java
class OpenBaoTransitTest {   // VaultOperations 用 Mockito 替身
    @Test void signSendsJwsMarshalingSha256AndTheExplicitVersion() {
        transit.signJws("fleet-txn-token", 3, "h.p".getBytes(US_ASCII));
        verify(ops).write("transit/sign/fleet-txn-token", Map.of("input", "aC5w", "hash_algorithm", "sha2-256",
                "marshaling_algorithm", "jws", "key_version", 3));
    }
    @Test void stripsTheVaultPrefixAndReturnsTheRawSignature() { /* signature=vault:v3:<64 字节的 Base64URL>、key_version=3 → 64 字节 */ }
    @Test void aSignatureFromAnotherVersionIsRejected() { /* 请求 3，返回 vault:v4:… 或 key_version=4 → TransitUnavailableException */ }
    @Test void aSignatureThatIsNot64BytesIsRejected() { /* 63、65 字节 → TransitUnavailableException */ }
    @Test void readKeyParsesEveryVersionsPublicKeyAndCreationTime() { /* keys.1、keys.2 的 public_key（PEM）与 creation_time → latestVersion=2 */ }
    @Test void failuresAreTimedAndCounted() { /* write 抛异常 → fleet.identity.transit.sign{result=failure} 计 1 */ }
}
class OpenBaoSessionTest {   // MockWebServer 开双向 TLS 替代 OpenBao，记下每次握手出示的客户端证书
    @Test void logsInWithTheGivenRole() { /* 登录请求体带 name=user-tts */ }
    @Test void rebuildsTheClientAndLogsInAgainAfterRotation() {
        /* 换证事件后：新登录的握手出示新证书的序列号；之后的签名请求带新令牌；旧令牌被 revoke-self 吊销 */ }
    @Test void aFailedReLoginKeepsTheCurrentSession() { /* 新证书登录失败：operations() 仍是原来那份，记 WARN，下一次换证或续期时再试 */ }
}
class OpenBaoContainerIT {   // 追加。本机没有 Docker 时跳过，看 CI 结果
    @Test void transitJwsSignatureIsRawEs256ThatNimbusVerifies() { /* 64 字节；用 readKey 的 v1 公钥建 ECDSAVerifier，验签为真 */ }
    @Test void rotateWorksForEcdsaP256AndReadKeyListsEveryVersionWithoutExportable() { /* rotate 后 latest_version=2，两版都有 public_key 与 creation_time */ }
    @Test void userTtsPolicyOnlySignsAndReadsItsOwnKey() { /* 签别的钥、rotate、读别的钥都是 403 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :fleet-identity:test --tests '*Transit*' --tests '*OpenBaoSession*'`
Expected: FAIL，类型不存在。

- [ ] **Step 3: 实现** Produces 列出的类型。`OpenBaoTlsClients` 与证书签发客户端不改，第一、二期的 OpenBao 用例照旧通过。

- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew :fleet-identity:test`
Expected: PASS。`OpenBaoContainerIT` 推送后看 CI：`rotate` 或读公钥的用例不成立就停下，按取舍 3 问维护者。

- [ ] **Step 5: 提交**

```bash
git add fleet-identity && git commit -m "feat: fleet-identity 加 OpenBao 会话与 Transit 签名客户端（JWS 签名格式、按版本签名、读各版本公钥）"
```

### Task 2: OpenBao：Transit 钥、`user-tts` 策略与证书认证角色

**Files:**
- Create：`utils/ops/github-dev/openbao/terraform/transit.tf`：
  - `vault_mount "transit"`：`path = "transit"`、`type = "transit"`；
  - `vault_transit_secret_backend_key "txn_token"`：`name = "fleet-txn-token"`、`type = "ecdsa-p256"`、`exportable = false`、`deletion_allowed = false`、`auto_rotate_period = 604800`。
- Modify：
  - `locals.tf`：`txn_signing_key = "fleet-txn-token"`。
  - `policies.tf`：`vault_policy "user_tts"`，名字 `user-tts`，内容：
    - `path "transit/sign/fleet-txn-token" { capabilities = ["update"] }`
    - `path "transit/keys/fleet-txn-token" { capabilities = ["read"] }`
  - `auth.tf`：`vault_cert_auth_backend_role "user_tts"`，名字 `user-tts`：
    - 信任包同各服务的角色；
    - `allowed_uri_sans = ["spiffe://${local.trust_domain}/user"]`；
    - `token_ttl = 900`、`token_max_ttl = 3600`、`token_policies = ["user-tts"]`。
  - `ops/github-dev/tests/test_openbao_ops.py`：第 287 行“只有一个签发策略”的断言改为按名字核对。
- 私有：Create `~/.config/kellen-github/tools/bao_transit.py`，三个子命令：
  - `status`：钥的类型、`exportable`、`auto_rotate_period`、各版本号与创建时间，不打印公钥。
  - `probe`：用 user 的身份文件以 `user-tts` 登录，核对 Step 5 的各项，只打印状态码。
  - `rotate`：维护者经 Keycloak 登录后手动轮换一次（任务 18 用），登录做法同 `bao_terraform.py`。

**Interfaces:**
- Consumes：第一期的 Terraform 与 `bao_terraform.py`（维护者经 Keycloak 登录，令牌用完吊销）。
- Produces：OpenBao 上的 `transit/` 挂载、钥 `fleet-txn-token`、策略 `user-tts`、证书认证角色 `user-tts`。

- [ ] **Step 1: 写失败的测试**：
  - `test_txn_signing_key_is_ecdsa_p256_not_exportable_and_rotates_weekly`：`transit.tf` 里钥的 `type = "ecdsa-p256"`、`exportable = false`、`deletion_allowed = false`、`auto_rotate_period = 604800`，挂载 `type = "transit"`。
  - `test_user_tts_policy_only_signs_and_reads_the_txn_key`：策略 `user-tts` 正好两条 `path`：`transit/sign/fleet-txn-token` 为 `["update"]`，`transit/keys/fleet-txn-token` 为 `["read"]`；没有通配符。
  - `test_user_tts_role_accepts_only_the_user_identity`：`allowed_uri_sans` 只有 `spiffe://${local.trust_domain}/user`，`token_policies` 只有 `user-tts`，`token_ttl = 900`、`token_max_ttl = 3600`。
  - 第 287 行原断言改为：签发策略按服务各一条、名字为 `<服务>-sign`，另有且只有一条 `user-tts`。
- [ ] **Step 2: 跑测试，确认失败**

Run: `python3 -m pytest ops/github-dev/tests -q -k "openbao or tts"`
Expected: FAIL。

- [ ] **Step 3: 实现**：按 Files 改 Terraform。
- [ ] **Step 4: 计划与应用**：
  1. `python3 -I bao_terraform.py plan -detailed-exitcode`：只新增 4 个资源，不改不删已有资源。维护者的 Keycloak 登录页在后台 Chrome 里打开，由 1Password 代填。
  2. `python3 -I bao_terraform.py apply -auto-approve`。
- [ ] **Step 5: 核对**：在 NAS 上实跑 `bao_transit.py status` 与 `probe`，只记状态码：
  - 钥为 `ecdsa-p256`，不可导出，`auto_rotate_period` 为 168h，当前版本 1。
  - `user-tts` 登录成功；签 v1 得到 64 字节签名，用读到的公钥验签通过。
  - 不开导出，读钥接口也带公钥（取舍 3 的实测）。
  - 用 `user-tts` 的令牌签别的钥、`rotate`、调 `pki/sign/user`，都是 403。
  - `rotate` 能否用于 `ecdsa-p256`，以任务 1 的 Testcontainers 用例为准；NAS 上到任务 18 轮换时再看一次。
  - 有不成立的项就按取舍 3 停下问维护者。
- [ ] **Step 6: 提交**：utils 一笔（Terraform 与测试），推送并读回 CI。

### Task 3: utils：事务令牌验证、公钥集合与签名的业务上下文编解码

**Files:**
- Create（`utils/src/main/java/com/kellen/security/txn/`）：`TxnTokens.java`、`VerifiedTxnToken.java`、`TxnTokenVerifier.java`、`TxnTokenRejectedException.java`、`SignedContextCodec.java`、`RemoteTxnJwkSetSource.java`、`TxnJwkSources.java`、`FleetTxnTokenAutoConfiguration.java`（登记进 `AutoConfiguration.imports`）。
- Create：`utils/src/testFixtures/java/com/kellen/security/txn/test/TestTxnTokens.java`。
- Test：`utils/src/test/java/com/kellen/security/txn/TxnTokenVerifierTest.java`、`SignedContextCodecTest.java`、`RemoteTxnJwkSetSourceTest.java`。

**Interfaces:**
- Consumes：
  - 第二期的 `FleetInternalHttp#restClient(String service)`；
  - traffic-canary 的 `CanaryContext.callWith(Snapshot, Supplier)`，传 `null` 表示走稳定实例；
  - `SecurityUser`、`JsonUtil`；第一期的 `SpiffeId`。
- Produces：
  - `final class TxnTokens`：常量与小工具。草案以后改名时只改这里。
    - 类型：`TYPE = "txntoken+jwt"`、`MEDIA_TYPE = "application/txntoken+jwt"`、`CONTEXT_TYPE = "fleet-ctx+jwt"`。
    - URN：
      - `GRANT_TYPE = "urn:ietf:params:oauth:grant-type:token-exchange"`；
      - `TOKEN_TYPE = "urn:ietf:params:oauth:token-type:txn_token"`；
      - `ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"`；
      - `SELF_SIGNED_TYPE`、`UNSIGNED_JSON_TYPE`。
    - 传递：`HTTP_HEADER = "Txn-Token"`、`ATTACHMENT = "txn-token"`。
    - 范围：`SCOPE_RPC = "fleet.rpc"`、`SCOPE_CONTEXT = "fleet.context"`。
    - 声明名：`txn`、`req_wl`、`tctx`、`rctx`、`tenant_id`、`idp_sub`、`req_ip`、`authn`、`transport`。
    - 路径：`TOKEN_PATH = "/internal/tts/token"`、`JWKS_PATH = "/internal/tts/jwks"`。
    - `CLOCK_SKEW = Duration.ofSeconds(60)`。
    - `static String issuer(String trustDomain)`：返回 `spiffe://<信任域>/user`。
    - `static boolean satisfies(Set<String> granted, String required)`：`fleet.rpc` 包含 `fleet.context`。
  - `record VerifiedTxnToken(String txn, String userId, String tenantId, String idpSubject, Set<String> scopes, SpiffeId requestingWorkload, Instant expiresAt, String compact)`：`toString()` 只带 `txn`。
  - `final class TxnTokenVerifier`：
    - 构造 `(JWKSource<SecurityContext> keys, String trustDomain, Clock clock)`。
    - `VerifiedTxnToken verify(String compact)`：失败抛 `TxnTokenRejectedException`。
    - 按下面的顺序逐项核对，不交给框架的缺省流程：
      1. 能解析；
      2. `typ` 是 `txntoken+jwt` 或 `application/txntoken+jwt`；
      3. `alg` 只许 ES256；
      4. 按 `kid` 选钥，用 `ECDSAVerifier` 验签；
      5. `iss` 等于 `TxnTokens.issuer(信任域)`，`aud` 等于信任域；
      6. `exp`、`iat` 各留 60 秒偏差；
      7. `txn`、`sub`、`scope`、`req_wl`、`tctx.tenant_id` 必须都有。
    - 原因码（`reason()`）：`malformed`、`bad_type`、`bad_algorithm`、`unknown_key`、`bad_signature`、`wrong_issuer`、`wrong_audience`、`expired`、`issued_in_future`、`missing_claim`。
  - `final class SignedContextCodec`：构造 `(JWKSource<SecurityContext> keys, String trustDomain, Clock clock)`。
    - `String encode(SecurityUser user, Instant issuedAt, Duration lifetime, String kid, JWSSigner signer)`：`typ` 为 `fleet-ctx+jwt`；`sub` 为用户 ID；另有 `tenant_id`，以及 `ctx`（`SecurityUser` 的 JSON）。
    - `Optional<SecurityUser> decode(String jws, String expectedUserId, String expectedTenantOrNull)`：签名、`typ`、`iss`、`aud`、有效期、用户都对才有值。`expectedTenantOrNull` 为空时不核租户。
  - `final class RemoteTxnJwkSetSource implements JWKSetSource<SecurityContext>`：
    - 经内部 HTTP 客户端 `GET https://user` 加 `JWKS_PATH`，在 `CanaryContext.callWith(null, …)` 里执行。
    - 计 `fleet.txn.jwks.fetches`，标签 `result`。
  - `final class TxnJwkSources`：`static JWKSource<SecurityContext> remote(FleetInternalHttp http)`。用 `JWKSourceBuilder` 的缺省值：缓存 5 分钟、刷新超时 15 秒、提前刷新、重取限频 30 秒。
  - `FleetTxnTokenAutoConfiguration` 的 bean：
    - `txnJwkSource`：`@ConditionalOnMissingBean(name = "txnJwkSource")`，user 换成本地的；
    - `TxnTokenVerifier`、`SignedContextCodec`。
  - 测试夹具 `TestTxnTokens`：
    - 测试时生成 P-256 钥，`kid` 为 `fleet-txn-token.v1`。
    - 方法：
      - `JWKSource<SecurityContext> jwkSource()`；
      - `String mint(Consumer<JWTClaimsSet.Builder> claims)`；
      - `String mint(Consumer<JWSHeader.Builder> header, Consumer<JWTClaimsSet.Builder> claims)`；
      - `void rotate()`：加 v2；
      - `JWSSigner signer()`。
    - 缺省声明：
      - `iss` 为 `spiffe://github-dev/user`，`aud` 为 `github-dev`，`exp` 为签发后 300 秒，`txn` 随机；
      - `sub` 为 `u1`，`scope` 为 `fleet.rpc`，`req_wl` 为 `spiffe://github-dev/ai`；
      - `tctx` 为 `{tenant_id: t1, idp_sub: kc-1}`。

- [ ] **Step 1: 写失败的测试**

```java
class TxnTokenVerifierTest {
    @Test void acceptsAWellFormedToken() {
        VerifiedTxnToken v = verifier.verify(tokens.mint(c -> {}));
        assertThat(v.userId()).isEqualTo("u1"); assertThat(v.tenantId()).isEqualTo("t1"); assertThat(v.idpSubject()).isEqualTo("kc-1");
        assertThat(v.scopes()).containsExactly("fleet.rpc"); assertThat(v.requestingWorkload().serviceName()).isEqualTo("ai");
    }
    @Test void acceptsTheMediaTypeFormOfTyp() { /* typ=application/txntoken+jwt 通过 */ }
    @ParameterizedTest @MethodSource void rejectsWithReason(String compact, String reason) {
        /* 用另一把钥签、kid 不变 → bad_signature；typ=JWT 或 fleet-ctx+jwt → bad_type；alg=HS256、none、ES384 → bad_algorithm；
           aud=other-td → wrong_audience；iss=spiffe://github-dev/ai → wrong_issuer；exp=now-61s → expired；iat=now+61s → issued_in_future；
           缺 txn、sub、scope、req_wl、tctx.tenant_id 之一 → missing_claim；不是三段式 → malformed */
        assertThatThrownBy(() -> verifier.verify(compact)).isInstanceOf(TxnTokenRejectedException.class)
                .extracting("reason").isEqualTo(reason);
    }
    @Test void expiryAllowsSixtySecondsOfSkew() { /* exp=now-59s 通过 */ }
    @Test void anUnknownKidTriggersOneRefetch() { /* 远端换成 v1+v2 后用 v2 签：远端一共被取 2 次；同一 kid 再验不再取 */ }
    @Test void unknownKidRefetchesAreRateLimited() { /* 30 秒内第二个不认识的 kid 不再取，原因 unknown_key */ }
    @Test void toStringNeverContainsTheToken() { /* 含 txn，不含令牌的任何一段 */ }
}
class SignedContextCodecTest {
    @Test void roundTripsTheSecurityUser() { /* 权限码、角色、数据范围、租户逐项相等 */ }
    @Test void aTamperedPayloadIsRejected() { /* 改载荷一个字符 → 空 */ }
    @Test void aTxnTokenIsNotAcceptedAsAContextAndViceVersa() { /* decode(事务令牌) 为空；verify(上下文 JWS) 抛 bad_type */ }
    @Test void anotherUsersContextIsRejected() { /* 期望 u2 → 空 */ }
    @Test void tenantIsCheckedOnlyWhenRequested() { /* JWS 是 t1：期望 t2 → 空；期望 null → 有值 */ }
    @Test void anExpiredContextIsRejected() { /* 超过 5 分钟加 60 秒 → 空 */ }
}
class RemoteTxnJwkSetSourceTest {   // 内部 HTTP 客户端用测试替身，记下每次请求落到的实例
    @Test void jwksFetchIgnoresTheRequestCanary() { /* CanaryContext 绑着含 user 的灰度授权：请求落到稳定 user，灰度实例收到 0 个 */ }   // Review Focus 2
    @Test void fetchFailuresAreCountedAndSurfaceAsKeySourceErrors() { /* fleet.txn.jwks.fetches{result=failure} 计 1 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :test --tests 'com.kellen.security.txn.*'`
Expected: FAIL，类型不存在。

- [ ] **Step 3: 实现** Produces 列出的类型。
- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，连跑三轮（`--rerun`）。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 事务令牌验证、远端公钥集合与签名的业务上下文编解码"
```

### Task 4: utils：策略表扩展、用户上下文模式与判定

**Files:**
- Modify：`utils/src/main/java/com/kellen/security/rpc/RpcSecurityProperties.java`（`ServiceRule` 加三项）、`RpcAccessPolicy.java`。
- Create：
  - `utils/src/main/java/com/kellen/security/rpc/UserContextRule.java`；
  - `utils/src/main/java/com/kellen/security/txn/` 下的 `UserContextModes.java`、`UserContextDecisions.java`、`UserContextGuard.java`、`UserContextRejectedException.java`。
- Test：`utils/src/test/java/com/kellen/security/rpc/UserContextPolicyTest.java`、`utils/src/test/java/com/kellen/security/txn/UserContextModesTest.java`、`UserContextGuardTest.java`。

**Interfaces:**
- Consumes：第一期的 `RpcSecurityPolicySource`（Nacos 刷新）与 `RpcAccessPolicy`；fleet-identity 的 `SecurityMode`（`parse`、`effective`）与 `SecurityStartupModes.of(link)`。
- Produces：
  - `RpcSecurityProperties.ServiceRule` 加三项：
    - `String userContext`：只认 `required`；另有 `boolean userContextRequired()`。
    - `String scope`：缺省 `fleet.rpc`，只许 `fleet.rpc` 与 `fleet.context`，别的值让这次刷新失败。
    - `Map<String, MethodRule> methods`：`MethodRule` 只有 `String authority`。
  - `record UserContextRule(String scope, Map<String, String> methodAuthorities)`。
  - `RpcAccessPolicy` 加两个方法：
    - `Optional<UserContextRule> userContextRule(String interfaceName)`：只对标了 `required` 的行有值。
    - `Optional<String> requesterScope(String service)`：它是某个 `required` 且 `fleet.rpc` 的行的调用方，返回 `fleet.rpc`；只是 `fleet.context` 行的调用方，返回 `fleet.context`；都不是，返回空。
  - `final class UserContextModes`（bean）：
    - `SecurityMode current()`。
    - 每次策略刷新都从同一份 `Environment` 读 `fleet.security.{rpc,http,user-context}.mode`，刷新方式照 `RpcSecurityPolicySource`。
    - RPC 与 HTTP 的实际模式各自用 `SecurityMode.effective(启动时模式, 实时值)` 合成。启动时模式取 `SecurityStartupModes.of(链路)`，返回空就按 `OFF` 算。
    - 用户上下文模式不是 `OFF`，而 RPC、HTTP 有一个不是 `STRICT`：这次不采纳，保持原值，记 ERROR（不含配置值）。
    - 启动时不满足就失败，由失败分析器写明三个模式。
  - `final class UserContextDecisions`：`static void record(String link, String side, String service, String result, String reason)`，计 `fleet.user.context.decisions`。
    - `link` 取 `rpc` 或 `http`；
    - `side` 取 `provider`、`consumer` 或 `resource-server`；
    - `result` 取 `allowed`、`rejected` 或 `would_reject`。
  - `UserContextGuard`（bean）：`void check(String reason, boolean ok)`，给业务代码做核对用：
    - `off`：什么也不做；
    - `permissive`：不通过时记 `would_reject`；
    - `strict`：不通过时记 `rejected`，并抛 `UserContextRejectedException`，消息只含原因码。
    - 标签 `service` 取当前 Dubbo 调用的接口名，不在 Dubbo 调用里就是 `-`。

- [ ] **Step 1: 写失败的测试**

```java
class UserContextPolicyTest {
    @Test void requiredRowsExposeScopeAndMethodAuthorities() { /* scope 缺省 fleet.rpc；测试行 methods.ping.authority=test:ping 读得到 */ }
    @Test void rowsWithoutRequiredHaveNoRule() { /* 旧的 SecurityContextRpcService 行 → 空 */ }
    @Test void requesterScopeIsDerivedFromThePolicy() {
        assertThat(policy.requesterScope("ai")).contains("fleet.rpc");       // RagRetrievalRpcService
        assertThat(policy.requesterScope("mcp")).contains("fleet.context");  // 只调业务上下文接口
        assertThat(policy.requesterScope("gateway")).isEmpty();
    }
    @Test void anUnknownScopeValueFailsTheRefresh() { /* scope: fleet.admin → 刷新失败，沿用旧策略 */ }
}
class UserContextModesTest {
    @Test void nonOffNeedsEffectiveRpcAndHttpStrictInTheSameSnapshot() { /* 同一次刷新里 user-context=permissive、http=permissive → 仍是 OFF，有 ERROR 日志 */ }
    @Test void aJvmThatStartedRpcOffNeverTurnsUserContextOn() { /* 启动时 rpc=off；Nacos 推三个 strict → 仍是 OFF */ }
    @Test void switchesLiveInEveryDirection() { /* strict → off → permissive → strict，都不重启 */ }
    @Test void startupFailsWhenNonOffWithoutStrictTransport() { /* 启动失败，原因里写明三个模式 */ }
}
class UserContextGuardTest {
    @Test void offDoesNothing() { /* 不计数、不抛 */ }
    @Test void permissiveRecordsWouldRejectAndContinues() { /* would_reject 计 1 */ }
    @Test void strictThrowsAndRecordsRejected() { /* UserContextRejectedException，消息为原因码；rejected 计 1 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :test --tests '*UserContextPolicy*' --tests '*UserContextModes*' --tests '*UserContextGuard*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的改动与类型；第一期的 `RpcSecurityPolicyRefreshTest` 照旧通过。
- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，再跑 `./gradlew :test --tests 'com.kellen.security.rpc.*'`。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 策略表加用户上下文要求、范围与方法权限码，用户上下文开关要求前两期 strict"
```

### Task 5: utils：申请方——会话、线程绑定、令牌服务客户端与 Dubbo 消费方过滤器

**Files:**
- Create（`utils/src/main/java/com/kellen/security/txn/`）：`TxnTokenRequest.java`、`TxnTokenServiceClient.java`、`HttpTxnTokenServiceClient.java`、`TxnTokenDeniedException.java`、`TxnTokenUnavailableException.java`、`TxnTokenSession.java`、`TxnTokenBinding.java`。
- Create：`utils/src/main/java/com/kellen/config/dubbo/tls/TxnTokenConsumerFilter.java`，登记进 `META-INF/dubbo/org.apache.dubbo.rpc.Filter`，名字 `kellenTxnTokenConsumer`。
- Modify：
  - `IdentityFilterGuard.java`：加 `kellenTxnTokenConsumer`、`kellenTxnTokenProvider`；
  - `FleetTxnTokenAutoConfiguration.java`：注册客户端。
- Test：`utils/src/test/java/com/kellen/security/txn/TxnTokenSessionTest.java`、`TxnTokenBindingTest.java`、`HttpTxnTokenServiceClientTest.java`、`utils/src/test/java/com/kellen/config/dubbo/tls/TxnTokenConsumerFilterTest.java`；`IdentityFilterGuardTest.java` 追加用例。

**Interfaces:**
- Consumes：任务 3 的 `TxnTokens`、`VerifiedTxnToken`；任务 4 的 `RpcAccessPolicy#userContextRule/requesterScope`、`UserContextModes`、`UserContextDecisions`；`FleetInternalHttp`、`CanaryContext`。
- Produces：
  - `record TxnTokenRequest(String subjectToken, String requestedTenantId, String clientIp, String transport, CanaryContext.Snapshot canary)`：`toString()` 不含 `subjectToken`，也不含灰度快照里的令牌（`Snapshot#token()`）。
  - `interface TxnTokenServiceClient { String request(TxnTokenRequest request); }`
  - `HttpTxnTokenServiceClient`：构造 `(FleetInternalHttp http, String clientId, String trustDomain, RpcAccessPolicy policy)`。
    - 请求：表单 POST 到 `https://user` 加 `TOKEN_PATH`，在 `CanaryContext.callWith(request.canary(), …)` 里执行，灰度按原请求选 user，选不到不回落。
    - 表单字段：
      - `grant_type`、`requested_token_type`；
      - `audience`：信任域；
      - `scope`：取 `policy.requesterScope(clientId)`，没有就不发请求，直接抛 `TxnTokenUnavailableException`；
      - `subject_token`，以及 `subject_token_type`（access_token）；
      - `client_id`；
      - `request_details`：`{"tenant_id":…}`，请求没有租户就不带；
      - `request_context`：`{"req_ip":…,"authn":"keycloak","transport":…}`。
    - 结果：
      - 200，且 `issued_token_type` 为 txn_token 类型、`token_type` 为 `N_A`：返回 `access_token`；
      - 400、401：抛 `TxnTokenDeniedException`；
      - 其余状态与网络错误：抛 `TxnTokenUnavailableException`。
    - 计 `fleet.txn.token.acquisitions`，`result` 取 `issued`、`denied` 或 `unavailable`。
  - `TxnTokenDeniedException`：
    - `String error()`、`String reason()`；
    - `Optional<SecurityContextResult.Status> status()`：`user_not_found`→`USER_NOT_FOUND`、`user_disabled`→`DISABLED`、`tenant_denied`→`TENANT_DENIED`、`subject_mismatch`→`SUBJECT_MISMATCH`；其余为空，表示配置不一致。
  - `TxnTokenUnavailableException extends RuntimeException`。
  - `final class TxnTokenSession`：
    - `static TxnTokenSession acquiring(TxnTokenRequest request, TxnTokenServiceClient client)`。
    - `static TxnTokenSession of(VerifiedTxnToken token)`：沿用入站的令牌，不再申请。
    - `static TxnTokenSession unavailable()`：给 `off` 模式与不是申请方的服务用。
    - `String token()`：
      - 第一次调用时申请，之后返回同一张；
      - 并发的首次调用只申请一次，其余等它的结果；
      - 申请失败也记住，本请求内不再重试。
    - `boolean acquired()`。
    - `Optional<String> txn()`：只解析、不验签，供日志用。
    - `toString()` 只带 `txn`。
  - `final class TxnTokenBinding`：
    - `static Scope bind(TxnTokenSession session)`：`Scope#close()` 恢复之前的绑定，可以嵌套；
    - `static Optional<TxnTokenSession> current()`。
  - `TxnTokenConsumerFilter`（`@Activate(group = CONSUMER, order = 100)`）：
    1. 先删掉调用上已有的 `txn-token` 附件。
    2. `off`：直接调用。
    3. 接口有 `userContextRule`：绑定了会话就写附件 `txn-token` = `session.token()`。拿不到时（没绑定记原因 `missing_token`，申请失败记 `acquisition_failed`）：
       - strict 抛 `RpcException`（`FORBIDDEN_EXCEPTION`），不发请求；
       - permissive 记 `would_reject`，照常调用。
    4. 接口没有规则：不写附件，也不触发申请。

- [ ] **Step 1: 写失败的测试**

```java
class TxnTokenSessionTest {
    @Test void notUsedMeansNotRequested() { TxnTokenSession.acquiring(request, client); assertThat(client.calls()).isZero(); }
    @Test void acquiresOnceAndReusesWithinTheRequest() { session.token(); session.token(); assertThat(client.calls()).isEqualTo(1); }
    @Test void concurrentFirstUseAcquiresOnce() {
        /* 8 个线程由 CountDownLatch 同时放行，各自首次调 token()；客户端替身每次耗时 200 ms：
           client.calls()==1，8 个结果相同 */ }   // Review Focus 1
    @Test void aFailedAcquisitionIsNotRetriedWithinTheRequest() { /* 第一次抛 Unavailable，第二次同样抛，client.calls()==1 */ }
    @Test void acquisitionRunsUnderTheCanaryCapturedAtCreation() {
        /* 创建时 CanaryContext 绑着 user 的灰度授权；在没有 CanaryContext 的线程上首次 token()：
           客户端看到的是创建时那份快照 */ }   // Review Focus 2
    @Test void reusedInboundTokenNeverCallsTheService() { /* of(verified).token() == verified.compact()，client.calls()==0 */ }
    @Test void toStringCarriesOnlyTheTxn() { /* 不含令牌与访问令牌的任何一段 */ }
}
class TxnTokenBindingTest {
    @Test void nestedScopesRestoreThePreviousBinding() { /* bind(A) 里 bind(B)，关 B 后 current()==A */ }
    @Test void nothingIsLeftOnTheThreadAfterTheScopeCloses() { /* 关掉后 current() 为空 */ }
}
class HttpTxnTokenServiceClientTest {   // MockWebServer 替代 user
    @Test void sendsTheTokenExchangeFormOfDraft11() {
        /* 逐个断言：grant_type、requested_token_type 为上面的 URN；audience=github-dev；scope=fleet.rpc；
           subject_token_type 为 access_token 的 URN；client_id=ai；request_details={"tenant_id":"t1"}；
           request_context 有 req_ip，authn=keycloak，有 transport；没有 Authorization 头 */ }
    @Test void omitsRequestDetailsWhenThereIsNoTenant() { /* 表单里没有 request_details */ }
    @Test void mapsDenialReasonsToContextStatuses() { /* 400 invalid_request、user_disabled → status()==DISABLED */ }
    @Test void invalidClientIsAConfigurationError() { /* 401 invalid_client → status() 为空 */ }
    @Test void serverErrorsAreUnavailable() { /* 503 → TxnTokenUnavailableException */ }
    @Test void aResponseThatIsNotATxnTokenIsUnavailable() { /* issued_token_type 为 access_token → Unavailable */ }
    @Test void serviceWithoutARequesterScopeNeverCalls() { /* requesterScope 为空：请求数 0 */ }
}
class TxnTokenConsumerFilterTest {
    @Test void requiredInterfaceCarriesTheBoundToken() { /* 附件 txn-token 等于会话的令牌 */ }
    @Test void notRequiredInterfaceGetsNothingAndAcquiresNothing() { /* 没有附件；session.acquired() 为 false */ }
    @Test void aLeftoverAttachmentIsNeverForwarded() { /* 调用前已有 txn-token=X：发出的是本请求那张；没绑定时附件被删 */ }
    @Test void strictWithoutATokenSendsNothing() { /* RpcException；invoker 调用 0 次 */ }
    @Test void permissiveWithoutATokenCallsAndRecordsWouldReject() { /* invoker 调用 1 次；would_reject 计 1 */ }
    @Test void offAttachesNothing() { /* 没有附件，不申请 */ }
}
// IdentityFilterGuardTest 追加
@Test void excludingTheTxnFiltersFailsStartup() { /* 排除 -kellenTxnTokenConsumer 或 -kellenTxnTokenProvider，各自启动失败 */ }
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :test --tests 'com.kellen.security.txn.*' --tests '*TxnTokenConsumerFilter*' --tests '*IdentityFilterGuard*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的类型。`token()` 的“至多一次”用 `AtomicReference<CompletableFuture<String>>` 做 CAS：
  - 抢到的调用者在本线程申请并完成这个 future，其余调用者等同一个 future；
  - 不用 `synchronized` 包住网络调用：JDK 21 的虚拟线程在 `synchronized` 里阻塞会占住载体线程。
- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2，连跑三轮（`--rerun`）。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 事务令牌申请方：请求级会话、线程绑定、令牌服务客户端与 Dubbo 消费方过滤器"
```

### Task 6: utils：凭令牌取业务上下文与签名缓存

**Files:**
- Create：
  - `utils/src/main/java/com/kellen/security/oauth2/` 下的 `UserContextRpcService.java`、`SignedSecurityContext.java`、`SecurityContextSource.java`、`ResolveSecurityContextSource.java`；
  - `utils/src/main/java/com/kellen/security/txn/TxnSecurityContextSource.java`。
- Modify：`SecurityUserCache.java`。
- Test：
  - `utils/src/test/java/com/kellen/security/oauth2/SecurityUserCacheSignedTest.java`；
  - `utils/src/test/java/com/kellen/security/txn/TxnSecurityContextSourceTest.java`；
  - 测试替身 `StubUserContextRpcService`，与 `StubSecurityContextRpcService` 放在同一处。

**Interfaces:**
- Consumes：任务 3 的 `SignedContextCodec`；任务 4 的 `UserContextModes`、`UserContextDecisions`；任务 5 的 `TxnTokenSession`、`TxnTokenBinding`、`TxnTokenDeniedException`、`TxnTokenUnavailableException`；现有的 `SecurityUserCache`、`SecurityContextRpcService`、`FleetSecurityContextUnavailableException`。
- Produces：
  - `interface UserContextRpcService { SignedSecurityContext current(); }`：用户与租户取自调用带来的事务令牌。
  - `final class SignedSecurityContext implements Serializable`：
    - 要经 Dubbo 传，所以写法照 `SecurityContextResult`，不用 record。
    - 静态工厂 `ok(String jws)`、`of(SecurityContextResult.Status status)`；getter `getStatus()`、`getJws()`。
    - `status` 为 `OK` 时才有 `jws`；`toString()` 不含 `jws`。
  - `interface SecurityContextSource { SecurityContextResult load(String userId, String requestedTenantId, TxnTokenSession session); }`
  - `ResolveSecurityContextSource`：把现在转换器里的 `load` 原样挪过来，包括不签名的缓存、`resolve`，以及“灰度核验没通过的请求不读写缓存”。
  - `TxnSecurityContextSource`（缺省的 `SecurityContextSource` bean）：
    - `off`：交给 `ResolveSecurityContextSource`。
    - 其余模式：`cache.getSigned(userId, tenant, route, loader)`，loader 为 `() -> { try (var s = TxnTokenBinding.bind(session)) { return service.current(); } }`。
    - 出错时：
      - `TxnTokenDeniedException` 带有 `status()`：返回 `SecurityContextResult.of(status)`，不退回。
      - 技术故障（`TxnTokenUnavailableException`、没有 `status()` 的拒绝、`RpcException`）：
        - permissive：记 `would_reject`（原因 `context_unavailable`）与一行 WARN，再交给 `ResolveSecurityContextSource`。`RpcCallerContext.current()` 有值时记 `link=rpc`、`side=provider`，否则记 `link=http`、`side=resource-server`。
        - strict：不记判定，抛 `FleetSecurityContextUnavailableException`。由调用方记 `rejected`：资源服务器见任务 8，提供方见任务 7，避免记两次。
  - `SecurityUserCache`：
    - 新构造 `(StringRedisTemplate redis, Duration localTtl, SignedContextCodec codec)`。
    - 新方法 `SignedContextResult getSigned(String userId, String tenantId, String route, Supplier<SignedSecurityContext> loader)`，返回 `record SignedContextResult(SecurityContextResult result, SignedSecurityContext signed)`。
    - Redis 键 `fleet:security:sctx:<route>:<userId>:<版本|0>:<租户|_>`，值是 JWS 原文，寿命 5 分钟，只存 `OK`。
    - 先验再用，不论来自 Redis 还是 loader，都先 `codec.decode(jws, userId, tenantId)`：
      - Redis 副本验不过，就删掉它并重新加载；
      - loader 的结果验不过，按技术故障处理。
    - Redis 读写失败一律绕过，不影响结果。
    - 本地缓存存验过的结果，键与旧格式分开；`bumpVersion` 两种都清。

- [ ] **Step 1: 写失败的测试**

```java
class SecurityUserCacheSignedTest {   // Redis 用现有 SecurityUserCacheTest 的替身
    @Test void storesOnlyTheSignedFormUnderTheSctxPrefix() {
        /* 键 fleet:security:sctx:stable:u1:0:t1；值三段式，头 typ=fleet-ctx+jwt；没有 fleet:security:ctx:stable:… 键 */ }
    @Test void tamperedRedisCopyIsReloaded() { /* 改 Redis 里载荷一个字符：loader 调 1 次，结果正确，Redis 换成新值 */ }   // Review Focus 5
    @Test void redisDownStillLoadsAndVerifies() { /* Redis 抛连接异常：loader 的结果验签后返回 OK，不当成被拒 */ }   // Review Focus 5
    @Test void aCopyForAnotherUserIsReloaded() { /* Redis 里放 u2 的 JWS 冒充 u1 的键 → 重新加载 */ }
    @Test void defaultTenantRequestCachesUnderUnderscoreAndVerifies() {
        /* 请求没带租户：键尾是 _；JWS 里的租户是 user 定的 t1；读出不核租户 */ }   // Review Focus 3
    @Test void bumpVersionInvalidatesBothFormats() { /* 两种格式的本地与 Redis 副本都失效 */ }
    @Test void onlyOkResultsAreCached() { /* DISABLED 不写 Redis */ }
    @Test void anExpiredCopyIsReloaded() { /* 时钟走过 5 分钟加 60 秒 → loader 再调 1 次 */ }
}
class TxnSecurityContextSourceTest {
    @Test void cacheHitAcquiresNoToken() { /* session.acquired() 为 false */ }
    @Test void cacheMissCallsCurrentWithTheSessionBound() { /* StubUserContextRpcService 调用时 TxnTokenBinding.current() 就是这个会话 */ }
    @Test void denialsMapToContextStatusesWithoutFallback() { /* user_disabled → DISABLED；resolve 调用 0 次 */ }
    @Test void permissiveFallsBackToResolveOnTechnicalFailure() { /* would_reject 计 1；结果来自 resolve */ }
    @Test void strictTechnicalFailureIsUnavailable() { /* FleetSecurityContextUnavailableException */ }
    @Test void offUsesResolveAndNeverAcquires() { /* resolve 调用 1 次；不申请 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :test --tests '*SecurityUserCacheSigned*' --tests '*TxnSecurityContextSource*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的类型与改动；现有 `SecurityUserCacheTest` 照旧通过。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew :test --tests 'com.kellen.security.oauth2.*' --tests 'com.kellen.security.txn.*'`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 业务上下文凭事务令牌取，缓存只存 user 签名的形式并在读出时验签"
```

### Task 7: utils：提供方过滤器与 Triple 上的集成测试

**Files:**
- Create：
  - `utils/src/main/java/com/kellen/config/dubbo/tls/TxnTokenProviderFilter.java`，登记名 `kellenTxnTokenProvider`；
  - `utils/src/main/java/com/kellen/security/txn/TxnTokenContext.java`。
- Test：`utils/src/test/java/com/kellen/config/dubbo/tls/TxnTokenProviderFilterTest.java`；`TxnTokenTlsIntegrationTest.java`（`@Tag("tls")`，照 `ServiceIdentityTlsIntegrationTest` 的写法）。

**Interfaces:**
- Consumes：任务 3 的 `TxnTokenVerifier`、`TxnTokens#satisfies`；任务 4 的规则、模式、判定；任务 5 的 `TxnTokenSession#of`；任务 6 的 `SecurityContextSource`；第一期的 `RpcCallerContext`（直接调用方身份）。
- Produces：
  - `final class TxnTokenContext`：`static Optional<VerifiedTxnToken> current()`。绑定与清理只给提供方过滤器用。
  - `TxnTokenProviderFilter`（`@Activate(group = PROVIDER, order = 100)`），每次调用依次：
    1. 读出 `txn-token` 附件，并从服务端上下文删掉。`off` 到此为止。
    2. 接口没有 `userContextRule`：不再处理。
    3. 没带令牌：原因 `missing_token`。
    4. `verifier.verify`：原因用验证器的原因码。
    5. 范围：
       - 令牌须满足这一行的 `scope`，否则原因 `insufficient_scope`；
       - 令牌没有 `fleet.rpc` 时，`req_wl` 须等于 `RpcCallerContext` 给出的直接调用方，否则原因 `requester_mismatch`。
    6. 上下文传递过滤器写入的租户不为空，且不等于令牌租户：原因 `tenant_mismatch`。
    7. 绑定 `TxnTokenContext`。接口是 `UserContextRpcService` 时到此为止。
    8. 用 `SecurityContextSource.load(令牌用户, 令牌租户, TxnTokenSession.of(令牌))` 取业务上下文：
       - 不是 `OK`：原因 `context_denied`；取不到：原因 `context_unavailable`；
       - 成功：写 `UserContextHolder`；`TenantContextHolder` 写令牌租户。
    9. 方法在 `methodAuthorities` 里而用户没有这个权限码：原因 `missing_authority`。
    10. 结束后清掉 `TxnTokenContext` 与 `UserContextHolder`，`TenantContextHolder` 恢复进来时的值。
    - 第 3–9 步不通过时的处置：
      - strict：抛 `RpcException`（`FORBIDDEN_EXCEPTION`，消息只带原因码），业务方法不执行；
      - permissive：记 `would_reject`，不建立用户上下文，照常执行；
      - 通过：记 `allowed`。
    - 拒绝日志记链路、接口、直接调用方身份、原因与 `txn`，不记令牌。

- [ ] **Step 1: 写失败的测试**

```java
class TxnTokenProviderFilterTest {
    @Test void strictRequiredWithoutTokenNeverReachesTheMethod() { /* RpcException；业务方法调用 0 次 */ }
    @Test void permissiveRequiredWithoutTokenRunsWithoutAUserContext() { /* 业务方法里 UserContextHolder 为空；would_reject 计 1 */ }
    @Test void validTokenBindsUserAndTenantAndRestoresAfterwards() { /* 方法里是 u1、t1；结束后 TenantContextHolder 恢复原值 */ }
    @Test void attachmentTenantDifferentFromTheTokenIsRejected() { /* 附件 tenantId=t2、令牌 t1 → strict 拒绝 */ }
    @Test void missingMethodAuthorityIsRejected() {
        /* 测试接口 methods.ping.authority=test:ping：用户没有 → 拒绝；有 → 放行；没列的方法只要有效令牌 */ }
    @Test void contextScopedTokenOnlyServesTheRequesterItself() { /* scope=fleet.context、req_wl=mcp：直接调用方 mcp 放行，rag 以 requester_mismatch 拒绝 */ }
    @Test void rpcScopedTokenTravelsDownstream() { /* scope=fleet.rpc、req_wl=ai、直接调用方 ai-agent：放行 */ }
    @Test void contextScopedTokenCannotCallAnRpcInterface() { /* scope=fleet.context 调 RagRetrievalRpcService → insufficient_scope */ }
    @Test void contextInterfaceOnlyVerifiesAndBinds() { /* UserContextRpcService：TxnTokenContext 有值；SecurityContextSource 调用 0 次 */ }
    @Test void userDisabledSinceIssuanceIsRejected() { /* 业务上下文为 DISABLED → context_denied */ }
    @Test void theAttachmentIsRemovedAfterReading() { /* 方法里读服务端附件，没有 txn-token */ }
    @Test void rejectionLogsCarryTheTxnButNeverTheToken() { /* 日志含 txn，不含令牌任何一段 */ }
}
@Tag("tls") class TxnTokenTlsIntegrationTest {   // 真实 Triple 加 mTLS
    @Test void theBoundTokenArrivesAsTheTxnTokenAttachment() { /* 提供方 TxnTokenContext 的 txn 等于消费方绑定的那张 */ }
    @Test void concurrentCallsWithDifferentTokensDoNotMix() { /* 两个用户各 50 次并发，提供方看到的用户与各自的令牌一致 */ }
    @Test void aCallFromAReactorThreadCarriesTheTokenWhenBound() { /* 在 Mono.fromCallable(...).subscribeOn(boundedElastic) 里 bind 后调用：带上了 */ }   // 设计测试 8
    @Test void strictRequiredInterfaceWithoutTokenIsRejectedBeforeTheMethod() { /* 提供方业务方法调用 0 次 */ }
    @Test void tokenLeavesAmpleHeadroomUnderTheTripleHeaderLimit() { /* 令牌不超过 4096 字节；Triple 缺省头部上限 32768 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :test --tests '*TxnTokenProviderFilter*'`、`./gradlew :tlsTest --tests '*TxnTokenTls*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的类型；过滤器登记进 `META-INF/dubbo/org.apache.dubbo.rpc.Filter`。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew :test :tlsTest`
Expected: PASS；第一、二期的 `test` 与 `tlsTest` 用例照旧通过。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: Dubbo 提供方按事务令牌建立用户上下文，核对范围、租户与方法权限码"
```

### Task 8: utils：资源服务器的认证流程

**Files:**
- Create：`utils/src/main/java/com/kellen/security/txn/TxnTokenSessions.java`。
- Modify：
  - `FleetJwtAuthenticationConverter.java`：改用 `TxnTokenSessions` 与 `SecurityContextSource`，原来的 `load` 已在任务 6 挪进 `ResolveSecurityContextSource`。
  - `FleetAuthenticationToken.java`、`FleetSecurityContextFilter.java`。
  - `SecurityContextResult.java`：加 `Status.TXN_TOKEN_REJECTED`。
  - `FleetSecurityErrorHandler.java`、`FleetResourceServerAutoConfiguration.java`、`FleetTxnTokenAutoConfiguration.java`。
- Test：
  - `utils/src/test/java/com/kellen/security/oauth2/FleetJwtAuthenticationConverterTxnTest.java`；
  - 新建 `utils/src/test/java/com/kellen/security/oauth2/FleetSecurityContextFilterTest.java`（现在没有这个测试）；
  - `utils/src/test/java/com/kellen/security/txn/TxnTokenNoLeakTest.java`；
  - 现有的 `FleetJwtAuthenticationConverterTest` 在 `off` 下照旧通过。

**Interfaces:**
- Consumes：任务 3–6 的全部产出；`IpUtils.getClientIp(HttpServletRequest)`。
- Produces：
  - `TxnTokenSessions`：`TxnTokenSession open(Jwt accessToken, String userId, String requestedTenantId, HttpServletRequest request)`：
    - `off`，或者本服务的 `requesterScope` 为空（如 user）：返回 `TxnTokenSession.unavailable()`。
    - 请求带 `Txn-Token` 头：验证后按取舍 10 核对。
      - 通过：返回 `of(令牌)`；
      - 不通过：strict 抛 `TxnTokenRejectedException`；permissive 记 `would_reject`（`link=http`、`side=resource-server`），然后忽略这个头。
    - 否则：`acquiring(new TxnTokenRequest(访问令牌原文, 租户, IpUtils.getClientIp(request), transport, CanaryContext.get()), client)`。`transport` 取 `X-Forwarded-Proto` 的最后一个值，没有就取 `request.getScheme()`。
  - `FleetJwtAuthenticationConverter#convert`：
    - 有 `user_id` 时：先 `open`，被拒就返回 `TXN_TOKEN_REJECTED`；再 `SecurityContextSource.load`；`belongsToSubject` 照旧；最后把会话交给 `FleetAuthenticationToken`。
    - 不是 `off` 时，`load` 抛 `FleetSecurityContextUnavailableException` 的处理：
      - 记 `rejected`（`http`、`resource-server`、`context_unavailable`）与一行 ERROR，ERROR 只有原因码与 `txn`；
      - 原样抛出，由现有错误处理回 503。文案沿用“用户安全上下文暂不可用，请稍后重试”，即设计稿说的“业务上下文暂不可用”。
    - 机器令牌照旧，不开会话。
  - `FleetAuthenticationToken`：
    - 加一个多带 `TxnTokenSession session` 的构造方法；原构造方法保留，会话为 `TxnTokenSession.unavailable()`。
    - 会话存在 `transient` 字段里；新方法 `Optional<TxnTokenSession> txnSession()`。
  - `FleetSecurityContextFilter`：在设置 `UserContextHolder` 的同一处 `TxnTokenBinding.bind(会话)`，`finally` 里关掉。
  - `SecurityContextResult.Status.TXN_TOKEN_REJECTED`：
    - 只在本地用，不经 RPC 返回；
    - `FleetSecurityErrorHandler` 回 403，文案为“事务令牌无效”。

- [ ] **Step 1: 写失败的测试**

```java
class FleetJwtAuthenticationConverterTxnTest {
    @Test void offKeepsTheResolvePathAndNeverAcquires() { /* 结果来自 resolve；令牌服务调用 0 次 */ }
    @Test void strictLoadsTheSignedContextAndCarriesTheSession() { /* FleetAuthenticationToken.txnSession() 有值 */ }
    @Test void inboundTxnTokenOfTheSameUserIsReused() {
        /* Txn-Token：sub=u1、idp_sub=访问令牌的 sub、租户头相同、scope=fleet.rpc →
           令牌服务调用 0 次；session.token() 就是入站那张 */ }
    @Test void inboundTxnTokenOfAnotherUserIsRejected() { /* strict → 403 TXN_TOKEN_REJECTED；permissive → would_reject，改为自己申请 */ }
    @Test void inboundTxnTokenOfAnotherTenantIsRejected() { /* 租户头 t2、令牌 t1 → 同上 */ }
    @Test void inboundContextOnlyTokenIsNotReused() { /* scope=fleet.context → 同上 */ }
    @Test void ttsDenialUsesTheExisting403Messages() { /* user_disabled → 403“账号已停用” */ }
    @Test void ttsTechnicalFailureIs503InStrictAndFallsBackInPermissive() {
        /* strict：503，rejected 只计 1 次，一行 ERROR（不含令牌）；permissive：结果来自 resolve，would_reject 计 1，一行 WARN */ }
    @Test void transportIsTheLastForwardedProtoOrTheScheme() { /* "http, https" → https；没有这个头 → 请求的 scheme */ }
    @Test void machineTokensOpenNoSession() { /* MachineAuthenticationToken；令牌服务调用 0 次 */ }
}
class FleetSecurityContextFilterTest {   // 新建
    @Test void sessionIsBoundForTheRequestAndGoneAfterwards() { /* 请求里 TxnTokenBinding.current() 有值；结束后为空 */ }
    @Test void userAndTenantHoldersAreClearedAsBefore() { /* 现有行为的守护：请求结束后 UserContextHolder、TenantContextHolder 都为空 */ }
}
class TxnTokenNoLeakTest {   // 设计测试 10
    @Test void tokensNeverReachLogsOrRedis() {
        /* strict 下走完整的请求：签发、取上下文、Dubbo 调用，再走一次拒绝；捕获全部日志与 Redis 写入：
           不含事务令牌或访问令牌的任何一段 */ }
    @Test void authenticationTokenNeitherSerializesNorPrintsTheSession() { /* Java 序列化后不带会话；toString 不含令牌 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew :test --tests '*ConverterTxn*' --tests '*FleetSecurityContextFilter*' --tests '*TxnTokenNoLeak*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的改动。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew clean build`（含 `:fleet-identity:test`、`:test`、`:tlsTest`）
Expected: PASS；用例数不少于改动前。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 资源服务器凭事务令牌取业务上下文，接受同一用户的入站 Txn-Token 头"
```

### Task 9: utils 2.2.5 与 fleet-identity 1.0.3：Nacos 模板、配置核对、告警、文档与发布

**Files:**
- Modify：
  - `ops/github-dev/nacos/FLEET_SECURITY/fleet-security-policy.yaml`：改成 Global Constraints 的目标形态，`user-context.mode: off`；`http.mode` 改 `strict`，删 `rpc.trust-domain`（取舍 18，改前从 Nacos 读回核对）。
  - `ops/github-dev/nacos/DEFAULT_GROUP/user-spring.yaml`：加 `fleet.security.tts` 一节；`fleet.security.oauth2.permit-paths` 写全并加上 `/internal/tts/**`。
  - `ops/github-dev/scripts/verify_configuration.py`：新检查见 Step 1。
  - `ops/github-dev/observability/alerts.yaml`：加 `FleetTransitSignFailures`。
  - `ops/github-dev/tests/` 下的 `test_verify_configuration.py`、`test_configuration.py`（第 409–425 行的服务表加新行）、`test_observability_configuration.py`。
  - 文档：
    - `docs/ai-coding/AUTH_SPEC.md`：
      - 第 63–64 行过时的业务上下文写法；
      - 第 141 行“不自签令牌”改为写明 user 的令牌服务例外；
      - 加“用户上下文令牌”一节：接入、判定、排查、回滚，以及已知边界：
        - 令牌在 5 分钟内可被重放；
        - 每签一张令牌都要调一次 OpenBao；
        - OpenBao 是单节点，不可达时签不出新令牌；
        - Transit 钥的版本每周加一。
    - `RPC_API_CODING_SPEC.md` 第 31–33 行：要求用户上下文的接口怎么标，提供方怎么取用户。
    - `UTILS_TOOL_CATALOG.md`；`TESTING_SPEC.md`（`TestTxnTokens`、`FakeTransit`）；`VERSIONING_SPEC.md`；`README.md`（2.2.5 说明）。
  - `build.gradle`：`version = '2.2.5'`。

**Interfaces:**
- Consumes：任务 1–8。
- Produces：私有 Maven 上的 `com:fleet-identity:1.0.3` 与 `com:utils:2.2.5`；utils 的 POM 依赖 `com:fleet-identity:1.0.3`。

- [ ] **Step 1: 写失败的测试**：
  - `test_user_context_mode_needs_strict_rpc_and_http`
  - `test_required_rows_have_known_scopes_and_non_blank_authorities`
  - `test_tts_registry_matches_the_policy_requesters`：
    - `required` 且 `fleet.rpc` 的行，调用方都登记了 `fleet.rpc`；
    - `fleet.context` 行的调用方也都登记了；
    - 登记表里没有多余的调用方。
  - `test_tts_audiences_match_each_services_resource_server`：登记的受众在该服务 `*-spring.yaml` 的 `audiences` 里。
  - `test_user_tts_route_callers_are_the_registry_plus_dev_tools`
  - `test_user_permit_paths_keep_the_defaults_and_add_tts`
  - `test_rpc_callers_and_providers_are_valid_spiffe_names`
  - `test_transit_sign_failure_alert_is_defined`
- [ ] **Step 2: 跑测试，确认失败**

Run: `python3 -m pytest ops/github-dev/tests -q`
Expected: FAIL。

- [ ] **Step 3: 实现**：改模板、脚本、告警与文档，版本号改为 2.2.5。
- [ ] **Step 4: 全量验证**

Run: `python3 -m pytest ops/github-dev/tests -q`、`python3 ops/github-dev/scripts/verify_configuration.py`、`./gradlew clean build`
Expected: 全部 PASS。

- [ ] **Step 5: 合入、发布与读回**：
  1. 快进合入 main 并推送。
  2. `maven-probe.py fleet-identity 1.0.3` 与 `maven-probe.py utils 2.2.5` 都是 404。
  3. 发布：`./gradlew :fleet-identity:publish :publish`。
  4. `maven-readback.py fleet-identity 1.0.3 <fleet-identity 目录>`、`maven-readback.py utils 2.2.5 <utils 目录>` 都是 `READBACK OK`。
  5. 读回 utils 这次提交的 CI 为 success。

### Task 10: user：签名钥、公钥集合与轮换阶段

**Files:**
- Create（`user/src/main/java/com/kellen/auth/tts/`）：`TtsProperties.java`、`TtsConfiguration.java`、`TxnSigningKeys.java`、`TransitJwsSigner.java`、`TxnJwksController.java`。
- Modify：`user/build.gradle`：utils 2.2.5，`version = '1.6.8'`。
- Test：`user/src/test/java/com/kellen/auth/tts/TxnSigningKeysTest.java`、`TransitJwsSignerTest.java`、`TxnJwksControllerTest.java`、`RotationBoundaryTest.java`。

**Interfaces:**
- Consumes：任务 1 的 `OpenBaoTransit.login`、`TransitOperations`、`FakeTransit`；任务 3 的 `TxnTokens`、`TxnTokenVerifier`。
- Produces：
  - `@ConfigurationProperties("fleet.security.tts") TtsProperties`：
    - `Duration tokenLifetime`：300s；
    - `String openbaoRole`：`user-tts`；
    - `SigningKey signingKey`：`name` 为 `fleet-txn-token`，`publishLead` 为 10m；
    - `Map<String, Requester> requesters`：`Requester` 有 `List<String> audiences`、`List<String> scopes`。
  - `TtsConfiguration` 的 bean：
    - `TransitOperations`：`OpenBaoTransit.login(identityProperties, workloadIdentitySource, properties.getOpenbaoRole(), Metrics.globalRegistry)`，容器关闭时调 `close()`；
    - `TxnSigningKeys`、`TransitJwsSigner`；
    - 本地的 `txnJwkSource`：直接取 `published()`，不走网络。
  - `TxnSigningKeys`：构造 `(TransitOperations transit, TtsProperties properties, Clock clock)`。
    - `ActiveKey active()`，返回 `record ActiveKey(String kid, int version)`。
    - `JWKSet published()`。
    - 读钥结果缓存 60 秒。
    - 仪表 `fleet.tts.signing.key.active.version`；启用的版本变化时记一行 INFO，只写钥名与版本号。
    - 阶段算法，`c(v)` 为版本 v 的创建时间：

      ```
      active    = max{ v : c(v) + publishLead ≤ now }；没有这样的版本就取最小的版本（刚建钥时）
      published = { v : v ≥ active } ∪ { v < active : now < c(v+1) + publishLead + tokenLifetime + 60s }
      kid       = <钥名>.v<版本>
      ```
  - `TransitJwsSigner implements JWSSigner`：
    - 构造 `(TransitOperations transit, String keyName)`；只支持 ES256。
    - 版本取自头里的 `kid`；`sign` 返回 `Base64URL.encode(transit.signJws(...))`。
  - `TxnJwksController`：`GET /internal/tts/jwks`，类型 `application/jwk-set+json`，内容是 `published().toPublicJWKSet()`。

- [ ] **Step 1: 写失败的测试**

```java
class TxnSigningKeysTest {   // FakeTransit 加 MutableClock
    @Test void aNewKeyIsUsedImmediately() { /* 只有 v1 且刚建：active=v1，published=[v1] */ }
    @Test void aNewVersionIsPublishedAtOnceAndUsedAfterTheLead() { /* t0 rotate：t0+1s 时 published=[v1,v2]、active=v1；t0+10m 时 active=v2 */ }
    @Test void theReplacedVersionStaysForOneTokenLifetimePlusSkew() { /* t0+10m+359s 含 v1；t0+10m+361s 不含 */ }
    @Test void twoInstancesAgreeOnTheActiveKey() { /* 两个 TxnSigningKeys 读同一个 FakeTransit：任何时刻 active 相同 */ }
    @Test void transitIsReadAtMostOncePerMinute() { /* 60 秒内多次 active()、published()：readKey 调 1 次 */ }
    @Test void jwksEntriesCarryTheRfc7518Fields() { /* kty=EC、crv=P-256、有 x 与 y、kid=fleet-txn-token.v1、use=sig、alg=ES256；没有 d */ }
}
class TransitJwsSignerTest {
    @Test void producesAnEs256SignatureThatNimbusVerifies() { /* 用 FakeTransit 的公钥建 ECDSAVerifier，验签为真 */ }
    @Test void signsWithTheVersionNamedByTheKid() { /* kid=fleet-txn-token.v2 → signJws 的 version==2 */ }
}
class TxnJwksControllerTest {
    @Test void servesOnlyPublicKeys() { /* 200；每把钥都没有 d */ }
}
class RotationBoundaryTest {   // 验证方用 JWKSourceBuilder 包一个读 published() 的来源，并记它被取的次数
    @Test void tokenSignedWithTheRetiringKeyVerifiesUntilItExpires() {
        /* v1 签的令牌，在 v2 启用后第 299 秒仍被 TxnTokenVerifier 验过；
           v2 签的第一张令牌到达时，验证方重取一次公钥集合 */ }   // Review Focus 4
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests 'com.kellen.auth.tts.*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的类型。
- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: 事务令牌签名钥：Transit 签名、公钥集合与按创建时间算出的轮换阶段"
```

### Task 11: user：令牌端点

**Files:**
- Create（`user/src/main/java/com/kellen/auth/tts/`）：`TokenExchangeController.java`、`SubjectTokenValidator.java`、`TxnTokenIssuer.java`、`TtsDeniedException.java`。
- Test：`user/src/test/java/com/kellen/auth/tts/TokenExchangeControllerTest.java`、`SubjectTokenValidatorTest.java`、`TtsRouteWhitelistTest.java`。

**Interfaces:**
- Consumes：任务 10 的 `TtsProperties`、`TxnSigningKeys`、`TransitJwsSigner`；`SecurityContextRpcServiceImpl` 现有的 `resolve` 规则；第二期的 `HttpCallerIdentity.of(request)`；utils 测试夹具 `FakeIssuer`。
- Produces：
  - `SubjectTokenValidator`：构造 `(TtsProperties properties, String jwkSetUri, String issuer)`。
    - `Jwt validate(String subjectToken, String requester)`：用 `NimbusJwtDecoder.withJwkSetUri(...)` 加 `JwtValidators.createDefaultWithIssuer(issuer)`，再核受众与 `user_id`。
    - 失败抛 `TtsDeniedException`，原因 `bad_subject_token`、`wrong_audience` 或 `no_user`。
  - `TxnTokenIssuer`：构造 `(TxnSigningKeys keys, TransitJwsSigner signer, TtsProperties properties, String trustDomain, Clock clock)`。
    - `IssuedTxnToken issue(SecurityUser user, String requester, String scope, String clientIp, String transport)`，返回 `record IssuedTxnToken(String token, long expiresIn, String txn)`。
    - 声明照设计稿第 2 节。
    - 计 `fleet.tts.tokens`，标签 `requester`、`result`、`reason`。
  - `TokenExchangeController`：`POST /internal/tts/token`，表单编码。按顺序处理：
    1. 调用方认证（取舍 5），不过回 401 `invalid_client`。
    2. 请求格式：
       - `grant_type`；
       - `requested_token_type`；
       - `subject_token_type`：`self_signed`、`unsigned_json` 缺省拒绝，回 `invalid_request`、原因 `subject_type_not_allowed`；
       - `audience`：不对回 `invalid_target`；
       - `scope`：要能解析、不为空，否则回 `invalid_scope`。
    3. 主体令牌：交给 `SubjectTokenValidator`。
    4. `resolve` 的规则：用户存在且启用；登记的 Keycloak 用户 ID 等于令牌的 `sub`；请求的租户可访问，没给租户就用用户的缺省租户。
    5. 范围不超过登记，否则回 `invalid_scope`。
    6. 签发。响应有 `access_token`、`issued_token_type`、`token_type: N_A`、`expires_in`；签发的 `scope` 与请求的不同时才带 `scope`。
    - 错误码与响应头照取舍 6；Transit 失败回 503。

- [ ] **Step 1: 写失败的测试**

```java
class TokenExchangeControllerTest {   // MockMvc；对端身份照第二期过滤器的做法写进请求属性
    @Test void issuesATxnTokenForAValidRequest() {
        /* 200
           头：typ=txntoken+jwt、alg=ES256、kid=fleet-txn-token.v1
           体：iss=spiffe://github-dev/user、aud=github-dev、exp-iat=300、sub=u1、scope=fleet.rpc、req_wl=spiffe://github-dev/ai、
               tctx={tenant_id:t1, idp_sub:kc-1}、rctx={req_ip, authn:keycloak, transport}
           响应：token_type=N_A、issued_token_type=urn:ietf:params:oauth:token-type:txn_token、expires_in=300；
                 没有 refresh_token，没有 scope；Cache-Control: no-store、Pragma: no-cache
           令牌里不含访问令牌的任何一段 */ }
    @Test void defaultTenantIsUsedWhenRequestDetailsHasNone() { /* tctx.tenant_id 为用户的缺省租户 */ }
    // 拒绝：各自断言状态码、error 与 error_description
    @Test void invalidOrExpiredSubjectTokenIsInvalidRequest() { /* 400 invalid_request / bad_subject_token */ }
    @Test void missingSubjectTokenIsInvalidRequest() { /* 已登记的调用方不带 subject_token → 400 invalid_request；设计测试 11 的单元一侧 */ }
    @Test void audienceNotRegisteredForTheRequesterIsRejected() { /* mcp 递来 aud=github-api 的令牌 → 400 / wrong_audience */ }
    @Test void subjectWithoutUserIdIsRejected() { /* 400 / no_user */ }
    @Test void subMismatchIsRejected() { /* 400 / subject_mismatch */ }
    @Test void disabledUserIsRejected() { /* 400 / user_disabled */ }
    @Test void unknownUserIsRejected() { /* 400 / user_not_found */ }
    @Test void inaccessibleTenantIsRejected() { /* 400 / tenant_denied */ }
    @Test void scopeBeyondTheRegistrationIsInvalidScope() { /* mcp 要 fleet.rpc → 400 invalid_scope */ }
    @Test void missingScopeIsInvalidScope() { /* 400 invalid_scope */ }
    @Test void audienceOtherThanTheTrustDomainIsInvalidTarget() { /* 400 invalid_target */ }
    @Test void missingClientIdIsInvalidClient() { /* 401 invalid_client */ }
    @Test void clientIdNotMatchingTheCertificateIsInvalidClient() { /* client_id=ai、证书是 rag → 401 */ }
    @Test void noCertificateIsInvalidClient() { /* 401 */ }
    @Test void unregisteredClientIsInvalidClient() { /* dev-tools → 401 */ }
    @Test void internallyInitiatedSubjectTypesAreRejectedByDefault() { /* self_signed、unsigned_json → 400 / subject_type_not_allowed */ }
    @Test void wrongGrantTypeIsUnsupportedGrantType() { /* 400 unsupported_grant_type */ }
    @Test void wrongRequestedTokenTypeIsInvalidRequest() { /* 400 invalid_request */ }
    @Test void transitFailureIs503AndCounted() { /* FakeTransit.failNextSign() → 503；transit 失败计 1 */ }
    @Test void errorBodiesFollowRfc6749() { /* application/json，只有 error 与 error_description；no-store */ }
}
class TtsRouteWhitelistTest {   // 第二期的 servlet 身份过滤器加 user-tts 路由，strict
    @Test void callersOutsideTheRouteAreRejectedBeforeTheEndpoint() { /* gateway 身份 → 403；端点调用 0 次 */ }
    @Test void endpointsNeedNoAccessToken() { /* 带合法证书、不带 Authorization：请求到达端点，401 invalid_client 来自端点而不是资源服务器 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests '*TokenExchangeController*' --tests '*SubjectTokenValidator*' --tests '*TtsRouteWhitelist*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的类型。
- [ ] **Step 4: 跑测试，确认通过**

Run: 同 Step 2。
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: user 令牌端点：RFC 8693 交换、tls_client_auth 认调用方，签发事务令牌"
```

### Task 12: user：业务上下文接口、本地来源、`getUserById` 的租户规则与查询前后对比

**Files:**
- Create：
  - `user/src/main/java/com/kellen/auth/rpc/UserContextRpcServiceImpl.java`（`@DubboService`）；
  - `user/src/main/java/com/kellen/auth/tts/LocalSecurityContextSource.java`（`@Primary`）。
- Modify：
  - `auth/rpc/UserRpcServiceImpl.java`；
  - `auth/service/impl/AuthGrantServiceImpl.java`（第 313–347 行）；
  - `auth/rpc/SecurityContextRpcServiceImpl.java`：把计算抽成可复用的方法，供令牌端点、新接口与本地来源共用；旧接口行为不变。
- Test：`UserContextRpcServiceImplTest.java`、`GetUserByIdTenantRuleTest.java`、`ProviderUserContextBeforeAfterTest.java`。数据库照 `AuthManagementTenantBoundaryHttpIntegrationTest` 的写法起。

**Interfaces:**
- Consumes：任务 3 的 `SignedContextCodec`；任务 4 的 `UserContextGuard`、`UserContextModes`；任务 6 的契约与 `SecurityUserCache#getSigned`；任务 7 的 `TxnTokenContext`；任务 10 的 `TxnSigningKeys`、`TransitJwsSigner`。
- Produces：
  - `UserContextRpcServiceImpl#current()`：
    - 按令牌的用户与租户计算业务上下文。
    - 结果为 `OK`，且登记的 Keycloak 用户等于令牌的 `idp_sub`：用 `encode(...)` 签名，寿命 5 分钟。
    - 否则只返回状态，不签名。
    - 没有 `TxnTokenContext` 时抛 `RpcException`。
  - `LocalSecurityContextSource`：
    - `off` 照旧走不签名的缓存与本地计算；
    - 其余模式走 `getSigned`，loader 在本地计算并签名。
    - user 自己的请求不调令牌服务。
  - `getUserById(tenantId, userId)`：先 `guard.check("tenant_mismatch", TenantBoundary.canAccess(tenantId))`。没有用户上下文时不核，包括 `off`，以及 permissive 下没带令牌。
  - `findResourcesByUserId`：进入时记下 `DataPermissionContextHolder.isIgnore()`；`finally` 里只在进入前没有忽略时才 `clear()`。

- [ ] **Step 1: 写失败的测试**

```java
class UserContextRpcServiceImplTest {
    @Test void returnsTheSignedContextOfTheTokensUserAndTenant() { /* decode 后是 u1、t1 */ }
    @Test void aDisabledUserGetsDisabledWithoutASignature() { /* status=DISABLED，jws 为空 */ }
    @Test void idpSubjectDifferentFromTheTokenIsSubjectMismatch() { /* SUBJECT_MISMATCH */ }
    @Test void refusesWithoutAToken() { /* RpcException */ }
}
class GetUserByIdTenantRuleTest {   // 设计测试 7
    @Test void anotherTenantIsRejectedInStrict() { /* 令牌 t1、参数 t2 → UserContextRejectedException */ }
    @Test void anotherTenantIsOnlyRecordedInPermissive() { /* would_reject 计 1，照常返回 */ }
    @Test void platformSuperAdminMayReadAnyTenant() { /* ROLE_PLATFORM_SUPER_ADMIN → 放行 */ }
    @Test void sameTenantIsAllowed() { /* 放行 */ }
}
class ProviderUserContextBeforeAfterTest {   // 设计测试 6
    @Test void getUserByIdFollowsTheCallersDataScopeOnceBound() {
        /* 数据范围为“本部门”的用户：之前（没有用户上下文）能取到别的部门的用户；之后取不到；平台超管前后都能 */ }
    @Test void contextComputationIsTheSameWithOrWithoutABoundUserContext() {
        /* 同一用户与租户：在绑了任意用户上下文的线程上计算，权限码、角色、数据范围逐项与不绑时相等 */ }
    @Test void findResourcesByUserIdKeepsTheOuterIgnore() {
        /* 在 inTenant 里先 findResourcesByUserId 再 rolesOf：rolesOf 仍不受数据权限限制（修复前这条失败） */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests '*UserContextRpcServiceImpl*' --tests '*GetUserByIdTenantRule*' --tests '*ProviderUserContextBeforeAfter*'`
Expected: FAIL；`findResourcesByUserIdKeepsTheOuterIgnore` 因现有缺陷失败。

- [ ] **Step 3: 实现** Produces 列出的改动。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew clean build`
Expected: PASS；user 现有用例照旧通过。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: user 凭事务令牌提供签名的业务上下文；getUserById 核对令牌租户；修 findResourcesByUserId 清掉外层忽略标记"
```

### Task 13: ai：身份对象带上会话，调 rag 与 ai-agent 都带令牌

**Files:**
- Modify：
  - `ai/src/main/java/com/kellen/auth/AiRequestIdentity.java`、`AiRequestIdentityResolver.java`；
  - `agent/AiAgentClient.java`、`conversation/AiDialogueService.java`；需要时也改 `rag/RagRetrievalClient.java`；
  - `docs/ai-coding/SECURITY_CODING_SPEC.md`：第 19 行“服务身份签名”改为现行写法；
  - `build.gradle`：utils 2.2.5，`version = '2.1.2'`。
- Test：`ai/src/test/java/com/kellen/auth/AiRequestIdentityTxnTest.java`、`ai/src/test/java/com/kellen/agent/AiAgentClientTxnTokenTest.java`。

**Interfaces:**
- Consumes：任务 5 的 `TxnTokenSession`、`TxnTokenBinding`；任务 3 的 `TxnTokens.HTTP_HEADER`。
- Produces：
  - `AiRequestIdentity` 多一个 `TxnTokenSession`：
    - 由 `AiRequestIdentityResolver.current()` 从 `TxnTokenBinding.current()` 取，没有就是 `unavailable()`；
    - `bindUser()` 同时绑定会话，`suspendUser()` 同时解除。
  - `AiAgentClient#patientAnalysisStream(…, TxnTokenSession txnSession)`：
    - 在 `Flux.defer` 里先用 `Mono.fromCallable(txnSession::token).subscribeOn(Schedulers.boundedElastic())` 取令牌，不在 Netty 线程上阻塞；再带 `Txn-Token` 头发请求。
    - `off`，或会话为 `unavailable` 时不带这个头。
    - 用 RFC 8693 换 ai-agent 访问令牌的做法照旧。

- [ ] **Step 1: 写失败的测试**

```java
class AiRequestIdentityTxnTest {
    @Test void bindUserAlsoBindsTheRequestsSession() { /* bindUser 后 TxnTokenBinding.current() 是请求的会话；suspendUser 后为空 */ }
    @Test void ragRetrievalOnAReactorThreadCarriesTheToken() { /* 在 Schedulers.parallel() 上调 RagRetrievalClient：消费方过滤器看到本请求的会话 */ }   // 设计测试 8
}
class AiAgentClientTxnTokenTest {   // MockWebServer 替代 ai-agent
    @Test void agentCallCarriesTheTxnTokenHeaderBesidesTheExchangedAccessToken() { /* Txn-Token 为会话的令牌；Authorization 为交换来的访问令牌 */ }
    @Test void tokenIsAcquiredOffTheEventLoop() { /* token() 的执行线程名以 boundedElastic 开头 */ }
    @Test void offModeSendsNoTxnTokenHeader() { /* 没有 Txn-Token 头 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests '*TxnTest' --tests '*TxnTokenTest'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的改动。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew clean build`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: ai 的请求身份带上事务令牌会话，调 rag 与 ai-agent 都带令牌"
```

### Task 14: ai-agent：沿用 ai 带来的令牌调 ai-memory

**Files:**
- Modify：
  - `ai-agent/src/main/java/com/kellen/agent/security/AgentRequestIdentity.java`，以及调用 `AgentRequestIdentity.current` 的地方；
  - `agent/memory/DubboMemoryAgentClient.java`（第 43–57 行）；
  - `build.gradle`：utils 2.2.5，`version = '0.6.1'`。
- Test：`ai-agent/src/test/java/com/kellen/agent/memory/MemoryIdentityScopeTest.java`（改）、`DubboMemoryAgentClientTxnTest.java`。

**Interfaces:**
- Consumes：任务 5 的 `TxnTokenSession`、`TxnTokenBinding`；任务 8 的入站头沿用。
- Produces：
  - `record AgentRequestIdentity(String userId, String tenantId, TxnTokenSession txnSession)`：`current(body)` 从 `TxnTokenBinding.current()` 取会话。
  - `DubboMemoryAgentClient#retrieve(request, identity)`：
    - 调用期间 `TxnTokenBinding.bind(identity.txnSession())`；
    - 同时按 `identity.tenantId()` 绑定 `TenantContextHolder`，由上下文传递过滤器照常带租户；
    - 删掉手工写 `tenantId` 附件的代码。

- [ ] **Step 1: 写失败的测试**

```java
class DubboMemoryAgentClientTxnTest {
    @Test void memoryRetrievalReusesTheTokenFromAi() { /* 入站 Txn-Token 由 ai 申请：发往 ai-memory 的 txn-token 是同一张，令牌服务调用 0 次 */ }   // 设计测试 8
    @Test void browserRequestsAcquireTheirOwnToken() { /* 经网关来的请求：申请 1 次，req_wl=ai-agent */ }
    @Test void tenantTravelsThroughTheContextFilterNotAHandWrittenAttachment() { /* 附件里的租户来自上下文传递过滤器，等于令牌租户 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests '*DubboMemoryAgentClientTxn*' --tests '*MemoryIdentityScope*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的改动。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew clean build`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: ai-agent 沿用 ai 带来的事务令牌调 ai-memory，去掉手写租户附件"
```

### Task 15: ai-memory：发起方与直接调用方、请求与令牌一致、审计前后对比

**Files:**
- Create：`ai-memory/src/main/resources/db/migration/V7__add_direct_caller.sql`：`ai_memory_event`、`ai_memory_retrieval_eval` 两张表各加 `direct_caller varchar(64)`，可空。
- Modify：
  - `memory/rpc/MemoryRetrievalRpcServiceImpl.java`、`service/impl/DefaultMemoryRetrievalService.java`、`service/policy/MemoryAuthorizationPolicy.java`；
  - 两张表的实体：加 `directCaller`；
  - 请求校验：`caller` 不再必填；
  - `build.gradle`：utils 2.2.5，`version = '1.4.5'`。
- Test：`MemoryRetrievalTenantEvaluationTest.java`（改）、`MemoryRetrievalCallerAuditTest.java`、`MemoryAuditFieldsBeforeAfterTest.java`。

**Interfaces:**
- Consumes：任务 7 的 `TxnTokenContext`；第一期的 `RpcCallerContext`；任务 4 的 `UserContextGuard`。
- Produces：
  - 调用方记录：
    - 发起方：有 `TxnTokenContext` 时取 `requestingWorkload().serviceName()`，没有就取直接调用方；
    - 直接调用方：取 `RpcCallerContext`；
    - 两者分别写进 `caller` 与 `direct_caller`；请求体里的 `caller` 不读。
  - 一致性核对，没有令牌时不核：
    - `guard.check("user_mismatch", 请求的用户等于令牌用户)`；
    - `guard.check("tenant_mismatch", 请求的租户等于令牌租户)`。

- [ ] **Step 1: 写失败的测试**

```java
class MemoryRetrievalCallerAuditTest {   // 设计测试 7
    @Test void requestUserOrTenantDifferentFromTheTokenIsRejected() { /* strict 拒绝；permissive 记 would_reject 并照常执行 */ }
    @Test void auditRecordsTheInitiatorAndTheDirectCaller() { /* req_wl=ai、mTLS 调用方 ai-agent → caller=ai、direct_caller=ai-agent */ }
    @Test void bodyCallerIsIgnored() { /* 请求体 caller=report → 仍记 ai */ }
    @Test void withoutATokenTheInitiatorIsTheDirectCaller() { /* off：caller=direct_caller=ai-agent */ }
}
class MemoryAuditFieldsBeforeAfterTest {   // 设计测试 6
    @Test void eventAndEvalRowsGetTheRealUserOnceAUserContextIsBound() { /* 之前 create_by、update_by 为空；之后为 u1 */ }
    @Test void retrievalReturnsTheSameRowsWithTheTokenTenant() { /* 附件租户与令牌租户相同：检索结果前后一致 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `./gradlew test --tests '*MemoryRetrievalCallerAudit*' --tests '*MemoryAuditFieldsBeforeAfter*'`
Expected: FAIL。

- [ ] **Step 3: 实现** Produces 列出的改动与迁移。
- [ ] **Step 4: 跑测试，确认通过**

Run: `./gradlew clean build`
Expected: PASS；`MemoryRetrievalTenantEvaluationTest` 照旧通过。

- [ ] **Step 5: 提交**

```bash
git add -A && git commit -m "feat: ai-memory 记发起方与直接调用方，请求的用户与租户须与事务令牌一致"
```

### Task 16: gateway 剥掉入站 `Txn-Token` 头；rag 固定租户来源

**Files:**
- gateway：
  - Modify：`src/main/java/com/kellen/config/TrafficGovernanceHeaderFilter.java`：所有入站请求删掉 `Txn-Token`，不分大小写。
  - Modify：`build.gradle`：fleet-identity 1.0.3，`version = '1.4.1'`。
  - Create：`src/test/java/com/kellen/config/TrafficGovernanceHeaderFilterTest.java`（现在没有这个测试）。
- rag：
  - Test：`src/test/java/com/kellen/rag/rpc/RagRetrievalTenantSourceTest.java`。
  - Modify：`build.gradle`：utils 2.2.5，`version = '1.6.1'`。

**Interfaces:**
- Consumes：任务 3 的 `TxnTokens.HTTP_HEADER`（gateway 不依赖 utils，常量照抄一份并注明出处）。
- Produces：网关转发的请求里没有 `Txn-Token`；rag 检索用的租户固定取自租户上下文。

- [ ] **Step 1: 写失败的测试**

```java
class TrafficGovernanceHeaderFilterTest {
    @Test void inboundTxnTokenHeaderIsStrippedOnEveryRoute() { /* Txn-Token、txn-token、TXN-TOKEN 都删；别的头不动 */ }
}
class RagRetrievalTenantSourceTest {
    @Test void tenantComesFromTheTenantContextNotTheRequest() { /* TenantContextHolder 为 t1：检索用 t1 */ }
}
```

- [ ] **Step 2: 跑测试，确认失败**：gateway 的用例 FAIL。rag 的用例若已通过，就只作为守护测试，记进台账。
- [ ] **Step 3: 实现**：改 `TrafficGovernanceHeaderFilter`。
- [ ] **Step 4: 跑测试，确认通过**

Run: 两个仓库各跑 `./gradlew clean build`。
Expected: PASS。

- [ ] **Step 5: 提交**：两个仓库各一笔。
  - gateway：`fix: 网关剥掉入站的 Txn-Token 头`
  - rag：`test: 固定 rag 检索的租户来源`

### Task 17: 私有工具

**Files:**
- 私有（`~/.config/kellen-github/tools/`，不进 Git）：
  - Modify：
    - `chain-verify.py` 与 `run_chain_verify.py`：加三行，36 行变 39 行：
      - `tts-direct-401`：以 dev-tools 证书直连 user 的令牌端点，不带 `client_id` 与访问令牌，期望 401 `invalid_client`；
      - `tts-via-gateway-403`：经网关请求 `/user/internal/tts/token`。网关去掉 `/user` 前缀后转给 user，期望 user 的 HTTP 策略回 403，因为路由 `user-tts` 的调用方不含 gateway；
      - `tts-jwks-public`：以 dev-tools 取公钥集合，期望 200，且每把钥只有公钥字段。
    - `fleet_metrics.py`：显示 Global Constraints 列出的六个指标。
    - `identity_negative.py`：加第三期的反向用例。以 dev-tools 身份直连 ai-agent，访问令牌按 `run_chain_verify.py` 的做法从本机会话记录取得。下面四种在 strict 下都期望 403：
      - 伪造签名的 `Txn-Token`；
      - 过期的；
      - 别的用户的；
      - 租户与租户头不一致的。
    - `README.md`。
  - Create：`txn_leak_scan.py`，只输出计数：
    - Redis：
      - `fleet:security:sctx:*` 的键数，以及其中头 `typ` 不是 `fleet-ctx+jwt` 的个数；
      - 全库值里头 `typ` 为 `txntoken+jwt` 的个数，应为 0。
    - 日志：读日志的来源与 `fleet_metrics.py` 相同。数三段式 JWS 里头 `typ` 为 `txntoken+jwt` 的个数，应为 0。
    - 只解码头部，不打印任何值。

**Interfaces:**
- Consumes：任务 2 的 `bao_transit.py`；第二期的 dev-tools 证书与 `fleet_https.py`。
- Produces：任务 18 用的运行验证工具。

- [ ] **Step 1: 确认缺**：`grep -c "tts-" chain-verify.py` 为 0；`txn_leak_scan.py` 不存在。
- [ ] **Step 2: 实现**：按 Files 改。
- [ ] **Step 3: 检查**：
  - 各工具 `python3 -I <工具> --help` 都通过；
  - `chain-verify.py` 的行清单有 39 行。
  - 实跑放到任务 18。
- [ ] **Step 4: 记录**：在 README 里记下变更。

### Task 18: 上线与开关切换（off → permissive → strict）

**Files:**
- Modify：
  - message、mcp、report、rag 的 `build.gradle`（utils 2.2.5，版本号见取舍 17），以及各仓 CI 固定的 utils 检出提交，照第二期升级提交的改法。user、ai、ai-agent、ai-memory、gateway 已在任务 10–16 改过，这里只对齐 CI。
  - Nacos：`FLEET_SECURITY/fleet-security-policy.yaml` 与 `DEFAULT_GROUP/user-spring.yaml`。用 `utils/ops/github-dev` 的同步脚本按 CAS 发布，并读回。
- 不改 NAS 编排。

**Interfaces:**
- Consumes：任务 1–17 的全部产出。
- Produces：服务身份第三期上线。

- [ ] **Step 1: 发布前准备**：
  - 备份 Nacos `FLEET_SECURITY` 与 `user-spring.yaml` 的快照。
  - 9 个服务各自 `clean build`；`verify_configuration.py` PASS。
  - 推送并读回各提交的 CI；user、ai、message、gateway 用 `gh workflow run CI --ref main` 手动触发。
  - 本期改过依赖的仓库，先请维护者在 IDEA 重新加载 Gradle。
- [ ] **Step 2: off 下上线新版本**：
  - Nacos 发布新策略：`user-context.mode: off`、新行、`required` 标记、`user-tts` 路由；同时发布 `user-spring.yaml`。
  - 经 IDEA MCP 重启 9 个服务。
  - 全链路 `run_chain_verify.py` 39 行 OK；第一、二期的反向用例照旧。
  - `bao_transit.py status` 与 `fleet_metrics.py`：
    - user 能读钥，启用版本的仪表为 1；
    - `fleet_user_context_decisions_total` 没有数据；
    - 各服务没有申请令牌。
- [ ] **Step 3: 切 permissive**（改 Nacos，不重启）：
  - 全链路 39 行 OK。
  - `fleet_user_context_decisions_total` 只有 `allowed`；出现 `would_reject`，先查清来源再继续。
  - 一个外部请求至多一张：跑一遍全链路，`fleet_txn_token_acquisitions_total{result="issued"}` 的增量不超过链路里的用户请求数。
  - Transit 签名耗时：从 NAS Prometheus 读 `fleet_identity_transit_sign_seconds` 的 p50、p99，记进运行验证（设计稿“dev 里的耗时实施时实测”）。
  - `txn_leak_scan.py`：Redis 有 `sctx` 键，且都是 `fleet-ctx+jwt`；Redis 与日志里的事务令牌都是 0。
  - ai-memory 新写入的检索记录：`create_by` 有值，`caller` 与 `direct_caller` 符合预期。只查计数与服务名。
- [ ] **Step 4: 切 strict**（改 Nacos，不重启）：
  - 全链路 39 行 OK。
  - `identity_negative.py` 第三期的反向用例都是 403；令牌端点的三行照旧。
  - 判定计数与原因相符。
- [ ] **Step 5: 删旧接口**：
  - 从 Nacos 策略里删掉 `SecurityContextRpcService` 一行并读回；全链路再跑一遍。
  - 此后要回滚到 `off`，得先把这一行加回，因为 `off` 走的就是它。
  - 代码里删除旧接口，放到下一次发版。
- [ ] **Step 6: 看一次轮换**：维护者用 `bao_transit.py rotate` 手动轮换一次，不等 7 天。之后核对：
  - 立即：公钥集合有 v1、v2，签发仍用 v1；
  - 10 分钟后：新令牌的 `kid` 是 v2；
  - 再过 6 分钟：公钥集合只剩 v2；
  - 全程全链路 OK，`bad_signature` 与 `unknown_key` 都是 0。
  - 这一步顺带在 NAS 上实测了 `ecdsa-p256` 能 `rotate`。
- [ ] **Step 7: 收尾**：
  1. 跨过一次证书续期后核对：user 的签发照常，`fleet_identity_transit_sign_seconds_count{result="failure"}` 没有增加。
  2. 删掉本期的分支与工作树。
  3. 归档 Wiki，以“已提交推送 <hash>”为准。
