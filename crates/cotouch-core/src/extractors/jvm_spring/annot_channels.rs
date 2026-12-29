use std::collections::HashMap;

use super::extract_string_values;
use crate::extractors::jvm_model::annotation_simple_name;
use crate::extractors::jvm_spring::{ChannelHit, ChannelKind};

pub(in crate::extractors::jvm_spring) fn extract_channel_anns(
    annotations: &[String],
    line: usize,
) -> Vec<ChannelHit> {
    let mut hits = Vec::new();
    let empty = HashMap::new();
    let push_all = |hits: &mut Vec<ChannelHit>, ks: Vec<String>, kind: ChannelKind, op| {
        hits.extend(ks.into_iter().map(|key| ChannelHit {
            kind,
            key,
            op,
            line,
        }));
    };
    for raw in annotations {
        match annotation_simple_name(raw).as_str() {
            "Cacheable" => push_all(
                &mut hits,
                extract_string_values(raw, &["value", "cacheNames"], true, &empty),
                ChannelKind::CacheRead,
                "get",
            ),
            "CacheEvict" => push_all(
                &mut hits,
                extract_string_values(raw, &["value", "cacheNames"], true, &empty),
                ChannelKind::CacheEvict,
                "evict",
            ),
            "CachePut" => push_all(
                &mut hits,
                extract_string_values(raw, &["value", "cacheNames"], true, &empty),
                ChannelKind::CacheEvict,
                "put",
            ),
            "DistributedLock" => push_all(
                &mut hits,
                extract_string_values(raw, &["value", "key", "name"], true, &empty),
                ChannelKind::Lock,
                "lock",
            ),
            "RabbitListener" => push_all(
                &mut hits,
                extract_string_values(raw, &["queues", "queuesToDeclare"], false, &empty),
                ChannelKind::ConsumeEvent,
                "consume",
            ),
            "KafkaListener" => push_all(
                &mut hits,
                extract_string_values(raw, &["topics"], false, &empty),
                ChannelKind::ConsumeEvent,
                "consume",
            ),
            "RocketMQMessageListener" => push_all(
                &mut hits,
                extract_string_values(raw, &["topic"], false, &empty),
                ChannelKind::ConsumeEvent,
                "consume",
            ),
            _ => {}
        }
    }
    hits
}

pub(in crate::extractors::jvm_spring) fn sanitize_sql(raw: &str) -> String {
    let mut s = raw.to_string();
    for tag in [
        "<script>",
        "</script>",
        "<where>",
        "</where>",
        "<set>",
        "</set>",
    ] {
        s = s.replace(tag, " ");
    }
    let chars: Vec<char> = s.chars().collect();
    let (mut out, mut i, mut in_q) = (String::with_capacity(s.len()), 0usize, None::<char>);
    while i < chars.len() {
        let c = chars[i];
        if let Some(q) = in_q {
            out.push(c);
            if c == '\\' && i + 1 < chars.len() {
                out.push(chars[i + 1]);
                i += 2;
                continue;
            }
            if c == q {
                in_q = None;
            }
            i += 1;
            continue;
        }
        let prev = i.checked_sub(1).map(|k| chars[k]);
        let next = chars.get(i + 1).copied();
        if c == '\'' || c == '"' {
            in_q = Some(c);
            out.push(c);
            i += 1;
        } else if (c == '#' || c == '$') && next == Some('{') {
            out.push('?');
            i += 2;
            while i < chars.len() && chars[i] != '}' {
                i += 1;
            }
            i = (i + 1).min(chars.len());
        } else if c == '<' && next.is_some_and(|ch| ch.is_ascii_alphabetic() || ch == '/') {
            out.push(' ');
            while i < chars.len() && chars[i] != '>' {
                i += 1;
            }
            i = (i + 1).min(chars.len());
        } else if c == ':'
            && prev != Some(':')
            && next.is_some_and(|ch| ch.is_ascii_alphabetic() || ch == '_')
        {
            out.push('?');
            i += 1;
            while i < chars.len() && (chars[i].is_ascii_alphanumeric() || chars[i] == '_') {
                i += 1;
            }
        } else {
            out.push(c);
            i += 1;
        }
    }
    out
}

pub(in crate::extractors::jvm_spring) fn split_top_level_plus(expr: &str) -> Vec<String> {
    let (mut out, mut cur, mut in_q, mut escaped, mut paren_depth) =
        (Vec::new(), String::new(), None::<char>, false, 0usize);
    for c in expr.chars() {
        match in_q {
            Some(q) => {
                if escaped {
                    escaped = false;
                } else if c == '\\' {
                    escaped = true;
                } else if c == q {
                    in_q = None;
                }
            }
            None if c == '"' || c == '\'' => in_q = Some(c),
            None if c == '(' => paren_depth += 1,
            None if c == ')' => paren_depth = paren_depth.saturating_sub(1),
            None if c == '+' && paren_depth == 0 => {
                if !cur.trim().is_empty() {
                    out.push(cur.trim().to_string());
                }
                cur.clear();
                continue;
            }
            None => {}
        }
        cur.push(c);
    }
    if !cur.trim().is_empty() {
        out.push(cur.trim().to_string());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::sanitize_sql;
    use crate::extractors::jvm_spring::annot::resolve_str_expr;
    use std::collections::HashMap;

    #[test]
    fn test_sanitize_sql_preserves_utf8_and_pg_casts() {
        let raw = "UPDATE trade_order SET state = '已支付', uid = :uid WHERE id::bigint = #{id} /* 中文注释 */";
        let got = sanitize_sql(raw);
        assert!(got.contains("'已支付'"), "UTF-8 literal corrupted: {got}");
        assert!(
            got.contains("/* 中文注释 */"),
            "UTF-8 comment corrupted: {got}"
        );
        assert!(got.contains("id::bigint"), "PG cast corrupted: {got}");
        assert!(!got.contains("id:?"), "PG cast turned into param: {got}");
        assert!(got.contains("uid = ?"), "named param not sanitized: {got}");
        assert!(got.contains("= ?"), "MyBatis param not sanitized: {got}");
    }

    #[test]
    fn test_resolve_str_expr_no_stack_overflow_on_quoted_plus() {
        let consts = HashMap::new();
        assert_eq!(
            resolve_str_expr(r#"normalizeName(tableName.split("\\s+", 2)[0])"#, &consts),
            None
        );
        assert_eq!(resolve_str_expr(r#"foo("\\") + "bar""#, &consts), None);
        assert_eq!(
            resolve_str_expr(r#""/api/" + "orders""#, &consts),
            Some("/api/orders".to_string())
        );
    }
}
