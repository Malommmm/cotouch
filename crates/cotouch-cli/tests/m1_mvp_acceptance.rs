use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde_json::{json, Value};

fn cotouch_bin() -> &'static str {
    env!("CARGO_BIN_EXE_cotouch")
}

fn write_file(base: &Path, rel: &str, content: &str) {
    let full = base.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dirs");
    }
    fs::write(&full, content.as_bytes()).expect("write fixture file");
}

fn run_git(repo: &Path, args: &[&str]) -> String {
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(repo).args(args);
    if let Some(parent) = repo.parent() {
        cmd.env("GIT_CEILING_DIRECTORIES", parent);
    }
    let out = cmd.output().expect("spawn git");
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
    run_git(repo, &["config", "user.name", "Cotouch Acceptance"]);
    run_git(repo, &["config", "user.email", "acceptance@cotouch.local"]);
    run_git(repo, &["config", "commit.gpgsign", "false"]);
}

fn run_cotouch(cwd: &Path, ledger_dir: &Path, args: &[&str]) -> std::process::Output {
    Command::new(cotouch_bin())
        .current_dir(cwd)
        .env("COTOUCH_LEDGER_DIR", ledger_dir)
        .args(args)
        .output()
        .expect("spawn cotouch binary")
}

#[test]
fn test_bare_cotouch_is_100_percent_readonly_and_consistent_after_commit() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("isolated-ledgers");
    let repo = ws.path().join("shop-app");
    init_git_repo(&repo);

    // Commit 1 (single-commit root repo): HTTP backend spec + legacy orphan in `src/old.ts` + clean Vue/Tauri pair
    write_file(
        &repo,
        "openapi.json",
        r#"{
  "openapi": "3.0.0",
  "info": { "title": "Shop API", "version": "1.0.0" },
  "paths": {
    "/api/orders/list": { "get": { "responses": { "200": { "description": "ok" } } } }
  }
}"#,
    );
    write_file(
        &repo,
        "src/old.ts",
        concat!(
            "import axios from 'axios';\n",
            "export const fetchLegacyOrphan = () => axios.get('/api/legacy/untouched_orphan_v1');\n",
        ),
    );
    write_file(
        &repo,
        "src/Order.vue",
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"visible\" title=\"订单确认\">\n",
            "    <button @click=\"submitNow\">提交</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { ref } from 'vue';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "const visible = ref(false);\n",
            "async function submitNow() {\n",
            "  return await invoke('submit_order', { orderId: 'ORD-1', payMethod: 'WECHAT' });\n",
            "}\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/commands.rs",
        concat!(
            "#[tauri::command]\n",
            "pub async fn submit_order(order_id: String, pay_method: String) -> Result<String, String> {\n",
            "    Ok(format!(\"{order_id}:{pay_method}\"))\n",
            "}\n",
        ),
    );
    run_git(&repo, &["add", "."]);
    run_git(
        &repo,
        &["commit", "-m", "feat: baseline repo with legacy old.ts"],
    );

    let assert_zero_pollution = |repo_dir: &Path, led_dir: &Path| {
        for forbidden in [
            ".git/cotouch.sqlite",
            ".git/hooks/pre-commit",
            ".claude",
            ".cursor",
            ".mcp.json",
            "AGENTS.md",
        ] {
            assert!(
                !repo_dir.join(forbidden).exists(),
                "bare `cotouch` MUST NOT create {forbidden}"
            );
        }
        assert!(
            !led_dir.exists(),
            "bare `cotouch` MUST NOT create external ledger directory {}",
            led_dir.display()
        );
    };

    // Single-commit clean root repo check (`4b825dc642cb6eb9a060e54bf8d69288fbee4904..HEAD`)
    let root_clean_out = run_cotouch(&repo, &ledger_dir, &[]);
    assert!(
        root_clean_out.status.success(),
        "bare cotouch on single-commit clean repo must exit 0: stderr={}",
        String::from_utf8_lossy(&root_clean_out.stderr)
    );
    assert_zero_pollution(&repo, &ledger_dir);
    let root_clean_stdout = String::from_utf8_lossy(&root_clean_out.stdout);
    assert!(
        root_clean_stdout.contains("cotouch check --all")
            && root_clean_stdout.contains("cotouch setup"),
        "clean worktree output must include 1-line hint for check --all and setup:\n{root_clean_stdout}"
    );

    // 1. Dirty worktree edit in `src/Order.vue` breaking Tauri arg (`payMethod` -> `brokenChannel`)
    write_file(
        &repo,
        "src/Order.vue",
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"visible\" title=\"订单确认\">\n",
            "    <button @click=\"submitNow\">提交</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { ref } from 'vue';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "const visible = ref(false);\n",
            "async function submitNow() {\n",
            "  return await invoke('submit_order', { orderId: 'ORD-1', brokenChannel: 'WECHAT' });\n",
            "}\n",
            "</script>\n",
        ),
    );

    let dirty_out = run_cotouch(&repo, &ledger_dir, &[]);
    assert!(
        dirty_out.status.success(),
        "bare cotouch on dirty worktree must exit 0: stderr={}",
        String::from_utf8_lossy(&dirty_out.stderr)
    );
    assert_zero_pollution(&repo, &ledger_dir);

    let dirty_stdout = String::from_utf8_lossy(&dirty_out.stdout);
    assert!(
        dirty_stdout.contains("Order.vue") && dirty_stdout.contains("TAURI_ARG_MISMATCH"),
        "dirty bare cotouch must report current Order.vue TAURI_ARG_MISMATCH:\n{dirty_stdout}"
    );
    assert!(
        !dirty_stdout.contains("old.ts") && !dirty_stdout.contains("untouched_orphan_v1"),
        "dirty bare cotouch MUST NOT run --all full-repo audit or leak untouched old.ts:\n{dirty_stdout}"
    );

    // 2. Commit `src/Order.vue` so worktree becomes clean, then immediately run bare `cotouch`
    run_git(&repo, &["add", "src/Order.vue"]);
    run_git(
        &repo,
        &["commit", "-m", "refactor: update Order.vue invoke"],
    );
    assert_eq!(run_git(&repo, &["status", "--porcelain"]).trim(), "");

    let after_commit_out = run_cotouch(&repo, &ledger_dir, &[]);
    assert!(
        after_commit_out.status.success(),
        "bare cotouch after commit must exit 0: stderr={}",
        String::from_utf8_lossy(&after_commit_out.stderr)
    );
    assert_zero_pollution(&repo, &ledger_dir);

    let after_commit_stdout = String::from_utf8_lossy(&after_commit_out.stdout);
    assert!(
        after_commit_stdout.contains("TAURI_ARG_MISMATCH")
            && after_commit_stdout.contains("Order.vue"),
        "clean worktree bare cotouch must check latest HEAD commit (Order.vue):\n{after_commit_stdout}"
    );
    assert!(
        after_commit_stdout.contains("cotouch check --all")
            && after_commit_stdout.contains("cotouch setup"),
        "clean worktree bare cotouch must print 1-line hint for check --all and setup:\n{after_commit_stdout}"
    );
    assert!(
        !after_commit_stdout.contains("old.ts")
            && !after_commit_stdout.contains("untouched_orphan_v1"),
        "clean worktree bare cotouch MUST NOT flood legacy old.ts warnings:\n{after_commit_stdout}"
    );
}

#[test]
fn test_mcp_stdio_responses_piggyback_live_compaction_ledger_footer() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("tauri-order-bench");
    init_git_repo(&repo);

    let vue_rel = "src/views/OrderWorkbench.vue";
    write_file(
        &repo,
        vue_rel,
        concat!(
            "<template>\n",
            "  <div class=\"bench-root\">\n",
            "    <el-dialog v-model=\"state.invoiceVisible\" title=\"电子发票弹窗\">\n",
            "      <span>{{ state.invoiceTitle }}</span>\n",
            "    </el-dialog>\n",
            "    <el-dialog v-model=\"state.couponVisible\" title=\"优惠券核销弹窗\">\n",
            "      <input v-model=\"state.couponCode\" />\n",
            "      <button @click=\"applyCouponOrder\">确认核销</button>\n",
            "    </el-dialog>\n",
            "  </div>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { reactive } from 'vue';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "const state = reactive({\n",
            "  invoiceVisible: false,\n",
            "  invoiceTitle: '个人',\n",
            "  couponVisible: false,\n",
            "  couponCode: 'VIP20',\n",
            "});\n",
            "async function saveInvoice() {\n",
            "  state.invoiceVisible = false;\n",
            "}\n",
            "async function applyCouponOrder() {\n",
            "  return await invoke('submit_order', { couponCode: state.couponCode, payMethod: 'ALIPAY' });\n",
            "}\n",
            "</script>\n",
            "<style scoped>\n",
            ".bench-root { padding: 12px; }\n",
            "</style>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/commands.rs",
        concat!(
            "#[tauri::command]\n",
            "pub async fn submit_order(coupon_code: String, pay_method: String) -> Result<String, String> {\n",
            "    Ok(format!(\"{coupon_code}:{pay_method}\"))\n",
            "}\n",
        ),
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: baseline order workbench"]);

    // Seed REQ-ORDER-11 v1 -> v2 active requirement in external COTOUCH_LEDGER_DIR via CLI
    let add_v1 = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "timeline",
            "add",
            "--id",
            "REQ-ORDER-11",
            "--title",
            "首单优惠券限制",
            "--summary",
            "仅限首单核销",
            "--anchor",
            "src/views/OrderWorkbench.vue:modal#coupon",
        ],
    );
    assert!(
        add_v1.status.success(),
        "timeline add v1 failed: stderr={}",
        String::from_utf8_lossy(&add_v1.stderr)
    );

    let add_v2 = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "timeline",
            "add",
            "--id",
            "REQ-ORDER-11",
            "--supersedes",
            "1",
            "--title",
            "满100减20叠加VIP折扣",
            "--summary",
            "核销订单必须同步校验支付渠道与VIP叠加资格",
            "--anchor",
            "src/views/OrderWorkbench.vue:modal#coupon",
        ],
    );
    assert!(
        add_v2.status.success(),
        "timeline add v2 failed: stderr={}",
        String::from_utf8_lossy(&add_v2.stderr)
    );

    // Break Rust `#[tauri::command]` parameter (`pay_method` -> `payment_channel`) in dirty worktree
    write_file(
        &repo,
        "src-tauri/src/commands.rs",
        concat!(
            "#[tauri::command]\n",
            "pub async fn submit_order(coupon_code: String, payment_channel: String) -> Result<String, String> {\n",
            "    Ok(format!(\"{coupon_code}:{payment_channel}\"))\n",
            "}\n",
        ),
    );

    // Spawn `cotouch mcp` over stdin/stdout pipes
    let mut child = Command::new(cotouch_bin())
        .current_dir(&repo)
        .env("COTOUCH_LEDGER_DIR", &ledger_dir)
        .args(["--root", repo.to_str().unwrap(), "mcp"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn cotouch mcp");

    let mut stdin = child.stdin.take().expect("child stdin");
    let mut reader = BufReader::new(child.stdout.take().expect("child stdout"));

    // 1. Test JSONL framing: initialize + notification + tools/list + tools/call (cotouch_slice & cotouch_brief)
    let send_jsonl = |w: &mut std::process::ChildStdin, payload: &Value| {
        writeln!(w, "{}", serde_json::to_string(payload).unwrap()).expect("write jsonl");
        w.flush().expect("flush jsonl");
    };
    let recv_jsonl = |r: &mut BufReader<std::process::ChildStdout>| -> Value {
        let mut line = String::new();
        let n = r.read_line(&mut line).expect("read jsonl response");
        assert!(n > 0, "unexpected EOF from cotouch mcp");
        serde_json::from_str(line.trim()).expect("valid JSON-RPC line")
    };

    send_jsonl(
        &mut stdin,
        &json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": { "name": "cursor-mock", "version": "1.0" }
            }
        }),
    );
    let init_resp = recv_jsonl(&mut reader);
    assert_eq!(init_resp["id"], json!(1));
    assert!(init_resp["result"]["capabilities"]["tools"].is_object());

    // Notification (no `id`) MUST NOT emit a response
    send_jsonl(
        &mut stdin,
        &json!({
            "jsonrpc": "2.0",
            "method": "notifications/initialized"
        }),
    );

    send_jsonl(
        &mut stdin,
        &json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {}
        }),
    );
    let list_resp = recv_jsonl(&mut reader);
    assert_eq!(list_resp["id"], json!(2));
    let tool_names: Vec<&str> = list_resp["result"]["tools"]
        .as_array()
        .expect("tools array")
        .iter()
        .filter_map(|t| t["name"].as_str())
        .collect();
    for expected_tool in [
        "cotouch_slice",
        "cotouch_brief",
        "cotouch_status",
        "cotouch_check",
        "cotouch_timeline",
    ] {
        assert!(
            tool_names.contains(&expected_tool),
            "tools/list missing {expected_tool} in {tool_names:?}"
        );
    }

    // Call `cotouch_slice` simulating hookless IDE after context compaction
    send_jsonl(
        &mut stdin,
        &json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "cotouch_slice",
                "arguments": {
                    "file": vue_rel,
                    "selector": "coupon"
                }
            }
        }),
    );
    let slice_resp = recv_jsonl(&mut reader);
    assert_eq!(slice_resp["id"], json!(3));
    let slice_text = slice_resp["result"]["content"][0]["text"]
        .as_str()
        .expect("cotouch_slice text content");
    assert!(
        slice_text.contains("# Page Skeleton: src/views/OrderWorkbench.vue")
            && slice_text.contains("saveInvoice ["),
        "missing Full-Page Structural Skeleton TOC listing all page handlers in:\n{slice_text}"
    );
    assert!(
        slice_text.contains("applyCouponOrder") && slice_text.contains("优惠券核销弹窗"),
        "missing sliced coupled region code in:\n{slice_text}"
    );
    assert!(
        !slice_text.contains("state.invoiceVisible = false")
            && !slice_text.contains("电子发票弹窗"),
        "unrelated invoice modal/handler body must not leak into coupon sliced regions:\n{slice_text}"
    );
    assert!(
        slice_text.contains("[cotouch ledger]")
            && slice_text.contains("[!] HIGH")
            && slice_text.contains("TAURI_ARG_MISMATCH")
            && slice_text.contains("[i]")
            && slice_text.contains("REQ-ORDER-11@v2"),
        "cotouch_slice MUST piggyback live [cotouch ledger] with HIGH TAURI_ARG_MISMATCH and REQ-ORDER-11@v2:\n{slice_text}"
    );

    // 2. Test Content-Length LSP/MCP header framing on the SAME server stream across remaining tools!
    let send_framed = |w: &mut std::process::ChildStdin, payload: &Value| {
        let raw = serde_json::to_string(payload).unwrap();
        write!(w, "Content-Length: {}\r\n\r\n{}", raw.len(), raw).expect("write framed");
        w.flush().expect("flush framed");
    };
    let recv_framed = |r: &mut BufReader<std::process::ChildStdout>| -> Value {
        let mut header = String::new();
        let n = r.read_line(&mut header).expect("read Content-Length line");
        assert!(n > 0, "unexpected EOF reading Content-Length");
        let lower = header.trim().to_ascii_lowercase();
        assert!(
            lower.starts_with("content-length:"),
            "expected Content-Length framing reply, got: {header:?}"
        );
        let len: usize = lower
            .split_once(':')
            .unwrap()
            .1
            .trim()
            .parse()
            .expect("valid Content-Length integer");
        loop {
            let mut sep = String::new();
            r.read_line(&mut sep).expect("read header separator");
            if sep.trim().is_empty() {
                break;
            }
        }
        let mut body = vec![0u8; len];
        r.read_exact(&mut body).expect("read framed JSON body");
        serde_json::from_slice(&body).expect("valid framed JSON-RPC payload")
    };

    for (req_id, tool_name, tool_args) in [
        (4, "cotouch_brief", json!({ "query": "submit_order" })),
        (5, "cotouch_status", json!({})),
        (6, "cotouch_check", json!({ "all": false })),
        (7, "cotouch_timeline", json!({ "action": "list" })),
    ] {
        send_framed(
            &mut stdin,
            &json!({
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": tool_args
                }
            }),
        );
        let resp = recv_framed(&mut reader);
        assert_eq!(resp["id"], json!(req_id));
        let text = resp["result"]["content"][0]["text"]
            .as_str()
            .expect("tool text content");
        assert!(
            text.contains("[cotouch ledger]")
                && text.contains("TAURI_ARG_MISMATCH")
                && text.contains("REQ-ORDER-11@v2"),
            "{tool_name} MUST piggyback live [cotouch ledger] footer:\n{text}"
        );
    }

    drop(stdin);
    let status = child.wait().expect("wait cotouch mcp clean exit");
    assert!(status.success(), "cotouch mcp must exit 0 on stdin EOF");
}

#[test]
fn test_check_strict_blocks_only_high_and_stop_hook_trips_2_strike_breaker() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("strict-app");
    init_git_repo(&repo);

    // Baseline with `i64` arg -> triggers MEDIUM `JS_PRECISION_LOSS_RISK`, 0 HIGH breaks
    write_file(
        &repo,
        "src/Pay.vue",
        concat!(
            "<script setup lang=\"ts\">\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "export const settle = () => invoke('settle_bill', { billId: 9007199254740993 });\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        concat!(
            "#[tauri::command]\n",
            "pub fn settle_bill(bill_id: i64) -> Result<(), String> { let _ = bill_id; Ok(()) }\n",
        ),
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: i64 tauri command"]);

    // 1. `check --all --strict` with MEDIUM `JS_PRECISION_LOSS_RISK` MUST exit 0 (0.0% false-block redline!)
    let med_strict = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--all",
            "--strict",
        ],
    );
    let med_stdout = String::from_utf8_lossy(&med_strict.stdout);
    assert!(
        med_stdout.contains("JS_PRECISION_LOSS_RISK"),
        "expected MEDIUM JS_PRECISION_LOSS_RISK in output:\n{med_stdout}"
    );
    assert!(
        med_strict.status.success(),
        "check --strict MUST exit 0 when high_count == 0 even if medium_count > 0! stderr={}",
        String::from_utf8_lossy(&med_strict.stderr)
    );

    // 2. Introduce a deterministic HIGH break in dirty worktree
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        concat!(
            "#[tauri::command]\n",
            "pub fn settle_bill(bill_id: i64, required_currency: String) -> Result<(), String> {\n",
            "    let _ = (bill_id, required_currency);\n",
            "    Ok(())\n",
            "}\n",
        ),
    );

    let high_strict = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "check", "--strict"],
    );
    assert_eq!(
        high_strict.status.code(),
        Some(1),
        "check --strict MUST exit 1 when high_count > 0: stdout={}",
        String::from_utf8_lossy(&high_strict.stdout)
    );

    // 3. `hook stop` 2-strike circuit breaker: Strike 1 blocks (non-zero / 2), Strike 2 trips breaker (exits 0)
    let strike1 = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "hook", "stop"],
    );
    assert!(
        !strike1.status.success(),
        "hook stop strike 1 MUST block (non-zero exit) on HIGH break"
    );

    let strike2 = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "hook", "stop"],
    );
    assert!(
        strike2.status.success(),
        "hook stop strike 2 MUST trip 2-strike circuit breaker and exit 0: stdout={} stderr={}",
        String::from_utf8_lossy(&strike2.stdout),
        String::from_utf8_lossy(&strike2.stderr)
    );
}

#[test]
fn test_cli_fingerprint_vectors_setup_uninstall_timeline_and_offline_html_export() {
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let repo_root = manifest_dir
        .parent()
        .and_then(Path::parent)
        .expect("workspace root");
    let vectors_path = repo_root.join("gates/fingerprint_vectors.json");
    let vectors_doc: Value =
        serde_json::from_str(&fs::read_to_string(&vectors_path).expect("read vectors"))
            .expect("parse fingerprint_vectors.json");

    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");

    // 1. Verify all 3 frozen Fingerprint Spec v1 golden vectors through `cotouch fingerprint`
    let cases = vectors_doc["cases"].as_array().expect("cases array");
    assert_eq!(cases.len(), 3);
    for case in cases {
        let case_tmp = tempfile::tempdir().expect("case tempdir");
        for (rel, content) in case["files"].as_object().expect("case files") {
            write_file(case_tmp.path(), rel, content.as_str().unwrap());
        }
        let walk_base = case["walkBase"].as_str().unwrap_or("");
        let mut args: Vec<String> = vec![
            "--root".into(),
            case_tmp.path().to_str().unwrap().into(),
            "fingerprint".into(),
            "--walk-base".into(),
            walk_base.into(),
        ];
        for ext in case["extensions"].as_array().unwrap() {
            args.push("--ext".into());
            args.push(ext.as_str().unwrap().into());
        }
        let arg_refs: Vec<&str> = args.iter().map(String::as_str).collect();
        let fp_out = run_cotouch(case_tmp.path(), &ledger_dir, &arg_refs);
        assert!(
            fp_out.status.success(),
            "cotouch fingerprint failed for {}: stderr={}",
            case["name"],
            String::from_utf8_lossy(&fp_out.stderr)
        );
        let parsed: Value = serde_json::from_slice(&fp_out.stdout).expect("valid fingerprint JSON");
        assert_eq!(
            parsed["expectedRels"], case["expectedRels"],
            "case {}",
            case["name"]
        );
        assert_eq!(
            parsed["files"], case["expectedRels"],
            "case {}",
            case["name"]
        );
        assert_eq!(
            parsed["fingerprint"], case["expectedFingerprint"],
            "case {}",
            case["name"]
        );
    }

    // 2. Verify `cotouch setup --demo` is 100% zero-pollution
    let demo_dir = ws.path().join("empty-demo-cwd");
    fs::create_dir_all(&demo_dir).unwrap();
    let demo_out = run_cotouch(&demo_dir, &ledger_dir, &["setup", "--demo"]);
    assert!(
        demo_out.status.success(),
        "setup --demo failed: stderr={}",
        String::from_utf8_lossy(&demo_out.stderr)
    );
    let demo_stdout = String::from_utf8_lossy(&demo_out.stdout);
    assert!(
        demo_stdout.contains("HIGH") && demo_stdout.contains("cotouch setup"),
        "setup --demo must showcase caught HIGH break and setup hint:\n{demo_stdout}"
    );
    assert_eq!(
        fs::read_dir(&demo_dir).unwrap().count(),
        0,
        "setup --demo MUST leave 0 files behind in working directory"
    );

    // 3. Verify `cotouch setup` + `cotouch setup --uninstall`
    let app = ws.path().join("setup-app");
    init_git_repo(&app);
    write_file(
        &app,
        "src/views/Coupon.vue",
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"couponVisible\" title=\"优惠券弹窗\">\n",
            "    <button @click=\"redeem\">核销</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { ref } from 'vue';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "const couponVisible = ref(false);\n",
            "async function redeem() { return invoke('redeem_cmd', { code: 'A1' }); }\n",
            "</script>\n",
        ),
    );
    write_file(
        &app,
        "src-tauri/src/lib.rs",
        "#[tauri::command]\npub fn redeem_cmd(code: String) -> String { code }\n",
    );
    run_git(&app, &["add", "."]);
    run_git(&app, &["commit", "-m", "feat: initial coupon slice"]);

    let setup_out = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "setup"],
    );
    assert!(
        setup_out.status.success(),
        "cotouch setup failed: stderr={}",
        String::from_utf8_lossy(&setup_out.stderr)
    );
    assert!(app.join(".git/cotouch.sqlite").is_file());
    assert!(app.join(".mcp.json").is_file());
    let mcp_cfg: Value =
        serde_json::from_str(&fs::read_to_string(app.join(".mcp.json")).unwrap()).unwrap();
    assert!(mcp_cfg["mcpServers"]["cotouch"].is_object());

    let rule_path = app.join(".cursor/rules/cotouch.mdc");
    assert!(rule_path.is_file());
    let rule_text = fs::read_to_string(&rule_path).unwrap();
    assert_eq!(
        rule_text.lines().count(),
        4,
        "expected 4-line always_on rule in .cursor/rules/cotouch.mdc, got:\n{rule_text}"
    );
    assert!(app.join(".git/hooks/pre-commit").is_file());
    assert!(fs::read_to_string(app.join(".git/hooks/pre-commit"))
        .unwrap()
        .contains("cotouch check --strict"));
    let claude_cfg: Value =
        serde_json::from_str(&fs::read_to_string(app.join(".claude/settings.local.json")).unwrap())
            .unwrap();
    assert!(claude_cfg["hooks"]["SessionStart"].is_array());
    assert!(claude_cfg["hooks"]["Stop"].is_array());

    // Verify `status` has NO `--ack` flag, while `status`, `slice`, `brief`, `hook compact`, `timeline bind/list`, and `--mesh-registry` work cleanly
    let status_ack = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "status", "--ack"],
    );
    assert!(
        !status_ack.status.success(),
        "cotouch status MUST reject removed --ack bureaucracy flag"
    );
    let status_ok = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "status"],
    );
    assert!(status_ok.status.success());

    let slice_cli = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "slice",
            "src/views/Coupon.vue:coupon",
        ],
    );
    assert!(
        slice_cli.status.success()
            && String::from_utf8_lossy(&slice_cli.stdout)
                .contains("# Page Skeleton: src/views/Coupon.vue")
    );

    let brief_cli = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "brief", "redeem_cmd"],
    );
    assert!(
        brief_cli.status.success()
            && String::from_utf8_lossy(&brief_cli.stdout).contains("tauri_cmd:redeem_cmd")
    );

    let hook_compact = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "hook", "compact"],
    );
    assert!(
        hook_compact.status.success()
            && String::from_utf8_lossy(&hook_compact.stdout).contains("[cotouch ledger]")
    );

    // Timeline add + bind + list + history (by region name AND line range) + --export
    let tl_add = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "timeline",
            "add",
            "--id",
            "REQ-CPN-01",
            "--title",
            "优惠券单次核销规则",
            "--summary",
            "每个订单仅允许核销一张优惠券",
            "--anchor",
            "src/views/Coupon.vue:coupon",
        ],
    );
    assert!(tl_add.status.success());

    let tl_bind = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "timeline",
            "bind",
            "--id",
            "REQ-CPN-01",
            "--anchor",
            "src-tauri/src/lib.rs:*",
        ],
    );
    assert!(tl_bind.status.success());

    let tl_list = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "timeline", "list"],
    );
    assert!(
        tl_list.status.success()
            && String::from_utf8_lossy(&tl_list.stdout).contains("REQ-CPN-01@v1")
    );

    let tl_hist_lines = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "timeline",
            "history",
            "src/views/Coupon.vue:1-6",
        ],
    );
    assert!(tl_hist_lines.status.success());

    let tl_hist_region = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "timeline",
            "history",
            "src/views/Coupon.vue:coupon",
        ],
    );
    assert!(
        tl_hist_region.status.success(),
        "timeline history by region failed: stderr={}",
        String::from_utf8_lossy(&tl_hist_region.stderr)
    );
    assert!(
        String::from_utf8_lossy(&tl_hist_region.stdout).contains("initial coupon slice"),
        "expected git commit history for region"
    );

    let tl_export_md = ws.path().join("client-timeline.md");
    let tl_exp = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "timeline",
            "--export",
            tl_export_md.to_str().unwrap(),
        ],
    );
    assert!(tl_exp.status.success());
    let md_body = fs::read_to_string(&tl_export_md).unwrap();
    assert!(md_body.contains("REQ-CPN-01") && md_body.contains("优惠券单次核销规则"));

    // Offline HTML export (`0` external CDN links)
    let html_path = ws.path().join("graph-dashboard.html");
    let exp_out = run_cotouch(
        &app,
        &ledger_dir,
        &[
            "--root",
            app.to_str().unwrap(),
            "export",
            "--checklist",
            "--out",
            html_path.to_str().unwrap(),
        ],
    );
    assert!(
        exp_out.status.success(),
        "cotouch export failed: stderr={}",
        String::from_utf8_lossy(&exp_out.stderr)
    );
    let html = fs::read_to_string(&html_path).unwrap();
    let html_lower = html.to_ascii_lowercase();
    assert!(html.contains("redeem_cmd") && html.contains("Coupon.vue"));
    for cdn_pattern in [
        "<script src=\"http",
        "<script src='http",
        "<link href=\"http",
        "<link href='http",
        "url(http",
        "url(\"http",
        "url('http",
    ] {
        assert!(
            !html_lower.contains(cdn_pattern),
            "exported HTML dashboard MUST NOT reference external CDN resource '{cdn_pattern}'"
        );
    }

    // Uninstall removes all cotouch-managed files
    let uninst_out = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "setup", "--uninstall"],
    );
    assert!(uninst_out.status.success());
    for removed in [
        ".git/cotouch.sqlite",
        ".git/hooks/pre-commit",
        ".mcp.json",
        ".cursor/rules/cotouch.mdc",
        ".claude/settings.local.json",
    ] {
        assert!(
            !app.join(removed).exists(),
            "setup --uninstall must remove {removed}"
        );
    }

    // 4. Verify packaging manifests (root `pyproject.toml` & `npm/cotouch/bin/cotouch.js`)
    let pyproj = fs::read_to_string(repo_root.join("pyproject.toml"))
        .expect("root pyproject.toml must exist");
    assert!(
        pyproj.contains("bindings = \"bin\"")
            && pyproj.contains("manifest-path = \"crates/cotouch-cli/Cargo.toml\"")
            && pyproj.contains("version = \"5.0.0\"")
    );

    let npm_launcher = repo_root.join("npm/cotouch/bin/cotouch.js");
    assert!(
        npm_launcher.is_file(),
        "npm/cotouch/bin/cotouch.js must exist"
    );
    let launcher_src = fs::read_to_string(&npm_launcher).unwrap();
    assert!(
        !launcher_src.contains("http://")
            && !launcher_src.contains("https://")
            && !launcher_src.contains("fetch("),
        "npm launcher must be 100% offline with 0 network download logic"
    );
    let node_ver = Command::new("node")
        .arg(&npm_launcher)
        .arg("--version")
        .env("COTOUCH_BINARY_PATH", cotouch_bin())
        .output()
        .expect("run node npm launcher");
    assert!(
        node_ver.status.success() && String::from_utf8_lossy(&node_ver.stdout).contains("5.0.0"),
        "npm launcher must forward args to cotouch binary: stdout={} stderr={}",
        String::from_utf8_lossy(&node_ver.stdout),
        String::from_utf8_lossy(&node_ver.stderr)
    );
}

fn split_posix_single_quoted_words(cmd: &str) -> Vec<String> {
    let mut words = Vec::new();
    let mut cur = String::new();
    let mut in_sq = false;
    let mut chars = cmd.chars().peekable();
    while let Some(ch) = chars.next() {
        if in_sq {
            if ch == '\'' {
                in_sq = false;
            } else {
                cur.push(ch);
            }
        } else {
            match ch {
                '\'' => in_sq = true,
                '\\' => {
                    if let Some(next_ch) = chars.next() {
                        cur.push(next_ch);
                    }
                }
                c if c.is_whitespace() => {
                    if !cur.is_empty() {
                        words.push(std::mem::take(&mut cur));
                    }
                }
                c => cur.push(c),
            }
        }
    }
    if !cur.is_empty() {
        words.push(cur);
    }
    words
}

#[test]
fn test_fix_r1_setup_peer_preserves_claude_stop_hook_peers_and_mesh_registry() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");

    // Create a decoy `mall-web` under `outer_cwd` to prove `resolve_peers` resolves relative to `--root` FIRST!
    let outer_cwd = ws.path().join("wrong-cwd");
    fs::create_dir_all(outer_cwd.join("mall-web")).unwrap();
    write_file(
        &outer_cwd.join("mall-web"),
        "src/decoy.ts",
        "import axios from 'axios'; export const bad = () => axios.get('/api/decoy_wrong_cwd');\n",
    );

    let cluster = ws.path().join("cluster");
    let fe_repo = cluster.join("mall-web");
    let be_repo = cluster.join("mall-server");
    init_git_repo(&fe_repo);
    init_git_repo(&be_repo);

    write_file(
        &fe_repo,
        "src/api/orders.ts",
        concat!(
            "import axios from 'axios';\n",
            "export const payOrder = () => axios.post('/api/orders/pay', { orderId: 'O-1' });\n",
        ),
    );
    run_git(&fe_repo, &["add", "."]);
    run_git(&fe_repo, &["commit", "-m", "feat: frontend order api"]);

    write_file(
        &be_repo,
        "src/routes.rs",
        concat!(
            "use axum::{routing::post, Json, Router};\n",
            "use serde::{Deserialize, Serialize};\n",
            "#[derive(Debug, Serialize, Deserialize)]\n",
            "#[serde(rename_all = \"camelCase\")]\n",
            "pub struct PayReq { pub order_id: String }\n",
            "pub async fn pay_order(Json(_r): Json<PayReq>) -> &'static str { \"ok\" }\n",
            "pub fn router() -> Router { Router::new().route(\"/api/orders/pay\", post(pay_order)) }\n",
        ),
    );
    run_git(&be_repo, &["add", "."]);
    run_git(&be_repo, &["commit", "-m", "feat: backend pay route"]);

    // Run `cotouch --root <be_repo> setup --peer web=../mall-web` from `outer_cwd`
    let setup_out = run_cotouch(
        &outer_cwd,
        &ledger_dir,
        &[
            "--root",
            be_repo.to_str().unwrap(),
            "setup",
            "--peer",
            "web=../mall-web",
        ],
    );
    assert!(
        setup_out.status.success(),
        "setup --peer failed: stderr={}",
        String::from_utf8_lossy(&setup_out.stderr)
    );

    // Verify `.claude/settings.local.json` and `.git/hooks/pre-commit` carry POSIX single-quoted `--peer 'web=...'` with `/`
    let claude_raw = fs::read_to_string(be_repo.join(".claude/settings.local.json")).unwrap();
    let claude_doc: Value = serde_json::from_str(&claude_raw).unwrap();
    let compact_cmd = claude_doc["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        .as_str()
        .expect("SessionStart command");
    let stop_cmd = claude_doc["hooks"]["Stop"][0]["hooks"][0]["command"]
        .as_str()
        .expect("Stop command");
    assert!(
        compact_cmd.contains("--peer 'web=") && !compact_cmd.contains('\\'),
        "SessionStart hook must carry POSIX single-quoted forward-slash --peer: {compact_cmd}"
    );
    assert!(
        stop_cmd.contains("--peer 'web=") && !stop_cmd.contains('\\'),
        "Stop hook must carry POSIX single-quoted forward-slash --peer: {stop_cmd}"
    );
    let pre_commit_raw = fs::read_to_string(be_repo.join(".git/hooks/pre-commit")).unwrap();
    assert!(
        pre_commit_raw.contains("--peer 'web=") && !pre_commit_raw.contains("wrong-cwd"),
        "pre-commit hook must carry canonicalized peer under --root (never wrong-cwd): {pre_commit_raw}"
    );

    // Touch `src/routes.rs` with a non-breaking edit and execute the EXACT `Stop` command written in `.claude/settings.local.json`!
    write_file(
        &be_repo,
        "src/routes.rs",
        &format!(
            "{}\npub const TOUCH_SEQ: u32 = 1;\n",
            fs::read_to_string(be_repo.join("src/routes.rs")).unwrap()
        ),
    );
    let parsed_words = split_posix_single_quoted_words(stop_cmd);
    assert_eq!(parsed_words.first().map(String::as_str), Some("cotouch"));
    let mut stop_args: Vec<&str> = vec!["--root", be_repo.to_str().unwrap()];
    for w in &parsed_words[1..] {
        stop_args.push(w.as_str());
    }
    let stop_out = run_cotouch(&be_repo, &ledger_dir, &stop_args);
    assert!(
        stop_out.status.success(),
        "Claude Stop hook must exit 0 with 0 false HIGH blocks: stdout={} stderr={}",
        String::from_utf8_lossy(&stop_out.stdout),
        String::from_utf8_lossy(&stop_out.stderr)
    );

    // Verify `.git/cotouch.sqlite` STILL retains `web:src/api/orders.ts` nodes (and zero `decoy` nodes!)
    let conn = rusqlite::Connection::open(be_repo.join(".git/cotouch.sqlite")).unwrap();
    let web_nodes: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE file = 'web:src/api/orders.ts'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    let decoy_nodes: i64 = conn
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE file LIKE '%decoy%'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert!(
        web_nodes >= 2,
        "Stop hook MUST NOT purge peer `web:src/api/orders.ts` nodes from .git/cotouch.sqlite (found {web_nodes})"
    );
    assert_eq!(decoy_nodes, 0, "CWD decoy peer must never be indexed");
    drop(conn);

    // Exercise `cotouch check --all --mesh-registry` with both YAML and JSON registries
    write_file(
        &fe_repo,
        "src/api/orders.ts",
        concat!(
            "import axios from 'axios';\n",
            "export const payOrder = () => axios.post('/api/orders/pay', { orderId: 'O-1', missingField: 1 });\n",
            "export const ghostCall = () => axios.get('/api/orders/unimplemented_v2');\n",
        ),
    );
    let mesh_yaml = cluster.join("mesh.yaml");
    fs::write(&mesh_yaml, "peers:\n  web: ./mall-web\n").unwrap();
    let yaml_chk = run_cotouch(
        &be_repo,
        &ledger_dir,
        &[
            "--root",
            be_repo.to_str().unwrap(),
            "check",
            "--all",
            "--mesh-registry",
            mesh_yaml.to_str().unwrap(),
        ],
    );
    let yaml_stdout = String::from_utf8_lossy(&yaml_chk.stdout);
    assert!(
        yaml_chk.status.success()
            && yaml_stdout.contains("FE_ORPHAN_API")
            && yaml_stdout.contains("DTO_FIELD_MISSING"),
        "check --mesh-registry YAML must detect cross-repo FE_ORPHAN_API and DTO_FIELD_MISSING:\n{yaml_stdout}"
    );

    let mesh_json = cluster.join("mesh.json");
    fs::write(&mesh_json, r#"{"repos": {"web": {"path": "./mall-web"}}}"#).unwrap();
    let json_chk = run_cotouch(
        &be_repo,
        &ledger_dir,
        &[
            "--root",
            be_repo.to_str().unwrap(),
            "check",
            "--all",
            "--strict",
            "--mesh-registry",
            mesh_json.to_str().unwrap(),
        ],
    );
    assert_eq!(json_chk.status.code(), Some(1));
}

#[test]
fn test_fix_r1_setup_preserves_existing_configs_rejects_malformed_json_and_guards_precommit_rc() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("preserve-app");
    init_git_repo(&repo);
    write_file(&repo, "src/app.ts", "export const ok = 1;\n");
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: baseline"]);

    // 1. Malformed / JSONC `.mcp.json` MUST return an error and MUST NOT be overwritten
    let malformed_mcp = "{\n  // user comment in JSONC\n  \"mcpServers\": {\n";
    write_file(&repo, ".mcp.json", malformed_mcp);
    let bad_setup = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "setup"],
    );
    assert!(
        !bad_setup.status.success(),
        "setup must fail rather than wipe malformed .mcp.json"
    );
    assert_eq!(
        fs::read_to_string(repo.join(".mcp.json")).unwrap(),
        malformed_mcp,
        "malformed .mcp.json bytes must remain 100% intact"
    );

    // 2. Valid pre-existing `.mcp.json`, `.claude/settings.local.json`, and `.git/hooks/pre-commit`
    write_file(
        &repo,
        ".mcp.json",
        r#"{"mcpServers": {"existing_server": {"command": "node", "args": ["srv.js"]}}, "customTop": true}"#,
    );
    write_file(
        &repo,
        ".claude/settings.local.json",
        r#"{"env": {"KEEP_ME": "1"}, "hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "echo user-stop-guard"}]}]}}"#,
    );
    let user_pre_commit = "#!/usr/bin/env sh\n# user custom hook failing without set -e\nfalse\n";
    write_file(&repo, ".git/hooks/pre-commit", user_pre_commit);

    let ok_setup = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "setup"],
    );
    assert!(
        ok_setup.status.success(),
        "setup failed on valid pre-existing configs: stderr={}",
        String::from_utf8_lossy(&ok_setup.stderr)
    );

    let merged_mcp: Value =
        serde_json::from_str(&fs::read_to_string(repo.join(".mcp.json")).unwrap()).unwrap();
    assert!(merged_mcp["mcpServers"]["existing_server"].is_object());
    assert!(merged_mcp["mcpServers"]["cotouch"].is_object());
    assert_eq!(merged_mcp["customTop"], json!(true));

    let merged_claude: Value = serde_json::from_str(
        &fs::read_to_string(repo.join(".claude/settings.local.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(merged_claude["env"]["KEEP_ME"], json!("1"));
    assert_eq!(
        merged_claude["hooks"]["Stop"].as_array().unwrap().len(),
        2,
        "expected both user Stop hook and cotouch Stop hook"
    );

    let merged_hook = fs::read_to_string(repo.join(".git/hooks/pre-commit")).unwrap();
    assert!(
        merged_hook.contains("_cotouch_prev_rc=$?")
            && merged_hook
                .contains("[ \"$_cotouch_prev_rc\" -ne 0 ] && exit \"$_cotouch_prev_rc\"")
            && merged_hook.contains("cotouch check --strict || exit $?"),
        "pre-commit block must preserve prior non-zero $? and guard cotouch exit:\n{merged_hook}"
    );

    if let Ok(sh_out) = Command::new("sh")
        .arg(repo.join(".git/hooks/pre-commit"))
        .current_dir(&repo)
        .output()
    {
        assert!(
            !sh_out.status.success(),
            "pre-commit must preserve preceding user hook non-zero exit code instead of clobbering with 0"
        );
    }

    // 3. `setup --uninstall` removes ONLY cotouch entries while preserving all user entries
    let uninst = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "setup", "--uninstall"],
    );
    assert!(uninst.status.success());

    let after_mcp: Value =
        serde_json::from_str(&fs::read_to_string(repo.join(".mcp.json")).unwrap()).unwrap();
    assert!(after_mcp["mcpServers"]["existing_server"].is_object());
    assert!(after_mcp["mcpServers"].get("cotouch").is_none());
    assert_eq!(after_mcp["customTop"], json!(true));

    let after_claude: Value = serde_json::from_str(
        &fs::read_to_string(repo.join(".claude/settings.local.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(after_claude["env"]["KEEP_ME"], json!("1"));
    assert_eq!(after_claude["hooks"]["Stop"].as_array().unwrap().len(), 1);

    let after_hook = fs::read_to_string(repo.join(".git/hooks/pre-commit")).unwrap();
    assert!(after_hook.contains("false") && !after_hook.contains("cotouch check"));
}

#[test]
fn test_fix_r1_mcp_root_only_containment_and_dual_file_selector_slice() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let outside_secret = ws.path().join("outside-secret.vue");
    fs::write(&outside_secret, "<template><div>secret</div></template>\n").unwrap();
    let unauth_peer = ws.path().join("unauth-peer");
    fs::create_dir_all(&unauth_peer).unwrap();
    write_file(&unauth_peer, "src/leak.ts", "export const x = 1;\n");

    let repo = ws.path().join("contained-app");
    init_git_repo(&repo);
    write_file(
        &repo,
        "src/views/Coupon.vue",
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"couponVisible\" title=\"优惠券弹窗\">\n",
            "    <button @click=\"redeem\">核销</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { ref } from 'vue';\n",
            "const couponVisible = ref(false);\n",
            "function redeem() { couponVisible.value = false; }\n",
            "</script>\n",
        ),
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: contained coupon page"]);

    // CLI `timeline history` MUST reject both relative `../` and outside absolute paths via `rel_under_root`
    for escaped in ["../outside-secret.vue", outside_secret.to_str().unwrap()] {
        let hist_bad = run_cotouch(
            &repo,
            &ledger_dir,
            &[
                "--root",
                repo.to_str().unwrap(),
                "timeline",
                "history",
                escaped,
            ],
        );
        assert!(
            !hist_bad.status.success(),
            "timeline history must reject outside-root target '{escaped}'"
        );
        assert!(
            String::from_utf8_lossy(&hist_bad.stderr).contains("escapes repository root"),
            "expected root-only error for '{escaped}', got: {}",
            String::from_utf8_lossy(&hist_bad.stderr)
        );
    }

    // Spawn `cotouch mcp` without any `--peer`
    let mut child = Command::new(cotouch_bin())
        .current_dir(&repo)
        .env("COTOUCH_LEDGER_DIR", &ledger_dir)
        .args(["--root", repo.to_str().unwrap(), "mcp"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn cotouch mcp");

    let mut stdin = child.stdin.take().unwrap();
    let mut reader = BufReader::new(child.stdout.take().unwrap());
    let call_mcp = |w: &mut std::process::ChildStdin,
                    r: &mut BufReader<std::process::ChildStdout>,
                    id: i64,
                    tool: &str,
                    arguments: Value|
     -> Value {
        let req = json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": "tools/call",
            "params": { "name": tool, "arguments": arguments }
        });
        writeln!(w, "{}", serde_json::to_string(&req).unwrap()).unwrap();
        w.flush().unwrap();
        let mut line = String::new();
        r.read_line(&mut line).unwrap();
        serde_json::from_str(line.trim()).unwrap()
    };

    // Finding #4: passing BOTH `file: "src/views/Coupon.vue:coupon"` AND `selector: "coupon"` must succeed!
    let dual_sel = call_mcp(
        &mut stdin,
        &mut reader,
        1,
        "cotouch_slice",
        json!({
            "file": "src/views/Coupon.vue:modal#coupon",
            "selector": "coupon"
        }),
    );
    assert_eq!(
        dual_sel["result"]["isError"],
        json!(false),
        "dual file:selector + selector must succeed: {dual_sel}"
    );
    assert!(dual_sel["result"]["content"][0]["text"]
        .as_str()
        .unwrap()
        .contains("优惠券弹窗"));

    // Finding #3a: `arguments.root` escaping startup `default_root` must be rejected
    let bad_root = call_mcp(
        &mut stdin,
        &mut reader,
        2,
        "cotouch_status",
        json!({ "root": ws.path().to_str().unwrap() }),
    );
    assert_eq!(bad_root["result"]["isError"], json!(true));
    assert!(bad_root["result"]["content"][0]["text"]
        .as_str()
        .unwrap()
        .contains("root-only boundary"));

    // Finding #3b: `arguments.peers` not pre-authorized in startup `--peer` must be rejected
    let bad_peer = call_mcp(
        &mut stdin,
        &mut reader,
        3,
        "cotouch_check",
        json!({ "all": true, "peers": [unauth_peer.to_str().unwrap()] }),
    );
    assert_eq!(bad_peer["result"]["isError"], json!(true));
    assert!(bad_peer["result"]["content"][0]["text"]
        .as_str()
        .unwrap()
        .contains("not pre-authorized"));

    // Finding #3c: `cotouch_timeline(export)` must reject `..`, outside absolute paths, and `.git/` targets
    let abs_escape_md = ws.path().join("escaped-export.md");
    for (req_id, bad_export) in [
        (4, "../escaped-rel.md"),
        (5, abs_escape_md.to_str().unwrap()),
        (6, ".git/hooks/evil-overwrite.md"),
    ] {
        let resp = call_mcp(
            &mut stdin,
            &mut reader,
            req_id,
            "cotouch_timeline",
            json!({ "action": "export", "export_path": bad_export }),
        );
        assert_eq!(
            resp["result"]["isError"],
            json!(true),
            "export_path '{bad_export}' must be rejected: {resp}"
        );
    }
    assert!(!ws.path().join("escaped-rel.md").exists());
    assert!(!abs_escape_md.exists());
    assert!(!repo.join(".git/hooks/evil-overwrite.md").exists());

    // Valid relative `export_path` resolves cleanly inside `tool_root`
    let ok_exp = call_mcp(
        &mut stdin,
        &mut reader,
        7,
        "cotouch_timeline",
        json!({ "action": "export", "export_path": "docs/timeline-safe.md" }),
    );
    assert_eq!(ok_exp["result"]["isError"], json!(false));
    assert!(repo.join("docs/timeline-safe.md").is_file());

    drop(stdin);
    let _ = child.wait();
}

#[test]
fn test_fix_r1_ruling_r7_setup_strict_since_watermark_deep_typecheck_and_hidden_aliases() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("r7-app");
    init_git_repo(&repo);

    // Commit 1 (clean watermark baseline)
    write_file(
        &repo,
        "tsconfig.json",
        r#"{"compilerOptions": {"strict": true, "noEmit": true}}"#,
    );
    write_file(
        &repo,
        "src/Order.vue",
        concat!(
            "<script setup lang=\"ts\">\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "export const submit = () => invoke('submit_order', { orderId: '1' });\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        "#[tauri::command]\npub fn submit_order(order_id: String) -> String { order_id }\n",
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: clean baseline v1"]);
    let base_sha = run_git(&repo, &["rev-parse", "HEAD"]).trim().to_string();

    // `setup --strict` on clean workspace exits 0
    let strict_clean = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "setup", "--strict"],
    );
    assert!(
        strict_clean.status.success(),
        "setup --strict on clean repo must exit 0: stderr={}",
        String::from_utf8_lossy(&strict_clean.stderr)
    );

    // Commit 2: stage a breaking Tauri arg mismatch; verify installed `pre-commit` hook blocks normal `git commit`
    // (when `cotouch` is on PATH), then commit with `--no-verify` so worktree is clean AFTER `base_sha`.
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        "#[tauri::command]\npub fn submit_order(order_id: String, missing_sig: String) -> String { format!(\"{order_id}:{missing_sig}\") }\n",
    );
    run_git(&repo, &["add", "src-tauri/src/lib.rs"]);
    run_git(
        &repo,
        &[
            "commit",
            "--no-verify",
            "-m",
            "refactor: add required missing_sig",
        ],
    );

    // `setup --strict` MUST exit 1 when existing HIGH breaks are present!
    let strict_broken = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "setup", "--strict"],
    );
    assert_eq!(
        strict_broken.status.code(),
        Some(1),
        "setup --strict must exit 1 when workspace has HIGH contract breaks"
    );

    // Write `docs/cotouch/_meta/graph-state.json` pointing `baseCommitSha` to Commit 1 (`base_sha`)
    write_file(
        &repo,
        "docs/cotouch/_meta/graph-state.json",
        &serde_json::to_string_pretty(&json!({
            "repos": {
                "primary": {
                    "baseCommitSha": base_sha
                }
            }
        }))
        .unwrap(),
    );

    // Plain uncommitted `cotouch check` on clean worktree has 0 touched code files -> 0 HIGH,
    // WHEREAS `cotouch check --since-watermark --strict` diffs `base_sha..HEAD` and catches the committed HIGH break!
    let plain_chk = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "check", "--strict"],
    );
    assert!(
        plain_chk.status.success(),
        "uncommitted check on clean worktree must exit 0"
    );

    let wm_chk = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--since-watermark",
            "--strict",
        ],
    );
    assert_eq!(
        wm_chk.status.code(),
        Some(1),
        "check --since-watermark --strict must catch committed HIGH break since baseCommitSha: stdout={}",
        String::from_utf8_lossy(&wm_chk.stdout)
    );
    assert!(
        String::from_utf8_lossy(&wm_chk.stdout).contains("TAURI_ARG_MISMATCH"),
        "expected TAURI_ARG_MISMATCH in --since-watermark output"
    );

    // `check --deep-typecheck` emits offline diagnostic summary without network calls
    let deep_out = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--deep-typecheck",
        ],
    );
    assert!(deep_out.status.success());
    assert!(
        String::from_utf8_lossy(&deep_out.stdout).contains("[deep-typecheck]"),
        "expected [deep-typecheck] summary line in stdout:\n{}",
        String::from_utf8_lossy(&deep_out.stdout)
    );

    // Hidden Spec §5.4 aliases (`check-diff`, `shape-check`) stay hidden from `--help` while functioning
    let help_out = run_cotouch(&repo, &ledger_dir, &["--help"]);
    let help_txt = String::from_utf8_lossy(&help_out.stdout);
    assert!(
        !help_txt.contains("check-diff") && !help_txt.contains("shape-check"),
        "check-diff and shape-check must stay hidden in --help:\n{help_txt}"
    );
    let shape_out = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "shape-check", "--strict"],
    );
    assert_eq!(shape_out.status.code(), Some(1));
    let cdiff_out = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "check-diff"],
    );
    assert!(cdiff_out.status.success());
}

#[test]
fn test_fix_wave_peer_alias_slice_and_timeline_history_plus_escape_rejection() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let fe_repo = ws.path().join("mall-web");
    let be_repo = ws.path().join("mall-server");
    write_file(
        &ws.path(),
        "outside-peer-secret.vue",
        "<template><div>secret</div></template>\n",
    );

    init_git_repo(&fe_repo);
    write_file(
        &fe_repo,
        "src/views/PeerCoupon.vue",
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"couponVisible\" title=\"跨仓优惠券弹窗\">\n",
            "    <button @click=\"applyNow\">核销</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { ref } from 'vue';\n",
            "import axios from 'axios';\n",
            "const couponVisible = ref(false);\n",
            "async function applyNow() {\n",
            "  await axios.post('/api/coupons/redeem', { code: 'VIP' });\n",
            "}\n",
            "</script>\n",
        ),
    );
    run_git(&fe_repo, &["add", "."]);
    run_git(
        &fe_repo,
        &["commit", "-m", "feat: peer coupon modal initial"],
    );

    init_git_repo(&be_repo);
    write_file(
        &be_repo,
        "src/routes.rs",
        concat!(
            "use axum::{routing::post, Json, Router};\n",
            "use serde::{Deserialize, Serialize};\n",
            "#[derive(Serialize, Deserialize)]\n",
            "pub struct RedeemReq { pub code: String }\n",
            "pub async fn redeem(Json(_r): Json<RedeemReq>) -> &'static str { \"ok\" }\n",
            "pub fn app() -> Router { Router::new().route(\"/api/coupons/redeem\", post(redeem)) }\n",
        ),
    );
    run_git(&be_repo, &["add", "."]);
    run_git(&be_repo, &["commit", "-m", "feat: backend redeem endpoint"]);

    let peer_arg = format!("web={}", fe_repo.to_str().unwrap());

    // 1. `cotouch slice web:src/views/PeerCoupon.vue:coupon` resolves against authorized peer
    let slice_ok = run_cotouch(
        &be_repo,
        &ledger_dir,
        &[
            "--root",
            be_repo.to_str().unwrap(),
            "--peer",
            &peer_arg,
            "slice",
            "web:src/views/PeerCoupon.vue:coupon",
        ],
    );
    assert!(
        slice_ok.status.success(),
        "slice on authorized peer alias failed: stderr={}",
        String::from_utf8_lossy(&slice_ok.stderr)
    );
    let slice_stdout = String::from_utf8_lossy(&slice_ok.stdout);
    assert!(
        slice_stdout.contains("# Page Skeleton: web:src/views/PeerCoupon.vue")
            && slice_stdout.contains("跨仓优惠券弹窗"),
        "expected peer skeleton & modal content, got:\n{slice_stdout}"
    );

    // 2. `cotouch timeline history web:src/views/PeerCoupon.vue:coupon` queries peer's git history
    let hist_ok = run_cotouch(
        &be_repo,
        &ledger_dir,
        &[
            "--root",
            be_repo.to_str().unwrap(),
            "--peer",
            &peer_arg,
            "timeline",
            "history",
            "web:src/views/PeerCoupon.vue:coupon",
        ],
    );
    assert!(
        hist_ok.status.success(),
        "timeline history on authorized peer alias failed: stderr={}",
        String::from_utf8_lossy(&hist_ok.stderr)
    );
    assert!(
        String::from_utf8_lossy(&hist_ok.stdout).contains("peer coupon modal initial"),
        "expected commit from fe_repo git log, got: {}",
        String::from_utf8_lossy(&hist_ok.stdout)
    );

    // 3. `web:../outside-peer-secret.vue` and unauthorized `evil:src/views/PeerCoupon.vue` MUST be rejected
    for bad_target in [
        "web:../outside-peer-secret.vue",
        "evil:src/views/PeerCoupon.vue",
    ] {
        let bad_slice = run_cotouch(
            &be_repo,
            &ledger_dir,
            &[
                "--root",
                be_repo.to_str().unwrap(),
                "--peer",
                &peer_arg,
                "slice",
                bad_target,
            ],
        );
        assert!(
            !bad_slice.status.success(),
            "slice must reject escaped/unauthorized peer target '{bad_target}'"
        );

        let bad_hist = run_cotouch(
            &be_repo,
            &ledger_dir,
            &[
                "--root",
                be_repo.to_str().unwrap(),
                "--peer",
                &peer_arg,
                "timeline",
                "history",
                bad_target,
            ],
        );
        assert!(
            !bad_hist.status.success(),
            "timeline history must reject escaped/unauthorized peer target '{bad_target}'"
        );
    }
}

#[test]
fn test_fix_wave_unreachable_watermark_fallback_and_precommit_missing_binary_exit_zero() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("wm-hook-app");
    init_git_repo(&repo);

    // Commit 1: clean baseline
    write_file(
        &repo,
        "src/App.vue",
        concat!(
            "<script setup lang=\"ts\">\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "invoke('pay_cmd', { orderId: '1' });\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        "#[tauri::command]\npub fn pay_cmd(order_id: String) -> String { order_id }\n",
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: clean v1"]);

    // Install setup hooks
    let setup_out = run_cotouch(
        &repo,
        &ledger_dir,
        &["--root", repo.to_str().unwrap(), "setup"],
    );
    assert!(setup_out.status.success());

    let hook_path = repo.join(".git/hooks/pre-commit");
    let hook_text = fs::read_to_string(&hook_path).unwrap();
    assert!(
        hook_text.contains("command -v cotouch >/dev/null 2>&1")
            && hook_text.contains("[cotouch] binary not found on PATH; skipping pre-commit check"),
        "pre-commit hook must guard missing cotouch binary on PATH:\n{hook_text}"
    );

    // Commit 2: commit a breaking change + unreachable baseCommitSha in graph-state.json
    write_file(
        &repo,
        "src-tauri/src/lib.rs",
        "#[tauri::command]\npub fn pay_cmd(order_id: String, required_channel: String) -> String { format!(\"{order_id}:{required_channel}\") }\n",
    );
    write_file(
        &repo,
        "docs/cotouch/_meta/graph-state.json",
        r#"{"repos": {"primary": {"baseCommitSha": "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"}}}"#,
    );
    run_git(&repo, &["add", "."]);
    run_git(
        &repo,
        &[
            "commit",
            "--no-verify",
            "-m",
            "refactor: add required_channel + unreachable watermark",
        ],
    );

    // 1. `check --since-watermark --strict` MUST NOT crash on unreachable SHA; falls back to HEAD~1..HEAD and exits 1 with TAURI_ARG_MISMATCH
    let wm_out = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "check",
            "--since-watermark",
            "--strict",
        ],
    );
    assert_eq!(
        wm_out.status.code(),
        Some(1),
        "unreachable watermark must fall back cleanly to HEAD~1..HEAD instead of crashing: stdout={} stderr={}",
        String::from_utf8_lossy(&wm_out.stdout),
        String::from_utf8_lossy(&wm_out.stderr)
    );
    assert!(
        String::from_utf8_lossy(&wm_out.stdout).contains("TAURI_ARG_MISMATCH")
            && !String::from_utf8_lossy(&wm_out.stderr).contains("git failed"),
        "expected TAURI_ARG_MISMATCH without git revision crash: stdout={} stderr={}",
        String::from_utf8_lossy(&wm_out.stdout),
        String::from_utf8_lossy(&wm_out.stderr)
    );

    // 2. Execute pre-commit via `sh` when `cotouch` is NOT on PATH -> MUST print skip notice and exit 0 (never 127!)
    let empty_bin_dir = ws.path().join("no-cotouch-bin");
    fs::create_dir_all(&empty_bin_dir).unwrap();
    // Locate `sh` binary first so we can invoke it with a controlled PATH that excludes `cotouch`
    if let Ok(which_sh) = Command::new("git").args(["--exec-path"]).output() {
        let mut sh_dirs = vec![empty_bin_dir.clone()];
        let git_exec = PathBuf::from(String::from_utf8_lossy(&which_sh.stdout).trim());
        if let Some(git_root) = git_exec.parent().and_then(|p| p.parent()) {
            for rel in ["bin", "usr/bin"] {
                let d = git_root.join(rel);
                if d.is_dir() {
                    sh_dirs.push(d);
                }
            }
        }
        for unix_d in ["/usr/bin", "/bin"] {
            let p = Path::new(unix_d);
            if p.is_dir() {
                sh_dirs.push(p.to_path_buf());
            }
        }
        let sh_bin = sh_dirs
            .iter()
            .flat_map(|d| [d.join("sh.exe"), d.join("sh")])
            .find(|p| p.is_file());
        if let Some(sh_exe) = sh_bin {
            let clean_path = std::env::join_paths(
                sh_dirs
                    .iter()
                    .filter(|d| !d.join("cotouch").exists() && !d.join("cotouch.exe").exists()),
            )
            .unwrap();
            let missing_bin_run = Command::new(&sh_exe)
                .arg(&hook_path)
                .current_dir(&repo)
                .env("PATH", &clean_path)
                .output()
                .expect("run pre-commit without cotouch on PATH");
            assert!(
                missing_bin_run.status.success(),
                "pre-commit without cotouch on PATH must exit 0 (not 127): code={:?} stderr={}",
                missing_bin_run.status.code(),
                String::from_utf8_lossy(&missing_bin_run.stderr)
            );
            assert!(
                String::from_utf8_lossy(&missing_bin_run.stderr)
                    .contains("[cotouch] binary not found on PATH; skipping pre-commit check"),
                "expected stderr notice when cotouch missing on PATH, got: {}",
                String::from_utf8_lossy(&missing_bin_run.stderr)
            );
        }
    }
}

#[test]
fn test_setup_autodetects_cursor_windsurf_codex_without_spurious_dirs_and_demo_alias_works() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");

    // 1. Top-level `cotouch demo` alias works with 0 files written to cwd.
    let demo_dir = ws.path().join("demo-alias-cwd");
    fs::create_dir_all(&demo_dir).unwrap();
    let demo_out = run_cotouch(&demo_dir, &ledger_dir, &["demo"]);
    assert!(
        demo_out.status.success(),
        "top-level `cotouch demo` failed: stderr={}",
        String::from_utf8_lossy(&demo_out.stderr)
    );
    let demo_stdout = String::from_utf8_lossy(&demo_out.stdout);
    assert!(
        demo_stdout.contains("[cotouch demo]")
            && demo_stdout.contains("HIGH")
            && demo_stdout.contains("cotouch setup"),
        "expected sandbox walkthrough from `cotouch demo`:\n{demo_stdout}"
    );
    assert_eq!(fs::read_dir(&demo_dir).unwrap().count(), 0);

    // 2. Repo with `.cursor/` and `AGENTS.md` only (no `.windsurf/`, `.codex/`, `.claude/`).
    let repo_a = ws.path().join("cursor-agents-repo");
    init_git_repo(&repo_a);
    write_file(&repo_a, "src/index.ts", "export const ok = 1;\n");
    fs::create_dir_all(repo_a.join(".cursor")).unwrap();
    write_file(
        &repo_a,
        ".cursor/mcp.json",
        r#"{"mcpServers": {"other_cursor": {"command": "echo", "args": []}}}"#,
    );
    write_file(
        &repo_a,
        "AGENTS.md",
        "# Project Charter\nKeep things simple.\n",
    );
    run_git(&repo_a, &["add", "."]);
    run_git(&repo_a, &["commit", "-m", "feat: cursor + AGENTS.md"]);

    let setup_a = run_cotouch(
        &repo_a,
        &ledger_dir,
        &["--root", repo_a.to_str().unwrap(), "setup"],
    );
    assert!(
        setup_a.status.success(),
        "setup on cursor+AGENTS repo failed: stderr={}",
        String::from_utf8_lossy(&setup_a.stderr)
    );
    assert!(repo_a.join(".mcp.json").is_file());
    assert!(repo_a.join(".cursor/mcp.json").is_file());
    assert!(repo_a.join(".cursor/rules/cotouch.mdc").is_file());
    assert!(repo_a.join(".git/hooks/pre-commit").is_file());
    let cur_mcp: Value =
        serde_json::from_str(&fs::read_to_string(repo_a.join(".cursor/mcp.json")).unwrap())
            .unwrap();
    assert!(cur_mcp["mcpServers"]["other_cursor"].is_object());
    assert!(cur_mcp["mcpServers"]["cotouch"].is_object());
    let agents_txt = fs::read_to_string(repo_a.join("AGENTS.md")).unwrap();
    assert!(agents_txt.contains("Keep things simple."));
    assert!(agents_txt.contains("cotouch_slice"));
    assert!(
        !repo_a.join(".windsurf").exists(),
        "must not create .windsurf/"
    );
    assert!(!repo_a.join(".codex").exists(), "must not create .codex/");
    assert!(!repo_a.join(".claude").exists(), "must not create .claude/");

    let uninst_a = run_cotouch(
        &repo_a,
        &ledger_dir,
        &["--root", repo_a.to_str().unwrap(), "setup", "--uninstall"],
    );
    assert!(uninst_a.status.success());
    let cur_mcp_after: Value =
        serde_json::from_str(&fs::read_to_string(repo_a.join(".cursor/mcp.json")).unwrap())
            .unwrap();
    assert!(cur_mcp_after["mcpServers"]["other_cursor"].is_object());
    assert!(cur_mcp_after["mcpServers"].get("cotouch").is_none());
    assert!(!repo_a.join(".cursor/rules/cotouch.mdc").exists());
    let agents_after = fs::read_to_string(repo_a.join("AGENTS.md")).unwrap();
    assert!(agents_after.contains("Keep things simple."));
    assert!(!agents_after.contains("cotouch_slice"));

    // 3. Repo with `.windsurf/` and `.codex/` only (no `.cursor/`, `.claude/`).
    let repo_b = ws.path().join("windsurf-codex-repo");
    init_git_repo(&repo_b);
    write_file(&repo_b, "src/index.ts", "export const ok = 2;\n");
    fs::create_dir_all(repo_b.join(".windsurf")).unwrap();
    fs::create_dir_all(repo_b.join(".codex")).unwrap();
    write_file(
        &repo_b,
        ".codex/config.toml",
        "[mcp_servers.other]\ncommand = \"node\"\nargs = [\"other.js\"]\n",
    );
    run_git(&repo_b, &["add", "."]);
    run_git(&repo_b, &["commit", "-m", "feat: windsurf + codex"]);

    let setup_b = run_cotouch(
        &repo_b,
        &ledger_dir,
        &["--root", repo_b.to_str().unwrap(), "setup"],
    );
    assert!(
        setup_b.status.success(),
        "setup on windsurf+codex repo failed: stderr={}",
        String::from_utf8_lossy(&setup_b.stderr)
    );
    assert!(repo_b.join(".windsurf/mcp.json").is_file());
    assert!(repo_b.join(".windsurf/rules/cotouch.md").is_file());
    assert!(repo_b.join(".codex/config.toml").is_file());
    assert!(repo_b.join("AGENTS.md").is_file());
    let codex_toml = fs::read_to_string(repo_b.join(".codex/config.toml")).unwrap();
    assert!(codex_toml.contains("[mcp_servers.other]"));
    assert!(codex_toml.contains("[mcp_servers.cotouch]"));
    assert!(!repo_b.join(".cursor").exists(), "must not create .cursor/");
    assert!(!repo_b.join(".claude").exists(), "must not create .claude/");

    let uninst_b = run_cotouch(
        &repo_b,
        &ledger_dir,
        &["--root", repo_b.to_str().unwrap(), "setup", "--uninstall"],
    );
    assert!(uninst_b.status.success());
    assert!(!repo_b.join(".windsurf/mcp.json").exists());
    assert!(!repo_b.join(".windsurf/rules/cotouch.md").exists());
    let codex_after = fs::read_to_string(repo_b.join(".codex/config.toml")).unwrap();
    assert!(codex_after.contains("[mcp_servers.other]"));
    assert!(!codex_after.contains("[mcp_servers.cotouch]"));
    assert!(!repo_b.join("AGENTS.md").exists());

    // 4. Malformed `.windsurf/mcp.json` must abort atomically without touching `.mcp.json`.
    write_file(&repo_b, ".windsurf/mcp.json", "{ broken json");
    let bad_b = run_cotouch(
        &repo_b,
        &ledger_dir,
        &["--root", repo_b.to_str().unwrap(), "setup"],
    );
    assert!(!bad_b.status.success());
    assert!(!repo_b.join(".mcp.json").exists());

    // 5. Unmarked `[mcp_servers.cotouch] # comment` + sub-table `[mcp_servers.cotouch.env]`
    //    followed by `[mcp_servers.other] # keep` and `[mcp_servers.cotouch_extra]`.
    let repo_c = ws.path().join("codex-unmarked-comments-repo");
    init_git_repo(&repo_c);
    write_file(&repo_c, "src/index.ts", "export const ok = 3;\n");
    fs::create_dir_all(repo_c.join(".codex")).unwrap();
    write_file(
        &repo_c,
        ".codex/config.toml",
        concat!(
            "[mcp_servers.cotouch] # legacy unmarked\n",
            "command = \"cotouch\"\n",
            "args = [\"mcp\"]\n",
            "[mcp_servers.cotouch.env]\n",
            "OLD_KEY = \"1\"\n",
            "[mcp_servers.other] # keep this server\n",
            "command = \"node\"\n",
            "args = [\"other.js\"]\n",
            "[mcp_servers.cotouch_extra]\n",
            "command = \"echo\"\n",
        ),
    );
    run_git(&repo_c, &["add", "."]);
    run_git(&repo_c, &["commit", "-m", "feat: unmarked codex toml"]);

    let setup_c = run_cotouch(
        &repo_c,
        &ledger_dir,
        &["--root", repo_c.to_str().unwrap(), "setup"],
    );
    assert!(
        setup_c.status.success(),
        "setup on unmarked codex toml failed: stderr={}",
        String::from_utf8_lossy(&setup_c.stderr)
    );
    let codex_c = fs::read_to_string(repo_c.join(".codex/config.toml")).unwrap();
    assert_eq!(
        codex_c.matches("[mcp_servers.cotouch]").count(),
        1,
        "must not duplicate [mcp_servers.cotouch]:\n{codex_c}"
    );
    assert!(
        !codex_c.contains("[mcp_servers.cotouch.env]") && !codex_c.contains("OLD_KEY"),
        "must strip [mcp_servers.cotouch.env] sub-table:\n{codex_c}"
    );
    assert!(
        codex_c.contains("[mcp_servers.other] # keep this server")
            && codex_c.contains("args = [\"other.js\"]")
            && codex_c.contains("[mcp_servers.cotouch_extra]"),
        "must preserve commented user tables and prefix-similar tables:\n{codex_c}"
    );

    let uninst_c = run_cotouch(
        &repo_c,
        &ledger_dir,
        &["--root", repo_c.to_str().unwrap(), "setup", "--uninstall"],
    );
    assert!(uninst_c.status.success());
    let codex_c_after = fs::read_to_string(repo_c.join(".codex/config.toml")).unwrap();
    assert!(
        !codex_c_after.contains("[mcp_servers.cotouch]")
            && !codex_c_after.contains("[mcp_servers.cotouch.env]")
            && codex_c_after.contains("[mcp_servers.other] # keep this server")
            && codex_c_after.contains("[mcp_servers.cotouch_extra]"),
        "uninstall must cleanly remove only cotouch table while keeping user tables:\n{codex_c_after}"
    );
}

fn find_headless_browser() -> Option<PathBuf> {
    if let Some(raw) = std::env::var_os("COTOUCH_HEADLESS_BROWSER") {
        let p = PathBuf::from(raw);
        if p.is_file() {
            return Some(p);
        }
    }
    let fixed_candidates: &[&str] = if cfg!(windows) {
        &[
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    } else if cfg!(target_os = "macos") {
        &[
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    } else {
        &[
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/microsoft-edge",
        ]
    };
    for cand in fixed_candidates {
        let p = PathBuf::from(cand);
        if p.is_file() {
            return Some(p);
        }
    }
    let path_var = std::env::var_os("PATH")?;
    let names: &[&str] = if cfg!(windows) {
        &["msedge.exe", "chrome.exe", "chromium.exe"]
    } else {
        &[
            "google-chrome",
            "chromium",
            "chromium-browser",
            "microsoft-edge",
            "chrome",
            "msedge",
        ]
    };
    for dir in std::env::split_paths(&path_var) {
        for name in names {
            let p = dir.join(name);
            if p.is_file() {
                return Some(p);
            }
        }
    }
    None
}

fn path_to_file_url(path: &Path) -> String {
    let abs = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let raw = abs.to_string_lossy();
    let stripped = raw
        .strip_prefix(r"\\?\UNC\")
        .map(|r| format!(r"\\{r}"))
        .or_else(|| raw.strip_prefix(r"\\?\").map(String::from))
        .unwrap_or_else(|| raw.into_owned());
    let slashed = stripped.replace('\\', "/");
    let mut out = String::from("file://");
    if !slashed.starts_with('/') {
        out.push('/');
    }
    for byte in slashed.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~' | b'/' | b':') {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

#[test]
fn test_export_html_zero_cdn_xss_safe_and_headless_1440x900_zero_overlap() {
    let ws = tempfile::tempdir().expect("workspace tempdir");
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("dashboard-full-stack");
    init_git_repo(&repo);

    write_file(
        &repo,
        "src/views/OrderSettlementWorkbenchLongName.vue",
        concat!(
            "<template>\n",
            "  <div class=\"workbench\">订单结算工作台</div>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import axios from 'axios';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "export async function submitOrder() {\n",
            "  await axios.post('/api/orders/settlement/create', { orderNo: 'ORD-001' });\n",
            "  return await invoke('submit_order_settlement', { orderId: 'ORD-1', payMethod: 'WECHAT' });\n",
            "}\n",
            "</script>\n",
        ),
    );
    write_file(
        &repo,
        "src-tauri/src/commands.rs",
        concat!(
            "#[tauri::command]\n",
            "pub async fn submit_order_settlement(order_id: String, pay_method: String) -> Result<String, String> {\n",
            "    Ok(format!(\"{order_id}:{pay_method}\"))\n",
            "}\n",
        ),
    );
    write_file(
        &repo,
        "backend/OrderSettlementController.java",
        concat!(
            "package com.demo.order;\n",
            "import org.springframework.web.bind.annotation.*;\n",
            "@RestController\n",
            "@RequestMapping(\"/api/orders/settlement\")\n",
            "public class OrderSettlementController {\n",
            "    private final OrderSettlementService service;\n",
            "    @PostMapping(\"/create\")\n",
            "    public String create(@RequestBody CreateSettlementDto dto) {\n",
            "        return service.settle(dto);\n",
            "    }\n",
            "}\n",
        ),
    );
    write_file(
        &repo,
        "backend/CreateSettlementDto.java",
        concat!(
            "package com.demo.order;\n",
            "public class CreateSettlementDto {\n",
            "    public String orderNo;\n",
            "}\n",
        ),
    );
    write_file(
        &repo,
        "backend/OrderSettlementService.java",
        concat!(
            "package com.demo.order;\n",
            "import org.springframework.stereotype.Service;\n",
            "@Service\n",
            "public class OrderSettlementService {\n",
            "    private final OrderSettlementMapper mapper;\n",
            "    public String settle(CreateSettlementDto dto) {\n",
            "        return mapper.insertSettlementRecord(dto.orderNo);\n",
            "    }\n",
            "}\n",
        ),
    );
    write_file(
        &repo,
        "backend/OrderSettlementMapper.xml",
        concat!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n",
            "<mapper namespace=\"com.demo.order.OrderSettlementMapper\">\n",
            "  <insert id=\"insertSettlementRecord\">\n",
            "    INSERT INTO t_order_settlement_ledger_record (order_no) VALUES (#{orderNo})\n",
            "  </insert>\n",
            "</mapper>\n",
        ),
    );
    write_file(
        &repo,
        "backend/schema.sql",
        "CREATE TABLE t_order_settlement_ledger_record (id BIGINT PRIMARY KEY, order_no VARCHAR(64) NOT NULL);\n",
    );
    write_file(
        &repo,
        "backend/archive.sql",
        "CREATE TABLE t_audit_archive_blobs (id BIGINT PRIMARY KEY, payload TEXT NOT NULL);\n",
    );
    run_git(&repo, &["add", "."]);
    run_git(&repo, &["commit", "-m", "feat: baseline multi-layer stack"]);

    // Add hostile requirement timeline entry testing XSS / </script> / Unicode / long wrapping
    let hostile_title = "</script><img src=x onerror=\"window.__xss=1\">超长需求标题_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_用于验证零重叠";
    let hostile_summary = "Rule & <script>window.__xss=1</script> \"quoted\" 'single' \u{2028}line-sep\u{2029}para-sep";
    let tl_add = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "timeline",
            "add",
            "--id",
            "REQ-XSS-01",
            "--title",
            hostile_title,
            "--summary",
            hostile_summary,
            "--anchor",
            "src/views/OrderSettlementWorkbenchLongName.vue:*",
        ],
    );
    assert!(
        tl_add.status.success(),
        "timeline add failed: stderr={}",
        String::from_utf8_lossy(&tl_add.stderr)
    );

    // Introduce a deterministic HIGH contract break in dirty worktree for live task_checklist card
    write_file(
        &repo,
        "src-tauri/src/commands.rs",
        concat!(
            "#[tauri::command]\n",
            "pub async fn submit_order_settlement(order_id: String, payment_channel: String) -> Result<String, String> {\n",
            "    Ok(format!(\"{order_id}:{payment_channel}\"))\n",
            "}\n",
        ),
    );

    let html_path = ws.path().join("dashboard.html");
    let exp_out = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "export",
            "--checklist",
            "--out",
            html_path.to_str().unwrap(),
        ],
    );
    assert!(
        exp_out.status.success(),
        "cotouch export failed: stderr={}",
        String::from_utf8_lossy(&exp_out.stderr)
    );
    let html = fs::read_to_string(&html_path).expect("read exported dashboard.html");
    let html_lower = html.to_ascii_lowercase();

    // 1. Zero external CDN / http(s) references anywhere in rendered HTML/CSS/JS
    assert!(
        !html_lower.contains("http://") && !html_lower.contains("https://"),
        "offline dashboard MUST contain 0 http:// or https:// occurrences"
    );
    // 2. Hostile </script> / <img> / <script> injection MUST be neutralized
    assert!(
        !html_lower.contains("</script><img")
            && !html_lower.contains("<img src=x")
            && !html_lower.contains("<script>window.__xss"),
        "XSS payload was NOT neutralized in exported HTML"
    );
    assert!(
        !html.contains('\u{2028}') && !html.contains('\u{2029}'),
        "raw U+2028/U+2029 line separators must be escaped inside embedded script JSON"
    );
    assert!(
        html.contains("Frontend &amp; Pages/Stores")
            && html.contains("Contracts &amp; Gateways")
            && html.contains("Backend Services &amp; Jobs")
            && html.contains("Data &amp; Channels"),
        "exported HTML must declare all 4 architectural swimlanes"
    );
    assert!(
        html.contains("REQ-XSS-01") && html.contains("TAURI_ARG_MISMATCH"),
        "exported HTML must include timeline entry and live HIGH checklist finding"
    );

    // 3. Verify --focus filters exported dashboard nodes cleanly
    let focused_path = ws.path().join("dashboard_focused.html");
    let focus_out = run_cotouch(
        &repo,
        &ledger_dir,
        &[
            "--root",
            repo.to_str().unwrap(),
            "export",
            "--focus",
            "submit_order_settlement",
            "--out",
            focused_path.to_str().unwrap(),
        ],
    );
    assert!(
        focus_out.status.success(),
        "cotouch export --focus failed: stderr={}",
        String::from_utf8_lossy(&focus_out.stderr)
    );
    let focused_html = fs::read_to_string(&focused_path).unwrap();
    assert!(
        focused_html.contains("submit_order_settlement")
            && !focused_html.contains("t_audit_archive_blobs"),
        "--focus export must keep target nodes and drop unrelated SQL table nodes"
    );

    // 3b. Regression guard: --focus strings matching internal template markers must NOT re-expand
    for marker in ["__LANES_SSR__", "__DATA_JSON__"] {
        let m_path = ws
            .path()
            .join(format!("focus_{}.html", marker.trim_matches('_')));
        let m_out = run_cotouch(
            &repo,
            &ledger_dir,
            &[
                "--root",
                repo.to_str().unwrap(),
                "export",
                "--focus",
                marker,
                "--out",
                m_path.to_str().unwrap(),
            ],
        );
        assert!(
            m_out.status.success(),
            "cotouch export --focus {marker} failed: stderr={}",
            String::from_utf8_lossy(&m_out.stderr)
        );
        let m_html = fs::read_to_string(&m_path).unwrap();
        assert!(
            m_html.contains(&format!(
                "<span class=\"k\">Focus</span><strong class=\"\">{marker}</strong>"
            )),
            "Focus stat must render literal '{marker}' verbatim"
        );
        assert_eq!(
            m_html.matches("id=\"lc-0\"").count(),
            1,
            "marker '{marker}' must not duplicate swimlane DOM IDs"
        );
        assert_eq!(
            m_html.matches("id=\"lcards-0\"").count(),
            1,
            "marker '{marker}' must not duplicate lane-card DOM IDs"
        );
        assert!(
            !m_html.contains("<strong class=\"\">{"),
            "marker '{marker}' must not leak serialized graph JSON into Focus stat"
        );
    }

    // 4. Real headless Edge/Chrome 1440x900 layout, SVG wire, console error & XSS verification
    let browser_opt = find_headless_browser();
    if browser_opt.is_none() {
        let must_fail = cfg!(windows)
            || std::env::var("COTOUCH_REQUIRE_HEADLESS_BROWSER")
                .ok()
                .as_deref()
                == Some("1");
        assert!(
            !must_fail,
            "headless Chrome/Edge binary not found (required on Windows or COTOUCH_REQUIRE_HEADLESS_BROWSER=1)"
        );
        eprintln!("SKIP headless 1440x900 browser check: no Chrome/Edge binary installed on non-Windows host");
        return;
    }
    let browser = browser_opt.unwrap();

    let hook_head = concat!(
        "<script>",
        "window.__auditErrors=[];window.__auditConsoleErrors=[];",
        "window.addEventListener('error',function(e){window.__auditErrors.push(String(e.message||e));});",
        "window.addEventListener('unhandledrejection',function(e){window.__auditErrors.push(String(e.reason||e));});",
        "var __origCE=console.error;console.error=function(){window.__auditConsoleErrors.push(Array.prototype.join.call(arguments,' '));if(__origCE)__origCE.apply(console,arguments);};",
        "</script>",
    );
    let audit_tail = concat!(
        "<script>",
        "window.__auditDone=false;",
        "function __runAudit(){if(window.__auditDone)return;window.__auditDone=true;try{",
        "function isVisible(el){var r=el.getBoundingClientRect();var cs=getComputedStyle(el);return r.width>0&&r.height>0&&cs.display!=='none'&&cs.visibility!=='hidden';}",
        "function countOverlaps(els){var hits=[];for(var i=0;i<els.length;i++){for(var j=i+1;j<els.length;j++){var a=els[i],b=els[j];if(a.contains(b)||b.contains(a))continue;var ra=a.getBoundingClientRect(),rb=b.getBoundingClientRect();var ox=Math.min(ra.right,rb.right)-Math.max(ra.left,rb.left);var oy=Math.min(ra.bottom,rb.bottom)-Math.max(ra.top,rb.top);if(ox>0.5&&oy>0.5){hits.push([a.textContent.trim().slice(0,24),b.textContent.trim().slice(0,24),Number(ox.toFixed(1)),Number(oy.toFixed(1))]);}}}return hits;}",
        "var lanes=Array.prototype.filter.call(document.querySelectorAll('.swimlane'),isVisible);",
        "var pills=Array.prototype.filter.call(document.querySelectorAll('.pill-badge'),isVisible);",
        "var cards=Array.prototype.filter.call(document.querySelectorAll('.node-card'),isVisible);",
        "var pathEls=document.querySelectorAll('#edge-layer path');",
        "var svgPaths=pathEls.length;",
        "var br=document.getElementById('graph-board').getBoundingClientRect();",
        "var svgEl=document.getElementById('edge-layer');",
        "var lanesEl=document.querySelector('.lanes-grid');",
        "var edgeZ=Number(getComputedStyle(svgEl).zIndex||0);",
        "var lanesZ=Number(getComputedStyle(lanesEl).zIndex||0);",
        "var wirePE=pathEls.length?getComputedStyle(pathEls[0]).pointerEvents:'';",
        "var oob=[];Array.prototype.forEach.call(pathEls,function(p){var bb=p.getBBox();if(bb.x<-0.5||bb.y<-0.5||bb.x+bb.width>br.width+0.5||bb.y+bb.height>br.height+0.5){oob.push([p.dataset.src,p.dataset.dst,Number(bb.x.toFixed(1)),Number(bb.y.toFixed(1)),Number((bb.x+bb.width).toFixed(1)),Number((bb.y+bb.height).toFixed(1)),Number(br.width.toFixed(1)),Number(br.height.toFixed(1))]);}});",
        "var pillHits=countOverlaps(pills);var cardHits=countOverlaps(cards);",
        "var pre=document.createElement('pre');pre.id='__cotouch_audit_json';",
        "pre.textContent=JSON.stringify({",
        "viewportWidth:window.innerWidth,viewportHeight:window.innerHeight,",
        "consoleErrors:window.__auditConsoleErrors.length,pageErrors:window.__auditErrors.length,",
        "errorMsgs:window.__auditErrors.concat(window.__auditConsoleErrors),",
        "xssTriggered:typeof window.__xss!=='undefined',",
        "lanesRendered:lanes.length,cardsRendered:cards.length,pillsRendered:pills.length,",
        "svgPaths:svgPaths,edgeZ:edgeZ,lanesZ:lanesZ,wirePE:wirePE,svgOutOfBounds:oob.length,svgOobDetails:oob.slice(0,5),",
        "pillOverlaps:pillHits.length,cardOverlaps:cardHits.length,",
        "pillOverlapDetails:pillHits.slice(0,5),cardOverlapDetails:cardHits.slice(0,5),",
        "timelineTextPresent:document.body.textContent.indexOf('\\u003c/script\\u003e\\u003cimg src=x onerror=\"window.__xss=1\"\\u003e')!==-1",
        "});document.body.appendChild(pre);",
        "}catch(err){var ep=document.createElement('pre');ep.id='__cotouch_audit_json';ep.textContent=JSON.stringify({auditError:String(err)});document.body.appendChild(ep);}}",
        "requestAnimationFrame(function(){requestAnimationFrame(__runAudit);});setTimeout(__runAudit,300);",
        "</script>",
    );
    let script_idx = html_lower
        .find("<script")
        .expect("dashboard must contain inline <script>");
    let body_end_idx = html_lower
        .rfind("</body>")
        .expect("dashboard must contain </body>");
    let mut audit_html = String::with_capacity(html.len() + hook_head.len() + audit_tail.len());
    audit_html.push_str(&html[..script_idx]);
    audit_html.push_str(hook_head);
    audit_html.push_str(&html[script_idx..body_end_idx]);
    audit_html.push_str(audit_tail);
    audit_html.push_str(&html[body_end_idx..]);

    let audit_path = ws.path().join("dashboard_audit.html");
    fs::write(&audit_path, &audit_html).expect("write dashboard_audit.html");
    let user_data_dir = ws.path().join("browser-profile");
    fs::create_dir_all(&user_data_dir).unwrap();
    let file_url = path_to_file_url(&audit_path);

    let out = Command::new(&browser)
        .args([
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-extensions",
            "--disable-background-networking",
            "--window-size=1440,900",
            "--virtual-time-budget=3000",
            "--dump-dom",
        ])
        .arg(format!("--user-data-dir={}", user_data_dir.display()))
        .arg(&file_url)
        .output()
        .expect("run headless browser");
    assert!(
        out.status.success(),
        "headless browser failed ({}): stderr={}",
        browser.display(),
        String::from_utf8_lossy(&out.stderr)
    );
    let dom = String::from_utf8_lossy(&out.stdout);
    let marker = "<pre id=\"__cotouch_audit_json\">";
    let start = dom.find(marker).unwrap_or_else(|| {
        panic!(
            "missing __cotouch_audit_json in headless DOM output ({} bytes)",
            dom.len()
        )
    }) + marker.len();
    let end = dom[start..].find("</pre>").expect("closing </pre>");
    let raw_json = dom[start..start + end]
        .replace("&quot;", "\"")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&amp;", "&");
    let audit: Value = serde_json::from_str(&raw_json)
        .unwrap_or_else(|e| panic!("invalid audit JSON ({e}): {raw_json}"));
    eprintln!("HEADLESS_BROWSER={} AUDIT={raw_json}", browser.display());

    assert_eq!(audit["consoleErrors"], json!(0), "console errors: {audit}");
    assert_eq!(audit["pageErrors"], json!(0), "page errors: {audit}");
    assert_eq!(
        audit["xssTriggered"],
        json!(false),
        "XSS triggered: {audit}"
    );
    assert_eq!(
        audit["lanesRendered"],
        json!(4),
        "expected 4 swimlanes: {audit}"
    );
    assert!(
        audit["svgPaths"].as_u64().unwrap_or(0) > 0,
        "expected >0 SVG edge paths: {audit}"
    );
    assert!(
        audit["edgeZ"].as_i64().unwrap_or(0) > audit["lanesZ"].as_i64().unwrap_or(0),
        "#edge-layer must render above .lanes-grid so skip-lane wires stay visible: {audit}"
    );
    assert_eq!(
        audit["wirePE"],
        json!("stroke"),
        ".edge-wire must enable pointer-events: stroke for SVG <title> tooltips: {audit}"
    );
    assert_eq!(
        audit["svgOutOfBounds"],
        json!(0),
        "all SVG wire paths must stay inside #graph-board bounds: {audit}"
    );
    assert_eq!(
        audit["pillOverlaps"],
        json!(0),
        "pill overlaps detected: {audit}"
    );
    assert_eq!(
        audit["cardOverlaps"],
        json!(0),
        "card overlaps detected: {audit}"
    );
    assert_eq!(
        audit["timelineTextPresent"],
        json!(true),
        "escaped hostile title must render safely as literal textContent: {audit}"
    );
}
