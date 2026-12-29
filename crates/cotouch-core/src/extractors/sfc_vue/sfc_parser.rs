use oxc_ast::ast::*;
use oxc_span::{GetSpan, Span};

use super::helpers::slice_span;
use crate::extractors::LineIndex;

pub(crate) struct SfcBlock {
    pub(crate) tag: String,
    pub(crate) attrs: Vec<(String, Option<String>)>,
    pub(crate) outer: (usize, usize),
    pub(crate) inner: (usize, usize),
}
pub(crate) struct TplAttr {
    pub(crate) k: String,
    pub(crate) v: Option<String>,
    pub(crate) is_expr: bool,
    pub(crate) is_event: bool,
}
pub(crate) struct TplEl {
    pub(crate) tag: String,
    pub(crate) attrs: Vec<TplAttr>,
    pub(crate) lines: (usize, usize),
    pub(crate) mustaches: Vec<String>,
    pub(crate) children: Vec<TplEl>,
}
pub(crate) fn find_sub(b: &[u8], from: usize, pat: &[u8]) -> Option<usize> {
    b.get(from..)?
        .windows(pat.len())
        .position(|w| w == pat)
        .map(|p| from + p)
}
fn is_tag_ch(c: u8) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b':' | b'.')
}
pub(super) fn scan_sfc_blocks(src: &str) -> Vec<SfcBlock> {
    let (b, mut i, mut out) = (src.as_bytes(), 0usize, Vec::new());
    while i < b.len() {
        if b[i..].starts_with(b"<!--") {
            i = find_sub(b, i + 4, b"-->").map_or(b.len(), |p| p + 3);
            continue;
        }
        let Some((tag, attrs, oe, sc)) = (b[i] == b'<').then(|| parse_open_tag(src, i)).flatten()
        else {
            i += 1;
            continue;
        };
        if !matches!(tag.as_str(), "template" | "script" | "style") || sc {
            i = oe;
            continue;
        }
        let (cs, ce) = if tag == "template" {
            find_tpl_close(src, oe)
        } else {
            find_raw_close(src, oe, &tag)
        };
        out.push(SfcBlock {
            tag,
            attrs,
            outer: (i, ce),
            inner: (oe, cs),
        });
        i = ce;
    }
    out
}
fn parse_open_tag(
    src: &str,
    start: usize,
) -> Option<(String, Vec<(String, Option<String>)>, usize, bool)> {
    let b = src.as_bytes();
    if start + 1 >= b.len() || b[start] != b'<' || !b[start + 1].is_ascii_alphabetic() {
        return None;
    }
    let mut i = start + 1;
    while i < b.len() && is_tag_ch(b[i]) {
        i += 1;
    }
    let (tag, mut attrs) = (src[start + 1..i].to_ascii_lowercase(), Vec::new());
    while i < b.len() {
        while i < b.len() && b[i].is_ascii_whitespace() {
            i += 1;
        }
        if i >= b.len() {
            return None;
        }
        if b[i] == b'>' {
            return Some((tag, attrs, i + 1, false));
        } else if b[i..].starts_with(b"/>") {
            return Some((tag, attrs, i + 2, true));
        }
        let ks = i;
        while i < b.len() && !b[i].is_ascii_whitespace() && !matches!(b[i], b'=' | b'>' | b'/') {
            i += 1;
        }
        if i == ks {
            i += 1;
            continue;
        }
        let key = src[ks..i].to_string();
        while i < b.len() && b[i].is_ascii_whitespace() {
            i += 1;
        }
        let val = (i < b.len() && b[i] == b'=').then(|| {
            i += 1;
            while i < b.len() && b[i].is_ascii_whitespace() {
                i += 1;
            }
            if i < b.len() && matches!(b[i], b'"' | b'\'') {
                let q = b[i];
                i += 1;
                let vs = i;
                while i < b.len() && b[i] != q {
                    i += 1;
                }
                let v = src[vs..i].to_string();
                if i < b.len() {
                    i += 1;
                }
                v
            } else {
                let vs = i;
                while i < b.len() && !b[i].is_ascii_whitespace() && b[i] != b'>' {
                    i += 1;
                }
                src[vs..i].to_string()
            }
        });
        attrs.push((key, val));
    }
    None
}
pub(crate) fn parse_close_tag(src: &str, start: usize) -> Option<(String, usize)> {
    let b = src.as_bytes();
    if !b.get(start..)?.starts_with(b"</")
        || start + 2 >= b.len()
        || !b[start + 2].is_ascii_alphabetic()
    {
        return None;
    }
    let mut i = start + 2;
    while i < b.len() && is_tag_ch(b[i]) {
        i += 1;
    }
    let tag = src[start + 2..i].to_ascii_lowercase();
    while i < b.len() && b[i].is_ascii_whitespace() {
        i += 1;
    }
    (i < b.len() && b[i] == b'>').then(|| (tag, i + 1))
}
pub(crate) fn skip_js_str_or_tpl(b: &[u8], start: usize) -> usize {
    let (q, mut i) = (b[start], start + 1);
    while i < b.len() {
        if b[i] == b'\\' {
            i = (i + 2).min(b.len());
            continue;
        } else if b[i] == q {
            return i + 1;
        }
        if q == b'`' && b[i..].starts_with(b"${") {
            i += 2;
            let mut depth = 1usize;
            while i < b.len() && depth > 0 {
                if b[i..].starts_with(b"//") {
                    i = find_sub(b, i + 2, b"\n").map_or(b.len(), |p| p + 1);
                } else if b[i..].starts_with(b"/*") {
                    i = find_sub(b, i + 2, b"*/").map_or(b.len(), |p| p + 2);
                } else if matches!(b[i], b'\'' | b'"' | b'`') {
                    i = skip_js_str_or_tpl(b, i);
                } else {
                    if b[i] == b'{' {
                        depth += 1;
                    } else if b[i] == b'}' {
                        depth -= 1;
                    }
                    i += 1;
                }
            }
            continue;
        }
        i += 1;
    }
    b.len()
}
fn find_tpl_close(src: &str, from: usize) -> (usize, usize) {
    let (b, mut i, mut depth) = (src.as_bytes(), from, 1usize);
    while i < b.len() {
        if b[i..].starts_with(b"<!--") {
            i = find_sub(b, i + 4, b"-->").map_or(b.len(), |p| p + 3);
            continue;
        }
        if b[i] == b'<' {
            if let Some((ct, end)) = parse_close_tag(src, i) {
                if ct == "template" {
                    depth -= 1;
                    if depth == 0 {
                        return (i, end);
                    }
                }
                i = end;
                continue;
            }
            if let Some((ot, _, end, sc)) = parse_open_tag(src, i) {
                if ot == "template" && !sc {
                    depth += 1;
                }
                i = end;
                continue;
            }
        }
        i += 1;
    }
    (b.len(), b.len())
}
fn find_raw_close(src: &str, from: usize, tag: &str) -> (usize, usize) {
    let (b, mut i) = (src.as_bytes(), from);
    while i < b.len() {
        if tag == "script" && b[i..].starts_with(b"//") {
            i = find_sub(b, i + 2, b"\n").map_or(b.len(), |p| p + 1);
            continue;
        } else if b[i..].starts_with(b"/*") {
            i = find_sub(b, i + 2, b"*/").map_or(b.len(), |p| p + 2);
            continue;
        }
        if matches!(b[i], b'\'' | b'"') || (tag == "script" && b[i] == b'`') {
            i = skip_js_str_or_tpl(b, i);
            continue;
        }
        if b[i] == b'<' {
            if let Some((ct, end)) = parse_close_tag(src, i) {
                if ct == tag {
                    return (i, end);
                }
            }
        }
        i += 1;
    }
    (b.len(), b.len())
}
pub(super) fn parse_template_tree(
    src: &str,
    from: usize,
    to: usize,
    lines: &LineIndex,
) -> Vec<TplEl> {
    let (b, mut i, mut roots, mut stack) = (
        src.as_bytes(),
        from,
        Vec::new(),
        Vec::<(usize, TplEl)>::new(),
    );
    let push_el = |el: TplEl, st: &mut Vec<(usize, TplEl)>, rt: &mut Vec<TplEl>| {
        if let Some((_, par)) = st.last_mut() {
            par.children.push(el);
        } else {
            rt.push(el);
        }
    };
    while i < to {
        if b[i..to].starts_with(b"<!--") {
            i = find_sub(&b[..to], i + 4, b"-->").map_or(to, |p| p + 3);
            continue;
        }
        if b[i..to].starts_with(b"{{") {
            let end = find_sub(&b[..to], i + 2, b"}}").unwrap_or(to);
            if let Some((_, top)) = stack.last_mut() {
                top.mustaches.push(src[i + 2..end].trim().into());
            }
            i = (end + 2).min(to);
            continue;
        }
        if b[i] == b'<' {
            if let Some((ctag, end)) = parse_close_tag(src, i) {
                if let Some(pos) = stack.iter().rposition(|(_, e)| e.tag == ctag) {
                    while stack.len() > pos {
                        let (sb, mut p) = stack.pop().unwrap();
                        p.lines = lines.span_lines(Span::new(
                            sb as u32,
                            (if p.tag == ctag { end } else { i }) as u32,
                        ));
                        push_el(p, &mut stack, &mut roots);
                    }
                }
                i = end.min(to);
                continue;
            }
            if let Some((otag, raw_attrs, end, sc)) = parse_open_tag(src, i) {
                let attrs = raw_attrs
                    .into_iter()
                    .map(|(k, v)| {
                        let ev = k.starts_with('@') || k.starts_with("v-on:");
                        TplAttr {
                            is_expr: ev || k.starts_with(':') || k.starts_with("v-"),
                            is_event: ev,
                            k,
                            v,
                        }
                    })
                    .collect();
                let el = TplEl {
                    tag: otag.clone(),
                    attrs,
                    lines: lines.span_lines(Span::new(i as u32, end as u32)),
                    mustaches: Vec::new(),
                    children: Vec::new(),
                };
                if sc
                    || matches!(
                        otag.as_str(),
                        "area"
                            | "base"
                            | "br"
                            | "col"
                            | "embed"
                            | "hr"
                            | "img"
                            | "input"
                            | "link"
                            | "meta"
                            | "param"
                            | "source"
                            | "track"
                            | "wbr"
                    )
                {
                    push_el(el, &mut stack, &mut roots);
                } else {
                    stack.push((i, el));
                }
                i = end.min(to);
                continue;
            }
        }
        i += 1;
    }
    while let Some((sb, mut p)) = stack.pop() {
        p.lines = lines.span_lines(Span::new(sb as u32, to as u32));
        push_el(p, &mut stack, &mut roots);
    }
    roots
}
pub(super) fn jsx_expr_to_tpl(
    expr: &Expression<'_>,
    src: &str,
    lines: &LineIndex,
    out: &mut Vec<TplEl>,
) {
    match expr.get_inner_expression() {
        Expression::JSXElement(el) => out.push(jsx_el_to_tpl(el, src, lines)),
        Expression::JSXFragment(fr) => {
            for ch in &fr.children {
                jsx_child_to_tpl(ch, src, lines, out, &mut Vec::new());
            }
        }
        Expression::ConditionalExpression(c) => {
            jsx_expr_to_tpl(&c.consequent, src, lines, out);
            jsx_expr_to_tpl(&c.alternate, src, lines, out);
        }
        Expression::LogicalExpression(l) => jsx_expr_to_tpl(&l.right, src, lines, out),
        _ => {}
    }
}
fn jsx_child_to_tpl(
    ch: &JSXChild<'_>,
    src: &str,
    lines: &LineIndex,
    out: &mut Vec<TplEl>,
    mustaches: &mut Vec<String>,
) {
    match ch {
        JSXChild::Element(el) => out.push(jsx_el_to_tpl(el, src, lines)),
        JSXChild::Fragment(fr) => {
            for c in &fr.children {
                jsx_child_to_tpl(c, src, lines, out, mustaches);
            }
        }
        JSXChild::ExpressionContainer(ec) => {
            if let Some(e) = ec.expression.as_expression() {
                let n0 = out.len();
                jsx_expr_to_tpl(e, src, lines, out);
                if out.len() == n0 {
                    mustaches.push(slice_span(src, e.span()).trim().into());
                }
            }
        }
        _ => {}
    }
}
fn jsx_el_to_tpl(el: &JSXElement<'_>, src: &str, lines: &LineIndex) -> TplEl {
    let attrs = el
        .opening_element
        .attributes
        .iter()
        .filter_map(|a| {
            let JSXAttributeItem::Attribute(at) = a else {
                return None;
            };
            let k = slice_span(src, at.name.span()).to_string();
            let ev = k.starts_with("on") && k.as_bytes().get(2).is_some_and(u8::is_ascii_uppercase);
            Some(match &at.value {
                Some(JSXAttributeValue::StringLiteral(s)) => TplAttr {
                    k,
                    v: s.value.as_str().map(String::from),
                    is_expr: false,
                    is_event: false,
                },
                Some(JSXAttributeValue::ExpressionContainer(ec)) => TplAttr {
                    k,
                    v: Some(
                        slice_span(src, ec.span)
                            .trim_matches(['{', '}'])
                            .trim()
                            .into(),
                    ),
                    is_expr: true,
                    is_event: ev,
                },
                _ => TplAttr {
                    k,
                    v: None,
                    is_expr: false,
                    is_event: false,
                },
            })
        })
        .collect();
    let (mut children, mut mustaches) = (Vec::new(), Vec::new());
    for ch in &el.children {
        jsx_child_to_tpl(ch, src, lines, &mut children, &mut mustaches);
    }
    TplEl {
        tag: slice_span(src, el.opening_element.name.span()).to_ascii_lowercase(),
        attrs,
        lines: lines.span_lines(el.span),
        mustaches,
        children,
    }
}
