use serde_json::json;

use crate::extractors::canonicalize_http_path;

#[derive(Debug, Clone)]
pub(super) enum RewriteRule {
    Prefix {
        from: String,
        to: String,
    },
    Strip {
        from: String,
        strip_n: usize,
    },
    Capture {
        prefix: String,
        suffix: String,
        cap_name: String,
        repl: String,
        single_seg: bool,
    },
}

impl RewriteRule {
    pub(super) fn apply(&self, path: &str) -> Option<String> {
        match self {
            Self::Prefix { from, to } => seg_prefix(path, from).then(|| {
                let joined = format!(
                    "{}/{}",
                    to.trim_end_matches('/'),
                    path[from.len()..].trim_start_matches('/')
                );
                canonicalize_http_path(&joined)
            }),
            Self::Strip { from, strip_n } => {
                if from != "/" && !seg_prefix(path, from) {
                    return None;
                }
                let segs: Vec<&str> = path.split('/').filter(|s| !s.is_empty()).collect();
                if *strip_n > segs.len() {
                    return None;
                }
                let kept = &segs[*strip_n..];
                Some(if kept.is_empty() {
                    "/".into()
                } else {
                    canonicalize_http_path(&format!("/{}", kept.join("/")))
                })
            }
            Self::Capture {
                prefix,
                suffix,
                cap_name,
                repl,
                single_seg,
            } => {
                let after = strip_prefix_or_regex(path, prefix.as_str())?;
                let captured = if suffix.is_empty() {
                    after
                } else {
                    after.strip_suffix(suffix.as_str())?
                };
                if *single_seg && captured.contains('/') {
                    return None;
                }
                let mut out = repl
                    .replace("$\\{1}", captured)
                    .replace("${1}", captured)
                    .replace("$1", captured);
                if !cap_name.is_empty() {
                    out = out
                        .replace(&format!("$\\{{{cap_name}}}"), captured)
                        .replace(&format!("${{{cap_name}}}"), captured);
                }
                let out = if out.starts_with("//") {
                    format!("/{}", out.trim_start_matches('/'))
                } else {
                    out
                };
                Some(canonicalize_http_path(&out))
            }
        }
    }

    pub(super) fn edge_meta(&self, source: &str) -> (String, serde_json::Value) {
        match self {
            Self::Prefix { from, to } => (
                canonicalize_http_path(from),
                json!({ "source": source, "from": from, "to": to, "rule_kind": "prefix" }),
            ),
            Self::Strip { from, strip_n } => (
                canonicalize_http_path(from),
                json!({ "source": source, "from": from, "strip_prefix": strip_n, "rule_kind": "strip" }),
            ),
            Self::Capture { prefix, repl, .. } => (
                canonicalize_http_path(prefix),
                json!({ "source": source, "from": prefix, "to": repl, "rule_kind": "capture" }),
            ),
        }
    }
}

pub(super) fn seg_prefix(path: &str, pref: &str) -> bool {
    !pref.is_empty() && pref != "/" && (path == pref || path.starts_with(&format!("{pref}/")))
}

pub(super) fn parse_capture_rule(raw_pat: &str, raw_repl: &str) -> Option<RewriteRule> {
    let unesc = raw_pat.trim().trim_matches(['"', '\'']).replace(r"\/", "/");
    let trimmed = unesc.trim_start_matches('^').trim_end_matches('$');
    let repl = raw_repl.trim().trim_matches(['"', '\'']).to_string();
    let Some(lp) = trimmed.find('(') else {
        let from = canonicalize_http_path(&trimmed.replace(r"\.", "."));
        return (from != "/").then_some(RewriteRule::Prefix { from, to: repl });
    };
    let rp = trimmed[lp..].find(')').map(|k| lp + k)?;
    let (prefix, inner, suffix) = (
        trimmed[..lp].to_string(),
        &trimmed[lp + 1..rp],
        trimmed[rp + 1..].replace(r"\.", "."),
    );
    let (cap_name, pat) = if let Some(rest) = inner
        .strip_prefix("?P<")
        .or_else(|| inner.strip_prefix("?<"))
    {
        let gt = rest.find('>')?;
        (rest[..gt].to_string(), &rest[gt + 1..])
    } else {
        (String::new(), inner)
    };
    prefix.starts_with('/').then_some(RewriteRule::Capture {
        prefix,
        suffix,
        cap_name,
        repl,
        single_seg: matches!(pat, "[^/]+" | "[^/]*"),
    })
}

fn strip_prefix_or_regex<'a>(path: &'a str, prefix: &str) -> Option<&'a str> {
    if !prefix.contains(['[', '{', '\\', '+', '*', '?']) {
        return path.strip_prefix(prefix);
    }
    let p_chars: Vec<char> = prefix.chars().collect();
    let mut atoms = Vec::new();
    let mut pi = 0usize;
    while pi < p_chars.len() {
        let (alen, atom) = parse_regex_atom(&p_chars, pi)?;
        let (qlen, min_rep, max_rep) = parse_regex_quantifier(&p_chars, pi + alen);
        atoms.push((atom, min_rep, max_rep));
        pi += alen + qlen;
    }
    let s_chars: Vec<(usize, char)> = path.char_indices().collect();
    let mut steps = 0usize;
    let end_idx = match_atoms(&atoms, &s_chars, 0, 0, &mut steps)?;
    let byte_off = s_chars.get(end_idx).map_or(path.len(), |&(off, _)| off);
    Some(&path[byte_off..])
}

fn match_atoms(
    atoms: &[(RxAtom, usize, usize)],
    s: &[(usize, char)],
    ai: usize,
    si: usize,
    steps: &mut usize,
) -> Option<usize> {
    *steps += 1;
    if *steps > 4096 {
        return None;
    }
    let Some((atom, min_rep, max_rep)) = atoms.get(ai) else {
        return Some(si);
    };
    let mut matched = 0usize;
    while matched < *max_rep && si + matched < s.len() && atom_matches(atom, s[si + matched].1) {
        matched += 1;
    }
    if matched < *min_rep {
        return None;
    }
    for rep in (*min_rep..=matched).rev() {
        if let Some(end) = match_atoms(atoms, s, ai + 1, si + rep, steps) {
            return Some(end);
        }
    }
    None
}

enum ClassItem {
    Single(char),
    Range(char, char),
    Digit,
    Word,
    Space,
}

enum RxAtom {
    Lit(char),
    AnyNonSlash,
    Digit,
    Word,
    Space,
    Class { neg: bool, items: Vec<ClassItem> },
}

fn parse_regex_atom(p: &[char], i: usize) -> Option<(usize, RxAtom)> {
    match p[i] {
        '\\' => {
            let next = *p.get(i + 1)?;
            let atom = match next {
                'd' => RxAtom::Digit,
                'w' => RxAtom::Word,
                's' => RxAtom::Space,
                c => RxAtom::Lit(c),
            };
            Some((2, atom))
        }
        '[' => {
            let mut j = i + 1;
            let neg = p.get(j) == Some(&'^');
            if neg {
                j += 1;
            }
            let mut items = Vec::new();
            while j < p.len() && p[j] != ']' {
                let (c1, step1) = parse_class_unit(p, j)?;
                if let ClassItem::Single(start) = c1 {
                    if p.get(j + step1) == Some(&'-')
                        && p.get(j + step1 + 1).is_some_and(|&c| c != ']')
                    {
                        let (c2, step2) = parse_class_unit(p, j + step1 + 1)?;
                        if let ClassItem::Single(end) = c2 {
                            items.push(ClassItem::Range(start, end));
                            j += step1 + 1 + step2;
                            continue;
                        }
                    }
                    items.push(ClassItem::Single(start));
                } else {
                    items.push(c1);
                }
                j += step1;
            }
            (j < p.len()).then_some((j + 1 - i, RxAtom::Class { neg, items }))
        }
        '.' => Some((1, RxAtom::AnyNonSlash)),
        c => Some((1, RxAtom::Lit(c))),
    }
}

fn parse_class_unit(p: &[char], i: usize) -> Option<(ClassItem, usize)> {
    if p[i] == '\\' {
        let next = *p.get(i + 1)?;
        let item = match next {
            'd' => ClassItem::Digit,
            'w' => ClassItem::Word,
            's' => ClassItem::Space,
            c => ClassItem::Single(c),
        };
        Some((item, 2))
    } else {
        Some((ClassItem::Single(p[i]), 1))
    }
}

fn parse_regex_quantifier(p: &[char], i: usize) -> (usize, usize, usize) {
    let Some(&ch) = p.get(i) else {
        return (0, 1, 1);
    };
    match ch {
        '?' => (1, 0, 1),
        '+' => (1, 1, usize::MAX),
        '*' => (1, 0, usize::MAX),
        '{' => {
            let Some(close_rel) = p[i + 1..].iter().position(|&c| c == '}') else {
                return (0, 1, 1);
            };
            let inner: String = p[i + 1..i + 1 + close_rel].iter().collect();
            if let Some((a, b)) = inner.split_once(',') {
                let min_r = a.trim().parse::<usize>().ok();
                let max_r = if b.trim().is_empty() {
                    Some(usize::MAX)
                } else {
                    b.trim().parse::<usize>().ok()
                };
                if let (Some(mn), Some(mx)) = (min_r, max_r) {
                    return (close_rel + 2, mn, mx);
                }
            } else if let Ok(exact) = inner.trim().parse::<usize>() {
                return (close_rel + 2, exact, exact);
            }
            (0, 1, 1)
        }
        _ => (0, 1, 1),
    }
}

fn atom_matches(atom: &RxAtom, c: char) -> bool {
    match atom {
        RxAtom::Lit(x) => c == *x,
        RxAtom::AnyNonSlash => c != '/',
        RxAtom::Digit => c.is_ascii_digit(),
        RxAtom::Word => c.is_ascii_alphanumeric() || c == '_',
        RxAtom::Space => c.is_whitespace(),
        RxAtom::Class { neg, items } => {
            let hit = items.iter().any(|it| match it {
                ClassItem::Single(x) => c == *x,
                ClassItem::Range(a, b) => c >= *a && c <= *b,
                ClassItem::Digit => c.is_ascii_digit(),
                ClassItem::Word => c.is_ascii_alphanumeric() || c == '_',
                ClassItem::Space => c.is_whitespace(),
            });
            hit != *neg
        }
    }
}
