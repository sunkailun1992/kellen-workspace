# 服务身份第三期（用户上下文令牌）执行中的裁定与推迟项

- 计划：`docs/superpowers/plans/2026-12-07-phase3-user-context-tokens.md`（18 个任务，维护者 2026-12-07 16:41 批准，本会话内联执行）。
- 设计：`docs/superpowers/specs/2026-12-01-dubbo-service-identity-and-user-context-design.md`（第九轮 19ba910）。
- 来源：执行账本（`.superpowers/sdd/2026-12-07-phase3-user-context-tokens/progress.md`，不进版本库）里全部含 `Ruling:` 的行与
  `minor (deferred)` 行，按记录顺序原样摘出。每条裁定的写法是“发现或决定 — 为什么 — 错了的代价”。
- 收尾产物：utils 2.2.6（266ada8）已发布并读回；8 个服务升到 utils 2.2.6、网关的 CI 改检出同一发布提交（9 个仓库 CI 全绿）；NAS Prometheus 部署了
  `FleetTransitSignFailures` 与 `FleetTxnTokenIssuanceUnavailable` 两条告警。


## 裁定（207 条）


### 开工准备

1. 台账目录用 sdd-workspace 给的 .superpowers/sdd/2026-12-07-phase3-user-context-tokens/，不是计划写的 .superpowers/sdd/phase3/ — 脚本只认按计划文件名取的目录，与前几期一致 — 错了没有代价。
2. 多仓执行：简报用 task-brief -C kellen-workspace 写进本工作区，BASE 取对应仓工作树的 HEAD，完成用本目录的 phase3-done（多仓版 task-done）记台账 — skill 自带的 task-start/task-done 只认当前仓库 — 代价：台账行多一个 repo 字段，终审打包要按仓分别取范围。
3. 工作树用 git worktree 放外盘任务临时工作区，不用会话自带的工作树工具 — 维护者全局规则指定了位置，本期跨 9 个仓库 — 代价：应用面板看不到这些工作树，收尾时手动删。
4. 短分支去掉上游 — 从 origin/main 建分支会自动把上游设为 origin/main，裸 git push 会推到 main — 没有代价。

### 任务 1

5. Spring Vault 实际解析为 4.0.4（Spring Cloud 2025.1.4 的 BOM），计划写 4.0.5 — 照取舍 2“跟随 Spring Cloud 管理的 4.0.x、不单独升级”；用到的 write/read、LifecycleAwareSessionManager、证书认证在 4.0.4 源码核过 — 错了没有代价。
6. fleet-identity 加 testImplementation nimbus-jose-jwt 10.4（简报写依赖不变）— 容器用例要求用 Nimbus 验签，Boot BOM 不管它，版本取根项目经 Spring Security 解析到的 10.4；只在测试类路径、不进 POM — 代价：测试依赖多一个。
7. OpenBaoSession 构造时先登录一次，失败只记 WARN 不抛，第一次签名或读钥时由会话管理器再登录 — OpenBao 不是启动的硬依赖（与身份续期一致），Transit 不可用时端点按取舍 6 回 503 — 代价：配置错要到第一次用时才暴露（WARN 日志可见）。
8. 换证后的重新登录排到会话自己的调度器上执行，不在身份续期线程里同步登录；新证书登录失败后，原令牌每次续期或重新登录成功都再试一次 — 不拖慢其他换证订阅者，旧证书到期前总能换过去 — 代价：换证到新令牌生效之间有一次调度的延迟。
9. 抽出 OpenBaoSettings.from(openBao, 信任域)，自动配置与 OpenBaoTransit.login 共用（简报只列 Modify IdentityProperties 与 build.gradle）— 免得服务器身份缺省值写两处 — 代价：动了自动配置三行，已有用例覆盖。
10. OpenBaoContainerIT 新加的 3 个用例本机无 Docker 跳过（编译通过）；按简报推送后看 CI，即任务 9 推 utils main 时；rotate 与读公钥是否成立先由任务 2 的 NAS 读回实测 — 代价：用例本身若写错，要到任务 9 的 CI 才发现。

### 任务 2

11. 简报第 2 步写 python3 -m pytest，本机 python3.15 没装 pytest — 改用与 CI 相同的 python3 -m unittest discover -s ops/github-dev/tests（-k 过滤）— 若错：只影响本地命令写法，CI 跑的就是 unittest。
12. transit 挂载另加 lifecycle { prevent_destroy = true }（简报未列）— deletion_allowed=false 只防删钥、不防卸载挂载；卸载会丢掉全部钥版本，已签发的令牌全部验不过 — 若错：将来真要卸载时先删这一行再 apply。
13. 策略路径用 ${local.txn_signing_key} 插值，不写死 fleet-txn-token — 钥名只在 locals.tf 定义一处，测试按 local 值核对 — 若错：无行为差异（plan 里路径已展开为 fleet-txn-token）。
14. probe 比简报多三项（openssl 篡改输入验签不通过、user 的 AppRole 令牌签 Transit 403、ai 的身份登录 user-tts 不成功）— 分别证明验签是真的在验、只有 user-tts 能签、角色只认 user 身份 — 若错：只是多做了核对。

### 任务 3

15. 原因码另加 keys_unavailable（简报十个原因码里没有）— 取公钥集合本身失败（user 不可用）是技术故障，不是签名不对也不是不认识的钥；上线观察的 unknown_key、bad_signature 应为 0，混进去会误报 — 若错：后续任务的计数与告警多一个原因码要映射
16. TxnTokens 另加 SCOPE（"scope"）与 keyId(钥名, 版本)（简报 Produces 未列）— 夹具与任务 10 的 kid 写法 <钥名>.v<版本> 都要用，集中在 TxnTokens 一处 — 若错：多两个公开成员
17. aud 按“含本信任域”核对，不要求只有一个值 — RFC 7519 §4.1.3，Spring Security JwtClaimValidator 与 Nimbus DefaultJWTClaimsVerifier 都这样；令牌只由 user 签、只写一个受众 — 若错：带多个受众的令牌也能过（只有拿到 Transit 钥才签得出）
18. 未列原因的情形：缺 exp/iat → missing_claim；缺 kid → unknown_key；req_wl 不是 SPIFFE ID、声明的 JSON 类型不对 → malformed；缺 iss/aud → wrong_issuer/wrong_audience — 都是拒绝，只差原因码 — 若错：计数归类不同
19. 紧凑序列化先按 base64url 字符集严格匹配再解析（RFC 7515 §5.2 第 2 步）；Nimbus 自带的 split 会去掉首尾空白 — 若错：只影响非 Nimbus 生成的带空白令牌
20. typ 不分大小写、没有“/”时按补上 application/ 比较（RFC 7515 §4.1.9）；业务上下文同样接受 application/fleet-ctx+jwt — 若错：无（两种写法同义）
21. SignedContextCodec.decode 另核 ctx.userId 等于 sub、ctx.tenantId 等于 tenant_id 声明；取钥失败也返回空（调用方改走取上下文的老路，失败即关）— 若错：user 签出不一致的上下文时这里拒收
22. FleetTxnTokenAutoConfiguration 在配了 fleet.security.trust-domain 时才生效，验证器与编解码器以 bean txnJwkSource 存在为条件 — 没有信任域或内部 HTTP 客户端的服务不会因此启动失败；要用的服务缺 bean 时注入处报错 — 若错：漏配信任域的服务到注入时才发现
23. RemoteTxnJwkSetSource 只留公钥部分（toPublicJWKSet），Accept 写 application/jwk-set+json 与 application/json — 若错：无
24. 测试比简报多：scope 空格分隔、keys_unavailable、更多拒收用例（载荷不是 JSON、五段、缺 kid、缺 exp/iat/tctx）、业务上下文换信任域与不认识的钥、自动配置与本地 txnJwkSource 覆盖；另做 6 处改坏检查（取钥跟灰度、限频报错类型、到期不留偏差、不核租户、不核类型、不核受众）全部被抓住 — 若错：无

### 任务 4

25. user-context 只认 required，别的非空值（如拼错的 requird）让这次刷新失败 — 拼错悄悄变成“不要求”会让提供方不验令牌 — 错了的代价：以后要加别的取值得改代码。
26. scope 或 methods 写在没标 required 的行、methods 里方法名或 authority 为空，都让这次刷新失败（沿用旧策略） — 多半是漏写 required 或漏写权限码，宁可拒收 — 代价：想先登记权限码、后开 required 的人得一次写齐。
27. 策略校验的报错与模式日志都不带配置值，只写行名、键名与规则 — 红线“不打印私有配置值” — 代价：排错时要自己去 Nacos 看值。
28. 用户上下文模式与守卫放在单独的、总是注册的 FleetUserContextAutoConfiguration（不依赖信任域；没配就是 off，什么也不做） — 配了非 off 而传输层不严格时要在启动时失败，不能因为缺信任域就不装 — 代价：每个服务多两个 bean 和一个监听器。
29. 推送不一致（非 off 而 RPC 或 HTTP 实际模式不是 strict，含只降传输层的推送）保持原值并记 ERROR；推 off 总是采纳 — 比退回 off 更严（用户上下文校验不会悄悄失效），回滚时先关用户上下文就行 — 代价：先降传输层、没先关用户上下文时，会有一段“用户上下文 strict、传输层 permissive”，只靠 ERROR 提醒。
30. 每次刷新都从同一份 Environment 重读三个模式，监听键为 fleet.security.user-context.* 与 RPC、HTTP 两个模式键 — Spring Cloud 只报值变了的键，先推用户上下文（被拒）、后推传输层 strict 时要采纳等着的值；加了 aTransportOnlyPushReReadsAllThreeModes — 代价：无。
31. 守卫只记不通过（would_reject、rejected），通过不计数；RpcCallerContext 有值记 rpc/provider，否则 http/resource-server；consumer 方向留给任务 5、6 的过滤器 — 简报只定义不通过时的计数 — 代价：通过率要看过滤器的 allowed 计数。
32. service 标签取 RpcContext.getServiceContext().getUrl().getServiceInterface()，只在 RpcCallerContext 有值时读，不用 getInterfaceName() — Dubbo 3.3.7 的 getInterfaceName() 取 consumerUrl，提供方为空；调用结束后服务上下文会残留上一次的 URL — 代价：异步提供方回调线程里的核对会记成 http/-。
33. UserContextDecisions 对 rejected 与 would_reject 各记一条 WARN（同 RpcIdentityDecisions），只含链路、方向、接口与原因码 — 便于对照指标查日志 — 代价：permissive 期间日志量随不通过次数增长。
34. 启动失败分析器 UserContextModeFailureAnalyzer 注册在根 spring.factories；说明写三个实际模式（小写），认不出的值不进说明，做法提醒 YAML 里 off 要加引号 — 任务 18 写 Nacos 配置时 "off" 必须加引号，否则读成布尔值、启动失败 — 代价：无。
35. 测试修正：全局注册表是组合注册表，加入本测试的注册表时会带进前面用例登记过的计数器（计数 0），“没有计数器”的断言随用例顺序失败；改按计数之和断言（同仓库其他测试） — 第一次转绿时 passingChecksRecordNothing 因顺序失败，查明后改测试，不改实现 — 代价：无。
36. 简报之外加的测试：UserContextPolicyTest 4 个（拼错的 user-context、漏标 required、空权限码、刷新改三列生效）；UserContextModesTest 8 个（运行中改 off 按 permissive、关掉总是采纳、认不出的值保持原值且日志不带值、没记启动模式按 off、启动时认不出值、off 不要求传输层、失败分析器已注册、只推传输层也重读）；UserContextGuardTest 2 个（通过不计数、Dubbo 调用内外的标签）；19 项变异全部被抓（task-4-mutations.log） — 代价：无。
37. Javadoc 默认只报前 100 条警告，任务 3 新文件里 13 处 no main description / no comment 当时没看到；本任务新代码已补齐（剩默认构造器一类，同仓库惯例），任务 3 的在单独的文档提交里补 — 代价：无。

### 任务 5

38. 守卫这一期只把 kellenTxnTokenConsumer 加进消费方必需的过滤器；提供方的 kellenTxnTokenProvider 连同 excludingTheTxnFiltersFailsStartup 的提供方那一半、IdentityFilterGuardTlsIntegrationTest 里“去掉全部默认再列回”那条改成 -default,kellenServiceIdentity,kellenTxnTokenProvider，都移到任务 7 与提供方过滤器一起做 — Dubbo 导出前的配置校验 ConfigValidationUtils.checkMultiExtension 不认没登记的过滤器名（-名字 不查，列回的要查）：列回它导出失败，不列回又被守卫拦下，任务 5 的状态下那条集成测试过不了（实测） — 任务 7 漏做则提供方能用 filter 配置去掉事务令牌过滤器，任务 7 必须补上。
39. 消费方过滤器删残留时，调用上的附件与线程上的客户端附件（RpcContext.getClientAttachment）都删，不分大小写 — Dubbo 在过滤器链之后才把客户端附件并进调用（没有的键才并），Triple 又把附件键转成小写的 HTTP/2 头，大小写不同的残留会混进或盖掉本请求的令牌 — 代价：业务代码自己写进客户端附件的 txn-token 会被删（本就不该写）。
40. 消费方过滤器取策略不看身份桥的启动模式；strict 拒绝时 RpcException 带上申请失败的异常作原因（只含原因码），调用方可按停用、租户不符等回应外部请求 — 用户上下文模式不是 off 时 UserContextModes 已保证 RPC 实际模式是 strict，多判一次是测不到的分支 — 代价：无。
41. TxnTokenDeniedException 在构造时就按原因码的样子（小写字母开头，只含小写字母、数字、下划线，至多 64 字符）收 error 与 reason，不是的当作没有 — 应答可能带用户数据，放在异常里各个来源都守得住，消息与日志都带不出 — 代价：令牌服务将来用大写或带连字符的码会被丢掉（计划取舍 6 定的是小写下划线码，任务 11 照此实现）。
42. TxnTokenSession 加重入保护：申请途中同一线程再要令牌，直接按暂不可用失败；客户端返回空白令牌、或抛 Denied/Unavailable 以外的运行时异常，都按暂不可用记住；等待者拿到同一个异常实例 — 等自己的 future 会永远卡住，以后给内部 HTTP 调用加令牌的拦截器若也拦到申请令牌这次调用就会触发；简报没写后两条 — 代价：无。
43. TxnTokenSession#txn() 只解析不验签，取值不是可打印 ASCII（不含空白，至多 128 字符）时当作没有 — 值不可信，进日志前防伪造的换行 — 代价：令牌服务改用更长或带空白的 txn 时日志里看不到（设计用 UUID）。
44. HttpTxnTokenServiceClient：应答至多读 64 KiB，超出按不是事务令牌（暂不可用）处理；token_type 按 RFC 6749 第 5.1 节不分大小写；推不出范围也计 unavailable；每次失败记一行 WARN（只写状态码与原因码） — 简报没写这几处 — 代价：故障时日志量随请求量增长（UserContextDecisions 也按次记 WARN）。
45. 自动配置的客户端 bean 要有 FleetInternalHttp 与 RpcAccessPolicy 两个 bean，排在 FleetRpcSecurityPolicyAutoConfiguration 之后，client_id 取 spring.application.name（没配则启动失败），服务自己提供 TxnTokenServiceClient 时让位；补了 autoConfigurationRegistersTheClientForThisService — 简报只写“注册客户端” — 代价：配了信任域、有策略表与内部 HTTP 客户端却没配服务名的上下文会启动失败（各服务都配了服务名；任务 10 起各仓库升级时留意测试上下文）。
46. TxnTokenRequest 的紧凑构造器要求 subjectToken 与 transport 非空；toString 只带租户、入口方式与灰度标签 — 早失败，打印不带令牌与地址 — 代价：无。
47. 简报之外加的测试 22 个：TxnTokenSessionTest 7 个（拒绝原样交给每个使用者、空令牌、没灰度的请求在灰度线程上仍走稳定、拿不到令牌的会话、申请参数的打印、重入、不可打印的 txn）；TxnTokenBindingTest 3 个（绑定空值遮住外层、别的线程看不到、关两次不扰乱后来的绑定）；HttpTxnTokenServiceClientTest 7 个（范围取自策略表、不是原因码的错误字段丢弃、token_type 不分大小写、按请求灰度且不回落、user 不可达、自动配置、user 不应答按时限失败）；RemoteTxnJwkSetSourceTest 1 个（user 不应答按时限失败）；TxnTokenConsumerFilterTest 4 个（没注入按 off、身份没装不写附件、只在消费方启用、按名从 Spring 注入） — 代价：无。
48. 申请事务令牌与取公钥集合每次调用限时 5 秒（TxnTokens.SERVICE_TIMEOUT，与内部 HTTP 客户端的连接超时相同），超时按暂不可用（申请）或取不到（公钥集合，交给 Nimbus 的缓存与限频层）处理；为此 FleetInternalHttp 加 restClient(service, timeout) 重载（Spring 7.0.6 的 JdkClientHttpRequestFactory#setReadTimeout，到点连应答正文一起关掉），任务 3 的 RemoteTxnJwkSetSource 一并改用 — 变异检查时 H1、H2 两个变异体让测试挂住，jstack 证实卡在 RestClient#exchange：内部 HTTP 客户端只有连接超时、没有读超时，user 或 OpenBao 卡住时外部请求一直挂着，同一请求里等这张令牌的线程也跟着等；设计要求签不出新令牌时外部请求失败并告警；Nimbus 10.4 拉远程公钥集合缺省连接与读取各 500 毫秒（本机 jar 常量核实），这里多一次到 OpenBao 的来回，取 5 秒 — 代价：user 5 秒内答不出时，strict 下该请求失败，permissive 下退回 resolve；签名耗时在 dev 实测前，5 秒是保守取值，实测后可调；公钥集合应答仍不设大小上限（Nimbus 缺省 50 KiB），对端已由 mTLS 核为 user，留给终审判断。
49. HttpTxnTokenServiceClientTest 的测试服务器改为没排应答就立刻回 404（mockwebserver3 QueueDispatcher#setFailFast） — 原来不该发出的请求会让测试一直等应答，变异检查里挂了两次；现在当场失败 — 代价：无。

### 任务 6

50. TxnSecurityContextSource 的加载器先 session.token() 再调 current()（简报的加载器只调 current()） — 申请失败要在这里按原因分流：放到 Dubbo 消费方过滤器里申请，strict 下拒绝会被包成 RpcException，permissive 下还会不带令牌照常调用，都拿不到 TxnTokenDeniedException 的原因码 — 代价：无（本请求内令牌只申请一次，消费方过滤器再取时直接用）。
51. 技术故障 = 除“原因码对得上状态的拒绝”以外的一切运行时异常（简报列了暂不可用、没有状态的拒绝、RpcException），另含 user 给的签名验不过、没有 UserContextRpcService 提供方、缓存没配核对器；strict 下已是 FleetSecurityContextUnavailableException 的原样抛出，其余包一层，消息只带起因的类名；会话为空是程序错误，直接抛空指针，不当技术故障 — 漏掉的异常在 strict 下会成 500 而不是 503、在 permissive 下不退回 — 代价：程序错误在 permissive 下也会被退回 resolve 掩住，只能从 would_reject 的 WARN 里的类名看出。
52. getSigned 里加载器给的签名验不过时抛 FleetSecurityContextUnavailableException（503）并记一行 WARN（不带 JWS） — 简报只说“按技术故障处理”，没说异常类型；用现有的 503 异常，资源服务器的错误处理不用改 — 代价：无。
53. 任务 3 的 SignedContextCodec 加 verify（与 decode 同样核对，另给可用到的最后一刻 = exp 加 60 秒）、usable 与 Verified 记录，decode 改为委托 verify — 本地缓存要按签名的可用期封顶，又不想每次命中都重新验签 — 代价：无。
54. 签名形式的本地副本最多用到签名可用的最后一刻（不论 contextCacheTtl 配多长）；Redis 副本验不过时先删再重新加载，删不掉只记日志 — 本地缓存时长可配，配得比 5 分钟长时不能用过期的签名；先删是为了重新加载的结果不是 OK（不写 Redis）时坏副本不留下 — 代价：验不过时多一次 Redis 删除。
55. 请求的租户是空白时按默认租户处理（键尾 _、读出不核租户） — 键本来就把空白当 _，核对若按空白去比会次次失败 — 代价：无（转换器已把空白的租户头当没有）。
56. FleetJwtAuthenticationConverter 的构造不变，内部建 ResolveSecurityContextSource、传 TxnTokenSession.unavailable()；SecurityContextSource 的 bean 注册与转换器改用它留给任务 8 — 简报只说把 load 原样挪过去，转换器与自动配置是任务 8 的改动 — 代价：无。
57. TxnSecurityContextSource 不像 resolve 那样绕开灰度核验没通过的请求 — 签名的结果由 user 算出、经 Dubbo 按请求的灰度路由，没有灰度授权的请求只会到稳定的 user，记进 stable 一路是对的；resolve 要绕开，是因为 user 的灰度实例上提供方就是本实例，这一点归任务 12 的 LocalSecurityContextSource — 代价：任务 12 漏做则 user 灰度实例本地算出的签名结果会进 stable 一路。
58. “按当前位置记判定”（RpcCallerContext 有值记 rpc、provider 与接口名，否则记 http、resource-server 与 -）从 UserContextGuard 挪进 UserContextDecisions.recordHere，守卫与 TxnSecurityContextSource 共用；permissive 退回时那一行 WARN 带起因的类名，不带消息（Dubbo 的消息可能带地址） — 简报要“记 would_reject 与一行 WARN”，判定本身已记一行 WARN，另记一行就是两行，而判定那行原来不带起因 — 代价：无。
59. anExpiredCopyIsReloaded 走 5 分钟加 61 秒（简报写 5 分钟加 60 秒） — 到期加 60 秒偏差的那一刻仍可用（任务 3 的 SignedContextCodecTest 定的边界），走到那一刻不会重新加载 — 代价：无。
60. 简报之外加的测试 23 个：SecurityUserCacheSignedTest 11 个（删写 Redis 失败照样返回、别的租户的副本重新加载、验不过的副本在重新加载不是 OK 时也删掉、本地命中不碰 Redis 与加载器、本地副本不过签名可用期、加载结果是别的用户、加载结果是别的租户、两条路由分开存、空白租户按默认租户、路由必填、没配核对器拒用）；TxnSecurityContextSourceTest 6 个（提供方调用里记 rpc 一路、没有状态的拒绝、RPC 失败、user 给的签名验不过、没有提供方，都按技术故障；灰度请求不用稳定一路的副本）；SignedSecurityContextTest 5 个；SignedContextCodecTest 1 个（verify 给出可用的最后一刻） — 代价：无。

### 任务 7

61. 提供方过滤器的三个协作对象经 setter 按名字从 Spring 注入（bean userContextModes、txnTokenVerifier、securityContextSource） — Dubbo 的 SpringExtensionInjector 只按 setter 名取 bean，不按类型兜底、也不看 @Primary；没注入时模式按 off、验证器按 keys_unavailable、来源按 context_unavailable — 代价：任务 8 必须把 utils 的 SecurityContextSource bean 命名为 securityContextSource；任务 12 里 user 的本地来源要么用同一个 bean 名，要么 utils 那个 bean 加 @ConditionalOnMissingBean(SecurityContextSource.class)，否则 user 的提供方会注入 utils 的远程来源（自己调自己）。
62. 都通过后绑定的 TxnTokenContext、UserContextHolder、TenantContextHolder 在调用结束时恢复进来时的值，不一律清掉 — injvm 调用在调用方线程上执行，清掉会抹掉调用方自己的上下文 — 代价：无。
63. permissive 下第 3–9 步不通过只记“本该拒绝”，什么都不绑定（验过的令牌也不绑） — 设计里 permissive 照常执行、不建立用户上下文；绑半截上下文，业务代码会拿到没过核对的身份 — 代价：permissive 期间这类调用里业务代码看不到令牌，再调下游也不带令牌（与 off 相同）。
64. 原因码：没注入验证器、或验证时抛了意外的运行时异常，按 keys_unavailable；没有业务上下文来源、或来源抛异常，按 context_unavailable；附件不是字符串按 malformed — 都是无法确认，一律按拒绝处理（fail closed） — 代价：指标里这几种情况并进已有原因码，要看日志里的起因类名区分。
65. 放行也计数，原因码写 allowed（同第一期 RPC 判定的写法） — 代价：无。
66. 拒绝日志只写验过的令牌的 txn，且只在它是可打印 ASCII（不含空白，至多 128 字符）时写，否则写 -；为此 TxnTokenSession.printable 改为包内可见，新加 UserContextDecisions.recordProvider（比 record 多记直接调用方与 txn） — 令牌由 user 签发也不全信，防伪造日志行；没验过的令牌不取 txn — 代价：无。
67. 附件 txn-token 读出后，从调用附件与服务端附件（RpcContext.getServerAttachment）里都删掉，不分大小写，off 模式也删 — Dubbo 的 ConsumerContextFilter 会把服务端附件带给下游，业务代码也不该读到令牌原文 — 代价：off 期间提供方同样读不到这个附件（本来就不该读）。
68. strict 拒绝抛 RpcException(FORBIDDEN_EXCEPTION)，消息只带接口名与原因码，不带令牌、用户与租户 — 代价：无。
69. 守卫的提供方必需过滤器加上 kellenTxnTokenProvider（任务 5 取舍 1 留到本任务做）：只列回身份过滤器、去掉了事务令牌过滤器的导出被拒绝 — 代价：显式写 filter 列表的服务要把两个名字都列回（IdentityFilterGuardTlsIntegrationTest 已按此改）。
70. 测试支架 TlsDubboHarness 的端口竞争（ecf47ad 起就有的偶发失败：先取一个空闲端口再关掉，Dubbo 随后绑定，中间端口可能被别的连接或服务拿去；本任务 clean build 里 FilterlessInvokerTlsIntegrationTest 报 Address already in use）按缺陷修：导出时只在异常链里有 java.net.BindException 时换一个端口、在新模块里重新导出，至多 5 次，别的失败照抛 — 原因已查明并用占住端口的用例稳定复现；Dubbo 不能绑 0 号端口（0 取默认 50051，-1 是全进程共用一个随机端口，会让不同应用挤进同一个服务端），没法让系统在绑定时分配，只能在冲突时重新分配；重来只针对支架的端口分配，被测代码与断言不变 — 代价：若有代码真的让端口冲突，多试 4 次后照样失败；TlsDubboHarnessTest 3 个用例钉住（占住的端口换掉并能调通、上限 5 次、守卫拒绝这类别的失败不重来）。
71. 核对附件租户时不再另判空白（删去多余的 isBlank） — TenantContextHolder.setTenantId 写入空白即清除，getTenantId 不会返回空白，这个判断走不到（变异 F11 存活，是等价变异） — 代价：若以后 TenantContextHolder 改成存空白，空白租户会按不一致拒绝（往拒绝那边错，不会放行）。
72. 简报之外加的测试 10 个：TxnTokenProviderFilterTest 10 个（进程内调用后恢复调用方上下文、txn 不可打印不进日志、permissive 什么都不绑、令牌无效按验证器的原因码、技术故障 strict 拒绝且日志写起因类名、没注入协作对象什么都不信、没标 required 的接口不动、放行只计数不写日志、Dubbo 只在提供方激活且排在身份与上下文传递之后、Dubbo 按名字从 Spring 注入）；另有 TlsDubboHarnessTest 3 个（见支架端口一条）。

### 任务 8

73. 计划漏了资源服务器对 user 的 UserContextRpcService 的 Dubbo 引用（只有 resolve 的 SecurityContextRpcService 引用），本任务在 FleetSecurityContextDubboAutoConfiguration 补上 userContextRpcService（参数照抄 resolve 的引用：init=false、check=false、lazy、3 秒、retries=0、跟灰度；本服务自己提供时不建） — 没有它，模式不是 off 时 TxnSecurityContextSource 每个请求都报“没有签名业务上下文的提供方”（strict 503） — 代价：user 在任务 12 必须把 current() 声明为幂等，请求发出后的连接类失败才会按预算重试。
74. 入站 Txn-Token 头验不了（keys_unavailable：公钥集合暂不可用、没有验证器、验证器抛意外的运行时异常）strict 回 503 并记 rejected 与一行 ERROR，permissive 记 would_reject 后自己申请 — 设计“拿不到事务令牌……回 503”与取舍 11：技术故障不是令牌不对，不回 403 — 代价：公钥集合长时间不可用时，strict 下带头的请求全是 503（与自己申请时一致）。
75. 同一请求带了不止一个 Txn-Token 头、或头是空白，按 malformed 拒绝（strict 403，permissive 本该拒绝后自己申请） — 多个头无法确认取哪一个，任取其一都可能被利用 — 代价：无。
76. 入站头核对通过也计数（allowed/allowed，同任务 7 取舍 5） — 代价：无。
77. 入站头的原因码：范围不含 fleet.rpc 记 insufficient_scope；sub 不等于 user_id、或 tctx.idp_sub 不等于访问令牌的 sub（含访问令牌没有 sub）都记 subject_mismatch；租户头与 tctx.tenant_id 不同记 tenant_mismatch；验证失败沿用验证器的原因码 — 取舍 10 的五项各有原因，两项身份核对并成一个码，日志与指标里不区分是哪一项 — 代价：排查身份不一致时要看是哪一边的 sub 对不上（不记 sub 本身，避免把用户标识写进日志）。
78. 认证阶段拿不到业务上下文的 ERROR 行带起因的类名（简报只说写原因与 txn） — 类名不敏感，能区分 KeySourceException、RpcException、TxnTokenUnavailableException 等，不写消息（Dubbo 的消息可能带地址） — 代价：无。
79. 没有当前请求、或没有令牌服务客户端时，会话按 unavailable（拿不到令牌）；模式不是 off 时随后由 TxnSecurityContextSource 按技术故障处理（strict 503） — fail closed，不在没有请求的线程上替用户申请令牌 — 代价：无。
80. 缺省业务上下文来源注册成 bean 名 securityContextSource、@ConditionalOnMissingBean(SecurityContextSource)；容器里没有 UserContextModes 时退回 resolve，有时是 TxnSecurityContextSource（off 时它本身就交给 resolve）；模式与会话工厂经 ObjectProvider 取 — 生产上 FleetUserContextAutoConfiguration 总是注册，退回只为只导入部分自动配置的测试与嵌入方；任务 7 的 Dubbo 提供方过滤器按这个 bean 名注入 — 代价：服务自己的来源若不用这个 bean 名，提供方过滤器注入不到（按 context_unavailable 拒绝），任务 12 的 user 本地来源要用这个名字。
81. TxnTokenSessions 注册在 FleetTxnTokenAutoConfiguration（配了信任域才生效），另加 @ConditionalOnBean(UserContextModes) 并排在 FleetUserContextAutoConfiguration 之后；验证器、令牌服务客户端、策略表经 ObjectProvider 可缺 — 现有的 HttpTxnTokenServiceClientTest、RemoteTxnJwkSetSourceTest 只加载这一个自动配置，没有模式；没有信任域就没有会话工厂，转换器按 unavailable 开会话 — 代价：无。
82. SecurityUserCache 的自动配置经 ObjectProvider 带上 SignedContextCodec（配了信任域才有） — 签名形式的缓存读出要验签，没有核对器时 TxnSecurityContextSource 按技术故障处理 — 代价：无。
83. permissive 下退回 resolve 后若 resolve 自己也抛暂不可用，转换器同样记 rejected 与一行 ERROR（模式不是 off 就记） — 这时请求确实回 503，记成 rejected 与实际结果一致 — 代价：无。
84. SecurityContextResult 新加 TXN_TOKEN_REJECTED（403“事务令牌无效”），只由资源服务器本地判定，不经 RPC 返回、不进缓存 — 代价：别的仓库对 Status 写了穷举 switch 的，升 utils 后编译报缺分支；任务 10–17 升版本前先 grep 各仓库的 switch。
85. FleetAuthenticationToken 的会话字段 transient，序列化读回后 txnSession() 为空；toString 沿用父类（不打印会话） — 会话里有令牌原文，不能跟着 SecurityContext 序列化进会话存储或日志 — 代价：无（资源服务器无状态，不序列化认证结果）。
86. UserContextDecisions.recordProvider 改用共用的 loggedTxn（行为不变） — 资源服务器的两种日志也要同样过滤 txn — 代价：任务 7 的变异 D1 的匹配文本已不存在（不再需要重跑）。
87. 简报之外加的测试 17 个：FleetJwtAuthenticationConverterTxnTest 8 个（入站头验不了签 strict 503、重复或空白的头按 malformed、取上下文失败的 ERROR 写 txn 不写令牌、不是申请方不开会话也不看头、off 下 resolve 暂不可用不记判定、没有验证器、验证器意外异常按 keys_unavailable、没有令牌服务客户端）；FleetSecurityContextFilterTest 2 个（不可用的结果什么都不绑、请求出错也解除绑定）；FleetResourceServerTxnWiringTest 6 个（没有模式时缺省来源是 resolve、有模式时凭令牌取、服务的同名来源替换缺省的、转换器用接好的会话工厂、缓存带上核对器、转换器用接好的模式）；FleetResourceServerDubboReferenceTest 1 个（签名业务上下文的 Dubbo 引用也建出来） — 代价：无。
88. 空白头的 malformed 判断保留（变异 T9 在有验证器时是等价变异：验证器本身也按 malformed 拒空白） — 没有验证器时它让空白头回 403 而不是 503，调用方的错不记成本服务的故障；新用例 withoutAVerifierInboundHeadersCannotBeVerified 抓得到 — 代价：无。

### 任务 9

89. 改模板前从 Nacos 读回核对（取舍 18）：策略只差 rpc.trust-domain（只有模板有）与 http.mode（Nacos strict、模板 off），rpc.mode 两边都是 strict，两边都没有 user-context；user-spring.yaml 只差 4 个私有占位键，Nacos 还没有 tts 一节与 permit-paths — 模板改成目标形态，Nacos 在任务 18 发布 — 代价：无。
90. Step 2、4 的 `python3 -m pytest ops/github-dev/tests -q` 改用 `python3 -m unittest discover -s ops/github-dev/tests`（同任务 2：本机 python 3.15.2 没装 pytest，测试是 unittest 写的） — 代价：无。
91. 工作树里 verify_configuration.py 的 ROOT（parents[4]）指向任务临时目录（那里只有 utils），在工作树里把 ROOT 改成个人 GitHub 目录跑 check()；合入 main 后在主检出按原命令再跑一次 — 代价：无。
92. 本地灰度的 RPC 来源表 LOCAL_CANARY_RPC_SOURCES["user"] 要加 UserContextRpcService 一行 [ai, ai-agent, ai-memory, mcp, message, rag, report]，计划漏了；放到任务 12 与 user 的 application-dev.yml 的 rpc-sources 一起改 — verify_configuration 第 77 行要求两者相等，先改一边就报错 — 代价：任务 12 要另提一个只改 ops 的 utils 提交（不发版）。
93. 登记表里每个服务的范围必须与按策略表推出的范围完全相等（多给 fleet.rpc 也算错） — 最小权限，设计稿要求“实施时逐个核对” — 代价：以后 fleet.context 的服务改调 fleet.rpc 接口时要同时改登记表（核对会提示）。
94. user 的 permit-paths 必须正好是缺省四项加 /internal/tts/**（逗号写法也认），缺省四项在测试里从 FleetOAuth2Properties.java 读 — 取舍 21：Spring Boot 绑定列表整体替换，漏写缺省项会让健康检查等路径要访问令牌 — 代价：缺省值以后改了要同步模板（测试会提示）。
95. 两份模板的“用途”行与 catalog.json 的描述同步改；Nacos 里的描述在任务 18 发布时由 maintain_nacos_catalog.py 同步 — 代价：无。
96. 路由 user-tts 按块写法逐行加注释（计划是一行写法），user-context.mode 的 off 加引号 — Nacos 注释规范要求每个键都有注释；yaml_json 按 YAML 1.1 解析，不加引号的 off 会读成 false — 代价：无。
97. 简报之外多做的检查与测试：rpc.mode 的取值校验；退役键表加 fleet.security.rpc.trust-domain，退役键测试改为查全部分组；登记表核对与策略表行序无关（变异 M12 发现） — 代价：无。
98. 文档在简报所列之外另改：AUTH_SPEC 的定位、服务间调用表加两行、禁止事项加“事务令牌只在本请求的内存里”、测试一节加两个夹具；RPC_API_CODING_SPEC 把“怎么标、提供方怎么取用户”单列成「要求用户上下文的接口」一节；README 认证段落 — 不让旧段落与新机制矛盾，单列一节便于别处引用 — 代价：无。
99. AUTH_SPEC 的已知边界只写设计已定的四项（5 分钟内可重放、每张令牌调一次 Transit、单节点 OpenBao 不可达时签不出新令牌、钥每周加一版），不写“OpenBao 不可达时已签出的令牌还能不能验”：取决于任务 10 里 user 发布公钥集合时有没有缓存 — 代价：任务 10 之后要回来补一句。
100. `./gradlew clean build` 的测试任务全部 FROM-CACHE（本任务没改 Java，测试输入与任务 8 验过的那次相同）；完成记录用 --rerun 实跑这次提交的 :test、:tlsTest 与 fleet-identity 的两套 — 代价：无。
101. 第一次 `./gradlew :fleet-identity:publish :publish` 只发进了本机 Maven Local：本机没有 ~/.gradle/gradle.properties，没有 privateMavenUrl 就不建远程发布任务（只有 …ToMavenLocalRepository，5 秒）；照第一期做法把 ~/.config/kellen-github/maven-release.env 的三项以 ORG_GRADLE_PROJECT_* 只注入 Gradle 子进程重发，日志落盘前遮掉地址 — 代价：无（Maven Local 多一份同一构建的副本）。

### 任务 10

102. TtsConfiguration 与 TxnJwksController 的生效条件用自定义 OnServiceIdentity（SecurityStartupModes.anyNotOff()，与 FleetWorkloadIdentityAutoConfiguration 相同），不用 @ConditionalOnBean(WorkloadIdentitySource) — 应用自己的配置先于自动配置处理，那时身份来源还没登记；启动模式都是 off 时没有 IdentityProperties 与身份来源，user 必须照常启动 — 代价：都是 off 时 /internal/tts/** 回 404、没有本地 txnJwkSource；用户上下文模式不是 off 时要求 RPC 与 HTTP 都 strict，不受影响。
103. TxnSigningKeys 另加 (transit, properties, clock, MeterRegistry) 构造，简报的三参构造把仪表注册到 Metrics.globalRegistry（同 OpenBaoTransit.login 的约定） — 测试要用独立的注册表核对仪表 — 代价：无。
104. 阶段算法里的 c(v+1) 取 Transit 版本表里 v 的下一个现有版本；读钥缓存在时钟回拨时也重读；active()、published() 整体同步，启用版本变化只记一行 INFO、仪表只变一次 — Transit 可裁掉旧版本，版本号可能不连续；并发时按时刻先后记录，避免边界上来回记日志 — 代价：两个方法串行（只读缓存与建几把 JWK，开销可忽略）。
105. 读不到 Transit 时不沿用旧的读钥结果：公钥集合端点回 503（控制器自己的 @ExceptionHandler，WARN 只写起因类名，连接错误的消息可能带地址）；本地 txnJwkSource 把 TransitUnavailableException 包成 KeySourceException，验证方按 keys_unavailable 处理 — OpenBao 不可达时本来就签不出新令牌（设计“已知边界”），沿用旧结果只帮到在途的令牌，却让旧版本的移除依赖过期快照 — 代价：OpenBao 不可达超过 60 秒后，user 自己作为提供方验签也失败（strict 下 message 调 UserRpcService 回技术故障）；各服务缓存的公钥集合（5 分钟）照常验签。AUTH_SPEC 已知边界补一句，随任务 12 的 utils 运维提交一起改。
106. TransitJwsSigner 的 kid 用一次精确匹配 <钥名>\.v([1-9][0-9]{0,8})（与 TxnTokens.keyId 写法一致）；Nimbus 的 JWSObject#sign 把签名器抛的运行时异常都包成 JOSEException（起因保留），所以 Transit 不可用经 sign 调用时是带起因的 JOSEException — 变异 M11 因这层包装漏网，测试改为直接调 sign 并核对没请求 Transit — 代价：任务 11 的令牌端点要按起因判 TransitUnavailableException 才回 503。
107. user 的 build.gradle 加 fleetIdentityVersion = '1.0.3' 与 fleet-identity 测试夹具（FakeTransit、MutableClock、TestPki、FakeIdentitySource），写法同 gateway — 代价：以后升 utils 要一起改这个版本。
108. 简报之外加的测试 7 个：TxnSigningKeysTest 2 个（启用版本是仪表、版本变化只记一行 INFO）、TransitJwsSignerTest 2 个（kid 不是本钥的版本就拒绝且不请求 Transit、只支持 ES256）、TxnJwksControllerTest 1 个（读不到 Transit 回 503）、TtsConfigurationTest 2 个（都是 off 时什么都不建；开启时有签名钥、签名器、端点、验证器，本地公钥来源读不到 Transit 报 KeySourceException） — 代价：无。

### 任务 11

109. SubjectTokenValidator 只配签发方时用 SupplierJwtDecoder 包 NimbusJwtDecoder.withIssuerLocation（第一次用到才发现，失败不缓存、下次再试），配了 jwk-set-uri 才直接用 — user 的资源服务器只配 issuer-uri（取舍 22 要求与它同源），Spring Boot 资源服务器也是这样延迟发现；withIssuerLocation().build() 会当场联网 — 错了的代价：第一次换令牌多一次发现请求
110. 主体令牌只收 RS256，校验器 = JwtValidators.createDefaultWithIssuer + FleetIssuedAtValidator，受众在解码后按申请方登记核（令牌受众至少一个在登记里），user_id 必须是非空字符串 — 与 user 资源服务器同一套规则，只把受众换成登记表 — 错了的代价：无（规则与资源服务器一致）
111. BadJwtException → 400 bad_subject_token；其余 JwtException 与 JwtDecoderInitializationException（签发方元数据或公钥集合取不到）→ 503，计 unavailable/issuer_unavailable — 同 Spring Security 资源服务器的分法（BadJwt=无效令牌，其余=服务故障）；Keycloak 故障不该当成用户被拒 — 错了的代价：Keycloak 故障时申请方看到 503 而不是 400，按暂不可用处理
112. 取舍 6 之外补的原因码：invalid_client 的 missing_client_id、unregistered_client、no_client_certificate、client_mismatch；invalid_request 的 missing_<参数名>、bad_requested_token_type、bad_request_details、bad_request_context、duplicate_parameter、parameters_in_query；unsupported_grant_type 的 grant_type_not_supported；invalid_target 的 audience_not_trust_domain；invalid_scope 的 missing_scope、unknown_scope、scope_not_registered；503 只在计数器里记 transit_unavailable、issuer_unavailable。subject_token_type 不是访问令牌的（含 id_token）都记 subject_type_not_allowed；sub 不符在 resolve 返回 OK 之后才核，所以租户也不可访问时记 tenant_denied — 每个错误都要 ASCII 原因码（errorBodiesFollowRfc6749 要求只有 error 与 error_description），申请方日志靠它定位 — 错了的代价：只是原因码文字，申请方只按 400/401/其他分流
113. RFC 6749 第 3.2 节：参数重复 → 400 invalid_request/duplicate_parameter；带查询串 → 400 invalid_request/parameters_in_query；没有值的参数按没给处理；这两项排在调用方认证之前 — Keycloak 与 Spring Authorization Server 都拒绝重复参数（SAS 对重复的 client_id 也回 invalid_request），二者都只读表单、不读查询串；拒绝比忽略严，但不让令牌进 URL 与访问日志；Spring 的 @RequestParam 会把重复值用逗号拼起来，必须自己读参数表 — 错了的代价：把参数放在查询串的申请方拿到 400（utils 客户端只发表单）
114. 范围按单个空格拆、丢空段、去重，只认 fleet.rpc 与 fleet.context；签发规范化后的范围，与请求原文不同时才在响应带 scope（RFC 6749 第 5.1 节）；登记核对用 TxnTokens.satisfies（fleet.rpc 包含 fleet.context），排在 resolve 之后（Global Constraints 的处理顺序） — 草案要求 scope 必填、空格分隔 — 错了的代价：无
115. fleet.tts.tokens 在端点里计、每个响应一次（任务说明的 Produces 写在 TxnTokenIssuer 里），requester 只取认证过的 client_id、没认证过记 unknown，签发成功的 reason 记 "-"（同 utils UserContextDecisions 的 NONE） — 拒绝都在端点里判，只有端点看得到每种结果；没认证的 client_id 不当标签值 — 错了的代价：无（指标名与标签不变）
116. request_context 可不给（草案第 11.1 节可选），给了必须是 JSON 对象，req_ip 与 transport 是至多 64 个字符的可打印 ASCII 字符串，否则 bad_request_context；rctx.authn 由端点定为 keycloak，不取申请方给的；request_details 的 tenant_id 没给或为 null 用缺省租户，不是非空字符串就 bad_request_details — 取舍 20 定了 authn 固定、req_ip 只作记录；值进签名的令牌，限长限字符 — 错了的代价：申请方带异常值时拿到 400
117. TokenExchangeController 两个构造器：@Autowired 的那个用 Metrics.globalRegistry（同 TxnSigningKeys）、信任域取 fleet.security.trust-domain；TtsConfiguration 加 SubjectTokenValidator（取 OAuth2ResourceServerProperties 的 issuer-uri、jwk-set-uri）与 TxnTokenIssuer 两个 bean，TtsConfigurationTest 加端点与这两个 bean 的有无断言（先红后绿） — 端点与公钥集合控制器同一个生效条件、同样靠组件扫描 — 错了的代价：无
118. build.gradle 加 testImplementation com:utils:${utilsVersion}:test-fixtures（FakeIssuer），写法同 mcp、message、report、ai-memory — 任务说明点名用 FakeIssuer，user 原来没有这个依赖 — 错了的代价：无（只进测试类路径）
119. resolve 抛的运行时异常（如数据库不可用）不在端点里接，照常交给 GlobalExceptionHandler 回 500；resolve 返回 TXN_TOKEN_REJECTED（它不会返回）抛 IllegalStateException — 申请方把 200/400/401 以外都当暂不可用，结果相同；不把程序缺陷吞成 503 — 错了的代价：这类 500 不带 no-store（不含令牌）、不进 fleet.tts.tokens
120. 测试比任务说明多（端点 32 个、校验器 7 个、路由 2 个）；主用例请求租户 t2（任务说明的例子是 t1），好与缺省租户的用例区分 — 多出的用例逐条钉住上面各条取舍 — 错了的代价：无
121. 变异检查 25 条，24 条变红；M21（rctx 的 authn 改成 putIfAbsent）是等价变异：签发时 rctx 是新建的 map，签发方法也没有 authn 参数，申请方给的 authn 由 theRequesterCannotChooseTheAuthenticationMethod 在端点一侧钉住 — 错了的代价：无

### 任务 12

122. 业务上下文的计算抽成新类 AuthSecurityContextResolver（auth/service，@Component），SecurityContextRpcServiceImpl 只委托；令牌端点 TokenExchangeController 改依赖它（原依赖 SecurityContextRpcService 接口，实际注入本地 @Primary 实现） — 简报说“把计算抽成可复用的方法”；旧接口 resolve 下一版删除（取舍 8），令牌端点、新接口与本地来源都不该依赖 Dubbo 实现或旧接口 — 错了的代价：无（旧接口 14 个、令牌端点 32 个用例照过）
123. 新增 SecurityContextSigner（auth/tts，TtsConfiguration 里的 bean，服务身份开启时才有）：签发时刻取到秒、寿命 5 分钟、kid 取当前签名钥，调 SignedContextCodec.encode；current() 与本地来源共用 — 简报只说 encode、寿命 5 分钟，两处都要签，抽出来不重复 — 错了的代价：无
124. UserContextRpcServiceImpl 标 @Primary、声明 current 幂等，签名器用 ObjectProvider 按需取 — 幂等是任务 8 的取舍要求；@Primary 同 SecurityContextRpcServiceImpl（utils 会自动生成同类型的 Dubbo 引用）；Dubbo 服务总会注册，签名器只在服务身份开启时有 — 错了的代价：无
125. 线程上没有事务令牌时抛 RpcException(FORBIDDEN_EXCEPTION, "User context rejected: no transaction token")；令牌没带 idp_sub 按 SUBJECT_MISMATCH 不签（失败关闭）；签不出来（读不到 Transit 等）照原样抛出、不转成状态 — 与 utils 提供方过滤器拒绝时同一个码、ASCII 消息，FORBIDDEN 在 utils 的失败分类里不重试；简报只写了 idp_sub 不等与 RpcException — 错了的代价：无（调用方把异常一律按暂不可用处理）
126. LocalSecurityContextSource 标 @Primary、用 utils 缺省来源的 bean 名 securityContextSource，所有模式都注册（off 也由它来）；签名器按需取 — 任务 7、8 定了转换器与提供方过滤器按这个名字取来源；off 时与原来的 utils 缺省（resolve 加本地 @Primary 实现）行为相同 — 错了的代价：无
127. 本地来源：灰度核验没通过的请求在任何模式下直接计算、不签、不进缓存（任务 6 第 91 行交给本任务）；计算失败一律包成 FleetSecurityContextUnavailableException（503），消息只带起因的类名；签不出来等技术故障 strict 按暂不可用，permissive 记 would_reject/context_unavailable 后退回不签名的缓存 — 与 utils 的 resolve 来源、TxnSecurityContextSource 一致；utils 的 resolve 来源消息带起因的消息，这里只带类名（同任务 6 第 85 行） — 错了的代价：无
128. permissive 退回时按 RpcCallerContext 有无，用 UserContextDecisions.recordProvider（rpc、provider、接口名、直接调用方、txn）或 recordResourceServer（http、resource-server、txn） — utils 的 recordHere 只在包内可见，这是同一口径的公开写法 — 错了的代价：无
129. getUserById 先判空参数（照旧回 null），再在线程上有用户上下文时核租户 — 简报写“先 guard.check”；空参数什么都读不到，不必记判定，顺序不影响能读到的数据 — 错了的代价：strict 下空租户参数回 null 而不是拒绝
130. 先红后绿时 6 个用例在实现前就通过：GetUserByIdTenantRuleTest 的放行路径 4 个（平台超管、同租户、没有用户上下文、空参数），ProviderUserContextBeforeAfterTest 的 getUserByIdFollowsTheCallersDataScopeOnceBound（刻画提供方过滤器绑上用户后现有数据权限的效果，user 这边不改）与 findResourcesByUserIdStillClearsItsOwnIgnore（修复的另一半，守原行为） — 它们守的是实现不能破坏的行为；对应的拒绝与记录用例都先红，findResourcesByUserIdKeepsTheOuterIgnore 与计算前后对比因现有缺陷先红 — 错了的代价：无
131. 简报之外加的测试：UserContextRpcServiceImplTest 2 个（令牌没带 idp_sub、签名失败是故障）；GetUserByIdTenantRuleTest 2 个（没有用户上下文不核、空参数照旧）；ProviderUserContextBeforeAfterTest 1 个（仍清自己的标记）；LocalSecurityContextSourceTest 9 个（简报没列这个类的测试）；DubboIdempotentDeclarationTest 1 个；TtsConfigurationTest 加签名器有无的断言；测试辅助 UserContextTestModes、ContextSigningFixture 放 test support — 逐条钉住上面的取舍 — 错了的代价：无
132. application-dev.yml 的本地灰度 rpc-sources 加 UserContextRpcService，调用方同 SecurityContextRpcService；utils 运维检查的 LOCAL_CANARY_RPC_SOURCES 读的是 user 主检出，等 user 合入主干后另做一个 utils 只改运维的提交（不发版），连同 AUTH_SPEC 的已知边界一句（任务 9、10 的取舍） — 检查要求两边完全相等 — 错了的代价：两次提交之间 utils 运维检查对 user 主检出报不一致
133. 变异检查 15 条，14 条变红；M4b（签发时刻不取到秒）是等价变异：JWT 的 iat、exp 按秒序列化，毫秒在序列化时舍去，exp 仍是取整后的签发时刻加 5 分钟 — 保留取整，同 TxnTokenIssuer 的写法 — 错了的代价：无
134. 交付后 c7dd489 的 CI 在 Compile 失败（找不到 com:utils:2.2.5）：user 的 CI 把 utils 检出固定在 2.2.4 的发布提交，任务 10 升依赖时计划只列了 build.gradle，CI、README、AGENTS 与 RPC_API_CODING_SPEC 都没跟上；补一笔：CI 固定到 utils 2.2.5 的发布提交 a1acfe7，README 的版本、认证一节与版本记录，AGENTS 的版本与职责，RPC 规范的接口说明与幂等清单；同批改动不再提版本（VERSIONING_SPEC“同一批改动后续补测试、补文档…不重复提升版本”） — 以往每次升 utils 都在同一笔改 CI 固定提交与这些文档；任务 13–17 各仓库升 utils 2.2.5 时同样先改 CI 固定提交与文档 — 代价：无
135. utils 运维提交的 AUTH_SPEC 另补一条“OpenBao 不可达时 user 自己的请求也签不出业务上下文（缓存里没到期的签名副本照用）：strict 回 503，permissive 退回不签名的本地计算”，任务 10 的取舍只要求补“超过 60 秒后验签失败”那一句 — 任务 12 的本地来源是新的失败面，已有那条只写了签令牌 — 代价：无

### 任务 13

136. AiRequestIdentityResolver 从认证结果的 txnSession() 取会话（没有按 unavailable()），不照任务简述从 TxnTokenBinding.current() 取 — 与用户取自同一个认证结果，FleetSecurityContextFilter 在请求线程上绑定的也是它；不依赖过滤器已在当前线程上绑定（异步分派、单元测试）— 代价：无
137. ai 调 ai-agent 的事务令牌由排在最前的 WebClient 过滤器在 boundedElastic 上取（会话经请求属性带进去），不照任务简述在 Flux.defer 里建请求之前取 — 先换到 boundedElastic 取令牌再建请求，请求就在那条线程上建，utils 的令牌交换在建请求时从安全上下文记当前用户，换线程后取不到（README 2.1.1 修过的同一问题）；排在最前使 strict 下取不到令牌时不选实例、不换访问令牌，也让 tokenIsAcquiredOffTheEventLoop 在去掉 subscribeOn 时失败 — 代价：无
138. 取事务令牌失败（拒绝或暂不可用）时照 utils 的 Dubbo 消费方过滤器：strict 计 fleet.user.context.decisions{link=http,side=consumer,service=-,result=rejected,reason=acquisition_failed}、报错、不调 ai-agent；permissive 计 would_reject、不带头照调（ai-agent 自己申请）；service 标签按 UserContextDecisions 的约定写 -（不在 Dubbo 调用里）；控制器把 TxnTokenDeniedException、TxnTokenUnavailableException 也提示为「[AI Agent 令牌获取失败] 请稍后重试」— 任务简述只写了 off 与会话不可用时不带头，没写取不到时怎么办；permissive 不能因取不到令牌让对话失败 — 代价：strict 下 user 的令牌服务不可用时 AI 对话失败（与调 rag 被拒一致）
139. AiAgentClient 构造多一个 UserContextModes（utils 总是注册这个 bean），现有测试构造时传 off；简述里的 MockWebServer 换成已有的本机回环替身 AgentStub 加回环 Keycloak（不加依赖，并用真实令牌交换守住“Authorization 为交换来的访问令牌”）；简述外另加用例：解析器取会话、不可用会话不带头、strict 与 permissive 下申请失败、控制器提示（AiDialogueControllerTxnTokenTest）— 代价：无
140. rag/RagRetrievalClient.java 不改 — 编排在 bindUser() 的范围里同步调它，绑定已在调用线程上；ragRetrievalOnAReactorThreadCarriesTheToken 用单线程的 parallel 调度器（parallel-txn）代替共享的 Schedulers.parallel()，以便在同一 worker 上核对本轮结束后不残留会话 — 代价：无
141. 照任务 12 的取舍，CI 固定的 utils 提交改到 a1acfe7（2.2.5），README、AGENTS 的 utils 版本同步；README 加 2.1.2 变更说明，并改“AI 可信身份与会话隔离”里“不含令牌”的说法 — 代价：无

### 任务 14

142. AgentRequestIdentity.current 从认证结果的 txnSession() 取会话（没有按 unavailable()），不照任务简述从 TxnTokenBinding.current() 取 — 同任务 13 裁定 1：与用户取自同一个认证结果，FleetSecurityContextFilter 在请求线程上绑定的也是它，不依赖过滤器已在当前线程上绑定（异步分派、单元测试）；currentTakesTheSessionFromTheAuthentication 守住（变异改成取线程绑定即失败）— 代价：无
143. 不给 AgentRequestIdentity 加两参数的便捷构造器，测试显式传 TxnTokenSession.unavailable() — 只为测试的代码不进生产 record — 代价：无
144. 简述的 browserRequestsAcquireTheirOwnToken 改名改写为 requestsWithoutTxnTokenAcquireTheirOwnToken — ai-agent 只收令牌交换得来的令牌（受众 github-ai-agent、azp github-ai），浏览器的 github-api 令牌直接 401（AgentTokenAuthenticationTest 已测）；不带头的请求出现在 ai 用户上下文模式 off、或 permissive 下 ai 申请失败照调时。req_wl=ai-agent 由 user 的令牌服务按 mTLS 对端定（client_id 须等于对端，user 的 TokenExchangeController 与 utils 的 HttpTxnTokenServiceClient 已测），本用例核 ai-agent 能决定的：只申请一次、用本请求的访问令牌与租户、线上带的就是申请到的那张；替身签 req_wl=ai-agent 只为还原场景 — 代价：无
145. DubboMemoryAgentClientTxnTest 用真实的 utils 消费方过滤器（DubboContextPropagationFilter、TxnTokenConsumerFilter）按 Dubbo 消费方顺序包住记录用的提供方，策略经 DubboIdentityBridge 装在测试 ApplicationModel 上，每次调用后像 Dubbo 3.3.7 的 ConsumerContextFilter 一样清客户端附件（已核字节码）；业务上下文用替身（按缓存命中）加 SecurityContextRpcService 桩（资源服务器要求有提供方），令牌服务用替身；不起真实 injvm Dubbo、不用真实 TxnSecurityContextSource（utils 已覆盖）— 适配器只负责绑定，过滤器链的装配与注入在 utils 测过 — 代价：真实 Dubbo 链里过滤器装配与这里不同的话本测试发现不了，任务 18 联调覆盖
146. AgentTokenAuthenticationTest 的 Probe 改记 TenantContextHolder.getTenantId()（原记手写的客户端附件），DubboReferenceStartupTest 改用三参数构造器 — 适配器不再写客户端附件，原观测点没了，租户仍由同一用例核对 — 代价：无
147. 照任务 12、13 的取舍，CI 固定的 utils 提交改到 a1acfe7（2.2.5）；README 加 0.6.1 说明，并改写“终端身份与 Memory 租户”里“绑定 canonical tenantId attachment”的说法；AgentRequestIdentity 注释补会话说明与 @param；AGENTS.md 不写 utils 版本号，不改 — 代价：无

### 任务 15

148. 召回的调用方与验过的用户由传输层适配器组装成 MemoryCallContext(initiator, directCaller, verifiedUserId, verifiedTenantId) 交给服务，服务签名改为 retrieve(request, call) — 服务不读线程上下文、与传输无关，RPC 取 TxnTokenContext/RpcCallerContext，HTTP 取 HttpCallerIdentity；因此 MemoryRetrievalTenantEvaluationTest 跟着改签名并补 UserContextGuard Bean — 错了的代价：多一个值对象，日后加别的召回入口要自己组装
149. HTTP 入口 POST /api/ai-memory/retrievals（网关可达）同样不读请求体 caller，直接调用方取 HTTP mTLS 对端身份、发起方同直接调用方；HTTP 侧不做用户与租户一致性核对 — 计划把核对限定在有事务令牌的链路，HTTP 没有令牌 — 错了的代价：HTTP 模式 off 时两列为空（之前记的是请求体自报值）；HTTP 召回的用户与租户一致性留待以后（推迟观察）
150. 路径不是恰好一段的对端身份（permissive 下身份过滤器会照常放行并绑定）记完整 SPIFFE ID，不抛错；列宽沿用 64，不加宽 — 本集群 CA 只签单段服务路径，strict 下身份过滤器先拒 — 错了的代价：permissive 下完整 ID 超过 64 字符的身份，召回因写审计超长而失败
151. 只有 assertCanRetrieve 去掉 caller 必填；候选、短期记忆、治理、向量重建照旧取并要求请求体 caller — 这几类接口不在本期策略表的 user-context 范围内，计划也没要求 — 错了的代价：这几类审计的 caller 仍是自报值
152. 一致性核对放在 assertCanRetrieve 的空请求检查之后、输入校验之前，只在有验过的用户时做：user 用精确相等，tenant 用 Objects.equals；请求不带 userId/tenantId 也算不一致 — strict 在任何读写之前拒绝；分阶段上线时 permissive 的“本该拒绝”指标会先暴露不带用户的调用方 — 错了的代价：strict 时漏传 userId 的调用方被拒
153. 加仅测试依赖 com.h2database:h2:2.4.240（与 user 相同），把 user 的 MigrationTables 与 ai-agent 的 UserContextTestModes 复制进 ai-memory 测试 — 前后对比要跑真实 Mapper、租户与数据权限插件和审计字段填充，又不连个人业务库 — 错了的代价：两份测试工具副本要各自维护
154. V7 同时改两张表 caller 列的注释（召回改记发起方，语义变了），direct_caller 用 varchar(64) COLLATE fleet_general_ci 与 caller 一致 — 已提交迁移不改，只新增 — 错了的代价：无
155. 前后对比测试里“审计字段之前为空、之后为真实用户”和“召回行前后相同”是 utils 提供方过滤器加 MyMetaObjectHandler、租户与数据权限插件的特征测试，桩阶段就该成立；RED 来自调用方两列与 caller 必填，敏感性用变异证明（event 预填 create_by、数据权限误作用到 ai_memory_long_fact、去掉用户核对、去掉非服务身份的兜底，四个都被抓住）；测试的数据权限与租户配置照 utils/ops 的 security-auth.yaml 逐项相同 — 错了的代价：无
156. PostgresqlSchemaLiveTest 期望迁移到 V7 并加 directCallerIsAddedWithoutDroppingAnyRow；用 run_pg_kc.sh 在测试库 fleet_pg_test_phase5_schema 跑过 8/8（fleet_pg_test_phase5 已不存在）— 错了的代价：无

### 任务 16

157. 任务跨 gateway 与 rag 两个仓库，各自短分支、各一笔提交、各跑一次 phase3-done（两行 complete，各带仓库名），BASE 分别取两仓的 origin/main（gateway 97f0701、rag 37ed4fe），task-start 打印的 BASE 是 kellen-workspace 的，不用 — 代价：无
158. 网关测试把“每条路由”落实为四个路径（含 actuator 与没有路由的路径，过滤器在路由匹配前、对所有 WebFlux 请求生效）× 流量治理开关开与关 × 有无灰度授权，三种大小写都删、别的业务头值原样 — 删除必须与开关、授权无关 — 代价：无
159. 网关 CI 固定的 utils 提交从 fbe4f86 改到 a1acfe7（utils 2.2.5），否则 CI 的 Maven Local 里没有 fleet-identity 1.0.3；已核对两提交间 fleet-observability 都是 0.1.5、隐私扩展 agent-extension 无改动（0.1.3）— 代价：无
160. rag 用例在改动前就通过（检索请求没有租户字段，引擎客户端一直取 TenantContextHolder），按简报作守护测试；走 RPC 入口、真实检索服务与真实引擎客户端，引擎用本机回环替身，出站令牌用 FleetOAuth2Clients 替身（令牌流程另有 RagEngineClientAuthTest）；再加“换成 t2 就发 t2、标为 t1 的命中整体拒收”和“请求体不带租户”两条断言；敏感性用变异证明（requireTenant 写死 t1 → 用例失败）— 代价：无
161. rag 只升 utils 2.2.5、版本 1.6.1，生产代码不动；README 版本段、AGENTS.md、CI 固定提交同步 — 代价：无
162. rag 推送后 CI 红（58191b5，测试编译找不到 com:fleet-identity:1.0.2）。原因：build.gradle 写死测试夹具 com:fleet-identity:1.0.2，依赖管理插件让它压过 utils 2.2.5 带进来的 1.0.3（dependencyInsight：1.0.3 -> 1.0.2 selected by rule），本机私服有旧包，所以本机构建通过、测试其实跑在旧的 fleet-identity 上；CI 的 Maven Local 只有按 a1acfe7 构建的 1.0.3。简报只写了 utils 2.2.5，漏了这条写死的测试依赖 — 修法照 user：加 fleetIdentityVersion = '1.0.3'，测试编译、测试运行、运行时三条类路径都解析到 1.0.3，任何配置里不再有 1.0.2；版本仍为 1.6.1（1.6.1 的 CI 没过、镜像没发，同批不再顺延）；已查其余服务的 build.gradle，只有 rag 写死了 fleet-identity — 代价：无

### 任务 17

163. fleet_https.py 不在简报的 Files 里，加了 user_context_mode()、dev_env()、actuator_text() — 三个工具都要按模式取 Actuator、读 dev.env 与用户上下文模式，放共用模块而不各抄一份；mode() 与 user_context_mode() 共用同一次 Nacos 读取 — 代价：多一个要保持兼容的共用接口；改前已备份 fleet_https.py.before-phase3-20261208
164. chain-verify 的行名按模式取状态码：简报只写了 strict 下的 tts-via-gateway-403；照第二期 direct-without-certificate-<状态码> 的写法，permissive、off 时行名是 tts-via-gateway-401（user 的 HTTP 策略只记 would_reject，接着令牌端点按缺 client_id 回 401 invalid_client）。另核 user 的 fleet_http_identity_decisions_total{side=server,route=user-tts} 增量（strict rejected/caller_not_allowed、permissive would_reject/caller_not_allowed、off 无），证明 403 来自 user-tts 的调用方名单而不是别处；行清单由 row_list() 给出，全部通过时核对实际打印的行与清单一致，--help 打印三种模式的清单（strict、permissive 39 行，off 38 行） — 代价：permissive、off 下行名与简报字面不同；任务 18 按模式读行
165. identity_negative 的访问令牌——简报写“按 run_chain_verify.py 的做法从本机会话记录取得”，会话记录里只有口令、没有令牌；各客户端关着直连授权，Keycloak 配置不改。做法：probe_password() 取 admin 口令（只在内存里），标准库以 github-gateway 走授权码加 PKCE（回调跳转不跟随，授权码直接换令牌），再以 github-ai 做 RFC 8693 令牌交换得到受众 github-ai-agent 的令牌（与 ai 调 ai-agent 相同）；两个客户端密钥取自 dev.env，只在内存里；结束时用刷新令牌注销这次会话 — 代价：工具替网关与 ai 的客户端各走一次授权；每跑一次 Keycloak 记一次 admin 登录；若网关令牌的受众不含 github-ai，交换会失败（只报错误码），要另找取令牌的路
166. identity_negative --phase3 的用例细节——目标 ai-agent GET /api/agents/model（只读、不调模型；路由 ai-agent-api 的调用方含 dev-tools）；测试令牌照 bao_transit 以 user-tts 登录后经 Transit 签，用 user 公钥集合里最新的版本，寿命 300 秒；伪造签名用本机一次性 P-256 私钥签、kid 照填真钥的（bad_signature）；租户取 user 库 auth_user.tenant_id（nas_pg.py 只读），各请求都带这个 X-Tenant-Id，租户不一致那张把令牌里的租户换掉；另加两个对照（不带 Txn-Token：200、没有判定；有效的 Txn-Token：200、allowed/allowed +1），四个反向用例 strict 期望 403 加 rejected/<原因> +1，permissive 期望 200 加 would_reject/<原因> +1；用户上下文模式或 HTTP 模式 off 时退出码 2 — 代价：用真钥在令牌服务之外签了几张有效形状的测试令牌（只在本次进程里、不打印、300 秒过期）；若 admin 的 auth_user.tenant_id 不是它能用的租户，有效令牌那个对照的业务上下文会取不到、状态码不是 200，但判定增量仍能说明入站核对是否通过
167. txn_leak_scan 的日志来源——计划写“与 fleet_metrics.py 相同”，但它读的是指标、不是日志；IDEA 里运行的服务日志只在 Debug 控制台。改为 --log <文件或目录>，任务 18 先把各服务控制台导出到临时文件（0600）再扫，扫完即删 — 代价：日志若另有一份（如 ES）不在扫的范围里
168. txn_leak_scan 的 Redis 用标准库写的最小 RESP2 客户端（本机没有 redis-cli 与 redis-py），只发 AUTH、SELECT、SCAN、TYPE、GET、HSCAN、SSCAN、ZSCAN、LLEN、LRANGE、XRANGE，只扫 dev.env 指定的那个库；非常见类型只计数不读 — 代价：别的库不扫；压缩过的值里若藏着令牌看不出来

### 任务 18

169. 第 1 步的 9 个服务 clean build——message、mcp、report 在升级工作树（任务临时工作区/phase3-user-context/<仓库>，分支 codex/phase3-utils-2.2.5）里构建；user、ai、ai-agent、ai-memory、gateway、rag 本步不改，在 origin/main 的临时分离工作树里构建、构建完即删（构建前主检出 HEAD 均等于 origin/main），不在主检出里 clean — 主检出是 IDEA 组合构建正在用的目录，clean 会清掉它的产物 — 代价：构建的是远端 main 的同一提交而不是主检出目录本身；结果见 task-18-build-<仓库>.log（9 个 rc=0，测试 0 失败，check-secrets 都通过）
170. rag 不在本步升级之列——简报把 rag 与 message、mcp、report 并列要改 build.gradle，但 rag 的 origin/main 已是 1.6.1、utils 2.2.5、CI 固定 a1acfe7（之前的任务已改），只核对不再改；其余六仓 CI 也都固定 a1acfe7 — 代价：无
171. Nacos 备份照 nacos/README 发布步骤 1–3 做全量：两组共 21 个 dataId 的远端原文与接口快照（不止简报点名的 FLEET_SECURITY 与 user-spring.yaml）存 ~/.config/kellen-github/nacos-backups/20261208T034651Z-phase3-before-off（目录 0700、文件 0600），保值渲染出候选（DEFAULT_GROUP 对 ai-agent-spring.yaml、rag-spring.yaml 保值）后逐项解析比对：只有计划内两项——策略表新增 user-context（mode off）、http.routes.user-tts、UserContextRpcService 行与 UserRpcService、MemoryRetrievalRpcService、RagRetrievalRpcService 三处 user-context: required；user-spring.yaml 新增 fleet.security（oauth2 放行路径与 tts 登记表）；无删除、无改值，新增部分与 Git 模板逐字相同，其余 19 个 dataId 原文相同 — 发布脚本按整组目录工作，全量备份才能整组回退 — 代价：多备份了 19 个不变的 dataId
172. 描述同步（nacos/README 发布步骤 5）简报没写，照 README 做——catalog.json 在 a1acfe7 改过这两项的说明；maintain_nacos_catalog.py 要求平铺的、恰好含 catalog 全部 21 项的候选目录，所以把两组候选复制合并到备份目录下的 candidate-all（0700/0600）再预演、--apply — 代价：无（只改描述）
173. 第 3–5 步的切档照第一期先例（7011a51、0367489）与模板注释「上线时逐档改，模板与这里一起改」：每档先改 utils 的 FLEET_SECURITY 模板与 tests/test_configuration.py 的钉住值，跑 ops 测试与 verify_configuration，ops 提交推送 utils main，再按 README 备份、保值渲染、比对只差这一处、CAS 发布并读回 — 简报只写“改 Nacos”，但发布流程从 Git 模板渲染，只改 Nacos 会让模板与线上不一致、下次发布被改回 — 代价：utils main 多三个 ops 提交（各触发一次 CI）
174. chain-verify.py 的 tts-direct-401、tts-jwks-public（任务 17 加的两行）直连 user 时没带灰度授权；本机 user 只注册为灰度泳道且 require-grant=true，被 ReqInterceptor 回空体 403——给 direct() 加 grant 参数、这两行传 grant=True（同 send，KW_PROBE_NO_GRANT=1 时不带），改前备份 chain-verify.py.before-tts-canary-20261208 — 工具缺陷不是服务缺陷：手工带授权探测时公钥集合 200、令牌端点 401 invalid_client，与设计相同 — 代价：无（只改私有验证工具）
175. identity_negative.py --phase3 的两处直连（user 公钥集合、ai-agent 的 /api/agents/model）同样没带灰度授权，第 4 步会因 403 不成立——加 with_grant()，两处带发给目标服务的授权（KW_PROBE_NO_GRANT=1 时不带），改前备份 identity_negative.py.before-tts-canary-20261208；公钥集合那处已探测通过（版本 [1]），ai-agent 那处要切档后整体跑 — 代价：无（只改私有验证工具）
176. 维护者 12-08 13:32 后（新加坡时间）选「按实例自身泳道取」——utils 新增 InstanceCanaryLane（灰度开启且配了 traffic.governance.canary.http-tag 的实例在该泳道里，snapshot() 签发给自己、本泳道、30 秒到期的授权，稳定实例为 null），RemoteTxnJwkSetSource 改在 CanaryContext.callWith(本实例泳道快照, …) 里取：稳定实例照旧取稳定 user，泳道实例取 user-canary-<标签>、选不到不回落、仍不看请求的灰度；签不出授权按 failure 计。主流依据：设计稿第 439 行「按灰度选实例，选不到不回落」；Istio VirtualService HTTPMatchRequest.sourceLabels（按调用方工作负载的标签选路由）。计划取舍 9 的理由（公钥缓存不随触发它的请求）保留；Review Focus 2 的 jwksFetchIgnoresTheRequestCanary 原样保留（稳定实例）。提交 2f8d0bf（分支 codex/phase3-jwks-instance-lane 快进合入 utils main 并推送）；本机经组合构建重启生效；2.2.6 发布与各服务升版放到任务 18 末尾一次做、发布前另问 — 代价：utils 公开 API 变化（RemoteTxnJwkSetSource 构造器、TxnJwkSources.remote 各多一个参数），仓库内无其他调用方，服务仓库只有 user 的一处测试注释提到 TxnJwkSources#remote；若错：泳道实例取公钥依赖本泳道的 user 实例，它宕掉时本泳道各服务验令牌一起失败（与申请令牌是同一依赖，不新增故障面）
177. 维护者 12-08 14:15 前（新加坡时间）选「关掉 Dubbo 简单采样」修第 3 步查到的日志泄漏——utils 新增 Dubbo ScopeModelInitializer 扩展 DubboProfilerInitializer（META-INF/dubbo 里注册为 kellenProfilerOff），FrameworkModel 初始化时调 ProfilerSwitch.disableSimpleProfiler()，不设开关；维护者另定重启后删掉 message 那份带过期令牌的旧运行日志。主流依据：Dubbo 官方把简单采样做成可关的运维开关（QoS 命令 disableSimpleProfiler，文档「请求耗时采样」）；3.3.7 源码里整段打印附件的只有 InvocationUtil 与 ProfilerServerFilter 两处，都以这个开关为前提；设计稿第 523、733 行要求事务令牌不进日志。gateway 不用 Dubbo，这次不重启 — 代价：没有 Dubbo 自带的快超时 WARN，慢调用改看链路与指标；若错：将来 Dubbo 新增不受这个开关管的整段打印附件的地方，令牌仍可能进日志（泄漏扫描会再查到）
178. 第 3 步“ai-memory 新写入的检索记录”一项没有数据可核——ai-memory 检索只由 ai-agent 的患者分析流式接口触发（要调大模型），全链路 39 行里没有这一行；库里 6 行都是 11-10 ai 写的，之后没有新增。不在任务 18 里新写调大模型的探针：设计稿验收第 7、8 条已有自动测试覆盖（ai-memory MemoryRetrievalCallerAuditTest 的 auditRecordsTheInitiatorAndTheDirectCaller、requestUserOrTenantDifferentFromTheTokenIsRejected、withoutATokenTheInitiatorIsTheDirectCaller，MemoryAuditFieldsBeforeAfterTest，PostgresqlSchemaLiveTest.directCallerIsAddedWithoutDroppingAnyRow；ai-agent DubboMemoryAgentClientTxnTest 的 memoryRetrievalReusesTheTokenFromAi、requestsWithoutTxnTokenAcquireTheirOwnToken）；dev 实测留到下次实际跑患者分析时做（看 ai-memory 的判定计数，以及新记录的 create_by、caller、direct_caller） — 代价：若 ai-agent 在响应式流里给 ai-memory 带令牌、或 ai-memory 的审计在真实环境有问题，strict 下要等第一次患者分析才会暴露（permissive 下只记 would_reject）
179. 第 5 步只删 Nacos 策略表里旧接口那一行；user 的 application-dev.yml 灰度 rpc-sources 里旧接口那一项、verify_configuration.py 的 LOCAL_CANARY_RPC_SOURCES 照留，跟旧接口代码一起在 2.2.6 之后的发版删 — 计划第 5 步只要求删策略表并读回；这两处只决定本机灰度 user 收哪些授权，接口不可达时不起作用，回滚到 off 时还要用；删它们还得改 user 仓库并重启 user — 代价：本机配置里多一项用不上的灰度登记，直到删代码那次发版
180. “代码里删除旧接口，放到下一次发版”按 2.2.6 之后的发版理解，2.2.6 不删 — 2.2.6 是第三期上线中的修复版（JWKS 按实例泳道取、关 Dubbo 简单采样）；删代码要连带拿掉 off 回滚路径（ResolveSecurityContextSource、FleetSecurityContextDubboAutoConfiguration、user 的实现与一批测试），超出任务 18；文档写成“2.2.6 之后的发版” — 代价：旧接口代码多留一个版本；策略表不登记，远程不可达
181. RPC_API_CODING_SPEC 里“没标的接口、off 模式下用 resolve 取业务上下文”改成“没标的接口拿不到用户上下文，要按用户办事就标 user-context: required；resolve 只供 off 下资源服务器认证，远程调用被拒” — 策略表删掉这一行后原说法对远程调用不成立；9 个服务仓库的主代码里除 user 的实现外没有直接引用旧接口 — 代价：若有未入库的代码照旧说法远程调 resolve，会被 user 拒绝
182. 不给 verify_configuration 加“user-context.mode 为 off 时策略表必须有旧接口这一行”的门禁 — 计划没有这项；回滚按 AUTH_SPEC 是直接改 Nacos，模板门禁拦不住；文档已写明先加回 — 代价：有人回滚到 off 却忘了加回时，各资源服务器认证全部失败（远程 resolve 被拒），要等看到 503 才发现

### 终审与收尾

183. strict 下提供方技术故障与消费方申请失败都抛 FORBIDDEN、与真拒绝同码 — 计划第 710、887 行定的；调用方最终拿到通用 500，不会显示成无权限，区分靠判定计数的 reason，成立 — 代价：只看 Dubbo 状态码排障时分不出拒绝与故障
184. `_` 键读出只核用户 — 计划取舍 8 与 Review Focus 3 选定，成立 — 代价：有 Redis 写权限的人可换入同一用户另一租户的合法副本（Redis 写权限本身已是高权限）
185. fleet.rpc 令牌 5 分钟内可被经手的服务重放 — 设计稿列为已知边界，成立 — 代价：被攻破的中间服务 5 分钟内可按该用户调策略表允许的其他提供方
186. 策略表各行没配方法权限码 — 维护者 12-07 选定（取舍 13），成立 — 代价：授权只到接口一级
187. ai-memory 另三个 Dubbo 接口与写入类入口仍取请求体的 caller — 设计稿划在本期之外、策略表不登记，成立 — 代价：这些入口审计里的 caller 仍是自报值
188. Dubbo 提供方线程里再发起要求用户上下文的调用时没有会话可带 — 现有调用图没有这种链路、设计稿没要求，成立 — 代价：将来新增这种链路在 strict 下会失败，要先补传递
189. 定时任务、消息消费里调要求用户上下文的接口在 strict 下被拒 — AUTH_SPEC 已写明、当前没有这类调用，成立 — 代价：新增这类调用要改用不要求用户上下文的接口
190. 消费方发完请求不删附件、只靠关 Dubbo 简单采样防泄漏 — 维护者 12-08 选定、残余风险台账已记，成立 — 代价：将来别的会打印附件的日志或诊断仍可能带出令牌
191. 推送只降传输层时用户上下文模式保持原值 — 计划取舍 11，成立 — 代价：降级排障时模式要另改
192. 网关仍把 /internal/tts/** 转给 user、靠 user 的 HTTP 策略拒绝 — 第二期的路由设计，令牌端点还要 mTLS 调用方证书，成立 — 代价：user 的 HTTP 策略一旦回归，外部请求能到令牌端点门口
193. ai-memory 审计列 64 字符放不下完整 SPIFFE ID — 台账已记代价、strict 下到不了，成立 — 代价：将来走到时审计值被截断
194. 旧接口 resolve 的代码与本机灰度登记留到 2.2.6 之后再删 — 计划第 5 步只要求删策略行，成立 — 代价：死代码与 off 回滚通道多留一版
195. 推翻第 5 步“不给 verify_configuration 加门禁”的 Ruling — 终审指出 permissive 的技术故障退回同样要这一行，且发布从模板渲染、只改 Nacos 会被改回，原理由不成立；改为加门禁“模式不是 strict 时策略表必须有 SecurityContextRpcService 这一行”并改文档 — 代价：门禁只管模板，直接改 Nacos 绕得过
196. 告警改看令牌端点的 unavailable 计数，不改 fleet-identity 给读钥计时、也不预先注册序列 — 端点计数读钥、签名失败与签发方公钥取不到都计，故障持续、有请求时第二次失败起一直触发，够用；改 fleet-identity 要另发 1.0.4 — 代价：孤立的一次失败（序列第一次出现）不触发；user 自己的请求签本地上下文失败而别的服务没有请求时不触发
197. 策略模板只改了一行注释，Nacos 里的内容不另发布 — 只差注释、配置值相同，下次从模板发布时带上；不为一行注释动 Nacos — 代价：按原文比对模板与 Nacos 的检查会报这一行不同
198. Important 2 的告警规则（连同原有的 FleetTransitSignFailures）NAS Prometheus 上都还没加载（NAS 现有 7 条，模板 9 条）；部署要改 NAS 编排（监控 init 内嵌配置带 sha256 自校验），超出计划“不改 NAS 编排”，交维护者用选择对话框定
199. Important 4 第一项不按“先失败的测试”收口 — 行为本来就对，缺的是运行证据与真实传输下的回归保护，用 dev 实测加变异检查代替 RED→GREEN — 代价：变异只试了三种改坏法，别的改坏方式未必拦得住；日常链路不开 KW_CONTEXT_FIRST，仍走不到远程取上下文
200. Important 4 第二项（ai-agent → ai-memory 召回）要跑一次带患者的分析（会调大模型、写审计行），超出计划，交维护者用选择对话框定 — 代价：定之前 strict 下这一跳若被拒，表现是回答里悄悄少了记忆
201. 8 个服务各升一次补丁版本 — 各仓库 VERSIONING_SPEC 写明改“会改变制品行为的依赖版本”要升一次 version，上一轮 2.2.5 也都升了（user 升 2.2.4 那次没升是例外）— 代价：多 8 个没有功能变化的版本号。
202. gateway 不升版本、只把 CI 检出的 utils 挪到 266ada8 — 2.2.6 里 fleet-identity、fleet-observability、traffic-canary 与 agent-extension 都是 0 改动，网关制品不变；挪 CI 提交只为 9 个服务固定到同一个 utils 发布提交 — 代价：一个没有制品变化的提交。
203. README 里的历史记录行（“x.y.z 将 com:utils 升到 2.2.5”“utils 2.2.5 起”）不改，只改“固定为/依赖”这类当前值，并按各 README 已有格式补新版本记录（message、report、mcp 没有版本记录段，不补）— 代价：无。
204. init 的 command[4] 从 24838 字符变成 25395，不重新切块 — 单个参数上限 131072 字节，原切块也不是简单按行装箱（24000–33000 的上限都切不回原样）；保持 6 项、只改一项改动最小 — 代价：这一项比别的项大约 2%，以后若有工具按 2.5 万字符卡会报。
205. Important 4 第二项不按“先写失败的测试”收口 — 行为本来就对，缺的是运行证据，单元测试已有；合成患者召回不到长期记忆，两行审计留在库里作联调记录 — 代价：日常链路不开这个开关仍不覆盖这一跳；带开关每跑一次两表各多一行、多调一次大模型。
206. Task 18 第 7.1 步（跨过一次证书续期再核对 user 的签发）放到后台等 user 续期（20:00 起每 5 分钟查一次，21:40 截止），先做分支清理、裁定汇总与 Wiki 归档，续期后跑一次整链并比对 transit 签名计数，结果补记进账本与 Wiki — 续期要到晚上，会话不能空等，应用退出也会带走后台进程 — 代价：Wiki 多一次补记提交；后台等待若被打断，这一步按交接由下个会话重做。
207. 裁定清单不逐条贴进最终消息，改写成 kellen-workspace 的 docs/superpowers/reports/2026-12-08-phase3-user-context-tokens-rulings.md（全部 Ruling 行与推迟项原样摘出、按任务分组）并推送，最终消息给链接、只列推迟项与本轮新增的裁定 — 两百多条贴进对话难读，账本目录收尾后要删 — 代价：维护者要点开文件看全部裁定；报告进了版本库，以后改口径要另提交。


## 推迟的小问题（5 条）

1. user 的 TxnSigningKeys 读钥在同步块里、失败不短暂记住，OpenBao 黑洞时请求串行等连接超时（TxnSigningKeys.java:109、119、133-141）
2. Transit 客户端连接 5 秒加读 10 秒长于申请方 5 秒时限、连接池用缺省；SecurityUserCache.getSigned 未命中没有单飞，同一用户并发 N 个请求触发 2N 次签名
3. OpenBaoSession 换证后立刻吊销旧令牌并关旧客户端，在途签名失败不重试（OpenBaoSession.java:148-151）
4. TxnTokenProviderFilter:126、TxnTokenConsumerFilter:59 模式对象没注入时无声按 off，将来 bean 改名会退回第二期语义
5. ai-memory 的 HTTP 召回入口不比对请求体的用户、租户与 UserContextHolder（MemoryController.java:77、MemoryAuthorizationPolicy.java:71），审计行里仍是自报值
