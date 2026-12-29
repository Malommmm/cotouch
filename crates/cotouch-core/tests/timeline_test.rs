use std::fmt::Write as _;
use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::{Arc, Mutex};

use cotouch_core::extractors::{
    LanguageExtractor, RepoContext, TsContractsExtractor, TsModuleResolver, VueTsxRegionExtractor,
};
use cotouch_core::schema::{
    AnchorBindState, Confidence, ExtractedUnit, NodeKind, NodeRole, NodeRow, PageRegionRow,
    Provenance, RegionKind, ReqStatus,
};
use cotouch_core::slicer::slice_region;
use cotouch_core::timeline::{
    add_requirement_event, bind_requirement_anchor, export_client_timeline_markdown,
    list_requirements, query_git_region_history_on_demand, rebind_anchors_by_fingerprint,
    resolve_external_ledger_path, sync_external_timeline_to_store, ReqAddInput,
};
use cotouch_core::{FileDigest, Store};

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
    fs::create_dir_all(repo).expect("create repo dir");
    run_git(repo, &["init"]);
    run_git(repo, &["config", "user.name", "Cotouch Test"]);
    run_git(repo, &["config", "user.email", "test@cotouch.local"]);
    run_git(repo, &["config", "commit.gpgsign", "false"]);
}

fn write_and_index_vue(repo: &Path, store: &mut Store, rel: &str, src: &str) {
    let full = repo.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent");
    }
    fs::write(&full, src.as_bytes()).expect("write vue");
    let resolver = Arc::new(TsModuleResolver::discover(repo).expect("discover resolver"));
    let vue_ext = VueTsxRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));
    let unit = vue_ext
        .extract(&RepoContext::new("", repo), rel, src)
        .expect("extract vue");
    let digest = FileDigest::compute(&full).expect("digest");
    store
        .sync_incremental(&[(rel.to_string(), digest, unit)], &[])
        .expect("sync_incremental");
}

#[test]
fn test_external_timeline_leaves_zero_repo_files_and_survives_git_revert() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let repo_tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = repo_tmp.path().join("order-web");
    init_git_repo(&repo);

    let vue_rel = "src/views/OrderWorkbench.vue";
    let v1_src = concat!(
        "<template>\n",
        "  <div class=\"workbench\">\n",
        "    <el-dialog v-model=\"state.couponVisible\" title=\"优惠券核销\">\n",
        "      <span class=\"coupon-tag\">{{ state.couponCode }}</span>\n",
        "    </el-dialog>\n",
        "  </div>\n",
        "</template>\n",
        "<script setup lang=\"ts\">\n",
        "import { reactive } from 'vue';\n",
        "const state = reactive({ couponVisible: false, couponCode: 'FIRST20' });\n",
        "function applyCoupon() { return state.couponCode; }\n",
        "</script>\n",
    );

    let mut store = Store::open(&repo).expect("open store");
    write_and_index_vue(&repo, &mut store, vue_rel, v1_src);
    run_git(&repo, &["add", "."]);
    run_git(
        &repo,
        &["commit", "-m", "feat: add V1 OrderWorkbench coupon modal"],
    );

    // Pure read-only check: resolving path and syncing missing ledger must NOT create files/dirs
    let (repo_id, ledger_file) = resolve_external_ledger_path(&repo).expect("resolve ledger path");
    assert!(repo_id.len() >= 24 && repo_id.chars().all(|c| c.is_ascii_hexdigit()));
    assert!(
        !ledger_file.exists() && !ledger_file.parent().unwrap().exists(),
        "resolve_external_ledger_path must not create directories on disk"
    );
    sync_external_timeline_to_store(&repo, &mut store).expect("sync non-existent ledger");
    assert!(
        !ledger_file.exists() && !ledger_file.parent().unwrap().exists(),
        "sync_external_timeline_to_store must not create directories or files when ledger is absent"
    );

    // Record REQ-ORDER-11 v1 (ACTIVE)
    let v1_ver = add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-ORDER-11".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "满100减20首单券规则".into(),
            rule_summary: "满100减20优惠券仅限新客首单核销，不可与门店折扣同享".into(),
            change_reason: "一期大促上线基线规则".into(),
            anchor_targets: vec![(vue_rel.into(), "modal#coupon".into())],
        },
    )
    .expect("add REQ-ORDER-11 v1");
    assert_eq!(v1_ver, 1);
    assert!(
        ledger_file.is_file(),
        "external timeline.jsonl must be created outside repo"
    );

    // Commit V2 business code and record REQ-ORDER-11 v2 superseding v1
    let v2_src = v1_src.replace("FIRST20", "VIP_STACK20");
    write_and_index_vue(&repo, &mut store, vue_rel, &v2_src);
    run_git(&repo, &["add", "."]);
    run_git(
        &repo,
        &["commit", "-m", "feat: allow VIP stackable coupon in V2"],
    );

    let v2_ver = add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-ORDER-11".into(),
            status: ReqStatus::Active,
            supersedes_version: Some(1),
            title: "满100减20可叠加门店VIP折扣".into(),
            rule_summary: "允许满100减20优惠券与门店VIP折扣同享核销".into(),
            change_reason: "双十二大促业务规则升级".into(),
            anchor_targets: vec![(vue_rel.into(), "modal#coupon".into())],
        },
    )
    .expect("add REQ-ORDER-11 v2");
    assert_eq!(v2_ver, 2);

    // 1. Assert `git status --porcelain` inside business repo is 100% empty ("")
    let porcelain = run_git(&repo, &["status", "--porcelain"]);
    assert_eq!(
        porcelain, "",
        "Business repo must have 100% zero dirty/untracked files, got: {porcelain}"
    );
    assert!(
        !repo.join(".cotouch").exists(),
        ".cotouch directory must never be created inside business repo"
    );

    // 2. Emergency production rollback (`git revert --no-edit HEAD`) and brand-new Store open
    drop(store);
    run_git(&repo, &["revert", "--no-edit", "HEAD"]);
    assert_eq!(run_git(&repo, &["status", "--porcelain"]), "");

    let reverted_src = fs::read_to_string(repo.join(vue_rel)).expect("read reverted vue");
    assert!(reverted_src.contains("FIRST20"));

    let mut fresh_store = Store::open(&repo).expect("re-open fresh store");
    write_and_index_vue(&repo, &mut fresh_store, vue_rel, &reverted_src);
    sync_external_timeline_to_store(&repo, &mut fresh_store).expect("sync external timeline");

    let entries = list_requirements(&fresh_store, Some(vue_rel)).expect("list requirements");
    assert_eq!(entries.len(), 2);
    assert_eq!(entries[0].version, 1);
    assert_eq!(entries[0].status, ReqStatus::Superseded);
    assert_eq!(entries[0].superseded_by, "REQ-ORDER-11@v2");
    assert_eq!(entries[1].version, 2);
    assert_eq!(entries[1].status, ReqStatus::Active);

    // Verify slice_region surfaces [ACTIVE] v2 and [SUPERSEDED by REQ-ORDER-11@v2] v1 cleanly
    let slice = slice_region(&repo, &fresh_store, vue_rel, Some("coupon"), 2).expect("slice");
    assert!(
        slice
            .active_requirements
            .iter()
            .any(|s| s.starts_with("[ACTIVE] REQ-ORDER-11@v2:")),
        "Expected [ACTIVE] REQ-ORDER-11@v2 in {:?}",
        slice.active_requirements
    );
    assert!(
        slice
            .active_requirements
            .iter()
            .any(|s| s.starts_with("[SUPERSEDED by REQ-ORDER-11@v2] REQ-ORDER-11@v1:")),
        "Expected clean [SUPERSEDED by REQ-ORDER-11@v2] without double-prefix in {:?}",
        slice.active_requirements
    );

    // 3. Reformat `OrderWorkbench.vue` shifting `modal#coupon` by +42 lines (CRLF + comments)
    let orig_modal_line = entries[1].anchors[0]
        .start_line
        .expect("v1 modal start_line");
    let mut prefix = String::new();
    for i in 1..=42 {
        let _ = writeln!(prefix, "<!-- 顶部排版占位注释第 {i} 行 -->");
    }
    let reformatted_src = format!(
        concat!(
            "{prefix}<template>\r\n",
            "  <div class=\"workbench\">\r\n",
            "    <!-- 格式化多行属性 -->\r\n",
            "    <el-dialog\r\n",
            "      v-model=\"state.couponVisible\"\r\n",
            "      title=\"优惠券核销\"\r\n",
            "    >\r\n",
            "      <span class=\"coupon-tag\">{{{{ state.couponCode }}}}</span>\r\n",
            "    </el-dialog>\r\n",
            "  </div>\r\n",
            "</template>\r\n",
            "<script setup lang=\"ts\">\r\n",
            "import {{ reactive }} from 'vue';\r\n",
            "const state = reactive({{ couponVisible: false, couponCode: 'FIRST20' }});\r\n",
            "function applyCoupon() {{\r\n",
            "  // 格式化脚本注释\r\n",
            "  return state.couponCode;\r\n",
            "}}\r\n",
            "</script>\r\n",
        ),
        prefix = prefix
    );
    write_and_index_vue(&repo, &mut fresh_store, vue_rel, &reformatted_src);

    let rebound = rebind_anchors_by_fingerprint(&mut fresh_store, vue_rel).expect("rebind");
    assert_eq!(
        rebound, 2,
        "Both v1 and v2 coupon anchors must verify/rebind as BOUND"
    );

    let shifted_entries =
        list_requirements(&fresh_store, Some(vue_rel)).expect("list after +42 shift");
    let shifted_anchor = &shifted_entries[1].anchors[0];
    assert_eq!(shifted_anchor.bind_state, AnchorBindState::Bound);
    let new_modal_line = shifted_anchor.start_line.expect("shifted modal start_line");
    assert!(
        new_modal_line >= orig_modal_line + 40,
        "Expected modal#coupon line shift >= +40 ({} -> {})",
        orig_modal_line,
        new_modal_line
    );

    // 4. `export_client_timeline_markdown` outputs clean timestamped `v1 (SUPERSEDED) -> v2 (ACTIVE)` receipt
    let md = export_client_timeline_markdown(&fresh_store, Some(vue_rel)).expect("export markdown");
    assert!(
        md.contains("v1 (SUPERSEDED) -> v2 (ACTIVE)"),
        "Markdown receipt must contain evolution chain 'v1 (SUPERSEDED) -> v2 (ACTIVE)', got:\n{md}"
    );
    assert!(md.contains("REQ-ORDER-11@v1"));
    assert!(md.contains("REQ-ORDER-11@v2"));
    assert!(md.contains("双十二大促业务规则升级"));
    assert!(md.contains(&format!("[L{new_modal_line}-L")));
    assert!(
        md.contains("Z`") || md.contains("Z"),
        "Expected UTC ISO-8601 Z timestamp in:\n{md}"
    );
    assert!(!entries[1].commit_sha.is_empty() && md.contains(&entries[1].commit_sha));
}

#[test]
fn test_fresh_git_clone_reconnects_repo_id_and_non_git_subfolder_stays_isolated() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let ws = tempfile::tempdir().expect("workspace tempdir");
    let origin_repo = ws.path().join("origin-shop");
    init_git_repo(&origin_repo);

    // Before first commit (unborn HEAD), fallback uses 24-hex canonical path hash
    let (unborn_id, _) = resolve_external_ledger_path(&origin_repo).expect("unborn repo_id");
    assert_eq!(unborn_id.len(), 24);

    // Non-git subfolder inside origin_repo MUST NOT leak parent git repo_id if tested as standalone root
    fs::write(origin_repo.join("README.md"), "# Shop\n").expect("write readme");
    run_git(&origin_repo, &["add", "."]);
    run_git(
        &origin_repo,
        &["commit", "-m", "chore: initial root commit"],
    );

    let (origin_id, origin_ledger) =
        resolve_external_ledger_path(&origin_repo).expect("origin repo_id");
    assert_ne!(
        origin_id, unborn_id,
        "Committed repo must switch to root commit SHA"
    );

    let plain_sub = origin_repo.join("plain-non-git-dir");
    fs::create_dir_all(&plain_sub).expect("create plain subdir");
    let (plain_id, _) = resolve_external_ledger_path(&plain_sub).expect("plain subdir id");
    assert_ne!(
        plain_id, origin_id,
        "Non-git directory without .git must not traverse upward to parent .git"
    );

    let mut origin_store = Store::open(&origin_repo).expect("open origin store");
    add_requirement_event(
        &origin_repo,
        &mut origin_store,
        &ReqAddInput {
            req_id: "REQ-CLONE-01".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "跨机器克隆重连验证".into(),
            rule_summary: "删除本地工作区重新 git clone 后必须自动找回同一时间线账本".into(),
            change_reason: "初始化".into(),
            anchor_targets: vec![("README.md".into(), "*".into())],
        },
    )
    .expect("add req in origin");

    // Add a second commit in origin, then `git clone` to a brand-new directory
    fs::write(origin_repo.join("README.md"), "# Shop v2\n").expect("update readme");
    run_git(&origin_repo, &["add", "."]);
    run_git(&origin_repo, &["commit", "-m", "docs: second commit"]);

    let cloned_repo = ws.path().join("cloned-shop");
    let clone_out = Command::new("git")
        .args(["clone", "--quiet"])
        .arg(&origin_repo)
        .arg(&cloned_repo)
        .output()
        .expect("git clone");
    assert!(clone_out.status.success(), "git clone failed");

    let (cloned_id, cloned_ledger) =
        resolve_external_ledger_path(&cloned_repo).expect("cloned repo_id");
    assert_eq!(
        cloned_id, origin_id,
        "Cloned repo must derive identical <repo_id>"
    );
    assert_eq!(cloned_ledger, origin_ledger);

    let mut cloned_store = Store::open(&cloned_repo).expect("open cloned store");
    sync_external_timeline_to_store(&cloned_repo, &mut cloned_store).expect("sync cloned store");
    let cloned_reqs = list_requirements(&cloned_store, None).expect("list cloned reqs");
    assert_eq!(cloned_reqs.len(), 1);
    assert_eq!(cloned_reqs[0].req_id, "REQ-CLONE-01");
    assert_eq!(cloned_reqs[0].status, ReqStatus::Active);
}

#[test]
fn test_gumtree_rebind_region_rename_intentional_edit_and_deleted_needs_review() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let repo_tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = repo_tmp.path();
    let file = "src/views/PayModal.vue";
    fs::create_dir_all(repo.join("src/views")).expect("mkdir");
    fs::write(repo.join(file), "<template><div/></template>\n").expect("write stub");

    let mut store = Store::open_in_memory().expect("store");
    let make_region = |rid: &str, kind: RegionKind, sl: usize, el: usize, fp: &str| PageRegionRow {
        region_id: rid.into(),
        file: file.into(),
        region_kind: kind,
        label: rid.into(),
        start_line: sl,
        end_line: el,
        platform_tag: "*".into(),
        reads_vars_json: "[]".into(),
        writes_vars_json: "[]".into(),
        calls_nodes_json: "[]".into(),
        meta_json: "{}".into(),
        ast_fingerprint: fp.into(),
    };

    let digest = FileDigest::compute(&repo.join(file)).expect("digest");
    store
        .sync_incremental(
            &[(
                file.into(),
                digest.clone(),
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        make_region(
                            "src/views/PayModal.vue::#skeleton",
                            RegionKind::PageSkeleton,
                            1,
                            30,
                            "00000000000000000000000000000001",
                        ),
                        make_region(
                            "src/views/PayModal.vue::modal#coupon_old",
                            RegionKind::UiModal,
                            5,
                            15,
                            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                        ),
                        make_region(
                            "src/views/PayModal.vue::handler#payNow",
                            RegionKind::HandlerFn,
                            18,
                            28,
                            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync initial regions");

    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-PAY-07".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "支付风控二次确认".into(),
            rule_summary: "实付超过5000元必须弹出短信验证码弹窗".into(),
            change_reason: "风控合规".into(),
            anchor_targets: vec![(file.into(), "modal#coupon_old".into())],
        },
    )
    .expect("add REQ-PAY-07");

    // Also bind `handler#payNow` via `bind_requirement_anchor`
    let bound_id =
        bind_requirement_anchor(repo, &mut store, "REQ-PAY-07", None, file, "handler#payNow")
            .expect("bind second anchor");
    assert!(!bound_id.is_empty());

    // Step A: Region renamed (`modal#coupon_old` -> `modal#coupon_renamed`) with SAME `ast_fingerprint`,
    // AND `handler#payNow` intentionally edited (SAME `region_id`, NEW `ast_fingerprint`)!
    store
        .sync_incremental(
            &[(
                file.into(),
                digest.clone(),
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        make_region(
                            "src/views/PayModal.vue::#skeleton",
                            RegionKind::PageSkeleton,
                            1,
                            60,
                            "00000000000000000000000000000002",
                        ),
                        make_region(
                            "src/views/PayModal.vue::modal#coupon_renamed",
                            RegionKind::UiModal,
                            45,
                            55,
                            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                        ),
                        make_region(
                            "src/views/PayModal.vue::handler#payNow",
                            RegionKind::HandlerFn,
                            56,
                            60,
                            "cccccccccccccccccccccccccccccccc",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync renamed + edited regions");

    let count = rebind_anchors_by_fingerprint(&mut store, file).expect("rebind step A");
    assert_eq!(count, 2);
    let list_a = list_requirements(&store, Some(file)).expect("list step A");
    assert_eq!(list_a[0].anchors.len(), 2);
    assert!(list_a[0].anchors.iter().any(|a| {
        a.target_id == "src/views/PayModal.vue::modal#coupon_renamed"
            && a.bind_state == AnchorBindState::Bound
            && a.start_line == Some(45)
    }));
    assert!(list_a[0].anchors.iter().any(|a| {
        a.target_id == "src/views/PayModal.vue::handler#payNow"
            && a.ast_fingerprint == "cccccccccccccccccccccccccccccccc"
            && a.bind_state == AnchorBindState::Bound
    }));

    // Step B: Delete `modal#coupon_renamed` completely while `#skeleton` and `handler#payNow` remain
    store
        .sync_incremental(
            &[(
                file.into(),
                digest,
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        make_region(
                            "src/views/PayModal.vue::#skeleton",
                            RegionKind::PageSkeleton,
                            1,
                            30,
                            "00000000000000000000000000000003",
                        ),
                        make_region(
                            "src/views/PayModal.vue::handler#payNow",
                            RegionKind::HandlerFn,
                            10,
                            20,
                            "cccccccccccccccccccccccccccccccc",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync deleted modal");

    let count_b = rebind_anchors_by_fingerprint(&mut store, file).expect("rebind step B");
    assert_eq!(
        count_b, 1,
        "Only surviving handler#payNow should count as BOUND"
    );
    let list_b = list_requirements(&store, Some(file)).expect("list step B");
    let deleted_anc = list_b[0]
        .anchors
        .iter()
        .find(|a| a.target_id.contains("coupon_renamed"))
        .expect("deleted modal anchor");
    assert_eq!(deleted_anc.bind_state, AnchorBindState::NeedsReview);

    let md =
        export_client_timeline_markdown(&store, Some(file)).expect("markdown with NEEDS_REVIEW");
    assert!(md.contains("NEEDS_REVIEW"));
}

#[test]
fn test_git_region_history_on_demand_and_root_only_security_guards() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let outer = tempfile::tempdir().expect("outer tempdir");
    let outside_secret = outer.path().join("OutsideSecret.vue");
    fs::write(&outside_secret, "<template><div/></template>\n").expect("write outside");

    let repo = outer.path().join("secure-repo");
    init_git_repo(&repo);
    let rel = "src/OrderCalc.ts";
    fs::create_dir_all(repo.join("src")).expect("mkdir src");

    for (ver, msg) in [
        ("v1", "feat: 初始化订单实付金额计算"),
        ("v2", "fix: 修复满减券分摊精度舍入"),
        ("v3", "refactor: 支持跨境税费重算"),
    ] {
        fs::write(
            repo.join(rel),
            format!("export function calcOrder() {{\n  return '{ver}';\n}}\n"),
        )
        .expect("write ts");
        run_git(&repo, &["add", "."]);
        run_git(&repo, &["commit", "-m", msg]);
    }

    // Bounded max_count = 2 returns only latest 2 commits touching lines 1..=3
    let hist = query_git_region_history_on_demand(&repo, rel, 1, 3, 2).expect("git log -L");
    assert_eq!(
        hist.len(),
        2,
        "Expected 2 bounded history lines, got {:?}",
        hist
    );
    assert!(hist[0].contains("支持跨境税费重算"));
    assert!(hist[1].contains("修复满减券分摊精度舍入"));

    // Clamping max_count = 0 -> 1
    let hist_one = query_git_region_history_on_demand(&repo, rel, 1, 3, 0).expect("clamp 0->1");
    assert_eq!(hist_one.len(), 1);

    // Invalid line bounds rejected
    assert!(query_git_region_history_on_demand(&repo, rel, 0, 3, 5).is_err());
    assert!(query_git_region_history_on_demand(&repo, rel, 4, 2, 5).is_err());

    // Root-only & option-injection guards across all entrypoints
    let mut store = Store::open_in_memory().expect("store");
    let outside_abs_str = outside_secret.to_string_lossy().into_owned();
    for bad_path in [
        "../OutsideSecret.vue",
        outside_abs_str.as_str(),
        "-L",
        "--help",
        "./-evil.ts",
    ] {
        assert!(
            query_git_region_history_on_demand(&repo, bad_path, 1, 1, 5).is_err(),
            "query_git_region_history_on_demand must reject '{bad_path}'"
        );
        assert!(
            add_requirement_event(
                &repo,
                &mut store,
                &ReqAddInput {
                    req_id: "REQ-SEC-01".into(),
                    status: ReqStatus::Active,
                    supersedes_version: None,
                    title: "Security probe".into(),
                    rule_summary: "Must reject bad paths".into(),
                    change_reason: String::new(),
                    anchor_targets: vec![(bad_path.into(), "*".into())],
                }
            )
            .is_err(),
            "add_requirement_event must reject '{bad_path}'"
        );
        assert!(
            bind_requirement_anchor(&repo, &mut store, "REQ-SEC-01", None, bad_path, "*").is_err(),
            "bind_requirement_anchor must reject '{bad_path}'"
        );
    }

    // Non-UTF-8 commit message must decode cleanly via lossy UTF-8 without panicking
    fs::write(
        repo.join(rel),
        "export function calcOrder() {\n  return 'v4';\n}\n",
    )
    .expect("write v4");
    run_git(&repo, &["add", "."]);
    let raw_msg_file = outer.path().join("non_utf8_msg.bin");
    fs::write(&raw_msg_file, b"fix: legacy GBK \xb6\xa9\xb5\xa5 bytes\n").expect("write raw msg");
    let raw_commit = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["commit", "-F"])
        .arg(&raw_msg_file)
        .output()
        .expect("commit raw msg");
    assert!(raw_commit.status.success());

    let lossy_hist =
        query_git_region_history_on_demand(&repo, rel, 1, 3, 2).expect("lossy non-UTF-8 history");
    assert_eq!(lossy_hist.len(), 2);
    assert!(lossy_hist[0].contains("legacy GBK"));

    // PLANNED -> file indexed -> rebind + RETIRED + filter_file isolation in Markdown export
    add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-PLAN-01".into(),
            status: ReqStatus::Planned,
            supersedes_version: None,
            title: "规划中税率阶梯规则".into(),
            rule_summary: "下季度启用阶梯跨境综合税率".into(),
            change_reason: "二期规划".into(),
            anchor_targets: vec![("src/FutureTax.vue".into(), "modal#tax".into())],
        },
    )
    .expect("add PLANNED req before file exists");
    add_requirement_event(
        &repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-RET-99".into(),
            status: ReqStatus::Retired,
            supersedes_version: None,
            title: "已退役旧版运费险补贴".into(),
            rule_summary: "旧版固定2元运费险补贴已停用".into(),
            change_reason: "活动结束".into(),
            anchor_targets: vec![(rel.into(), "*".into())],
        },
    )
    .expect("add RETIRED req");

    let all_md = export_client_timeline_markdown(&store, None).expect("export all markdown");
    assert!(all_md.contains("REQ-PLAN-01@v1 [PLANNED]"));
    assert!(all_md.contains("REQ-RET-99@v1 [RETIRED]"));

    let filtered_md =
        export_client_timeline_markdown(&store, Some("src/FutureTax.vue")).expect("filtered md");
    assert!(filtered_md.contains("REQ-PLAN-01"));
    assert!(!filtered_md.contains("REQ-RET-99"));
}

#[test]
fn test_fix_r1_deleted_node_anchor_in_rs_ts_and_emptied_sfc_transitions_to_needs_review() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let repo_tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = repo_tmp.path();
    let rs_rel = "src-tauri/src/commands.rs";
    let vue_rel = "src/views/Emptyable.vue";
    fs::create_dir_all(repo.join("src-tauri/src")).expect("mkdir rs");
    fs::create_dir_all(repo.join("src/views")).expect("mkdir vue");
    fs::write(
        repo.join(rs_rel),
        "#[tauri::command]\npub fn submit_order() {}\n",
    )
    .expect("write rs");
    fs::write(repo.join(vue_rel), "<template><div/></template>\n").expect("write vue");

    let mut store = Store::open_in_memory().expect("store");
    let rs_digest = FileDigest::compute(&repo.join(rs_rel)).expect("rs digest");
    let vue_digest = FileDigest::compute(&repo.join(vue_rel)).expect("vue digest");

    store
        .sync_incremental(
            &[
                (
                    rs_rel.into(),
                    rs_digest.clone(),
                    ExtractedUnit {
                        nodes: vec![
                            NodeRow {
                                node_id: format!("file:{rs_rel}"),
                                file: rs_rel.into(),
                                kind: NodeKind::File,
                                role: NodeRole::Controller,
                                name: "commands.rs".into(),
                                start_line: 1,
                                end_line: 2,
                                platform_tag: "*".into(),
                                provenance: Provenance::Syn,
                                confidence: Confidence::Exact,
                                meta_json: "{}".into(),
                            },
                            NodeRow {
                                node_id: "tauri_cmd:submit_order".into(),
                                file: rs_rel.into(),
                                kind: NodeKind::TauriCmd,
                                role: NodeRole::Controller,
                                name: "submit_order".into(),
                                start_line: 1,
                                end_line: 2,
                                platform_tag: "*".into(),
                                provenance: Provenance::Syn,
                                confidence: Confidence::Exact,
                                meta_json: "{}".into(),
                            },
                        ],
                        edges: vec![],
                        regions: vec![],
                    },
                ),
                (
                    vue_rel.into(),
                    vue_digest.clone(),
                    ExtractedUnit {
                        nodes: vec![],
                        edges: vec![],
                        regions: vec![PageRegionRow {
                            region_id: "src/views/Emptyable.vue::modal#promo".into(),
                            file: vue_rel.into(),
                            region_kind: RegionKind::UiModal,
                            label: "modal#promo".into(),
                            start_line: 1,
                            end_line: 1,
                            platform_tag: "*".into(),
                            reads_vars_json: "[]".into(),
                            writes_vars_json: "[]".into(),
                            calls_nodes_json: "[]".into(),
                            meta_json: "{}".into(),
                            ast_fingerprint: "1234567890abcdef1234567890abcdef".into(),
                        }],
                    },
                ),
            ],
            &[],
        )
        .expect("sync initial rs + vue");

    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-RS-CMD-01".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "下单命令幂等校验".into(),
            rule_summary: "submit_order 必须校验幂等令牌".into(),
            change_reason: "防重放".into(),
            anchor_targets: vec![(rs_rel.into(), "tauri_cmd:submit_order".into())],
        },
    )
    .expect("add rs req");

    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-EMPTY-VUE-01".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "促销弹窗规则".into(),
            rule_summary: "促销弹窗必须展示活动截止时间".into(),
            change_reason: "合规".into(),
            anchor_targets: vec![(vue_rel.into(), "modal#promo".into())],
        },
    )
    .expect("add vue req");

    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-UNINDEXED-PLAN".into(),
            status: ReqStatus::Planned,
            supersedes_version: None,
            title: "尚未创建的未来页面".into(),
            rule_summary: "未索引文件锚点不得误判为 NEEDS_REVIEW".into(),
            change_reason: "二期".into(),
            anchor_targets: vec![("src/views/NotCreatedYet.vue".into(), "modal#future".into())],
        },
    )
    .expect("add planned unindexed req");

    // Delete `tauri_cmd:submit_order` from `.rs` (leaving file empty/digest-only) and empty all regions in `.vue`
    store
        .sync_incremental(
            &[
                (rs_rel.into(), rs_digest, ExtractedUnit::default()),
                (vue_rel.into(), vue_digest, ExtractedUnit::default()),
            ],
            &[],
        )
        .expect("sync emptied rs + vue");

    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, rs_rel).expect("rebind rs"),
        0
    );
    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, vue_rel).expect("rebind vue"),
        0
    );
    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, "src/views/NotCreatedYet.vue")
            .expect("rebind unindexed"),
        0
    );

    let rs_reqs = list_requirements(&store, Some(rs_rel)).expect("list rs");
    assert_eq!(
        rs_reqs[0].anchors[0].bind_state,
        AnchorBindState::NeedsReview,
        "Deleted node anchor in indexed .rs file must transition to NEEDS_REVIEW"
    );

    let vue_reqs = list_requirements(&store, Some(vue_rel)).expect("list vue");
    assert_eq!(
        vue_reqs[0].anchors[0].bind_state,
        AnchorBindState::NeedsReview,
        "Deleted region anchor in emptied SFC file must transition to NEEDS_REVIEW"
    );

    let plan_reqs =
        list_requirements(&store, Some("src/views/NotCreatedYet.vue")).expect("list unindexed");
    assert_eq!(
        plan_reqs[0].anchors[0].bind_state,
        AnchorBindState::Bound,
        "Unindexed PLANNED file anchor must remain BOUND"
    );
}

#[test]
fn test_fix_r1_sync_preserves_rebound_anchor_after_rename_plus_inplace_edit_until_newer_bind() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let repo_tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = repo_tmp.path();
    let file = "src/views/CouponSheet.vue";
    let other_file = "src/views/OtherPage.vue";
    fs::create_dir_all(repo.join("src/views")).expect("mkdir");
    fs::write(repo.join(file), "<template><div/></template>\n").expect("write file");
    fs::write(repo.join(other_file), "<template><div/></template>\n").expect("write other");

    let mut store = Store::open_in_memory().expect("store");
    let digest = FileDigest::compute(&repo.join(file)).expect("digest");
    let mk_reg = |rid: &str, fp: &str| PageRegionRow {
        region_id: rid.into(),
        file: file.into(),
        region_kind: RegionKind::UiModal,
        label: rid.into(),
        start_line: 5,
        end_line: 15,
        platform_tag: "*".into(),
        reads_vars_json: "[]".into(),
        writes_vars_json: "[]".into(),
        calls_nodes_json: "[]".into(),
        meta_json: "{}".into(),
        ast_fingerprint: fp.into(),
    };

    // Initial index: `modal#coupon_old` with fp `aaaa...`
    store
        .sync_incremental(
            &[(
                file.into(),
                digest.clone(),
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![mk_reg(
                        "src/views/CouponSheet.vue::modal#coupon_old",
                        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                    )],
                },
            )],
            &[],
        )
        .expect("sync v1");

    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-RENAME-EDIT-01".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "优惠券抽屉重命名再编辑".into(),
            rule_summary: "重命名并原地修改后再次 sync 绝不能退化为 NEEDS_REVIEW".into(),
            change_reason: "初始化".into(),
            anchor_targets: vec![(file.into(), "modal#coupon_old".into())],
        },
    )
    .expect("add req");

    // Step 1: Rename `modal#coupon_old` -> `modal#coupon_renamed` (same fp `aaaa...`)
    store
        .sync_incremental(
            &[(
                file.into(),
                digest.clone(),
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![mk_reg(
                        "src/views/CouponSheet.vue::modal#coupon_renamed",
                        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                    )],
                },
            )],
            &[],
        )
        .expect("sync rename");
    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, file).expect("rebind rename"),
        1
    );

    // Step 2: Edit `modal#coupon_renamed` in place (`aaaa...` -> `dddd...`)
    store
        .sync_incremental(
            &[(
                file.into(),
                digest,
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![mk_reg(
                        "src/views/CouponSheet.vue::modal#coupon_renamed",
                        "dddddddddddddddddddddddddddddddd",
                    )],
                },
            )],
            &[],
        )
        .expect("sync inplace edit");
    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, file).expect("rebind edit"),
        1
    );

    // Step 3: Trigger `sync_external_timeline_to_store` AND another `add_requirement_event`
    sync_external_timeline_to_store(repo, &mut store).expect("sync after rename+edit");
    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-OTHER-02".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "其他页面需求".into(),
            rule_summary: "触发账本同步不得破坏已重绑锚点".into(),
            change_reason: "新增需求".into(),
            anchor_targets: vec![(other_file.into(), "*".into())],
        },
    )
    .expect("add unrelated req");

    let reqs = list_requirements(&store, Some(file)).expect("list after sync");
    assert_eq!(reqs.len(), 1);
    assert_eq!(
        reqs[0].anchors[0].target_id,
        "src/views/CouponSheet.vue::modal#coupon_renamed"
    );
    assert_eq!(
        reqs[0].anchors[0].ast_fingerprint,
        "dddddddddddddddddddddddddddddddd"
    );
    assert_eq!(
        reqs[0].anchors[0].bind_state,
        AnchorBindState::Bound,
        "Rebound + in-place edited anchor must remain BOUND across sync_external_timeline_to_store"
    );

    // Step 4: Explicit newer `BindAnchor` event on the SAME `anchor_id` supersedes the older SQLite snapshot
    let digest2 = FileDigest::compute(&repo.join(file)).expect("digest2");
    store
        .sync_incremental(
            &[(
                file.into(),
                digest2,
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        mk_reg(
                            "src/views/CouponSheet.vue::modal#coupon_old",
                            "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
                        ),
                        mk_reg(
                            "src/views/CouponSheet.vue::modal#coupon_renamed",
                            "dddddddddddddddddddddddddddddddd",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync restored coupon_old");
    bind_requirement_anchor(
        repo,
        &mut store,
        "REQ-RENAME-EDIT-01",
        Some(1),
        file,
        "modal#coupon_old",
    )
    .expect("explicit newer bind_requirement_anchor");

    let reqs_rebound = list_requirements(&store, Some(file)).expect("list after explicit bind");
    assert_eq!(
        reqs_rebound[0].anchors[0].target_id, "src/views/CouponSheet.vue::modal#coupon_old",
        "Newer BindAnchor event must supersede older SQLite snapshot"
    );
    assert_eq!(
        reqs_rebound[0].anchors[0].ast_fingerprint,
        "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    );
}

#[test]
fn test_fix_r1_sibling_ast_fingerprint_collision_never_hijacks_inplace_edited_region() {
    let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let ledger_tmp = tempfile::tempdir().expect("ledger tempdir");
    let _env = LedgerEnvGuard::set(ledger_tmp.path());

    let repo_tmp = tempfile::tempdir().expect("repo tempdir");
    let repo = repo_tmp.path();
    let file = "src/views/DualModal.vue";
    fs::create_dir_all(repo.join("src/views")).expect("mkdir");
    fs::write(repo.join(file), "<template><div/></template>\n").expect("write");

    let mut store = Store::open_in_memory().expect("store");
    let digest = FileDigest::compute(&repo.join(file)).expect("digest");
    let mk_fn = |rid: &str, sl: usize, fp: &str| PageRegionRow {
        region_id: rid.into(),
        file: file.into(),
        region_kind: RegionKind::HandlerFn,
        label: rid.into(),
        start_line: sl,
        end_line: sl + 3,
        platform_tag: "*".into(),
        reads_vars_json: "[]".into(),
        writes_vars_json: "[]".into(),
        calls_nodes_json: "[]".into(),
        meta_json: "{}".into(),
        ast_fingerprint: fp.into(),
    };

    // Two sibling close handlers initially share identical boilerplate AST Merkle hash `1111...`
    store
        .sync_incremental(
            &[(
                file.into(),
                digest.clone(),
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        mk_fn(
                            "src/views/DualModal.vue::handler#closeOrderModal",
                            10,
                            "11111111111111111111111111111111",
                        ),
                        mk_fn(
                            "src/views/DualModal.vue::handler#closeRefundModal",
                            20,
                            "11111111111111111111111111111111",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync initial siblings");

    add_requirement_event(
        repo,
        &mut store,
        &ReqAddInput {
            req_id: "REQ-CLOSE-ORDER".into(),
            status: ReqStatus::Active,
            supersedes_version: None,
            title: "关闭订单弹窗前保存草稿".into(),
            rule_summary: "closeOrderModal 关闭前必须落盘订单草稿".into(),
            change_reason: "体验优化".into(),
            anchor_targets: vec![(file.into(), "handler#closeOrderModal".into())],
        },
    )
    .expect("add req");

    // Edit `handler#closeOrderModal` in place (`1111...` -> `2222...`), leaving `handler#closeRefundModal` at `1111...`
    store
        .sync_incremental(
            &[(
                file.into(),
                digest.clone(),
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        mk_fn(
                            "src/views/DualModal.vue::handler#closeOrderModal",
                            10,
                            "22222222222222222222222222222222",
                        ),
                        mk_fn(
                            "src/views/DualModal.vue::handler#closeRefundModal",
                            20,
                            "11111111111111111111111111111111",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync edited closeOrderModal");

    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, file).expect("rebind"),
        1
    );
    let after_edit = list_requirements(&store, Some(file)).expect("list after edit");
    assert_eq!(
        after_edit[0].anchors[0].target_id,
        "src/views/DualModal.vue::handler#closeOrderModal",
        "In-place edited region must NEVER be hijacked by untouched sibling sharing old ast_fingerprint"
    );
    assert_eq!(
        after_edit[0].anchors[0].ast_fingerprint,
        "22222222222222222222222222222222"
    );
    assert_eq!(after_edit[0].anchors[0].bind_state, AnchorBindState::Bound);

    // Ambiguous rename collision: `closeOrderModal` removed, while TWO siblings both share `2222...` -> NEEDS_REVIEW
    store
        .sync_incremental(
            &[(
                file.into(),
                digest,
                ExtractedUnit {
                    nodes: vec![],
                    edges: vec![],
                    regions: vec![
                        mk_fn(
                            "src/views/DualModal.vue::handler#dupCandidateA",
                            10,
                            "22222222222222222222222222222222",
                        ),
                        mk_fn(
                            "src/views/DualModal.vue::handler#dupCandidateB",
                            20,
                            "22222222222222222222222222222222",
                        ),
                    ],
                },
            )],
            &[],
        )
        .expect("sync ambiguous candidates");

    assert_eq!(
        rebind_anchors_by_fingerprint(&mut store, file).expect("rebind ambiguous"),
        0
    );
    let after_ambig = list_requirements(&store, Some(file)).expect("list after ambiguous");
    assert_eq!(
        after_ambig[0].anchors[0].bind_state,
        AnchorBindState::NeedsReview,
        "Ambiguous multi-region fingerprint match must transition to NEEDS_REVIEW rather than guessing"
    );
}
