# `cotouch v5` 下一代架构正式定稿规范（Design Specification · 实战收敛定型版）

- **日期**：2026-12-28
- **状态**：Approved — Battle-Hardened & Finalized 2026-12-28（已完成两轮红蓝对抗、一线实战反驳去泡沫收敛、编译链/热路径物理核验与历史 15 版本防坑锚定）
- **目标版本**：`cotouch v5.0`（独立 `v5` 分支并行构建 `crates/` 模块化插件架构；按 **Step 0 探针 → M1 新价值垂直闭环 → M2 143 项黄金单测 1:1 后端迁移 → M3 扩展与双通道发版** 推进，未完成 1:1 回归对齐前绝不删旧 Python 内核）

---

## 一、立项初心与真实痛点（Intent & The Why）

### 1.1 我们真正服务的用户与分期聚焦战场
`cotouch` 服务的不是写 300 行玩具 Demo 的新手，而是维护**业务需求反复改了十几版、单仓或前后端/多服务多仓交织的复杂长周期项目**的开发者与研发团队：
- **技术栈全覆盖但拒绝首期摊大饼（分期垂直打穿）**：
  - **首期 M1 垂直闭环锁定范围**：100% 集中火力率先打穿 **主流纯前端核心栈**（`TS/JS + Vue 2/3 + React/TSX`）+ **Rust 全栈核心栈**（`Tauri #[tauri::command] ↔ invoke`、`Axum / Actix`、`SQLx`、`.proto` / `OpenAPI`），同时一次性跑通**大页结构骨架切片、全 IDE 抗压缩对账进度单、仓外本机需求时间线**三大新增支柱。
  - **二期 M2 主力后端 1:1 黄金契约接管**：按独立 `<500` 行插件模块逐栈迁入既有后端主力栈（`Java/Kotlin Spring/MyBatis/JPA`、`Go`、`Python FastAPI/SQLAlchemy`、`SQL DDL`、3 跳网关重写），100% 跑通从 `tests/test_engine.py` 抽取的 143 项历史魔鬼边界黄金测试集与 `10/10` 漏改基准。
  - **三期 M3 按需生态扩展**：在核心底座全绿基础上，以独立小插件扩展 `Next.js ('use server' / route.ts)`、`Prisma / Drizzle / Zod`、`Svelte 4/5`、`uni-app` 等框架（明确剔除 C# 与 C++，杜绝战线稀释）。
- **AI 模型与 IDE 环境参差现实**：
  - 很多开发者日常使用的是**智能分数不高的平价/中小编码模型**（天生容易顾头不顾尾、丢三落四），顶配大模型在长上下文与自动压缩后同样会失忆与遗漏；
  - **80% 的主流编辑器（Cursor、Windsurf、Trae、Codex、GitHub Copilot、Antigravity）并不具备 Claude Code 专属的完整生命周期拦截钩子**，只有 MCP 工具协议、静态规则文件与 Git 钩子。架构底座必须在**零生命周期钩子**的普通 MCP 编辑器中照样可靠生效。

### 1.2 拧成死结的三大真实灾难现场
1. **重前端巨型页面 → 塞爆上下文 → 自动压缩（`compact`）失忆 → 漏改联动或改塌全局**：
   复杂业务前端单页动辄 3,000+ 行（表单、表格、多个弹窗、`v-if` 多步骤流、生命周期时序与样式耦合在同一页面）。AI 整读几次大页就撑爆上下文触发自动压缩（`compact`），压缩后立刻忘掉改到了哪、哪处兄弟区块共享状态、哪条旧规矩不能碰；而若盲目只切 200 行孤岛代码喂给 AI 又不给全页结构骨架，AI 又极易改塌全局布局、`onMounted` 时序或撞上底部同名 CSS 类。（*注：物理边界诚实声明——`cotouch` 专治上下文撑爆、跨层契约漏改与需求失忆，并用 2 次连续同错熔断防止静态检查钩子卡死会话，不谎称静态工具能替代浏览器调试运行时异步竞态或 CSS 视觉错位。*）
2. **多版本需求叠加后的“人脑+AI 双重混乱、返工恐惧与甲方对账无据”**：
   需求改了十几个版本后，连开发者自己回头看之前写好的代码都会思路打结——分不清哪个是最新生效需求、哪个是早已被覆盖作废的旧需求，生怕改新需求时误伤老逻辑引发返工；遇到甲方或产品经理质疑时，也急需一份干净、准确的历史需求演进回执证明“这一处早在某月某日第 X 版就已经按要求改过了”。
3. **双端互相印证盲区与“抓漏工具自己也漏”的尴尬**：
   单语言编译器（`javac` / `tsc` / `cargo check`）对跨层契约断链是 `0/10` 盲区；但 `cotouch v4.0.0` 为死守早期 `dependencies = []` 纯 Python 标准库教条，靠近 2 万行手写正则表达式山寨多语言解析器，实测暴露 5 类致命漏检：
   - Spring 接口契约继承（`@GetMapping` 写在 `OrderApi` 接口、`OrderController implements OrderApi` 实现）扫出 `0` 端点并静默放行 VO 破坏；
   - Go 结构体匿名嵌入 `BaseModel` 时因正则 `\s+` 跨行吞掉下一行 `OrderNo` 字段且漏抽 `TableName()`；
   - Rust / Tauri / 纯前端多组件状态暗线扫描能力缺失；
   - `evolve.py` 默认角色 `"module"` / `"fe_module"` 与 `scan.py` `'component'` 字符串失配导致共改规则静默死信；
   - 3–4 个接口的小模块（3 个加了鉴权、1 个漏加）因统计模型硬卡 `min_cohort_size = 5` 而返回 `0` 提醒。

---

## 二、新项目宪法：去伪存真（Goals, Non-Goals & Anti-Goals）

### 2.1 必须死保的 4 条真命脉（用户真买单的核心价值）
1. **代码不出本机、100% 本地离线、引擎自身 0 大模型调用**：核心扫描、骨架切片与对账毫秒级本地完成，绝不上传一行源码，绝不用“会幻觉的大模型”充当底层索引器（插件钩子严格 100% 离线，未安装二进制时仅提示并安全 `exit 0`，绝不后台静默联网下载可执行文件）。
2. **`0.0% --strict` 误拦红线（绝不“狼来了”）**：无论在 CI、Git `pre-commit`（`cotouch check --strict`）还是交互式 `Stop` 钩子中，**只有** 100% 确定性的跨层/跨端契约断裂才判 `HIGH` 阻断；所有启发式推断与需求上下文提醒（`MEDIUM`）一律只读展示、绝不卡死提交或要求人工敲命令打卡销账。
3. **`root-only` 默认最小权限边界 + 业务源码仓 100% 零脏文件**：未经显式 `--peer` / `--mesh-registry` 授权绝不越界扫描父目录 `../*`；运行态索引存放在 `.git/cotouch.sqlite`，**需求演化时间线默认持久化在本机用户目录 `~/.cotouch/ledgers/<repo_id>/timeline.jsonl`**——业务工作区与业务 Git Commit 100% 零污染（政企/外包移交源码零泄密、团队 PR 零夹带私货、线上故障紧急 `git revert` 绝不误回滚需求状态，同时本地删目录重 `git clone` 也不会丢失台账）。
4. **人类“零命令记忆” + 光杆 `cotouch` 100% 只读零惊奇**：
   - 在 AI 编辑器内，开发者只需说人话（或敲 `/cotouch`），所有结构化参数由 AI 通过 MCP 自动代劳；
   - 在终端内，**光杆命令 `cotouch` 永远保持 100% 只读安全**（绝不静默改写 `.git/hooks` 或编辑器配置；首次安装钩子与规则必须显式执行 `cotouch setup`）；且保持 `commit` 前后语义连贯（有未提交改动时展示当前改动对账单，工作区干净时展示最近一次提交 `HEAD` 的对账摘要与一行提示，绝不突然刷屏几百条全仓陈旧告警）。

### 2.2 正式废除的 4 项“自我感动”旧紧箍咒
1. **废除 `Pure Python 3.10+ Stdlib Only / dependencies = []` 教条**：用户要的是“一行 `pip` 或 `npx` 离线秒装预编译单二进制”，而不是手搓几万行正则表达式山寨编译器。
2. **淘汰重度人工手写 `Level-1/2` `docs/cotouch/*.md` 规则表、30 个膨胀子命令与一切 `--ack` 打卡官僚主义**：正式退役 `init` / `draft` / `triage` / `verify` / `fix-anchors` / `sync` / `flag` / `flags` / `prune` / `vendor` 及 `cotouch-curate`，**且绝不再造 `status --ack` 新盖章仪式**，将 CLI 收敛至 **7 个清爽核心入口**。
3. **终结“楼顶航天级、地基手糊泥”倒挂**：先用成熟 AST 解析库与强约束 SQLite 关系表夯实地基；3–4 个接口的小模块漏鉴权直接用确定性同族集合差集抓出。
4. **放弃“单仓通用代码搜索（跟 IDE 卷 Grep）”错位定位**：退役拦截 `Grep|Glob` 的高噪 `pre-search` 钩子，资源 100% 聚焦在 IDE 看不见的**大页结构骨架+联动切片、跨层/跨端暗线、全 IDE 抗压缩进度账单与仓外需求演化时间线**。

### 2.3 严禁钻的 9 个工程牛角尖与纸面空头支票（Anti-Goals）
1. **不自造 Rust 离线宏展开器（`cotouch_mbe`）与 `build.rs` 解释器**。
2. **不自造零 Node 的完整 Vue / Svelte 响应式类型与 CSS 级联编译器**。
3. **不造算术代数等价证明器（`CanonicalClampIR`）去证 `1/5 == 0.20`**。
4. **不造 4 个魔法权重系数的拆文件黑盒算命公式**。
5. **不上编译期写死规则的 `Ascent` Datalog 过程宏，也不拆 17 张繁琐碎表**。
6. **不造侵入 `vitest` / `pytest` / `cargo test` 的跨语言运行时插桩器**。
7. **不造每次 `Bash` 前后轮询全工作区的文件快照器**（直接借力 `<5ms` 原生 `git status / git diff`）。
8. **不搞“禁读全文 + 盲喂 200 行孤岛 + 默认同步跑慢速 `git log -L`”**：切片必带全页结构骨架，不封禁 `Read`，慢速 `git log -L`（实测 61 次提交即超 100ms，老仓达秒级）绝不进默认切片热路径。
9. **不搞无映射表支撑的 `--compare-old` 跨语言自动猜 URL 过户，也不搞反问诱导 60 分小模型乱改无关类的阻塞式打卡**。

---

## 三、核心架构哲学：“硬引擎抓现场 + 全端 MCP 进度捎带 + 只读微上下文”

既不花半年造重型编译器，也不赌“所有编辑器都有 Claude Code 钩子”或“60 分平价小模型能扛住开放式反问不乱改代码”。`cotouch v5` 确立以下实战分工铁律：

| 任务职责 | 谁来干 | 为什么这样设计最稳 |
| :--- | :---: | :--- |
| **毫秒级跨层建图、生成 3,000 行大页“全页结构骨架 + 1–2 跳域敏感联动切片”、通过 `git diff` 实时更新对账单、在所有 MCP 返回值尾部自动捎带 `<180 tokens` 进度摘要、硬拦 `HIGH` 确定性契约断裂、维护 GumTree 抗格式化需求锚点** | **100% 由本地 Rust 引擎硬代码完成** | 彻底摆脱对单一 IDE 专有钩子的依赖——只要调用任何 MCP 工具就能在压缩后自动续接记忆；就算小模型一次 MCP 都不调，Git `pre-commit`（`<15ms`）依然能在提交瞬间兜底拦住 `HIGH` 断链。 |
| **在 AI 切片或修改具体代码块时，就地核对该处绑定的最新生效需求（`[ACTIVE]`）与已作废旧需求（`[SUPERSEDED]`）及同需求共绑兄弟块** | **引擎 `<10ms` 将 `<=3` 行客观事实随 `slice` / `check` / MCP 进度尾巴只读内联递到宿主 AI 嘴边（0 额外打卡轮次）** | 平时 0 废话不占上下文；命中锚点时直接把新旧业务规矩并排摆在正在改的代码旁边，**不逼 AI 敲 `--ack` 盖章，也不抛开放式诱导题让 60 分小模型去胡乱修改未触碰的多态兄弟类**。 |

---

## 四、候选路线对比与定稿选型（Approaches Considered）

| 路线方案 | 核心思路 | 最终裁定与取舍原因 |
| :--- | :--- | :--- |
| **方案 1：Python 骨架 + 打包 `tree-sitter` wheel** | 保留 Python 外壳装第三方语法库。 | **淘汰**。Python `3.14` 实测因 C-ABI 滞后退回正则；强迫纯前端/Rust 团队装 Python 且每次调用交启动税；缺 `oxc` `tsconfig`/barrel 解析。 |
| **方案 2：单巨石文件全栈一次性重写（旧 M1 大饼版）** | 首期塞入 15+ 框架到 `fe_oxc.rs` / `backend_treesitter.rs`，且把抗压缩进度单只绑在 Claude 钩子上、时间线写进业务 Git。 | **淘汰**。单文件过万行复杂度必退化为玩具桩代码；无钩子 IDE 失效；`.cotouch/timeline.jsonl` 遇 `git revert` 与甲方移交直接翻车；核心新价值验证顺序颠倒。 |
| **方案 3：代码切片器与时间线/进度单拆成两个独立工具** | 底层只管切片，上层做脱离 AST 的通用进度单。 | **淘汰**。无 AST 结构指纹支撑的时间线一格式化就断锚；不懂代码契约图的进度单会退化为 AI 自报打钩幻觉。 |
| **定稿方案：模块化原生 Rust 引擎 + 全页骨架切片 + 全端 MCP 捎带账本 + 仓外时间线** | **原生 Rust 单二进制（`pip` + `npx` 双发）+ `<500` 行独立 `LanguageExtractor` 插件模块 + “全页骨架+联动切片” + “MCP 尾部捎带 + 可选钩子 + `pre-commit`”三层抗压缩账本 + `~/.cotouch/ledgers/` 仓外时间线**。 | **唯一胜出定稿**。先用窄栈（纯前端 + Rust）跑通完整新价值闭环，再凭 143 项黄金测试集 1:1 稳妥收编全部既有后端栈。 |

---

## 五、详细架构设计（Architecture, Schema & Core Workflows）

### 5.1 单二进制双通道分发与 `<500` 行模块化插件架构

- **零 ABI 耦合跨平台分发**：
  - **PyPI 通道**：`maturin` **`bindings = "bin"`** 构建 `py3-none-<platform>` 纯二进制轮子（与 Python `3.10`–`3.15+` C-ABI 永久解耦）。
  - **npm 通道（纯前端与 Rust 团队零 Python 开箱）**：主包 `cotouch`（备选作用域 `@cotouch/cli`）+ `optionalDependencies` 平台二进制包，`npx cotouch` 秒用。
  - **编译与离线纪律**：覆盖 `{windows-msvc/gnu, darwin, linux-gnu, linux-musl} × {x86_64, aarch64}` 静态编译；IDE 插件钩子仅调用本机已安装的 `cotouch`，绝不私自联网拉取二进制。
  - **双层测试防线（拒绝悬崖删码）**：`cotouch-core` 保留完整细粒度 Rust 单元测试，并将 `tests/test_engine.py` 的 143 项历史魔鬼边界单测抽为跨语言 JSON 黄金测试集（`tests/golden/*.json`），与 CLI/MCP 端到端黑盒验收测试共同把关。

```text
+-----------------------------------------------------------------------------------+
|       全生态零环境门槛分发：PyPI (`pip install cotouch`) + npm (`npx cotouch`)      |
|  第1层: MCP 返回值尾部自动捎带进度单 (全IDE通吃) | 第2层: Claude等钩子 | 第3层: Git钩子 |
+-----------------------------------------+-----------------------------------------+
                                          | (<10ms 原生调用 / 常驻 stdio MCP)
+-----------------------------------------v-----------------------------------------+
|              `cotouch-core` 模块化原生 Rust 引擎 (单插件模块严格 < 500 行)          |
|                                                                                   |
|  1. 统一 `LanguageExtractor` 插件层（`crates/cotouch-core/src/extractors/`）：     |
|     - [M1 核心前端] `ts_resolver.rs` (`oxc_resolver`: JSONC `tsconfig` paths/barrel/|
|       `auto-imports.d.ts` / `.env` & Vite 代理) + `ts_contracts.rs` (`oxc_parser`: |
|       DTO 类型、2 跳跨文件 HTTP 封装、Tauri `invoke`、Pinia/Zustand、Node 路由隔离) |
|     - [M1 巨页切片] `sfc_vue.rs` (Vue 2/3 & TSX 零 Node 切块，生成 `page_skeleton` |
|       全页结构骨架 + UI/状态/样式区块，严格隔离 `<el-form-item>` 与响应表格列)      |
|     - [M1 Rust全栈] `rust_tauri.rs` (`syn` + `cargo metadata --offline` 无锁文件安全|
|       降级、`#[tauri::command]` 注入参数剥离与驼峰规则、`i64`>`2^53-1` 精度守卫) +  |
|       `rust_axum_sqlx.rs` (Axum/Actix、`migrations/*.sql` + `.sqlx` 漂移、OpenAPI) |
|     - [M2 后端迁移] `jvm_spring.rs` (两趟父接口继承/4跳私有写表闭包/AOP/Lombok) ·   |
|       `mybatis_xml.rs` · `go_web.rs` (`EMBEDS_STRUCT`) · `py_fastapi.rs` · `gateway`|
|     - [M3 生态扩展] `ts_nextjs.rs` · `ts_orm_zod.rs` · `sfc_svelte.rs` · `uniapp`   |
|                                                                                   |
|  2. 核心引擎服务层：                                                               |
|     - `slicer.rs`（全页轻量结构骨架目录 + Weiser 1–2 跳 `Object.assign` 域敏感切片）|
|     - `indexer.rs` + `brief_check.rs`（`PRUNE_ALWAYS` 增量索引、PPR+RRF、关系差集） |
|     - `ledger.rs`（`git diff` 实时对账单 + `<180 tokens` MCP 进度尾巴生成器）       |
|     - `timeline.rs`（仓外 `~/.cotouch/ledgers/<repo_id>/` ADR 时间线 + GumTree 锚点）|
+-----------------------------------------+-----------------------------------------+
                                          |
+-----------------------------------------v-----------------------------------------+
|     本地运行态索引：`.git/cotouch.sqlite`  +  仓外时间线：`~/.cotouch/ledgers/`    |
+-----------------------------------------------------------------------------------+
```

### 5.2 清爽强约束 SQLite 数据模型（Schema v5）

```sql
PRAGMA foreign_keys = ON;

-- 0. 引擎元数据与文件级增量指纹表（万级文件仓库 <50ms 热增量跳过未改文件）
CREATE TABLE IF NOT EXISTS meta (
    key             TEXT PRIMARY KEY,               -- 'schema_version', 'last_mined_sha', 'peer_head:<alias>', 'repo_id'
    value           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_digests (
    file            TEXT PRIMARY KEY,               -- '<rel_path>' 或 '<peer_alias>:<rel_path>'
    mtime_ns        INTEGER NOT NULL,
    size_bytes      INTEGER NOT NULL,
    content_sha256  TEXT NOT NULL
);

-- 1. 跨语言统一语义节点表（SQLite CHECK 强枚举，彻底杜绝角色字符串失配死信）
CREATE TABLE IF NOT EXISTS nodes (
    node_id         TEXT PRIMARY KEY,
    file            TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL CHECK (
        kind IN (
            'file', 'endpoint', 'tauri_cmd', 'server_action', 'fe_call', 'type_contract', 'enum_type',
            'mapper_xml', 'gateway_config', 'table', 'cache_key', 'lock_key',
            'event_topic', 'perm_code', 'component', 'store', 'interface_trait', 'macro_call', 'test_case'
        )
    ),
    role            TEXT NOT NULL CHECK (
        role IN (
            'controller', 'service', 'repository', 'mapper_xml', 'entity', 'dto', 'enum_def',
            'fe_page', 'fe_component', 'fe_api', 'fe_store', 'gateway', 'db_table',
            'rpc_proto', 'job_consumer', 'aspect_guard', 'channel_key', 'test_suite', 'shared_util'
        )
    ),
    name            TEXT NOT NULL,
    start_line      INTEGER NOT NULL DEFAULT 0,
    end_line        INTEGER NOT NULL DEFAULT 0,
    platform_tag    TEXT NOT NULL DEFAULT '*',
    provenance      TEXT NOT NULL CHECK (
        provenance IN ('oxc', 'syn', 'treesitter', 'sfc_slicer', 'xml_ast', 'sql_ast', 'gateway_cfg', 'openapi', 'proto', 'sqlx', 'scip', 'git_cochange')
    ),
    confidence      TEXT NOT NULL CHECK (confidence IN ('EXACT', 'INFERRED', 'BLIND_SPOT')),
    meta_json       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_nodes_file ON nodes(file);
CREATE INDEX IF NOT EXISTS idx_nodes_kind_role ON nodes(kind, role);

-- 2. 跨层/跨仓/跨端语义契约边表
CREATE TABLE IF NOT EXISTS edges (
    edge_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    src_id          TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    dst_id          TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    relation        TEXT NOT NULL CHECK (
        relation IN (
            'CALLS_HTTP', 'REWRITES_ROUTE', 'TAURI_INVOKE', 'CALLS_SERVER_ACTION',
            'IMPLEMENTS_GRPC', 'CALLS_GRPC', 'ACCEPTS_TYPE', 'RETURNS_TYPE',
            'BINDS_XML', 'IMPLEMENTS', 'EMBEDS_STRUCT', 'RE_EXPORTS', 'DISPATCHES_ENUM',
            'READS_TABLE', 'WRITES_TABLE', 'READS_STORE', 'WRITES_STORE',
            'READS_CACHE', 'EVICTS_CACHE', 'LOCKS_KEY', 'PUBLISHES_EVENT',
            'CONSUMES_EVENT', 'GUARDS_AUTH', 'ADVISES_AOP', 'TESTS_TARGET', 'COCHANGES_WITH'
        )
    ),
    confidence      TEXT NOT NULL CHECK (confidence IN ('EXACT', 'INFERRED', 'BLIND_SPOT')),
    evidence        TEXT NOT NULL DEFAULT '',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    UNIQUE(src_id, dst_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id, relation);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id, relation);

-- 3. 巨型页面全页骨架与 UI/逻辑区块表（`page_skeleton` 存全页结构目录，其余存精细区块）
CREATE TABLE IF NOT EXISTS page_regions (
    region_id        TEXT PRIMARY KEY,              -- 例: 'src/views/OrderPage.vue::#skeleton', 'src/views/OrderPage.vue::modal#coupon'
    file             TEXT NOT NULL,
    region_kind      TEXT NOT NULL CHECK (
        region_kind IN ('page_skeleton', 'ui_modal', 'ui_form', 'ui_table', 'ui_section', 'state_decl', 'handler_fn', 'computed_watch', 'style_block')
    ),
    label            TEXT NOT NULL,
    start_line       INTEGER NOT NULL,
    end_line         INTEGER NOT NULL,
    platform_tag     TEXT NOT NULL DEFAULT '*',
    reads_vars_json  TEXT NOT NULL DEFAULT '[]',
    writes_vars_json TEXT NOT NULL DEFAULT '[]',    -- Object.assign 字面量键精确隔离
    calls_nodes_json TEXT NOT NULL DEFAULT '[]',
    meta_json        TEXT NOT NULL DEFAULT '{}',    -- page_skeleton 存组件/v-if层级树、props/provide/inject、生命周期与 CSS 类名索引
    ast_fingerprint  TEXT NOT NULL                  -- GumTree 去空白/注释结构 Merkle 哈希
);
CREATE INDEX IF NOT EXISTS idx_regions_file ON page_regions(file, start_line, end_line);

-- 4. 抗上下文压缩“当前改动对账进度单”表（无 --ack 盖章官僚主义，纯 git diff 事实驱动）
CREATE TABLE IF NOT EXISTS task_checklist (
    session_id      TEXT NOT NULL,
    item_key        TEXT NOT NULL,                  -- 稳定目标键: node_id / region_id / req_id
    item_kind       TEXT NOT NULL CHECK (
        item_kind IN ('TOUCHED_SOURCE', 'COUPLED_BREAK', 'COUPLED_REMINDER', 'REQ_RULE_ACTIVE', 'PENDING_PEER')
    ),
    target_file     TEXT NOT NULL,
    display_span    TEXT NOT NULL DEFAULT '',
    severity        TEXT NOT NULL CHECK (severity IN ('HIGH', 'MEDIUM')),
    status          TEXT NOT NULL DEFAULT 'BROKEN' CHECK (
        status IN ('TOUCHED', 'SYNCED', 'BROKEN', 'REMINDED', 'PENDING_PEER')
    ),
    source_sha      TEXT NOT NULL DEFAULT '',
    fail_streak     INTEGER NOT NULL DEFAULT 0,     -- Stop 钩子同一 HIGH 连续 >=2 次未消自动熔断放行交还人类
    context_note    TEXT NOT NULL DEFAULT '',       -- <=3 行客观断链原因或当前区块挂载的新旧需求规矩（只读展示）
    updated_at      INTEGER NOT NULL,
    PRIMARY KEY (session_id, item_key)
);
CREATE INDEX IF NOT EXISTS idx_checklist_session ON task_checklist(session_id, status);

-- 5. 需求新旧演化时间线主表（运行态缓存在此，持久化在仓外 ~/.cotouch/ledgers/<repo_id>/timeline.jsonl）
CREATE TABLE IF NOT EXISTS req_timeline (
    req_id          TEXT NOT NULL,                  -- 例: 'REQ-ORDER-11'
    version         INTEGER NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('PLANNED', 'ACTIVE', 'SUPERSEDED', 'RETIRED')),
    superseded_by   TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL,
    rule_summary    TEXT NOT NULL,                  -- 客观中性业务规则语句（严禁录入情绪化吐槽或临时调试话术）
    change_reason   TEXT NOT NULL DEFAULT '',
    commit_sha      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,                  -- ISO-8601 时间戳
    PRIMARY KEY (req_id, version)
);
CREATE INDEX IF NOT EXISTS idx_req_status ON req_timeline(status);

-- 6. 需求时间线与页面区块/语义节点的多对多锚定表
CREATE TABLE IF NOT EXISTS req_anchors (
    anchor_id       TEXT PRIMARY KEY,
    req_id          TEXT NOT NULL,
    req_version     INTEGER NOT NULL,
    file            TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    ast_fingerprint TEXT NOT NULL DEFAULT '',       -- 记录绑定时的区块 GumTree AST 指纹，代码格式化/挪行自动重绑不断锚
    bind_state      TEXT NOT NULL DEFAULT 'BOUND' CHECK (
        bind_state IN ('BOUND', 'NEEDS_REVIEW', 'RETIRED')
    ),
    updated_at      INTEGER NOT NULL,
    FOREIGN KEY (req_id, req_version) REFERENCES req_timeline(req_id, version) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_anchors_file ON req_anchors(file, bind_state);
CREATE INDEX IF NOT EXISTS idx_anchors_target ON req_anchors(target_id);

-- 附：双语词法虚拟表（服务 `cotouch brief "<自然语言/错误码>"` 冷启动定位）
CREATE VIRTUAL TABLE IF NOT EXISTS lex_fts USING fts5(
    target_id UNINDEXED,
    file,
    symbols,
    tokens,
    tokenize = 'unicode61'
);
```

> **仓外持久化与零污染机制（`~/.cotouch/ledgers/<repo_id>/timeline.jsonl`）**：`<repo_id>` 由仓库首个根提交 SHA（尚无提交的新仓退化为规范化根目录路径哈希，支持环境变量 `COTOUCH_LEDGER_DIR` 覆写以便沙盒测试）确定性派生。所有 `req_timeline` 与 `req_anchors` 变更以 **Nygard ADR Append-Only 只追加事件行** 写入该仓外文件并折叠加载至 `.git/cotouch.sqlite`——**业务工作区 0 新增文件、PR 0 私货、移交甲方 0 泄密、线上紧急 `git revert` 0 误回滚、删目录重 `git clone` 0 丢失**（团队若需共享台账，可显式通过 `--ledger-file <path>` 或 `--export` 导出干净文档）。

---

### 5.3 四大核心工作流与物理边界

#### 工作流 1：多语言跨端精确穿透（M1 前端+Rust 闭环 → M2 主力后端全收编）
1. **纯前端 + Rust/Tauri/Axum 跨端契约（M1 首发）**：
   - `oxc` 解析 JSONC `tsconfig.json` `paths`、`export *` 桶导出、`auto-imports.d.ts`、2 跳跨文件 HTTP 请求二次封装（`postRequestForm -> request -> axios/fetch` + `.env` `baseURL` + Vite 代理）、Pinia/Zustand 状态读写、纯 Node 服务端路由隔离及前端 `invoke('cmd', { ... })` 实参键；
   - `syn` + `cargo metadata --offline --no-deps`（若新仓尚无 `Cargo.lock` 离线报错，自动平滑降级为直接扫描 `Cargo.toml` workspace 成员，绝不崩溃中断）解析 `#[tauri::command]`：自动剥离 `State`/`AppHandle`/`Window`/`WebviewWindow`/`Channel` 注入参数，按默认 `snake_case -> camelCase`（或 `rename_all = "snake_case"` 覆写）核对前端 `invoke` 参数键（不匹配直接报 `HIGH`），检查跨 crate `#[serde]` 与 `i64`/`u64` > `2^53-1` 前端 `number` 精度截断风险，并对账 Axum/Actix 路由、`migrations/*.sql` 与 `.sqlx/query-*.json` 列漂移。
2. **Java / Go / Python / MyBatis / 小样本鉴权对称（M2 1:1 黄金契约接管）**：
   - 两趟 Spring 父接口/抽象类路由与鉴权注解继承（根除 `OrderController implements OrderApi` 零端点漏检）、方法级写表作用域 + 类内 4 跳私有 helper 写表闭包（防只读 `GET` 串台）、Go `struct_type` 匿名嵌入结构体 `EMBEDS_STRUCT` + `TableName()`（根除跨行吞字段）、3–4 接口小模块鉴权不对称提醒（豁免 `@PermitAll` / `@Anonymous` / `@SaIgnore` / `AllowAny`）。

#### 工作流 2：3,000+ 行巨型前端页「全页结构骨架 + 目标联动切片」（`cotouch slice`）
1. **拒绝盲切孤岛，绝不封禁 `Read`，砍掉同步 `git log -L`**：`cotouch slice <file[:target]>` 纯内存/SQLite 执行，热耗时稳定 **`< 30ms`**，固定输出上下两部分（总计 `~220–300 行`，压缩率 `>= 85%` 且保留完整全局视野）：
   - **上半部：全页轻量结构骨架目录（`page_skeleton`，`~60–80 行`）**：列出整页顶层组件与 `<div v-if="step === ...">` 条件分支层级及精确行号区间 `[L起-L止]`、`props / emits / provide / inject` 清单、`onMounted / watch` 生命周期钩子位置、响应式状态总表，以及 `<style>` CSS 类名索引（AI 发现相关布局或样式时，随时可按行号精确调 `Read(start, end)` 查看，绝不瞎猜）。
   - **下半部：目标联动区块完整源码包（`~150–220 行`）**：输出目标弹窗/表单/表格块完整代码 + 沿 `reads_vars_json ↔ writes_vars_json`（对 `Object.assign(state, { a, b })` 仅提取字面量键 `a, b`，动态整对象拷贝仅加一行别名提示而不拖入全页无关块）1–2 跳关联的处理函数与 `computed/watch` + 关联接口/Tauri 命令 DTO 字段 + 该区块挂载的 `[ACTIVE]` / `[SUPERSEDED]` 需求条款。

#### 工作流 3：全 IDE 通用的三层抗自动压缩对账进度单（零 `--ack` 盖章）
1. **第 1 层 —— 所有 MCP 编辑器通吃（Cursor / Windsurf / Trae / Codex / Antigravity / Claude）**：
   - 常驻 stdio MCP 服务在响应**任何** `cotouch_*` 工具调用（`slice`、`brief`、`check`、`timeline`、`status`）前，后台 `<5ms` 执行 `git status --porcelain` 与 `git diff` 刷新 `task_checklist`，并在工具返回值末尾**自动内嵌 `<180 tokens` 的 `[cotouch ledger]` 进度摘要尾巴**（含已改源文件 `[x]`、尚未修复的 `HIGH` 确定性跨端契约断链 `[!]`、以及正在修改区块生效的 `[ACTIVE]/[SUPERSEDED]` 需求红线 `[i]`）。即使刚发生上下文自动压缩（`compact`），AI 下一次调工具立刻自动找回完整进度与规矩。
2. **第 2 层 —— 生命周期钩子零自觉加速（Claude Code 等支持钩子的客户端）**：
   - `SessionStart(compact)` 自动注入 `<250 tokens` 进度恢复卡；`Stop` 钩子**仅在存在 `HIGH` 确定性契约断链时暂停提醒修复**，若同一 `HIGH` 连续 2 次未消除（`fail_streak >= 2`）立即熔断放行交还人类，彻底杜绝静态钩子死循环；所有 `MEDIUM` 提醒一律只读展示一次，0 打卡命令。
3. **第 3 层 —— 零 MCP 调用的终极底线硬卡**：
   - `.git/hooks/pre-commit` 运行 `cotouch check --strict`（`<15ms`），就算 60 分小模型全程一次 MCP 工具都没调，只要改断了跨端确定性契约，提交瞬间照样精准拦下。

#### 工作流 4：仓外本机需求演化时间线与“前端标尺”Rust 重写对账
1. **显式确认写入，杜绝调试废话污染**：仅在用户明确提出/变更正式需求（如 `PLANNED -> ACTIVE` 或 `--supersedes` 覆盖旧版）时写入 `~/.cotouch/ledgers/<repo_id>/timeline.jsonl`，强制采用客观中性的业务规则摘要；当格式化或增删代码导致行号漂移时，自动通过 `req_anchors.ast_fingerprint`（GumTree 结构哈希）无感重绑对应区块。
2. **老项目按需查史与对甲方一键出单**：不拖慢日常切片；仅当用户或 AI 显式调用 `cotouch timeline history <file[:region]>` 时才执行有界 `git log -L -n 10` 提取历史提交脉络；需要向甲方或产品经理举证时，`cotouch timeline --export <path>` 一键导出带精确时间戳、版本号、替代链路与关联 Commit 的干净对账单。
3. **双端异步（`PENDING_PEER`）与 Rust 重写老后端真实对账**：用 Rust 重写老后端时，无需任何虚幻的新旧后端 URL 猜谜算法——直接以**不变的既有前端仓（`--peer ../web`）或现成 `openapi.json` / `.proto`** 为真实契约标尺运行 `cotouch check --all --peer ../web`，新 Rust 服务漏写了哪个前端在调的接口、哪个字段驼峰或 `i64` 精度对不上，100% 确定性列出。

---

### 5.4 人类只读零惊奇体验 vs. 后台 7 工具 AI/MCP 机器协议面

- **对人类开发者（0 参数记忆 + 100% 只读安全）**：
  - **在 AI 编辑器内**：全程直接说人话（或敲 `/cotouch`），配合 4 行极简 `always_on` 引导规则让 AI 在读 `>500` 行大页或改跨端接口时优先调 `cotouch_slice` / `cotouch_brief`。
  - **在终端内**：光杆敲 **`cotouch`** 永远 100% 只读不改任何配置文件——工作区有未提交改动时，输出**当前未提交改动对账进度单**；工作区干净时，输出**最近一次提交（`HEAD`）的对账摘要** + 一行轻量提示（全仓体检敲 `cotouch check --all`，安装编辑器 MCP 与 Git 钩子敲 `cotouch setup`）。
- **后台面向 AI Agent / MCP / CI 的 7 个清爽机器入口**：
  1. **`cotouch setup [--peer <path>] [--strict] [--demo] [--uninstall]`**：显式配置多端 IDE MCP、4 行轻量规则、可选 Claude 钩子与 Git `pre-commit`（`cotouch demo` 提供零污染沙盒体验）。
  2. **`cotouch slice <file[:target]>`**：输出「全页轻量结构骨架目录 + 1–2 跳域敏感联动区块代码 + 挂载需求条款」。
  3. **`cotouch brief <target_or_query> [--to <dst>]`**：获取跨层爆炸半径、同表全量写手（区分直接写与延迟旁路写）、受影响测试（`affectedTests`）及 FTS5 冷启动定位。
  4. **`cotouch status`**：只读查看当前改动对账进度单（无 `--ack` 参数）。
  5. **`cotouch check [--all] [--strict] [--peer <path>] [--deep-typecheck] [--since-watermark] [--mesh-registry <path>]`**：增量改动或全仓跨层契约检查（仅 `HIGH` 在 `--strict` 下返回 `exit 1`）。
  6. **`cotouch timeline [add | bind | list | history <file[:region]> | --export <path>]`**：管理仓外需求新旧演化时间线、按需追溯区块 Git 历史或导出对甲方回执文档。
  7. **`cotouch export [--checklist | --focus <target>] --out <html_path>`**：生成零外网 CDN 单文件可视化跨栈图谱与实时对账进度看板。
  - **兼容过渡垫片**：隐藏保留 `cotouch mcp`、`cotouch hook <stage>`、`cotouch fingerprint`（100% 兼容 `engine/cotouch/fingerprint_vectors.json` 三组冻结向量）及旧别名（`check-diff`、`shape-check` 内部转发）。

---

## 六、分期独立可交付里程碑与切换策略（Inverted Vertical Milestones）

在独立 `v5` 分支创建 `crates/` 并行推进，期间 `main` 分支现有 `engine/cotouch/*.py` 保持冻结不动，按 **Step 0 → M1 → M2 → M3** 稳扎稳打：

1. **Step 0 —— 本机编译链与 3,000 行大页真机探针（Toolchain & Real-Page Spike，0.5 天）**：
   - 配通并验证 Windows 本机 Rust 静态编译链（`rusqlite(bundled)` + `oxc` + `syn` + 静态 `tree-sitter` 零链接错误）；在 `v5` 分支建立最小工作区骨架，验证 3,200 行含中文与 CRLF 的复杂前端大页「全页骨架 + 联动切片」热耗时 `< 30ms`。
2. **子工程 M1 —— 核心新价值垂直闭环 MVP（纯前端 `TS/Vue/React` + `Rust/Tauri/Axum` 率先打通）**：
   - 落地 Schema v5 SQLite、`Fingerprint Spec v1`、GumTree AST Merkle 指纹与 Zeller `ddmin` 收缩器；
   - 按 `<500` 行独立模块落地 `ts_resolver.rs`、`ts_contracts.rs`、`sfc_vue.rs`、`slicer.rs`、`rust_tauri.rs`、`rust_axum_sqlx.rs`；
   - **一次性在 M1 跑通全部三大新增体验**：① 全页结构骨架 + 域敏感大页切片（`cotouch slice`）；② **MCP 返回值尾部自动捎带 `<180 tokens` 进度单** + stdio MCP 服务 + 100% 只读光杆 `cotouch` + 显式 `cotouch setup`；③ **仓外 `~/.cotouch/ledgers/<repo_id>/timeline.jsonl` 需求时间线**与对甲方 Markdown 导出；
   - **M1 硬验收线**：3,200 行大页切片 `< 30ms`、压缩率 `>= 85%` 且含完整全页骨架；无钩子纯 MCP 调用场景压缩后一次工具调用即恢复进度账单；光杆 `cotouch` 零文件污染；需求时间线经 `git revert` 业务代码后状态零误伤；Tauri 驼峰/`i64` 精度/无 `Cargo.lock` 降级/`.sqlx` 列漂移 100% 测通。
3. **子工程 M2 —— 主力后端栈 `<500` 行模块化接管与 143 项黄金单测 1:1 对齐（Backend Golden Parity）**：
   - 按独立小模块迁入 `jvm_spring.rs`（两趟父接口继承、方法级写表 + 4 跳私有 helper 闭包、AOP `this.` 自调用、Lombok/Jackson 线格式）、`mybatis_xml.rs`（`<resultMap>` 无注解 POJO 反推、反引号 SQL）、`go_web.rs`（`EMBEDS_STRUCT` + `TableName()`）、`py_fastapi.rs`、`gateway.rs`（3 跳重写）及 3–4 接口小模块鉴权对称守卫；
   - 从 `tests/test_engine.py` 抽取 **143 项历史魔鬼边界用例为 JSON 黄金测试集（`tests/golden/*.json`）** 并逐条 100% 跑绿，同时通过 `10/10` 漏改基准（`0/6` 误报）与 `v4.0` 五大漏检回归。
4. **子工程 M3 —— 生态扩展模块、可视化看板、多栈真仓大考与 `pip`+`npx` 双通道交付（Extensions, Real-Repo Gate & Release）**：
   - 按独立插件补齐 `Next.js ('use server' / route.ts)`、`Prisma / Drizzle / Zod`、`Svelte 4/5`、`uni-app` 及离线 HTML 看板（`1440x900` 零报错零重叠视觉校验）；
   - 在既有 7 大开源仓 + 新增真实 Rust（Axum/Tauri）与 3,000+ 行复杂前端仓上重跑基准（`80+` 真实提交 `--strict` 误拦 `= 0.0%`，`MEDIUM` 提醒噪音 `< 5%`）；
   - M2 143 项黄金测试与 M3 真仓大考全部达标后，清退 5 万行旧 Python 正则代码（保留独立 `gates/{pytest,vitest,junit}`），打通跨平台 GitHub Actions `maturin bin` + `npm` 双通道构建，经用户显式批准后发布 `v5.0.0`。

---

## 七、留给实现阶段自主决定的工程细节（Left to the Builder）

- `crates/` 内部辅助工具模块拆分粒度（前提是严守每个 `extractors/*.rs` 插件文件 `< 500` 行单一职责红线）及 `clap` / `serde_json` 参数组织。
- Vue / TSX 全页结构骨架（`page_skeleton`）文本排版格式（前提是稳定控制在 `~60–80` 行内，清晰标出条件布局块、`props/provide`、生命周期与 `<style>` 类名及 `[L起-L止]` 行号）。
- 离线 HTML 看板的具体配色样式（须满足零外网 CDN 与 `1440x900` 零重叠要求）。

---

## 八、算法与工业标准参考规范（Verified Academic & Industry Foundations）

1. **程序切片与域敏感依赖**：**Weiser Program Slicing** (*ICSE 1981*) + **SDG** (*Horwitz, Reps & Binkley, TOPLAS 1990*) + 轻量 **Field-Sensitive `Object.assign` 字面量键摘要**（隔离 `reactive(state)` 具体字段路径，配合 `page_skeleton` 全页结构目录消除盲切孤岛）。
2. **统一关系化图表示与工业解析器**：**Code Property Graph (CPG)** (*Yamaguchi et al., IEEE S&P 2014*) + **CodeQL 关系差集范式**，底层直接采用 **Oxc (`oxc_parser` / `oxc_resolver`)**、**Rust `syn`**、**GitHub `tree-sitter`**、**`sqlparser-rs`**、**`quick-xml`** 及可选 **Sourcegraph SCIP**。
3. **演化挖掘、图排序与抗格式化/收缩四大明珠（每项 `<100` 行 Rust）**：
   - **ROSE 共变挖掘** (*Zimmermann et al., ICSE 2004*) + **Tangled Changes `>30` 文件过滤** (*Herzig & Zeller, MSR 2013*)；
   - **Local-Push Personalized PageRank** (*Andersen et al., FOCS 2006*) + **RRF 倒数秩融合** (*Cormack et al., SIGIR 2009*) + **FTS5 BM25**；
   - **GumTree AST Merkle 结构哈希** (*Falleri et al., ASE 2014*)：忽略空白与注释计算 `ast_fingerprint`，确保格式化与挪行绝不断开仓外需求时间线锚点；
   - **Nygard ADR 只追加日志** (*Michael Nygard, 2011*) + **Delta Debugging `ddmin`** (*Zeller & Hildebrandt, IEEE TSE 2002*)。

---

## 九、历史版本与社区 Issue 踩坑免疫清单（v2.0–v4.0 & GitHub Issues #4–#7 防复发红线）

1. **严禁越界认亲（`v3.0` / `#7.1` / `#7.4.1`）**：默认严格 `root-only`，绝不偷扫 `../*`；多组 `--peer` 缓存按 `<peer_alias>` 隔离互不覆盖。
2. **严禁退回类级粗粒度写表边（`#4.4` / `#6.1`–`#6.3`）**：M2 后端迁移必须保持方法级写表作用域 + 类内 4 跳私有 helper 写表闭包，只读 `GET` 方法绝不串台吸收同 Service 写方法的表；Top-K 截断前保留真实影响总数。
3. **强制内置 `PRUNE_ALWAYS` 目录剪枝黑名单（`#5.2`）**：即使被跟踪进 Git，默认也跳过 `unpackage/`、`uni_modules/`、`nativeplugins/`、`node_modules/`、`target/`、`dist/`、`build/`、`.next/`、`.nuxt/`、`.svelte-kit/` 及 `*.min.*`。
4. **前端真实工程三防线（`#5.3` / `#7.2` / `#7.4.3`）**：① 支持 2 跳跨文件 HTTP 二次封装委托追踪（`postRequestForm -> request -> axios/fetch/uni.request`）；② 严格区分查询表单 `<el-form-item prop>` 与响应表格列 `<el-table-column prop>`；③ 识别 `package.json` 含 Koa/Express/Fastify/Hono/NestJS 的服务端 `router/*`，绝不误判为前端页面路由。
5. **ORM 隐式写与延迟旁路保留（`v2.9` / `#4.1`–`#4.3` / `#6.4`–`#6.5`）**：M2/M3 对应模块完整保留 MP `IService<E>` 泛型写、MBG `<resultMap>` 无注解 POJO 反推、反引号 `` `db`.`table` ``、`@Async`/`afterCommit()` 延迟旁路写手、Lombok 包可见字段与有界 `Result<?>` 折叠。
6. **80 笔真实提交零误报三大保命符（`v2.9` / `v3.8` / `v3.9`）**：① 纯注释与纯日志（`log.*`/`logger.*`/`console.*`）修改经等价抵消后 `0` 告警；② 所有 `git diff`/`git log` 强制带 `--src-prefix=a/ --dst-prefix=b/ --no-color --no-ext-diff`；③ 全链路显式容错 UTF-8 解码，免疫中文 Windows GBK 管道乱码与非 UTF-8 遗留文件崩溃。
