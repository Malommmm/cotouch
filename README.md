<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>Stop AI coding agents from shipping cross-layer omissions — right before they say "Done".</b>
  <br/>
  Zero-LLM-token, zero-dependency local execution gate &amp; full-stack blast-radius engine for <b>Monorepos, Separated Dual Git Repos, and Multi-Service Clusters</b>. In <b>0.11s–0.76s</b>, catches broken <code>DTO / API contracts &harr; 3-hop Gateways &harr; Vue/React/uni-app</code>, MyBatis <code>.xml</code> &amp; shared DB tables, Spring AOP, MQ tags, gRPC <code>.proto</code>, and Pinia/Zustand stores — and blocks handover on deterministic breaks with <b>0.0% false blocks</b>.
</p>

<p align="center">
  <a href="README.md"><b>English</b></a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a>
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
  <a href="https://malommmm.github.io/cotouch/"><img src="https://img.shields.io/badge/Live%20Demo-Interactive%205--Lane%20Graph-2563EB" alt="Interactive Live Demo"/></a>
</p>

```bash
# Install once (0 third-party deps · Python 3.10+ stdlib · MIT · 100% offline), then activate inside your repo:
uv tool install cotouch          # or: pip install cotouch
cd <your-project> && cotouch setup   # wires hooks + 5-line IDE rules + bundled SKILL.md + MCP + SQLite warm-up (add --strict for hard blocking)
```

> **Verified on real open-source repos (100% reproducible, 0 indexing tokens):** **`0 / 80 (0.0%)` `--strict` false blocks** on real merged commits (`macrozheng/mall` + `RuoYi-Vue-Plus`) · **`10 / 10` cross-layer faults caught (`0 / 6` false alarms)** · **`-78.4%` context tokens saved** (`100%` recall) · **`74 / 74` tests passing across Linux / macOS / Windows**.

```text
# 10-second example: AI edits OmsOrder.java & cancelOrder(), passes javac & tsc, and tries to finish —
# cotouch Stop / check-diff --strict blocks handover in 0.17s before broken code ships:
[HOLD / HIGH] FRONTEND_DTO_FIELD_UNSYNCED -> mall-admin-web:src/views/oms/order/orderDetail.vue
              OmsOrder removed/renamed `payType`, still referenced in untouched frontend repo!
[HIGH]        ENTITY_FIELD_UNSYNCED       -> mall-mbg/.../OmsOrderMapper.xml (<resultMap> out of sync)
[MEDIUM]      BYPASS_WRITER_UNTOUCHED     -> @Scheduled OrderTimeOutCancelTask & MQ CancelOrderReceiver
              also mutate `oms_order` (add `// cotouch-ack: ...` if intentional)
```

<p align="center">
  <a href="https://malommmm.github.io/cotouch/">
    <img src="assets/live-demo-preview.png" width="960" alt="Interactive 5-lane dual-repo blast radius demo on macrozheng/mall + mall-admin-web — click to try live"/>
  </a>
  <br/>
  <sub><b><a href="https://malommmm.github.io/cotouch/">&#9654; Try the Interactive 5-Lane Live Demo</a></b> — real <code>macrozheng/mall</code> + <code>mall-admin-web</code> dual Git repos (zero-CDN single HTML exported by <code>cotouch export-html --diff</code>). Click any crimson alert pill or trace <code>order/index.vue &rarr; oms_order</code> across 4 hops.</sub>
</p>

---

## The Pain Point: Where Static `import` Chains Break in Enterprise Systems

In real-world frontend–backend separated and microservice architectures, AI coding agents can pass `javac` / `tsc` / `go test` and unit tests yet break production because **cross-layer contracts travel through protocols, frameworks, and data stores rather than direct `import` statements**:
1. **Wrapped HTTP Clients, Multi-Hop Gateways &amp; Deep DTO Drift**: Frontend apps call custom Axios wrappers (`request.post<RespDTO>({ url: \`${BASE}/create\` })`) routed through Vite proxy regexes, Nginx `proxy_pass`, Spring Cloud Gateway `StripPrefix`/`RewritePath`, and `server.servlet.context-path`. When the backend changes a nested DTO field, generic parent `BaseDTO<T>`, or MapStruct `@Mapping`, the separated frontend Git repo still compiles cleanly and fails at runtime.
2. **Framework &amp; Data-Layer Implicit Channels (`0` `import` links)**: Updating a Service rarely surfaces unimported **`@Scheduled` cron jobs**, **Kafka / RabbitMQ DLX / RocketMQ `Topic:Tag` consumers**, **cross-language shared physical DB tables** (Java MyBatis ↔ Python SQLAlchemy), **Spring AOP `@Pointcut` / `bean()` / `IService+` interceptors**, **MyBatis cross-XML `<include>` fragments**, **`.proto` gRPC contracts**, **RBAC permission codes**, or **barrel-exported Pinia/Zustand store consumers**.

<p align="center">
  <img src="assets/fullstack-5lane-lens.svg" width="960" alt="CoTouch 5-Lane Full-Stack Blast Radius Lens across separated mall and mall-admin-web Git repositories"/>
</p>

### 3 Core Commands + 1 `setup` (Everything Else Is Optional)

| Command | When it runs | What it delivers (0 LLM tokens · pure Python stdlib · MIT) |
| --- | --- | --- |
| **`cotouch locate "<query>"`** | **Cold start (unknown file)** | Natural-language (English/Chinese) or error-code entry locator via **local stdlib SQLite FTS5 BM25** → immediately returns deterministic graph impact, bypass writers, and `Decision Gate` |
| **`cotouch brief <target>`** | **Before editing** | Accepts files, `Class#method`, `file:line`, **HTTP routes (`POST /api/...`)**, DB tables, or stores · **`ALLOW`/`WARN`/`HOLD` Decision Gate** · `[EXACT]`/`[INFERRED]`/`[HEURISTIC]` touchpoints · method-precise Spring AOP (real total count) · `@Scheduled`/`@Async`/`afterCommit`/MQ/Pinia bypass writers · affected tests · rare bridge terms &amp; **`blindSpots` handoff** |
| **`cotouch check-diff [--strict]`** | **After editing / PR** | Auto-inherits cluster gateway rewrites &amp; coupled peers from `.cotouch/contract-registry.json` · **`HIGH` deterministic breaks** (DTO/route drift, Lombok fields, `.proto` breaks, deleted store members, removed AOP annotations, MapStruct / XML / DDL / RBAC omissions — see [error codes](references/error-codes.md)) · non-blocking **`MEDIUM`** reminders (`// cotouch-ack`) |
| **`cotouch shape-check`** | **Day-1 audit (0 diff)** | Whole-repo &amp; multi-repo contract audit across **3-hop Vite / Nginx / Spring Cloud Gateway rewrites + `context-path`** · catches up to **6-level nested DTO &amp; TS `Omit`/`Pick`/`&` drift**, **404 orphan calls**, RBAC gaps, and honest **`blindSpots`** telemetry (`LOW_FE_EXTRACTION`, `RAW_RESPONSE_WRAPPER` + `[HEURISTIC]` FE candidate leads) |
| **`cotouch setup [--strict]`** | **Once per repo (cold start)** | Cold-starts `.git/cotouch.sqlite` (~1–5s once, 0 tracked docs), prints a 4-line activation receipt, auto-wires **Claude Code** (`pre-search` graph enrich / `pre-edit` / `post-edit` / `Stop` / `SessionStart(compact)`), **6-platform 5-line `always_on` rules** (Cursor `.cursor/rules`, `AGENTS.md`, Antigravity `.agent/rules`, `CLAUDE.md`, Windsurf, Copilot), MCP, &amp; **Git hooks** (`--uninstall` cleanly reverts) |
| **`cotouch auto [anything]`** | **Single fallback shortcut** | Zero-memorization router (`/cotouch` in chat): uncommitted changes → `check-diff`, clean tree → `shape-check`, file/route/symbol → `brief`, natural language/error code → `locate` |

### Why It Also Saves Context Tokens (Even on a Single Repo)

Without a local graph, coding agents spend 10–20 blind `grep` + `read_file` turns scanning irrelevant matches—and still miss unimported cron jobs, XML mappers, or sibling frontend pages. One local `cotouch` call (`0` indexing tokens, single-file `.git/cotouch.sqlite` with indexed local-subgraph reads, multi-`--peer` LRU slots &amp; FTS5, `~0.17s` warm cache, `~840` est. output tokens) pins the coupled files upfront:

| Benchmark Scope (8 Real OSS Tasks) | Steelmanned Grep + Read | `cotouch` + Targeted Reads *(0 Indexing Tokens)* | Context Saved &amp; Recall Gain |
| --- | :---: | :---: | :---: |
| **Single-Repo** (`elunez/eladmin` + `macrozheng/mall`, 4 tasks) | `312,874` est. tokens · `56.2%` recall | **`83,817` est. tokens** · **`100.0%` recall** (`0.17s`) | **`-73.2%` tokens** · **`+43.8%` recall** |
| **Separated Dual-Repo** (`mall` ↔ `mall-admin-web`, 4 tasks) | `412,820` est. tokens · `70.6%` recall | **`73,211` est. tokens** · **`100.0%` recall** (`0.17s`) | **`-82.3%` tokens** · **`+29.4%` recall** |
| **Overall (8 tasks)** | `725,694` est. tokens · `14.2` calls/task · `63.6%` recall | **`157,028` est. tokens** · **`10.9` calls/task** · **`100.0%` recall** | **`-78.4%` tokens** · **`+36.4%` recall** |

> *Methodology (100% reproducible via [`benchmarks/run_token_savings_benchmark.py`](benchmarks/run_token_savings_benchmark.py), raw data in [`benchmarks/results/token-savings-benchmark.json`](benchmarks/results/token-savings-benchmark.json))*: Counts unique context loaded (`ceil(chars / 4)`) including 100% of `cotouch`'s returned dossier plus every opened file—a conservative single-pass lower bound (real multi-turn agent loops re-send history on each turn). The grep baseline is steelmanned with both repos on dual-repo tasks, frequency ranking, and immediate stop once coupled files are found.

### Built for Real-World Multi-Repo Enterprise Architecture (10 Core Capabilities)

Unlike generic single-repo symbol indexers, `cotouch` focuses on the **10 cross-layer contract patterns** that break daily in separated full-stack and microservice codebases:

| Capability | What `cotouch` Resolves Out of the Box (0 External Deps · 0 Indexing Tokens) |
| --- | --- |
| **1. Wrapped HTTP Clients &amp; Cross-File Constants** | Extracts URLs, HTTP verbs, and generic DTOs from custom Axios/Alova wrappers (`request.post<DTO>({ url })`), **`uni.request` / `uni.uploadFile` &amp; cross-file Promise helpers**, exported URL constants, `index.ts` barrels, and route factories. |
| **2. 3-Hop Gateway Rewrites &amp; `context-path`** | Chains **Vite** (escaped regex + `.env` proxy keys) → **Nginx** (`location` / `proxy_pass`) → **Spring Cloud Gateway** (`StripPrefix` / `RewritePath`) + `context-path`, with service affinity &amp; prefix-family isolation (`/api/v1` vs `/app-api`). |
| **3. Deep Cross-Repo DTO / TS / Vue Drift** | Unwraps generic envelopes (`CommonResult<PageResult<T>>`), infers raw `Result<?>` / `AjaxResult` local payloads (`INFERRED`), supports Lombok `@Data`/`@Getter`/`@Value`/`@FieldDefaults` package-private fields, follows MapStruct `@Mapping`, **6-level nested DTOs**, TS/Zod types (`Omit`/`Pick`/`Partial`/`&`), and Vue table vs form separation. |
| **4. Method-Precise Spring AOP Interception** | Traces `@annotation`, `@within`, `execution(...)`, `bean(*Service)`, cross-class `@Pointcut`, and transitive `IService+` subtypes — keeping un-annotated read-only methods `ALLOW`, reporting real total advised counts, and catching removed guarded annotations. |
| **5. Shared Physical DB Tables &amp; MyBatis XML** | Method-scoped Service → Mapper → XML tracing (4-hop intra-class private helper closure, `IService<E>`/`BaseMapper<E>`, `@TableName`, `table-prefix`, backtick SQL, cross-XML `<include>`, `<resultMap>`), SQLAlchemy, Go SQL, and Prisma/Drizzle — separating normal vs `@Scheduled`/`@Async`/`afterCommit`/MQ bypass writers. |
| **6. Tag-Isolated Message Queues &amp; Events** | Bridges Kafka, RabbitMQ DLX, Spring Events, Celery, and **RocketMQ `Topic:Tag` isolation** (`TAG_A \|\| TAG_B`, constant tags, and `*` wildcards without cross-linking unrelated tags). |
| **7. Cross-File Multi-Language Routers** | Resolves FastAPI/Flask multi-hop `include_router(prefix=...)`, Go Gin/Echo/Fiber/Chi cross-file `*RouterGroup` mounts, and Spring composed meta-annotations (`@AdminRestController`) while excluding Node/Koa/Express server routers from FE routes. |
| **8. Cross-Repo gRPC &amp; `.proto` Breaking Guard** | Connects Go / Java (`newBlockingStub` / `newBlockingV2Stub`) / Python / TS gRPC clients and servers across repos, blocking breaking `.proto` service/RPC/message/field removals. |
| **9. RBAC Permissions &amp; Store Member Guard** | Aligns `@PreAuthorize` / `@SaCheckPermission` / `@RequiresPermissions` with `v-hasPermi` / `v-auth`, separates frontend storage writes (`WRITES_STORAGE`) from clears (`EVICTS_KEY`), and traces Pinia &amp; Zustand across `stores/index.ts` barrels. |
| **10. Unified Mesh + Single-File SQLite FTS5 Multi-Hop** | `cotouch mesh sync --auto` stitches Gateway + N services + M frontends with exact table `mesh impact`; unified `.git/cotouch.sqlite` powers indexed local-subgraph reads, **5-slot multi-`--peer` LRU caching**, bilingual FTS5 `locate`/`search`, statistical bridge recall (`[HEURISTIC]`), and multi-hop `WHY` mining. |

### Honest Capability Boundaries: Deterministic Blueprint vs. LLM Handoff

`cotouch` is a **deterministic blueprint surveyor**, not an LLM replacement. When static rules hit a genuine boundary, `cotouch` never fabricates certainty—it emits a concise **`blindSpots`** handoff pointing your AI coding agent to the exact 1–2 files that need semantic reading:

| Layer / Scenario | `cotouch` (Deterministic · 0 Tokens · 100% Repeatable) | Explicit `blindSpots` Handoff to Your LLM |
| --- | --- | --- |
| **Spring / MyBatis-Plus / JPA + Vue / React / uni-app** | Full exact endpoint, method-scoped Mapper/XML, table writer, DTO/TS, AOP, RBAC &amp; gateway proof | `RAW_RESPONSE_WRAPPER` for dynamic `Map` / untyped `Result<?>` bodies |
| **Multi-Repo Microservices &amp; Separated Dual Repos** | Exact cross-repo HTTP/gRPC/MQ/shared-table graph (`mesh sync` + `--peer` LRU slots) | `AMBIGUOUS_MULTI_BACKEND_ROUTE` when 2+ backends share an identical path without a gateway rule |
| **Custom Request Factories &amp; Unmodeled Frameworks** | Honest `LOW_FE_EXTRACTION` warning + `[HEURISTIC]` SQLite FTS5 candidate leads | `LOW_FE_EXTRACTION` / `NO_STATIC_GRAPH_EDGES` naming exact unparsed files |
| **Unwritten Business Conventions &amp; Rare Error Codes** | Surfaces rare shared string literals (`unmodeledBridgeTerms`) &amp; ADR/commit `WHY` context | `UNMODELED_BRIDGE_TERMS` + host LLM reasons over business semantics |

<p align="center">
  <img src="assets/brief-mall-output.svg" width="940" alt="Actual zero-config cotouch brief output on macrozheng/mall OmsPortalOrderServiceImpl"/>
</p>

---

## Quickstart (Install Once → Cold-Start in 2s → Forget the Commands)

Zero third-party packages, no external database, no API keys, and **no CLI commands to memorize** — just Python 3.10+ (stdlib incl. `sqlite3` FTS5) and `git`.

### Step 1. Install once per machine

```bash
# Recommended (All-in-One: Engine + Auto-Hooks + Always-On IDE Rules + Bundled SKILL.md + MCP):
uv tool install cotouch                            # or: pip install cotouch
```

<details>
<summary>Alternative installation paths (skills.sh / Copilot / Gemini / Antigravity / Claude native plugins)</summary>

```bash
# Universal Agent Skill via skills.sh (auto-runs via `cotouch` or falls back to `uvx cotouch`):
npx skills add Malommmm/cotouch

# Native Client Plugins / Git Clone (zero Node.js, bundles engine + hooks/hooks.json + skills):
copilot plugin install Malommmm/cotouch                                              # GitHub Copilot CLI
gemini extensions install https://github.com/Malommmm/cotouch.git                    # Gemini CLI
git clone https://github.com/Malommmm/cotouch.git ~/.gemini/config/plugins/cotouch   # Google Antigravity
git clone https://github.com/Malommmm/cotouch.git ~/.claude/plugins/cotouch          # Claude Code plugin
```
</details>

### Step 2. Cold-start once per repository (~2 seconds — verify it is alive)

Inside your business repository root, run **`cotouch setup`** once:

```bash
cd <your-project>
cotouch setup          # default: non-blocking Grep graph-enrich + alerts + 5-line IDE rules + bundled SKILL.md + MCP + Git hooks
# cotouch setup --strict      # opt-in: hard pre-handover Stop block + pre-search/HOLD guard
# cotouch setup --no-skills   # skip writing .claude/skills/ / .cursor/skills/ SKILL.md files
# cotouch setup --uninstall   # cleanly removes every cotouch hook, rule block, MCP entry, and bundled skill
```

What happens on cold start (answering the 3 first-minute questions upfront):
- **Zero docs &amp; zero Git pollution**: writes **no** tracked `docs/` files — the warm index lives solely in single-file `.git/cotouch.sqlite`.
- **First cold scan (~1–5s) → warm queries (~0.11s–0.76s)**: `setup` silently pre-warms `.git/cotouch.sqlite` once, and non-blocking Git `post-commit` / `post-checkout` hooks keep it fresh in the background.
- **Separated frontend/backend repos**: sibling repos in the same parent folder **auto-pair automatically** (if located elsewhere, pass `--peer ../frontend` once).

Seeing this 4-line **activation receipt** confirms `cotouch` is live:

```text
[cotouch] Cold-start complete (default auto-enrich + alert; cache: .git/cotouch.sqlite, FTS: fts5)
  - Workspace: mall (spring-mybatis, 625 indexed files, warm-up 1.12s -> subsequent queries ~0.15s)
  - Auto-paired sibling repo(s): web (../mall-admin-web) (145 HTTP bridges, 154 DTO edges)
  - Auto-wired guardrails: .claude/settings.local.json, .claude/skills/cotouch*, .cursor/rules/cotouch.mdc, .git/hooks/pre-commit
  - Next step: no commands to memorize — ask your AI to edit code normally, or type `/cotouch` / `cotouch auto` anytime.
```

### Step 3. Forget `cotouch` — talk to your AI normally

With hooks and 5-line `always_on` rules wired, **you never need to remember a single `cotouch xxx` subcommand**:

| What you normally say to your AI *(zero `cotouch` commands)* | What `cotouch` silently does behind the scenes |
| --- | --- |
| *"Order timeout cancellation isn't refunding coupons — find where that logic lives."* | Enriches `Grep` via SQLite FTS5 (`pre-search`) or auto-runs `locate` → pins entrypoints, XMLs &amp; cron tasks while cutting ~78% blind-search tokens |
| *"Rename `OmsOrder.payType` to `payChannel` and update the cancel order flow."* | Feeds `pre-edit` impact (sibling `.vue`, MyBatis XML, `@Scheduled` / MQ bypass writers); `Stop` / `check-diff` catches any missed layer before handover |
| *"Audit our frontend and backend repos for 404 orphan API calls or DTO field mismatches."* | Auto-runs Day-1 `route-map` + `shape-check` across 3-hop gateway rewrites and flags static `blindSpots` honestly |
| *"Double-check my uncommitted edits before I commit."* | Auto-runs `check-diff` (and `git pre-commit` guards deterministic `HIGH` breaks on commit) |
| **Want a single manual shortcut anytime?** Just type **`/cotouch`** *(or `cotouch auto`)* | Auto-routes dirty tree → `check-diff`, clean tree → `shape-check`, file/route/symbol → `brief`, prose → `locate` |

### Supported AI Coding Tools &amp; CI Environments

| Environment | Skills (`3`) | MCP (`10` Tools) | Zero-Memory Auto-Hooks / Always-On Rules | One-Command Cold Start |
| --- | :---: | :---: | --- | --- |
| **Claude Code** | ✅ | ✅ | ✅ `PreToolUse` (`Grep` enrich + `Edit`), `PostToolUse`, `Stop`, `SessionStart(compact)` + `CLAUDE.md` | `cotouch setup [--strict]` *(or plugin `hooks/hooks.json`)* |
| **Cursor** | ✅ | ✅ `.cursor/mcp.json` | ✅ `.cursor/rules/cotouch.mdc` (`alwaysApply: true`) | `cotouch setup --target cursor` |
| **Codex / Universal Agents** | ✅ | ✅ `.codex/config.toml` | ✅ `AGENTS.md` (marked 5-line block) | `cotouch setup --target codex` |
| **Google Antigravity / Gemini CLI** | ✅ | ✅ `.gemini/settings.json` | ✅ `.agent/rules/cotouch.md` (`trigger: always_on`) | `cotouch setup --target antigravity` |
| **Windsurf / Trae** | ✅ | ✅ `.windsurf` / `.trae` | ✅ `.windsurf/rules/cotouch.md` (`trigger: always_on`) | `cotouch setup --target windsurf\|trae` |
| **GitHub Copilot CLI** | ✅ | ✅ `mcp.json` | ✅ `.github/copilot-instructions.md` (marked 5-line block) | `cotouch setup --target copilot` |
| **Git Hooks &amp; Self-Hosted GitLab CI** | — | — | ✅ `pre-commit` (`HIGH` only) + `post-commit`/`post-checkout` auto-fresh | `cotouch setup --target git` or `cotouch check-diff --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict` |

> **95% of teams never need `docs/cotouch/`**: By default (`Level-0`), `locate`, `brief`, `check-diff`, `shape-check`, `route-map`, `api-impact`, `trace`, `mesh`, and `query --writers` work on any bare repo with **zero tracked files written** (ephemeral `.git/cotouch.sqlite`). Only turn on the optional **`Level-1/2` Contract Vault** below for the 5% of core payment, ledger, or state-machine modules where you want PR-safe CI watermarks, TLA+ invariants, and zero-Python-process native gates.
>
> **Browse &amp; Test Online via Glama MCP Directory**: You can also inspect `cotouch`'s 10 read-only MCP tools (`cotouch_brief`, `cotouch_locate`, `cotouch_search`, `cotouch_route_map`, `cotouch_shape_check`, `cotouch_api_impact`, `cotouch_trace`, `cotouch_writers`, `cotouch_check_diff`, `cotouch_verify`), check its quality score on the **[Glama MCP Server Listing](https://glama.ai/mcp/servers/Malommmm/cotouch)**, or test tool schemas online using **[MCP Inspector](https://glama.ai/mcp/inspector)**.

<details>
<summary><b>Optional &amp; Advanced: Standalone CLI, MCP Server, and Level-1/2 Core-Domain Contract Vault (<code>docs/cotouch/</code>)</b></summary>

<br/>

- **Level-0 — Daily Zero-Setup Guardrail *(95% Default · 0 Docs · 0 Maintenance)***: Run `locate`, `search`, `brief`, `check-diff`, `shape-check`, and `cotouch mcp` directly on any bare repository (pure Python stdlib by default; optionally `pip install "cotouch[ast]"` to auto-upgrade Java, TypeScript/TSX/Vue, and Go to full `tree-sitter` concrete syntax trees).
- **Level-1/2 — Core-Domain Contract Vault *(5% High-Stakes Optional)***: For payment, settlement, inventory, or complex state-machine modules where silent rule drift is unacceptable, opt into persistent `docs/cotouch/*.md` (`6–15` core nodes in Lite Mode, 100% coverage in Full Mode), PR-conflict-free `"structural"` watermarks, TLA+ `@tla-spec` safety anchors, decoupled `flag` / `prune` knowledge hygiene (`cotouch-curate`), and zero-Python-process native JUnit 5 / Pytest / Vitest CI gates (`Fingerprint Spec v1`).

You can also install `cotouch` globally from PyPI (`uv tool install cotouch` or `pip install cotouch`; add `[ast]` for optional `tree-sitter` syntax trees) or run it directly from a clone against the bundled [`examples/demo-shop/`](examples/demo-shop/) showcase:

```bash
# Natural-language / error-code cold-start locate + Agentic multi-hop search (zero-dep SQLite FTS5)
python scripts/cotouch_cli.py locate     --root examples/demo-shop "cancel order recovery"
python scripts/cotouch_cli.py search     --root examples/demo-shop --terms orders --expand-bridges

# One-shot Markdown guardrail brief (supports file, Class, Class#method, or file:line method slicing)
python scripts/cotouch_cli.py brief      --root examples/demo-shop OrderService#capturePayment

# Post-edit cross-layer omission detector on git diff (+ optional zero-turn Claude Code & Git pre-commit hooks)
python scripts/cotouch_cli.py check-diff --root examples/demo-shop
python scripts/cotouch_cli.py install-hooks --root <your-repo> --target all

# One-line self-hosted GitLab CI / Jenkins Merge-Request gate (100% offline, exits 1 on HIGH omissions)
python scripts/cotouch_cli.py check-diff --root . --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict

# Query table / store / cache-key / event-MQ / lock write channels, or cross-layer field lineage
python scripts/cotouch_cli.py query      --root examples/demo-shop --writers orders
python scripts/cotouch_cli.py query      --root examples/demo-shop --field orders.total_cents

# Enforce 100% denominator coverage & zero dead anchors in CI, or vendor into a repo
python scripts/cotouch_cli.py verify     --root examples/demo-shop --strict-100
python scripts/cotouch_cli.py vendor     --dest <your-repo>/scripts/cotouch_engine

# Day-1 full-stack contract audit (scoped), shortest-path trace & multi-repo mesh (0 git diff needed)
python scripts/cotouch_cli.py route-map   --root <repo> [--only-repo web] [--exclude admin:api/mall/] [--format json --limit 0]
python scripts/cotouch_cli.py shape-check --root <repo> [--only-repo web] [--include-ui-heuristics] [--strict]
python scripts/cotouch_cli.py api-impact  --root <repo> "POST /order/update/close"
python scripts/cotouch_cli.py trace       --root <repo> orderDetail.vue oms_order
python scripts/cotouch_cli.py mesh sync   --repos gw=../gateway,svc=../order-svc,web=../admin-web
python scripts/cotouch_cli.py export-html --root <repo> --out graph.html

# Knowledge hygiene & safe subtraction (decoupled working-agent flags + periodic Curator prune)
python scripts/cotouch_cli.py flag        --root <repo> --kind custom-factory --target src/api/factory.ts --note "Uses custom wrapper"
python scripts/cotouch_cli.py prune       --root <repo> [--retire flows/legacy.md]

# Optional: run as a 10-tool stdio MCP server (brief, locate, search, route_map, shape_check, api_impact, trace, writers, check_diff, verify)
python scripts/cotouch_cli.py mcp        --root /path/to/your-project
```

What `docs/cotouch/` looks like when a project adopts **Lite** or **Full** mode:

```text
docs/cotouch/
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

`cotouch` auto-detects your architecture (`preset: "auto"`) and adapts its lineage graph, Blast-Radius Radar, and native CI gate to **4 project shapes**:

| Project Type | Supported Stacks (`auto` Preset) | Evidence &amp; Maturity | What `cotouch` Catches for You |
| --- | --- | :---: | --- |
| **Java / Kotlin Enterprise Backends** | **Spring MVC + MyBatis / MyBatis-Plus / JPA**<br/>*(XML mappers, custom `BaseMapperPlus`, `JdbcTemplate`, Flyway/DDL)* | **Production**<br/>*(4 public OSS benchmarks)* | Endpoint topology, `.xml` + ORM + raw SQL `READS` / `WRITES` / `LOCKS` separation, `@Scheduled` / listener / back-office bypass writers, and `DB ↔ Entity ↔ Convert ↔ DTO` field lineage. |
| **Python Backends, Vue 3 &amp; uni-app Frontends** | **Python** *(FastAPI / Flask / Django + SQLAlchemy via stdlib `ast`)*<br/>**Vue 3 + Vite** *(Vue Router, Pinia, TypeScript)* · **uni-app** *(`pages.json` + `subPackages`, `uni.request` wrappers)* | **Validated Beta**<br/>*(benchmarked on `Netflix/dispatch` &amp; `vue-pure-admin`)* | FastAPI route &amp; SQLAlchemy table write channels; Vue Router &amp; uni-app `pages.json` subPackages / `uni.navigateTo` lineage, `uni.request` wrapper tracing (auto-pruning `unpackage/` &amp; `uni_modules/`), and Pinia **normal vs. route-guard / interceptor mutators**. |
| **Other Full-Stack &amp; Microservice Frameworks** | **Go** *(Gin / Echo / Fiber / Chi cross-file `*RouterGroup`, gRPC `.proto`)* · **Next.js / Nuxt** *(Route Handlers, Prisma, Drizzle, Zod)* · **React** *(Zustand/Redux)* · **NestJS** | **Early Beta**<br/>*(multi-repo cluster &amp; E2E suite verified)* | Cross-file Go router groups, `.proto` breaking contract checks, file-system &amp; controller routes, Prisma/Drizzle table reads/writes, Zustand/Redux store deletion guards, and cross-package `@/` imports. |
| **Monorepos, Separated Dual Repos &amp; N-Repo Microservice Clusters** | **Monorepos** *(`JeecgBoot`, `apps/*`)* · **Separated Dual Repos** *(`ruoyi-vue-pro` + Vue 3 Admin, `mall` &harr; `mall-admin-web`)* · **N-Repo Clusters** *(Gateway + Java/Go/Python services + multi-frontend)* | **Production** *(Java+Vue3/TS)* / **Beta** *(polyglot clusters)* | Zero-flag bidirectional pairing &amp; `cotouch mesh sync --auto`, 3-hop gateway rewrites, **3,155+ cross-repo HTTP bridges**, cross-repo `RespVO/ReqVO` &amp; `.proto` drift guards, shared-table &amp; RocketMQ Tag isolation, and unified multi-worktree `check-diff`. |

> **When NOT to use it**: Pure algorithm scripts, tiny stateless CLI utilities, or non-code office folders (standalone financial Excel accounting, HR policies, or PMO schedules).

---

## Ecosystem Fit: Specialized &amp; Complementary by Design

Different code-intelligence tools optimize for different layers of the stack. General-purpose AST/LSP indexers excel at **broad multi-language symbol graphs and compiler-exact refactoring**; `cotouch` focuses specifically on **cross-layer enterprise contracts, gateway/framework implicit channels, and deterministic pre/post-edit guardrails** — so they pair cleanly rather than compete:

| Tool / Category | Primary Design Focus | Best Paired / Used For |
| --- | --- | --- |
| **[Serena](https://github.com/oraios/serena)** | Language-Server (LSP) semantic symbols | Compiler-exact symbol renaming, go-to-definition, and IDE-grade refactoring across languages. |
| **[codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp)** *(MIT)* | C + Tree-sitter + Hybrid LSP graph across 60+ languages | Broad polyglot repository indexing, C/C++/Rust/system code navigation, and general symbol exploration. |
| **[GitNexus](https://github.com/abhigyanpatwari/GitNexus)** | Embedded Tree-sitter graph database &amp; process flows | General AST call-chain exploration, execution flow visualization, and single/multi-repo symbol tracing. |
| **[Graphify](https://github.com/Graphify-Labs/graphify)** *(Apache-2.0 / MIT)* | Multimodal (~40 languages + docs/diagrams) graph clustering | Rapid onboarding onto unfamiliar polyglot repos with architecture docs and visual clusters. |
| **[Understand-Anything](https://github.com/Egonex-AI/Understand-Anything)** *(MIT)* | Multi-agent LLM architectural &amp; domain summaries | High-level natural-language business flow walkthroughs and onboarding documentation. |
| **`cotouch`** *(MIT · 0 deps · 0 tokens)* | **Full-stack enterprise contracts &amp; implicit data/framework channels** | **Pre-edit blast radius &amp; post-edit `check-diff` gates** across separated frontend/backend &amp; microservice repos: wrapped HTTP clients + 3-hop gateway rewrites, 6-level nested VO↔TS/Vue drift, MyBatis XML + shared DB tables, `@Scheduled`/MQ/RocketMQ Tag/Spring AOP/Pinia/RBAC/gRPC `.proto` channels, and offline GitLab CI gates. |

> **Recommended Pairing**: Pair **LSP / Tree-sitter tools** (such as Serena, codebase-memory-mcp, or Graphify) for broad symbol navigation and compiler-exact refactoring, and run **`cotouch`** right before and after editing business services, DTOs, MyBatis XMLs, stores, or `.proto` schemas to verify cross-repo contracts and hidden write channels in sub-second offline time.

### Real-Repository &amp; Multi-Repo Verification Evidence (100% Reproducible)

1. **Separated Dual-Repo Full-Stack Benchmark (`macrozheng/mall` + `mall-admin-web` &amp; `YunaiV/ruoyi-vue-pro` + Official Separated Vue 3 Admin UI, 13,619+ files)** — [`benchmarks/run_dual_repo_benchmark.py`](benchmarks/run_dual_repo_benchmark.py) ([`benchmarks/results/dual-repo-benchmark.json`](benchmarks/results/dual-repo-benchmark.json)):
   - **Zero-Flag Auto-Pairing &amp; Sub-Second Audit**: Automatically pairs `mall` &harr; `mall-admin-web` (**`0.28s`** warm cache, `145` cross-repo HTTP edges, `154` DTO edges, `51` endpoints verified by `shape-check` with **`0` `HIGH` false blocks**, `orderDetail.vue → oms_order` traced in **4 hops**) and `ruoyi-vue-pro` &harr; its separated Vue 3 Admin UI repo (**`0.76s`** warm cache across **13,619 files**, **`3,155` cross-repo HTTP edges**, **`3,410` DTO contract edges**, `1,481` RBAC channels, `api-impact /admin-api/pay/order/submit` in **`0.43s`** pinning `PayOrderExpireJob` &amp; `PayNotifyJob`).
   - **Bidirectional Penetration**: Running `cotouch brief src/views/oms/order/orderDetail.vue` *inside the frontend repo* penetrates across HTTP into the backend repo to flag **`db:table:oms_order`**, **`@Scheduled OrderTimeOutCancelTask`**, and **RabbitMQ `CancelOrderReceiver`**; running `cotouch brief UserRespVO` *inside the backend repo* directly flags `admin:api/system/user/index.ts` and `admin:views/system/user/index.vue`.
   - **Adversarial Dual-Repo Faults &amp; Synchronized Controls**: **`5 / 5` (`100%`) cross-repo faults caught** (renaming `OmsOrder.payType`, adding `@NotBlank receiverEmail`, renaming `/update/close`, renaming `UserRespVO.nickname`, changing `@PreAuthorize('system:user:create')`) and **`0 / 4` (`0.0%`) false alarms** when edits are synchronized across both Git worktrees.
2. **Real-Repo Historical Replay Audit on `macrozheng/mall` (625 files) &amp; `dromara/RuoYi-Vue-Plus` (731 files)** — [`benchmarks/run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py) ([`benchmarks/results/real-repo-audit.json`](benchmarks/results/real-repo-audit.json)):
   - **80 Consecutive Real Merged Commits (`40` `mall` + `40` `RuoYi-Vue-Plus`)**: **`0 / 80` (`0.0%`) false `--strict` blocks**, and only **`2 / 80` (`2.5%`) non-blocking `MEDIUM` reminders** (both on genuine shared-cache / workflow-event edits; **`0` false warnings** on pure `log.error` / `log.info` commits `91a71f5c` &amp; `42b5dd19`).
   - **13 Real-Repo Adversarial Faults &amp; Benign Controls**: **`6 / 6` (`100%`) real faults caught** (unbound `PortalOrderDao` method, plain MyBatis-Generator `OmsOrder` field missing from `OmsOrderMapper.xml` `<resultMap>`, `mall.sql` column missing from `OmsOrder`, `cancelOrder` status write bypassing `OrderTimeOutCancelTask`, RabbitMQ DLX `CancelOrderSender → CancelOrderReceiver`, and `RuoYi-Vue-Plus` `sys_oss_config` cache drift) with **`0 / 7` (`0.0%`) false alarms** on trailing inline comments (`setStatus(4); // closed`), own-line comments, blank lines, read-only queries, inline `// cotouch-ack`, and log-only commits.
3. **Polyglot 7-Repo Microservice Cluster &amp; Controlled 10-Fault Cross-Layer Suite** — [`tests/test_engine.py`](tests/test_engine.py) (`74` stdlib unit tests) &amp; [`benchmarks/run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py):
   - End-to-end regression coverage across a 7-repo cluster (`api-gateway` + Java/Go/Python microservices + 2 Vue/TS frontends): verifies 3-hop `Vite (regex + .env) → Nginx → SCG` + Spring `context-path`, HTTP prefix-family &amp; RocketMQ `:TAG` isolation, cross-file Go `*gin.RouterGroup` &amp; FastAPI `include_router`, `mesh` ↔ `check-diff` auto-discovery, Pinia/Zustand deleted-member `HIGH` blocks, `.proto` breaking contract `HIGH` blocks, and Spring AOP cross-class `@Pointcut` / `bean()` / `IService+` / method-level precision.

| Verification Layer | Cross-Layer Bugs Caught *(out of 10)* | False Alarms on Clean Edits *(out of 6)* | Why |
| --- | :---: | :---: | --- |
| **Single-Language Compiler &amp; Type Check** *(`javac` / `tsc` / SQL / XML syntax)* | `0 / 10` | `0 / 6` | Every file is syntactically valid inside its own language; only cross-layer contracts broke. |
| **Generic 1-Hop Static `import` Graph** | `2 / 10` | `6 / 6` | Static `import` edges cannot bridge `.xml`, `.sql`, cron table writers, HTTP/gateway rewrites, MQ, Redis, or RBAC, and cannot distinguish benign comment/log edits. |
| **`cotouch check-diff` *(Zero-Config)*** | **`10 / 10`** *(exact missing file)* | **`0 / 6` *(0 false alarms)*** | Checks concrete cross-layer data, API, AOP, store &amp; `.proto` contracts and cancels comment/log/read-only edits so clean work stays silent. |

### Real Examples Caught Automatically Across 7 Public Repositories (0 Config, 0 Docs Written)

- **[`elunez/eladmin`](https://github.com/elunez/eladmin) *(21k+★ Spring Boot + JPA + Redis + RBAC — Frozen Blind Holdout)***: With `engine/cotouch/*.py` frozen before first clone (`SHA-256: 7b8bf5cb6360...`), warm scan takes **0.11s** (138 endpoints, 45 JPA/SQL tables, 59 `@PreAuthorize` channels, 9 Redis cache channels), outperforming the untyped static import baseline across `R@10 / R@38 / R@71` and reaching **`47.22%` focused `R@10`** (`vs 43.33%` `import + Git history`, **`67.50%` `R@71`** `vs 56.18%`).
- **[`macrozheng/mall`](https://github.com/macrozheng/mall) *(60k+★ Java E-Commerce)***: Slicing `OmsPortalOrderServiceImpl#cancelOrder` traces upstream entrypoints (`POST /order/cancelUserOrder` &amp; `@RabbitListener CancelOrderReceiver`), binds 70+ `@TableName`-free MBG POJOs via `<resultMap>`, flags **`@Scheduled` `OrderTimeOutCancelTask`** &amp; **admin `OmsOrderServiceImpl`**, and bridges RabbitMQ Dead-Letter TTL `CancelOrderSender → CancelOrderReceiver` (`60.76%` focused `R@10`, `66.20%` `R@38`).
- **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro) *(30k+★ Enterprise Monolith, 7,331 files)***: Incremental warm scan finishes in **0.43s** across 40+ Maven modules (25,756 method spans, 1,481 `@PreAuthorize` permission channels, 25 Event/MQ channels, 26 Cache channels, 4 Distributed Lock channels) and flags **`PayOrderExpireJob`**, **`PayOrderSyncJob`**, **`TradeOrderAutoCancelJob`**, and **`AfterSaleServiceImpl`** on payment/trade tables.
- **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus) &amp; [`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot)**: Penetrates `BaseMapperPlus<Entity, Vo>` and 140 `@SaCheckPermission` endpoints on `RuoYi-Vue-Plus` (linking `UserActionListener` ↔ `UserLoginSuccessListener` ↔ cross-module `SysUserOnlineController` via `online_tokens`), while in `JeecgBoot` automatically discovering **22 virtual stores (11 Pinia + 11 singleton Vue 3 composables)**, 174 DB tables, 52 Event/MQ/EventBus channels, and **11 direct Backend Java `@RequiresPermissions` ↔ Frontend Vue 3 `v-auth` permission bridges** (e.g. `OpenApiAuthController` ↔ `OpenApiAuthList.vue`).
- **[`Netflix/dispatch`](https://github.com/Netflix/dispatch) *(Python FastAPI)* &amp; [`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin) *(Pure Vue 3 + Pinia)***: Extracts 290 FastAPI endpoints, 29 async task/signal channels &amp; SQLAlchemy table writers on `dispatch`, plus 121 nested Vue Router pages, 10 `mitt` EventBus channels &amp; 6 Pinia store write channels on `vue-pure-admin`.

> **Want the raw numbers and 1-command reproduction script?** Full historical commit-replay curves and raw JSON artifacts across all 6 repositories are in [`benchmarks/README.md`](benchmarks/README.md).

---

<details>
<summary><b>Honest Capability Matrix (Per-Language Extraction Precision &amp; Scope)</b></summary>

<br/>

| Stack / Layer | Precision | What is Extracted |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC / AOP** | **Structural (`EXTRACTED`)** | Balanced-delimiter annotation parser (`@RequestMapping` arrays, custom composed meta-annotations like `@AdminRestController`, `server.servlet.context-path`, excludes `@ControllerAdvice`), package/import-disambiguated type graph (`Controller`, `Service`, `ReqVO/RespVO/DTO` + generic inheritance + Jackson getters, `DO/Entity`, MapStruct `@Mapping`, `Enum`, `Mapper`, `Job`), **Spring AOP** (`@annotation`, `@within`, `execution`, `bean()`, cross-class `@Pointcut`, `IService+` subtype tree, method-level `advisedPoints`), `@TableName` / global `table-prefix`, RocketMQ `Topic:Tag` / Kafka / RabbitMQ DLX, Java gRPC stubs (`newBlockingStub`/`newBlockingV2Stub`), and sink-scoped raw SQL. |
| **MyBatis Mapper XML & SQL DDL** | **Structural (`EXTRACTED`)** | Natural-version-ordered DDL replay (`CREATE`, `ALTER ADD/DROP/RENAME COLUMN`, `DROP TABLE/VIEW`), `<resultMap>` column-property bindings, cross-XML `<include refid>` resolution &amp; `XML_INCLUDE_COLUMN_UNSYNCED`, and statement-level **`READS_TABLE` vs `WRITES_TABLE` vs `LOCKS_TABLE`** separation. |
| **Python (`ast` Stdlib: FastAPI / Flask / Django)** | **Structural (`EXTRACTED`)** | Python stdlib `ast` parsing for multi-hop cross-file `include_router(prefix=...)` / `register_blueprint` / Django routes, SQLAlchemy/SQLModel/Django ORM models (`Column` overrides & `Meta.db_table`), Pydantic/dataclass/TypedDict fields, function-level symbol call slicing, relative module imports, and AST-level ORM & `execute(text(...))` `READS_TABLE` vs `WRITES_TABLE` calls. |
| **Frontend, Next.js/Nuxt, Monorepo & TS ORMs** | **Structural + Heuristic (`EXTRACTED` / `INFERRED`)** | Axios/Alova wrapped object HTTP calls + cross-file URL constants &amp; barrels, 3-hop **Vite (regex + `.env` dynamic keys) / Nginx / SCG** rewrites, Vue Router &amp; React/Next.js/Nuxt routes, Pinia (Setup/Options) &amp; Zustand (incl. curried TS) store bypass + `STORE_MEMBER_REMOVED` guards, Prisma/Drizzle schemas, multiline &amp; compact TS interfaces + `Omit`/`Pick`/`&` utility types + Zod + ES6 destructuring, and `@/` alias imports. |
| **Go (`Gin` / `Echo` / `Fiber` / `Chi`) &amp; gRPC `.proto`** | **Structural + Heuristic (`EXTRACTED` / `INFERRED`)** | Same-file &amp; receiver/package-qualified cross-file `*gin.RouterGroup` mounts, embedded SQL `READS_TABLE`/`WRITES_TABLE`, and `.proto` service/RPC/message parsing with cross-repo `PROTO_CONTRACT_BREAKING_CHANGE` checks. |
| **TLA+ Formal Models (`.tla`)** | **Structural (`EXTRACTED`)** | Module symbols & `Inv_*` safety invariants anchored via `@tla-spec:Model.tla#Inv_*`, auto-escalating future edits to `T2`. |

</details>

---

## Acknowledgments

Inspired by **[Graphify](https://github.com/Graphify-Labs/graphify)** *(deterministic local graphs over vector stores &amp; zero-CDN HTML explorer; `cotouch` is an independent clean-room Python stdlib implementation)*, **[TLA+ (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *(feeding extracted table write/bypass channels into formal state-machine `Next` specs)*, **[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *(CLI-first multi-agent Skill packaging)*, **[Obsidian](https://obsidian.md/)** *(plain `[[wikilink]]` Markdown)*, and **[Andrej Karpathy's LLM Coding Guidelines](https://x.com/karpathy/status/2015883857489522876)**.

---

## Privacy &amp; Security Boundaries

- **100% Local &amp; Offline**: Uses only Python 3.10+ standard library and local `git` (`subprocess.run` without `shell=True`). Zero network calls, zero API keys, zero telemetry.
- **Read-Only Sibling Guarantee**: External sibling repositories in `siblingRepos` are strictly read-only. See [SECURITY.md](SECURITY.md).

---

## Repository Layout

- `engine/cotouch/` — Pure-stdlib Python engine (vendorable via `cotouch vendor --dest <dir>`).
- `benchmarks/` — Reproducible multi-stack benchmark &amp; real-repo audit runners (`run_oss_benchmark.py`, `run_real_repo_audit.py`, `run_omission_benchmark.py`) and JSON results across 7 public repos (`eladmin`, `mall`, `ruoyi-vue-pro`, `RuoYi-Vue-Plus`, `JeecgBoot`, Netflix `dispatch`, `vue-pure-admin`).
- `examples/demo-shop/` — Runnable synthetic showcase (Spring + MyBatis + Flyway SQL + TLA+ + 100% verified domain graph).
- `gates/` — Zero-dependency native watermark gates (`junit/CotouchGateTest.java`, `pytest/test_cotouch_gate.py`, `vitest/cotouchGate.mjs`), verified against shared `fingerprint_vectors.json`.
- `hooks/pre-commit` — Optional 0-token Git pre-commit check (`triage` + `sync --status --require-aligned`).
- `skills/cotouch/SKILL.md`, `skills/cotouch-audit/SKILL.md`, `skills/cotouch-curate/SKILL.md` & `references/` — Canonical Agent Skills (pre/post-edit guardrail + hybrid full-stack contract audit + periodic Knowledge Factory curator), [profile reference](references/profile-reference.md), [error-code manual](references/error-codes.md), [node templates](references/node-templates-and-anchors.md), and [subagent delegation protocol](references/delegation-protocol.md).
- `plugin.json`, `mcp.json`, `.claude-plugin/`, `.codex-plugin/`, `gemini-extension.json` — Root Agent Plugins v1.0.0 &amp; multi-client manifests across AI coding assistants.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & 4-stack E2E suite (`python tests/test_engine.py -v`).

## Contributing & License

Contributions, worked examples, and language-scanner improvements are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Licensed under the **MIT License** — see [LICENSE](LICENSE).

## Community & Links

- **[LINUX DO](https://linux.do)** — Friendly developer community link (新的理想型社区)
