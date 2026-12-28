# cotouch v5 — Step 0 Spike & Milestone 1 (Giant-Page Skeleton Slicer, Universal MCP Ledger, Timeline & TS/Vue/React + Rust/Tauri MVP) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove out the local Rust static toolchain on branch `v5` (Step 0) and deliver the complete `cotouch v5` Milestone 1 vertical MVP (`crates/cotouch-core` + `crates/cotouch-cli`): `<30ms` 3,000+ line Full-Page Structural Skeleton + 2-hop field-sensitive slicing (`cotouch slice`), universal `<180-token` MCP-response-piggybacked compaction ledger (zero `--ack` bureaucracy), repo-external `~/.cotouch/ledgers/<repo_id>/timeline.jsonl` requirement timeline, 100% read-only bare `cotouch` CLI, and `<500 LOC` modular extractors for `TS/JS + Vue 2/3 + React/TSX` and `Rust (Tauri / Axum / SQLx)`.

**Architecture:** A two-crate Rust workspace (`cotouch-core` library + `cotouch-cli` binary) indexes strongly-typed CPG rows into `.git/cotouch.sqlite` (Schema v5 with SQLite `CHECK` enums and FTS5 `lex_fts`) while persisting human-confirmed requirement timelines outside the working tree under `~/.cotouch/ledgers/<repo_id>/timeline.jsonl`. Language support is decomposed into isolated `<500 LOC` `LanguageExtractor` plugin modules (`ts_resolver`, `ts_contracts`, `sfc_vue`, `rust_tauri`, `rust_axum_sqlx`), paired with `slicer.rs` (Full-Page Skeleton TOC + Weiser field-sensitive region slice, zero synchronous `git log -L`) and `ledger.rs` (live `git diff` reconciliation automatically appended to every stdio MCP tool response and optional IDE/Git hooks).

**Tech Stack:** Rust 2021 (`1.82+`), `rusqlite` (`bundled` SQLite + FTS5), `oxc_parser` / `oxc_resolver` / `oxc_span`, `syn` (`full`, `visit`) + `proc-macro2`, `sqlparser`, `serde` / `serde_json` / `serde_yaml`, `sha2`, `clap`, `ignore`, packaged via `maturin` (`bindings = "bin"`) and npm `optionalDependencies`.

**Spec:** `docs/superpowers/specs/2026-12-28-cotouch-v5-architecture-design.md`

## Global Constraints

- **Isolated `v5` branch & frozen Python v4 during M1**: All work happens on git branch `v5` inside `crates/` and `npm/`; never modify or delete existing `engine/cotouch/*.py`, `gates/`, or root `pyproject.toml`, and NEVER push to `main` or publish releases without explicit user command.
- **Modular `< 500` LOC plugin file ceiling**: Every file under `crates/cotouch-core/src/extractors/` must handle a single cohesive concern in `< 500` lines—never cram multiple unrelated languages or frameworks into mega-files.
- **100% offline & 0 LLM API calls**: Zero network requests at scan, slice, brief, check, timeline, or MCP runtime.
- **Strict `root-only` default scope & 100% zero repo dirty files**: Never traverse or read `root.parent` (`../*`) unless explicit `--peer <path>` or `--mesh-registry <path>` is passed. Requirement timelines persist outside the repo in `~/.cotouch/ledgers/<repo_id>/timeline.jsonl` (overridable via `COTOUCH_LEDGER_DIR` in tests), leaving `0` files in the business working tree.
- **100% read-only bare `cotouch` & `0.0% --strict` false-block redline**: Bare `cotouch` never modifies `.git/hooks` or IDE config files (explicit `cotouch setup` required). `cotouch check --strict` and `Stop`/`pre-commit` hooks block ONLY on deterministic `HIGH` contract breaks; `MEDIUM` advisories never exit `1` and there is NO `status --ack` ritual.
- **Anti-goals enforced**: Do NOT build a custom Rust macro expander, full Vue/Svelte compiler, algebraic equivalence prover, 4-weight split heuristic, `Ascent` Datalog macro, runtime test tracer, `--compare-old` route guesser, or synchronous `git log -L` inside `slice`.
- **Historical pitfall immunity (`v2.0–v4.0` & Issues `#4`–`#7`)**: Hard-prune `PRUNE_ALWAYS` (`unpackage`, `uni_modules`, `nativeplugins`, `node_modules`, `target`, `dist`, `build`, `.next`, `.nuxt`, `.svelte-kit`, `*.min.*`) even when tracked in Git; cancel comment-only and `log.*`/`console.*`-only diff hunks to `0` findings; always pass `--src-prefix=a/ --dst-prefix=b/ --no-color --no-ext-diff` to `git diff`/`git log`; decode legacy files lossily as UTF-8 without panicking; preserve `Fingerprint Spec v1` byte-for-byte parity against `engine/cotouch/fingerprint_vectors.json`.

## Review Focus

1. **Windows CRLF (`\r\n`) + Multi-byte UTF-8 CJK in 3,200-line `.vue` Full-Page Skeleton + Field-Sensitive Slice**: Slicing a 3,200-line Chinese `.vue` file with `\r\n` endings must never panic mid-codepoint or drift 1-based line numbers, must emit both the `~60–80` line Full-Page Structural Skeleton (`v-if` steps, `props/provide`, `onMounted`, `<style>` classes) and `Object.assign(state, { couponCode })` field-isolated slice in `< 30ms` (pinned to **Task 3** `test_slice_utf8_crlf_3200_line_vue_skeleton_and_field_sensitive_slice`).
2. **Rust Workspace Missing `Cargo.lock` + Tauri `camelCase` vs `rename_all = "snake_case"` & Injected Params**: Running offline scan on a brand-new Rust/Tauri repo without `Cargo.lock` must fall back cleanly from `cargo metadata --offline --no-deps` to reading `Cargo.toml` workspace members without aborting, while stripping `State`/`AppHandle`/`Window` params and flagging wire casing mismatches & `.sqlx` dropped-column drift as `HIGH` (pinned to **Task 4** `test_tauri_and_missing_cargo_lock_fallback_and_sqlx_drift`).
3. **Repo-External Timeline Leaves Zero Dirty Files & Survives Business `git revert`**: Recording and superseding `REQ-ORDER-11` must leave `git status --porcelain` completely empty, reconnect deterministically via `<repo_id>`, and keep `REQ-ORDER-11@v2` `ACTIVE` even when `git revert HEAD` rolls back an emergency code commit (pinned to **Task 5** `test_external_timeline_leaves_zero_repo_files_and_survives_git_revert`).
4. **Hookless MCP IDE Compaction Recovery (Cursor / Windsurf / Codex)**: Without firing any Claude lifecycle hook, invoking *any* `cotouch_*` tool over stdio JSON-RPC after an uncommitted contract-breaking edit must append the `<180-token` `[cotouch ledger]` footer reporting the broken contract and active requirement rule (pinned to **Task 7** `test_mcp_stdio_responses_piggyback_live_compaction_ledger_footer`).
5. **Bare `cotouch` 100% Read-Only & Clean-vs-Dirty Post-Commit Continuity**: Running bare `cotouch` in an uninitialized repo must never create `.git/hooks/pre-commit` or IDE rule files, must show uncommitted diff status when dirty, and immediately after `git commit` must show `HEAD` last-commit check + 1-line hint instead of flooding 500 legacy repo warnings (pinned to **Task 7** `test_bare_cotouch_is_100_percent_readonly_and_consistent_after_commit`).

---

### File Structure Map

- `Cargo.toml` — Rust workspace root (`crates/cotouch-core`, `crates/cotouch-cli`).
- `crates/cotouch-core/Cargo.toml` & `src/lib.rs` — Core crate manifest and module exports.
- `crates/cotouch-core/src/schema.rs` — Strongly-typed Schema v5 enums (`NodeKind`, `NodeRole`, `Provenance`, `Confidence`, `EdgeRelation`, `RegionKind`, `ChecklistKind`, `ChecklistSeverity`, `ChecklistStatus`, `ReqStatus`, `AnchorBindState`) and row structs (`NodeRow`, `EdgeRow`, `PageRegionRow`, `ExtractedUnit`).
- `crates/cotouch-core/src/store.rs` — `.git/cotouch.sqlite` Schema v5 DDL, `FileDigest` incremental `sync_incremental`, FTS5 `lex_fts`, and `fingerprint_v1`.
- `crates/cotouch-core/src/fingerprint_ast.rs` — GumTree whitespace/comment-invariant `ast_merkle_hash` and Zeller `ddmin_shrink`.
- `crates/cotouch-core/src/extractors/mod.rs` — `RepoContext` and `LanguageExtractor` plugin trait (`< 120` LOC).
- `crates/cotouch-core/src/extractors/ts_resolver.rs` — `oxc_resolver` JSONC `tsconfig.json` `paths`, `export *` barrels, `auto-imports.d.ts`, and `.env`/Vite proxy URL normalization (`< 350` LOC).
- `crates/cotouch-core/src/extractors/ts_contracts.rs` — `oxc_parser` TS DTOs, 2-hop cross-file HTTP request wrappers, Tauri `invoke` keys, Pinia/Zustand stores, pure Node server router isolation, and Vitest `TESTS_TARGET` (`< 450` LOC).
- `crates/cotouch-core/src/extractors/sfc_vue.rs` — Zero-Node Vue 2/3 & TSX region splitter producing `RegionKind::PageSkeleton` + UI/state/handler/style regions and isolating `<el-form-item prop>` from `<el-table-column prop>` (`< 450` LOC).
- `crates/cotouch-core/src/slicer.rs` — `slice_region` combining `page_skeleton` TOC + 1–2 hop field-sensitive `Object.assign` region code + coupled DTOs + active/superseded requirement notes (`< 350` LOC).
- `crates/cotouch-core/src/extractors/rust_tauri.rs` — `syn` + `cargo metadata --offline` (with lockfile-free `Cargo.toml` fallback) `#[tauri::command]` casing/state rules, `#[serde]`, `i64` > `2^53-1` precision guard, and `#[test]` (`< 450` LOC).
- `crates/cotouch-core/src/extractors/rust_axum_sqlx.rs` — Axum/Actix routes, `sqlparser` `migrations/*.sql`, `.sqlx/query-*.json` drift validation, and passive `openapi.{json,yaml}` / `*.proto` contracts (`< 450` LOC).
- `crates/cotouch-core/src/timeline.rs` — Repo-external `~/.cotouch/ledgers/<repo_id>/timeline.jsonl` ADR ledger, GumTree `ast_fingerprint` auto-rebind, on-demand bounded `git log -L` history, and clean client Markdown export (`< 400` LOC).
- `crates/cotouch-core/src/indexer.rs` — `PRUNE_ALWAYS` workspace scanner, `root-only` isolation, incremental `file_digests`, and ROSE `COCHANGES_WITH` mining (`< 350` LOC).
- `crates/cotouch-core/src/brief_check.rs` — Local-Push PPR + RRF + FTS5 `run_brief` and stateless relational `run_check` with comment/log-only hunk cancellation (`< 450` LOC).
- `crates/cotouch-core/src/ledger.rs` — Live `git status/diff` reconciliation (`refresh_diff_ledger`), 2-strike Stop circuit breaker, and `<180-token` `[cotouch ledger]` footer formatter (`< 300` LOC).
- `crates/cotouch-cli/src/{main.rs, mcp_stdio.rs, setup_hooks.rs}`, `crates/cotouch-cli/pyproject.v5.toml`, `npm/cotouch/{package.json, bin/cotouch.js}`, `crates/cotouch-cli/tests/m1_mvp_acceptance.rs` — Read-only `cotouch` CLI, footer-piggybacked stdio MCP server, explicit `setup`, packaging manifests, and end-to-end acceptance suite.

---

### Task 0: Step 0 Toolchain Spike & `v5` Branch Workspace Bootstrap

**Files:**
- Create: `Cargo.toml`
- Create: `crates/cotouch-core/Cargo.toml`
- Create: `crates/cotouch-core/src/lib.rs`
- Create: `crates/cotouch-cli/Cargo.toml`
- Create: `crates/cotouch-cli/src/main.rs`

**Interfaces:**
- Produces: Verified Windows static Rust + C compilation (`rusqlite` bundled SQLite + FTS5, `oxc_parser`, `oxc_resolver`, `syn`, `sqlparser`) on git branch `v5`, with approved Spec & Plan committed on `v5` while `main` remains untouched.

- [ ] **Step 1: Verify or provision local Rust + C compiler toolchain and switch to branch `v5`**

Verify `cargo --version` and `rustc -vV` succeed (if missing on Windows, install `rustup` with the user-approved `gnu` or `msvc` toolchain before proceeding), then create branch `v5` (`git checkout -b v5`) and commit `docs/superpowers/`.

- [ ] **Step 2: Scaffold minimal `Cargo.toml`, `cotouch-core`, and `cotouch-cli` with a compile-link smoke test**

Pin compatible crate versions (`rusqlite` with `["bundled"]`, `oxc_parser`, `oxc_resolver`, `oxc_allocator`, `oxc_span`, `syn` with `["full", "visit"]`, `sqlparser`, `serde`, `serde_json`, `serde_yaml`, `sha2`, `clap`, `ignore`) and add a Step 0 smoke test in `crates/cotouch-core/src/lib.rs`:
```rust
#[test]
fn test_step0_bundled_sqlite_fts5_and_oxc_static_link_spike() {
    let conn = rusqlite::Connection::open_in_memory().unwrap();
    conn.execute_batch("CREATE VIRTUAL TABLE t USING fts5(body); INSERT INTO t VALUES ('订单优惠券');").unwrap();
    let alloc = oxc_allocator::Allocator::default();
    let ret = oxc_parser::Parser::new(&alloc, "const x: number = 1;", oxc_span::SourceType::ts()).parse();
    assert!(ret.errors.is_empty());
}
```

- [ ] **Step 3: Run `cargo test --workspace` to verify static C + Rust linking succeeds**

Run: `cargo test --workspace`
Expected: PASS (`0` linker errors, FTS5 unicode query and `oxc_parser` green).

- [ ] **Step 4: Commit**

```bash
git add Cargo.toml Cargo.lock crates/
git commit -m "chore(v5-step0): verify bundled SQLite FTS5 + Oxc static toolchain spike on branch v5"
```

---

### Task 1: Schema v5 SQLite Store, GumTree AST Merkle Fingerprinting & `Fingerprint Spec v1`

**Files:**
- Create: `crates/cotouch-core/src/schema.rs`
- Create: `crates/cotouch-core/src/store.rs`
- Create: `crates/cotouch-core/src/fingerprint_ast.rs`
- Modify: `crates/cotouch-core/src/lib.rs`

**Interfaces:**
- Produces (`cotouch_core::schema`):
  - Enums `NodeKind`, `NodeRole`, `Provenance`, `Confidence`, `EdgeRelation`, `RegionKind` (including `PageSkeleton`), `ChecklistKind`, `ChecklistSeverity`, `ChecklistStatus`, `ReqStatus`, `AnchorBindState` with `pub fn as_str(&self) -> &'static str` matching Spec §5.2 `CHECK` literals verbatim.
  - Structs `NodeRow`, `EdgeRow`, `PageRegionRow`, and `ExtractedUnit { pub nodes: Vec<NodeRow>, pub edges: Vec<EdgeRow>, pub regions: Vec<PageRegionRow> }`.
- Produces (`cotouch_core::store`):
  - `pub struct FileDigest { pub mtime_ns: i64, pub size_bytes: u64, pub content_sha256: String }`
  - `pub struct Store` with `Store::open(repo_root: &Path) -> Result<Self>`, `Store::open_in_memory() -> Result<Self>`, `Store::conn(&self) -> &rusqlite::Connection`, `Store::sync_incremental(&mut self, changed_units: &[(String, FileDigest, ExtractedUnit)], deleted_files: &[String]) -> Result<()>`, and `pub fn fingerprint_v1(root: &Path, walk_base: &str, extensions: &[String]) -> Result<(Vec<String>, String)>`.
- Produces (`cotouch_core::fingerprint_ast`):
  - `pub struct AstHashNode { pub kind: String, pub label: Option<String>, pub children: Vec<AstHashNode> }`
  - `pub fn ast_merkle_hash(node: &AstHashNode) -> String`
  - `pub fn ddmin_shrink<T: Clone, F: FnMut(&[T]) -> bool>(items: &[T], predicate: F) -> Vec<T>`

- [ ] **Step 1: Write failing tests for Schema v5 `CHECK` constraints, `fingerprint_v1` vectors, format-invariant `ast_merkle_hash`, and `ddmin_shrink`**

```rust
#[test]
fn test_schema_v5_rejects_unregistered_role_and_supports_page_skeleton() {
    let store = Store::open_in_memory().unwrap();
    let bad = store.conn().execute(
        "INSERT INTO nodes (node_id, kind, role, name, provenance, confidence) VALUES ('n1', 'file', 'module', 'X', 'oxc', 'EXACT')",
        [],
    );
    assert!(bad.is_err(), "legacy invalid role 'module' must be rejected by SQLite CHECK");
}

#[test]
fn test_fingerprint_v1_matches_all_three_frozen_vectors() {
    let vectors = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../engine/cotouch/fingerprint_vectors.json");
    // Materialize all 3 cases into TempDir and assert expectedRels and expectedFingerprint match verbatim.
}

#[test]
fn test_ast_merkle_hash_invariant_under_formatting_and_ddmin_shrinks() {
    // Assert identical Merkle hash before/after whitespace & comment insertion, and `ddmin_shrink` reduces 200 lines to minimal `[42, 137]`.
}
```

- [ ] **Step 2: Run tests to verify failure**

Run: `cargo test -p cotouch-core`
Expected: FAIL.

- [ ] **Step 3: Implement `schema.rs`, `store.rs`, and `fingerprint_ast.rs`**

Execute Spec §5.2 DDL verbatim (`PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;`), implement transactional `sync_incremental` over `file_digests`, `nodes`, `edges`, `page_regions`, and `lex_fts`, reproduce `fingerprint_v1` (codepoint sort + CRLF→LF except `.docx` raw bytes), and implement 16-byte hex SHA-256 `ast_merkle_hash` + Zeller `ddmin_shrink`.

- [ ] **Step 4: Run tests to verify pass**

Run: `cargo test -p cotouch-core`
Expected: PASS (`3/3` frozen vectors, `CHECK` enum guard, Merkle hash, and `ddmin` green).

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/
git commit -m "feat(v5-m1): implement Schema v5 SQLite store, Fingerprint v1, and GumTree AST Merkle hash"
```

---

### Task 2: Modular TypeScript/React Extractors (`ts_resolver.rs` + `ts_contracts.rs`, `< 450` LOC each)

**Files:**
- Create: `crates/cotouch-core/src/extractors/mod.rs`
- Create: `crates/cotouch-core/src/extractors/ts_resolver.rs`
- Create: `crates/cotouch-core/src/extractors/ts_contracts.rs`
- Modify: `crates/cotouch-core/src/lib.rs`

**Interfaces:**
- Consumes: `cotouch_core::schema::*`.
- Produces (`cotouch_core::extractors`):
  - `pub struct RepoContext<'a> { pub repo_alias: &'a str, pub repo_root: &'a Path, pub is_node_server_pkg: bool }`
  - `pub trait LanguageExtractor: Send + Sync { fn supports(&self, rel_path: &str) -> bool; fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit>; }`
- Produces (`ts_resolver` & `ts_contracts`):
  - `pub struct TsModuleResolver` with `TsModuleResolver::discover(repo_root: &Path) -> Result<Self>`, `pub fn resolve_import(&self, from_rel: &str, specifier: &str) -> Option<String>`, `pub fn resolve_auto_import(&self, ident: &str) -> Option<String>`, `pub fn rewrite_client_url(&self, raw_url: &str) -> String`
  - `pub struct TsContractsExtractor` with `TsContractsExtractor::new(resolver: Arc<TsModuleResolver>) -> Self` and `pub fn extract_script_block(&self, ctx: &RepoContext<'_>, rel_path: &str, script_src: &str, line_offset: usize, platform_tag: &str) -> Result<ExtractedUnit>`

- [ ] **Step 1: Write failing tests for JSONC `tsconfig` paths, barrel `export *`, `auto-imports.d.ts`, 2-hop HTTP wrapper delegation, Tauri `invoke` keys, Pinia/Zustand, and Node server router isolation**

```rust
#[test]
fn test_ts_resolver_and_2hop_http_wrapper_and_tauri_invoke_contracts() {
    // 1. JSONC `tsconfig.json` (`// comment` + `@/* -> src/*`) + `src/api/index.ts` barrel `export * from './order'`.
    // 2. 2-hop wrapper: `src/utils/http.ts` (`axios.create({ baseURL: '/dev-api' })` + Vite proxy `/dev-api -> /api`) -> `postForm(url, data)` -> `src/api/order.ts` calls `postForm('/orders/pay', { orderId, couponCode })` -> emits `CALLS_HTTP` to `api:POST:/api/orders/pay`.
    // 3. `auto-imports.d.ts` maps global `useOrderStore` -> `src/stores/order.ts` (Pinia `defineStore`) -> caller without explicit `import` still emits `READS_STORE`/`WRITES_STORE`.
    // 4. `invoke<OrderResp>('submit_order', { userId, payMethod })` -> emits `TAURI_INVOKE` with argument keys `["payMethod", "userId"]`.
    // 5. Repo with `"koa"` in `package.json` (`is_node_server_pkg = true`): `router/order.ts` emits backend `endpoint`, NOT `fe_page`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core extractors::ts`
Expected: FAIL.

- [ ] **Step 3: Implement `extractors/mod.rs`, `ts_resolver.rs`, and `ts_contracts.rs` (strictly `< 450` LOC per file)**

Use `oxc_resolver` for JSONC `tsconfig.json` `paths` and `export *` barrels plus `auto-imports.d.ts` / `.env` + `vite.config.*` proxy prefix rewrites in `ts_resolver.rs`; use `oxc_parser` in `ts_contracts.rs` to extract TS `interface`/`type` DTO fields (including `Omit`/`Pick`/`Partial`), 2-hop cross-file HTTP request wrapper delegation, Tauri `invoke` object literal keys, Pinia/Zustand store state/actions, pure Node router isolation, and Vitest `TESTS_TARGET`.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo test -p cotouch-core extractors::ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/ crates/cotouch-core/src/lib.rs
git commit -m "feat(v5-m1): add modular oxc ts_resolver and ts_contracts extractors"
```

---

### Task 3: Giant-Page Full-Page Structural Skeleton & 2-Hop Field-Sensitive Slicer (`sfc_vue.rs` + `slicer.rs`)

**Files:**
- Create: `crates/cotouch-core/src/extractors/sfc_vue.rs`
- Create: `crates/cotouch-core/src/slicer.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`
- Modify: `crates/cotouch-core/src/lib.rs`

**Interfaces:**
- Consumes: `TsContractsExtractor` (Task 2), `ast_merkle_hash` & `Store` (Task 1).
- Produces:
  - `pub struct VueTsxRegionExtractor` implementing `LanguageExtractor` for `.vue` / `.tsx` / `.jsx`
  - `pub struct SlicedRegionChunk { pub region_id: String, pub kind: RegionKind, pub label: String, pub start_line: usize, pub end_line: usize, pub code: String }`
  - `pub struct SliceBundle { pub file: String, pub seed_region_id: String, pub total_file_lines: usize, pub skeleton_toc: String, pub sliced_lines: usize, pub regions: Vec<SlicedRegionChunk>, pub coupled_contracts: Vec<NodeRow>, pub active_requirements: Vec<String> }`
  - `pub fn slice_region(repo_root: &Path, store: &Store, file: &str, selector: Option<&str>, max_hops: usize) -> Result<SliceBundle>`

- [ ] **Step 1: Write failing tests for 3,200-line UTF-8+CRLF `.vue` Full-Page Skeleton + field-sensitive `Object.assign` slicing and `<el-form-item>` vs `<el-table-column>` isolation**

```rust
#[test]
fn test_slice_utf8_crlf_3200_line_vue_skeleton_and_field_sensitive_slice() {
    // Generate a 3,200-line `\r\n` `.vue` page with Chinese UI text, `<div v-if="step === 2">`, `provide('orderCtx', ...)`, `onMounted(...)`, `.coupon-badge` CSS rule, 12 independent modals/tables, and `modal#coupon` sharing `state.couponCode` via `Object.assign(state, { couponCode: '' })`.
    // Call `slice_region(root, &store, "src/views/OrderWorkbench.vue", Some("coupon"), 2)` and assert:
    // 1. `bundle.skeleton_toc` (<= 85 lines) lists all top-level modals/steps `[Lstart-Lend]`, `provide`, `onMounted`, and `.coupon-badge` CSS class index;
    // 2. `bundle.sliced_lines <= 260`, excludes the 11 unrelated modals (`state.unrelatedRows` untouched), 0 UTF-8 boundary panics, exact 1-based CRLF line numbers;
    // 3. `<el-form-item prop="queryKeyword">` is NOT recorded as a response table column;
    // 4. Hot execution time < 30ms (zero `git log -L` subprocess calls).
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core slicer`
Expected: FAIL.

- [ ] **Step 3: Implement `sfc_vue.rs` and `slicer.rs` (`< 450` LOC each, zero synchronous `git log -L`)**

In `sfc_vue.rs`, build one `RegionKind::PageSkeleton` summary row per page (`meta_json` holding top-level template/JSX hierarchy + `v-if` guards + `props/emits/provide/inject` + lifecycle hooks + `<style>` CSS class names with `[Lstart-Lend]`) alongside fine-grained `ui_modal`/`ui_form`/`ui_table`/`ui_section`/`state_decl`/`handler_fn`/`computed_watch`/`style_block` rows with field-sensitive `Object.assign` literal key sets and GumTree `ast_fingerprint`. In `slicer.rs`, render `skeleton_toc` + 1–2 hop state-coupled region source chunks + coupled API/Tauri DTO contracts + any bound `req_timeline` `[ACTIVE]` / `[SUPERSEDED]` notes from SQLite.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo test -p cotouch-core slicer`
Expected: PASS (`< 30ms`, full-page skeleton present, `>= 85%` compression).

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/ crates/cotouch-core/src/slicer.rs crates/cotouch-core/src/lib.rs
git commit -m "feat(v5-m1): add full-page structural skeleton and field-sensitive giant-page slicer"
```

---

### Task 4: Modular Rust Full-Stack Extractors (`rust_tauri.rs` + `rust_axum_sqlx.rs`, `< 450` LOC each)

**Files:**
- Create: `crates/cotouch-core/src/extractors/rust_tauri.rs`
- Create: `crates/cotouch-core/src/extractors/rust_axum_sqlx.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`

**Interfaces:**
- Consumes: `cotouch_core::schema::*`, `cotouch_core::extractors::{RepoContext, LanguageExtractor}`.
- Produces:
  - `pub fn discover_rust_crate_roots(repo_root: &Path) -> Vec<PathBuf>`
  - `pub struct RustTauriExtractor` implementing `LanguageExtractor` for `.rs`
  - `pub fn ingest_rust_sqlx_and_passive_contracts(ctx: &RepoContext<'_>) -> Result<ExtractedUnit>`

- [ ] **Step 1: Write failing tests for missing `Cargo.lock` fallback, Tauri `camelCase` vs `snake_case` & injected params, `i64` > `2^53-1` precision metadata, and `.sqlx` migration column drift**

```rust
#[test]
fn test_tauri_and_missing_cargo_lock_fallback_and_sqlx_drift() {
    // 1. Create a 2-crate Rust workspace WITHOUT `Cargo.lock` -> `discover_rust_crate_roots` succeeds via `Cargo.toml` `[workspace] members` fallback when `cargo metadata --offline --no-deps` fails.
    // 2. `#[tauri::command] async fn submit_order(state: tauri::State<'_, App>, user_id: String, total_cents: i64)` -> strips `state`, expects wire args `["totalCents", "userId"]`, flags unstringified `i64` `totalCents` for `JS_PRECISION_LOSS_RISK`.
    // 3. `#[tauri::command(rename_all = "snake_case")] fn cancel_order(win: tauri::Window, order_id: String)` -> expects `["order_id"]`.
    // 4. `migrations/001.sql` + `migrations/002_drop.sql` (`ALTER TABLE orders DROP COLUMN legacy_discount`) vs `.sqlx/query-1.json` still selecting `legacy_discount` -> records `SQLX_SCHEMA_DRIFT`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core extractors::rust`
Expected: FAIL.

- [ ] **Step 3: Implement `rust_tauri.rs` and `rust_axum_sqlx.rs` (`< 450` LOC each)**

In `rust_tauri.rs`, try `cargo metadata --offline --no-deps` and fall back cleanly to parsing `[workspace] members` in `Cargo.toml` when `Cargo.lock` is absent; use `syn` to extract `#[tauri::command]` wire args, `#[derive(Serialize, Deserialize)]` `#[serde(...)]` field mappings, `i64`/`u64` precision metadata, `#[test]`/`#[tokio::test]` targets, and top-level `MacroCall` `BLIND_SPOT`s. In `rust_axum_sqlx.rs`, extract Axum `Router::route` / Actix `#[get]`/`#[post]` endpoints, replay `migrations/*.sql` via `sqlparser` to detect stale `.sqlx/query-*.json` column references, and ingest passive `openapi.{json,yaml}` & `*.proto` contracts.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo test -p cotouch-core extractors::rust`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/
git commit -m "feat(v5-m1): add modular Rust/Tauri syn and Axum/SQLx/OpenAPI contract extractors"
```

---

### Task 5: Repo-External Requirement Evolution Timeline (`timeline.rs`, `< 400` LOC)

**Files:**
- Create: `crates/cotouch-core/src/timeline.rs`
- Modify: `crates/cotouch-core/src/lib.rs`

**Interfaces:**
- Consumes: `Store` & `ast_merkle_hash` (Task 1).
- Produces (`cotouch_core::timeline`):
  - `pub struct ReqAddInput { pub req_id: String, pub status: ReqStatus, pub supersedes_version: Option<i64>, pub title: String, pub rule_summary: String, pub change_reason: String, pub anchor_targets: Vec<(String, String)> }`
  - `pub fn resolve_external_ledger_path(repo_root: &Path) -> Result<(String, PathBuf)>` (uses `COTOUCH_LEDGER_DIR` if set, otherwise `~/.cotouch/ledgers/<repo_id>/timeline.jsonl` keyed by initial git root commit SHA or canonical path hash)
  - `pub fn sync_external_timeline_to_store(repo_root: &Path, store: &mut Store) -> Result<()>`
  - `pub fn add_requirement_event(repo_root: &Path, store: &mut Store, input: &ReqAddInput) -> Result<i64>`
  - `pub fn rebind_anchors_by_fingerprint(store: &mut Store, file: &str) -> Result<usize>`
  - `pub fn query_git_region_history_on_demand(repo_root: &Path, file: &str, start_line: usize, end_line: usize, max_count: usize) -> Result<Vec<String>>`
  - `pub fn export_client_timeline_markdown(store: &Store, filter_file: Option<&str>) -> Result<String>`

- [ ] **Step 1: Write failing tests for zero-repo-pollution external persistence, `git revert` immunity, GumTree formatting rebind, and client Markdown receipt export**

```rust
#[test]
fn test_external_timeline_leaves_zero_repo_files_and_survives_git_revert() {
    // Set temp `COTOUCH_LEDGER_DIR`, init a temp git repo, commit V1 `OrderWorkbench.vue`, record `REQ-ORDER-11` v1 (`ACTIVE`), then commit V2 and record `REQ-ORDER-11` v2 (`supersedes_version: Some(1)`).
    // 1. Assert `git status --porcelain` inside the business repo is 100% empty (`""`).
    // 2. Run `git revert --no-edit HEAD` on the business repo (simulating emergency production rollback) and re-open `Store`:
    //    Assert `REQ-ORDER-11` v2 remains `ACTIVE` and v1 remains `SUPERSEDED` (never corrupted by code `git revert`!).
    // 3. Reformat `OrderWorkbench.vue` shifting `modal#coupon` by +40 lines -> `rebind_anchors_by_fingerprint` keeps anchor `BOUND`.
    // 4. `export_client_timeline_markdown` outputs clean timestamped `v1 (SUPERSEDED) -> v2 (ACTIVE)` receipt.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core timeline`
Expected: FAIL.

- [ ] **Step 3: Implement `timeline.rs`**

Derive deterministic `<repo_id>` (`git rev-list --max-parents=0 HEAD` first line or SHA-256 of canonical repo path), append Nygard ADR JSONL events to `~/.cotouch/ledgers/<repo_id>/timeline.jsonl` (`COTOUCH_LEDGER_DIR` override), fold events into `req_timeline` & `req_anchors` on `Store` sync, match `ast_fingerprint` across formatting/line shifts, run `git log -L` ONLY inside explicit `query_git_region_history_on_demand` with `--no-color --no-ext-diff -n <max_count>`, and render clean client-facing Markdown receipts.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo test -p cotouch-core timeline`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/timeline.rs crates/cotouch-core/src/lib.rs
git commit -m "feat(v5-m1): add repo-external requirement timeline immune to git revert and repo pollution"
```

---

### Task 6: Workspace Indexer, PPR+RRF `brief`, Relational `check` & `<180-Token` Compaction `ledger`

**Files:**
- Create: `crates/cotouch-core/src/indexer.rs`
- Create: `crates/cotouch-core/src/brief_check.rs`
- Create: `crates/cotouch-core/src/ledger.rs`
- Modify: `crates/cotouch-core/src/lib.rs`

**Interfaces:**
- Consumes: Tasks 1–5 (`Store`, `LanguageExtractor` implementations, `timeline`).
- Produces:
  - `pub fn index_workspace(root: &Path, peers: &[(String, PathBuf)]) -> Result<Store>`
  - `pub fn run_brief(store: &Store, target_or_query: &str, to_dst: Option<&str>) -> Result<BriefReport>`
  - `pub fn run_check(root: &Path, store: &Store, opts: &CheckOptions) -> Result<CheckReport>` (`CheckOptions { pub all: bool, pub git_range: Option<String> }`)
  - `pub fn refresh_diff_ledger(root: &Path, store: &mut Store, session_id: &str) -> Result<LedgerSnapshot>`
  - `pub fn format_mcp_ledger_footer(snap: &LedgerSnapshot) -> String` (strictly `<= 180` tokens, listing `[x]` touched/synced files, `[!]` `HIGH` contract breaks, and `[i]` active/superseded requirement notes on touched regions; `0` `--ack` prompts)

- [ ] **Step 1: Write failing tests for `PRUNE_ALWAYS` + `root-only`, Tauri/HTTP/SQLx `HIGH` checks vs comment/log-only `0` findings, and `<180-token` ledger footer**

```rust
#[test]
fn test_check_and_ledger_catch_tauri_http_sqlx_breaks_and_ignore_comment_log_edits() {
    // 1. Tracked `unpackage/bundle.js` and sibling `../other-web` without `--peer` are 100% ignored.
    // 2. Rename Rust `#[tauri::command] submit_order` arg `pay_method -> payment_channel` without updating Vue `invoke('submit_order', { payMethod })` -> `run_check` emits `HIGH` `TAURI_ARG_MISMATCH`, and `format_mcp_ledger_footer` outputs `< 180` tokens containing `[!] HIGH` + active `REQ-ORDER-11@v2` note.
    // 3. Comment-only or `console.log(...)`-only edit -> `0` `HIGH`, `0` `MEDIUM`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core brief_check ledger`
Expected: FAIL.

- [ ] **Step 3: Implement `indexer.rs`, `brief_check.rs`, and `ledger.rs` (`< 450` LOC each)**

Enforce `PRUNE_ALWAYS` and `root-only` in `indexer.rs` (with `file_digests` incremental skip and ROSE `>30`-file-filtered `COCHANGES_WITH`); implement FTS5 + Local-Push PPR + RRF `run_brief` and relational `run_check` (`TAURI_ARG_MISMATCH`, `FE_ORPHAN_API`, `DTO_FIELD_MISSING`, `SQLX_SCHEMA_DRIFT` as `HIGH`; `JS_PRECISION_LOSS_RISK` and `COCHANGE_REMINDER` as `MEDIUM`; comment/log-only hunk cancellation with `--src-prefix=a/ --dst-prefix=b/ --no-color --no-ext-diff`); implement `refresh_diff_ledger` (`fail_streak >= 2` Stop-hook circuit breaker) and compact `format_mcp_ledger_footer`.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo test -p cotouch-core indexer brief_check ledger`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/indexer.rs crates/cotouch-core/src/brief_check.rs crates/cotouch-core/src/ledger.rs crates/cotouch-core/src/lib.rs
git commit -m "feat(v5-m1): implement incremental indexer, PPR brief, relational check, and MCP compaction ledger"
```

---

### Task 7: Read-Only `cotouch` CLI, Footer-Piggybacked Stdio MCP Server, `setup` & End-to-End MVP Acceptance

**Files:**
- Modify: `crates/cotouch-cli/src/main.rs`
- Create: `crates/cotouch-cli/src/mcp_stdio.rs`
- Create: `crates/cotouch-cli/src/setup_hooks.rs`
- Create: `crates/cotouch-cli/pyproject.v5.toml`
- Create: `npm/cotouch/package.json`
- Create: `npm/cotouch/bin/cotouch.js`
- Create: `crates/cotouch-cli/tests/m1_mvp_acceptance.rs`

**Interfaces:**
- Consumes: `cotouch_core::{index_workspace, run_brief, run_check, refresh_diff_ledger, format_mcp_ledger_footer, slicer::slice_region, timeline::*, store::fingerprint_v1}`.
- Produces:
  - Compiled `cotouch` binary where **bare `cotouch` is 100% read-only** (dirty worktree → uncommitted diff ledger + contract check; clean worktree → `HEAD~1..HEAD` last-commit check + 1-line hint for `cotouch check --all` / `cotouch setup`), plus `setup`, `slice`, `brief`, `status`, `check`, `timeline`, `export`, and hidden `mcp`, `hook`, `fingerprint`.
  - Stdio JSON-RPC MCP server (`cotouch mcp`) exposing `cotouch_slice`, `cotouch_brief`, `cotouch_status`, `cotouch_check`, `cotouch_timeline` where **every tool response automatically appends `format_mcp_ledger_footer`** for hookless IDE compaction immunity.

- [ ] **Step 1: Write end-to-end black-box CLI & stdio MCP acceptance tests in `crates/cotouch-cli/tests/m1_mvp_acceptance.rs`**

```rust
#[test]
fn test_bare_cotouch_is_100_percent_readonly_and_consistent_after_commit() {
    // 1. Fresh repo with a legacy unused orphan call in `old.ts` and a new edit in `Order.vue`:
    //    Run bare `cotouch` -> assert `.git/hooks/pre-commit`, `.claude/`, `.cursor/`, `AGENTS.md` are NOT created!
    //    Assert stdout shows ONLY the current uncommitted edit check (NOT the `old.ts` full-repo audit).
    // 2. `git commit` the edit so worktree becomes clean, then immediately run bare `cotouch`:
    //    Assert stdout checks `HEAD` (that latest commit) + prints 1-line hint for `cotouch check --all` / `cotouch setup`, without flooding `old.ts`.
}

#[test]
fn test_mcp_stdio_responses_piggyback_live_compaction_ledger_footer() {
    // Break a Tauri `#[tauri::command]` parameter in a dirty worktree with active `REQ-ORDER-11@v2` in `COTOUCH_LEDGER_DIR`.
    // Spawn `cotouch mcp` over stdin/stdout pipes (simulating hookless Cursor/Windsurf after context compaction) and call `tools/call` for `cotouch_slice`:
    // Assert response payload contains: (1) Full-Page Structural Skeleton TOC, (2) sliced region code, AND (3) `[cotouch ledger]` footer flagging `[!] HIGH TAURI_ARG_MISMATCH` and `[i] REQ-ORDER-11@v2`.
}
```

- [ ] **Step 2: Run acceptance tests to verify failure**

Run: `cargo test -p cotouch-cli --test m1_mvp_acceptance`
Expected: FAIL.

- [ ] **Step 3: Implement `main.rs`, `mcp_stdio.rs`, `setup_hooks.rs`, `pyproject.v5.toml` (`maturin bindings = "bin"`), and `npm/cotouch/`**

Wire read-only bare `cotouch` routing, explicit `cotouch setup [--peer] [--strict] [--uninstall]` (writing MCP entries, 4-line `always_on` rule, Git `pre-commit`, and optional Claude hooks with 2-strike `Stop` circuit breaker), stdio JSON-RPC `mcp_stdio.rs` appending `format_mcp_ledger_footer` on every tool response, `cotouch fingerprint` vector compatibility, and `maturin bin` + `npm` binary launcher configs.

- [ ] **Step 4: Run full Rust workspace tests AND frozen Python v4 gate suite**

Run:
```bash
cargo test --workspace
python tests/test_engine.py
python gates/pytest/test_cotouch_gate.py -v
node --test gates/vitest/cotouchGate.mjs
```
Expected: All Rust unit + CLI/MCP acceptance tests PASS AND frozen Python v4 suite (`143/143` unit tests + Python/Node gates) remains 100% green.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-cli/ npm/
git commit -m "feat(v5-m1): deliver read-only CLI, footer-piggybacked MCP server, setup, and MVP acceptance suite"
```
