<p align="center">
  <img src="assets/logo.svg" width="80" height="80" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>AI 说改完了、编译也全绿，结果一测前端页面显示 <code>undefined</code> —— <code>cotouch</code> 在 AI 交卷前帮你拦住这类跨层漏改。</b><br/>
  <b>代码不出本机</b> · 100% 纯本地离线运行 · 不调任何大模型 · 不上传一行代码 · 零第三方依赖
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;&middot;&nbsp; <b>简体中文</b> &nbsp;&middot;&nbsp;
  <a href="https://malommmm.github.io/cotouch/">在线交互图谱</a> &nbsp;&middot;&nbsp;
  <a href="docs/guide-zero-config.md">零配置使用指南</a> &nbsp;&middot;&nbsp;
  <a href="references/error-codes.md">错误码速查</a> &nbsp;&middot;&nbsp;
  <a href="benchmarks/README.md">基准数据</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="https://pypi.org/project/cotouch/"><img src="https://img.shields.io/pypi/v/cotouch?color=3776AB&logo=pypi&logoColor=white" alt="PyPI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <a href="https://skills.sh/malommmm/cotouch"><img src="https://img.shields.io/badge/skills.sh-Malommmm%2Fcotouch-0f172a" alt="Agent Skill on skills.sh"/></a>
  <a href="https://glama.ai/mcp/servers/Malommmm/cotouch"><img src="https://glama.ai/mcp/servers/Malommmm/cotouch/badges/score.svg" alt="Malommmm/cotouch MCP server"/></a>
</p>

---

## 10 秒先试一下（不碰你的任何文件）

<p align="center">
  <img src="assets/demo.gif" width="920" alt="cotouch demo 演示：10 秒内拦住一次 AI 只改后端、漏改前端页面的漏改"/>
</p>

```bash
pip install cotouch        # 或: uv tool install cotouch
cotouch demo               # 在临时目录跑一次真实的跨层漏改拦截，结束自动清理（加 --keep 可保留目录自己试）
```

> **为什么编译器拦不住？** AI 改了 Java 实体或接口字段、顺手改了 XML，单仓 `javac` / `tsc` 编译全绿；但隔壁 Vue 页面、MyBatis 映射或定时任务不会跟着报错——`cotouch` 在本地把前后端、XML、数据库表与定时任务连成一张图，AI 准备交卷时一把按住漏改。

---

## 在自己的项目里用（两步，之后不用背任何命令）

### 1. 安装（每台电脑 1 次）

```bash
pip install cotouch        # 或: uv tool install cotouch
```

### 2. 进入项目激活（每个仓库 1 次，约 2 秒）

```bash
cd <你的项目目录>
cotouch setup                              # 单仓 / Monorepo：自动接入编辑器 AI 规则、钩子与 Git 检查
# cotouch setup --peer ../mall-admin-web   # 前后端分离双仓：指定隔壁仓库路径，一次配好永久生效
# cotouch setup --strict                   # 进阶：发现确定的跨层断链时直接拦停 AI 交卷
```

配置完后**照常和 Cursor / Trae / Claude Code / Copilot / Windsurf / Codex 里的 AI 说话即可**，无需记任何命令；随时可用 `cotouch setup --uninstall` 干净卸载。

<details>
<summary>按特定编辑器接入（Cursor / Trae / Windsurf / Antigravity / Codex / Copilot）或 skills.sh</summary>

```bash
cotouch setup --target cursor        # 可选: cursor | trae | windsurf | antigravity | codex | copilot | all
npx skills add Malommmm/cotouch      # skills.sh 用户（优先调本地 cotouch，未装时回退 uvx cotouch）
copilot plugin install Malommmm/cotouch
```
</details>

### 平时怎么用？像以前一样对 AI 说话

| 你平时对 AI 说的话 | `cotouch` 在后台自动帮 AI 做了什么 |
| --- | --- |
| *“订单超时取消后优惠券没退，帮我找下代码在哪”* | 本地索引秒定位相关入口文件，减少 AI 盲目翻代码（少烧 78% Token） |
| *“把 `MallOrder.payChannel` 改成 `paymentMethod`”* | 改前先提醒关联的前端 `.vue`、MyBatis XML、定时任务与 MQ；改完自动查漏 |
| *“查一下项目里有哪些前后端 404 接口或字段对不上”* | 无需改代码，直接扫描全仓前后端接口与字段错位（`cotouch shape-check`） |
| **想手动触发？只记 1 个入口：`/cotouch`** *（或 `cotouch auto`）* | 有未提交改动 → 查漏改；干净工作区 → 存量体检；传文件/接口/表 → 查关联；传问题 → 找入口 |

---

## 为什么放心在公司项目里用？

<details>
<summary>展开查看底层机制（本地索引、权限边界、零误拦设计与五泳道交互图谱）</summary>

- **零依赖、零算力税、零仓库污染**：纯 Python 3.10+ 标准库实现，不装向量库、不调 Embedding、不发任何网络请求；索引落在单文件 `.git/cotouch.sqlite`（内置 FTS5 双语检索），不污染工作区 Git 状态。
- **最小权限边界（`root-only`）**：默认严格只读写当前项目目录，绝不自动越界扫描上级或隔壁目录；前后端分离双仓仅通过显式 `--peer` 授权关联，且兄弟仓严格只读。
- **绝不“狼来了”**：只有 100% 确定性的跨层断链才报 `HIGH` 阻断（80 笔真实开源提交回放 **`0.0%` 误拦**）；遇到静态规则看不穿的动态包装或自研请求工厂，通过 **`blindSpots`** 诚实点名 1–2 个文件交给宿主 AI 读源码，绝不瞎猜。
- **随项目自动长出专属护栏（v4.0 自进化引擎）**：后台从本仓 Git 历史经 CEGIS/ROSE 回放自动提炼零误报共改规则（`.cotouch/learned-rules.json`），用经验贝叶斯校准本仓 PPR 爆炸半径权重，并通过二部图 2-hop 1-WL + BH-FDR 统计检验揪出漏挂切面/权限/枚举分支的结构离群点——纯本地数学计算，0 大模型调用。
- **在线五泳道交互图谱**：点击预览 [`cotouch export`](https://malommmm.github.io/cotouch/) 离线生成的跨栈影响图谱（本地单文件 HTML，无外网 CDN）：

<p align="center">
  <a href="https://malommmm.github.io/cotouch/">
    <img src="assets/live-demo-preview.png" width="880" alt="cotouch 五泳道交互式跨栈爆炸半径图谱 — 点击在线体验"/>
  </a>
</p>
</details>

---

## 支持的技术栈与跨层暗道

| 层级 | 开箱即用的本地确定性穿透能力 | 成熟度 |
| --- | --- | :---: |
| **后端与数据层** | **Java/Kotlin Spring MVC & AOP**（含同类 `this.` 自调用绕过代理与 Jackson `@JsonFormat` 覆盖冲突检测） · **MyBatis / MyBatis-Plus `.xml` & `<include>`** · **JPA** · **Python FastAPI / Flask / Django (`ast`)** · **Go Gin / Echo / Fiber / Chi** · **SQL DDL 迁移** · 分离常规写表与 `@Scheduled` / `@Async` / `afterCommit` / MQ（RocketMQ `Topic:Tag`、RabbitMQ DLX、Kafka）旁路写手 | 生产级 *(Java)* / Beta *(Py & Go)* |
| **前端与跨端契约** | **Vue 2/3** · **React / Next.js / Nuxt** · **uni-app** · **TypeScript / Zod** · **Pinia / Zustand** Store 删成员阻断 · **Axios `baseURL` + `.env` + Vite → Nginx → Spring Cloud Gateway 3 跳路径重写** · **6 层嵌套 `VO ↔ TS/Vue` 字段、跨语言枚举门控、`Long` > `2^53-1` / Lombok `boolean isXxx` 线精度守卫、前端常量实参 ↔ XML `<if test>` 谓词对齐与前端 404 对称拦截** · **gRPC `.proto` 破坏性变更阻断** | 生产级 *(Vue/TS)* / Beta *(React & uni-app)* |

---

## 真实开源大仓实测硬数据（100% 脚本可复现）

| 评测基准（0 索引 Token · 纯本地标准库 · `143` 项跨平台单测全绿） | 实测结果 | 复现脚本 |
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
