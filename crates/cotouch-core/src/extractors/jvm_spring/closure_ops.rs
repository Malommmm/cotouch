use std::collections::{BTreeSet, HashMap};

use serde_json::json;

use crate::extractors::jvm_model::simple_type_name;
use crate::extractors::jvm_spring::{
    make_edge, make_node, CallSite, ChannelHit, ChannelKind, ParsedMethod, ParsedType, TypeIndex,
    UnitCollector,
};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

pub(super) struct ChannelSymbols {
    qual_consts: HashMap<String, String>,
    enum_mq_keys: HashMap<String, Vec<String>>,
}

pub(super) fn build_channel_symbols(idx: &TypeIndex<'_>) -> ChannelSymbols {
    let (mut qual_consts, mut enum_mq_keys) = (HashMap::new(), HashMap::new());
    for t in idx.types {
        for (k, v) in &t.str_consts {
            qual_consts.insert(format!("{}.{k}", t.simple_name), v.clone());
        }
        for (ec, vals) in &t.enum_arg_strs {
            let mut qs = BTreeSet::new();
            for v in vals {
                let norm = strip_mq_delay_affix(v);
                if norm.contains('.') || norm.contains('-') || norm.contains('_') {
                    qs.insert(norm);
                }
            }
            if !qs.is_empty() {
                enum_mq_keys.insert(format!("{}.{ec}", t.simple_name), qs.into_iter().collect());
            }
        }
    }
    ChannelSymbols {
        qual_consts,
        enum_mq_keys,
    }
}

fn strip_mq_delay_affix(raw: &str) -> String {
    let mut s = raw.trim();
    loop {
        let low = s.to_ascii_lowercase();
        let matched = [
            ".ttl", ".delay", ".delayed", ".dlq", ".dlx", ".dead", ".retry", "_ttl", "_delay",
            "_delayed", "_dlq", "_dlx", "_dead", "_retry", "-ttl", "-delay", "-delayed", "-dlq",
            "-dlx", "-dead", "-retry",
        ]
        .iter()
        .find(|suf| low.ends_with(*suf) && s.len() > suf.len());
        match matched {
            Some(suf) => s = &s[..s.len() - suf.len()],
            None => return s.to_string(),
        }
    }
}

fn is_qual_const(expr: &str) -> bool {
    let Some((cls, cst)) = expr.split_once('.') else {
        return false;
    };
    !cst.contains('.')
        && cls.chars().next().is_some_and(|c| c.is_ascii_uppercase())
        && cls.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
        && cst.len() >= 2
        && cst
            .chars()
            .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
}

fn resolve_cache_key(ch_sym: &ChannelSymbols, call: &CallSite) -> Option<String> {
    if let Some(s) = &call.first_str_arg {
        return Some(s.clone());
    }
    let raw = call.first_arg_raw.as_deref()?.trim();
    if let Some(v) = ch_sym.qual_consts.get(raw) {
        return Some(v.clone());
    }
    is_qual_const(raw).then(|| raw.to_string())
}

fn resolve_mq_keys(ch_sym: &ChannelSymbols, call: &CallSite) -> Vec<String> {
    if let Some(s) = &call.first_str_arg {
        return vec![s.clone()];
    }
    let Some(raw) = call.first_arg_raw.as_deref().map(str::trim) else {
        return Vec::new();
    };
    if let Some(v) = ch_sym.qual_consts.get(raw) {
        return vec![v.clone()];
    }
    let mut parts = raw.split('.');
    if let (Some(cls), Some(cst)) = (parts.next(), parts.next()) {
        if let Some(qs) = ch_sym.enum_mq_keys.get(&format!("{cls}.{cst}")) {
            return qs.clone();
        }
    }
    Vec::new()
}

pub(super) fn resolve_var_type(t: &ParsedType, m: &ParsedMethod, var: &str) -> Option<String> {
    m.local_vars
        .get(var)
        .cloned()
        .or_else(|| {
            m.params
                .iter()
                .find(|p| p.name == var)
                .map(|p| p.param_type.clone())
        })
        .or_else(|| {
            t.fields
                .iter()
                .chain(t.ctor_params.iter())
                .find(|f| f.name == var)
                .map(|f| f.simple_type.clone())
        })
}

pub(super) fn classify_mp_table_op(
    method: &str,
    tbl: &str,
    reads: &mut BTreeSet<String>,
    writes: &mut BTreeSet<String>,
) {
    if matches!(
        method,
        "insert"
            | "insertBatch"
            | "save"
            | "saveBatch"
            | "saveOrUpdate"
            | "saveOrUpdateBatch"
            | "update"
            | "updateById"
            | "updateBatchById"
            | "delete"
            | "deleteById"
            | "deleteByIds"
            | "deleteByMap"
            | "deleteBatchIds"
            | "remove"
            | "removeById"
            | "removeByIds"
            | "removeByMap"
            | "lambdaUpdate"
    ) {
        writes.insert(tbl.to_string());
    } else if matches!(
        method,
        "selectById"
            | "selectBatchIds"
            | "selectByMap"
            | "selectOne"
            | "selectCount"
            | "selectMaps"
            | "selectMapsPage"
            | "selectObjs"
            | "selectList"
            | "selectPage"
            | "exists"
            | "getById"
            | "getOne"
            | "getMap"
            | "getObj"
            | "list"
            | "listByIds"
            | "listByMap"
            | "listMaps"
            | "listObjs"
            | "page"
            | "pageMaps"
            | "count"
            | "lambdaQuery"
    ) {
        reads.insert(tbl.to_string());
    }
}

pub(super) fn classify_jpa_table_op(
    method: &str,
    tbl: &str,
    reads: &mut BTreeSet<String>,
    writes: &mut BTreeSet<String>,
) {
    if method.starts_with("save") || method.starts_with("delete") || method.starts_with("update") {
        writes.insert(tbl.to_string());
    } else if method.starts_with("find")
        || method.starts_with("get")
        || method.starts_with("read")
        || method.starts_with("query")
        || method.starts_with("count")
        || method.starts_with("exists")
    {
        reads.insert(tbl.to_string());
    }
}

pub(super) fn record_channel_call(
    ch_sym: &ChannelSymbols,
    call: &CallSite,
    recv_type: Option<&str>,
    out: &mut Vec<ChannelHit>,
) {
    let r_raw = call
        .chain_root
        .as_deref()
        .or(call.receiver.as_deref())
        .unwrap_or("");
    let r_low = r_raw.to_ascii_lowercase();
    let t_low = recv_type.unwrap_or("").to_ascii_lowercase();
    if r_raw == "CacheUtils" {
        let hit = match call.method.as_str() {
            "get" => Some((ChannelKind::CacheRead, "get")),
            "put" | "evict" | "clear" => Some((ChannelKind::CacheEvict, "evict")),
            _ => None,
        };
        if let (Some((kind, op)), Some(k)) = (hit, resolve_cache_key(ch_sym, call)) {
            out.push(ChannelHit {
                kind,
                key: k,
                op,
                line: call.line,
            });
        }
        return;
    }
    let is_redis = r_low.contains("redis") || t_low.contains("redis");
    if let Some(parent) = call.chain_parent.as_deref() {
        if matches!(
            parent,
            "opsForValue" | "opsForHash" | "opsForSet" | "opsForList" | "opsForZSet"
        ) {
            if let Some(k) = resolve_cache_key(ch_sym, call) {
                let hit = match call.method.as_str() {
                    "get" | "multiGet" | "members" | "range" | "entries" => {
                        Some((ChannelKind::CacheRead, "get"))
                    }
                    "set" | "setIfAbsent" | "setIfPresent" | "multiSet" | "put" | "putAll"
                    | "putIfAbsent" | "add" | "increment" => Some((ChannelKind::CacheEvict, "set")),
                    "delete" | "remove" => Some((ChannelKind::CacheEvict, "delete")),
                    _ => None,
                };
                if let Some((kind, op)) = hit {
                    out.push(ChannelHit {
                        kind,
                        key: k,
                        op,
                        line: call.line,
                    });
                }
            }
            return;
        }
    }
    if is_redis {
        if let Some(k) = resolve_cache_key(ch_sym, call) {
            if matches!(
                call.method.as_str(),
                "set"
                    | "setEx"
                    | "setIfAbsent"
                    | "setCacheObject"
                    | "setCacheList"
                    | "setCacheMap"
                    | "setCacheSet"
                    | "del"
                    | "delete"
                    | "deleteObject"
                    | "deleteKeys"
                    | "unlink"
                    | "hSet"
                    | "hDel"
            ) {
                let op = if matches!(
                    call.method.as_str(),
                    "del" | "delete" | "deleteObject" | "deleteKeys" | "unlink" | "hDel"
                ) {
                    "delete"
                } else {
                    "set"
                };
                out.push(ChannelHit {
                    kind: ChannelKind::CacheEvict,
                    key: k,
                    op,
                    line: call.line,
                });
            } else if matches!(
                call.method.as_str(),
                "get"
                    | "hasKey"
                    | "getCacheObject"
                    | "getCacheList"
                    | "getCacheMap"
                    | "getCacheSet"
                    | "hGet"
                    | "multiGet"
            ) {
                out.push(ChannelHit {
                    kind: ChannelKind::CacheRead,
                    key: k,
                    op: "get",
                    line: call.line,
                });
            }
        }
    }
    if matches!(
        call.method.as_str(),
        "getLock" | "getFairLock" | "getReadWriteLock" | "getMultiLock"
    ) {
        if let Some(k) = &call.first_str_arg {
            out.push(ChannelHit {
                kind: ChannelKind::Lock,
                key: k.clone(),
                op: "lock",
                line: call.line,
            });
        }
    }
    let is_mq = (r_low.contains("rabbit")
        || t_low.contains("rabbit")
        || r_low.contains("amqp")
        || t_low.contains("amqp"))
        && matches!(
            call.method.as_str(),
            "convertAndSend" | "convertSendAndReceive" | "send"
        )
        || (r_low.contains("kafka") || t_low.contains("kafka")) && call.method == "send"
        || (r_low.contains("rocketmq") || t_low.contains("rocketmq"))
            && matches!(
                call.method.as_str(),
                "convertAndSend" | "syncSend" | "asyncSend" | "sendOneWay" | "send"
            );
    if is_mq {
        for k in resolve_mq_keys(ch_sym, call) {
            out.push(ChannelHit {
                kind: ChannelKind::PublishEvent,
                key: k,
                op: "publish",
                line: call.line,
            });
        }
    }
    if call.method == "publishEvent" {
        if let Some(k) = call.first_arg_type.as_ref().or(call.first_str_arg.as_ref()) {
            out.push(ChannelHit {
                kind: ChannelKind::PublishEvent,
                key: k.clone(),
                op: "publish",
                line: call.line,
            });
        }
    }
}

pub(super) fn class_level_event_hits(t: &ParsedType) -> Vec<ChannelHit> {
    crate::extractors::jvm_spring::annot::extract_channel_anns(&t.annotations, t.start_line)
        .into_iter()
        .filter(|h| h.kind == ChannelKind::ConsumeEvent)
        .collect()
}

pub(super) fn collect_event_listener_channels(m: &ParsedMethod, out: &mut Vec<ChannelHit>) {
    if m.ann_names
        .iter()
        .any(|a| matches!(a.as_str(), "EventListener" | "TransactionalEventListener"))
    {
        if let Some(p) = m.params.first() {
            let ev = simple_type_name(p.param_type.trim_end_matches('?'));
            if !ev.is_empty() {
                out.push(ChannelHit {
                    kind: ChannelKind::ConsumeEvent,
                    key: ev,
                    op: "consume",
                    line: m.start_line,
                });
            }
        }
    }
}

pub(super) fn collect_enum_refs(
    idx: &TypeIndex<'_>,
    t: &ParsedType,
    m: &ParsedMethod,
    out: &mut BTreeSet<String>,
) {
    for r in &m.enum_refs {
        if idx.is_known_enum(r) {
            out.insert(simple_type_name(r));
        }
    }
    for v in &m.switch_vars {
        if let Some(ty) = resolve_var_type(t, m, v) {
            let s = simple_type_name(ty.trim_end_matches('?'));
            if idx.is_known_enum(&s) {
                out.insert(s);
            }
        }
    }
}

pub(super) fn emit_channels(
    collector: &mut UnitCollector,
    qfile: &str,
    owner: &str,
    hits: &[ChannelHit],
) {
    for h in hits {
        let (dst, kind, rel, meta) = match h.kind {
            ChannelKind::CacheRead => (
                format!("cache:{}", h.key),
                NodeKind::CacheKey,
                EdgeRelation::ReadsCache,
                json!({}),
            ),
            ChannelKind::CacheEvict => (
                format!("cache:{}", h.key),
                NodeKind::CacheKey,
                EdgeRelation::EvictsCache,
                json!({"op": h.op}),
            ),
            ChannelKind::Lock => {
                let norm = h.key.strip_prefix("lock:").unwrap_or(&h.key);
                (
                    format!("lock:{norm}"),
                    NodeKind::LockKey,
                    EdgeRelation::LocksKey,
                    json!({}),
                )
            }
            ChannelKind::PublishEvent => (
                format!("topic:{}", h.key),
                NodeKind::EventTopic,
                EdgeRelation::PublishesEvent,
                json!({}),
            ),
            ChannelKind::ConsumeEvent => (
                format!("topic:{}", h.key),
                NodeKind::EventTopic,
                EdgeRelation::ConsumesEvent,
                json!({}),
            ),
        };
        collector.push_node(make_node(
            dst.clone(),
            qfile,
            kind,
            NodeRole::ChannelKey,
            h.key.clone(),
            (h.line, h.line),
            json!({}),
        ));
        collector.push_edge(
            qfile,
            make_edge(owner.to_string(), dst, rel, qfile, h.line, meta),
        );
    }
}
