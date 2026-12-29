use std::collections::{BTreeMap, HashMap, HashSet};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::Span;

use crate::extractors::ts_contracts::stmt_decl;
use crate::extractors::{source_type_for_path, LineIndex, TsModuleResolver};

#[derive(Debug, Clone, Default)]
pub(super) struct ActionModuleInfo {
    pub(super) file_level: bool,
    pub(super) inline_actions: HashSet<String>,
    pub(super) type_exports: HashSet<String>,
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
    let mut type_exports = HashSet::new();
    let mut inline_actions = HashSet::new();
    let mut defs = Vec::new();
    let mut seen = HashSet::new();

    for stmt in &program.body {
        if let Some((decl, is_exp)) = stmt_decl(stmt) {
            match decl {
                Declaration::FunctionDeclaration(f) => {
                    if let Some(id) = &f.id {
                        let inline = fn_body_has_use_server(&f.body);
                        if inline {
                            local_inline.insert(id.name.to_string());
                        }
                        if is_exp && (file_level || inline) && seen.insert(id.name.to_string()) {
                            inline_actions.insert(id.name.to_string());
                            defs.push((id.name.to_string(), f.span, scope));
                        }
                    }
                }
                Declaration::VariableDeclaration(vd) => {
                    for d in &vd.declarations {
                        let Some(id) = d.id.get_identifier_name() else {
                            continue;
                        };
                        let inline = d.init.as_ref().is_some_and(expr_has_inline_use_server);
                        if inline {
                            local_inline.insert(id.to_string());
                        }
                        if is_exp && (file_level || inline) && seen.insert(id.to_string()) {
                            inline_actions.insert(id.to_string());
                            defs.push((id.to_string(), d.span, scope));
                        }
                    }
                }
                Declaration::TSInterfaceDeclaration(d) if is_exp => {
                    type_exports.insert(d.id.name.to_string());
                }
                Declaration::TSTypeAliasDeclaration(d) if is_exp => {
                    type_exports.insert(d.id.name.to_string());
                }
                Declaration::TSEnumDeclaration(e) if is_exp => {
                    type_exports.insert(e.id.name.to_string());
                }
                _ => {}
            }
        }
        match stmt {
            Statement::ExportDefaultDeclaration(ed) => {
                let inline = match &ed.declaration {
                    ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                        fn_body_has_use_server(&f.body)
                    }
                    _ => ed
                        .declaration
                        .as_expression()
                        .is_some_and(expr_has_inline_use_server),
                };
                if (file_level || inline) && seen.insert("default".to_string()) {
                    inline_actions.insert("default".to_string());
                    defs.push(("default".into(), ed.span, scope));
                }
            }
            Statement::ExportNamedDeclaration(en) => {
                for sp in &en.specifiers {
                    let exp = sp.exported.name().to_string();
                    if en.export_kind.is_type() || sp.export_kind.is_type() {
                        type_exports.insert(exp);
                        continue;
                    }
                    let loc = sp.local.name().as_str();
                    if (file_level || local_inline.contains(loc)) && seen.insert(exp.clone()) {
                        inline_actions.insert(exp.clone());
                        defs.push((exp, sp.span, scope));
                    }
                }
            }
            _ => {}
        }
    }

    let info = ActionModuleInfo {
        file_level,
        inline_actions: if file_level {
            HashSet::new()
        } else {
            inline_actions
        },
        type_exports,
    };
    (info, defs)
}

pub(super) struct ActionRefWalker<'a, F>
where
    F: Fn(&str) -> ActionModuleInfo,
{
    pub(super) resolver: &'a TsModuleResolver,
    pub(super) inspect: F,
    pub(super) lines: &'a LineIndex,
    pub(super) named: &'a HashMap<String, (String, String, bool, usize)>,
    pub(super) ns: &'a HashMap<String, (String, ActionModuleInfo)>,
    pub(super) hits: &'a mut BTreeMap<(String, String, bool), usize>,
}

impl<'a, F> ActionRefWalker<'a, F>
where
    F: Fn(&str) -> ActionModuleInfo,
{
    pub(super) fn walk_stmts(&mut self, stmts: &[Statement<'_>]) {
        for s in stmts {
            self.walk_stmt(s);
        }
    }

    fn walk_stmt(&mut self, stmt: &Statement<'_>) {
        match stmt {
            Statement::BlockStatement(b) => self.walk_stmts(&b.body),
            Statement::ExpressionStatement(es) => self.walk_expr(&es.expression),
            Statement::ReturnStatement(r) => {
                if let Some(a) = &r.argument {
                    self.walk_expr(a);
                }
            }
            Statement::ThrowStatement(t) => self.walk_expr(&t.argument),
            Statement::LabeledStatement(l) => self.walk_stmt(&l.body),
            Statement::IfStatement(i) => {
                self.walk_expr(&i.test);
                self.walk_stmt(&i.consequent);
                if let Some(a) = &i.alternate {
                    self.walk_stmt(a);
                }
            }
            Statement::TryStatement(t) => {
                self.walk_stmts(&t.block.body);
                if let Some(h) = &t.handler {
                    self.walk_stmts(&h.body.body);
                }
                if let Some(f) = &t.finalizer {
                    self.walk_stmts(&f.body);
                }
            }
            Statement::ForStatement(f) => {
                if let Some(init) = &f.init {
                    if let ForStatementInit::VariableDeclaration(vd) = init {
                        for d in &vd.declarations {
                            if let Some(e) = &d.init {
                                self.walk_expr(e);
                            }
                        }
                    } else if let Some(e) = init.as_expression() {
                        self.walk_expr(e);
                    }
                }
                for e in [&f.test, &f.update].into_iter().flatten() {
                    self.walk_expr(e);
                }
                self.walk_stmt(&f.body);
            }
            Statement::ForOfStatement(f) => {
                self.walk_expr(&f.right);
                self.walk_stmt(&f.body);
            }
            Statement::ForInStatement(f) => {
                self.walk_expr(&f.right);
                self.walk_stmt(&f.body);
            }
            Statement::WhileStatement(w) => {
                self.walk_expr(&w.test);
                self.walk_stmt(&w.body);
            }
            Statement::DoWhileStatement(d) => {
                self.walk_stmt(&d.body);
                self.walk_expr(&d.test);
            }
            Statement::SwitchStatement(sw) => {
                self.walk_expr(&sw.discriminant);
                for c in &sw.cases {
                    if let Some(t) = &c.test {
                        self.walk_expr(t);
                    }
                    self.walk_stmts(&c.consequent);
                }
            }
            Statement::ExportDefaultDeclaration(ed) => match &ed.declaration {
                ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                    if let Some(b) = &f.body {
                        self.walk_stmts(&b.statements);
                    }
                }
                ExportDefaultDeclarationKind::ClassDeclaration(c) => self.walk_class(c),
                _ => {
                    if let Some(e) = ed.declaration.as_expression() {
                        self.walk_expr(e);
                    }
                }
            },
            _ => {
                if let Some((decl, _)) = stmt_decl(stmt) {
                    match decl {
                        Declaration::FunctionDeclaration(f) => {
                            if let Some(b) = &f.body {
                                self.walk_stmts(&b.statements);
                            }
                        }
                        Declaration::ClassDeclaration(c) => self.walk_class(c),
                        Declaration::VariableDeclaration(vd) => {
                            for d in &vd.declarations {
                                if let Some(init) = &d.init {
                                    self.walk_expr(init);
                                }
                            }
                        }
                        _ => {}
                    }
                }
            }
        }
    }

    fn walk_class(&mut self, cls: &Class<'_>) {
        for el in &cls.body.body {
            match el {
                ClassElement::MethodDefinition(m) => {
                    if let Some(b) = &m.value.body {
                        self.walk_stmts(&b.statements);
                    }
                }
                ClassElement::PropertyDefinition(p) => {
                    if let Some(v) = &p.value {
                        self.walk_expr(v);
                    }
                }
                ClassElement::StaticBlock(sb) => self.walk_stmts(&sb.body),
                _ => {}
            }
        }
    }

    fn walk_expr(&mut self, expr: &Expression<'_>) {
        match expr.get_inner_expression() {
            Expression::Identifier(id) => {
                if let Some((trel, orig, fl, _)) = self.named.get(id.name.as_str()) {
                    let line = self.lines.span_lines(id.span).0;
                    self.hits
                        .entry((trel.clone(), orig.clone(), *fl))
                        .or_insert(line);
                }
            }
            Expression::StaticMemberExpression(sm) => {
                if let Some(id) = sm.object.get_identifier_reference() {
                    if let Some((trel, info)) = self.ns.get(id.name.as_str()) {
                        let (rt, rs) = self.resolver.unwind_export(trel, sm.property.name.as_str());
                        let eff = if rt == *trel {
                            info.clone()
                        } else {
                            (self.inspect)(&rt)
                        };
                        if (eff.file_level && !eff.type_exports.contains(&rs))
                            || eff.inline_actions.contains(&rs)
                        {
                            let line = self.lines.span_lines(sm.span).0;
                            self.hits.entry((rt, rs, eff.file_level)).or_insert(line);
                            return;
                        }
                    }
                }
                self.walk_expr(&sm.object);
            }
            Expression::CallExpression(c) => {
                self.walk_expr(&c.callee);
                for a in &c.arguments {
                    if let Some(e) = a.as_expression() {
                        self.walk_expr(e);
                    }
                }
            }
            Expression::ChainExpression(ch) => match &ch.expression {
                ChainElement::CallExpression(c) => {
                    self.walk_expr(&c.callee);
                    for a in &c.arguments {
                        if let Some(e) = a.as_expression() {
                            self.walk_expr(e);
                        }
                    }
                }
                ChainElement::StaticMemberExpression(sm) => self.walk_expr(&sm.object),
                _ => {}
            },
            Expression::AwaitExpression(a) => self.walk_expr(&a.argument),
            Expression::UnaryExpression(u) => self.walk_expr(&u.argument),
            Expression::SequenceExpression(s) => {
                s.expressions.iter().for_each(|e| self.walk_expr(e));
            }
            Expression::TemplateLiteral(t) => {
                t.expressions.iter().for_each(|e| self.walk_expr(e));
            }
            Expression::ConditionalExpression(c) => {
                self.walk_expr(&c.test);
                self.walk_expr(&c.consequent);
                self.walk_expr(&c.alternate);
            }
            Expression::LogicalExpression(l) => {
                self.walk_expr(&l.left);
                self.walk_expr(&l.right);
            }
            Expression::BinaryExpression(b) => {
                self.walk_expr(&b.left);
                self.walk_expr(&b.right);
            }
            Expression::ArrowFunctionExpression(af) => match &af.body {
                ArrowFunctionBody::FunctionBody(fb) => self.walk_stmts(&fb.statements),
                _ => {
                    if let Some(e) = af.body.as_expression() {
                        self.walk_expr(e);
                    }
                }
            },
            Expression::FunctionExpression(f) => {
                if let Some(b) = &f.body {
                    self.walk_stmts(&b.statements);
                }
            }
            Expression::ClassExpression(c) => self.walk_class(c),
            Expression::ObjectExpression(o) => {
                for p in &o.properties {
                    match p {
                        ObjectPropertyKind::ObjectProperty(op) => self.walk_expr(&op.value),
                        ObjectPropertyKind::MethodProperty(m) => {
                            if let Some(b) = &m.value.body {
                                self.walk_stmts(&b.statements);
                            }
                        }
                        ObjectPropertyKind::SpreadProperty(s) => self.walk_expr(&s.argument),
                    }
                }
            }
            Expression::ArrayExpression(arr) => {
                for el in &arr.elements {
                    if let Some(e) = el.as_expression() {
                        self.walk_expr(e);
                    }
                }
            }
            Expression::JSXElement(el) => self.walk_jsx_el(el),
            Expression::JSXFragment(fr) => self.walk_jsx_children(&fr.children),
            _ => {}
        }
    }

    fn walk_jsx_el(&mut self, el: &JSXElement<'_>) {
        for attr in &el.opening_element.attributes {
            if let JSXAttributeItem::Attribute(a) = attr {
                match &a.value {
                    Some(JSXAttributeValue::ExpressionContainer(ec)) => {
                        if let Some(e) = ec.expression.as_expression() {
                            self.walk_expr(e);
                        }
                    }
                    Some(JSXAttributeValue::Element(ce)) => self.walk_jsx_el(ce),
                    Some(JSXAttributeValue::Fragment(fr)) => self.walk_jsx_children(&fr.children),
                    _ => {}
                }
            }
        }
        self.walk_jsx_children(&el.children);
    }

    fn walk_jsx_children(&mut self, children: &[JSXChild<'_>]) {
        for ch in children {
            match ch {
                JSXChild::Element(el) => self.walk_jsx_el(el),
                JSXChild::Fragment(fr) => self.walk_jsx_children(&fr.children),
                JSXChild::ExpressionContainer(ec) => {
                    if let Some(e) = ec.expression.as_expression() {
                        self.walk_expr(e);
                    }
                }
                JSXChild::Spread(s) => self.walk_expr(&s.expression),
                JSXChild::Text(_) => {}
            }
        }
    }
}
