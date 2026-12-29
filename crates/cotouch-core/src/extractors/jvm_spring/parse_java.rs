use std::collections::{BTreeSet, HashMap};

use tree_sitter::{Node, Parser};

use super::annot::{
    extract_channel_anns, extract_inline_sql_ann, is_deferred_ann, resolve_str_expr,
};
use super::{FieldInfo, InlineSql, ParamInfo, ParsedMethod, ParsedType};
use crate::extractors::jvm_model::{
    annotation_simple_name, node_lines, node_text, parse_super_with_generics, simple_type_name,
};

#[path = "parse_java_body.rs"]
mod body;
use body::walk_body;

pub(super) fn parse_java_spring(qfile: &str, is_test: bool, src: &str) -> Vec<ParsedType> {
    let mut parser = Parser::new();
    let tree = parser
        .set_language(&tree_sitter_java::LANGUAGE.into())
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
        if is_type_decl(child.kind()) {
            visit_type(child, qfile, is_test, src, &pkg, &imports, &[], &mut out);
        }
    }
    out
}

fn is_type_decl(kind: &str) -> bool {
    matches!(
        kind,
        "class_declaration"
            | "interface_declaration"
            | "enum_declaration"
            | "record_declaration"
            | "annotation_type_declaration"
    )
}

fn extract_pkg_and_imports(root: Node<'_>, src: &str) -> (String, Vec<String>) {
    let (mut pkg, mut imports) = (String::new(), Vec::new());
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if child.kind() == "package_declaration" {
            let mut inner = child.walk();
            let id_opt = child
                .named_children(&mut inner)
                .find(|s| matches!(s.kind(), "scoped_identifier" | "identifier"));
            if let Some(id) = id_opt {
                pkg = node_text(id, src).trim().to_string();
            }
        } else if child.kind() == "import_declaration" {
            let txt = node_text(child, src)
                .trim()
                .trim_start_matches("import")
                .trim()
                .trim_start_matches("static")
                .trim()
                .trim_end_matches(';')
                .trim();
            if !txt.is_empty() {
                imports.push(txt.to_string());
            }
        }
    }
    (pkg, imports)
}

fn collect_modifiers(node: Node<'_>, src: &str) -> (Vec<String>, BTreeSet<String>) {
    let (mut anns, mut mods) = (Vec::new(), BTreeSet::new());
    let mut cursor = node.walk();
    for child in node.children(&mut cursor) {
        if child.kind() != "modifiers" {
            continue;
        }
        let mut mc = child.walk();
        for m in child.children(&mut mc) {
            match m.kind() {
                "annotation" | "marker_annotation" => {
                    anns.push(node_text(m, src).trim().to_string());
                }
                _ => {
                    let kw = node_text(m, src).trim();
                    if !kw.is_empty() {
                        mods.insert(kw.to_string());
                    }
                }
            }
        }
    }
    (anns, mods)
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
    let Some(name_node) = node.child_by_field_name("name") else {
        return;
    };
    let simple_name = node_text(name_node, src).trim().to_string();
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
    let is_interface = node.kind() == "interface_declaration";
    let is_enum = node.kind() == "enum_declaration";
    let is_annotation = node.kind() == "annotation_type_declaration";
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
    if let Some(body_node) = node.child_by_field_name("body") {
        let mut bc = body_node.walk();
        for member in body_node.named_children(&mut bc) {
            match member.kind() {
                "field_declaration" => {
                    collect_field(member, src, is_interface, &mut fields, &mut str_consts)
                }
                "enum_constant" => collect_enum_constant(member, src, &mut enum_arg_strs),
                "constructor_declaration" => {
                    if let Some(ps) = member.child_by_field_name("parameters") {
                        for p in extract_params(ps, src) {
                            ctor_params.push(FieldInfo {
                                simple_type: base_simple_type(&p.param_type),
                                name: p.name,
                            });
                        }
                    }
                }
                "method_declaration" => methods.push(parse_method(member, src, &str_consts)),
                k if is_type_decl(k) => nested.push(member),
                _ => {}
            }
        }
        if !str_consts.is_empty() {
            rescan_methods(body_node, src, &str_consts, &mut methods);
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

fn rescan_methods(
    body_node: Node<'_>,
    src: &str,
    consts: &HashMap<String, String>,
    methods: &mut [ParsedMethod],
) {
    let (mut m_idx, mut bc) = (0usize, body_node.walk());
    for member in body_node.named_children(&mut bc) {
        if member.kind() != "method_declaration" {
            continue;
        }
        if let Some(m) = methods.get_mut(m_idx) {
            if let Some(mb) = member.child_by_field_name("body") {
                m.calls.clear();
                m.inline_sqls.retain(|s| {
                    m.annotations
                        .iter()
                        .any(|a| extract_inline_sql_ann(a).as_deref() == Some(s.sql.as_str()))
                });
                m.enum_refs.clear();
                m.switch_vars.clear();
                m.local_vars.clear();
                m.returns.clear();
                m.referenced_types.clear();
                m.has_after_commit = false;
                walk_body(mb, src, consts, m);
            }
        }
        m_idx += 1;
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
            "superclass" => {
                let mut sc = child.walk();
                for ty in child.named_children(&mut sc) {
                    let (base, args) = parse_super_with_generics(node_text(ty, src));
                    if !base.is_empty() {
                        supertypes.push(base.clone());
                        class_supers.push(base.clone());
                        if !args.is_empty() {
                            generic_super_args.push((base, args));
                        }
                    }
                }
            }
            "super_interfaces" | "extends_interfaces" => {
                let mut tc = child.walk();
                for list in child.named_children(&mut tc) {
                    if list.kind() != "type_list" {
                        continue;
                    }
                    let mut lc = list.walk();
                    for ty in list.named_children(&mut lc) {
                        let (base, args) = parse_super_with_generics(node_text(ty, src));
                        if !base.is_empty() {
                            supertypes.push(base.clone());
                            if is_interface || child.kind() == "super_interfaces" {
                                iface_supers.push(base.clone());
                            } else {
                                class_supers.push(base.clone());
                            }
                            if !args.is_empty() {
                                generic_super_args.push((base, args));
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
}

fn collect_enum_constant(node: Node<'_>, src: &str, out: &mut HashMap<String, Vec<String>>) {
    let Some(nm) = node.child_by_field_name("name") else {
        return;
    };
    let Some(args) = node.child_by_field_name("arguments") else {
        return;
    };
    let (mut vals, mut ac) = (Vec::new(), args.walk());
    for a in args.named_children(&mut ac) {
        if let Some(s) =
            crate::extractors::jvm_spring::annot::unquote_jvm_literal(node_text(a, src))
        {
            vals.push(s);
        }
    }
    if !vals.is_empty() {
        out.insert(node_text(nm, src).trim().to_string(), vals);
    }
}

fn collect_field(
    node: Node<'_>,
    src: &str,
    is_interface: bool,
    fields: &mut Vec<FieldInfo>,
    str_consts: &mut HashMap<String, String>,
) {
    let (_, f_mods) = collect_modifiers(node, src);
    let Some(ty_node) = node.child_by_field_name("type") else {
        return;
    };
    let field_type = node_text(ty_node, src).trim().to_string();
    let simple_type = base_simple_type(&field_type);
    let is_final = is_interface || f_mods.contains("final");
    let mut dc = node.walk();
    for decl in node.named_children(&mut dc) {
        if decl.kind() != "variable_declarator" {
            continue;
        }
        let Some(nm) = decl.child_by_field_name("name") else {
            continue;
        };
        let name = node_text(nm, src).trim().to_string();
        if simple_type == "String" && is_final {
            if let Some(val_n) = decl.child_by_field_name("value") {
                if let Some(v) = resolve_str_expr(node_text(val_n, src), str_consts) {
                    str_consts.insert(name.clone(), v);
                }
            }
        }
        fields.push(FieldInfo {
            name,
            simple_type: simple_type.clone(),
        });
    }
}

fn extract_params(params: Node<'_>, src: &str) -> Vec<ParamInfo> {
    let mut out = Vec::new();
    let mut pc = params.walk();
    for p in params.named_children(&mut pc) {
        if !matches!(p.kind(), "formal_parameter" | "spread_parameter") {
            continue;
        }
        let (annotations, _) = collect_modifiers(p, src);
        let ann_names = annotations
            .iter()
            .map(|a| annotation_simple_name(a))
            .collect();
        let param_type = p
            .child_by_field_name("type")
            .map(|n| node_text(n, src).trim().to_string())
            .unwrap_or_default();
        let name = p
            .child_by_field_name("name")
            .map(|n| node_text(n, src).trim().to_string())
            .unwrap_or_default();
        out.push(ParamInfo {
            name,
            param_type,
            ann_names,
        });
    }
    out
}

fn parse_method(node: Node<'_>, src: &str, str_consts: &HashMap<String, String>) -> ParsedMethod {
    let (annotations, _) = collect_modifiers(node, src);
    let ann_names: Vec<String> = annotations
        .iter()
        .map(|a| annotation_simple_name(a))
        .collect();
    let (start_line, end_line) = node_lines(node);
    let name = node
        .child_by_field_name("name")
        .map_or_else(String::new, |n| node_text(n, src).trim().to_string());
    let return_type = node
        .child_by_field_name("type")
        .map(|n| node_text(n, src).trim().to_string())
        .filter(|s| !s.is_empty());
    let params = node
        .child_by_field_name("parameters")
        .map(|p| extract_params(p, src))
        .unwrap_or_default();
    let inline_sqls = annotations
        .iter()
        .filter_map(|raw| extract_inline_sql_ann(raw).map(|sql| InlineSql { sql }))
        .collect();
    let has_deferred_ann = ann_names.iter().any(|a| is_deferred_ann(a));
    let channels = extract_channel_anns(&annotations, start_line);
    let body_node = node.child_by_field_name("body");
    let mut m = ParsedMethod {
        name,
        start_line,
        end_line,
        annotations,
        ann_names,
        return_type,
        params,
        has_body: body_node.is_some(),
        calls: Vec::new(),
        inline_sqls,
        channels,
        enum_refs: BTreeSet::new(),
        switch_vars: BTreeSet::new(),
        local_vars: HashMap::new(),
        returns: Vec::new(),
        referenced_types: BTreeSet::new(),
        has_after_commit: false,
        has_deferred_ann,
    };
    if let Some(b) = body_node {
        walk_body(b, src, str_consts, &mut m);
    }
    m
}

pub(super) fn base_simple_type(raw: &str) -> String {
    simple_type_name(raw.trim().split('<').next().unwrap_or(raw).trim())
}
