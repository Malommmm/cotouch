use std::collections::HashMap;

use quick_xml::events::{BytesStart, Event};
use quick_xml::Reader;

#[derive(Debug, Clone)]
pub(super) enum SqlFragment {
    Text(String),
    Include(String),
    Bind,
    Tag {
        name: String,
        attrs: HashMap<String, String>,
        children: Vec<SqlFragment>,
    },
}

#[derive(Debug, Clone)]
pub(super) struct ParsedResultMap {
    pub(super) id: String,
    pub(super) type_name: String,
    pub(super) extends: Option<String>,
    pub(super) line: usize,
    pub(super) column_props: HashMap<String, String>,
    pub(super) property_columns: HashMap<String, String>,
}

#[derive(Debug, Clone)]
pub(super) struct ParsedStatement {
    pub(super) id: String,
    pub(super) kind: String,
    pub(super) result_map: Option<String>,
    pub(super) result_type: Option<String>,
    pub(super) line: usize,
    pub(super) body: Vec<SqlFragment>,
}

#[derive(Debug, Clone)]
pub(super) struct ParsedMapperXml {
    pub(super) qfile: String,
    pub(super) line_count: usize,
    pub(super) namespace: String,
    pub(super) simple_name: String,
    pub(super) sql_fragments: HashMap<String, Vec<SqlFragment>>,
    pub(super) result_maps: Vec<ParsedResultMap>,
    pub(super) statements: Vec<ParsedStatement>,
}

pub(super) fn parse_mapper_xml(qfile: &str, src: &str) -> Option<ParsedMapperXml> {
    let newlines: Vec<usize> = src
        .as_bytes()
        .iter()
        .enumerate()
        .filter_map(|(i, &b)| (b == b'\n').then_some(i))
        .collect();
    let line_at = |byte_pos: u64| -> usize {
        let p = (byte_pos as usize).saturating_sub(1);
        newlines.partition_point(|&nl| nl < p) + 1
    };

    let mut reader = Reader::from_str(src);
    reader.config_mut().trim_text(false);

    let mut depth: usize = 0;
    let mut saw_root = false;
    let mut mapper = ParsedMapperXml {
        qfile: qfile.to_string(),
        line_count: src.lines().count().max(1),
        namespace: String::new(),
        simple_name: String::new(),
        sql_fragments: HashMap::new(),
        result_maps: Vec::new(),
        statements: Vec::new(),
    };

    let mut active_sql_id: Option<String> = None;
    let mut active_rm: Option<ParsedResultMap> = None;
    let mut active_stmt: Option<ParsedStatement> = None;
    let mut tag_stack: Vec<(String, HashMap<String, String>, Vec<SqlFragment>)> = Vec::new();

    loop {
        let event = match reader.read_event() {
            Ok(ev) => ev,
            Err(_) => return None,
        };
        let line = line_at(reader.buffer_position());
        match event {
            Event::Eof => break,
            Event::Decl(_) | Event::DocType(_) | Event::Comment(_) | Event::PI(_) => {}
            Event::Start(e) => {
                let tag = tag_name(&e);
                let attrs = collect_attrs(&e);
                if !saw_root {
                    saw_root = true;
                    if tag != "mapper" {
                        return None;
                    }
                    let ns = attrs
                        .get("namespace")
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                    if ns.is_empty() {
                        return None;
                    }
                    mapper.simple_name = ns.rsplit('.').next().unwrap_or(&ns).to_string();
                    mapper.namespace = ns;
                    depth = 1;
                    continue;
                }
                if depth == 1 {
                    match tag.as_str() {
                        "sql" => {
                            active_sql_id = attrs.get("id").map(|s| s.trim().to_string());
                            tag_stack.clear();
                        }
                        "resultMap" => {
                            let id = attrs
                                .get("id")
                                .map(|s| s.trim().to_string())
                                .unwrap_or_default();
                            let type_name = attrs
                                .get("type")
                                .map(|s| s.trim().to_string())
                                .unwrap_or_default();
                            let extends = attrs
                                .get("extends")
                                .map(|s| s.trim().to_string())
                                .filter(|s| !s.is_empty());
                            active_rm = (!id.is_empty()).then_some(ParsedResultMap {
                                id,
                                type_name,
                                extends,
                                line,
                                column_props: HashMap::new(),
                                property_columns: HashMap::new(),
                            });
                        }
                        "select" | "insert" | "update" | "delete" => {
                            let id = attrs
                                .get("id")
                                .map(|s| s.trim().to_string())
                                .unwrap_or_default();
                            let result_map = attrs
                                .get("resultMap")
                                .map(|s| s.trim().to_string())
                                .filter(|s| !s.is_empty());
                            let result_type = attrs
                                .get("resultType")
                                .map(|s| s.trim().to_string())
                                .filter(|s| !s.is_empty());
                            active_stmt = (!id.is_empty()).then_some(ParsedStatement {
                                id,
                                kind: tag,
                                result_map,
                                result_type,
                                line,
                                body: Vec::new(),
                            });
                            tag_stack.clear();
                        }
                        _ => {}
                    }
                } else if depth >= 2 {
                    if let Some(rm) = active_rm.as_mut() {
                        if depth == 2 && matches!(tag.as_str(), "id" | "result") {
                            record_rm_col(rm, &attrs);
                        }
                    } else if active_sql_id.is_some() || active_stmt.is_some() {
                        tag_stack.push((tag.to_ascii_lowercase(), attrs, Vec::new()));
                    }
                }
                depth += 1;
            }
            Event::Empty(e) => {
                let tag = tag_name(&e);
                let attrs = collect_attrs(&e);
                if !saw_root {
                    return None;
                }
                if depth == 1 {
                    if tag == "resultMap" {
                        let id = attrs
                            .get("id")
                            .map(|s| s.trim().to_string())
                            .unwrap_or_default();
                        if !id.is_empty() {
                            mapper.result_maps.push(ParsedResultMap {
                                id,
                                type_name: attrs
                                    .get("type")
                                    .map(|s| s.trim().to_string())
                                    .unwrap_or_default(),
                                extends: attrs
                                    .get("extends")
                                    .map(|s| s.trim().to_string())
                                    .filter(|s| !s.is_empty()),
                                line,
                                column_props: HashMap::new(),
                                property_columns: HashMap::new(),
                            });
                        }
                    }
                } else if depth >= 2 {
                    if let Some(rm) = active_rm.as_mut() {
                        if depth == 2 && matches!(tag.as_str(), "id" | "result") {
                            record_rm_col(rm, &attrs);
                        }
                    } else if active_sql_id.is_some() || active_stmt.is_some() {
                        let node = match tag.to_ascii_lowercase().as_str() {
                            "include" => attrs
                                .get("refid")
                                .map(|s| s.trim().to_string())
                                .filter(|s| !s.is_empty())
                                .map(SqlFragment::Include),
                            "bind" => Some(SqlFragment::Bind),
                            other => Some(SqlFragment::Tag {
                                name: other.to_string(),
                                attrs,
                                children: Vec::new(),
                            }),
                        };
                        if let Some(n) = node {
                            push_fragment(
                                &mut tag_stack,
                                &mut active_stmt,
                                n,
                                &mut mapper,
                                &active_sql_id,
                            );
                        }
                    }
                }
            }
            Event::End(_) => {
                if depth == 0 {
                    return None;
                }
                depth -= 1;
                if depth == 1 {
                    if let Some(id) = active_sql_id.take() {
                        mapper.sql_fragments.entry(id).or_default();
                    }
                    if let Some(rm) = active_rm.take() {
                        mapper.result_maps.push(rm);
                    }
                    if let Some(st) = active_stmt.take() {
                        mapper.statements.push(st);
                    }
                    tag_stack.clear();
                } else if depth >= 2 && (active_sql_id.is_some() || active_stmt.is_some()) {
                    if let Some((name, attrs, children)) = tag_stack.pop() {
                        let node = match name.as_str() {
                            "include" => attrs
                                .get("refid")
                                .map(|s| s.trim().to_string())
                                .filter(|s| !s.is_empty())
                                .map(SqlFragment::Include)
                                .unwrap_or(SqlFragment::Bind),
                            "bind" => SqlFragment::Bind,
                            _ => SqlFragment::Tag {
                                name,
                                attrs,
                                children,
                            },
                        };
                        push_fragment(
                            &mut tag_stack,
                            &mut active_stmt,
                            node,
                            &mut mapper,
                            &active_sql_id,
                        );
                    }
                }
            }
            Event::Text(e) => {
                if depth >= 2 && (active_sql_id.is_some() || active_stmt.is_some()) {
                    let txt = e
                        .unescape()
                        .map(|c| c.into_owned())
                        .unwrap_or_else(|_| String::from_utf8_lossy(e.as_ref()).into_owned());
                    if !txt.is_empty() {
                        push_fragment(
                            &mut tag_stack,
                            &mut active_stmt,
                            SqlFragment::Text(txt),
                            &mut mapper,
                            &active_sql_id,
                        );
                    }
                }
            }
            Event::CData(e) => {
                if depth >= 2 && (active_sql_id.is_some() || active_stmt.is_some()) {
                    let txt = String::from_utf8_lossy(e.as_ref()).into_owned();
                    if !txt.is_empty() {
                        push_fragment(
                            &mut tag_stack,
                            &mut active_stmt,
                            SqlFragment::Text(txt),
                            &mut mapper,
                            &active_sql_id,
                        );
                    }
                }
            }
        }
    }

    (!mapper.namespace.is_empty()).then_some(mapper)
}

fn push_fragment(
    tag_stack: &mut [(String, HashMap<String, String>, Vec<SqlFragment>)],
    active_stmt: &mut Option<ParsedStatement>,
    node: SqlFragment,
    mapper: &mut ParsedMapperXml,
    active_sql_id: &Option<String>,
) {
    if let Some((_, _, children)) = tag_stack.last_mut() {
        children.push(node);
    } else if let Some(st) = active_stmt.as_mut() {
        st.body.push(node);
    } else if let Some(sql_id) = active_sql_id.as_deref() {
        mapper
            .sql_fragments
            .entry(sql_id.to_string())
            .or_default()
            .push(node);
    }
}

fn record_rm_col(rm: &mut ParsedResultMap, attrs: &HashMap<String, String>) {
    let col = attrs
        .get("column")
        .map(|s| s.trim().to_ascii_lowercase())
        .unwrap_or_default();
    let prop = attrs
        .get("property")
        .map(|s| s.trim().to_string())
        .unwrap_or_default();
    if !col.is_empty() && !prop.is_empty() {
        rm.column_props.insert(col.clone(), prop.clone());
        rm.property_columns.insert(prop, col);
    }
}

fn tag_name(e: &BytesStart<'_>) -> String {
    let raw = String::from_utf8_lossy(e.name().as_ref()).into_owned();
    raw.rsplit(':').next().unwrap_or(&raw).to_string()
}

fn collect_attrs(e: &BytesStart<'_>) -> HashMap<String, String> {
    let mut out = HashMap::new();
    for attr in e.attributes().flatten() {
        let k = String::from_utf8_lossy(attr.key.as_ref()).into_owned();
        let v = attr
            .unescape_value()
            .map(|c| c.into_owned())
            .unwrap_or_else(|_| String::from_utf8_lossy(attr.value.as_ref()).into_owned());
        out.insert(k, v);
    }
    out
}
