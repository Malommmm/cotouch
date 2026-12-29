use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::{Component, Path, PathBuf};

use oxc_resolver::{
    ResolveOptions, Resolver, TsconfigDiscovery, TsconfigOptions, TsconfigReferences,
};

use crate::extractors::{is_external_url, is_ts_js_ext, normalize_disk_path, rel_under_root};
use crate::Result;

mod config;
mod prescan;
mod wrappers;

pub(crate) use config::{find_proxy, http_method_from_prop};
use prescan::{collect_files, norm_slashes, seg_pref};
use wrappers::derive_wrapper_spec;
pub(crate) use wrappers::{apply_member_prop, builtin_seed_spec};

#[derive(Debug, Clone, Default)]
pub(crate) struct HttpWrapperSpec {
    pub is_axios: bool,
    pub is_axios_query_cfg: bool,
    pub method: Option<String>,
    pub default_method: Option<String>,
    pub fixed_url: Option<String>,
    pub url_param: Option<usize>,
    pub method_param: Option<usize>,
    pub data_param: Option<usize>,
    pub config_param: Option<usize>,
    pub base_url: Option<String>,
}
#[derive(Debug, Clone)]
pub(crate) struct StoreSpec {
    pub store_node_id: String,
    pub actions: BTreeSet<String>,
    pub members: BTreeSet<String>,
    pub members_incomplete: bool,
}
#[derive(Debug, Default)]
struct WorkspaceTables {
    env_vars: HashMap<String, String>,
    default_base_url: Option<String>,
    proxy_rewrites: Vec<(String, String)>,
    auto_imports: HashMap<String, (String, String)>,
    star_reexports: HashMap<String, Vec<String>>,
    named_reexports: HashMap<(String, String), (String, String)>,
    defined_exports: HashMap<String, HashSet<String>>,
    http_wrappers: HashMap<(String, String), HttpWrapperSpec>,
    stores: HashMap<(String, String), StoreSpec>,
    dto_fields: HashMap<(String, String), BTreeMap<String, String>>,
}
#[derive(Debug)]
pub struct TsModuleResolver {
    repo_root_norm: PathBuf,
    auto_resolver: Resolver,
    manual_resolver: Option<Resolver>,
    t: WorkspaceTables,
}

impl TsModuleResolver {
    pub fn discover(repo_root: &Path) -> Result<Self> {
        let repo_root_norm = normalize_disk_path(repo_root);
        let exts = [
            ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
            ".d.ts", ".json",
        ]
        .into_iter()
        .map(String::from)
        .collect();
        let alias = vec![
            (
                ".js".into(),
                vec![".ts".into(), ".tsx".into(), ".js".into()],
            ),
            (".jsx".into(), vec![".tsx".into(), ".jsx".into()]),
            (".mjs".into(), vec![".mts".into(), ".mjs".into()]),
        ];
        let base = ResolveOptions {
            extensions: exts,
            extension_alias: alias,
            condition_names: ["import", "require", "default", "types"]
                .into_iter()
                .map(String::from)
                .collect(),
            node_path: false,
            ..ResolveOptions::default()
        };
        let auto_resolver = Resolver::new(ResolveOptions {
            tsconfig: Some(TsconfigDiscovery::Auto),
            ..base.clone()
        });
        let tc = repo_root_norm.join("tsconfig.json");
        let manual_resolver = tc.is_file().then(|| {
            Resolver::new(ResolveOptions {
                tsconfig: Some(TsconfigDiscovery::Manual(TsconfigOptions {
                    config_file: tc,
                    references: TsconfigReferences::Auto,
                })),
                ..base
            })
        });
        let mut this = Self {
            repo_root_norm: repo_root_norm.clone(),
            auto_resolver,
            manual_resolver,
            t: WorkspaceTables::default(),
        };
        let (mut files, mut code_files, mut auto_dts, mut stubs, mut aliases) =
            (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new());
        if repo_root_norm.is_dir() {
            collect_files(&repo_root_norm, &repo_root_norm, &mut files)?;
        }
        files.sort();
        for rel in files {
            let fnm = rel.rsplit('/').next().unwrap_or(&rel);
            if fnm == ".env" || fnm.starts_with(".env.") {
                this.scan_env_file(&repo_root_norm.join(&rel));
            } else if fnm.starts_with("vite.config.") || fnm.starts_with("vue.config.") {
                this.scan_proxy_config(&rel);
            } else if fnm == "auto-imports.d.ts" {
                auto_dts.push(rel);
            } else if is_ts_js_ext(&rel, false) {
                code_files.push(rel);
            }
        }
        this.t
            .proxy_rewrites
            .sort_by(|a, b| b.0.len().cmp(&a.0.len()));
        for rel in auto_dts {
            this.scan_auto_imports(&rel);
        }
        for rel in &code_files {
            this.prescan_code_file(rel, &mut stubs, &mut aliases);
        }
        for _ in 0..4 {
            this.propagate_aliases(&aliases);
            for st in &stubs {
                if this
                    .t
                    .http_wrappers
                    .contains_key(&(st.file.clone(), st.export_name.clone()))
                {
                    continue;
                }
                let eff = builtin_seed_spec(
                    &st.callee_name,
                    st.callee_prop.as_deref(),
                    st.local_axios_base.clone(),
                )
                .or_else(|| {
                    let raw = match &st.callee_file {
                        Some(cf) => this.lookup_http_wrapper_resolved(cf, &st.callee_name)?,
                        None => this
                            .t
                            .http_wrappers
                            .get(&(st.file.clone(), st.callee_name.clone()))?
                            .clone(),
                    };
                    apply_member_prop(&raw, st.callee_prop.as_deref())
                });
                if let Some(d) =
                    eff.and_then(|p| derive_wrapper_spec(&p, &st.args, &st.param_defaults))
                {
                    this.t
                        .http_wrappers
                        .insert((st.file.clone(), st.export_name.clone()), d);
                }
            }
            this.propagate_aliases(&aliases);
        }
        Ok(this)
    }
    fn propagate_aliases(&mut self, aliases: &[(String, String, String)]) {
        for (f, exp, loc) in aliases {
            if let Some(s) = self.t.stores.get(&(f.clone(), loc.clone())).cloned() {
                self.t.stores.entry((f.clone(), exp.clone())).or_insert(s);
            }
            if let Some(w) = self.t.http_wrappers.get(&(f.clone(), loc.clone())).cloned() {
                self.t
                    .http_wrappers
                    .entry((f.clone(), exp.clone()))
                    .or_insert(w);
            }
        }
    }
    pub fn resolve_import(&self, from_rel: &str, specifier: &str) -> Option<String> {
        let clean_from = from_rel.replace('\\', "/");
        if !Path::new(&clean_from)
            .components()
            .all(|c| matches!(c, Component::Normal(_) | Component::CurDir))
        {
            return None;
        }
        let abs = self.repo_root_norm.join(&clean_from);
        let res = self
            .auto_resolver
            .resolve_file(&abs, specifier)
            .ok()
            .or_else(|| {
                self.manual_resolver
                    .as_ref()?
                    .resolve(abs.parent()?, specifier)
                    .ok()
            })?;
        rel_under_root(&normalize_disk_path(res.path()), &self.repo_root_norm)
    }
    pub fn resolve_auto_import(&self, ident: &str) -> Option<String> {
        self.t.auto_imports.get(ident).map(|(f, _)| f.clone())
    }
    pub fn rewrite_client_url(&self, raw_url: &str) -> String {
        self.rewrite_url_with_base(raw_url, self.t.default_base_url.as_deref())
    }
    pub(crate) fn env_vars(&self) -> &HashMap<String, String> {
        &self.t.env_vars
    }
    pub(crate) fn rewrite_url_with_base(
        &self,
        raw_url: &str,
        base_override: Option<&str>,
    ) -> String {
        let s = raw_url
            .trim()
            .split('?')
            .next()
            .unwrap_or("")
            .split('#')
            .next()
            .unwrap_or("");
        if is_external_url(s) {
            return s.trim_end_matches('/').to_string();
        }
        if let Some(b) = base_override.filter(|b| is_external_url(b)) {
            return format!("{}/{}", b.trim_end_matches('/'), s.trim_start_matches('/'));
        }
        let mut path = norm_slashes(s);
        if let Some(b) = base_override
            .map(norm_slashes)
            .filter(|b| b != "/" && !seg_pref(&path, b))
        {
            if !self.t.proxy_rewrites.iter().any(|(src, dst)| {
                seg_pref(&path, src) || (!dst.is_empty() && dst != "/" && seg_pref(&path, dst))
            }) {
                path = norm_slashes(&format!("{b}/{path}"));
            }
        }
        self.t
            .proxy_rewrites
            .iter()
            .find(|(from, _)| seg_pref(&path, from))
            .map_or(path.clone(), |(from, to)| {
                norm_slashes(&format!("{to}{}", &path[from.len()..]))
            })
    }
    pub(crate) fn has_reexports(&self, rel: &str) -> bool {
        self.t.star_reexports.contains_key(rel)
            || self.t.named_reexports.keys().any(|(f, _)| f == rel)
    }
    pub(crate) fn has_star_reexports(&self, rel: &str) -> bool {
        self.t
            .star_reexports
            .get(rel)
            .is_some_and(|v| !v.is_empty())
    }
    pub(crate) fn star_reexport_targets_recursive(&self, start_rel: &str) -> Vec<String> {
        let (mut out, mut vis, mut stack) =
            (Vec::new(), HashSet::new(), vec![start_rel.to_string()]);
        vis.insert(start_rel.to_string());
        while let Some(cur) = stack.pop() {
            if let Some(targets) = self.t.star_reexports.get(&cur) {
                for t in targets {
                    if vis.insert(t.clone()) {
                        out.push(t.clone());
                        stack.push(t.clone());
                    }
                }
            }
        }
        out
    }
    pub(crate) fn unwind_export(&self, start_file: &str, symbol: &str) -> (String, String) {
        let (mut cf, mut cs, mut vis) =
            (start_file.to_string(), symbol.to_string(), HashSet::new());
        for _ in 0..8 {
            if !vis.insert((cf.clone(), cs.clone())) {
                break;
            }
            if let Some((tf, ts)) = self.t.named_reexports.get(&(cf.clone(), cs.clone())) {
                (cf, cs) = (tf.clone(), ts.clone());
                continue;
            }
            if self
                .t
                .defined_exports
                .get(&cf)
                .is_some_and(|s| s.contains(&cs))
            {
                return (cf, cs);
            }
            let Some(ts) = self.t.star_reexports.get(&cf) else {
                break;
            };
            if let Some(hit) = ts.iter().find_map(|tf| {
                let r = self.unwind_export(tf, &cs);
                self.t
                    .defined_exports
                    .get(&r.0)
                    .is_some_and(|s| s.contains(&r.1))
                    .then_some(r)
            }) {
                return hit;
            }
            let has_own = self
                .t
                .defined_exports
                .get(&cf)
                .is_some_and(|s| !s.is_empty());
            if ts.len() == 1 && !has_own {
                cf = ts[0].clone();
            } else {
                break;
            }
        }
        (cf, cs)
    }
    pub fn resolve_import_symbol(
        &self,
        from_rel: &str,
        spec: &str,
        sym: &str,
    ) -> Option<(String, String)> {
        let t = self.resolve_import(from_rel, spec)?;
        Some(if sym == "*" {
            (t, "*".into())
        } else {
            self.unwind_export(&t, sym)
        })
    }
    pub(crate) fn lookup_http_wrapper_resolved(&self, f: &str, s: &str) -> Option<HttpWrapperSpec> {
        self.t
            .http_wrappers
            .get(&(f.into(), s.into()))
            .cloned()
            .or_else(|| self.t.http_wrappers.get(&self.unwind_export(f, s)).cloned())
    }
    pub(crate) fn lookup_store(&self, f: &str, s: &str) -> Option<StoreSpec> {
        self.t
            .stores
            .get(&(f.into(), s.into()))
            .cloned()
            .or_else(|| self.t.stores.get(&self.unwind_export(f, s)).cloned())
    }
    pub(crate) fn lookup_auto_import_store(&self, id: &str) -> Option<StoreSpec> {
        let (f, s) = self.t.auto_imports.get(id)?;
        self.lookup_store(f, s)
    }
    pub(crate) fn lookup_dto_fields(&self, f: &str, s: &str) -> Option<BTreeMap<String, String>> {
        self.t
            .dto_fields
            .get(&(f.into(), s.into()))
            .cloned()
            .or_else(|| self.t.dto_fields.get(&self.unwind_export(f, s)).cloned())
    }
}
