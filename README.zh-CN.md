<p align="center">
  <img src="assets/logo.svg" width="88" height="88" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>在 AI 改完代码刚想交卷那一秒，零成本卡住跨层漏改的烂摊子。</b><br/>
  纯 Python 3.10+ 标准库零依赖 · 0 大模型 Token · 100% 本地离线的全栈爆炸半径引擎与防漏改执行门禁
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;&middot;&nbsp; <b>简体中文</b> &nbsp;&middot;&nbsp;
  <a href="https://malommmm.github.io/cotouch/">在线五泳道交互 Demo</a> &nbsp;&middot;&nbsp;
  <a href="docs/guide-zero-config.md">零配置使用指南</a> &nbsp;&middot;&nbsp;
  <a href="references/error-codes.md">错误码速查</a> &nbsp;&middot;&nbsp;
  <a href="benchmarks/README.md">开源大仓基准数据</a>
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

## 为什么需要它？

前后端分离与微服务项目里，AI 改代码最容易闯祸的地方，都在 **`javac` / `tsc` 单语言编译全过、静态 `import` 引用链却自然断开**的跨层暗道：

- **❌ 没有 `cotouch` 时**：AI 改了后端 `OmsOrder` 字段或关单状态，单文件语法与类型全绿，自信宣布“修改完成”——上线后前端 `.vue` 页面字段变 `undefined`、MyBatis `Mapper.xml` 漏改 `<resultMap>`、半夜跑的 `@Scheduled` 超时关单定时任务写脏数据库。
- **✅ 装上 `cotouch` 后**：改前 `0.17s` 给 AI 拍出精准跨层底图（立省 **78.4%** 盲搜 Token）；改完准备交卷那一秒，本地确定性门禁一把按住漏改文件：

```text
[HIGH]   FRONTEND_DTO_FIELD_UNSYNCED -> mall-admin-web:src/views/oms/order/orderDetail.vue
         后端删改了 OmsOrder.payType，但前端页面仍直接引用该字段！
[HIGH]   ENTITY_FIELD_UNSYNCED       -> mall-mbg/.../OmsOrderMapper.xml (<resultMap> 未同步)
[MEDIUM] BYPASS_WRITER_UNTOUCHED     -> @Scheduled OrderTimeOutCancelTask & MQ CancelOrderReceiver
         也在写 oms_order 表（确认无需联动时，加 // cotouch-ack: OrderTimeOutCancelTask 即可静默）
```

- **零依赖、零算力税、零越界**：不装向量库、不调 Embedding、不外发一行代码；单文件 `.git/cotouch.sqlite`（内置 FTS5 双语检索）落在 `.git/` 内（**0 仓库污染**），默认严格遵守 `root-only` 最小权限作用域。
- **绝不“狼来了”**：只有 100% 确定性的跨层断链才报 `HIGH` 阻断（80 笔真实开源提交回放 **`0.0%` 误拦**）；遇到静态规则看不穿的动态包装或自研请求工厂，通过 **`blindSpots`** 诚实点名 1–2 个文件交给宿主 AI 读源码，绝不瞎猜。

<p align="center">
  <a href="https://malommmm.github.io/cotouch/">
    <img src="assets/live-demo-preview.png" width="920" alt="cotouch 五泳道交互式跨栈爆炸半径图谱 — 点击在线体验"/>
  </a>
</p>

---

## 30 秒上手（装一次 → 冷启动一次 → 不用背任何命令）

### 1. 安装（每台电脑 1 次）

```bash
uv tool install cotouch        # 或: pip install cotouch
```

### 2. 进项目激活（每个仓库 1 次，约 2 秒）

```bash
cd <你的项目目录>
cotouch setup                  # 单仓 / Monorepo（自动装齐：无感图谱增广 + 5 行常驻规则 + 内置 Skill + MCP + Git 钩子）
# cotouch setup --peer ../mall-admin-web   # 前后端分离双仓：显式绑定隔壁仓库路径，一次配好永久写入本地钩子与 MCP
# cotouch setup --strict                   # 进阶：开启 AI 交卷 Stop 硬拦停
```

看到 **4 行激活回执单**（显示索引文件数、跨栈桥接边数与已接线的 IDE 规则/钩子）即代表全部就绪；随时可跑 `cotouch setup --uninstall` 干净卸载。

<details>
<summary>使用 Cursor / Windsurf / Antigravity / Codex / Copilot 或 skills.sh？点此查看一行接入</summary>

```bash
cotouch setup --target cursor        # 可选: cursor | windsurf | antigravity | trae | codex | copilot | all
npx skills add Malommmm/cotouch      # skills.sh 用户（自动优先调本地 cotouch，未装时回退 uvx cotouch）
copilot plugin install Malommmm/cotouch
```
</details>

### 3. 日常怎么用？像平时一样跟 AI 说话

接好钩子与常驻规则后，它像汽车 ABS 一样在后台静默工作，**你不需要记任何子命令**：

| 你平时对 AI 说的大白话 | `cotouch` 在后台自动替 AI 做了什么 |
| --- | --- |
| *“订单超时取消后优惠券没退，帮我找下代码在哪”* | 经本地 SQLite FTS5 双语检索 + 图谱定位入口（`locate` / `pre-search` 增广），少烧 78% 瞎搜 Token |
| *“把 `OmsOrder.payType` 改成 `payChannel`”* | 改前透出前端 `.vue`、MyBatis XML、Spring AOP 与定时任务/MQ 旁路（`brief`）；改后自动验漏（`check-diff`） |
| *“排查下项目里有哪些前后端 404 死接口或字段错位”* | 无需 `git diff`，自动穿透 Axios `baseURL` 与 Vite/Nginx/Gateway 3 跳重写跑存量体检（`shape-check`） |
| **想手动唤起？只需记 1 个词：`/cotouch`** *（或终端 `cotouch auto`）* | 智能分流：有未提交改动 → `check-diff`；干净工作区 → `shape-check`；传文件/路由/表 → `brief`；传大白话 → `locate` |

---

## 支持的技术栈与跨层暗道

| 层级 | 开箱即用的本地确定性穿透能力 | 成熟度 |
| --- | --- | :---: |
| **后端与数据层** | **Java/Kotlin Spring MVC & AOP** · **MyBatis / MyBatis-Plus `.xml` & `<include>`** · **JPA** · **Python FastAPI / Flask / Django (`ast`)** · **Go Gin / Echo / Fiber / Chi** · **SQL DDL 迁移** · 分离常规写表与 `@Scheduled` / `@Async` / `afterCommit` / MQ（RocketMQ `Topic:Tag`、RabbitMQ DLX、Kafka）旁路写手 | 生产级 *(Java)* / Beta *(Py & Go)* |
| **前端与跨端契约** | **Vue 2/3** · **React / Next.js / Nuxt** · **uni-app** · **TypeScript / Zod** · **Pinia / Zustand** Store 删成员阻断 · **Axios `baseURL` + `.env` + Vite → Nginx → Spring Cloud Gateway 3 跳路径重写** · **6 层嵌套 `VO ↔ TS/Vue` 字段、前端 404 对称拦截与 RBAC 权限码对齐** · **gRPC `.proto` 破坏性变更阻断** | 生产级 *(Vue/TS)* / Beta *(React & uni-app)* |

---

## 真实开源大仓实测硬数据（100% 脚本可复现）

| 评测基准（0 索引 Token · 纯本地标准库 · `76` 项跨平台单测全绿） | 实测结果 | 复现脚本 |
| --- | --- | --- |
| **80 笔真实已合入提交历史回放**（`macrozheng/mall` + `RuoYi-Vue-Plus`） | **`0 / 80 (0.0%)`** `--strict` 误拦（注释/纯日志/只读改动自动消音） | [`run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py) |
| **跨层漏改故障注入基准**（10 类真实跨层断链 + 6 类日常干净改动） | **`10 / 10 (100%)`** 精准捕获 · **`0 / 6 (0.0%)`** 误报（同期单语言编译器捕获 `0/10`） | [`run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py) |
| **改前探索 Token 节省评测**（单仓 + 分离双仓共 8 项任务） | 上下文 Token **立省 `78.4%`** · 关联文件召回率从 Grep 基线 `63.6%` 升至 **`100.0%`** | [`run_token_savings_benchmark.py`](benchmarks/run_token_savings_benchmark.py) |
| **超大规模双仓性能**（`ruoyi-vue-pro` + Vue 3 管理端，13,619 文件） | 热缓存 **`0.76s`** 连出 `3,155` 条跨仓 HTTP 边与 `3,410` 条 DTO 契约边 | [`run_dual_repo_benchmark.py`](benchmarks/run_dual_repo_benchmark.py) |

> 完整的 7 大开源仓（含冻结盲测仓 `elunez/eladmin`、`JeecgBoot`、`Netflix/dispatch`）逐仓指标与生态工具互补说明（Serena / GitNexus / codebase-memory-mcp / Graphify）请查阅 **[`benchmarks/README.md`](benchmarks/README.md)**。

---

## 文档导航与开源许可

- **日常零配置全指南（95% 默认用户）**：[`docs/guide-zero-config.md`](docs/guide-zero-config.md)（双仓 `--peer`、微服务 `mesh`、GitLab CI MR 卡点、`// cotouch-ack`、离线图谱导出与 FAQ）
- **错误码与 `blindSpots` 速查手册**：[`references/error-codes.md`](references/error-codes.md)（`HIGH` / `MEDIUM` 修复建议）
- **Level-1/2 高危核心域契约保险箱（5% 可选）**：[`docs/governance-vault.md`](docs/governance-vault.md)（面向资金结算/核心状态机的 `docs/cotouch/` 活契约、TLA+ 并发不变量与 JUnit/Pytest/Vitest 零进程原生 CI 门禁）
- **安全边界、致谢与许可**：100% 本地离线运行，兄弟仓严格只读（详见 [`SECURITY.md`](SECURITY.md) · [`CONTRIBUTING.md`](CONTRIBUTING.md)）。致谢 [Graphify](https://github.com/Graphify-Labs/graphify)、[TLA+](https://github.com/tlaplus/tlaplus)、[ECC](https://github.com/affaan-m/ECC) 与 [LINUX DO](https://linux.do) 社区。基于 **[MIT License](LICENSE)** 开源发布。
