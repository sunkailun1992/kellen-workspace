# 快速部署设计：一个环境只有一份参数文件会变

日期：2026-12-25（新加坡时间）。接在《环境隔离》《镜像交付与 Kubernetes 支持》两份设计之后，补上“没有集群的服务器怎么装、换服务器怎么换”。

## 维护者的要求（12-25 原话）

- 02:09：“架构升级的前提，都需要能支持后期动态本地化部署，服务器部署，别为了地址直接写死本地ip啊，或者在mac直接写个本地配置文件来完成”
- 02:20：“nas的服务中间件也只是配置，要方便随时迁移不同服务器的，并在utils项目吧，对应镜像中间件初始化的文件，记录保存在。要支持不同的服务器吧nas一种，linux一种”“方便随时迁移到不同的服务器上，直接进行初始化”
- 02:26：“中间件是部署文件呢Compose的，方便直接拷贝到新服务器执行执行新中间件部署，另外所有nacos配置，也应该统一方便替换ip或端口吧，可以参考美联kellen项目的模式。找出方便维护随时更换环境的方式”
- 02:30：“你可以研究一下，是否有更好的方式，这样能进行快速部署，之前美莲的几个项目踩过无数的问题，你可以通过wiki记忆看。”

## 目标、非目标、反目标

目标：

1. 换一台服务器（NAS 或普通 Linux）：拷一个目录过去、生成一份参数文件、执行一条命令，中间件起来并初始化完。
2. 换 IP 或端口只改一处：参数文件里一个值，对应 Nacos 里一份 dataId。
3. 所有环境用同一份制品（镜像、配置模板、编排）；环境之间只差参数文件。
4. 没有外网的机器也能装：镜像按摘要登记，能打包带过去。
5. 这条路在 CI 里每次从零走一遍，不会因为久不用而坏掉。

非目标：多机高可用、自动故障转移；把现在的 NAS 现网切到新定义（要重建容器，留给维护者）；备份系统。

反目标（出现任何一条都算失败）：仓库、镜像或编排里出现地址、环境名或口令；必须靠某台开发机上的文件才能部署；初始化步骤只存在于某个人的记忆或仓库之外的脚本里。

## 做法比较

| 做法 | 说明 | 取舍 |
|---|---|---|
| A. 全部上单机 Kubernetes（k3s） | 服务器、NAS、集群都用同一个 chart | 只有一条路要维护；但 NAS 是一块机械盘、内存吃紧，多一层控制面划不来，而且维护者点名中间件用 Compose |
| **B. 服务器用 Compose，集群用 chart，共用镜像与参数合同（选这个）** | 中间件一份 Compose；9 个服务在服务器上也是 Compose，在集群里是 chart | 两条路，但差别只在“谁把变量交给进程”；中间件只有一份定义 |
| C. 主机编排工具（Ansible 一类）加 Compose | 用工具管主机上的目录、文件与执行顺序 | 服务器只有一两台，多一个工具与一套清单，标准库脚本够用 |

比起换工具，更要紧的是把模型收紧成下面这一条。

## 一、一个环境只有一份参数文件会变

两层参数文件，都在目标机器或部署流水线的私有位置（0600），都由脚本生成，不手写、不进仓库：

| 文件 | 每什么一份 | 里面是什么 | 怎么来 |
|---|---|---|---|
| 服务器参数文件（`middleware/.env`） | 每台中间件主机 | 数据目录、对外绑定地址、服务访问这台机器用的主机名或地址、主环境名、各端口、内存上限、各中间件的管理员口令、启用哪些可选分组。键一律 `MW_` 开头（Compose 插值时 shell 里的同名变量优先于 `.env`，加前缀并由 `bootstrap.py` 清空环境后调用） | `bootstrap.py init --host-type nas|linux --advertise-host <主机名或地址> --env <主环境>`：从 `hosts/<类型>.env.example` 复制，空着的私有值随机生成；已存在就不覆盖，只补新增的键 |
| 环境参数文件（`<环境>.env`） | 每个环境 | 这个环境用哪台主机、哪些端口，各服务连中间件的账号口令，功能开关，`GITHUB_NACOS_NAMESPACE=<环境名>` | `bootstrap.py env-file --env <环境名>`：主机、端口与管理员凭据每次按服务器参数文件刷新，应用口令首次随机生成、之后保留，外部输入（模型接口、授权键等）留给操作者填 |

其余全部是仓库里的定义，由这两份文件派生：中间件怎么起（Compose 直接读服务器参数文件）、Nacos 里的地址表与凭据（`render_nacos.py --env-file`）、服务的引导变量（Nacos 的地址、命名空间、账号、口令四个必填，分组不给就是 `DEFAULT_GROUP`）、chart 的私有 values。

所以：

- **换服务器** = 新机器上 `init` → `up` → `env-file` → 置备（`bootstrap.py provision`）→ Keycloak 与 OpenBao 的 Terraform → 渲染并发布 Nacos → 把服务的 `GITHUB_NACOS_SERVER_ADDR` 指过去。机器上有仓库检出时，这一串是一条命令：`ops/scripts/fresh_environment.py`。
- **只换 IP 或端口** = 改服务器参数文件里一个值 → `up`（证书按新地址重签，受影响的容器重建）→ `env-file`（派生键刷新）→ 渲染 → 发布（只有地址表一份 dataId 变）→ 重启服务。中间件不归这份 Compose 管的环境（现在的 NAS）直接改环境参数文件里那个值，后面相同。
- 开发机上的 `dev.env` 就是开发环境的环境参数文件，地位与别的环境相同；它现在在开发机上只是因为开发环境的服务跑在开发机上。

## 二、Nacos 的地址表（第一批就做，随统一重启生效）

沿用美联 Kellen 项目已经验证过的做法（知识库《Nacos 配置中心分层规范》《Kellen 微服务与 AI 注册中心》）：地址集中在 `reuse-configuration.yaml` 的 `custom.*`，业务配置只引用，逐键写用途。个人这套已经这样做了中间件的主机与端口，但还有漏在外面的。

规则（写进 `NACOS_CONFIG_SPEC.md`，由 `verify_configuration.py` 与 `ops/tests` 把守）：

1. 地址与端口只出现在 `reuse-configuration.yaml`；其余模板的非注释行里不得有地址类占位符（名字以 `_HOST`、`_PORT`、`_URL`、`_URI`、`_ADDR`、`_ENDPOINT` 结尾的 `${GITHUB_*}`）、`http(s)://` 字面量、IP 字面量或 `localhost`。`lb://<服务名>` 是服务发现名，不算；服务自己监听的端口不算。
2. `reuse-configuration.yaml` 里每个地址键的值都来自占位符；缺省值只许是公开的官方入口或组件的标准端口，不许是 `localhost` 或 IP。

这次补进地址表的键：

| 键（`custom.`） | 占位符 | 原来在哪 |
|---|---|---|
| `infra-qdrant-host`、`infra-qdrant-port` | `${GITHUB_QDRANT_HOST}`、`${GITHUB_QDRANT_PORT:6333}` | `rag-spring.yaml`（端口 6333 原来是字面量） |
| `rag-engine-url` | `${GITHUB_RAG_ENGINE_URL:}` | `rag-spring.yaml` |
| `rag-embedding-base-url` | `${GITHUB_RAG_QWEN_BASE_URL:<官方入口>}` | `rag-spring.yaml` |
| `gateway-public-url` | `${GITHUB_GATEWAY_PUBLIC_URL}`（去掉 `http://localhost:7100` 缺省） | `ai-agent-spring.yaml`、`mcp-spring.yaml` |
| `admin-web-origins` | `${GITHUB_ADMIN_WEB_ORIGINS}`（逗号分隔；原来是两行 localhost 字面量） | `gateway-spring.yaml` 的 `gateway.cors.allowed-origins` |
| `model-deepseek-base-url`、`model-qwen-base-url`、`model-google-base-url` | 原占位符与原缺省值照搬 | `ai-agent-spring.yaml` |

保值不改值：开发环境的环境参数文件补 `GITHUB_GATEWAY_PUBLIC_URL`、`GITHUB_ADMIN_WEB_ORIGINS` 两个键，值就是原来的缺省值与字面量。发布前用脚本把“新模板渲染结果”与“现网内容”各自解析完 `${custom.*}` 后逐键比对（只比哈希，不显示值）：除地址表多出这几个键外，其余 dataId 的生效值必须全部相同。`allowed-origins` 由两行列表改成一个逗号分隔的值，网关侧加一条绑定用例证明读到的仍是两个来源。

## 三、中间件部署目录（第二批）

`utils/ops/compose/middleware/`，整个目录可以直接拷到服务器：

```
compose.yaml            全部中间件；可选分组用 profiles；镜像写版本并固定摘要
hosts/linux.env.example 普通 Linux 服务器的参数样例
hosts/nas.env.example   NAS 的参数样例（数据目录在 NAS 卷上、调 Docker 要带 sudo、端口按现网、内存上限更紧、启动等待更长）
init/<中间件>/…         每个中间件的初始化文件（配置、建库脚本、主题清单等），一次性任务容器把它们放进数据目录
images.lock             镜像名、版本、多架构摘要、各平台的镜像 ID
bootstrap.py            只用标准库：init / up / status / env-file / provision / images / down
fleet_provision.py      置备逻辑（建库与角色、RocketMQ 期望状态、Nacos 命名空间与账号、环境参数文件的逐键表）
lock_images.py          查镜像仓库，更新 images.lock 与 compose.yaml 里的摘要
README.md               一台新机器从零到可用；NAS 与 Linux 的差别；与现网的对照表；搬数据的做法
```

- 两种主机用同一份 `compose.yaml`，差别只在参数文件：数据目录 `MW_DATA_ROOT`、绑定地址 `MW_BIND_ADDRESS`、对外地址 `MW_ADVERTISE_HOST`、端口、内存上限、可选分组。不设全局的运行用户：各镜像用自己的缺省用户，数据目录的属主由一次性任务以 root 改好。NAS 上绑定文件只认主组，所以不靠附加组，也不把单个文件绑进业务容器；初始化文件由一次性任务读目录、写进数据目录并改属主。
- 每个服务有健康检查；依赖用 `depends_on` 的健康条件。`bootstrap.py up` 用 `up -d` 起，再自己逐个核对，常驻服务全部健康、一次性任务全部以 0 退出才返回（不靠 `up --wait`，原因见第六节第 2 条）。
- 初始化都是可重复执行的一次性任务：PostgreSQL 的管理库与扩展、Nacos 开鉴权与管理员、RocketMQ 的 broker 配置与管理员、Seata 的 file 模式与注册、Keycloak 引导管理客户端（域由 Terraform 建）、OpenBao 初始化与解封（产出只写到数据目录下一个 0600 的位置，由操作者挪走保管）以及主环境的 PKI。每个环境的库、主题与账号、命名空间由 `bootstrap.py provision` 置备（不归这份 Compose 管的中间件用 `ops/scripts/provision_env.py`）。
- 一个 OpenBao 实例绑定一个主环境（`MW_HOME_ENV`）：客户端只认 `spiffe://<信任域>/openbao` 加本环境的根，监听证书只能跟一个环境。共用实例上的第二个环境怎么信任这张监听证书，这一轮没有解决，写在 README 的已知边界里。
- 核心七个（Nacos、PostgreSQL、Redis、RocketMQ、Seata、Keycloak、OpenBao）从零验证，向量库（Qdrant）做成可选分组。观测、AI 网关、对象存储、图库、RAG 引擎、日志索引这一轮只在 README 的登记表里登记（在哪个目录、怎么起、从零实跑过没有），仓库里已有的编排（`ops/observability`、`ops/openbao`、`ops/ai-gateway`）现网在用，不搬不改。
- 9 个服务在服务器上的部署是同级目录 `ops/compose/services/`：同一个镜像、由 `provision_env.py service-env` 按服务裁出的环境文件、`ops/openbao/enroll_service.py` 登记的身份目录，接替各仓库里的旧 `deploy.sh`。

离线：`bootstrap.py images save` 按 `images.lock` 的摘要把镜像导出成文件，`images load` 在目标机导入，导入后按 `images.lock` 里记的镜像 ID 核对内容。有的镜像存储在导入后不保留仓库摘要（第六节第 3 条），所以 `images load` 另外生成一份只改镜像引用的覆盖文件，`up` 见到它就自动叠加。NAS 拉不到外部镜像仓库是已经发生过多次的事。

## 四、验证

| 要证明的 | 怎么证明 |
|---|---|
| 地址只在一处 | 模板守卫用例（先红后绿）；`verify_configuration.py` |
| 收拢没有改值 | 生效值逐键比对（上文）；统一重启前后的全链路对照 |
| Linux 服务器能从零初始化 | utils 的 CI：全新执行器上 `init` → `up` → `env-file` → 置备 → 渲染发布 → 读回 |
| 服务连得上这套中间件 | kellen-workspace 的 kind 端到端改为连这套 Compose 起的中间件（取代原设计里“集群内另起一次性中间件”） |
| 没有集群的服务器也能跑服务 | 同一条工作流的 `server` 任务：`ops/compose/services/` 在执行器上起服务（AppRole 取证）并冒烟 |
| NAS 这一种 | 只读对照：仓库定义与现网在服务、镜像、挂载点、环境变量键名上逐项一致；不重建现网 |
| 没有写死的地址 | 合入前扫全部新增行的 IP 字面量与本机路径；另扫 9 个服务主资源目录里的字面地址 |

## 五、美联踩过的坑与这里的对策

来源是维护者知识库“美联”空间的部署记录（12 页，一次性检索，出处见台账）。只列与这套系统对得上的：

| 那边的现象与根因 | 这里怎么防 |
|---|---|
| 换环境漏改地址：散在各份配置，有的还局部覆盖共享值 | 共享地址表 + 守卫用例；进程级别只剩 Nacos 一个地址 |
| 新建分支后十个仓仍指旧命名空间：写在各仓默认值里 | 命名空间、地址都没有默认值，仓库里不写环境名（环境隔离设计） |
| 模板改好了现场仍是旧值：模板、现场 Nacos、进程内配置是三回事 | 渲染结果与远端逐项比对；没有“只存在于远端”的值；发布后读回，改连接类配置一律重启 |
| 迁移后服务起不来：脚本把真值换成占位符，有一个没默认值 | 渲染缺键直接失败并点名；发布前把新旧两边的 `${}` 全部展开后逐键比对，零差异才发 |
| 直接恢复 Nacos 数据库后多数配置读空 | 不恢复数据库，一律经接口发布，逐份读回且内容非空 |
| 集群里 Redis 端口读成一串地址：平台注入的同名环境变量盖过配置 | chart 设 `enableServiceLinks: false`，静态检查断言它 |
| 容器绕公网域名访问自家页面，每个连接卡约 30 秒 | 地址表按用途分键（服务访问的、浏览器访问的不合并）；Compose 留 `EXTRA_HOSTS` 参数把对外域名指到内网入口 |
| 注册健康却调不通：注册的地址调用方到不了 | 同一台服务器上 9 个服务在同一个 Compose 网络；跨机器部署时必须给 `DUBBO_IP_TO_REGISTRY`，README 写明，这一版不验证跨机 |
| 同一条构建命令打出别的环境的镜像：Dockerfile 写死 profile | 镜像里不设 `APP_ENV`；Compose 与 chart 把它列为必填，缺了不启动 |
| 新装的中间件比客户端要求的旧 | `images.lock` 锁版本与摘要；`bootstrap.py status` 报每个中间件的实际版本与锁定版本是否一致 |
| Seata 报缺事务组：服务端与客户端读的不是同一份配置 | 事务组名由环境名派生，服务端映射与客户端配置来自同一份参数文件；CI 里实跑一次全局事务 |
| 两台机器时钟差约 6 分钟，签名过期，报“认证服务不可用” | `bootstrap.py up` 与 `status` 比对本机与中间件响应头的时间，差 30 秒以上报错，不放宽签名校验 |
| 首页文件权限 0600，进程读不到 | 初始化文件由一次性任务写进卷并设好属主与权限，不靠拷贝时的权限 |
| 换了密钥不生效：客户端启动时就固定配置 | README 的“换私有值”步骤写明要重启哪些服务 |
| 换对象存储后公网签名入口是空的 | 内外两个入口是存储控制台里的两个字段；搬迁清单里单列一条 |

没有对应记录、只能靠自己验证的：离线镜像包、回滚演练，以及 PostgreSQL、RocketMQ、Keycloak、OpenBao 的部署（那边用的是 MySQL、RabbitMQ）。

照搬的做法：地址集中、逐键写用途；发布带旧值防覆盖、先备份、后逐项读回；同一个包靠环境变量换环境；新环境首次启动先关掉对外发送（短信、邮件、推送）类开关；验收分构建、配置、运行、链路几层，HTTP 200 不算通过。

## 六、主流依据

2026-12-25 查证，逐条读了原文；每条后面是读到的出处。没读到原文的单列在本节末尾，不当依据。各中间件官方镜像自己的环境变量、初始化与健康检查做法另行查证，写在中间件目录的 README 里，不放在这一节。

### 1. 主流自托管项目怎么交付

| 项目 | 参数文件 | 私有值 | 初始化与迁移 | 离线 | 启动顺序与健康 |
|---|---|---|---|---|---|
| Sentry | `.env`（有 `.env.custom` 就整体替代），应用配置另有两个文件 | 是占位值时由安装脚本生成 | `install.sh` 里跑迁移，升级就是重跑 | 不提供离线包，建议另一台机器构建后 `docker save`/`load` | `service_healthy`，装完 `up --wait` |
| Supabase | `docker/.env` | 模板带默认值并要求首次启动前全改，脚本生成；带 `--update-env` 重跑会直接覆盖 | 库脚本挂进数据库镜像的初始化目录，只在空数据目录执行 | 指南没提 | 各服务等数据库 `service_healthy`，`up -d --wait` |
| Dify | `docker/.env` 只放必须手填的，默认值在 `docker/envs/` | 留空则首次启动生成并保存；个别口令带默认值 | 容器启动时自动迁移，用锁防并发 | 社区版没提 | 数据库 `service_healthy`；一次性初始化容器 `service_completed_successfully` |
| Harbor | 单一 `harbor.yml` | 管理员与库口令手填（模板带默认值），内部密钥由 `prepare` 生成，已有就复用 | 改配置后重跑 `prepare`/`install.sh` | 有含镜像的离线安装包，`install.sh` 里 `docker load` | 健康检查写在镜像里 |

出处：Sentry [配置](https://develop.sentry.dev/self-hosted/configuration/)、[总页](https://develop.sentry.dev/self-hosted/)、[releases](https://develop.sentry.dev/self-hosted/releases/)、[compose](https://raw.githubusercontent.com/getsentry/self-hosted/master/docker-compose.yml)；Supabase [指南](https://supabase.com/docs/guides/self-hosting/docker)、[.env.example](https://raw.githubusercontent.com/supabase/supabase/master/docker/.env.example)、[compose](https://raw.githubusercontent.com/supabase/supabase/master/docker/docker-compose.yml)；Dify [安装页](https://docs.dify.ai/en/self-host/quick-start/docker-compose)、[.env.example](https://raw.githubusercontent.com/langgenius/dify/main/docker/.env.example)、[compose](https://raw.githubusercontent.com/langgenius/dify/main/docker/docker-compose.yaml)；Harbor [harbor.yml](https://goharbor.io/docs/latest/install-config/configure-yml-file/)、[安装包](https://goharbor.io/docs/latest/install-config/download-installer/)、[install.sh](https://raw.githubusercontent.com/goharbor/harbor/main/make/install.sh)、[重配置](https://goharbor.io/docs/latest/install-config/reconfigure-manage-lifecycle/)。

对这份设计的含义：

- 四家都是“一份参数文件、一个安装脚本、Compose”，与这里的“服务器参数文件、`bootstrap.py`、`compose.yaml`”同形，不需要另选工具。
- 私有值由脚本生成、已经有就不动（Harbor 的做法；Supabase 重跑会覆盖是反例）。这里 `init` 遇到已有的参数文件就不覆盖。
- 四家里三家的模板带默认口令，再在文档里提醒要改。这里不带任何默认口令，空着的私有值一律随机生成。
- 初始化做成一次性容器、用“成功结束”作依赖条件（Dify）。这里每个初始化任务都是这个形态，可重复执行。
- 离线只有 Harbor 给了含镜像的包，Sentry 建议 `save`/`load`。这里 `images save|load` 走同一条路。

### 2. Compose 的能力与最低版本

| 能力 | 最低版本 |
|---|---|
| `profiles` | 1.28.0 |
| `depends_on` 的 `service_healthy` / `service_completed_successfully` | 1.10.0 / 1.29.0 |
| `${VAR:?提示}`（缺了就报错并点名） | 1.19.0 |
| `up --wait` | 2.1.1 |
| `include` | 2.20 |
| `configs` 的 `content`（可用变量） | 2.23.1 |
| `env_file` 的 `required: false` | 2.24.0 |

出处：[v1 CHANGELOG](https://raw.githubusercontent.com/docker/compose/v1/CHANGELOG.md)、[v2.1.1](https://github.com/docker/compose/releases/tag/v2.1.1)、[include 博文](https://www.docker.com/blog/improve-docker-compose-modularity-with-include/)、[configs](https://docs.docker.com/reference/compose-file/configs/)、[env_file](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/)、[插值](https://docs.docker.com/reference/compose-file/interpolation/)。

一个坑：一次性容器如果没有别的服务用 `service_completed_successfully` 依赖它，`up --wait` 会把它的正常退出报成失败（[start.go](https://raw.githubusercontent.com/docker/compose/main/pkg/compose/start.go)、[#10596](https://github.com/docker/compose/issues/10596)）。所以 `bootstrap.py up` 用 `up -d` 起，再自己逐个核对：常驻服务全部健康、一次性任务全部以 0 退出，才返回。

`bootstrap.py` 启动前核对目标机的 Compose 版本，低于实际用到的能力所需的最低版本就报错并说明要哪个版本；`compose.yaml` 只用上表里的能力，不用仍属实验的顶层 `jobs`。

### 3. 离线交付镜像

- `docker save`/`load` 打成文件走介质，适合完全断网；可用 `--platform` 限定架构（[save](https://docs.docker.com/reference/cli/docker/image/save/)、[load](https://docs.docker.com/reference/cli/docker/image/load/)）。
- 按摘要引用（`名字@sha256:…`）保证各环境用同一个镜像（[image 格式](https://docs.docker.com/reference/compose-file/container-spec/)）。
- 坑：经典镜像存储下 `save`/`load` 之后仓库摘要会丢，containerd 存储能保住；后者从 Engine 29 起只在全新安装时默认启用（[moby#22011](https://github.com/moby/moby/issues/22011)、[containerd 存储](https://docs.docker.com/engine/storage/containerd/)）。
- 目标环境有内网仓库时，`skopeo copy --all --preserve-digests` 或 `crane copy` 在仓库之间复制并保住摘要（[skopeo](https://raw.githubusercontent.com/containers/skopeo/main/docs/skopeo-copy.1.md)、[crane](https://github.com/google/go-containerregistry/blob/main/cmd/crane/doc/crane_copy.md)）。

对这份设计的含义：`compose.yaml` 按“版本加摘要”引用镜像；离线导入的机器上摘要可能已经丢了，所以 `images load` 导入后按 `images.lock` 里记的镜像 ID 核对内容，再生成一份只改镜像引用的覆盖文件（引用改成“名字加版本”），`up` 见到这份文件就自动叠加。有内网仓库的环境改用仓库间复制，不走这条路。

### 4. 用 Compose 做生产部署与多环境

官方文档把单机 Compose 列为生产部署方式；多环境的三个手段各有定位：`-f` 叠加改服务定义，`--env-file` 换取值，`profiles` 按场景只启一部分（[production](https://docs.docker.com/compose/how-tos/production/)、[merge](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)、[env-file](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/)、[profiles](https://docs.docker.com/compose/how-tos/profiles/)）。

这里两种主机只用后两个手段（一份 `compose.yaml`、各自的参数文件、可选分组用 `profiles`），不为主机类型各写一份叠加文件；`-f` 只用在上一条的离线镜像引用上。

### 5. Nacos 与 Spring Cloud Alibaba

- Nacos 3.x 的 Open API 只能读配置；发布走 Admin API（`POST /nacos/v3/admin/cs/config`，带鉴权）（[open-api](https://nacos.io/en/docs/latest/manual/user/open-api/)、[admin-api](https://nacos.io/en/docs/latest/manual/admin/admin-api/)）。这里的发布工具走的就是管理端，带旧值防覆盖并逐份读回。
- `spring.config.import` 可以列多条 `nacos:` 来源；不带 `optional` 时拉取失败就启动失败；后导入的优先（[Spring Cloud Alibaba](https://sca.aliyun.com/en/docs/2025.x/user-guide/nacos/advanced-guide/)、[Spring Boot 外部化配置](https://docs.spring.io/spring-boot/reference/features/external-config.html)）。
- 一份 dataId 引用另一份里的 `${custom.*}`：没有找到明说可以这样用的官方说明。Spring Boot 文档说配置值经过 `Environment` 过滤、可以引用先前定义的值，Spring Framework 文档说占位符按整个 `Environment` 解析（[Environment](https://docs.spring.io/spring-framework/reference/core/beans/environment.html)），由此推断可行。这一条的证据是本项目自己的：现网一直这样用，每次启动的闸门都核对“没有解不开的占位符”，统一重启前后各跑一遍全链路对照。

### 6. 十二要素的“配置”

配置指各个部署之间可能不同的一切；放在环境变量里，与代码严格分开；检验标准是代码库能不能随时公开而不泄露凭据；不在代码里按“环境”给配置分组，每个部署各管各的（[12factor](https://12factor.net/config)）。

这里的两份参数文件都在部署一侧、每个部署各一份、不进仓库；仓库里没有按环境命名的配置组，环境名本身也是参数。仓库是公开的，检验标准天天在用。

### 没读到原文、不当依据的

Supabase 各服务自己的迁移机制；Dify 社区版的离线文档（没找到）；Compose 顶层 `name:` 与 `secrets` 的 `environment` 来源各从哪个版本开始支持；明说“可以跨 dataId 引用占位符”的官方说明。

## 七、执行者定的事

见台账 `Ruling B-36` 起：进程环境变量是合同；中间件定义进 utils 且 NAS 现网不重建；地址表补全进第一批；网关对外地址与管理台来源不再带 localhost 缺省；核心七个从零验证、其余只登记。
