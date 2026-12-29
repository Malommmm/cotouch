use std::collections::{BTreeMap, HashMap};

use serde_json::{json, Value};
use tree_sitter::{Node, Parser};

use crate::extractors::{
    is_minified, normalize_disk_path, rel_under_root, LanguageExtractor, RepoContext,
};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod auth_types;
mod decorators;
mod models;
mod routes;
mod sa_effects;

pub struct PyFastApiExtractor;

impl LanguageExtractor for PyFastApiExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        rel_path.to_ascii_lowercase().ends_with(".py") && !is_minified(rel_path)
    }

    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let qfile = ctx.qualify_file(rel_path);
        let lcnt = src.lines().count().max(1);
        let fname = rel_path
            .rsplit(['/', '\\'])
            .next()
            .unwrap_or(rel_path)
            .to_string();
        let file_id = format!("file:{qfile}");
        let mut col = PyCollector::default();

        let mut parser = Parser::new();
        let parsed = parser
            .set_language(&tree_sitter_python::LANGUAGE.into())
            .ok()
            .and_then(|()| parser.parse(src, None));
        let Some(tree) = parsed else {
            col.push_node(NodeRow {
                node_id: file_id,
                file: qfile,
                kind: NodeKind::File,
                role: classify_py_file_role(rel_path),
                name: fname,
                start_line: 1,
                end_line: lcnt,
                platform_tag: String::new(),
                provenance: Provenance::Treesitter,
                confidence: Confidence::BlindSpot,
                meta_json: json!({"parse_error": true}).to_string(),
            });
            return Ok(col.into_unit());
        };

        col.push_node(NodeRow {
            node_id: file_id,
            file: qfile.clone(),
            kind: NodeKind::File,
            role: classify_py_file_role(rel_path),
            name: fname,
            start_line: 1,
            end_line: lcnt,
            platform_tag: String::new(),
            provenance: Provenance::Treesitter,
            confidence: Confidence::Exact,
            meta_json: "{}".into(),
        });

        let root = tree.root_node();
        let (imported_files, import_symbols) = collect_py_imports(root, src, ctx, rel_path);
        let mut model_idx = models::extract_models_and_enums(root, src, &qfile, &mut col);
        extend_imported_enums(ctx, &import_symbols, &mut model_idx);
        routes::extract_routes_and_tests(
            root,
            src,
            rel_path,
            &qfile,
            &imported_files,
            &model_idx,
            &mut col,
        );
        Ok(col.into_unit())
    }
}

#[derive(Default)]
pub(crate) struct PyCollector {
    pub(crate) nodes: BTreeMap<String, NodeRow>,
    pub(crate) edges: BTreeMap<(String, String, EdgeRelation), EdgeRow>,
}

impl PyCollector {
    pub(crate) fn push_node(&mut self, node: NodeRow) {
        self.nodes.insert(node.node_id.clone(), node);
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn make_node(
        &mut self,
        node_id: String,
        qfile: &str,
        kind: NodeKind,
        role: NodeRole,
        name: String,
        lines: (usize, usize),
        meta: Value,
    ) {
        self.push_node(NodeRow {
            node_id,
            file: qfile.into(),
            kind,
            role,
            name,
            start_line: lines.0,
            end_line: lines.1.max(lines.0),
            platform_tag: String::new(),
            provenance: Provenance::Treesitter,
            confidence: Confidence::Exact,
            meta_json: meta.to_string(),
        });
    }

    pub(crate) fn push_edge(
        &mut self,
        src: &str,
        dst: &str,
        rel: EdgeRelation,
        qfile: &str,
        line: usize,
        meta: Value,
    ) {
        let key = (src.to_string(), dst.to_string(), rel);
        self.edges.entry(key).or_insert_with(|| EdgeRow {
            src_id: src.into(),
            dst_id: dst.into(),
            relation: rel,
            confidence: Confidence::Exact,
            evidence: format!("{qfile}:{line}"),
            meta_json: meta.to_string(),
        });
    }

    pub(crate) fn into_unit(self) -> ExtractedUnit {
        ExtractedUnit {
            nodes: self.nodes.into_values().collect(),
            edges: self.edges.into_values().collect(),
            regions: Vec::new(),
        }
    }
}

pub(crate) fn node_text<'a>(node: Node<'a>, src: &'a str) -> &'a str {
    node.utf8_text(src.as_bytes()).unwrap_or("")
}

pub(crate) fn node_lines(node: Node<'_>) -> (usize, usize) {
    let s = node.start_position().row + 1;
    let e = (node.end_position().row + 1).max(s);
    (s, e)
}

pub(crate) fn unquote_py_string(raw: &str) -> Option<String> {
    let mut t = raw.trim();
    for p in ["r", "R", "u", "U", "b", "B", "f", "F"] {
        if let Some(rest) = t.strip_prefix(p) {
            if rest.starts_with('"') || rest.starts_with('\'') {
                t = rest;
                break;
            }
        }
    }
    for delim in ["\"\"\"", "'''", "\"", "'"] {
        if t.len() >= delim.len() * 2 && t.starts_with(delim) && t.ends_with(delim) {
            return Some(t[delim.len()..t.len() - delim.len()].to_string());
        }
    }
    None
}

pub(crate) fn named_children_vec(node: Node<'_>) -> Vec<Node<'_>> {
    let mut c = node.walk();
    node.named_children(&mut c).collect()
}

pub(crate) fn join_py_path(prefix: &str, sub: &str) -> String {
    let (p, s) = (
        prefix.trim().trim_end_matches('/'),
        sub.trim().trim_start_matches('/'),
    );
    match (p.is_empty(), s.is_empty()) {
        (true, true) => "/".into(),
        (true, false) => format!("/{s}"),
        (false, true) => {
            if p.starts_with('/') {
                p.to_string()
            } else {
                format!("/{p}")
            }
        }
        (false, false) => format!("{p}/{s}"),
    }
}

pub(crate) fn classify_py_file_role(rel_path: &str) -> NodeRole {
    let norm = format!("/{}", rel_path.replace('\\', "/").to_ascii_lowercase());
    let fname = norm.rsplit('/').next().unwrap_or(&norm);
    if fname.starts_with("test_") || fname.ends_with("_test.py") || norm.contains("/tests/") {
        NodeRole::TestSuite
    } else if [
        "/router",
        "/routers",
        "/routes",
        "/api",
        "/views",
        "/endpoints",
    ]
    .iter()
    .any(|p| norm.contains(p))
    {
        NodeRole::Controller
    } else if ["/models", "/entity"].iter().any(|p| norm.contains(p)) {
        NodeRole::Entity
    } else if ["/schemas", "/dto"].iter().any(|p| norm.contains(p)) {
        NodeRole::Dto
    } else if ["/repo", "/crud", "/dao"].iter().any(|p| norm.contains(p)) {
        NodeRole::Repository
    } else if ["/services", "/service"].iter().any(|p| norm.contains(p)) {
        NodeRole::Service
    } else {
        NodeRole::SharedUtil
    }
}

fn collect_py_imports(
    root: Node<'_>,
    src: &str,
    ctx: &RepoContext<'_>,
    rel_path: &str,
) -> (HashMap<String, String>, HashMap<String, (String, String)>) {
    let (mut out, mut syms) = (HashMap::new(), HashMap::new());
    let norm_root = normalize_disk_path(ctx.repo_root);
    let mut c = root.walk();
    for ch in root.named_children(&mut c) {
        if ch.kind() == "import_from_statement" {
            let Some(mod_node) = ch.child_by_field_name("module_name") else {
                continue;
            };
            let mod_raw = node_text(mod_node, src).trim();
            let resolved = resolve_py_module(&norm_root, rel_path, mod_raw);
            let mut nc = ch.walk();
            for name_n in ch.children_by_field_name("name", &mut nc) {
                let (orig, local) = if name_n.kind() == "aliased_import" {
                    (
                        name_n
                            .child_by_field_name("name")
                            .map(|n| node_text(n, src).trim())
                            .unwrap_or(""),
                        name_n
                            .child_by_field_name("alias")
                            .map(|n| node_text(n, src).trim())
                            .unwrap_or(""),
                    )
                } else {
                    let s = node_text(name_n, src).trim();
                    (s, s)
                };
                if local.is_empty() || local == "*" {
                    continue;
                }
                if let Some(ref f) = resolved {
                    out.insert(local.to_string(), ctx.qualify_file(f));
                    syms.insert(local.to_string(), (f.clone(), orig.to_string()));
                } else if !orig.is_empty() {
                    let sub_mod = if mod_raw.is_empty() {
                        orig.to_string()
                    } else {
                        format!("{mod_raw}.{orig}")
                    };
                    if let Some(sf) = resolve_py_module(&norm_root, rel_path, &sub_mod) {
                        out.insert(local.to_string(), ctx.qualify_file(&sf));
                    }
                }
            }
        } else if ch.kind() == "import_statement" {
            let mut nc = ch.walk();
            for name_n in ch.children_by_field_name("name", &mut nc) {
                let (orig, local) = if name_n.kind() == "aliased_import" {
                    (
                        name_n
                            .child_by_field_name("name")
                            .map(|n| node_text(n, src).trim())
                            .unwrap_or(""),
                        name_n
                            .child_by_field_name("alias")
                            .map(|n| node_text(n, src).trim())
                            .unwrap_or(""),
                    )
                } else {
                    let s = node_text(name_n, src).trim();
                    (s, s.rsplit('.').next().unwrap_or(s))
                };
                if let Some(f) = resolve_py_module(&norm_root, rel_path, orig) {
                    out.insert(local.to_string(), ctx.qualify_file(&f));
                }
            }
        }
    }
    (out, syms)
}

fn resolve_py_module(
    norm_root: &std::path::Path,
    from_rel: &str,
    mod_spec: &str,
) -> Option<String> {
    let dots = mod_spec.chars().take_while(|&c| c == '.').count();
    let rest = &mod_spec[dots..];
    let base_dir = if dots > 0 {
        let mut dir = norm_root.join(from_rel).parent()?.to_path_buf();
        for _ in 1..dots {
            let next = dir.parent()?;
            if !next.starts_with(norm_root) {
                return None;
            }
            dir = next.to_path_buf();
        }
        dir
    } else {
        norm_root.to_path_buf()
    };
    let rel_mod = rest.replace('.', "/");
    let candidates = if rel_mod.is_empty() {
        vec![base_dir.join("__init__.py")]
    } else {
        vec![
            base_dir.join(format!("{rel_mod}.py")),
            base_dir.join(format!("{rel_mod}/__init__.py")),
        ]
    };
    for cand in candidates {
        if cand.is_file() {
            let norm = normalize_disk_path(&cand);
            if norm.starts_with(norm_root) {
                if let Some(r) = rel_under_root(&norm, norm_root) {
                    return Some(r);
                }
            }
        }
    }
    None
}

fn extend_imported_enums(
    ctx: &RepoContext<'_>,
    import_symbols: &HashMap<String, (String, String)>,
    model_idx: &mut models::PyModelIndex,
) {
    if import_symbols.is_empty() {
        return;
    }
    let norm_root = normalize_disk_path(ctx.repo_root);
    let mut file_cache: HashMap<String, std::collections::HashSet<String>> = HashMap::new();
    let mut parser = Parser::new();
    if parser
        .set_language(&tree_sitter_python::LANGUAGE.into())
        .is_err()
    {
        return;
    }
    for (local, (rel, orig)) in import_symbols {
        let enums = file_cache.entry(rel.clone()).or_insert_with(|| {
            let full = normalize_disk_path(&norm_root.join(rel));
            let Some(src) = (full.starts_with(&norm_root) && full.is_file())
                .then(|| crate::extractors::read_lossy(&full))
                .flatten()
            else {
                return std::collections::HashSet::new();
            };
            parser
                .parse(&src, None)
                .map(|t| models::extract_enum_names(t.root_node(), &src))
                .unwrap_or_default()
        });
        if enums.contains(orig) {
            if local == orig {
                model_idx.enums.insert(orig.clone());
            } else {
                model_idx.enum_aliases.insert(local.clone(), orig.clone());
            }
        }
    }
}
