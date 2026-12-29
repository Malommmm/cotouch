use std::collections::{BTreeMap, HashMap, HashSet};

use oxc_ast::ast::*;

use super::actions::ActionModuleInfo;
use crate::extractors::ts_contracts::stmt_decl;
use crate::extractors::{LineIndex, TsModuleResolver};

pub(super) struct NamedActionTarget {
    pub(super) target_rel: String,
    pub(super) orig_sym: String,
    pub(super) file_level: bool,
    pub(super) has_inline_actions: bool,
    pub(super) is_missing_in_mixed: bool,
}

pub(super) struct ActionRefWalker<'a, F>
where
    F: Fn(&str) -> ActionModuleInfo,
{
    pub(super) resolver: &'a TsModuleResolver,
    pub(super) inspect: F,
    pub(super) repo_alias_qualify: &'a dyn Fn(&str) -> String,
    pub(super) known_actions: &'a HashSet<String>,
    pub(super) lines: &'a LineIndex,
    pub(super) named: &'a HashMap<String, NamedActionTarget>,
    pub(super) ns: &'a HashMap<String, (String, ActionModuleInfo)>,
    pub(super) hits: &'a mut BTreeMap<(String, String, bool), usize>,
    pub(super) in_form_action: bool,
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

    fn walk_args(&mut self, args: &[Argument<'_>]) {
        for a in args {
            match a {
                Argument::SpreadElement(s) => self.walk_expr(&s.argument),
                _ => {
                    if let Some(e) = a.as_expression() {
                        self.walk_expr(e);
                    }
                }
            }
        }
    }

    fn visit_static_member(&mut self, sm: &StaticMemberExpression<'_>) {
        if let Some(id) = sm.object.get_identifier_reference() {
            if let Some((trel, info)) = self.ns.get(id.name.as_str()) {
                let mem = sm.property.name.as_str();
                if let Some((rt, rs, fl)) = super::resolve_action_target(
                    self.resolver,
                    &self.inspect,
                    self.repo_alias_qualify,
                    self.known_actions,
                    trel,
                    mem,
                    self.in_form_action,
                ) {
                    let line = self.lines.span_lines(sm.span).0;
                    self.hits.entry((rt, rs, fl)).or_insert(line);
                    return;
                }
                let _ = info;
            }
        }
        self.walk_expr(&sm.object);
    }

    fn walk_call_expr(&mut self, c: &CallExpression<'_>) {
        let is_bind = matches!(
            c.callee.get_inner_expression(),
            Expression::StaticMemberExpression(sm) if sm.property.name == "bind"
        );
        if is_bind && self.in_form_action {
            self.walk_expr(&c.callee);
            let prev = self.in_form_action;
            self.in_form_action = false;
            self.walk_args(&c.arguments);
            self.in_form_action = prev;
        } else {
            let prev = self.in_form_action;
            self.in_form_action = false;
            self.walk_expr(&c.callee);
            self.walk_args(&c.arguments);
            self.in_form_action = prev;
        }
    }

    fn walk_expr(&mut self, expr: &Expression<'_>) {
        match expr.get_inner_expression() {
            Expression::Identifier(id) => {
                if let Some(t) = self.named.get(id.name.as_str()) {
                    if !t.is_missing_in_mixed || (self.has_form_action_hint(t)) {
                        let line = self.lines.span_lines(id.span).0;
                        self.hits
                            .entry((t.target_rel.clone(), t.orig_sym.clone(), t.file_level))
                            .or_insert(line);
                    }
                }
            }
            Expression::StaticMemberExpression(sm) => self.visit_static_member(sm),
            Expression::ComputedMemberExpression(cm) => {
                let prev = self.in_form_action;
                self.in_form_action = false;
                self.walk_expr(&cm.object);
                self.walk_expr(&cm.expression);
                self.in_form_action = prev;
            }
            Expression::CallExpression(c) => self.walk_call_expr(c),
            Expression::NewExpression(n) => {
                let prev = self.in_form_action;
                self.in_form_action = false;
                self.walk_expr(&n.callee);
                self.walk_args(&n.arguments);
                self.in_form_action = prev;
            }
            Expression::AssignmentExpression(a) => {
                let prev = self.in_form_action;
                self.in_form_action = false;
                if let Some(MemberExpression::StaticMemberExpression(sm)) = a
                    .left
                    .as_simple_assignment_target()
                    .and_then(|s| s.as_member_expression())
                {
                    self.visit_static_member(sm);
                } else if let Some(MemberExpression::ComputedMemberExpression(cm)) = a
                    .left
                    .as_simple_assignment_target()
                    .and_then(|s| s.as_member_expression())
                {
                    self.walk_expr(&cm.object);
                    self.walk_expr(&cm.expression);
                }
                self.walk_expr(&a.right);
                self.in_form_action = prev;
            }
            Expression::ChainExpression(ch) => match &ch.expression {
                ChainElement::CallExpression(c) => self.walk_call_expr(c),
                ChainElement::StaticMemberExpression(sm) => self.visit_static_member(sm),
                ChainElement::ComputedMemberExpression(cm) => {
                    self.walk_expr(&cm.object);
                    self.walk_expr(&cm.expression);
                }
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
                    match el {
                        ArrayExpressionElement::SpreadElement(s) => self.walk_expr(&s.argument),
                        _ => {
                            if let Some(e) = el.as_expression() {
                                self.walk_expr(e);
                            }
                        }
                    }
                }
            }
            Expression::JSXElement(el) => self.walk_jsx_el(el),
            Expression::JSXFragment(fr) => self.walk_jsx_children(&fr.children),
            _ => {}
        }
    }

    fn has_form_action_hint(&self, t: &NamedActionTarget) -> bool {
        self.in_form_action && t.has_inline_actions
    }

    fn walk_jsx_el(&mut self, el: &JSXElement<'_>) {
        for attr in &el.opening_element.attributes {
            match attr {
                JSXAttributeItem::Attribute(a) => {
                    let is_action = matches!(
                        &a.name,
                        JSXAttributeName::Identifier(id)
                            if matches!(id.name.as_str(), "action" | "formAction")
                    );
                    let prev = self.in_form_action;
                    if is_action {
                        self.in_form_action = true;
                    }
                    match &a.value {
                        Some(JSXAttributeValue::ExpressionContainer(ec)) => {
                            if let Some(e) = ec.expression.as_expression() {
                                self.walk_expr(e);
                            }
                        }
                        Some(JSXAttributeValue::Element(ce)) => self.walk_jsx_el(ce),
                        Some(JSXAttributeValue::Fragment(fr)) => {
                            self.walk_jsx_children(&fr.children);
                        }
                        _ => {}
                    }
                    self.in_form_action = prev;
                }
                JSXAttributeItem::SpreadAttribute(s) => self.walk_expr(&s.argument),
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
