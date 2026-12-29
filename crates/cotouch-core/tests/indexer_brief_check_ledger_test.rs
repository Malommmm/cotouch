use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::thread;
use std::time::Duration;

use cotouch_core::schema::{ChecklistSeverity, ChecklistStatus, ReqStatus};
use cotouch_core::timeline::{add_requirement_event, ReqAddInput};
use cotouch_core::{
    format_mcp_ledger_footer, index_workspace, index_workspace_readonly, refresh_diff_ledger,
    run_brief, run_check, CheckOptions,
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
    run_git(
        &repo,
        &["commit", "-m", "feat: baseline Tauri order workbench"],
    );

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
    assert_eq!(
        base_chk.high_count, 0,
        "Expected 0 HIGH on baseline: {base_chk:?}"
    );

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
    let rs_broken = rs_v1
        .replace("pay_method: String", "payment_channel: String")
        .replace("{user_id}:{pay_method}", "{user_id}:{payment_channel}");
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
    assert_eq!(
        broken_chk.high_count, 1,
        "Expected 1 HIGH break, got {broken_chk:?}"
    );
    assert!(broken_chk
        .findings
        .iter()
        .any(|f| f.severity == ChecklistSeverity::High && f.code == "TAURI_ARG_MISMATCH"));

    let snap = refresh_diff_ledger(&repo, &mut store_broken, "mcp-session-1")
        .expect("refresh_diff_ledger");
    assert_eq!(snap.high_breaks.len(), 1);
    let footer = format_mcp_ledger_footer(&snap);
    assert!(
        footer.contains("[cotouch ledger]"),
        "Missing header in:\n{footer}"
    );
    assert!(
        footer.contains("[!] HIGH"),
        "Missing [!] HIGH in:\n{footer}"
    );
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
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE file = 'src/app.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert!(
        ro_nodes >= 2,
        "Expected in-memory nodes for src/app.ts, got {ro_nodes}"
    );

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

    assert!(
        !report.seeds.is_empty(),
        "Expected seeds for Chinese/symbol query"
    );
    assert!(
        report
            .coupled_hits
            .iter()
            .any(|h| h.node_id == "tauri_cmd:redeem_coupon"),
        "Expected tauri_cmd:redeem_coupon in coupled_hits: {:?}",
        report.coupled_hits
    );
    assert!(
        report
            .table_writers
            .iter()
            .any(|w| w.table == "coupons" && w.writer_node_id == "tauri_cmd:redeem_coupon"),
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
    assert!(traced
        .path_trace
        .first()
        .unwrap()
        .contains("CouponPage.vue"));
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
    run_git(
        &fe_repo,
        &["commit", "-m", "feat: frontend order api calls"],
    );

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
    write_file(
        &be_repo,
        "src/audit_partner.rs",
        "pub const AUDIT_VER: u32 = 1;\n",
    );
    run_git(&be_repo, &["add", "."]);
    run_git(
        &be_repo,
        &["commit", "-m", "feat: commit 1 routes + audit_partner"],
    );

    // 2nd focused co-change commit touching routes.rs + audit_partner.rs
    write_file(
        &be_repo,
        "src/routes.rs",
        &format!(
            "{}\npub const V: u32 = 2;\n",
            fs::read_to_string(be_repo.join("src/routes.rs")).unwrap()
        ),
    );
    write_file(
        &be_repo,
        "src/audit_partner.rs",
        "pub const AUDIT_VER: u32 = 2;\n",
    );
    run_git(&be_repo, &["add", "."]);
    run_git(
        &be_repo,
        &["commit", "-m", "feat: commit 2 routes + audit_partner"],
    );

    // 3rd focused co-change commit touching routes.rs + audit_partner.rs
    write_file(
        &be_repo,
        "src/routes.rs",
        &env_replace_v(
            &fs::read_to_string(be_repo.join("src/routes.rs")).unwrap(),
            3,
        ),
    );
    write_file(
        &be_repo,
        "src/audit_partner.rs",
        "pub const AUDIT_VER: u32 = 3;\n",
    );
    run_git(&be_repo, &["add", "."]);
    run_git(
        &be_repo,
        &["commit", "-m", "feat: commit 3 routes + audit_partner"],
    );

    // Two >30-file tangled commits touching routes.rs + 31 noise files (must be discarded by ROSE!)
    for wave in 1..=2 {
        write_file(
            &be_repo,
            "src/routes.rs",
            &env_replace_v(
                &fs::read_to_string(be_repo.join("src/routes.rs")).unwrap(),
                10 + wave,
            ),
        );
        for n in 0..31 {
            write_file(
                &be_repo,
                &format!("src/noise_{n:02}.rs"),
                &format!("pub const N: u32 = {wave};\n"),
            );
        }
        run_git(&be_repo, &["add", "."]);
        run_git(
            &be_repo,
            &["commit", "-m", &format!("chore: tangled sweep {wave}")],
        );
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
        &env_replace_v(
            &fs::read_to_string(be_repo.join("src/routes.rs")).unwrap(),
            99,
        ),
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
        !all_chk
            .findings
            .iter()
            .any(|f| f.message.contains("stripe.com")),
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
        diff_chk
            .findings
            .iter()
            .any(|f| f.code == "COCHANGE_REMINDER"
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
    let snap1 = refresh_diff_ledger(&be_repo, &mut store, "stop:test").expect("stop strike 1");
    assert!(!snap1.high_breaks.is_empty());
    assert!(snap1.high_breaks.iter().all(|b| b.fail_streak == 1));
    assert!(
        !snap1.stop_circuit_tripped,
        "1st strike must NOT trip stop_circuit_tripped"
    );

    let snap2 = refresh_diff_ledger(&be_repo, &mut store, "stop:test").expect("stop strike 2");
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
        refresh_diff_ledger(&be_repo, &mut store_fixed, "stop:test").expect("stop after fix");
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
    assert!(range_chk
        .touched_files
        .contains(&"src/routes.rs".to_string()));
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

#[test]
fn test_fix_r1_rust_lifetimes_in_log_stripping_preserve_breaking_diffs_and_cancel_pure_logs() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("lifetime repo");
    let repo = tmp.path().join("lt-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/App.vue",
        concat!(
            "<script setup lang=\"ts\">\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "invoke(' lifetime_cmd'.trim(), { userId: 'u1' });\n",
            "</script>\n",
        )
        .replace("' lifetime_cmd'.trim()", "'lifetime_cmd'")
        .as_str(),
    );
    let rs_base = concat!(
        "pub struct AppState;\n",
        "fn helper<'a>(v: &'a str) -> &'a str { v }\n",
        "#[tauri::command]\n",
        "pub fn lifetime_cmd(_st: tauri::State<'_, AppState>, user_id: String) -> String {\n",
        "    helper(user_id.as_str()).to_string()\n",
        "}\n",
    );
    write_file(&repo, "src-tauri/src/cmd.rs", rs_base);
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: baseline lifetime command"]);

    // 1. Pure log edit in a hunk that ALSO shifts/touches a line with `State<'_, AppState>` and raw string `r#"a)b"#` -> MUST cancel!
    let rs_log_only = concat!(
        "pub struct AppState;\n",
        "fn helper<'a>(v: &'a str) -> &'a str { v }\n",
        "#[tauri::command]\n",
        "pub fn lifetime_cmd(\n",
        "    _st: tauri::State<'_, AppState>,\n",
        "    user_id: String\n",
        ") -> String {\n",
        "    tracing::info!(r#\"trace ) raw\"#);\n",
        "    println!(\"{:?}\", \"tag\" as &'static str);\n",
        "    helper(user_id.as_str()).to_string()\n",
        "}\n",
    );
    write_file(&repo, "src-tauri/src/cmd.rs", rs_log_only);
    let store_log = index_workspace(&repo, &[]).expect("index log-only lifetime");
    let chk_log = run_check(
        &repo,
        &store_log,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("check log-only lifetime");
    assert!(
        chk_log.touched_files.is_empty(),
        "Pure log + formatting edit around State<'_, AppState> must cancel: {:?}",
        chk_log.touched_files
    );

    // 2. `println!("{:?}", x as &'static str);` followed by a real breaking code edit using `'a` lifetime -> MUST NOT cancel!
    let rs_breaking = concat!(
        "pub struct AppState;\n",
        "fn helper<'a>(v: &'a str) -> &'a str {\n",
        "    println!(\"{:?}\", v as &'a str);\n",
        "    v\n",
        "}\n",
        "#[tauri::command]\n",
        "pub fn lifetime_cmd(_st: tauri::State<'_, AppState>, account_id: String) -> String {\n",
        "    println!(\"{:?}\", \"x\" as &'static str);\n",
        "    helper(account_id.as_str() as &'_ str).to_string()\n",
        "}\n",
    );
    write_file(&repo, "src-tauri/src/cmd.rs", rs_breaking);
    let store_brk = index_workspace(&repo, &[]).expect("index breaking lifetime");
    let chk_brk = run_check(
        &repo,
        &store_brk,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("check breaking lifetime");
    assert_eq!(
        chk_brk.touched_files,
        vec!["src-tauri/src/cmd.rs".to_string()]
    );
    assert!(
        chk_brk
            .findings
            .iter()
            .any(|f| f.code == "TAURI_ARG_MISMATCH" && f.severity == ChecklistSeverity::High),
        "Expected HIGH TAURI_ARG_MISMATCH despite Rust lifetimes in println!: {chk_brk:?}"
    );
}

#[test]
fn test_fix_r1_peer_repo_uncommitted_diff_and_root_only_peer_reset() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let ws = tempfile::tempdir().expect("peer diff ws");
    let fe_repo = ws.path().join("peer-web");
    init_git_repo(&fe_repo);
    write_file(
        &fe_repo,
        "src/api/orders.ts",
        concat!(
            "import axios from 'axios';\n",
            "export const payOrder = () => axios.post('/api/orders/pay', { orderId: '1' });\n",
        ),
    );
    run_git(&fe_repo, &["add", "."]);
    run_git(&fe_repo, &["commit", "-m", "feat: clean fe baseline"]);

    let be_repo = ws.path().join("main-server");
    init_git_repo(&be_repo);
    write_file(
        &be_repo,
        "src/routes.rs",
        concat!(
            "use axum::{routing::post, Json, Router};\n",
            "use serde::{Deserialize, Serialize};\n",
            "#[derive(Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct PayReq { pub order_id: String }\n",
            "pub async fn pay(Json(_r): Json<PayReq>) -> &'static str { \"ok\" }\n",
            "pub fn app() -> Router { Router::new().route(\"/api/orders/pay\", post(pay)) }\n",
        ),
    );
    run_git(&be_repo, &["add", "."]);
    run_git(&be_repo, &["commit", "-m", "feat: clean be baseline"]);

    // Uncommitted break ONLY inside `--peer` (`fe_repo`), while `be_repo` is 100% clean
    write_file(
        &fe_repo,
        "src/api/orders.ts",
        concat!(
            "import axios from 'axios';\n",
            "export const payOrder = () => axios.post('/api/orders/pay', { orderId: '1', peerBadField: 2 });\n",
            "export const ghostCall = () => axios.get('/api/orders/peer_orphan');\n",
        ),
    );

    let peers = vec![("web".to_string(), fe_repo.clone())];
    let mut store = index_workspace(&be_repo, &peers).expect("index with dirty peer");
    let diff_chk = run_check(
        &be_repo,
        &store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("diff check across dirty peer");
    assert_eq!(
        diff_chk.touched_files,
        vec!["web:src/api/orders.ts".to_string()]
    );
    assert!(diff_chk
        .findings
        .iter()
        .any(|f| f.code == "DTO_FIELD_MISSING" && f.severity == ChecklistSeverity::High));
    assert!(diff_chk
        .findings
        .iter()
        .any(|f| f.code == "FE_ORPHAN_API" && f.severity == ChecklistSeverity::High));

    let snap =
        refresh_diff_ledger(&be_repo, &mut store, "mcp:peer").expect("ledger with dirty peer");
    assert_eq!(snap.high_breaks.len(), 2);
    let footer = format_mcp_ledger_footer(&snap);
    assert!(footer.contains("[!] HIGH"));
    drop(store);

    // Re-running bare `index_workspace(&be_repo, &[])` (root-only!) MUST reset active peers to [] and never inspect `fe_repo`
    let mut root_only_store = index_workspace(&be_repo, &[]).expect("index root-only");
    let ro_chk = run_check(
        &be_repo,
        &root_only_store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("root-only diff check");
    assert!(ro_chk.touched_files.is_empty());
    assert_eq!(ro_chk.high_count, 0);
    let ro_snap =
        refresh_diff_ledger(&be_repo, &mut root_only_store, "mcp:peer").expect("root-only ledger");
    assert!(ro_snap.high_breaks.is_empty());
}

#[test]
fn test_fix_r1_footer_long_cjk_monorepo_paths_never_exceed_180_tokens_or_starve_high_breaks() {
    use cotouch_core::schema::ChecklistKind;
    use cotouch_core::{ChecklistItemRow, LedgerSnapshot};

    let touched_files: Vec<String> = (0..4)
        .map(|i| {
            format!(
                "packages/跨境电商核心交易中台_企业旗舰版前端工作区_{i}/src/modules/双十二大促满减优惠券核销与结算管理中心/views/超长订单收银台确认弹窗页面_{i}.vue"
            )
        })
        .collect();
    let high_breaks: Vec<ChecklistItemRow> = (0..3)
        .map(|i| ChecklistItemRow {
            session_id: "cjk".into(),
            item_key: format!("break:{i}"),
            item_kind: ChecklistKind::CoupledBreak,
            target_file: touched_files[i].clone(),
            display_span: "L188-L195".into(),
            severity: ChecklistSeverity::High,
            status: ChecklistStatus::Broken,
            source_sha: "deadbeef".into(),
            fail_streak: 1,
            context_note: format!(
                "TAURI_ARG_MISMATCH — 调用提交订单接口参数名与后端命令不一致（前端传入旧版支付渠道参数导致跨端契约断裂_{i}）"
            ),
            updated_at: 1,
        })
        .collect();
    let active_req_notes = vec![ChecklistItemRow {
        session_id: "cjk".into(),
        item_key: "req:0".into(),
        item_kind: ChecklistKind::ReqRuleActive,
        target_file: touched_files[0].clone(),
        display_span: String::new(),
        severity: ChecklistSeverity::Medium,
        status: ChecklistStatus::Reminded,
        source_sha: "deadbeef".into(),
        fail_streak: 0,
        context_note: "[ACTIVE] REQ-ORDER-88@v2: 双十二跨境大促满减优惠券叠加与实付下限风控核算规则 — 严禁绕过渠道校验".into(),
        updated_at: 1,
    }];

    let snap = LedgerSnapshot {
        session_id: "cjk".into(),
        touched_files,
        items: Vec::new(),
        high_breaks,
        medium_reminders: Vec::new(),
        active_req_notes,
        stop_circuit_tripped: false,
    };
    let footer = format_mcp_ledger_footer(&snap);
    let est = conservative_token_estimate(&footer);
    assert!(
        est <= 180,
        "Long CJK footer exceeded 180 tokens ({est}):\n{footer}"
    );
    assert!(
        footer.chars().count() <= 650,
        "Long CJK footer exceeded 650 chars ({}):\n{footer}",
        footer.chars().count()
    );
    assert!(
        footer.contains("[!] HIGH TAURI_ARG_MISMATCH"),
        "Long CJK paths in lines[0] must NEVER starve [!] HIGH breaks:\n{footer}"
    );
    assert!(
        footer.contains("REQ-ORDER-88@v2"),
        "Long CJK paths must NEVER starve [i] active requirement note:\n{footer}"
    );
}

#[test]
fn test_fix_r1_pruned_venv_passive_openapi_never_leaks_via_fallback() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("venv passive repo");
    let repo = tmp.path().join("passive-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "migrations/001_orders.sql",
        "CREATE TABLE orders (id BIGINT PRIMARY KEY);\n",
    );
    write_file(
        &repo,
        "venv/lib/site-packages/pkg/openapi.json",
        r#"{"openapi":"3.0.0","paths":{"/api/venv_leaked":{"get":{"responses":{"200":{"description":"ok"}}}}}}"#,
    );
    write_file(
        &repo,
        "__pycache__/swagger.json",
        r#"{"swagger":"2.0","paths":{"/api/pycache_leaked":{"post":{"responses":{"200":{"description":"ok"}}}}}}"#,
    );

    let store = index_workspace(&repo, &[]).expect("index repo with pruned passive specs");
    let leaked: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id LIKE '%leaked%' OR file LIKE 'venv/%' OR file LIKE '__pycache__/%'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(
        leaked, 0,
        "Pruned venv/ and __pycache__/ passive contracts must never leak into nodes"
    );
}

#[test]
fn test_fix_r1_diff_double_minus_plus_hunk_lines_and_sole_parameterized_endpoint_deletion() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("hunk + sole route repo");
    let repo = tmp.path().join("sole-route-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/counter.ts",
        "export function adjust(mutRetries: number) {\n--mutRetries;\nreturn mutRetries;\n}\n",
    );
    write_file(
        &repo,
        "src/api.ts",
        "export const getOrder = (id: string) => fetch(`/api/orders/${id}`);\n",
    );
    write_file(
        &repo,
        "src/routes.rs",
        concat!(
            "use axum::{routing::get, Router};\n",
            "pub async fn get_order() -> &'static str { \"ok\" }\n",
            "pub fn router() -> Router {\n",
            "    Router::new().route(\"/api/orders/:id\", get(get_order))\n",
            "}\n",
        ),
    );
    run_git(&repo, &["add", "."]);
    run_git(
        &repo,
        &[
            "commit",
            "-m",
            "feat: baseline counter + sole parameterized route",
        ],
    );

    // 1. Replace `--mutRetries;` (`---mutRetries;` in unified diff) with `++mutRetries;` (`+++mutRetries;` in unified diff)
    write_file(
        &repo,
        "src/counter.ts",
        "export function adjust(mutRetries: number) {\n++mutRetries;\nreturn mutRetries;\n}\n",
    );
    // 2. Delete the SOLE backend HTTP route `/api/orders/:id` while `src/api.ts` is untouched
    write_file(
        &repo,
        "src/routes.rs",
        concat!(
            "use axum::Router;\n",
            "pub fn router() -> Router {\n",
            "    Router::new()\n",
            "}\n",
        ),
    );

    let store = index_workspace(&repo, &[]).expect("re-index after sole route deletion");
    let chk = run_check(
        &repo,
        &store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("diff check after --/++ edit and sole route deletion");

    assert!(
        chk.touched_files.contains(&"src/counter.ts".to_string()),
        "Hunk lines starting with `--` / `++` (`---` / `+++` in diff) must not be dropped: {:?}",
        chk.touched_files
    );
    assert!(
        chk.findings
            .iter()
            .any(|f| f.code == "FE_ORPHAN_API" && f.severity == ChecklistSeverity::High),
        "Deleting sole parameterized backend route `/api/orders/:id` must trigger HIGH FE_ORPHAN_API: {chk:?}"
    );
}

#[test]
fn test_fix_wave_tauri_optional_spread_dynamic_args_and_axum_path_untyped_unresolved_zero_false_blocks(
) {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("strict redline repo");
    let repo = tmp.path().join("strict-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/api/client.ts",
        concat!(
            "import axios from 'axios';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "export interface KnownFeView { id: string; extraUnresolvedField: string; }\n",
            "export async function okTauriCalls(base: Record<string, unknown>, dynPayload: any) {\n",
            "  await invoke('cmd_with_opt', { orderId: 'O-1' });\n",
            "  await invoke('cmd_all_opt');\n",
            "  await invoke('cmd_with_opt', { ...base, couponCode: 'VIP' });\n",
            "  await invoke('cmd_with_opt', dynPayload);\n",
            "  const spreadLocal = { ...base, couponCode: 'VIP2' };\n",
            "  await invoke('cmd_with_opt', spreadLocal);\n",
            "}\n",
            "export async function okHttpCalls(id: string) {\n",
            "  await axios.post(`/api/orders/${id}/meta`, { customTag: 'vip', arbitrary: 123 });\n",
            "  await axios.post(`/api/orders/${id}/cancel`, { cancelReason: 'user' });\n",
            "  await axios.post('/api/orders/form_map', { anyFormKey: 'abc' });\n",
            "  await axios.post('/api/orders/raw_bytes', { rawField: 1 });\n",
            "  await axios.post('/api/orders/raw_string', { strField: 2 });\n",
            "  await axios.post('/api/orders/ext_unresolved', { extOnlyField: true });\n",
            "  await axios.post('/api/orders/flat_unresolved', { orderId: '1', flatExtField: 'ok' });\n",
            "  await axios.get<KnownFeView>('/api/orders/ext_resp');\n",
            "  await axios.get<KnownFeView>('/api/orders/flat_resp');\n",
            "}\n",
            "export async function brokenFetchJsonStringify() {\n",
            "  await fetch('/api/orders/strict_pay', {\n",
            "    method: 'POST',\n",
            "    body: JSON.stringify({ orderId: '1', unknownFetchKey: 'bad' }),\n",
            "  });\n",
            "}\n",
            "export async function brokenTauriCalls(base: Record<string, unknown>) {\n",
            "  await invoke('cmd_with_opt', { couponCode: 'MISSING_REQUIRED_ORDER_ID' });\n",
            "  await invoke('cmd_with_opt', { ...base, bogusExtraArg: 1 });\n",
            "}\n",
        ),
    );

    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        concat!(
            "use axum::{body::Bytes, extract::{Form, Path}, routing::{get, post}, Json, Router};\n",
            "use serde::{Deserialize, Serialize};\n",
            "use std::collections::HashMap;\n",
            "use crate::external_crate::{UnresolvedExternalReq, UnresolvedExternalResp, UnresolvedFlatBase};\n",
            "\n",
            "#[tauri::command]\n",
            "pub fn cmd_with_opt(order_id: String, coupon_code: Option<String>) -> String {\n",
            "    format!(\"{order_id}:{coupon_code:?}\")\n",
            "}\n",
            "#[tauri::command]\n",
            "pub fn cmd_all_opt(filter: Option<String>) -> String {\n",
            "    format!(\"{filter:?}\")\n",
            "}\n",
            "\n",
            "#[derive(Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct OrderPath { pub id: String }\n",
            "\n",
            "#[derive(Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct StrictPayReq { pub order_id: String }\n",
            "\n",
            "#[derive(Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct FlatReqWithUnresolved {\n",
            "    pub order_id: String,\n",
            "    #[serde(flatten)]\n",
            "    pub extra: UnresolvedFlatBase,\n",
            "}\n",
            "\n",
            "#[derive(Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct FlatRespWithUnresolved {\n",
            "    pub id: String,\n",
            "    #[serde(flatten)]\n",
            "    pub extra: UnresolvedFlatBase,\n",
            "}\n",
            "\n",
            "pub async fn update_meta(Path(_p): Path<OrderPath>, Json(_v): Json<serde_json::Value>) -> &'static str { \"ok\" }\n",
            "pub async fn cancel_with_path_only(Path(_p): Path<OrderPath>) -> &'static str { \"ok\" }\n",
            "pub async fn submit_form_map(Form(_m): Form<HashMap<String, String>>) -> &'static str { \"ok\" }\n",
            "pub async fn upload_bytes(_b: Bytes) -> &'static str { \"ok\" }\n",
            "pub async fn upload_string(_s: String) -> &'static str { \"ok\" }\n",
            "pub async fn create_ext(Json(_r): Json<UnresolvedExternalReq>) -> &'static str { \"ok\" }\n",
            "pub async fn create_flat(Json(_r): Json<FlatReqWithUnresolved>) -> &'static str { \"ok\" }\n",
            "pub async fn get_ext_resp() -> Json<UnresolvedExternalResp> { todo!() }\n",
            "pub async fn get_flat_resp() -> Json<FlatRespWithUnresolved> { todo!() }\n",
            "pub async fn strict_pay(Json(_r): Json<StrictPayReq>) -> &'static str { \"ok\" }\n",
            "\n",
            "pub fn router() -> Router {\n",
            "    Router::new()\n",
            "        .route(\"/api/orders/:id/meta\", post(update_meta))\n",
            "        .route(\"/api/orders/:id/cancel\", post(cancel_with_path_only))\n",
            "        .route(\"/api/orders/form_map\", post(submit_form_map))\n",
            "        .route(\"/api/orders/raw_bytes\", post(upload_bytes))\n",
            "        .route(\"/api/orders/raw_string\", post(upload_string))\n",
            "        .route(\"/api/orders/ext_unresolved\", post(create_ext))\n",
            "        .route(\"/api/orders/flat_unresolved\", post(create_flat))\n",
            "        .route(\"/api/orders/ext_resp\", get(get_ext_resp))\n",
            "        .route(\"/api/orders/flat_resp\", get(get_flat_resp))\n",
            "        .route(\"/api/orders/strict_pay\", post(strict_pay))\n",
            "}\n",
        ),
    );

    let store = index_workspace(&repo, &[]).expect("index strict redline repo");
    let chk = run_check(
        &repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("run_check strict redline");

    let high_findings: Vec<_> = chk
        .findings
        .iter()
        .filter(|f| f.severity == ChecklistSeverity::High)
        .collect();

    // Must ONLY flag:
    // 1. fetch JSON.stringify unknownFetchKey on /api/orders/strict_pay
    // 2. invoke('cmd_with_opt', { couponCode: ... }) missing required orderId
    // 3. invoke('cmd_with_opt', { ...base, bogusExtraArg: 1 }) unknown arg
    assert_eq!(
        high_findings.len(),
        3,
        "Expected exactly 3 deterministic HIGH findings (0 false blocks on Option<T>/spread/dynamic/Path<T>/untyped/unresolved), got: {high_findings:#?}"
    );
    assert!(
        high_findings
            .iter()
            .any(|f| f.code == "DTO_FIELD_MISSING" && f.message.contains("unknownFetchKey")),
        "fetch JSON.stringify({{...}}) must extract payload_fields and catch unknownFetchKey: {high_findings:#?}"
    );
    assert_eq!(
        high_findings
            .iter()
            .filter(|f| f.code == "TAURI_ARG_MISMATCH")
            .count(),
        2,
        "Expected exactly 2 true-positive TAURI_ARG_MISMATCH breaks: {high_findings:#?}"
    );
}

#[test]
fn test_fix_wave_same_name_fe_vs_be_dto_isolation_catches_response_field_missing() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("same-name dto repo");
    let repo = tmp.path().join("dto-collision-app");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/types.ts",
        "export interface OrderResp { id: string; feOnlyDiscountBadge: string; }\n",
    );
    write_file(
        &repo,
        "src/OrderView.vue",
        concat!(
            "<script setup lang=\"ts\">\n",
            "import axios from 'axios';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "import type { OrderResp } from './types';\n",
            "export const loadViaTauri = () => invoke<OrderResp>('get_order_detail', { orderId: '1' });\n",
            "export const loadViaHttp = (id: string) => axios.get<OrderResp>(`/api/orders/${id}`);\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        concat!(
            "use axum::{extract::Path, routing::get, Json, Router};\n",
            "use serde::{Deserialize, Serialize};\n",
            "#[derive(Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct OrderResp {\n",
            "    pub id: String,\n",
            "}\n",
            "#[tauri::command]\n",
            "pub fn get_order_detail(order_id: String) -> Result<OrderResp, String> {\n",
            "    Ok(OrderResp { id: order_id })\n",
            "}\n",
            "pub async fn http_get_order(Path(id): Path<String>) -> Json<OrderResp> {\n",
            "    Json(OrderResp { id })\n",
            "}\n",
            "pub fn router() -> Router {\n",
            "    Router::new().route(\"/api/orders/:id\", get(http_get_order))\n",
            "}\n",
        ),
    );

    let store = index_workspace(&repo, &[]).expect("index same-name dto repo");
    let fe_dto_exists: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = 'type:fe:OrderResp' AND file = 'src/types.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    let be_dto_exists: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = 'type:OrderResp' AND file = 'src-tauri/src/lib.rs'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(
        fe_dto_exists, 1,
        "Expected type:fe:OrderResp preserved in Store"
    );
    assert_eq!(
        be_dto_exists, 1,
        "Expected type:OrderResp preserved in Store"
    );

    let chk = run_check(
        &repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("run_check same-name dto");
    let resp_breaks: Vec<_> = chk
        .findings
        .iter()
        .filter(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "DTO_FIELD_MISSING"
                && f.message.contains("feOnlyDiscountBadge")
        })
        .collect();
    assert_eq!(
        resp_breaks.len(),
        2,
        "Expected HIGH response DTO_FIELD_MISSING on both invoke<OrderResp> and axios.get<OrderResp>, got: {:#?}",
        chk.findings
    );
}

#[test]
fn test_fix_wave_deleted_anchored_file_transitions_to_needs_review_and_global_req_sort() {
    use cotouch_core::schema::AnchorBindState;
    use cotouch_core::timeline::list_requirements;

    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let tmp = tempfile::tempdir().expect("deleted anchor repo");
    let repo = tmp.path().join("req-del-app");
    init_git_repo(&repo);

    write_file(&repo, "src/a_legacy.ts", "export const legacyVal = 1;\n");
    write_file(&repo, "src/b_current.ts", "export const currentVal = 1;\n");
    write_file(
        &repo,
        "src/z_coupon.vue",
        concat!(
            "<template><el-dialog v-model=\"open\" title=\"优惠券\">ok</el-dialog></template>\n",
            "<script setup lang=\"ts\">\nimport { ref } from 'vue';\nconst open = ref(false);\n</script>\n",
        ),
    );
    run_git(&repo, &["add", "."]);
    run_git(
        &repo,
        &[
            "commit",
            "-m",
            "feat: baseline files for req anchor lifecycle",
        ],
    );

    let mut store = index_workspace(&repo, &[]).expect("index baseline");

    // Anchor two SUPERSEDED v1 requirements on alphabetically-earlier `src/a_legacy.ts`
    for req_id in ["REQ-AAA-01", "REQ-AAA-02"] {
        add_requirement_event(
            &repo,
            &mut store,
            &ReqAddInput {
                req_id: req_id.into(),
                status: ReqStatus::Active,
                supersedes_version: None,
                title: format!("{req_id} 旧版规则"),
                rule_summary: "已废弃旧逻辑".into(),
                change_reason: "v1".into(),
                anchor_targets: vec![("src/a_legacy.ts".into(), "*".into())],
            },
        )
        .unwrap();
        add_requirement_event(
            &repo,
            &mut store,
            &ReqAddInput {
                req_id: req_id.into(),
                status: ReqStatus::Active,
                supersedes_version: Some(1),
                title: format!("{req_id} 新版迁移到 b_current"),
                rule_summary: "迁移至新模块".into(),
                change_reason: "v2".into(),
                anchor_targets: vec![("src/b_current.ts".into(), "*".into())],
            },
        )
        .unwrap();
    }

    // Anchor ACTIVE requirement on alphabetically-later `src/z_coupon.vue`
    add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-ZZZ-99".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "核心优惠券弹窗强校验".into(),
            rule_summary: "禁止误删优惠券核销主弹窗".into(),
            change_reason: "风控红线".into(),
            anchor_targets: vec![("src/z_coupon.vue".into(), "modal#优惠券".into())],
        },
    )
    .unwrap();
    drop(store);

    // Delete `src/z_coupon.vue` AND modify `src/a_legacy.ts` (uncommitted multi-file diff!)
    fs::remove_file(repo.join("src/z_coupon.vue")).unwrap();
    write_file(&repo, "src/a_legacy.ts", "export const legacyVal = 2;\n");

    // Re-index twice to prove both initial deletion AND subsequent re-index keep `NEEDS_REVIEW`
    let _ = index_workspace(&repo, &[]).expect("re-index #1 after delete");
    let mut store2 = index_workspace(&repo, &[]).expect("re-index #2 after delete");

    let reqs = list_requirements(&store2, None).expect("list_requirements");
    let z_entry = reqs
        .iter()
        .find(|e| e.req_id == "REQ-ZZZ-99" && e.version == 1)
        .expect("REQ-ZZZ-99@v1");
    assert_eq!(
        z_entry.anchors[0].bind_state,
        AnchorBindState::NeedsReview,
        "Deleted anchored file MUST transition bind_state to NEEDS_REVIEW, got: {:?}",
        z_entry.anchors
    );

    let snap = refresh_diff_ledger(&repo, &mut store2, "del-anchor-test").expect("refresh ledger");
    assert!(
        snap.active_req_notes
            .first()
            .is_some_and(|r| r.context_note.starts_with("[ACTIVE][NEEDS_REVIEW] REQ-ZZZ-99@v1")),
        "Global requirement sort must place [ACTIVE][NEEDS_REVIEW] ahead of [SUPERSEDED] across multi-file diffs, got: {:#?}",
        snap.active_req_notes
    );
    let footer = format_mcp_ledger_footer(&snap);
    assert!(
        footer.contains("[ACTIVE][NEEDS_REVIEW] REQ-ZZZ-99@v1"),
        "Top-2 footer notes must surface [ACTIVE][NEEDS_REVIEW] REQ-ZZZ-99@v1 instead of being starved by earlier files' [SUPERSEDED] notes:\n{footer}"
    );
}
