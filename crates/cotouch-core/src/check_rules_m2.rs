use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;

use serde_json::Value;

use crate::brief_check::{
    is_unresolved, json_str_set, mk_finding, non_empty_files, parse_json, CheckFinding,
    CheckOptions, GraphSnap,
};
use crate::indexer_m2::load_active_repos;
use crate::ledger::FileDiffHunks;
use crate::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRole, NodeRow};
use crate::{Result, Store};

mod advisory;
mod advisory_static;
mod rbac_ack;
pub(crate) mod server_actions;

const STORE_BUILTINS: &[&str] = &[
    "$patch",
    "$reset",
    "$dispose",
    "$subscribe",
    "$onAction",
    "$state",
    "$id",
    "setState",
    "getState",
];

pub(crate) fn evaluate_m2_rules(
    root: &Path,
    store: &Store,
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_files: &[String],
    raw_diff_by_file: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) -> Result<usize> {
    let touched_set: HashSet<&str> = touched_files.iter().map(String::as_str).collect();
    let repos = load_active_repos(root, store);

    rule_unbound_mapper_xml(g, opts, &touched_set, findings);
    rule_ddl_column_unsynced(g, opts, &touched_set, raw_diff_by_file, findings);
    rule_entity_field_unsynced(g, opts, &touched_set, raw_diff_by_file, findings);
    rule_store_member_missing(g, opts, &touched_set, findings);
    server_actions::rule_server_action_broken(g, opts, &touched_set, findings);
    rbac_ack::rule_permission_code_unsynced(g, opts, &touched_set, raw_diff_by_file, findings);

    advisory::evaluate_m2_diff_advisories(
        &repos,
        g,
        opts,
        &touched_set,
        raw_diff_by_file,
        findings,
    );
    advisory_static::evaluate_m2_static_advisories(g, opts, &touched_set, findings);
    Ok(rbac_ack::apply_cotouch_ack_filter(
        g,
        &repos,
        raw_diff_by_file,
        findings,
    ))
}

fn rule_unbound_mapper_xml(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::BindsXml)
    {
        let (Some(mapper), Some(xml)) = (g.nodes.get(&e.src_id), g.nodes.get(&e.dst_id)) else {
            continue;
        };
        if is_unresolved(mapper) || is_unresolved(xml) {
            continue;
        }
        let Some(mv) = parse_json(&mapper.meta_json) else {
            continue;
        };
        let Some(xv) = parse_json(&xml.meta_json) else {
            continue;
        };
        let mapper_fqcn = mv.get("fqcn").and_then(Value::as_str).unwrap_or("");
        let xml_ns = xv.get("namespace").and_then(Value::as_str).unwrap_or("");
        let is_mapper = mv
            .get("is_mapper")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let exact_fqcn_bind =
            !mapper_fqcn.is_empty() && mapper_fqcn.contains('.') && mapper_fqcn == xml_ns;
        if !is_mapper && !exact_fqcn_bind {
            continue;
        }
        if !mapper_fqcn.is_empty()
            && !xml_ns.is_empty()
            && mapper_fqcn.contains('.')
            && xml_ns.contains('.')
            && mapper_fqcn != xml_ns
        {
            continue;
        }
        if !opts.all
            && !touched_set.contains(mapper.file.as_str())
            && !touched_set.contains(xml.file.as_str())
        {
            continue;
        }
        let stmt_ids = json_str_set(&xml.meta_json, "statement_ids");
        let missing: Vec<String> = json_str_set(&mapper.meta_json, "unannotated_methods")
            .into_iter()
            .filter(|m| !stmt_ids.contains(m))
            .collect();
        if !missing.is_empty() {
            findings.push(mk_finding(
                ChecklistSeverity::High,
                "UNBOUND_MAPPER_XML_METHOD",
                (&xml.file, 1, xml.end_line.max(1)),
                format!(
                    "break:UNBOUND_MAPPER_XML_METHOD:{}:{}",
                    mapper.node_id,
                    missing.join(",")
                ),
                format!(
                    "Mapper '{}' declares unannotated method(s) {:?} missing from {}",
                    mapper.name, missing, xml.file
                ),
                non_empty_files(&[&mapper.file, &xml.file]),
            ));
        }
    }
}

fn rule_ddl_column_unsynced(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let mut table_entities: HashMap<&str, Vec<&NodeRow>> = HashMap::new();
    for e in g
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::ReadsTable && e.dst_id.starts_with("table:"))
    {
        if let Some(ent) = g.nodes.get(&e.src_id).filter(|n| {
            !is_unresolved(n) && n.kind == NodeKind::TypeContract && n.role == NodeRole::Entity
        }) {
            table_entities
                .entry(e.dst_id.as_str())
                .or_default()
                .push(ent);
        }
    }

    for (tid, entities) in table_entities {
        let Some(tbl) = g.nodes.get(tid).filter(|n| !is_unresolved(n)) else {
            continue;
        };
        let cols: BTreeSet<String> = json_str_set(&tbl.meta_json, "columns")
            .into_iter()
            .map(|c| c.to_ascii_lowercase())
            .collect();
        if cols.is_empty() {
            continue;
        }
        let mut src_files: Vec<String> = json_str_set(&tbl.meta_json, "source_files")
            .into_iter()
            .collect();
        if src_files.is_empty() && !tbl.file.is_empty() {
            src_files.push(tbl.file.clone());
        }
        let touched_sql: Vec<&String> = src_files
            .iter()
            .filter(|f| touched_set.contains(f.as_str()))
            .collect();
        if !opts.all && touched_sql.is_empty() {
            continue;
        }
        let added_sql = touched_sql
            .iter()
            .filter_map(|f| diffs.get(f.as_str()))
            .map(|d| d.added_text.as_str())
            .collect::<Vec<_>>()
            .join("\n");

        for ent in entities {
            let mut ent_cols = BTreeSet::new();
            if collect_entity_db_columns(g, &ent.node_id, &mut ent_cols, &mut HashSet::new()) {
                continue;
            }
            let missing: Vec<&String> = cols
                .iter()
                .filter(|c| !ent_cols.contains(*c))
                .filter(|c| opts.all || text_has_ident(&added_sql, c))
                .collect();
            if !missing.is_empty() {
                let mut rel = vec![ent.file.clone()];
                for sf in &src_files {
                    if !rel.contains(sf) {
                        rel.push(sf.clone());
                    }
                }
                findings.push(mk_finding(
                    ChecklistSeverity::High,
                    "DDL_COLUMN_UNSYNCED",
                    (&ent.file, ent.start_line, ent.end_line),
                    format!("break:DDL_COLUMN_UNSYNCED:{}:{tid}", ent.node_id),
                    format!(
                        "SQL table '{}' has column(s) {:?} missing from entity '{}'",
                        tbl.name, missing, ent.name
                    ),
                    rel,
                ));
            }
        }
    }
}

fn collect_entity_db_columns(
    g: &GraphSnap,
    nid: &str,
    out: &mut BTreeSet<String>,
    vis: &mut HashSet<String>,
) -> bool {
    if !vis.insert(nid.to_string()) {
        return false;
    }
    let Some(n) = g.nodes.get(nid).filter(|n| !is_unresolved(n)) else {
        return true;
    };
    for c in json_str_set(&n.meta_json, "db_columns") {
        out.insert(c.to_ascii_lowercase());
    }
    let mut incomplete = false;
    for e in g
        .edges
        .iter()
        .filter(|e| e.src_id == nid && e.relation == EdgeRelation::EmbedsStruct)
    {
        incomplete |= collect_entity_db_columns(g, &e.dst_id, out, vis);
    }
    incomplete
}

fn rule_entity_field_unsynced(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    diffs: &HashMap<String, FileDiffHunks>,
    findings: &mut Vec<CheckFinding>,
) {
    let entities: Vec<&NodeRow> = g
        .nodes
        .values()
        .filter(|n| {
            !is_unresolved(n) && n.kind == NodeKind::TypeContract && n.role == NodeRole::Entity
        })
        .collect();
    for xml in g
        .nodes
        .values()
        .filter(|n| !is_unresolved(n) && n.kind == NodeKind::MapperXml)
    {
        let Some(rms) =
            parse_json(&xml.meta_json).and_then(|v| v.get("result_maps")?.as_object().cloned())
        else {
            continue;
        };
        let xml_diff = diffs.get(xml.file.as_str());
        for (rm_id, rm) in rms {
            let Some(col_props) = rm.get("column_props").and_then(Value::as_object) else {
                continue;
            };
            if col_props.len() < 3 {
                continue;
            }
            let rm_type = rm.get("type").and_then(Value::as_str).unwrap_or("");
            let rm_simple = rm
                .get("entity_simple_name")
                .and_then(Value::as_str)
                .unwrap_or("");
            let mapped_cols: BTreeSet<String> =
                col_props.keys().map(|c| c.to_ascii_lowercase()).collect();
            let mapped_props: BTreeSet<String> = col_props
                .values()
                .filter_map(|p| p.as_str().map(String::from))
                .collect();
            for ent in &entities {
                let ent_fqcn = parse_json(&ent.meta_json)
                    .and_then(|v| v.get("fqcn")?.as_str().map(String::from))
                    .unwrap_or_default();
                let matches = (!rm_type.is_empty() && rm_type == ent_fqcn)
                    || ((!rm_type.contains('.') || ent_fqcn.is_empty())
                        && !rm_simple.is_empty()
                        && rm_simple == ent.name);
                if !matches
                    || (!opts.all
                        && !touched_set.contains(ent.file.as_str())
                        && !touched_set.contains(xml.file.as_str()))
                {
                    continue;
                }
                let ent_diff = diffs.get(ent.file.as_str());
                let missing: Vec<String> = json_str_set(&ent.meta_json, "persisted_fields")
                    .into_iter()
                    .filter(|f| {
                        !mapped_props.contains(f) && !mapped_cols.contains(&camel_to_snake_lower(f))
                    })
                    .filter(|f| {
                        opts.all
                            || xml_diff.is_some_and(|d| {
                                d.is_new_file || text_has_ident(&d.removed_text, f)
                            })
                            || ent_diff.is_some_and(|d| text_has_ident(&d.added_text, f))
                    })
                    .collect();
                if !missing.is_empty() {
                    findings.push(mk_finding(
                        ChecklistSeverity::High,
                        "ENTITY_FIELD_UNSYNCED",
                        (&xml.file, 1, xml.end_line.max(1)),
                        format!(
                            "break:ENTITY_FIELD_UNSYNCED:{}:{rm_id}:{}",
                            ent.node_id, xml.node_id
                        ),
                        format!(
                            "Entity '{}' persisted field(s) {:?} missing from <resultMap id=\"{rm_id}\"> in {}",
                            ent.name, missing, xml.file
                        ),
                        non_empty_files(&[&ent.file, &xml.file]),
                    ));
                }
            }
        }
    }
}

fn rule_store_member_missing(
    g: &GraphSnap,
    opts: &CheckOptions,
    touched_set: &HashSet<&str>,
    findings: &mut Vec<CheckFinding>,
) {
    for e in g.edges.iter().filter(|e| {
        matches!(
            e.relation,
            EdgeRelation::ReadsStore | EdgeRelation::WritesStore
        )
    }) {
        let Some(store_node) = g
            .nodes
            .get(&e.dst_id)
            .filter(|n| !is_unresolved(n) && n.kind == NodeKind::Store)
        else {
            continue;
        };
        if parse_json(&store_node.meta_json)
            .and_then(|v| v.get("members_incomplete")?.as_bool())
            .unwrap_or(false)
        {
            continue;
        }
        let members = json_str_set(&store_node.meta_json, "members");
        if members.is_empty() {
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
            || (!opts.all
                && !touched_set.contains(store_node.file.as_str())
                && !touched_set.contains(consumer_file))
        {
            continue;
        }
        let mut used = json_str_set(&e.meta_json, "used_members");
        used.extend(json_str_set(&e.meta_json, "patched_keys"));
        let missing: Vec<String> = used
            .into_iter()
            .filter(|m| !STORE_BUILTINS.contains(&m.as_str()) && !members.contains(m))
            .collect();
        if !missing.is_empty() {
            findings.push(mk_finding(
                ChecklistSeverity::High,
                "STORE_MEMBER_MISSING",
                (consumer_file, 1, 1),
                format!(
                    "break:STORE_MEMBER_MISSING:{}:{}",
                    store_node.node_id, consumer_file
                ),
                format!(
                    "Store '{}' consumer '{}' references missing member(s) {:?}",
                    store_node.name, consumer_file, missing
                ),
                non_empty_files(&[&store_node.file, consumer_file]),
            ));
        }
    }
}

pub(crate) fn text_has_ident(haystack: &str, needle: &str) -> bool {
    let h = haystack.to_ascii_lowercase();
    let n = needle.to_ascii_lowercase();
    if n.is_empty() {
        return false;
    }
    let bytes = h.as_bytes();
    let mut from = 0usize;
    while let Some(pos) = h[from..].find(&n) {
        let abs = from + pos;
        let end = abs + n.len();
        let left_ok =
            abs == 0 || !(bytes[abs - 1].is_ascii_alphanumeric() || bytes[abs - 1] == b'_');
        let right_ok =
            end == bytes.len() || !(bytes[end].is_ascii_alphanumeric() || bytes[end] == b'_');
        if left_ok && right_ok {
            return true;
        }
        from = abs + 1;
    }
    false
}

pub(crate) fn camel_to_snake_lower(name: &str) -> String {
    let chars: Vec<char> = name.chars().collect();
    let mut out = String::with_capacity(name.len() + 4);
    for (i, &c) in chars.iter().enumerate() {
        if c.is_ascii_uppercase() && i > 0 {
            let prev = chars[i - 1];
            let next_lower = chars.get(i + 1).is_some_and(|n| n.is_ascii_lowercase());
            if prev.is_ascii_lowercase()
                || prev.is_ascii_digit()
                || (prev.is_ascii_uppercase() && next_lower)
            {
                out.push('_');
            }
        }
        out.push(c.to_ascii_lowercase());
    }
    out
}
