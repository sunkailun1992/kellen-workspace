# 环境隔离、镜像交付与 Kubernetes 支持 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 环境名变成参数，同一个制品换一份参数文件就跑在另一个环境、另一台服务器或一个集群里；交付物是镜像；中间件是一份可以直接拷走的 Compose 部署目录。

**Architecture:** 进程只认 Nacos 的引导变量（地址、命名空间、账号、口令必填，分组不给就是 `DEFAULT_GROUP`），其余地址都在该环境 Nacos 的共享地址表里。模板用 `${FLEET_ENV}` 一族记号按环境名渲染。服务器用 Compose、集群用 Helm chart，两条路共用镜像与参数合同；每个环境只有一份参数文件会变。

**Tech Stack:** Spring Boot 4.1.3、Spring Cloud Alibaba 2025.1.0.0、Dubbo 3.3.7、JDK 21、Gradle 9.9.1；Nacos、PostgreSQL、Redis、RocketMQ、Seata、Keycloak、OpenBao；Docker Compose、Helm 4（chart API v2）、kind；Terraform；Python 3 标准库。

**Spec:** `docs/superpowers/specs/2026-12-25-environment-isolation-design.md`、`2026-12-25-image-delivery-and-k8s-design.md`、`2026-12-25-fast-deployment-design.md`（同一目录）。三份互相引用，执行时一起读。

## Global Constraints

- 仓库、镜像、编排里不出现地址、环境名、口令、个人路径；仓库是公开的。
- 环境名：小写字母开头，只含小写字母、数字、连字符，最长 32 个字符。模板记号 `${FLEET_ENV}`、`${FLEET_ENV_UNDERSCORE}`、`${FLEET_ENV_UPPER}`。
- 引导变量：`GITHUB_NACOS_SERVER_ADDR`、`GITHUB_NACOS_NAMESPACE`、`GITHUB_NACOS_USERNAME`、`GITHUB_NACOS_PASSWORD` 不带默认值；`GITHUB_NACOS_GROUP` 缺省 `DEFAULT_GROUP`。旧的 `GITHUB_NACOS_DEV_*` 不读、不留别名。
- 地址与端口只写在 `ops/nacos/DEFAULT_GROUP/reuse-configuration.yaml` 的 `custom.*`；其余模板只引用。
- 配置的结构调整保值不改值：发布前逐键比生效值，发布带旧值防覆盖，发布后逐份读回。
- 版本：utils 2.6.0、fleet-identity 1.3.0；9 个服务各升一个次版本号。从 `main` 发布远程 Maven，只发版本变了的制品。
- 镜像：基础镜像 `eclipse-temurin:21-jre-noble` 按多架构摘要锁定；运行用户 UID 10001；四层；OTel agent 2.33.1 放 `/opt/otel/`；镜像里不设 `APP_ENV`。
- chart：`kubeVersion >= 1.34`；Pod 安全标准 restricted 档；`enableServiceLinks: false`；探针三种都走 HTTPS。
- CI：kind 0.33.0、节点 Kubernetes 1.37、Helm 4.3.3；动作与可复用工作流按完整提交 SHA 固定。
- 运行中的 9 个服务只做统一重启：先跑全链路对照，统一停、升级、启动，再跑一遍。不单独重启某一个。
- OpenBao 的管理变更要维护者本人登录，不代做；NAS 现网不重建。

## Review Focus

没有被哪一个任务的用例直接覆盖、又最容易咬到人的五种情况。每条的用例加在拥有那段代码的任务里。

1. 环境名漏给或给错：服务必须起不来，不能悄悄连到别的环境（任务 5 的缺地址用例；任务 13 的端到端反向用例）。
2. 带证书的调用方访问探针路径：照旧按名单核对；改了 Actuator 基础路径的服务不放行（任务 3）。
3. 私有环境文件里还留着 `GITHUB_NACOS_DEV_*`，或文件里的命名空间与 `--env` 不一致：渲染与发布都拒绝（任务 1）。
4. 在已经初始化过的服务器上重跑 `bootstrap.py init`：已有的参数文件与私有值一个都不能变（任务 8）。
5. Kubernetes 取证时令牌文件不存在或角色不符：报清楚的原因，不回落到 AppRole（任务 2；任务 13 用别的服务的令牌领证书被拒）。

---

## 第一批：要重启才生效的改动（已实施，合入后统一重启一次）

各仓库的短分支都叫 `feature/env-image-k8s`。每个任务的验证命令是该仓库 `AGENTS.md` 的本机验证命令。

### Task 1：utils 环境契约与渲染、发布、校验工具

- [x] `ops/github-dev/` 上移为 `ops/`；模板、`catalog.json`、`retired-dataids.json` 里的环境名换成三个记号。
- [x] `ops/scripts/fleet_environment.py`：环境名语法、三种写法、私有环境文件的缺省位置与核对（留着旧键就拒绝；命名空间必须等于环境名）。
- [x] `render_nacos.py`、`sync_nacos.py`、`maintain_nacos_catalog.py`、`start_service.py` 加 `--env`；渲染目录 `nacos-rendered/<环境>/<分组>/`；发布前按文件头核对环境与分组；写操作必须显式给 `--env`。
- [x] `verify_configuration.py`：模板里没有具体环境名；按另一个环境名渲染后找不到 dev 的名字；9 个服务三个 profile 的引导配置是新写法。
- 验证：`python3 -m unittest discover -s ops/tests`、`python3 ops/scripts/verify_configuration.py`。

### Task 2：fleet-identity 的 Kubernetes 取证（1.3.0）

- [x] `fleet.security.identity.openbao.bootstrap.method`：`approle`（缺省）或 `kubernetes`；后者读投射令牌文件向 OpenBao 登录，角色名缺省取服务名，令牌文件路径必须显式给。
- [x] `fleet.security.identity.bundle.file`：信任包可以从文件读，SHA-256 核对不变。
- [x] `fleet.security.identity.openbao.namespace`：登录与签发请求带命名空间头。
- 验证：`./gradlew :fleet-identity:test`；Kubernetes 式登录的容器集成测试在 CI 里用 `jwt` 认证代替 TokenReview。

### Task 3：匿名探针

- [x] 策略键 `fleet.security.http.anonymous-probes`（缺省关）；`HttpAccessPolicy.anonymousProbe(method, path)` 只认 GET 且路径原样等于两个探针路径。
- [x] utils 的 `HttpPeerIdentityFilter` 与网关的 `SensitiveEndpointBlockFilter`：没有对端身份且策略放行时才通过，指标原因记 `anonymous_probe`。
- 验证：开关关着时匿名请求 403；开着时探针路径 200，别的 Actuator 路径与业务路径仍 403；带证书的请求照旧核对。

### Task 4：共享地址表

- [x] `reuse-configuration.yaml` 补齐向量库、检索引擎、嵌入入口、网关对外地址、管理台来源、三个模型入口、Keycloak 签发方、OpenBao 地址；其余模板只引用 `${custom.*}`。
- [x] 守卫用例：地址类占位符、`http(s)://` 字面量、IP、`localhost` 不得出现在地址表以外的模板里。
- 验证：`python3 -m unittest discover -s ops/tests`；发布前的生效值逐键比对（除新增键外全部相同）。

### Task 5：9 个服务

- [x] 三个 profile 的引导配置改成 `nacos-ip: ${GITHUB_NACOS_SERVER_ADDR}`、`namespace: ${GITHUB_NACOS_NAMESPACE}`；依赖跟到 utils 2.6.0 与各子制品的当前版本；CI 里钉的 utils 提交号跟着改；文档与示例改名。
- [x] gateway：管理端口的探针判断；跨域来源读逗号分隔的一个值；指标的环境名解析不了时记 `unknown`。
- 验证：各仓库的本机验证命令与 `bash scripts/check-secrets.sh`。

### Task 6：kellen-workspace 与 admin-web

- [x] 启动入口改读新变量名，本机托管入口仍只服务 `github-dev`；四个模型 key 进各服务的原生环境文件；CI 调校验脚本的路径跟着改。
- [x] admin-web 文档里的路径与变量名。
- 验证：`python3 -m unittest discover -s tests -v`、`bash -n scripts/*.sh`。

### Task 7：审稿、合入、发布、统一重启

- [ ] 全新上下文的多角度审稿；确认的 Critical 与 Important 一轮改完，每条先写会失败的用例。
- [ ] 各仓库快进合入 `main`；从 `main` 发布 `:fleet-identity:publish :publish`。
- [ ] 统一重启：停机前全链路对照 → 停 9 个服务 → 取现网配置快照 → 主检出快进 → 私有文件改键名并补键、私有工具改路径 → 渲染并发布改了写法的 6 份 dataId、逐份读回 → 按序启动并过启动闸门 → 再跑全链路对照、看 Prometheus。
- [ ] 清理短分支；CI 事后读回。

## 第二批：不改运行中服务的交付物

文件清单与接口在动手前补进本节（事实盘点与官方镜像做法的查证结果回来之后）；任务边界先定在这里。

### Task 8：中间件 Compose 部署目录 `utils/ops/compose/middleware/`

`compose.yaml`（可选分组用 profiles，镜像按版本加摘要）、`hosts/linux.env.example`、`hosts/nas.env.example`、`init/<中间件>/`、`images.lock`、`bootstrap.py`（`init`、`up`、`status`、`env-file`、`images save|load`，只用标准库）、`README.md`。核心七个从零验证，其余按现网结构登记为可选分组。

### Task 9：置备脚本与 Terraform 参数化

`ops/scripts/provision_env.py`（Nacos 命名空间与账号、PostgreSQL 库与角色、名字清单，都幂等、都有 `--dry-run`）；Keycloak 与 OpenBao 的 Terraform 改成按环境给变量，OpenBao 加 `enable_kubernetes_auth`；删 `render_nacos.py` 的 `--keep-remote` 与 `--drop`。

### Task 10：镜像

`utils/ops/image/Dockerfile`、可复用工作流 `.github/workflows/service-image.yml`；9 个服务的 CI 各加一个镜像任务；删 6 个旧 Dockerfile 与 5 个 `deploy.sh`；rag 的 Python 组件镜像只在 `main` 推送。

### Task 11：Helm chart `utils/ops/k8s/fleet/` 与静态检查

`defaults` 加 `services` 表；`values.schema.json`；必填校验；`helm lint --strict`、kubeconform、不变量用例（restricted 档、清单里没有秘密的值、探针都是 HTTPS、必填项缺了渲染失败、`enableServiceLinks: false`）。

### Task 12：服务器上的服务部署 `utils/ops/compose/services/`

9 个服务同一个镜像、同一份环境参数文件；接替旧的 `deploy.sh`。

### Task 13：两条 CI 演练

utils：全新 runner 上中间件 `init` → `up` → 环境参数文件 → 置备 → 渲染发布 → 读回。kellen-workspace：kind 里装全部服务，连上一条起的中间件；冒烟与反向用例（不带证书调业务接口被拒、别的服务的令牌领不到证书、命名空间给错起不来）。

### Task 14：NAS

只读结构对照（仓库定义与现网在服务、镜像、挂载点、环境变量键名上的差异清单）；`github-test` 的无人值守三项（Nacos、PostgreSQL、Keycloak）与跨环境反向验证。OpenBao 与 RocketMQ 的初始化、NAS 切到仓库定义留给维护者，给出准确命令。

### Task 15：文档与归档

`ops/README.md` 重写成“一台新机器从零到可用”；各服务 README 的部署一节；知识库归档与交接页更新。
