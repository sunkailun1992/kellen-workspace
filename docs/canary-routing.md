# 灰度：本机怎么起、怎么看

规则、选路、消息、开关顺序都写在 utils 的 `docs/ai-coding/CANARY_SPEC.md`，这里只留本机要用的部分。流水线上从零起一套验证灰度的做法见 [端到端冒烟](e2e.md#灰度)。

## 一个环境，两种实例

每个服务只有一份引导配置 `application-prod.yml`。`APP_ENV` 不给就是 `prod`，起来的是正常实例；给 `prod,canary` 就是灰度实例，注册名、泳道、Dubbo 标签与消费组都由同一份文件的灰度段改好，不用另写参数。网关没有灰度实例，它负责选人。

谁走灰度由 Nacos `DEFAULT_GROUP/canary.yaml` 决定，发布后立刻生效：`services` 写有灰度实例的服务，`users` 写登录名，`percent` 写其余登录用户的比例。

## 本机起一个灰度实例

IDEA 里跑着的是正常实例。灰度实例从命令行另起：先在 message 仓库的灰度分支上 `./gradlew bootJar`，再在本仓库根目录执行

```bash
SERVER_PORT=17400 python3 scripts/run-observed-jar.py message <message 仓库的真实路径>/build/libs/message.jar --canary
```

产物固定叫 `message.jar`，不带版本号。IDEA 正开着的那个检出不要切分支去打包，另开一个 worktree：切了分支，IDEA 里的正常实例下次启动就成了新版本。

服务身份、私有配置与观测都和正常实例一样由启动器准备好，不会互相影响：HTTP 端口用 `SERVER_PORT` 换一个，不给会报错；Dubbo 端口自动选；配置与日志放在自己的 `prepared/message-canary/` 和 `logs/message-canary.json`。要停就在那个终端按 Ctrl+C。

几处和正常实例不同，看效果时要留意：

- 日志与链路里两种实例的服务名一样，靠版本号或 `traffic_route_mode` 区分。
- NAS 上的 Prometheus 按固定端口抓，灰度实例的指标不在里面。ai-agent 的灰度实例也不另开管理端口。
- 两种实例共用一份服务身份。两边恰好同时续期时，磁盘上可能留下不成对的证书与私钥：正在跑的不受影响，下次启动会重新取一份。

不要用 utils 的 `start_service.py --canary` 代替：它只读 `GITHUB_*`，不带服务身份那几个变量，在这台机器上会启动失败。

开、关、换标签的先后次序照 CANARY_SPEC 做，次序反了会有请求落空：

1. 开：先起灰度实例，再把服务加进 `services`，最后加名单或比例。
2. 关：先清空名单和比例，再从 `services` 去掉，最后停灰度实例。

message 收消息，另外多几步（设灰度消费组的起点，看两个消费组有没有积压，关的时候再看死信有没有变多），少做一步可能有灰度消息两边都不处理，见 CANARY_SPEC 的「消息」。NAS 上的消息队列不归 utils 那份编排管，看积压、设起点用本机私有工具目录里的脚本。

规则改在私有的环境参数文件里（`GITHUB_CANARY_SERVICES`、`GITHUB_CANARY_USERS`、`GITHUB_CANARY_PERCENT`），再照 utils 的 `ops/nacos/README.md` 渲染、发布。登录名只写在那里和 Nacos，不进仓库。

## 怎么看

| 现象 | 说明 |
|---|---|
| 名单里的人回 503，别人正常 | 规则里登记了这个服务，灰度实例却没有起来；先起实例或先清名单 |
| 直连灰度实例回 403 | 正常：灰度实例只收带有效凭据的请求，凭据由网关和各服务签 |
| 灰度实例启动失败并点名某一项规则 | `canary.yaml` 有一项写错；正常实例遇到同样的错误照常启动，按没有灰度处理，日志里有 ERROR |
| 改了规则没有反应 | 有一项写错时整组都不换，仍用原来的一组，服务日志里有 ERROR 点名是哪一项；换上了会有一行“灰度规则换上新的一组” |

链路在 Jaeger 里按 `traffic.route.mode=canary` 搜，没有可用实例的加 `traffic.route.decision=unavailable`；日志在 Grafana Explore 选 Elasticsearch 数据源，用 `event:"traffic.route.decision" AND traffic_route_mode:"canary"`。字段都是有限枚举，凭据、身份、地址不会出现在事件里。
