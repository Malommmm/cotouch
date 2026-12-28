use std::{collections::{BTreeMap, BTreeSet, HashMap, HashSet}, sync::Arc};
use oxc_allocator::Allocator; use oxc_ast::ast::*; use oxc_parser::Parser; use oxc_span::{GetSpan, SourceType, Span}; use serde_json::json;
use crate::extractors::{classify_ts_role, is_minified, source_type_for_path, ts_contracts::{key_str, stmt_decl}, LanguageExtractor, LineIndex, RepoContext, TsContractsExtractor};
use crate::{fingerprint_ast::{ast_merkle_hash, AstHashNode}, schema::*, slicer::{PageSkeletonMeta, SkeletonItem}, Result};

fn sk(label: impl Into<String>, (start_line, end_line): (usize, usize), detail: Option<String>) -> SkeletonItem { SkeletonItem { label: label.into(), start_line, end_line, detail } }
pub struct VueTsxRegionExtractor { ts_contracts: Arc<TsContractsExtractor> }
impl VueTsxRegionExtractor { pub fn new(ts_contracts: Arc<TsContractsExtractor>) -> Self { Self { ts_contracts } } }
impl LanguageExtractor for VueTsxRegionExtractor {
    fn supports(&self, rel_path: &str) -> bool { let l = rel_path.to_ascii_lowercase(); !is_minified(&l) && [".vue", ".tsx", ".jsx"].iter().any(|e| l.ends_with(e)) }
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let (qfile, file_lines, total_lines) = (ctx.qualify_file(rel_path), LineIndex::new(src, 0), src.lines().count().max(1));
        let (mut nodes, mut edges, mut bld) = (BTreeMap::<String, NodeRow>::new(), BTreeMap::<(String, String, EdgeRelation), EdgeRow>::new(), PageBuilder::new(&qfile, total_lines));
        let mut merge = |sub: ExtractedUnit| { for n in sub.nodes { nodes.insert(n.node_id.clone(), n); } for e in sub.edges { edges.insert((e.src_id.clone(), e.dst_id.clone(), e.relation), e); } };
        if rel_path.to_ascii_lowercase().ends_with(".vue") {
            let blocks = scan_sfc_blocks(src);
            for blk in &blocks {
                let (bsp, body) = (file_lines.span_lines(Span::new(blk.outer.0 as u32, blk.outer.1 as u32)), &src[blk.inner.0..blk.inner.1]);
                let lbl = if blk.attrs.iter().any(|(k, _)| k == "setup") { "<script setup>".into() } else if blk.attrs.iter().any(|(k, _)| k == "scoped") { format!("<{} scoped>", blk.tag) } else { format!("<{}>", blk.tag) };
                bld.skel.blocks.push(sk(lbl, bsp, None));
                let off = file_lines.span_lines(Span::new(blk.inner.0 as u32, blk.inner.0 as u32)).0 - 1;
                if blk.tag == "script" {
                    merge(self.ts_contracts.extract_script_block(ctx, rel_path, body, off, "*")?);
                    let has_x = blk.attrs.iter().find(|(k, _)| k == "lang").and_then(|(_, v)| v.as_deref()).is_some_and(|l| l.contains('x'));
                    bld.extract_script(body, off, if has_x { SourceType::tsx() } else { SourceType::ts() }, false);
                } else if blk.tag == "style" { bld.extract_style(body, blk.inner.0, bsp, &file_lines); }
            }
            for blk in blocks.iter().filter(|b| b.tag == "template") { for el in &parse_template_tree(src, blk.inner.0, blk.inner.1, &file_lines) { bld.visit_tpl_el(el, 1, &HashSet::new()); } }
        } else { merge(self.ts_contracts.extract_script_block(ctx, rel_path, src, 0, "*")?); bld.extract_script(src, 0, source_type_for_path(rel_path), true); }
        let (file_id, role) = (format!("file:{qfile}"), classify_ts_role(rel_path, ctx.is_node_server_pkg));
        nodes.entry(file_id.clone()).and_modify(|n| { n.start_line = 1; n.end_line = total_lines; }).or_insert_with(|| NodeRow { node_id: file_id, file: qfile.clone(), kind: NodeKind::File, role, name: rel_path.rsplit('/').next().unwrap_or(rel_path).into(), start_line: 1, end_line: total_lines, platform_tag: "*".into(), provenance: Provenance::SfcSlicer, confidence: Confidence::Exact, meta_json: "{}".into() });
        Ok(ExtractedUnit { regions: bld.finalize(nodes.values()), nodes: nodes.into_values().collect(), edges: edges.into_values().collect() })
    }
}
struct SfcBlock { tag: String, attrs: Vec<(String, Option<String>)>, outer: (usize, usize), inner: (usize, usize) }
struct TplAttr { k: String, v: Option<String>, is_expr: bool, is_event: bool }
struct TplEl { tag: String, attrs: Vec<TplAttr>, lines: (usize, usize), mustaches: Vec<String>, children: Vec<TplEl> }
fn find_sub(b: &[u8], from: usize, pat: &[u8]) -> Option<usize> { b.get(from..)?.windows(pat.len()).position(|w| w == pat).map(|p| from + p) }
fn is_tag_ch(c: u8) -> bool { c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b':' | b'.') }
fn scan_sfc_blocks(src: &str) -> Vec<SfcBlock> {
    let (b, mut i, mut out) = (src.as_bytes(), 0usize, Vec::new());
    while i < b.len() {
        if b[i..].starts_with(b"<!--") { i = find_sub(b, i + 4, b"-->").map_or(b.len(), |p| p + 3); continue; }
        let Some((tag, attrs, oe, sc)) = (b[i] == b'<').then(|| parse_open_tag(src, i)).flatten() else { i += 1; continue; };
        if !matches!(tag.as_str(), "template" | "script" | "style") || sc { i = oe; continue; }
        let (cs, ce) = if tag == "template" { find_tpl_close(src, oe) } else { find_raw_close(src, oe, &tag) };
        out.push(SfcBlock { tag, attrs, outer: (i, ce), inner: (oe, cs) }); i = ce;
    }
    out
}
fn parse_open_tag(src: &str, start: usize) -> Option<(String, Vec<(String, Option<String>)>, usize, bool)> {
    let b = src.as_bytes(); if start + 1 >= b.len() || b[start] != b'<' || !b[start + 1].is_ascii_alphabetic() { return None; }
    let mut i = start + 1; while i < b.len() && is_tag_ch(b[i]) { i += 1; }
    let (tag, mut attrs) = (src[start + 1..i].to_ascii_lowercase(), Vec::new());
    while i < b.len() {
        while i < b.len() && b[i].is_ascii_whitespace() { i += 1; }
        if i >= b.len() { return None; }
        if b[i] == b'>' { return Some((tag, attrs, i + 1, false)); } else if b[i..].starts_with(b"/>") { return Some((tag, attrs, i + 2, true)); }
        let ks = i; while i < b.len() && !b[i].is_ascii_whitespace() && !matches!(b[i], b'=' | b'>' | b'/') { i += 1; }
        if i == ks { i += 1; continue; }
        let key = src[ks..i].to_string(); while i < b.len() && b[i].is_ascii_whitespace() { i += 1; }
        let val = (i < b.len() && b[i] == b'=').then(|| { i += 1; while i < b.len() && b[i].is_ascii_whitespace() { i += 1; } if i < b.len() && matches!(b[i], b'"' | b'\'') { let q = b[i]; i += 1; let vs = i; while i < b.len() && b[i] != q { i += 1; } let v = src[vs..i].to_string(); if i < b.len() { i += 1; } v } else { let vs = i; while i < b.len() && !b[i].is_ascii_whitespace() && b[i] != b'>' { i += 1; } src[vs..i].to_string() } });
        attrs.push((key, val));
    }
    None
}
fn parse_close_tag(src: &str, start: usize) -> Option<(String, usize)> {
    let b = src.as_bytes(); if !b.get(start..)?.starts_with(b"</") || start + 2 >= b.len() || !b[start + 2].is_ascii_alphabetic() { return None; }
    let mut i = start + 2; while i < b.len() && is_tag_ch(b[i]) { i += 1; }
    let tag = src[start + 2..i].to_ascii_lowercase(); while i < b.len() && b[i].is_ascii_whitespace() { i += 1; }
    (i < b.len() && b[i] == b'>').then(|| (tag, i + 1))
}
fn skip_js_str_or_tpl(b: &[u8], start: usize) -> usize {
    let (q, mut i) = (b[start], start + 1);
    while i < b.len() {
        if b[i] == b'\\' { i = (i + 2).min(b.len()); continue; } else if b[i] == q { return i + 1; }
        if q == b'`' && b[i..].starts_with(b"${") {
            i += 2; let mut depth = 1usize;
            while i < b.len() && depth > 0 {
                if b[i..].starts_with(b"//") { i = find_sub(b, i + 2, b"\n").map_or(b.len(), |p| p + 1); } else if b[i..].starts_with(b"/*") { i = find_sub(b, i + 2, b"*/").map_or(b.len(), |p| p + 2); }
                else if matches!(b[i], b'\'' | b'"' | b'`') { i = skip_js_str_or_tpl(b, i); } else { if b[i] == b'{' { depth += 1; } else if b[i] == b'}' { depth -= 1; } i += 1; }
            }
            continue;
        }
        i += 1;
    }
    b.len()
}
fn find_tpl_close(src: &str, from: usize) -> (usize, usize) {
    let (b, mut i, mut depth) = (src.as_bytes(), from, 1usize);
    while i < b.len() {
        if b[i..].starts_with(b"<!--") { i = find_sub(b, i + 4, b"-->").map_or(b.len(), |p| p + 3); continue; }
        if b[i] == b'<' { if let Some((ct, end)) = parse_close_tag(src, i) { if ct == "template" { depth -= 1; if depth == 0 { return (i, end); } } i = end; continue; } if let Some((ot, _, end, sc)) = parse_open_tag(src, i) { if ot == "template" && !sc { depth += 1; } i = end; continue; } }
        i += 1;
    }
    (b.len(), b.len())
}
fn find_raw_close(src: &str, from: usize, tag: &str) -> (usize, usize) {
    let (b, mut i) = (src.as_bytes(), from);
    while i < b.len() {
        if tag == "script" && b[i..].starts_with(b"//") { i = find_sub(b, i + 2, b"\n").map_or(b.len(), |p| p + 1); continue; } else if b[i..].starts_with(b"/*") { i = find_sub(b, i + 2, b"*/").map_or(b.len(), |p| p + 2); continue; }
        if matches!(b[i], b'\'' | b'"') || (tag == "script" && b[i] == b'`') { i = skip_js_str_or_tpl(b, i); continue; }
        if b[i] == b'<' { if let Some((ct, end)) = parse_close_tag(src, i) { if ct == tag { return (i, end); } } }
        i += 1;
    }
    (b.len(), b.len())
}
fn parse_template_tree(src: &str, from: usize, to: usize, lines: &LineIndex) -> Vec<TplEl> {
    let (b, mut i, mut roots, mut stack) = (src.as_bytes(), from, Vec::new(), Vec::<(usize, TplEl)>::new());
    let push_el = |el: TplEl, st: &mut Vec<(usize, TplEl)>, rt: &mut Vec<TplEl>| if let Some((_, par)) = st.last_mut() { par.children.push(el); } else { rt.push(el); };
    while i < to {
        if b[i..to].starts_with(b"<!--") { i = find_sub(&b[..to], i + 4, b"-->").map_or(to, |p| p + 3); continue; }
        if b[i..to].starts_with(b"{{") { let end = find_sub(&b[..to], i + 2, b"}}").unwrap_or(to); if let Some((_, top)) = stack.last_mut() { top.mustaches.push(src[i + 2..end].trim().into()); } i = (end + 2).min(to); continue; }
        if b[i] == b'<' {
            if let Some((ctag, end)) = parse_close_tag(src, i) { if let Some(pos) = stack.iter().rposition(|(_, e)| e.tag == ctag) { while stack.len() > pos { let (sb, mut p) = stack.pop().unwrap(); p.lines = lines.span_lines(Span::new(sb as u32, (if p.tag == ctag { end } else { i }) as u32)); push_el(p, &mut stack, &mut roots); } } i = end.min(to); continue; }
            if let Some((otag, raw_attrs, end, sc)) = parse_open_tag(src, i) {
                let attrs = raw_attrs.into_iter().map(|(k, v)| { let ev = k.starts_with('@') || k.starts_with("v-on:"); TplAttr { is_expr: ev || k.starts_with(':') || k.starts_with("v-"), is_event: ev, k, v } }).collect();
                let el = TplEl { tag: otag.clone(), attrs, lines: lines.span_lines(Span::new(i as u32, end as u32)), mustaches: Vec::new(), children: Vec::new() };
                if sc || matches!(otag.as_str(), "area" | "base" | "br" | "col" | "embed" | "hr" | "img" | "input" | "link" | "meta" | "param" | "source" | "track" | "wbr") { push_el(el, &mut stack, &mut roots); } else { stack.push((i, el)); }
                i = end.min(to); continue;
            }
        }
        i += 1;
    }
    while let Some((sb, mut p)) = stack.pop() { p.lines = lines.span_lines(Span::new(sb as u32, to as u32)); push_el(p, &mut stack, &mut roots); }
    roots
}
fn jsx_expr_to_tpl(expr: &Expression<'_>, src: &str, lines: &LineIndex, out: &mut Vec<TplEl>) { match expr.get_inner_expression() { Expression::JSXElement(el) => out.push(jsx_el_to_tpl(el, src, lines)), Expression::JSXFragment(fr) => for ch in &fr.children { jsx_child_to_tpl(ch, src, lines, out, &mut Vec::new()); }, Expression::ConditionalExpression(c) => { jsx_expr_to_tpl(&c.consequent, src, lines, out); jsx_expr_to_tpl(&c.alternate, src, lines, out); } Expression::LogicalExpression(l) => jsx_expr_to_tpl(&l.right, src, lines, out), _ => {} } }
fn jsx_child_to_tpl(ch: &JSXChild<'_>, src: &str, lines: &LineIndex, out: &mut Vec<TplEl>, mustaches: &mut Vec<String>) { match ch { JSXChild::Element(el) => out.push(jsx_el_to_tpl(el, src, lines)), JSXChild::Fragment(fr) => for c in &fr.children { jsx_child_to_tpl(c, src, lines, out, mustaches); }, JSXChild::ExpressionContainer(ec) => if let Some(e) = ec.expression.as_expression() { let n0 = out.len(); jsx_expr_to_tpl(e, src, lines, out); if out.len() == n0 { mustaches.push(slice_span(src, e.span()).trim().into()); } }, _ => {} } }
fn jsx_el_to_tpl(el: &JSXElement<'_>, src: &str, lines: &LineIndex) -> TplEl {
    let attrs = el.opening_element.attributes.iter().filter_map(|a| { let JSXAttributeItem::Attribute(at) = a else { return None }; let k = slice_span(src, at.name.span()).to_string(); let ev = k.starts_with("on") && k.as_bytes().get(2).is_some_and(u8::is_ascii_uppercase); Some(match &at.value { Some(JSXAttributeValue::StringLiteral(s)) => TplAttr { k, v: s.value.as_str().map(String::from), is_expr: false, is_event: false }, Some(JSXAttributeValue::ExpressionContainer(ec)) => TplAttr { k, v: Some(slice_span(src, ec.span).trim_matches(['{', '}']).trim().into()), is_expr: true, is_event: ev }, _ => TplAttr { k, v: None, is_expr: false, is_event: false } }) }).collect();
    let (mut children, mut mustaches) = (Vec::new(), Vec::new()); for ch in &el.children { jsx_child_to_tpl(ch, src, lines, &mut children, &mut mustaches); }
    TplEl { tag: slice_span(src, el.opening_element.name.span()).to_ascii_lowercase(), attrs, lines: lines.span_lines(el.span), mustaches, children }
}
#[derive(Default)]
struct RegionDraft { region_id: String, kind: Option<RegionKind>, label: String, span: (usize, usize), reads: BTreeSet<String>, writes: BTreeSet<String>, raw_calls: BTreeSet<String>, form_fields: BTreeSet<String>, table_columns: BTreeSet<String>, css_classes: BTreeSet<String>, dynamic_assign_alias: bool, fingerprint: String }
struct PageBuilder { qfile: String, total_lines: usize, skel: PageSkeletonMeta, reactive_objs: HashSet<String>, scalar_refs: HashSet<String>, setter_map: HashMap<String, String>, used_ids: HashSet<String>, drafts: Vec<RegionDraft> }
impl PageBuilder {
    fn new(qfile: &str, total_lines: usize) -> Self { Self { qfile: qfile.into(), total_lines, skel: PageSkeletonMeta::default(), reactive_objs: HashSet::new(), scalar_refs: HashSet::new(), setter_map: HashMap::new(), used_ids: HashSet::new(), drafts: Vec::new() } }
    fn alloc_id(&mut self, prefix: &str, slug: &str, sl: usize) -> String { let b = format!("{}::{prefix}#{slug}", self.qfile); if self.used_ids.insert(b.clone()) { b } else { let d = format!("{b}-L{sl}"); self.used_ids.insert(d.clone()); d } }
    fn visit_tpl_el(&mut self, el: &TplEl, depth: usize, locals: &HashSet<String>) {
        let (sp, cl) = (el.lines, extend_vfor_locals(&el.attrs, locals));
        let Some(kind) = classify_ui_tag(&el.tag, &el.attrs, depth) else { for ch in &el.children { self.visit_tpl_el(ch, depth + 1, &cl); } return; };
        let (prefix, slug, detail) = describe_ui_tag(kind, &el.attrs, sp.0);
        let rid = self.alloc_id(prefix, &slug, sp.0); let short = rid.split_once("::").map_or(rid.as_str(), |(_, s)| s).to_string();
        self.skel.ui_outline.push(sk(short.clone(), sp, detail));
        let mut d = RegionDraft { region_id: rid, kind: Some(kind), label: short, span: sp, fingerprint: ast_merkle_hash(&tpl_to_hash(el)), ..Default::default() };
        let atomic = matches!(kind, RegionKind::UiModal | RegionKind::UiForm | RegionKind::UiTable);
        self.collect_tpl_usage(el, locals, atomic, &mut d); self.drafts.push(d);
        if !atomic { for ch in &el.children { self.visit_tpl_el(ch, depth + 1, &cl); } }
    }
    fn collect_tpl_usage(&self, el: &TplEl, locals: &HashSet<String>, atomic: bool, d: &mut RegionDraft) {
        let cl = extend_vfor_locals(&el.attrs, locals);
        if is_form_item_tag(&el.tag) { if let Some(f) = find_attr(&el.attrs, &["prop", "name", "field", "path"]) { d.form_fields.insert(f); } }
        else if is_table_col_tag(&el.tag) { if let Some(c) = find_attr(&el.attrs, &["prop", "data-index", "dataindex", "field"]) { d.table_columns.insert(c); } }
        for at in &el.attrs {
            let Some(val) = at.v.as_deref().map(str::trim).filter(|s| !s.is_empty()) else { continue };
            if at.k == "class" || at.k == "className" { for cls in val.split_whitespace() { d.css_classes.insert(format!(".{cls}")); } }
            else if at.k == "v-for" { if let Some((_, rhs)) = val.split_once(" in ").or_else(|| val.split_once(" of ")) { self.parse_js_snippet(rhs, false, false, locals, d); } }
            else if at.k == "v-model" || at.k.starts_with("v-model:") { self.parse_js_snippet(val, true, false, &cl, d); } else if at.is_expr { self.parse_js_snippet(val, false, at.is_event, &cl, d); }
        }
        for m in &el.mustaches { self.parse_js_snippet(m, false, false, &cl, d); }
        for ch in &el.children { if atomic || classify_ui_tag(&ch.tag, &ch.attrs, 2).is_none() { self.collect_tpl_usage(ch, &cl, atomic, d); } }
    }
    fn parse_js_snippet(&self, code: &str, is_vmodel: bool, is_event: bool, locals: &HashSet<String>, d: &mut RegionDraft) {
        let alloc = Allocator::default(); let wrapped = if code.trim_start().starts_with('{') { format!("({code})") } else { code.to_string() };
        let ret = Parser::new(&alloc, &wrapped, SourceType::ts()).parse();
        if is_event && ret.program.body.len() == 1 { if let Statement::ExpressionStatement(es) = &ret.program.body[0] { if let Expression::Identifier(id) = es.expression.get_inner_expression() { if !is_builtin_ident(id.name.as_str()) && !locals.contains(id.name.as_str()) { d.raw_calls.insert(id.name.to_string()); return; } } } }
        let mut vis = ExprVisitor { bld: self, locals: locals.clone(), d };
        if is_vmodel { if let Some(Statement::ExpressionStatement(es)) = ret.program.body.first() { if let Some(p) = vis.var_path(&es.expression) { vis.d.reads.insert(p.clone()); vis.d.writes.insert(p); return; } } }
        for s in &ret.program.body { vis.visit_stmt(s); }
    }
    fn extract_script(&mut self, src: &str, line_off: usize, st: SourceType, is_jsx_file: bool) {
        let alloc = Allocator::default(); let (ret, lines) = (Parser::new(&alloc, src, st).parse(), LineIndex::new(src, line_off));
        self.prescan_state(&ret.program.body);
        for stmt in &ret.program.body {
            if is_jsx_file { if let Some((fsp, plbl, body_stmts)) = extract_component_fn(stmt) { let sp = lines.span_lines(fsp); if let Some(p) = plbl { self.skel.contracts_di.push(sk(format!("props({p})"), (sp.0, sp.0), None)); } self.prescan_state(body_stmts); for inner in body_stmts { self.process_comp_stmt(inner, src, &lines, true); } continue; } }
            if let Statement::ExportDefaultDeclaration(ed) = stmt {
                let inner = match ed.declaration.as_expression().map(Expression::get_inner_expression) { Some(Expression::CallExpression(c)) if c.callee.is_specific_id("defineComponent") => c.arguments.first().and_then(Argument::as_expression).map(Expression::get_inner_expression), other => other };
                if let Some(Expression::ObjectExpression(obj)) = inner { self.process_options_api(obj, src, &lines); continue; }
            }
            self.process_comp_stmt(stmt, src, &lines, is_jsx_file);
        }
    }
    fn prescan_state(&mut self, stmts: &[Statement<'_>]) {
        for decl in stmts.iter().filter_map(|s| match stmt_decl(s)?.0 { Declaration::VariableDeclaration(vd) => Some(&vd.declarations), _ => None }).flatten() {
            let Some(Expression::CallExpression(c)) = decl.init.as_ref().map(Expression::get_inner_expression) else { continue };
            let Some(cn) = c.callee.get_identifier_reference().map(|i| i.name.as_str()) else { continue };
            match (&decl.id, cn) {
                (BindingPattern::BindingIdentifier(id), "reactive" | "shallowReactive") => { self.reactive_objs.insert(id.name.to_string()); }
                (BindingPattern::BindingIdentifier(id), "ref" | "shallowRef" | "computed" | "toRef" | "defineModel") => if matches!(c.arguments.first().and_then(Argument::as_expression).map(Expression::get_inner_expression), Some(Expression::ObjectExpression(_))) { self.reactive_objs.insert(id.name.to_string()); } else { self.scalar_refs.insert(id.name.to_string()); },
                (BindingPattern::ArrayPattern(ap), "useState") => if let (Some(v), Some(s)) = (ap.elements.first().and_then(ArrayPatternElement::as_binding_pattern).and_then(BindingPattern::get_identifier_name), ap.elements.get(1).and_then(ArrayPatternElement::as_binding_pattern).and_then(BindingPattern::get_identifier_name)) { self.setter_map.insert(s.to_string(), v.to_string()); }, _ => {}
            }
        }
    }
    fn scan_stmt_jsx(&mut self, stmt: &Statement<'_>, src: &str, lines: &LineIndex) {
        match stmt { Statement::ReturnStatement(r) => if let Some(arg) = &r.argument { let mut roots = Vec::new(); jsx_expr_to_tpl(arg, src, lines, &mut roots); for el in &roots { self.visit_tpl_el(el, 1, &HashSet::new()); } }, Statement::BlockStatement(b) => for s in &b.body { self.scan_stmt_jsx(s, src, lines); }, Statement::IfStatement(i) => { self.scan_stmt_jsx(&i.consequent, src, lines); if let Some(a) = &i.alternate { self.scan_stmt_jsx(a, src, lines); } } _ => {} }
    }
    fn process_comp_stmt(&mut self, stmt: &Statement<'_>, src: &str, lines: &LineIndex, allow_jsx: bool) {
        if allow_jsx { self.scan_stmt_jsx(stmt, src, lines); }
        if let Statement::ExpressionStatement(es) = stmt { if let Expression::CallExpression(c) = es.expression.get_inner_expression() {
            let (Some(cn), sp) = (c.callee.get_identifier_reference().map(|i| i.name.as_str()), lines.span_lines(c.span)) else { return };
            if matches!(cn, "provide" | "defineProps" | "defineEmits") { let arg = c.arguments.first().and_then(Argument::as_expression).and_then(lit_str).unwrap_or_default(); self.skel.contracts_di.push(sk(if arg.is_empty() { cn.into() } else { format!("{cn}('{arg}')") }, sp, None)); }
            else if is_lifecycle_hook(cn) || matches!(cn, "watch" | "watchEffect" | "watchPostEffect") { self.skel.lifecycle.push(sk(cn, sp, None)); self.emit_ast_region("watch", &format!("{cn}-L{}", sp.0), RegionKind::ComputedWatch, cn, sp, js_span_hash("Watch", src, stmt.span()), |vis| vis.visit_call(c)); }
            return;
        } }
        match stmt_decl(stmt).map(|(d, _)| d) {
            Some(Declaration::FunctionDeclaration(f)) => if let Some(id) = &f.id {
                let (name, sp, params) = (id.name.as_str(), lines.span_lines(f.span), collect_param_locals(&f.params));
                self.skel.handlers.push(sk(name, sp, None));
                self.emit_ast_region("handler", name, RegionKind::HandlerFn, name, sp, js_span_hash("Fn", src, f.span), |vis| { vis.locals.extend(params); for s in f.body.iter().flat_map(|b| b.statements.iter()) { vis.visit_stmt(s); } });
            },
            Some(Declaration::VariableDeclaration(vd)) => for decl in &vd.declarations { self.process_var_decl(decl, src, lines); }, _ => {}
        }
    }
    fn process_var_decl(&mut self, decl: &VariableDeclarator<'_>, src: &str, lines: &LineIndex) {
        let (Some(init), sp) = (decl.init.as_ref().map(Expression::get_inner_expression), lines.span_lines(decl.span)) else { return };
        if init.is_function() { if let Some(n) = decl.id.get_identifier_name().map(|s| s.to_string()) { self.skel.handlers.push(sk(&n, sp, None)); self.emit_ast_region("handler", &n, RegionKind::HandlerFn, &n, sp, js_span_hash("Fn", src, decl.span), |vis| vis.visit_expr(init, false)); } return; }
        let Expression::CallExpression(c) = init else { return };
        let Some(cn) = c.callee.get_identifier_reference().map(|i| i.name.as_str()) else { return };
        if matches!(cn, "defineProps" | "withDefaults" | "defineEmits" | "inject" | "useContext") {
            let vn = decl.id.get_identifier_name().map_or(cn, |s| s.as_str());
            self.skel.contracts_di.push(sk(c.arguments.first().and_then(Argument::as_expression).and_then(lit_str).map_or_else(|| format!("{cn}:{vn}"), |a| format!("{cn}('{a}')")), sp, None));
        } else if matches!(cn, "computed" | "useMemo" | "useCallback") {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else { return };
            if cn == "useCallback" { self.skel.handlers.push(sk(&vn, sp, None)); self.emit_ast_region("handler", &vn, RegionKind::HandlerFn, &vn, sp, js_span_hash("Fn", src, decl.span), |vis| vis.visit_call(c)); }
            else { self.skel.lifecycle.push(sk(format!("{cn}:{vn}"), sp, None)); self.emit_ast_region("computed", &vn, RegionKind::ComputedWatch, &format!("{cn} {vn}"), sp, js_span_hash("Computed", src, decl.span), |vis| { vis.d.writes.insert(vn.clone()); vis.visit_call(c); }); }
        } else if matches!(cn, "reactive" | "shallowReactive" | "ref" | "shallowRef" | "toRef" | "defineModel") {
            let Some(vn) = decl.id.get_identifier_name().map(|s| s.to_string()) else { return };
            if let Some(Expression::ObjectExpression(obj)) = c.arguments.first().and_then(Argument::as_expression).map(Expression::get_inner_expression) {
                let keys: Vec<String> = obj.properties.iter().filter_map(|p| p.key().and_then(key_str)).collect();
                self.skel.state_summary.push(sk(format!("{vn}:{cn}({} keys: {})", keys.len(), keys.iter().take(4).cloned().collect::<Vec<_>>().join(", ")), sp, None));
                for op in obj.properties.iter().filter_map(|p| match p { ObjectPropertyKind::ObjectProperty(o) => Some(o), _ => None }) { if let Some(k) = key_str(&op.key) { let (psp, fk) = (lines.span_lines(op.span), format!("{vn}.{k}")); self.emit_ast_region("state", &fk, RegionKind::StateDecl, &fk, psp, js_span_hash("State", src, op.span), |vis| { vis.d.writes.insert(fk.clone()); vis.visit_expr(&op.value, false); }); } }
            } else { self.skel.state_summary.push(sk(format!("{vn}:{cn}"), sp, None)); self.emit_ast_region("state", &vn, RegionKind::StateDecl, &vn, sp, js_span_hash("State", src, decl.span), |vis| { vis.d.writes.insert(vn.clone()); vis.visit_call(c); }); }
        } else if matches!(cn, "useState" | "useReducer") {
            if let BindingPattern::ArrayPattern(ap) = &decl.id { if let Some(vn) = ap.elements.first().and_then(ArrayPatternElement::as_binding_pattern).and_then(BindingPattern::get_identifier_name).map(|s| s.to_string()) { self.skel.state_summary.push(sk(format!("{vn}:{cn}"), sp, None)); self.emit_ast_region("state", &vn, RegionKind::StateDecl, &vn, sp, js_span_hash("State", src, decl.span), |vis| { vis.d.writes.insert(vn.clone()); vis.visit_call(c); }); } }
        }
    }
    fn process_options_api(&mut self, obj: &ObjectExpression<'_>, src: &str, lines: &LineIndex) {
        for prop in &obj.properties {
            let (Some(k), sp) = (prop.key().and_then(key_str), lines.span_lines(prop.span())) else { continue };
            match k.as_str() {
                "props" | "emits" | "provide" | "inject" => self.skel.contracts_di.push(sk(k, sp, None)),
                "data" => if let ObjectPropertyKind::MethodProperty(m) = prop { for s in m.value.body.iter().flat_map(|fb| fb.statements.iter()) { if let Statement::ReturnStatement(r) = s { if let Some(Expression::ObjectExpression(dobj)) = r.argument.as_ref().map(Expression::get_inner_expression) { for op in dobj.properties.iter().filter_map(|p| match p { ObjectPropertyKind::ObjectProperty(o) => Some(o), _ => None }) { if let Some(dk) = key_str(&op.key) { self.emit_ast_region("state", &dk, RegionKind::StateDecl, &dk, lines.span_lines(op.span), js_span_hash("State", src, op.span), |vis| { vis.d.writes.insert(dk.clone()); vis.visit_expr(&op.value, false); }); } } } } } },
                "methods" | "computed" | "watch" => if let Some(Expression::ObjectExpression(sub)) = prop.as_property().map(|o| o.value.get_inner_expression()) {
                    for mp in &sub.properties {
                        let Some(mk) = mp.key().and_then(key_str) else { continue };
                        let (msp, kind, pref) = (lines.span_lines(mp.span()), if k == "methods" { RegionKind::HandlerFn } else { RegionKind::ComputedWatch }, if k == "methods" { "handler" } else { k.as_str() });
                        if k == "methods" { self.skel.handlers.push(sk(&mk, msp, None)); } else { self.skel.lifecycle.push(sk(format!("{k}:{mk}"), msp, None)); }
                        self.emit_ast_region(pref, &mk, kind, &mk, msp, js_span_hash("Opt", src, mp.span()), |vis| { if k == "computed" { vis.d.writes.insert(mk.clone()); } else if k == "watch" { vis.d.reads.insert(mk.clone()); } match mp { ObjectPropertyKind::MethodProperty(m) => for s in m.value.body.iter().flat_map(|b| b.statements.iter()) { vis.visit_stmt(s); }, ObjectPropertyKind::ObjectProperty(o) => vis.visit_expr(&o.value, false), _ => {} } });
                    }
                },
                _ if is_lifecycle_hook(&k) => { self.skel.lifecycle.push(sk(&k, sp, None)); self.emit_ast_region("watch", &format!("{k}-L{}", sp.0), RegionKind::ComputedWatch, &k, sp, js_span_hash("Watch", src, prop.span()), |vis| match prop { ObjectPropertyKind::MethodProperty(m) => for s in m.value.body.iter().flat_map(|b| b.statements.iter()) { vis.visit_stmt(s); }, ObjectPropertyKind::ObjectProperty(o) => vis.visit_expr(&o.value, false), _ => {} }); } _ => {}
            }
        }
    }
    fn emit_ast_region(&mut self, prefix: &str, slug: &str, kind: RegionKind, label: &str, sp: (usize, usize), hash_node: AstHashNode, f: impl FnOnce(&mut ExprVisitor<'_>)) {
        let rid = self.alloc_id(prefix, slug, sp.0); let mut d = RegionDraft { region_id: rid, kind: Some(kind), label: label.into(), span: sp, fingerprint: ast_merkle_hash(&hash_node), ..Default::default() };
        { let mut vis = ExprVisitor { bld: self, locals: HashSet::new(), d: &mut d }; f(&mut vis); } self.drafts.push(d);
    }
    fn extract_style(&mut self, body: &str, base_off: usize, sp: (usize, usize), lines: &LineIndex) {
        let (mut clean, mut i) = (body.as_bytes().to_vec(), 0usize);
        while i < clean.len() {
            if matches!(clean[i], b'\'' | b'"') { i = skip_js_str_or_tpl(&clean, i); }
            else if clean[i..].starts_with(b"/*") { clean[i] = b' '; clean[i + 1] = b' '; i += 2; while i < clean.len() { if clean[i..].starts_with(b"*/") { clean[i] = b' '; clean[i + 1] = b' '; i += 2; break; } if clean[i] != b'\n' { clean[i] = b' '; } i += 1; } }
            else if clean[i..].starts_with(b"//") && (i == 0 || clean[i - 1] != b':') { while i < clean.len() && clean[i] != b'\n' { clean[i] = b' '; i += 1; } } else { i += 1; }
        }
        let s = String::from_utf8_lossy(&clean);
        let (sb, mut k, mut seg, mut rule_nodes, mut seen_cls, mut stack) = (s.as_bytes(), 0usize, 0usize, Vec::new(), HashSet::new(), Vec::<(String, usize, Vec<usize>, Vec<AstHashNode>)>::new());
        let push_decl = |raw_d: &str, st: &mut Vec<(String, usize, Vec<usize>, Vec<AstHashNode>)>| { let d = raw_d.trim(); if !d.is_empty() { if let Some(t) = st.last_mut() { t.3.push(AstHashNode::new("CssDecl", Some(d.split_whitespace().collect::<Vec<_>>().join(" ")), vec![])); } } };
        let pop_rule = |end_b: usize, st: &mut Vec<(String, usize, Vec<usize>, Vec<AstHashNode>)>, skel_cls: &mut [SkeletonItem], rules: &mut Vec<AstHashNode>| -> bool {
            let Some((sel, soff, cidxs, items)) = st.pop() else { return false };
            let rsp = lines.span_lines(Span::new((base_off + soff) as u32, (base_off + end_b) as u32));
            for ci in cidxs { skel_cls[ci].start_line = rsp.0; skel_cls[ci].end_line = rsp.1; }
            if !sel.is_empty() { let n = AstHashNode::new("CssRule", Some(sel.split_whitespace().collect::<Vec<_>>().join(" ")), items); if let Some(p) = st.last_mut() { p.3.push(n); } else { rules.push(n); } }
            true
        };
        while k < sb.len() {
            if matches!(sb[k], b'\'' | b'"') { k = skip_js_str_or_tpl(sb, k); continue; }
            if sb[k] == b'#' && sb.get(k + 1) == Some(&b'{') { k += 2; while k < sb.len() && sb[k] != b'}' { k += 1; } k = (k + 1).min(sb.len()); continue; }
            match sb[k] {
                b'{' => { let (hdr, mut cidxs) = (&s[seg..k], Vec::new()); let (sel_raw, soff) = (hdr.trim().to_string(), seg + hdr.find(|c: char| !c.is_whitespace()).unwrap_or(0)); for cls in extract_css_classes(&sel_raw) { if seen_cls.insert(cls.clone()) { cidxs.push(self.skel.css_classes.len()); self.skel.css_classes.push(sk(format!(".{cls}"), (0, 0), None)); } } stack.push((sel_raw, soff, cidxs, Vec::new())); seg = k + 1; }
                b';' => { push_decl(&s[seg..k], &mut stack); seg = k + 1; }
                b'}' => { push_decl(&s[seg..k], &mut stack); let _ = pop_rule(k + 1, &mut stack, &mut self.skel.css_classes, &mut rule_nodes); seg = k + 1; }
                _ => {}
            }
            k += 1;
        }
        push_decl(&s[seg..sb.len()], &mut stack);
        while pop_rule(sb.len(), &mut stack, &mut self.skel.css_classes, &mut rule_nodes) {}
        let rid = self.alloc_id("style", &format!("L{}", sp.0), sp.0);
        self.drafts.push(RegionDraft { region_id: rid, kind: Some(RegionKind::StyleBlock), label: "style".into(), span: sp, fingerprint: ast_merkle_hash(&AstHashNode::new("StyleBlock", None, rule_nodes)), ..Default::default() });
    }
    fn finalize<'a>(self, nodes: impl Iterator<Item = &'a NodeRow>) -> Vec<PageRegionRow> {
        let (call_nodes, sym_to_rid): (Vec<&NodeRow>, HashMap<String, String>) = (nodes.filter(|n| n.kind != NodeKind::File).collect(), self.drafts.iter().filter(|d| matches!(d.kind, Some(RegionKind::HandlerFn | RegionKind::ComputedWatch))).filter_map(|d| d.region_id.rsplit_once('#').map(|(_, s)| (s.to_string(), d.region_id.clone()))).collect());
        let mut out = vec![PageRegionRow { region_id: format!("{}::#skeleton", self.qfile), file: self.qfile.clone(), region_kind: RegionKind::PageSkeleton, label: "Page Structural Skeleton".into(), start_line: 1, end_line: self.total_lines, platform_tag: "*".into(), reads_vars_json: "[]".into(), writes_vars_json: "[]".into(), calls_nodes_json: "[]".into(), meta_json: serde_json::to_string(&self.skel).unwrap_or_else(|_| "{}".into()), ast_fingerprint: ast_merkle_hash(&AstHashNode::new("PageSkeleton", Some(self.qfile.clone()), vec![])) }];
        for mut d in self.drafts {
            let mut calls = BTreeSet::new();
            for rc in &d.raw_calls { if let Some(sv) = self.setter_map.get(rc) { d.writes.insert(sv.clone()); } if let Some(rid) = sym_to_rid.get(rc) { if *rid != d.region_id { calls.insert(rid.clone()); } } }
            for rr in d.reads.clone() { if let Some(rid) = sym_to_rid.get(&rr) { if *rid != d.region_id { calls.insert(rid.clone()); } } }
            for cn in &call_nodes { if cn.start_line >= d.span.0 && cn.end_line <= d.span.1 { calls.insert(cn.node_id.clone()); } }
            let mut meta = serde_json::Map::new();
            for (k, set) in [("form_fields", &d.form_fields), ("table_columns", &d.table_columns), ("css_classes", &d.css_classes)] { if !set.is_empty() { meta.insert(k.into(), json!(set)); } }
            if d.dynamic_assign_alias { meta.insert("dynamic_assign_alias".into(), json!(true)); }
            out.push(PageRegionRow { region_id: d.region_id, file: self.qfile.clone(), region_kind: d.kind.unwrap_or(RegionKind::UiSection), label: d.label, start_line: d.span.0, end_line: d.span.1, platform_tag: "*".into(), reads_vars_json: serde_json::to_string(&d.reads).unwrap_or_else(|_| "[]".into()), writes_vars_json: serde_json::to_string(&d.writes).unwrap_or_else(|_| "[]".into()), calls_nodes_json: serde_json::to_string(&calls).unwrap_or_else(|_| "[]".into()), meta_json: serde_json::Value::Object(meta).to_string(), ast_fingerprint: d.fingerprint });
        }
        out
    }
}
struct ExprVisitor<'a> { bld: &'a PageBuilder, locals: HashSet<String>, d: &'a mut RegionDraft }
impl<'a> ExprVisitor<'a> {
    fn normalize_segs(&self, mut segs: Vec<&str>) -> Option<String> {
        if segs.is_empty() || is_builtin_ident(segs[0]) || self.locals.contains(segs[0]) { return None; }
        if self.bld.scalar_refs.contains(segs[0]) { return Some(segs[0].into()); }
        if segs.get(1) == Some(&"value") { segs.remove(1); }
        if self.bld.reactive_objs.contains(segs[0]) { return (segs.len() >= 2).then(|| format!("{}.{}", segs[0], segs[1])); }
        Some(if segs.len() >= 2 && segs[1] != "length" { format!("{}.{}", segs[0], segs[1]) } else { segs[0].into() })
    }
    fn expr_segs<'b>(mut cur: &'b Expression<'b>) -> Option<Vec<&'b str>> {
        let mut segs = Vec::new();
        loop { match cur.get_inner_expression() { Expression::StaticMemberExpression(sm) => { segs.push(sm.property.name.as_str()); cur = &sm.object; } Expression::Identifier(id) => { segs.push(id.name.as_str()); break; } Expression::ThisExpression(_) => break, _ => return None } }
        segs.reverse(); Some(segs)
    }
    fn var_path(&self, expr: &Expression<'_>) -> Option<String> { self.normalize_segs(Self::expr_segs(expr)?) }
    fn assign_target_path(&self, target: &AssignmentTarget<'_>) -> Option<String> {
        let s = target.as_simple_assignment_target()?;
        if let SimpleAssignmentTarget::AssignmentTargetIdentifier(id) = s { return self.normalize_segs(vec![id.name.as_str()]); }
        let MemberExpression::StaticMemberExpression(sm) = s.as_member_expression()? else { return None };
        let mut segs = Self::expr_segs(&sm.object)?; segs.push(sm.property.name.as_str()); self.normalize_segs(segs)
    }
    fn visit_stmt(&mut self, stmt: &Statement<'_>) {
        match stmt {
            Statement::BlockStatement(b) => for s in &b.body { self.visit_stmt(s); }, Statement::ExpressionStatement(es) => self.visit_expr(&es.expression, false),
            Statement::ReturnStatement(r) => if let Some(a) = &r.argument { self.visit_expr(a, false); }, Statement::WhileStatement(w) => { self.visit_expr(&w.test, false); self.visit_stmt(&w.body); }
            Statement::IfStatement(i) => { self.visit_expr(&i.test, false); self.visit_stmt(&i.consequent); if let Some(a) = &i.alternate { self.visit_stmt(a); } }
            Statement::ForStatement(f) => { if let Some(ForStatementInit::VariableDeclaration(vd)) = &f.init { self.visit_vdecl(vd); } else if let Some(e) = f.init.as_ref().and_then(ForStatementInit::as_expression) { self.visit_expr(e, false); } for e in [&f.test, &f.update].into_iter().flatten() { self.visit_expr(e, false); } self.visit_stmt(&f.body); }
            Statement::ForOfStatement(f) => { self.visit_expr(&f.right, false); self.visit_stmt(&f.body); } Statement::ForInStatement(f) => { self.visit_expr(&f.right, false); self.visit_stmt(&f.body); }
            Statement::TryStatement(t) => { for s in &t.block.body { self.visit_stmt(s); } if let Some(h) = &t.handler { for s in &h.body.body { self.visit_stmt(s); } } if let Some(f) = &t.finalizer { for s in &f.body { self.visit_stmt(s); } } }
            Statement::SwitchStatement(sw) => { self.visit_expr(&sw.discriminant, false); for c in &sw.cases { if let Some(t) = &c.test { self.visit_expr(t, false); } for s in &c.consequent { self.visit_stmt(s); } } }
            _ => if let Some((Declaration::VariableDeclaration(vd), _)) = stmt_decl(stmt) { self.visit_vdecl(vd); },
        }
    }
    fn visit_vdecl(&mut self, vd: &VariableDeclaration<'_>) { for d in &vd.declarations { if let Some(init) = &d.init { self.visit_expr(init, false); } collect_pat_locals(&d.id, &mut self.locals); } }
    fn visit_expr(&mut self, expr: &Expression<'_>, is_write: bool) {
        match expr.get_inner_expression() {
            Expression::Identifier(_) | Expression::StaticMemberExpression(_) => if let Some(p) = self.var_path(expr) { if is_write { self.d.writes.insert(p); } else { self.d.reads.insert(p); } },
            Expression::ComputedMemberExpression(cm) => { self.visit_expr(&cm.object, is_write); self.visit_expr(&cm.expression, false); }
            Expression::AssignmentExpression(a) => { if let Some(p) = self.assign_target_path(&a.left) { self.d.writes.insert(p.clone()); if a.operator.as_str() != "=" { self.d.reads.insert(p); } } self.visit_expr(&a.right, false); }
            Expression::UpdateExpression(u) => if let Some(MemberExpression::StaticMemberExpression(sm)) = u.argument.as_member_expression() { if let Some(mut s) = Self::expr_segs(&sm.object) { s.push(sm.property.name.as_str()); if let Some(p) = self.normalize_segs(s) { self.d.reads.insert(p.clone()); self.d.writes.insert(p); } } },
            Expression::CallExpression(c) => self.visit_call(c), Expression::AwaitExpression(a) => self.visit_expr(&a.argument, false), Expression::UnaryExpression(u) => self.visit_expr(&u.argument, false),
            Expression::BinaryExpression(b) => { self.visit_expr(&b.left, false); self.visit_expr(&b.right, false); } Expression::LogicalExpression(l) => { self.visit_expr(&l.left, false); self.visit_expr(&l.right, false); }
            Expression::ConditionalExpression(c) => { self.visit_expr(&c.test, false); self.visit_expr(&c.consequent, false); self.visit_expr(&c.alternate, false); }
            Expression::TemplateLiteral(t) => for e in &t.expressions { self.visit_expr(e, false); }, Expression::SequenceExpression(sq) => for e in &sq.expressions { self.visit_expr(e, false); },
            Expression::ArrayExpression(arr) => for el in &arr.elements { if let Some(e) = el.as_expression() { self.visit_expr(e, false); } else if let ArrayExpressionElement::SpreadElement(s) = el { self.visit_expr(&s.argument, false); } },
            Expression::ObjectExpression(obj) => for p in &obj.properties { match p { ObjectPropertyKind::ObjectProperty(op) => self.visit_expr(&op.value, false), ObjectPropertyKind::SpreadProperty(s) => self.visit_expr(&s.argument, false), ObjectPropertyKind::MethodProperty(m) => for s in m.value.body.iter().flat_map(|b| b.statements.iter()) { self.visit_stmt(s); } } },
            Expression::ArrowFunctionExpression(af) => { let saved = self.locals.clone(); self.locals.extend(collect_param_locals(&af.params)); match &af.body { ArrowFunctionBody::FunctionBody(fb) => for s in &fb.statements { self.visit_stmt(s); }, _ => if let Some(e) = af.body.as_expression() { self.visit_expr(e, false); } } self.locals = saved; }
            Expression::FunctionExpression(f) => { let saved = self.locals.clone(); self.locals.extend(collect_param_locals(&f.params)); for s in f.body.iter().flat_map(|b| b.statements.iter()) { self.visit_stmt(s); } self.locals = saved; }
            Expression::ChainExpression(ch) => match &ch.expression { ChainElement::CallExpression(c) => self.visit_call(c), ChainElement::StaticMemberExpression(sm) => self.visit_expr(&sm.object, false), _ => {} }, _ => {}
        }
    }
    fn visit_call(&mut self, call: &CallExpression<'_>) {
        if call.callee.is_specific_member_access("Object", "assign") {
            let tbase = call.arguments.first().and_then(Argument::as_expression).and_then(Self::expr_segs).and_then(|mut s| { if s.get(1) == Some(&"value") { s.remove(1); } (!s.is_empty() && !is_builtin_ident(s[0]) && !self.locals.contains(s[0])).then(|| s[..s.len().min(2)].join(".")) });
            for src_arg in call.arguments.iter().skip(1) {
                if let Some(Expression::ObjectExpression(obj)) = src_arg.as_expression().map(Expression::get_inner_expression) {
                    for p in &obj.properties { match p { ObjectPropertyKind::ObjectProperty(op) => { self.visit_expr(&op.value, false); match (&tbase, key_str(&op.key)) { (Some(tb), Some(k)) => { self.d.writes.insert(if tb.contains('.') { tb.clone() } else { format!("{tb}.{k}") }); } _ => { self.d.dynamic_assign_alias = true; } } } ObjectPropertyKind::SpreadProperty(sp) => { self.visit_expr(&sp.argument, false); self.d.dynamic_assign_alias = true; } _ => {} } }
                } else { if let Some(e) = src_arg.as_expression() { self.visit_expr(e, false); } self.d.dynamic_assign_alias = true; }
            }
            return;
        }
        match call.callee.get_inner_expression() {
            Expression::Identifier(id) => { let n = id.name.as_str(); if !is_builtin_ident(n) && !self.locals.contains(n) { self.d.raw_calls.insert(n.to_string()); } }
            Expression::StaticMemberExpression(sm) => { if matches!(sm.object.get_inner_expression(), Expression::ThisExpression(_)) && !is_builtin_ident(sm.property.name.as_str()) { self.d.raw_calls.insert(sm.property.name.to_string()); } self.visit_expr(&sm.object, matches!(sm.property.name.as_str(), "push" | "pop" | "shift" | "unshift" | "splice" | "sort" | "reverse" | "fill" | "set" | "add" | "delete" | "clear")); }
            other => self.visit_expr(other, false),
        }
        for a in &call.arguments { match a { Argument::SpreadElement(s) => self.visit_expr(&s.argument, false), _ => if let Some(e) = a.as_expression() { self.visit_expr(e, false); } } }
    }
}
fn slice_span<'a>(src: &'a str, sp: Span) -> &'a str { &src[(sp.start as usize).min(src.len())..(sp.end as usize).min(src.len())] }
fn lit_str(e: &Expression<'_>) -> Option<String> { match e.get_inner_expression() { Expression::StringLiteral(s) => s.value.as_str().map(String::from), _ => None } }
fn is_lifecycle_hook(n: &str) -> bool { matches!(n, "onBeforeMount" | "onMounted" | "onBeforeUpdate" | "onUpdated" | "onBeforeUnmount" | "onUnmounted" | "onActivated" | "onDeactivated" | "onLoad" | "onShow" | "onReady" | "useEffect" | "useLayoutEffect" | "beforeMount" | "mounted" | "created" | "beforeUpdate" | "updated" | "beforeUnmount" | "unmounted" | "beforeDestroy" | "destroyed" | "activated" | "deactivated") }
fn is_builtin_ident(n: &str) -> bool { matches!(n, "true" | "false" | "null" | "undefined" | "Math" | "JSON" | "Object" | "Array" | "String" | "Number" | "Boolean" | "Promise" | "Date" | "console" | "window" | "document" | "$event" | "event" | "props" | "emit") }
fn is_form_item_tag(t: &str) -> bool { matches!(t, "el-form-item" | "a-form-item" | "van-field" | "n-form-item" | "u-form-item" | "form-item" | "form.item" | "formitem") }
fn is_table_col_tag(t: &str) -> bool { matches!(t, "el-table-column" | "a-table-column" | "vxe-column" | "u-table-column" | "table-column" | "table.column" | "tablecolumn" | "column") }
fn find_attr(attrs: &[TplAttr], keys: &[&str]) -> Option<String> { keys.iter().find_map(|&k| attrs.iter().find(|a| a.k.eq_ignore_ascii_case(k)).and_then(|a| a.v.clone()).filter(|v| !v.trim().is_empty())) }
fn classify_ui_tag(tag: &str, attrs: &[TplAttr], depth: usize) -> Option<RegionKind> {
    let local = tag.rsplit('.').next().unwrap_or(tag);
    if matches!(tag, "el-dialog" | "el-drawer" | "a-modal" | "a-drawer" | "van-popup" | "van-dialog" | "n-modal" | "n-drawer" | "u-popup" | "u-modal") || matches!(local, "modal" | "dialog" | "drawer") { Some(RegionKind::UiModal) }
    else if matches!(tag, "el-form" | "a-form" | "van-form" | "n-form" | "u-form") || local == "form" { Some(RegionKind::UiForm) }
    else if matches!(tag, "el-table" | "a-table" | "n-data-table" | "vxe-table") || local == "table" { Some(RegionKind::UiTable) }
    else if matches!(tag, "section" | "main" | "el-tab-pane" | "a-tab-pane") || (depth <= 2 && attrs.iter().any(|a| matches!(a.k.as_str(), "v-if" | "v-else-if" | "v-else" | "v-show"))) { Some(RegionKind::UiSection) } else { None }
}
fn describe_ui_tag(kind: RegionKind, attrs: &[TplAttr], sl: usize) -> (&'static str, String, Option<String>) {
    let prefix = match kind { RegionKind::UiModal => "modal", RegionKind::UiForm => "form", RegionKind::UiTable => "table", _ => "section" };
    let detail = ["v-if", "v-else-if", "v-model", "v-model:visible", ":model", ":data", "open", "visible"].iter().find_map(|&k| attrs.iter().find(|a| a.k.eq_ignore_ascii_case(k)).map(|a| a.v.as_ref().map_or_else(|| a.k.clone(), |v| format!("{}=\"{v}\"", a.k))));
    let raw = find_attr(attrs, &["id", "data-region", "v-model", "v-model:visible", "v-model:open", "open", "visible", ":visible", ":model", "model", ":data", "ref", "v-if", "v-else-if", "name"]);
    (prefix, raw.map(|s| derive_slug(&s)).filter(|s| !s.is_empty()).unwrap_or_else(|| format!("L{sl}")), detail)
}
fn derive_slug(raw: &str) -> String {
    let toks: Vec<&str> = raw.split(|c: char| !c.is_ascii_alphanumeric() && c != '_').filter(|s| !s.is_empty()).collect();
    if toks.len() >= 2 && toks[0] == "step" { return format!("step-{}", toks[1].to_ascii_lowercase()); }
    let mut stem = toks.last().copied().unwrap_or("").to_string();
    for p in ["show", "open", "is", "has"] { if stem.len() > p.len() && stem.starts_with(p) && stem.as_bytes()[p.len()].is_ascii_uppercase() { stem = stem[p.len()..].to_string(); break; } }
    while let Some(next) = ["visible", "modal", "dialog", "drawer", "popup", "open", "show", "flag", "ref", "form", "table", "rows", "list", "data", "model"].iter().find(|&&suf| stem.len() > suf.len() && stem.to_ascii_lowercase().ends_with(suf)).map(|suf| stem[..stem.len() - suf.len()].to_string()) { stem = next; }
    let mut out = String::new(); for (i, ch) in stem.chars().enumerate() { if ch.is_ascii_uppercase() && i > 0 { out.push('-'); } if ch.is_ascii_alphanumeric() { out.push(ch.to_ascii_lowercase()); } } out
}
fn extend_vfor_locals(attrs: &[TplAttr], base: &HashSet<String>) -> HashSet<String> {
    let mut out = base.clone(); if let Some((lhs, _)) = find_attr(attrs, &["v-for"]).as_deref().and_then(|vf| vf.split_once(" in ").or_else(|| vf.split_once(" of "))) { for tok in lhs.split(|c: char| !c.is_ascii_alphanumeric() && c != '_').filter(|s| !s.is_empty()) { out.insert(tok.to_string()); } } out
}
fn collect_param_locals(params: &FormalParameters<'_>) -> HashSet<String> { let mut out = HashSet::new(); for p in &params.items { collect_pat_locals(&p.pattern, &mut out); } out }
fn collect_pat_locals(pat: &BindingPattern<'_>, out: &mut HashSet<String>) { match pat { BindingPattern::BindingIdentifier(id) => { out.insert(id.name.to_string()); } BindingPattern::AssignmentPattern(ap) => collect_pat_locals(&ap.left, out), BindingPattern::ObjectPattern(op) => for p in &op.properties { collect_pat_locals(&p.value, out); }, BindingPattern::ArrayPattern(ap) => for el in &ap.elements { if let Some(bp) = el.as_binding_pattern() { collect_pat_locals(bp, out); } } } }
fn expr_has_jsx(e: &Expression<'_>) -> bool { match e.get_inner_expression() { Expression::JSXElement(_) | Expression::JSXFragment(_) => true, Expression::ConditionalExpression(c) => expr_has_jsx(&c.consequent) || expr_has_jsx(&c.alternate), Expression::LogicalExpression(l) => expr_has_jsx(&l.right), _ => false } }
fn stmt_has_jsx(s: &Statement<'_>) -> bool { match s { Statement::ReturnStatement(r) => r.argument.as_ref().is_some_and(expr_has_jsx), Statement::BlockStatement(b) => b.body.iter().any(stmt_has_jsx), Statement::IfStatement(i) => stmt_has_jsx(&i.consequent) || i.alternate.as_ref().is_some_and(|a| stmt_has_jsx(a)), _ => false } }
fn extract_component_fn<'a>(stmt: &'a Statement<'a>) -> Option<(Span, Option<String>, &'a [Statement<'a>])> {
    if let Some(f) = match stmt { Statement::ExportDefaultDeclaration(ed) => match &ed.declaration { ExportDefaultDeclarationKind::FunctionDeclaration(f) => Some(f.as_ref()), _ => None }, _ => match stmt_decl(stmt).map(|(d, _)| d) { Some(Declaration::FunctionDeclaration(f)) => Some(f.as_ref()), _ => None } } {
        let b = f.body.as_ref()?; return b.statements.iter().any(stmt_has_jsx).then(|| (f.span, f.params.items.first().and_then(|p| p.pattern.get_identifier_name().map(|s| s.to_string())), b.statements.as_slice()));
    }
    let Some((Declaration::VariableDeclaration(vd), _)) = stmt_decl(stmt) else { return None };
    vd.declarations.iter().find_map(|d| match d.init.as_ref().map(Expression::get_inner_expression) { Some(Expression::ArrowFunctionExpression(af)) => match &af.body { ArrowFunctionBody::FunctionBody(fb) if fb.statements.iter().any(stmt_has_jsx) => Some((d.span, af.params.items.first().and_then(|p| p.pattern.get_identifier_name().map(|s| s.to_string())), fb.statements.as_slice())), _ => None }, _ => None })
}
fn extract_css_classes(sel: &str) -> Vec<String> {
    let (b, mut i, mut out) = (sel.as_bytes(), 0usize, Vec::new());
    while i + 1 < b.len() { if matches!(b[i], b'\'' | b'"') { i = skip_js_str_or_tpl(b, i); } else if b[i] == b'.' && (b[i + 1].is_ascii_alphabetic() || matches!(b[i + 1], b'_' | b'-')) { let s = i + 1; i = s; while i < b.len() && (b[i].is_ascii_alphanumeric() || matches!(b[i], b'-' | b'_')) { i += 1; } out.push(sel[s..i].to_string()); } else { i += 1; } }
    out
}
fn tpl_to_hash(el: &TplEl) -> AstHashNode {
    let mut attrs: Vec<String> = el.attrs.iter().map(|a| a.v.as_ref().map_or_else(|| a.k.clone(), |val| format!("{}={}", a.k, val.split_whitespace().collect::<Vec<_>>().join(" ")))).collect();
    attrs.sort(); let mut children: Vec<AstHashNode> = el.children.iter().map(tpl_to_hash).collect();
    for m in &el.mustaches { children.push(AstHashNode::new("Mustache", Some(m.split_whitespace().collect::<Vec<_>>().join(" ")), vec![])); }
    AstHashNode::new(format!("Tag:{}", el.tag), Some(attrs.join(";")), children)
}
fn js_span_hash(kind: &str, src: &str, sp: Span) -> AstHashNode {
    let (raw, mut i, mut toks) = (slice_span(src, sp), 0usize, Vec::new()); let b = raw.as_bytes();
    while i < b.len() {
        if b[i].is_ascii_whitespace() { i += 1; } else if b[i..].starts_with(b"//") { i = find_sub(b, i + 2, b"\n").map_or(b.len(), |p| p + 1); } else if b[i..].starts_with(b"/*") { i = find_sub(b, i + 2, b"*/").map_or(b.len(), |p| p + 2); }
        else if matches!(b[i], b'\'' | b'"' | b'`') { let end = skip_js_str_or_tpl(b, i).min(b.len()); toks.push(AstHashNode::new("Lit", Some(raw[i..end].into()), vec![])); i = end; }
        else if b[i].is_ascii_alphanumeric() || matches!(b[i], b'_' | b'$') || b[i] >= 0x80 { let s = i; while i < b.len() && (b[i].is_ascii_alphanumeric() || matches!(b[i], b'_' | b'$') || b[i] >= 0x80) { i += 1; } toks.push(AstHashNode::new("Id", Some(raw[s..i].into()), vec![])); }
        else { toks.push(AstHashNode::new("Op", Some((b[i] as char).to_string()), vec![])); i += 1; }
    }
    AstHashNode::new(kind, None, toks)
}
#[cfg(test)] mod tests { #[test] fn test_js_span_hash_unclosed_quote_trailing_backslash() { for s in ["const a = \"订单\\", "const b = '🧾\\", "const c = `核销 ${`it's\\"] { let _ = super::js_span_hash("Fn", s, oxc_span::Span::new(0, s.len() as u32)); } } }
