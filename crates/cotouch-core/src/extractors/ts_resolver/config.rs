use oxc_ast::ast::*;

use crate::extractors::ts_contracts::{expr_to_url_string, key_str, obj_prop};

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

pub(in crate::extractors::ts_resolver) fn extract_typeof_import(
    ty: &TSType<'_>,
) -> Option<(String, String)> {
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
