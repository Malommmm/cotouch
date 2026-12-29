use std::collections::HashSet;

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::{GetSpan, SourceType};

use super::helpers::{collect_param_locals, extract_component_fn, is_lifecycle_hook, lit_str};
use super::options_style::js_span_hash;
use super::sfc_parser::jsx_expr_to_tpl;
use super::{sk, PageBuilder};
use crate::extractors::ts_contracts::{key_str, stmt_decl};
use crate::extractors::LineIndex;
use crate::schema::RegionKind;

impl PageBuilder {
    pub(super) fn extract_script(
        &mut self,
        src: &str,
        line_off: usize,
        st: SourceType,
        is_jsx_file: bool,
    ) {
        let alloc = Allocator::default();
        let (ret, lines) = (
            Parser::new(&alloc, src, st).parse(),
            LineIndex::new(src, line_off),
        );
        self.prescan_state(&ret.program.body);
        for stmt in &ret.program.body {
            if is_jsx_file {
                if let Some((fsp, plbl, body_stmts)) = extract_component_fn(stmt) {
                    let sp = lines.span_lines(fsp);
                    if let Some(p) = plbl {
                        self.skel
                            .contracts_di
                            .push(sk(format!("props({p})"), (sp.0, sp.0), None));
                    }
                    self.prescan_state(body_stmts);
                    for inner in body_stmts {
                        self.process_comp_stmt(inner, src, &lines, true);
                    }
                    continue;
                }
            }
            if let Statement::ExportDefaultDeclaration(ed) = stmt {
                let inner = match ed
                    .declaration
                    .as_expression()
                    .map(Expression::get_inner_expression)
                {
                    Some(Expression::CallExpression(c))
                        if c.callee.is_specific_id("defineComponent") =>
                    {
                        c.arguments
                            .first()
                            .and_then(Argument::as_expression)
                            .map(Expression::get_inner_expression)
                    }
                    other => other,
                };
                if let Some(Expression::ObjectExpression(obj)) = inner {
                    self.process_options_api(obj, src, &lines);
                    continue;
                }
            }
            self.process_comp_stmt(stmt, src, &lines, is_jsx_file);
        }
    }
    pub(super) fn prescan_state(&mut self, stmts: &[Statement<'_>]) {
        for decl in stmts
            .iter()
            .filter_map(|s| match stmt_decl(s)?.0 {
                Declaration::VariableDeclaration(vd) => Some(&vd.declarations),
                _ => None,
            })
            .flatten()
        {
            let Some(Expression::CallExpression(c)) =
                decl.init.as_ref().map(Expression::get_inner_expression)
            else {
                continue;
            };
            let Some(cn) = c.callee.get_identifier_reference().map(|i| i.name.as_str()) else {
                continue;
            };
            match (&decl.id, cn) {
                (BindingPattern::BindingIdentifier(id), "reactive" | "shallowReactive") => {
                    self.reactive_objs.insert(id.name.to_string());
                }
                (
                    BindingPattern::BindingIdentifier(id),
                    "ref" | "shallowRef" | "computed" | "toRef" | "defineModel",
                ) => {
                    if matches!(
                        c.arguments
                            .first()
                            .and_then(Argument::as_expression)
                            .map(Expression::get_inner_expression),
                        Some(Expression::ObjectExpression(_))
                    ) {
                        self.reactive_objs.insert(id.name.to_string());
                    } else {
                        self.scalar_refs.insert(id.name.to_string());
                    }
                }
                (BindingPattern::ArrayPattern(ap), "useState") => {
                    if let (Some(v), Some(s)) = (
                        ap.elements
                            .first()
                            .and_then(ArrayPatternElement::as_binding_pattern)
                            .and_then(BindingPattern::get_identifier_name),
                        ap.elements
                            .get(1)
                            .and_then(ArrayPatternElement::as_binding_pattern)
                            .and_then(BindingPattern::get_identifier_name),
                    ) {
                        self.setter_map.insert(s.to_string(), v.to_string());
                    }
                }
                _ => {}
            }
        }
    }
    fn scan_stmt_jsx(&mut self, stmt: &Statement<'_>, src: &str, lines: &LineIndex) {
        match stmt {
            Statement::ReturnStatement(r) => {
                if let Some(arg) = &r.argument {
                    let mut roots = Vec::new();
                    jsx_expr_to_tpl(arg, src, lines, &mut roots);
                    for el in &roots {
                        self.visit_tpl_el(el, 1, &HashSet::new());
                    }
                }
            }
            Statement::BlockStatement(b) => {
                for s in &b.body {
                    self.scan_stmt_jsx(s, src, lines);
                }
            }
            Statement::IfStatement(i) => {
                self.scan_stmt_jsx(&i.consequent, src, lines);
                if let Some(a) = &i.alternate {
                    self.scan_stmt_jsx(a, src, lines);
                }
            }
            _ => {}
        }
    }
    pub(super) fn process_comp_stmt(
        &mut self,
        stmt: &Statement<'_>,
        src: &str,
        lines: &LineIndex,
        allow_jsx: bool,
    ) {
        if allow_jsx {
            self.scan_stmt_jsx(stmt, src, lines);
        }
        if let Statement::ExpressionStatement(es) = stmt {
            if let Expression::CallExpression(c) = es.expression.get_inner_expression() {
                let (Some(cn), sp) = (
                    c.callee.get_identifier_reference().map(|i| i.name.as_str()),
                    lines.span_lines(c.span),
                ) else {
                    return;
                };
                if matches!(cn, "provide" | "defineProps" | "defineEmits") {
                    let arg = c
                        .arguments
                        .first()
                        .and_then(Argument::as_expression)
                        .and_then(lit_str)
                        .unwrap_or_default();
                    self.skel.contracts_di.push(sk(
                        if arg.is_empty() {
                            cn.into()
                        } else {
                            format!("{cn}('{arg}')")
                        },
                        sp,
                        None,
                    ));
                } else if is_lifecycle_hook(cn)
                    || matches!(cn, "watch" | "watchEffect" | "watchPostEffect")
                {
                    self.skel.lifecycle.push(sk(cn, sp, None));
                    self.emit_ast_region(
                        "watch",
                        &format!("{cn}-L{}", sp.0),
                        RegionKind::ComputedWatch,
                        cn,
                        sp,
                        js_span_hash("Watch", src, stmt.span()),
                        |vis| vis.visit_call(c),
                    );
                }
                return;
            }
        }
        match stmt_decl(stmt).map(|(d, _)| d) {
            Some(Declaration::FunctionDeclaration(f)) => {
                if let Some(id) = &f.id {
                    let (name, sp, params) = (
                        id.name.as_str(),
                        lines.span_lines(f.span),
                        collect_param_locals(&f.params),
                    );
                    self.skel.handlers.push(sk(name, sp, None));
                    self.emit_ast_region(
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
            Some(Declaration::VariableDeclaration(vd)) => {
                for decl in &vd.declarations {
                    self.process_var_decl(decl, src, lines);
                }
            }
            _ => {}
        }
    }
    fn process_var_decl(&mut self, decl: &VariableDeclarator<'_>, src: &str, lines: &LineIndex) {
        let (Some(init), sp) = (
            decl.init.as_ref().map(Expression::get_inner_expression),
            lines.span_lines(decl.span),
        ) else {
            return;
        };
        if init.is_function() {
            if let Some(n) = decl.id.get_identifier_name().map(|s| s.to_string()) {
                self.skel.handlers.push(sk(&n, sp, None));
                self.emit_ast_region(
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
        let Some(cn) = c.callee.get_identifier_reference().map(|i| i.name.as_str()) else {
            return;
        };
        if matches!(
            cn,
            "defineProps" | "withDefaults" | "defineEmits" | "inject" | "useContext"
        ) {
            let vn = decl.id.get_identifier_name().map_or(cn, |s| s.as_str());
            self.skel.contracts_di.push(sk(
                c.arguments
                    .first()
                    .and_then(Argument::as_expression)
                    .and_then(lit_str)
                    .map_or_else(|| format!("{cn}:{vn}"), |a| format!("{cn}('{a}')")),
                sp,
                None,
            ));
        } else if matches!(cn, "computed" | "useMemo" | "useCallback") {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else {
                return;
            };
            if cn == "useCallback" {
                self.skel.handlers.push(sk(&vn, sp, None));
                self.emit_ast_region(
                    "handler",
                    &vn,
                    RegionKind::HandlerFn,
                    &vn,
                    sp,
                    js_span_hash("Fn", src, decl.span),
                    |vis| vis.visit_call(c),
                );
            } else {
                self.skel.lifecycle.push(sk(format!("{cn}:{vn}"), sp, None));
                self.emit_ast_region(
                    "computed",
                    &vn,
                    RegionKind::ComputedWatch,
                    &format!("{cn} {vn}"),
                    sp,
                    js_span_hash("Computed", src, decl.span),
                    |vis| {
                        vis.d.writes.insert(vn.clone());
                        vis.visit_call(c);
                    },
                );
            }
        } else if matches!(
            cn,
            "reactive" | "shallowReactive" | "ref" | "shallowRef" | "toRef" | "defineModel"
        ) {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else {
                return;
            };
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
                self.skel.state_summary.push(sk(
                    format!(
                        "{vn}:{cn}({} keys: {})",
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
                        self.emit_ast_region(
                            "state",
                            &fk,
                            RegionKind::StateDecl,
                            &fk,
                            psp,
                            js_span_hash("State", src, op.span),
                            |vis| {
                                vis.d.writes.insert(fk.clone());
                                vis.visit_expr(&op.value, false);
                            },
                        );
                    }
                }
            } else {
                self.skel
                    .state_summary
                    .push(sk(format!("{vn}:{cn}"), sp, None));
                self.emit_ast_region(
                    "state",
                    &vn,
                    RegionKind::StateDecl,
                    &vn,
                    sp,
                    js_span_hash("State", src, decl.span),
                    |vis| {
                        vis.d.writes.insert(vn.clone());
                        vis.visit_call(c);
                    },
                );
            }
        } else if matches!(cn, "useState" | "useReducer") {
            if let BindingPattern::ArrayPattern(ap) = &decl.id {
                if let Some(vn) = ap
                    .elements
                    .first()
                    .and_then(ArrayPatternElement::as_binding_pattern)
                    .and_then(BindingPattern::get_identifier_name)
                    .map(|s| s.to_string())
                {
                    self.skel
                        .state_summary
                        .push(sk(format!("{vn}:{cn}"), sp, None));
                    self.emit_ast_region(
                        "state",
                        &vn,
                        RegionKind::StateDecl,
                        &vn,
                        sp,
                        js_span_hash("State", src, decl.span),
                        |vis| {
                            vis.d.writes.insert(vn.clone());
                            vis.visit_call(c);
                        },
                    );
                }
            }
        } else if matches!(
            cn,
            "useModalInner" | "useDrawerInner" | "useModal" | "useDrawer" | "useForm" | "useTable"
        ) {
            if let BindingPattern::ArrayPattern(ap) = &decl.id {
                if let Some(vn) = ap
                    .elements
                    .first()
                    .and_then(ArrayPatternElement::as_binding_pattern)
                    .and_then(BindingPattern::get_identifier_name)
                    .map(|s| s.to_string())
                {
                    self.skel.handlers.push(sk(&vn, sp, None));
                    self.emit_ast_region(
                        "handler",
                        &vn,
                        RegionKind::HandlerFn,
                        &vn,
                        sp,
                        js_span_hash("Fn", src, decl.span),
                        |vis| vis.visit_call(c),
                    );
                }
            }
        }
    }
}
