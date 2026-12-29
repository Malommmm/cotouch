<p align="center">
  <img src="assets/logo.svg" width="80" height="80" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>AI 说改完了、单语言编译也全绿，结果一测前端页面报错或 404 —— <code>cotouch</code> 在交卷前帮你拦住跨层漏改，并在读超大前端页面前先切出关键骨架。</b><br/>
  <b>100% 离线原生 Rust 单文件引擎</b> · 0 大模型调用 · 0 字节上传 · 默认严格 <code>root-only</code> 边界
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;&middot;&nbsp; <b>简体中文</b> &nbsp;&middot;&nbsp;
  <a href="docs/guide-zero-config.md">零配置指南</a> &nbsp;&middot;&nbsp;
  <a href="references/error-codes.md">错误码速查</a> &nbsp;&middot;&nbsp;
  <a href="benchmarks/README.md">基准数据</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="https://pypi.org/project/cotouch/"><img src="https://img.shields.io/pypi/v/cotouch?color=3776AB&logo=pypi&logoColor=white" alt="PyPI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"/></a>
  <img src="https://img.shields.io/badge/Engine-Rust%20v5.0.0-DEA584?logo=rust&logoColor=white" alt="Rust v5.0.0"/>
  <a href="https://skills.sh/malommmm/cotouch"><img src="https://img.shields.io/badge/skills.sh-Malommmm%2Fcotouch-0f172a" alt="Agent Skill on skills.sh"/></a>
</p>

---

## 10 秒先试一下（不碰你的任何文件）

<p align="center">
  <img src="assets/demo.gif" width="920" alt="cotouch 演示：数秒内完成切片与跨层漏改拦截"/>
</p>

```bash
pip install cotouch        # 通过 maturin 分发原生 Rust 二进制 wheel，运行时不依赖 Python
# 或: npx cotouch          # npm 启动器自动匹配 @cotouch/cli-{darwin,linux,win32}-{arm64,x64}

cotouch demo               # 在临时沙盒演示超大页面切片与 Tauri 跨层契约检查，结束自动清理
```

> **为什么编译器拦不住？** 单语言类型检查止步于单仓/单语言边界。`cotouch` 在本地直接用 AST 解析后端路由、SQL/XML/Prisma/Drizzle 模型、Tauri 命令、Store 与前端模板，织成单个 `.git/cotouch.sqlite` 图谱，在 AI 交卷前按住漏改。

---

## 接入项目（1 条命令，7 个核心子命令）

```bash
cd <你的项目目录>
cotouch setup                              # 自动接入 MCP、4 行常驻规则、Claude 钩子与 Git pre-commit
# cotouch setup --peer ../admin-web        # 前后端分离双仓：显式绑定隔壁仓库（否则严格 root-only）
# cotouch setup --uninstall                # 一键干净卸载所有写入配置与 .git/cotouch.sqlite
```

| 命令 | 作用 | 示例 |
| --- | --- | --- |
| **`cotouch setup`** | 接入 IDE MCP、4 行常驻规则、钩子与 Git `pre-commit` | `cotouch setup --peer ../web` |
| **`cotouch slice`** | 大页面骨架目录（`<=85` 行）+ 1–2 跳字段级耦合切片 | `cotouch slice src/Order.vue:coupon` |
| **`cotouch brief`** | 改前爆炸半径、同表旁路写手、受影响测试与最短路径 | `cotouch brief "POST /api/orders"` |
| **`cotouch status`** | 只读查看当前未提交改动清单（`[cotouch ledger]`） | `cotouch status` |
| **`cotouch check`** | 跨层契约校验（增量 diff、`--all`、`--base`、`--strict`） | `cotouch check --strict` |
| **`cotouch timeline`** | 人工确认的需求演化时间线与代码块 Git 历史 | `cotouch timeline list` |
| **`cotouch export`** | 100% 离线零 CDN 单文件 HTML 图谱与核对看板 | `cotouch export --checklist --out graph.html` |

*（另含零污染沙盒命令 `cotouch demo`，以及隐藏的集成/兼容入口 `mcp`、`hook`、`fingerprint`、`check-diff`、`shape-check`。）*

---

## 防压缩 MCP 护栏与安全边界

- **5 个精简 MCP 工具（`cotouch mcp`）**：`cotouch_slice`、`cotouch_brief`、`cotouch_status`、`cotouch_check`、`cotouch_timeline`。每次工具调用与 `SessionStart(compact)` / `Stop` 钩子都会附带 `[cotouch ledger]` 摘要，上下文压缩后仍牢记未解决的 `[!] HIGH` 断链与绑定需求。
- **100% 离线 & `root-only`**：原生 Rust 单二进制（集成 `tree-sitter`、`oxc`、`syn`、`sqlparser`、`quick-xml` 与内置 `rusqlite`）。零云端请求、零遥测，未传 `--peer` 时绝不越界扫描父目录。
- **零“狼来了”误拦红线**：仅 100% 确定性的跨层断链报 `HIGH`（触发 `--strict` 非零退出）；旁路与结构提醒保持 `MEDIUM`，核实无须改动可用 `// cotouch-ack: <Target>` 静默。
- **Docker MCP 镜像**：`docker build -t cotouch . && docker run --rm -i -v "$PWD:/workspace" cotouch`（`ENTRYPOINT ["cotouch", "mcp"]`，非 root 用户运行）。

<p align="center">
  <img src="assets/live-demo-preview.png" width="880" alt="cotouch 离线多泳道跨栈爆炸半径看板"/>
</p>

---

## 支持的技术栈（模块化 Rust AST 抽取器）

| 层级 | 开箱即用的本地确定性穿透能力 |
| --- | --- |
| **后端与数据层** | **Rust**（Axum + SQLx + Postgres 迁移 + OpenAPI + Tauri `#[tauri::command]` + `.proto`） · **Java / Kotlin**（Spring MVC & AOP、MyBatis / MyBatis-Plus `.xml` & `<include>`、JPA、SQL DDL） · **Python**（FastAPI、SQLAlchemy、Flask、Django） · **Go**（Gin/Echo/Fiber/Chi、GORM、gRPC `.proto`） · **TypeScript ORM**（Prisma、Drizzle、Zod、缓存键） |
| **前端与网关** | **Vue 2/3 SFC**（超大页面切片、Composition 与 Options API） · **Svelte 4/5 Runes** · **React / TSX & Next.js**（App/Pages Router & Server Actions） · **uni-app**（`pages.json`、`#ifdef`、`uni.request`） · **Pinia / Zustand** Store · **Nginx / Spring Cloud Gateway / Vite 代理**重写 |

---

## `v5.0.0` 实测基准数据（`benchmarks/results/*.json`）

| 评测基准（0 大模型 Token · 原生 Rust Release 二进制） | 实测结果 | 数据来源 |
| --- | --- | --- |
| **跨层漏改故障注入基准**（10 故障 + 6 干净对照） | **`10 / 10 (100%)`** 捕获 · **`0 / 6 (0.0%)`** 误报 · **F1 = `1.0000`** *（编译器 `0 / 10`）* | [`omission-benchmark.json`](benchmarks/results/omission-benchmark.json) |
| **真实开源提交历史回放**（`mall` + `RuoYi-Vue-Plus`，80 笔） | **`0 / 80 (0.0%)`** `--strict` HIGH 误拦 · **`3 / 80 (3.8%)`** MEDIUM 提醒提交 | [`real-repo-audit.json`](benchmarks/results/real-repo-audit.json) |
| **多栈扩展历史回放**（+ `realworld-axum-sqlx`，共 93 笔） | **`0 / 93 (0.0%)`** `--strict` HIGH 误拦 · **`3 / 93 (3.2%)`** MEDIUM 提醒提交 | [`v5-multistack-gate.json`](benchmarks/results/v5-multistack-gate.json) |
| **真实开源仓对抗套件**（`mall` + `RuoYi-Vue-Plus`） | **`6 / 6`** 故障捕获 · **`0 / 7`** 误报（**`13 / 13`** 全通过） | [`real-repo-audit.json`](benchmarks/results/real-repo-audit.json) |
| **超大 Vue 页面切片压缩**（3,200 行 SFC → 15 行耦合区） | **`99.53%`** 行数压缩 · 热 CLI 中位数 **`56.09ms`**（p95 `67.93ms`） | [`v5-multistack-gate.json`](benchmarks/results/v5-multistack-gate.json) |
| **大型单仓全量校验速度**（`ruoyi-vue-pro`，8,653 文件 / 21.2 万边） | **`4.43s`** `--all` 全量校验（`JeecgBoot` 2,869 文件仅 `0.85s`） | [`v5-multistack-gate.json`](benchmarks/results/v5-multistack-gate.json) |

---

## 文档与开源许可

- **零配置指南**：[`docs/guide-zero-config.md`](docs/guide-zero-config.md) · **错误码速查**：[`references/error-codes.md`](references/error-codes.md) · **基准说明**：[`benchmarks/README.md`](benchmarks/README.md)
- **安全与贡献**：[`SECURITY.md`](SECURITY.md) · [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`CHANGELOG.md`](CHANGELOG.md)
- **开源许可**：基于 **[MIT License](LICENSE)** 发布。
