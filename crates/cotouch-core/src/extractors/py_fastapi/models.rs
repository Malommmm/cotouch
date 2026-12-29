use std::collections::{BTreeMap, HashMap, HashSet};

use serde_json::json;
use tree_sitter::Node;

use super::{named_children_vec, node_lines, node_text, unquote_py_string, PyCollector};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

#[derive(Default)]
pub(super) struct PyModelIndex {
    pub(super) enums: HashSet<String>,
    pub(super) enum_aliases: HashMap<String, String>,
    pub(super) table_by_model: HashMap<String, String>,
    pub(super) known_types: HashSet<String>,
}

struct ClassDecl<'a> {
    name: String,
    bases: Vec<String>,
    decorators: Vec<String>,
    body: Node<'a>,
    lines: (usize, usize),
}

const ENUM_BASES: &[&str] = &["Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"];
const DTO_BASES: &[&str] = &["BaseModel", "SQLModel", "TypedDict", "NamedTuple"];
const IGNORED_BASES: &[&str] = &[
    "object",
    "Base",
    "DeclarativeBase",
    "BaseModel",
    "SQLModel",
    "TypedDict",
    "NamedTuple",
    "ABC",
    "Generic",
    "Protocol",
    "Enum",
    "IntEnum",
    "StrEnum",
    "Flag",
    "IntFlag",
    "str",
    "int",
];

pub(super) fn extract_enum_names(root: Node<'_>, src: &str) -> HashSet<String> {
    collect_top_classes(root, src)
        .into_iter()
        .filter(|cls| cls.bases.iter().any(|b| ENUM_BASES.contains(&b.as_str())))
        .map(|cls| cls.name)
        .collect()
}

fn collect_top_classes<'a>(root: Node<'a>, src: &'a str) -> Vec<ClassDecl<'a>> {
    let mut classes = Vec::new();
    let mut c = root.walk();
    for ch in root.named_children(&mut c) {
        match ch.kind() {
            "class_definition" => {
                if let Some(d) = parse_class_decl(ch, Vec::new(), src) {
                    classes.push(d);
                }
            }
            "decorated_definition" => {
                let decs = named_children_vec(ch)
                    .into_iter()
                    .filter(|n| n.kind() == "decorator")
                    .map(|d| node_text(d, src).trim().to_string())
                    .collect();
                if let Some(cls) = ch
                    .child_by_field_name("definition")
                    .filter(|n| n.kind() == "class_definition")
                {
                    if let Some(d) = parse_class_decl(cls, decs, src) {
                        classes.push(d);
                    }
                }
            }
            _ => {}
        }
    }
    classes
}

pub(super) fn extract_models_and_enums(
    root: Node<'_>,
    src: &str,
    qfile: &str,
    col: &mut PyCollector,
) -> PyModelIndex {
    let classes = collect_top_classes(root, src);

    let mut idx = PyModelIndex::default();
    let mut dto_names: HashSet<String> = HashSet::new();
    for cls in &classes {
        if cls.bases.iter().any(|b| ENUM_BASES.contains(&b.as_str())) {
            idx.enums.insert(cls.name.clone());
            emit_enum(cls, src, qfile, col);
        } else if let Some(tbl) = find_tablename(cls.body, src) {
            idx.table_by_model
                .insert(cls.name.clone(), tbl.to_ascii_lowercase());
            idx.known_types.insert(cls.name.clone());
        } else if is_direct_dto(cls) {
            dto_names.insert(cls.name.clone());
            idx.known_types.insert(cls.name.clone());
        }
    }
    // Fixed-point for subclasses of local DTOs.
    loop {
        let mut added = false;
        for cls in &classes {
            if idx.enums.contains(&cls.name)
                || idx.table_by_model.contains_key(&cls.name)
                || dto_names.contains(&cls.name)
                || cls
                    .bases
                    .iter()
                    .any(|b| matches!(b.as_str(), "DeclarativeBase"))
            {
                continue;
            }
            if cls.bases.iter().any(|b| dto_names.contains(b)) {
                dto_names.insert(cls.name.clone());
                idx.known_types.insert(cls.name.clone());
                added = true;
            }
        }
        if !added {
            break;
        }
    }

    for cls in &classes {
        if let Some(tbl) = idx.table_by_model.get(&cls.name).cloned() {
            emit_entity(cls, &tbl, src, qfile, col);
        } else if dto_names.contains(&cls.name) {
            emit_dto(cls, src, qfile, col);
        }
    }
    idx
}

fn parse_class_decl<'a>(
    node: Node<'a>,
    decorators: Vec<String>,
    src: &'a str,
) -> Option<ClassDecl<'a>> {
    let name = node_text(node.child_by_field_name("name")?, src)
        .trim()
        .to_string();
    let body = node.child_by_field_name("body")?;
    let mut bases = Vec::new();
    if let Some(sup) = node.child_by_field_name("superclasses") {
        for arg in named_children_vec(sup) {
            if arg.kind() == "keyword_argument" {
                continue;
            }
            if let Some(b) = simple_base_name(arg, src) {
                bases.push(b);
            }
        }
    }
    Some(ClassDecl {
        name,
        bases,
        decorators,
        body,
        lines: node_lines(node),
    })
}

fn simple_base_name(node: Node<'_>, src: &str) -> Option<String> {
    let target = if node.kind() == "subscript" {
        node.child_by_field_name("value")?
    } else {
        node
    };
    let s = node_text(target, src).trim();
    let simple = s.rsplit('.').next().unwrap_or(s).trim();
    (!simple.is_empty()).then(|| simple.to_string())
}

fn is_direct_dto(cls: &ClassDecl<'_>) -> bool {
    cls.bases.iter().any(|b| DTO_BASES.contains(&b.as_str()))
        || cls.decorators.iter().any(|d| d.contains("dataclass"))
}

fn emit_enum(cls: &ClassDecl<'_>, src: &str, qfile: &str, col: &mut PyCollector) {
    let mut members = Vec::new();
    for stmt in named_children_vec(cls.body) {
        let assign = if stmt.kind() == "expression_statement" {
            named_children_vec(stmt).into_iter().next()
        } else {
            None
        };
        let Some(a) = assign.filter(|n| n.kind() == "assignment") else {
            continue;
        };
        let Some(lhs) = a.child_by_field_name("left") else {
            continue;
        };
        let name = node_text(lhs, src).trim();
        if !name.is_empty() && !name.starts_with('_') {
            members.push(name.to_string());
        }
    }
    col.make_node(
        format!("enum:{}", cls.name),
        qfile,
        NodeKind::EnumType,
        NodeRole::EnumDef,
        cls.name.clone(),
        cls.lines,
        json!({"members": members, "variants": members}),
    );
}

fn find_tablename(body: Node<'_>, src: &str) -> Option<String> {
    for stmt in named_children_vec(body) {
        if stmt.kind() != "expression_statement" {
            continue;
        }
        let Some(a) = named_children_vec(stmt)
            .into_iter()
            .next()
            .filter(|n| n.kind() == "assignment")
        else {
            continue;
        };
        let (Some(lhs), Some(rhs)) = (
            a.child_by_field_name("left"),
            a.child_by_field_name("right"),
        ) else {
            continue;
        };
        if node_text(lhs, src).trim() == "__tablename__" {
            if let Some(s) = unquote_py_string(node_text(rhs, src)) {
                return Some(s);
            }
        }
    }
    None
}

fn emit_entity(cls: &ClassDecl<'_>, tbl: &str, src: &str, qfile: &str, col: &mut PyCollector) {
    let nid = format!("type:{}", cls.name);
    let mut fields = Vec::new();
    let mut field_types: BTreeMap<String, String> = BTreeMap::new();
    let mut persisted_fields = Vec::new();
    let mut db_columns = Vec::new();

    for stmt in named_children_vec(cls.body) {
        if stmt.kind() != "expression_statement" {
            continue;
        }
        let Some(a) = named_children_vec(stmt)
            .into_iter()
            .next()
            .filter(|n| n.kind() == "assignment")
        else {
            continue;
        };
        let Some(lhs) = a.child_by_field_name("left") else {
            continue;
        };
        let fname = node_text(lhs, src).trim();
        if fname.is_empty() || fname.starts_with('_') {
            continue;
        }
        let ty = a
            .child_by_field_name("type")
            .map(|t| node_text(t, src).trim().to_string())
            .unwrap_or_default();
        let rhs = a.child_by_field_name("right");
        let explicit_col = rhs.and_then(|r| extract_column_name_from_call(r, src));
        let is_col = rhs.is_some_and(|r| is_column_call(r, src)) || ty.starts_with("Mapped[");
        if is_col {
            fields.push(fname.to_string());
            if !ty.is_empty() {
                field_types.insert(fname.to_string(), ty);
            }
            persisted_fields.push(fname.to_string());
            db_columns.push(explicit_col.unwrap_or_else(|| fname.to_string()));
        }
    }

    col.push_edge(
        &nid,
        &format!("table:{tbl}"),
        EdgeRelation::ReadsTable,
        qfile,
        cls.lines.0,
        json!({}),
    );
    emit_custom_base_edges(&nid, &cls.bases, qfile, cls.lines.0, col);
    col.make_node(
        nid,
        qfile,
        NodeKind::TypeContract,
        NodeRole::Entity,
        cls.name.clone(),
        cls.lines,
        json!({
            "table_name": tbl,
            "fields": fields,
            "field_types": field_types,
            "persisted_fields": persisted_fields,
            "db_columns": db_columns,
        }),
    );
}

fn emit_dto(cls: &ClassDecl<'_>, src: &str, qfile: &str, col: &mut PyCollector) {
    let nid = format!("type:{}", cls.name);
    let mut fields = Vec::new();
    let mut field_types: BTreeMap<String, String> = BTreeMap::new();
    for stmt in named_children_vec(cls.body) {
        if stmt.kind() != "expression_statement" {
            continue;
        }
        let Some(a) = named_children_vec(stmt)
            .into_iter()
            .next()
            .filter(|n| n.kind() == "assignment")
        else {
            continue;
        };
        let Some(lhs) = a.child_by_field_name("left") else {
            continue;
        };
        let fname = node_text(lhs, src).trim();
        if fname.is_empty() || fname.starts_with('_') || matches!(fname, "model_config" | "Config")
        {
            continue;
        }
        let ty = a
            .child_by_field_name("type")
            .map(|t| node_text(t, src).trim().to_string())
            .unwrap_or_default();
        fields.push(fname.to_string());
        if !ty.is_empty() {
            field_types.insert(fname.to_string(), ty);
        }
    }
    emit_custom_base_edges(&nid, &cls.bases, qfile, cls.lines.0, col);
    col.make_node(
        nid,
        qfile,
        NodeKind::TypeContract,
        NodeRole::Dto,
        cls.name.clone(),
        cls.lines,
        json!({"fields": fields, "field_types": field_types}),
    );
}

fn emit_custom_base_edges(
    nid: &str,
    bases: &[String],
    qfile: &str,
    line: usize,
    col: &mut PyCollector,
) {
    for b in bases {
        if !IGNORED_BASES.contains(&b.as_str()) {
            col.push_edge(
                nid,
                &format!("type:{b}"),
                EdgeRelation::EmbedsStruct,
                qfile,
                line,
                json!({}),
            );
        }
    }
}

fn is_column_call(node: Node<'_>, src: &str) -> bool {
    if node.kind() != "call" {
        return false;
    }
    let Some(f) = node.child_by_field_name("function") else {
        return false;
    };
    let name = node_text(f, src).trim().rsplit('.').next().unwrap_or("");
    matches!(name, "Column" | "mapped_column" | "Field")
}

fn extract_column_name_from_call(node: Node<'_>, src: &str) -> Option<String> {
    if node.kind() != "call" {
        return None;
    }
    let args = node.child_by_field_name("arguments")?;
    for a in named_children_vec(args) {
        if a.kind() == "keyword_argument" {
            let k = a
                .child_by_field_name("name")
                .map(|n| node_text(n, src).trim());
            if k == Some("name") {
                return a
                    .child_by_field_name("value")
                    .and_then(|v| unquote_py_string(node_text(v, src)));
            }
        } else if let Some(col) = unquote_py_string(node_text(a, src)) {
            return Some(col);
        }
    }
    None
}
