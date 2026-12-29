use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::json;
use tree_sitter::Node;

use super::models::PyModelIndex;
use super::{named_children_vec, node_text, PyCollector};
use crate::schema::EdgeRelation;

#[derive(Default)]
pub(super) struct FnEffects {
    pub(super) reads: BTreeSet<String>,
    pub(super) writes: BTreeSet<String>,
    pub(super) enums: BTreeSet<String>,
}

pub(super) fn emit_fn_effects(
    owner: &str,
    fx: &FnEffects,
    qfile: &str,
    line: usize,
    col: &mut PyCollector,
) {
    for tbl in &fx.reads {
        col.push_edge(
            owner,
            &format!("table:{tbl}"),
            EdgeRelation::ReadsTable,
            qfile,
            line,
            json!({}),
        );
    }
    for tbl in &fx.writes {
        col.push_edge(
            owner,
            &format!("table:{tbl}"),
            EdgeRelation::WritesTable,
            qfile,
            line,
            json!({}),
        );
    }
    for en in &fx.enums {
        col.push_edge(
            owner,
            &format!("enum:{en}"),
            EdgeRelation::DispatchesEnum,
            qfile,
            line,
            json!({}),
        );
    }
}

pub(super) fn collect_local_models(
    node: Node<'_>,
    src: &str,
    model_idx: &PyModelIndex,
    vars: &mut HashMap<String, String>,
) {
    if node.kind() == "assignment" {
        if let Some(lhs) = node.child_by_field_name("left") {
            let lhs_name = node_text(lhs, src).trim();
            if let Some(rhs) = node.child_by_field_name("right") {
                if rhs.kind() == "call" {
                    let cname = rhs
                        .child_by_field_name("function")
                        .map(|f| node_text(f, src).trim())
                        .unwrap_or("");
                    if model_idx.table_by_model.contains_key(cname) {
                        vars.insert(lhs_name.to_string(), cname.to_string());
                    }
                }
            }
            if let Some(ty) = node.child_by_field_name("type") {
                let tname = node_text(ty, src).trim();
                if model_idx.table_by_model.contains_key(tname) {
                    vars.insert(lhs_name.to_string(), tname.to_string());
                }
            }
        }
    }
    for ch in named_children_vec(node) {
        collect_local_models(ch, src, model_idx, vars);
    }
}

pub(super) fn scan_fn_body(
    node: Node<'_>,
    src: &str,
    model_idx: &PyModelIndex,
    local_vars: &HashMap<String, String>,
    skip_ids: &mut HashSet<usize>,
    fx: &mut FnEffects,
) {
    if node.kind() == "attribute" {
        if let Some(obj) = node.child_by_field_name("object") {
            let name = node_text(obj, src).trim();
            if model_idx.enums.contains(name) {
                fx.enums.insert(name.to_string());
            } else if let Some(canon) = model_idx.enum_aliases.get(name) {
                fx.enums.insert(canon.clone());
            }
        }
    } else if node.kind() == "call" {
        if let Some(f) = node.child_by_field_name("function") {
            let args = node
                .child_by_field_name("arguments")
                .map(named_children_vec)
                .unwrap_or_default();
            if f.kind() == "identifier" {
                let fname = node_text(f, src).trim();
                if matches!(fname, "update" | "insert" | "delete") {
                    if let Some(tbl) = args
                        .first()
                        .and_then(|a| resolve_model_table(*a, src, model_idx, local_vars))
                    {
                        fx.writes.insert(tbl);
                    }
                } else if fname == "select" {
                    for a in &args {
                        if let Some(tbl) = resolve_model_table(*a, src, model_idx, local_vars) {
                            fx.reads.insert(tbl);
                        }
                    }
                }
            } else if f.kind() == "attribute" && !skip_ids.contains(&node.id()) {
                let attr = f
                    .child_by_field_name("attribute")
                    .map(|a| node_text(a, src).trim())
                    .unwrap_or("");
                if let Some((tbl, is_write, ids)) =
                    check_sa_query_chain(node, src, model_idx, local_vars)
                {
                    if is_write {
                        fx.writes.insert(tbl);
                    } else {
                        fx.reads.insert(tbl);
                    }
                    skip_ids.extend(ids);
                } else if matches!(attr, "add" | "add_all" | "delete" | "merge") {
                    for a in &args {
                        if let Some(tbl) = resolve_model_table(*a, src, model_idx, local_vars) {
                            fx.writes.insert(tbl);
                        } else if a.kind() == "list" {
                            for el in named_children_vec(*a) {
                                if let Some(tbl) =
                                    resolve_model_table(el, src, model_idx, local_vars)
                                {
                                    fx.writes.insert(tbl);
                                }
                            }
                        }
                    }
                } else if attr == "get" {
                    if let Some(tbl) = args
                        .first()
                        .and_then(|a| resolve_model_table(*a, src, model_idx, local_vars))
                    {
                        fx.reads.insert(tbl);
                    }
                }
            }
        }
    }
    for ch in named_children_vec(node) {
        scan_fn_body(ch, src, model_idx, local_vars, skip_ids, fx);
    }
}

fn check_sa_query_chain(
    mut node: Node<'_>,
    src: &str,
    model_idx: &PyModelIndex,
    local_vars: &HashMap<String, String>,
) -> Option<(String, bool, Vec<usize>)> {
    let (mut ids, mut is_write, mut tbl) = (Vec::new(), false, None);
    while node.kind() == "call" {
        let f = node.child_by_field_name("function")?;
        if f.kind() != "attribute" {
            break;
        }
        let (Some(obj), Some(attr_n)) = (
            f.child_by_field_name("object"),
            f.child_by_field_name("attribute"),
        ) else {
            break;
        };
        let attr = node_text(attr_n, src).trim();
        ids.push(node.id());
        if matches!(attr, "update" | "delete") {
            is_write = true;
        }
        if attr == "query" {
            let args = node
                .child_by_field_name("arguments")
                .map(named_children_vec)
                .unwrap_or_default();
            tbl = args
                .first()
                .and_then(|a| resolve_model_table(*a, src, model_idx, local_vars));
            break;
        }
        node = obj;
    }
    tbl.map(|t| (t, is_write, ids))
}

fn resolve_model_table(
    node: Node<'_>,
    src: &str,
    model_idx: &PyModelIndex,
    local_vars: &HashMap<String, String>,
) -> Option<String> {
    match node.kind() {
        "identifier" => {
            let n = node_text(node, src).trim();
            model_idx.table_by_model.get(n).cloned().or_else(|| {
                local_vars
                    .get(n)
                    .and_then(|m| model_idx.table_by_model.get(m).cloned())
            })
        }
        "call" => node.child_by_field_name("function").and_then(|f| {
            model_idx
                .table_by_model
                .get(node_text(f, src).trim())
                .cloned()
        }),
        "attribute" => node.child_by_field_name("object").and_then(|o| {
            model_idx
                .table_by_model
                .get(node_text(o, src).trim())
                .cloned()
        }),
        _ => None,
    }
}

pub(super) fn collect_test_refs(node: Node<'_>, src: &str, out: &mut BTreeSet<String>) {
    if node.kind() == "call" {
        if let Some(f) = node.child_by_field_name("function") {
            if f.kind() == "attribute" {
                if let Some(obj) = f.child_by_field_name("object") {
                    let oname = node_text(obj, src).trim();
                    if !oname.is_empty() {
                        out.insert(oname.to_string());
                    }
                }
            }
            let name = node_text(f, src)
                .trim()
                .rsplit('.')
                .next()
                .unwrap_or("")
                .trim();
            if !name.is_empty() {
                out.insert(name.to_string());
            }
        }
    } else if node.kind() == "identifier" {
        let s = node_text(node, src).trim();
        if !s.is_empty() && s.chars().next().is_some_and(|c| c.is_ascii_uppercase()) {
            out.insert(s.to_string());
        }
    }
    for ch in named_children_vec(node) {
        collect_test_refs(ch, src, out);
    }
}
