<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="deep-graph logo"/>
</p>

<h1 align="center">deep-graph</h1>

<p align="center">
  <b>Stop "fix one place, forget three" regressions when AI edits multi-layer codebases.</b>
  <br/>
  Find every table &amp; store writer (including scheduled jobs, raw SQL &amp; route-guard bypasses), trace cross-layer field renames, catch contract-vs-code drift, and enforce alignment in &lt;1s native CI—with zero dependencies.
</p>

<p align="center">
  <a href="README.md"><b>English</b></a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/deep-graph/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/deep-graph/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License: Apache-2.0"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
</p>

---

AI coding agents are fast at editing the file you point them to—and notoriously prone to missing the **coupled touchpoints** that don't show up in a simple `grep`: a Pinia/Zustand store mutated silently inside a route guard, a `ReqVO`/Zod/TS field rename across frontend and backend layers, a second MyBatis XML or Drizzle/Prisma query touching the same table, an async recovery job bypassing a locked state column, or code that silently drifted from confirmed product decisions.

`deep-graph` gives coding agents the cross-layer context that call graphs and `grep` miss:
1. **Table & Store Write-Channel Audit (`query --writers`)** — separates normal service/component writers from **bypass channels** (`@Scheduled` jobs, `JdbcTemplate` / raw SQL sinks, admin recovery endpoints, and frontend route guards / HTTP interceptors) without getting fooled by SQL words inside log strings.
2. **One-Page Pre-Edit Briefing (`brief`)** — works in seconds on **any bare repository** (zero setup files written): lists coupled touchpoints, shared table/store writers, cross-layer `DB ↔ Entity ↔ DTO/Zod ↔ Frontend` field mappings, and risk triggers.
3. **Contract vs. Code Drift Tracking (`docs/deep-graph/*.md`)** — optional Obsidian-compatible Markdown nodes that keep confirmed product rules separate from current code reality, flagging `[CONTRACT_DRIFT]` and unresolved `[AMBIGUOUS:AMB-xxx]` questions instead of letting agents guess.
4. **&lt;1s PR-Safe Native CI Gates** — zero-process **JUnit 5**, **Pytest**, and **Node/Vitest** checks (`"structural"` mode locks only contract surfaces so parallel team PRs don't conflict; optional `@tla-spec` anchors guard TLA+ concurrency invariants).

<p align="center">
  <img src="assets/graph-preview.svg" width="900" alt="deep-graph interactive explorer, normal vs bypass write channels, two-axis business rules, and Blast-Radius Radar"/>
</p>

---

## Quickstart (2 Steps — It's Just a Skill)

No `pip install`, no database, no API keys, and **no CLI flags to memorize**—only Python 3.10+ (stdlib) and `git`.

### 1. Add the `deep-graph` Skill to your AI coding agent

Pick the tool you use:

```bash
# Claude Code
git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/deep-graph

# Codex / Cursor / Universal .agents
git clone https://github.com/Malommmm/deep-graph.git ~/.agents/skills/deep-graph

# Google Antigravity
git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/deep-graph

# Gemini CLI
gemini extensions install https://github.com/Malommmm/deep-graph.git
```

### 2. Talk to your agent in plain language

Once installed, your agent automatically runs the underlying engine whenever you ask:

| What you want | What to say to your agent |
| --- | --- |
| **Day-1 zero-config blast radius** *(no setup files written)* | *"Use `deep-graph` to check what tables, async jobs, stores, or frontend pages are coupled to `OrderService` before editing."* |
| **Interactive visual map** | *"Use `deep-graph` to export an interactive `graph.html` for this repo."* |
| **Bootstrap a persistent project graph & CI gate** | *"Run `deep-graph` on this project—check if a graph is worth building, draft the nodes, and set up a PR-safe watermark gate."* |

> **Built-in `doctor` guard**: Your agent won't force heavy docs onto small apps. On `<5k LOC` repos it stays in **Zero-Doc Mode**; on medium apps (`5k–25k LOC`) it recommends **Lite Mode** (`6–15` core nodes); on large/multi-repo systems (`25k+ LOC`) it scaffolds **Full Mode** (`docs/deep-graph/` + native JUnit / Vitest / Pytest watermark gate, with PR-safe `"structural"` mode for teams).

<details>
<summary><b>Optional: Standalone CLI &amp; 10-Second Local Demo (what the Skill runs under the hood)</b></summary>

<br/>

You can also install `deep-graph` as a global CLI (`uv tool install git+https://github.com/Malommmm/deep-graph.git`) or run it directly from a clone against the bundled [`examples/demo-shop/`](examples/demo-shop/) showcase:

```bash
# One-shot Markdown guardrail brief (touchpoints + normal/bypass writers + rules + radar)
python scripts/deep_graph_cli.py brief  --root examples/demo-shop OrderService

# Query table/store write channels, cross-layer field lineage, or structured rules
python scripts/deep_graph_cli.py query  --root examples/demo-shop --writers orders
python scripts/deep_graph_cli.py query  --root examples/demo-shop --field orders.total_cents

# Enforce 100% denominator coverage & zero dead anchors in CI, or vendor into a repo
python scripts/deep_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/deep_graph_cli.py vendor --dest <your-repo>/scripts/deep_graph_engine

# Optional: run as a thin 3-tool stdio MCP server (brief, writers, verify)
python scripts/deep_graph_cli.py mcp --root /path/to/your-project
```

What `docs/deep-graph/` looks like when a project adopts **Lite** or **Full** mode:

```text
docs/deep-graph/
├── README.md                      # Entry index (100% of nodes reachable via [[wikilinks]])
├── _meta/
│   ├── project-profile.json       # Stack preset, coverage rules, watermarkMode & radar items
│   ├── graph-state.json           # Pinned watermark, per-node acks & gateHistory
│   └── graph.html                 # Zero-CDN standalone interactive explorer (gitignored)
├── capabilities/                  # Module boundaries, routes, views & stores
├── flows/                         # End-to-end flows + heterogeneous delta matrices
├── lineage/                       # Cross-module field/state rules + Blast-Radius Radar
├── infra/                         # Cross-cutting locks, permissions, exports & jobs
└── ledgers/                       # Tracked [AMBIGUOUS:AMB-xxx] & [CONTRACT_DRIFT] ledger
```

</details>

---

## Supported Project Types

`deep-graph` auto-detects your architecture (`preset: "auto"`) and adapts its lineage graph, Blast-Radius Radar, and native CI gate to **4 project shapes**:

| Project Type | Supported Stacks (`auto` Preset) | What `deep-graph` Catches for You |
| --- | --- | --- |
| **Pure Frontend SPAs** | **Vue 3 / React / Vite**<br/>*(Vue Router, React Router, Pinia, Zustand, Redux Toolkit, Axios/Fetch, TypeScript)* | Page route → view rendering lineage, **normal component writers vs. route-guard / HTTP-interceptor store mutators** (`query --writers useCartStore`), form/DTO TS field lineage, external API consumption map, 8-item Frontend Radar & zero-dependency Node/Vitest gate. |
| **Full-Stack Web Apps** | **Next.js (App &amp; Pages Router) / Nuxt**<br/>*(Route Handlers, `server/api`, Prisma, Drizzle, Zod, Zustand/Pinia)* | End-to-end single-repo lineage from `page.tsx / pages/*.vue → client fetch → app/api route.ts → Prisma/Drizzle READS/WRITES_TABLE → Zod/TS schemas`. |
| **Backend Services &amp; APIs** | **Java / Kotlin** *(Spring MVC + MyBatis / JPA)* · **Python** *(FastAPI / Flask / Django via stdlib `ast`)* · **Node.js** *(NestJS / Express / Hono)* · **Go** *(Gin / Chi / `net/http`)* | Route &amp; controller topology, statement-level `READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE` separation, scheduled-job &amp; admin-bypass table writers (bridged to TLA+ invariants), and `DB column ↔ Entity ↔ Convert ↔ DTO` field lineage. |
| **Monorepos &amp; Multi-Repo Systems** | **Same-repo Monorepos** *(`apps/web` + `apps/api`, `packages/*`)* &amp; **Split Repos** *(backend + read-only `-web` / `-admin` sibling repos)* | Cross-package `@/` alias resolution, gateway-prefix stripping to stitch frontend `CALLS_HTTP` directly onto backend endpoints and DB tables, and PR-safe `"structural"` watermarks so parallel team branches don't conflict. |

> **When NOT to use it**: Pure algorithm scripts, tiny stateless CLI utilities, or non-code office folders (standalone financial Excel accounting, HR policies, or PMO schedules).

---

## Reproducible Multi-Repo Benchmark ([`benchmarks/README.md`](benchmarks/README.md))

Instead of unverifiable numbers on private code, [`benchmarks/run_oss_benchmark.py`](benchmarks/run_oss_benchmark.py) evaluates **100% Zero-Doc Mode** (`0` hand-written Markdown files) across **3 public enterprise repositories**—including **2 untouched blind holdout repos** (`macrozheng/mall` and `dromara/RuoYi-Vue-Plus`, run with `0` lines of engine logic modified) and head-to-head against the 50k-star [`codebase-memory-mcp` (`v0.12.1`)](https://github.com/DeusData/codebase-memory-mcp) Tree-sitter graph engine.

All ranked predictors are **symmetrically truncated to `ordered[:k]` (`<= k` files on both sides)**, with baselines ranked by Adamic-Adar multi-path connectivity (not alphabetical):

| Repository *(Pinned Commit)* | Predictor *(symmetric cap `<= k`)* | `k = 10` *(Recall / F1)* | `k = 20` *(Recall / F1)* | `k = 38` *(Recall / F1)* | `k = 71` *(Recall / F1)* | `MapperXML` (`@38`) |
| --- | --- | :---: | :---: | :---: | :---: | :---: |
| **[`macrozheng/mall`](https://github.com/macrozheng/mall)**<br/>*(Blind Holdout · 625 files · 104 XMLs · `0.04s` warm)* | `untyped_import_2hop` *(connectivity)*<br/>`codebase-memory-mcp 0.12.1`<br/>**`deep-graph` (Zero-Doc)** | 34.56% / 0.2865<br/>30.75% / 0.2374<br/>**41.52% / 0.3513** | 41.18% / 0.2686<br/>40.90% / 0.2057<br/>**48.72% / 0.3205** | 46.58% / 0.2543<br/>49.62% / 0.1628<br/>**55.53% / 0.3080** | 49.69% / 0.2487<br/>**58.34%** / 0.1241<br/>57.44% / **0.3041** | 0.00%<br/>0.29%<br/>**55.71%** |
| **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro)**<br/>*(Primary · 7,331 files · 443 tables · `1.31s` warm)* | `untyped_import_2hop` *(connectivity)*<br/>`codebase-memory-mcp 0.12.1`<br/>**`deep-graph` (Zero-Doc)** | 24.90% / 0.2295<br/>21.10% / 0.1910<br/>**26.69% / 0.2468** | 35.33% / 0.2248<br/>29.58% / 0.1805<br/>**36.18% / 0.2393** | **45.44%** / 0.1990<br/>37.93% / 0.1487<br/>44.29% / **0.2217** | **52.37%** / 0.1620<br/>48.36% / 0.1154<br/>48.43% / **0.2183** | 0.00%<br/>0.00%<br/>**40.32%** |
| **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus)**<br/>*(Blind Holdout · 731 files · `0.11s` warm)* | `untyped_import_2hop` *(connectivity)*<br/>`codebase-memory-mcp 0.12.1`<br/>**`deep-graph` (Zero-Doc)** | **31.59%** / 0.2380<br/>30.54% / 0.2155<br/>30.91% / **0.2521** | **43.55%** / 0.2362<br/>40.68% / 0.1901<br/>39.27% / **0.2431** | **54.74%** / 0.2216<br/>53.39% / 0.1645<br/>45.88% / **0.2357** | **63.61%** / 0.1987<br/>62.66% / 0.1455<br/>49.73% / **0.2355** | — |

- **Highest `F1@k` across all 3 repositories and all 4 budgets (`k = 10, 20, 38, 71`)**: Uncapped 2-hop `codebase-memory-mcp` dumps a median of **`3,500` files** on `ruoyi-vue-pro` (`F1 = 0.0138`) and **`344` files** on `mall` (`F1 = 0.0671`), while `exact_grep_rg` achieves only `13.19%`–`16.83%` recall.
- **Unique table write-channel & bypass discovery (`0` edges in `codebase-memory-mcp`)**: `codebase-memory-mcp 0.12.1` extracts **`0` edges** between Java/XML code and database `Table` nodes. With zero config, `deep-graph query --writers` finds `@Scheduled` `OrderTimeOutCancelTask` & admin `OmsOrderServiceImpl` on `oms_order` in `mall`, plus `PayOrderExpireJob` / `PayOrderSyncJob` and `TradeOrderAutoCancelJob` on `ruoyi-vue-pro`.
- **Reproduce in one command**: see [`benchmarks/README.md`](benchmarks/README.md) and raw JSON reports in [`benchmarks/results/`](benchmarks/results/ruoyi-vue-pro.json).

---

## Honest Capability Matrix

| Stack / Layer | Precision | What is Extracted |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **Structural (`EXTRACTED`)** | Balanced-delimiter annotation parser (`@RequestMapping` arrays, method attributes, comment stripping; excludes `@ControllerAdvice`), package/import-disambiguated full-type graph (`Controller`, `Service`, `Component/Rule/Guard`, `ReqVO/RespVO/DTO`, `DO/Entity`, `Convert`, `Enum`, `Mapper`, `Job`), `@TableName` / `@TableField` bindings, direct ORM write calls, and sink-scoped raw SQL (`JdbcTemplate` text blocks, `EntityManager.createNativeQuery`, `@Select/@Update/@Insert/@Delete/@Query`). |
| **MyBatis Mapper XML & SQL DDL** | **Structural (`EXTRACTED`)** | Natural-version-ordered DDL replay (`CREATE`, `ALTER ADD/DROP/RENAME COLUMN`, `DROP TABLE/VIEW`), `<resultMap>` column-property bindings, `<include refid>` resolution, and statement-level **`READS_TABLE` vs `WRITES_TABLE` vs `LOCKS_TABLE`** separation. |
| **Python (`ast` Stdlib: FastAPI / Flask / Django)** | **Structural (`EXTRACTED`)** | Python stdlib `ast` parsing for `APIRouter`/`Blueprint`/Django routes, SQLAlchemy/SQLModel/Django ORM models (`Column` overrides & `Meta.db_table`), Pydantic/dataclass/TypedDict fields, function-level symbol call slicing, relative module imports, and AST-level ORM & `execute(text(...))` `READS_TABLE` vs `WRITES_TABLE` calls. |
| **Frontend, Next.js/Nuxt, Monorepo & TS ORMs** | **Structural + Heuristic (`EXTRACTED` / `INFERRED`)** | Vue Router (nested `children` balanced-brace walker), React Router `<Route>`, Next.js App/Pages Router (`page.tsx` + `route.ts` HTTP verbs) & Nuxt `pages/` + `server/api/`, Pinia/Zustand/Redux stores (`READS_STORE` vs `WRITES_STORE`), Prisma (`@@map` reads/writes) & Drizzle (`pgTable`/`mysqlTable` columns & reads/writes), TS interfaces + Zod `z.object` fields, monorepo `@/` alias imports, and `CALLS_HTTP` edges. |
| **Go (`Gin` / `Chi` / `net/http`)** | **Heuristic (`INFERRED`)** | Route handlers and embedded SQL `READS_TABLE` / `WRITES_TABLE` references. |
| **TLA+ Formal Models (`.tla`)** | **Structural (`EXTRACTED`)** | Module symbols & `Inv_*` safety invariants anchored via `@tla-spec:Model.tla#Inv_*`, auto-escalating future edits to `T2`. |

---

## How `deep-graph` Compares to Graphify

`deep-graph` was directly inspired by [Graphify](https://github.com/Graphify-Labs/graphify) and targets a **complementary layer** of the engineering stack (you can use both side by side):

| Dimension | [Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify) | `deep-graph` |
| --- | --- | --- |
| **Primary Goal** | Rapid bottom-up multimodal comprehension of any codebase, docs, PDFs, images, and papers | Preventing cross-layer/multi-repo omissions & contract drift during day-2 feature and bug-fix evolution |
| **Runtime Dependencies** | `tree-sitter` (~40 languages), `networkx`, Leiden (`graspologic`), optional vision/whisper | **Zero third-party packages** (pure Python 3.10+ stdlib + `git`; vendorable in 20 files; opt-in 3-tool `deep-graph mcp` stdio mode) |
| **Truth Model** | Single-axis discovery (`EXTRACTED` / `INFERRED` / `AMBIGUOUS` over existing artifacts) | **Two-axis truth** (**ought** from decisions/contracts vs **is** from code, surfacing `CONTRACT_DRIFT` & ledger-enforced `[AMBIGUOUS:AMB-xxx]`) |
| **Domain & Contract Depth** | Broad ~40-language call/import AST + Leiden community clustering | Deep enterprise data-contract lineage (`Table.col ↔ XML/ORM ↔ DO ↔ Convert ↔ ReqVO/RespVO ↔ FE`) + statement-level `READS` vs `WRITES` vs `LOCKS` |
| **CI Enforcement** | Post-commit / `--watch` auto-rebuild hooks | **Fail-closed anti-Goodhart CI gates**: 100% denominator coverage, 3-fingerprint watermarks, per-node `--ack` quality checks, `--repin-gate` audit history, native JUnit/Pytest/Vitest zero-process runners |
| **Formal Verification Bridge** | Architectural graph queries | Direct **`query --writers` → TLA+ `Next`** action export + `@tla-spec:Model.tla#Inv_*` `T2` escalation |

---

## Privacy & Security Boundaries

- **100% Local & Offline**: Uses only Python 3.10+ standard library and local `git` (`subprocess.run` without `shell=True`). Zero HTTP/DNS calls, zero API keys, zero telemetry.
- **Read-Only Sibling Guarantee**: External sibling repositories configured in `siblingRepos` (e.g. separate frontend repos) are strictly read-only—no command ever writes inside them.
- **Tamper-Evident Gate Pinning**: Vendored engine files and native gate tests are hashed by `gateFingerprint`; relaxing a gate blocks watermark advancement until explicitly approved via `--repin-gate`. See [SECURITY.md](SECURITY.md).

---

## Inspirations & Acknowledgments

`deep-graph` stands on the shoulders of several open-source projects and engineering ideas. We gratefully acknowledge:

- **[Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify)** *(Apache-2.0, by Safi Shamsi & Graphify Labs)* — Inspired our core conviction that coding agents need a **local, deterministic, traversable graph rather than a vector store**, as well as edge confidence tiers (`EXTRACTED` / `INFERRED` / `AMBIGUOUS`), God-Node hub ranking, SHA-256 incremental caching, and standalone zero-CDN `graph.html` exploration. *(`deep-graph` is an independent clean-room Python stdlib implementation and is not affiliated with or endorsed by Graphify Labs.)*
- **[TLA+ & TLC Model Checker (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *(MIT, created by Leslie Lamport & the TLA+ Foundation)* — Inspired our spatial-to-temporal verification bridge: pairing static code-lineage graphs with formal state-machine invariants (`@tla-spec`) and mechanical write/bypass channel extraction (`query --writers`) to catch multi-transaction races and deadlocks that static call graphs cannot see.
- **[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *(MIT, by Affaan Mustafa & contributors)* — Inspired our **CLI-first, multi-agent shell packaging** (one repository cleanly serving Claude Code, Codex, Antigravity, Cursor, and Gemini CLI without resident MCP token bloat), the `doctor` readiness advisor, opt-in 0-token pre-commit hooks, and honest capability/security boundaries.
- **[Obsidian](https://obsidian.md/) & Plain-Markdown Wikilink Knowledge Bases** — Inspired keeping human/agent-curated domain truth in plain `[[wikilink]]` Markdown files that render natively as an interactive Obsidian vault with zero proprietary lock-in.
- **[Andrej Karpathy's LLM Coding Guidelines](https://x.com/karpathy/status/2015883857489522876)** — Inspired our anti-sycophancy and anti-guessing guardrails: surfacing `[AMBIGUOUS:AMB-xxx]` conflicts explicitly in a tracked ledger instead of letting agents silently invent business rules, and grounding improvements in verifiable `eval` metrics.

---

## Repository Layout

- `engine/deep_graph/` — Pure-stdlib Python engine (vendorable via `deep-graph vendor --dest <dir>`).
- `benchmarks/` — Reproducible public OSS benchmark runner (`run_oss_benchmark.py`) and pinned evaluation report on `YunaiV/ruoyi-vue-pro`.
- `examples/demo-shop/` — Runnable synthetic showcase (Spring + MyBatis + Flyway SQL + TLA+ + 100% verified domain graph).
- `gates/` — Zero-dependency native watermark gates (`junit/DeepGraphGateTest.java`, `pytest/test_deep_graph_gate.py`, `vitest/deepGraphGate.mjs`), verified against shared `fingerprint_vectors.json`.
- `hooks/pre-commit` — Optional 0-token Git pre-commit check (`triage` + `sync --status --require-aligned`).
- `SKILL.md`, `skills/deep-graph/SKILL.md` & `references/` — Agent Skill workflow, [profile reference](references/profile-reference.md), [error-code manual](references/error-codes.md), [node templates](references/node-templates-and-anchors.md), and [subagent delegation protocol](references/delegation-protocol.md).
- `plugin.json`, `.claude-plugin/`, `.codex-plugin/`, `gemini-extension.json` — Root plugin manifests across AI coding assistants.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & 4-stack E2E suite (`python tests/test_engine.py -v`).

## Contributing & License

Contributions, worked examples, and language-scanner improvements are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).
