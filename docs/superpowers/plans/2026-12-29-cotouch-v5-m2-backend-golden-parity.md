# cotouch v5 — Milestone 2 (Modular Backend Extractors, 3-Hop Gateways & 1:1 Golden Parity) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend `cotouch v5` on branch `v5` with `<500 LOC` modular extractors for Java/Kotlin Spring (2-pass interface inheritance + method-scoped 4-hop write closure), MyBatis XML, Go (`EMBEDS_STRUCT` + `TableName()`), Python FastAPI/SQLAlchemy, and 3-hop Vite→Nginx→Gateway URL rewrites, passing a 1:1 cross-language JSON golden test suite (`tests/golden/*.json`), `10/10` omission faults (`0/6` false alarms, `F1 = 1.0000`), all 5 `v4.0` false-negative fixes, and all Issues `#4`–`#7` guards.

**Architecture:** Five isolated `<480 LOC` backend & gateway extractor plugins (`gateway.rs`, `jvm_model.rs`, `jvm_spring.rs`, `mybatis_xml.rs`, `go_web.rs`, `py_fastapi.rs`) implement `LanguageExtractor` / workspace pass hooks using static `tree-sitter` (`java`, `kotlin-ng`, `go`, `python`), `quick-xml`, and `sqlparser`, writing strongly-typed Schema v5 CPG rows into `.git/cotouch.sqlite`. A dedicated relational rule module (`check_rules_m2.rs`, `<480 LOC`) evaluates deterministic `HIGH` contract breaks (`UNBOUND_MAPPER_XML_METHOD`, `DDL_COLUMN_UNSYNCED`, `ENTITY_FIELD_UNSYNCED`, `STORE_MEMBER_MISSING`, `PERMISSION_CODE_UNSYNCED`) and non-blocking `MEDIUM` advisories (`BYPASS_WRITER_UNTOUCHED`, `ENUM_CONSUMER_UNTOUCHED`, `EVENT_CONSUMER_UNTOUCHED`, `CACHE_CHANNEL_UNTOUCHED`, `COHORT_AUTH_ASYMMETRY`, `SPRING_PROXY_SELF_INVOCATION`, `LOMBOK_BOOLEAN_IS_WIRE_DRIFT`, `JACKSON_FORMAT_CONFLICT`), verified against data-driven JSON golden fixtures ported from `tests/test_engine.py` and `benchmarks/run_omission_benchmark.py`.

**Tech Stack:** Rust 2021 (`1.82+`), `rusqlite` (`bundled` + FTS5), `oxc_*`, `syn`, `tree-sitter = "0.25"`, `tree-sitter-java = "0.23"`, `tree-sitter-kotlin-ng = "1.1"`, `tree-sitter-go = "0.23"`, `tree-sitter-python = "0.23"`, `quick-xml = "0.37"`, `sqlparser = "0.64"`, `serde` / `serde_json` / `serde_yaml`.

**Spec:** `docs/superpowers/specs/2026-12-28-cotouch-v5-architecture-design.md`

## Global Constraints

- **Work on branch `v5` & keep Python v4 engine frozen**: Never modify or delete `engine/cotouch/*.py`, `gates/`, or root `pyproject.toml` during M2 (only `tests/test_engine.py` gets a 1-line `"target"` directory exclusion in Task 0 so local `cargo test` artifacts never trip its file walk), and NEVER push to `main` or publish releases without explicit user command.
- **Hard `< 500` LOC ceiling + `cargo fmt --check`**: Every file under `crates/cotouch-core/src/extractors/*.rs` and `check_rules_m2.rs` MUST stay strictly `< 500` physical lines **after** running `cargo fmt` (no dense single-line packing to dodge line limits).
- **100% offline, `root-only` default scope & 0 dirty repo files**: Zero network calls; never inspect `root.parent` (`../*`) without explicit `--peer` / `--mesh-registry`; bare `cotouch` remains 100% read-only (`0` writes to working tree or `.git/hooks`).
- **`0.0% --strict` false-block redline**: Only 100% deterministic cross-layer breaks emit `ChecklistSeverity::High` (exiting `1` under `--strict`); heuristic/coupling reminders (`BYPASS_WRITER_UNTOUCHED`, `ENUM_CONSUMER_UNTOUCHED`, `EVENT_CONSUMER_UNTOUCHED`, `CACHE_CHANNEL_UNTOUCHED`, `STORE_BYPASS_MUTATOR_UNTOUCHED`, `COHORT_AUTH_ASYMMETRY`, `COCHANGE_REMINDER`, `JS_PRECISION_LOSS_RISK`, `SPRING_PROXY_SELF_INVOCATION`, `LOMBOK_BOOLEAN_IS_WIRE_DRIFT`, `JACKSON_FORMAT_CONFLICT`) MUST be `ChecklistSeverity::Medium` (exiting `0` under `--strict` and suppressible via inline `cotouch-ack:`).
- **Layer-scoped DTO `node_id` discipline**: Keep shared contract hubs canonical (`api:<METHOD>:<canonical_path>`, `tauri_cmd:<name>`, `table:<lower_name>`, `perm:<code>`, `cache:<key>`, `topic:<name>`, `store:<id>`), while keeping frontend TS DTOs/enums namespaced (`type:fe:<Name>`, `enum:fe:<Name>`) separate from backend DTOs/enums (`type:<Name>`, `enum:<Name>`) so same-named FE/BE DTOs never overwrite each other.
- **Historical pitfall immunity (`v2.0–v4.0` & Issues `#4`–`#7`)**: Preserve `PRUNE_ALWAYS`, method-scoped `WRITES_TABLE` + 4-hop intra-class private helper write closure (preventing read-only `GET` bleed), comment-only & `log.*`/`logger.*`/`console.*` diff cancellation (`0` findings), `--src-prefix=a/ --dst-prefix=b/ --no-color --no-ext-diff`, lossy UTF-8 decoding, and `Fingerprint Spec v1` vector parity.

## Review Focus

1. **Read-Only `GET`/Query Edit Inside a Heavy Write `@Service` (`N02` & Issues `#4.4`/`#6.1`)**: Editing `getOrderSummary()` inside `TradeOrderService` (whose sibling methods `payOrder()` and private 4-hop helper `doPersistStatus()` write `trade_order`) must emit **`0` `BYPASS_WRITER_UNTOUCHED` findings**, whereas editing `payOrder()` or `doPersistStatus()` must flag untouched `@Scheduled OrderExpireJob` (`F05`) (pinned to **Task 3** `test_jvm_spring_method_scoped_4hop_private_write_closure_isolates_readonly_get` & **Task 6** `test_m2_omission_benchmark_10_faults_and_6_clean_controls`).
2. **Hostile Java 15 `"""..."""` SQL Text Blocks, `')'` Char Literals, `>600`-Char Multiline Swagger Annotations & 2-Pass Interface Route Inheritance (`v4.0` Bug #1)**: `@RestController class OrderController implements OrderApi` (with `@RequestMapping("/api/orders")` and `@GetMapping("/{id}")` declared on `interface OrderApi` and `@Override` on `OrderController`, alongside `>600`-char `@Operation` descriptions and `"""SELECT ')' FROM orders"""` text blocks) must extract `api:GET:/api/orders/{}` with `Confidence::Exact` and full `ReturnsType -> type:OrderVO` (pinned to **Task 2** `test_jvm_model_hostile_text_blocks_long_swagger_and_lombok_metadata` & **Task 3** `test_jvm_spring_2pass_interface_route_and_auth_inheritance`).
3. **Go Anonymous Embedded Structs (`BaseModel`) + `TableName()` vs Named Fields (`v4.0` Bug #2)**: `type Order struct {\n BaseModel\n OrderNo string \`json:"order_no" gorm:"column:order_no"\`\n}` + `func (Order) TableName() string { return "t_orders" }` must never swallow `OrderNo`, must emit `EMBEDS_STRUCT -> type:BaseModel` so `collect_dto_fields` inherits `BaseModel` wire fields, and must bind writes/reads to `table:t_orders` (pinned to **Task 5** `test_go_embedded_struct_fields_table_name_and_route_groups`).
4. **3-Hop Cross-Repo URL Rewrite (`Vite /dev-api` → `Nginx /mall/` → `Spring Cloud Gateway StripPrefix=1` + `server.servlet.context-path`)**: Frontend `axios.post('/dev-api/mall/orders/refund')` in `--peer web` must canonicalize and match backend `@RequestMapping("/orders") @PostMapping("/refund")` with `0` false `FE_ORPHAN_API`, and emit `HIGH FE_ORPHAN_API` when backend renames `/refund` to `/v2/refund` (`F07`) (pinned to **Task 1** `test_gateway_3hop_vite_nginx_spring_gateway_rewrite_and_fe_rbac_store`).
5. **Small-Cohort (3–4 Endpoint) Auth Asymmetry Exempting Public Markers (`v4.0` Bug #5)**: A 4-endpoint write controller (`3` endpoints with `@PreAuthorize` / `@SaCheckPermission` / `Depends(require_admin)`, `1` without) must emit `MEDIUM COHORT_AUTH_ASYMMETRY` (`exit 0` under `--strict`), and adding `@PermitAll` / `@Anonymous` / `@SaIgnore` / `AllowAny` to the 4th endpoint must yield `0` findings (pinned to **Task 6** `test_small_cohort_auth_asymmetry_medium_only_and_public_exemptions`).

---

### File Structure Map

- `Cargo.toml` & `crates/cotouch-core/Cargo.toml` — Add `[profile.release] strip = true`, `lto = "thin"`, and workspace dependencies `tree-sitter = "0.25"`, `tree-sitter-java = "0.23"`, `tree-sitter-kotlin-ng = "1.1"`, `tree-sitter-go = "0.23"`, `tree-sitter-python = "0.23"`, `quick-xml = "0.37"`.
- `tests/test_engine.py:345-352` — Add `"target" in rel_parts or "node_modules" in rel_parts` exclusion to `test_profile_required_and_no_project_hardcoding`.
- `crates/cotouch-core/src/store.rs` & `crates/cotouch-core/src/indexer.rs` — Add `Store::open_readonly_if_exists(repo_root: &Path)` for instant warm bare-`cotouch` reads on 10k-file repos, fast pure-Rust `.git/HEAD` resolution before `git.exe` fallback, and multi-language M2 extractor orchestration.
- `crates/cotouch-cli/src/{main.rs, setup_hooks.rs}` — Add top-level hidden/visible `cotouch demo` alias matching Spec §5.4 and smart IDE directory detection in `cotouch setup` (`.cursor/mcp.json`, `.windsurf/mcp.json`, `.codex/config.toml` + `AGENTS.md`, `.claude/settings.local.json`, `.mcp.json`).
- `crates/cotouch-core/src/extractors/gateway.rs` — 3-hop URL rewrite resolver (`.env`/Vite → `nginx.conf` → Spring Cloud Gateway `Path`/`StripPrefix`/`RewritePath` + `context-path`) (`< 380` LOC).
- `crates/cotouch-core/src/extractors/{ts_contracts.rs, sfc_vue.rs}` — Enrich Pinia/Zustand edges with `patched_keys` / `used_members` (`F06`) and Vue/TSX/TS RBAC directives/calls (`v-hasPermi`, `v-auth`, `hasPermi`) with `PermCode` + `GuardsAuth` edges (`F10`) while staying `< 480` LOC (`cargo fmt` clean).
- `crates/cotouch-core/src/extractors/jvm_model.rs` — `tree-sitter-{java,kotlin-ng}` Entity, 4-level DTO, Lombok/Jackson wire risk metadata, Enum, and `@Mapper` / MP `BaseMapper<E>` / `IService<E>` model extractor (`< 450` LOC).
- `crates/cotouch-core/src/extractors/jvm_spring.rs` — 2-pass Spring MVC interface/superclass route & auth inheritance, method-scoped 4-hop private helper write closure, `@Scheduled`/`@Async`/`afterCommit` deferred writers, `@Aspect` + `this.` self-invocation, JUnit `TESTS_TARGET`, and Redis/MQ/Lock/RBAC channels (`< 480` LOC).
- `crates/cotouch-core/src/extractors/mybatis_xml.rs` — `quick-xml` + `sqlparser` MyBatis `<mapper>` (`<resultMap>` POJO binding, `<sql>/<include>`, backtick SQL, `BINDS_XML`) and general `*.sql` DDL schema/column evolution (`< 420` LOC).
- `crates/cotouch-core/src/extractors/go_web.rs` — `tree-sitter-go` Gin/Echo/Fiber/Chi route groups, `EMBEDS_STRUCT` + `TableName()` / GORM `.Table(...)`, gRPC server implementations, and Go `Test*` targets (`< 420` LOC).
- `crates/cotouch-core/src/extractors/py_fastapi.rs` — `tree-sitter-python` FastAPI/Flask routes, Pydantic/SQLAlchemy models & writes, Python `Enum`, `AllowAny`/Depends auth markers, and `pytest` targets (`< 420` LOC).
- `crates/cotouch-core/src/check_rules_m2.rs` & `crates/cotouch-core/src/brief_check.rs` — M2 deterministic `HIGH` & heuristic `MEDIUM` cross-layer diff/audit rules + `cotouch-ack:` suppression (`< 480` LOC).
- `tests/golden/*.json` & `crates/cotouch-cli/tests/m2_golden_parity.rs` — Data-driven JSON golden regression suite (`10/10` faults + `0/6` clean controls, `5/5` v4 false-negatives, Issues `#4`–`#7`, hostile parsers, and `examples/demo-shop`).

---

### Task 0: M1 Audit Debt Cleanup, Fast Warm Read-Only Store & M2 Tree-Sitter/XML Crate Setup

**Files:**
- Modify: `Cargo.toml`
- Modify: `crates/cotouch-core/Cargo.toml`
- Modify: `tests/test_engine.py:345-352`
- Modify: `crates/cotouch-core/src/store.rs`
- Modify: `crates/cotouch-core/src/indexer.rs`
- Modify: `crates/cotouch-cli/src/main.rs`
- Modify: `crates/cotouch-cli/src/setup_hooks.rs`

**Interfaces:**
- Produces:
  - `Store::open_readonly_if_exists(repo_root: &Path) -> Result<Option<Self>>` (opens `.git/cotouch.sqlite` with `OpenFlags::SQLITE_OPEN_READ_ONLY` when present and at `schema_version = 5`, writing `0` WAL/SHM bytes; `index_workspace_readonly` clones/seeds `file_digests` & cached nodes into memory so unchanged files skip re-parsing while remaining 100% zero-disk-write).
  - `read_git_head_fast(norm_root: &Path) -> Option<String>` in `indexer.rs` (reads `.git/HEAD` + loose ref / `packed-refs` directly in `<0.1ms` before falling back to `git rev-parse HEAD`).
  - `cotouch demo` top-level subcommand alias in `crates/cotouch-cli/src/main.rs` and IDE-directory-aware `run_setup_install` in `setup_hooks.rs` (writes `.cursor/mcp.json` + `.cursor/rules/cotouch.mdc` iff `.cursor/` exists, `.windsurf/mcp.json` + `.windsurf/rules/cotouch.md` iff `.windsurf/` exists, `.codex/config.toml` + `AGENTS.md` block iff `.codex/` or `AGENTS.md` exists, `.claude/settings.local.json` iff `.claude/` exists or no specific IDE dir detected, plus `.mcp.json` and `.git/hooks/pre-commit`).

- [ ] **Step 1: Write failing tests for fast `.git/HEAD` / read-only cache reuse, multi-IDE `setup` detection, `cotouch demo` alias, and `tree-sitter` + `quick-xml` C/Rust linkage**

Add unit/CLI tests in `crates/cotouch-core/src/lib.rs` and `crates/cotouch-cli/tests/m1_mvp_acceptance.rs`:
```rust
#[test]
fn test_m2_task0_treesitter_grammars_and_quick_xml_link_cleanly() {
    let mut p = tree_sitter::Parser::new();
    p.set_language(&tree_sitter_java::LANGUAGE.into()).unwrap();
    p.set_language(&tree_sitter_kotlin_ng::LANGUAGE.into()).unwrap();
    p.set_language(&tree_sitter_go::LANGUAGE.into()).unwrap();
    p.set_language(&tree_sitter_python::LANGUAGE.into()).unwrap();
    let mut xml = quick_xml::Reader::from_str("<mapper namespace=\"a.B\"/>");
    assert!(xml.read_event().is_ok());
}

#[test]
fn test_setup_autodetects_cursor_windsurf_codex_without_spurious_dirs_and_demo_alias_works() {
    // Repo with `.cursor/` and `AGENTS.md` (no `.windsurf/`): `cotouch setup` writes `.cursor/mcp.json`, `.cursor/rules/cotouch.mdc`, `AGENTS.md` marked block, `.mcp.json` — and does NOT create `.windsurf/`.
    // `cotouch demo` exits 0 and prints sandbox walkthrough.
}
```

- [ ] **Step 2: Run tests to verify failure**

Run: `cargo test --workspace`
Expected: FAIL (missing `tree-sitter*`/`quick-xml` deps, `cotouch demo` subcommand, and multi-IDE detection).

- [ ] **Step 3: Update `Cargo.toml`, `tests/test_engine.py`, `store.rs`, `indexer.rs`, `main.rs`, and `setup_hooks.rs`**

Add `[profile.release] strip = true` and `lto = "thin"` plus `tree-sitter = "0.25"`, `tree-sitter-java = "0.23"`, `tree-sitter-kotlin-ng = "1.1"`, `tree-sitter-go = "0.23"`, `tree-sitter-python = "0.23"`, `quick-xml = "0.37"` to `Cargo.toml`; add `"target" in rel_parts or "node_modules" in rel_parts` in `tests/test_engine.py:347`; implement `read_git_head_fast`, `Store::open_readonly_if_exists` seeding in `index_workspace_readonly`, `cotouch demo`, and multi-IDE `setup_hooks.rs`; run `cargo fmt`.

- [ ] **Step 4: Verify `cargo fmt --check`, `cargo test --workspace`, and `test_profile_required_and_no_project_hardcoding` (WITH local `target/` present!)**

Run:
```bash
cargo fmt --all -- --check
cargo test --workspace
python -m unittest tests.test_engine.EngineTest.test_profile_required_and_no_project_hardcoding
```
Expected: PASS (`0` warnings, `test_engine.py` hygiene passes even while `target/.rustc_info.json` exists on disk).

- [ ] **Step 5: Commit**

```bash
git add Cargo.toml Cargo.lock crates/ tests/test_engine.py
git commit -m "chore(v5-m2): wire tree-sitter/quick-xml deps, fast HEAD/readonly cache, multi-IDE setup, and target hygiene"
```

---

### Task 1: 3-Hop Gateway Rewrite Chain & Frontend RBAC / Store-Patch Contract Enrichment (`gateway.rs`, `< 380` LOC)

**Files:**
- Create: `crates/cotouch-core/src/extractors/gateway.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`
- Modify: `crates/cotouch-core/src/extractors/ts_contracts.rs`
- Modify: `crates/cotouch-core/src/extractors/sfc_vue.rs`

**Interfaces:**
- Produces (`cotouch_core::extractors::gateway`):
  - `pub struct GatewayRewriteChain` with:
    - `pub fn discover(repos: &[(String, PathBuf)]) -> Result<(Self, Vec<(String, ExtractedUnit)>)>` (parses Vite/Vue proxy rewrites, `nginx.conf` / `*.conf` `location` + `proxy_pass` + `rewrite`, Spring Cloud Gateway `application*.{yml,yaml}` `routes` `Path`/`StripPrefix`/`RewritePath`, and Spring `server.servlet.context-path`, emitting `NodeKind::GatewayConfig` + `EdgeRelation::RewritesRoute`)
    - `pub fn expand_fe_url_candidates(&self, fe_alias: &str, raw_rewritten_url: &str) -> Vec<String>` (returns canonical candidate backend paths across 1–3 hops, e.g. `/dev-api/mall/orders/refund` → `["/dev-api/mall/orders/refund", "/mall/orders/refund", "/orders/refund"]`)
    - `pub fn context_path_for_repo(&self, alias: &str) -> &str`
- Enriches (`ts_contracts.rs` & `sfc_vue.rs`, strictly `< 480` LOC each after `cargo fmt`):
  - Vue template directives `v-hasPermi="..."`, `v-hasRole="..."`, `v-auth="..."`, `v-permission="..."` and TS/JSX calls `hasPermi('a:b:c')` / `<Access perm="a:b:c">` emit `NodeKind::PermCode` (`perm:<code>`, `NodeRole::ChannelKey`) and `EdgeRelation::GuardsAuth` from the owning `file:` / component node (`F10`).
  - Pinia/Zustand `Store` nodes record `"members": [...]` (union of `state`, `getters`, `actions`, and setup-store `return { ... }` keys), while consumer `ReadsStore` / `WritesStore` edges record `"used_members": [...]` and `$patch({ k1, k2 })` / `setState({ k1 })` `"patched_keys": [...]` in `meta_json` (`F06`).

- [ ] **Step 1: Write failing tests for 3-hop Vite→Nginx→Spring Cloud Gateway URL rewriting, Vue `v-hasPermi` `GuardsAuth`, and Pinia `$patch` member tracking**

```rust
#[test]
fn test_gateway_3hop_vite_nginx_spring_gateway_rewrite_and_fe_rbac_store() {
    // 1. `web/vite.config.ts` strips `/dev-api` -> `deploy/nginx.conf` (`location /mall/ { proxy_pass http://gw/; }`) -> `gateway/application.yml` (`Path=/mall/**`, `StripPrefix=1`) + `order-svc/application.yml` (`server.servlet.context-path: /svc`):
    //    Assert `expand_fe_url_candidates("web", "/mall/svc/orders/refund")` includes `"/svc/orders/refund"` and `"/orders/refund"`, and emits `GatewayConfig` + `RewritesRoute`.
    // 2. `<button v-hasPermi="['trade:order:refund']">Refund</button>` emits `GuardsAuth -> perm:trade:order:refund`.
    // 3. `authStore.$patch({ token: 'x' })` records `"patched_keys": ["token"]` on `WritesStore -> store:auth-session`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core gateway`
Expected: FAIL.

- [ ] **Step 3: Implement `gateway.rs` and enrich `ts_contracts.rs` + `sfc_vue.rs` (`cargo fmt` clean, `< 480` LOC each)**

Implement multi-hop prefix/regex rule evaluation in `gateway.rs` (`serde_yaml` for Spring Cloud Gateway + `server.servlet.context-path`, brace-aware `location`/`proxy_pass` scanner for Nginx) and add RBAC permission code + Pinia/Zustand member metadata extraction in `ts_contracts.rs` / `sfc_vue.rs`.

- [ ] **Step 4: Run tests and line-count/fmt check**

Run: `cargo fmt --all -- --check && cargo test -p cotouch-core`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/
git commit -m "feat(v5-m2): add 3-hop gateway rewrite resolver and frontend RBAC/store member contracts"
```

---

### Task 2: JVM Model Extractor — Entities, Nested DTOs, Lombok/Jackson Wire Metadata, Enums & MyBatis Mappers (`jvm_model.rs`, `< 450` LOC)

**Files:**
- Create: `crates/cotouch-core/src/extractors/jvm_model.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`

**Interfaces:**
- Consumes: `tree_sitter_java`, `tree_sitter_kotlin_ng`, `cotouch_core::schema::*`.
- Produces (`cotouch_core::extractors::jvm_model`):
  - `pub struct JvmTypeSummary { pub fqcn: String, pub simple_name: String, pub file: String, pub is_interface: bool, pub supertypes: Vec<String>, pub generic_super_args: Vec<(String, Vec<String>)>, pub role: NodeRole, pub table_name: Option<String>, pub fields: BTreeMap<String, JvmFieldMeta>, pub methods: Vec<JvmMethodDecl> }`
  - `pub struct JvmModelExtractor` with `pub fn extract_jvm_models(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<(ExtractedUnit, Vec<JvmTypeSummary>)>`

- [ ] **Step 1: Write failing tests for Java 15 text blocks, `>600`-char Swagger annotations, Entity `@TableField(exist=false)`, Lombok `boolean isXxx` / `Long` precision / Jackson `@JsonFormat`, and `@Mapper` + MP `IService<E>`**

```rust
#[test]
fn test_jvm_model_hostile_text_blocks_long_swagger_and_lombok_metadata() {
    // 1. Java class & record with `>650`-char multiline `@Schema(description = "...")`, Java 15 `"""SELECT ')' FROM t"""` text block, Lombok `@Data` package-private field `Long orderId`, primitive `boolean isVip`, and `@JsonFormat(pattern = "yyyy-MM-dd")` alongside a non-Contextual `@JsonDeserialize(using = CustomDeser.class)`:
    //    Assert `type:OrderVO` captures `orderId`, `vip`/`isVip` (`lombok_boolean_is_drift`), `js_precision_risks: ["orderId"]`, and `jackson_format_conflicts`.
    // 2. `@TableName("trade_order") class TradeOrderDO` with `@TableField(exist = false) private String displayLabel;` excludes `displayLabel` from persisted `db_columns` while keeping persisted `amount_cents` (`N04`).
    // 3. `@Mapper interface OrderMapper extends BaseMapper<TradeOrderDO>` records `unannotated_methods` vs `@Select` `annotated_methods` (`N03`) and MP generic entity `TradeOrderDO` (`#4.1`).
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core jvm_model`
Expected: FAIL.

- [ ] **Step 3: Implement `jvm_model.rs` using `tree-sitter-java` and `tree-sitter-kotlin-ng` (`< 450` LOC)**

Walk CST `class_declaration`, `interface_declaration`, `enum_declaration`, `record_declaration` (and Kotlin `class_declaration` / `object_declaration`), extracting `package`, `supertypes` + generic type arguments (`BaseMapper<E>`, `IService<E>`, `ServiceImpl<M, E>`), `@TableName`/`@Table(name=...)` persisted vs `@TableField(exist=false)`/`@Transient`/`static` fields, `@JsonProperty` wire names, Lombok `boolean isXxx` / `Long` > `2^53-1` / Jackson `@JsonFormat` vs non-Contextual custom deserializer metadata, Java `enum` constants (`NodeKind::EnumType`), and `@Mapper` interface abstract vs `@Select/@Update/@Insert/@Delete/@*Provider` methods.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo fmt --all -- --check && cargo test -p cotouch-core jvm_model`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/
git commit -m "feat(v5-m2): add tree-sitter JVM entity, DTO, Lombok/Jackson, enum, and mapper model extractor"
```

---

### Task 3: JVM Spring 2-Pass Extractor — Interface Inheritance, Method-Scoped 4-Hop Write Closure, AOP & Channels (`jvm_spring.rs`, `< 480` LOC)

**Files:**
- Create: `crates/cotouch-core/src/extractors/jvm_spring.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`

**Interfaces:**
- Consumes: `Vec<JvmTypeSummary>` (Task 2), `GatewayRewriteChain` (Task 1), `tree_sitter_java` / `tree_sitter_kotlin_ng`.
- Produces (`cotouch_core::extractors::jvm_spring`):
  - `pub fn extract_jvm_spring_workspace(ctx: &RepoContext<'_>, files: &[(String, String)], models: &[JvmTypeSummary], gateway: &GatewayRewriteChain, xml_method_tables: &HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)>) -> Result<Vec<(String, ExtractedUnit)>>`

- [ ] **Step 1: Write failing tests for 2-pass `OrderController implements OrderApi` route/auth inheritance, method-scoped 4-hop private helper write closure (`GET` isolation), `@Scheduled`/`@Async`/`afterCommit` deferred writers, `@Aspect` + `this.` self-invocation, and Redis/MQ/RBAC channels**

```rust
#[test]
fn test_jvm_spring_2pass_interface_route_and_auth_inheritance() {
    // `interface OrderApi` declares `@RequestMapping("/api/orders")` and `@PreAuthorize("hasAuthority('order:read')") @GetMapping("/{id}") Result<OrderVO> getOrder(@PathVariable Long id);`
    // `@RestController class OrderController implements OrderApi` writes `@Override public Result<OrderVO> getOrder(Long id) { ... }` (with local `Result<OrderVO> res = ...; return res;` folding).
    // Assert endpoint `api:GET:/api/orders/{}` is emitted with `ReturnsType -> type:OrderVO` and `GuardsAuth -> perm:order:read`.
}

#[test]
fn test_jvm_spring_method_scoped_4hop_private_write_closure_isolates_readonly_get() {
    // `TradeOrderService`: `getOrderSummary` calls `orderMapper.selectById` (read-only); `payOrder` -> `private step1()` -> `private step2()` -> `private persist()` -> `orderMapper.updateStatus` (`WRITES_TABLE -> table:trade_order`).
    // Assert `payOrder` owns `WRITES_TABLE(table:trade_order)` with method line span, while `getOrderSummary` has ONLY `READS_TABLE(table:trade_order)` and NEVER `WRITES_TABLE`!
    // Also verify `@Scheduled` / `@Async` / `afterCommit()` writers carry `"deferred": true` metadata, and `this.transactionalHelper()` inside `@Service` records `spring_self_invocation`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core jvm_spring`
Expected: FAIL.

- [ ] **Step 3: Implement 2-pass `jvm_spring.rs` (`< 480` LOC)**

Implement:
1. **Pass 1**: Parse controller/interface/abstract-base `@RequestMapping`/`@{Get,Post,Put,Delete,Patch}Mapping` (including array paths `{"/a", "/b"}` and custom meta-controllers), auth annotations (`@PreAuthorize`, `@SaCheckPermission`, `@RequiresPermissions`, `@Secured`, plus explicit public `@PermitAll`, `@Anonymous`, `@SaIgnore`), method call graphs, inline `JdbcTemplate` / `@Update` SQL, MP `IService<E>`/`ServiceImpl<M,E>` inherited write methods (`save*`/`update*`/`remove*`), Redis (`opsFor*`/`delete`/`@Cacheable`/`@CacheEvict`) & Redisson/lock keys, RabbitMQ/Kafka/RocketMQ (`convertAndSend`/`@RabbitListener`/`@KafkaListener`/`@RocketMQMessageListener`), Enum constant references, `@Scheduled`/`@XxlJob`/`@Async`/`TransactionSynchronization.afterCommit`/`@TransactionalEventListener` deferred flags, `@Aspect` + intra-class `this.foo()` `@Transactional`/`@Async`/`@Cacheable` proxy self-invocation, sibling subclass override matrices, and JUnit `@Test` `TESTS_TARGET`.
2. **Pass 2**: Propagate interface/superclass class-prefix + method routes, parameter/return DTO types (unwrapping `Result<T>` / `ResponseEntity<T>` / `CommonResult<T>`), and auth annotations down `IMPLEMENTS` edges to concrete controllers; compute up to 4-hop intra-class private helper + Service→Mapper method write/read table closures so every method span records its exact `ReadsTable`/`WritesTable` set without leaking across sibling read-only methods.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo fmt --all -- --check && cargo test -p cotouch-core jvm_spring`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/
git commit -m "feat(v5-m2): add 2-pass Spring interface inheritance, method-scoped 4-hop write closure, and channels"
```

---

### Task 4: MyBatis XML & Multi-Repo SQL DDL Extractor (`mybatis_xml.rs`, `< 420` LOC)

**Files:**
- Create: `crates/cotouch-core/src/extractors/mybatis_xml.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`

**Interfaces:**
- Consumes: `quick_xml`, `sqlparser`, `JvmTypeSummary` (Task 2).
- Produces (`cotouch_core::extractors::mybatis_xml`):
  - `pub struct MybatisWorkspaceSummary { pub method_tables: HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)>, pub xml_units: Vec<(String, ExtractedUnit)>, pub sql_units: Vec<(String, ExtractedUnit)> }`
  - `pub fn extract_mybatis_and_sql_workspace(ctx: &RepoContext<'_>, xml_files: &[(String, String)], sql_files: &[(String, String)], jvm_models: &mut [JvmTypeSummary]) -> Result<MybatisWorkspaceSummary>`

- [ ] **Step 1: Write failing tests for `<mapper namespace>`, `<resultMap id="BaseResultMap">` unannotated POJO table binding, cross-XML `<sql>/<include>`, backtick `` `db`.`table` ``, and version-ordered SQL DDL**

```rust
#[test]
fn test_mybatis_xml_resultmap_pojo_binding_cross_xml_include_and_backtick_sql() {
    // 1. Plain POJO `OrderRecord` (no `@TableName`!) referenced by `<resultMap id="BaseResultMap" type="acme.OrderRecord">` with `<result column="amount_cents" property="amountCents"/>` + `<select id="findById" resultMap="BaseResultMap">SELECT <include refid="Common.Cols"/> FROM `mall_db`.`trade_order` WHERE id = #{id}</select>`:
    //    Assert `OrderRecord` is promoted to `NodeRole::Entity` mapped to `table:trade_order` (`v2.9` MBG rule), `BINDS_XML` links `OrderMapper -> mapper_xml`, `<resultMap>` `column_props` are recorded on `MapperXml` `meta_json`, and `(OrderMapper, updateStatus)` maps to `WRITES_TABLE(table:trade_order)`.
    // 2. `db/migration/V1__init.sql` + `V2__add_risk_flag.sql` (`ALTER TABLE trade_order ADD COLUMN risk_flag VARCHAR(16)`) updates `table:trade_order` columns in version order.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core mybatis_xml`
Expected: FAIL.

- [ ] **Step 3: Implement `mybatis_xml.rs` using `quick-xml` and `sqlparser` (`< 420` LOC)**

Two-pass XML scan: Pass 1 collects `<sql id="...">` fragments across namespaces and `<resultMap>` `(column, property)` pairs; Pass 2 expands `<include refid="..."/>`, strips MyBatis dynamic tags (`<if>`, `<where>`, `<set>`, `<foreach>`) and replaces `#{...}`/`${...}` placeholders with `'__p'` so `sqlparser` cleanly extracts backtick/schema-qualified read & write tables per `<select|insert|update|delete id>`, binds unannotated `<resultMap>` POJOs to the queried primary table, emits `NodeKind::MapperXml` + `EdgeRelation::BindsXml`, and replays all repo `.sql` migration/schema files (`db/migration/*.sql`, `sql/*.sql`, `migrations/*.sql`) in natural version order.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo fmt --all -- --check && cargo test -p cotouch-core mybatis_xml`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/
git commit -m "feat(v5-m2): add quick-xml MyBatis mapper/resultMap and multi-path SQL DDL extractor"
```

---

### Task 5: Go (`EMBEDS_STRUCT` + `TableName()` + Web/gRPC) & Python (`FastAPI` + `SQLAlchemy`) Extractors (`go_web.rs` & `py_fastapi.rs`, `< 420` LOC each)

**Files:**
- Create: `crates/cotouch-core/src/extractors/go_web.rs`
- Create: `crates/cotouch-core/src/extractors/py_fastapi.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`

**Interfaces:**
- Consumes: `tree_sitter_go`, `tree_sitter_python`, `cotouch_core::schema::*`.
- Produces:
  - `pub struct GoWebExtractor` implementing `LanguageExtractor` for `.go`
  - `pub struct PyFastApiExtractor` implementing `LanguageExtractor` for `.py`

- [ ] **Step 1: Write failing tests for Go anonymous embedded struct `BaseModel` + `TableName()` + Gin nested route groups and Python FastAPI `APIRouter` + Pydantic/SQLAlchemy + `AllowAny`**

```rust
#[test]
fn test_go_embedded_struct_fields_table_name_and_route_groups() {
    // `type BaseModel struct { ID int64 `json:"id"` }`
    // `type Order struct {\n  BaseModel\n  OrderNo string `json:"order_no" gorm:"column:order_no"`\n}`
    // `func (Order) TableName() string { return "t_orders" }`
    // `v1 := r.Group("/api/v1"); orders := v1.Group("/orders"); orders.POST("/:id/pay", payHandler)`
    // Assert: `type:Order` has field `order_no` (never swallowed by `BaseModel`), `EMBEDS_STRUCT -> type:BaseModel`, `js_precision_risks: ["id"]` on `BaseModel`, `table:t_orders` binding, and `api:POST:/api/v1/orders/{}/pay`.
}

#[test]
fn test_python_fastapi_router_pydantic_sqlalchemy_and_pytest() {
    // `router = APIRouter(prefix="/api/orders")` + `@router.post("/{order_id}/cancel", response_model=OrderOut)` + SQLAlchemy `class OrderModel(Base): __tablename__ = "trade_order"` + `OrderStatus(str, Enum)` + `def test_cancel_order(): ...`
    // Assert `api:POST:/api/orders/{}/cancel`, `ReturnsType -> type:OrderOut`, `Entity -> table:trade_order`, `EnumType`, and `TestsTarget`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core go_web py_fastapi`
Expected: FAIL.

- [ ] **Step 3: Implement `go_web.rs` and `py_fastapi.rs` (`< 420` LOC each)**

In `go_web.rs`, walk `tree-sitter-go` `type_spec` / `struct_type`: distinguish anonymous embedded `field_declaration` (`type_identifier` / `pointer_type` / `qualified_type` with 0 `field_identifier` names → `EdgeRelation::EmbedsStruct`) from named fields (parsing `json:"..."` and `gorm:"column:..."` struct tags and `int64`/`uint64` precision risks), bind receiver `TableName()` & GORM `.Table("...")`, resolve Gin/Echo/Fiber/Chi `Group` prefixes, gRPC `Register*Server`, and `func Test*` `TESTS_TARGET`. In `py_fastapi.rs`, walk `tree-sitter-python` `APIRouter(prefix=...)` / `@app.{get,post,...}` / Flask `@bp.route`, Pydantic `BaseModel` fields, SQLAlchemy `__tablename__` & `Column`/`mapped_column`, `Enum` subclasses, `Depends(...)` vs `AllowAny`/`@public` auth markers, and `def test_*` `TESTS_TARGET`.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo fmt --all -- --check && cargo test -p cotouch-core go_web py_fastapi`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/src/extractors/
git commit -m "feat(v5-m2): add tree-sitter Go embedded-struct/web and Python FastAPI/SQLAlchemy extractors"
```

---

### Task 6: M2 Relational Check Rules, Small-Cohort Auth Symmetry & Multi-Stack Workspace Indexer Wiring (`check_rules_m2.rs`, `< 480` LOC)

**Files:**
- Create: `crates/cotouch-core/src/check_rules_m2.rs`
- Modify: `crates/cotouch-core/src/indexer.rs`
- Modify: `crates/cotouch-core/src/brief_check.rs`
- Modify: `crates/cotouch-core/src/lib.rs`

**Interfaces:**
- Consumes: Tasks 1–5 extractors, `Store`, `GraphSnap`, semantic `git diff` hunks & method spans.
- Produces (`cotouch_core::check_rules_m2`):
  - `pub(crate) fn evaluate_m2_rules(root: &Path, store: &Store, g: &GraphSnap, opts: &CheckOptions, touched_files: &[String], raw_diff_by_file: &HashMap<String, FileDiffHunks>, findings: &mut Vec<CheckFinding>) -> Result<()>`
  - Rules enforced:
    - **`HIGH` (deterministic breaks)**: `UNBOUND_MAPPER_XML_METHOD` (`F01`), `DDL_COLUMN_UNSYNCED` on mapped Entity (`F02`), `ENTITY_FIELD_UNSYNCED` on explicit `<resultMap>` >= 3 columns (`F03`), `STORE_MEMBER_MISSING` when `$patch` / used store key was removed from Pinia/Zustand store (`F06`), `PERMISSION_CODE_UNSYNCED` when backend/frontend RBAC permission code was renamed/removed leaving peer `v-hasPermi` / `@PreAuthorize` orphaned (`F10`), plus gateway-aware `FE_ORPHAN_API` (`F07`).
    - **`MEDIUM` (non-blocking advisories, `exit 0` under `--strict`, suppressible via `cotouch-ack:`)**: `ENUM_CONSUMER_UNTOUCHED` (`F04`), `BYPASS_WRITER_UNTOUCHED` (method-scoped! Only fires when an actual table-writing method/SQL statement is edited while a `@Scheduled`/`@Async`/`afterCommit` deferred writer or unshared sibling table writer is untouched — `F05` vs `N02`), `STORE_BYPASS_MUTATOR_UNTOUCHED` (`F06`), `EVENT_CONSUMER_UNTOUCHED` (`F08`), `CACHE_CHANNEL_UNTOUCHED` (`F09`), `COHORT_AUTH_ASYMMETRY` (`>= 3` write endpoints in same controller/router prefix where 1 lacks auth and carries no `@PermitAll`/`@Anonymous`/`@SaIgnore`/`AllowAny`/`@Public`), `SPRING_PROXY_SELF_INVOCATION`, `LOMBOK_BOOLEAN_IS_WIRE_DRIFT`, `JACKSON_FORMAT_CONFLICT`, `SIBLING_OVERRIDE_ASYMMETRY`.

- [ ] **Step 1: Write failing tests for all `F01..F10` faults, `N01..N06` clean controls, 4-endpoint `COHORT_AUTH_ASYMMETRY` + `@PermitAll` exemption, and `cotouch-ack:` suppression**

```rust
#[test]
fn test_small_cohort_auth_asymmetry_medium_only_and_public_exemptions() {
    // 4 `@PostMapping` endpoints on `OrderController`: 3 have `@PreAuthorize("hasAuthority('order:write')")`, 1 lacks it -> emits `MEDIUM` `COHORT_AUTH_ASYMMETRY` (`high_count == 0`).
    // Annotate the 4th endpoint with `@PermitAll` or `@SaIgnore` -> `0` findings.
}

#[test]
fn test_m2_omission_benchmark_10_faults_and_6_clean_controls() {
    // Execute all 10 faults (F01..F10) and 6 clean controls (N01..N06) from `benchmarks/run_omission_benchmark.py`:
    // Assert 10/10 faults caught (pointing to exact `expectedMissingFile`) and 0/6 false alarms on N01..N06 (`F1 = 1.0000`).
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core check_rules_m2`
Expected: FAIL.

- [ ] **Step 3: Wire M2 extractors into `indexer.rs` and implement `check_rules_m2.rs` (`< 480` LOC, keeping `indexer.rs` and `brief_check.rs` `< 450` LOC)**

Route `.java`/`.kt`, `*Mapper.xml`/`mapper/**/*.xml`, `.sql`, `.go`, `.py`, and gateway configs (`nginx.conf`, `application*.{yml,yaml,properties}`, `vite.config.*`) through `indexer.rs` (running `GatewayRewriteChain::discover`, `JvmModelExtractor`, `extract_mybatis_and_sql_workspace`, and `extract_jvm_spring_workspace` cleanly when JVM/XML/SQL/Gateway digests change), match `CallsHttp` against `GatewayRewriteChain::expand_fe_url_candidates` + backend `context-path`, and implement `evaluate_m2_rules` with line-hunk→method-span scoping and `cotouch-ack:` `MEDIUM` filtering.

- [ ] **Step 4: Run test to verify pass**

Run: `cargo fmt --all -- --check && cargo test -p cotouch-core`
Expected: PASS (`10/10` faults, `0/6` clean controls, small-cohort auth symmetry all green).

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-core/
git commit -m "feat(v5-m2): wire polyglot backend extractors and relational check rules passing 10/10 benchmark"
```

---

### Task 7: Cross-Language JSON Golden Test Suite (`tests/golden/*.json`) & End-to-End M2 Acceptance Gate

**Files:**
- Create: `tests/golden/jvm_spring_mybatis.json`
- Create: `tests/golden/go_python_polyglot.json`
- Create: `tests/golden/gateway_channels_issues_4_to_7.json`
- Create: `tests/golden/hostile_parsers_and_clean_controls.json`
- Create: `crates/cotouch-cli/tests/m2_golden_parity.rs`

**Interfaces:**
- Consumes: Compiled `cotouch` CLI binary (`check`, `brief`, `slice`, `status`) and JSON fixture schema:
  `GoldenCase { id, category, files, peers, git_edits, command, assert_high_codes, assert_medium_codes, assert_zero_findings, assert_target_files, assert_brief_hits, assert_strict_exit_code }`.
- Produces: Permanent language-agnostic golden contract suite (`>= 80` fixture cases / `>= 150` assertions) encoding every non-retired historical edge case from `tests/test_engine.py`, `benchmarks/run_omission_benchmark.py`, `examples/demo-shop`, Issues `#4`–`#7`, and all 5 `v4.0` false-negative fixes.

- [ ] **Step 1: Author the 4 JSON golden suites (`>= 80` cases) and `m2_golden_parity.rs` runner**

Cover in `tests/golden/*.json`:
1. `jvm_spring_mybatis.json` (25+ cases): Spring 2-pass interface inheritance (`OrderController implements OrderApi`), array `@RequestMapping`, custom meta-controller, 4-level nested DTOs + `Result<T>` local variable folding, Lombok package-private fields + `boolean isXxx` + `Long` > `2^53-1` + Jackson `@JsonFormat` vs non-Contextual deserializer, MP `IService<E>`/`ServiceImpl<M,E>` XML-less writes, MBG `<resultMap id="BaseResultMap">` unannotated POJO reverse binding, cross-XML `<sql>/<include>`, backtick `` `db`.`table` ``, `@Async` / `afterCommit()` / `@Scheduled` deferred bypass writers, `@Aspect` + `this.` self-invocation, sibling override asymmetry.
2. `go_python_polyglot.json` (18+ cases): Go `BaseModel` anonymous embedded struct + `TableName()` + GORM `.Table(...)` + Gin nested `Group` + gRPC `.proto` implementation; Python FastAPI `APIRouter` + Pydantic + SQLAlchemy `__tablename__` + `Enum` + `AllowAny`; JUnit / Go `Test*` / `pytest` `affected_tests`.
3. `gateway_channels_issues_4_to_7.json` (20+ cases): All `F01..F10` omission faults, 3-hop Vite→Nginx→Spring Gateway + `context-path`, 2-hop cross-file TS HTTP wrapper (`postRequestForm -> request -> axios`), `<el-form-item prop>` vs `<el-table-column prop>` separation, pure Node server (`Koa`/`Express`/`NestJS`) router isolation, `PRUNE_ALWAYS` (`unpackage/`, `uni_modules/`), `root-only` sibling isolation vs multi-`--peer` namespace isolation, Redis/RabbitMQ/Kafka/RocketMQ/RBAC channels, 3–4 endpoint `COHORT_AUTH_ASYMMETRY` + `@PermitAll`/`@SaIgnore`/`AllowAny` exemptions, `examples/demo-shop` end-to-end audit.
4. `hostile_parsers_and_clean_controls.json` (18+ cases): All `N01..N06` clean controls (`0` findings), `>600`-char Swagger annotations, Java 15 `"""..."""` text blocks with `')'` & `;`, JS `http://` URLs beside `//` comments, trailing-comment & `log.*`/`logger.*`/`console.*` diff cancellation, `diff.noprefix=true` gitconfig immunity, non-UTF8 legacy file resilience, `cotouch-ack:` `MEDIUM` suppression, and mechanical AST/LOC guard asserting `cargo fmt --check` + `< 500` lines on every `crates/cotouch-core/src/extractors/*.rs` and `check_rules_m2.rs`.

- [ ] **Step 2: Run `m2_golden_parity` and fix any uncovered edge cases until 100% green**

Run: `cargo test -p cotouch-cli --test m2_golden_parity`
Expected: PASS (`80+` golden cases, `10/10` faults, `0/6` clean controls, `5/5` v4 false-negatives, `0.0% --strict` false blocks).

- [ ] **Step 3: Run the complete mandatory Rust + frozen Python/Node verification gate suite**

Run:
```bash
cargo fmt --all -- --check
RUSTFLAGS="-D warnings" cargo test --workspace
python tests/test_engine.py
python gates/pytest/test_cotouch_gate.py -v
node --test gates/vitest/cotouchGate.mjs
python scripts/cotouch_cli.py verify --root examples/demo-shop --strict-100
python benchmarks/run_omission_benchmark.py
```
Expected: Every single command exits `0` (`0` compiler warnings, all Rust M1+M2 unit/golden tests green, all 106 frozen Python tests green even with default `target/` dir, `10/10` omission benchmark `F1 = 1.0000`).

- [ ] **Step 4: Commit**

```bash
git add tests/golden/ crates/
git commit -m "test(v5-m2): add 80+ cross-language JSON golden parity suite and pass full M2 acceptance gate"
```
