use oxc_span::Span;

use crate::extractors::sfc_vue::{
    find_sub, parse_close_tag, skip_js_str_or_tpl, SfcBlock, TplAttr, TplEl,
};
use crate::extractors::LineIndex;

fn is_tag_ch(c: u8) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_' | b':' | b'.')
}

fn is_dom_event_name(name: &str) -> bool {
    matches!(
        name.to_ascii_lowercase().as_str(),
        "click"
            | "dblclick"
            | "input"
            | "change"
            | "submit"
            | "reset"
            | "focus"
            | "blur"
            | "keydown"
            | "keyup"
            | "keypress"
            | "mousedown"
            | "mouseup"
            | "mouseenter"
            | "mouseleave"
            | "mousemove"
            | "pointerdown"
            | "pointerup"
            | "touchstart"
            | "touchend"
            | "scroll"
            | "resize"
            | "load"
            | "error"
            | "close"
            | "cancel"
            | "open"
            | "toggle"
            | "select"
    )
}

fn scan_brace_end(b: &[u8], open: usize) -> usize {
    let (mut i, mut depth) = (open + 1, 1usize);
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
    i
}

fn slice_brace_inner(src: &str, open: usize, end: usize) -> &str {
    let b = src.as_bytes();
    let close = if end > open + 1 && b.get(end - 1) == Some(&b'}') {
        end - 1
    } else {
        end
    };
    src[open + 1..close.max(open + 1)].trim()
}

pub(super) fn scan_svelte_blocks(src: &str) -> (Vec<SfcBlock>, Vec<(usize, usize)>) {
    let (b, mut i, mut blocks, mut markup, mut m_start) =
        (src.as_bytes(), 0usize, Vec::new(), Vec::new(), 0usize);
    while i < b.len() {
        if b[i..].starts_with(b"<!--") {
            i = find_sub(b, i + 4, b"-->").map_or(b.len(), |p| p + 3);
            continue;
        }
        if b[i] == b'<' {
            if let Some((tag, attrs, oe, sc)) = parse_svelte_open_tag(src, i) {
                let tl = tag.to_ascii_lowercase();
                if matches!(tl.as_str(), "script" | "style") && !sc {
                    if m_start < i {
                        markup.push((m_start, i));
                    }
                    let (cs, ce) = find_raw_close_svelte(src, oe, &tl);
                    blocks.push(SfcBlock {
                        tag: tl,
                        attrs: attrs.into_iter().map(|a| (a.k, a.v)).collect(),
                        outer: (i, ce),
                        inner: (oe, cs),
                    });
                    i = ce;
                    m_start = ce;
                    continue;
                }
                i = oe;
                continue;
            }
        }
        i += 1;
    }
    if m_start < b.len() {
        markup.push((m_start, b.len()));
    }
    (blocks, markup)
}

fn find_raw_close_svelte(src: &str, from: usize, tag: &str) -> (usize, usize) {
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

fn parse_svelte_open_tag(src: &str, start: usize) -> Option<(String, Vec<TplAttr>, usize, bool)> {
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
        if b[i] == b'{' {
            let end = scan_brace_end(b, i);
            let inner = slice_brace_inner(src, i, end);
            if !inner.is_empty() && !inner.starts_with("...") {
                attrs.push(TplAttr {
                    k: inner.to_string(),
                    v: Some(inner.to_string()),
                    is_expr: true,
                    is_event: false,
                });
            }
            i = end;
            continue;
        }
        let ks = i;
        while i < b.len() && !b[i].is_ascii_whitespace() && !matches!(b[i], b'=' | b'>' | b'/') {
            i += 1;
        }
        if i == ks {
            i += 1;
            continue;
        }
        let k = src[ks..i].to_string();
        while i < b.len() && b[i].is_ascii_whitespace() {
            i += 1;
        }
        let (v, is_expr) = if i < b.len() && b[i] == b'=' {
            i += 1;
            while i < b.len() && b[i].is_ascii_whitespace() {
                i += 1;
            }
            if i < b.len() && b[i] == b'{' {
                let end = scan_brace_end(b, i);
                let val = slice_brace_inner(src, i, end).to_string();
                i = end;
                (Some(val), true)
            } else if i < b.len() && matches!(b[i], b'"' | b'\'') {
                let q = b[i];
                i += 1;
                let vs = i;
                while i < b.len() && b[i] != q {
                    i += 1;
                }
                let val = src[vs..i].to_string();
                if i < b.len() {
                    i += 1;
                }
                (Some(val), false)
            } else {
                let vs = i;
                while i < b.len() && !b[i].is_ascii_whitespace() && b[i] != b'>' {
                    i += 1;
                }
                (Some(src[vs..i].to_string()), false)
            }
        } else {
            (None, false)
        };
        let is_event =
            k.starts_with("on:") || (is_expr && k.starts_with("on") && is_dom_event_name(&k[2..]));
        let expr_attr = is_expr
            || is_event
            || k.starts_with("bind:")
            || k.starts_with("class:")
            || k.starts_with("use:");
        attrs.push(TplAttr {
            k,
            v,
            is_expr: expr_attr,
            is_event,
        });
    }
    None
}

pub(super) fn parse_svelte_markup(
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
        if b[i] == b'{' {
            let end = scan_brace_end(&b[..to], i).min(to);
            let inner = slice_brace_inner(src, i, end);
            if let Some(rest) = inner.strip_prefix("#if ") {
                stack.push((
                    i,
                    TplEl {
                        tag: "#if".into(),
                        attrs: vec![TplAttr {
                            k: "#if".into(),
                            v: Some(rest.trim().into()),
                            is_expr: true,
                            is_event: false,
                        }],
                        lines: lines.span_lines(Span::new(i as u32, end as u32)),
                        mustaches: Vec::new(),
                        children: Vec::new(),
                    },
                ));
            } else if let Some(rest) = inner.strip_prefix(":else if ") {
                if let Some(pos) = stack.iter().rposition(|(_, e)| e.tag == "#if") {
                    while stack.len() > pos {
                        let (sb, mut p) = stack.pop().unwrap();
                        p.lines = lines.span_lines(Span::new(sb as u32, i as u32));
                        push_el(p, &mut stack, &mut roots);
                    }
                }
                stack.push((
                    i,
                    TplEl {
                        tag: "#if".into(),
                        attrs: vec![TplAttr {
                            k: "#if".into(),
                            v: Some(rest.trim().into()),
                            is_expr: true,
                            is_event: false,
                        }],
                        lines: lines.span_lines(Span::new(i as u32, end as u32)),
                        mustaches: Vec::new(),
                        children: Vec::new(),
                    },
                ));
            } else if inner == ":else" {
                if let Some(pos) = stack
                    .iter()
                    .rposition(|(_, e)| matches!(e.tag.as_str(), "#if" | "#each"))
                {
                    let prev_tag = stack[pos].1.tag.clone();
                    while stack.len() > pos {
                        let (sb, mut p) = stack.pop().unwrap();
                        p.lines = lines.span_lines(Span::new(sb as u32, i as u32));
                        push_el(p, &mut stack, &mut roots);
                    }
                    stack.push((
                        i,
                        TplEl {
                            tag: prev_tag,
                            attrs: vec![TplAttr {
                                k: ":else".into(),
                                v: None,
                                is_expr: false,
                                is_event: false,
                            }],
                            lines: lines.span_lines(Span::new(i as u32, end as u32)),
                            mustaches: Vec::new(),
                            children: Vec::new(),
                        },
                    ));
                }
            } else if let Some(rest) = inner.strip_prefix("#each ") {
                stack.push((
                    i,
                    TplEl {
                        tag: "#each".into(),
                        attrs: vec![TplAttr {
                            k: "#each".into(),
                            v: Some(rest.trim().into()),
                            is_expr: true,
                            is_event: false,
                        }],
                        lines: lines.span_lines(Span::new(i as u32, end as u32)),
                        mustaches: Vec::new(),
                        children: Vec::new(),
                    },
                ));
            } else if let Some(blk) = ["#await", "#key", "#snippet"]
                .iter()
                .find(|&&k| inner.starts_with(k))
            {
                stack.push((
                    i,
                    TplEl {
                        tag: (*blk).into(),
                        attrs: Vec::new(),
                        lines: lines.span_lines(Span::new(i as u32, end as u32)),
                        mustaches: Vec::new(),
                        children: Vec::new(),
                    },
                ));
            } else if let Some(ctag) = inner.strip_prefix('/') {
                let want = format!("#{}", ctag.trim());
                if let Some(pos) = stack.iter().rposition(|(_, e)| e.tag == want) {
                    while stack.len() > pos {
                        let (sb, mut p) = stack.pop().unwrap();
                        p.lines = lines.span_lines(Span::new(sb as u32, end as u32));
                        push_el(p, &mut stack, &mut roots);
                    }
                }
            } else if !inner.starts_with(':') {
                let expr = inner
                    .strip_prefix("@html ")
                    .or_else(|| inner.strip_prefix("@const "))
                    .unwrap_or(inner)
                    .trim();
                if !expr.is_empty() {
                    if let Some((_, top)) = stack.last_mut() {
                        top.mustaches.push(expr.into());
                    }
                }
            }
            i = end;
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
            if let Some((otag, attrs, end, sc)) = parse_svelte_open_tag(src, i) {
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
