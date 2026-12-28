use std::{collections::{BTreeMap, BTreeSet, HashMap, HashSet}, fs, path::{Path, PathBuf}, process::Command};
use serde_json::{json, Value};
use syn::{spanned::Spanned, visit::{self, Visit}, Attribute, Expr, Fields, FnArg, GenericArgument, Item, ItemEnum, ItemFn, ItemStruct, Pat, PathArguments, ReturnType, Type, UseTree};
use crate::extractors::rust_axum_sqlx::extract_axum_actix_and_inline_sqlx;
use crate::extractors::{is_minified, normalize_disk_path, read_lossy, rel_under_root, LanguageExtractor, RepoContext, PRUNE_ALWAYS};
use crate::{schema::{Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance}, Result};

const TAURI_INJECTED: &[&str] = &["State", "AppHandle", "Window", "WebviewWindow", "Webview", "Channel", "HeaderMap"];
const DTO_DERIVES: &[&str] = &["Serialize", "Deserialize", "FromRow", "ToSchema", "JsonSchema", "TS", "Type"];
const SCALAR_STD_TYPES: &[&str] = &["String", "str", "bool", "char", "i8", "i16", "i32", "i64", "i128", "isize", "u8", "u16", "u32", "u64", "u128", "usize", "f32", "f64", "Value", "Bytes", "PathBuf", "Path", "OsString", "OsStr", "StatusCode", "HeaderMap", "HttpResponse", "Response", "Infallible", "Error", "HashMap", "BTreeMap", "HashSet", "BTreeSet", "IndexMap", "Map"];
const IGNORED_TEST_CALLEES: &[&str] = &["unwrap", "expect", "ok", "err", "some", "none", "clone", "to_string", "to_owned", "into", "from", "default", "new", "as_str", "as_bytes", "len", "is_empty", "iter", "collect", "map", "and_then", "unwrap_or", "unwrap_or_default", "assert", "assert_eq", "assert_ne", "panic", "todo", "unimplemented"];

pub fn discover_rust_crate_roots(repo_root: &Path) -> Vec<PathBuf> {
    let norm_root = normalize_disk_path(repo_root);
    if !norm_root.is_dir() { return Vec::new(); }
    let mut out = BTreeSet::new();
    if norm_root.join("Cargo.toml").is_file() { resolve_manifest_dir(&norm_root, &norm_root, &mut out); } else { scan_nested_manifests(&norm_root, &norm_root, &mut out); }
    out.into_iter().collect()
}
fn is_under_or_eq_root(p: &Path, norm_root: &Path) -> bool { p == norm_root || rel_under_root(p, norm_root).is_some() }
fn is_allowed_crate(dir: &Path, norm_root: &Path) -> Option<PathBuf> {
    if !is_under_or_eq_root(dir, norm_root) { return None; }
    let norm = normalize_disk_path(dir);
    (is_under_or_eq_root(&norm, norm_root) && norm.join("Cargo.toml").is_file()).then_some(norm)
}
fn resolve_manifest_dir(manifest_dir: &Path, norm_root: &Path, out: &mut BTreeSet<PathBuf>) {
    if let Some(pkgs) = try_cargo_metadata(manifest_dir, norm_root).filter(|p| !p.is_empty()) { out.extend(pkgs); return; }
    parse_cargo_toml_fallback(manifest_dir, norm_root, out);
}
fn try_cargo_metadata(manifest_dir: &Path, norm_root: &Path) -> Option<Vec<PathBuf>> {
    let out = Command::new("cargo").args(["metadata", "--offline", "--no-deps", "--format-version", "1", "--manifest-path"]).arg(manifest_dir.join("Cargo.toml")).current_dir(manifest_dir).output().ok()?;
    if !out.status.success() { return None; }
    let val: Value = serde_json::from_slice(&out.stdout).ok()?;
    Some(val.get("packages")?.as_array()?.iter().filter_map(|pkg| Path::new(pkg.get("manifest_path")?.as_str()?).parent().and_then(|d| is_allowed_crate(d, norm_root))).collect())
}
fn parse_cargo_toml_fallback(manifest_dir: &Path, norm_root: &Path, out: &mut BTreeSet<PathBuf>) {
    let Some(raw) = read_lossy(&manifest_dir.join("Cargo.toml")) else { return };
    let cleaned = strip_toml_comments(&raw);
    let (mut sec, mut has_pkg, mut members, mut excludes, mut i) = (String::new(), false, Vec::new(), Vec::new(), 0usize);
    let lines: Vec<&str> = cleaned.lines().collect();
    while i < lines.len() {
        let line = lines[i].trim();
        if line.starts_with('[') && line.ends_with(']') && !line.starts_with("[[") {
            sec = line[1..line.len() - 1].trim().to_string();
            if sec == "package" { has_pkg = true; }
            i += 1; continue;
        }
        if sec == "workspace" {
            if let Some((k, rest)) = line.split_once('=').map(|(k, r)| (k.trim(), r)) {
                if k == "members" || k == "exclude" {
                    let (arr, next_i) = collect_bracket_block(&lines, i, rest);
                    let items = extract_quoted_strings(&arr);
                    if k == "members" { members.extend(items); } else { excludes.extend(items); }
                    i = next_i; continue;
                }
            }
        }
        i += 1;
    }
    if has_pkg { if let Some(ok) = is_allowed_crate(manifest_dir, norm_root) { out.insert(ok); } }
    let excluded: BTreeSet<PathBuf> = excludes.iter().flat_map(|p| expand_member_glob(manifest_dir, p, norm_root)).collect();
    for p in members.iter().flat_map(|pat| expand_member_glob(manifest_dir, pat, norm_root)) { if !excluded.contains(&p) { out.insert(p); } }
}
fn strip_toml_comments(raw: &str) -> String {
    raw.lines().map(|line| {
        let (mut dq, mut sq, mut esc, mut buf) = (false, false, false, String::new());
        for ch in line.chars() {
            if esc { buf.push(ch); esc = false; } else if dq && ch == '\\' { buf.push(ch); esc = true; }
            else if ch == '"' && !sq { dq = !dq; buf.push(ch); } else if ch == '\'' && !dq { sq = !sq; buf.push(ch); }
            else if ch == '#' && !dq && !sq { break; } else { buf.push(ch); }
        }
        buf
    }).collect::<Vec<_>>().join("\n")
}
fn collect_bracket_block(lines: &[&str], start: usize, first_rhs: &str) -> (String, usize) {
    let (mut buf, mut depth, mut i, mut seen) = (String::new(), 0i32, start, false);
    while i < lines.len() {
        for ch in (if i == start { first_rhs } else { lines[i] }).chars() { if ch == '[' { depth += 1; seen = true; } else if ch == ']' { depth -= 1; } buf.push(ch); }
        i += 1; if seen && depth <= 0 { break; }
    }
    (buf, i)
}
fn extract_quoted_strings(s: &str) -> Vec<String> {
    let (mut out, mut cur, mut quote, mut esc) = (Vec::new(), String::new(), None, false);
    for ch in s.chars() {
        match quote {
            Some(_) if esc => { cur.push(ch); esc = false; } Some('"') if ch == '\\' => esc = true,
            Some(q) if ch == q => { out.push(std::mem::take(&mut cur)); quote = None; } Some(_) => cur.push(ch),
            None if ch == '"' || ch == '\'' => quote = Some(ch), None => {}
        }
    }
    out
}
fn expand_member_glob(base: &Path, pattern: &str, norm_root: &Path) -> Vec<PathBuf> {
    let clean = pattern.trim().replace('\\', "/");
    if clean.is_empty() || clean.starts_with('/') || clean.contains(':') || Path::new(&clean).is_absolute() { return Vec::new(); }
    let segs: Vec<&str> = clean.split('/').filter(|s| !s.is_empty() && *s != ".").collect();
    let mut out = Vec::new(); walk_glob(base, &segs, norm_root, &mut out); out
}
fn walk_glob(cur: &Path, segs: &[&str], norm_root: &Path, out: &mut Vec<PathBuf>) {
    if !is_under_or_eq_root(cur, norm_root) { return; }
    let Some((&head, tail)) = segs.split_first() else { if let Some(ok) = is_allowed_crate(cur, norm_root) { out.push(ok); } return; };
    if head == ".." {
        if cur != norm_root { if let Some(p) = cur.parent().filter(|p| is_under_or_eq_root(p, norm_root)) { walk_glob(p, tail, norm_root, out); } }
    } else if head.contains('*') {
        let Ok(entries) = fs::read_dir(cur) else { return };
        for e in entries.flatten() {
            let (Ok(ft), name) = (e.file_type(), e.file_name()) else { continue };
            if name.to_str().is_some_and(|ns| ft.is_dir() && !ft.is_symlink() && !ns.starts_with('.') && !PRUNE_ALWAYS.contains(&ns) && wildcard_match(head, ns)) {
                walk_glob(&e.path(), tail, norm_root, out);
            }
        }
    } else if !head.starts_with('.') && !PRUNE_ALWAYS.contains(&head) {
        let next = cur.join(head);
        if is_under_or_eq_root(&next, norm_root) && fs::symlink_metadata(&next).ok().is_some_and(|m| m.file_type().is_dir()) { walk_glob(&next, tail, norm_root, out); }
    }
}
fn wildcard_match(pat: &str, text: &str) -> bool {
    if pat == "*" { return true; }
    match pat.split_once('*') { Some((a, b)) if !b.contains('*') => text.starts_with(a) && text.ends_with(b) && text.len() >= a.len() + b.len(), _ => pat == text }
}
fn scan_nested_manifests(root: &Path, dir: &Path, out: &mut BTreeSet<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else { return };
    for e in entries.flatten() {
        let (Ok(ft), fnm) = (e.file_type(), e.file_name()) else { continue };
        let Some(ns) = fnm.to_str() else { continue };
        if !ft.is_dir() || ft.is_symlink() || ns.starts_with('.') || PRUNE_ALWAYS.contains(&ns) { continue; }
        let p = e.path();
        if p.join("Cargo.toml").is_file() { resolve_manifest_dir(&p, root, out); } else { scan_nested_manifests(root, &p, out); }
    }
}

#[derive(Debug, Clone, Copy, Default)]
pub struct RustTauriExtractor;
impl RustTauriExtractor { pub fn new() -> Self { Self } }
impl LanguageExtractor for RustTauriExtractor {
    fn supports(&self, rel_path: &str) -> bool { let l = rel_path.to_ascii_lowercase(); l.ends_with(".rs") && !is_minified(&l) }
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let (qfile, file_role, lcnt) = (ctx.qualify_file(rel_path), classify_rs_role(rel_path), src.lines().count().max(1));
        let (file_id, fname) = (format!("file:{qfile}"), rel_path.rsplit(['/', '\\']).next().unwrap_or(rel_path).to_string());
        let (mut nodes, mut edges) = (BTreeMap::new(), BTreeMap::new());
        let Ok(ast) = syn::parse_file(src) else {
            nodes.insert(file_id.clone(), make_syn_node(file_id, &qfile, NodeKind::File, file_role, fname, (1, lcnt), Confidence::BlindSpot, json!({"parse_error": true})));
            return Ok(ExtractedUnit { nodes: nodes.into_values().collect(), edges: Vec::new(), regions: Vec::new() });
        };
        nodes.insert(file_id.clone(), make_syn_node(file_id.clone(), &qfile, NodeKind::File, file_role, fname, (1, lcnt), Confidence::Exact, json!({})));
        let (mut scope, mut fns_all, mut aux_unit, mut handler_endpoints) = (FileScope::default(), Vec::new(), ExtractedUnit::default(), HashMap::new());
        collect_scope_uses(&ast.items, &mut scope);
        collect_scope_decls(&ast.items, &mut scope);
        extract_items_pass(&ast.items, &qfile, file_role, &scope, &mut nodes, &mut edges, &mut fns_all);
        extract_axum_actix_and_inline_sqlx(&ast, &qfile, &file_id, &scope.known_enums, &scope.tauri_cmds, scope.sqlx_in_scope, &mut aux_unit, &mut handler_endpoints);
        for n in aux_unit.nodes { nodes.insert(n.node_id.clone(), n); }
        for e in aux_unit.edges { edges.insert((e.src_id.clone(), e.dst_id.clone(), e.relation), e); }
        for f in fns_all.into_iter().filter(|f| is_test_fn(f)) { extract_test_fn(f, ctx, rel_path, &qfile, &file_id, &scope, &handler_endpoints, &mut nodes, &mut edges); }
        Ok(ExtractedUnit { nodes: nodes.into_values().collect(), edges: edges.into_values().collect(), regions: Vec::new() })
    }
}

#[derive(Default)]
struct FileScope { tauri_in_scope: bool, sqlx_in_scope: bool, known_enums: HashSet<String>, tauri_cmds: HashSet<String>, local_fns: HashSet<String>, imported_crate_mods: HashMap<String, Vec<String>> }
fn collect_scope_uses(items: &[Item], sc: &mut FileScope) {
    for item in items { match item { Item::Use(u) => collect_use_tree(&u.tree, &mut Vec::new(), sc), Item::Mod(m) => if let Some((_, sub)) = &m.content { collect_scope_uses(sub, sc); }, _ => {} } }
}
fn collect_scope_decls(items: &[Item], sc: &mut FileScope) {
    for item in items {
        match item {
            Item::Enum(e) => { sc.known_enums.insert(e.ident.to_string()); }
            Item::Fn(f) => { let n = f.sig.ident.to_string(); if find_tauri_cmd_attr(&f.attrs, sc.tauri_in_scope).is_some() { sc.tauri_cmds.insert(n); } else if !is_test_fn(f) { sc.local_fns.insert(n); } }
            Item::Mod(m) => if let Some((_, sub)) = &m.content { collect_scope_decls(sub, sc); }, _ => {}
        }
    }
}
fn collect_use_tree(tree: &UseTree, prefix: &mut Vec<String>, sc: &mut FileScope) {
    match tree {
        UseTree::Path(p) => { let id = p.ident.to_string(); if id == "tauri" { sc.tauri_in_scope = true; } else if id == "sqlx" { sc.sqlx_in_scope = true; } prefix.push(id); collect_use_tree(&p.tree, prefix, sc); prefix.pop(); }
        UseTree::Name(n) => { let id = n.ident.to_string(); if id == "tauri" { sc.tauri_in_scope = true; } else if id == "sqlx" { sc.sqlx_in_scope = true; } if prefix.first().is_some_and(|f| f == "crate") && prefix.len() >= 2 { sc.imported_crate_mods.insert(id, prefix[1..].to_vec()); } }
        UseTree::Rename(r) => if prefix.first().is_some_and(|f| f == "crate") && prefix.len() >= 2 { sc.imported_crate_mods.insert(r.rename.to_string(), prefix[1..].to_vec()); },
        UseTree::Group(g) => for t in &g.items { collect_use_tree(t, prefix, sc); }, UseTree::Glob(_) => {}
    }
}
fn extract_items_pass<'a>(
    items: &'a [Item], qfile: &str, file_role: NodeRole, sc: &FileScope,
    nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>, fns_out: &mut Vec<&'a ItemFn>,
) {
    for item in items {
        match item {
            Item::Struct(s) if should_extract_dto(&s.attrs) => extract_struct_dto(s, qfile, sc, nodes, edges),
            Item::Enum(e) if should_extract_dto(&e.attrs) => extract_enum_dto(e, qfile, nodes),
            Item::Fn(f) => { fns_out.push(f); if let Some(rule) = find_tauri_cmd_attr(&f.attrs, sc.tauri_in_scope) { extract_tauri_cmd(f, &rule, qfile, sc, nodes, edges); } }
            Item::Macro(m) if !m.mac.path.is_ident("macro_rules") => {
                let (mname, lines) = (path_str(&m.mac.path), span_range(m));
                let nid = format!("macro:{qfile}:{mname}:L{}", lines.0);
                nodes.insert(nid.clone(), make_syn_node(nid, qfile, NodeKind::MacroCall, file_role, mname.clone(), lines, Confidence::BlindSpot, json!({"macro": mname, "blind_spot": true})));
            }
            Item::Mod(m) => if let Some((_, sub)) = &m.content { extract_items_pass(sub, qfile, file_role, sc, nodes, edges, fns_out); }, _ => {}
        }
    }
}
fn find_tauri_cmd_attr(attrs: &[Attribute], tauri_in_scope: bool) -> Option<String> {
    for attr in attrs {
        let segs: Vec<String> = attr.path().segments.iter().map(|s| s.ident.to_string()).collect();
        if (segs.len() >= 2 && segs[segs.len() - 2] == "tauri" && segs.last().unwrap() == "command") || (tauri_in_scope && segs.len() == 1 && segs[0] == "command") {
            let mut rename_all = "camelCase".to_string();
            if let syn::Meta::List(ml) = &attr.meta {
                let toks: Vec<proc_macro2::TokenTree> = ml.tokens.clone().into_iter().collect();
                for w in toks.windows(3) {
                    if let (proc_macro2::TokenTree::Ident(id), proc_macro2::TokenTree::Punct(p), proc_macro2::TokenTree::Literal(l)) = (&w[0], &w[1], &w[2]) {
                        if id == "rename_all" && p.as_char() == '=' { if let Ok(s) = syn::parse_str::<syn::LitStr>(&l.to_string()) { rename_all = s.value(); } }
                    }
                }
            }
            return Some(rename_all);
        }
    }
    None
}
fn extract_tauri_cmd(f: &ItemFn, rename_rule: &str, qfile: &str, sc: &FileScope, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let (fn_name, lines) = (f.sig.ident.to_string(), fn_span_range(f));
    let (nid, mut expected_args, mut required_args, mut risks) = (format!("tauri_cmd:{fn_name}"), BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
    for arg in &f.sig.inputs {
        let FnArg::Typed(pt) = arg else { continue };
        if is_tauri_injected_type(&pt.ty) { continue; }
        if let Some(raw_ident) = pat_ident_name(&pt.pat) {
            let wire = rename_field_case(&raw_ident, rename_rule);
            if type_has_js_precision_risk(&pt.ty) { risks.insert(wire.clone()); }
            if !is_top_level_option(&pt.ty) { required_args.insert(wire.clone()); }
            expected_args.insert(wire);
        }
        for dto in collect_custom_type_names(&pt.ty) { push_edge(edges, &nid, &dto_node_id(&dto, &sc.known_enums), EdgeRelation::AcceptsType, qfile, lines.0, json!({})); }
    }
    if let ReturnType::Type(_, ret_ty) = &f.sig.output {
        for dto in collect_return_dto_names(ret_ty) { push_edge(edges, &nid, &dto_node_id(&dto, &sc.known_enums), EdgeRelation::ReturnsType, qfile, lines.0, json!({})); }
    }
    let risk_vec: Vec<String> = risks.into_iter().collect();
    let mut meta = json!({"expected_args": expected_args.into_iter().collect::<Vec<_>>(), "required_args": required_args.into_iter().collect::<Vec<_>>(), "rename_all": rename_rule, "js_precision_risks": risk_vec});
    if !meta["js_precision_risks"].as_array().unwrap().is_empty() { meta["precision_code"] = json!("JS_PRECISION_LOSS_RISK"); }
    nodes.insert(nid.clone(), make_syn_node(nid, qfile, NodeKind::TauriCmd, NodeRole::Controller, fn_name, lines, Confidence::Exact, meta));
}
fn should_extract_dto(attrs: &[Attribute]) -> bool {
    attrs.iter().any(|a| {
        if a.path().segments.last().is_some_and(|s| matches!(s.ident.to_string().as_str(), "serde" | "serde_as")) { return true; }
        let mut hit = false;
        if a.path().is_ident("derive") {
            let _ = a.parse_nested_meta(|m| { if m.path.segments.last().is_some_and(|s| DTO_DERIVES.contains(&s.ident.to_string().as_str())) { hit = true; } Ok(()) });
        }
        hit
    })
}
fn extract_struct_dto(s: &ItemStruct, qfile: &str, sc: &FileScope, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>) {
    let (name, lines, container_rule) = (s.ident.to_string(), span_range(s), parse_serde_container_rename(&s.attrs));
    let (nid, mut fields, mut field_types, mut risks, mut untyped_flatten) = (format!("type:{name}"), BTreeSet::new(), BTreeMap::new(), BTreeSet::new(), false);
    if let Fields::Named(named) = &s.fields {
        for field in &named.named {
            let Some(id) = &field.ident else { continue };
            let (raw, fa) = (id.to_string().trim_start_matches("r#").to_string(), parse_serde_field_attrs(&field.attrs));
            if fa.skip { continue; }
            let wire = fa.rename.unwrap_or_else(|| container_rule.as_deref().map_or(raw.clone(), |r| rename_field_case(&raw, r)));
            if !fa.custom_serializer && type_has_js_precision_risk(&field.ty) { risks.insert(wire.clone()); }
            if fa.flatten {
                let inners = collect_custom_type_names(&field.ty);
                if inners.is_empty() { untyped_flatten = true; }
                for inner in inners { push_edge(edges, &nid, &dto_node_id(&inner, &sc.known_enums), EdgeRelation::EmbedsStruct, qfile, lines.0, json!({})); }
                continue;
            }
            field_types.insert(wire.clone(), compact_type_str(&field.ty)); fields.insert(wire);
        }
    }
    let mut meta = json!({"fields": fields.into_iter().collect::<Vec<_>>(), "field_types": field_types, "js_precision_risks": risks.into_iter().collect::<Vec<_>>()});
    if untyped_flatten { meta["untyped_flatten"] = json!(true); }
    if !meta["js_precision_risks"].as_array().unwrap().is_empty() { meta["precision_code"] = json!("JS_PRECISION_LOSS_RISK"); }
    nodes.insert(nid.clone(), make_syn_node(nid, qfile, NodeKind::TypeContract, NodeRole::Dto, name, lines, Confidence::Exact, meta));
}
fn extract_enum_dto(e: &ItemEnum, qfile: &str, nodes: &mut BTreeMap<String, NodeRow>) {
    let (name, lines, container_rule) = (e.ident.to_string(), span_range(e), parse_serde_container_rename(&e.attrs));
    let (nid, mut variants, mut risks) = (format!("enum:{name}"), BTreeSet::new(), BTreeSet::new());
    for v in &e.variants {
        let fa = parse_serde_field_attrs(&v.attrs);
        if fa.skip { continue; }
        let raw = v.ident.to_string();
        let wire = fa.rename.unwrap_or_else(|| container_rule.as_deref().map_or(raw.clone(), |r| rename_variant_case(&raw, r)));
        let has_risk = match &v.fields {
            Fields::Named(n) => n.named.iter().any(|f| !parse_serde_field_attrs(&f.attrs).custom_serializer && type_has_js_precision_risk(&f.ty)),
            Fields::Unnamed(u) => u.unnamed.iter().any(|f| type_has_js_precision_risk(&f.ty)), Fields::Unit => false,
        };
        if has_risk { risks.insert(wire.clone()); }
        variants.insert(wire);
    }
    let vlist: Vec<String> = variants.into_iter().collect();
    nodes.insert(nid.clone(), make_syn_node(nid, qfile, NodeKind::EnumType, NodeRole::EnumDef, name, lines, Confidence::Exact, json!({"variants": vlist, "members": vlist, "js_precision_risks": risks.into_iter().collect::<Vec<_>>()})));
}
#[derive(Default)]
struct SerdeFieldAttr { rename: Option<String>, skip: bool, custom_serializer: bool, flatten: bool }
fn parse_serde_container_rename(attrs: &[Attribute]) -> Option<String> {
    let mut out = None;
    for attr in attrs.iter().filter(|a| a.path().is_ident("serde")) {
        let _ = attr.parse_nested_meta(|meta| {
            if meta.path.is_ident("rename_all") { if let Ok(lit) = meta.value().and_then(|v| v.parse::<syn::LitStr>()) { out = Some(lit.value()); } }
            else if meta.input.peek(syn::Token![=]) { let _ = meta.value().and_then(|v| v.parse::<Expr>()); }
            Ok(())
        });
    }
    out
}
fn parse_serde_field_attrs(attrs: &[Attribute]) -> SerdeFieldAttr {
    let mut res = SerdeFieldAttr::default();
    for attr in attrs {
        if attr.path().is_ident("serde_as") { res.custom_serializer = true; }
        if !attr.path().is_ident("serde") { continue; }
        let _ = attr.parse_nested_meta(|meta| {
            if meta.path.is_ident("skip") { res.skip = true; } else if meta.path.is_ident("flatten") { res.flatten = true; }
            else if meta.path.is_ident("serialize_with") || meta.path.is_ident("with") {
                res.custom_serializer = true;
                if meta.input.peek(syn::Token![=]) { let _ = meta.value().and_then(|v| v.parse::<Expr>()); }
            } else if meta.path.is_ident("rename") {
                if meta.input.peek(syn::Token![=]) { if let Ok(lit) = meta.value().and_then(|v| v.parse::<syn::LitStr>()) { res.rename = Some(lit.value()); } }
                else {
                    let _ = meta.parse_nested_meta(|sub| {
                        if let Ok(lit) = sub.value().and_then(|v| v.parse::<syn::LitStr>()) { if res.rename.is_none() || sub.path.is_ident("serialize") { res.rename = Some(lit.value()); } }
                        Ok(())
                    });
                }
            } else if meta.input.peek(syn::Token![=]) { let _ = meta.value().and_then(|v| v.parse::<Expr>()); }
            Ok(())
        });
    }
    res
}
fn is_test_fn(f: &ItemFn) -> bool { f.attrs.iter().any(|a| a.path().segments.last().is_some_and(|s| matches!(s.ident.to_string().as_str(), "test" | "rstest"))) }
#[allow(clippy::too_many_arguments)]
fn extract_test_fn(
    f: &ItemFn, ctx: &RepoContext<'_>, rel_path: &str, qfile: &str, file_id: &str, sc: &FileScope,
    handler_endpoints: &HashMap<String, Vec<String>>, nodes: &mut BTreeMap<String, NodeRow>, edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let (fn_name, lines) = (f.sig.ident.to_string(), fn_span_range(f));
    let (tid, mut collector, norm_root) = (format!("test:{qfile}::{fn_name}"), CallCollector::default(), normalize_disk_path(ctx.repo_root));
    collector.visit_block(&f.block);
    for callee in &collector.callees {
        if IGNORED_TEST_CALLEES.contains(&callee.as_str()) { continue; }
        if sc.tauri_cmds.contains(callee) { push_edge(edges, &tid, &format!("tauri_cmd:{callee}"), EdgeRelation::TestsTarget, qfile, lines.0, json!({"symbol": callee})); }
        else if let Some(eps) = handler_endpoints.get(callee) { for ep in eps { push_edge(edges, &tid, ep, EdgeRelation::TestsTarget, qfile, lines.0, json!({"handler": callee})); } }
        else if let Some(trel) = sc.imported_crate_mods.get(callee).and_then(|m| resolve_crate_mod_file(&norm_root, rel_path, m)) {
            push_edge(edges, &tid, &format!("file:{}", ctx.qualify_file(&trel)), EdgeRelation::TestsTarget, qfile, lines.0, json!({"symbol": callee}));
        } else if sc.local_fns.contains(callee) { push_edge(edges, &tid, file_id, EdgeRelation::TestsTarget, qfile, lines.0, json!({"symbol": callee})); }
    }
    nodes.insert(tid.clone(), make_syn_node(tid, qfile, NodeKind::TestCase, NodeRole::TestSuite, fn_name, lines, Confidence::Exact, json!({"called_targets": collector.callees})));
}
fn resolve_crate_mod_file(norm_root: &Path, from_rel: &str, mod_segs: &[String]) -> Option<String> {
    let (base, joined) = (from_rel.rfind("/src/").map_or("src", |i| &from_rel[..i + 4]), mod_segs.join("/"));
    [format!("{base}/{joined}.rs"), format!("{base}/{joined}/mod.rs")].into_iter().find_map(|c| {
        let full = norm_root.join(c);
        full.is_file().then(|| rel_under_root(&normalize_disk_path(&full), norm_root)).flatten()
    })
}
#[derive(Default)]
struct CallCollector { callees: BTreeSet<String> }
impl<'ast> Visit<'ast> for CallCollector {
    fn visit_expr_call(&mut self, i: &'ast syn::ExprCall) {
        if let Expr::Path(ep) = &*i.func { if let Some(seg) = ep.path.segments.last() { self.callees.insert(seg.ident.to_string()); } }
        visit::visit_expr_call(self, i);
    }
}
fn make_syn_node(id: String, qfile: &str, kind: NodeKind, role: NodeRole, name: String, (sl, el): (usize, usize), conf: Confidence, meta: Value) -> NodeRow {
    NodeRow { node_id: id, file: qfile.into(), kind, role, name, start_line: sl, end_line: el, platform_tag: "*".into(), provenance: Provenance::Syn, confidence: conf, meta_json: meta.to_string() }
}
pub(crate) fn dto_node_id(name: &str, known_enums: &HashSet<String>) -> String { if known_enums.contains(name) { format!("enum:{name}") } else { format!("type:{name}") } }
pub(crate) fn push_edge(edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>, src: &str, dst: &str, rel: EdgeRelation, qfile: &str, line: usize, meta: Value) {
    edges.insert((src.into(), dst.into(), rel), EdgeRow { src_id: src.into(), dst_id: dst.into(), relation: rel, confidence: Confidence::Exact, evidence: format!("{qfile}:{line}"), meta_json: meta.to_string() });
}
pub(crate) fn collect_custom_type_names(ty: &Type) -> Vec<String> { let mut out = Vec::new(); walk_custom_types(ty, false, &mut out); out }
pub(crate) fn collect_return_dto_names(ty: &Type) -> Vec<String> { let mut out = Vec::new(); walk_custom_types(ty, true, &mut out); out }
fn walk_custom_types(ty: &Type, is_ret: bool, out: &mut Vec<String>) {
    match ty {
        Type::Reference(r) => walk_custom_types(&r.elem, is_ret, out), Type::Paren(p) => walk_custom_types(&p.elem, is_ret, out),
        Type::Group(g) => walk_custom_types(&g.elem, is_ret, out), Type::Slice(s) => walk_custom_types(&s.elem, is_ret, out),
        Type::Array(a) => walk_custom_types(&a.elem, is_ret, out), Type::Tuple(t) => for el in &t.elems { walk_custom_types(el, is_ret, out); },
        Type::Path(tp) => if let Some(seg) = tp.path.segments.last() {
            let id = seg.ident.to_string();
            if is_ret && id == "Result" {
                if let PathArguments::AngleBracketed(ab) = &seg.arguments { if let Some(GenericArgument::Type(ok_ty)) = ab.args.first() { walk_custom_types(ok_ty, is_ret, out); } }
            } else if matches!(id.as_str(), "Option" | "Vec" | "Box" | "Arc" | "Rc" | "Cow" | "Json" | "Query" | "Form" | "Path") {
                if let PathArguments::AngleBracketed(ab) = &seg.arguments { for ga in &ab.args { if let GenericArgument::Type(inner) = ga { walk_custom_types(inner, is_ret, out); } } }
            } else if !SCALAR_STD_TYPES.contains(&id.as_str()) && id.chars().next().is_some_and(|c| c.is_ascii_uppercase()) { out.push(id); }
        }, _ => {}
    }
}
fn is_top_level_option(ty: &Type) -> bool { match ty { Type::Paren(p) => is_top_level_option(&p.elem), Type::Group(g) => is_top_level_option(&g.elem), Type::Path(tp) => tp.path.segments.last().is_some_and(|s| s.ident == "Option"), _ => false } }
fn is_tauri_injected_type(ty: &Type) -> bool {
    match ty {
        Type::Reference(r) => is_tauri_injected_type(&r.elem), Type::Paren(p) => is_tauri_injected_type(&p.elem), Type::Group(g) => is_tauri_injected_type(&g.elem),
        Type::Path(tp) => {
            let segs: Vec<String> = tp.path.segments.iter().map(|s| s.ident.to_string()).collect();
            segs.last().is_some_and(|last| TAURI_INJECTED.contains(&last.as_str()) || (last == "Request" && segs.iter().any(|s| s == "tauri" || s == "ipc")))
        }
        _ => false,
    }
}
pub(crate) fn type_has_js_precision_risk(ty: &Type) -> bool {
    match ty {
        Type::Reference(r) => type_has_js_precision_risk(&r.elem), Type::Slice(s) => type_has_js_precision_risk(&s.elem), Type::Array(a) => type_has_js_precision_risk(&a.elem),
        Type::Paren(p) => type_has_js_precision_risk(&p.elem), Type::Group(g) => type_has_js_precision_risk(&g.elem), Type::Tuple(t) => t.elems.iter().any(type_has_js_precision_risk),
        Type::Path(tp) => tp.path.segments.last().is_some_and(|seg| {
            let id = seg.ident.to_string();
            matches!(id.as_str(), "i64" | "u64" | "i128" | "u128" | "isize" | "usize" | "NonZeroI64" | "NonZeroU64")
                || (matches!(id.as_str(), "Option" | "Vec" | "Box" | "Arc" | "Rc" | "Cow" | "BTreeSet" | "HashSet")
                    && matches!(&seg.arguments, PathArguments::AngleBracketed(ab) if ab.args.iter().any(|ga| matches!(ga, GenericArgument::Type(t) if type_has_js_precision_risk(t)))))
        }), _ => false,
    }
}
fn pat_ident_name(pat: &Pat) -> Option<String> { match pat { Pat::Ident(pi) => Some(pi.ident.to_string().trim_start_matches("r#").to_string()), Pat::Reference(pr) => pat_ident_name(&pr.pat), _ => None } }
fn cap_first(s: &str) -> String { let mut c = s.chars(); c.next().map_or_else(String::new, |f| f.to_ascii_uppercase().to_string() + c.as_str()) }
fn rename_field_case(snake: &str, rule: &str) -> String {
    let parts: Vec<&str> = snake.split('_').filter(|p| !p.is_empty()).collect();
    match rule {
        "camelCase" => parts.iter().enumerate().map(|(i, p)| if i == 0 { p.to_string() } else { cap_first(p) }).collect(),
        "PascalCase" => parts.iter().map(|p| cap_first(p)).collect(),
        "SCREAMING_SNAKE_CASE" | "UPPERCASE" => snake.to_ascii_uppercase(),
        "kebab-case" => snake.replace('_', "-"), "SCREAMING-KEBAB-CASE" => snake.to_ascii_uppercase().replace('_', "-"),
        "lowercase" => snake.to_ascii_lowercase(), _ => snake.to_string(),
    }
}
fn rename_variant_case(pascal: &str, rule: &str) -> String {
    let mut snake = String::new();
    for (i, ch) in pascal.chars().enumerate() { if ch.is_ascii_uppercase() && i > 0 { snake.push('_'); } snake.push(ch.to_ascii_lowercase()); }
    match rule { "PascalCase" => pascal.to_string(), "snake_case" => snake, _ => rename_field_case(&snake, rule) }
}
fn compact_type_str(ty: &Type) -> String {
    match ty {
        Type::Reference(r) => format!("&{}", compact_type_str(&r.elem)),
        Type::Path(tp) => tp.path.segments.last().map(|s| match &s.arguments {
            PathArguments::AngleBracketed(ab) => format!("{}<{}>", s.ident, ab.args.iter().filter_map(|g| match g { GenericArgument::Type(t) => Some(compact_type_str(t)), _ => None }).collect::<Vec<_>>().join(",")),
            _ => s.ident.to_string(),
        }).unwrap_or_default(), _ => "_".into(),
    }
}
pub(crate) fn path_str(p: &syn::Path) -> String { p.segments.iter().map(|s| s.ident.to_string()).collect::<Vec<_>>().join("::") }
pub(crate) fn span_range<T: Spanned>(node: &T) -> (usize, usize) { let sp = node.span(); let s = sp.start().line.max(1); (s, sp.end().line.max(s)) }
pub(crate) fn fn_span_range(f: &ItemFn) -> (usize, usize) { let s = f.attrs.first().map_or_else(|| f.span().start().line, |a| a.span().start().line).max(1); (s, f.span().end().line.max(s)) }
fn classify_rs_role(rel: &str) -> NodeRole {
    let l = format!("/{}", rel.replace('\\', "/").to_ascii_lowercase());
    if l.contains("/tests/") || l.ends_with("_test.rs") { NodeRole::TestSuite }
    else if ["/routes/", "/handlers/", "/controllers/", "/commands/"].iter().any(|p| l.contains(p)) { NodeRole::Controller }
    else if ["/repo/", "/repos/", "/repository/", "/db/", "/dao/"].iter().any(|p| l.contains(p)) { NodeRole::Repository }
    else if ["/dto", "/models/", "/types/", "/schema"].iter().any(|p| l.contains(p)) { NodeRole::Dto }
    else { NodeRole::Service }
}
