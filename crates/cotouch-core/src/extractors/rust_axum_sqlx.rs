use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs,
    path::Path,
};

use serde_json::{json, Value};
use syn::{visit::Visit, Expr, ImplItem, Item, ItemFn, Lit, Pat};

use crate::extractors::rust_tauri::{fn_span_range, path_str, push_edge};
use crate::extractors::{
    is_external_url, is_minified, normalize_disk_path, rel_under_root, RepoContext, PRUNE_ALWAYS,
};
use crate::{
    schema::{
        Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
    },
    Result,
};

mod openapi;
mod proto;
mod router;
pub(crate) mod sql_ast;
mod sql_migrations;

use openapi::ingest_openapi_file;
use proto::ingest_proto_file;
use router::{
    emit_route, eval_fn_routers, parse_actix_route_attrs, parse_handler_sig, ActixScopeVisitor,
};
use sql_ast::analyze_sql_query;
use sql_migrations::{ingest_sqlx_query_file, replay_sql_migrations, InlineSqlxVisitor};

pub(super) const HTTP_VERBS: &[&str] = &[
    "get", "post", "put", "delete", "patch", "head", "options", "trace",
];
#[derive(Clone, Default)]
pub(super) struct HandlerSig {
    pub(super) body_accepts: Vec<String>,
    pub(super) path_accepts: Vec<String>,
    pub(super) returns: Vec<String>,
    pub(super) untyped_body: bool,
    pub(super) lines: (usize, usize),
}
#[derive(Clone)]
pub(super) struct RawRoute {
    pub(super) path: String,
    pub(super) method: String,
    pub(super) handler: Option<String>,
    pub(super) lines: (usize, usize),
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn extract_axum_actix_and_inline_sqlx(
    file: &syn::File,
    qfile: &str,
    file_id: &str,
    known_enums: &HashSet<String>,
    tauri_cmds: &HashSet<String>,
    sqlx_in_scope: bool,
    unit: &mut ExtractedUnit,
    handler_endpoints: &mut HashMap<String, Vec<String>>,
) {
    let (mut nodes, mut edges, mut all_fns, mut impl_blocks) =
        (BTreeMap::new(), BTreeMap::new(), Vec::new(), Vec::new());
    collect_fns(&file.items, &mut all_fns, &mut impl_blocks);
    let sigs: HashMap<String, HandlerSig> = all_fns
        .iter()
        .map(|f| (f.sig.ident.to_string(), parse_handler_sig(f)))
        .collect();
    let (mut scope_mounts, mut actix_inline, mut fn_routers, mut nested_fns) =
        (HashMap::new(), Vec::new(), HashMap::new(), HashSet::new());
    for f in &all_fns {
        ActixScopeVisitor {
            mounts: &mut scope_mounts,
            routes: &mut actix_inline,
        }
        .visit_block(&f.block);
    }
    for f in &all_fns {
        let (fn_name, lines) = (f.sig.ident.to_string(), fn_span_range(f));
        for (verb, ap) in parse_actix_route_attrs(&f.attrs) {
            for p in scope_mounts.get(&fn_name).map_or_else(
                || vec![ap.clone()],
                |ps| ps.iter().map(|pr| join_paths(pr, &ap)).collect(),
            ) {
                emit_route(
                    &p,
                    &verb,
                    Some(&fn_name),
                    lines,
                    qfile,
                    &sigs,
                    known_enums,
                    &mut nodes,
                    &mut edges,
                    handler_endpoints,
                );
            }
        }
    }
    for _ in 0..2 {
        for f in &all_fns {
            let routes = eval_fn_routers(f, &fn_routers, &mut nested_fns);
            if !routes.is_empty() {
                fn_routers.insert(f.sig.ident.to_string(), routes);
            }
        }
    }
    for r in actix_inline.iter().chain(
        fn_routers
            .iter()
            .filter(|(k, _)| !nested_fns.contains(*k))
            .flat_map(|(_, v)| v.iter()),
    ) {
        emit_route(
            &r.path,
            &r.method,
            r.handler.as_deref(),
            r.lines,
            qfile,
            &sigs,
            known_enums,
            &mut nodes,
            &mut edges,
            handler_endpoints,
        );
    }
    for f in &all_fns {
        let fname = f.sig.ident.to_string();
        let owners = if tauri_cmds.contains(&fname) {
            vec![format!("tauri_cmd:{fname}")]
        } else {
            handler_endpoints
                .get(&fname)
                .cloned()
                .unwrap_or_else(|| vec![file_id.to_string()])
        };
        emit_block_sqlx(&f.block, sqlx_in_scope, &owners, qfile, &mut edges);
    }
    for blk in impl_blocks {
        emit_block_sqlx(
            blk,
            sqlx_in_scope,
            &[file_id.to_string()],
            qfile,
            &mut edges,
        );
    }
    unit.nodes.extend(nodes.into_values());
    unit.edges.extend(edges.into_values());
}
fn emit_block_sqlx(
    blk: &syn::Block,
    sqlx_in_scope: bool,
    owners: &[String],
    qfile: &str,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let mut vis = InlineSqlxVisitor {
        sqlx_in_scope,
        queries: Vec::new(),
    };
    vis.visit_block(blk);
    for (sql, line) in vis.queries {
        let info = analyze_sql_query(&sql, None);
        for o in owners {
            for (set, rel) in [
                (&info.reads, EdgeRelation::ReadsTable),
                (&info.writes, EdgeRelation::WritesTable),
            ] {
                for t in set {
                    push_edge(edges, o, &format!("table:{t}"), rel, qfile, line, json!({}));
                }
            }
        }
    }
}
fn collect_fns<'a>(
    items: &'a [Item],
    out: &mut Vec<&'a ItemFn>,
    impl_blks: &mut Vec<&'a syn::Block>,
) {
    for item in items {
        match item {
            Item::Fn(f) => out.push(f),
            Item::Impl(imp) => {
                for it in &imp.items {
                    if let ImplItem::Fn(m) = it {
                        impl_blks.push(&m.block);
                    }
                }
            }
            Item::Mod(m) => {
                if let Some((_, sub)) = &m.content {
                    collect_fns(sub, out, impl_blks);
                }
            }
            _ => {}
        }
    }
}

pub fn ingest_rust_sqlx_and_passive_contracts(ctx: &RepoContext<'_>) -> Result<ExtractedUnit> {
    let (norm_root, mut files) = (normalize_disk_path(ctx.repo_root), Vec::new());
    if norm_root.is_dir() {
        walk_repo_files(&norm_root, &norm_root, &mut files)?;
    }
    files.sort();
    let (mut migs, mut sqlxs, mut openapis, mut protos, mut nodes, mut edges) = (
        Vec::new(),
        Vec::new(),
        Vec::new(),
        Vec::new(),
        BTreeMap::new(),
        BTreeMap::new(),
    );
    for rel in files {
        let lower = rel.to_ascii_lowercase();
        let fname = lower.rsplit('/').next().unwrap_or(&lower);
        if lower.ends_with(".sql")
            && lower.split('/').any(|s| s == "migrations")
            && !lower.ends_with(".down.sql")
        {
            migs.push(rel);
        } else if (lower.starts_with(".sqlx/") || lower.contains("/.sqlx/"))
            && fname.starts_with("query-")
            && fname.ends_with(".json")
        {
            sqlxs.push(rel);
        } else if matches!(
            fname,
            "openapi.json"
                | "openapi.yaml"
                | "openapi.yml"
                | "swagger.json"
                | "swagger.yaml"
                | "swagger.yml"
        ) || [
            ".openapi.json",
            ".openapi.yaml",
            ".openapi.yml",
            ".swagger.json",
            ".swagger.yaml",
            ".swagger.yml",
        ]
        .iter()
        .any(|s| fname.ends_with(s))
        {
            openapis.push(rel);
        } else if fname.ends_with(".proto") {
            protos.push(rel);
        }
    }
    let (tables, dropped_tables) = replay_sql_migrations(ctx, &norm_root, &migs, &mut nodes);
    for rel in &sqlxs {
        ingest_sqlx_query_file(
            ctx,
            &norm_root,
            rel,
            &tables,
            &dropped_tables,
            &mut nodes,
            &mut edges,
        );
    }
    for rel in &openapis {
        ingest_openapi_file(ctx, &norm_root, rel, &mut nodes, &mut edges);
    }
    for rel in &protos {
        ingest_proto_file(ctx, &norm_root, rel, &mut nodes, &mut edges);
    }
    Ok(ExtractedUnit {
        nodes: nodes.into_values().collect(),
        edges: edges.into_values().collect(),
        regions: Vec::new(),
    })
}
fn walk_repo_files(root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for e in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fnm) = (e.file_type(), e.file_name()) else {
            continue;
        };
        let Some(ns) = fnm
            .to_str()
            .filter(|ns| !ft.is_symlink() && !PRUNE_ALWAYS.contains(ns))
        else {
            continue;
        };
        if ft.is_dir() && (ns == ".sqlx" || !ns.starts_with('.')) {
            walk_repo_files(root, &e.path(), out)?;
        } else if ft.is_file() && !ns.starts_with('.') && !ns.starts_with("~$") && !is_minified(ns)
        {
            if let Some(rel) = rel_under_root(&normalize_disk_path(&e.path()), root) {
                out.push(rel);
            }
        }
    }
    Ok(())
}

pub(super) fn make_node(
    id: String,
    qfile: &str,
    kind: NodeKind,
    role: NodeRole,
    name: String,
    (sl, el): (usize, usize),
    prov: Provenance,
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
        provenance: prov,
        confidence: Confidence::Exact,
        meta_json: meta.to_string(),
    }
}

pub(super) fn pat_ident(p: &Pat) -> Option<String> {
    match p {
        Pat::Ident(pi) => Some(pi.ident.to_string()),
        Pat::Type(pt) => pat_ident(&pt.pat),
        Pat::Paren(pp) => pat_ident(&pp.pat),
        Pat::Reference(pr) => pat_ident(&pr.pat),
        _ => None,
    }
}
pub(super) fn expr_str_lit(e: &Expr) -> Option<String> {
    match e {
        Expr::Lit(el) => match &el.lit {
            Lit::Str(ls) => Some(ls.value()),
            _ => None,
        },
        _ => None,
    }
}
pub(super) fn expr_path_str(e: &Expr) -> Option<String> {
    match e {
        Expr::Path(ep) => Some(path_str(&ep.path)),
        _ => None,
    }
}
pub(super) fn expr_last_ident(e: &Expr) -> Option<String> {
    match e {
        Expr::Path(ep) => ep.path.segments.last().map(|s| s.ident.to_string()),
        _ => None,
    }
}
pub(super) fn join_paths(prefix: &str, sub: &str) -> String {
    if is_external_url(sub) {
        return sub.to_string();
    }
    let (p, s) = (prefix.trim_end_matches('/'), sub.trim_start_matches('/'));
    if s.is_empty() {
        if p.is_empty() {
            "/".into()
        } else {
            p.into()
        }
    } else {
        format!("{p}/{s}")
    }
}
