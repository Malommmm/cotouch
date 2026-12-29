use serde::Deserialize;
use serde_yaml::Value as YamlValue;

use super::rules::{parse_capture_rule, RewriteRule};
use crate::extractors::canonicalize_http_path;

pub(super) fn parse_spring_yaml(src: &str) -> (Option<String>, Vec<(usize, RewriteRule)>) {
    let (mut ctx_path, mut rules) = (None, Vec::new());
    for doc in serde_yaml::Deserializer::from_str(src) {
        let Ok(val) = YamlValue::deserialize(doc) else {
            break;
        };
        if ctx_path.is_none() {
            ctx_path = val
                .get("server")
                .and_then(|s| s.get("servlet"))
                .and_then(|s| s.get("context-path"))
                .and_then(YamlValue::as_str)
                .map(String::from);
        }
        let Some(routes) = val
            .get("spring")
            .and_then(|s| s.get("cloud"))
            .and_then(|s| s.get("gateway"))
            .and_then(|s| s.get("routes"))
            .and_then(YamlValue::as_sequence)
        else {
            continue;
        };
        for route in routes {
            let mut paths = Vec::new();
            if let Some(preds) = route.get("predicates").and_then(YamlValue::as_sequence) {
                for p in preds {
                    extract_scg_paths(p, &mut paths);
                }
            }
            if let Some(filters) = route.get("filters").and_then(YamlValue::as_sequence) {
                for f in filters {
                    extract_scg_filter(f, &paths, &mut rules);
                }
            }
        }
    }
    (ctx_path, rules)
}

fn extract_scg_paths(node: &YamlValue, out: &mut Vec<String>) {
    if let Some(s) = node.as_str() {
        if let Some(rest) = s.trim().strip_prefix("Path=") {
            for p in rest.split(',').map(str::trim).filter(|p| !p.is_empty()) {
                out.push(scg_pattern_prefix(p));
            }
        }
    } else if let Some(map) = node.as_mapping() {
        if map.get("name").and_then(YamlValue::as_str) == Some("Path") {
            if let Some(args) = map.get("args").and_then(YamlValue::as_mapping) {
                for v in args.values().filter_map(YamlValue::as_str) {
                    out.push(scg_pattern_prefix(v));
                }
            }
        }
    }
}

fn scg_pattern_prefix(pat: &str) -> String {
    let base = pat
        .split("/**")
        .next()
        .unwrap_or(pat)
        .split("/*")
        .next()
        .unwrap_or(pat);
    canonicalize_http_path(base)
}

fn extract_scg_filter(node: &YamlValue, paths: &[String], out: &mut Vec<(usize, RewriteRule)>) {
    if let Some(s) = node.as_str() {
        let t = s.trim();
        if let Some(n) = t
            .strip_prefix("StripPrefix=")
            .and_then(|v| v.trim().parse::<usize>().ok())
        {
            push_strip_rules(paths, n, out);
        } else if let Some((pat, repl)) = t
            .strip_prefix("RewritePath=")
            .and_then(|v| v.split_once(','))
        {
            if let Some(r) = parse_capture_rule(pat, repl) {
                out.push((1, r));
            }
        } else if let Some(pref) = t.strip_prefix("PrefixPath=") {
            push_prefix_path_rules(paths, pref.trim(), out);
        }
    } else if let Some(map) = node.as_mapping() {
        let Some(args) = map.get("args").and_then(YamlValue::as_mapping) else {
            return;
        };
        match map.get("name").and_then(YamlValue::as_str) {
            Some("StripPrefix") => {
                let n = args
                    .get("parts")
                    .or_else(|| args.get("_genkey_0"))
                    .and_then(|v| {
                        v.as_u64()
                            .map(|u| u as usize)
                            .or_else(|| v.as_str().and_then(|s| s.trim().parse().ok()))
                    });
                if let Some(n) = n {
                    push_strip_rules(paths, n, out);
                }
            }
            Some("RewritePath") => {
                let pat = args
                    .get("regexp")
                    .or_else(|| args.get("_genkey_0"))
                    .and_then(YamlValue::as_str);
                let repl = args
                    .get("replacement")
                    .or_else(|| args.get("_genkey_1"))
                    .and_then(YamlValue::as_str);
                if let (Some(p), Some(r)) = (pat, repl) {
                    if let Some(rule) = parse_capture_rule(p, r) {
                        out.push((1, rule));
                    }
                }
            }
            Some("PrefixPath") => {
                if let Some(pref) = args
                    .get("prefix")
                    .or_else(|| args.get("_genkey_0"))
                    .and_then(YamlValue::as_str)
                {
                    push_prefix_path_rules(paths, pref.trim(), out);
                }
            }
            _ => {}
        }
    }
}

fn push_strip_rules(paths: &[String], strip_n: usize, out: &mut Vec<(usize, RewriteRule)>) {
    if strip_n == 0 {
        return;
    }
    if paths.is_empty() {
        out.push((
            1,
            RewriteRule::Strip {
                from: "/".into(),
                strip_n,
            },
        ));
    } else {
        for p in paths {
            out.push((
                1,
                RewriteRule::Strip {
                    from: p.clone(),
                    strip_n,
                },
            ));
        }
    }
}

fn push_prefix_path_rules(paths: &[String], pref: &str, out: &mut Vec<(usize, RewriteRule)>) {
    let p = canonicalize_http_path(pref);
    if p == "/" {
        return;
    }
    for from in paths {
        if from != "/" {
            out.push((
                1,
                RewriteRule::Prefix {
                    from: from.clone(),
                    to: format!("{p}{from}"),
                },
            ));
        }
    }
}

pub(super) fn parse_props_context_path(src: &str) -> Option<String> {
    src.lines()
        .map(str::trim)
        .filter(|l| !l.is_empty() && !l.starts_with('#') && !l.starts_with('!'))
        .find_map(|l| {
            let (k, v) = l.split_once('=')?;
            (k.trim() == "server.servlet.context-path").then(|| v.trim().to_string())
        })
}

#[cfg(test)]
mod tests {
    use super::parse_spring_yaml;

    #[test]
    fn test_invalid_maven_placeholder_yaml_terminates() {
        let src = "server:\n  port: 9999\nspring:\n  cloud:\n    nacos:\n      config:\n        server-addr: @config.server-addr@\n";
        let (_ctx, rules) = parse_spring_yaml(src);
        assert!(rules.is_empty());
    }
}
