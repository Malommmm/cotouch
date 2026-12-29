use crate::extractors::{normalize_disk_path, rel_under_root};
use crate::schema::{AnchorBindState, ReqStatus};
use crate::{CotouchError, Result, Store};
use rusqlite::{params, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReqAddInput {
    pub req_id: String,
    pub status: ReqStatus,
    pub supersedes_version: Option<i64>,
    pub title: String,
    pub rule_summary: String,
    pub change_reason: String,
    pub anchor_targets: Vec<(String, String)>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReqAnchorEntry {
    pub anchor_id: String,
    pub file: String,
    pub target_id: String,
    pub ast_fingerprint: String,
    pub bind_state: AnchorBindState,
    pub start_line: Option<usize>,
    pub end_line: Option<usize>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReqTimelineEntry {
    pub req_id: String,
    pub version: i64,
    pub status: ReqStatus,
    pub superseded_by: String,
    pub title: String,
    pub rule_summary: String,
    pub change_reason: String,
    pub commit_sha: String,
    pub created_at: String,
    pub anchors: Vec<ReqAnchorEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct LedgerAnchorRecord {
    anchor_id: String,
    file: String,
    target_id: String,
    ast_fingerprint: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum TimelineAdrEvent {
    AddRequirement {
        req_id: String,
        version: i64,
        status: ReqStatus,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        supersedes_version: Option<i64>,
        title: String,
        rule_summary: String,
        #[serde(default)]
        change_reason: String,
        #[serde(default)]
        commit_sha: String,
        created_at: String,
        #[serde(default)]
        updated_at: i64,
        #[serde(default)]
        anchors: Vec<LedgerAnchorRecord>,
    },
    BindAnchor {
        req_id: String,
        version: i64,
        updated_at: i64,
        anchor: LedgerAnchorRecord,
    },
}

pub fn resolve_external_ledger_path(repo_root: &Path) -> Result<(String, PathBuf)> {
    let norm_root = normalize_disk_path(repo_root);
    let repo_id = derive_repo_id(repo_root, &norm_root);
    let base = match std::env::var_os("COTOUCH_LEDGER_DIR") {
        Some(v) if !v.to_string_lossy().trim().is_empty() => PathBuf::from(v),
        _ => default_home_dir().join(".cotouch").join("ledgers"),
    };
    Ok((repo_id.clone(), base.join(&repo_id).join("timeline.jsonl")))
}

pub fn sync_external_timeline_to_store(repo_root: &Path, store: &mut Store) -> Result<()> {
    let (_, ledger_path) = resolve_external_ledger_path(repo_root)?;
    if !ledger_path.is_file() {
        return Ok(());
    }
    let (events, mut anchored_files, mut ledger_ts) = (
        read_ledger_events(&ledger_path)?,
        BTreeSet::new(),
        BTreeMap::new(),
    );
    {
        let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
        let prev_anchors: BTreeMap<String, (String, String, i64)> = tx
            .prepare("SELECT anchor_id, target_id, ast_fingerprint, updated_at FROM req_anchors WHERE bind_state != 'RETIRED'")?
            .query_map([], |r| Ok((r.get::<_, String>(0)?, (r.get(1)?, r.get(2)?, r.get(3)?))))?.collect::<std::result::Result<_, _>>()?;
        tx.execute_batch("DELETE FROM req_anchors; DELETE FROM req_timeline;")?;
        for ev in events {
            match ev {
                TimelineAdrEvent::AddRequirement {
                    req_id,
                    version,
                    status,
                    supersedes_version,
                    title,
                    rule_summary,
                    change_reason,
                    commit_sha,
                    created_at,
                    updated_at,
                    anchors,
                } => {
                    tx.execute("INSERT INTO req_timeline (req_id, version, status, superseded_by, title, rule_summary, change_reason, commit_sha, created_at) VALUES (?1, ?2, ?3, '', ?4, ?5, ?6, ?7, ?8) ON CONFLICT(req_id, version) DO UPDATE SET status = excluded.status, title = excluded.title, rule_summary = excluded.rule_summary, change_reason = excluded.change_reason, commit_sha = excluded.commit_sha, created_at = excluded.created_at", params![req_id, version, status, title, rule_summary, change_reason, commit_sha, created_at])?;
                    if let Some(old_ver) = supersedes_version {
                        tx.execute("UPDATE req_timeline SET status = 'SUPERSEDED', superseded_by = ?3 WHERE req_id = ?1 AND version = ?2", params![req_id, old_ver, format!("{req_id}@v{version}")])?;
                    }
                    for anc in anchors {
                        anchored_files.insert(anc.file.clone());
                        ledger_ts.insert(anc.anchor_id.clone(), updated_at);
                        upsert_anchor_row(&tx, &req_id, version, &anc, updated_at)?;
                    }
                }
                TimelineAdrEvent::BindAnchor {
                    req_id,
                    version,
                    updated_at,
                    anchor,
                } => {
                    let ok: i64 = tx.query_row("SELECT EXISTS(SELECT 1 FROM req_timeline WHERE req_id = ?1 AND version = ?2)", params![req_id, version], |r| r.get(0))?;
                    if ok > 0 {
                        anchored_files.insert(anchor.file.clone());
                        ledger_ts.insert(anchor.anchor_id.clone(), updated_at);
                        upsert_anchor_row(&tx, &req_id, version, &anchor, updated_at)?;
                    }
                }
            }
        }
        for (anc_id, (snap_tid, snap_fp, snap_ts)) in prev_anchors {
            if ledger_ts
                .get(&anc_id)
                .is_some_and(|&ev_ts| snap_ts >= ev_ts)
            {
                tx.execute("UPDATE req_anchors SET target_id = ?1, ast_fingerprint = ?2, updated_at = ?3 WHERE anchor_id = ?4", params![snap_tid, snap_fp, snap_ts, anc_id])?;
            }
        }
        tx.commit()?;
    }
    for file in anchored_files {
        let _ = rebind_anchors_by_fingerprint(store, &file)?;
    }
    Ok(())
}

pub fn add_requirement_event(
    repo_root: &Path,
    store: &mut Store,
    input: &ReqAddInput,
) -> Result<i64> {
    let (req_id, title, rule_summary) = (
        require_non_empty(&input.req_id, "req_id")?,
        require_non_empty(&input.title, "title")?,
        require_non_empty(&input.rule_summary, "rule_summary")?,
    );
    sync_external_timeline_to_store(repo_root, store)?;
    let (_, ledger_path) = resolve_external_ledger_path(repo_root)?;
    let max_store: i64 = store.conn().query_row(
        "SELECT COALESCE(MAX(version), 0) FROM req_timeline WHERE req_id = ?1",
        params![req_id],
        |r| r.get(0),
    )?;
    let next_version = max_store + 1;
    if let Some(old_ver) = input.supersedes_version {
        let exists: i64 = store.conn().query_row(
            "SELECT EXISTS(SELECT 1 FROM req_timeline WHERE req_id = ?1 AND version = ?2)",
            params![req_id, old_ver],
            |r| r.get(0),
        )?;
        if old_ver < 1 || old_ver >= next_version || exists == 0 {
            return Err(format!("invalid supersedes_version {old_ver} for {req_id}").into());
        }
    }
    let anchors = input
        .anchor_targets
        .iter()
        .map(|(rf, rt)| build_ledger_anchor(repo_root, store, &req_id, next_version, rf, rt))
        .collect::<Result<Vec<_>>>()?;
    let (now_secs, norm_root) = (unix_now_secs(), normalize_disk_path(repo_root));
    let commit_sha = if has_own_git(repo_root, &norm_root) {
        run_git_isolated(&norm_root, &["rev-parse", "HEAD"])
            .ok()
            .and_then(|s| {
                s.lines()
                    .next()
                    .map(str::trim)
                    .filter(|l| is_hex_sha(l))
                    .map(str::to_ascii_lowercase)
            })
            .unwrap_or_default()
    } else {
        String::new()
    };
    append_ledger_event(
        &ledger_path,
        &TimelineAdrEvent::AddRequirement {
            req_id,
            version: next_version,
            status: input.status,
            supersedes_version: input.supersedes_version,
            title,
            rule_summary,
            change_reason: input.change_reason.trim().to_string(),
            commit_sha,
            created_at: format_utc_iso8601(now_secs),
            updated_at: now_secs as i64,
            anchors,
        },
    )?;
    sync_external_timeline_to_store(repo_root, store)?;
    Ok(next_version)
}

pub fn bind_requirement_anchor(
    repo_root: &Path,
    store: &mut Store,
    req_id: &str,
    req_version: Option<i64>,
    file: &str,
    target_id: &str,
) -> Result<String> {
    let clean_req = require_non_empty(req_id, "req_id")?;
    sync_external_timeline_to_store(repo_root, store)?;
    let version: i64 = match req_version {
        Some(v) => store
            .conn()
            .query_row(
                "SELECT version FROM req_timeline WHERE req_id = ?1 AND version = ?2",
                params![clean_req, v],
                |r| r.get(0),
            )
            .map_err(|_| {
                CotouchError::Message(format!("requirement {clean_req}@v{v} not found"))
            })?,
        None => store
            .conn()
            .query_row(
                "SELECT version FROM req_timeline WHERE req_id = ?1 ORDER BY version DESC LIMIT 1",
                params![clean_req],
                |r| r.get(0),
            )
            .map_err(|_| CotouchError::Message(format!("requirement {clean_req} not found")))?,
    };
    let anchor = build_ledger_anchor(repo_root, store, &clean_req, version, file, target_id)?;
    let (anchor_id, (_, ledger_path)) = (
        anchor.anchor_id.clone(),
        resolve_external_ledger_path(repo_root)?,
    );
    let prev_ts: i64 = store
        .conn()
        .query_row(
            "SELECT COALESCE(MAX(updated_at), 0) FROM req_anchors WHERE anchor_id = ?1",
            params![anchor_id],
            |r| r.get(0),
        )
        .unwrap_or(0);
    let updated_at = (unix_now_secs() as i64).max(prev_ts + 1);
    append_ledger_event(
        &ledger_path,
        &TimelineAdrEvent::BindAnchor {
            req_id: clean_req,
            version,
            updated_at,
            anchor,
        },
    )?;
    sync_external_timeline_to_store(repo_root, store)?;
    Ok(anchor_id)
}

pub fn rebind_anchors_by_fingerprint(store: &mut Store, file: &str) -> Result<usize> {
    let raw_norm = file.trim().replace('\\', "/");
    let norm = raw_norm.strip_prefix("./").unwrap_or(&raw_norm);
    let store_file = resolve_store_file_key(store, norm);
    let regions = query_file_regions(store, &store_file, norm)?;
    let node_ids: BTreeSet<String> = store
        .conn()
        .prepare("SELECT node_id FROM nodes WHERE file = ?1")?
        .query_map(params![store_file], |r| r.get(0))?
        .collect::<std::result::Result<_, _>>()?;
    let has_digest: i64 = store
        .conn()
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM file_digests WHERE file = ?1)",
            params![store_file],
            |r| r.get(0),
        )
        .unwrap_or(0);
    let anchors: Vec<(String, String, String, i64)> = store.conn().prepare("SELECT anchor_id, target_id, ast_fingerprint, updated_at FROM req_anchors WHERE file = ?1 AND bind_state != 'RETIRED'")?
        .query_map(params![store_file], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?.collect::<std::result::Result<_, _>>()?;
    if anchors.is_empty() {
        return Ok(0);
    }

    let (is_file_indexed, now_ts, mut bound_count) = (
        !regions.is_empty() || !node_ids.is_empty() || has_digest > 0,
        unix_now_secs() as i64,
        0usize,
    );
    let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
    {
        let mut upd = tx.prepare("UPDATE req_anchors SET target_id = ?1, ast_fingerprint = ?2, bind_state = ?3, updated_at = ?4 WHERE anchor_id = ?5")?;
        for (anc_id, target_id, ast_fp, prev_ts) in anchors {
            let (row_ts, short_target) =
                (now_ts.max(prev_ts), format!("{store_file}::{target_id}"));
            if let Some((m_rid, m_fp)) = regions
                .iter()
                .find(|(rid, fp)| (rid == &target_id || rid == &short_target) && fp == &ast_fp)
                .or_else(|| {
                    regions
                        .iter()
                        .find(|(rid, _)| rid == &target_id || rid == &short_target)
                })
            {
                upd.execute(params![m_rid, m_fp, AnchorBindState::Bound, row_ts, anc_id])?;
                bound_count += 1;
                continue;
            }
            if !ast_fp.is_empty() {
                let mut cands = regions.iter().filter(|(rid, fp)| {
                    fp == &ast_fp
                        && (target_id.ends_with("::#skeleton") || !rid.ends_with("::#skeleton"))
                });
                if let (Some((m_rid, m_fp)), None) = (cands.next(), cands.next()) {
                    upd.execute(params![m_rid, m_fp, AnchorBindState::Bound, row_ts, anc_id])?;
                    bound_count += 1;
                    continue;
                }
            }
            let file_wide = ["", "*"].contains(&target_id.as_str())
                || target_id == store_file
                || target_id == format!("file:{store_file}");
            if node_ids.contains(&target_id) || (file_wide && is_file_indexed) {
                upd.execute(params![
                    target_id,
                    ast_fp,
                    AnchorBindState::Bound,
                    row_ts,
                    anc_id
                ])?;
                bound_count += 1;
            } else if is_file_indexed {
                upd.execute(params![
                    target_id,
                    ast_fp,
                    AnchorBindState::NeedsReview,
                    row_ts,
                    anc_id
                ])?;
            }
        }
    }
    tx.commit()?;
    Ok(bound_count)
}

pub fn query_git_region_history_on_demand(
    repo_root: &Path,
    file: &str,
    start_line: usize,
    end_line: usize,
    max_count: usize,
) -> Result<Vec<String>> {
    if start_line < 1 || end_line < start_line {
        return Err(format!("invalid line range {start_line}..={end_line}").into());
    }
    let ((clean_rel, _), norm_root) = (
        sanitize_repo_file(repo_root, None, file)?,
        normalize_disk_path(repo_root),
    );
    if !has_own_git(repo_root, &norm_root) {
        return Err("repository root has no .git directory".into());
    }
    let (limit, range_spec) = (
        max_count.clamp(1, 50).to_string(),
        format!("{start_line},{end_line}:{clean_rel}"),
    );
    let out = run_git_isolated(
        &norm_root,
        &[
            "log",
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--no-patch",
            "--pretty=format:%h%x20%ad%x20%s",
            "--date=short",
            "-n",
            &limit,
            "-L",
            &range_spec,
        ],
    )?;
    Ok(out
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .map(String::from)
        .collect())
}

pub fn list_requirements(
    store: &Store,
    filter_file: Option<&str>,
) -> Result<Vec<ReqTimelineEntry>> {
    let norm_filter = filter_file
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| s.replace('\\', "/").trim_start_matches("./").to_string());
    let mut anchor_stmt = store.conn().prepare("SELECT anchor_id, file, target_id, ast_fingerprint, bind_state FROM req_anchors WHERE req_id = ?1 AND req_version = ?2 ORDER BY file ASC, target_id ASC")?;
    let mut stmt = store.conn().prepare("SELECT req_id, version, status, superseded_by, title, rule_summary, change_reason, commit_sha, created_at FROM req_timeline ORDER BY req_id ASC, version ASC")?;
    let raw_rows = stmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, i64>(1)?,
                r.get::<_, ReqStatus>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, String>(4)?,
                r.get::<_, String>(5)?,
                r.get::<_, String>(6)?,
                r.get::<_, String>(7)?,
                r.get::<_, String>(8)?,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;

    let (mut all, mut matched_reqs) = (Vec::with_capacity(raw_rows.len()), BTreeSet::new());
    for (
        req_id,
        version,
        status,
        superseded_by,
        title,
        rule_summary,
        change_reason,
        commit_sha,
        created_at,
    ) in raw_rows
    {
        let anchors = anchor_stmt
            .query_map(params![req_id, version], |r| {
                let (file, target_id): (String, String) = (r.get(1)?, r.get(2)?);
                let (start_line, end_line) = lookup_target_span(store, &file, &target_id);
                Ok(ReqAnchorEntry {
                    anchor_id: r.get(0)?,
                    file,
                    target_id,
                    ast_fingerprint: r.get(3)?,
                    bind_state: r.get(4)?,
                    start_line,
                    end_line,
                })
            })?
            .collect::<std::result::Result<Vec<_>, _>>()?;
        if norm_filter
            .as_deref()
            .is_some_and(|flt| anchors.iter().any(|a| file_matches_filter(&a.file, flt)))
        {
            matched_reqs.insert(req_id.clone());
        }
        all.push(ReqTimelineEntry {
            req_id,
            version,
            status,
            superseded_by,
            title,
            rule_summary,
            change_reason,
            commit_sha,
            created_at,
            anchors,
        });
    }
    if norm_filter.is_some() {
        all.retain(|e| matched_reqs.contains(&e.req_id));
    }
    Ok(all)
}

pub fn export_client_timeline_markdown(store: &Store, filter_file: Option<&str>) -> Result<String> {
    let entries = list_requirements(store, filter_file)?;
    let mut out = String::from("# Requirement Evolution Timeline\n");
    if entries.is_empty() {
        out.push_str("\n_No requirement events recorded._\n");
        return Ok(out);
    }
    let mut grouped: BTreeMap<&str, Vec<&ReqTimelineEntry>> = BTreeMap::new();
    for e in &entries {
        grouped.entry(e.req_id.as_str()).or_default().push(e);
    }
    for (req_id, vers) in grouped {
        let chain = vers
            .iter()
            .map(|v| format!("v{} ({})", v.version, v.status))
            .collect::<Vec<_>>()
            .join(" -> ");
        let _ = writeln!(out, "\n## {req_id}\n- Evolution: `{chain}`");
        for v in vers {
            let badge = if v.status == ReqStatus::Superseded && !v.superseded_by.is_empty() {
                format!("SUPERSEDED by {}", v.superseded_by)
            } else {
                v.status.to_string()
            };
            let sup_note = if v.superseded_by.is_empty() {
                String::new()
            } else {
                format!(" (superseded by `{}`)", v.superseded_by)
            };
            let sha = if v.commit_sha.is_empty() {
                "uncommitted"
            } else {
                &v.commit_sha
            };
            let _ = writeln!(out, "\n### {}@v{} [{badge}] — {}\n- Status: `{}`{sup_note}\n- Created At: `{}`\n- Commit: `{sha}`\n- Rule Summary: {}", v.req_id, v.version, v.title, v.status, v.created_at, v.rule_summary);
            if !v.change_reason.is_empty() {
                let _ = writeln!(out, "- Change Reason: {}", v.change_reason);
            }
            if !v.anchors.is_empty() {
                out.push_str("- Code Anchors:\n");
                for a in &v.anchors {
                    let span = match (a.start_line, a.end_line) {
                        (Some(sl), Some(el)) => format!(" [L{sl}-L{el}]"),
                        _ => String::new(),
                    };
                    let _ = writeln!(
                        out,
                        "  - `{}` :: `{}`{} (`{}`)",
                        a.file, a.target_id, span, a.bind_state
                    );
                }
            }
        }
    }
    Ok(out)
}

fn build_ledger_anchor(
    repo_root: &Path,
    store: &Store,
    req_id: &str,
    ver: i64,
    raw_file: &str,
    raw_target: &str,
) -> Result<LedgerAnchorRecord> {
    let (clean_rel, store_file) = sanitize_repo_file(repo_root, Some(store), raw_file)?;
    let (target_id, ast_fingerprint) =
        resolve_anchor_in_store(store, &store_file, &clean_rel, raw_target)?;
    Ok(LedgerAnchorRecord {
        anchor_id: make_anchor_id(req_id, ver, &store_file, &target_id),
        file: store_file,
        target_id,
        ast_fingerprint,
    })
}
fn require_non_empty(val: &str, field: &str) -> Result<String> {
    let t = val.trim();
    if t.is_empty() {
        Err(format!("{field} must not be empty").into())
    } else {
        Ok(t.to_string())
    }
}
fn is_hex_sha(s: &str) -> bool {
    s.len() >= 7 && s.chars().all(|c| c.is_ascii_hexdigit())
}
fn has_own_git(repo_root: &Path, norm_root: &Path) -> bool {
    repo_root.join(".git").exists() || norm_root.join(".git").exists()
}
fn default_home_dir() -> PathBuf {
    let home = if cfg!(windows) {
        std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME"))
    } else {
        std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE"))
    };
    home.filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
}
fn derive_repo_id(repo_root: &Path, norm_root: &Path) -> String {
    if has_own_git(repo_root, norm_root) {
        if let Ok(out) = run_git_isolated(
            norm_root,
            &[
                "rev-list",
                "--max-parents=0",
                "--date-order",
                "--reverse",
                "HEAD",
            ],
        ) {
            if let Some(sha) = out.lines().map(str::trim).find(|l| is_hex_sha(l)) {
                return sha.to_ascii_lowercase();
            }
        }
    }
    format!(
        "{:x}",
        Sha256::digest(norm_root.to_string_lossy().as_bytes())
    )[..24]
        .to_string()
}
fn run_git_isolated(norm_root: &Path, args: &[&str]) -> Result<String> {
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(norm_root).args(args);
    if let Some(parent) = norm_root.parent() {
        cmd.env("GIT_CEILING_DIRECTORIES", parent);
    }
    let out = cmd.output()?;
    if !out.status.success() {
        return Err(format!(
            "git failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        )
        .into());
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}
fn sanitize_repo_file(
    repo_root: &Path,
    store: Option<&Store>,
    raw_file: &str,
) -> Result<(String, String)> {
    let trimmed = raw_file.trim();
    if trimmed.is_empty() || trimmed.starts_with('-') {
        return Err(format!("invalid file path '{raw_file}'").into());
    }
    let (alias_opt, raw_rel, norm_root) = match trimmed.split_once(':') {
        Some((a, rest)) if a.len() > 1 && !a.contains(['/', '\\']) => {
            let peer_root = store
                .and_then(|st| {
                    st.conn()
                        .query_row(
                            "SELECT value FROM meta WHERE key = 'active_peers_json'",
                            [],
                            |r| r.get::<_, String>(0),
                        )
                        .ok()
                })
                .and_then(|s| serde_json::from_str::<Vec<(String, String)>>(&s).ok())
                .and_then(|ps| {
                    ps.into_iter()
                        .find(|(pa, _)| pa == a)
                        .map(|(_, p)| normalize_disk_path(Path::new(&p)))
                })
                .ok_or_else(|| {
                    CotouchError::Message(format!(
                        "unauthorized or unknown peer alias '{a}' in '{raw_file}'"
                    ))
                })?;
            (Some(a), rest.trim(), peer_root)
        }
        _ => (None, trimmed, normalize_disk_path(repo_root)),
    };
    if raw_rel.is_empty() || raw_rel.starts_with('-') {
        return Err(format!("invalid file path '{raw_file}'").into());
    }
    let req_path = Path::new(raw_rel);
    if req_path
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(
            format!("path '{raw_file}' escapes repository root (root-only boundary)").into(),
        );
    }
    let candidate = if req_path.is_absolute() {
        canonicalize_with_missing_tail(req_path)
    } else {
        let mut rel_buf = PathBuf::new();
        for comp in req_path.components() {
            match comp {
                Component::CurDir => {}
                Component::Normal(s) => rel_buf.push(s),
                _ => return Err(format!("path '{raw_file}' escapes repository root").into()),
            }
        }
        canonicalize_with_missing_tail(&norm_root.join(rel_buf))
    };
    let clean_rel = rel_under_root(&candidate, &norm_root).ok_or_else(|| {
        CotouchError::Message(format!("path '{raw_file}' escapes repository root"))
    })?;
    if clean_rel.starts_with('-') || clean_rel.contains(':') {
        return Err(format!("invalid relative file path '{clean_rel}'").into());
    }
    let store_file = match (store, alias_opt) {
        (Some(st), None) => resolve_store_file_key(st, &clean_rel),
        (_, Some(a)) => format!("{a}:{clean_rel}"),
        _ => clean_rel.clone(),
    };
    Ok((clean_rel, store_file))
}
fn canonicalize_with_missing_tail(path: &Path) -> PathBuf {
    let (mut cur, mut tail) = (path, Vec::new());
    while !cur.exists() {
        let (Some(name), Some(parent)) = (cur.file_name(), cur.parent()) else {
            break;
        };
        tail.push(name.to_os_string());
        cur = parent;
    }
    let mut base = if cur.exists() {
        normalize_disk_path(cur)
    } else {
        cur.to_path_buf()
    };
    for seg in tail.into_iter().rev() {
        base.push(seg);
    }
    base
}
fn resolve_store_file_key(store: &Store, clean_rel: &str) -> String {
    let exact: i64 = store.conn().query_row("SELECT EXISTS(SELECT 1 FROM page_regions WHERE file = ?1 UNION SELECT 1 FROM nodes WHERE file = ?1 UNION SELECT 1 FROM file_digests WHERE file = ?1 UNION SELECT 1 FROM req_anchors WHERE file = ?1)", params![clean_rel], |r| r.get(0)).unwrap_or(0);
    if exact > 0 || clean_rel.contains(':') {
        return clean_rel.to_string();
    }
    let suffix = format!(":{clean_rel}");
    let n = suffix.chars().count() as i64;
    store.conn().query_row("SELECT file FROM (SELECT file FROM page_regions UNION SELECT file FROM nodes UNION SELECT file FROM file_digests) WHERE length(file) > ?1 AND substr(file, length(file) - ?1 + 1) = ?2 AND instr(substr(file, 1, length(file) - ?1), '/') = 0 ORDER BY file ASC LIMIT 1", params![n, suffix], |r| r.get(0)).ok().unwrap_or_else(|| clean_rel.to_string())
}
fn query_file_regions(
    store: &Store,
    store_file: &str,
    clean_rel: &str,
) -> Result<Vec<(String, String)>> {
    store.conn().prepare("SELECT region_id, ast_fingerprint FROM page_regions WHERE file = ?1 OR file = ?2 ORDER BY start_line ASC")?
        .query_map(params![store_file, clean_rel], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<Vec<_>, _>>().map_err(Into::into)
}
fn resolve_anchor_in_store(
    store: &Store,
    store_file: &str,
    clean_rel: &str,
    raw_target: &str,
) -> Result<(String, String)> {
    let t = raw_target.trim();
    if t.is_empty() || t == "*" {
        return Ok(("*".to_string(), String::new()));
    }
    let regions = query_file_regions(store, store_file, clean_rel)?;
    let (p1, p2, slug) = (
        format!("{store_file}::{t}"),
        format!("{clean_rel}::{t}"),
        t.strip_prefix('#'),
    );
    if let Some((rid, fp)) = regions
        .iter()
        .find(|(rid, _)| rid == t || rid == &p1 || rid == &p2)
        .or_else(|| {
            regions.iter().find(|(rid, _)| {
                rid.eq_ignore_ascii_case(t)
                    || rid.eq_ignore_ascii_case(&p1)
                    || slug.is_some_and(|sn| {
                        rid.rsplit_once('#')
                            .is_some_and(|(_, s)| s.eq_ignore_ascii_case(sn))
                    })
            })
        })
    {
        return Ok((rid.clone(), fp.clone()));
    }
    Ok((
        if t.contains(':') || t == store_file || t == clean_rel {
            t.to_string()
        } else {
            p1
        },
        String::new(),
    ))
}
fn lookup_target_span(
    store: &Store,
    file: &str,
    target_id: &str,
) -> (Option<usize>, Option<usize>) {
    let short = format!("{file}::{target_id}");
    for (sql, p3) in [
        ("SELECT start_line, end_line FROM page_regions WHERE file = ?1 AND (region_id = ?2 OR region_id = ?3) LIMIT 1", short.as_str()),
        ("SELECT start_line, end_line FROM nodes WHERE file = ?1 AND (node_id = ?2 OR node_id = ?3) AND start_line > 0 LIMIT 1", target_id),
    ] {
        if let Ok((sl, el)) = store.conn().query_row(sql, params![file, target_id, p3], |r| Ok((r.get::<_, usize>(0)?, r.get::<_, usize>(1)?))) {
            if sl >= 1 && el >= sl { return (Some(sl), Some(el)); }
        }
    }
    (None, None)
}
fn file_matches_filter(anchor_file: &str, norm_filter: &str) -> bool {
    anchor_file == norm_filter
        || anchor_file
            .rsplit_once(':')
            .is_some_and(|(a, rest)| !a.contains('/') && rest == norm_filter)
}
fn upsert_anchor_row(
    tx: &rusqlite::Connection,
    req_id: &str,
    ver: i64,
    anc: &LedgerAnchorRecord,
    updated_at: i64,
) -> Result<()> {
    tx.execute(
        "INSERT INTO req_anchors (anchor_id, req_id, req_version, file, target_id, ast_fingerprint, bind_state, updated_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, 'BOUND', ?7) ON CONFLICT(anchor_id) DO UPDATE SET file = excluded.file, target_id = excluded.target_id, ast_fingerprint = excluded.ast_fingerprint, bind_state = 'BOUND', updated_at = excluded.updated_at",
        params![anc.anchor_id, req_id, ver, anc.file, anc.target_id, anc.ast_fingerprint, updated_at],
    )?;
    Ok(())
}
fn read_ledger_events(path: &Path) -> Result<Vec<TimelineAdrEvent>> {
    String::from_utf8_lossy(&fs::read(path)?)
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .map(|l| serde_json::from_str(l).map_err(Into::into))
        .collect()
}
fn append_ledger_event(path: &Path, ev: &TimelineAdrEvent) -> Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let mut f = OpenOptions::new().create(true).append(true).open(path)?;
    f.write_all(format!("{}\n", serde_json::to_string(ev)?).as_bytes())?;
    Ok(f.flush()?)
}
fn make_anchor_id(req_id: &str, version: i64, file: &str, target_id: &str) -> String {
    let mut h = Sha256::new();
    for p in [
        req_id,
        "\0",
        &version.to_string(),
        "\0",
        file,
        "\0",
        target_id,
    ] {
        h.update(p.as_bytes());
    }
    format!("anc_{}", &format!("{:x}", h.finalize())[..16])
}
fn unix_now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}
fn format_utc_iso8601(unix_secs: u64) -> String {
    let (days, rem) = ((unix_secs / 86_400) as i64, unix_secs % 86_400);
    let (hh, mm, ss, z) = (rem / 3600, (rem % 3600) / 60, rem % 60, days + 719_468);
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let (y, doy) = (
        (yoe as i64) + era * 400,
        doe - (365 * yoe + yoe / 4 - yoe / 100),
    );
    let mp = (5 * doy + 2) / 153;
    let (d, m) = (
        doy - (153 * mp + 2) / 5 + 1,
        if mp < 10 { mp + 3 } else { mp - 9 },
    );
    format!(
        "{:04}-{m:02}-{d:02}T{hh:02}:{mm:02}:{ss:02}Z",
        if m <= 2 { y + 1 } else { y }
    )
}
