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
    r'@TableName\s*\(\s*"`?([A-Za-z0-9_]+)`?"'
    r'|@TableName\s*\([^)]*\bvalue\s*=\s*"`?([A-Za-z0-9_]+)`?"'
    r'|@Table\s*\([^)]*\bname\s*=\s*"`?([A-Za-z0-9_]+)`?"'
)
_TABLE_FIELD_EXIST_FALSE_RE = re.compile(r"@(?:[\w.]+\.)?TableField\s*\([^)]*\bexist\s*=\s*false\b")
_TABLE_FIELD_NAME_RE = re.compile(r'@(?:[\w.]+\.)?TableField\s*\(\s*(?:value\s*=\s*)?"`?([A-Za-z0-9_]+)`?"')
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
_LOMBOK_FIELD_ANNOT_RE = re.compile(r"@(?:lombok\.(?:experimental\.)?)?(?:Data|Getter|Value|FieldDefaults)\b")
_JVM_PKG_FIELD_LINE_RE = re.compile(
    r"^\s*(?!return\b|throw\b|package\b|import\b|class\b|interface\b|enum\b|record\b|"
    r"public\b|private\b|protected\b|static\b|void\b|new\b|if\b|else\b|for\b|while\b|"
    r"switch\b|case\b|default\b|break\b|continue\b|super\b|this\b|assert\b|@)"
    r"(?:final\s+|transient\s+|volatile\s+)*"
    r"([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-zA-Z_]\w*)\s*(?:=[^;]+)?;"
)
_JAVA_PRIMITIVE_TYPES = {"boolean", "byte", "short", "int", "long", "float", "double", "char"}
_JVM_JACKSON_GETTER_RE = re.compile(
    r"^\s*public\s+(?!static\b)(?:final\s+)?([A-Za-z_][\w.<>, ?\[\]]*?)\s+(get|is)([A-Z]\w*)\s*\(\s*\)\s*(?:\{|throws\b)"
)
_MAPSTRUCT_MAPPING_RE = re.compile(
    r'@Mapping\s*\((?=[^)]*\bsource\s*=\s*"([\w.]+)")(?=[^)]*\btarget\s*=\s*"([\w.]+)")[^)]*\)'
)
_MANAGED_ENTITY_RE = re.compile(
    r"\b(?:BaseMapperX?|MPJBaseMapper|MpjBaseMapper|JpaRepository|CrudRepository|PagingAndSortingRepository|MongoRepository)"
    r"\s*<\s*([A-Za-z_]\w*)"
)
_MP_SERVICE_GENERIC_BASES: dict[str, int] = {
    "IService": 0,
    "MPJBaseService": 0,
    "MpjBaseService": 0,
    "ServiceImpl": 1,
    "MPJBaseServiceImpl": 1,
    "MpjBaseServiceImpl": 1,
}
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
    r"(save|saveBatch|saveOrUpdate|saveOrUpdateBatch|update|updateById|updateBatchById|remove|removeById|removeByIds|removeByMap|removeBatchByIds)\s*\("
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

_PY_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*:", re.M)
_PY_TABLENAME_RE = re.compile(r'^\s*__tablename__\s*=\s*["\']([A-Za-z0-9_]+)["\']', re.M)
_PY_FIELD_RE = re.compile(r"^\s+([a-zA-Z_]\w*)\s*(?::\s*([A-Za-z_][\w.\[\], |]*))?\s*(?:=\s*(?:Column|mapped_column|Field)\b.*)?$", re.M)
_PY_FROM_IMPORT_RE = re.compile(r"^\s*from\s+([\w.]+)\s+import\s+([^\n#]+)", re.M)
_PY_WRITE_RE = re.compile(r"\b(?:session|db)\s*\.\s*(?:add|add_all|delete|execute)\s*\(|\b(?:insert|update|delete)\s*\(\s*([A-Z]\w*)")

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


def _extract_jvm_fields(clean_txt: str, record_params: str | None) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    scan_txt = _mask_java_text_blocks(clean_txt)
    if record_params:
        for raw_p in _split_top_level_args(record_params):
            req = bool(_JVM_REQUIRED_ANNOT_RE.search(raw_p))
            jm = _JSON_PROP_NAME_RE.search(raw_p)
            jfmt: dict[str, str] | None = None
            jfm_r = re.search(r"@(?:[\w.]+\.)?JsonFormat\s*\(", raw_p)
            if jfm_r:
                jf_body, _ = _extract_balanced_call_body(raw_p, jfm_r.end() - 1)
                jfmt = _parse_json_format_body(jf_body)
            has_f_deser = False
            f_deser_cls = ""
            jdm_r = re.search(r"@(?:[\w.]+\.)?JsonDeserialize\s*\(", raw_p)
            if jdm_r:
                jd_body, _ = _extract_balanced_call_body(raw_p, jdm_r.end() - 1)
                m_u = re.search(r"\b(?:using|contentUsing)\s*=\s*([\w.]+)\.class\b", jd_body)
                has_f_deser = bool(m_u or re.search(r"\b(?:using|contentUsing)\s*=", jd_body))
                if m_u:
                    f_deser_cls = m_u.group(1).rsplit(".", 1)[-1]
            has_f_ser = False
            f_ser_cls = ""
            jsm_r = re.search(r"@(?:[\w.]+\.)?JsonSerialize\s*\(", raw_p)
            if jsm_r:
                js_body, _ = _extract_balanced_call_body(raw_p, jsm_r.end() - 1)
                m_s = re.search(r"\b(?:using|contentUsing)\s*=\s*([\w.]+)\.class\b", js_body)
                has_f_ser = bool(m_s or re.search(r"\b(?:using|contentUsing)\s*=", js_body))
                if m_s:
                    f_ser_cls = m_s.group(1).rsplit(".", 1)[-1]
            toks = _strip_java_annotations_balanced(raw_p).split()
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
                    if jfmt:
                        fobj["jsonFormat"] = jfmt
                    if has_f_deser:
                        fobj["hasFieldDeserializer"] = True
                        if f_deser_cls:
                            fobj["fieldDeserializerClass"] = f_deser_cls
                    if has_f_ser:
                        fobj["hasFieldSerializer"] = True
                        if f_ser_cls:
                            fobj["fieldSerializerClass"] = f_ser_cls
                    refs = unwrap_dto_type_names(ftype)
                    if refs:
                        fobj["refTypes"] = refs
                    fields.append(fobj)
    pending_col: str | None = None
    pending_persisted = True
    pending_json: str | None = None
    pending_req = False
    pending_ignore = False
    pending_json_format: dict[str, str] | None = None
    pending_field_deser = False
    pending_field_deser_cls = ""
    pending_field_ser = False
    pending_field_ser_cls = ""
    has_lombok_fields = bool(_LOMBOK_FIELD_ANNOT_RE.search(scan_txt))
    brace_depth = 0
    annot_paren_depth = 0
    line_off = 0
    for raw_line in scan_txt.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        cur_line_off = line_off
        line_off += len(raw_line)
        st = line.strip()
        if not st:
            continue
        cur_depth = brace_depth
        was_in_annot = annot_paren_depth > 0
        masked_line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', "", line)
        brace_depth = max(0, brace_depth + masked_line.count("{") - masked_line.count("}"))
        if st.startswith("@") or was_in_annot:
            annot_paren_depth = max(0, annot_paren_depth + masked_line.count("(") - masked_line.count(")"))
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
        if "JsonFormat" in st:
            jfm = re.search(r"@(?:[\w.]+\.)?JsonFormat\s*\(", line)
            if jfm:
                jf_body, _ = _extract_balanced_call_body(scan_txt, cur_line_off + jfm.end() - 1)
                parsed_jf = _parse_json_format_body(jf_body)
                if parsed_jf:
                    pending_json_format = parsed_jf
        if "JsonDeserialize" in st:
            jdm = re.search(r"@(?:[\w.]+\.)?JsonDeserialize\s*\(", line)
            if jdm:
                jd_body, _ = _extract_balanced_call_body(scan_txt, cur_line_off + jdm.end() - 1)
                m_ud = re.search(r"\b(?:using|contentUsing)\s*=\s*([\w.]+)\.class\b", jd_body)
                if m_ud or re.search(r"\b(?:using|contentUsing)\s*=", jd_body):
                    pending_field_deser = True
                    if m_ud:
                        pending_field_deser_cls = m_ud.group(1).rsplit(".", 1)[-1]
        if "JsonSerialize" in st:
            jsm = re.search(r"@(?:[\w.]+\.)?JsonSerialize\s*\(", line)
            if jsm:
                js_body, _ = _extract_balanced_call_body(scan_txt, cur_line_off + jsm.end() - 1)
                m_us = re.search(r"\b(?:using|contentUsing)\s*=\s*([\w.]+)\.class\b", js_body)
                if m_us or re.search(r"\b(?:using|contentUsing)\s*=", js_body):
                    pending_field_ser = True
                    if m_us:
                        pending_field_ser_cls = m_us.group(1).rsplit(".", 1)[-1]
        field_probe_line = _strip_java_annotations_balanced(line) if (st.startswith("@") and annot_paren_depth == 0 and ";" in line) else line
        fm = _JVM_FIELD_LINE_RE.match(field_probe_line)
        if not fm and has_lombok_fields and cur_depth == 1:
            lhs = field_probe_line.split("=", 1)[0]
            if "(" not in lhs and "static " not in lhs:
                cand_fm = _JVM_PKG_FIELD_LINE_RE.match(field_probe_line)
                if cand_fm:
                    c_type = cand_fm.group(1).strip()
                    base_t = c_type.split("<", 1)[0].split("[", 1)[0].rsplit(".", 1)[-1].strip()
                    if base_t and (base_t[0].isupper() or base_t in _JAVA_PRIMITIVE_TYPES):
                        fm = cand_fm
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
                if pending_json_format:
                    fobj["jsonFormat"] = pending_json_format
                if pending_field_deser:
                    fobj["hasFieldDeserializer"] = True
                    if pending_field_deser_cls:
                        fobj["fieldDeserializerClass"] = pending_field_deser_cls
                if pending_field_ser:
                    fobj["hasFieldSerializer"] = True
                    if pending_field_ser_cls:
                        fobj["fieldSerializerClass"] = pending_field_ser_cls
                refs = unwrap_dto_type_names(ftype)
                if refs:
                    fobj["refTypes"] = refs
                fields.append(fobj)
            pending_col = None
            pending_persisted = True
            pending_json = None
            pending_req = False
            pending_ignore = False
            pending_json_format = None
            pending_field_deser = False
            pending_field_deser_cls = ""
            pending_field_ser = False
            pending_field_ser_cls = ""
        elif not pending_ignore and _JVM_JACKSON_GETTER_RE.match(line):
            gm = _JVM_JACKSON_GETTER_RE.match(line)
            assert gm is not None
            gtype, gverb, gtail = gm.group(1).strip(), gm.group(2), gm.group(3)
            if gtype != "void" and gtail != "Class" and not (gverb == "is" and gtype.lower() != "boolean"):
                gprop = gtail[0].lower() + gtail[1:]
                if gprop not in seen:
                    seen.add(gprop)
                    gobj: dict[str, Any] = {
                        "name": gprop,
                        "column": camel_to_snake(gprop),
                        "persisted": False,
                        "type": gtype[:60],
                    }
                    if pending_json and pending_json != gprop:
                        gobj["jsonName"] = pending_json
                    if pending_json_format:
                        gobj["jsonFormat"] = pending_json_format
                    if pending_field_deser:
                        gobj["hasFieldDeserializer"] = True
                    if pending_field_ser:
                        gobj["hasFieldSerializer"] = True
                    refs_g = unwrap_dto_type_names(gtype)
                    if refs_g:
                        gobj["refTypes"] = refs_g
                    fields.append(gobj)
            pending_col = None
            pending_persisted = True
            pending_json = None
            pending_req = False
            pending_ignore = False
            pending_json_format = None
            pending_field_deser = False
            pending_field_ser = False
        elif not st.startswith("@") and not was_in_annot and annot_paren_depth == 0 and st.endswith((";", "{", "}")):
            pending_col = None
            pending_persisted = True
            pending_json = None
            pending_req = False
            pending_ignore = False
            pending_json_format = None
            pending_field_deser = False
            pending_field_ser = False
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


def _extract_jvm_sql_sinks(clean: str) -> tuple[set[str], set[str], set[str], set[str], dict[str, set[str]], dict[str, set[str]]]:
    """Extract SQL tables strictly from JDBC/JPA/MyBatis execution sinks & SQL annotations (never random log strings)."""
    write_tables: set[str] = set()
    read_tables: set[str] = set()
    lock_tables: set[str] = set()
    annot_write_methods: set[str] = set()
    annot_method_writes: dict[str, set[str]] = collections.defaultdict(set)
    annot_method_reads: dict[str, set[str]] = collections.defaultdict(set)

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
            tail = clean[after_idx:after_idx + 240]
            mm = re.search(r"\b([a-zA-Z_]\w*)\s*\(", tail)
            if mm:
                mname_a = mm.group(1)
                if akind in ("Update", "Insert", "Delete") or wt or lt:
                    annot_write_methods.add(mname_a)
                    annot_method_writes[mname_a].update(wt | lt)
                if rt:
                    annot_method_reads[mname_a].update(rt)

    return write_tables, read_tables, lock_tables, annot_write_methods, dict(annot_method_writes), dict(annot_method_reads)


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


_JVM_ENUM_QUAL_REF_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\s*\.\s*([A-Z][A-Z0-9_]{1,48})\b")


def _extract_jvm_enum_constants(clean: str, stem: str) -> list[str]:
    """Extract declared enum constant names from a Java/Kotlin enum declaration (string/char/text-block safe)."""
    m = re.search(rf"\benum\s+{re.escape(stem)}\b[^{{]*\{{", clean)
    if not m:
        return []
    body_tail = clean[m.end() : m.end() + 16000]
    n = len(body_tail)
    stripped_chars: list[str] = []
    d_b = 0
    d_p = 0
    i = 0
    in_q = ""
    while i < n:
        ch = body_tail[i]
        if in_q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = ""
            i += 1
            continue
        if ch == '"' and body_tail.startswith('"""', i):
            end_tb = body_tail.find('"""', i + 3)
            if end_tb == -1:
                break
            i = end_tb + 3
            continue
        if ch in ('"', "'"):
            in_q = ch
            i += 1
            continue
        if ch == "{":
            d_b += 1
        elif ch == "}":
            if d_b == 0:
                break
            d_b -= 1
        elif ch == "(" and d_b == 0:
            d_p += 1
        elif ch == ")" and d_b == 0:
            d_p = max(0, d_p - 1)
        elif ch == ";" and d_b == 0 and d_p == 0:
            break
        elif d_b == 0 and d_p == 0:
            stripped_chars.append(ch)
        i += 1
    out: list[str] = []
    for part in "".join(stripped_chars).split(","):
        # Annotations with `(...)` already had their balanced parens stripped above; remove bare `@Ann` tokens
        p = re.sub(r"@[\w.]+", " ", part).strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,48}", p) and p not in out:
            out.append(p)
    return out[:80]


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


_JACKSON_CONTEXTUAL_BASES = frozenset({
    "ContextualDeserializer", "ContextualSerializer",
    "JSR310DateTimeDeserializerBase", "LocalDateTimeDeserializer", "LocalDateDeserializer",
    "LocalTimeDeserializer", "InstantDeserializer", "YearDeserializer", "YearMonthDeserializer",
    "DateDeserializers", "DateBasedDeserializer", "NumberDeserializers",
    "JSR310FormattedSerializerBase", "LocalDateTimeSerializer", "LocalDateSerializer",
    "LocalTimeSerializer", "DateTimeSerializerBase", "DateSerializer", "CalendarSerializer",
    "NumberSerializers",
})

_JACKSON_SCOPED_NON_MVC_RE = re.compile(
    r"(?:redis|cache|kafka|rocketmq|rabbit|amqp|mqtt|elastic|mongo|clickhouse|influx|pulsar|feign|grpc|avro)",
    re.I,
)
_JACKSON_MVC_OR_GLOBAL_RE = re.compile(
    r"(?:mvc|web|http|jackson.*auto|json.*auto|jsonutils|objectmapperbuilder)",
    re.I,
)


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


def _extract_jvm_jackson_info(
    clean: str,
    stem: str,
    extends_types: set[str],
    implements_types: set[str],
    super_generics: dict[str, list[str]],
    methods: list[dict[str, Any]],
    functions: list[str],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Extract Jackson global deserializer/serializer registrations and custom codec contextual metadata."""
    regs: list[dict[str, Any]] = []
    masked = ""
    if any(tok in clean for tok in ("addDeserializer", "addSerializer", "deserializerByType", "serializerByType")):
        masked = _mask_java_literals(clean)
        # Map simple local/field variable names -> concrete class type for `addDeserializer(T.class, myDeser)`
        var_types: dict[str, str] = {}
        for vm in re.finditer(
            r"\b([a-z_][A-Za-z0-9_]*)\s*=\s*new\s+([A-Za-z_][\w.]*)\s*(?:<[^>]*>)?\s*\(",
            masked,
        ):
            var_types[vm.group(1)] = vm.group(2).rsplit(".", 1)[-1]
        for vm in re.finditer(
            r"\b([A-Z][A-Za-z0-9_]*(?:Serializer|Deserializer|Codec)[A-Za-z0-9_]*)\s+([a-z_][A-Za-z0-9_]*)\b",
            masked,
        ):
            var_types.setdefault(vm.group(2), vm.group(1))
        for rm in re.finditer(
            r"(?<!\w)(?:add(Deserializer|Serializer)|(deserializer|serializer)ByType)\s*\(",
            masked,
        ):
            rkind = (rm.group(1) or rm.group(2) or "").lower()
            body, _ = _extract_balanced_call_body(clean, rm.end() - 1)
            args = _split_top_level_args(body)
            if len(args) < 2:
                continue
            tm = re.search(r"\b([A-Za-z_][\w.]*)\.class\b", args[0])
            if not tm:
                continue
            target_type = tm.group(1).rsplit(".", 1)[-1]
            arg1 = args[1].strip()
            handler_cls = ""
            m_new = re.search(r"\bnew\s+([A-Za-z_][\w.]*)\s*(?:<[^>]*>)?\s*\(", arg1)
            if m_new:
                handler_cls = m_new.group(1).rsplit(".", 1)[-1]
            else:
                m_inst = re.search(
                    r"\b([A-Za-z_][\w.]*)\s*\.\s*(?:(?:INSTANCE|DEFAULT|SINGLETON)\b|getInstance\s*\(\s*\))",
                    arg1,
                )
                if m_inst:
                    handler_cls = m_inst.group(1).rsplit(".", 1)[-1]
                elif re.fullmatch(r"[a-z_][A-Za-z0-9_]*", arg1) and arg1 in var_types:
                    handler_cls = var_types[arg1]
            if not handler_cls:
                continue
            ln = clean.count("\n", 0, rm.start()) + 1
            enc_m = ""
            for ms in methods:
                if int(ms.get("startLine") or 0) <= ln <= int(ms.get("endLine") or 0):
                    enc_m = str(ms.get("name") or "")
                    break
            # Check enclosing method name first so `redisObjectMapper()` inside `JacksonAutoConfiguration` is scoped_non_mvc
            if enc_m and _JACKSON_SCOPED_NON_MVC_RE.search(enc_m) and not _JACKSON_MVC_OR_GLOBAL_RE.search(enc_m):
                scope_hint = "scoped_non_mvc"
            elif _JACKSON_SCOPED_NON_MVC_RE.search(stem) and not _JACKSON_MVC_OR_GLOBAL_RE.search(stem):
                scope_hint = "scoped_non_mvc"
            else:
                scope_hint = "global_or_mvc"
            regs.append({
                "kind": rkind,
                "targetType": target_type,
                "handlerClass": handler_cls,
                "scopeHint": scope_hint,
                "enclosingMethod": enc_m,
                "line": ln,
            })

    codec_info: dict[str, Any] | None = None
    deser_bases = {"JsonDeserializer", "StdDeserializer", "StdScalarDeserializer"}
    ser_bases = {"JsonSerializer", "StdSerializer", "StdScalarSerializer"}
    all_sup = extends_types | implements_types
    is_deser_cls = bool(all_sup & deser_bases) or any(s.endswith("Deserializer") for s in extends_types)
    is_ser_cls = (not is_deser_cls) and (bool(all_sup & ser_bases) or any(s.endswith("Serializer") for s in extends_types))
    if is_deser_cls or is_ser_cls:
        ckind = "deserializer" if is_deser_cls else "serializer"
        target_t = ""
        for sup_nm, g_args in super_generics.items():
            if sup_nm.endswith(("Deserializer", "Serializer")) and g_args:
                cand_t = str(g_args[0]).strip().split("<", 1)[0].rsplit(".", 1)[-1]
                if cand_t and cand_t not in ("?", "Object", "T"):
                    target_t = cand_t
                    break
        is_ctx = bool(all_sup & _JACKSON_CONTEXTUAL_BASES) or ("createContextual" in functions)
        if not masked:
            masked = _mask_java_literals(clean)
        has_zero_fb = bool(
            ckind == "deserializer"
            and re.search(r"\.\s*getValueAs(?:Long|Int|Double)\s*\(", masked)
        )
        calls_ffo = bool(re.search(r"\bfindFormatOverrides\s*\(", masked))
        codec_info = {
            "kind": ckind,
            "targetType": target_t,
            "isContextual": is_ctx,
            "hasZeroFallbackRisk": has_zero_fb,
            "callsFindFormatOverrides": calls_ffo,
        }
    return regs[:24], codec_info


def _extract_java_switch_case_labels(masked_body: str) -> tuple[dict[str, list[str]], list[str]]:
    """Extract only depth-0 `case` labels from a masked Java switch body (ignores body constants & nested switches)."""
    by_enum: dict[str, list[str]] = collections.defaultdict(list)
    bare_csts: list[str] = []
    i, n = 0, len(masked_body)
    d_b = 0
    case_re = re.compile(
        r"case\s+((?:(?:[A-Z][A-Za-z0-9_]+\.)?[A-Z][A-Z0-9_]{1,48})(?:\s*,\s*(?:[A-Z][A-Za-z0-9_]+\.)?[A-Z][A-Z0-9_]{1,48})*)\s*(?::|->)"
    )
    while i < n:
        ch = masked_body[i]
        if ch == "{":
            d_b += 1
            i += 1
            continue
        if ch == "}":
            d_b = max(0, d_b - 1)
            i += 1
            continue
        if d_b == 0 and masked_body.startswith("case", i) and (i == 0 or not (masked_body[i - 1].isalnum() or masked_body[i - 1] == "_")):
            cm = case_re.match(masked_body, i)
            if cm:
                for part in cm.group(1).split(","):
                    tok = part.strip()
                    if not tok:
                        continue
                    if "." in tok:
                        enm, cst = tok.rsplit(".", 1)
                        if cst not in by_enum[enm]:
                            by_enum[enm].append(cst)
                    elif tok not in bare_csts:
                        bare_csts.append(tok)
                i = cm.end()
                continue
        i += 1
    return by_enum, bare_csts


def _extract_jvm_enum_dispatches(clean: str) -> list[dict[str, Any]]:
    """Extract `Map.of`/`Set.of`/`EnumSet.of`/`switch` blocks dispatching over constants of an `*Enum` class."""
    masked = _mask_java_literals(clean)
    out: list[dict[str, Any]] = []
    for mm in re.finditer(r"\b(Map|Set|EnumSet)\s*\.\s*(?:ofEntries|of)\s*\(", masked):
        head = mm.group(1)
        open_p = mm.end() - 1
        body, _ = _extract_balanced_call_body(masked, open_p)
        if not body:
            continue
        by_enum: dict[str, list[str]] = collections.defaultdict(list)
        for em in _JVM_ENUM_QUAL_REF_RE.finditer(body):
            enm, cst = em.group(1), em.group(2)
            if cst not in by_enum[enm]:
                by_enum[enm].append(cst)
        ln = masked.count("\n", 0, mm.start()) + 1
        min_c = 2 if head == "EnumSet" else 3
        dkind = "map" if head == "Map" else "set"
        for enm, csts in by_enum.items():
            if len(csts) >= min_c:
                out.append({"enum": enm, "constants": csts, "line": ln, "kind": dkind})
        if len(out) >= 16:
            break
    if "switch" in masked and len(out) < 16:
        for sm in re.finditer(r"\bswitch\s*\(", masked):
            _, after_p = _extract_balanced_call_body(masked, sm.end() - 1)
            j = after_p
            while j < len(masked) and masked[j].isspace():
                j += 1
            if j >= len(masked) or masked[j] != "{":
                continue
            body, _ = _extract_balanced_delim(masked, j, "{", "}")
            if not body:
                continue
            by_enum_sw, bare_csts = _extract_java_switch_case_labels(body)
            ln = masked.count("\n", 0, sm.start()) + 1
            if by_enum_sw:
                for enm, csts in by_enum_sw.items():
                    if len(csts) >= 3:
                        out.append({"enum": enm, "constants": csts[:60], "line": ln, "kind": "switch"})
            elif len(bare_csts) >= 3:
                out.append({"enum": "", "constants": bare_csts[:60], "line": ln, "kind": "switch"})
            if len(out) >= 16:
                break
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
    matched_stem_decl = False
    for dm in _JVM_DECL_RE.finditer(clean):
        k, nm, tparams_p, rparams, ext_p, imp_p = (
            dm.group(1), dm.group(2), dm.group(3), dm.group(4), dm.group(5) or "", dm.group(6) or ""
        )
        if nm == stem or decl_name == stem:
            kind, decl_name, type_params_raw, record_params, ext_str, imp_str = k, nm, tparams_p, rparams, ext_p, imp_p
            if nm == stem:
                matched_stem_decl = True
                break
    # Balanced fallback for Java `record` / Kotlin primary constructors whose parameter annotations contain nested `(...)`
    if not matched_stem_decl and ("record " in clean or "class " in clean):
        for rm in re.finditer(r"\b(record|class)\s+([A-Za-z_]\w*)(?:\s*<([^{;(]*?)>)?\s*\(", clean):
            rk, rnm, rtparams = rm.group(1), rm.group(2), rm.group(3)
            if rnm != stem:
                continue
            rbody, after_rp = _extract_balanced_call_body(clean, rm.end() - 1)
            tail_hdr = clean[after_rp : after_rp + 400]
            hm_tail = re.match(
                r"(?:\s+extends\s+([^{;]+?))?(?:\s+implements\s+([^{;]+?))?\s*\{",
                tail_hdr,
            )
            if hm_tail:
                kind = rk
                decl_name = rnm
                type_params_raw = rtparams
                record_params = rbody
                ext_str = hm_tail.group(1) or ""
                imp_str = hm_tail.group(2) or ""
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

    mp_service_entity_param_idx: int | None = None
    mp_service_entity: str | None = None
    for sup_nm, p_idx in _MP_SERVICE_GENERIC_BASES.items():
        g_args = super_generics.get(sup_nm)
        if g_args and p_idx < len(g_args) and g_args[p_idx]:
            cand_ent = g_args[p_idx]
            if cand_ent in type_params:
                mp_service_entity_param_idx = type_params.index(cand_ent)
            else:
                mp_service_entity = cand_ent
            break

    is_abstract = bool(kind == "interface" or re.search(rf"\babstract\s+class\s+{re.escape(stem)}\b", clean))

    def _clean_super_names(clause_s: str) -> set[str]:
        s_generics = _parse_super_generics(clause_s)
        names = {
            t for t in _UPPER_IDENT_RE.findall(clause_s)
            if t not in _IGNORE_SUPERTYPES and t != stem and t not in type_params
        }
        if managed_entity:
            names.discard(managed_entity)
        if mp_service_entity:
            names.discard(mp_service_entity)
        for g_args in s_generics.values():
            for ga in g_args:
                if ga:
                    names.discard(ga)
        return names

    extends_types = _clean_super_names(ext_str)
    implements_types = _clean_super_names(imp_str)
    super_types = extends_types | implements_types
    enum_constants = _extract_jvm_enum_constants(clean, stem) if kind == "enum" else []
    enum_dispatches = (
        _extract_jvm_enum_dispatches(clean)
        if any(tok in clean for tok in ("Map.of", "Set.of", "EnumSet.of", "switch"))
        else []
    )

    tm = _TABLE_NAME_RE.search(clean)
    explicit_table = (tm.group(1) or tm.group(2) or tm.group(3)).lower() if tm else None

    low_jvm_rel = f"/{rel.lower()}"
    is_data_model_path = any(
        seg in low_jvm_rel
        for seg in ("/model/", "/models/", "/domain/", "/pojo/", "/bean/", "/vo/", "/dto/", "/bo/", "/entity/", "/entities/", "/dataobject/")
    )
    fields: list[dict[str, Any]] = []
    if role in ("entity", "vo") or kind == "record" or is_data_model_path or (role == "component" and kind == "class" and not is_controller):
        fields = _extract_jvm_fields(clean, record_params)
    mappings: list[tuple[str, str]] = []
    mapping_specs: list[dict[str, Any]] = []
    if role == "convert":
        for m_ms in _MAPSTRUCT_MAPPING_RE.finditer(clean):
            s_f, t_f = m_ms.group(1), m_ms.group(2)
            mappings.append((s_f, t_f))
            # Scan forward past stacked @Mapping/@Mappings annotations to the converter method signature
            tail_ms = clean[m_ms.end() : m_ms.end() + 900]
            sig_m = re.search(
                r"(?:^|\n)\s*(?:default\s+|public\s+|protected\s+)?([A-Za-z_][\w.<>, ?\[\]]+?)\s+[a-zA-Z_]\w*\s*\(([^)]{1,400})\)\s*(?:;|\{|throws\b)",
                tail_ms,
            )
            src_ts = unwrap_dto_type_names(sig_m.group(2)) if sig_m else []
            tgt_ts = unwrap_dto_type_names(sig_m.group(1)) if sig_m else []
            mapping_specs.append({
                "source": s_f,
                "target": t_f,
                "sourceTypes": src_ts,
                "targetTypes": tgt_ts,
            })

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
        for meth in re.findall(r"\bgetBaseMapper\s*\(\s*\)\s*\.\s*([a-zA-Z_]\w*)\s*\(", clean):
            for im in inherited_mappers:
                mapper_calls[im].add(meth)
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
    raw_w, raw_r, raw_l, annot_w_methods, annot_m_writes, annot_m_reads = _extract_jvm_sql_sinks(clean)
    const_strings = extract_jvm_const_strings(clean, stem, kind)
    m_data = extract_jvm_methods(
        clean, kind, stem, mapper_vars, collab_vars, inherited_mappers,
        _MP_ISERVICE_WRITE_CALL_RE, _MP_LAMBDA_WRITE_RE, _extract_jvm_sql_sinks,
        has_mp_service=bool(mp_service_entity or inherited_mappers),
    )
    ast_jvm = enrich_java_with_ast(txt, stem)
    if ast_jvm is not None:
        if ast_jvm["methods"]:
            prev_by_key: dict[tuple[str, int], dict[str, Any]] = {}
            prev_by_name_list: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
            for pm in m_data["methods"]:
                prev_by_key[(pm["name"], int(pm.get("startLine") or 0))] = pm
                prev_by_name_list[pm["name"]].append(pm)
            merged_methods: list[dict[str, Any]] = []
            for am in ast_jvm["methods"]:
                rec_m = dict(am)
                asl = int(am.get("startLine") or 0)
                prev_m = prev_by_key.get((am["name"], asl))
                if prev_m is None:
                    cands_m = prev_by_name_list.get(am["name"]) or []
                    near = [pm for pm in cands_m if abs(int(pm.get("startLine") or 0) - asl) <= 3]
                    if near:
                        prev_m = min(near, key=lambda pm: abs(int(pm.get("startLine") or 0) - asl))
                    elif len(cands_m) == 1:
                        prev_m = cands_m[0]
                if prev_m:
                    for extra_k in ("isOverride", "visibility", "isAbstract", "simpleReturn", "mapKeys"):
                        if extra_k in prev_m:
                            rec_m[extra_k] = prev_m[extra_k]
                merged_methods.append(rec_m)
            m_data["methods"] = merged_methods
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
    jackson_regs, jackson_codec = _extract_jvm_jackson_info(
        clean, stem, extends_types, implements_types, super_generics, m_data["methods"], m_data["functions"]
    )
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
        "extendsTypes": extends_types,
        "implementsTypes": implements_types,
        "isAbstract": is_abstract,
        "enumConstants": enum_constants,
        "enumDispatches": enum_dispatches,
        "jacksonRegistrations": jackson_regs,
        "jacksonCodecInfo": jackson_codec,
        "guardCallPairs": m_data.get("guardCallPairs", []),
        "managedEntity": managed_entity,
        "mpServiceEntity": mp_service_entity,
        "mpServiceEntityParamIdx": mp_service_entity_param_idx,
        "explicitTable": explicit_table,
        "fields": fields,
        "mappings": mappings,
        "mappingSpecs": mapping_specs,
        "mapperCalls": dict(mapper_calls),
        "collabCalls": dict(collab_calls),
        "rawSqlWriteTables": sorted(raw_w),
        "rawSqlReadTables": sorted(raw_r),
        "rawSqlLockTables": sorted(raw_l),
        "annotWriteMethods": sorted(annot_w_methods),
        "annotMethodWriteTables": {k: sorted(v) for k, v in annot_m_writes.items() if v},
        "annotMethodReadTables": {k: sorted(v) for k, v in annot_m_reads.items() if v},
        "constStrings": const_strings,
        "methods": m_data["methods"],
        "functions": m_data["functions"],
        "functionCalls": m_data["functionCalls"],
        "methodMapperCalls": m_data["methodMapperCalls"],
        "methodCollabCalls": m_data["methodCollabCalls"],
        "methodRawWriteTables": m_data["methodRawWriteTables"],
        "methodMpSelfWrites": m_data["methodMpSelfWrites"],
        "asyncMethods": m_data["asyncMethods"],
        "afterCommitMethods": m_data["afterCommitMethods"],
        "afterCommitCalls": m_data["afterCommitCalls"],
        "eventsPub": ch_data["eventsPub"],
        "eventsSub": ch_data["eventsSub"],
        "cachesRead": ch_data["cachesRead"],
        "cachesEvict": ch_data["cachesEvict"],
        "locks": ch_data["locks"],
        "permsCheck": ch_data["permsCheck"],
        "configsRead": ch_data["configsRead"],
        "dlxForwards": ch_data["dlxForwards"],
        "isAspect": ch_data["isAspect"],
        "springBeanName": ch_data.get("springBeanName", ""),
        "aopPointcuts": ch_data.get("aopPointcuts", {}),
        "aopAdvices": ch_data["aopAdvices"],
        "aopRawAdvices": ch_data.get("aopRawAdvices", []),
        "aopAnnotationsUsed": ch_data["aopAnnotationsUsed"],
        "tokens": tokens,
    }


def parse_mapper_xml_v2(txt: str, rel: str) -> dict[str, Any]:
    clean = _XML_COMMENT_RE.sub(" ", txt)
    ns_m = _XML_NS_RE.search(clean)
    ns = ns_m.group(1).strip() if ns_m else ""
    frags = {m.group(1).strip(): m.group(2) for m in _XML_FRAG_RE.finditer(clean)}
    external_include_refs: list[str] = []
    seen_ext_inc: set[str] = set()
    for im in _XML_INCLUDE_RE.finditer(clean):
        refid = im.group(1).strip()
        if not refid:
            continue
        local_id = refid.rsplit(".", 1)[-1]
        is_cross_ns = "." in refid and (not ns or refid.rsplit(".", 1)[0] != ns)
        if is_cross_ns or local_id not in frags:
            if refid not in seen_ext_inc:
                seen_ext_inc.add(refid)
                external_include_refs.append(refid)

    def expand_includes(sql_body: str) -> str:
        cur = sql_body
        for _ in range(2):
            def _sub_local(m: re.Match[str]) -> str:
                ref = m.group(1).strip()
                if "." in ref and (not ns or ref.rsplit(".", 1)[0] != ns):
                    return m.group(0)
                lid = ref.rsplit(".", 1)[-1]
                return (" " + frags[lid] + " ") if lid in frags else m.group(0)

            nxt = _XML_INCLUDE_RE.sub(_sub_local, cur)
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
    raw_statements: list[list[str]] = []

    for sm in _XML_STMT_RE.finditer(clean):
        tag, sid, raw_body = sm.group(1).lower(), sm.group(2).strip(), sm.group(3)
        body = expand_includes(raw_body)
        if _XML_INCLUDE_RE.search(body):
            raw_statements.append([tag, sid, body[:6000]])
        sql_ids.add(sid)
        if tag in ("insert", "update", "delete"):
            write_sql_ids.add(sid)
            wt = {t.lower() for t in _SQL_WRITE_TABLE_RE.findall(body) if t.lower() not in _SQL_KEYWORDS_BLACKLIST}
            for t in wt:
                write_tables[t].add(sid)
            for t in {t.lower() for t in _SQL_READ_TABLE_RE.findall(body) if t.lower() not in _SQL_KEYWORDS_BLACKLIST} - wt:
                read_tables[t].add(sid)
        else:
            rt = {t.lower() for t in _SQL_READ_TABLE_RE.findall(body) if t.lower() not in _SQL_KEYWORDS_BLACKLIST}
            is_lock = bool(re.search(r"\bFOR\s+UPDATE\b", body, re.I))
            if is_lock:
                lock_sql_ids.add(sid)
            for t in rt:
                read_tables[t].add(sid)
                if is_lock:
                    lock_tables[t].add(sid)

    # Fallback if statements used unclosed/unusual formatting
    all_tables = sorted(
        t for t in (
            set(read_tables) | set(write_tables)
            | {t.lower() for t in _SQL_READ_TABLE_RE.findall(clean)}
            | {t.lower() for t in _SQL_WRITE_TABLE_RE.findall(clean)}
        )
        if t not in _SQL_KEYWORDS_BLACKLIST
    )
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
    out_xml: dict[str, Any] = {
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
    if frags:
        out_xml["sqlFragments"] = {fid: expand_includes(body).strip()[:4000] for fid, body in frags.items() if body.strip()}
    if external_include_refs:
        out_xml["includeRefs"] = external_include_refs
    if raw_statements:
        out_xml["rawStatements"] = raw_statements
    return out_xml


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
    clean_rel = rel.split(":", 1)[1] if (":" in rel and not Path(rel).drive) else rel
    parts = list(Path(clean_rel).with_suffix("").parts)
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
        "file": rel, "role": role, "tables": tables, "classTables": {}, "fields": fields[:60], "imports": imports,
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
    router_includes: list[dict[str, str]] = []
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
    class_tables: dict[str, str] = {}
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
                        py_refs = unwrap_dto_type_names(t_str)
                        if py_refs:
                            f_entry["refTypes"] = py_refs
                        if "list[" in t_str.lower() or "sequence[" in t_str.lower() or "set[" in t_str.lower():
                            f_entry["isArray"] = True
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
                if tname:
                    class_tables[node.name] = tname
                    if tname not in tables:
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

    # Track local variable -> ModelClass bindings so `session.add(db_item)` / `session.delete(item)` resolve exact writeSymbols
    var_model_types: dict[str, set[str]] = collections.defaultdict(set)

    def _record_py_var_type(vname: str, expr: ast.AST | None) -> None:
        if not vname or expr is None:
            return
        if isinstance(expr, ast.Call):
            fn_s = _ast_name(expr.func)
            parts = fn_s.split(".")
            if parts and parts[0][:1].isupper():
                var_model_types[vname].add(parts[0])
            elif len(parts) >= 2 and parts[-2][:1].isupper():
                var_model_types[vname].add(parts[-2])
            elif parts and parts[-1] in ("get", "scalar", "scalars", "first", "one", "one_or_none") and expr.args:
                for a0 in expr.args[:1]:
                    for sub_a in ast.walk(a0):
                        if isinstance(sub_a, ast.Name) and sub_a.id[:1].isupper():
                            var_model_types[vname].add(sub_a.id)

    for vnode in ast.walk(tree):
        if isinstance(vnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg_n in list(vnode.args.args) + list(vnode.args.kwonlyargs):
                if arg_n.annotation is not None and hasattr(ast, "unparse"):
                    for dt in unwrap_dto_type_names(ast.unparse(arg_n.annotation)):
                        if dt[:1].isupper():
                            var_model_types[arg_n.arg].add(dt)
        elif isinstance(vnode, ast.Assign):
            for tgt in vnode.targets:
                if isinstance(tgt, ast.Name):
                    _record_py_var_type(tgt.id, vnode.value)
        elif isinstance(vnode, ast.AnnAssign) and isinstance(vnode.target, ast.Name):
            if vnode.annotation is not None and hasattr(ast, "unparse"):
                for dt in unwrap_dto_type_names(ast.unparse(vnode.annotation)):
                    if dt[:1].isupper():
                        var_model_types[vnode.target.id].add(dt)
            _record_py_var_type(vnode.target.id, vnode.value)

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
                        "routerVar": recv,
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
                        endpoints.append({"method": mth, "path": full_p, "controller": stem, "handler": node.name, "file": rel, "parser": "ast", "routerVar": recv})
        elif isinstance(node, ast.Call):
            cname = _ast_name(node.func)
            csimple = cname.rsplit(".", 1)[-1]
            # FastAPI `app.include_router(sub_router, prefix="/risk/v2")` / Flask `app.register_blueprint(bp, url_prefix=...)`
            if csimple in ("include_router", "register_blueprint") and node.args:
                parent_v = cname.rsplit(".", 1)[0] if "." in cname else ""
                tgt_expr = _ast_name(node.args[0])
                inc_pref = ""
                for kw in node.keywords:
                    if kw.arg in ("prefix", "url_prefix"):
                        inc_pref = _ast_const_str(kw.value) or ""
                if tgt_expr:
                    eff_pref = "/" + "/".join(p.strip("/") for p in (router_prefixes.get(parent_v, ""), inc_pref) if p.strip("/"))
                    router_includes.append({
                        "parentVar": parent_v,
                        "targetExpr": tgt_expr,
                        "prefix": eff_pref if eff_pref != "/" else "",
                    })
            # Django urls.py: path("orders/<int:id>/", view)
            if csimple in ("path", "re_path") and rel.endswith("urls.py") and len(node.args) >= 2:
                raw_u = _ast_const_str(node.args[0])
                second_name = _ast_name(node.args[1])
                if raw_u is not None and not second_name.endswith("include"):
                    norm_u = "/" + _PY_DJANGO_PATH_PARAM_RE.sub(r"{\1}", raw_u).strip("/")
                    endpoints.append({"method": "ANY", "path": norm_u, "controller": stem, "file": rel, "parser": "ast"})
            # ORM writes & reads (resolve direct Model symbols and local typed variables like `session.add(db_item)`)
            arg_caps: set[str] = set()
            for a in node.args:
                for n in ast.walk(a):
                    if isinstance(n, ast.Name):
                        if n.id[:1].isupper():
                            arg_caps.add(n.id)
                        elif n.id in var_model_types:
                            arg_caps |= var_model_types[n.id]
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
        "classTables": class_tables,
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
        "routerIncludes": router_includes,
        "routerPrefixes": router_prefixes,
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
                pending_calls.append(pend_rec)
            continue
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
        "exportedUrlConsts": exported_url_consts,
        "localUrlConsts": url_consts,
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
        rec: dict[str, Any] = {"callee": callee, "args": cargs}
        if enclosing_fn:
            rec["fnName"] = enclosing_fn
        if dtos:
            rec["dtoTypes"] = dtos[:6]
        if resp_dtos:
            rec["responseDtoTypes"] = resp_dtos[:6]
        out.append(rec)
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
    navigations: list[str] = []
    if has_routes:
        http_calls, http_stats = [], {
            "unresolvedHttpCalls": 0, "customFactoryCalls": 0,
            "exportedUrlConsts": {}, "localUrlConsts": {}, "pendingConstExprs": [], "pendingHttpCalls": [],
        }
    else:
        http_calls, http_stats = extract_ts_http_calls_with_stats(clean, ts_ch["methodSpans"], imported_names=imp_local_names)
        local_http_helpers, exported_http_helpers = _extract_ts_http_helpers(clean)
        norm_extra_h = _normalize_profile_http_helpers(extra_http_helpers)
        pending_helper_calls = _extract_ts_candidate_helper_calls(
            clean, ts_ch["methodSpans"],
            imp_local_names | set(local_http_helpers.keys()),
            extra_helper_names=set(norm_extra_h.keys()),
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
        still_pending: list[dict[str, Any]] = []
        newly_ok = 0
        for pc in p_calls:
            raw_u = _resolve_fe_url_expr(pc["urlExpr"], merged)
            if raw_u:
                ckey = (pc["verb"], raw_u, pc.get("fnName", ""))
                if ckey not in seen_calls_by_node[nid]:
                    seen_calls_by_node[nid].add(ckey)
                    newly_ok += 1
                    resolved_fe_calls.append({
                        "srcNode": nid,
                        "repo": repo_al,
                        "file": rel,
                        "verb": pc["verb"],
                        "raw": raw_u,
                        "norm": normalize_url_fn(raw_u, strip_pfxs),
                        "fnName": pc.get("fnName", ""),
                        "dtoTypes": pc.get("dtoTypes") or [],
                        "responseDtoTypes": pc.get("responseDtoTypes") or [],
                    })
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
            resolved_fe_calls.append({
                "srcNode": nid,
                "repo": repo_al,
                "file": rel,
                "verb": verb,
                "raw": raw_u,
                "norm": normalize_url_fn(raw_u, strip_pfxs),
                "fnName": fn_nm,
                "dtoTypes": hc.get("dtoTypes") or [],
                "responseDtoTypes": hc.get("responseDtoTypes") or [],
            })
        if newly_h > 0:
            if info.get("role") in ("ts_module", "fe_module"):
                info["role"] = "fe_api"
            tel = dict(info.get("apiTelemetry") or {"isApiModule": True, "extractedCalls": 0, "unresolvedCalls": 0, "customFactoryCalls": 0})
            tel["isApiModule"] = True
            tel["extractedCalls"] = int(tel.get("extractedCalls") or 0) + newly_h
            info["apiTelemetry"] = tel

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


def wire_jvm_and_xml_edges(
    jvm_items: list[dict[str, Any]],
    mapper_xmls: dict[str, dict[str, Any]],
    known_tables: set[str],
    add_edge: Any,
    table_prefixes: list[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    """Assign collision-free entity IDs to all JVM production types and wire typed + READ/WRITE edges."""
    tbl_pfxs = [p.strip().lower() for p in (table_prefixes or ()) if p and p.strip()]
    # Expand cross-XML `<include refid="namespace.fragId"/>` across all mapper XMLs before wiring table edges
    global_xml_frags_by_ns: dict[str, dict[str, tuple[str, str]]] = collections.defaultdict(dict)
    global_xml_frags_by_id: dict[str, list[tuple[str, str, str]]] = collections.defaultdict(list)
    for xkey, xi in mapper_xmls.items():
        xns = xi.get("namespace") or ""
        for fid, fbody in (xi.get("sqlFragments") or {}).items():
            if xns:
                global_xml_frags_by_ns[xns][fid] = (fbody, xkey)
            global_xml_frags_by_id[fid].append((xns, fbody, xkey))

    def _resolve_xml_frag(refid: str, cur_ns: str, local_frags: dict[str, str]) -> tuple[str, str] | None:
        if "." in refid:
            r_ns, r_fid = refid.rsplit(".", 1)
            hit = global_xml_frags_by_ns.get(r_ns, {}).get(r_fid)
            if hit:
                return hit
            # Allow short mapper-class prefix (e.g. CommonSqlMapper.baseCols)
            cands = [(b, k) for n, b, k in global_xml_frags_by_id.get(r_fid, ()) if n.endswith("." + r_ns) or n == r_ns]
            if len(cands) == 1:
                return cands[0]
            return None
        if refid in local_frags:
            return local_frags[refid], ""
        if cur_ns and refid in global_xml_frags_by_ns.get(cur_ns, {}):
            return global_xml_frags_by_ns[cur_ns][refid]
        cands_id = global_xml_frags_by_id.get(refid) or []
        if len(cands_id) == 1:
            return cands_id[0][1], cands_id[0][2]
        return None

    for xkey, xi in mapper_xmls.items():
        inc_refs = xi.get("includeRefs") or ()
        raw_stmts = xi.get("rawStatements") or ()
        if not inc_refs and not raw_stmts:
            continue
        cur_ns = xi.get("namespace") or ""
        local_frags = xi.get("sqlFragments") or {}
        prov_syms: dict[str, set[str]] = collections.defaultdict(set)
        for refid in inc_refs:
            res_f = _resolve_xml_frag(refid, cur_ns, local_frags)
            if res_f and res_f[1] and res_f[1] != xkey:
                prov_syms[res_f[1]].add(refid.rsplit(".", 1)[-1])
        for prov_key, fids in sorted(prov_syms.items()):
            add_edge(f"be:xml:{xkey}", f"be:xml:{prov_key}", "DEPENDS_ON", "EXTRACTED", "cross-XML <include>", sorted(fids))
        if raw_stmts:
            rt_map = {k: set(v) for k, v in (xi.get("readTables") or {}).items()}
            wt_map = {k: set(v) for k, v in (xi.get("writeTables") or {}).items()}
            lt_map = {k: set(v) for k, v in (xi.get("lockTables") or {}).items()}
            p_props = set(xi.get("paramProps") or ())
            for tag, sid, raw_b in raw_stmts:
                cur_b = raw_b
                for _ in range(3):
                    def _sub_cross(m: re.Match[str]) -> str:
                        rf = m.group(1).strip()
                        hit = _resolve_xml_frag(rf, cur_ns, local_frags)
                        if not hit:
                            return " "
                        if hit[1] and hit[1] != xkey:
                            prov_syms[hit[1]].add(rf.rsplit(".", 1)[-1])
                        return " " + hit[0] + " "

                    nxt_b = _XML_INCLUDE_RE.sub(_sub_cross, cur_b)
                    if nxt_b == cur_b:
                        break
                    cur_b = nxt_b
                p_props.update(p.split(".", 1)[-1] for p in _XML_PARAM_RE.findall(cur_b) if p)
                if tag in ("insert", "update", "delete"):
                    wt = {t.lower() for t in _SQL_WRITE_TABLE_RE.findall(cur_b) if t.lower() not in _SQL_KEYWORDS_BLACKLIST}
                    for t in wt:
                        wt_map.setdefault(t, set()).add(sid)
                    for t in {t.lower() for t in _SQL_READ_TABLE_RE.findall(cur_b) if t.lower() not in _SQL_KEYWORDS_BLACKLIST} - wt:
                        rt_map.setdefault(t, set()).add(sid)
                else:
                    rt = {t.lower() for t in _SQL_READ_TABLE_RE.findall(cur_b) if t.lower() not in _SQL_KEYWORDS_BLACKLIST}
                    is_lk = bool(re.search(r"\bFOR\s+UPDATE\b", cur_b, re.I))
                    if is_lk:
                        xi["lockSqlIds"] = sorted(set(xi.get("lockSqlIds") or ()) | {sid})
                    for t in rt:
                        rt_map.setdefault(t, set()).add(sid)
                        if is_lk:
                            lt_map.setdefault(t, set()).add(sid)
            for prov_key, fids in sorted(prov_syms.items()):
                add_edge(f"be:xml:{xkey}", f"be:xml:{prov_key}", "DEPENDS_ON", "EXTRACTED", "cross-XML <include>", sorted(fids))
            xi["readTables"] = {t: sorted(ids) for t, ids in rt_map.items()}
            xi["writeTables"] = {t: sorted(ids) for t, ids in wt_map.items()}
            xi["lockTables"] = {t: sorted(ids) for t, ids in lt_map.items()}
            xi["tables"] = sorted(set(xi.get("tables") or ()) | set(rt_map) | set(wt_map) | set(lt_map))
            xi["paramProps"] = sorted(p_props)

    xml_all_tables: set[str] = {
        t for xi in mapper_xmls.values() for t in (xi.get("tables") or ())
        if t and t not in _SQL_KEYWORDS_BLACKLIST
    }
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
        if it.get("mappingSpecs"):
            node_info["mappingSpecs"] = it["mappingSpecs"]
        if it.get("functions"):
            node_info["functions"] = it["functions"]
        if it.get("methods"):
            node_info["methodSpans"] = it["methods"]
        if it.get("functionCalls"):
            node_info["functionCalls"] = {k: list(v) for k, v in it["functionCalls"].items()}
        if it.get("methodCollabCalls"):
            node_info["methodCollabCalls"] = {
                mn: {ct: list(ms) for ct, ms in mp.items()}
                for mn, mp in it["methodCollabCalls"].items()
            }
        if it.get("methodMapperCalls"):
            node_info["methodMapperCalls"] = {
                mn: {mt: list(ms) for mt, ms in mp.items()}
                for mn, mp in it["methodMapperCalls"].items()
            }
        if it.get("annotWriteMethods"):
            node_info["annotWriteMethods"] = list(it["annotWriteMethods"])
        if it.get("annotMethodWriteTables"):
            node_info["annotMethodWriteTables"] = {k: list(v) for k, v in it["annotMethodWriteTables"].items()}
        if it.get("annotMethodReadTables"):
            node_info["annotMethodReadTables"] = {k: list(v) for k, v in it["annotMethodReadTables"].items()}
        if it.get("asyncMethods"):
            node_info["asyncMethods"] = list(it["asyncMethods"])
        if it.get("afterCommitMethods"):
            node_info["afterCommitMethods"] = list(it["afterCommitMethods"])
        if it.get("extendsTypes"):
            node_info["extendsTypes"] = sorted(it["extendsTypes"])
        if it.get("implementsTypes"):
            node_info["implementsTypes"] = sorted(it["implementsTypes"])
        if it.get("isAbstract"):
            node_info["isAbstract"] = True
        if it.get("enumConstants"):
            node_info["enumConstants"] = list(it["enumConstants"])
        if it.get("enumDispatches"):
            node_info["enumDispatches"] = list(it["enumDispatches"])
        if it.get("jacksonRegistrations"):
            node_info["jacksonRegistrations"] = list(it["jacksonRegistrations"])
        if it.get("jacksonCodecInfo"):
            node_info["jacksonCodecInfo"] = dict(it["jacksonCodecInfo"])
        if it.get("guardCallPairs"):
            node_info["guardCallPairs"] = list(it["guardCallPairs"])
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
        for sid_a, atbls in (it.get("annotMethodWriteTables") or {}).items():
            for t in atbls:
                if not known_tables or t in known_tables:
                    mapper_sql_write_tables[nid][sid_a].add(t)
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
            if (not known_tables or t in known_tables) and t not in _SQL_KEYWORDS_BLACKLIST:
                add_edge(xnode, f"db:table:{t}", "WRITES_TABLE", "EXTRACTED", f"{key}#{','.join(sids[:5])}", sorted(sids))
                table_xmls[t].add(key)
        for t, sids in xi.get("lockTables", {}).items():
            if (not known_tables or t in known_tables) and t not in _SQL_KEYWORDS_BLACKLIST and t not in xi.get("writeTables", {}):
                add_edge(xnode, f"db:table:{t}", "LOCKS_TABLE", "EXTRACTED", f"{key}#{','.join(sids[:5])}", sorted(sids))
                table_xmls[t].add(key)
        for t, sids in xi.get("readTables", {}).items():
            if (not known_tables or t in known_tables) and t not in _SQL_KEYWORDS_BLACKLIST:
                add_edge(xnode, f"db:table:{t}", "READS_TABLE", "EXTRACTED", f"{key}#{','.join(sids[:5])}", sorted(sids))
                table_xmls[t].add(key)

    # Resolve DO -> Table bindings (supports explicit @TableName/@Table + MyBatis-Plus global table-prefix)
    entity_table: dict[str, str] = {}
    table_universe = known_tables | xml_all_tables

    def _infer_entity_table(it: dict[str, Any], allow_unseen_base: bool = False) -> tuple[str, str] | None:
        if it["explicitTable"]:
            return it["explicitTable"], "EXTRACTED"
        base = re.sub(r"(?:DO|PO|Entity|Model)$", "", it["stem"])
        cand = camel_to_snake(base)
        if not cand:
            return None
        for pfx in tbl_pfxs:
            prefixed = cand if cand.startswith(pfx) else f"{pfx}{cand}"
            if prefixed in table_universe:
                return prefixed, "EXTRACTED"
        if cand in table_universe:
            return cand, "INFERRED"
        if tbl_pfxs:
            prefixed0 = cand if cand.startswith(tbl_pfxs[0]) else f"{tbl_pfxs[0]}{cand}"
            return prefixed0, "INFERRED"
        if allow_unseen_base and not known_tables:
            return cand, "INFERRED"
        return None

    for nid, it in meta_by_id.items():
        if it["role"] != "entity":
            continue
        inferred = _infer_entity_table(it)
        if not inferred:
            continue
        tname, conf = inferred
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
                pref_hit = next(
                    (
                        (cand if cand.startswith(pfx) else f"{pfx}{cand}")
                        for pfx in tbl_pfxs
                        if cand and ((cand if cand.startswith(pfx) else f"{pfx}{cand}") in known_tables or (cand if cand.startswith(pfx) else f"{pfx}{cand}") in xi.get("tables", ()))
                    ),
                    "",
                )
                if pref_hit:
                    tname = pref_hit
                elif cand and (cand in known_tables or cand in xi.get("tables", ())):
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

    # Propagate mpServiceEntity transitively across custom IService<E> / ServiceImpl<M, E> hierarchies
    mp_svc_param_map: dict[str, int] = {
        nid: it["mpServiceEntityParamIdx"]
        for nid, it in meta_by_id.items()
        if it.get("mpServiceEntityParamIdx") is not None
    }
    for _ in range(4):
        prog_mp = False
        for nid, it in meta_by_id.items():
            if it.get("mpServiceEntity") or nid in mp_svc_param_map:
                continue
            vis = visible_by_nid.get(nid, {})
            tparams = it.get("typeParams") or []
            for sup_name, g_args in (it.get("superGenerics") or {}).items():
                sup_nid = vis.get(sup_name) or by_simple_unique.get(sup_name)
                p_idx = mp_svc_param_map.get(sup_nid or "")
                if p_idx is not None and p_idx < len(g_args):
                    arg_sym = g_args[p_idx]
                    if arg_sym in tparams:
                        mp_svc_param_map[nid] = tparams.index(arg_sym)
                        prog_mp = True
                    elif arg_sym:
                        it["mpServiceEntity"] = arg_sym
                        prog_mp = True
                    break
            if not it.get("mpServiceEntity"):
                for sup_tok in sorted(it.get("superTypes") or ()):
                    sup_nid = vis.get(sup_tok) or by_simple_unique.get(sup_tok)
                    if sup_nid and meta_by_id.get(sup_nid, {}).get("mpServiceEntity"):
                        it["mpServiceEntity"] = meta_by_id[sup_nid]["mpServiceEntity"]
                        prog_mp = True
                        break
        # Also propagate from ServiceImpl<M, E> -> implemented XxxService interface
        for nid, it in meta_by_id.items():
            if not it.get("mpServiceEntity"):
                continue
            vis = visible_by_nid.get(nid, {})
            for sup_tok in sorted(it.get("superTypes") or ()):
                sup_nid = vis.get(sup_tok) or by_simple_unique.get(sup_tok)
                if sup_nid and sup_nid in meta_by_id and not meta_by_id[sup_nid].get("mpServiceEntity"):
                    if meta_by_id[sup_nid]["role"] == "service" and meta_by_id[sup_nid]["kind"] == "interface":
                        meta_by_id[sup_nid]["mpServiceEntity"] = it["mpServiceEntity"]
                        prog_mp = True
        if not prog_mp:
            break

    # Ensure entities managed by BaseMapper<T>/JpaRepository<T>/IService<T>/ServiceImpl<M,T> without `@TableName` resolve via `table-prefix` or snake_case
    for nid, it in meta_by_id.items():
        for me_key in ("managedEntity", "mpServiceEntity"):
            me_sym = it.get(me_key)
            if not me_sym:
                continue
            vis = visible_by_nid.get(nid, {})
            ent_nid = vis.get(me_sym) or by_simple_unique.get(me_sym)
            if not ent_nid or ent_nid not in meta_by_id or ent_nid in entity_table:
                continue
            ent_it = meta_by_id[ent_nid]
            if ent_it["role"] in ("entity", "component", "vo"):
                inferred_me = _infer_entity_table(ent_it, allow_unseen_base=True)
                if inferred_me:
                    tname_me, conf_me = inferred_me
                    if ent_it["role"] == "component":
                        ent_it["role"] = "entity"
                        entity_Nodes[ent_nid]["role"] = "entity"
                    entity_table[ent_nid] = tname_me
                    entity_Nodes[ent_nid]["table"] = tname_me
                    add_edge(ent_nid, f"db:table:{tname_me}", "MAPS_TABLE", conf_me, ent_it["file"])

    # Precompute MP IService/ServiceImpl -> physical table map
    mp_service_table: dict[str, str] = {}
    for nid, it in meta_by_id.items():
        mp_sym = it.get("mpServiceEntity")
        if not mp_sym:
            continue
        vis = visible_by_nid.get(nid, {})
        ent_nid = vis.get(mp_sym) or by_simple_unique.get(mp_sym)
        tbl_mp = entity_table.get(ent_nid or "")
        if tbl_mp:
            mp_service_table[nid] = tbl_mp
            entity_Nodes[nid]["mpServiceTable"] = tbl_mp

    # Inherit superclass fields across JVM model hierarchies (up to 6 levels, e.g. BaseSettlementVO<T> -> SubVO -> OrderRespVO)
    for _ in range(6):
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
                is_write = any(is_orm_write_method(m) or m in w_sqls for m in called)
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
                    # MyBatis-Plus IService<E> / ServiceImpl<M,E> inherited write calls (save/updateById/saveBatch/remove/lambdaUpdate)
                    mp_tbl = mp_service_table.get(dst_id)
                    if mp_tbl:
                        mp_w_hits = [m for m in called_c if m in _MP_SERVICE_WRITE_METHODS]
                        if mp_w_hits:
                            add_edge(
                                nid, f"db:table:{mp_tbl}", "WRITES_TABLE", "EXTRACTED",
                                f"IService write via {tok}.{','.join(mp_w_hits[:4])}", mp_w_hits,
                            )
            elif rel_type == "IMPLEMENTS":
                edge_syms = None
            add_edge(nid, dst_id, rel_type, "EXTRACTED", ev_str, edge_syms)

        # Compute per-method database write table attribution (`methodWriteTables`)
        mw_tables: dict[str, set[str]] = collections.defaultdict(set)
        for mname, rtbls in (it.get("methodRawWriteTables") or {}).items():
            mw_tables[mname].update(t for t in rtbls if not known_tables or t in known_tables)
        for mname, atbls in (it.get("annotMethodWriteTables") or {}).items():
            mw_tables[mname].update(t for t in atbls if not known_tables or t in known_tables)
        self_mp_tbl = mp_service_table.get(nid)
        if self_mp_tbl and it.get("methodMpSelfWrites"):
            for mname in it["methodMpSelfWrites"]:
                mw_tables[mname].add(self_mp_tbl)
            add_edge(
                nid, f"db:table:{self_mp_tbl}", "WRITES_TABLE", "EXTRACTED",
                f"IService self write via {it['stem']}", list(it["methodMpSelfWrites"][:8]),
            )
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
                    elif managed_t and (is_orm_write_method(sid) or sid in w_sqls):
                        mw_tables[mname].add(managed_t)
        for mname, cc_map in (it.get("methodCollabCalls") or {}).items():
            for ctype, cmeths in cc_map.items():
                c_nid = visible.get(ctype) or by_simple_unique.get(ctype)
                mp_tbl = mp_service_table.get(c_nid or "")
                if mp_tbl and any(cm in _MP_SERVICE_WRITE_METHODS for cm in cmeths):
                    mw_tables[mname].add(mp_tbl)
        # Bounded 4-hop intra-class call closure (e.g. `savePatch -> writePatch -> updateRecord`)
        fn_calls_map = it.get("functionCalls") or {}
        if mw_tables and fn_calls_map:
            for _ in range(4):
                progressed_mw = False
                for caller_m, syms in fn_calls_map.items():
                    for sym in syms:
                        if sym != caller_m and sym in mw_tables:
                            before_n = len(mw_tables[caller_m])
                            mw_tables[caller_m].update(mw_tables[sym])
                            if len(mw_tables[caller_m]) > before_n:
                                progressed_mw = True
                if not progressed_mw:
                    break
        if mw_tables:
            entity_Nodes[nid]["methodWriteTables"] = {mn: sorted(ts) for mn, ts in mw_tables.items() if ts}

        # Per-method @Async write-table attribution
        async_w_tables: set[str] = set()
        for amn in (it.get("asyncMethods") or ()):
            async_w_tables.update(mw_tables.get(amn, ()))
        if async_w_tables:
            entity_Nodes[nid]["asyncWriteTables"] = sorted(async_w_tables)

        # TransactionSynchronization.afterCommit() / @TransactionalEventListener deferred write channels
        ac_w_tables: set[str] = set()
        for ac in (it.get("afterCommitCalls") or ()):
            ac_m = ac.get("method") or ""
            for rt in (ac.get("rawWriteTables") or ()):
                if not known_tables or rt in known_tables:
                    ac_w_tables.add(rt)
                    add_edge(nid, f"db:table:{rt}", "WRITES_TABLE", "EXTRACTED", f"afterCommit({ac_m}) SQL write")
            for mtype, sql_ids in (ac.get("mapperCalls") or {}).items():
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
                        ac_w_tables.update(sql_t_map[sid])
                    elif managed_t and (is_orm_write_method(sid) or sid in w_sqls):
                        ac_w_tables.add(managed_t)
            for ctype, cmeths in (ac.get("collabCalls") or {}).items():
                c_nid = visible.get(ctype) or by_simple_unique.get(ctype)
                if not c_nid or c_nid == nid or c_nid not in meta_by_id:
                    continue
                add_edge(
                    nid, c_nid, "DEFERS_AFTER_COMMIT", "EXTRACTED",
                    f"afterCommit({ac_m}) -> {ctype}.{','.join(cmeths[:6])}",
                    list(cmeths),
                )
                mp_tbl = mp_service_table.get(c_nid)
                if mp_tbl and any(cm in _MP_SERVICE_WRITE_METHODS for cm in cmeths):
                    ac_w_tables.add(mp_tbl)
        if ac_w_tables:
            entity_Nodes[nid]["afterCommitWriteTables"] = sorted(ac_w_tables)

    return entity_Nodes, table_xmls
