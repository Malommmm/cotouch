use std::{
    collections::{BTreeMap, BTreeSet, HashSet},
    path::Path,
};

use serde_json::json;

use super::make_node;
use crate::extractors::rust_tauri::{dto_node_id, push_edge};
use crate::extractors::{read_lossy, RepoContext};
use crate::schema::{EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, Provenance};

pub(super) fn ingest_proto_file(
    ctx: &RepoContext<'_>,
    root: &Path,
    rel: &str,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let Some(raw) = read_lossy(&root.join(rel)) else {
        return;
    };
    let (qfile, toks) = (
        ctx.qualify_file(rel),
        tokenize_proto(&strip_c_comments(&raw)),
    );
    let enum_names: HashSet<String> = toks
        .windows(2)
        .filter(|w| w[0].0 == "enum")
        .map(|w| w[1].0.clone())
        .collect();
    let (mut pkg, mut i) = (String::new(), 0usize);
    while i < toks.len() {
        let (tok, sl) = (&toks[i].0, toks[i].1);
        if tok == "package" {
            let mut ps = Vec::new();
            i += 1;
            while i < toks.len() && toks[i].0 != ";" {
                ps.push(toks[i].0.as_str());
                i += 1;
            }
            pkg = ps.concat();
        } else if matches!(tok.as_str(), "message" | "enum" | "service")
            && i + 2 < toks.len()
            && toks[i + 2].0 == "{"
        {
            let (name, (end_idx, el)) = (toks[i + 1].0.clone(), skip_braced(&toks, i + 2));
            let body = &toks[(i + 3).min(end_idx)..end_idx];
            match tok.as_str() {
                "message" => {
                    nodes.insert(
                        format!("type:{name}"),
                        make_node(
                            format!("type:{name}"),
                            &qfile,
                            NodeKind::TypeContract,
                            NodeRole::Dto,
                            name,
                            (sl, el),
                            Provenance::Proto,
                            json!({"fields": parse_proto_fields(body, true), "package": pkg}),
                        ),
                    );
                }
                "enum" => {
                    let vs = parse_proto_fields(body, false);
                    nodes.insert(
                        format!("enum:{name}"),
                        make_node(
                            format!("enum:{name}"),
                            &qfile,
                            NodeKind::EnumType,
                            NodeRole::EnumDef,
                            name,
                            (sl, el),
                            Provenance::Proto,
                            json!({"variants": vs, "members": vs, "package": pkg}),
                        ),
                    );
                }
                _ => parse_proto_service(&name, &pkg, body, &qfile, &enum_names, nodes, edges),
            }
            i = end_idx + 1;
            continue;
        }
        i += 1;
    }
}
fn parse_proto_service(
    sname: &str,
    pkg: &str,
    toks: &[(String, usize)],
    qfile: &str,
    enum_names: &HashSet<String>,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let mut i = 0;
    while i < toks.len() {
        if toks[i].0 == "rpc" && i + 1 < toks.len() {
            let (rname, sl) = (toks[i + 1].0.clone(), toks[i].1);
            i += 2;
            let req = parse_proto_paren_type(toks, &mut i);
            while i < toks.len() && toks[i].0 != "returns" {
                i += 1;
            }
            if i < toks.len() {
                i += 1;
            }
            let resp = parse_proto_paren_type(toks, &mut i);
            let el = if i < toks.len() && toks[i].0 == "{" {
                let (e, ln) = skip_braced(toks, i);
                i = e;
                ln
            } else {
                toks.get(i).map_or(sl, |t| t.1)
            };
            let gpath = if pkg.is_empty() {
                format!("/{sname}/{rname}")
            } else {
                format!("/{pkg}.{sname}/{rname}")
            };
            let nid = format!("api:GRPC:{gpath}");
            nodes.insert(nid.clone(), make_node(nid.clone(), qfile, NodeKind::Endpoint, NodeRole::RpcProto, format!("{sname}.{rname}"), (sl, el), Provenance::Proto, json!({"service": sname, "rpc": rname, "package": pkg, "canonical_path": gpath})));
            for (ty_opt, rel) in [
                (req, EdgeRelation::AcceptsType),
                (resp, EdgeRelation::ReturnsType),
            ] {
                if let Some(rt) = ty_opt.filter(|t| t != "Empty") {
                    push_edge(
                        edges,
                        &nid,
                        &dto_node_id(&rt, enum_names),
                        rel,
                        qfile,
                        sl,
                        json!({}),
                    );
                }
            }
        }
        i += 1;
    }
}
fn parse_proto_paren_type(toks: &[(String, usize)], i: &mut usize) -> Option<String> {
    if *i >= toks.len() || toks[*i].0 != "(" {
        return None;
    }
    *i += 1;
    let mut ps = Vec::new();
    while *i < toks.len() && toks[*i].0 != ")" {
        if toks[*i].0 != "stream" {
            ps.push(toks[*i].0.as_str());
        }
        *i += 1;
    }
    if *i < toks.len() {
        *i += 1;
    }
    ps.concat()
        .rsplit('.')
        .next()
        .filter(|s| !s.is_empty())
        .map(String::from)
}
fn parse_proto_fields(toks: &[(String, usize)], skip_nested: bool) -> Vec<String> {
    let (mut out, mut i) = (BTreeSet::new(), 0usize);
    while i < toks.len() {
        if skip_nested
            && matches!(toks[i].0.as_str(), "message" | "enum" | "oneof")
            && i + 2 < toks.len()
            && toks[i + 2].0 == "{"
        {
            i = skip_braced(toks, i + 2).0 + 1;
            continue;
        }
        if toks[i].0 == "="
            && i >= 1
            && (skip_nested || i < 2 || toks[i - 2].0 != "option")
            && toks[i - 1]
                .0
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '_')
        {
            out.insert(toks[i - 1].0.clone());
        }
        i += 1;
    }
    out.into_iter().collect()
}
fn strip_c_comments(raw: &str) -> String {
    let (b, mut out, mut i, mut in_str) = (raw.as_bytes(), Vec::with_capacity(raw.len()), 0, false);
    while i < b.len() {
        if in_str {
            out.push(b[i]);
            if b[i] == b'\\' && i + 1 < b.len() {
                i += 1;
                out.push(b[i]);
            } else if b[i] == b'"' {
                in_str = false;
            }
            i += 1;
        } else if b[i] == b'"' {
            in_str = true;
            out.push(b'"');
            i += 1;
        } else if i + 1 < b.len() && b[i] == b'/' && b[i + 1] == b'/' {
            while i < b.len() && b[i] != b'\n' {
                i += 1;
            }
        } else if i + 1 < b.len() && b[i] == b'/' && b[i + 1] == b'*' {
            i += 2;
            while i + 1 < b.len() && !(b[i] == b'*' && b[i + 1] == b'/') {
                if b[i] == b'\n' {
                    out.push(b'\n');
                }
                i += 1;
            }
            i = (i + 2).min(b.len());
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}
fn tokenize_proto(s: &str) -> Vec<(String, usize)> {
    let (mut out, mut cur, mut ln, mut in_s) = (Vec::new(), String::new(), 1usize, false);
    for ch in s.chars() {
        if in_s {
            cur.push(ch);
            if ch == '\n' {
                ln += 1;
            } else if ch == '"' {
                out.push((std::mem::take(&mut cur), ln));
                in_s = false;
            }
        } else if ch == '"' {
            if !cur.is_empty() {
                out.push((std::mem::take(&mut cur), ln));
            }
            in_s = true;
            cur.push(ch);
        } else if ch.is_whitespace() {
            if !cur.is_empty() {
                out.push((std::mem::take(&mut cur), ln));
            }
            if ch == '\n' {
                ln += 1;
            }
        } else if matches!(ch, '{' | '}' | '(' | ')' | ';' | '=' | ',' | '<' | '>') {
            if !cur.is_empty() {
                out.push((std::mem::take(&mut cur), ln));
            }
            out.push((ch.to_string(), ln));
        } else {
            cur.push(ch);
        }
    }
    if !cur.is_empty() {
        out.push((cur, ln));
    }
    out
}
fn skip_braced(toks: &[(String, usize)], open_idx: usize) -> (usize, usize) {
    let (mut d, mut i, mut ln) = (0i32, open_idx, toks.get(open_idx).map_or(1, |t| t.1));
    while i < toks.len() {
        ln = toks[i].1;
        if toks[i].0 == "{" {
            d += 1;
        } else if toks[i].0 == "}" {
            d -= 1;
            if d <= 0 {
                return (i, ln);
            }
        }
        i += 1;
    }
    (toks.len(), ln)
}
