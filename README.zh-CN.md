<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>在 AI 改完代码刚想交卷那一秒，零成本卡住跨层漏改的烂摊子。</b>
  <br/>
  纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 本地离线运行的<b>跨仓防漏改执行门禁</b>与全栈爆炸半径引擎。<b>0.11s–0.76s</b> 穿透 Monorepo、前后端分离双独立 Git 仓与多仓微服务：<b>3 跳网关重写</b>、<b>6 层嵌套 <code>VO↔TS/Vue</code> 契约</b>、MyBatis <code>.xml</code> 与共享物理表、Spring AOP、RocketMQ <code>Topic:Tag</code>、gRPC <code>.proto</code> 与 Pinia/Zustand 暗道 —— 确定性断链直接拦停，<b>80 笔真实提交 <code>0.0%</code> 误拦</b>。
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
  <a href="https://malommmm.github.io/cotouch/"><img src="https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E8%AF%95%E7%8E%A9-5%E6%B3%B3%E9%81%93%E4%BA%A4%E4%BA%92%E5%9B%BE%E8%B0%B1-2563EB" alt="在线交互式试玩"/></a>
</p>

```bash
# 安装一次（0 第三方依赖 · 纯 Python 3.10+ 标准库 · MIT · 100% 本地离线），进项目激活一次：
uv tool install cotouch              # 或: pip install cotouch
cd <你的项目目录> && cotouch setup   # 一条龙装齐 钩子 + 5 行常驻规则 + 内置 SKILL.md + MCP + 首次预热（加 --strict 开启硬拦截）
```

> **真实开源大仓硬数据背书（100% 可复现 · 0 索引 Token）：** 80 笔真实已合入提交回放 **`0 / 80 (0.0%)` `--strict` 误拦**（`macrozheng/mall` + `RuoYi-Vue-Plus`）· **`10 / 10` 跨层漏改全捕获（`0 / 6` 误报）** · 改前探索平均 **省 `78.4%` 上下文 Token**（召回 `100%`）· Linux / macOS / Windows **`74 / 74` 全平台通过**。

```text
# 10 秒看懂真实拦截：AI 改完后端 OmsOrder.java 和 cancelOrder()，javac/tsc 编译全过正准备交差 ——
# cotouch Stop / check-diff --strict 0.17s 本地一把摁住：
[HOLD / HIGH] FRONTEND_DTO_FIELD_UNSYNCED -> mall-admin-web:src/views/oms/order/orderDetail.vue
              后端删改了 OmsOrder.payType，但隔壁前端仓仍直接引用该字段！
[HIGH]        ENTITY_FIELD_UNSYNCED       -> mall-mbg/.../OmsOrderMapper.xml（<resultMap> 未同步）
[MEDIUM]      BYPASS_WRITER_UNTOUCHED     -> @Scheduled OrderTimeOutCancelTask & MQ CancelOrderReceiver
              也在修改 oms_order 状态（如确无需联动，行内加 // cotouch-ack: ... 即可静默）
```

<p align="center">
  <a href="https://malommmm.github.io/cotouch/">
    <img src="assets/live-demo-preview.png" width="960" alt="macrozheng/mall + mall-admin-web 双仓五泳道交互式爆炸半径在线试玩图 — 点击立即体验"/>
  </a>
  <br/>
  <sub><b><a href="https://malommmm.github.io/cotouch/">&#9654; 点击打开在线交互式五泳道 Demo</a></b> —— 基于真实双仓 <code>macrozheng/mall</code> + <code>mall-admin-web</code> 由 <code>cotouch export-html --diff</code> 导出的零 CDN 单文件图谱。点顶部红色告警胶囊，或一键追踪 <code>order/index.vue &rarr; oms_order</code> 跨栈 4 跳链路。</sub>
</p>

---

## 解决什么痛点：为什么前后端分离与微服务项目编译、单测全过，上线却照样出事故？

在真实的生产级前后端分离与微服务集群中，AI 改代码最容易漏改的地方，恰恰落在**静态 `import` 引用链自然断开的两大跨层边界**：
1. **二次封装请求、多级网关重写与深层 DTO 漂移**：前端通常通过封装的 Axios 对象传参（`request.post<RespVO>({ url: \`${BASE}/create\` })`）发起请求，经由 Vite 代理正则、Nginx `proxy_pass`、Spring Cloud Gateway `StripPrefix`/`RewritePath` 与后端 `server.servlet.context-path` 才落到 Controller。一旦后端改动深层嵌套 VO、泛型父类 `BaseVO<T>` 或 MapStruct `@Mapping`，隔壁独立前端仓 TS 编译全过，上线却报 `undefined` 或 `400`。
2. **无 `import` 引用的框架与数据层暗道**：修改某个 Service 时，没有任何显式代码引用的 **`@Scheduled` 定时任务**、**RabbitMQ 死信 / Kafka / RocketMQ `Topic:Tag` 消费者**、**跨语言共享物理数据库表**（Java MyBatis ↔ Python SQLAlchemy）、**Spring AOP 跨类 `@Pointcut` / `bean()` / `IService+` 切面**、**MyBatis 跨 XML `<include>`**、**gRPC `.proto` 契约**、**RBAC 权限码**或**经 `stores/index.ts` 桶导出的 Pinia/Zustand 消费组件**，都可能同时受影响。

<p align="center">
  <img src="assets/fullstack-5lane-lens.svg" width="960" alt="CoTouch 在 mall 与 mall-admin-web 双独立 Git 仓上的五层全栈爆炸半径视图"/>
</p>

### 3 条核心命令 + 1 句 `setup`（其余高级命令按需使用）

| 命令 | 触发时机 | 一键交付什么（0 模型 Token · 纯 Python 标准库 · MIT） |
| --- | --- | --- |
| **`cotouch locate "<query>"`** | **冷启动（不知文件名）** | 基于**标准库 SQLite FTS5 双语 BM25**，用中英文自然语言需求或错误码一键定位入口文件，并直接透出确定性图谱影响面、旁路写手与决策门禁 |
| **`cotouch brief <target>`** | **改代码前** | 支持文件、`Class#method`、`file:line`、**HTTP 路由（`POST /api/...`）**、表或 Store · **`ALLOW`/`WARN`/`HOLD` 决策门禁** · `[EXACT]`/`[INFERRED]`/`[HEURISTIC]` 触点 · Spring AOP（真实切中总数）· `@Scheduled`/`@Async`/`afterCommit`/MQ/Pinia 旁路写手 · 受影响测试 · 稀有桥接词与 **`blindSpots` 盲区交接** |
| **`cotouch check-diff [--strict]`** | **改完代码 / MR** | 自动发现并继承集群 `.cotouch/contract-registry.json` 中的网关重写与耦合仓 · **`HIGH` 确定性断链**（路由/DTO 漂移、Lombok 字段、`.proto` 破坏性变更、Store 删成员、AOP 注解被删、MapStruct/XML/DDL/权限码漏改，详见[错误码手册](references/error-codes.md)）· 非阻断 **`MEDIUM`** 提醒（支持 `// cotouch-ack`） |
| **`cotouch shape-check`** | **Day-1 存量体检** | 无需 `git diff`，穿透 **3 跳 Vite / Nginx / Spring Cloud Gateway 路径重写与 `context-path`** · 揪出**最高 6 层嵌套 DTO 与 TS `Omit`/`Pick`/`&` 字段错位**、**404 孤儿请求**、权限缺口，并诚实输出 **`blindSpots`** 盲区交接（`LOW_FE_EXTRACTION`、`RAW_RESPONSE_WRAPPER` + `[HEURISTIC]` 前端候选线索） |
| **`cotouch setup [--strict]`** | **进项目冷启动（每仓 1 次）** | 静默预热 `.git/cotouch.sqlite`（首次 1–5s，0 仓库污染）并输出 4 行验活回执；自动接线 **Claude Code**（`pre-search` 无感图谱增广 / `pre-edit` / `post-edit` / `Stop` / `SessionStart(compact)`）、**6 端极简 5 行 `always_on` 常驻规则**（Cursor / Codex `AGENTS.md` / Antigravity / `CLAUDE.md` / Windsurf / Copilot）、MCP 与 **Git 钩子**（`--uninstall` 一键撤销） |
| **`cotouch auto [任意输入]`** | **唯一兜底口令** | 零记忆智能单入口（对话里直接敲 `/cotouch`）：有未提交改动 → `check-diff`；工作区干净 → `shape-check`；文件/路由/符号 → `brief`；大白话/错误码 → `locate` |

### 不止防漏改：单仓也能帮 AI 少走弯路、省下 70%+ 探索 Token

平时用 Claude Code / Cursor 改需求，哪怕是单仓库项目，AI 没图谱也经常要连续 `grep` + 翻十几个无关文件，既烧额度又容易漏掉定时任务、XML 或隔壁前端页。改代码前跑一次本地 `cotouch`（`0` 索引 Token、单文件 `.git/cotouch.sqlite` 索引局部子图加载 + 多 `--peer` LRU 槽位 + FTS5、热缓存约 `0.17s`、返回精简交底单平均仅约 `840` 估算 Token），直接一步定位关联文件：

| 实测范围（8 项真实开源仓改前探索任务） | 常规 Grep + 翻文件基线（强基线） | `cotouch` + 精准读文件 *（0 索引 Token）* | 上下文节省与召回提升 |
| --- | :---: | :---: | :---: |
| **单仓项目**（`elunez/eladmin` + `macrozheng/mall`，4 项） | `312,874` 估算 Token · 召回 `56.2%` | **`83,817` 估算 Token** · **召回 `100.0%`**（`0.17s`） | **省 `73.2%` Token** · **召回 `+43.8%`** |
| **前后端分离双仓**（`mall` ↔ `mall-admin-web`，4 项） | `412,820` 估算 Token · 召回 `70.6%` | **`73,211` 估算 Token** · **召回 `100.0%`**（`0.17s`） | **省 `82.3%` Token** · **召回 `+29.4%`** |
| **总计（8 项任务）** | `725,694` 估算 Token · 均 `14.2` 次调用 · 召回 `63.6%` | **`157,028` 估算 Token** · 均 **`10.9` 次调用** · **召回 `100.0%`** | **省 `78.4%` Token** · **召回 `+36.4%`** |

> *口径说明（可一行复现：[`benchmarks/run_token_savings_benchmark.py`](benchmarks/run_token_savings_benchmark.py)，原始数据见 [`benchmarks/results/token-savings-benchmark.json`](benchmarks/results/token-savings-benchmark.json)）*：按 `ceil(chars / 4)` 统计单次加载进上下文的去重字符量，且把 `cotouch` 返回的全部 Markdown/JSON 报告与后续打开的文件原文全部计入（保守下界，未按多轮对话重复重传放大）；Grep 基线已赋予跨双仓搜索与按命中频次排序能力，找齐目标文件立即停止。

### 专为真实企业级多仓架构打磨的 10 项核心能力

`cotouch` 专注中大型前后端分离与微服务团队高频踩中的 **10 类跨层契约与隐式暗道**，全部本地零依赖、零大模型 Token 开箱闭环：

| 核心能力 | `cotouch` 开箱即用的本地闭环能力（纯 Python 3.10+ 标准库 · 0 索引 Token） |
| --- | --- |
| **1. 二次封装 HTTP 请求与跨文件常量** | 原生识别 Axios / Alova 对象传参封装（`request.post<VO>({ url })`）、**`uni.request`/`uni.uploadFile` 与跨文件二次封装函数追踪**、跨文件 URL 前缀常量、`index.ts` 桶重导出及自定义路由工厂。 |
| **2. 3 跳网关代理重写与 `context-path`** | 串联 **Vite**（转义正则 + `.env` 动态键）→ **Nginx**（`location`/`proxy_pass`）→ **Spring Cloud Gateway**（`StripPrefix`/`RewritePath`）+ `context-path`，支持服务亲和与互斥前缀族隔离（`/api/v1` vs `/app-api`）。 |
| **3. 深层跨仓 DTO / VO / TS / Vue 守卫** | 自动解包 `CommonResult<PageResult<VO>>`、局部推断无泛型 `Result<?>`/`AjaxResult`（`INFERRED`）、支持 Lombok `@Data`/`@Getter`/`@Value`/`@FieldDefaults` 包级私有字段、MapStruct `@Mapping`、**6 层嵌套 DTO**、TS/Zod（`Omit`/`Pick`/`Partial`/`&`），并精准区分 Vue 表格列与表单项。 |
| **4. 方法级精确 Spring AOP 切面追踪** | 覆盖 `@annotation`、`@within`、`execution(...)`、`bean(*Service)`、跨类 `@Pointcut` 与 `IService+` 子树；精确到方法维度，准确报告真实切中总数，未挂注解的只读方法保持 `ALLOW`，误删受切注解直接阻断。 |
| **5. 跨语言共享物理表与 MyBatis XML** | 方法级隔离的 Service → Mapper → XML 追踪（支持 4 跳类内私有辅助方法写闭包、`IService<E>`/`BaseMapper<E>`、`@TableName`、`table-prefix`、反引号 SQL、跨 XML `<include>`、`<resultMap>`）、SQLAlchemy、Go SQL 与 Prisma/Drizzle，分离常规写点与 `@Scheduled`/`@Async`/`afterCommit`/MQ 旁路。 |
| **6. Tag 隔离的跨仓消息队列与事件** | 打通 Kafka、RabbitMQ 死信队列（DLX）、Spring Events、Celery 与 **RocketMQ `Topic:Tag` 严格隔离**（支持 `TAG_A \|\| TAG_B`、常量 Tag 与 `*` 通配符，不同业务 Tag 零误连）。 |
| **7. 多语言跨文件路由前缀组装** | 打通 FastAPI / Flask 多跳 `include_router(prefix=...)`、Go Gin / Echo / Fiber / Chi 跨文件 `*RouterGroup` 挂载，以及 Spring 自定义组合元注解（`@AdminRestController`），并自动排除纯 Node/Koa/Express 后端路由误判。 |
| **8. 跨仓 gRPC 服务与 `.proto` 破坏性守卫** | 跨独立仓库自动连通 Go / Java（`newBlockingStub` / `newBlockingV2Stub`）/ Python / TS 客户端与服务端；删改 `.proto` 服务、RPC 或消息字段直接触发 `HIGH` 阻断。 |
| **9. 跨端 RBAC 权限码与 Store 删成员守卫** | 对齐 `@PreAuthorize` / `@SaCheckPermission` / `@RequiresPermissions` 与 `v-hasPermi` / `v-auth`；区分前端本地存储写入（`WRITES_STORAGE`）与清理（`EVICTS_KEY`），穿透 `stores/index.ts` 桶导出追踪 Pinia 与 Zustand。 |
| **10. 多仓网格 + 单文件 SQLite FTS5 多跳检索** | `cotouch mesh sync --auto` 串联集群契约并支持精确表名 `mesh impact`；单文件 `.git/cotouch.sqlite` 支撑索引局部子图秒级加载、**5 槽位多 `--peer` LRU 缓存**、中英双语 FTS5 `locate`/`search`、统计桥接词召回（`[HEURISTIC]`）与多跳 `WHY` 溯源。 |

### 诚实的能力边界：确定性测绘底图 vs. 大模型语义交接

`cotouch` 是**零成本的确定性底图测绘仪**，不是用来替代大模型的。遇到静态规则看不穿的暗角时，`cotouch` 从不瞎猜，而是输出精简的 **`blindSpots`** 交接清单，精准点名哪 1–2 个文件需要交给宿主 AI 读代码：

| 场景 / 层级 | `cotouch`（确定性铁证 · 0 Token · 每次结果一致） | 明确的 `blindSpots` 交接给大模型 |
| --- | --- | --- |
| **Spring / MyBatis-Plus / JPA + Vue / React / uni-app** | 完整端点、方法级 Mapper/XML、写表旁路、DTO/TS、AOP、权限与网关重写证明 | 无泛型 `Result<?>` / 动态 `Map` 输出 `RAW_RESPONSE_WRAPPER` 交由 AI 核对返回体 |
| **多仓微服务与前后端分离双仓** | 精确跨仓 HTTP/gRPC/MQ/共享表图谱（`mesh sync` + 多 `--peer` LRU 槽位） | 多个后端同路径无网关分流时输出 `AMBIGUOUS_MULTI_BACKEND_ROUTE` 交由人工/AI 确认 |
| **自定义请求工厂与冷门框架** | 诚实报告 `LOW_FE_EXTRACTION` 警告 + SQLite FTS5 `[HEURISTIC]` 候选线索 | 输出 `LOW_FE_EXTRACTION` / `NO_STATIC_GRAPH_EDGES` 并点名未解析文件 |
| **隐性业务约定与跨文件错误码** | 提取稀有跨文件暗号（`unmodeledBridgeTerms`）与多跳 ADR/Commit `WHY` 溯源 | 输出 `UNMODELED_BRIDGE_TERMS` 交由大模型理解业务意图 |

<p align="center">
  <img src="assets/brief-mall-output.svg" width="940" alt="macrozheng/mall 仓库上运行 cotouch brief OmsPortalOrderServiceImpl 的真实零配置输出"/>
</p>

---

## 快速开始（装一次 → 2 秒冷启动验活 → 彻底忘掉命令）

无需安装任何第三方依赖包、无需外部数据库、无需 API Key，**更不需要在几十个 Skill 里背 `cotouch xxx` 指令**（仅需系统自带的 Python 3.10+ 标准库含 `sqlite3` FTS5 与 `git`）。

### 第 1 步：每台电脑装一次

```bash
# 推荐（一条龙闭环：装引擎 + 自动接线全端常驻规则 + 钩子 + 内置 SKILL.md + MCP）：
uv tool install cotouch                            # 或: pip install cotouch
```

<details>
<summary>其他安装方式（skills.sh / Copilot / Gemini / Antigravity / Claude 原生插件）</summary>

```bash
# 通过 skills.sh 安装通用 Skill（自动优先调 `cotouch`，未装时无缝回退 `uvx cotouch`）：
npx skills add Malommmm/cotouch

# 各客户端原生插件 / Git 克隆（无需 Node.js，自带引擎 + hooks/hooks.json + Skill）：
copilot plugin install Malommmm/cotouch                                              # GitHub Copilot CLI
gemini extensions install https://github.com/Malommmm/cotouch.git                    # Gemini CLI
git clone https://github.com/Malommmm/cotouch.git ~/.gemini/config/plugins/cotouch   # Google Antigravity
git clone https://github.com/Malommmm/cotouch.git ~/.claude/plugins/cotouch          # Claude Code 插件
```
</details>

### 第 2 步：进业务项目冷启动一次（约 2 秒 —— 10 秒验活）

进入你的业务仓库根目录，跑一次 **`cotouch setup`**：

```bash
cd <你的项目目录>
cotouch setup          # 默认：非阻断 Grep 图谱增广 + 提醒 + 5 行常驻规则 + 内置 SKILL.md + MCP + Git 钩子
# cotouch setup --strict      # 进阶：开启 Stop 交卷硬拦停 + pre-search/HOLD 硬护栏
# cotouch setup --no-skills   # 跳过向 IDE 目录写入 SKILL.md
# cotouch setup --uninstall   # 洁癖退出：一键清理全部 cotouch 钩子、规则块、MCP 与内置 Skill，不伤原有配置
```

冷启动一次性解答新人最关心的 3 个问题：
- **零文档、零仓库污染**：不往仓库里写任何业务 Markdown 文档，所有索引和缓存只落在单个 `.git/cotouch.sqlite` 文件里（不进 Git）。
- **首次冷扫（1–5 秒）→ 后续亚秒（0.11s–0.76s）**：`setup` 会顺手把首次冷扫预热完，后续由非阻塞 Git `post-commit` / `post-checkout` 后台自动增量保鲜。
- **前后端分离双仓**：只要前后端两个仓库平级放在同一父目录，首次冷扫**自动认亲**（异目录传一次 `--peer ../frontend` 即可）。

终端或对话框出现下面这张 **4 行激活回执单**，就说明 100% 装活了：

```text
[cotouch] Cold-start complete (default auto-enrich + alert; cache: .git/cotouch.sqlite, FTS: fts5)
  - Workspace: mall (spring-mybatis, 625 indexed files, warm-up 1.12s -> subsequent queries ~0.15s)
  - Auto-paired sibling repo(s): web (../mall-admin-web) (145 HTTP bridges, 154 DTO edges)
  - Auto-wired guardrails: .claude/settings.local.json, .claude/skills/cotouch*, .cursor/rules/cotouch.mdc, .git/hooks/pre-commit
  - Next step: no commands to memorize — ask your AI to edit code normally, or type `/cotouch` / `cotouch auto` anytime.
```

### 第 3 步：彻底忘掉 `cotouch`，像平时一样跟 AI 说话

钩子和 5 行 `always_on` 常驻规则接好后，**你一个 `cotouch` 子命令都不用背**——它就像汽车 ABS 一样在后台静默护航：

| 你平时正常怎么对 AI 说话 *（完全不用提 `cotouch`）* | `cotouch` 在后台自动替你干了什么 |
| --- | --- |
| *“订单超时取消后优惠券没退，帮我找下相关代码在哪。”* | AI 调 `Grep` 时自动经 SQLite FTS5 注入图谱触点（`pre-search` 增广）或自动走 `locate`，少烧 78% 瞎搜 Token |
| *“把 `OmsOrder` 里的 `payType` 改成 `payChannel`，顺便改下取消订单逻辑。”* | 改前自动浮出隔壁前端仓 `.vue`、MyBatis XML 和 `@Scheduled`/MQ 旁路；改完想交卷时 `Stop` / `check-diff` 自动卡住漏改 |
| *“帮我排查下我们前后端有哪些 404 死接口，或者字段对不上的地方。”* | 无需 `git diff`，自动穿透 3 跳网关跑全库 `route-map` + `shape-check`，并诚实标出 `blindSpots` 盲区 |
| *“提交前帮我复核一遍，刚才改的有没漏同步的地方。”* | 自动跑跨层契约终检（同时本地 Git `pre-commit` 在提交时死守确定性 `HIGH` 断链） |
| **真想手动喊它一下？全宇宙只需记 1 个词：`/cotouch`** *（或 `cotouch auto`）* | 自动路由：有未提交改动 → `check-diff`；工作区干净 → `shape-check`；传文件/路由/符号 → `brief`；传大白话 → `locate` |

### 支持的 AI 编程工具与内网 CI 矩阵

| 工具 / 环境 | Skills（`3` 个） | MCP（`10` 工具） | 零记忆自动钩子 / 常驻 5 行规则 | 一键冷启动接入 |
| --- | :---: | :---: | --- | --- |
| **Claude Code** | ✅ | ✅ | ✅ `PreToolUse`（`Grep` 增广 + `Edit`）、`PostToolUse`、`Stop`、`SessionStart(compact)` + `CLAUDE.md` | `cotouch setup [--strict]` *（插件自带 `hooks/hooks.json`）* |
| **Cursor** | ✅ | ✅ `.cursor/mcp.json` | ✅ `.cursor/rules/cotouch.mdc`（`alwaysApply: true`） | `cotouch setup --target cursor` |
| **Codex / 通用 Agent** | ✅ | ✅ `.codex/config.toml` | ✅ `AGENTS.md`（带标记幂等 5 行规则块） | `cotouch setup --target codex` |
| **Google Antigravity / Gemini CLI** | ✅ | ✅ `.gemini/settings.json` | ✅ `.agent/rules/cotouch.md`（`trigger: always_on`） | `cotouch setup --target antigravity` |
| **Windsurf / Trae** | ✅ | ✅ `.windsurf` / `.trae` | ✅ `.windsurf/rules/cotouch.md`（`trigger: always_on`） | `cotouch setup --target windsurf\|trae` |
| **GitHub Copilot CLI** | ✅ | ✅ `mcp.json` | ✅ `.github/copilot-instructions.md`（带标记幂等 5 行规则块） | `cotouch setup --target copilot` |
| **本地 Git 钩子 &amp; 公司内网自建 GitLab CI** | — | — | ✅ `pre-commit`（仅拦 `HIGH`）+ `post-commit`/`post-checkout` 自动保鲜 | `cotouch setup --target git` 或 `cotouch check-diff --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict` |

> **95% 的日常场景根本不需要 `docs/cotouch/`**：默认 **`Level-0` 零文档护栏**在任意裸仓库直接跑通 `locate` / `brief` / `check-diff` / `shape-check` / `route-map` / `api-impact` / `trace` / `mesh`，不生成任何受 Git 跟踪的文件（仅在 `.git/cotouch.sqlite` 落单文件缓存）。只有支付结算、账务、核心状态机这类 5% 的高危模块需要防劣化锁死时，才按需开启下方的 **`Level-1/2` 契约保险箱**。

<details>
<summary><b>进阶与可选：独立 CLI、MCP 服务与 Level-1/2 核心域契约保险箱（<code>docs/cotouch/</code>）</b></summary>

<br/>

- **Level-0 — 日常零配置防漏改护栏（95% 默认 · 0 文档 · 0 维护）**：在任意裸仓库直接运行 `locate`、`search`、`brief`、`check-diff`、`shape-check` 与 `cotouch mcp`；默认纯 Python 标准库零依赖，可选 `pip install "cotouch[ast]"` 自动无缝升级 Java / TypeScript / Vue / Go 至 `tree-sitter` 语法树精度。
- **Level-1/2 — 高危核心域契约保险箱（5% 按需开启）**：面向资金结算、库存扣减、复杂状态机等绝不容许隐性规则腐化的核心模块，开启 `docs/cotouch/*.md`（Lite 模式 6–15 个核心节点，Full 模式 100% 覆盖）+ PR 零冲突 `"structural"` 水位指纹 + TLA+ `@tla-spec` 并发不变量锚定 + 施工期 `flag` / 整理期 `prune` 解耦卫生闭环（`cotouch-curate`）+ 零 Python 进程的 JUnit 5 / Pytest / Vitest 原生 CI 门禁（`Fingerprint Spec v1`）。

如果你希望在终端或 CI 流水线中直接运行，可通过 PyPI 安装全局命令（`uv tool install cotouch` 或 `pip install cotouch`，加 `[ast]` 可选启用 `tree-sitter`），或直接对仓库自带的 [`examples/demo-shop/`](examples/demo-shop/) 示例试跑：

```bash
# 自然语言 / 错误码冷启动入口定位 + Agentic 有界多跳检索（零依赖 SQLite FTS5）
python scripts/cotouch_cli.py locate     --root examples/demo-shop "cancel order recovery"
python scripts/cotouch_cli.py search     --root examples/demo-shop --terms orders --expand-bridges

# 一键生成 Markdown 防漏改交底单（支持 文件 / 类名 / Class#method / file:line 方法级精准切片）
python scripts/cotouch_cli.py brief      --root examples/demo-shop OrderService#capturePayment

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
python scripts/cotouch_cli.py export-html --root <repo> --out graph.html

# Knowledge Factory 知识卫生闭环（施工期零阻断插旗 + 整理期只读体检与安全退役规划）
python scripts/cotouch_cli.py flag        --root <repo> --kind custom-factory --target src/api/factory.ts --note "自定义请求工厂"
python scripts/cotouch_cli.py prune       --root <repo> [--retire flows/legacy.md]

# 可选：以 10 工具 stdio MCP 服务运行（brief / locate / search / route_map / shape_check / api_impact / trace / writers / check_diff / verify）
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
| **Python 后端、Vue 3 与 uni-app 前端** | **Python** *(FastAPI / Flask / Django + SQLAlchemy 标准库 AST)*<br/>**Vue 3 + Vite** *(Vue Router、Pinia、TypeScript)* · **uni-app** *(`pages.json` 分包、`uni.request` 封装、自动忽略 `unpackage`/`uni_modules`)* | **已验证 Beta**<br/>*(`Netflix/dispatch` 与 `vue-pure-admin` 公开仓实测)* | FastAPI 路由与 SQLAlchemy 表写通道分离；Vue Router 与 uni-app `pages.json` 分包 / `uni.navigateTo` 页面跳转链、`uni.request` 跨文件二次封装追踪，以及 Pinia Store **常规写点 vs 守卫/拦截器写点分离** |
| **其他全栈与微服务框架** | **Go** *(Gin / Echo / Fiber / Chi 跨文件 `*RouterGroup`、gRPC `.proto`)* · **Next.js / Nuxt** *(Route Handlers、Prisma、Drizzle、Zod)* · **React** *(Zustand/Redux)* · **NestJS** | **早期 Beta**<br/>*(多仓集群与 E2E 测试套件已验证)* | 跨文件 Go 路由组挂载、`.proto` 破坏性变更拦截、文件系统与控制器路由、Prisma/Drizzle 表读写识别、Zustand/Redux 删成员阻断及同仓 `@/` 别名解析 |
| **同仓 Monorepo、双独立仓与 N 仓微服务集群** | **同仓多包** *(`JeecgBoot`、`apps/*`)* · **双独立 Git 仓** *(`ruoyi-vue-pro` + Vue 3 前端、`mall` &harr; `mall-admin-web`)* · **N 仓微服务集群** *(网关 + Java/Go/Python 微服务 + 多前端)* | **生产级** *(Java+Vue3/TS)* / **Beta** *(多语言集群)* | 零参数双向认亲与 `cotouch mesh sync --auto`、3 跳网关重写、**3,155+ 条跨仓 HTTP 桥接**、`RespVO/ReqVO` 与 `.proto` 断链拦截、共享表与 RocketMQ Tag 隔离，以及多仓联合 `check-diff` |

> **不适用场景**：一次性算法脚本、极简无状态 CLI 小工具，或纯非代码办公文档目录（独立财务 Excel 核算台账、行政规章制度、纯项目管理排期表）。

---

## 生态定位：专注企业级跨仓契约暗道，与通用 AST / LSP 工具各司其职

不同的代码智能工具服务于不同层级。通用 AST / LSP 图谱工具擅长**广谱多语言符号检索与编译器级精确重构**；而 `cotouch` 专注解决**前后端分离与微服务架构里的业务契约、网关/框架隐式暗道与离线 `check-diff` 门禁**，两者天然互补：

| 工具 / 类别 | 核心设计定位 | 最适合的场景 |
| --- | --- | --- |
| **[Serena](https://github.com/oraios/serena)** | LSP 语义符号与精准编辑 | 跨语言编译器级精确重命名、符号定义跳转与结构化重构 |
| **[codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp)** *(MIT)* | C + Tree-sitter + Hybrid LSP（覆盖 60+ 种语言） | 广谱多语言仓库检索、C/C++/Rust 等底层工程符号导航与全局探索 |
| **[GitNexus](https://github.com/abhigyanpatwari/GitNexus)** | 嵌入式 Tree-sitter 图数据库与执行流 | 通用 AST 函数调用链追踪、执行流程可视化与常规代码库图谱分析 |
| **[Graphify](https://github.com/Graphify-Labs/graphify)** *(Apache-2.0 / MIT)* | 多模态（~40 种语言 + 文档/架构图）图谱聚类 | 接手陌生多语言项目时的全景架构梳理与社区聚类理解 |
| **[Understand-Anything](https://github.com/Egonex-AI/Understand-Anything)** *(MIT)* | 多智能体 LLM 架构与业务流摘要 | 快速生成自然语言业务流程文档与高层架构导览 |
| **`cotouch`** *(MIT · 0 依赖 · 0 Token)* | **企业级全栈契约与隐式数据/框架暗道守卫** | **改代码前后的全栈防漏改与离线门禁**：封装 HTTP 请求 + 3 跳网关重写、6 层嵌套 VO↔TS/Vue 漂移、MyBatis XML + 跨语言共享表、`@Scheduled`/MQ/RocketMQ Tag/Spring AOP/Pinia/RBAC/gRPC `.proto` 守卫，以及内网 GitLab MR 离线卡点 |

> **推荐搭配方式**：需要广谱多语言符号探索或编译器级精确重命名时，搭配 **Serena / codebase-memory-mcp / Graphify**；而在**修改业务 Service、DTO/VO、MyBatis XML、全局 Store 或 `.proto` 契约前后**，运行零依赖的 **`cotouch`** 亚秒级守住跨仓接口契约与隐式写入暗道。

### 真实开源大仓与多仓集群实测证据（100% 第三方可复现）

1. **前后端独立双 Git 仓全栈穿透基准（`macrozheng/mall` + `mall-admin-web` 与 `YunaiV/ruoyi-vue-pro` + 官方独立 Vue 3 管理端仓库，共 13,619+ 文件）** —— [`benchmarks/run_dual_repo_benchmark.py`](benchmarks/run_dual_repo_benchmark.py)（结果见 [`benchmarks/results/dual-repo-benchmark.json`](benchmarks/results/dual-repo-benchmark.json)）：
   - **零参数异名双仓自动配对与亚秒级全栈审计**：自动配对 `mall` &harr; `mall-admin-web`（热缓存 **`0.28s`**，`145` 条跨仓 HTTP 边、`154` 条 DTO 契约边，`shape-check` 校验 51 个 DTO 绑定接口实现 **`0` 条 `HIGH` 误拦**，`trace orderDetail.vue oms_order` 4 跳直达）以及目录名完全不同的 `ruoyi-vue-pro` &harr; 官方独立 Vue 3 管理端仓库（**13,619 个文件热缓存仅 `0.76s`**，自动连出 **`3,155` 条跨仓 HTTP 桥接边**、**`3,410` 条接口 DTO 契约边**与 `1,481` 条 RBAC 权限通道，`api-impact /admin-api/pay/order/submit` 仅 **`0.43s`** 精准置顶 `PayOrderExpireJob` 与 `PayNotifyJob`）。
   - **前后端双向穿透**：直接在前端仓运行 `cotouch brief src/views/oms/order/orderDetail.vue`，跨 HTTP 自动穿透到隔壁后端仓揪出 **`oms_order` 数据库表**、**`@Scheduled` 超时关单定时任务 `OrderTimeOutCancelTask`** 与 **RabbitMQ 消费端 `CancelOrderReceiver`**；在后端仓运行 `cotouch brief UserRespVO` 直接定位 `admin:api/system/user/index.ts` 与 `admin:views/system/user/index.vue`。
   - **跨双仓故障注入与双仓同步反例**：**`5 / 5`（`100%`）跨仓断链全部精准捕获**（改名 `OmsOrder.payType`、新增 `@NotBlank receiverEmail`、删改 `/update/close`、改名 `UserRespVO.nickname`、变更 `@PreAuthorize('system:user:create')`），且在**前后端两个独立 Git 仓同步修改时实现 `0 / 4`（`0.0%`）零误报**。
2. **真实大仓 `macrozheng/mall`（625 文件）+ `dromara/RuoYi-Vue-Plus`（731 文件）历史回放与故障注入审计** —— [`benchmarks/run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py)（结果见 [`benchmarks/results/real-repo-audit.json`](benchmarks/results/real-repo-audit.json)）：
   - **连续 80 笔真实已合入提交回放（`mall` 40 笔 + `RuoYi-Vue-Plus` 40 笔）**：`--strict`（`HIGH`）误拦率为 **`0 / 80`（`0.0%`）**；非阻断 `MEDIUM` 提醒仅触发 **`2 / 80`（`2.5%`）**（均为真实修改共享缓存初始化与工作流事件发布的提交；纯改 `log.error` / `log.info` 日志文案的真实提交 `91a71f5c`、`42b5dd19` **实现 `0` 误报**）。
   - **13 组真实仓库故障注入与无害改动反例**：**`6 / 6`（`100%`）真实漏改全部抓获**（含 `PortalOrderDao` 漏写 XML、无 `@TableName` 的 MBG 生成实体 `OmsOrder` 加字段漏同步 `OmsOrderMapper.xml` `<resultMap>`、`mall.sql` 加列漏改 `OmsOrder`、`cancelOrder` 改订单状态提醒 `OrderTimeOutCancelTask` 等旁路、RabbitMQ 死信 `CancelOrderSender → CancelOrderReceiver`、`RuoYi-Vue-Plus` `sys_oss_config` 缓存联动）；**7 组无害改动 `0 / 7`（`0.0%`）零误报**（包括在 `cancelOrder.setStatus(4); // closed` 后加行尾注释、单行注释、空行、只读查询注释、`// cotouch-ack` 行内确认及真实日志提交）。
3. **7 仓多语言微服务集群回归与 10 类跨层漏改基准** —— [`tests/test_engine.py`](tests/test_engine.py)（`74` 项标准库单元测试）与 [`benchmarks/run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py)：
   - 完整覆盖 7 仓多语言集群（`api-gateway` + Java/Go/Python 微服务 + 2 个 Vue/TS 前端仓）：端到端回归 3 跳 `Vite（正则 + .env）→ Nginx → SCG` 与 Spring `context-path`、HTTP 前缀族与 RocketMQ `:TAG` 隔离、Go 跨文件 `*gin.RouterGroup` 与 FastAPI 多跳 `include_router`、`mesh` ↔ `check-diff` 注册表自动合脑、Pinia/Zustand 删成员 `HIGH` 拦截、`.proto` 破坏性变更 `HIGH` 拦截及 Spring AOP 跨类 `@Pointcut` / `bean()` / `IService+` / 方法级防连坐。

| 检查层级 | 拦住跨层漏改 *(共 10 类真实事故)* | 正常改动误报 *(共 6 类日常操作)* | 原因说明 |
| --- | :---: | :---: | --- |
| **单语言编译与语法类型检查** *(`javac` / `tsc` / SQL / XML)* | `0 / 10` | `0 / 6` | 单文件语法与类型全部合法，断掉的是跨层隐式契约 |
| **通用 `import` 静态引用图 1 跳提醒** | `2 / 10` | `6 / 6` | 静态 `import` 无法跨越 `.xml`、`.sql`、同表定时任务、网关重写、MQ、Redis 与 RBAC，且难以区分纯注释/纯日志改动 |
| **`cotouch check-diff` *(零配置即刻模式)*** | **`10 / 10`** *(直指具体漏改文件)* | **`0 / 6` *(零误报)*** | 精准校验跨层数据、API、AOP、Store 与 `.proto` 契约，自动抵消注释/纯日志/只读查询改动 |

### 在 7 个知名开源大仓里零配置抓出了什么？（0 行人工文档）

- **[`elunez/eladmin`](https://github.com/elunez/eladmin) *(2.1 万星 Spring Boot + JPA + Redis + RBAC 后台 —— 引擎冻结后纯盲测仓)***：在 `engine/cotouch/*.py` 冻结（`SHA-256: 7b8bf5cb6360...`）后首次克隆直跑，热缓存仅 **0.11 秒**（抽出 138 个接口、45 张 JPA/SQL 表、59 条 `@PreAuthorize` 权限通道、9 条 Redis 缓存通道），无历史静态 `R@10 / R@38 / R@71` 全面领先 `untyped_import` 静态基线，聚焦提交 `R@10` 达 **`47.22%`**（`import + Git 历史` 为 `43.33%`，`R@71` 达 **`67.50%`** vs `56.18%`）。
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
| **Java / Kotlin + Spring MVC / AOP** | **结构化确定性（`EXTRACTED`）** | 平衡括号注解解析（`@RequestMapping` 数组、自定义组合元注解 `@AdminRestController`、`server.servlet.context-path`、剥离注释、排除 `@ControllerAdvice`）、按 `package + import` 消歧的全类型代码图（`Controller`、`Service`、`ReqVO/RespVO/DTO` 含泛型继承与 Jackson getter、`DO/Entity`、MapStruct `@Mapping`、`Enum`、`Mapper`、`Job`）、**Spring AOP**（`@annotation` / `@within` / `execution` / `bean()` / 跨类 `@Pointcut` / `IService+` 子树与方法级 `advisedPoints`）、`@TableName`/全局 `table-prefix`、RocketMQ `Topic:Tag`/Kafka/RabbitMQ DLX、Java gRPC 存根（`newBlockingStub`/`newBlockingV2Stub`）与原生 SQL 写表。 |
| **MyBatis Mapper XML & SQL DDL** | **结构化确定性（`EXTRACTED`）** | 按版本号自然排序重放 DDL（`CREATE`、`ALTER ADD/DROP/RENAME COLUMN`、`DROP TABLE/VIEW`）、`<resultMap>` 字段映射、跨 XML `<include refid>` 片段展开与 `XML_INCLUDE_COLUMN_UNSYNCED`，以及语句级 **`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`** 分离。 |
| **Python（标准库 `ast`：FastAPI / Flask / Django）** | **结构化确定性（`EXTRACTED`）** | 基于 Python 标准库 `ast` 解析跨文件多跳 `include_router(prefix=...)` / `register_blueprint` / Django `urls.py` 路由、SQLAlchemy/SQLModel/Django ORM 模型（含 `Column` 重命名与 `Meta.db_table`）、Pydantic/dataclass/TypedDict 字段、函数级符号调用切片、相对模块导入及 AST 级 ORM / `execute(text(...))` 读写分离。 |
| **前端、Next.js/Nuxt、Monorepo 与 TS ORM** | **结构化 + 启发式（`EXTRACTED` / `INFERRED`）** | Axios/Alova 对象封装请求 + 跨文件 URL 常量与桶导出、3 跳 **Vite（正则 + `.env` 动态键）/ Nginx / SCG** 重写、Vue Router 与 React/Next.js/Nuxt 路由、Pinia（Setup/Options）与 Zustand（含柯里化 TS）旁路及 `STORE_MEMBER_REMOVED`、Prisma/Drizzle 表读写、多行与单行紧凑 TS 接口 + `Omit`/`Pick`/`&` 工具类型 + Zod + ES6 解构，以及 `@/` 别名解析。 |
| **Go（`Gin` / `Echo` / `Fiber` / `Chi`）与 gRPC `.proto`** | **结构化 + 启发式（`EXTRACTED` / `INFERRED`）** | 同文件与按 receiver/包限定的跨文件 `*gin.RouterGroup` 挂载、内嵌 SQL `READS_TABLE` / `WRITES_TABLE` 引用，以及 `.proto` 服务/RPC/消息解析与跨仓 `PROTO_CONTRACT_BREAKING_CHANGE` 守卫。 |
| **TLA+ 形式化模型（`.tla`）** | **结构化确定性（`EXTRACTED`）** | 模块符号与 `Inv_*` 安全不变量，经 `@tla-spec:Model.tla#Inv_*` 锚定后自动将后续触及改动升级为 `T2`。 |

</details>

---

## 开源致谢

感谢 **[Graphify](https://github.com/Graphify-Labs/graphify)** *（本地确定性图谱与零 CDN HTML 可视化灵感；`cotouch` 为纯 Python 标准库独立实现）*、**[TLA+ (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *（表写入通道桥接并发状态机校验）*、**[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *（CLI 优先的多智能体 Skill 封装）*、**[Obsidian](https://obsidian.md/)** 与 **[Andrej Karpathy 的 LLM 编程准则](https://x.com/karpathy/status/2015883857489522876)**。

---

## 隐私与安全边界

- **100% 本地离线执行**：仅使用 Python 3.10+ 标准库与本地 `git`（不启用 `shell=True`），零网络请求、零 API Key、零遥测。
- **兄弟仓物理只读保证**：`siblingRepos` 中的外部仓库严格只读，详见 [SECURITY.md](SECURITY.md)。

---

## 贡献与开源许可

欢迎提交语言扫描器增强、真实开源项目示例与 Bug 反馈！请参阅 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。

本项目基于 **MIT License** 开源发布，详见 [LICENSE](LICENSE)。

## 友情链接

- **[LINUX DO](https://linux.do)** — 新的理想型社区（欢迎在 LINUX DO 交流使用反馈）
