use std::collections::HashMap;

use oxc_ast::ast::*;

use super::HttpWrapperSpec;
use crate::extractors::ts_contracts::{expr_to_url_string, key_str, obj_prop, template_to_raw_url};

#[derive(Debug, Clone)]
pub(super) enum ArgBind {
    Param(usize),
    Lit(String),
    Obj(Vec<(String, ArgBind)>),
    Other,
}
pub(super) struct FnCallStub {
    pub(super) file: String,
    pub(super) export_name: String,
    pub(super) callee_file: Option<String>,
    pub(super) callee_name: String,
    pub(super) callee_prop: Option<String>,
    pub(super) local_axios_base: Option<Option<String>>,
    pub(super) args: Vec<ArgBind>,
}
fn collect_expr_calls<'a>(e: &'a Expression<'a>, out: &mut Vec<&'a CallExpression<'a>>) {
    match e.get_inner_expression() {
        Expression::AwaitExpression(a) => collect_expr_calls(&a.argument, out),
        Expression::StaticMemberExpression(sm) => collect_expr_calls(&sm.object, out),
        Expression::CallExpression(c) => {
            out.push(c);
            if let Expression::StaticMemberExpression(sm) = c.callee.get_inner_expression() {
                collect_expr_calls(&sm.object, out);
            }
        }
        _ => {}
    }
}
fn collect_stmt_calls<'a>(
    stmts: &'a [Statement<'a>],
    ret_only: bool,
    out: &mut Vec<&'a CallExpression<'a>>,
) {
    for s in stmts {
        match s {
            Statement::ReturnStatement(r) if ret_only => {
                if let Some(a) = &r.argument {
                    collect_expr_calls(a, out);
                }
            }
            Statement::VariableDeclaration(vd) if !ret_only => vd
                .declarations
                .iter()
                .filter_map(|d| d.init.as_ref())
                .for_each(|i| collect_expr_calls(i, out)),
            Statement::ExpressionStatement(e) if !ret_only => {
                collect_expr_calls(&e.expression, out)
            }
            Statement::BlockStatement(b) => collect_stmt_calls(&b.body, ret_only, out),
            Statement::TryStatement(t) => collect_stmt_calls(&t.block.body, ret_only, out),
            Statement::IfStatement(i) => {
                collect_stmt_calls(std::slice::from_ref(&i.consequent), ret_only, out);
                if let Some(a) = &i.alternate {
                    collect_stmt_calls(std::slice::from_ref(a), ret_only, out);
                }
            }
            _ => {}
        }
    }
}
pub(super) fn push_stub(
    rel: &str,
    exp: &str,
    params: &FormalParameters<'_>,
    fb: Option<&FunctionBody<'_>>,
    expr_body: Option<&Expression<'_>>,
    imports: &HashMap<String, (String, String)>,
    local_axios: &HashMap<String, Option<String>>,
    stubs: &mut Vec<FnCallStub>,
) {
    let pnames: Vec<String> = params
        .items
        .iter()
        .map(|p| {
            p.pattern
                .get_identifier_name()
                .map_or_else(String::new, |s| s.to_string())
        })
        .collect();
    let mut calls = Vec::new();
    if let Some(eb) = expr_body {
        collect_expr_calls(eb, &mut calls);
    }
    if let Some(b) = fb {
        collect_stmt_calls(&b.statements, true, &mut calls);
        collect_stmt_calls(&b.statements, false, &mut calls);
    }
    for call in calls {
        let args = call
            .arguments
            .iter()
            .filter_map(Argument::as_expression)
            .map(|a| build_bind(a, &pnames))
            .collect();
        let (raw_obj, prop) = match call.callee.get_inner_expression() {
            Expression::Identifier(id) => (id.name.to_string(), None),
            Expression::StaticMemberExpression(sm) => (
                sm.object
                    .get_identifier_reference()
                    .map(|i| i.name.to_string())
                    .unwrap_or_default(),
                Some(sm.property.name.to_string()),
            ),
            _ => continue,
        };
        if raw_obj.is_empty() {
            continue;
        }
        let (callee_file, callee_name, callee_prop) = match imports.get(&raw_obj) {
            Some((f, orig)) if orig == "*" => {
                let Some(p) = prop else { continue };
                (Some(f.clone()), p, None)
            }
            Some((f, orig)) => (Some(f.clone()), orig.clone(), prop),
            None => (None, raw_obj.clone(), prop),
        };
        stubs.push(FnCallStub {
            file: rel.into(),
            export_name: exp.into(),
            callee_file,
            callee_name,
            callee_prop,
            local_axios_base: local_axios.get(&raw_obj).cloned(),
            args,
        });
    }
}
pub(crate) fn apply_member_prop(
    spec: &HttpWrapperSpec,
    prop: Option<&str>,
) -> Option<HttpWrapperSpec> {
    let Some(p) = prop else {
        return Some(spec.clone());
    };
    if !spec.is_axios {
        return None;
    }
    if p == "request" {
        return Some(HttpWrapperSpec {
            config_param: Some(0),
            base_url: spec.base_url.clone(),
            ..Default::default()
        });
    }
    let m = http_method_from_prop(p)?;
    Some(HttpWrapperSpec {
        is_axios_query_cfg: matches!(m.as_str(), "GET" | "DELETE" | "HEAD" | "OPTIONS"),
        method: Some(m),
        url_param: Some(0),
        data_param: Some(1),
        base_url: spec.base_url.clone(),
        ..Default::default()
    })
}
pub(crate) fn builtin_seed_spec(
    name: &str,
    prop: Option<&str>,
    axios_base: Option<Option<String>>,
) -> Option<HttpWrapperSpec> {
    if name == "fetch" && prop.is_none() {
        return Some(HttpWrapperSpec {
            method: Some("GET".into()),
            url_param: Some(0),
            ..Default::default()
        });
    }
    (name == "axios" || axios_base.is_some())
        .then(|| {
            apply_member_prop(
                &HttpWrapperSpec {
                    is_axios: true,
                    config_param: Some(0),
                    base_url: axios_base.flatten(),
                    ..Default::default()
                },
                prop,
            )
        })
        .flatten()
}
fn build_bind(expr: &Expression<'_>, params: &[String]) -> ArgBind {
    match expr.get_inner_expression() {
        Expression::Identifier(id) => params
            .iter()
            .position(|p| p == id.name.as_str())
            .map_or(ArgBind::Other, ArgBind::Param),
        Expression::StringLiteral(s) => s
            .value
            .as_str()
            .map_or(ArgBind::Other, |v| ArgBind::Lit(v.to_string())),
        Expression::TemplateLiteral(tpl) => ArgBind::Lit(template_to_raw_url(tpl)),
        Expression::ObjectExpression(obj) => ArgBind::Obj(
            obj.properties
                .iter()
                .filter_map(|p| {
                    p.as_property()
                        .and_then(|op| Some((key_str(&op.key)?, build_bind(&op.value, params))))
                })
                .collect(),
        ),
        _ => ArgBind::Other,
    }
}
pub(super) fn derive_wrapper_spec(
    parent: &HttpWrapperSpec,
    args: &[ArgBind],
) -> Option<HttpWrapperSpec> {
    let mut out = HttpWrapperSpec {
        method: parent.method.clone(),
        fixed_url: parent.fixed_url.clone(),
        base_url: parent.base_url.clone(),
        ..Default::default()
    };
    if let Some(ci) = parent.config_param {
        match args.get(ci)? {
            ArgBind::Param(p) => out.config_param = Some(*p),
            ArgBind::Obj(es) => {
                for (k, v) in es {
                    match (k.as_str(), v) {
                        ("url", ArgBind::Param(p)) => out.url_param = Some(*p),
                        ("url", ArgBind::Lit(s)) => out.fixed_url = Some(s.clone()),
                        ("method", ArgBind::Lit(m)) => out.method = Some(m.to_ascii_uppercase()),
                        ("method", ArgBind::Param(p)) => out.method_param = Some(*p),
                        ("data" | "params" | "body", ArgBind::Param(p)) => {
                            out.data_param = Some(*p)
                        }
                        _ => {}
                    }
                }
            }
            _ => return None,
        }
    } else {
        if let Some(ui) = parent.url_param {
            match args.get(ui) {
                Some(ArgBind::Param(p)) => out.url_param = Some(*p),
                Some(ArgBind::Lit(s)) => out.fixed_url = Some(s.clone()),
                _ if out.fixed_url.is_none() => return None,
                _ => {}
            }
        }
        if let Some(ArgBind::Lit(m)) = parent.method_param.and_then(|i| args.get(i)) {
            out.method = Some(m.to_ascii_uppercase());
        }
        if let Some(ArgBind::Param(p)) = parent.method_param.and_then(|i| args.get(i)) {
            out.method_param = Some(*p);
        }
        match parent.data_param.and_then(|i| args.get(i)) {
            Some(ArgBind::Param(p)) => {
                out.data_param = Some(*p);
                out.is_axios_query_cfg = parent.is_axios_query_cfg;
            }
            Some(ArgBind::Obj(es)) => {
                for (k, v) in es {
                    if matches!(k.as_str(), "params" | "data" | "body") {
                        if let ArgBind::Param(p) = v {
                            out.data_param = Some(*p);
                        }
                    }
                }
            }
            _ => {}
        }
    }
    (out.config_param.is_some() || out.url_param.is_some() || out.fixed_url.is_some())
        .then_some(out)
}
pub(crate) fn find_proxy(expr: &Expression<'_>, out: &mut Vec<(String, String)>) {
    match expr.get_inner_expression() {
        Expression::AssignmentExpression(a) => find_proxy(&a.right, out),
        Expression::CallExpression(c) => c
            .arguments
            .iter()
            .filter_map(Argument::as_expression)
            .for_each(|a| find_proxy(a, out)),
        Expression::ArrowFunctionExpression(af) => match &af.body {
            ArrowFunctionBody::FunctionBody(fb) => find_proxy_in_stmts(&fb.statements, out),
            _ => {
                if let Some(e) = af.body.as_expression() {
                    find_proxy(e, out);
                }
            }
        },
        Expression::FunctionExpression(f) => {
            if let Some(b) = &f.body {
                find_proxy_in_stmts(&b.statements, out);
            }
        }
        Expression::ObjectExpression(obj) => {
            for p in obj
                .properties
                .iter()
                .filter_map(ObjectPropertyKind::as_property)
            {
                if !p.key.is_specific_static_name("proxy") {
                    find_proxy(&p.value, out);
                    continue;
                }
                let Expression::ObjectExpression(pobj) = p.value.get_inner_expression() else {
                    continue;
                };
                for ep in pobj
                    .properties
                    .iter()
                    .filter_map(ObjectPropertyKind::as_property)
                {
                    let (Some(pref), Expression::ObjectExpression(cfg)) =
                        (key_str(&ep.key), ep.value.get_inner_expression())
                    else {
                        continue;
                    };
                    let from = format!("/{}", pref.trim_matches(['^', '/']));
                    if let Some(rw) = obj_prop(cfg, "rewrite").and_then(extract_replace_arg) {
                        out.push((from, rw));
                    } else if let Some(Expression::ObjectExpression(pr)) =
                        obj_prop(cfg, "pathRewrite").map(Expression::get_inner_expression)
                    {
                        for rp in pr
                            .properties
                            .iter()
                            .filter_map(ObjectPropertyKind::as_property)
                        {
                            if let (Some(rk), Some(to)) =
                                (key_str(&rp.key), expr_to_url_string(&rp.value))
                            {
                                let r_from =
                                    format!("/{}", rk.replace(r"\/", "/").trim_matches(['^', '/']));
                                let eff_from = if r_from == "/" { from.clone() } else { r_from };
                                out.push((eff_from, to));
                            }
                        }
                    }
                }
            }
        }
        _ => {}
    }
}
fn find_proxy_in_stmts(stmts: &[Statement<'_>], out: &mut Vec<(String, String)>) {
    for stmt in stmts {
        match stmt {
            Statement::ReturnStatement(r) => {
                if let Some(a) = &r.argument {
                    find_proxy(a, out);
                }
            }
            Statement::BlockStatement(b) => find_proxy_in_stmts(&b.body, out),
            Statement::IfStatement(i) => {
                find_proxy_in_stmts(std::slice::from_ref(&i.consequent), out);
                if let Some(a) = &i.alternate {
                    find_proxy_in_stmts(std::slice::from_ref(a), out);
                }
            }
            _ => {}
        }
    }
}
fn extract_replace_arg(expr: &Expression<'_>) -> Option<String> {
    match expr.get_inner_expression() {
        Expression::ArrowFunctionExpression(af) => af
            .body
            .as_expression()
            .and_then(extract_replace_arg)
            .or_else(|| match &af.body {
                ArrowFunctionBody::FunctionBody(fb) => fb.statements.iter().find_map(|s| match s {
                    Statement::ReturnStatement(r) => {
                        r.argument.as_ref().and_then(extract_replace_arg)
                    }
                    _ => None,
                }),
                _ => None,
            }),
        Expression::CallExpression(c) => match c.callee.get_inner_expression() {
            Expression::StaticMemberExpression(sm) if sm.property.name == "replace" => c
                .arguments
                .get(1)?
                .as_expression()
                .and_then(expr_to_url_string),
            _ => None,
        },
        _ => None,
    }
}
pub(super) fn extract_typeof_import(ty: &TSType<'_>) -> Option<(String, String)> {
    match ty {
        TSType::TSIndexedAccessType(idx) => Some((
            extract_typeof_import(&idx.object_type)?.0,
            match &idx.index_type {
                TSType::TSLiteralType(l) => match &l.literal {
                    TSLiteral::StringLiteral(s) => s.value.as_str()?.to_string(),
                    _ => "default".into(),
                },
                _ => "default".into(),
            },
        )),
        TSType::TSTypeQuery(q) => match &q.expr_name {
            TSTypeQueryExprName::TSImportType(i) => {
                Some((i.source.value.as_str()?.to_string(), "default".into()))
            }
            _ => None,
        },
        TSType::TSImportType(i) => Some((
            i.source.value.as_str()?.to_string(),
            match &i.qualifier {
                Some(TSImportTypeQualifier::Identifier(id)) => id.name.to_string(),
                _ => "default".into(),
            },
        )),
        _ => None,
    }
}
pub(crate) fn http_method_from_prop(prop: &str) -> Option<String> {
    match prop.to_ascii_lowercase().as_str() {
        "get" | "post" | "put" | "delete" | "patch" | "head" | "options" => {
            Some(prop.to_ascii_uppercase())
        }
        "del" => Some("DELETE".into()),
        _ => None,
    }
}
