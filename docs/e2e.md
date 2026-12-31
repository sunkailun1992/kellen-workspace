# 端到端冒烟

`.github/workflows/e2e.yml` 在一次性的 GitHub 托管执行器上，先从源码构建要用的镜像，再从空机器开始装三遍：一遍进 kind 集群，两遍照 utils 的安装说明用一条命令装在一台服务器上。前两遍逐层冒烟，第三遍连同 RAG 引擎，装好以后真的用一遍。脚本都在 `scripts/e2e/`，只用 Python 标准库；安装程序、中间件编排、chart、服务器编排与各个 Dockerfile 都取自各仓库自己的，这里只负责调用和核对。

不用任何仓库密文，不推送镜像。口令、密钥、测试用户都在执行器上随机生成，跟着机器一起销毁。

## 四个任务

| 任务 | 做什么 | 脚本 |
|---|---|---|
| `build` | 按分支下载清单里的全部仓库；用根组合构建打出 9 个可部署的 jar；构建 9 个服务、安装镜像、管理后台、RAG 引擎与文字识别（OCR）的 `linux/amd64` 镜像，按用在哪里打成三个包交给后面的任务 | `images.py jars`、`images.py build` |
| `kind` | 建集群；装中间件并让 OpenBao 接受这个集群的 ServiceAccount 令牌；两个方向各试连一遍（集群节点到每个中间件端口，OpenBao 回到集群 API）；装镜像；用 `helm` 装 chart，分批等就绪；冒烟；三条反向用例；灰度 | `cluster.py`、`environment.py`、`deploy.py`、`smoke.py kind`、`negative.py`、`canary.py kind` |
| `server` | 一条命令装到能登录，开着监控与管理后台；第一个管理员登录进去；冒烟；灰度 | `install.py server`、utils 的 `rehearsal_login.py`、`smoke.py server`、`canary.py server` |
| `rag` | 一条命令装到能登录，开着向量库、图库、模型网关、RAG 引擎与管理后台；登录；填上模型的密钥再跑一遍；对话、传表格、检索、看图谱 | `install.py rag`、`install.py models`、utils 的 `rehearsal_login.py` 与 `rehearsal_use.py` |

后三个任务各自起一套中间件，互不依赖。用的 `utils` 固定在 `build` 任务取到的那个提交，镜像和编排不会错位。`server` 与 `rag` 分成两个，是因为两边的分组加上 9 个服务，一台执行器的内存放不下。

`server` 与 `rag` 两台机器上只用得到 Docker，装的就是 `utils/ops/installer/README.md` 开头那一条命令。和人照着装的差两处：镜像是这次从源码构建的，不从镜像仓库拉；管理后台只开在这台机器自己的地址上，因为 GitHub 有一部分执行器开机就有自带的程序占着 443（[公开的议题](https://github.com/actions/runner-images/issues/15496)）。

集群里的服务分四批启动（先 user，最后 ai-agent 与 gateway）：执行器只有 4 核，9 个 JVM 一起启动会互相拖到超时。服务器上由编排里写的依赖定先后。内存上限用两份部署清单自己的缺省，测的才是要上线的那一组值；集群里只把申请量压小，好放进一个节点。启动过程中重启过一次也算没通过，冒烟要的是一次启动成功。

## 什么时候跑、用哪个分支

- 推送本仓库的任意分支，改到 `e2e.yml`、`scripts/e2e/` 或 `scripts/workspace.py` 时自动跑。
- 其它仓库的推送不会触发它。要验证那边的分支，手动触发并填分支名：`gh workflow run e2e.yml --ref main -f branch=<分支名>`。工作流进了默认分支之后才能手动触发。
- 各仓库有这个分支就用它，没有就用 `main`；留空时用触发所在的分支名。`build` 任务的日志逐个仓库列出实际用了哪个分支、哪个提交。
- 本仓库自己的脚本用的是触发时选的 `--ref`，不受 `branch` 影响。

## 证明了什么

1. 只拷 `utils/ops/compose/middleware/` 这个目录，就能在一台全新的 Linux 上装起核心中间件；再用 utils 检出里的脚本建好一个叫 `github-ci` 的环境（数据库、消息主题与账号、Keycloak 域、OpenBao 的 PKI 与角色、Nacos 的两个分组），发布后逐份比对一致。各服务的引导配置只有一份 `application-prod.yml`，缺省连的是 `github-dev` 那一套环境；这里由部署清单给的同名变量改连 `github-ci`，一个字都不用改镜像。
2. 9 个服务的同一批镜像在两种部署形态下都能启动并就绪，差别只在注入的环境变量和挂载的文件。
3. 集群一侧：chart 在强制 `restricted` 的命名空间里装得起来；每个服务凭自己的 ServiceAccount 令牌领到证书，由集群外的 OpenBao 回调集群审核。
4. 服务器一侧：机器上只有 Docker，一条命令就装到能登录后台，每个服务凭登记好的 AppRole 领到证书。三家模型的密钥都空着，9 个服务也起得来。
5. 第一个管理员拿临时口令登录，先改掉口令，再回到管理后台。走的是授权码流程，由脚本照浏览器的走法一步步跳转。
6. 带令牌的请求能走完整条路：Keycloak 签发令牌，网关校验并转发，user 返回这个用户的资源；message 收到请求后再经 RPC 向 user 取用户上下文，返回未读数。策略文件里 HTTP 与 RPC 都是 `strict`，这条路上服务之间全是双向 TLS。
7. 出了问题查得到：拿响应里的链路号，在 Jaeger 与日志库里都找得到那一次请求经过的三个服务。
8. 连同 RAG 引擎装的那一套真的能用：传一份表格，解析、向量化、生成图谱都做完；检索命中该命中的那一行，不相干的不命中；图谱里看得到表格里的设备与关系；对话答得出只有那份表格里才有的一句。
9. 三条反向用例，见下文。
10. 灰度：同一个环境里给 user 与 message 各加一个灰度实例，名单里的人走灰度、别人走正常，两种人触发的消息都有实例处理，见下文。

同一条命令再跑一遍没有任何变更、换端口、加分组、换正式证书、断着网装，都由 utils 的 `middleware-rehearsal.yml` 证明，不在这里重复。

## 没证明什么

### 没有真东西可给的外部依赖

流水线里没有任何一家模型的真密钥，三个任务给的不一样：

- `kind` 给的是占位值，都写在 `scripts/e2e/environment.py`。`.invalid` 是保留域名，永远解析不出来，流水线因此不会向外部的模型服务发出一个请求。
- `server` 一个都不给，装完就是空着的。
- `rag` 装的时候也空着，再照说明填进服务器参数文件，只是接口地址指到本机的一个替身（`utils/ops/tests/fake_model_api.py`）。它照给它的资料原样抄，所以答得对不对看得出来。

服务用占位值起得来、替身答得对，都不等于真的模型验证过。

| 输入 | `kind` 给的值 | 因此没有验证 |
|---|---|---|
| `GITHUB_GOOGLE_BASE_URL`、`GITHUB_DEEPSEEK_BASE_URL`、`GITHUB_QWEN_BASE_URL`，`GITHUB_GOOGLE_API_KEY`、`GITHUB_DEEPSEEK_API_KEY`、`GITHUB_QWEN_API_KEY` | 不存在的地址、不是密钥的字样 | 真的模型调用。Google 的不经过模型网关，`rag` 里也没有替身 |
| `GITHUB_RAG_QWEN_BASE_URL`、`GITHUB_RAG_QWEN_API_KEY` | 同上 | 真的向量检索得准不准：替身的向量只看共有的字词 |
| `GITHUB_RAG_ENGINE_URL` | 不给，即没有检索引擎。`rag` 里由分组 `engine` 给 | PDF 与图片：引擎与文字识别装起来了，没有传过 |
| `GITHUB_GATEWAY_PUBLIC_URL`、`GITHUB_ADMIN_WEB_ORIGINS` | 不存在的地址。另外两个任务里由分组 `web` 给 | 集群里的浏览器登录与跨域 |
| `GITHUB_MYBATIS_GRANT`、`GITHUB_MYBATIS_LICENSE` | 不给，另外两个任务也不给 | 需要授权的数据层功能 |

### 没有覆盖的场景

- 全局事务：没有一个请求开过，服务有没有连上 Seata 也没有单独核对。
- 消息只有“账号已创建”这一条，由灰度那一步经网关建账号触发；事务消息、延迟消息、死信都没有验证。
- 正常实例一个服务一个副本、集群一个节点：滚动升级、多副本、节点故障、容量都没有验证。
- 灰度实例只有 user 与 message，用的是和正常实例同一个镜像：证明的是分流，不是两个版本能不能共用一个库。
- 灰度的几条边界没有在这里验，由 utils 的用例守着：不带凭据直连灰度实例回 403；凭据过期、签给别的服务、标签对不上；Dubbo 那一跳找不到灰度实例时不落回（这里停掉 user 的灰度实例以后，前面那次内部 HTTP 就先失败了）；消息处理失败后的重投归谁。
- 证书续期：证书寿命 24 小时，冒烟只有几十分钟，等不到。
- 管理后台：登录进得去，首页与每个子应用的文件都取得到；没有用真的浏览器，里面的页面也没有逐个点开。“文件存储”与模型目录没有打开过。
- 只有 `linux/amd64`：`arm64` 镜像由 utils 的 `service-image.yml` 在 `main` 上构建，没有在这里启动过。
- 集群里网关前面的 HTTPS 入口由部署方负责，不在范围内；镜像里带着 OpenTelemetry agent，集群里也没有开。
- 中间件用的是 `linux` 那份参数样例，`nas` 那份没有验证。

## 四层冒烟

| 层 | 核对 |
|---|---|
| 一 | 9 个服务全部就绪，启动以来没有重启过 |
| 二 | 不带令牌经网关请求 `/auth/current/resources`，回 401 |
| 三 | 带令牌经网关请求 `/auth/current/resources`（user）与 `/message/messages/user-messages/current/unread-count?tenantId=100`（message），都成功，且响应里有该有的内容 |
| 四 | 只在 `server`，那里开着监控：拿最后那个响应里的 `traceId`，Jaeger 里网关、message、user 都报过它，日志库里这三个服务也都有带着它的日志 |

### 第三层的测试用户怎么来

`smoke.py` 每次随机生成，先写进工作目录的 `seed.json`（0600）再使用：

| 步骤 | 做法 | 依据 |
|---|---|---|
| 管理令牌 | 中间件编排建的引导客户端 `fleet-bootstrap`，在 `master` 域走客户端凭据 | `utils/ops/compose/middleware/` 的参数文件 |
| 临时客户端 | 机密客户端，只开密码模式，缺省作用域只给 `basic`、`profile` 与 `github-api` | `utils/ops/keycloak/terraform/scopes.tf`：受众与 `user_id` 声明都由 `github-api` 给。Keycloak 25 起 `sub` 声明由 `basic` 给。登录名 `preferred_username` 由 `profile` 给，网关按它认灰度名单 |
| Keycloak 用户 | 带属性 `user_id`，资料给全，口令不是临时的 | `utils/ops/keycloak/terraform/user_profile.tf`：`user_id` 只许管理员写。资料不全或口令是临时的，密码模式会被拒 |
| 业务用户 | 往 user 的库里写三行：用户、与租户 `100` 的关系、角色 `r_admin_100` | user 的 `V1__baseline.sql`：租户 `100`、这个角色和它的权限 `user:auth:resources` 是基线自带的，但基线不建任何人员账号；V6 起用户按 `idp_subject` 对应 Keycloak 主体 |

密码模式只在这里用。它不符合 [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700#section-2.4) 对正式客户端的要求，仓库里的 Terraform 不给任何客户端开；这里的客户端名字随机、只在一次性的 Keycloak 里存在。人登录用的授权码流程，由 `server` 与 `rag` 里的第一个管理员走。

## 三条反向用例

只在 `kind` 里跑。每条都带正向对照，因为单看“被拒”说明不了原因：地址写错、令牌过期、接口不存在都会被拒。

| 用例 | 应该看到 | 对照 |
|---|---|---|
| 带有效用户令牌、不带客户端证书，直连 message 的业务接口 | 403 | 同一条连接方式打存活探针，回 200；同一个接口经网关刚刚成功过 |
| 用 message 的 ServiceAccount 令牌登录 OpenBao 的 `user` 角色；登录成 `message` 之后再去签 `user` 的证书 | 登录被拒；签发回 403 | 登录 `message` 角色成功；用同一份无效的证书请求签 `message` 的证书，回 400，说明已经过了授权 |
| 照抄 report 的 Pod，只把 Nacos 命名空间换成不存在的 | 非 0 退出，日志点到取不到的必需配置 | 正在运行的 report：同一份模板、同一个账号，命名空间写对就已经就绪 |

## 灰度

`canary.py` 在两种部署上跑同一套步骤。规则与做法见 utils 的 `docs/ai-coding/CANARY_SPEC.md`，这里只证明它说的都成立。

两个人：乙就是冒烟建的那个用户，甲另建一个（种子写在 `canary-seed.json`），只有甲在名单里。走的是哪种实例靠行为判断：把一个实例停掉，谁的请求跟着失败，谁走的就是它。前五步里乙一次都不许失败，也不重试。

| 步 | 做什么 | 应该看到 |
|---|---|---|
| 一 | 规则里登记 user、message 和甲，灰度实例都还没起 | 甲调两个服务一直回 503，不落到正常实例；乙自己带一个灰度凭据头也照样成功，说明网关把它删了。名单里写的是大写，顺带证明登录名不分大小写 |
| 二 | 起两个灰度实例 | 甲恢复，乙不受影响 |
| 三 | 停掉 message 的灰度实例，甲、乙各建一个账号，再把它起来 | 乙触发的欢迎信照常出现，甲触发的一直没有；它起来后甲的出现，每人都只有一封 |
| 四 | 规则里只留 user，停 message 的灰度实例；甲再建一个账号；最后停 user 的灰度实例 | 甲经正常的 message 去查 user（没有缓存的 RPC 接口）先成功，这段时间正常的 message 发出的 Dubbo 调用选的都是灰度 user，说明标记过了正常实例还在，一直带到 Dubbo 那一跳。甲触发的欢迎信改由正常的 message 写。user 的灰度实例停掉以后一直失败：连看 45 秒，超过调用方实例列表的缓存时间（缺省 35 秒） |
| 五 | user 的灰度实例停着，清空名单 | 甲立刻恢复，没有任何服务重启 |
| 六 | 比例调到 100 | 乙也走灰度：灰度实例停着，所以回 503 |
| 七 | 规则全部清空，收回灰度实例 | 两个人都正常；9 个正常实例还是原来那一批，没有重启也没有被换掉 |

第四步要另看选路记录，是因为单看成败分不清哪一跳：正常的 message 先经 HTTP 向 user 换事务令牌，再发 Dubbo 调用，标记在哪一跳丢了都可能是同样的结果。控制台日志是普通文本，没有选路字段，看的是另写的那份结构化日志：服务器上带着监控，本来就有，在容器的 `/logs/message.json`；集群里没有开监控，只给正常的 message 另开了一份，在 `/tmp/routes.json`。看的是新增的全部记录：认证那次 Dubbo 调用也会记一条，只看“有没有灰度”会漏掉业务那一次。

第三、四步建账号之前都先等正常的 message 换上刚发布的规则，看的是它控制台日志里“灰度规则换上新的一组”那一句。各服务各收各的推送，先后没有保证；它拿着旧规则，就会把消息的归属判错。

改规则走的是装环境时同样的路。服务器上是重跑安装命令，只带要改的那三项，9 个正常实例不该因此重启。集群那边是 `bootstrap.py env-file` 改环境参数文件，`render_nacos.py` 渲染，`sync_nacos.py` 核对远端之后发布。

七步跑完再看内存。每个正常实例从启动到这时用到过的最多内存（内核记的 `memory.peak`，文件缓存与 `/tmp` 内存盘也算在内）都列在日志里，用到上限的八成以上算没通过。编译线程会一次性占用一块内存，大小每次不同，堆涨到多少也不固定，同一个服务两次运行能差近 200 MiB；离上限太近时多数运行照样通过，偶尔有一次被内核结束，看起来像灰度那几步不稳。

## 没通过时看哪里

1. 失败的那一步最后会写 `没有通过：……`，点名是哪个服务、什么原因；外部命令的输出或最近一次的响应正文跟在后面，私有值已经遮掉。一条命令装的那一步，输出就是安装程序自己的，它会说停在哪一步、怎么接着来。
2. 构建产物 `kind-diagnostics`、`server-diagnostics`、`rag-diagnostics` 保留 7 天：`middleware/` 是中间件的状态与日志，`services/` 是 9 个服务、RAG 引擎与管理后台的。灰度那一步看的选路日志，集群的是 `logs/message-routes.log`，服务器的是 `logs/message-message.log`。集群那份另有事件、节点与 `describe` 的输出，以及重启前那个容器的日志；`rag` 那份另有 `stand-in.log`，是模型替身收到过哪些请求。
3. 遮值的规则只有一份，在 `utils/ops/tests/rehearsal_checks.py`：参数文件里的私有值、OpenBao 的初始化产出、测试用户与服务身份都会换成 `<已遮:名字>`。产物里只有 `not-collected.txt` 时，说明遮值清单读不全，日志因此没有收。

升级时一起改的几处：`cluster.py` 的 `NODE_IMAGE`（与执行器预装的 kind 配套，摘要取该版本 kind 的发布说明）；工作流里的 `ubuntu-26.04` 与 `terraform_version`。

## 在自己的机器上照着跑

要一台专门腾出来的 Linux：x86-64，至少 4 核、16 GB 内存，空闲磁盘建议 60 GB 以上；内核 5.19 以上并用 cgroup v2，灰度那一步读的 `memory.peak` 从这一版才有，Ubuntu 22.04 原装的 5.15 不行；装好 Docker 28 以上（打包镜像要用 `docker image save --platform`）与 Compose、JDK 21、Python 3，走集群那条路的还要 kind、kubectl、helm、Terraform 与 Ruby；当前用户能用 Docker 和免密 `sudo`。macOS 不行：脚本要用 `ip` 命令取主网卡地址，Docker Desktop 的网络也不一样。

宿主机上这些端口要空着：5432、6379、7091、7100、8080、8200、8443、8848、9848、9876、10911。走集群的另要 6443；走服务器的另要 443、3000、4318、9200、16686；连同 RAG 引擎的另要 443、4000、6333、7474、7687、18091、18181。

```bash
export FLEET_E2E_ROOT=/var/tmp/fleet-e2e      # 任何 Git 仓库之外的一个新目录
sudo sysctl fs.inotify.max_user_watches=524288 fs.inotify.max_user_instances=512

./scripts/bootstrap.sh --branch <分支名>       # 已经下载过就不会切换分支
chmod +x utils/gradlew
python3 scripts/e2e/images.py jars
python3 scripts/e2e/images.py build
```

`prepare_runner.py` 不要跑：它会删预装的工具，只认 GitHub 托管的执行器，在别处会直接拒绝。接下来三条路选一条：

```bash
# 集群
python3 scripts/e2e/cluster.py create
python3 scripts/e2e/environment.py
python3 scripts/e2e/cluster.py preflight
python3 scripts/e2e/cluster.py load-images
python3 scripts/e2e/deploy.py
python3 scripts/e2e/smoke.py kind
python3 scripts/e2e/negative.py
python3 scripts/e2e/canary.py kind
```

安装镜像以 root 跑，装出来的都归 root，所以下面两条路里要读那些文件的都带 `sudo`：

```bash
# 服务器
python3 scripts/e2e/images.py load services server
sudo --preserve-env=FLEET_E2E_ROOT python3 scripts/e2e/install.py server
sudo python3 utils/ops/tests/rehearsal_login.py --env github-ci --work-dir "$FLEET_E2E_ROOT/fleet" --username alice \
  --password-file "$FLEET_E2E_ROOT/administrator/password"
sudo --preserve-env=FLEET_E2E_ROOT python3 scripts/e2e/smoke.py server
sudo --preserve-env=FLEET_E2E_ROOT python3 scripts/e2e/canary.py server
```

```bash
# 服务器，连同 RAG 引擎
python3 scripts/e2e/images.py load services server rag
sudo --preserve-env=FLEET_E2E_ROOT python3 scripts/e2e/install.py rag
sudo python3 utils/ops/tests/rehearsal_login.py --env github-ci --work-dir "$FLEET_E2E_ROOT/fleet" --username alice \
  --password-file "$FLEET_E2E_ROOT/administrator/password"
sudo --preserve-env=FLEET_E2E_ROOT python3 scripts/e2e/install.py models
sudo python3 utils/ops/tests/rehearsal_use.py --env github-ci --work-dir "$FLEET_E2E_ROOT/fleet" --username alice \
  --password-file "$FLEET_E2E_ROOT/administrator/password"
```

失败后可以用 `collect.py kind`、`collect.py server` 或 `collect.py rag` 收集遮过值的现场，写在 `$FLEET_E2E_ROOT/diagnostics`；后两个也要带 `sudo`。

清理，没走过的那条路里的命令略过：

```bash
kind delete cluster --name fleet-e2e
sudo sh -c 'cd "$1/fleet/services" && docker compose --profile canary down' sh "$FLEET_E2E_ROOT"
sudo pkill --full ops/tests/fake_model_api.py # 模型的替身，install.py models 起的
sudo python3 "$FLEET_E2E_ROOT/fleet/middleware/bootstrap.py" down
sudo rm -rf "${FLEET_E2E_ROOT:?}"             # 里面有随机生成的口令与 OpenBao 的初始化产出
```

几条路占用同一组端口和同一个工作目录，换另一条之前先清理，再从 `images.py build` 开始。

连不上外网的机器，走服务器的照 `utils/ops/installer/README.md` 的“不能上网的服务器”。走集群的要先备好：中间件镜像（`bootstrap.py images save` 与 `load`）、kind 节点镜像、服务镜像的基础镜像、Gradle 依赖，以及 Terraform 的两个 provider。

## 依据

- kind 的 [API 监听地址](https://kind.sigs.k8s.io/docs/user/configuration/#api-server)、[装入镜像包](https://kind.sigs.k8s.io/docs/user/quick-start/#loading-an-image-into-your-cluster)、[inotify 上限](https://kind.sigs.k8s.io/docs/user/known-issues/#pod-errors-due-to-too-many-open-files)。
- Kubernetes 的 [Pod 安全标准](https://kubernetes.io/docs/concepts/security/pod-security-standards/)：命名空间按标签强制 `restricted`。
- OpenBao 的 [Kubernetes 认证](https://openbao.org/docs/auth/kubernetes/)：在集群外运行时，要给出集群地址、CA 与绑了 `system:auth-delegator` 的审核令牌。
- GitHub 的 [托管执行器规格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) 与 [预装软件清单](https://github.com/actions/runner-images)。
