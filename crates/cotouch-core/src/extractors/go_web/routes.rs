use std::collections::{HashMap, HashSet};

use serde_json::json;
use tree_sitter::Node;

use super::gorm_effects::{collect_local_var_types, emit_effects, scan_body_effects, BodyEffects};
use super::{
    join_go_path, named_children_vec, node_lines, node_text, resolve_var_type_from_expr,
    split_ident_words, unquote_go_string, GoCollector,
};
use crate::extractors::canonicalize_http_path;
use crate::schema::{NodeKind, NodeRole};

#[derive(Clone, Default)]
pub(super) struct AuthState {
    has_auth: bool,
    is_public: bool,
}

impl AuthState {
    fn apply(&mut self, other: &AuthState) {
        if other.is_public {
            self.is_public = true;
            self.has_auth = false;
        } else if other.has_auth {
            self.has_auth = true;
            self.is_public = false;
        }
    }
}

#[derive(Clone, Default)]
pub(super) struct GroupState {
    prefix: String,
    auth: AuthState,
}

#[allow(clippy::too_many_arguments)]
pub(super) fn scan_routes_and_grpc(
    node: Node<'_>,
    src: &str,
    qfile: &str,
    groups: &mut HashMap<String, GroupState>,
    local_vars: &HashMap<String, String>,
    table_names: &HashMap<String, String>,
    known_structs: &HashSet<String>,
    handler_eps: &mut HashMap<String, Vec<String>>,
    grpc_regs: &mut Vec<(String, String, usize)>,
    col: &mut GoCollector,
) {
    if matches!(
        node.kind(),
        "short_var_declaration" | "assignment_statement"
    ) {
        if let (Some(lhs), Some(rhs)) = (
            node.child_by_field_name("left"),
            node.child_by_field_name("right"),
        ) {
            for (l, r) in named_children_vec(lhs)
                .into_iter()
                .zip(named_children_vec(rhs))
            {
                if l.kind() == "identifier" {
                    if let Some(gs) = eval_group_expr(r, src, groups) {
                        groups.insert(node_text(l, src).trim().to_string(), gs);
                    }
                }
            }
        }
    }
    if node.kind() == "call_expression" {
        let stop = handle_call_expr(
            node,
            src,
            qfile,
            groups,
            local_vars,
            table_names,
            known_structs,
            handler_eps,
            grpc_regs,
            col,
        );
        if stop {
            return;
        }
    }
    for ch in named_children_vec(node) {
        scan_routes_and_grpc(
            ch,
            src,
            qfile,
            groups,
            local_vars,
            table_names,
            known_structs,
            handler_eps,
            grpc_regs,
            col,
        );
    }
}

#[allow(clippy::too_many_arguments)]
fn handle_call_expr(
    node: Node<'_>,
    src: &str,
    qfile: &str,
    groups: &mut HashMap<String, GroupState>,
    local_vars: &HashMap<String, String>,
    table_names: &HashMap<String, String>,
    known_structs: &HashSet<String>,
    handler_eps: &mut HashMap<String, Vec<String>>,
    grpc_regs: &mut Vec<(String, String, usize)>,
    col: &mut GoCollector,
) -> bool {
    let Some(fn_node) = node.child_by_field_name("function") else {
        return false;
    };
    let args = node
        .child_by_field_name("arguments")
        .map(named_children_vec)
        .unwrap_or_default();
    let (recv_expr, method) = split_selector(fn_node, src);
    if let Some(svc) = method
        .strip_prefix("Register")
        .and_then(|s| s.strip_suffix("Server"))
    {
        if !svc.is_empty() && args.len() >= 2 {
            if let Some(impl_ty) = resolve_var_type_from_expr(args[1], src, local_vars) {
                grpc_regs.push((svc.to_string(), impl_ty, node_lines(node).0));
            }
        }
    }
    if method == "Use" {
        if let Some(recv) = recv_expr {
            let var = node_text(recv, src).trim().to_string();
            let auth = classify_args_auth(&args, src);
            groups.entry(var).or_default().auth.apply(&auth);
        }
        return false;
    }
    if method == "Route" && args.len() >= 2 {
        if let (Some(recv), Some(sub)) = (recv_expr, unquote_go_string(node_text(args[0], src))) {
            let mut gs = eval_group_expr(recv, src, groups).unwrap_or_default();
            gs.prefix = join_go_path(&gs.prefix, &sub);
            if let Some(closure) = args.iter().rev().find(|a| a.kind() == "func_literal") {
                let mut sub_groups = groups.clone();
                if let Some(pname) = first_param_name(*closure, src) {
                    sub_groups.insert(pname, gs);
                }
                if let Some(body) = closure.child_by_field_name("body") {
                    scan_routes_and_grpc(
                        body,
                        src,
                        qfile,
                        &mut sub_groups,
                        local_vars,
                        table_names,
                        known_structs,
                        handler_eps,
                        grpc_regs,
                        col,
                    );
                }
                return true;
            }
        }
        return false;
    }
    if let Some(verb) = normalize_go_http_verb(&method) {
        emit_route_call(
            node,
            recv_expr,
            verb,
            &args,
            src,
            qfile,
            groups,
            local_vars,
            table_names,
            known_structs,
            handler_eps,
            col,
        );
    }
    false
}

#[allow(clippy::too_many_arguments)]
fn emit_route_call(
    node: Node<'_>,
    recv_expr: Option<Node<'_>>,
    verb: &str,
    args: &[Node<'_>],
    src: &str,
    qfile: &str,
    groups: &HashMap<String, GroupState>,
    local_vars: &HashMap<String, String>,
    table_names: &HashMap<String, String>,
    known_structs: &HashSet<String>,
    handler_eps: &mut HashMap<String, Vec<String>>,
    col: &mut GoCollector,
) {
    let (Some(recv), Some(sub)) = (
        recv_expr,
        args.first()
            .and_then(|a| unquote_go_string(node_text(*a, src))),
    ) else {
        return;
    };
    let gs = eval_group_expr(recv, src, groups).unwrap_or_default();
    let canon = canonicalize_http_path(&join_go_path(&gs.prefix, &sub));
    let ep_id = format!("api:{verb}:{canon}");
    let mut auth = gs.auth.clone();
    let mid_args = if args.len() > 2 {
        &args[1..args.len() - 1]
    } else {
        &[]
    };
    auth.apply(&classify_args_auth(mid_args, src));
    let handler_arg = args.last().filter(|_| args.len() >= 2);
    let handler_name = handler_arg
        .map(|h| extract_handler_label(*h, src))
        .unwrap_or_default();
    let lines = node_lines(node);
    col.make_node(
        ep_id.clone(),
        qfile,
        NodeKind::Endpoint,
        NodeRole::Controller,
        format!("{verb} {canon}"),
        lines,
        json!({
            "method": verb,
            "canonical_path": canon,
            "controller": node_text(recv, src).trim(),
            "class_prefix": gs.prefix,
            "handler": handler_name,
            "has_auth": auth.has_auth,
            "is_public": auth.is_public,
        }),
    );
    let Some(h) = handler_arg else { return };
    if h.kind() == "func_literal" {
        if let Some(body) = h.child_by_field_name("body") {
            let (mut fx, mut skip) = (BodyEffects::default(), HashSet::new());
            let mut cvars = local_vars.clone();
            collect_local_var_types(body, src, &mut cvars);
            scan_body_effects(
                body,
                src,
                &cvars,
                table_names,
                known_structs,
                &mut skip,
                &mut fx,
            );
            emit_effects(&ep_id, &fx, qfile, lines.0, col);
        }
    } else if !handler_name.is_empty() {
        let mut scoped_key = None;
        if let Some(recv_var) = h.child_by_field_name("operand") {
            if let Some(rty) = local_vars.get(node_text(recv_var, src).trim()) {
                scoped_key = Some(format!("{rty}.{handler_name}"));
            }
        }
        let key = scoped_key.unwrap_or(handler_name);
        handler_eps.entry(key).or_default().push(ep_id);
    }
}

fn eval_group_expr(
    node: Node<'_>,
    src: &str,
    groups: &HashMap<String, GroupState>,
) -> Option<GroupState> {
    match node.kind() {
        "identifier" => groups.get(node_text(node, src).trim()).cloned(),
        "call_expression" => {
            let fn_node = node.child_by_field_name("function")?;
            let (recv_opt, method) = split_selector(fn_node, src);
            let args = node
                .child_by_field_name("arguments")
                .map(named_children_vec)
                .unwrap_or_default();
            if method == "Group" || method == "With" {
                let mut base = recv_opt
                    .and_then(|r| eval_group_expr(r, src, groups))
                    .unwrap_or_default();
                if method == "Group" {
                    if let Some(sub) = args
                        .first()
                        .and_then(|a| unquote_go_string(node_text(*a, src)))
                    {
                        base.prefix = join_go_path(&base.prefix, &sub);
                        base.auth.apply(&classify_args_auth(&args[1..], src));
                        return Some(base);
                    }
                }
                base.auth.apply(&classify_args_auth(&args, src));
                return Some(base);
            }
            None
        }
        _ => None,
    }
}

pub(super) fn split_selector<'a>(fn_node: Node<'a>, src: &'a str) -> (Option<Node<'a>>, String) {
    if fn_node.kind() == "selector_expression" {
        (
            fn_node.child_by_field_name("operand"),
            fn_node
                .child_by_field_name("field")
                .map(|f| node_text(f, src).trim().to_string())
                .unwrap_or_default(),
        )
    } else {
        (None, node_text(fn_node, src).trim().to_string())
    }
}

fn extract_handler_label(node: Node<'_>, src: &str) -> String {
    match node.kind() {
        "identifier" => node_text(node, src).trim().to_string(),
        "selector_expression" => node
            .child_by_field_name("field")
            .map(|f| node_text(f, src).trim().to_string())
            .unwrap_or_default(),
        _ => String::new(),
    }
}

fn normalize_go_http_verb(m: &str) -> Option<&'static str> {
    match m {
        "GET" | "Get" => Some("GET"),
        "POST" | "Post" => Some("POST"),
        "PUT" | "Put" => Some("PUT"),
        "DELETE" | "Delete" => Some("DELETE"),
        "PATCH" | "Patch" => Some("PATCH"),
        "HEAD" | "Head" => Some("HEAD"),
        "OPTIONS" | "Options" => Some("OPTIONS"),
        "Any" | "All" | "Handle" | "HandleFunc" => Some("ANY"),
        _ => None,
    }
}

fn classify_args_auth(args: &[Node<'_>], src: &str) -> AuthState {
    let mut state = AuthState::default();
    let pub_keys = [
        "allowany",
        "public",
        "anonymous",
        "noauth",
        "skipauth",
        "permitall",
    ];
    let pub_pairs = [
        ("allow", "any"),
        ("no", "auth"),
        ("skip", "auth"),
        ("permit", "all"),
    ];
    let auth_words = [
        "auth", "authn", "authz", "oauth", "jwt", "bearer", "rbac", "acl",
    ];
    let auth_sub = [
        "authmiddleware",
        "requireauth",
        "requireadmin",
        "verifytoken",
        "authguard",
        "loginrequired",
        "checkauth",
        "withauth",
    ];
    for a in args {
        let raw = node_text(*a, src);
        let lower = raw.to_ascii_lowercase();
        let words = split_ident_words(raw);
        let is_pub = pub_keys.iter().any(|k| lower.contains(k))
            || pub_pairs
                .iter()
                .any(|(x, y)| words.windows(2).any(|w| w[0] == *x && w[1] == *y));
        let is_auth = auth_sub.iter().any(|k| lower.contains(k))
            || words.iter().any(|w| auth_words.contains(&w.as_str()))
            || words.windows(2).any(|w| {
                w[0] == "require"
                    && matches!(w[1].as_str(), "auth" | "admin" | "role" | "perm" | "login")
            })
            || words
                .windows(2)
                .any(|w| w[0] == "verify" && matches!(w[1].as_str(), "token" | "jwt" | "auth"));
        if is_pub {
            state.apply(&AuthState {
                has_auth: false,
                is_public: true,
            });
        } else if is_auth {
            state.apply(&AuthState {
                has_auth: true,
                is_public: false,
            });
        }
    }
    state
}

fn first_param_name(func_lit: Node<'_>, src: &str) -> Option<String> {
    let params = func_lit.child_by_field_name("parameters")?;
    let first = named_children_vec(params).into_iter().next()?;
    let mut nc = first.walk();
    let res = first
        .children_by_field_name("name", &mut nc)
        .next()
        .map(|n| node_text(n, src).trim().to_string());
    res
}
