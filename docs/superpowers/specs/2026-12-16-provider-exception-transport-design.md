# 提供方异常的出口整形（设计补充）

- 日期：2026-12-16（新加坡时间）
- 状态：维护者 2026-12-17 00:59 批准。补充 `docs/superpowers/specs/2026-12-15-service-resilience-design.md`；实施计划是 `docs/superpowers/plans/2026-12-16-service-resilience.md` 的 Task 11a。
- 已定：
  - 12-16 17:35 维护者在选择框里定了“本轮一并补上”：提供方异常传不出去、还把整条连接断掉的问题，这一轮修。
  - 12-17 00:59 维护者在选择框里选了“出口统一整形”，即下文方案 A。
  - 12-17 09:23 维护者在选择框里选了“加小过滤器记下 span 上下文”：整形处的日志靠 `ProviderTraceContextCapture` 带 trace_id（“放在哪”与“我定的”第 6 条）。
- 提交前核对（12-17）：对照 Dubbo 3.3.7 源码，“日志”一节补写受检异常和声明过的异常也记，“已知边界”第 3 条补上指标过滤器，新增第 9 至 11 条。方案、三种形状和测试不变。
- 实施后修订（12-17）：实施中发现服务端 span 由 OTel agent 的 Dubbo 过滤器（顺序 −1）开，在整形里面，Dubbo 自己的链路观测在 Micrometer 1.17.3 上不生效，原稿“记日志时带得上 trace_id”不成立；另加记下上下文的过滤器（“放在哪”），维护者 12-17 09:23 在选择框确认。全新审稿后：补整形与记日志自己出错的兜底（“三条路都管”），调用方在调用进来时取好（“日志”），承诺收窄到经过提供方过滤器链的异常；“已知边界”第 2、5、8、11 条改正，新增第 12 至 15 条；“我定的”第 1 条的理由改正，新增第 6 条。三种形状不变。
- 合入前修订（12-17）：全新审稿者对照 Dubbo 3.3.7、Spring Boot 4.1.3 和 utils `3096526` 核对，改正几处与代码不符的说法：哪些 `RpcException` 记日志（“日志”）、Dubbo 自动信任的范围（“已知边界”第 4 条）、不叠加的理由（“我定的”第 1 条）、浏览器看到的文案、`ClassCastException` 在白名单里、Boot 的属性名。方案、三种形状和代码不变。

## 结论

在 utils 的提供方出口加一层统一整形，替换 Dubbo 自带的 `ExceptionFilter`。经过提供方过滤器链出去的异常只剩三种一定传得过去的形状，原因链、被抑制的异常和栈都不发。业务异常只回一句固定的话，原异常完整记在提供方日志里，按 trace_id 查。

调用方代码不用改。熔断和重试对失败的判法不变。

## 背景（12-16 实测）

Triple 用 Java 接口时，提供方抛出的异常会整个用 hessian2 序列化给调用方，连同原因、被抑制的异常和各个字段。整张对象图里只要有一个类不在 Dubbo 的序列化白名单里（3.2 起缺省 STRICT），编码就失败。这时 Dubbo 3.3.7 会再发一次出错响应，同一个流写了两遍结尾。Netty 判为协议错误，发 GOAWAY 关掉整条连接，**同一连接上所有在途调用都收到 `CANCELLED`**。

实测办法：真实 Triple，提供方和调用方在同一个 JVM，同一连接上先让 8 个调用停在提供方方法里，再让另一个调用出错。

| 提供方这次 | 调用方收到 | 另外 8 个调用 |
|---|---|---|
| 抛 `IllegalStateException` | 原异常 | 正常返回 |
| 抛 `NoSuchElementException` | `UNKNOWN` | 8 个都 `CANCELLED` |
| 抛 `UnsupportedOperationException` | `UNKNOWN` | 8 个都 `CANCELLED` |
| 抛 `IllegalArgumentException`，原因是未登记的类 | `UNKNOWN` | 8 个都 `CANCELLED` |
| 抛 `RpcException`，原因是 `ExecutionException`（同步调下游失败时就是这样） | `UNKNOWN` | 8 个都 `CANCELLED` |
| 抛 `IllegalStateException`，带一个未登记的被抑制异常 | `UNKNOWN` | 8 个都 `CANCELLED` |
| 抛 Spring 的异常 | `RuntimeException`，消息是原异常的整段栈（7,407 字） | 正常返回 |
| 返回值的类不在白名单里（对照） | `UNKNOWN` | 正常返回，只坏这一个 |

只有异常这条路会断连接。

Dubbo 3.3.7 的缺省白名单里，常见的运行时异常有一半不在：

- 不在：`ArithmeticException`、`ArrayIndexOutOfBoundsException`、`UnsupportedOperationException`、`ConcurrentModificationException`、`NoSuchElementException`、`DateTimeException`、`UncheckedIOException`、`ExecutionException`、`CompletionException`、`TimeoutException`。
- 在：`RuntimeException`、`NullPointerException`、`IllegalStateException`、`IllegalArgumentException`、`NumberFormatException`。`ClassCastException` 也放行：白名单按类名前缀匹配，`java.lang.Class` 那一条覆盖了它。

所以提供方里一句空结果的 `Optional.get()`，就会让同一连接上的其他调用一起失败。这些失败属于“发出后断开”：会计入熔断，幂等方法还会重试。一个业务缺陷就可能把整个接口的熔断打开，这正是本轮要防的连锁反应。

Dubbo 自带的 `ExceptionFilter` 本来就是为了“避免调用方反序列化出问题”：把业务异常包成 `RuntimeException`，原异常转成字符串放进消息。但它写在 STRICT 白名单之前，`java.*`、`javax.*`、`jakarta.*` 开头的异常和 `RpcException` 原样放过，原因链和被抑制的异常也不管。它还把整段栈发给了调用方。

现在没有哪个提供方方法里再调 Dubbo（user、rag、ai-memory 只提供，message、ai、ai-agent 只调用），所以“下游失败转出来”这一行暂时碰不到。rag、ai-memory 的事务令牌过滤器会经 Dubbo 向 user 取业务上下文，取不到时它自己换成不带原因的 `FORBIDDEN`，也碰不到。其余几行随时可能碰到。

## 目标

1. 经过提供方过滤器链出去的异常一定传得过去，不再断连接。
2. 调用方拿到的和主流做法一致：一个码加一句话，不带内部细节。
3. 熔断、重试对失败的判法不变。
4. 原异常完整留在提供方日志里，按 trace_id 查得到。

## 非目标

- 不修 Dubbo“编码失败写两遍结尾”本身。异常这条路不再触发它，返回值那条路不断连接。要不要报给 Dubbo 上游另外定，那是对外发布。
- 不新增业务错误码体系。
- 不改调用方代码。
- 不扩大序列化白名单。

## 方案比较

| 做法 | 好处 | 代价 |
|---|---|---|
| **A. 出口统一整形，替换 `ExceptionFilter`（推荐）** | 一处解决：不再断连接，也不再把栈和内部消息发给调用方；发出去的对象图是固定的，不依赖白名单里有什么；调用方不用改 | 调用方看到的信息变少（以前有时能看到原类名、原消息，甚至整段栈），排查要按 trace_id 查提供方日志 |
| B. 只换传不出去的：先试着序列化，失败才换 | 传得过去的异常照旧原样到调用方 | 每个异常多序列化一次；传不传得过去还取决于调用方的白名单，版本不同就不同，提供方判断不了；`ExceptionFilter` 把整段栈发出去的问题留着 |
| C. 把常见异常加进白名单 | 改动最小 | 打地鼠：业务和库能抛的类没有穷尽，原因链里的类照样会漏；每加一个类都扩大反序列化面，与 OWASP 和 Dubbo 自己收紧白名单的方向相反 |
| D. 用 Triple 的 `ExceptionHandler` 扩展点，在编码前替换 | 链路观测看到的是原异常 | 3.3 起才有，只管 Triple；还得另外关掉 `ExceptionFilter`，否则它先把业务异常转成了字符串；那一处的线程上下文没核实，日志能不能带 trace_id 不确定 |

## 设计

### 放在哪

- 新的提供方 `Filter`（utils），顺序 −200,000。Dubbo 的 Echo（−110,000）、ClassLoader（−30,000）、Generic（−20,000），utils 的调用方身份（−20,000）、并发上限（−15,000）、上下文、事务令牌，以及 OTel Java agent 开服务端 span 的过滤器（−1，按 agent 2.33.1 的字节码核对），都在它里面；Dubbo 的上下文、性能剖析、链路观测（`MIN_VALUE + 50`）与指标（`MIN_VALUE + 100`）在它外面。
- 日志带 trace_id：服务端 span 由 agent 的过滤器开，里层一返回就关掉作用域，整形记日志时它已不是当前上下文；Dubbo 自己的链路观测在 Micrometer 1.17.3 上不生效（启用条件里的类 `io.micrometer.observation.NoopObservationRegistry` 在 1.17.3 里没有）。所以另加提供方过滤器 `ProviderTraceContextCapture`（顺序 0，在 agent 的 span 里），把当前链路上下文存进这次调用，整形记日志时临时恢复、记完复原，做法同 utils 已有的 `TraceContextTaskDecorator`。维护者 12-17 09:23 在选择框确认这个做法。
- 关掉 Dubbo 自带的 `ExceptionFilter`：给每个服务的 `filter` 追加 `-exception`，做法同现有的 `SecurityPropagationExclusion`（`ConfigPostProcessor`）。新过滤器接手它的两件事：记日志，把异常换成传得过去的。

### 三种形状

| 原异常 | 发给调用方的 |
|---|---|
| Triple 状态异常（`StatusRpcException`） | 同一个状态码的状态异常，描述原样 |
| 其他 `RpcException`（含子类） | `RpcException` 本类，同一个码，消息原样 |
| 其余一切：业务异常、JDK 异常、`Error`、受检异常 | `RuntimeException`，消息固定为 `Internal error processing <接口简名>#<方法名>` |

- 三种都不带原因链、不带被抑制的异常，栈清空。
- 描述和消息截到 1,024 字，与 Dubbo 写 Triple 状态消息头的上限相同（`TriRpcStatus.limitSizeTo1KB`）。
- 三个类都在 Dubbo 的缺省白名单里。状态异常的字段类型 `TriRpcStatus` 已由 Task 5 补进 utils 的白名单。
- `RpcException` 和状态异常保留码与消息：它们是框架或 utils 过滤器有意给出的结果，相当于 gRPC 显式回的状态。设计稿要求 `RESOURCE_EXHAUSTED` 能原样穿过上一跳，这条照旧成立。

### 三条路都管

1. 过滤器同步抛出。utils 的身份、事务令牌、并发上限过滤器都这样拒绝。
2. 方法结果里的异常。方法抛出的异常，Dubbo 放在结果里返回。
3. 结果以异常完成。例如里层过滤器的完成回调抛错，`CompletableFuture` 会把它包成 `CompletionException`，而它不在白名单里。整形后改成正常完成、结果里带整形后的异常。

整形与记日志自己出错，也不能让异常原样出去：先整形、后记日志；读原异常出错（例如取消息就抛错，logback 记日志时要取）时回固定的那句话；记日志出错退一步只记类名，仍出错就不记；完成回调整个兜底，哪一步出错都换成带固定那句话的新结果，回调本身不以异常完成（以异常完成时 Triple 回 `UNKNOWN`“Internal Server Error”，不是约定的形状）。

### 日志

- 方法抛出的（第 2 条路），一律 ERROR 记一次，带完整原因链，写明接口、方法和调用方应用名。`ExceptionFilter` 原来记的这里都记；它不记受检异常和方法签名里声明的异常，因为那些原样发给调用方，现在也换成固定的话，所以也记。服务群的接口都没有声明异常。结构化日志的 `error_type` 是原异常的类，trace_id 与调用方是同一条链路。
- 过滤器同步抛出的、不带原因的 `RpcException`（第 1 条路）是有意的拒绝，各自已有指标或日志，这里不再记。以前 `ExceptionFilter` 会把它里面的过滤器（事务令牌）的拒绝记成 ERROR。
- 其他意外，即过滤器抛出的非 `RpcException`、带原因的 `RpcException`（例如 Dubbo 调用方法本身失败）和第 3 条路，ERROR 记一次。
- 接口、方法与调用方在调用进来时取好：稍后才完成的结果在完成它的线程上记日志，那时线程上的 Dubbo 服务上下文是别的调用的。

### 熔断、重试的判法不变

调用方的分类只看两件事：是不是 `RpcException` 或状态异常，码是多少。整形保留类别和码，所以设计稿“什么算失败”表里每一行的结果都不变。业务异常仍是 `RuntimeException`，不计入熔断、不重试；状态异常和 `RpcException` 的码不变。

只有一处变化：码是 `UNKNOWN` 或 `NETWORK` 的 `RpcException`，调用方原来会顺着原因链去找下游的断线、超时。原因链不发了，就按“对方答了”处理。这样才对：提供方答了，下游断线不该算成调用方和提供方之间断线，再去重试（Google SRE：只在紧挨故障的那一层重试）。现在没有提供方方法再调 Dubbo，碰不到。

### 调用方看到什么

| 调用方 | 以前 | 以后 |
|---|---|---|
| ai 调 rag 检索 | 记一行 WARN，带异常的简单类名：JDK 异常是原类名，其余已是 `RuntimeException` | 都是 `RuntimeException` |
| ai-agent 调 ai-memory 召回 | 记一行 WARN，带异常消息，有时是整段栈 | 一句固定的话 |
| utils 取业务上下文 | 按 `RuntimeException` 处理 | 不变 |
| 经 utils 统一出错处理回给浏览器的（如 message 的 RPC 测试接口） | 都回 500 固定文案；`ApiExceptionHandler` 认的 `RpcException` 是 utils 自己的同名类，Dubbo 的走兜底 | 不变 |

### 不加开关

同 Task 5 补白名单那一行：这是传输上的正确性修正，没有“先观察”的意义。出问题按 utils 版本回滚。

## 测试

**不用容器的**（本机和 CI 都跑）

- 单元：三种形状；原因链、被抑制的异常、栈都去掉；码保留；1,024 字截断；三条路各一例；用 Dubbo 的 hessian2 在 STRICT 下把三种形状各序列化一遍，不报错，没整形的 `NoSuchElementException` 作对照，报错；过滤器次序，新过滤器在 Dubbo 的指标里、在其余提供方过滤器外，按顺序值在 agent 的服务端过滤器外，记下上下文的过滤器在它里面，提供方链里没有 `exception`；日志，方法抛出的记一次 ERROR，过滤器的拒绝不记，三条路的日志都带服务端 span（照 agent 的做法在用例里开 span）；整形与记日志出错（取消息就抛错、结果对象出错）仍回约定的形状；稍后在别的线程上完成的调用，日志写的仍是这次调用的调用方。
- 真实 Triple（提供方和调用方在同一个 JVM）：同一连接上 8 个调用停在提供方方法里，另一个调用依次抛出背景表里会断连接的 5 种，加上 Spring 的异常、`Error`、取消息就抛错的业务异常、带原因的状态异常。调用方收到约定的形状，状态异常仍判为“过载”，8 个调用全部正常返回。改之前这一条是红的。

## 本地化部署

只改 utils 的代码，不新增组件，不依赖外部服务。

## 已知边界

1. 调用方看到的信息变少，排查按 trace_id 查提供方日志。结构化日志只采集 `error_type` 等固定字段，完整的栈在提供方的控制台输出里。
2. agent 的服务端 span 在整形里面，看到的是原异常；服务群的 agent 配置不发异常事件，span 只留错误状态。原异常的类与栈在同一 trace_id 的 ERROR 日志里。
3. Dubbo 最外层的几个过滤器（上下文、性能剖析、链路观测、指标）在整形之外。它们正常不抛异常。
4. 返回值序列化不了，只坏这一个调用（调用方收到 `UNKNOWN`），不断连接。Dubbo 只自动信任从接口签名走得到的类（参数、返回值、泛型、父类、字段；`trustSerializeClassLevel` 缺省不截短类名，服务群没有设过）。rpc-api 现在的 DTO 都走得到；以后要返回签名里没有的子类，先登记白名单。
5. 提供方方法里转出来的下游 `RpcException` 与状态异常都保留码。下游的“过载”原样穿过一跳是设计稿要的；但下游的超时、断线（`UNAVAILABLE`、`CANCELLED`）也会被上游算成这个提供方的：计入熔断，断线类对幂等方法还会重试。现在没有提供方方法再调 Dubbo，碰不到；以后有了，转出前换成本服务自己的码。
6. 混合版本：状态异常要 utils 2.5.0 白名单里的那一行，老版本的调用方解不开（Task 5 已列）。整形不新造状态异常，只原样转发已有的。
7. Dubbo“编码失败写两遍结尾、断整条连接”本身没修，只是不再触发。
8. 通用调用（`$invoke`）也一样整形，但 Dubbo 的 `GenericFilter` 回调在整形之后执行，再把整形后的异常包成 `GenericException`：调用方收到的是它，带着整形后的类名与消息，栈是提供方新建它时的。服务群没有用通用调用。
9. Dubbo 过滤器的回调（`Filter.Listener` 的 `onResponse`、`onError`）在整条链返回之后才执行，也在整形之外，回调里抛出的异常不经整形。utils 的提供方过滤器都不用回调，用的是结果的完成阶段，在整形里面；Dubbo 自己在整形里面的回调（通用调用、超时、REST 上下文、类加载）正常不抛异常。
10. Triple 的 REST 请求走同一条提供方链。REST 用异常带出的 HTTP 结果（如 CORS 预检的 `HttpResultPayloadException`）和 HTTP 状态（`HttpStatusException`）也会被整形成那句固定的话，按 500 回。服务群只用 Java 接口调用，没用 Dubbo REST；以后要用，先让整形放过这两类。
11. 框架给的 `RpcException` 消息原样转出，少数带提供方地址，例如 Dubbo 调用方法本身失败时的 `Failed to invoke remote proxy method … to <提供方 URL>`。改之前也是这样，只在服务群内部，不另处理。业务代码拼的也一样：`new RpcException(e)` 会把原异常的 `toString()` 当消息发出；RPC 规范写明拼消息时只写给调用方看的话，不要带上别的异常。
12. 不经过提供方过滤器链的不整形：Triple 在链外回的错（请求解码失败、找不到服务或方法）由 Dubbo 直接回状态；流式调用（`StreamObserver`）的 `onError` 也不经过过滤器链。rpc-api 现在没有流式方法，要加时另行评估。
13. 本进程内（injvm）的调用经过提供方链，同样整形：同一进程里用 Dubbo 引用调本进程的服务，也只拿到三种形状。
14. span 外的过滤器抛出意外异常时，agent 还没开 span，日志照当前上下文记，没有服务端 span 的 trace_id。
15. 换 OTel agent 版本前，核对它开服务端 span 的 Dubbo 过滤器顺序仍小于 0，否则整形日志拿不到 trace_id；核对办法写在 utils 的 `ops/github-dev/observability/agent-extension/README.md`。

## 我定的，审阅时请看

1. 替换 `ExceptionFilter`，不叠加。它的两件事都在过滤器回调里做，回调在整条链返回之后才执行：叠加时它看到的已是整形后的异常，每个都再记一行 ERROR，记的是没有原异常的内容；同步抛出的（`onError`）不分有意无意都记，事务令牌的拒绝也成了 ERROR（身份校验、并发上限在它外面，它收不到）。
2. 业务异常回一句固定的话，不带原类名和原消息：多数做法如此，rpc-api 规范也写了“不把异常细节直接透给调用方”。只带接口和方法，照 Thrift。
3. `RpcException` 和状态异常保留码和消息，去掉原因链和栈。
4. 不加开关。
5. 作为 Task 11a 排在 Task 12 前面，2.5.0 的文档一并覆盖；版本号不另升。
6. 日志的 trace_id 靠另加的 `ProviderTraceContextCapture` 恢复服务端 span 的上下文（维护者 12-17 09:23 在选择框确认）。另两个选项：把整形挪到顺序 0、放进 agent 的 span 里，代价是顺序小于 0 的过滤器（身份、并发上限、Generic 等）抛出的意外异常整形不到，agent 的 span 也只看到整形后的异常；保持原样，日志不带 trace_id。

## 主流依据

- **gRPC Java**：服务端未处理的异常一律回 `UNKNOWN`，细节全部去掉。要把状态发出去，得显式装 `TransmitStatusRuntimeExceptionInterceptor`；官方注明状态和元数据可能含服务端内部状态，一般不该发给客户端。<https://grpc.github.io/grpc-java/javadoc/io/grpc/util/TransmitStatusRuntimeExceptionInterceptor.html>
- **Apache Thrift**：意外异常在服务端按 ERROR 记录，回给调用方的是 `TApplicationException(INTERNAL_ERROR, "Internal error processing <方法名>")`（THRIFT-1658）。<https://gerrit.mcp.mirantis.com/plugins/gitiles/packaging/sources/thrift/+/2853cc0adffae223e0861524eb8e23af03b7a19b%5E%21>
- **Armeria**：`verboseResponses` 缺省关；打开后响应里带异常类型和完整栈，官方注明可能不安全。<https://javadoc.io/static/com.linecorp.armeria/armeria/1.28.3/com/linecorp/armeria/common/Flags.html>
- **Spring Boot 4.1.3**：`spring.web.error.include-message`、`include-stacktrace` 缺省 `never`，`include-exception` 缺省 `false`（`spring-boot-autoconfigure-4.1.3.jar` 的配置元数据；旧名 `server.error.*` 从 4.0 起停用）。
- **OWASP Error Handling Cheat Sheet**：对外只给通用的错误响应，细节记在服务端日志，不暴露实现细节。<https://cheatsheetseries.owasp.org/cheatsheets/Error_Handling_Cheat_Sheet.html>
- **Google AIP-193**：错误消息简短、面向开发者，不假定读者了解实现；程序要用的信息放结构化的 `ErrorInfo`。<https://google.aip.dev/193>
- **反序列化**：Spring Framework 6.0 删掉了 HTTP Invoker、JMS Invoker、Hessian 等远程调用；GHSA-4wrc-f8pq-fpqp 写明起因是反序列化不可信数据可导致远程代码执行。Dubbo 3.2 起序列化检查缺省 STRICT，不在白名单的类一律不收。所以不扩大白名单。<https://github.com/advisories/GHSA-4wrc-f8pq-fpqp>、<https://github.com/spring-projects/spring-framework/wiki/Spring-Framework-6.0-Release-Notes>、<https://dubbo.apache.org/en/overview/mannual/java-sdk/tasks/security/class-check>
- **Dubbo 自己**：`ExceptionFilter` 的类说明写明，包一层是为了避免调用方反序列化出问题（dubbo-3.3.7 源码）。
- **Google SRE**：只在紧挨故障的那一层重试（设计稿已引）。
