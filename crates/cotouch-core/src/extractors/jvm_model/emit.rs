use std::collections::{BTreeMap, HashSet};

use serde_json::{json, Value};

use super::meta::{
    annotation_simple_name, extract_mp_entity, is_ignored_supertype, strip_lombok_is,
};
use super::{JvmTypeSummary, ParsedFileResult};
use crate::extractors::is_test_file;
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};

pub(crate) fn emit_unit(
    qfile: &str,
    rel_path: &str,
    src: &str,
    parsed: &ParsedFileResult,
) -> ExtractedUnit {
    let lcnt = src.lines().count().max(1);
    let fname = rel_path
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or(rel_path)
        .to_string();
    let (file_conf, file_meta) = if parsed.parse_failed {
        (Confidence::BlindSpot, json!({"parse_error": true}))
    } else {
        (Confidence::Exact, json!({}))
    };
    let mut nodes = vec![NodeRow {
        node_id: format!("file:{qfile}"),
        file: qfile.into(),
        kind: NodeKind::File,
        role: classify_jvm_file_role(rel_path),
        name: fname,
        start_line: 1,
        end_line: lcnt,
        platform_tag: String::new(),
        provenance: Provenance::Treesitter,
        confidence: file_conf,
        meta_json: file_meta.to_string(),
    }];
    let (mut edges, mut seen_edges) = (Vec::new(), HashSet::new());
    let local_ifaces: HashSet<&str> = parsed
        .types
        .iter()
        .filter(|t| t.is_interface)
        .map(|t| t.simple_name.as_str())
        .collect();

    for (t, inner) in parsed.types.iter().zip(parsed.internals.iter()) {
        if t.is_enum {
            let meta = json!({
                "fqcn": t.fqcn,
                "members": t.enum_constants,
                "variants": t.enum_constants,
            });
            nodes.push(make_node(
                format!("enum:{}", t.simple_name),
                qfile,
                NodeKind::EnumType,
                NodeRole::EnumDef,
                t,
                meta,
            ));
            continue;
        }
        let mp_entity = extract_mp_entity(&t.generic_super_args);
        if t.is_interface {
            emit_interface_node(
                qfile,
                t,
                inner,
                mp_entity,
                &mut nodes,
                &mut edges,
                &mut seen_edges,
            );
            continue;
        }
        emit_type_node(
            qfile,
            t,
            inner,
            &local_ifaces,
            &mut nodes,
            &mut edges,
            &mut seen_edges,
        );
    }
    ExtractedUnit {
        nodes,
        edges,
        regions: Vec::new(),
    }
}

fn emit_interface_node(
    qfile: &str,
    t: &JvmTypeSummary,
    inner: &super::TypeInternals,
    mp_entity: Option<String>,
    nodes: &mut Vec<NodeRow>,
    edges: &mut Vec<EdgeRow>,
    seen: &mut HashSet<(String, String, EdgeRelation)>,
) {
    let nid = format!("iface:{}", t.simple_name);
    let unannotated: Vec<&str> = t
        .methods
        .iter()
        .filter(|m| m.is_abstract && !m.has_inline_sql_annotation)
        .map(|m| m.name.as_str())
        .collect();
    let annotated: Vec<&str> = t
        .methods
        .iter()
        .filter(|m| m.has_inline_sql_annotation)
        .map(|m| m.name.as_str())
        .collect();
    let mut meta = json!({
        "fqcn": t.fqcn,
        "is_mapper": t.is_mapper,
        "unannotated_methods": unannotated,
        "annotated_methods": annotated,
        "supertypes": t.supertypes,
    });
    if let Some(ent) = mp_entity {
        meta["mp_entity"] = json!(ent);
    }
    let role = if t.is_mapper {
        NodeRole::Repository
    } else {
        NodeRole::Service
    };
    nodes.push(make_node(
        nid.clone(),
        qfile,
        NodeKind::InterfaceTrait,
        role,
        t,
        meta,
    ));
    for sup in inner
        .iface_supers
        .iter()
        .chain(inner.kotlin_unknown_supers.iter())
    {
        if !is_ignored_supertype(sup) {
            push_edge(
                edges,
                seen,
                &nid,
                &format!("iface:{sup}"),
                EdgeRelation::Implements,
                qfile,
                t.start_line,
            );
        }
    }
}

pub(crate) fn build_type_meta(t: &JvmTypeSummary) -> Value {
    let wire_iter = t
        .fields
        .values()
        .filter(|f| !t.skipped_wire_fields.contains(&f.name));
    let wire_fields: Vec<&str> = wire_iter.clone().map(|f| f.wire_name.as_str()).collect();
    let field_types: BTreeMap<&str, &str> = wire_iter
        .clone()
        .map(|f| (f.wire_name.as_str(), f.field_type.as_str()))
        .collect();
    let persisted_fields: Vec<&str> = t
        .fields
        .values()
        .filter(|f| f.persisted)
        .map(|f| f.name.as_str())
        .collect();
    let db_columns: Vec<&str> = t
        .fields
        .values()
        .filter(|f| f.persisted)
        .filter_map(|f| f.db_column.as_deref())
        .collect();
    let js_risks: Vec<&str> = wire_iter
        .clone()
        .filter(|f| f.is_js_precision_risk)
        .map(|f| f.wire_name.as_str())
        .collect();
    let lombok_drifts: Vec<Value> = wire_iter
        .filter(|f| f.lombok_boolean_is_drift)
        .map(|f| json!({"field": f.name, "wire": strip_lombok_is(&f.name)}))
        .collect();
    let jackson_conflicts: Vec<Value> = t
        .jackson_format_conflicts
        .iter()
        .map(|(field, deser)| json!({"field": field, "deserializer": deser}))
        .collect();
    let mut meta = json!({
        "fqcn": t.fqcn,
        "fields": wire_fields,
        "field_types": field_types,
        "persisted_fields": persisted_fields,
        "db_columns": db_columns,
        "js_precision_risks": js_risks,
        "lombok_boolean_is_drift": lombok_drifts,
        "jackson_format_conflicts": jackson_conflicts,
        "supertypes": t.supertypes,
    });
    if let Some(tbl) = &t.table_name {
        meta["table_name"] = json!(tbl);
    }
    if let Some(ent) = extract_mp_entity(&t.generic_super_args) {
        meta["mp_entity"] = json!(ent);
    }
    meta
}

#[allow(clippy::too_many_arguments)]
fn emit_type_node(
    qfile: &str,
    t: &JvmTypeSummary,
    inner: &super::TypeInternals,
    local_ifaces: &HashSet<&str>,
    nodes: &mut Vec<NodeRow>,
    edges: &mut Vec<EdgeRow>,
    seen: &mut HashSet<(String, String, EdgeRelation)>,
) {
    let has_non_ignored_supers = inner
        .class_supers
        .iter()
        .chain(inner.iface_supers.iter())
        .chain(inner.kotlin_unknown_supers.iter())
        .any(|sup| !is_ignored_supertype(sup));
    if is_pure_spring_bean(t) && !has_non_ignored_supers {
        return;
    }
    let nid = format!("type:{}", t.simple_name);
    let meta = build_type_meta(t);
    if let Some(tbl) = &t.table_name {
        push_edge(
            edges,
            seen,
            &nid,
            &format!("table:{}", tbl.to_ascii_lowercase()),
            EdgeRelation::ReadsTable,
            qfile,
            t.start_line,
        );
    }
    nodes.push(make_node(
        nid.clone(),
        qfile,
        NodeKind::TypeContract,
        t.role,
        t,
        meta,
    ));
    for sup in &inner.class_supers {
        if !is_ignored_supertype(sup) {
            push_edge(
                edges,
                seen,
                &nid,
                &format!("type:{sup}"),
                EdgeRelation::EmbedsStruct,
                qfile,
                t.start_line,
            );
        }
    }
    for sup in &inner.iface_supers {
        if !is_ignored_supertype(sup) {
            push_edge(
                edges,
                seen,
                &nid,
                &format!("iface:{sup}"),
                EdgeRelation::Implements,
                qfile,
                t.start_line,
            );
        }
    }
    for sup in &inner.kotlin_unknown_supers {
        if is_ignored_supertype(sup) {
            continue;
        }
        let (dst, rel) = if local_ifaces.contains(sup.as_str()) || is_likely_iface_name(sup) {
            (format!("iface:{sup}"), EdgeRelation::Implements)
        } else {
            (format!("type:{sup}"), EdgeRelation::EmbedsStruct)
        };
        push_edge(edges, seen, &nid, &dst, rel, qfile, t.start_line);
    }
}

pub(crate) fn is_pure_spring_bean_parts(
    is_interface: bool,
    is_enum: bool,
    is_mapper: bool,
    is_entity: bool,
    simple_name: &str,
    ann_names: &[String],
) -> bool {
    if is_interface || is_enum || is_mapper || is_entity {
        return false;
    }
    let has_bean_ann = ann_names.iter().any(|a| {
        matches!(
            a.as_str(),
            "Service" | "Component" | "RestController" | "Controller" | "Aspect" | "Configuration"
        )
    });
    let is_dto_like_name = [
        "DTO", "Dto", "VO", "Vo", "DO", "Entity", "Req", "Resp", "Request", "Response", "Query",
        "Cmd",
    ]
    .iter()
    .any(|s| simple_name.ends_with(s));
    has_bean_ann && !is_dto_like_name
}

fn is_pure_spring_bean(t: &JvmTypeSummary) -> bool {
    let ann_names: Vec<String> = t
        .annotations
        .iter()
        .map(|raw| annotation_simple_name(raw))
        .collect();
    is_pure_spring_bean_parts(
        t.is_interface,
        t.is_enum,
        t.is_mapper,
        t.role == NodeRole::Entity || t.table_name.is_some(),
        &t.simple_name,
        &ann_names,
    )
}

fn is_likely_iface_name(name: &str) -> bool {
    [
        "Service",
        "Mapper",
        "Repository",
        "Listener",
        "Handler",
        "Callback",
        "Aware",
    ]
    .iter()
    .any(|suf| name.ends_with(suf))
}

fn make_node(
    node_id: String,
    qfile: &str,
    kind: NodeKind,
    role: NodeRole,
    t: &JvmTypeSummary,
    meta: Value,
) -> NodeRow {
    NodeRow {
        node_id,
        file: qfile.into(),
        kind,
        role,
        name: t.simple_name.clone(),
        start_line: t.start_line,
        end_line: t.end_line.max(t.start_line),
        platform_tag: String::new(),
        provenance: Provenance::Treesitter,
        confidence: Confidence::Exact,
        meta_json: meta.to_string(),
    }
}

fn push_edge(
    edges: &mut Vec<EdgeRow>,
    seen: &mut HashSet<(String, String, EdgeRelation)>,
    src: &str,
    dst: &str,
    rel: EdgeRelation,
    qfile: &str,
    line: usize,
) {
    if seen.insert((src.to_string(), dst.to_string(), rel)) {
        edges.push(EdgeRow {
            src_id: src.into(),
            dst_id: dst.into(),
            relation: rel,
            confidence: Confidence::Exact,
            evidence: format!("{qfile}:{line}"),
            meta_json: "{}".into(),
        });
    }
}

pub(crate) fn classify_jvm_file_role(rel_path: &str) -> NodeRole {
    let norm = rel_path.replace('\\', "/");
    if is_test_file(&norm) {
        return NodeRole::TestSuite;
    }
    let stem = norm
        .rsplit('/')
        .next()
        .unwrap_or(&norm)
        .rsplit_once('.')
        .map_or(norm.as_str(), |(s, _)| s);
    if stem.ends_with("Controller") {
        NodeRole::Controller
    } else if stem.ends_with("Mapper") || stem.ends_with("Repository") || stem.ends_with("Dao") {
        NodeRole::Repository
    } else if stem.ends_with("Service") || stem.ends_with("ServiceImpl") || stem.ends_with("Facade")
    {
        NodeRole::Service
    } else if stem.ends_with("DO") || stem.ends_with("Entity") {
        NodeRole::Entity
    } else if [
        "VO", "DTO", "Req", "Resp", "Request", "Response", "Query", "Cmd",
    ]
    .iter()
    .any(|s| stem.ends_with(s))
    {
        NodeRole::Dto
    } else {
        NodeRole::SharedUtil
    }
}

pub(crate) fn resolve_type_role(
    is_enum: bool,
    is_interface: bool,
    is_mapper: bool,
    has_entity_ann: bool,
    ann_names: &[String],
    supertypes: &[String],
) -> NodeRole {
    if is_enum {
        NodeRole::EnumDef
    } else if has_entity_ann {
        NodeRole::Entity
    } else if is_interface {
        if is_mapper {
            NodeRole::Repository
        } else {
            NodeRole::Service
        }
    } else if ann_names
        .iter()
        .any(|a| matches!(a.as_str(), "RestController" | "Controller"))
    {
        NodeRole::Controller
    } else if ann_names.iter().any(|a| a == "Aspect") {
        NodeRole::AspectGuard
    } else if ann_names
        .iter()
        .any(|a| matches!(a.as_str(), "Service" | "Component"))
        || supertypes
            .iter()
            .any(|s| matches!(s.as_str(), "ServiceImpl" | "MPJBaseServiceImpl"))
    {
        NodeRole::Service
    } else if ann_names.iter().any(|a| a == "Configuration") {
        NodeRole::SharedUtil
    } else if is_mapper || ann_names.iter().any(|a| a == "Repository") {
        NodeRole::Repository
    } else {
        NodeRole::Dto
    }
}
