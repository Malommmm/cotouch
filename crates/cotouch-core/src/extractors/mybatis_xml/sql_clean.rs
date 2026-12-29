use std::collections::{HashMap, HashSet};

use super::sql_lex::replace_placeholders;
use super::xml_parse::SqlFragment;

const MAX_INCLUDE_DEPTH: usize = 6;
const MAX_VARIANTS: usize = 8;

struct RenderCtx<'a> {
    fragments: &'a HashMap<(String, String), Vec<SqlFragment>>,
    simple_to_ns: &'a HashMap<String, Vec<String>>,
    active: HashSet<(String, String)>,
    extras: Vec<String>,
}

pub(super) fn render_statement_sqls(
    current_ns: &str,
    body: &[SqlFragment],
    fragments: &HashMap<(String, String), Vec<SqlFragment>>,
    simple_to_ns: &HashMap<String, Vec<String>>,
) -> Vec<String> {
    let mut ctx = RenderCtx {
        fragments,
        simple_to_ns,
        active: HashSet::new(),
        extras: Vec::new(),
    };
    let primary = render_nodes(&mut ctx, current_ns, body, 0);
    primary
        .into_iter()
        .chain(ctx.extras)
        .map(|s| replace_placeholders(&s))
        .filter(|s| !s.trim().is_empty())
        .collect()
}

fn render_nodes(
    ctx: &mut RenderCtx<'_>,
    current_ns: &str,
    nodes: &[SqlFragment],
    depth: usize,
) -> Vec<String> {
    let mut variants = vec![String::new()];
    for node in nodes {
        let addition = match node {
            SqlFragment::Text(t) => vec![t.clone()],
            SqlFragment::Bind => continue,
            SqlFragment::Include(refid) => {
                if depth >= MAX_INCLUDE_DEPTH {
                    continue;
                }
                let Some(key) = resolve_ref(current_ns, refid, ctx.fragments, ctx.simple_to_ns)
                else {
                    continue;
                };
                if !ctx.active.insert(key.clone()) {
                    continue;
                }
                let res = render_nodes(ctx, &key.0, &ctx.fragments[&key], depth + 1);
                ctx.active.remove(&key);
                wrap_spaces(res)
            }
            SqlFragment::Tag {
                name,
                attrs,
                children,
            } => render_tag(ctx, current_ns, name, attrs, children, depth),
        };
        variants = combine_variants(variants, addition);
    }
    variants
}

fn render_tag(
    ctx: &mut RenderCtx<'_>,
    current_ns: &str,
    name: &str,
    attrs: &HashMap<String, String>,
    children: &[SqlFragment],
    depth: usize,
) -> Vec<String> {
    match name {
        "selectkey" => {
            let sub = render_nodes(ctx, current_ns, children, depth);
            ctx.extras.extend(sub);
            Vec::new()
        }
        "where" => render_nodes(ctx, current_ns, children, depth)
            .into_iter()
            .map(|s| {
                let trimmed = strip_override_prefix(s.trim(), &["AND", "OR"]);
                if trimmed.is_empty() {
                    String::new()
                } else {
                    format!(" WHERE {trimmed} ")
                }
            })
            .collect(),
        "set" => render_nodes(ctx, current_ns, children, depth)
            .into_iter()
            .map(|s| {
                let trimmed = strip_override_suffix(s.trim(), &[","]);
                if trimmed.is_empty() {
                    String::new()
                } else {
                    format!(" SET {trimmed} ")
                }
            })
            .collect(),
        "trim" => {
            let prefix = attrs.get("prefix").map(String::as_str).unwrap_or("");
            let suffix = attrs.get("suffix").map(String::as_str).unwrap_or("");
            let p_ovs: Vec<&str> = attrs
                .get("prefixOverrides")
                .map(|s| s.split('|').collect())
                .unwrap_or_default();
            let s_ovs: Vec<&str> = attrs
                .get("suffixOverrides")
                .map(|s| s.split('|').collect())
                .unwrap_or_default();
            render_nodes(ctx, current_ns, children, depth)
                .into_iter()
                .map(|s| {
                    let mut t = strip_override_prefix(s.trim(), &p_ovs);
                    t = strip_override_suffix(&t, &s_ovs);
                    if t.is_empty() {
                        String::new()
                    } else {
                        format!(" {prefix} {t} {suffix} ")
                    }
                })
                .collect()
        }
        "foreach" => {
            let open = attrs.get("open").map(String::as_str).unwrap_or("");
            let close = attrs.get("close").map(String::as_str).unwrap_or("");
            render_nodes(ctx, current_ns, children, depth)
                .into_iter()
                .map(|s| {
                    let body = s.trim();
                    let inner = if body.is_empty() { "'__p'" } else { body };
                    format!(" {open}{inner}{close} ")
                })
                .collect()
        }
        "choose" => {
            let mut branches = Vec::new();
            for child in children {
                if let SqlFragment::Tag {
                    name: cn,
                    children: cc,
                    ..
                } = child
                {
                    if matches!(cn.as_str(), "when" | "otherwise") {
                        branches.extend(wrap_spaces(render_nodes(ctx, current_ns, cc, depth)));
                        if branches.len() >= MAX_VARIANTS {
                            branches.truncate(MAX_VARIANTS);
                            break;
                        }
                    }
                }
            }
            branches
        }
        _ => wrap_spaces(render_nodes(ctx, current_ns, children, depth)),
    }
}

fn wrap_spaces(items: Vec<String>) -> Vec<String> {
    items.into_iter().map(|s| format!(" {s} ")).collect()
}

fn combine_variants(base: Vec<String>, addition: Vec<String>) -> Vec<String> {
    if addition.is_empty() {
        return base;
    }
    if addition.len() == 1 {
        let add = &addition[0];
        return base
            .into_iter()
            .map(|mut b| {
                b.push_str(add);
                b
            })
            .collect();
    }
    let mut out = Vec::with_capacity((base.len() * addition.len()).min(MAX_VARIANTS));
    'outer: for b in &base {
        for a in &addition {
            let mut merged = String::with_capacity(b.len() + a.len());
            merged.push_str(b);
            merged.push_str(a);
            out.push(merged);
            if out.len() >= MAX_VARIANTS {
                break 'outer;
            }
        }
    }
    out
}

pub(super) fn resolve_ref<T>(
    current_ns: &str,
    refid: &str,
    map: &HashMap<(String, String), T>,
    simple_to_ns: &HashMap<String, Vec<String>>,
) -> Option<(String, String)> {
    let trimmed = refid.trim();
    if trimmed.is_empty() {
        return None;
    }
    let local = (current_ns.to_string(), trimmed.to_string());
    if map.contains_key(&local) {
        return Some(local);
    }
    if let Some((prefix, id)) = trimmed.rsplit_once('.') {
        let exact = (prefix.to_string(), id.to_string());
        if map.contains_key(&exact) {
            return Some(exact);
        }
        if let Some(namespaces) = simple_to_ns.get(prefix) {
            for ns in namespaces {
                let cand = (ns.clone(), id.to_string());
                if map.contains_key(&cand) {
                    return Some(cand);
                }
            }
        }
    }
    None
}

fn strip_override_prefix(input: &str, overrides: &[&str]) -> String {
    let s = input.trim_start();
    for raw in overrides {
        let ov = raw.trim();
        if ov.is_empty() || s.len() < ov.len() || !s.is_char_boundary(ov.len()) {
            continue;
        }
        if s[..ov.len()].eq_ignore_ascii_case(ov) {
            let rest = &s[ov.len()..];
            let ends_alnum = ov.as_bytes().last().is_some_and(u8::is_ascii_alphanumeric);
            let next_ok = !ends_alnum
                || rest.is_empty()
                || rest
                    .chars()
                    .next()
                    .is_some_and(|c| c.is_whitespace() || c == '(');
            if next_ok {
                return rest.trim_start().to_string();
            }
        }
    }
    s.to_string()
}

fn strip_override_suffix(input: &str, overrides: &[&str]) -> String {
    let s = input.trim_end();
    for raw in overrides {
        let ov = raw.trim();
        if ov.is_empty() || s.len() < ov.len() {
            continue;
        }
        let start = s.len() - ov.len();
        if !s.is_char_boundary(start) {
            continue;
        }
        if s[start..].eq_ignore_ascii_case(ov) {
            let head = &s[..start];
            let starts_alnum = ov.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric);
            let prev_ok = !starts_alnum
                || head.is_empty()
                || head
                    .chars()
                    .last()
                    .is_some_and(|c| c.is_whitespace() || c == ')');
            if prev_ok {
                return head.trim_end().to_string();
            }
        }
    }
    s.to_string()
}
