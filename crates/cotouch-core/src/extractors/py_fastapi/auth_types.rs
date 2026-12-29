use std::collections::BTreeSet;

use tree_sitter::Node;

use super::models::PyModelIndex;
use super::{named_children_vec, node_text, unquote_py_string};
use crate::extractors::split_ident_words;

#[derive(Clone, Default)]
pub(super) struct AuthInfo {
    pub(super) has_auth: bool,
    pub(super) is_public: bool,
    pub(super) perm_codes: BTreeSet<String>,
}

impl AuthInfo {
    pub(super) fn apply(&mut self, other: &AuthInfo) {
        if other.is_public {
            self.is_public = true;
            self.has_auth = false;
            self.perm_codes.clear();
        } else if other.has_auth {
            self.has_auth = true;
            self.is_public = false;
            self.perm_codes.extend(other.perm_codes.iter().cloned());
        } else {
            self.perm_codes.extend(other.perm_codes.iter().cloned());
        }
    }
}

const IGNORED_DEP_FNS: &[&str] = &[
    "get_db",
    "get_session",
    "get_async_session",
    "get_db_session",
    "get_engine",
    "get_redis",
    "get_cache",
    "get_settings",
    "get_config",
    "get_logger",
    "get_http_client",
];

const IGNORED_PY_TYPES: &[&str] = &[
    "str",
    "int",
    "float",
    "bool",
    "bytes",
    "dict",
    "Dict",
    "list",
    "List",
    "set",
    "Set",
    "tuple",
    "Tuple",
    "Any",
    "None",
    "object",
    "UUID",
    "datetime",
    "date",
    "time",
    "Decimal",
    "Request",
    "Response",
    "JSONResponse",
    "StreamingResponse",
    "HTMLResponse",
    "PlainTextResponse",
    "Session",
    "AsyncSession",
    "BackgroundTasks",
    "WebSocket",
    "HTTPConnection",
    "UploadFile",
    "Annotated",
    "Optional",
    "Union",
    "Sequence",
    "Iterable",
    "Mapping",
    "Callable",
    "Page",
];

pub(super) fn parse_fn_params(fn_node: Node<'_>, src: &str) -> (AuthInfo, BTreeSet<String>) {
    let (mut auth, mut accepts) = (AuthInfo::default(), BTreeSet::new());
    let Some(params) = fn_node.child_by_field_name("parameters") else {
        return (auth, accepts);
    };
    for p in named_children_vec(params) {
        let name = p
            .child_by_field_name("name")
            .map(|n| node_text(n, src).trim())
            .unwrap_or("");
        if matches!(name, "self" | "cls") {
            continue;
        }
        let val_node = p.child_by_field_name("value");
        let ty_node = p.child_by_field_name("type");
        let is_dep = val_node.is_some_and(|v| is_dep_or_security_expr(v, src))
            || ty_node.is_some_and(|t| is_dep_or_security_expr(t, src));
        if let Some(val) = val_node {
            auth.apply(&scan_dep_auth(val, src));
        }
        if let Some(ty) = ty_node {
            auth.apply(&scan_dep_auth(ty, src));
            if !is_dep {
                for c in extract_custom_py_types(ty, src) {
                    accepts.insert(c);
                }
            }
        }
    }
    (auth, accepts)
}

fn is_dep_or_security_expr(node: Node<'_>, src: &str) -> bool {
    if node.kind() == "call" {
        let fname = node
            .child_by_field_name("function")
            .map(|f| node_text(f, src).rsplit('.').next().unwrap_or("").trim())
            .unwrap_or("");
        if matches!(fname, "Depends" | "Security") {
            return true;
        }
    }
    named_children_vec(node)
        .into_iter()
        .any(|ch| is_dep_or_security_expr(ch, src))
}

pub(super) fn scan_dep_auth(node: Node<'_>, src: &str) -> AuthInfo {
    let mut auth = AuthInfo::default();
    if node.kind() == "call" {
        let fname = node
            .child_by_field_name("function")
            .map(|f| node_text(f, src).rsplit('.').next().unwrap_or("").trim())
            .unwrap_or("");
        let args = node
            .child_by_field_name("arguments")
            .map(named_children_vec)
            .unwrap_or_default();
        if fname == "Security" {
            let mut sa = AuthInfo {
                has_auth: true,
                ..Default::default()
            };
            for a in &args {
                if a.kind() == "keyword_argument"
                    && a.child_by_field_name("name")
                        .map(|n| node_text(n, src).trim())
                        == Some("scopes")
                {
                    if let Some(v) = a.child_by_field_name("value") {
                        extract_string_literals(v, src, &mut sa.perm_codes);
                    }
                }
            }
            auth.apply(&sa);
            return auth;
        }
        if fname == "Depends" {
            if let Some(first) = args.first() {
                let lower = node_text(*first, src).trim().to_ascii_lowercase();
                if lower.contains("allowany") || lower.contains("allow_any") || lower == "public" {
                    auth.apply(&AuthInfo {
                        is_public: true,
                        ..Default::default()
                    });
                } else if !IGNORED_DEP_FNS.contains(&lower.as_str())
                    && is_auth_dep_name(node_text(*first, src))
                {
                    let mut da = AuthInfo {
                        has_auth: true,
                        ..Default::default()
                    };
                    if first.kind() == "call" {
                        if let Some(inner_args) = first.child_by_field_name("arguments") {
                            extract_string_literals(inner_args, src, &mut da.perm_codes);
                        }
                    }
                    auth.apply(&da);
                }
            }
            return auth;
        }
    } else if node.kind() == "identifier" {
        let lower = node_text(node, src).trim().to_ascii_lowercase();
        if matches!(lower.as_str(), "allowany" | "allow_any") {
            auth.apply(&AuthInfo {
                is_public: true,
                ..Default::default()
            });
        }
    }
    for ch in named_children_vec(node) {
        auth.apply(&scan_dep_auth(ch, src));
    }
    auth
}

fn is_auth_dep_name(raw: &str) -> bool {
    const AUTH_WORDS: &[&str] = &[
        "auth",
        "authn",
        "authz",
        "oauth",
        "oauth2",
        "bearer",
        "admin",
        "user",
        "perm",
        "permission",
        "role",
        "roles",
        "token",
        "jwt",
        "login",
        "require",
        "verify",
        "guard",
        "security",
        "principal",
    ];
    split_ident_words(raw)
        .iter()
        .any(|w| AUTH_WORDS.contains(&w.as_str()))
}

pub(super) fn body_sets_allow_any(body: Node<'_>, src: &str) -> bool {
    for stmt in named_children_vec(body) {
        if stmt.kind() != "expression_statement" {
            continue;
        }
        let Some(assign) = named_children_vec(stmt)
            .into_iter()
            .next()
            .filter(|n| n.kind() == "assignment")
        else {
            continue;
        };
        let (Some(lhs), Some(rhs)) = (
            assign.child_by_field_name("left"),
            assign.child_by_field_name("right"),
        ) else {
            continue;
        };
        if node_text(lhs, src).trim() == "permission_classes"
            && named_children_vec(rhs)
                .iter()
                .any(|el| matches!(node_text(*el, src).trim(), "AllowAny" | "allow_any"))
        {
            return true;
        }
    }
    false
}

pub(super) fn extract_custom_py_types(node: Node<'_>, src: &str) -> Vec<String> {
    let mut out = Vec::new();
    match node.kind() {
        "identifier" => {
            let s = node_text(node, src).trim();
            if !s.is_empty()
                && !IGNORED_PY_TYPES.contains(&s)
                && s.chars().next().is_some_and(|c| c.is_ascii_uppercase())
            {
                out.push(s.to_string());
            }
        }
        "subscript" => {
            let base = node
                .child_by_field_name("value")
                .map(|v| node_text(v, src).rsplit('.').next().unwrap_or("").trim())
                .unwrap_or("");
            let subs: Vec<Node<'_>> = node
                .children_by_field_name("subscript", &mut node.walk())
                .collect();
            if base == "Annotated" {
                if let Some(first) = subs.first() {
                    out.extend(extract_custom_py_types(*first, src));
                }
            } else {
                for s in subs {
                    out.extend(extract_custom_py_types(s, src));
                }
            }
        }
        "binary_operator" | "tuple" | "list" | "type" => {
            for ch in named_children_vec(node) {
                out.extend(extract_custom_py_types(ch, src));
            }
        }
        _ => {}
    }
    out
}

pub(super) fn type_node_id(name: &str, model_idx: &PyModelIndex) -> String {
    if model_idx.enums.contains(name) {
        format!("enum:{name}")
    } else if let Some(canon) = model_idx.enum_aliases.get(name) {
        format!("enum:{canon}")
    } else {
        format!("type:{name}")
    }
}

pub(super) fn extract_string_literals(node: Node<'_>, src: &str, out: &mut BTreeSet<String>) {
    if node.kind() == "string" {
        if let Some(s) = unquote_py_string(node_text(node, src)) {
            if !s.is_empty() {
                out.insert(s);
            }
        }
        return;
    }
    for ch in named_children_vec(node) {
        extract_string_literals(ch, src, out);
    }
}
