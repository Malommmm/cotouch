use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde_json::Value;

use crate::brief_check::{
    is_unresolved, json_str_set, mk_finding, non_empty_files, parse_json, CheckFinding,
    CheckOptions, GraphSnap,
};
use crate::ledger::FileDiffHunks;
use crate::schema::{ChecklistSeverity, NodeKind, NodeRole, NodeRow};

pub(super) fn evaluate_m2_static_advisories(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    rule_cohort_auth_asymmetry(g, opts, touched_set, findings);
    rule_spring_self_invocation(g, opts, touched_set, findings);
    rule_lombok_boolean_is_drift(g, opts, touched_set, findings);
    rule_jackson_format_conflict(g, opts, touched_set, findings);
}

fn rule_cohort_auth_asymmetry(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    let mut cohorts: BTreeMap<(String, String, String), Vec<(&NodeRow, bool, bool)>> =
        BTreeMap::new();
    for n in g.nodes.values().filter(|n| {
        !is_unresolved(n) && n.kind == NodeKind::Endpoint && n.node_id.starts_with("api:")
    }) {
        let Some((verb, _)) = n
            .node_id
            .strip_prefix("api:")
            .and_then(|s| s.split_once(':'))
        else {
            continue;
        };
        if !matches!(verb, "POST" | "PUT" | "DELETE" | "PATCH") {
            continue;
        }
        let Some(meta) = parse_json(&n.meta_json) else {
            continue;
        };
        let Some(has_auth) = meta.get("has_auth").and_then(Value::as_bool) else {
            continue;
        };
        let is_public = meta
            .get("is_public")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let ctrl = meta
            .get("controller")
            .and_then(Value::as_str)
            .unwrap_or(&n.file)
            .to_string();
        let prefix = meta
            .get("class_prefix")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        cohorts
            .entry((n.file.clone(), ctrl, prefix))
            .or_default()
            .push((n, has_auth, is_public));
    }

    for ((file, ctrl, prefix), eps) in cohorts {
        if eps.len() < 3 || (!opts.all && !touched_set.contains(file.as_str())) {
            continue;
        }
        let non_public = eps.iter().filter(|(_, _, pub_f)| !*pub_f).count();
        let authed = eps
            .iter()
            .filter(|(_, auth, pub_f)| *auth && !*pub_f)
            .count();
        if authed < 2 || non_public == 0 || authed * 100 < non_public * 60 {
            continue;
        }
        for (ep, has_auth, is_public) in eps {
            if !has_auth && !is_public {
                findings.push(mk_finding(
                    ChecklistSeverity::Medium,
                    "COHORT_AUTH_ASYMMETRY",
                    (&ep.file, ep.start_line, ep.end_line),
                    format!("remind:COHORT_AUTH_ASYMMETRY:{}", ep.node_id),
                    format!(
                        "Write endpoint '{}' in cohort '{ctrl}' ({prefix}) lacks auth while {authed}/{non_public} non-public peers are guarded",
                        ep.name
                    ),
                    non_empty_files(&[&ep.file]),
                ));
            }
        }
    }
}

fn rule_spring_self_invocation(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    for n in g.nodes.values().filter(|n| !is_unresolved(n)) {
        if !opts.all && !touched_set.contains(n.file.as_str()) {
            continue;
        }
        if let Some(arr) = parse_json(&n.meta_json)
            .and_then(|v| v.get("spring_self_invocation")?.as_array().cloned())
            .filter(|a| !a.is_empty())
        {
            let callees: Vec<&str> = arr
                .iter()
                .filter_map(|x| x.get("callee").and_then(Value::as_str))
                .collect();
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "SPRING_PROXY_SELF_INVOCATION",
                (&n.file, n.start_line, n.end_line),
                format!("remind:SPRING_PROXY_SELF_INVOCATION:{}", n.node_id),
                format!(
                    "Spring bean method '{}' directly self-invokes AOP-annotated method(s) {:?}, bypassing proxy",
                    n.name, callees
                ),
                non_empty_files(&[&n.file]),
            ));
        }
    }
}

fn rule_lombok_boolean_is_drift(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    for n in g
        .nodes
        .values()
        .filter(|n| !is_unresolved(n) && n.kind == NodeKind::TypeContract)
    {
        if !opts.all && !touched_set.contains(n.file.as_str()) {
            continue;
        }
        if let Some(arr) = parse_json(&n.meta_json)
            .and_then(|v| v.get("lombok_boolean_is_drift")?.as_array().cloned())
            .filter(|a| !a.is_empty())
        {
            let fields: Vec<&str> = arr
                .iter()
                .filter_map(|x| x.get("field").and_then(Value::as_str))
                .collect();
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "LOMBOK_BOOLEAN_IS_WIRE_DRIFT",
                (&n.file, n.start_line, n.end_line),
                format!("remind:LOMBOK_BOOLEAN_IS_WIRE_DRIFT:{}", n.node_id),
                format!(
                    "Type '{}' has boolean 'is*' field(s) {:?} that strip 'is' prefix during Jackson serialization",
                    n.name, fields
                ),
                non_empty_files(&[&n.file]),
            ));
        }
    }
}

fn rule_jackson_format_conflict(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    let contextual_desers: HashSet<String> = g
        .nodes
        .values()
        .filter(|n| !is_unresolved(n) && n.kind == NodeKind::TypeContract)
        .filter(|n| json_str_set(&n.meta_json, "supertypes").contains("ContextualDeserializer"))
        .map(|n| n.name.clone())
        .collect();
    for n in g
        .nodes
        .values()
        .filter(|n| !is_unresolved(n) && n.kind == NodeKind::TypeContract)
    {
        if !opts.all && !touched_set.contains(n.file.as_str()) {
            continue;
        }
        let Some(arr) = parse_json(&n.meta_json)
            .and_then(|v| v.get("jackson_format_conflicts")?.as_array().cloned())
        else {
            continue;
        };
        let active: Vec<&str> = arr
            .iter()
            .filter(|x| {
                x.get("deserializer")
                    .and_then(Value::as_str)
                    .is_some_and(|d| !contextual_desers.contains(d))
            })
            .filter_map(|x| x.get("field").and_then(Value::as_str))
            .collect();
        if !active.is_empty() {
            findings.push(mk_finding(
                ChecklistSeverity::Medium,
                "JACKSON_FORMAT_CONFLICT",
                (&n.file, n.start_line, n.end_line),
                format!("remind:JACKSON_FORMAT_CONFLICT:{}", n.node_id),
                format!(
                    "Type '{}' combines @JsonFormat with non-contextual @JsonDeserialize on field(s) {:?}",
                    n.name, active
                ),
                non_empty_files(&[&n.file]),
            ));
        }
    }
}

pub(super) fn compute_allowed_bypass_tables<'a>(
    writers_by_table: &HashMap<&'a str, Vec<&'a NodeRow>>,
    diffs: &HashMap<String, FileDiffHunks>,
) -> HashSet<(&'a str, &'a str, &'a str)> {
    let mut method_tables: HashMap<(&'a str, &'a str), BTreeSet<&'a str>> = HashMap::new();
    for (tid, writers) in writers_by_table {
        let tbl = tid.strip_prefix("table:").unwrap_or(tid);
        for w in writers {
            if super::advisory::node_overlaps_body_hunk(diffs.get(w.file.as_str()), w) {
                method_tables
                    .entry((w.file.as_str(), w.name.as_str()))
                    .or_default()
                    .insert(tbl);
            }
        }
    }
    let mut allowed = HashSet::new();
    for ((wf, wn), tbls) in &method_tables {
        let hunk = diffs
            .get(*wf)
            .map(|d| format!("{}\n{}", d.added_text, d.removed_text))
            .unwrap_or_default()
            .to_ascii_lowercase();
        let matched: Vec<&&str> = tbls
            .iter()
            .filter(|t| hunk_mentions_table(&hunk, t))
            .collect();
        let pick: Vec<&&str> = if !matched.is_empty() {
            matched
        } else {
            tbls.iter().collect()
        };
        for t in pick {
            allowed.insert((*wf, *wn, *t));
        }
    }
    allowed
}

pub(super) fn is_deferred_node(p: &NodeRow) -> bool {
    p.role == NodeRole::JobConsumer
        || p.meta_json.contains("\"deferred\":true")
        || p.meta_json.contains("\"async\":true")
}

pub(super) fn is_cross_module(a: &str, b: &str) -> bool {
    match (a.split_once("/src/"), b.split_once("/src/")) {
        (Some((ma, _)), Some((mb, _))) => ma != mb && !ma.is_empty() && !mb.is_empty(),
        (None, None) => {
            let da = a.rsplit_once('/').map_or("", |(d, _)| d);
            let db = b.rsplit_once('/').map_or("", |(d, _)| d);
            !da.is_empty() && !db.is_empty() && da != db
        }
        _ => true,
    }
}

fn hunk_mentions_table(low_hunk: &str, tbl: &str) -> bool {
    let low_t = tbl.to_ascii_lowercase();
    if low_hunk.contains(&low_t) {
        return true;
    }
    let parts: Vec<&str> = low_t.split('_').skip(1).filter(|s| s.len() >= 4).collect();
    parts.iter().any(|tok| low_hunk.contains(tok))
}
