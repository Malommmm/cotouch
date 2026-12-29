use std::collections::{BTreeSet, HashMap};

use tree_sitter::{Node, Parser};

use super::annot::{
    extract_channel_anns, extract_inline_sql_ann, is_deferred_ann, resolve_str_expr,
};
use super::{FieldInfo, InlineSql, ParamInfo, ParsedMethod, ParsedType};
use crate::extractors::jvm_model::{
    annotation_simple_name, node_lines, node_text, parse_super_with_generics, simple_type_name,
};

#[path = "parse_kotlin_body.rs"]
mod body;
use body::walk_body;

pub(super) fn parse_kotlin_spring(qfile: &str, is_test: bool, src: &str) -> Vec<ParsedType> {
    let mut parser = Parser::new();
    let tree = parser
        .set_language(&tree_sitter_kotlin_ng::LANGUAGE.into())
        .ok()
        .and_then(|()| parser.parse(src, None));
    let Some(tree) = tree else {
        return Vec::new();
    };
    let root = tree.root_node();
    let (pkg, imports) = extract_pkg_and_imports(root, src);
    let mut out = Vec::new();
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if matches!(child.kind(), "class_declaration" | "object_declaration") {
            visit_type(child, qfile, is_test, src, &pkg, &imports, &[], &mut out);
        }
    }
    out
}

fn extract_pkg_and_imports(root: Node<'_>, src: &str) -> (String, Vec<String>) {
    let (mut pkg, mut imports) = (String::new(), Vec::new());
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        match child.kind() {
            "package_header" => {
                pkg = node_text(child, src)
                    .trim()
                    .strip_prefix("package")
                    .unwrap_or("")
                    .trim()
                    .trim_end_matches(';')
                    .trim()
                    .to_string();
            }
            "import_list" => {
                let mut ic = child.walk();
                for imp in child.named_children(&mut ic) {
                    if imp.kind() == "import_header" {
                        let s = node_text(imp, src)
                            .trim()
                            .strip_prefix("import")
                            .unwrap_or("")
                            .trim()
                            .trim_end_matches(';')
                            .trim();
                        if !s.is_empty() {
                            imports.push(s.to_string());
                        }
                    }
                }
            }
            _ => {}
        }
    }
    (pkg, imports)
}

fn collect_modifiers(node: Node<'_>, src: &str) -> (Vec<String>, BTreeSet<String>) {
    let (mut anns, mut mods) = (Vec::new(), BTreeSet::new());
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        if child.kind() != "modifiers" {
            continue;
        }
        let mut mc = child.walk();
        for m in child.named_children(&mut mc) {
            if m.kind() == "annotation" {
                anns.push(node_text(m, src).trim().to_string());
            } else {
                let txt = node_text(m, src).trim();
                if !txt.is_empty() {
                    mods.insert(txt.to_string());
                }
            }
        }
    }
    (anns, mods)
}

fn has_kw(node: Node<'_>, src: &str, kw: &str) -> bool {
    let mut cursor = node.walk();
    let found = node
        .children(&mut cursor)
        .any(|c| !c.is_named() && node_text(c, src).trim() == kw);
    found
}

fn first_ident(node: Node<'_>, src: &str) -> String {
    let mut cursor = node.walk();
    let res = node
        .named_children(&mut cursor)
        .find(|c| {
            matches!(
                c.kind(),
                "type_identifier" | "simple_identifier" | "identifier"
            )
        })
        .map_or_else(String::new, |n| node_text(n, src).trim().to_string());
    res
}

#[allow(clippy::too_many_arguments)]
fn visit_type(
    node: Node<'_>,
    qfile: &str,
    is_test: bool,
    src: &str,
    pkg: &str,
    imports: &[String],
    enclosing: &[String],
    out: &mut Vec<ParsedType>,
) {
    let simple_name = node
        .child_by_field_name("name")
        .map(|n| node_text(n, src).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| first_ident(node, src));
    if simple_name.is_empty() {
        return;
    }
    let mut fqcn_parts = Vec::new();
    if !pkg.is_empty() {
        fqcn_parts.push(pkg);
    }
    for e in enclosing {
        fqcn_parts.push(e.as_str());
    }
    fqcn_parts.push(&simple_name);
    let fqcn = fqcn_parts.join(".");
    let (start_line, end_line) = node_lines(node);
    let (annotations, mods) = collect_modifiers(node, src);
    let ann_names: Vec<String> = annotations
        .iter()
        .map(|a| annotation_simple_name(a))
        .collect();
    let is_interface = has_kw(node, src, "interface");
    let is_enum = mods.contains("enum") || has_kw(node, src, "enum");
    let is_annotation = mods.contains("annotation") || has_kw(node, src, "annotation");
    let is_abstract = is_interface || mods.contains("abstract");
    let (mut supertypes, mut iface_supers, mut class_supers, mut generic_super_args) =
        (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    collect_supertypes(
        node,
        src,
        is_interface,
        &mut supertypes,
        &mut iface_supers,
        &mut class_supers,
        &mut generic_super_args,
    );
    let (mut fields, mut ctor_params, mut str_consts, mut enum_arg_strs, mut methods, mut nested) = (
        Vec::new(),
        Vec::new(),
        HashMap::new(),
        HashMap::new(),
        Vec::new(),
        Vec::new(),
    );

    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        match child.kind() {
            "primary_constructor" => extract_ctor_params(child, src, &mut ctor_params),
            "class_body" | "enum_class_body" => {
                let mut bc = child.walk();
                for m in child.named_children(&mut bc) {
                    match m.kind() {
                        "enum_entry" => collect_kotlin_enum_entry(m, src, &mut enum_arg_strs),
                        "property_declaration" => {
                            collect_prop(m, src, &mut fields, &mut str_consts)
                        }
                        "function_declaration" => methods.push(parse_method(m, src, &str_consts)),
                        "class_declaration" | "object_declaration" => nested.push(m),
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }
    out.push(ParsedType {
        fqcn,
        simple_name: simple_name.clone(),
        qfile: qfile.into(),
        is_test,
        start_line,
        end_line,
        is_interface,
        is_abstract,
        is_enum,
        is_annotation,
        annotations,
        ann_names,
        supertypes,
        iface_supers,
        class_supers,
        generic_super_args,
        fields,
        ctor_params,
        methods,
        imports: imports.to_vec(),
        str_consts,
        enum_arg_strs,
    });
    let mut next_enc = enclosing.to_vec();
    next_enc.push(simple_name);
    for nt in nested {
        visit_type(nt, qfile, is_test, src, pkg, imports, &next_enc, out);
    }
}

fn collect_supertypes(
    node: Node<'_>,
    src: &str,
    is_interface: bool,
    supertypes: &mut Vec<String>,
    iface_supers: &mut Vec<String>,
    class_supers: &mut Vec<String>,
    generic_super_args: &mut Vec<(String, Vec<String>)>,
) {
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        match child.kind() {
            "delegation_specifiers" => collect_supertypes(
                child,
                src,
                is_interface,
                supertypes,
                iface_supers,
                class_supers,
                generic_super_args,
            ),
            "delegation_specifier" => {
                let mut dc = child.walk();
                let has_ctor = child
                    .named_children(&mut dc)
                    .any(|c| c.kind() == "constructor_invocation");
                let (base, args) = parse_super_with_generics(node_text(child, src));
                if base.is_empty() {
                    continue;
                }
                supertypes.push(base.clone());
                if is_interface || !has_ctor {
                    iface_supers.push(base.clone());
                } else {
                    class_supers.push(base.clone());
                }
                if !args.is_empty() {
                    generic_super_args.push((base, args));
                }
            }
            _ => {}
        }
    }
}

pub(super) fn extract_name_type(node: Node<'_>, src: &str) -> (String, String) {
    let (mut name, mut ty) = (String::new(), String::new());
    let mut cursor = node.walk();
    for c in node.named_children(&mut cursor) {
        match c.kind() {
            "simple_identifier" | "identifier" if name.is_empty() => {
                name = node_text(c, src).trim().to_string();
            }
            "user_type" | "nullable_type" | "function_type" if ty.is_empty() => {
                ty = node_text(c, src).trim().to_string();
            }
            _ => {}
        }
    }
    (name, ty)
}

fn extract_ctor_params(ctor: Node<'_>, src: &str, out: &mut Vec<FieldInfo>) {
    let mut cursor = ctor.walk();
    for p in ctor.named_children(&mut cursor) {
        if p.kind() == "class_parameters" {
            extract_ctor_params(p, src, out);
        } else if p.kind() == "class_parameter" {
            let (name, field_type) = extract_name_type(p, src);
            if !name.is_empty() {
                out.push(FieldInfo {
                    simple_type: base_simple_type(&field_type),
                    name,
                });
            }
        }
    }
}

fn collect_kotlin_enum_entry(node: Node<'_>, src: &str, out: &mut HashMap<String, Vec<String>>) {
    let (mut name, mut vals, mut c) = (String::new(), Vec::new(), node.walk());
    for ch in node.named_children(&mut c) {
        if matches!(ch.kind(), "simple_identifier" | "identifier") && name.is_empty() {
            name = node_text(ch, src).trim().to_string();
        } else if ch.kind() == "value_arguments" {
            let mut ac = ch.walk();
            for arg in ch.named_children(&mut ac) {
                let raw = node_text(arg, src).trim();
                let rhs = raw.split_once('=').map_or(raw, |(_, v)| v.trim());
                if let Some(s) = crate::extractors::jvm_spring::annot::unquote_jvm_literal(rhs) {
                    vals.push(s);
                }
            }
        }
    }
    if !name.is_empty() && !vals.is_empty() {
        out.insert(name, vals);
    }
}

fn collect_prop(
    node: Node<'_>,
    src: &str,
    fields: &mut Vec<FieldInfo>,
    consts: &mut HashMap<String, String>,
) {
    let mut cursor = node.walk();
    let vd_opt = node
        .named_children(&mut cursor)
        .find(|c| c.kind() == "variable_declaration");
    let Some(vd) = vd_opt else {
        return;
    };
    let (name, field_type) = extract_name_type(vd, src);
    if name.is_empty() {
        return;
    }
    let simple_type = base_simple_type(&field_type);
    if (simple_type == "String" || field_type.is_empty()) && has_kw(node, src, "val") {
        let mut vc = node.walk();
        for ch in node.named_children(&mut vc) {
            if let Some(s) = resolve_str_expr(node_text(ch, src), consts) {
                consts.insert(name.clone(), s);
            }
        }
    }
    fields.push(FieldInfo { name, simple_type });
}

fn parse_method(node: Node<'_>, src: &str, consts: &HashMap<String, String>) -> ParsedMethod {
    let (annotations, _) = collect_modifiers(node, src);
    let ann_names: Vec<String> = annotations
        .iter()
        .map(|a| annotation_simple_name(a))
        .collect();
    let (start_line, end_line) = node_lines(node);
    let mut name = node
        .child_by_field_name("name")
        .map(|n| node_text(n, src).trim().to_string())
        .unwrap_or_default();
    let (mut return_type, mut params, mut body_node, mut seen_params) =
        (None, Vec::new(), None, false);
    let mut cursor = node.walk();
    for c in node.named_children(&mut cursor) {
        match c.kind() {
            "simple_identifier" | "identifier" if name.is_empty() => {
                name = node_text(c, src).trim().to_string();
            }
            "function_value_parameters" => {
                seen_params = true;
                let mut pc = c.walk();
                for p in c.named_children(&mut pc) {
                    if p.kind() == "parameter" {
                        let (pa, _) = collect_modifiers(p, src);
                        let p_ann_names = pa.iter().map(|a| annotation_simple_name(a)).collect();
                        let (pn, pt) = extract_name_type(p, src);
                        params.push(ParamInfo {
                            name: pn,
                            param_type: pt,
                            ann_names: p_ann_names,
                        });
                    }
                }
            }
            "user_type" | "nullable_type" | "function_type"
                if seen_params && return_type.is_none() =>
            {
                return_type = Some(node_text(c, src).trim().to_string());
            }
            "function_body" => body_node = Some(c),
            _ => {}
        }
    }
    let inline_sqls = annotations
        .iter()
        .filter_map(|raw| extract_inline_sql_ann(raw).map(|sql| InlineSql { sql }))
        .collect();
    let mut m = ParsedMethod {
        name,
        start_line,
        end_line,
        annotations: annotations.clone(),
        ann_names: ann_names.clone(),
        return_type,
        params,
        has_body: body_node.is_some(),
        calls: Vec::new(),
        inline_sqls,
        channels: extract_channel_anns(&annotations, start_line),
        enum_refs: BTreeSet::new(),
        switch_vars: BTreeSet::new(),
        local_vars: HashMap::new(),
        returns: Vec::new(),
        referenced_types: BTreeSet::new(),
        has_after_commit: false,
        has_deferred_ann: ann_names.iter().any(|a| is_deferred_ann(a)),
    };
    if let Some(b) = body_node {
        walk_body(b, src, consts, &mut m);
    }
    m
}

pub(super) fn base_simple_type(raw: &str) -> String {
    let trimmed = raw.trim().trim_end_matches('?').trim();
    simple_type_name(trimmed.split('<').next().unwrap_or(trimmed))
}
