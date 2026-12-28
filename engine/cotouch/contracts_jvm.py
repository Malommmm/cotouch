"""JVM (Java/Kotlin) and MyBatis Mapper XML contract analyzers & edge wirers."""
from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import Any

from .channels import (
    extract_jvm_channels,
    extract_jvm_const_strings,
    extract_jvm_methods,
)
from .ts_ast import (
    enrich_java_with_ast,
)
from .contracts_common import (
    _IGNORE_IMPORT_PREFIXES,
    _IGNORE_SUPERTYPES,
    _JAVA_PRIMITIVE_TYPES,
    _JVM_PKG_FIELD_LINE_RE,
    _LOMBOK_FIELD_ANNOT_RE,
    _MP_SERVICE_WRITE_METHODS,
    _SQL_KEYWORDS_BLACKLIST,
    _SQL_READ_TABLE_RE,
    _SQL_WRITE_TABLE_RE,
    _UPPER_IDENT_RE,
    _XML_ANY_ID_RE,
    _XML_ATTR_PAIR_RE,
    _XML_COMMENT_RE,
    _XML_FRAG_RE,
    _XML_INCLUDE_RE,
    _XML_NS_RE,
    _XML_PARAM_RE,
    _XML_RESULT_MAP_BLOCK_RE,
    _XML_RESULT_MAP_COL_FIRST_RE,
    _XML_RESULT_MAP_PROP_FIRST_RE,
    _XML_STMT_RE,
    _extract_balanced_call_body,
    _extract_balanced_delim,
    _extract_tables_from_sql_snippet,
    _mask_java_literals,
    _mask_java_text_blocks,
    _parse_json_format_body,
    _parse_super_generics,
    _parse_type_params,
    _split_top_level_args,
    _strip_java_annotations_balanced,
    camel_to_snake,
    is_orm_write_method,
    snake_to_camel,
    strip_comments_preserve_strings,
    unwrap_dto_type_names,
)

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


_JVM_FIELD_LINE_RE = re.compile(
    r"^\s*(?:private|protected|public)\s+(?!static\b)(?:final\s+|transient\s+|volatile\s+)*"
    r"([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-zA-Z_]\w*)\s*(?:=[^;]+)?;"
)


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
    pending_getter = False
    pending_accessors: dict[str, bool] | None = None
    pending_json_format: dict[str, str] | None = None
    pending_field_deser = False
    pending_field_deser_cls = ""
    pending_field_ser = False
    pending_field_ser_cls = ""
    has_lombok_fields = bool(_LOMBOK_FIELD_ANNOT_RE.search(scan_txt))
    class_has_lombok_getter = False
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
        if cur_depth == 0:
            if re.search(r"@(?:[\w.]+\.)?(?:Data|Getter|Value)\b", st):
                class_has_lombok_getter = True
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
        if re.search(r"@(?:[\w.]+\.)?Getter\b", st):
            pending_getter = True
        if "Accessors" in st:
            acm = re.search(r"@(?:[\w.]+\.)?Accessors\s*\(", line)
            if acm:
                ac_body, _ = _extract_balanced_call_body(scan_txt, cur_line_off + acm.end() - 1)
                ac_chain = bool(re.search(r"\bchain\s*=\s*true\b", ac_body))
                ac_fluent = bool(re.search(r"\bfluent\s*=\s*true\b", ac_body))
                if ac_chain or ac_fluent:
                    pending_accessors = {"chain": ac_chain, "fluent": ac_fluent}
        jm = _JSON_PROP_NAME_RE.search(st)
        if jm:
            pending_json = jm.group(1)
        if _JVM_REQUIRED_ANNOT_RE.search(st):
            pending_req = True
        if "JsonFormat" in st:
            jfm = re.search(r"@(?:[\w.]+\.)?JsonFormat\s*\(", line)
            if jfm:
                jf_body, _ = _extract_balanced_call_body(scan_txt, cur_line_off + jfm.end() - 1)
                parsed_jf = _parse_json_format_body(jf_body) or {}
                if "shape" not in parsed_jf:
                    m_sh = re.search(r"\bshape\s*=\s*(?:[\w.]+\.)?Shape\.([A-Z_]+)", jf_body)
                    if m_sh:
                        parsed_jf["shape"] = m_sh.group(1)
                if "pattern" in parsed_jf or "shape" in parsed_jf:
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
                if pending_json:
                    fobj["explicitJsonProperty"] = True
                    if pending_json != fname:
                        fobj["jsonName"] = pending_json
                elif (
                    not pending_ignore
                    and ftype.strip() == "boolean"
                    and re.match(r"^is[A-Z]", fname)
                    and (class_has_lombok_getter or pending_getter)
                ):
                    fobj["jsonName"] = fname[2].lower() + fname[3:]
                    fobj["lombokJsonStripped"] = True
                if pending_accessors:
                    fobj["accessors"] = pending_accessors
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
            pending_getter = False
            pending_accessors = None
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
            pending_getter = False
            pending_accessors = None
            pending_json_format = None
            pending_field_deser = False
            pending_field_ser = False
        elif not st.startswith("@") and not was_in_annot and annot_paren_depth == 0 and st.endswith((";", "{", "}")):
            pending_col = None
            pending_persisted = True
            pending_json = None
            pending_req = False
            pending_ignore = False
            pending_getter = False
            pending_accessors = None
            pending_json_format = None
            pending_field_deser = False
            pending_field_ser = False
    return fields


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
    if any(tok in clean for tok in ("addDeserializer", "addSerializer", "deserializerByType", "serializerByType", "WRITE_NUMBERS_AS_STRINGS")):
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
            tm = re.search(r"\b([A-Za-z_][\w.]*)\.(class|TYPE)\b", args[0])
            if not tm:
                continue
            raw_tt = tm.group(1).rsplit(".", 1)[-1]
            if tm.group(2) == "TYPE":
                target_type = {"Long": "long", "Integer": "int", "Short": "short", "Byte": "byte", "Double": "double", "Float": "float"}.get(raw_tt, raw_tt.lower())
            else:
                target_type = raw_tt
            arg1 = args[1].strip()
            handler_cls = ""
            m_new = re.search(r"\bnew\s+([A-Za-z_][\w.]*)\s*(?:<[^>]*>)?\s*\(", arg1)
            if m_new:
                handler_cls = m_new.group(1).rsplit(".", 1)[-1]
            else:
                m_inst = re.search(
                    r"\b([A-Za-z_][\w.]*)\s*\.\s*(?:(?:instance|INSTANCE|DEFAULT|SINGLETON)\b|getInstance\s*\(\s*\))",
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
        for wm in re.finditer(
            r"(?<!\w)(?:featuresToEnable|enable)\s*\([^;)]{0,240}\bWRITE_NUMBERS_AS_STRINGS\b",
            masked,
        ):
            ln = clean.count("\n", 0, wm.start()) + 1
            enc_m = ""
            for ms in methods:
                if int(ms.get("startLine") or 0) <= ln <= int(ms.get("endLine") or 0):
                    enc_m = str(ms.get("name") or "")
                    break
            if enc_m and _JACKSON_SCOPED_NON_MVC_RE.search(enc_m) and not _JACKSON_MVC_OR_GLOBAL_RE.search(enc_m):
                scope_hint = "scoped_non_mvc"
            elif _JACKSON_SCOPED_NON_MVC_RE.search(stem) and not _JACKSON_MVC_OR_GLOBAL_RE.search(stem):
                scope_hint = "scoped_non_mvc"
            else:
                scope_hint = "global_or_mvc"
            regs.append({
                "kind": "serializer",
                "targetType": "*",
                "handlerClass": "WRITE_NUMBERS_AS_STRINGS",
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


def _parse_jvm_scalar_literal(expr: str) -> tuple[bool, int | float | bool | str]:
    s = expr.strip()
    if not s:
        return False, ""
    if s in ("true", "Boolean.TRUE"):
        return True, True
    if s in ("false", "Boolean.FALSE"):
        return True, False
    if s == "null":
        return False, ""
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        esc = False
        for ch in inner:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                return False, ""
        return True, inner
    if re.fullmatch(r"-?\d+[Ll]?", s):
        return True, int(s.rstrip("Ll"))
    if re.fullmatch(r"-?\d+\.\d+[FfDd]?", s):
        return True, float(s.rstrip("FfDd"))
    return False, ""


def _extract_jvm_scalar_constants(clean: str) -> dict[str, int | float | bool | str]:
    consts: dict[str, int | float | bool | str] = {}
    for cm in re.finditer(
        r"\b(?:static\s+final|final\s+static|const\s+val)\s+(?:int|long|Integer|Long|boolean|Boolean|double|Double|float|Float|String)\s+([A-Za-z_]\w*)\s*=\s*([^;\n]{1,120});",
        clean,
    ):
        ok, val = _parse_jvm_scalar_literal(cm.group(2))
        if ok:
            consts[cm.group(1)] = val
    return consts


def _compute_jvm_conditional_mask(masked_body: str) -> list[bool]:
    """Return a per-char boolean mask over `masked_body` indicating whether position lies inside an `if`/`else`/`switch`/`catch` branch."""
    n = len(masked_body)
    cond_at = [False] * n
    brace_stack: list[bool] = []
    paren_depth = 0
    in_cond_header = False
    pending_cond_stmt = False
    single_stmt_cond = False
    i = 0
    while i < n:
        ch = masked_body[i]
        is_c = single_stmt_cond or any(brace_stack)
        cond_at[i] = is_c
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
            if paren_depth == 0 and in_cond_header:
                in_cond_header = False
                pending_cond_stmt = True
        elif ch == "{":
            if pending_cond_stmt:
                brace_stack.append(True)
                pending_cond_stmt = False
            else:
                brace_stack.append(False)
            single_stmt_cond = False
        elif ch == "}":
            if brace_stack:
                brace_stack.pop()
            single_stmt_cond = False
        elif ch == ";" and paren_depth == 0:
            single_stmt_cond = False
            pending_cond_stmt = False
        elif paren_depth == 0 and not ch.isspace():
            if pending_cond_stmt:
                single_stmt_cond = True
                pending_cond_stmt = False
                cond_at[i] = True
            if i == 0 or not (masked_body[i - 1].isalnum() or masked_body[i - 1] == "_"):
                if masked_body.startswith("if", i) and (i + 2 >= n or not (masked_body[i + 2].isalnum() or masked_body[i + 2] == "_")):
                    j = i + 2
                    while j < n and masked_body[j].isspace():
                        j += 1
                    if j < n and masked_body[j] == "(":
                        in_cond_header = True
                elif masked_body.startswith("else", i) and (i + 4 >= n or not (masked_body[i + 4].isalnum() or masked_body[i + 4] == "_")):
                    j = i + 4
                    while j < n and masked_body[j].isspace():
                        j += 1
                    if j < n and masked_body[j : j + 2] == "if":
                        pass
                    else:
                        pending_cond_stmt = True
                elif masked_body.startswith("switch", i) and (i + 6 >= n or not (masked_body[i + 6].isalnum() or masked_body[i + 6] == "_")):
                    j = i + 6
                    while j < n and masked_body[j].isspace():
                        j += 1
                    if j < n and masked_body[j] == "(":
                        in_cond_header = True
                elif masked_body.startswith("catch", i) and (i + 5 >= n or not (masked_body[i + 5].isalnum() or masked_body[i + 5] == "_")):
                    j = i + 5
                    while j < n and masked_body[j].isspace():
                        j += 1
                    if j < n and masked_body[j] == "(":
                        in_cond_header = True
        i += 1
    return cond_at


def _extract_jvm_method_predicates(
    clean: str,
    methods: list[dict[str, Any]],
    default_entity: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Extract setter overrides and MyBatis-Plus / JPA wrapper predicates + dynamicBindings per JVM method span."""
    if not methods:
        return {}
    lines = clean.splitlines(keepends=True)
    class_scalars = _extract_jvm_scalar_constants(clean)
    out: dict[str, list[dict[str, Any]]] = {}

    def _resolve_jvm_val(expr: str, loc_scalars: dict[str, int | float | bool | str]) -> tuple[bool, int | float | bool | str]:
        e = expr.strip()
        ok, val = _parse_jvm_scalar_literal(e)
        if ok:
            return True, val
        if e in loc_scalars:
            return True, loc_scalars[e]
        if e in class_scalars:
            return True, class_scalars[e]
        return False, ""

    def _extract_col_and_entity(col_arg: str, wrapper_ent: str) -> tuple[str, str]:
        ca = col_arg.strip()
        m_ref = re.fullmatch(r"([A-Za-z_]\w*)\s*::\s*(?:get|is)([A-Z]\w*)", ca)
        if m_ref:
            prop = m_ref.group(2)
            return m_ref.group(1), prop[0].lower() + prop[1:]
        m_str = re.fullmatch(r'"(?:[A-Za-z_]\w*\.)?([A-Za-z_][A-Za-z0-9_]*)"', ca)
        if m_str:
            return wrapper_ent, snake_to_camel(m_str.group(1))
        m_jpa = re.search(r'\.\s*get\s*\(\s*"([A-Za-z_]\w*)"\s*\)', ca)
        if m_jpa:
            return wrapper_ent, m_jpa.group(1)
        return "", ""

    def _parse_collection_literals(val_arg: str, loc_scalars: dict[str, int | float | bool | str]) -> list[int | float | bool | str] | None:
        va = val_arg.strip()
        m_wrap = re.match(
            r"^(?:Arrays\.asList|List\.of|Set\.of|Sets\.newHashSet|Collections\.singletonList|Collections\.singleton|Lists\.newArrayList)\s*\(",
            va,
        )
        if m_wrap:
            inner, _ = _extract_balanced_call_body(va, m_wrap.end() - 1)
            items = _split_top_level_args(inner)
            if not items:
                return None
            vals: list[int | float | bool | str] = []
            for it in items:
                ok, v = _resolve_jvm_val(it, loc_scalars)
                if not ok:
                    return None
                vals.append(v)
            return vals
        return None

    for m in methods:
        mname = str(m.get("name") or "")
        sl = int(m.get("startLine") or 0)
        el = int(m.get("endLine") or 0)
        if not mname or sl <= 0 or el < sl or sl > len(lines):
            continue
        chunk = "".join(lines[sl - 1 : min(len(lines), el)])
        brace_idx = chunk.find("{")
        if brace_idx < 0:
            continue
        sig_hdr = chunk[:brace_idx]
        body = chunk[brace_idx + 1 : chunk.rfind("}") if chunk.rfind("}") > brace_idx else len(chunk)]
        if not body.strip():
            continue

        # Parse method parameter types
        var_types: dict[str, str] = {}
        p_open = sig_hdr.rfind("(", 0, sig_hdr.rfind(")") + 1)
        if p_open >= 0:
            params_s, _ = _extract_balanced_call_body(sig_hdr, p_open)
            for p_raw in _split_top_level_args(params_s):
                no_ann = _strip_java_annotations_balanced(p_raw)
                no_ann = re.sub(r"\b(?:final|val|var)\b", " ", no_ann).strip()
                parts = no_ann.rsplit(None, 1)
                if len(parts) == 2:
                    ptype = parts[0].split("<", 1)[0].rsplit(".", 1)[-1].strip()
                    pvar = parts[1].strip()
                    if ptype and pvar:
                        var_types[pvar] = ptype
        param_types_set = set(var_types.keys())

        # Parse local variable types, wrapper generic entities & local scalar constants
        wrapper_entities: dict[str, str] = {}
        loc_scalars: dict[str, int | float | bool | str] = {}
        for wm in re.finditer(
            r"\b(?:Lambda(?:Query|Update)Wrapper|QueryWrapper|UpdateWrapper|Wrappers)\s*(?:<\s*([A-Za-z_]\w*)\s*>)?\s+([a-z_]\w*)\b",
            body,
        ):
            if wm.group(1):
                wrapper_entities[wm.group(2)] = wm.group(1)
        for wm2 in re.finditer(
            r"\b([a-z_]\w*)\s*=\s*(?:new\s+(?:Lambda(?:Query|Update)Wrapper|QueryWrapper|UpdateWrapper)\s*<\s*([A-Za-z_]\w*)\s*>|Wrappers\s*\.\s*<\s*([A-Za-z_]\w*)\s*>\s*lambda(?:Query|Update))",
            body,
        ):
            ent_w2 = wm2.group(2) or wm2.group(3)
            if ent_w2:
                wrapper_entities[wm2.group(1)] = ent_w2
        for vm in re.finditer(
            r"(?:^|[;{}\n])\s*(?:final\s+)?([A-Z][A-Za-z0-9_]*)(?:<[^>]{1,80}>)?\s+([a-z_]\w*)\s*(?:=|;)",
            body,
        ):
            vtype, vname = vm.group(1), vm.group(2)
            var_types.setdefault(vname, vtype)
        for lm in re.finditer(
            r"\b(?:final\s+)?(?:int|long|Integer|Long|boolean|Boolean|double|Double|float|Float|String)\s+([a-z_]\w*)\s*=\s*([^;\n]{1,100});",
            body,
        ):
            ok, lval = _parse_jvm_scalar_literal(lm.group(2))
            if ok:
                loc_scalars[lm.group(1)] = lval

        masked_body = _mask_java_literals(body)
        cond_mask = _compute_jvm_conditional_mask(masked_body)
        preds: list[dict[str, Any]] = []
        dyn_by_entity: dict[str, set[str]] = collections.defaultdict(set)

        # 1. Setter overrides: `req.setStatus(1)`
        for sm in re.finditer(r"\b([a-z_]\w*)\s*\.\s*set([A-Z]\w*)\s*\(", masked_body):
            tvar = sm.group(1)
            raw_prop = sm.group(2)
            arg_inner, _ = _extract_balanced_call_body(body, sm.end() - 1)
            args = _split_top_level_args(arg_inner)
            if len(args) != 1:
                continue
            ok, val = _resolve_jvm_val(args[0], loc_scalars)
            if not ok:
                continue
            field_nm = raw_prop[0].lower() + raw_prop[1:]
            is_c = cond_mask[sm.start()] if sm.start() < len(cond_mask) else False
            preds.append({
                "field": field_nm,
                "op": "override_eq",
                "values": [val],
                "targetVar": tvar,
                "targetType": var_types.get(tvar, ""),
                "isParamVar": tvar in param_types_set,
                "conditional": bool(is_c),
                "source": "java_setter",
            })

        # 2. MyBatis-Plus wrapper calls: `.eq/.ne/.in/.notIn`
        for wm in re.finditer(r"\.\s*(eq|ne|in|notIn)\s*\(", masked_body):
            wop = wm.group(1)
            # Determine receiver variable if present immediately before `.op`
            pre_win = masked_body[max(0, wm.start() - 48) : wm.start()].strip()
            recv_m = re.search(r"([a-z_]\w*)$", pre_win)
            recv_var = recv_m.group(1) if recv_m else ""
            w_ent = wrapper_entities.get(recv_var) or default_entity or ""
            arg_inner, _ = _extract_balanced_call_body(body, wm.end() - 1)
            args = _split_top_level_args(arg_inner)
            cond_expr = ""
            if len(args) == 2:
                col_arg, val_arg = args[0], args[1]
            elif len(args) == 3:
                cond_expr, col_arg, val_arg = args[0], args[1], args[2]
            else:
                continue
            ent_nm, field_nm = _extract_col_and_entity(col_arg, w_ent)
            if not field_nm:
                continue
            is_c = (cond_mask[wm.start()] if wm.start() < len(cond_mask) else False) or (
                bool(cond_expr.strip()) and cond_expr.strip() != "true"
            )
            if wop in ("eq", "ne"):
                ok, val = _resolve_jvm_val(val_arg, loc_scalars)
                if ok:
                    preds.append({
                        "field": field_nm,
                        "op": wop,
                        "values": [val],
                        "entity": ent_nm,
                        "dynamicBindings": [],
                        "conditional": bool(is_c),
                        "source": "java_wrapper",
                    })
                else:
                    dyn_by_entity[ent_nm].add(field_nm)
            else:
                vals_list = _parse_collection_literals(val_arg, loc_scalars)
                if vals_list:
                    preds.append({
                        "field": field_nm,
                        "op": "not_in" if wop == "notIn" else "in",
                        "values": vals_list,
                        "entity": ent_nm,
                        "dynamicBindings": [],
                        "conditional": bool(is_c),
                        "source": "java_wrapper",
                    })
                else:
                    dyn_by_entity[ent_nm].add(field_nm)

        # 3. JPA CriteriaBuilder: `cb.equal(root.get("status"), 1)` / `cb.notEqual(...)`
        for jpm in re.finditer(r"\b[a-z_]\w*\s*\.\s*(equal|notEqual)\s*\(", masked_body):
            jop = "eq" if jpm.group(1) == "equal" else "ne"
            arg_inner, _ = _extract_balanced_call_body(body, jpm.end() - 1)
            args = _split_top_level_args(arg_inner)
            if len(args) != 2:
                continue
            ent_nm, field_nm = _extract_col_and_entity(args[0], default_entity or "")
            if not field_nm:
                continue
            is_c = cond_mask[jpm.start()] if jpm.start() < len(cond_mask) else False
            ok, val = _resolve_jvm_val(args[1], loc_scalars)
            if ok:
                preds.append({
                    "field": field_nm,
                    "op": jop,
                    "values": [val],
                    "entity": ent_nm,
                    "dynamicBindings": [],
                    "conditional": bool(is_c),
                    "source": "java_wrapper",
                })
            else:
                dyn_by_entity[ent_nm].add(field_nm)

        if preds:
            for pr in preds:
                if pr.get("source") == "java_wrapper":
                    ent_k = str(pr.get("entity") or "")
                    dyn_f = set(dyn_by_entity.get(ent_k, ())) | set(dyn_by_entity.get("", ()))
                    pr["dynamicBindings"] = sorted(dyn_f)
            out[mname] = preds[:40]
    return out


def _mask_jvm_param_annotations_preserve_lines(clean: str) -> str:
    """Mask `@Ann(...)` inside method parameter lists at class-member depth so nested parens don't break method regexes."""
    if "@" not in clean:
        return clean
    out: list[str] = []
    i, n = 0, len(clean)
    brace_depth = 0
    paren_depth = 0
    while i < n:
        if clean.startswith('"""', i):
            end_q = clean.find('"""', i + 3)
            j = (end_q + 3) if end_q != -1 else n
            out.append(clean[i:j])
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
        if ch == "@" and brace_depth == 1 and paren_depth >= 1 and i + 1 < n and (clean[i + 1].isalpha() or clean[i + 1] == "_"):
            j = i + 1
            while j < n and (clean[j].isalnum() or clean[j] in "._"):
                j += 1
            k = j
            while k < n and clean[k].isspace():
                k += 1
            if k < n and clean[k] == "(":
                _, after_p = _extract_balanced_call_body(clean, k)
                seg = clean[i:after_p]
                out.append("".join("\n" if c == "\n" else " " for c in seg))
                i = after_p
                continue
            seg = clean[i:j]
            out.append("".join("\n" if c == "\n" else " " for c in seg))
            i = j
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth = max(0, brace_depth - 1)
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        out.append(ch)
        i += 1
    return "".join(out)


_SPRING_BEAN_ANNOT_RE = re.compile(
    r"@(?:[\w.]+\.)?(?:Service|Component|Controller|RestController|Repository)\b"
)
_SPRING_AOP_SELF_ANNOT_RE = re.compile(
    r"@(?:[\w.]+\.)?(Async|Transactional|CacheEvict|Retryable)\b"
)


def _extract_jvm_lombok_accessors(clean: str) -> dict[str, Any] | None:
    if "Accessors" not in clean:
        return None
    first_brace = clean.find("{")
    if first_brace <= 0:
        return None
    class_hdr = clean[:first_brace]
    chain = False
    fluent = False
    class_level = False
    for acm in re.finditer(r"@(?:[\w.]+\.)?Accessors\s*\(", class_hdr):
        ac_body, _ = _extract_balanced_call_body(clean, acm.end() - 1)
        c = bool(re.search(r"\bchain\s*=\s*true\b", ac_body))
        f = bool(re.search(r"\bfluent\s*=\s*true\b", ac_body))
        if c or f:
            chain = chain or c
            fluent = fluent or f
            class_level = True
    if not (chain or fluent):
        for acm in re.finditer(r"@(?:[\w.]+\.)?Accessors\s*\(", clean[first_brace:]):
            ac_body, _ = _extract_balanced_call_body(clean, first_brace + acm.end() - 1)
            c = bool(re.search(r"\bchain\s*=\s*true\b", ac_body))
            f = bool(re.search(r"\bfluent\s*=\s*true\b", ac_body))
            if c or f:
                chain = chain or c
                fluent = fluent or f
    if not (chain or fluent):
        return None
    return {"chain": chain, "fluent": fluent, "classLevel": class_level}


def _extract_jvm_spring_self_invocations(
    clean: str,
    stem: str,
    kind: str,
    methods: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect Spring bean same-class `this.m(...)` / bare `m(...)` calls bypassing @Async/@Transactional/@CacheEvict/@Retryable proxies."""
    if kind != "class" or not methods:
        return []
    first_brace = clean.find("{")
    if first_brace <= 0:
        return []
    class_hdr = clean[:first_brace]
    if not _SPRING_BEAN_ANNOT_RE.search(class_hdr):
        return []
    if re.search(r"@(?:[\w.]+\.)?Aspect\b", class_hdr):
        return []

    lines = clean.splitlines(keepends=True)
    method_meta: dict[str, dict[str, Any]] = {}
    method_chunks: list[tuple[str, int, str, str, int]] = []
    for m in methods:
        mname = str(m.get("name") or "")
        sl = int(m.get("startLine") or 0)
        el = int(m.get("endLine") or 0)
        if not mname or sl <= 0 or el < sl or sl > len(lines):
            continue
        chunk = "".join(lines[sl - 1 : min(len(lines), el)])
        # Find the opening `{` of the method body after parameter list `(...)`
        nm_m = re.search(rf"\b{re.escape(mname)}\s*\(", chunk)
        if not nm_m:
            continue
        _, after_p = _extract_balanced_call_body(chunk, nm_m.end() - 1)
        brace_idx = chunk.find("{", after_p)
        last_rbrace = chunk.rfind("}")
        if brace_idx < 0 or last_rbrace <= brace_idx:
            continue
        hdr = chunk[:brace_idx]
        body = chunk[brace_idx + 1 : last_rbrace]
        hdr_no_ann = _strip_java_annotations_balanced(hdr)
        is_static = bool(re.search(r"\bstatic\b", hdr_no_ann))
        is_private = bool(re.search(r"\bprivate\b", hdr_no_ann))
        annots = list(dict.fromkeys(_SPRING_AOP_SELF_ANNOT_RE.findall(hdr)))
        tx_requires_new = bool(re.search(r"\bPropagation\s*\.\s*(?:REQUIRES_NEW|NESTED)\b", hdr))
        method_meta[mname] = {
            "annots": annots,
            "isStatic": is_static,
            "isPrivate": is_private,
            "txRequiresNew": tx_requires_new,
        }
        if not is_static and body.strip():
            hdr_lines_before_body = chunk[: brace_idx + 1].count("\n")
            method_chunks.append((mname, sl, body, hdr, hdr_lines_before_body))

    advised_targets = {
        mn: info for mn, info in method_meta.items()
        if info["annots"] and not info["isStatic"] and not info["isPrivate"]
    }
    if not advised_targets:
        return []

    target_alt = "|".join(re.escape(t) for t in sorted(advised_targets, key=len, reverse=True))
    call_re = re.compile(rf"(?:(\bthis\s*\.\s*)|(?<![.\w$]))({target_alt})\s*\(")
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for caller_m, sl, body, _hdr, hdr_nl in method_chunks:
        caller_info = method_meta.get(caller_m) or {}
        caller_annots = set(caller_info.get("annots") or ())
        masked_body = _mask_java_literals(body)
        for cm in call_re.finditer(masked_body):
            via_this = bool(cm.group(1))
            target_m = cm.group(2)
            if target_m == caller_m:
                continue
            pre_ctx = masked_body[max(0, cm.start() - 16) : cm.start()]
            if not via_this and re.search(r"(?:\bnew|::)\s*$", pre_ctx):
                continue
            t_info = advised_targets[target_m]
            # Caller already inside @Transactional calling plain @Transactional(REQUIRED) uses active tx; flag REQUIRES_NEW/NESTED or @Async/@CacheEvict/@Retryable
            if (
                t_info["annots"] == ["Transactional"]
                and not t_info["txRequiresNew"]
                and "Transactional" in caller_annots
            ):
                continue
            call_line = sl + hdr_nl + masked_body[: cm.start()].count("\n")
            dk = (caller_m, target_m, call_line)
            if dk in seen:
                continue
            seen.add(dk)
            out.append({
                "callerMethod": caller_m,
                "targetMethod": target_m,
                "targetAnnotations": list(t_info["annots"]),
                "viaThis": via_this,
                "line": call_line,
            })
            if len(out) >= 40:
                return out
    return out


def _extract_jvm_method_return_types(
    clean: str,
    methods: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Extract unwrapped DTO return type names per method for cross-class `Result<?>` inference."""
    if not methods:
        return {}
    lines = clean.splitlines(keepends=True)
    out: dict[str, list[str]] = {}
    for m in methods:
        mname = str(m.get("name") or "")
        sl = int(m.get("startLine") or 0)
        el = int(m.get("endLine") or 0)
        if not mname or sl <= 0 or el < sl or sl > len(lines):
            continue
        chunk = "".join(lines[sl - 1 : min(len(lines), el, sl + 15)])
        nm_m = re.search(rf"\b{re.escape(mname)}\s*\(", chunk)
        if not nm_m:
            continue
        sig_head = _strip_java_annotations_balanced(chunk[: nm_m.start()])
        dts = unwrap_dto_type_names(sig_head)
        if dts:
            out[mname] = dts[:4]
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
    clean_for_methods = _mask_jvm_param_annotations_preserve_lines(clean)
    m_data = extract_jvm_methods(
        clean_for_methods, kind, stem, mapper_vars, collab_vars, inherited_mappers,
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
    method_predicates = _extract_jvm_method_predicates(
        clean, m_data["methods"], default_entity=mp_service_entity or managed_entity
    )
    jackson_regs, jackson_codec = _extract_jvm_jackson_info(
        clean, stem, extends_types, implements_types, super_generics, m_data["methods"], m_data["functions"]
    )
    lombok_accessors = _extract_jvm_lombok_accessors(clean)
    spring_self_invs = _extract_jvm_spring_self_invocations(clean, stem, kind, m_data["methods"])
    method_ret_types = (
        _extract_jvm_method_return_types(clean, m_data["methods"])
        if role in ("service", "convert", "component", "controller")
        else {}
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
        "lombokAccessors": lombok_accessors,
        "springSelfInvocations": spring_self_invs,
        "methodReturnTypes": method_ret_types,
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
        "methodPredicates": method_predicates,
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


_XML_SQL_KW_LHS_SKIP: frozenset[str] = frozenset({
    "and", "or", "not", "where", "set", "case", "when", "then", "else", "end", "on",
    "limit", "offset", "having", "group", "order", "by", "null", "true", "false",
    "from", "join", "inner", "left", "right", "outer", "select", "update", "delete", "insert",
})


def _parse_xml_scalar_literal(raw: str) -> tuple[bool, int | float | bool | str]:
    s = raw.strip()
    if not s:
        return False, ""
    low = s.lower()
    if low == "true":
        return True, True
    if low == "false":
        return True, False
    if low == "null":
        return False, ""
    if len(s) >= 2 and s[0] in ("'", '"') and s[-1] == s[0]:
        return True, s[1:-1]
    if re.fullmatch(r"-?\d+", s):
        return True, int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return True, float(s)
    return False, ""


def _parse_xml_if_test_predicates(test_raw: str, is_conditional: bool) -> list[dict[str, Any]]:
    """Extract literal value constraints from MyBatis `<if test='...'>` / `<when test='...'>`, skipping null/empty presence checks."""
    if not test_raw or not test_raw.strip():
        return []
    expr = (
        test_raw.replace("&amp;&amp;", " and ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&apos;", "'")
        .strip()
    )
    # Skip expressions containing top-level `or` / `||` outside quotes so disjunctive branches aren't misread as conjunctive guards
    masked_q = re.sub(r"'[^']*'|\"[^\"]*\"", " '' ", expr)
    if re.search(r"\bor\b|\|\|", masked_q, re.I):
        return []
    parts = re.split(r"\s+(?:and|&&)\s+|\s*&&\s*", expr, flags=re.I)
    out: list[dict[str, Any]] = []
    cmp_re = re.compile(
        r"""^\s*\(*\s*([A-Za-z_][\w.]*)\s*(!=|==|\bneq\b|\beq\b)\s*('[^']*'|"[^"]*"|-?\d+(?:\.\d+)?|\btrue\b|\bfalse\b|\bnull\b)\s*\)*\s*$""",
        re.I,
    )
    rev_re = re.compile(
        r"""^\s*\(*\s*('[^']*'|"[^"]*"|-?\d+(?:\.\d+)?|\btrue\b|\bfalse\b)\s*(!=|==|\bneq\b|\beq\b)\s*([A-Za-z_][\w.]*)\s*\)*\s*$""",
        re.I,
    )
    for part in parts:
        p = part.strip()
        if not p:
            continue
        m = cmp_re.match(p)
        if m:
            lhs, op_raw, rhs = m.group(1), m.group(2).lower(), m.group(3)
        else:
            rm = rev_re.match(p)
            if not rm:
                continue
            rhs, op_raw, lhs = rm.group(1), rm.group(2).lower(), rm.group(3)
        rhs_s = rhs.strip()
        if rhs_s.lower() == "null" or rhs_s in ("''", '""'):
            continue
        ok, val = _parse_xml_scalar_literal(rhs_s)
        if not ok:
            continue
        if isinstance(val, str) and val == "":
            continue
        field = lhs.rsplit(".", 1)[-1]
        if "_" in field:
            field = snake_to_camel(field)
        op = "guard_ne" if op_raw in ("!=", "neq") else "guard_eq"
        out.append({
            "field": field,
            "op": op,
            "values": [val],
            "conditional": is_conditional,
            "source": "xml_if_test",
        })
    return out


def _extract_xml_predicates(sql_body: str, stmt_tag: str = "select") -> list[dict[str, Any]]:
    """Extract unconditional SQL literal predicates, `<otherwise>` (conditional=True), and `<if>/<when>` test guards."""
    if stmt_tag == "insert" or not sql_body:
        return []
    preds: list[dict[str, Any]] = []
    tag_re = re.compile(r"<(/?)(if|choose|when|otherwise|where|trim|set|foreach|bind)\b([^>]*?)(/?)>", re.I)
    tag_stack: list[str] = []
    seen_where = False
    pos = 0

    def _scan_sql_chunk(chunk: str, in_where_ctx: bool, in_set_ctx: bool, is_cond: bool) -> bool:
        if not chunk.strip():
            return in_where_ctx
        # Mask CASE ... END expressions and replace #{...} / ${...} with __PARAM__
        cleaned = re.sub(r"\bCASE\b[\s\S]*?\bEND\b", " __CASE__ ", chunk, flags=re.I)
        cleaned = re.sub(r"[#$]\{[^}]*\}", " __PARAM__ ", cleaned)
        active_where = in_where_ctx
        scan_s = cleaned
        if not active_where and not in_set_ctx:
            wm = re.search(r"\bWHERE\b", cleaned, re.I)
            if wm:
                active_where = True
                scan_s = cleaned[wm.end() :]
        if not active_where or in_set_ctx:
            return active_where
        # Stop before ORDER BY / LIMIT / OFFSET
        om = re.search(r"\b(?:ORDER\s+BY|LIMIT|OFFSET)\b", scan_s, re.I)
        if om:
            scan_s = scan_s[: om.start()]
        # 1. `col [NOT] IN (lit1, lit2, ...)`
        in_re = re.compile(
            r"""(?<![A-Za-z0-9_.])(?:[A-Za-z_]\w*\s*\.\s*)?([A-Za-z_][A-Za-z0-9_]*)\s+(NOT\s+IN|IN)\s*\(([^()]{1,400})\)""",
            re.I,
        )
        covered_spans: list[tuple[int, int]] = []
        for im in in_re.finditer(scan_s):
            col = im.group(1)
            if col.lower() in _XML_SQL_KW_LHS_SKIP:
                continue
            inner = im.group(3)
            if "__PARAM__" in inner or re.search(r"\bSELECT\b", inner, re.I):
                continue
            vals: list[int | float | bool | str] = []
            valid = True
            for raw_item in inner.split(","):
                ok_v, val_v = _parse_xml_scalar_literal(raw_item)
                if not ok_v:
                    valid = False
                    break
                vals.append(val_v)
            if valid and vals:
                covered_spans.append((im.start(), im.end()))
                preds.append({
                    "field": snake_to_camel(col),
                    "column": col.lower(),
                    "op": "not_in" if im.group(2).upper().startswith("NOT") else "in",
                    "values": vals,
                    "conditional": is_cond,
                    "source": "xml_sql",
                })
        # 2. `col =|!=|<> lit`
        cmp_sql_re = re.compile(
            r"""(?<![A-Za-z0-9_.])(?:[A-Za-z_]\w*\s*\.\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(=|!=|<>)\s*('(?:\\'|''|[^'])*'|"(?:\\"|""|[^"])*"|-?\d+(?:\.\d+)?|\btrue\b|\bfalse\b)""",
            re.I,
        )
        for cm in cmp_sql_re.finditer(scan_s):
            if any(s0 <= cm.start() < e0 for s0, e0 in covered_spans):
                continue
            col = cm.group(1)
            if col.lower() in _XML_SQL_KW_LHS_SKIP:
                continue
            op_s = cm.group(2)
            ok_v, val_v = _parse_xml_scalar_literal(cm.group(3))
            if not ok_v:
                continue
            preds.append({
                "field": snake_to_camel(col),
                "column": col.lower(),
                "op": "eq" if op_s == "=" else "ne",
                "values": [val_v],
                "conditional": is_cond,
                "source": "xml_sql",
            })
        return active_where

    for tm in tag_re.finditer(sql_body):
        text_seg = sql_body[pos : tm.start()]
        is_cond_now = any(t in ("if", "when", "otherwise", "choose", "foreach") for t in tag_stack)
        in_where_tag = "where" in tag_stack
        in_set_tag = "set" in tag_stack
        seen_where = _scan_sql_chunk(text_seg, seen_where or in_where_tag, in_set_tag, is_cond_now)

        is_close = bool(tm.group(1))
        tname = tm.group(2).lower()
        attrs_str = tm.group(3) or ""
        is_self_close = bool(tm.group(4))
        if not is_close and not is_self_close:
            if tname == "if":
                nested_c = any(t in ("if", "when", "otherwise", "choose", "foreach") for t in tag_stack)
                test_m = re.search(r'\btest\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', attrs_str, re.I)
                if test_m:
                    tval = test_m.group(1) if test_m.group(1) is not None else (test_m.group(2) or "")
                    preds.extend(_parse_xml_if_test_predicates(tval, is_conditional=nested_c))
            elif tname == "when":
                test_m = re.search(r'\btest\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', attrs_str, re.I)
                if test_m:
                    tval = test_m.group(1) if test_m.group(1) is not None else (test_m.group(2) or "")
                    preds.extend(_parse_xml_if_test_predicates(tval, is_conditional=True))
            elif tname == "where":
                seen_where = True
            tag_stack.append(tname)
        elif is_close:
            for idx in range(len(tag_stack) - 1, -1, -1):
                if tag_stack[idx] == tname:
                    tag_stack.pop(idx)
                    break
        pos = tm.end()

    tail_seg = sql_body[pos:]
    is_cond_tail = any(t in ("if", "when", "otherwise", "choose", "foreach") for t in tag_stack)
    _scan_sql_chunk(tail_seg, seen_where or ("where" in tag_stack), "set" in tag_stack, is_cond_tail)
    return preds[:60]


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
    xml_predicates: dict[str, list[dict[str, Any]]] = {}

    for sm in _XML_STMT_RE.finditer(clean):
        tag, sid, raw_body = sm.group(1).lower(), sm.group(2).strip(), sm.group(3)
        body = expand_includes(raw_body)
        if _XML_INCLUDE_RE.search(body):
            raw_statements.append([tag, sid, body[:6000]])
        stmt_preds = _extract_xml_predicates(body, stmt_tag=tag)
        if stmt_preds:
            xml_predicates[sid] = stmt_preds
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
    if xml_predicates:
        out_xml["xmlPredicates"] = xml_predicates
    if external_include_refs:
        out_xml["includeRefs"] = external_include_refs
    if raw_statements:
        out_xml["rawStatements"] = raw_statements
    return out_xml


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
                exp_preds = _extract_xml_predicates(cur_b, stmt_tag=tag)
                if exp_preds:
                    xi.setdefault("xmlPredicates", {})[sid] = exp_preds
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
        if it.get("lombokAccessors"):
            node_info["lombokAccessors"] = dict(it["lombokAccessors"])
        if it.get("springSelfInvocations"):
            node_info["springSelfInvocations"] = list(it["springSelfInvocations"])
        if it.get("methodReturnTypes"):
            node_info["methodReturnTypes"] = dict(it["methodReturnTypes"])
        if it.get("guardCallPairs"):
            node_info["guardCallPairs"] = list(it["guardCallPairs"])
        if it.get("methodPredicates"):
            node_info["methodPredicates"] = dict(it["methodPredicates"])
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

