use std::collections::{BTreeMap, BTreeSet};

use serde_json::json;
use syn::{Attribute, Expr, Fields, FnArg, ItemEnum, ItemFn, ItemStruct, ReturnType};

use super::types::{
    collect_custom_type_names, collect_return_dto_names, compact_type_str, dto_node_id,
    fn_span_range, is_tauri_injected_type, is_top_level_option, pat_ident_name, push_edge,
    rename_field_case, rename_variant_case, span_range, type_has_js_precision_risk,
};
use super::{make_syn_node, FileScope};
use crate::schema::{Confidence, EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow};

pub(super) const TAURI_INJECTED: &[&str] = &[
    "State",
    "AppHandle",
    "Window",
    "WebviewWindow",
    "Webview",
    "Channel",
    "HeaderMap",
];
const DTO_DERIVES: &[&str] = &[
    "Serialize",
    "Deserialize",
    "FromRow",
    "ToSchema",
    "JsonSchema",
    "TS",
    "Type",
];

pub(super) fn find_tauri_cmd_attr(attrs: &[Attribute], tauri_in_scope: bool) -> Option<String> {
    for attr in attrs {
        let segs: Vec<String> = attr
            .path()
            .segments
            .iter()
            .map(|s| s.ident.to_string())
            .collect();
        if (segs.len() >= 2 && segs[segs.len() - 2] == "tauri" && segs.last().unwrap() == "command")
            || (tauri_in_scope && segs.len() == 1 && segs[0] == "command")
        {
            let mut rename_all = "camelCase".to_string();
            if let syn::Meta::List(ml) = &attr.meta {
                let toks: Vec<proc_macro2::TokenTree> = ml.tokens.clone().into_iter().collect();
                for w in toks.windows(3) {
                    if let (
                        proc_macro2::TokenTree::Ident(id),
                        proc_macro2::TokenTree::Punct(p),
                        proc_macro2::TokenTree::Literal(l),
                    ) = (&w[0], &w[1], &w[2])
                    {
                        if id == "rename_all" && p.as_char() == '=' {
                            if let Ok(s) = syn::parse_str::<syn::LitStr>(&l.to_string()) {
                                rename_all = s.value();
                            }
                        }
                    }
                }
            }
            return Some(rename_all);
        }
    }
    None
}
pub(super) fn extract_tauri_cmd(
    f: &ItemFn,
    rename_rule: &str,
    qfile: &str,
    sc: &FileScope,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let (fn_name, lines) = (f.sig.ident.to_string(), fn_span_range(f));
    let (nid, mut expected_args, mut required_args, mut risks) = (
        format!("tauri_cmd:{fn_name}"),
        BTreeSet::new(),
        BTreeSet::new(),
        BTreeSet::new(),
    );
    for arg in &f.sig.inputs {
        let FnArg::Typed(pt) = arg else { continue };
        if is_tauri_injected_type(&pt.ty) {
            continue;
        }
        if let Some(raw_ident) = pat_ident_name(&pt.pat) {
            let wire = rename_field_case(&raw_ident, rename_rule);
            if type_has_js_precision_risk(&pt.ty) {
                risks.insert(wire.clone());
            }
            if !is_top_level_option(&pt.ty) {
                required_args.insert(wire.clone());
            }
            expected_args.insert(wire);
        }
        for dto in collect_custom_type_names(&pt.ty) {
            push_edge(
                edges,
                &nid,
                &dto_node_id(&dto, &sc.known_enums),
                EdgeRelation::AcceptsType,
                qfile,
                lines.0,
                json!({}),
            );
        }
    }
    if let ReturnType::Type(_, ret_ty) = &f.sig.output {
        for dto in collect_return_dto_names(ret_ty) {
            push_edge(
                edges,
                &nid,
                &dto_node_id(&dto, &sc.known_enums),
                EdgeRelation::ReturnsType,
                qfile,
                lines.0,
                json!({}),
            );
        }
    }
    let risk_vec: Vec<String> = risks.into_iter().collect();
    let mut meta = json!({"expected_args": expected_args.into_iter().collect::<Vec<_>>(), "required_args": required_args.into_iter().collect::<Vec<_>>(), "rename_all": rename_rule, "js_precision_risks": risk_vec});
    if !meta["js_precision_risks"].as_array().unwrap().is_empty() {
        meta["precision_code"] = json!("JS_PRECISION_LOSS_RISK");
    }
    nodes.insert(
        nid.clone(),
        make_syn_node(
            nid,
            qfile,
            NodeKind::TauriCmd,
            NodeRole::Controller,
            fn_name,
            lines,
            Confidence::Exact,
            meta,
        ),
    );
}
pub(super) fn should_extract_dto(attrs: &[Attribute]) -> bool {
    attrs.iter().any(|a| {
        if a.path()
            .segments
            .last()
            .is_some_and(|s| matches!(s.ident.to_string().as_str(), "serde" | "serde_as"))
        {
            return true;
        }
        let mut hit = false;
        if a.path().is_ident("derive") {
            let _ = a.parse_nested_meta(|m| {
                if m.path
                    .segments
                    .last()
                    .is_some_and(|s| DTO_DERIVES.contains(&s.ident.to_string().as_str()))
                {
                    hit = true;
                }
                Ok(())
            });
        }
        hit
    })
}
pub(super) fn extract_struct_dto(
    s: &ItemStruct,
    qfile: &str,
    sc: &FileScope,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let (name, lines, container_rule) = (
        s.ident.to_string(),
        span_range(s),
        parse_serde_container_rename(&s.attrs),
    );
    let (nid, mut fields, mut field_types, mut risks, mut untyped_flatten) = (
        format!("type:{name}"),
        BTreeSet::new(),
        BTreeMap::new(),
        BTreeSet::new(),
        false,
    );
    if let Fields::Named(named) = &s.fields {
        for field in &named.named {
            let Some(id) = &field.ident else { continue };
            let (raw, fa) = (
                id.to_string().trim_start_matches("r#").to_string(),
                parse_serde_field_attrs(&field.attrs),
            );
            if fa.skip {
                continue;
            }
            let wire = fa.rename.unwrap_or_else(|| {
                container_rule
                    .as_deref()
                    .map_or(raw.clone(), |r| rename_field_case(&raw, r))
            });
            if !fa.custom_serializer && type_has_js_precision_risk(&field.ty) {
                risks.insert(wire.clone());
            }
            if fa.flatten {
                let inners = collect_custom_type_names(&field.ty);
                if inners.is_empty() {
                    untyped_flatten = true;
                }
                for inner in inners {
                    push_edge(
                        edges,
                        &nid,
                        &dto_node_id(&inner, &sc.known_enums),
                        EdgeRelation::EmbedsStruct,
                        qfile,
                        lines.0,
                        json!({}),
                    );
                }
                continue;
            }
            field_types.insert(wire.clone(), compact_type_str(&field.ty));
            fields.insert(wire);
        }
    }
    let mut meta = json!({"fields": fields.into_iter().collect::<Vec<_>>(), "field_types": field_types, "js_precision_risks": risks.into_iter().collect::<Vec<_>>()});
    if untyped_flatten {
        meta["untyped_flatten"] = json!(true);
    }
    if !meta["js_precision_risks"].as_array().unwrap().is_empty() {
        meta["precision_code"] = json!("JS_PRECISION_LOSS_RISK");
    }
    nodes.insert(
        nid.clone(),
        make_syn_node(
            nid,
            qfile,
            NodeKind::TypeContract,
            NodeRole::Dto,
            name,
            lines,
            Confidence::Exact,
            meta,
        ),
    );
}
pub(super) fn extract_enum_dto(e: &ItemEnum, qfile: &str, nodes: &mut BTreeMap<String, NodeRow>) {
    let (name, lines, container_rule) = (
        e.ident.to_string(),
        span_range(e),
        parse_serde_container_rename(&e.attrs),
    );
    let (nid, mut variants, mut risks) = (format!("enum:{name}"), BTreeSet::new(), BTreeSet::new());
    for v in &e.variants {
        let fa = parse_serde_field_attrs(&v.attrs);
        if fa.skip {
            continue;
        }
        let raw = v.ident.to_string();
        let wire = fa.rename.unwrap_or_else(|| {
            container_rule
                .as_deref()
                .map_or(raw.clone(), |r| rename_variant_case(&raw, r))
        });
        let has_risk = match &v.fields {
            Fields::Named(n) => n.named.iter().any(|f| {
                !parse_serde_field_attrs(&f.attrs).custom_serializer
                    && type_has_js_precision_risk(&f.ty)
            }),
            Fields::Unnamed(u) => u.unnamed.iter().any(|f| type_has_js_precision_risk(&f.ty)),
            Fields::Unit => false,
        };
        if has_risk {
            risks.insert(wire.clone());
        }
        variants.insert(wire);
    }
    let vlist: Vec<String> = variants.into_iter().collect();
    nodes.insert(nid.clone(), make_syn_node(nid, qfile, NodeKind::EnumType, NodeRole::EnumDef, name, lines, Confidence::Exact, json!({"variants": vlist, "members": vlist, "js_precision_risks": risks.into_iter().collect::<Vec<_>>()})));
}
#[derive(Default)]
struct SerdeFieldAttr {
    rename: Option<String>,
    skip: bool,
    custom_serializer: bool,
    flatten: bool,
}
fn parse_serde_container_rename(attrs: &[Attribute]) -> Option<String> {
    let mut out = None;
    for attr in attrs.iter().filter(|a| a.path().is_ident("serde")) {
        let _ = attr.parse_nested_meta(|meta| {
            if meta.path.is_ident("rename_all") {
                if let Ok(lit) = meta.value().and_then(|v| v.parse::<syn::LitStr>()) {
                    out = Some(lit.value());
                }
            } else if meta.input.peek(syn::Token![=]) {
                let _ = meta.value().and_then(|v| v.parse::<Expr>());
            }
            Ok(())
        });
    }
    out
}
fn parse_serde_field_attrs(attrs: &[Attribute]) -> SerdeFieldAttr {
    let mut res = SerdeFieldAttr::default();
    for attr in attrs {
        if attr.path().is_ident("serde_as") {
            res.custom_serializer = true;
        }
        if !attr.path().is_ident("serde") {
            continue;
        }
        let _ = attr.parse_nested_meta(|meta| {
            if meta.path.is_ident("skip") {
                res.skip = true;
            } else if meta.path.is_ident("flatten") {
                res.flatten = true;
            } else if meta.path.is_ident("serialize_with") || meta.path.is_ident("with") {
                res.custom_serializer = true;
                if meta.input.peek(syn::Token![=]) {
                    let _ = meta.value().and_then(|v| v.parse::<Expr>());
                }
            } else if meta.path.is_ident("rename") {
                if meta.input.peek(syn::Token![=]) {
                    if let Ok(lit) = meta.value().and_then(|v| v.parse::<syn::LitStr>()) {
                        res.rename = Some(lit.value());
                    }
                } else {
                    let _ = meta.parse_nested_meta(|sub| {
                        if let Ok(lit) = sub.value().and_then(|v| v.parse::<syn::LitStr>()) {
                            if res.rename.is_none() || sub.path.is_ident("serialize") {
                                res.rename = Some(lit.value());
                            }
                        }
                        Ok(())
                    });
                }
            } else if meta.input.peek(syn::Token![=]) {
                let _ = meta.value().and_then(|v| v.parse::<Expr>());
            }
            Ok(())
        });
    }
    res
}
pub(super) fn is_test_fn(f: &ItemFn) -> bool {
    f.attrs.iter().any(|a| {
        a.path()
            .segments
            .last()
            .is_some_and(|s| matches!(s.ident.to_string().as_str(), "test" | "rstest"))
    })
}
