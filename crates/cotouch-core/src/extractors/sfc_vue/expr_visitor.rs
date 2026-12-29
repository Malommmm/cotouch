use std::collections::HashSet;

use oxc_ast::ast::*;

use super::helpers::{collect_param_locals, collect_pat_locals, is_builtin_ident};
use super::{PageBuilder, RegionDraft};
use crate::extractors::ts_contracts::{key_str, stmt_decl};

pub(crate) struct ExprVisitor<'a> {
    pub(crate) bld: &'a PageBuilder,
    pub(crate) locals: HashSet<String>,
    pub(crate) d: &'a mut RegionDraft,
}
impl<'a> ExprVisitor<'a> {
    fn normalize_segs(&self, mut segs: Vec<&str>) -> Option<String> {
        if segs.is_empty() || is_builtin_ident(segs[0]) || self.locals.contains(segs[0]) {
            return None;
        }
        if self.bld.scalar_refs.contains(segs[0]) {
            return Some(segs[0].into());
        }
        if segs.get(1) == Some(&"value") {
            segs.remove(1);
        }
        if self.bld.reactive_objs.contains(segs[0]) {
            return (segs.len() >= 2).then(|| format!("{}.{}", segs[0], segs[1]));
        }
        Some(if segs.len() >= 2 && segs[1] != "length" {
            format!("{}.{}", segs[0], segs[1])
        } else {
            segs[0].into()
        })
    }
    fn expr_segs<'b>(mut cur: &'b Expression<'b>) -> Option<Vec<&'b str>> {
        let mut segs = Vec::new();
        loop {
            match cur.get_inner_expression() {
                Expression::StaticMemberExpression(sm) => {
                    segs.push(sm.property.name.as_str());
                    cur = &sm.object;
                }
                Expression::Identifier(id) => {
                    segs.push(id.name.as_str());
                    break;
                }
                Expression::ThisExpression(_) => break,
                _ => return None,
            }
        }
        segs.reverse();
        Some(segs)
    }
    pub(super) fn var_path(&self, expr: &Expression<'_>) -> Option<String> {
        self.normalize_segs(Self::expr_segs(expr)?)
    }
    fn assign_target_path(&self, target: &AssignmentTarget<'_>) -> Option<String> {
        let s = target.as_simple_assignment_target()?;
        if let SimpleAssignmentTarget::AssignmentTargetIdentifier(id) = s {
            return self.normalize_segs(vec![id.name.as_str()]);
        }
        let MemberExpression::StaticMemberExpression(sm) = s.as_member_expression()? else {
            return None;
        };
        let mut segs = Self::expr_segs(&sm.object)?;
        segs.push(sm.property.name.as_str());
        self.normalize_segs(segs)
    }
    pub(crate) fn visit_stmt(&mut self, stmt: &Statement<'_>) {
        match stmt {
            Statement::BlockStatement(b) => {
                for s in &b.body {
                    self.visit_stmt(s);
                }
            }
            Statement::ExpressionStatement(es) => self.visit_expr(&es.expression, false),
            Statement::ReturnStatement(r) => {
                if let Some(a) = &r.argument {
                    self.visit_expr(a, false);
                }
            }
            Statement::WhileStatement(w) => {
                self.visit_expr(&w.test, false);
                self.visit_stmt(&w.body);
            }
            Statement::IfStatement(i) => {
                self.visit_expr(&i.test, false);
                self.visit_stmt(&i.consequent);
                if let Some(a) = &i.alternate {
                    self.visit_stmt(a);
                }
            }
            Statement::ForStatement(f) => {
                if let Some(ForStatementInit::VariableDeclaration(vd)) = &f.init {
                    self.visit_vdecl(vd);
                } else if let Some(e) = f.init.as_ref().and_then(ForStatementInit::as_expression) {
                    self.visit_expr(e, false);
                }
                for e in [&f.test, &f.update].into_iter().flatten() {
                    self.visit_expr(e, false);
                }
                self.visit_stmt(&f.body);
            }
            Statement::ForOfStatement(f) => {
                self.visit_expr(&f.right, false);
                self.visit_stmt(&f.body);
            }
            Statement::ForInStatement(f) => {
                self.visit_expr(&f.right, false);
                self.visit_stmt(&f.body);
            }
            Statement::TryStatement(t) => {
                for s in &t.block.body {
                    self.visit_stmt(s);
                }
                if let Some(h) = &t.handler {
                    for s in &h.body.body {
                        self.visit_stmt(s);
                    }
                }
                if let Some(f) = &t.finalizer {
                    for s in &f.body {
                        self.visit_stmt(s);
                    }
                }
            }
            Statement::SwitchStatement(sw) => {
                self.visit_expr(&sw.discriminant, false);
                for c in &sw.cases {
                    if let Some(t) = &c.test {
                        self.visit_expr(t, false);
                    }
                    for s in &c.consequent {
                        self.visit_stmt(s);
                    }
                }
            }
            _ => {
                if let Some((Declaration::VariableDeclaration(vd), _)) = stmt_decl(stmt) {
                    self.visit_vdecl(vd);
                }
            }
        }
    }
    fn visit_vdecl(&mut self, vd: &VariableDeclaration<'_>) {
        for d in &vd.declarations {
            if let Some(init) = &d.init {
                self.visit_expr(init, false);
            }
            collect_pat_locals(&d.id, &mut self.locals);
        }
    }
    pub(crate) fn visit_expr(&mut self, expr: &Expression<'_>, is_write: bool) {
        match expr.get_inner_expression() {
            Expression::Identifier(_) | Expression::StaticMemberExpression(_) => {
                if let Some(p) = self.var_path(expr) {
                    if is_write {
                        self.d.writes.insert(p);
                    } else {
                        self.d.reads.insert(p);
                    }
                }
            }
            Expression::ComputedMemberExpression(cm) => {
                self.visit_expr(&cm.object, is_write);
                self.visit_expr(&cm.expression, false);
            }
            Expression::AssignmentExpression(a) => {
                if let Some(p) = self.assign_target_path(&a.left) {
                    self.d.writes.insert(p.clone());
                    if a.operator.as_str() != "=" {
                        self.d.reads.insert(p);
                    }
                }
                self.visit_expr(&a.right, false);
            }
            Expression::UpdateExpression(u) => {
                if let Some(MemberExpression::StaticMemberExpression(sm)) =
                    u.argument.as_member_expression()
                {
                    if let Some(mut s) = Self::expr_segs(&sm.object) {
                        s.push(sm.property.name.as_str());
                        if let Some(p) = self.normalize_segs(s) {
                            self.d.reads.insert(p.clone());
                            self.d.writes.insert(p);
                        }
                    }
                }
            }
            Expression::CallExpression(c) => self.visit_call(c),
            Expression::AwaitExpression(a) => self.visit_expr(&a.argument, false),
            Expression::UnaryExpression(u) => self.visit_expr(&u.argument, false),
            Expression::BinaryExpression(b) => {
                self.visit_expr(&b.left, false);
                self.visit_expr(&b.right, false);
            }
            Expression::LogicalExpression(l) => {
                self.visit_expr(&l.left, false);
                self.visit_expr(&l.right, false);
            }
            Expression::ConditionalExpression(c) => {
                self.visit_expr(&c.test, false);
                self.visit_expr(&c.consequent, false);
                self.visit_expr(&c.alternate, false);
            }
            Expression::TemplateLiteral(t) => {
                for e in &t.expressions {
                    self.visit_expr(e, false);
                }
            }
            Expression::SequenceExpression(sq) => {
                for e in &sq.expressions {
                    self.visit_expr(e, false);
                }
            }
            Expression::ArrayExpression(arr) => {
                for el in &arr.elements {
                    if let Some(e) = el.as_expression() {
                        self.visit_expr(e, false);
                    } else if let ArrayExpressionElement::SpreadElement(s) = el {
                        self.visit_expr(&s.argument, false);
                    }
                }
            }
            Expression::ObjectExpression(obj) => {
                for p in &obj.properties {
                    match p {
                        ObjectPropertyKind::ObjectProperty(op) => self.visit_expr(&op.value, false),
                        ObjectPropertyKind::SpreadProperty(s) => {
                            self.visit_expr(&s.argument, false)
                        }
                        ObjectPropertyKind::MethodProperty(m) => {
                            for s in m.value.body.iter().flat_map(|b| b.statements.iter()) {
                                self.visit_stmt(s);
                            }
                        }
                    }
                }
            }
            Expression::ArrowFunctionExpression(af) => {
                let saved = self.locals.clone();
                self.locals.extend(collect_param_locals(&af.params));
                match &af.body {
                    ArrowFunctionBody::FunctionBody(fb) => {
                        for s in &fb.statements {
                            self.visit_stmt(s);
                        }
                    }
                    _ => {
                        if let Some(e) = af.body.as_expression() {
                            self.visit_expr(e, false);
                        }
                    }
                }
                self.locals = saved;
            }
            Expression::FunctionExpression(f) => {
                let saved = self.locals.clone();
                self.locals.extend(collect_param_locals(&f.params));
                for s in f.body.iter().flat_map(|b| b.statements.iter()) {
                    self.visit_stmt(s);
                }
                self.locals = saved;
            }
            Expression::ChainExpression(ch) => match &ch.expression {
                ChainElement::CallExpression(c) => self.visit_call(c),
                ChainElement::StaticMemberExpression(sm) => self.visit_expr(&sm.object, false),
                _ => {}
            },
            _ => {}
        }
    }
    pub(crate) fn visit_call(&mut self, call: &CallExpression<'_>) {
        if call.callee.is_specific_member_access("Object", "assign") {
            let tbase = call
                .arguments
                .first()
                .and_then(Argument::as_expression)
                .and_then(Self::expr_segs)
                .and_then(|mut s| {
                    if s.get(1) == Some(&"value") {
                        s.remove(1);
                    }
                    (!s.is_empty() && !is_builtin_ident(s[0]) && !self.locals.contains(s[0]))
                        .then(|| s[..s.len().min(2)].join("."))
                });
            for src_arg in call.arguments.iter().skip(1) {
                if let Some(Expression::ObjectExpression(obj)) = src_arg
                    .as_expression()
                    .map(Expression::get_inner_expression)
                {
                    for p in &obj.properties {
                        match p {
                            ObjectPropertyKind::ObjectProperty(op) => {
                                self.visit_expr(&op.value, false);
                                match (&tbase, key_str(&op.key)) {
                                    (Some(tb), Some(k)) => {
                                        self.d.writes.insert(if tb.contains('.') {
                                            tb.clone()
                                        } else {
                                            format!("{tb}.{k}")
                                        });
                                    }
                                    _ => {
                                        self.d.dynamic_assign_alias = true;
                                    }
                                }
                            }
                            ObjectPropertyKind::SpreadProperty(sp) => {
                                self.visit_expr(&sp.argument, false);
                                self.d.dynamic_assign_alias = true;
                            }
                            _ => {}
                        }
                    }
                } else {
                    if let Some(e) = src_arg.as_expression() {
                        self.visit_expr(e, false);
                    }
                    self.d.dynamic_assign_alias = true;
                }
            }
            return;
        }
        match call.callee.get_inner_expression() {
            Expression::Identifier(id) => {
                let n = id.name.as_str();
                if !is_builtin_ident(n) && !self.locals.contains(n) {
                    self.d.raw_calls.insert(n.to_string());
                }
            }
            Expression::StaticMemberExpression(sm) => {
                if matches!(
                    sm.object.get_inner_expression(),
                    Expression::ThisExpression(_)
                ) && !is_builtin_ident(sm.property.name.as_str())
                {
                    self.d.raw_calls.insert(sm.property.name.to_string());
                }
                self.visit_expr(
                    &sm.object,
                    matches!(
                        sm.property.name.as_str(),
                        "push"
                            | "pop"
                            | "shift"
                            | "unshift"
                            | "splice"
                            | "sort"
                            | "reverse"
                            | "fill"
                            | "set"
                            | "add"
                            | "delete"
                            | "clear"
                    ),
                );
            }
            other => self.visit_expr(other, false),
        }
        for a in &call.arguments {
            match a {
                Argument::SpreadElement(s) => self.visit_expr(&s.argument, false),
                _ => {
                    if let Some(e) = a.as_expression() {
                        self.visit_expr(e, false);
                    }
                }
            }
        }
    }
}
