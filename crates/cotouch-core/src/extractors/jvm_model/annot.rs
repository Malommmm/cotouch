use super::meta::simple_type_name;

pub(super) fn ann_body(raw: &str) -> Option<&str> {
    let (l, r) = (raw.find('(')?, raw.rfind(')')?);
    (r > l).then_some(&raw[l + 1..r])
}

fn unquote_str(val: &str) -> Option<String> {
    let s = val.trim();
    (s.len() >= 2 && s.starts_with('"') && s.ends_with('"'))
        .then(|| s[1..s.len() - 1].trim_matches('`').to_string())
}

pub(crate) fn extract_string_arg(raw: &str, keys: &[&str], positional: bool) -> Option<String> {
    for (idx, part) in split_top_level_args(ann_body(raw)?).into_iter().enumerate() {
        let p = part.trim();
        if let Some((k, v)) = p.split_once('=') {
            if keys.contains(&k.trim()) {
                return unquote_str(v);
            }
        } else if positional && idx == 0 {
            return unquote_str(p);
        }
    }
    None
}

pub(super) fn has_bool_arg_false(raw: &str, key: &str) -> bool {
    ann_body(raw).is_some_and(|body| {
        split_top_level_args(body).into_iter().any(|p| {
            p.split_once('=')
                .is_some_and(|(k, v)| k.trim() == key && v.trim() == "false")
        })
    })
}

pub(super) fn extract_class_arg(raw: &str, keys: &[&str]) -> Option<String> {
    for part in split_top_level_args(ann_body(raw)?) {
        let Some((k, v)) = part.split_once('=') else {
            continue;
        };
        if !keys.contains(&k.trim()) {
            continue;
        }
        let val = v.trim();
        let cls = val
            .strip_suffix(".class")
            .or_else(|| val.strip_suffix("::class"))
            .unwrap_or(val)
            .trim();
        if !cls.is_empty() {
            return Some(simple_type_name(cls));
        }
    }
    None
}

pub(super) fn has_json_format_string_shape(raw: &str) -> bool {
    ann_body(raw).is_some_and(|body| {
        split_top_level_args(body).into_iter().any(|p| {
            p.split_once('=').is_some_and(|(k, v)| {
                k.trim() == "shape" && v.trim().rsplit('.').next() == Some("STRING")
            })
        })
    })
}

pub(super) fn split_top_level_args(text: &str) -> Vec<String> {
    let (mut parts, mut cur, chars): (Vec<String>, String, Vec<char>) =
        (Vec::new(), String::new(), text.chars().collect());
    let (mut dp, mut db, mut dk, mut da, mut i) = (0usize, 0usize, 0usize, 0usize, 0usize);
    while i < chars.len() {
        let c = chars[i];
        if c == '"' || c == '\'' {
            let start = i;
            if c == '"' && i + 2 < chars.len() && chars[i + 1] == '"' && chars[i + 2] == '"' {
                i += 3;
                while i + 2 < chars.len()
                    && !(chars[i] == '"' && chars[i + 1] == '"' && chars[i + 2] == '"')
                {
                    i += 1;
                }
                i = (i + 3).min(chars.len());
            } else {
                i += 1;
                while i < chars.len() {
                    if chars[i] == '\\' {
                        i = (i + 2).min(chars.len());
                    } else if chars[i] == c {
                        i += 1;
                        break;
                    } else {
                        i += 1;
                    }
                }
            }
            cur.extend(&chars[start..i]);
            continue;
        }
        match c {
            '(' => dp += 1,
            ')' => dp = dp.saturating_sub(1),
            '[' => db += 1,
            ']' => db = db.saturating_sub(1),
            '{' => dk += 1,
            '}' => dk = dk.saturating_sub(1),
            '<' => da += 1,
            '>' => da = da.saturating_sub(1),
            ',' if dp == 0 && db == 0 && dk == 0 && da == 0 => {
                if !cur.trim().is_empty() {
                    parts.push(cur.trim().to_string());
                }
                cur.clear();
                i += 1;
                continue;
            }
            _ => {}
        }
        cur.push(c);
        i += 1;
    }
    if !cur.trim().is_empty() {
        parts.push(cur.trim().to_string());
    }
    parts
}
