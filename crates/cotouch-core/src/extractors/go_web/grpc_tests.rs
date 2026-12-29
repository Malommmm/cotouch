use std::collections::{BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::Path;

use serde_json::json;
use tree_sitter::Node;

use super::gorm_effects::{collect_local_var_types, emit_effects, scan_body_effects, BodyEffects};
use super::routes::scan_routes_and_grpc;
use super::structs::extract_receiver_type;
use super::{named_children_vec, node_lines, node_text, simple_go_type, GoCollector};
use crate::extractors::{normalize_disk_path, read_lossy, rel_under_root, RepoContext};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

struct FuncRecord<'a> {
    name: String,
    recv_type: Option<String>,
    params: Vec<(String, String)>,
    return_types: Vec<String>,
    lines: (usize, usize),
    body: Option<Node<'a>>,
    is_test: bool,
}

#[allow(clippy::too_many_arguments)]
pub(super) fn extract_all(
    root: Node<'_>,
    src: &str,
    ctx: &RepoContext<'_>,
    rel_path: &str,
    qfile: &str,
    table_names: &HashMap<String, String>,
    known_structs: &HashSet<String>,
    col: &mut GoCollector,
) {
    let funcs = collect_funcs(root, src, rel_path);
    let mut handler_eps: HashMap<String, Vec<String>> = HashMap::new();
    let mut grpc_regs: Vec<(String, String, usize)> = Vec::new();
    let mut sibling_symbols: Option<HashMap<String, Vec<String>>> = None;

    for f in &funcs {
        let Some(body) = f.body else { continue };
        let mut local_vars = seed_param_vars(&f.params);
        collect_local_var_types(body, src, &mut local_vars);
        let mut groups = HashMap::new();
        scan_routes_and_grpc(
            body,
            src,
            qfile,
            &mut groups,
            &local_vars,
            table_names,
            known_structs,
            &mut handler_eps,
            &mut grpc_regs,
            col,
        );
    }

    for f in &funcs {
        let Some(body) = f.body else { continue };
        let mut local_vars = seed_param_vars(&f.params);
        collect_local_var_types(body, src, &mut local_vars);
        let (mut fx, mut skip_ids) = (BodyEffects::default(), HashSet::new());
        scan_body_effects(
            body,
            src,
            &local_vars,
            table_names,
            known_structs,
            &mut skip_ids,
            &mut fx,
        );
        attach_func_effects(f, &fx, &handler_eps, qfile, col);
        if f.is_test {
            let sibs =
                sibling_symbols.get_or_insert_with(|| scan_sibling_go_symbols(ctx, rel_path));
            emit_test_case(f, &fx, known_structs, &handler_eps, sibs, qfile, col);
        }
    }

    for (svc, impl_name, line) in grpc_regs {
        let src_id = format!("type:{impl_name}");
        let mut matched = false;
        for f in &funcs {
            if f.recv_type.as_deref() == Some(impl_name.as_str()) && is_grpc_rpc_method(f) {
                matched = true;
                col.push_edge(
                    &src_id,
                    &format!("api:GRPC:/{svc}/{}", f.name),
                    EdgeRelation::ImplementsGrpc,
                    qfile,
                    line,
                    json!({"service": svc, "rpc": f.name}),
                );
            }
        }
        if !matched {
            col.push_edge(
                &src_id,
                &format!("iface:{svc}"),
                EdgeRelation::ImplementsGrpc,
                qfile,
                line,
                json!({"service": svc}),
            );
        }
    }
}

fn seed_param_vars(params: &[(String, String)]) -> HashMap<String, String> {
    let mut vars = HashMap::new();
    for (pname, ptype) in params {
        if !pname.is_empty() && !ptype.is_empty() {
            vars.insert(pname.clone(), ptype.clone());
        }
    }
    vars
}

fn attach_func_effects(
    f: &FuncRecord<'_>,
    fx: &BodyEffects,
    handler_eps: &HashMap<String, Vec<String>>,
    qfile: &str,
    col: &mut GoCollector,
) {
    let matching_eps = resolve_handler_endpoints(f, handler_eps);
    if !matching_eps.is_empty() {
        for ep in &matching_eps {
            emit_effects(ep, fx, qfile, f.lines.0, col);
        }
    } else if !fx.reads.is_empty()
        || !fx.writes.is_empty()
        || !fx.accepts.is_empty()
        || !fx.returns.is_empty()
    {
        let label = match &f.recv_type {
            Some(r) => format!("{r}.{}", f.name),
            None => f.name.clone(),
        };
        let fn_id = format!("fn:{qfile}::{label}");
        col.make_node(
            fn_id.clone(),
            qfile,
            NodeKind::Component,
            NodeRole::Service,
            label,
            f.lines,
            json!({}),
        );
        emit_effects(&fn_id, fx, qfile, f.lines.0, col);
    }
}

fn emit_test_case(
    f: &FuncRecord<'_>,
    fx: &BodyEffects,
    known_structs: &HashSet<String>,
    handler_eps: &HashMap<String, Vec<String>>,
    sibs: &HashMap<String, Vec<String>>,
    qfile: &str,
    col: &mut GoCollector,
) {
    let tid = format!("test:{qfile}::{}", f.name);
    col.make_node(
        tid.clone(),
        qfile,
        NodeKind::TestCase,
        NodeRole::TestSuite,
        f.name.clone(),
        f.lines,
        json!({}),
    );
    for ty in &fx.type_refs {
        if known_structs.contains(ty) {
            col.push_edge(
                &tid,
                &format!("type:{ty}"),
                EdgeRelation::TestsTarget,
                qfile,
                f.lines.0,
                json!({}),
            );
        }
    }
    for callee in &fx.callees {
        if let Some(eps) = handler_eps.get(callee) {
            for ep in eps {
                col.push_edge(
                    &tid,
                    ep,
                    EdgeRelation::TestsTarget,
                    qfile,
                    f.lines.0,
                    json!({"handler": callee}),
                );
            }
        }
    }
    for sym in fx.type_refs.iter().chain(fx.callees.iter()) {
        if let Some(files) = sibs.get(sym) {
            for tq in files {
                if tq != qfile {
                    col.push_edge(
                        &tid,
                        &format!("file:{tq}"),
                        EdgeRelation::TestsTarget,
                        qfile,
                        f.lines.0,
                        json!({"symbol": sym}),
                    );
                }
            }
        }
    }
}

fn resolve_handler_endpoints(
    f: &FuncRecord<'_>,
    handler_eps: &HashMap<String, Vec<String>>,
) -> Vec<String> {
    let mut out = BTreeSet::new();
    if let Some(recv) = &f.recv_type {
        if let Some(eps) = handler_eps.get(&format!("{recv}.{}", f.name)) {
            out.extend(eps.iter().cloned());
        }
    }
    if out.is_empty() {
        if let Some(eps) = handler_eps.get(&f.name) {
            out.extend(eps.iter().cloned());
        }
    }
    out.into_iter().collect()
}

fn is_grpc_rpc_method(f: &FuncRecord<'_>) -> bool {
    !f.name.starts_with("mustEmbedUnimplemented")
        && f.params.iter().any(|(_, t)| t == "Context")
        && f.return_types.iter().any(|t| t == "error")
}

fn collect_funcs<'a>(root: Node<'a>, src: &'a str, rel_path: &str) -> Vec<FuncRecord<'a>> {
    let is_test_file = rel_path.to_ascii_lowercase().ends_with("_test.go");
    let mut out = Vec::new();
    for ch in named_children_vec(root) {
        if !matches!(ch.kind(), "function_declaration" | "method_declaration") {
            continue;
        }
        let Some(name_n) = ch.child_by_field_name("name") else {
            continue;
        };
        let name = node_text(name_n, src).trim().to_string();
        let recv_type = ch
            .child_by_field_name("receiver")
            .and_then(|r| extract_receiver_type(r, src));
        let params = ch
            .child_by_field_name("parameters")
            .map(|p| parse_go_params(p, src))
            .unwrap_or_default();
        let return_types = ch
            .child_by_field_name("result")
            .map(|r| parse_go_returns(r, src))
            .unwrap_or_default();
        let is_test = recv_type.is_none()
            && name.starts_with("Test")
            && (is_test_file || params.iter().any(|(_, t)| t == "T"));
        out.push(FuncRecord {
            name,
            recv_type,
            params,
            return_types,
            lines: node_lines(ch),
            body: ch.child_by_field_name("body"),
            is_test,
        });
    }
    out
}

fn parse_go_params(list: Node<'_>, src: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for p in named_children_vec(list) {
        if p.kind() != "parameter_declaration" {
            continue;
        }
        let ty = p
            .child_by_field_name("type")
            .and_then(|t| simple_go_type(t, src))
            .unwrap_or_default();
        let mut nc = p.walk();
        let names: Vec<String> = p
            .children_by_field_name("name", &mut nc)
            .map(|n| node_text(n, src).trim().to_string())
            .collect();
        if names.is_empty() {
            out.push((String::new(), ty));
        } else {
            for n in names {
                out.push((n, ty.clone()));
            }
        }
    }
    out
}

fn parse_go_returns(res: Node<'_>, src: &str) -> Vec<String> {
    if res.kind() == "parameter_list" {
        parse_go_params(res, src)
            .into_iter()
            .map(|(_, t)| t)
            .collect()
    } else {
        simple_go_type(res, src).into_iter().collect()
    }
}

fn scan_sibling_go_symbols(ctx: &RepoContext<'_>, rel_path: &str) -> HashMap<String, Vec<String>> {
    let mut map: HashMap<String, Vec<String>> = HashMap::new();
    let norm_root = normalize_disk_path(ctx.repo_root);
    let Some(parent) = norm_root.join(rel_path).parent().map(Path::to_path_buf) else {
        return map;
    };
    if !parent.starts_with(&norm_root) {
        return map;
    }
    let Ok(entries) = fs::read_dir(parent) else {
        return map;
    };
    for entry in entries.flatten() {
        let p = entry.path();
        if !p.is_file() || !p.extension().is_some_and(|e| e.eq_ignore_ascii_case("go")) {
            continue;
        }
        let Some(sib_rel) = rel_under_root(&normalize_disk_path(&p), &norm_root) else {
            continue;
        };
        if sib_rel == rel_path.replace('\\', "/")
            || sib_rel.to_ascii_lowercase().ends_with("_test.go")
        {
            continue;
        }
        let Some(text) = read_lossy(&p) else {
            continue;
        };
        let qsib = ctx.qualify_file(&sib_rel);
        for line in text.lines() {
            let t = line.trim();
            if let Some(rest) = t.strip_prefix("type ") {
                let name: String = rest
                    .trim_start()
                    .chars()
                    .take_while(|c| c.is_ascii_alphanumeric() || *c == '_')
                    .collect();
                if !name.is_empty() {
                    map.entry(name).or_default().push(qsib.clone());
                }
            } else if let Some(rest) = t.strip_prefix("func ") {
                let after = if rest.starts_with('(') {
                    rest.split_once(')').map_or("", |(_, r)| r.trim_start())
                } else {
                    rest
                };
                if let Some(name) = after
                    .split('(')
                    .next()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                {
                    map.entry(name.to_string()).or_default().push(qsib.clone());
                }
            }
        }
    }
    map
}
