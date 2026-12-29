use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use crate::brief_check::{mk_finding, non_empty_files, CheckFinding, CheckOptions, GraphSnap};
use crate::indexer::strip_alias;
use crate::indexer_m2::split_qfile_alias;
use crate::ledger::FileDiffHunks;
use crate::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRole, Provenance};

pub(super) fn rule_permission_code_unsynced(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let mut be_perms: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut fe_perms: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut be_files: HashSet<String> = HashSet::new();
    let mut fe_files: HashSet<String> = HashSet::new();

    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::GuardsAuth && e.dst_id.starts_with("perm:"))
    {
        let code = e.dst_id.strip_prefix("perm:").unwrap_or("").to_string();
        let Some(src) = g.nodes.get(&e.src_id).filter(|n| !n.file.is_empty()) else {
            continue;
        };
        let is_be = matches!(
            src.provenance,
            Provenance::Treesitter | Provenance::Syn | Provenance::Openapi | Provenance::Proto
        ) || (src.provenance == Provenance::Oxc
            && src.kind == NodeKind::Endpoint
            && src.role == NodeRole::Controller);
        if is_be {
            be_files.insert(src.file.clone());
            be_perms.entry(code).or_default().insert(src.file.clone());
        } else {
            fe_files.insert(src.file.clone());
            fe_perms.entry(code).or_default().insert(src.file.clone());
        }
    }
    if opts.all && (be_perms.is_empty() || fe_perms.is_empty()) {
        return;
    }
    if be_perms.is_empty() && fe_perms.is_empty() {
        return;
    }
    if !opts.all {
        for &tf in touched_set {
            if is_backend_file(g, tf) {
                be_files.insert(tf.to_string());
            } else if is_frontend_file(g, tf) {
                fe_files.insert(tf.to_string());
            }
        }
    }
    let side_removed_files = |side_files: &HashSet<String>, code: &str| -> Vec<String> {
        let mut out: Vec<String> = side_files
            .iter()
            .filter(|f| {
                touched_set.contains(f.as_str())
                    && diffs
                        .get(f.as_str())
                        .is_some_and(|d| text_has_perm_code(&d.removed_text, code))
            })
            .cloned()
            .collect();
        out.sort();
        out
    };

    let (sev, key_prefix) = if opts.all {
        (ChecklistSeverity::Medium, "remind")
    } else {
        (ChecklistSeverity::High, "break")
    };
    for (code, files) in &fe_perms {
        if be_perms.contains_key(code) {
            continue;
        }
        let removers = if opts.all {
            Vec::new()
        } else {
            side_removed_files(&be_files, code)
        };
        if opts.all || !removers.is_empty() {
            for f in files {
                let mut rel = non_empty_files(&[f]);
                for rf in &removers {
                    if !rel.contains(rf) {
                        rel.push(rf.clone());
                    }
                }
                findings.push(mk_finding(
                    sev,
                    "PERMISSION_CODE_UNSYNCED",
                    (f, 1, 1),
                    format!("{key_prefix}:PERMISSION_CODE_UNSYNCED:fe:{code}:{f}"),
                    format!("Frontend permission code '{code}' has no matching backend guard"),
                    rel,
                ));
            }
        }
    }
    for (code, files) in &be_perms {
        if fe_perms.contains_key(code) {
            continue;
        }
        let removers = if opts.all {
            Vec::new()
        } else {
            side_removed_files(&fe_files, code)
        };
        if opts.all || !removers.is_empty() {
            for f in files {
                let mut rel = non_empty_files(&[f]);
                for rf in &removers {
                    if !rel.contains(rf) {
                        rel.push(rf.clone());
                    }
                }
                findings.push(mk_finding(
                    sev,
                    "PERMISSION_CODE_UNSYNCED",
                    (f, 1, 1),
                    format!("{key_prefix}:PERMISSION_CODE_UNSYNCED:be:{code}:{f}"),
                    format!("Backend permission code '{code}' has no matching frontend guard"),
                    rel,
                ));
            }
        }
    }
}

fn is_backend_file(g: &GraphSnap, qfile: &str) -> bool {
    if let Some(nids) = g.file_nodes.get(qfile) {
        let (mut saw_be, mut saw_fe) = (false, false);
        for id in nids {
            if let Some(n) = g.nodes.get(id) {
                let be = matches!(
                    n.provenance,
                    Provenance::Treesitter
                        | Provenance::Syn
                        | Provenance::Openapi
                        | Provenance::Proto
                ) || (n.provenance == Provenance::Oxc
                    && n.kind == NodeKind::Endpoint
                    && n.role == NodeRole::Controller);
                if be {
                    saw_be = true;
                } else if matches!(n.provenance, Provenance::SfcSlicer | Provenance::Oxc) {
                    saw_fe = true;
                }
            }
        }
        if saw_be {
            return true;
        }
        if saw_fe {
            return false;
        }
    }
    let l = strip_alias(qfile).to_ascii_lowercase();
    [".java", ".kt", ".kts", ".go", ".py", ".rs"]
        .iter()
        .any(|e| l.ends_with(e))
}

fn is_frontend_file(g: &GraphSnap, qfile: &str) -> bool {
    if is_backend_file(g, qfile) {
        return false;
    }
    let l = strip_alias(qfile).to_ascii_lowercase();
    [
        ".vue", ".tsx", ".jsx", ".ts", ".js", ".mts", ".mjs", ".cts", ".cjs",
    ]
    .iter()
    .any(|e| l.ends_with(e))
}

fn is_perm_char(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b':' | b'.' | b'-')
}

fn text_has_perm_code(haystack: &str, code: &str) -> bool {
    if code.is_empty() {
        return false;
    }
    let bytes = haystack.as_bytes();
    let step = code.chars().next().map_or(1, char::len_utf8);
    let mut from = 0usize;
    while let Some(pos) = haystack[from..].find(code) {
        let abs = from + pos;
        let end = abs + code.len();
        let left_ok = abs == 0 || !is_perm_char(bytes[abs - 1]);
        let right_ok = end == bytes.len() || !is_perm_char(bytes[end]);
        if left_ok && right_ok {
            return true;
        }
        from = abs + step;
    }
    false
}

pub(super) fn apply_cotouch_ack_filter(
    g: &GraphSnap,
    repos: &[(String, PathBuf)],
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) -> usize {
    let repo_map: HashMap<&str, &Path> = repos
        .iter()
        .map(|(a, p)| (a.as_str(), p.as_path()))
        .collect();
    let mut suppressed_keys: HashSet<String> = HashSet::new();
    findings.retain(|f| {
        if f.severity == ChecklistSeverity::High {
            return true;
        }
        let tokens = target_ack_tokens(g, f);
        let acked = target_file_has_ack(&repo_map, f, &tokens)
            || f.related_files.iter().any(|rf| {
                diffs
                    .get(rf.as_str())
                    .is_some_and(|d| text_has_cotouch_ack(&d.added_text, &tokens))
            });
        if acked {
            suppressed_keys.insert(f.item_key.clone());
            return false;
        }
        true
    });
    suppressed_keys.len()
}

fn target_ack_tokens(g: &GraphSnap, f: &CheckFinding) -> Vec<String> {
    let mut tokens = vec![f.code.clone()];
    let (_, rel) = split_qfile_alias(&f.target_file);
    let fname = rel.rsplit(['/', '\\']).next().unwrap_or(rel);
    if !fname.is_empty() {
        tokens.push(fname.to_string());
        let stem = fname.rsplit_once('.').map_or(fname, |(s, _)| s);
        if !stem.is_empty() {
            tokens.push(stem.to_string());
        }
    }
    if f.start_line > 0 {
        let end = f.end_line.max(f.start_line);
        for nid in g.file_nodes.get(&f.target_file).into_iter().flatten() {
            let Some(n) = g.nodes.get(nid) else { continue };
            if n.kind != NodeKind::File && n.start_line == f.start_line && n.end_line == end {
                if !n.name.is_empty() {
                    tokens.push(n.name.clone());
                    if let Some((cls, _)) = n.name.split_once('.') {
                        if !cls.is_empty() {
                            tokens.push(cls.to_string());
                        }
                    }
                }
            }
        }
    }
    tokens
}

fn target_file_has_ack(
    repo_map: &HashMap<&str, &Path>,
    f: &CheckFinding,
    tokens: &[String],
) -> bool {
    let (alias, rel) = split_qfile_alias(&f.target_file);
    let Some(dir) = repo_map.get(alias) else {
        return false;
    };
    let Ok(bytes) = fs::read(dir.join(rel)) else {
        return false;
    };
    let text = String::from_utf8_lossy(&bytes);
    let lines: Vec<&str> = text.lines().collect();
    let check_line = |idx: usize| {
        lines
            .get(idx)
            .is_some_and(|l| text_has_cotouch_ack(l, tokens))
    };
    if (0..5.min(lines.len())).any(check_line) {
        return true;
    }
    if f.start_line > 0 {
        let start = f.start_line.saturating_sub(3);
        let end = f
            .end_line
            .max(f.start_line)
            .saturating_add(2)
            .min(lines.len());
        return (start..end).any(check_line);
    }
    false
}

fn text_has_cotouch_ack(text: &str, targets: &[String]) -> bool {
    let low_targets: Vec<String> = targets
        .iter()
        .map(|t| t.to_ascii_lowercase())
        .filter(|t| !t.is_empty())
        .collect();
    for line in text.lines() {
        let low = line.to_ascii_lowercase();
        let mut rest = low.as_str();
        while let Some(pos) = rest.find("cotouch-ack:") {
            let after = rest[pos + "cotouch-ack:".len()..].trim_start();
            let before_paren = after.split('(').next().unwrap_or(after);
            for tok in
                before_paren.split(|c: char| c.is_whitespace() || matches!(c, ',' | ';' | ')'))
            {
                if tok.starts_with("/*") || tok.starts_with("//") {
                    break;
                }
                let clean = tok
                    .trim_end_matches("*/")
                    .trim_end_matches("-->")
                    .trim_matches(|c: char| matches!(c, '"' | '\'' | '`'));
                if clean.is_empty() {
                    continue;
                }
                if clean == "*" || low_targets.iter().any(|t| t == clean) {
                    return true;
                }
            }
            rest = after;
        }
    }
    false
}
