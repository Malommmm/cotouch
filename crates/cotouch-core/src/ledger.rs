use crate::brief_check::{query_requirements_for_files, run_check, CheckOptions};
use crate::extractors::{canonicalize_http_path, normalize_disk_path};
use crate::indexer::{has_own_git, is_pruned_rel_path, read_git_head_fast};
use crate::schema::{ChecklistKind, ChecklistSeverity, ChecklistStatus};
use crate::{Result, Store};
use rusqlite::{params, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

const FOOTER_MAX_TOKENS: usize = 175;
const FOOTER_MAX_CHARS: usize = 620;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChecklistItemRow {
    pub session_id: String,
    pub item_key: String,
    pub item_kind: ChecklistKind,
    pub target_file: String,
    pub display_span: String,
    pub severity: ChecklistSeverity,
    pub status: ChecklistStatus,
    pub source_sha: String,
    pub fail_streak: i64,
    pub context_note: String,
    pub updated_at: i64,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LedgerSnapshot {
    pub session_id: String,
    pub touched_files: Vec<String>,
    pub items: Vec<ChecklistItemRow>,
    pub high_breaks: Vec<ChecklistItemRow>,
    pub medium_reminders: Vec<ChecklistItemRow>,
    pub active_req_notes: Vec<ChecklistItemRow>,
    pub stop_circuit_tripped: bool,
}

pub fn refresh_diff_ledger(
    root: &Path,
    store: &mut Store,
    raw_session: &str,
) -> Result<LedgerSnapshot> {
    let session_id = if raw_session.trim().is_empty() {
        "default"
    } else {
        raw_session.trim()
    };
    let chk = run_check(
        root,
        store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )?;
    let (now_ts, norm_root) = (
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.as_secs() as i64),
        normalize_disk_path(root),
    );
    let head_sha = if has_own_git(root, &norm_root) {
        read_git_head_fast(&norm_root)
            .map(|s| s.chars().take(12).collect())
            .unwrap_or_default()
    } else {
        String::new()
    };

    let prev_rows: BTreeMap<String, ChecklistItemRow> = store.conn()
        .prepare("SELECT session_id, item_key, item_kind, target_file, display_span, severity, status, source_sha, fail_streak, context_note, updated_at FROM task_checklist WHERE session_id = ?1")?
        .query_map(params![session_id], |r| Ok(ChecklistItemRow {
            session_id: r.get(0)?, item_key: r.get(1)?, item_kind: r.get(2)?, target_file: r.get(3)?, display_span: r.get(4)?,
            severity: r.get(5)?, status: r.get(6)?, source_sha: r.get(7)?, fail_streak: r.get(8)?, context_note: r.get(9)?, updated_at: r.get(10)?,
        }))?.collect::<std::result::Result<Vec<_>, _>>()?.into_iter().map(|r| (r.item_key.clone(), r)).collect();

    if chk.touched_files.is_empty() && chk.findings.is_empty() {
        store.conn().execute(
            "DELETE FROM task_checklist WHERE session_id = ?1",
            params![session_id],
        )?;
        return Ok(LedgerSnapshot {
            session_id: session_id.into(),
            touched_files: Vec::new(),
            items: Vec::new(),
            high_breaks: Vec::new(),
            medium_reminders: Vec::new(),
            active_req_notes: Vec::new(),
            stop_circuit_tripped: false,
        });
    }

    let mut broken_rel = HashSet::new();
    for f in chk
        .findings
        .iter()
        .filter(|f| f.severity == ChecklistSeverity::High)
    {
        broken_rel.insert(f.target_file.clone());
        broken_rel.extend(f.related_files.iter().cloned());
    }
    let mut next_rows: Vec<ChecklistItemRow> = chk
        .touched_files
        .iter()
        .map(|tf| ChecklistItemRow {
            session_id: session_id.into(),
            item_key: format!("touched:{tf}"),
            item_kind: ChecklistKind::TouchedSource,
            target_file: tf.clone(),
            display_span: String::new(),
            severity: ChecklistSeverity::Medium,
            status: if broken_rel.contains(tf) {
                ChecklistStatus::Touched
            } else {
                ChecklistStatus::Synced
            },
            source_sha: head_sha.clone(),
            fail_streak: 0,
            context_note: String::new(),
            updated_at: now_ts,
        })
        .collect();

    let mut active_breaks = HashSet::new();
    for f in &chk.findings {
        let span = if f.start_line > 0 {
            format!("L{}-L{}", f.start_line, f.end_line.max(f.start_line))
        } else {
            String::new()
        };
        let (kind, status, streak) = if f.severity == ChecklistSeverity::High {
            active_breaks.insert(f.item_key.clone());
            (
                ChecklistKind::CoupledBreak,
                ChecklistStatus::Broken,
                prev_rows
                    .get(&f.item_key)
                    .filter(|r| r.status == ChecklistStatus::Broken)
                    .map_or(0, |r| r.fail_streak)
                    + 1,
            )
        } else {
            (ChecklistKind::CoupledReminder, ChecklistStatus::Reminded, 0)
        };
        next_rows.push(ChecklistItemRow {
            session_id: session_id.into(),
            item_key: f.item_key.clone(),
            item_kind: kind,
            target_file: f.target_file.clone(),
            display_span: span,
            severity: f.severity,
            status,
            source_sha: head_sha.clone(),
            fail_streak: streak,
            context_note: format!("{} — {}", f.code, f.message),
            updated_at: now_ts,
        });
    }
    for (k, old) in &prev_rows {
        if old.item_kind == ChecklistKind::CoupledBreak && !active_breaks.contains(k) {
            next_rows.push(ChecklistItemRow {
                status: ChecklistStatus::Synced,
                fail_streak: 0,
                updated_at: now_ts,
                ..old.clone()
            });
        }
    }

    let mut req_scope: BTreeSet<String> = chk.touched_files.iter().cloned().collect();
    req_scope.extend(broken_rel);
    let def_t = chk
        .touched_files
        .first()
        .cloned()
        .unwrap_or_else(|| "*".into());
    for (idx, note) in query_requirements_for_files(store, &req_scope)?
        .into_iter()
        .enumerate()
    {
        let tag = note
            .split_whitespace()
            .find(|w| w.contains("@v"))
            .map_or("req", |w| w.trim_end_matches(':'));
        next_rows.push(ChecklistItemRow {
            session_id: session_id.into(),
            item_key: format!("req:{idx}:{tag}"),
            item_kind: ChecklistKind::ReqRuleActive,
            target_file: def_t.clone(),
            display_span: String::new(),
            severity: ChecklistSeverity::Medium,
            status: ChecklistStatus::Reminded,
            source_sha: head_sha.clone(),
            fail_streak: 0,
            context_note: note,
            updated_at: now_ts,
        });
    }

    let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
    tx.execute(
        "DELETE FROM task_checklist WHERE session_id = ?1",
        params![session_id],
    )?;
    {
        let mut ins = tx.prepare("INSERT INTO task_checklist (session_id, item_key, item_kind, target_file, display_span, severity, status, source_sha, fail_streak, context_note, updated_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)")?;
        for r in &next_rows {
            ins.execute(params![
                r.session_id,
                r.item_key,
                r.item_kind,
                r.target_file,
                r.display_span,
                r.severity,
                r.status,
                r.source_sha,
                r.fail_streak,
                r.context_note,
                r.updated_at
            ])?;
        }
    }
    tx.commit()?;

    let high_breaks: Vec<_> = next_rows
        .iter()
        .filter(|r| {
            r.item_kind == ChecklistKind::CoupledBreak && r.status == ChecklistStatus::Broken
        })
        .cloned()
        .collect();
    let medium_reminders: Vec<_> = next_rows
        .iter()
        .filter(|r| r.item_kind == ChecklistKind::CoupledReminder)
        .cloned()
        .collect();
    let active_req_notes: Vec<_> = next_rows
        .iter()
        .filter(|r| r.item_kind == ChecklistKind::ReqRuleActive)
        .cloned()
        .collect();
    let stop_circuit_tripped =
        !high_breaks.is_empty() && high_breaks.iter().any(|b| b.fail_streak >= 2);
    Ok(LedgerSnapshot {
        session_id: session_id.into(),
        touched_files: chk.touched_files,
        items: next_rows,
        high_breaks,
        medium_reminders,
        active_req_notes,
        stop_circuit_tripped,
    })
}

pub fn format_mcp_ledger_footer(snap: &LedgerSnapshot) -> String {
    if snap.touched_files.is_empty()
        && snap.high_breaks.is_empty()
        && snap.active_req_notes.is_empty()
    {
        return "[cotouch ledger] clean (0 uncommitted breaks)".into();
    }
    let preview: Vec<String> = snap
        .touched_files
        .iter()
        .take(3)
        .map(|f| format!("[x] {}", tail_truncate_budget(f, 36, 12)))
        .collect();
    let more_f = if snap.touched_files.len() > 3 {
        format!(" (+{} more)", snap.touched_files.len() - 3)
    } else {
        String::new()
    };
    let head = if preview.is_empty() {
        "[x] clean".into()
    } else {
        preview.join(", ")
    };
    let mut lines = vec![format!(
        "[cotouch ledger] {head}{more_f} | {} HIGH",
        snap.high_breaks.len()
    )];

    let req_res = if snap.active_req_notes.is_empty() {
        0
    } else {
        38
    };
    let (high_cap, max_high, mut shown_high, mut shown_req) = (
        FOOTER_MAX_TOKENS - req_res,
        if req_res == 0 { 3 } else { 2 },
        0usize,
        0usize,
    );
    for (idx, br) in snap.high_breaks.iter().take(max_high).enumerate() {
        let sf = tail_truncate_budget(&br.target_file, 36, 12);
        let loc = if br.display_span.is_empty() {
            sf
        } else {
            format!("{sf}:{}", br.display_span)
        };
        let cap = if idx == 0 {
            high_cap
        } else {
            high_cap.saturating_sub(7)
        };
        if try_push_line(
            &mut lines,
            format!(
                "[!] HIGH {} @ {loc}",
                truncate_budget(&br.context_note, 88, 22)
            ),
            cap,
        ) {
            shown_high += 1;
        }
    }
    if snap.high_breaks.len() > shown_high {
        let _ = try_push_line(
            &mut lines,
            format!(
                "[!] +{} more HIGH breaks",
                snap.high_breaks.len() - shown_high
            ),
            high_cap,
        );
    }
    for req in snap.active_req_notes.iter().take(2) {
        if try_push_line(
            &mut lines,
            format!("[i] {}", truncate_budget(&req.context_note, 88, 28)),
            FOOTER_MAX_TOKENS,
        ) {
            shown_req += 1;
        }
    }
    if snap.active_req_notes.len() > shown_req {
        let _ = try_push_line(
            &mut lines,
            format!(
                "[i] +{} more requirement notes",
                snap.active_req_notes.len() - shown_req
            ),
            FOOTER_MAX_TOKENS,
        );
    }
    if snap.high_breaks.is_empty() {
        if let Some(rem) = snap.medium_reminders.first() {
            let _ = try_push_line(
                &mut lines,
                format!("[~] MEDIUM {}", truncate_budget(&rem.context_note, 84, 26)),
                FOOTER_MAX_TOKENS,
            );
        }
    }
    lines.join("\n").replace("--ack", "")
}

fn try_push_line(lines: &mut Vec<String>, cand: String, tok_cap: usize) -> bool {
    let chars = lines.iter().map(|l| l.chars().count() + 1).sum::<usize>() + cand.chars().count();
    let toks = lines.iter().map(|l| estimate_tokens(l)).sum::<usize>() + estimate_tokens(&cand);
    (chars <= FOOTER_MAX_CHARS && toks <= tok_cap)
        .then(|| lines.push(cand))
        .is_some()
}
fn estimate_tokens(s: &str) -> usize {
    let (mut n, mut in_w) = (0usize, false);
    for ch in s.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' {
            if !in_w {
                n += 1;
                in_w = true;
            }
        } else {
            in_w = false;
            if !ch.is_whitespace() {
                n += 1;
            }
        }
    }
    n
}
fn tail_truncate_budget(path: &str, max_chars: usize, max_toks: usize) -> String {
    if path.chars().count() <= max_chars && estimate_tokens(path) <= max_toks {
        return path.into();
    }
    let (pref, body) = match path.split_once(':') {
        Some((a, rest)) if a.len() <= 8 && !a.contains(['/', '\\']) => (format!("{a}:…"), rest),
        _ => ("…".into(), path),
    };
    let (p_chars, p_toks, chs) = (
        pref.chars().count(),
        estimate_tokens(&pref),
        body.chars().collect::<Vec<_>>(),
    );
    let mut start = chs.len();
    while start > 0 {
        let cand: String = chs[start - 1..].iter().collect();
        if p_chars + cand.chars().count() > max_chars || p_toks + estimate_tokens(&cand) > max_toks
        {
            break;
        }
        start -= 1;
    }
    format!("{pref}{}", chs[start..].iter().collect::<String>())
}
fn truncate_budget(s: &str, max_chars: usize, max_toks: usize) -> String {
    let (mut out, mut c_cnt, mut t_cnt, mut in_w) = (String::new(), 0usize, 0usize, false);
    for ch in s.chars() {
        let add_t = if ch.is_ascii_alphanumeric() || ch == '_' {
            usize::from(!in_w)
        } else {
            usize::from(!ch.is_whitespace())
        };
        if c_cnt + 1 > max_chars || t_cnt + add_t > max_toks {
            out.push_str("...");
            return out;
        }
        in_w = ch.is_ascii_alphanumeric() || ch == '_';
        c_cnt += 1;
        t_cnt += add_t;
        out.push(ch);
    }
    out
}

#[derive(Debug, Clone, Default)]
pub struct FileDiffHunks {
    pub semantic_hunks: Vec<(usize, usize)>,
    pub body_hunks: Vec<(usize, usize)>,
    pub removed_text: String,
    pub added_text: String,
    pub is_new_file: bool,
}

pub(crate) fn parse_semantic_diff(
    diff: &str,
    alias: &str,
    touched: &mut BTreeSet<String>,
    diff_by_file: &mut HashMap<String, FileDiffHunks>,
) {
    let (mut cur, mut old, mut rem, mut add, mut in_hunk) = (
        String::new(),
        String::new(),
        String::new(),
        String::new(),
        false,
    );
    let (mut cur_span, mut cur_is_new) = ((1usize, 1usize), false);
    let flush = |f: &str,
                 span: (usize, usize),
                 is_new: bool,
                 r: &mut String,
                 a: &mut String,
                 out: &mut BTreeSet<String>,
                 dmap: &mut HashMap<String, FileDiffHunks>| {
        if !f.is_empty() && !is_pruned_rel_path(f) && (!r.is_empty() || !a.is_empty()) {
            let qf = if alias.is_empty() {
                f.to_string()
            } else {
                format!("{alias}:{f}")
            };
            let entry = dmap.entry(qf.clone()).or_default();
            entry.is_new_file |= is_new;
            entry.removed_text.push_str(r);
            entry.added_text.push_str(a);
            let rf = semantic_code_fp(f, r);
            let af = semantic_code_fp(f, a);
            let is_else_log_only = (rf.is_empty()
                && matches!(af.as_str(), "}else{" | "else{")
                && contains_log_call(a))
                || (af.is_empty()
                    && matches!(rf.as_str(), "}else{" | "else{")
                    && contains_log_call(r));
            if rf != af && !is_else_log_only {
                out.insert(qf);
                entry.semantic_hunks.push(span);
                if !is_annotation_only_change(f, r, a) {
                    entry.body_hunks.push(span);
                }
            }
        }
        r.clear();
        a.clear();
    };
    for line in diff.lines() {
        if let Some(rest) = line.strip_prefix("diff --git a/") {
            flush(
                &cur,
                cur_span,
                cur_is_new,
                &mut rem,
                &mut add,
                touched,
                diff_by_file,
            );
            in_hunk = false;
            cur_is_new = false;
            if let Some((a, b)) = rest.split_once(" b/") {
                old = a.trim().into();
                cur = b.trim().into();
            }
        } else if !in_hunk && line.starts_with("new file mode ") {
            cur_is_new = true;
        } else if !in_hunk && line == "--- /dev/null" {
            cur_is_new = true;
            old.clear();
        } else if !in_hunk && line.starts_with("--- a/") {
            old = line[6..].trim().into();
        } else if !in_hunk && line.starts_with("+++ b/") {
            cur = line[6..].trim().into();
        } else if !in_hunk && line == "+++ /dev/null" && !old.is_empty() {
            cur = old.clone();
        } else if line.starts_with("@@ ") {
            flush(
                &cur,
                cur_span,
                cur_is_new,
                &mut rem,
                &mut add,
                touched,
                diff_by_file,
            );
            cur_span = parse_hunk_new_span(line);
            in_hunk = true;
        } else if !in_hunk
            && line.starts_with("Binary files ")
            && !cur.is_empty()
            && !is_pruned_rel_path(&cur)
        {
            touched.insert(if alias.is_empty() {
                cur.clone()
            } else {
                format!("{alias}:{cur}")
            });
        } else if in_hunk {
            if let Some(r) = line.strip_prefix('-') {
                rem.push_str(r);
                rem.push('\n');
            } else if let Some(a) = line.strip_prefix('+') {
                add.push_str(a);
                add.push('\n');
            }
        }
    }
    flush(
        &cur,
        cur_span,
        cur_is_new,
        &mut rem,
        &mut add,
        touched,
        diff_by_file,
    );
}

fn parse_hunk_new_span(header: &str) -> (usize, usize) {
    let Some(after_plus) = header.split_once(" +").map(|(_, r)| r) else {
        return (1, 1);
    };
    let token = after_plus.split_whitespace().next().unwrap_or("1");
    let (start_s, count_s) = token.split_once(',').unwrap_or((token, "1"));
    let start = start_s.parse::<usize>().unwrap_or(1).max(1);
    let count = count_s.parse::<usize>().unwrap_or(1);
    if count == 0 {
        (start, start)
    } else {
        (start, start + count - 1)
    }
}

fn contains_log_call(src: &str) -> bool {
    [
        "log.",
        "logger.",
        "console.",
        "println!",
        "eprintln!",
        "log::",
        "tracing::",
    ]
    .iter()
    .any(|p| src.contains(p))
}

fn is_annotation_only_change(file: &str, rem: &str, add: &str) -> bool {
    let mut saw_any = false;
    for chunk in [rem, add] {
        for raw in chunk.lines() {
            let t = raw.trim();
            if t.is_empty() || semantic_code_fp(file, t).is_empty() {
                continue;
            }
            saw_any = true;
            if !t.starts_with('@') {
                return false;
            }
        }
    }
    saw_any
}

pub(crate) fn removed_mentions_http_path(file: &str, rem: &str, canon_path: &str) -> bool {
    if rem.contains(canon_path) {
        return true;
    }
    let (is_rs, b, mut i) = (
        file.to_ascii_lowercase().ends_with(".rs"),
        rem.as_bytes(),
        0usize,
    );
    while i < b.len() {
        if let Some(end) = skip_code_literal(b, i, is_rs) {
            let tok = &rem[i..end];
            if let Some((_, inner)) = tok.split_once(['"', '\'', '`']) {
                if let Some((lit, _)) = inner.rsplit_once(['"', '\'', '`']) {
                    if lit.contains('/') {
                        let cl = canonicalize_http_path(lit);
                        if cl == canon_path
                            || (cl != "/"
                                && cl.chars().any(|c| c.is_ascii_alphanumeric())
                                && canon_path.ends_with(&cl))
                        {
                            return true;
                        }
                    }
                }
            }
            i = end;
        } else {
            i += 1;
        }
    }
    false
}

pub(crate) fn semantic_code_fp(file: &str, src: &str) -> String {
    let lower = file.to_ascii_lowercase();
    let (is_rs, is_sql, hash_cmt) = (
        lower.ends_with(".rs"),
        lower.ends_with(".sql"),
        [".py", ".sh", ".yml", ".yaml", ".toml"]
            .iter()
            .any(|e| lower.ends_with(e)),
    );
    let (b, mut no_cmt, mut i) = (src.as_bytes(), Vec::with_capacity(src.len()), 0usize);
    while i < b.len() {
        if b[i..].starts_with(b"<!--") {
            i = b[i + 4..]
                .windows(3)
                .position(|w| w == b"-->")
                .map_or(b.len(), |p| i + 7 + p);
            no_cmt.push(b'\n');
        } else if b[i..].starts_with(b"/*") {
            i = b[i + 2..]
                .windows(2)
                .position(|w| w == b"*/")
                .map_or(b.len(), |p| i + 4 + p);
            no_cmt.push(b'\n');
        } else if b[i..].starts_with(b"//")
            || (is_sql && b[i..].starts_with(b"--"))
            || (hash_cmt && b[i] == b'#')
        {
            while i < b.len() && b[i] != b'\n' {
                i += 1;
            }
        } else if let Some(end) = skip_code_literal(b, i, is_rs) {
            no_cmt.extend_from_slice(&b[i..end]);
            i = end;
        } else {
            no_cmt.push(b[i]);
            i += 1;
        }
    }
    let clean = strip_pure_logs(&String::from_utf8_lossy(&no_cmt), is_rs);
    let (mut out, mut prev_w, mut saw_ws) = (String::with_capacity(clean.len()), false, false);
    for ch in clean.chars() {
        if ch.is_whitespace() {
            saw_ws = true;
        } else {
            let is_w = ch.is_alphanumeric() || matches!(ch, '_' | '$');
            if saw_ws && prev_w && is_w {
                out.push(' ');
            }
            out.push(ch);
            prev_w = is_w;
            saw_ws = false;
        }
    }
    out
}

fn strip_pure_logs(s: &str, is_rs: bool) -> String {
    let (b, mut out, mut i, mut at_stmt) =
        (s.as_bytes(), Vec::with_capacity(s.len()), 0usize, true);
    while i < b.len() {
        if b[i].is_ascii_whitespace() {
            if b[i] == b'\n' {
                at_stmt = true;
            }
            out.push(b[i]);
            i += 1;
            continue;
        }
        if at_stmt {
            if let Some(end) = match_pure_log_stmt(s, i, is_rs) {
                i = end;
                at_stmt = true;
                continue;
            }
        }
        if let Some(end) = skip_code_literal(b, i, is_rs) {
            out.extend_from_slice(&b[i..end]);
            i = end;
            at_stmt = false;
        } else {
            at_stmt = matches!(b[i], b';' | b'{' | b'}');
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn match_pure_log_stmt(s: &str, start: usize, is_rs: bool) -> Option<usize> {
    let rest = &s[start..];
    let hlen = [
        "console.log",
        "console.info",
        "console.warn",
        "console.debug",
        "console.error",
        "console.trace",
        "println!",
        "eprintln!",
        "dbg!",
    ]
    .into_iter()
    .find(|p| rest.starts_with(p))
    .map(str::len)
    .or_else(|| {
        for pref in ["logger.", "log."] {
            if let Some(a) = rest.strip_prefix(pref) {
                let n = a
                    .bytes()
                    .take_while(|c| c.is_ascii_alphanumeric() || *c == b'_')
                    .count();
                if n > 0
                    && (pref == "logger."
                        || matches!(
                            &a[..n],
                            "log"
                                | "info"
                                | "warn"
                                | "warning"
                                | "debug"
                                | "error"
                                | "trace"
                                | "fatal"
                        ))
                {
                    return Some(pref.len() + n);
                }
            }
        }
        for pref in ["log::", "tracing::"] {
            if let Some(a) = rest.strip_prefix(pref) {
                let n = a
                    .bytes()
                    .take_while(|c| c.is_ascii_alphanumeric() || *c == b'_')
                    .count();
                if n > 0 && a.as_bytes().get(n) == Some(&b'!') {
                    return Some(pref.len() + n + 1);
                }
            }
        }
        None
    })?;
    let (b, mut i, mut depth) = (s.as_bytes(), start + hlen, 0i32);
    while i < b.len() && b[i].is_ascii_whitespace() {
        i += 1;
    }
    if b.get(i) != Some(&b'(') {
        return None;
    }
    while i < b.len() {
        if let Some(end) = skip_code_literal(b, i, is_rs) {
            i = end;
            continue;
        }
        if b[i] == b'(' {
            depth += 1;
        } else if b[i] == b')' {
            depth -= 1;
            if depth == 0 {
                i += 1;
                break;
            }
        }
        i += 1;
    }
    if depth != 0 {
        return None;
    }
    while i < b.len() && matches!(b[i], b' ' | b'\t' | b'\r') {
        i += 1;
    }
    if b.get(i) == Some(&b';') {
        i += 1;
    }
    (i >= b.len() || matches!(b[i], b'\n' | b'}' | b' ' | b'\t' | b'\r')).then_some(i)
}

fn skip_code_literal(b: &[u8], i: usize, is_rs: bool) -> Option<usize> {
    if !is_rs && b[i..].starts_with(b"\"\"\"") {
        return Some(
            b[i + 3..]
                .windows(3)
                .position(|w| w == b"\"\"\"")
                .map_or(b.len(), |p| i + 6 + p),
        );
    }
    if is_rs && b[i] == b'r' && b.get(i + 1).is_some_and(|c| *c == b'"' || *c == b'#') {
        let hcnt = b[i + 1..].iter().take_while(|&&c| c == b'#').count();
        if b.get(i + 1 + hcnt) == Some(&b'"') {
            let mut close = vec![b'"'];
            close.resize(1 + hcnt, b'#');
            return Some(
                b[i + 2 + hcnt..]
                    .windows(close.len())
                    .position(|w| w == close.as_slice())
                    .map_or(b.len(), |p| i + 2 + hcnt + p + close.len()),
            );
        }
    }
    if b[i] == b'"' || (!is_rs && matches!(b[i], b'\'' | b'`')) {
        return Some(skip_quoted(b, i));
    }
    (is_rs && b[i] == b'\'').then(|| skip_rust_char_or_lifetime(b, i))
}
fn skip_quoted(b: &[u8], start: usize) -> usize {
    let (q, mut i) = (b[start], start + 1);
    while i < b.len() {
        if b[i] == b'\\' {
            i = (i + 2).min(b.len());
        } else if b[i] == q {
            return i + 1;
        } else {
            i += 1;
        }
    }
    b.len()
}
fn skip_rust_char_or_lifetime(b: &[u8], start: usize) -> usize {
    if b.get(start + 1) == Some(&b'\\') {
        for i in (start + 2)..b.len().min(start + 11) {
            if b[i] == b'\'' {
                return i + 1;
            }
        }
        return start + 1;
    }
    std::str::from_utf8(&b[start + 1..])
        .ok()
        .and_then(|r| {
            let mut c = r.chars();
            match (c.next(), c.next()) {
                (Some(ch), Some('\'')) => Some(start + 2 + ch.len_utf8()),
                _ => None,
            }
        })
        .unwrap_or(start + 1)
}
