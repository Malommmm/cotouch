<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>面向前后端分离（同仓 Monorepo 与双独立 Git 仓）的零 Token 本地代码知识图谱（Code Knowledge Graph）、全栈爆炸半径分析（Blast Radius）与跨层防漏改契约守卫。</b>
  <br/>
  彻底终结 AI 改需求“改一处、漏三处”：在 AI 修改后端 Service / DTO / Mapper / SQL 表或前端 Vue/React 页面 / Store 前后，<b>0.11s–0.63s</b> 零配置穿透跨仓 <code>VO/DTO 字段 &harr; .vue/TS 模板</code> 契约、MyBatis <code>.xml</code>，以及无任何 <code>import</code> 引用的 <code>@Scheduled</code> 定时任务、MQ 死信、Redis/TanStack 缓存与路由守卫旁路。
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md"><b>简体中文</b></a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="https://pypi.org/project/cotouch/"><img src="https://img.shields.io/pypi/v/cotouch?color=3776AB&logo=pypi&logoColor=white" alt="PyPI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
  <img src="https://img.shields.io/badge/Indexing%20Tokens-0%20(100%25%20Local)-8B5CF6" alt="Zero LLM Tokens"/>
  <a href="https://skills.sh/malommmm/cotouch"><img src="https://img.shields.io/badge/skills.sh-Malommmm%2Fcotouch-0f172a" alt="Agent Skill on skills.sh"/></a>
  <a href="https://glama.ai/mcp/servers/Malommmm/cotouch"><img src="https://glama.ai/mcp/servers/Malommmm/cotouch/badges/score.svg" alt="Malommmm/cotouch MCP server"/></a>
</p>

---

## 解决什么痛点：为什么前后端分离项目单测和编译全过，上线却照样出事故？

在中大型前后端分离项目中，只靠 AI 自己 `grep` 或通用 AST 调用图极易漏改，核心卡在**两个静态符号引用彻底断开的盲区**：
1. **跨协议与跨独立 Git 仓库边界（前端仓 &harr; 后端仓）**：后端把 `OmsOrder.payType` 改名或给 `@RequestBody` 新增了 `@NotBlank` 必填字段，Java 编译全过，隔壁独立前端 Git 仓（`orderDetail.vue` 还在读 `{{ order.payType }}`）TypeScript 编译也全过，上线直接白屏或报 `400`。
2. **无 `import` 引用的底层数据暗道**：AI 改完前台 `OmsPortalOrderServiceImpl` 就交差了，却不知道没有任何直接引用的 **`@Scheduled` 超时关单任务（`OrderTimeOutCancelTask`）**、**RabbitMQ 死信消费端（`CancelOrderReceiver`）**、**后台管理改单服务**、另一份 **MyBatis `.xml`** 正在暗中写同一张表，或是前端**路由守卫**在重置同一个 Pinia Store。

<p align="center">
  <img src="assets/fullstack-5lane-lens.svg" width="960" alt="CoTouch 3.0 在 mall 与 mall-admin-web 双独立 Git 仓上的五层全栈爆炸半径视图"/>
</p>

| 传统拼凑方案（装 4 个工具拼着用，或只靠 `grep` / AST 图） | 装上 `cotouch 3.3`（`0.11s–0.76s` 本地零 Token 全栈闭环 · MIT 协议） |
| --- | --- |
| 被迫把 AST 图谱 MCP + Git 历史脚本 + 烧大模型 Token 的业务图谱 + 纯提示词审查 Skill 拼起来用——**仍会漏掉 MyBatis `.xml` / `@Scheduled` 表旁路、Spring AOP 切面（`@DataScope`/`@RateLimiter`）、Vite/Nginx/Spring Cloud Gateway 路径重写与 2–3 层嵌套 `DTO↔TS` 字段漂移**。 | 一个零依赖 MIT Skill + 8 工具 MCP 收口为 **3 条核心命令 + 1 句 `setup`**：改前 **`ALLOW`/`WARN`/`HOLD` 决策门禁 + Spring AOP + 旁路写手 + 受影响测试 + 零配置 `WHY` 溯源（`brief`）**、改后 **跨双仓破坏性路由与漏改守卫（`check-diff`）**、存量 **嵌套 DTO 与 404 体检（`shape-check`）**、以及 **`--strict` 防盲搜/防草率结单钩子 + Git 自动保鲜（`setup`）**。 |

### 3 条核心命令 + 1 句 `setup`（其余高级命令按需使用）

| 命令 | 触发时机 | 一键交付什么（0 模型 Token · 纯 Python 标准库） |
| --- | --- | --- |
| **`cotouch brief <target>`** | **改代码前** | **`ALLOW` / `WARN` / `HOLD` 决策门禁** · 附 `[EXACT]`/`[INFERRED]`/`[HEURISTIC]` 置信度触点 · **Spring AOP 切面（`@Aspect` / `@DataScope` / `execution(...)`）** · `@Scheduled`/MQ/Redis/Pinia 旁路写手 · **受影响测试反推（含 `mvn`/`pytest`/`vitest`/`go test` 运行命令）** · **零配置 `WHY` 历史决策挖掘**（源码 `WHY:` 注释、本地 ADR、Git 提交历史） |
| **`cotouch check-diff [--strict]`** | **改完代码 / MR** | 同时扫后端仓与前端兄弟仓 Diff · **`HIGH` 确定性断链**（`BREAKING_API_ROUTE_CHANGE`、`AOP_ANNOTATION_REMOVED`、`FRONTEND_DTO_FIELD_UNSYNCED`、`PERMISSION_CODE_UNSYNCED`、`UNBOUND_MAPPER_XML_METHOD`、`DDL_COLUMN_UNSYNCED`、`ENTITY_FIELD_UNSYNCED`）· 非阻断 **`MEDIUM`** 提醒（`AOP_ASPECT_CHANGED`、旁路任务、缓存/MQ，支持 `// cotouch-ack: <Target>`）· **受影响测试** |
| **`cotouch shape-check`** | **Day-1 存量体检** | 无需 `git diff`，穿透 **Vite / Nginx / Spring Cloud Gateway 路径重写** · 揪出**顶层与 2–3 层嵌套 DTO 字段错位**（如 `items[].legacyDiscount`、`items[].tax.oldVatCode`）、**404 孤儿请求**、权限缺口，并诚实自曝提取盲区（`LOW_FE_EXTRACTION`、`--only-repo`、`--exclude`） |
| **`cotouch setup [--strict]`** | **单仓一次接入** | 自动接线 **Claude Code**（`PreToolUse`/`PostToolUse`/`Stop` + 可选 `--strict` 先查图后搜索与 `HOLD` 硬拦截）、**Cursor**、**Codex**、**Gemini CLI**、**Windsurf**、**Trae**，并自动安装 **Git `pre-commit` + 非阻塞 `post-commit`/`post-checkout` 缓存保鲜钩子** |

<p align="center">
  <img src="assets/brief-mall-output.svg" width="940" alt="macrozheng/mall 仓库上运行 cotouch brief OmsPortalOrderServiceImpl 的真实零配置输出"/>
</p>

---

## 快速开始（2 步搞定 —— 本质就是一个 Skill）

无需 `pip install` 第三方包、无需数据库、无需 API Key，**更不需要背任何命令行参数**（仅需系统自带的 Python 3.10+ 标准库与 `git`）。

### 1. 一行命令把 `cotouch` 装进你的 AI 编程工具

任选你正在使用的工具：

```bash
# 方式 A：PyPI 官方一行安装 CLI + 自动接线全端 IDE/Git 钩子（零第三方依赖）
uv tool install cotouch && cotouch setup          # 或 pip install cotouch   |   uvx cotouch mcp

# 方式 B：通用 Skill 一行安装（通过 skills.sh 支持 Claude Code / Codex / Cursor / Antigravity / Gemini CLI）
npx skills add Malommmm/cotouch

# 方式 C：通过各客户端原生插件 / Git 克隆安装（无需 Node.js）：
copilot plugin install Malommmm/cotouch                                              # GitHub Copilot CLI
gemini extensions install https://github.com/Malommmm/cotouch.git                    # Gemini CLI
git clone https://github.com/Malommmm/cotouch.git ~/.gemini/config/plugins/cotouch   # Google Antigravity
git clone https://github.com/Malommmm/cotouch.git ~/.claude/plugins/cotouch          # Claude Code 插件
```

### 2. 直接用自然语言对 AI 说话即可

安装完成后，AI 会按需在后台调用引擎，零常驻 MCP Token 损耗：

| 你的场景 | 直接对 AI 说的话 |
| --- | --- |
| **存量全库接口体检与路线图** *（无需 `git diff`）* | *“用 `cotouch route-map` 和 `shape-check` 扫一下前后端接口映射表，揪出 404 孤儿请求和存量 DTO↔Vue 字段错位。”* |
| **改接口前风险单 &amp; 跨栈最短路径** | *“对 `POST /order/update/close` 跑一次 `cotouch api-impact`，或跑 `cotouch trace orderDetail.vue oms_order` 看完整调用链。”* |
| **日常改代码前防漏改** *（支持 `Class#method` / `file:line`）* | *“改 `OrderService#cancelOrder`（或 `useCartStore`）之前，先用 `cotouch brief` 查清关联表、旁路任务、MQ/缓存 Key 和前端页面。”* |
| **改完代码后一键查漏** *（0 模型 Token）* | *“跑一下 `cotouch check-diff`，检查刚改的代码有没有漏同步 DTO 字段、Mapper XML、旁路任务或缓存清理。”* |
| **多仓微服务契约网格** | *“运行 `cotouch mesh sync --repos gw=../gateway,svc=../order-svc,web=../admin-web`，排查跨仓 HTTP/gRPC 与共享表影响面。”* |

### 支持的 AI 编程工具与内网 CI 矩阵

| 工具 / 环境 | Skills（`3` 个） | MCP（`8` 工具） | 零轮次自动钩子 / 门禁 | 一键接入命令 |
| --- | :---: | :---: | :---: | --- |
| **Claude Code** | ✅ | ✅ | ✅ `PreToolUse`（支持 `--strict` 防盲搜/防高危直改）+ `PostToolUse` + `Stop` | `npx skills add Malommmm/cotouch` + `cotouch setup [--strict]` |
| **Cursor / Windsurf / Trae** | ✅ | ✅ `.cursor` / `.windsurf` / `.trae` | — | `cotouch setup --target cursor\|windsurf\|trae` |
| **Google Antigravity / Gemini CLI** | ✅ | ✅ `.gemini/settings.json` | — | `gemini extensions install https://github.com/Malommmm/cotouch.git` |
| **GitHub Copilot CLI** | ✅ | ✅ `mcp.json` | — | `copilot plugin install Malommmm/cotouch` |
| **Codex / OpenCode / CodeBuddy（腾讯）/ Qoder（阿里）** | ✅ | ✅ `.codex/config.toml` / `.mcp.json` | — | `cotouch setup --target codex\|mcp` |
| **本地 Git 钩子 &amp; 公司内网自建 GitLab CI** | — | — | ✅ `pre-commit`（仅拦 `HIGH`）+ `post-commit`/`post-checkout` 自动保鲜 | `cotouch setup --target git` 或 `cotouch check-diff --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict` |

> **默认全程零文档、零维护**：日常改代码只需用默认零配置模式（不生成、不维护任何文档）；支付、订单等核心域如需持久化业务契约与 CI 门禁，可展开下方进阶选项。

<details>
<summary><b>进阶选项：独立 CLI、MCP 服务与业务契约 CI 门禁（<code>docs/cotouch/</code>）</b></summary>

<br/>

- **Level-0 零文档防漏改护栏（默认推荐 · 零维护）** — 在任意裸仓库直接用 `brief`、`query --writers`、`check-diff` 或 `cotouch mcp`，不写任何 Markdown；默认纯 Python 标准库零依赖，若环境可选安装 `pip install "cotouch[ast]"` 则自动无缝升级 Java / TypeScript / Vue / Go 至 `tree-sitter` 语法树精度。
- **Level-1/2 活契约与 CI 门禁治理（可选进阶）** — 仅对支付/订单/状态机等高危模块按需维护 `docs/cotouch/*.md`（Lite 模式 6–15 个核心节点，Full 模式全覆盖）+ PR 零冲突 `"structural"` JUnit/Pytest/Vitest 测试门禁。

如果你希望在终端或 CI 流水线中直接运行，可通过 PyPI 安装全局命令（`uv tool install cotouch` 或 `pip install cotouch`，加 `[ast]` 可选启用 `tree-sitter`），或直接对仓库自带的 [`examples/demo-shop/`](examples/demo-shop/) 示例试跑：

```bash
# 一键生成 Markdown 防漏改交底单（支持 文件 / 类名 / Class#method / file:line 方法级精准切片）
python scripts/cotouch_cli.py brief      --root examples/demo-shop OrderService#cancelOrder

# 改后基于 git diff 自动揪出跨层漏改（+ 可选安装 Claude Code PreToolUse/PostToolUse 与 Git 零轮次自动钩子）
python scripts/cotouch_cli.py check-diff --root examples/demo-shop
python scripts/cotouch_cli.py install-hooks --root <your-repo> --target all

# 公司内网自建 GitLab CI / Jenkins 合并请求（MR）一行离线卡点（检出高危跨层漏改时自动返回 exit 1）
python scripts/cotouch_cli.py check-diff --root . --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict

# 查询数据库表 / 前端 Store / 缓存 Key / 事件与 MQ 队列 / 分布式锁写入通道，或跨层字段血缘
python scripts/cotouch_cli.py query      --root examples/demo-shop --writers orders
python scripts/cotouch_cli.py query      --root examples/demo-shop --field orders.total_cents

# CI 严格校验 100% 覆盖率与零死链，或将引擎 vendor 进业务仓固定门禁版本
python scripts/cotouch_cli.py verify     --root examples/demo-shop --strict-100
python scripts/cotouch_cli.py vendor     --dest <your-repo>/scripts/cotouch_engine

# 开箱即用的存量全栈体检（支持按仓/路径过滤与无截断 JSON 底座导出）、最短路径追踪与多仓网格（无需 git diff）
python scripts/cotouch_cli.py route-map   --root <repo> [--only-repo web] [--exclude admin:api/mall/] [--format json --limit 0]
python scripts/cotouch_cli.py shape-check --root <repo> [--only-repo web] [--include-ui-heuristics] [--strict]
python scripts/cotouch_cli.py api-impact  --root <repo> "POST /order/update/close"
python scripts/cotouch_cli.py trace       --root <repo> orderDetail.vue oms_order
python scripts/cotouch_cli.py mesh sync   --repos gw=../gateway,svc=../order-svc,web=../admin-web

# Knowledge Factory 知识卫生闭环（施工期零阻断插旗 + 整理期只读体检与安全退役规划）
python scripts/cotouch_cli.py flag        --root <repo> --kind custom-factory --target src/api/factory.ts --note "自定义请求工厂"
python scripts/cotouch_cli.py prune       --root <repo> [--retire flows/legacy.md]

# 可选：以 8 工具 stdio MCP 服务运行（brief / route_map / shape_check / api_impact / trace / writers / check_diff / verify）
python scripts/cotouch_cli.py mcp        --root /path/to/your-project
```

项目启用 **Lite / Full** 模式后生成的 `docs/cotouch/` 结构（兼容 Obsidian 直接打开）：

```text
docs/cotouch/
├── README.md                      # 入口索引（100% 节点经 [[wikilinks]] 可达）
├── _meta/
│   ├── project-profile.json       # 技术栈预设、覆盖率规则、watermarkMode 与雷达配置
│   ├── graph-state.json           # 水位指纹、逐节点 ack 记录与门禁历史
│   └── graph.html                 # 零 CDN 单文件交互式图谱浏览器（gitignore）
├── capabilities/                  # 模块边界、路由、前端视图与全局 Store
├── flows/                         # 端到端业务流 + 异构差异矩阵
├── lineage/                       # 跨模块字段/状态规则 + 防漏改爆炸半径雷达
├── infra/                         # 横切锁、权限、导出与定时任务
└── ledgers/                       # [AMBIGUOUS:AMB-xxx] 与 [CONTRACT_DRIFT] 追踪台账
```

</details>

---

## 适用哪些类型的项目？

`cotouch` 会自动探测工程形态（`preset: "auto"`），原生支持以下 **4 类软件项目**（从纯前端到多仓全栈）：

| 项目类型 | 支持的主流技术栈（`auto` 预设） | 实证与成熟度分级 | 核心帮你防住哪些漏改与隐性 Bug |
| --- | --- | :---: | --- |
| **Java / Kotlin 企业级后端** | **Spring MVC + MyBatis / MyBatis-Plus / JPA**<br/>*(XML、自定义 `BaseMapperPlus`、`JdbcTemplate`、Flyway/DDL)* | **生产级（Production）**<br/>*(4 套公开大仓实测)* | 接口拓扑、`.xml` + ORM + 原生 SQL `READS` / `WRITES` / `LOCKS` 分离、`@Scheduled` / 事件监听器 / 管理端旁路写点、`表列 ↔ Entity ↔ Convert ↔ DTO` 字段血缘 |
| **Python 后端与纯 Vue 3 前端** | **Python** *(FastAPI / Flask / Django + SQLAlchemy 标准库 AST)*<br/>**Vue 3 + Vite** *(Vue Router、Pinia、TypeScript)* | **已验证 Beta**<br/>*(`Netflix/dispatch` 与 `vue-pure-admin` 公开仓实测)* | FastAPI 路由与 SQLAlchemy 表写通道分离；Vue Router 嵌套路由 → 视图渲染链、全局 Pinia Store **常规组件写点 vs 路由守卫/拦截器异步写点分离** |
| **其他全栈与后端框架** | **Next.js / Nuxt** *(Route Handlers、Prisma、Drizzle、Zod)* · **React** *(Zustand/Redux)* · **NestJS** · **Go** *(Gin/Chi)* | **实验性（Experimental）**<br/>*(仅 E2E 测试套件覆盖)* | 文件系统与控制器路由、Prisma/Drizzle 表读写识别、Zustand/Redux Store 写点及同仓 `@/` 别名解析 |
| **同仓 Monorepo 与前后端独立双 Git 仓** | **同仓多包** *(`JeecgBoot`、`apps/*`)* 与 **前后端独立双 Git 仓** *(`ruoyi-vue-pro` + 官方独立 Vue 3 前端仓、`mall` &harr; `mall-admin-web`)* | **生产级** *(Java+Vue3/TS)* / **Beta** *(其他栈)* | 零参数双向认亲（可选 `--peer`）、**3,155+ 条跨仓 HTTP 桥接**、`RespVO/ReqVO` &harr; `.vue`/TS 字段断链拦截（`FRONTEND_DTO_FIELD_UNSYNCED`）与双 Git 工作区联合 `check-diff` |

> **不适用场景**：一次性算法脚本、极简无状态 CLI 小工具，或纯非代码办公文档目录（独立财务 Excel 核算台账、行政规章制度、纯项目管理排期表）。

---

## 为什么选 `cotouch`？（1 个工具顶替 4 件拼凑方案 —— 与主流代码知识图谱 / 爆炸半径 Skills 硬碰硬对比）

以往社区解决“前后端分离改需求怕漏改”，往往只能把 **4 类工具拼凑起来用**（AST 结构图谱 + Git 协同修改脚本 + 大模型分层建图 + 纯提示词 Diff 审查），但遇到**前后端独立双 Git 仓**和**跨端 JSON 字段改名**依然断链。下面是源码与实测核实的完整对比：

| 对比维度 | `codebase-memory-mcp` / `lzehrung/codegraph` | `GitNexus` *(1.6.12)* | `Understand-Anything` | `hilyfux/knowledge-graph` / 纯提示词 `blast-radius` | **`cotouch 3.0` *(零配置 · MIT)*** |
| --- | --- | --- | --- | --- | --- |
| **核心机制与建图开销** | C / TS Tree-sitter + Hybrid LSP（**本地 0 Token**） | Tree-sitter + LadybugDB（**本地 0 Token**） | 多智能体扫描建图 + `/understand-diff`（**首次全量扫描消耗大量大模型 Token**） | Bash+`jq` 挖 Git 历史（`hilyfux`）或纯 `SKILL.md` 靠大模型推理硬追三跳 | **纯 Python 标准库确定性图引擎 + 可选 `tree-sitter` + 函数级 Git Hunk 共变（全程 0 模型 Token）** |
| **企业商用开源协议** | **MIT** | ⚠️ **`PolyForm 非商用协议`** *（公司商业项目使用需付费授权）* | **MIT** | **MIT** | **✅ `MIT` 协议** *（公司内网 GitLab 与商业闭源项目 100% 免费零摩擦使用）* |
| **前后端独立双 Git 仓合体 &amp; `VO 字段 ↔ .vue` 断链拦截** | ⚠️ 可加多目录索引，但**无法检测后端改 `RespVO` 字段导致前端 `.vue` 模板断链** | ❌ 单仓 AST 为主，无跨端 VO 字段契约校验 | ❌ 单仓大模型分层摘要 | ❌ **前后端分在两个 Git 仓时 Git 共变直接失效**；纯提示词靠猜不稳定 | **✅ 零参数双向认亲（`ruoyi-vue-pro` + 官方独立 Vue 3 前端仓自动连出 `3,155` 条跨仓 HTTP 边与 `3,410` 条 DTO 边）、双仓 `git diff` 联合扫描、`HIGH` 级 `FRONTEND_DTO_FIELD_UNSYNCED`** |
| **数据库表、`.sql` DDL 与 MyBatis `.xml` / MBG `<resultMap>`** | ❌ 7 个实测仓**代码→表边数全为 `0`**，`.xml` 命中近乎 0 | ❌ **图 Schema 无 `Table` 节点**，不解析 `.sql` 与 `.xml` | ⚠️ 仅高层概念节点，无精确 SQL/XML 映射校验 | ❌ 不解析 | **✅ 完整区分表 `READS` / `WRITES` / `LOCKS`、重放 `.sql` DDL、穿透 `.xml`（超 6 成命中）与无 `@TableName` 的 MBG 纯 POJO `<resultMap>`，分离 `@Scheduled`/原生 SQL 旁路** |
| **无 `import` 隐式通道** *（MQ 死信、Redis/TanStack 缓存、路由守卫、RBAC 权限码、锁）* | ❌ 无法串联 MQ 死信、缓存清理、Store 守卫与跨栈权限码 | ⚠️ 含 `Route` 与消息 `Destination`，**无缓存、Store、锁与 RBAC 节点** | ❌ 不确定性建模底层数据通道 | ❌ 不建模 | **✅ 打通 RabbitMQ DLX/Kafka/Spring Event/Celery、Redis 与 TanStack `queryKey`/SWR、Pinia/Composable ↔ 路由守卫、`@PreAuthorize` ↔ `v-hasPermi` 及 Redisson/`@Lock4j`** |
| **改后 `git diff` 门禁 &amp; 可视化看板** | CBM Lens 视图；**无确定性契约门禁**（漏改基准仅抓 `1~3/10` 且 `6/6` 全误报） | `detect_changes` 仅映射调用链 `Process` | 架构看板 + 消耗 Token 的 `/understand-diff` | 纯对话推理兜底 | **✅ 0 Token `check-diff`（80 笔真实提交 `0/80` 零误拦；单仓 `10/10` + 双独立仓 `5/5` 漏改全抓获）+ 五层泳道爆炸半径离线 HTML 看板** |

> **最佳搭配建议**：需要跨 30+ 语言的编译器级精确重命名可搭配 **[Serena](https://github.com/oraios/serena)**（LSP），需要 C/C++/Rust 超大内核符号检索可搭配 **`codebase-memory-mcp`**；而在**前后端分离业务系统改需求防漏改、查隐式写表/定时任务/MQ/缓存暗道与内网 GitLab MR 契约卡点**上，装一个 **`cotouch`** 就够了。

### 真实开源大仓与前后端独立双仓实测证据（100% 第三方可复现）

1. **前后端独立双 Git 仓全栈穿透基准（`macrozheng/mall` + `mall-admin-web` 与 `YunaiV/ruoyi-vue-pro` + 官方独立 Vue 3 管理端仓库，共 13,619+ 文件）** —— [`benchmarks/run_dual_repo_benchmark.py`](benchmarks/run_dual_repo_benchmark.py)（结果见 [`benchmarks/results/dual-repo-benchmark.json`](benchmarks/results/dual-repo-benchmark.json)，冻结 `v3.1.0` `SHA-256: ac8a399b34d5...`）：
   - **零参数异名双仓自动配对与亚秒级全栈审计**：自动配对 `mall` &harr; `mall-admin-web`（热缓存 **`0.28s`**，`145` 条跨仓 HTTP 边、`154` 条 DTO 契约边，`shape-check` 校验 51 个 DTO 绑定接口实现 **`0` 条 `HIGH` 误拦**，`trace orderDetail.vue oms_order` 4 跳直达）以及目录名完全不同的 `ruoyi-vue-pro` &harr; 官方独立 Vue 3 管理端仓库（**13,619 个文件热缓存仅 `0.76s`**，自动连出 **`3,155` 条跨仓 HTTP 桥接边**、**`3,410` 条接口 DTO 契约边**与 `1,481` 条 RBAC 权限通道，`api-impact /admin-api/pay/order/submit` 仅 **`0.43s`** 精准置顶 `PayOrderExpireJob` 与 `PayNotifyJob`）。
   - **前后端双向穿透**：直接在前端仓运行 `cotouch brief src/views/oms/order/orderDetail.vue`，跨 HTTP 自动穿透到隔壁后端仓揪出 **`oms_order` 数据库表**、**`@Scheduled` 超时关单定时任务 `OrderTimeOutCancelTask`** 与 **RabbitMQ 消费端 `CancelOrderReceiver`**；在后端仓运行 `cotouch brief UserRespVO` 直接定位 `admin:api/system/user/index.ts` 与 `admin:views/system/user/index.vue`。
   - **跨双仓故障注入与双仓同步反例**：**`5 / 5`（`100%`）跨仓断链全部精准捕获**（后端 `OmsOrder` 改名 `payType` 直指前端 `orderDetail.vue` 与 `order/index.vue`；`OmsReceiverInfoParam` 新增 `@NotBlank receiverEmail` 直指 `orderDetail.vue`；删改 `/update/close` 路由直指 `apis/order.ts`；`UserRespVO` 改名 `nickname` 直指 `api/system/user/index.ts`；改 `@PreAuthorize('system:user:create')` 直指 `views/system/user/index.vue`），且在**前后端两个独立 Git 仓同时完成同步修改时实现 `0 / 4`（`0.0%`）零误报**。
2. **真实大仓 `macrozheng/mall`（625 文件）+ `dromara/RuoYi-Vue-Plus`（731 文件）历史回放与故障注入审计** —— [`benchmarks/run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py)（结果见 [`benchmarks/results/real-repo-audit.json`](benchmarks/results/real-repo-audit.json)）：
   - **连续 80 笔真实已合入提交回放（`mall` 40 笔 + `RuoYi-Vue-Plus` 40 笔）**：`--strict`（`HIGH`）误拦率为 **`0 / 80`（`0.0%`）**；非阻断 `MEDIUM` 提醒仅触发 **`2 / 80`（`2.5%`）**（均为真实修改共享缓存初始化与工作流事件发布的提交；纯改 `log.error` / `log.info` 日志文案的真实提交 `91a71f5c`、`42b5dd19` **实现 `0` 误报**）。
   - **13 组真实仓库故障注入与无害改动反例**：**`6 / 6`（`100%`）真实漏改全部抓获**（含 `PortalOrderDao` 漏写 XML、无 `@TableName` 的 MBG 生成实体 `OmsOrder` 加字段漏同步 `OmsOrderMapper.xml` `<resultMap>`、`mall.sql` 加列漏改 `OmsOrder`、`cancelOrder` 改订单状态提醒 `OrderTimeOutCancelTask` 等旁路、RabbitMQ 死信 `CancelOrderSender → CancelOrderReceiver`、`RuoYi-Vue-Plus` `sys_oss_config` 缓存联动）；**7 组无害改动 `0 / 7`（`0.0%`）零误报**（包括在 `cancelOrder.setStatus(4); // closed` 后加行尾注释、单行注释、空行、只读查询注释、`// cotouch-ack` 行内确认及真实日志提交）。
3. **10 类跨层生产事故 + 6 类日常正常改动同场基准** —— [`benchmarks/run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py)：

| 检查手段 | 拦住跨层漏改 *(共 10 类真实事故)* | 正常改动误报 *(共 6 类日常操作)* | 原因说明 |
| --- | :---: | :---: | --- |
| **编译与语法类型检查** *(`javac` / `tsc` / SQL / XML)* | `0 / 10` | `0 / 6` | 单文件语法与类型全部合法，断掉的是跨层隐式契约 |
| **普通 `import` 引用图 1 跳提醒** | `2 / 10` | `6 / 6` *(100% 误报)* | 抓不到 `.xml`、`.sql`、同表定时任务、HTTP、MQ、Redis、前后端权限码等 8 类无 `import` 耦合，且稍微改点代码就乱报警 |
| **`codebase-memory-mcp 0.12.1`** *(调用链 / 全语法树图 1 跳)* | `1 ~ 3 / 10` | `6 / 6` *(100% 误报)* | 连不上数据库表、`.xml`、MQ 队列与跨栈权限码；改一行注释或纯查询方法都会把邻居文件全报一遍 |
| **`cotouch check-diff` *(零配置即刻模式)*** | **`10 / 10`** *(直指具体漏改文件)* | **`0 / 6` *(零误报)*** | 精准校验跨层结构与数据通道契约，自动抵消注释/纯日志/只读查询改动 |

### 在 7 个知名开源大仓里零配置抓出了什么？（0 行人工文档）

- **[`elunez/eladmin`](https://github.com/elunez/eladmin) *(2.1 万星 Spring Boot + JPA + Redis + RBAC 后台 —— `v2.9` 引擎冻结后全新纯盲测仓)***：在 `engine/cotouch/*.py` 冻结（`SHA-256: 7b8bf5cb6360...`）后首次克隆直跑，热缓存仅 **0.11 秒**（抽出 138 个接口、45 张 JPA/SQL 表、59 条 `@PreAuthorize` 权限通道、9 条 Redis 缓存通道），无历史静态 `R@10 / R@38 / R@71` 全面超越 `untyped_import` 与 `codebase-memory-mcp`，聚焦提交 `R@10` 达 **`47.22%`**（超越 `import + Git 历史` 的 `43.33%`，`R@71` 达 **`67.50%`** vs `56.18%`）。
- **[`macrozheng/mall`](https://github.com/macrozheng/mall) *(6 万星 Java 电商系统)***：对 `OmsPortalOrderServiceImpl#cancelOrder` 方法级切片时，自动回溯上游触发入口（`POST /order/cancelUserOrder` 与 `@RabbitListener CancelOrderReceiver`），通过 `<resultMap>` 反向绑定 70+ 个无 `@TableName` 的 MBG 实体，揪出 **`@Scheduled` 超时关单任务 `OrderTimeOutCancelTask`** 与**管理端 `OmsOrderServiceImpl`**，并穿透 RabbitMQ 死信延迟队列直连 `CancelOrderSender → CancelOrderReceiver`（聚焦提交 `R@10` 达 **`60.76%`**，`R@38` 达 **`66.20%`**）。
- **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro) *(3 万星多模块企业系统，7,331 个源码文件)***：增量热缓存仅需 **0.43 秒**扫完 40+ 个 Maven 子模块（抽出 25,756 个方法区间、1,481 条 `@PreAuthorize` 权限通道、25 条事件/MQ 通道、26 条缓存通道与 4 把分布式锁），在支付与交易表上精准标出 **`PayOrderExpireJob`、`PayOrderSyncJob`、`TradeOrderAutoCancelJob`** 与跨子域 `AfterSaleServiceImpl`。
- **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus) &amp; [`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot)**：穿透 `BaseMapperPlus<Entity, Vo>` 与 140 个 `@SaCheckPermission` 权限点，通过共享 Redis Key **`online_tokens`** 跨模块串联 `UserActionListener`、`UserLoginSuccessListener` 与 `SysUserOnlineController`；在 `JeecgBoot` 同仓内自动发现 **22 个前端状态源（11 个 Pinia + 11 个模块级单例 Vue 3 Composable）**、174 张数据库表、52 条事件通道，以及 **11 组后端 Java `@RequiresPermissions` ↔ 前端 Vue 3 `v-auth` 跨栈权限桥接**（如 `OpenApiAuthController` ↔ `OpenApiAuthList.vue`）。
- **[`Netflix/dispatch`](https://github.com/Netflix/dispatch) *(Python FastAPI)* &amp; [`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin) *(纯前端 Vue 3 + Pinia)***：零配置抽出 290 个 FastAPI 接口、29 条异步任务/信号通道与 SQLAlchemy 表写通道，以及纯前端工程的 121 条嵌套路由、10 条 `mitt` EventBus 通道与 6 个全局 Pinia Store 读写通道。

> **想查证底层的 1,600+ 笔 Git 真实提交回放数据与一键复现脚本？** 完整的横向对比指标与 6 份原始评测 JSON 已放在 [`benchmarks/README.md`](benchmarks/README.md)。

---

<details>
<summary><b>诚实的能力边界矩阵（点击展开各语言解析精度与抽取范围）</b></summary>

<br/>

| 技术栈 / 层级 | 解析精度 | 抽取范围 |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **结构化确定性（`EXTRACTED`）** | 平衡括号注解解析（`@RequestMapping` 数组、`method=` 属性、剥离注释、排除 `@ControllerAdvice`）、按 `package + import` 消歧的全类型代码图（`Controller`、`Service`、`Component/Rule/Guard`、`ReqVO/RespVO/DTO`、`DO/Entity`、`Convert`、`Enum`、`Mapper`、`Job`）、`@TableName` / `@TableField` 映射、ORM 与协作者方法调用读写分离，以及基于执行点作用域的原生 SQL（`JdbcTemplate` 文本块、`EntityManager.createNativeQuery`、`@Select/@Update/@Insert/@Delete/@Query`，不误判日志字符串）。 |
| **MyBatis Mapper XML & SQL DDL** | **结构化确定性（`EXTRACTED`）** | 按版本号自然排序重放 DDL（`CREATE`、`ALTER ADD/DROP/RENAME COLUMN`、`DROP TABLE/VIEW`）、`<resultMap>` 字段映射、`<include refid>` 片段展开，以及语句级 **`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`** 分离。 |
| **Python（标准库 `ast`：FastAPI / Flask / Django）** | **结构化确定性（`EXTRACTED`）** | 基于 Python 标准库 `ast` 解析 `APIRouter`/`Blueprint`/Django `urls.py` 路由、SQLAlchemy/SQLModel/Django ORM 模型（含 `Column` 重命名与 `Meta.db_table`）、Pydantic/dataclass/TypedDict fields、函数级符号调用切片、相对模块导入及 AST 级 ORM / `execute(text(...))` 读写分离。 |
| **前端、Next.js/Nuxt、Monorepo 与 TS ORM** | **结构化 + 启发式（`EXTRACTED` / `INFERRED`）** | Vue Router（平衡花括号嵌套 `children` 解析）、React Router `<Route>`、Next.js App/Pages Router（`page.tsx` + `route.ts` 动词导出）与 Nuxt `pages/` + `server/api/`、Pinia/Zustand/Redux 全局 Store（`READS_STORE` / `WRITES_STORE`）、Prisma（`@@map` 读写分离）与 Drizzle（`pgTable`/`mysqlTable` 列与读写边）、TS 接口 + Zod `z.object` 字段、同仓 Monorepo `@/` 别名解析与 `CALLS_HTTP` 边。 |
| **Go（`Gin` / `Chi` / `net/http`）** | **启发式（`INFERRED`）** | 路由处理函数及内嵌 SQL `READS_TABLE` / `WRITES_TABLE` 引用。 |
| **TLA+ 形式化模型（`.tla`）** | **结构化确定性（`EXTRACTED`）** | 模块符号与 `Inv_*` 安全不变量，经 `@tla-spec:Model.tla#Inv_*` 锚定后自动将后续触及改动升级为 `T2`。 |

</details>

---

## 与同类工具的互补关系及致谢

- **与 LSP / [Serena](https://github.com/oraios/serena) 及 [Graphify](https://github.com/Graphify-Labs/graphify) 互补使用**：精确符号重命名与编译器级跳转用 Serena / LSP；接手陌生多模态项目全貌理解用 Graphify（~40 种语言 Tree-sitter 聚类）；而在**动手改业务代码、表结构、DTO 或全局 Store 之前**，用零依赖的 `cotouch` 查清**同表/同 Store 旁路写入方、MyBatis `.xml` 跨层联动与业务契约漂移**。
- **开源致谢**：感谢 **[Graphify](https://github.com/Graphify-Labs/graphify)** *（本地确定性图谱与零 CDN HTML 可视化灵感；`cotouch` 为纯 Python 标准库独立实现）*、**[TLA+ (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *（表写入通道桥接并发状态机校验）*、**[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *（CLI 优先的多智能体 Skill 封装）*、**[Obsidian](https://obsidian.md/)** 与 **[Andrej Karpathy 的 LLM 编程准则](https://x.com/karpathy/status/2015883857489522876)**。

---

## 隐私与安全边界

- **100% 本地离线执行**：仅使用 Python 3.10+ 标准库与本地 `git`（不启用 `shell=True`），零网络请求、零 API Key、零遥测。
- **兄弟仓物理只读保证**：`siblingRepos` 中的外部仓库严格只读，详见 [SECURITY.md](SECURITY.md)。

---

## 贡献与开源许可

欢迎提交语言扫描器增强、真实开源项目示例与 Bug 反馈！请参阅 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。

本项目基于 **MIT License** 开源发布，详见 [LICENSE](LICENSE)。
