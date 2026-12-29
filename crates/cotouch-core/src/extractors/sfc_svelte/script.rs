use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::{GetSpan, SourceType};

use crate::extractors::sfc_vue::{
    collect_param_locals, is_lifecycle_hook, js_span_hash, sk, PageBuilder,
};
use crate::extractors::ts_contracts::{key_str, stmt_decl};
use crate::extractors::LineIndex;
use crate::schema::RegionKind;

fn callee_rune_name(call: &CallExpression<'_>) -> Option<(&'static str, &'static str)> {
    match call.callee.get_inner_expression() {
        Expression::Identifier(id) => match id.name.as_str() {
            "$props" => Some(("$props", "")),
            "$state" => Some(("$state", "")),
            "$derived" => Some(("$derived", "")),
            "$effect" => Some(("$effect", "")),
            _ => None,
        },
        Expression::StaticMemberExpression(sm) => {
            let obj = sm.object.get_identifier_reference()?.name.as_str();
            let prop = sm.property.name.as_str();
            match (obj, prop) {
                ("$state", "raw") => Some(("$state", ".raw")),
                ("$state", "frozen") => Some(("$state", ".frozen")),
                ("$derived", "by") => Some(("$derived", ".by")),
                ("$effect", "pre") => Some(("$effect", ".pre")),
                ("$effect", "root") => Some(("$effect", ".root")),
                _ => None,
            }
        }
        _ => None,
    }
}

fn is_svelte_lifecycle(name: &str) -> bool {
    is_lifecycle_hook(name)
        || matches!(
            name,
            "onMount" | "onDestroy" | "beforeUpdate" | "afterUpdate"
        )
}

fn simple_assign_ident<'a>(target: &'a AssignmentTarget<'a>) -> Option<&'a str> {
    match target.as_simple_assignment_target()? {
        SimpleAssignmentTarget::AssignmentTargetIdentifier(i) => Some(i.name.as_str()),
        _ => None,
    }
}

pub(super) fn extract_svelte_script(bld: &mut PageBuilder, src: &str, line_off: usize) {
    let alloc = Allocator::default();
    let ret = Parser::new(&alloc, src, SourceType::ts()).parse();
    let lines = LineIndex::new(src, line_off);

    // Pass 1: prescan Svelte 4 (`export let`, `$:`) and Svelte 5 Runes (`$state`, `$derived`).
    for stmt in &ret.program.body {
        if let Statement::LabeledStatement(ls) = stmt {
            if ls.label.name == "$" {
                if let Statement::ExpressionStatement(es) = &ls.body {
                    if let Expression::AssignmentExpression(a) =
                        es.expression.get_inner_expression()
                    {
                        if let Some(name) = simple_assign_ident(&a.left) {
                            bld.scalar_refs.insert(name.to_string());
                        }
                    }
                }
            }
            continue;
        }
        let Some((Declaration::VariableDeclaration(vd), is_exp)) = stmt_decl(stmt) else {
            continue;
        };
        for decl in &vd.declarations {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else {
                continue;
            };
            let init = decl.init.as_ref().map(Expression::get_inner_expression);
            if is_exp && vd.kind == VariableDeclarationKind::Let {
                if matches!(init, Some(Expression::ObjectExpression(_))) {
                    bld.reactive_objs.insert(vn);
                } else {
                    bld.scalar_refs.insert(vn);
                }
                continue;
            }
            let Some(Expression::CallExpression(c)) = init else {
                continue;
            };
            match callee_rune_name(c) {
                Some(("$state", _)) => {
                    let is_obj = matches!(
                        c.arguments
                            .first()
                            .and_then(Argument::as_expression)
                            .map(Expression::get_inner_expression),
                        Some(Expression::ObjectExpression(_))
                    );
                    if is_obj {
                        bld.reactive_objs.insert(vn);
                    } else {
                        bld.scalar_refs.insert(vn);
                    }
                }
                Some(("$derived", _)) => {
                    bld.scalar_refs.insert(vn);
                }
                _ => {}
            }
        }
    }

    // Pass 2: emit skeleton entries and PageRegionRow drafts.
    for stmt in &ret.program.body {
        if let Statement::LabeledStatement(ls) = stmt {
            if ls.label.name == "$" {
                let sp = lines.span_lines(ls.span);
                if let Statement::ExpressionStatement(es) = &ls.body {
                    if let Expression::AssignmentExpression(a) =
                        es.expression.get_inner_expression()
                    {
                        if let Some(name) = simple_assign_ident(&a.left) {
                            let vn = name.to_string();
                            bld.skel.lifecycle.push(sk(format!("$:{vn}"), sp, None));
                            bld.emit_ast_region(
                                "computed",
                                &vn.clone(),
                                RegionKind::ComputedWatch,
                                &format!("$: {vn}"),
                                sp,
                                js_span_hash("Computed", src, ls.span),
                                |vis| {
                                    vis.d.writes.insert(vn);
                                    vis.visit_expr(&a.right, false);
                                },
                            );
                            continue;
                        }
                    }
                }
                bld.skel.lifecycle.push(sk("$:", sp, None));
                bld.emit_ast_region(
                    "watch",
                    &format!("reactive-L{}", sp.0),
                    RegionKind::ComputedWatch,
                    "$:",
                    sp,
                    js_span_hash("Watch", src, ls.span),
                    |vis| vis.visit_stmt(&ls.body),
                );
                continue;
            }
        }
        if let Statement::ExpressionStatement(es) = stmt {
            if let Expression::CallExpression(c) = es.expression.get_inner_expression() {
                let sp = lines.span_lines(c.span);
                if let Some(("$effect", suf)) = callee_rune_name(c) {
                    let lbl = format!("$effect{suf}");
                    bld.skel.lifecycle.push(sk(lbl.clone(), sp, None));
                    bld.emit_ast_region(
                        "watch",
                        &format!("effect-L{}", sp.0),
                        RegionKind::ComputedWatch,
                        &lbl,
                        sp,
                        js_span_hash("Watch", src, stmt.span()),
                        |vis| vis.visit_call(c),
                    );
                    continue;
                }
                if let Some(cn) = c.callee.get_identifier_reference().map(|i| i.name.as_str()) {
                    if is_svelte_lifecycle(cn) {
                        bld.skel.lifecycle.push(sk(cn, sp, None));
                        bld.emit_ast_region(
                            "watch",
                            &format!("{cn}-L{}", sp.0),
                            RegionKind::ComputedWatch,
                            cn,
                            sp,
                            js_span_hash("Watch", src, stmt.span()),
                            |vis| vis.visit_call(c),
                        );
                    }
                }
                continue;
            }
        }
        match stmt_decl(stmt) {
            Some((Declaration::FunctionDeclaration(f), _)) => {
                if let Some(id) = &f.id {
                    let (name, sp, params) = (
                        id.name.as_str(),
                        lines.span_lines(f.span),
                        collect_param_locals(&f.params),
                    );
                    bld.skel.handlers.push(sk(name, sp, None));
                    bld.emit_ast_region(
                        "handler",
                        name,
                        RegionKind::HandlerFn,
                        name,
                        sp,
                        js_span_hash("Fn", src, f.span),
                        |vis| {
                            vis.locals.extend(params);
                            for s in f.body.iter().flat_map(|b| b.statements.iter()) {
                                vis.visit_stmt(s);
                            }
                        },
                    );
                }
            }
            Some((Declaration::VariableDeclaration(vd), is_exp)) => {
                let is_export_let = is_exp && vd.kind == VariableDeclarationKind::Let;
                for decl in &vd.declarations {
                    process_svelte_var_decl(bld, decl, is_export_let, src, &lines);
                }
            }
            _ => {}
        }
    }
}

fn process_svelte_var_decl(
    bld: &mut PageBuilder,
    decl: &VariableDeclarator<'_>,
    is_export_let: bool,
    src: &str,
    lines: &LineIndex,
) {
    let sp = lines.span_lines(decl.span);
    let init = decl.init.as_ref().map(Expression::get_inner_expression);
    if is_export_let {
        if let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) {
            bld.skel
                .contracts_di
                .push(sk(format!("props({vn})"), sp, None));
            bld.skel
                .state_summary
                .push(sk(format!("{vn}:prop"), sp, None));
            let vn_slug = vn.clone();
            bld.emit_ast_region(
                "state",
                &vn_slug,
                RegionKind::StateDecl,
                &vn_slug,
                sp,
                js_span_hash("State", src, decl.span),
                |vis| {
                    vis.d.writes.insert(vn);
                    if let Some(e) = init {
                        vis.visit_expr(e, false);
                    }
                },
            );
        }
        return;
    }
    let Some(init) = init else { return };
    if init.is_function() {
        if let Some(n) = decl.id.get_identifier_name().map(|s| s.to_string()) {
            bld.skel.handlers.push(sk(&n, sp, None));
            bld.emit_ast_region(
                "handler",
                &n,
                RegionKind::HandlerFn,
                &n,
                sp,
                js_span_hash("Fn", src, decl.span),
                |vis| vis.visit_expr(init, false),
            );
        }
        return;
    }
    let Expression::CallExpression(c) = init else {
        return;
    };
    let Some((rune, suf)) = callee_rune_name(c) else {
        return;
    };
    match rune {
        "$props" => {
            let lbl = match &decl.id {
                BindingPattern::ObjectPattern(op) => {
                    let ks: Vec<String> = op
                        .properties
                        .iter()
                        .filter_map(|p| key_str(&p.key))
                        .take(4)
                        .collect();
                    format!("$props({})", ks.join(", "))
                }
                _ => "$props".into(),
            };
            bld.skel.contracts_di.push(sk(lbl, sp, None));
        }
        "$derived" => {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else {
                return;
            };
            let full = format!("{rune}{suf}");
            bld.skel
                .lifecycle
                .push(sk(format!("{full}:{vn}"), sp, None));
            let vn_slug = vn.clone();
            bld.emit_ast_region(
                "computed",
                &vn_slug,
                RegionKind::ComputedWatch,
                &format!("{full} {vn_slug}"),
                sp,
                js_span_hash("Computed", src, decl.span),
                |vis| {
                    vis.d.writes.insert(vn);
                    vis.visit_call(c);
                },
            );
        }
        "$state" => {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else {
                return;
            };
            let full = format!("{rune}{suf}");
            if let Some(Expression::ObjectExpression(obj)) = c
                .arguments
                .first()
                .and_then(Argument::as_expression)
                .map(Expression::get_inner_expression)
            {
                let keys: Vec<String> = obj
                    .properties
                    .iter()
                    .filter_map(|p| p.key().and_then(key_str))
                    .collect();
                bld.skel.state_summary.push(sk(
                    format!(
                        "{vn}:{full}({} keys: {})",
                        keys.len(),
                        keys.iter().take(4).cloned().collect::<Vec<_>>().join(", ")
                    ),
                    sp,
                    None,
                ));
                for op in obj.properties.iter().filter_map(|p| match p {
                    ObjectPropertyKind::ObjectProperty(o) => Some(o),
                    _ => None,
                }) {
                    if let Some(k) = key_str(&op.key) {
                        let (psp, fk) = (lines.span_lines(op.span), format!("{vn}.{k}"));
                        let fk_slug = fk.clone();
                        bld.emit_ast_region(
                            "state",
                            &fk_slug,
                            RegionKind::StateDecl,
                            &fk_slug,
                            psp,
                            js_span_hash("State", src, op.span),
                            |vis| {
                                vis.d.writes.insert(fk);
                                vis.visit_expr(&op.value, false);
                            },
                        );
                    }
                }
            } else {
                bld.skel
                    .state_summary
                    .push(sk(format!("{vn}:{full}"), sp, None));
                let vn_slug = vn.clone();
                bld.emit_ast_region(
                    "state",
                    &vn_slug,
                    RegionKind::StateDecl,
                    &vn_slug,
                    sp,
                    js_span_hash("State", src, decl.span),
                    |vis| {
                        vis.d.writes.insert(vn);
                        vis.visit_call(c);
                    },
                );
            }
        }
        _ => {}
    }
}
