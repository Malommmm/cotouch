use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde_json::json;

use crate::extractors::jvm_model::JvmTypeSummary;
use crate::extractors::rust_axum_sqlx::sql_ast::analyze_sql_query;
use crate::extractors::{is_minified, RepoContext};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod promote;
mod sql_clean;
mod sql_ddl;
mod sql_lex;
mod xml_parse;

use promote::try_promote_pojo;
use sql_clean::{render_statement_sqls, resolve_ref};
use sql_lex::split_sql_statements;
use xml_parse::{parse_mapper_xml, ParsedMapperXml, ParsedResultMap, SqlFragment};

#[derive(Debug, Default)]
pub struct MybatisWorkspaceSummary {
    pub method_tables: HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)>,
    pub xml_units: Vec<(String, ExtractedUnit)>,
    pub sql_units: Vec<(String, ExtractedUnit)>,
    /// Partial patch units keyed by `model.file` containing ONLY promoted `type:<SimpleName>`
    /// nodes (`NodeRole::Entity`, `"table_name"`, `"promoted_from_result_map": true`) and their
    /// `ReadsTable -> table:<lower_name>` edges — NOT `file:<qfile>` or sibling types.
    ///
    /// Do NOT pass this alone or before `jvm_units` into `Store::sync_incremental`, or sibling
    /// nodes/file rows may be dropped or reverted. Call [`Self::merge_promoted_entities_into_units`]
    /// to patch the owning full file `ExtractedUnit`s in place before syncing.
    pub promoted_entity_units: Vec<(String, ExtractedUnit)>,
}

impl MybatisWorkspaceSummary {
    /// Merge promoted `type:<SimpleName>` node patches and `ReadsTable` edges into the owning
    /// full JVM file units in place, preserving `file:<qfile>` and any sibling types/edges.
    pub fn merge_promoted_entities_into_units(
        &self,
        target_units: &mut BTreeMap<String, ExtractedUnit>,
    ) {
        for (file, patch) in &self.promoted_entity_units {
            let entry = target_units.entry(file.clone()).or_default();
            for pnode in &patch.nodes {
                if let Some(existing) = entry.nodes.iter_mut().find(|n| n.node_id == pnode.node_id)
                {
                    *existing = pnode.clone();
                } else {
                    entry.nodes.push(pnode.clone());
                }
            }
            for pedge in &patch.edges {
                let exists = entry.edges.iter().any(|e| {
                    e.src_id == pedge.src_id
                        && e.dst_id == pedge.dst_id
                        && e.relation == pedge.relation
                });
                if !exists {
                    entry.edges.push(pedge.clone());
                }
            }
        }
    }
}

pub fn extract_mybatis_and_sql_workspace(
    ctx: &RepoContext<'_>,
    xml_files: &[(String, String)],
    sql_files: &[(String, String)],
    jvm_models: &mut [JvmTypeSummary],
) -> Result<MybatisWorkspaceSummary> {
    let mut mappers: Vec<ParsedMapperXml> = Vec::new();
    for (rel, src) in xml_files {
        if is_minified(rel) {
            continue;
        }
        let qfile = ctx.qualify_file(rel);
        if let Some(m) = parse_mapper_xml(&qfile, src) {
            mappers.push(m);
        }
    }
    mappers.sort_by(|a, b| a.qfile.cmp(&b.qfile));

    // Pass 1: index <sql> fragments and <resultMap> entries across all namespaces
    let mut fragments: HashMap<(String, String), Vec<SqlFragment>> = HashMap::new();
    let mut raw_rms: HashMap<(String, String), ParsedResultMap> = HashMap::new();
    let mut simple_to_ns: HashMap<String, Vec<String>> = HashMap::new();
    for m in &mappers {
        simple_to_ns
            .entry(m.simple_name.clone())
            .or_default()
            .push(m.namespace.clone());
        for (id, body) in &m.sql_fragments {
            fragments.insert((m.namespace.clone(), id.clone()), body.clone());
        }
        for rm in &m.result_maps {
            raw_rms.insert((m.namespace.clone(), rm.id.clone()), rm.clone());
        }
    }
    for list in simple_to_ns.values_mut() {
        list.sort();
        list.dedup();
    }

    let resolved_rms = resolve_all_result_maps(&raw_rms, &simple_to_ns);

    let mut by_fqcn: HashMap<String, usize> = HashMap::new();
    let mut by_simple: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, jm) in jvm_models.iter().enumerate() {
        by_fqcn.insert(jm.fqcn.clone(), i);
        by_simple.entry(jm.simple_name.clone()).or_default().push(i);
    }

    // Pass 2: statements, dynamic SQL cleaning, method_tables, XML nodes/edges, POJO promotion
    let mut method_tables: HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)> =
        HashMap::new();
    let mut xml_units: Vec<(String, ExtractedUnit)> = Vec::new();
    let mut promoted_by_file: BTreeMap<String, ExtractedUnit> = BTreeMap::new();
    let mut promoted_indices: HashSet<usize> = HashSet::new();

    for m in &mappers {
        let mut mapper_reads = BTreeSet::new();
        let mut mapper_writes = BTreeSet::new();
        let mut stmt_ids = Vec::new();
        let mut stmt_json = Vec::new();
        let mut rm_tables: HashMap<String, (BTreeSet<String>, BTreeSet<String>)> = HashMap::new();
        let mut edges = Vec::new();
        let mut seen_edges = HashSet::new();
        let xml_nid = format!("mapper_xml:{}", m.namespace);

        push_unique_edge(
            &mut edges,
            &mut seen_edges,
            format!("iface:{}", m.simple_name),
            xml_nid.clone(),
            EdgeRelation::BindsXml,
            format!("{}:1", m.qfile),
        );

        for st in &m.statements {
            let (mut reads, mut writes) = (BTreeSet::new(), BTreeSet::new());
            for rendered in render_statement_sqls(&m.namespace, &st.body, &fragments, &simple_to_ns)
            {
                for part in split_sql_statements(&rendered, false) {
                    let info = analyze_sql_query(&part, Some("mysql"));
                    reads.extend(info.reads);
                    writes.extend(info.writes);
                }
            }
            for key_ns in [&m.namespace, &m.simple_name] {
                let entry = method_tables
                    .entry((key_ns.clone(), st.id.clone()))
                    .or_default();
                entry.0.extend(reads.iter().cloned());
                entry.1.extend(writes.iter().cloned());
            }
            for t in &reads {
                push_unique_edge(
                    &mut edges,
                    &mut seen_edges,
                    xml_nid.clone(),
                    format!("table:{t}"),
                    EdgeRelation::ReadsTable,
                    format!("{}:{}", m.qfile, st.line),
                );
            }
            for t in &writes {
                push_unique_edge(
                    &mut edges,
                    &mut seen_edges,
                    xml_nid.clone(),
                    format!("table:{t}"),
                    EdgeRelation::WritesTable,
                    format!("{}:{}", m.qfile, st.line),
                );
            }
            if let Some(rm_ref) = &st.result_map {
                let bare = rm_ref.rsplit('.').next().unwrap_or(rm_ref);
                let rm_entry = rm_tables.entry(bare.to_string()).or_default();
                rm_entry.0.extend(reads.iter().cloned());
                rm_entry.1.extend(writes.iter().cloned());
            }
            mapper_reads.extend(reads.iter().cloned());
            mapper_writes.extend(writes.iter().cloned());
            stmt_ids.push(st.id.clone());
            stmt_json.push(json!({
                "id": st.id,
                "kind": st.kind,
                "result_map": st.result_map,
                "result_type": st.result_type,
                "reads_tables": reads.iter().collect::<Vec<_>>(),
                "writes_tables": writes.iter().collect::<Vec<_>>(),
                "line": st.line,
            }));
        }

        let mut rm_meta = BTreeMap::new();
        for rm in &m.result_maps {
            let (col_props, prop_cols) = resolved_rms
                .get(&(m.namespace.clone(), rm.id.clone()))
                .cloned()
                .unwrap_or_default();
            let ent_simple = rm
                .type_name
                .rsplit('.')
                .next()
                .unwrap_or(&rm.type_name)
                .to_string();
            let col_props_sorted: BTreeMap<String, String> = col_props.into_iter().collect();
            let prop_cols_sorted: BTreeMap<String, String> = prop_cols.into_iter().collect();
            rm_meta.insert(
                rm.id.clone(),
                json!({
                    "type": rm.type_name,
                    "entity_simple_name": ent_simple,
                    "extends": rm.extends,
                    "column_props": col_props_sorted,
                    "property_columns": prop_cols_sorted,
                }),
            );
            try_promote_pojo(
                m,
                rm,
                &rm_tables,
                &mapper_reads,
                &mapper_writes,
                jvm_models,
                &by_fqcn,
                &by_simple,
                &mut promoted_indices,
                &mut promoted_by_file,
            );
        }

        let fname = m.qfile.rsplit('/').next().unwrap_or(&m.qfile).to_string();
        let meta = json!({
            "namespace": m.namespace,
            "mapper_simple_name": m.simple_name,
            "statement_ids": stmt_ids,
            "statements": stmt_json,
            "result_maps": rm_meta,
            "reads_tables": mapper_reads.into_iter().collect::<Vec<_>>(),
            "writes_tables": mapper_writes.into_iter().collect::<Vec<_>>(),
        });
        let nodes = vec![
            NodeRow {
                node_id: format!("file:{}", m.qfile),
                file: m.qfile.clone(),
                kind: NodeKind::File,
                role: NodeRole::MapperXml,
                name: fname,
                start_line: 1,
                end_line: m.line_count,
                platform_tag: String::new(),
                provenance: Provenance::XmlAst,
                confidence: Confidence::Exact,
                meta_json: "{}".into(),
            },
            NodeRow {
                node_id: xml_nid,
                file: m.qfile.clone(),
                kind: NodeKind::MapperXml,
                role: NodeRole::MapperXml,
                name: m.simple_name.clone(),
                start_line: 1,
                end_line: m.line_count,
                platform_tag: String::new(),
                provenance: Provenance::XmlAst,
                confidence: Confidence::Exact,
                meta_json: meta.to_string(),
            },
        ];
        xml_units.push((
            m.qfile.clone(),
            ExtractedUnit {
                nodes,
                edges,
                regions: Vec::new(),
            },
        ));
    }

    let sql_units = sql_ddl::extract_sql_ddl_units(ctx, sql_files);
    Ok(MybatisWorkspaceSummary {
        method_tables,
        xml_units,
        sql_units,
        promoted_entity_units: promoted_by_file.into_iter().collect(),
    })
}

fn resolve_all_result_maps(
    raw_rms: &HashMap<(String, String), ParsedResultMap>,
    simple_to_ns: &HashMap<String, Vec<String>>,
) -> HashMap<(String, String), (HashMap<String, String>, HashMap<String, String>)> {
    let mut resolved = HashMap::new();
    for key in raw_rms.keys() {
        let mut visited = HashSet::new();
        let pair = resolve_rm_recursive(key, raw_rms, simple_to_ns, &mut visited);
        resolved.insert(key.clone(), pair);
    }
    resolved
}

fn resolve_rm_recursive(
    key: &(String, String),
    raw_rms: &HashMap<(String, String), ParsedResultMap>,
    simple_to_ns: &HashMap<String, Vec<String>>,
    visited: &mut HashSet<(String, String)>,
) -> (HashMap<String, String>, HashMap<String, String>) {
    if !visited.insert(key.clone()) {
        return (HashMap::new(), HashMap::new());
    }
    let Some(rm) = raw_rms.get(key) else {
        visited.remove(key);
        return (HashMap::new(), HashMap::new());
    };
    let (mut col_props, mut prop_cols) = if let Some(ext) = &rm.extends {
        if let Some(parent_key) = resolve_ref(&key.0, ext, raw_rms, simple_to_ns) {
            resolve_rm_recursive(&parent_key, raw_rms, simple_to_ns, visited)
        } else {
            (HashMap::new(), HashMap::new())
        }
    } else {
        (HashMap::new(), HashMap::new())
    };
    col_props.extend(rm.column_props.iter().map(|(k, v)| (k.clone(), v.clone())));
    prop_cols.extend(
        rm.property_columns
            .iter()
            .map(|(k, v)| (k.clone(), v.clone())),
    );
    visited.remove(key);
    (col_props, prop_cols)
}

fn push_unique_edge(
    edges: &mut Vec<EdgeRow>,
    seen: &mut HashSet<(String, String, EdgeRelation)>,
    src_id: String,
    dst_id: String,
    relation: EdgeRelation,
    evidence: String,
) {
    if seen.insert((src_id.clone(), dst_id.clone(), relation)) {
        edges.push(EdgeRow {
            src_id,
            dst_id,
            relation,
            confidence: Confidence::Exact,
            evidence,
            meta_json: "{}".into(),
        });
    }
}
