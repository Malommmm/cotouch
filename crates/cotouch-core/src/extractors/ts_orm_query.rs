use std::collections::{BTreeMap, HashMap, HashSet};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use serde_json::{json, Value};

use super::ts_contracts::{key_str, stmt_decl};
use super::{
    classify_ts_role, is_minified, is_ts_js_ext, source_type_for_path, LanguageExtractor,
    LineIndex, RepoContext,
};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod cache;
mod drizzle_zod;
mod prisma;

pub struct TsOrmQueryExtractor;

impl LanguageExtractor for TsOrmQueryExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        let l = rel_path.to_ascii_lowercase();
        !is_minified(&l) && (l.ends_with(".prisma") || is_ts_js_ext(&l, false))
    }

    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        if rel_path.to_ascii_lowercase().ends_with(".prisma") {
            return Ok(prisma::extract_prisma_schema(ctx, rel_path, src));
        }
        Ok(self.extract_script_block(ctx, rel_path, src, 0, "*"))
    }
}

impl TsOrmQueryExtractor {
    pub fn extract_script_block(
        &self,
        ctx: &RepoContext<'_>,
        rel_path: &str,
        src: &str,
        line_offset: usize,
        platform_tag: &str,
    ) -> ExtractedUnit {
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, src, source_type_for_path(rel_path)).parse();
        let lines = LineIndex::new(src, line_offset);
        let qfile = ctx.qualify_file(rel_path);
        let file_role = classify_ts_role(rel_path, ctx.is_node_server_pkg);

        let mut w = OrmQueryWalker {
            qfile,
            platform_tag,
            file_role,
            lines,
            nodes: BTreeMap::new(),
            edges: BTreeMap::new(),
            zod_schemas: HashMap::new(),
            swr_mutate_idents: HashSet::new(),
            swr_hook_idents: ["useSWR", "useSWRInfinite", "useSWRImmutable"]
                .into_iter()
                .map(String::from)
                .collect(),
            fn_stack: Vec::new(),
        };
        w.collect_swr_imports(&ret.program);
        w.walk_stmts(&ret.program.body);
        ExtractedUnit {
            nodes: w.nodes.into_values().collect(),
            edges: w.edges.into_values().collect(),
            regions: Vec::new(),
        }
    }
}

pub(super) struct OrmQueryWalker<'a> {
    pub(super) qfile: String,
    platform_tag: &'a str,
    pub(super) file_role: NodeRole,
    pub(super) lines: LineIndex,
    pub(super) nodes: BTreeMap<String, NodeRow>,
    pub(super) edges: BTreeMap<(String, String, EdgeRelation), EdgeRow>,
    zod_schemas: HashMap<String, BTreeMap<String, String>>,
    pub(super) swr_mutate_idents: HashSet<String>,
    pub(super) swr_hook_idents: HashSet<String>,
    pub(super) fn_stack: Vec<(String, usize, usize)>,
}

impl<'a> OrmQueryWalker<'a> {
    fn walk_stmts(&mut self, stmts: &[Statement<'_>]) {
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
                        self.walk_var_decl(vd);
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
                    let (sl, el) = self.lines.span_lines(f.span);
                    let nm = f.id.as_ref().map_or("default", |i| i.name.as_str());
                    self.fn_stack.push((nm.to_string(), sl, el));
                    if let Some(b) = &f.body {
                        self.walk_stmts(&b.statements);
                    }
                    self.fn_stack.pop();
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
                            let (sl, el) = self.lines.span_lines(f.span);
                            let nm = f.id.as_ref().map_or("fn", |i| i.name.as_str());
                            self.fn_stack.push((nm.to_string(), sl, el));
                            if let Some(b) = &f.body {
                                self.walk_stmts(&b.statements);
                            }
                            self.fn_stack.pop();
                        }
                        Declaration::VariableDeclaration(vd) => self.walk_var_decl(vd),
                        Declaration::ClassDeclaration(c) => self.walk_class(c),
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
                        let (sl, el_l) = self.lines.span_lines(m.span);
                        let nm = key_str(&m.key).unwrap_or_else(|| "method".into());
                        self.fn_stack.push((nm, sl, el_l));
                        self.walk_stmts(&b.statements);
                        self.fn_stack.pop();
                    }
                }
                ClassElement::PropertyDefinition(p) => {
                    if let Some(v) = &p.value {
                        let (sl, el_l) = self.lines.span_lines(p.span);
                        let nm = key_str(&p.key).unwrap_or_else(|| "field".into());
                        self.fn_stack.push((nm, sl, el_l));
                        self.walk_expr(v);
                        self.fn_stack.pop();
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

    fn walk_var_decl(&mut self, vd: &VariableDeclaration<'_>) {
        for d in &vd.declarations {
            let Some(init) = &d.init else { continue };
            let raw = init.get_inner_expression();
            let (sl, el) = self.lines.span_lines(d.span);

            if let (BindingPattern::ObjectPattern(op), Expression::CallExpression(c)) = (&d.id, raw)
            {
                if c.callee.is_specific_id("useSWRConfig") {
                    for p in &op.properties {
                        if key_str(&p.key).as_deref() == Some("mutate") {
                            if let Some(loc) = p.value.get_identifier_name() {
                                self.swr_mutate_idents.insert(loc.to_string());
                            }
                        }
                    }
                }
            }

            if let Some(vn) = d.id.get_identifier_name().map(|s| s.to_string()) {
                if let Expression::CallExpression(c) = raw {
                    if self.try_extract_drizzle(Some(&vn), c, (sl, el)) {
                        continue;
                    }
                    if let Some(fmap) = drizzle_zod::eval_zod_schema(raw, &self.zod_schemas) {
                        self.zod_schemas.insert(vn.clone(), fmap.clone());
                        let fields: Vec<&String> = fmap.keys().collect();
                        self.insert_node(
                            format!("type:fe:{vn}"),
                            NodeKind::TypeContract,
                            NodeRole::Dto,
                            vn,
                            (sl, el),
                            Confidence::Exact,
                            json!({ "fields": fields, "field_types": fmap, "schema": "zod" }),
                        );
                        continue;
                    }
                }
                if matches!(
                    raw,
                    Expression::ArrowFunctionExpression(_) | Expression::FunctionExpression(_)
                ) {
                    self.fn_stack.push((vn, sl, el));
                    self.walk_expr(raw);
                    self.fn_stack.pop();
                    continue;
                }
            }
            self.walk_expr(init);
        }
    }

    fn walk_expr(&mut self, expr: &Expression<'_>) {
        match expr.get_inner_expression() {
            Expression::CallExpression(c) => {
                self.try_extract_drizzle(None, c, self.lines.span_lines(c.span));
                self.try_extract_cache_call(c);
                self.walk_expr(&c.callee);
                self.walk_args(&c.arguments);
            }
            Expression::NewExpression(n) => {
                self.walk_expr(&n.callee);
                self.walk_args(&n.arguments);
            }
            Expression::AssignmentExpression(a) => {
                if let Some(MemberExpression::StaticMemberExpression(sm)) = a
                    .left
                    .as_simple_assignment_target()
                    .and_then(|s| s.as_member_expression())
                {
                    self.walk_expr(&sm.object);
                } else if let Some(MemberExpression::ComputedMemberExpression(cm)) = a
                    .left
                    .as_simple_assignment_target()
                    .and_then(|s| s.as_member_expression())
                {
                    self.walk_expr(&cm.object);
                    self.walk_expr(&cm.expression);
                }
                self.walk_expr(&a.right);
            }
            Expression::ChainExpression(ch) => match &ch.expression {
                ChainElement::CallExpression(c) => {
                    self.try_extract_cache_call(c);
                    self.walk_expr(&c.callee);
                    self.walk_args(&c.arguments);
                }
                ChainElement::StaticMemberExpression(sm) => self.walk_expr(&sm.object),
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
            Expression::StaticMemberExpression(sm) => self.walk_expr(&sm.object),
            Expression::ComputedMemberExpression(cm) => {
                self.walk_expr(&cm.object);
                self.walk_expr(&cm.expression);
            }
            _ => {}
        }
    }

    fn walk_jsx_el(&mut self, el: &JSXElement<'_>) {
        for attr in &el.opening_element.attributes {
            match attr {
                JSXAttributeItem::Attribute(a) => match &a.value {
                    Some(JSXAttributeValue::ExpressionContainer(ec)) => {
                        if let Some(e) = ec.expression.as_expression() {
                            self.walk_expr(e);
                        }
                    }
                    Some(JSXAttributeValue::Element(ce)) => self.walk_jsx_el(ce),
                    Some(JSXAttributeValue::Fragment(fr)) => self.walk_jsx_children(&fr.children),
                    _ => {}
                },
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

    #[allow(clippy::too_many_arguments)]
    pub(super) fn insert_node(
        &mut self,
        node_id: String,
        kind: NodeKind,
        role: NodeRole,
        name: String,
        (start_line, end_line): (usize, usize),
        confidence: Confidence,
        meta: Value,
    ) {
        self.nodes.insert(
            node_id.clone(),
            NodeRow {
                node_id,
                file: self.qfile.clone(),
                kind,
                role,
                name,
                start_line,
                end_line,
                platform_tag: self.platform_tag.to_string(),
                provenance: Provenance::Oxc,
                confidence,
                meta_json: meta.to_string(),
            },
        );
    }
}
