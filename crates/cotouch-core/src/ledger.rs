use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};
use rusqlite::{params, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use crate::brief_check::{query_requirements_for_files, run_check, CheckOptions};
use crate::extractors::normalize_disk_path;
use crate::indexer::{has_own_git, run_git_isolated};
use crate::schema::{ChecklistKind, ChecklistSeverity, ChecklistStatus};
use crate::{Result, Store};

const FOOTER_MAX_TOKENS: usize = 175;
const FOOTER_MAX_CHARS: usize = 620;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChecklistItemRow {
    pub session_id: String, pub item_key: String, pub item_kind: ChecklistKind,
    pub target_file: String, pub display_span: String, pub severity: ChecklistSeverity,
    pub status: ChecklistStatus, pub source_sha: String, pub fail_streak: i64,
    pub context_note: String, pub updated_at: i64,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LedgerSnapshot {
    pub session_id: String, pub touched_files: Vec<String>, pub items: Vec<ChecklistItemRow>,
    pub high_breaks: Vec<ChecklistItemRow>, pub medium_reminders: Vec<ChecklistItemRow>,
    pub active_req_notes: Vec<ChecklistItemRow>, pub stop_circuit_tripped: bool,
}

pub fn refresh_diff_ledger(root: &Path, store: &mut Store, session_id: &str) -> Result<LedgerSnapshot> {
    reconcile_ledger(root, store, session_id)
}
pub fn record_stop_hook_check(root: &Path, store: &mut Store, session_id: &str) -> Result<LedgerSnapshot> {
    reconcile_ledger(root, store, session_id)
}

fn reconcile_ledger(root: &Path, store: &mut Store, raw_session: &str) -> Result<LedgerSnapshot> {
    let session_id = if raw_session.trim().is_empty() { "default" } else { raw_session.trim() };
    let chk = run_check(root, store, &CheckOptions { all: false, git_range: None })?;
    let now_ts = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs() as i64);
    let norm_root = normalize_disk_path(root);
    let head_sha = if has_own_git(root, &norm_root) {
        run_git_isolated(&norm_root, &["rev-parse", "--short=12", "HEAD"]).map(|s| s.trim().to_string()).unwrap_or_default()
    } else { String::new() };

    let prev_rows: BTreeMap<String, ChecklistItemRow> = store.conn()
        .prepare("SELECT session_id, item_key, item_kind, target_file, display_span, severity, status, source_sha, fail_streak, context_note, updated_at FROM task_checklist WHERE session_id = ?1")?
        .query_map(params![session_id], |r| Ok(ChecklistItemRow {
            session_id: r.get(0)?, item_key: r.get(1)?, item_kind: r.get(2)?, target_file: r.get(3)?,
            display_span: r.get(4)?, severity: r.get(5)?, status: r.get(6)?, source_sha: r.get(7)?,
            fail_streak: r.get(8)?, context_note: r.get(9)?, updated_at: r.get(10)?,
        }))?.collect::<std::result::Result<Vec<_>, _>>()?.into_iter().map(|row| (row.item_key.clone(), row)).collect();

    if chk.touched_files.is_empty() && chk.findings.is_empty() {
        store.conn().execute("DELETE FROM task_checklist WHERE session_id = ?1", params![session_id])?;
        return Ok(LedgerSnapshot {
            session_id: session_id.into(), touched_files: Vec::new(), items: Vec::new(),
            high_breaks: Vec::new(), medium_reminders: Vec::new(), active_req_notes: Vec::new(), stop_circuit_tripped: false,
        });
    }

    let mut broken_related = HashSet::new();
    for f in chk.findings.iter().filter(|f| f.severity == ChecklistSeverity::High) {
        broken_related.insert(f.target_file.clone());
        broken_related.extend(f.related_files.iter().cloned());
    }

    let mut next_rows = Vec::new();
    for tf in &chk.touched_files {
        let status = if broken_related.contains(tf) { ChecklistStatus::Touched } else { ChecklistStatus::Synced };
        next_rows.push(ChecklistItemRow {
            session_id: session_id.into(), item_key: format!("touched:{tf}"), item_kind: ChecklistKind::TouchedSource,
            target_file: tf.clone(), display_span: String::new(), severity: ChecklistSeverity::Medium,
            status, source_sha: head_sha.clone(), fail_streak: 0, context_note: String::new(), updated_at: now_ts,
        });
    }

    let mut active_break_keys = HashSet::new();
    for f in &chk.findings {
        let span = if f.start_line > 0 { format!("L{}-L{}", f.start_line, f.end_line.max(f.start_line)) } else { String::new() };
        let (kind, status, streak) = if f.severity == ChecklistSeverity::High {
            active_break_keys.insert(f.item_key.clone());
            let prev = prev_rows.get(&f.item_key).filter(|r| r.status == ChecklistStatus::Broken).map_or(0, |r| r.fail_streak);
            (ChecklistKind::CoupledBreak, ChecklistStatus::Broken, prev + 1)
        } else { (ChecklistKind::CoupledReminder, ChecklistStatus::Reminded, 0) };
        next_rows.push(ChecklistItemRow {
            session_id: session_id.into(), item_key: f.item_key.clone(), item_kind: kind,
            target_file: f.target_file.clone(), display_span: span, severity: f.severity,
            status, source_sha: head_sha.clone(), fail_streak: streak,
            context_note: format!("{} — {}", f.code, f.message), updated_at: now_ts,
        });
    }

    for (old_key, old_row) in &prev_rows {
        if old_row.item_kind == ChecklistKind::CoupledBreak && !active_break_keys.contains(old_key) {
            next_rows.push(ChecklistItemRow { status: ChecklistStatus::Synced, fail_streak: 0, updated_at: now_ts, ..old_row.clone() });
        }
    }

    let mut req_scope: BTreeSet<String> = chk.touched_files.iter().cloned().collect();
    req_scope.extend(broken_related);
    let def_target = chk.touched_files.first().cloned().unwrap_or_else(|| "*".into());
    for (idx, note) in query_requirements_for_files(store, &req_scope)?.into_iter().enumerate() {
        next_rows.push(ChecklistItemRow {
            session_id: session_id.into(), item_key: format!("req:{idx}:{}", extract_req_tag(&note)),
            item_kind: ChecklistKind::ReqRuleActive, target_file: def_target.clone(), display_span: String::new(),
            severity: ChecklistSeverity::Medium, status: ChecklistStatus::Reminded, source_sha: head_sha.clone(),
            fail_streak: 0, context_note: note, updated_at: now_ts,
        });
    }

    let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
    tx.execute("DELETE FROM task_checklist WHERE session_id = ?1", params![session_id])?;
    {
        let mut ins = tx.prepare("INSERT INTO task_checklist (session_id, item_key, item_kind, target_file, display_span, severity, status, source_sha, fail_streak, context_note, updated_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)")?;
        for r in &next_rows { ins.execute(params![r.session_id, r.item_key, r.item_kind, r.target_file, r.display_span, r.severity, r.status, r.source_sha, r.fail_streak, r.context_note, r.updated_at])?; }
    }
    tx.commit()?;

    let high_breaks: Vec<_> = next_rows.iter().filter(|r| r.item_kind == ChecklistKind::CoupledBreak && r.status == ChecklistStatus::Broken).cloned().collect();
    let medium_reminders: Vec<_> = next_rows.iter().filter(|r| r.item_kind == ChecklistKind::CoupledReminder).cloned().collect();
    let active_req_notes: Vec<_> = next_rows.iter().filter(|r| r.item_kind == ChecklistKind::ReqRuleActive).cloned().collect();
    let stop_circuit_tripped = !high_breaks.is_empty() && high_breaks.iter().any(|b| b.fail_streak >= 2);
    Ok(LedgerSnapshot { session_id: session_id.into(), touched_files: chk.touched_files, items: next_rows, high_breaks, medium_reminders, active_req_notes, stop_circuit_tripped })
}

pub fn format_mcp_ledger_footer(snap: &LedgerSnapshot) -> String {
    if snap.touched_files.is_empty() && snap.high_breaks.is_empty() && snap.active_req_notes.is_empty() {
        return "[cotouch ledger] clean (0 uncommitted breaks)".into();
    }
    let preview: Vec<String> = snap.touched_files.iter().take(3).map(|f| format!("[x] {f}")).collect();
    let more_f = if snap.touched_files.len() > 3 { format!(" (+{} more)", snap.touched_files.len() - 3) } else { String::new() };
    let head = if preview.is_empty() { "[x] clean".into() } else { preview.join(", ") };
    let mut lines = vec![format!("[cotouch ledger] {head}{more_f} | {} HIGH", snap.high_breaks.len())];

    let max_high = if snap.active_req_notes.is_empty() { 3 } else { 2 };
    for br in snap.high_breaks.iter().take(max_high) {
        let loc = if br.display_span.is_empty() { br.target_file.clone() } else { format!("{}:{}", br.target_file, br.display_span) };
        try_push_line(&mut lines, format!("[!] HIGH {} @ {loc}", truncate_chars(&br.context_note, 96)));
    }
    if snap.high_breaks.len() > max_high { try_push_line(&mut lines, format!("[!] +{} more HIGH breaks", snap.high_breaks.len() - max_high)); }
    for req in snap.active_req_notes.iter().take(2) { try_push_line(&mut lines, format!("[i] {}", truncate_chars(&req.context_note, 96))); }
    if snap.active_req_notes.len() > 2 { try_push_line(&mut lines, format!("[i] +{} more requirement notes", snap.active_req_notes.len() - 2)); }
    if snap.high_breaks.is_empty() { if let Some(rem) = snap.medium_reminders.first() { try_push_line(&mut lines, format!("[~] MEDIUM {}", truncate_chars(&rem.context_note, 84))); } }
    lines.join("\n").replace("--ack", "")
}

fn try_push_line(lines: &mut Vec<String>, cand: String) {
    let chars = lines.iter().map(|l| l.chars().count() + 1).sum::<usize>() + cand.chars().count();
    let toks = lines.iter().map(|l| estimate_tokens(l)).sum::<usize>() + estimate_tokens(&cand);
    if chars <= FOOTER_MAX_CHARS && toks <= FOOTER_MAX_TOKENS { lines.push(cand); }
}
fn estimate_tokens(s: &str) -> usize {
    let (mut n, mut in_w) = (0usize, false);
    for ch in s.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' { if !in_w { n += 1; in_w = true; } }
        else { in_w = false; if !ch.is_whitespace() { n += 1; } }
    }
    n
}
fn truncate_chars(s: &str, max: usize) -> String {
    if s.chars().count() <= max { s.into() } else { format!("{}...", s.chars().take(max.saturating_sub(3)).collect::<String>()) }
}
fn extract_req_tag(note: &str) -> String {
    note.split_whitespace().find(|w| w.contains("@v")).map_or_else(|| "req".into(), |w| w.trim_end_matches(':').into())
}

pub(crate) fn semantic_code_fp(file: &str, src: &str) -> String {
    let lower = file.to_ascii_lowercase();
    let (is_rs, is_sql, hash_cmt) = (lower.ends_with(".rs"), lower.ends_with(".sql"), [".py", ".sh", ".yml", ".yaml", ".toml"].iter().any(|e| lower.ends_with(e)));
    let (b, mut no_cmt, mut i) = (src.as_bytes(), Vec::with_capacity(src.len()), 0usize);
    while i < b.len() {
        if b[i..].starts_with(b"<!--") { i = b[i + 4..].windows(3).position(|w| w == b"-->").map_or(b.len(), |p| i + 7 + p); no_cmt.push(b'\n'); }
        else if b[i..].starts_with(b"/*") { i = b[i + 2..].windows(2).position(|w| w == b"*/").map_or(b.len(), |p| i + 4 + p); no_cmt.push(b'\n'); }
        else if b[i..].starts_with(b"//") || (is_sql && b[i..].starts_with(b"--")) || (hash_cmt && b[i] == b'#') { while i < b.len() && b[i] != b'\n' { i += 1; } }
        else if b[i..].starts_with(b"\"\"\"") { let end = b[i + 3..].windows(3).position(|w| w == b"\"\"\"").map_or(b.len(), |p| i + 6 + p); no_cmt.extend_from_slice(&b[i..end]); i = end; }
        else if is_rs && b[i] == b'r' && b.get(i + 1).is_some_and(|c| *c == b'"' || *c == b'#') {
            let hcnt = b[i + 1..].iter().take_while(|&&c| c == b'#').count();
            if b.get(i + 1 + hcnt) == Some(&b'"') {
                let mut close = vec![b'"']; close.resize(1 + hcnt, b'#');
                let end = b[i + 2 + hcnt..].windows(close.len()).position(|w| w == close.as_slice()).map_or(b.len(), |p| i + 2 + hcnt + p + close.len());
                no_cmt.extend_from_slice(&b[i..end]); i = end;
            } else { no_cmt.push(b[i]); i += 1; }
        } else if b[i] == b'"' || (!is_rs && matches!(b[i], b'\'' | b'`')) { let end = skip_quoted(b, i); no_cmt.extend_from_slice(&b[i..end]); i = end; }
        else if is_rs && b[i] == b'\'' { let end = skip_rust_char_or_lifetime(b, i); no_cmt.extend_from_slice(&b[i..end]); i = end; }
        else { no_cmt.push(b[i]); i += 1; }
    }
    let clean = strip_pure_logs(&String::from_utf8_lossy(&no_cmt));
    let (mut out, mut prev_w, mut saw_ws) = (String::with_capacity(clean.len()), false, false);
    for ch in clean.chars() {
        if ch.is_whitespace() { saw_ws = true; } else {
            let is_w = ch.is_alphanumeric() || matches!(ch, '_' | '$');
            if saw_ws && prev_w && is_w { out.push(' '); }
            out.push(ch); prev_w = is_w; saw_ws = false;
        }
    }
    out
}

fn strip_pure_logs(s: &str) -> String {
    let (b, mut out, mut i, mut at_stmt) = (s.as_bytes(), Vec::with_capacity(s.len()), 0usize, true);
    while i < b.len() {
        if b[i].is_ascii_whitespace() { if b[i] == b'\n' { at_stmt = true; } out.push(b[i]); i += 1; continue; }
        if at_stmt { if let Some(end) = match_pure_log_stmt(s, i) { i = end; at_stmt = true; continue; } }
        if matches!(b[i], b'"' | b'\'' | b'`') { let end = skip_quoted(b, i); out.extend_from_slice(&b[i..end]); i = end; at_stmt = false; }
        else { at_stmt = matches!(b[i], b';' | b'{' | b'}'); out.push(b[i]); i += 1; }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn match_pure_log_stmt(s: &str, start: usize) -> Option<usize> {
    let rest = &s[start..];
    let hlen = ["console.log", "console.info", "console.warn", "console.debug", "console.error", "console.trace", "println!", "eprintln!", "dbg!"]
        .into_iter().find(|p| rest.starts_with(p)).map(str::len).or_else(|| {
            for pref in ["logger.", "log."] {
                if let Some(a) = rest.strip_prefix(pref) {
                    let n = a.bytes().take_while(|c| c.is_ascii_alphanumeric() || *c == b'_').count();
                    if n > 0 && (pref == "logger." || matches!(&a[..n], "log" | "info" | "warn" | "warning" | "debug" | "error" | "trace" | "fatal")) { return Some(pref.len() + n); }
                }
            }
            for pref in ["log::", "tracing::"] {
                if let Some(a) = rest.strip_prefix(pref) {
                    let n = a.bytes().take_while(|c| c.is_ascii_alphanumeric() || *c == b'_').count();
                    if n > 0 && a.as_bytes().get(n) == Some(&b'!') { return Some(pref.len() + n + 1); }
                }
            }
            None
        })?;
    let (b, mut i, mut depth) = (s.as_bytes(), start + hlen, 0i32);
    while i < b.len() && b[i].is_ascii_whitespace() { i += 1; }
    if b.get(i) != Some(&b'(') { return None; }
    while i < b.len() {
        if matches!(b[i], b'"' | b'\'' | b'`') { i = skip_quoted(b, i); continue; }
        if b[i] == b'(' { depth += 1; } else if b[i] == b')' { depth -= 1; if depth == 0 { i += 1; break; } }
        i += 1;
    }
    if depth != 0 { return None; }
    while i < b.len() && matches!(b[i], b' ' | b'\t' | b'\r') { i += 1; }
    if b.get(i) == Some(&b';') { i += 1; }
    (i >= b.len() || matches!(b[i], b'\n' | b'}' | b' ' | b'\t' | b'\r')).then_some(i)
}

fn skip_quoted(b: &[u8], start: usize) -> usize {
    let (q, mut i) = (b[start], start + 1);
    while i < b.len() { if b[i] == b'\\' { i = (i + 2).min(b.len()); } else if b[i] == q { return i + 1; } else { i += 1; } }
    b.len()
}
fn skip_rust_char_or_lifetime(b: &[u8], start: usize) -> usize {
    if b.get(start + 1) == Some(&b'\\') {
        for i in (start + 2)..b.len().min(start + 11) { if b[i] == b'\'' { return i + 1; } }
        return start + 1;
    }
    if let Ok(rest) = std::str::from_utf8(&b[start + 1..]) {
        let mut chs = rest.chars();
        if let (Some(c), Some('\'')) = (chs.next(), chs.next()) { return start + 2 + c.len_utf8(); }
    }
    start + 1
}
