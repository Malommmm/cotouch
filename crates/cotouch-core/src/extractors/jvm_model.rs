use std::collections::{BTreeMap, BTreeSet, HashSet};

use tree_sitter::Node;

use crate::extractors::{is_minified, LanguageExtractor, RepoContext};
use crate::schema::{ExtractedUnit, NodeRole};
use crate::Result;

mod annot;
mod emit;
mod java;
mod kotlin;
mod meta;

pub(crate) use annot::{ann_body, split_top_level_args};
pub(crate) use emit::{build_type_meta, emit_unit, is_pure_spring_bean_parts, resolve_type_role};
pub(crate) use meta::{
    annotation_simple_name, build_field_meta, is_entity_annotation, is_ignored_supertype,
    is_inline_sql_annotation, is_lombok_accessor_annotation, is_mapper_type, is_screaming_snake,
    parse_super_with_generics, parse_type_annotations, simple_type_name, FieldMetaInput,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JvmFieldMeta {
    pub name: String,
    pub wire_name: String,
    pub field_type: String,
    pub persisted: bool,
    pub db_column: Option<String>,
    pub line: usize,
    pub is_js_precision_risk: bool,
    pub lombok_boolean_is_drift: bool,
    pub has_json_format: bool,
    pub custom_deserializer: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JvmMethodDecl {
    pub name: String,
    pub start_line: usize,
    pub end_line: usize,
    pub is_abstract: bool,
    pub has_inline_sql_annotation: bool,
    pub annotations: Vec<String>,
    pub return_type: Option<String>,
    pub param_types: Vec<(String, String)>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JvmTypeSummary {
    pub fqcn: String,
    pub simple_name: String,
    pub file: String,
    pub start_line: usize,
    pub end_line: usize,
    pub is_interface: bool,
    pub is_abstract: bool,
    pub is_enum: bool,
    pub is_kotlin: bool,
    pub is_mapper: bool,
    pub annotations: Vec<String>,
    pub supertypes: Vec<String>,
    pub generic_super_args: Vec<(String, Vec<String>)>,
    pub role: NodeRole,
    pub table_name: Option<String>,
    pub fields: BTreeMap<String, JvmFieldMeta>,
    pub methods: Vec<JvmMethodDecl>,
    pub enum_constants: Vec<String>,
    pub skipped_wire_fields: BTreeSet<String>,
    pub jackson_format_conflicts: Vec<(String, String)>,
}

#[derive(Debug, Clone, Default)]
pub(crate) struct TypeInternals {
    pub class_supers: Vec<String>,
    pub iface_supers: Vec<String>,
    pub kotlin_unknown_supers: Vec<String>,
    pub skipped_wire_fields: BTreeSet<String>,
}

#[derive(Debug, Default)]
pub(crate) struct ParsedFileResult {
    pub types: Vec<JvmTypeSummary>,
    pub internals: Vec<TypeInternals>,
    pub contextual_deserializers: HashSet<String>,
    pub parse_failed: bool,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct JvmModelExtractor;

impl JvmModelExtractor {
    pub fn new() -> Self {
        Self
    }

    pub fn supports(&self, rel_path: &str) -> bool {
        let lower = rel_path.to_ascii_lowercase();
        !is_minified(&lower)
            && (lower.ends_with(".java") || lower.ends_with(".kt") || lower.ends_with(".kts"))
    }

    pub fn extract_jvm_models(
        &self,
        ctx: &RepoContext<'_>,
        rel_path: &str,
        src: &str,
    ) -> Result<(ExtractedUnit, Vec<JvmTypeSummary>)> {
        let qfile = ctx.qualify_file(rel_path);
        let lower = rel_path.to_ascii_lowercase();
        let mut parsed = if lower.ends_with(".kt") || lower.ends_with(".kts") {
            kotlin::parse_kotlin_file(&qfile, rel_path, src)
        } else {
            java::parse_java_file(&qfile, rel_path, src)
        };
        for (t, inner) in parsed.types.iter_mut().zip(parsed.internals.iter()) {
            t.skipped_wire_fields = inner.skipped_wire_fields.clone();
            t.jackson_format_conflicts = t
                .fields
                .values()
                .filter(|f| !t.skipped_wire_fields.contains(&f.name) && f.has_json_format)
                .filter_map(|f| {
                    let d = f.custom_deserializer.as_deref()?;
                    (!parsed.contextual_deserializers.contains(d))
                        .then(|| (f.name.clone(), d.to_string()))
                })
                .collect();
        }
        let unit = emit_unit(&qfile, rel_path, src, &parsed);
        Ok((unit, parsed.types))
    }
}

impl LanguageExtractor for JvmModelExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        JvmModelExtractor::supports(self, rel_path)
    }

    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        self.extract_jvm_models(ctx, rel_path, src).map(|(u, _)| u)
    }
}

pub(crate) fn node_text<'a>(node: Node<'_>, src: &'a str) -> &'a str {
    node.utf8_text(src.as_bytes()).unwrap_or("")
}

pub(crate) fn node_lines(node: Node<'_>) -> (usize, usize) {
    let start = node.start_position().row + 1;
    let end = (node.end_position().row + 1).max(start);
    (start, end)
}
