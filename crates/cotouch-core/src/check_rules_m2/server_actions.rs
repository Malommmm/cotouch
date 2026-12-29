use std::collections::HashSet;

use crate::brief_check::{
    is_unresolved, mk_finding, non_empty_files, CheckFinding, CheckOptions, GraphSnap,
};
use crate::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRow};

pub(super) fn rule_server_action_broken(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::CallsServerAction)
    {
        let Some(caller) = g.nodes.get(&e.src_id) else {
            continue;
        };
        if g.nodes.get(&e.dst_id).is_some_and(|n| !is_unresolved(n)) {
            continue;
        }
        let Some((target_file, action_name)) = e
            .dst_id
            .strip_prefix("server_action:")
            .and_then(|rest| rest.rsplit_once(':'))
        else {
            continue;
        };
        let mut rel_files = non_empty_files(&[&caller.file, target_file]);
        if !opts.all && !rel_files.iter().any(|f| touched_set.contains(f.as_str())) {
            let mut vis = HashSet::new();
            let mut stack = vec![format!("file:{target_file}")];
            vis.insert(stack[0].clone());
            while let Some(cur) = stack.pop() {
                for re in g
                    .edges
                    .iter()
                    .filter(|re| re.relation == EdgeRelation::ReExports && re.src_id == cur)
                {
                    if vis.insert(re.dst_id.clone()) {
                        if let Some(rf) = re.dst_id.strip_prefix("file:") {
                            if touched_set.contains(rf) && !rel_files.iter().any(|x| x == rf) {
                                rel_files.push(rf.to_string());
                            }
                        }
                        stack.push(re.dst_id.clone());
                    }
                }
            }
        }
        if !opts.all && !rel_files.iter().any(|f| touched_set.contains(f.as_str())) {
            continue;
        }
        findings.push(mk_finding(
            ChecklistSeverity::High,
            "SERVER_ACTION_BROKEN",
            (&caller.file, caller.start_line, caller.end_line),
            format!("break:SERVER_ACTION_BROKEN:{}:{}", caller.node_id, e.dst_id),
            format!(
                "Client '{}' calls missing/renamed Server Action '{}' from {}",
                caller.name, action_name, target_file
            ),
            rel_files,
        ));
    }
}

pub(crate) fn match_param_endpoint<'a>(
    g: &'a GraphSnap,
    method: &str,
    cand: &str,
) -> Option<&'a NodeRow> {
    let cand_segs: Vec<&str> = cand.split('/').filter(|s| !s.is_empty()).collect();
    let pref_m = format!("api:{method}:");
    let pref_any = "api:ANY:";
    let mut best: Option<(usize, &'a NodeRow)> = None;

    for (nid, node) in &g.nodes {
        if is_unresolved(node) || node.kind != NodeKind::Endpoint {
            continue;
        }
        let Some(tmpl) = nid
            .strip_prefix(&pref_m)
            .or_else(|| nid.strip_prefix(pref_any))
        else {
            continue;
        };
        if !tmpl.contains("{}") {
            continue;
        }
        let tmpl_segs: Vec<&str> = tmpl.split('/').filter(|s| !s.is_empty()).collect();
        let catch_all = node.meta_json.contains("\"catch_all\":true");
        let matched = if tmpl_segs.len() == cand_segs.len() {
            tmpl_segs
                .iter()
                .zip(cand_segs.iter())
                .all(|(t, c)| *t == "{}" || t == c)
        } else if catch_all && tmpl_segs.last() == Some(&"{}") {
            let opt_ca = node.meta_json.contains("\"optional_catch_all\":true");
            let prefix = &tmpl_segs[..tmpl_segs.len() - 1];
            let min_len = if opt_ca {
                prefix.len()
            } else {
                prefix.len() + 1
            };
            cand_segs.len() >= min_len
                && prefix
                    .iter()
                    .zip(cand_segs.iter())
                    .all(|(t, c)| *t == "{}" || t == c)
        } else {
            false
        };
        if matched {
            let lit_score = tmpl_segs.iter().filter(|s| **s != "{}").count() * 2
                + usize::from(nid.starts_with(&pref_m));
            if best.is_none_or(|(bs, _)| lit_score > bs) {
                best = Some((lit_score, node));
            }
        }
    }
    best.map(|(_, n)| n)
}
