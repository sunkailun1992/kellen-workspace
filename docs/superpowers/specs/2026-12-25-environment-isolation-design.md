# 环境隔离：环境名参数化与测试环境（设计）

- 日期：2026-12-25（新加坡时间）
- 状态：维护者 2026-12-24 23:07 要求把升级路线剩下的两项做完，23:13 明确“不要询问了，直接完成”。本稿不等逐项确认；执行会话自己定的选择都列在“执行者定的事”，做错的代价写在旁边。实施计划：`docs/superpowers/plans/2026-12-25-environment-image-k8s.md`（三份设计稿共用一份）
- 已定：2026-12-08 22:5x 维护者批准 6 阶段之外四个缺口的顺序：容器化集成测试 → 服务间熔断限流 → 环境隔离 → 镜像交付与 k8s。本稿是第三项，做法沿用当时写下的“先做软隔离：在现有中间件上加一个长期的测试环境，把 `utils/ops/github-dev/` 改成按环境参数化；同一个构建产物换环境配置运行；强隔离等 k8s”。
- 配套：第四项见 `2026-12-25-image-delivery-and-k8s-design.md`，它的部署清单按本稿的环境契约取名。
- 前情：12-08 的主流调研记在 LLM-Wiki `个人区/编程/wiki/queries/2026-12-08-个人Java补一轮兼容性实测与6阶段外缺口主流调研记忆.md`。

> 修订（2026-12-25 10:07，新加坡时间）：维护者改定——Nacos 的地址、命名空间、账号、口令写回各服务三个 profile 的引导配置当缺省值（dev 连 `github-dev`、test 连 `github-test`、prod 连 `github-prod`，同名变量可以覆盖）。本稿“服务不认 dev、引导配置不带默认值”这一条（原则 3、引导配置一节与“执行者定的事”第 2 条）到此为止；环境名参数化、每个 profile 只连自己的环境、部署时用变量选环境这几点不变。现行写法以 utils 的 `docs/ai-coding/ENVIRONMENT_CONFIG_SPEC.md` 为准。

## 意图

现在只有一个环境 `github-dev`，这个名字写死在 Nacos 模板、发布脚本、Terraform、服务的引导配置和启动脚本里。后果有三个：

- 建不出第二个环境，升级演练只能碰开发数据。
- `test`、`prod` 两个 Spring profile 启动后连的是 dev 的命名空间。
- 部署到 k8s 时没法按环境取名。

做完以后，环境名是一个参数，库名、域名、信任域这些名字都由它按约定派生。同一个 jar 或镜像，换一份环境配置就跑在另一个环境里。建一个新环境是跑一组脚本，一个环境的账号读不到另一个环境的配置和数据。

## 背景：现在写死环境名的地方

| 位置 | 写死的内容 |
|---|---|
| 9 个服务的 `application-{dev,test,prod}.yml`（27 份） | 变量名带 `DEV`（`GITHUB_NACOS_DEV_SERVER_ADDR`、`GITHUB_NACOS_DEV_NAMESPACE`）；三个 profile 的命名空间默认值都是 `github-dev` |
| `utils/ops/github-dev/`（目录名本身） | 唯一的运维即代码目录，名字就是环境 |
| Nacos 模板 21 个 | 头注释的 `namespace：github-dev`；库名 `github_dev_<服务>`；Dubbo 应用名与分组；RocketMQ 主题与消费组；Seata 事务分组；向量集合与索引名；观测标签 `environment: github-dev`；信任域 `trust-domain: github-dev` |
| `catalog.json`、`retired-dataids.json` | `"namespace": "github-dev"` 与说明文字 |
| `GithubNacosConfigSync.java` | 命名空间写死 `github-dev` |
| `render_nacos.py`、`sync_nacos.py`、`start_service.py`、`maintain_nacos_catalog.py`、`verify_configuration.py` | 私有环境文件固定 `dev.env`；校验规则写死 `github-dev`；启动入口固定 `APP_ENV=dev` 与命名空间 |
| Keycloak Terraform | 域名 `github-dev`（资源名 `keycloak_realm.github_dev`）；回调地址写死 `localhost:7100`、`localhost:8000`；`master.tf` 管的是整个实例 |
| OpenBao Terraform | `locals.trust_domain = "github-dev"`；认证方式只有证书、AppRole、维护者登录 |
| kellen-workspace `observability_runtime.py` 等 | 校验并写死 `GITHUB_NACOS_DEV_NAMESPACE=github-dev`、`deployment.environment.name=github-dev` |

Java 源码里的 `github-dev` 只出现在注释和测试里，没有当默认值用，不用改行为。

公开仓库里没有建库、建 Nacos 账号的代码，新环境的这些步骤现在靠手工。

## 目标

1. 环境名只在一处给出，其余名字按约定派生。模板、脚本、Terraform、服务配置里不再出现具体环境名。
2. dev 不变。环境名参数化不改 dev 的 Nacos 渲染结果；同一批里的地址表补全（见《快速部署设计》第二节）另改 6 份 dataId 的写法，生效值不变。Keycloak Terraform 计划无变更，9 个服务重启后全链路对照通过。
3. 服务不认 dev。引导配置只读不带环境名的变量，缺值就启动失败，不回落到任何环境。
4. 建新环境脚本化、幂等。CI 每次从零建一个 `github-ci` 环境并在上面装起全部服务（见第四项设计稿的 kind 验证）。
5. 隔离能验证：一个环境的应用账号读不到另一个环境的配置，库角色连不上另一个环境的库，一个环境签的令牌在另一个环境被拒。
6. NAS 上有一个长期的 `github-test`（软隔离，共用中间件实例）。

## 非目标

- 强隔离（每个环境一套中间件或独立集群）。按本稿的契约可以做，部署形态见第四项设计稿。
- 改 dev 现有资源的名字。库名、主题名、Redis 库号都不动。
- 生产环境。本轮不建 `github-prod`。
- admin-web 的多环境构建与部署。
- 自动把代码部署到某个环境（CD）。Git 分支仍然不代表环境。
- 观测栈按环境拆分。Prometheus、Grafana、Collector 仍是一套，环境是一个标签。

## 环境契约

环境名：小写字母开头，只含小写字母、数字、连字符，最长 32 个字符，例如 `github-dev`、`github-test`、`github-ci`。它同时要当 Nacos 命名空间 ID、SPIFFE 信任域、Keycloak 域名、DNS 标签和 k8s 命名空间，所以取这几样的交集。

由环境名派生三种写法：

| 写法 | 例 | 模板里的记号 |
|---|---|---|
| 原样 | `github-test` | `${FLEET_ENV}` |
| 连字符换下划线 | `github_test` | `${FLEET_ENV_UNDERSCORE}` |
| 全大写加下划线 | `GITHUB_TEST` | `${FLEET_ENV_UPPER}` |

各类资源的名字：

| 资源 | 约定 | dev 现值（不变） |
|---|---|---|
| Nacos 命名空间 | `<环境>` | `github-dev` |
| Nacos 应用账号 | `<环境>-app`，只能读写本命名空间，对 `FLEET_SECURITY` 分组只读 | `github-dev-app` |
| 信任域（SPIFFE） | `<环境>` | `github-dev` |
| Keycloak 域 | `<环境>` | `github-dev` |
| PostgreSQL 库与同名角色 | `<下划线>_<服务>`，角色只能连自己的库 | `github_dev_user` 等 8 个 |
| Dubbo 应用名、注册分组 | `<环境>-<服务>`、`<大写>_DUBBO` | `github-dev-user`、`GITHUB_DEV_DUBBO` |
| RocketMQ 主题、消费组、账号 | `<环境>-…` | `github-dev-…` |
| Seata 事务分组 | `<下划线>_tx_group` | `github_dev_tx_group` |
| 向量集合、日志索引 | `<下划线>_rag`、`<下划线>_request_log` | `github_dev_rag` 等 |
| 观测标签 `environment` | `<环境>` | `github-dev` |
| Redis 逻辑库 | 派生不了，写在该环境的私有环境文件里（`GITHUB_REDIS_DATABASE`）；共用实例时各环境不同号 | 12 |
| 私有环境文件 | `~/.config/kellen-github/<环境名去掉开头的 github->.env` | `dev.env` |

Spring profile 与环境名分开给。profile（`APP_ENV`：`dev`、`test`、`prod`）决定导入哪些配置，现在唯一的差别是 dev 多导入本地灰度；环境名决定连哪个命名空间。CI 用 `APP_ENV=test` 加环境名 `github-ci`，就是为了证明两者没有绑在一起。

## 做法

### 1. Nacos 模板

把模板、`catalog.json`、`retired-dataids.json` 里的 `github-dev`、`github_dev`、`GITHUB_DEV` 全部换成上面三个记号，注释里的也换。

渲染器在原有步骤之前加一步：把这三个记号按 `--env` 整篇替换。这一步不读私有环境文件，值只由环境名算出。之后的步骤不变：只替换 YAML 标量里的 `${GITHUB_*}`，`GITHUB_KEYCLOAK_` 开头的留给运行时。

三个记号不以 `GITHUB_` 开头，有两个原因。原有的替换规则碰不到它们，两步互不干扰；GitHub Actions 自己有一个叫 `GITHUB_ENV` 的变量，避开它。私有环境文件里不许出现这三个名字。渲染结果里还留着 `${FLEET_ENV` 就报错，发布工具见到也拒绝发布。

dev 不变的证明分两层，都只输出键名、计数与是否一致，不显示值：

- 按 `github-dev` 渲染新模板，与现网远端逐份比原文。没被地址表补全碰到的 15 份逐字节相同，不用重新发布。
- 地址表补全改了写法的 6 份（`reuse-configuration.yaml`、`gateway-spring.yaml`、`ai-agent-spring.yaml`、`mcp-spring.yaml`、`rag-spring.yaml`、`fleet-security-policy.yaml`），按服务把新旧两边的占位符全部展开后逐键比生效值：除地址表与策略里新增的键以外必须全部相同，才发布。

### 2. 渲染、发布与校验工具

- `render_nacos.py`、`sync_nacos.py`、`maintain_nacos_catalog.py` 加 `--env`。只读操作缺省 `github-dev`；带 `--publish`、`--apply` 的写操作必须显式给，免得想发测试却发到开发。
- 私有环境文件缺省按环境名取（见契约表），仍可用 `--env-file` 指定。
- 渲染目录改为 `nacos-rendered/<环境>/<分组>/`。
- `GithubNacosConfigSync.java` 的命名空间由参数给，日志里的前缀跟着变。
- `start_service.py` 加 `--env` 与 `--profile`，不再固定 dev。
- `verify_configuration.py` 改为核对：模板与目录清单里没有具体环境名；按 `github-dev` 渲染后原有各项检查照过；按另一个环境名渲染后找不到任何 dev 的名字；9 个服务三个 profile 的引导配置都是下一小节的写法。

### 3. 服务引导配置

三个 profile 文件都保留，`application.yml` 不动。两行改成：

```yaml
custom:
  nacos-ip: ${GITHUB_NACOS_SERVER_ADDR}
  namespace: ${GITHUB_NACOS_NAMESPACE}
```

- 两个变量都没有默认值，缺了就启动失败。
- `GITHUB_NACOS_DEV_SERVER_ADDR`、`GITHUB_NACOS_DEV_NAMESPACE` 退役，不留别名。留别名等于留着“按环境名给变量分组”的写法，以后每加一个环境就多一组变量。
- 本地灰度仍只在 dev profile 导入。
- 各服务仓库根目录的私有引导文件 `config/application-dev.yml`（不进 Git）里有这两个旧键，在统一重启那一刻用脚本改名：先备份，只改键名不碰值，新键已存在就停下报告，不猜哪个对。`dev.env` 同样处理；地址表补全要用到的几个新输入键也在这一步补进 `dev.env`，值取现网远端的生效值，过程只显示键名。
- 已知边界不变：变量给了空串时 Spring 不报错。地址为空会让 Nacos 客户端去连本机，命名空间为空会落到 `public`；应用账号对 `public` 没有权限，必需导入读不到，启动仍会失败。k8s 部署清单另外做非空校验。

### 4. kellen-workspace

`observability_runtime.py`、`service_runtime_environment.py`、`manage-observed.py`、`acceptance_core.py` 与它们的测试跟着改变量名。本机 IDEA 入口仍只服务 dev：环境名取 `github-dev`、`APP_ENV=dev`，这一条保留为显式的检查，其它环境走 Jar 入口或 k8s。CI 调 `verify_configuration.py` 的路径跟着目录改名。

### 5. 目录

`utils/ops/github-dev/` 去掉环境名这一层，内容上移到 `utils/ops/`：`nacos/`、`keycloak/`、`openbao/`、`observability/`、`rustfs/`、`ai-gateway/`、`scripts/`、`tests/`。第四项设计稿在同一层加 `image/` 与 `k8s/`。

引用旧路径的地方一并改：utils 自己的文档与工作流、9 个服务的文档与 CI、kellen-workspace 的 CI 与脚本、本机私有工具（先打包备份再替换，统一重启时做）。不留软链接，留了就一直是两个名字。

### 6. Keycloak Terraform

- 域名改成变量 `realm`，没有默认值。资源名 `keycloak_realm.github_dev` 改成 `keycloak_realm.this`，用 `moved` 块接住，dev 的状态不重建。
- 网关与管理页的回调地址、允许来源改成变量，dev 的取值与现在相同。
- `master.tf` 管的是整个 Keycloak 实例（管理客户端与维护者账号），加开关 `manage_master`，只在一个环境的状态里打开（dev）。共用实例上的第二个环境不重复管它。
- 每个环境一份状态、一份变量文件，都在 Git 外。私有包装 `kc_terraform.py` 加 `--env`。
- 验收：对 dev 跑 `plan -detailed-exitcode`，结果必须是 0（无变更）。

### 7. OpenBao Terraform

- `locals.trust_domain` 改成取变量 `trust_domain`，没有默认值。其余资源本来就引用这个 local，地址和属性都不变。
- 加三个开关：`enable_approle`（缺省开）、`enable_oidc_admin`（缺省开）、`enable_kubernetes_auth`（缺省关，第四项设计稿用）。前两个现有资源改成带 `count`，用 `moved` 块接住。
- 加变量 `namespace`（缺省空，即根）。共用一个 OpenBao 实例的第二个环境放在自己的命名空间里，挂载点名字不用变；独立实例的环境用根。服务端加配置项 `fleet.security.identity.openbao.namespace`，登录和签发请求带上命名空间头。
- 每个环境各有自己的根证书和信任域，不共用根。
- dev 的 OpenBao 只有维护者本人登录后才能跑 Terraform，本轮不对它执行任何变更。改动后的首次 `plan` 由维护者跑一次确认无变更（命令写在上线步骤里）。CI 里用同一套 Terraform 对一个全新的 OpenBao 建 `github-ci`，证明模块本身可用。

### 8. 新环境置备

新增 `ops/scripts/provision_env.py`，每个子命令都幂等、都有 `--dry-run`，输出只有名字与状态：

| 子命令 | 做什么 |
|---|---|
| `init-env-file` | 按公开的键清单生成该环境的私有环境文件：口令随机生成；共用中间件时用 `--share-infra-from` 从另一个环境文件抄地址类的键（按键名清单，不显示值） |
| `nacos` | 建命名空间、应用账号、角色与权限（本命名空间读写，`FLEET_SECURITY` 分组只读） |
| `postgres` | 输出建库建角色的 SQL（8 个库，同名角色，收回 `PUBLIC` 的连接权限），经标准输入交给调用方指定的 `psql` 命令执行，口令不进命令行 |
| `names` | 列出该环境派生出来的各类名字 |
| `rocketmq` | 输出该环境要建的主题、消费组、账号的 `mqadmin` 命令行，供初始化任务照着加 |
| `service-env` | 按服务裁出进程要的环境变量（服务器上 Compose 用的 `env_file`，或 k8s 的 Secret 与 values），管理员口令不进去 |

配置发布仍用 `render_nacos.py` 加 `sync_nacos.py --publish`；Keycloak、OpenBao 用各自的 Terraform。仓库里那份 Compose 起的 RocketMQ 与现网一样关自动建主题、开鉴权，主题与账号由 `bootstrap.py provision` 在容器里建；NAS 现网的由维护者加进初始化任务，本轮不自动化。

### 9. NAS 上的 `github-test`

软隔离，共用现有中间件实例：

| 中间件 | 怎么分开 | 谁做 |
|---|---|---|
| Nacos | 命名空间 `github-test`、应用账号 `github-test-app` | 脚本，无人值守 |
| PostgreSQL | 8 个库 `github_test_<服务>` 与同名角色 | 脚本，无人值守 |
| Keycloak | 域 `github-test`（另一份 Terraform 状态） | 脚本，无人值守 |
| Redis | 逻辑库 13 | 写进 `test.env` |
| Seata | 事务分组 `github_test_tx_group`（客户端侧名字，共用 TC） | 模板 |
| RocketMQ | `github-test-…` 的主题、消费组、账号 | 维护者：加进 `orb-rocketmq-init` 后重跑 |
| OpenBao | 命名空间 `github-test`，里面一套独立的 PKI 与信任域 | 维护者：管理登录后跑 Terraform 与中间证书签名 |

先在 CI 里用同一套脚本从零建出 `github-ci`，脚本跑通了再对 NAS 执行。对 NAS 的动作都是新增，不改 dev 的任何资源；撤销办法写在“回滚”。

本机不把 9 个服务切到 test 再起一套。整套服务在新环境里启动的证明放在 CI 的 kind 里。

## 做法对比

| 做法 | 说明 | 取舍 |
|---|---|---|
| A. 一套模板加环境参数（选） | 发布时按环境名渲染 | 一处改动对所有环境生效；dev 不变可以逐字节证明 |
| B. 每个环境复制一份目录 | `ops/github-test/` 照抄 | 最省事，但两份会各改各的，环境越多越乱 |
| C. 运行时占位符 | Nacos 里各环境内容相同，环境名由进程环境给 | 注释里的环境名没法对；库名要下划线写法，得再加变量；口令本来就得按环境分开发布，省不掉渲染 |

## 主流依据

下面各条是 2026-12-24 至 25 读官方页面后的转述，不是原文；括号里是页面标的版本或日期。没读到原文的列在最后，不当依据。

| 本稿的做法 | 依据 | 来源 |
|---|---|---|
| 同一个构建产物换配置跑在不同环境，配置不进制品 | 十二要素 III：各次部署之间会变的都算配置，与代码严格分开，推荐放环境变量。V：构建、发布、运行三阶段分开，发布是构建加上该次部署的配置 | https://12factor.net/config ；https://12factor.net/build-release-run （2017；`next` 分支 2025 年改写后要点仍在） |
| 不按环境名给变量分组（退役 `GITHUB_NACOS_DEV_*`） | 十二要素 III 反对把配置按开发、测试、生产这类环境名成组，要求每次部署独立管理 | 同上 |
| 测试环境与开发环境用同一种、同一版本的中间件 | 十二要素 X：各环境的后端服务种类与版本尽量一致 | https://12factor.net/dev-prod-parity |
| 先做逻辑隔离，不要求物理分开 | NIST SP 800-53 Rev.5：CM-4(1) 要求变更进入运行环境前先在独立测试环境分析影响，该环境可以物理分开也可以逻辑分开，只做逻辑分离时由组织确定机制强度；CM-2(6) 要求开发测试环境的基线与运行环境分开管理，不一定要独立的物理环境；SA-3(1) 要求预生产环境按风险保护 | NIST OSCAL 目录 5.2.0：https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov/SP800-53/rev5/yaml/NIST_SP-800-53_rev5_catalog.yaml |
| 各环境各用各的账号与口令 | OWASP CI/CD 十大风险 CICD-SEC-6：不在多个场景共用一套凭据，优先用临时凭据。OWASP SAMM 安全部署 B 流 1 级：非生产环境拿不到生产机密 | https://owasp.github.io/www-project-top-10-ci-cd-security-risks/CICD-SEC-06-Insufficient-Credential-Hygiene ；https://owaspsamm.org/model/implementation/secure-deployment/stream-b/ |
| Nacos 按环境分命名空间，应用账号按命名空间授权 | Nacos 文档：命名空间是租户级隔离单位，分开开发测试与生产是常见用途；官方电子书与博客对单租户多环境的建议是每个环境一个命名空间。鉴权是用户、角色、权限三层，资源写法 `<命名空间>:<分组>:<类型>/<名字>`，动作 `r`、`w`；按命名空间授权的写法 `<命名空间>:*:*` 读自源码 | https://nacos.io/docs/latest/concepts/ （3.3）；https://nacos.io/docs/ebook/szf3gh/ ；https://nacos.io/docs/latest/plugin/auth-plugin/ ；源码 `NewPermissions.js`、`AbstractCheckedRoleService.java`（develop 分支） |
| Nacos 鉴权只当防误用的一层，后面还有库角色和服务身份 | Nacos 文档自己说明默认鉴权主要防误用，不是防恶意攻击的强鉴权；权限缓存开着时变更约 15 秒生效 | https://nacos.io/docs/latest/manual/admin/auth/ （3.3） |
| 每个环境一个 Keycloak 域 | Keycloak 文档：域之间互相隔离，各自管理和认证自己的用户；master 域只用来建和管其它域 | https://www.keycloak.org/docs/latest/server_admin/ （26.8.4） |
| Terraform 不用 workspaces 分环境，每个环境各有状态 | HashiCorp 文档：CLI workspaces 共用一个后端，不适合需要各自凭据与访问控制的部署；替代做法是公共部分做成模块、每个部署用单独的根配置与后端。风格指南建议每个环境一个目录、各有状态文件。OpenTofu 说法相同 | https://developer.hashicorp.com/terraform/cli/workspaces ；https://developer.hashicorp.com/terraform/language/style ；https://opentofu.org/docs/cli/workspaces/ |
| 每个环境自己的信任域和根 | SPIFFE 概念文档与联邦规范：安全要求不同的环境建议放进不同信任域，例子就是预发与生产；每把签发密钥只用于一个信任域，跨域复用会削弱隔离 | https://spiffe.io/docs/latest/spiffe-about/spiffe-concepts/ ；`SPIFFE_Federation.md` 第 3 节、`SPIFFE_Trust_Domain_and_Bundle.md` 第 2 与 6.2 节（spiffe/spiffe 仓库 `standards/`） |
| 共用 OpenBao 实例时一个环境一个命名空间，里面一套自己的 PKI | OpenBao 文档：每个命名空间有自己的机密引擎、认证方式、策略、身份与令牌。PKI 建议一个挂载只放一个签发者，多个 CA 用多个挂载 | https://openbao.org/docs/concepts/namespaces/ （2.7.x）；https://openbao.org/docs/secrets/pki/considerations/ |
| PostgreSQL 每个环境每个服务一个库、一个角色，收回 `PUBLIC` 的连接权限 | PostgreSQL 18 文档：互不相关的项目放在一个实例时建议分库并调整授权；库默认给 `PUBLIC` 授予 `CONNECT` 与 `TEMPORARY`，属主可以收回；角色对整个实例有效 | https://www.postgresql.org/docs/18/manage-ag-overview.html ；https://www.postgresql.org/docs/18/ddl-priv.html ；https://www.postgresql.org/docs/18/database-roles.html |
| Redis 按库号分只算弱隔离，写进已知边界 | Redis 文档：逻辑库只是一种命名空间，所有库在同一个持久化文件里，不该用来在一个实例里跑互不相关的应用；ACL 没有可靠的按库授权（`-select` 那种写法 7.0 起弃用） | https://redis.io/docs/latest/commands/select/ ；https://redis.io/docs/latest/operate/oss_and_stack/management/security/acl/ |
| 强隔离留给独立实例或独立集群 | Kubernetes 多租户文档：命名空间隔离开销小，但管不到集群级资源；独立集群隔离最强、成本最高；软硬之间是连续的程度 | https://kubernetes.io/docs/concepts/security/multi-tenancy/ |

三处与依据不完全一致或依据不足，写明：

- OpenBao 的命名空间从 2.3.1（2025-06）才有，文档没有标稳定级别；2026 年有三条相关的安全修复，最近一条在 2.7.4。NAS 上现在是 2.7.3，用命名空间之前先升到 2.7.4 或更高。来源：https://openbao.org/community/release-notes/2-7-0/ ；https://github.com/openbao/openbao/releases
- HashiCorp 的建议是每个环境一个目录。本稿用同一套根配置，加每个环境自己的变量文件与状态文件，没有按环境分目录：各环境结构完全相同，环境清单也不该进公开仓库。状态和凭据都分开，隔离上等价，组织方式不同。
- Keycloak 按环境分域还是分实例，官方文档没有说法。本稿在共用实例上分域；强隔离时每个部署自己一个实例。

没读到原文、不当依据的：RocketMQ ACL 2.0 与命名空间的官方定位；NIST SP 800-218 的 PO.5.1；Keycloak master 域管理员对其它域的权限范围。

## 本地化部署怎么做

- 一次部署就是一个环境：一个环境名、一份私有环境文件、自己的一套中间件和自己的根证书。不依赖公有云。
- 置备脚本只用到中间件自己的管理接口和 `psql`，Terraform 的 provider 可以从内网镜像装（`.terraform.lock.hcl` 已锁版本与校验值）。
- 机密的初始交付：私有环境文件由发布流水线或维护者放到运维机上，权限 0600；服务拿到的只有自己那几项。服务身份的首次取证在 k8s 上改用平台证明，见第四项设计稿。
- 时间同步：证书 24 小时有效，各节点要对时，这一条与环境隔离无关，沿用服务身份设计稿的要求。

## 上线步骤

1. 各仓库从最新 `origin/main` 建短分支，本机验证命令全过，推分支看 CI。
2. 做 dev 不变的两项证明：模板逐字节比较；Keycloak `plan` 为 0。
3. 要重启才生效的改动（本稿、地址表补全、匿名探针、Kubernetes 取证）作为第一批合入 `main`，做一次统一重启：先跑全链路对照，停 9 个服务，取一份现网配置快照，主检出快进，私有文件改键名并补键、私有工具改路径，渲染并发布改了写法的 6 份 dataId，再启动、再跑全链路对照。镜像、chart、Compose 部署目录、置备脚本与 CI 不改运行中的服务，作为第二批随后合入，不为它再重启。
4. CI 的 kind 验证通过后，对 NAS 置备 `github-test` 里能无人值守的三项，做跨环境的反向验证。
5. 维护者做两步：OpenBao 的 `plan` 确认无变更；有空时补上 `github-test` 的 OpenBao 与 RocketMQ。

## 回滚

- 代码：各仓库 `main` 退回合入前的提交（记在台账里），私有文件与私有工具从备份恢复，再统一重启。
- dev 的 Nacos：环境名参数化不改渲染结果；地址表补全发布的 6 份 dataId，用发布前留的快照经 `sync_nacos.py --publish --previous` 发回去（把快照当候选、把这次渲染的目录当 `--previous`）。
- 代码（含 kellen-workspace）、私有文件、这 6 份 dataId 要同进同退。只把 Nacos 发回上一版而代码留在新版时，本机入口拿不到 Keycloak 签发地址，网关起不来；只退代码不退 Nacos 时旧版能读新内容，但地址表里多出的键没人用。
- NAS 上的 `github-test`：删命名空间与应用账号、删 8 个库与角色、`terraform destroy` 该域的状态。都只动 `github-test` 名下的东西。

## 验收

1. 模板、目录清单、脚本、Terraform、服务引导配置里搜不到 `github-dev`、`github_dev`、`GITHUB_DEV`（测试数据、历史文档和“dev 现值”示例除外，逐条列出）。
2. dev 的两层比对通过（15 份原文相同，6 份生效值除新增键外相同）；Keycloak `plan` 为 0。
3. 9 个服务本机测试、容器集成测试通过；缺 `GITHUB_NACOS_SERVER_ADDR` 时启动失败的用例通过；命名空间给错时起不来，由 CI 端到端里的反向用例证明（应用账号只对自己的命名空间有权限）。
4. 统一重启后全链路对照与重启前逐行相同，Prometheus 目标全部在线、无告警。
5. CI 从零建出 `github-ci` 并装起全部服务。
6. 反向验证：`github-test-app` 读 `github-dev` 的配置被拒；`github_test_user` 连 `github_dev_user` 被拒；`github-test` 域签的令牌调 dev 网关被拒。

## 已知边界

- Redis 共用实例时只按库号分，没有按库的权限控制，测试环境的服务拿着同一个口令。要更强就用独立实例。
- Seata 共用一个 TC，事务日志在一起，锁按数据源区分，互不影响。
- 观测栈共用，测试环境的服务不在 NAS 的 Prometheus 抓取清单里；以后接入时告警要按 `environment` 标签分开。
- `github-test` 在维护者补上 OpenBao 与 RocketMQ 之前不能跑 strict 模式的整套服务。
- 共用 OpenBao 实例的第二个环境还差一件事没有定：客户端只认 `spiffe://<信任域>/openbao` 加本环境的根，而一个实例的监听证书只能跟一个环境的根。给 `github-test` 配 OpenBao 之前要先选一种做法（给第二个环境单独开一个监听端口并配它自己的证书，或单独起一个实例）。

## 执行者定的事

维护者说了不要询问，下面这些没有问他。每条写了为什么，以及定错了要付的代价。

1. **模板记号叫 `${FLEET_ENV}` 一族，替换是解析 YAML 之前的整篇文本替换。** 为什么：`seata.yaml` 里环境名出现在映射的键上，只换标量值换不到；不以 `GITHUB_` 开头是为了不和原有的私有值替换、GitHub Actions 的 `GITHUB_ENV` 撞名。代价：模板直接看不出最终的名字，要看渲染结果。
2. **引导配置的两个变量都不带默认值，旧变量名不留别名。** 为什么：默认值就是“没给环境也能悄悄连上 dev”，正是本项要去掉的。代价：切换那一刻私有文件的键名必须同时改，漏改的服务起不来（启动即失败，不会带病运行）。
3. **`ops/github-dev/` 上移为 `ops/`，不留软链接，本机私有工具里的路径一起改。** 为什么：目录里已经不是某一个环境的东西；这一轮本来就要改这些仓库，一起改比以后再迁一次便宜。代价：私有工具的改动我只能按路径文本替换（先备份），替换后用它们的只读命令验证；别的会话或文档里记着旧路径的要跟着改。
4. **带发布、应用的命令必须显式给 `--env`，只读命令缺省 `github-dev`。** 为什么：防止想发测试却发到开发。代价：以前不带参数就能发布的命令现在要多写一个参数。
5. **Terraform 不按环境分目录。** 为什么与代价见“主流依据”后面的第二条说明；代价是和 HashiCorp 风格指南的目录组织不一样，环境之间想有结构差异时要改成模块。
6. **共用 OpenBao 实例的第二个环境用命名空间，不用带环境前缀的挂载点。** 为什么：Terraform 只多一个参数，里面的名字全都不用变；客户端只多一个请求头。代价：命名空间在 OpenBao 里还新，要先升级到 2.7.4 以上；出了隔离缺陷时退路是给测试环境单独起一个实例。
7. **NAS 上的 `github-test` 这一轮只做无人值守能做的三项（Nacos、PostgreSQL、Keycloak），并且排在最后。** 为什么：OpenBao 的管理操作要维护者本人登录，RocketMQ 的初始化任务内嵌着口令、我不读；先让 CI 证明脚本，再碰 NAS。代价：`github-test` 在维护者补上那两项之前跑不了整套服务；额度不够时这三项也会留成“一条命令”。
8. **Redis 只按库号分。** 为什么：按键前缀做 ACL 要改所有服务的键，超出这一项。代价：测试环境的服务拿着和开发同一个 Redis 口令，隔离靠约定。
9. **本机 IDEA 入口仍只服务 dev。** 为什么：本机内存不够再起一套，整套服务在新环境里启动的证明放在 CI。代价：想在本机连测试环境调试时要走 Jar 入口。
