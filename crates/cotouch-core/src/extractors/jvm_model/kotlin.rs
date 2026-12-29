use std::collections::{BTreeMap, BTreeSet};

use tree_sitter::{Node, Parser};

use super::{
    annotation_simple_name, build_field_meta, is_entity_annotation, is_inline_sql_annotation,
    is_lombok_accessor_annotation, is_mapper_type, is_screaming_snake, node_lines, node_text,
    parse_super_with_generics, parse_type_annotations, resolve_type_role, FieldMetaInput,
    JvmMethodDecl, JvmTypeSummary, ParsedFileResult, TypeInternals,
};

pub(super) fn parse_kotlin_file(qfile: &str, rel_path: &str, src: &str) -> ParsedFileResult {
    let mut parser = Parser::new();
    let tree = parser
        .set_language(&tree_sitter_kotlin_ng::LANGUAGE.into())
        .ok()
        .and_then(|()| parser.parse(src, None));
    let Some(tree) = tree else {
        return ParsedFileResult {
            parse_failed: true,
            ..Default::default()
        };
    };
    let (root, mut out) = (tree.root_node(), ParsedFileResult::default());
    let pkg = extract_kotlin_package(root, src);
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if matches!(child.kind(), "class_declaration" | "object_declaration") {
            visit_kotlin_type(child, qfile, rel_path, src, &pkg, &[], &mut out);
        }
    }
    out
}

fn extract_kotlin_package(root: Node<'_>, src: &str) -> String {
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if child.kind() == "package_header" {
            let txt = node_text(child, src).trim();
            return txt
                .strip_prefix("package")
                .unwrap_or(txt)
                .trim()
                .trim_end_matches(';')
                .trim()
                .to_string();
        }
    }
    String::new()
}

fn collect_kotlin_modifiers(node: Node<'_>, src: &str) -> (Vec<String>, BTreeSet<String>) {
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

fn find_first_ident(node: Node<'_>, src: &str) -> String {
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        if matches!(
            child.kind(),
            "type_identifier" | "simple_identifier" | "identifier"
        ) {
            return node_text(child, src).trim().to_string();
        }
    }
    String::new()
}

fn has_keyword(node: Node<'_>, src: &str, kw: &str) -> bool {
    let mut cursor = node.walk();
    for child in node.children(&mut cursor) {
        if !child.is_named() && node_text(child, src).trim() == kw {
            return true;
        }
    }
    false
}

fn visit_kotlin_type(
    node: Node<'_>,
    qfile: &str,
    rel_path: &str,
    src: &str,
    pkg: &str,
    enclosing: &[String],
    out: &mut ParsedFileResult,
) {
    let simple_name = node
        .child_by_field_name("name")
        .map(|n| node_text(n, src).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| find_first_ident(node, src));
    if simple_name.is_empty() {
        return;
    }
    let mut fqcn_parts: Vec<&str> = Vec::new();
    if !pkg.is_empty() {
        fqcn_parts.push(pkg);
    }
    for enc in enclosing {
        fqcn_parts.push(enc.as_str());
    }
    fqcn_parts.push(&simple_name);
    let fqcn = fqcn_parts.join(".");
    let (start_line, end_line) = node_lines(node);
    let (annotations, mods) = collect_kotlin_modifiers(node, src);
    let ann_names: Vec<String> = annotations
        .iter()
        .map(|a| annotation_simple_name(a))
        .collect();
    let is_interface = has_keyword(node, src, "interface");
    let is_enum = mods.contains("enum") || has_keyword(node, src, "enum");
    let is_abstract = is_interface || mods.contains("abstract");
    let has_lombok = ann_names.iter().any(|a| is_lombok_accessor_annotation(a));
    let has_entity_ann = ann_names.iter().any(|a| is_entity_annotation(a));
    let table_name = parse_type_annotations(&annotations);

    let (mut supertypes, mut generic_super_args) = (Vec::new(), Vec::new());
    let mut inner = TypeInternals::default();
    collect_kotlin_supertypes(
        node,
        src,
        is_interface,
        &mut supertypes,
        &mut generic_super_args,
        &mut inner,
    );
    if supertypes.iter().any(|s| s == "ContextualDeserializer") {
        out.contextual_deserializers.insert(simple_name.clone());
    }
    let is_mapper = is_mapper_type(is_interface, &simple_name, &ann_names, &supertypes);
    let role = resolve_type_role(
        is_enum,
        is_interface,
        is_mapper,
        has_entity_ann,
        &ann_names,
        &supertypes,
    );

    let mut fields = BTreeMap::new();
    let mut methods = Vec::new();
    let mut enum_constants = Vec::new();
    let mut nested_types = Vec::new();

    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        match child.kind() {
            "primary_constructor" => {
                extract_primary_ctor_fields(
                    child,
                    src,
                    has_lombok,
                    &mut fields,
                    &mut inner.skipped_wire_fields,
                );
            }
            "class_body" | "enum_class_body" => {
                visit_kotlin_body(
                    child,
                    src,
                    is_interface,
                    has_lombok,
                    &mut fields,
                    &mut methods,
                    &mut enum_constants,
                    &mut nested_types,
                    &mut inner.skipped_wire_fields,
                );
            }
            _ => {}
        }
    }

    out.types.push(JvmTypeSummary {
        fqcn,
        simple_name: simple_name.clone(),
        file: qfile.into(),
        start_line,
        end_line,
        is_interface,
        is_abstract,
        is_enum,
        is_kotlin: true,
        is_mapper,
        annotations,
        supertypes,
        generic_super_args,
        role,
        table_name,
        fields,
        methods,
        enum_constants,
        skipped_wire_fields: BTreeSet::new(),
        jackson_format_conflicts: Vec::new(),
    });
    out.internals.push(inner);

    let mut next_enc = enclosing.to_vec();
    next_enc.push(simple_name);
    for nested in nested_types {
        visit_kotlin_type(nested, qfile, rel_path, src, pkg, &next_enc, out);
    }
}

fn collect_kotlin_supertypes(
    node: Node<'_>,
    src: &str,
    is_interface: bool,
    supertypes: &mut Vec<String>,
    generic_super_args: &mut Vec<(String, Vec<String>)>,
    inner: &mut TypeInternals,
) {
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        match child.kind() {
            "delegation_specifiers" => {
                collect_kotlin_supertypes(
                    child,
                    src,
                    is_interface,
                    supertypes,
                    generic_super_args,
                    inner,
                );
            }
            "delegation_specifier" => {
                let raw = node_text(child, src).trim();
                let mut dc = child.walk();
                let has_ctor_call = child
                    .named_children(&mut dc)
                    .any(|c| c.kind() == "constructor_invocation");
                let (base, args) = parse_super_with_generics(raw);
                if base.is_empty() {
                    continue;
                }
                supertypes.push(base.clone());
                if is_interface {
                    inner.iface_supers.push(base.clone());
                } else if has_ctor_call {
                    inner.class_supers.push(base.clone());
                } else {
                    inner.kotlin_unknown_supers.push(base.clone());
                }
                if !args.is_empty() {
                    generic_super_args.push((base, args));
                }
            }
            _ => {}
        }
    }
}

fn extract_primary_ctor_fields(
    ctor: Node<'_>,
    src: &str,
    has_lombok: bool,
    fields: &mut BTreeMap<String, super::JvmFieldMeta>,
    skipped_wire_fields: &mut BTreeSet<String>,
) {
    let mut cursor = ctor.walk();
    for p in ctor.named_children(&mut cursor) {
        if p.kind() == "class_parameters" {
            extract_primary_ctor_fields(p, src, has_lombok, fields, skipped_wire_fields);
            continue;
        }
        if p.kind() != "class_parameter"
            || (!has_keyword(p, src, "val") && !has_keyword(p, src, "var"))
        {
            continue;
        }
        let (p_anns, _) = collect_kotlin_modifiers(p, src);
        let (fname, ftype) = extract_kotlin_param_name_type(p, src);
        if fname.is_empty() {
            continue;
        }
        let (meta, skip_wire) = build_field_meta(FieldMetaInput {
            name: &fname,
            field_type: &ftype,
            line: p.start_position().row + 1,
            annotations: &p_anns,
            is_static: false,
            is_transient: false,
            is_final_const: false,
            class_has_lombok_accessor: has_lombok,
            is_kotlin: true,
        });
        if skip_wire {
            skipped_wire_fields.insert(fname.clone());
        }
        fields.insert(fname, meta);
    }
}

fn extract_kotlin_param_name_type(node: Node<'_>, src: &str) -> (String, String) {
    let (mut name, mut ty) = (String::new(), String::new());
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        match child.kind() {
            "simple_identifier" | "identifier" if name.is_empty() => {
                name = node_text(child, src).trim().to_string();
            }
            "user_type" | "nullable_type" | "function_type" if ty.is_empty() => {
                ty = node_text(child, src).trim().to_string();
            }
            _ => {}
        }
    }
    (name, ty)
}

#[allow(clippy::too_many_arguments)]
fn visit_kotlin_body<'a>(
    body: Node<'a>,
    src: &str,
    is_interface: bool,
    has_lombok: bool,
    fields: &mut BTreeMap<String, super::JvmFieldMeta>,
    methods: &mut Vec<JvmMethodDecl>,
    enum_constants: &mut Vec<String>,
    nested_types: &mut Vec<Node<'a>>,
    skipped_wire_fields: &mut BTreeSet<String>,
) {
    let mut cursor = body.walk();
    for member in body.named_children(&mut cursor) {
        match member.kind() {
            "enum_entry" => {
                let nm = find_first_ident(member, src);
                if !nm.is_empty() {
                    enum_constants.push(nm);
                }
            }
            "property_declaration" => {
                let (p_anns, p_mods) = collect_kotlin_modifiers(member, src);
                let is_const = p_mods.contains("const");
                let mut mc = member.walk();
                let var_decl = member
                    .named_children(&mut mc)
                    .find(|c| c.kind() == "variable_declaration");
                let Some(vd) = var_decl else {
                    continue;
                };
                let (fname, ftype) = extract_kotlin_param_name_type(vd, src);
                if fname.is_empty() {
                    continue;
                }
                let is_final_const =
                    is_const || (has_keyword(member, src, "val") && is_screaming_snake(&fname));
                let (meta, skip_wire) = build_field_meta(FieldMetaInput {
                    name: &fname,
                    field_type: &ftype,
                    line: member.start_position().row + 1,
                    annotations: &p_anns,
                    is_static: is_const,
                    is_transient: false,
                    is_final_const,
                    class_has_lombok_accessor: has_lombok,
                    is_kotlin: true,
                });
                if skip_wire {
                    skipped_wire_fields.insert(fname.clone());
                }
                fields.insert(fname, meta);
            }
            "function_declaration" => {
                methods.push(extract_kotlin_method(member, src, is_interface));
            }
            "class_declaration" | "object_declaration" => nested_types.push(member),
            _ => {}
        }
    }
}

fn extract_kotlin_method(node: Node<'_>, src: &str, is_interface: bool) -> JvmMethodDecl {
    let (annotations, mods) = collect_kotlin_modifiers(node, src);
    let (start_line, end_line) = node_lines(node);
    let mut name = node
        .child_by_field_name("name")
        .map(|n| node_text(n, src).trim().to_string())
        .unwrap_or_default();
    let mut has_body = false;
    let mut return_type = None;
    let mut param_types = Vec::new();
    let mut seen_params = false;
    let mut cursor = node.walk();
    for child in node.named_children(&mut cursor) {
        match child.kind() {
            "simple_identifier" | "identifier" if name.is_empty() => {
                name = node_text(child, src).trim().to_string();
            }
            "function_value_parameters" => {
                seen_params = true;
                let mut pc = child.walk();
                for p in child.named_children(&mut pc) {
                    if p.kind() == "parameter" {
                        let (pn, pt) = extract_kotlin_param_name_type(p, src);
                        if !pn.is_empty() || !pt.is_empty() {
                            param_types.push((pn, pt));
                        }
                    }
                }
            }
            "user_type" | "nullable_type" | "function_type"
                if seen_params && return_type.is_none() =>
            {
                return_type = Some(node_text(child, src).trim().to_string());
            }
            "function_body" => has_body = true,
            _ => {}
        }
    }
    let is_abstract = !has_body && (is_interface || mods.contains("abstract"));
    let has_inline_sql_annotation = annotations
        .iter()
        .any(|a| is_inline_sql_annotation(&annotation_simple_name(a)));
    JvmMethodDecl {
        name,
        start_line,
        end_line,
        is_abstract,
        has_inline_sql_annotation,
        annotations,
        return_type,
        param_types,
    }
}
