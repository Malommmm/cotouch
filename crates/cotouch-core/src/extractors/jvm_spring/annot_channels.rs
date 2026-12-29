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
    let bytes = s.as_bytes();
    let (mut out, mut i, mut in_q) = (String::with_capacity(s.len()), 0usize, None::<u8>);
    while i < bytes.len() {
        let b = bytes[i];
        if let Some(q) = in_q {
            out.push(b as char);
            if b == q && (i == 0 || bytes[i - 1] != b'\\') {
                in_q = None;
            }
            i += 1;
            continue;
        }
        if b == b'\'' || b == b'"' {
            in_q = Some(b);
            out.push(b as char);
            i += 1;
        } else if (b == b'#' || b == b'$') && bytes.get(i + 1) == Some(&b'{') {
            out.push('?');
            i += 2;
            while i < bytes.len() && bytes[i] != b'}' {
                i += 1;
            }
            i = (i + 1).min(bytes.len());
        } else if b == b'<'
            && bytes
                .get(i + 1)
                .is_some_and(|c| c.is_ascii_alphabetic() || *c == b'/')
        {
            out.push(' ');
            while i < bytes.len() && bytes[i] != b'>' {
                i += 1;
            }
            i = (i + 1).min(bytes.len());
        } else if b == b':'
            && bytes
                .get(i + 1)
                .is_some_and(|c| c.is_ascii_alphabetic() || *c == b'_')
        {
            out.push('?');
            i += 1;
            while i < bytes.len() && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                i += 1;
            }
        } else {
            out.push(b as char);
            i += 1;
        }
    }
    out
}

pub(in crate::extractors::jvm_spring) fn split_top_level_plus(expr: &str) -> Vec<String> {
    let (mut out, mut cur, mut in_q, mut prev) = (Vec::new(), String::new(), None::<char>, '\0');
    for c in expr.chars() {
        match in_q {
            Some(q) if c == q && prev != '\\' => in_q = None,
            Some(_) => {}
            None if c == '"' || c == '\'' => in_q = Some(c),
            None if c == '+' => {
                if !cur.trim().is_empty() {
                    out.push(cur.trim().to_string());
                }
                cur.clear();
                prev = c;
                continue;
            }
            None => {}
        }
        cur.push(c);
        prev = c;
    }
    if !cur.trim().is_empty() {
        out.push(cur.trim().to_string());
    }
    out
}
