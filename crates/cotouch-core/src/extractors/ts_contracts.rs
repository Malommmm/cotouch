use std::{collections::{BTreeMap, BTreeSet, HashMap, HashSet}, sync::Arc};
use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::Span;
use serde_json::{json, Value};
use crate::extractors::ts_resolver::{apply_member_prop, builtin_seed_spec, http_method_from_prop, StoreSpec};
use crate::extractors::{canonicalize_http_path, classify_ts_role, is_test_file, is_ts_js_ext, source_type_for_path, LanguageExtractor, LineIndex, RepoContext, TsModuleResolver};
use crate::{schema::{Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance}, Result};

pub struct TsContractsExtractor { resolver: Arc<TsModuleResolver> }
impl TsContractsExtractor {
    pub fn new(resolver: Arc<TsModuleResolver>) -> Self { Self { resolver } }
    pub fn extract_script_block(&self, ctx: &RepoContext<'_>, rel_path: &str, script_src: &str, line_offset: usize, platform_tag: &str) -> Result<ExtractedUnit> {
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, script_src, source_type_for_path(rel_path)).parse();
        let (lines, qfile, file_role, is_test) = (LineIndex::new(script_src, line_offset), ctx.qualify_file(rel_path), classify_ts_role(rel_path, ctx.is_node_server_pkg), is_test_file(rel_path));
        let (prog_end, file_id) = ((1 + line_offset).max(lines.span_lines(ret.program.span).1), format!("file:{qfile}"));
        let mut w = FileExtractCtx { extractor: self, ctx, rel_path, qfile: qfile.clone(), platform_tag, file_role, is_test, lines, st: ScopeState { tauri_idents: HashSet::from(["invoke".to_string()]), ..Default::default() } };
        w.add_node(file_id.clone(), NodeKind::File, file_role, rel_path.rsplit('/').next().unwrap_or(rel_path).into(), (1 + line_offset, prog_end), json!({}));
        w.collect_top_level(&ret.program);
        w.visit_stmts(&ret.program.body, &file_id);
        if is_test {
            if w.st.test_ids.is_empty() { let tid = format!("test:{qfile}"); w.add_node(tid.clone(), NodeKind::TestCase, NodeRole::TestSuite, qfile.clone(), (1 + line_offset, 1 + line_offset), json!({})); w.st.test_ids.push(tid); }
            let targets: BTreeSet<String> = w.st.imports.values().filter_map(|(sp, sy)| self.resolver.resolve_import_symbol(rel_path, sp, sy)).filter(|(tf, _)| tf != rel_path).map(|(tf, _)| ctx.qualify_file(&tf)).collect();
            for tid in w.st.test_ids.clone() { for tq in &targets { w.push_edge(&tid, &format!("file:{tq}"), EdgeRelation::TestsTarget, 1 + line_offset, json!({ "target_file": tq })); } }
        }
        Ok(ExtractedUnit { nodes: w.st.nodes.into_values().collect(), edges: w.st.edges.into_values().collect(), regions: Vec::new() })
    }
}
impl LanguageExtractor for TsContractsExtractor {
    fn supports(&self, rel_path: &str) -> bool { is_ts_js_ext(rel_path, true) }
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> { self.extract_script_block(ctx, rel_path, src, 0, "*") }
}
#[derive(Default)]
struct ScopeState {
    imports: HashMap<String, (String, String)>, tauri_idents: HashSet<String>, local_axios: HashMap<String, Option<String>>, local_stores: HashMap<String, StoreSpec>,
    router_prefixes: HashMap<String, String>, local_obj_keys: HashMap<String, (Vec<String>, bool)>, store_vars: HashMap<String, String>, store_action_vars: HashMap<String, String>,
    store_ref_vars: HashMap<String, String>, nodes: BTreeMap<String, NodeRow>, edges: BTreeMap<(String, String, EdgeRelation), EdgeRow>, test_ids: Vec<String>,
}
struct FileExtractCtx<'a> { extractor: &'a TsContractsExtractor, ctx: &'a RepoContext<'a>, rel_path: &'a str, qfile: String, platform_tag: &'a str, file_role: NodeRole, is_test: bool, lines: LineIndex, st: ScopeState }

impl<'a> FileExtractCtx<'a> {
    fn add_node(&mut self, id: String, kind: NodeKind, role: NodeRole, name: String, (sl, el): (usize, usize), meta: Value) {
        self.st.nodes.insert(id.clone(), NodeRow { node_id: id, file: self.qfile.clone(), kind, role, name, start_line: sl, end_line: el, platform_tag: self.platform_tag.to_string(), provenance: Provenance::Oxc, confidence: Confidence::Exact, meta_json: meta.to_string() });
    }
    fn push_edge(&mut self, src: &str, dst: &str, rel: EdgeRelation, line: usize, meta: Value) {
        self.st.edges.insert((src.to_string(), dst.to_string(), rel), EdgeRow { src_id: src.to_string(), dst_id: dst.to_string(), relation: rel, confidence: Confidence::Exact, evidence: format!("{}:{line}", self.qfile), meta_json: meta.to_string() });
    }
    fn emit_reexport(&mut self, spec: Option<&str>, span: Span) {
        if let Some(t) = spec.and_then(|s| self.extractor.resolver.resolve_import(self.rel_path, s)) { self.push_edge(&format!("file:{}", self.qfile), &format!("file:{}", self.ctx.qualify_file(&t)), EdgeRelation::ReExports, self.lines.span_lines(span).0, json!({})); }
    }
    fn collect_top_level(&mut self, program: &Program<'_>) {
        for stmt in &program.body {
            match stmt {
                Statement::ImportDeclaration(imp) => if let Some(src) = imp.source.value.as_str() {
                    for sp in imp.specifiers.iter().flatten() {
                        let (loc, imp_n) = match sp {
                            ImportDeclarationSpecifier::ImportSpecifier(s) => (s.local.name.to_string(), s.imported.name().to_string()),
                            ImportDeclarationSpecifier::ImportDefaultSpecifier(s) => (s.local.name.to_string(), "default".into()),
                            ImportDeclarationSpecifier::ImportNamespaceSpecifier(s) => (s.local.name.to_string(), "*".into()),
                        };
                        if src == "axios" && matches!(imp_n.as_str(), "default" | "*") { self.st.local_axios.insert(loc.clone(), None); }
                        if src.starts_with("@tauri-apps/api") && imp_n == "invoke" { self.st.tauri_idents.insert(loc.clone()); } else if loc == "invoke" && !src.starts_with("@tauri-apps/api") { self.st.tauri_idents.remove("invoke"); }
                        self.st.imports.insert(loc, (src.to_string(), imp_n));
                    }
                },
                Statement::ExportAllDeclaration(ea) => self.emit_reexport(ea.source.value.as_str(), ea.span),
                Statement::ExportFromDeclaration(ef) => self.emit_reexport(ef.source.value.as_str(), ef.span),
                Statement::ExportDefaultDeclaration(ed) => if let Some(Expression::CallExpression(call)) = ed.declaration.as_expression().map(Expression::get_inner_expression) {
                    if let Some((spec, st_keys)) = match_store_def("default", call) {
                        self.add_node(spec.store_node_id.clone(), NodeKind::Store, NodeRole::FeStore, "default".into(), self.lines.span_lines(ed.span), json!({ "hook": "default", "state": st_keys, "actions": spec.actions }));
                        self.st.local_stores.insert("default".into(), spec);
                    }
                },
                _ => match stmt_decl(stmt).map(|(d, _)| d) {
                    Some(Declaration::TSEnumDeclaration(e)) => {
                        let members: Vec<_> = e.body.members.iter().filter_map(|m| match &m.id { TSEnumMemberName::Identifier(id) => Some(id.name.to_string()), TSEnumMemberName::String(s) | TSEnumMemberName::ComputedString(s) => s.value.as_str().map(String::from), _ => None }).collect();
                        self.add_node(format!("enum:{}", e.id.name), NodeKind::EnumType, NodeRole::EnumDef, e.id.name.to_string(), self.lines.span_lines(e.span), json!({ "members": members }));
                    }
                    Some(Declaration::VariableDeclaration(vd)) => for d in &vd.declarations {
                        let (Some(vn), Some(init)) = (d.id.get_identifier_name().map(|s| s.to_string()), d.init.as_ref().map(Expression::get_inner_expression)) else { continue };
                        match init {
                            Expression::ObjectExpression(obj) => { self.st.local_obj_keys.insert(vn, extract_object_keys_info(obj)); }
                            Expression::NewExpression(ne) => if let Some(Expression::ObjectExpression(obj)) = ne.arguments.first().and_then(Argument::as_expression).map(Expression::get_inner_expression) { if let Some(p) = obj_str(obj, "prefix") { self.st.router_prefixes.insert(vn, p); } },
                            Expression::CallExpression(call) => if let Some(kv) = extract_json_stringify_obj(call) { self.st.local_obj_keys.insert(vn, kv); }
                            else if let Some(base) = match_axios_create(call, self.extractor.resolver.env_vars()) { self.st.local_axios.insert(vn, base); }
                            else if let Some((spec, st_keys)) = match_store_def(&vn, call) { self.add_node(spec.store_node_id.clone(), NodeKind::Store, NodeRole::FeStore, vn.clone(), self.lines.span_lines(d.span), json!({ "hook": vn, "state": st_keys, "actions": spec.actions })); self.st.local_stores.insert(vn, spec); },
                            _ => {}
                        }
                    },
                    _ => {}
                },
            }
        }
        for (name, span, fmap) in collect_program_dtos(program, &|n| { let (sp, im) = self.st.imports.get(n)?; self.extractor.resolver.lookup_dto_fields(&self.extractor.resolver.resolve_import(self.rel_path, sp)?, im) }) {
            self.add_node(format!("type:{name}"), NodeKind::TypeContract, NodeRole::Dto, name, self.lines.span_lines(span), json!({ "fields": fmap.keys().collect::<Vec<_>>(), "field_types": fmap }));
        }
    }
    fn visit_stmts(&mut self, stmts: &[Statement<'_>], anchor: &str) { for s in stmts { self.visit_stmt(s, anchor); } }
    fn visit_stmt(&mut self, stmt: &Statement<'_>, anchor: &str) {
        match stmt {
            Statement::BlockStatement(b) => self.visit_stmts(&b.body, anchor), Statement::ExpressionStatement(es) => self.visit_expr(&es.expression, anchor, false),
            Statement::ReturnStatement(r) => { if let Some(a) = &r.argument { self.visit_expr(a, anchor, false); } }
            Statement::ThrowStatement(t) => self.visit_expr(&t.argument, anchor, false), Statement::LabeledStatement(l) => self.visit_stmt(&l.body, anchor),
            Statement::IfStatement(i) => { self.visit_expr(&i.test, anchor, false); self.visit_stmt(&i.consequent, anchor); if let Some(a) = &i.alternate { self.visit_stmt(a, anchor); } }
            Statement::TryStatement(t) => { self.visit_stmts(&t.block.body, anchor); if let Some(h) = &t.handler { self.visit_stmts(&h.body.body, anchor); } if let Some(f) = &t.finalizer { self.visit_stmts(&f.body, anchor); } }
            Statement::ForStatement(f) => {
                if let Some(init) = &f.init { if let ForStatementInit::VariableDeclaration(vd) = init { self.visit_var_decl(vd, anchor); } else if let Some(e) = init.as_expression() { self.visit_expr(e, anchor, false); } }
                for e in [&f.test, &f.update].into_iter().flatten() { self.visit_expr(e, anchor, false); }
                self.visit_stmt(&f.body, anchor);
            }
            Statement::ForOfStatement(f) => { self.visit_expr(&f.right, anchor, false); self.visit_stmt(&f.body, anchor); }
            Statement::ForInStatement(f) => { self.visit_expr(&f.right, anchor, false); self.visit_stmt(&f.body, anchor); }
            Statement::WhileStatement(w) => { self.visit_expr(&w.test, anchor, false); self.visit_stmt(&w.body, anchor); }
            Statement::DoWhileStatement(d) => { self.visit_stmt(&d.body, anchor); self.visit_expr(&d.test, anchor, false); }
            Statement::SwitchStatement(sw) => { self.visit_expr(&sw.discriminant, anchor, false); for c in &sw.cases { if let Some(t) = &c.test { self.visit_expr(t, anchor, false); } self.visit_stmts(&c.consequent, anchor); } }
            Statement::ExportDefaultDeclaration(ed) => match &ed.declaration {
                ExportDefaultDeclarationKind::FunctionDeclaration(f) => { if let Some(b) = &f.body { self.visit_stmts(&b.statements, anchor); } }
                ExportDefaultDeclarationKind::ClassDeclaration(c) => self.visit_class(c, anchor), _ => if let Some(e) = ed.declaration.as_expression() { self.visit_expr(e, anchor, false); },
            },
            _ => match stmt_decl(stmt).map(|(d, _)| d) {
                Some(Declaration::FunctionDeclaration(f)) => { if let Some(b) = &f.body { self.visit_stmts(&b.statements, anchor); } }
                Some(Declaration::ClassDeclaration(c)) => self.visit_class(c, anchor), Some(Declaration::VariableDeclaration(vd)) => self.visit_var_decl(vd, anchor), _ => {}
            },
        }
    }
    fn visit_class(&mut self, cls: &Class<'_>, anchor: &str) {
        for el in &cls.body.body {
            match el {
                ClassElement::MethodDefinition(m) => { if let Some(b) = &m.value.body { self.visit_stmts(&b.statements, anchor); } }
                ClassElement::PropertyDefinition(p) => { if let Some(v) = &p.value { self.visit_expr(v, anchor, false); } }
                ClassElement::AccessorProperty(p) => { if let Some(v) = &p.value { self.visit_expr(v, anchor, false); } }
                ClassElement::StaticBlock(sb) => self.visit_stmts(&sb.body, anchor), _ => {}
            }
        }
    }
    fn visit_jsx_el(&mut self, el: &JSXElement<'_>, anchor: &str) {
        for attr in &el.opening_element.attributes { match attr {
            JSXAttributeItem::Attribute(a) => match &a.value {
                Some(JSXAttributeValue::ExpressionContainer(ec)) => { if let Some(e) = ec.expression.as_expression() { self.visit_expr(e, anchor, false); } }
                Some(JSXAttributeValue::Element(ce)) => self.visit_jsx_el(ce, anchor), Some(JSXAttributeValue::Fragment(fr)) => self.visit_jsx_children(&fr.children, anchor), _ => {}
            },
            JSXAttributeItem::SpreadAttribute(s) => self.visit_expr(&s.argument, anchor, false),
        } }
        self.visit_jsx_children(&el.children, anchor);
    }
    fn visit_jsx_children(&mut self, children: &[JSXChild<'_>], anchor: &str) {
        for ch in children { match ch { JSXChild::Element(el) => self.visit_jsx_el(el, anchor), JSXChild::Fragment(fr) => self.visit_jsx_children(&fr.children, anchor), JSXChild::ExpressionContainer(ec) => { if let Some(e) = ec.expression.as_expression() { self.visit_expr(e, anchor, false); } } JSXChild::Spread(s) => self.visit_expr(&s.expression, anchor, false), JSXChild::Text(_) => {} } }
    }
    fn visit_var_decl(&mut self, vd: &VariableDeclaration<'_>, anchor: &str) {
        for d in &vd.declarations {
            let Some(init) = &d.init else { continue };
            let raw = init.get_inner_expression();
            if let Some(id) = d.id.get_identifier_name() {
                if let Some(kv) = match raw { Expression::ObjectExpression(obj) => Some(extract_object_keys_info(obj)), Expression::CallExpression(c) => extract_json_stringify_obj(c), _ => None } { self.st.local_obj_keys.insert(id.to_string(), kv); } else { self.st.local_obj_keys.remove(id.as_str()); }
            }
            if !self.try_bind_store(&d.id, raw, anchor) { self.visit_expr(init, anchor, false); }
        }
    }
    fn try_bind_store(&mut self, pat: &BindingPattern<'_>, init: &Expression<'_>, anchor: &str) -> bool {
        let Expression::CallExpression(call) = init else { return false };
        let line = self.lines.span_lines(call.span).0;
        if call.callee.is_specific_id("storeToRefs") {
            let sid = call.arguments.first().and_then(Argument::as_expression).and_then(|a| match a.get_inner_expression() {
                Expression::Identifier(v) => self.st.store_vars.get(v.name.as_str()).cloned(),
                Expression::CallExpression(ic) => ic.callee.get_identifier_reference().and_then(|i| self.resolve_store_ident(i.name.as_str())).map(|s| s.store_node_id), _ => None,
            });
            if let (Some(sid), BindingPattern::ObjectPattern(op)) = (sid, pat) {
                for p in &op.properties { if let Some(v) = p.value.get_identifier_name() { self.st.store_ref_vars.insert(v.to_string(), sid.clone()); } }
                self.push_edge(anchor, &sid, EdgeRelation::ReadsStore, line, json!({})); return true;
            }
        }
        let Some(spec) = call.callee.get_identifier_reference().and_then(|i| self.resolve_store_ident(i.name.as_str())) else { return false };
        if let Some(sel) = call.arguments.first().and_then(Argument::as_expression) {
            let is_act = matches!(sel.get_inner_expression(), Expression::ArrowFunctionExpression(af) if matches!(af.body.as_expression().map(Expression::get_inner_expression), Some(Expression::StaticMemberExpression(sm)) if spec.actions.contains(sm.property.name.as_str())));
            self.push_edge(anchor, &spec.store_node_id, if is_act { EdgeRelation::WritesStore } else { EdgeRelation::ReadsStore }, line, json!({}));
            if is_act { if let Some(id) = pat.get_identifier_name() { self.st.store_action_vars.insert(id.to_string(), spec.store_node_id); } }
            return true;
        }
        match pat {
            BindingPattern::BindingIdentifier(id) => { self.st.store_vars.insert(id.name.to_string(), spec.store_node_id); }
            BindingPattern::ObjectPattern(op) => for p in &op.properties {
                if let Some(loc) = p.value.get_identifier_name() {
                    if spec.actions.contains(&key_str(&p.key).unwrap_or_default()) { self.st.store_action_vars.insert(loc.to_string(), spec.store_node_id.clone()); }
                    else { self.st.store_ref_vars.insert(loc.to_string(), spec.store_node_id.clone()); self.push_edge(anchor, &spec.store_node_id, EdgeRelation::ReadsStore, line, json!({})); }
                }
            },
            _ => {}
        }
        true
    }
    fn resolve_store_ident(&self, name: &str) -> Option<StoreSpec> {
        self.st.local_stores.get(name).cloned().or_else(|| match self.st.imports.get(name) {
            Some((sp, im)) => self.extractor.resolver.lookup_store(&self.extractor.resolver.resolve_import(self.rel_path, sp)?, im), None => self.extractor.resolver.lookup_auto_import_store(name),
        })
    }
    fn visit_expr(&mut self, expr: &Expression<'_>, anchor: &str, is_lhs: bool) {
        match expr.get_inner_expression() {
            Expression::AwaitExpression(a) => self.visit_expr(&a.argument, anchor, false), Expression::UnaryExpression(u) => self.visit_expr(&u.argument, anchor, false),
            Expression::PrivateFieldExpression(pf) => self.visit_expr(&pf.object, anchor, is_lhs), Expression::YieldExpression(y) => { if let Some(a) = &y.argument { self.visit_expr(a, anchor, false); } }
            Expression::SequenceExpression(s) => s.expressions.iter().for_each(|e| self.visit_expr(e, anchor, false)),
            Expression::TemplateLiteral(t) => t.expressions.iter().for_each(|e| self.visit_expr(e, anchor, false)),
            Expression::TaggedTemplateExpression(t) => { self.visit_expr(&t.tag, anchor, false); t.quasi.expressions.iter().for_each(|e| self.visit_expr(e, anchor, false)); }
            Expression::BinaryExpression(b) => { self.visit_expr(&b.left, anchor, false); self.visit_expr(&b.right, anchor, false); }
            Expression::LogicalExpression(l) => { self.visit_expr(&l.left, anchor, false); self.visit_expr(&l.right, anchor, false); }
            Expression::ConditionalExpression(c) => { self.visit_expr(&c.test, anchor, false); self.visit_expr(&c.consequent, anchor, false); self.visit_expr(&c.alternate, anchor, false); }
            Expression::UpdateExpression(u) => { if let Some(MemberExpression::StaticMemberExpression(sm)) = u.argument.as_member_expression() { self.visit_member(sm, anchor, true); } }
            Expression::AssignmentExpression(a) => { if let Some(MemberExpression::StaticMemberExpression(sm)) = a.left.as_simple_assignment_target().and_then(|s| s.as_member_expression()) { self.visit_member(sm, anchor, true); } self.visit_expr(&a.right, anchor, false); }
            Expression::ArrayExpression(arr) => for el in &arr.elements { match el { ArrayExpressionElement::SpreadElement(s) => self.visit_expr(&s.argument, anchor, false), _ => if let Some(e) = el.as_expression() { self.visit_expr(e, anchor, false); } } },
            Expression::NewExpression(n) => { self.visit_expr(&n.callee, anchor, false); self.visit_args(&n.arguments, anchor); }
            Expression::ObjectExpression(obj) => {
                if !self.ctx.is_node_server_pkg && (self.rel_path.contains("router") || self.rel_path.contains("routes")) {
                    if let Some(rp) = obj_str(obj, "path").filter(|_| ["component", "Component", "element", "children", "lazy"].iter().any(|k| obj_prop(obj, k).is_some())) {
                        self.add_node(format!("component:{}:route:{rp}", self.qfile), NodeKind::Component, NodeRole::FePage, obj_str(obj, "name").unwrap_or_else(|| rp.clone()), self.lines.span_lines(obj.span), json!({ "route_path": rp }));
                    }
                }
                for p in &obj.properties { match p { ObjectPropertyKind::ObjectProperty(op) => self.visit_expr(&op.value, anchor, false), ObjectPropertyKind::MethodProperty(m) => { if let Some(b) = &m.value.body { self.visit_stmts(&b.statements, anchor); } } ObjectPropertyKind::SpreadProperty(s) => self.visit_expr(&s.argument, anchor, false) } }
            }
            Expression::ArrowFunctionExpression(af) => match &af.body { ArrowFunctionBody::FunctionBody(fb) => self.visit_stmts(&fb.statements, anchor), _ => { if let Some(e) = af.body.as_expression() { self.visit_expr(e, anchor, false); } } },
            Expression::FunctionExpression(f) => { if let Some(b) = &f.body { self.visit_stmts(&b.statements, anchor); } }
            Expression::ClassExpression(c) => self.visit_class(c, anchor), Expression::JSXElement(el) => self.visit_jsx_el(el, anchor), Expression::JSXFragment(fr) => self.visit_jsx_children(&fr.children, anchor),
            Expression::StaticMemberExpression(sm) => self.visit_member(sm, anchor, is_lhs),
            Expression::ComputedMemberExpression(cm) => { self.visit_expr(&cm.object, anchor, is_lhs); self.visit_expr(&cm.expression, anchor, false); }
            Expression::Identifier(id) => if let Some(sid) = self.st.store_ref_vars.get(id.name.as_str()).cloned() { self.push_edge(anchor, &sid, if is_lhs { EdgeRelation::WritesStore } else { EdgeRelation::ReadsStore }, self.lines.span_lines(id.span).0, json!({})); },
            Expression::CallExpression(c) => self.visit_call(c, anchor),
            Expression::ChainExpression(ch) => match &ch.expression {
                ChainElement::CallExpression(c) => self.visit_call(c, anchor), ChainElement::StaticMemberExpression(sm) => self.visit_member(sm, anchor, is_lhs),
                ChainElement::ComputedMemberExpression(cm) => { self.visit_expr(&cm.object, anchor, is_lhs); self.visit_expr(&cm.expression, anchor, false); } _ => {}
            },
            _ => {}
        }
    }
    fn visit_args(&mut self, args: &[Argument<'_>], anchor: &str) { for a in args { match a { Argument::SpreadElement(s) => self.visit_expr(&s.argument, anchor, false), _ => if let Some(e) = a.as_expression() { self.visit_expr(e, anchor, false); } } } }
    fn visit_member(&mut self, sm: &StaticMemberExpression<'_>, anchor: &str, is_lhs: bool) {
        if let Some(sid) = sm.object.get_identifier_reference().and_then(|id| self.st.store_vars.get(id.name.as_str()).or_else(|| self.st.store_ref_vars.get(id.name.as_str()))).cloned() {
            self.push_edge(anchor, &sid, if is_lhs { EdgeRelation::WritesStore } else { EdgeRelation::ReadsStore }, self.lines.span_lines(sm.span).0, json!({}));
        } else { self.visit_expr(&sm.object, anchor, is_lhs); }
    }
    fn visit_call(&mut self, call: &CallExpression<'_>, anchor: &str) {
        let span @ (sl, _) = self.lines.span_lines(call.span);
        self.visit_args(&call.arguments, anchor);
        let callee = call.callee.get_inner_expression();
        match callee {
            Expression::Identifier(id) => if let Some(sid) = self.st.store_action_vars.get(id.name.as_str()).cloned() { self.push_edge(anchor, &sid, EdgeRelation::WritesStore, sl, json!({})); return; },
            Expression::StaticMemberExpression(sm) => if let Some(oid) = sm.object.get_identifier_reference() {
                let prop = sm.property.name.as_str();
                if let Some(sid) = self.st.store_vars.get(oid.name.as_str()).cloned() { if prop != "$subscribe" && prop != "$onAction" { self.push_edge(anchor, &sid, EdgeRelation::WritesStore, sl, json!({})); } return; }
                if let Some(spec) = self.resolve_store_ident(oid.name.as_str()) {
                    if prop == "setState" { self.push_edge(anchor, &spec.store_node_id, EdgeRelation::WritesStore, sl, json!({})); return; }
                    if prop == "getState" { self.push_edge(anchor, &spec.store_node_id, EdgeRelation::ReadsStore, sl, json!({})); return; }
                }
            } else { self.visit_expr(&sm.object, anchor, false); },
            _ => {}
        }
        let arg0 = || call.arguments.first().and_then(Argument::as_expression).and_then(expr_to_url_string);
        if self.is_test && matches!(callee, Expression::Identifier(id) if matches!(id.name.as_str(), "it" | "test")) {
            if let Some(title) = arg0() { let tid = format!("test:{}:L{sl}", self.qfile); self.add_node(tid.clone(), NodeKind::TestCase, NodeRole::TestSuite, title, span, json!({})); self.st.test_ids.push(tid); return; }
        }
        let is_tauri = match callee {
            Expression::Identifier(id) => self.st.tauri_idents.contains(id.name.as_str()),
            Expression::StaticMemberExpression(sm) if sm.property.name == "invoke" => sm.object.get_identifier_reference().is_some_and(|id| self.st.imports.get(id.name.as_str()).is_some_and(|(s, _)| s.starts_with("@tauri-apps/api"))), _ => false,
        };
        let fe_role = match self.file_role { NodeRole::FePage | NodeRole::FeComponent | NodeRole::FeApi => self.file_role, _ if self.ctx.is_node_server_pkg => NodeRole::Service, _ => NodeRole::FeApi };
        if is_tauri { if let Some(cmd) = arg0() {
            let (akeys, aexact) = call.arguments.get(1).map_or((Vec::new(), true), |a| a.as_expression().map_or((Vec::new(), false), |e| self.extract_arg_keys_info(e, false)));
            let (cid, meta) = (format!("fe_call:{}:tauri:{cmd}:L{sl}", self.qfile), json!({ "cmd": cmd, "arg_keys": akeys, "args_exact": aexact }));
            self.add_node(cid.clone(), NodeKind::FeCall, fe_role, cmd.clone(), span, meta.clone());
            self.push_edge(&cid, &format!("tauri_cmd:{cmd}"), EdgeRelation::TauriInvoke, sl, meta);
            if let Some(rt) = first_generic_dto(call.type_arguments.as_deref()) { self.push_edge(&cid, &format!("type:{rt}"), EdgeRelation::ReturnsType, sl, json!({})); }
            return;
        } }
        if self.ctx.is_node_server_pkg { if let Expression::StaticMemberExpression(sm) = callee {
            if let Some(oname) = sm.object.get_identifier_reference().map(|i| i.name.as_str()).filter(|&n| n != "axios" && !self.st.local_axios.contains_key(n)) {
                if sm.property.name == "prefix" { if let Some(p) = arg0() { self.st.router_prefixes.insert(oname.to_string(), p); } return; }
                if let (Some(m), Some(sub)) = (http_method_from_prop(sm.property.name.as_str()), arg0()) {
                    let canon = canonicalize_http_path(&self.st.router_prefixes.get(oname).map_or(sub.clone(), |pr| format!("{}/{}", pr.trim_end_matches('/'), sub.trim_start_matches('/'))));
                    self.add_node(format!("api:{m}:{canon}"), NodeKind::Endpoint, NodeRole::Controller, format!("{m} {canon}"), span, json!({ "method": m, "canonical_path": canon }));
                    return;
                }
            }
        } }
        if let Some((m, raw_url, base_ov, pfields, pexact)) = self.match_http_call(call) {
            let canon = canonicalize_http_path(&self.extractor.resolver.rewrite_url_with_base(&raw_url, base_ov.as_deref()));
            let (cid, meta) = (format!("fe_call:{}:{m}:{canon}:L{sl}", self.qfile), json!({ "method": m, "raw_path": raw_url, "canonical_path": canon, "payload_fields": pfields, "payload_exact": pexact }));
            self.add_node(cid.clone(), NodeKind::FeCall, fe_role, format!("{m} {canon}"), span, meta.clone());
            self.push_edge(&cid, &format!("api:{m}:{canon}"), EdgeRelation::CallsHttp, sl, meta);
            if let Some(rt) = first_generic_dto(call.type_arguments.as_deref()) { self.push_edge(&cid, &format!("type:{rt}"), EdgeRelation::ReturnsType, sl, json!({})); }
        }
    }
    fn match_http_call(&self, call: &CallExpression<'_>) -> Option<(String, String, Option<String>, Vec<String>, bool)> {
        let args = &call.arguments;
        let (obj, prop) = match call.callee.get_inner_expression() {
            Expression::Identifier(id) => (id.name.as_str(), None),
            Expression::StaticMemberExpression(sm) => (sm.object.get_identifier_reference()?.name.as_str(), Some(sm.property.name.as_str())), _ => return None,
        };
        if obj == "fetch" && prop.is_none() {
            let url = expr_to_url_string(args.first()?.as_expression()?)?;
            let (mut m, mut f, mut ex) = ("GET".to_string(), Vec::new(), true);
            if let Some(Expression::ObjectExpression(init)) = args.get(1).and_then(Argument::as_expression).map(Expression::get_inner_expression) {
                if let Some(mv) = obj_str(init, "method") { m = mv.to_ascii_uppercase(); }
                if let Some(b) = obj_prop(init, "body") { (f, ex) = self.extract_arg_keys_info(b, true); }
            } else if args.get(1).is_some() { ex = false; }
            return Some((m, url, None, f, ex));
        }
        let spec = builtin_seed_spec(obj, prop, self.st.local_axios.get(obj).cloned()).or_else(|| {
            let (raw, mprop) = match self.st.imports.get(obj) {
                Some((ms, im)) => { let tf = self.extractor.resolver.resolve_import(self.rel_path, ms)?; if im == "*" { (self.extractor.resolver.lookup_http_wrapper_resolved(&tf, prop?)?, None) } else { (self.extractor.resolver.lookup_http_wrapper_resolved(&tf, im)?, prop) } }
                None => (self.extractor.resolver.lookup_http_wrapper_resolved(self.rel_path, obj)?, prop),
            };
            apply_member_prop(&raw, mprop)
        })?;
        if let Some(ci) = spec.config_param {
            let Expression::ObjectExpression(o) = args.get(ci)?.as_expression()?.get_inner_expression() else { return None };
            let (f, ex) = obj_prop(o, "data").or_else(|| obj_prop(o, "params")).map_or((Vec::new(), true), |e| self.extract_arg_keys_info(e, true));
            return Some((obj_str(o, "method").unwrap_or_else(|| "GET".into()).to_ascii_uppercase(), obj_prop(o, "url").and_then(expr_to_url_string)?, spec.base_url, f, ex));
        }
        let url = match &spec.fixed_url { Some(u) => u.clone(), None => expr_to_url_string(args.get(spec.url_param?)?.as_expression()?)? };
        let m = spec.method.unwrap_or_else(|| spec.method_param.and_then(|i| args.get(i)?.as_expression()).and_then(expr_to_url_string).unwrap_or_else(|| "GET".into()).to_ascii_uppercase());
        let (f, ex) = spec.data_param.and_then(|i| args.get(i)).map_or((Vec::new(), true), |arg| match arg.as_expression() {
            None => (Vec::new(), false), Some(e) if !spec.is_axios_query_cfg => self.extract_arg_keys_info(e, true),
            Some(e) => match e.get_inner_expression() { Expression::ObjectExpression(o) => obj_prop(o, "params").map_or((Vec::new(), true), |p| self.extract_arg_keys_info(p, true)), _ => (Vec::new(), false) },
        });
        Some((m, url, spec.base_url, f, ex))
    }
    fn extract_arg_keys_info(&self, expr: &Expression<'_>, unwrap_json: bool) -> (Vec<String>, bool) {
        match expr.get_inner_expression() {
            Expression::ObjectExpression(o) => extract_object_keys_info(o),
            Expression::NullLiteral(_) => (Vec::new(), true), Expression::Identifier(id) if id.name == "undefined" => (Vec::new(), true),
            Expression::Identifier(id) => self.st.local_obj_keys.get(id.name.as_str()).cloned().unwrap_or((Vec::new(), false)),
            Expression::CallExpression(c) if unwrap_json && c.callee.is_specific_member_access("JSON", "stringify") => c.arguments.first().and_then(Argument::as_expression).map_or((Vec::new(), false), |e| self.extract_arg_keys_info(e, true)),
            _ => (Vec::new(), false),
        }
    }
}
pub(crate) fn stmt_decl<'a>(stmt: &'a Statement<'a>) -> Option<(&'a Declaration<'a>, bool)> { match stmt { Statement::ExportDeclaration(ed) => Some((&ed.declaration, true)), _ => stmt.as_declaration().map(|d| (d, false)) } }
enum RawDtoAst<'a> { Iface(&'a TSInterfaceDeclaration<'a>), Alias(&'a TSType<'a>) }
pub(crate) fn collect_program_dtos(program: &Program<'_>, ext: &dyn Fn(&str) -> Option<BTreeMap<String, String>>) -> Vec<(String, Span, BTreeMap<String, String>)> {
    let raw: Vec<_> = program.body.iter().filter_map(|s| match stmt_decl(s)?.0 { Declaration::TSInterfaceDeclaration(d) => Some((d.id.name.to_string(), d.span, RawDtoAst::Iface(d))), Declaration::TSTypeAliasDeclaration(d) => Some((d.id.name.to_string(), d.span, RawDtoAst::Alias(&d.type_annotation))), _ => None }).collect();
    let map: HashMap<&str, &RawDtoAst<'_>> = raw.iter().map(|(n, _, a)| (n.as_str(), a)).collect();
    raw.iter().filter_map(|(n, sp, _)| { let f = eval_dto_name(n, &map, ext, &mut HashSet::new()); (!f.is_empty()).then(|| (n.clone(), *sp, f)) }).collect()
}
fn eval_dto_name<'a>(name: &str, map: &HashMap<&str, &RawDtoAst<'a>>, ext: &dyn Fn(&str) -> Option<BTreeMap<String, String>>, vis: &mut HashSet<String>) -> BTreeMap<String, String> {
    if !vis.insert(name.to_string()) { return BTreeMap::new(); }
    let res = match map.get(name) {
        Some(RawDtoAst::Iface(iface)) => { let mut f = BTreeMap::new(); for h in &iface.extends { if let TSTypeName::IdentifierReference(id) = &h.type_name { f.extend(eval_dto_name(id.name.as_str(), map, ext, vis)); } } collect_sig_fields(&iface.body.body, &mut f); f }
        Some(RawDtoAst::Alias(ty)) => eval_dto_type(ty, map, ext, vis), None => ext(name).unwrap_or_default(),
    };
    vis.remove(name); res
}
fn eval_dto_type<'a>(ty: &TSType<'a>, map: &HashMap<&str, &RawDtoAst<'a>>, ext: &dyn Fn(&str) -> Option<BTreeMap<String, String>>, vis: &mut HashSet<String>) -> BTreeMap<String, String> {
    match ty {
        TSType::TSTypeLiteral(lit) => { let mut f = BTreeMap::new(); collect_sig_fields(&lit.members, &mut f); f }
        TSType::TSParenthesizedType(p) => eval_dto_type(&p.type_annotation, map, ext, vis),
        TSType::TSIntersectionType(inter) => inter.types.iter().fold(BTreeMap::new(), |mut acc, t| { acc.extend(eval_dto_type(t, map, ext, vis)); acc }),
        TSType::TSTypeReference(tr) => {
            let TSTypeName::IdentifierReference(id) = &tr.type_name else { return BTreeMap::new() };
            let ps = tr.type_arguments.as_ref().map_or(&[][..], |a| a.params.as_slice());
            match id.name.as_str() {
                "Partial" | "Required" | "Readonly" => ps.first().map_or_else(BTreeMap::new, |i| eval_dto_type(i, map, ext, vis)),
                "Omit" if ps.len() >= 2 => { let mut b = eval_dto_type(&ps[0], map, ext, vis); for k in key_lits(&ps[1], map) { b.remove(&k); } b }
                "Pick" if ps.len() >= 2 => { let keep = key_lits(&ps[1], map); eval_dto_type(&ps[0], map, ext, vis).into_iter().filter(|(k, _)| keep.contains(k)).collect() }
                other => eval_dto_name(other, map, ext, vis),
            }
        }
        _ => BTreeMap::new(),
    }
}
fn key_lits<'a>(ty: &TSType<'a>, map: &HashMap<&str, &RawDtoAst<'a>>) -> HashSet<String> {
    let mut ks = HashSet::new();
    match ty {
        TSType::TSLiteralType(l) => { if let TSLiteral::StringLiteral(s) = &l.literal { if let Some(v) = s.value.as_str() { ks.insert(v.to_string()); } } }
        TSType::TSUnionType(u) => u.types.iter().for_each(|t| ks.extend(key_lits(t, map))),
        TSType::TSTypeReference(tr) => if let TSTypeName::IdentifierReference(id) = &tr.type_name { if let Some(RawDtoAst::Alias(a)) = map.get(id.name.as_str()) { ks.extend(key_lits(a, map)); } }, _ => {}
    }
    ks
}
fn collect_sig_fields(sigs: &[TSSignature<'_>], out: &mut BTreeMap<String, String>) {
    for sig in sigs {
        if let TSSignature::TSPropertySignature(ps) = sig { if let Some(k) = key_str(&ps.key) {
            let t = ps.type_annotation.as_ref().map_or("unknown", |ta| match &ta.type_annotation {
                TSType::TSStringKeyword(_) => "string", TSType::TSNumberKeyword(_) => "number", TSType::TSBooleanKeyword(_) => "boolean",
                TSType::TSBigIntKeyword(_) => "bigint", TSType::TSTypeReference(tr) => match &tr.type_name { TSTypeName::IdentifierReference(id) => id.name.as_str(), _ => "object" }, _ => "unknown",
            });
            out.insert(k, t.to_string());
        } }
    }
}
fn eval_base_url(val: &Expression<'_>, env_vars: &HashMap<String, String>) -> Option<String> {
    match val.get_inner_expression() {
        Expression::StaticMemberExpression(m) => env_vars.get(m.property.name.as_str()).cloned().filter(|s| !s.is_empty()),
        Expression::LogicalExpression(l) => eval_base_url(&l.left, env_vars).or_else(|| eval_base_url(&l.right, env_vars)), _ => expr_to_url_string(val).filter(|s| !s.is_empty()),
    }
}
pub(crate) fn match_axios_create(call: &CallExpression<'_>, env_vars: &HashMap<String, String>) -> Option<Option<String>> {
    call.callee.is_specific_member_access("axios", "create").then(|| call.arguments.first().and_then(Argument::as_expression).and_then(|a| match a.get_inner_expression() {
        Expression::ObjectExpression(obj) => obj_prop(obj, "baseURL").and_then(|v| eval_base_url(v, env_vars)), _ => None,
    }))
}
pub(crate) fn match_store_def(var_name: &str, call: &CallExpression<'_>) -> Option<(StoreSpec, Vec<String>)> {
    let cname = call.callee.get_identifier_reference().or_else(|| match call.callee.get_inner_expression() { Expression::CallExpression(ic) => ic.callee.get_identifier_reference(), _ => None })?.name.as_str();
    if cname != "defineStore" && cname != "create" { return None; }
    let (mut skey, mut actions, mut state_keys) = (var_name.to_string(), BTreeSet::new(), Vec::new());
    if cname == "defineStore" {
        if let Some(s) = call.arguments.first().and_then(Argument::as_expression).and_then(expr_to_url_string) { skey = s; }
        for arg in call.arguments.iter().filter_map(Argument::as_expression).map(Expression::get_inner_expression) {
            match arg {
                Expression::ObjectExpression(obj) => {
                    if let Some(id_p) = obj_str(obj, "id") { skey = id_p; }
                    if let Some(Expression::ObjectExpression(ao)) = obj_prop(obj, "actions").map(Expression::get_inner_expression) { actions.extend(extract_object_keys(ao)); }
                    if let Some(Expression::ArrowFunctionExpression(af)) = obj_prop(obj, "state").map(Expression::get_inner_expression) { if let Some(Expression::ObjectExpression(so)) = af.body.as_expression().map(Expression::get_inner_expression) { state_keys = extract_object_keys(so); } }
                }
                Expression::ArrowFunctionExpression(af) => if let ArrowFunctionBody::FunctionBody(fb) = &af.body {
                    for s in &fb.statements {
                        if let Some((Declaration::FunctionDeclaration(f), _)) = stmt_decl(s) { if let Some(id) = &f.id { actions.insert(id.name.to_string()); } }
                        else if let Some((Declaration::VariableDeclaration(vd), _)) = stmt_decl(s) { for d in &vd.declarations { if let (Some(n), Some(init)) = (d.id.get_identifier_name(), &d.init) { if init.get_inner_expression().is_function() { actions.insert(n.to_string()); } else { state_keys.push(n.to_string()); } } } }
                    }
                },
                _ => {}
            }
        }
    } else if let Some(Expression::ArrowFunctionExpression(af)) = call.arguments.first().and_then(Argument::as_expression).map(Expression::get_inner_expression) {
        if let Some(Expression::ObjectExpression(so)) = af.body.as_expression().map(Expression::get_inner_expression) {
            for p in &so.properties { if let Some(k) = p.key().and_then(key_str) { if p.as_property().is_none_or(|op| op.value.get_inner_expression().is_function()) { actions.insert(k); } else { state_keys.push(k); } } }
        }
    }
    Some((StoreSpec { store_node_id: format!("store:{skey}"), actions }, state_keys))
}
pub(crate) fn key_str(key: &PropertyKey<'_>) -> Option<String> { key.static_name().and_then(|n| n.as_str().map(String::from)) }
pub(crate) fn template_to_raw_url(tpl: &TemplateLiteral<'_>) -> String { tpl.quasis.iter().enumerate().fold(String::new(), |mut a, (i, q)| { a.push_str(q.value.raw.as_str()); if i < tpl.expressions.len() { a.push_str("${}"); } a }) }
pub(crate) fn expr_to_url_string(expr: &Expression<'_>) -> Option<String> {
    match expr.get_inner_expression() {
        Expression::StringLiteral(s) => s.value.as_str().map(String::from), Expression::TemplateLiteral(tpl) => Some(template_to_raw_url(tpl)),
        Expression::BinaryExpression(b) if b.operator.as_str() == "+" => Some(format!("{}{}", expr_to_url_string(&b.left).unwrap_or_else(|| "{}".into()), expr_to_url_string(&b.right).unwrap_or_else(|| "{}".into()))), _ => None,
    }
}
fn extract_object_keys(obj: &ObjectExpression<'_>) -> Vec<String> { obj.properties.iter().filter_map(|p| p.key().and_then(key_str)).collect::<BTreeSet<_>>().into_iter().collect() }
fn extract_object_keys_info(obj: &ObjectExpression<'_>) -> (Vec<String>, bool) { (extract_object_keys(obj), !obj.properties.iter().any(|p| matches!(p, ObjectPropertyKind::SpreadProperty(_)))) }
fn extract_json_stringify_obj(call: &CallExpression<'_>) -> Option<(Vec<String>, bool)> { call.callee.is_specific_member_access("JSON", "stringify").then(|| match call.arguments.first()?.as_expression()?.get_inner_expression() { Expression::ObjectExpression(o) => Some(extract_object_keys_info(o)), _ => None }).flatten() }
pub(crate) fn obj_prop<'a>(obj: &'a ObjectExpression<'a>, key: &str) -> Option<&'a Expression<'a>> { obj.find_property(key)?.as_property().map(|p| &p.value) }
fn obj_str(obj: &ObjectExpression<'_>, key: &str) -> Option<String> { obj_prop(obj, key).and_then(expr_to_url_string) }
fn first_generic_dto(args: Option<&TSTypeParameterInstantiation<'_>>) -> Option<String> {
    let TSType::TSTypeReference(tr) = args?.params.first()? else { return None };
    let TSTypeName::IdentifierReference(id) = &tr.type_name else { return None };
    (!matches!(id.name.as_str(), "any" | "unknown" | "void" | "Record" | "Array")).then(|| id.name.to_string())
}
