<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>大幅降低 AI 改多层代码库时“改一处、漏三处”的跨层漏改回归。</b>
  <br/>
  在 AI 动手修改 Service、Mapper、数据库表或前端 Store 之前，零配置查清还有谁在改同一份数据——包括 <code>@Scheduled</code> 定时任务、事件监听器、原生 SQL、MyBatis XML 与前端路由守卫旁路。
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md"><b>简体中文</b></a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License: Apache-2.0"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
</p>

---

## 解决什么痛点：为什么 AI 改完代码单测全过，上线却出事故？

当你让 AI *“给订单加一个待核销状态”* 或 *“改一下用户登录态逻辑”* 时，AI 很快就能改完你指给它的那个文件——却极易漏掉**跟这个文件没有任何 `import` 引用、却在暗中改同一张表或同一个全局 Store 的隐式入口**：

| 没有 `cotouch` 时（只靠 `grep` 或普通调用图） | 装上 `cotouch` 后（改代码前 `0.4s` 零配置排雷） |
| --- | --- |
| AI 改完前台 `OmsPortalOrderServiceImpl` 就交差了；上线当晚，没有任何直接引用的 **`@Scheduled` 超时关单定时任务（`OrderTimeOutCancelTask`）**、**MQ 延迟消费（`CancelOrderReceiver`）**、**后台管理改单接口（`OmsOrderServiceImpl`）** 或另一份 **MyBatis `.xml`** 直接写同一张 `oms_order` 表把状态覆盖改坏；或是前端**路由守卫**暗中重置了你的 Pinia Store。 | AI 动手前自动拿到一份 **Top-10 必查清单**：不仅配齐关联 DTO 与 `.xml` SQL，还把写同一张表 / 同一个 Store 的定时任务、MQ 监听器与跨端后台旁路**直接置顶提醒**（人话说明原因，自动滤除 `*Example` 生成类与纯只读 `select*` 调用）。 |

`cotouch` 为 AI 编程补齐普通全局搜索与通用调用图给不出的**四项核心检查**：
1. **一屏看清的改前必查清单（`brief` + 上游执行入口链追溯）** — **0.11s–0.43s 增量热缓存秒扫任意裸仓库**（不向工作区写任何文件）：自动回溯触发目标方法的**上游执行入口**（具体 HTTP 接口、前端页面路由、`@RabbitListener`/MQ 消费端、`@Scheduled` 任务），配齐接口、DTO 与 MyBatis `.xml`，并将高置信度的同表/同 Store 旁路写入方置顶进 **Top-10 必查清单**（最多 3 条不刷屏，同接口多策略自动折叠为一行）。
2. **安全分级的改后跨层验漏（`check-diff`：`HIGH` 硬断链阻断 vs `MEDIUM` 联动提醒）** — 自动抵消行尾注释（如 `setStatus(4); // closed`）、空白排版与纯日志编辑（`log.*` / `console.*`），并严格区分两级输出：
   - **`HIGH` 确定性跨层契约损坏（可放心开启 `--strict` 作 Git Pre-Commit / 内网 GitLab MR 阻断 —— 80 笔真实历史提交 `0 / 80` 零误拦）**：Java `Mapper` 新增方法但 `.xml` 漏写对应 `id="..."` SQL、`.sql` DDL ↔ Entity（含**无 `@TableName` 的传统 MyBatis Generator 纯 POJO**）↔ 显式 `<resultMap>` 字段失配、后端删改路由致前端 HTTP 孤儿调用（`404`）、前后端 `@PreAuthorize`/`@SaCheckPermission` ↔ `v-hasPermi`/`v-auth` 权限码失配（`403`）。
   - **`MEDIUM` 非阻断联动提醒（`--strict` 永不拦提交，支持 `// cotouch-ack: <目标名>` 行内确认消音）**：同表 `@Scheduled` / MQ / 后台旁路写任务未动、同 Store 路由守卫未动、枚举新增状态未检查定时任务、以及共享 MQ 事件或 Redis / TanStack 缓存对端提醒。
3. **表、全局状态与隐式数据通道全量审计（`query --writers`）** — 一键查清数据库表、Pinia/Zustand/单例 Composable/Atom 状态、RabbitMQ 死信队列/Kafka/Spring Event、Redis/TanStack Query 缓存 Key、Redisson/`@Lock4j` 分布式锁或跨栈权限码的全部读写与旁路入口，不误判日志文案与只读调用。
4. **按需开启的业务契约与 &lt;1s CI 门禁（`docs/cotouch/`）** — 面向支付、订单等高危核心模块，可用纯 Markdown 记录已确认的业务规则，配合团队并行提 PR 零冲突的 **JUnit 5 / Pytest / Node/Vitest** 原生测试门禁拦截契约漂移。

<p align="center">
  <img src="assets/brief-mall-output.svg" width="940" alt="macrozheng/mall 仓库上运行 cotouch brief OmsPortalOrderServiceImpl 的真实零配置输出"/>
</p>

---

## 快速开始（2 步搞定 —— 本质就是一个 Skill）

无需 `pip install` 第三方包、无需数据库、无需 API Key，**更不需要背任何命令行参数**（仅需系统自带的 Python 3.10+ 标准库与 `git`）。

### 1. 一行命令把 `cotouch` 装进你的 AI 编程工具

任选你正在使用的工具：

```bash
# 通用一行安装（通过 skills.sh 支持 Claude Code / Codex / Cursor / Antigravity / Gemini CLI）
npx skills add Malommmm/cotouch

# 或直接通过 Git 克隆（无需 Node.js）：
git clone https://github.com/Malommmm/cotouch.git ~/.claude/skills/cotouch          # Claude Code
git clone https://github.com/Malommmm/cotouch.git ~/.agents/skills/cotouch          # Codex / Cursor
git clone https://github.com/Malommmm/cotouch.git ~/.gemini/config/plugins/cotouch  # Google Antigravity
gemini extensions install https://github.com/Malommmm/cotouch.git                      # Gemini CLI
```

### 2. 直接用自然语言对 AI 说话即可

安装完成后，AI 会按需在后台调用引擎，零常驻 MCP Token 损耗：

| 你的场景 | 直接对 AI 说的话 |
| --- | --- |
| **日常改代码前防漏改** *（支持 `Class#method` / `file:line` 方法级精准切片）* | *“改 `OrderService#cancelOrder`（或 `useCartStore`）之前，先用 `cotouch` 查一下关联了哪些表、旁路任务、MQ/缓存 Key 和前端页面。”* |
| **改完代码后一键查漏** *（0 模型 Token）* | *“跑一下 `cotouch check-diff`，检查刚改的代码有没有漏同步 Mapper XML、同表旁路任务、事件消费者或缓存清理。”* |
| **零轮次自动护栏挂载** | *“运行 `cotouch setup`，给当前编辑器与 Git 提交钩子一键挂上跨层契约检查。”* |
| **为项目建长期图谱与 CI 门禁** | *“用 `cotouch` 评估当前项目是否值得建图，帮我初始化图谱草稿并接入团队 PR 零冲突门禁。”* |

### 支持的 AI 编程工具与内网 CI 矩阵

| 工具 / 环境 | Skill | MCP（`4` 工具） | 零轮次自动钩子 / 门禁 | 一键接入命令 |
| --- | :---: | :---: | :---: | --- |
| **Claude Code** | ✅ | ✅ | ✅ `PreToolUse` + `PostToolUse` | `npx skills add Malommmm/cotouch` + `cotouch setup` |
| **Cursor / Windsurf** | ✅ | ✅ `.cursor/mcp.json` | — | `npx skills add Malommmm/cotouch` + `cotouch setup --target cursor` |
| **Google Antigravity / Gemini CLI** | ✅ | ✅ | — | `gemini extensions install https://github.com/Malommmm/cotouch.git` |
| **Codex / OpenCode / CodeBuddy（腾讯）/ Qoder（阿里）** | ✅ | ✅ `.mcp.json` | — | `npx skills add Malommmm/cotouch` + `cotouch setup --target mcp` |
| **本地 Git Pre-Commit &amp; 公司内网自建 GitLab CI** | — | — | ✅ `--strict` 仅拦 `HIGH` 硬断链（`0/80` 零误拦） | `cotouch setup --target git` 或 `cotouch check-diff --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict` |

> **默认全程零文档、零维护**：日常改代码只需用默认零配置模式（不生成、不维护任何文档）；支付、订单等核心域如需持久化业务契约与 CI 门禁，可展开下方进阶选项。

<details>
<summary><b>进阶选项：独立 CLI、MCP 服务与业务契约 CI 门禁（<code>docs/cotouch/</code>）</b></summary>

<br/>

- **Level-0 零文档防漏改护栏（默认推荐 · 零维护）** — 在任意裸仓库直接用 `brief`、`query --writers`、`check-diff` 或 `cotouch mcp`，不写任何 Markdown；默认纯 Python 标准库零依赖，若环境可选安装 `pip install "cotouch[ast]"` 则自动无缝升级 Java / TypeScript / Vue / Go 至 `tree-sitter` 语法树精度。
- **Level-1/2 活契约与 CI 门禁治理（可选进阶）** — 仅对支付/订单/状态机等高危模块按需维护 `docs/cotouch/*.md`（Lite 模式 6–15 个核心节点，Full 模式全覆盖）+ PR 零冲突 `"structural"` JUnit/Pytest/Vitest 测试门禁。

如果你希望在终端或 CI 流水线中直接运行，可通过 `uv tool install git+https://github.com/Malommmm/cotouch.git` 安装全局命令，或直接对仓库自带的 [`examples/demo-shop/`](examples/demo-shop/) 示例试跑：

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

# 可选：以极薄 4 工具 stdio MCP 服务运行（暴露 brief / writers / check_diff / verify）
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
| **同仓 Monorepo 与分仓系统** | **同仓多包** *(`jeecg-boot` + `jeecgboot-vue3`、`apps/*`)* 或 **跨仓分离** *(后端主仓 + 只读 `-web` 兄弟仓)* | **生产级** *(Java+Vue3)* / **Beta** *(其他栈)* | 网关前缀剥离将前端 `CALLS_HTTP` 直连后端接口与底层数据库表；多人并行提 PR 支持 `"structural"` 水位零冲突 |

> **不适用场景**：一次性算法脚本、极简无状态 CLI 小工具，或纯非代码办公文档目录（独立财务 Excel 核算台账、行政规章制度、纯项目管理排期表）。

---

## 为什么选 `cotouch`？（与高星同类开源工具的定位互补及 7 大公开仓实测）

AI 改多层业务代码时，真正出线上事故的往往不是你让它改的那个文件，而是**没有任何 `import` 关系、却在读写同一份数据的隐式通道**。下面直接给出与高星同类工具的**源码核实对比与最佳组合分工**：

| 对比维度 | `grep` / `rg` | `codebase-memory-mcp` *(0.12.1)* | `GitNexus` *(1.6.12)* | `Serena` *(LSP)* / `Graphify` | **`cotouch 2.9.0` *(零配置即刻模式)*** |
| --- | --- | --- | --- | --- | --- |
| **最擅长分工（如何互补）** | 精确字面文本搜索 | 150+ 语言高速语法树结构索引 | 18 语言调用链、HTTP 路由与 `Process` 执行流聚类 | **Serena**：LSP 编译器级重命名与找引用<br/>**Graphify**：20+ 语言多模态项目快速摸底 | **改前数据/隐式通道排雷 + 改后跨层契约验漏** *（与 Serena / Graphify 天然互补）* |
| **企业商用与内网合规许可** | 开源 | 开源 | ⚠️ **`PolyForm Noncommercial 1.0.0`** *（非商用许可，公司内部业务仓商用受限）* | `GPL-3.0` *(Serena)* / `Apache-2.0` *(Graphify)* | **✅ `Apache-2.0`** *（公司内网 GitLab 与商业项目可免费无忧使用）* |
| **数据库表、`.sql` DDL 与 MyBatis `.xml` / MBG `<resultMap>`** | ❌ 仅文本匹配，易误判日志 | ❌ 7 个实测仓**代码→表边数全为 `0`**，`.xml` 命中近乎 0 | ❌ **图 Schema 无 `Table` 节点**，且不解析 `.sql` 与 `.xml` 文件 | ❌ 仅符号/语法树级 | **✅ 完整区分表 `READS` / `WRITES` / `LOCKS`、重放 `.sql` DDL、穿透 `.xml`（超 6 成命中）与无 `@TableName` 的 MBG 纯 POJO `<resultMap>`，自动分离 `@Scheduled`/原生 SQL 旁路写点** |
| **无 `import` 隐式通道** *（MQ 死信、Redis/TanStack 缓存、路由守卫、RBAC 权限码、分布式锁）* | ❌ 无 `import` 抓不到 | ❌ 无法串联 MQ 死信、缓存清理、Store 守卫与前后端权限码 | ⚠️ 支持 `Route` 与消息 `Destination`，**无缓存、前端 Store、分布式锁与 RBAC 权限节点** | ❌ 不建模业务数据通道 | **✅ 打通 RabbitMQ DLX/Kafka/Spring Event/Celery、Redis 与 TanStack `queryKey`/SWR、Pinia/单例 Composable/Atom ↔ 路由守卫、`@PreAuthorize`/`@SaCheckPermission` ↔ `v-hasPermi`/`v-auth` 及 Redisson/`@Lock4j`** |
| **改完代码 `git diff` 安全验收** | ❌ 无 | ❌ 无 | `detect_changes` 将 diff 映射到受影响的调用链 `Process` | ❌ 无 | **✅ 两级 `check-diff`**：`HIGH` 硬拦 `.xml`/DDL/`<resultMap>`/HTTP/权限码断链（80 笔真实提交 **`0/80` 零误拦**）；`MEDIUM` 提醒旁路（支持 `// cotouch-ack`） |
| **安装体积与遥测** | 零依赖 | 二进制 + 索引库 | 解压 `230 MB` + `node-gyp` C++ 编译 + `@scarf/scarf` 安装遥测 | LSP 服务 / Python `tree-sitter` | **✅ 0 必装第三方包** *（纯 Python 3.10+ 标准库，可选 `cotouch[ast]`）* · **0 遥测** · 热缓存 **0.11s ~ 0.43s** |

### 真实开源大仓历史回放与对抗注入实测（100% 第三方可复现）

1. **真实大仓 `macrozheng/mall`（625 文件）+ `dromara/RuoYi-Vue-Plus`（731 文件）历史回放与故障注入审计** —— [`benchmarks/run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py)（结果见 [`benchmarks/results/real-repo-audit.json`](benchmarks/results/real-repo-audit.json)）：
   - **连续 80 笔真实已合入提交回放（`mall` 40 笔 + `RuoYi-Vue-Plus` 40 笔）**：`--strict`（`HIGH`）误拦率为 **`0 / 80`（`0.0%`）**；非阻断 `MEDIUM` 提醒仅触发 **`2 / 80`（`2.5%`）**（均为真实修改共享缓存初始化与工作流事件发布的提交；纯改 `log.error` / `log.info` 日志文案的真实提交 `91a71f5c`、`42b5dd19` **实现 `0` 误报**）。
   - **13 组真实仓库故障注入与无害改动反例**：**`6 / 6`（`100%`）真实漏改全部抓获**（含 `PortalOrderDao` 漏写 XML、无 `@TableName` 的 MBG 生成实体 `OmsOrder` 加字段漏同步 `OmsOrderMapper.xml` `<resultMap>`、`mall.sql` 加列漏改 `OmsOrder`、`cancelOrder` 改订单状态提醒 `OrderTimeOutCancelTask` 等旁路、RabbitMQ 死信 `CancelOrderSender → CancelOrderReceiver`、`RuoYi-Vue-Plus` `sys_oss_config` 缓存联动）；**7 组无害改动 `0 / 7`（`0.0%`）零误报**（包括在 `cancelOrder.setStatus(4); // closed` 后加行尾注释、单行注释、空行、只读查询注释、`// cotouch-ack` 行内确认及真实日志提交）。
2. **10 类跨层生产事故 + 6 类日常正常改动同场基准** —— [`benchmarks/run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py)：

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

本项目基于 **Apache License 2.0** 开源发布，详见 [LICENSE](LICENSE)。
