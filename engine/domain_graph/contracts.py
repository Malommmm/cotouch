"""Data-contract layer, full-type code graph, READ/WRITE table separation, and field lineage."""
from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import Any

_TOKEN_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_JVM_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z_][\w.]*)\s*;", re.M)
_JVM_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z_][\w.*]*)\s*;", re.M)
_JVM_DECL_RE = re.compile(
    r"\b(class|interface|enum|record)\s+([A-Za-z_]\w*)"
    r"(?:\s*<[^{;]*?>)?"
    r"(?:\s*\(([^)]*)\))?"
    r"(?:\s+extends\s+([^{;]+?))?"
    r"(?:\s+implements\s+([^{;]+?))?\s*\{"
)
_TABLE_NAME_RE = re.compile(
    r'@TableName\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_]+)"'
    r'|@Table\s*\([^)]*\bname\s*=\s*"([A-Za-z0-9_]+)"'
)
_TABLE_FIELD_EXIST_FALSE_RE = re.compile(r"@TableField\s*\([^)]*\bexist\s*=\s*false\b")
_TABLE_FIELD_NAME_RE = re.compile(r'@TableField\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_]+)"')
_JVM_FIELD_LINE_RE = re.compile(
    r"^\s*(?:private|protected|public)\s+(?!static\b)(?:final\s+|transient\s+|volatile\s+)*"
    r"([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-zA-Z_]\w*)\s*(?:=[^;]+)?;"
)
_MAPSTRUCT_MAPPING_RE = re.compile(
    r'@Mapping\s*\((?=[^)]*\bsource\s*=\s*"([\w.]+)")(?=[^)]*\btarget\s*=\s*"([\w.]+)")[^)]*\)'
)
_MANAGED_ENTITY_RE = re.compile(
    r"\b(?:BaseMapperX?|MPJBaseMapper|JpaRepository|CrudRepository|PagingAndSortingRepository|MongoRepository)"
    r"\s*<\s*([A-Za-z_]\w*)"
)
_MAPPER_VAR_RE = re.compile(r"\b([A-Z]\w*(?:Mapper|Repository|Dao|Repo))\s+([a-zA-Z_]\w*)\b")
_UPPER_IDENT_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")

_XML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_XML_NS_RE = re.compile(r'<mapper\s+namespace\s*=\s*["\']([^"\']+)["\']')
_XML_FRAG_RE = re.compile(r'<sql\b[^>]*\bid\s*=\s*["\']([^"\']+)["\'][^>]*>([\s\S]*?)</sql>', re.I)
_XML_INCLUDE_RE = re.compile(r'<include\b[^>]*\brefid\s*=\s*["\']([^"\']+)["\'][^>]*/?>', re.I)
_XML_STMT_RE = re.compile(r'<(select|insert|update|delete)\b[^>]*\bid\s*=\s*["\']([^"\']+)["\'][^>]*>([\s\S]*?)</\1>', re.I)
_XML_ANY_ID_RE = re.compile(r'<(?:select|insert|update|delete)\s+[^>]*\bid\s*=\s*["\']([^"\']+)["\']', re.I)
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

_TS_IMPORT_RE = re.compile(r"""(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?['"]([^'"]+)['"]""")
_TS_ENTITY_RE = re.compile(r"""@Entity\s*\(\s*['"]([A-Za-z0-9_]+)['"]""")
_TS_PRISMA_WRITE_RE = re.compile(r"\bprisma\.([a-zA-Z_]\w*)\.(?:create|createMany|update|updateMany|upsert|delete|deleteMany)\s*\(")
_TS_REPO_WRITE_RE = re.compile(r"\b(\w*(?:Repo|Repository))\.(?:save|insert|update|upsert|delete|softDelete|remove)\s*\(")
_TS_TYPE_BLOCK_RE = re.compile(
    r"\b(?:export\s+)?(?:interface|type|class)\s+([A-Z]\w*(?:Dto|DTO|VO|Req|Resp|Request|Response|Form|Row|Item|Entity|Model))\b[^{=]*(?:=\s*)?\{([^}]{1,4000})\}"
)
_TS_PROP_RE = re.compile(r"^\s*(?:readonly\s+|public\s+)?([a-zA-Z_]\w*)\s*\??\s*:", re.M)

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
    if name.endswith(("ReqVO", "RespVO", "VO", "DTO", "Dto", "Request", "Response", "Payload")) or "/vo/" in low_rel or "/dto/" in low_rel:
        return "vo", False
    if "@Mapper" in clean_txt and ("mapstruct" in clean_txt or name.endswith(("Convert", "Converter", "Assembler"))):
        return "convert", False
    if name.endswith(("Convert", "Converter", "Assembler")):
        return "convert", False
    if name.endswith(("Mapper", "Repository", "Dao", "Repo")) and (kind == "interface" or "/dal/" in low_rel or "/mapper/" in low_rel):
        return "mapper", False
    if "@Scheduled" in clean_txt or name.endswith(("Job", "JobHandler", "Listener", "Consumer", "Scheduler")):
        return "job", False
    if name.endswith(("Service", "ServiceImpl", "ServiceSupport", "Facade", "UseCase", "Port", "Api", "ApiImpl")):
        return "service", False
    return "component", False


def _extract_jvm_fields(clean_txt: str, record_params: str | None) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    if record_params:
        for part in record_params.split(","):
            toks = part.strip().split()
            if len(toks) >= 2:
                fname = toks[-1].strip()
                ftype = " ".join(toks[:-1]).split("@")[-1].strip()
                if fname and fname not in seen:
                    seen.add(fname)
                    fields.append({"name": fname, "column": camel_to_snake(fname), "persisted": True, "type": ftype[:60]})
    pending_col: str | None = None
    pending_persisted = True
    for line in clean_txt.splitlines():
        st = line.strip()
        if not st:
            continue
        if "@TableField" in st:
            if _TABLE_FIELD_EXIST_FALSE_RE.search(st):
                pending_persisted = False
            cm = _TABLE_FIELD_NAME_RE.search(st)
            if cm:
                pending_col = cm.group(1).lower()
        fm = _JVM_FIELD_LINE_RE.match(line)
        if fm:
            ftype, fname = fm.group(1).strip(), fm.group(2).strip()
            if fname not in ("serialVersionUID", "log", "logger", "LOG", "INSTANCE") and fname not in seen:
                seen.add(fname)
                fields.append({
                    "name": fname,
                    "column": pending_col or camel_to_snake(fname),
                    "persisted": pending_persisted,
                    "type": ftype[:60],
                })
            pending_col = None
            pending_persisted = True
        elif not st.startswith("@") and st.endswith((";", "{", "}")):
            pending_col = None
            pending_persisted = True
    return fields


def analyze_jvm_file(txt: str, rel: str, stem: str, is_controller: bool = False) -> dict[str, Any]:
    clean = strip_comments_preserve_strings(txt)
    pm = _JVM_PKG_RE.search(clean)
    pkg = pm.group(1) if pm else ""
    explicit_imports: dict[str, str] = {}
    wildcard_pkgs: set[str] = set()
    for imp in _JVM_IMPORT_RE.findall(clean):
        if imp.startswith(_IGNORE_IMPORT_PREFIXES):
            continue
        if imp.endswith(".*"):
            wildcard_pkgs.add(imp[:-2])
        else:
            explicit_imports[imp.rsplit(".", 1)[-1]] = imp

    kind = "class"
    decl_name = stem
    record_params: str | None = None
    ext_str, imp_str = "", ""
    for dm in _JVM_DECL_RE.finditer(clean):
        k, nm, rparams, ext_p, imp_p = dm.group(1), dm.group(2), dm.group(3), dm.group(4) or "", dm.group(5) or ""
        if nm == stem or decl_name == stem:
            kind, decl_name, record_params, ext_str, imp_str = k, nm, rparams, ext_p, imp_p
            if nm == stem:
                break

    role, is_constants = classify_jvm_role(stem, kind, clean, rel, is_controller)
    super_clause = f"{ext_str} {imp_str}"
    managed_m = _MANAGED_ENTITY_RE.search(super_clause)
    managed_entity = managed_m.group(1) if managed_m else None
    super_types = {t for t in _UPPER_IDENT_RE.findall(super_clause) if t not in _IGNORE_SUPERTYPES and t != stem}
    if managed_entity:
        super_types.discard(managed_entity)

    tm = _TABLE_NAME_RE.search(clean)
    explicit_table = (tm.group(1) or tm.group(2)).lower() if tm else None

    fields: list[dict[str, Any]] = []
    if role in ("entity", "vo") or kind == "record":
        fields = _extract_jvm_fields(clean, record_params)
    mappings: list[tuple[str, str]] = []
    if role == "convert":
        mappings = [(m.group(1), m.group(2)) for m in _MAPSTRUCT_MAPPING_RE.finditer(clean)]

    mapper_vars: dict[str, str] = {}
    for mv in _MAPPER_VAR_RE.finditer(clean):
        mtype, mvar = mv.group(1), mv.group(2)
        if mtype != stem:
            mapper_vars[mvar] = mtype
    mapper_calls: dict[str, set[str]] = collections.defaultdict(set)
    for mvar, mtype in mapper_vars.items():
        for meth in re.findall(rf"\b{re.escape(mvar)}\s*\.\s*([a-zA-Z_]\w*)\s*\(", clean):
            mapper_calls[mtype].add(meth)

    tokens = set(_UPPER_IDENT_RE.findall(clean)) - {stem}
    fqcn = f"{pkg}.{stem}" if pkg else stem
    return {
        "stem": stem,
        "fqcn": fqcn,
        "pkg": pkg,
        "file": rel,
        "kind": kind,
        "role": role,
        "isConstants": is_constants,
        "explicitImports": explicit_imports,
        "wildcardPkgs": wildcard_pkgs,
        "superTypes": super_types,
        "managedEntity": managed_entity,
        "explicitTable": explicit_table,
        "fields": fields,
        "mappings": mappings,
        "mapperCalls": dict(mapper_calls),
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
        "paramProps": param_props,
    }


def analyze_python_file(txt: str, rel: str, has_routes: bool = False) -> dict[str, Any]:
    tables = [m.lower() for m in _PY_TABLENAME_RE.findall(txt)]
    classes = [(m.group(1), m.group(2) or "") for m in _PY_CLASS_RE.finditer(txt)]
    role = "controller" if has_routes else ("entity" if tables else "service")
    for cname, bases in classes:
        if not has_routes and (any(x in bases for x in ("BaseModel", "TypedDict", "Schema")) or cname.endswith(("Schema", "Request", "Response", "DTO", "VO"))):
            role = "vo"
            break
    fields: list[dict[str, Any]] = []
    if role in ("entity", "vo"):
        seen: set[str] = set()
        for fm in _PY_FIELD_RE.finditer(txt):
            fn = fm.group(1)
            if not fn.startswith("_") and fn not in ("model_config", "Config") and fn not in seen:
                seen.add(fn)
                fields.append({"name": fn, "column": camel_to_snake(fn), "persisted": True, "type": (fm.group(2) or "")[:50]})
    imports = [m.group(1) for m in _PY_FROM_IMPORT_RE.finditer(txt)]
    has_writes = bool(_PY_WRITE_RE.search(txt))
    return {"file": rel, "role": role, "tables": tables, "fields": fields[:60], "imports": imports,
            "classes": [c[0] for c in classes], "hasWrites": has_writes}


def resolve_ts_import(importer_rel: str, spec: str, known_files: set[str]) -> str | None:
    s = spec.strip()
    if s.startswith("@/") or s.startswith("~/"):
        cand_base = s[2:]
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
        cand_base = "/".join(norm)
    else:
        return None
    for cand in (cand_base, f"{cand_base}.ts", f"{cand_base}.tsx", f"{cand_base}.js", f"{cand_base}.vue",
                 f"{cand_base}/index.ts", f"{cand_base}/index.js", f"{cand_base}/index.vue"):
        if cand in known_files:
            return cand
    return None


def analyze_ts_file(txt: str, rel: str, known_files: set[str], has_routes: bool = False) -> dict[str, Any]:
    imports: list[str] = []
    for m in _TS_IMPORT_RE.finditer(txt):
        target = resolve_ts_import(rel, m.group(1), known_files)
        if target and target != rel:
            imports.append(target)
    tables = [m.lower() for m in _TS_ENTITY_RE.findall(txt)]
    prisma_writes = [camel_to_snake(m) for m in _TS_PRISMA_WRITE_RE.findall(txt)]
    has_repo_writes = bool(_TS_REPO_WRITE_RE.search(txt))
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for bm in _TS_TYPE_BLOCK_RE.finditer(txt):
        for pm in _TS_PROP_RE.finditer(bm.group(2)):
            fn = pm.group(1)
            if fn not in seen:
                seen.add(fn)
                fields.append({"name": fn, "column": camel_to_snake(fn), "persisted": True, "type": ""})
    role = (
        "controller" if has_routes else
        "fe_view" if rel.endswith((".vue", ".tsx", ".jsx")) else
        "entity" if tables or rel.endswith(".entity.ts") else
        "vo" if any(x in rel.lower() for x in (".dto.ts", "/dto/", "/vo/")) else
        "service" if rel.endswith(".service.ts") else "ts_module"
    )
    return {
        "file": rel, "role": role, "imports": sorted(set(imports)), "tables": tables,
        "prismaWriteModels": prisma_writes, "hasRepoWrites": has_repo_writes, "fields": fields[:80],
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
        entity_Nodes[nid] = node_info

    # Map XML writeSqlIds/lockSqlIds by mapper simple/fqcn
    xml_write_methods: dict[str, set[str]] = collections.defaultdict(set)
    table_xmls: dict[str, set[str]] = collections.defaultdict(set)
    for key, xi in mapper_xmls.items():
        xnode = f"be:xml:{key}"
        ns = xi["namespace"]
        m_nid = by_fqcn.get(ns) or by_simple_unique.get(xi["mapperClass"])
        if m_nid:
            add_edge(m_nid, xnode, "BINDS_XML", "EXTRACTED", ns)
            xml_write_methods[m_nid].update(xi.get("writeSqlIds", []))
            xml_write_methods[m_nid].update(xi.get("lockSqlIds", []))
        elif xi["mapperClass"]:
            add_edge(f"be:class:{xi['mapperClass']}", xnode, "BINDS_XML", "INFERRED", ns)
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

    # Resolve class -> class dependencies using package + imports
    for nid, it in meta_by_id.items():
        if it["isConstants"]:
            continue
        visible: dict[str, str] = {}
        if not it["pkg"]:
            visible.update(by_simple_unique)
        for wp in it["wildcardPkgs"]:
            visible.update(by_pkg.get(wp, {}))
        visible.update(by_pkg.get(it["pkg"], {}))
        for simp, imp_fqcn in it["explicitImports"].items():
            if imp_fqcn in by_fqcn:
                visible[simp] = by_fqcn[imp_fqcn]
            else:
                outer = imp_fqcn.rsplit(".", 1)[0]
                if outer in by_fqcn:
                    visible[outer.rsplit(".", 1)[-1]] = by_fqcn[outer]

        # Mapper<DO> generic binding
        if it["managedEntity"]:
            ent_nid = visible.get(it["managedEntity"]) or by_simple_unique.get(it["managedEntity"])
            if ent_nid and ent_nid in meta_by_id:
                add_edge(nid, ent_nid, "MANAGES_ENTITY", "EXTRACTED", it["file"])
                it["managedEntityNode"] = ent_nid

        src_role = it["role"]
        for tok in it["tokens"] | it["superTypes"]:
            dst_id = visible.get(tok)
            if not dst_id or dst_id == nid:
                continue
            dst = meta_by_id.get(dst_id)
            if not dst or dst["isConstants"]:
                continue
            dst_role = dst["role"]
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
            add_edge(nid, dst_id, rel_type, "EXTRACTED", "import+symbol")

    return entity_Nodes, table_xmls
