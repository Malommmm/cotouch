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
    let unesc = raw_pat
        .trim()
        .trim_matches(['"', '\''])
        .replace(r"\/", "/")
        .replace(r"\.", ".");
    let trimmed = unesc.trim_start_matches('^').trim_end_matches('$');
    let repl = raw_repl.trim().trim_matches(['"', '\'']).to_string();
    let Some(lp) = trimmed.find('(') else {
        let from = canonicalize_http_path(trimmed);
        return (from != "/").then_some(RewriteRule::Prefix { from, to: repl });
    };
    let rp = trimmed[lp..].find(')').map(|k| lp + k)?;
    let (prefix, inner, suffix) = (
        trimmed[..lp].to_string(),
        &trimmed[lp + 1..rp],
        trimmed[rp + 1..].to_string(),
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
    let pb = prefix.as_bytes();
    let sb = path.as_bytes();
    let mut pi = 0usize;
    let mut si = 0usize;
    while pi < pb.len() {
        let (atom_len, atom) = parse_regex_atom(pb, pi)?;
        let (q_len, min_rep, max_rep) = parse_regex_quantifier(pb, pi + atom_len);
        let mut count = 0usize;
        while count < max_rep && si < sb.len() && atom_matches(&atom, sb[si]) {
            si += 1;
            count += 1;
        }
        if count < min_rep {
            return None;
        }
        pi += atom_len + q_len;
    }
    Some(&path[si..])
}

enum RxAtom<'a> {
    Lit(u8),
    AnyNonSlash,
    Digit,
    Word,
    Class(&'a [u8]),
}

fn parse_regex_atom(pb: &[u8], i: usize) -> Option<(usize, RxAtom<'_>)> {
    match pb[i] {
        b'\\' => {
            let next = *pb.get(i + 1)?;
            let atom = match next {
                b'd' => RxAtom::Digit,
                b'w' => RxAtom::Word,
                c => RxAtom::Lit(c),
            };
            Some((2, atom))
        }
        b'[' => {
            let mut j = i + 1;
            while j < pb.len() && pb[j] != b']' {
                j += if pb[j] == b'\\' { 2 } else { 1 };
            }
            (j < pb.len()).then_some((j + 1 - i, RxAtom::Class(&pb[i + 1..j])))
        }
        b'.' => Some((1, RxAtom::AnyNonSlash)),
        c => Some((1, RxAtom::Lit(c))),
    }
}

fn parse_regex_quantifier(pb: &[u8], i: usize) -> (usize, usize, usize) {
    let Some(&b) = pb.get(i) else {
        return (0, 1, 1);
    };
    match b {
        b'?' => (1, 0, 1),
        b'+' => (1, 1, usize::MAX),
        b'*' => (1, 0, usize::MAX),
        b'{' => {
            let Some(close_rel) = pb[i + 1..].iter().position(|&c| c == b'}') else {
                return (0, 1, 1);
            };
            let inner = std::str::from_utf8(&pb[i + 1..i + 1 + close_rel]).unwrap_or("");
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

fn atom_matches(atom: &RxAtom<'_>, c: u8) -> bool {
    match atom {
        RxAtom::Lit(x) => c == *x,
        RxAtom::AnyNonSlash => c != b'/',
        RxAtom::Digit => c.is_ascii_digit(),
        RxAtom::Word => c.is_ascii_alphanumeric() || c == b'_',
        RxAtom::Class(cls) => {
            let (neg, body) = match cls.first() {
                Some(&b'^') => (true, &cls[1..]),
                _ => (false, *cls),
            };
            let mut hit = false;
            let mut k = 0usize;
            while k < body.len() {
                if k + 2 < body.len() && body[k + 1] == b'-' {
                    if c >= body[k] && c <= body[k + 2] {
                        hit = true;
                        break;
                    }
                    k += 3;
                } else if body[k] == c {
                    hit = true;
                    break;
                } else {
                    k += 1;
                }
            }
            hit != neg
        }
    }
}
