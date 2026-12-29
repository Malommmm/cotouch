use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::json;
use tree_sitter::Node;

use super::routes::split_selector;
use super::{
    is_go_primitive, named_children_vec, node_text, resolve_var_type_from_expr, simple_go_type,
    unquote_go_string, GoCollector,
};
use crate::schema::EdgeRelation;

#[derive(Default)]
pub(super) struct BodyEffects {
    pub(super) reads: BTreeSet<String>,
    pub(super) writes: BTreeSet<String>,
    pub(super) accepts: BTreeSet<String>,
    pub(super) returns: BTreeSet<String>,
    pub(super) type_refs: BTreeSet<String>,
    pub(super) callees: BTreeSet<String>,
}

pub(super) fn emit_effects(
    owner: &str,
    fx: &BodyEffects,
    qfile: &str,
    line: usize,
    col: &mut GoCollector,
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
    for ty in &fx.accepts {
        col.push_edge(
            owner,
            &format!("type:{ty}"),
            EdgeRelation::AcceptsType,
            qfile,
            line,
            json!({}),
        );
    }
    for ty in &fx.returns {
        col.push_edge(
            owner,
            &format!("type:{ty}"),
            EdgeRelation::ReturnsType,
            qfile,
            line,
            json!({}),
        );
    }
}

pub(super) fn collect_local_var_types(
    node: Node<'_>,
    src: &str,
    vars: &mut HashMap<String, String>,
) {
    match node.kind() {
        "var_spec" => {
            if let Some(ty) = node
                .child_by_field_name("type")
                .and_then(|t| simple_go_type(t, src))
            {
                if !is_go_primitive(&ty) {
                    let mut nc = node.walk();
                    for n in node.children_by_field_name("name", &mut nc) {
                        vars.insert(node_text(n, src).trim().to_string(), ty.clone());
                    }
                }
            }
        }
        "short_var_declaration" | "assignment_statement" => {
            if let (Some(lhs), Some(rhs)) = (
                node.child_by_field_name("left"),
                node.child_by_field_name("right"),
            ) {
                for (l, r) in named_children_vec(lhs)
                    .into_iter()
                    .zip(named_children_vec(rhs))
                {
                    if l.kind() == "identifier" {
                        if let Some(ty) = resolve_var_type_from_expr(r, src, vars) {
                            vars.insert(node_text(l, src).trim().to_string(), ty);
                        }
                    }
                }
            }
        }
        _ => {}
    }
    for ch in named_children_vec(node) {
        collect_local_var_types(ch, src, vars);
    }
}

pub(super) fn scan_body_effects(
    node: Node<'_>,
    src: &str,
    local_vars: &HashMap<String, String>,
    table_names: &HashMap<String, String>,
    known_structs: &HashSet<String>,
    skip_ids: &mut HashSet<usize>,
    fx: &mut BodyEffects,
) {
    if node.kind() == "composite_literal" {
        if let Some(ty) = node
            .child_by_field_name("type")
            .and_then(|t| simple_go_type(t, src))
        {
            if !is_go_primitive(&ty) {
                fx.type_refs.insert(ty);
            }
        }
    } else if node.kind() == "type_identifier" {
        let t = node_text(node, src).trim();
        if known_structs.contains(t) {
            fx.type_refs.insert(t.to_string());
        }
    } else if node.kind() == "call_expression" {
        if !skip_ids.contains(&node.id()) {
            let chain = peel_gorm_chain(node, src);
            if let Some((tbl, is_write, is_read, ids)) =
                classify_gorm_chain(&chain, src, local_vars, table_names)
            {
                if is_write {
                    fx.writes.insert(tbl.clone());
                }
                if is_read {
                    fx.reads.insert(tbl);
                }
                skip_ids.extend(ids);
            }
        }
        if let Some(fn_node) = node.child_by_field_name("function") {
            let (_, method) = split_selector(fn_node, src);
            if !method.is_empty() {
                fx.callees.insert(method.clone());
            }
            let args = node
                .child_by_field_name("arguments")
                .map(named_children_vec)
                .unwrap_or_default();
            if matches!(
                method.as_str(),
                "ShouldBindJSON"
                    | "BindJSON"
                    | "ShouldBind"
                    | "Bind"
                    | "ShouldBindQuery"
                    | "BindQuery"
                    | "ShouldBindUri"
                    | "Decode"
            ) {
                if let Some(ty) = args
                    .first()
                    .and_then(|a| resolve_var_type_from_expr(*a, src, local_vars))
                {
                    fx.accepts.insert(ty);
                }
            } else if matches!(
                method.as_str(),
                "JSON" | "IndentedJSON" | "PureJSON" | "SecureJSON" | "XML" | "YAML"
            ) && args.len() >= 2
            {
                if let Some(ty) = resolve_var_type_from_expr(args[1], src, local_vars) {
                    fx.returns.insert(ty);
                }
            }
        }
    }
    for ch in named_children_vec(node) {
        scan_body_effects(
            ch,
            src,
            local_vars,
            table_names,
            known_structs,
            skip_ids,
            fx,
        );
    }
}

fn peel_gorm_chain<'a>(mut node: Node<'a>, src: &'a str) -> Vec<(usize, String, Vec<Node<'a>>)> {
    let mut out = Vec::new();
    while node.kind() == "call_expression" {
        let Some(fn_node) = node.child_by_field_name("function") else {
            break;
        };
        if fn_node.kind() != "selector_expression" {
            break;
        }
        let (Some(op), Some(field)) = (
            fn_node.child_by_field_name("operand"),
            fn_node.child_by_field_name("field"),
        ) else {
            break;
        };
        let args = node
            .child_by_field_name("arguments")
            .map(named_children_vec)
            .unwrap_or_default();
        out.push((node.id(), node_text(field, src).trim().to_string(), args));
        node = op;
    }
    out.reverse();
    out
}

fn classify_gorm_chain(
    chain: &[(usize, String, Vec<Node<'_>>)],
    src: &str,
    local_vars: &HashMap<String, String>,
    table_names: &HashMap<String, String>,
) -> Option<(String, bool, bool, Vec<usize>)> {
    let (mut tbl, mut has_write, mut has_read, mut ids) = (None, false, false, Vec::new());
    for (id, m, args) in chain {
        ids.push(*id);
        if m == "Table" {
            if let Some(t) = args
                .first()
                .and_then(|a| unquote_go_string(node_text(*a, src)))
            {
                tbl = Some(t.to_ascii_lowercase());
            }
        } else if m == "Model" {
            if let Some(ty) = args
                .first()
                .and_then(|a| resolve_var_type_from_expr(*a, src, local_vars))
            {
                tbl = table_names.get(&ty).cloned();
            }
        } else if matches!(
            m.as_str(),
            "Create"
                | "CreateInBatches"
                | "Save"
                | "Update"
                | "Updates"
                | "UpdateColumn"
                | "UpdateColumns"
                | "Delete"
                | "Exec"
        ) {
            has_write = true;
            if tbl.is_none() {
                if let Some(ty) = args
                    .first()
                    .and_then(|a| resolve_var_type_from_expr(*a, src, local_vars))
                {
                    tbl = table_names.get(&ty).cloned();
                }
            }
        } else if matches!(
            m.as_str(),
            "Find"
                | "First"
                | "Take"
                | "Last"
                | "Count"
                | "Scan"
                | "Pluck"
                | "FirstOrInit"
                | "Select"
        ) {
            has_read = true;
            if tbl.is_none() {
                if let Some(ty) = args
                    .first()
                    .and_then(|a| resolve_var_type_from_expr(*a, src, local_vars))
                {
                    tbl = table_names.get(&ty).cloned();
                }
            }
        }
    }
    tbl.filter(|_| has_write || has_read)
        .map(|t| (t, has_write, has_read && !has_write, ids))
}
