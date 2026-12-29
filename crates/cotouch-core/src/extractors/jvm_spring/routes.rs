use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};

use serde_json::json;

use super::annot::{
    extract_auth_spec, extract_class_request_paths, extract_method_routes, is_controller_ann,
    AuthSpec,
};
use super::{make_edge, make_node, ParsedMethod, ParsedType, TypeIndex, UnitCollector};
use crate::extractors::canonicalize_http_path;
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

#[path = "routes_dto.rs"]
mod dto;
use dto::{resolve_param_dtos, resolve_return_dtos, target_type_id};

pub(super) fn emit_spring_routes(
    idx: &TypeIndex<'_>,
    context_path: &str,
    collector: &mut UnitCollector,
) -> HashMap<(usize, usize), Vec<(String, String)>> {
    let mut ep_map: HashMap<(usize, usize), Vec<(String, String)>> = HashMap::new();
    for (ti, t) in idx.types.iter().enumerate() {
        if t.is_interface || t.is_abstract || t.is_enum || t.is_annotation {
            continue;
        }
        let ancestors = collect_ancestors(idx, ti);
        let anc_refs: Vec<&ParsedType> = ancestors.iter().map(|(_, a)| *a).collect();
        let (is_ctrl, meta_prefixes, meta_auth) = resolve_controller_status(idx, t, &anc_refs);
        if !is_ctrl {
            continue;
        }
        let class_prefixes = resolve_class_prefixes(t, &anc_refs, &meta_prefixes, context_path);
        let class_auth = resolve_class_auth(t, &anc_refs, &meta_auth);
        let mut own_keys: HashSet<(&str, usize)> = HashSet::new();

        for (mi, m) in t.methods.iter().enumerate() {
            own_keys.insert((m.name.as_str(), m.params.len()));
            let super_methods = find_overridden_methods(&anc_refs, m);
            let mut routes = extract_method_routes(&m.annotations);
            if routes.is_empty() {
                for sm in &super_methods {
                    let sr = extract_method_routes(&sm.annotations);
                    if !sr.is_empty() {
                        routes = sr;
                        break;
                    }
                }
            }
            if routes.is_empty() {
                continue;
            }
            let eps = emit_route_group(
                idx,
                collector,
                t,
                m,
                &super_methods,
                &class_prefixes,
                &class_auth,
                &routes,
            );
            ep_map.entry((ti, mi)).or_default().extend(eps);
        }

        let mut emitted_inherited: HashSet<(&str, usize)> = HashSet::new();
        for &(anc_ti, anc) in &ancestors {
            if anc.is_interface {
                continue;
            }
            for (ami, am) in anc.methods.iter().enumerate() {
                let key = (am.name.as_str(), am.params.len());
                if !am.has_body || own_keys.contains(&key) || !emitted_inherited.insert(key) {
                    continue;
                }
                let routes = extract_method_routes(&am.annotations);
                if routes.is_empty() {
                    continue;
                }
                let eps = emit_route_group(
                    idx,
                    collector,
                    t,
                    am,
                    &[],
                    &class_prefixes,
                    &class_auth,
                    &routes,
                );
                ep_map.entry((anc_ti, ami)).or_default().extend(eps);
            }
        }
    }
    ep_map
}

#[allow(clippy::too_many_arguments)]
fn emit_route_group(
    idx: &TypeIndex<'_>,
    collector: &mut UnitCollector,
    t: &ParsedType,
    m: &ParsedMethod,
    super_methods: &[&ParsedMethod],
    class_prefixes: &[String],
    class_auth: &AuthSpec,
    routes: &[(Option<String>, String)],
) -> Vec<(String, String)> {
    let auth = resolve_method_auth(m, super_methods, class_auth);
    let (body_dtos, path_dtos, untyped_body) = resolve_param_dtos(m, super_methods);
    let return_dtos = resolve_return_dtos(m, super_methods);
    let mut ep_ids = Vec::new();
    for c_pref in class_prefixes {
        for (verb_opt, m_path) in routes {
            let verb = verb_opt.as_deref().unwrap_or("ANY").to_ascii_uppercase();
            let canon = join_canon_path(c_pref, m_path);
            let ep_id = format!("api:{verb}:{canon}");
            let mut meta = json!({
                "method": verb,
                "canonical_path": canon,
                "controller": t.simple_name,
                "class_prefix": c_pref,
                "handler": m.name,
                "has_auth": auth.has_auth,
                "is_public": auth.is_public,
                "perm_codes": auth.perm_codes.iter().collect::<Vec<_>>(),
            });
            if untyped_body {
                meta["accepts_untyped_body"] = json!(true);
            }
            collector.push_node(make_node(
                ep_id.clone(),
                &t.qfile,
                NodeKind::Endpoint,
                NodeRole::Controller,
                format!("{verb} {canon}"),
                (m.start_line, m.end_line),
                meta,
            ));
            emit_endpoint_edges(
                idx,
                collector,
                &t.qfile,
                &ep_id,
                m,
                &auth,
                &return_dtos,
                &body_dtos,
                &path_dtos,
            );
            ep_ids.push((t.qfile.clone(), ep_id));
        }
    }
    ep_ids
}

#[allow(clippy::too_many_arguments)]
fn emit_endpoint_edges(
    idx: &TypeIndex<'_>,
    collector: &mut UnitCollector,
    qfile: &str,
    ep_id: &str,
    m: &ParsedMethod,
    auth: &EffectiveAuth,
    return_dtos: &BTreeSet<String>,
    body_dtos: &BTreeSet<String>,
    path_dtos: &BTreeSet<String>,
) {
    for code in &auth.perm_codes {
        let perm_id = format!("perm:{code}");
        collector.push_node(make_node(
            perm_id.clone(),
            qfile,
            NodeKind::PermCode,
            NodeRole::ChannelKey,
            code.clone(),
            (m.start_line, m.end_line),
            json!({}),
        ));
        collector.push_edge(
            qfile,
            make_edge(
                ep_id.to_string(),
                perm_id,
                EdgeRelation::GuardsAuth,
                qfile,
                m.start_line,
                json!({}),
            ),
        );
    }
    for dto in return_dtos {
        collector.push_edge(
            qfile,
            make_edge(
                ep_id.to_string(),
                target_type_id(idx, dto),
                EdgeRelation::ReturnsType,
                qfile,
                m.start_line,
                json!({}),
            ),
        );
    }
    for dto in body_dtos {
        collector.push_edge(
            qfile,
            make_edge(
                ep_id.to_string(),
                target_type_id(idx, dto),
                EdgeRelation::AcceptsType,
                qfile,
                m.start_line,
                json!({}),
            ),
        );
    }
    for dto in path_dtos {
        collector.push_edge(
            qfile,
            make_edge(
                ep_id.to_string(),
                target_type_id(idx, dto),
                EdgeRelation::AcceptsType,
                qfile,
                m.start_line,
                json!({"source": "path"}),
            ),
        );
    }
}

fn collect_ancestors<'a>(idx: &'a TypeIndex<'a>, root: usize) -> Vec<(usize, &'a ParsedType)> {
    let (mut out, mut visited, mut q) = (Vec::new(), HashSet::new(), VecDeque::new());
    visited.insert(root);
    q.push_back((root, 0usize));
    while let Some((cur, depth)) = q.pop_front() {
        if depth >= 6 {
            continue;
        }
        for sup in &idx.types[cur].supertypes {
            for si in idx.resolve_type_indices(sup) {
                if visited.insert(si) {
                    out.push((si, &idx.types[si]));
                    q.push_back((si, depth + 1));
                }
            }
        }
    }
    out
}

fn resolve_controller_status(
    idx: &TypeIndex<'_>,
    t: &ParsedType,
    ancestors: &[&ParsedType],
) -> (bool, Vec<String>, AuthSpec) {
    let mut is_ctrl = t.ann_names.iter().any(|a| is_controller_ann(a));
    let (mut meta_prefixes, mut meta_auth) = (Vec::new(), AuthSpec::default());
    for a in &t.ann_names {
        if let Some(meta_anns) = idx.meta_controllers.get(a) {
            is_ctrl = true;
            meta_prefixes.extend(extract_class_request_paths(meta_anns));
            merge_auth(&mut meta_auth, &extract_auth_spec(meta_anns));
        }
    }
    if !is_ctrl {
        for anc in ancestors {
            if anc.ann_names.iter().any(|a| is_controller_ann(a)) {
                is_ctrl = true;
            }
            for a in &anc.ann_names {
                if let Some(meta_anns) = idx.meta_controllers.get(a) {
                    is_ctrl = true;
                    meta_prefixes.extend(extract_class_request_paths(meta_anns));
                    merge_auth(&mut meta_auth, &extract_auth_spec(meta_anns));
                }
            }
        }
    }
    (is_ctrl, meta_prefixes, meta_auth)
}

fn resolve_class_prefixes(
    t: &ParsedType,
    ancestors: &[&ParsedType],
    meta_prefixes: &[String],
    context_path: &str,
) -> Vec<String> {
    let mut own = extract_class_request_paths(&t.annotations);
    if own.is_empty() {
        for anc in ancestors {
            let ap = extract_class_request_paths(&anc.annotations);
            if !ap.is_empty() {
                own = ap;
                break;
            }
        }
    }
    let combined = if meta_prefixes.is_empty() {
        if own.is_empty() {
            vec![String::new()]
        } else {
            own
        }
    } else if own.is_empty() {
        meta_prefixes.to_vec()
    } else {
        meta_prefixes
            .iter()
            .flat_map(|mp| own.iter().map(|op| join_raw_path(mp, op)))
            .collect()
    };
    combined
        .into_iter()
        .map(|p| {
            let full = join_raw_path(context_path, &p);
            if full.is_empty() || full == "/" {
                String::new()
            } else {
                canonicalize_http_path(&full)
            }
        })
        .collect()
}

struct EffectiveAuth {
    has_auth: bool,
    is_public: bool,
    perm_codes: BTreeSet<String>,
}

fn resolve_class_auth(t: &ParsedType, ancestors: &[&ParsedType], meta_auth: &AuthSpec) -> AuthSpec {
    let mut spec = meta_auth.clone();
    for anc in ancestors.iter().rev() {
        apply_auth_override(&mut spec, &extract_auth_spec(&anc.annotations));
    }
    apply_auth_override(&mut spec, &extract_auth_spec(&t.annotations));
    spec
}

fn apply_auth_override(dst: &mut AuthSpec, src: &AuthSpec) {
    if src.explicit_public {
        dst.explicit_public = true;
        dst.guarded = false;
        dst.perm_codes.clear();
    } else if src.guarded {
        dst.explicit_public = false;
        dst.guarded = true;
        if !src.perm_codes.is_empty() {
            dst.perm_codes = src.perm_codes.clone();
        }
    }
}

fn resolve_method_auth(
    m: &ParsedMethod,
    super_methods: &[&ParsedMethod],
    class_auth: &AuthSpec,
) -> EffectiveAuth {
    let mut m_auth = extract_auth_spec(&m.annotations);
    if !m_auth.guarded && !m_auth.explicit_public {
        for sm in super_methods {
            let sa = extract_auth_spec(&sm.annotations);
            if sa.guarded || sa.explicit_public {
                m_auth = sa;
                break;
            }
        }
    }
    if m_auth.explicit_public {
        EffectiveAuth {
            has_auth: false,
            is_public: true,
            perm_codes: BTreeSet::new(),
        }
    } else if m_auth.guarded {
        let mut perms = m_auth.perm_codes;
        if perms.is_empty() {
            perms.extend(class_auth.perm_codes.iter().cloned());
        }
        EffectiveAuth {
            has_auth: true,
            is_public: false,
            perm_codes: perms,
        }
    } else if class_auth.explicit_public {
        EffectiveAuth {
            has_auth: false,
            is_public: true,
            perm_codes: BTreeSet::new(),
        }
    } else if class_auth.guarded {
        EffectiveAuth {
            has_auth: true,
            is_public: false,
            perm_codes: class_auth.perm_codes.clone(),
        }
    } else {
        EffectiveAuth {
            has_auth: false,
            is_public: false,
            perm_codes: BTreeSet::new(),
        }
    }
}

fn merge_auth(dst: &mut AuthSpec, src: &AuthSpec) {
    dst.guarded |= src.guarded;
    dst.explicit_public |= src.explicit_public;
    dst.perm_codes.extend(src.perm_codes.iter().cloned());
}

fn find_overridden_methods<'a>(
    ancestors: &[&'a ParsedType],
    m: &ParsedMethod,
) -> Vec<&'a ParsedMethod> {
    let (mut exact, mut by_name) = (Vec::new(), Vec::new());
    for anc in ancestors {
        for am in &anc.methods {
            if am.name == m.name {
                if am.params.len() == m.params.len() {
                    exact.push(am);
                } else {
                    by_name.push(am);
                }
            }
        }
    }
    if exact.is_empty() {
        by_name
    } else {
        exact
    }
}

fn join_raw_path(prefix: &str, sub: &str) -> String {
    let (p, s) = (
        prefix.trim().trim_end_matches('/'),
        sub.trim().trim_start_matches('/'),
    );
    match (p.is_empty(), s.is_empty()) {
        (true, true) => String::new(),
        (true, false) => format!("/{s}"),
        (false, true) => p.to_string(),
        (false, false) => format!("{p}/{s}"),
    }
}

fn join_canon_path(prefix: &str, sub: &str) -> String {
    let joined = join_raw_path(prefix, sub);
    if joined.is_empty() {
        "/".into()
    } else {
        canonicalize_http_path(&joined)
    }
}
