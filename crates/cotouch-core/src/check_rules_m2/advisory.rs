use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::brief_check::{
    is_unresolved, json_str_set, mk_finding, parse_json, CheckFinding, CheckOptions, GraphSnap,
};
use crate::indexer_m2::split_qfile_alias;
use crate::ledger::FileDiffHunks;
use crate::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRole, NodeRow};

pub(super) fn evaluate_m2_diff_advisories(
    repos: &[(String, PathBuf)],
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    if opts.all {
        return;
    }
    rule_bypass_writer_untouched(g, touched_set, diffs, findings);
    rule_enum_consumer_untouched(g, touched_set, diffs, findings);
    rule_store_bypass_mutator_untouched(g, touched_set, diffs, findings);
    rule_event_consumer_untouched(g, touched_set, diffs, findings);
    rule_cache_channel_untouched(g, touched_set, diffs, findings);
    rule_sibling_override_asymmetry(repos, g, touched_set, diffs, findings);
}

fn rule_bypass_writer_untouched(
    g: &GraphSnap,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let mut writers_by_table: HashMap<&str, Vec<&NodeRow>> = HashMap::new();
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::WritesTable && e.dst_id.starts_with("table:"))
    {
        let Some(w) = g.nodes.get(&e.src_id).filter(|n| !is_unresolved(n)) else {
            continue;
        };
        if matches!(
            w.kind,
            NodeKind::MapperXml | NodeKind::MacroCall | NodeKind::TestCase
        ) || w.role == NodeRole::TestSuite
            || w.role == NodeRole::MapperXml
            || (matches!(w.kind, NodeKind::Endpoint) || w.role == NodeRole::Controller)
                && e.meta_json.contains("\"delegated\":true")
        {
            continue;
        }
        writers_by_table
            .entry(e.dst_id.as_str())
            .or_default()
            .push(w);
    }
    let allowed_tables =
        super::advisory_static::compute_allowed_bypass_tables(&writers_by_table, diffs);
    for (tid, writers) in writers_by_table {
        let tbl_name = tid.strip_prefix("table:").unwrap_or(tid);
        let touched_writers: Vec<&NodeRow> = writers
            .iter()
            .copied()
            .filter(|w| allowed_tables.contains(&(w.file.as_str(), w.name.as_str(), tbl_name)))
            .collect();
        if touched_writers.is_empty() {
            continue;
        }
        let src_files: Vec<String> = touched_writers
            .iter()
            .map(|w| w.file.clone())
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        let mut cands: Vec<(bool, &NodeRow)> = writers
            .into_iter()
            .filter(|p| {
                !touched_set.contains(p.file.as_str()) && !src_files.iter().any(|sf| sf == &p.file)
            })
            .filter_map(|p| {
                let def = super::advisory_static::is_deferred_node(p);
                let cross = src_files
                    .iter()
                    .any(|sf| super::advisory_static::is_cross_module(sf, &p.file));
                (def || cross).then_some((def, p))
            })
            .collect();
        cands.sort_by_key(|(def, p)| (!*def, &p.file));
        let mut seen_f = HashSet::new();
        for (is_deferred, peer) in cands {
            if !seen_f.insert(peer.file.as_str()) {
                continue;
            }
            if seen_f.len() > 3 {
                break;
            }
            let lbl = if is_deferred {
                "deferred/job writer"
            } else {
                "cross-module writer"
            };
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "BYPASS_WRITER_UNTOUCHED",
                (&peer.file, peer.start_line, peer.end_line),
                format!("remind:BYPASS_WRITER_UNTOUCHED:{tbl_name}:{}", peer.file),
                format!(
                    "Write method on table '{tbl_name}' changed while untouched {lbl} '{}' exists in {}",
                    peer.name, peer.file
                ),
                src_files.clone(),
            ));
        }
    }
}

fn rule_enum_consumer_untouched(
    g: &GraphSnap,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::DispatchesEnum && e.dst_id.starts_with("enum:"))
    {
        let (Some(consumer), Some(en)) = (g.nodes.get(&e.src_id), g.nodes.get(&e.dst_id)) else {
            continue;
        };
        if is_unresolved(consumer) || is_unresolved(en) || consumer.file == en.file {
            continue;
        }
        let enum_touched = diffs
            .get(en.file.as_str())
            .is_some_and(|d| !d.semantic_hunks.is_empty());
        if !enum_touched || touched_set.contains(consumer.file.as_str()) {
            continue;
        }
        findings.push(mk_finding(
            ChecklistSeverity::Medium,
            "ENUM_CONSUMER_UNTOUCHED",
            (&consumer.file, consumer.start_line, consumer.end_line),
            format!(
                "remind:ENUM_CONSUMER_UNTOUCHED:{}:{}",
                en.name, consumer.file
            ),
            format!(
                "Enum '{}' changed in {} while consumer '{}' in {} was untouched",
                en.name, en.file, consumer.name, consumer.file
            ),
            vec![en.file.clone()],
        ));
    }
}

fn rule_store_bypass_mutator_untouched(
    g: &GraphSnap,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    for e in g.edges.iter().filter(|e| {
        e.relation == EdgeRelation::WritesStore
            && e.meta_json.contains("\"is_bypass_mutator\":true")
    }) {
        let Some(store_node) = g
            .nodes
            .get(&e.dst_id)
            .filter(|n| !is_unresolved(n) && n.kind == NodeKind::Store)
        else {
            continue;
        };
        let store_touched = diffs
            .get(store_node.file.as_str())
            .is_some_and(|d| !d.semantic_hunks.is_empty());
        if !store_touched {
            continue;
        }
        let consumer_file = g
            .nodes
            .get(&e.src_id)
            .map(|n| n.file.as_str())
            .filter(|f| !f.is_empty())
            .unwrap_or_else(|| {
                e.evidence
                    .rsplit_once(':')
                    .map_or(e.evidence.as_str(), |(f, _)| f)
            });
        if consumer_file.is_empty()
            || consumer_file == store_node.file
            || touched_set.contains(consumer_file)
        {
            continue;
        }
        findings.push(mk_finding(
            ChecklistSeverity::Medium,
            "STORE_BYPASS_MUTATOR_UNTOUCHED",
            (consumer_file, 1, 1),
            format!(
                "remind:STORE_BYPASS_MUTATOR_UNTOUCHED:{}:{}",
                store_node.name, consumer_file
            ),
            format!(
                "Store '{}' changed while bypass mutator in {} was untouched",
                store_node.name, consumer_file
            ),
            vec![store_node.file.clone()],
        ));
    }
}

fn rule_event_consumer_untouched(
    g: &GraphSnap,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let mut consumers_by_topic: HashMap<&str, Vec<&NodeRow>> = HashMap::new();
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::ConsumesEvent && e.dst_id.starts_with("topic:"))
    {
        if let Some(c) = g.nodes.get(&e.src_id).filter(|n| !is_unresolved(n)) {
            consumers_by_topic
                .entry(e.dst_id.as_str())
                .or_default()
                .push(c);
        }
    }
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::PublishesEvent && e.dst_id.starts_with("topic:"))
    {
        let Some(pub_node) = g.nodes.get(&e.src_id).filter(|n| !is_unresolved(n)) else {
            continue;
        };
        if !node_overlaps_body_hunk(diffs.get(pub_node.file.as_str()), pub_node) {
            continue;
        }
        let topic = e.dst_id.strip_prefix("topic:").unwrap_or(&e.dst_id);
        for cons in consumers_by_topic
            .get(e.dst_id.as_str())
            .into_iter()
            .flatten()
        {
            if cons.file == pub_node.file || touched_set.contains(cons.file.as_str()) {
                continue;
            }
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "EVENT_CONSUMER_UNTOUCHED",
                (&cons.file, cons.start_line, cons.end_line),
                format!("remind:EVENT_CONSUMER_UNTOUCHED:{topic}:{}", cons.file),
                format!(
                    "Publisher '{}' of event/topic '{topic}' changed while consumer '{}' in {} was untouched",
                    pub_node.name, cons.name, cons.file
                ),
                vec![pub_node.file.clone()],
            ));
        }
    }
}

fn rule_cache_channel_untouched(
    g: &GraphSnap,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let mut peers_by_key: HashMap<&str, Vec<&NodeRow>> = HashMap::new();
    for e in g.edges.iter().filter(|e| {
        matches!(
            e.relation,
            EdgeRelation::EvictsCache | EdgeRelation::ReadsCache
        ) && e.dst_id.starts_with("cache:")
    }) {
        if let Some(n) = g.nodes.get(&e.src_id).filter(|n| !is_unresolved(n)) {
            peers_by_key.entry(e.dst_id.as_str()).or_default().push(n);
        }
    }
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::EvictsCache && e.dst_id.starts_with("cache:"))
    {
        let Some(writer) = g.nodes.get(&e.src_id).filter(|n| !is_unresolved(n)) else {
            continue;
        };
        if !node_overlaps_body_hunk(diffs.get(writer.file.as_str()), writer) {
            continue;
        }
        let key = e.dst_id.strip_prefix("cache:").unwrap_or(&e.dst_id);
        for peer in peers_by_key.get(e.dst_id.as_str()).into_iter().flatten() {
            if peer.file == writer.file || touched_set.contains(peer.file.as_str()) {
                continue;
            }
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "CACHE_CHANNEL_UNTOUCHED",
                (&peer.file, peer.start_line, peer.end_line),
                format!("remind:CACHE_CHANNEL_UNTOUCHED:{key}:{}", peer.file),
                format!(
                    "Cache writer/evictor '{}' on key '{key}' changed while peer '{}' in {} was untouched",
                    writer.name, peer.name, peer.file
                ),
                vec![writer.file.clone()],
            ));
        }
    }
}

fn rule_sibling_override_asymmetry(
    repos: &[(String, PathBuf)],
    g: &GraphSnap,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let repo_map: HashMap<&str, &Path> = repos
        .iter()
        .map(|(a, p)| (a.as_str(), p.as_path()))
        .collect();
    let mut groups: BTreeMap<(String, String), Vec<&NodeRow>> = BTreeMap::new();
    for e in g.edges.iter().filter(|e| {
        matches!(
            e.relation,
            EdgeRelation::Implements | EdgeRelation::EmbedsStruct
        )
    }) {
        let methods = json_str_set(&e.meta_json, "overridden_methods");
        if methods.is_empty() {
            continue;
        }
        let Some(sub) = g.nodes.get(&e.src_id).filter(|n| !is_unresolved(n)) else {
            continue;
        };
        for m in methods {
            groups.entry((e.dst_id.clone(), m)).or_default().push(sub);
        }
    }
    for ((base_id, method), subs) in groups {
        if subs.len() < 2 {
            continue;
        }
        let edited: Vec<&NodeRow> = subs
            .iter()
            .copied()
            .filter(|s| touched_set.contains(s.file.as_str()))
            .filter(|s| hunk_touches_method(&repo_map, g, s, &method, diffs.get(s.file.as_str())))
            .collect();
        if edited.is_empty() {
            continue;
        }
        let src_files: Vec<String> = edited.iter().map(|s| s.file.clone()).collect();
        for sib in subs {
            if touched_set.contains(sib.file.as_str()) {
                continue;
            }
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "SIBLING_OVERRIDE_ASYMMETRY",
                (&sib.file, sib.start_line, sib.end_line),
                format!(
                    "remind:SIBLING_OVERRIDE_ASYMMETRY:{base_id}:{method}:{}",
                    sib.file
                ),
                format!(
                    "Override '{method}' on base '{base_id}' changed while sibling '{}' in {} was untouched",
                    sib.name, sib.file
                ),
                src_files.clone(),
            ));
        }
    }
}

pub(super) fn node_overlaps_body_hunk(diff: Option<&FileDiffHunks>, n: &NodeRow) -> bool {
    let Some(d) = diff else { return false };
    if n.start_line == 0 {
        return false;
    }
    let end = n.end_line.max(n.start_line);
    d.body_hunks
        .iter()
        .any(|&(hs, he)| hs <= end && he >= n.start_line)
}

fn hunk_touches_method(
    repo_map: &HashMap<&str, &Path>,
    g: &GraphSnap,
    sub: &NodeRow,
    method: &str,
    diff: Option<&FileDiffHunks>,
) -> bool {
    let Some(d) = diff.filter(|d| !d.body_hunks.is_empty()) else {
        return false;
    };
    let explicit: Vec<&NodeRow> = g
        .file_nodes
        .get(&sub.file)
        .into_iter()
        .flatten()
        .filter_map(|id| g.nodes.get(id))
        .filter(|n| {
            let meta = parse_json(&n.meta_json);
            meta.as_ref()
                .and_then(|v| v.get("method").or_else(|| v.get("handler")))
                .and_then(Value::as_str)
                == Some(method)
                && meta
                    .as_ref()
                    .and_then(|v| v.get("class").or_else(|| v.get("controller")))
                    .and_then(Value::as_str)
                    == Some(sub.name.as_str())
        })
        .collect();
    if !explicit.is_empty() {
        return explicit.iter().any(|n| node_overlaps_body_hunk(Some(d), n));
    }
    let (alias, rel) = split_qfile_alias(&sub.file);
    let Some(raw) = repo_map
        .get(alias)
        .and_then(|dir| fs::read(dir.join(rel)).ok())
    else {
        return false;
    };
    let text = String::from_utf8_lossy(&raw);
    let lines: Vec<&str> = text.lines().collect();
    let lower_bound = sub.start_line.saturating_sub(1);
    for &(hs, he) in &d.body_hunks {
        if hs > sub.end_line || he < sub.start_line {
            continue;
        }
        for idx in (lower_bound..hs.min(lines.len())).rev() {
            if let Some(name) = extract_method_decl_name(lines[idx].trim()) {
                if name == method {
                    return true;
                }
                break;
            }
        }
    }
    false
}

fn extract_method_decl_name(line: &str) -> Option<&str> {
    if !(line.contains('(')
        && (line.ends_with('{') || line.contains(") {") || line.contains(") throws")))
    {
        return None;
    }
    if [
        "if",
        "for",
        "while",
        "switch",
        "catch",
        "try",
        "synchronized",
    ]
    .iter()
    .any(|kw| line.starts_with(kw) && line[kw.len()..].starts_with(|c: char| !c.is_alphanumeric()))
    {
        return None;
    }
    let before = line.split('(').next()?.trim_end();
    let ident = before
        .rsplit(|c: char| !c.is_alphanumeric() && c != '_')
        .next()?;
    (!ident.is_empty()).then_some(ident)
}
