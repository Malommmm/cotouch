use std::collections::HashMap;
use std::fs;
use std::path::Path;

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;

use super::config::{extract_typeof_import, find_proxy};
use super::wrappers::{push_stub, FnCallStub};
use super::{HttpWrapperSpec, TsModuleResolver};
use crate::extractors::ts_contracts::{
    collect_program_dtos, match_axios_create, match_store_def, stmt_decl,
};
use crate::extractors::{
    is_external_url, is_minified, read_lossy, rel_under_root, source_type_for_path, PRUNE_ALWAYS,
};
use crate::Result;

impl TsModuleResolver {
    pub(super) fn scan_env_file(&mut self, path: &Path) {
        let Some(raw) = read_lossy(path) else { return };
        for (k, v) in raw
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty() && !l.starts_with('#'))
            .filter_map(|l| l.split_once('='))
        {
            let (key, val) = (
                k.trim().trim_start_matches("export ").trim().to_string(),
                v.trim().trim_matches(['"', '\'']).to_string(),
            );
            if ["BASE_API", "API_BASE", "BASE_URL"]
                .iter()
                .any(|p| key.contains(p))
                && val.starts_with('/')
                && self.t.default_base_url.is_none()
            {
                self.t.default_base_url = Some(norm_slashes(&val));
            }
            self.t.env_vars.insert(key, val);
        }
    }
    pub(super) fn scan_proxy_config(&mut self, rel: &str) {
        let Some(src) = read_lossy(&self.repo_root_norm.join(rel)) else {
            return;
        };
        let alloc = Allocator::default();
        for stmt in &Parser::new(&alloc, &src, source_type_for_path(rel))
            .parse()
            .program
            .body
        {
            match stmt {
                Statement::ExportDefaultDeclaration(ed) => {
                    if let Some(e) = ed.declaration.as_expression() {
                        find_proxy(e, &mut self.t.proxy_rewrites);
                    }
                }
                Statement::ExpressionStatement(es) => {
                    find_proxy(&es.expression, &mut self.t.proxy_rewrites)
                }
                Statement::VariableDeclaration(vd) => vd
                    .declarations
                    .iter()
                    .filter_map(|d| d.init.as_ref())
                    .for_each(|e| find_proxy(e, &mut self.t.proxy_rewrites)),
                _ => {}
            }
        }
    }
    pub(super) fn scan_auto_imports(&mut self, rel: &str) {
        let Some(src) = read_lossy(&self.repo_root_norm.join(rel)) else {
            return;
        };
        let alloc = Allocator::default();
        for stmt in &Parser::new(&alloc, &src, source_type_for_path(rel))
            .parse()
            .program
            .body
        {
            let Statement::TSGlobalDeclaration(g) = stmt else {
                continue;
            };
            for d in g
                .body
                .body
                .iter()
                .filter_map(|s| match s {
                    Statement::VariableDeclaration(vd) => Some(&vd.declarations),
                    _ => None,
                })
                .flatten()
            {
                if let (Some(id), Some((spec, exp))) = (
                    d.id.get_identifier_name(),
                    d.type_annotation
                        .as_ref()
                        .and_then(|ta| extract_typeof_import(&ta.type_annotation)),
                ) {
                    if let Some(res) = self.resolve_import(rel, &spec) {
                        self.t.auto_imports.insert(id.to_string(), (res, exp));
                    }
                }
            }
        }
    }
    fn prescan_expr_def(
        &mut self,
        rel: &str,
        vn: &str,
        is_exp: bool,
        init: &Expression<'_>,
        imports: &HashMap<String, (String, String)>,
        local_axios: &mut HashMap<String, Option<String>>,
        stubs: &mut Vec<FnCallStub>,
        aliases: &mut Vec<(String, String, String)>,
    ) {
        match init.get_inner_expression() {
            Expression::Identifier(id) if is_exp => {
                if let Some((tf, orig)) = imports.get(id.name.as_str()) {
                    self.t
                        .named_reexports
                        .insert((rel.into(), vn.into()), (tf.clone(), orig.clone()));
                } else {
                    aliases.push((rel.into(), vn.into(), id.name.to_string()));
                }
            }
            Expression::CallExpression(c) => {
                if let Some(base) = match_axios_create(c, &self.t.env_vars) {
                    if self.t.default_base_url.is_none()
                        && base.as_deref().is_some_and(|b| !is_external_url(b))
                    {
                        self.t.default_base_url = base.clone();
                    }
                    local_axios.insert(vn.into(), base.clone());
                    self.t.http_wrappers.insert(
                        (rel.into(), vn.into()),
                        HttpWrapperSpec {
                            is_axios: true,
                            config_param: Some(0),
                            base_url: base,
                            ..Default::default()
                        },
                    );
                } else if let Some((spec, _)) = match_store_def(vn, c) {
                    self.t.stores.insert((rel.into(), vn.into()), spec);
                }
            }
            Expression::ArrowFunctionExpression(af) => {
                let fb = match &af.body {
                    ArrowFunctionBody::FunctionBody(b) => Some(&**b),
                    _ => None,
                };
                push_stub(
                    rel,
                    vn,
                    &af.params,
                    fb,
                    af.body.as_expression(),
                    imports,
                    local_axios,
                    stubs,
                );
            }
            Expression::FunctionExpression(f) => push_stub(
                rel,
                vn,
                &f.params,
                f.body.as_deref(),
                None,
                imports,
                local_axios,
                stubs,
            ),
            _ => {}
        }
    }
    pub(super) fn prescan_code_file(
        &mut self,
        rel: &str,
        stubs: &mut Vec<FnCallStub>,
        aliases: &mut Vec<(String, String, String)>,
    ) {
        let Some(src) = read_lossy(&self.repo_root_norm.join(rel)) else {
            return;
        };
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, &src, source_type_for_path(rel)).parse();
        let (mut imports, mut local_axios) = (HashMap::new(), HashMap::new());
        for stmt in &ret.program.body {
            match stmt {
                Statement::ImportDeclaration(imp) => {
                    let src_s = imp.source.value.as_str();
                    let resolved = src_s.and_then(|s| {
                        (s != "axios")
                            .then(|| self.resolve_import(rel, s))
                            .flatten()
                    });
                    for sp in imp.specifiers.iter().flatten() {
                        let (loc, orig) = match sp {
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
                        if src_s == Some("axios") && matches!(orig.as_str(), "default" | "*") {
                            local_axios.insert(loc, None);
                        } else if let Some(r) = &resolved {
                            imports.insert(loc, (r.clone(), orig));
                        }
                    }
                }
                Statement::ExportAllDeclaration(ea) => {
                    if let Some(t) = ea
                        .source
                        .value
                        .as_str()
                        .and_then(|s| self.resolve_import(rel, s))
                    {
                        self.t.star_reexports.entry(rel.into()).or_default().push(t);
                    }
                }
                Statement::ExportFromDeclaration(ef) => {
                    if let Some(t) = ef
                        .source
                        .value
                        .as_str()
                        .and_then(|s| self.resolve_import(rel, s))
                    {
                        for s in &ef.specifiers {
                            self.t.named_reexports.insert(
                                (rel.into(), s.exported.name().to_string()),
                                (t.clone(), s.local.name().to_string()),
                            );
                        }
                    }
                }
                Statement::ExportDefaultDeclaration(ed) => {
                    self.t
                        .defined_exports
                        .entry(rel.into())
                        .or_default()
                        .insert("default".into());
                    match &ed.declaration {
                        ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                            push_stub(
                                rel,
                                "default",
                                &f.params,
                                f.body.as_deref(),
                                None,
                                &imports,
                                &local_axios,
                                stubs,
                            );
                            if let Some(id) = &f.id {
                                aliases.push((rel.into(), id.name.to_string(), "default".into()));
                            }
                        }
                        _ => {
                            if let Some(e) = ed.declaration.as_expression() {
                                self.prescan_expr_def(
                                    rel,
                                    "default",
                                    true,
                                    e,
                                    &imports,
                                    &mut local_axios,
                                    stubs,
                                    aliases,
                                );
                            }
                        }
                    }
                }
                _ => {
                    if let Some((decl, is_exp)) = stmt_decl(stmt) {
                        match decl {
                            Declaration::TSInterfaceDeclaration(d) if is_exp => {
                                self.t
                                    .defined_exports
                                    .entry(rel.into())
                                    .or_default()
                                    .insert(d.id.name.to_string());
                            }
                            Declaration::TSTypeAliasDeclaration(d) if is_exp => {
                                self.t
                                    .defined_exports
                                    .entry(rel.into())
                                    .or_default()
                                    .insert(d.id.name.to_string());
                            }
                            Declaration::TSEnumDeclaration(e) if is_exp => {
                                self.t
                                    .defined_exports
                                    .entry(rel.into())
                                    .or_default()
                                    .insert(e.id.name.to_string());
                            }
                            Declaration::FunctionDeclaration(f) => {
                                if let Some(id) = &f.id {
                                    if is_exp {
                                        self.t
                                            .defined_exports
                                            .entry(rel.into())
                                            .or_default()
                                            .insert(id.name.to_string());
                                    }
                                    push_stub(
                                        rel,
                                        id.name.as_str(),
                                        &f.params,
                                        f.body.as_deref(),
                                        None,
                                        &imports,
                                        &local_axios,
                                        stubs,
                                    );
                                }
                            }
                            Declaration::VariableDeclaration(vd) => {
                                for d in &vd.declarations {
                                    let (Some(vn), Some(init)) = (
                                        d.id.get_identifier_name().map(|s| s.to_string()),
                                        d.init.as_ref(),
                                    ) else {
                                        continue;
                                    };
                                    if is_exp {
                                        self.t
                                            .defined_exports
                                            .entry(rel.into())
                                            .or_default()
                                            .insert(vn.clone());
                                    }
                                    self.prescan_expr_def(
                                        rel,
                                        &vn,
                                        is_exp,
                                        init,
                                        &imports,
                                        &mut local_axios,
                                        stubs,
                                        aliases,
                                    );
                                }
                            }
                            _ => {}
                        }
                    }
                }
            }
        }
        for (k, _, v) in collect_program_dtos(&ret.program, &|_| None) {
            self.t.dto_fields.insert((rel.into(), k), v);
        }
    }
}

pub(super) fn collect_files(root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for e in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fnm) = (e.file_type(), e.file_name()) else {
            continue;
        };
        let Some(ns) = fnm.to_str() else { continue };
        if ft.is_dir() && !PRUNE_ALWAYS.contains(&ns) && !ns.starts_with('.') {
            collect_files(root, &e.path(), out)?;
        } else if ft.is_file() && !ns.starts_with("~$") && !is_minified(ns) {
            if let Some(rel) = rel_under_root(&e.path(), root) {
                out.push(rel);
            }
        }
    }
    Ok(())
}
pub(super) fn norm_slashes(s: &str) -> String {
    let v: Vec<&str> = s.split('/').filter(|p| !p.is_empty()).collect();
    if v.is_empty() {
        "/".into()
    } else {
        format!("/{}", v.join("/"))
    }
}
pub(super) fn seg_pref(path: &str, pref: &str) -> bool {
    !pref.is_empty() && pref != "/" && (path == pref || path.starts_with(&format!("{pref}/")))
}
