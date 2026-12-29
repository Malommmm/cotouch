use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::{Component, Path, PathBuf};

use cotouch_core::extractors::normalize_disk_path;
use cotouch_core::slicer::slice_region;
use cotouch_core::timeline::{
    add_requirement_event, bind_requirement_anchor, export_client_timeline_markdown,
    list_requirements, query_git_region_history_on_demand, ReqAddInput,
};
use cotouch_core::{
    format_mcp_ledger_footer, index_workspace, normalize_git_range, refresh_diff_ledger, run_brief,
    run_check, CheckOptions, CotouchError, Result, Store,
};
use serde_json::{json, Value};

use crate::{
    canonicalize_with_missing_tail, format_brief_report, format_check_report, format_slice_bundle,
    format_timeline_entries, parse_file_and_selector, parse_req_status,
    rel_segments_under_norm_root, resolve_history_span,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum WireFraming {
    JsonLines,
    ContentLength,
}

pub fn run_mcp_stdio(default_root: &Path, default_peers: &[(String, PathBuf)]) -> Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut reader = BufReader::new(stdin.lock());
    let mut writer = io::BufWriter::new(stdout.lock());

    while let Some((framing, raw_payload)) = read_next_rpc_frame(&mut reader)? {
        let parsed: std::result::Result<Value, _> = serde_json::from_slice(&raw_payload);
        let reply_opt = match parsed {
            Ok(Value::Array(batch)) => {
                let mut replies = Vec::new();
                for item in batch {
                    if let Some(r) = dispatch_rpc_message(&item, default_root, default_peers) {
                        replies.push(r);
                    }
                }
                (!replies.is_empty()).then_some(Value::Array(replies))
            }
            Ok(msg) => dispatch_rpc_message(&msg, default_root, default_peers),
            Err(err) => Some(rpc_error(
                Value::Null,
                -32700,
                &format!("Parse error: {err}"),
            )),
        };

        if let Some(reply) = reply_opt {
            write_rpc_frame(&mut writer, framing, &reply)?;
        }
    }
    Ok(())
}

fn read_next_rpc_frame<R: BufRead + Read>(
    reader: &mut R,
) -> Result<Option<(WireFraming, Vec<u8>)>> {
    let mut line = String::new();
    loop {
        line.clear();
        let n = reader.read_line(&mut line)?;
        if n == 0 {
            return Ok(None);
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let lower = trimmed.to_ascii_lowercase();
        if let Some(rest) = lower.strip_prefix("content-length:") {
            let byte_len: usize = rest
                .trim()
                .parse()
                .map_err(|_| format!("invalid Content-Length header: '{trimmed}'"))?;
            loop {
                let mut hdr = String::new();
                let hn = reader.read_line(&mut hdr)?;
                if hn == 0 || hdr.trim().is_empty() {
                    break;
                }
            }
            let mut body = vec![0u8; byte_len];
            reader.read_exact(&mut body)?;
            return Ok(Some((WireFraming::ContentLength, body)));
        }
        return Ok(Some((WireFraming::JsonLines, trimmed.as_bytes().to_vec())));
    }
}

fn write_rpc_frame<W: Write>(writer: &mut W, framing: WireFraming, payload: &Value) -> Result<()> {
    let encoded = serde_json::to_string(payload)?;
    match framing {
        WireFraming::ContentLength => {
            write!(
                writer,
                "Content-Length: {}\r\n\r\n{}",
                encoded.len(),
                encoded
            )?;
        }
        WireFraming::JsonLines => {
            writeln!(writer, "{encoded}")?;
        }
    }
    writer.flush()?;
    Ok(())
}

fn dispatch_rpc_message(
    msg: &Value,
    default_root: &Path,
    default_peers: &[(String, PathBuf)],
) -> Option<Value> {
    let Some(obj) = msg.as_object() else {
        return Some(rpc_error(Value::Null, -32600, "Invalid Request"));
    };
    let id_opt = obj.get("id").cloned();
    let Some(method) = obj.get("method").and_then(Value::as_str) else {
        return id_opt.map(|id| rpc_error(id, -32600, "Missing method field"));
    };
    // JSON-RPC 2.0 notifications omit `id` and MUST NOT receive any response.
    let id = id_opt?;
    let params = obj.get("params").unwrap_or(&Value::Null);

    match method {
        "initialize" => {
            let client_ver = params
                .get("protocolVersion")
                .and_then(Value::as_str)
                .filter(|v| !v.trim().is_empty())
                .unwrap_or("2024-11-05");
            Some(rpc_ok(
                id,
                json!({
                    "protocolVersion": client_ver,
                    "capabilities": {
                        "tools": { "listChanged": false }
                    },
                    "serverInfo": {
                        "name": "cotouch",
                        "version": env!("CARGO_PKG_VERSION")
                    }
                }),
            ))
        }
        "ping" => Some(rpc_ok(id, json!({}))),
        "tools/list" => Some(rpc_ok(id, json!({ "tools": mcp_tool_catalog() }))),
        "tools/call" => Some(handle_tools_call(id, params, default_root, default_peers)),
        _ => Some(rpc_error(
            id,
            -32601,
            &format!("Method not found: {method}"),
        )),
    }
}

fn mcp_tool_catalog() -> Value {
    json!([
        {
            "name": "cotouch_slice",
            "description": "Return <=85-line Full-Page Structural Skeleton TOC, 1-2 hop field-sensitive coupled regions, contracts, and active requirements.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file": { "type": "string", "description": "Target file path or file:selector (e.g. src/Order.vue:coupon)" },
                    "selector": { "type": "string", "description": "Optional UI modal/form/table slug, handler name, or line range" },
                    "max_hops": { "type": "integer", "description": "Coupling BFS hops (default 2)", "default": 2 },
                    "root": { "type": "string", "description": "Optional workspace root directory (must stay within MCP server root)" }
                },
                "required": ["file"]
            }
        },
        {
            "name": "cotouch_brief",
            "description": "Compute cross-layer PPR+BM25 blast radius, same-table writers, affected tests, active requirements, and optional shortest path trace.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": { "type": "string", "description": "File, endpoint, Tauri command, table, or natural-language/Chinese query" },
                    "to": { "type": "string", "description": "Optional destination node/query for shortest path trace" },
                    "root": { "type": "string", "description": "Optional workspace root directory (must stay within MCP server root)" }
                },
                "required": ["query"]
            }
        },
        {
            "name": "cotouch_status",
            "description": "Read-only uncommitted diff checklist, active contract breaks, and requirement reminders.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root": { "type": "string", "description": "Optional workspace root directory (must stay within MCP server root)" }
                }
            }
        },
        {
            "name": "cotouch_check",
            "description": "Run deterministic cross-layer contract verification (Tauri args, HTTP orphan/DTO mismatch, SQLx schema drift, i64 precision risk, ROSE co-change).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "all": { "type": "boolean", "description": "Audit entire workspace instead of uncommitted diff", "default": false },
                    "base": { "type": "string", "description": "Optional git commit ref or range (e.g. HEAD~1 or a..b) to diff instead of uncommitted worktree" },
                    "peers": { "type": "array", "items": { "type": "string" }, "description": "Optional subset of pre-authorized startup --peer repositories" },
                    "root": { "type": "string", "description": "Optional workspace root directory (must stay within MCP server root)" }
                }
            }
        },
        {
            "name": "cotouch_timeline",
            "description": "Manage or query external requirement evolution timeline (list, add, bind, history, export).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": { "type": "string", "enum": ["list", "add", "bind", "history", "export"], "default": "list" },
                    "file": { "type": "string" },
                    "selector": { "type": "string" },
                    "req_id": { "type": "string" },
                    "title": { "type": "string" },
                    "rule_summary": { "type": "string" },
                    "status": { "type": "string" },
                    "supersedes_version": { "type": "integer" },
                    "change_reason": { "type": "string" },
                    "target_id": { "type": "string" },
                    "version": { "type": "integer" },
                    "export_path": { "type": "string" },
                    "max_count": { "type": "integer" },
                    "root": { "type": "string" }
                }
            }
        }
    ])
}

fn validate_mcp_root_and_peers(
    args: &Value,
    default_root: &Path,
    default_peers: &[(String, PathBuf)],
) -> Result<(PathBuf, Vec<(String, PathBuf)>)> {
    let norm_default_root = normalize_disk_path(default_root);

    let tool_root = match args
        .get("root")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        None => norm_default_root.clone(),
        Some(raw_root) => {
            let req = Path::new(raw_root);
            if req.components().any(|c| matches!(c, Component::ParentDir)) {
                return Err(CotouchError::Message(format!(
                    "root-only boundary: requested root '{raw_root}' escapes MCP workspace root"
                )));
            }
            let cand = if req.is_absolute() {
                req.to_path_buf()
            } else {
                norm_default_root.join(req)
            };
            let norm_cand = canonicalize_with_missing_tail(&cand);
            if rel_segments_under_norm_root(&norm_cand, &norm_default_root).is_none() {
                return Err(CotouchError::Message(format!(
                    "root-only boundary: requested root '{raw_root}' escapes MCP workspace root"
                )));
            }
            norm_cand
        }
    };

    let authorized_peers: Vec<(String, PathBuf)> = default_peers
        .iter()
        .map(|(a, p)| (a.clone(), normalize_disk_path(p)))
        .collect();

    if let Some(extra_arr) = args.get("peers").and_then(Value::as_array) {
        for val in extra_arr {
            let Some(spec) = val.as_str().map(str::trim).filter(|s| !s.is_empty()) else {
                continue;
            };
            let (alias_opt, path_part) = match spec.split_once('=') {
                Some((a, r))
                    if !a.trim().is_empty()
                        && !a.contains(['/', '\\', ':'])
                        && !r.trim().is_empty() =>
                {
                    (Some(a.trim()), Some(r.trim()))
                }
                _ if !spec.contains(['/', '\\', '.']) => (Some(spec), None),
                _ => (None, Some(spec)),
            };

            let matched = match (alias_opt, path_part) {
                (Some(a), None) => authorized_peers.iter().any(|(pa, _)| pa == a),
                (alias_m, Some(raw_p)) => {
                    let p = Path::new(raw_p);
                    let resolved = if p.is_absolute() {
                        normalize_disk_path(p)
                    } else {
                        normalize_disk_path(&norm_default_root.join(p))
                    };
                    authorized_peers
                        .iter()
                        .any(|(pa, pp)| pp == &resolved && alias_m.is_none_or(|ea| ea == pa))
                }
                (None, None) => false,
            };

            if !matched {
                return Err(CotouchError::Message(format!(
                    "root-only boundary: peer '{spec}' is not pre-authorized in MCP server startup --peer flags"
                )));
            }
        }
    }

    Ok((tool_root, authorized_peers))
}

fn validate_mcp_export_path(tool_root: &Path, raw_export: &str) -> Result<PathBuf> {
    let trimmed = raw_export.trim();
    if trimmed.is_empty() || trimmed.starts_with('-') {
        return Err(CotouchError::Message(format!(
            "invalid export_path '{raw_export}'"
        )));
    }
    let req = Path::new(trimmed);
    if req.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err(CotouchError::Message(format!(
            "root-only boundary: export_path '{raw_export}' escapes workspace root"
        )));
    }
    let norm_root = normalize_disk_path(tool_root);
    let cand = if req.is_absolute() {
        req.to_path_buf()
    } else {
        norm_root.join(req)
    };
    let norm_target = canonicalize_with_missing_tail(&cand);
    let segs = rel_segments_under_norm_root(&norm_target, &norm_root).ok_or_else(|| {
        CotouchError::Message(format!(
            "root-only boundary: export_path '{raw_export}' escapes workspace root"
        ))
    })?;
    if segs.is_empty() {
        return Err(CotouchError::Message(format!(
            "invalid export_path '{raw_export}': target resolves to workspace root directory"
        )));
    }
    if segs.iter().any(|s| s.eq_ignore_ascii_case(".git")) {
        return Err(CotouchError::Message(format!(
            "root-only boundary: export_path '{raw_export}' may not target .git directory"
        )));
    }
    Ok(norm_target)
}

fn handle_tools_call(
    id: Value,
    params: &Value,
    default_root: &Path,
    default_peers: &[(String, PathBuf)],
) -> Value {
    let Some(tool_name) = params.get("name").and_then(Value::as_str) else {
        return rpc_error(id, -32602, "Missing tool name in tools/call");
    };
    if !matches!(
        tool_name,
        "cotouch_slice" | "cotouch_brief" | "cotouch_status" | "cotouch_check" | "cotouch_timeline"
    ) {
        return rpc_error(id, -32602, &format!("Unknown tool: {tool_name}"));
    }
    let args = params.get("arguments").unwrap_or(&Value::Null);

    let norm_default_root = normalize_disk_path(default_root);
    let norm_default_peers: Vec<(String, PathBuf)> = default_peers
        .iter()
        .map(|(a, p)| (a.clone(), normalize_disk_path(p)))
        .collect();

    let (tool_root, authorized_peers) = match validate_mcp_root_and_peers(
        args,
        &norm_default_root,
        &norm_default_peers,
    ) {
        Ok(pair) => pair,
        Err(sec_err) => {
            let footer = index_workspace(&norm_default_root, &norm_default_peers)
                .and_then(|mut s| {
                    refresh_diff_ledger(&norm_default_root, &mut s, "mcp:stdio")
                        .map(|snap| format_mcp_ledger_footer(&snap))
                })
                .unwrap_or_else(|_| {
                    "[cotouch ledger] unavailable (workspace index error)".to_string()
                });
            return rpc_ok(
                id,
                json!({
                    "content": [{
                        "type": "text",
                        "text": format!("cotouch tool error ({tool_name}): {sec_err}\n\n{footer}")
                    }],
                    "isError": true
                }),
            );
        }
    };

    let mut store = match index_workspace(&tool_root, &authorized_peers) {
        Ok(s) => s,
        Err(err) => {
            return rpc_ok(
                id,
                json!({
                    "content": [{
                        "type": "text",
                        "text": format!("cotouch error: {err}\n\n[cotouch ledger] unavailable (workspace index error)")
                    }],
                    "isError": true
                }),
            );
        }
    };

    let (body, is_error) = match execute_mcp_tool(tool_name, args, &tool_root, &mut store) {
        Ok(text) => (text, false),
        Err(err) => (format!("cotouch tool error ({tool_name}): {err}"), true),
    };

    let footer = match refresh_diff_ledger(&tool_root, &mut store, "mcp:stdio") {
        Ok(snap) => format_mcp_ledger_footer(&snap),
        Err(err) => format!("[cotouch ledger] error refreshing diff ledger: {err}"),
    };

    rpc_ok(
        id,
        json!({
            "content": [{
                "type": "text",
                "text": format!("{body}\n\n{footer}")
            }],
            "isError": is_error
        }),
    )
}

fn execute_mcp_tool(
    tool_name: &str,
    args: &Value,
    tool_root: &Path,
    store: &mut Store,
) -> Result<String> {
    match tool_name {
        "cotouch_slice" => {
            let raw_file = args
                .get("file")
                .or_else(|| args.get("target"))
                .and_then(Value::as_str)
                .ok_or("missing required 'file' argument")?;
            let explicit_sel = args
                .get("selector")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty());
            let (parsed_file, inline_sel) = parse_file_and_selector(raw_file);
            let (file, sel) = match explicit_sel {
                Some(s) => (parsed_file, Some(s)),
                None => (parsed_file, inline_sel),
            };
            let max_hops = args
                .get("max_hops")
                .and_then(Value::as_u64)
                .map_or(2usize, |n| n as usize);
            let bundle = slice_region(tool_root, store, file, sel, max_hops)?;
            Ok(format_slice_bundle(&bundle))
        }
        "cotouch_brief" => {
            let query = args
                .get("query")
                .or_else(|| args.get("target"))
                .and_then(Value::as_str)
                .ok_or("missing required 'query' argument")?;
            let to_dst = args
                .get("to")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty());
            let report = run_brief(store, query, to_dst)?;
            Ok(format_brief_report(&report))
        }
        "cotouch_status" => {
            let snap = refresh_diff_ledger(tool_root, store, "mcp:status")?;
            Ok(format!(
                "[cotouch status] touched={} | HIGH={} | MEDIUM={} | active_reqs={}",
                snap.touched_files.len(),
                snap.high_breaks.len(),
                snap.medium_reminders.len(),
                snap.active_req_notes.len()
            ))
        }
        "cotouch_check" => {
            let all = args.get("all").and_then(Value::as_bool).unwrap_or(false);
            let git_range = if all {
                None
            } else {
                match args
                    .get("base")
                    .and_then(Value::as_str)
                    .filter(|s| !s.trim().is_empty())
                {
                    Some(raw) => Some(normalize_git_range(raw)?),
                    None => None,
                }
            };
            let report = run_check(
                tool_root,
                store,
                &CheckOptions {
                    all,
                    git_range: git_range.clone(),
                },
            )?;
            let label = if all {
                "workspace --all".to_string()
            } else if let Some(r) = git_range {
                format!("base ({r})")
            } else {
                "uncommitted diff".to_string()
            };
            Ok(format_check_report(&report, &label))
        }
        "cotouch_timeline" => {
            let action = args.get("action").and_then(Value::as_str).unwrap_or("list");
            match action {
                "list" => {
                    let flt = args.get("file").and_then(Value::as_str);
                    let entries = list_requirements(store, flt)?;
                    Ok(format_timeline_entries(&entries))
                }
                "add" => {
                    let req_id = args
                        .get("req_id")
                        .and_then(Value::as_str)
                        .ok_or("missing 'req_id'")?;
                    let title = args
                        .get("title")
                        .and_then(Value::as_str)
                        .ok_or("missing 'title'")?;
                    let rule_summary = args
                        .get("rule_summary")
                        .and_then(Value::as_str)
                        .ok_or("missing 'rule_summary'")?;
                    let status = parse_req_status(
                        args.get("status")
                            .and_then(Value::as_str)
                            .unwrap_or("ACTIVE"),
                    )?;
                    let supersedes_version = args.get("supersedes_version").and_then(Value::as_i64);
                    let change_reason = args
                        .get("change_reason")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    let mut anchor_targets = Vec::new();
                    if let Some(f) = args
                        .get("file")
                        .and_then(Value::as_str)
                        .filter(|s| !s.trim().is_empty())
                    {
                        let (pf, psel) = parse_file_and_selector(f);
                        let t = args
                            .get("target_id")
                            .or_else(|| args.get("selector"))
                            .and_then(Value::as_str)
                            .or(psel)
                            .unwrap_or("*");
                        anchor_targets.push((pf.to_string(), t.to_string()));
                    }
                    let ver = add_requirement_event(
                        tool_root,
                        store,
                        &ReqAddInput {
                            req_id: req_id.to_string(),
                            status,
                            supersedes_version,
                            title: title.to_string(),
                            rule_summary: rule_summary.to_string(),
                            change_reason,
                            anchor_targets,
                        },
                    )?;
                    Ok(format!("Recorded {req_id}@v{ver} ({status})"))
                }
                "bind" => {
                    let req_id = args
                        .get("req_id")
                        .and_then(Value::as_str)
                        .ok_or("missing 'req_id'")?;
                    let file = args
                        .get("file")
                        .and_then(Value::as_str)
                        .ok_or("missing 'file'")?;
                    let (pf, psel) = parse_file_and_selector(file);
                    let target_id = args
                        .get("target_id")
                        .or_else(|| args.get("selector"))
                        .and_then(Value::as_str)
                        .or(psel)
                        .unwrap_or("*");
                    let version = args.get("version").and_then(Value::as_i64);
                    let anc_id =
                        bind_requirement_anchor(tool_root, store, req_id, version, pf, target_id)?;
                    Ok(format!(
                        "Bound anchor {anc_id} for {req_id} -> {pf}::{target_id}"
                    ))
                }
                "history" => {
                    let raw = args
                        .get("file")
                        .and_then(Value::as_str)
                        .ok_or("missing 'file'")?;
                    let combined = match args
                        .get("selector")
                        .and_then(Value::as_str)
                        .filter(|s| !s.trim().is_empty())
                    {
                        Some(sel) => format!("{raw}:{sel}"),
                        None => raw.to_string(),
                    };
                    let max_count = args
                        .get("max_count")
                        .and_then(Value::as_u64)
                        .map_or(10usize, |n| n as usize);
                    let (hist_root, clean_file, sl, el) =
                        resolve_history_span(tool_root, store, &combined)?;
                    let commits = query_git_region_history_on_demand(
                        &hist_root,
                        &clean_file,
                        sl,
                        el,
                        max_count,
                    )?;
                    Ok(if commits.is_empty() {
                        format!("No git history found for {clean_file}[L{sl}-L{el}]")
                    } else {
                        commits.join("\n")
                    })
                }
                "export" => {
                    let flt = args.get("file").and_then(Value::as_str);
                    let md = export_client_timeline_markdown(store, flt)?;
                    if let Some(out_p) = args
                        .get("export_path")
                        .and_then(Value::as_str)
                        .filter(|s| !s.trim().is_empty())
                    {
                        let safe_target = validate_mcp_export_path(tool_root, out_p)?;
                        if let Some(parent) =
                            safe_target.parent().filter(|d| !d.as_os_str().is_empty())
                        {
                            fs::create_dir_all(parent)?;
                        }
                        fs::write(&safe_target, &md)?;
                    }
                    Ok(md)
                }
                other => Err(format!("unknown timeline action '{other}'").into()),
            }
        }
        _ => Err(format!("unsupported tool '{tool_name}'").into()),
    }
}

fn rpc_ok(id: Value, result: Value) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": id,
        "result": result
    })
}

fn rpc_error(id: Value, code: i32, message: &str) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": id,
        "error": {
            "code": code,
            "message": message
        }
    })
}
