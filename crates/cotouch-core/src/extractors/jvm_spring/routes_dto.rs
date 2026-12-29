use std::collections::BTreeSet;

use crate::extractors::jvm_model::{simple_type_name, split_top_level_args};
use crate::extractors::jvm_spring::{ParamInfo, ParsedMethod, TypeIndex};

const RESPONSE_WRAPPERS: &[&str] = &[
    "Result",
    "CommonResult",
    "ResponseEntity",
    "R",
    "ApiResponse",
    "PageResult",
    "Page",
    "IPage",
    "List",
    "ArrayList",
    "Set",
    "HashSet",
    "Collection",
    "Optional",
    "Mono",
    "Flux",
    "CompletableFuture",
    "DeferredResult",
    "Callable",
    "AjaxResult",
    "ServerResponse",
    "HttpEntity",
];

const IGNORED_DTO_TYPES: &[&str] = &[
    "String",
    "Long",
    "long",
    "Integer",
    "Int",
    "int",
    "Short",
    "short",
    "Byte",
    "byte",
    "Boolean",
    "boolean",
    "Double",
    "double",
    "Float",
    "float",
    "Char",
    "char",
    "BigDecimal",
    "BigInteger",
    "Void",
    "void",
    "Unit",
    "Object",
    "Any",
    "Map",
    "HashMap",
    "LinkedHashMap",
    "List",
    "Set",
    "Collection",
    "Date",
    "LocalDate",
    "LocalDateTime",
    "LocalTime",
    "Instant",
    "UUID",
    "byte[]",
    "ObjectNode",
    "JsonNode",
    "JSONObject",
    "HttpServletRequest",
    "HttpServletResponse",
    "HttpSession",
    "Principal",
    "Authentication",
    "Model",
    "BindingResult",
    "MultipartFile",
    "var",
    "?",
];

const UNTYPED_BODY_TYPES: &[&str] = &[
    "Map",
    "HashMap",
    "LinkedHashMap",
    "JsonNode",
    "ObjectNode",
    "JSONObject",
    "Object",
    "Any",
    "String",
];

pub(super) fn resolve_param_dtos(
    m: &ParsedMethod,
    super_methods: &[&ParsedMethod],
) -> (BTreeSet<String>, BTreeSet<String>, bool) {
    let (mut body, mut path, mut untyped) = (BTreeSet::new(), BTreeSet::new(), false);
    for (pi, p) in m.params.iter().enumerate() {
        let mut anns = &p.ann_names;
        if !anns
            .iter()
            .any(|a| matches!(a.as_str(), "RequestBody" | "PathVariable"))
        {
            if let Some(sp) = super_methods.iter().find_map(|sm| sm.params.get(pi)) {
                anns = &sp.ann_names;
            }
        }
        inspect_param(p, anns, &mut body, &mut path, &mut untyped);
    }
    (body, path, untyped)
}

fn inspect_param(
    p: &ParamInfo,
    ann_names: &[String],
    body: &mut BTreeSet<String>,
    path: &mut BTreeSet<String>,
    untyped: &mut bool,
) {
    let is_body = ann_names.iter().any(|a| a == "RequestBody");
    let is_path = ann_names.iter().any(|a| a == "PathVariable");
    if is_body {
        let base = simple_type_name(
            p.param_type
                .trim_end_matches('?')
                .split('<')
                .next()
                .unwrap_or(""),
        );
        if UNTYPED_BODY_TYPES.contains(&base.as_str()) {
            *untyped = true;
        }
        body.extend(unwrap_dto_types(&p.param_type));
    } else if is_path {
        path.extend(unwrap_dto_types(&p.param_type));
    }
}

pub(super) fn resolve_return_dtos(
    m: &ParsedMethod,
    super_methods: &[&ParsedMethod],
) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    if let Some(rt) = &m.return_type {
        out.extend(unwrap_dto_types(rt));
    }
    if out.is_empty() {
        for sm in super_methods {
            if let Some(rt) = &sm.return_type {
                out.extend(unwrap_dto_types(rt));
            }
        }
    }
    if out.is_empty() {
        for ret in &m.returns {
            for cand in [
                ret.constructed_type.as_deref(),
                ret.wrapped_arg_type.as_deref(),
                ret.ident
                    .as_deref()
                    .and_then(|id| m.local_vars.get(id).map(String::as_str)),
                ret.wrapped_arg_ident
                    .as_deref()
                    .and_then(|id| m.local_vars.get(id).map(String::as_str)),
            ]
            .into_iter()
            .flatten()
            {
                out.extend(unwrap_dto_types(cand));
            }
        }
    }
    out
}

pub(super) fn unwrap_dto_types(raw: &str) -> Vec<String> {
    let t = raw.trim().trim_end_matches('?').trim();
    if t.is_empty() || t == "?" {
        return Vec::new();
    }
    if let Some(elem) = t.strip_suffix("[]") {
        return unwrap_dto_types(elem);
    }
    if let (Some(lt), Some(gt)) = (t.find('<'), t.rfind('>')) {
        let base = simple_type_name(&t[..lt]);
        if RESPONSE_WRAPPERS.contains(&base.as_str()) {
            let mut out = Vec::new();
            for arg in split_top_level_args(&t[lt + 1..gt]) {
                out.extend(unwrap_dto_types(&arg));
            }
            return out;
        }
        if matches!(base.as_str(), "Map" | "HashMap" | "LinkedHashMap") {
            return Vec::new();
        }
        return (!IGNORED_DTO_TYPES.contains(&base.as_str()))
            .then_some(base)
            .into_iter()
            .collect();
    }
    let simple = simple_type_name(t);
    if IGNORED_DTO_TYPES.contains(&simple.as_str()) {
        Vec::new()
    } else {
        vec![simple]
    }
}

pub(super) fn target_type_id(idx: &TypeIndex<'_>, simple: &str) -> String {
    if idx.is_known_enum(simple) {
        format!("enum:{simple}")
    } else {
        format!("type:{simple}")
    }
}
