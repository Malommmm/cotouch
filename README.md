<p align="center">
  <img src="assets/logo.svg" width="88" height="88" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>Stop cross-layer omissions the second your AI coding agent tries to hand off broken contracts.</b><br/>
  Pure Python 3.10+ stdlib (0 dependencies) &middot; 0 LLM tokens &middot; 100% offline full-stack blast-radius engine &amp; pre-handover contract gate
</p>

<p align="center">
  <b>English</b> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a> &nbsp;&middot;&nbsp;
  <a href="https://malommmm.github.io/cotouch/">Interactive 5-Lane Live Demo</a> &nbsp;&middot;&nbsp;
  <a href="docs/guide-zero-config.md">Zero-Config Guide</a> &nbsp;&middot;&nbsp;
  <a href="references/error-codes.md">Error Codes</a> &nbsp;&middot;&nbsp;
  <a href="benchmarks/README.md">Benchmarks</a>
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

## Why `cotouch`?

In real full-stack and microservice projects, AI agents break production right where **`javac` / `tsc` compile cleanly, yet static `import` chains naturally stop**:

- **❌ Without `cotouch`**: Your AI renames an `OmsOrder` field or edits order-cancellation status, single-repo typechecks pass, and it confidently declares *"Done!"* — while a `.vue` page in the frontend repo breaks with `undefined`, `OmsOrderMapper.xml` misses `<resultMap>`, and a nightly `@Scheduled` timeout job silently corrupts the database.
- **✅ With `cotouch`**: Before edits, it hands the AI a deterministic cross-layer map in `0.17s` (saving **78.4%** exploration tokens); right before handoff, the local gate blocks exact missing files:

```text
[HIGH]   FRONTEND_DTO_FIELD_UNSYNCED -> mall-admin-web:src/views/oms/order/orderDetail.vue
         Backend removed/renamed OmsOrder.payType, but frontend view still references it!
[HIGH]   ENTITY_FIELD_UNSYNCED       -> mall-mbg/.../OmsOrderMapper.xml (<resultMap> out of sync)
[MEDIUM] BYPASS_WRITER_UNTOUCHED     -> @Scheduled OrderTimeOutCancelTask & MQ CancelOrderReceiver
         also mutate table oms_order (add // cotouch-ack: OrderTimeOutCancelTask if intentional)
```

- **Zero dependencies, zero token tax, strict `root-only` boundary**: No vector DB, no embeddings, zero outbound network calls. Everything indexes into a single untracked `.git/cotouch.sqlite` file (built-in FTS5 bilingual search, `0` repo clutter) and strictly stays inside `--root` unless explicit `--peer` paths are configured.
- **Zero "cry-wolf" fatigue**: Only 100% deterministic contract breaks trigger `HIGH` blocks (**`0.0%` false blocks** across 80 replayed real merged commits). When static rules hit dynamic wrappers (`Result<?>`) or custom request factories, `cotouch` emits honest **`blindSpots`** naming the exact 1–2 files for your AI to read directly.

<p align="center">
  <a href="https://malommmm.github.io/cotouch/">
    <img src="assets/live-demo-preview.png" width="920" alt="cotouch interactive 5-lane cross-stack blast radius demo"/>
  </a>
</p>

---

## 30-Second Quickstart (Install Once → Activate Once → Memorize Zero Commands)

### 1. Install (once per machine)

```bash
uv tool install cotouch        # or: pip install cotouch
```

### 2. Activate in your repo (once per project, ~2s)

```bash
cd <your-project>
cotouch setup                  # Single repo / monorepo (wires silent FTS5 enrich + 5-line rules + bundled Skills + MCP + Git hooks)
# cotouch setup --peer ../mall-admin-web   # Separated frontend/backend repos: bind explicit peer path once into local hooks & MCP
# cotouch setup --strict                   # Optional: enable hard Stop / HOLD blocking hooks
```

A **4-line activation receipt** confirms indexed files, cross-stack bridges, and wired guardrails. Run `cotouch setup --uninstall` anytime to remove everything cleanly.

<details>
<summary>Using Cursor / Windsurf / Antigravity / Codex / Copilot or skills.sh? One-line targets</summary>

```bash
cotouch setup --target cursor        # Choices: cursor | windsurf | antigravity | trae | codex | copilot | all
npx skills add Malommmm/cotouch      # skills.sh (uses local cotouch first, falls back to uvx cotouch)
copilot plugin install Malommmm/cotouch
```
</details>

### 3. Daily workflow: talk to your AI normally

Once wired, `cotouch` acts like automotive ABS in the background — **no subcommands to memorize**:

| What you naturally ask your AI | What `cotouch` automatically runs behind the scenes |
| --- | --- |
| *"Coupons aren't refunded after order timeout — find the code."* | Queries local SQLite FTS5 + graph impact (`locate` / `pre-search` enrich), cutting 78% grep token waste |
| *"Rename `OmsOrder.payType` to `payChannel`."* | Surfaces `.vue` consumers, MyBatis XML, Spring AOP & cron/MQ bypass writers before edit (`brief`); verifies sync after edit (`check-diff`) |
| *"Check our codebase for broken 404 API calls or DTO drift."* | Traces Axios `baseURL` + 3-hop Vite/Nginx/Gateway rewrites without needing a `git diff` (`shape-check`) |
| **Want a manual trigger? Remember 1 word: `/cotouch`** *(or `cotouch auto`)* | Auto-routes: dirty tree → `check-diff`; clean tree → `shape-check`; file/route/table → `brief`; plain text → `locate` |

---

## Supported Stacks & Implicit Channels

| Layer | Out-of-the-Box Local Deterministic Coverage | Maturity |
| --- | --- | :---: |
| **Backend & Data** | **Java/Kotlin Spring MVC & AOP** &middot; **MyBatis / MyBatis-Plus `.xml` & `<include>`** &middot; **JPA** &middot; **Python FastAPI / Flask / Django (`ast`)** &middot; **Go Gin / Echo / Fiber / Chi** &middot; **SQL DDL migrations** &middot; Separates normal writers from `@Scheduled` / `@Async` / `afterCommit` / MQ (RocketMQ `Topic:Tag`, RabbitMQ DLX, Kafka) bypass writers | Production *(Java)* / Beta *(Py & Go)* |
| **Frontend & Contracts** | **Vue 2/3** &middot; **React / Next.js / Nuxt** &middot; **uni-app** &middot; **TypeScript / Zod** &middot; **Pinia / Zustand** deleted-member blocks &middot; **Axios `baseURL` + `.env` + Vite → Nginx → Spring Cloud Gateway 3-hop rewrites** &middot; **6-level nested `VO ↔ TS/Vue` shape, symmetric FE 404 & RBAC alignment** &middot; **gRPC `.proto` breaking-change blocks** | Production *(Vue/TS)* / Beta *(React & uni-app)* |

---

## Reproducible Benchmarks on Public Open-Source Repos

| Benchmark (`0` indexing tokens &middot; pure Python stdlib &middot; `76` cross-platform unit tests) | Measured Result | Repro Script |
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
