use std::collections::{BTreeMap, HashSet};

use serde_json::Value;
use syn::{spanned::Spanned, GenericArgument, ItemFn, Pat, PathArguments, Type};

use super::dto_tauri::TAURI_INJECTED;
use crate::schema::{Confidence, EdgeRelation, EdgeRow, NodeRole};

const SCALAR_STD_TYPES: &[&str] = &[
    "String",
    "str",
    "bool",
    "char",
    "i8",
    "i16",
    "i32",
    "i64",
    "i128",
    "isize",
    "u8",
    "u16",
    "u32",
    "u64",
    "u128",
    "usize",
    "f32",
    "f64",
    "Value",
    "Bytes",
    "PathBuf",
    "Path",
    "OsString",
    "OsStr",
    "StatusCode",
    "HeaderMap",
    "HttpResponse",
    "Response",
    "Infallible",
    "Error",
    "HashMap",
    "BTreeMap",
    "HashSet",
    "BTreeSet",
    "IndexMap",
    "Map",
];

pub(crate) fn dto_node_id(name: &str, known_enums: &HashSet<String>) -> String {
    if known_enums.contains(name) {
        format!("enum:{name}")
    } else {
        format!("type:{name}")
    }
}
pub(crate) fn push_edge(
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
    src: &str,
    dst: &str,
    rel: EdgeRelation,
    qfile: &str,
    line: usize,
    meta: Value,
) {
    edges.insert(
        (src.into(), dst.into(), rel),
        EdgeRow {
            src_id: src.into(),
            dst_id: dst.into(),
            relation: rel,
            confidence: Confidence::Exact,
            evidence: format!("{qfile}:{line}"),
            meta_json: meta.to_string(),
        },
    );
}
pub(crate) fn collect_custom_type_names(ty: &Type) -> Vec<String> {
    let mut out = Vec::new();
    walk_custom_types(ty, false, &mut out);
    out
}
pub(crate) fn collect_return_dto_names(ty: &Type) -> Vec<String> {
    let mut out = Vec::new();
    walk_custom_types(ty, true, &mut out);
    out
}
fn walk_custom_types(ty: &Type, is_ret: bool, out: &mut Vec<String>) {
    match ty {
        Type::Reference(r) => walk_custom_types(&r.elem, is_ret, out),
        Type::Paren(p) => walk_custom_types(&p.elem, is_ret, out),
        Type::Group(g) => walk_custom_types(&g.elem, is_ret, out),
        Type::Slice(s) => walk_custom_types(&s.elem, is_ret, out),
        Type::Array(a) => walk_custom_types(&a.elem, is_ret, out),
        Type::Tuple(t) => {
            for el in &t.elems {
                walk_custom_types(el, is_ret, out);
            }
        }
        Type::Path(tp) => {
            if let Some(seg) = tp.path.segments.last() {
                let id = seg.ident.to_string();
                if is_ret && id == "Result" {
                    if let PathArguments::AngleBracketed(ab) = &seg.arguments {
                        if let Some(GenericArgument::Type(ok_ty)) = ab.args.first() {
                            walk_custom_types(ok_ty, is_ret, out);
                        }
                    }
                } else if matches!(
                    id.as_str(),
                    "Option"
                        | "Vec"
                        | "Box"
                        | "Arc"
                        | "Rc"
                        | "Cow"
                        | "Json"
                        | "Query"
                        | "Form"
                        | "Path"
                ) {
                    if let PathArguments::AngleBracketed(ab) = &seg.arguments {
                        for ga in &ab.args {
                            if let GenericArgument::Type(inner) = ga {
                                walk_custom_types(inner, is_ret, out);
                            }
                        }
                    }
                } else if !SCALAR_STD_TYPES.contains(&id.as_str())
                    && id.chars().next().is_some_and(|c| c.is_ascii_uppercase())
                {
                    out.push(id);
                }
            }
        }
        _ => {}
    }
}
pub(super) fn is_top_level_option(ty: &Type) -> bool {
    match ty {
        Type::Paren(p) => is_top_level_option(&p.elem),
        Type::Group(g) => is_top_level_option(&g.elem),
        Type::Path(tp) => tp.path.segments.last().is_some_and(|s| s.ident == "Option"),
        _ => false,
    }
}
pub(super) fn is_tauri_injected_type(ty: &Type) -> bool {
    match ty {
        Type::Reference(r) => is_tauri_injected_type(&r.elem),
        Type::Paren(p) => is_tauri_injected_type(&p.elem),
        Type::Group(g) => is_tauri_injected_type(&g.elem),
        Type::Path(tp) => {
            let segs: Vec<String> = tp
                .path
                .segments
                .iter()
                .map(|s| s.ident.to_string())
                .collect();
            segs.last().is_some_and(|last| {
                TAURI_INJECTED.contains(&last.as_str())
                    || (last == "Request" && segs.iter().any(|s| s == "tauri" || s == "ipc"))
            })
        }
        _ => false,
    }
}
pub(crate) fn type_has_js_precision_risk(ty: &Type) -> bool {
    match ty {
        Type::Reference(r) => type_has_js_precision_risk(&r.elem), Type::Slice(s) => type_has_js_precision_risk(&s.elem), Type::Array(a) => type_has_js_precision_risk(&a.elem),
        Type::Paren(p) => type_has_js_precision_risk(&p.elem), Type::Group(g) => type_has_js_precision_risk(&g.elem), Type::Tuple(t) => t.elems.iter().any(type_has_js_precision_risk),
        Type::Path(tp) => tp.path.segments.last().is_some_and(|seg| {
            let id = seg.ident.to_string();
            matches!(id.as_str(), "i64" | "u64" | "i128" | "u128" | "isize" | "usize" | "NonZeroI64" | "NonZeroU64")
                || (matches!(id.as_str(), "Option" | "Vec" | "Box" | "Arc" | "Rc" | "Cow" | "BTreeSet" | "HashSet")
                    && matches!(&seg.arguments, PathArguments::AngleBracketed(ab) if ab.args.iter().any(|ga| matches!(ga, GenericArgument::Type(t) if type_has_js_precision_risk(t)))))
        }), _ => false,
    }
}
pub(super) fn pat_ident_name(pat: &Pat) -> Option<String> {
    match pat {
        Pat::Ident(pi) => Some(pi.ident.to_string().trim_start_matches("r#").to_string()),
        Pat::Reference(pr) => pat_ident_name(&pr.pat),
        _ => None,
    }
}
fn cap_first(s: &str) -> String {
    let mut c = s.chars();
    c.next().map_or_else(String::new, |f| {
        f.to_ascii_uppercase().to_string() + c.as_str()
    })
}
pub(super) fn rename_field_case(snake: &str, rule: &str) -> String {
    let parts: Vec<&str> = snake.split('_').filter(|p| !p.is_empty()).collect();
    match rule {
        "camelCase" => parts
            .iter()
            .enumerate()
            .map(|(i, p)| if i == 0 { p.to_string() } else { cap_first(p) })
            .collect(),
        "PascalCase" => parts.iter().map(|p| cap_first(p)).collect(),
        "SCREAMING_SNAKE_CASE" | "UPPERCASE" => snake.to_ascii_uppercase(),
        "kebab-case" => snake.replace('_', "-"),
        "SCREAMING-KEBAB-CASE" => snake.to_ascii_uppercase().replace('_', "-"),
        "lowercase" => snake.to_ascii_lowercase(),
        _ => snake.to_string(),
    }
}
pub(super) fn rename_variant_case(pascal: &str, rule: &str) -> String {
    let mut snake = String::new();
    for (i, ch) in pascal.chars().enumerate() {
        if ch.is_ascii_uppercase() && i > 0 {
            snake.push('_');
        }
        snake.push(ch.to_ascii_lowercase());
    }
    match rule {
        "PascalCase" => pascal.to_string(),
        "snake_case" => snake,
        _ => rename_field_case(&snake, rule),
    }
}
pub(super) fn compact_type_str(ty: &Type) -> String {
    match ty {
        Type::Reference(r) => format!("&{}", compact_type_str(&r.elem)),
        Type::Path(tp) => tp
            .path
            .segments
            .last()
            .map(|s| match &s.arguments {
                PathArguments::AngleBracketed(ab) => format!(
                    "{}<{}>",
                    s.ident,
                    ab.args
                        .iter()
                        .filter_map(|g| match g {
                            GenericArgument::Type(t) => Some(compact_type_str(t)),
                            _ => None,
                        })
                        .collect::<Vec<_>>()
                        .join(",")
                ),
                _ => s.ident.to_string(),
            })
            .unwrap_or_default(),
        _ => "_".into(),
    }
}
pub(crate) fn path_str(p: &syn::Path) -> String {
    p.segments
        .iter()
        .map(|s| s.ident.to_string())
        .collect::<Vec<_>>()
        .join("::")
}
pub(crate) fn span_range<T: Spanned>(node: &T) -> (usize, usize) {
    let sp = node.span();
    let s = sp.start().line.max(1);
    (s, sp.end().line.max(s))
}
pub(crate) fn fn_span_range(f: &ItemFn) -> (usize, usize) {
    let s = f
        .attrs
        .first()
        .map_or_else(|| f.span().start().line, |a| a.span().start().line)
        .max(1);
    (s, f.span().end().line.max(s))
}
pub(super) fn classify_rs_role(rel: &str) -> NodeRole {
    let l = format!("/{}", rel.replace('\\', "/").to_ascii_lowercase());
    if l.contains("/tests/") || l.ends_with("_test.rs") {
        NodeRole::TestSuite
    } else if ["/routes/", "/handlers/", "/controllers/", "/commands/"]
        .iter()
        .any(|p| l.contains(p))
    {
        NodeRole::Controller
    } else if ["/repo/", "/repos/", "/repository/", "/db/", "/dao/"]
        .iter()
        .any(|p| l.contains(p))
    {
        NodeRole::Repository
    } else if ["/dto", "/models/", "/types/", "/schema"]
        .iter()
        .any(|p| l.contains(p))
    {
        NodeRole::Dto
    } else {
        NodeRole::Service
    }
}
