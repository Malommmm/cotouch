use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::fs;
use std::path::{Path, PathBuf};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use serde_json::json;

use crate::extractors::ts_resolver::find_proxy;
use crate::extractors::{
    canonicalize_http_path, normalize_disk_path, read_lossy, rel_under_root, source_type_for_path,
    RepoContext, PRUNE_ALWAYS,
};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod nginx;
mod rules;
mod spring;

use nginx::parse_nginx_rules;
use rules::{seg_prefix, RewriteRule};
use spring::{parse_props_context_path, parse_spring_yaml};

#[derive(Debug, Default)]
pub struct GatewayRewriteChain {
    vite_rules: HashMap<String, Vec<RewriteRule>>,
    nginx_rules: Vec<RewriteRule>,
    scg_rules: Vec<RewriteRule>,
    context_paths: HashMap<String, String>,
    all_context_paths: BTreeSet<String>,
}

impl GatewayRewriteChain {
    pub fn discover(repos: &[(String, PathBuf)]) -> Result<(Self, Vec<(String, ExtractedUnit)>)> {
        let (mut chain, mut units) = (Self::default(), Vec::new());
        for (alias, root) in repos {
            let norm_root = normalize_disk_path(root);
            if !norm_root.is_dir() {
                continue;
            }
            let ctx = RepoContext::new(alias, &norm_root);
            let mut files = Vec::new();
            walk_repo_files(&norm_root, &norm_root, &mut files)?;
            files.sort_by(|a, b| file_sort_key(a).cmp(&file_sort_key(b)));
            for rel in files {
                let lower = rel.rsplit('/').next().unwrap_or(&rel).to_ascii_lowercase();
                let Some(src) = is_candidate(&lower)
                    .then(|| read_lossy(&norm_root.join(&rel)))
                    .flatten()
                else {
                    continue;
                };
                if is_vite_or_vue_config(&lower) {
                    let rules = parse_vite_proxy_rules(&rel, &src);
                    if !rules.is_empty() {
                        let pairs: Vec<_> = rules.iter().map(|r| (1, r.clone())).collect();
                        chain
                            .vite_rules
                            .entry(alias.clone())
                            .or_default()
                            .extend(rules);
                        units.push(build_gw_unit(&ctx, &rel, "vite", &pairs));
                    }
                } else if lower == "nginx.conf" || lower.ends_with(".conf") {
                    if src.contains("location")
                        && (src.contains("proxy_pass") || src.contains("rewrite"))
                    {
                        let pairs = parse_nginx_rules(&src);
                        if !pairs.is_empty() {
                            chain
                                .nginx_rules
                                .extend(pairs.iter().map(|(_, r)| r.clone()));
                            units.push(build_gw_unit(&ctx, &rel, "nginx", &pairs));
                        }
                    }
                } else if is_spring_yaml(&lower) {
                    let (ctx_path, pairs) = parse_spring_yaml(&src);
                    if let Some(cp) = ctx_path {
                        chain.record_context_path(alias, cp);
                    }
                    if !pairs.is_empty() {
                        chain.scg_rules.extend(pairs.iter().map(|(_, r)| r.clone()));
                        units.push(build_gw_unit(&ctx, &rel, "spring_gateway", &pairs));
                    }
                } else if let Some(cp) = parse_props_context_path(&src) {
                    chain.record_context_path(alias, cp);
                }
            }
        }
        Ok((chain, units))
    }

    pub fn context_path_for_repo(&self, alias: &str) -> &str {
        self.context_paths
            .get(alias)
            .map(String::as_str)
            .unwrap_or("")
    }

    pub fn expand_fe_url_candidates(&self, fe_alias: &str, raw_rewritten_url: &str) -> Vec<String> {
        let start = canonicalize_http_path(raw_rewritten_url);
        let (mut seen, mut out, mut queue) = (BTreeSet::new(), Vec::new(), VecDeque::new());
        seen.insert(start.clone());
        out.push(start.clone());
        queue.push_back((start, 0usize));
        while let Some((cur, depth)) = queue.pop_front() {
            if depth >= 3 || out.len() >= 64 {
                continue;
            }
            let mut nexts = Vec::new();
            let vite = self
                .vite_rules
                .get(fe_alias)
                .map(Vec::as_slice)
                .unwrap_or(&[]);
            for r in vite
                .iter()
                .chain(self.nginx_rules.iter())
                .chain(self.scg_rules.iter())
            {
                if let Some(n) = r.apply(&cur) {
                    nexts.push(n);
                }
            }
            for cp in &self.all_context_paths {
                if seg_prefix(&cur, cp) {
                    let rest = &cur[cp.len()..];
                    nexts.push(if rest.is_empty() {
                        "/".into()
                    } else {
                        canonicalize_http_path(rest)
                    });
                }
            }
            for n in nexts {
                if out.len() >= 64 {
                    break;
                }
                if seen.insert(n.clone()) {
                    out.push(n.clone());
                    queue.push_back((n, depth + 1));
                }
            }
        }
        out
    }

    fn record_context_path(&mut self, alias: &str, raw: String) {
        let trimmed = raw.trim().trim_matches(['"', '\'']);
        let norm = if trimmed.is_empty() || trimmed == "/" {
            String::new()
        } else {
            canonicalize_http_path(trimmed)
        };
        if !norm.is_empty() && norm != "/" {
            self.context_paths
                .entry(alias.to_string())
                .or_insert_with(|| norm.clone());
            self.all_context_paths.insert(norm);
        }
    }
}

fn is_candidate(name: &str) -> bool {
    is_vite_or_vue_config(name)
        || name == "nginx.conf"
        || name.ends_with(".conf")
        || is_spring_yaml(name)
        || (name.starts_with("application") && name.ends_with(".properties"))
}

fn is_vite_or_vue_config(name: &str) -> bool {
    (name.starts_with("vite.config.") || name.starts_with("vue.config."))
        && [".ts", ".js", ".mjs", ".cjs", ".mts", ".cts"]
            .iter()
            .any(|e| name.ends_with(e))
}

fn is_spring_yaml(name: &str) -> bool {
    name.starts_with("application") && (name.ends_with(".yml") || name.ends_with(".yaml"))
}

fn file_sort_key(rel: &str) -> (bool, String) {
    let lower = rel.rsplit('/').next().unwrap_or(rel).to_ascii_lowercase();
    let is_profile = lower.starts_with("application-")
        && (lower.ends_with(".yml") || lower.ends_with(".yaml") || lower.ends_with(".properties"));
    (is_profile, rel.to_string())
}

fn walk_repo_files(root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for entry in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fname) = (entry.file_type(), entry.file_name()) else {
            continue;
        };
        let Some(ns) = fname.to_str() else { continue };
        if ft.is_symlink() || PRUNE_ALWAYS.contains(&ns) {
            continue;
        }
        if ft.is_dir() && !ns.starts_with('.') {
            walk_repo_files(root, &entry.path(), out)?;
        } else if ft.is_file() {
            if let Some(rel) = rel_under_root(&normalize_disk_path(&entry.path()), root) {
                out.push(rel);
            }
        }
    }
    Ok(())
}

fn build_gw_unit(
    ctx: &RepoContext<'_>,
    rel: &str,
    source: &str,
    pairs: &[(usize, RewriteRule)],
) -> (String, ExtractedUnit) {
    let (qfile, gw_id) = (
        ctx.qualify_file(rel),
        format!("gateway:{}", ctx.qualify_file(rel)),
    );
    let max_line = pairs.iter().map(|(l, _)| *l).max().unwrap_or(1).max(1);
    let (mut rules_meta, mut edges) = (Vec::new(), BTreeMap::new());
    for (line, rule) in pairs {
        let (from_canon, meta) = rule.edge_meta(source);
        rules_meta.push(meta.clone());
        let dst = format!("api:ANY:{from_canon}");
        edges.insert(
            (gw_id.clone(), dst.clone(), EdgeRelation::RewritesRoute),
            EdgeRow {
                src_id: gw_id.clone(),
                dst_id: dst,
                relation: EdgeRelation::RewritesRoute,
                confidence: Confidence::Exact,
                evidence: format!("{qfile}:{line}"),
                meta_json: meta.to_string(),
            },
        );
    }
    let node = NodeRow {
        node_id: gw_id,
        file: qfile.clone(),
        kind: NodeKind::GatewayConfig,
        role: NodeRole::Gateway,
        name: rel.rsplit('/').next().unwrap_or(rel).to_string(),
        start_line: 1,
        end_line: max_line,
        platform_tag: "*".into(),
        provenance: Provenance::GatewayCfg,
        confidence: Confidence::Exact,
        meta_json: json!({ "source": source, "rules": rules_meta }).to_string(),
    };
    (
        qfile,
        ExtractedUnit {
            nodes: vec![node],
            edges: edges.into_values().collect(),
            regions: Vec::new(),
        },
    )
}

fn parse_vite_proxy_rules(rel: &str, src: &str) -> Vec<RewriteRule> {
    let (alloc, mut pairs) = (Allocator::default(), Vec::new());
    for stmt in &Parser::new(&alloc, src, source_type_for_path(rel))
        .parse()
        .program
        .body
    {
        match stmt {
            Statement::ExportDefaultDeclaration(ed) => {
                if let Some(e) = ed.declaration.as_expression() {
                    find_proxy(e, &mut pairs);
                }
            }
            Statement::ExpressionStatement(es) => find_proxy(&es.expression, &mut pairs),
            Statement::VariableDeclaration(vd) => vd
                .declarations
                .iter()
                .filter_map(|d| d.init.as_ref())
                .for_each(|e| find_proxy(e, &mut pairs)),
            _ => {}
        }
    }
    pairs.sort_by(|a, b| b.0.len().cmp(&a.0.len()));
    pairs
        .into_iter()
        .filter_map(|(from, to)| {
            let f = canonicalize_http_path(&from);
            (f != "/").then(|| RewriteRule::Prefix { from: f, to })
        })
        .collect()
}
