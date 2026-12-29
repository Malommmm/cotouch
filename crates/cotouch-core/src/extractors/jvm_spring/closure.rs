use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};

use serde_json::{json, Value};

use super::annot::self_inv_annotation;
use super::annot::{is_aspect_ann, is_job_consumer_ann, is_spring_bean_ann, sanitize_sql};
use super::{
    make_edge, make_node, CallSite, ChannelHit, ParsedMethod, ParsedType, TypeIndex, UnitCollector,
};
use crate::extractors::jvm_model::simple_type_name;
use crate::extractors::rust_axum_sqlx::sql_ast::analyze_sql_query;
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

#[path = "closure_ops.rs"]
mod ops;
use ops::{
    class_level_event_hits, classify_jpa_table_op, classify_mp_table_op, collect_enum_refs,
    collect_event_listener_channels, emit_channels, record_channel_call, resolve_var_type,
};

#[derive(Default)]
struct MethodDirect {
    reads: BTreeSet<String>,
    writes: BTreeSet<String>,
    channels: Vec<ChannelHit>,
    enum_refs: BTreeSet<String>,
    self_invocations: Vec<Value>,
    deferred: bool,
    calls_intra: Vec<(usize, usize)>,
    calls_cross: Vec<(usize, usize)>,
}

pub(super) fn emit_method_closures(
    idx: &TypeIndex<'_>,
    xml_method_tables: &HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)>,
    ep_map: &HashMap<(usize, usize), Vec<String>>,
    collector: &mut UnitCollector,
) {
    let mut direct: HashMap<(usize, usize), MethodDirect> = HashMap::new();
    for (ti, t) in idx.types.iter().enumerate() {
        let class_events = class_level_event_hits(t);
        let is_spring_bean = t.ann_names.iter().any(|a| is_spring_bean_ann(a))
            || t.supertypes
                .iter()
                .any(|s| matches!(s.as_str(), "ServiceImpl" | "MPJBaseServiceImpl"));
        for (mi, m) in t.methods.iter().enumerate() {
            let mut d = MethodDirect {
                channels: m.channels.clone(),
                deferred: m.has_deferred_ann || m.has_after_commit,
                ..Default::default()
            };
            if !class_events.is_empty() && (m.name == "onMessage" || t.methods.len() == 1) {
                d.channels.extend(class_events.clone());
            }
            for sql in &m.inline_sqls {
                let info = analyze_sql_query(&sanitize_sql(&sql.sql), Some("mysql"));
                d.reads.extend(info.reads);
                d.writes.extend(info.writes);
            }
            collect_event_listener_channels(m, &mut d.channels);
            collect_enum_refs(idx, t, m, &mut d.enum_refs);
            for call in &m.calls {
                process_call(
                    idx,
                    ti,
                    t,
                    m,
                    call,
                    is_spring_bean,
                    xml_method_tables,
                    &mut d,
                );
            }
            direct.insert((ti, mi), d);
        }
    }

    for (ti, t) in idx.types.iter().enumerate() {
        if t.is_enum || t.is_annotation {
            continue;
        }
        let is_aspect = t.ann_names.iter().any(|a| is_aspect_ann(a));
        let is_repo = idx
            .model_is_mapper
            .get(&t.simple_name)
            .copied()
            .unwrap_or(false)
            || t.ann_names.iter().any(|a| a == "Repository");
        for (mi, m) in t.methods.iter().enumerate() {
            let (reads, writes) = compute_table_closure(&direct, ti, mi);
            let Some(d) = direct.get(&(ti, mi)) else {
                continue;
            };
            let ep_ids = ep_map.get(&(ti, mi));
            let is_interesting = !reads.is_empty()
                || !writes.is_empty()
                || !d.channels.is_empty()
                || !d.enum_refs.is_empty()
                || !d.self_invocations.is_empty()
                || d.deferred
                || m.ann_names.iter().any(|a| is_job_consumer_ann(a));

            let owners: Vec<String> = if let Some(eps) = ep_ids {
                eps.clone()
            } else if is_interesting && !t.is_interface && !t.is_test {
                let role = if m.ann_names.iter().any(|a| is_job_consumer_ann(a))
                    || !class_level_event_hits(t).is_empty()
                        && (m.name == "onMessage" || t.methods.len() == 1)
                {
                    NodeRole::JobConsumer
                } else if is_aspect {
                    NodeRole::AspectGuard
                } else if is_repo {
                    NodeRole::Repository
                } else {
                    NodeRole::Service
                };
                let fn_id = format!("fn:{}::{}.{}", t.qfile, t.simple_name, m.name);
                let mut meta = json!({
                    "class": t.simple_name,
                    "method": m.name,
                });
                if d.deferred {
                    meta["deferred"] = json!(true);
                }
                if !d.self_invocations.is_empty() {
                    meta["spring_self_invocation"] = json!(d.self_invocations);
                }
                collector.push_node(make_node(
                    fn_id.clone(),
                    &t.qfile,
                    NodeKind::Component,
                    role,
                    format!("{}.{}", t.simple_name, m.name),
                    (m.start_line, m.end_line),
                    meta,
                ));
                vec![fn_id]
            } else {
                continue;
            };

            emit_owner_edges(collector, &t.qfile, m, &owners, &reads, &writes, d);
        }
    }
}

fn emit_owner_edges(
    collector: &mut UnitCollector,
    qfile: &str,
    m: &ParsedMethod,
    owners: &[String],
    reads: &BTreeSet<String>,
    writes: &BTreeSet<String>,
    d: &MethodDirect,
) {
    for owner in owners {
        for tbl in reads {
            collector.push_edge(
                qfile,
                make_edge(
                    owner.clone(),
                    format!("table:{tbl}"),
                    EdgeRelation::ReadsTable,
                    qfile,
                    m.start_line,
                    json!({}),
                ),
            );
        }
        for tbl in writes {
            collector.push_edge(
                qfile,
                make_edge(
                    owner.clone(),
                    format!("table:{tbl}"),
                    EdgeRelation::WritesTable,
                    qfile,
                    m.start_line,
                    json!({}),
                ),
            );
        }
        emit_channels(collector, qfile, owner, &d.channels);
        for en in &d.enum_refs {
            collector.push_edge(
                qfile,
                make_edge(
                    owner.clone(),
                    format!("enum:{en}"),
                    EdgeRelation::DispatchesEnum,
                    qfile,
                    m.start_line,
                    json!({}),
                ),
            );
        }
    }
}

fn compute_table_closure(
    direct: &HashMap<(usize, usize), MethodDirect>,
    start_t: usize,
    start_m: usize,
) -> (BTreeSet<String>, BTreeSet<String>) {
    let (mut reads, mut writes) = (BTreeSet::new(), BTreeSet::new());
    let mut best_depth: HashMap<(usize, usize), (u8, u8)> = HashMap::new();
    let mut q = VecDeque::new();
    best_depth.insert((start_t, start_m), (0, 0));
    q.push_back((start_t, start_m, 0u8, 0u8));

    while let Some((ti, mi, intra, cross)) = q.pop_front() {
        let Some(d) = direct.get(&(ti, mi)) else {
            continue;
        };
        reads.extend(d.reads.iter().cloned());
        writes.extend(d.writes.iter().cloned());
        if intra < 4 {
            for &next in &d.calls_intra {
                let state = (intra + 1, cross);
                if best_depth.get(&next).is_none_or(|&prev| state < prev) {
                    best_depth.insert(next, state);
                    q.push_back((next.0, next.1, state.0, state.1));
                }
            }
        }
        if cross < 2 {
            for &next in &d.calls_cross {
                let state = (0, cross + 1);
                if best_depth.get(&next).is_none_or(|&prev| state < prev) {
                    best_depth.insert(next, state);
                    q.push_back((next.0, next.1, state.0, state.1));
                }
            }
        }
    }
    (reads, writes)
}

#[allow(clippy::too_many_arguments)]
fn process_call(
    idx: &TypeIndex<'_>,
    ti: usize,
    t: &ParsedType,
    m: &ParsedMethod,
    call: &CallSite,
    is_spring_bean: bool,
    xml_method_tables: &HashMap<(String, String), (BTreeSet<String>, BTreeSet<String>)>,
    d: &mut MethodDirect,
) {
    let recv_type = call
        .chain_root
        .as_deref()
        .or(call.receiver.as_deref())
        .and_then(|r| resolve_var_type(t, m, r));
    record_channel_call(call, recv_type.as_deref(), &mut d.channels);

    if matches!(
        call.receiver.as_deref(),
        None | Some("this") | Some("super")
    ) && call.chain_parent.is_none()
    {
        if let Some(ent) = idx
            .service_entities
            .get(&t.fqcn)
            .or_else(|| idx.service_entities.get(&t.simple_name))
        {
            if let Some(tbl) = idx.entity_table(ent) {
                classify_mp_table_op(&call.method, &tbl, &mut d.reads, &mut d.writes);
            }
        }
        for ci in find_method_indices(t, &call.method, call.arg_count) {
            d.calls_intra.push((ti, ci));
            if is_spring_bean && call.receiver.as_deref() != Some("super") {
                if let Some(ann) = self_inv_annotation(&t.methods[ci].ann_names) {
                    d.self_invocations.push(json!({
                        "caller": m.name,
                        "callee": t.methods[ci].name,
                        "annotation": ann,
                        "line": call.line,
                    }));
                }
            }
        }
        return;
    }

    let Some(recv) = call.receiver.as_deref() else {
        return;
    };
    if recv == "baseMapper" {
        if let Some(ent) = idx
            .service_entities
            .get(&t.fqcn)
            .or_else(|| idx.service_entities.get(&t.simple_name))
        {
            if let Some(tbl) = idx.entity_table(ent) {
                classify_mp_table_op(&call.method, &tbl, &mut d.reads, &mut d.writes);
            }
        }
        return;
    }

    let Some(target_ty) = resolve_var_type(t, m, recv) else {
        return;
    };
    let simple = simple_type_name(target_ty.split('<').next().unwrap_or(&target_ty));
    let mut keys = vec![simple.clone()];
    if let Some(fqcns) = idx.model_fqcn_by_simple.get(&simple) {
        keys.extend(fqcns.iter().cloned());
    }
    for key in &keys {
        if let Some((rs, ws)) = xml_method_tables.get(&(key.clone(), call.method.clone())) {
            d.reads.extend(rs.iter().cloned());
            d.writes.extend(ws.iter().cloned());
        }
        if let Some(ent) = idx
            .mapper_entities
            .get(key)
            .or_else(|| idx.service_entities.get(key))
        {
            if let Some(tbl) = idx.entity_table(ent) {
                classify_mp_table_op(&call.method, &tbl, &mut d.reads, &mut d.writes);
            }
        }
        if let Some(ent) = idx.jpa_repo_entities.get(key) {
            if let Some(tbl) = idx.entity_table(ent) {
                classify_jpa_table_op(&call.method, &tbl, &mut d.reads, &mut d.writes);
            }
        }
    }

    let mut targets = idx.resolve_type_indices(&simple);
    if let Some(children) = idx.impl_children.get(&simple) {
        for &c in children {
            if !idx.types[c].is_interface && !idx.types[c].is_abstract {
                targets.push(c);
            }
        }
    }
    let mut seen = HashSet::new();
    for target_idx in targets {
        if !seen.insert(target_idx) {
            continue;
        }
        for cmi in find_method_indices(&idx.types[target_idx], &call.method, call.arg_count) {
            d.calls_cross.push((target_idx, cmi));
        }
    }
}

fn find_method_indices(t: &ParsedType, name: &str, arg_count: usize) -> Vec<usize> {
    let (mut exact, mut by_name) = (Vec::new(), Vec::new());
    for (i, m) in t.methods.iter().enumerate() {
        if m.name == name {
            if m.params.len() == arg_count {
                exact.push(i);
            } else {
                by_name.push(i);
            }
        }
    }
    if exact.is_empty() {
        by_name
    } else {
        exact
    }
}
