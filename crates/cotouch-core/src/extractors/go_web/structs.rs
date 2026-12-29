use std::collections::{BTreeMap, HashMap, HashSet};

use serde_json::json;
use tree_sitter::Node;

use super::{
    camel_to_snake, node_lines, node_text, simple_go_type, unquote_go_string, GoCollector,
};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

pub(super) fn collect_string_consts(root: Node<'_>, src: &str) -> HashMap<String, String> {
    let mut consts = HashMap::new();
    let mut c = root.walk();
    for ch in root.named_children(&mut c) {
        if ch.kind() != "const_declaration" {
            continue;
        }
        let mut sc = ch.walk();
        for spec in ch.named_children(&mut sc) {
            if spec.kind() != "const_spec" {
                continue;
            }
            let (Some(name), Some(val)) = (
                spec.child_by_field_name("name"),
                spec.child_by_field_name("value"),
            ) else {
                continue;
            };
            let first_val = {
                let mut vc = val.walk();
                let res = val.named_children(&mut vc).next();
                res
            };
            if let Some(first) = first_val {
                if let Some(s) = unquote_go_string(node_text(first, src)) {
                    consts.insert(node_text(name, src).trim().to_string(), s);
                }
            } else if let Some(s) = unquote_go_string(node_text(val, src)) {
                consts.insert(node_text(name, src).trim().to_string(), s);
            }
        }
    }
    consts
}

pub(super) fn collect_table_names(
    root: Node<'_>,
    src: &str,
    consts: &HashMap<String, String>,
) -> HashMap<String, String> {
    let mut tables = HashMap::new();
    let mut c = root.walk();
    for ch in root.named_children(&mut c) {
        if ch.kind() != "method_declaration" {
            continue;
        }
        let Some(name_node) = ch.child_by_field_name("name") else {
            continue;
        };
        if node_text(name_node, src).trim() != "TableName" {
            continue;
        }
        let Some(recv_node) = ch.child_by_field_name("receiver") else {
            continue;
        };
        let Some(recv_type) = extract_receiver_type(recv_node, src) else {
            continue;
        };
        let Some(body) = ch.child_by_field_name("body") else {
            continue;
        };
        if let Some(tbl) = find_returned_string(body, src, consts) {
            tables.insert(recv_type, tbl.to_ascii_lowercase());
        }
    }
    tables
}

pub(super) fn extract_receiver_type(recv_list: Node<'_>, src: &str) -> Option<String> {
    let mut c = recv_list.walk();
    for param in recv_list.named_children(&mut c) {
        if param.kind() == "parameter_declaration" {
            if let Some(ty) = param.child_by_field_name("type") {
                return simple_go_type(ty, src);
            }
        }
    }
    None
}

fn find_returned_string(
    node: Node<'_>,
    src: &str,
    consts: &HashMap<String, String>,
) -> Option<String> {
    if node.kind() == "return_statement" {
        let mut c = node.walk();
        for ch in node.named_children(&mut c) {
            let expr = if ch.kind() == "expression_list" {
                let mut ec = ch.walk();
                let res = ch.named_children(&mut ec).next();
                res
            } else {
                Some(ch)
            };
            if let Some(e) = expr {
                if let Some(s) = unquote_go_string(node_text(e, src)) {
                    return Some(s);
                }
                if e.kind() == "identifier" {
                    if let Some(s) = consts.get(node_text(e, src).trim()) {
                        return Some(s.clone());
                    }
                }
            }
        }
        return None;
    }
    let mut c = node.walk();
    for ch in node.named_children(&mut c) {
        if let Some(found) = find_returned_string(ch, src, consts) {
            return Some(found);
        }
    }
    None
}

pub(super) fn emit_structs(
    root: Node<'_>,
    src: &str,
    qfile: &str,
    table_names: &HashMap<String, String>,
    col: &mut GoCollector,
) -> HashSet<String> {
    let mut known = HashSet::new();
    let mut c = root.walk();
    for ch in root.named_children(&mut c) {
        if ch.kind() != "type_declaration" {
            continue;
        }
        let mut sc = ch.walk();
        for spec in ch.named_children(&mut sc) {
            if spec.kind() != "type_spec" {
                continue;
            }
            let (Some(name_n), Some(type_n)) = (
                spec.child_by_field_name("name"),
                spec.child_by_field_name("type"),
            ) else {
                continue;
            };
            let struct_name = node_text(name_n, src).trim().to_string();
            if struct_name.is_empty() || type_n.kind() != "struct_type" {
                continue;
            }
            known.insert(struct_name.clone());
            emit_single_struct(
                spec,
                type_n,
                &struct_name,
                src,
                qfile,
                table_names.get(&struct_name).map(String::as_str),
                col,
            );
        }
    }
    known
}

fn emit_single_struct(
    spec: Node<'_>,
    struct_node: Node<'_>,
    struct_name: &str,
    src: &str,
    qfile: &str,
    table_name: Option<&str>,
    col: &mut GoCollector,
) {
    let nid = format!("type:{struct_name}");
    let lines = node_lines(spec);
    let is_entity = table_name.is_some();
    let mut fields = Vec::new();
    let mut field_types: BTreeMap<String, String> = BTreeMap::new();
    let mut persisted_fields = Vec::new();
    let mut db_columns = Vec::new();
    let mut js_risks = Vec::new();

    if let Some(field_list) = find_field_decl_list(struct_node) {
        let mut fc = field_list.walk();
        for fd in field_list.named_children(&mut fc) {
            if fd.kind() != "field_declaration" {
                continue;
            }
            let mut nc = fd.walk();
            let names: Vec<String> = fd
                .children_by_field_name("name", &mut nc)
                .map(|n| node_text(n, src).trim().to_string())
                .filter(|s| !s.is_empty())
                .collect();
            let Some(ty_node) = fd.child_by_field_name("type") else {
                continue;
            };
            if names.is_empty() {
                if let Some(embedded) = simple_go_type(ty_node, src) {
                    if !matches!(embedded.as_str(), "any" | "error") {
                        col.push_edge(
                            &nid,
                            &format!("type:{embedded}"),
                            EdgeRelation::EmbedsStruct,
                            qfile,
                            node_lines(fd).0,
                            json!({}),
                        );
                    }
                }
                continue;
            }
            let tag_str = fd
                .child_by_field_name("tag")
                .and_then(|t| unquote_go_string(node_text(t, src)))
                .unwrap_or_default();
            let tags = parse_struct_tags(&tag_str);
            let json_tag = parse_json_tag(tags.get("json").map(String::as_str));
            let gorm_tag = parse_gorm_tag(tags.get("gorm").map(String::as_str));
            let raw_type = node_text(ty_node, src).trim().to_string();
            let risk_type = is_js_precision_risk(&raw_type);

            for fname in names {
                let wire = json_tag
                    .name
                    .as_deref()
                    .unwrap_or(fname.as_str())
                    .to_string();
                if !json_tag.skip {
                    fields.push(wire.clone());
                    field_types.insert(wire.clone(), raw_type.clone());
                    if risk_type && !json_tag.string_encoded {
                        js_risks.push(wire);
                    }
                }
                if !gorm_tag.skip {
                    if let Some(explicit_col) = &gorm_tag.column {
                        persisted_fields.push(fname);
                        db_columns.push(explicit_col.clone());
                    } else if is_entity {
                        persisted_fields.push(fname.clone());
                        db_columns.push(camel_to_snake(&fname));
                    }
                }
            }
        }
    }

    let mut meta = json!({
        "fields": fields,
        "field_types": field_types,
        "persisted_fields": persisted_fields,
        "db_columns": db_columns,
        "js_precision_risks": js_risks,
    });
    if let Some(tbl) = table_name {
        meta["table_name"] = json!(tbl);
        col.push_edge(
            &nid,
            &format!("table:{tbl}"),
            EdgeRelation::ReadsTable,
            qfile,
            lines.0,
            json!({}),
        );
    }
    let role = if is_entity {
        NodeRole::Entity
    } else {
        NodeRole::Dto
    };
    col.make_node(
        nid,
        qfile,
        NodeKind::TypeContract,
        role,
        struct_name.into(),
        lines,
        meta,
    );
}

fn find_field_decl_list(struct_node: Node<'_>) -> Option<Node<'_>> {
    let mut c = struct_node.walk();
    let res = struct_node
        .named_children(&mut c)
        .find(|ch| ch.kind() == "field_declaration_list");
    res
}

struct JsonTagInfo {
    name: Option<String>,
    skip: bool,
    string_encoded: bool,
}

fn parse_json_tag(raw: Option<&str>) -> JsonTagInfo {
    let Some(val) = raw else {
        return JsonTagInfo {
            name: None,
            skip: false,
            string_encoded: false,
        };
    };
    if val == "-" {
        return JsonTagInfo {
            name: None,
            skip: true,
            string_encoded: false,
        };
    }
    let parts: Vec<&str> = val.split(',').collect();
    let name = parts
        .first()
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(String::from);
    let string_encoded = parts.iter().skip(1).any(|o| o.trim() == "string");
    JsonTagInfo {
        name,
        skip: false,
        string_encoded,
    }
}

struct GormTagInfo {
    column: Option<String>,
    skip: bool,
}

fn parse_gorm_tag(raw: Option<&str>) -> GormTagInfo {
    let Some(val) = raw else {
        return GormTagInfo {
            column: None,
            skip: false,
        };
    };
    let mut skip = false;
    let mut column = None;
    for part in val.split(';') {
        let p = part.trim();
        if p == "-" || p == "-:all" {
            skip = true;
        } else if let Some(rest) = p.strip_prefix("column:") {
            let c = rest.trim();
            if !c.is_empty() {
                column = Some(c.to_string());
            }
        }
    }
    GormTagInfo { column, skip }
}

fn parse_struct_tags(tag: &str) -> HashMap<String, String> {
    let (mut rest, mut out) = (tag, HashMap::new());
    while !rest.is_empty() {
        rest = rest.trim_start();
        let Some(colon) = rest.find(':') else { break };
        if rest[..colon].chars().any(char::is_whitespace) || colon == 0 {
            break;
        }
        let key = rest[..colon].to_string();
        rest = &rest[colon + 1..];
        let Some(after_q) = rest.strip_prefix('"') else {
            break;
        };
        let mut val = String::new();
        let mut chars = after_q.char_indices();
        let mut end_idx = None;
        while let Some((idx, ch)) = chars.next() {
            if ch == '\\' {
                if let Some((_, esc)) = chars.next() {
                    val.push(esc);
                }
            } else if ch == '"' {
                end_idx = Some(idx + ch.len_utf8());
                break;
            } else {
                val.push(ch);
            }
        }
        let Some(ei) = end_idx else { break };
        rest = &after_q[ei..];
        out.insert(key, val);
    }
    out
}

fn is_js_precision_risk(raw_type: &str) -> bool {
    let mut t = raw_type.trim();
    loop {
        if let Some(rest) = t.strip_prefix('*') {
            t = rest.trim();
        } else if let Some(rest) = t.strip_prefix("[]") {
            t = rest.trim();
        } else if t.starts_with('[') {
            if let Some(close) = t.find(']') {
                t = t[close + 1..].trim();
            } else {
                break;
            }
        } else {
            break;
        }
    }
    matches!(t, "int64" | "uint64")
}
