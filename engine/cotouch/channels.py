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
    r"""\b(?:emitter|bus|eventBus|mitt\w*|\$bus|uni|wx)\s*\.\s*\$?emit\s*\(\s*['"]([^'"]{2,80})['"]"""
    r"""|\bdispatchEvent\s*\(\s*new\s+CustomEvent\s*\(\s*['"]([^'"]{2,80})['"]"""
)
_TS_EVENT_ON_RE = re.compile(
    r"""\b(?:emitter|bus|eventBus|mitt\w*|\$bus|uni|wx)\s*\.\s*\$?(?:on|once)\s*\(\s*['"]([^'"]{2,80})['"]"""
    r"""|\baddEventListener\s*\(\s*['"]([A-Za-z0-9_.:-]{4,80})['"]"""
)
_TS_DOM_NATIVE_EVENTS = {
    "click", "change", "input", "submit", "keydown", "keyup", "keypress", "scroll", "resize",
    "focus", "blur", "load", "unload", "beforeunload", "mousedown", "mouseup", "mousemove",
    "mouseenter", "mouseleave", "touchstart", "touchend", "touchmove", "wheel", "contextmenu",
    "visibilitychange", "storage", "message", "error", "popstate", "hashchange",
}
_TS_STORAGE_SET_RE = re.compile(
    r"""\b(?:localStorage|sessionStorage|uni|wx)\s*\.\s*(?:setItem|setStorageSync)\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\bCookies\s*\.\s*set\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\b(?:uni|wx)\s*\.\s*setStorage\s*\(\s*\{[^}]{0,240}?\bkey\s*:\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
)
_TS_STORAGE_CLEAR_RE = re.compile(
    r"""\b(?:localStorage|sessionStorage|uni|wx)\s*\.\s*(?:removeItem|removeStorageSync)\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\bCookies\s*\.\s*remove\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\b(?:uni|wx)\s*\.\s*removeStorage\s*\(\s*\{[^}]{0,240}?\bkey\s*:\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
)
_TS_STORAGE_READ_RE = re.compile(
    r"""\b(?:localStorage|sessionStorage|uni|wx)\s*\.\s*(?:getItem|getStorageSync)\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\bCookies\s*\.\s*get\s*\(\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
    r"""|\b(?:uni|wx)\s*\.\s*getStorage\s*\(\s*\{[^}]{0,240}?\bkey\s*:\s*['"]([A-Za-z0-9_.:-]{3,80})['"]"""
)

# TanStack Query / SWR / RTK Query / Nuxt Server-State Cache Channels
_TS_QUERY_READ_CALL_RE = re.compile(
    r"\b(?:useQuery|useInfiniteQuery|useSuspenseQuery|useSuspenseInfiniteQuery|prefetchQuery|fetchQuery|ensureQueryData|getQueryData)\s*\(([\s\S]{1,320}?)\)"
)
_TS_QUERY_EVICT_CALL_RE = re.compile(
    r"\b(?:invalidateQueries|setQueryData|setQueriesData|removeQueries|refetchQueries|resetQueries)\s*\(([\s\S]{1,260}?)\)"
)
_TS_QUERY_KEY_PROP_LIT_RE = re.compile(r"""\bqueryKey\s*:\s*\[\s*['"]([A-Za-z0-9_./:-]{2,80})['"]""")
_TS_QUERY_KEY_PROP_FAC_RE = re.compile(r"""\bqueryKey\s*:\s*([A-Za-z_$][\w$]*Keys|[A-Z][A-Z0-9_]*_KEYS?)\b""")
_TS_QUERY_ARG0_LIT_RE = re.compile(r"""^\s*\[\s*['"]([A-Za-z0-9_./:-]{2,80})['"]""")
_TS_QUERY_ARG0_FAC_RE = re.compile(r"""^\s*([A-Za-z_$][\w$]*Keys|[A-Z][A-Z0-9_]*_KEYS?)\b""")
_TS_SWR_READ_RE = re.compile(
    r"""\b(?:useSWR|useSWRImmutable|useSWRInfinite|useAsyncData|useLazyAsyncData)\s*\(\s*(?:\[\s*)?['"]([A-Za-z0-9_./:-]{2,80})['"]"""
)
_TS_SWR_EVICT_RE = re.compile(
    r"""\b(?:mutate|useSWRMutation|refreshNuxtData|clearNuxtData)\s*\(\s*(?:\[\s*)?['"]([A-Za-z0-9_./:-]{2,80})['"]"""
)
_TS_RTK_PROVIDES_RE = re.compile(
    r"""\bprovidesTags\s*:\s*(?:\([^)]*\)\s*=>\s*)?\[\s*(?:\{\s*type\s*:\s*)?['"]([A-Za-z0-9_:-]{2,60})['"]"""
)
_TS_RTK_INVALIDATES_RE = re.compile(
    r"""\binvalidatesTags\s*:\s*(?:\([^)]*\)\s*=>\s*)?\[\s*(?:\{\s*type\s*:\s*)?['"]([A-Za-z0-9_:-]{2,60})['"]"""
)

# Cross-stack RBAC Permission Codes & Config / Feature-Flag Keys
_PERM_CODE_IN_STR_RE = re.compile(r"""['"]([A-Za-z0-9_-]{2,}(?::[A-Za-z0-9_*-]{1,})+)['"]""")
_PERM_SCHEME_BLACKLIST = {
    "http", "https", "ws", "wss", "mailto", "tel", "file", "data", "blob", "javascript", "urn", "jdbc", "redis", "amqp",
}
_JVM_PERM_ANNOT_RE = re.compile(
    r"@(?:PreAuthorize|SaCheckPermission|RequiresPermissions|Permissions|RequirePermission)\s*\(([^)\n]{3,240}(?:\)[^)\n]{0,120})?)\)"
)
_JVM_CONFIG_ANNOT_RE = re.compile(
    r'@Value\s*\(\s*"\$\{\s*([A-Za-z0-9_.-]{4,80}?)\s*(?::[^}]*)?\}"\s*\)'
    r'|@ConfigurationProperties\s*\(\s*(?:(?:prefix|value)\s*=\s*)?"([A-Za-z0-9_.-]{3,60})"'
)
_JVM_CONFIG_CALL_RE = re.compile(
    r"\b(?:selectConfigByKey|getConfigByKey|getConfigValue|isFeatureEnabled)\s*\(\s*([^,;)]{3,100})\)"
)
_JVM_FRAMEWORK_CONFIG_PREFIXES = (
    "spring.", "server.", "management.", "logging.", "mybatis.", "mybatis-plus.", "knife4j.", "springdoc.", "swagger.",
)

# Spring AOP (@Aspect / @Pointcut / @Around / @Before / @After / @AfterReturning / @AfterThrowing)
_JVM_ASPECT_ANNOT_RE = re.compile(r"@Aspect\b")
_JVM_POINTCUT_OPEN_RE = re.compile(r"@Pointcut\s*\(")
_JVM_ADVICE_OPEN_RE = re.compile(r"@(Around|Before|After|AfterReturning|AfterThrowing)\s*\(")
_JVM_AOP_ANNOT_EXPR_RE = re.compile(r"(!\s*)?@(annotation|within)\s*\(\s*([A-Za-z_][\w.]*)\s*\)")
_JVM_AOP_EXEC_EXPR_RE = re.compile(
    r"(!\s*)?(?<!@)\b(execution|within)\s*\(\s*(?:(?:public|protected|private)\s+)?(?:[\w.*<>\[\],?+]+\s+)?([a-zA-Z_*][\w.*+]*)(?:\s*\([^)]*\))?\s*\)"
)
_JVM_AOP_BEAN_EXPR_RE = re.compile(r"(!\s*)?(?<!@)\bbean\s*\(\s*([A-Za-z_*][\w*]*)\s*\)")
_JVM_AOP_DESIGNATOR_OPEN_RE = re.compile(
    r"(?:@(?:annotation|within|target|args)|(?<!@)\b(?:execution|within|bean|args|target|this))\s*\("
)
_JVM_AOP_QUAL_PC_REF_RE = re.compile(
    r"(!\s*)?\b((?:[a-z_][\w]*\.)*[A-Z][A-Za-z0-9_]*)\.([a-z_][A-Za-z0-9_]*)\s*\([^)]*\)"
)
_JVM_SPRING_BEAN_NAME_RE = re.compile(
    r"@(?:Service|Component|Repository|Controller|RestController)\s*\(\s*(?:value\s*=\s*)?\"([A-Za-z_][\w.-]{1,80})\"\s*\)"
)


def _strip_aop_designator_calls(expr: str) -> str:
    """Remove recognized AspectJ designator calls (`execution(...)`, `within(...)`, `@annotation(...)`, `bean(...)`, etc.)
    so remaining `ClassName.pointcutMethod()` tokens can be cleanly detected as external `@Pointcut` references."""
    out: list[str] = []
    pos = 0
    n = len(expr)
    while pos < n:
        m = _JVM_AOP_DESIGNATOR_OPEN_RE.search(expr, pos)
        if not m:
            out.append(expr[pos:])
            break
        out.append(expr[pos : m.start()])
        bal = _read_balanced_paren_body(expr, m.end() - 1)
        if bal:
            pos = bal[1]
        else:
            out.append(expr[m.start() : m.end()])
            pos = m.end()
    return " ".join(out)


def _strip_negated_aop_groups(expr: str) -> str:
    """Remove balanced negated parenthesized groups `!(...)` so `!CommonPointcuts.excluded()` never turns into positive hits."""
    out: list[str] = []
    pos = 0
    n = len(expr)
    neg_open_re = re.compile(r"!\s*\(")
    while pos < n:
        m = neg_open_re.search(expr, pos)
        if not m:
            out.append(expr[pos:])
            break
        out.append(expr[pos : m.start()])
        bal = _read_balanced_paren_body(expr, m.end() - 1)
        if bal:
            pos = bal[1]
        else:
            out.append(expr[m.start() : m.end()])
            pos = m.end()
    return " ".join(out)


def _parse_aop_pointcut_expr(
    expr: str,
    adv_kind: str,
    adv_meth: str,
    param_types: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Parse an AspectJ pointcut expression into normalized advice descriptor dicts."""
    expr = _strip_negated_aop_groups(expr)
    ptypes = param_types or {}
    out: list[dict[str, str]] = []
    for xm in _JVM_AOP_ANNOT_EXPR_RE.finditer(expr):
        if xm.group(1):
            continue
        akind = "annotation" if xm.group(2) == "annotation" else "within_annotation"
        raw_target = xm.group(3).strip()
        if "." in raw_target:
            ann_name = raw_target.rsplit(".", 1)[-1]
        elif raw_target[0].islower():
            ann_name = ptypes.get(raw_target, "")
        else:
            ann_name = raw_target
        if ann_name and ann_name[0].isupper() and ann_name not in _JVM_COMMON_NON_AOP_ANNOTS:
            out.append({
                "adviceKind": adv_kind,
                "method": adv_meth,
                "matchKind": akind,
                "target": ann_name,
                "rawExpr": expr[:160],
            })
    for em in _JVM_AOP_EXEC_EXPR_RE.finditer(expr):
        if em.group(1):
            continue
        ekind = em.group(2)
        pat = em.group(3).strip()
        # Ignore ultra-broad catch-alls like `*..*.*` without a meaningful package or class stem
        if pat and any(ch.isalpha() for ch in pat) and pat not in ("*", "*.*", "*..*", "*..*.*"):
            out.append({
                "adviceKind": adv_kind,
                "method": adv_meth,
                "matchKind": ekind,
                "target": pat,
                "rawExpr": expr[:160],
            })
    for bm in _JVM_AOP_BEAN_EXPR_RE.finditer(expr):
        if bm.group(1):
            continue
        bpat = bm.group(2).strip()
        if bpat and any(ch.isalpha() for ch in bpat) and bpat != "*":
            out.append({
                "adviceKind": adv_kind,
                "method": adv_meth,
                "matchKind": "bean",
                "target": bpat,
                "rawExpr": expr[:160],
            })
    return out


def _strip_leading_jvm_annotations(tail: str) -> str:
    """Skip stacked `@Annotation(...)` lines preceding a Java method header."""
    s = tail
    n = len(s)
    i = 0
    while i < n:
        while i < n and s[i].isspace():
            i += 1
        if i >= n or s[i] != "@":
            break
        m = re.match(r"@[A-Za-z_][\w.]*", s[i:])
        if not m:
            break
        i += m.end()
        while i < n and s[i].isspace():
            i += 1
        if i < n and s[i] == "(":
            bal = _read_balanced_paren_body(s, i)
            if bal:
                i = bal[1]
            else:
                break
    return s[i:]


def _read_balanced_paren_body(text: str, open_idx: int, max_len: int = 1000) -> tuple[str, int] | None:
    """Given index of '(' in text, return (inner_body, end_idx_after_close_paren) respecting quoted strings."""
    n = min(len(text), open_idx + max_len)
    if open_idx >= len(text) or text[open_idx] != "(":
        return None
    depth = 0
    in_q = ""
    i = open_idx
    while i < n:
        ch = text[i]
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = ""
            i += 1
            continue
        if ch in ('"', "'"):
            in_q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
        i += 1
    return None
_JVM_ANY_ANNOT_RE = re.compile(r"@(?:[a-z_][\w.]*\.)?([A-Z][A-Za-z0-9_]*)\b")
_JVM_COMMON_NON_AOP_ANNOTS = {
    "Override", "SuppressWarnings", "Deprecated", "FunctionalInterface", "SafeVarargs",
    "Nullable", "NonNull", "NotNull", "NotBlank", "NotEmpty", "Size", "Min", "Max", "Pattern", "Email",
    "Autowired", "Resource", "Inject", "Qualifier", "Value", "Lazy", "Primary", "Order", "Profile",
    "Service", "Component", "Repository", "Controller", "RestController", "Configuration", "Bean",
    "Import", "SpringBootApplication", "EnableAutoConfiguration", "ComponentScan", "ConfigurationProperties",
    "RequestMapping", "GetMapping", "PostMapping", "PutMapping", "DeleteMapping", "PatchMapping",
    "RequestParam", "PathVariable", "RequestBody", "RequestHeader", "CookieValue", "ModelAttribute",
    "ResponseBody", "ResponseStatus", "CrossOrigin", "ExceptionHandler", "RestControllerAdvice", "ControllerAdvice",
    "Valid", "Validated", "Data", "Getter", "Setter", "Builder", "Slf4j", "Log4j2", "Accessors", "SuperBuilder",
    "AllArgsConstructor", "NoArgsConstructor", "RequiredArgsConstructor", "EqualsAndHashCode", "ToString",
    "TableName", "TableId", "TableField", "TableLogic", "Version", "EnumValue", "Mapper", "Param",
    "Select", "Insert", "Update", "Delete", "Entity", "Table", "Column", "Id", "GeneratedValue",
    "Schema", "Tag", "Operation", "Parameter", "Parameters", "ApiModel", "ApiModelProperty", "ApiOperation",
    "JsonProperty", "JsonFormat", "JsonIgnore", "JsonInclude", "JsonAlias", "DateTimeFormat",
    "Test", "BeforeEach", "AfterEach", "BeforeAll", "AfterAll", "DisplayName", "ParameterizedTest",
    "Aspect", "Pointcut", "Around", "Before", "After", "AfterReturning", "AfterThrowing",
    "Documented", "Retention", "Target", "Inherited",
}
_TS_PERM_DIRECTIVE_OR_CALL_RE = re.compile(
    r"""\bv-(?:hasPermi|hasAnyPermi|auth|permission|has|perms)\s*=\s*"([^"]{3,220})" """.strip()
    + r"""|\b(?:hasAuth|hasPerms|hasPermi|hasAnyPermi|checkPermi|hasPermission|canAccess)\s*\(([^)]{3,220})\)"""
    + r"""|@(?:Permissions|RequirePermissions|AuthPerm)\s*\(([^)]{3,220})\)"""
    + r"""|<(?:AuthGuard|Permission|Access)\b[^>]*(?:perm|permission|auth|code)\s*=\s*([{'"][^>]{3,160})"""
)
_TS_ENV_CONFIG_RE = re.compile(
    r"\b(?:import\.meta\.env|process\.env)\s*\.\s*((?:VITE|NEXT_PUBLIC|NUXT_PUBLIC|REACT_APP|VUE_APP)_[A-Z0-9_]{2,60})\b"
)
_PY_IGNORE_ENV_KEYS = {
    "PATH", "HOME", "USER", "TEMP", "TMP", "PORT", "HOST", "DEBUG", "PYTHONPATH",
    "TZ", "LANG", "CI", "ENV", "ENVIRONMENT", "NODE_ENV",
}

# Go stdlib struct fields & functions
_GO_FUNC_HDR_RE = re.compile(r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\([^)]*\)[^{;]*$")
_GO_STRUCT_BLOCK_RE = re.compile(r"\btype\s+([A-Z]\w*)\s+struct\s*\{([^}]{1,4000})\}", re.S)
_GO_STRUCT_FIELD_LINE_RE = re.compile(r"^\s*([A-Z]\w*)\s+([*\[\]\w.]+)(?:\s+`([^`]+)`)?", re.M)
_GO_JSON_TAG_RE = re.compile(r'\bjson:"([^",]+)')
_GO_GORM_COL_RE = re.compile(r'\bcolumn:([A-Za-z0-9_]+)')


def extract_permission_codes_from_text(snippet: str) -> list[str]:
    out: list[str] = []
    for m in _PERM_CODE_IN_STR_RE.finditer(snippet):
        code = m.group(1).strip()
        head = code.split(":", 1)[0].lower()
        if head in _PERM_SCHEME_BLACKLIST or len(code) < 5 or len(code) > 80:
            continue
        if code not in out:
            out.append(code)
    return out


def _extract_ts_query_keys(arg_body: str) -> list[str]:
    out: list[str] = []
    for rx in (_TS_QUERY_KEY_PROP_LIT_RE, _TS_QUERY_ARG0_LIT_RE):
        for m in rx.finditer(arg_body):
            k = m.group(1).strip()
            if k and k not in out:
                out.append(k)
    if not out:
        for rx in (_TS_QUERY_KEY_PROP_FAC_RE, _TS_QUERY_ARG0_FAC_RE):
            m = rx.search(arg_body)
            if m:
                out.append(m.group(1).strip())
                break
    return out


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

    def offset_of(self, line_no: int) -> int:
        if line_no <= 1:
            return 0
        idx = line_no - 2
        if idx < len(self._nl):
            return self._nl[idx] + 1
        return (self._nl[-1] + 1) if self._nl else 0


def canonicalize_mq_topic(raw: str) -> str:
    s = raw.strip().strip("\"'")
    if ":" in s and not s.startswith(("http:", "https:")):
        # Preserve RocketMQ `topic:tag` isolation (only normalize delay/dlq/retry affixes on the topic head)
        head, tag = s.split(":", 1)
        head_c = _MQ_DELAY_AFFIX_RE.sub("", head.strip())
        tag_c = tag.strip()
        if head_c and tag_c:
            return f"{head_c}:{tag_c}"
        return head_c or s.strip()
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


_JVM_SIMPLE_RETURN_RE = re.compile(r"^\s*return\s+([^;{}]{1,140})\s*;\s*$")
_JVM_VISIBILITY_RE = re.compile(r"\b(public|protected|private)\b")
_JVM_OVERRIDE_ANNOT_RE = re.compile(r"@(?:java\.lang\.)?Override\b")
_JVM_MAP_KEY_DIRECT_RE = re.compile(
    r"""\.\s*(?:containsKey|get|getOrDefault|put|putIfAbsent|remove)\s*\(\s*"([A-Za-z_][A-Za-z0-9_.-]{1,60})"\s*[,)]"""
)
_JVM_MAP_KEY_FOR_LOOP_RE = re.compile(
    r"""\bfor\s*\(\s*(?:final\s+)?(?:String|var)\s+([a-zA-Z_]\w*)\s*:\s*(?:(?:List|Set|Arrays)\s*\.\s*(?:of|asList)\s*\(([^)]{1,600})\)|([A-Z][A-Z0-9_]{2,}))\s*\)\s*\{"""
)
_JVM_CONST_KEYSET_RE = re.compile(
    r"""\bstatic\s+final\s+(?:Set|List|Collection)\s*(?:<[^>]*>)?\s+([A-Z][A-Z0-9_]{2,})\s*=\s*(?:List|Set|Arrays)\s*\.\s*(?:of|asList)\s*\(([^)]{1,800})\)"""
)
_JVM_STRING_MASK_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
_JVM_GUARD_SKIP_FUNCS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "new", "throw", "super", "this",
    "equals", "equalsIgnoreCase", "isEmpty", "isBlank", "isPresent", "isNull", "nonNull",
    "contains", "containsKey", "containsValue", "get", "put", "remove", "size", "length",
    "add", "addAll", "of", "copyOf", "asList", "valueOf", "toString", "hashCode",
    "stream", "filter", "map", "flatMap", "collect", "toList", "findFirst", "orElse",
    "orElseThrow", "forEach", "anyMatch", "allMatch", "noneMatch", "startsWith", "endsWith",
    "trim", "strip", "split", "replace", "substring", "matches", "compareTo", "requireNonNull",
})
_JVM_CALL_REF_RE = re.compile(r"(?:\b([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*)?([a-z][A-Za-z0-9_]{2,})\s*\(")
_JVM_MAP_KEY_NOISE = frozenset({"fields", "labels", "data", "items", "list", "code", "msg", "message"})


def _mask_jvm_strings_keep_newlines(src: str) -> str:
    """Replace string/char/text-block contents with spaces while preserving character offsets & newlines."""
    def _repl(m: re.Match[str]) -> str:
        txt = m.group(0)
        return "".join("\n" if ch == "\n" else " " for ch in txt)
    return _JVM_STRING_MASK_RE.sub(_repl, src)


def _extract_jvm_const_keysets(clean: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for m in _JVM_CONST_KEYSET_RE.finditer(clean):
        cname = m.group(1)
        lits = [k for k in re.findall(r'"([A-Za-z_][A-Za-z0-9_.-]{1,60})"', m.group(2)) if k not in _JVM_MAP_KEY_NOISE]
        if lits:
            out[cname] = lits[:48]
    return out


def _extract_jvm_map_keys(body: str, class_const_keysets: dict[str, list[str]] | None = None) -> list[str]:
    """Extract literal map/field keys inspected inside a JVM method body (ignoring unrelated List.of/Set.of)."""
    keys: set[str] = set()
    for km in _JVM_MAP_KEY_DIRECT_RE.finditer(body):
        k = km.group(1)
        if k not in _JVM_MAP_KEY_NOISE:
            keys.add(k)
    # Only collect List.of/Set.of/CONST keys when iterated into a map lookup/mutation in the loop body
    for fm in _JVM_MAP_KEY_FOR_LOOP_RE.finditer(body):
        lvar = fm.group(1)
        lit_args = fm.group(2)
        const_ref = fm.group(3)
        b_end = _balanced_delim_slice(body, fm.end() - 1, "{", "}", max_len=4000)
        loop_body = body[fm.end() : b_end - 1] if b_end > 0 else body[fm.end() : fm.end() + 400]
        if not re.search(rf"\.\s*(?:containsKey|get|getOrDefault|put|putIfAbsent|remove)\s*\(\s*{re.escape(lvar)}\b", loop_body):
            continue
        if lit_args:
            for lit in re.findall(r'"([A-Za-z_][A-Za-z0-9_.-]{1,60})"', lit_args):
                if lit not in _JVM_MAP_KEY_NOISE:
                    keys.add(lit)
        elif const_ref and class_const_keysets and const_ref in class_const_keysets:
            keys.update(class_const_keysets[const_ref])
    # Also recognize `CONST_KEYS.contains(key)` when method inspects map keys (`keySet`/`entrySet`/`containsKey`)
    if class_const_keysets and re.search(r"\b(?:containsKey|keySet|entrySet)\s*\(", body):
        for cname, ckeys in class_const_keysets.items():
            if re.search(rf"\b{re.escape(cname)}\s*\.\s*(?:contains|stream|forEach)\s*\(", body):
                keys.update(ckeys)
    return sorted(keys)[:48]


def _balanced_delim_slice(src: str, open_idx: int, open_ch: str, close_ch: str, max_len: int = 16000) -> int:
    """Return index immediately after matching close_ch, or -1 if unbalanced."""
    n = min(len(src), open_idx + max_len)
    if open_idx >= n or src[open_idx] != open_ch:
        return -1
    depth = 0
    i = open_idx
    in_q = ""
    while i < n:
        ch = src[i]
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = ""
        else:
            if ch == '"' and src.startswith('"""', i):
                end_tb = src.find('"""', i + 3)
                if end_tb == -1:
                    return -1
                i = end_tb + 3
                continue
            if ch in ('"', "'"):
                in_q = ch
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return i + 1
        i += 1
    return -1


_JVM_PREDICATE_GUARD_RE = re.compile(
    r"^(?:has|is|can|needs|should|supports|contains|matches|requires|allow|check)[A-Z]"
)


def _find_top_level_semi(masked_src: str, start: int, max_len: int = 2000) -> int:
    """Find next `;` at paren/brace depth 0 on string-masked JVM source, or -1."""
    n = min(len(masked_src), start + max_len)
    dp = 0
    db = 0
    for i in range(start, n):
        ch = masked_src[i]
        if ch == "(":
            dp += 1
        elif ch == ")":
            dp = max(0, dp - 1)
        elif ch == "{":
            db += 1
        elif ch == "}":
            db = max(0, db - 1)
        elif ch == ";" and dp == 0 and db == 0:
            return i
    return -1


def _extract_jvm_guard_call_pairs(
    body_chunk: str,
    enclosing_method: str,
    base_offset: int,
    lidx: LineIndex,
    var_types: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Extract `(guardFn, targetFn)` pairs where `if (guardFn(...)) { targetFn(...) }` or early-return `if (!guardFn(...)) return/throw ...; targetFn(...)`."""
    masked = _mask_jvm_strings_keep_newlines(body_chunk)
    vmap = var_types or {}

    def _resolve_receiver(raw_recv: str) -> str | None:
        if not raw_recv or raw_recv == "this":
            return ""
        if raw_recv[:1].isupper():
            return raw_recv
        if raw_recv in vmap:
            return vmap[raw_recv]
        return None  # Unknown local variable (e.g. map.get, list.isEmpty) — do not misattribute to local class

    pairs: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for im in re.finditer(r"\bif\s*\(", masked):
        p_open = im.end() - 1
        p_end = _balanced_delim_slice(masked, p_open, "(", ")", max_len=1200)
        if p_end < 0:
            continue
        cond = masked[p_open + 1 : p_end - 1]
        guards: list[tuple[str, str]] = []
        seen_g: set[tuple[str, str]] = set()
        for gm in _JVM_CALL_REF_RE.finditer(cond):
            raw_recv, g_fn = gm.group(1) or "", gm.group(2)
            if g_fn in _JVM_GUARD_SKIP_FUNCS or not _JVM_PREDICATE_GUARD_RE.match(g_fn):
                continue
            g_cls = _resolve_receiver(raw_recv)
            if g_cls is None:
                continue
            if (g_cls, g_fn) not in seen_g:
                seen_g.add((g_cls, g_fn))
                guards.append((g_cls, g_fn))
        if not guards:
            continue
        j = p_end
        while j < len(masked) and masked[j].isspace():
            j += 1
        if j >= len(masked):
            continue
        if masked[j] == "{":
            b_end = _balanced_delim_slice(masked, j, "{", "}", max_len=8000)
            if b_end < 0:
                continue
            if_body = masked[j + 1 : b_end - 1]
        else:
            semi = _find_top_level_semi(masked, j)
            if semi < 0:
                continue
            b_end = semi + 1
            if_body = masked[j:b_end]
        # Only treat as negated early exit when if_body directly returns/continues/throws (not inside a nested if)
        if_body_flat = re.sub(r"\{[^{}]*\}", " ", if_body)
        is_neg_early_return = (
            any(
                re.search(rf"(?<![!=])!\s*(?:[A-Za-z_]\w*\s*\.\s*)?{re.escape(g_fn)}\b", cond)
                for _, g_fn in guards
            )
            and bool(re.search(r"\b(?:return|continue|throw)\b", if_body_flat))
            and not re.search(r"\belse\b", masked[b_end : b_end + 32])
        )
        target_scope = masked[b_end : min(len(masked), b_end + 3500)] if is_neg_early_return else if_body
        targets: list[tuple[str, str]] = []
        seen_t: set[tuple[str, str]] = set()
        for tm in _JVM_CALL_REF_RE.finditer(target_scope):
            raw_t_recv, t_fn = tm.group(1) or "", tm.group(2)
            if t_fn in _JVM_GUARD_SKIP_FUNCS:
                continue
            t_cls = _resolve_receiver(raw_t_recv)
            if t_cls is None:
                continue
            if (t_cls, t_fn) not in seen_t:
                seen_t.add((t_cls, t_fn))
                targets.append((t_cls, t_fn))
        if not targets:
            continue
        ln = lidx.line_of(base_offset + im.start())
        for g_cls, g_fn in guards[:4]:
            for t_cls, t_fn in targets[:24]:
                if g_fn == t_fn and g_cls == t_cls:
                    continue
                k = (g_cls, g_fn, t_cls, t_fn)
                if k not in seen:
                    seen.add(k)
                    pairs.append({
                        "enclosingMethod": enclosing_method,
                        "guardClass": g_cls,
                        "guardMethod": g_fn,
                        "targetClass": t_cls,
                        "targetMethod": t_fn,
                        "line": ln,
                    })
                if len(pairs) >= 40:
                    return pairs
    return pairs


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
    has_mp_service: bool = False,
) -> dict[str, Any]:
    """Extract method spans `[startLine, endLine]` and per-method type/mapper/collaborator/SQL footprints."""
    lidx = LineIndex(clean)
    methods: list[dict[str, Any]] = []
    fn_calls: dict[str, list[str]] = {}
    method_mapper_calls: dict[str, dict[str, list[str]]] = {}
    method_collab_calls: dict[str, dict[str, list[str]]] = {}
    method_raw_writes: dict[str, list[str]] = {}
    method_mp_self_writes: list[str] = []
    raw_self_calls: dict[str, set[str]] = collections.defaultdict(set)
    async_methods: list[str] = []
    after_commit_methods: list[str] = []
    after_commit_calls: list[dict[str, Any]] = []
    guard_call_pairs: list[dict[str, Any]] = []
    class_const_keysets = _extract_jvm_const_keysets(clean)
    all_var_types: dict[str, str] = {**mapper_vars, **collab_vars}

    mvar_patterns = [(mvar, mtype, re.compile(rf"\b{re.escape(mvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(")) for mvar, mtype in mapper_vars.items()]
    cvar_patterns = [(cvar, ctype, re.compile(rf"\b{re.escape(cvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(")) for cvar, ctype in collab_vars.items()]
    get_base_mapper_re = re.compile(r"\bgetBaseMapper\s*\(\s*\)\s*\.\s*([a-zA-Z_]\w*)\s*\(")
    mp_read_re = re.compile(
        r"(?:(?:\bthis|\bsuper)\s*\.\s*|(?:^|[;{}()\n=:,]|return|&&|\|\||!)\s*)"
        r"(getById|getOne|getMap|getObj|list|listByIds|listByMap|listMaps|listObjs|page|pageMaps|count|exists|lambdaQuery|ktQuery)\s*\("
    )
    self_call_re = re.compile(r"(?<![.\w])(?:this\s*\.\s*)?([a-zA-Z_]\w*)\s*\(")
    self_mref_re = re.compile(r"\bthis\s*::\s*([a-zA-Z_]\w*)\b")
    async_annot_re = re.compile(r"@(?:[\w.]+\.)?Async\b")
    tx_listener_re = re.compile(r"@(?:[\w.]+\.)?TransactionalEventListener\b")
    after_commit_re = re.compile(r"\b(?:afterCommit|afterCompletion)\s*\([^)]*\)\s*\{")

    first_brace = clean.find("{")
    class_is_async = bool(first_brace > 0 and async_annot_re.search(clean[:first_brace]))

    def _extract_after_commit_bodies(chunk_txt: str) -> list[str]:
        bodies: list[str] = []
        for acm in after_commit_re.finditer(chunk_txt):
            i = acm.end() - 1
            depth = 0
            in_q = ""
            n_ch = len(chunk_txt)
            while i < n_ch:
                ch = chunk_txt[i]
                if in_q:
                    if ch == "\\" and i + 1 < n_ch:
                        i += 2
                        continue
                    if ch == in_q:
                        in_q = ""
                else:
                    if ch in ('"', "'"):
                        in_q = ch
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            bodies.append(chunk_txt[acm.end() : i])
                            break
                i += 1
        return bodies

    brace_depth = 0
    paren_depth = 0
    stmt_start = 0
    active_method: tuple[str, int, int, bool, bool, bool, str] | None = None  # (name, stmt_start_off, body_open_off, is_async, is_tx_listener, is_override, visibility)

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
                            vis_m = _JVM_VISIBILITY_RE.search(hdr)
                            m_abs: dict[str, Any] = {"name": mname, "startLine": sl, "endLine": el, "isAbstract": True}
                            if vis_m:
                                m_abs["visibility"] = vis_m.group(1)
                            if _JVM_OVERRIDE_ANNOT_RE.search(hdr):
                                m_abs["isOverride"] = True
                            methods.append(m_abs)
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
                            is_async_m = class_is_async or bool(async_annot_re.search(hdr))
                            is_tx_l = bool(tx_listener_re.search(hdr))
                            is_ovr_m = bool(_JVM_OVERRIDE_ANNOT_RE.search(hdr))
                            vis_m2 = _JVM_VISIBILITY_RE.search(hdr)
                            vis_str = vis_m2.group(1) if vis_m2 else "package"
                            active_method = (mname, stmt_start + lead_ws, m.start(), is_async_m, is_tx_l, is_ovr_m, vis_str)
            brace_depth += 1
        elif tok == "}" and paren_depth == 0:
            brace_depth = max(0, brace_depth - 1)
            if brace_depth == 1:
                if active_method is not None:
                    mname, h_off, body_open_off, is_async_m, is_tx_l, is_ovr_m, vis_str = active_method
                    active_method = None
                    sl = lidx.line_of(h_off)
                    el = lidx.line_of(m.end())
                    chunk = clean[h_off : m.end()]
                    body_chunk = clean[body_open_off + 1 : m.end() - 1]
                    used_set: set[str] = set(_UPPER_IDENT_RE.findall(chunk)) - {stem}

                    # Record unqualified / `this.` / `this::` calls for intra-class helper resolution after loop
                    for sc in self_call_re.findall(body_chunk):
                        if sc not in _JVM_CONTROL_KEYWORDS and sc != mname:
                            raw_self_calls[mname].add(sc)
                    for mr in self_mref_re.findall(body_chunk):
                        if mr not in _JVM_CONTROL_KEYWORDS and mr != mname:
                            raw_self_calls[mname].add(mr)

                    m_calls: dict[str, set[str]] = collections.defaultdict(set)
                    for _, mtype, rx in mvar_patterns:
                        found_m = rx.findall(chunk)
                        if found_m:
                            m_calls[mtype].update(found_m)
                            used_set.add(mtype)
                            used_set.update(found_m)
                    if inherited_mappers:
                        gbm_calls = get_base_mapper_re.findall(chunk)
                        if gbm_calls:
                            for im in inherited_mappers:
                                m_calls[im].update(gbm_calls)
                                used_set.add(im)
                                used_set.update(gbm_calls)
                    if inherited_mappers or has_mp_service:
                        inh_w = set(mp_write_re.findall(body_chunk))
                        if mp_lambda_re.search(body_chunk):
                            inh_w.add("update")
                        if inh_w:
                            if mname not in method_mp_self_writes:
                                method_mp_self_writes.append(mname)
                            for im in inherited_mappers:
                                m_calls[im].update(inh_w)
                                used_set.add(im)
                                used_set.update(inh_w)
                        if inherited_mappers:
                            inh_r = set(mp_read_re.findall(body_chunk))
                            if inh_r:
                                for im in inherited_mappers:
                                    m_calls[im].update(inh_r)
                                    used_set.add(im)
                                    used_set.update(inh_r)

                    c_calls: dict[str, set[str]] = collections.defaultdict(set)
                    for _, ctype, rx in cvar_patterns:
                        found_c = rx.findall(chunk)
                        if found_c:
                            c_calls[ctype].update(found_c)
                            used_set.add(ctype)
                            used_set.update(found_c)

                    sql_res = extract_sql_fn(chunk)
                    rw, rr, rl = sql_res[0], sql_res[1], sql_res[2]
                    for tbl in (rw | rr | rl):
                        used_set.add(f"table:{tbl}")

                    if is_async_m and mname not in async_methods:
                        async_methods.append(mname)

                    ac_bodies = _extract_after_commit_bodies(chunk) if ("afterCommit" in chunk or "afterCompletion" in chunk) else []
                    if is_tx_l:
                        ac_bodies.append(chunk)
                    if ac_bodies:
                        if mname not in after_commit_methods:
                            after_commit_methods.append(mname)
                        ac_blob = "\n".join(ac_bodies)
                        ac_collab: dict[str, set[str]] = collections.defaultdict(set)
                        for _, ctype, rx in cvar_patterns:
                            fc = rx.findall(ac_blob)
                            if fc:
                                ac_collab[ctype].update(fc)
                        ac_mapper: dict[str, set[str]] = collections.defaultdict(set)
                        for _, mtype, rx in mvar_patterns:
                            fm = rx.findall(ac_blob)
                            if fm:
                                ac_mapper[mtype].update(fm)
                        if inherited_mappers:
                            ac_gbm = get_base_mapper_re.findall(ac_blob)
                            if ac_gbm:
                                for im in inherited_mappers:
                                    ac_mapper[im].update(ac_gbm)
                            ac_inh = set(mp_write_re.findall(ac_blob))
                            if mp_lambda_re.search(ac_blob):
                                ac_inh.add("update")
                            if ac_inh:
                                for im in inherited_mappers:
                                    ac_mapper[im].update(ac_inh)
                        ac_sql = extract_sql_fn(ac_blob)
                        ac_rw, ac_rl = ac_sql[0], ac_sql[2]
                        after_commit_calls.append({
                            "method": mname,
                            "collabCalls": {k: sorted(v) for k, v in ac_collab.items()},
                            "mapperCalls": {k: sorted(v) for k, v in ac_mapper.items()},
                            "rawWriteTables": sorted(ac_rw | ac_rl),
                        })

                    m_rec: dict[str, Any] = {"name": mname, "startLine": sl, "endLine": el}
                    if is_ovr_m:
                        m_rec["isOverride"] = True
                    if vis_str in ("public", "protected"):
                        m_rec["visibility"] = vis_str
                    sr_m = _JVM_SIMPLE_RETURN_RE.match(body_chunk)
                    if sr_m:
                        m_rec["simpleReturn"] = re.sub(r"\s+", " ", sr_m.group(1).strip())
                    m_keys = _extract_jvm_map_keys(body_chunk, class_const_keysets=class_const_keysets)
                    if len(m_keys) >= 2:
                        m_rec["mapKeys"] = m_keys
                    if len(guard_call_pairs) < 80 and "if" in body_chunk:
                        g_pairs = _extract_jvm_guard_call_pairs(
                            body_chunk, mname, body_open_off + 1, lidx, var_types=all_var_types
                        )
                        for gp in g_pairs:
                            if len(guard_call_pairs) < 80:
                                guard_call_pairs.append(gp)
                    methods.append(m_rec)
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

    # Resolve intra-class helper method calls against all declared methods in this class
    known_method_names = {m["name"] for m in methods}
    if known_method_names and raw_self_calls:
        for caller_m, cands in raw_self_calls.items():
            matched_helpers = (cands & known_method_names) - {caller_m}
            if matched_helpers:
                fn_calls[caller_m] = sorted(set(fn_calls.get(caller_m, ())) | matched_helpers)

    return {
        "methods": methods[:160],
        "functions": list(dict.fromkeys(m["name"] for m in methods))[:160],
        "functionCalls": fn_calls,
        "methodMapperCalls": method_mapper_calls,
        "methodCollabCalls": method_collab_calls,
        "methodRawWriteTables": method_raw_writes,
        "methodMpSelfWrites": method_mp_self_writes,
        "asyncMethods": async_methods[:60],
        "afterCommitMethods": after_commit_methods[:60],
        "afterCommitCalls": after_commit_calls[:60],
        "guardCallPairs": guard_call_pairs[:80],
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
        listener_kind = m.group(1)
        body = m.group(2)
        ln = lidx.line_of(m.end())
        meth = _enclosing_method_at(ln, method_spans) or _enclosing_method_at(ln + 2, method_spans)
        if listener_kind == "RocketMQMessageListener":
            tm_rmq = re.search(r'\btopic\s*=\s*([^,)\n]+)', body)
            sm_rmq = re.search(r'\bselectorExpression\s*=\s*([^,)\n]+)', body)
            if tm_rmq:
                topic_toks = _extract_key_tokens_from_expr(tm_rmq.group(1), stem, require_namespace_for_literal=False)
                tags: list[str] = ["*"]
                if sm_rmq:
                    raw_sel_expr = sm_rmq.group(1).strip()
                    m_qlit = re.fullmatch(r'"([^"]*)"', raw_sel_expr)
                    if m_qlit:
                        raw_sel = m_qlit.group(1).strip()
                        tags = [t.strip() for t in raw_sel.split("||") if t.strip()] if (raw_sel and raw_sel != "*") else ["*"]
                    else:
                        sel_toks = _extract_key_tokens_from_expr(raw_sel_expr, stem, require_namespace_for_literal=False)
                        if sel_toks:
                            tags = sel_toks
                for ttok in topic_toks:
                    for tg in tags:
                        events_sub.append({"kind": "mq", "token": f"{ttok}:{tg}", "method": meth})
                continue
        for tok in _extract_key_tokens_from_expr(body, stem, require_namespace_for_literal=False):
            events_sub.append({"kind": "mq", "token": tok, "method": meth})

    for m in _JVM_MQ_SEND_RE.finditer(clean):
        args_s = m.group(1) or m.group(2) or m.group(3) or ""
        is_rmq_send = bool(m.group(3))
        # Use up to first 2 arguments (exchange, routingKey / topic)
        parts = args_s.split(",")[:2]
        meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        for p in parts:
            if is_rmq_send and "+" in p:
                # Support RocketMQ `TOPIC_CONST + ":TAG_ORDER_CREATED"` concatenation
                m_cat = re.search(r'\b(?:([A-Z]\w*)\.)?([A-Z][A-Z0-9_]{2,})\s*\+\s*":([A-Za-z0-9_*-]+)"', p)
                if m_cat:
                    c_owner = m_cat.group(1) or stem
                    events_pub.append({"kind": "mq", "token": f"const:{c_owner}.{m_cat.group(2)}:{m_cat.group(3)}", "method": meth})
                    continue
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

    def _annot_target_method(ln_end: int, pos_end: int = -1) -> str:
        direct = _enclosing_method_at(ln_end, method_spans)
        if direct:
            return direct
        if pos_end >= 0:
            tail_m = _strip_leading_jvm_annotations(clean[pos_end : pos_end + 8000])
            head_m = tail_m[:260]
            if not re.match(r"\s*(?:public|protected|private|static|final|abstract|\s)*(?:class|interface|enum|record)\b", head_m):
                msig_m = re.match(r"[^;{}=)]*?\b([a-zA-Z_]\w*)\s*\(", head_m)
                if msig_m and msig_m.group(1) not in _JVM_CONTROL_KEYWORDS and msig_m.group(1) != stem:
                    return msig_m.group(1)
        # Handle stacked annotations above a method signature (including >15-line multiline @Operation/@Parameter blocks)
        nearest_name = ""
        nearest_delta = 65
        for sp in method_spans:
            st_ln = int(sp.get("startLine") or 0)
            if ln_end <= st_ln < ln_end + nearest_delta:
                nearest_delta = st_ln - ln_end
                nearest_name = str(sp.get("name") or "")
        return nearest_name

    for m in _JVM_LOCK_ANNOT_RE.finditer(clean):
        ln = lidx.line_of(m.end())
        meth = _annot_target_method(ln, m.end())
        toks = _extract_key_tokens_from_expr(m.group(1), stem, require_namespace_for_literal=False)
        for tok in toks:
            locks.append({"token": tok, "method": meth})
    for m in _JVM_REDISSON_LOCK_RE.finditer(clean):
        expr = m.group(1) or m.group(2) or ""
        meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        for tok in _extract_key_tokens_from_expr(expr, stem, local_key_vars=local_key_vars, require_namespace_for_literal=True):
            locks.append({"token": tok, "method": meth})

    # 5. RBAC Permission Checks & Dynamic Config / Feature Flags
    perms_check: list[dict[str, str]] = []
    configs_read: list[dict[str, str]] = []
    for m in _JVM_PERM_ANNOT_RE.finditer(clean):
        body = m.group(1)
        ln = lidx.line_of(m.end())
        meth = _annot_target_method(ln)
        codes = extract_permission_codes_from_text(body)
        if codes:
            for c in codes:
                perms_check.append({"token": f"lit:{c}", "method": meth})
        else:
            for tok in _extract_key_tokens_from_expr(body, stem, require_namespace_for_literal=True):
                if tok.startswith("const:"):
                    perms_check.append({"token": tok, "method": meth})

    for m in _JVM_CONFIG_ANNOT_RE.finditer(clean):
        cfg_k = (m.group(1) or m.group(2) or "").strip()
        if cfg_k and not cfg_k.lower().startswith(_JVM_FRAMEWORK_CONFIG_PREFIXES):
            meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
            configs_read.append({"token": f"lit:{cfg_k}", "method": meth})
    for m in _JVM_CONFIG_CALL_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), method_spans)
        for tok in _extract_key_tokens_from_expr(m.group(1), stem, require_namespace_for_literal=True):
            configs_read.append({"token": tok, "method": meth})

    # 6. Spring AOP Aspects, Reusable @Pointcut Holders & Custom Annotation Usage
    is_aspect = bool(_JVM_ASPECT_ANNOT_RE.search(clean))
    bm_name = _JVM_SPRING_BEAN_NAME_RE.search(clean)
    spring_bean_name = bm_name.group(1) if bm_name else ""
    # Extract @Pointcut declarations on ALL JVM classes (including non-@Aspect holder classes like CommonPointcuts)
    pointcuts: dict[str, str] = {}
    for pm in _JVM_POINTCUT_OPEN_RE.finditer(clean):
        bal = _read_balanced_paren_body(clean, pm.end() - 1)
        if not bal:
            continue
        pc_args, pc_end = bal
        pc_lits = re.findall(r'"((?:\\.|[^"\\]){2,400})"', pc_args)
        if not pc_lits:
            continue
        pc_tail = _strip_leading_jvm_annotations(clean[pc_end : pc_end + 240])
        pc_sig = re.search(r"\b([a-zA-Z_]\w*)\s*\(", pc_tail)
        if pc_sig:
            pointcuts[pc_sig.group(1)] = " ".join(pc_lits)
    # Expand chained local pointcuts inside the same class (2 passes)
    if len(pointcuts) >= 2:
        for _ in range(2):
            changed_local_pc = False
            for k_pc, v_pc in list(pointcuts.items()):
                new_v = v_pc
                for other_pc, other_expr in pointcuts.items():
                    if other_pc == k_pc:
                        continue
                    pat_pc = rf"(?<![.\w]){re.escape(other_pc)}\s*\([^)]*\)"
                    if re.search(pat_pc, new_v):
                        new_v = re.sub(pat_pc, lambda _m, _e=other_expr: f"({_e})", new_v)
                if new_v != v_pc:
                    pointcuts[k_pc] = new_v
                    changed_local_pc = True
            if not changed_local_pc:
                break

    aop_advices: list[dict[str, str]] = []
    aop_raw_advices: list[dict[str, Any]] = []
    if is_aspect or _JVM_ADVICE_OPEN_RE.search(clean):
        for am in _JVM_ADVICE_OPEN_RE.finditer(clean):
            adv_kind = am.group(1)
            bal = _read_balanced_paren_body(clean, am.end() - 1)
            if not bal:
                continue
            raw_args, adv_end = bal
            # Strip non-pointcut named attributes (returning/throwing/argNames) before extracting pointcut strings
            cleaned_args = re.sub(r'\b(?:returning|throwing|argNames)\s*=\s*"(?:\\.|[^"\\])*"', "", raw_args)
            lits = re.findall(r'"((?:\\.|[^"\\]){2,400})"', cleaned_args)
            if not lits:
                continue
            expr = " ".join(lits)
            # Expand references to local @Pointcut methods (including parameterized & chained pointcuts, 2 passes)
            for _ in range(2):
                changed_pc = False
                for pc_name, pc_expr in pointcuts.items():
                    pat_pc = rf"(?<![.\w]){re.escape(pc_name)}\s*\([^)]*\)"
                    if re.search(pat_pc, expr):
                        expr = re.sub(pat_pc, lambda _m, _e=pc_expr: f"({_e})", expr)
                        changed_pc = True
                if not changed_pc:
                    break
            # Skip stacked annotations (e.g. @Order(1) or long @Operation) after advice before reading method header
            tail = _strip_leading_jvm_annotations(clean[adv_end : adv_end + 8000])
            sig_m = re.search(r"\b([a-zA-Z_]\w*)\s*\(([^)]{0,320})\)", tail)
            adv_meth = sig_m.group(1) if sig_m else _enclosing_method_at(lidx.line_of(adv_end), method_spans)
            param_types: dict[str, str] = {}
            if sig_m:
                for pseg in sig_m.group(2).split(","):
                    pm_t = re.search(r"\b([A-Z][A-Za-z0-9_]*)\s+([a-z_][A-Za-z0-9_]*)\s*$", pseg.strip())
                    if pm_t:
                        param_types[pm_t.group(2)] = pm_t.group(1)
            aop_advices.extend(_parse_aop_pointcut_expr(expr, adv_kind, adv_meth, param_types))
            # Retain advices referencing cross-class qualified @Pointcut methods (`CommonPointcuts.sharedOps()`) for pass-2 expansion
            stripped_expr = _strip_aop_designator_calls(expr)
            if _JVM_AOP_QUAL_PC_REF_RE.search(stripped_expr):
                aop_raw_advices.append({
                    "adviceKind": adv_kind,
                    "method": adv_meth,
                    "rawExpr": expr[:400],
                    "paramTypes": param_types,
                })

    aop_annots_used: list[dict[str, Any]] = []
    if not is_aspect:
        # Locate primary class/interface body `{` so class-level vs method-level vs field-level annotations never blur!
        cls_hdr_m = re.search(rf"\b(?:class|interface|enum|record)\s+{re.escape(stem)}\b[^{{;]*\{{", clean)
        if not cls_hdr_m:
            cls_hdr_m = re.search(r"\b(?:class|interface|enum|record)\s+[A-Za-z_]\w*[^{;]*\{", clean)
        class_brace_pos = (cls_hdr_m.end() - 1) if cls_hdr_m else -1
        seen_ann_use: set[tuple[str, str, bool]] = set()
        for am in _JVM_ANY_ANNOT_RE.finditer(clean):
            aname = am.group(1)
            if aname in _JVM_COMMON_NON_AOP_ANNOTS:
                continue
            pos_a = am.start()
            ln = lidx.line_of(pos_a)
            if class_brace_pos >= 0 and pos_a < class_brace_pos:
                meth = ""
                is_cls_lvl = True
            else:
                is_cls_lvl = False
                meth = _enclosing_method_at(ln, method_spans)
                if not meth:
                    # Forward-scan past stacked annotations (including >600-char @Operation + @Parameter blocks) to bind exact method name
                    tail_a = _strip_leading_jvm_annotations(clean[pos_a : pos_a + 8000])
                    head_a = tail_a[:260]
                    if not re.match(r"\s*(?:public|protected|private|static|final|abstract|\s)*(?:class|interface|enum|record)\b", head_a):
                        msig = re.match(r"[^;{}=)]*?\b([a-zA-Z_]\w*)\s*\(", head_a)
                        if msig and msig.group(1) not in _JVM_CONTROL_KEYWORDS and msig.group(1) != stem:
                            meth = msig.group(1)
                if not meth:
                    # Fallback: nearest method span starting right below stacked annotations ONLY if no `;` or `}` intervenes
                    for ms in method_spans:
                        sl_m = ms.get("startLine", 0)
                        if ln <= sl_m <= ln + 65:
                            between = clean[am.end() : lidx.offset_of(sl_m)] if hasattr(lidx, "offset_of") else clean[am.end() : am.end() + 8000]
                            if ";" not in between and "}" not in between:
                                meth = ms["name"]
                            break
            k_ann = (aname, meth, is_cls_lvl)
            if k_ann not in seen_ann_use:
                seen_ann_use.add(k_ann)
                aop_annots_used.append({"name": aname, "method": meth, "isClassLevel": is_cls_lvl})

    def _dedup(items: list[dict[str, str]]) -> list[dict[str, str]]:
        seen_k: set[tuple[tuple[str, str], ...]] = set()
        res: list[dict[str, str]] = []
        for it in items:
            k = tuple(sorted(it.items()))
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
        "permsCheck": _dedup(perms_check),
        "configsRead": _dedup(configs_read),
        "dlxForwards": sorted(set(dlx_forwards)),
        "isAspect": is_aspect,
        "springBeanName": spring_bean_name,
        "aopPointcuts": pointcuts,
        "aopAdvices": _dedup(aop_advices),
        "aopRawAdvices": aop_raw_advices,
        "aopAnnotationsUsed": aop_annots_used,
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
    perms_check: list[dict[str, str]] = []
    configs_read: list[dict[str, str]] = []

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
        elif cname in ("os.getenv", "os.environ.get") and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            env_k = node.args[0].value.strip()
            if len(env_k) >= 4 and env_k not in _PY_IGNORE_ENV_KEYS:
                configs_read.append({"token": f"lit:{env_k}", "method": meth})
        elif attr in ("require_permission", "require_perm", "check_permission", "has_perm", "PermissionChecker"):
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                for pc in extract_permission_codes_from_text(f"'{node.args[0].value}'"):
                    perms_check.append({"token": f"lit:{pc}", "method": meth})

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("require_permission", "require_perm", "check_permission", "has_perm", "PermissionChecker"):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    ln = getattr(node, "lineno", 0)
                    meth = _enclosing_method_at(ln, spans) if ln else ""
                    for pc in extract_permission_codes_from_text(f"'{node.args[0].value}'"):
                        perms_check.append({"token": f"lit:{pc}", "method": meth})

    return {
        "methodSpans": spans[:160],
        "functionCalls": fn_calls,
        "eventsPub": events_pub,
        "eventsSub": events_sub,
        "cachesRead": caches_read,
        "cachesEvict": caches_evict,
        "locks": locks,
        "permsCheck": perms_check,
        "configsRead": configs_read,
    }


def extract_ts_methods_and_channels(clean: str, is_backend_controller: bool = False) -> dict[str, Any]:
    """Extract TS/JS/Vue function spans, module-level reactive text, EventBus, WebStorage, Query-Cache, Perm & Config channels."""
    lidx = LineIndex(clean)
    spans: list[dict[str, Any]] = []
    fn_calls: dict[str, list[str]] = {}
    top_level_chunks: list[str] = []
    top_cursor = 0

    brace_depth = 0
    paren_depth = 0
    stmt_start = 0
    active_fn: tuple[int, str, int] | None = None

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
            if brace_depth == 0:
                top_level_chunks.append(clean[top_cursor : m.start()])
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
            if brace_depth == 0:
                top_cursor = m.end()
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
    if brace_depth == 0 and top_cursor < len(clean):
        top_level_chunks.append(clean[top_cursor:])
    module_top_level_text = "\n".join(top_level_chunks)

    events_pub: list[dict[str, str]] = []
    events_sub: list[dict[str, str]] = []
    caches_read: list[dict[str, str]] = []
    caches_write: list[dict[str, str]] = []
    caches_evict: list[dict[str, str]] = []
    perms_check: list[dict[str, str]] = []
    perms_guard: list[dict[str, str]] = []
    configs_read: list[dict[str, str]] = []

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
    for m in _TS_STORAGE_SET_RE.finditer(clean):
        sk = next((g for g in m.groups() if g), "").strip()
        if sk:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            caches_write.append({"token": f"fe_storage:{sk}", "method": meth})
    for m in _TS_STORAGE_CLEAR_RE.finditer(clean):
        sk = next((g for g in m.groups() if g), "").strip()
        if sk:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            caches_evict.append({"token": f"fe_storage:{sk}", "method": meth})
    for m in _TS_STORAGE_READ_RE.finditer(clean):
        sk = next((g for g in m.groups() if g), "").strip()
        if sk:
            meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
            caches_read.append({"token": f"fe_storage:{sk}", "method": meth})

    for m in _TS_QUERY_READ_CALL_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        for qk in _extract_ts_query_keys(m.group(1)):
            caches_read.append({"token": f"query:{qk}", "method": meth})
    for m in _TS_QUERY_EVICT_CALL_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        for qk in _extract_ts_query_keys(m.group(1)):
            caches_evict.append({"token": f"query:{qk}", "method": meth})
    for m in _TS_SWR_READ_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        caches_read.append({"token": f"query:{m.group(1).strip()}", "method": meth})
    for m in _TS_SWR_EVICT_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        caches_evict.append({"token": f"query:{m.group(1).strip()}", "method": meth})
    for m in _TS_RTK_PROVIDES_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        caches_read.append({"token": f"query:{m.group(1).strip()}", "method": meth})
    for m in _TS_RTK_INVALIDATES_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        caches_evict.append({"token": f"query:{m.group(1).strip()}", "method": meth})

    for m in _TS_PERM_DIRECTIVE_OR_CALL_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        is_nest_decorator = bool(m.group(3)) or is_backend_controller
        snippet = m.group(1) or m.group(2) or m.group(3) or m.group(4) or ""
        bucket = perms_check if is_nest_decorator else perms_guard
        for pc in extract_permission_codes_from_text(snippet):
            bucket.append({"token": f"lit:{pc}", "method": meth})
    for m in _TS_ENV_CONFIG_RE.finditer(clean):
        meth = _enclosing_method_at(lidx.line_of(m.start()), spans)
        configs_read.append({"token": f"lit:{m.group(1)}", "method": meth})

    return {
        "functions": list(dict.fromkeys(s["name"] for s in spans))[:160],
        "methodSpans": spans[:160],
        "functionCalls": fn_calls,
        "moduleTopLevelText": module_top_level_text,
        "eventsPub": events_pub,
        "eventsSub": events_sub,
        "cachesRead": caches_read,
        "cachesWrite": caches_write,
        "cachesEvict": caches_evict,
        "permsCheck": perms_check,
        "permsGuard": perms_guard,
        "configsRead": configs_read,
    }


def extract_go_methods_and_fields(clean: str, camel_to_snake_fn: Any) -> dict[str, Any]:
    """Zero-dependency Go function span & struct field (`json` / `gorm`) extractor."""
    lidx = LineIndex(clean)
    spans: list[dict[str, Any]] = []
    fn_calls: dict[str, list[str]] = {}
    brace_depth = 0
    paren_depth = 0
    stmt_start = 0
    active_fn: tuple[str, int] | None = None

    for m in _SCAN_TOKENS_RE.finditer(clean):
        tok = m.group()
        if len(tok) > 1:
            continue
        if tok == "(":
            paren_depth += 1
        elif tok == ")":
            paren_depth = max(0, paren_depth - 1)
        elif tok == "{" and paren_depth == 0:
            if brace_depth == 0:
                hdr = clean[stmt_start : m.start()].strip()
                fm = _GO_FUNC_HDR_RE.search(hdr)
                if fm:
                    fn_nm = fm.group(1)
                    fn_pos = clean.find("func", stmt_start)
                    active_fn = (fn_nm, fn_pos if fn_pos != -1 else stmt_start)
            brace_depth += 1
        elif tok == "}" and paren_depth == 0:
            brace_depth = max(0, brace_depth - 1)
            if brace_depth == 0:
                if active_fn is not None:
                    fn_nm, h_off = active_fn
                    active_fn = None
                    sl = lidx.line_of(h_off)
                    el = lidx.line_of(m.end())
                    chunk = clean[h_off : m.end()]
                    used = sorted(set(_IDENT_RE.findall(chunk)) - {fn_nm, "func", "return", "var", "if", "else", "for", "err", "nil"})
                    spans.append({"name": fn_nm, "startLine": sl, "endLine": el})
                    fn_calls[fn_nm] = used
                stmt_start = m.end()

    fields: list[dict[str, Any]] = []
    seen_f: set[str] = set()
    for sm in _GO_STRUCT_BLOCK_RE.finditer(clean):
        owner, body = sm.group(1), sm.group(2)
        for fm in _GO_STRUCT_FIELD_LINE_RE.finditer(body):
            fname, ftype, ftag = fm.group(1), fm.group(2), fm.group(3) or ""
            if f"{owner}.{fname}" in seen_f:
                continue
            seen_f.add(f"{owner}.{fname}")
            gm = _GO_GORM_COL_RE.search(ftag)
            jm = _GO_JSON_TAG_RE.search(ftag)
            col = (gm.group(1) if gm else (jm.group(1) if (jm and jm.group(1) != "-") else camel_to_snake_fn(fname))).lower()
            fields.append({
                "name": jm.group(1) if (jm and jm.group(1) != "-") else fname,
                "column": col,
                "persisted": True,
                "type": ftype[:40],
                "owner": owner,
            })

    return {
        "functions": list(dict.fromkeys(s["name"] for s in spans))[:160],
        "methodSpans": spans[:160],
        "functionCalls": fn_calls,
        "fields": fields[:80],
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
        if tok.startswith(("pytask:", "pysig:", "fe_storage:", "query:")):
            return [tok]
        if kind_hint == "mq" and (":const:" in tok or ":lit:" in tok):
            sep = ":const:" if ":const:" in tok else ":lit:"
            topic_part, tag_part = tok.split(sep, 1)
            tag_tok = ("const:" if sep == ":const:" else "lit:") + tag_part
            base_topics = _resolve_tok(topic_part, "mq")
            raw_tags = _resolve_tok(tag_tok, "")
            out_mq: list[str] = []
            for bt in base_topics:
                bt_head = bt.split(":", 1)[0]
                for rt in raw_tags:
                    for piece in str(rt).split("||"):
                        tg_c = piece.strip()
                        if tg_c:
                            out_mq.append(canonicalize_mq_topic(f"{bt_head}:{tg_c}"))
            return out_mq or base_topics
        if tok.startswith("lit:"):
            val = tok[4:]
            return [canonicalize_mq_topic(val)] if kind_hint == "mq" else [val]
        if tok.startswith("const:"):
            ck = tok[6:]
            tag_sfx = ""
            if kind_hint == "mq" and ":" in ck:
                ck, tag_sfx = ck.split(":", 1)
            vals = const_table.get(ck)
            if not vals:
                bare = ck.rsplit(".", 1)[-1]
                vals = bare_const_table.get(bare) if len(bare_const_table.get(bare, ())) == 1 else None
            if vals:
                if kind_hint == "mq":
                    # Prefer queue/routingKey (last literal in QueueEnum(exchange, queue, routeKey)) + canonicalize
                    chosen = vals[-1] if len(vals) >= 2 else vals[0]
                    if tag_sfx and ":" not in chosen:
                        chosen = f"{chosen}:{tag_sfx}"
                    return [canonicalize_mq_topic(chosen)]
                normed = [_normalize_cache_key_literal(v) or v for v in vals]
                return [normed[0]]
            return [f"{ck}:{tag_sfx}" if tag_sfx else ck]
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
        # Always copy before mutating so shared per-file cache records are never mutated in-place
        fc = dict(meta.get("functionCalls") or {})
        cur = list(fc.get(meth) or ())
        if virt_id not in cur:
            cur.append(virt_id)
            fc[meth] = cur
            meta["functionCalls"] = fc

    mq_pub_keys: dict[str, set[str]] = collections.defaultdict(set)  # base_topic -> {full_key (tagged OR untagged)}
    mq_wildcard_subs: dict[str, list[tuple[str, str, str, str]]] = collections.defaultdict(list)  # base_topic -> [(nid, file_rel, meth, sub_key)]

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
                if knd == "mq":
                    mq_pub_keys[key.split(":", 1)[0]].add(key)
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
                if knd == "mq" and (key.endswith(":*") or ":" not in key):
                    mq_wildcard_subs[key.split(":", 1)[0]].append((nid, file_rel, es.get("method", ""), key))
        for cr in (ch.get("cachesRead") or ()):
            for key in _resolve_tok(cr["token"], "cache"):
                vid = f"cache:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "cache_key", "channelKey": key})
                ev = f"{file_rel}#{cr['method']}" if cr.get("method") else file_rel
                add_edge(nid, vid, "CACHES_KEY", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, cr.get("method", ""), key)
        for cw in (ch.get("cachesWrite") or ()):
            for key in _resolve_tok(cw["token"], "cache"):
                vid = f"cache:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "cache_key", "channelKey": key})
                ev = f"{file_rel}#{cw['method']}" if cw.get("method") else file_rel
                add_edge(nid, vid, "WRITES_STORAGE", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, cw.get("method", ""), key)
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
        for pc in (ch.get("permsCheck") or ()):
            for key in _resolve_tok(pc["token"], "perm"):
                if ":" not in key:
                    continue
                vid = f"perm:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "permission_code", "channelKey": key})
                ev = f"{file_rel}#{pc['method']}" if pc.get("method") else file_rel
                add_edge(nid, vid, "CHECKS_PERMISSION", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, pc.get("method", ""), key)
        for pg in (ch.get("permsGuard") or ()):
            for key in _resolve_tok(pg["token"], "perm"):
                if ":" not in key:
                    continue
                vid = f"perm:{key}"
                entity_nodes.setdefault(vid, {"file": "", "role": "permission_code", "channelKey": key})
                ev = f"{file_rel}#{pg['method']}" if pg.get("method") else file_rel
                add_edge(nid, vid, "GUARDS_UI_PERMISSION", "EXTRACTED", ev, [key])
                _register_fn_sym(nid, pg.get("method", ""), key)
        for cfg in (ch.get("configsRead") or ()):
            for key in _resolve_tok(cfg["token"], "config"):
                pending_configs[key].append((nid, file_rel, cfg.get("method", "")))

    pending_configs: dict[str, list[tuple[str, str, str]]] = collections.defaultdict(list)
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

    for cfg_key, usages in sorted(pending_configs.items()):
        distinct_nids = {u[0] for u in usages}
        if 2 <= len(distinct_nids) <= 12:
            vid = f"config:{cfg_key}"
            entity_nodes.setdefault(vid, {"file": "", "role": "config_key", "channelKey": cfg_key})
            for nid, file_rel, meth in usages:
                ev = f"{file_rel}#{meth}" if meth else file_rel
                add_edge(nid, vid, "READS_CONFIG", "EXTRACTED", ev, [cfg_key])
                _register_fn_sym(nid, meth, cfg_key)

    # Wire wildcard RocketMQ (`topic:*` / untagged `topic`) subscribers to ALL publishers (tagged AND untagged) on the same topic
    for base_t, pub_ks in mq_pub_keys.items():
        for sub_nid, sub_file, sub_meth, sub_key in mq_wildcard_subs.get(base_t, ()):
            for full_k in sorted(pub_ks):
                if full_k == sub_key:
                    continue
                vid = f"event:mq:{full_k}"
                ev = f"{sub_file}#{sub_meth} (wildcard {base_t}:*)" if sub_meth else f"{sub_file} (wildcard {base_t}:*)"
                add_edge(sub_nid, vid, "HANDLES_EVENT", "EXTRACTED", ev, [full_k])
                _register_fn_sym(sub_nid, sub_meth, full_k)

    # Wire Spring AOP `@Aspect` -> advised target `ADVISES` edges
    # 1. Build repo-wide cross-class `@Pointcut` registry (`fqcn.pc` & unique `stem.pc`) and transitive `superTypes` tree
    global_pointcuts: dict[str, str] = {}
    stem_pc_counts: collections.Counter[str] = collections.Counter()
    raw_stem_pcs: dict[str, str] = {}
    jvm_by_fqcn: dict[str, dict[str, Any]] = {}
    jvm_by_stem: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for it in jvm_items:
        fqcn = it.get("fqcn") or it.get("stem") or ""
        stem_i = it.get("stem") or ""
        if fqcn:
            jvm_by_fqcn[fqcn] = it
        if stem_i:
            jvm_by_stem[stem_i].append(it)
        for pc_nm, pc_expr in (it.get("aopPointcuts") or {}).items():
            if fqcn:
                global_pointcuts[f"{fqcn}.{pc_nm}"] = pc_expr
            if stem_i:
                sk = f"{stem_i}.{pc_nm}"
                stem_pc_counts[sk] += 1
                raw_stem_pcs[sk] = pc_expr
    for sk, expr_s in raw_stem_pcs.items():
        if stem_pc_counts[sk] == 1:
            global_pointcuts.setdefault(sk, expr_s)

    def _expand_cross_class_pointcuts(expr: str) -> str:
        cur = expr
        for _ in range(3):
            changed_x = False

            def _repl_qpc(m: re.Match[str]) -> str:
                nonlocal changed_x
                neg = m.group(1) or ""
                qual = m.group(2)
                pc_m = m.group(3)
                key_full = f"{qual}.{pc_m}"
                target_e = global_pointcuts.get(key_full)
                if target_e is None and "." in qual:
                    target_e = global_pointcuts.get(f"{qual.rsplit('.', 1)[-1]}.{pc_m}")
                if target_e is not None:
                    changed_x = True
                    return "" if neg.strip() else f"({target_e})"
                return m.group(0)

            # Avoid touching inside `execution(...)` / `within(...)` / etc. by only replacing matches outside designators
            out_parts: list[str] = []
            pos = 0
            n = len(cur)
            while pos < n:
                dm = _JVM_AOP_DESIGNATOR_OPEN_RE.search(cur, pos)
                if not dm:
                    out_parts.append(_JVM_AOP_QUAL_PC_REF_RE.sub(_repl_qpc, cur[pos:]))
                    break
                out_parts.append(_JVM_AOP_QUAL_PC_REF_RE.sub(_repl_qpc, cur[pos : dm.start()]))
                bal = _read_balanced_paren_body(cur, dm.end() - 1)
                if bal:
                    out_parts.append(cur[dm.start() : bal[1]])
                    pos = bal[1]
                else:
                    out_parts.append(cur[dm.start() : dm.end()])
                    pos = dm.end()
            nxt = "".join(out_parts)
            if not changed_x or nxt == cur:
                break
            cur = nxt
        return cur

    # Pre-expand cross-class references inside `global_pointcuts` themselves
    for k_gp in list(global_pointcuts):
        global_pointcuts[k_gp] = _expand_cross_class_pointcuts(global_pointcuts[k_gp])

    # Build transitive ancestor `(fqcn, stem)` set for every JVM target (supports `IService+.*(..)` and `within(Base+)`)
    ann_usages: dict[str, list[tuple[str, str, str, bool | None]]] = collections.defaultdict(list)
    jvm_targets: list[dict[str, Any]] = []
    for it in jvm_items:
        nid = it.get("nodeId")
        if not nid or nid not in entity_nodes:
            continue
        fqcn = it.get("fqcn") or it.get("stem") or ""
        stem_i = it.get("stem") or ""
        ancestors: set[tuple[str, str]] = set()
        exp_imps = it.get("explicitImports") or {}
        pkg_i = it.get("pkg") or ""
        queue_sup: list[tuple[str, dict[str, str], str]] = [
            (str(s), exp_imps, pkg_i) for s in (it.get("superTypes") or ())
        ]
        seen_sup: set[str] = set()
        while queue_sup and len(seen_sup) < 32:
            sup_raw_s, cur_imps, cur_pkg = queue_sup.pop(0)
            sup_raw = sup_raw_s.strip()
            if not sup_raw:
                continue
            sup_simple = sup_raw.rsplit(".", 1)[-1]
            sup_fqcn = sup_raw if "." in sup_raw else (cur_imps.get(sup_simple) or (f"{cur_pkg}.{sup_simple}" if cur_pkg else sup_simple))
            if sup_fqcn in seen_sup:
                continue
            seen_sup.add(sup_fqcn)
            ancestors.add((sup_fqcn, sup_simple))
            sup_it = jvm_by_fqcn.get(sup_fqcn)
            if sup_it is None:
                cands_s = jvm_by_stem.get(sup_simple) or []
                if len(cands_s) == 1:
                    sup_it = cands_s[0]
            if sup_it is not None:
                sfq = sup_it.get("fqcn") or sup_fqcn
                sst = sup_it.get("stem") or sup_simple
                ancestors.add((sfq, sst))
                next_imps = sup_it.get("explicitImports") or {}
                next_pkg = sup_it.get("pkg") or ""
                for nxt_s in (sup_it.get("superTypes") or ()):
                    queue_sup.append((str(nxt_s), next_imps, next_pkg))
        explicit_bn = it.get("springBeanName") or ""
        default_bean = (stem_i[0].lower() + stem_i[1:]) if stem_i else ""
        bean_names = {explicit_bn} if explicit_bn else {b for b in (default_bean, stem_i) if b}
        jvm_targets.append({
            "nid": nid,
            "file": it["file"],
            "fqcn": fqcn,
            "stem": stem_i,
            "kind": it.get("kind", "class"),
            "role": (entity_nodes.get(nid) or {}).get("role") or it.get("role", ""),
            "functions": list(it.get("functions") or ()),
            "ancestors": ancestors,
            "beanNames": bean_names,
        })
        for au in (it.get("aopAnnotationsUsed") or ()):
            ann_usages[au["name"]].append((nid, it["file"], au.get("method", ""), au.get("isClassLevel")))

    def _aop_single_type_matches(pat_cls: str, fqcn: str, stem: str) -> bool:
        if not pat_cls or not fqcn:
            return False
        ends_dotdot = pat_cls.endswith("..")
        pat_core = pat_cls[:-2] if ends_dotdot else pat_cls.strip(".")
        if not pat_core:
            return False
        rx_parts: list[str] = []
        i_p = 0
        while i_p < len(pat_core):
            if pat_core[i_p : i_p + 2] == "..":
                rx_parts.append(r"(?:\.[^.]+)*\.")
                i_p += 2
            elif pat_core[i_p] == "*":
                rx_parts.append(r"[^.]*")
                i_p += 1
            elif pat_core[i_p] == ".":
                rx_parts.append(r"\.")
                i_p += 1
            else:
                rx_parts.append(re.escape(pat_core[i_p]))
                i_p += 1
        rx_s = "^" + "".join(rx_parts)
        if ends_dotdot:
            rx_s += r"\..+$"
        else:
            rx_s += r"(?:\.[^.]+)?$"
        try:
            if re.match(rx_s, fqcn):
                return True
            if "." not in pat_core and not ends_dotdot and re.match("^" + re.escape(pat_core).replace(r"\*", ".*") + "$", stem):
                return True
        except re.error:
            return False
        return False

    def _aop_pattern_matches_target(
        pat: str,
        fqcn: str,
        stem: str,
        match_kind: str = "execution",
        ancestors: set[tuple[str, str]] | None = None,
    ) -> tuple[bool, str]:
        if not pat or not fqcn:
            return False, "*"
        pat_cls = pat
        method_glob = "*"
        # Strip trailing method glob FIRST (so `IService+.*` preserves `+` before subtype detection!)
        if match_kind == "execution":
            if pat_cls.endswith("..*"):
                method_glob = "*"
                pat_cls = pat_cls[:-1]  # keep trailing `..`
            elif "." in pat_cls:
                left_p, right_p = pat_cls.rsplit(".", 1)
                if left_p.endswith("."):
                    pat_cls = left_p
                    method_glob = right_p or "*"
                elif right_p and (
                    right_p == "*"
                    or right_p[0].islower()
                    or ("*" in right_p and (not right_p.lstrip("*")[0:1].isupper() or left_p.endswith("+") or left_p.rsplit(".", 1)[-1].lstrip("*")[0:1].isupper()))
                ):
                    pat_cls = left_p
                    method_glob = right_p
        is_subtype = pat_cls.endswith("+")
        pat_cls = pat_cls.rstrip("+")
        if _aop_single_type_matches(pat_cls, fqcn, stem):
            return True, method_glob
        if is_subtype and ancestors:
            for anc_fqcn, anc_stem in ancestors:
                if _aop_single_type_matches(pat_cls, anc_fqcn, anc_stem):
                    return True, method_glob
        return False, method_glob

    def _emit_advises(
        aspect_nid: str,
        tnid: str,
        conf: str,
        ev: str,
        syms: list[str],
        pointcut_lbl: str,
        methods: list[str],
        class_wide: bool,
    ) -> None:
        ap_entry = {
            "pointcut": pointcut_lbl,
            "methods": sorted(set(m for m in methods if m)),
            "classWide": bool(class_wide),
            "confidence": conf,
            "evidence": ev,
        }
        try:
            add_edge(aspect_nid, tnid, "ADVISES", conf, ev, syms, extra={"advisedPoints": [ap_entry]})
        except TypeError:
            add_edge(aspect_nid, tnid, "ADVISES", conf, ev, syms)

    for it in jvm_items:
        aspect_nid = it.get("nodeId")
        if not aspect_nid or aspect_nid not in entity_nodes:
            continue
        advices: list[dict[str, str]] = list(it.get("aopAdvices") or ())
        # Expand cross-class `@Pointcut` references (`CommonPointcuts.sharedOps()`) into concrete advices
        seen_adv_keys = {tuple(sorted(a.items())) for a in advices}
        for radv in (it.get("aopRawAdvices") or ()):
            expanded_expr = _expand_cross_class_pointcuts(str(radv.get("rawExpr") or ""))
            for parsed_adv in _parse_aop_pointcut_expr(
                expanded_expr,
                str(radv.get("adviceKind") or "Around"),
                str(radv.get("method") or ""),
                radv.get("paramTypes") or {},
            ):
                ak = tuple(sorted(parsed_adv.items()))
                if ak not in seen_adv_keys:
                    seen_adv_keys.add(ak)
                    advices.append(parsed_adv)
                    # Register newly discovered annotation pointcuts on the aspect node so check-diff Rule 10b catches removal!
                    if parsed_adv.get("matchKind") in ("annotation", "within_annotation") and parsed_adv.get("target"):
                        cur_anns = list(entity_nodes[aspect_nid].get("aopAnnotations") or ())
                        if parsed_adv["target"] not in cur_anns:
                            cur_anns.append(parsed_adv["target"])
                            entity_nodes[aspect_nid]["aopAnnotations"] = sorted(cur_anns)
        if not advices:
            continue
        for adv in advices:
            mk = adv.get("matchKind", "")
            tgt = adv.get("target", "")
            adv_meth = adv.get("method", "")
            adv_kind = adv.get("adviceKind", "Around")
            if mk in ("annotation", "within_annotation") and tgt:
                hits = ann_usages.get(tgt, ())
                ev_sym = f"@{tgt}"
                for tnid, _tfile, tmeth, is_cls_lvl in hits:
                    if tnid == aspect_nid:
                        continue
                    if mk == "within_annotation":
                        if is_cls_lvl is False or tmeth:
                            continue
                        ev = f"@{adv_kind}(@within:{ev_sym}) in {it['file']}#{adv_meth}" if adv_meth else f"@{adv_kind}(@within:{ev_sym}) in {it['file']}"
                        _emit_advises(aspect_nid, tnid, "EXTRACTED", ev, [ev_sym, "*"], ev_sym, [], True)
                        _register_fn_sym(aspect_nid, adv_meth, ev_sym)
                    else:
                        # `@annotation(X)` advises the annotated method; ignore field-level annotations (`is_cls_lvl is False and not tmeth`)
                        if not tmeth and is_cls_lvl is False:
                            continue
                        ev = f"@{adv_kind}({ev_sym}) in {it['file']}#{adv_meth}" if adv_meth else f"@{adv_kind}({ev_sym}) in {it['file']}"
                        if tmeth:
                            _emit_advises(aspect_nid, tnid, "EXTRACTED", ev, [ev_sym, tmeth], ev_sym, [tmeth], False)
                            _register_fn_sym(tnid, tmeth, ev_sym)
                        else:
                            _emit_advises(aspect_nid, tnid, "EXTRACTED", ev, [ev_sym, "*"], ev_sym, [], True)
                        _register_fn_sym(aspect_nid, adv_meth, ev_sym)
            elif mk in ("execution", "within") and tgt:
                matched_exec: list[tuple[dict[str, Any], list[str], bool]] = []
                for tobj in jvm_targets:
                    tnid = tobj["nid"]
                    if tnid == aspect_nid or tobj["role"] == "aspect":
                        continue
                    ok_m, mglob = _aop_pattern_matches_target(
                        tgt, tobj["fqcn"], tobj["stem"], match_kind=mk, ancestors=tobj["ancestors"]
                    )
                    if not ok_m:
                        continue
                    if mk == "execution" and mglob and mglob != "*" and tobj["functions"]:
                        mrx = "^" + re.escape(mglob).replace(r"\*", ".*") + "$"
                        mfns = [fn for fn in tobj["functions"] if re.match(mrx, fn)]
                        if not mfns:
                            continue
                        matched_exec.append((tobj, mfns, False))
                    else:
                        matched_exec.append((tobj, [], True))
                if 1 <= len(matched_exec) <= 80:
                    pt_lbl = f"{mk}:{tgt}"
                    for tobj, mfns, is_cw in matched_exec:
                        tnid = tobj["nid"]
                        ev = f"@{adv_kind}({pt_lbl}) in {it['file']}#{adv_meth}" if adv_meth else f"@{adv_kind}({pt_lbl}) in {it['file']}"
                        syms = [pt_lbl, *mfns] if (mfns and not is_cw) else [pt_lbl, "*"]
                        _emit_advises(aspect_nid, tnid, "INFERRED", ev, syms, pt_lbl, mfns, is_cw)
                        _register_fn_sym(aspect_nid, adv_meth, pt_lbl)
            elif mk == "bean" and tgt:
                bean_rx = "^" + re.escape(tgt).replace(r"\*", ".*") + "$"
                matched_beans: list[dict[str, Any]] = []
                for tobj in jvm_targets:
                    tnid = tobj["nid"]
                    if tnid == aspect_nid or tobj["role"] in ("aspect", "entity", "dto", "vo", "enum", "mapper") or tobj["kind"] == "interface":
                        continue
                    if any(re.match(bean_rx, bn) for bn in tobj["beanNames"]):
                        matched_beans.append(tobj)
                if 1 <= len(matched_beans) <= 80:
                    pt_lbl = f"bean:{tgt}"
                    for tobj in matched_beans:
                        tnid = tobj["nid"]
                        ev = f"@{adv_kind}({pt_lbl}) in {it['file']}#{adv_meth}" if adv_meth else f"@{adv_kind}({pt_lbl}) in {it['file']}"
                        _emit_advises(aspect_nid, tnid, "INFERRED", ev, [pt_lbl, "*"], pt_lbl, [], True)
                        _register_fn_sym(aspect_nid, adv_meth, pt_lbl)
