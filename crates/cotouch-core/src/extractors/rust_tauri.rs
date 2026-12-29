use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    path::Path,
};

use serde_json::{json, Value};
use syn::{
    visit::{self, Visit},
    Expr, Item, ItemFn, UseTree,
};

use crate::extractors::rust_axum_sqlx::extract_axum_actix_and_inline_sqlx;
use crate::extractors::{
    is_minified, normalize_disk_path, rel_under_root, LanguageExtractor, RepoContext,
};
use crate::{
    schema::{
        Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
    },
    Result,
};

mod discovery;
mod dto_tauri;
mod types;

pub use discovery::discover_rust_crate_roots;
use dto_tauri::{
    extract_enum_dto, extract_struct_dto, extract_tauri_cmd, find_tauri_cmd_attr, is_test_fn,
    should_extract_dto,
};
use types::classify_rs_role;
pub(crate) use types::{
    collect_custom_type_names, collect_return_dto_names, dto_node_id, fn_span_range, path_str,
    push_edge, span_range,
};

const IGNORED_TEST_CALLEES: &[&str] = &[
    "unwrap",
    "expect",
    "ok",
    "err",
    "some",
    "none",
    "clone",
    "to_string",
    "to_owned",
    "into",
    "from",
    "default",
    "new",
    "as_str",
    "as_bytes",
    "len",
    "is_empty",
    "iter",
    "collect",
    "map",
    "and_then",
    "unwrap_or",
    "unwrap_or_default",
    "assert",
    "assert_eq",
    "assert_ne",
    "panic",
    "todo",
    "unimplemented",
];

#[derive(Debug, Clone, Copy, Default)]
pub struct RustTauriExtractor;
impl RustTauriExtractor {
    pub fn new() -> Self {
        Self
    }
}
impl LanguageExtractor for RustTauriExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        let l = rel_path.to_ascii_lowercase();
        l.ends_with(".rs") && !is_minified(&l)
    }
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let (qfile, file_role, lcnt) = (
            ctx.qualify_file(rel_path),
            classify_rs_role(rel_path),
            src.lines().count().max(1),
        );
        let (file_id, fname) = (
            format!("file:{qfile}"),
            rel_path
                .rsplit(['/', '\\'])
                .next()
                .unwrap_or(rel_path)
                .to_string(),
        );
        let (mut nodes, mut edges) = (BTreeMap::new(), BTreeMap::new());
        let Ok(ast) = syn::parse_file(src) else {
            nodes.insert(
                file_id.clone(),
                make_syn_node(
                    file_id,
                    &qfile,
                    NodeKind::File,
                    file_role,
                    fname,
                    (1, lcnt),
                    Confidence::BlindSpot,
                    json!({"parse_error": true}),
                ),
            );
            return Ok(ExtractedUnit {
                nodes: nodes.into_values().collect(),
                edges: Vec::new(),
                regions: Vec::new(),
            });
        };
        nodes.insert(
            file_id.clone(),
            make_syn_node(
                file_id.clone(),
                &qfile,
                NodeKind::File,
                file_role,
                fname,
                (1, lcnt),
                Confidence::Exact,
                json!({}),
            ),
        );
        let (mut scope, mut fns_all, mut aux_unit, mut handler_endpoints) = (
            FileScope::default(),
            Vec::new(),
            ExtractedUnit::default(),
            HashMap::new(),
        );
        collect_scope_uses(&ast.items, &mut scope);
        collect_scope_decls(&ast.items, &mut scope);
        extract_items_pass(
            &ast.items,
            &qfile,
            file_role,
            &scope,
            &mut nodes,
            &mut edges,
            &mut fns_all,
        );
        extract_axum_actix_and_inline_sqlx(
            &ast,
            &qfile,
            &file_id,
            &scope.known_enums,
            &scope.tauri_cmds,
            scope.sqlx_in_scope,
            &mut aux_unit,
            &mut handler_endpoints,
        );
        for n in aux_unit.nodes {
            nodes.insert(n.node_id.clone(), n);
        }
        for e in aux_unit.edges {
            edges.insert((e.src_id.clone(), e.dst_id.clone(), e.relation), e);
        }
        for f in fns_all.into_iter().filter(|f| is_test_fn(f)) {
            extract_test_fn(
                f,
                ctx,
                rel_path,
                &qfile,
                &file_id,
                &scope,
                &handler_endpoints,
                &mut nodes,
                &mut edges,
            );
        }
        Ok(ExtractedUnit {
            nodes: nodes.into_values().collect(),
            edges: edges.into_values().collect(),
            regions: Vec::new(),
        })
    }
}

#[derive(Default)]
pub(super) struct FileScope {
    pub(super) tauri_in_scope: bool,
    pub(super) sqlx_in_scope: bool,
    pub(super) known_enums: HashSet<String>,
    pub(super) tauri_cmds: HashSet<String>,
    pub(super) local_fns: HashSet<String>,
    pub(super) imported_crate_mods: HashMap<String, Vec<String>>,
}
fn collect_scope_uses(items: &[Item], sc: &mut FileScope) {
    for item in items {
        match item {
            Item::Use(u) => collect_use_tree(&u.tree, &mut Vec::new(), sc),
            Item::Mod(m) => {
                if let Some((_, sub)) = &m.content {
                    collect_scope_uses(sub, sc);
                }
            }
            _ => {}
        }
    }
}
fn collect_scope_decls(items: &[Item], sc: &mut FileScope) {
    for item in items {
        match item {
            Item::Enum(e) => {
                sc.known_enums.insert(e.ident.to_string());
            }
            Item::Fn(f) => {
                let n = f.sig.ident.to_string();
                if find_tauri_cmd_attr(&f.attrs, sc.tauri_in_scope).is_some() {
                    sc.tauri_cmds.insert(n);
                } else if !is_test_fn(f) {
                    sc.local_fns.insert(n);
                }
            }
            Item::Mod(m) => {
                if let Some((_, sub)) = &m.content {
                    collect_scope_decls(sub, sc);
                }
            }
            _ => {}
        }
    }
}
fn collect_use_tree(tree: &UseTree, prefix: &mut Vec<String>, sc: &mut FileScope) {
    match tree {
        UseTree::Path(p) => {
            let id = p.ident.to_string();
            if id == "tauri" {
                sc.tauri_in_scope = true;
            } else if id == "sqlx" {
                sc.sqlx_in_scope = true;
            }
            prefix.push(id);
            collect_use_tree(&p.tree, prefix, sc);
            prefix.pop();
        }
        UseTree::Name(n) => {
            let id = n.ident.to_string();
            if id == "tauri" {
                sc.tauri_in_scope = true;
            } else if id == "sqlx" {
                sc.sqlx_in_scope = true;
            }
            if prefix.first().is_some_and(|f| f == "crate") && prefix.len() >= 2 {
                sc.imported_crate_mods.insert(id, prefix[1..].to_vec());
            }
        }
        UseTree::Rename(r) => {
            if prefix.first().is_some_and(|f| f == "crate") && prefix.len() >= 2 {
                sc.imported_crate_mods
                    .insert(r.rename.to_string(), prefix[1..].to_vec());
            }
        }
        UseTree::Group(g) => {
            for t in &g.items {
                collect_use_tree(t, prefix, sc);
            }
        }
        UseTree::Glob(_) => {}
    }
}
fn extract_items_pass<'a>(
    items: &'a [Item],
    qfile: &str,
    file_role: NodeRole,
    sc: &FileScope,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
    fns_out: &mut Vec<&'a ItemFn>,
) {
    for item in items {
        match item {
            Item::Struct(s) if should_extract_dto(&s.attrs) => {
                extract_struct_dto(s, qfile, sc, nodes, edges)
            }
            Item::Enum(e) if should_extract_dto(&e.attrs) => extract_enum_dto(e, qfile, nodes),
            Item::Fn(f) => {
                fns_out.push(f);
                if let Some(rule) = find_tauri_cmd_attr(&f.attrs, sc.tauri_in_scope) {
                    extract_tauri_cmd(f, &rule, qfile, sc, nodes, edges);
                }
            }
            Item::Macro(m) if !m.mac.path.is_ident("macro_rules") => {
                let (mname, lines) = (path_str(&m.mac.path), span_range(m));
                let nid = format!("macro:{qfile}:{mname}:L{}", lines.0);
                nodes.insert(
                    nid.clone(),
                    make_syn_node(
                        nid,
                        qfile,
                        NodeKind::MacroCall,
                        file_role,
                        mname.clone(),
                        lines,
                        Confidence::BlindSpot,
                        json!({"macro": mname, "blind_spot": true}),
                    ),
                );
            }
            Item::Mod(m) => {
                if let Some((_, sub)) = &m.content {
                    extract_items_pass(sub, qfile, file_role, sc, nodes, edges, fns_out);
                }
            }
            _ => {}
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn extract_test_fn(
    f: &ItemFn,
    ctx: &RepoContext<'_>,
    rel_path: &str,
    qfile: &str,
    file_id: &str,
    sc: &FileScope,
    handler_endpoints: &HashMap<String, Vec<String>>,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let (fn_name, lines) = (f.sig.ident.to_string(), fn_span_range(f));
    let (tid, mut collector, norm_root) = (
        format!("test:{qfile}::{fn_name}"),
        CallCollector::default(),
        normalize_disk_path(ctx.repo_root),
    );
    collector.visit_block(&f.block);
    for callee in &collector.callees {
        if IGNORED_TEST_CALLEES.contains(&callee.as_str()) {
            continue;
        }
        if sc.tauri_cmds.contains(callee) {
            push_edge(
                edges,
                &tid,
                &format!("tauri_cmd:{callee}"),
                EdgeRelation::TestsTarget,
                qfile,
                lines.0,
                json!({"symbol": callee}),
            );
        } else if let Some(eps) = handler_endpoints.get(callee) {
            for ep in eps {
                push_edge(
                    edges,
                    &tid,
                    ep,
                    EdgeRelation::TestsTarget,
                    qfile,
                    lines.0,
                    json!({"handler": callee}),
                );
            }
        } else if let Some(trel) = sc
            .imported_crate_mods
            .get(callee)
            .and_then(|m| resolve_crate_mod_file(&norm_root, rel_path, m))
        {
            push_edge(
                edges,
                &tid,
                &format!("file:{}", ctx.qualify_file(&trel)),
                EdgeRelation::TestsTarget,
                qfile,
                lines.0,
                json!({"symbol": callee}),
            );
        } else if sc.local_fns.contains(callee) {
            push_edge(
                edges,
                &tid,
                file_id,
                EdgeRelation::TestsTarget,
                qfile,
                lines.0,
                json!({"symbol": callee}),
            );
        }
    }
    nodes.insert(
        tid.clone(),
        make_syn_node(
            tid,
            qfile,
            NodeKind::TestCase,
            NodeRole::TestSuite,
            fn_name,
            lines,
            Confidence::Exact,
            json!({"called_targets": collector.callees}),
        ),
    );
}
fn resolve_crate_mod_file(norm_root: &Path, from_rel: &str, mod_segs: &[String]) -> Option<String> {
    let (base, joined) = (
        from_rel
            .rfind("/src/")
            .map_or("src", |i| &from_rel[..i + 4]),
        mod_segs.join("/"),
    );
    [
        format!("{base}/{joined}.rs"),
        format!("{base}/{joined}/mod.rs"),
    ]
    .into_iter()
    .find_map(|c| {
        let full = norm_root.join(c);
        full.is_file()
            .then(|| rel_under_root(&normalize_disk_path(&full), norm_root))
            .flatten()
    })
}
#[derive(Default)]
struct CallCollector {
    callees: BTreeSet<String>,
}
impl<'ast> Visit<'ast> for CallCollector {
    fn visit_expr_call(&mut self, i: &'ast syn::ExprCall) {
        if let Expr::Path(ep) = &*i.func {
            if let Some(seg) = ep.path.segments.last() {
                self.callees.insert(seg.ident.to_string());
            }
        }
        visit::visit_expr_call(self, i);
    }
}
pub(super) fn make_syn_node(
    id: String,
    qfile: &str,
    kind: NodeKind,
    role: NodeRole,
    name: String,
    (sl, el): (usize, usize),
    conf: Confidence,
    meta: Value,
) -> NodeRow {
    NodeRow {
        node_id: id,
        file: qfile.into(),
        kind,
        role,
        name,
        start_line: sl,
        end_line: el,
        platform_tag: "*".into(),
        provenance: Provenance::Syn,
        confidence: conf,
        meta_json: meta.to_string(),
    }
}
