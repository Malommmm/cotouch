use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::{Component, Path, PathBuf};
use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_resolver::{ResolveOptions, Resolver, TsconfigDiscovery, TsconfigOptions, TsconfigReferences};
use crate::extractors::ts_contracts::{
    collect_program_dtos, expr_to_url_string, key_str, match_axios_create, match_store_def, obj_prop, stmt_decl, template_to_raw_url,
};
use crate::extractors::{is_ts_js_ext, source_type_for_path, PRUNE_ALWAYS};
use crate::Result;

#[derive(Debug, Clone, Default)]
pub(crate) struct HttpWrapperSpec {
    pub method: Option<String>, pub fixed_url: Option<String>, pub url_param: Option<usize>,
    pub method_param: Option<usize>, pub data_param: Option<usize>, pub config_param: Option<usize>, pub base_url: Option<String>,
}
#[derive(Debug, Clone)]
pub(crate) struct StoreSpec { pub store_node_id: String, pub actions: BTreeSet<String> }
#[derive(Debug, Clone)]
enum ArgBind { Param(usize), Lit(String), Obj(Vec<(String, ArgBind)>), Other }
struct FnCallStub {
    file: String, export_name: String, callee_file: Option<String>, callee_name: String,
    callee_prop: Option<String>, local_axios_base: Option<Option<String>>, args: Vec<ArgBind>,
}
#[derive(Debug, Default)]
struct WorkspaceTables {
    env_vars: HashMap<String, String>, default_base_url: Option<String>, proxy_rewrites: Vec<(String, String)>,
    auto_imports: HashMap<String, (String, String)>, star_reexports: HashMap<String, Vec<String>>,
    named_reexports: HashMap<(String, String), (String, String)>, defined_exports: HashMap<String, HashSet<String>>,
    http_wrappers: HashMap<(String, String), HttpWrapperSpec>, stores: HashMap<(String, String), StoreSpec>,
    dto_fields: HashMap<(String, String), BTreeMap<String, String>>,
}
#[derive(Debug)]
pub struct TsModuleResolver { repo_root_norm: PathBuf, auto_resolver: Resolver, manual_resolver: Option<Resolver>, t: WorkspaceTables }

impl TsModuleResolver {
    pub fn discover(repo_root: &Path) -> Result<Self> {
        let repo_root_norm = normalize_disk_path(repo_root);
        let exts = [".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".d.ts", ".json"].into_iter().map(String::from).collect();
        let alias = vec![(".js".into(), vec![".ts".into(), ".tsx".into(), ".js".into()]), (".jsx".into(), vec![".tsx".into(), ".jsx".into()]), (".mjs".into(), vec![".mts".into(), ".mjs".into()])];
        let base = ResolveOptions { extensions: exts, extension_alias: alias, condition_names: ["import", "require", "default", "types"].into_iter().map(String::from).collect(), node_path: false, ..ResolveOptions::default() };
        let auto_resolver = Resolver::new(ResolveOptions { tsconfig: Some(TsconfigDiscovery::Auto), ..base.clone() });
        let tc = repo_root_norm.join("tsconfig.json");
        let manual_resolver = tc.is_file().then(|| Resolver::new(ResolveOptions { tsconfig: Some(TsconfigDiscovery::Manual(TsconfigOptions { config_file: tc, references: TsconfigReferences::Auto })), ..base }));
        let mut this = Self { repo_root_norm: repo_root_norm.clone(), auto_resolver, manual_resolver, t: WorkspaceTables::default() };
        let (mut files, mut code_files, mut auto_dts, mut stubs) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        if repo_root_norm.is_dir() { collect_files(&repo_root_norm, &repo_root_norm, &mut files)?; }
        files.sort();
        for rel in files {
            let fnm = rel.rsplit('/').next().unwrap_or(&rel);
            if fnm == ".env" || fnm.starts_with(".env.") { this.scan_env_file(&repo_root_norm.join(&rel)); }
            else if fnm.starts_with("vite.config.") || fnm.starts_with("vue.config.") { this.scan_proxy_config(&rel); }
            else if fnm == "auto-imports.d.ts" { auto_dts.push(rel); }
            else if is_ts_js_ext(&rel, false) { code_files.push(rel); }
        }
        this.t.proxy_rewrites.sort_by(|a, b| b.0.len().cmp(&a.0.len()));
        for rel in auto_dts { this.scan_auto_imports(&rel); }
        for rel in &code_files { this.prescan_code_file(rel, &mut stubs); }
        for _ in 0..3 {
            for st in &stubs {
                if this.t.http_wrappers.contains_key(&(st.file.clone(), st.export_name.clone())) { continue; }
                let p = builtin_seed_spec(&st.callee_name, st.callee_prop.as_deref(), st.local_axios_base.clone()).or_else(|| match &st.callee_file {
                    Some(cf) => this.lookup_http_wrapper_resolved(cf, st.callee_prop.as_deref().unwrap_or(&st.callee_name)),
                    None => this.t.http_wrappers.get(&(st.file.clone(), st.callee_name.clone())).cloned(),
                });
                if let Some(d) = p.and_then(|p| derive_wrapper_spec(&p, st.callee_prop.as_deref(), &st.args)) {
                    this.t.http_wrappers.insert((st.file.clone(), st.export_name.clone()), d);
                }
            }
        }
        Ok(this)
    }

    pub fn resolve_import(&self, from_rel: &str, specifier: &str) -> Option<String> {
        let abs = self.repo_root_norm.join(from_rel.replace('\\', "/"));
        let res = self.auto_resolver.resolve_file(&abs, specifier).ok().or_else(|| self.manual_resolver.as_ref()?.resolve(abs.parent()?, specifier).ok())?;
        let norm = normalize_disk_path(res.path());
        let mut segs = Vec::new();
        for c in strip_root_ci(&norm, &self.repo_root_norm)?.components() {
            let Component::Normal(s) = c else { return None };
            segs.push(s.to_str().filter(|s| !PRUNE_ALWAYS.contains(s))?);
        }
        (!segs.is_empty()).then(|| segs.join("/"))
    }
    pub fn resolve_auto_import(&self, ident: &str) -> Option<String> { self.t.auto_imports.get(ident).map(|(f, _)| f.clone()) }
    pub fn rewrite_client_url(&self, raw_url: &str) -> String { self.rewrite_url_with_base(raw_url, self.t.default_base_url.as_deref()) }

    pub(crate) fn rewrite_url_with_base(&self, raw_url: &str, base_override: Option<&str>) -> String {
        let mut s = raw_url.trim().split('?').next().unwrap_or("").split('#').next().unwrap_or("");
        if let Some(i) = s.find("://") { let r = &s[i + 3..]; s = r.find('/').map_or("/", |k| &r[k..]); }
        let mut path = norm_slashes(s);
        if let Some(b) = base_override.or(self.t.default_base_url.as_deref()).map(norm_slashes).filter(|b| b != "/" && !seg_pref(&path, b)) {
            if !self.t.proxy_rewrites.iter().any(|(src, dst)| seg_pref(&path, src) || (!dst.is_empty() && dst != "/" && seg_pref(&path, dst))) { path = norm_slashes(&format!("{b}/{path}")); }
        }
        self.t.proxy_rewrites.iter().find(|(from, _)| seg_pref(&path, from)).map_or(path.clone(), |(from, to)| norm_slashes(&format!("{to}{}", &path[from.len()..])))
    }

    pub(crate) fn unwind_export(&self, start_file: &str, symbol: &str) -> (String, String) {
        let (mut cf, mut cs, mut vis) = (start_file.to_string(), symbol.to_string(), HashSet::new());
        for _ in 0..8 {
            if !vis.insert((cf.clone(), cs.clone())) { break; }
            if let Some((tf, ts)) = self.t.named_reexports.get(&(cf.clone(), cs.clone())) { (cf, cs) = (tf.clone(), ts.clone()); continue; }
            if self.t.defined_exports.get(&cf).is_some_and(|s| s.contains(&cs)) { return (cf, cs); }
            let Some(ts) = self.t.star_reexports.get(&cf) else { break };
            if let Some(hit) = ts.iter().find_map(|tf| { let r = self.unwind_export(tf, &cs); self.t.defined_exports.get(&r.0).is_some_and(|s| s.contains(&r.1)).then_some(r) }) { return hit; }
            if ts.len() == 1 { cf = ts[0].clone(); } else { break; }
        }
        (cf, cs)
    }

    pub fn resolve_import_symbol(&self, from_rel: &str, spec: &str, sym: &str) -> Option<(String, String)> {
        let t = self.resolve_import(from_rel, spec)?;
        Some(if sym == "*" { (t, "*".into()) } else { self.unwind_export(&t, sym) })
    }
    pub(crate) fn lookup_http_wrapper_resolved(&self, f: &str, s: &str) -> Option<HttpWrapperSpec> { self.t.http_wrappers.get(&self.unwind_export(f, s)).cloned() }
    pub(crate) fn lookup_store(&self, f: &str, s: &str) -> Option<StoreSpec> { self.t.stores.get(&self.unwind_export(f, s)).cloned() }
    pub(crate) fn lookup_auto_import_store(&self, id: &str) -> Option<StoreSpec> { let (f, s) = self.t.auto_imports.get(id)?; self.lookup_store(f, s) }
    pub(crate) fn lookup_dto_fields(&self, f: &str, s: &str) -> Option<BTreeMap<String, String>> { self.t.dto_fields.get(&self.unwind_export(f, s)).cloned() }

    fn scan_env_file(&mut self, path: &Path) {
        let Ok(raw) = fs::read_to_string(path) else { return };
        for (k, v) in raw.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).filter_map(|l| l.split_once('=')) {
            let (key, val) = (k.trim().trim_start_matches("export ").trim().to_string(), v.trim().trim_matches(['"', '\'']).to_string());
            if ["BASE_API", "API_BASE", "BASE_URL"].iter().any(|p| key.contains(p)) && val.starts_with('/') && self.t.default_base_url.is_none() { self.t.default_base_url = Some(norm_slashes(&val)); }
            self.t.env_vars.insert(key, val);
        }
    }
    fn scan_proxy_config(&mut self, rel: &str) {
        let Ok(src) = fs::read_to_string(self.repo_root_norm.join(rel)) else { return };
        let alloc = Allocator::default();
        for stmt in &Parser::new(&alloc, &src, source_type_for_path(rel)).parse().program.body {
            match stmt {
                Statement::ExportDefaultDeclaration(ed) => { if let Some(e) = ed.declaration.as_expression() { find_proxy(e, &mut self.t.proxy_rewrites); } }
                Statement::ExpressionStatement(es) => find_proxy(&es.expression, &mut self.t.proxy_rewrites),
                Statement::VariableDeclaration(vd) => vd.declarations.iter().filter_map(|d| d.init.as_ref()).for_each(|e| find_proxy(e, &mut self.t.proxy_rewrites)),
                _ => {}
            }
        }
    }
    fn scan_auto_imports(&mut self, rel: &str) {
        let Ok(src) = fs::read_to_string(self.repo_root_norm.join(rel)) else { return };
        let alloc = Allocator::default();
        for stmt in &Parser::new(&alloc, &src, source_type_for_path(rel)).parse().program.body {
            let Statement::TSGlobalDeclaration(g) = stmt else { continue };
            for d in g.body.body.iter().filter_map(|s| match s { Statement::VariableDeclaration(vd) => Some(&vd.declarations), _ => None }).flatten() {
                if let (Some(id), Some((spec, exp))) = (d.id.get_identifier_name(), d.type_annotation.as_ref().and_then(|ta| extract_typeof_import(&ta.type_annotation))) {
                    if let Some(res) = self.resolve_import(rel, &spec) { self.t.auto_imports.insert(id.to_string(), (res, exp)); }
                }
            }
        }
    }

    fn prescan_code_file(&mut self, rel: &str, stubs: &mut Vec<FnCallStub>) {
        let Ok(src) = fs::read_to_string(self.repo_root_norm.join(rel)) else { return };
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, &src, source_type_for_path(rel)).parse();
        let (mut imports, mut local_axios) = (HashMap::new(), HashMap::new());
        for stmt in &ret.program.body {
            match stmt {
                Statement::ImportDeclaration(imp) => if let Some(res) = imp.source.value.as_str().and_then(|s| self.resolve_import(rel, s)) {
                    for sp in imp.specifiers.iter().flatten() {
                        let (loc, orig) = match sp {
                            ImportDeclarationSpecifier::ImportSpecifier(s) => (s.local.name.to_string(), s.imported.name().to_string()),
                            ImportDeclarationSpecifier::ImportDefaultSpecifier(s) => (s.local.name.to_string(), "default".into()),
                            ImportDeclarationSpecifier::ImportNamespaceSpecifier(s) => (s.local.name.to_string(), "*".into()),
                        };
                        imports.insert(loc, (res.clone(), orig));
                    }
                },
                Statement::ExportAllDeclaration(ea) => if let Some(t) = ea.source.value.as_str().and_then(|s| self.resolve_import(rel, s)) { self.t.star_reexports.entry(rel.into()).or_default().push(t); },
                Statement::ExportFromDeclaration(ef) => if let Some(t) = ef.source.value.as_str().and_then(|s| self.resolve_import(rel, s)) {
                    for s in &ef.specifiers { self.t.named_reexports.insert((rel.into(), s.exported.name().to_string()), (t.clone(), s.local.name().to_string())); }
                },
                _ => if let Some((decl, is_exp)) = stmt_decl(stmt) {
                    let exps = self.t.defined_exports.entry(rel.into()).or_default();
                    match decl {
                        Declaration::TSInterfaceDeclaration(d) if is_exp => { exps.insert(d.id.name.to_string()); }
                        Declaration::TSTypeAliasDeclaration(d) if is_exp => { exps.insert(d.id.name.to_string()); }
                        Declaration::TSEnumDeclaration(e) if is_exp => { exps.insert(e.id.name.to_string()); }
                        Declaration::FunctionDeclaration(f) => if let Some(id) = &f.id {
                            if is_exp { exps.insert(id.name.to_string()); }
                            push_stub(rel, id.name.as_str(), &f.params, f.body.as_deref(), None, &imports, &local_axios, stubs);
                        },
                        Declaration::VariableDeclaration(vd) => for d in &vd.declarations {
                            let (Some(vn), Some(init)) = (d.id.get_identifier_name().map(|s| s.to_string()), d.init.as_ref().map(Expression::get_inner_expression)) else { continue };
                            if is_exp { exps.insert(vn.clone()); }
                            match init {
                                Expression::CallExpression(c) => if let Some(base) = match_axios_create(c, &self.t.env_vars) {
                                    if self.t.default_base_url.is_none() { self.t.default_base_url = base.clone(); }
                                    local_axios.insert(vn.clone(), base.clone());
                                    self.t.http_wrappers.insert((rel.into(), vn), HttpWrapperSpec { config_param: Some(0), base_url: base, ..Default::default() });
                                } else if let Some((spec, _)) = match_store_def(&vn, c) { self.t.stores.insert((rel.into(), vn), spec); },
                                Expression::ArrowFunctionExpression(af) => {
                                    let fb = match &af.body { ArrowFunctionBody::FunctionBody(b) => Some(&**b), _ => None };
                                    push_stub(rel, &vn, &af.params, fb, af.body.as_expression(), &imports, &local_axios, stubs);
                                }
                                Expression::FunctionExpression(f) => push_stub(rel, &vn, &f.params, f.body.as_deref(), None, &imports, &local_axios, stubs),
                                _ => {}
                            }
                        },
                        _ => {}
                    }
                },
            }
        }
        for (k, _, v) in collect_program_dtos(&ret.program, &|_| None) { self.t.dto_fields.insert((rel.into(), k), v); }
    }
}

fn push_stub(
    rel: &str, exp: &str, params: &FormalParameters<'_>, fb: Option<&FunctionBody<'_>>, expr_body: Option<&Expression<'_>>,
    imports: &HashMap<String, (String, String)>, local_axios: &HashMap<String, Option<String>>, stubs: &mut Vec<FnCallStub>,
) {
    let pnames: Vec<String> = params.items.iter().map(|p| p.pattern.get_identifier_name().map_or_else(String::new, |s| s.to_string())).collect();
    let call_e = expr_body.or_else(|| fb?.statements.iter().find_map(|s| match s { Statement::ReturnStatement(r) => r.argument.as_ref(), Statement::ExpressionStatement(e) => Some(&e.expression), _ => None }));
    let Some(Expression::CallExpression(call)) = call_e.map(Expression::get_inner_expression) else { return };
    let args = call.arguments.iter().filter_map(Argument::as_expression).map(|a| build_bind(a, &pnames)).collect();
    let (raw_obj, prop) = match call.callee.get_inner_expression() {
        Expression::Identifier(id) => (id.name.to_string(), None),
        Expression::StaticMemberExpression(sm) => (sm.object.get_identifier_reference().map(|i| i.name.to_string()).unwrap_or_default(), Some(sm.property.name.to_string())),
        _ => return,
    };
    if raw_obj.is_empty() { return; }
    let (callee_file, callee_name) = match imports.get(&raw_obj) {
        Some((f, orig)) if orig != "*" && prop.is_none() => (Some(f.clone()), orig.clone()),
        Some((f, _)) => (Some(f.clone()), raw_obj.clone()), None => (None, raw_obj.clone()),
    };
    stubs.push(FnCallStub { file: rel.into(), export_name: exp.into(), callee_file, callee_name, callee_prop: prop, local_axios_base: local_axios.get(&raw_obj).cloned(), args });
}

pub(crate) fn builtin_seed_spec(name: &str, prop: Option<&str>, axios_base: Option<Option<String>>) -> Option<HttpWrapperSpec> {
    if name == "fetch" && prop.is_none() { return Some(HttpWrapperSpec { method: Some("GET".into()), url_param: Some(0), ..Default::default() }); }
    if name == "axios" || axios_base.is_some() {
        let base_url = axios_base.flatten();
        return match prop {
            None | Some("request") => Some(HttpWrapperSpec { config_param: Some(0), base_url, ..Default::default() }),
            Some(p) => Some(HttpWrapperSpec { method: Some(http_method_from_prop(p)?), url_param: Some(0), data_param: Some(1), base_url, ..Default::default() }),
        };
    }
    None
}

fn build_bind(expr: &Expression<'_>, params: &[String]) -> ArgBind {
    match expr.get_inner_expression() {
        Expression::Identifier(id) => params.iter().position(|p| p == id.name.as_str()).map_or(ArgBind::Other, ArgBind::Param),
        Expression::StringLiteral(s) => s.value.as_str().map_or(ArgBind::Other, |v| ArgBind::Lit(v.to_string())),
        Expression::TemplateLiteral(tpl) => ArgBind::Lit(template_to_raw_url(tpl)),
        Expression::ObjectExpression(obj) => ArgBind::Obj(obj.properties.iter().filter_map(|p| p.as_property().and_then(|op| Some((key_str(&op.key)?, build_bind(&op.value, params))))).collect()),
        _ => ArgBind::Other,
    }
}

fn derive_wrapper_spec(parent: &HttpWrapperSpec, prop: Option<&str>, args: &[ArgBind]) -> Option<HttpWrapperSpec> {
    let mut out = HttpWrapperSpec { method: prop.and_then(http_method_from_prop).or_else(|| parent.method.clone()), fixed_url: parent.fixed_url.clone(), base_url: parent.base_url.clone(), ..Default::default() };
    if let Some(ci) = parent.config_param {
        match args.get(ci)? {
            ArgBind::Param(p) => out.config_param = Some(*p),
            ArgBind::Obj(es) => for (k, v) in es {
                match (k.as_str(), v) {
                    ("url", ArgBind::Param(p)) => out.url_param = Some(*p), ("url", ArgBind::Lit(s)) => out.fixed_url = Some(s.clone()),
                    ("method", ArgBind::Lit(m)) => out.method = Some(m.to_ascii_uppercase()), ("method", ArgBind::Param(p)) => out.method_param = Some(*p),
                    ("data" | "params" | "body", ArgBind::Param(p)) => out.data_param = Some(*p), _ => {}
                }
            },
            _ => return None,
        }
    } else {
        if let Some(ui) = parent.url_param {
            match args.get(ui) { Some(ArgBind::Param(p)) => out.url_param = Some(*p), Some(ArgBind::Lit(s)) => out.fixed_url = Some(s.clone()), _ if out.fixed_url.is_none() => return None, _ => {} }
        }
        if let Some(ArgBind::Lit(m)) = parent.method_param.and_then(|i| args.get(i)) { out.method = Some(m.to_ascii_uppercase()); }
        if let Some(ArgBind::Param(p)) = parent.method_param.and_then(|i| args.get(i)) { out.method_param = Some(*p); }
        if let Some(ArgBind::Param(p)) = parent.data_param.and_then(|i| args.get(i)) { out.data_param = Some(*p); }
    }
    (out.config_param.is_some() || out.url_param.is_some() || out.fixed_url.is_some()).then_some(out)
}
pub(crate) fn http_method_from_prop(prop: &str) -> Option<String> {
    match prop.to_ascii_lowercase().as_str() { "get" | "post" | "put" | "delete" | "patch" | "head" | "options" => Some(prop.to_ascii_uppercase()), "del" => Some("DELETE".into()), _ => None }
}
fn find_proxy(expr: &Expression<'_>, out: &mut Vec<(String, String)>) {
    match expr.get_inner_expression() {
        Expression::CallExpression(c) => c.arguments.iter().filter_map(Argument::as_expression).for_each(|a| find_proxy(a, out)),
        Expression::ArrowFunctionExpression(af) => { if let Some(e) = af.body.as_expression() { find_proxy(e, out); } }
        Expression::ObjectExpression(obj) => for p in obj.properties.iter().filter_map(ObjectPropertyKind::as_property) {
            if !p.key.is_specific_static_name("proxy") { find_proxy(&p.value, out); continue; }
            let Expression::ObjectExpression(pobj) = p.value.get_inner_expression() else { continue };
            for ep in pobj.properties.iter().filter_map(ObjectPropertyKind::as_property) {
                let (Some(pref), Expression::ObjectExpression(cfg)) = (key_str(&ep.key), ep.value.get_inner_expression()) else { continue };
                let from = format!("/{}", pref.trim_matches(['^', '/']));
                if let Some(rw) = obj_prop(cfg, "rewrite").and_then(extract_replace_arg) { out.push((from, rw)); }
                else if let Some(Expression::ObjectExpression(pr)) = obj_prop(cfg, "pathRewrite").map(Expression::get_inner_expression) {
                    for rp in pr.properties.iter().filter_map(ObjectPropertyKind::as_property) { if let Some(to) = expr_to_url_string(&rp.value) { out.push((from.clone(), to)); } }
                }
            }
        },
        _ => {}
    }
}

fn extract_replace_arg(expr: &Expression<'_>) -> Option<String> {
    match expr.get_inner_expression() {
        Expression::ArrowFunctionExpression(af) => af.body.as_expression().and_then(extract_replace_arg).or_else(|| match &af.body {
            ArrowFunctionBody::FunctionBody(fb) => fb.statements.iter().find_map(|s| match s { Statement::ReturnStatement(r) => r.argument.as_ref().and_then(extract_replace_arg), _ => None }), _ => None,
        }),
        Expression::CallExpression(c) => match c.callee.get_inner_expression() { Expression::StaticMemberExpression(sm) if sm.property.name == "replace" => c.arguments.get(1)?.as_expression().and_then(expr_to_url_string), _ => None },
        _ => None,
    }
}
fn extract_typeof_import(ty: &TSType<'_>) -> Option<(String, String)> {
    match ty {
        TSType::TSIndexedAccessType(idx) => Some((extract_typeof_import(&idx.object_type)?.0, match &idx.index_type { TSType::TSLiteralType(l) => match &l.literal { TSLiteral::StringLiteral(s) => s.value.as_str()?.to_string(), _ => "default".into() }, _ => "default".into() })),
        TSType::TSTypeQuery(q) => match &q.expr_name { TSTypeQueryExprName::TSImportType(i) => Some((i.source.value.as_str()?.to_string(), "default".into())), _ => None },
        TSType::TSImportType(i) => Some((i.source.value.as_str()?.to_string(), match &i.qualifier { Some(TSImportTypeQualifier::Identifier(id)) => id.name.to_string(), _ => "default".into() })),
        _ => None,
    }
}
fn collect_files(root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for e in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fnm) = (e.file_type(), e.file_name()) else { continue };
        let Some(ns) = fnm.to_str() else { continue };
        if ft.is_dir() && !PRUNE_ALWAYS.contains(&ns) && !ns.starts_with('.') { collect_files(root, &e.path(), out)?; }
        else if ft.is_file() && !ns.starts_with("~$") {
            if let Ok(rel) = e.path().strip_prefix(root) {
                let p: Vec<&str> = rel.components().filter_map(|c| match c { Component::Normal(s) => s.to_str(), _ => None }).collect();
                if !p.is_empty() { out.push(p.join("/")); }
            }
        }
    }
    Ok(())
}
fn normalize_disk_path(p: &Path) -> PathBuf {
    let c = fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf());
    let s = c.to_string_lossy();
    s.strip_prefix(r"\\?\UNC\").map(|r| PathBuf::from(format!(r"\\{r}"))).or_else(|| s.strip_prefix(r"\\?\").map(PathBuf::from)).unwrap_or(c)
}
fn strip_root_ci<'a>(path: &'a Path, root: &Path) -> Option<&'a Path> {
    path.strip_prefix(root).ok().or_else(|| { let (ps, rs) = (path.to_str()?, root.to_str()?); (ps.len() > rs.len() && ps[..rs.len()].eq_ignore_ascii_case(rs)).then(|| Path::new(ps[rs.len()..].trim_start_matches(['/', '\\']))) })
}
fn norm_slashes(s: &str) -> String { let v: Vec<&str> = s.split('/').filter(|p| !p.is_empty()).collect(); if v.is_empty() { "/".into() } else { format!("/{}", v.join("/")) } }
fn seg_pref(path: &str, pref: &str) -> bool { !pref.is_empty() && pref != "/" && (path == pref || path.starts_with(&format!("{pref}/"))) }
