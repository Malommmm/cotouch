# cotouch v5 — Milestone 3 (Ecosystem Extensions, Visual Dashboard, Real-Repo Gate, Legacy Python Retirement & Release Readiness) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Complete `cotouch v5` on branch `v5` by adding `<500 LOC` modular extension plugins (`Next.js`, `Prisma/Drizzle/Zod + TanStack Query/SWR`, `Svelte 4/5`, `uni-app`), upgrading the `1440x900`-verified offline HTML graph/checklist dashboard, passing the `80+` real-commit multi-stack benchmark gate (`0.0% --strict` false-block, `< 5%` `MEDIUM` noise), retiring the 50k LOC legacy Python regex engine, and staging unified `5.0.0` `pip` + `npx` dual-channel packaging, CI/CD, `SKILL.md`, and `<160`-line bilingual READMEs (without pushing to `main` or publishing).

**Architecture:** Four self-contained `<450 LOC` extractor plugins (`ts_nextjs.rs`, `ts_orm_query.rs`, `sfc_svelte.rs`, `uniapp.rs`) plug into `cotouch-core` alongside M1/M2 extractors without bloating `stores.rs` (`484` lines). `export_html.rs` renders a zero-CDN single-file multi-lane interactive SVG/HTML CPG & live checklist dashboard verified in headless Chromium at `1440x900`. Benchmark runners (`benchmarks/run_*.py`) execute the compiled native Rust `cotouch` binary (`cotouch check --base <sha>~1 --json`) across real open-source repositories; once all gates pass, `engine/cotouch/fingerprint_vectors.json` moves to `gates/fingerprint_vectors.json`, `engine/` and legacy v4 Python tests/docs are deleted, and `pyproject.toml` (`maturin bindings = "bin"`), `npm/cotouch`, GitHub Actions workflows, and `<160`-line docs cut over cleanly to `5.0.0`.

**Tech Stack:** Rust 2021 (`1.82+`), `oxc_*`, `syn`, `tree-sitter` (`java`, `kotlin-ng`, `go`, `python`), `quick-xml`, `sqlparser`, `rusqlite` (`bundled` + FTS5), `maturin` (`bindings = "bin"`), Node.js 20 (`npm/cotouch` + `gates/vitest`), Python 3.10+ (`gates/pytest` + benchmark/hygiene runners), headless Edge/Chrome (`1440x900` DOM layout verification).

**Spec:** `docs/superpowers/specs/2026-12-28-cotouch-v5-architecture-design.md`

## Global Constraints

- **Strictly stay on branch `v5` — NO unapproved releases**: NEVER merge or push to `main`, create Git tags, or publish PyPI/npm/GitHub releases. All M3 deliverables are committed cleanly on branch `v5` ready for user sign-off.
- **Hard `< 500` LOC ceiling + `cargo fmt --all -- --check`**: Every `.rs` file under `crates/cotouch-core/src/extractors/**`, `crates/cotouch-core/src/check_rules_m2/**`, and `crates/cotouch-cli/src/export_html.rs` MUST stay strictly `< 500` physical lines **after** `cargo fmt`. Do NOT add lines to `extractors/ts_contracts/stores.rs` (`484` lines); place TanStack Query / SWR / ORM logic in `extractors/ts_orm_query.rs`.
- **100% offline runtime, `root-only` default scope & 0 dirty repo files**: Zero network requests inside `cotouch` runtime or `cotouch export` HTML (`0` external CDN `<script>`/`<link>`/`url(http...)`); bare `cotouch` remains 100% zero-disk-write.
- **`0.0% --strict` false-block & `< 5.0%` `MEDIUM` real-repo noise redlines**: Across `80+` real historical commits replayed via `cotouch check --base <sha>~1 --strict`, `HIGH` findings MUST equal **`0`** (`0.0%`), and commits emitting `MEDIUM` advisories MUST stay **`< 5.0%`**.
- **Preserve Frozen `Fingerprint Spec v1` & Portable Zero-Dep `gates/`**: Before removing `engine/`, move `engine/cotouch/fingerprint_vectors.json` byte-for-byte to `gates/fingerprint_vectors.json` and update `gates/{pytest,vitest,junit}` + Rust vector tests so all 3 language gates continue passing with `0` dependencies.
- **Documentation & Manifest Discipline**: Both `README.md` and `README.zh-CN.md` MUST stay strictly **`< 160` lines**; all external links in `skills/cotouch/SKILL.md` MUST use `https://`; sync identical version `"5.0.0"` across `Cargo.toml`, `pyproject.toml`, `npm/cotouch/package.json`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, and `gemini-extension.json`.

## Review Focus

1. **Next.js App Router Route Groups `(marketing)` / Dynamic Segments `[...slug]` & `'use server'` Inline vs File Directives**: `app/(shop)/api/orders/[id]/route.ts` (`export async function POST`) must strip parenthesized route groups to emit `api:POST:/api/orders/{}` (NOT `/api/(shop)/orders/[id]`), and breaking an exported `'use server'` function imported by a client `.tsx` component must emit `HIGH SERVER_ACTION_BROKEN` without false-flagging non-action helpers (pinned to **Task 1** `test_nextjs_route_groups_server_actions_prisma_drizzle_zod_and_tanstack_query`).
2. **Svelte 5 Runes (`$state`, `$derived`, `$props`) + `uni-app` `#ifdef MP-WEIXIN` Platform-Tagged Giant-Page Slicing**: Slicing a `.svelte` page using `let form = $state({ coupon: '' })` or a `.vue` `uni-app` page with `<!-- #ifdef MP-WEIXIN -->` / `// #ifdef H5` blocks and `pages.json` subPackages must preserve exact 1-based line spans, attach `platform_tag` (`MP-WEIXIN` / `H5`), and extract `uni.request` 2-hop wrapper calls (pinned to **Task 2** `test_svelte5_runes_slice_and_uniapp_ifdef_pages_json_contracts`).
3. **Offline HTML Dashboard Zero-CDN & `1440x900` Zero-Overlap / Zero-Console-Error Proof**: `cotouch export --checklist --out dashboard.html` on a multi-layer workspace containing XSS-hostile node names (`<img src=x onerror=alert(1)>`) must contain `0` external `http://`/`https://` asset URLs, escape all untrusted strings, and render in headless Edge/Chrome at `1440x900` with `0` JS console errors and `0` overlapping `.pill` / `.node-card` bounding boxes (pinned to **Task 3** `test_export_html_zero_cdn_xss_safe_and_headless_1440x900_zero_overlap`).
4. **Real-Repo `// cotouch-ack: <TargetClassOrRule>` Suppression & `--base <sha>~1` Historical Replay**: Real repositories (e.g. `macrozheng/mall`) use `// cotouch-ack: OrderTimeOutCancelTask, OmsOrderServiceImpl` naming target classes/files as well as rule codes, and shallow/root commits must not crash `cotouch check --base` (pinned to **Task 0** `test_check_base_range_target_stem_cotouch_ack_and_clean_spring_service_nodes` & **Task 4** real-repo `0/80+` `HIGH` gate).
5. **Zero Dangling `engine/cotouch` References After 50k LOC Python Retirement**: Deleting `engine/` and `scripts/cotouch_cli.py` must leave `0` broken references across `gates/`, `benchmarks/`, `hooks/`, `.github/workflows/`, `Dockerfile`, `mcp.json`, `pyproject.toml`, and `skills/`, mechanically enforced by `tests/test_repo_hygiene.py` and an actual `maturin` / binary wheel smoke check (pinned to **Task 5** & **Task 6** `tests/test_repo_hygiene.py`).

---

### File Structure Map

- `crates/cotouch-core/src/extractors/jvm_model/emit.rs` — Filter pure `@Service`/`@Component`/`@Controller`/`@Aspect` bean classes out of spurious `NodeRole::Dto` `type:*` emission.
- `crates/cotouch-core/src/check_rules_m2/rbac_ack.rs` — Match `cotouch-ack:` against target file stem / target symbol name as well as rule code and `*`.
- `crates/cotouch-cli/src/{main.rs, mcp_stdio.rs}` — Add `--base <ref_or_range>` to `cotouch check` & MCP `cotouch_check`, support `post-edit`/`pre-edit` hook aliases in `cotouch hook`, and delegate HTML rendering to `export_html.rs`.
- `crates/cotouch-core/src/extractors/ts_nextjs.rs` — Next.js App Router `route.{ts,js}` (`(group)` stripping, `[param]`/`[...slug]` canonicalization) & `'use server'` Server Actions (`< 420` LOC).
- `crates/cotouch-core/src/extractors/ts_orm_query.rs` — Prisma `schema.prisma` (`@@map`, `@map`), Drizzle ORM (`pgTable`/`mysqlTable`/`sqliteTable`), Zod `z.object`, and TanStack Query `queryKey` ↔ `invalidateQueries` / SWR cache channels (`< 450` LOC).
- `crates/cotouch-core/src/extractors/sfc_svelte.rs` — Zero-Node `.svelte` (Svelte 4 + Svelte 5 Runes `$state`/`$derived`/`$effect`/`$props`) region skeleton, slicer & `<script>` contract extractor (`< 430` LOC).
- `crates/cotouch-core/src/extractors/uniapp.rs` — `pages.json` (`pages` + `subPackages`) routes, `#ifdef`/`#ifndef` `platform_tag` scanner, and `uni.request` HTTP seed support (`< 380` LOC).
- `crates/cotouch-cli/src/export_html.rs` — Zero-CDN multi-lane swimlane CPG + live checklist & timeline HTML dashboard (`< 450` LOC).
- `benchmarks/{run_omission_benchmark.py, run_real_repo_audit.py, run_v5_real_repo_gate.py, README.md, results/*.json}` — Native Rust `cotouch`-powered benchmark suite (`0` Python `engine/` imports).
- `gates/{fingerprint_vectors.json, pytest/test_cotouch_gate.py, vitest/cotouchGate.mjs, junit/CotouchGateTest.java}` — Relocated frozen `Fingerprint Spec v1` vectors and updated portable zero-dep language gates.
- `tests/test_repo_hygiene.py` — Permanent repository hygiene & release-invariant test (`< 140` LOC: manifest `5.0.0` version parity, `<160`-line `README*` cap, `https://` skill links, `0` banned internal tokens, `0` dangling `engine/cotouch` or `cotouch_cli.py` references).
- `pyproject.toml`, `npm/cotouch/package.json`, `npm/scripts/stage-platform-packages.mjs`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `gemini-extension.json`, `mcp.json`, `hooks/{hooks.json, pre-commit}`, `Dockerfile`, `.github/workflows/{ci.yml, publish-pypi.yml}`, `skills/cotouch/SKILL.md`, `README.md`, `README.zh-CN.md`, `AGENTS.md`, `CONTRIBUTING.md`, `docs/guide-zero-config.md`, `references/error-codes.md`, `CHANGELOG.md` — Final `v5.0.0` single-binary cutover manifests, workflows, and documentation.

---

### Task 0: M2 Polish — `--base <ref_or_range>` CLI/MCP Flag, Target-Stem `cotouch-ack:` & Clean Spring Bean Nodes

**Files:**
- Modify: `crates/cotouch-core/src/extractors/jvm_model/emit.rs`
- Modify: `crates/cotouch-core/src/check_rules_m2/rbac_ack.rs`
- Modify: `crates/cotouch-cli/src/main.rs`
- Modify: `crates/cotouch-cli/src/mcp_stdio.rs`

**Interfaces:**
- Produces:
  - `CheckArgs.base: Option<String>` (`--base <ref_or_range>` on `cotouch check` and `"base"` in MCP `cotouch_check`, converting single commit ref `<sha>` to `<sha>..HEAD` or passing `<a..b>` after `is_safe_git_range` validation).
  - `cotouch hook pre-edit` / `cotouch hook post-edit` accepted gracefully in `run_hook_cmd` (refreshing diff ledger and exiting `0`).
  - `cotouch-ack:` matching `<RULE_CODE>`, `*`, OR target file stem / target class name (e.g. `// cotouch-ack: OrderTimeOutCancelTask, OmsOrderServiceImpl`).
  - Pure Spring `@Service`/`@Component`/`@RestController`/`@Controller`/`@Aspect`/`@Configuration` classes without `@Entity`/`@TableName` or DTO/VO suffixes no longer emit redundant `NodeRole::Dto` `type:<ClassName>` nodes.

- [ ] **Step 1: Write failing tests for `cotouch check --base HEAD~1`, target-class `// cotouch-ack: OrderExpireJob`, `cotouch hook post-edit`, and clean `OrderService` nodes**

```rust
#[test]
fn test_check_base_range_target_stem_cotouch_ack_and_clean_spring_service_nodes() {
    // 1. Commit a `BYPASS_WRITER_UNTOUCHED` edit + a `HIGH` break across two commits; verify `cotouch check --base HEAD~1 --json` inspects only `HEAD~1..HEAD`.
    // 2. Add `// cotouch-ack: OrderExpireJob` in `TradeOrderService.java` -> suppresses `MEDIUM BYPASS_WRITER_UNTOUCHED` targeting `OrderExpireJob.java` while never suppressing `HIGH`.
    // 3. `OrderService` (`@Service`) emits `fn:...::OrderService.*` and `file:...`, NOT `type:OrderService` with `NodeRole::Dto`.
    // 4. `cotouch hook post-edit` exits `0`.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test --workspace`
Expected: FAIL.

- [ ] **Step 3: Implement `--base`, target-stem `cotouch-ack:`, hook stage aliases, and Spring bean `TypeContract` filtering**

Validate git range tokens against flag injection (`!s.starts_with('-')`), resolve `target_file` stem in `rbac_ack.rs`, and skip `TypeContract(Dto)` emission for Spring service/controller/job/aspect beans in `jvm_model/emit.rs`.

- [ ] **Step 4: Run `cargo fmt --all -- --check` and `cargo test --workspace`**

Run: `cargo fmt --all -- --check && RUSTFLAGS="-D warnings" cargo test --workspace`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/
git commit -m "feat(v5-m3): add check --base flag, target-name cotouch-ack support, and clean Spring bean nodes"
```

---

### Task 1: Frontend/Full-Stack Extensions Part A — Next.js (`route.ts` & `'use server'`), Prisma/Drizzle/Zod & TanStack Query/SWR

**Files:**
- Create: `crates/cotouch-core/src/extractors/ts_nextjs.rs`
- Create: `crates/cotouch-core/src/extractors/ts_orm_query.rs`
- Modify: `crates/cotouch-core/src/extractors/mod.rs`
- Modify: `crates/cotouch-core/src/indexer.rs`
- Modify: `crates/cotouch-core/src/indexer_m2.rs`
- Modify: `crates/cotouch-core/src/check_rules_m2.rs`

**Interfaces:**
- Produces:
  - `pub struct NextJsExtractor` (`< 420` LOC): extracts Next.js App Router `app/**/route.{ts,tsx,js,jsx}` (`GET`/`POST`/`PUT`/`DELETE`/`PATCH` → `NodeKind::Endpoint`, stripping `(group)` folders and normalizing `[id]`/`[...slug]`/`[[...slug]]` → `{}`) and `'use server'` Server Actions (`NodeKind::ServerAction` + client `EdgeRelation::CallsServerAction` resolved via `TsModuleResolver`).
  - `pub struct TsOrmQueryExtractor` (`< 450` LOC, zero edits to `stores.rs`!): extracts `schema.prisma` (`model` + `@@map` + `@map` → `NodeKind::Table` & `NodeRole::Entity`), Drizzle `pgTable`/`mysqlTable`/`sqliteTable`, Zod `z.object({ ... })` DTO schemas, and TanStack Query (`useQuery`/`useSuspenseQuery` `queryKey` → `ReadsCache`, `invalidateQueries`/`setQueryData` → `EvictsCache`) + SWR (`useSWR` / `mutate`) cache edges.
  - Deterministic `HIGH` check `SERVER_ACTION_BROKEN` when a client component imports/calls a `'use server'` action that was removed or renamed.

- [ ] **Step 1: Write failing tests for Next.js `(group)`/`[id]` `route.ts`, `'use server'` break detection, Prisma `@@map`, Drizzle `pgTable`, Zod `z.object`, and TanStack Query `invalidateQueries`**

```rust
#[test]
fn test_nextjs_route_groups_server_actions_prisma_drizzle_zod_and_tanstack_query() {
    // 1. `app/(shop)/api/orders/[id]/route.ts` `export async function POST(req: Request)` -> matches client `fetch('/api/orders/42', { method: 'POST' })`.
    // 2. `app/actions/order.ts` (`'use server'; export async function submitOrder(...)`) imported by `app/OrderForm.tsx`: renaming `submitOrder -> submitOrderV2` without updating `OrderForm.tsx` -> `HIGH SERVER_ACTION_BROKEN`.
    // 3. `prisma/schema.prisma` (`model TradeOrder { id BigInt @id \n amountCents Int @map("amount_cents") \n @@map("trade_order") }`) + SQL migration adding `risk_flag` to `trade_order` -> `HIGH DDL_COLUMN_UNSYNCED` on `prisma/schema.prisma`.
    // 4. Drizzle `pgTable('invoices', { id: serial('id'), total: integer('total') })` + Zod `export const InvoiceSchema = z.object({ id: z.number(), total: z.number() })` -> emits `table:invoices` and `type:fe:InvoiceSchema`.
    // 5. `useQuery({ queryKey: ['orders', id] })` + `queryClient.invalidateQueries({ queryKey: ['orders'] })` -> links via `cache:orders` (`CACHE_CHANNEL_UNTOUCHED` when writer/invalidator diverges).
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core nextjs`
Expected: FAIL.

- [ ] **Step 3: Implement `ts_nextjs.rs`, `ts_orm_query.rs`, indexer routing, and `SERVER_ACTION_BROKEN` (`< 450` LOC per file after `cargo fmt`)**

Use `oxc_parser` for Next.js/Drizzle/Zod/TanStack Query/SWR AST walking and a clean line/block parser for `schema.prisma`, keeping `stores.rs` untouched.

- [ ] **Step 4: Verify formatting, `< 500` LOC guard, and tests**

Run: `cargo fmt --all -- --check && RUSTFLAGS="-D warnings" cargo test --workspace`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/
git commit -m "feat(v5-m3): add Next.js App Router/Server Actions, Prisma/Drizzle/Zod, and TanStack Query/SWR plugins"
```

---

### Task 2: Frontend Extensions Part B — Svelte 4/5 (`Runes` Slicer) & `uni-app` (`pages.json` + `#ifdef` + `uni.request`)

**Files:**
- Create: `crates/cotouch-core/src/extractors/sfc_svelte.rs`
- Create: `crates/cotouch-core/src/extractors/uniapp.rs`
- Modify: `crates/cotouch-core/src/extractors/ts_resolver.rs`
- Modify: `crates/cotouch-core/src/extractors/sfc_vue.rs`
- Modify: `crates/cotouch-core/src/slicer.rs`
- Modify: `crates/cotouch-core/src/indexer.rs`

**Interfaces:**
- Produces:
  - `pub struct SvelteRegionExtractor` (`< 430` LOC): parses `.svelte` `<script>`/`<script context="module">`, markup `{#if ...}`/`{#each ...}`/UI containers, and `<style>` classes into `RegionKind::PageSkeleton` + `PageRegionRow`s, supporting Svelte 4 (`export let`, `$:`) and Svelte 5 Runes (`$props()`, `$state(...)`, `$derived(...)`, `$effect(...)`), and delegating `<script>` contracts (`fetch`, `invoke`, stores) to `TsContractsExtractor` so `cotouch slice Page.svelte:<selector>` works in `<30ms`.
  - `pub mod uniapp` (`< 380` LOC): parses `pages.json` (`pages` + `subPackages` → `NodeKind::Component` `NodeRole::FePage`), resolves `#ifdef` / `#ifndef` / `#endif` preprocessor spans to `platform_tag` (`H5`, `MP-WEIXIN`, `APP-PLUS`, etc.) on `.vue`/`.ts`/`.js` regions, and seeds `uni.request` / `wx.request` in `ts_resolver` `builtin_seed_spec` so 2-hop `uni-app` HTTP wrappers (`postRequestForm -> request -> uni.request`) extract 100% of `CALLS_HTTP` edges.

- [ ] **Step 1: Write failing tests for Svelte 5 Runes giant-page slicing + Tauri `invoke` and `uni-app` `pages.json` + `#ifdef MP-WEIXIN` + 2-hop `uni.request` wrapper**

```rust
#[test]
fn test_svelte5_runes_slice_and_uniapp_ifdef_pages_json_contracts() {
    // 1. 2,500-line `OrderPage.svelte` using `let form = $state({ couponCode: '', rows: [] })`, `let discount = $derived(form.couponCode ? 10 : 0)`, `{#if step === 2}`, and `invoke('apply_coupon', { couponCode: form.couponCode })`:
    //    `slice_region(..., "src/routes/OrderPage.svelte", Some("coupon"), 2)` returns `skeleton_toc` + coupled `$derived`/handler in `<30ms`, and `run_check` catches `TAURI_ARG_MISMATCH` on `OrderPage.svelte` (`v4.0` Bug #3).
    // 2. `uni-app` workspace with `pages.json` (`subPackages`), `utils/req.ts` (`uni.request({ url, method, data })`), `api/order.ts` (`req('/api/orders/pay')`), and `pages/order/index.vue` (`<!-- #ifdef MP-WEIXIN -->` coupon dialog):
    //    Assert `CALLS_HTTP -> api:POST:/api/orders/pay`, `FePage` subpackage route node, and `platform_tag == "MP-WEIXIN"` on the sliced dialog region.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-core svelte uniapp`
Expected: FAIL.

- [ ] **Step 3: Implement `sfc_svelte.rs` and `uniapp.rs` (`< 430` LOC each after `cargo fmt`)**

Wire `.svelte` into `indexer.rs` and `slicer.rs` fallback extraction; wire `pages.json`, `#ifdef` line-to-platform mapping, and `uni.request`/`wx.request` seed specs cleanly.

- [ ] **Step 4: Verify formatting, `< 500` LOC guard, and tests**

Run: `cargo fmt --all -- --check && RUSTFLAGS="-D warnings" cargo test --workspace`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add crates/
git commit -m "feat(v5-m3): add Svelte 4/5 Runes slicer and uni-app pages.json/#ifdef/uni.request support"
```

---

### Task 3: Offline Multi-Lane Visual Graph & Live Checklist HTML Dashboard (`export_html.rs`, Headless `1440x900` Verified)

**Files:**
- Create: `crates/cotouch-cli/src/export_html.rs`
- Modify: `crates/cotouch-cli/src/main.rs`
- Modify: `crates/cotouch-cli/tests/m1_mvp_acceptance.rs`

**Interfaces:**
- Consumes: `Store` (`nodes`, `edges`, `req_timeline`, `req_anchors`), optional `focus` filter, optional `LedgerSnapshot`.
- Produces (`export_html::render_offline_dashboard_html`):
  - Single-file zero-CDN HTML (`< 450` LOC Rust renderer) with 4 architectural swimlanes (`Frontend & Pages/Stores` · `Contracts & Gateways (HTTP / Tauri / Actions / Proto)` · `Backend Services & Jobs` · `Data & Channels (Tables / XML / Cache / MQ / Auth)`), SVG bezier relation wires highlighted on node hover/selection, instant client-side search, XSS-safe JSON/HTML escaping (`</script>` & `&<>'"` safe), and top live `task_checklist` + `req_timeline` audit cards.

- [ ] **Step 1: Write failing tests for zero-CDN offline HTML, `</script>`/XSS escaping, swimlane layout, and headless Edge/Chrome `1440x900` zero-error / zero-overlap check**

```rust
#[test]
fn test_export_html_zero_cdn_xss_safe_and_headless_1440x900_zero_overlap() {
    // 1. Export HTML on a multi-layer Vue + Tauri + Spring + SQL + Timeline fixture including a hostile title `</script><img src=x onerror="window.__xss=1">`.
    // 2. Assert HTML contains `0` occurrences of `https://` or `http://` outside escaped data strings, and `</script>` injection is neutralized.
    // 3. Launch local headless Edge/Chrome (`--headless --window-size=1440,900 --dump-dom` or JS layout assertion script) verifying the rendered DOM has 0 XSS triggers, all 4 swimlanes rendered, and 0 overlapping `.pill-badge` elements.
}
```

- [ ] **Step 2: Run test to verify failure**

Run: `cargo test -p cotouch-cli export_html`
Expected: FAIL.

- [ ] **Step 3: Implement `crates/cotouch-cli/src/export_html.rs` (`< 450` LOC) and replace inline renderer in `main.rs`**

Build responsive CSS Grid 4-lane swimlane cards with non-overlapping flex-wrap pill badges, inline SVG connector overlay, live search, and checklist/timeline panels. (Also inspect at `1440x900` via headless browser / browser subagent per `AGENTS.md` §4.)

- [ ] **Step 4: Run `cargo fmt --all -- --check` and `cargo test --workspace`**

Run: `cargo fmt --all -- --check && RUSTFLAGS="-D warnings" cargo test --workspace`
Expected: PASS (`0` console errors, `0` overlapping pill labels at `1440x900`).

- [ ] **Step 5: Commit**

```bash
git add crates/cotouch-cli/
git commit -m "feat(v5-m3): upgrade zero-CDN multi-lane HTML CPG & checklist dashboard verified at 1440x900"
```

---

### Task 4: Multi-Stack Real-Repo Benchmark Gate (`80+` Real Commits `0.0% --strict` False-Block & `< 5%` Noise)

**Files:**
- Modify: `benchmarks/run_omission_benchmark.py`
- Modify: `benchmarks/run_real_repo_audit.py`
- Create: `benchmarks/run_v5_real_repo_gate.py`
- Modify: `benchmarks/results/omission-benchmark.json`
- Modify: `benchmarks/results/real-repo-audit.json`
- Create: `benchmarks/results/v5-multistack-gate.json`
- Modify: `benchmarks/README.md`

**Interfaces:**
- Consumes: Compiled release binary `target/release/cotouch(.exe)` (or `COTOUCH_BIN` / `cotouch` on `PATH` — **zero** `sys.path.insert(... "engine")` or `import cotouch`!).
- Produces:
  - Updated `benchmarks/run_omission_benchmark.py` invoking native `cotouch check --json` (`10/10` faults caught, `0/6` false alarms, `F1 = 1.0000`, `< 2s` total runtime).
  - Updated `benchmarks/run_real_repo_audit.py` + `benchmarks/run_v5_real_repo_gate.py` replaying `80+` real merged historical commits (`macrozheng/mall` @ `dcaa93b31503` + `dromara/RuoYi-Vue-Plus` @ `835246ebeb7b` + 13 adversarial fault/benign injections) AND benchmarking the full multi-stack real OSS suite across the 7 established OSS repos (`elunez/eladmin` @ `6d7cddc64178`, `jeecgboot/JeecgBoot` @ `909c80430912`, `Netflix/dispatch` @ `dd2837e82a0b`, `pure-admin/vue-pure-admin` @ `02d4399d7c0f`, `macrozheng/mall`, `YunaiV/ruoyi-vue-pro` @ `8a508568ae57`, `dromara/RuoYi-Vue-Plus`) plus a real Rust (`Axum`/`Tauri`) OSS repository and 3,000+ line giant-page `cotouch slice` compression/latency (`>= 85%` compression, `< 30ms` library / `< 70ms` warm CLI), recording cold/warm latency, `--strict` `HIGH` false-block rate (`MUST == 0.0%`), and `MEDIUM` advisory rate (`MUST < 5.0%`).

- [ ] **Step 1: Port `run_omission_benchmark.py` and `run_real_repo_audit.py` to invoke the native `cotouch` binary and add `run_v5_real_repo_gate.py`**

Remove all `from cotouch.* import ...` imports from `benchmarks/*.py` (resolve binary via `COTOUCH_BIN` → `target/release/cotouch(.exe)` → `shutil.which("cotouch")`).

- [ ] **Step 2: Execute the live multi-stack benchmark gate and audit every single finding**

Run:
```bash
cargo build --release -p cotouch-cli
python benchmarks/run_omission_benchmark.py --out benchmarks/results/omission-benchmark.json
python benchmarks/run_real_repo_audit.py --out benchmarks/results/real-repo-audit.json
python benchmarks/run_v5_real_repo_gate.py --out benchmarks/results/v5-multistack-gate.json
```
**Gate Rule**: If ANY historical merged commit triggers a false `HIGH` (`> 0.0%` false-block) or if `MEDIUM` commit rate exceeds `5.0%`, fix the underlying rule precision in `crates/cotouch-core/`, add a regression case to `tests/golden/`, rebuild `--release`, and re-run until **`0 / 80+` (`0.0%`) `HIGH` false blocks**, **`< 5.0%` `MEDIUM` rate**, **`13/13` real-repo adversarial fault/benign checks**, and **`10/10` (`F1 = 1.0000`) omission benchmark** pass!

- [ ] **Step 3: Refresh `benchmarks/README.md` with honest `v5.0.0` native Rust metrics**

Report exact cold/warm latencies, `10/10` omission parity, `80+` historical commit `0.0%` false-block / `<5%` `MEDIUM` numbers, giant-page `slice` compression & `<30ms` library / `<70ms` CLI timings, and new Rust/Frontend stack metrics truthfully in `benchmarks/README.md`.

- [ ] **Step 4: Commit**

```bash
git add benchmarks/ crates/ tests/golden/
git commit -m "bench(v5-m3): pass 80+ commit 0.0% false-block real-repo gate and refresh v5 native benchmarks"
```

---

### Task 5: Retire 50k LOC Legacy Python Regex Engine, Relocate `gates/fingerprint_vectors.json` & Promote Root `pyproject.toml`

**Files:**
- Move: `engine/cotouch/fingerprint_vectors.json` → `gates/fingerprint_vectors.json`
- Modify: `gates/pytest/test_cotouch_gate.py`
- Modify: `gates/vitest/cotouchGate.mjs`
- Modify: `gates/junit/CotouchGateTest.java`
- Modify: `crates/cotouch-core/src/store.rs`
- Modify: `crates/cotouch-cli/tests/m1_mvp_acceptance.rs`
- Delete: `engine/` (entire 50k LOC legacy Python regex package)
- Delete: `skills/cotouch-curate/`, `skills/cotouch-audit/`
- Delete: `scripts/cotouch_cli.py`, `scripts/cotouch_hook.py`
- Delete: `benchmarks/run_oss_benchmark.py`, `benchmarks/run_dual_repo_benchmark.py`, `benchmarks/run_token_savings_benchmark.py` (legacy v2.9 scripts coupled to private `engine/cotouch/*.py` internals, superseded by native `benchmarks/run_v5_real_repo_gate.py`)
- Delete: `docs/governance-vault.md`, `references/node-templates-and-anchors.md`, `references/delegation-protocol.md`, `references/profile-reference.md`, `schemas/graph-state.schema.json`, `schemas/project-profile.schema.json`
- Delete: `tests/test_engine.py`, `tests/test_p1_p4_upgrades.py`, `tests/test_adaptive.py`, `tests/test_evolve.py`, `tests/test_grammar_fuzz.py`, `crates/cotouch-cli/pyproject.v5.toml`
- Modify: `pyproject.toml` (promoted `maturin` `bindings = "bin"` `version = "5.0.0"` manifest pointing to `crates/cotouch-cli/Cargo.toml`)
- Create: `tests/test_repo_hygiene.py`

**Interfaces:**
- Produces:
  - Single-engine repository (`crates/` + `npm/` + portable zero-dep `gates/`), zero legacy Python `engine/` code.
  - `tests/test_repo_hygiene.py` (`unittest`, zero third-party deps) asserting:
    1. Identical `"5.0.0"` version across `Cargo.toml`, `pyproject.toml`, `npm/cotouch/package.json`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `gemini-extension.json`;
    2. `gates/fingerprint_vectors.json` exists, SHA-256 is unchanged from frozen `Fingerprint Spec v1`, and `verify_vectors_file(REPO_ROOT / "gates/fingerprint_vectors.json") >= 3` (no vacuous skip in `gates/*`);
    3. `README.md` and `README.zh-CN.md` strictly `< 160` lines each;
    4. All external URLs in `skills/*/SKILL.md` use `https://`, and `0` live code/config/workflow/doc files (outside historical `CHANGELOG.md` and `docs/superpowers/`) reference deleted `engine/cotouch`, `scripts/cotouch_cli.py`, or `scripts/cotouch_hook.py`;
    5. `0` banned machine-local username or home-directory paths (such as hardcoded Windows/macOS user home paths) anywhere in tracked files;
    6. Every `.rs` file in `crates/cotouch-core/src/extractors/**` and `check_rules_m2/**` is `< 500` lines.

- [ ] **Step 1: Relocate `gates/fingerprint_vectors.json`, update vector paths in `gates/*` and `crates/*`, and write `tests/test_repo_hygiene.py`**

Update `gates/{pytest,vitest,junit}` to check `gates/fingerprint_vectors.json` first, and update `store.rs` + `m1_mvp_acceptance.rs` to read `../../gates/fingerprint_vectors.json` / `gates/fingerprint_vectors.json`.

- [ ] **Step 2: Delete `engine/` and retired v4 Python files, and promote `pyproject.toml` to `maturin` `bindings = "bin"`**

Set root `pyproject.toml` to `maturin>=1.7,<2.0` (`bindings = "bin"`, `manifest-path = "crates/cotouch-cli/Cargo.toml"`, `strip = true`, `requires-python = ">=3.9"`, `version = "5.0.0"`) and `git rm` all retired legacy files listed above.

- [ ] **Step 3: Verify Rust workspace, portable Python/Node gates, and native benchmark pass with `engine/` completely gone**

Run:
```bash
cargo fmt --all -- --check
RUSTFLAGS="-D warnings" cargo test --workspace
python gates/pytest/test_cotouch_gate.py -v
node --test gates/vitest/cotouchGate.mjs
python benchmarks/run_omission_benchmark.py
```
Expected: PASS (`0` dependency on `engine/`).

- [ ] **Step 4: Commit**

```bash
git add -A
git commit -m "refactor(v5-m3)!: retire 50k LOC legacy Python regex engine and cut over root pyproject.toml to maturin bin"
```

---

### Task 6: Unified `5.0.0` Manifests, `SKILL.md`, Cross-Platform `pip`+`npx` CI/CD, `<160`-Line Bilingual READMEs & Final Gate

**Files:**
- Modify: `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `gemini-extension.json`, `mcp.json`
- Modify: `hooks/hooks.json`, `hooks/pre-commit`, `Dockerfile`
- Modify: `npm/cotouch/package.json`
- Create: `npm/scripts/stage-platform-packages.mjs`
- Modify: `skills/cotouch/SKILL.md`
- Modify: `.github/workflows/ci.yml`, `.github/workflows/publish-pypi.yml`
- Modify: `README.md`, `README.zh-CN.md`, `AGENTS.md`, `CONTRIBUTING.md`, `CLAUDE.md`, `docs/guide-zero-config.md`, `references/error-codes.md`, `CHANGELOG.md`

**Interfaces:**
- Produces:
  - Unified `"5.0.0"` across all 7 package/plugin manifests; `mcp.json` invoking `"command": "cotouch", "args": ["mcp"]`; `hooks/hooks.json` retiring `pre-search` (`Grep|Glob`) and calling `cotouch hook post-edit` / `stop` / `session-start` with `if command -v cotouch >/dev/null 2>&1; then ... else exit 0; fi` offline safety; multi-stage Alpine Rust `Dockerfile` (`ENTRYPOINT ["cotouch", "mcp"]`).
  - `npm/scripts/stage-platform-packages.mjs` generating `@cotouch/cli-{darwin-arm64,darwin-x64,linux-arm64,linux-x64,win32-arm64,win32-x64}` directories from cross-compiled release binaries for npm publishing.
  - Streamlined single `skills/cotouch/SKILL.md` teaching AI agents the v5 workflow (`cotouch_slice` Full-Page Skeleton + Slice before reading `>300`-line UI pages, `cotouch_brief` pre-edit blast radius, `cotouch_check` post-edit gate, `[cotouch ledger]` compaction-proof footer, and `cotouch_timeline` human-confirmed requirement history).
  - Updated `.github/workflows/ci.yml` (Rust `fmt` + `cargo test --workspace` + `test_repo_hygiene.py` + `gates/{pytest,vitest}` + `run_omission_benchmark.py` + `maturin build` wheel smoke test + `npm/cotouch` launcher smoke test across Linux/Windows/macOS) and `.github/workflows/publish-pypi.yml` (multi-target `maturin` `bindings = "bin"` wheel matrix + npm package staging on GitHub Release).
  - Concise, plain-language `README.md` and `README.zh-CN.md` (**strictly `< 160` lines each**) + updated `AGENTS.md`, `CONTRIBUTING.md`, `CLAUDE.md`, `docs/guide-zero-config.md`, `references/error-codes.md`, and `CHANGELOG.md` (`v5.0.0` section).

- [ ] **Step 1: Update manifests, `hooks/`, `Dockerfile`, `npm/scripts/stage-platform-packages.mjs`, `skills/cotouch/SKILL.md`, workflows, and `<160`-line docs**

Sync all 7 manifests to `"5.0.0"`, rewrite `skills/cotouch/SKILL.md` (all external links `https://`), update `.github/workflows/{ci.yml,publish-pypi.yml}`, and rewrite `README.md` & `README.zh-CN.md` (`< 160` lines each).

- [ ] **Step 2: Smoke-test `npm/cotouch/bin/cotouch.js`, `stage-platform-packages.mjs`, and `tests/test_repo_hygiene.py`**

Run:
```bash
cargo build --release -p cotouch-cli
COTOUCH_BINARY_PATH=target/release/cotouch node npm/cotouch/bin/cotouch.js --version
python tests/test_repo_hygiene.py -v
```
*(On Windows pass `target/release/cotouch.exe` to `COTOUCH_BINARY_PATH`.)*
Expected: `cotouch 5.0.0` printed via `node npm/cotouch/bin/cotouch.js`, and `tests/test_repo_hygiene.py` `100% OK`.

- [ ] **Step 3: Run the complete final `cotouch v5.0.0` pre-release verification suite on branch `v5`**

Run:
```bash
cargo fmt --all -- --check
RUSTFLAGS="-D warnings" cargo test --workspace
python tests/test_repo_hygiene.py -v
python gates/pytest/test_cotouch_gate.py -v
node --test gates/vitest/cotouchGate.mjs
python benchmarks/run_omission_benchmark.py
```
Expected: All commands exit `0` (`0` warnings, all Rust M1+M2+M3 unit/golden/acceptance tests green, all repo hygiene invariants green, `README.md` & `README.zh-CN.md` `< 160` lines, `main` untouched, `0` unapproved pushes/tags).

- [ ] **Step 4: Commit cleanly on branch `v5` (DO NOT push to `main` or tag)**

```bash
git add -A
git commit -m "chore(v5-m3): finalize v5.0.0 manifests, SKILL.md, CI/CD dual-channel workflows, and <160-line READMEs"
```
