<p align="center">
  <img src="assets/logo.svg" width="80" height="80" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>Your AI says "Done!" and the build is green — until the frontend page renders <code>undefined</code>. <code>cotouch</code> catches those cross-layer omissions before handoff.</b><br/>
  <b>Your code never leaves your machine</b> &middot; 100% offline local run &middot; 0 LLM calls &middot; 0 bytes uploaded &middot; 0 third-party dependencies
</p>

<p align="center">
  <b>English</b> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a> &nbsp;&middot;&nbsp;
  <a href="https://malommmm.github.io/cotouch/">Live Graph Demo</a> &nbsp;&middot;&nbsp;
  <a href="docs/guide-zero-config.md">Zero-Config Guide</a> &nbsp;&middot;&nbsp;
  <a href="references/error-codes.md">Error Codes</a> &nbsp;&middot;&nbsp;
  <a href="benchmarks/README.md">Benchmarks</a>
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

## Try It in 10 Seconds (Touches None of Your Files)

<p align="center">
  <img src="assets/demo-en.gif" width="920" alt="cotouch demo catching a backend-only AI edit that leaves a Vue page broken"/>
</p>

```bash
pip install cotouch        # or: uv tool install cotouch
cotouch demo               # runs a real cross-layer check in a temp project, then cleans up (use --keep to inspect it)
```

> **Why compilers miss it:** Your AI renames a Java entity field and updates XML — `javac` and `tsc` both pass, yet a Vue view, MyBatis mapper, or scheduled job breaks at runtime. `cotouch` maps those cross-layer links locally and blocks missing files right before handoff.

---

## Use It in Your Own Repo (2 Steps, Zero Commands to Memorize)

### 1. Install (once per machine)

```bash
pip install cotouch        # or: uv tool install cotouch
```

### 2. Activate in your repo (once per project, ~2s)

```bash
cd <your-project>
cotouch setup                              # Single repo / monorepo: wires AI rules, hooks & Git checks
# cotouch setup --peer ../mall-admin-web   # Separated frontend/backend repos: bind explicit peer repo once
# cotouch setup --strict                   # Optional: hard-stop AI handoff on deterministic contract breaks
```

After setup, **just talk to your editor's AI normally** (Cursor, Trae, Claude Code, Copilot, Windsurf, Codex, Antigravity) — no commands to remember. Run `cotouch setup --uninstall` anytime to remove everything cleanly.

<details>
<summary>Target a specific IDE (Cursor / Trae / Windsurf / Antigravity / Codex / Copilot) or skills.sh</summary>

```bash
cotouch setup --target cursor        # Choices: cursor | trae | windsurf | antigravity | codex | copilot | all
npx skills add Malommmm/cotouch      # skills.sh (uses local cotouch first, falls back to uvx cotouch)
copilot plugin install Malommmm/cotouch
```
</details>

### Daily workflow: talk to your AI normally

| What you naturally ask your AI | What `cotouch` runs automatically behind the scenes |
| --- | --- |
| *"Coupons aren't refunded after order timeout — find the code."* | Local index locates entry files immediately, cutting 78% grep token waste |
| *"Rename `MallOrder.payChannel` to `paymentMethod`."* | Warns about coupled Vue pages, MyBatis XML, cron jobs & MQ before editing; checks for omissions after |
| *"Scan our codebase for broken 404 endpoints or field drift."* | Whole-repo contract audit without needing a `git diff` (`cotouch shape-check`) |
| **Want a manual trigger? Remember 1 shortcut: `/cotouch`** *(or `cotouch auto`)* | Dirty tree → omission check; clean tree → whole-repo audit; file/route/table → impact; plain text → locate |

---

## Why Teams Trust It on Private Codebases

<details>
<summary>Under the hood (local index, root-only scope, zero false blocks & interactive 5-lane graph)</summary>

- **Zero dependencies, zero token tax, zero repo clutter**: Pure Python 3.10+ stdlib — no vector DB, no embeddings, no outbound requests. Everything indexes into a single untracked `.git/cotouch.sqlite` file (with built-in FTS5 bilingual search).
- **Strict `root-only` boundary**: Bare calls stay strictly inside `--root` and never scan parent or sibling folders unless you pass explicit `--peer` paths (which stay strictly read-only).
- **Zero "cry-wolf" fatigue**: Only 100% deterministic contract breaks trigger `HIGH` blocks (**`0.0%` false blocks** across 80 replayed real merged commits). When static rules hit dynamic wrappers (`Result<?>`) or custom request factories, `cotouch` emits honest **`blindSpots`** naming 1–2 exact files for your AI to inspect.
- **Self-evolving per-repo guardrails (v4.0)**: Passively learns your repo's hidden co-change contracts from Git history via CEGIS/ROSE replay (`.cotouch/learned-rules.json`), calibrates Personalized PageRank edge weights via Empirical Bayes, and spots 2-hop 1-WL structural outliers (missing AOP write guards, permissions, or enum branches with BH-FDR control) — 100% local math, 0 LLM calls.
- **Interactive 5-lane blast-radius graph**: Preview the offline HTML explorer generated by [`cotouch export`](https://malommmm.github.io/cotouch/) (single local HTML file, zero external CDN):

<p align="center">
  <a href="https://malommmm.github.io/cotouch/">
    <img src="assets/live-demo-preview.png" width="880" alt="cotouch interactive 5-lane cross-stack blast radius demo"/>
  </a>
</p>
</details>

---

## Supported Stacks & Implicit Channels

| Layer | Out-of-the-Box Local Deterministic Coverage | Maturity |
| --- | --- | :---: |
| **Backend & Data** | **Java/Kotlin Spring MVC & AOP** (incl. same-class `this.` proxy bypass & Jackson `@JsonFormat` codec conflicts) &middot; **MyBatis / MyBatis-Plus `.xml` & `<include>`** &middot; **JPA** &middot; **Python FastAPI / Flask / Django (`ast`)** &middot; **Go Gin / Echo / Fiber / Chi** &middot; **SQL DDL migrations** &middot; Separates normal writers from `@Scheduled` / `@Async` / `afterCommit` / MQ (RocketMQ `Topic:Tag`, RabbitMQ DLX, Kafka) bypass writers | Production *(Java)* / Beta *(Py & Go)* |
| **Frontend & Contracts** | **Vue 2/3** &middot; **React / Next.js / Nuxt** &middot; **uni-app** &middot; **TypeScript / Zod** &middot; **Pinia / Zustand** deleted-member blocks &middot; **Axios `baseURL` + `.env` + Vite → Nginx → Spring Cloud Gateway 3-hop rewrites** &middot; **6-level nested `VO ↔ TS/Vue` shape, cross-lang Enum gates, `Long` > `2^53-1` / Lombok `boolean isXxx` wire guards, FE arg ↔ XML `<if test>` predicate alignment & symmetric FE 404** &middot; **gRPC `.proto` breaking-change blocks** | Production *(Vue/TS)* / Beta *(React & uni-app)* |

---

## Reproducible Benchmarks on Public Open-Source Repos

| Benchmark (`0` indexing tokens &middot; pure Python stdlib &middot; `143` cross-platform unit tests) | Measured Result | Repro Script |
| --- | --- | --- |
| **80 Consecutive Merged Commits Replay** (`macrozheng/mall` + `RuoYi-Vue-Plus`) | **`0 / 80 (0.0%)`** `--strict` false blocks (comments/logs/read-only edits auto-canceled) | [`run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py) |
| **Cross-Layer Omission Fault Suite** (10 real contract breaks + 6 clean controls) | **`10 / 10 (100%)`** caught &middot; **`0 / 6 (0.0%)`** false alarms (single-language compilers catch `0/10`) | [`run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py) |
| **Pre-Edit Exploration Token Savings** (8 tasks across single & separated dual repos) | **`78.4%` fewer context tokens** &middot; recall jumps from `63.6%` (Grep baseline) to **`100.0%`** | [`run_token_savings_benchmark.py`](benchmarks/run_token_savings_benchmark.py) |
| **Enterprise Scale Speed** (`ruoyi-vue-pro` + separated Vue 3 Admin UI, 13,619 files) | **`0.76s`** warm scan bridging `3,155` cross-repo HTTP edges & `3,410` DTO contract edges | [`run_dual_repo_benchmark.py`](benchmarks/run_dual_repo_benchmark.py) |

> Full per-repository metrics across 7 OSS codebases (including untouched blind holdout `elunez/eladmin`, `JeecgBoot`, `Netflix/dispatch`) and ecosystem positioning alongside Serena / GitNexus / codebase-memory-mcp / Graphify live in **[`benchmarks/README.md`](benchmarks/README.md)**.

---

## Documentation & License

- **Zero-Config User Guide (95% Default)**: [`docs/guide-zero-config.md`](docs/guide-zero-config.md) (explicit `--peer` dual-repo setup, microservice `mesh`, GitLab CI MR gate, `// cotouch-ack`, HTML graph export & FAQ)
- **Error Codes & `blindSpots` Reference**: [`references/error-codes.md`](references/error-codes.md) (`HIGH` / `MEDIUM` remediation guide)
- **Level-1/2 Core-Domain Contract Vault (5% Optional)**: [`docs/governance-vault.md`](docs/governance-vault.md) (`docs/cotouch/` living contracts, TLA+ concurrency invariants & zero-process JUnit/Pytest/Vitest CI gates)
- **Security, Acknowledgements & License**: 100% offline local execution; explicit peer repos stay strictly read-only ([`SECURITY.md`](SECURITY.md) &middot; [`CONTRIBUTING.md`](CONTRIBUTING.md)). Acknowledgements to [Graphify](https://github.com/Graphify-Labs/graphify), [TLA+](https://github.com/tlaplus/tlaplus), [ECC](https://github.com/affaan-m/ECC), and [LINUX DO](https://linux.do). Released under the **[MIT License](LICENSE)**.
