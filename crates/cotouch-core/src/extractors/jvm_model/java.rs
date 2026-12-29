use std::collections::{BTreeMap, BTreeSet};

use tree_sitter::{Node, Parser};

use super::{
    annotation_simple_name, build_field_meta, is_entity_annotation, is_inline_sql_annotation,
    is_lombok_accessor_annotation, is_mapper_type, is_screaming_snake, node_lines, node_text,
    parse_super_with_generics, parse_type_annotations, resolve_type_role, FieldMetaInput,
    JvmMethodDecl, JvmTypeSummary, ParsedFileResult, TypeInternals,
};

pub(super) fn parse_java_file(qfile: &str, rel_path: &str, src: &str) -> ParsedFileResult {
    let mut parser = Parser::new();
    if parser
        .set_language(&tree_sitter_java::LANGUAGE.into())
        .is_err()
    {
        return ParsedFileResult {
            parse_failed: true,
            ..Default::default()
        };
    }
    let Some(tree) = parser.parse(src, None) else {
        return ParsedFileResult {
            parse_failed: true,
            ..Default::default()
        };
    };
    let root = tree.root_node();
    let mut out = ParsedFileResult::default();
    let pkg = extract_java_package(root, src);
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if is_java_type_decl(child.kind()) {
            visit_java_type(child, qfile, rel_path, src, &pkg, &[], &mut out);
        }
    }
    out
}

fn is_java_type_decl(kind: &str) -> bool {
    matches!(
        kind,
        "class_declaration" | "interface_declaration" | "enum_declaration" | "record_declaration"
    )
}

fn extract_java_package(root: Node<'_>, src: &str) -> String {
    let mut cursor = root.walk();
    for child in root.named_children(&mut cursor) {
        if child.kind() == "package_declaration" {
            let mut inner = child.walk();
            for sub in child.named_children(&mut inner) {
                if matches!(sub.kind(), "scoped_identifier" | "identifier") {
                    return node_text(sub, src).trim().to_string();
                }
            }
        }
    }
    String::new()
}

fn collect_java_modifiers(node: Node<'_>, src: &str) -> (Vec<String>, BTreeSet<String>) {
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

fn visit_java_type(
    node: Node<'_>,
    qfile: &str,
    rel_path: &str,
    src: &str,
    pkg: &str,
    enclosing: &[String],
    out: &mut ParsedFileResult,
) {
    let Some(name_node) = node.child_by_field_name("name") else {
        return;
    };
    let simple_name = node_text(name_node, src).trim().to_string();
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
    let (annotations, mods) = collect_java_modifiers(node, src);
    let ann_names: Vec<String> = annotations
        .iter()
        .map(|a| annotation_simple_name(a))
        .collect();
    let is_interface = node.kind() == "interface_declaration";
    let is_enum = node.kind() == "enum_declaration";
    let is_abstract = is_interface || mods.contains("abstract");
    let has_lombok = ann_names.iter().any(|a| is_lombok_accessor_annotation(a));
    let has_entity_ann = ann_names.iter().any(|a| is_entity_annotation(a));
    let table_name = parse_type_annotations(&annotations);

    let (mut supertypes, mut generic_super_args) = (Vec::new(), Vec::new());
    let mut inner = TypeInternals::default();
    collect_java_supertypes(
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
    let is_mapper = is_mapper_type(rel_path, &ann_names, &supertypes);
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

    if node.kind() == "record_declaration" {
        if let Some(params) = node.child_by_field_name("parameters") {
            let mut pc = params.walk();
            for p in params.named_children(&mut pc) {
                if p.kind() != "formal_parameter" {
                    continue;
                }
                let (p_anns, _) = collect_java_modifiers(p, src);
                let (Some(ty_n), Some(nm_n)) =
                    (p.child_by_field_name("type"), p.child_by_field_name("name"))
                else {
                    continue;
                };
                let fname = node_text(nm_n, src).trim().to_string();
                let (meta, skip_wire) = build_field_meta(FieldMetaInput {
                    name: &fname,
                    field_type: node_text(ty_n, src),
                    line: p.start_position().row + 1,
                    annotations: &p_anns,
                    is_static: false,
                    is_transient: false,
                    is_final_const: false,
                    class_has_lombok_accessor: false,
                    is_kotlin: false,
                });
                if skip_wire {
                    inner.skipped_wire_fields.insert(fname.clone());
                }
                fields.insert(fname, meta);
            }
        }
    }

    if let Some(body) = node.child_by_field_name("body") {
        visit_java_body(
            body,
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

    out.types.push(JvmTypeSummary {
        fqcn,
        simple_name: simple_name.clone(),
        file: qfile.into(),
        start_line,
        end_line,
        is_interface,
        is_abstract,
        is_enum,
        is_kotlin: false,
        is_mapper,
        annotations,
        supertypes,
        generic_super_args,
        role,
        table_name,
        fields,
        methods,
        enum_constants,
    });
    out.internals.push(inner);

    let mut next_enc = enclosing.to_vec();
    next_enc.push(simple_name);
    for nested in nested_types {
        visit_java_type(nested, qfile, rel_path, src, pkg, &next_enc, out);
    }
}

fn collect_java_supertypes(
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
            "superclass" => {
                let mut sc = child.walk();
                for ty in child.named_children(&mut sc) {
                    let (base, args) = parse_super_with_generics(node_text(ty, src));
                    if !base.is_empty() {
                        supertypes.push(base.clone());
                        inner.class_supers.push(base.clone());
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
                                inner.iface_supers.push(base.clone());
                            } else {
                                inner.class_supers.push(base.clone());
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

#[allow(clippy::too_many_arguments)]
fn visit_java_body<'a>(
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
            "enum_constant" => {
                if let Some(nm) = member.child_by_field_name("name") {
                    enum_constants.push(node_text(nm, src).trim().to_string());
                }
            }
            "enum_body_declarations" => {
                visit_java_body(
                    member,
                    src,
                    is_interface,
                    has_lombok,
                    fields,
                    methods,
                    enum_constants,
                    nested_types,
                    skipped_wire_fields,
                );
            }
            "field_declaration" => {
                let (f_anns, f_mods) = collect_java_modifiers(member, src);
                let Some(ty_node) = member.child_by_field_name("type") else {
                    continue;
                };
                let f_type = node_text(ty_node, src);
                let is_static = f_mods.contains("static");
                let is_transient = f_mods.contains("transient");
                let is_final = f_mods.contains("final");
                let mut dc = member.walk();
                for decl in member.named_children(&mut dc) {
                    if decl.kind() != "variable_declarator" {
                        continue;
                    }
                    let Some(nm_node) = decl.child_by_field_name("name") else {
                        continue;
                    };
                    let fname = node_text(nm_node, src).trim().to_string();
                    let has_init = decl.child_by_field_name("value").is_some();
                    let is_final_const =
                        is_final && (is_static || has_init || is_screaming_snake(&fname));
                    let (meta, skip_wire) = build_field_meta(FieldMetaInput {
                        name: &fname,
                        field_type: f_type,
                        line: decl.start_position().row + 1,
                        annotations: &f_anns,
                        is_static,
                        is_transient,
                        is_final_const,
                        class_has_lombok_accessor: has_lombok,
                        is_kotlin: false,
                    });
                    if skip_wire {
                        skipped_wire_fields.insert(fname.clone());
                    }
                    fields.insert(fname, meta);
                }
            }
            "method_declaration" => {
                methods.push(extract_java_method(member, src, is_interface));
            }
            k if is_java_type_decl(k) => nested_types.push(member),
            _ => {}
        }
    }
}

fn extract_java_method(node: Node<'_>, src: &str, is_interface: bool) -> JvmMethodDecl {
    let (annotations, mods) = collect_java_modifiers(node, src);
    let (start_line, end_line) = node_lines(node);
    let name = node
        .child_by_field_name("name")
        .map_or_else(String::new, |n| node_text(n, src).trim().to_string());
    let has_body = node.child_by_field_name("body").is_some();
    let is_abstract = !has_body
        && !mods.contains("default")
        && !mods.contains("static")
        && (is_interface || mods.contains("abstract"));
    let has_inline_sql_annotation = annotations
        .iter()
        .any(|a| is_inline_sql_annotation(&annotation_simple_name(a)));
    let return_type = node
        .child_by_field_name("type")
        .map(|n| node_text(n, src).trim().to_string())
        .filter(|s| !s.is_empty());
    let mut param_types = Vec::new();
    if let Some(params) = node.child_by_field_name("parameters") {
        let mut pc = params.walk();
        for p in params.named_children(&mut pc) {
            if !matches!(p.kind(), "formal_parameter" | "spread_parameter") {
                continue;
            }
            let ptype = p
                .child_by_field_name("type")
                .map(|n| node_text(n, src).trim().to_string())
                .unwrap_or_default();
            let pname = p
                .child_by_field_name("name")
                .map(|n| node_text(n, src).trim().to_string())
                .unwrap_or_default();
            if !pname.is_empty() || !ptype.is_empty() {
                param_types.push((pname, ptype));
            }
        }
    }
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
