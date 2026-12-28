"""TypeScript/JavaScript/Vue/React & Go contract analyzers."""
from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import Any

from .channels import (
    extract_go_methods_and_fields,
    extract_ts_methods_and_channels,
)
from .ts_ast import (
    enrich_go_with_ast,
    enrich_ts_with_ast,
)
from .contracts_common import (
    _DTO_WRAPPER_TYPES,
    _extract_balanced_delim,
    camel_to_snake,
    snake_to_camel,
    strip_comments_preserve_strings,
    unwrap_dto_type_names,
)

_TS_IMPORT_FROM_RE = re.compile(
    r"""^[ \t]*(import|export)\s+(?:type\s+)?(\*\s+as\s+[A-Za-z_$][\w$]*|\*|[A-Za-z_$][\w$]*(?:\s*,\s*(?:\*\s+as\s+[A-Za-z_$][\w$]*|\{[^}]*\}))?|\{[^}]*\})\s+from\s+['"]([^'"]+)['"]""",
    re.M,
)


_TS_SIDE_EFFECT_IMPORT_RE = re.compile(r"""\bimport\s+['"]([^'"]+)['"]""")


_TS_DYN_IMPORT_RE = re.compile(r"""\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)""")


_TS_ENTITY_RE = re.compile(r"""@Entity\s*\(\s*['"]([A-Za-z0-9_]+)['"]""")


_TS_DRIZZLE_TABLE_RE = re.compile(
    r"""(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:pgTable|mysqlTable|sqliteTable)\s*\(\s*['"]([A-Za-z0-9_]+)['"]\s*,\s*\{([^}]{1,4000})\}""",
    re.S,
)


_TS_DRIZZLE_COL_RE = re.compile(
    r"""^\s*([a-zA-Z_]\w*)\s*:\s*[A-Za-z_]\w*\s*\(\s*(?:['"]([A-Za-z0-9_]+)['"])?""",
    re.M,
)


_TS_DRIZZLE_WRITE_RE = re.compile(r"""\.\s*(?:insert|update|delete)\s*\(\s*([A-Za-z_]\w*)\s*\)""")


_TS_DRIZZLE_READ_RE = re.compile(r"""\.\s*from\s*\(\s*([A-Za-z_]\w*)\s*\)""")


_TS_PRISMA_WRITE_RE = re.compile(r"\bprisma\.([a-zA-Z_]\w*)\.(?:create|createMany|update|updateMany|upsert|delete|deleteMany)\s*\(")


_TS_PRISMA_READ_RE = re.compile(
    r"\bprisma\.([a-zA-Z_]\w*)\.(?:findUnique|findUniqueOrThrow|findFirst|findFirstOrThrow|findMany|count|aggregate|groupBy)\s*\("
)


_TS_REPO_WRITE_RE = re.compile(r"\b(\w*(?:Repo|Repository))\.(?:save|insert|update|upsert|delete|softDelete|remove)\s*\(")


_TS_TYPE_BLOCK_RE = re.compile(
    r"\b(?:export\s+)?(?:interface|type|class)\s+([A-Z]\w*(?:Dto|DTO|VO|Req|Resp|Request|Response|Form|Row|Item|Entity|Model|State|Props|Payload|Input|Output|Params|Query))\b[^{=]*(?:=\s*)?\{([^}]{1,4000})\}"
)


_TS_ANY_INTERFACE_RE = re.compile(
    r"\b(?:export\s+)?(interface|type)\s+([A-Z]\w*)(?:\s*<[^>{=]*>)?(?:\s+extends\s+([^{=]+?))?\s*(?:=\s*)?\{([^}]{1,4000})\}"
)


_TS_TYPE_ALIAS_HEAD_RE = re.compile(
    r"\b(?:export\s+)?type\s+([A-Z]\w*)(?:\s*<[^=\n]*>)?\s*="
)


_TS_UTILITY_CALL_RE = re.compile(r"^(Omit|Pick|Partial|Required|Readonly)\s*<([\s\S]+)>$")


_TS_EXPORT_CONST_URL_RE = re.compile(
    r"""^\s*export\s+const\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*['"`](/[A-Za-z0-9_./:-]+)['"`]\s*(?:as\s+const\b)?\s*(?:;|$)""",
    re.M,
)


_TS_EXPORT_CONST_EXPR_RE = re.compile(
    r"""^\s*(export\s+)?const\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*([^\n;]+)""",
    re.M,
)


_TS_EXPORT_ENUM_OR_OBJ_BLOCK_RE = re.compile(
    r"""\b(export\s+)?(?:const\s+enum|enum|const)\s+([A-Za-z_$][\w$]*)\s*(?:=\s*)?\{([^}]{1,3500})\}""",
    re.S,
)


_TS_ENUM_TPL_ENTRY_RE = re.compile(r"""\b([A-Za-z_$][\w$]*)\s*[:=]\s*(`[^`]{1,200}`|[A-Za-z_$][\w$.]*\s*\+\s*[^\n,}]+)""")


_TS_DESTR_VAR_RE = re.compile(
    r"""\b(?:const|let|var)\s*\{((?:[^{}]|\{[^{}]{0,220}\}){1,450})\}\s*=\s*(?:await\s+)?([A-Za-z_$][\w$.]*(?:\s*\([^()\n]{0,120}\))?)"""
)


_TS_DESTR_SKIP_RHS = {
    "vue", "pinia", "router", "useRouter", "useRoute", "useI18n", "useSlots", "useAttrs",
    "defineProps", "defineEmits", "defineModel", "defineExpose", "props", "emit", "slots",
    "attrs", "process", "window", "document", "import", "Object", "Array", "Math", "JSON",
    "console", "React", "useMemo", "useCallback", "useRef", "useContext",
}


_TS_DESTR_NOISE_KEYS = {
    "ref", "reactive", "computed", "watch", "watchEffect", "onMounted", "onUnmounted",
    "nextTick", "toRef", "toRefs", "unref", "shallowRef", "useState", "useEffect",
    "t", "d", "n", "te", "tm", "push", "replace", "back", "go", "params", "query",
    "meta", "path", "fullPath", "matched", "headers", "statusText", "config", "request",
}


_TS_ZOD_OBJECT_RE = re.compile(
    r"\b(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*z\.object\s*\(\s*\{([^}]{1,4000})\}",
    re.S,
)


_TS_PROP_RE = re.compile(r"^\s*(?:readonly\s+|public\s+)?([a-zA-Z_]\w*)\s*(\?)?\s*:\s*([^\n;,}]*)", re.M)


_TS_CONST_URL_RE = re.compile(
    r"""^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*['"`](/[A-Za-z0-9_./:-]+)['"`]\s*(?:as\s+const\b)?\s*(?:;|$)""",
    re.M,
)


_TS_CONST_EXPR_RE = re.compile(r"""^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*([^\n;]+)""", re.M)


_TS_ENUM_OR_OBJ_BLOCK_RE = re.compile(r"""\b(?:export\s+)?(?:const\s+enum|enum|const)\s+([A-Za-z_$][\w$]*)\s*(?:=\s*)?\{([^}]{1,3500})\}""", re.S)


_TS_ENUM_ENTRY_RE = re.compile(r"""\b([A-Za-z_$][\w$]*)\s*[:=]\s*['"`](/[A-Za-z0-9_${}./:-]+)['"`]""")


_TS_HTTP_CALL_HEAD_RE = re.compile(
    r"""(?:\b(request|service|http|httpClient|apiClient|requestClient|defHttp|otherHttp|axios|api|client|alova|ajax|useFetch|fetch|uni|wx|my|tt|Taro)|(\$http|\$fetch|\$request))"""
    r"""(?:\s*\.\s*(get|post|put|delete|patch|download|upload|uploadFile|downloadFile|request|postOriginal|getOriginal))?\s*(?=<|\()"""
)


_TS_CUSTOM_API_FACTORY_RE = re.compile(
    r"""\b(?:create|define|make|build)[A-Z][A-Za-z0-9_]*(?:Api|API|Client|Endpoints|Routes|Crud|Service)\s*(?:<[^>]*>)?\s*\("""
)


_TS_EXPORT_FN_DECL_RE = re.compile(
    r"""^\s*export\s+(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)\s*(?::\s*([^{\n]+))?"""
    r"""|^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*(?::\s*([^=\n]+))?\s*=\s*(?:async\s*)?(?:<[^>]*>\s*)?\(([^)]*)\)\s*(?::\s*([^=\n]+))?\s*=>""",
    re.M,
)


_UI_PROP_ATTR_RE = re.compile(r"""\b(?:prop|dataIndex|field)\s*[:=]\s*['"]([a-zA-Z_][A-Za-z0-9_]*)['"]""")


_UI_RECEIVER_MEMBER_RE = re.compile(
    r"""\b(?:scope\.row|row|record|item|order|detail|form|formData|queryParams|searchForm|model|entity|vo|dto|info|user|member|product|goods|data|res|result|[a-zA-Z_$]\w*(?:Info|Form|Data|Detail|Order|Row|Item|Params|VO|Dto))"""
    r"""\s*(?:\?\.)?(?:\.\s*value\s*\??)?\.\s*([a-zA-Z_][A-Za-z0-9_]*)\b(?!\s*\()"""
)


_UI_VMODEL_MEMBER_RE = re.compile(r"""\bv-model(?::[a-zA-Z-]+)?\s*=\s*["'][^"']*?\.\s*([a-zA-Z_][A-Za-z0-9_]*)\s*["']""")


_UI_MUSTACHE_MEMBER_RE = re.compile(r"""\{\{[^{}]{0,160}?\b[a-zA-Z_$][\w$]*\s*\??\.\s*([a-zA-Z_][A-Za-z0-9_]*)\b(?!\s*\()[^{}]{0,160}?\}\}""")


_UI_FIELD_IGNORE = {
    "value", "length", "push", "pop", "shift", "unshift", "map", "filter", "forEach", "find",
    "findIndex", "some", "every", "reduce", "slice", "splice", "join", "split", "replace",
    "trim", "includes", "indexOf", "keys", "values", "entries", "assign", "stringify", "parse",
    "toString", "toFixed", "toLowerCase", "toUpperCase", "then", "catch", "finally", "log",
    "warn", "error", "emit", "props", "refs", "router", "route", "store", "state", "loading",
    "visible", "dialogVisible", "open", "close", "style", "class", "key", "ref", "target",
    "currentTarget", "data", "list", "rows", "records", "total", "code", "msg", "message",
    "pageNo", "pageSize", "pageNum", "current", "size",
}


_TS_PINIA_STORE_RE = re.compile(
    r"""(?:export\s+const\s+(use[A-Za-z0-9_]+)\s*=\s*)?defineStore\s*\(\s*(?:\{\s*id\s*:\s*)?['"]([A-Za-z0-9_-]+)['"]"""
)


_TS_ZUSTAND_STORE_RE = re.compile(
    r"""export\s+const\s+(use([A-Za-z0-9_]+?)Store)\s*=\s*create\b"""
)


_TS_REDUX_SLICE_RE = re.compile(
    r"""createSlice\s*\(\s*\{[\s\S]{0,400}?\bname\s*:\s*['"]([A-Za-z0-9_-]+)['"]"""
)


_TS_USE_STORE_CALL_RE = re.compile(r"""(?:(?:const|let)\s+([a-zA-Z_]\w*)\s*=\s*)?\b(use[A-Z][A-Za-z0-9_]*Store)\s*\(""")


_TS_STORE_MUTATION_RE = re.compile(
    r"""\.\$patch\s*\(|\.\$reset\s*\(|\.setState\s*\(|\bdispatch\s*\("""
)


_TS_SHARED_COMPOSABLE_DEF_RE = re.compile(
    r"""export\s+const\s+(use([A-Z][A-Za-z0-9_]*))\s*=\s*(?:createGlobalState|createSharedComposable)\s*\("""
)


_TS_ATOMIC_STORE_DEF_RE = re.compile(
    r"""export\s+const\s+([a-zA-Z_$][\w$]*(?:Atom|State))\s*=\s*(?:atom|atomWithStorage|persistentAtom|map|proxy)\s*[<(]"""
)


_TS_EXPORTED_COMPOSABLE_FN_RE = re.compile(
    r"""export\s+(?:async\s+)?function\s+(use([A-Z][A-Za-z0-9_]*))\s*\(|export\s+const\s+(use([A-Z][A-Za-z0-9_]*))\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"""
)


_TS_MODULE_REACTIVE_STATE_RE = re.compile(
    r"""\b(?:const|let)\s+[A-Za-z_$][\w$]*\s*=\s*(?:ref|reactive|shallowRef|shallowReactive|useStorage|useLocalStorage|useSessionStorage|BehaviorSubject|ReplaySubject)\s*[<(]"""
)


_TS_USE_COMPOSABLE_CALL_RE = re.compile(
    r"""(?:(?:const|let)\s+(\{[^}]{1,200}\}|[a-zA-Z_$][\w$]*)\s*=\s*)?\b(use[A-Z][A-Za-z0-9_]*)\s*\("""
)


_TS_JOTAI_ATOM_CALL_RE = re.compile(
    r"""(?:(?:const|let)\s+(\[[^\]]{1,120}\]|[a-zA-Z_$][\w$]*)\s*=\s*)?\b(useAtom|useSetAtom|useAtomValue|useStore)\s*\(\s*([A-Za-z_$][\w$]*)\s*\)"""
)


def _skip_balanced_angles(s: str, pos: int) -> tuple[str, int]:
    """If s[pos] == '<', read balanced <...> generic type args and return (inner, next_pos)."""
    n = len(s)
    if pos >= n or s[pos] != "<":
        return "", pos
    depth = 0
    i = pos
    while i < n:
        ch = s[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
            if depth == 0:
                return s[pos + 1 : i], i + 1
        elif ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n and s[i] != q:
                if s[i] == "\\":
                    i += 1
                i += 1
        elif ch in (";", "\n") and depth > 4:
            return "", pos
        i += 1
    return "", pos


def _read_balanced_parens(s: str, pos: int, max_len: int = 2000) -> tuple[str, int]:
    """If s[pos] == '(', read balanced (...) call args and return (inner, next_pos)."""
    n = min(len(s), pos + max_len)
    if pos >= n or s[pos] != "(":
        return "", pos
    depth = 0
    i = pos
    while i < n:
        ch = s[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return s[pos + 1 : i], i + 1
        elif ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n and s[i] != q:
                if s[i] == "\\":
                    i += 1
                i += 1
        i += 1
    return "", pos


def _extract_ts_obj_prop_expr(obj_str: str, prop_name: str) -> str:
    """Extract a top-level property expression from a TS/JS object literal, preserving `${...}` template literals and nested braces."""
    if not obj_str.startswith("{"):
        return ""
    n = len(obj_str)
    plen = len(prop_name)
    stack: list[str] = []
    at_key = True
    i = 1
    while i < n:
        ch = obj_str[i]
        top = stack[-1] if stack else ""
        if top in ("'", '"'):
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == top:
                stack.pop()
            i += 1
            continue
        if top == "`":
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$" and i + 1 < n and obj_str[i + 1] == "{":
                stack.append("${")
                i += 2
                continue
            if ch == "`":
                stack.pop()
            i += 1
            continue

        if ch in ("'", '"', "`"):
            stack.append(ch)
            i += 1
            continue
        if ch in "([{":
            stack.append(ch)
            i += 1
            continue
        if ch in ")]}":
            if not stack:
                break
            if (ch == "}" and top in ("{", "${")) or (ch == ")" and top == "(") or (ch == "]" and top == "["):
                stack.pop()
            i += 1
            continue

        if not stack:
            if ch == ":":
                at_key = False
                i += 1
                continue
            if ch in (",", ";"):
                at_key = True
                i += 1
                continue
            if at_key and obj_str.startswith(prop_name, i):
                prev_ch = obj_str[i - 1]
                if not (prev_ch.isalnum() or prev_ch in ("_", "$", ".")):
                    j = i + plen
                    while j < n and obj_str[j].isspace():
                        j += 1
                    if j < n and obj_str[j] == ":" and (j + 1 >= n or obj_str[j + 1] != ":"):
                        j += 1
                        while j < n and obj_str[j].isspace():
                            j += 1
                        vstart = j
                        vstack: list[str] = []
                        while j < n:
                            vc = obj_str[j]
                            vtop = vstack[-1] if vstack else ""
                            if vtop in ("'", '"'):
                                if vc == "\\" and j + 1 < n:
                                    j += 2
                                    continue
                                if vc == vtop:
                                    vstack.pop()
                                j += 1
                                continue
                            if vtop == "`":
                                if vc == "\\" and j + 1 < n:
                                    j += 2
                                    continue
                                if vc == "$" and j + 1 < n and obj_str[j + 1] == "{":
                                    vstack.append("${")
                                    j += 2
                                    continue
                                if vc == "`":
                                    vstack.pop()
                                j += 1
                                continue
                            if vc in ("'", '"', "`"):
                                vstack.append(vc)
                                j += 1
                                continue
                            if vc in "([{":
                                vstack.append(vc)
                                j += 1
                                continue
                            if vc in ")]}":
                                if not vstack:
                                    break
                                if (vc == "}" and vtop in ("{", "${")) or (vc == ")" and vtop == "(") or (vc == "]" and vtop == "["):
                                    vstack.pop()
                                j += 1
                                continue
                            if not vstack and vc in (",", ";"):
                                break
                            j += 1
                        return obj_str[vstart:j].strip()
                    if prop_name in ("url", "method") and (j >= n or obj_str[j] in (",", "}", ";")):
                        return prop_name
        i += 1
    return ""


def _resolve_fe_url_expr(expr: str, url_consts: dict[str, str]) -> str:
    """Fold TS/JS URL expressions: string literals, template `${BASE}/x`, `'a/' + id`, and `Api.Page` enum constants."""
    raw = re.sub(r"\s+as\s+const\b.*$", "", expr.strip()).strip()
    if not raw:
        return ""
    if raw in url_consts:
        return url_consts[raw].split("?", 1)[0]

    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_q = ""
    tpl_brace = 0
    i = 0
    while i < len(raw):
        ch = raw[i]
        if in_q == "`":
            buf.append(ch)
            if ch == "\\" and i + 1 < len(raw):
                i += 1
                buf.append(raw[i])
            elif ch == "$" and i + 1 < len(raw) and raw[i + 1] == "{":
                tpl_brace += 1
                i += 1
                buf.append(raw[i])
            elif ch == "{" and tpl_brace > 0:
                tpl_brace += 1
            elif ch == "}" and tpl_brace > 0:
                tpl_brace -= 1
            elif ch == "`" and tpl_brace == 0:
                in_q = ""
        elif in_q:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(raw):
                i += 1
                buf.append(raw[i])
            elif ch == in_q:
                in_q = ""
        else:
            if ch in ("'", '"', "`"):
                in_q = ch
                buf.append(ch)
            elif ch in "([{":
                depth += 1
                buf.append(ch)
            elif ch in ")]}":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "+" and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip())

    resolved_segs: list[str] = []
    has_literal_slash = False
    for p in parts:
        if not p:
            continue
        if p in url_consts:
            val = url_consts[p]
            has_literal_slash = True
            resolved_segs.append(val)
        elif len(p) >= 2 and p[0] in ("'", '"') and p[-1] == p[0]:
            lit = p[1:-1]
            if "/" in lit:
                has_literal_slash = True
            resolved_segs.append(lit)
        elif len(p) >= 2 and p[0] == "`" and p[-1] == "`":
            tpl = p[1:-1]

            def _sub_tpl(m: re.Match[str]) -> str:
                key = m.group(1).strip()
                if key in url_consts:
                    return url_consts[key]
                return "{param}"

            folded = re.sub(r"\$\{([^}]+)\}", _sub_tpl, tpl)
            if "/" in folded:
                has_literal_slash = True
            resolved_segs.append(folded)
        else:
            resolved_segs.append("{param}")

    if not has_literal_slash:
        return ""
    joined = "".join(resolved_segs).split("?", 1)[0].strip()
    joined = re.sub(r"//+", "/", joined)
    if joined.startswith("{param}/"):
        joined = joined[len("{param}"):]
    if not joined.startswith("/") or len(joined) <= 2:
        return ""
    if any(ch in joined for ch in (" ", "\t", "\n", "\r", ";", "(", ")", "<", ">", "=")):
        return ""
    if joined.lower().endswith((".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".css", ".scss", ".ico", ".woff", ".woff2")):
        return ""
    return joined


_CONST_LIKE_REF_RE = re.compile(r"^(?:[A-Z][A-Z0-9_]{1,}|[A-Za-z_$][\w$]*\.[A-Z][A-Za-z0-9_]*)$")


def _expr_has_unresolved_const_ref(expr: str, url_consts: dict[str, str], imported_names: set[str] | None = None) -> bool:
    """Return True when a URL expression references an uppercase/dotted/imported constant not yet in `url_consts`."""
    imp = imported_names or set()
    for m_t in re.finditer(r"\$\{\s*([A-Za-z_$][\w$.]*)\s*\}", expr):
        tok = m_t.group(1).strip()
        head = tok.split(".", 1)[0]
        if tok not in url_consts and (_CONST_LIKE_REF_RE.match(tok) or head in imp):
            return True
    if "+" in expr:
        for seg in _split_top_level_ts(expr, "+"):
            s = seg.strip()
            if s and not s.startswith(("'", '"', "`")) and re.fullmatch(r"[A-Za-z_$][\w$.]*", s):
                head = s.split(".", 1)[0]
                if s not in url_consts and (_CONST_LIKE_REF_RE.match(s) or head in imp):
                    return True
    return False


_PAGINATION_SORT_PARAMS: frozenset[str] = frozenset({
    "page", "pagenum", "pageno", "pagesize", "current", "size", "limit", "offset", "sort", "order",
})


def _parse_ts_scalar_literal(expr: str) -> tuple[bool, int | float | bool | str]:
    """Parse primitive TS/JS literal (int, float, bool, string); skip null/undefined/sentinel -1/dynamic expressions."""
    s = re.sub(r"\s+as\s+[A-Za-z_][\w.<>\[\]| &]*$", "", expr.strip()).strip()
    if not s:
        return False, ""
    if s == "true":
        return True, True
    if s == "false":
        return True, False
    if s in ("null", "undefined", "NaN", "Infinity", "-Infinity"):
        return False, ""
    if len(s) >= 2 and s[0] in ("'", '"') and s[-1] == s[0]:
        inner = s[1:-1]
        # Ensure single literal (no unescaped inner quote of the same kind)
        esc = False
        for ch in inner:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == s[0]:
                return False, ""
        return True, inner
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`" and "${" not in s:
        inner = s[1:-1]
        if "`" not in inner.replace("\\`", ""):
            return True, inner
    if re.fullmatch(r"-?\d+", s):
        val_i = int(s)
        if val_i == -1:
            return False, ""
        return True, val_i
    if re.fullmatch(r"-?\d+\.\d+", s):
        val_f = float(s)
        if val_f == -1.0:
            return False, ""
        return True, val_f
    return False, ""


def _extract_ts_obj_kv_pairs(obj_str: str) -> list[tuple[str, str]]:
    """Extract top-level (key, value_expr) pairs from a JS/TS object literal `{ ... }`."""
    s = obj_str.strip()
    if not (s.startswith("{") and s.endswith("}")):
        return []
    inner = s[1:-1]
    entries = _split_top_level_ts(inner, ",")
    out: list[tuple[str, str]] = []
    for raw_e in entries:
        e = raw_e.strip()
        if not e or e.startswith("...") or e.startswith("["):
            continue
        # Find top-level ':' outside strings/brackets
        colon_idx = -1
        d_b = d_p = d_k = 0
        in_q = ""
        esc = False
        for idx, ch in enumerate(e):
            if in_q:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == in_q:
                    in_q = ""
                continue
            if ch in ("'", '"', "`"):
                in_q = ch
            elif ch == "{":
                d_b += 1
            elif ch == "}":
                d_b = max(0, d_b - 1)
            elif ch == "(":
                d_p += 1
            elif ch == ")":
                d_p = max(0, d_p - 1)
            elif ch == "[":
                d_k += 1
            elif ch == "]":
                d_k = max(0, d_k - 1)
            elif ch == ":" and d_b == 0 and d_p == 0 and d_k == 0:
                colon_idx = idx
                break
        if colon_idx > 0:
            k_raw = e[:colon_idx].strip()
            v_raw = e[colon_idx + 1 :].strip()
            if len(k_raw) >= 2 and k_raw[0] in ("'", '"') and k_raw[-1] == k_raw[0]:
                k_raw = k_raw[1:-1]
            if re.fullmatch(r"[A-Za-z_$][\w$]*", k_raw) and v_raw:
                out.append((k_raw, v_raw))
        elif re.fullmatch(r"[A-Za-z_$][\w$]*", e):
            out.append((e, e))
    return out


def _extract_ts_scalar_and_obj_consts(
    clean_txt: str,
) -> tuple[dict[str, int | float | bool | str], dict[str, int | float | bool | str], dict[str, str], dict[str, str]]:
    """Extract local/exported scalar `const`s, enum/const-obj numeric/string scalars, and simple top-level object literals."""
    loc_scalars: dict[str, int | float | bool | str] = {}
    exp_scalars: dict[str, int | float | bool | str] = {}
    loc_objs: dict[str, str] = {}
    exp_objs: dict[str, str] = {}

    for cm in _TS_EXPORT_CONST_EXPR_RE.finditer(clean_txt):
        is_exp = bool(cm.group(1))
        cname = cm.group(2)
        cexpr = cm.group(3).strip()
        if not cexpr or cexpr.startswith(("{", "(", "[")) or "=>" in cexpr:
            continue
        ok, val = _parse_ts_scalar_literal(cexpr)
        if ok:
            loc_scalars[cname] = val
            if is_exp:
                exp_scalars[cname] = val

    # Enum / const object blocks for scalar members & top-level object literal variables
    for om in re.finditer(
        r"""\b(export\s+)?(?:(const\s+enum|enum)|const)\s+([A-Za-z_$][\w$]*)\s*(?::[^={\n]+)?(?:=\s*)?\{""",
        clean_txt,
    ):
        is_exp = bool(om.group(1))
        is_enum = bool(om.group(2))
        owner = om.group(3)
        body, _ = _extract_balanced_delim(clean_txt, om.end() - 1, "{", "}", support_backtick=True)
        obj_str = "{" + body + "}"
        if not is_enum and len(obj_str) <= 2400:
            kv_check = _extract_ts_obj_kv_pairs(obj_str)
            if kv_check and len(kv_check) <= 24:
                loc_objs[owner] = obj_str
                if is_exp:
                    exp_objs[owner] = obj_str
        sep_rx = re.compile(r"""^\s*([A-Za-z_$][\w$]*)\s*(?::|=)\s*([^\n,}]+)""")
        for raw_entry in _split_top_level_ts(body, ","):
            em = sep_rx.match(raw_entry)
            if not em:
                continue
            ek, ev = em.group(1), em.group(2).strip()
            ok, val = _parse_ts_scalar_literal(ev)
            if ok:
                full_k = f"{owner}.{ek}"
                loc_scalars[full_k] = val
                if is_exp:
                    exp_scalars[full_k] = val

    return loc_scalars, exp_scalars, loc_objs, exp_objs


def _resolve_ts_bound_value(
    v_expr: str,
    scalar_consts: dict[str, int | float | bool | str],
) -> tuple[bool, int | float | bool | str]:
    v_clean = re.sub(r"\s+as\s+[A-Za-z_][\w.<>\[\]| &]*$", "", v_expr.strip()).strip()
    if not v_clean:
        return False, ""
    ok, val = _parse_ts_scalar_literal(v_clean)
    if ok:
        return True, val
    if v_clean in scalar_consts:
        cval = scalar_consts[v_clean]
        if isinstance(cval, (int, float)) and not isinstance(cval, bool) and cval == -1:
            return False, ""
        return True, cval
    return False, ""


def _extract_bound_params_from_obj(
    obj_str: str,
    scalar_consts: dict[str, int | float | bool | str],
    fn_name: str,
    ln_no: int,
    raw_exprs_out: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    bound: list[dict[str, Any]] = []
    seen_f: set[str] = set()
    for k, v_expr in _extract_ts_obj_kv_pairs(obj_str):
        if k.lower() in _PAGINATION_SORT_PARAMS or k in seen_f:
            continue
        ok, val = _resolve_ts_bound_value(v_expr, scalar_consts)
        if ok:
            seen_f.add(k)
            bound.append({"field": k, "op": "eq", "value": val, "line": ln_no, "fnName": fn_name})
            if len(bound) >= 16:
                break
        elif raw_exprs_out is not None and re.fullmatch(r"[A-Za-z_$][\w$.]*", v_expr.strip()):
            v_tok = v_expr.strip()
            if v_tok not in ("null", "undefined", "NaN", "Infinity"):
                raw_exprs_out.append({"field": k, "expr": v_tok, "line": ln_no, "fnName": fn_name})
    return bound


def _collect_http_call_bound_exprs(
    args_str: str,
    scalar_consts: dict[str, int | float | bool | str],
    obj_consts: dict[str, str],
    fn_name: str,
    ln_no: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract resolved `boundParams` (capped at 16) and unresolved scalar/object ref expressions for Pass-2."""
    arg_trim = args_str.lstrip()
    cand_objs: list[str] = []
    raw_obj_refs: list[str] = []

    def _push_obj_expr(expr: str) -> None:
        e = expr.strip()
        if not e:
            return
        if e.startswith("{"):
            cand_objs.append(e)
        elif re.fullmatch(r"[A-Za-z_$][\w$]*", e):
            if e in obj_consts:
                cand_objs.append(obj_consts[e])
            else:
                raw_obj_refs.append(e)

    if arg_trim.startswith("{"):
        p_expr = _extract_ts_obj_prop_expr(arg_trim, "params")
        d_expr = _extract_ts_obj_prop_expr(arg_trim, "data")
        if p_expr:
            _push_obj_expr(p_expr)
        if d_expr:
            _push_obj_expr(d_expr)
    else:
        cargs = [a.strip() for a in _split_top_level_ts(args_str, ",")]
        if len(cargs) >= 2:
            a1 = cargs[1]
            if a1.startswith("{"):
                p_sub = _extract_ts_obj_prop_expr(a1, "params")
                d_sub = _extract_ts_obj_prop_expr(a1, "data")
                has_wrapper_prop = bool(
                    (p_sub and (p_sub.startswith("{") or p_sub in obj_consts))
                    or (d_sub and (d_sub.startswith("{") or d_sub in obj_consts))
                )
                if has_wrapper_prop:
                    if p_sub:
                        _push_obj_expr(p_sub)
                    if d_sub:
                        _push_obj_expr(d_sub)
                else:
                    cand_objs.append(a1)
            elif re.fullmatch(r"[A-Za-z_$][\w$]*", a1):
                _push_obj_expr(a1)
        if len(cargs) >= 3 and cargs[2].startswith("{"):
            p3 = _extract_ts_obj_prop_expr(cargs[2], "params")
            d3 = _extract_ts_obj_prop_expr(cargs[2], "data")
            if p3:
                _push_obj_expr(p3)
            if d3:
                _push_obj_expr(d3)

    bound: list[dict[str, Any]] = []
    raw_exprs: list[dict[str, Any]] = []
    seen_f: set[str] = set()
    for obj_s in cand_objs:
        for bp in _extract_bound_params_from_obj(obj_s, scalar_consts, fn_name, ln_no, raw_exprs_out=raw_exprs):
            if bp["field"] not in seen_f:
                seen_f.add(bp["field"])
                bound.append(bp)
                if len(bound) >= 16:
                    break
        if len(bound) >= 16:
            break
    for ref_n in raw_obj_refs[:4]:
        raw_exprs.append({"field": "*", "objRef": ref_n, "line": ln_no, "fnName": fn_name})
    return bound[:16], raw_exprs[:16]


def extract_ts_http_calls_with_stats(
    clean_txt: str,
    method_spans: list[dict[str, Any]],
    extra_url_consts: dict[str, str] | None = None,
    imported_names: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract frontend HTTP requests with generic DTO unwrapping, 2-level const URL folding, and unresolved/factory telemetry."""
    url_consts: dict[str, str] = dict(extra_url_consts or {})
    exported_url_consts: dict[str, str] = {}
    pending_const_exprs: list[dict[str, Any]] = []
    for cm in _TS_CONST_URL_RE.finditer(clean_txt):
        url_consts[cm.group(1)] = cm.group(2)
    for cm in _TS_EXPORT_CONST_URL_RE.finditer(clean_txt):
        exported_url_consts[cm.group(1)] = cm.group(2)
    for bm in _TS_EXPORT_ENUM_OR_OBJ_BLOCK_RE.finditer(clean_txt):
        is_exp = bool(bm.group(1))
        owner = bm.group(2)
        blk_body = bm.group(3)
        for em in _TS_ENUM_ENTRY_RE.finditer(blk_body):
            k, v = em.group(1), em.group(2)
            url_consts[f"{owner}.{k}"] = v
            url_consts.setdefault(k, v)
            if is_exp:
                exported_url_consts[f"{owner}.{k}"] = v
        # Also capture object/const-map entries whose values are template/concat expressions (`export const Api = { LIST: `${BASE}/list` }`)
        for tm_e in _TS_ENUM_TPL_ENTRY_RE.finditer(blk_body):
            k, expr_v = tm_e.group(1), tm_e.group(2).strip()
            full_k = f"{owner}.{k}"
            if full_k in url_consts:
                continue
            if not _expr_has_unresolved_const_ref(expr_v, url_consts, imported_names):
                folded_v = _resolve_fe_url_expr(expr_v, url_consts)
                if folded_v:
                    url_consts[full_k] = folded_v
                    if is_exp:
                        exported_url_consts[full_k] = folded_v
                    continue
            if len(pending_const_exprs) < 40:
                pending_const_exprs.append({"name": full_k, "expr": expr_v[:220], "exported": is_exp})
    # Two-pass same-file const URL chaining (e.g. `const SUB = `${BASE}/detail`` or `const BASE = '/api' + '/billing'`)
    exported_const_names: set[str] = set()
    if url_consts or "+" in clean_txt or "`" in clean_txt or "export const" in clean_txt or imported_names:
        for _ in range(2):
            added_any = False
            for cm in _TS_EXPORT_CONST_EXPR_RE.finditer(clean_txt):
                is_exp, cname, cexpr = bool(cm.group(1)), cm.group(2), cm.group(3).strip()
                if is_exp:
                    exported_const_names.add(cname)
                if cname in url_consts or not cexpr or cexpr.startswith("{"):
                    if is_exp and cname in url_consts:
                        exported_url_consts.setdefault(cname, url_consts[cname])
                    continue
                if _expr_has_unresolved_const_ref(cexpr, url_consts, imported_names):
                    continue
                if "/" not in cexpr and not any(k in cexpr for k in url_consts):
                    continue
                folded_c = _resolve_fe_url_expr(cexpr, url_consts)
                if folded_c:
                    url_consts[cname] = folded_c
                    if is_exp:
                        exported_url_consts[cname] = folded_c
                    added_any = True
            if not added_any:
                break
        # Collect unresolved const expressions that reference template/concatenation/imported consts (for Pass 2 cross-file folding)
        for cm in _TS_EXPORT_CONST_EXPR_RE.finditer(clean_txt):
            is_exp, cname, cexpr = bool(cm.group(1)), cm.group(2), cm.group(3).strip()
            if cname in url_consts or not cexpr or cexpr.startswith(("{", "(", "[")) or "=>" in cexpr:
                continue
            is_const_alias = bool(
                re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?", cexpr)
                and (is_exp or _CONST_LIKE_REF_RE.match(cexpr) or cexpr.split(".", 1)[0] in (imported_names or set()))
            )
            if ("${" in cexpr or "+" in cexpr or is_const_alias) and len(cexpr) <= 220:
                pending_const_exprs.append({"name": cname, "expr": cexpr, "exported": is_exp})
                if len(pending_const_exprs) >= 40:
                    break

    fn_sigs: dict[str, list[str]] = {}
    fn_ret_sigs: dict[str, list[str]] = {}
    exported_fn_names: set[str] = set()
    for fm in _TS_EXPORT_FN_DECL_RE.finditer(clean_txt):
        fn_nm = fm.group(1) or fm.group(4) or ""
        sig_blob = " ".join(x for x in (fm.group(2), fm.group(3), fm.group(5), fm.group(6), fm.group(7)) if x)
        ret_blob = " ".join(x for x in (fm.group(3), fm.group(7)) if x)
        if fn_nm:
            fn_sigs[fn_nm] = unwrap_dto_type_names(sig_blob)
            if ret_blob:
                fn_ret_sigs[fn_nm] = unwrap_dto_type_names(ret_blob)
            if fm.group(1) or fm.group(0).lstrip().startswith("export"):
                exported_fn_names.add(fn_nm)

    local_scalars, exported_scalars, local_objs, exported_objs = _extract_ts_scalar_and_obj_consts(clean_txt)

    line_starts = [0]
    for idx, ch in enumerate(clean_txt):
        if ch == "\n":
            line_starts.append(idx + 1)

    def _line_at(offset: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if line_starts[mid] <= offset:
                lo = mid + 1
            else:
                hi = mid - 1
        return hi + 1

    calls: list[dict[str, Any]] = []
    pending_calls: list[dict[str, Any]] = []
    unresolved_calls = 0
    for hm in _TS_HTTP_CALL_HEAD_RE.finditer(clean_txt):
        prefix_win = clean_txt[max(0, hm.start() - 32) : hm.start()]
        if re.search(r"\b(?:function|class|new|interface|type)\s+$", prefix_win):
            continue
        if prefix_win.rstrip().endswith(".") and not re.search(r"\b(?:this|window|globalThis|uni(?:\s*\.\s*\$u)?)\s*\.\s*$", prefix_win):
            continue
        method_tok = (hm.group(3) or "").lower()
        pos = hm.end()
        while pos < len(clean_txt) and clean_txt[pos].isspace():
            pos += 1
        gen_str = ""
        if pos < len(clean_txt) and clean_txt[pos] == "<":
            gen_str, pos = _skip_balanced_angles(clean_txt, pos)
            while pos < len(clean_txt) and clean_txt[pos].isspace():
                pos += 1
        if pos >= len(clean_txt) or clean_txt[pos] != "(":
            continue
        args_str, _ = _read_balanced_parens(clean_txt, pos)
        if not args_str.strip():
            continue

        arg_trim = args_str.lstrip()
        if not arg_trim.startswith("{") and re.match(r"^[A-Za-z_$][\w$]*\s*\??\s*:", arg_trim):
            continue
        verb = method_tok.upper() if method_tok in ("get", "post", "put", "delete", "patch") else (
            "POST" if method_tok in ("upload", "uploadfile", "postoriginal") else ("GET" if method_tok in ("download", "downloadfile", "getoriginal") else "")
        )
        if not verb:
            if arg_trim.startswith("{"):
                m_expr = _extract_ts_obj_prop_expr(arg_trim, "method")
                vm = re.search(r"""['"]([A-Za-z]+)['"]""", m_expr) if m_expr else None
            else:
                vm = re.search(r"""\bmethod\s*:\s*['"]([A-Za-z]+)['"]""", args_str)
            verb = vm.group(1).upper() if vm else "ANY"

        url_expr = ""
        if arg_trim.startswith("{"):
            url_expr = _extract_ts_obj_prop_expr(arg_trim, "url")
        else:
            depth = 0
            in_q = ""
            tpl_b = 0
            end_i = len(arg_trim)
            idx_c = 0
            n_arg = len(arg_trim)
            while idx_c < n_arg:
                ch = arg_trim[idx_c]
                if in_q == "`":
                    if ch == "\\" and idx_c + 1 < n_arg:
                        idx_c += 2
                        continue
                    if ch == "$" and idx_c + 1 < n_arg and arg_trim[idx_c + 1] == "{":
                        tpl_b += 1
                        idx_c += 2
                        continue
                    if ch == "{" and tpl_b > 0:
                        tpl_b += 1
                    elif ch == "}" and tpl_b > 0:
                        tpl_b -= 1
                    elif ch == "`" and tpl_b == 0:
                        in_q = ""
                elif in_q:
                    if ch == "\\" and idx_c + 1 < n_arg:
                        idx_c += 2
                        continue
                    if ch == in_q:
                        in_q = ""
                else:
                    if ch in ("'", '"', "`"):
                        in_q = ch
                    elif ch in "([{":
                        depth += 1
                    elif ch in ")]}":
                        depth = max(0, depth - 1)
                    elif ch == "," and depth == 0:
                        end_i = idx_c
                        break
                idx_c += 1
            url_expr = arg_trim[:end_i].strip()

        defer_to_pass2 = bool(url_expr and _expr_has_unresolved_const_ref(url_expr, url_consts, imported_names))
        resolved_url = "" if defer_to_pass2 else _resolve_fe_url_expr(url_expr, url_consts)
        ln_no = _line_at(hm.start())
        enclosing_fn = ""
        for sp in method_spans:
            if sp["startLine"] <= ln_no <= sp["endLine"]:
                enclosing_fn = sp["name"]
                break
        gen_dtos = unwrap_dto_type_names(gen_str)
        # In `request<Resp, Req>(...)` / `axios.post<Resp, Req>(...)`, only the first generic arg is the response DTO
        first_gen_arg = _split_top_level_ts(gen_str[1:-1], ",")[0] if (len(gen_str) >= 2 and gen_str.startswith("<") and gen_str.endswith(">")) else gen_str
        resp_dtos = unwrap_dto_type_names(first_gen_arg)
        if enclosing_fn and enclosing_fn in fn_ret_sigs:
            for rdt in fn_ret_sigs[enclosing_fn]:
                if rdt not in resp_dtos:
                    resp_dtos.append(rdt)
        dtos = list(gen_dtos)
        if enclosing_fn and enclosing_fn in fn_sigs:
            for dt in fn_sigs[enclosing_fn]:
                if dt not in dtos:
                    dtos.append(dt)
        bound_params, raw_bound_exprs = _collect_http_call_bound_exprs(
            args_str, local_scalars, local_objs, enclosing_fn, ln_no
        )
        if not resolved_url:
            if url_expr and not url_expr.startswith(("{", "http://", "https://", "'http", '"http', "`http")):
                unresolved_calls += 1
                pend_rec: dict[str, Any] = {"verb": verb, "urlExpr": url_expr[:240]}
                if enclosing_fn:
                    pend_rec["fnName"] = enclosing_fn
                if dtos:
                    pend_rec["dtoTypes"] = dtos[:6]
                if resp_dtos:
                    pend_rec["responseDtoTypes"] = resp_dtos[:6]
                if bound_params:
                    pend_rec["boundParams"] = bound_params
                if raw_bound_exprs:
                    pend_rec["rawBoundExprs"] = raw_bound_exprs
                pending_calls.append(pend_rec)
            continue
        call_rec: dict[str, Any] = {"verb": verb, "raw": resolved_url}
        if enclosing_fn:
            call_rec["fnName"] = enclosing_fn
        if dtos:
            call_rec["dtoTypes"] = dtos[:6]
        if resp_dtos:
            call_rec["responseDtoTypes"] = resp_dtos[:6]
        if bound_params:
            call_rec["boundParams"] = bound_params
        if raw_bound_exprs:
            call_rec["rawBoundExprs"] = raw_bound_exprs
        calls.append(call_rec)

    custom_factory_calls = 0
    for cfm in _TS_CUSTOM_API_FACTORY_RE.finditer(clean_txt):
        cf_pre = clean_txt[max(0, cfm.start() - 24) : cfm.start()]
        if re.search(r"\b(?:function|class|interface|type)\s+$", cf_pre):
            continue
        custom_factory_calls += 1
    return calls, {
        "unresolvedHttpCalls": unresolved_calls,
        "customFactoryCalls": custom_factory_calls,
        "exportedUrlConsts": exported_url_consts,
        "localUrlConsts": url_consts,
        "exportedScalarConsts": exported_scalars,
        "localScalarConsts": local_scalars,
        "exportedObjConsts": exported_objs,
        "localObjConsts": local_objs,
        "exportedFnNames": sorted(exported_fn_names),
        "pendingConstExprs": pending_const_exprs,
        "pendingHttpCalls": pending_calls,
    }


def extract_ts_http_calls(clean_txt: str, method_spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract frontend HTTP requests with generic DTO unwrapping, enum/const URL folding, and enclosing function attribution."""
    calls, _ = extract_ts_http_calls_with_stats(clean_txt, method_spans)
    return calls


_API_SKIP_STEMS = {
    "types", "type", "typing", "typings", "model", "models", "schema", "schemas",
    "dto", "vo", "constants", "const", "enums", "enum", "mock", "mocks",
    "request", "http", "client", "axios", "fetch", "mapper", "mappers",
    "adapter", "adapters", "converter", "converters", "transformer", "formatter",
    "helper", "helpers", "util", "utils", "factory", "context",
}


_API_SKIP_SUFFIXES = (
    ".types", ".type", ".model", ".dto", ".vo", ".entity", ".module",
    "mapper", "mappers", "adapter", "adapters", "converter", "converters",
    "transformer", "formatter", "helper", "helpers", "util", "utils",
    "factory", "context",
)


def _looks_like_ts_api_module(
    clean_txt: str,
    rel: str,
    has_routes: bool,
    extracted_cnt: int,
    unresolved_cnt: int,
    factory_cnt: int,
) -> bool:
    """Detect whether a TS/JS file is a frontend API client module for honest extraction-coverage reporting."""
    if has_routes:
        return False
    if extracted_cnt > 0:
        return True
    low = rel.replace("\\", "/").lower()
    if not low.endswith((".ts", ".js")) or low.endswith(".d.ts"):
        return False
    if factory_cnt > 0:
        return True
    stem = low.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if stem in _API_SKIP_STEMS or stem.endswith(_API_SKIP_SUFFIXES):
        return False
    in_api_dir = "/api/" in f"/{low}" or "/apis/" in f"/{low}" or stem.endswith("api") or ".api." in low
    if not in_api_dir:
        return False
    if unresolved_cnt > 0:
        return True
    # Exclude pure barrel files (`export * from './x'`) and type-only modules
    stripped = re.sub(r"^\s*(?:import|export\s+(?:type|\*|\{[^}]*\}\s*from))\b[^\n]*$", "", clean_txt, flags=re.M)
    stripped = re.sub(r"\b(?:export\s+)?(?:interface|type)\s+[A-Za-z_]\w*[^{;]*(\{[^}]*\}|;)", "", stripped, flags=re.S)
    return bool("(" in stripped or "=>" in stripped)


def _split_top_level_ts(expr: str, sep: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_q = ""
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if in_q:
            cur.append(ch)
            if ch == "\\" and i + 1 < n:
                cur.append(expr[i + 1])
                i += 2
                continue
            if ch == in_q:
                in_q = ""
        else:
            if ch in ("'", '"', "`"):
                in_q = ch
                cur.append(ch)
            elif ch in "([{<":
                depth += 1
                cur.append(ch)
            elif ch in ")]}>":
                if ch == ">" and i > 0 and expr[i - 1] == "=":
                    cur.append(ch)
                else:
                    depth = max(0, depth - 1)
                    cur.append(ch)
            elif ch == sep and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _split_ts_interface_members(body: str) -> list[str]:
    """Split a TS interface / object-type body into top-level member entries (supports multiline AND compact single-line `{ a: string; b: number }`)."""
    entries: list[str] = []
    cur: list[str] = []
    d_brace = d_brack = d_paren = d_angle = 0
    in_q = ""
    esc = False
    for ch in body:
        if in_q:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = ""
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            cur.append(ch)
        elif ch == "{":
            d_brace += 1
            cur.append(ch)
        elif ch == "}":
            d_brace = max(0, d_brace - 1)
            cur.append(ch)
        elif ch == "[":
            d_brack += 1
            cur.append(ch)
        elif ch == "]":
            d_brack = max(0, d_brack - 1)
            cur.append(ch)
        elif ch == "(":
            d_paren += 1
            cur.append(ch)
        elif ch == ")":
            d_paren = max(0, d_paren - 1)
            cur.append(ch)
        elif ch == "<":
            d_angle += 1
            cur.append(ch)
        elif ch == ">":
            d_angle = max(0, d_angle - 1)
            cur.append(ch)
        elif ch in (";", ",", "\n") and d_brace == 0 and d_brack == 0 and d_paren == 0 and d_angle == 0:
            seg = "".join(cur).strip()
            if seg:
                entries.append(seg)
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        entries.append(tail)
    return entries


def _extract_ts_fields_from_brace_body(body: str, owner_nm: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in _split_ts_interface_members(body):
        pm = _TS_PROP_RE.match(entry)
        if not pm:
            continue
        fn, opt_q, raw_t = pm.group(1), pm.group(2), (pm.group(3) or "").strip()
        if fn in seen:
            continue
        seen.add(fn)
        f_entry: dict[str, Any] = {
            "name": fn,
            "column": camel_to_snake(fn),
            "persisted": True,
            "type": raw_t[:80],
            "owner": owner_nm,
        }
        if not opt_q:
            f_entry["required"] = True
        if raw_t:
            ts_refs = [
                r for r in unwrap_dto_type_names(raw_t)
                if r not in ("Record", "Partial", "Pick", "Omit", "Readonly", "Required", "Date", "Blob", "File", "Array", "ReadonlyArray", "Promise", "Map", "Set", "Function")
                and r != owner_nm
            ]
            if ts_refs:
                f_entry["refTypes"] = ts_refs
            if "[]" in raw_t or "Array<" in raw_t or "ReadonlyArray<" in raw_t:
                f_entry["isArray"] = True
        out.append(f_entry)
    return out


def _read_ts_type_rhs(clean_txt: str, start_idx: int, max_len: int = 2400) -> str:
    n = min(len(clean_txt), start_idx + max_len)
    i = start_idx
    while i < n and clean_txt[i] in " \t":
        i += 1
    buf: list[str] = []
    depth = 0
    in_q = ""
    while i < n:
        ch = clean_txt[i]
        if in_q:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(clean_txt[i + 1])
                i += 2
                continue
            if ch == in_q:
                in_q = ""
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            buf.append(ch)
            i += 1
            continue
        if ch in "([{<":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch in ")]}>":
            if not (ch == ">" and i > 0 and clean_txt[i - 1] == "="):
                depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0:
            if ch == ";":
                break
            if ch == "\n":
                # Allow continuation if current buffer ends with `&`/`|` or next non-blank line starts with `&`/`|`
                cur_s = "".join(buf).rstrip()
                j = i + 1
                while j < n and clean_txt[j] in " \t\r\n":
                    j += 1
                nxt_ch = clean_txt[j] if j < n else ""
                if cur_s and not cur_s.endswith(("&", "|", "=", ",")) and nxt_ch not in ("&", "|"):
                    break
        buf.append(ch)
        i += 1
    return "".join(buf).strip()


def _parse_ts_type_expr_terms(expr: str, owner_nm: str, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 4 or not expr:
        return []
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        # Only strip outer parens if they match each other
        d = 0
        matched_end = True
        for idx, ch in enumerate(expr):
            if ch == "(":
                d += 1
            elif ch == ")":
                d -= 1
                if d == 0 and idx < len(expr) - 1:
                    matched_end = False
                    break
        if matched_end:
            expr = expr[1:-1].strip()
        else:
            break
    terms: list[dict[str, Any]] = []
    for part in _split_top_level_ts(expr, "&"):
        p = part.strip()
        if not p:
            continue
        if p.startswith("{") and p.endswith("}"):
            inl = _extract_ts_fields_from_brace_body(p[1:-1], owner_nm)
            if inl:
                terms.append({"op": "inline", "fields": inl})
            continue
        um = _TS_UTILITY_CALL_RE.match(p)
        if um:
            op = um.group(1).lower()
            args = _split_top_level_ts(um.group(2), ",")
            if not args:
                continue
            inner = _parse_ts_type_expr_terms(args[0], owner_nm, depth + 1)
            if not inner:
                continue
            if op in ("omit", "pick"):
                keys = sorted(set(re.findall(r"""['"]([A-Za-z_$][\w$]*)['"]""", args[1]))) if len(args) >= 2 else []
                if keys:
                    terms.append({"op": op, "inner": inner, "keys": keys})
            else:
                terms.append({"op": op, "inner": inner})
            continue
        rm = re.match(r"^([A-Z][A-Za-z0-9_]*)(?:\s*<[\s\S]*>)?$", p)
        if rm:
            bname = rm.group(1)
            if bname not in _DTO_WRAPPER_TYPES and bname != owner_nm:
                terms.append({"op": "ref", "base": bname})
    return terms


def _extract_es6_destructuring_groups(clean_txt: str) -> dict[str, set[str]]:
    """Extract original property keys from ES6 object destructuring (including renames `{ url: voucherImg } = data` and nested `{ data: { url: img } }`)."""
    groups: dict[str, set[str]] = collections.defaultdict(set)

    def _collect_keys_from_body(blk: str, recv_key: str, depth: int = 0) -> None:
        if depth > 2:
            return
        for part in _split_top_level_ts(blk, ","):
            p = part.strip()
            if not p or p.startswith("..."):
                continue
            lhs_p = _split_top_level_ts(p, "=")[0].strip()
            if ":" in lhs_p:
                orig_k, rhs_k = [x.strip() for x in lhs_p.split(":", 1)]
                orig_k = orig_k.strip("'\"")
                if rhs_k.startswith("{") and rhs_k.endswith("}"):
                    _collect_keys_from_body(rhs_k[1:-1], recv_key, depth + 1)
                    if orig_k in ("data", "result", "payload", "body", "rows", "records"):
                        continue
            else:
                orig_k = lhs_p
            if (
                re.fullmatch(r"[a-zA-Z_][A-Za-z0-9_]*", orig_k)
                and len(orig_k) >= 2
                and orig_k not in _UI_FIELD_IGNORE
                and orig_k not in _TS_DESTR_NOISE_KEYS
            ):
                groups[recv_key].add(orig_k)

    for m in _TS_DESTR_VAR_RE.finditer(clean_txt):
        body, rhs = m.group(1), m.group(2).strip()
        if not body or not rhs:
            continue
        # Unwrap common Vue/React helper wrappers like `toRefs(detail.value)` / `unref(data)`
        unwrap_m = re.match(r"^(?:toRefs|unref|reactive|readonly|shallowRef)\s*\(\s*([^()]+?)\s*\)$", rhs)
        if unwrap_m:
            rhs = unwrap_m.group(1).strip()
        call_m = re.match(r"^(?:[A-Za-z_$][\w$]*\.)*([A-Za-z_$][\w$]*)\s*\(", rhs)
        if call_m:
            fn_nm = call_m.group(1)
            # Skip framework hooks AND custom Vue/React composables (`usePaymentVoucher()`, `useOrderModal()`) whose returned
            # wrapper properties (`viewModel`, `loading`, `refresh`) are composable view state rather than raw backend DTO fields
            if fn_nm in _TS_DESTR_SKIP_RHS or (
                re.match(r"^use[A-Z]", fn_nm) and fn_nm not in ("useFetch", "useAsyncData", "useRequest", "useQuery")
            ):
                continue
            recv_key = f"__destr:{fn_nm}__"
        else:
            head_tok = rhs.split(".", 1)[0].strip()
            if head_tok in _TS_DESTR_SKIP_RHS:
                continue
            tail_tok = rhs.replace(".value", "").rsplit(".", 1)[-1].strip()
            recv_key = f"__destr:{tail_tok or head_tok}__"
        _collect_keys_from_body(body, recv_key, 0)
    return groups


_UI_AUTH_FIELD_RE = re.compile(
    r"""\b(?:scope\.row|row|record|item|detail|approval|form|data|model|res|resp)\s*(?:\?\.)?(?:\.\s*value\s*\??)?\.\s*([a-zA-Z_][A-Za-z0-9_]*)\b"""
)


_UI_AUTH_STATUS_PRED_RE = re.compile(
    r"""\b([a-zA-Z_$][\w$.]*status|status|state)\s*(?:===|!==|==|!=)\s*['"]([A-Z][A-Z0-9_]{2,}|approve|review|pending|submitted)['"]"""
    r"""|\[\s*['"][A-Z][A-Z0-9_]{2,}['"][^\]]{0,120}\]\s*\.\s*includes\s*\(\s*[a-zA-Z_$][\w$.]*status\b""",
    re.I,
)


_UI_WORKFLOW_STATUS_LITS = frozenset({
    "UNDER_REVIEW", "PENDING", "PENDING_REVIEW", "SUBMITTED", "WAIT_APPROVE", "WAIT_AUDIT",
    "APPROVING", "AUDITING", "REVIEWING", "IN_REVIEW", "TO_REVIEW", "UNREVIEWED",
    "PENDING_APPROVAL", "WAIT_SIGN", "SIGNING",
})


_UI_AUTH_PERM_GUARD_RE = re.compile(
    r"""\b(?:hasPerm|hasAuth|hasPermission|checkPermi|checkRole|v-hasPermi|v-hasRole|v-auth|canReview\w*|canApprove\w*|isManage\w*|userStore\.permissions)\b"""
)


_UI_AUTH_ACTION_MODE_RE = re.compile(
    r"""\breturn\s+['"](?:approve|review|audit|sign)['"]|\bmode\s*:\s*['"](?:approve|review|audit|sign)['"]|['"](?:审批|审核|签批)['"]"""
)


_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")


_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")


_VUE_TELEPORT_BODY_RE = re.compile(r"""<teleport\b[^>]*\bto\s*=\s*['"]body['"]""", re.I)


_VUE_STYLE_BLOCK_RE = re.compile(r"""<style\b[^>]*>([\s\S]*?)</style>""", re.I)


_VUE_STATIC_ZINDEX_RE = re.compile(r"""\bz-index\s*:\s*(\d{3,7})\s*[;}\n'"]""")


_VUE_DYNAMIC_ZINDEX_RE = re.compile(
    r"""\b(?:useZIndex|nextZIndex|PopupManager|zIndexManager)\b|:\s*style\s*=\s*(["'])(?:(?!\1).){0,160}?(?:zIndex|z-index)""",
    re.I | re.S,
)


_TS_WRITE_CTX_HINT_RE = re.compile(r"""\b(?:writeContext|WriteContext|X-[A-Za-z-]*Write-Context|dataVersion|writeVersion)\b""")


_TS_REFRESH_CALL_RE = re.compile(
    r"""\b(?:refresh\w*|refetch\w*|reload\w*|peek\w*|fetch\w*|load\w*|sync\w*Context|guardFor|getDetail\w*)\s*\(""",
    re.I,
)


_KNOWN_AUTH_PRIORITY = frozenset({
    "actions", "allowedActions", "identity", "roleIdentity",
    "canApprove", "canReview", "canEdit", "canDelete", "canHandoff", "canSubmit",
    "editable", "editableFields", "viewable", "actionCodes",
})


_VUE_SCRIPT_OR_STYLE_RE = re.compile(r"<(?:script|style)\b[^>]*>[\s\S]*?</(?:script|style)>", re.I)


_VUE_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>([\s\S]*?)</script>", re.I)


def _strip_html_comments_keep_newlines(src: str) -> str:
    return _HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), src)


def _strip_css_comments_keep_newlines(src: str) -> str:
    return _CSS_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), src)


def _vue_template_only_keep_newlines(raw_txt: str) -> str:
    no_html = _strip_html_comments_keep_newlines(raw_txt)
    return _VUE_SCRIPT_OR_STYLE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), no_html)


def _vue_script_only_keep_newlines(clean_txt: str) -> str:
    """Keep only `<script>` block contents from JS-comment-stripped Vue source while preserving exact line numbers."""
    parts: list[str] = []
    pos = 0
    for m in _VUE_SCRIPT_BLOCK_RE.finditer(clean_txt):
        parts.append("\n" * clean_txt.count("\n", pos, m.start(1)))
        parts.append(m.group(1))
        pos = m.end(1)
    if pos < len(clean_txt):
        parts.append("\n" * clean_txt.count("\n", pos, len(clean_txt)))
    return "".join(parts)


def extract_ui_authority_signals(raw_txt: str, clean_txt: str, rel: str) -> dict[str, Any] | None:
    """Extract authority-field consumption, legacy status predicates, and permission guards (comment-stripped)."""
    if not rel.endswith((".vue", ".tsx", ".jsx", ".ts", ".js")):
        return None
    # Isolate comment-stripped <template> and comment-stripped <script> for .vue so neither HTML nor JS comments leak
    if rel.endswith(".vue"):
        tpl_only = _vue_template_only_keep_newlines(raw_txt)
        script_only = _vue_script_only_keep_newlines(clean_txt)
        scan_sources: tuple[str, ...] = (tpl_only, script_only)
    else:
        tpl_only = clean_txt
        script_only = clean_txt
        scan_sources = (clean_txt,)
    consumed: set[str] = set()
    for src in scan_sources:
        for m in _UI_AUTH_FIELD_RE.finditer(src):
            consumed.add(m.group(1))
    for ks in _extract_es6_destructuring_groups(script_only).values():
        consumed.update(ks)
    for src in scan_sources:
        for m in re.finditer(
            r"""\.\s*(actions|allowedActions|identity|roleIdentity|canApprove|canReview|canEdit|canDelete|canHandoff|canSubmit|editable|editableFields|viewable|actionCodes)\b""",
            src,
        ):
            consumed.add(m.group(1))
    preds: list[dict[str, Any]] = []
    for m in _UI_AUTH_STATUS_PRED_RE.finditer(script_only):
        lit = (m.group(2) or "").upper()
        snippet = m.group(0).strip()[:120]
        if lit in ("APPROVED", "REJECTED", "CANCELLED", "CANCELED", "TERMINATED", "COMPLETED", "CLOSED", "DRAFT", "RETURNED"):
            continue
        if not lit or lit in _UI_WORKFLOW_STATUS_LITS or "REVIEW" in lit or "PENDING" in lit or "AUDIT" in lit or lit.startswith("WAIT_"):
            ln = script_only.count("\n", 0, m.start()) + 1
            preds.append({"line": ln, "expr": snippet, "literal": lit or "LIST"})
            if len(preds) >= 12:
                break
    # Check template directives on template-only comment-stripped source + script guards on script-only comment-stripped source
    has_perm = bool(_UI_AUTH_PERM_GUARD_RE.search(script_only)) or (
        rel.endswith(".vue") and bool(re.search(r"\bv-(?:hasPermi|hasRole|auth)\b", tpl_only))
    )
    has_mode = bool(_UI_AUTH_ACTION_MODE_RE.search(script_only)) or (
        rel.endswith(".vue") and bool(re.search(r"""['"](?:审批|审核|签批)['"]""", tpl_only))
    )
    if not consumed and not preds and not has_perm:
        return None
    # Keep known authority fields first so alphabetical capping never drops custom/late-alphabet authority names
    prio = sorted(f for f in consumed if f in _KNOWN_AUTH_PRIORITY or f.startswith(("can", "is", "allow", "has")))
    rest = sorted(f for f in consumed if f not in set(prio))
    return {
        "consumedFields": (prio + rest)[:128],
        "statusPredicates": preds,
        "hasPermissionGuard": has_perm,
        "hasActionModeDecision": has_mode,
    }


def extract_vue_teleport_static_zindex(raw_txt: str, clean_txt: str, rel: str) -> list[dict[str, Any]]:
    """Detect Vue `<Teleport to="body">` overlays with hardcoded CSS/inline `z-index` lacking dynamic `useZIndex`."""
    if not rel.endswith(".vue"):
        return []
    no_html_comments = _strip_html_comments_keep_newlines(raw_txt)
    tpl_only = _vue_template_only_keep_newlines(raw_txt)
    script_only = _vue_script_only_keep_newlines(clean_txt)
    m_tp = _VUE_TELEPORT_BODY_RE.search(tpl_only)
    if not m_tp:
        return []
    # Check dynamic zIndex on JS-comment-stripped <script> AND HTML-comment-stripped <template>
    if _VUE_DYNAMIC_ZINDEX_RE.search(script_only) or _VUE_DYNAMIC_ZINDEX_RE.search(tpl_only):
        return []
    tp_line = tpl_only.count("\n", 0, m_tp.start()) + 1
    hits: list[dict[str, Any]] = []
    # 1. Check inline static `style="... z-index: 3200 ..."` inside Teleport block
    tp_close = tpl_only.find("</Teleport>", m_tp.end())
    if tp_close == -1:
        tp_close = tpl_only.find("</teleport>", m_tp.end())
    if tp_close > m_tp.end():
        tp_inner = tpl_only[m_tp.start() : tp_close]
        for zm in re.finditer(r"""\bstyle\s*=\s*['"][^'"]*\bz-index\s*:\s*(\d{3,7})""", tp_inner, re.I):
            z_val = int(zm.group(1))
            if z_val >= 100:
                z_line = tp_line + tp_inner.count("\n", 0, zm.start())
                hits.append({"line": z_line, "zIndex": z_val, "teleportLine": tp_line})
                return hits
    # 2. Check CSS `<style>` blocks (with `/* ... */` comments stripped)
    for sm in _VUE_STYLE_BLOCK_RE.finditer(no_html_comments):
        style_body = _strip_css_comments_keep_newlines(sm.group(1))
        style_base_line = no_html_comments.count("\n", 0, sm.start(1)) + 1
        for zm in _VUE_STATIC_ZINDEX_RE.finditer(style_body):
            z_val = int(zm.group(1))
            if z_val >= 100:
                z_line = style_base_line + style_body.count("\n", 0, zm.start())
                hits.append({"line": z_line, "zIndex": z_val, "teleportLine": tp_line})
                if len(hits) >= 5:
                    return hits
    return hits


def extract_ts_sequential_writes(
    clean_txt: str,
    method_spans: list[dict[str, Any]],
    imported_symbols: dict[str, set[str]],
) -> list[dict[str, Any]]:
    """Extract ordered pairs of imported/wrapped async calls in one UI handler or `beforeWrite`+`run` chain."""
    all_imp_syms: set[str] = {s for syms in imported_symbols.values() for s in syms if s and not s[:1].isupper()}
    if not all_imp_syms or not method_spans:
        return []
    lines = clean_txt.splitlines()
    shares_ctx = bool(_TS_WRITE_CTX_HINT_RE.search(clean_txt))
    # Filter nested spans cleanly so tree-sitter's inner arrow-function spans never truncate outer action handlers
    raw_sorted = sorted(method_spans, key=lambda s: (int(s.get("startLine") or 1), -int(s.get("endLine") or 1)))
    effective_spans: list[dict[str, Any]] = []
    for sp in raw_sorted:
        fn = str(sp.get("name") or "")
        sl = max(1, int(sp.get("startLine") or 1))
        el = min(len(lines), int(sp.get("endLine") or sl))
        if not fn or el < sl:
            continue
        # Skip spans strictly enclosed by an already-kept non-composable handler (<=120 lines)
        enclosed = any(
            int(p["startLine"]) < sl and el <= int(p["endLine"]) and (int(p["endLine"]) - int(p["startLine"])) <= 120 and not re.match(r"^use[A-Z]", str(p["name"]))
            for p in effective_spans
        )
        if not enclosed:
            effective_spans.append({"name": fn, "startLine": sl, "endLine": el})

    local_fn_calls: dict[str, list[tuple[str, int, int, int]]] = {}  # (sym, line, start_off, end_off)
    local_fn_bodies: dict[str, str] = {}
    local_fn_names = {sp["name"] for sp in effective_spans}
    # Match both `fn(` and `importedObj.method(`
    call_re = re.compile(r"(?:\b([a-zA-Z_$][\w$]*)\s*\.\s*)?\b([a-zA-Z_$][\w$]*)\s*\(")
    for sp in effective_spans:
        fn = sp["name"]
        sl, el = sp["startLine"], sp["endLine"]
        body = "\n".join(lines[sl - 1 : el])
        # Trim any trailing line that actually starts the next sibling declaration (stdlib line-end overlap)
        body_lines = body.splitlines()
        if len(body_lines) > 1 and re.match(r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+\w+|const\s+\w+\s*=\s*(?:async\s*)?\()", body_lines[-1]):
            body = "\n".join(body_lines[:-1])
        local_fn_bodies[fn] = body
        hits: list[tuple[str, int, int, int]] = []
        for cm in call_re.finditer(body):
            obj_nm, cnm = cm.group(1) or "", cm.group(2)
            if not obj_nm and cnm == fn:
                continue
            resolved = ""
            if obj_nm and obj_nm in all_imp_syms:
                resolved = f"{obj_nm}.{cnm}"
            elif not obj_nm and (cnm in all_imp_syms or cnm in local_fn_names):
                resolved = cnm
            if resolved:
                ln = sl + body.count("\n", 0, cm.start())
                hits.append((resolved, ln, cm.start(), cm.end()))
        if hits:
            local_fn_calls[fn] = hits[:40]

    flush_imp_syms = [
        s for s in sorted(all_imp_syms)
        if re.search(r"(?:bind|attach|upload|reorder)", s, re.I)
    ]

    def _expand_sym(sym: str, depth: int = 0) -> list[str]:
        if "." in sym or sym in all_imp_syms:
            return [sym]
        if depth >= 2 or sym not in local_fn_calls:
            # Ref-mediated flush fallback ONLY when helper explicitly invokes `.flush(` on a ref/component
            if flush_imp_syms and re.search(r"\.\s*flush\s*\(", local_fn_bodies.get(sym, "")):
                return flush_imp_syms[:2]
            return []
        expanded: list[str] = []
        for sub, _, _, _ in local_fn_calls[sym]:
            for ex in _expand_sym(sub, depth + 1):
                if ex not in expanded:
                    expanded.append(ex)
        if not expanded and flush_imp_syms and re.search(r"\.\s*flush\s*\(", local_fn_bodies.get(sym, "")):
            expanded.extend(flush_imp_syms[:2])
        return expanded[:4]

    runner_before_syms: dict[str, list[str]] = {}
    for sp in effective_spans:
        fn = sp["name"]
        body = local_fn_bodies.get(fn, "")
        if "beforeWrite" in body and fn:
            bw_idx = body.find("beforeWrite")
            bw_tail = body[bw_idx : bw_idx + 400]
            bw_syms: list[str] = []
            for cm in call_re.finditer(bw_tail):
                obj_nm, cnm = cm.group(1) or "", cm.group(2)
                if cnm == fn or cnm in ("beforeWrite", "async", "return", "await"):
                    continue
                cand_s = f"{obj_nm}.{cnm}" if (obj_nm and obj_nm in all_imp_syms) else cnm
                for ex in _expand_sym(cand_s):
                    if ex not in bw_syms:
                        bw_syms.append(ex)
            if bw_syms:
                runner_before_syms[fn] = bw_syms

    chains: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    for sp in effective_spans:
        fn = sp["name"]
        sl, el = sp["startLine"], sp["endLine"]
        if (el - sl) > 120 or re.match(r"^use[A-Z]", fn):
            continue
        body = local_fn_bodies.get(fn, "")
        raw_seq = local_fn_calls.get(fn) or []
        if not raw_seq:
            continue
        ordered: list[tuple[str, int, int, int, bool]] = []  # (sym, line, start_off, end_off, from_bw)
        for cnm, ln, s_off, e_off in raw_seq:
            if cnm in runner_before_syms:
                for bs in runner_before_syms[cnm]:
                    ordered.append((bs, ln, s_off, e_off, True))
            else:
                for ex in _expand_sym(cnm):
                    ordered.append((ex, ln, s_off, e_off, False))
        for i_a in range(len(ordered)):
            sym_a, ln_a, s_a, e_a, from_bw = ordered[i_a]
            for i_b in range(i_a + 1, min(len(ordered), i_a + 8)):
                sym_b, ln_b, s_b, e_b, _ = ordered[i_b]
                if sym_a == sym_b:
                    continue
                if not from_bw and abs(ln_b - ln_a) > 30:
                    continue
                # If call A itself is a `return [await] callA(...)` statement, control exits before call B can run
                if not from_bw and re.search(r"\breturn(?:\s+await)?\s*$", body[max(0, s_a - 32) : s_a]):
                    continue
                # Slice STRICTLY between end of call A and start of call B (so `return secondCall()` on ln_b is NOT excluded!)
                between_txt = body[e_a:s_b] if s_b > e_a else ""
                if not from_bw and between_txt:
                    # Strip trailing `return [await]` immediately prefixing call B (`await a(); return b();` IS sequential!)
                    mid_check = re.sub(r"\breturn(?:\s+await)?\s*$", "", between_txt)
                    if (
                        re.search(r"\b(?:return|else|case|default)\b", mid_check)
                        or "=>" in between_txt
                        or (ln_a == ln_b and "?" in between_txt and ":" in between_txt)
                    ):
                        continue
                has_refresh = bool(_TS_REFRESH_CALL_RE.search(between_txt)) if between_txt else False
                pk = (fn, sym_a, sym_b)
                if pk not in seen_pairs:
                    seen_pairs.add(pk)
                    chains.append({
                        "enclosingFn": fn,
                        "line": ln_a,
                        "firstCall": sym_a,
                        "secondCall": sym_b,
                        "hasIntermediateRefresh": has_refresh,
                        "sharesWriteContext": shares_ctx,
                    })
                if len(chains) >= 24:
                    return chains
    return chains


def extract_ui_field_refs(raw_txt: str, clean_txt: str, rel: str) -> list[str]:
    """Extract DTO/row/form field property names bound in Vue/TSX templates, table columns, forms, and ES6 destructuring."""
    found: set[str] = set()
    is_vue = rel.endswith(".vue")
    tpl_src = _vue_template_only_keep_newlines(raw_txt) if is_vue else clean_txt
    script_src = _vue_script_only_keep_newlines(clean_txt) if is_vue else clean_txt
    for m in _UI_PROP_ATTR_RE.finditer(tpl_src):
        fn = m.group(1)
        if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
            found.add(fn)
    if is_vue:
        for m in _UI_VMODEL_MEMBER_RE.finditer(tpl_src):
            fn = m.group(1)
            if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                found.add(fn)
        for m in _UI_MUSTACHE_MEMBER_RE.finditer(tpl_src):
            fn = m.group(1)
            if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                found.add(fn)
    for src in ((tpl_src, script_src) if is_vue else (clean_txt,)):
        for m in _UI_RECEIVER_MEMBER_RE.finditer(src):
            fn = m.group(1)
            if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                found.add(fn)
    for ks in _extract_es6_destructuring_groups(script_src).values():
        found.update(ks)
    return sorted(found)[:120]


_UI_RECEIVER_GROUP_RE = re.compile(
    r"""\b(scope\.row|row|record|item|order|detail|form|formData|queryParams|searchForm|model|entity|vo|dto|info|user|member|product|goods|[a-zA-Z_$]\w*(?:Info|Form|Data|Detail|Order|Row|Item|Params|VO|Dto))"""
    r"""\s*(?:\?\.)?(?:\.\s*value\s*\??)?\.\s*([a-zA-Z_][A-Za-z0-9_]*)\b(?!\s*\()"""
)


_UI_VMODEL_GROUP_RE = re.compile(
    r"""\bv-model(?::[a-zA-Z-]+)?\s*=\s*["']\s*([a-zA-Z_$][\w$]*(?:\.[a-zA-Z_$][\w$]*)?)\s*\.\s*([a-zA-Z_][A-Za-z0-9_]*)\s*["']"""
)


_UI_MUSTACHE_GROUP_RE = re.compile(
    r"""\{\{[^{}]{0,160}?\b([a-zA-Z_$][\w$]*(?:\.row)?)\s*\??\.\s*([a-zA-Z_][A-Za-z0-9_]*)\b(?!\s*\()[^{}]{0,160}?\}\}"""
)


_UI_RECEIVER_SKIP = {
    "window", "document", "console", "Math", "Object", "Array", "JSON", "Promise",
    "Number", "String", "Date", "Boolean", "Symbol", "Error", "RegExp", "Map", "Set",
    "process", "import", "this", "props", "emit", "slots", "attrs", "router", "route",
    "$refs", "$route", "$router", "$store", "$emit", "$t", "$i18n", "$message",
    "$confirm", "$notify", "$nextTick", "$el", "event", "e", "err", "error", "res",
    "response", "ctx", "context", "config", "options", "meta", "env", "style",
    "queryParams", "searchForm", "listQuery", "queryForm", "pageParams", "pagination",
    "rules", "formRules", "dialog", "modal", "drawer", "tableRef", "formRef",
}


_UI_TABLE_COL_TAG_RE = re.compile(
    r"""<(?:el-table-column|a-table-column|vxe-column|vxe-table-column|van-table-column|n-data-table|uni-td|[a-zA-Z][\w-]*-table-column)\b[^>]*?\b(?:prop|data-?index|field)\s*=\s*['"]([a-zA-Z_][A-Za-z0-9_]*)['"]"""
)


_UI_TABLE_COL_OBJ_RE = re.compile(
    r"""\b(?:dataIndex|accessorKey)\s*:\s*['"]([a-zA-Z_][A-Za-z0-9_]*)['"]"""
    r"""|\{[^}]{0,220}?\b(?:label|title|header)\s*:[^}]{0,220}?\b(?:prop|field)\s*:\s*['"]([a-zA-Z_][A-Za-z0-9_]*)['"]"""
    r"""|\{[^}]{0,220}?\b(?:prop|field)\s*:\s*['"]([a-zA-Z_][A-Za-z0-9_]*)['"][^}]{0,220}?\b(?:label|title|header)\s*:"""
)


def extract_ui_field_groups(raw_txt: str, clean_txt: str, rel: str) -> dict[str, list[str]]:
    """Group UI property accesses by template/script receiver variable for high-precision shape-check."""
    groups: dict[str, set[str]] = collections.defaultdict(set)
    for m in _UI_TABLE_COL_TAG_RE.finditer(raw_txt):
        fn = m.group(1)
        if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
            groups["__table_props__"].add(fn)
    for m in _UI_TABLE_COL_OBJ_RE.finditer(clean_txt):
        fn = next((g for g in m.groups() if g), "")
        if fn and fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
            groups["__table_props__"].add(fn)
    if rel.endswith(".vue"):
        for m in _UI_VMODEL_GROUP_RE.finditer(raw_txt):
            recv, fn = m.group(1), m.group(2)
            if recv not in _UI_RECEIVER_SKIP and fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                groups[recv].add(fn)
        for m in _UI_MUSTACHE_GROUP_RE.finditer(raw_txt):
            recv, fn = m.group(1), m.group(2)
            if recv not in _UI_RECEIVER_SKIP and fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                groups[recv].add(fn)
    for src in ((raw_txt, clean_txt) if rel.endswith(".vue") else (clean_txt,)):
        for m in _UI_RECEIVER_GROUP_RE.finditer(src):
            recv, fn = m.group(1), m.group(2)
            if recv not in _UI_RECEIVER_SKIP and fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                groups[recv].add(fn)
    for recv_d, ks_d in _extract_es6_destructuring_groups(clean_txt).items():
        groups[recv_d].update(ks_d)
    return {k: sorted(v)[:80] for k, v in sorted(groups.items()) if v}


def _read_balanced_braces(s: str, pos: int, max_len: int = 12000) -> tuple[str, int]:
    """If s[pos] == '{', read balanced {...} block and return (inner, next_pos)."""
    n = min(len(s), pos + max_len)
    if pos >= n or s[pos] != "{":
        return "", pos
    depth = 0
    i = pos
    while i < n:
        ch = s[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[pos + 1 : i], i + 1
        elif ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n and s[i] != q:
                if s[i] == "\\":
                    i += 1
                i += 1
        i += 1
    return "", pos


_HTTP_VERBS_SET = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}


_OBJ_PARAM_NAME_RE = re.compile(r"^(?:opt|opts|option|options|cfg|config|conf|req|request|param|params|settings|args)$", re.I)


_URL_PARAM_NAME_RE = re.compile(r"(?:url|path|uri|endpoint|api)", re.I)


_TS_FN_DECL_HEAD_RE = re.compile(
    r"""(?P<exp>export\s+(?:default\s+)?)?(?:async\s+)?function\s+(?P<name>[A-Za-z_$][\w$]*)?\s*(?:<[^>]*>)?\s*\("""
)


_TS_ARROW_DECL_HEAD_RE = re.compile(
    r"""(?P<exp>export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*(?:async\s*)?(?:<[^>]*>\s*)?(?:\(|(?P<single>[A-Za-z_$][\w$]*)\s*=>)"""
)


_TS_CLASS_DECL_RE = re.compile(r"""\b(?:export\s+(?:default\s+)?)?class\s+([A-Za-z_$][\w$]*)\b[^{]*\{""")


_TS_OBJ_METHOD_RE = re.compile(r"""(?:^|[,;{\n])\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*\(""")


_TS_OBJ_METHOD_SKIP = {"if", "for", "while", "switch", "catch", "function", "return", "new", "constructor", "super"}


_TS_EXPORT_LIST_RE = re.compile(r"""\bexport\s*\{([^}]+)\}(?!\s*from\b)""")


_TS_CJS_EXPORT_PROP_RE = re.compile(r"""\b(?:module\.)?exports\.([A-Za-z_$][\w$]*)\s*=\s*([A-Za-z_$][\w$]*)""")


_TS_EXPORT_DEFAULT_NEW_RE = re.compile(r"""\bexport\s+default\s+new\s+([A-Za-z_$][\w$]*)\s*\(""")


_TS_EXPORT_DEFAULT_ID_RE = re.compile(r"""\bexport\s+default\s+([A-Za-z_$][\w$]*)\s*(?:;|$)""", re.M)


_TS_CJS_REQ_DESTRUCT_RE = re.compile(
    r"""\b(?:const|let|var)\s*\{([^}]+)\}\s*=\s*require\s*\(\s*['"]([^'"]+)['"]\s*\)"""
)


_TS_CJS_REQ_DEFAULT_RE = re.compile(
    r"""\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*require\s*\(\s*['"]([^'"]+)['"]\s*\)"""
)


_TS_CJS_REQ_BARE_RE = re.compile(r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""")


_UNI_NAV_CALL_RE = re.compile(
    r"""\b(?:uni|wx|my|tt|Taro)\s*\.\s*(?:navigateTo|redirectTo|reLaunch|switchTab)\s*\(\s*\{"""
)


def _parse_js_param_names(params_raw: str) -> list[tuple[str, str]]:
    """Parse JS/TS parameter list into `(param_name, default_expr)` pairs."""
    out: list[tuple[str, str]] = []
    for raw_p in _split_top_level_ts(params_raw, ","):
        p = raw_p.strip().lstrip(".")
        if not p:
            continue
        default_expr = ""
        eq_parts = _split_top_level_ts(p, "=")
        lhs = eq_parts[0].strip()
        if len(eq_parts) > 1:
            default_expr = "=".join(eq_parts[1:]).strip()
        if lhs.startswith("{"):
            out.append(("{obj}", default_expr))
            continue
        lhs = lhs.split(":", 1)[0].strip().rstrip("?")
        if re.fullmatch(r"[A-Za-z_$][\w$]*", lhs):
            out.append((lhs, default_expr))
        else:
            out.append(("", default_expr))
    return out


def _extract_literal_verb(expr: str) -> str:
    m = re.search(r"""['"]([A-Za-z]+)['"]""", expr or "")
    if m and m.group(1).upper() in _HTTP_VERBS_SET:
        return m.group(1).upper()
    return ""


def _read_arrow_expr(s: str, pos: int, max_len: int = 1200) -> str:
    n = min(len(s), pos + max_len)
    depth = 0
    in_q = ""
    i = pos
    while i < n:
        ch = s[i]
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = ""
        else:
            if ch in ("'", '"', "`"):
                in_q = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and ch in (";", "\n"):
                break
        i += 1
    return s[pos:i].strip()


def _infer_direct_http_helper_spec(
    fn_name: str,
    params: list[tuple[str, str]],
    body: str,
    local_fn_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """Inspect a function body for direct `uni.request`/`axios`/`fetch`/etc. calls parameterized by its arguments."""
    if not params or not body:
        return None
    pnames = [p[0] for p in params]
    loc_fns = local_fn_names or set()
    for hm in _TS_HTTP_CALL_HEAD_RE.finditer(body):
        pre = body[max(0, hm.start() - 24) : hm.start()]
        if re.search(r"\b(?:function|class|new|interface|type)\s+$", pre):
            continue
        recv = (hm.group(1) or hm.group(2) or "").strip()
        meth_tok = (hm.group(3) or "").lower()
        # Defer bare calls to a locally defined wrapper (e.g. `request(...)` in `common/request.js`) to the delegating pass
        if not meth_tok and (recv == fn_name.rsplit(".", 1)[-1] or recv in loc_fns):
            continue
        pos = hm.end()
        while pos < len(body) and body[pos].isspace():
            pos += 1
        if pos < len(body) and body[pos] == "<":
            _, pos = _skip_balanced_angles(body, pos)
            while pos < len(body) and body[pos].isspace():
                pos += 1
        if pos >= len(body) or body[pos] != "(":
            continue
        args_str, _ = _read_balanced_parens(body, pos)
        if not args_str.strip():
            continue
        verb = meth_tok.upper() if meth_tok in ("get", "post", "put", "delete", "patch") else (
            "POST" if meth_tok in ("upload", "uploadfile", "postoriginal") else ("GET" if meth_tok in ("download", "downloadfile", "getoriginal") else "")
        )
        arg_trim = args_str.lstrip()
        url_param_idx: int | None = None
        obj_param_idx: int | None = None
        meth_param_idx: int | None = None
        default_verb = ""

        if arg_trim.startswith("{"):
            u_expr = _extract_ts_obj_prop_expr(arg_trim, "url")
            m_expr = _extract_ts_obj_prop_expr(arg_trim, "method")
            if u_expr:
                for idx_p, pn in enumerate(pnames):
                    if not pn or pn == "{obj}":
                        continue
                    if re.search(rf"\b{re.escape(pn)}\s*\.\s*url\b", u_expr):
                        obj_param_idx = idx_p
                        break
                    if re.search(rf"\b{re.escape(pn)}\b", u_expr):
                        url_param_idx = idx_p
                        break
            if url_param_idx is None and obj_param_idx is None:
                for idx_p, pn in enumerate(pnames):
                    if pn and pn != "{obj}" and re.search(rf"\.\.\.\s*{re.escape(pn)}\b", arg_trim):
                        obj_param_idx = idx_p
                        break
            if not verb and m_expr:
                verb = _extract_literal_verb(m_expr)
                if not verb:
                    for idx_p, (pn, def_e) in enumerate(params):
                        if pn and pn != "{obj}" and re.search(rf"\b{re.escape(pn)}\b", m_expr):
                            if not re.search(rf"\b{re.escape(pn)}\s*\.\s*method\b", m_expr):
                                meth_param_idx = idx_p
                                default_verb = _extract_literal_verb(def_e)
                            break
        else:
            cargs = [a.strip() for a in _split_top_level_ts(args_str, ",")]
            if cargs:
                a0 = cargs[0]
                for idx_p, pn in enumerate(pnames):
                    if not pn or pn == "{obj}":
                        continue
                    if a0 == pn:
                        if not verb and _OBJ_PARAM_NAME_RE.match(pn) and not any(_URL_PARAM_NAME_RE.search(x) for x in pnames):
                            obj_param_idx = idx_p
                        else:
                            url_param_idx = idx_p
                        break
                    if re.search(rf"\b{re.escape(pn)}\s*\.\s*url\b", a0):
                        obj_param_idx = idx_p
                        break
                    if re.search(rf"\b{re.escape(pn)}\b", a0):
                        url_param_idx = idx_p
                        break
            if not verb and len(cargs) >= 2:
                rest_joined = ", ".join(cargs[1:])
                m_lit = re.search(r"""\bmethod\s*:\s*['"]([A-Za-z]+)['"]""", rest_joined)
                if m_lit and m_lit.group(1).upper() in _HTTP_VERBS_SET:
                    verb = m_lit.group(1).upper()
                else:
                    for ca in cargs[1:]:
                        if re.fullmatch(r"""['"][A-Za-z]+['"]""", ca):
                            lv = _extract_literal_verb(ca)
                            if lv:
                                verb = lv
                                break
                if not verb:
                    for idx_p, (pn, def_e) in enumerate(params):
                        if pn and pn != "{obj}" and (
                            pn in cargs[1:] or re.search(rf"\bmethod\s*:\s*{re.escape(pn)}\b", rest_joined)
                        ) and ("method" in pn.lower() or "verb" in pn.lower() or "type" in pn.lower()):
                            meth_param_idx = idx_p
                            default_verb = _extract_literal_verb(def_e)
                            break

        if url_param_idx is not None or obj_param_idx is not None:
            spec: dict[str, Any] = {"verb": verb or "ANY"}
            if url_param_idx is not None:
                spec["urlParamIdx"] = url_param_idx
            if obj_param_idx is not None:
                spec["objectParamIdx"] = obj_param_idx
            if meth_param_idx is not None:
                spec["methodParamIdx"] = meth_param_idx
            if default_verb:
                spec["defaultVerb"] = default_verb
            return spec
    return None


def _infer_delegating_http_helper_spec(
    params: list[tuple[str, str]], body: str, known_helpers: dict[str, dict[str, Any]], cls_prefix: str = "",
) -> dict[str, Any] | None:
    """Infer wrapper spec when a local function delegates to another known local HTTP helper (e.g. `postRequestForm -> request(url, data, 'POST')`)."""
    if not params or not body or not known_helpers:
        return None
    pnames = [p[0] for p in params]
    candidates: list[tuple[str, dict[str, Any]]] = []
    for k, sp in known_helpers.items():
        if cls_prefix and k.startswith(cls_prefix):
            candidates.append((k[len(cls_prefix):], sp))
        elif "." not in k:
            candidates.append((k, sp))
    for callee_nm, h_spec in candidates:
        for cm in re.finditer(rf"(?:\bthis\s*\.\s*)?\b{re.escape(callee_nm)}\s*(?:<[^>]*>)?\s*\(", body):
            pre = body[max(0, cm.start() - 20) : cm.start()]
            if re.search(r"\b(?:function|class|new)\s+$", pre):
                continue
            args_str, _ = _read_balanced_parens(body, cm.end() - 1)
            if not args_str.strip():
                continue
            cargs = [a.strip() for a in _split_top_level_ts(args_str, ",")]
            url_param_idx: int | None = None
            obj_param_idx: int | None = None
            meth_param_idx: int | None = None
            verb = h_spec.get("verb", "ANY")
            default_verb = h_spec.get("defaultVerb", "")

            if h_spec.get("urlParamIdx") is not None and h_spec["urlParamIdx"] < len(cargs):
                uarg = cargs[h_spec["urlParamIdx"]]
                for idx_p, pn in enumerate(pnames):
                    if not pn or pn == "{obj}":
                        continue
                    if re.search(rf"\b{re.escape(pn)}\s*\.\s*url\b", uarg):
                        obj_param_idx = idx_p
                        break
                    if re.search(rf"\b{re.escape(pn)}\b", uarg):
                        url_param_idx = idx_p
                        break
            elif h_spec.get("objectParamIdx") is not None and h_spec["objectParamIdx"] < len(cargs):
                oarg = cargs[h_spec["objectParamIdx"]]
                if oarg.startswith("{"):
                    u_expr = _extract_ts_obj_prop_expr(oarg, "url")
                    m_expr = _extract_ts_obj_prop_expr(oarg, "method")
                    for idx_p, pn in enumerate(pnames):
                        if not pn or pn == "{obj}":
                            continue
                        if u_expr and re.search(rf"\b{re.escape(pn)}\b", u_expr):
                            url_param_idx = idx_p
                            break
                        if re.search(rf"\.\.\.\s*{re.escape(pn)}\b", oarg):
                            obj_param_idx = idx_p
                            break
                    if verb == "ANY" and m_expr:
                        lv = _extract_literal_verb(m_expr)
                        if lv:
                            verb = lv
                        else:
                            for idx_p, (pn, def_e) in enumerate(params):
                                if pn and pn != "{obj}" and re.search(rf"\b{re.escape(pn)}\b", m_expr):
                                    meth_param_idx = idx_p
                                    default_verb = _extract_literal_verb(def_e) or default_verb
                                    break
                else:
                    for idx_p, pn in enumerate(pnames):
                        if pn and pn != "{obj}" and oarg == pn:
                            obj_param_idx = idx_p
                            break

            if verb == "ANY" and h_spec.get("methodParamIdx") is not None and h_spec["methodParamIdx"] < len(cargs):
                marg = cargs[h_spec["methodParamIdx"]]
                lv = _extract_literal_verb(marg)
                if lv:
                    verb = lv
                else:
                    for idx_p, (pn, def_e) in enumerate(params):
                        if pn and pn != "{obj}" and re.search(rf"\b{re.escape(pn)}\b", marg):
                            meth_param_idx = idx_p
                            default_verb = _extract_literal_verb(def_e) or default_verb
                            break

            if url_param_idx is not None or obj_param_idx is not None:
                spec: dict[str, Any] = {"verb": verb or "ANY"}
                if url_param_idx is not None:
                    spec["urlParamIdx"] = url_param_idx
                if obj_param_idx is not None:
                    spec["objectParamIdx"] = obj_param_idx
                if meth_param_idx is not None:
                    spec["methodParamIdx"] = meth_param_idx
                if default_verb:
                    spec["defaultVerb"] = default_verb
                return spec
    return None


def _extract_ts_http_helpers(clean_txt: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Extract local & exported JS/TS HTTP wrapper functions (e.g. `getRequest`/`postRequestForm` -> `request` -> `uni.request`)."""
    # Fast bailout: only scan files that actually contain an HTTP sink call
    if not _TS_HTTP_CALL_HEAD_RE.search(clean_txt):
        return {}, {}

    fn_defs: dict[str, tuple[list[tuple[str, str]], str]] = {}
    export_map: dict[str, str] = {}  # exported_key -> local_fn_key

    # 1. Standard `function foo(...) { ... }`
    for m in _TS_FN_DECL_HEAD_RE.finditer(clean_txt):
        nm = m.group("name") or ""
        exp_kw = (m.group("exp") or "").strip()
        params_raw, after_p = _read_balanced_parens(clean_txt, m.end() - 1)
        pos = after_p
        # Skip optional return type `: ReturnType` before `{`
        while pos < len(clean_txt) and clean_txt[pos] != "{" and clean_txt[pos] != ";":
            if clean_txt[pos] == "\n" and pos - after_p > 120:
                break
            pos += 1
        if pos >= len(clean_txt) or clean_txt[pos] != "{":
            continue
        body, _ = _read_balanced_braces(clean_txt, pos)
        if not body:
            continue
        key = nm or "__default_fn__"
        fn_defs[key] = (_parse_js_param_names(params_raw), body)
        if "default" in exp_kw:
            export_map["default"] = key
            if nm:
                export_map[nm] = key
        elif exp_kw.startswith("export") and nm:
            export_map[nm] = key

    # 2. Arrow functions `const foo = (url, data) => ...`
    for m in _TS_ARROW_DECL_HEAD_RE.finditer(clean_txt):
        nm = m.group("name")
        exp_kw = (m.group("exp") or "").strip()
        if m.group("single"):
            params_raw = m.group("single")
            pos = m.end()
        else:
            params_raw, after_p = _read_balanced_parens(clean_txt, m.end() - 1)
            am = re.match(r"\s*(?::[^=\n]+)?=>", clean_txt[after_p : after_p + 120])
            if not am:
                continue
            pos = after_p + am.end()
        while pos < len(clean_txt) and clean_txt[pos].isspace():
            pos += 1
        if pos >= len(clean_txt):
            continue
        if clean_txt[pos] == "{":
            body, _ = _read_balanced_braces(clean_txt, pos)
        else:
            body = _read_arrow_expr(clean_txt, pos)
        if not body:
            continue
        fn_defs[nm] = (_parse_js_param_names(params_raw), body)
        if exp_kw.startswith("export"):
            export_map[nm] = nm

    # 3. Class methods (e.g. `class Http { request(opts) { uni.request(opts) } post(url, data) { ... } } export default new Http()`)
    class_methods: dict[str, list[str]] = collections.defaultdict(list)
    for cm in _TS_CLASS_DECL_RE.finditer(clean_txt):
        cls_nm = cm.group(1)
        cls_body, _ = _read_balanced_braces(clean_txt, cm.end() - 1)
        if not cls_body:
            continue
        for mm in _TS_OBJ_METHOD_RE.finditer(cls_body):
            mnm = mm.group(1)
            if mnm in _TS_OBJ_METHOD_SKIP:
                continue
            p_raw, ap = _read_balanced_parens(cls_body, mm.end() - 1)
            bp = ap
            while bp < len(cls_body) and cls_body[bp] not in "{;":
                bp += 1
            if bp >= len(cls_body) or cls_body[bp] != "{":
                continue
            mbody, _ = _read_balanced_braces(cls_body, bp)
            if mbody:
                fkey = f"{cls_nm}.{mnm}"
                fn_defs[fkey] = (_parse_js_param_names(p_raw), mbody)
                class_methods[cls_nm].append(mnm)

    # 4. Object exports (`export default { ... }`, `module.exports = { ... }`)
    for obj_m in re.finditer(r"""\b(?:(export\s+default)|(module\s*\.\s*exports\s*=))\s*\{""", clean_txt):
        is_cjs = bool(obj_m.group(2))
        obody, _ = _read_balanced_braces(clean_txt, obj_m.end() - 1)
        if not obody:
            continue
        for mm in _TS_OBJ_METHOD_RE.finditer(obody):
            mnm = mm.group(1)
            if mnm in _TS_OBJ_METHOD_SKIP:
                continue
            p_raw, ap = _read_balanced_parens(obody, mm.end() - 1)
            bp = ap
            while bp < len(obody) and obody[bp].isspace():
                bp += 1
            if bp < len(obody) and obody[bp] == "{":
                mbody, _ = _read_balanced_braces(obody, bp)
                if mbody:
                    fkey = f"__obj__.{mnm}"
                    fn_defs[fkey] = (_parse_js_param_names(p_raw), mbody)
                    export_map[f"default.{mnm}"] = fkey
                    if is_cjs:
                        export_map[mnm] = fkey
        # Shorthand / key: localFn references inside export object literal
        for entry in _split_top_level_ts(obody, ","):
            e = entry.strip()
            if not e or "(" in e.split(":", 1)[0]:
                continue
            if ":" in e:
                k_raw, v_raw = [x.strip() for x in e.split(":", 1)]
                if re.fullmatch(r"[A-Za-z_$][\w$]*", k_raw) and re.fullmatch(r"[A-Za-z_$][\w$]*", v_raw):
                    export_map[f"default.{k_raw}"] = v_raw
                    if is_cjs:
                        export_map[k_raw] = v_raw
            elif re.fullmatch(r"[A-Za-z_$][\w$]*", e):
                export_map[f"default.{e}"] = e
                if is_cjs:
                    export_map[e] = e

    # Named export lists `export { getRequest, postRequestForm as postForm }`
    for em in _TS_EXPORT_LIST_RE.finditer(clean_txt):
        for part in em.group(1).split(","):
            p = part.strip()
            if not p:
                continue
            if " as " in p:
                orig, ex = [x.strip() for x in p.split(" as ", 1)]
                if orig and ex:
                    export_map[ex] = orig
            elif re.fullmatch(r"[A-Za-z_$][\w$]*", p):
                export_map[p] = p
    for cm_ex in _TS_CJS_EXPORT_PROP_RE.finditer(clean_txt):
        export_map[cm_ex.group(1)] = cm_ex.group(2)
        export_map[f"default.{cm_ex.group(1)}"] = cm_ex.group(2)
    for dm_new in _TS_EXPORT_DEFAULT_NEW_RE.finditer(clean_txt):
        cls_nm = dm_new.group(1)
        for mnm in class_methods.get(cls_nm, ()):
            export_map[f"default.{mnm}"] = f"{cls_nm}.{mnm}"
    for dm_id in _TS_EXPORT_DEFAULT_ID_RE.finditer(clean_txt):
        ident = dm_id.group(1)
        if ident in fn_defs:
            export_map["default"] = ident
        else:
            # Handle `const http = new Http(); export default http;`
            inst_m = re.search(rf"\b(?:const|let|var)\s+{re.escape(ident)}\s*=\s*new\s+([A-Za-z_$][\w$]*)\s*\(", clean_txt)
            if inst_m:
                cls_nm = inst_m.group(1)
                for mnm in class_methods.get(cls_nm, ()):
                    export_map[f"default.{mnm}"] = f"{cls_nm}.{mnm}"

    # Base case: direct HTTP sink wrappers
    local_helpers: dict[str, dict[str, Any]] = {}
    local_fn_keys = set(fn_defs.keys())
    for fkey, (params, body) in fn_defs.items():
        spec = _infer_direct_http_helper_spec(fkey, params, body, local_fn_names=local_fn_keys)
        if spec:
            local_helpers[fkey] = spec

    # Transitive delegation (up to 3 hops, e.g. `postRequestForm -> request -> uni.request`)
    for _ in range(3):
        progressed = False
        for fkey, (params, body) in fn_defs.items():
            if fkey in local_helpers:
                continue
            cls_pfx = (fkey.split(".", 1)[0] + ".") if "." in fkey else ""
            spec = _infer_delegating_http_helper_spec(params, body, local_helpers, cls_prefix=cls_pfx)
            if spec:
                local_helpers[fkey] = spec
                progressed = True
        if not progressed:
            break

    exported_helpers: dict[str, dict[str, Any]] = {}
    for exp_key, loc_key in export_map.items():
        if loc_key in local_helpers:
            exported_helpers[exp_key] = local_helpers[loc_key]
    plain_local = {k: v for k, v in local_helpers.items() if "." not in k and not k.startswith("__")}
    return plain_local, exported_helpers


def _normalize_profile_http_helpers(raw_cfg: Any) -> dict[str, dict[str, Any]]:
    """Normalize user-configured `frontendRequestHelpers` profile map into helper specs."""
    if not isinstance(raw_cfg, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw_cfg.items():
        name = str(k or "").strip()
        if not name:
            continue
        if isinstance(v, str):
            vb = v.strip().upper()
            out[name] = {"verb": vb if vb in _HTTP_VERBS_SET else "ANY", "urlParamIdx": 0}
        elif isinstance(v, dict):
            vb = str(v.get("method") or v.get("verb") or "ANY").strip().upper()
            spec: dict[str, Any] = {"verb": vb if vb in _HTTP_VERBS_SET else "ANY"}
            if v.get("objectArg") is True:
                spec["objectParamIdx"] = 0
            elif isinstance(v.get("objectArg"), int):
                spec["objectParamIdx"] = int(v["objectArg"])
            elif isinstance(v.get("objectParamIdx"), int):
                spec["objectParamIdx"] = int(v["objectParamIdx"])
            else:
                spec["urlParamIdx"] = int(v.get("urlArg", v.get("urlParamIdx", 0)))
            if isinstance(v.get("methodArg"), int):
                spec["methodParamIdx"] = int(v["methodArg"])
            elif isinstance(v.get("methodParamIdx"), int):
                spec["methodParamIdx"] = int(v["methodParamIdx"])
            out[name] = spec
    return out


def _extract_ts_candidate_helper_calls(
    clean_txt: str,
    method_spans: list[dict[str, Any]],
    candidate_names: set[str],
    extra_helper_names: set[str] | None = None,
    scalar_consts: dict[str, int | float | bool | str] | None = None,
    obj_consts: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Capture candidate calls to imported/local/configured HTTP helper functions for Pass-2 resolution."""
    all_roots: set[str] = {n for n in candidate_names if n and re.fullmatch(r"[A-Za-z_$][\w$]*", n)}
    extra_exact: set[str] = set()
    for eh in (extra_helper_names or ()):
        eh_s = eh.strip()
        if not eh_s:
            continue
        extra_exact.add(eh_s)
        root_tok = eh_s.split(".", 1)[0]
        if root_tok and re.fullmatch(r"[A-Za-z_$][\w$]*", root_tok):
            all_roots.add(root_tok)
    if not all_roots:
        return []

    # Build enclosing function signature maps & line index
    fn_sigs: dict[str, list[str]] = {}
    fn_ret_sigs: dict[str, list[str]] = {}
    for fm in _TS_EXPORT_FN_DECL_RE.finditer(clean_txt):
        fname = fm.group(1) or fm.group(4)
        fparams = fm.group(2) if fm.group(1) else (fm.group(6) or "")
        fret = fm.group(3) if fm.group(1) else (fm.group(7) or fm.group(5) or "")
        if fname:
            fn_sigs[fname] = unwrap_dto_type_names(fparams) + unwrap_dto_type_names(fret)
            fn_ret_sigs[fname] = unwrap_dto_type_names(fret)
    line_starts = [0]
    for idx_nl, ch_nl in enumerate(clean_txt):
        if ch_nl == "\n":
            line_starts.append(idx_nl + 1)

    def _line_at(offset: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if line_starts[mid] <= offset:
                lo = mid + 1
            else:
                hi = mid - 1
        return hi + 1

    alt = "|".join(re.escape(r) for r in sorted(all_roots, key=len, reverse=True))
    call_re = re.compile(rf"(?:\bthis\s*\.\s*)?(?<![A-Za-z0-9_$])({alt})(?:\s*\.\s*([A-Za-z_$][\w$]*))?\s*(?=<|\()")
    out: list[dict[str, Any]] = []
    for cm in call_re.finditer(clean_txt):
        pre = clean_txt[max(0, cm.start() - 28) : cm.start()]
        if re.search(r"\b(?:function|class|new|interface|type|import|export)\s+$", pre):
            continue
        if pre.rstrip().endswith(".") and not re.search(r"\b(?:this|window|globalThis)\s*\.\s*$", pre):
            continue
        root_nm = cm.group(1)
        prop_nm = cm.group(2) or ""
        callee = f"{root_nm}.{prop_nm}" if prop_nm else root_nm
        pos = cm.end()
        while pos < len(clean_txt) and clean_txt[pos].isspace():
            pos += 1
        gen_str = ""
        if pos < len(clean_txt) and clean_txt[pos] == "<":
            gen_str, pos = _skip_balanced_angles(clean_txt, pos)
            while pos < len(clean_txt) and clean_txt[pos].isspace():
                pos += 1
        if pos >= len(clean_txt) or clean_txt[pos] != "(":
            continue
        args_str, _ = _read_balanced_parens(clean_txt, pos)
        if not args_str.strip():
            continue
        # Quick relevance gate: must carry a string/template/object/const capable of resolving to an API path
        if not any(ch in args_str for ch in ("/", "{", "'", '"', "`")) and not _CONST_LIKE_REF_RE.search(args_str):
            continue
        cargs = [a.strip()[:260] for a in _split_top_level_ts(args_str, ",")[:4]]
        if not cargs:
            continue
        # Keep only calls where arg0..1 has a `/` literal, object `{ url`, or identifier/const ref
        if not any(
            ("/" in a) or ("url" in a and a.startswith("{")) or re.fullmatch(r"[A-Za-z_$][\w$.]*", a)
            for a in cargs[:2]
        ):
            continue
        ln_no = _line_at(cm.start())
        enclosing_fn = ""
        for sp in method_spans:
            if sp["startLine"] <= ln_no <= sp["endLine"]:
                enclosing_fn = sp["name"]
                break
        gen_dtos = unwrap_dto_type_names(gen_str)
        first_gen_arg = _split_top_level_ts(gen_str[1:-1], ",")[0] if (len(gen_str) >= 2 and gen_str.startswith("<") and gen_str.endswith(">")) else gen_str
        resp_dtos = unwrap_dto_type_names(first_gen_arg)
        if enclosing_fn and enclosing_fn in fn_ret_sigs:
            for rdt in fn_ret_sigs[enclosing_fn]:
                if rdt not in resp_dtos:
                    resp_dtos.append(rdt)
        dtos = list(gen_dtos)
        if enclosing_fn and enclosing_fn in fn_sigs:
            for dt in fn_sigs[enclosing_fn]:
                if dt not in dtos:
                    dtos.append(dt)
        rec: dict[str, Any] = {"callee": callee, "args": cargs, "line": ln_no}
        if enclosing_fn:
            rec["fnName"] = enclosing_fn
        if dtos:
            rec["dtoTypes"] = dtos[:6]
        if resp_dtos:
            rec["responseDtoTypes"] = resp_dtos[:6]
        bp_h, raw_bp_h = _collect_http_call_bound_exprs(
            args_str, scalar_consts or {}, obj_consts or {}, enclosing_fn, ln_no
        )
        if bp_h:
            rec["boundParams"] = bp_h
        if raw_bp_h:
            rec["rawBoundExprs"] = raw_bp_h
        out.append(rec)
    return out


def _extract_ts_fe_api_obj_calls(
    clean_txt: str,
    method_spans: list[dict[str, Any]],
    target_fn_names: set[str],
    scalar_consts: dict[str, int | float | bool | str],
    obj_consts: dict[str, str],
) -> list[dict[str, Any]]:
    """Capture calls like `listOrders({ status: 3 })` or `listOrders(FILTER_OBJ)` for exported fe_api wrappers."""
    if not target_fn_names:
        return []
    line_starts = [0]
    for idx_nl, ch_nl in enumerate(clean_txt):
        if ch_nl == "\n":
            line_starts.append(idx_nl + 1)

    def _line_at(offset: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if line_starts[mid] <= offset:
                lo = mid + 1
            else:
                hi = mid - 1
        return hi + 1

    valid_names = sorted((n for n in target_fn_names if n and re.fullmatch(r"[A-Za-z_$][\w$]*", n)), key=len, reverse=True)
    if not valid_names:
        return []
    alt = "|".join(re.escape(n) for n in valid_names)
    call_re = re.compile(rf"(?<![.\w$])({alt})\s*\(")
    out: list[dict[str, Any]] = []
    for cm in call_re.finditer(clean_txt):
        pre = clean_txt[max(0, cm.start() - 28) : cm.start()]
        if re.search(r"\b(?:function|class|new|interface|type|import|export)\s+$", pre):
            continue
        callee = cm.group(1)
        args_str, _ = _read_balanced_parens(clean_txt, cm.end() - 1)
        if not args_str.strip():
            continue
        cargs = [a.strip() for a in _split_top_level_ts(args_str, ",")[:3]]
        if not cargs:
            continue
        # Only inspect object literals or known top-level object literal variables passed in arg 0 or arg 1
        obj_cand = ""
        obj_ref = ""
        for a in cargs[:2]:
            if a.startswith("{"):
                obj_cand = a
                break
            if re.fullmatch(r"[A-Za-z_$][\w$]*", a):
                if a in obj_consts:
                    obj_cand = obj_consts[a]
                    break
                obj_ref = a
        if not obj_cand and not obj_ref:
            continue
        ln_no = _line_at(cm.start())
        enclosing_fn = ""
        for sp in method_spans:
            if sp["startLine"] <= ln_no <= sp["endLine"]:
                enclosing_fn = sp["name"]
                break
        bp_list: list[dict[str, Any]] = []
        raw_exprs: list[dict[str, Any]] = []
        if obj_cand:
            bp_list = _extract_bound_params_from_obj(
                obj_cand, scalar_consts, enclosing_fn or callee, ln_no, raw_exprs_out=raw_exprs
            )
        elif obj_ref:
            raw_exprs.append({"field": "*", "objRef": obj_ref, "line": ln_no, "fnName": enclosing_fn or callee})
        if bp_list or raw_exprs:
            rec: dict[str, Any] = {"callee": callee, "fnName": enclosing_fn or callee, "line": ln_no}
            if bp_list:
                rec["boundParams"] = bp_list
            if raw_exprs:
                rec["rawBoundExprs"] = raw_exprs
            out.append(rec)
            if len(out) >= 40:
                break
    return out


def _extract_uni_navigations(clean_txt: str, rel: str, url_consts: dict[str, str]) -> list[str]:
    """Extract normalized page routes navigated to via `uni.navigateTo` / `redirectTo` / `reLaunch` / `switchTab`."""
    navs: list[str] = []
    seen_nav: set[str] = set()
    rel_parent = Path(rel).parent.as_posix()
    for nm in _UNI_NAV_CALL_RE.finditer(clean_txt):
        obody, _ = _read_balanced_braces(clean_txt, nm.end() - 1)
        if not obody:
            continue
        u_expr = _extract_ts_obj_prop_expr("{" + obody + "}", "url")
        if not u_expr:
            continue
        resolved = _resolve_fe_url_expr(u_expr, url_consts)
        if not resolved:
            # Handle relative navigation like `'./detail'` or `'../detail/detail?id=' + id`
            m_rel = re.match(r"""^\s*['"`](\.\.?/[^'"`?$]+)""", u_expr)
            if m_rel:
                raw_rel = m_rel.group(1)
                segs_raw = (f"{rel_parent}/{raw_rel}" if rel_parent != "." else raw_rel).split("/")
                norm_s: list[str] = []
                for seg in segs_raw:
                    if seg in ("", "."):
                        continue
                    if seg == "..":
                        if norm_s:
                            norm_s.pop()
                    else:
                        norm_s.append(seg)
                if norm_s:
                    resolved = "/" + "/".join(norm_s)
        if resolved:
            clean_p = re.sub(r"\.(?:vue|nvue|uvue)$", "", resolved.split("?", 1)[0].rstrip("/"))
            if clean_p.startswith("/src/"):
                clean_p = clean_p[4:]
            if clean_p and clean_p not in seen_nav:
                seen_nav.add(clean_p)
                navs.append(clean_p)
    return navs


def resolve_ts_import(importer_rel: str, spec: str, known_files: set[str]) -> str | None:
    s = spec.strip()
    cand_bases: list[str] = []
    if s.startswith("@/") or s.startswith("~/") or (s.startswith("/") and not s.startswith("//")):
        tail = s[2:].lstrip("/") if s.startswith(("@/", "~/")) else s.lstrip("/")
        norm_imp = importer_rel.replace("\\", "/")
        if "/src/" in f"/{norm_imp}":
            prefix = norm_imp.split("/src/", 1)[0] if "/src/" in norm_imp else ""
            if prefix:
                cand_bases.append(f"{prefix}/src/{tail}")
                cand_bases.append(f"{prefix}/{tail}")
            else:
                cand_bases.append(f"src/{tail}")
        cand_bases.append(f"src/{tail}")
        cand_bases.append(tail)
    elif s.startswith("./") or s.startswith("../"):
        parent = Path(importer_rel).parent.as_posix()
        raw = (f"{parent}/{s}" if parent != "." else s).split("/")
        norm: list[str] = []
        for seg in raw:
            if seg in ("", "."):
                continue
            if seg == "..":
                if norm:
                    norm.pop()
            else:
                norm.append(seg)
        cand_bases.append("/".join(norm))
    else:
        return None
    seen_b: set[str] = set()
    for cand_base in cand_bases:
        if not cand_base or cand_base in seen_b:
            continue
        seen_b.add(cand_base)
        for cand in (
            cand_base, f"{cand_base}.ts", f"{cand_base}.tsx", f"{cand_base}.js", f"{cand_base}.jsx",
            f"{cand_base}.vue", f"{cand_base}.nvue", f"{cand_base}.uvue",
            f"{cand_base}/index.ts", f"{cand_base}/index.tsx", f"{cand_base}/index.js", f"{cand_base}/index.jsx",
            f"{cand_base}/index.vue", f"{cand_base}/index.nvue", f"{cand_base}/index.uvue",
        ):
            if cand in known_files:
                return cand
    return None


_TS_ENUM_QUOTED_LIT_RE = re.compile(r"""(['"])([A-Z][A-Z0-9_]{2,48})\1""")


_TS_ENUM_COMPOUND_LIT_RE = re.compile(r"""(['"])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\1""")


_TS_UNQUOTED_KEY_SKIP = frozenset({
    "HTTP", "HTTPS", "JSON", "HTML", "UUID", "CORS", "CSRF", "AUTH", "HOST", "PORT", "PATH",
    "DATA", "CODE", "NAME", "TYPE", "TEXT", "SIZE", "BASE", "TRUE", "FALSE", "NULL", "NONE", "VOID",
})


def _strip_js_comments_preserve_templates(src: str) -> str:
    """Strip JS/TS `//` and `/* */` comments while preserving `'...'`, `\"...\"`, and backtick template literals (incl. `https://...`)."""
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch in ('"', "'", "`"):
            q = ch
            j = i + 1
            while j < n:
                if src[j] == "\\" and j + 1 < n:
                    j += 2
                elif src[j] == q:
                    j += 1
                    break
                else:
                    j += 1
            out.append(src[i:j])
            i = j
            continue
        if ch == "/" and i + 1 < n:
            nxt = src[i + 1]
            if nxt == "/":
                j = src.find("\n", i + 2)
                if j == -1:
                    out.append(" " * (n - i))
                    break
                out.append(" " * (j - i))
                i = j
                continue
            if nxt == "*":
                j = src.find("*/", i + 2)
                seg = src[i : (j + 2 if j != -1 else n)]
                out.append("".join("\n" if c == "\n" else " " for c in seg))
                i = (j + 2) if j != -1 else n
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _skip_ts_type_annotation_to_eq(src: str, pos: int, max_scan: int = 1200) -> int | None:
    """From right after a JS/TS variable name, skip optional balanced `: <type>` and return index right after `=`."""
    n = min(len(src), pos + max_scan)
    i = pos
    while i < n and src[i].isspace():
        i += 1
    if i >= n:
        return None
    if src[i] == ":":
        i += 1
        d_a = d_b = d_p = d_k = 0
        while i < n:
            ch = src[i]
            if ch in ('"', "'", "`"):
                q = ch
                i += 1
                while i < n:
                    if src[i] == "\\" and i + 1 < n:
                        i += 2
                    elif src[i] == q:
                        i += 1
                        break
                    else:
                        i += 1
                continue
            if ch == "=" and d_a == 0 and d_b == 0 and d_p == 0 and d_k == 0:
                if i + 1 < n and src[i + 1] in ("=", ">"):
                    i += 2
                    continue
                return i + 1
            if ch == ";" and d_a == 0 and d_b == 0 and d_p == 0 and d_k == 0:
                return None
            if ch == "<":
                d_a += 1
            elif ch == ">":
                if i > 0 and src[i - 1] == "=":
                    pass  # arrow `=>` inside function type
                else:
                    d_a = max(0, d_a - 1)
            elif ch == "{":
                d_b += 1
            elif ch == "}":
                d_b = max(0, d_b - 1)
            elif ch == "(":
                d_p += 1
            elif ch == ")":
                d_p = max(0, d_p - 1)
            elif ch == "[":
                d_k += 1
            elif ch == "]":
                d_k = max(0, d_k - 1)
            i += 1
        return None
    if src[i] == "=" and not (i + 1 < n and src[i + 1] in ("=", ">")):
        return i + 1
    return None


def _extract_top_level_record_keys(body: str) -> list[str]:
    """Extract depth-0 uppercase keys (quoted `'FOO':` or unquoted `FOO_BAR:`/`PROPOSAL:`) from a JS/TS object literal."""
    keys: list[str] = []
    seen: set[str] = set()
    i, n = 0, len(body)
    d_b = d_p = d_k = 0
    at_entry_start = True
    while i < n:
        ch = body[i]
        if ch.isspace():
            i += 1
            continue
        if d_b == 0 and d_p == 0 and d_k == 0 and at_entry_start:
            if ch in ('"', "'"):
                q = ch
                j = i + 1
                while j < n and body[j] != q:
                    if body[j] == "\\":
                        j += 2
                    else:
                        j += 1
                if j < n:
                    cand = body[i + 1 : j]
                    k = j + 1
                    while k < n and body[k].isspace():
                        k += 1
                    if k < n and body[k] == ":" and re.fullmatch(r"[A-Z][A-Z0-9_]{2,48}", cand):
                        if cand not in seen:
                            seen.add(cand)
                            keys.append(cand)
                        at_entry_start = False
                        i = k + 1
                        continue
            else:
                um = re.match(r"([A-Z][A-Z0-9_]{3,48})\s*:", body[i:])
                if um and um.group(1) not in _TS_UNQUOTED_KEY_SKIP:
                    cand = um.group(1)
                    if cand not in seen:
                        seen.add(cand)
                        keys.append(cand)
                    at_entry_start = False
                    i += um.end()
                    continue
        if ch in ('"', "'", "`"):
            q = ch
            i += 1
            while i < n:
                if body[i] == "\\":
                    i += 2
                elif body[i] == q:
                    i += 1
                    break
                else:
                    i += 1
            at_entry_start = False
            continue
        if ch == "{":
            d_b += 1
            at_entry_start = False
        elif ch == "}":
            d_b = max(0, d_b - 1)
            at_entry_start = False
        elif ch == "(":
            d_p += 1
            at_entry_start = False
        elif ch == ")":
            d_p = max(0, d_p - 1)
            at_entry_start = False
        elif ch == "[":
            d_k += 1
            at_entry_start = False
        elif ch == "]":
            d_k = max(0, d_k - 1)
            at_entry_start = False
        elif ch == "," and d_b == 0 and d_p == 0 and d_k == 0:
            at_entry_start = True
        else:
            at_entry_start = False
        i += 1
    return keys


def _extract_switch_case_literals(body: str) -> list[str]:
    """Extract `case 'CONST':` uppercase literals at depth 0 of a JS/TS switch body."""
    lits: list[str] = []
    seen: set[str] = set()
    i, n = 0, len(body)
    d_b = 0
    while i < n:
        ch = body[i]
        if ch in ('"', "'", "`"):
            q = ch
            i += 1
            while i < n:
                if body[i] == "\\":
                    i += 2
                elif body[i] == q:
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch == "{":
            d_b += 1
            i += 1
            continue
        if ch == "}":
            d_b = max(0, d_b - 1)
            i += 1
            continue
        if d_b == 0 and body.startswith("case", i) and (i == 0 or not (body[i - 1].isalnum() or body[i - 1] == "_")):
            cm = re.match(r"""case\s+(['"])([A-Z][A-Z0-9_]{2,48})\1\s*:""", body[i:])
            if cm:
                val = cm.group(2)
                if val not in seen:
                    seen.add(val)
                    lits.append(val)
                i += cm.end()
                continue
        i += 1
    return lits


def extract_ts_enum_literal_gates(raw_txt: str, rel: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Extract TS/Vue structured enum literal gates (`Set`/`Record`/`switch`/`array`) and compound enum string literals."""
    is_vue = rel.lower().endswith((".vue", ".nvue", ".uvue"))
    if is_vue:
        # Isolate <script> BEFORE stripping JS comments so apostrophes in <template> never swallow <script> comments!
        no_html = _strip_html_comments_keep_newlines(raw_txt)
        raw_script = _vue_script_only_keep_newlines(no_html)
        script_src = _strip_js_comments_preserve_templates(raw_script) if raw_script.strip() else ""
        tpl_only = _vue_template_only_keep_newlines(raw_txt)
        lit_scan_src = f"{script_src}\n{tpl_only}"
    else:
        script_src = _strip_js_comments_preserve_templates(raw_txt)
        lit_scan_src = script_src

    gates: list[dict[str, Any]] = []
    seen_spans: set[tuple[str, int]] = set()
    claimed_set_starts: set[int] = set()

    def _add_gate(kind: str, name: str, pos: int, lits: list[str]) -> None:
        if not lits:
            return
        ln = script_src.count("\n", 0, pos) + 1
        k = (kind, ln)
        if k in seen_spans:
            return
        seen_spans.add(k)
        gates.append({"kind": kind, "name": name, "line": ln, "literals": lits[:60]})

    # 1. Named variable declarations with balanced TS type annotations (`new Set([...])`, flat `[...]`, `Record<...> = { ... }`)
    for dm in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", script_src):
        if len(gates) >= 24:
            break
        vname = dm.group(1)
        eq_end = _skip_ts_type_annotation_to_eq(script_src, dm.end())
        if eq_end is None:
            continue
        j = eq_end
        while j < len(script_src) and script_src[j].isspace():
            j += 1
        if j >= len(script_src):
            continue
        if script_src[j] == "{":
            body, _ = _extract_balanced_delim(script_src, j, "{", "}", support_backtick=True)
            keys = _extract_top_level_record_keys(body)
            if len(keys) >= 2:
                _add_gate("record", vname, dm.start(), keys)
        elif script_src[j] == "[":
            body, _ = _extract_balanced_delim(script_src, j, "[", "]", support_backtick=True)
            if "{" not in body and len(body) <= 4000:
                lits = list(dict.fromkeys(x.group(2) for x in _TS_ENUM_QUOTED_LIT_RE.finditer(body)))
                if lits:
                    _add_gate("array", vname, dm.start(), lits)
        elif script_src.startswith("new", j):
            sm_set = re.match(r"new\s+Set\s*(?:<[^>]{1,160}>)?\s*\(\s*\[", script_src[j:])
            if sm_set:
                claimed_set_starts.add(j)
                body, _ = _extract_balanced_delim(script_src, j + sm_set.end() - 1, "[", "]", support_backtick=True)
                lits = list(dict.fromkeys(x.group(2) for x in _TS_ENUM_QUOTED_LIT_RE.finditer(body)))
                if lits:
                    _add_gate("set", vname, dm.start(), lits)

    # 2. Anonymous `new Set([...])` and inline `['A', 'B'].includes(...)` (never property access `map['A'].includes(...)`)
    if len(gates) < 24:
        for m in re.finditer(r"\bnew\s+Set\s*(?:<[^>]{1,160}>)?\s*\(\s*\[", script_src):
            if m.start() in claimed_set_starts:
                continue
            body, _ = _extract_balanced_delim(script_src, m.end() - 1, "[", "]", support_backtick=True)
            lits = list(dict.fromkeys(x.group(2) for x in _TS_ENUM_QUOTED_LIT_RE.finditer(body)))
            if lits:
                _add_gate("set", "", m.start(), lits)
            if len(gates) >= 24:
                break
    if len(gates) < 24:
        for m in re.finditer(r"(?<![A-Za-z0-9_$\])])\[([^\[\]{}]{3,800})\]\s*\.\s*includes\s*\(", script_src):
            lits = list(dict.fromkeys(x.group(2) for x in _TS_ENUM_QUOTED_LIT_RE.finditer(m.group(1))))
            if lits:
                _add_gate("array", "inline.includes", m.start(), lits)
            if len(gates) >= 24:
                break

    # 3. `switch (...) { case 'A': ... }`
    if len(gates) < 24 and "switch" in script_src:
        for m in re.finditer(r"\bswitch\s*\(", script_src):
            _, after_p = _extract_balanced_delim(script_src, m.end() - 1, "(", ")", support_backtick=True)
            j = after_p
            while j < len(script_src) and script_src[j].isspace():
                j += 1
            if j >= len(script_src) or script_src[j] != "{":
                continue
            body, _ = _extract_balanced_delim(script_src, j, "{", "}", support_backtick=True)
            lits = _extract_switch_case_literals(body)
            if lits:
                _add_gate("switch", "switch", m.start(), lits)
            if len(gates) >= 24:
                break

    file_lits = sorted({
        m.group(2) for m in _TS_ENUM_COMPOUND_LIT_RE.finditer(lit_scan_src)
        if len(m.group(2)) >= 6
    })[:80]
    return gates[:24], file_lits


def analyze_ts_file(
    txt: str,
    rel: str,
    known_files: set[str],
    has_routes: bool = False,
    extra_http_helpers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean = strip_comments_preserve_strings(txt)
    imports: list[str] = []
    imported_symbols: dict[str, set[str]] = collections.defaultdict(set)
    import_bindings: list[dict[str, str]] = []
    reexports: list[dict[str, str]] = []
    for m in _TS_IMPORT_FROM_RE.finditer(clean):
        kw, clause, spec = m.group(1), m.group(2), m.group(3)
        target = resolve_ts_import(rel, spec, known_files)
        if not target or target == rel:
            continue
        imports.append(target)
        raw_clause = clause.strip()
        if kw == "export":
            if raw_clause == "*":
                reexports.append({"target": target, "orig": "*", "exported": "*", "kind": "star"})
                continue
            m_ns_re = re.fullmatch(r"\*\s+as\s+([A-Za-z_$][\w$]*)", raw_clause)
            if m_ns_re:
                reexports.append({"target": target, "orig": "*", "exported": m_ns_re.group(1), "kind": "namespace"})
                continue
        cleaned_clause = re.sub(r"\btype\b", " ", raw_clause)
        # Split `{ ... }` named block vs default/namespace head
        brace_m = re.search(r"\{([^}]*)\}", cleaned_clause)
        head_part = cleaned_clause[: brace_m.start()].strip().rstrip(",").strip() if brace_m else cleaned_clause.strip()
        if head_part:
            if head_part.startswith("* as "):
                alias_nm = head_part[5:].strip()
                if alias_nm:
                    imported_symbols[target].add(alias_nm)
                    if kw == "import":
                        import_bindings.append({"target": target, "orig": "*", "local": alias_nm, "kind": "namespace"})
            elif re.fullmatch(r"[A-Za-z_$][\w$]*", head_part):
                imported_symbols[target].add(head_part)
                if kw == "import":
                    import_bindings.append({"target": target, "orig": "default", "local": head_part, "kind": "default"})
        if brace_m:
            for part in brace_m.group(1).split(","):
                p = part.strip()
                if not p:
                    continue
                if " as " in p:
                    orig, loc = [x.strip() for x in p.split(" as ", 1)]
                    if orig and loc:
                        imported_symbols[target].add(orig)
                        imported_symbols[target].add(loc)
                        if kw == "import":
                            import_bindings.append({"target": target, "orig": orig, "local": loc, "kind": "named"})
                        else:
                            reexports.append({"target": target, "orig": orig, "exported": loc, "kind": "named"})
                elif re.fullmatch(r"[A-Za-z_$][\w$]*", p):
                    imported_symbols[target].add(p)
                    if kw == "import":
                        import_bindings.append({"target": target, "orig": p, "local": p, "kind": "named"})
                    else:
                        reexports.append({"target": target, "orig": p, "exported": p, "kind": "named"})
    for m in _TS_CJS_REQ_DESTRUCT_RE.finditer(clean):
        target = resolve_ts_import(rel, m.group(2), known_files)
        if not target or target == rel:
            continue
        imports.append(target)
        for part in m.group(1).split(","):
            p = part.strip()
            if not p:
                continue
            if ":" in p:
                orig, loc = [x.strip() for x in p.split(":", 1)]
                if re.fullmatch(r"[A-Za-z_$][\w$]*", orig) and re.fullmatch(r"[A-Za-z_$][\w$]*", loc):
                    imported_symbols[target].add(orig)
                    imported_symbols[target].add(loc)
                    import_bindings.append({"target": target, "orig": orig, "local": loc, "kind": "named"})
            elif re.fullmatch(r"[A-Za-z_$][\w$]*", p):
                imported_symbols[target].add(p)
                import_bindings.append({"target": target, "orig": p, "local": p, "kind": "named"})
    for m in _TS_CJS_REQ_DEFAULT_RE.finditer(clean):
        loc, spec = m.group(1), m.group(2)
        target = resolve_ts_import(rel, spec, known_files)
        if not target or target == rel:
            continue
        imports.append(target)
        imported_symbols[target].add(loc)
        import_bindings.append({"target": target, "orig": "default", "local": loc, "kind": "default"})
    for rx in (_TS_SIDE_EFFECT_IMPORT_RE, _TS_DYN_IMPORT_RE, _TS_CJS_REQ_BARE_RE):
        for m in rx.finditer(clean):
            target = resolve_ts_import(rel, m.group(1), known_files)
            if target and target != rel:
                imports.append(target)
    tables = [m.lower() for m in _TS_ENTITY_RE.findall(clean)]
    drizzle_tables: dict[str, set[str]] = {}
    drizzle_var_to_table: dict[str, str] = {}
    for dm in _TS_DRIZZLE_TABLE_RE.finditer(clean):
        var_nm, tbl_nm, body_blk = dm.group(1), dm.group(2).lower(), dm.group(3)
        cols: set[str] = set()
        for cm in _TS_DRIZZLE_COL_RE.finditer(body_blk):
            prop_n, sql_col = cm.group(1), cm.group(2)
            cols.add((sql_col or camel_to_snake(prop_n)).lower())
        drizzle_tables[tbl_nm] = cols
        drizzle_var_to_table[var_nm] = tbl_nm
        if tbl_nm not in tables:
            tables.append(tbl_nm)

    prisma_writes = [camel_to_snake(m) for m in _TS_PRISMA_WRITE_RE.findall(clean)]
    prisma_reads = [camel_to_snake(m) for m in _TS_PRISMA_READ_RE.findall(clean)]
    drizzle_write_vars = [m for m in _TS_DRIZZLE_WRITE_RE.findall(clean) if m not in ("db", "tx", "this")]
    drizzle_read_vars = [m for m in _TS_DRIZZLE_READ_RE.findall(clean) if m not in ("db", "tx", "this")]
    has_repo_writes = bool(_TS_REPO_WRITE_RE.search(clean))

    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    brace_owners: set[str] = set()
    type_aliases: list[dict[str, Any]] = []
    low_rel = f"/{rel.lower()}"
    for bm in _TS_ANY_INTERFACE_RE.finditer(clean):
        decl_kw, owner_nm, ext_clause, body_blk = bm.group(1), bm.group(2), (bm.group(3) or "").strip(), bm.group(4)
        brace_owners.add(owner_nm)
        for f_entry_ts in _extract_ts_fields_from_brace_body(body_blk, owner_nm):
            key_f = f"{owner_nm}.{f_entry_ts['name']}"
            if key_f not in seen:
                seen.add(key_f)
                fields.append(f_entry_ts)
        if decl_kw == "interface" and ext_clause:
            ext_terms: list[dict[str, Any]] = []
            for ext_part in _split_top_level_ts(ext_clause, ","):
                ext_terms.extend(_parse_ts_type_expr_terms(ext_part, owner_nm))
            if ext_terms:
                type_aliases.append({
                    "name": owner_nm,
                    "kind": "extends",
                    "terms": ext_terms,
                })
    for tm in _TS_TYPE_ALIAS_HEAD_RE.finditer(clean):
        alias_nm = tm.group(1)
        rhs_expr = _read_ts_type_rhs(clean, tm.end())
        if not rhs_expr:
            continue
        # Plain `{ ... }` without intersection `&` was already extracted by `_TS_ANY_INTERFACE_RE`
        if alias_nm in brace_owners and "&" not in rhs_expr and not _TS_UTILITY_CALL_RE.match(rhs_expr):
            continue
        terms = _parse_ts_type_expr_terms(rhs_expr, alias_nm)
        if terms:
            type_aliases.append({"name": alias_nm, "kind": "alias", "terms": terms})
    for zm in _TS_ZOD_OBJECT_RE.finditer(clean):
        owner_nm = zm.group(1)
        for z_entry in _split_ts_interface_members(zm.group(2)):
            pm = _TS_PROP_RE.match(z_entry)
            if not pm:
                continue
            fn = pm.group(1)
            key_f = f"{owner_nm}.{fn}"
            if key_f not in seen:
                seen.add(key_f)
                fields.append({"name": fn, "column": camel_to_snake(fn), "persisted": True, "type": "zod", "owner": owner_nm})
    for tbl_nm, cols in drizzle_tables.items():
        for col in sorted(cols):
            prop_c = snake_to_camel(col)
            if prop_c not in seen:
                seen.add(prop_c)
                fields.append({"name": prop_c, "column": col, "persisted": True, "type": "drizzle"})

    # Frontend global store definitions (Pinia / Zustand / Redux Toolkit)
    stores_defined: list[dict[str, str]] = []
    seen_stores: set[str] = set()
    for pm in _TS_PINIA_STORE_RE.finditer(clean):
        hook_nm, sid = pm.group(1) or "", pm.group(2).strip()
        if not hook_nm:
            hook_nm = "use" + "".join(w.capitalize() for w in re.split(r"[-_]", sid) if w) + "Store"
        if sid and sid not in seen_stores:
            seen_stores.add(sid)
            stores_defined.append({"id": sid, "hook": hook_nm, "framework": "pinia"})
    for zm in _TS_ZUSTAND_STORE_RE.finditer(clean):
        hook_nm, core = zm.group(1), camel_to_snake(zm.group(2)).replace("_", "-")
        sid = core or hook_nm
        if sid not in seen_stores:
            seen_stores.add(sid)
            stores_defined.append({"id": sid, "hook": hook_nm, "framework": "zustand"})
    for rm in _TS_REDUX_SLICE_RE.finditer(clean):
        sid = rm.group(1).strip()
        if sid and sid not in seen_stores:
            seen_stores.add(sid)
            stores_defined.append({"id": sid, "hook": f"{sid}Slice", "framework": "redux"})

    # Store hook calls & write/read classification
    used_store_hooks: dict[str, bool] = {}  # hook_name -> is_write
    has_generic_store_mut = bool(_TS_STORE_MUTATION_RE.search(clean))
    for um in _TS_USE_STORE_CALL_RE.finditer(clean):
        var_nm, hook_nm = um.group(1) or "", um.group(2)
        is_w = has_generic_store_mut
        if not is_w and var_nm:
            if re.search(
                rf"\b{re.escape(var_nm)}\s*\.\s*(?:(?:set|add|update|remove|delete|clear|reset|toggle|push|splice|increment|decrement|apply|submit|save|mutate|patch)[A-Za-z0-9_]*\s*\(|[a-zA-Z_]\w*\s*=(?!=))",
                clean,
            ):
                is_w = True
        used_store_hooks[hook_nm] = used_store_hooks.get(hook_nm, False) or is_w

    role = (
        "controller" if has_routes else
        "fe_store" if (stores_defined or any(seg in low_rel for seg in ("/store/", "/stores/"))) and not rel.endswith((".vue", ".nvue", ".uvue")) else
        "fe_view" if rel.endswith((".vue", ".nvue", ".uvue", ".tsx", ".jsx")) else
        "entity" if (tables or rel.endswith(".entity.ts")) else
        "vo" if any(x in low_rel for x in (".dto.ts", "/dto/", "/vo/", ".schema.ts", "/schemas/")) else
        "fe_api" if "/api/" in low_rel else
        "service" if rel.endswith(".service.ts") else "ts_module"
    )
    ts_ch = extract_ts_methods_and_channels(clean, is_backend_controller=has_routes)
    ast_ts = enrich_ts_with_ast(txt, Path(rel).suffix.lower())
    if ast_ts is not None and ast_ts["methodSpans"]:
        ts_ch["methodSpans"] = ast_ts["methodSpans"]
        ts_ch["functions"] = ast_ts["functions"]
        for fn_k, syms in ast_ts["functionCalls"].items():
            ts_ch["functionCalls"][fn_k] = sorted(set(ts_ch["functionCalls"].get(fn_k, ())) | set(syms))

    # Singleton stateful Vue/React composables (`createGlobalState`, module-level `ref`/`reactive` + `export function useXxx`) & Jotai/Valtio atoms
    singleton_stores_defined: list[dict[str, str]] = []
    seen_singleton_ids: set[str] = set(seen_stores)
    for scm in _TS_SHARED_COMPOSABLE_DEF_RE.finditer(clean):
        hook_nm, core_raw = scm.group(1), scm.group(2)
        sid = camel_to_snake(core_raw).replace("_", "-") or hook_nm
        if sid not in seen_singleton_ids:
            seen_singleton_ids.add(sid)
            singleton_stores_defined.append({"id": sid, "hook": hook_nm, "framework": "composable"})
    if not rel.endswith((".vue", ".nvue", ".uvue", ".tsx", ".jsx")) and _TS_MODULE_REACTIVE_STATE_RE.search(ts_ch["moduleTopLevelText"]):
        for ecm in _TS_EXPORTED_COMPOSABLE_FN_RE.finditer(clean):
            hook_nm = ecm.group(1) or ecm.group(3) or ""
            core_raw = ecm.group(2) or ecm.group(4) or ""
            if not hook_nm or hook_nm.endswith("Store"):
                continue
            sid = camel_to_snake(core_raw).replace("_", "-") or hook_nm
            if sid not in seen_singleton_ids:
                seen_singleton_ids.add(sid)
                singleton_stores_defined.append({"id": sid, "hook": hook_nm, "framework": "composable"})
    for atm in _TS_ATOMIC_STORE_DEF_RE.finditer(clean):
        atom_nm = atm.group(1)
        if atom_nm not in seen_singleton_ids:
            seen_singleton_ids.add(atom_nm)
            singleton_stores_defined.append({"id": atom_nm, "hook": atom_nm, "framework": "atomic"})

    # Composable & Atomic store usage classification (only wired later if hook matches a defined store/singleton)
    used_composable_hooks: dict[str, bool] = {}
    mut_verb_re = re.compile(
        r"^(?:set|add|update|remove|delete|clear|reset|toggle|push|splice|increment|decrement|apply|submit|save|mutate|patch|login|logout|refresh|revoke)[A-Z0-9_]|^(?:set|add|update|remove|delete|clear|reset|toggle|save|mutate|patch|login|logout)$"
    )
    for cm in _TS_USE_COMPOSABLE_CALL_RE.finditer(clean):
        lhs, hook_nm = (cm.group(1) or "").strip(), cm.group(2)
        if hook_nm.endswith("Store"):
            continue
        is_cw = False
        if lhs.startswith("{") and lhs.endswith("}"):
            bound_syms = [
                p.split(":")[-1].split("=")[0].strip()
                for p in lhs[1:-1].split(",")
                if p.strip() and not p.strip().startswith("...")
            ]
            for bsym in bound_syms:
                if not bsym:
                    continue
                if mut_verb_re.search(bsym) and re.search(rf"\b{re.escape(bsym)}\s*\(", clean):
                    is_cw = True
                    break
                if re.search(rf"\b{re.escape(bsym)}\s*\.\s*value\s*=(?!=)", clean):
                    is_cw = True
                    break
        elif lhs:
            if re.search(
                rf"\b{re.escape(lhs)}\s*\.\s*(?:(?:set|add|update|remove|delete|clear|reset|toggle|push|splice|increment|decrement|apply|submit|save|mutate|patch|login|logout)[A-Za-z0-9_]*\s*\(|[a-zA-Z_]\w*\s*(?:\.\s*value\s*)?=(?!=))",
                clean,
            ):
                is_cw = True
        used_composable_hooks[hook_nm] = used_composable_hooks.get(hook_nm, False) or is_cw

    for jm in _TS_JOTAI_ATOM_CALL_RE.finditer(clean):
        lhs, jhook, atom_nm = (jm.group(1) or "").strip(), jm.group(2), jm.group(3)
        is_aw = jhook == "useSetAtom"
        if jhook == "useAtom" and lhs.startswith("[") and "," in lhs:
            setter = lhs.strip("[]").split(",", 1)[1].strip()
            if setter and re.search(rf"\b{re.escape(setter)}\s*\(", clean):
                is_aw = True
        used_composable_hooks[atom_nm] = used_composable_hooks.get(atom_nm, False) or is_aw

    imp_local_names = {b["local"] for b in import_bindings if b.get("local")}
    local_http_helpers: dict[str, dict[str, Any]] = {}
    exported_http_helpers: dict[str, dict[str, Any]] = {}
    pending_helper_calls: list[dict[str, Any]] = []
    fe_api_obj_calls: list[dict[str, Any]] = []
    navigations: list[str] = []
    if has_routes:
        http_calls, http_stats = [], {
            "unresolvedHttpCalls": 0, "customFactoryCalls": 0,
            "exportedUrlConsts": {}, "localUrlConsts": {},
            "exportedScalarConsts": {}, "localScalarConsts": {},
            "exportedObjConsts": {}, "localObjConsts": {}, "exportedFnNames": [],
            "pendingConstExprs": [], "pendingHttpCalls": [],
        }
    else:
        http_calls, http_stats = extract_ts_http_calls_with_stats(clean, ts_ch["methodSpans"], imported_names=imp_local_names)
        local_http_helpers, exported_http_helpers = _extract_ts_http_helpers(clean)
        norm_extra_h = _normalize_profile_http_helpers(extra_http_helpers)
        pending_helper_calls = _extract_ts_candidate_helper_calls(
            clean, ts_ch["methodSpans"],
            imp_local_names | set(local_http_helpers.keys()),
            extra_helper_names=set(norm_extra_h.keys()),
            scalar_consts=http_stats.get("localScalarConsts") or {},
            obj_consts=http_stats.get("localObjConsts") or {},
        )
        fe_api_obj_calls = _extract_ts_fe_api_obj_calls(
            clean, ts_ch["methodSpans"],
            imp_local_names | set(http_stats.get("exportedFnNames") or ()),
            http_stats.get("localScalarConsts") or {},
            http_stats.get("localObjConsts") or {},
        )
        navigations = _extract_uni_navigations(clean, rel, http_stats.get("localUrlConsts") or {})
    if not has_routes and http_calls and role == "ts_module":
        role = "fe_api"
    is_api_mod = _looks_like_ts_api_module(
        clean, rel, has_routes, len(http_calls),
        http_stats["unresolvedHttpCalls"], http_stats["customFactoryCalls"],
    )
    api_telemetry: dict[str, Any] | None = None
    if is_api_mod or http_calls or http_stats["unresolvedHttpCalls"] or http_stats["customFactoryCalls"]:
        api_telemetry = {
            "isApiModule": is_api_mod,
            "extractedCalls": len(http_calls),
            "unresolvedCalls": http_stats["unresolvedHttpCalls"],
            "customFactoryCalls": http_stats["customFactoryCalls"],
        }
    ui_fields = extract_ui_field_refs(txt, clean, rel) if not has_routes else []
    ui_field_groups = extract_ui_field_groups(txt, clean, rel) if not has_routes else {}
    ui_authority_signals = extract_ui_authority_signals(txt, clean, rel) if not has_routes else None
    teleport_static_zindex = extract_vue_teleport_static_zindex(txt, clean, rel) if not has_routes else []
    sequential_writes = extract_ts_sequential_writes(clean, ts_ch["methodSpans"], imported_symbols) if not has_routes else []
    enum_literal_gates, enum_string_literals = extract_ts_enum_literal_gates(txt, rel) if not has_routes else ([], [])

    out_ts: dict[str, Any] = {
        "file": rel,
        "role": role,
        "imports": sorted(set(imports)),
        "importedSymbols": {k: sorted(v) for k, v in imported_symbols.items()},
        "httpCalls": http_calls,
        "apiTelemetry": api_telemetry,
        "uiFields": ui_fields,
        "uiFieldGroups": ui_field_groups,
        "tables": tables,
        "drizzleTables": drizzle_tables,
        "drizzleVarToTable": drizzle_var_to_table,
        "drizzleWriteVars": drizzle_write_vars,
        "drizzleReadVars": drizzle_read_vars,
        "prismaWriteModels": prisma_writes,
        "prismaReadModels": prisma_reads,
        "hasRepoWrites": has_repo_writes,
        "fields": fields[:240],
        "storesDefined": stores_defined,
        "singletonStoresDefined": singleton_stores_defined,
        "usedStoreHooks": used_store_hooks,
        "usedComposableHooks": used_composable_hooks,
        "hasGenericStoreMutation": has_generic_store_mut,
        "functions": ts_ch["functions"],
        "methodSpans": ts_ch["methodSpans"],
        "functionCalls": ts_ch["functionCalls"],
        "eventsPub": ts_ch["eventsPub"],
        "eventsSub": ts_ch["eventsSub"],
        "cachesRead": ts_ch["cachesRead"],
        "cachesWrite": ts_ch.get("cachesWrite", []),
        "cachesEvict": ts_ch["cachesEvict"],
        "permsCheck": ts_ch["permsCheck"],
        "permsGuard": ts_ch["permsGuard"],
        "configsRead": ts_ch["configsRead"],
    }
    if import_bindings:
        out_ts["importBindings"] = import_bindings
    if reexports:
        out_ts["reexports"] = reexports
    if type_aliases:
        out_ts["typeAliases"] = type_aliases
    if http_stats.get("exportedUrlConsts"):
        out_ts["exportedUrlConsts"] = http_stats["exportedUrlConsts"]
    if http_stats.get("localUrlConsts"):
        out_ts["localUrlConsts"] = http_stats["localUrlConsts"]
    if http_stats.get("exportedScalarConsts"):
        out_ts["exportedScalarConsts"] = http_stats["exportedScalarConsts"]
    if http_stats.get("localScalarConsts"):
        out_ts["localScalarConsts"] = http_stats["localScalarConsts"]
    if http_stats.get("exportedObjConsts"):
        out_ts["exportedObjConsts"] = http_stats["exportedObjConsts"]
    if http_stats.get("localObjConsts"):
        out_ts["localObjConsts"] = http_stats["localObjConsts"]
    if http_stats.get("exportedFnNames"):
        out_ts["exportedFnNames"] = http_stats["exportedFnNames"]
    if http_stats.get("pendingConstExprs"):
        out_ts["pendingConstExprs"] = http_stats["pendingConstExprs"]
    if http_stats.get("pendingHttpCalls"):
        out_ts["pendingHttpCalls"] = http_stats["pendingHttpCalls"]
    if local_http_helpers:
        out_ts["localHttpHelpers"] = local_http_helpers
    if exported_http_helpers:
        out_ts["exportedHttpHelpers"] = exported_http_helpers
    if pending_helper_calls:
        out_ts["pendingHelperCalls"] = pending_helper_calls
    if fe_api_obj_calls:
        out_ts["feApiObjCalls"] = fe_api_obj_calls
    if navigations:
        out_ts["navigations"] = navigations
    if ui_authority_signals:
        out_ts["uiAuthoritySignals"] = ui_authority_signals
    if teleport_static_zindex:
        out_ts["teleportStaticZIndex"] = teleport_static_zindex
    if sequential_writes:
        out_ts["sequentialWriteChains"] = sequential_writes
    if enum_literal_gates:
        out_ts["enumLiteralGates"] = enum_literal_gates
    if enum_string_literals:
        out_ts["enumStringLiterals"] = enum_string_literals
    return out_ts


def resolve_ts_cross_file_consts_and_types(
    ts_entries: list[tuple[str, str, str, dict[str, Any]]],
    strip_pfxs: list[str],
    normalize_url_fn: Any,
    extra_http_helpers: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Pass-2 cross-file resolver for one TS/Vue repo: resolves imported URL constants, exported HTTP wrapper helpers (e.g. uni.request wrappers), and TS utility types (`Omit`/`Pick`/`Partial`/`Required`/`Readonly`/`&`/`extends`)."""
    if not ts_entries:
        return []
    by_rel: dict[str, tuple[str, str, dict[str, Any]]] = {
        rel: (nid, repo_al, info) for nid, rel, repo_al, info in ts_entries
    }

    # --- Phase A: Cross-file URL constant propagation (with barrel `export *` / `export { X as Y }` re-exports)
    exp_consts: dict[str, dict[str, str]] = {
        rel: dict(info.get("exportedUrlConsts") or {}) for _, rel, _, info in ts_entries
    }
    loc_consts: dict[str, dict[str, str]] = {
        rel: dict(info.get("localUrlConsts") or {}) for _, rel, _, info in ts_entries
    }

    def _imported_consts_for(info: dict[str, Any]) -> dict[str, str]:
        out_c: dict[str, str] = {}
        for b in (info.get("importBindings") or ()):
            tgt = b.get("target") or ""
            tgt_exp = exp_consts.get(tgt)
            if not tgt_exp:
                continue
            bkind, orig, loc = b.get("kind", "named"), b.get("orig", ""), b.get("local", "")
            if bkind == "namespace" and loc:
                for k, v in tgt_exp.items():
                    out_c[f"{loc}.{k}"] = v
            elif bkind == "named" and orig and loc:
                if orig in tgt_exp:
                    out_c[loc] = tgt_exp[orig]
                pfx = f"{orig}."
                for k, v in tgt_exp.items():
                    if k.startswith(pfx):
                        out_c[f"{loc}.{k[len(pfx):]}"] = v
            elif bkind == "default" and loc:
                if "default" in tgt_exp:
                    out_c[loc] = tgt_exp["default"]
                for k, v in tgt_exp.items():
                    out_c.setdefault(f"{loc}.{k}", v)
        return out_c

    for _ in range(4):
        changed_c = False
        # 1. Propagate barrel re-exports
        for _, rel, _, info in ts_entries:
            cur_e = exp_consts[rel]
            for rx in (info.get("reexports") or ()):
                tgt_e = exp_consts.get(rx.get("target") or "")
                if not tgt_e:
                    continue
                rk = rx.get("kind", "named")
                if rk == "star":
                    for k, v in tgt_e.items():
                        if k not in cur_e:
                            cur_e[k] = v
                            changed_c = True
                elif rk == "namespace":
                    ns_n = rx.get("exported") or ""
                    if ns_n:
                        for k, v in tgt_e.items():
                            nk = f"{ns_n}.{k}"
                            if nk not in cur_e:
                                cur_e[nk] = v
                                changed_c = True
                else:
                    orig, ex_n = rx.get("orig") or "", rx.get("exported") or ""
                    if orig in tgt_e and ex_n not in cur_e:
                        cur_e[ex_n] = tgt_e[orig]
                        changed_c = True
                    pfx = f"{orig}."
                    for k, v in tgt_e.items():
                        if k.startswith(pfx):
                            nk = f"{ex_n}.{k[len(pfx):]}"
                            if nk not in cur_e:
                                cur_e[nk] = v
                                changed_c = True
        # 2. Fold pending const expressions using imported + local consts
        for _, rel, _, info in ts_entries:
            p_exprs = info.get("pendingConstExprs") or ()
            if not p_exprs:
                continue
            merged = _imported_consts_for(info)
            merged.update(loc_consts[rel])
            if not merged:
                continue
            for pe in p_exprs:
                cn, ce, is_e = pe["name"], pe["expr"], bool(pe.get("exported"))
                if cn in loc_consts[rel]:
                    continue
                val = _resolve_fe_url_expr(ce, merged)
                if val:
                    loc_consts[rel][cn] = val
                    merged[cn] = val
                    if is_e:
                        exp_consts[rel][cn] = val
                    changed_c = True
        if not changed_c:
            break

    # 3. Resolve previously unresolved HTTP calls using merged cross-file constants (and dynamic baseUrl folding)
    exp_scalars: dict[str, dict[str, int | float | bool | str]] = {
        rel: dict(info.get("exportedScalarConsts") or {}) for _, rel, _, info in ts_entries
    }
    loc_scalars: dict[str, dict[str, int | float | bool | str]] = {
        rel: dict(info.get("localScalarConsts") or {}) for _, rel, _, info in ts_entries
    }
    exp_objs: dict[str, dict[str, str]] = {
        rel: dict(info.get("exportedObjConsts") or {}) for _, rel, _, info in ts_entries
    }
    loc_objs: dict[str, dict[str, str]] = {
        rel: dict(info.get("localObjConsts") or {}) for _, rel, _, info in ts_entries
    }

    def _imported_map_for(info: dict[str, Any], exp_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
        out_m: dict[str, Any] = {}
        for b in (info.get("importBindings") or ()):
            tgt = b.get("target") or ""
            tgt_exp = exp_map.get(tgt)
            if not tgt_exp:
                continue
            bkind, orig, loc = b.get("kind", "named"), b.get("orig", ""), b.get("local", "")
            if bkind == "namespace" and loc:
                for k, v in tgt_exp.items():
                    out_m[f"{loc}.{k}"] = v
            elif bkind == "named" and orig and loc:
                if orig in tgt_exp:
                    out_m[loc] = tgt_exp[orig]
                pfx = f"{orig}."
                for k, v in tgt_exp.items():
                    if k.startswith(pfx):
                        out_m[f"{loc}.{k[len(pfx):]}"] = v
            elif bkind == "default" and loc:
                if "default" in tgt_exp:
                    out_m[loc] = tgt_exp["default"]
                for k, v in tgt_exp.items():
                    out_m.setdefault(f"{loc}.{k}", v)
        return out_m

    def _finalize_bound_params(
        rec: dict[str, Any],
        m_scalars: dict[str, int | float | bool | str],
        m_objs: dict[str, str],
    ) -> list[dict[str, Any]]:
        bps = list(rec.get("boundParams") or ())
        seen_f = {str(b.get("field") or "") for b in bps}
        for raw_e in (rec.pop("rawBoundExprs", None) or ()):
            if len(bps) >= 16:
                break
            if raw_e.get("objRef"):
                oref = str(raw_e["objRef"])
                if oref in m_objs:
                    for nb in _extract_bound_params_from_obj(
                        m_objs[oref], m_scalars, str(raw_e.get("fnName") or ""), int(raw_e.get("line") or 0)
                    ):
                        if nb["field"] not in seen_f:
                            seen_f.add(nb["field"])
                            bps.append(nb)
                            if len(bps) >= 16:
                                break
            else:
                fld = str(raw_e.get("field") or "")
                if not fld or fld in seen_f or fld.lower() in _PAGINATION_SORT_PARAMS:
                    continue
                ok_v, val_v = _resolve_ts_bound_value(str(raw_e.get("expr") or ""), m_scalars)
                if ok_v:
                    seen_f.add(fld)
                    bps.append({
                        "field": fld,
                        "op": "eq",
                        "value": val_v,
                        "line": int(raw_e.get("line") or 0),
                        "fnName": str(raw_e.get("fnName") or ""),
                    })
        if bps:
            rec["boundParams"] = bps[:16]
        return bps[:16]

    for _, rel, _, info in ts_entries:
        if info.get("httpCalls"):
            m_sc0 = _imported_map_for(info, exp_scalars)
            m_sc0.update(loc_scalars[rel])
            m_ob0 = _imported_map_for(info, exp_objs)
            m_ob0.update(loc_objs[rel])
            for hc0 in info["httpCalls"]:
                if hc0.get("rawBoundExprs"):
                    _finalize_bound_params(hc0, m_sc0, m_ob0)

    resolved_fe_calls: list[dict[str, Any]] = []
    seen_calls_by_node: dict[str, set[tuple[str, str, str]]] = collections.defaultdict(set)
    for nid, _, _, info in ts_entries:
        for hc0 in (info.get("httpCalls") or ()):
            seen_calls_by_node[nid].add((hc0.get("verb", "ANY"), hc0.get("raw", ""), hc0.get("fnName", "")))

    for nid, rel, repo_al, info in ts_entries:
        p_calls = info.get("pendingHttpCalls") or ()
        if not p_calls:
            continue
        merged = _imported_consts_for(info)
        merged.update(loc_consts[rel])
        m_sc = _imported_map_for(info, exp_scalars)
        m_sc.update(loc_scalars[rel])
        m_ob = _imported_map_for(info, exp_objs)
        m_ob.update(loc_objs[rel])
        still_pending: list[dict[str, Any]] = []
        newly_ok = 0
        for pc in p_calls:
            raw_u = _resolve_fe_url_expr(pc["urlExpr"], merged)
            if raw_u:
                ckey = (pc["verb"], raw_u, pc.get("fnName", ""))
                if ckey not in seen_calls_by_node[nid]:
                    seen_calls_by_node[nid].add(ckey)
                    newly_ok += 1
                    bps_pc = _finalize_bound_params(pc, m_sc, m_ob)
                    call_out: dict[str, Any] = {
                        "srcNode": nid,
                        "repo": repo_al,
                        "file": rel,
                        "verb": pc["verb"],
                        "raw": raw_u,
                        "norm": normalize_url_fn(raw_u, strip_pfxs),
                        "fnName": pc.get("fnName", ""),
                        "dtoTypes": pc.get("dtoTypes") or [],
                        "responseDtoTypes": pc.get("responseDtoTypes") or [],
                    }
                    if bps_pc:
                        call_out["boundParams"] = bps_pc
                    resolved_fe_calls.append(call_out)
            else:
                still_pending.append(pc)
        if newly_ok > 0:
            info["pendingHttpCalls"] = still_pending
            if info.get("role") in ("ts_module", "fe_module"):
                info["role"] = "fe_api"
            tel = dict(info.get("apiTelemetry") or {"isApiModule": True, "extractedCalls": 0, "unresolvedCalls": 0, "customFactoryCalls": 0})
            tel["isApiModule"] = True
            tel["extractedCalls"] = int(tel.get("extractedCalls") or 0) + newly_ok
            tel["unresolvedCalls"] = max(0, int(tel.get("unresolvedCalls") or 0) - newly_ok)
            info["apiTelemetry"] = tel

    # --- Phase A2: Cross-file HTTP wrapper helper propagation & call resolution (e.g. common/request.js -> api/order.js)
    norm_extra_helpers = _normalize_profile_http_helpers(extra_http_helpers)
    exp_helpers: dict[str, dict[str, dict[str, Any]]] = {
        rel: dict(info.get("exportedHttpHelpers") or {}) for _, rel, _, info in ts_entries
    }
    for _ in range(4):
        changed_h = False
        for _, rel, _, info in ts_entries:
            cur_h = exp_helpers[rel]
            for rx in (info.get("reexports") or ()):
                tgt_h = exp_helpers.get(rx.get("target") or "")
                if not tgt_h:
                    continue
                rk = rx.get("kind", "named")
                if rk == "star":
                    for k, v in tgt_h.items():
                        if k not in cur_h:
                            cur_h[k] = v
                            changed_h = True
                elif rk == "namespace":
                    ns_n = rx.get("exported") or ""
                    if ns_n:
                        for k, v in tgt_h.items():
                            nk = f"{ns_n}.{k}"
                            if nk not in cur_h:
                                cur_h[nk] = v
                                changed_h = True
                else:
                    orig, ex_n = rx.get("orig") or "", rx.get("exported") or ""
                    if orig in tgt_h and ex_n not in cur_h:
                        cur_h[ex_n] = tgt_h[orig]
                        changed_h = True
                    pfx = f"{orig}."
                    for k, v in tgt_h.items():
                        if k.startswith(pfx):
                            nk = f"{ex_n}.{k[len(pfx):]}"
                            if nk not in cur_h:
                                cur_h[nk] = v
                                changed_h = True
        if not changed_h:
            break

    for nid, rel, repo_al, info in ts_entries:
        cand_calls = info.get("pendingHelperCalls") or ()
        if not cand_calls:
            continue
        avail_h: dict[str, dict[str, Any]] = dict(norm_extra_helpers)
        for b in (info.get("importBindings") or ()):
            tgt = b.get("target") or ""
            tgt_h = exp_helpers.get(tgt)
            if not tgt_h:
                continue
            bkind, orig, loc = b.get("kind", "named"), b.get("orig", ""), b.get("local", "")
            if bkind == "named" and orig and loc:
                if orig in tgt_h:
                    avail_h[loc] = tgt_h[orig]
                pfx = f"{orig}."
                for k, v in tgt_h.items():
                    if k.startswith(pfx):
                        avail_h[f"{loc}.{k[len(pfx):]}"] = v
            elif bkind == "default" and loc:
                if "default" in tgt_h:
                    avail_h[loc] = tgt_h["default"]
                for k, v in tgt_h.items():
                    if k.startswith("default."):
                        avail_h[f"{loc}.{k[8:]}"] = v
                    elif k != "default":
                        avail_h.setdefault(f"{loc}.{k}", v)
            elif bkind == "namespace" and loc:
                for k, v in tgt_h.items():
                    if not k.startswith("default.") and k != "default":
                        avail_h[f"{loc}.{k}"] = v
        for lk, lv in (info.get("localHttpHelpers") or {}).items():
            avail_h.setdefault(lk, lv)
        if not avail_h:
            continue
        merged_c = _imported_consts_for(info)
        merged_c.update(loc_consts[rel])
        m_sc_h = _imported_map_for(info, exp_scalars)
        m_sc_h.update(loc_scalars[rel])
        m_ob_h = _imported_map_for(info, exp_objs)
        m_ob_h.update(loc_objs[rel])
        newly_h = 0
        for hc in cand_calls:
            callee = hc.get("callee") or ""
            spec = avail_h.get(callee)
            if spec is None and "." in callee:
                spec = norm_extra_helpers.get(callee.rsplit(".", 1)[-1])
            if not spec:
                continue
            cargs = hc.get("args") or []
            url_expr = ""
            verb = str(spec.get("verb") or "ANY").upper()
            if spec.get("objectParamIdx") is not None:
                oi = int(spec["objectParamIdx"])
                if oi < len(cargs) and cargs[oi].startswith("{"):
                    url_expr = _extract_ts_obj_prop_expr(cargs[oi], "url")
                    if verb == "ANY":
                        m_e = _extract_ts_obj_prop_expr(cargs[oi], "method")
                        verb = _extract_literal_verb(m_e) or str(spec.get("defaultVerb") or "ANY")
            else:
                ui = int(spec.get("urlParamIdx", 0))
                if ui < len(cargs):
                    url_expr = cargs[ui]
                if verb == "ANY" and spec.get("methodParamIdx") is not None:
                    mi = int(spec["methodParamIdx"])
                    if mi < len(cargs):
                        verb = _extract_literal_verb(cargs[mi]) or str(spec.get("defaultVerb") or "ANY")
                elif verb == "ANY" and spec.get("defaultVerb"):
                    verb = str(spec["defaultVerb"]).upper()
            if not url_expr:
                continue
            raw_u = _resolve_fe_url_expr(url_expr, merged_c)
            if not raw_u:
                continue
            fn_nm = hc.get("fnName", "")
            ckey = (verb, raw_u, fn_nm)
            if ckey in seen_calls_by_node[nid]:
                continue
            seen_calls_by_node[nid].add(ckey)
            newly_h += 1
            bps_h = _finalize_bound_params(hc, m_sc_h, m_ob_h)
            h_call_out: dict[str, Any] = {
                "srcNode": nid,
                "repo": repo_al,
                "file": rel,
                "verb": verb,
                "raw": raw_u,
                "norm": normalize_url_fn(raw_u, strip_pfxs),
                "fnName": fn_nm,
                "dtoTypes": hc.get("dtoTypes") or [],
                "responseDtoTypes": hc.get("responseDtoTypes") or [],
            }
            if bps_h:
                h_call_out["boundParams"] = bps_h
            resolved_fe_calls.append(h_call_out)
        if newly_h > 0:
            if info.get("role") in ("ts_module", "fe_module"):
                info["role"] = "fe_api"
            tel = dict(info.get("apiTelemetry") or {"isApiModule": True, "extractedCalls": 0, "unresolvedCalls": 0, "customFactoryCalls": 0})
            tel["isApiModule"] = True
            tel["extractedCalls"] = int(tel.get("extractedCalls") or 0) + newly_h
            info["apiTelemetry"] = tel

    # --- Phase A3: Resolve top-level object literals passed to exported `fe_api` functions
    exported_fe_api_eps: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for _, rel, _, info in ts_entries:
        exp_fns = set(info.get("exportedFnNames") or ())
        if not exp_fns:
            continue
        for hc0 in (info.get("httpCalls") or ()):
            fn0 = str(hc0.get("fnName") or "")
            if fn0 and fn0 in exp_fns:
                exported_fe_api_eps[(rel, fn0)].append({
                    "verb": hc0.get("verb", "ANY"),
                    "raw": hc0.get("raw", ""),
                    "dtoTypes": hc0.get("dtoTypes") or [],
                    "responseDtoTypes": hc0.get("responseDtoTypes") or [],
                })
    for rc in resolved_fe_calls:
        r_rel = rc.get("file", "")
        r_fn = str(rc.get("fnName") or "")
        if r_rel and r_fn and r_fn in set((by_rel.get(r_rel) or (None, None, {}))[2].get("exportedFnNames") or ()):
            exported_fe_api_eps[(r_rel, r_fn)].append({
                "verb": rc.get("verb", "ANY"),
                "raw": rc.get("raw", ""),
                "dtoTypes": rc.get("dtoTypes") or [],
                "responseDtoTypes": rc.get("responseDtoTypes") or [],
            })
    if exported_fe_api_eps:
        for nid, rel, repo_al, info in ts_entries:
            obj_calls = info.get("feApiObjCalls") or ()
            if not obj_calls:
                continue
            m_sc_o = _imported_map_for(info, exp_scalars)
            m_sc_o.update(loc_scalars[rel])
            m_ob_o = _imported_map_for(info, exp_objs)
            m_ob_o.update(loc_objs[rel])
            imp_map_o: dict[str, tuple[str, str]] = {}
            for b in (info.get("importBindings") or ()):
                if b.get("kind") == "named" and b.get("local") and b.get("orig") and b.get("target"):
                    imp_map_o[b["local"]] = (b["target"], b["orig"])
            for oc in obj_calls:
                callee = str(oc.get("callee") or "")
                tgt_eps = exported_fe_api_eps.get((rel, callee))
                if not tgt_eps and callee in imp_map_o:
                    tgt_eps = exported_fe_api_eps.get(imp_map_o[callee])
                if not tgt_eps:
                    continue
                bps_oc = _finalize_bound_params(dict(oc), m_sc_o, m_ob_o)
                if not bps_oc:
                    continue
                for tep in tgt_eps:
                    raw_u = tep.get("raw") or ""
                    if not raw_u:
                        continue
                    resolved_fe_calls.append({
                        "srcNode": nid,
                        "repo": repo_al,
                        "file": rel,
                        "verb": tep.get("verb", "ANY"),
                        "raw": raw_u,
                        "norm": normalize_url_fn(raw_u, strip_pfxs),
                        "fnName": str(oc.get("fnName") or callee),
                        "dtoTypes": tep.get("dtoTypes") or [],
                        "responseDtoTypes": tep.get("responseDtoTypes") or [],
                        "boundParams": bps_oc,
                    })

    # --- Phase B: Cross-file TS utility type (`Omit`/`Pick`/`Partial`/`Required`/`Readonly`/`&`) & `interface extends` expansion
    types_by_file: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for _, rel, _, info in ts_entries:
        tmap: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for fobj in (info.get("fields") or ()):
            if isinstance(fobj, dict) and fobj.get("owner") and fobj.get("name"):
                tmap[str(fobj["owner"])].append(dict(fobj))
        types_by_file[rel] = dict(tmap)

    def _build_unique_type_map() -> dict[str, list[dict[str, Any]]]:
        counts: dict[str, int] = collections.Counter()
        last_val: dict[str, list[dict[str, Any]]] = {}
        for tmap in types_by_file.values():
            for tnm, fls in tmap.items():
                if fls:
                    counts[tnm] += 1
                    last_val[tnm] = fls
        return {tnm: last_val[tnm] for tnm, c in counts.items() if c == 1}

    def _lookup_type(rel: str, info: dict[str, Any], tname: str, unique_map: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]] | None:
        if tname in types_by_file.get(rel, {}) and types_by_file[rel][tname]:
            return types_by_file[rel][tname]
        for b in (info.get("importBindings") or ()):
            tgt = b.get("target") or ""
            if b.get("kind") == "named" and b.get("local") == tname:
                hit = types_by_file.get(tgt, {}).get(b.get("orig") or "")
                if hit:
                    return hit
        # Also inspect direct imported files even if imported via barrel or type-only wildcard
        for imp_f in (info.get("imports") or ()):
            hit = types_by_file.get(imp_f, {}).get(tname)
            if hit:
                return hit
        return unique_map.get(tname)

    def _eval_terms(
        terms: list[dict[str, Any]],
        rel: str,
        info: dict[str, Any],
        owner_nm: str,
        unique_map: dict[str, list[dict[str, Any]]],
        strict_all_refs: bool = False,
    ) -> list[dict[str, Any]] | None:
        merged_by_name: dict[str, dict[str, Any]] = {}
        resolved_any = False
        for term in terms:
            op = term.get("op")
            if op == "inline":
                for f in (term.get("fields") or ()):
                    nf = dict(f)
                    nf["owner"] = owner_nm
                    merged_by_name[nf["name"]] = nf
                    resolved_any = True
            elif op == "ref":
                base_fls = _lookup_type(rel, info, str(term.get("base") or ""), unique_map)
                if base_fls is None:
                    if strict_all_refs:
                        return None
                    continue
                for f in base_fls:
                    nf = dict(f)
                    nf["owner"] = owner_nm
                    merged_by_name[nf["name"]] = nf
                    resolved_any = True
            elif op in ("omit", "pick", "partial", "required", "readonly"):
                inner_fls = _eval_terms(term.get("inner") or [], rel, info, owner_nm, unique_map, strict_all_refs=True)
                if inner_fls is None:
                    if strict_all_refs:
                        return None
                    continue
                kset = set(term.get("keys") or ())
                for f in inner_fls:
                    fname = f["name"]
                    if op == "omit" and fname in kset:
                        continue
                    if op == "pick" and fname not in kset:
                        continue
                    nf = dict(f)
                    nf["owner"] = owner_nm
                    if op == "partial":
                        nf.pop("required", None)
                    elif op == "required":
                        nf["required"] = True
                    merged_by_name[fname] = nf
                    resolved_any = True
        return list(merged_by_name.values()) if resolved_any else None

    def _field_sig(fls: list[dict[str, Any]]) -> list[tuple[str, bool, tuple[str, ...]]]:
        return [
            (str(f.get("name") or ""), bool(f.get("required")), tuple(f.get("refTypes") or ()))
            for f in fls
        ]

    for _ in range(5):
        changed_t = False
        # Propagate and refresh type re-exports through barrel `index.ts` files
        for _, rel, _, info in ts_entries:
            cur_tm = types_by_file[rel]
            for rx in (info.get("reexports") or ()):
                tgt_tm = types_by_file.get(rx.get("target") or "")
                if not tgt_tm:
                    continue
                if rx.get("kind") == "star":
                    for tnm, fls in tgt_tm.items():
                        if fls and _field_sig(cur_tm.get(tnm) or []) != _field_sig(fls):
                            cur_tm[tnm] = [dict(f) for f in fls]
                            changed_t = True
                elif rx.get("kind") == "named":
                    orig, ex_n = rx.get("orig") or "", rx.get("exported") or ""
                    if orig in tgt_tm and tgt_tm[orig]:
                        re_fls = [{**f, "owner": ex_n} for f in tgt_tm[orig]]
                        if _field_sig(cur_tm.get(ex_n) or []) != _field_sig(re_fls):
                            cur_tm[ex_n] = re_fls
                            changed_t = True
        unique_tmap = _build_unique_type_map()
        for _, rel, _, info in ts_entries:
            aliases = info.get("typeAliases") or ()
            if not aliases:
                continue
            cur_tm = types_by_file[rel]
            for al in aliases:
                aname = al["name"]
                akind = al.get("kind", "alias")
                res_fls = _eval_terms(al.get("terms") or [], rel, info, aname, unique_tmap)
                if not res_fls:
                    continue
                if akind == "extends":
                    existing_fls = list(cur_tm.get(aname) or ())
                    known_n = {f["name"] for f in existing_fls}
                    added_ext = [f for f in res_fls if f["name"] not in known_n]
                    if added_ext:
                        cur_tm[aname] = existing_fls + added_ext
                        changed_t = True
                else:
                    if _field_sig(cur_tm.get(aname) or []) != _field_sig(res_fls):
                        cur_tm[aname] = res_fls
                        changed_t = True
        if not changed_t:
            break

    # Materialize expanded fields back into each TS node's `info["fields"]`
    for _, rel, _, info in ts_entries:
        if not info.get("typeAliases"):
            continue
        alias_names = {al["name"] for al in info["typeAliases"]}
        cur_fields = list(info.get("fields") or ())
        seen_k = {(f.get("owner"), f.get("name")) for f in cur_fields}
        added_any_f = False
        for aname in sorted(alias_names):
            for fobj in (types_by_file.get(rel, {}).get(aname) or ()):
                kf = (aname, fobj["name"])
                if kf not in seen_k:
                    seen_k.add(kf)
                    nf = dict(fobj)
                    nf["owner"] = aname
                    cur_fields.append(nf)
                    added_any_f = True
        if added_any_f:
            info["fields"] = cur_fields[:400]

    return resolved_fe_calls


def analyze_go_file(txt: str, rel: str, has_routes: bool = False) -> dict[str, Any]:
    clean = strip_comments_preserve_strings(txt)
    go_data = extract_go_methods_and_fields(clean, camel_to_snake)
    ast_go = enrich_go_with_ast(txt, camel_to_snake)
    if ast_go is not None:
        if ast_go["methodSpans"]:
            go_data["methodSpans"] = ast_go["methodSpans"]
            go_data["functions"] = ast_go["functions"]
            go_data["functionCalls"] = ast_go["functionCalls"]
        if ast_go["fields"]:
            go_data["fields"] = ast_go["fields"]
    return {
        "file": rel,
        "role": "controller" if has_routes else ("vo" if go_data["fields"] and not go_data["functions"] else "service"),
        "fields": go_data["fields"],
        "functions": go_data["functions"],
        "methodSpans": go_data["methodSpans"],
        "functionCalls": go_data["functionCalls"],
    }

