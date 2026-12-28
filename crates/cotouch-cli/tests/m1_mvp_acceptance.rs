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
    run_git(&repo, &["commit", "-m", "feat: baseline repo with legacy old.ts"]);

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
    run_git(&repo, &["commit", "-m", "refactor: update Order.vue invoke"]);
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
        &["--root", repo.to_str().unwrap(), "check", "--all", "--strict"],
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
    let vectors_path = repo_root.join("engine/cotouch/fingerprint_vectors.json");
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
        let parsed: Value =
            serde_json::from_slice(&fp_out.stdout).expect("valid fingerprint JSON");
        assert_eq!(parsed["expectedRels"], case["expectedRels"], "case {}", case["name"]);
        assert_eq!(parsed["files"], case["expectedRels"], "case {}", case["name"]);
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

    let setup_out = run_cotouch(&app, &ledger_dir, &["--root", app.to_str().unwrap(), "setup"]);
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
    assert!(
        fs::read_to_string(app.join(".git/hooks/pre-commit"))
            .unwrap()
            .contains("cotouch check --strict")
    );
    let claude_cfg: Value =
        serde_json::from_str(&fs::read_to_string(app.join(".claude/settings.local.json")).unwrap())
            .unwrap();
    assert!(claude_cfg["hooks"]["SessionStart"].is_array());
    assert!(claude_cfg["hooks"]["Stop"].is_array());

    // Verify `status` has NO `--ack` flag, while `status`, `slice`, `brief`, `hook compact`, `timeline bind/list`, and `--mesh-registry` work cleanly
    let status_ack = run_cotouch(&app, &ledger_dir, &["--root", app.to_str().unwrap(), "status", "--ack"]);
    assert!(
        !status_ack.status.success(),
        "cotouch status MUST reject removed --ack bureaucracy flag"
    );
    let status_ok = run_cotouch(&app, &ledger_dir, &["--root", app.to_str().unwrap(), "status"]);
    assert!(status_ok.status.success());

    let slice_cli = run_cotouch(
        &app,
        &ledger_dir,
        &["--root", app.to_str().unwrap(), "slice", "src/views/Coupon.vue:coupon"],
    );
    assert!(
        slice_cli.status.success()
            && String::from_utf8_lossy(&slice_cli.stdout).contains("# Page Skeleton: src/views/Coupon.vue")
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
    assert!(
        !html_lower.contains("http://") && !html_lower.contains("https://"),
        "exported HTML dashboard MUST be 100% offline with 0 external http(s) CDN links"
    );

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

    // 4. Verify packaging manifests (`pyproject.v5.toml` & `npm/cotouch/bin/cotouch.js`)
    let pyproj_v5 = fs::read_to_string(manifest_dir.join("pyproject.v5.toml"))
        .expect("pyproject.v5.toml must exist");
    assert!(pyproj_v5.contains("bindings = \"bin\"") && pyproj_v5.contains("version = \"5.0.0\""));

    let npm_launcher = repo_root.join("npm/cotouch/bin/cotouch.js");
    assert!(npm_launcher.is_file(), "npm/cotouch/bin/cotouch.js must exist");
    let launcher_src = fs::read_to_string(&npm_launcher).unwrap();
    assert!(
        !launcher_src.contains("http://") && !launcher_src.contains("https://") && !launcher_src.contains("fetch("),
        "npm launcher must be 100% offline with 0 network download logic"
    );
    let node_ver = Command::new("node")
        .arg(&npm_launcher)
        .arg("--version")
        .env("COTOUCH_BINARY_PATH", cotouch_bin())
        .output()
        .expect("run node npm launcher");
    assert!(
        node_ver.status.success()
            && String::from_utf8_lossy(&node_ver.stdout).contains("5.0.0"),
        "npm launcher must forward args to cotouch binary: stdout={} stderr={}",
        String::from_utf8_lossy(&node_ver.stdout),
        String::from_utf8_lossy(&node_ver.stderr)
    );
}
