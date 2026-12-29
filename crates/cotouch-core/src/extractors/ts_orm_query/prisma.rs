use std::collections::{BTreeMap, HashSet};

use serde_json::json;

use crate::extractors::RepoContext;
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};

struct PrismaModel {
    name: String,
    table_name: String,
    start_line: usize,
    end_line: usize,
    fields: Vec<(String, String, String, bool)>, // (name, raw_type, db_col, has_relation)
}

pub(super) fn extract_prisma_schema(
    ctx: &RepoContext<'_>,
    rel_path: &str,
    src: &str,
) -> ExtractedUnit {
    let qfile = ctx.qualify_file(rel_path);
    let total_lines = src.lines().count().max(1);
    let fname = rel_path.rsplit(['/', '\\']).next().unwrap_or(rel_path);

    let mut nodes = vec![NodeRow {
        node_id: format!("file:{qfile}"),
        file: qfile.clone(),
        kind: NodeKind::File,
        role: NodeRole::DbTable,
        name: fname.to_string(),
        start_line: 1,
        end_line: total_lines,
        platform_tag: String::new(),
        provenance: Provenance::SqlAst,
        confidence: Confidence::Exact,
        meta_json: "{}".into(),
    }];
    let mut edges = Vec::new();

    let cleaned = strip_block_comments(src);
    let mut models: Vec<PrismaModel> = Vec::new();
    let mut cur: Option<PrismaModel> = None;
    let mut depth: i32 = 0;

    for (idx, raw_line) in cleaned.lines().enumerate() {
        let line_no = idx + 1;
        let line = strip_line_comment(raw_line).trim();
        if line.is_empty() {
            continue;
        }

        if cur.is_none() {
            if let Some(rest) = line.strip_prefix("model") {
                if rest.starts_with(char::is_whitespace) {
                    if let Some((head, after_open)) = rest.split_once('{') {
                        let name = head.trim();
                        if is_ident(name) {
                            depth = brace_delta(line);
                            let mut model = PrismaModel {
                                name: name.to_string(),
                                table_name: name.to_ascii_lowercase(),
                                start_line: line_no,
                                end_line: line_no,
                                fields: Vec::new(),
                            };
                            if depth <= 0 {
                                let inline_body = after_open
                                    .rsplit_once('}')
                                    .map_or(after_open, |(b, _)| b)
                                    .trim();
                                parse_inline_model_body(inline_body, &mut model);
                                models.push(model);
                                depth = 0;
                            } else {
                                let trailing = after_open.trim();
                                if !trailing.is_empty() {
                                    parse_model_line(trailing, &mut model);
                                }
                                cur = Some(model);
                            }
                        }
                    }
                }
            }
            continue;
        }

        depth += brace_delta(line);
        if depth <= 0 {
            if let Some(mut m) = cur.take() {
                if let Some((before_close, _)) = line.split_once('}') {
                    let tail = before_close.trim();
                    if !tail.is_empty() {
                        parse_model_line(tail, &mut m);
                    }
                }
                m.end_line = line_no;
                models.push(m);
            }
            depth = 0;
            continue;
        }

        parse_model_line(line, cur.as_mut().unwrap());
    }

    let model_names: HashSet<&str> = models.iter().map(|m| m.name.as_str()).collect();
    for m in &models {
        let mut fields = Vec::new();
        let mut field_types = BTreeMap::new();
        let mut db_columns = Vec::new();

        for (fname, raw_ty, db_col, has_relation) in &m.fields {
            let base_ty = raw_ty
                .trim_end_matches('?')
                .trim_end_matches("[]")
                .trim_end_matches('?');
            if *has_relation || model_names.contains(base_ty) {
                continue;
            }
            fields.push(fname.clone());
            field_types.insert(fname.clone(), raw_ty.clone());
            db_columns.push(db_col.clone());
        }

        let ent_id = format!("type:{}", m.name);
        let tbl_id = format!("table:{}", m.table_name);
        nodes.push(NodeRow {
            node_id: ent_id.clone(),
            file: qfile.clone(),
            kind: NodeKind::TypeContract,
            role: NodeRole::Entity,
            name: m.name.clone(),
            start_line: m.start_line,
            end_line: m.end_line.max(m.start_line),
            platform_tag: String::new(),
            provenance: Provenance::SqlAst,
            confidence: Confidence::Exact,
            meta_json: json!({
                "table_name": m.table_name,
                "fields": fields,
                "field_types": field_types,
                "persisted_fields": fields,
                "db_columns": db_columns,
                "orm": "prisma",
            })
            .to_string(),
        });
        nodes.push(NodeRow {
            node_id: tbl_id.clone(),
            file: qfile.clone(),
            kind: NodeKind::Table,
            role: NodeRole::DbTable,
            name: m.table_name.clone(),
            start_line: m.start_line,
            end_line: m.end_line.max(m.start_line),
            platform_tag: String::new(),
            provenance: Provenance::SqlAst,
            // Inferred so SQL DDL migrations (Exact + source_files) always win.
            confidence: Confidence::Inferred,
            meta_json: json!({
                "columns": db_columns,
                "model": m.name,
                "orm": "prisma",
            })
            .to_string(),
        });
        edges.push(EdgeRow {
            src_id: ent_id,
            dst_id: tbl_id,
            relation: EdgeRelation::ReadsTable,
            confidence: Confidence::Exact,
            evidence: format!("{qfile}:{}", m.start_line),
            meta_json: "{}".into(),
        });
    }

    ExtractedUnit {
        nodes,
        edges,
        regions: Vec::new(),
    }
}

fn parse_model_line(line: &str, m: &mut PrismaModel) {
    if line.starts_with("@@") {
        if let Some(mapped) = extract_attr_string(line, "@@map") {
            m.table_name = mapped.to_ascii_lowercase();
        }
        return;
    }
    let mut parts = line.split_whitespace();
    let (Some(fname), Some(raw_ty)) = (parts.next(), parts.next()) else {
        return;
    };
    if !is_ident(fname) || raw_ty.starts_with('@') {
        return;
    }
    let rest_attrs = parts.collect::<Vec<_>>().join(" ");
    let has_relation = rest_attrs.contains("@relation");
    let db_col = extract_attr_string(&rest_attrs, "@map").unwrap_or_else(|| fname.to_string());
    m.fields
        .push((fname.to_string(), raw_ty.to_string(), db_col, has_relation));
}

fn parse_inline_model_body(body: &str, m: &mut PrismaModel) {
    if let Some(pos) = body.find("@@") {
        parse_model_line(&body[..pos], m);
        if let Some(mapped) = extract_attr_string(&body[pos..], "@@map") {
            m.table_name = mapped.to_ascii_lowercase();
        }
    } else {
        parse_model_line(body, m);
    }
}

fn is_ident(s: &str) -> bool {
    let mut chars = s.chars();
    chars
        .next()
        .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn strip_block_comments(src: &str) -> String {
    let mut out = String::with_capacity(src.len());
    let bytes = src.as_bytes();
    let (mut i, mut in_str, mut in_blk, mut in_line) = (0, false, false, false);
    while i < bytes.len() {
        if in_line {
            if bytes[i] == b'\n' {
                in_line = false;
                out.push('\n');
            }
            i += 1;
            continue;
        }
        if in_blk {
            if bytes[i] == b'*' && bytes.get(i + 1) == Some(&b'/') {
                in_blk = false;
                i += 2;
            } else {
                if bytes[i] == b'\n' {
                    out.push('\n');
                }
                i += 1;
            }
            continue;
        }
        if !in_str && bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'/') {
            in_line = true;
            i += 2;
            continue;
        }
        if !in_str && bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'*') {
            in_blk = true;
            i += 2;
            continue;
        }
        if bytes[i] == b'"' && (i == 0 || bytes[i - 1] != b'\\') {
            in_str = !in_str;
        }
        let ch = src[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn strip_line_comment(line: &str) -> &str {
    let bytes = line.as_bytes();
    let (mut i, mut in_str) = (0, false);
    while i < bytes.len() {
        if bytes[i] == b'"' && (i == 0 || bytes[i - 1] != b'\\') {
            in_str = !in_str;
        } else if !in_str && bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'/') {
            return &line[..i];
        }
        i += 1;
    }
    line
}

fn brace_delta(line: &str) -> i32 {
    let (mut d, mut in_str) = (0i32, false);
    let bytes = line.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if b == b'"' && (i == 0 || bytes[i - 1] != b'\\') {
            in_str = !in_str;
        } else if !in_str {
            if b == b'{' {
                d += 1;
            } else if b == b'}' {
                d -= 1;
            }
        }
    }
    d
}

fn extract_attr_string(text: &str, attr: &str) -> Option<String> {
    let mut rest = text;
    while let Some(pos) = rest.find(attr) {
        let after = &rest[pos + attr.len()..];
        let trimmed = after.trim_start();
        if let Some(inner) = trimmed.strip_prefix('(') {
            let arg = inner.trim_start();
            if let Some(s) = arg.strip_prefix('"') {
                let end = s.find('"')?;
                return Some(s[..end].to_string());
            }
        }
        rest = after;
    }
    None
}
