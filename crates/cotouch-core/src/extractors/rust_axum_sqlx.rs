use std::{collections::{BTreeMap, BTreeSet, HashMap, HashSet}, fs, path::Path};
use proc_macro2::TokenTree;
use serde_json::{json, Value};
use sqlparser::{ast::{AlterTableOperation, Expr as SqlExpr, ObjectName, ObjectType, Query, SelectItem, SetExpr, Statement, TableFactor, TableWithJoins}, dialect::{Dialect, GenericDialect, MySqlDialect, PostgreSqlDialect, SQLiteDialect}, parser::Parser as SqlParser};
use syn::{spanned::Spanned, visit::{self, Visit}, Attribute, Expr, FnArg, GenericArgument, ImplItem, Item, ItemFn, Lit, Local, Pat, PathArguments, ReturnType, Stmt, Type};
use crate::extractors::rust_tauri::{collect_custom_type_names, collect_return_dto_names, dto_node_id, fn_span_range, path_str, push_edge, span_range};
use crate::extractors::{canonicalize_http_path, is_external_url, is_minified, normalize_disk_path, read_lossy, rel_under_root, RepoContext, PRUNE_ALWAYS};
use crate::{schema::{Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance}, Result};

const HTTP_VERBS: &[&str] = &["get", "post", "put", "delete", "patch", "head", "options", "trace"];
#[derive(Clone, Default)] struct HandlerSig { body_accepts: Vec<String>, path_accepts: Vec<String>, returns: Vec<String>, untyped_body: bool }
#[derive(Clone)] struct RawRoute { path: String, method: String, handler: Option<String>, lines: (usize, usize) }

#[allow(clippy::too_many_arguments)]
pub(crate) fn extract_axum_actix_and_inline_sqlx(file: &syn::File, qfile: &str, file_id: &str, known_enums: &HashSet<String>, tauri_cmds: &HashSet<String>, sqlx_in_scope: bool, unit: &mut ExtractedUnit, handler_endpoints: &mut HashMap<String, Vec<String>>) {
    let (mut nodes, mut edges, mut all_fns, mut impl_blocks) = (BTreeMap::new(), BTreeMap::new(), Vec::new(), Vec::new());
    collect_fns(&file.items, &mut all_fns, &mut impl_blocks);
    let sigs: HashMap<String, HandlerSig> = all_fns.iter().map(|f| (f.sig.ident.to_string(), parse_handler_sig(f))).collect();
    let (mut scope_mounts, mut actix_inline, mut fn_routers, mut nested_fns) = (HashMap::new(), Vec::new(), HashMap::new(), HashSet::new());
    for f in &all_fns { ActixScopeVisitor { mounts: &mut scope_mounts, routes: &mut actix_inline }.visit_block(&f.block); }
    for f in &all_fns {
        let (fn_name, lines) = (f.sig.ident.to_string(), fn_span_range(f));
        for (verb, ap) in parse_actix_route_attrs(&f.attrs) { for p in scope_mounts.get(&fn_name).map_or_else(|| vec![ap.clone()], |ps| ps.iter().map(|pr| join_paths(pr, &ap)).collect()) { emit_route(&p, &verb, Some(&fn_name), lines, qfile, &sigs, known_enums, &mut nodes, &mut edges, handler_endpoints); } }
    }
    for _ in 0..2 { for f in &all_fns { let routes = eval_fn_routers(f, &fn_routers, &mut nested_fns); if !routes.is_empty() { fn_routers.insert(f.sig.ident.to_string(), routes); } } }
    for r in actix_inline.iter().chain(fn_routers.iter().filter(|(k, _)| !nested_fns.contains(*k)).flat_map(|(_, v)| v.iter())) { emit_route(&r.path, &r.method, r.handler.as_deref(), r.lines, qfile, &sigs, known_enums, &mut nodes, &mut edges, handler_endpoints); }
    for f in &all_fns {
        let fname = f.sig.ident.to_string();
        let owners = if tauri_cmds.contains(&fname) { vec![format!("tauri_cmd:{fname}")] } else { handler_endpoints.get(&fname).cloned().unwrap_or_else(|| vec![file_id.to_string()]) };
        emit_block_sqlx(&f.block, sqlx_in_scope, &owners, qfile, &mut edges);
    }
    for blk in impl_blocks { emit_block_sqlx(blk, sqlx_in_scope, &[file_id.to_string()], qfile, &mut edges); }
    unit.nodes.extend(nodes.into_values()); unit.edges.extend(edges.into_values());
}
fn emit_block_sqlx(blk: &syn::Block, sqlx_in_scope: bool, owners: &[String], qfile: &str, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let mut vis = InlineSqlxVisitor { sqlx_in_scope, queries: Vec::new() }; vis.visit_block(blk);
    for (sql, line) in vis.queries { let info = analyze_sql_query(&sql, None); for o in owners { for (set, rel) in [(&info.reads, EdgeRelation::ReadsTable), (&info.writes, EdgeRelation::WritesTable)] { for t in set { push_edge(edges, o, &format!("table:{t}"), rel, qfile, line, json!({})); } } } }
}
fn collect_fns<'a>(items: &'a [Item], out: &mut Vec<&'a ItemFn>, impl_blks: &mut Vec<&'a syn::Block>) {
    for item in items { match item { Item::Fn(f) => out.push(f), Item::Impl(imp) => for it in &imp.items { if let ImplItem::Fn(m) = it { impl_blks.push(&m.block); } }, Item::Mod(m) => if let Some((_, sub)) = &m.content { collect_fns(sub, out, impl_blks); }, _ => {} } }
}
fn parse_handler_sig(f: &ItemFn) -> HandlerSig {
    let mut sig = HandlerSig { returns: match &f.sig.output { ReturnType::Type(_, ty) => collect_return_dto_names(ty), ReturnType::Default => Vec::new() }, ..Default::default() };
    for arg in &f.sig.inputs { if let FnArg::Typed(pt) = arg { inspect_handler_arg(&pt.ty, &mut sig); } }
    sig
}
fn inspect_handler_arg(ty: &Type, sig: &mut HandlerSig) {
    match ty {
        Type::Reference(r) => inspect_handler_arg(&r.elem, sig), Type::Paren(p) => inspect_handler_arg(&p.elem, sig), Type::Group(g) => inspect_handler_arg(&g.elem, sig),
        Type::Path(tp) => if let Some(seg) = tp.path.segments.last() {
            let id = seg.ident.to_string();
            match id.as_str() {
                "Option" | "Result" => if let PathArguments::AngleBracketed(ab) = &seg.arguments { if let Some(GenericArgument::Type(inner)) = ab.args.first() { inspect_handler_arg(inner, sig); } },
                "Path" => if let PathArguments::AngleBracketed(ab) = &seg.arguments { for ga in &ab.args { if let GenericArgument::Type(inner) = ga { sig.path_accepts.extend(collect_custom_type_names(inner)); } } },
                "Json" | "Form" | "Query" => if let PathArguments::AngleBracketed(ab) = &seg.arguments { for ga in &ab.args { if let GenericArgument::Type(inner) = ga { if id != "Query" && is_untyped_body_inner(inner) { sig.untyped_body = true; } sig.body_accepts.extend(collect_custom_type_names(inner)); } } },
                "Bytes" | "String" | "Multipart" | "Payload" | "Body" => sig.untyped_body = true, _ => {}
            }
        }, _ => {}
    }
}
fn is_untyped_body_inner(ty: &Type) -> bool {
    match ty {
        Type::Reference(r) => is_untyped_body_inner(&r.elem), Type::Paren(p) => is_untyped_body_inner(&p.elem), Type::Group(g) => is_untyped_body_inner(&g.elem),
        Type::Path(tp) => tp.path.segments.last().is_some_and(|s| matches!(s.ident.to_string().as_str(), "Value" | "HashMap" | "BTreeMap" | "IndexMap" | "Map" | "Bytes" | "String") || (s.ident == "Option" && matches!(&s.arguments, PathArguments::AngleBracketed(ab) if ab.args.iter().any(|g| matches!(g, GenericArgument::Type(t) if is_untyped_body_inner(t)))))), _ => false,
    }
}
#[allow(clippy::too_many_arguments)]
fn emit_route(raw_path: &str, method: &str, handler: Option<&str>, lines: (usize, usize), qfile: &str, sigs: &HashMap<String, HandlerSig>, known_enums: &HashSet<String>, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>, handler_endpoints: &mut HashMap<String, Vec<String>>) {
    let (m, canon, sig_opt) = (method.to_ascii_uppercase(), canonicalize_http_path(raw_path), handler.and_then(|h| sigs.get(h)));
    let (nid, mut meta) = (format!("api:{m}:{canon}"), json!({"method": m, "canonical_path": canon, "raw_path": raw_path, "handler": handler}));
    if sig_opt.is_some_and(|s| s.untyped_body) { meta["accepts_untyped_body"] = json!(true); }
    nodes.insert(nid.clone(), make_node(nid.clone(), qfile, NodeKind::Endpoint, NodeRole::Controller, format!("{m} {canon}"), lines, Provenance::Syn, meta));
    let Some(h) = handler else { return };
    let entry = handler_endpoints.entry(h.to_string()).or_default(); if !entry.contains(&nid) { entry.push(nid.clone()); }
    if let Some(sig) = sig_opt {
        for (dtos, rel, m) in [(&sig.body_accepts, EdgeRelation::AcceptsType, json!({})), (&sig.path_accepts, EdgeRelation::AcceptsType, json!({"source": "path"})), (&sig.returns, EdgeRelation::ReturnsType, json!({}))] { for dto in dtos { push_edge(edges, &nid, &dto_node_id(dto, known_enums), rel, qfile, lines.0, m.clone()); } }
    }
}
fn parse_actix_route_attrs(attrs: &[Attribute]) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for attr in attrs {
        let Some(last) = attr.path().segments.last().map(|s| s.ident.to_string().to_ascii_lowercase()) else { continue };
        if HTTP_VERBS.contains(&last.as_str()) { if let Ok(lit) = attr.parse_args::<syn::LitStr>() { out.push((last.to_ascii_uppercase(), lit.value())); } }
        else if last == "route" { if let syn::Meta::List(ml) = &attr.meta {
            let toks: Vec<TokenTree> = ml.tokens.clone().into_iter().collect();
            if let Some(p) = toks.iter().find_map(|tt| match tt { TokenTree::Literal(l) => syn::parse_str::<syn::LitStr>(&l.to_string()).ok().map(|s| s.value()), _ => None }) {
                let mut ms: Vec<String> = toks.windows(3).filter_map(|w| match (&w[0], &w[1], &w[2]) { (TokenTree::Ident(id), TokenTree::Punct(pu), TokenTree::Literal(l)) if id == "method" && pu.as_char() == '=' => syn::parse_str::<syn::LitStr>(&l.to_string()).ok().map(|s| s.value().to_ascii_uppercase()), _ => None }).collect();
                if ms.is_empty() { ms.push("GET".into()); } for mv in ms { out.push((mv, p.clone())); }
            }
        } }
    }
    out
}
struct ActixScopeVisitor<'a> { mounts: &'a mut HashMap<String, Vec<String>>, routes: &'a mut Vec<RawRoute> }
impl<'ast> Visit<'ast> for ActixScopeVisitor<'_> {
    fn visit_expr_method_call(&mut self, mc: &'ast syn::ExprMethodCall) {
        if let Some(prefix) = extract_web_scope_prefix(mc) {
            if mc.method == "service" { if let Some(h) = mc.args.first().and_then(expr_last_ident) { let list = self.mounts.entry(h).or_default(); if !list.contains(&prefix) { list.push(prefix); } } }
            else if mc.method == "route" && mc.args.len() >= 2 { if let Some(sub) = expr_str_lit(&mc.args[0]) { for (m, h) in extract_method_handlers(&mc.args[1]) { self.routes.push(RawRoute { path: join_paths(&prefix, &sub), method: m, handler: h, lines: span_range(mc) }); } } }
        }
        visit::visit_expr_method_call(self, mc);
    }
}
fn extract_web_scope_prefix(expr: &syn::ExprMethodCall) -> Option<String> { match &*expr.receiver { Expr::Call(c) => expr_path_str(&c.func).filter(|p| p == "scope" || p.ends_with("::scope")).and_then(|_| expr_str_lit(c.args.first()?)), Expr::MethodCall(inner) => extract_web_scope_prefix(inner), _ => None } }
fn eval_fn_routers(f: &ItemFn, fn_routers: &HashMap<String, Vec<RawRoute>>, nested_fns: &mut HashSet<String>) -> Vec<RawRoute> {
    let (mut locals, mut consumed, mut tail) = (HashMap::new(), HashSet::new(), Vec::new());
    for stmt in &f.block.stmts { match stmt {
        Stmt::Local(Local { pat, init: Some(init), .. }) => if let Some(vn) = pat_ident(pat) { if let Some(r) = eval_router_expr(&init.expr, &locals, fn_routers, &mut consumed, nested_fns) { locals.insert(vn, r); } },
        Stmt::Expr(Expr::Assign(a), _) => if let Some(vn) = expr_last_ident(&a.left) { if let Some(r) = eval_router_expr(&a.right, &locals, fn_routers, &mut consumed, nested_fns) { consumed.remove(&vn); locals.insert(vn, r); } },
        Stmt::Expr(e, _) => if let Some(r) = eval_router_expr(e, &locals, fn_routers, &mut consumed, nested_fns) { tail.extend(r); }, _ => {}
    } }
    for (vn, r) in locals { if !consumed.contains(&vn) { tail.extend(r); } }
    tail
}
fn eval_router_expr(expr: &Expr, locals: &HashMap<String, Vec<RawRoute>>, fn_routers: &HashMap<String, Vec<RawRoute>>, consumed: &mut HashSet<String>, nested_fns: &mut HashSet<String>) -> Option<Vec<RawRoute>> {
    match expr {
        Expr::Paren(p) => eval_router_expr(&p.expr, locals, fn_routers, consumed, nested_fns),
        Expr::Group(g) => eval_router_expr(&g.expr, locals, fn_routers, consumed, nested_fns),
        Expr::Return(r) => r.expr.as_deref().and_then(|e| eval_router_expr(e, locals, fn_routers, consumed, nested_fns)),
        Expr::Block(b) => b.block.stmts.last().and_then(|s| match s { Stmt::Expr(e, None) | Stmt::Expr(e @ Expr::Return(_), _) => eval_router_expr(e, locals, fn_routers, consumed, nested_fns), _ => None }),
        Expr::Path(_) => { let id = expr_last_ident(expr)?; let r = locals.get(&id)?.clone(); consumed.insert(id); Some(r) }
        Expr::Call(c) => { let p = expr_path_str(&c.func)?; if p == "Router::new" || p.ends_with("::Router::new") { Some(Vec::new()) } else { fn_routers.get(p.rsplit("::").next().unwrap_or(&p)).cloned() } }
        Expr::MethodCall(mc) if extract_web_scope_prefix(mc).is_none() => {
            let mut routes = eval_router_expr(&mc.receiver, locals, fn_routers, consumed, nested_fns)?;
            if let Some(rv) = expr_last_ident(&mc.receiver).filter(|v| locals.contains_key(v)) { consumed.insert(rv); }
            match mc.method.to_string().as_str() {
                "route" if mc.args.len() >= 2 => if let Some(sub) = expr_str_lit(&mc.args[0]) { for (v, h) in extract_method_handlers(&mc.args[1]) { routes.push(RawRoute { path: sub.clone(), method: v, handler: h, lines: span_range(mc) }); } },
                "nest" | "nest_service" if mc.args.len() >= 2 => if let Some(pref) = expr_str_lit(&mc.args[0]) { mark_nested(&mc.args[1], locals, fn_routers, consumed, nested_fns); if let Some(sub) = eval_router_expr(&mc.args[1], locals, fn_routers, consumed, nested_fns) { routes.extend(sub.into_iter().map(|mut sr| { sr.path = join_paths(&pref, &sr.path); sr })); } },
                "merge" if !mc.args.is_empty() => { mark_nested(&mc.args[0], locals, fn_routers, consumed, nested_fns); if let Some(sub) = eval_router_expr(&mc.args[0], locals, fn_routers, consumed, nested_fns) { routes.extend(sub); } }
                _ => {}
            }
            Some(routes)
        }
        _ => None,
    }
}
fn mark_nested(arg: &Expr, locals: &HashMap<String, Vec<RawRoute>>, fn_routers: &HashMap<String, Vec<RawRoute>>, consumed: &mut HashSet<String>, nested_fns: &mut HashSet<String>) {
    if let Some(id) = expr_last_ident(arg).filter(|k| locals.contains_key(k)) { consumed.insert(id); }
    else if let Expr::Call(c) = arg { if let Some(last) = expr_path_str(&c.func).map(|p| p.rsplit("::").next().unwrap_or(&p).to_string()).filter(|k| fn_routers.contains_key(k)) { nested_fns.insert(last); } }
}
fn extract_method_handlers(expr: &Expr) -> Vec<(String, Option<String>)> { let mut out = Vec::new(); walk_method_router(expr, &mut out); out }
fn walk_method_router(expr: &Expr, out: &mut Vec<(String, Option<String>)>) {
    match expr {
        Expr::Call(c) => if let Some(last) = expr_path_str(&c.func).map(|p| p.rsplit("::").next().unwrap_or(&p).to_ascii_lowercase()).filter(|l| HTTP_VERBS.contains(&l.as_str())) { out.push((last.to_ascii_uppercase(), c.args.first().and_then(expr_last_ident))); },
        Expr::MethodCall(mc) => {
            walk_method_router(&mc.receiver, out);
            let m = mc.method.to_string().to_ascii_lowercase();
            let verb = if HTTP_VERBS.contains(&m.as_str()) { Some(m) } else if m == "to" { match &*mc.receiver { Expr::Call(rc) => expr_path_str(&rc.func).map(|p| p.rsplit("::").next().unwrap_or(&p).to_ascii_lowercase()).filter(|l| HTTP_VERBS.contains(&l.as_str())), _ => None } } else { None };
            if let Some(v) = verb { out.push((v.to_ascii_uppercase(), mc.args.first().and_then(expr_last_ident))); }
        }
        _ => {}
    }
}
struct InlineSqlxVisitor { sqlx_in_scope: bool, queries: Vec<(String, usize)> }
impl<'ast> Visit<'ast> for InlineSqlxVisitor {
    fn visit_macro(&mut self, mac: &'ast syn::Macro) {
        let p = path_str(&mac.path);
        if p.starts_with("sqlx::query") || matches!(p.as_str(), "query_as" | "query_scalar") || (self.sqlx_in_scope && p == "query") {
            if let Some(sql) = mac.tokens.clone().into_iter().find_map(|tt| match tt { TokenTree::Literal(l) => syn::parse_str::<syn::LitStr>(&l.to_string()).ok().map(|s| s.value()), _ => None }) { self.queries.push((sql, mac.span().start().line.max(1))); }
        }
        visit::visit_macro(self, mac);
    }
    fn visit_expr_call(&mut self, c: &'ast syn::ExprCall) {
        if expr_path_str(&c.func).is_some_and(|p| p.starts_with("sqlx::query") || (self.sqlx_in_scope && matches!(p.as_str(), "query" | "query_as" | "query_scalar"))) { if let Some(sql) = c.args.first().and_then(expr_str_lit) { self.queries.push((sql, c.span().start().line.max(1))); } }
        visit::visit_expr_call(self, c);
    }
}
pub fn ingest_rust_sqlx_and_passive_contracts(ctx: &RepoContext<'_>) -> Result<ExtractedUnit> {
    let (norm_root, mut files) = (normalize_disk_path(ctx.repo_root), Vec::new());
    if norm_root.is_dir() { walk_repo_files(&norm_root, &norm_root, &mut files)?; }
    files.sort();
    let (mut migs, mut sqlxs, mut openapis, mut protos, mut nodes, mut edges) = (Vec::new(), Vec::new(), Vec::new(), Vec::new(), BTreeMap::new(), BTreeMap::new());
    for rel in files {
        let lower = rel.to_ascii_lowercase(); let fname = lower.rsplit('/').next().unwrap_or(&lower);
        if lower.ends_with(".sql") && lower.split('/').any(|s| s == "migrations") && !lower.ends_with(".down.sql") { migs.push(rel); }
        else if (lower.starts_with(".sqlx/") || lower.contains("/.sqlx/")) && fname.starts_with("query-") && fname.ends_with(".json") { sqlxs.push(rel); }
        else if matches!(fname, "openapi.json" | "openapi.yaml" | "openapi.yml" | "swagger.json" | "swagger.yaml" | "swagger.yml") || [".openapi.json", ".openapi.yaml", ".openapi.yml", ".swagger.json", ".swagger.yaml", ".swagger.yml"].iter().any(|s| fname.ends_with(s)) { openapis.push(rel); }
        else if fname.ends_with(".proto") { protos.push(rel); }
    }
    let (tables, dropped_tables) = replay_sql_migrations(ctx, &norm_root, &migs, &mut nodes);
    for rel in &sqlxs { ingest_sqlx_query_file(ctx, &norm_root, rel, &tables, &dropped_tables, &mut nodes, &mut edges); }
    for rel in &openapis { ingest_openapi_file(ctx, &norm_root, rel, &mut nodes, &mut edges); }
    for rel in &protos { ingest_proto_file(ctx, &norm_root, rel, &mut nodes, &mut edges); }
    Ok(ExtractedUnit { nodes: nodes.into_values().collect(), edges: edges.into_values().collect(), regions: Vec::new() })
}
fn walk_repo_files(root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for e in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fnm) = (e.file_type(), e.file_name()) else { continue };
        let Some(ns) = fnm.to_str().filter(|ns| !ft.is_symlink() && !PRUNE_ALWAYS.contains(ns)) else { continue };
        if ft.is_dir() && (ns == ".sqlx" || !ns.starts_with('.')) { walk_repo_files(root, &e.path(), out)?; }
        else if ft.is_file() && !ns.starts_with('.') && !ns.starts_with("~$") && !is_minified(ns) { if let Some(rel) = rel_under_root(&normalize_disk_path(&e.path()), root) { out.push(rel); } }
    }
    Ok(())
}
struct MigTable { qfile: String, lines: (usize, usize), columns: BTreeMap<String, String>, dropped: BTreeSet<String> }
fn replay_sql_migrations(ctx: &RepoContext<'_>, root: &Path, mig_files: &[String], nodes: &mut BTreeMap<String, NodeRow>) -> (BTreeMap<String, MigTable>, BTreeSet<String>) {
    let (mut tables, mut dropped_tables) = (BTreeMap::<String, MigTable>::new(), BTreeSet::new());
    for rel in mig_files {
        let Some(raw) = read_lossy(&root.join(rel)) else { continue };
        let (qfile, lcnt) = (ctx.qualify_file(rel), raw.lines().count().max(1));
        for stmt in parse_sql_multi(&raw, None) { match stmt {
            Statement::CreateTable(ct) => {
                let tname = obj_last_lower(&ct.name); dropped_tables.remove(&tname);
                let e = tables.entry(tname).or_insert_with(|| MigTable { qfile: qfile.clone(), lines: (1, lcnt), columns: BTreeMap::new(), dropped: BTreeSet::new() });
                (e.qfile, e.lines) = (qfile.clone(), (1, lcnt));
                for col in &ct.columns { let cn = col.name.value.to_ascii_lowercase(); e.dropped.remove(&cn); e.columns.insert(cn, col.data_type.to_string()); }
            }
            Statement::AlterTable(at) => if let Some(tbl) = tables.get_mut(&obj_last_lower(&at.name)) { for op in &at.operations { match op {
                AlterTableOperation::AddColumn { column_def: cd, .. } => { let cn = cd.name.value.to_ascii_lowercase(); tbl.dropped.remove(&cn); tbl.columns.insert(cn, cd.data_type.to_string()); }
                AlterTableOperation::DropColumn { column_names, .. } => for id in column_names { let cn = id.value.to_ascii_lowercase(); tbl.columns.remove(&cn); tbl.dropped.insert(cn); },
                AlterTableOperation::RenameColumn { old_column_name: o, new_column_name: n } => { let (oc, nc) = (o.value.to_ascii_lowercase(), n.value.to_ascii_lowercase()); let dt = tbl.columns.remove(&oc).unwrap_or_else(|| "UNKNOWN".into()); tbl.dropped.insert(oc); tbl.dropped.remove(&nc); tbl.columns.insert(nc, dt); }
                _ => {}
            } } },
            Statement::Drop { object_type: ObjectType::Table, names, .. } => for n in &names { let t = obj_last_lower(n); tables.remove(&t); dropped_tables.insert(t); }, _ => {}
        } }
    }
    for (tname, st) in &tables { nodes.insert(format!("table:{tname}"), make_node(format!("table:{tname}"), &st.qfile, NodeKind::Table, NodeRole::DbTable, tname.clone(), st.lines, Provenance::SqlAst, json!({"columns": st.columns.keys().collect::<Vec<_>>(), "column_types": st.columns, "dropped_columns": st.dropped}))); }
    (tables, dropped_tables)
}
#[derive(Default)] struct SqlQueryInfo { reads: BTreeSet<String>, writes: BTreeSet<String>, aliases: HashMap<String, String>, ctes: HashSet<String>, proj_aliases: HashSet<String>, has_derived: bool, col_refs: Vec<(Option<String>, String, Option<char>)> }
fn ingest_sqlx_query_file(ctx: &RepoContext<'_>, root: &Path, rel: &str, tables: &BTreeMap<String, MigTable>, dropped_tables: &BTreeSet<String>, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let Some((lcnt, doc)) = read_lossy(&root.join(rel)).and_then(|r| serde_json::from_str::<Value>(&r).ok().map(|v| (r.lines().count().max(1), v))) else { return };
    let (Some(sql), db_name) = (doc.get("query").and_then(Value::as_str), doc.get("db_name").and_then(Value::as_str)) else { return };
    let is_dqs_db = db_name.is_some_and(|s| { let l = s.to_ascii_lowercase(); l.contains("sqlite") || l.contains("mysql") || l.contains("maria") });
    let (qfile, info) = (ctx.qualify_file(rel), analyze_sql_query(sql, db_name));
    let (nid, all_touched) = (format!("sqlx_query:{qfile}"), info.reads.union(&info.writes).cloned().collect::<Vec<_>>());
    let known_touched: Vec<&String> = all_touched.iter().filter(|t| tables.contains_key(*t)).collect();
    let strict_unqual = known_touched.len() == all_touched.len() && info.ctes.is_empty() && !info.has_derived;
    let mut drift_set: BTreeSet<(String, String)> = all_touched.iter().filter(|t| dropped_tables.contains(*t)).map(|t| (t.clone(), "*".into())).collect();
    for (qual, col, qstyle) in &info.col_refs {
        if qual.is_none() && (info.proj_aliases.contains(col) || info.ctes.contains(col)) { continue; }
        if let Some(q) = qual { let target = info.aliases.get(q).unwrap_or(q); if tables.get(target).is_some_and(|mt| !mt.columns.contains_key(col)) { drift_set.insert((target.clone(), col.clone())); } }
        else if !known_touched.is_empty() && !known_touched.iter().any(|t| tables[*t].columns.contains_key(col)) {
            if let Some(blamed) = known_touched.iter().find(|t| tables[**t].dropped.contains(col)) { drift_set.insert(((*blamed).clone(), col.clone())); }
            else if strict_unqual && !(is_dqs_db && *qstyle == Some('"')) { drift_set.insert((known_touched[0].clone(), col.clone())); }
        }
    }
    let drifts: Vec<Value> = drift_set.into_iter().map(|(tbl, col)| json!({"code": "SQLX_SCHEMA_DRIFT", "table": tbl, "missing_column": col, "query_file": qfile})).collect();
    for (set, rel_k) in [(&info.reads, EdgeRelation::ReadsTable), (&info.writes, EdgeRelation::WritesTable)] { for t in set { push_edge(edges, &nid, &format!("table:{t}"), rel_k, &qfile, 1, json!({})); } }
    let (stem, ref_cols) = (rel.rsplit('/').next().unwrap_or(rel).trim_end_matches(".json").to_string(), info.col_refs.iter().filter(|(q, _, qs)| q.is_some() || !(is_dqs_db && *qs == Some('"'))).map(|(_, c, _)| c.as_str()).collect::<BTreeSet<_>>());
    nodes.insert(nid.clone(), make_node(nid, &qfile, NodeKind::MacroCall, NodeRole::Repository, stem, (1, lcnt), Provenance::Sqlx, json!({"query": sql, "tables": all_touched, "referenced_columns": ref_cols, "sqlx_schema_drift": drifts})));
}
fn parse_sql_multi(sql: &str, db_name: Option<&str>) -> Vec<Statement> {
    let (pg, my, sq, ge): (&dyn Dialect, &dyn Dialect, &dyn Dialect, &dyn Dialect) = (&PostgreSqlDialect {}, &MySqlDialect {}, &SQLiteDialect {}, &GenericDialect {});
    let l = db_name.unwrap_or("").to_ascii_lowercase();
    let order = if l.contains("mysql") || l.contains("maria") { [my, sq, ge, pg] } else if l.contains("sqlite") { [sq, my, ge, pg] } else { [pg, ge, my, sq] };
    order.into_iter().find_map(|d| SqlParser::parse_sql(d, sql).ok()).unwrap_or_default()
}
fn analyze_sql_query(sql: &str, db_name: Option<&str>) -> SqlQueryInfo { let mut info = SqlQueryInfo::default(); for s in parse_sql_multi(sql, db_name) { visit_sql_stmt(&s, &mut info); } info }
fn visit_sql_stmt(stmt: &Statement, info: &mut SqlQueryInfo) {
    match stmt {
        Statement::Query(q) => visit_sql_query(q, info),
        Statement::Insert(ins) => {
            let t = last_ident_lower(&ins.table.to_string());
            if !t.is_empty() { for c in &ins.columns { info.col_refs.push((Some(t.clone()), obj_last_lower(c), None)); } info.writes.insert(t); }
            if let Some(src) = &ins.source { visit_sql_query(src, info); }
            if let Some(ret) = &ins.returning { visit_select_items(ret, info); }
        }
        Statement::Update(up) => {
            if let Some(t) = record_tf(&up.table.relation, false, info) { for a in &up.assignments { if let Some(last) = a.target.to_string().rsplit('.').next() { info.col_refs.push((Some(t.clone()), clean_ident_str(last), None)); } visit_sql_expr(&a.value, info); } }
            for j in &up.table.joins { visit_join(j, info); }
            if let Some(e) = &up.selection { visit_sql_expr(e, info); }
            if let Some(ret) = &up.returning { visit_select_items(ret, info); }
        }
        Statement::Delete(del) => {
            let (sqlparser::ast::FromTable::WithFromKeyword(tbls) | sqlparser::ast::FromTable::WithoutKeyword(tbls)) = &del.from;
            for twj in tbls { record_tf(&twj.relation, false, info); for j in &twj.joins { visit_join(j, info); } }
            if let Some(e) = &del.selection { visit_sql_expr(e, info); }
            if let Some(ret) = &del.returning { visit_select_items(ret, info); }
        }
        _ => {}
    }
}
fn visit_sql_query(q: &Query, info: &mut SqlQueryInfo) {
    if let Some(with) = &q.with { for cte in &with.cte_tables { info.ctes.insert(cte.alias.name.value.to_ascii_lowercase()); for ca in &cte.alias.columns { info.proj_aliases.insert(ca.name.value.to_ascii_lowercase()); } visit_sql_query(&cte.query, info); } }
    visit_set_expr(&q.body, info);
    if let Some(sqlparser::ast::OrderByKind::Expressions(es)) = q.order_by.as_ref().map(|o| &o.kind) { for oe in es { visit_sql_expr(&oe.expr, info); } }
}
fn visit_set_expr(se: &SetExpr, info: &mut SqlQueryInfo) {
    match se {
        SetExpr::Select(sel) => {
            for twj in &sel.from { visit_twj(twj, info); }
            visit_select_items(&sel.projection, info);
            for e in sel.selection.iter().chain(sel.having.iter()) { visit_sql_expr(e, info); }
            if let sqlparser::ast::GroupByExpr::Expressions(es, _) = &sel.group_by { for e in es { visit_sql_expr(e, info); } }
        }
        SetExpr::Query(q) => visit_sql_query(q, info), SetExpr::SetOperation { left, right, .. } => { visit_set_expr(left, info); visit_set_expr(right, info); }
        SetExpr::Insert(s) | SetExpr::Update(s) | SetExpr::Delete(s) => visit_sql_stmt(s, info), _ => {}
    }
}
fn visit_select_items(items: &[SelectItem], info: &mut SqlQueryInfo) { for si in items { match si { SelectItem::UnnamedExpr(e) => visit_sql_expr(e, info), SelectItem::ExprWithAlias { expr, alias } => { info.proj_aliases.insert(alias.value.to_ascii_lowercase()); visit_sql_expr(expr, info); } _ => {} } } }
fn visit_twj(twj: &TableWithJoins, info: &mut SqlQueryInfo) { record_tf(&twj.relation, true, info); for j in &twj.joins { visit_join(j, info); } }
fn visit_join(j: &sqlparser::ast::Join, info: &mut SqlQueryInfo) {
    record_tf(&j.relation, true, info);
    use sqlparser::ast::{JoinConstraint as JC, JoinOperator as JO};
    if let JO::Join(c) | JO::Inner(c) | JO::Left(c) | JO::LeftOuter(c) | JO::Right(c) | JO::RightOuter(c) | JO::FullOuter(c) = &j.join_operator { match c { JC::On(e) => visit_sql_expr(e, info), JC::Using(cols) => for id in cols { info.col_refs.push((None, obj_last_lower(id), None)); }, _ => {} } }
}
fn record_tf(tf: &TableFactor, is_read: bool, info: &mut SqlQueryInfo) -> Option<String> {
    match tf {
        TableFactor::Table { name, alias, .. } => { let t = obj_last_lower(name); (!info.ctes.contains(&t) && !t.is_empty()).then(|| { if let Some(a) = alias { info.aliases.insert(a.name.value.to_ascii_lowercase(), t.clone()); } if is_read { info.reads.insert(t.clone()); } else { info.writes.insert(t.clone()); } t }) }
        TableFactor::Derived { subquery, .. } => { info.has_derived = true; visit_sql_query(subquery, info); None } TableFactor::NestedJoin { table_with_joins, .. } => { visit_twj(table_with_joins, info); None } _ => None,
    }
}
fn visit_sql_expr(e: &SqlExpr, info: &mut SqlQueryInfo) {
    match e {
        SqlExpr::Identifier(id) => info.col_refs.push((None, id.value.to_ascii_lowercase(), id.quote_style)),
        SqlExpr::CompoundIdentifier(ids) if ids.len() >= 2 => info.col_refs.push((Some(ids[ids.len() - 2].value.to_ascii_lowercase()), ids[ids.len() - 1].value.to_ascii_lowercase(), ids[ids.len() - 1].quote_style)),
        SqlExpr::BinaryOp { left, right, .. } => { visit_sql_expr(left, info); visit_sql_expr(right, info); }
        SqlExpr::UnaryOp { expr, .. } | SqlExpr::Nested(expr) | SqlExpr::Cast { expr, .. } | SqlExpr::IsNull(expr) | SqlExpr::IsNotNull(expr) => visit_sql_expr(expr, info),
        SqlExpr::Subquery(sq) | SqlExpr::Exists { subquery: sq, .. } => visit_sql_query(sq, info),
        SqlExpr::Between { expr, low, high, .. } => { for x in [expr.as_ref(), low.as_ref(), high.as_ref()] { visit_sql_expr(x, info); } }
        SqlExpr::Tuple(es) => for x in es { visit_sql_expr(x, info); },
        SqlExpr::Function(f) => if let sqlparser::ast::FunctionArguments::List(al) = &f.args { for a in &al.args { if let sqlparser::ast::FunctionArg::Unnamed(sqlparser::ast::FunctionArgExpr::Expr(fe)) = a { visit_sql_expr(fe, info); } } },
        SqlExpr::Case { operand, conditions, else_result, .. } => { for op in operand.iter().chain(else_result.iter()) { visit_sql_expr(op, info); } for cw in conditions { visit_sql_expr(&cw.condition, info); visit_sql_expr(&cw.result, info); } }
        _ => {}
    }
}
fn ingest_openapi_file(ctx: &RepoContext<'_>, root: &Path, rel: &str, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let Some((raw, doc)) = read_lossy(&root.join(rel)).and_then(|r| serde_json::from_str::<Value>(&r).or_else(|_| serde_yaml::from_str::<Value>(&r)).ok().map(|d| (r, d))) else { return };
    if doc.get("openapi").is_none() && doc.get("swagger").is_none() { return; }
    let (qfile, lcnt, mut enum_names) = (ctx.qualify_file(rel), raw.lines().count().max(1), HashSet::new());
    if let Some(map) = doc.pointer("/components/schemas").or_else(|| doc.get("definitions")).and_then(Value::as_object) {
        for (sname, sobj) in map {
            if let Some(ev) = sobj.get("enum").and_then(Value::as_array) {
                let members: Vec<String> = ev.iter().filter_map(|v| v.as_str().map(String::from)).collect();
                enum_names.insert(sname.clone());
                nodes.insert(format!("enum:{sname}"), make_node(format!("enum:{sname}"), &qfile, NodeKind::EnumType, NodeRole::EnumDef, sname.clone(), (1, lcnt), Provenance::Openapi, json!({"variants": members, "members": members})));
            } else {
                let (mut fields, mut risks) = (BTreeSet::new(), BTreeSet::new());
                for sub in std::iter::once(sobj).chain(sobj.get("allOf").and_then(Value::as_array).into_iter().flatten()) { collect_openapi_props(sub, &mut fields, &mut risks); }
                nodes.insert(format!("type:{sname}"), make_node(format!("type:{sname}"), &qfile, NodeKind::TypeContract, NodeRole::Dto, sname.clone(), (1, lcnt), Provenance::Openapi, json!({"fields": fields, "js_precision_risks": risks})));
            }
        }
    }
    let base_pref = doc.get("basePath").and_then(Value::as_str).unwrap_or("");
    let Some(paths) = doc.get("paths").and_then(Value::as_object) else { return };
    for (rpath, pitem) in paths {
        let Some(pobj) = pitem.as_object() else { continue };
        let full_raw = if base_pref.is_empty() || base_pref == "/" { rpath.clone() } else { join_paths(base_pref, rpath) };
        for verb in HTTP_VERBS {
            let Some(op) = pobj.get(*verb) else { continue };
            let (m, canon) = (verb.to_ascii_uppercase(), canonicalize_http_path(&full_raw));
            let nid = format!("api:{m}:{canon}");
            nodes.insert(nid.clone(), make_node(nid.clone(), &qfile, NodeKind::Endpoint, NodeRole::Controller, format!("{m} {canon}"), (1, lcnt), Provenance::Openapi, json!({"method": m, "canonical_path": canon, "operation_id": op.get("operationId")})));
            let (mut req_refs, mut resp_refs) = (BTreeSet::new(), BTreeSet::new());
            for k in ["requestBody", "parameters"] { if let Some(v) = op.get(k) { collect_json_refs(v, &mut req_refs); } }
            if let Some(rs) = op.get("responses") { collect_json_refs(rs, &mut resp_refs); }
            for (refs, rel) in [(req_refs, EdgeRelation::AcceptsType), (resp_refs, EdgeRelation::ReturnsType)] {
                for r in refs { push_edge(edges, &nid, &dto_node_id(&r, &enum_names), rel, &qfile, 1, json!({})); }
            }
        }
    }
}
fn collect_openapi_props(sobj: &Value, fields: &mut BTreeSet<String>, risks: &mut BTreeSet<String>) { if let Some(props) = sobj.get("properties").and_then(Value::as_object) { for (pk, pv) in props { fields.insert(pk.clone()); if pv.get("format").and_then(Value::as_str) == Some("int64") { risks.insert(pk.clone()); } } } }
fn collect_json_refs(v: &Value, out: &mut BTreeSet<String>) {
    match v { Value::Object(m) => { if let Some(name) = m.get("$ref").and_then(Value::as_str).and_then(|r| r.rsplit('/').next()).filter(|s| !s.is_empty()) { out.insert(name.to_string()); } for child in m.values() { collect_json_refs(child, out); } } Value::Array(a) => for child in a { collect_json_refs(child, out); }, _ => {} }
}
fn ingest_proto_file(ctx: &RepoContext<'_>, root: &Path, rel: &str, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let Some(raw) = read_lossy(&root.join(rel)) else { return };
    let (qfile, toks) = (ctx.qualify_file(rel), tokenize_proto(&strip_c_comments(&raw)));
    let enum_names: HashSet<String> = toks.windows(2).filter(|w| w[0].0 == "enum").map(|w| w[1].0.clone()).collect();
    let (mut pkg, mut i) = (String::new(), 0usize);
    while i < toks.len() {
        let (tok, sl) = (&toks[i].0, toks[i].1);
        if tok == "package" { let mut ps = Vec::new(); i += 1; while i < toks.len() && toks[i].0 != ";" { ps.push(toks[i].0.as_str()); i += 1; } pkg = ps.concat(); }
        else if matches!(tok.as_str(), "message" | "enum" | "service") && i + 2 < toks.len() && toks[i + 2].0 == "{" {
            let (name, (end_idx, el)) = (toks[i + 1].0.clone(), skip_braced(&toks, i + 2));
            let body = &toks[(i + 3).min(end_idx)..end_idx];
            match tok.as_str() {
                "message" => { nodes.insert(format!("type:{name}"), make_node(format!("type:{name}"), &qfile, NodeKind::TypeContract, NodeRole::Dto, name, (sl, el), Provenance::Proto, json!({"fields": parse_proto_fields(body, true), "package": pkg}))); }
                "enum" => { let vs = parse_proto_fields(body, false); nodes.insert(format!("enum:{name}"), make_node(format!("enum:{name}"), &qfile, NodeKind::EnumType, NodeRole::EnumDef, name, (sl, el), Provenance::Proto, json!({"variants": vs, "members": vs, "package": pkg}))); }
                _ => parse_proto_service(&name, &pkg, body, &qfile, &enum_names, nodes, edges),
            }
            i = end_idx + 1; continue;
        }
        i += 1;
    }
}
fn parse_proto_service(sname: &str, pkg: &str, toks: &[(String, usize)], qfile: &str, enum_names: &HashSet<String>, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let mut i = 0;
    while i < toks.len() {
        if toks[i].0 == "rpc" && i + 1 < toks.len() {
            let (rname, sl) = (toks[i + 1].0.clone(), toks[i].1); i += 2;
            let req = parse_proto_paren_type(toks, &mut i);
            while i < toks.len() && toks[i].0 != "returns" { i += 1; }
            if i < toks.len() { i += 1; }
            let resp = parse_proto_paren_type(toks, &mut i);
            let el = if i < toks.len() && toks[i].0 == "{" { let (e, ln) = skip_braced(toks, i); i = e; ln } else { toks.get(i).map_or(sl, |t| t.1) };
            let gpath = if pkg.is_empty() { format!("/{sname}/{rname}") } else { format!("/{pkg}.{sname}/{rname}") };
            let nid = format!("api:GRPC:{gpath}");
            nodes.insert(nid.clone(), make_node(nid.clone(), qfile, NodeKind::Endpoint, NodeRole::RpcProto, format!("{sname}.{rname}"), (sl, el), Provenance::Proto, json!({"service": sname, "rpc": rname, "package": pkg, "canonical_path": gpath})));
            for (ty_opt, rel) in [(req, EdgeRelation::AcceptsType), (resp, EdgeRelation::ReturnsType)] { if let Some(rt) = ty_opt.filter(|t| t != "Empty") { push_edge(edges, &nid, &dto_node_id(&rt, enum_names), rel, qfile, sl, json!({})); } }
        }
        i += 1;
    }
}
fn parse_proto_paren_type(toks: &[(String, usize)], i: &mut usize) -> Option<String> {
    if *i >= toks.len() || toks[*i].0 != "(" { return None; }
    *i += 1; let mut ps = Vec::new();
    while *i < toks.len() && toks[*i].0 != ")" { if toks[*i].0 != "stream" { ps.push(toks[*i].0.as_str()); } *i += 1; }
    if *i < toks.len() { *i += 1; }
    ps.concat().rsplit('.').next().filter(|s| !s.is_empty()).map(String::from)
}
fn parse_proto_fields(toks: &[(String, usize)], skip_nested: bool) -> Vec<String> {
    let (mut out, mut i) = (BTreeSet::new(), 0usize);
    while i < toks.len() {
        if skip_nested && matches!(toks[i].0.as_str(), "message" | "enum" | "oneof") && i + 2 < toks.len() && toks[i + 2].0 == "{" { i = skip_braced(toks, i + 2).0 + 1; continue; }
        if toks[i].0 == "=" && i >= 1 && (skip_nested || i < 2 || toks[i - 2].0 != "option") && toks[i - 1].0.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') { out.insert(toks[i - 1].0.clone()); }
        i += 1;
    }
    out.into_iter().collect()
}
fn strip_c_comments(raw: &str) -> String {
    let (b, mut out, mut i, mut in_str) = (raw.as_bytes(), Vec::with_capacity(raw.len()), 0, false);
    while i < b.len() {
        if in_str { out.push(b[i]); if b[i] == b'\\' && i + 1 < b.len() { i += 1; out.push(b[i]); } else if b[i] == b'"' { in_str = false; } i += 1; }
        else if b[i] == b'"' { in_str = true; out.push(b'"'); i += 1; }
        else if i + 1 < b.len() && b[i] == b'/' && b[i + 1] == b'/' { while i < b.len() && b[i] != b'\n' { i += 1; } }
        else if i + 1 < b.len() && b[i] == b'/' && b[i + 1] == b'*' { i += 2; while i + 1 < b.len() && !(b[i] == b'*' && b[i + 1] == b'/') { if b[i] == b'\n' { out.push(b'\n'); } i += 1; } i = (i + 2).min(b.len()); }
        else { out.push(b[i]); i += 1; }
    }
    String::from_utf8_lossy(&out).into_owned()
}
fn tokenize_proto(s: &str) -> Vec<(String, usize)> {
    let (mut out, mut cur, mut ln, mut in_s) = (Vec::new(), String::new(), 1usize, false);
    for ch in s.chars() {
        if in_s { cur.push(ch); if ch == '\n' { ln += 1; } else if ch == '"' { out.push((std::mem::take(&mut cur), ln)); in_s = false; } }
        else if ch == '"' { if !cur.is_empty() { out.push((std::mem::take(&mut cur), ln)); } in_s = true; cur.push(ch); }
        else if ch.is_whitespace() { if !cur.is_empty() { out.push((std::mem::take(&mut cur), ln)); } if ch == '\n' { ln += 1; } }
        else if matches!(ch, '{' | '}' | '(' | ')' | ';' | '=' | ',' | '<' | '>') { if !cur.is_empty() { out.push((std::mem::take(&mut cur), ln)); } out.push((ch.to_string(), ln)); } else { cur.push(ch); }
    }
    if !cur.is_empty() { out.push((cur, ln)); }
    out
}
fn skip_braced(toks: &[(String, usize)], open_idx: usize) -> (usize, usize) {
    let (mut d, mut i, mut ln) = (0i32, open_idx, toks.get(open_idx).map_or(1, |t| t.1));
    while i < toks.len() { ln = toks[i].1; if toks[i].0 == "{" { d += 1; } else if toks[i].0 == "}" { d -= 1; if d <= 0 { return (i, ln); } } i += 1; }
    (toks.len(), ln)
}
fn make_node(id: String, qfile: &str, kind: NodeKind, role: NodeRole, name: String, (sl, el): (usize, usize), prov: Provenance, meta: Value) -> NodeRow { NodeRow { node_id: id, file: qfile.into(), kind, role, name, start_line: sl, end_line: el, platform_tag: "*".into(), provenance: prov, confidence: Confidence::Exact, meta_json: meta.to_string() } }
fn obj_last_lower(name: &ObjectName) -> String { last_ident_lower(&name.to_string()) }
fn last_ident_lower(s: &str) -> String { clean_ident_str(s.rsplit('.').next().unwrap_or("")) }
fn clean_ident_str(s: &str) -> String { s.trim().trim_matches(|c| matches!(c, '"' | '`' | '\'' | '[' | ']')).to_ascii_lowercase() }
fn pat_ident(p: &Pat) -> Option<String> { match p { Pat::Ident(pi) => Some(pi.ident.to_string()), Pat::Type(pt) => pat_ident(&pt.pat), Pat::Paren(pp) => pat_ident(&pp.pat), Pat::Reference(pr) => pat_ident(&pr.pat), _ => None } }
fn expr_str_lit(e: &Expr) -> Option<String> { match e { Expr::Lit(el) => match &el.lit { Lit::Str(ls) => Some(ls.value()), _ => None }, _ => None } }
fn expr_path_str(e: &Expr) -> Option<String> { match e { Expr::Path(ep) => Some(path_str(&ep.path)), _ => None } }
fn expr_last_ident(e: &Expr) -> Option<String> { match e { Expr::Path(ep) => ep.path.segments.last().map(|s| s.ident.to_string()), _ => None } }
fn join_paths(prefix: &str, sub: &str) -> String { if is_external_url(sub) { return sub.to_string(); } let (p, s) = (prefix.trim_end_matches('/'), sub.trim_start_matches('/')); if s.is_empty() { if p.is_empty() { "/".into() } else { p.into() } } else { format!("{p}/{s}") } }
