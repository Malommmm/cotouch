use std::collections::{BTreeMap, HashSet};

use serde_json::{json, Value};

use super::{parse_platform_map, resolve_platform_for_span};
use crate::extractors::{is_minified, LanguageExtractor, RepoContext};
use crate::schema::{Confidence, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance};
use crate::Result;

pub struct UniAppPagesExtractor;

impl LanguageExtractor for UniAppPagesExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        let l = rel_path.replace('\\', "/").to_ascii_lowercase();
        !is_minified(&l) && (l == "pages.json" || l.ends_with("/pages.json"))
    }

    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let clean = strip_jsonc(src);
        let Ok(Value::Object(root)) = serde_json::from_str::<Value>(&clean) else {
            return Ok(ExtractedUnit::default());
        };
        let has_pages = root.get("pages").is_some_and(Value::is_array);
        let has_sub = root.get("subPackages").is_some_and(Value::is_array)
            || root.get("subpackages").is_some_and(Value::is_array);
        if !has_pages && !has_sub {
            return Ok(ExtractedUnit::default());
        }

        let qfile = ctx.qualify_file(rel_path);
        let total_lines = src.lines().count().max(1);
        let pmap = parse_platform_map(src);
        let mut nodes = BTreeMap::<String, NodeRow>::new();
        let file_id = format!("file:{qfile}");
        nodes.insert(
            file_id.clone(),
            NodeRow {
                node_id: file_id,
                file: qfile.clone(),
                kind: NodeKind::File,
                role: NodeRole::SharedUtil,
                name: rel_path.rsplit('/').next().unwrap_or(rel_path).into(),
                start_line: 1,
                end_line: total_lines,
                platform_tag: "*".into(),
                provenance: Provenance::SfcSlicer,
                confidence: Confidence::Exact,
                meta_json: "{}".into(),
            },
        );

        let mut push_page =
            |raw_path: &str, sub_root: Option<&str>, style_title: Option<&str>, line: usize| {
                let clean_p = raw_path.replace('\\', "/");
                let clean_p = clean_p.trim_matches('/');
                if clean_p.is_empty() {
                    return;
                }
                let (route, clean_root) = match sub_root {
                    Some(r) => {
                        let nr = r.replace('\\', "/");
                        let nr = nr.trim_matches('/');
                        let full = if nr.is_empty() {
                            format!("/{clean_p}")
                        } else {
                            format!("/{nr}/{clean_p}")
                        };
                        (full, (!nr.is_empty()).then(|| nr.to_string()))
                    }
                    None => (format!("/{clean_p}"), None),
                };
                let title = style_title
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&route);
                let nid = format!("component:{qfile}:route:{route}");
                let mut meta = serde_json::Map::new();
                meta.insert("route_path".into(), json!(route));
                meta.insert("source".into(), json!("uniapp_pages_json"));
                if let Some(sr) = clean_root {
                    meta.insert("subpackage_root".into(), json!(sr));
                }
                nodes.insert(
                    nid.clone(),
                    NodeRow {
                        node_id: nid,
                        file: qfile.clone(),
                        kind: NodeKind::Component,
                        role: NodeRole::FePage,
                        name: title.into(),
                        start_line: line,
                        end_line: line,
                        platform_tag: resolve_platform_for_span(&pmap, line, line),
                        provenance: Provenance::SfcSlicer,
                        confidence: Confidence::Exact,
                        meta_json: Value::Object(meta).to_string(),
                    },
                );
            };

        if let Some(pages) = root.get("pages").and_then(Value::as_array) {
            let mut cursor = find_json_key_pos(&clean, 0, "pages").unwrap_or(0);
            for item in pages {
                let Some(obj) = item.as_object() else {
                    continue;
                };
                let Some(p) = obj.get("path").and_then(Value::as_str) else {
                    continue;
                };
                let line = find_next_kv_line(&clean, &mut cursor, "path", p).unwrap_or(1);
                let title = obj
                    .get("style")
                    .and_then(|s| s.get("navigationBarTitleText"))
                    .and_then(Value::as_str);
                push_page(p, None, title, line);
            }
        }

        let mut seen_sub_keys = HashSet::new();
        for key in ["subPackages", "subpackages"] {
            if !seen_sub_keys.insert(key) {
                continue;
            }
            let Some(subs) = root.get(key).and_then(Value::as_array) else {
                continue;
            };
            let mut cursor = find_json_key_pos(&clean, 0, key).unwrap_or(0);
            for sub in subs {
                let Some(sobj) = sub.as_object() else {
                    continue;
                };
                let sub_root = sobj.get("root").and_then(Value::as_str).unwrap_or("");
                if !sub_root.is_empty() {
                    let _ = find_next_kv_line(&clean, &mut cursor, "root", sub_root);
                }
                let Some(spages) = sobj.get("pages").and_then(Value::as_array) else {
                    continue;
                };
                for item in spages {
                    let Some(obj) = item.as_object() else {
                        continue;
                    };
                    let Some(p) = obj.get("path").and_then(Value::as_str) else {
                        continue;
                    };
                    let line = find_next_kv_line(&clean, &mut cursor, "path", p).unwrap_or(1);
                    let title = obj
                        .get("style")
                        .and_then(|s| s.get("navigationBarTitleText"))
                        .and_then(Value::as_str);
                    push_page(p, Some(sub_root), title, line);
                }
            }
        }

        Ok(ExtractedUnit {
            nodes: nodes.into_values().collect(),
            edges: Vec::new(),
            regions: Vec::new(),
        })
    }
}

pub fn strip_jsonc(src: &str) -> String {
    let b = src.as_bytes();
    let (mut i, mut in_str, mut no_comments) = (0usize, false, Vec::with_capacity(b.len()));
    while i < b.len() {
        if in_str {
            no_comments.push(b[i]);
            if b[i] == b'\\' && i + 1 < b.len() {
                no_comments.push(b[i + 1]);
                i += 2;
                continue;
            }
            if b[i] == b'"' {
                in_str = false;
            }
            i += 1;
            continue;
        }
        if b[i] == b'"' {
            in_str = true;
            no_comments.push(b[i]);
            i += 1;
        } else if b[i..].starts_with(b"//") {
            i += 2;
            while i < b.len() && b[i] != b'\n' {
                i += 1;
            }
        } else if b[i..].starts_with(b"/*") {
            i += 2;
            while i < b.len() && !b[i..].starts_with(b"*/") {
                if b[i] == b'\n' {
                    no_comments.push(b'\n');
                }
                i += 1;
            }
            i = (i + 2).min(b.len());
        } else {
            no_comments.push(b[i]);
            i += 1;
        }
    }
    let mut out = Vec::with_capacity(no_comments.len());
    let (mut j, mut s_open) = (0usize, false);
    while j < no_comments.len() {
        let ch = no_comments[j];
        if s_open {
            out.push(ch);
            if ch == b'\\' && j + 1 < no_comments.len() {
                out.push(no_comments[j + 1]);
                j += 2;
                continue;
            }
            if ch == b'"' {
                s_open = false;
            }
            j += 1;
            continue;
        }
        if ch == b'"' {
            s_open = true;
            out.push(ch);
            j += 1;
        } else if ch == b',' {
            let mut k = j + 1;
            while k < no_comments.len() && no_comments[k].is_ascii_whitespace() {
                k += 1;
            }
            if k < no_comments.len() && matches!(no_comments[k], b']' | b'}') {
                j += 1;
            } else {
                out.push(ch);
                j += 1;
            }
        } else {
            out.push(ch);
            j += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn find_json_key_pos(clean: &str, from: usize, key: &str) -> Option<usize> {
    let needle = format!("\"{key}\"");
    let slice = clean.get(from..)?;
    let mut pos = 0usize;
    while let Some(rel) = slice[pos..].find(&needle) {
        let after = from + pos + needle.len();
        if clean.get(after..)?.trim_start().starts_with(':') {
            return Some(after);
        }
        pos += rel + needle.len();
    }
    None
}

fn find_next_kv_line(clean: &str, cursor: &mut usize, key: &str, val: &str) -> Option<usize> {
    let (needle, expected, mut pos) = (format!("\"{key}\""), format!("\"{val}\""), *cursor);
    while let Some(rel) = clean.get(pos..)?.find(&needle) {
        let key_start = pos + rel;
        let after_key = key_start + needle.len();
        if let Some(after_colon) = clean.get(after_key..)?.trim_start().strip_prefix(':') {
            let val_trimmed = after_colon.trim_start();
            if val_trimmed.starts_with(&expected) {
                *cursor = (clean.len() - val_trimmed.len()) + expected.len();
                return Some(clean[..key_start].bytes().filter(|&b| b == b'\n').count() + 1);
            }
        }
        pos = after_key;
    }
    None
}
