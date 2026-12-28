use std::fs;
use std::path::Path;

use oxc_span::{SourceType, Span};
use serde_json::Value;

use crate::schema::{ExtractedUnit, NodeRole};
use crate::Result;

pub mod ts_contracts;
pub mod ts_resolver;

pub use ts_contracts::TsContractsExtractor;
pub use ts_resolver::TsModuleResolver;

pub const PRUNE_ALWAYS: &[&str] = &[
    "node_modules", "target", "dist", "build", "unpackage", "uni_modules",
    "nativeplugins", ".next", ".nuxt", ".svelte-kit", ".git",
];

const NODE_SERVER_PKGS: &[&str] = &["koa", "@koa/router", "express", "fastify", "hono", "@nestjs/core"];

#[derive(Debug, Clone, Copy)]
pub struct RepoContext<'a> {
    pub repo_alias: &'a str,
    pub repo_root: &'a Path,
    pub is_node_server_pkg: bool,
}

impl<'a> RepoContext<'a> {
    pub fn new(repo_alias: &'a str, repo_root: &'a Path) -> Self {
        Self { repo_alias, repo_root, is_node_server_pkg: detect_is_node_server_pkg(repo_root) }
    }

    pub fn qualify_file(&self, rel_path: &str) -> String {
        let clean = rel_path.replace('\\', "/");
        if self.repo_alias.is_empty() || clean.starts_with(&format!("{}:", self.repo_alias)) { clean }
        else { format!("{}:{clean}", self.repo_alias) }
    }
}

pub fn detect_is_node_server_pkg(repo_root: &Path) -> bool {
    let Ok(raw) = fs::read_to_string(repo_root.join("package.json")) else { return false };
    let Ok(pkg) = serde_json::from_str::<Value>(&raw) else { return false };
    ["dependencies", "devDependencies"].iter().any(|sec| {
        pkg.get(*sec).and_then(Value::as_object).is_some_and(|o| NODE_SERVER_PKGS.iter().any(|k| o.contains_key(*k)))
    })
}

pub trait LanguageExtractor: Send + Sync {
    fn supports(&self, rel_path: &str) -> bool;
    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit>;
}

pub(crate) struct LineIndex { newlines: Vec<usize>, line_offset: usize }

impl LineIndex {
    pub(crate) fn new(src: &str, line_offset: usize) -> Self {
        let newlines = src.as_bytes().iter().enumerate().filter_map(|(i, &b)| (b == b'\n').then_some(i)).collect();
        Self { newlines, line_offset }
    }

    pub(crate) fn span_lines(&self, span: Span) -> (usize, usize) {
        let start = self.newlines.partition_point(|&nl| nl < span.start as usize) + 1 + self.line_offset;
        let end_b = span.end.saturating_sub(1).max(span.start) as usize;
        let end = self.newlines.partition_point(|&nl| nl < end_b) + 1 + self.line_offset;
        (start, end.max(start))
    }
}

pub(crate) fn canonicalize_http_path(path: &str) -> String {
    let clean = path.split('?').next().unwrap_or(path).split('#').next().unwrap_or(path);
    let segs: Vec<&str> = clean.split('/').filter(|s| !s.is_empty()).map(|s| {
        if s.starts_with(':') || s.contains("${") || (s.starts_with('{') && s.ends_with('}')) || (s.starts_with('[') && s.ends_with(']')) { "{}" } else { s }
    }).collect();
    if segs.is_empty() { "/".into() } else { format!("/{}", segs.join("/")) }
}

pub(crate) fn source_type_for_path(rel_path: &str) -> SourceType {
    let lower = rel_path.to_ascii_lowercase();
    if lower.ends_with(".d.ts") { SourceType::d_ts() }
    else if lower.ends_with(".tsx") { SourceType::tsx() }
    else if lower.ends_with(".jsx") { SourceType::jsx() }
    else if [".js", ".mjs", ".cjs"].iter().any(|e| lower.ends_with(e)) { SourceType::mjs().with_jsx(true) }
    else { SourceType::ts() }
}

pub(crate) fn is_ts_js_ext(rel: &str, allow_dts: bool) -> bool {
    let l = rel.to_ascii_lowercase();
    (allow_dts || !l.ends_with(".d.ts")) && !l.ends_with(".min.js")
        && [".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", ".cts", ".cjs"].iter().any(|e| l.ends_with(e))
}

pub(crate) fn is_test_file(rel: &str) -> bool {
    let l = rel.to_ascii_lowercase();
    l.contains("/__tests__/") || [".test.", ".spec."].iter().any(|m| l.contains(m))
}

pub(crate) fn classify_ts_role(rel: &str, is_server: bool) -> NodeRole {
    let l = format!("/{}", rel.replace('\\', "/").to_ascii_lowercase());
    if is_test_file(&l) { NodeRole::TestSuite }
    else if is_server {
        if ["/router/", "/routes/", "/controller/", "/controllers/"].iter().any(|p| l.contains(p)) { NodeRole::Controller } else { NodeRole::Service }
    } else if ["/views/", "/pages/"].iter().any(|p| l.contains(p)) { NodeRole::FePage }
    else if ["/store/", "/stores/"].iter().any(|p| l.contains(p)) { NodeRole::FeStore }
    else if l.ends_with(".vue") || l.ends_with(".tsx") || l.ends_with(".jsx") || l.contains("/components/") { NodeRole::FeComponent }
    else if l.contains("/api/") || l.contains("/http") || l.contains("/request") { NodeRole::FeApi }
    else { NodeRole::SharedUtil }
}
