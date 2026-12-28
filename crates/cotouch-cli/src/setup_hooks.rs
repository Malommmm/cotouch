use std::fs;
use std::path::{Path, PathBuf};

use cotouch_core::slicer::slice_region;
use cotouch_core::{
    index_workspace, index_workspace_readonly, run_check, CheckOptions, CotouchError, Result,
};
use serde_json::{json, Map, Value};

use crate::format_check_report;

const PRE_COMMIT_BEGIN: &str = "# >>> cotouch pre-commit >>>";
const PRE_COMMIT_END: &str = "# <<< cotouch pre-commit <<<";

const CURSOR_ALWAYS_ON_RULE: &str = concat!(
    "---\n",
    "alwaysApply: true # always_on\n",
    "---\n",
    "For >300-line UI pages call `cotouch_slice` before reading whole files; before editing cross-layer APIs/DTOs/SQL/Tauri commands call `cotouch_brief`, and resolve `[!] HIGH` breaks in `[cotouch ledger]`.\n",
);

pub fn run_setup_demo() -> Result<String> {
    let sandbox = tempfile::tempdir()?;
    let root = sandbox.path();

    let vue_dir = root.join("src/views");
    let tauri_dir = root.join("src-tauri/src");
    fs::create_dir_all(&vue_dir)?;
    fs::create_dir_all(&tauri_dir)?;

    let vue_rel = "src/views/OrderDemo.vue";
    fs::write(
        root.join(vue_rel),
        concat!(
            "<template>\n",
            "  <el-dialog v-model=\"state.couponVisible\" title=\"订单优惠券核销\">\n",
            "    <button @click=\"confirmPay\">立即支付</button>\n",
            "  </el-dialog>\n",
            "</template>\n",
            "<script setup lang=\"ts\">\n",
            "import { reactive } from 'vue';\n",
            "import { invoke } from '@tauri-apps/api/core';\n",
            "const state = reactive({ couponVisible: false, couponCode: 'VIP20' });\n",
            "async function confirmPay() {\n",
            "  return await invoke('pay_order', { orderId: 'ORD-101', couponCode: state.couponCode });\n",
            "}\n",
            "</script>\n",
        ),
    )?;

    fs::write(
        tauri_dir.join("commands.rs"),
        concat!(
            "#[tauri::command]\n",
            "pub async fn pay_order(order_id: String, payment_channel: String) -> Result<String, String> {\n",
            "    Ok(format!(\"{order_id}:{payment_channel}\"))\n",
            "}\n",
        ),
    )?;

    let store = index_workspace_readonly(root, &[])?;
    let slice = slice_region(root, &store, vue_rel, Some("coupon"), 2)?;
    let report = run_check(
        root,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )?;

    let mut lines = Vec::new();
    lines.push("[cotouch demo] Zero-pollution temp sandbox walkthrough (0 files written to your repo)".to_string());
    lines.push(format!(
        "1. Giant-page slicer: {} ({} lines -> {} coupled lines sliced for '{}')",
        slice.file, slice.total_file_lines, slice.sliced_lines, slice.seed_region_id
    ));
    lines.push(format!(
        "2. Cross-layer contract check: HIGH={} | MEDIUM={}",
        report.high_count, report.medium_count
    ));
    for f in &report.findings {
        lines.push(format!(
            "   [{}] {} @ {}:L{}-L{} — {}",
            f.severity, f.code, f.target_file, f.start_line, f.end_line, f.message
        ));
    }
    lines.push("Next: run `cotouch setup` inside your project to enable IDE MCP, 4-line rule, and Git pre-commit guard.".to_string());
    Ok(lines.join("\n"))
}

pub fn run_setup_install(
    root: &Path,
    peers: &[(String, PathBuf)],
    strict_check: bool,
) -> Result<(String, i32)> {
    // Validate pre-existing JSON configs BEFORE mutating any workspace files so malformed
    // user files fail atomically with zero partial writes or data loss.
    let _ = load_existing_json_object(&root.join(".mcp.json"))?;
    let _ = load_existing_json_object(&root.join(".claude/settings.local.json"))?;

    let store = index_workspace(root, peers)?;

    let mcp_path = write_mcp_json(root, peers)?;
    let rule_path = write_cursor_rule(root)?;
    let claude_path = write_claude_hooks(root, peers)?;
    let hook_opt = write_git_pre_commit(root, peers)?;

    let mut lines = vec![
        format!("[cotouch setup] Indexed workspace at {}", root.display()),
        format!("  + MCP config: {}", mcp_path.display()),
        format!("  + 4-line always_on rule: {}", rule_path.display()),
        format!("  + Claude SessionStart/Stop hooks: {}", claude_path.display()),
    ];
    if let Some(hp) = hook_opt {
        lines.push(format!("  + Git pre-commit hook: {}", hp.display()));
    }

    let mut exit_code = 0;
    if strict_check {
        let report = run_check(
            root,
            &store,
            &CheckOptions {
                all: true,
                git_range: None,
            },
        )?;
        lines.push(format_check_report(&report, "setup --strict"));
        if report.high_count > 0 {
            eprintln!(
                "cotouch setup --strict: {} existing HIGH contract break(s) detected",
                report.high_count
            );
            exit_code = 1;
        }
    }

    Ok((lines.join("\n"), exit_code))
}

pub fn run_setup_uninstall(root: &Path) -> Result<String> {
    let mcp_path = root.join(".mcp.json");
    let claude_path = root.join(".claude/settings.local.json");
    let pre_mcp = if mcp_path.is_file() {
        Some(load_existing_json_object(&mcp_path)?)
    } else {
        None
    };
    let pre_claude = if claude_path.is_file() {
        Some(load_existing_json_object(&claude_path)?)
    } else {
        None
    };

    let mut removed = Vec::new();

    if let Some(git_dir) = resolve_git_dir(root) {
        let hook_path = git_dir.join("hooks/pre-commit");
        if hook_path.is_file() {
            let raw = fs::read_to_string(&hook_path)?;
            if let Some(cleaned) = strip_pre_commit_block(&raw) {
                let non_shebang = cleaned
                    .lines()
                    .map(str::trim)
                    .filter(|l| !l.is_empty() && !l.starts_with("#!"))
                    .count();
                if non_shebang == 0 {
                    fs::remove_file(&hook_path)?;
                } else {
                    fs::write(&hook_path, cleaned)?;
                }
                removed.push("pre-commit".to_string());
            }
        }
        for db_name in ["cotouch.sqlite", "cotouch.sqlite-wal", "cotouch.sqlite-shm"] {
            let db_file = git_dir.join(db_name);
            if db_file.is_file() {
                let _ = fs::remove_file(&db_file);
                if db_name == "cotouch.sqlite" {
                    removed.push(".git/cotouch.sqlite".to_string());
                }
            }
        }
    }

    if let Some(mut doc) = pre_mcp {
        let mut empty_file = false;
        if let Some(obj) = doc.as_object_mut() {
            if let Some(servers) = obj.get_mut("mcpServers").and_then(Value::as_object_mut) {
                servers.remove("cotouch");
                if servers.is_empty() {
                    obj.remove("mcpServers");
                }
            }
            empty_file = obj.is_empty();
        }
        if empty_file {
            fs::remove_file(&mcp_path)?;
        } else {
            fs::write(&mcp_path, format!("{}\n", serde_json::to_string_pretty(&doc)?))?;
        }
        removed.push(".mcp.json".to_string());
    }

    if let Some(mut doc) = pre_claude {
        let mut empty_doc = false;
        if let Some(obj) = doc.as_object_mut() {
            if let Some(hooks_obj) = obj.get_mut("hooks").and_then(Value::as_object_mut) {
                let _ = prune_cotouch_claude_stage(hooks_obj, "SessionStart");
                let _ = prune_cotouch_claude_stage(hooks_obj, "Stop");
                if hooks_obj.is_empty() {
                    obj.remove("hooks");
                }
            }
            empty_doc = obj.is_empty();
        }
        if empty_doc {
            fs::remove_file(&claude_path)?;
            remove_dir_if_empty(&root.join(".claude"));
        } else {
            fs::write(
                &claude_path,
                format!("{}\n", serde_json::to_string_pretty(&doc)?),
            )?;
        }
        removed.push(".claude/settings.local.json".to_string());
    }

    let rule_path = root.join(".cursor/rules/cotouch.mdc");
    if rule_path.is_file() {
        fs::remove_file(&rule_path)?;
        remove_dir_if_empty(&root.join(".cursor/rules"));
        remove_dir_if_empty(&root.join(".cursor"));
        removed.push(".cursor/rules/cotouch.mdc".to_string());
    }

    Ok(format!(
        "[cotouch setup --uninstall] Removed cotouch integrations: {}",
        if removed.is_empty() {
            "none present".to_string()
        } else {
            removed.join(", ")
        }
    ))
}

fn load_existing_json_object(path: &Path) -> Result<Value> {
    if !path.is_file() {
        return Ok(json!({}));
    }
    let raw = fs::read_to_string(path)?;
    if raw.trim().is_empty() {
        return Ok(json!({}));
    }
    let parsed: Value = serde_json::from_str(&raw).map_err(|e| {
        CotouchError::Message(format!(
            "refusing to overwrite malformed JSON in {}: {e}",
            path.display()
        ))
    })?;
    if !parsed.is_object() {
        return Err(CotouchError::Message(format!(
            "refusing to overwrite non-object JSON root in {}",
            path.display()
        )));
    }
    Ok(parsed)
}

fn shell_single_quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}

fn format_posix_peer_args(peers: &[(String, PathBuf)]) -> String {
    let mut out = String::new();
    for (alias, peer_dir) in peers {
        let posix_path = peer_dir.to_string_lossy().replace('\\', "/");
        let spec = format!("{alias}={posix_path}");
        out.push_str(" --peer ");
        out.push_str(&shell_single_quote(&spec));
    }
    out
}

fn write_mcp_json(root: &Path, peers: &[(String, PathBuf)]) -> Result<PathBuf> {
    let mcp_path = root.join(".mcp.json");
    let mut doc = load_existing_json_object(&mcp_path)?;
    let obj = doc.as_object_mut().expect("validated JSON object");
    let servers_val = obj.entry("mcpServers").or_insert_with(|| json!({}));
    let Some(servers_obj) = servers_val.as_object_mut() else {
        return Err(CotouchError::Message(format!(
            "refusing to overwrite non-object 'mcpServers' in {}",
            mcp_path.display()
        )));
    };

    let mut args = vec!["mcp".to_string()];
    for (alias, peer_dir) in peers {
        let posix_path = peer_dir.to_string_lossy().replace('\\', "/");
        args.push("--peer".to_string());
        args.push(format!("{alias}={posix_path}"));
    }
    servers_obj.insert(
        "cotouch".to_string(),
        json!({
            "command": "cotouch",
            "args": args,
        }),
    );

    fs::write(&mcp_path, format!("{}\n", serde_json::to_string_pretty(&doc)?))?;
    Ok(mcp_path)
}

fn write_cursor_rule(root: &Path) -> Result<PathBuf> {
    let rules_dir = root.join(".cursor/rules");
    fs::create_dir_all(&rules_dir)?;
    let rule_path = rules_dir.join("cotouch.mdc");
    fs::write(&rule_path, CURSOR_ALWAYS_ON_RULE)?;
    Ok(rule_path)
}

fn write_claude_hooks(root: &Path, peers: &[(String, PathBuf)]) -> Result<PathBuf> {
    let claude_dir = root.join(".claude");
    fs::create_dir_all(&claude_dir)?;
    let settings_path = claude_dir.join("settings.local.json");
    let mut doc = load_existing_json_object(&settings_path)?;
    let obj = doc.as_object_mut().expect("validated JSON object");
    let hooks_val = obj.entry("hooks").or_insert_with(|| json!({}));
    let Some(hooks_obj) = hooks_val.as_object_mut() else {
        return Err(CotouchError::Message(format!(
            "refusing to overwrite non-object 'hooks' in {}",
            settings_path.display()
        )));
    };

    let peer_flags = format_posix_peer_args(peers);
    let compact_cmd = format!("cotouch hook compact{peer_flags}");
    let stop_cmd = format!("cotouch hook stop{peer_flags}");

    upsert_claude_stage(
        hooks_obj,
        "SessionStart",
        json!({
            "matcher": "compact",
            "hooks": [{ "type": "command", "command": compact_cmd }]
        }),
        &settings_path,
    )?;
    upsert_claude_stage(
        hooks_obj,
        "Stop",
        json!({
            "matcher": "",
            "hooks": [{ "type": "command", "command": stop_cmd }]
        }),
        &settings_path,
    )?;

    fs::write(
        &settings_path,
        format!("{}\n", serde_json::to_string_pretty(&doc)?),
    )?;
    Ok(settings_path)
}

fn upsert_claude_stage(
    hooks_obj: &mut Map<String, Value>,
    stage: &str,
    entry: Value,
    settings_path: &Path,
) -> Result<()> {
    prune_cotouch_claude_stage(hooks_obj, stage).map_err(|_| {
        CotouchError::Message(format!(
            "refusing to overwrite non-array 'hooks.{stage}' in {}",
            settings_path.display()
        ))
    })?;
    let arr_val = hooks_obj.entry(stage.to_string()).or_insert_with(|| json!([]));
    let Some(arr) = arr_val.as_array_mut() else {
        return Err(CotouchError::Message(format!(
            "refusing to overwrite non-array 'hooks.{stage}' in {}",
            settings_path.display()
        )));
    };
    arr.push(entry);
    Ok(())
}

fn prune_cotouch_claude_stage(
    hooks_obj: &mut Map<String, Value>,
    stage: &str,
) -> std::result::Result<(), ()> {
    let mut remove_key = false;
    if let Some(val) = hooks_obj.get_mut(stage) {
        let Some(arr) = val.as_array_mut() else {
            return Err(());
        };
        arr.retain(|item| {
            !item
                .get("hooks")
                .and_then(Value::as_array)
                .is_some_and(|inner| {
                    inner.iter().any(|h| {
                        h.get("command")
                            .and_then(Value::as_str)
                            .is_some_and(|cmd| cmd.trim().starts_with("cotouch "))
                    })
                })
        });
        remove_key = arr.is_empty();
    }
    if remove_key {
        hooks_obj.remove(stage);
    }
    Ok(())
}

fn write_git_pre_commit(
    root: &Path,
    peers: &[(String, PathBuf)],
) -> Result<Option<PathBuf>> {
    let Some(git_dir) = resolve_git_dir(root) else {
        return Ok(None);
    };
    let hooks_dir = git_dir.join("hooks");
    fs::create_dir_all(&hooks_dir)?;
    let hook_path = hooks_dir.join("pre-commit");

    let peer_flags = format_posix_peer_args(peers);
    let managed_block = format!(
        "{PRE_COMMIT_BEGIN}\n_cotouch_prev_rc=$?\n[ \"$_cotouch_prev_rc\" -ne 0 ] && exit \"$_cotouch_prev_rc\"\nif command -v cotouch >/dev/null 2>&1; then cotouch check --strict{peer_flags} || exit $?; else echo \"[cotouch] binary not found on PATH; skipping pre-commit check\" >&2; fi\n{PRE_COMMIT_END}\n"
    );

    let final_script = if hook_path.is_file() {
        let existing = fs::read_to_string(&hook_path)?;
        let base = strip_pre_commit_block(&existing).unwrap_or(existing);
        if base.trim().is_empty() {
            format!("#!/usr/bin/env sh\n{managed_block}")
        } else if base.ends_with('\n') {
            format!("{base}{managed_block}")
        } else {
            format!("{base}\n{managed_block}")
        }
    } else {
        format!("#!/usr/bin/env sh\n{managed_block}")
    };

    fs::write(&hook_path, final_script)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Ok(meta) = fs::metadata(&hook_path) {
            let mut perms = meta.permissions();
            perms.set_mode(0o755);
            let _ = fs::set_permissions(&hook_path, perms);
        }
    }
    Ok(Some(hook_path))
}

fn strip_pre_commit_block(raw: &str) -> Option<String> {
    let start = raw.find(PRE_COMMIT_BEGIN)?;
    let end_marker = raw[start..].find(PRE_COMMIT_END)? + start + PRE_COMMIT_END.len();
    let mut out = String::with_capacity(raw.len());
    out.push_str(&raw[..start]);
    let rest = raw[end_marker..]
        .strip_prefix("\r\n")
        .or_else(|| raw[end_marker..].strip_prefix('\n'))
        .unwrap_or(&raw[end_marker..]);
    out.push_str(rest);
    Some(out)
}

pub fn resolve_git_dir(root: &Path) -> Option<PathBuf> {
    let dot_git = root.join(".git");
    if dot_git.is_dir() {
        return Some(dot_git);
    }
    if dot_git.is_file() {
        let raw = fs::read_to_string(&dot_git).ok()?;
        let gitdir = raw
            .lines()
            .find_map(|l| l.trim().strip_prefix("gitdir:"))?
            .trim();
        if !gitdir.is_empty() {
            let p = Path::new(gitdir);
            let resolved = if p.is_absolute() {
                p.to_path_buf()
            } else {
                root.join(p)
            };
            if resolved.is_dir() {
                return Some(resolved);
            }
        }
    }
    None
}

fn remove_dir_if_empty(dir: &Path) {
    if dir.is_dir()
        && fs::read_dir(dir)
            .ok()
            .is_some_and(|mut it| it.next().is_none())
    {
        let _ = fs::remove_dir(dir);
    }
}
