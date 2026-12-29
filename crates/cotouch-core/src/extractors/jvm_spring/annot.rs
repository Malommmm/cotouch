use std::collections::{BTreeSet, HashMap};

use crate::extractors::jvm_model::{ann_body, annotation_simple_name, split_top_level_args};

#[path = "annot_channels.rs"]
mod channels;
pub(super) use channels::{extract_channel_anns, sanitize_sql, split_top_level_plus};

#[derive(Debug, Clone, Default)]
pub(super) struct AuthSpec {
    pub guarded: bool,
    pub explicit_public: bool,
    pub perm_codes: BTreeSet<String>,
}

pub(super) fn is_controller_ann(simple: &str) -> bool {
    matches!(simple, "RestController" | "Controller")
}

pub(super) fn is_aspect_ann(simple: &str) -> bool {
    simple == "Aspect"
}

pub(super) fn is_spring_bean_ann(simple: &str) -> bool {
    matches!(
        simple,
        "Service" | "Component" | "Controller" | "RestController" | "Repository"
    )
}

pub(super) fn is_deferred_ann(simple: &str) -> bool {
    matches!(
        simple,
        "Scheduled" | "XxlJob" | "Async" | "TransactionalEventListener"
    )
}

pub(super) fn is_job_consumer_ann(simple: &str) -> bool {
    matches!(
        simple,
        "Scheduled"
            | "XxlJob"
            | "RabbitListener"
            | "KafkaListener"
            | "RocketMQMessageListener"
            | "Async"
            | "TransactionalEventListener"
            | "EventListener"
    )
}

pub(super) fn self_inv_annotation(ann_names: &[String]) -> Option<String> {
    ann_names
        .iter()
        .find(|a| {
            matches!(
                a.as_str(),
                "Transactional" | "Async" | "Cacheable" | "CacheEvict" | "CachePut" | "Retryable"
            )
        })
        .cloned()
}

pub(super) fn is_test_ann(simple: &str) -> bool {
    matches!(simple, "Test" | "ParameterizedTest" | "RepeatedTest")
}

pub(super) fn extract_inline_sql_ann(raw: &str) -> Option<String> {
    let simple = annotation_simple_name(raw);
    if !matches!(simple.as_str(), "Select" | "Update" | "Insert" | "Delete") {
        return None;
    }
    let vals = extract_string_values(raw, &["value"], true, &HashMap::new());
    (!vals.is_empty()).then(|| vals.join(" "))
}

pub(super) fn unquote_jvm_literal(val: &str) -> Option<String> {
    let s = val.trim();
    if s.len() >= 6 && s.starts_with("\"\"\"") && s.ends_with("\"\"\"") {
        let inner = &s[3..s.len() - 3];
        if !inner.contains("\"\"\"") {
            return Some(inner.to_string());
        }
    }
    if s.len() >= 2 && s.starts_with('"') && s.ends_with('"') && is_single_quoted_literal(s, '"') {
        return Some(s[1..s.len() - 1].replace("\\\"", "\""));
    }
    if s.len() >= 2 && s.starts_with('\'') && s.ends_with('\'') && is_single_quoted_literal(s, '\'')
    {
        return Some(s[1..s.len() - 1].replace("\\'", "'"));
    }
    None
}

fn is_single_quoted_literal(s: &str, quote: char) -> bool {
    let mut escaped = false;
    let mut iter = s.char_indices().skip(1);
    while let Some((idx, ch)) = iter.next() {
        if escaped {
            escaped = false;
        } else if ch == '\\' {
            escaped = true;
        } else if ch == quote {
            return idx + ch.len_utf8() == s.len();
        }
    }
    false
}

pub(super) fn resolve_str_expr(expr: &str, consts: &HashMap<String, String>) -> Option<String> {
    let t = expr.trim();
    if let Some(lit) = unquote_jvm_literal(t) {
        return Some(lit);
    }
    if let Some(c) = consts.get(t) {
        return Some(c.clone());
    }
    if let Some(last) = t.rsplit('.').next() {
        if let Some(c) = consts.get(last.trim()) {
            return Some(c.clone());
        }
    }
    if t.contains('+') {
        let parts = split_top_level_plus(t);
        if parts.len() <= 1 {
            return None;
        }
        let mut out = String::new();
        let mut any = false;
        for part in parts {
            if part == t {
                return None;
            }
            if let Some(v) = resolve_str_expr(&part, consts) {
                out.push_str(&v);
                any = true;
            } else {
                break;
            }
        }
        return any.then_some(out);
    }
    None
}

pub(super) fn extract_string_values(
    raw: &str,
    keys: &[&str],
    positional: bool,
    consts: &HashMap<String, String>,
) -> Vec<String> {
    let Some(body) = ann_body(raw) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for (idx, part) in split_top_level_args(body).into_iter().enumerate() {
        let p = part.trim();
        let rhs = if let Some((k, v)) = split_named_arg(p) {
            keys.contains(&k).then_some(v)
        } else if positional && idx == 0 {
            Some(p)
        } else {
            None
        };
        if let Some(val) = rhs {
            extract_values_from_rhs(val, consts, &mut out);
        }
    }
    out
}

fn split_named_arg(p: &str) -> Option<(&str, &str)> {
    let (mut in_q, mut prev) = (None::<char>, '\0');
    for (i, c) in p.char_indices() {
        match in_q {
            Some(q) if c == q && prev != '\\' => in_q = None,
            Some(_) => {}
            None if c == '"' || c == '\'' => in_q = Some(c),
            None if c == '=' => {
                let (k, v) = (p[..i].trim(), p[i + 1..].trim());
                return (!k.is_empty() && k.chars().all(|ch| ch.is_alphanumeric() || ch == '_'))
                    .then_some((k, v));
            }
            None => {}
        }
        prev = c;
    }
    None
}

fn extract_values_from_rhs(val: &str, consts: &HashMap<String, String>, out: &mut Vec<String>) {
    let v = val.trim();
    let inner = if v.starts_with('{') && v.ends_with('}') {
        Some(&v[1..v.len() - 1])
    } else if v.starts_with('[') && v.ends_with(']') {
        Some(&v[1..v.len() - 1])
    } else {
        v.strip_prefix("arrayOf(").and_then(|s| s.strip_suffix(')'))
    };
    if let Some(items) = inner {
        for item in split_top_level_args(items) {
            if let Some(s) = resolve_str_expr(&item, consts) {
                out.push(s);
            } else if let Some(q_body) = ann_body(&item) {
                out.extend(extract_string_values(
                    &format!("@Q({q_body})"),
                    &["name", "value"],
                    true,
                    consts,
                ));
            }
        }
    } else if let Some(s) = resolve_str_expr(v, consts) {
        out.push(s);
    }
}

pub(super) fn extract_class_request_paths(annotations: &[String]) -> Vec<String> {
    let mut out = Vec::new();
    for raw in annotations {
        if annotation_simple_name(raw) == "RequestMapping" {
            let paths = extract_string_values(raw, &["value", "path"], true, &HashMap::new());
            if paths.is_empty() {
                out.push(String::new());
            } else {
                out.extend(paths);
            }
        }
    }
    out
}

pub(super) fn extract_method_routes(annotations: &[String]) -> Vec<(Option<String>, String)> {
    let mut out = Vec::new();
    for raw in annotations {
        let fixed_verb = match annotation_simple_name(raw).as_str() {
            "GetMapping" => Some("GET"),
            "PostMapping" => Some("POST"),
            "PutMapping" => Some("PUT"),
            "DeleteMapping" => Some("DELETE"),
            "PatchMapping" => Some("PATCH"),
            "RequestMapping" => None,
            _ => continue,
        };
        let ps = extract_string_values(raw, &["value", "path"], true, &HashMap::new());
        let paths = if ps.is_empty() {
            vec![String::new()]
        } else {
            ps
        };
        if let Some(v) = fixed_verb {
            out.extend(paths.into_iter().map(|p| (Some(v.to_string()), p)));
        } else {
            let methods = extract_request_methods(raw);
            if methods.is_empty() {
                out.extend(paths.into_iter().map(|p| (None, p)));
            } else {
                for m in &methods {
                    out.extend(paths.iter().map(|p| (Some(m.clone()), p.clone())));
                }
            }
        }
    }
    out
}

fn extract_request_methods(raw: &str) -> Vec<String> {
    let Some(body) = ann_body(raw) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for part in split_top_level_args(body) {
        let Some((k, v)) = split_named_arg(part.trim()) else {
            continue;
        };
        if k != "method" {
            continue;
        }
        let inner = v
            .trim_start_matches(['{', '['])
            .trim_end_matches(['}', ']']);
        for tok in inner.split(',') {
            if let Some(m) = tok.trim().rsplit('.').next() {
                let up = m.trim().to_ascii_uppercase();
                if matches!(
                    up.as_str(),
                    "GET" | "POST" | "PUT" | "DELETE" | "PATCH" | "HEAD" | "OPTIONS"
                ) {
                    out.push(up);
                }
            }
        }
    }
    out
}

pub(super) fn extract_auth_spec(annotations: &[String]) -> AuthSpec {
    let mut spec = AuthSpec::default();
    for raw in annotations {
        match annotation_simple_name(raw).as_str() {
            "PermitAll" | "Anonymous" | "SaIgnore" | "AllowAnonymous" | "Public" => {
                spec.explicit_public = true;
            }
            "PreAuthorize" => {
                spec.guarded = true;
                for s in extract_string_values(raw, &["value"], true, &HashMap::new()) {
                    extract_preauthorize_perms(&s, &mut spec.perm_codes);
                }
            }
            "SaCheckPermission"
            | "SaCheckRole"
            | "RequiresPermissions"
            | "Secured"
            | "RolesAllowed" => {
                spec.guarded = true;
                for s in extract_string_values(raw, &["value"], true, &HashMap::new()) {
                    if !s.is_empty() {
                        spec.perm_codes.insert(s);
                    }
                }
            }
            _ => {}
        }
    }
    spec
}

fn extract_preauthorize_perms(expr: &str, out: &mut BTreeSet<String>) {
    const FNS: &[&str] = &[
        "hasAuthority",
        "hasAnyAuthority",
        "hasPermission",
        "hasPermi",
        "hasAnyPermi",
        "hasRole",
        "hasAnyRole",
    ];
    for fn_name in FNS {
        let mut rest = expr;
        while let Some(pos) = rest.find(fn_name) {
            let after = rest[pos + fn_name.len()..].trim_start();
            if let Some(in_paren) = after.strip_prefix('(') {
                if let Some(close) = in_paren.find(')') {
                    for arg in split_top_level_args(&in_paren[..close]) {
                        if let Some(s) = unquote_jvm_literal(&arg) {
                            if !s.is_empty() {
                                out.insert(s);
                            }
                        }
                    }
                }
            }
            rest = &rest[pos + fn_name.len()..];
        }
    }
}
