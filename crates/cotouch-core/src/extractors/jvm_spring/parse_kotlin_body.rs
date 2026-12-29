use std::collections::HashMap;

use tree_sitter::Node;

use super::{base_simple_type, extract_name_type};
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
        "property_declaration" => {
            let mut cursor = node.walk();
            let vd_opt = node
                .named_children(&mut cursor)
                .find(|c| c.kind() == "variable_declaration");
            if let Some(vd) = vd_opt {
                let (pn, pt) = extract_name_type(vd, src);
                if !pn.is_empty() && !pt.is_empty() {
                    m.local_vars.insert(pn, pt);
                }
            }
        }
        "return_expression" | "jump_expression"
            if node_text(node, src).trim_start().starts_with("return") =>
        {
            let mut rc = node.walk();
            let first = node.named_children(&mut rc).next();
            if let Some(expr) = first {
                m.returns.push(inspect_kotlin_return(expr, src));
            }
        }
        "when_expression" => {
            let mut wc = node.walk();
            for ch in node.named_children(&mut wc) {
                if ch.kind() == "when_subject" {
                    let txt = node_text(ch, src)
                        .trim()
                        .trim_start_matches('(')
                        .trim_end_matches(')')
                        .trim();
                    if !txt.is_empty() && txt.chars().all(|c| c.is_alphanumeric() || c == '_') {
                        m.switch_vars.insert(txt.to_string());
                    }
                }
            }
        }
        "navigation_expression" => {
            let mut nc = node.walk();
            let first = node.named_children(&mut nc).next();
            if let Some(lhs) = first {
                let s = simple_type_name(node_text(lhs, src));
                if s.chars().next().is_some_and(|c| c.is_ascii_uppercase()) {
                    m.enum_refs.insert(s.clone());
                    m.referenced_types.insert(s);
                }
            }
        }
        "type_identifier" | "user_type" => {
            let t = base_simple_type(node_text(node, src));
            if !t.is_empty() {
                m.referenced_types.insert(t);
            }
        }
        "call_expression" => record_call(node, src, consts, m),
        _ => {}
    }
    let mut cursor = node.walk();
    for ch in node.named_children(&mut cursor) {
        walk_body(ch, src, consts, m);
    }
}

fn record_call(node: Node<'_>, src: &str, consts: &HashMap<String, String>, m: &mut ParsedMethod) {
    let mut nc = node.walk();
    let kids: Vec<Node<'_>> = node.named_children(&mut nc).collect();
    let Some(callee) = kids.first() else { return };
    let (mut receiver, mut chain_parent, mut chain_root) = (None, None, None);
    let method = if callee.kind() == "navigation_expression" {
        let mut cc = callee.walk();
        let parts: Vec<Node<'_>> = callee.named_children(&mut cc).collect();
        if let Some(lhs) = parts.first() {
            if lhs.kind() == "call_expression" {
                chain_parent = last_callee_name(*lhs, src);
                chain_root = root_ident(*lhs, src);
            } else {
                let raw = node_text(*lhs, src).trim();
                receiver = Some(raw.strip_prefix("this.").unwrap_or(raw).trim().to_string());
            }
        }
        parts
            .last()
            .map(|p| {
                node_text(*p, src)
                    .trim()
                    .trim_start_matches('.')
                    .to_string()
            })
            .unwrap_or_default()
    } else {
        node_text(*callee, src).trim().to_string()
    };
    if method.is_empty() {
        return;
    }
    if matches!(method.as_str(), "afterCommit" | "registerSynchronization") {
        m.has_after_commit = true;
    }
    let mut args = Vec::new();
    let va_node = kids.iter().find(|k| k.kind() == "value_arguments").copied();
    if let Some(va) = va_node {
        let mut vc = va.walk();
        for a in va.named_children(&mut vc) {
            if a.kind() == "value_argument" {
                args.push(a);
            }
        }
    } else if let Some(suf) = kids.iter().find(|k| k.kind() == "call_suffix") {
        let mut sc = suf.walk();
        let va_opt = suf
            .named_children(&mut sc)
            .find(|c| c.kind() == "value_arguments");
        if let Some(va) = va_opt {
            let mut vc = va.walk();
            for a in va.named_children(&mut vc) {
                if a.kind() == "value_argument" {
                    args.push(a);
                }
            }
        }
    }
    let first_raw = args.first().map(|a| node_text(*a, src).trim().to_string());
    let first_str_arg = first_raw
        .as_deref()
        .and_then(|r| unquote_jvm_literal(r).or_else(|| resolve_str_expr(r, consts)));
    let first_arg_type = first_raw.as_deref().and_then(|r| {
        let head = r.split('(').next().unwrap_or(r).trim();
        m.local_vars
            .get(head)
            .map(|t| base_simple_type(t))
            .or_else(|| {
                head.chars()
                    .next()
                    .is_some_and(|c| c.is_ascii_uppercase())
                    .then(|| base_simple_type(head))
            })
    });
    let line = node.start_position().row + 1;
    let r_low = receiver.as_deref().unwrap_or("").to_ascii_lowercase();
    if method == "createNativeQuery"
        || (r_low.contains("jdbc")
            && matches!(
                method.as_str(),
                "query" | "queryForObject" | "queryForList" | "queryForMap" | "update" | "execute"
            ))
    {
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
        first_arg_raw: args.first().map(|a| node_text(*a, src).trim().to_string()),
        first_arg_type,
        line,
    });
}

fn last_callee_name(call: Node<'_>, src: &str) -> Option<String> {
    let mut c = call.walk();
    let callee = call.named_children(&mut c).next()?;
    let txt = node_text(callee, src).trim();
    txt.rsplit('.').next().map(|s| s.trim().to_string())
}

fn root_ident(mut call: Node<'_>, src: &str) -> Option<String> {
    loop {
        let mut c = call.walk();
        let callee = call.named_children(&mut c).next()?;
        if callee.kind() == "navigation_expression" {
            let mut nc = callee.walk();
            let lhs = callee.named_children(&mut nc).next()?;
            if lhs.kind() == "call_expression" {
                call = lhs;
                continue;
            }
            let raw = node_text(lhs, src).trim();
            return Some(raw.strip_prefix("this.").unwrap_or(raw).trim().to_string());
        }
        return None;
    }
}

fn inspect_kotlin_return(expr: Node<'_>, src: &str) -> ReturnExpr {
    let mut r = ReturnExpr::default();
    if matches!(expr.kind(), "simple_identifier" | "identifier") {
        r.ident = Some(node_text(expr, src).trim().to_string());
    } else if expr.kind() == "call_expression" {
        let mut cc = expr.walk();
        let kids: Vec<Node<'_>> = expr.named_children(&mut cc).collect();
        if let Some(va) = kids.iter().find(|k| k.kind() == "value_arguments") {
            let mut vc = va.walk();
            let first = va.named_children(&mut vc).next();
            if let Some(arg) = first {
                let mut ac = arg.walk();
                let inner = arg.named_children(&mut ac).next();
                if let Some(ie) = inner {
                    if matches!(ie.kind(), "simple_identifier" | "identifier") {
                        r.wrapped_arg_ident = Some(node_text(ie, src).trim().to_string());
                    }
                }
            }
        }
    }
    r
}
