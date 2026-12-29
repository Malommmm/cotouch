pub(super) fn replace_placeholders(sql: &str) -> String {
    let bytes = sql.as_bytes();
    let mut out = String::with_capacity(sql.len());
    let mut i = 0;
    let mut quote: Option<u8> = None;

    while i < bytes.len() {
        let b = bytes[i];
        if let Some(q) = quote {
            if q == b'\'' && (b == b'#' || b == b'$') && i + 1 < bytes.len() && bytes[i + 1] == b'{'
            {
                if let Some(end) = find_closing_brace(bytes, i + 2) {
                    out.push_str("__p");
                    i = end + 1;
                    continue;
                }
            }
            if b == b'\\' && q != b'`' && i + 1 < bytes.len() {
                let end = next_char_end(sql, i + 1);
                out.push_str(&sql[i..end]);
                i = end;
                continue;
            }
            if b == q {
                if i + 1 < bytes.len() && bytes[i + 1] == q {
                    out.push(q as char);
                    out.push(q as char);
                    i += 2;
                    continue;
                }
                quote = None;
            }
            let end = next_char_end(sql, i);
            out.push_str(&sql[i..end]);
            i = end;
            continue;
        }
        if b == b'-' && i + 1 < bytes.len() && bytes[i + 1] == b'-' {
            let end = skip_until_newline(bytes, i + 2);
            out.push_str(&sql[i..end]);
            i = end;
            continue;
        }
        if b == b'/' && i + 1 < bytes.len() && bytes[i + 1] == b'*' {
            let end = skip_block_comment(bytes, i + 2);
            out.push_str(&sql[i..end]);
            i = end;
            continue;
        }
        if matches!(b, b'\'' | b'"' | b'`') {
            quote = Some(b);
            out.push(b as char);
            i += 1;
            continue;
        }
        if (b == b'#' || b == b'$') && i + 1 < bytes.len() && bytes[i + 1] == b'{' {
            if let Some(end) = find_closing_brace(bytes, i + 2) {
                let prev_word = out
                    .split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                    .rfind(|w| !w.is_empty())
                    .unwrap_or("");
                if prev_word.eq_ignore_ascii_case("LIMIT")
                    || prev_word.eq_ignore_ascii_case("OFFSET")
                {
                    out.push('1');
                } else {
                    out.push_str("'__p'");
                }
                i = end + 1;
                continue;
            }
        }
        let end = next_char_end(sql, i);
        out.push_str(&sql[i..end]);
        i = end;
    }
    out
}

pub(super) fn split_sql_statements(sql: &str, allow_hash_comment: bool) -> Vec<String> {
    let bytes = sql.as_bytes();
    let mut stmts = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    let mut quote: Option<u8> = None;
    let mut dollar_tag: Option<Vec<u8>> = None;

    while i < bytes.len() {
        if let Some(ref tag) = dollar_tag {
            if bytes[i..].starts_with(tag) {
                i += tag.len();
                dollar_tag = None;
            } else {
                i += 1;
            }
            continue;
        }
        if let Some(q) = quote {
            if bytes[i] == b'\\' && q != b'`' && i + 1 < bytes.len() {
                i += 2;
                continue;
            }
            if bytes[i] == q {
                if i + 1 < bytes.len() && bytes[i + 1] == q {
                    i += 2;
                    continue;
                }
                quote = None;
            }
            i += 1;
            continue;
        }
        let b = bytes[i];
        if b == b'-' && i + 1 < bytes.len() && bytes[i + 1] == b'-' {
            i = skip_until_newline(bytes, i + 2);
            continue;
        }
        if allow_hash_comment && b == b'#' {
            i = skip_until_newline(bytes, i + 1);
            continue;
        }
        if b == b'/' && i + 1 < bytes.len() && bytes[i + 1] == b'*' {
            i = skip_block_comment(bytes, i + 2);
            continue;
        }
        if matches!(b, b'\'' | b'"' | b'`') {
            quote = Some(b);
            i += 1;
            continue;
        }
        if b == b'$' {
            if let Some(tag) = parse_dollar_tag(&bytes[i..]) {
                i += tag.len();
                dollar_tag = Some(tag);
                continue;
            }
        }
        if b == b';' {
            push_trimmed(&sql[start..i], &mut stmts);
            start = i + 1;
        }
        i += 1;
    }
    push_trimmed(&sql[start..], &mut stmts);
    stmts
}

fn find_closing_brace(bytes: &[u8], start: usize) -> Option<usize> {
    let mut depth = 1usize;
    let mut i = start;
    while i < bytes.len() {
        match bytes[i] {
            b'{' => depth += 1,
            b'}' => {
                depth -= 1;
                if depth == 0 {
                    return Some(i);
                }
            }
            _ => {}
        }
        i += 1;
    }
    None
}

fn next_char_end(s: &str, i: usize) -> usize {
    let ch = s[i..].chars().next().expect("valid char boundary");
    i + ch.len_utf8()
}

fn skip_until_newline(bytes: &[u8], mut i: usize) -> usize {
    while i < bytes.len() && bytes[i] != b'\n' {
        i += 1;
    }
    i
}

fn skip_block_comment(bytes: &[u8], mut i: usize) -> usize {
    while i + 1 < bytes.len() {
        if bytes[i] == b'*' && bytes[i + 1] == b'/' {
            return i + 2;
        }
        i += 1;
    }
    bytes.len()
}

fn parse_dollar_tag(rest: &[u8]) -> Option<Vec<u8>> {
    if rest.len() < 2 || rest[0] != b'$' {
        return None;
    }
    if rest[1] == b'$' {
        return Some(b"$$".to_vec());
    }
    if !(rest[1].is_ascii_alphabetic() || rest[1] == b'_') {
        return None;
    }
    let end = rest[2..]
        .iter()
        .position(|&c| !(c.is_ascii_alphanumeric() || c == b'_'))
        .map(|k| k + 2)?;
    (rest.get(end) == Some(&b'$')).then(|| rest[..=end].to_vec())
}

fn push_trimmed(chunk: &str, out: &mut Vec<String>) {
    let t = chunk.trim();
    if !t.is_empty() {
        out.push(t.to_string());
    }
}
