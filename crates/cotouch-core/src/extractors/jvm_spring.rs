use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde_json::Value;

use crate::extractors::gateway::GatewayRewriteChain;
use crate::extractors::jvm_model::JvmTypeSummary;
use crate::extractors::RepoContext;
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::Result;

mod annot;
mod aop_tests;
mod closure;
mod parse_java;
mod parse_kotlin;
mod routes;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum ChannelKind {
    CacheRead,
    CacheEvict,
    Lock,
    PublishEvent,
    ConsumeEvent,
}

#[derive(Debug, Clone)]
pub(super) struct ChannelHit {
    pub kind: ChannelKind,
    pub key: String,
    pub op: &'static str,
    pub line: usize,
}

#[derive(Debug, Clone)]
pub(super) struct FieldInfo {
    pub name: String,
    pub simple_type: String,
}

#[derive(Debug, Clone)]
pub(super) struct ParamInfo {
    pub name: String,
    pub param_type: String,
    pub ann_names: Vec<String>,
}

#[derive(Debug, Clone)]
pub(super) struct CallSite {
    pub receiver: Option<String>,
    pub chain_parent: Option<String>,
    pub chain_root: Option<String>,
    pub method: String,
    pub arg_count: usize,
    pub first_str_arg: Option<String>,
    pub first_arg_raw: Option<String>,
    pub first_arg_type: Option<String>,
    pub line: usize,
}

#[derive(Debug, Clone)]
pub(super) struct InlineSql {
    pub sql: String,
}

#[derive(Debug, Clone, Default)]
pub(super) struct ReturnExpr {
    pub ident: Option<String>,
    pub constructed_type: Option<String>,
    pub wrapped_arg_ident: Option<String>,
    pub wrapped_arg_type: Option<String>,
}

#[derive(Debug, Clone)]
pub(super) struct ParsedMethod {
    pub name: String,
    pub start_line: usize,
    pub end_line: usize,
    pub annotations: Vec<String>,
    pub ann_names: Vec<String>,
    pub return_type: Option<String>,
    pub params: Vec<ParamInfo>,
    pub has_body: bool,
    pub calls: Vec<CallSite>,
    pub inline_sqls: Vec<InlineSql>,
    pub channels: Vec<ChannelHit>,
    pub enum_refs: BTreeSet<String>,
    pub switch_vars: BTreeSet<String>,
    pub local_vars: HashMap<String, String>,
    pub returns: Vec<ReturnExpr>,
    pub referenced_types: BTreeSet<String>,
    pub has_after_commit: bool,
    pub has_deferred_ann: bool,
}

#[derive(Debug, Clone)]
pub(super) struct ParsedType {
    pub fqcn: String,
    pub simple_name: String,
    pub qfile: String,
    pub is_test: bool,
    pub start_line: usize,
    pub end_line: usize,
    pub is_interface: bool,
    pub is_abstract: bool,
    pub is_enum: bool,
    pub is_annotation: bool,
    pub annotations: Vec<String>,
    pub ann_names: Vec<String>,
    pub supertypes: Vec<String>,
    pub iface_supers: Vec<String>,
    pub class_supers: Vec<String>,
    pub generic_super_args: Vec<(String, Vec<String>)>,
    pub fields: Vec<FieldInfo>,
    pub ctor_params: Vec<FieldInfo>,
    pub methods: Vec<ParsedMethod>,
    pub imports: Vec<String>,
    pub str_consts: HashMap<String, String>,
    pub enum_arg_strs: HashMap<String, Vec<String>>,
}

pub(super) struct TypeIndex<'a> {
    pub types: &'a [ParsedType],
    pub by_fqcn: HashMap<&'a str, usize>,
    pub by_simple: HashMap<&'a str, Vec<usize>>,
    pub known_enums: HashSet<String>,
    pub entity_tables: HashMap<String, String>,
    pub mapper_entities: HashMap<String, String>,
    pub service_entities: HashMap<String, String>,
    pub service_mappers: HashMap<String, String>,
    pub jpa_repo_entities: HashMap<String, String>,
    pub model_fqcn_by_simple: HashMap<String, Vec<String>>,
    pub model_methods_by_type: HashMap<String, BTreeSet<String>>,
    pub model_is_mapper: HashMap<String, bool>,
    pub meta_controllers: HashMap<String, Vec<String>>,
    pub impl_children: HashMap<String, Vec<usize>>,
    pub type_files_non_test: HashMap<String, Vec<String>>,
}

impl<'a> TypeIndex<'a> {
    pub(super) fn build(types: &'a [ParsedType], models: &[JvmTypeSummary]) -> Self {
        let (mut by_fqcn, mut by_simple) = (HashMap::new(), HashMap::<&'a str, Vec<usize>>::new());
        let (mut known_enums, mut entity_tables) = (HashSet::new(), HashMap::new());
        let (mut mapper_entities, mut service_entities, mut service_mappers, mut jpa_repo_entities) = (
            HashMap::new(),
            HashMap::new(),
            HashMap::new(),
            HashMap::new(),
        );
        let (mut model_fqcn_by_simple, mut model_methods_by_type) =
            (HashMap::<String, Vec<String>>::new(), HashMap::new());
        let mut model_is_mapper = HashMap::new();
        let (mut meta_controllers, mut impl_children) = (
            HashMap::<String, Vec<String>>::new(),
            HashMap::<String, Vec<usize>>::new(),
        );
        let mut type_files_non_test = HashMap::<String, Vec<String>>::new();

        for m in models {
            if m.is_enum {
                known_enums.insert(m.simple_name.clone());
            }
            if let Some(tbl) = &m.table_name {
                entity_tables.insert(m.simple_name.clone(), tbl.to_ascii_lowercase());
                entity_tables.insert(m.fqcn.clone(), tbl.to_ascii_lowercase());
            }
            register_generic_entities(
                &m.simple_name,
                &m.fqcn,
                &m.generic_super_args,
                &mut mapper_entities,
                &mut service_entities,
                &mut service_mappers,
                &mut jpa_repo_entities,
            );
            model_fqcn_by_simple
                .entry(m.simple_name.clone())
                .or_default()
                .push(m.fqcn.clone());
            let mnames: BTreeSet<String> = m.methods.iter().map(|md| md.name.clone()).collect();
            model_methods_by_type
                .entry(m.simple_name.clone())
                .or_insert_with(BTreeSet::new)
                .extend(mnames.clone());
            model_methods_by_type.insert(m.fqcn.clone(), mnames);
            model_is_mapper.insert(m.simple_name.clone(), m.is_mapper);
            if !m.file.is_empty() && !crate::extractors::is_test_file(&m.file) {
                type_files_non_test
                    .entry(m.simple_name.clone())
                    .or_default()
                    .push(m.file.clone());
                type_files_non_test
                    .entry(m.fqcn.clone())
                    .or_default()
                    .push(m.file.clone());
            }
        }

        for (idx, t) in types.iter().enumerate() {
            by_fqcn.insert(t.fqcn.as_str(), idx);
            by_simple
                .entry(t.simple_name.as_str())
                .or_default()
                .push(idx);
            if t.is_enum {
                known_enums.insert(t.simple_name.clone());
            }
            if t.is_annotation && t.ann_names.iter().any(|a| annot::is_controller_ann(a)) {
                meta_controllers.insert(t.simple_name.clone(), t.annotations.clone());
            }
            register_generic_entities(
                &t.simple_name,
                &t.fqcn,
                &t.generic_super_args,
                &mut mapper_entities,
                &mut service_entities,
                &mut service_mappers,
                &mut jpa_repo_entities,
            );
            for sup in &t.supertypes {
                impl_children.entry(sup.clone()).or_default().push(idx);
            }
            if !t.is_test {
                type_files_non_test
                    .entry(t.simple_name.clone())
                    .or_default()
                    .push(t.qfile.clone());
                type_files_non_test
                    .entry(t.fqcn.clone())
                    .or_default()
                    .push(t.qfile.clone());
            }
        }

        Self {
            types,
            by_fqcn,
            by_simple,
            known_enums,
            entity_tables,
            mapper_entities,
            service_entities,
            service_mappers,
            jpa_repo_entities,
            model_fqcn_by_simple,
            model_methods_by_type,
            model_is_mapper,
            meta_controllers,
            impl_children,
            type_files_non_test,
        }
    }

    pub(super) fn resolve_type_indices(&self, name: &str) -> Vec<usize> {
        if let Some(&i) = self.by_fqcn.get(name) {
            return vec![i];
        }
        let simple = crate::extractors::jvm_model::simple_type_name(name);
        self.by_simple
            .get(simple.as_str())
            .cloned()
            .unwrap_or_default()
    }

    pub(super) fn entity_table(&self, entity: &str) -> Option<String> {
        self.entity_tables.get(entity).cloned().or_else(|| {
            let s = crate::extractors::jvm_model::simple_type_name(entity);
            self.entity_tables.get(&s).cloned()
        })
    }

    pub(super) fn method_names_of_type(&self, sup: &str) -> BTreeSet<String> {
        if let Some(ms) = self.model_methods_by_type.get(sup) {
            return ms.clone();
        }
        let mut out = BTreeSet::new();
        for idx in self.resolve_type_indices(sup) {
            for m in &self.types[idx].methods {
                out.insert(m.name.clone());
            }
        }
        out
    }

    pub(super) fn is_known_enum(&self, raw_type: &str) -> bool {
        let s = crate::extractors::jvm_model::simple_type_name(raw_type);
        self.known_enums.contains(&s)
    }
}

fn register_generic_entities(
    simple: &str,
    fqcn: &str,
    generic_super_args: &[(String, Vec<String>)],
    mapper_entities: &mut HashMap<String, String>,
    service_entities: &mut HashMap<String, String>,
    service_mappers: &mut HashMap<String, String>,
    jpa_repo_entities: &mut HashMap<String, String>,
) {
    for (base, args) in generic_super_args {
        match base.as_str() {
            "BaseMapper" | "BaseMapperX" | "MPJBaseMapper" | "MpjBaseMapper" => {
                if let Some(ent) = args.first() {
                    mapper_entities.insert(simple.into(), ent.clone());
                    mapper_entities.insert(fqcn.into(), ent.clone());
                }
            }
            "IService" | "MPJBaseService" | "MpjBaseService" => {
                if let Some(ent) = args.first() {
                    service_entities.insert(simple.into(), ent.clone());
                    service_entities.insert(fqcn.into(), ent.clone());
                }
            }
            "ServiceImpl" | "MPJBaseServiceImpl" | "MpjBaseServiceImpl" => {
                if let Some(mp) = args.first() {
                    service_mappers.insert(simple.into(), mp.clone());
                    service_mappers.insert(fqcn.into(), mp.clone());
                }
                if let Some(ent) = args.get(1) {
                    service_entities.insert(simple.into(), ent.clone());
                    service_entities.insert(fqcn.into(), ent.clone());
                }
            }
            "JpaRepository"
            | "CrudRepository"
            | "PagingAndSortingRepository"
            | "MongoRepository" => {
                if let Some(ent) = args.first() {
                    jpa_repo_entities.insert(simple.into(), ent.clone());
                    jpa_repo_entities.insert(fqcn.into(), ent.clone());
                }
            }
            _ => {}
        }
    }
}

#[derive(Default)]
pub(super) struct UnitCollector {
    units: BTreeMap<
        String,
        (
            BTreeMap<String, NodeRow>,
            BTreeMap<(String, String, EdgeRelation), EdgeRow>,
        ),
    >,
}

impl UnitCollector {
    pub(super) fn push_node(&mut self, node: NodeRow) {
        let entry = self.units.entry(node.file.clone()).or_default();
        entry.0.insert(node.node_id.clone(), node);
    }

    pub(super) fn push_edge(&mut self, qfile: &str, edge: EdgeRow) {
        let entry = self.units.entry(qfile.to_string()).or_default();
        entry.1.insert(
            (edge.src_id.clone(), edge.dst_id.clone(), edge.relation),
            edge,
        );
    }

    pub(super) fn merge_node_meta(&mut self, qfile: &str, node_id: &str, patch: &[(&str, Value)]) {
        let Some(node) = self
            .units
            .get_mut(qfile)
            .and_then(|(ns, _)| ns.get_mut(node_id))
        else {
            return;
        };
        if let Ok(mut meta) = serde_json::from_str::<Value>(&node.meta_json) {
            if let Some(obj) = meta.as_object_mut() {
                for (k, v) in patch {
                    obj.insert((*k).to_string(), v.clone());
                }
                node.meta_json = meta.to_string();
            }
        }
    }

    pub(super) fn into_vec(self) -> Vec<(String, ExtractedUnit)> {
        self.units
            .into_iter()
            .map(|(qfile, (nodes, edges))| {
                (
                    qfile,
                    ExtractedUnit {
                        nodes: nodes.into_values().collect(),
                        edges: edges.into_values().collect(),
                        regions: Vec::new(),
                    },
                )
            })
            .collect()
    }
}

pub(super) fn make_node(
    node_id: String,
    qfile: &str,
    kind: NodeKind,
    role: NodeRole,
    name: String,
    (start_line, end_line): (usize, usize),
    meta: Value,
) -> NodeRow {
    NodeRow {
        node_id,
        file: qfile.into(),
        kind,
        role,
        name,
        start_line,
        end_line: end_line.max(start_line),
        platform_tag: String::new(),
        provenance: Provenance::Treesitter,
        confidence: Confidence::Exact,
        meta_json: meta.to_string(),
    }
}

pub(super) fn make_edge(
    src_id: String,
    dst_id: String,
    relation: EdgeRelation,
    qfile: &str,
    line: usize,
    meta: Value,
) -> EdgeRow {
    EdgeRow {
        src_id,
        dst_id,
        relation,
        confidence: Confidence::Exact,
        evidence: format!("{qfile}:{line}"),
        meta_json: meta.to_string(),
    }
}

pub fn extract_jvm_spring_workspace(
    ctx: &RepoContext<'_>,
    files: &[(String, String)],
    models: &[JvmTypeSummary],
    gateway: &GatewayRewriteChain,
    xml_method_tables: &HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)>,
) -> Result<Vec<(String, ExtractedUnit)>> {
    let mut all_types = Vec::new();
    for (rel, src) in files {
        let lower = rel.to_ascii_lowercase();
        if crate::extractors::is_minified(&lower) {
            continue;
        }
        let qfile = ctx.qualify_file(rel);
        let is_test = crate::extractors::is_test_file(&rel.replace('\\', "/"));
        if lower.ends_with(".java") {
            all_types.extend(parse_java::parse_java_spring(&qfile, is_test, src));
        } else if lower.ends_with(".kt") || lower.ends_with(".kts") {
            all_types.extend(parse_kotlin::parse_kotlin_spring(&qfile, is_test, src));
        }
    }

    let idx = TypeIndex::build(&all_types, models);
    let mut collector = UnitCollector::default();
    let ctx_path = gateway.context_path_for_repo(ctx.repo_alias);
    let endpoint_map = routes::emit_spring_routes(&idx, ctx_path, &mut collector);
    closure::emit_method_closures(&idx, xml_method_tables, &endpoint_map, &mut collector);
    aop_tests::emit_aop_overrides_and_tests(&idx, &mut collector);
    Ok(collector.into_vec())
}
