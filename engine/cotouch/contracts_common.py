"""Shared data-contract regexes, SQL/XML helpers, and string/delimiter utilities."""
from __future__ import annotations

import re
from typing import Any


_TOKEN_COMMENT_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/')


_DTO_WRAPPER_TYPES = {
    "CommonResult", "CommonPage", "PageResult", "PageParam", "SortablePageParam", "TableDataInfo",
    "R", "Result", "ApiResult", "AjaxResult", "RestResponse", "Response", "ResponseEntity",
    "HttpEntity", "Mono", "Flux", "CompletableFuture", "Future", "Callable", "Optional",
    "List", "ArrayList", "LinkedList", "Set", "HashSet", "Collection", "Iterable", "Stream",
    "Map", "HashMap", "LinkedHashMap", "Page", "IPage", "Slice", "Void", "Object", "Class",
    "String", "CharSequence", "Integer", "Long", "Boolean", "Double", "Float", "BigDecimal",
    "BigInteger", "Byte", "Short", "Number", "LocalDateTime", "LocalDate", "LocalTime",
    "Instant", "Duration", "Date", "UUID", "MultipartFile", "HttpServletRequest",
    "HttpServletResponse", "HttpSession", "BindingResult", "Model", "Pageable", "Principal",
    "Authentication", "SseEmitter", "StreamingResponseBody", "Promise", "AxiosPromise",
    "AxiosResponse", "Record", "Array", "ReadonlyArray", "Partial", "Required", "Readonly",
    "Pick", "Omit", "Awaited", "Any", "Dict", "Tuple", "Sequence", "Mapping", "Union",
    "Annotated", "Request", "BackgroundTasks", "Session", "AsyncSession", "Depends",
}


def unwrap_dto_type_names(type_expr: str) -> list[str]:
    """Extract domain DTO/VO/Entity class names from nested generic signatures like CommonResult<PageResult<OrderRespVO>>."""
    if not type_expr:
        return []
    out: list[str] = []
    for tok in _UPPER_IDENT_RE.findall(type_expr):
        if tok not in _DTO_WRAPPER_TYPES and len(tok) >= 2 and not tok.isupper():
            if tok not in out:
                out.append(tok)
    return out


_LOMBOK_FIELD_ANNOT_RE = re.compile(r"@(?:lombok\.(?:experimental\.)?)?(?:Data|Getter|Value|FieldDefaults)\b")


_JVM_PKG_FIELD_LINE_RE = re.compile(
    r"^\s*(?!return\b|throw\b|package\b|import\b|class\b|interface\b|enum\b|record\b|"
    r"public\b|private\b|protected\b|static\b|void\b|new\b|if\b|else\b|for\b|while\b|"
    r"switch\b|case\b|default\b|break\b|continue\b|super\b|this\b|assert\b|@)"
    r"(?:final\s+|transient\s+|volatile\s+)*"
    r"([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-zA-Z_]\w*)\s*(?:=[^;]+)?;"
)


_JAVA_PRIMITIVE_TYPES = {"boolean", "byte", "short", "int", "long", "float", "double", "char"}


_MP_SERVICE_WRITE_METHODS = {
    "save", "saveBatch", "saveOrUpdate", "saveOrUpdateBatch",
    "update", "updateById", "updateBatchById",
    "remove", "removeById", "removeByIds", "removeByMap", "removeBatchByIds",
    "lambdaUpdate", "ktUpdate",
}


_MP_SERVICE_READ_METHODS = {
    "getById", "getOne", "getMap", "getObj",
    "list", "listByIds", "listByMap", "listMaps", "listObjs",
    "page", "pageMaps", "count", "exists", "lambdaQuery", "ktQuery",
}


_SQL_KEYWORDS_BLACKLIST = {
    "set", "into", "from", "where", "values", "select", "table", "only",
    "dual", "lateral", "unnest", "join", "inner", "left", "right", "outer",
    "sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_sequence",
}


_UPPER_IDENT_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")


_XML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")


_XML_NS_RE = re.compile(r'<mapper\s+namespace\s*=\s*["\']([^"\']+)["\']')


_XML_FRAG_RE = re.compile(r'<sql\b[^>]*\bid\s*=\s*["\']([^"\']+)["\'][^>]*>([\s\S]*?)</sql>', re.I)


_XML_INCLUDE_RE = re.compile(r'<include\b[^>]*\brefid\s*=\s*["\']([^"\']+)["\'][^>]*/?>', re.I)


_XML_STMT_RE = re.compile(r'<(select|insert|update|delete)\b[^>]*\bid\s*=\s*["\']([^"\']+)["\'][^>]*>([\s\S]*?)</\1>', re.I)


_XML_ANY_ID_RE = re.compile(r'<(?:select|insert|update|delete)\s+[^>]*\bid\s*=\s*["\']([^"\']+)["\']', re.I)


_XML_RESULT_MAP_BLOCK_RE = re.compile(r"<resultMap\b([^>]*)>([\s\S]*?)</resultMap>", re.I)


_XML_ATTR_PAIR_RE = re.compile(r'\b([A-Za-z_][A-Za-z0-9_:-]*)\s*=\s*["\']([^"\']*)["\']')


_XML_RESULT_MAP_COL_FIRST_RE = re.compile(
    r'<(?:id|result)\b[^>]*\bcolumn\s*=\s*["\']([A-Za-z0-9_]+)["\'][^>]*\bproperty\s*=\s*["\']([A-Za-z0-9_]+)["\']', re.I
)


_XML_RESULT_MAP_PROP_FIRST_RE = re.compile(
    r'<(?:id|result)\b[^>]*\bproperty\s*=\s*["\']([A-Za-z0-9_]+)["\'][^>]*\bcolumn\s*=\s*["\']([A-Za-z0-9_]+)["\']', re.I
)


_XML_PARAM_RE = re.compile(r"[#$]\{\s*([A-Za-z_][\w.]*)")


_SQL_QUAL_TABLE_PAT = r'(?:[`"\[]?[A-Za-z_]\w*[`"\]]?\s*\.\s*)?[`"\[]?([A-Za-z_][A-Za-z0-9_]*)[`"\]]?'


_SQL_READ_TABLE_RE = re.compile(rf"\b(?:FROM|JOIN)\s+{_SQL_QUAL_TABLE_PAT}", re.I)


_SQL_WRITE_TABLE_RE = re.compile(
    rf"\b(?:INSERT(?:\s+IGNORE)?\s+INTO|REPLACE\s+INTO|MERGE\s+INTO|UPDATE(?:\s+IGNORE)?|DELETE(?:\s+[`\"\[]?[A-Za-z_]\w*[`\"\]]?)?\s+FROM)\s+{_SQL_QUAL_TABLE_PAT}",
    re.I,
)


_IGNORE_IMPORT_PREFIXES = (
    "java.", "javax.", "jakarta.", "kotlin.", "org.springframework.", "lombok.",
    "org.slf4j.", "com.fasterxml.", "io.swagger.", "org.apache.", "com.google.",
    "cn.hutool.", "com.baomidou.", "org.junit.", "org.mockito.",
)


_IGNORE_SUPERTYPES = {
    "Object", "Serializable", "Comparable", "Cloneable", "BaseDO", "TenantBaseDO",
    "BaseMapper", "BaseMapperX", "MPJBaseMapper", "JpaRepository", "CrudRepository",
}


_ORM_WRITE_PREFIXES = ("insert", "update", "delete", "save", "remove", "upsert", "replace", "lock")


_ORM_WRITE_CALL_RE = re.compile(r"^(?:" + "|".join(_ORM_WRITE_PREFIXES) + r")(?:$|[A-Z_0-9])")


def is_orm_write_method(name: str) -> bool:
    """Return True when an ORM/Mapper method name begins with a write verb on a camelCase/snake_case boundary."""
    return bool(name and _ORM_WRITE_CALL_RE.match(name))


def strip_comments_preserve_strings(source: str) -> str:
    return _TOKEN_COMMENT_RE.sub(
        lambda m: re.sub(r"[^\n]", " ", m.group()) if m.group().startswith(("//", "/*")) else m.group(),
        source,
    )


def camel_to_snake(name: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return s2.lower()


def snake_to_camel(name: str) -> str:
    parts = [p for p in name.lower().split("_") if p]
    return parts[0] + "".join(p.capitalize() for p in parts[1:]) if parts else ""


def _split_top_level_args(text: str) -> list[str]:
    """Split comma-separated arguments respecting nested parens/brackets/generics and string/char/text-block literals."""
    parts: list[str] = []
    cur: list[str] = []
    d_p = d_b = d_k = d_a = 0
    i, n = 0, len(text)
    while i < n:
        if text.startswith('"""', i):
            end_tb = text.find('"""', i + 3)
            if end_tb == -1:
                cur.append(text[i:])
                break
            cur.append(text[i:end_tb + 3])
            i = end_tb + 3
            continue
        ch = text[i]
        if ch in ('"', "'"):
            start_q = i
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == ch:
                    i += 1
                    break
                else:
                    i += 1
            cur.append(text[start_q:i])
            continue
        if ch == "(":
            d_p += 1
        elif ch == ")":
            d_p = max(0, d_p - 1)
        elif ch == "{":
            d_b += 1
        elif ch == "}":
            d_b = max(0, d_b - 1)
        elif ch == "[":
            d_k += 1
        elif ch == "]":
            d_k = max(0, d_k - 1)
        elif ch == "<" and d_p == 0 and d_b == 0 and d_k == 0:
            d_a += 1
        elif ch == ">" and d_p == 0 and d_b == 0 and d_k == 0:
            d_a = max(0, d_a - 1)
        elif ch == "," and d_p == 0 and d_b == 0 and d_k == 0 and d_a == 0:
            parts.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _parse_json_format_body(body: str) -> dict[str, str] | None:
    if not body:
        return None
    out: dict[str, str] = {}
    pm = re.search(r'\bpattern\s*=\s*(?:"([^"]+)"|([A-Za-z_][\w.]*))', body)
    if pm:
        out["pattern"] = pm.group(1) or pm.group(2)
    sm = re.search(r"\bshape\s*=\s*(?:(?:[\w.]+\.)?JsonFormat\.Shape\.)?([A-Z_]+)", body)
    if sm:
        out["shape"] = sm.group(1)
    tm = re.search(r'\btimezone\s*=\s*(?:"([^"]+)"|([A-Za-z_][\w.]*))', body)
    if tm:
        out["timezone"] = tm.group(1) or tm.group(2)
    return out if ("pattern" in out or "shape" in out) else None


def _strip_java_annotations_balanced(raw_p: str) -> str:
    """Strip `@Ann` and `@Ann(...)` with balanced parens/strings so nested parens in strings don't corrupt record params."""
    out: list[str] = []
    i, n = 0, len(raw_p)
    while i < n:
        if raw_p[i] == "@":
            j = i + 1
            while j < n and (raw_p[j].isalnum() or raw_p[j] in "._"):
                j += 1
            k = j
            while k < n and raw_p[k].isspace():
                k += 1
            if k < n and raw_p[k] == "(":
                _, after_p = _extract_balanced_call_body(raw_p, k)
                out.append(" ")
                i = after_p
                continue
            out.append(" ")
            i = j
            continue
        out.append(raw_p[i])
        i += 1
    return "".join(out)


def _mask_java_text_blocks(clean: str) -> str:
    """Replace Java `\"\"\"...\"\"\"` text blocks with spaces while preserving newlines and single-line literals."""
    if '"""' not in clean:
        return clean
    out: list[str] = []
    i, n = 0, len(clean)
    while i < n:
        if clean.startswith('"""', i):
            j = i + 3
            while j < n:
                if clean[j] == "\\" and j + 1 < n:
                    j += 2
                elif clean.startswith('"""', j):
                    j += 3
                    break
                else:
                    j += 1
            seg = clean[i:j]
            out.append("".join("\n" if c == "\n" else " " for c in seg))
            i = j
            continue
        ch = clean[i]
        if ch in ('"', "'"):
            j = i + 1
            while j < n:
                if clean[j] == "\\" and j + 1 < n:
                    j += 2
                elif clean[j] == ch:
                    j += 1
                    break
                else:
                    j += 1
            out.append(clean[i:j])
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_balanced_call_body(src: str, open_paren: int) -> tuple[str, int]:
    depth = 1
    i = open_paren + 1
    n = len(src)
    while i < n and depth > 0:
        if src.startswith('"""', i):
            end_q = src.find('"""', i + 3)
            i = (end_q + 3) if end_q != -1 else n
            continue
        ch = src[i]
        if ch in ('"', "'"):
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                elif src[i] == ch:
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return src[open_paren + 1:i], i + 1
        i += 1
    return src[open_paren + 1:], n


def _extract_tables_from_sql_snippet(sql_text: str) -> tuple[set[str], set[str], set[str]]:
    writes = {t.lower() for t in _SQL_WRITE_TABLE_RE.findall(sql_text) if t.lower() not in _SQL_KEYWORDS_BLACKLIST}
    reads = {t.lower() for t in _SQL_READ_TABLE_RE.findall(sql_text) if t.lower() not in _SQL_KEYWORDS_BLACKLIST}
    locks = set(reads) if re.search(r"\bFOR\s+UPDATE\b", sql_text, re.I) else set()
    return writes, reads, locks


def _split_top_level_generics(inner: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in inner:
        if ch == "<":
            depth += 1
            cur.append(ch)
        elif ch == ">":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _parse_type_params(raw_tp: str | None) -> list[str]:
    if not raw_tp:
        return []
    out: list[str] = []
    for p in _split_top_level_generics(raw_tp):
        m = re.match(r"([A-Za-z_]\w*)", p)
        if m:
            out.append(m.group(1))
    return out


def _parse_super_generics(super_clause: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    i, n = 0, len(super_clause)
    while i < n:
        lt = super_clause.find("<", i)
        if lt < 0:
            break
        prefix = super_clause[i:lt].strip()
        tm = re.search(r"([A-Za-z_][\w.]*)\s*$", prefix)
        depth = 1
        j = lt + 1
        while j < n and depth > 0:
            if super_clause[j] == "<":
                depth += 1
            elif super_clause[j] == ">":
                depth -= 1
            j += 1
        if tm and depth == 0:
            sup_simple = tm.group(1).rsplit(".", 1)[-1]
            args: list[str] = []
            for raw_arg in _split_top_level_generics(super_clause[lt + 1:j - 1]):
                am = re.match(r"(?:\?\s+(?:extends|super)\s+)?([A-Za-z_][\w.]*)", raw_arg)
                args.append(am.group(1).rsplit(".", 1)[-1] if am else "")
            out[sup_simple] = args
        i = max(lt + 1, j)
    return out


def _extract_balanced_delim(
    src: str,
    open_idx: int,
    open_ch: str,
    close_ch: str,
    support_backtick: bool = False,
) -> tuple[str, int]:
    """Extract balanced delimiter body skipping string/char/text-block/template literals."""
    depth = 1
    i = open_idx + 1
    n = len(src)
    while i < n and depth > 0:
        if not support_backtick and src.startswith('"""', i):
            end_q = src.find('"""', i + 3)
            i = (end_q + 3) if end_q != -1 else n
            continue
        ch = src[i]
        if ch in ('"', "'") or (support_backtick and ch == "`"):
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                elif src[i] == ch:
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return src[open_idx + 1:i], i + 1
        i += 1
    return src[open_idx + 1:], n


def _mask_java_literals(clean: str) -> str:
    """Replace Java text blocks, double-quoted strings, and char literals with spaces while preserving line count."""
    out: list[str] = []
    i, n = 0, len(clean)
    while i < n:
        if clean.startswith('"""', i):
            end_q = clean.find('"""', i + 3)
            seg = clean[i : (end_q + 3 if end_q != -1 else n)]
            out.append("".join("\n" if c == "\n" else " " for c in seg))
            i = (end_q + 3) if end_q != -1 else n
            continue
        ch = clean[i]
        if ch in ('"', "'"):
            j = i + 1
            while j < n:
                if clean[j] == "\\" and j + 1 < n:
                    j += 2
                elif clean[j] == ch:
                    j += 1
                    break
                else:
                    j += 1
            out.append("".join("\n" if c == "\n" else " " for c in clean[i:j]))
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)

