---
name: cotouch
description: >-
  Automatic zero-LLM-token cross-layer blast radius and omission guardrail for
  backend/frontend/multi-repo projects (Spring/MyBatis/JPA, Python/FastAPI, Go,
  Vue/React/uni-app/Pinia/Zustand). Trigger automatically — even if the user never
  mentions `cotouch` — whenever asked to modify, rename, or delete a service,
  controller, HTTP API route, DTO/VO, MyBatis XML, DB table, SQL migration, `.proto`,
  or frontend store/page; when locating unfamiliar business logic or error codes
  ("哪里在改这张表", "改这个字段会影响哪", "帮我找下订单取消代码在哪", "检查有没有漏改");
  or right before finishing code edits (`check-diff`). Also invoke directly via
  `/cotouch` to cold-start a repo, verify activation, or auto-route.
---

# cotouch

Zero-dependency local impact & cross-layer omission guardrail (`0` LLM tokens, pure Python 3.10+ stdlib, single-file `.git/cotouch.sqlite`, strict `root-only` default scope).

## 1. CLI Resolution & Cold Start

Resolve `<cotouch>` in priority order: `1. cotouch` (PyPI `uv tool install cotouch` / `pip install cotouch`) → `2. python <plugin-root>/scripts/cotouch_cli.py` (plugin/clone) → `3. uvx cotouch` (`skills.sh` zero-install fallback).

- **Cold-start / First run in a repo** (when `.git/cotouch.sqlite` is absent or user runs `/cotouch` to verify activation):
  ```bash
  <cotouch> setup --root <repo> [--peer <explicit-sibling-repo>]
  ```
  Runs a ~1–5s local scan into `.git/cotouch.sqlite` (`0` tracked docs written), wires IDE hooks / 5-line `always_on` rules / MCP / Git hooks, and prints a 4-line activation receipt. Default scope is strictly `root-only`; pass `--peer ../frontend` (or `--discover-peers` when explicitly requested by the user) to link separated sibling repos.
- **Zero-memorization single entry (`/cotouch [anything]`)**:
  ```bash
  <cotouch> auto --root <repo> [file | Class#method | "POST /api/..." | table | "natural-language query"]
  ```
  Uncommitted edits → `check-diff`; clean tree → `shape-check`; file/symbol/route/table → `brief`; natural-language / Chinese / error code → `locate`.

## 2. Daily Core 3 (Zero-Setup Level-0 Default — No `docs/cotouch/` Needed)

Whenever exploring, editing, or finishing changes to a service, mapper, DB table, SQL migration, DTO/VO, HTTP route, `.proto`, or frontend store/view — **run this 3-step loop silently without waiting to be asked**:

1. **`locate` — Cold-start discovery (when exact filenames are unknown)**:
   ```bash
   <cotouch> locate --root <repo> "<natural-language task / Chinese or English concept / error code>"
   ```
2. **`brief` — Pre-edit blast radius (`file`, `Class#method`, `file:line`, `"POST /api/..."`, table, or store)**:
   ```bash
   <cotouch> brief --root <repo> "<target>"
   ```
   Inspect **Decision Gate** (`ALLOW`/`WARN`/`HOLD`), `Must-Check Coupled Files` (`[EXACT]`/`[INFERRED]`/`[HEURISTIC]`: MyBatis `.xml`, DTOs, Spring AOP, `@Scheduled`/`@Async`/`afterCommit`/MQ/route-guard bypass writers, rare `unmodeledBridgeTerms`), **`Sibling Override & Pattern Asymmetry Matrix`** (unfolded minority/legacy subclasses), **`Multi-Read / Snapshot Projections`**, **`Affected Tests`**, **`WHY Context`**, and **`blindSpots`**.
3. **`check-diff` — Post-edit omission gate (run right before declaring done)**:
   ```bash
   <cotouch> check-diff --root <repo>
   ```
   Fix all deterministic **`HIGH`** breaks (`FRONTEND_DTO_FIELD_UNSYNCED`, `BREAKING_API_ROUTE_CHANGE`, `FRONTEND_ENDPOINT_ORPHANED`, `ENTITY_FIELD_UNSYNCED`, `DDL_COLUMN_UNSYNCED`, `UNBOUND_MAPPER_XML_METHOD`, `XML_INCLUDE_COLUMN_UNSYNCED`, `MAPSTRUCT_MAPPING_BROKEN`, `STORE_MEMBER_REMOVED`, `PERMISSION_CODE_UNSYNCED`, `AOP_ANNOTATION_REMOVED`, `PROTO_CONTRACT_BREAKING_CHANGE`, plus opt-in strict `COUPLED_TRIPLET_UNSYNCED`); review **`MEDIUM`** reminders (`SIBLING_OVERRIDE_ASYMMETRY`, `SIBLING_IMPL_PATTERN_ASYMMETRY`, `ENUM_DISPATCH_COVERAGE_GAP`, `ENUM_FRONTEND_GATE_UNTOUCHED`, `JACKSON_FORMAT_DESERIALIZER_CONFLICT`, `JACKSON_FORMAT_SERIALIZER_CONFLICT`, `SEQUENTIAL_WRITE_VERSION_DRIFT`, `NARROW_CALL_GUARD_SUBSET`, `LEGACY_STATUS_PREDICATE`, `TELEPORT_STATIC_ZINDEX`, `DEPRECATED_ENDPOINT_PROJECTION_HINT`, `COUPLED_TRIPLET_READONLY_PEER`, `READONLY_SIBLING_LAG_OVERLAP`; use `// cotouch-ack: <Target>` if verified intentional).

## 3. Targeted Queries & Honest Static Boundaries (`blindSpots`)

```bash
<cotouch> query  --root <repo> --writers <table | store | cache | event | lock | perm>
<cotouch> query  --root <repo> --field <[TableOrClass.]field_name>
<cotouch> search --root <repo> --terms <rare_code_or_key> [--exclude <seen_file>] [--expand-bridges]
<cotouch> export --root <repo> [--diff | --focus <target>] --out <scratch>/graph.html
```

- **`blindSpots` Handoff Rule**: Whenever output contains `blindSpots` (`RAW_RESPONSE_WRAPPER`, `LOW_FE_EXTRACTION`, `AMBIGUOUS_MULTI_BACKEND_ROUTE`, `UNMODELED_BRIDGE_TERMS`, `NO_STATIC_GRAPH_EDGES`), **never treat `0` static findings as clean** — directly read the 1–2 named files or `heuristicFrontendCandidates`.
- **Optional `docs/cotouch/` Governance (5% Core Domains)**: Never scaffold `docs/cotouch/` unless explicitly asked. If `docs/cotouch/_meta/project-profile.json` exists in `<repo>`, also run `<cotouch> triage --root <repo>` before edits and `<cotouch> verify --root <repo> --strict-100` after edits (use `cotouch-curate` for initialization, watermarks, and pruning; use `cotouch-audit` for whole-repo Day-1 `route-map`/`shape-check`/`mesh` audits).

Docs: [Zero-Config Guide](https://github.com/Malommmm/cotouch/blob/main/docs/guide-zero-config.md) · [Error Codes](https://github.com/Malommmm/cotouch/blob/main/references/error-codes.md) · [Level-1/2 Governance Vault](https://github.com/Malommmm/cotouch/blob/main/docs/governance-vault.md)
