<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="deep-graph logo"/>
</p>

<h1 align="center">deep-graph</h1>

<p align="center">
  <b>终结多层与多仓代码库中“改一处、漏三处”的跨层漏改回归。</b>
  <br/>
  面向 AI 编程智能体的零依赖代码与数据契约血缘图 + 双轴业务真相层 + 反作弊三指纹水位门禁 + TLA+ 状态机形式化桥接引擎。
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

AI 编程智能体非常擅长修改你指给它的那一个文件，却极易漏掉**纯 `grep` 搜不到的隐式耦合触点**：读写同一张表的第三份独立 MyBatis XML、跨前端兄弟仓的 `ReqVO`/`RespVO` 字段映射、绕过常规 Service 直接改状态列的定时任务或管理员更正旁路，以及“代码实现早已偏离已确认需求决策”的契约漂移。

`deep-graph` 通过四层闭环解决跨层漏改问题：
1. **Level-0 零文档即刻代码与契约血缘图（`brief` / `query` / `export`）** — 无需预先建图即可在任意仓库秒级运行：抽取路由（Spring、FastAPI/Flask/Django 标准库 AST、Next.js/Nuxt、Vue/React Router）、Service、`ReqVO/RespVO/DTO/Zod`、`DO/Entity/Prisma/Drizzle`、`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`、前端全局状态（Pinia/Zustand/Redux `READS_STORE` / `WRITES_STORE`）以及同仓 Monorepo / 跨仓前端 `CALLS_HTTP` 调用链。
2. **双轴业务真相节点（`docs/deep-graph/*.md`）** — 兼容 Obsidian 的纯 Markdown 节点，严格区分**应然**（已确认需求/契约/决策编号）与**实然**（当前代码与表结构），精准暴露 `[CONTRACT_DRIFT]`、`[AMBIGUOUS:AMB-xxx]` 待裁决台账与后端/前端专属**防漏改爆炸半径雷达**。
3. **反作弊水位门禁（支持 `strict-tree` 与团队 PR 零冲突 `structural` 双模式）** — 支持零外部进程的原生 **JUnit 5**、**Pytest**、**Node/Vitest** `<1s` 门禁；多人并行分支团队可开启 `"watermarkMode": "structural"` 仅锁定契约表面，日常内部逻辑 PR 零 `graph-state.json` 合并冲突。
4. **空间拓扑 → 时间状态机桥接** — `query --writers` 一键从代码图机械导出改写目标数据库表或前端全局 Store 的常规入口与定时任务/路由守卫/拦截器旁路写入通道，并通过 `@tla-spec:Model.tla#Inv_*` 将触及不变量的改动自动升级为 `T2`。

<p align="center">
  <img src="assets/graph-preview.svg" width="900" alt="deep-graph 交互式知识图谱、常规与旁路写入通道、双轴业务规则及防漏改雷达预览"/>
</p>

---

## 10 秒实机体验（零依赖，开箱即跑）

克隆仓库后无需 `pip install`，直接用 Python 3.10+ 标准库在内置的 [`examples/demo-shop/`](examples/demo-shop/) 合成示例上体验：

```bash
python scripts/deep_graph_cli.py brief  --root examples/demo-shop OrderService
python scripts/deep_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/deep_graph_cli.py query  --root examples/demo-shop --writers orders
python scripts/deep_graph_cli.py query  --root examples/demo-shop --field orders.total_cents
python scripts/deep_graph_cli.py query  --root examples/demo-shop --rule RULE-ORD-01
```

`query --writers orders` 实机输出（同时揪出常规写入服务与定时对账旁路写入方，供 TLA+ 建模）：

```json
{
  "mode": "writers",
  "target": "orders",
  "found": true,
  "tables": ["orders"],
  "mappedEntities": ["be:class:OrderDO"],
  "xmlWriteChannels": [
    { "xml": "be:xml:mapper/OrderMapper.xml", "relation": "LOCKS_TABLE",  "evidence": "mapper/OrderMapper.xml#lockForCapture" },
    { "xml": "be:xml:mapper/OrderMapper.xml", "relation": "WRITES_TABLE", "evidence": "mapper/OrderMapper.xml#markCaptured" }
  ],
  "normalWriters": [
    { "entity": "be:class:OrderService", "role": "service", "channel": "CALLS_REPO_WRITE -> be:class:OrderMapper" }
  ],
  "bypassAndAsyncWriters": [
    { "entity": "be:class:OrderRecoveryJob", "role": "job", "channel": "CALLS_REPO_WRITE -> be:class:OrderMapper" }
  ],
  "tlaSpecs": [
    "@tla-spec:OrderSettlement.tla#Inv_CapturedAmountImmutable",
    "@tla-spec:OrderSettlement.tla#Inv_NoDoubleCapture"
  ]
}
```

---

## 什么时候该用 `deep-graph`（什么时候不该用）

先跑 `deep-graph doctor --root /path/to/project`，引擎会基于耦合信号诚实给出建图分级建议：

| 项目特征 | `doctor` 诊断结论 | 推荐接入档位 |
| --- | --- | --- |
| 任意项目的 Day-1 零成本尝鲜（或 <5k 行轻量应用） | `SKIP_OR_README_ONLY`（**Level-0 零文档模式**） | 无需 `init`、不向工作区写任何文件，直接跑 `deep-graph brief --diff`、`query --writers/--field` 与 `export` 交互式血缘图。 |
| 中型后端服务或独立前端 SPA（5k–25k 行、共享表或全局 Store） | `LITE` | `init --preset auto`（内置 `vue`/`react`/`nextjs`/`fastapi`/`nestjs`/`go`/`spring-mybatis*`）+ 6–15 个核心 `flows/` 与 `lineage/` 节点。 |
| 大型多层/多仓系统（25k+ 行、前后端分仓或 Monorepo、多 XML 共表、并发锁与 TLA+） | `FULL` | 20–60 个高内聚节点 + 防漏改雷达 + 100% 分母覆盖门禁 + 原生 JUnit/Pytest/Vitest 门禁（多人并行 PR 推荐 `"watermarkMode": "structural"`，单兵强管控可用 `"strict-tree"`）。 |

---

## 60 秒接入你的项目

```bash
# 通过 Git URL 直接安装 `deep-graph` 全局 CLI（零第三方依赖）：
uv tool install git+https://github.com/Malommmm/deep-graph.git
# 或：pipx install git+https://github.com/Malommmm/deep-graph.git

# 0. Level-0 零文档即刻使用（无需先建 docs/deep-graph/，不污染工作区）：
deep-graph brief  --root /path/to/your-project --diff
deep-graph query  --root /path/to/your-project --writers orders
deep-graph export --root /path/to/your-project --out /tmp/graph.html

# 1. 机械诊断是否值得建图，并按自动探测的技术栈预设初始化目录
#    内置预设：auto | spring-mybatis-vue | spring-mybatis | fastapi | nestjs | nextjs | vue | react | go | generic
deep-graph doctor --root /path/to/your-project
deep-graph init   --root /path/to/your-project --preset auto

# 2. 扫描路由、全类型契约图与读写分离边，并自动聚类生成节点初稿骨架
deep-graph scan  --root /path/to/your-project --write-code-graph
deep-graph draft --root /path/to/your-project --out-dir /tmp/drafts

# 3. 一键生成 AI 防漏改交底单，或查询爆炸半径、表/Store 写入通道、跨层字段血缘
deep-graph brief --root /path/to/your-project OrderService
deep-graph query --root /path/to/your-project --impact OrderService
deep-graph query --root /path/to/your-project --writers orders        # 或 --writers useCartStore
deep-graph query --root /path/to/your-project --field orders.total_amount
deep-graph query --root /path/to/your-project --rule RULE-ORD-01

# 4. 编码前做 T0/T1/T2 机械分级；重构改名后一键按 Git rename 修复断链锚点
deep-graph triage      --root /path/to/your-project
deep-graph fix-anchors --root /path/to/your-project --apply

# 5. 校验 100% 分母覆盖率与锚点存活，推进三指纹水位
deep-graph verify --root /path/to/your-project --strict-100
deep-graph sync   --root /path/to/your-project --advance-watermark --repin-gate "initial bootstrap"

# 6. 在真实 Git 历史提交上量化评测共同修改召回率（自动时间切分防泄露）
deep-graph eval --root /path/to/your-project --split-at auto
```

## 多智能体工具安装（CLI 按需调用，零常驻 MCP 底座税）

- **全局 CLI（`uv` / `pipx` 直连 Git URL）**：`uv tool install git+https://github.com/Malommmm/deep-graph.git`（或 `pipx install git+https://github.com/Malommmm/deep-graph.git`）
- **Antigravity 插件**：`git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/deep-graph`（自动识别根目录 `plugin.json` + `skills/deep-graph/SKILL.md`）
- **Claude Code / Codex 技能**：`git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/deep-graph` 或 `~/.agents/skills/deep-graph`（内置 `.claude-plugin/plugin.json` 与 `.codex-plugin/plugin.json`）
- **Gemini CLI 扩展**：`gemini extensions install https://github.com/Malommmm/deep-graph.git`（自动识别 `gemini-extension.json` → `SKILL.md`）
- **项目内固定版本副本（推荐用于 CI 门禁钉死）**：`python scripts/deep_graph_cli.py vendor --dest <your-repo>/scripts/deep_graph_engine`

---

## 量化回放评测（`deep-graph eval`）

`deep-graph` 内置基于真实 Git 共同修改提交的历史回放评测器（`eval`），自动以图谱首次入库提交为界做前后时间切分（`--split-at auto`）以**杜绝答案泄露**。在三仓企业级生产项目（约 3,700 个受监控后端/SQL/契约文件 + 双前端仓，54 个图谱节点，`postGraph` 严格样本外分桶）上的实测对比：

| 指标 | v2.1 基线（窄后缀图） | v2.5 全类型契约图 + 聚焦降噪 |
| --- | --- | --- |
| **样本外种子文件零命中率** | 33.7% | **2.1%** |
| **`ReqVO` / `RespVO` 数据契约漏掉率** | 100.0% | **30.8% – 34.7%** |
| **样本外共同修改召回率** | 34.4%（中位数推荐 64 文件） | **57.2%**（紧凑 ≤39 文件）/ **66.4%**（全量并集） |
| **热缓存 `verify --strict-100` 耗时** | ~10.5 秒 | **< 0.3 秒**（`.git/` 2 秒防竞态增量缓存） |

---

## 诚实的能力边界矩阵

| 技术栈 / 层级 | 解析精度 | 抽取范围 |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **结构化确定性（`EXTRACTED`）** | 平衡括号注解解析（`@RequestMapping` 数组、`method=` 属性、剥离注释、排除 `@ControllerAdvice`）、按 `package + import` 消歧的全类型代码图（`Controller`、`Service`、`Component/Rule/Guard`、`ReqVO/RespVO/DTO`、`DO/Entity`、`Convert`、`Enum`、`Mapper`、`Job`）、`@TableName` / `@TableField` 映射及 ORM 写方法调用。 |
| **MyBatis Mapper XML & SQL DDL** | **结构化确定性（`EXTRACTED`）** | 按版本号自然排序重放 DDL（`CREATE`、`ALTER ADD/DROP/RENAME COLUMN`、`DROP TABLE/VIEW`）、`<resultMap>` 字段映射、`<include refid>` 片段展开，以及语句级 **`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`** 分离。 |
| **Python（标准库 `ast`：FastAPI / Flask / Django）** | **结构化确定性（`EXTRACTED`）** | 基于 Python 标准库 `ast` 解析 `APIRouter`/`Blueprint`/Django `urls.py` 路由、SQLAlchemy/SQLModel/Django ORM 模型（含 `Column` 重命名与 `Meta.db_table`）、Pydantic/dataclass/TypedDict 字段、相对模块导入及 AST 级 ORM `READS_TABLE` / `WRITES_TABLE` 分离。 |
| **前端、Next.js/Nuxt、Monorepo 与 TS ORM** | **结构化 + 启发式（`EXTRACTED` / `INFERRED`）** | Vue Router（平衡花括号嵌套 `children` 解析）、React Router `<Route>`、Next.js App/Pages Router（`page.tsx` + `route.ts` 动词导出）与 Nuxt `pages/` + `server/api/`、Pinia/Zustand/Redux 全局 Store（`READS_STORE` / `WRITES_STORE`）、Prisma（`@@map` 读写分离）与 Drizzle（`pgTable`/`mysqlTable` 列与读写边）、TS 接口 + Zod `z.object` 字段、同仓 Monorepo `@/` 别名解析与 `CALLS_HTTP` 边。 |
| **Go（`Gin` / `Chi` / `net/http`）** | **启发式（`INFERRED`）** | 路由处理函数及内嵌 SQL `READS_TABLE` / `WRITES_TABLE` 引用。 |
| **TLA+ 形式化模型（`.tla`）** | **结构化确定性（`EXTRACTED`）** | 模块符号与 `Inv_*` 安全不变量，经 `@tla-spec:Model.tla#Inv_*` 锚定后自动将后续触及改动升级为 `T2`。 |

---

## 与 Graphify 的互补定位

`deep-graph` 深受 [Graphify](https://github.com/Graphify-Labs/graphify) 启发，两者面向研发周期的不同阶段，**完全可以并存互补**：

| 维度 | [Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify) | `deep-graph` |
| --- | --- | --- |
| **核心场景** | 接手陌生项目时，自底向上把代码、文档、PDF、图片迅速建成可遍历的多模态概念图 | 复杂业务长期迭代（Day-2）中，防止跨层/跨仓漏改、业务契约漂移与并发状态机回退 |
| **运行时依赖** | `tree-sitter`（~40 种语言）、`networkx`、Leiden 聚类（`graspologic`）及可选视觉/语音模型 | **零第三方依赖**（纯 Python 3.10+ 标准库 + `git`，19 个文件可直接 vendor 进项目） |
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
