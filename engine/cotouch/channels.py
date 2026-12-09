"""Method-level symbol slicing (`Class#method` / `file:line`) and invisible enterprise channels (Event/MQ, Cache, Lock)."""
from __future__ import annotations

import ast
import bisect
import collections
import re
from pathlib import Path
from typing import Any

_SCAN_TOKENS_RE = re.compile(
    r'"""[\s\S]*?"""|`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[{}();]'
)
_UPPER_IDENT_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")
_IDENT_RE = re.compile(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\b")
_STR_LIT_RE = re.compile(r'"""([\s\S]*?)"""|"((?:\\.|[^"\\])*)"|\'((?:\\.|[^\'\\])*)\'')
_QUAL_CONST_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\.([A-Z][A-Z0-9_]{1,})\b")
_BARE_CONST_RE = re.compile(r"\b([A-Z][A-Z0-9_]{2,})\b")

_JVM_CONTROL_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "try", "synchronized", "else", "do", "return", "new", "throw",
}
_JVM_METHOD_SIG_RE = re.compile(r"([a-zA-Z_]\w*)\s*\(([^)]*)\)\s*(?:throws\s+[\w.,\s]+)?$")
_JVM_INNER_TYPE_RE = re.compile(r"\b(?:class|interface|enum|record)\s+[A-Za-z_]\w*[^{;]*$")

# Constant & enum string definitions
_JVM_CONST_STR_FIELD_RE = re.compile(
    r'\b(?:static\s+final|final\s+static|String|val|const\s+val)\s+(?:String\s+)?([A-Z][A-Z0-9_]{1,})\s*=\s*"([^"\n]{2,120})"'
)
_JVM_INTERFACE_CONST_STR_RE = re.compile(
    r'^\s*(?:public\s+|static\s+|final\s+)*String\s+([A-Z][A-Z0-9_]{1,})\s*=\s*"([^"\n]{2,120})"\s*;',
    re.M,
)
_JVM_ENUM_ENTRY_RE = re.compile(r"\b([A-Z][A-Z0-9_]{1,})\s*\(([^;{}()\n]{2,240})\)")

# Spring Events
_JVM_EVENT_VAR_DECL_RE = re.compile(
    r"\b([A-Z]\w*Event)\s+([a-z][A-Za-z0-9_]*)\s*=\s*new\s+\1\b"
    r"|\b(?:val|var)\s+([a-z][A-Za-z0-9_]*)\s*(?::\s*([A-Z]\w*Event))?\s*=\s*new\s+([A-Z]\w*Event)\b"
)
_JVM_PUBLISH_NEW_EVENT_RE = re.compile(r"\.\s*publishEvent\s*\(\s*new\s+([A-Z]\w*)\s*\(")
_JVM_PUBLISH_VAR_EVENT_RE = re.compile(r"\.\s*publishEvent\s*\(\s*([a-z][A-Za-z0-9_]*)\s*\)")
_JVM_EVENT_LISTENER_ANNOT_RE = re.compile(
    r"@(?:Transactional)?EventListener(?:\s*\(([^)]*)\))?"
)
_JVM_APP_LISTENER_IMPL_RE = re.compile(r"\bApplicationListener\s*<\s*([A-Z]\w*)\s*>")

# Message Queues (RabbitMQ / Kafka / RocketMQ / JMS / SQS / Redis PubSub)
_JVM_MQ_LISTENER_RE = re.compile(
    r"@(RabbitListener|KafkaListener|RocketMQMessageListener|JmsListener|SqsListener)\s*\(([\s\S]*?)\)\s*(?=@|\b(?:public|protected|private|void|class)\b)"
)
_JVM_MQ_SEND_RE = re.compile(
    r"\b(?:rabbitTemplate|amqpTemplate)\s*\.\s*(?:convertAndSend|send)\s*\(([^;]{3,260})\)"
    r"|\b(?:kafkaTemplate)\s*\.\s*send\s*\(([^,;)]{2,160})"
    r"|\b(?:rocketMQTemplate)\s*\.\s*(?:convertAndSend|syncSend|asyncSend|sendOneWay)\s*\(([^,;)]{2,160})"
)
_JVM_DLX_FORWARD_RE = re.compile(
    r"QueueBuilder\s*\.\s*(?:durable|nonDurable)\s*\(([^)]+)\)[\s\S]{0,400}?x-dead-letter-routing-key\"\s*,\s*([^)]+)\)"
)
_MQ_DELAY_AFFIX_RE = re.compile(
    r"(?:[._-](?:ttl|delay|delayed|dlq|dlx|dead|retry))+$",
    re.I,
)

# Spring Cache / CacheUtils / Redis / Distributed Lock
_JVM_CACHE_READ_ANNOT_RE = re.compile(r"@Cacheable\s*\(([^)]*)\)")
_JVM_CACHE_EVICT_ANNOT_RE = re.compile(r"@(?:CacheEvict|CachePut)\s*\(([^)]*)\)")
_JVM_CACHE_UTILS_READ_RE = re.compile(r"\bCacheUtils\s*\.\s*get\s*\(\s*([^,;)]{2,120})")
_JVM_CACHE_UTILS_EVICT_RE = re.compile(r"\bCacheUtils\s*\.\s*(?:put|evict|clear)\s*\(\s*([^,;)]{2,120})")

_JVM_KEY_VAR_DECL_RE = re.compile(
    r"\b(?:String|val|var)\s+([a-z][A-Za-z0-9_]*[Kk]ey\w*|key|cacheKey|redisKey|lockKey)\s*=\s*([^;\n]{3,180});"
)
_JVM_REDIS_READ_CALL_RE = re.compile(
    r"\b(?:RedisUtils|redisCache|redisService|stringRedisTemplate|redisTemplate)"
    r"(?:\s*\.\s*opsFor(?:Value|Hash|Set|ZSet|List)\s*\(\s*\))?"
    r"\s*\.\s*(?:get|getCacheObject|getCacheList|getCacheMap|getCacheSet|hGet|multiGet)\s*\(\s*([^,;)]{1,140})"
)
_JVM_REDIS_WRITE_CALL_RE = re.compile(
    r"\b(?:RedisUtils|redisCache|redisService|stringRedisTemplate|redisTemplate)"
    r"(?:\s*\.\s*opsFor(?:Value|Hash|Set|ZSet|List)\s*\(\s*\))?"
    r"\s*\.\s*(?:set|setEx|setIfAbsent|setCacheObject|setCacheList|setCacheMap|setCacheSet|del|delete|deleteObject|deleteKeys|unlink|hSet|hDel)\s*\(\s*([^,;)]{1,140})"
)
_JVM_LOCK_ANNOT_RE = re.compile(r"@(?:Lock4j|DistributedLock|RedisLock)\s*\(([^)]*)\)")
_JVM_REDISSON_LOCK_RE = re.compile(
    r"\b(?:redissonClient|redisson)\s*\.\s*get(?:Fair|ReadWrite|Multi)?Lock\s*\(\s*([^)]{2,140})\)"
    r"|\bLockTemplate\s*\.\s*lock\s*\(\s*([^,;)]{2,140})"
)

# TypeScript / JS / Vue functions & channels
_TS_FUNC_HDR_RE = re.compile(
    r"(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^{=]+)?$"
    r"|(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::\s*[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^=]+)?=>\s*$"
    r"|(?:public\s+|private\s+|protected\s+|static\s+|async\s+)+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^{=]+)?$"
)
_TS_EVENT_EMIT_RE = re.compile(
    r"""\b(?:emitter|bus|eventBus|mitt\w*|\$bus)\s*\.\s*emit\s*\(\s*['"]([^'"]{2,80})['"]"""
    r"""|\bdispatchEvent\s*\(\s*new\s+CustomEvent\s*\(\s*['"]([^'"]{2,80})['"]"""
)
_TS_EVENT_ON_RE = re.compile(
    r"""\b(?:emitter|bus|eventBus|mitt\w*|\$bus)\s*\.\s*(?:on|once)\s*\(\s*['"]([^'"]{2,80})['"]"""
    r"""|\baddEventListener\s*\(\s*['"]([A-Za-z0-9_.:-]{4,80})['"]"""
)
_TS_DOM_NATIVE_EVENTS = {
    "click", "change", "input", "submit", "keydown", "keyup", "keypress", "scroll", "resize",
    "focus", "blur", "load", "unload", "beforeunload", "mousedown", "mouseup", "mousemove",
    "mouseenter", "mouseleave", "touchstart", "touchend", "touchmove", "wheel", "contextmenu",
    "visibilitychange", "storage", "message", "error", "popstate", "hashchange",
}
_TS_STORAGE_WRITE_RE = re.compile(
    r"""\b(?:localStorage|sessionStorage|uni|wx)\s*\.\s*(?:setItem|removeItem|setStorageSync|removeStorageSync)\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\bCookies\s*\.\s*(?:set|remove)\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
)
_TS_STORAGE_READ_RE = re.compile(
    r"""\b(?:localStorage|sessionStorage|uni|wx)\s*\.\s*(?:getItem|getStorageSync)\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\bCookies\s*\.\s*get\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
)


class LineIndex:
    """Fast O(log L) character-offset to 1-based line number converter."""

    __slots__ = ("_nl",)

    def __init__(self, text: str) -> None:
        nl: list[int] = []
        pos = text.find("\n")
        while pos != -1:
            nl.append(pos)
            pos = text.find("\n", pos + 1)
        self._nl = nl

    def line_of(self, offset: int) -> int:
        return bisect.bisect_right(self._nl, offset) + 1


def canonicalize_mq_topic(raw: str) -> str:
    s = raw.strip().strip("\"'")
    if ":" in s and not s.startswith(("http:", "https:")):
        # RocketMQ `topic:tag` -> `topic` when prefix is structured
        head, _ = s.split(":", 1)
        if len(head) >= 4 and ("." in head or "_" in head or "-" in head):
            s = head
    s = _MQ_DELAY_AFFIX_RE.sub("", s)
    return s.strip()


def _normalize_cache_key_literal(raw: str) -> str | None:
    s = raw.strip().strip("\"'").rstrip(":_-")
    if len(s) < 3:
        return None
    # Strip trailing Spring SpEL expressions (`#id`, `${...}`)
    if "#" in s:
        s = s.split("#", 1)[0].rstrip(":_-")
    if len(s) < 3 or " " in s or "/" in s:
        return None
    return s


def _extract_key_tokens_from_expr(
    expr: str,
    own_stem: str,
    local_key_vars: dict[str, str] | None = None,
    require_namespace_for_literal: bool = False,
) -> list[str]:
    """Extract canonical cache/lock/MQ key tokens (either `Class.CONST` or namespaced string literal)."""
    s = expr.strip()
    if local_key_vars:
        # Expand local `String errorKey = GlobalConstants.PWD_ERR_CNT_KEY + username`
        first_ident = re.match(r"^([a-z][A-Za-z0-9_]*)\b", s)
        if first_ident and first_ident.group(1) in local_key_vars:
            s = local_key_vars[first_ident.group(1)]

    out: list[str] = []
    for cls_nm, cst_nm in _QUAL_CONST_RE.findall(s):
        if cls_nm not in ("Duration", "TimeUnit", "ChronoUnit", "StandardCharsets", "Objects", "Collections"):
            out.append(f"const:{cls_nm}.{cst_nm}")
    if not out:
        for cst_nm in _BARE_CONST_RE.findall(s):
            if cst_nm not in ("TRUE", "FALSE", "NULL", "UTF_8", "SECONDS", "MINUTES", "HOURS", "DAYS") and not cst_nm.endswith("_EXPIRE") and not cst_nm.endswith("_EXPIRATION"):
                out.append(f"const:{own_stem}.{cst_nm}")
    for m in _STR_LIT_RE.finditer(s):
        lit = m.group(1) or m.group(2) or m.group(3) or ""
        norm = _normalize_cache_key_literal(lit)
        if not norm:
            continue
        if require_namespace_for_literal and not any(ch in norm for ch in (":", ".", "_", "-")) and len(norm) < 5:
            continue
        out.append(f"lit:{norm}")
    return list(dict.fromkeys(out))


def extract_jvm_const_strings(clean: str, stem: str, kind: str) -> dict[str, list[str]]:
    """Return `{'ClassName.CONST': ['literal_val', ...]}` from Java/Kotlin constants, interfaces, and enums."""
    consts: dict[str, list[str]] = {}
    for m in _JVM_CONST_STR_FIELD_RE.finditer(clean):
        k, v = m.group(1), m.group(2).strip()
        if v:
            consts.setdefault(f"{stem}.{k}", []).append(v)
    if kind == "interface":
        for m in _JVM_INTERFACE_CONST_STR_RE.finditer(clean):
            k, v = m.group(1), m.group(2).strip()
            if v and v not in consts.get(f"{stem}.{k}", ()):
                consts.setdefault(f"{stem}.{k}", []).append(v)
    if kind == "enum":
        # Inspect only enum constant declarations before the first `;` inside the enum body
        open_b = clean.find("{")
        if open_b != -1:
            semi = clean.find(";", open_b)
            close_b = clean.rfind("}")
            enum_head = clean[open_b + 1 : (semi if semi != -1 else (close_b if close_b != -1 else len(clean)))]
            for em in _JVM_ENUM_ENTRY_RE.finditer(enum_head):
                ename, args_s = em.group(1), em.group(2)
                vals = [
                    (sm.group(1) or sm.group(2) or sm.group(3) or "").strip()
                    for sm in _STR_LIT_RE.finditer(args_s)
                ]
                vals = [v for v in vals if len(v) >= 2]
                if vals:
                    consts[f"{stem}.{ename}"] = vals
    return consts


def extract_jvm_methods(
    clean: str,
    kind: str,
    stem: str,
    mapper_vars: dict[str, str],
    collab_vars: dict[str, str],
    inherited_mappers: list[str],
    mp_write_re: re.Pattern[str],
    mp_lambda_re: re.Pattern[str],
    extract_sql_fn: Any,
) -> dict[str, Any]:
    """Extract method spans `[startLine, endLine]` and per-method type/mapper/collaborator/SQL footprints."""
    lidx = LineIndex(clean)
    methods: list[dict[str, Any]] = []
    fn_calls: dict[str, list[str]] = {}
    method_mapper_calls: dict[str, dict[str, list[str]]] = {}
    method_collab_calls: dict[str, dict[str, list[str]]] = {}
    method_raw_writes: dict[str, list[str]] = {}

    mvar_patterns = [(mvar, mtype, re.compile(rf"\b{re.escape(mvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(")) for mvar, mtype in mapper_vars.items()]
    cvar_patterns = [(cvar, ctype, re.compile(rf"\b{re.escape(cvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(")) for cvar, ctype in collab_vars.items()]

    brace_depth = 0
    paren_depth = 0
    stmt_start = 0
    active_method: tuple[str, int, int] | None = None  # (name, stmt_start_off, body_open_off)

    for m in _SCAN_TOKENS_RE.finditer(clean):
        tok = m.group()
        if len(tok) > 1:
            continue
        if tok == "(":
            paren_depth += 1
        elif tok == ")":
            paren_depth = max(0, paren_depth - 1)
        elif tok == ";" and paren_depth == 0:
            if brace_depth == 1:
                hdr = clean[stmt_start : m.start()].strip()
                if kind == "interface" or "abstract " in hdr:
                    sm = _JVM_METHOD_SIG_RE.search(hdr)
                    if sm and "=" not in hdr:
                        mname = sm.group(1)
                        if mname not in _JVM_CONTROL_KEYWORDS and mname != stem:
                            sl = lidx.line_of(stmt_start + (len(clean[stmt_start : m.start()]) - len(clean[stmt_start : m.start()].lstrip())))
                            el = lidx.line_of(m.end())
                            used = sorted(set(_UPPER_IDENT_RE.findall(hdr)) - {stem})
                            methods.append({"name": mname, "startLine": sl, "endLine": el})
                            fn_calls[mname] = sorted(set(fn_calls.get(mname, ())) | set(used))
                stmt_start = m.end()
        elif tok == "{" and paren_depth == 0:
            if brace_depth == 0:
                stmt_start = m.end()
            elif brace_depth == 1:
                raw_hdr = clean[stmt_start : m.start()]
                hdr = raw_hdr.strip()
                if hdr and not _JVM_INNER_TYPE_RE.search(hdr):
                    sm = _JVM_METHOD_SIG_RE.search(hdr)
                    if sm:
                        mname = sm.group(1)
                        if mname not in _JVM_CONTROL_KEYWORDS:
                            lead_ws = len(raw_hdr) - len(raw_hdr.lstrip())
                            active_method = (mname, stmt_start + lead_ws, m.start())
            brace_depth += 1
        elif tok == "}" and paren_depth == 0:
            brace_depth = max(0, brace_depth - 1)
            if brace_depth == 1:
                if active_method is not None:
                    mname, h_off, _ = active_method
                    active_method = None
                    sl = lidx.line_of(h_off)
                    el = lidx.line_of(m.end())
                    chunk = clean[h_off : m.end()]
                    used_set: set[str] = set(_UPPER_IDENT_RE.findall(chunk)) - {stem}

                    m_calls: dict[str, set[str]] = collections.defaultdict(set)
                    for _, mtype, rx in mvar_patterns:
                        found_m = rx.findall(chunk)
                        if found_m:
                            m_calls[mtype].update(found_m)
                            used_set.add(mtype)
                            used_set.update(found_m)
                    if inherited_mappers:
                        inh_w = set(mp_write_re.findall(chunk))
                        if mp_lambda_re.search(chunk):
                            inh_w.add("update")
                        if inh_w:
                            for im in inherited_mappers:
                                m_calls[im].update(inh_w)
                                used_set.add(im)
                                used_set.update(inh_w)

                    c_calls: dict[str, set[str]] = collections.defaultdict(set)
                    for _, ctype, rx in cvar_patterns:
                        found_c = rx.findall(chunk)
                        if found_c:
                            c_calls[ctype].update(found_c)
                            used_set.add(ctype)
                            used_set.update(found_c)

                    rw, rr, rl, _ = extract_sql_fn(chunk)
                    for tbl in (rw | rr | rl):
                        used_set.add(f"table:{tbl}")

                    methods.append({"name": mname, "startLine": sl, "endLine": el})
                    fn_calls[mname] = sorted(set(fn_calls.get(mname, ())) | used_set)
                    if m_calls:
                        prev_mc = method_mapper_calls.setdefault(mname, {})
                        for k, vs in m_calls.items():
                            prev_mc[k] = sorted(set(prev_mc.get(k, ())) | vs)
                    if c_calls:
                        prev_cc = method_collab_calls.setdefault(mname, {})
                        for k, vs in c_calls.items():
                            prev_cc[k] = sorted(set(prev_cc.get(k, ())) | vs)
                    if rw or rl:
                        method_raw_writes[mname] = sorted(set(method_raw_writes.get(mname, ())) | rw | rl)
                stmt_start = m.end()

    return {
        "methods": methods[:160],
        "functions": list(dict.fromkeys(m["name"] for m in methods))[:160],
        "functionCalls": fn_calls,
        "methodMapperCalls": method_mapper_calls,
        "methodCollabCalls": method_collab_calls,
        "methodRawWriteTables": method_raw_writes,
    }


def _enclosing_method_at(line_no: int, method_spans: list[dict[str, Any]]) -> str:
    for m in method_spans:
        if m["startLine"] <= line_no <= m["endLine"]:
            return m["name"]
    return ""


def extract_jvm_channels(
    clean: str,
    stem: str,
    super_clause: str,
    method_spans: list[dict[str, Any]],
) -> dict[str, Any]:
    """Extract Spring Events, MQ topics/queues, Cache keys, and Distributed Lock keys from a JVM file."""
    lidx = LineIndex(clean)
    events_pub: list[dict[str, str]] = []
    events_sub: list[dict[str, str]] = []
    caches_read: list[dict[str, str]] = []
    caches_evict: list[dict[str, str]] = []
    locks: list[dict[str, str]] = []
    dlx_forwards: list[tuple[str, str]] = []

    # 1. Local event variable types & local Redis/lock key expressions
    event_vars: dict[str, str] = {}
    for m in _JVM_EVENT_VAR_DECL_RE.finditer(clean):
        if m.group(1) and m.group(2):
            event_vars[m.group(2)] = m.group(1)
        elif m.group(3) and m.group(5):
            event_vars[m.group(3)] = m.group(4) or m.group(5)

    local_key_vars: dict[str, str] = {}
    for m in _JVM_KEY_VAR_DECL_RE.finditer(clean):
        local_key_vars[m.group(1)] = m.group(2)

    # 2. Spring Event publish & subscribe
    for m in _JVM_PUBLISH_NEW_EVENT_RE.finditer(clean):
        ev_cls = m.group(1)
        meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        events_pub.append({"kind": "spring", "token": f"cls:{ev_cls}", "method": meth})
    for m in _JVM_PUBLISH_VAR_EVENT_RE.finditer(clean):
        ev_cls = event_vars.get(m.group(1), "")
        if ev_cls:
            meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
            events_pub.append({"kind": "spring", "token": f"cls:{ev_cls}", "method": meth})

    for m in _JVM_APP_LISTENER_IMPL_RE.finditer(super_clause):
        events_sub.append({"kind": "spring", "token": f"cls:{m.group(1)}", "method": "onApplicationEvent"})

    for m in _JVM_EVENT_LISTENER_ANNOT_RE.finditer(clean):
        annot_args = m.group(1) or ""
        explicit_cls = [c for c in re.findall(r"\b([A-Z]\w*)\.class\b", annot_args) if c != "Class"]
        tail = clean[m.end() : m.end() + 320]
        pm = re.search(r"\b([a-zA-Z_]\w*)\s*\(\s*(?:final\s+|@\w+(?:\([^)]*\))?\s+)*([A-Z]\w*)\b", tail)
        meth = pm.group(1) if pm else _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        if explicit_cls:
            for ec in explicit_cls:
                events_sub.append({"kind": "spring", "token": f"cls:{ec}", "method": meth})
        elif pm:
            events_sub.append({"kind": "spring", "token": f"cls:{pm.group(2)}", "method": meth})

    # 3. MQ Listeners, Producers & AMQP DLX forwarding
    for m in _JVM_MQ_LISTENER_RE.finditer(clean):
        body = m.group(2)
        ln = lidx.line_of(m.end())
        meth = _enclosing_method_at(ln, method_spans) or _enclosing_method_at(ln + 2, method_spans)
        for tok in _extract_key_tokens_from_expr(body, stem, require_namespace_for_literal=False):
            events_sub.append({"kind": "mq", "token": tok, "method": meth})

    for m in _JVM_MQ_SEND_RE.finditer(clean):
        args_s = m.group(1) or m.group(2) or m.group(3) or ""
        # Use up to first 2 arguments (exchange, routingKey / topic)
        parts = args_s.split(",")[:2]
        meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        for p in parts:
            for tok in _extract_key_tokens_from_expr(p, stem, local_key_vars=local_key_vars, require_namespace_for_literal=False):
                events_pub.append({"kind": "mq", "token": tok, "method": meth})

    for m in _JVM_DLX_FORWARD_RE.finditer(clean):
        srcs = _extract_key_tokens_from_expr(m.group(1), stem)
        dsts = _extract_key_tokens_from_expr(m.group(2), stem)
        for s_tok in srcs:
            for d_tok in dsts:
                dlx_forwards.append((s_tok, d_tok))

    # 4. Spring Cache, CacheUtils, Redis, and Distributed Locks
    for rx, bucket in (
        (_JVM_CACHE_READ_ANNOT_RE, caches_read),
        (_JVM_CACHE_EVICT_ANNOT_RE, caches_evict),
    ):
        for m in rx.finditer(clean):
            body = m.group(1)
            # Strip `key = "..."` SpEL argument before extracting cacheNames/value
            cleaned_annot = re.sub(r'\b(?:key|condition|unless)\s*=\s*"(?:\\.|[^"\\])*"', "", body)
            ln = lidx.line_of(m.end())
            meth = _enclosing_method_at(ln, method_spans) or _enclosing_method_at(ln + 2, method_spans)
            for tok in _extract_key_tokens_from_expr(cleaned_annot, stem, require_namespace_for_literal=False):
                bucket.append({"token": tok, "method": meth})

    for rx, bucket, req_ns in (
        (_JVM_CACHE_UTILS_READ_RE, caches_read, False),
        (_JVM_CACHE_UTILS_EVICT_RE, caches_evict, False),
        (_JVM_REDIS_READ_CALL_RE, caches_read, True),
        (_JVM_REDIS_WRITE_CALL_RE, caches_evict, True),
    ):
        for m in rx.finditer(clean):
            meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
            for tok in _extract_key_tokens_from_expr(m.group(1), stem, local_key_vars=local_key_vars, require_namespace_for_literal=req_ns):
                bucket.append({"token": tok, "method": meth})

    for m in _JVM_LOCK_ANNOT_RE.finditer(clean):
        ln = lidx.line_of(m.end())
        meth = _enclosing_method_at(ln, method_spans) or _enclosing_method_at(ln + 2, method_spans)
        toks = _extract_key_tokens_from_expr(m.group(1), stem, require_namespace_for_literal=False)
        for tok in toks:
            locks.append({"token": tok, "method": meth})
    for m in _JVM_REDISSON_LOCK_RE.finditer(clean):
        expr = m.group(1) or m.group(2) or ""
        meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        for tok in _extract_key_tokens_from_expr(expr, stem, local_key_vars=local_key_vars, require_namespace_for_literal=True):
            locks.append({"token": tok, "method": meth})

    def _dedup(items: list[dict[str, str]]) -> list[dict[str, str]]:
        seen_k: set[tuple[str, ...]] = set()
        res: list[dict[str, str]] = []
        for it in items:
            k = tuple(sorted(it.values()))
            if k not in seen_k:
                seen_k.add(k)
                res.append(it)
        return res

    return {
        "eventsPub": _dedup(events_pub),
        "eventsSub": _dedup(events_sub),
        "cachesRead": _dedup(caches_read),
        "cachesEvict": _dedup(caches_evict),
        "locks": _dedup(locks),
        "dlxForwards": sorted(set(dlx_forwards)),
    }


def extract_python_channels_and_spans(tree: ast.AST, rel: str) -> dict[str, Any]:
    """Extract Python function `[startLine, endLine]` spans, Celery/BackgroundTasks/Signal edges, and Redis cache/lock keys."""
    spans: list[dict[str, Any]] = []
    fn_calls: dict[str, list[str]] = {}
    events_pub: list[dict[str, str]] = []
    events_sub: list[dict[str, str]] = []
    caches_read: list[dict[str, str]] = []
    caches_evict: list[dict[str, str]] = []
    locks: list[dict[str, str]] = []

    def _ast_full_name(n: ast.AST) -> str:
        if isinstance(n, ast.Name):
            return n.id
        if isinstance(n, ast.Attribute):
            p = _ast_full_name(n.value)
            return f"{p}.{n.attr}" if p else n.attr
        return ""

    def _collect_fn_body(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, qual: str) -> None:
        sl = getattr(fn_node, "lineno", 1)
        el = getattr(fn_node, "end_lineno", sl) or sl
        spans.append({"name": fn_node.name, "qualName": qual, "startLine": sl, "endLine": el})
        used: set[str] = set()
        for sub in ast.walk(fn_node):
            if isinstance(sub, ast.Name):
                used.add(sub.id)
            elif isinstance(sub, ast.Attribute):
                used.add(sub.attr)
        fn_calls[fn_node.name] = sorted(used)
        if qual != fn_node.name:
            fn_calls[qual] = sorted(used)

        # Task / signal receiver decorators
        for dec in fn_node.decorator_list:
            d_call = dec.func if isinstance(dec, ast.Call) else dec
            dname = _ast_full_name(d_call)
            dsimple = dname.rsplit(".", 1)[-1]
            if dsimple in ("shared_task", "task") and (
                dsimple == "shared_task" or any(x in dname.lower() for x in ("celery", "app", "task", "rq", "actor"))
            ):
                events_sub.append({"kind": "celery", "token": f"pytask:{fn_node.name}", "method": fn_node.name})
            elif dsimple == "receiver" and isinstance(dec, ast.Call) and dec.args:
                sig_nm = _ast_full_name(dec.args[0]).rsplit(".", 1)[-1]
                if sig_nm:
                    events_sub.append({"kind": "signal", "token": f"pysig:{sig_nm}", "method": fn_node.name})

    for top in tree.body:
        if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_fn_body(top, top.name)
        elif isinstance(top, ast.ClassDef):
            c_used = sorted({n.id for n in ast.walk(top) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(top) if isinstance(n, ast.Attribute)})
            fn_calls[top.name] = c_used
            for item in top.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("__"):
                    _collect_fn_body(item, f"{top.name}.{item.name}")

    # Walk calls for Celery `.delay()` / `.apply_async()`, BackgroundTasks `.add_task()`, Signals `.send()`, Redis cache/locks
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        cname = _ast_full_name(node.func)
        if not cname or "." not in cname:
            continue
        recv, attr = cname.rsplit(".", 1)
        ln = getattr(node, "lineno", 0)
        meth = _enclosing_method_at(ln, spans) if ln else ""
        if attr in ("delay", "apply_async") and recv:
            task_sym = recv.rsplit(".", 1)[-1]
            if task_sym and task_sym not in ("time", "asyncio"):
                events_pub.append({"kind": "celery", "token": f"pytask:{task_sym}", "method": meth})
        elif attr == "send_task" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            task_sym = node.args[0].value.rsplit(".", 1)[-1]
            if task_sym:
                events_pub.append({"kind": "celery", "token": f"pytask:{task_sym}", "method": meth})
        elif attr == "add_task" and node.args and "background" in recv.lower():
            task_sym = _ast_full_name(node.args[0]).rsplit(".", 1)[-1]
            if task_sym:
                events_pub.append({"kind": "celery", "token": f"pytask:{task_sym}", "method": meth})
        elif attr in ("send", "send_robust") and recv.endswith("_signal"):
            events_pub.append({"kind": "signal", "token": f"pysig:{recv.rsplit('.', 1)[-1]}", "method": meth})
        elif any(x in recv.lower() for x in ("redis", "cache")) and node.args:
            a0 = node.args[0]
            key_tok = ""
            if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                norm = _normalize_cache_key_literal(a0.value)
                if norm and any(c in norm for c in (":", ".", "_", "-")):
                    key_tok = f"lit:{norm}"
            elif isinstance(a0, ast.Name) and a0.id.isupper() and len(a0.id) >= 3:
                key_tok = f"const:py.{a0.id}"
            if key_tok:
                if attr in ("get", "mget", "hget", "hgetall"):
                    caches_read.append({"token": key_tok, "method": meth})
                elif attr in ("set", "setex", "psetex", "setnx", "delete", "unlink", "hset", "hdel", "clear", "evict"):
                    caches_evict.append({"token": key_tok, "method": meth})
                elif attr == "lock":
                    locks.append({"token": key_tok, "method": meth})

    return {
        "methodSpans": spans[:160],
        "functionCalls": fn_calls,
        "eventsPub": events_pub,
        "eventsSub": events_sub,
        "cachesRead": caches_read,
        "cachesEvict": caches_evict,
        "locks": locks,
    }


def extract_ts_methods_and_channels(clean: str) -> dict[str, Any]:
    """Extract TS/JS/Vue function spans `[startLine, endLine]`, per-function identifier calls, EventBus, and WebStorage channels."""
    lidx = LineIndex(clean)
    spans: list[dict[str, Any]] = []
    fn_calls: dict[str, list[str]] = {}

    brace_depth = 0
    paren_depth = 0
    stmt_start = 0
    # Support both top-level functions (depth 0 -> 1) and class/object methods (depth 1 -> 2)
    active_fn: tuple[int, str, int] | None = None  # (target_close_depth, fn_name, start_off)

    for m in _SCAN_TOKENS_RE.finditer(clean):
        tok = m.group()
        if len(tok) > 1:
            continue
        if tok == "(":
            paren_depth += 1
        elif tok == ")":
            paren_depth = max(0, paren_depth - 1)
        elif tok == ";" and paren_depth == 0:
            if brace_depth in (0, 1) and active_fn is None:
                stmt_start = m.end()
        elif tok == "{" and paren_depth == 0:
            if brace_depth in (0, 1) and active_fn is None:
                raw_hdr = clean[stmt_start : m.start()]
                last_chunk = raw_hdr.rsplit("\n\n", 1)[-1].strip()
                fm = _TS_FUNC_HDR_RE.search(last_chunk)
                if fm:
                    fn_nm = fm.group(1) or fm.group(2) or fm.group(3) or ""
                    if fn_nm and fn_nm not in _JVM_CONTROL_KEYWORDS and fn_nm != "constructor":
                        fn_pos = clean.find(fn_nm, stmt_start)
                        active_fn = (brace_depth, fn_nm, fn_pos if fn_pos != -1 else stmt_start)
            brace_depth += 1
        elif tok == "}" and paren_depth == 0:
            brace_depth = max(0, brace_depth - 1)
            if active_fn is not None and brace_depth == active_fn[0]:
                _, fn_nm, h_off = active_fn
                active_fn = None
                sl = lidx.line_of(h_off)
                el = lidx.line_of(m.end())
                chunk = clean[h_off : m.end()]
                used = sorted(set(_IDENT_RE.findall(chunk)) - {fn_nm, "const", "let", "var", "return", "async", "await", "function", "this"})
                spans.append({"name": fn_nm, "startLine": sl, "endLine": el})
                fn_calls[fn_nm] = sorted(set(fn_calls.get(fn_nm, ())) | set(used))
            if brace_depth in (0, 1) and active_fn is None:
                stmt_start = m.end()

    events_pub: list[dict[str, str]] = []
    events_sub: list[dict[str, str]] = []
    caches_read: list[dict[str, str]] = []
    caches_evict: list[dict[str, str]] = []

    for m in _TS_EVENT_EMIT_RE.finditer(clean):
        ev_k = (m.group(1) or m.group(2) or "").strip()
        if ev_k:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            events_pub.append({"kind": "fe_bus", "token": f"lit:{ev_k}", "method": meth})
    for m in _TS_EVENT_ON_RE.finditer(clean):
        ev_k = (m.group(1) or m.group(2) or "").strip()
        if ev_k and ev_k.lower() not in _TS_DOM_NATIVE_EVENTS:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            events_sub.append({"kind": "fe_bus", "token": f"lit:{ev_k}", "method": meth})
    for m in _TS_STORAGE_WRITE_RE.finditer(clean):
        sk = (m.group(1) or m.group(2) or "").strip()
        if sk:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            caches_evict.append({"token": f"fe_storage:{sk}", "method": meth})
    for m in _TS_STORAGE_READ_RE.finditer(clean):
        sk = (m.group(1) or m.group(2) or "").strip()
        if sk:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            caches_read.append({"token": f"fe_storage:{sk}", "method": meth})

    return {
        "functions": list(dict.fromkeys(s["name"] for s in spans))[:160],
        "methodSpans": spans[:160],
        "functionCalls": fn_calls,
        "eventsPub": events_pub,
        "eventsSub": events_sub,
        "cachesRead": caches_read,
        "cachesEvict": caches_evict,
    }


def wire_invisible_channels(
    jvm_items: list[dict[str, Any]],
    py_items: list[tuple[str, dict[str, Any]]],
    ts_all: list[tuple[str, dict[str, Any]]],
    entity_nodes: dict[str, dict[str, Any]],
    add_edge: Any,
) -> None:
    """Resolve constants/DLX across the whole repo and wire `event:*`, `cache:*`, and `lock:*` virtual channel nodes & edges."""
    const_table: dict[str, list[str]] = {}
    bare_const_table: dict[str, list[str]] = collections.defaultdict(list)
    for it in jvm_items:
        for qk, vals in (it.get("constStrings") or {}).items():
            const_table[qk] = vals
            bare = qk.rsplit(".", 1)[-1]
            for v in vals:
                if v not in bare_const_table[bare]:
                    bare_const_table[bare].append(v)

    def _resolve_tok(tok: str, kind_hint: str = "") -> list[str]:
        if tok.startswith("cls:"):
            return [tok[4:]]
        if tok.startswith(("pytask:", "pysig:", "fe_storage:")):
            return [tok]
        if tok.startswith("lit:"):
            val = tok[4:]
            return [canonicalize_mq_topic(val)] if kind_hint == "mq" else [val]
        if tok.startswith("const:"):
            ck = tok[6:]
            vals = const_table.get(ck)
            if not vals:
                bare = ck.rsplit(".", 1)[-1]
                vals = bare_const_table.get(bare) if len(bare_const_table.get(bare, ())) == 1 else None
            if vals:
                if kind_hint == "mq":
                    # Prefer queue/routingKey (last literal in QueueEnum(exchange, queue, routeKey)) + canonicalize
                    chosen = vals[-1] if len(vals) >= 2 else vals[0]
                    return [canonicalize_mq_topic(chosen)]
                normed = [_normalize_cache_key_literal(v) or v for v in vals]
                return [normed[0]]
            return [ck]
        return [tok]

    # Build DLX forwarding map (`src_canonical -> dst_canonical`)
    dlx_map: dict[str, str] = {}
    for it in jvm_items:
        for s_tok, d_tok in (it.get("dlxForwards") or ()):
            for sv in _resolve_tok(s_tok, "mq"):
                for dv in _resolve_tok(d_tok, "mq"):
                    if sv and dv and sv != dv:
                        dlx_map[sv] = dv

    def _register_fn_sym(nid: str, meth: str, virt_id: str) -> None:
        if not meth:
            return
        meta = entity_nodes.get(nid)
        if not meta:
            return
        fc = meta.setdefault("functionCalls", {})
        cur = list(fc.get(meth) or ())
        if virt_id not in cur:
            cur.append(virt_id)
            fc[meth] = cur

    def _emit_for_node(nid: str, file_rel: str, ch: dict[str, Any]) -> None:
        for ep in (ch.get("eventsPub") or ()):
            knd = ep.get("kind", "event")
            for key in _resolve_tok(ep["token"], knd):
                if knd == "mq" and key in dlx_map:
                    key = dlx_map[key]
                vid = f"event:{knd}:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "event_channel", "channelKind": knd, "channelKey": key})
                ev = f"{file_rel}#{ep['method']}" if ep.get("method") else file_rel
                add_edge(nid, vid, "PUBLISHES_EVENT", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, ep.get("method", ""), key)
        for es in (ch.get("eventsSub") or ()):
            knd = es.get("kind", "event")
            for key in _resolve_tok(es["token"], knd):
                if knd == "mq" and key in dlx_map:
                    key = dlx_map[key]
                vid = f"event:{knd}:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "event_channel", "channelKind": knd, "channelKey": key})
                ev = f"{file_rel}#{es['method']}" if es.get("method") else file_rel
                add_edge(nid, vid, "HANDLES_EVENT", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, es.get("method", ""), key)
        for cr in (ch.get("cachesRead") or ()):
            for key in _resolve_tok(cr["token"], "cache"):
                vid = f"cache:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "cache_key", "channelKey": key})
                ev = f"{file_rel}#{cr['method']}" if cr.get("method") else file_rel
                add_edge(nid, vid, "CACHES_KEY", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, cr.get("method", ""), key)
        for ce in (ch.get("cachesEvict") or ()):
            for key in _resolve_tok(ce["token"], "cache"):
                vid = f"cache:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "cache_key", "channelKey": key})
                ev = f"{file_rel}#{ce['method']}" if ce.get("method") else file_rel
                add_edge(nid, vid, "EVICTS_KEY", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, ce.get("method", ""), key)
        for lk in (ch.get("locks") or ()):
            for key in _resolve_tok(lk["token"], "lock"):
                vid = f"lock:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "lock_key", "channelKey": key})
                ev = f"{file_rel}#{lk['method']}" if lk.get("method") else file_rel
                add_edge(nid, vid, "LOCKS_KEY", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, lk.get("method", ""), key)

    for it in jvm_items:
        nid = it.get("nodeId")
        if nid and nid in entity_nodes:
            _emit_for_node(nid, it["file"], it)
    for rel, pinfo in py_items:
        pnid = f"be:py:{rel}"
        if pnid in entity_nodes:
            _emit_for_node(pnid, rel, pinfo)
    for tnid, tinfo in ts_all:
        if tnid in entity_nodes:
            _emit_for_node(tnid, tinfo["file"], tinfo)
