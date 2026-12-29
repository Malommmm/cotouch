use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    sync::Arc,
};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::Span;
use serde_json::{json, Value};

use crate::extractors::ts_resolver::StoreSpec;
use crate::extractors::{
    classify_ts_role, is_test_file, is_ts_js_ext, source_type_for_path, LanguageExtractor,
    LineIndex, RepoContext, TsModuleResolver,
};
use crate::{
    schema::{
        Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
    },
    Result,
};

mod calls;
mod dto;
mod stores;
mod visitor;

pub(crate) use dto::{
    collect_program_dtos, expr_to_url_string, extract_perm_codes, key_str, match_axios_create,
    obj_prop, stmt_decl, template_to_raw_url,
};
use dto::{extract_json_stringify_obj, extract_object_keys_info, obj_str};
pub(crate) use stores::match_store_def;

fn store_meta(hook: &str, st_keys: &[String], spec: &StoreSpec) -> Value {
    let mut meta = json!({
        "hook": hook,
        "state": st_keys,
        "actions": spec.actions,
        "members": spec.members,
    });
    if spec.members_incomplete {
        meta["members_incomplete"] = json!(true);
    }
    meta
}

pub(crate) fn merge_store_edge_meta(
    existing_json: &str,
    used: &[String],
    patched: &[String],
    is_bypass: bool,
) -> String {
    let mut map = serde_json::from_str::<Value>(existing_json)
        .ok()
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    let merge_arr = |m: &mut serde_json::Map<String, Value>, key: &str, extra: &[String]| {
        let mut set: BTreeSet<String> = m
            .get(key)
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .map(String::from)
            .collect();
        set.extend(extra.iter().filter(|s| !s.is_empty()).cloned());
        if !set.is_empty() {
            m.insert(key.into(), json!(set));
        }
    };
    merge_arr(&mut map, "used_members", used);
    merge_arr(&mut map, "patched_keys", patched);
    if is_bypass
        || map
            .get("is_bypass_mutator")
            .and_then(Value::as_bool)
            .unwrap_or(false)
    {
        map.insert("is_bypass_mutator".into(), json!(true));
    }
    Value::Object(map).to_string()
}

pub struct TsContractsExtractor {
    resolver: Arc<TsModuleResolver>,
}
impl TsContractsExtractor {
    pub fn new(resolver: Arc<TsModuleResolver>) -> Self {
        Self { resolver }
    }
    pub fn extract_script_block(
        &self,
        ctx: &RepoContext<'_>,
        rel_path: &str,
        script_src: &str,
        line_offset: usize,
        platform_tag: &str,
    ) -> Result<ExtractedUnit> {
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, script_src, source_type_for_path(rel_path)).parse();
        let (lines, qfile, file_role, is_test) = (
            LineIndex::new(script_src, line_offset),
            ctx.qualify_file(rel_path),
            classify_ts_role(rel_path, ctx.is_node_server_pkg),
            is_test_file(rel_path),
        );
        let (prog_end, file_id) = (
            (1 + line_offset).max(lines.span_lines(ret.program.span).1),
            format!("file:{qfile}"),
        );
        let mut w = FileExtractCtx {
            extractor: self,
            ctx,
            rel_path,
            qfile: qfile.clone(),
            platform_tag,
            file_role,
            is_test,
            lines,
            st: ScopeState {
                tauri_idents: HashSet::from(["invoke".to_string()]),
                ..Default::default()
            },
        };
        w.add_node(
            file_id.clone(),
            NodeKind::File,
            file_role,
            rel_path.rsplit('/').next().unwrap_or(rel_path).into(),
            (1 + line_offset, prog_end),
            json!({}),
        );
        w.collect_top_level(&ret.program);
        w.visit_stmts(&ret.program.body, &file_id);
        if is_test {
            if w.st.test_ids.is_empty() {
                let tid = format!("test:{qfile}");
                w.add_node(
                    tid.clone(),
                    NodeKind::TestCase,
                    NodeRole::TestSuite,
                    qfile.clone(),
                    (1 + line_offset, 1 + line_offset),
                    json!({}),
                );
                w.st.test_ids.push(tid);
            }
            let targets: BTreeSet<String> =
                w.st.imports
                    .values()
                    .filter_map(|(sp, sy)| self.resolver.resolve_import_symbol(rel_path, sp, sy))
                    .filter(|(tf, _)| tf != rel_path)
                    .map(|(tf, _)| ctx.qualify_file(&tf))
                    .collect();
            for tid in w.st.test_ids.clone() {
                for tq in &targets {
                    w.push_edge(
                        &tid,
                        &format!("file:{tq}"),
                        EdgeRelation::TestsTarget,
                        1 + line_offset,
                        json!({ "target_file": tq }),
                    );
                }
            }
        }
        Ok(ExtractedUnit {
            nodes: w.st.nodes.into_values().collect(),
            edges: w.st.edges.into_values().collect(),
            regions: Vec::new(),
        })
    }
}
impl LanguageExtractor for TsContractsExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        is_ts_js_ext(rel_path, true)
    }
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let mut unit = self.extract_script_block(ctx, rel_path, src, 0, "*")?;
        crate::extractors::uniapp::apply_platform_tags(src, &mut unit);
        Ok(unit)
    }
}
#[derive(Default)]
pub(super) struct ScopeState {
    imports: HashMap<String, (String, String)>,
    tauri_idents: HashSet<String>,
    local_axios: HashMap<String, Option<String>>,
    local_stores: HashMap<String, StoreSpec>,
    router_prefixes: HashMap<String, String>,
    local_obj_keys: HashMap<String, (Vec<String>, bool)>,
    store_vars: HashMap<String, String>,
    store_action_vars: HashMap<String, (String, String)>,
    store_ref_vars: HashMap<String, (String, String)>,
    nodes: BTreeMap<String, NodeRow>,
    edges: BTreeMap<(String, String, EdgeRelation), EdgeRow>,
    test_ids: Vec<String>,
}
pub(super) struct FileExtractCtx<'a> {
    extractor: &'a TsContractsExtractor,
    ctx: &'a RepoContext<'a>,
    rel_path: &'a str,
    qfile: String,
    platform_tag: &'a str,
    file_role: NodeRole,
    is_test: bool,
    lines: LineIndex,
    st: ScopeState,
}

impl<'a> FileExtractCtx<'a> {
    pub(super) fn add_node(
        &mut self,
        id: String,
        kind: NodeKind,
        role: NodeRole,
        name: String,
        (sl, el): (usize, usize),
        meta: Value,
    ) {
        self.st.nodes.insert(
            id.clone(),
            NodeRow {
                node_id: id,
                file: self.qfile.clone(),
                kind,
                role,
                name,
                start_line: sl,
                end_line: el,
                platform_tag: self.platform_tag.to_string(),
                provenance: Provenance::Oxc,
                confidence: Confidence::Exact,
                meta_json: meta.to_string(),
            },
        );
    }
    pub(super) fn push_edge(
        &mut self,
        src: &str,
        dst: &str,
        rel: EdgeRelation,
        line: usize,
        meta: Value,
    ) {
        self.st.edges.insert(
            (src.to_string(), dst.to_string(), rel),
            EdgeRow {
                src_id: src.to_string(),
                dst_id: dst.to_string(),
                relation: rel,
                confidence: Confidence::Exact,
                evidence: format!("{}:{line}", self.qfile),
                meta_json: meta.to_string(),
            },
        );
    }
    pub(super) fn push_store_edge(
        &mut self,
        src: &str,
        dst: &str,
        rel: EdgeRelation,
        line: usize,
        used: &[String],
        patched: &[String],
        is_bypass: bool,
    ) {
        let key = (src.to_string(), dst.to_string(), rel);
        if let Some(row) = self.st.edges.get_mut(&key) {
            row.meta_json = merge_store_edge_meta(&row.meta_json, used, patched, is_bypass);
        } else {
            self.st.edges.insert(
                key,
                EdgeRow {
                    src_id: src.to_string(),
                    dst_id: dst.to_string(),
                    relation: rel,
                    confidence: Confidence::Exact,
                    evidence: format!("{}:{line}", self.qfile),
                    meta_json: merge_store_edge_meta("{}", used, patched, is_bypass),
                },
            );
        }
    }
    pub(super) fn emit_perm_code(&mut self, anchor: &str, code: &str, line: usize, source: &str) {
        let pid = format!("perm:{code}");
        self.add_node(
            pid.clone(),
            NodeKind::PermCode,
            NodeRole::ChannelKey,
            code.to_string(),
            (line, line),
            json!({ "source": source, "code": code }),
        );
        self.push_edge(
            anchor,
            &pid,
            EdgeRelation::GuardsAuth,
            line,
            json!({ "source": source, "code": code }),
        );
    }
    pub(super) fn emit_reexport(&mut self, spec: Option<&str>, span: Span) {
        if let Some(t) = spec.and_then(|s| self.extractor.resolver.resolve_import(self.rel_path, s))
        {
            self.push_edge(
                &format!("file:{}", self.qfile),
                &format!("file:{}", self.ctx.qualify_file(&t)),
                EdgeRelation::ReExports,
                self.lines.span_lines(span).0,
                json!({}),
            );
        }
    }
    pub(super) fn collect_top_level(&mut self, program: &Program<'_>) {
        for stmt in &program.body {
            match stmt {
                Statement::ImportDeclaration(imp) => {
                    if let Some(src) = imp.source.value.as_str() {
                        for sp in imp.specifiers.iter().flatten() {
                            let (loc, imp_n) = match sp {
                                ImportDeclarationSpecifier::ImportSpecifier(s) => {
                                    (s.local.name.to_string(), s.imported.name().to_string())
                                }
                                ImportDeclarationSpecifier::ImportDefaultSpecifier(s) => {
                                    (s.local.name.to_string(), "default".into())
                                }
                                ImportDeclarationSpecifier::ImportNamespaceSpecifier(s) => {
                                    (s.local.name.to_string(), "*".into())
                                }
                            };
                            if src == "axios" && matches!(imp_n.as_str(), "default" | "*") {
                                self.st.local_axios.insert(loc.clone(), None);
                            }
                            if src.starts_with("@tauri-apps/api") && imp_n == "invoke" {
                                self.st.tauri_idents.insert(loc.clone());
                            } else if loc == "invoke" && !src.starts_with("@tauri-apps/api") {
                                self.st.tauri_idents.remove("invoke");
                            }
                            self.st.imports.insert(loc, (src.to_string(), imp_n));
                        }
                    }
                }
                Statement::ExportAllDeclaration(ea) => {
                    self.emit_reexport(ea.source.value.as_str(), ea.span)
                }
                Statement::ExportFromDeclaration(ef) => {
                    self.emit_reexport(ef.source.value.as_str(), ef.span)
                }
                Statement::ExportDefaultDeclaration(ed) => {
                    if let Some(Expression::CallExpression(call)) = ed
                        .declaration
                        .as_expression()
                        .map(Expression::get_inner_expression)
                    {
                        if let Some((spec, st_keys)) = match_store_def("default", call) {
                            let meta = store_meta("default", &st_keys, &spec);
                            self.add_node(
                                spec.store_node_id.clone(),
                                NodeKind::Store,
                                NodeRole::FeStore,
                                "default".into(),
                                self.lines.span_lines(ed.span),
                                meta,
                            );
                            self.st.local_stores.insert("default".into(), spec);
                        }
                    }
                }
                _ => match stmt_decl(stmt).map(|(d, _)| d) {
                    Some(Declaration::TSEnumDeclaration(e)) => {
                        let members: Vec<_> = e
                            .body
                            .members
                            .iter()
                            .filter_map(|m| match &m.id {
                                TSEnumMemberName::Identifier(id) => Some(id.name.to_string()),
                                TSEnumMemberName::String(s)
                                | TSEnumMemberName::ComputedString(s) => {
                                    s.value.as_str().map(String::from)
                                }
                                _ => None,
                            })
                            .collect();
                        self.add_node(
                            format!("enum:{}", e.id.name),
                            NodeKind::EnumType,
                            NodeRole::EnumDef,
                            e.id.name.to_string(),
                            self.lines.span_lines(e.span),
                            json!({ "members": members }),
                        );
                    }
                    Some(Declaration::VariableDeclaration(vd)) => {
                        for d in &vd.declarations {
                            let (Some(vn), Some(init)) = (
                                d.id.get_identifier_name().map(|s| s.to_string()),
                                d.init.as_ref().map(Expression::get_inner_expression),
                            ) else {
                                continue;
                            };
                            match init {
                                Expression::ObjectExpression(obj) => {
                                    self.st
                                        .local_obj_keys
                                        .insert(vn, extract_object_keys_info(obj));
                                }
                                Expression::NewExpression(ne) => {
                                    if let Some(Expression::ObjectExpression(obj)) = ne
                                        .arguments
                                        .first()
                                        .and_then(Argument::as_expression)
                                        .map(Expression::get_inner_expression)
                                    {
                                        if let Some(p) = obj_str(obj, "prefix") {
                                            self.st.router_prefixes.insert(vn, p);
                                        }
                                    }
                                }
                                Expression::CallExpression(call) => {
                                    if let Some(kv) = extract_json_stringify_obj(call) {
                                        self.st.local_obj_keys.insert(vn, kv);
                                    } else if let Some(base) =
                                        match_axios_create(call, self.extractor.resolver.env_vars())
                                    {
                                        self.st.local_axios.insert(vn, base);
                                    } else if let Some((spec, st_keys)) = match_store_def(&vn, call)
                                    {
                                        let meta = store_meta(&vn, &st_keys, &spec);
                                        self.add_node(
                                            spec.store_node_id.clone(),
                                            NodeKind::Store,
                                            NodeRole::FeStore,
                                            vn.clone(),
                                            self.lines.span_lines(d.span),
                                            meta,
                                        );
                                        self.st.local_stores.insert(vn, spec);
                                    }
                                }
                                _ => {}
                            }
                        }
                    }
                    _ => {}
                },
            }
        }
        for (name, span, fmap) in collect_program_dtos(program, &|n| {
            let (sp, im) = self.st.imports.get(n)?;
            self.extractor.resolver.lookup_dto_fields(
                &self.extractor.resolver.resolve_import(self.rel_path, sp)?,
                im,
            )
        }) {
            self.add_node(
                format!("type:{name}"),
                NodeKind::TypeContract,
                NodeRole::Dto,
                name,
                self.lines.span_lines(span),
                json!({ "fields": fmap.keys().collect::<Vec<_>>(), "field_types": fmap }),
            );
        }
    }
}
