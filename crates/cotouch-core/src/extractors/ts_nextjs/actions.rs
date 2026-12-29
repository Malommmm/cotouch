use std::collections::HashSet;

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::Span;

use crate::extractors::source_type_for_path;
use crate::extractors::ts_contracts::stmt_decl;

#[derive(Debug, Clone, Default)]
pub(super) struct ActionModuleInfo {
    pub(super) file_level: bool,
    pub(super) inline_actions: HashSet<String>,
    pub(super) file_actions: HashSet<String>,
    pub(super) type_exports: HashSet<String>,
    pub(super) non_action_exports: HashSet<String>,
    pub(super) all_value_exports: HashSet<String>,
}

fn has_use_server(directives: &[Directive<'_>]) -> bool {
    directives
        .iter()
        .any(|d| d.expression.value.as_str() == Some("use server"))
}

fn fn_body_has_use_server(body: &Option<oxc_allocator::Box<'_, FunctionBody<'_>>>) -> bool {
    body.as_ref().is_some_and(|b| has_use_server(&b.directives))
}

fn expr_has_inline_use_server(expr: &Expression<'_>) -> bool {
    match expr.get_inner_expression() {
        Expression::ArrowFunctionExpression(af) => match &af.body {
            ArrowFunctionBody::FunctionBody(fb) => has_use_server(&fb.directives),
            _ => false,
        },
        Expression::FunctionExpression(f) => fn_body_has_use_server(&f.body),
        _ => false,
    }
}

fn is_async_fn_expr(expr: &Expression<'_>) -> bool {
    match expr.get_inner_expression() {
        Expression::ArrowFunctionExpression(af) => af.r#async,
        Expression::FunctionExpression(f) => f.r#async,
        _ => false,
    }
}

fn collect_bound_idents(pat: &BindingPattern<'_>, out: &mut Vec<String>) {
    match pat {
        BindingPattern::BindingIdentifier(id) => out.push(id.name.to_string()),
        BindingPattern::AssignmentPattern(ap) => collect_bound_idents(&ap.left, out),
        BindingPattern::ObjectPattern(op) => {
            for p in &op.properties {
                collect_bound_idents(&p.value, out);
            }
            if let Some(rest) = &op.rest {
                collect_bound_idents(&rest.argument, out);
            }
        }
        BindingPattern::ArrayPattern(ap) => {
            for el in &ap.elements {
                if let Some(bp) = el.as_binding_pattern() {
                    collect_bound_idents(bp, out);
                }
            }
            if let Some(rest) = &ap.rest {
                collect_bound_idents(&rest.argument, out);
            }
        }
    }
}

pub(super) fn analyze_action_module(rel_path: &str, src: &str) -> ActionModuleInfo {
    let alloc = Allocator::default();
    let ret = Parser::new(&alloc, src, source_type_for_path(rel_path)).parse();
    collect_server_action_defs(&ret.program).0
}

pub(super) fn collect_server_action_defs(
    program: &Program<'_>,
) -> (ActionModuleInfo, Vec<(String, Span, &'static str)>) {
    let file_level = has_use_server(&program.directives);
    let scope = if file_level { "file" } else { "inline" };
    let mut local_inline = HashSet::new();
    let mut local_async_fns = HashSet::new();
    let mut local_types = HashSet::new();
    let mut info = ActionModuleInfo {
        file_level,
        ..Default::default()
    };
    let mut defs = Vec::new();
    let mut seen = HashSet::new();

    for stmt in &program.body {
        if let Some((decl, is_exp)) = stmt_decl(stmt) {
            match decl {
                Declaration::FunctionDeclaration(f) => {
                    if let Some(id) = &f.id {
                        let name = id.name.to_string();
                        let inline = fn_body_has_use_server(&f.body);
                        let is_async = f.r#async;
                        if inline {
                            local_inline.insert(name.clone());
                        }
                        if is_async {
                            local_async_fns.insert(name.clone());
                        }
                        if is_exp {
                            info.all_value_exports.insert(name.clone());
                            if (file_level && is_async) || inline {
                                if seen.insert(name.clone()) {
                                    defs.push((name.clone(), f.span, scope));
                                }
                                if file_level {
                                    info.file_actions.insert(name);
                                } else {
                                    info.inline_actions.insert(name);
                                }
                            } else if file_level {
                                info.non_action_exports.insert(name);
                            }
                        }
                    }
                }
                Declaration::VariableDeclaration(vd) => {
                    for d in &vd.declarations {
                        let Some(id) = d.id.get_identifier_name() else {
                            if is_exp {
                                let mut bound = Vec::new();
                                collect_bound_idents(&d.id, &mut bound);
                                for name in bound {
                                    info.all_value_exports.insert(name.clone());
                                    if file_level {
                                        info.non_action_exports.insert(name);
                                    }
                                }
                            }
                            continue;
                        };
                        let name = id.to_string();
                        let inline = d.init.as_ref().is_some_and(expr_has_inline_use_server);
                        let is_async = d.init.as_ref().is_some_and(is_async_fn_expr);
                        if inline {
                            local_inline.insert(name.clone());
                        }
                        if is_async {
                            local_async_fns.insert(name.clone());
                        }
                        if is_exp {
                            info.all_value_exports.insert(name.clone());
                            if (file_level && is_async) || inline {
                                if seen.insert(name.clone()) {
                                    defs.push((name.clone(), d.span, scope));
                                }
                                if file_level {
                                    info.file_actions.insert(name);
                                } else {
                                    info.inline_actions.insert(name);
                                }
                            } else if file_level {
                                info.non_action_exports.insert(name);
                            }
                        }
                    }
                }
                Declaration::ClassDeclaration(c) => {
                    if let Some(id) = &c.id {
                        let name = id.name.to_string();
                        if is_exp {
                            info.all_value_exports.insert(name.clone());
                            if file_level {
                                info.non_action_exports.insert(name);
                            }
                        }
                    }
                }
                Declaration::TSInterfaceDeclaration(d) => {
                    let name = d.id.name.to_string();
                    local_types.insert(name.clone());
                    if is_exp {
                        info.type_exports.insert(name);
                    }
                }
                Declaration::TSTypeAliasDeclaration(d) => {
                    let name = d.id.name.to_string();
                    local_types.insert(name.clone());
                    if is_exp {
                        info.type_exports.insert(name);
                    }
                }
                Declaration::TSEnumDeclaration(e) => {
                    let name = e.id.name.to_string();
                    local_types.insert(name.clone());
                    if is_exp {
                        info.type_exports.insert(name.clone());
                        if file_level {
                            info.non_action_exports.insert(name);
                        }
                    }
                }
                _ => {}
            }
        }
        match stmt {
            Statement::ExportDefaultDeclaration(ed) => {
                let (inline, is_async) = match &ed.declaration {
                    ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                        (fn_body_has_use_server(&f.body), f.r#async)
                    }
                    ExportDefaultDeclarationKind::TSInterfaceDeclaration(_) => {
                        info.type_exports.insert("default".into());
                        continue;
                    }
                    _ => {
                        let expr = ed.declaration.as_expression();
                        (
                            expr.is_some_and(expr_has_inline_use_server),
                            expr.is_some_and(is_async_fn_expr),
                        )
                    }
                };
                info.all_value_exports.insert("default".into());
                if (file_level && is_async) || inline {
                    if seen.insert("default".to_string()) {
                        defs.push(("default".into(), ed.span, scope));
                    }
                    if file_level {
                        info.file_actions.insert("default".into());
                    } else {
                        info.inline_actions.insert("default".into());
                    }
                } else if file_level {
                    info.non_action_exports.insert("default".into());
                }
            }
            Statement::ExportNamedDeclaration(en) => {
                for sp in &en.specifiers {
                    let exp = sp.exported.name().to_string();
                    let loc = sp.local.name().as_str();
                    if en.export_kind.is_type()
                        || sp.export_kind.is_type()
                        || local_types.contains(loc)
                    {
                        info.type_exports.insert(exp);
                        continue;
                    }
                    info.all_value_exports.insert(exp.clone());
                    let is_action =
                        (file_level && local_async_fns.contains(loc)) || local_inline.contains(loc);
                    if is_action {
                        if seen.insert(exp.clone()) {
                            defs.push((exp.clone(), sp.span, scope));
                        }
                        if file_level {
                            info.file_actions.insert(exp);
                        } else {
                            info.inline_actions.insert(exp);
                        }
                    } else if file_level {
                        info.non_action_exports.insert(exp);
                    }
                }
            }
            Statement::ExportAllDeclaration(ea) => {
                if let Some(exported) = &ea.exported {
                    let name = exported.name().to_string();
                    if ea.export_kind.is_type() {
                        info.type_exports.insert(name);
                    } else {
                        info.all_value_exports.insert(name.clone());
                        if file_level {
                            info.non_action_exports.insert(name);
                        }
                    }
                }
            }
            _ => {}
        }
    }

    (info, defs)
}
