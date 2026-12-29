use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::json;

use super::annot::{is_aspect_ann, is_test_ann};
use super::{make_edge, make_node, ParsedType, TypeIndex, UnitCollector};
use crate::extractors::jvm_model::{
    ann_body, annotation_simple_name, is_entity_annotation, is_ignored_supertype, is_mapper_type,
    is_pure_spring_bean_parts, simple_type_name,
};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

pub(super) fn emit_aop_overrides_and_tests(idx: &TypeIndex<'_>, collector: &mut UnitCollector) {
    emit_aspects(idx, collector);
    emit_sibling_overrides(idx, collector);
    emit_junit_tests(idx, collector);
}

fn emit_aspects(idx: &TypeIndex<'_>, collector: &mut UnitCollector) {
    for t in idx.types {
        if !t.ann_names.iter().any(|a| is_aspect_ann(a)) {
            continue;
        }
        let mut named_pointcuts: HashMap<String, String> = HashMap::new();
        for m in &t.methods {
            for raw in &m.annotations {
                if annotation_simple_name(raw) == "Pointcut" {
                    if let Some(expr) = extract_first_quoted(raw) {
                        named_pointcuts.insert(m.name.clone(), expr);
                    }
                }
            }
        }
        let aspect_id = format!("aspect:{}::{}", t.qfile, t.simple_name);
        collector.push_node(make_node(
            aspect_id.clone(),
            &t.qfile,
            NodeKind::Component,
            NodeRole::AspectGuard,
            t.simple_name.clone(),
            (t.start_line, t.end_line),
            json!({"fqcn": t.fqcn}),
        ));
        for m in &t.methods {
            for raw in &m.annotations {
                let advice = annotation_simple_name(raw);
                if !matches!(
                    advice.as_str(),
                    "Before" | "After" | "Around" | "AfterReturning" | "AfterThrowing"
                ) {
                    continue;
                }
                let Some(raw_pc) = extract_first_quoted(raw) else {
                    continue;
                };
                let resolved_pc = expand_named_pointcut(&raw_pc, &named_pointcuts);
                for dst in resolve_pointcut_targets(idx, &resolved_pc) {
                    collector.push_edge(
                        &t.qfile,
                        make_edge(
                            aspect_id.clone(),
                            dst,
                            EdgeRelation::AdvisesAop,
                            &t.qfile,
                            m.start_line,
                            json!({"pointcut": resolved_pc, "advice": advice}),
                        ),
                    );
                }
            }
        }
    }
}

fn expand_named_pointcut(expr: &str, named: &HashMap<String, String>) -> String {
    let trimmed = expr.trim();
    if let Some(name) = trimmed.strip_suffix("()") {
        if let Some(val) = named.get(name.trim()) {
            return val.clone();
        }
    }
    trimmed.to_string()
}

fn resolve_pointcut_targets(idx: &TypeIndex<'_>, expr: &str) -> Vec<String> {
    let mut out = BTreeSet::new();
    for kind in ["@annotation", "within", "target", "execution"] {
        let mut rest = expr;
        while let Some(pos) = rest.find(kind) {
            let after = rest[pos + kind.len()..].trim_start();
            if let Some(body) = extract_balanced_paren(after) {
                if kind == "@annotation" {
                    let ann = simple_type_name(body.trim());
                    if !ann.is_empty() {
                        out.insert(format!("ann:{ann}"));
                        for t in idx.types {
                            if t.ann_names.contains(&ann)
                                || t.methods.iter().any(|m| m.ann_names.contains(&ann))
                            {
                                out.insert(pointcut_target_node_id(idx, t));
                            }
                        }
                    }
                } else {
                    match_pointcut_type(idx, body, &mut out);
                }
            }
            rest = &rest[pos + kind.len()..];
        }
    }
    out.into_iter().collect()
}

fn match_pointcut_type(idx: &TypeIndex<'_>, body: &str, out: &mut BTreeSet<String>) {
    let target_part = body.split('(').next().unwrap_or(body).trim();
    let last_tok = target_part.split_whitespace().last().unwrap_or(target_part);
    let cleaned = last_tok.trim_end_matches(".*").trim_end_matches("..");
    for t in idx.types {
        if t.is_enum || t.is_annotation {
            continue;
        }
        let fqcn_match = !cleaned.is_empty()
            && (t.fqcn == cleaned
                || t.fqcn.starts_with(&format!("{cleaned}."))
                || cleaned.ends_with(&format!(".{}", t.simple_name))
                || cleaned == t.simple_name);
        if fqcn_match {
            out.insert(pointcut_target_node_id(idx, t));
        }
    }
}

fn pointcut_target_node_id(idx: &TypeIndex<'_>, t: &ParsedType) -> String {
    if t.is_interface {
        return format!("iface:{}", t.simple_name);
    }
    let is_entity = t.ann_names.iter().any(|a| is_entity_annotation(a))
        || idx.entity_tables.contains_key(&t.fqcn);
    let is_mapper = is_mapper_type(false, &t.simple_name, &t.ann_names, &t.supertypes);
    let has_non_ignored_supers = t.supertypes.iter().any(|sup| !is_ignored_supertype(sup));
    if is_pure_spring_bean_parts(
        false,
        t.is_enum,
        is_mapper,
        is_entity,
        &t.simple_name,
        &t.ann_names,
    ) && !has_non_ignored_supers
    {
        format!("file:{}", t.qfile)
    } else {
        format!("type:{}", t.simple_name)
    }
}

fn emit_sibling_overrides(idx: &TypeIndex<'_>, collector: &mut UnitCollector) {
    for t in idx.types {
        if t.is_interface || t.is_abstract || t.is_enum || t.is_annotation {
            continue;
        }
        let own_methods: HashSet<&str> = t.methods.iter().map(|m| m.name.as_str()).collect();
        for sup in &t.iface_supers {
            let base_methods = idx.method_names_of_type(sup);
            if base_methods.is_empty() {
                continue;
            }
            let overridden: Vec<String> = base_methods
                .into_iter()
                .filter(|m| own_methods.contains(m.as_str()))
                .collect();
            if !overridden.is_empty() {
                collector.push_edge(
                    &t.qfile,
                    make_edge(
                        format!("type:{}", t.simple_name),
                        format!("iface:{sup}"),
                        EdgeRelation::Implements,
                        &t.qfile,
                        t.start_line,
                        json!({"overridden_methods": overridden}),
                    ),
                );
            }
        }
        for sup in &t.class_supers {
            let base_methods = idx.method_names_of_type(sup);
            if base_methods.is_empty() {
                continue;
            }
            let overridden: Vec<String> = base_methods
                .into_iter()
                .filter(|m| own_methods.contains(m.as_str()))
                .collect();
            if !overridden.is_empty() {
                collector.push_edge(
                    &t.qfile,
                    make_edge(
                        format!("type:{}", t.simple_name),
                        format!("type:{sup}"),
                        EdgeRelation::EmbedsStruct,
                        &t.qfile,
                        t.start_line,
                        json!({"overridden_methods": overridden}),
                    ),
                );
            }
        }
    }
}

pub(super) fn method_node_id(prefix: &str, t: &ParsedType, mi: usize) -> String {
    let m = &t.methods[mi];
    let overloaded = t.methods.iter().filter(|x| x.name == m.name).count() > 1;
    if !overloaded {
        return format!("{prefix}:{}::{}.{}", t.qfile, t.simple_name, m.name);
    }
    let arity = m.params.len();
    let same_arity = t
        .methods
        .iter()
        .filter(|x| x.name == m.name && x.params.len() == arity)
        .count()
        > 1;
    if same_arity {
        format!(
            "{prefix}:{}::{}.{}#{arity}_L{}",
            t.qfile, t.simple_name, m.name, m.start_line
        )
    } else {
        format!("{prefix}:{}::{}.{}#{arity}", t.qfile, t.simple_name, m.name)
    }
}

fn emit_junit_tests(idx: &TypeIndex<'_>, collector: &mut UnitCollector) {
    for t in idx.types {
        for (mi, m) in t.methods.iter().enumerate() {
            if !m.ann_names.iter().any(|a| is_test_ann(a)) {
                continue;
            }
            let test_id = method_node_id("test", t, mi);
            collector.push_node(make_node(
                test_id.clone(),
                &t.qfile,
                NodeKind::TestCase,
                NodeRole::TestSuite,
                format!("{}.{}", t.simple_name, m.name),
                (m.start_line, m.end_line),
                json!({"class": t.simple_name, "method": m.name}),
            ));
            let mut target_files = BTreeSet::new();
            collect_test_targets(idx, t, &m.referenced_types, &mut target_files);
            for target_qfile in target_files {
                if target_qfile != t.qfile {
                    collector.push_edge(
                        &t.qfile,
                        make_edge(
                            test_id.clone(),
                            format!("file:{target_qfile}"),
                            EdgeRelation::TestsTarget,
                            &t.qfile,
                            m.start_line,
                            json!({}),
                        ),
                    );
                }
            }
        }
    }
}

fn collect_test_targets(
    idx: &TypeIndex<'_>,
    t: &ParsedType,
    refs: &BTreeSet<String>,
    out: &mut BTreeSet<String>,
) {
    for imp in &t.imports {
        if let Some(files) = idx.type_files_non_test.get(imp) {
            out.extend(files.iter().cloned());
        }
    }
    for r in refs {
        if let Some(files) = idx.type_files_non_test.get(r) {
            out.extend(files.iter().cloned());
        }
    }
    for f in t.fields.iter().chain(t.ctor_params.iter()) {
        if let Some(files) = idx.type_files_non_test.get(&f.simple_type) {
            out.extend(files.iter().cloned());
        }
    }
}

fn extract_first_quoted(raw: &str) -> Option<String> {
    let body = ann_body(raw)?;
    let bytes = body.as_bytes();
    let start = bytes.iter().position(|&b| b == b'"')?;
    let mut end = start + 1;
    while end < bytes.len() {
        if bytes[end] == b'"' && bytes[end - 1] != b'\\' {
            return Some(body[start + 1..end].replace("\\\"", "\""));
        }
        end += 1;
    }
    None
}

fn extract_balanced_paren(s: &str) -> Option<&str> {
    let rest = s.strip_prefix('(')?;
    let mut depth = 1usize;
    for (i, c) in rest.char_indices() {
        match c {
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 {
                    return Some(&rest[..i]);
                }
            }
            _ => {}
        }
    }
    None
}
