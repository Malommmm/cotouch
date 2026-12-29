use std::collections::{BTreeSet, HashMap, HashSet};

use serde_json::json;
use tree_sitter::Node;

use super::auth_types::{
    body_sets_allow_any, extract_custom_py_types, parse_fn_params, type_node_id, AuthInfo,
};
use super::decorators::{collect_routers, parse_decorators, RouteSpec, RouterInfo};
use super::models::PyModelIndex;
use super::sa_effects::{
    collect_local_models, collect_test_refs, emit_fn_effects, scan_fn_body, FnEffects,
};
use super::{join_py_path, named_children_vec, node_lines, node_text, PyCollector};
use crate::extractors::canonicalize_http_path;
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

pub(super) fn extract_routes_and_tests(
    root: Node<'_>,
    src: &str,
    rel_path: &str,
    qfile: &str,
    imported_files: &HashMap<String, String>,
    model_idx: &PyModelIndex,
    col: &mut PyCollector,
) {
    let routers = collect_routers(root, src);
    let mod_stem = rel_path
        .replace('\\', "/")
        .rsplit('/')
        .next()
        .unwrap_or(rel_path)
        .trim_end_matches(".py")
        .to_string();
    let mut handler_eps: HashMap<String, Vec<String>> = HashMap::new();
    let mut test_fns: Vec<(String, Node<'_>, (usize, usize))> = Vec::new();

    for ch in named_children_vec(root) {
        let (decs, fn_node) = match ch.kind() {
            "decorated_definition" => {
                let d: Vec<Node<'_>> = named_children_vec(ch)
                    .into_iter()
                    .filter(|n| n.kind() == "decorator")
                    .collect();
                let Some(f) = ch
                    .child_by_field_name("definition")
                    .filter(|n| n.kind() == "function_definition")
                else {
                    continue;
                };
                (d, f)
            }
            "function_definition" => (Vec::new(), ch),
            _ => continue,
        };
        let Some(name_n) = fn_node.child_by_field_name("name") else {
            continue;
        };
        let fn_name = node_text(name_n, src).trim().to_string();
        let lines = node_lines(fn_node);
        let Some(body) = fn_node.child_by_field_name("body") else {
            continue;
        };

        let (route_specs, dec_auth) = parse_decorators(&decs, src);
        let (param_auth, accepts) = parse_fn_params(fn_node, src);
        let body_public = body_sets_allow_any(body, src);
        let (mut fx, mut local_vars, mut skip_ids) =
            (FnEffects::default(), HashMap::new(), HashSet::new());
        collect_local_models(body, src, model_idx, &mut local_vars);
        scan_fn_body(body, src, model_idx, &local_vars, &mut skip_ids, &mut fx);
        let ret_types = fn_node
            .child_by_field_name("return_type")
            .map(|r| extract_custom_py_types(r, src))
            .unwrap_or_default();

        if !route_specs.is_empty() {
            for spec in route_specs {
                emit_route_spec(
                    spec,
                    &routers,
                    &mod_stem,
                    &fn_name,
                    lines,
                    &dec_auth,
                    &param_auth,
                    body_public,
                    &accepts,
                    &ret_types,
                    &fx,
                    model_idx,
                    qfile,
                    &mut handler_eps,
                    col,
                );
            }
        } else if fn_name.starts_with("test_") {
            test_fns.push((fn_name, body, lines));
        } else if !fx.reads.is_empty() || !fx.writes.is_empty() || !fx.enums.is_empty() {
            let fn_id = format!("fn:{qfile}::{fn_name}");
            col.make_node(
                fn_id.clone(),
                qfile,
                NodeKind::Component,
                NodeRole::Service,
                fn_name,
                lines,
                json!({}),
            );
            emit_fn_effects(&fn_id, &fx, qfile, lines.0, col);
        }
    }

    for (tname, body, lines) in test_fns {
        let tid = format!("test:{qfile}::{tname}");
        col.make_node(
            tid.clone(),
            qfile,
            NodeKind::TestCase,
            NodeRole::TestSuite,
            tname,
            lines,
            json!({}),
        );
        let mut refs = BTreeSet::new();
        collect_test_refs(body, src, &mut refs);
        for sym in refs {
            if let Some(tq) = imported_files.get(&sym) {
                if tq != qfile {
                    col.push_edge(
                        &tid,
                        &format!("file:{tq}"),
                        EdgeRelation::TestsTarget,
                        qfile,
                        lines.0,
                        json!({"symbol": sym}),
                    );
                }
            }
            if let Some(eps) = handler_eps.get(&sym) {
                for ep in eps {
                    col.push_edge(
                        &tid,
                        ep,
                        EdgeRelation::TestsTarget,
                        qfile,
                        lines.0,
                        json!({"handler": sym}),
                    );
                }
            }
            if model_idx.known_types.contains(&sym) {
                col.push_edge(
                    &tid,
                    &format!("type:{sym}"),
                    EdgeRelation::TestsTarget,
                    qfile,
                    lines.0,
                    json!({}),
                );
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn emit_route_spec(
    spec: RouteSpec,
    routers: &HashMap<String, RouterInfo>,
    mod_stem: &str,
    fn_name: &str,
    lines: (usize, usize),
    dec_auth: &AuthInfo,
    param_auth: &AuthInfo,
    body_public: bool,
    accepts: &BTreeSet<String>,
    ret_types: &[String],
    fx: &FnEffects,
    model_idx: &PyModelIndex,
    qfile: &str,
    handler_eps: &mut HashMap<String, Vec<String>>,
    col: &mut PyCollector,
) {
    let rinfo = routers.get(&spec.router_var).cloned().unwrap_or_default();
    let mut auth = rinfo.auth.clone();
    auth.apply(&spec.auth);
    auth.apply(dec_auth);
    auth.apply(param_auth);
    if body_public {
        auth.apply(&AuthInfo {
            is_public: true,
            ..Default::default()
        });
    }
    let canon = canonicalize_http_path(&join_py_path(&rinfo.prefix, &spec.sub_path));
    let mut returns = BTreeSet::new();
    for t in spec.response_model.iter().chain(ret_types.iter()) {
        returns.insert(t.clone());
    }
    let ctrl = if spec.router_var.is_empty() {
        mod_stem
    } else {
        &spec.router_var
    };
    for verb in spec.methods {
        let ep_id = format!("api:{verb}:{canon}");
        let perms: Vec<String> = auth.perm_codes.iter().cloned().collect();
        col.make_node(
            ep_id.clone(),
            qfile,
            NodeKind::Endpoint,
            NodeRole::Controller,
            format!("{verb} {canon}"),
            lines,
            json!({
                "method": verb,
                "canonical_path": canon,
                "controller": ctrl,
                "class_prefix": rinfo.prefix,
                "handler": fn_name,
                "has_auth": auth.has_auth,
                "is_public": auth.is_public,
                "perm_codes": perms,
            }),
        );
        for code in &auth.perm_codes {
            let pid = format!("perm:{code}");
            col.make_node(
                pid.clone(),
                qfile,
                NodeKind::PermCode,
                NodeRole::ChannelKey,
                code.clone(),
                lines,
                json!({}),
            );
            col.push_edge(
                &ep_id,
                &pid,
                EdgeRelation::GuardsAuth,
                qfile,
                lines.0,
                json!({}),
            );
        }
        for ty in accepts {
            col.push_edge(
                &ep_id,
                &type_node_id(ty, model_idx),
                EdgeRelation::AcceptsType,
                qfile,
                lines.0,
                json!({}),
            );
        }
        for ty in &returns {
            col.push_edge(
                &ep_id,
                &type_node_id(ty, model_idx),
                EdgeRelation::ReturnsType,
                qfile,
                lines.0,
                json!({}),
            );
        }
        emit_fn_effects(&ep_id, fx, qfile, lines.0, col);
        handler_eps
            .entry(fn_name.to_string())
            .or_default()
            .push(ep_id);
    }
}
