use super::annot::{
    extract_class_arg, extract_string_arg, has_bool_arg_false, has_json_format_string_shape,
    split_top_level_args,
};
use super::JvmFieldMeta;

const IGNORED_SUPERTYPES: &[&str] = &[
    "Object",
    "Any",
    "Serializable",
    "Comparable",
    "Cloneable",
    "Record",
    "Enum",
    "Annotation",
    "Throwable",
    "Exception",
    "RuntimeException",
    "ServiceImpl",
    "MPJBaseServiceImpl",
    "MpjBaseServiceImpl",
    "BaseMapper",
    "BaseMapperX",
    "MPJBaseMapper",
    "MpjBaseMapper",
    "IService",
    "MPJBaseService",
    "MpjBaseService",
    "Mapper",
    "CrudRepository",
    "JpaRepository",
    "PagingAndSortingRepository",
    "MongoRepository",
    "JsonDeserializer",
    "JsonSerializer",
    "ContextualDeserializer",
    "ContextualSerializer",
];

const MAPPER_SUPERTYPES: &[&str] = &[
    "BaseMapper",
    "BaseMapperX",
    "MPJBaseMapper",
    "MpjBaseMapper",
    "Mapper",
    "CrudRepository",
    "JpaRepository",
    "PagingAndSortingRepository",
    "MongoRepository",
];

const INLINE_SQL_ANNOTATIONS: &[&str] = &[
    "Select",
    "Update",
    "Insert",
    "Delete",
    "SelectProvider",
    "UpdateProvider",
    "InsertProvider",
    "DeleteProvider",
];
const ENTITY_ANNOTATIONS: &[&str] = &["TableName", "Table", "Entity"];
const LOMBOK_ACCESSOR_ANNOTATIONS: &[&str] = &["Data", "Getter", "Value"];
const IGNORED_WIRE_FIELDS: &[&str] = &["serialVersionUID", "log", "logger", "LOG", "INSTANCE"];
const JS_PRECISION_TYPES: &[&str] = &["Long", "long", "BigInteger", "AtomicLong", "ULong"];
const JS_WRAPPER_TYPES: &[&str] = &[
    "List",
    "ArrayList",
    "LinkedList",
    "Set",
    "HashSet",
    "LinkedHashSet",
    "Collection",
    "Iterable",
    "Optional",
    "Page",
    "IPage",
    "Result",
    "ApiResponse",
    "ResponseEntity",
];

pub(crate) struct FieldMetaInput<'a> {
    pub name: &'a str,
    pub field_type: &'a str,
    pub line: usize,
    pub annotations: &'a [String],
    pub is_static: bool,
    pub is_transient: bool,
    pub is_final_const: bool,
    pub class_has_lombok_accessor: bool,
    pub is_kotlin: bool,
}

pub(crate) fn annotation_simple_name(raw: &str) -> String {
    let body = raw.trim().strip_prefix('@').unwrap_or(raw.trim());
    let head = body.split('(').next().unwrap_or(body).trim();
    let no_site = head.rsplit_once(':').map_or(head, |(_, rest)| rest);
    no_site.rsplit('.').next().unwrap_or(no_site).trim().into()
}

pub(crate) fn is_entity_annotation(simple: &str) -> bool {
    ENTITY_ANNOTATIONS.contains(&simple)
}

pub(crate) fn is_lombok_accessor_annotation(simple: &str) -> bool {
    LOMBOK_ACCESSOR_ANNOTATIONS.contains(&simple)
}

pub(crate) fn is_inline_sql_annotation(simple: &str) -> bool {
    INLINE_SQL_ANNOTATIONS.contains(&simple)
}

pub(crate) fn is_mapper_type(
    is_interface: bool,
    simple_name: &str,
    ann_names: &[String],
    supertypes: &[String],
) -> bool {
    ann_names.iter().any(|a| a == "Mapper")
        || supertypes
            .iter()
            .any(|s| MAPPER_SUPERTYPES.contains(&s.as_str()))
        || (is_interface && simple_name.ends_with("Mapper"))
}

pub(crate) fn is_ignored_supertype(simple: &str) -> bool {
    IGNORED_SUPERTYPES.contains(&simple)
}

pub(crate) fn simple_type_name(raw: &str) -> String {
    raw.trim()
        .trim_end_matches('?')
        .rsplit('.')
        .next()
        .unwrap_or("")
        .trim()
        .into()
}

pub(crate) fn parse_super_with_generics(raw: &str) -> (String, Vec<String>) {
    let trimmed = raw.trim();
    let no_ctor = trimmed
        .find('(')
        .filter(|&i| trimmed.find('<').is_none_or(|g| i < g) || trimmed.ends_with(')'))
        .map_or(trimmed, |i| trimmed[..i].trim());
    let (Some(lt), Some(gt)) = (no_ctor.find('<'), no_ctor.rfind('>')) else {
        return (simple_type_name(no_ctor), Vec::new());
    };
    let args = split_top_level_args(&no_ctor[lt + 1..gt])
        .into_iter()
        .filter_map(|a| {
            let s = a
                .trim()
                .trim_start_matches("? extends ")
                .trim_start_matches("? super ")
                .trim_start_matches("out ")
                .trim_start_matches("in ")
                .trim()
                .trim_end_matches('?');
            let simple = simple_type_name(s.split('<').next().unwrap_or(s));
            (!simple.is_empty() && simple != "?").then_some(simple)
        })
        .collect();
    (simple_type_name(&no_ctor[..lt]), args)
}

pub(crate) fn camel_to_snake(name: &str) -> String {
    let chars: Vec<char> = name.chars().collect();
    let mut out = String::with_capacity(name.len() + 4);
    for (i, &c) in chars.iter().enumerate() {
        if c.is_ascii_uppercase() && i > 0 {
            let prev = chars[i - 1];
            let next_lower = chars.get(i + 1).is_some_and(|n| n.is_ascii_lowercase());
            if prev.is_ascii_lowercase()
                || prev.is_ascii_digit()
                || (prev.is_ascii_uppercase() && next_lower)
            {
                out.push('_');
            }
        }
        out.push(c.to_ascii_lowercase());
    }
    out
}

pub(crate) fn is_lombok_is_name(name: &str) -> bool {
    let mut chars = name.chars();
    matches!((chars.next(), chars.next(), chars.next()), (Some('i'), Some('s'), Some(c)) if c.is_ascii_uppercase())
}

pub(crate) fn strip_lombok_is(name: &str) -> String {
    if !is_lombok_is_name(name) {
        return name.into();
    }
    let rest = &name[2..];
    let mut chars = rest.chars();
    chars.next().map_or_else(
        || rest.into(),
        |first| first.to_ascii_lowercase().to_string() + chars.as_str(),
    )
}

pub(crate) fn is_screaming_snake(name: &str) -> bool {
    !name.is_empty()
        && name.chars().any(|c| c.is_ascii_alphabetic())
        && name
            .chars()
            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
}

pub(crate) fn is_js_precision_type(field_type: &str) -> bool {
    let t = field_type.trim().trim_end_matches('?').trim();
    if let Some(elem) = t.strip_suffix("[]") {
        return is_js_precision_type(elem);
    }
    if let (Some(lt), Some(gt)) = (t.find('<'), t.rfind('>')) {
        let base = simple_type_name(&t[..lt]);
        return JS_WRAPPER_TYPES.contains(&base.as_str())
            && split_top_level_args(&t[lt + 1..gt])
                .iter()
                .any(|a| is_js_precision_type(a));
    }
    JS_PRECISION_TYPES.contains(&simple_type_name(t).as_str())
}

pub(crate) fn extract_mp_entity(generic_super_args: &[(String, Vec<String>)]) -> Option<String> {
    for (base, args) in generic_super_args {
        let idx = match base.as_str() {
            "BaseMapper"
            | "BaseMapperX"
            | "MPJBaseMapper"
            | "MpjBaseMapper"
            | "JpaRepository"
            | "CrudRepository"
            | "PagingAndSortingRepository"
            | "MongoRepository"
            | "IService"
            | "MPJBaseService"
            | "MpjBaseService" => 0,
            "ServiceImpl" | "MPJBaseServiceImpl" | "MpjBaseServiceImpl" => 1,
            _ => continue,
        };
        if let Some(ent) = args.get(idx) {
            return Some(ent.clone());
        }
    }
    None
}

pub(crate) fn parse_type_annotations(annotations: &[String]) -> Option<String> {
    for raw in annotations {
        match annotation_simple_name(raw).as_str() {
            "TableName" => {
                if let Some(t) = extract_string_arg(raw, &["value"], true) {
                    return Some(t);
                }
            }
            "Table" => {
                if let Some(t) = extract_string_arg(raw, &["name", "value"], false) {
                    return Some(t);
                }
            }
            _ => {}
        }
    }
    None
}

pub(crate) fn build_field_meta(input: FieldMetaInput<'_>) -> (JvmFieldMeta, bool) {
    let mut persisted = !input.is_static && !input.is_transient && !input.is_final_const;
    let (mut explicit_col, mut wire_override, mut custom_deserializer) = (None, None, None);
    let (mut has_json_format, mut safe_str_fmt, mut safe_str_ser) = (false, false, false);
    let (mut json_ignore, mut field_has_getter) = (false, false);

    for raw in input.annotations {
        match annotation_simple_name(raw).as_str() {
            "TableField" if has_bool_arg_false(raw, "exist") => {
                persisted = false;
                explicit_col = None;
            }
            "TableField" | "TableId" => {
                if let Some(col) = extract_string_arg(raw, &["value"], true) {
                    explicit_col = Some(col);
                }
            }
            "Column" => {
                if let Some(col) = extract_string_arg(raw, &["name", "value"], false) {
                    explicit_col = Some(col);
                }
            }
            "Transient" => {
                persisted = false;
                explicit_col = None;
            }
            "JsonProperty" => {
                if let Some(w) = extract_string_arg(raw, &["value"], true) {
                    wire_override = Some(w);
                }
            }
            "JsonIgnore" => json_ignore = true,
            "Getter" => field_has_getter = true,
            "JsonFormat" => {
                has_json_format = true;
                safe_str_fmt |= has_json_format_string_shape(raw);
            }
            "JsonSerialize" => {
                safe_str_ser |= extract_class_arg(raw, &["using", "contentUsing"]).as_deref()
                    == Some("ToStringSerializer");
            }
            "JsonDeserialize" => {
                custom_deserializer = extract_class_arg(raw, &["using"]).or(custom_deserializer);
            }
            _ => {}
        }
    }

    let db_column = persisted.then(|| explicit_col.unwrap_or_else(|| camel_to_snake(input.name)));
    let has_explicit_json = wire_override.is_some();
    let wire_name = wire_override.unwrap_or_else(|| input.name.to_string());
    let raw_ty = input.field_type.trim();
    let is_bool_drift_type = if input.is_kotlin {
        !raw_ty.ends_with('?') && raw_ty.rsplit('.').next().map(str::trim) == Some("Boolean")
    } else {
        raw_ty == "boolean"
    };
    let lombok_boolean_is_drift =
        (input.is_kotlin || input.class_has_lombok_accessor || field_has_getter)
            && !has_explicit_json
            && !json_ignore
            && is_bool_drift_type
            && is_lombok_is_name(input.name);
    let is_js_precision_risk =
        !safe_str_fmt && !safe_str_ser && is_js_precision_type(input.field_type);
    let skip_wire = input.is_static
        || input.is_final_const
        || json_ignore
        || IGNORED_WIRE_FIELDS.contains(&input.name);
    (
        JvmFieldMeta {
            name: input.name.to_string(),
            wire_name,
            field_type: input.field_type.trim().to_string(),
            persisted,
            db_column,
            line: input.line,
            is_js_precision_risk,
            lombok_boolean_is_drift,
            has_json_format,
            custom_deserializer,
        },
        skip_wire,
    )
}
