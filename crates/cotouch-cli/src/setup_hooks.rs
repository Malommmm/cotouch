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
const CODEX_TOML_BEGIN: &str = "# >>> cotouch mcp >>>";
const CODEX_TOML_END: &str = "# <<< cotouch mcp <<<";
const AGENTS_MD_BEGIN: &str = "<!-- >>> cotouch rules >>> -->";
const AGENTS_MD_END: &str = "<!-- <<< cotouch rules <<< -->";

const ALWAYS_ON_RULE_BODY: &str = "For >300-line UI pages call `cotouch_slice` before reading whole files; before editing cross-layer APIs/DTOs/SQL/Tauri commands call `cotouch_brief`, and resolve `[!] HIGH` breaks in `[cotouch ledger]`.";

const CURSOR_ALWAYS_ON_RULE: &str = concat!(
    "---\n",
    "alwaysApply: true # always_on\n",
    "---\n",
    "For >300-line UI pages call `cotouch_slice` before reading whole files; before editing cross-layer APIs/DTOs/SQL/Tauri commands call `cotouch_brief`, and resolve `[!] HIGH` breaks in `[cotouch ledger]`.\n",
);

const WINDSURF_ALWAYS_ON_RULE: &str = concat!(
    "---\n",
    "trigger: always_on\n",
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
    lines.push(
        "[cotouch demo] Zero-pollution temp sandbox walkthrough (0 files written to your repo)"
            .to_string(),
    );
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
    let has_cursor = root.join(".cursor").is_dir();
    let has_windsurf = root.join(".windsurf").is_dir();
    let has_codex = root.join(".codex").is_dir();
    let has_claude = root.join(".claude").is_dir();
    let has_agents_md = root.join("AGENTS.md").is_file();
    let any_specific = has_cursor || has_windsurf || has_codex || has_claude || has_agents_md;

    let write_cursor_rule_flag = has_cursor || !any_specific;
    let write_cursor_mcp_flag = has_cursor;
    let write_windsurf_flag = has_windsurf;
    let write_codex_flag = has_codex;
    let write_agents_flag = has_codex || has_agents_md;
    let write_claude_flag = has_claude || !any_specific;

    // Validate ALL target pre-existing JSON configs BEFORE mutating any workspace files so
    // malformed user files fail atomically with zero partial writes or data loss.
    let _ = load_existing_json_object(&root.join(".mcp.json"))?;
    if write_claude_flag {
        let _ = load_existing_json_object(&root.join(".claude/settings.local.json"))?;
    }
    if write_cursor_mcp_flag {
        let _ = load_existing_json_object(&root.join(".cursor/mcp.json"))?;
    }
    if write_windsurf_flag {
        let _ = load_existing_json_object(&root.join(".windsurf/mcp.json"))?;
    }

    let store = index_workspace(root, peers)?;

    let mcp_path = write_mcp_json_at(&root.join(".mcp.json"), peers)?;
    let mut lines = vec![
        format!("[cotouch setup] Indexed workspace at {}", root.display()),
        format!("  + MCP config: {}", mcp_path.display()),
    ];

    if write_cursor_mcp_flag {
        let cur_mcp = write_mcp_json_at(&root.join(".cursor/mcp.json"), peers)?;
        lines.push(format!("  + Cursor MCP config: {}", cur_mcp.display()));
    }
    if write_cursor_rule_flag {
        let rule_path = write_cursor_rule(root)?;
        lines.push(format!(
            "  + 4-line always_on rule: {}",
            rule_path.display()
        ));
    }
    if write_windsurf_flag {
        let ws_mcp = write_mcp_json_at(&root.join(".windsurf/mcp.json"), peers)?;
        let ws_rule = write_windsurf_rule(root)?;
        lines.push(format!("  + Windsurf MCP config: {}", ws_mcp.display()));
        lines.push(format!(
            "  + Windsurf always_on rule: {}",
            ws_rule.display()
        ));
    }
    if write_codex_flag {
        let codex_path = write_codex_config(root, peers)?;
        lines.push(format!("  + Codex MCP config: {}", codex_path.display()));
    }
    if write_agents_flag {
        let agents_path = write_agents_md_block(root)?;
        lines.push(format!(
            "  + AGENTS.md rule block: {}",
            agents_path.display()
        ));
    }
    if write_claude_flag {
        let claude_path = write_claude_hooks(root, peers)?;
        lines.push(format!(
            "  + Claude SessionStart/Stop hooks: {}",
            claude_path.display()
        ));
    }
    if let Some(hp) = write_git_pre_commit(root, peers)? {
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
    let cursor_mcp_path = root.join(".cursor/mcp.json");
    let windsurf_mcp_path = root.join(".windsurf/mcp.json");
    let claude_path = root.join(".claude/settings.local.json");

    let pre_mcp = load_if_exists(&mcp_path)?;
    let pre_cursor_mcp = load_if_exists(&cursor_mcp_path)?;
    let pre_windsurf_mcp = load_if_exists(&windsurf_mcp_path)?;
    let pre_claude = load_if_exists(&claude_path)?;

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

    if let Some(doc) = pre_mcp {
        if prune_mcp_json_at(&mcp_path, doc)? {
            removed.push(".mcp.json".to_string());
        }
    }
    if let Some(doc) = pre_cursor_mcp {
        if prune_mcp_json_at(&cursor_mcp_path, doc)? {
            remove_dir_if_empty(&root.join(".cursor"));
            removed.push(".cursor/mcp.json".to_string());
        }
    }
    if let Some(doc) = pre_windsurf_mcp {
        if prune_mcp_json_at(&windsurf_mcp_path, doc)? {
            remove_dir_if_empty(&root.join(".windsurf"));
            removed.push(".windsurf/mcp.json".to_string());
        }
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

    let ws_rule_path = root.join(".windsurf/rules/cotouch.md");
    if ws_rule_path.is_file() {
        fs::remove_file(&ws_rule_path)?;
        remove_dir_if_empty(&root.join(".windsurf/rules"));
        remove_dir_if_empty(&root.join(".windsurf"));
        removed.push(".windsurf/rules/cotouch.md".to_string());
    }

    if prune_codex_config(root)? {
        removed.push(".codex/config.toml".to_string());
    }
    if prune_agents_md_block(root)? {
        removed.push("AGENTS.md".to_string());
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

fn load_if_exists(path: &Path) -> Result<Option<Value>> {
    if path.is_file() {
        Ok(Some(load_existing_json_object(path)?))
    } else {
        Ok(None)
    }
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

fn write_mcp_json_at(mcp_path: &Path, peers: &[(String, PathBuf)]) -> Result<PathBuf> {
    if let Some(parent) = mcp_path.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent)?;
    }
    let mut doc = load_existing_json_object(mcp_path)?;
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

    fs::write(
        mcp_path,
        format!("{}\n", serde_json::to_string_pretty(&doc)?),
    )?;
    Ok(mcp_path.to_path_buf())
}

fn prune_mcp_json_at(mcp_path: &Path, mut doc: Value) -> Result<bool> {
    let mut changed = false;
    let mut empty_file = false;
    if let Some(obj) = doc.as_object_mut() {
        if let Some(servers) = obj.get_mut("mcpServers").and_then(Value::as_object_mut) {
            if servers.remove("cotouch").is_some() {
                changed = true;
            }
            if servers.is_empty() {
                obj.remove("mcpServers");
            }
        }
        empty_file = obj.is_empty();
    }
    if !changed {
        return Ok(false);
    }
    if empty_file {
        fs::remove_file(mcp_path)?;
    } else {
        fs::write(
            mcp_path,
            format!("{}\n", serde_json::to_string_pretty(&doc)?),
        )?;
    }
    Ok(true)
}

fn write_cursor_rule(root: &Path) -> Result<PathBuf> {
    let rules_dir = root.join(".cursor/rules");
    fs::create_dir_all(&rules_dir)?;
    let rule_path = rules_dir.join("cotouch.mdc");
    fs::write(&rule_path, CURSOR_ALWAYS_ON_RULE)?;
    Ok(rule_path)
}

fn write_windsurf_rule(root: &Path) -> Result<PathBuf> {
    let rules_dir = root.join(".windsurf/rules");
    fs::create_dir_all(&rules_dir)?;
    let rule_path = rules_dir.join("cotouch.md");
    fs::write(&rule_path, WINDSURF_ALWAYS_ON_RULE)?;
    Ok(rule_path)
}

fn escape_toml_basic_string(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
    out
}

fn write_codex_config(root: &Path, peers: &[(String, PathBuf)]) -> Result<PathBuf> {
    let codex_dir = root.join(".codex");
    fs::create_dir_all(&codex_dir)?;
    let cfg_path = codex_dir.join("config.toml");

    let mut args = vec!["\"mcp\"".to_string()];
    for (alias, peer_dir) in peers {
        let posix_path = peer_dir.to_string_lossy().replace('\\', "/");
        args.push("\"--peer\"".to_string());
        args.push(format!(
            "\"{}\"",
            escape_toml_basic_string(&format!("{alias}={posix_path}"))
        ));
    }
    let block = format!(
        "{CODEX_TOML_BEGIN}\n[mcp_servers.cotouch]\ncommand = \"cotouch\"\nargs = [{}]\n{CODEX_TOML_END}\n",
        args.join(", ")
    );

    let existing = if cfg_path.is_file() {
        fs::read_to_string(&cfg_path)?
    } else {
        String::new()
    };
    let base = strip_codex_cotouch_section(&existing).unwrap_or(existing);
    let trimmed_base = base.trim_end_matches(['\r', '\n']);
    let next = if trimmed_base.is_empty() {
        block
    } else {
        format!("{trimmed_base}\n\n{block}")
    };
    fs::write(&cfg_path, next)?;
    Ok(cfg_path)
}

fn prune_codex_config(root: &Path) -> Result<bool> {
    let cfg_path = root.join(".codex/config.toml");
    if !cfg_path.is_file() {
        return Ok(false);
    }
    let existing = fs::read_to_string(&cfg_path)?;
    let Some(cleaned) = strip_codex_cotouch_section(&existing) else {
        return Ok(false);
    };
    let normalized = cleaned.trim();
    if normalized.is_empty() {
        fs::remove_file(&cfg_path)?;
        remove_dir_if_empty(&root.join(".codex"));
    } else {
        fs::write(&cfg_path, format!("{normalized}\n"))?;
    }
    Ok(true)
}

fn strip_codex_cotouch_section(raw: &str) -> Option<String> {
    let mut removed = false;
    let working = match strip_marked_block(raw, CODEX_TOML_BEGIN, CODEX_TOML_END) {
        Some(stripped) => {
            removed = true;
            stripped
        }
        None => raw.to_string(),
    };
    let mut out = Vec::new();
    let mut skipping = false;
    for line in working.lines() {
        if let Some(header) = parse_toml_table_header(line) {
            if is_codex_cotouch_header(&header) {
                skipping = true;
                removed = true;
                continue;
            }
            skipping = false;
        }
        if !skipping {
            out.push(line);
        }
    }
    removed.then(|| out.join("\n"))
}

fn strip_toml_inline_comment(line: &str) -> &str {
    let mut in_dq = false;
    let mut in_sq = false;
    let mut escaped = false;
    for (idx, ch) in line.char_indices() {
        if escaped {
            escaped = false;
            continue;
        }
        if in_dq && ch == '\\' {
            escaped = true;
        } else if ch == '"' && !in_sq {
            in_dq = !in_dq;
        } else if ch == '\'' && !in_dq {
            in_sq = !in_sq;
        } else if ch == '#' && !in_dq && !in_sq {
            return &line[..idx];
        }
    }
    line
}

fn parse_toml_table_header(line: &str) -> Option<String> {
    let no_comment = strip_toml_inline_comment(line).trim();
    if let Some(inner) = no_comment
        .strip_prefix("[[")
        .and_then(|s| s.strip_suffix("]]"))
    {
        return Some(inner.trim().to_string());
    }
    if let Some(inner) = no_comment
        .strip_prefix('[')
        .and_then(|s| s.strip_suffix(']'))
    {
        return Some(inner.trim().to_string());
    }
    None
}

fn is_codex_cotouch_header(header: &str) -> bool {
    let compact: String = header.chars().filter(|c| !c.is_whitespace()).collect();
    compact == "mcp_servers.cotouch" || compact.starts_with("mcp_servers.cotouch.")
}

fn write_agents_md_block(root: &Path) -> Result<PathBuf> {
    let path = root.join("AGENTS.md");
    let block = format!("{AGENTS_MD_BEGIN}\n{ALWAYS_ON_RULE_BODY}\n{AGENTS_MD_END}\n");
    let existing = if path.is_file() {
        fs::read_to_string(&path)?
    } else {
        String::new()
    };
    let base = strip_marked_block(&existing, AGENTS_MD_BEGIN, AGENTS_MD_END).unwrap_or(existing);
    let trimmed_base = base.trim_end_matches(['\r', '\n']);
    let next = if trimmed_base.is_empty() {
        block
    } else {
        format!("{trimmed_base}\n\n{block}")
    };
    fs::write(&path, next)?;
    Ok(path)
}

fn prune_agents_md_block(root: &Path) -> Result<bool> {
    let path = root.join("AGENTS.md");
    if !path.is_file() {
        return Ok(false);
    }
    let existing = fs::read_to_string(&path)?;
    let Some(cleaned) = strip_marked_block(&existing, AGENTS_MD_BEGIN, AGENTS_MD_END) else {
        return Ok(false);
    };
    let normalized = cleaned.trim();
    if normalized.is_empty() {
        fs::remove_file(&path)?;
    } else {
        fs::write(&path, format!("{normalized}\n"))?;
    }
    Ok(true)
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
    let arr_val = hooks_obj
        .entry(stage.to_string())
        .or_insert_with(|| json!([]));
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

fn write_git_pre_commit(root: &Path, peers: &[(String, PathBuf)]) -> Result<Option<PathBuf>> {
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
    strip_marked_block(raw, PRE_COMMIT_BEGIN, PRE_COMMIT_END)
}

fn strip_marked_block(raw: &str, begin: &str, end: &str) -> Option<String> {
    let start = raw.find(begin)?;
    let end_marker = raw[start..].find(end)? + start + end.len();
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
