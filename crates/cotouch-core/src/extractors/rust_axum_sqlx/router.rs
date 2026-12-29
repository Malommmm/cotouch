use std::collections::{BTreeMap, HashMap, HashSet};

use proc_macro2::TokenTree;
use serde_json::json;
use syn::{
    visit::{self, Visit},
    Attribute, Expr, FnArg, GenericArgument, ItemFn, Local, PathArguments, ReturnType, Stmt, Type,
};

use super::{
    expr_last_ident, expr_path_str, expr_str_lit, join_paths, make_node, pat_ident, HandlerSig,
    RawRoute, HTTP_VERBS,
};
use crate::extractors::canonicalize_http_path;
use crate::extractors::rust_tauri::{
    collect_custom_type_names, collect_return_dto_names, dto_node_id, fn_span_range, push_edge,
    span_range,
};
use crate::schema::{EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, Provenance};

pub(super) fn parse_handler_sig(f: &ItemFn) -> HandlerSig {
    let mut sig = HandlerSig {
        returns: match &f.sig.output {
            ReturnType::Type(_, ty) => collect_return_dto_names(ty),
            ReturnType::Default => Vec::new(),
        },
        lines: fn_span_range(f),
        ..Default::default()
    };
    for arg in &f.sig.inputs {
        if let FnArg::Typed(pt) = arg {
            inspect_handler_arg(&pt.ty, &mut sig);
        }
    }
    sig
}
fn inspect_handler_arg(ty: &Type, sig: &mut HandlerSig) {
    match ty {
        Type::Reference(r) => inspect_handler_arg(&r.elem, sig),
        Type::Paren(p) => inspect_handler_arg(&p.elem, sig),
        Type::Group(g) => inspect_handler_arg(&g.elem, sig),
        Type::Path(tp) => {
            if let Some(seg) = tp.path.segments.last() {
                let id = seg.ident.to_string();
                match id.as_str() {
                    "Option" | "Result" => {
                        if let PathArguments::AngleBracketed(ab) = &seg.arguments {
                            if let Some(GenericArgument::Type(inner)) = ab.args.first() {
                                inspect_handler_arg(inner, sig);
                            }
                        }
                    }
                    "Path" => {
                        if let PathArguments::AngleBracketed(ab) = &seg.arguments {
                            for ga in &ab.args {
                                if let GenericArgument::Type(inner) = ga {
                                    sig.path_accepts.extend(collect_custom_type_names(inner));
                                }
                            }
                        }
                    }
                    "Json" | "Form" | "Query" => {
                        if let PathArguments::AngleBracketed(ab) = &seg.arguments {
                            for ga in &ab.args {
                                if let GenericArgument::Type(inner) = ga {
                                    if id != "Query" && is_untyped_body_inner(inner) {
                                        sig.untyped_body = true;
                                    }
                                    sig.body_accepts.extend(collect_custom_type_names(inner));
                                }
                            }
                        }
                    }
                    "Bytes" | "String" | "Multipart" | "Payload" | "Body" => {
                        sig.untyped_body = true
                    }
                    _ => {}
                }
            }
        }
        _ => {}
    }
}
fn is_untyped_body_inner(ty: &Type) -> bool {
    match ty {
        Type::Reference(r) => is_untyped_body_inner(&r.elem), Type::Paren(p) => is_untyped_body_inner(&p.elem), Type::Group(g) => is_untyped_body_inner(&g.elem),
        Type::Path(tp) => tp.path.segments.last().is_some_and(|s| matches!(s.ident.to_string().as_str(), "Value" | "HashMap" | "BTreeMap" | "IndexMap" | "Map" | "Bytes" | "String") || (s.ident == "Option" && matches!(&s.arguments, PathArguments::AngleBracketed(ab) if ab.args.iter().any(|g| matches!(g, GenericArgument::Type(t) if is_untyped_body_inner(t)))))), _ => false,
    }
}
#[allow(clippy::too_many_arguments)]
pub(super) fn emit_route(
    raw_path: &str,
    method: &str,
    handler: Option<&str>,
    lines: (usize, usize),
    qfile: &str,
    sigs: &HashMap<String, HandlerSig>,
    known_enums: &HashSet<String>,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
    handler_endpoints: &mut HashMap<String, Vec<String>>,
) {
    let (m, canon, sig_opt) = (
        method.to_ascii_uppercase(),
        canonicalize_http_path(raw_path),
        handler.and_then(|h| sigs.get(h)),
    );
    let (nid, mut meta) = (
        format!("api:{m}:{canon}"),
        json!({"method": m, "canonical_path": canon, "raw_path": raw_path, "handler": handler}),
    );
    if sig_opt.is_some_and(|s| s.untyped_body) {
        meta["accepts_untyped_body"] = json!(true);
    }
    let node_lines = sig_opt.filter(|s| s.lines.0 > 0).map_or(lines, |s| s.lines);
    nodes.insert(
        nid.clone(),
        make_node(
            nid.clone(),
            qfile,
            NodeKind::Endpoint,
            NodeRole::Controller,
            format!("{m} {canon}"),
            node_lines,
            Provenance::Syn,
            meta,
        ),
    );
    let Some(h) = handler else { return };
    let entry = handler_endpoints.entry(h.to_string()).or_default();
    if !entry.contains(&nid) {
        entry.push(nid.clone());
    }
    if let Some(sig) = sig_opt {
        for (dtos, rel, m) in [
            (&sig.body_accepts, EdgeRelation::AcceptsType, json!({})),
            (
                &sig.path_accepts,
                EdgeRelation::AcceptsType,
                json!({"source": "path"}),
            ),
            (&sig.returns, EdgeRelation::ReturnsType, json!({})),
        ] {
            for dto in dtos {
                push_edge(
                    edges,
                    &nid,
                    &dto_node_id(dto, known_enums),
                    rel,
                    qfile,
                    node_lines.0,
                    m.clone(),
                );
            }
        }
    }
}

pub(super) fn parse_actix_route_attrs(attrs: &[Attribute]) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for attr in attrs {
        let Some(last) = attr
            .path()
            .segments
            .last()
            .map(|s| s.ident.to_string().to_ascii_lowercase())
        else {
            continue;
        };
        if HTTP_VERBS.contains(&last.as_str()) {
            if let Ok(lit) = attr.parse_args::<syn::LitStr>() {
                out.push((last.to_ascii_uppercase(), lit.value()));
            }
        } else if last == "route" {
            if let syn::Meta::List(ml) = &attr.meta {
                let toks: Vec<TokenTree> = ml.tokens.clone().into_iter().collect();
                if let Some(p) = toks.iter().find_map(|tt| match tt {
                    TokenTree::Literal(l) => syn::parse_str::<syn::LitStr>(&l.to_string())
                        .ok()
                        .map(|s| s.value()),
                    _ => None,
                }) {
                    let mut ms: Vec<String> = toks
                        .windows(3)
                        .filter_map(|w| match (&w[0], &w[1], &w[2]) {
                            (TokenTree::Ident(id), TokenTree::Punct(pu), TokenTree::Literal(l))
                                if id == "method" && pu.as_char() == '=' =>
                            {
                                syn::parse_str::<syn::LitStr>(&l.to_string())
                                    .ok()
                                    .map(|s| s.value().to_ascii_uppercase())
                            }
                            _ => None,
                        })
                        .collect();
                    if ms.is_empty() {
                        ms.push("GET".into());
                    }
                    for mv in ms {
                        out.push((mv, p.clone()));
                    }
                }
            }
        }
    }
    out
}
pub(super) struct ActixScopeVisitor<'a> {
    pub(super) mounts: &'a mut HashMap<String, Vec<String>>,
    pub(super) routes: &'a mut Vec<RawRoute>,
}
impl<'ast> Visit<'ast> for ActixScopeVisitor<'_> {
    fn visit_expr_method_call(&mut self, mc: &'ast syn::ExprMethodCall) {
        if let Some(prefix) = extract_web_scope_prefix(mc) {
            if mc.method == "service" {
                if let Some(h) = mc.args.first().and_then(expr_last_ident) {
                    let list = self.mounts.entry(h).or_default();
                    if !list.contains(&prefix) {
                        list.push(prefix);
                    }
                }
            } else if mc.method == "route" && mc.args.len() >= 2 {
                if let Some(sub) = expr_str_lit(&mc.args[0]) {
                    for (m, h) in extract_method_handlers(&mc.args[1]) {
                        self.routes.push(RawRoute {
                            path: join_paths(&prefix, &sub),
                            method: m,
                            handler: h,
                            lines: span_range(mc),
                        });
                    }
                }
            }
        }
        visit::visit_expr_method_call(self, mc);
    }
}
fn extract_web_scope_prefix(expr: &syn::ExprMethodCall) -> Option<String> {
    match &*expr.receiver {
        Expr::Call(c) => expr_path_str(&c.func)
            .filter(|p| p == "scope" || p.ends_with("::scope"))
            .and_then(|_| expr_str_lit(c.args.first()?)),
        Expr::MethodCall(inner) => extract_web_scope_prefix(inner),
        _ => None,
    }
}
pub(super) fn eval_fn_routers(
    f: &ItemFn,
    fn_routers: &HashMap<String, Vec<RawRoute>>,
    nested_fns: &mut HashSet<String>,
) -> Vec<RawRoute> {
    let (mut locals, mut consumed, mut tail) = (HashMap::new(), HashSet::new(), Vec::new());
    for stmt in &f.block.stmts {
        match stmt {
            Stmt::Local(Local {
                pat,
                init: Some(init),
                ..
            }) => {
                if let Some(vn) = pat_ident(pat) {
                    if let Some(r) =
                        eval_router_expr(&init.expr, &locals, fn_routers, &mut consumed, nested_fns)
                    {
                        locals.insert(vn, r);
                    }
                }
            }
            Stmt::Expr(Expr::Assign(a), _) => {
                if let Some(vn) = expr_last_ident(&a.left) {
                    if let Some(r) =
                        eval_router_expr(&a.right, &locals, fn_routers, &mut consumed, nested_fns)
                    {
                        consumed.remove(&vn);
                        locals.insert(vn, r);
                    }
                }
            }
            Stmt::Expr(e, _) => {
                if let Some(r) = eval_router_expr(e, &locals, fn_routers, &mut consumed, nested_fns)
                {
                    tail.extend(r);
                }
            }
            _ => {}
        }
    }
    for (vn, r) in locals {
        if !consumed.contains(&vn) {
            tail.extend(r);
        }
    }
    tail
}
fn eval_router_expr(
    expr: &Expr,
    locals: &HashMap<String, Vec<RawRoute>>,
    fn_routers: &HashMap<String, Vec<RawRoute>>,
    consumed: &mut HashSet<String>,
    nested_fns: &mut HashSet<String>,
) -> Option<Vec<RawRoute>> {
    match expr {
        Expr::Paren(p) => eval_router_expr(&p.expr, locals, fn_routers, consumed, nested_fns),
        Expr::Group(g) => eval_router_expr(&g.expr, locals, fn_routers, consumed, nested_fns),
        Expr::Return(r) => r
            .expr
            .as_deref()
            .and_then(|e| eval_router_expr(e, locals, fn_routers, consumed, nested_fns)),
        Expr::Block(b) => b.block.stmts.last().and_then(|s| match s {
            Stmt::Expr(e, None) | Stmt::Expr(e @ Expr::Return(_), _) => {
                eval_router_expr(e, locals, fn_routers, consumed, nested_fns)
            }
            _ => None,
        }),
        Expr::Path(_) => {
            let id = expr_last_ident(expr)?;
            let r = locals.get(&id)?.clone();
            consumed.insert(id);
            Some(r)
        }
        Expr::Call(c) => {
            let p = expr_path_str(&c.func)?;
            if p == "Router::new" || p.ends_with("::Router::new") {
                Some(Vec::new())
            } else {
                fn_routers.get(p.rsplit("::").next().unwrap_or(&p)).cloned()
            }
        }
        Expr::MethodCall(mc) if extract_web_scope_prefix(mc).is_none() => {
            let mut routes =
                eval_router_expr(&mc.receiver, locals, fn_routers, consumed, nested_fns)?;
            if let Some(rv) = expr_last_ident(&mc.receiver).filter(|v| locals.contains_key(v)) {
                consumed.insert(rv);
            }
            match mc.method.to_string().as_str() {
                "route" if mc.args.len() >= 2 => {
                    if let Some(sub) = expr_str_lit(&mc.args[0]) {
                        for (v, h) in extract_method_handlers(&mc.args[1]) {
                            routes.push(RawRoute {
                                path: sub.clone(),
                                method: v,
                                handler: h,
                                lines: span_range(mc),
                            });
                        }
                    }
                }
                "nest" | "nest_service" if mc.args.len() >= 2 => {
                    if let Some(pref) = expr_str_lit(&mc.args[0]) {
                        mark_nested(&mc.args[1], locals, fn_routers, consumed, nested_fns);
                        if let Some(sub) =
                            eval_router_expr(&mc.args[1], locals, fn_routers, consumed, nested_fns)
                        {
                            routes.extend(sub.into_iter().map(|mut sr| {
                                sr.path = join_paths(&pref, &sr.path);
                                sr
                            }));
                        }
                    }
                }
                "merge" if !mc.args.is_empty() => {
                    mark_nested(&mc.args[0], locals, fn_routers, consumed, nested_fns);
                    if let Some(sub) =
                        eval_router_expr(&mc.args[0], locals, fn_routers, consumed, nested_fns)
                    {
                        routes.extend(sub);
                    }
                }
                _ => {}
            }
            Some(routes)
        }
        _ => None,
    }
}
fn mark_nested(
    arg: &Expr,
    locals: &HashMap<String, Vec<RawRoute>>,
    fn_routers: &HashMap<String, Vec<RawRoute>>,
    consumed: &mut HashSet<String>,
    nested_fns: &mut HashSet<String>,
) {
    if let Some(id) = expr_last_ident(arg).filter(|k| locals.contains_key(k)) {
        consumed.insert(id);
    } else if let Expr::Call(c) = arg {
        if let Some(last) = expr_path_str(&c.func)
            .map(|p| p.rsplit("::").next().unwrap_or(&p).to_string())
            .filter(|k| fn_routers.contains_key(k))
        {
            nested_fns.insert(last);
        }
    }
}
fn extract_method_handlers(expr: &Expr) -> Vec<(String, Option<String>)> {
    let mut out = Vec::new();
    walk_method_router(expr, &mut out);
    out
}
fn walk_method_router(expr: &Expr, out: &mut Vec<(String, Option<String>)>) {
    match expr {
        Expr::Call(c) => {
            if let Some(last) = expr_path_str(&c.func)
                .map(|p| p.rsplit("::").next().unwrap_or(&p).to_ascii_lowercase())
                .filter(|l| HTTP_VERBS.contains(&l.as_str()))
            {
                out.push((
                    last.to_ascii_uppercase(),
                    c.args.first().and_then(expr_last_ident),
                ));
            }
        }
        Expr::MethodCall(mc) => {
            walk_method_router(&mc.receiver, out);
            let m = mc.method.to_string().to_ascii_lowercase();
            let verb = if HTTP_VERBS.contains(&m.as_str()) {
                Some(m)
            } else if m == "to" {
                match &*mc.receiver {
                    Expr::Call(rc) => expr_path_str(&rc.func)
                        .map(|p| p.rsplit("::").next().unwrap_or(&p).to_ascii_lowercase())
                        .filter(|l| HTTP_VERBS.contains(&l.as_str())),
                    _ => None,
                }
            } else {
                None
            };
            if let Some(v) = verb {
                out.push((
                    v.to_ascii_uppercase(),
                    mc.args.first().and_then(expr_last_ident),
                ));
            }
        }
        _ => {}
    }
}
