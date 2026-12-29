use crate::schema::{ExtractedUnit, NodeKind, RegionKind};

mod pages;

pub use pages::{strip_jsonc, UniAppPagesExtractor};

#[derive(Debug, Default)]
pub struct PlatformMap {
    lines: Vec<Vec<String>>,
    has_any: bool,
}

enum Directive {
    Push(String),
    Pop,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ScanMode {
    Normal,
    BlockComment,
    HtmlComment,
    Template,
}

#[derive(Default)]
struct ScanState {
    mode: ScanMode,
    tpl_depths: Vec<usize>,
}

impl Default for ScanMode {
    fn default() -> Self {
        Self::Normal
    }
}

pub fn parse_platform_map(src: &str) -> PlatformMap {
    let has_if = src.as_bytes().windows(3).any(|w| {
        w[0] == b'#' && w[1].eq_ignore_ascii_case(&b'i') && w[2].eq_ignore_ascii_case(&b'f')
    });
    if !has_if {
        return PlatformMap::default();
    }
    let (mut stack, mut lines, mut has_any) = (Vec::<String>::new(), Vec::new(), false);
    let mut state = ScanState::default();
    for line in src.lines() {
        let mut pending_pops = 0usize;
        for d in extract_line_directives(line, &mut state) {
            match d {
                Directive::Push(tag) => {
                    has_any = true;
                    if pending_pops > 0 {
                        stack.pop();
                        pending_pops -= 1;
                    }
                    stack.push(tag);
                }
                Directive::Pop => pending_pops += 1,
            }
        }
        lines.push(stack.clone());
        for _ in 0..pending_pops {
            stack.pop();
        }
    }
    PlatformMap { lines, has_any }
}

pub fn resolve_platform_for_span(map: &PlatformMap, start_line: usize, end_line: usize) -> String {
    if !map.has_any || map.lines.is_empty() {
        return "*".into();
    }
    let sl = start_line.max(1).min(map.lines.len());
    let el = end_line.max(sl).min(map.lines.len());
    let first = &map.lines[sl - 1];
    let mut common = first.len();
    for line_stack in &map.lines[sl..el] {
        let lim = common.min(line_stack.len());
        let mut k = 0;
        while k < lim && first[k] == line_stack[k] {
            k += 1;
        }
        common = k;
        if common == 0 {
            return "*".into();
        }
    }
    if common == 0 {
        "*".into()
    } else {
        first[..common].join(" && ")
    }
}

pub fn apply_platform_tags(src: &str, unit: &mut ExtractedUnit) {
    let map = parse_platform_map(src);
    if !map.has_any {
        return;
    }
    for n in &mut unit.nodes {
        if n.kind != NodeKind::File && n.start_line > 0 {
            n.platform_tag = resolve_platform_for_span(&map, n.start_line, n.end_line);
        }
    }
    for r in &mut unit.regions {
        if r.region_kind != RegionKind::PageSkeleton && r.start_line > 0 {
            r.platform_tag = resolve_platform_for_span(&map, r.start_line, r.end_line);
        }
    }
}

fn extract_line_directives(line: &str, state: &mut ScanState) -> Vec<Directive> {
    let (b, mut i, mut quote, mut out) = (line.as_bytes(), 0usize, None::<u8>, Vec::new());
    while i < b.len() {
        match state.mode {
            ScanMode::BlockComment => {
                if let Some(rel_end) = find_bytes(&b[i..], b"*/") {
                    i += rel_end + 2;
                    state.mode = ScanMode::Normal;
                    continue;
                }
                break;
            }
            ScanMode::HtmlComment => {
                if let Some(rel_end) = find_bytes(&b[i..], b"-->") {
                    i += rel_end + 3;
                    state.mode = ScanMode::Normal;
                    continue;
                }
                break;
            }
            ScanMode::Template => {
                if b[i] == b'\\' {
                    i = (i + 2).min(b.len());
                    continue;
                }
                if b[i..].starts_with(b"${") {
                    state.tpl_depths.push(0);
                    state.mode = ScanMode::Normal;
                    i += 2;
                    continue;
                }
                if b[i] == b'`' {
                    state.mode = ScanMode::Normal;
                }
                i += 1;
                continue;
            }
            ScanMode::Normal => {}
        }
        if let Some(q) = quote {
            if b[i] == b'\\' {
                i = (i + 2).min(b.len());
                continue;
            }
            if b[i] == q {
                quote = None;
            }
            i += 1;
            continue;
        }
        if state.tpl_depths.is_empty() && b[i..].starts_with(b"<!--") {
            let start = i + 4;
            if let Some(rel_end) = find_bytes(&b[start..], b"-->") {
                if let Some(d) = parse_directive_body(&line[start..start + rel_end]) {
                    out.push(d);
                }
                i = start + rel_end + 3;
                continue;
            }
            state.mode = ScanMode::HtmlComment;
            break;
        }
        if b[i] == b'"' {
            quote = Some(b'"');
            i += 1;
            continue;
        }
        if b[i] == b'\'' {
            if !is_contraction_apostrophe(b, i)
                && (has_closing_quote(b, i) || b.last() == Some(&b'\\'))
            {
                quote = Some(b'\'');
            }
            i += 1;
            continue;
        }
        if b[i] == b'`' {
            state.mode = ScanMode::Template;
            i += 1;
            continue;
        }
        if let Some(depth) = state.tpl_depths.last_mut() {
            if b[i] == b'{' {
                *depth += 1;
                i += 1;
                continue;
            }
            if b[i] == b'}' {
                if *depth == 0 {
                    state.tpl_depths.pop();
                    state.mode = ScanMode::Template;
                } else {
                    *depth -= 1;
                }
                i += 1;
                continue;
            }
        }
        if b[i..].starts_with(b"/*") {
            let start = i + 2;
            if let Some(rel_end) = find_bytes(&b[start..], b"*/") {
                if let Some(d) = parse_directive_body(&line[start..start + rel_end]) {
                    out.push(d);
                }
                i = start + rel_end + 2;
                continue;
            }
            state.mode = ScanMode::BlockComment;
            break;
        }
        if b[i..].starts_with(b"//") && (i == 0 || b[i - 1] != b':') {
            if let Some(d) = parse_directive_body(&line[i + 2..]) {
                out.push(d);
            }
            break;
        }
        i += 1;
    }
    out
}

fn has_closing_quote(b: &[u8], open: usize) -> bool {
    let (q, mut i) = (b[open], open + 1);
    while i < b.len() {
        if b[i] == b'\\' {
            i += 2;
            continue;
        }
        if b[i] == q {
            return true;
        }
        i += 1;
    }
    false
}

fn is_contraction_apostrophe(b: &[u8], idx: usize) -> bool {
    if idx == 0 || !b[idx - 1].is_ascii_alphanumeric() {
        return false;
    }
    let mut s = idx;
    while s > 0 && (b[s - 1].is_ascii_alphanumeric() || b[s - 1] == b'_') {
        s -= 1;
    }
    !matches!(
        &b[s..idx],
        b"return"
            | b"case"
            | b"typeof"
            | b"in"
            | b"of"
            | b"yield"
            | b"await"
            | b"delete"
            | b"void"
            | b"throw"
            | b"new"
            | b"else"
            | b"do"
    )
}

fn parse_directive_body(raw: &str) -> Option<Directive> {
    let t = raw.trim();
    let tl = t.to_ascii_lowercase();
    if tl == "#endif"
        || tl
            .strip_prefix("#endif")
            .is_some_and(|r| r.starts_with(char::is_whitespace))
    {
        return Some(Directive::Pop);
    }
    if tl.starts_with("#ifdef") {
        let rest = t.get(6..)?.trim();
        if rest.is_empty() || !t.as_bytes().get(6).is_some_and(u8::is_ascii_whitespace) {
            return None;
        }
        return Some(Directive::Push(normalize_platform_expr(rest)));
    }
    if tl.starts_with("#ifndef") {
        let rest = t.get(7..)?.trim();
        if rest.is_empty() || !t.as_bytes().get(7).is_some_and(u8::is_ascii_whitespace) {
            return None;
        }
        return Some(Directive::Push(format!(
            "!{}",
            normalize_platform_expr(rest)
        )));
    }
    None
}

fn normalize_platform_expr(raw: &str) -> String {
    raw.split("||")
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" || ")
}

fn find_bytes(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}
