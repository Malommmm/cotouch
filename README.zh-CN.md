<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="deep-graph logo"/>
</p>

<h1 align="center">deep-graph</h1>

<p align="center">
  <b>终结 AI 改多层代码库时“改一处、漏三处”的跨层漏改回归。</b>
  <br/>
  零依赖揪出数据库表与全局 Store 的全部改写入口（含定时任务、原生 SQL 与路由守卫旁路）、追踪跨层字段改名、拦截需求契约与代码漂移，并在 &lt;1s 原生 CI 中守住底线。
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md"><b>简体中文</b></a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/deep-graph/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/deep-graph/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License: Apache-2.0"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
</p>

---

AI 编程智能体非常擅长修改你指给它的那一个文件，却极易漏掉**纯 `grep` 搜不到的隐式耦合触点**：在路由守卫或请求拦截器里被暗中重置的 Pinia/Zustand 全局 Store、前后端 `ReqVO`/Zod/TS 接口改名漏同步的字段、读写同一张表的另一份 MyBatis XML 或 Prisma/Drizzle 查询、绕过主流程直接改状态列的定时补偿任务，以及早已偏离产品决策的契约漂移。

`deep-graph` 为 AI 编程提供普通调用图与 `grep` 给不出的四项关键上下文：
1. **表与全局状态的全量写入/旁路通道审计（`query --writers`）** — 精准分离常规业务写入方与**旁路暗门**（`@Scheduled` 定时任务、`JdbcTemplate` / 原生 SQL 执行点、管理端纠错接口、前端路由守卫与拦截器），且不会被普通日志字符串里的 SQL 关键词误导。
2. **一页式改前防漏改交底单（`brief`）** — **零配置直跑任意裸仓库**（不向工作区写文件）：一页汇总耦合代码触点、同表/同 Store 其他写入方、`数据库列 ↔ Entity ↔ DTO/Zod ↔ 前端` 跨层字段映射与高危触发项。
3. **需求契约 vs 代码现状漂移追踪（`docs/deep-graph/*.md`）** — 按需建立兼容 Obsidian 的纯 Markdown 业务节点，把已确认的业务规则与当前代码现实分开记录，主动暴露 `[CONTRACT_DRIFT]` 与 `[AMBIGUOUS:AMB-xxx]` 待确认清单，防止 AI 把历史 Bug 当成业务规则。
4. **&lt;1s 团队 PR 零冲突原生 CI 门禁** — 提供零外部进程的 **JUnit 5**、**Pytest**、**Node/Vitest** 原生测试（`"structural"` 模式仅锁定接口/表/字段/Store 契约表面，多人并行提 PR 零合并冲突；可选挂载 `@tla-spec` 守护并发状态机不变量）。

<p align="center">
  <img src="assets/graph-preview.svg" width="900" alt="deep-graph 交互式知识图谱、常规与旁路写入通道、双轴业务规则及防漏改雷达预览"/>
</p>

---

## 快速开始（2 步搞定 —— 本质就是一个 Skill）

无需 `pip install` 第三方包、无需数据库、无需 API Key，**更不需要背任何命令行参数**（仅需系统自带的 Python 3.10+ 标准库与 `git`）。

### 1. 一行命令把 `deep-graph` 装进你的 AI 编程工具

任选你正在使用的工具：

```bash
# Claude Code
git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/deep-graph

# Codex / Cursor / 通用 .agents
git clone https://github.com/Malommmm/deep-graph.git ~/.agents/skills/deep-graph

# Google Antigravity
git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/deep-graph

# Gemini CLI
gemini extensions install https://github.com/Malommmm/deep-graph.git
```

### 2. 直接用自然语言对 AI 说话即可

安装完成后，AI 会按需在后台调用引擎，零常驻 MCP Token 损耗：

| 你的场景 | 直接对 AI 说的话 |
| --- | --- |
| **日常改代码前防漏改** *（零配置，不写任何文档）* | *“改 `OrderService`（或 `useCartStore`）之前，先用 `deep-graph` 查一下关联了哪些表、旁路任务和前端页面。”* |
| **一键看交互式血缘图** | *“用 `deep-graph` 给当前项目导出一份交互式 `graph.html` 血缘图。”* |
| **为项目建长期图谱与 CI 门禁** | *“用 `deep-graph` 评估当前项目是否值得建图，帮我初始化图谱草稿并接入团队 PR 零冲突门禁。”* |

> **内置 `doctor` 过度设计护栏**：AI 不会盲目给小项目塞重文档。`<5k` 行项目自动保持 **零文档模式**；中型项目（`5k–25k` 行）推荐 **Lite 模式**（仅维护 6–15 个核心流转/状态节点）；大型或多仓系统（`25k+` 行）才启用 **Full 模式**（`docs/deep-graph/` + JUnit / Vitest / Pytest 原生门禁，多人并行分支默认推荐 `"structural"` 零冲突水位）。

<details>
<summary><b>高级选项：独立 CLI 命令与 10 秒本地示例（Skill 底层实际调用的命令）</b></summary>

<br/>

如果你希望在终端或 CI 流水线中直接运行，可通过 `uv tool install git+https://github.com/Malommmm/deep-graph.git` 安装全局命令，或直接对仓库自带的 [`examples/demo-shop/`](examples/demo-shop/) 示例试跑：

```bash
# 一键生成 Markdown 防漏改交底单（耦合触点 + 常规/旁路写点 + 业务规则 + 雷达）
python scripts/deep_graph_cli.py brief  --root examples/demo-shop OrderService

# 查询数据库表/前端 Store 写入通道或跨层字段血缘
python scripts/deep_graph_cli.py query  --root examples/demo-shop --writers orders
python scripts/deep_graph_cli.py query  --root examples/demo-shop --field orders.total_cents

# CI 严格校验 100% 覆盖率与零死链，或将引擎 vendor 进业务仓固定门禁版本
python scripts/deep_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/deep_graph_cli.py vendor --dest <your-repo>/scripts/deep_graph_engine

# 可选：以极薄 3 工具 stdio MCP 服务运行（仅暴露 brief / writers / verify，供 MCP 客户端发现）
python scripts/deep_graph_cli.py mcp --root /path/to/your-project
```

项目启用 **Lite / Full** 模式后生成的 `docs/deep-graph/` 结构（兼容 Obsidian 直接打开）：

```text
docs/deep-graph/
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

`deep-graph` 会自动探测工程形态（`preset: "auto"`），原生支持以下 **4 类软件项目**（从纯前端到多仓全栈）：

| 项目类型 | 支持的主流技术栈（自动识别预设） | 核心帮你防住哪些漏改与隐性 Bug |
| --- | --- | --- |
| **纯前端独立工程**<br/>*(Standalone Frontend)* | **Vue 3 / React / Vite**<br/>*(Vue Router、React Router、Pinia、Zustand、Redux Toolkit、Axios/Fetch、TS)* | 页面路由 → 视图组件渲染链、全局 Store **常规组件写点 vs 路由守卫/拦截器异步写点分离**（如查 `useCartStore` 被谁偷偷改了）、前端表单与 TS 接口字段血缘、外部 API 调用地图、8 项前端专属漏改雷达 + Node/Vitest 零依赖门禁 |
| **现代全栈前端应用**<br/>*(Full-Stack Web)* | **Next.js（App &amp; Pages Router）/ Nuxt**<br/>*(Route Handlers、`server/api`、Prisma、Drizzle、Zod、Zustand/Pinia)* | 单仓自动贯通 `页面路由 → 组件请求 → app/api 服务端路由 → Prisma/Drizzle 表读写分离 → Zod/TS 契约字段` 全链路 |
| **后端微服务与单体**<br/>*(Backend Services)* | **Java / Kotlin** *(Spring MVC + MyBatis / JPA)* · **Python** *(FastAPI / Flask / Django 标准库 AST)* · **Node.js** *(NestJS / Express / Hono)* · **Go** *(Gin / Chi / `net/http`)* | 接口拓扑、语句级 `READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE` 读写锁分离、定时任务与管理端旁路写点机械导出（桥接 TLA+ 并发状态机）、`数据库列 ↔ Entity ↔ Convert ↔ DTO` 跨层字段血缘 |
| **同仓 Monorepo 与前后端分仓系统**<br/>*(Monorepo &amp; Multi-Repo)* | **同仓多包** *(`apps/web` + `apps/api`、`packages/*`)* 或 **跨仓分离** *(后端主仓 + 只读 `-web` / `-admin` 前端兄弟仓)* | 跨子包 `@/` 路径别名解析、网关前缀剥离将前端 `CALLS_HTTP` 直连后端接口与底层数据库表；多人并行提 PR 支持 `"structural"` 契约表面水位零冲突 |

> **不适用场景**：一次性算法脚本、极简无状态 CLI 小工具，或纯非代码办公文档目录（独立财务 Excel 核算台账、行政规章制度、纯项目管理排期表）。

---

## 公开多仓库可复现评测（[`benchmarks/README.md`](benchmarks/README.md)）

拒绝无法复现的“私有跑分”与不对称截断——[`benchmarks/run_oss_benchmark.py`](benchmarks/run_oss_benchmark.py) 在 **3 个公开企业级仓库**（含 **2 个引擎逻辑零改动的纯盲测仓库** `macrozheng/mall` 与 `dromara/RuoYi-Vue-Plus`）上，以 **100% 零文档模式**与 5 万星 Tree-sitter 代码图引擎 [`codebase-memory-mcp` (`v0.12.1`)](https://github.com/DeusData/codebase-memory-mcp) 及连接度排序 Import 图同场回放历史多文件提交。

所有方法均按各自排序**对称截断至前 `k` 个文件（双边硬上限 `<= k`）**，基线采用 Adamic-Adar 多路径连接度排序（绝不按字母序随机截断）：

| 公开仓库 *(固定 Commit)* | 预测方法 *(双边对称截断 `<= k`)* | `k = 10` *(召回 / F1)* | `k = 20` *(召回 / F1)* | `k = 38` *(召回 / F1)* | `k = 71` *(召回 / F1)* | `MapperXML` (`@38`) |
| --- | --- | :---: | :---: | :---: | :---: | :---: |
| **[`macrozheng/mall`](https://github.com/macrozheng/mall)**<br/>*(纯盲测 · 625 文件 · 104 XML · 热缓存 `0.04s`)* | `untyped_import_2hop` *(连接度)*<br/>`codebase-memory-mcp 0.12.1`<br/>**`deep-graph`（零文档）** | 34.56% / 0.2865<br/>30.75% / 0.2374<br/>**41.52% / 0.3513** | 41.18% / 0.2686<br/>40.90% / 0.2057<br/>**48.72% / 0.3205** | 46.58% / 0.2543<br/>49.62% / 0.1628<br/>**55.53% / 0.3080** | 49.69% / 0.2487<br/>**58.34%** / 0.1241<br/>57.44% / **0.3041** | 0.00%<br/>0.29%<br/>**55.71%** |
| **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro)**<br/>*(主评测 · 7,331 文件 · 443 表 · 热缓存 `1.31s`)* | `untyped_import_2hop` *(连接度)*<br/>`codebase-memory-mcp 0.12.1`<br/>**`deep-graph`（零文档）** | 24.90% / 0.2295<br/>21.10% / 0.1910<br/>**26.69% / 0.2468** | 35.33% / 0.2248<br/>29.58% / 0.1805<br/>**36.18% / 0.2393** | **45.44%** / 0.1990<br/>37.93% / 0.1487<br/>44.29% / **0.2217** | **52.37%** / 0.1620<br/>48.36% / 0.1154<br/>48.43% / **0.2183** | 0.00%<br/>0.00%<br/>**40.32%** |
| **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus)**<br/>*(纯盲测 · 731 文件 · 热缓存 `0.11s`)* | `untyped_import_2hop` *(连接度)*<br/>`codebase-memory-mcp 0.12.1`<br/>**`deep-graph`（零文档）** | **31.59%** / 0.2380<br/>30.54% / 0.2155<br/>30.91% / **0.2521** | **43.55%** / 0.2362<br/>40.68% / 0.1901<br/>39.27% / **0.2431** | **54.74%** / 0.2216<br/>53.39% / 0.1645<br/>45.88% / **0.2357** | **63.61%** / 0.1987<br/>62.66% / 0.1455<br/>49.73% / **0.2355** | — |

- **3 个仓库 × 4 档预算（`k = 10, 20, 38, 71`）F1 全线第一**：`codebase-memory-mcp` 不加预算截断时在 `ruoyi-vue-pro` 上 2 跳中位数吐出 **`3,500` 个文件**（`F1 = 0.0138`），在 `mall` 上吐出 **`344` 个文件**（`F1 = 0.0671`）；`rg` 精确类名搜索平均召回仅 `13.19%`–`16.83%`。
- **独有的表级写入与旁路通道识别（`codebase-memory-mcp` 代码到表连接数为 `0`）**：`codebase-memory-mcp 0.12.1` 的 `WRITES` 边仅跟踪类成员变量赋值，与数据库 `Table` 节点连接数为 **`0`**；`deep-graph` 在纯盲测仓 `mall` 上零配置识别出 `oms_order` 的 `@Scheduled` 定时关单任务 **`OrderTimeOutCancelTask`** 与后台管理写入口 **`OmsOrderServiceImpl`**，在 `ruoyi-vue-pro` 上自动识别出 `PayOrderExpireJob` / `PayOrderSyncJob` 与 `TradeOrderAutoCancelJob` 等旁路写点。
- **一条命令完整复现**：详见 [`benchmarks/README.md`](benchmarks/README.md) 及 [`benchmarks/results/`](benchmarks/results/ruoyi-vue-pro.json) 下的三份原始评测产物。

---

## 诚实的能力边界矩阵

| 技术栈 / 层级 | 解析精度 | 抽取范围 |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **结构化确定性（`EXTRACTED`）** | 平衡括号注解解析（`@RequestMapping` 数组、`method=` 属性、剥离注释、排除 `@ControllerAdvice`）、按 `package + import` 消歧的全类型代码图（`Controller`、`Service`、`Component/Rule/Guard`、`ReqVO/RespVO/DTO`、`DO/Entity`、`Convert`、`Enum`、`Mapper`、`Job`）、`@TableName` / `@TableField` 映射、ORM 写调用，以及基于执行点作用域的原生 SQL（`JdbcTemplate` 文本块、`EntityManager.createNativeQuery`、`@Select/@Update/@Insert/@Delete/@Query`，不误判日志字符串）。 |
| **MyBatis Mapper XML & SQL DDL** | **结构化确定性（`EXTRACTED`）** | 按版本号自然排序重放 DDL（`CREATE`、`ALTER ADD/DROP/RENAME COLUMN`、`DROP TABLE/VIEW`）、`<resultMap>` 字段映射、`<include refid>` 片段展开，以及语句级 **`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`** 分离。 |
| **Python（标准库 `ast`：FastAPI / Flask / Django）** | **结构化确定性（`EXTRACTED`）** | 基于 Python 标准库 `ast` 解析 `APIRouter`/`Blueprint`/Django `urls.py` 路由、SQLAlchemy/SQLModel/Django ORM 模型（含 `Column` 重命名与 `Meta.db_table`）、Pydantic/dataclass/TypedDict 字段、函数级符号调用切片、相对模块导入及 AST 级 ORM / `execute(text(...))` 读写分离。 |
| **前端、Next.js/Nuxt、Monorepo 与 TS ORM** | **结构化 + 启发式（`EXTRACTED` / `INFERRED`）** | Vue Router（平衡花括号嵌套 `children` 解析）、React Router `<Route>`、Next.js App/Pages Router（`page.tsx` + `route.ts` 动词导出）与 Nuxt `pages/` + `server/api/`、Pinia/Zustand/Redux 全局 Store（`READS_STORE` / `WRITES_STORE`）、Prisma（`@@map` 读写分离）与 Drizzle（`pgTable`/`mysqlTable` 列与读写边）、TS 接口 + Zod `z.object` 字段、同仓 Monorepo `@/` 别名解析与 `CALLS_HTTP` 边。 |
| **Go（`Gin` / `Chi` / `net/http`）** | **启发式（`INFERRED`）** | 路由处理函数及内嵌 SQL `READS_TABLE` / `WRITES_TABLE` 引用。 |
| **TLA+ 形式化模型（`.tla`）** | **结构化确定性（`EXTRACTED`）** | 模块符号与 `Inv_*` 安全不变量，经 `@tla-spec:Model.tla#Inv_*` 锚定后自动将后续触及改动升级为 `T2`。 |

---

## 与 Graphify 的互补定位

`deep-graph` 深受 [Graphify](https://github.com/Graphify-Labs/graphify) 启发，两者面向研发周期的不同阶段，**完全可以并存互补**：

| 维度 | [Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify) | `deep-graph` |
| --- | --- | --- |
| **核心场景** | 接手陌生项目时，自底向上把代码、文档、PDF、图片迅速建成可遍历的多模态概念图 | 复杂业务长期迭代（Day-2）中，防止跨层/跨仓漏改、业务契约漂移与并发状态机回退 |
| **运行时依赖** | `tree-sitter`（~40 种语言）、`networkx`、Leiden 聚类（`graspologic`）及可选视觉/语音模型 | **零第三方依赖**（纯 Python 3.10+ 标准库 + `git`，20 个文件可直接 vendor 进项目；支持可选 3 工具 `deep-graph mcp` stdio 模式） |
| **真相模型** | 单轴现状抽取（`EXTRACTED` / `INFERRED` / `AMBIGUOUS`） | **双轴真相仲裁**（需求/决策契约的“应然” vs 代码的“实然”，机械暴露 `CONTRACT_DRIFT` 并强制台账闭环 `[AMBIGUOUS:AMB-xxx]`） |
| **契约与血缘深度** | 跨 ~40 种语言通用 AST 调用/导入图与社区聚类 | 深度企业数据契约链路（`表.列 ↔ XML/ORM ↔ DO ↔ Convert ↔ ReqVO/RespVO ↔ 前端`）+ 语句级 `READS / WRITES / LOCKS` 分离 |
| **CI 门禁强度** | `post-commit` / `--watch` 自动重建钩子 | **Fail-closed 反作弊门禁**：100% 分母覆盖、三枚内容指纹水位、逐节点 `--ack` 敷衍拦截、`--repin-gate` 审批留痕、JUnit/Pytest/Vitest 零进程原生门禁 |
| **形式化验证协同** | 架构依赖查询 | **`query --writers` → TLA+ `Next` 写入/旁路通道机械导出** + `@tla-spec` 不变量 `T2` 自动升档 |

---

## 隐私与安全边界

- **100% 本地离线执行**：仅使用 Python 3.10+ 标准库与本地 `git`（不启用 `shell=True`），零网络请求、零 API Key 需求、零遥测上报。
- **兄弟仓物理只读保证**：`siblingRepos` 中声明的外部前端/协作者仓库严格只读，任何命令绝不向兄弟仓写入或删除文件。
- **防篡改门禁钉死**：项目内 vendored 引擎与门禁测试均由 `gateFingerprint` 锁定，擅自放宽门禁会被立即拦截，直至由人工批准 `--repin-gate` 留痕。详见 [SECURITY.md](SECURITY.md)。

---

## 灵感来源与开源致谢（Inspirations & Acknowledgments）

`deep-graph` 的诞生站在众多优秀开源项目与工程思想的肩膀之上，在此致以诚挚感谢：

- **[Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify)** *（Apache-2.0，Safi Shamsi & Graphify Labs）* — 启发了我们“**用本地确定性可遍历图谱替代向量库盲搜**”的核心路线，以及关系边置信度分层（`EXTRACTED` / `INFERRED` / `AMBIGUOUS`）、上帝节点（God-Node）枢纽排序、SHA-256 增量缓存与零 CDN 单文件 `graph.html` 交互可视化理念。*（注：`deep-graph` 为纯 Python 标准库全新独立实现，未拷贝 Graphify 源码，亦与 Graphify Labs 无官方隶属或背书关系。）*
- **[TLA+ 与 TLC 模型检测器 (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *（MIT，图灵奖得主 Leslie Lamport & TLA+ Foundation）* — 启发了我们将**空间代码血缘图**与**时间并发状态机**打通：通过机械导出全量写入与定时/治理旁路通道（`query --writers`）喂给 TLA+ `Next` 关系，并以 `@tla-spec` 锚点守住已证明的并发安全不变量。
- **[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *（MIT，Affaan Mustafa 及社区贡献者）* — 启发了我们的**多智能体工具无关外壳设计**（以零常驻 MCP 税的 CLI 为核心，一套仓库同时原生适配 Claude Code、Codex、Antigravity、Cursor 与 Gemini CLI）、`doctor` 建图顾问、可选的 0-Token `pre-commit` 钩子，以及诚实的能力矩阵与供应链安全边界。
- **[Obsidian](https://obsidian.md/) 与纯文本 `[[wikilink]]` 知识库生态** — 启发我们将业务真相节点保持为人类与智能体皆可直接审阅编辑的纯 Markdown 双链文件，零私有格式锁定即可直接作为 Obsidian 知识库打开浏览。
- **[Andrej Karpathy 的 LLM 编程实践准则](https://x.com/karpathy/status/2015883857489522876)** — 启发了我们的反脑补与可验证闭环原则：遇到契约冲突强制暴露 `[AMBIGUOUS:AMB-xxx]` 登记台账交由人类拍板，并用可复现的 `eval` 回放指标度量每一次引擎改进。

---

## 贡献与开源许可

欢迎提交语言扫描器增强、真实开源项目示例与 Bug 反馈！请参阅 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。

本项目基于 **Apache License 2.0** 开源发布，详见 [LICENSE](LICENSE)。
