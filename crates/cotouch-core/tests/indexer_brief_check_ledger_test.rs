use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::thread;
use std::time::Duration;

use cotouch_core::schema::{ChecklistSeverity, ChecklistStatus, ReqStatus};
use cotouch_core::timeline::{add_requirement_event, ReqAddInput};
use cotouch_core::{
    format_mcp_ledger_footer, index_workspace, index_workspace_readonly, record_stop_hook_check,
    refresh_diff_ledger, run_brief, run_check, CheckOptions,
};

static ENV_LOCK: Mutex<()> = Mutex::new(());

struct LedgerEnvGuard {
    prev: Option<std::ffi::OsString>,
}

impl LedgerEnvGuard {
    fn set(path: &Path) -> Self {
        let prev = std::env::var_os("COTOUCH_LEDGER_DIR");
        std::env::set_var("COTOUCH_LEDGER_DIR", path);
        Self { prev }
    }
}

impl Drop for LedgerEnvGuard {
    fn drop(&mut self) {
        match &self.prev {
            Some(v) => std::env::set_var("COTOUCH_LEDGER_DIR", v),
            None => std::env::remove_var("COTOUCH_LEDGER_DIR"),
        }
    }
}

fn write_file(base: &Path, rel: &str, content: &str) {
    let full = base.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("mkdir parent");
    }
    fs::write(&full, content.as_bytes()).expect("write file");
}

fn run_git(repo: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .output()
        .expect("spawn git");
    assert!(
        out.status.success(),
        "git {:?} failed: stdout={} stderr={}",
        args,
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).into_owned()
}

fn init_git_repo(repo: &Path) {
    fs::create_dir_all(repo).expect("create repo");
    run_git(repo, &["init"]);
    run_git(repo, &["config", "user.name", "Cotouch Test"]);
    run_git(repo, &["config", "user.email", "test@cotouch.local"]);
    run_git(repo, &["config", "commit.gpgsign", "false"]);
}

fn conservative_token_estimate(s: &str) -> usize {
    let mut tokens = 0usize;
    let mut in_ascii_word = false;
    for ch in s.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' {
            if !in_ascii_word {
                tokens += 1;
                in_ascii_word = true;
            }
        } else {
            in_ascii_word = false;
            if !ch.is_whitespace() {
                tokens += 1;
            }
        }
    }
    tokens
}

#[test]
fn test_check_and_ledger_catch_tauri_http_sqlx_breaks_and_ignore_comment_log_edits() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let ws = tempfile::tempdir().expect("workspace tempdir");
    let sibling_web = ws.path().join("other-web");
    write_file(
        &sibling_web,
        "src/Leak.vue",
        concat!(
            "<script setup lang=\"ts\">\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "invoke('sibling_ghost_cmd', { leaked: true });\n",
            "</script>\n",
        ),
    );

    let repo = ws.path().join("shop-app");
    init_git_repo(&repo);

    // 1. Tracked PRUNE_ALWAYS (`unpackage/`, `venv/`) and `*.min.*` files inside Git
    write_file(
        &repo,
        "unpackage/bundle.js",
        "import { invoke } from '@tauri-apps/api/core'; invoke('unpackage_ghost', { bad: 1 });\n",
    );
    write_file(
        &repo,
        "venv/site.js",
        "import { invoke } from '@tauri-apps/api/core'; invoke('venv_ghost', { bad: 1 });\n",
    );
    write_file(
        &repo,
        "src/vendor.min.js",
        "import { invoke } from '@tauri-apps/api/core'; invoke('minified_ghost', { bad: 1 });\n",
    );

    let vue_rel = "src/views/OrderWorkbench.vue";
    let vue_v1 = concat!(
        "<template>\n",
        "  <div class=\"order-page\">\n",
        "    <el-dialog v-model=\"state.couponVisible\" title=\"优惠券核销\">\n",
        "      <span>{{ state.couponCode }}</span>\n",
        "    </el-dialog>\n",
        "  </div>\n",
        "</template>\n",
        "<script setup lang=\"ts\">\n",
        "import { reactive } from 'vue';\n",
        "import { invoke } from '@tauri-apps/api/core';\n",
        "const state = reactive({ couponVisible: false, couponCode: 'VIP20' });\n",
        "async function confirmOrder() {\n",
        "  return await invoke('submit_order', { userId: 'u-1', payMethod: 'WECHAT' });\n",
        "}\n",
        "</script>\n",
    );
    write_file(&repo, vue_rel, vue_v1);

    let rs_rel = "src-tauri/src/commands.rs";
    let rs_v1 = concat!(
        "pub struct AppState;\n",
        "#[tauri::command]\n",
        "pub async fn submit_order(\n",
        "    _state: tauri::State<'_, AppState>,\n",
        "    user_id: String,\n",
        "    pay_method: String,\n",
        ") -> Result<String, String> {\n",
        "    Ok(format!(\"{user_id}:{pay_method}\"))\n",
        "}\n",
    );
    write_file(&repo, rs_rel, rs_v1);

    run_git(&repo, &["add", "-f", "."]);
    run_git(&repo, &["commit", "-m", "feat: baseline Tauri order workbench"]);

    let mut store = index_workspace(&repo, &[]).expect("index_workspace baseline");

    // Verify tracked PRUNE_ALWAYS, *.min.*, and sibling ../other-web were 100% ignored
    let indexed_files: Vec<String> = store
        .conn()
        .prepare("SELECT file FROM file_digests ORDER BY file ASC")
        .unwrap()
        .query_map([], |r| r.get(0))
        .unwrap()
        .collect::<Result<Vec<_>, _>>()
        .unwrap();
    assert_eq!(
        indexed_files,
        vec![rs_rel.to_string(), vue_rel.to_string()],
        "PRUNE_ALWAYS, *.min.*, and ../other-web must be excluded: {indexed_files:?}"
    );
    let ghost_count: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id LIKE '%ghost%'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(ghost_count, 0);

    // Record REQ-ORDER-11 v1 -> v2 active requirement on modal#coupon
    add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-ORDER-11".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "首单优惠券限制".into(),
            rule_summary: "仅限首单使用优惠券".into(),
            change_reason: "V1基线".into(),
            anchor_targets: vec![(vue_rel.into(), "modal#coupon".into())],
        },
    )
    .expect("add REQ v1");
    add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-ORDER-11".into(),
            status: ReqStatus::Active,
            supersedes_version: Some(1),
            title: "满100减20可叠加VIP折扣".into(),
            rule_summary: "提交订单时必须透传支付渠道并校验满100减20叠加资格".into(),
            change_reason: "大促升级".into(),
            anchor_targets: vec![(vue_rel.into(), "modal#coupon".into())],
        },
    )
    .expect("add REQ v2");

    let base_chk = run_check(
        &repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("baseline full check");
    assert_eq!(base_chk.high_count, 0, "Expected 0 HIGH on baseline: {base_chk:?}");

    // 3. Comment-only and log-only (`console.log`, `tracing::info!`, `println!`) edits -> 0 HIGH, 0 MEDIUM
    let vue_comment_log = vue_v1
        .replace(
            "<div class=\"order-page\">",
            "<div class=\"order-page\">\n    <!-- 仅注释变更 http://ignore.local -->",
        )
        .replace(
            "async function confirmOrder() {",
            concat!(
                "async function confirmOrder() {\n",
                "  // comment with https://pay.example.com/v1 and /* nested */\n",
                "  /* multi-line\n     block comment */\n",
                "  console.log('confirmOrder // debug', { a: 1, b: (2 + 3) });",
            ),
        );
    write_file(&repo, vue_rel, &vue_comment_log);

    let rs_comment_log = rs_v1.replace(
        "Ok(format!(\"{user_id}:{pay_method}\"))",
        concat!(
            "// Rust debug comment\n",
            "    tracing::info!(\"submit_order user={}\", user_id);\n",
            "    log::debug!(\"pay_method={}\", pay_method);\n",
            "    println!(\"trace (ok)\");\n",
            "    Ok(format!(\"{user_id}:{pay_method}\"))",
        ),
    );
    write_file(&repo, rs_rel, &rs_comment_log);
    // Also modify tracked unpackage/bundle.js to ensure pruned diffs never trigger findings
    write_file(
        &repo,
        "unpackage/bundle.js",
        "import { invoke } from '@tauri-apps/api/core'; invoke('unpackage_ghost_2', { x: 2 });\n",
    );

    let store_after_comments = index_workspace(&repo, &[]).expect("re-index comment/log edits");
    let comment_chk = run_check(
        &repo,
        &store_after_comments,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("check comment/log edits");
    assert!(
        comment_chk.touched_files.is_empty(),
        "Comment/log-only and pruned-dir edits must cancel out of touched_files: {:?}",
        comment_chk.touched_files
    );
    assert_eq!(comment_chk.high_count, 0);
    assert_eq!(comment_chk.medium_count, 0);

    // 2. Rename Rust `#[tauri::command] submit_order` arg `pay_method -> payment_channel` without updating Vue
    let rs_broken = rs_v1.replace("pay_method: String", "payment_channel: String").replace(
        "{user_id}:{pay_method}",
        "{user_id}:{payment_channel}",
    );
    write_file(&repo, rs_rel, &rs_broken);
    write_file(&repo, vue_rel, vue_v1);

    let mut store_broken = index_workspace(&repo, &[]).expect("re-index broken tauri arg");
    let broken_chk = run_check(
        &repo,
        &store_broken,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("run_check broken tauri arg");
    assert_eq!(broken_chk.high_count, 1, "Expected 1 HIGH break, got {broken_chk:?}");
    assert!(broken_chk
        .findings
        .iter()
        .any(|f| f.severity == ChecklistSeverity::High && f.code == "TAURI_ARG_MISMATCH"));

    let snap =
        refresh_diff_ledger(&repo, &mut store_broken, "mcp-session-1").expect("refresh_diff_ledger");
    assert_eq!(snap.high_breaks.len(), 1);
    let footer = format_mcp_ledger_footer(&snap);
    assert!(footer.contains("[cotouch ledger]"), "Missing header in:\n{footer}");
    assert!(footer.contains("[!] HIGH"), "Missing [!] HIGH in:\n{footer}");
    assert!(
        footer.contains("TAURI_ARG_MISMATCH"),
        "Missing TAURI_ARG_MISMATCH in:\n{footer}"
    );
    assert!(
        footer.contains("REQ-ORDER-11@v2"),
        "Missing active REQ-ORDER-11@v2 note in:\n{footer}"
    );
    assert!(
        !footer.contains("--ack"),
        "Footer must never emit --ack bureaucracy:\n{footer}"
    );
    assert!(
        footer.chars().count() <= 650,
        "Footer exceeded 650 chars ({}):\n{footer}",
        footer.chars().count()
    );
    let est_tokens = conservative_token_estimate(&footer);
    assert!(
        est_tokens <= 180,
        "Footer exceeded 180 tokens (estimated {est_tokens}):\n{footer}"
    );
}

#[test]
fn test_incremental_file_digests_skip_and_readonly_zero_disk_writes() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = tmp.path().join("ro-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/app.ts",
        "export interface UserDto { id: string; }\nexport const fetchUser = () => fetch('/api/users');\n",
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: initial ts app"]);

    // Ruling R5: index_workspace_readonly MUST NOT create .git/cotouch.sqlite or touch disk
    assert!(!repo.join(".git/cotouch.sqlite").exists());
    let ro_store = index_workspace_readonly(&repo, &[]).expect("index_workspace_readonly");
    assert!(
        !repo.join(".git/cotouch.sqlite").exists(),
        "index_workspace_readonly must NOT create .git/cotouch.sqlite"
    );
    assert_eq!(run_git(&repo, &["status", "--porcelain"]), "");
    let ro_nodes: i64 = ro_store
        .conn()
        .query_row("SELECT COUNT(*) FROM nodes WHERE file = 'src/app.ts'", [], |r| {
            r.get(0)
        })
        .unwrap();
    assert!(ro_nodes >= 2, "Expected in-memory nodes for src/app.ts, got {ro_nodes}");

    // Persistent index_workspace creates .git/cotouch.sqlite and caches file_digests
    let store1 = index_workspace(&repo, &[]).expect("index_workspace #1");
    assert!(repo.join(".git/cotouch.sqlite").is_file());
    assert_eq!(run_git(&repo, &["status", "--porcelain"]), "");

    // Inject sentinel into `nodes.name` to prove Stage 1 `(mtime_ns, size_bytes)` skip does NOT re-parse
    store1
        .conn()
        .execute(
            "UPDATE nodes SET name = 'CACHED_SENTINEL' WHERE node_id = 'file:src/app.ts'",
            [],
        )
        .unwrap();
    drop(store1);

    let store2 = index_workspace(&repo, &[]).expect("index_workspace #2 unchanged");
    let cached_name: String = store2
        .conn()
        .query_row(
            "SELECT name FROM nodes WHERE node_id = 'file:src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(
        cached_name, "CACHED_SENTINEL",
        "Unchanged (mtime_ns, size_bytes) must skip re-parsing"
    );
    let old_mtime: i64 = store2
        .conn()
        .query_row(
            "SELECT mtime_ns FROM file_digests WHERE file = 'src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    drop(store2);

    // Stage 2: Rewrite identical bytes after sleeping briefly so `mtime_ns` changes while `content_sha256` matches
    thread::sleep(Duration::from_millis(25));
    let same_content = fs::read(repo.join("src/app.ts")).unwrap();
    fs::write(repo.join("src/app.ts"), &same_content).unwrap();

    let store3 = index_workspace(&repo, &[]).expect("index_workspace #3 touched same sha256");
    let still_cached: String = store3
        .conn()
        .query_row(
            "SELECT name FROM nodes WHERE node_id = 'file:src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    let new_mtime: i64 = store3
        .conn()
        .query_row(
            "SELECT mtime_ns FROM file_digests WHERE file = 'src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(
        still_cached, "CACHED_SENTINEL",
        "Same content_sha256 must skip AST re-parse even when mtime changed"
    );
    assert!(new_mtime >= old_mtime);
    drop(store3);

    // Stage 3: Actual content edit triggers re-parse
    write_file(
        &repo,
        "src/app.ts",
        "export interface UserDto { id: string; role: string; }\n",
    );
    let store4 = index_workspace(&repo, &[]).expect("index_workspace #4 modified content");
    let refreshed_name: String = store4
        .conn()
        .query_row(
            "SELECT name FROM nodes WHERE node_id = 'file:src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(refreshed_name, "app.ts");
    drop(store4);

    // Stage 4: Deleted file is purged from file_digests and nodes
    fs::remove_file(repo.join("src/app.ts")).unwrap();
    let store5 = index_workspace(&repo, &[]).expect("index_workspace #5 deleted file");
    let rem: i64 = store5
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM file_digests WHERE file = 'src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(rem, 0);
}

#[test]
fn test_run_brief_fts5_chinese_cold_start_ppr_rrf_and_path_trace() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = tmp.path().join("coupon-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/views/CouponPage.vue",
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"visible\" title=\"订单满减优惠券核销\">\n",
            "    <button @click=\"doRedeem\">立即核销</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { ref } from 'vue';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "const visible = ref(false);\n",
            "export async function doRedeem() {\n",
            "  return await invoke('redeem_coupon', { couponCode: 'VIP88' });\n",
            "}\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src/views/__tests__/CouponPage.spec.ts",
        concat!(
            "import CouponPage from '../CouponPage.vue';\n",
            "it('redeems VIP coupon cleanly', () => { void CouponPage; });\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/coupon.rs",
        concat!(
            "use sqlx;\n",
            "custom_audit_macro!(coupons);\n",
            "#[tauri::command]\n",
            "pub async fn redeem_coupon(coupon_code: String) -> Result<(), String> {\n",
            "    let _ = sqlx::query(\"UPDATE coupons SET used = 1 WHERE code = $1\");\n",
            "    Ok(())\n",
            "}\n",
            "pub async fn cleanup_expired() {\n",
            "    let _ = sqlx::query(\"DELETE FROM coupons WHERE expired = 1\");\n",
            "}\n",
            "#[test]\n",
            "fn test_redeem_coupon_unit() {\n",
            "    let _ = redeem_coupon(\"VIP88\".to_string());\n",
            "}\n",
        ),
    );
    write_file(
        &repo,
        "migrations/001_coupons.sql",
        "CREATE TABLE coupons (code TEXT PRIMARY KEY, used INT, expired INT);\n",
    );

    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: coupon fullstack slice"]);

    let mut store = index_workspace(&repo, &[]).expect("index coupon repo");
    add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-COUPON-03".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "优惠券并发防重入核销".into(),
            rule_summary: "同一券码核销必须走原子 UPDATE 防止双花".into(),
            change_reason: "风控要求".into(),
            anchor_targets: vec![("src/views/CouponPage.vue".into(), "*".into())],
        },
    )
    .expect("add coupon req");

    // Hostile FTS5 punctuation + Chinese cold-start query
    let report = run_brief(
        &store,
        "优惠券核销 /api/v1/{id}?a=1 -- \"OR\" NOT* #modal:redeem_coupon",
        None,
    )
    .expect("run_brief with Chinese + hostile FTS5 chars");

    assert!(!report.seeds.is_empty(), "Expected seeds for Chinese/symbol query");
    assert!(
        report
            .coupled_hits
            .iter()
            .any(|h| h.node_id == "tauri_cmd:redeem_coupon"),
        "Expected tauri_cmd:redeem_coupon in coupled_hits: {:?}",
        report.coupled_hits
    );
    assert!(
        report.table_writers.iter().any(|w| w.table == "coupons"
            && w.writer_node_id == "tauri_cmd:redeem_coupon"),
        "Expected redeem_coupon writer on table coupons: {:?}",
        report.table_writers
    );
    assert!(
        report.table_writers.iter().any(|w| w.table == "coupons"
            && w.writer_node_id == "file:src-tauri/src/coupon.rs"),
        "Expected sibling writer cleanup_expired (file:src-tauri/src/coupon.rs) on table coupons: {:?}",
        report.table_writers
    );
    assert!(
        report
            .affected_tests
            .iter()
            .any(|t| t.name == "test_redeem_coupon_unit"),
        "Expected Rust unit test in affected_tests: {:?}",
        report.affected_tests
    );
    assert!(
        report
            .affected_tests
            .iter()
            .any(|t| t.file.contains("CouponPage.spec.ts")),
        "Expected Vitest spec in affected_tests: {:?}",
        report.affected_tests
    );
    assert!(
        report
            .active_requirements
            .iter()
            .any(|r| r.contains("REQ-COUPON-03@v1")),
        "Expected REQ-COUPON-03@v1 in active_requirements: {:?}",
        report.active_requirements
    );
    assert!(
        report
            .blind_spots
            .iter()
            .any(|b| b.name.contains("custom_audit_macro")),
        "Expected custom_audit_macro BLIND_SPOT in blind_spots: {:?}",
        report.blind_spots
    );

    // BFS shortest path trace (`to_dst`)
    let traced = run_brief(&store, "src/views/CouponPage.vue", Some("table:coupons"))
        .expect("run_brief path trace");
    assert!(
        traced.path_trace.len() >= 3,
        "Expected path trace from CouponPage.vue to table:coupons, got: {:?}",
        traced.path_trace
    );
    assert!(traced.path_trace.first().unwrap().contains("CouponPage.vue"));
    assert!(traced.path_trace.last().unwrap().contains("table:coupons"));
}

#[test]
fn test_multi_repo_http_dto_sqlx_checks_rose_cochange_and_2strike_circuit_breaker() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let ws = tempfile::tempdir().expect("workspace tempdir");
    let fe_repo = ws.path().join("mall-web");
    init_git_repo(&fe_repo);
    write_file(
        &fe_repo,
        "src/api/orders.ts",
        concat!(
            "import axios from 'axios';\n",
            "export const payOrder = () => axios.post('/api/orders/pay', { orderId: '1', ghostDiscountField: 99 });\n",
            "export const loadOrphan = () => axios.get('/api/orders/missing_endpoint');\n",
            "export const loadExternal = () => fetch('https://api.stripe.com/v1/tokens');\n",
        ),
    );
    run_git(&fe_repo, &["add", "."]);
    run_git(&fe_repo, &["commit", "-m", "feat: frontend order api calls"]);

    // Standalone pure-FE repo WITHOUT `--peer` must emit 0 FE_ORPHAN_API false positives
    let pure_fe_store = index_workspace(&fe_repo, &[]).expect("index pure FE");
    let pure_fe_chk = run_check(
        &fe_repo,
        &pure_fe_store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check pure FE");
    assert_eq!(
        pure_fe_chk.high_count, 0,
        "Standalone pure-FE repo without backend peer must emit 0 HIGH false positives: {pure_fe_chk:?}"
    );

    // Backend Rust Axum + SQLx repo with ROSE co-change history and >30-file tangled commit
    let be_repo = ws.path().join("mall-server");
    init_git_repo(&be_repo);
    write_file(
        &be_repo,
        "migrations/001_orders.sql",
        "CREATE TABLE orders (id BIGINT PRIMARY KEY, amount_cents BIGINT NOT NULL, legacy_col TEXT);\n",
    );
    write_file(
        &be_repo,
        ".sqlx/query-orders.json",
        r#"{"db_name": "PostgreSQL", "query": "SELECT id, legacy_col FROM orders"}"#,
    );
    write_file(
        &be_repo,
        "src/routes.rs",
        concat!(
            "use axum::{routing::post, Json, Router};\n",
            "use serde::{Deserialize, Serialize};\n",
            "#[derive(Debug, Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct PayOrderReq {\n",
            "    pub order_id: String,\n",
            "    pub amount_cents: i64,\n",
            "}\n",
            "pub async fn pay_order(Json(_req): Json<PayOrderReq>) -> &'static str { \"ok\" }\n",
            "pub fn app_router() -> Router {\n",
            "    Router::new().route(\"/api/orders/pay\", post(pay_order))\n",
            "}\n",
        ),
    );
    write_file(&be_repo, "src/audit_partner.rs", "pub const AUDIT_VER: u32 = 1;\n");
    run_git(&be_repo, &["add", "."]);
    run_git(&be_repo, &["commit", "-m", "feat: commit 1 routes + audit_partner"]);

    // 2nd focused co-change commit touching routes.rs + audit_partner.rs
    write_file(
        &be_repo,
        "src/routes.rs",
        &format!("{}\npub const V: u32 = 2;\n", fs::read_to_string(be_repo.join("src/routes.rs")).unwrap()),
    );
    write_file(&be_repo, "src/audit_partner.rs", "pub const AUDIT_VER: u32 = 2;\n");
    run_git(&be_repo, &["add", "."]);
    run_git(&be_repo, &["commit", "-m", "feat: commit 2 routes + audit_partner"]);

    // 3rd focused co-change commit touching routes.rs + audit_partner.rs
    write_file(
        &be_repo,
        "src/routes.rs",
        &env_replace_v(&fs::read_to_string(be_repo.join("src/routes.rs")).unwrap(), 3),
    );
    write_file(&be_repo, "src/audit_partner.rs", "pub const AUDIT_VER: u32 = 3;\n");
    run_git(&be_repo, &["add", "."]);
    run_git(&be_repo, &["commit", "-m", "feat: commit 3 routes + audit_partner"]);

    // Two >30-file tangled commits touching routes.rs + 31 noise files (must be discarded by ROSE!)
    for wave in 1..=2 {
        write_file(
            &be_repo,
            "src/routes.rs",
            &env_replace_v(&fs::read_to_string(be_repo.join("src/routes.rs")).unwrap(), 10 + wave),
        );
        for n in 0..31 {
            write_file(
                &be_repo,
                &format!("src/noise_{n:02}.rs"),
                &format!("pub const N: u32 = {wave};\n"),
            );
        }
        run_git(&be_repo, &["add", "."]);
        run_git(&be_repo, &["commit", "-m", &format!("chore: tangled sweep {wave}")]);
    }

    // Now add uncommitted migration dropping `legacy_col` + edit `src/routes.rs` (leaving `src/audit_partner.rs` untouched)
    write_file(
        &be_repo,
        "migrations/002_drop_legacy.sql",
        "ALTER TABLE orders DROP COLUMN legacy_col;\n",
    );
    write_file(
        &be_repo,
        "src/routes.rs",
        &env_replace_v(&fs::read_to_string(be_repo.join("src/routes.rs")).unwrap(), 99),
    );

    let peers: Vec<(String, PathBuf)> = vec![("web".into(), fe_repo.clone())];
    let mut store = index_workspace(&be_repo, &peers).expect("index multi-repo");

    // Whole-workspace audit (`all: true`) catches FE_ORPHAN_API, DTO_FIELD_MISSING, SQLX_SCHEMA_DRIFT (HIGH) and JS_PRECISION_LOSS_RISK (MEDIUM)
    let all_chk = run_check(
        &be_repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check --all with peer");

    let codes: Vec<(&str, ChecklistSeverity)> = all_chk
        .findings
        .iter()
        .map(|f| (f.code.as_str(), f.severity))
        .collect();
    assert!(
        codes.contains(&("FE_ORPHAN_API", ChecklistSeverity::High)),
        "Expected HIGH FE_ORPHAN_API in {codes:?}"
    );
    assert!(
        !all_chk.findings.iter().any(|f| f.message.contains("stripe.com")),
        "External https:// URLs must never trigger FE_ORPHAN_API"
    );
    assert!(
        codes.contains(&("DTO_FIELD_MISSING", ChecklistSeverity::High)),
        "Expected HIGH DTO_FIELD_MISSING in {codes:?}"
    );
    assert!(
        codes.contains(&("SQLX_SCHEMA_DRIFT", ChecklistSeverity::High)),
        "Expected HIGH SQLX_SCHEMA_DRIFT in {codes:?}"
    );
    assert!(
        codes.contains(&("JS_PRECISION_LOSS_RISK", ChecklistSeverity::Medium)),
        "Expected MEDIUM JS_PRECISION_LOSS_RISK in {codes:?}"
    );
    assert!(
        !codes.contains(&("JS_PRECISION_LOSS_RISK", ChecklistSeverity::High)),
        "JS_PRECISION_LOSS_RISK must never be HIGH"
    );

    // Uncommitted diff check (`all: false`) catches touched `routes.rs` + `002_drop_legacy.sql` contracts AND ROSE `COCHANGE_REMINDER` for `src/audit_partner.rs` (NOT `noise_00.rs`!)
    let diff_chk = run_check(
        &be_repo,
        &store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("diff check");
    assert!(diff_chk
        .findings
        .iter()
        .any(|f| f.code == "SQLX_SCHEMA_DRIFT" && f.severity == ChecklistSeverity::High));
    assert!(diff_chk
        .findings
        .iter()
        .any(|f| f.code == "DTO_FIELD_MISSING" && f.severity == ChecklistSeverity::High));
    assert!(
        diff_chk.findings.iter().any(|f| f.code == "COCHANGE_REMINDER"
            && f.severity == ChecklistSeverity::Medium
            && f.target_file == "src/audit_partner.rs"),
        "Expected MEDIUM COCHANGE_REMINDER for src/audit_partner.rs, got: {:?}",
        diff_chk.findings
    );
    assert!(
        !diff_chk
            .findings
            .iter()
            .any(|f| f.code == "COCHANGE_REMINDER" && f.target_file.contains("noise_")),
        "Tangled >30-file commits must be excluded from ROSE COCHANGE_REMINDER"
    );

    // 2-strike Stop-hook circuit breaker (`fail_streak >= 2` trips `stop_circuit_tripped = true`)
    let snap1 =
        record_stop_hook_check(&be_repo, &mut store, "stop-sess").expect("stop strike 1");
    assert!(!snap1.high_breaks.is_empty());
    assert!(snap1.high_breaks.iter().all(|b| b.fail_streak == 1));
    assert!(
        !snap1.stop_circuit_tripped,
        "1st strike must NOT trip stop_circuit_tripped"
    );

    let snap2 =
        record_stop_hook_check(&be_repo, &mut store, "stop-sess").expect("stop strike 2");
    assert!(snap2.high_breaks.iter().all(|b| b.fail_streak >= 2));
    assert!(
        snap2.stop_circuit_tripped,
        "2nd consecutive strike on same HIGH break MUST trip stop_circuit_tripped"
    );

    // Fix both HIGH breaks (update .sqlx query + add ghostDiscountField to PayOrderReq) -> resets fail_streak = 0 & SYNCED!
    write_file(
        &be_repo,
        ".sqlx/query-orders.json",
        r#"{"db_name": "PostgreSQL", "query": "SELECT id FROM orders"}"#,
    );
    let fixed_routes = fs::read_to_string(be_repo.join("src/routes.rs"))
        .unwrap()
        .replace(
            "pub amount_cents: i64,",
            "pub amount_cents: i64,\n    pub ghost_discount_field: i32,",
        );
    write_file(&be_repo, "src/routes.rs", &fixed_routes);

    let mut store_fixed = index_workspace(&be_repo, &peers).expect("re-index after fix");
    let snap3 =
        record_stop_hook_check(&be_repo, &mut store_fixed, "stop-sess").expect("stop after fix");
    assert!(
        snap3.high_breaks.is_empty(),
        "Expected 0 HIGH breaks after fix, got: {:?}",
        snap3.high_breaks
    );
    assert!(!snap3.stop_circuit_tripped);
    assert!(
        snap3
            .items
            .iter()
            .filter(|i| i.severity == ChecklistSeverity::High)
            .all(|i| i.status == ChecklistStatus::Synced && i.fail_streak == 0),
        "Resolved HIGH items must reset to SYNCED with fail_streak = 0: {:?}",
        snap3.items
    );

    // Git range check (`HEAD~1..HEAD`) also works cleanly
    let range_chk = run_check(
        &be_repo,
        &store_fixed,
        &CheckOptions {
            all: false,
            git_range: Some("HEAD~1..HEAD".into()),
        },
    )
    .expect("git range check");
    assert!(range_chk.touched_files.contains(&"src/routes.rs".to_string()));
}

fn env_replace_v(src: &str, v: u32) -> String {
    let mut lines: Vec<String> = src
        .lines()
        .filter(|l| !l.starts_with("pub const V: u32"))
        .map(String::from)
        .collect();
    lines.push(format!("pub const V: u32 = {v};"));
    lines.join("\n") + "\n"
}

#[test]
fn test_ledger_footer_overflow_truncation_and_hostile_url_diff_non_cancellation() {
    use cotouch_core::schema::ChecklistKind;
    use cotouch_core::{ChecklistItemRow, LedgerSnapshot};

    // 1. Extreme overflow snapshot (15 touched files, 20 HIGH breaks, 8 long Chinese REQ notes)
    let touched_files: Vec<String> = (0..15)
        .map(|i| format!("src/modules/order_flow_{i:02}/OrderStepComponent_{i:02}.vue"))
        .collect();
    let high_breaks: Vec<ChecklistItemRow> = (0..20)
        .map(|i| ChecklistItemRow {
            session_id: "overflow".into(),
            item_key: format!("break:TAURI_ARG_MISMATCH:{i}"),
            item_kind: ChecklistKind::CoupledBreak,
            target_file: format!("src/views/GiantOrderPage_{i:02}.vue"),
            display_span: "L120-L125".into(),
            severity: ChecklistSeverity::High,
            status: ChecklistStatus::Broken,
            source_sha: "abc1234".into(),
            fail_streak: 1,
            context_note: format!(
                "TAURI_ARG_MISMATCH — invoke('submit_order_{i}') sent [\"payMethod\", \"couponId\"] != expected [\"paymentChannel\", \"couponCode\"] --ack"
            ),
            updated_at: 1,
        })
        .collect();
    let active_req_notes: Vec<ChecklistItemRow> = (0..8)
        .map(|i| ChecklistItemRow {
            session_id: "overflow".into(),
            item_key: format!("req:{i}"),
            item_kind: ChecklistKind::ReqRuleActive,
            target_file: "src/views/GiantOrderPage_00.vue".into(),
            display_span: String::new(),
            severity: ChecklistSeverity::Medium,
            status: ChecklistStatus::Reminded,
            source_sha: "abc1234".into(),
            fail_streak: 0,
            context_note: format!(
                "[ACTIVE] REQ-ORDER-9{i}@v3: 跨境大促满减叠加与门店折扣互斥核算细则 — 必须严格校验证券有效期与实付金额下限"
            ),
            updated_at: 1,
        })
        .collect();

    let snap = LedgerSnapshot {
        session_id: "overflow".into(),
        touched_files,
        items: Vec::new(),
        high_breaks,
        medium_reminders: Vec::new(),
        active_req_notes,
        stop_circuit_tripped: false,
    };
    let footer = format_mcp_ledger_footer(&snap);
    assert!(footer.contains("[cotouch ledger]"));
    assert!(footer.contains("(+12 more)"));
    assert!(footer.contains("more HIGH breaks"));
    assert!(!footer.contains("--ack"));
    assert!(
        footer.chars().count() <= 650,
        "Overflow footer exceeded 650 chars ({}):\n{footer}",
        footer.chars().count()
    );
    let est = conservative_token_estimate(&footer);
    assert!(
        est <= 180,
        "Overflow footer exceeded 180 tokens ({est}):\n{footer}"
    );

    // 2. Hostile URL string edit ("http://api.v1/pay" -> "http://api.v2/pay") MUST NOT cancel as a `//` comment!
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("url repo");
    let repo = tmp.path().join("url-app");
    init_git_repo(&repo);
    write_file(
        &repo,
        "src/config.ts",
        "export const ENDPOINT = 'http://gateway.internal/v1/orders'; // real comment\n",
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "chore: init url"]);

    write_file(
        &repo,
        "src/config.ts",
        "export const ENDPOINT = 'http://gateway.internal/v2/orders'; // updated comment\n",
    );
    let store = index_workspace_readonly(&repo, &[]).expect("readonly index");
    let chk = run_check(
        &repo,
        &store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("url diff check");
    assert_eq!(
        chk.touched_files,
        vec!["src/config.ts".to_string()],
        "URL change after http:// must never be stripped as a // comment"
    );
    assert!(
        run_check(
            &repo,
            &store,
            &CheckOptions {
                all: false,
                git_range: Some("--output=evil".into()),
            },
        )
        .is_err(),
        "git_range starting with '-' must be rejected"
    );
}
