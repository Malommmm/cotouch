use oxc_ast::ast::*;
use serde_json::json;

use super::dto::{
    extract_json_stringify_obj, extract_object_keys_info, obj_prop, obj_str, stmt_decl,
};
use super::{extract_perm_codes, FileExtractCtx};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

impl<'a> FileExtractCtx<'a> {
    pub(super) fn visit_stmts(&mut self, stmts: &[Statement<'_>], anchor: &str) {
        for s in stmts {
            self.visit_stmt(s, anchor);
        }
    }
    fn visit_stmt(&mut self, stmt: &Statement<'_>, anchor: &str) {
        match stmt {
            Statement::BlockStatement(b) => self.visit_stmts(&b.body, anchor),
            Statement::ExpressionStatement(es) => self.visit_expr(&es.expression, anchor, false),
            Statement::ReturnStatement(r) => {
                if let Some(a) = &r.argument {
                    self.visit_expr(a, anchor, false);
                }
            }
            Statement::ThrowStatement(t) => self.visit_expr(&t.argument, anchor, false),
            Statement::LabeledStatement(l) => self.visit_stmt(&l.body, anchor),
            Statement::IfStatement(i) => {
                self.visit_expr(&i.test, anchor, false);
                self.visit_stmt(&i.consequent, anchor);
                if let Some(a) = &i.alternate {
                    self.visit_stmt(a, anchor);
                }
            }
            Statement::TryStatement(t) => {
                self.visit_stmts(&t.block.body, anchor);
                if let Some(h) = &t.handler {
                    self.visit_stmts(&h.body.body, anchor);
                }
                if let Some(f) = &t.finalizer {
                    self.visit_stmts(&f.body, anchor);
                }
            }
            Statement::ForStatement(f) => {
                if let Some(init) = &f.init {
                    if let ForStatementInit::VariableDeclaration(vd) = init {
                        self.visit_var_decl(vd, anchor);
                    } else if let Some(e) = init.as_expression() {
                        self.visit_expr(e, anchor, false);
                    }
                }
                for e in [&f.test, &f.update].into_iter().flatten() {
                    self.visit_expr(e, anchor, false);
                }
                self.visit_stmt(&f.body, anchor);
            }
            Statement::ForOfStatement(f) => {
                self.visit_expr(&f.right, anchor, false);
                self.visit_stmt(&f.body, anchor);
            }
            Statement::ForInStatement(f) => {
                self.visit_expr(&f.right, anchor, false);
                self.visit_stmt(&f.body, anchor);
            }
            Statement::WhileStatement(w) => {
                self.visit_expr(&w.test, anchor, false);
                self.visit_stmt(&w.body, anchor);
            }
            Statement::DoWhileStatement(d) => {
                self.visit_stmt(&d.body, anchor);
                self.visit_expr(&d.test, anchor, false);
            }
            Statement::SwitchStatement(sw) => {
                self.visit_expr(&sw.discriminant, anchor, false);
                for c in &sw.cases {
                    if let Some(t) = &c.test {
                        self.visit_expr(t, anchor, false);
                    }
                    self.visit_stmts(&c.consequent, anchor);
                }
            }
            Statement::ExportDefaultDeclaration(ed) => match &ed.declaration {
                ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                    if let Some(b) = &f.body {
                        self.visit_stmts(&b.statements, anchor);
                    }
                }
                ExportDefaultDeclarationKind::ClassDeclaration(c) => self.visit_class(c, anchor),
                _ => {
                    if let Some(e) = ed.declaration.as_expression() {
                        self.visit_expr(e, anchor, false);
                    }
                }
            },
            _ => match stmt_decl(stmt).map(|(d, _)| d) {
                Some(Declaration::FunctionDeclaration(f)) => {
                    if let Some(b) = &f.body {
                        self.visit_stmts(&b.statements, anchor);
                    }
                }
                Some(Declaration::ClassDeclaration(c)) => self.visit_class(c, anchor),
                Some(Declaration::VariableDeclaration(vd)) => self.visit_var_decl(vd, anchor),
                _ => {}
            },
        }
    }
    fn visit_class(&mut self, cls: &Class<'_>, anchor: &str) {
        for el in &cls.body.body {
            match el {
                ClassElement::MethodDefinition(m) => {
                    if let Some(b) = &m.value.body {
                        self.visit_stmts(&b.statements, anchor);
                    }
                }
                ClassElement::PropertyDefinition(p) => {
                    if let Some(v) = &p.value {
                        self.visit_expr(v, anchor, false);
                    }
                }
                ClassElement::AccessorProperty(p) => {
                    if let Some(v) = &p.value {
                        self.visit_expr(v, anchor, false);
                    }
                }
                ClassElement::StaticBlock(sb) => self.visit_stmts(&sb.body, anchor),
                _ => {}
            }
        }
    }
    fn visit_jsx_el(&mut self, el: &JSXElement<'_>, anchor: &str) {
        let el_line = self.lines.span_lines(el.opening_element.span).0;
        for attr in &el.opening_element.attributes {
            match attr {
                JSXAttributeItem::Attribute(a) => {
                    let rbac_attr = match &a.name {
                        JSXAttributeName::Identifier(id)
                            if ["perm", "permission", "hasPermi"]
                                .iter()
                                .any(|k| id.name.eq_ignore_ascii_case(k)) =>
                        {
                            Some(id.name.as_str())
                        }
                        _ => None,
                    };
                    match &a.value {
                        Some(JSXAttributeValue::StringLiteral(s)) => {
                            if let (Some(an), Some(v)) =
                                (rbac_attr, s.value.as_str().filter(|v| !v.trim().is_empty()))
                            {
                                self.emit_perm_code(anchor, v.trim(), el_line, an);
                            }
                        }
                        Some(JSXAttributeValue::ExpressionContainer(ec)) => {
                            if let Some(e) = ec.expression.as_expression() {
                                if let Some(an) = rbac_attr {
                                    for code in extract_perm_codes(e) {
                                        self.emit_perm_code(anchor, &code, el_line, an);
                                    }
                                }
                                self.visit_expr(e, anchor, false);
                            }
                        }
                        Some(JSXAttributeValue::Element(ce)) => self.visit_jsx_el(ce, anchor),
                        Some(JSXAttributeValue::Fragment(fr)) => {
                            self.visit_jsx_children(&fr.children, anchor)
                        }
                        _ => {}
                    }
                }
                JSXAttributeItem::SpreadAttribute(s) => self.visit_expr(&s.argument, anchor, false),
            }
        }
        self.visit_jsx_children(&el.children, anchor);
    }
    fn visit_jsx_children(&mut self, children: &[JSXChild<'_>], anchor: &str) {
        for ch in children {
            match ch {
                JSXChild::Element(el) => self.visit_jsx_el(el, anchor),
                JSXChild::Fragment(fr) => self.visit_jsx_children(&fr.children, anchor),
                JSXChild::ExpressionContainer(ec) => {
                    if let Some(e) = ec.expression.as_expression() {
                        self.visit_expr(e, anchor, false);
                    }
                }
                JSXChild::Spread(s) => self.visit_expr(&s.expression, anchor, false),
                JSXChild::Text(_) => {}
            }
        }
    }
    fn visit_var_decl(&mut self, vd: &VariableDeclaration<'_>, anchor: &str) {
        for d in &vd.declarations {
            let Some(init) = &d.init else { continue };
            let raw = init.get_inner_expression();
            if let Some(id) = d.id.get_identifier_name() {
                if let Some(kv) = match raw {
                    Expression::ObjectExpression(obj) => Some(extract_object_keys_info(obj)),
                    Expression::CallExpression(c) => extract_json_stringify_obj(c),
                    _ => None,
                } {
                    self.st.local_obj_keys.insert(id.to_string(), kv);
                } else {
                    self.st.local_obj_keys.remove(id.as_str());
                }
            }
            if !self.try_bind_store(&d.id, raw, anchor) {
                self.visit_expr(init, anchor, false);
            }
        }
    }
    pub(super) fn visit_expr(&mut self, expr: &Expression<'_>, anchor: &str, is_lhs: bool) {
        match expr.get_inner_expression() {
            Expression::AwaitExpression(a) => self.visit_expr(&a.argument, anchor, false),
            Expression::UnaryExpression(u) => self.visit_expr(&u.argument, anchor, false),
            Expression::PrivateFieldExpression(pf) => self.visit_expr(&pf.object, anchor, is_lhs),
            Expression::YieldExpression(y) => {
                if let Some(a) = &y.argument {
                    self.visit_expr(a, anchor, false);
                }
            }
            Expression::SequenceExpression(s) => s
                .expressions
                .iter()
                .for_each(|e| self.visit_expr(e, anchor, false)),
            Expression::TemplateLiteral(t) => t
                .expressions
                .iter()
                .for_each(|e| self.visit_expr(e, anchor, false)),
            Expression::TaggedTemplateExpression(t) => {
                self.visit_expr(&t.tag, anchor, false);
                t.quasi
                    .expressions
                    .iter()
                    .for_each(|e| self.visit_expr(e, anchor, false));
            }
            Expression::BinaryExpression(b) => {
                self.visit_expr(&b.left, anchor, false);
                self.visit_expr(&b.right, anchor, false);
            }
            Expression::LogicalExpression(l) => {
                self.visit_expr(&l.left, anchor, false);
                self.visit_expr(&l.right, anchor, false);
            }
            Expression::ConditionalExpression(c) => {
                self.visit_expr(&c.test, anchor, false);
                self.visit_expr(&c.consequent, anchor, false);
                self.visit_expr(&c.alternate, anchor, false);
            }
            Expression::UpdateExpression(u) => {
                if let Some(MemberExpression::StaticMemberExpression(sm)) =
                    u.argument.as_member_expression()
                {
                    self.visit_member(sm, anchor, true);
                }
            }
            Expression::AssignmentExpression(a) => {
                if let Some(MemberExpression::StaticMemberExpression(sm)) = a
                    .left
                    .as_simple_assignment_target()
                    .and_then(|s| s.as_member_expression())
                {
                    self.visit_member(sm, anchor, true);
                }
                self.visit_expr(&a.right, anchor, false);
            }
            Expression::ArrayExpression(arr) => {
                for el in &arr.elements {
                    match el {
                        ArrayExpressionElement::SpreadElement(s) => {
                            self.visit_expr(&s.argument, anchor, false)
                        }
                        _ => {
                            if let Some(e) = el.as_expression() {
                                self.visit_expr(e, anchor, false);
                            }
                        }
                    }
                }
            }
            Expression::NewExpression(n) => {
                self.visit_expr(&n.callee, anchor, false);
                self.visit_args(&n.arguments, anchor);
            }
            Expression::ObjectExpression(obj) => {
                if !self.ctx.is_node_server_pkg
                    && (self.rel_path.contains("router") || self.rel_path.contains("routes"))
                {
                    if let Some(rp) = obj_str(obj, "path").filter(|_| {
                        ["component", "Component", "element", "children", "lazy"]
                            .iter()
                            .any(|k| obj_prop(obj, k).is_some())
                    }) {
                        self.add_node(
                            format!("component:{}:route:{rp}", self.qfile),
                            NodeKind::Component,
                            NodeRole::FePage,
                            obj_str(obj, "name").unwrap_or_else(|| rp.clone()),
                            self.lines.span_lines(obj.span),
                            json!({ "route_path": rp }),
                        );
                    }
                }
                for p in &obj.properties {
                    match p {
                        ObjectPropertyKind::ObjectProperty(op) => {
                            self.visit_expr(&op.value, anchor, false)
                        }
                        ObjectPropertyKind::MethodProperty(m) => {
                            if let Some(b) = &m.value.body {
                                self.visit_stmts(&b.statements, anchor);
                            }
                        }
                        ObjectPropertyKind::SpreadProperty(s) => {
                            self.visit_expr(&s.argument, anchor, false)
                        }
                    }
                }
            }
            Expression::ArrowFunctionExpression(af) => match &af.body {
                ArrowFunctionBody::FunctionBody(fb) => self.visit_stmts(&fb.statements, anchor),
                _ => {
                    if let Some(e) = af.body.as_expression() {
                        self.visit_expr(e, anchor, false);
                    }
                }
            },
            Expression::FunctionExpression(f) => {
                if let Some(b) = &f.body {
                    self.visit_stmts(&b.statements, anchor);
                }
            }
            Expression::ClassExpression(c) => self.visit_class(c, anchor),
            Expression::JSXElement(el) => self.visit_jsx_el(el, anchor),
            Expression::JSXFragment(fr) => self.visit_jsx_children(&fr.children, anchor),
            Expression::StaticMemberExpression(sm) => self.visit_member(sm, anchor, is_lhs),
            Expression::ComputedMemberExpression(cm) => {
                self.visit_expr(&cm.object, anchor, is_lhs);
                self.visit_expr(&cm.expression, anchor, false);
            }
            Expression::Identifier(id) => {
                if let Some((sid, member)) = self.st.store_ref_vars.get(id.name.as_str()).cloned() {
                    let line = self.lines.span_lines(id.span).0;
                    if is_lhs {
                        self.push_store_edge(
                            anchor,
                            &sid,
                            EdgeRelation::WritesStore,
                            line,
                            &[member.clone()],
                            &[member],
                            true,
                        );
                    } else {
                        self.push_store_edge(
                            anchor,
                            &sid,
                            EdgeRelation::ReadsStore,
                            line,
                            &[member],
                            &[],
                            false,
                        );
                    }
                }
            }
            Expression::CallExpression(c) => self.visit_call(c, anchor),
            Expression::ChainExpression(ch) => match &ch.expression {
                ChainElement::CallExpression(c) => self.visit_call(c, anchor),
                ChainElement::StaticMemberExpression(sm) => self.visit_member(sm, anchor, is_lhs),
                ChainElement::ComputedMemberExpression(cm) => {
                    self.visit_expr(&cm.object, anchor, is_lhs);
                    self.visit_expr(&cm.expression, anchor, false);
                }
                _ => {}
            },
            _ => {}
        }
    }
    pub(super) fn visit_args(&mut self, args: &[Argument<'_>], anchor: &str) {
        for a in args {
            match a {
                Argument::SpreadElement(s) => self.visit_expr(&s.argument, anchor, false),
                _ => {
                    if let Some(e) = a.as_expression() {
                        self.visit_expr(e, anchor, false);
                    }
                }
            }
        }
    }
    fn visit_member(&mut self, sm: &StaticMemberExpression<'_>, anchor: &str, is_lhs: bool) {
        let hit = sm.object.get_identifier_reference().and_then(|id| {
            self.st
                .store_vars
                .get(id.name.as_str())
                .map(|sid| (sid.clone(), sm.property.name.to_string()))
                .or_else(|| self.st.store_ref_vars.get(id.name.as_str()).cloned())
        });
        if let Some((sid, member)) = hit {
            let line = self.lines.span_lines(sm.span).0;
            if is_lhs {
                self.push_store_edge(
                    anchor,
                    &sid,
                    EdgeRelation::WritesStore,
                    line,
                    &[member.clone()],
                    &[member],
                    true,
                );
            } else {
                self.push_store_edge(
                    anchor,
                    &sid,
                    EdgeRelation::ReadsStore,
                    line,
                    &[member],
                    &[],
                    false,
                );
            }
        } else {
            self.visit_expr(&sm.object, anchor, is_lhs);
        }
    }
}
