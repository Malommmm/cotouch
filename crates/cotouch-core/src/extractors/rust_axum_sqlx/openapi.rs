use std::{
    collections::{BTreeMap, BTreeSet, HashSet},
    path::Path,
};

use serde_json::{json, Value};

use super::{join_paths, make_node, HTTP_VERBS};
use crate::extractors::rust_tauri::{dto_node_id, push_edge};
use crate::extractors::{canonicalize_http_path, read_lossy, RepoContext};
use crate::schema::{EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, Provenance};

pub(super) fn ingest_openapi_file(
    ctx: &RepoContext<'_>,
    root: &Path,
    rel: &str,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let Some((raw, doc)) = read_lossy(&root.join(rel)).and_then(|r| {
        serde_json::from_str::<Value>(&r)
            .or_else(|_| serde_yaml::from_str::<Value>(&r))
            .ok()
            .map(|d| (r, d))
    }) else {
        return;
    };
    if doc.get("openapi").is_none() && doc.get("swagger").is_none() {
        return;
    }
    let (qfile, lcnt, mut enum_names) = (
        ctx.qualify_file(rel),
        raw.lines().count().max(1),
        HashSet::new(),
    );
    if let Some(map) = doc
        .pointer("/components/schemas")
        .or_else(|| doc.get("definitions"))
        .and_then(Value::as_object)
    {
        for (sname, sobj) in map {
            if let Some(ev) = sobj.get("enum").and_then(Value::as_array) {
                let members: Vec<String> = ev
                    .iter()
                    .filter_map(|v| v.as_str().map(String::from))
                    .collect();
                enum_names.insert(sname.clone());
                nodes.insert(
                    format!("enum:{sname}"),
                    make_node(
                        format!("enum:{sname}"),
                        &qfile,
                        NodeKind::EnumType,
                        NodeRole::EnumDef,
                        sname.clone(),
                        (1, lcnt),
                        Provenance::Openapi,
                        json!({"variants": members, "members": members}),
                    ),
                );
            } else {
                let (mut fields, mut risks) = (BTreeSet::new(), BTreeSet::new());
                for sub in std::iter::once(sobj).chain(
                    sobj.get("allOf")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten(),
                ) {
                    collect_openapi_props(sub, &mut fields, &mut risks);
                }
                nodes.insert(
                    format!("type:{sname}"),
                    make_node(
                        format!("type:{sname}"),
                        &qfile,
                        NodeKind::TypeContract,
                        NodeRole::Dto,
                        sname.clone(),
                        (1, lcnt),
                        Provenance::Openapi,
                        json!({"fields": fields, "js_precision_risks": risks}),
                    ),
                );
            }
        }
    }
    let base_pref = doc.get("basePath").and_then(Value::as_str).unwrap_or("");
    let Some(paths) = doc.get("paths").and_then(Value::as_object) else {
        return;
    };
    for (rpath, pitem) in paths {
        let Some(pobj) = pitem.as_object() else {
            continue;
        };
        let full_raw = if base_pref.is_empty() || base_pref == "/" {
            rpath.clone()
        } else {
            join_paths(base_pref, rpath)
        };
        for verb in HTTP_VERBS {
            let Some(op) = pobj.get(*verb) else { continue };
            let (m, canon) = (verb.to_ascii_uppercase(), canonicalize_http_path(&full_raw));
            let nid = format!("api:{m}:{canon}");
            nodes.insert(nid.clone(), make_node(nid.clone(), &qfile, NodeKind::Endpoint, NodeRole::Controller, format!("{m} {canon}"), (1, lcnt), Provenance::Openapi, json!({"method": m, "canonical_path": canon, "operation_id": op.get("operationId")})));
            let (mut req_refs, mut resp_refs) = (BTreeSet::new(), BTreeSet::new());
            for k in ["requestBody", "parameters"] {
                if let Some(v) = op.get(k) {
                    collect_json_refs(v, &mut req_refs);
                }
            }
            if let Some(rs) = op.get("responses") {
                collect_json_refs(rs, &mut resp_refs);
            }
            for (refs, rel) in [
                (req_refs, EdgeRelation::AcceptsType),
                (resp_refs, EdgeRelation::ReturnsType),
            ] {
                for r in refs {
                    push_edge(
                        edges,
                        &nid,
                        &dto_node_id(&r, &enum_names),
                        rel,
                        &qfile,
                        1,
                        json!({}),
                    );
                }
            }
        }
    }
}
fn collect_openapi_props(
    sobj: &Value,
    fields: &mut BTreeSet<String>,
    risks: &mut BTreeSet<String>,
) {
    if let Some(props) = sobj.get("properties").and_then(Value::as_object) {
        for (pk, pv) in props {
            fields.insert(pk.clone());
            if pv.get("format").and_then(Value::as_str) == Some("int64") {
                risks.insert(pk.clone());
            }
        }
    }
}
fn collect_json_refs(v: &Value, out: &mut BTreeSet<String>) {
    match v {
        Value::Object(m) => {
            if let Some(name) = m
                .get("$ref")
                .and_then(Value::as_str)
                .and_then(|r| r.rsplit('/').next())
                .filter(|s| !s.is_empty())
            {
                out.insert(name.to_string());
            }
            for child in m.values() {
                collect_json_refs(child, out);
            }
        }
        Value::Array(a) => {
            for child in a {
                collect_json_refs(child, out);
            }
        }
        _ => {}
    }
}
