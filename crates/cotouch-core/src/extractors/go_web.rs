use std::collections::{BTreeMap, HashMap};

use serde_json::{json, Value};
use tree_sitter::{Node, Parser};

use crate::extractors::{is_minified, LanguageExtractor, RepoContext};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod gorm_effects;
mod grpc_tests;
mod routes;
mod structs;

pub struct GoWebExtractor;

impl LanguageExtractor for GoWebExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        rel_path.to_ascii_lowercase().ends_with(".go") && !is_minified(rel_path)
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
        let mut col = GoCollector::default();

        let mut parser = Parser::new();
        let parsed = parser
            .set_language(&tree_sitter_go::LANGUAGE.into())
            .ok()
            .and_then(|()| parser.parse(src, None));
        let Some(tree) = parsed else {
            col.push_node(NodeRow {
                node_id: file_id,
                file: qfile,
                kind: NodeKind::File,
                role: classify_go_file_role(rel_path),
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
            role: classify_go_file_role(rel_path),
            name: fname,
            start_line: 1,
            end_line: lcnt,
            platform_tag: String::new(),
            provenance: Provenance::Treesitter,
            confidence: Confidence::Exact,
            meta_json: "{}".into(),
        });

        let root = tree.root_node();
        let str_consts = structs::collect_string_consts(root, src);
        let table_names = structs::collect_table_names(root, src, &str_consts);
        let known_structs = structs::emit_structs(root, src, &qfile, &table_names, &mut col);
        grpc_tests::extract_all(
            root,
            src,
            ctx,
            rel_path,
            &qfile,
            &table_names,
            &known_structs,
            &mut col,
        );
        Ok(col.into_unit())
    }
}

#[derive(Default)]
pub(crate) struct GoCollector {
    pub(crate) nodes: BTreeMap<String, NodeRow>,
    pub(crate) edges: BTreeMap<(String, String, EdgeRelation), EdgeRow>,
}

impl GoCollector {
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

pub(crate) fn named_children_vec(node: Node<'_>) -> Vec<Node<'_>> {
    let mut c = node.walk();
    node.named_children(&mut c).collect()
}

pub(crate) fn unquote_go_string(raw: &str) -> Option<String> {
    let t = raw.trim();
    if t.len() >= 2 && t.starts_with('`') && t.ends_with('`') {
        return Some(t[1..t.len() - 1].to_string());
    }
    if t.len() >= 2 && t.starts_with('"') && t.ends_with('"') {
        return Some(
            t[1..t.len() - 1]
                .replace("\\\"", "\"")
                .replace("\\\\", "\\")
                .replace("\\n", "\n"),
        );
    }
    None
}

pub(crate) fn camel_to_snake(name: &str) -> String {
    let chars: Vec<char> = name.chars().collect();
    let mut out = String::with_capacity(name.len() + 4);
    for (i, &c) in chars.iter().enumerate() {
        if c.is_ascii_uppercase() && i > 0 {
            let prev = chars[i - 1];
            let next_lower = chars.get(i + 1).is_some_and(|n| n.is_ascii_lowercase());
            if prev.is_ascii_lowercase()
                || prev.is_ascii_digit()
                || (prev.is_ascii_uppercase() && next_lower)
            {
                out.push('_');
            }
        }
        out.push(c.to_ascii_lowercase());
    }
    out
}

pub(crate) fn simple_go_type(node: Node<'_>, src: &str) -> Option<String> {
    match node.kind() {
        "type_identifier" => Some(node_text(node, src).trim().to_string()),
        "pointer_type" | "parenthesized_type" => named_children_vec(node)
            .into_iter()
            .find_map(|ch| simple_go_type(ch, src)),
        "qualified_type" => node
            .child_by_field_name("name")
            .map(|n| node_text(n, src).trim().to_string()),
        "generic_type" => node
            .child_by_field_name("type")
            .and_then(|t| simple_go_type(t, src)),
        _ => None,
    }
}

pub(crate) fn is_go_primitive(name: &str) -> bool {
    matches!(
        name,
        "string"
            | "bool"
            | "byte"
            | "rune"
            | "int"
            | "int8"
            | "int16"
            | "int32"
            | "int64"
            | "uint"
            | "uint8"
            | "uint16"
            | "uint32"
            | "uint64"
            | "uintptr"
            | "float32"
            | "float64"
            | "complex64"
            | "complex128"
            | "error"
            | "any"
            | "H"
            | "Time"
            | "Context"
    )
}

pub(crate) fn join_go_path(prefix: &str, sub: &str) -> String {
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

pub(crate) fn classify_go_file_role(rel_path: &str) -> NodeRole {
    let norm = rel_path.replace('\\', "/").to_ascii_lowercase();
    if norm.ends_with("_test.go") {
        return NodeRole::TestSuite;
    }
    if ["/handler", "/handlers", "/controller", "/router", "/api"]
        .iter()
        .any(|p| norm.contains(p))
    {
        NodeRole::Controller
    } else if ["/model", "/models", "/entity"]
        .iter()
        .any(|p| norm.contains(p))
    {
        NodeRole::Entity
    } else if ["/dto", "/vo", "/schema", "/pb"]
        .iter()
        .any(|p| norm.contains(p))
    {
        NodeRole::Dto
    } else if ["/repo", "/dao", "/store"].iter().any(|p| norm.contains(p)) {
        NodeRole::Repository
    } else if ["/service", "/svc"].iter().any(|p| norm.contains(p)) {
        NodeRole::Service
    } else {
        NodeRole::SharedUtil
    }
}

pub(crate) fn resolve_var_type_from_expr(
    node: Node<'_>,
    src: &str,
    local_vars: &HashMap<String, String>,
) -> Option<String> {
    match node.kind() {
        "unary_expression" => node
            .child_by_field_name("operand")
            .and_then(|o| resolve_var_type_from_expr(o, src, local_vars)),
        "parenthesized_expression" => named_children_vec(node)
            .into_iter()
            .find_map(|ch| resolve_var_type_from_expr(ch, src, local_vars)),
        "composite_literal" => node
            .child_by_field_name("type")
            .and_then(|t| simple_go_type(t, src))
            .filter(|t| !is_go_primitive(t)),
        "call_expression" => {
            let func = node.child_by_field_name("function")?;
            if func.kind() == "identifier" && node_text(func, src) == "new" {
                let args = node.child_by_field_name("arguments")?;
                return named_children_vec(args)
                    .into_iter()
                    .next()
                    .and_then(|a| simple_go_type(a, src))
                    .filter(|t| !is_go_primitive(t));
            }
            None
        }
        "identifier" => local_vars.get(node_text(node, src).trim()).cloned(),
        _ => None,
    }
}

pub(crate) fn split_ident_words(s: &str) -> Vec<String> {
    let (mut words, mut cur, mut prev_lower) = (Vec::new(), String::new(), false);
    for ch in s.chars() {
        if !ch.is_ascii_alphanumeric() {
            if !cur.is_empty() {
                words.push(std::mem::take(&mut cur));
            }
            prev_lower = false;
        } else if ch.is_ascii_uppercase() && prev_lower && !cur.is_empty() {
            words.push(std::mem::take(&mut cur));
            cur.push(ch.to_ascii_lowercase());
            prev_lower = false;
        } else {
            prev_lower = ch.is_ascii_lowercase() || ch.is_ascii_digit();
            cur.push(ch.to_ascii_lowercase());
        }
    }
    if !cur.is_empty() {
        words.push(cur);
    }
    words
}
