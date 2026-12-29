use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::{Component, Path};
use std::sync::{Arc, Mutex};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::Span;
use serde_json::json;

use super::ts_contracts::stmt_decl;
use super::{
    canonicalize_http_path, classify_ts_role, is_ts_js_ext, read_lossy, source_type_for_path,
    LanguageExtractor, LineIndex, RepoContext, TsModuleResolver,
};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod actions;

use actions::{
    analyze_action_module, collect_server_action_defs, ActionModuleInfo, ActionRefWalker,
};

const ROUTE_METHODS: &[&str] = &["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"];

pub struct NextJsExtractor {
    resolver: Arc<TsModuleResolver>,
    action_cache: Mutex<HashMap<String, ActionModuleInfo>>,
}

impl NextJsExtractor {
    pub fn new(resolver: Arc<TsModuleResolver>) -> Self {
        Self {
            resolver,
            action_cache: Mutex::new(HashMap::new()),
        }
    }

    fn inspect_target_module(&self, repo_root: &Path, rel_path: &str) -> ActionModuleInfo {
        if let Ok(cache) = self.action_cache.lock() {
            if let Some(hit) = cache.get(rel_path) {
                return hit.clone();
            }
        }
        let info = if Path::new(rel_path)
            .components()
            .any(|c| matches!(c, Component::ParentDir))
        {
            ActionModuleInfo::default()
        } else {
            read_lossy(&repo_root.join(rel_path))
                .map(|src| analyze_action_module(rel_path, &src))
                .unwrap_or_default()
        };
        if let Ok(mut cache) = self.action_cache.lock() {
            cache.insert(rel_path.to_string(), info.clone());
        }
        info
    }
}

impl LanguageExtractor for NextJsExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        is_ts_js_ext(rel_path, false)
    }

    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, src, source_type_for_path(rel_path)).parse();
        let lines = LineIndex::new(src, 0);
        let qfile = ctx.qualify_file(rel_path);
        let file_role = classify_ts_role(rel_path, ctx.is_node_server_pkg);
        let norm_rel = rel_path.replace('\\', "/");

        let mut nodes: BTreeMap<String, NodeRow> = BTreeMap::new();
        let mut edges: BTreeMap<(String, String, EdgeRelation), EdgeRow> = BTreeMap::new();

        if let Some((canon, catch_all, opt_ca)) = nextjs_app_route_path(rel_path) {
            for (method, span) in collect_exported_route_methods(&ret.program) {
                let (sl, el) = lines.span_lines(span);
                let mut meta = json!({
                    "method": method,
                    "canonical_path": canon,
                    "framework": "nextjs",
                    "route_file": norm_rel,
                });
                if catch_all {
                    meta["catch_all"] = json!(true);
                }
                if opt_ca {
                    meta["optional_catch_all"] = json!(true);
                }
                let nid = format!("api:{method}:{canon}");
                nodes.insert(
                    nid.clone(),
                    NodeRow {
                        node_id: nid,
                        file: qfile.clone(),
                        kind: NodeKind::Endpoint,
                        role: NodeRole::Controller,
                        name: format!("{method} {canon}"),
                        start_line: sl,
                        end_line: el,
                        platform_tag: "*".into(),
                        provenance: Provenance::Oxc,
                        confidence: Confidence::Exact,
                        meta_json: meta.to_string(),
                    },
                );
            }
        }

        let (mod_info, defs) = collect_server_action_defs(&ret.program);
        for (name, span, scope) in defs {
            let (sl, el) = lines.span_lines(span);
            let nid = format!("server_action:{qfile}:{name}");
            nodes.insert(
                nid.clone(),
                NodeRow {
                    node_id: nid,
                    file: qfile.clone(),
                    kind: NodeKind::ServerAction,
                    role: NodeRole::Controller,
                    name: name.clone(),
                    start_line: sl,
                    end_line: el,
                    platform_tag: "*".into(),
                    provenance: Provenance::Oxc,
                    confidence: Confidence::Exact,
                    meta_json: json!({
                        "action_name": name,
                        "source_file": qfile,
                        "scope": scope,
                    })
                    .to_string(),
                },
            );
        }
        if let Ok(mut cache) = self.action_cache.lock() {
            cache.insert(norm_rel.clone(), mod_info);
        }

        let (named_imports, ns_imports) = collect_value_imports(&ret.program, &lines);
        let mut target_bindings: HashMap<String, (String, String, bool, usize)> = HashMap::new();
        for (local, (spec, imported, imp_line)) in &named_imports {
            let Some((trel, orig_sym)) = self
                .resolver
                .resolve_import_symbol(rel_path, spec, imported)
            else {
                continue;
            };
            if trel == norm_rel {
                continue;
            }
            let info = self.inspect_target_module(ctx.repo_root, &trel);
            if (info.file_level && !info.type_exports.contains(&orig_sym))
                || info.inline_actions.contains(&orig_sym)
            {
                target_bindings.insert(local.clone(), (trel, orig_sym, info.file_level, *imp_line));
            }
        }

        let mut ns_targets: HashMap<String, (String, ActionModuleInfo)> = HashMap::new();
        for (ns, spec) in &ns_imports {
            if let Some(trel) = self
                .resolver
                .resolve_import(rel_path, spec)
                .filter(|t| *t != norm_rel)
            {
                let info = self.inspect_target_module(ctx.repo_root, &trel);
                if info.file_level || !info.inline_actions.is_empty() {
                    ns_targets.insert(ns.clone(), (trel, info));
                }
            }
        }

        if !target_bindings.is_empty() || !ns_targets.is_empty() {
            let mut ref_lines: BTreeMap<(String, String, bool), usize> = BTreeMap::new();
            let mut walker = ActionRefWalker {
                resolver: &self.resolver,
                inspect: |p| self.inspect_target_module(ctx.repo_root, p),
                lines: &lines,
                named: &target_bindings,
                ns: &ns_targets,
                hits: &mut ref_lines,
            };
            walker.walk_stmts(&ret.program.body);
            for (trel, orig_sym, file_level, imp_line) in target_bindings.values() {
                if *file_level {
                    ref_lines
                        .entry((trel.clone(), orig_sym.clone(), true))
                        .or_insert(*imp_line);
                }
            }
            emit_action_refs(ctx, &qfile, file_role, ref_lines, &mut nodes, &mut edges);
        }

        Ok(ExtractedUnit {
            nodes: nodes.into_values().collect(),
            edges: edges.into_values().collect(),
            regions: Vec::new(),
        })
    }
}

type NamedImports = HashMap<String, (String, String, usize)>;
type NsImports = HashMap<String, String>;

fn collect_value_imports(program: &Program<'_>, lines: &LineIndex) -> (NamedImports, NsImports) {
    let (mut named, mut ns) = (HashMap::new(), HashMap::new());
    for stmt in &program.body {
        let Statement::ImportDeclaration(imp) = stmt else {
            continue;
        };
        if imp.import_kind.is_type() {
            continue;
        }
        let Some(spec) = imp.source.value.as_str() else {
            continue;
        };
        let imp_line = lines.span_lines(imp.span).0;
        for sp in imp.specifiers.iter().flatten() {
            match sp {
                ImportDeclarationSpecifier::ImportSpecifier(s) if !s.import_kind.is_type() => {
                    named.insert(
                        s.local.name.to_string(),
                        (spec.to_string(), s.imported.name().to_string(), imp_line),
                    );
                }
                ImportDeclarationSpecifier::ImportDefaultSpecifier(s) => {
                    named.insert(
                        s.local.name.to_string(),
                        (spec.to_string(), "default".into(), imp_line),
                    );
                }
                ImportDeclarationSpecifier::ImportNamespaceSpecifier(s) => {
                    ns.insert(s.local.name.to_string(), spec.to_string());
                }
                _ => {}
            }
        }
    }
    (named, ns)
}

fn emit_action_refs(
    ctx: &RepoContext<'_>,
    qfile: &str,
    file_role: NodeRole,
    ref_lines: BTreeMap<(String, String, bool), usize>,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let caller_role = match file_role {
        NodeRole::FePage | NodeRole::FeComponent | NodeRole::FeApi => file_role,
        _ => NodeRole::FeComponent,
    };
    for ((trel, orig_sym, file_level), line) in ref_lines {
        let target_qf = ctx.qualify_file(&trel);
        let dst = format!("server_action:{target_qf}:{orig_sym}");
        let cid = format!("fe_call:{qfile}:server_action:{orig_sym}:L{line}");
        let meta = json!({
            "action_name": orig_sym,
            "target_file": target_qf,
            "scope": if file_level { "file" } else { "inline" },
        });
        nodes.insert(
            cid.clone(),
            NodeRow {
                node_id: cid.clone(),
                file: qfile.to_string(),
                kind: NodeKind::FeCall,
                role: caller_role,
                name: orig_sym,
                start_line: line,
                end_line: line,
                platform_tag: "*".into(),
                provenance: Provenance::Oxc,
                confidence: Confidence::Exact,
                meta_json: meta.to_string(),
            },
        );
        edges.insert(
            (cid.clone(), dst.clone(), EdgeRelation::CallsServerAction),
            EdgeRow {
                src_id: cid,
                dst_id: dst,
                relation: EdgeRelation::CallsServerAction,
                confidence: Confidence::Exact,
                evidence: format!("{qfile}:{line}"),
                meta_json: meta.to_string(),
            },
        );
    }
}

pub fn nextjs_app_route_path(rel_path: &str) -> Option<(String, bool, bool)> {
    let norm = rel_path.replace('\\', "/");
    let segs: Vec<&str> = norm.split('/').filter(|s| !s.is_empty()).collect();
    let fname = segs.last()?.to_ascii_lowercase();
    let (stem, ext) = fname.rsplit_once('.')?;
    if stem != "route" || !matches!(ext, "ts" | "tsx" | "js" | "jsx" | "mts" | "mjs") {
        return None;
    }
    let app_idx = segs[..segs.len() - 1].iter().rposition(|s| *s == "app")?;
    let (mut kept, mut catch_all, mut opt_ca) = (Vec::new(), false, false);
    for &seg in &segs[app_idx + 1..segs.len() - 1] {
        if seg.starts_with('(') && seg.ends_with(')') && seg.len() >= 2 {
            continue;
        }
        if seg.starts_with("[[...") && seg.ends_with("]]") {
            catch_all = true;
            opt_ca = true;
        } else if seg.starts_with("[...") && seg.ends_with(']') {
            catch_all = true;
        }
        kept.push(seg);
    }
    let raw = if kept.is_empty() {
        "/".to_string()
    } else {
        format!("/{}", kept.join("/"))
    };
    Some((canonicalize_http_path(&raw), catch_all, opt_ca))
}

fn collect_exported_route_methods(program: &Program<'_>) -> Vec<(String, Span)> {
    let mut out = Vec::new();
    let mut seen = BTreeSet::new();
    let mut push = |name: &str, span: Span| {
        if ROUTE_METHODS.contains(&name) && seen.insert(name.to_string()) {
            out.push((name.to_string(), span));
        }
    };
    for stmt in &program.body {
        match stmt {
            Statement::ExportNamedDeclaration(en) if !en.export_kind.is_type() => {
                for sp in &en.specifiers {
                    if !sp.export_kind.is_type() {
                        push(sp.exported.name().as_str(), sp.span);
                    }
                }
            }
            _ => {
                if let Some((decl, true)) = stmt_decl(stmt) {
                    match decl {
                        Declaration::FunctionDeclaration(f) => {
                            if let Some(id) = &f.id {
                                push(id.name.as_str(), f.span);
                            }
                        }
                        Declaration::VariableDeclaration(vd) => {
                            for d in &vd.declarations {
                                if let Some(id) = d.id.get_identifier_name() {
                                    push(id.as_str(), d.span);
                                }
                            }
                        }
                        _ => {}
                    }
                }
            }
        }
    }
    out
}
