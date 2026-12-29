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
                let after = path.strip_prefix(prefix.as_str())?;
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
