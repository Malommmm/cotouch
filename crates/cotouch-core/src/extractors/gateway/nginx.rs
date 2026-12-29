use super::rules::{parse_capture_rule, RewriteRule};
use crate::extractors::canonicalize_http_path;

pub(super) fn parse_nginx_rules(src: &str) -> Vec<(usize, RewriteRule)> {
    let clean = strip_nginx_comments(src);
    let bytes = clean.as_bytes();
    let (mut out, mut i) = (Vec::new(), 0usize);
    while i < bytes.len() {
        let Some(pos) = clean[i..].find("location") else {
            break;
        };
        let abs = i + pos;
        let prev_ok = abs == 0 || !is_word_byte(bytes[abs - 1]);
        let after = abs + 8;
        let next_ok = bytes.get(after).is_some_and(|b| b.is_ascii_whitespace());
        if !prev_ok || !next_ok {
            i = after;
            continue;
        }
        let Some(brace_rel) = clean[after..].find('{') else {
            break;
        };
        let open = after + brace_rel;
        let header = clean[after..open].trim();
        let Some(close) = find_matching_brace(&clean, open) else {
            break;
        };
        let line = clean[..abs].bytes().filter(|&b| b == b'\n').count() + 1;
        let loc_path = header
            .split_whitespace()
            .find(|t| !matches!(*t, "=" | "~" | "~*" | "^~"))
            .unwrap_or("");
        let mut saw_rewrite = false;
        for stmt in split_nginx_stmts(&clean[open + 1..close]) {
            let toks: Vec<&str> = stmt.split_whitespace().collect();
            match toks.as_slice() {
                ["rewrite", pat, repl, ..] => {
                    if let Some(r) = parse_capture_rule(pat, repl) {
                        saw_rewrite = true;
                        out.push((line, r));
                    }
                }
                ["proxy_pass", target, ..] if !saw_rewrite => {
                    if let Some(dest) = extract_proxy_pass_path(target) {
                        let from = canonicalize_http_path(loc_path);
                        if from != "/" && loc_path.starts_with('/') {
                            out.push((line, RewriteRule::Prefix { from, to: dest }));
                        }
                    }
                }
                _ => {}
            }
        }
        i = close + 1;
    }
    out
}

fn strip_nginx_comments(src: &str) -> String {
    let (mut out, mut quote, mut chars) = (
        String::with_capacity(src.len()),
        None,
        src.chars().peekable(),
    );
    while let Some(c) = chars.next() {
        if let Some(q) = quote {
            out.push(c);
            if c == '\\' {
                if let Some(n) = chars.next() {
                    out.push(n);
                }
            } else if c == q {
                quote = None;
            }
        } else if matches!(c, '\'' | '"') {
            quote = Some(c);
            out.push(c);
        } else if c == '#' {
            for nc in chars.by_ref() {
                if nc == '\n' {
                    out.push('\n');
                    break;
                }
            }
        } else {
            out.push(c);
        }
    }
    out
}

fn find_matching_brace(s: &str, open: usize) -> Option<usize> {
    let (bytes, mut depth, mut quote, mut i) = (s.as_bytes(), 0usize, None, open);
    while i < bytes.len() {
        let b = bytes[i];
        if let Some(q) = quote {
            if b == b'\\' {
                i += 2;
                continue;
            } else if b == q {
                quote = None;
            }
        } else if matches!(b, b'\'' | b'"') {
            quote = Some(b);
        } else if b == b'{' {
            depth += 1;
        } else if b == b'}' {
            depth -= 1;
            if depth == 0 {
                return Some(i);
            }
        }
        i += 1;
    }
    None
}

fn split_nginx_stmts(body: &str) -> Vec<&str> {
    let (bytes, mut out, mut depth, mut quote, mut start, mut i) =
        (body.as_bytes(), Vec::new(), 0usize, None, 0, 0);
    while i < bytes.len() {
        let b = bytes[i];
        if let Some(q) = quote {
            if b == b'\\' {
                i += 2;
                continue;
            } else if b == q {
                quote = None;
            }
        } else {
            match b {
                b'\'' | b'"' => quote = Some(b),
                b'{' => depth += 1,
                b'}' => {
                    depth = depth.saturating_sub(1);
                    if depth == 0 {
                        start = i + 1;
                    }
                }
                b';' if depth == 0 => {
                    let s = body[start..i].trim();
                    if !s.is_empty() {
                        out.push(s);
                    }
                    start = i + 1;
                }
                _ => {}
            }
        }
        i += 1;
    }
    out
}

fn extract_proxy_pass_path(target: &str) -> Option<String> {
    let t = target.trim().trim_matches(['"', '\'']);
    let off = t.find("://")? + 3;
    let slash = t[off..].find('/')?;
    let path = t[off + slash..].split('?').next().unwrap_or("/");
    Some(if path == "/" {
        "/".into()
    } else {
        path.trim_end_matches('/').to_string()
    })
}

fn is_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_' || b == b'-'
}
