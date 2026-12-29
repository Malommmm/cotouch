use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    sync::Arc,
};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::{SourceType, Span};
use serde_json::json;

use crate::extractors::ts_contracts::merge_store_edge_meta;
use crate::extractors::{
    classify_ts_role, is_minified, source_type_for_path, LanguageExtractor, LineIndex, RepoContext,
    TsContractsExtractor,
};
use crate::{
    fingerprint_ast::{ast_merkle_hash, AstHashNode},
    schema::*,
    slicer::{PageSkeletonMeta, SkeletonItem},
    Result,
};

mod expr_visitor;
mod helpers;
mod options_style;
mod script_builder;
mod sfc_parser;

use expr_visitor::ExprVisitor;
pub(crate) use helpers::{
    classify_ui_tag, collect_param_locals, collect_tpl_perm_codes, derive_slug, describe_ui_tag,
    find_attr, is_form_item_tag, is_lifecycle_hook, is_table_col_tag,
};
use helpers::{extend_vfor_locals, is_builtin_ident};
pub(crate) use options_style::{js_span_hash, tpl_to_hash};
pub(crate) use sfc_parser::{
    find_sub, parse_close_tag, skip_js_str_or_tpl, SfcBlock, TplAttr, TplEl,
};
use sfc_parser::{parse_template_tree, scan_sfc_blocks};

pub(crate) fn sk(
    label: impl Into<String>,
    (start_line, end_line): (usize, usize),
    detail: Option<String>,
) -> SkeletonItem {
    SkeletonItem {
        label: label.into(),
        start_line,
        end_line,
        detail,
    }
}
pub struct VueTsxRegionExtractor {
    ts_contracts: Arc<TsContractsExtractor>,
}
impl VueTsxRegionExtractor {
    pub fn new(ts_contracts: Arc<TsContractsExtractor>) -> Self {
        Self { ts_contracts }
    }
}
impl LanguageExtractor for VueTsxRegionExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        let l = rel_path.to_ascii_lowercase();
        !is_minified(&l) && [".vue", ".tsx", ".jsx"].iter().any(|e| l.ends_with(e))
    }
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let (qfile, file_lines, total_lines) = (
            ctx.qualify_file(rel_path),
            LineIndex::new(src, 0),
            src.lines().count().max(1),
        );
        let (mut nodes, mut edges, mut bld) = (
            BTreeMap::<String, NodeRow>::new(),
            BTreeMap::<(String, String, EdgeRelation), EdgeRow>::new(),
            PageBuilder::new(&qfile, total_lines),
        );
        let mut merge = |sub: ExtractedUnit| {
            for n in sub.nodes {
                nodes.insert(n.node_id.clone(), n);
            }
            for e in sub.edges {
                let key = (e.src_id.clone(), e.dst_id.clone(), e.relation);
                if matches!(
                    e.relation,
                    EdgeRelation::ReadsStore | EdgeRelation::WritesStore
                ) {
                    if let Some(prev) = edges.get_mut(&key) {
                        let v: serde_json::Value =
                            serde_json::from_str(&e.meta_json).unwrap_or_default();
                        let arr = |k: &str| -> Vec<String> {
                            v.get(k)
                                .and_then(|a| a.as_array())
                                .into_iter()
                                .flatten()
                                .filter_map(|x| x.as_str().map(String::from))
                                .collect()
                        };
                        let byp = v
                            .get("is_bypass_mutator")
                            .and_then(|x| x.as_bool())
                            .unwrap_or(false);
                        prev.meta_json = merge_store_edge_meta(
                            &prev.meta_json,
                            &arr("used_members"),
                            &arr("patched_keys"),
                            byp,
                        );
                        continue;
                    }
                }
                edges.insert(key, e);
            }
        };
        let file_id = format!("file:{qfile}");
        if rel_path.to_ascii_lowercase().ends_with(".vue") {
            let blocks = scan_sfc_blocks(src);
            for blk in &blocks {
                let (bsp, body) = (
                    file_lines.span_lines(Span::new(blk.outer.0 as u32, blk.outer.1 as u32)),
                    &src[blk.inner.0..blk.inner.1],
                );
                let lbl = if blk.attrs.iter().any(|(k, _)| k == "setup") {
                    "<script setup>".into()
                } else if blk.attrs.iter().any(|(k, _)| k == "scoped") {
                    format!("<{} scoped>", blk.tag)
                } else {
                    format!("<{}>", blk.tag)
                };
                bld.skel.blocks.push(sk(lbl, bsp, None));
                let off = file_lines
                    .span_lines(Span::new(blk.inner.0 as u32, blk.inner.0 as u32))
                    .0
                    - 1;
                if blk.tag == "script" {
                    merge(
                        self.ts_contracts
                            .extract_script_block(ctx, rel_path, body, off, "*")?,
                    );
                    let has_x = blk
                        .attrs
                        .iter()
                        .find(|(k, _)| k == "lang")
                        .and_then(|(_, v)| v.as_deref())
                        .is_some_and(|l| l.contains('x'));
                    bld.extract_script(
                        body,
                        off,
                        if has_x {
                            SourceType::tsx()
                        } else {
                            SourceType::ts()
                        },
                        false,
                    );
                } else if blk.tag == "style" {
                    bld.extract_style(body, blk.inner.0, bsp, &file_lines);
                }
            }
            for blk in blocks.iter().filter(|b| b.tag == "template") {
                for el in &parse_template_tree(src, blk.inner.0, blk.inner.1, &file_lines) {
                    collect_tpl_perm_codes(el, &qfile, &file_id, &mut nodes, &mut edges);
                    bld.visit_tpl_el(el, 1, &HashSet::new());
                }
            }
        } else {
            merge(
                self.ts_contracts
                    .extract_script_block(ctx, rel_path, src, 0, "*")?,
            );
            bld.extract_script(src, 0, source_type_for_path(rel_path), true);
        }
        let role = classify_ts_role(rel_path, ctx.is_node_server_pkg);
        nodes
            .entry(file_id.clone())
            .and_modify(|n| {
                n.start_line = 1;
                n.end_line = total_lines;
            })
            .or_insert_with(|| NodeRow {
                node_id: file_id,
                file: qfile.clone(),
                kind: NodeKind::File,
                role,
                name: rel_path.rsplit('/').next().unwrap_or(rel_path).into(),
                start_line: 1,
                end_line: total_lines,
                platform_tag: "*".into(),
                provenance: Provenance::SfcSlicer,
                confidence: Confidence::Exact,
                meta_json: "{}".into(),
            });
        let mut unit = ExtractedUnit {
            regions: bld.finalize(nodes.values()),
            nodes: nodes.into_values().collect(),
            edges: edges.into_values().collect(),
        };
        crate::extractors::uniapp::apply_platform_tags(src, &mut unit);
        Ok(unit)
    }
}

#[derive(Default)]
pub(crate) struct RegionDraft {
    pub(crate) region_id: String,
    pub(crate) kind: Option<RegionKind>,
    pub(crate) label: String,
    pub(crate) span: (usize, usize),
    pub(crate) reads: BTreeSet<String>,
    pub(crate) writes: BTreeSet<String>,
    pub(crate) raw_calls: BTreeSet<String>,
    pub(crate) form_fields: BTreeSet<String>,
    pub(crate) table_columns: BTreeSet<String>,
    pub(crate) css_classes: BTreeSet<String>,
    pub(crate) dynamic_assign_alias: bool,
    pub(crate) fingerprint: String,
}
pub(crate) struct PageBuilder {
    qfile: String,
    total_lines: usize,
    pub(crate) skel: PageSkeletonMeta,
    pub(crate) reactive_objs: HashSet<String>,
    pub(crate) scalar_refs: HashSet<String>,
    setter_map: HashMap<String, String>,
    used_ids: HashSet<String>,
    pub(crate) drafts: Vec<RegionDraft>,
}
impl PageBuilder {
    pub(crate) fn new(qfile: &str, total_lines: usize) -> Self {
        Self {
            qfile: qfile.into(),
            total_lines,
            skel: PageSkeletonMeta::default(),
            reactive_objs: HashSet::new(),
            scalar_refs: HashSet::new(),
            setter_map: HashMap::new(),
            used_ids: HashSet::new(),
            drafts: Vec::new(),
        }
    }
    pub(crate) fn alloc_id(&mut self, prefix: &str, slug: &str, sl: usize) -> String {
        let b = format!("{}::{prefix}#{slug}", self.qfile);
        if self.used_ids.insert(b.clone()) {
            b
        } else {
            let d = format!("{b}-L{sl}");
            self.used_ids.insert(d.clone());
            d
        }
    }
    fn visit_tpl_el(&mut self, el: &TplEl, depth: usize, locals: &HashSet<String>) {
        let (sp, cl) = (el.lines, extend_vfor_locals(&el.attrs, locals));
        let Some(kind) = classify_ui_tag(&el.tag, &el.attrs, depth) else {
            for ch in &el.children {
                self.visit_tpl_el(ch, depth + 1, &cl);
            }
            return;
        };
        let (prefix, slug, detail) = describe_ui_tag(kind, &el.attrs, sp.0);
        let rid = self.alloc_id(prefix, &slug, sp.0);
        let short = rid
            .split_once("::")
            .map_or(rid.as_str(), |(_, s)| s)
            .to_string();
        self.skel.ui_outline.push(sk(short.clone(), sp, detail));
        let mut d = RegionDraft {
            region_id: rid,
            kind: Some(kind),
            label: short,
            span: sp,
            fingerprint: ast_merkle_hash(&tpl_to_hash(el)),
            ..Default::default()
        };
        let is_giant_root_modal =
            depth == 1 && kind == RegionKind::UiModal && sp.1.saturating_sub(sp.0) > 120;
        let atomic = !is_giant_root_modal
            && matches!(
                kind,
                RegionKind::UiModal | RegionKind::UiForm | RegionKind::UiTable
            );
        self.collect_tpl_usage(el, locals, atomic, &mut d);
        self.drafts.push(d);
        if !atomic {
            for ch in &el.children {
                self.visit_tpl_el(ch, depth + 1, &cl);
            }
        }
    }
    fn collect_tpl_usage(
        &self,
        el: &TplEl,
        locals: &HashSet<String>,
        atomic: bool,
        d: &mut RegionDraft,
    ) {
        let cl = extend_vfor_locals(&el.attrs, locals);
        if is_form_item_tag(&el.tag) {
            if let Some(f) = find_attr(&el.attrs, &["prop", "name", "field", "path"]) {
                d.form_fields.insert(f);
            }
        } else if is_table_col_tag(&el.tag) {
            if let Some(c) = find_attr(&el.attrs, &["prop", "data-index", "dataindex", "field"]) {
                d.table_columns.insert(c);
            }
        }
        for at in &el.attrs {
            let Some(val) = at.v.as_deref().map(str::trim).filter(|s| !s.is_empty()) else {
                continue;
            };
            if at.k == "class" || at.k == "className" {
                for cls in val.split_whitespace() {
                    d.css_classes.insert(format!(".{cls}"));
                }
            } else if at.k == "v-for" {
                if let Some((_, rhs)) = val.split_once(" in ").or_else(|| val.split_once(" of ")) {
                    self.parse_js_snippet(rhs, false, false, locals, d);
                }
            } else if at.k == "v-model" || at.k.starts_with("v-model:") {
                self.parse_js_snippet(val, true, false, &cl, d);
            } else if at.is_expr {
                self.parse_js_snippet(val, false, at.is_event, &cl, d);
            }
        }
        for m in &el.mustaches {
            self.parse_js_snippet(m, false, false, &cl, d);
        }
        for ch in &el.children {
            if atomic || classify_ui_tag(&ch.tag, &ch.attrs, 2).is_none() {
                self.collect_tpl_usage(ch, &cl, atomic, d);
            }
        }
    }
    pub(crate) fn parse_js_snippet(
        &self,
        code: &str,
        is_vmodel: bool,
        is_event: bool,
        locals: &HashSet<String>,
        d: &mut RegionDraft,
    ) {
        let alloc = Allocator::default();
        let wrapped = if code.trim_start().starts_with('{') {
            format!("({code})")
        } else {
            code.to_string()
        };
        let ret = Parser::new(&alloc, &wrapped, SourceType::ts()).parse();
        if is_event && ret.program.body.len() == 1 {
            if let Statement::ExpressionStatement(es) = &ret.program.body[0] {
                if let Expression::Identifier(id) = es.expression.get_inner_expression() {
                    if !is_builtin_ident(id.name.as_str()) && !locals.contains(id.name.as_str()) {
                        d.raw_calls.insert(id.name.to_string());
                        return;
                    }
                }
            }
        }
        let mut vis = ExprVisitor {
            bld: self,
            locals: locals.clone(),
            d,
        };
        if is_vmodel {
            if let Some(Statement::ExpressionStatement(es)) = ret.program.body.first() {
                if let Some(p) = vis.var_path(&es.expression) {
                    vis.d.reads.insert(p.clone());
                    vis.d.writes.insert(p);
                    return;
                }
            }
        }
        for s in &ret.program.body {
            vis.visit_stmt(s);
        }
    }

    pub(crate) fn finalize<'a>(
        self,
        nodes: impl Iterator<Item = &'a NodeRow>,
    ) -> Vec<PageRegionRow> {
        let (call_nodes, sym_to_rid): (Vec<&NodeRow>, HashMap<String, String>) = (
            nodes.filter(|n| n.kind != NodeKind::File).collect(),
            self.drafts
                .iter()
                .filter(|d| {
                    matches!(
                        d.kind,
                        Some(RegionKind::HandlerFn | RegionKind::ComputedWatch)
                    )
                })
                .filter_map(|d| {
                    d.region_id
                        .rsplit_once('#')
                        .map(|(_, s)| (s.to_string(), d.region_id.clone()))
                })
                .collect(),
        );
        let mut out = vec![PageRegionRow {
            region_id: format!("{}::#skeleton", self.qfile),
            file: self.qfile.clone(),
            region_kind: RegionKind::PageSkeleton,
            label: "Page Structural Skeleton".into(),
            start_line: 1,
            end_line: self.total_lines,
            platform_tag: "*".into(),
            reads_vars_json: "[]".into(),
            writes_vars_json: "[]".into(),
            calls_nodes_json: "[]".into(),
            meta_json: serde_json::to_string(&self.skel).unwrap_or_else(|_| "{}".into()),
            ast_fingerprint: ast_merkle_hash(&AstHashNode::new(
                "PageSkeleton",
                Some(self.qfile.clone()),
                vec![],
            )),
        }];
        for mut d in self.drafts {
            let mut calls = BTreeSet::new();
            for rc in &d.raw_calls {
                if let Some(sv) = self.setter_map.get(rc) {
                    d.writes.insert(sv.clone());
                }
                if let Some(rid) = sym_to_rid.get(rc) {
                    if *rid != d.region_id {
                        calls.insert(rid.clone());
                    }
                }
            }
            for rr in d.reads.clone() {
                if let Some(rid) = sym_to_rid.get(&rr) {
                    if *rid != d.region_id {
                        calls.insert(rid.clone());
                    }
                }
            }
            for cn in &call_nodes {
                if cn.start_line >= d.span.0 && cn.end_line <= d.span.1 {
                    calls.insert(cn.node_id.clone());
                }
            }
            let mut meta = serde_json::Map::new();
            for (k, set) in [
                ("form_fields", &d.form_fields),
                ("table_columns", &d.table_columns),
                ("css_classes", &d.css_classes),
            ] {
                if !set.is_empty() {
                    meta.insert(k.into(), json!(set));
                }
            }
            if d.dynamic_assign_alias {
                meta.insert("dynamic_assign_alias".into(), json!(true));
            }
            out.push(PageRegionRow {
                region_id: d.region_id,
                file: self.qfile.clone(),
                region_kind: d.kind.unwrap_or(RegionKind::UiSection),
                label: d.label,
                start_line: d.span.0,
                end_line: d.span.1,
                platform_tag: "*".into(),
                reads_vars_json: serde_json::to_string(&d.reads).unwrap_or_else(|_| "[]".into()),
                writes_vars_json: serde_json::to_string(&d.writes).unwrap_or_else(|_| "[]".into()),
                calls_nodes_json: serde_json::to_string(&calls).unwrap_or_else(|_| "[]".into()),
                meta_json: serde_json::Value::Object(meta).to_string(),
                ast_fingerprint: d.fingerprint,
            });
        }
        out
    }
}
