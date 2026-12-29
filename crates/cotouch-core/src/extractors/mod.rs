use crate::{
    schema::{ExtractedUnit, NodeRole},
    Result,
};
use oxc_span::{SourceType, Span};
use serde_json::Value;
use std::{
    fs,
    path::{Component, Path, PathBuf},
};

pub mod gateway;
pub mod go_web;
pub mod jvm_model;
pub mod jvm_spring;
pub mod mybatis_xml;
pub mod py_fastapi;
pub mod rust_axum_sqlx;
pub mod rust_tauri;
pub mod sfc_svelte;
pub mod sfc_vue;
pub mod ts_contracts;
pub mod ts_nextjs;
pub mod ts_orm_query;
pub mod ts_resolver;
pub mod uniapp;
pub use gateway::GatewayRewriteChain;
pub use go_web::GoWebExtractor;
pub use jvm_model::{JvmFieldMeta, JvmMethodDecl, JvmModelExtractor, JvmTypeSummary};
pub use jvm_spring::extract_jvm_spring_workspace;
pub use mybatis_xml::{extract_mybatis_and_sql_workspace, MybatisWorkspaceSummary};
pub use py_fastapi::PyFastApiExtractor;
pub use rust_axum_sqlx::ingest_rust_sqlx_and_passive_contracts;
pub use rust_tauri::{discover_rust_crate_roots, RustTauriExtractor};
pub use sfc_svelte::SvelteRegionExtractor;
pub use sfc_vue::VueTsxRegionExtractor;
pub use ts_contracts::TsContractsExtractor;
pub use ts_nextjs::NextJsExtractor;
pub use ts_orm_query::TsOrmQueryExtractor;
pub use ts_resolver::TsModuleResolver;

pub const PRUNE_ALWAYS: &[&str] = &[
    "node_modules",
    "target",
    "dist",
    "build",
    "unpackage",
    "uni_modules",
    "nativeplugins",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".git",
];
const NODE_SERVER_PKGS: &[&str] = &[
    "koa",
    "@koa/router",
    "express",
    "fastify",
    "hono",
    "@nestjs/core",
];
const FE_UI_PKGS: &[&str] = &[
    "vue",
    "react",
    "react-dom",
    "vue-router",
    "react-router",
    "react-router-dom",
    "svelte",
    "@sveltejs/kit",
    "@dcloudio/uni-app",
    "next",
    "nuxt",
    "pinia",
    "zustand",
    "@angular/core",
    "solid-js",
];

#[derive(Debug, Clone, Copy)]
pub struct RepoContext<'a> {
    pub repo_alias: &'a str,
    pub repo_root: &'a Path,
    pub is_node_server_pkg: bool,
}
impl<'a> RepoContext<'a> {
    pub fn new(repo_alias: &'a str, repo_root: &'a Path) -> Self {
        Self {
            repo_alias,
            repo_root,
            is_node_server_pkg: detect_is_node_server_pkg(repo_root),
        }
    }
    pub fn qualify_file(&self, rel_path: &str) -> String {
        let clean = rel_path.replace('\\', "/");
        if self.repo_alias.is_empty() || clean.starts_with(&format!("{}:", self.repo_alias)) {
            clean
        } else {
            format!("{}:{clean}", self.repo_alias)
        }
    }
}

pub(crate) fn read_lossy(path: &Path) -> Option<String> {
    fs::read(path)
        .ok()
        .map(|b| String::from_utf8_lossy(&b).into_owned())
}

pub fn detect_is_node_server_pkg(repo_root: &Path) -> bool {
    let Some(pkg) = read_lossy(&repo_root.join("package.json"))
        .and_then(|r| serde_json::from_str::<Value>(&r).ok())
    else {
        return false;
    };
    let has = |ks: &[&str]| {
        ["dependencies", "devDependencies"].iter().any(|s| {
            pkg.get(*s)
                .and_then(Value::as_object)
                .is_some_and(|o| ks.iter().any(|k| o.contains_key(*k)))
        })
    };
    !has(FE_UI_PKGS) && has(NODE_SERVER_PKGS)
}

pub trait LanguageExtractor: Send + Sync {
    fn supports(&self, rel_path: &str) -> bool;
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit>;
}

pub(crate) struct LineIndex {
    newlines: Vec<usize>,
    line_offset: usize,
}
impl LineIndex {
    pub(crate) fn new(src: &str, line_offset: usize) -> Self {
        Self {
            newlines: src
                .as_bytes()
                .iter()
                .enumerate()
                .filter_map(|(i, &b)| (b == b'\n').then_some(i))
                .collect(),
            line_offset,
        }
    }
    pub(crate) fn span_lines(&self, span: Span) -> (usize, usize) {
        let start = self
            .newlines
            .partition_point(|&nl| nl < span.start as usize)
            + 1
            + self.line_offset;
        let end = self
            .newlines
            .partition_point(|&nl| nl < span.end.saturating_sub(1).max(span.start) as usize)
            + 1
            + self.line_offset;
        (start, end.max(start))
    }
}

pub(crate) fn is_external_url(s: &str) -> bool {
    let (t, l) = (s.trim(), s.trim().to_ascii_lowercase());
    l.starts_with("http://") || l.starts_with("https://") || t.starts_with("//")
}
pub(crate) fn canonicalize_http_path(path: &str) -> String {
    let clean = path
        .trim()
        .split('?')
        .next()
        .unwrap_or(path)
        .split('#')
        .next()
        .unwrap_or(path);
    let (origin, rest) = if is_external_url(clean) {
        let off = clean.find("://").map_or(2, |i| i + 3);
        let Some(k) = clean[off..].find('/') else {
            return clean.to_string();
        };
        (&clean[..off + k], &clean[off + k..])
    } else {
        ("", clean)
    };
    let segs: Vec<&str> = rest
        .split('/')
        .filter(|s| !s.is_empty())
        .map(|s| {
            if s.starts_with(':')
                || s.contains("${")
                || (s.starts_with('{') && s.ends_with('}'))
                || (s.starts_with('[') && s.ends_with(']'))
            {
                "{}"
            } else {
                s
            }
        })
        .collect();
    if segs.is_empty() {
        if origin.is_empty() {
            "/".into()
        } else {
            origin.into()
        }
    } else {
        format!("{origin}/{}", segs.join("/"))
    }
}
pub(crate) fn source_type_for_path(rel_path: &str) -> SourceType {
    let lower = rel_path.to_ascii_lowercase();
    if lower.ends_with(".d.ts") {
        SourceType::d_ts()
    } else if lower.ends_with(".tsx") {
        SourceType::tsx()
    } else if lower.ends_with(".jsx") {
        SourceType::jsx()
    } else if [".js", ".mjs", ".cjs"].iter().any(|e| lower.ends_with(e)) {
        SourceType::mjs().with_jsx(true)
    } else {
        SourceType::ts()
    }
}
pub(crate) fn is_minified(rel: &str) -> bool {
    rel.rsplit(['/', '\\'])
        .next()
        .unwrap_or(rel)
        .to_ascii_lowercase()
        .contains(".min.")
}
pub(crate) fn is_ts_js_ext(rel: &str, allow_dts: bool) -> bool {
    let l = rel.to_ascii_lowercase();
    (allow_dts || !l.ends_with(".d.ts"))
        && !is_minified(&l)
        && [".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", ".cts", ".cjs"]
            .iter()
            .any(|e| l.ends_with(e))
}
pub(crate) fn is_test_file(rel: &str) -> bool {
    let l = rel.to_ascii_lowercase();
    l.contains("/__tests__/") || [".test.", ".spec."].iter().any(|m| l.contains(m))
}
pub(crate) fn classify_ts_role(rel: &str, is_server: bool) -> NodeRole {
    let l = format!("/{}", rel.replace('\\', "/").to_ascii_lowercase());
    if is_test_file(&l) {
        NodeRole::TestSuite
    } else if is_server {
        if ["/router/", "/routes/", "/controller/", "/controllers/"]
            .iter()
            .any(|p| l.contains(p))
        {
            NodeRole::Controller
        } else {
            NodeRole::Service
        }
    } else if ["/views/", "/pages/"].iter().any(|p| l.contains(p)) {
        NodeRole::FePage
    } else if ["/store/", "/stores/"].iter().any(|p| l.contains(p)) {
        NodeRole::FeStore
    } else if l.ends_with(".vue")
        || l.ends_with(".svelte")
        || l.ends_with(".tsx")
        || l.ends_with(".jsx")
        || l.contains("/components/")
    {
        NodeRole::FeComponent
    } else if l.contains("/api/") || l.contains("/http") || l.contains("/request") {
        NodeRole::FeApi
    } else {
        NodeRole::SharedUtil
    }
}
pub fn normalize_disk_path(p: &Path) -> PathBuf {
    let c = fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf());
    let s = c.to_string_lossy();
    s.strip_prefix(r"\\?\UNC\")
        .map(|r| PathBuf::from(format!(r"\\{r}")))
        .or_else(|| s.strip_prefix(r"\\?\").map(PathBuf::from))
        .unwrap_or(c)
}
pub fn rel_under_root(path: &Path, root: &Path) -> Option<String> {
    let mut pc = path.components();
    for rc in root.components() {
        let Some(a) = pc.next() else { return None };
        let eq = match (&a, &rc) {
            (Component::Normal(x), Component::Normal(y)) if cfg!(windows) => x
                .to_str()
                .zip(y.to_str())
                .map_or(x == y, |(xs, ys)| xs.eq_ignore_ascii_case(ys)),
            (Component::Prefix(x), Component::Prefix(y)) => x
                .as_os_str()
                .to_string_lossy()
                .eq_ignore_ascii_case(&y.as_os_str().to_string_lossy()),
            _ => a == rc,
        };
        if !eq {
            return None;
        }
    }
    let mut segs = Vec::new();
    for c in pc {
        let Component::Normal(s) = c else { return None };
        segs.push(
            s.to_str()
                .filter(|s| !PRUNE_ALWAYS.contains(s) && !is_minified(s))?,
        );
    }
    (!segs.is_empty()).then(|| segs.join("/"))
}

pub(crate) fn split_ident_words(s: &str) -> Vec<String> {
    let chars: Vec<char> = s.chars().collect();
    let (mut words, mut cur) = (Vec::new(), String::new());
    for (i, &ch) in chars.iter().enumerate() {
        if !ch.is_ascii_alphanumeric() {
            if !cur.is_empty() {
                words.push(std::mem::take(&mut cur));
            }
            continue;
        }
        if ch.is_ascii_uppercase() && !cur.is_empty() {
            let prev = chars[i - 1];
            let next_lower = chars.get(i + 1).is_some_and(|n| n.is_ascii_lowercase());
            if prev.is_ascii_lowercase()
                || prev.is_ascii_digit()
                || (prev.is_ascii_uppercase() && next_lower)
            {
                words.push(std::mem::take(&mut cur));
            }
        }
        cur.push(ch.to_ascii_lowercase());
    }
    if !cur.is_empty() {
        words.push(cur);
    }
    let mut merged = Vec::with_capacity(words.len());
    let mut i = 0;
    while i < words.len() {
        if words[i] == "o"
            && words
                .get(i + 1)
                .is_some_and(|n| n == "auth" || n == "auth2")
        {
            merged.push(format!("o{}", words[i + 1]));
            i += 2;
        } else {
            merged.push(words[i].clone());
            i += 1;
        }
    }
    merged
}
