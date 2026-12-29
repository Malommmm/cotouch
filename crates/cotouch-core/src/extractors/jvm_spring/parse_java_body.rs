use std::collections::HashMap;

use tree_sitter::Node;

use super::base_simple_type;
use crate::extractors::jvm_model::{node_text, simple_type_name};
use crate::extractors::jvm_spring::annot::{resolve_str_expr, unquote_jvm_literal};
use crate::extractors::jvm_spring::{CallSite, InlineSql, ParsedMethod, ReturnExpr};

pub(super) fn walk_body(
    node: Node<'_>,
    src: &str,
    consts: &HashMap<String, String>,
    m: &mut ParsedMethod,
) {
    match node.kind() {
        "local_variable_declaration" => {
            if let Some(ty_n) = node.child_by_field_name("type") {
                let raw_vtype = node_text(ty_n, src).trim().to_string();
                if raw_vtype != "var" {
                    m.referenced_types.insert(base_simple_type(&raw_vtype));
                    let mut dc = node.walk();
                    for d in node.named_children(&mut dc) {
                        if d.kind() == "variable_declarator" {
                            if let Some(nm) = d.child_by_field_name("name") {
                                m.local_vars.insert(
                                    node_text(nm, src).trim().to_string(),
                                    raw_vtype.clone(),
                                );
                            }
                        }
                    }
                } else {
                    let mut dc = node.walk();
                    for d in node.named_children(&mut dc) {
                        if d.kind() == "variable_declarator" {
                            if let (Some(nm), Some(val)) = (
                                d.child_by_field_name("name"),
                                d.child_by_field_name("value"),
                            ) {
                                if let Some(inferred) = infer_expr_type(val, src, &m.local_vars) {
                                    m.referenced_types.insert(base_simple_type(&inferred));
                                    m.local_vars
                                        .insert(node_text(nm, src).trim().to_string(), inferred);
                                }
                            }
                        }
                    }
                }
            }
        }
        "return_statement" => {
            let mut rc = node.walk();
            let first = node.named_children(&mut rc).next();
            if let Some(expr) = first {
                m.returns.push(inspect_return_expr(expr, src));
            }
        }
        "switch_expression" | "switch_statement" => {
            if let Some(cond) = node.child_by_field_name("condition") {
                let txt = node_text(cond, src)
                    .trim()
                    .trim_start_matches('(')
                    .trim_end_matches(')')
                    .trim();
                if is_simple_ident(txt) {
                    m.switch_vars.insert(txt.to_string());
                }
            }
        }
        "field_access" => {
            if let Some(obj) = node.child_by_field_name("object") {
                let s = simple_type_name(node_text(obj, src).trim());
                if s.chars().next().is_some_and(|c| c.is_ascii_uppercase()) {
                    m.enum_refs.insert(s.clone());
                    m.referenced_types.insert(s);
                }
            }
        }
        "type_identifier" => {
            let t = node_text(node, src).trim();
            if !t.is_empty() {
                m.referenced_types.insert(t.to_string());
            }
        }
        "method_invocation" => record_call(node, src, consts, m),
        _ => {}
    }
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        walk_body(child, src, consts, m);
    }
}

fn record_call(node: Node<'_>, src: &str, consts: &HashMap<String, String>, m: &mut ParsedMethod) {
    let Some(name_n) = node.child_by_field_name("name") else {
        return;
    };
    let method = node_text(name_n, src).trim().to_string();
    if matches!(method.as_str(), "afterCommit" | "registerSynchronization") {
        m.has_after_commit = true;
    }
    let (mut receiver, mut chain_parent, mut chain_root) = (None, None, None);
    if let Some(obj) = node.child_by_field_name("object") {
        if obj.kind() == "method_invocation" {
            chain_parent = obj
                .child_by_field_name("name")
                .map(|n| node_text(n, src).trim().to_string());
            chain_root = extract_root_ident(obj, src);
        } else {
            let raw = node_text(obj, src).trim();
            if raw == "this" || raw == "super" {
                receiver = Some(raw.into());
            } else if let Some(rest) = raw.strip_prefix("this.") {
                receiver = Some(rest.trim().to_string());
            } else if raw.chars().next().is_some_and(|c| c.is_ascii_uppercase()) {
                m.referenced_types.insert(simple_type_name(raw));
                receiver = Some(raw.to_string());
            } else {
                receiver = Some(raw.to_string());
            }
        }
    }
    let mut args = Vec::new();
    if let Some(an) = node.child_by_field_name("arguments") {
        let mut ac = an.walk();
        for a in an.named_children(&mut ac) {
            args.push(a);
        }
    }
    let first_arg_raw = args.first().map(|a| node_text(*a, src).trim().to_string());
    let first_str_arg = first_arg_raw
        .as_deref()
        .and_then(|raw| unquote_jvm_literal(raw).or_else(|| resolve_str_expr(raw, consts)));
    let first_arg_type = args
        .first()
        .and_then(|a| infer_expr_type(*a, src, &m.local_vars));
    let line = node.start_position().row + 1;
    if is_inline_sql_call(&method, receiver.as_deref()) {
        if let Some(sql) = first_str_arg.as_deref() {
            m.inline_sqls.push(InlineSql {
                sql: sql.to_string(),
            });
        }
    }
    m.calls.push(CallSite {
        receiver,
        chain_parent,
        chain_root,
        method,
        arg_count: args.len(),
        first_str_arg,
        first_arg_raw,
        first_arg_type,
        line,
    });
}

fn is_inline_sql_call(method: &str, receiver: Option<&str>) -> bool {
    let r = receiver.unwrap_or("").to_ascii_lowercase();
    method == "createNativeQuery"
        || ((r.contains("jdbctemplate") || r.contains("jdbc"))
            && matches!(
                method,
                "query" | "queryForObject" | "queryForList" | "queryForMap" | "update" | "execute"
            ))
}

fn extract_root_ident(mut node: Node<'_>, src: &str) -> Option<String> {
    while node.kind() == "method_invocation" {
        node = node.child_by_field_name("object")?;
    }
    let raw = node_text(node, src).trim();
    Some(raw.strip_prefix("this.").unwrap_or(raw).trim().to_string())
}

fn infer_expr_type(
    node: Node<'_>,
    src: &str,
    local_vars: &HashMap<String, String>,
) -> Option<String> {
    match node.kind() {
        "object_creation_expression" => node
            .child_by_field_name("type")
            .map(|t| base_simple_type(node_text(t, src))),
        "identifier" => local_vars
            .get(node_text(node, src).trim())
            .map(|t| base_simple_type(t)),
        _ => None,
    }
}

fn inspect_return_expr(node: Node<'_>, src: &str) -> ReturnExpr {
    let mut r = ReturnExpr::default();
    match node.kind() {
        "identifier" => r.ident = Some(node_text(node, src).trim().to_string()),
        "object_creation_expression" => {
            r.constructed_type = node
                .child_by_field_name("type")
                .map(|t| node_text(t, src).trim().to_string());
        }
        "method_invocation" => {
            if let Some(args) = node.child_by_field_name("arguments") {
                let mut ac = args.walk();
                let first_opt = args.named_children(&mut ac).next();
                if let Some(first) = first_opt {
                    if first.kind() == "identifier" {
                        r.wrapped_arg_ident = Some(node_text(first, src).trim().to_string());
                    } else if first.kind() == "object_creation_expression" {
                        r.wrapped_arg_type = first
                            .child_by_field_name("type")
                            .map(|t| node_text(t, src).trim().to_string());
                    } else if first.kind() == "method_invocation" {
                        let sub = inspect_return_expr(first, src);
                        r.wrapped_arg_ident = sub.ident.or(sub.wrapped_arg_ident);
                        r.wrapped_arg_type = sub.constructed_type.or(sub.wrapped_arg_type);
                    }
                }
            }
        }
        _ => {}
    }
    r
}

fn is_simple_ident(s: &str) -> bool {
    !s.is_empty() && s.chars().all(|c| c.is_alphanumeric() || c == '_')
}
