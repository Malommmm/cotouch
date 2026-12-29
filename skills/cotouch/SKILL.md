---
name: cotouch
description: >-
  100% offline native Rust cross-layer contract verifier, giant-page slicer, and
  compaction-immune MCP guardrail (Rust/Axum/SQLx/Tauri, Java/Kotlin Spring/MyBatis/JPA,
  Python FastAPI/SQLAlchemy, Go web/GORM/gRPC, Vue/Svelte/React/Next.js/Prisma/Drizzle/Zod/uni-app).
  Use BEFORE reading >300-line UI pages (`cotouch_slice`), BEFORE editing cross-layer
  APIs/DTOs/SQL/Tauri commands (`cotouch_brief`), AFTER edits (`cotouch_check`),
  when reading the `[cotouch ledger]` compaction-proof footer, or when tracking
  human-confirmed requirement evolution (`cotouch_timeline`).
---

# cotouch (v5)

100% offline native Rust engine (`0` LLM calls, zero outbound network traffic, single `.git/cotouch.sqlite`, strict `root-only` default scope).

## 1. CLI & MCP Resolution

Use `cotouch` installed via `pip install cotouch` (`maturin` native binary wheel) or `npx cotouch` (`@cotouch/cli-*` platform package). MCP stdio server runs as:

```bash
cotouch mcp [--peer <alias>=<path>]
```

Default scope is strictly `root-only`. Never traverse parent or sibling repos unless explicit `--peer` paths are authorized.

## 2. Core Workflow (5 MCP Tools / CLI Equivalents)

1. **`cotouch_slice` — Full-Page Skeleton + Slice BEFORE reading `>300`-line UI pages**
   ```bash
   cotouch slice <file>[:selector] [--max-hops 2]
   ```
   Returns a compact (`<=85`-line) Full-Page Structural Skeleton TOC plus 1–2 hop field-sensitive coupled regions, contracts, and active requirements for Vue, Svelte 4/5 Runes, React/TSX, and uni-app SFCs. Use it instead of dumping whole multi-thousand-line pages into context.

2. **`cotouch_brief` — Pre-edit blast radius**
   ```bash
   cotouch brief "<file | endpoint | Tauri command | table | NL/Chinese query>" [--to <dest>]
   ```
   Surfaces cross-layer PPR+BM25 coupled files, same-table bypass writers, affected tests, active requirement reminders, and optional shortest path traces.

3. **`cotouch_check` — Post-edit deterministic omission gate**
   ```bash
   cotouch check [--all] [--base <ref>] [--strict]
   ```
   - Fix every deterministic **`HIGH`** break before handoff (`TAURI_ARG_MISMATCH`, `FE_ORPHAN_API`, `DTO_FIELD_MISSING`, `SQLX_SCHEMA_DRIFT`, `UNBOUND_MAPPER_XML_METHOD`, `DDL_COLUMN_UNSYNCED`, `ENTITY_FIELD_UNSYNCED`, `STORE_MEMBER_MISSING`, `PERMISSION_CODE_UNSYNCED`, `SERVER_ACTION_BROKEN`).
   - Review **`MEDIUM`** advisories (`BYPASS_WRITER_UNTOUCHED`, `ENUM_CONSUMER_UNTOUCHED`, `STORE_BYPASS_MUTATOR_UNTOUCHED`, `EVENT_CONSUMER_UNTOUCHED`, `CACHE_CHANNEL_UNTOUCHED`, `SIBLING_OVERRIDE_ASYMMETRY`, `COHORT_AUTH_ASYMMETRY`, `SPRING_PROXY_SELF_INVOCATION`, `LOMBOK_BOOLEAN_IS_WIRE_DRIFT`, `JACKSON_FORMAT_CONFLICT`, `JS_PRECISION_LOSS_RISK`, `COCHANGE_REMINDER`). Silence verified intentional skips with `// cotouch-ack: <Target>` (`# cotouch-ack:` in Python/YAML, `-- cotouch-ack:` in SQL).

4. **`cotouch_status` & `[cotouch ledger]` — Compaction-proof safety footer**
   ```bash
   cotouch status
   ```
   Every MCP tool call and `SessionStart(compact)` / `Stop` hook appends `[cotouch ledger]` summarizing touched files, active `HIGH` breaks, `MEDIUM` reminders, and linked requirements. Re-read `[cotouch ledger]` immediately after context compaction and never declare done while `[!] HIGH` items remain unresolved.

5. **`cotouch_timeline` — Human-confirmed requirement evolution**
   ```bash
   cotouch timeline [list | add | bind | history | --export <path>]
   ```
   Tracks versioned business rules anchored to code files/regions (`ACTIVE` / `SUPERSEDED`). Only record requirements explicitly confirmed by the user — never fabricate or infer rules without confirmation.

## 3. Setup & Offline Export

```bash
cotouch demo                    # zero-pollution sandbox walkthrough
cotouch setup [--peer <path>]   # wire IDE MCP, 4-line always_on rule, Claude hooks & Git pre-commit
cotouch export --checklist --out <scratch>/graph.html
```

Docs: [Zero-Config Guide](https://github.com/Malommmm/cotouch/blob/main/docs/guide-zero-config.md) · [Error Codes](https://github.com/Malommmm/cotouch/blob/main/references/error-codes.md) · [Benchmarks](https://github.com/Malommmm/cotouch/blob/main/benchmarks/README.md)
