use oxc_ast::ast::*;
use serde_json::json;

use super::OrmQueryWalker;
use crate::extractors::ts_contracts::obj_prop;
use crate::schema::{Confidence, EdgeRelation, EdgeRow, NodeKind, NodeRole};

const TANSTACK_READ_FNS: &[&str] = &[
    "useQuery",
    "useSuspenseQuery",
    "useInfiniteQuery",
    "useSuspenseInfiniteQuery",
    "useQueries",
    "getQueryData",
    "fetchQuery",
    "prefetchQuery",
];
const TANSTACK_EVICT_FNS: &[&str] = &[
    "invalidateQueries",
    "setQueryData",
    "setQueriesData",
    "removeQueries",
    "resetQueries",
    "refetchQueries",
];

impl<'a> OrmQueryWalker<'a> {
    pub(super) fn collect_swr_imports(&mut self, program: &Program<'_>) {
        for stmt in &program.body {
            let Statement::ImportDeclaration(imp) = stmt else {
                continue;
            };
            let Some(src) = imp.source.value.as_str() else {
                continue;
            };
            if !matches!(
                src,
                "swr" | "swr/infinite" | "swr/immutable" | "swr/_internal"
            ) {
                continue;
            }
            for sp in imp.specifiers.iter().flatten() {
                match sp {
                    ImportDeclarationSpecifier::ImportDefaultSpecifier(s) => {
                        self.swr_hook_idents.insert(s.local.name.to_string());
                    }
                    ImportDeclarationSpecifier::ImportSpecifier(s) => {
                        let imp_n = s.imported.name().as_str();
                        if imp_n == "mutate" {
                            self.swr_mutate_idents.insert(s.local.name.to_string());
                        } else if matches!(imp_n, "useSWR" | "useSWRInfinite" | "useSWRImmutable") {
                            self.swr_hook_idents.insert(s.local.name.to_string());
                        }
                    }
                    _ => {}
                }
            }
        }
    }

    pub(super) fn try_extract_cache_call(&mut self, call: &CallExpression<'_>) {
        let (sl, el) = self.lines.span_lines(call.span);
        let (op_name, lib, rel, keys) = match call.callee.get_inner_expression() {
            Expression::Identifier(id) => {
                let nm = id.name.as_str();
                if TANSTACK_READ_FNS.contains(&nm) {
                    (
                        nm,
                        "tanstack-query",
                        EdgeRelation::ReadsCache,
                        extract_tanstack_keys(nm, &call.arguments),
                    )
                } else if TANSTACK_EVICT_FNS.contains(&nm) {
                    (
                        nm,
                        "tanstack-query",
                        EdgeRelation::EvictsCache,
                        extract_tanstack_keys(nm, &call.arguments),
                    )
                } else if self.swr_hook_idents.contains(nm) {
                    (
                        nm,
                        "swr",
                        EdgeRelation::ReadsCache,
                        extract_swr_keys(&call.arguments),
                    )
                } else if self.swr_mutate_idents.contains(nm) {
                    (
                        nm,
                        "swr",
                        EdgeRelation::EvictsCache,
                        extract_swr_keys(&call.arguments),
                    )
                } else {
                    return;
                }
            }
            Expression::StaticMemberExpression(sm) => {
                let nm = sm.property.name.as_str();
                if TANSTACK_READ_FNS.contains(&nm) {
                    (
                        nm,
                        "tanstack-query",
                        EdgeRelation::ReadsCache,
                        extract_tanstack_keys(nm, &call.arguments),
                    )
                } else if TANSTACK_EVICT_FNS.contains(&nm) {
                    (
                        nm,
                        "tanstack-query",
                        EdgeRelation::EvictsCache,
                        extract_tanstack_keys(nm, &call.arguments),
                    )
                } else {
                    return;
                }
            }
            _ => return,
        };
        if keys.is_empty() {
            return;
        }
        let (owner_name, owner_sl, owner_el, owner_tag) = match self.fn_stack.last() {
            Some((n, fsl, fel)) => (n.clone(), *fsl, *fel, format!("{n}_L{fsl}")),
            None => (format!("{op_name}@L{sl}"), sl, el, format!("L{sl}")),
        };
        let role = match self.file_role {
            NodeRole::FePage | NodeRole::FeComponent | NodeRole::FeApi => self.file_role,
            _ => NodeRole::FeApi,
        };
        for key in keys {
            let cid = format!("cache:{key}");
            let aid = format!("fe_call:{}:cache:{owner_tag}:{key}", self.qfile);
            self.insert_node(
                cid.clone(),
                NodeKind::CacheKey,
                NodeRole::ChannelKey,
                key.clone(),
                (sl, el),
                Confidence::Exact,
                json!({ "key": key, "lib": lib }),
            );
            self.insert_node(
                aid.clone(),
                NodeKind::FeCall,
                role,
                owner_name.clone(),
                (owner_sl, owner_el),
                Confidence::Exact,
                json!({ "cache_key": key, "op": op_name, "lib": lib }),
            );
            self.edges.insert(
                (aid.clone(), cid.clone(), rel),
                EdgeRow {
                    src_id: aid,
                    dst_id: cid,
                    relation: rel,
                    confidence: Confidence::Exact,
                    evidence: format!("{}:{sl}", self.qfile),
                    meta_json: json!({ "op": op_name, "lib": lib }).to_string(),
                },
            );
        }
    }
}

fn extract_tanstack_keys(op: &str, args: &[Argument<'_>]) -> Vec<String> {
    let Some(a0) = args.first().and_then(Argument::as_expression) else {
        return Vec::new();
    };
    if op == "useQueries" {
        if let Expression::ObjectExpression(o) = a0.get_inner_expression() {
            if let Some(Expression::ArrayExpression(arr)) =
                obj_prop(o, "queries").map(Expression::get_inner_expression)
            {
                return arr
                    .elements
                    .iter()
                    .filter_map(|el| {
                        let Expression::ObjectExpression(qo) =
                            el.as_expression()?.get_inner_expression()
                        else {
                            return None;
                        };
                        extract_cache_key_expr(obj_prop(qo, "queryKey")?)
                    })
                    .collect();
            }
        }
        return Vec::new();
    }
    let key_expr = match a0.get_inner_expression() {
        Expression::ObjectExpression(o) => obj_prop(o, "queryKey"),
        other => Some(other),
    };
    key_expr
        .and_then(extract_cache_key_expr)
        .into_iter()
        .collect()
}

fn extract_swr_keys(args: &[Argument<'_>]) -> Vec<String> {
    args.first()
        .and_then(Argument::as_expression)
        .and_then(|e| match e.get_inner_expression() {
            Expression::ArrowFunctionExpression(af) => {
                af.body.as_expression().and_then(extract_cache_key_expr)
            }
            other => extract_cache_key_expr(other),
        })
        .into_iter()
        .collect()
}

fn extract_cache_key_expr(expr: &Expression<'_>) -> Option<String> {
    match expr.get_inner_expression() {
        Expression::StringLiteral(s) => s
            .value
            .as_str()
            .map(str::trim)
            .filter(|v| !v.is_empty())
            .map(String::from),
        Expression::TemplateLiteral(t) if t.expressions.is_empty() => t
            .quasis
            .first()
            .map(|q| q.value.raw.as_str().trim())
            .filter(|v| !v.is_empty())
            .map(String::from),
        Expression::ArrayExpression(arr) => arr
            .elements
            .first()
            .and_then(|el| el.as_expression())
            .and_then(extract_cache_key_expr),
        _ => None,
    }
}
