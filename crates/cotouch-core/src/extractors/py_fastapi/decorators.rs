use std::collections::{BTreeSet, HashMap, HashSet};

use tree_sitter::Node;

use super::auth_types::{
    extract_custom_py_types, extract_string_literals, scan_dep_auth, AuthInfo,
};
use super::{join_py_path, named_children_vec, node_text, unquote_py_string};

#[derive(Clone, Default)]
pub(super) struct RouterInfo {
    pub(super) prefix: String,
    pub(super) auth: AuthInfo,
}

pub(super) struct RouteSpec {
    pub(super) router_var: String,
    pub(super) methods: Vec<String>,
    pub(super) sub_path: String,
    pub(super) response_model: Vec<String>,
    pub(super) auth: AuthInfo,
}

pub(super) fn parse_decorators(decs: &[Node<'_>], src: &str) -> (Vec<RouteSpec>, AuthInfo) {
    let (mut specs, mut auth) = (Vec::new(), AuthInfo::default());
    for dec in decs {
        let Some(expr) = named_children_vec(*dec).into_iter().next() else {
            continue;
        };
        let (target, args) = if expr.kind() == "call" {
            (
                expr.child_by_field_name("function"),
                expr.child_by_field_name("arguments")
                    .map(named_children_vec)
                    .unwrap_or_default(),
            )
        } else {
            (Some(expr), Vec::new())
        };
        let Some(target) = target else { continue };
        if target.kind() == "attribute" {
            let obj = target
                .child_by_field_name("object")
                .map(|o| node_text(o, src).trim().to_string())
                .unwrap_or_default();
            let attr = target
                .child_by_field_name("attribute")
                .map(|a| node_text(a, src).trim().to_string())
                .unwrap_or_default();
            let methods = match attr.as_str() {
                "get" | "post" | "put" | "delete" | "patch" | "head" | "options" => {
                    vec![attr.to_ascii_uppercase()]
                }
                "route" | "api_route" => extract_methods_kwarg(&args, src),
                _ => Vec::new(),
            };
            if !methods.is_empty() {
                let sub_path = args
                    .first()
                    .and_then(|a| unquote_py_string(node_text(*a, src)))
                    .unwrap_or_else(|| "/".into());
                let (mut resp_model, mut r_auth) = (Vec::new(), AuthInfo::default());
                for a in &args {
                    if a.kind() != "keyword_argument" {
                        continue;
                    }
                    let k = a
                        .child_by_field_name("name")
                        .map(|n| node_text(n, src).trim())
                        .unwrap_or("");
                    if let Some(v) = a.child_by_field_name("value") {
                        if k == "response_model" {
                            resp_model = extract_custom_py_types(v, src);
                        } else if matches!(k, "dependencies" | "permission_classes") {
                            r_auth.apply(&scan_dep_auth(v, src));
                        }
                    }
                }
                specs.push(RouteSpec {
                    router_var: obj,
                    methods,
                    sub_path,
                    response_model: resp_model,
                    auth: r_auth,
                });
                continue;
            }
        }
        let dname = node_text(target, src)
            .rsplit('.')
            .next()
            .unwrap_or("")
            .to_ascii_lowercase();
        if matches!(
            dname.as_str(),
            "public" | "allow_any" | "allowany" | "anonymous" | "no_auth"
        ) {
            auth.apply(&AuthInfo {
                is_public: true,
                ..Default::default()
            });
        } else if matches!(
            dname.as_str(),
            "login_required"
                | "requires_auth"
                | "auth_required"
                | "permission_required"
                | "require_permission"
                | "roles_required"
        ) {
            let mut d_auth = AuthInfo {
                has_auth: true,
                ..Default::default()
            };
            for a in &args {
                extract_string_literals(*a, src, &mut d_auth.perm_codes);
            }
            auth.apply(&d_auth);
        }
    }
    (specs, auth)
}

fn extract_methods_kwarg(args: &[Node<'_>], src: &str) -> Vec<String> {
    for a in args {
        if a.kind() == "keyword_argument"
            && a.child_by_field_name("name")
                .map(|n| node_text(n, src).trim())
                == Some("methods")
        {
            if let Some(v) = a.child_by_field_name("value") {
                let mut set = BTreeSet::new();
                extract_string_literals(v, src, &mut set);
                if !set.is_empty() {
                    return set.into_iter().map(|s| s.to_ascii_uppercase()).collect();
                }
            }
        }
    }
    vec!["GET".into()]
}

pub(super) fn collect_routers(root: Node<'_>, src: &str) -> HashMap<String, RouterInfo> {
    let mut routers: HashMap<String, RouterInfo> = HashMap::new();
    let mut includes: Vec<(String, String, String, AuthInfo)> = Vec::new();
    for ch in named_children_vec(root) {
        if ch.kind() != "expression_statement" {
            continue;
        }
        let Some(expr) = named_children_vec(ch).into_iter().next() else {
            continue;
        };
        if expr.kind() == "assignment" {
            let (Some(lhs), Some(rhs)) = (
                expr.child_by_field_name("left"),
                expr.child_by_field_name("right"),
            ) else {
                continue;
            };
            if rhs.kind() != "call" {
                continue;
            }
            let fname = rhs
                .child_by_field_name("function")
                .map(|f| node_text(f, src).rsplit('.').next().unwrap_or("").trim())
                .unwrap_or("");
            if !matches!(fname, "APIRouter" | "Blueprint" | "FastAPI" | "Flask") {
                continue;
            }
            let mut info = RouterInfo::default();
            if let Some(args) = rhs.child_by_field_name("arguments") {
                for a in named_children_vec(args) {
                    if a.kind() != "keyword_argument" {
                        continue;
                    }
                    let k = a
                        .child_by_field_name("name")
                        .map(|n| node_text(n, src).trim())
                        .unwrap_or("");
                    let v = a.child_by_field_name("value");
                    if matches!(k, "prefix" | "url_prefix") {
                        if let Some(s) = v.and_then(|v| unquote_py_string(node_text(v, src))) {
                            info.prefix = s;
                        }
                    } else if k == "dependencies" {
                        if let Some(val) = v {
                            info.auth.apply(&scan_dep_auth(val, src));
                        }
                    }
                }
            }
            routers.insert(node_text(lhs, src).trim().to_string(), info);
        } else if expr.kind() == "call" {
            let Some(f) = expr
                .child_by_field_name("function")
                .filter(|n| n.kind() == "attribute")
            else {
                continue;
            };
            if f.child_by_field_name("attribute")
                .map(|a| node_text(a, src).trim())
                != Some("include_router")
            {
                continue;
            }
            let Some(args) = expr.child_by_field_name("arguments") else {
                continue;
            };
            let items = named_children_vec(args);
            let Some(target) = items.first().map(|a| node_text(*a, src).trim().to_string()) else {
                continue;
            };
            let (mut inc_pref, mut inc_auth) = (String::new(), AuthInfo::default());
            for a in &items[1..] {
                if a.kind() != "keyword_argument" {
                    continue;
                }
                let k = a
                    .child_by_field_name("name")
                    .map(|n| node_text(n, src).trim())
                    .unwrap_or("");
                let v = a.child_by_field_name("value");
                if k == "prefix" {
                    if let Some(s) = v.and_then(|v| unquote_py_string(node_text(v, src))) {
                        inc_pref = s;
                    }
                } else if k == "dependencies" {
                    if let Some(val) = v {
                        inc_auth.apply(&scan_dep_auth(val, src));
                    }
                }
            }
            let parent = f
                .child_by_field_name("object")
                .map(|o| node_text(o, src).trim().to_string())
                .unwrap_or_default();
            includes.push((parent, target, inc_pref, inc_auth));
        }
    }
    let own_snap = routers.clone();
    let parent_of: HashMap<&str, (&str, &str, &AuthInfo)> = includes
        .iter()
        .map(|(p, t, pref, auth)| (t.as_str(), (p.as_str(), pref.as_str(), auth)))
        .collect();
    for (name, info) in routers.iter_mut() {
        let (mut chain, mut auths) = (Vec::new(), Vec::new());
        let (mut cur, mut seen) = (name.as_str(), HashSet::new());
        while seen.insert(cur) {
            let Some(&(p, pref, auth)) = parent_of.get(cur) else {
                break;
            };
            chain.push(pref);
            auths.push(auth);
            if let Some(op) = own_snap.get(p) {
                chain.push(op.prefix.as_str());
                auths.push(&op.auth);
            }
            cur = p;
        }
        let mut eff = chain.into_iter().rev().fold(String::new(), |acc, s| {
            if s.is_empty() {
                acc
            } else {
                join_py_path(&acc, s)
            }
        });
        let mut eff_auth = AuthInfo::default();
        for a in auths.into_iter().rev() {
            eff_auth.apply(a);
        }
        if let Some(own) = own_snap.get(name) {
            if !own.prefix.is_empty() {
                eff = join_py_path(&eff, &own.prefix);
            }
            eff_auth.apply(&own.auth);
        }
        info.prefix = eff;
        info.auth = eff_auth;
    }
    routers
}
