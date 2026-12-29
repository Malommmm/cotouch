use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde_json::{json, Value};

use super::xml_parse::{ParsedMapperXml, ParsedResultMap};
use crate::extractors::jvm_model::JvmTypeSummary;
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};

const NON_ENTITY_RM_SUFFIXES: &[&str] = &[
    "VO", "Vo", "DTO", "Dto", "BO", "Bo", "Detail", "Result", "Param", "Request", "Response",
    "Payload", "Example", "Criteria", "Node", "Tree",
];

#[allow(clippy::too_many_arguments)]
pub(super) fn try_promote_pojo(
    mapper: &ParsedMapperXml,
    rm: &ParsedResultMap,
    rm_tables: &HashMap<String, (BTreeSet<String>, BTreeSet<String>)>,
    mapper_reads: &BTreeSet<String>,
    mapper_writes: &BTreeSet<String>,
    jvm_models: &mut [JvmTypeSummary],
    by_fqcn: &HashMap<String, usize>,
    by_simple: &HashMap<String, Vec<usize>>,
    promoted_indices: &mut HashSet<usize>,
    promoted_by_file: &mut BTreeMap<String, ExtractedUnit>,
) {
    let ty = rm.type_name.trim();
    if ty.is_empty() || is_builtin_rm_type(ty) {
        return;
    }
    let simple = ty.rsplit('.').next().unwrap_or(ty);
    if NON_ENTITY_RM_SUFFIXES.iter().any(|s| simple.ends_with(s)) {
        return;
    }
    let Some(idx) = by_fqcn
        .get(ty)
        .copied()
        .or_else(|| by_simple.get(simple).filter(|v| v.len() == 1).map(|v| v[0]))
    else {
        return;
    };
    let model = &mut jvm_models[idx];
    if model.is_enum || model.is_interface || model.table_name.is_some() {
        return;
    }
    let Some(table) = pick_primary_table(
        &rm.id,
        &model.simple_name,
        rm_tables,
        mapper_reads,
        mapper_writes,
    ) else {
        return;
    };
    model.table_name = Some(table.clone());
    model.role = NodeRole::Entity;
    if !promoted_indices.insert(idx) {
        return;
    }
    let unit = promoted_by_file.entry(model.file.clone()).or_default();
    let nid = format!("type:{}", model.simple_name);
    let mut meta = build_promoted_meta(model, &table);
    meta["promoted_from_result_map"] = json!(true);
    unit.nodes.push(NodeRow {
        node_id: nid.clone(),
        file: model.file.clone(),
        kind: NodeKind::TypeContract,
        role: NodeRole::Entity,
        name: model.simple_name.clone(),
        start_line: model.start_line,
        end_line: model.end_line.max(model.start_line),
        platform_tag: String::new(),
        provenance: Provenance::Treesitter,
        confidence: Confidence::Exact,
        meta_json: meta.to_string(),
    });
    unit.edges.push(EdgeRow {
        src_id: nid,
        dst_id: format!("table:{table}"),
        relation: EdgeRelation::ReadsTable,
        confidence: Confidence::Exact,
        evidence: format!("{}:{}", mapper.qfile, rm.line),
        meta_json: "{}".into(),
    });
}

fn pick_primary_table(
    rm_id: &str,
    simple_name: &str,
    rm_tables: &HashMap<String, (BTreeSet<String>, BTreeSet<String>)>,
    mapper_reads: &BTreeSet<String>,
    mapper_writes: &BTreeSet<String>,
) -> Option<String> {
    let cand = entity_snake_candidate(simple_name);
    if let Some((reads, writes)) = rm_tables.get(rm_id) {
        let union: Vec<&String> = reads.iter().chain(writes.iter()).collect();
        if !union.is_empty() {
            return pick_from_tables(&union, &cand, true);
        }
    }
    let id_low = rm_id.to_ascii_lowercase();
    let simp_low = simple_name.to_ascii_lowercase();
    let is_primary = id_low == "baseresultmap"
        || id_low == "resultmapwithblobs"
        || id_low == format!("{simp_low}result")
        || id_low == format!("{simp_low}map");
    if is_primary {
        let union: Vec<&String> = mapper_reads.union(mapper_writes).collect();
        return pick_from_tables(&union, &cand, false);
    }
    None
}

fn pick_from_tables(tables: &[&String], cand: &str, allow_first: bool) -> Option<String> {
    if tables.len() == 1 {
        return Some(tables[0].clone());
    }
    if !cand.is_empty() {
        if let Some(exact) = tables.iter().find(|t| t.as_str() == cand) {
            return Some((*exact).clone());
        }
        let suffix = format!("_{cand}");
        if let Some(hit) = tables.iter().find(|t| t.ends_with(&suffix)) {
            return Some((*hit).clone());
        }
    }
    allow_first.then(|| tables[0].clone())
}

fn entity_snake_candidate(simple: &str) -> String {
    let base = ["Entity", "Model", "Record", "DO", "PO"]
        .iter()
        .find_map(|suf| simple.strip_suffix(suf))
        .unwrap_or(simple);
    let mut out = String::new();
    for (i, ch) in base.chars().enumerate() {
        if ch.is_ascii_uppercase() {
            if i > 0 {
                out.push('_');
            }
            out.push(ch.to_ascii_lowercase());
        } else {
            out.push(ch.to_ascii_lowercase());
        }
    }
    out
}

fn is_builtin_rm_type(ty: &str) -> bool {
    let low = ty.to_ascii_lowercase();
    low.starts_with("java.")
        || low.starts_with("javax.")
        || low.starts_with("jakarta.")
        || matches!(
            low.as_str(),
            "map"
                | "hashmap"
                | "linkedhashmap"
                | "list"
                | "string"
                | "int"
                | "integer"
                | "long"
                | "double"
                | "float"
                | "boolean"
                | "bigdecimal"
        )
}

fn strip_lombok_is(name: &str) -> String {
    if let Some(rest) = name.strip_prefix("is") {
        let mut chars = rest.chars();
        if let Some(first) = chars.next() {
            if first.is_ascii_uppercase() {
                return format!("{}{}", first.to_ascii_lowercase(), chars.as_str());
            }
        }
    }
    name.to_string()
}

fn build_promoted_meta(m: &JvmTypeSummary, table: &str) -> Value {
    let fields: Vec<&str> = m.fields.values().map(|f| f.wire_name.as_str()).collect();
    let field_types: BTreeMap<&str, &str> = m
        .fields
        .values()
        .map(|f| (f.wire_name.as_str(), f.field_type.as_str()))
        .collect();
    let persisted_fields: Vec<&str> = m
        .fields
        .values()
        .filter(|f| f.persisted)
        .map(|f| f.name.as_str())
        .collect();
    let db_columns: Vec<&str> = m
        .fields
        .values()
        .filter(|f| f.persisted)
        .filter_map(|f| f.db_column.as_deref())
        .collect();
    let js_risks: Vec<&str> = m
        .fields
        .values()
        .filter(|f| f.is_js_precision_risk)
        .map(|f| f.wire_name.as_str())
        .collect();
    let lombok_drifts: Vec<Value> = m
        .fields
        .values()
        .filter(|f| f.lombok_boolean_is_drift)
        .map(|f| json!({"field": f.name, "wire": strip_lombok_is(&f.name)}))
        .collect();
    json!({
        "fqcn": m.fqcn,
        "fields": fields,
        "field_types": field_types,
        "persisted_fields": persisted_fields,
        "db_columns": db_columns,
        "js_precision_risks": js_risks,
        "lombok_boolean_is_drift": lombok_drifts,
        "jackson_format_conflicts": [],
        "supertypes": m.supertypes,
        "table_name": table,
    })
}
