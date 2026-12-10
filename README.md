<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="cotouch logo"/>
</p>

<h1 align="center">cotouch</h1>

<p align="center">
  <b>Cut "fix one place, forget three" omissions when AI edits multi-layer codebases.</b>
  <br/>
  Before AI touches a service, mapper, DB table, or frontend store, check who else mutates the same data—including <code>@Scheduled</code> jobs, event listeners, raw SQL, MyBatis XMLs, and route-guard bypasses—with zero setup and zero dependencies.
</p>

<p align="center">
  <a href="README.md"><b>English</b></a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/cotouch/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License: Apache-2.0"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
</p>

---

## The Pain Point: Why AI Edits Pass Tests and Break in Production

When you ask an AI coding agent to *"add a new order status"* or *"change how user sessions work"*, it quickly edits the file you pointed to—and misses the **hidden writers touching the exact same table or store** with zero `import` link to that file:

| Without `cotouch` (`grep` / call graph only) | With `cotouch` (`0.4s` pre-edit check, 0 setup) |
| --- | --- |
| AI edits `OmsPortalOrderServiceImpl` and calls it done. That night, an unimported **`@Scheduled` timeout job (`OrderTimeOutCancelTask`)**, a **RabbitMQ consumer (`CancelOrderReceiver`)**, a **back-office admin service (`OmsOrderServiceImpl`)**, or a second **MyBatis `.xml`** overwrites the new `oms_order` state—or a frontend **Vue route guard** silently resets your Pinia store. | Before touching code, AI gets a **Must-Check Top-10** list with every coupled DTO, `.xml` mapper, and **same-table / same-store bypass writer** pinned right at the top—in plain English, with generated `*Example` boilerplate and read-only `select*` calls filtered out. |

`cotouch` gives coding agents the four cross-layer checks that `grep` and generic AST call graphs miss:
1. **One-Screen Pre-Edit Checklist (`brief` &amp; Zero-Turn `PreToolUse` Hook)** — runs in **0.11s–0.43s** warm cache on **any bare repository** (zero files written): traces **upstream execution entrypoints** (`HTTP` routes, UI routes, `@RabbitListener` / MQ consumers, `@Scheduled` jobs) down to the exact sliced `Class#method`, pairs interfaces, DTOs, and MyBatis `.xml` files, pins up to 3 high-confidence same-table/store bypass writers into **Must-Check**, and folds repetitive strategy classes into one line.
2. **Two-Tier Post-Edit Contract &amp; Co-Change Guard (`check-diff`)** — inspects `git diff` right after AI edits (cancelling out trailing comments, whitespace, and pure `log.*`/`console.*` edits) and strictly separates:
   - **`HIGH` Deterministic Contract Breaks *(Safe to Block in `--strict` Pre-Commit &amp; GitLab MR — `0 / 80` False Blocks on Real History)***: unbound MyBatis `Mapper → .xml` methods, `.sql` DDL ↔ Entity (including plain MyBatis-Generator POJOs without `@TableName`) ↔ explicit `<resultMap>` column drift, removed/renamed backend HTTP routes breaking frontend callers, and unsynced Backend `@PreAuthorize`/`@SaCheckPermission` ↔ Frontend `v-hasPermi`/`v-auth` permission codes.
   - **`MEDIUM` Non-Blocking Co-Change Reminders *(Never Block `--strict` · Suppress Inline via `// cotouch-ack: <Target>`)***: untouched `@Scheduled` / MQ / route-guard bypass writers on the same table or store, untouched `Enum` jobs, and shared Event/MQ or Redis/TanStack cache peers.
3. **Table, Store &amp; Invisible-Channel Audit (`query --writers`)** — lists every writer or peer of a DB table, Pinia/Zustand/Composable/Atom store, RabbitMQ DLX/Kafka/Spring event, Redis/TanStack Query cache key, Redisson/`@Lock4j` lock, or RBAC permission code—without getting fooled by SQL words inside log strings.
4. **Optional Contract-Drift Docs &amp; &lt;1s CI Gates (`docs/cotouch/`)** — for high-stakes payment or order modules, keep confirmed product rules in plain Markdown alongside PR-safe **JUnit 5**, **Pytest**, and **Node/Vitest** checks.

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

# Or direct Git clone (no Node.js required):
git clone https://github.com/Malommmm/cotouch.git ~/.claude/skills/cotouch          # Claude Code
git clone https://github.com/Malommmm/cotouch.git ~/.agents/skills/cotouch          # Codex / Cursor
git clone https://github.com/Malommmm/cotouch.git ~/.gemini/config/plugins/cotouch  # Google Antigravity
gemini extensions install https://github.com/Malommmm/cotouch.git                      # Gemini CLI
```

### 2. Talk to your agent in plain language

Once installed, your agent automatically runs the underlying engine whenever you ask:

| What you want | What to say to your agent |
| --- | --- |
| **Day-1 pre-edit blast radius** *(supports method-level `Class#method` / `file:line`)* | *"Use `cotouch` to check what tables, async jobs, MQ/cache channels, or frontend pages are coupled to `OrderService#cancelOrder` before editing."* |
| **Post-edit omission check** *(0 LLM tokens)* | *"Run `cotouch check-diff` on my uncommitted changes to verify no Mapper XML, bypass job, cache evictor, or DTO was missed."* |
| **Zero-turn automatic guardrails** | *"Run `cotouch setup` so my editor and Git pre-commit automatically check cross-layer contracts before &amp; after edits."* |
| **Bootstrap a persistent project graph &amp; CI gate** | *"Run `cotouch` on this project—check if a graph is worth building, draft the nodes, and set up a PR-safe watermark gate."* |

### Supported AI Coding Tools &amp; CI Environments

| Environment | Skill | MCP (`4` Tools) | Auto-Hooks / Gate | One-Command Setup |
| --- | :---: | :---: | :---: | --- |
| **Claude Code** | ✅ | ✅ | ✅ `PreToolUse` + `PostToolUse` | `npx skills add Malommmm/cotouch` + `cotouch setup` |
| **Cursor / Windsurf** | ✅ | ✅ `.cursor/mcp.json` | — | `npx skills add Malommmm/cotouch` + `cotouch setup --target cursor` |
| **Google Antigravity / Gemini CLI** | ✅ | ✅ | — | `gemini extensions install https://github.com/Malommmm/cotouch.git` |
| **Codex / OpenCode / CodeBuddy / Qoder** | ✅ | ✅ `.mcp.json` | — | `npx skills add Malommmm/cotouch` + `cotouch setup --target mcp` |
| **Git Pre-Commit &amp; Self-Hosted GitLab CI** | — | — | ✅ Blocks only `HIGH` breaks (`0/80` false blocks) | `cotouch setup --target git` or `cotouch check-diff --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict` |

> **Default mode needs zero docs**: `brief` and `query --writers` work out of the box on any bare repo with zero files written. Optional persistent rule docs &amp; CI gates (`docs/cotouch/`) are available below for high-stakes payment/order modules.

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

# Optional: run as a thin 4-tool stdio MCP server (brief, writers, check_diff, verify)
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
| **Monorepos &amp; Split Frontend/Backend Repos** | **Same-repo Monorepos** *(`jeecg-boot` + `jeecgboot-vue3`, `apps/*`)* &amp; **Split Repos** *(backend + read-only `-web` sibling)* | **Production** *(Java+Vue3)* / **Beta** *(other stacks)* | Gateway-prefix stripping to connect frontend `CALLS_HTTP` calls onto backend endpoints and DB tables, plus PR-safe `"structural"` CI watermarks. |

> **When NOT to use it**: Pure algorithm scripts, tiny stateless CLI utilities, or non-code office folders (standalone financial Excel accounting, HR policies, or PMO schedules).

---

## Why `cotouch`? (Real Advantages Tested on 7 Open-Source Projects)

When AI modifies a multi-layer project, most bugs don't happen inside the file you asked it to edit—they happen in the **hidden places touching the same data**. Here is how `cotouch` compares—and pairs—with high-star code-intelligence tools:

| Dimension | `grep` / `rg` | `codebase-memory-mcp` *(0.12.1)* | `GitNexus` *(1.6.12)* | `Serena` *(LSP)* / `Graphify` | **`cotouch 2.9.0` *(Zero-Config)*** |
| --- | --- | --- | --- | --- | --- |
| **Best Role in Your Stack** | Exact text lookup | 150+ language fast structural call/usage map | 18-language call chains, HTTP routes &amp; execution `Process` clusters | **Serena**: compiler-exact rename/refs<br/>**Graphify**: 20+ lang multimodal repo onboarding | **Pre-edit data/channel blast radius &amp; post-edit cross-layer contract guard** *(pairs cleanly with Serena / Graphify)* |
| **License for Commercial / Company Repos** | OSS | OSS | ⚠️ **`PolyForm Noncommercial 1.0.0`** *(commercial / internal company use requires paid license)* | `GPL-3.0` *(Serena)* / `Apache-2.0` *(Graphify)* | **✅ `Apache-2.0`** *(100% free for commercial &amp; internal company GitLab repos)* |
| **DB Tables, `.sql` DDL &amp; MyBatis `.xml` / MBG `<resultMap>`** | ❌ Text only; fooled by log strings | ❌ **0 code→table links** across all 7 tested OSS repos; ~0% `.xml` recall | ❌ **No `Table` node in schema**; `.sql` &amp; `.xml` not ingested | ❌ Symbol/AST level only | **✅ `READS` / `WRITES` / `LOCKS_TABLE`, `.sql` DDL, `.xml` (>60% hit rate), plain MBG POJO `<resultMap>` binding &amp; `@Scheduled`/raw-SQL bypass separation** |
| **Invisible Channels** *(MQ DLX, Redis/TanStack Cache, Pinia/Composable Guards, RBAC, Locks)* | ❌ No `import` link | ❌ Misses MQ DLX, cache keys, store guards &amp; BE↔FE permissions | ⚠️ Has `Route` &amp; broker `Destination`, **no Cache, Store, Lock, or RBAC nodes** | ❌ Not modeled | **✅ RabbitMQ DLX/Kafka/Spring Events/Celery, Redis &amp; TanStack `queryKey`/SWR, Pinia/Composable/Atom ↔ Router Guard, `@PreAuthorize`/`@SaCheckPermission` ↔ `v-hasPermi`/`v-auth`, Redisson/`@Lock4j`** |
| **Post-Edit `git diff` Safety Check** | ❌ None | ❌ None | `detect_changes` maps diff to touched call-graph `Process` flows | ❌ None | **✅ Two-tier `check-diff`**: `HIGH` blocks broken `.xml`/DDL/`<resultMap>`/HTTP/RBAC contracts (**`0/80` false blocks** on real history); `MEDIUM` reminds on bypasses (`// cotouch-ack`) |
| **Install Weight &amp; Telemetry** | 0 deps | Native binary + index DB | `230 MB` unpacked + `node-gyp` C++ build + `@scarf/scarf` telemetry | LSP server / Python `tree-sitter` | **✅ 0 required packages** *(pure Python 3.10+ stdlib + optional `cotouch[ast]`)* · **0 telemetry** · **0.11s–0.43s** warm cache |

### Real-Repository &amp; Controlled Omission Evidence (100% Reproducible)

1. **Real-Repo Audit on `macrozheng/mall` (625 files) &amp; `dromara/RuoYi-Vue-Plus` (731 files)** — [`benchmarks/run_real_repo_audit.py`](benchmarks/run_real_repo_audit.py) ([`results/real-repo-audit.json`](benchmarks/results/real-repo-audit.json)):
   - **80 Consecutive Real Merged Commits (`40` `mall` + `40` `RuoYi-Vue-Plus`)**: **`0 / 80` (`0.0%`) false `--strict` blocks**, and only **`2 / 80` (`2.5%`) non-blocking `MEDIUM` reminders** (both on genuine shared-cache / workflow-event edits; **`0` false warnings** on pure `log.error` / `log.info` commits `91a71f5c` &amp; `42b5dd19`).
   - **13 Real-Repo Adversarial Faults &amp; Benign Controls**: **`6 / 6` (`100%`) real faults caught** (unbound `PortalOrderDao` method, plain MyBatis-Generator `OmsOrder` field missing from `OmsOrderMapper.xml` `<resultMap>`, `mall.sql` column missing from `OmsOrder`, `cancelOrder` status write bypassing `OrderTimeOutCancelTask`, RabbitMQ DLX `CancelOrderSender → CancelOrderReceiver`, and `RuoYi-Vue-Plus` `sys_oss_config` cache drift) with **`0 / 7` (`0.0%`) false alarms** on trailing inline comments (`setStatus(4); // closed`), own-line comments, blank lines, read-only queries, inline `// cotouch-ack`, and log-only commits.
2. **Controlled 10-Fault + 6-Clean-Edit Cross-Layer Matrix** — [`benchmarks/run_omission_benchmark.py`](benchmarks/run_omission_benchmark.py):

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
- `SKILL.md`, `skills/cotouch/SKILL.md` & `references/` — Agent Skill workflow, [profile reference](references/profile-reference.md), [error-code manual](references/error-codes.md), [node templates](references/node-templates-and-anchors.md), and [subagent delegation protocol](references/delegation-protocol.md).
- `plugin.json`, `.claude-plugin/`, `.codex-plugin/`, `gemini-extension.json` — Root plugin manifests across AI coding assistants.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & 4-stack E2E suite (`python tests/test_engine.py -v`).

## Contributing & License

Contributions, worked examples, and language-scanner improvements are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).
