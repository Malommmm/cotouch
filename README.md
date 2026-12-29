<p align="center">
  <img src="assets/logo.svg" width="80" height="80" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>Your AI says "Done!" and the build is green — until the frontend breaks on a renamed field or 404 route. <code>cotouch</code> catches cross-layer omissions before handoff and slices giant UI pages before they blow your context window.</b><br/>
  <b>100% offline native Rust binary</b> &middot; 0 LLM calls &middot; 0 bytes uploaded &middot; <code>root-only</code> default scope
</p>

<p align="center">
  <b>English</b> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a> &nbsp;&middot;&nbsp;
  <a href="docs/guide-zero-config.md">Zero-Config Guide</a> &nbsp;&middot;&nbsp;
  <a href="references/error-codes.md">Error Codes</a> &nbsp;&middot;&nbsp;
  <a href="benchmarks/README.md">Benchmarks</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="https://pypi.org/project/cotouch/"><img src="https://img.shields.io/pypi/v/cotouch?color=3776AB&logo=pypi&logoColor=white" alt="PyPI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"/></a>
  <img src="https://img.shields.io/badge/Engine-Rust%20v5.0.0-DEA584?logo=rust&logoColor=white" alt="Rust v5.0.0"/>
  <a href="https://skills.sh/malommmm/cotouch"><img src="https://img.shields.io/badge/skills.sh-Malommmm%2Fcotouch-0f172a" alt="Agent Skill on skills.sh"/></a>
</p>

---

## Try It in 10 Seconds (Zero Files Touched)

<p align="center">
  <img src="assets/demo-en.gif" width="920" alt="cotouch catching a cross-layer mismatch in seconds"/>
</p>

```bash
pip install cotouch        # native Rust wheel via maturin (no Python runtime needed at execution)
# or: npx cotouch          # npm launcher resolving @cotouch/cli-{darwin,linux,win32}-{arm64,x64}

cotouch demo               # runs giant-page slicing + Tauri contract check in a temp sandbox, then cleans up
```

> **Why compilers miss it:** Single-language type checkers stop at repo or language boundaries. `cotouch` parses ASTs locally across backend routes, SQL/XML/Prisma/Drizzle schemas, Tauri commands, stores, and UI templates into one `.git/cotouch.sqlite` graph — catching missing cross-layer edits before handoff.

---

## Setup in Your Repo (1 Command, 7 Core Commands)

```bash
cd <your-project>
cotouch setup                              # configures MCP, 4-line always_on rule, Claude hooks & Git pre-commit
# cotouch setup --peer ../admin-web        # bind an explicit sibling repo (strictly root-only otherwise)
# cotouch setup --uninstall                # cleanly remove all cotouch integrations and .git/cotouch.sqlite
```

| Command | Purpose | Example |
| --- | --- | --- |
| **`cotouch setup`** | Wire IDE MCP, 4-line rule, hooks & Git `pre-commit` | `cotouch setup --peer ../web` |
| **`cotouch slice`** | Full-Page Skeleton TOC (`<=85` lines) + 1–2 hop coupled regions | `cotouch slice src/Order.vue:coupon` |
| **`cotouch brief`** | Pre-edit blast radius, writers, tests & shortest path trace | `cotouch brief "POST /api/orders"` |
| **`cotouch status`** | Read-only uncommitted diff checklist (`[cotouch ledger]`) | `cotouch status` |
| **`cotouch check`** | Cross-layer contract check (diff, `--all`, `--base`, `--strict`) | `cotouch check --strict` |
| **`cotouch timeline`** | Human-confirmed requirement evolution & region Git history | `cotouch timeline list` |
| **`cotouch export`** | 100% offline zero-CDN HTML CPG & checklist dashboard | `cotouch export --checklist --out graph.html` |

*(Plus `cotouch demo` for a zero-pollution sandbox walkthrough; `mcp`, `hook`, `fingerprint`, `check-diff`, and `shape-check` remain available as hidden integration/compatibility entry points.)*

---

## Compaction-Immune MCP & Security Boundaries

- **5 focused MCP tools (`cotouch mcp`)**: `cotouch_slice`, `cotouch_brief`, `cotouch_status`, `cotouch_check`, and `cotouch_timeline`. Every tool call and `SessionStart(compact)` / `Stop` hook appends `[cotouch ledger]` so unresolved `[!] HIGH` breaks and linked requirement rules survive context compaction.
- **100% offline & `root-only`**: Native Rust binary built with `tree-sitter`, `oxc`, `syn`, `sqlparser`, `quick-xml`, and bundled SQLite (`rusqlite`). Zero cloud APIs, zero telemetry, zero traversal outside `--root` without explicit `--peer` authorization.
- **0.0% `--strict` false-block policy**: Only deterministic contract breaks are `HIGH` (blocking `--strict`). Implicit channels and structural outliers stay `MEDIUM` and can be silenced with `// cotouch-ack: <Target>`.
- **Docker MCP option**: `docker build -t cotouch . && docker run --rm -i -v "$PWD:/workspace" cotouch` (`ENTRYPOINT ["cotouch", "mcp"]`, non-root `cotouch` user).

<p align="center">
  <img src="assets/live-demo-preview.png" width="880" alt="cotouch offline multi-lane cross-stack blast radius dashboard"/>
</p>

---

## Supported Stacks (Modular Rust AST Extractors)

| Layer | Local Deterministic Coverage |
| --- | --- |
| **Backend & Data** | **Rust** (Axum + SQLx + Postgres migrations + OpenAPI + Tauri `#[tauri::command]` + `.proto`) &middot; **Java / Kotlin** (Spring MVC & AOP, MyBatis / MyBatis-Plus `.xml` & `<include>`, JPA, SQL DDL) &middot; **Python** (FastAPI, SQLAlchemy, Flask, Django) &middot; **Go** (Gin/Echo/Fiber/Chi, GORM, gRPC `.proto`) &middot; **TypeScript ORM** (Prisma, Drizzle, Zod, cache keys) |
| **Frontend & Gateway** | **Vue 2/3 SFC** (giant-page slicer, Composition & Options API) &middot; **Svelte 4/5 Runes** &middot; **React / TSX & Next.js** (App/Pages Router & Server Actions) &middot; **uni-app** (`pages.json`, `#ifdef`, `uni.request`) &middot; **Pinia / Zustand** stores &middot; **Nginx / Spring Cloud Gateway / Vite proxy** rewrites |

---

## Measured `v5.0.0` Benchmarks (`benchmarks/results/*.json`)

| Benchmark (`0` LLM tokens &middot; native Rust release binary) | Measured Result | Source |
| --- | --- | --- |
| **Cross-Layer Omission Fault Suite** (10 faults + 6 clean controls) | **`10 / 10 (100%)`** caught &middot; **`0 / 6 (0.0%)`** false alarms &middot; **F1 = `1.0000`** *(compilers: `0 / 10`)* | [`omission-benchmark.json`](benchmarks/results/omission-benchmark.json) |
| **Real-Repo Historical Replay** (`mall` + `RuoYi-Vue-Plus`, 80 commits) | **`0 / 80 (0.0%)`** `--strict` HIGH false blocks &middot; **`3 / 80 (3.8%)`** MEDIUM reminder commits | [`real-repo-audit.json`](benchmarks/results/real-repo-audit.json) |
| **Extended Multi-Stack Replay** (+ `realworld-axum-sqlx`, 93 commits) | **`0 / 93 (0.0%)`** `--strict` HIGH false blocks &middot; **`3 / 93 (3.2%)`** MEDIUM reminder commits | [`v5-multistack-gate.json`](benchmarks/results/v5-multistack-gate.json) |
| **Real-Repo Adversarial Suite** (`mall` + `RuoYi-Vue-Plus`) | **`6 / 6`** faults caught &middot; **`0 / 7`** false alarms (**`13 / 13`** passed) | [`real-repo-audit.json`](benchmarks/results/real-repo-audit.json) |
| **Giant-Page Vue Slicer** (3,200-line SFC → 15 coupled lines) | **`99.53%`** line compression &middot; **`56.09ms`** warm CLI median (`67.93ms` p95) | [`v5-multistack-gate.json`](benchmarks/results/v5-multistack-gate.json) |
| **Large Monorepo Check Speed** (`ruoyi-vue-pro`, 8,653 files / 212k edges) | **`4.43s`** full `--all` check (`0.85s` on `JeecgBoot`, 2,869 files) | [`v5-multistack-gate.json`](benchmarks/results/v5-multistack-gate.json) |

---

## Docs & License

- **Zero-Config Guide**: [`docs/guide-zero-config.md`](docs/guide-zero-config.md) &middot; **Error Codes**: [`references/error-codes.md`](references/error-codes.md) &middot; **Benchmarks**: [`benchmarks/README.md`](benchmarks/README.md)
- **Security & Contributing**: [`SECURITY.md`](SECURITY.md) &middot; [`CONTRIBUTING.md`](CONTRIBUTING.md) &middot; [`CHANGELOG.md`](CHANGELOG.md)
- **License**: Released under the **[MIT License](LICENSE)**.
