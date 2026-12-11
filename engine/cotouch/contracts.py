"""Data-contract layer, full-type code graph, READ/WRITE table separation, and field lineage."""
from __future__ import annotations

import ast
import collections
import re
from pathlib import Path
from typing import Any

from .channels import (
    extract_go_methods_and_fields,
    extract_jvm_channels,
    extract_jvm_const_strings,
    extract_jvm_methods,
    extract_python_channels_and_spans,
    extract_ts_methods_and_channels,
)
from .ts_ast import enrich_go_with_ast, enrich_java_with_ast, enrich_ts_with_ast

_TOKEN_COMMENT_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_JVM_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z_][\w.]*)\s*;", re.M)
_JVM_IMPORT_ALL_RE = re.compile(r"^\s*import\s+(static\s+)?([A-Za-z_][\w.*]*)\s*;", re.M)
_JVM_DECL_RE = re.compile(
    r"\b(class|interface|enum|record)\s+([A-Za-z_]\w*)"
    r"(?:\s*<([^{;]*?)>)?"
    r"(?:\s*\(([^)]*)\))?"
    r"(?:\s+extends\s+([^{;]+?))?"
    r"(?:\s+implements\s+([^{;]+?))?\s*\{"
)
_TABLE_NAME_RE = re.compile(
    r'@TableName\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_]+)"'
    r'|@Table\s*\([^)]*\bname\s*=\s*"([A-Za-z0-9_]+)"'
)
_TABLE_FIELD_EXIST_FALSE_RE = re.compile(r"@(?:[\w.]+\.)?TableField\s*\([^)]*\bexist\s*=\s*false\b")
_TABLE_FIELD_NAME_RE = re.compile(r'@(?:[\w.]+\.)?TableField\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_]+)"')
_JSON_PROP_NAME_RE = re.compile(r'@(?:[\w.]+\.)?(?:JsonProperty|SerializedName)\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_.-]+)"')
_JVM_REQUIRED_ANNOT_RE = re.compile(r"@(?:[\w.]+\.)?(?:NotNull|NotBlank|NotEmpty|NonNull)\b")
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
_JVM_FIELD_LINE_RE = re.compile(
    r"^\s*(?:private|protected|public)\s+(?!static\b)(?:final\s+|transient\s+|volatile\s+)*"
    r"([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-zA-Z_]\w*)\s*(?:=[^;]+)?;"
)
_MAPSTRUCT_MAPPING_RE = re.compile(
    r'@Mapping\s*\((?=[^)]*\bsource\s*=\s*"([\w.]+)")(?=[^)]*\btarget\s*=\s*"([\w.]+)")[^)]*\)'
)
_MANAGED_ENTITY_RE = re.compile(
    r"\b(?:BaseMapperX?|MPJBaseMapper|MpjBaseMapper|JpaRepository|CrudRepository|PagingAndSortingRepository|MongoRepository)"
    r"\s*<\s*([A-Za-z_]\w*)"
)
_MAPPER_VAR_RE = re.compile(
    r"\b([A-Z]\w*(?:Mapper|Repository|Dao|Repo))\s+([a-zA-Z_]\w*)\b"
    r"|\b(?:val|var)\s+([a-zA-Z_]\w*)\s*:\s*([A-Z]\w*(?:Mapper|Repository|Dao|Repo))\b"
)
_COLLAB_VAR_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9_]*)\s+([a-z][A-Za-z0-9_]*)\s*(?:=|;|,|\))"
    r"|\b(?:val|var)\s+([a-z][A-Za-z0-9_]*)\s*:\s*([A-Z][A-Za-z0-9_]*)\b"
)
_JAVA_IGNORE_COLLAB_TYPES = {
    "String", "Object", "Long", "Integer", "Short", "Byte", "Double", "Float", "Boolean",
    "BigDecimal", "BigInteger", "Date", "LocalDate", "LocalDateTime", "LocalTime", "Instant",
    "Duration", "UUID", "List", "ArrayList", "Set", "HashSet", "Map", "HashMap", "Optional",
    "Collection", "Iterable", "Stream", "Class", "Exception", "RuntimeException", "Throwable",
}
_MP_ISERVICE_WRITE_CALL_RE = re.compile(
    r"(?:(?:\bthis|\bsuper)\s*\.\s*|(?:^|[;{}()\n]|return|&&|\|\||!)\s*)"
    r"(save|saveBatch|saveOrUpdate|saveOrUpdateBatch|updateById|updateBatchById|removeById|removeByIds|removeByMap)\s*\("
)
_MP_LAMBDA_WRITE_RE = re.compile(r"\b(?:lambdaUpdate|ktUpdate)\s*\([^;{}]*?\.\s*(update|remove)\s*\(")
_JVM_SQL_SINK_VAR_RE = re.compile(
    r"\b(?:NamedParameterJdbcTemplate|JdbcTemplate|JdbcOperations|JdbcClient|EntityManager|SqlSession|SqlSessionTemplate|DSLContext|Connection|PreparedStatement)\s+([a-zA-Z_]\w*)\b"
)
_JVM_SQL_ANNOT_RE = re.compile(r"@(Select|Update|Insert|Delete|Query)\s*\(")
_JAVA_STR_LITERAL_RE = re.compile(r'"""([\s\S]*?)"""|"((?:\\.|[^"\\])*)"')
_SQL_KEYWORDS_BLACKLIST = {
    "set", "into", "from", "where", "values", "select", "table", "only",
    "dual", "lateral", "unnest", "join", "inner", "left", "right", "outer",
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
_SQL_READ_TABLE_RE = re.compile(r'\b(?:FROM|JOIN)\s+(?:"?[A-Za-z_]\w*"?\.)?"?([A-Za-z_][A-Za-z0-9_]*)"?', re.I)
_SQL_WRITE_TABLE_RE = re.compile(
    r'\b(?:INSERT\s+INTO|REPLACE\s+INTO|MERGE\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:"?[A-Za-z_]\w*"?\.)?"?([A-Za-z_][A-Za-z0-9_]*)"?',
    re.I,
)

_PY_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*:", re.M)
_PY_TABLENAME_RE = re.compile(r'^\s*__tablename__\s*=\s*["\']([A-Za-z0-9_]+)["\']', re.M)
_PY_FIELD_RE = re.compile(r"^\s+([a-zA-Z_]\w*)\s*(?::\s*([A-Za-z_][\w.\[\], |]*))?\s*(?:=\s*(?:Column|mapped_column|Field)\b.*)?$", re.M)
_PY_FROM_IMPORT_RE = re.compile(r"^\s*from\s+([\w.]+)\s+import\s+([^\n#]+)", re.M)
_PY_WRITE_RE = re.compile(r"\b(?:session|db)\s*\.\s*(?:add|add_all|delete|execute)\s*\(|\b(?:insert|update|delete)\s*\(\s*([A-Z]\w*)")

_TS_IMPORT_FROM_RE = re.compile(r"""\b(?:import|export)\s+(?:type\s+)?([^;'"`]+?)\s+from\s+['"]([^'"]+)['"]""")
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
    r"\b(?:export\s+)?(?:interface|type)\s+([A-Z]\w*)\b[^{=]*(?:=\s*)?\{([^}]{1,4000})\}"
)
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
    r"""(?:\b(request|service|http|httpClient|apiClient|requestClient|defHttp|otherHttp|axios|api|client|alova|ajax|useFetch|fetch)|(\$http|\$fetch))"""
    r"""(?:\s*\.\s*(get|post|put|delete|patch|download|upload|request|postOriginal|getOriginal))?\s*(?=<|\()"""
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


def classify_jvm_role(name: str, kind: str, clean_txt: str, rel: str, is_controller: bool) -> tuple[str, bool]:
    if is_controller:
        return "controller", False
    if kind == "enum" or name.endswith(("Enum", "Enums")):
        return "enum", False
    if name.endswith(("Constants", "ErrorCode", "ErrorCodes")):
        return "constants", True
    low_rel = f"/{rel.lower()}"
    if _TABLE_NAME_RE.search(clean_txt) or "@Entity" in clean_txt or name.endswith(("DO", "PO", "Entity")) or "/dataobject/" in low_rel:
        return "entity", False
    if name.endswith(("ReqVO", "RespVO", "VO", "Vo", "DTO", "Dto", "Bo", "BO", "Param", "Request", "Response", "Payload")) or "/vo/" in low_rel or "/dto/" in low_rel or "/bo/" in low_rel:
        return "vo", False
    if "@Mapper" in clean_txt and ("mapstruct" in clean_txt or name.endswith(("Convert", "Converter", "Assembler"))):
        return "convert", False
    if name.endswith(("Convert", "Converter", "Assembler")):
        return "convert", False
    if name.endswith(("Mapper", "Repository", "Dao", "Repo")) and (kind == "interface" or "/dal/" in low_rel or "/mapper/" in low_rel):
        return "mapper", False
    if re.search(r"@Aspect\b", clean_txt) or (name.endswith("Aspect") and any(a in clean_txt for a in ("@Around", "@Before", "@After", "@Pointcut"))):
        return "aspect", False
    if not name.endswith(("Service", "ServiceImpl", "Controller")) and (
        any(a in clean_txt for a in ("@Scheduled", "@XxlJob", "@RabbitListener", "@KafkaListener", "@RocketMQMessageListener", "@JmsListener", "@SqsListener"))
        or name.endswith(("Job", "JobHandler", "Listener", "Consumer", "Receiver", "Subscriber", "Scheduler", "Task"))
    ):
        return "job", False
    if name.endswith(("Service", "ServiceImpl", "ServiceSupport", "Facade", "UseCase", "Port", "Api", "ApiImpl")):
        return "service", False
    return "component", False


def _extract_jvm_fields(clean_txt: str, record_params: str | None) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    if record_params:
        for part in record_params.split(","):
            raw_p = part.strip()
            req = bool(_JVM_REQUIRED_ANNOT_RE.search(raw_p))
            jm = _JSON_PROP_NAME_RE.search(raw_p)
            toks = re.sub(r"@\w+(?:\s*\([^)]*\))?", " ", raw_p).split()
            if len(toks) >= 2:
                fname = toks[-1].strip()
                ftype = " ".join(toks[:-1]).strip()
                if fname and fname not in seen:
                    seen.add(fname)
                    fobj: dict[str, Any] = {
                        "name": fname,
                        "column": camel_to_snake(fname),
                        "persisted": True,
                        "type": ftype[:60],
                    }
                    if jm and jm.group(1) != fname:
                        fobj["jsonName"] = jm.group(1)
                    if req:
                        fobj["required"] = True
                    refs = unwrap_dto_type_names(ftype)
                    if refs:
                        fobj["refTypes"] = refs
                    fields.append(fobj)
    pending_col: str | None = None
    pending_persisted = True
    pending_json: str | None = None
    pending_req = False
    pending_ignore = False
    for line in clean_txt.splitlines():
        st = line.strip()
        if not st:
            continue
        if "TableField" in st:
            if _TABLE_FIELD_EXIST_FALSE_RE.search(st):
                pending_persisted = False
            cm = _TABLE_FIELD_NAME_RE.search(st)
            if cm:
                pending_col = cm.group(1).lower()
        if re.search(r"@(?:[\w.]+\.)?Transient\b", st):
            pending_persisted = False
        if re.search(r"@(?:[\w.]+\.)?JsonIgnore\b", st):
            pending_ignore = True
        jm = _JSON_PROP_NAME_RE.search(st)
        if jm:
            pending_json = jm.group(1)
        if _JVM_REQUIRED_ANNOT_RE.search(st):
            pending_req = True
        fm = _JVM_FIELD_LINE_RE.match(line)
        if fm:
            ftype, fname = fm.group(1).strip(), fm.group(2).strip()
            if fname not in ("serialVersionUID", "log", "logger", "LOG", "INSTANCE") and fname not in seen:
                seen.add(fname)
                fobj = {
                    "name": fname,
                    "column": pending_col or camel_to_snake(fname),
                    "persisted": pending_persisted,
                    "type": ftype[:60],
                }
                if pending_json and pending_json != fname:
                    fobj["jsonName"] = pending_json
                if pending_req:
                    fobj["required"] = True
                if pending_ignore:
                    fobj["jsonIgnore"] = True
                refs = unwrap_dto_type_names(ftype)
                if refs:
                    fobj["refTypes"] = refs
                fields.append(fobj)
            pending_col = None
            pending_persisted = True
            pending_json = None
            pending_req = False
            pending_ignore = False
        elif not st.startswith("@") and st.endswith((";", "{", "}")):
            pending_col = None
            pending_persisted = True
            pending_json = None
            pending_req = False
            pending_ignore = False
    return fields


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


def _extract_jvm_sql_sinks(clean: str) -> tuple[set[str], set[str], set[str], set[str]]:
    """Extract SQL tables strictly from JDBC/JPA/MyBatis execution sinks & SQL annotations (never random log strings)."""
    write_tables: set[str] = set()
    read_tables: set[str] = set()
    lock_tables: set[str] = set()
    annot_write_methods: set[str] = set()

    sink_vars = set(_JVM_SQL_SINK_VAR_RE.findall(clean)) | {
        "jdbc", "jdbcTemplate", "namedJdbc", "namedParameterJdbcTemplate",
        "jdbcClient", "entityManager", "em", "sqlSession",
    }
    sink_call_re = re.compile(
        r"\b(?:" + "|".join(re.escape(v) for v in sorted(sink_vars)) + r")\s*\.\s*"
        r"(update|batchUpdate|execute|query|queryForObject|queryForList|queryForMap|queryForRowSet|queryForStream|sql|createNativeQuery)\s*\("
    )
    for m in sink_call_re.finditer(clean):
        body, _ = _extract_balanced_call_body(clean, m.end() - 1)
        sql_str = " ".join((g1 or g2) for g1, g2 in _JAVA_STR_LITERAL_RE.findall(body))
        if sql_str:
            wt, rt, lt = _extract_tables_from_sql_snippet(sql_str)
            write_tables |= wt
            read_tables |= rt
            lock_tables |= lt

    for am in _JVM_SQL_ANNOT_RE.finditer(clean):
        akind = am.group(1)
        body, after_idx = _extract_balanced_call_body(clean, am.end() - 1)
        sql_str = " ".join((g1 or g2) for g1, g2 in _JAVA_STR_LITERAL_RE.findall(body))
        if sql_str:
            wt, rt, lt = _extract_tables_from_sql_snippet(sql_str)
            write_tables |= wt
            read_tables |= rt
            lock_tables |= lt
            if akind in ("Update", "Insert", "Delete") or wt:
                tail = clean[after_idx:after_idx + 240]
                mm = re.search(r"\b([a-zA-Z_]\w*)\s*\(", tail)
                if mm:
                    annot_write_methods.add(mm.group(1))

    return write_tables, read_tables, lock_tables, annot_write_methods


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


def analyze_jvm_file(txt: str, rel: str, stem: str, is_controller: bool = False) -> dict[str, Any]:
    clean = strip_comments_preserve_strings(txt)
    pm = _JVM_PKG_RE.search(clean)
    pkg = pm.group(1) if pm else ""
    explicit_imports: dict[str, str] = {}
    wildcard_pkgs: set[str] = set()
    static_import_classes: set[str] = set()
    for is_static, imp in _JVM_IMPORT_ALL_RE.findall(clean):
        if imp.startswith(_IGNORE_IMPORT_PREFIXES):
            continue
        if is_static:
            cls_fqcn = imp[:-2] if imp.endswith(".*") else imp.rsplit(".", 1)[0]
            if cls_fqcn:
                static_import_classes.add(cls_fqcn)
                explicit_imports.setdefault(cls_fqcn.rsplit(".", 1)[-1], cls_fqcn)
        elif imp.endswith(".*"):
            wildcard_pkgs.add(imp[:-2])
        else:
            explicit_imports[imp.rsplit(".", 1)[-1]] = imp

    kind = "class"
    decl_name = stem
    type_params_raw: str | None = None
    record_params: str | None = None
    ext_str, imp_str = "", ""
    for dm in _JVM_DECL_RE.finditer(clean):
        k, nm, tparams_p, rparams, ext_p, imp_p = (
            dm.group(1), dm.group(2), dm.group(3), dm.group(4), dm.group(5) or "", dm.group(6) or ""
        )
        if nm == stem or decl_name == stem:
            kind, decl_name, type_params_raw, record_params, ext_str, imp_str = k, nm, tparams_p, rparams, ext_p, imp_p
            if nm == stem:
                break

    role, is_constants = classify_jvm_role(stem, kind, clean, rel, is_controller)
    type_params = _parse_type_params(type_params_raw)
    super_clause = f"{ext_str} {imp_str}"
    super_generics = _parse_super_generics(super_clause)
    managed_m = _MANAGED_ENTITY_RE.search(super_clause)
    raw_managed = managed_m.group(1) if managed_m else None
    managed_param_idx: int | None = None
    managed_entity: str | None = None
    if raw_managed:
        if raw_managed in type_params:
            managed_param_idx = type_params.index(raw_managed)
        else:
            managed_entity = raw_managed
    super_types = {
        t for t in _UPPER_IDENT_RE.findall(super_clause)
        if t not in _IGNORE_SUPERTYPES and t != stem and t not in type_params
    }
    if managed_entity:
        super_types.discard(managed_entity)
    for g_args in super_generics.values():
        for ga in g_args:
            if ga:
                super_types.discard(ga)

    tm = _TABLE_NAME_RE.search(clean)
    explicit_table = (tm.group(1) or tm.group(2)).lower() if tm else None

    low_jvm_rel = f"/{rel.lower()}"
    is_data_model_path = any(
        seg in low_jvm_rel
        for seg in ("/model/", "/models/", "/domain/", "/pojo/", "/bean/", "/vo/", "/dto/", "/bo/", "/entity/", "/entities/", "/dataobject/")
    )
    fields: list[dict[str, Any]] = []
    if role in ("entity", "vo") or kind == "record" or is_data_model_path or (role == "component" and kind == "class" and not is_controller):
        fields = _extract_jvm_fields(clean, record_params)
    mappings: list[tuple[str, str]] = []
    if role == "convert":
        mappings = [(m.group(1), m.group(2)) for m in _MAPSTRUCT_MAPPING_RE.finditer(clean)]

    mapper_vars: dict[str, str] = {}
    for mv in _MAPPER_VAR_RE.finditer(clean):
        mtype = mv.group(1) or mv.group(4)
        mvar = mv.group(2) or mv.group(3)
        if mtype and mvar and mtype != stem:
            mapper_vars[mvar] = mtype
    inherited_mappers: list[str] = []
    for g_args in super_generics.values():
        for ga in g_args:
            if ga and ga not in type_params and ga != stem and ga.endswith(("Mapper", "Repository", "Dao", "Repo")):
                inherited_mappers.append(ga)
                mapper_vars.setdefault("baseMapper", ga)
                mapper_vars.setdefault("repository", ga)
    mapper_calls: dict[str, set[str]] = collections.defaultdict(set)
    for mvar, mtype in mapper_vars.items():
        for meth in re.findall(rf"\b{re.escape(mvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(", clean):
            mapper_calls[mtype].add(meth)
    if inherited_mappers:
        inh_writes = set(_MP_ISERVICE_WRITE_CALL_RE.findall(clean))
        if _MP_LAMBDA_WRITE_RE.search(clean):
            inh_writes.add("update")
        if inh_writes:
            for im in inherited_mappers:
                mapper_calls[im].update(inh_writes)

    collab_vars: dict[str, str] = {}
    for cv in _COLLAB_VAR_RE.finditer(clean):
        ctype = cv.group(1) or cv.group(4)
        cvar = cv.group(2) or cv.group(3)
        if ctype and cvar and ctype != stem and ctype not in _JAVA_IGNORE_COLLAB_TYPES:
            collab_vars[cvar] = ctype
    collab_calls: dict[str, set[str]] = collections.defaultdict(set)
    for cvar, ctype in collab_vars.items():
        for meth in re.findall(rf"\b{re.escape(cvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(", clean):
            collab_calls[ctype].add(meth)

    tokens = (set(_UPPER_IDENT_RE.findall(clean)) - {stem} - set(type_params)) | set(inherited_mappers)
    raw_w, raw_r, raw_l, annot_w_methods = _extract_jvm_sql_sinks(clean)
    const_strings = extract_jvm_const_strings(clean, stem, kind)
    m_data = extract_jvm_methods(
        clean, kind, stem, mapper_vars, collab_vars, inherited_mappers,
        _MP_ISERVICE_WRITE_CALL_RE, _MP_LAMBDA_WRITE_RE, _extract_jvm_sql_sinks,
    )
    ast_jvm = enrich_java_with_ast(txt, stem)
    if ast_jvm is not None:
        if ast_jvm["methods"]:
            m_data["methods"] = ast_jvm["methods"]
            m_data["functions"] = ast_jvm["functions"]
        for mn, syms in ast_jvm["functionCalls"].items():
            m_data["functionCalls"][mn] = sorted(set(m_data["functionCalls"].get(mn, ())) | set(syms))
        for mtype, ms in ast_jvm["mapperCalls"].items():
            mapper_calls[mtype].update(ms)
        for ctype, ms in ast_jvm["collabCalls"].items():
            if ctype not in _JAVA_IGNORE_COLLAB_TYPES:
                collab_calls[ctype].update(ms)
        for mn, mp in ast_jvm["methodMapperCalls"].items():
            dst_mp = m_data["methodMapperCalls"].setdefault(mn, {})
            for mtype, ms in mp.items():
                dst_mp[mtype] = sorted(set(dst_mp.get(mtype, ())) | set(ms))
        for mn, cp in ast_jvm["methodCollabCalls"].items():
            dst_cp = m_data["methodCollabCalls"].setdefault(mn, {})
            for ctype, ms in cp.items():
                if ctype not in _JAVA_IGNORE_COLLAB_TYPES:
                    dst_cp[ctype] = sorted(set(dst_cp.get(ctype, ())) | set(ms))
    ch_data = extract_jvm_channels(clean, stem, super_clause, m_data["methods"])
    fqcn = f"{pkg}.{stem}" if pkg else stem
    return {
        "stem": stem,
        "fqcn": fqcn,
        "pkg": pkg,
        "file": rel,
        "kind": kind,
        "role": role,
        "isConstants": is_constants,
        "typeParams": type_params,
        "superGenerics": super_generics,
        "managedEntityParamIdx": managed_param_idx,
        "explicitImports": explicit_imports,
        "wildcardPkgs": wildcard_pkgs,
        "staticImportClasses": sorted(static_import_classes),
        "superTypes": super_types,
        "managedEntity": managed_entity,
        "explicitTable": explicit_table,
        "fields": fields,
        "mappings": mappings,
        "mapperCalls": dict(mapper_calls),
        "collabCalls": dict(collab_calls),
        "rawSqlWriteTables": sorted(raw_w),
        "rawSqlReadTables": sorted(raw_r),
        "rawSqlLockTables": sorted(raw_l),
        "annotWriteMethods": sorted(annot_w_methods),
        "constStrings": const_strings,
        "methods": m_data["methods"],
        "functions": m_data["functions"],
        "functionCalls": m_data["functionCalls"],
        "methodMapperCalls": m_data["methodMapperCalls"],
        "methodCollabCalls": m_data["methodCollabCalls"],
        "methodRawWriteTables": m_data["methodRawWriteTables"],
        "eventsPub": ch_data["eventsPub"],
        "eventsSub": ch_data["eventsSub"],
        "cachesRead": ch_data["cachesRead"],
        "cachesEvict": ch_data["cachesEvict"],
        "locks": ch_data["locks"],
        "permsCheck": ch_data["permsCheck"],
        "configsRead": ch_data["configsRead"],
        "dlxForwards": ch_data["dlxForwards"],
        "isAspect": ch_data["isAspect"],
        "aopAdvices": ch_data["aopAdvices"],
        "aopAnnotationsUsed": ch_data["aopAnnotationsUsed"],
        "tokens": tokens,
    }


def parse_mapper_xml_v2(txt: str, rel: str) -> dict[str, Any]:
    clean = _XML_COMMENT_RE.sub(" ", txt)
    ns_m = _XML_NS_RE.search(clean)
    ns = ns_m.group(1).strip() if ns_m else ""
    frags = {m.group(1).strip(): m.group(2) for m in _XML_FRAG_RE.finditer(clean)}

    def expand_includes(sql_body: str) -> str:
        cur = sql_body
        for _ in range(2):
            nxt = _XML_INCLUDE_RE.sub(lambda m: " " + frags.get(m.group(1).strip().rsplit(".", 1)[-1], "") + " ", cur)
            if nxt == cur:
                break
            cur = nxt
        return cur

    read_tables: dict[str, set[str]] = collections.defaultdict(set)
    write_tables: dict[str, set[str]] = collections.defaultdict(set)
    lock_tables: dict[str, set[str]] = collections.defaultdict(set)
    sql_ids: set[str] = set(_XML_ANY_ID_RE.findall(clean))
    write_sql_ids: set[str] = set()
    lock_sql_ids: set[str] = set()

    for sm in _XML_STMT_RE.finditer(clean):
        tag, sid, body = sm.group(1).lower(), sm.group(2).strip(), expand_includes(sm.group(3))
        sql_ids.add(sid)
        if tag in ("insert", "update", "delete"):
            write_sql_ids.add(sid)
            wt = {t.lower() for t in _SQL_WRITE_TABLE_RE.findall(body)}
            for t in wt:
                write_tables[t].add(sid)
            for t in {t.lower() for t in _SQL_READ_TABLE_RE.findall(body)} - wt:
                read_tables[t].add(sid)
        else:
            rt = {t.lower() for t in _SQL_READ_TABLE_RE.findall(body)}
            is_lock = bool(re.search(r"\bFOR\s+UPDATE\b", body, re.I))
            if is_lock:
                lock_sql_ids.add(sid)
            for t in rt:
                read_tables[t].add(sid)
                if is_lock:
                    lock_tables[t].add(sid)

    # Fallback if statements used unclosed/unusual formatting
    all_tables = sorted(set(read_tables) | set(write_tables) | {t.lower() for t in _SQL_READ_TABLE_RE.findall(clean)} | {t.lower() for t in _SQL_WRITE_TABLE_RE.findall(clean)})
    for t in all_tables:
        if t not in read_tables and t not in write_tables:
            read_tables[t].add("*")

    col_props: list[tuple[str, str]] = []
    for cm in _XML_RESULT_MAP_COL_FIRST_RE.finditer(clean):
        col_props.append((cm.group(1).lower(), cm.group(2)))
    for cm in _XML_RESULT_MAP_PROP_FIRST_RE.finditer(clean):
        pair = (cm.group(2).lower(), cm.group(1))
        if pair not in col_props:
            col_props.append(pair)
    base_result_maps: list[dict[str, Any]] = []
    for rmm in _XML_RESULT_MAP_BLOCK_RE.finditer(clean):
        attrs = {k.lower(): v.strip() for k, v in _XML_ATTR_PAIR_RE.findall(rmm.group(1))}
        rm_type = attrs.get("type", "")
        if not rm_type or attrs.get("extends"):
            continue
        rm_body = rmm.group(2)
        rm_cols: list[list[str]] = []
        for cm in _XML_RESULT_MAP_COL_FIRST_RE.finditer(rm_body):
            rm_cols.append([cm.group(1).lower(), cm.group(2)])
        for cm in _XML_RESULT_MAP_PROP_FIRST_RE.finditer(rm_body):
            pair_l = [cm.group(2).lower(), cm.group(1)]
            if pair_l not in rm_cols:
                rm_cols.append(pair_l)
        if rm_cols:
            base_result_maps.append({
                "id": attrs.get("id", ""),
                "type": rm_type,
                "columnProps": rm_cols,
            })
    param_props = sorted({p.split(".", 1)[-1] for p in _XML_PARAM_RE.findall(clean) if p})

    key = rel.split("resources/", 1)[-1] if "resources/" in rel else rel
    return {
        "key": key,
        "file": rel,
        "namespace": ns,
        "mapperClass": ns.split(".")[-1] if ns else "",
        "sqlIds": sorted(sql_ids),
        "writeSqlIds": sorted(write_sql_ids),
        "lockSqlIds": sorted(lock_sql_ids),
        "tables": all_tables,
        "readTables": {t: sorted(ids) for t, ids in read_tables.items()},
        "writeTables": {t: sorted(ids) for t, ids in write_tables.items()},
        "lockTables": {t: sorted(ids) for t, ids in lock_tables.items()},
        "columnProps": col_props,
        "baseResultMaps": base_result_maps,
        "paramProps": param_props,
    }


_PY_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
_PY_ENTITY_BASES = {"Model", "DeclarativeBase", "Base", "SQLModel", "Document"}
_PY_VO_BASES = {"BaseModel", "RootModel", "TypedDict", "Schema", "ModelSchema", "Serializer", "ModelSerializer"}
_PY_VO_SUFFIXES = ("Schema", "Request", "Response", "DTO", "Dto", "VO", "Payload", "In", "Out", "Create", "Update")
_PY_DJANGO_PATH_PARAM_RE = re.compile(r"<(?:[A-Za-z_]\w*:)?([A-Za-z_]\w*)>")


def _ast_const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _ast_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        lhs = _ast_name(node.value)
        return f"{lhs}.{node.attr}" if lhs else node.attr
    if isinstance(node, ast.Subscript):
        return _ast_name(node.value)
    return ""


def _resolve_py_relative_module(rel: str, level: int, mod: str | None) -> str:
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        pkg = parts[:-1]
    else:
        pkg = parts[:-1]
    up = max(0, level - 1)
    base = pkg[: max(0, len(pkg) - up)]
    if mod:
        base.extend(mod.split("."))
    return ".".join(base)


def _analyze_python_regex_fallback(txt: str, rel: str, has_routes: bool = False) -> dict[str, Any]:
    tables = [m.lower() for m in _PY_TABLENAME_RE.findall(txt)]
    classes = [(m.group(1), m.group(2) or "") for m in _PY_CLASS_RE.finditer(txt)]
    role = "controller" if has_routes else ("entity" if tables else "service")
    for cname, bases in classes:
        if not has_routes and (any(x in bases for x in ("BaseModel", "TypedDict", "Schema")) or cname.endswith(_PY_VO_SUFFIXES)):
            role = "vo"
            break
    fields: list[dict[str, Any]] = []
    if role in ("entity", "vo"):
        seen: set[str] = set()
        for fm in _PY_FIELD_RE.finditer(txt):
            fn = fm.group(1)
            if not fn.startswith("_") and fn not in ("model_config", "Config", "Meta", "objects") and fn not in seen:
                seen.add(fn)
                fields.append({"name": fn, "column": camel_to_snake(fn), "persisted": True, "type": (fm.group(2) or "")[:50]})
    imports = [m.group(1) for m in _PY_FROM_IMPORT_RE.finditer(txt)]
    has_writes = bool(_PY_WRITE_RE.search(txt))
    return {
        "file": rel, "role": role, "tables": tables, "fields": fields[:60], "imports": imports,
        "importedBindings": [], "functions": [], "methodSpans": [], "functionCalls": {}, "usedNames": [],
        "classes": [c[0] for c in classes], "hasWrites": has_writes, "hasReads": False,
        "writeSymbols": [], "readSymbols": [], "rawSqlWriteTables": [], "rawSqlReadTables": [],
        "eventsPub": [], "eventsSub": [], "cachesRead": [], "cachesEvict": [], "locks": [],
        "permsCheck": [], "configsRead": [],
        "endpoints": [], "parser": "heuristic",
    }


def analyze_python_file(txt: str, rel: str, has_routes: bool = False) -> dict[str, Any]:
    try:
        tree = ast.parse(txt)
    except SyntaxError:
        return _analyze_python_regex_fallback(txt, rel, has_routes=has_routes)

    router_prefixes: dict[str, str] = {}
    default_prefix = ""
    endpoints: list[dict[str, Any]] = []
    tables: list[str] = []
    fields: list[dict[str, Any]] = []
    seen_fields: set[str] = set()
    imports: set[str] = set()
    imported_bindings: list[dict[str, Any]] = []
    symbol_modules: dict[str, str] = {}
    classes: list[str] = []
    functions: list[str] = []
    function_calls: dict[str, list[str]] = {}
    used_names: set[str] = set()
    raw_sql_writes: set[str] = set()
    raw_sql_reads: set[str] = set()
    has_entity_cls = False
    has_vo_cls = False
    has_writes = False
    has_reads = False
    write_symbols: set[str] = set()
    read_symbols: set[str] = set()
    stem = Path(rel).stem

    # Pass 1: top-level imports, router prefixes, usage identifiers
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used_names.add(node.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
                loc = alias.asname or alias.name.rsplit(".", 1)[-1]
                symbol_modules[loc] = alias.name
                imported_bindings.append({"module": alias.name, "symbol": "*", "local": loc, "isConst": False})
        elif isinstance(node, ast.ImportFrom):
            mod_name = (
                _resolve_py_relative_module(rel, node.level, node.module)
                if node.level and node.level > 0
                else (node.module or "")
            )
            if mod_name:
                imports.add(mod_name)
            for alias in node.names:
                if alias.name == "*":
                    if mod_name:
                        imported_bindings.append({"module": mod_name, "symbol": "*", "local": "*", "isConst": False})
                    continue
                full_sym = f"{mod_name}.{alias.name}" if mod_name else alias.name
                imports.add(full_sym)
                loc = alias.asname or alias.name
                symbol_modules[loc] = mod_name or alias.name
                is_const = bool(re.fullmatch(r"__[a-zA-Z0-9_]+__|[A-Z][A-Z0-9_]+", alias.name))
                imported_bindings.append({"module": mod_name, "symbol": alias.name, "local": loc, "isConst": is_const})
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            fn_name = _ast_name(node.value.func).rsplit(".", 1)[-1]
            if fn_name in ("APIRouter", "Blueprint"):
                pref = ""
                for kw in node.value.keywords:
                    if kw.arg in ("prefix", "url_prefix"):
                        pref = _ast_const_str(kw.value) or ""
                if not pref and fn_name == "Blueprint" and len(node.value.args) >= 3:
                    pref = _ast_const_str(node.value.args[2]) or ""
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        router_prefixes[tgt.id] = pref
                        if not default_prefix and pref:
                            default_prefix = pref

    # Pass 2: classes (ORM entities + DTO/Pydantic/dataclass schemas) & route decorators
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes.append(node.name)
            base_simples = {_ast_name(b).rsplit(".", 1)[-1] for b in node.bases}
            decos = {_ast_name(d.func if isinstance(d, ast.Call) else d).rsplit(".", 1)[-1] for d in node.decorator_list}
            sqlmodel_table = any(
                kw.arg == "table" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in node.keywords
            )
            explicit_tbl: str | None = None
            meta_tbl: str | None = None
            cls_fields: list[dict[str, Any]] = []
            has_orm_cols = False
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for tgt in stmt.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == "__tablename__":
                            explicit_tbl = (_ast_const_str(stmt.value) or "").lower() or None
                        elif isinstance(tgt, ast.Name) and not tgt.id.startswith("_") and tgt.id not in ("model_config", "objects"):
                            col_override = None
                            if isinstance(stmt.value, ast.Call):
                                cfn = _ast_name(stmt.value.func).rsplit(".", 1)[-1]
                                if cfn in ("Column", "mapped_column") or cfn.endswith("Field"):
                                    has_orm_cols = True
                                    if cfn in ("Column", "mapped_column") and stmt.value.args:
                                        s0 = _ast_const_str(stmt.value.args[0])
                                        if s0:
                                            col_override = s0.lower()
                                    for kw in stmt.value.keywords:
                                        if kw.arg == "db_column":
                                            s_db = _ast_const_str(kw.value)
                                            if s_db:
                                                col_override = s_db.lower()
                            cls_fields.append({
                                "name": tgt.id,
                                "column": col_override or camel_to_snake(tgt.id),
                                "persisted": True,
                                "type": "",
                                "owner": node.name,
                            })
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    fn = stmt.target.id
                    if not fn.startswith("_") and fn not in ("model_config",):
                        col_override = None
                        json_alias: str | None = None
                        has_default = stmt.value is not None
                        if isinstance(stmt.value, ast.Call):
                            cfn = _ast_name(stmt.value.func).rsplit(".", 1)[-1]
                            if cfn in ("Column", "mapped_column") and stmt.value.args:
                                s0 = _ast_const_str(stmt.value.args[0])
                                if s0:
                                    col_override = s0.lower()
                            elif cfn == "Field":
                                has_pos_default = bool(
                                    stmt.value.args
                                    and not (isinstance(stmt.value.args[0], ast.Constant) and stmt.value.args[0].value is Ellipsis)
                                )
                                has_kw_default = any(kw.arg in ("default", "default_factory") for kw in stmt.value.keywords)
                                has_default = has_pos_default or has_kw_default
                                for kw in stmt.value.keywords:
                                    if kw.arg in ("alias", "serialization_alias", "validation_alias"):
                                        al = _ast_const_str(kw.value)
                                        if al:
                                            json_alias = al
                        t_str = ast.unparse(stmt.annotation)[:50] if hasattr(ast, "unparse") else ""
                        is_nullable = "None" in t_str or "Optional" in t_str
                        f_entry: dict[str, Any] = {
                            "name": fn,
                            "column": col_override or camel_to_snake(fn),
                            "persisted": True,
                            "type": t_str,
                            "owner": node.name,
                        }
                        if json_alias and json_alias != fn:
                            f_entry["jsonName"] = json_alias
                        if not has_default and not is_nullable:
                            f_entry["required"] = True
                        cls_fields.append(f_entry)
                elif isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
                    for mstmt in stmt.body:
                        if isinstance(mstmt, ast.Assign):
                            for mtgt in mstmt.targets:
                                if isinstance(mtgt, ast.Name) and mtgt.id == "db_table":
                                    meta_tbl = (_ast_const_str(mstmt.value) or "").lower() or None

            is_django_or_orm_model = ("Model" in base_simples and "BaseModel" not in base_simples and "RootModel" not in base_simples)
            is_entity = bool(
                explicit_tbl or meta_tbl or sqlmodel_table
                or (base_simples & {"DeclarativeBase", "Base"} and has_orm_cols)
                or (is_django_or_orm_model and (has_orm_cols or meta_tbl))
            )
            is_vo = (not is_entity) and bool(
                (base_simples & _PY_VO_BASES) or ("dataclass" in decos) or node.name.endswith(_PY_VO_SUFFIXES)
            )
            if is_entity:
                has_entity_cls = True
                tname = explicit_tbl or meta_tbl or camel_to_snake(re.sub(r"(?:Model|Entity|DO|PO)$", "", node.name) or node.name)
                if tname and tname not in tables:
                    tables.append(tname)
            elif is_vo:
                has_vo_cls = True

            if is_entity or is_vo:
                for cf in cls_fields:
                    if cf["name"] not in seen_fields:
                        seen_fields.add(cf["name"])
                        fields.append(cf)

    py_ch = extract_python_channels_and_spans(tree, rel)
    functions = [s["qualName"] for s in py_ch["methodSpans"]]
    function_calls = py_ch["functionCalls"]

    # Pass 3: route decorators (FastAPI / Flask / Ninja) & Django path(...) + ORM & raw SQL read/write calls
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                dname = _ast_name(dec.func)
                if "." not in dname:
                    continue
                recv, attr = dname.rsplit(".", 1)
                attr_l = attr.lower()
                pref = router_prefixes.get(recv, default_prefix)
                raw_p = _ast_const_str(dec.args[0]) if dec.args else None
                if raw_p is None:
                    for kw in dec.keywords:
                        if kw.arg in ("path", "rule"):
                            raw_p = _ast_const_str(kw.value)
                if attr_l in _PY_HTTP_METHODS and raw_p is not None:
                    full_p = "/" + "/".join(p.strip("/") for p in (pref, raw_p) if p.strip("/"))
                    resp_types: list[str] = []
                    for kw in dec.keywords:
                        if kw.arg == "response_model" and hasattr(ast, "unparse"):
                            resp_types.extend(unwrap_dto_type_names(ast.unparse(kw.value)))
                    if not resp_types and node.returns is not None and hasattr(ast, "unparse"):
                        resp_types.extend(unwrap_dto_type_names(ast.unparse(node.returns)))
                    req_types: list[str] = []
                    for arg_n in list(node.args.args) + list(node.args.kwonlyargs):
                        if arg_n.annotation is not None and hasattr(ast, "unparse"):
                            for dt in unwrap_dto_type_names(ast.unparse(arg_n.annotation)):
                                if dt not in req_types:
                                    req_types.append(dt)
                    ep_obj: dict[str, Any] = {
                        "method": attr_l.upper(), "path": full_p, "controller": stem,
                        "handler": node.name, "file": rel, "parser": "ast",
                    }
                    if resp_types:
                        ep_obj["responseTypes"] = list(dict.fromkeys(resp_types))
                    if req_types:
                        ep_obj["requestTypes"] = req_types
                        ep_obj["bodyTypes"] = req_types
                    endpoints.append(ep_obj)
                elif attr_l == "route" and raw_p is not None:
                    methods = ["GET"]
                    for kw in dec.keywords:
                        if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                            ms = [(_ast_const_str(el) or "").upper() for el in kw.value.elts]
                            methods = [m for m in ms if m] or ["GET"]
                    full_p = "/" + "/".join(p.strip("/") for p in (pref, raw_p) if p.strip("/"))
                    for mth in methods:
                        endpoints.append({"method": mth, "path": full_p, "controller": stem, "handler": node.name, "file": rel, "parser": "ast"})
        elif isinstance(node, ast.Call):
            cname = _ast_name(node.func)
            csimple = cname.rsplit(".", 1)[-1]
            # Django urls.py: path("orders/<int:id>/", view)
            if csimple in ("path", "re_path") and rel.endswith("urls.py") and len(node.args) >= 2:
                raw_u = _ast_const_str(node.args[0])
                second_name = _ast_name(node.args[1])
                if raw_u is not None and not second_name.endswith("include"):
                    norm_u = "/" + _PY_DJANGO_PATH_PARAM_RE.sub(r"{\1}", raw_u).strip("/")
                    endpoints.append({"method": "ANY", "path": norm_u, "controller": stem, "file": rel, "parser": "ast"})
            # ORM writes & reads
            arg_caps = {
                n.id for a in node.args for n in ast.walk(a)
                if isinstance(n, ast.Name) and n.id[:1].isupper()
            }
            if csimple in ("add", "add_all", "merge", "bulk_save_objects") and "." in cname:
                has_writes = True
                write_symbols |= arg_caps
            elif csimple in ("insert", "update", "delete") and (cname == csimple or cname.startswith(("sa.", "sqlalchemy."))):
                has_writes = True
                write_symbols |= arg_caps
            elif ".objects." in cname:
                model_sym = cname.split(".objects.", 1)[0].rsplit(".", 1)[-1]
                if csimple in ("create", "bulk_create", "update", "bulk_update", "update_or_create", "get_or_create", "delete"):
                    has_writes = True
                    if model_sym[:1].isupper():
                        write_symbols.add(model_sym)
                elif csimple in ("filter", "get", "all", "exclude", "first", "last", "count", "exists", "values", "values_list"):
                    has_reads = True
                    if model_sym[:1].isupper():
                        read_symbols.add(model_sym)
            elif csimple == "delete" and "." in cname:
                has_writes = True
                write_symbols |= arg_caps
            elif csimple in ("select", "query"):
                has_reads = True
                read_symbols |= arg_caps
            # Raw SQL execution sinks in Python (session.execute / cursor.execute / sa.text / read_sql)
            if csimple in ("execute", "executemany", "executescript", "raw", "text", "read_sql", "read_sql_query"):
                sql_chunks: list[str] = []
                for arg_node in node.args:
                    for sub_n in ast.walk(arg_node):
                        if isinstance(sub_n, ast.Constant) and isinstance(sub_n.value, str):
                            sql_chunks.append(sub_n.value)
                if sql_chunks:
                    wt, rt, _ = _extract_tables_from_sql_snippet(" ".join(sql_chunks))
                    if wt:
                        has_writes = True
                        raw_sql_writes |= wt
                    if rt:
                        has_reads = True
                        raw_sql_reads |= rt

    effective_routes = has_routes or bool(endpoints)
    role = (
        "controller" if effective_routes else
        "entity" if has_entity_cls else
        "vo" if has_vo_cls else
        "service"
    )
    return {
        "file": rel,
        "role": role,
        "tables": tables,
        "fields": fields[:60],
        "imports": sorted(imports),
        "importedBindings": imported_bindings,
        "functions": functions[:160],
        "methodSpans": py_ch["methodSpans"],
        "functionCalls": function_calls,
        "usedNames": sorted(used_names),
        "symbolModules": symbol_modules,
        "classes": classes,
        "hasWrites": has_writes,
        "hasReads": has_reads,
        "writeSymbols": sorted(write_symbols),
        "readSymbols": sorted(read_symbols),
        "rawSqlWriteTables": sorted(raw_sql_writes),
        "rawSqlReadTables": sorted(raw_sql_reads),
        "eventsPub": py_ch["eventsPub"],
        "eventsSub": py_ch["eventsSub"],
        "cachesRead": py_ch["cachesRead"],
        "cachesEvict": py_ch["cachesEvict"],
        "locks": py_ch["locks"],
        "permsCheck": py_ch["permsCheck"],
        "configsRead": py_ch["configsRead"],
        "endpoints": endpoints,
        "parser": "ast",
    }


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
                    if prop_name == "url" and (j >= n or obj_str[j] in (",", "}", ";")):
                        return "url"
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
    if not joined.startswith("/") or len(joined) <= 2:
        return ""
    if any(ch in joined for ch in (" ", "\t", "\n", "\r", ";", "(", ")", "<", ">", "=")):
        return ""
    if joined.lower().endswith((".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".css", ".scss", ".ico", ".woff", ".woff2")):
        return ""
    return joined


def extract_ts_http_calls_with_stats(clean_txt: str, method_spans: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Extract frontend HTTP requests with generic DTO unwrapping, 2-level const URL folding, and unresolved/factory telemetry."""
    url_consts: dict[str, str] = {}
    for cm in _TS_CONST_URL_RE.finditer(clean_txt):
        url_consts[cm.group(1)] = cm.group(2)
    for bm in _TS_ENUM_OR_OBJ_BLOCK_RE.finditer(clean_txt):
        owner = bm.group(1)
        for em in _TS_ENUM_ENTRY_RE.finditer(bm.group(2)):
            k, v = em.group(1), em.group(2)
            url_consts[f"{owner}.{k}"] = v
            url_consts.setdefault(k, v)
    # Two-pass same-file const URL chaining (e.g. `const SUB = `${BASE}/detail`` or `const BASE = '/api' + '/billing'`)
    if url_consts or "+" in clean_txt or "`" in clean_txt:
        for _ in range(2):
            added_any = False
            for cm in _TS_CONST_EXPR_RE.finditer(clean_txt):
                cname, cexpr = cm.group(1), cm.group(2).strip()
                if cname in url_consts or not cexpr or cexpr.startswith("{"):
                    continue
                if "/" not in cexpr and not any(k in cexpr for k in url_consts):
                    continue
                folded_c = _resolve_fe_url_expr(cexpr, url_consts)
                if folded_c:
                    url_consts[cname] = folded_c
                    added_any = True
            if not added_any:
                break

    fn_sigs: dict[str, list[str]] = {}
    fn_ret_sigs: dict[str, list[str]] = {}
    for fm in _TS_EXPORT_FN_DECL_RE.finditer(clean_txt):
        fn_nm = fm.group(1) or fm.group(4) or ""
        sig_blob = " ".join(x for x in (fm.group(2), fm.group(3), fm.group(5), fm.group(6), fm.group(7)) if x)
        ret_blob = " ".join(x for x in (fm.group(3), fm.group(7)) if x)
        if fn_nm:
            fn_sigs[fn_nm] = unwrap_dto_type_names(sig_blob)
            if ret_blob:
                fn_ret_sigs[fn_nm] = unwrap_dto_type_names(ret_blob)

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
    unresolved_calls = 0
    for hm in _TS_HTTP_CALL_HEAD_RE.finditer(clean_txt):
        prefix_win = clean_txt[max(0, hm.start() - 32) : hm.start()]
        if re.search(r"\b(?:function|class|new|interface|type)\s+$", prefix_win):
            continue
        if prefix_win.rstrip().endswith(".") and not re.search(r"\b(?:this|window|globalThis)\s*\.\s*$", prefix_win):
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
            "POST" if method_tok in ("upload", "postoriginal") else ("GET" if method_tok in ("download", "getoriginal") else "")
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

        resolved_url = _resolve_fe_url_expr(url_expr, url_consts)
        if not resolved_url:
            if url_expr and not url_expr.startswith(("{", "http://", "https://", "'http", '"http', "`http")):
                unresolved_calls += 1
            continue

        ln_no = _line_at(hm.start())
        enclosing_fn = ""
        for sp in method_spans:
            if sp["startLine"] <= ln_no <= sp["endLine"]:
                enclosing_fn = sp["name"]
                break
        gen_dtos = unwrap_dto_type_names(gen_str)
        resp_dtos = list(gen_dtos)
        if enclosing_fn and enclosing_fn in fn_ret_sigs:
            for rdt in fn_ret_sigs[enclosing_fn]:
                if rdt not in resp_dtos:
                    resp_dtos.append(rdt)
        dtos = list(gen_dtos)
        if enclosing_fn and enclosing_fn in fn_sigs:
            for dt in fn_sigs[enclosing_fn]:
                if dt not in dtos:
                    dtos.append(dt)
        call_rec: dict[str, Any] = {"verb": verb, "raw": resolved_url}
        if enclosing_fn:
            call_rec["fnName"] = enclosing_fn
        if dtos:
            call_rec["dtoTypes"] = dtos[:6]
        if resp_dtos:
            call_rec["responseDtoTypes"] = resp_dtos[:6]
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


def extract_ui_field_refs(raw_txt: str, clean_txt: str, rel: str) -> list[str]:
    """Extract DTO/row/form field property names bound in Vue/TSX templates, table columns, and forms."""
    found: set[str] = set()
    for m in _UI_PROP_ATTR_RE.finditer(raw_txt):
        fn = m.group(1)
        if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
            found.add(fn)
    if rel.endswith(".vue"):
        for m in _UI_VMODEL_MEMBER_RE.finditer(raw_txt):
            fn = m.group(1)
            if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                found.add(fn)
        for m in _UI_MUSTACHE_MEMBER_RE.finditer(raw_txt):
            fn = m.group(1)
            if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                found.add(fn)
    for src in ((raw_txt, clean_txt) if rel.endswith(".vue") else (clean_txt,)):
        for m in _UI_RECEIVER_MEMBER_RE.finditer(src):
            fn = m.group(1)
            if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
                found.add(fn)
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


def extract_ui_field_groups(raw_txt: str, clean_txt: str, rel: str) -> dict[str, list[str]]:
    """Group UI property accesses by template/script receiver variable for high-precision shape-check."""
    groups: dict[str, set[str]] = collections.defaultdict(set)
    for m in _UI_PROP_ATTR_RE.finditer(raw_txt):
        fn = m.group(1)
        if fn not in _UI_FIELD_IGNORE and len(fn) >= 2:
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
    return {k: sorted(v)[:80] for k, v in sorted(groups.items()) if v}


def resolve_ts_import(importer_rel: str, spec: str, known_files: set[str]) -> str | None:
    s = spec.strip()
    cand_bases: list[str] = []
    if s.startswith("@/") or s.startswith("~/"):
        tail = s[2:].lstrip("/")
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
            cand_base, f"{cand_base}.ts", f"{cand_base}.tsx", f"{cand_base}.js", f"{cand_base}.jsx", f"{cand_base}.vue",
            f"{cand_base}/index.ts", f"{cand_base}/index.tsx", f"{cand_base}/index.js", f"{cand_base}/index.jsx", f"{cand_base}/index.vue",
        ):
            if cand in known_files:
                return cand
    return None


def analyze_ts_file(txt: str, rel: str, known_files: set[str], has_routes: bool = False) -> dict[str, Any]:
    clean = strip_comments_preserve_strings(txt)
    imports: list[str] = []
    imported_symbols: dict[str, set[str]] = collections.defaultdict(set)
    for m in _TS_IMPORT_FROM_RE.finditer(clean):
        clause, spec = m.group(1), m.group(2)
        target = resolve_ts_import(rel, spec, known_files)
        if target and target != rel:
            imports.append(target)
            cleaned_clause = re.sub(r"\btype\b", " ", clause).replace("{", " ").replace("}", " ")
            for part in cleaned_clause.split(","):
                p = part.strip()
                if not p or p == "*":
                    continue
                if p.startswith("* as "):
                    alias_nm = p[5:].strip()
                    if alias_nm:
                        imported_symbols[target].add(alias_nm)
                elif " as " in p:
                    orig, loc = [x.strip() for x in p.split(" as ", 1)]
                    if orig:
                        imported_symbols[target].add(orig)
                    if loc:
                        imported_symbols[target].add(loc)
                elif re.fullmatch(r"[A-Za-z_$][\w$]*", p):
                    imported_symbols[target].add(p)
    for rx in (_TS_SIDE_EFFECT_IMPORT_RE, _TS_DYN_IMPORT_RE):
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
    low_rel = f"/{rel.lower()}"
    for bm in _TS_ANY_INTERFACE_RE.finditer(clean):
        owner_nm = bm.group(1)
        for pm in _TS_PROP_RE.finditer(bm.group(2)):
            fn, opt_q, raw_t = pm.group(1), pm.group(2), (pm.group(3) or "").strip()
            key_f = f"{owner_nm}.{fn}"
            if key_f not in seen:
                seen.add(key_f)
                f_entry_ts: dict[str, Any] = {
                    "name": fn,
                    "column": camel_to_snake(fn),
                    "persisted": True,
                    "type": raw_t[:80],
                    "owner": owner_nm,
                }
                if not opt_q:
                    f_entry_ts["required"] = True
                if raw_t:
                    ts_refs = [
                        r for r in unwrap_dto_type_names(raw_t)
                        if r not in ("Record", "Partial", "Pick", "Omit", "Readonly", "Required", "Date", "Blob", "File", "Array", "ReadonlyArray", "Promise", "Map", "Set", "Function")
                        and r != owner_nm
                    ]
                    if ts_refs:
                        f_entry_ts["refTypes"] = ts_refs
                    if "[]" in raw_t or "Array<" in raw_t or "ReadonlyArray<" in raw_t:
                        f_entry_ts["isArray"] = True
                fields.append(f_entry_ts)
    for zm in _TS_ZOD_OBJECT_RE.finditer(clean):
        owner_nm = zm.group(1)
        for pm in _TS_PROP_RE.finditer(zm.group(2)):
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
        "fe_store" if (stores_defined or any(seg in low_rel for seg in ("/store/", "/stores/"))) and not rel.endswith((".vue",)) else
        "fe_view" if rel.endswith((".vue", ".tsx", ".jsx")) else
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
    if not rel.endswith((".vue", ".tsx", ".jsx")) and _TS_MODULE_REACTIVE_STATE_RE.search(ts_ch["moduleTopLevelText"]):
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

    if has_routes:
        http_calls, http_stats = [], {"unresolvedHttpCalls": 0, "customFactoryCalls": 0}
    else:
        http_calls, http_stats = extract_ts_http_calls_with_stats(clean, ts_ch["methodSpans"])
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

    return {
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
        "fields": fields[:80],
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
        "cachesEvict": ts_ch["cachesEvict"],
        "permsCheck": ts_ch["permsCheck"],
        "permsGuard": ts_ch["permsGuard"],
        "configsRead": ts_ch["configsRead"],
    }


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


def wire_jvm_and_xml_edges(
    jvm_items: list[dict[str, Any]],
    mapper_xmls: dict[str, dict[str, Any]],
    known_tables: set[str],
    add_edge: Any,
) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    """Assign collision-free entity IDs to all JVM production types and wire typed + READ/WRITE edges."""
    stem_counts = collections.Counter(it["stem"] for it in jvm_items)
    by_fqcn: dict[str, str] = {}
    by_pkg: dict[str, dict[str, str]] = collections.defaultdict(dict)
    by_simple_unique: dict[str, str] = {}
    meta_by_id: dict[str, dict[str, Any]] = {}
    entity_Nodes: dict[str, dict[str, Any]] = {}

    for it in jvm_items:
        stem, pkg, fqcn = it["stem"], it["pkg"], it["fqcn"]
        if stem_counts[stem] == 1:
            nid = f"be:class:{stem}"
            by_simple_unique[stem] = nid
        else:
            segs = [s for s in pkg.split(".") if s not in ("internal", "controller", "service", "dal", "domain", "vo", "dto", "dataobject", "api")]
            qual = segs[-1] if segs else (pkg.rsplit(".", 1)[-1] if pkg else Path(it["file"]).parent.name)
            nid = f"be:class:{qual}.{stem}"
            if nid in meta_by_id:
                nid = f"be:class:{fqcn}"
        it["nodeId"] = nid
        by_fqcn[fqcn] = nid
        by_pkg[pkg][stem] = nid
        meta_by_id[nid] = it
        node_info: dict[str, Any] = {"file": it["file"], "role": it["role"]}
        if it["fields"]:
            node_info["fields"] = it["fields"]
        if it["mappings"]:
            node_info["mappings"] = it["mappings"]
        if it.get("functions"):
            node_info["functions"] = it["functions"]
        if it.get("methods"):
            node_info["methodSpans"] = it["methods"]
        if it.get("functionCalls"):
            node_info["functionCalls"] = it["functionCalls"]
        aop_anns = sorted({
            a["target"] for a in (it.get("aopAdvices") or ())
            if a.get("matchKind") in ("annotation", "within_annotation") and a.get("target")
        })
        if aop_anns:
            node_info["aopAnnotations"] = aop_anns
        entity_Nodes[nid] = node_info
        for t in it.get("rawSqlWriteTables", ()):
            add_edge(nid, f"db:table:{t}", "WRITES_TABLE", "EXTRACTED", f"SQL sink in {it['file']}", [f"table:{t}"])
        for t in it.get("rawSqlLockTables", ()):
            if t not in it.get("rawSqlWriteTables", ()):
                add_edge(nid, f"db:table:{t}", "LOCKS_TABLE", "EXTRACTED", f"SQL sink lock in {it['file']}", [f"table:{t}"])
        for t in it.get("rawSqlReadTables", ()):
            add_edge(nid, f"db:table:{t}", "READS_TABLE", "EXTRACTED", f"SQL sink in {it['file']}", [f"table:{t}"])

    # Map XML writeSqlIds/lockSqlIds (+ @Update/@Insert/@Delete mapper methods) by mapper simple/fqcn
    xml_write_methods: dict[str, set[str]] = collections.defaultdict(set)
    mapper_sql_write_tables: dict[str, dict[str, set[str]]] = collections.defaultdict(lambda: collections.defaultdict(set))
    for nid, it in meta_by_id.items():
        if it.get("annotWriteMethods"):
            xml_write_methods[nid].update(it["annotWriteMethods"])
    table_xmls: dict[str, set[str]] = collections.defaultdict(set)
    for key, xi in mapper_xmls.items():
        xnode = f"be:xml:{key}"
        ns = xi["namespace"]
        m_nid = by_fqcn.get(ns) or by_simple_unique.get(xi["mapperClass"])
        if m_nid:
            add_edge(m_nid, xnode, "BINDS_XML", "EXTRACTED", ns, xi.get("sqlIds") or None)
            xml_write_methods[m_nid].update(xi.get("writeSqlIds", []))
            xml_write_methods[m_nid].update(xi.get("lockSqlIds", []))
            for t, sids in xi.get("writeTables", {}).items():
                if not known_tables or t in known_tables:
                    for sid in sids:
                        mapper_sql_write_tables[m_nid][sid].add(t)
            for t, sids in xi.get("lockTables", {}).items():
                if not known_tables or t in known_tables:
                    for sid in sids:
                        mapper_sql_write_tables[m_nid][sid].add(t)
        elif xi["mapperClass"]:
            add_edge(f"be:class:{xi['mapperClass']}", xnode, "BINDS_XML", "INFERRED", ns, xi.get("sqlIds") or None)
        for t, sids in xi.get("writeTables", {}).items():
            if t in known_tables:
                add_edge(xnode, f"db:table:{t}", "WRITES_TABLE", "EXTRACTED", f"{key}#{','.join(sids[:5])}")
                table_xmls[t].add(key)
        for t, sids in xi.get("lockTables", {}).items():
            if t in known_tables and t not in xi.get("writeTables", {}):
                add_edge(xnode, f"db:table:{t}", "LOCKS_TABLE", "EXTRACTED", f"{key}#{','.join(sids[:5])}")
                table_xmls[t].add(key)
        for t, sids in xi.get("readTables", {}).items():
            if t in known_tables:
                add_edge(xnode, f"db:table:{t}", "READS_TABLE", "EXTRACTED", f"{key}#{','.join(sids[:5])}")
                table_xmls[t].add(key)

    # Resolve DO -> Table bindings
    entity_table: dict[str, str] = {}
    for nid, it in meta_by_id.items():
        if it["role"] != "entity":
            continue
        if it["explicitTable"] and (not known_tables or it["explicitTable"] in known_tables):
            tname, conf = it["explicitTable"], "EXTRACTED"
        elif it["explicitTable"]:
            tname, conf = it["explicitTable"], "EXTRACTED"
        else:
            base = re.sub(r"(?:DO|PO|Entity|Model)$", "", it["stem"])
            cand = camel_to_snake(base)
            if cand in known_tables:
                tname, conf = cand, "INFERRED"
            else:
                continue
        entity_table[nid] = tname
        entity_Nodes[nid]["table"] = tname
        add_edge(nid, f"db:table:{tname}", "MAPS_TABLE", conf, it["file"])

    # Resolve plain MyBatis / MyBatis-Generator (MBG) POJOs that lack `@TableName` / `@Entity` via XML `<resultMap type="...">`
    _NON_ENTITY_RM_SUFFIXES = (
        "VO", "Vo", "DTO", "Dto", "Bo", "BO", "Detail", "Result", "Param",
        "Request", "Response", "Payload", "Example", "Criteria", "Node", "Tree",
    )
    for key, xi in mapper_xmls.items():
        rm_list = xi.get("baseResultMaps") or ()
        if not rm_list:
            continue
        ns = xi["namespace"]
        m_nid = by_fqcn.get(ns) or by_simple_unique.get(xi["mapperClass"])
        xml_tbls = [t for t in xi.get("tables", ()) if not known_tables or t in known_tables]
        for rm in rm_list:
            rm_type = rm.get("type") or ""
            if not rm_type or rm_type.startswith(("java.", "javax.", "jakarta.", "map", "hashmap", "list")):
                continue
            ent_nid = by_fqcn.get(rm_type) or by_simple_unique.get(rm_type.rsplit(".", 1)[-1])
            if not ent_nid or ent_nid not in meta_by_id:
                continue
            it = meta_by_id[ent_nid]
            if it["role"] not in ("entity", "component") or it["stem"].endswith(_NON_ENTITY_RM_SUFFIXES):
                continue
            tname = entity_table.get(ent_nid) or ""
            if not tname:
                base = re.sub(r"(?:DO|PO|Entity|Model)$", "", it["stem"])
                cand = camel_to_snake(base)
                if cand and (cand in known_tables or cand in xi.get("tables", ())):
                    tname = cand
                elif len(xml_tbls) == 1 and (rm.get("id") or "").lower() in (
                    "baseresultmap", "resultmapwithblobs", it["stem"].lower() + "result", it["stem"].lower() + "map"
                ):
                    tname = xml_tbls[0]
            if not tname or (known_tables and tname not in known_tables):
                continue
            it["role"] = "entity"
            entity_Nodes[ent_nid]["role"] = "entity"
            if ent_nid not in entity_table:
                entity_table[ent_nid] = tname
                entity_Nodes[ent_nid]["table"] = tname
                add_edge(ent_nid, f"db:table:{tname}", "MAPS_TABLE", "EXTRACTED", f"{xi['file']}#{rm.get('id') or 'resultMap'}")
            if m_nid and m_nid in meta_by_id and not meta_by_id[m_nid].get("managedEntity"):
                meta_by_id[m_nid]["managedEntity"] = it["stem"]
                meta_by_id[m_nid]["managedEntityNode"] = ent_nid
                add_edge(m_nid, ent_nid, "MANAGES_ENTITY", "EXTRACTED", f"{xi['file']}#{rm.get('id') or 'resultMap'}")

    # Precompute visible symbol scope per JVM class/interface
    visible_by_nid: dict[str, dict[str, str]] = {}
    for nid, it in meta_by_id.items():
        if it["isConstants"]:
            continue
        vis: dict[str, str] = {}
        if not it["pkg"]:
            vis.update(by_simple_unique)
        for wp in it["wildcardPkgs"]:
            vis.update(by_pkg.get(wp, {}))
        vis.update(by_pkg.get(it["pkg"], {}))
        for simp, imp_fqcn in it["explicitImports"].items():
            if imp_fqcn in by_fqcn:
                vis[simp] = by_fqcn[imp_fqcn]
            else:
                outer = imp_fqcn.rsplit(".", 1)[0]
                if outer in by_fqcn:
                    vis[outer.rsplit(".", 1)[-1]] = by_fqcn[outer]
        visible_by_nid[nid] = vis

    # Propagate managedEntity transitively across custom enterprise base Mapper/Repository interfaces (e.g. BaseMapperPlus<T, V>)
    managed_param_map: dict[str, int] = {
        nid: it["managedEntityParamIdx"]
        for nid, it in meta_by_id.items()
        if it.get("managedEntityParamIdx") is not None
    }
    for _ in range(4):
        progressed = False
        for nid, it in meta_by_id.items():
            if it.get("managedEntity") or nid in managed_param_map:
                continue
            vis = visible_by_nid.get(nid, {})
            tparams = it.get("typeParams") or []
            for sup_name, g_args in (it.get("superGenerics") or {}).items():
                sup_nid = vis.get(sup_name) or by_simple_unique.get(sup_name)
                p_idx = managed_param_map.get(sup_nid or "")
                if p_idx is not None and p_idx < len(g_args):
                    arg_sym = g_args[p_idx]
                    if arg_sym in tparams:
                        managed_param_map[nid] = tparams.index(arg_sym)
                        progressed = True
                    elif arg_sym:
                        it["managedEntity"] = arg_sym
                        progressed = True
                    break
        if not progressed:
            break

    # Fallback for custom Mapper/Repository base interfaces imported from external starter JARs
    for nid, it in meta_by_id.items():
        if it["role"] == "mapper" and it["kind"] == "interface" and not it.get("managedEntity"):
            vis = visible_by_nid.get(nid, {})
            tparams_set = set(it.get("typeParams") or ())
            for g_args in (it.get("superGenerics") or {}).values():
                matched_ent = next(
                    (
                        ga for ga in g_args
                        if ga and ga not in tparams_set
                        and ((vis.get(ga) or by_simple_unique.get(ga)) in entity_table)
                    ),
                    None,
                )
                if matched_ent:
                    it["managedEntity"] = matched_ent
                    break

    # Inherit superclass fields across JVM model hierarchies (e.g. OmsOrderDetail extends OmsOrder)
    for _ in range(2):
        progressed_fields = False
        for nid, it in meta_by_id.items():
            if it["isConstants"] or it["kind"] != "class":
                continue
            vis = visible_by_nid.get(nid, {})
            cur_fields = list(entity_Nodes[nid].get("fields") or ())
            known_fnames = {f["name"] for f in cur_fields}
            for sup_tok in sorted(it["superTypes"]):
                sup_nid = vis.get(sup_tok) or by_simple_unique.get(sup_tok)
                if not sup_nid or sup_nid == nid:
                    continue
                sup_fields = (entity_Nodes.get(sup_nid) or {}).get("fields") or ()
                for sf in sup_fields:
                    if sf["name"] not in known_fnames:
                        known_fnames.add(sf["name"])
                        inherited_f = dict(sf)
                        inherited_f.setdefault("inheritedFrom", sup_tok)
                        cur_fields.append(inherited_f)
                        progressed_fields = True
            if cur_fields and len(cur_fields) != len(entity_Nodes[nid].get("fields") or ()):
                entity_Nodes[nid]["fields"] = cur_fields
                it["fields"] = cur_fields
        if not progressed_fields:
            break

    # Resolve class -> class dependencies using package + imports
    for nid, it in meta_by_id.items():
        if it["isConstants"]:
            continue
        visible = visible_by_nid[nid]

        # Mapper<DO> generic binding (+ XML-less BaseMapper / JpaRepository READS_TABLE binding)
        if it["managedEntity"]:
            ent_nid = visible.get(it["managedEntity"]) or by_simple_unique.get(it["managedEntity"])
            if ent_nid and ent_nid in meta_by_id:
                add_edge(nid, ent_nid, "MANAGES_ENTITY", "EXTRACTED", it["file"])
                it["managedEntityNode"] = ent_nid
                managed_tbl = entity_table.get(ent_nid)
                if managed_tbl:
                    add_edge(nid, f"db:table:{managed_tbl}", "READS_TABLE", "EXTRACTED", it["file"])

        for s_fqcn in it.get("staticImportClasses", ()):
            s_dst = by_fqcn.get(s_fqcn) or by_simple_unique.get(s_fqcn.rsplit(".", 1)[-1])
            if s_dst and s_dst != nid and s_dst in meta_by_id:
                s_role = meta_by_id[s_dst]["role"]
                s_rel = "USES_CONSTANTS" if s_role == "constants" else ("USES_ENUM" if s_role == "enum" else "DEPENDS_ON")
                add_edge(nid, s_dst, s_rel, "EXTRACTED", "static import")

        src_role = it["role"]
        for tok in it["tokens"] | it["superTypes"]:
            dst_id = visible.get(tok)
            if not dst_id or dst_id == nid:
                continue
            dst = meta_by_id.get(dst_id)
            if not dst:
                continue
            dst_role = dst["role"]
            if dst["isConstants"]:
                add_edge(nid, dst_id, "USES_CONSTANTS", "EXTRACTED", "import+symbol")
                continue
            if tok in it["superTypes"]:
                rel_type = "IMPLEMENTS"
            elif dst_role == "mapper":
                called = it["mapperCalls"].get(tok, set())
                w_sqls = xml_write_methods.get(dst_id, set())
                is_write = any(m.startswith(_ORM_WRITE_PREFIXES) or m in w_sqls for m in called)
                rel_type = "CALLS_REPO_WRITE" if is_write else "CALLS_REPO"
                if is_write:
                    ent_nid = dst.get("managedEntityNode") or visible.get(dst.get("managedEntity") or "") or by_simple_unique.get(dst.get("managedEntity") or "")
                    tname = entity_table.get(ent_nid or "")
                    if tname:
                        add_edge(dst_id, f"db:table:{tname}", "WRITES_TABLE", "EXTRACTED", f"ORM write via {it['stem']}")
            elif dst_role == "vo":
                rel_type = "CONVERTS_TYPE" if src_role == "convert" else "USES_CONTRACT"
            elif dst_role == "entity":
                if tok == it.get("managedEntity"):
                    continue
                rel_type = "CONVERTS_TYPE" if src_role == "convert" else "USES_ENTITY"
            elif dst_role == "convert":
                rel_type = "USES_CONVERT"
            elif dst_role == "enum":
                rel_type = "USES_ENUM"
            else:
                rel_type = "DEPENDS_ON"
            ev_str = "import+symbol"
            edge_syms: list[str] | None = [tok]
            if rel_type in ("CALLS_REPO_WRITE", "CALLS_REPO"):
                called_m = sorted(it["mapperCalls"].get(tok, ()))
                edge_syms = called_m if called_m else [tok]
            elif rel_type == "DEPENDS_ON":
                called_c = sorted(it.get("collabCalls", {}).get(tok, ()))
                if called_c:
                    ev_str = f"calls:{','.join(called_c[:12])}"
                    edge_syms = called_c
            elif rel_type == "IMPLEMENTS":
                edge_syms = None
            add_edge(nid, dst_id, rel_type, "EXTRACTED", ev_str, edge_syms)

        # Compute per-method database write table attribution (`methodWriteTables`)
        mw_tables: dict[str, set[str]] = collections.defaultdict(set)
        for mname, rtbls in (it.get("methodRawWriteTables") or {}).items():
            mw_tables[mname].update(t for t in rtbls if not known_tables or t in known_tables)
        for mname, mc_map in (it.get("methodMapperCalls") or {}).items():
            for mtype, sql_ids in mc_map.items():
                m_nid = visible.get(mtype) or by_simple_unique.get(mtype)
                if not m_nid or m_nid not in meta_by_id:
                    continue
                m_dst = meta_by_id[m_nid]
                m_ent = (
                    m_dst.get("managedEntityNode")
                    or visible.get(m_dst.get("managedEntity") or "")
                    or by_simple_unique.get(m_dst.get("managedEntity") or "")
                )
                managed_t = entity_table.get(m_ent or "")
                sql_t_map = mapper_sql_write_tables.get(m_nid, {})
                w_sqls = xml_write_methods.get(m_nid, set())
                for sid in sql_ids:
                    if sid in sql_t_map:
                        mw_tables[mname].update(sql_t_map[sid])
                    elif managed_t and (sid.startswith(_ORM_WRITE_PREFIXES) or sid in w_sqls):
                        mw_tables[mname].add(managed_t)
        if mw_tables:
            entity_Nodes[nid]["methodWriteTables"] = {mn: sorted(ts) for mn, ts in mw_tables.items() if ts}

    return entity_Nodes, table_xmls
