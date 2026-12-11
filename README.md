<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>Zero-Token Code Knowledge Graph, Full-Stack Blast Radius &amp; Cross-Repo Contract Guard for AI Coding Agents.</b>
  <br/>
  Cut "fix one place, forget three" omissions across <b>frontend–backend separated systems (Monorepos &amp; Dual Git Repos)</b>: trace cross-repo <code>DTO/VO &harr; HTTP &harr; Vue/React/TS</code> field bindings, MyBatis <code>.xml</code> mappers, and hidden <code>@Scheduled</code> / MQ / Redis / Pinia route-guard bypass writers in <b>0.11s–0.63s</b> with zero setup, zero dependencies, and zero LLM tokens.
</p>

<p align="center">
  <a href="README.md"><b>English</b></a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
  <img src="https://img.shields.io/badge/Indexing%20Tokens-0%20(100%25%20Local)-8B5CF6" alt="Zero LLM Tokens"/>
  <a href="https://skills.sh/malommmm/cotouch"><img src="https://img.shields.io/badge/skills.sh-Malommmm%2Fcotouch-0f172a" alt="Agent Skill on skills.sh"/></a>
  <a href="https://glama.ai/mcp/servers/Malommmm/cotouch"><img src="https://glama.ai/mcp/servers/Malommmm/cotouch/badges/score.svg" alt="Malommmm/cotouch MCP server"/></a>
</p>

---

## The Pain Point: Why `grep` and Generic AST Call Graphs Still Miss Cross-Layer Bugs

In frontend–backend separated projects, AI coding agents routinely pass `javac` / `tsc` and unit tests yet break production because of **two blind spots where static `import` references disappear**:
1. **Cross-Protocol &amp; Cross-Repo Frontend↔Backend Boundaries**: Backend renames `OrderRespVO.payType` (or adds a `@NotBlank` field on a request DTO), while the separated frontend Git repo (`orderDetail.vue` reading `{{ order.payType }}` or `api/order.ts`) compiles fine and crashes with `undefined` / `400` in production.
2. **Hidden Same-Data Bypass Channels (`0` `import` links)**: AI updates `OmsPortalOrderServiceImpl`, unaware that an unimported **`@Scheduled` cron job (`OrderTimeOutCancelTask`)**, **RabbitMQ DLX consumer (`CancelOrderReceiver`)**, **back-office service**, **second MyBatis `.xml`**, or **Vue Router guard** mutates the exact same DB table or Pinia store.

<p align="center">
  <img src="assets/fullstack-5lane-lens.svg" width="960" alt="CoTouch 3.0 5-Lane Full-Stack Blast Radius Lens across separated mall and mall-admin-web Git repositories"/>
</p>

| Without `cotouch` (4-tool patchwork or `grep` / AST call graph) | With `cotouch 3.1` (`0.11s–0.76s` local check, 0 setup, MIT) |
| --- | --- |
| Teams stitch together an AST MCP + a Git co-change script + an LLM graph builder + a prompt-only review skill—yet **still** break on **Vite/Nginx/Spring-Cloud-Gateway path rewrites**, can't audit **`DTO↔Vue` field drift across separated Git repos**, and miss `@Scheduled` / `.xml` table bypasses. | One zero-dependency MIT Skill + 8-tool MCP unifies **Day-1 `route-map` &amp; `shape-check` + `api-impact` + `trace` + Automatic Gateway/Proxy Rewrite Penetration + Multi-Repo Contract Mesh (`mesh`) + Cross-Repo `check-diff` + 5-Lane Blast-Radius Lens** (`3,155` cross-repo HTTP bridges across 13,619 files in `0.76s`). |

`cotouch` gives coding agents six deterministic full-stack capabilities in one zero-token engine:
1. **Day-1 Whole-Repo Contract Audit (`route-map`, `shape-check`, `api-impact`, `trace`)** — works on bare repos with **0 `git diff` required**: maps `Frontend UI → API Client/Hook → Gateway Rewrite → Backend Handler → DB Tables &amp; @Scheduled/MQ Bypass Writers`, catches **404 orphan frontend calls** and existing **DTO ↔ TS/Vue response field mismatches**, outputs pre-change `HIGH`/`MEDIUM`/`LOW` API risk dossiers (`0.43s` on 13,619 files), and traces shortest cross-stack paths (`cotouch trace orderDetail.vue oms_order`).
2. **Gateway Rewrite Penetration, Go Router Groups, gRPC `.proto` &amp; Runtime Snapshots** — automatically parses **`vite.config.*` / `vue.config.*` / `webpack` / `next.config.*` proxy rewrites**, **Spring Cloud Gateway (`StripPrefix` / `RewritePath`)**, **Nginx `proxy_pass`/`rewrite`**, **Go Gin/Echo/Fiber/Chi nested `Group()` routes**, and **`.proto` gRPC client/server bridges**, plus optional **`--openapi`** / **`--actuator`** JSON snapshots.
3. **Bidirectional Pre-Edit Blast Radius (`brief`) &amp; Multi-Repo Contract Mesh (`mesh`)** — auto-discovers separated sibling frontend/backend Git repos (`--peer` optional), or stitches `1 Gateway + N Microservices + M Frontends` into a persistent `.cotouch/contract-registry.json` (`cotouch mesh sync|status|impact|routes`).
4. **Two-Tier Post-Edit Cross-Repo Contract Guard (`check-diff`)** — inspects `git diff` across **both Backend &amp; Frontend Git worktrees** (cancelling trailing comments, whitespace, and pure `log.*`/`console.*` edits) and strictly separates:
   - **`HIGH` Deterministic Contract Breaks *(Safe to Block in `--strict` Pre-Commit &amp; GitLab MR — `0 / 80` False Blocks on Real History)***: **`FRONTEND_DTO_FIELD_UNSYNCED`**, **`FRONTEND_API_CONTRACT_UNSYNCED`**, **`PERMISSION_CODE_UNSYNCED`**, **`UNBOUND_MAPPER_XML_METHOD`**, **`DDL_COLUMN_UNSYNCED`**, and **`ENTITY_FIELD_UNSYNCED`** (including plain MyBatis-Generator POJO `<resultMap>`).
   - **`MEDIUM` Non-Blocking Co-Change Reminders *(Never Block `--strict` · Suppress Inline via `// cotouch-ack: <Target>`)***: untouched `@Scheduled` / MQ / route-guard bypass writers on the same table or store, untouched `Enum` jobs, and shared Event/MQ or Redis/TanStack cache peers.
5. **6-Layer Field Lineage, Invisible Channels &amp; 5-Lane Blast-Radius HTML Lens (`query` &amp; `export`)** — traces fields across **DB DDL &harr; Entity &harr; MyBatis XML &harr; RespVO/ReqVO &harr; HTTP &harr; Frontend `.vue`/TS**, audits RabbitMQ DLX/Kafka/Redis/TanStack/Pinia/Lock/RBAC channels, and exports a standalone zero-CDN 5-lane interactive HTML canvas.
6. **Optional Contract-Drift Docs &amp; &lt;1s CI Gates (`docs/cotouch/`)** — for high-stakes payment or order modules, keep confirmed product rules in plain Markdown alongside PR-safe **JUnit 5**, **Pytest**, and **Node/Vitest** checks.

<p align="center">
  <img src="assets/brief-mall-output.svg" width="940" alt="Actual zero-config cotouch brief output on macrozheng/mall OmsPortalOrderServiceImpl"/>
</p>

---

## Quickstart (2 Steps — It's Just a Skill)

No `pip install`, no database, no API keys, and **no CLI flags to memorize**—only Python 3.10+ (stdlib) and `git`.

### 1. Add the `cotouch` Skill to your AI coding agent

Pick the tool you use:

```bash
# Universal 1-liner via skills.sh (Claude Code, Codex, Cursor, Windsurf, Antigravity, Gemini CLI)
npx skills add Malommmm/cotouch

# Or native plugin / Git install (no Node.js required):
copilot plugin install Malommmm/cotouch                                              # GitHub Copilot CLI
gemini extensions install https://github.com/Malommmm/cotouch.git                    # Gemini CLI
git clone https://github.com/Malommmm/cotouch.git ~/.gemini/config/plugins/cotouch   # Google Antigravity
git clone https://github.com/Malommmm/cotouch.git ~/.claude/plugins/cotouch          # Claude Code plugin
```

### 2. Talk to your agent in plain language

Once installed, your agent automatically runs the underlying engine whenever you ask:

| What you want | What to say to your agent |
| --- | --- |
| **Day-1 contract audit &amp; route map** *(0 `git diff` needed)* | *"Use `cotouch route-map` and `shape-check` to map our frontend pages to backend handlers/DB tables and flag any 404 orphan calls or DTO-to-Vue mismatches."* |
| **Pre-change API dossier &amp; path trace** | *"Run `cotouch api-impact` on `POST /order/update/close`, or `cotouch trace orderDetail.vue oms_order` to see every hop across gateway rewrites and bypass jobs."* |
| **Pre-edit blast radius** *(supports `Class#method` / `file:line`)* | *"Use `cotouch brief` to check what tables, async jobs, MQ/cache channels, or frontend pages are coupled to `OrderService#cancelOrder` before editing."* |
| **Post-edit omission check** *(0 LLM tokens)* | *"Run `cotouch check-diff` on my uncommitted changes to verify no DTO-to-Vue field, Mapper XML, bypass job, or cache evictor was missed."* |
| **Multi-repo microservice mesh** | *"Run `cotouch mesh sync --repos gw=../gateway,svc=../order-svc,web=../admin-web` and check cross-repo HTTP, gRPC, and shared-table impact."* |

### Supported AI Coding Tools &amp; CI Environments

| Environment | Skills (`3`) | MCP (`8` Tools) | Auto-Hooks / Gate | One-Command Setup |
| --- | :---: | :---: | :---: | --- |
| **Claude Code** | ✅ | ✅ | ✅ `PreToolUse` + `PostToolUse` | `npx skills add Malommmm/cotouch` + `cotouch setup` |
| **Cursor / Windsurf** | ✅ | ✅ `.cursor/mcp.json` | — | `npx skills add Malommmm/cotouch` + `cotouch setup --target cursor` |
| **Google Antigravity / Gemini CLI** | ✅ | ✅ | — | `gemini extensions install https://github.com/Malommmm/cotouch.git` |
| **GitHub Copilot CLI** | ✅ | ✅ `mcp.json` | — | `copilot plugin install Malommmm/cotouch` |
| **Codex / OpenCode / CodeBuddy / Qoder** | ✅ | ✅ `.mcp.json` | — | `npx skills add Malommmm/cotouch` + `cotouch setup --target mcp` |
| **Git Pre-Commit &amp; Self-Hosted GitLab CI** | — | — | ✅ Blocks only `HIGH` breaks (`0/80` false blocks) | `cotouch setup --target git` or `cotouch check-diff --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict` |

> **Default mode needs zero docs**: `brief`, `route-map`, `shape-check`, `api-impact`, `trace`, `mesh`, and `query --writers` work out of the box on any bare repo with zero files written. Optional persistent rule docs &amp; CI gates (`docs/cotouch/`) are available below for high-stakes payment/order modules.
>
> **Browse &amp; Test Online via Glama MCP Directory**: You can also inspect `cotouch`'s 8 MCP tools (`cotouch_brief`, `cotouch_route_map`, `cotouch_shape_check`, `cotouch_api_impact`, `cotouch_trace`, `cotouch_writers`, `cotouch_check_diff`, `cotouch_verify`), check its quality score on the **[Glama MCP Server Listing](https://glama.ai/mcp/servers/Malommmm/cotouch)**, or test tool schemas online using **[MCP Inspector](https://glama.ai/mcp/inspector)**.

<details>
<summary><b>Optional: Standalone CLI, MCP Server &amp; Persistent Contract Gates (<code>docs/cotouch/</code>)</b></summary>

<br/>

- **Level 0 — Zero-Doc Guardrail *(Default, 0 Maintenance)***: Run `brief`, `query --writers`, `check-diff`, and `cotouch mcp` directly on any bare repository (pure Python stdlib by default; optionally `pip install "cotouch[ast]"` to auto-upgrade Java, TypeScript/TSX/Vue, and Go to full `tree-sitter` concrete syntax trees).
- **Level 1/2 — Optional Contract Docs &amp; CI Gates**: Curate `docs/cotouch/*.md` (`6–15` core nodes in Lite Mode, full coverage in Full Mode) + PR-safe `"structural"` JUnit/Pytest/Vitest gates + optional `.tla` formal state-machine specs for modules where silent rule drift is unacceptable.

You can also install `cotouch` as a global CLI (`uv tool install git+https://github.com/Malommmm/cotouch.git`) or run it directly from a clone against the bundled [`examples/demo-shop/`](examples/demo-shop/) showcase:

```bash
# One-shot Markdown guardrail brief (supports file, Class, Class#method, or file:line method slicing)
python scripts/cotouch_cli.py brief      --root examples/demo-shop OrderService#cancelOrder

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

# Knowledge hygiene & safe subtraction (decoupled working-agent flags + periodic Curator prune)
python scripts/cotouch_cli.py flag        --root <repo> --kind custom-factory --target src/api/factory.ts --note "Uses custom wrapper"
python scripts/cotouch_cli.py prune       --root <repo> [--retire flows/legacy.md]

# Optional: run as an 8-tool stdio MCP server (brief, route_map, shape_check, api_impact, trace, writers, check_diff, verify)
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
| **Python Backends &amp; Pure Vue 3 Frontends** | **Python** *(FastAPI / Flask / Django + SQLAlchemy via stdlib `ast`)*<br/>**Vue 3 + Vite** *(Vue Router, Pinia, TypeScript)* | **Validated Beta**<br/>*(benchmarked on `Netflix/dispatch` &amp; `vue-pure-admin`)* | FastAPI route &amp; SQLAlchemy table write channels; nested Vue Router → view lineage and Pinia store **normal component writers vs. route-guard / interceptor mutators**. |
| **Other Full-Stack &amp; Backend Frameworks** | **Next.js / Nuxt** *(Route Handlers, Prisma, Drizzle, Zod)* · **React** *(Zustand/Redux)* · **NestJS** · **Go** *(Gin/Chi)* | **Experimental**<br/>*(E2E test suite only)* | File-system &amp; controller routes, Prisma/Drizzle table reads/writes, Zustand/Redux store mutators, and cross-package `@/` imports. |
| **Monorepos &amp; Separated Dual Git Repos** | **Same-repo Monorepos** *(`JeecgBoot`, `apps/*`)* &amp; **Separated Frontend + Backend Git Repos** *(`ruoyi-vue-pro` + separated Vue 3 Admin UI repo, `mall` &harr; `mall-admin-web`)* | **Production** *(Java+Vue3/TS)* / **Beta** *(other stacks)* | Zero-flag bidirectional repo discovery (`--peer` optional), **3,155+ cross-repo HTTP bridges**, `RespVO/ReqVO` &harr; `.vue`/TS field drift checks (`FRONTEND_DTO_FIELD_UNSYNCED`), and dual-worktree `git diff` verification. |

> **When NOT to use it**: Pure algorithm scripts, tiny stateless CLI utilities, or non-code office folders (standalone financial Excel accounting, HR policies, or PMO schedules).

---

## Why `cotouch` Replaces a 4-Tool Patchwork (Compared Against High-Star Peers)

Until now, preventing omissions in a frontend–backend separated project forced teams to combine **four separate tools**—an AST indexer + a Git co-change script + an LLM architecture mapper + a prompt-only diff skill—and still miss cross-repo DTO field drift and `@Scheduled` table bypasses:

| Dimension | `codebase-memory-mcp` / `lzehrung/codegraph` | `GitNexus` *(1.6.12)* | `Understand-Anything` | `hilyfux/knowledge-graph` / Prompt `blast-radius` Skills | **`cotouch 3.0` *(Zero-Config · MIT)*** |
| --- | --- | --- | --- | --- | --- |
| **Core Mechanism &amp; Token Cost** | C / TS Tree-sitter + Hybrid LSP (**0 indexing tokens**) | Tree-sitter + LadybugDB (**0 indexing tokens**) | Multi-agent LLM scan &amp; `/understand-diff` (**burns heavy LLM tokens on initial scan**) | Bash+`jq` Git history (`hilyfux`) or pure LLM prompt chasing (`blast-radius`) | **Deterministic local Python stdlib + optional `tree-sitter` + Git hunk co-change (0 LLM tokens)** |
| **Commercial License** | **MIT** | ⚠️ **`PolyForm Noncommercial`** *(paid license required for company use)* | **MIT** | **MIT** | **✅ `MIT`** *(100% free for commercial &amp; internal GitLab repos)* |
| **Separated Dual Git Repos (`BE Repo` &harr; `FE Repo`) &amp; `DTO↔Vue` Field Drift** | ⚠️ Multi-folder symbol index, **no cross-language `RespVO` field &rarr; `.vue` template break check** | ❌ Single-repo AST focus; no `DTO↔Vue` field drift check | ❌ Single-repo LLM graph | ❌ Git co-change fails across **2 separate Git repos**; prompt-only skills guess | **✅ Zero-flag bidirectional pairing (`3,155` HTTP &amp; `3,410` DTO edges across `ruoyi-vue-pro` + separated Vue 3 Admin UI), dual-repo `git diff`, and `HIGH` `FRONTEND_DTO_FIELD_UNSYNCED`** |
| **DB Tables, `.sql` DDL &amp; MyBatis `.xml` / MBG `<resultMap>`** | ❌ **0 code→table links** across all 7 tested OSS repos; ~0% `.xml` recall | ❌ **No `Table` node in schema**; `.sql` &amp; `.xml` not ingested | ⚠️ High-level LLM summary nodes, not deterministic SQL/XML verification | ❌ Not parsed | **✅ `READS` / `WRITES` / `LOCKS_TABLE`, `.sql` DDL, `.xml` (>60% hit rate), plain MBG POJO `<resultMap>` &amp; `@Scheduled`/raw-SQL bypass separation** |
| **Invisible Channels** *(MQ DLX, Redis/TanStack Cache, Pinia Guards, RBAC, Locks)* | ❌ Misses MQ DLX, cache keys, store guards &amp; BE↔FE permissions | ⚠️ Has `Route` &amp; `Destination`, **no Cache, Store, Lock, or RBAC nodes** | ❌ Not deterministically modeled | ❌ Not modeled | **✅ RabbitMQ DLX/Kafka/Spring Events/Celery, Redis &amp; TanStack `queryKey`/SWR, Pinia/Composable ↔ Router Guard, `@PreAuthorize` ↔ `v-hasPermi`, Redisson/`@Lock4j`** |
| **Post-Edit `git diff` Gate &amp; Visual Lens** | CBM Lens UI; **no deterministic contract-break gate** (`1–3/10` caught, `6/6` false alarms) | `detect_changes` maps diff to call-graph `Process` flows | Visual dashboard + LLM `/understand-diff` (token cost per run) | Prompt-only checklist (non-deterministic) | **✅ 0-token `check-diff` (`0/80` false `--strict` blocks on real history; `10/10` single-repo + `5/5` dual-repo faults caught) + 5-Lane Blast-Radius HTML Lens** |

> **Best Pairing**: Use **[Serena](https://github.com/oraios/serena)** (LSP) for compiler-exact symbol renaming or **`codebase-memory-mcp`** for 150-language C/C++/Rust symbol lookup, and use **`cotouch`** for **full-stack pre-edit blast radius, hidden table/store/MQ/cache channels, and cross-repo `check-diff` contract gates**.

### Real-Repository &amp; Separated Dual-Repo Evidence (100% Reproducible)

1. **Separated Dual-Repo Full-Stack Benchmark (`macrozheng/mall` + `mall-admin-web` &amp; `YunaiV/ruoyi-vue-pro` + Official Separated Vue 3 Admin UI, 13,619+ files)** — [`benchmarks/run_dual_repo_benchmark.py`](benchmarks/run_dual_repo_benchmark.py) ([`results/dual-repo-benchmark.json`](benchmarks/results/dual-repo-benchmark.json), frozen `v3.1.0` `SHA-256: ac8a399b34d5...`):
   - **Zero-Flag Auto-Pairing &amp; Sub-Second Audit**: Automatically pairs `mall` &harr; `mall-admin-web` (**`0.28s`** warm cache, `145` cross-repo HTTP edges, `154` DTO edges, `51` endpoints verified by `shape-check` with **`0` `HIGH` false blocks**, `orderDetail.vue → oms_order` traced in **4 hops**) and `ruoyi-vue-pro` &harr; its separated Vue 3 Admin UI repo (**`0.76s`** warm cache across **13,619 files**, **`3,155` cross-repo HTTP edges**, **`3,410` DTO contract edges**, `1,481` RBAC channels, `api-impact /admin-api/pay/order/submit` in **`0.43s`** pinning `PayOrderExpireJob` &amp; `PayNotifyJob`).
   - **Bidirectional Penetration**: Running `cotouch brief src/views/oms/order/orderDetail.vue` *inside the frontend repo* penetrates across HTTP into the backend repo to flag **`db:table:oms_order`**, **`@Scheduled OrderTimeOutCancelTask`**, and **RabbitMQ `CancelOrderReceiver`**; running `cotouch brief UserRespVO` *inside the backend repo* directly flags `admin:api/system/user/index.ts` and `admin:views/system/user/index.vue`.
   - **Adversarial Dual-Repo Faults &amp; Synchronized Controls**: **`5 / 5` (`100%`) cross-repo faults caught** (renaming `OmsOrder.payType` flags `orderDetail.vue` &amp; `order/index.vue`; adding `@NotBlank receiverEmail` on `OmsReceiverInfoParam` flags `orderDetail.vue`; renaming `/update/close` flags `apis/order.ts`; renaming `UserRespVO.nickname` flags `api/system/user/index.ts`; changing `@PreAuthorize('system:user:create')` flags `views/system/user/index.vue`) and **`0 / 4` (`0.0%`) false alarms** when edits are synchronized across both Git worktrees.
2. **Real-Repo Historical Replay Audit on `macrozheng/mall` (625 files) &amp; `dromara/RuoYi-Vue-Plus` (731 files)** — [`benchmarks/run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py) ([`results/real-repo-audit.json`](benchmarks/results/real-repo-audit.json)):
   - **80 Consecutive Real Merged Commits (`40` `mall` + `40` `RuoYi-Vue-Plus`)**: **`0 / 80` (`0.0%`) false `--strict` blocks**, and only **`2 / 80` (`2.5%`) non-blocking `MEDIUM` reminders** (both on genuine shared-cache / workflow-event edits; **`0` false warnings** on pure `log.error` / `log.info` commits `91a71f5c` &amp; `42b5dd19`).
   - **13 Real-Repo Adversarial Faults &amp; Benign Controls**: **`6 / 6` (`100%`) real faults caught** (unbound `PortalOrderDao` method, plain MyBatis-Generator `OmsOrder` field missing from `OmsOrderMapper.xml` `<resultMap>`, `mall.sql` column missing from `OmsOrder`, `cancelOrder` status write bypassing `OrderTimeOutCancelTask`, RabbitMQ DLX `CancelOrderSender → CancelOrderReceiver`, and `RuoYi-Vue-Plus` `sys_oss_config` cache drift) with **`0 / 7` (`0.0%`) false alarms** on trailing inline comments (`setStatus(4); // closed`), own-line comments, blank lines, read-only queries, inline `// cotouch-ack`, and log-only commits.
3. **Controlled 10-Fault + 6-Clean-Edit Cross-Layer Matrix** — [`benchmarks/run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py):

| Verification Method | Cross-Layer Bugs Caught *(out of 10)* | False Alarms on Clean Edits *(out of 6)* | Why |
| --- | :---: | :---: | --- |
| **Compiler &amp; Type Check** *(`javac` / `tsc` / SQL / XML syntax)* | `0 / 10` | `0 / 6` | Every file is valid inside its own language; only cross-layer contracts broke. |
| **1-Hop Static `import` Guard** | `2 / 10` | `6 / 6` *(100% false alarms)* | Misses all 8 non-`import` channels (`.xml`, `.sql`, cron table bypass, HTTP, MQ, Redis, RBAC) and cries wolf on benign edits. |
| **`codebase-memory-mcp 0.12.1`** *(Call Graph / Full Tree-sitter Graph 1-hop)* | `1–3 / 10` | `6 / 6` *(100% false alarms)* | Cannot link `.java ↔ .xml`, `.sql ↔ DO`, table writers, MQ queues, or BE↔FE permissions; alerts even on comment &amp; read-only edits. |
| **`cotouch check-diff` *(Zero-Config)*** | **`10 / 10`** *(exact missing file)* | **`0 / 6` *(0 false alarms)*** | Checks concrete cross-layer contracts &amp; cancels comment/log/read-only edits so clean work stays silent. |

### Real Examples Caught Automatically Across 7 Public Repositories (0 Config, 0 Docs Written)

- **[`elunez/eladmin`](https://github.com/elunez/eladmin) *(21k+★ Spring Boot + JPA + Redis + RBAC — Fresh `v2.9` Frozen Blind Holdout)***: With `engine/cotouch/*.py` frozen before first clone (`SHA-256: 7b8bf5cb6360...`), warm scan takes **0.11s** (138 endpoints, 45 JPA/SQL tables, 59 `@PreAuthorize` channels, 9 Redis cache channels), beating both `untyped_import` and `codebase-memory-mcp` across every static `R@10 / R@38 / R@71` and reaching **`47.22%` focused `R@10`** (`vs 43.33%` `import + Git history`, **`67.50%` `R@71`** `vs 56.18%`).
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
| **Java / Kotlin + Spring MVC** | **Structural (`EXTRACTED`)** | Balanced-delimiter annotation parser (`@RequestMapping` arrays, method attributes, comment stripping; excludes `@ControllerAdvice`), package/import-disambiguated full-type graph (`Controller`, `Service`, `Component/Rule/Guard`, `ReqVO/RespVO/DTO`, `DO/Entity`, `Convert`, `Enum`, `Mapper`, `Job`), `@TableName` / `@TableField` bindings, direct ORM &amp; collaborator method-call write/read separation, and sink-scoped raw SQL (`JdbcTemplate` text blocks, `EntityManager.createNativeQuery`, `@Select/@Update/@Insert/@Delete/@Query`). |
| **MyBatis Mapper XML & SQL DDL** | **Structural (`EXTRACTED`)** | Natural-version-ordered DDL replay (`CREATE`, `ALTER ADD/DROP/RENAME COLUMN`, `DROP TABLE/VIEW`), `<resultMap>` column-property bindings, `<include refid>` resolution, and statement-level **`READS_TABLE` vs `WRITES_TABLE` vs `LOCKS_TABLE`** separation. |
| **Python (`ast` Stdlib: FastAPI / Flask / Django)** | **Structural (`EXTRACTED`)** | Python stdlib `ast` parsing for `APIRouter`/`Blueprint`/Django routes, SQLAlchemy/SQLModel/Django ORM models (`Column` overrides & `Meta.db_table`), Pydantic/dataclass/TypedDict fields, function-level symbol call slicing, relative module imports, and AST-level ORM & `execute(text(...))` `READS_TABLE` vs `WRITES_TABLE` calls. |
| **Frontend, Next.js/Nuxt, Monorepo & TS ORMs** | **Structural + Heuristic (`EXTRACTED` / `INFERRED`)** | Vue Router (nested `children` balanced-brace walker), React Router `<Route>`, Next.js App/Pages Router (`page.tsx` + `route.ts` HTTP verbs) & Nuxt `pages/` + `server/api/`, Pinia/Zustand/Redux stores (`READS_STORE` vs `WRITES_STORE`), Prisma (`@@map` reads/writes) & Drizzle (`pgTable`/`mysqlTable` columns & reads/writes), TS interfaces + Zod `z.object` fields, monorepo `@/` alias imports, and `CALLS_HTTP` edges. |
| **Go (`Gin` / `Chi` / `net/http`)** | **Heuristic (`INFERRED`)** | Route handlers and embedded SQL `READS_TABLE` / `WRITES_TABLE` references. |
| **TLA+ Formal Models (`.tla`)** | **Structural (`EXTRACTED`)** | Module symbols & `Inv_*` safety invariants anchored via `@tla-spec:Model.tla#Inv_*`, auto-escalating future edits to `T2`. |

</details>

---

## How `cotouch` Relates to Other Tools &amp; Inspirations

- **Complementary to LSP / [Serena](https://github.com/oraios/serena) &amp; [Graphify](https://github.com/Graphify-Labs/graphify)**: Use LSP tools for compiler-exact symbol renaming and Graphify for broad ~40-language multimodal codebase onboarding. Use `cotouch` right before editing data-touching code when you need **table/store write channels, `@Scheduled` / listener bypass detection, MyBatis `.xml` &amp; DTO field lineage, or optional CI contract gates** with zero runtime dependencies.
- **Acknowledgments**: Inspired by **[Graphify](https://github.com/Graphify-Labs/graphify)** *(deterministic local graphs over vector stores &amp; zero-CDN HTML explorer; `cotouch` is an independent clean-room Python stdlib implementation)*, **[TLA+ (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *(feeding extracted table write/bypass channels into formal state-machine `Next` specs)*, **[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *(CLI-first multi-agent Skill packaging)*, **[Obsidian](https://obsidian.md/)** *(plain `[[wikilink]]` Markdown)*, and **[Andrej Karpathy's LLM Coding Guidelines](https://x.com/karpathy/status/2015883857489522876)**.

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
