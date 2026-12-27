"""Day-1 Full-Stack Contract Audit (`route-map`, `shape-check`, `api-impact`), Cross-Stack Shortest-Path Tracer (`trace`), and Multi-Repo Contract Mesh (`mesh`).

Pure Python 3.10+ standard library — 0 LLM tokens, 0 external dependencies.
"""
from __future__ import annotations

import collections
import datetime
import difflib
import heapq
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .cache import try_load_git_fast_scan
from .common import glob_match, read_text
from .contracts import (
    _MP_SERVICE_READ_METHODS,
    _MP_SERVICE_WRITE_METHODS,
    camel_to_snake,
    is_orm_write_method,
    snake_to_camel,
)
from .gateway import (
    extract_gateway_rewrites,
    load_external_snapshots,
    prefix_families_compatible,
    rewrite_url_candidates,
    rewrite_url_candidates_rich,
)
from .query import resolve_code_target
from .scan import normalize_url, scan, url_shapes_match

# Properties that represent JS/TS/Vue/UI/pagination wrappers rather than backend DTO fields.
_SHAPE_IGNORE_FIELDS = {
    "id", "ids", "name", "key", "keys", "value", "values", "label", "text", "title",
    "index", "idx", "row", "item", "data", "list", "rows", "records", "items", "result",
    "results", "total", "count", "size", "length", "page", "pageNum", "pageNo", "pageSize",
    "current", "pages", "limit", "offset", "code", "msg", "message", "success", "ok",
    "status", "state", "type", "loading", "visible", "disabled", "readonly", "checked",
    "selected", "active", "expanded", "editing", "editable", "open", "closed", "show",
    "children", "parent", "hasChildren", "isLeaf", "level", "icon", "color", "tag",
    "style", "class", "className", "slot", "action", "actions", "operation", "operations",
    "btn", "button", "width", "height", "align", "fixed", "sortable", "prop", "field",
    "rules", "error", "errors", "meta", "extra", "params", "query", "headers", "config",
    "options", "ref", "refs", "emit", "props", "attrs", "slots", "route", "router", "store",
    "createTime", "updateTime", "createdAt", "updatedAt", "creator", "updater", "deleted",
    "remark", "sort", "order", "tenantId",
}
_UNREFERENCED_IGNORE_PREFIXES = (
    "/actuator", "/health", "/metrics", "/swagger", "/v2/api-docs", "/v3/api-docs",
    "/error", "/favicon", "/webhook", "/callback", "/notify",
)
_TS_REQUEST_TYPE_RE = re.compile(
    r"(?:Query|Params|Param|Req|ReqVO|Request|Form|Filter|Search|Criteria|Input|Payload|Create|Update|Save|Add|Edit|Import|Export)(?:DTO|VO|Dto|Vo)?$"
)
_DTO_SUFFIX_RE = re.compile(
    r"(?:RespVO|ResponseVO|RespDTO|ResponseDTO|Resp|Response|VO|DTO|Item|Row|Entity|Model)$",
    re.I,
)


def _norm_dto_stem(name: str) -> str:
    s = (name or "").strip()
    for _ in range(2):
        nxt = _DTO_SUFFIX_RE.sub("", s)
        if nxt == s or len(nxt) < 3:
            break
        s = nxt
    return s.lower()
_BYPASS_ROLES = {"job", "listener", "event_consumer", "guard", "interceptor"}
_BE_PERM_RELS = ("CHECKS_PERMISSION", "GUARDS_PERM")
_FE_PERM_RELS = ("GUARDS_UI_PERMISSION", "CHECKS_PERM")
_ALL_PERM_RELS = _BE_PERM_RELS + _FE_PERM_RELS
_CACHE_RELS = ("CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE", "READS_CACHE", "WRITES_CACHE", "EVICTS_CACHE")
_EVENT_SUB_RELS = ("HANDLES_EVENT", "SUBSCRIBES_EVENT")
_ALL_EVENT_RELS = ("PUBLISHES_EVENT",) + _EVENT_SUB_RELS
_FORWARD_TRACE_RELS = {
    "RENDERS_VIEW", "FE_IMPORTS", "CALLS_HTTP", "HANDLED_BY", "RETURNS_DTO", "ACCEPTS_DTO",
    "CALLS", "CALLS_WRITE_SERVICE", "CALLS_REPO_WRITE", "CALLS_REPO_READ", "BINDS_XML",
    "IMPL_OF", "IMPLEMENTS", "DEPENDS_ON", "WRITES_TABLE", "READS_TABLE", "LOCKS_TABLE",
    "MAPS_TABLE", "WRITES_STORE", "READS_STORE", "MAPS_STORE", "CALLS_GRPC",
    "IMPLEMENTS_GRPC", "PUBLISHES_EVENT", "HANDLES_EVENT", "SUBSCRIBES_EVENT",
    "CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE", "WRITES_CACHE", "READS_CACHE", "EVICTS_CACHE",
    "LOCKS_KEY", "CHECKS_PERMISSION", "GUARDS_UI_PERMISSION", "GUARDS_PERM", "CHECKS_PERM", "ADVISES",
    "DEFERS_AFTER_COMMIT", "NAVIGATES_TO",
}


def _edge_indexes(inv: dict[str, Any]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    out_by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    in_by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in inv.get("edges") or ():
        out_by[e["source"]].append(e)
        in_by[e["target"]].append(e)
    return out_by, in_by


def _node_file(nodes: dict[str, Any], nid: str) -> str:
    return str((nodes.get(nid) or {}).get("file") or nid)


def _node_short(nodes: dict[str, Any], nid: str) -> str:
    if nid.startswith("be:class:"):
        return nid[len("be:class:"):]
    if nid.startswith("db:table:"):
        return nid[len("db:table:"):]
    if nid.startswith("api:"):
        return nid[len("api:"):]
    if nid.startswith("state:store:"):
        return nid[len("state:store:"):]
    if nid.startswith("grpc:"):
        return nid[len("grpc:"):]
    return _node_file(nodes, nid)


def _collect_dto_fields_for_node(
    nodes: dict[str, Any],
    dto_nid: str,
    out_by: dict[str, list[dict[str, Any]]] | None = None,
    depth: int = 0,
) -> set[str]:
    meta = nodes.get(dto_nid) or {}
    out: set[str] = set()
    for f in (meta.get("fields") or ()):
        if isinstance(f, dict):
            for k in ("name", "jsonName", "alias", "column"):
                v = str(f.get(k) or "").strip()
                if v:
                    out.add(v)
                    out.add(snake_to_camel(v))
                    out.add(camel_to_snake(v))
        elif isinstance(f, str) and f.strip():
            out.add(f.strip())
    # Expand 1 hop into nested child VO/DO/Entity classes (e.g. OrderDetail -> OrderItem, ProductParam -> SkuStock)
    if out_by is not None and depth < 1:
        for e in out_by.get(dto_nid, ()):
            if e["relation"] in ("DEPENDS_ON", "EXTENDS", "IMPLEMENTS"):
                tgt = e["target"]
                t_role = str((nodes.get(tgt) or {}).get("role") or "")
                if t_role in ("vo", "dto", "entity", "model", "do", ""):
                    out.update(_collect_dto_fields_for_node(nodes, tgt, out_by, depth + 1))
    return out


def _build_dto_name_lookup(nodes: dict[str, Any]) -> dict[str, list[str]]:
    """Map simple backend DTO/entity class names to candidate node IDs for module-aware recursive nested schema lookup."""
    lookup: dict[str, list[str]] = collections.defaultdict(list)
    for nid, meta in nodes.items():
        if not nid.startswith(("be:class:", "be:py:", "be:go:", "be:ts:")):
            continue
        if not (meta.get("fields") or ()):
            continue
        if nid.startswith("be:class:"):
            simple = nid[len("be:class:"):].rsplit(".", 1)[-1]
            if nid not in lookup[simple]:
                lookup[simple].append(nid)
        else:
            for cls_nm in (meta.get("classes") or ()):
                if nid not in lookup[str(cls_nm)]:
                    lookup[str(cls_nm)].append(nid)
            for fobj in (meta.get("fields") or ()):
                if isinstance(fobj, dict) and fobj.get("owner") and nid not in lookup[str(fobj["owner"])]:
                    lookup[str(fobj["owner"])].append(nid)
    return dict(lookup)


def _pick_nested_dto_candidate(parent_file: str, candidates: list[str], nodes: dict[str, Any]) -> str:
    if len(candidates) == 1:
        return candidates[0]
    p_parts = Path(parent_file).parts[:-1] if parent_file else ()
    best_nid = candidates[0]
    best_score = -1
    for cnid in candidates:
        cfile = str((nodes.get(cnid) or {}).get("file") or "")
        c_parts = Path(cfile).parts[:-1] if cfile else ()
        shared = 0
        for a, b in zip(p_parts, c_parts):
            if a == b:
                shared += 1
            else:
                break
        if shared > best_score:
            best_score = shared
            best_nid = cnid
    return best_nid


def _canon_nested_path(path_str: str) -> str:
    return ".".join(re.sub(r"_+", "", seg.lower()) for seg in path_str.split(".") if seg)


def _collect_nested_be_children(
    nodes: dict[str, Any],
    dto_nids: list[str],
    dto_lookup: dict[str, list[str]],
    max_depth: int = 6,
) -> dict[str, tuple[str, set[str]]]:
    """Build `nested_field_path -> (child_dto_name, child_field_names)` up to `max_depth` nested containers."""
    out: dict[str, tuple[str, set[str]]] = {}

    def _walk(cur_nid: str, prefix: str, depth: int, visited: set[str]) -> None:
        if depth > max_depth or cur_nid in visited:
            return
        visited2 = visited | {cur_nid}
        meta = nodes.get(cur_nid) or {}
        parent_file = str(meta.get("file") or "")
        for f in (meta.get("fields") or ()):
            if not isinstance(f, dict):
                continue
            fname = str(f.get("jsonName") or f.get("name") or "").strip()
            if not fname:
                continue
            refs = f.get("refTypes") or ()
            for rtype in refs:
                cands = dto_lookup.get(rtype) or []
                if not cands:
                    continue
                child_nid = _pick_nested_dto_candidate(parent_file, cands, nodes)
                if not child_nid or child_nid in visited2:
                    continue
                child_meta = nodes.get(child_nid) or {}
                child_flds: set[str] = set()
                for cf in (child_meta.get("fields") or ()):
                    if isinstance(cf, dict):
                        c_own = str(cf.get("owner") or "")
                        if c_own and c_own != rtype:
                            continue
                        for k in ("name", "jsonName", "alias", "column"):
                            v = str(cf.get(k) or "").strip()
                            if v:
                                child_flds.add(v)
                                child_flds.add(snake_to_camel(v))
                                child_flds.add(camel_to_snake(v))
                if child_flds:
                    canon_seg = re.sub(r"_+", "", fname.lower())
                    canon_path = f"{prefix}.{canon_seg}" if prefix else canon_seg
                    for variant in (canon_path, f"{prefix}.{fname}".lstrip("."), f"{prefix}.{fname}".lstrip(".").lower()):
                        if variant and variant not in out:
                            out[variant] = (rtype, child_flds)
                    _walk(child_nid, canon_path, depth + 1, visited2)

    for dnid in dto_nids:
        _walk(dnid, "", 1, set())
    return out


def _collect_frontend_consumers(
    api_client_nid: str,
    fn_names: list[str],
    nodes: dict[str, Any],
    in_by: dict[str, list[dict[str, Any]]],
    out_by: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Walk 1-2 hops upstream from an API client module to UI pages/components, hooks, query keys & stores."""
    ui_nodes: set[str] = set()
    hook_nodes: set[str] = set()
    query_keys: set[str] = set()
    stores: set[str] = set()
    perms: set[str] = set()

    client_meta = nodes.get(api_client_nid) or {}
    client_file = str(client_meta.get("file") or "")
    if client_file.endswith((".vue", ".tsx", ".jsx")):
        ui_nodes.add(api_client_nid)

    fn_set = {f for f in fn_names if f}
    frontier: list[tuple[str, int]] = [(api_client_nid, 0)]
    visited: set[str] = {api_client_nid}
    while frontier:
        cur, depth = frontier.pop(0)
        if depth >= 2:
            continue
        for e in in_by.get(cur, ()):
            if e["relation"] not in ("FE_IMPORTS", "DEPENDS_ON"):
                continue
            if depth == 0 and fn_set and e.get("symbols"):
                if not (fn_set & set(e["symbols"])):
                    continue
            src = e["source"]
            if src in visited:
                continue
            visited.add(src)
            s_meta = nodes.get(src) or {}
            s_file = str(s_meta.get("file") or "")
            s_role = str(s_meta.get("role") or "")
            if s_file.endswith((".vue", ".tsx", ".jsx")) or s_role in ("fe_view", "fe_component", "page"):
                ui_nodes.add(src)
            elif "hook" in s_file.lower() or "composable" in s_file.lower() or s_role in ("fe_store", "store"):
                hook_nodes.add(src)
                frontier.append((src, depth + 1))
            else:
                frontier.append((src, depth + 1))

    for nid in visited:
        for e in out_by.get(nid, ()):
            rel = e["relation"]
            tgt = e["target"]
            if rel in _CACHE_RELS and tgt.startswith("cache:"):
                query_keys.add(tgt[len("cache:"):])
            elif rel in ("READS_STORE", "WRITES_STORE", "MAPS_STORE") and tgt.startswith("state:store:"):
                stores.add(tgt[len("state:store:"):])
            elif rel in _ALL_PERM_RELS and tgt.startswith("perm:"):
                perms.add(tgt[len("perm:"):])

    return {
        "uiNodes": sorted(ui_nodes),
        "hookNodes": sorted(hook_nodes),
        "uiFiles": sorted({_node_file(nodes, n) for n in ui_nodes}),
        "hookFiles": sorted({_node_file(nodes, n) for n in hook_nodes}),
        "queryKeys": sorted(query_keys),
        "stores": sorted(stores),
        "fePerms": sorted(perms),
    }


def _is_bypass_entity(nodes: dict[str, Any], nid: str, tbl: str = "") -> bool:
    meta = nodes.get(nid) or {}
    role = str(meta.get("role") or "")
    name = _node_short(nodes, nid)
    if role in _BYPASS_ROLES or bool(re.search(r"(?:Job|Task|Scheduler|Consumer|Receiver|Listener)$", name)):
        return True
    if tbl:
        if tbl in (meta.get("asyncWriteTables") or ()) or tbl in (meta.get("afterCommitWriteTables") or ()):
            return True
    return False


def _bypass_writers_for_table(
    tbl: str,
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
) -> list[str]:
    """O(local-neighborhood) lookup of @Scheduled / @Async / afterCommit / MQ / Listener bypass writers mutating `tbl`."""
    tnid = f"db:table:{tbl}"
    q: collections.deque[tuple[str, int]] = collections.deque([(tnid, 0)])
    visited: set[str] = {tnid}
    found: dict[str, str] = {}
    while q:
        cur, d = q.popleft()
        if d >= 5:
            continue
        # Bridge ServiceImpl -> Service interface (`out_by` IMPLEMENTS/IMPL_OF) so jobs/afterCommit calling the interface are reached
        if d > 0 and cur.startswith("be:class:"):
            for oe in out_by.get(cur, ()):
                if oe["relation"] in ("IMPLEMENTS", "IMPL_OF") and oe["target"] not in visited:
                    visited.add(oe["target"])
                    q.append((oe["target"], d))
        for e in in_by.get(cur, ()):
            erel = e["relation"]
            src = e["source"]
            if d == 0:
                if erel not in ("WRITES_TABLE", "LOCKS_TABLE"):
                    continue
            else:
                if erel not in ("BINDS_XML", "CALLS_REPO_WRITE", "CALLS_WRITE_SERVICE", "CALLS", "IMPLEMENTS", "IMPL_OF", "DEFERS_AFTER_COMMIT"):
                    # Allow DEPENDS_ON specifically when the caller is itself a Job/Task/Receiver/Listener calling a write service
                    if not (erel == "DEPENDS_ON" and _is_bypass_entity(nodes, src, tbl)):
                        continue
            if src in visited:
                continue
            visited.add(src)
            src_meta = nodes.get(src) or {}
            if erel == "DEFERS_AFTER_COMMIT":
                found[src] = f"{src}||{_node_short(nodes, src)} (afterCommit -> {tbl})"
                q.append((src, d + 1))
            elif _is_bypass_entity(nodes, src, tbl):
                if tbl in (src_meta.get("asyncWriteTables") or ()):
                    role_b = "@Async"
                elif tbl in (src_meta.get("afterCommitWriteTables") or ()):
                    role_b = "afterCommit"
                else:
                    role_b = str(src_meta.get("role") or "bypass")
                found[src] = f"{src}||{_node_short(nodes, src)} ({role_b} -> {tbl})"
                q.append((src, d + 1))
            else:
                q.append((src, d + 1))
    return sorted(found.values())


def _collect_backend_downstream(
    ctrl_nid: str,
    nodes: dict[str, Any],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
    writers_cache: dict[str, list[str]] | None = None,
    handler_fn: str = "",
    http_method: str = "",
) -> dict[str, Any]:
    """Trace Controller(#handler_fn) -> Service -> Mapper/XML -> DB Tables & pinned bypass writers with method-level scoping."""
    services: set[str] = set()
    xmls: set[str] = set()
    write_tables: set[str] = set()
    read_tables: set[str] = set()
    be_perms: set[str] = set()
    events: set[str] = set()
    caches: set[str] = set()
    is_get_ep = (http_method or "").upper() == "GET"

    # Queue carries `(node_id, depth, scoped_methods_or_None, is_deferred)` so controller handler methods don't bleed unrelated services/tables
    init_methods: frozenset[str] | None = frozenset({handler_fn}) if handler_fn else None
    q: collections.deque[tuple[str, int, frozenset[str] | None, bool]] = collections.deque([(ctrl_nid, 0, init_methods, False)])
    seen: set[str] = {ctrl_nid}
    sync_seen: set[str] = {ctrl_nid}
    seen_scoped: set[tuple[str, frozenset[str] | None, bool]] = {(ctrl_nid, init_methods, False)}

    def _allowed_for_scoped_methods(
        meta: dict[str, Any], scoped_ms: frozenset[str]
    ) -> tuple[bool, set[str], dict[str, set[str]], set[str]]:
        """Expand `scoped_ms` up to 4 intra-class hops and return (matched_any, allowed_target_names, target_name -> called_methods, direct_write_tables)."""
        fn_calls = meta.get("functionCalls") or {}
        m_collabs = meta.get("methodCollabCalls") or {}
        m_mappers = meta.get("methodMapperCalls") or {}
        m_wtables = meta.get("methodWriteTables") or {}
        known_fns = (
            set(meta.get("functions") or ())
            | set(fn_calls.keys())
            | set(m_collabs.keys())
            | set(m_mappers.keys())
            | set(m_wtables.keys())
        )
        matched_ms = {m for m in scoped_ms if m in known_fns}
        if not matched_ms:
            return False, set(), {}, set()
        expanded_ms = set(matched_ms)
        for _ in range(4):
            added_any = False
            for m in list(expanded_ms):
                for sym in fn_calls.get(m, ()):
                    if sym in known_fns and sym not in expanded_ms:
                        expanded_ms.add(sym)
                        added_any = True
            if not added_any:
                break
        allowed_syms: set[str] = set()
        collab_methods: dict[str, set[str]] = collections.defaultdict(set)
        direct_wt: set[str] = set()
        for m in expanded_ms:
            allowed_syms.update(fn_calls.get(m, ()))
            for ctype, cms in (m_collabs.get(m) or {}).items():
                allowed_syms.add(ctype)
                collab_methods[ctype].update(cms)
            for mtype, mms in (m_mappers.get(m) or {}).items():
                allowed_syms.add(mtype)
                collab_methods[mtype].update(mms)
            direct_wt.update(m_wtables.get(m, ()))
        return True, allowed_syms, collab_methods, direct_wt

    def _xml_edge_sql_ids(edge: dict[str, Any]) -> set[str]:
        syms = {str(s) for s in (edge.get("symbols") or ()) if s}
        if syms:
            return syms
        ev = str(edge.get("evidence") or "")
        if "#" in ev:
            return {p.strip() for p in ev.split("#", 1)[1].split(",") if p.strip()}
        return set()

    def _edge_evidence_method(edge: dict[str, Any]) -> str:
        ev = str(edge.get("evidence") or "")
        if "#" in ev:
            return ev.rsplit("#", 1)[1].strip()
        return ""

    start_scoped = False
    while q:
        cur, d, scoped_ms, cur_deferred = q.popleft()
        c_meta = nodes.get(cur) or {}
        if c_meta.get("role") == "service" and cur != ctrl_nid:
            services.add(cur)
        elif cur.startswith("be:xml:"):
            xmls.add(_node_file(nodes, cur))

        allowed_syms: set[str] = set()
        collab_methods: dict[str, set[str]] = {}
        scoped_wt: set[str] = set()
        is_scoped = False
        is_mapper_scoped = False
        mapper_builtin_write = False
        mapper_builtin_read = False
        is_xml_scoped = False

        if scoped_ms and cur.startswith("be:xml:"):
            is_scoped = True
            is_xml_scoped = True
        elif scoped_ms and cur.startswith("be:class:") and c_meta.get("role") == "mapper":
            is_scoped = True
            is_mapper_scoped = True
            xml_sql_ids: set[str] = set()
            for oe in out_by.get(cur, ()):
                if oe["relation"] == "BINDS_XML":
                    xml_sql_ids.update(str(s) for s in (oe.get("symbols") or ()) if s)
            annot_w_meths = set(c_meta.get("annotWriteMethods") or ())
            annot_m_w = c_meta.get("annotMethodWriteTables") or {}
            annot_m_r = c_meta.get("annotMethodReadTables") or {}
            for m in scoped_ms:
                write_tables.update(annot_m_w.get(m, ()))
                read_tables.update(annot_m_r.get(m, ()))
            non_xml_ms = {
                m for m in scoped_ms
                if m not in xml_sql_ids and m not in annot_m_w and m not in annot_m_r
            }
            mapper_builtin_write = any(
                is_orm_write_method(m) or m in _MP_SERVICE_WRITE_METHODS or m in annot_w_meths
                for m in non_xml_ms
            )
            mapper_builtin_read = any(
                not (is_orm_write_method(m) or m in _MP_SERVICE_WRITE_METHODS or m in annot_w_meths)
                for m in non_xml_ms
            )
        elif scoped_ms and cur.startswith("be:class:"):
            matched_any, allowed_syms, collab_methods, scoped_wt = _allowed_for_scoped_methods(c_meta, scoped_ms)
            if matched_any:
                is_scoped = True
                write_tables.update(scoped_wt)
            elif c_meta.get("mpServiceTable"):
                mp_tbl = str(c_meta["mpServiceTable"])
                mp_w = any(m in _MP_SERVICE_WRITE_METHODS for m in scoped_ms)
                mp_r = any(m in _MP_SERVICE_READ_METHODS for m in scoped_ms)
                if mp_w or mp_r:
                    is_scoped = True
                    if mp_w:
                        write_tables.add(mp_tbl)
                    if mp_r:
                        read_tables.add(mp_tbl)
        if d == 0 and is_scoped:
            start_scoped = True

        for e in out_by.get(cur, ()):
            rel = e["relation"]
            tgt = e["target"]
            if rel == "WRITES_TABLE" or rel == "LOCKS_TABLE":
                if tgt.startswith("db:table:"):
                    tname = tgt[len("db:table:"):]
                    if is_xml_scoped and scoped_ms:
                        e_sids = _xml_edge_sql_ids(e)
                        if (e_sids and (e_sids & scoped_ms)) or (not e_sids and not is_get_ep):
                            write_tables.add(tname)
                    elif is_mapper_scoped:
                        if mapper_builtin_write:
                            write_tables.add(tname)
                    elif is_scoped:
                        if tname in scoped_wt or f"table:{tname}" in allowed_syms:
                            write_tables.add(tname)
                    elif not is_get_ep:
                        # Unscoped fallback: never let a GET endpoint blindly absorb class-wide write tables
                        write_tables.add(tname)
            elif rel == "READS_TABLE":
                if tgt.startswith("db:table:"):
                    tname = tgt[len("db:table:"):]
                    if is_xml_scoped and scoped_ms:
                        e_sids = _xml_edge_sql_ids(e)
                        if not e_sids or (e_sids & scoped_ms):
                            read_tables.add(tname)
                    elif is_mapper_scoped:
                        if mapper_builtin_read:
                            read_tables.add(tname)
                    elif not is_scoped or f"table:{tname}" in allowed_syms:
                        read_tables.add(tname)
            elif rel in _ALL_PERM_RELS and tgt.startswith("perm:"):
                ev_m = _edge_evidence_method(e)
                if not scoped_ms or not ev_m or ev_m in scoped_ms:
                    be_perms.add(tgt[len("perm:"):])
            elif rel in _ALL_EVENT_RELS and tgt.startswith("event:"):
                ev_m = _edge_evidence_method(e)
                if not scoped_ms or not ev_m or ev_m in scoped_ms:
                    events.add(tgt[len("event:"):])
            elif rel in _CACHE_RELS and tgt.startswith("cache:"):
                ev_m = _edge_evidence_method(e)
                if not scoped_ms or not ev_m or ev_m in scoped_ms:
                    caches.add(tgt[len("cache:"):])
            elif d < 4 and rel in (
                "CALLS", "CALLS_WRITE_SERVICE", "CALLS_REPO_WRITE", "CALLS_REPO_READ", "CALLS_REPO",
                "IMPL_OF", "IMPLEMENTS", "BINDS_XML", "DEPENDS_ON", "DEFERS_AFTER_COMMIT",
            ):
                if tgt.startswith(("db:table:", "api:", "state:")):
                    continue
                if is_xml_scoped and rel == "DEPENDS_ON" and tgt.startswith("be:xml:"):
                    # `<include>` table refs are already inlined onto each XML statement ID
                    continue
                if is_mapper_scoped and rel == "BINDS_XML":
                    b_syms = {str(s) for s in (e.get("symbols") or ()) if s}
                    if b_syms and scoped_ms and not (b_syms & scoped_ms):
                        continue
                tgt_short = _node_short(nodes, tgt)
                tgt_tail = tgt_short.rsplit(".", 1)[-1]
                # Enforce method-level filter when we have resolved the active method's symbol/call footprint
                if is_scoped and rel in ("DEPENDS_ON", "CALLS", "CALLS_WRITE_SERVICE", "CALLS_REPO_WRITE", "CALLS_REPO_READ", "CALLS_REPO", "DEFERS_AFTER_COMMIT"):
                    if tgt_short not in allowed_syms and tgt_tail not in allowed_syms:
                        continue
                # Determine next-hop method scope if we know which exact method(s) were called on `tgt`
                next_scope: frozenset[str] | None = None
                if is_mapper_scoped and rel == "BINDS_XML":
                    next_scope = scoped_ms
                elif is_scoped and rel in ("IMPLEMENTS", "IMPL_OF"):
                    next_scope = scoped_ms
                elif is_scoped:
                    next_cms = collab_methods.get(tgt_short) or collab_methods.get(tgt_tail)
                    if next_cms:
                        next_scope = frozenset(next_cms)
                    elif rel == "DEFERS_AFTER_COMMIT" and e.get("symbols"):
                        next_scope = frozenset(e["symbols"])
                elif rel == "DEFERS_AFTER_COMMIT" and e.get("symbols"):
                    next_scope = frozenset(e["symbols"])

                next_deferred = cur_deferred or (rel == "DEFERS_AFTER_COMMIT")
                state_k = (tgt, next_scope, next_deferred)
                if state_k not in seen_scoped:
                    seen_scoped.add(state_k)
                    seen.add(tgt)
                    if not next_deferred:
                        sync_seen.add(tgt)
                    q.append((tgt, d + 1, next_scope, next_deferred))
                # Also hop from interface -> implementing ServiceImpl (inheriting `next_scope`!)
                if tgt.startswith("be:class:") and rel not in ("IMPLEMENTS", "IMPL_OF"):
                    for ie in in_by.get(tgt, ()):
                        if ie["relation"] in ("IMPLEMENTS", "IMPL_OF") and ie["source"] != cur:
                            impl_k = (ie["source"], next_scope, next_deferred)
                            if impl_k not in seen_scoped:
                                seen_scoped.add(impl_k)
                                seen.add(ie["source"])
                                if not next_deferred:
                                    sync_seen.add(ie["source"])
                                q.append((ie["source"], d + 1, next_scope, next_deferred))

    bypass_writers: set[str] = set()
    wcache = writers_cache if writers_cache is not None else {}
    for tbl in sorted(write_tables):
        if tbl not in wcache:
            wcache[tbl] = _bypass_writers_for_table(tbl, nodes, out_by, in_by)
        for entry in wcache[tbl]:
            ent_id, _, disp = entry.partition("||")
            ent_meta = nodes.get(ent_id) or {}
            is_async_on_tbl = tbl in (ent_meta.get("asyncWriteTables") or ())
            if ent_id not in sync_seen or is_async_on_tbl:
                bypass_writers.add(disp)

    return {
        "services": sorted(_node_short(nodes, s) for s in services),
        "serviceNodes": sorted(services),
        "mapperXmls": sorted(xmls),
        "writeTables": sorted(write_tables),
        "readTables": sorted(read_tables - write_tables),
        "bypassWriters": sorted(bypass_writers)[:12],
        "bePerms": sorted(be_perms),
        "events": sorted(events),
        "caches": sorted(caches),
        "methodScoped": start_scoped,
    }


def collect_method_downstream(
    cg: dict[str, Any],
    seed_nids: list[str],
    active_symbol: str | None = None,
) -> dict[str, Any]:
    """Unified method-scoped backend downstream tracer (`api:*` / Controller#m / Service#m -> Mapper#m -> XML#sqlId).

    Shared across `route-map`, `api-impact`, and `brief` so method-level write-table attribution stays identical everywhere.
    """
    nodes = cg.get("nodes", {}) or {}
    edges = cg.get("edges", []) or []
    out_by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    in_by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in edges:
        out_by[e["source"]].append(e)
        in_by[e["target"]].append(e)

    starts: list[tuple[str, str]] = []
    seen_starts: set[tuple[str, str]] = set()

    def _add_start(nid: str, fn: str) -> None:
        if not nid or nid not in nodes:
            return
        key = (nid, fn)
        if key not in seen_starts:
            seen_starts.add(key)
            starts.append(key)

    for s in seed_nids:
        if s.startswith("api:"):
            ameta = nodes.get(s) or {}
            hdl = active_symbol or str(ameta.get("handler") or "")
            for oe in out_by.get(s, ()):
                if oe["relation"] == "HANDLED_BY":
                    _add_start(oe["target"], hdl)
        elif s.startswith(("be:class:", "be:mod:")):
            fn = active_symbol or ""
            _add_start(s, fn)
            # If starting from a Java interface (e.g. `OrderService#cancelOrder`), also trace its implementations
            for ie in in_by.get(s, ()):
                if ie["relation"] in ("IMPLEMENTS", "IMPL_OF"):
                    _add_start(ie["source"], fn)

    write_tables: set[str] = set()
    read_tables: set[str] = set()
    services: set[str] = set()
    service_nodes: set[str] = set()
    xmls: set[str] = set()
    any_scoped = False
    wcache: dict[str, list[str]] = {}
    for st_nid, st_fn in starts:
        ds = _collect_backend_downstream(st_nid, nodes, out_by, in_by, writers_cache=wcache, handler_fn=st_fn)
        write_tables.update(ds.get("writeTables") or ())
        read_tables.update(ds.get("readTables") or ())
        services.update(ds.get("services") or ())
        service_nodes.update(ds.get("serviceNodes") or ())
        xmls.update(ds.get("mapperXmls") or ())
        if ds.get("methodScoped"):
            any_scoped = True

    return {
        "writeTables": sorted(write_tables),
        "readTables": sorted(read_tables - write_tables),
        "services": sorted(services),
        "serviceNodes": sorted(service_nodes),
        "mapperXmls": sorted(xmls),
        "methodScoped": any_scoped,
    }


def _flatten_csv_args(items: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in items or ():
        for part in str(raw).split(","):
            s = part.strip()
            if s:
                out.append(s)
    return out


def scan_for_audit(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    use_cache: bool = True,
    only_repos: list[str] | None = None,
) -> dict[str, Any]:
    """Reuse warm full-workspace cache when available; on cold/dirty scans, skip omitted sibling repos without clobbering full-workspace caches."""
    only_list = _flatten_csv_args(only_repos)
    audit_ctx = {"root": root, "prof": prof, "sib": sib}
    if use_cache:
        fast = try_load_git_fast_scan(root, prof, sib)
        if fast is not None:
            fast["_auditCtx"] = audit_ctx
            return fast
    if only_list and sib:
        keep_aliases = set(only_list)
        scoped_sib = {a: s for a, s in sib.items() if a in keep_aliases}
        if len(scoped_sib) < len(sib):
            scoped_prof = {
                **prof,
                "siblingRepos": {
                    a: c for a, c in (prof.get("siblingRepos") or {}).items()
                    if a in scoped_sib
                },
            }
            res = scan(
                root,
                scoped_prof,
                scoped_sib,
                use_cache=use_cache,
                persist_cache=False,
                file_records_prof=prof,
            )
            res["knownSiblingAliases"] = sorted(sib.keys())
            res["_auditCtx"] = audit_ctx
            return res
    res = scan(root, prof, sib, use_cache=use_cache)
    res.setdefault("knownSiblingAliases", sorted(sib.keys()))
    res["_auditCtx"] = audit_ctx
    return res


def _split_repo_path(fpath: str, known_aliases: set[str]) -> tuple[str, str]:
    norm = (fpath or "").replace("\\", "/").strip()
    if ":" in norm:
        head, rest = norm.split(":", 1)
        if head == "primary":
            return "primary", rest.lstrip("/")
        if head in known_aliases:
            return head, rest.lstrip("/")
    return "primary", norm.lstrip("/")


def _path_matches_rule(rel: str, full_rel: str, rule: str) -> bool:
    r = rule.replace("\\", "/").strip()
    if not r:
        return False
    if "*" in r or "?" in r:
        return glob_match(rel, [r]) or glob_match(full_rel, [r])
    r_no_trail = r.strip("/")
    if not r_no_trail:
        return False
    for cand in (rel, full_rel):
        if cand == r_no_trail or cand.startswith(r_no_trail + "/"):
            return True
        if f"/{r_no_trail}/" in f"/{cand}/":
            return True
    return False


def _make_scope_matcher(
    inv: dict[str, Any],
    only_repos: list[str] | None = None,
    exclude_prefixes: list[str] | None = None,
    respect_monitored_prefixes: bool = True,
):
    known_aliases = (
        set((inv.get("siblings") or {}).keys())
        | set((inv.get("siblingScopes") or {}).keys())
        | set(inv.get("knownSiblingAliases") or ())
    )
    sib_scopes = inv.get("siblingScopes") or {}
    only_list = _flatten_csv_args(only_repos)
    allowed_repos = ({"primary"} | set(only_list)) if only_list else None
    excl_rules = _flatten_csv_args(exclude_prefixes)

    def _in_scope(fpath: str) -> bool:
        if not fpath:
            return True
        repo, rel = _split_repo_path(fpath, known_aliases)
        if allowed_repos is not None and repo not in allowed_repos:
            return False
        scope_cfg = sib_scopes.get(repo) or {}
        sb = str(scope_cfg.get("srcBase") or "").strip("/")
        full_rel = f"{sb}/{rel}" if (sb and not rel.startswith(sb + "/")) else rel
        if respect_monitored_prefixes and repo != "primary":
            from .guards import matches_monitored_prefixes
            if not matches_monitored_prefixes(rel, sb, scope_cfg.get("monitoredPrefixes") or ()):
                return False
        for ex in excl_rules:
            ex_n = ex.replace("\\", "/").strip()
            if not ex_n:
                continue
            if ex_n.endswith(":"):
                if repo == ex_n[:-1]:
                    return False
            elif ":" in ex_n:
                ex_repo, ex_sub = ex_n.split(":", 1)
                if repo == ex_repo and _path_matches_rule(rel, full_rel, ex_sub):
                    return False
            else:
                if _path_matches_rule(rel, full_rel, ex_n):
                    return False
        return True

    return _in_scope


def _compute_fe_coverage(inv: dict[str, Any], in_scope_fn, only_repos: list[str] | None = None) -> dict[str, Any]:
    nodes = inv.get("entityNodes") or {}
    api_files_scanned = 0
    api_files_with_calls = 0
    extracted_calls_total = 0
    unresolved_calls_total = 0
    custom_factory_calls_total = 0
    excluded_by_scope = 0
    unparsed_api_files: list[str] = []

    for nid, meta in sorted(nodes.items()):
        if not nid.startswith(("fe:", "be:ts:")):
            continue
        fpath = str(meta.get("file") or "")
        role = str(meta.get("role") or "")
        if role == "controller":
            continue
        if not in_scope_fn(fpath):
            excluded_by_scope += 1
            continue
        tel = meta.get("apiTelemetry")
        if not isinstance(tel, dict):
            continue
        ext_c = int(tel.get("extractedCalls") or 0)
        unres_c = int(tel.get("unresolvedCalls") or 0)
        fac_c = int(tel.get("customFactoryCalls") or 0)
        extracted_calls_total += ext_c
        unresolved_calls_total += unres_c
        custom_factory_calls_total += fac_c
        if tel.get("isApiModule"):
            api_files_scanned += 1
            if ext_c > 0:
                api_files_with_calls += 1
            else:
                unparsed_api_files.append(fpath)

    rate = round(api_files_with_calls / api_files_scanned, 3) if api_files_scanned else None
    unresolved_share = unresolved_calls_total / max(1, extracted_calls_total + unresolved_calls_total)
    warnings: list[str] = [
        str(w) for w in (inv.get("warnings") or ())
        if isinstance(w, str) and w.startswith("SIBLING_REPO_UNAVAILABLE")
    ]

    only_list = _flatten_csv_args(only_repos)
    if only_list:
        all_known = (
            {"primary"}
            | set((inv.get("siblings") or {}).keys())
            | set((inv.get("siblingScopes") or {}).keys())
            | set(inv.get("knownSiblingAliases") or ())
        )
        unknown_req = [r for r in only_list if r not in all_known]
        if unknown_req:
            warnings.append(
                f"UNKNOWN_ONLY_REPO: Requested --only-repo alias(es) {', '.join(unknown_req)} not found "
                f"(available: {', '.join(sorted(all_known))}). Results may exclude intended sibling repositories."
            )

    if api_files_scanned >= 3 and (
        (rate is not None and rate < 0.5)
        or (unresolved_calls_total >= 5 and unresolved_share >= 0.15)
        or custom_factory_calls_total >= 3
    ):
        pct = f"{int(round((rate or 0.0) * 100))}%"
        warnings.append(
            f"LOW_FE_EXTRACTION: Only {api_files_with_calls}/{api_files_scanned} frontend API modules ({pct}) "
            f"yielded statically extracted HTTP calls ({unresolved_calls_total} unresolved request calls, "
            f"{custom_factory_calls_total} custom API factory calls). Do NOT treat `orphanFrontendCalls: 0` "
            "as proof of zero 404s; reuse `--format json --limit 0` backend endpoints with a project-tailored script."
        )
    elif api_files_scanned > 0 and api_files_with_calls == 0 and (unresolved_calls_total > 0 or custom_factory_calls_total > 0):
        warnings.append(
            f"LOW_FE_EXTRACTION: 0/{api_files_scanned} frontend API modules yielded statically extracted HTTP calls "
            f"({unresolved_calls_total} unresolved request calls, {custom_factory_calls_total} custom API factory calls). "
            "Do NOT treat `orphanFrontendCalls: 0` as proof of zero 404s; reuse `--format json --limit 0` backend endpoints with a project-tailored script."
        )

    return {
        "frontendApiFilesScanned": api_files_scanned,
        "frontendApiFilesWithCalls": api_files_with_calls,
        "frontendApiExtractionRate": rate,
        "extractedFrontendCalls": extracted_calls_total,
        "unresolvedHttpCalls": unresolved_calls_total,
        "customApiFactoryCalls": custom_factory_calls_total,
        "excludedByScope": excluded_by_scope,
        "unparsedApiFileSamples": unparsed_api_files[:15],
        "warnings": warnings,
    }


def _compute_orphan_fe_calls(inv: dict[str, Any], filter_query: str = "", in_scope_fn=None) -> list[dict[str, Any]]:
    fq = (filter_query or "").strip().lower()
    nodes = inv.get("entityNodes") or {}
    norm_be_paths = sorted({
        normalize_url(str(meta.get("path") or nid[4:].split(" ", 1)[-1]), [])
        for nid, meta in nodes.items()
        if nid.startswith("api:") and meta.get("role") != "external_api"
    })
    orphans: list[dict[str, Any]] = []
    seen_orph: set[tuple[str, str, str]] = set()
    for uc in inv.get("unmatchedFeCalls") or ():
        if in_scope_fn is not None and not in_scope_fn(uc["file"]):
            continue
        key = (uc["file"], uc["verb"], uc["raw"])
        if key in seen_orph:
            continue
        seen_orph.add(key)
        if fq and fq not in f"{uc['file']} {uc['raw']} {uc.get('fnName', '')}".lower():
            continue
        close = difflib.get_close_matches(uc["norm"], norm_be_paths, n=2, cutoff=0.55) if len(orphans) < 80 else []
        orphans.append({
            "file": uc["file"],
            "fnName": uc.get("fnName", ""),
            "verb": uc["verb"],
            "rawUrl": uc["raw"],
            "normUrl": uc["norm"],
            "closestBackendPaths": close,
        })
    return orphans


# ----------------------------------------------------------------------------- 1. route-map

def build_route_map(
    inv: dict[str, Any],
    filter_query: str = "",
    include_unused: bool = True,
    max_rows: int = 200,
    only_repos: list[str] | None = None,
    exclude_prefixes: list[str] | None = None,
    respect_monitored_prefixes: bool = True,
    root: Path | None = None,
    prof: dict[str, Any] | None = None,
    sib: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate full-stack Frontend UI -> API Client -> Gateway Rewrite -> Backend Handler -> DB Table & Bypass matrix."""
    nodes = inv.get("entityNodes") or {}
    out_by, in_by = _edge_indexes(inv)
    writers_cache: dict[str, list[str]] = {}
    fq = (filter_query or "").strip().lower()
    in_scope = _make_scope_matcher(
        inv,
        only_repos=only_repos,
        exclude_prefixes=exclude_prefixes,
        respect_monitored_prefixes=respect_monitored_prefixes,
    )
    coverage = _compute_fe_coverage(inv, in_scope, only_repos=only_repos)

    routes: list[dict[str, Any]] = []

    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("api:"):
            continue
        role = str(meta.get("role") or "")
        if role == "external_api" and inv.get("endpoints"):
            continue
        method = str(meta.get("method") or "ANY")
        path = str(meta.get("path") or nid[4:].split(" ", 1)[-1])

        handler_nid = ""
        handler_fn = str(meta.get("handler") or "")
        for e in out_by.get(nid, ()):
            if e["relation"] == "HANDLED_BY":
                handler_nid = e["target"]
                if not handler_fn and e.get("symbols"):
                    handler_fn = e["symbols"][0]
                break
        handler_file_chk = str((nodes.get(handler_nid) or {}).get("file") or meta.get("file") or "")
        if handler_file_chk and not in_scope(handler_file_chk):
            continue

        resp_dtos = [
            {"node": e["target"], "name": _node_short(nodes, e["target"]), "file": _node_file(nodes, e["target"])}
            for e in out_by.get(nid, ())
            if e["relation"] == "RETURNS_DTO"
        ]
        req_dtos = [
            {"node": e["target"], "name": _node_short(nodes, e["target"]), "file": _node_file(nodes, e["target"])}
            for e in out_by.get(nid, ())
            if e["relation"] == "ACCEPTS_DTO"
        ]

        fe_clients: list[dict[str, Any]] = []
        ui_files_all: set[str] = set()
        hook_files_all: set[str] = set()
        query_keys_all: set[str] = set()
        stores_all: set[str] = set()
        fe_perms_all: set[str] = set()
        rewrites_used: set[str] = set()

        for e in in_by.get(nid, ()):
            if e["relation"] != "CALLS_HTTP":
                continue
            src = e["source"]
            src_file = _node_file(nodes, src)
            if not in_scope(src_file):
                continue
            fns = list(e.get("symbols") or ())
            rw = str(e.get("viaRewrite") or "")
            if rw:
                rewrites_used.add(rw)
            raw_c_rm = e.get("confidence", "INFERRED")
            norm_c_rm = "EXACT" if raw_c_rm == "EXTRACTED" else ("HEURISTIC" if raw_c_rm == "HEURISTIC" else "INFERRED")
            fe_clients.append({
                "node": src,
                "file": src_file,
                "fnNames": fns,
                "rawUrl": str(e.get("evidence") or ""),
                "confidence": norm_c_rm,
                "viaRewrite": rw,
            })
            cons = _collect_frontend_consumers(src, fns, nodes, in_by, out_by)
            ui_files_all.update(u for u in cons["uiFiles"] if in_scope(u))
            hook_files_all.update(h for h in cons["hookFiles"] if in_scope(h))
            query_keys_all.update(cons["queryKeys"])
            stores_all.update(cons["stores"])
            fe_perms_all.update(cons["fePerms"])

        if fe_clients:
            status = "MATCHED_REWRITTEN" if rewrites_used else "MATCHED"
        else:
            status = "UNREFERENCED"
            if not include_unused:
                continue

        ctrl_short = _node_short(nodes, handler_nid) if handler_nid else ""
        handler_disp = f"{ctrl_short}#{handler_fn}" if (ctrl_short and handler_fn) else (ctrl_short or str(meta.get("file") or ""))
        handler_file = handler_file_chk
        # Fast pre-filter before backend downstream walk when user supplied a path/controller/UI filter
        pre_hay = " ".join([
            nid, path, handler_disp, handler_file,
            " ".join(d["name"] for d in resp_dtos), " ".join(d["name"] for d in req_dtos),
            " ".join(ui_files_all), " ".join(c["file"] for c in fe_clients),
        ]).lower()
        pre_matched = (not fq) or (fq in pre_hay)

        be_down = (
            _collect_backend_downstream(
                handler_nid, nodes, out_by, in_by, writers_cache=writers_cache, handler_fn=handler_fn, http_method=method,
            )
            if (handler_nid and (pre_matched or "_" in fq))
            else {"services": [], "mapperXmls": [], "writeTables": [], "readTables": [], "bypassWriters": [], "bePerms": [], "events": [], "caches": []}
        )

        row: dict[str, Any] = {
            "apiNode": nid,
            "method": method,
            "path": path,
            "handler": handler_disp,
            "handlerFile": handler_file,
            "status": status,
            "viaRewrites": sorted(rewrites_used),
            "requestDtos": [d["name"] for d in req_dtos],
            "responseDtos": [d["name"] for d in resp_dtos],
            "frontendClients": fe_clients,
            "frontendUiConsumers": sorted(ui_files_all),
            "frontendHooks": sorted(hook_files_all),
            "queryKeys": sorted(query_keys_all),
            "stores": sorted(stores_all),
            "permissions": sorted(set(be_down["bePerms"]) | fe_perms_all),
            "services": be_down["services"],
            "mapperXmls": be_down["mapperXmls"],
            "writeTables": be_down["writeTables"],
            "readTables": be_down["readTables"],
            "bypassWriters": be_down["bypassWriters"],
            "events": be_down["events"],
            "caches": be_down["caches"],
        }
        if fq and not pre_matched:
            if fq not in " ".join(row["writeTables"] + row["readTables"]).lower():
                continue
        routes.append(row)

    # Sort: matched first (rewritten at top), then by path
    order_rank = {"MATCHED_REWRITTEN": 0, "MATCHED": 1, "UNREFERENCED": 2}
    routes.sort(key=lambda r: (order_rank.get(r["status"], 9), r["path"], r["method"]))

    orphans = _compute_orphan_fe_calls(inv, filter_query=filter_query, in_scope_fn=in_scope)
    backend_perms = sorted({
        e["target"][len("perm:"):]
        for e in (inv.get("edges") or ())
        if e["relation"] in _BE_PERM_RELS
        and e["target"].startswith("perm:")
        and in_scope(str((nodes.get(e["source"]) or {}).get("file") or ""))
    })

    unreferenced_non_infra = [
        r for r in routes
        if r["status"] == "UNREFERENCED" and not r["path"].startswith(_UNREFERENCED_IGNORE_PREFIXES)
    ]
    matched_cnt = sum(1 for r in routes if r["status"] in ("MATCHED", "MATCHED_REWRITTEN"))
    rewritten_cnt = sum(1 for r in routes if r["status"] == "MATCHED_REWRITTEN")
    out_routes = routes if max_rows <= 0 else routes[:max_rows]
    truncated_routes = max(0, len(routes) - len(out_routes))

    # Markdown rendering
    md: list[str] = [
        f"## Full-Stack Route Map (`{len(routes)}` endpoints · `{matched_cnt}` matched · `{rewritten_cnt}` via gateway rewrite · `{len(orphans)}` orphan FE calls)",
        "",
    ]
    for cw in coverage["warnings"]:
        md.append(f"> **WARNING**: {cw}")
    if coverage["frontendApiFilesScanned"] > 0:
        pct_s = f"{int(round((coverage['frontendApiExtractionRate'] or 0.0) * 100))}%"
        md.append(
            f"- **Frontend Extraction Coverage**: `{coverage['frontendApiFilesWithCalls']}/{coverage['frontendApiFilesScanned']}` API modules ({pct_s}) · "
            f"`{coverage['extractedFrontendCalls']}` calls extracted"
            + (f" · `{coverage['unresolvedHttpCalls']}` unresolved" if coverage["unresolvedHttpCalls"] else "")
            + (f" · `{coverage['customApiFactoryCalls']}` custom factory calls" if coverage["customApiFactoryCalls"] else "")
            + (f" · `{coverage['excludedByScope']}` out-of-scope files skipped" if coverage["excludedByScope"] else "")
        )
    elif coverage["excludedByScope"] > 0:
        md.append(f"- **Scope Filter**: `{coverage['excludedByScope']}` out-of-scope frontend/TS files excluded.")
    if inv.get("gatewayRewrites"):
        md.append(f"- **Active Gateway/Proxy Rewrites ({len(inv['gatewayRewrites'])})**: " + ", ".join(f"`{r.get('label', r.get('matchPrefix'))}`" for r in inv["gatewayRewrites"][:6]))
    if inv.get("snapshots"):
        md.append(f"- **Loaded External Snapshots**: " + ", ".join(f"`{s}`" for s in inv["snapshots"]))
    if truncated_routes > 0:
        md.append(f"- **Truncated**: Showing `{len(out_routes)}` of `{len(routes)}` endpoints (pass `--limit 0` for the full catalog).")
    md.append("")
    md.append("| Endpoint | Handler & DTOs | Frontend API & UI Consumers | DB Tables & Bypass Writers | Status |")
    md.append("| --- | --- | --- | --- | --- |")
    md_route_cap = 200 if max_rows <= 0 else max_rows
    for r in out_routes[:md_route_cap]:
        dtos = ", ".join(r["responseDtos"][:2] or r["requestDtos"][:2])
        hdl_cell = f"`{r['handler']}`" + (f" (`{dtos}`)" if dtos else "")
        fe_parts = [f"`{c['file']}`" + (f"#{c['fnNames'][0]}" if c.get("fnNames") else "") for c in r["frontendClients"][:2]]
        if r["frontendUiConsumers"]:
            fe_parts.append("UI: " + ", ".join(f"`{u}`" for u in r["frontendUiConsumers"][:2]))
        fe_cell = "; ".join(fe_parts) if fe_parts else "—"
        db_parts = []
        if r["writeTables"]:
            db_parts.append("W: " + ", ".join(f"`{t}`" for t in r["writeTables"][:3]))
        if r["readTables"]:
            db_parts.append("R: " + ", ".join(f"`{t}`" for t in r["readTables"][:2]))
        if r["bypassWriters"]:
            db_parts.append("Bypass: " + ", ".join(f"`{b}`" for b in r["bypassWriters"][:2]))
        db_cell = " · ".join(db_parts) if db_parts else "—"
        st_cell = r["status"] + (f" (`{r['viaRewrites'][0]}`)" if r["viaRewrites"] else "")
        md.append(f"| `{r['method']} {r['path']}` | {hdl_cell} | {fe_cell} | {db_cell} | {st_cell} |")
    if len(out_routes) > md_route_cap:
        md.append("")
        md.append(f"_Markdown preview capped at {md_route_cap} of {len(out_routes)} routes; use `--format json --limit 0` for the complete list._")

    if orphans:
        md.append("")
        md.append(f"### Orphan Frontend HTTP Calls (404 Candidates: {len(orphans)})")
        for o in orphans[:30]:
            hint = f" — closest backend: {', '.join(f'`{c}`' for c in o['closestBackendPaths'])}" if o["closestBackendPaths"] else ""
            fn_s = f"#{o['fnName']}" if o["fnName"] else ""
            md.append(f"- **`{o['verb']} {o['rawUrl']}`** in `{o['file']}{fn_s}`{hint}")

    heuristic_fe_cands: list[dict[str, Any]] = []
    if any(w.startswith("LOW_FE_EXTRACTION") for w in coverage.get("warnings") or ()):
        actx = inv.get("_auditCtx") or {}
        eff_root = root or actx.get("root")
        eff_prof = prof if prof is not None else actx.get("prof")
        eff_sib = sib if sib is not None else actx.get("sib")
        if eff_root is not None and coverage.get("unparsedApiFileSamples"):
            from .lexical import recover_low_fe_candidates
            unmatched_r = [r for r in routes if not r.get("frontendClients")]
            heuristic_fe_cands = recover_low_fe_candidates(
                eff_root,
                eff_prof or {},
                eff_sib or {},
                unmatched_r,
                list(coverage.get("unparsedApiFileSamples") or ()),
                backend_perms=backend_perms,
            )
            if heuristic_fe_cands:
                md.append("")
                md.append(f"### Heuristic Frontend Candidates `[HEURISTIC]` (LOW_FE_EXTRACTION Supplement: {len(heuristic_fe_cands)})")
                md.append("_Lexical leads over unparsed FE API files; `LOW_FE_EXTRACTION` warning remains active until statically verified._")
                for hc in heuristic_fe_cands[:10]:
                    r_lbl = ", ".join(f"`{r}`" for r in hc["candidateRoutes"][:3]) or "—"
                    p_lbl = f" · perms: {', '.join(f'`{p}`' for p in hc['candidatePermissions'][:2])}" if hc["candidatePermissions"] else ""
                    md.append(f"- **[HEURISTIC]** `{hc['frontendFile']}` → {r_lbl}{p_lbl}")

    rm_blind_spots: list[dict[str, Any]] = []
    if any(w.startswith("LOW_FE_EXTRACTION") for w in coverage.get("warnings") or ()):
        rm_blind_spots.append({
            "kind": "LOW_FE_EXTRACTION",
            "unparsedFiles": list(coverage.get("unparsedApiFileSamples") or ())[:6],
            "heuristicCandidateCount": len(heuristic_fe_cands),
            "hint": "Custom frontend HTTP factory/wrapper limited static URL extraction; inspect unparsedFiles or heuristicFrontendCandidates before assuming 0 orphans.",
        })
    raw_rm_eps = [
        f"{r['method']} {r['path']} ({r['handler']})"
        for r in routes
        if (nodes.get(r["apiNode"]) or {}).get("rawResponseWrapper")
    ]
    if raw_rm_eps:
        rm_blind_spots.append({
            "kind": "RAW_RESPONSE_WRAPPER",
            "count": len(raw_rm_eps),
            "samples": raw_rm_eps[:5],
            "hint": "These endpoints return untyped wrappers (Result<?>/AjaxResult/Map) whose payload DTO could not be statically inferred.",
        })

    out_rm: dict[str, Any] = {
        "ok": True,
        "schemaVersion": 1,
        "summary": {
            "totalEndpoints": len(routes),
            "matchedEndpoints": matched_cnt,
            "rewrittenMatches": rewritten_cnt,
            "unreferencedEndpoints": len(unreferenced_non_infra),
            "orphanFrontendCalls": len(orphans),
            "gatewayRewritesActive": len(inv.get("gatewayRewrites") or ()),
            "truncatedRoutes": truncated_routes,
            "excludedFrontendFiles": coverage["excludedByScope"],
            "frontendApiExtractionRate": coverage["frontendApiExtractionRate"],
            "coverageWarnings": len(coverage["warnings"]),
        },
        "coverage": coverage,
        "backendPermissions": backend_perms,
        "gatewayRewrites": inv.get("gatewayRewrites") or [],
        "routes": out_routes,
        "orphanFrontendCalls": orphans,
        "markdown": "\n".join(md),
    }
    if heuristic_fe_cands:
        out_rm["heuristicFrontendCandidates"] = heuristic_fe_cands
    if rm_blind_spots:
        out_rm["blindSpots"] = rm_blind_spots
    return out_rm


# ----------------------------------------------------------------------------- 2. shape-check

def run_shape_check(
    inv: dict[str, Any],
    filter_query: str = "",
    max_mismatches: int = 100,
    only_repos: list[str] | None = None,
    exclude_prefixes: list[str] | None = None,
    include_ui_heuristics: bool = False,
    respect_monitored_prefixes: bool = True,
    root: Path | None = None,
    prof: dict[str, Any] | None = None,
    sib: dict[str, dict[str, Any]] | None = None,
    focus_files: set[str] | None = None,
    since_watermark: bool = False,
    graph_dir: Path | None = None,
) -> dict[str, Any]:
    """Day-1 whole-repo (or `--since-watermark` sibling-lag incremental) static DTO/Schema <-> Frontend contract audit."""
    from .guards import (
        _canonical_member_variants,
        analyze_sibling_symmetry,
        check_coupled_triplets,
        collect_sibling_lag_state,
        detect_endpoint_replacements,
        detect_frontend_enum_dispatch_gaps,
        detect_jackson_format_conflicts,
        detect_narrow_call_guards,
        detect_sequential_write_version_drift,
        detect_teleport_static_zindex,
        detect_unconsumed_authority_fields,
        matches_monitored_prefixes,
    )

    nodes = inv.get("entityNodes") or {}
    out_by, in_by = _edge_indexes(inv)
    fq = (filter_query or "").strip().lower()
    actx = inv.get("_auditCtx") or {}
    eff_root = root or actx.get("root")
    eff_prof = prof if prof is not None else (actx.get("prof") or {})
    eff_sib = sib if sib is not None else (actx.get("sib") or {})
    eff_graph_dir = graph_dir
    if eff_graph_dir is None and eff_root is not None and eff_prof.get("graphDir"):
        eff_graph_dir = Path(eff_root) / str(eff_prof["graphDir"])

    in_scope = _make_scope_matcher(
        inv,
        only_repos=only_repos,
        exclude_prefixes=exclude_prefixes,
        respect_monitored_prefixes=respect_monitored_prefixes,
    )

    lag_state: dict[str, Any] | None = None
    lag_blind_spots: list[dict[str, Any]] = []
    eff_focus_canon: set[str] | None = None
    if since_watermark:
        only_list_lag = _flatten_csv_args(only_repos)
        scoped_sib_lag = (
            {al: s for al, s in eff_sib.items() if al in set(only_list_lag)}
            if only_list_lag
            else eff_sib
        )
        lag_state = collect_sibling_lag_state(
            eff_root or Path("."),
            eff_prof,
            eff_graph_dir,
            scoped_sib_lag,
            respect_monitored_prefixes=respect_monitored_prefixes,
            include_unset_blindspot=True,
        )
        # Apply `--exclude` / `in_scope` cleanly across collected lag files
        filtered_lag_files = {lf for lf in (lag_state.get("lagFiles") or ()) if in_scope(lf)}
        for al_k, sinfo_k in (lag_state.get("siblings") or {}).items():
            sinfo_k["changedFiles"] = [f for f in (sinfo_k.get("changedFiles") or ()) if in_scope(f)]
            sinfo_k["deletedFiles"] = [f for f in (sinfo_k.get("deletedFiles") or ()) if in_scope(f)]
        lag_state["lagFiles"] = filtered_lag_files
        lag_state["totalLagFiles"] = sum(
            len(si.get("changedFiles") or ()) + len(si.get("deletedFiles") or ())
            for si in (lag_state.get("siblings") or {}).values()
        )
        lag_blind_spots.extend(lag_state.get("blindSpots") or ())
        raw_focus = set(focus_files or ()) | filtered_lag_files
        eff_focus_canon = set()
        for rf in raw_focus:
            eff_focus_canon.update(_canonical_member_variants(rf, eff_prof, eff_sib))
    elif focus_files is not None:
        eff_focus_canon = set()
        for rf in focus_files:
            eff_focus_canon.update(_canonical_member_variants(rf, eff_prof, eff_sib))

    coverage = _compute_fe_coverage(inv, in_scope, only_repos=only_repos)

    # Pre-index all backend response fields per api:* node and per UI consumer node
    api_resp_fields: dict[str, set[str]] = {}
    api_req_fields: dict[str, set[str]] = {}
    api_resp_dto_names: dict[str, list[str]] = {}
    api_resp_dto_nids: dict[str, list[str]] = {}
    api_to_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] = {}
    all_api_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] = {}
    ui_union_backend_fields: dict[str, set[str]] = collections.defaultdict(set)
    dto_lookup = _build_dto_name_lookup(nodes)

    for nid, meta in sorted(nodes.items()):
        if not nid.startswith("api:") or meta.get("role") == "external_api":
            continue
        ep_file = str(meta.get("file") or "")
        if ep_file and not in_scope(ep_file):
            continue
        rfields: set[str] = set()
        req_fields_ep: set[str] = set()
        rnames: list[str] = []
        rnids: list[str] = []
        for e in out_by.get(nid, ()):
            if e["relation"] == "RETURNS_DTO":
                rfields.update(_collect_dto_fields_for_node(nodes, e["target"], out_by))
                if e["target"] not in rnids:
                    rnids.append(e["target"])
                e_syms = [str(s) for s in (e.get("symbols") or ()) if str(s).strip()]
                if e_syms:
                    for es in e_syms:
                        if es not in rnames:
                            rnames.append(es)
                else:
                    fallback_nm = _node_short(nodes, e["target"]).rsplit(".", 1)[-1]
                    if fallback_nm and fallback_nm not in rnames:
                        rnames.append(fallback_nm)
            elif e["relation"] == "ACCEPTS_DTO":
                req_fields_ep.update(_collect_dto_fields_for_node(nodes, e["target"], out_by))
        for sf in (meta.get("schemaResponseFields") or ()):
            rfields.add(sf)
            rfields.add(snake_to_camel(sf))
            rfields.add(camel_to_snake(sf))
        for qf in (meta.get("schemaRequestFields") or ()):
            req_fields_ep.add(qf)
            req_fields_ep.add(snake_to_camel(qf))
            req_fields_ep.add(camel_to_snake(qf))
        cons_list: list[tuple[str, list[str], dict[str, Any]]] = []
        for e in in_by.get(nid, ()):
            if e["relation"] != "CALLS_HTTP":
                continue
            src_f = _node_file(nodes, e["source"])
            if not in_scope(src_f):
                continue
            fns = list(e.get("symbols") or ())
            cons = _collect_frontend_consumers(e["source"], fns, nodes, in_by, out_by)
            scoped_ui_nodes = [u for u in cons["uiNodes"] if in_scope(_node_file(nodes, u))]
            scoped_ui_files = [u for u in cons["uiFiles"] if in_scope(u)]
            scoped_hook_nodes = [h for h in (cons.get("hookNodes") or ()) if in_scope(_node_file(nodes, h))]
            scoped_hook_files = [h for h in (cons.get("hookFiles") or ()) if in_scope(h)]
            cons_scoped = {
                **cons,
                "uiNodes": scoped_ui_nodes,
                "uiFiles": scoped_ui_files,
                "hookNodes": scoped_hook_nodes,
                "hookFiles": scoped_hook_files,
                "edgeDtoTypes": list(e.get("dtoTypes") or ()),
                "edgeResponseDtoTypes": list(e.get("responseDtoTypes") or ()),
            }
            cons_list.append((e["source"], fns, cons_scoped))
            for ui_n in scoped_ui_nodes:
                ui_union_backend_fields[ui_n].update(rfields)
                ui_union_backend_fields[ui_n].update(req_fields_ep)
        if cons_list:
            all_api_consumers[nid] = cons_list
        if len(rfields) < 2:
            continue
        api_resp_fields[nid] = rfields
        api_req_fields[nid] = req_fields_ep
        api_resp_dto_names[nid] = rnames
        api_resp_dto_nids[nid] = rnids
        api_to_consumers[nid] = cons_list

    mismatches: list[dict[str, Any]] = []
    seen_mm: set[tuple[str, str, str, str]] = set()
    verified_endpoints: set[str] = set()

    for api_nid, be_fields in sorted(api_resp_fields.items()):
        api_meta = nodes.get(api_nid) or {}
        api_label = f"{api_meta.get('method', 'ANY')} {api_meta.get('path', api_nid[4:])}"
        if fq and fq not in f"{api_label} {' '.join(api_resp_dto_names.get(api_nid, ()))}".lower():
            # Also allow filtering by frontend consumer filename
            cons_files = " ".join(
                f"{_node_file(nodes, c_nid)} {' '.join(cons['uiFiles'])}"
                for c_nid, _, cons in api_to_consumers.get(api_nid, ())
            ).lower()
            if fq not in cons_files:
                continue

        be_fields_lower = {f.lower() for f in be_fields}
        cons_list = api_to_consumers.get(api_nid, ())
        if not cons_list:
            continue
        if eff_focus_canon is None:
            verified_endpoints.add(api_nid)
        be_nested = _collect_nested_be_children(nodes, api_resp_dto_nids.get(api_nid, []), dto_lookup, max_depth=6)

        for client_nid, fns, cons in cons_list:
            client_meta = nodes.get(client_nid) or {}
            client_file = _node_file(nodes, client_nid)
            pair_endpoint_focused = True
            if eff_focus_canon is not None:
                ep_file_chk = str(api_meta.get("file") or "")
                dto_files_chk = {
                    str((nodes.get(dn) or {}).get("file") or "")
                    for dn in api_resp_dto_nids.get(api_nid, ())
                }
                imp_ts_files_chk = {
                    str((nodes.get(oe["target"]) or {}).get("file") or "")
                    for oe in out_by.get(client_nid, ())
                    if oe.get("relation") in ("FE_IMPORTS", "DEPENDS_ON")
                }
                ep_level_files = ({ep_file_chk, client_file} | dto_files_chk | imp_ts_files_chk) - {""}
                pair_endpoint_focused = bool(ep_level_files & eff_focus_canon)
                touched_files_pair = (
                    ep_level_files
                    | set(cons.get("uiFiles") or ())
                    | set(cons.get("hookFiles") or ())
                ) - {""}
                if not (touched_files_pair & eff_focus_canon):
                    continue
                verified_endpoints.add(api_nid)

            # Check A: Endpoint-bound TS response interface check (top-level + recursive nested DTO paths up to 6 levels)
            ts_by_owner: dict[str, set[str]] = collections.defaultdict(set)
            ts_prop_objs_by_owner: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
            for fobj in (client_meta.get("fields") or ()):
                if isinstance(fobj, dict) and fobj.get("name"):
                    own = str(fobj.get("owner") or "TsResponse")
                    ts_by_owner[own].add(str(fobj["name"]))
                    ts_prop_objs_by_owner[own].append(fobj)
            # Group imported TS interface definitions cleanly per file via BFS up to 4 hops (never mutating local definitions)
            ts_imported_owners: dict[str, list[dict[str, Any]]] = {k: list(v) for k, v in ts_prop_objs_by_owner.items()}
            ts_imported_field_sets: dict[str, set[str]] = {k: set(v) for k, v in ts_by_owner.items()}
            imp_frontier: list[tuple[str, int]] = [(client_nid, 0)]
            imp_visited: set[str] = {client_nid}
            while imp_frontier:
                cur_imp_nid, imp_d = imp_frontier.pop(0)
                if imp_d >= 7:
                    continue
                for oe_ts in out_by.get(cur_imp_nid, ()):
                    if oe_ts["relation"] not in ("FE_IMPORTS", "DEPENDS_ON"):
                        continue
                    tgt_imp = oe_ts["target"]
                    if tgt_imp in imp_visited:
                        continue
                    imp_visited.add(tgt_imp)
                    imp_frontier.append((tgt_imp, imp_d + 1))
                    imp_syms = set(oe_ts.get("symbols") or ())
                    tmeta_imp = nodes.get(tgt_imp) or {}
                    per_file_owners: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
                    for fobj_i in (tmeta_imp.get("fields") or ()):
                        if isinstance(fobj_i, dict) and fobj_i.get("name") and fobj_i.get("owner"):
                            per_file_owners[str(fobj_i["owner"])].append(fobj_i)
                    # Add explicitly imported symbols first, then remaining child interfaces not already defined locally
                    for own_i, objs_i in sorted(per_file_owners.items(), key=lambda kv: (0 if kv[0] in imp_syms else 1, kv[0])):
                        if own_i not in ts_imported_owners:
                            ts_imported_owners[own_i] = objs_i
                            ts_imported_field_sets[own_i] = {str(x["name"]) for x in objs_i if x.get("name")}
            non_req_owners = {
                own: flds for own, flds in ts_by_owner.items()
                if not _TS_REQUEST_TYPE_RE.search(own)
            }
            edge_resp_names = [
                d for d in (cons.get("edgeResponseDtoTypes") or ())
                if d in ts_imported_field_sets and not _TS_REQUEST_TYPE_RE.search(d)
            ]
            be_stems = {_norm_dto_stem(bn.rsplit(".", 1)[-1]) for bn in api_resp_dto_names.get(api_nid, ()) if _norm_dto_stem(bn.rsplit(".", 1)[-1])}
            req_ep_lower = {f.lower() for f in (api_req_fields.get(api_nid) or ())}

            selected_owners: dict[str, set[str]] = {}
            if edge_resp_names:
                # Tier 1: Explicit response generic/return type from `request<RespVO>(...)` or `: Promise<RespVO>` (local or imported)
                for dnm in edge_resp_names:
                    selected_owners[dnm] = ts_imported_field_sets[dnm]
            elif non_req_owners:
                # Tier 2: Name-stem match against backend response DTO symbol names (works for disambiguated Java, Python, Go, TS)
                for own, flds in non_req_owners.items():
                    ostem = _norm_dto_stem(own)
                    if ostem and any(
                        ostem == bst or difflib.SequenceMatcher(None, ostem, bst).ratio() >= 0.78
                        for bst in be_stems
                    ):
                        selected_owners[own] = flds
                # Tier 3: Small-file fallback (<= 2 response interfaces in file) requiring strong majority field overlap
                if not selected_owners and len(non_req_owners) <= 2:
                    best_own = ""
                    best_score = (0, 0.0)
                    for own, flds in non_req_owners.items():
                        non_ign_c = {f for f in flds if f not in _SHAPE_IGNORE_FIELDS}
                        if not non_ign_c:
                            continue
                        ov_c = {f for f in non_ign_c if f in be_fields or f.lower() in be_fields_lower}
                        ratio_c = len(ov_c) / len(non_ign_c)
                        if len(ov_c) >= 2 and ratio_c >= 0.5 and (len(ov_c), ratio_c) > best_score:
                            best_score = (len(ov_c), ratio_c)
                            best_own = own
                    if best_own:
                        selected_owners[best_own] = non_req_owners[best_own]

            for owner_nm, ts_flds in selected_owners.items():
                non_ign = {f for f in ts_flds if f not in _SHAPE_IGNORE_FIELDS}
                overlap = {f for f in non_ign if f in be_fields or f.lower() in be_fields_lower}
                ov_ratio = (len(overlap) / len(non_ign)) if non_ign else 0.0
                is_explicit_tier1 = owner_nm in edge_resp_names
                small_tier1_ok = (
                    is_explicit_tier1
                    and 1 <= len(non_ign) <= 3
                    and (len(overlap) >= 1 or _norm_dto_stem(owner_nm) in be_stems)
                )
                if (len(overlap) >= 2 and ov_ratio >= 0.35) or small_tier1_ok:
                    missing = sorted(
                        f for f in non_ign
                        if f not in be_fields
                        and f.lower() not in be_fields_lower
                        and f.lower() not in req_ep_lower
                    )
                    for mf in missing:
                        k = ("TS_INTERFACE_FIELD_MISMATCH", api_nid, client_file, mf)
                        if k not in seen_mm:
                            seen_mm.add(k)
                            close = difflib.get_close_matches(mf, sorted(be_fields), n=2, cutoff=0.6)
                            mismatches.append({
                                "severity": "HIGH",
                                "code": "TS_INTERFACE_FIELD_MISMATCH",
                                "endpoint": api_label,
                                "backendDtos": api_resp_dto_names.get(api_nid, []),
                                "frontendFile": client_file,
                                "consumerSymbol": owner_nm,
                                "missingField": mf,
                                "closestBackendFields": close,
                                "reason": f"TS type `{owner_nm}` in `{client_file}` declares `{mf}` (overlapping {len(overlap)} fields with {', '.join(api_resp_dto_names.get(api_nid, [])[:2])}), but backend response DTO has no matching field.",
                            })

                # Check A2: Recursive nested child DTO field-path verification (up to 6 levels, e.g., `shipping.originNode.manager.mobile`)
                if be_nested:
                    def _walk_ts_nested(cur_own: str, raw_prefix: str, disp_prefix: str, depth: int, seen_owns: set[str]) -> None:
                        if depth > 6 or cur_own in seen_owns:
                            return
                        seen2 = seen_owns | {cur_own}
                        for pobj in ts_imported_owners.get(cur_own, ()):
                            pname = str(pobj.get("name") or "")
                            if not pname:
                                continue
                            raw_p = f"{raw_prefix}.{pname}" if raw_prefix else pname
                            seg_disp = f"{pname}[]" if pobj.get("isArray") else pname
                            disp_p = f"{disp_prefix}.{seg_disp}" if disp_prefix else seg_disp
                            be_child = (
                                be_nested.get(_canon_nested_path(raw_p))
                                or be_nested.get(raw_p)
                                or be_nested.get(raw_p.lower())
                            )
                            if not be_child:
                                continue
                            be_child_name, be_child_fields = be_child
                            be_child_lower = {x.lower() for x in be_child_fields}
                            for ts_child_type in (pobj.get("refTypes") or ()):
                                if ts_child_type.endswith(("VM", "ViewModel", "RowModel")):
                                    continue
                                child_props = ts_imported_owners.get(ts_child_type)
                                if not child_props:
                                    continue
                                child_prop_by_name = {
                                    str(cp["name"]): cp for cp in child_props if cp.get("name")
                                }
                                child_non_ign = {
                                    nm for nm in child_prop_by_name
                                    if nm not in _SHAPE_IGNORE_FIELDS
                                }
                                child_ov = {f for f in child_non_ign if f in be_child_fields or f.lower() in be_child_lower}
                                min_child_ov = 1 if len(child_non_ign) <= 2 else 2
                                child_stem_match = bool(
                                    _norm_dto_stem(ts_child_type)
                                    and _norm_dto_stem(ts_child_type) == _norm_dto_stem(be_child_name)
                                    and len(child_non_ign) >= 1
                                )
                                if len(child_ov) >= min_child_ov or child_stem_match:
                                    child_missing = sorted(
                                        f for f in child_non_ign
                                        if f not in be_child_fields
                                        and f.lower() not in be_child_lower
                                        and f.lower() not in req_ep_lower
                                    )
                                    for cmf in child_missing:
                                        close_c = difflib.get_close_matches(cmf, sorted(be_child_fields), n=2, cutoff=0.58)
                                        # Skip purely optional (`?`) superset fields on shared multi-variant nested types when >=4 fields match and no close rename exists
                                        cp_meta = child_prop_by_name.get(cmf) or {}
                                        if not cp_meta.get("required") and len(child_ov) >= 4 and not close_c:
                                            continue
                                        full_path = f"{disp_p}.{cmf}"
                                        k_n = ("TS_NESTED_FIELD_MISMATCH", api_nid, client_file, full_path)
                                        if k_n not in seen_mm:
                                            seen_mm.add(k_n)
                                            mismatches.append({
                                                "severity": "HIGH",
                                                "code": "TS_NESTED_FIELD_MISMATCH",
                                                "endpoint": api_label,
                                                "backendDtos": [be_child_name],
                                                "frontendFile": client_file,
                                                "consumerSymbol": f"{owner_nm}->{ts_child_type}",
                                                "missingField": full_path,
                                                "closestBackendFields": close_c,
                                                "reason": (
                                                    f"Nested TS type `{ts_child_type}` at `{full_path}` in `{client_file}` declares `{cmf}` "
                                                    f"(matching `{be_child_name}` on {len(child_ov)} sibling field(s)), but backend `{be_child_name}` has no matching field."
                                                ),
                                            })
                                _walk_ts_nested(ts_child_type, raw_p, disp_p, depth + 1, seen2)

                    _walk_ts_nested(owner_nm, "", "", 1, set())

            # Check B (opt-in): Receiver-grouped UI template & composable destructuring field reads
            if include_ui_heuristics:
                ui_and_hook_nids = list(dict.fromkeys(list(cons["uiNodes"]) + list(cons.get("hookNodes") or ())))
                if not selected_owners and client_nid not in ui_and_hook_nids:
                    # Untyped (`any`) API client that destructures response in-place
                    if any(k.startswith("__destr:") for k in ((client_meta.get("uiFieldGroups") or {}).keys())):
                        ui_and_hook_nids.append(client_nid)
                for ui_nid in ui_and_hook_nids:
                    ui_meta = nodes.get(ui_nid) or {}
                    ui_file = _node_file(nodes, ui_nid)
                    if eff_focus_canon is not None and not pair_endpoint_focused and ui_file not in eff_focus_canon:
                        continue
                    groups = ui_meta.get("uiFieldGroups") or {}
                    allowed_union = ui_union_backend_fields.get(ui_nid) or be_fields
                    allowed_lower = {f.lower() for f in allowed_union}
                    for recv, flds in groups.items():
                        is_destr = recv.startswith("__destr:")
                        destr_src = recv[len("__destr:"):-2] if is_destr and recv.endswith("__") else ""
                        # Skip single-character nested loop variables (e.g. `v-for="d in row.children"` -> `d.content`, `d.sub.content`)
                        if not is_destr and recv != "__table_props__" and any(len(seg) <= 1 for seg in recv.split(".")):
                            continue
                        non_ign = [f for f in flds if f not in _SHAPE_IGNORE_FIELDS and len(f) >= 3]
                        overlap = [f for f in non_ign if f in be_fields or f.lower() in be_fields_lower]
                        overlap_all = [f for f in flds if f in be_fields or f.lower() in be_fields_lower]
                        _resp_like_destr = {"data", "res", "result", "resp", "response", "detail", "row", "item", "record"}
                        is_direct_api_destr = bool(is_destr and destr_src and destr_src in fns)
                        is_resp_like_destr = bool(is_destr and (is_direct_api_destr or destr_src.lower() in _resp_like_destr))
                        if is_direct_api_destr:
                            min_overlap = 0
                        elif is_destr:
                            min_overlap = 1
                        else:
                            min_overlap = 2 if recv != "__table_props__" else 3

                        def _word_tokens(ident: str) -> set[str]:
                            return {w for w in camel_to_snake(ident).split("_") if len(w) >= 3}

                        token_matched_mfs: set[str] = set()
                        if is_resp_like_destr and not selected_owners and ui_nid in (cons.get("hookNodes") or ()):
                            be_tok_sets = {bf: _word_tokens(bf) for bf in be_fields if len(bf) >= 3}
                            for mf_c in non_ign:
                                if mf_c in allowed_union or mf_c.lower() in allowed_lower:
                                    continue
                                if difflib.get_close_matches(mf_c, sorted(be_fields), n=1, cutoff=0.6):
                                    token_matched_mfs.add(mf_c)
                                    continue
                                mf_toks = _word_tokens(mf_c)
                                if mf_toks and any(mf_toks & bt for bt in be_tok_sets.values()):
                                    token_matched_mfs.add(mf_c)

                        passed_overlap = (
                            len(overlap) >= min_overlap
                            or (is_resp_like_destr and len(overlap_all) >= 1)
                        )
                        if not passed_overlap and not token_matched_mfs:
                            continue
                        emit_candidates = non_ign if passed_overlap else sorted(token_matched_mfs)
                        disp_recv = f"destructured({destr_src})" if is_destr else recv
                        for mf in emit_candidates:
                            if mf not in allowed_union and mf.lower() not in allowed_lower:
                                k = ("UI_TEMPLATE_FIELD_MISMATCH", api_nid, ui_file, mf)
                                if k not in seen_mm:
                                    seen_mm.add(k)
                                    close = difflib.get_close_matches(mf, sorted(be_fields), n=2, cutoff=0.55)
                                    if not close and is_destr:
                                        mf_t = _word_tokens(mf)
                                        close = [bf for bf in sorted(be_fields) if mf_t and (mf_t & _word_tokens(bf))][:2]
                                    mismatches.append({
                                        "severity": "MEDIUM",
                                        "code": "UI_TEMPLATE_FIELD_MISMATCH",
                                        "endpoint": api_label,
                                        "backendDtos": api_resp_dto_names.get(api_nid, []),
                                        "frontendFile": ui_file,
                                        "consumerSymbol": disp_recv,
                                        "missingField": mf,
                                        "closestBackendFields": close,
                                        "reason": f"UI receiver `{disp_recv}` in `{ui_file}` binds fields from {', '.join(api_resp_dto_names.get(api_nid, [])[:2])}, but `{mf}` is absent from the backend response DTO.",
                                    })

    # Check C: Orphan frontend HTTP calls (404 candidates)
    orphan_calls = _compute_orphan_fe_calls(inv, filter_query=filter_query, in_scope_fn=in_scope)
    if eff_focus_canon is not None:
        orphan_calls = [o for o in orphan_calls if str(o.get("file") or "") in eff_focus_canon]

    # Check D: Frontend inline permission codes absent on backend (with honest coverage caveat for standalone config tables)
    be_perm_codes = {
        e["target"][len("perm:"):]
        for e in (inv.get("edges") or ())
        if e["relation"] in _BE_PERM_RELS
        and e["target"].startswith("perm:")
        and in_scope(str((nodes.get(e["source"]) or {}).get("file") or ""))
    }
    perm_mismatches: list[dict[str, Any]] = []
    fe_perm_checks_in_scope = 0
    unique_fe_perm_codes: set[str] = set()
    seen_pm: set[tuple[str, str]] = set()
    for e in (inv.get("edges") or ()):
        if e["relation"] in _FE_PERM_RELS and e["target"].startswith("perm:"):
            ffile = str((nodes.get(e["source"]) or {}).get("file") or "")
            if not in_scope(ffile):
                continue
            fe_perm_checks_in_scope += 1
            code = e["target"][len("perm:"):]
            unique_fe_perm_codes.add(code)
            if eff_focus_canon is not None and ffile not in eff_focus_canon:
                continue
            if len(be_perm_codes) >= 3:
                if code not in be_perm_codes:
                    if fq and fq not in f"{code} {ffile}".lower():
                        continue
                    if (code, ffile) not in seen_pm:
                        seen_pm.add((code, ffile))
                        close = difflib.get_close_matches(code, sorted(be_perm_codes), n=2, cutoff=0.65)
                        perm_mismatches.append({
                            "severity": "MEDIUM",
                            "code": "PERMISSION_CODE_MISMATCH",
                            "permissionCode": code,
                            "frontendFile": ffile,
                            "closestBackendPermissions": close,
                        })

    perm_warnings: list[str] = []
    if (len(be_perm_codes) >= 5 and len(unique_fe_perm_codes) == 0) or (
        len(be_perm_codes) >= 20 and (len(unique_fe_perm_codes) / len(be_perm_codes)) < 0.1
    ):
        perm_warnings.append(
            f"LOW_FE_PERMISSION_COVERAGE: Backend declares {len(be_perm_codes)} guarded permission codes in scope, "
            f"but only {len(unique_fe_perm_codes)} unique inline frontend permission check(s) were extracted. "
            "Frontend may store permissions in standalone config tables (e.g. src/config/*.ts) or SQL menu seeds; "
            "cross-check against `backendPermissions` in `--format json`."
        )
    all_warnings = list(coverage["warnings"]) + perm_warnings
    coverage_out = {**coverage, "warnings": all_warnings}
    permission_audit = {
        "mode": "inline_checks_only",
        "backendGuardCount": len(be_perm_codes),
        "frontendInlineCheckCount": fe_perm_checks_in_scope,
        "frontendUniquePermissionCount": len(unique_fe_perm_codes),
        "warnings": perm_warnings,
    }

    static_guard_findings: list[dict[str, Any]] = []
    if eff_focus_canon is None or eff_focus_canon:
        static_guard_findings.extend(
            detect_unconsumed_authority_fields(
                nodes, out_by, api_resp_fields, api_to_consumers, prof=eff_prof, filter_query=filter_query, focus_files=eff_focus_canon
            )
        )
        sym_audit = analyze_sibling_symmetry(
            nodes, inv.get("edges") or [], prof=eff_prof, changed_files=eff_focus_canon, mode="audit"
        )
        for oa in sym_audit["overrideAsymmetries"]:
            if fq and fq not in f"{oa['baseClass']} {oa['hookMethod']} {oa['baseFile']}".lower():
                continue
            if oa.get("baseFile") and not in_scope(oa["baseFile"]):
                continue
            out_lbls = []
            for o in oa["outliers"][:4]:
                leg = f" [overrides legacy: {', '.join(o['relatedLegacyHooks'])}]" if o.get("relatedLegacyHooks") else ""
                out_lbls.append(f"`{o['className']}`={o['effectiveValue']}{leg}")
            static_guard_findings.append({
                **oa,
                "reason": (
                    f"`{oa['baseClass']}#{oa['hookMethod']}`: {oa['majorityCount']}/{oa['totalSubclasses']} concrete subclasses "
                    f"override to `{oa['majorityValue']}`, while outlier(s) remain divergent: {', '.join(out_lbls)}."
                ),
            })
        for pa in sym_audit["patternAsymmetries"]:
            if fq and fq not in f"{pa['interface']} {pa['patternCall']} {pa['interfaceFile']}".lower():
                continue
            if pa.get("interfaceFile") and not in_scope(pa["interfaceFile"]):
                continue
            out_lbls = [f"`{o['className']}`" for o in pa["outliers"][:4]]
            static_guard_findings.append({
                **pa,
                "reason": (
                    f"Interface `{pa['interface']}`: {pa['coveredCount']}/{pa['totalImpls']} sibling implementations "
                    f"invoke `{pa['patternCall']}`, while outlier(s) lack this call: {', '.join(out_lbls)}."
                ),
            })
        for eg in sym_audit["enumDispatchGaps"]:
            if fq and fq not in f"{eg['file']} {eg['enum']}".lower():
                continue
            if eg.get("file") and not in_scope(eg["file"]):
                continue
            static_guard_findings.append({
                **eg,
                "reason": (
                    f"`{eg['file']}:{eg['line']}` dispatches {eg['coveredCount']}/{eg['totalCount']} constants of "
                    f"`{eg['enum']}`; missing: {', '.join(f'`{c}`' for c in eg['missingConstants'])}."
                ),
            })
        static_guard_findings.extend(
            detect_frontend_enum_dispatch_gaps(
                nodes, in_scope_fn=in_scope, filter_query=filter_query, focus_files=eff_focus_canon
            )
        )
        static_guard_findings.extend(
            detect_sequential_write_version_drift(
                nodes, out_by, in_by, prof=eff_prof, in_scope_fn=in_scope, filter_query=filter_query, focus_files=eff_focus_canon
            )
        )
        static_guard_findings.extend(
            detect_narrow_call_guards(nodes, in_scope_fn=in_scope, filter_query=filter_query, focus_files=eff_focus_canon)
        )
        static_guard_findings.extend(
            detect_teleport_static_zindex(nodes, in_scope_fn=in_scope, filter_query=filter_query, focus_files=eff_focus_canon)
        )
        static_guard_findings.extend(
            detect_endpoint_replacements(nodes, all_api_consumers, prof=eff_prof, filter_query=filter_query, focus_files=eff_focus_canon)
        )
        static_guard_findings.extend(
            detect_jackson_format_conflicts(
                nodes, inv.get("edges") or [], in_scope_fn=in_scope, filter_query=filter_query, focus_files=eff_focus_canon, mode="audit"
            )
        )
        from .adaptive import detect_wl_topological_deviations
        covered_audit_enum_files: set[tuple[str, str]] = {
            (str(g.get("file") or g.get("frontendFile") or ""), str(g.get("enum") or "").rsplit(".", 1)[-1])
            for g in static_guard_findings
            if g.get("code") in ("ENUM_FRONTEND_DISPATCH_GAP", "ENUM_DISPATCH_COVERAGE_GAP") and g.get("enum")
        }
        wl_cg = {"nodes": nodes, "edges": inv.get("edges") or []}
        for wf in detect_wl_topological_deviations(wl_cg, eff_prof, focus_files=eff_focus_canon):
            wfile = str(wf.get("file") or "")
            if wfile and not in_scope(wfile):
                continue
            mf_audit = str(wf.get("missingFeature") or "")
            if mf_audit.startswith("ENUM_CONST:"):
                enum_nm_a = mf_audit[len("ENUM_CONST:"):].split(".", 1)[0]
                if (wfile, enum_nm_a) in covered_audit_enum_files:
                    continue
            if fq and fq not in f"{wfile} {wf.get('subject', '')} {mf_audit} {wf.get('cohortKey', '')}".lower():
                continue
            static_guard_findings.append({
                **wf,
                "severity": "MEDIUM",
                "reason": wf.get("reason") or wf.get("message", ""),
            })
        # Reverse coupledTriplets audit over lagging sibling git commit ranges (`lastSyncedSha..HEAD`)
        if since_watermark and lag_state and eff_prof.get("coupledTriplets"):
            from .check_diff import _is_log_only_delta, _strip_line_comments_by_ext, collect_diff_deltas
            lag_deltas: dict[str, dict[str, Any]] = {}
            for al_l, sinfo_l in sorted((lag_state.get("siblings") or {}).items()):
                saved_l = str(sinfo_l.get("savedSha") or "")
                if not saved_l or not (sinfo_l.get("changedFiles") or sinfo_l.get("deletedFiles")):
                    continue
                scfg_l = eff_sib.get(al_l) or {}
                if not scfg_l.get("available") or not scfg_l.get("abs"):
                    continue
                s_del = collect_diff_deltas(Path(scfg_l["abs"]), base_ref=f"{saved_l}..HEAD")
                sb_l = str(scfg_l.get("srcBase") or "").strip("/")
                pfx_l = (sb_l + "/") if sb_l else ""
                mp_l = list(scfg_l.get("monitoredPrefixes") or ()) if respect_monitored_prefixes else []
                for s_rel_l, s_ent_l in s_del.items():
                    if mp_l and not matches_monitored_prefixes(s_rel_l, sb_l, mp_l):
                        continue
                    norm_s_l = s_rel_l[len(pfx_l):] if (pfx_l and s_rel_l.startswith(pfx_l)) else s_rel_l
                    qkey_l = f"{al_l}:{norm_s_l}"
                    if not in_scope(qkey_l):
                        continue
                    copied_l = dict(s_ent_l)
                    copied_l["file"] = qkey_l
                    copied_l["rawSiblingRel"] = f"{al_l}:{s_rel_l}"
                    lag_deltas[qkey_l] = copied_l
            if lag_deltas:
                for tf_l in check_coupled_triplets(
                    lag_deltas,
                    eff_prof,
                    sib_map=eff_sib,
                    strip_comment_fn=_strip_line_comments_by_ext,
                    is_log_only_fn=_is_log_only_delta,
                ):
                    if fq and fq not in f"{tf_l['editedFile']} {tf_l['missingFile']} {tf_l['tripletId']}".lower():
                        continue
                    static_guard_findings.append({
                        "severity": "MEDIUM",
                        "code": "READONLY_SIBLING_LAG_TRIPLET_DRIFT",
                        "tripletId": tf_l["tripletId"],
                        "editedFile": tf_l["editedFile"],
                        "missingFile": tf_l["missingFile"],
                        "editedRole": tf_l["editedRole"],
                        "missingRole": tf_l["missingRole"],
                        "reason": (
                            f"Sibling watermark lag in coupled triplet `{tf_l['tripletId']}`: lagging `{tf_l['editedRole']}` "
                            f"(`{tf_l['editedFile']}`) changed filter/status/permission logic while `{tf_l['missingRole']}` "
                            f"(`{tf_l['missingFile']}`) should be cross-checked."
                        ),
                    })

    mismatches.sort(key=lambda m: (0 if m["severity"] == "HIGH" else 1, m["endpoint"], m["missingField"]))
    total_before_limit = len(mismatches)
    high_cnt = sum(1 for m in mismatches if m["severity"] == "HIGH") + len(orphan_calls)
    med_cnt = sum(1 for m in mismatches if m["severity"] != "HIGH") + len(perm_mismatches) + len(static_guard_findings)
    if max_mismatches > 0:
        mismatches = mismatches[:max_mismatches]
    truncated = len(mismatches) < total_before_limit

    sg_hdr = f" · `{len(static_guard_findings)}` static guard warnings" if static_guard_findings else ""
    md: list[str] = [
        f"## Full-Stack Shape & Contract Audit (`{len(verified_endpoints)}` DTO-bound endpoints verified · `{len(mismatches)}` field mismatches · `{len(orphan_calls)}` orphan FE calls · `{len(perm_mismatches)}` perm mismatches{sg_hdr})",
        "",
    ]
    for w in all_warnings:
        md.append(f"> **WARNING**: {w}")
    if since_watermark and lag_state is not None:
        if lag_state["totalLagFiles"] > 0:
            sib_chips = ", ".join(
                f"`{al}` (+{info['commitLag']} commits / {len(info.get('changedFiles') or ()) + len(info.get('deletedFiles') or ())} files)"
                for al, info in sorted((lag_state.get("siblings") or {}).items())
                if info.get("changedFiles") or info.get("deletedFiles")
            )
            md.append(f"- **Incremental Sibling Watermark Lag Mode (`--since-watermark`)**: Scoped to {sib_chips}.")
        else:
            md.append("- **Incremental Sibling Watermark Lag Mode (`--since-watermark`)**: `0` lagging sibling files since watermark.")
    if not include_ui_heuristics:
        md.append("- **Mode**: High-signal TypeScript interface/DTO checks only (pass `--include-ui-heuristics` to opt into Vue/React template receiver heuristics).")
    if coverage["excludedByScope"] > 0:
        md.append(f"- **Scope Filter**: `{coverage['excludedByScope']}` out-of-scope frontend/TS files excluded.")
    if truncated:
        md.append(f"- **Truncated**: Showing `{len(mismatches)}` of `{total_before_limit}` mismatches (pass `--limit 0` or narrow with `--only-repo` / `--exclude` / `--filter`).")
    if mismatches:
        md.append("### Response / DTO Field Mismatches")
        for m in mismatches[:40]:
            hint = f" (closest backend: {', '.join(f'`{c}`' for c in m['closestBackendFields'])})" if m["closestBackendFields"] else ""
            md.append(f"- **[{m['severity']}] `{m['code']}`** `{m['endpoint']}` · `{m['frontendFile']}` (`{m['consumerSymbol']}.{m['missingField']}`){hint}")
        if len(mismatches) > 40:
            md.append(f"_Markdown preview capped at 40 of {len(mismatches)} mismatches; use `--format json` for the full list._")
    else:
        md.append("- No static DTO <-> Frontend response-field mismatches detected across verified endpoints.")
    if orphan_calls:
        md.append("")
        md.append("### Orphan Frontend HTTP Calls (404 Candidates)")
        for o in orphan_calls[:25]:
            hint = f" (closest: {', '.join(f'`{c}`' for c in o['closestBackendPaths'])})" if o["closestBackendPaths"] else ""
            md.append(f"- **[HIGH] `ORPHAN_FRONTEND_CALL`** `{o['verb']} {o['rawUrl']}` in `{o['file']}`{hint}")
    if perm_mismatches:
        md.append("")
        md.append("### Frontend Permission Codes Missing Backend Guard")
        for pm in perm_mismatches[:20]:
            hint = f" (closest: {', '.join(f'`{c}`' for c in pm['closestBackendPermissions'])})" if pm["closestBackendPermissions"] else ""
            md.append(f"- **[MEDIUM] `PERMISSION_CODE_MISMATCH`** `{pm['permissionCode']}` in `{pm['frontendFile']}`{hint}")
    if static_guard_findings:
        md.append("")
        md.append(f"### Static Contract & Symmetry Warnings [MEDIUM] ({len(static_guard_findings)})")
        for sf in static_guard_findings[:25]:
            md.append(f"- **[MEDIUM] `{sf['code']}`** {sf.get('reason', '')}")
        if len(static_guard_findings) > 25:
            md.append(f"_Markdown preview capped at 25 of {len(static_guard_findings)} static guard warnings; use `--format json` for the full list._")

    heuristic_fe_cands: list[dict[str, Any]] = []
    if any(w.startswith("LOW_FE_EXTRACTION") for w in coverage.get("warnings") or ()):
        actx = inv.get("_auditCtx") or {}
        eff_root = root or actx.get("root")
        eff_prof = prof if prof is not None else actx.get("prof")
        eff_sib = sib if sib is not None else actx.get("sib")
        if eff_root is not None and coverage.get("unparsedApiFileSamples"):
            from .lexical import recover_low_fe_candidates
            unmatched_eps = [
                {
                    "method": str(meta.get("method") or "ANY"),
                    "path": str(meta.get("path") or nid[4:].split(" ", 1)[-1]),
                }
                for nid, meta in sorted(nodes.items())
                if nid.startswith("api:") and meta.get("role") != "external_api" and nid not in verified_endpoints
            ]
            heuristic_fe_cands = recover_low_fe_candidates(
                eff_root,
                eff_prof or {},
                eff_sib or {},
                unmatched_eps,
                list(coverage.get("unparsedApiFileSamples") or ()),
                backend_perms=sorted(be_perm_codes),
            )
            if heuristic_fe_cands:
                md.append("")
                md.append(f"### Heuristic Frontend Candidates `[HEURISTIC]` (LOW_FE_EXTRACTION Supplement: {len(heuristic_fe_cands)})")
                md.append("_Lexical leads over unparsed FE API files; `LOW_FE_EXTRACTION` warning remains active and no `HIGH` findings are added._")
                for hc in heuristic_fe_cands[:10]:
                    r_lbl = ", ".join(f"`{r}`" for r in hc["candidateRoutes"][:3]) or "—"
                    p_lbl = f" · perms: {', '.join(f'`{p}`' for p in hc['candidatePermissions'][:2])}" if hc["candidatePermissions"] else ""
                    md.append(f"- **[HEURISTIC]** `{hc['frontendFile']}` → {r_lbl}{p_lbl}")

    sc_blind_spots: list[dict[str, Any]] = list(lag_blind_spots)
    if any(w.startswith("LOW_FE_EXTRACTION") for w in all_warnings):
        sc_blind_spots.append({
            "kind": "LOW_FE_EXTRACTION",
            "unparsedFiles": list(coverage.get("unparsedApiFileSamples") or ())[:6],
            "heuristicCandidateCount": len(heuristic_fe_cands),
            "hint": "Custom frontend HTTP factory/wrapper limited static URL extraction; inspect unparsedFiles or heuristicFrontendCandidates.",
        })
    raw_sc_eps = [
        f"{nid[4:]} ({meta.get('file', '')}#{meta.get('handler', '')})"
        for nid, meta in sorted(nodes.items())
        if nid.startswith("api:") and isinstance(meta, dict) and meta.get("rawResponseWrapper")
        and (not meta.get("file") or in_scope(str(meta.get("file") or "")))
    ]
    if raw_sc_eps:
        sc_blind_spots.append({
            "kind": "RAW_RESPONSE_WRAPPER",
            "count": len(raw_sc_eps),
            "samples": raw_sc_eps[:5],
            "hint": "Response shape validation skipped for these untyped wrapper endpoints (Result<?>/AjaxResult/Map); inspect controller return bodies directly.",
        })

    out_sc: dict[str, Any] = {
        "ok": True,
        "schemaVersion": 1,
        "summary": {
            "verifiedEndpoints": len(verified_endpoints),
            "fieldMismatches": len(mismatches),
            "totalMismatchesBeforeLimit": total_before_limit,
            "truncated": truncated,
            "uiHeuristicsIncluded": include_ui_heuristics,
            "orphanFrontendCalls": len(orphan_calls),
            "permissionMismatches": len(perm_mismatches),
            "staticGuardWarnings": len(static_guard_findings),
            "excludedFrontendFiles": coverage["excludedByScope"],
            "frontendApiExtractionRate": coverage["frontendApiExtractionRate"],
            "coverageWarnings": len(all_warnings),
            "highCount": high_cnt,
            "mediumCount": med_cnt,
        },
        "coverage": coverage_out,
        "permissionAudit": permission_audit,
        "backendPermissions": sorted(be_perm_codes),
        "mismatches": mismatches,
        "orphanCalls": orphan_calls,
        "permissionMismatches": perm_mismatches,
        "staticGuardFindings": static_guard_findings,
        "markdown": "\n".join(md),
    }
    if heuristic_fe_cands:
        out_sc["heuristicFrontendCandidates"] = heuristic_fe_cands
    if since_watermark and lag_state is not None:
        out_sc["siblingLag"] = {
            "hasState": lag_state["hasState"],
            "siblings": lag_state["siblings"],
            "totalLagCommits": lag_state["totalLagCommits"],
            "totalLagFiles": lag_state["totalLagFiles"],
        }
    if sc_blind_spots:
        out_sc["blindSpots"] = sc_blind_spots
    return out_sc


# ----------------------------------------------------------------------------- 3. api-impact

def run_api_impact(
    inv: dict[str, Any],
    target: str,
) -> dict[str, Any]:
    """Focused pre-change impact dossier for a specific API endpoint path or Controller/handler."""
    q = (target or "").strip()
    if not q:
        return {"ok": False, "error": "TARGET_REQUIRED: pass an endpoint path (e.g. `POST /order/cancelUserOrder` or `/system/user/get`) or Controller name"}

    q_verb = ""
    q_path = q
    if " " in q and q.split(" ", 1)[0].upper() in ("GET", "POST", "PUT", "DELETE", "PATCH", "ANY"):
        q_verb, q_path = q.split(" ", 1)[0].upper(), q.split(" ", 1)[1].strip()
    q_norm = normalize_url(q_path, []) if q_path.startswith("/") else ""
    q_stripped = normalize_url(q_path, ["/admin-api", "/app-api", "/dev-api", "/prod-api", "/api/v1", "/api"]) if q_path.startswith("/") else ""
    fast_filter = q_stripped if q_stripped and q_stripped != "/" else (q_norm if q_norm and q_norm != "/" else q_path)
    rmap = build_route_map(inv, filter_query=fast_filter, include_unused=True, max_rows=500)
    q_low = q.lower()

    matched: list[dict[str, Any]] = []
    for r in rmap["routes"]:
        if q_norm:
            r_norm = normalize_url(r["path"], [])
            if (
                r_norm in (q_norm, q_stripped)
                or url_shapes_match(q_norm, r_norm)
                or (q_stripped and url_shapes_match(q_stripped, r_norm))
            ) and (not q_verb or r["method"] in (q_verb, "ANY")):
                matched.append(r)
    if not matched:
        for r in rmap["routes"]:
            hay = f"{r['method']} {r['path']} {r['handler']} {r['handlerFile']}".lower()
            if q_low in hay or (q_stripped and q_stripped.lower() in hay):
                matched.append(r)
    if not matched:
        return {
            "ok": True,
            "found": False,
            "target": target,
            "routes": [],
            "markdown": f"No matching API endpoint found for `{target}`.",
        }

    # Check active shape mismatches scoped to matched routes
    shape = run_shape_check(inv, filter_query=q_path if q_path else q, max_mismatches=200)
    matched_labels = {f"{r['method']} {r['path']}" for r in matched}
    scoped_mm = [m for m in shape["mismatches"] if m["endpoint"] in matched_labels]

    # Compute deterministic risk tier
    risk_reasons: list[str] = []
    fe_ui_total = sorted({u for r in matched for u in r["frontendUiConsumers"]})
    fe_client_total = sorted({c["file"] for r in matched for c in r["frontendClients"]})
    write_tables_total = sorted({t for r in matched for t in r["writeTables"]})
    bypass_total = sorted({b for r in matched for b in r["bypassWriters"]})
    perms_total = sorted({p for r in matched for p in r["permissions"]})
    rewrites_total = sorted({rw for r in matched for rw in r["viaRewrites"]})

    if fe_ui_total or fe_client_total:
        risk_reasons.append(f"{len(fe_client_total)} frontend API client(s) and {len(fe_ui_total)} UI view(s) consume this endpoint")
    if write_tables_total:
        risk_reasons.append(f"mutates DB table(s): {', '.join(write_tables_total)}")
    if bypass_total:
        risk_reasons.append(f"{len(bypass_total)} async/@Scheduled/bypass writer(s) mutate the same table(s)")
    if scoped_mm:
        risk_reasons.append(f"{len(scoped_mm)} existing response-field shape mismatch(es) detected")
    if perms_total:
        risk_reasons.append(f"protected by permission code(s): {', '.join(perms_total[:4])}")

    if (bypass_total and (fe_ui_total or fe_client_total)) or scoped_mm or len(fe_ui_total) >= 3:
        risk_level = "HIGH"
    elif fe_ui_total or fe_client_total or write_tables_total or perms_total:
        risk_level = "MEDIUM"
    else:
        risk_level = "LOW"

    md: list[str] = [
        f"## API Pre-Change Impact Report: `{target}` — Risk: **`{risk_level}`**",
        "",
        f"- **Matched Endpoints**: {len(matched)}",
        f"- **Risk Factors**: {'; '.join(risk_reasons) if risk_reasons else 'Isolated endpoint with no detected frontend consumers or shared table writes.'}",
    ]
    if rewrites_total:
        md.append(f"- **Gateway Rewrites Applied**: " + ", ".join(f"`{rw}`" for rw in rewrites_total))
    for r in matched[:10]:
        md.append("")
        md.append(f"### `{r['method']} {r['path']}` (`{r['handler']}`)")
        if r["requestDtos"] or r["responseDtos"]:
            md.append(f"- **DTOs**: Request `{', '.join(r['requestDtos']) or '—'}` · Response `{', '.join(r['responseDtos']) or '—'}`")
        if r["frontendClients"]:
            md.append("- **Frontend API Clients**: " + ", ".join(f"`{c['file']}`" + (f"#{c['fnNames'][0]}" if c.get("fnNames") else "") for c in r["frontendClients"][:6]))
        if r["frontendUiConsumers"]:
            md.append("- **Frontend UI Consumers**: " + ", ".join(f"`{u}`" for u in r["frontendUiConsumers"][:8]))
        if r["queryKeys"] or r["stores"]:
            md.append(f"- **Frontend Cache / Store Channels**: queryKeys={r['queryKeys'][:5]} · stores={r['stores'][:5]}")
        if r["permissions"]:
            md.append("- **Permissions**: " + ", ".join(f"`{p}`" for p in r["permissions"][:6]))
        if r["services"] or r["mapperXmls"]:
            md.append(f"- **Backend Services / XMLs**: services={r['services'][:5]} · xmls={r['mapperXmls'][:5]}")
        if r["writeTables"] or r["readTables"]:
            md.append(f"- **DB Tables**: writes={r['writeTables']} · reads={r['readTables']}")
        if r["bypassWriters"]:
            md.append("- **Pinned Bypass Writers (Same Table)**: " + ", ".join(f"`{b}`" for b in r["bypassWriters"][:6]))
    if scoped_mm:
        md.append("")
        md.append("### Existing Shape Mismatches on This Endpoint")
        for m in scoped_mm[:10]:
            md.append(f"- **[{m['severity']}]** `{m['frontendFile']}` reads `{m['consumerSymbol']}.{m['missingField']}` (not in backend DTO)")

    return {
        "ok": True,
        "schemaVersion": 1,
        "found": True,
        "target": target,
        "riskLevel": risk_level,
        "riskReasons": risk_reasons,
        "matchedEndpoints": matched[:25],
        "shapeMismatches": scoped_mm,
        "markdown": "\n".join(md),
    }


# ----------------------------------------------------------------------------- 4. trace <source> <target>

def _resolve_trace_seeds(inv: dict[str, Any], raw: str, root: Path | None = None) -> list[str]:
    nodes = inv.get("entityNodes") or {}
    all_ids: set[str] = set(nodes.keys())
    for e in inv.get("edges") or ():
        all_ids.add(e["source"])
        all_ids.add(e["target"])
    ents = sorted(all_ids)
    q = raw.strip()
    if not q:
        return []
    # Exact node ID
    if q in all_ids:
        return [q]
    # Direct prefixes: db:table, state:store, api, grpc, event, cache, perm, lock
    for pfx in ("db:table:", "state:store:", "grpc:", "event:", "cache:", "perm:", "lock:", "api:"):
        if f"{pfx}{q}" in all_ids:
            return [f"{pfx}{q}"]
        if f"{pfx}{q.lower()}" in all_ids:
            return [f"{pfx}{q.lower()}"]
    # Endpoint path match (e.g. `/order/cancelUserOrder` or `POST /order/cancelUserOrder`)
    if q.startswith("/") or (
        " " in q and q.split(" ", 1)[0].upper() in ("GET", "POST", "PUT", "DELETE", "PATCH", "ANY")
    ):
        q_verb = ""
        q_path = q
        if " " in q:
            q_verb, q_path = q.split(" ", 1)[0].upper(), q.split(" ", 1)[1].strip()
        qn = normalize_url(q_path, [])
        hits = []
        for nid, meta in nodes.items():
            if nid.startswith("api:"):
                rn = normalize_url(str(meta.get("path") or ""), [])
                if (rn == qn or url_shapes_match(qn, rn)) and (not q_verb or meta.get("method") in (q_verb, "ANY")):
                    hits.append(nid)
        if hits:
            return hits[:6]
    # Standard code target resolution (files, classes, methods)
    res = resolve_code_target(q, ents, nodes, root=root)
    if res["seeds"]:
        return res["seeds"][:8]
    # Fallback substring on file basename or node id
    q_low = q.lower()
    sub_hits = [
        nid for nid in ents
        if q_low in nid.lower() or q_low in str((nodes.get(nid) or {}).get("file") or "").lower()
    ]
    sub_hits.sort(key=lambda n: (len(n), n))
    return sub_hits[:6]


def run_trace(
    inv: dict[str, Any],
    source: str,
    target: str,
    root: Path | None = None,
    max_depth: int = 8,
    max_paths: int = 3,
) -> dict[str, Any]:
    """Find weighted shortest cross-stack path(s) between any two files, symbols, API routes, stores, events, gRPC services, or DB tables."""
    nodes = inv.get("entityNodes") or {}
    out_by, in_by = _edge_indexes(inv)
    src_seeds = _resolve_trace_seeds(inv, source, root=root)
    dst_seeds = set(_resolve_trace_seeds(inv, target, root=root))
    if not src_seeds or not dst_seeds:
        return {
            "ok": True,
            "schemaVersion": 1,
            "found": False,
            "source": source,
            "target": target,
            "sourceNodes": src_seeds,
            "targetNodes": sorted(dst_seeds),
            "paths": [],
            "markdown": f"Could not resolve trace endpoints: source `{source}` -> {src_seeds}, target `{target}` -> {sorted(dst_seeds)}.",
        }

    # Pre-compute total degrees so we avoid detouring through ultra-generic utility hubs
    deg: collections.Counter[str] = collections.Counter()
    for e in inv.get("edges") or ():
        deg[e["source"]] += 1
        deg[e["target"]] += 1

    def _is_channel_node(n: str) -> bool:
        return n.startswith(("db:table:", "api:", "state:store:", "event:", "cache:", "grpc:", "perm:", "lock:"))

    # Dijkstra shortest paths (up to max_paths simple paths)
    found_paths: list[dict[str, Any]] = []
    seen_path_sigs: set[tuple[str, ...]] = set()
    # Heap item: (cost, hops, seq, current_node, path_nodes, path_edges)
    pq: list[tuple[float, int, int, str, list[str], list[dict[str, Any]]]] = []
    seq = 0
    best_cost_by_node: dict[str, float] = {}
    for sn in src_seeds:
        seq += 1
        heapq.heappush(pq, (0.0, 0, seq, sn, [sn], []))

    expansions = 0
    max_expansions = 25000
    while pq and len(found_paths) < max_paths and expansions < max_expansions:
        cost, hops, _, cur, p_nodes, p_edges = heapq.heappop(pq)
        expansions += 1
        if cur in dst_seeds and hops > 0:
            sig = tuple(p_nodes)
            if sig not in seen_path_sigs:
                seen_path_sigs.add(sig)
                found_paths.append({
                    "hops": hops,
                    "cost": round(cost, 2),
                    "nodes": [
                        {"id": n, "label": _node_short(nodes, n), "role": (nodes.get(n) or {}).get("role", ""), "file": _node_file(nodes, n)}
                        for n in p_nodes
                    ],
                    "edges": p_edges,
                })
            continue
        if hops >= max_depth:
            continue
        # Allow slight slack over best cost to surface up to max_paths distinct paths
        prev_best = best_cost_by_node.get(cur)
        if prev_best is not None and cost > prev_best + 1.5:
            continue
        if prev_best is None or cost < prev_best:
            best_cost_by_node[cur] = cost

        p_set = set(p_nodes)
        # Forward edges
        for e in out_by.get(cur, ()):
            nxt = e["target"]
            if nxt in p_set:
                continue
            if nxt not in dst_seeds and not _is_channel_node(nxt) and deg[nxt] > 120:
                continue
            step_cost = 1.0 if e["relation"] in _FORWARD_TRACE_RELS else 1.2
            raw_c = e.get("confidence", "INFERRED")
            norm_c = "EXACT" if raw_c == "EXTRACTED" else ("HEURISTIC" if raw_c == "HEURISTIC" else "INFERRED")
            edge_rec: dict[str, Any] = {
                "from": cur,
                "to": nxt,
                "direction": "->",
                "relation": e["relation"],
                "confidence": norm_c,
                "evidence": e.get("evidence", ""),
            }
            if e.get("viaRewrite"):
                edge_rec["viaRewrite"] = e["viaRewrite"]
            if e.get("symbols"):
                edge_rec["symbols"] = e["symbols"][:4]
            seq += 1
            heapq.heappush(pq, (cost + step_cost, hops + 1, seq, nxt, p_nodes + [nxt], p_edges + [edge_rec]))

        # Reverse edges (essential for tracing Frontend -> DB Table <- Bypass Job, or Backend -> API <- Frontend)
        for e in in_by.get(cur, ()):
            nxt = e["source"]
            if nxt in p_set:
                continue
            if nxt not in dst_seeds and not _is_channel_node(nxt) and deg[nxt] > 120:
                continue
            step_cost = 1.15 if _is_channel_node(cur) or e["relation"] in ("IMPLEMENTS", "IMPL_OF", "HANDLED_BY", "CALLS_HTTP", "WRITES_TABLE", "IMPLEMENTS_GRPC", "ADVISES") else 1.45
            raw_c = e.get("confidence", "INFERRED")
            norm_c = "EXACT" if raw_c == "EXTRACTED" else ("HEURISTIC" if raw_c == "HEURISTIC" else "INFERRED")
            edge_rec = {
                "from": cur,
                "to": nxt,
                "direction": "<-",
                "relation": e["relation"],
                "confidence": norm_c,
                "evidence": e.get("evidence", ""),
            }
            if e.get("viaRewrite"):
                edge_rec["viaRewrite"] = e["viaRewrite"]
            if e.get("symbols"):
                edge_rec["symbols"] = e["symbols"][:4]
            seq += 1
            heapq.heappush(pq, (cost + step_cost, hops + 1, seq, nxt, p_nodes + [nxt], p_edges + [edge_rec]))

    md: list[str] = [f"## Cross-Stack Path Trace: `{source}` -> `{target}`", ""]
    if not found_paths:
        md.append(f"No path found within `{max_depth}` hops between `{src_seeds[:3]}` and `{sorted(dst_seeds)[:3]}`.")
    else:
        for idx, fp in enumerate(found_paths, 1):
            md.append(f"### Path {idx} (`{fp['hops']}` hops)")
            for step_i, ed in enumerate(fp["edges"], 1):
                f_lbl = _node_short(nodes, ed["from"])
                t_lbl = _node_short(nodes, ed["to"])
                sym_s = f"({', '.join(ed['symbols'])})" if ed.get("symbols") else ""
                rw_s = f" [via `{ed['viaRewrite']}`]" if ed.get("viaRewrite") else ""
                conf_s = f"[{ed.get('confidence', 'INFERRED')}] "
                arrow = f"--{ed['relation']}{sym_s}-->" if ed["direction"] == "->" else f"<--{ed['relation']}{sym_s}--"
                md.append(f"{step_i}. {conf_s}`{f_lbl}` {arrow} `{t_lbl}`{rw_s}")
            md.append("")

    return {
        "ok": True,
        "schemaVersion": 1,
        "found": bool(found_paths),
        "source": source,
        "target": target,
        "sourceNodes": src_seeds,
        "targetNodes": sorted(dst_seeds),
        "paths": found_paths,
        "markdown": "\n".join(md).strip(),
    }


# ----------------------------------------------------------------------------- 5. Multi-Repo Contract Mesh

def _git_head(repo_dir: Path) -> str:
    if not (repo_dir / ".git").exists():
        return ""
    try:
        r = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def _parse_mesh_member_specs(root: Path, repo_specs: list[str], auto_discover: bool = False) -> list[dict[str, Any]]:
    members: list[dict[str, Any]] = []
    seen_abs: set[str] = set()

    def _add_member(alias: str, p: Path) -> None:
        rp = p.resolve()
        if not rp.is_dir() or str(rp) in seen_abs:
            return
        seen_abs.add(str(rp))
        clean_alias = re.sub(r"[^a-zA-Z0-9_-]", "_", alias or rp.name)
        members.append({"alias": clean_alias, "path": str(rp)})

    _mesh_alias_re = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]{0,31})=(.+)$")
    for spec in repo_specs:
        for piece in spec.split(","):
            item = piece.strip()
            if not item:
                continue
            bare_p = Path(item) if Path(item).is_absolute() else (root / item)
            m_al = None if bare_p.is_dir() else _mesh_alias_re.match(item)
            if m_al:
                al, raw_p = m_al.group(1), m_al.group(2)
                cand = Path(raw_p) if Path(raw_p).is_absolute() else (root / raw_p)
                _add_member(al.strip(), cand)
            else:
                _add_member(bare_p.name, bare_p)

    if not members and not any(s.strip() for s in repo_specs):
        _add_member(root.name, root)
        if auto_discover and root.parent.is_dir():
            for d in sorted(root.parent.iterdir())[:64]:
                if d.is_dir() and not d.name.startswith(".") and d.resolve() != root.resolve():
                    if any((d / m).exists() for m in ("pom.xml", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml", "requirements.txt", "go.mod", "nginx.conf", "application.yml", "application.yaml")):
                        _add_member(d.name, d)
    return members


def _zero_doc_mesh_profile(m_root: Path, shared_rewrites: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "projectName": m_root.name,
        "monitoredDirs": [],
        "siblingRepos": {},
        "frontendUrlStripPrefixes": ["/admin-api", "/app-api", "/dev-api", "/prod-api", "/stage-api", "/api/v1", "/api"],
        "gatewayRewrites": shared_rewrites,
        "endpointScan": {"include": ["**/*"], "exclude": ["**/test/**", "**/tests/**", "**/node_modules/**", "**/target/**", "**/dist/**", "**/unpackage/**", "**/uni_modules/**"]},
        "database": {"migrationDirs": []},
    }


def run_mesh_sync(
    root: Path,
    repo_specs: list[str],
    out_path: Path | None = None,
    auto_discover: bool = False,
    openapi_paths: list[str] | None = None,
    actuator_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Scan an arbitrary N-repo cluster (Gateway + N Microservices + M Frontends), stitch HTTP/gRPC/Event/Table/Perm contracts, and write contract-registry.json."""
    members = _parse_mesh_member_specs(root, repo_specs, auto_discover=auto_discover)
    if not members:
        return {"ok": False, "error": "NO_MESH_MEMBERS: pass --repos alias=path,... or --auto"}

    # 1. Extract unified gateway/proxy rewrites across ALL member repos first
    all_roots = [(m["alias"], Path(m["path"])) for m in members]
    cluster_rewrites = extract_gateway_rewrites(all_roots)
    strip = ["/admin-api", "/app-api", "/dev-api", "/prod-api", "/stage-api", "/api/v1", "/api"]

    # 2. Scan each member repo independently (reusing each repo's own incremental scan cache)
    member_invs: dict[str, dict[str, Any]] = {}
    member_summaries: list[dict[str, Any]] = []
    all_endpoints: list[dict[str, Any]] = []
    ep_by_exact: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    ep_by_stripped: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    all_fe_calls: list[dict[str, Any]] = []
    grpc_clients: list[dict[str, Any]] = []
    grpc_servers: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    event_pubs: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    event_subs: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    table_repos: dict[str, dict[str, set[str]]] = collections.defaultdict(lambda: collections.defaultdict(set))
    perm_be: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    perm_fe: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)

    for m in members:
        al = m["alias"]
        m_root = Path(m["path"])
        prof = _zero_doc_mesh_profile(m_root, cluster_rewrites)
        if openapi_paths or actuator_paths:
            prof["snapshots"] = {"openapi": list(openapi_paths or []), "actuator": list(actuator_paths or [])}
        inv = scan(m_root, prof, {}, use_cache=True)
        member_invs[al] = inv
        nodes = inv.get("entityNodes") or {}
        out_by, in_by = _edge_indexes(inv)
        m_wcache: dict[str, list[str]] = {}

        # Register endpoints from this repo
        for ep in inv.get("endpoints") or ():
            api_nid = f"api:{ep['method']} {ep['path']}"
            handler_nid = ""
            for e in out_by.get(api_nid, ()):
                if e["relation"] == "HANDLED_BY":
                    handler_nid = e["target"]
                    break
            be_down = (
                _collect_backend_downstream(
                    handler_nid, nodes, out_by, in_by, writers_cache=m_wcache,
                    handler_fn=str(ep.get("handler") or ""), http_method=str(ep.get("method") or ""),
                )
                if handler_nid
                else {}
            )
            resp_dtos = [_node_short(nodes, e["target"]) for e in out_by.get(api_nid, ()) if e["relation"] == "RETURNS_DTO"]
            rec = {
                "repo": al,
                "method": ep["method"],
                "path": ep["path"],
                "normPath": normalize_url(ep["path"], []),
                "strippedNormPath": normalize_url(ep["path"], strip),
                "controller": ep.get("controller", ""),
                "handler": ep.get("handler", ""),
                "file": ep.get("file", ""),
                "responseDtos": resp_dtos,
                "writeTables": be_down.get("writeTables", []),
                "readTables": be_down.get("readTables", []),
                "bypassWriters": be_down.get("bypassWriters", []),
            }
            all_endpoints.append(rec)
            ep_by_exact[rec["normPath"]].append(rec)
            if rec["strippedNormPath"] != rec["normPath"]:
                ep_by_stripped[rec["strippedNormPath"]].append(rec)

        # Collect frontend HTTP calls (both matched locally to external_api and unmatched)
        for e in inv.get("edges") or ():
            rel = e["relation"]
            src, tgt = e["source"], e["target"]
            if rel == "CALLS_HTTP" and tgt.startswith("api:"):
                raw_ev = str(e.get("evidence") or "")
                raw_url = raw_ev.split(" [via ", 1)[0].replace("template ", "").strip()
                verb = tgt[4:].split(" ", 1)[0] if " " in tgt[4:] else "ANY"
                fns = list(e.get("symbols") or ())
                cons = _collect_frontend_consumers(src, fns, nodes, in_by, out_by)
                all_fe_calls.append({
                    "repo": al,
                    "file": _node_file(nodes, src),
                    "fnName": fns[0] if fns else "",
                    "verb": verb,
                    "rawUrl": raw_url or tgt[4:].split(" ", 1)[-1],
                    "uiConsumers": cons["uiFiles"],
                })
            elif rel == "CALLS_GRPC" and tgt.startswith("grpc:"):
                grpc_clients.append({"service": tgt[5:], "repo": al, "file": _node_file(nodes, src)})
            elif rel == "IMPLEMENTS_GRPC" and tgt.startswith("grpc:"):
                grpc_servers[tgt[5:]].append({"repo": al, "file": _node_file(nodes, src)})
            elif rel == "PUBLISHES_EVENT" and tgt.startswith("event:"):
                event_pubs[tgt[6:]].append({"repo": al, "file": _node_file(nodes, src)})
            elif rel in _EVENT_SUB_RELS and tgt.startswith("event:"):
                event_subs[tgt[6:]].append({"repo": al, "file": _node_file(nodes, src)})
            elif rel in ("WRITES_TABLE", "LOCKS_TABLE") and tgt.startswith("db:table:"):
                table_repos[tgt[9:]][al].add(_node_short(nodes, src))
            elif rel in _BE_PERM_RELS and tgt.startswith("perm:"):
                perm_be[tgt[5:]].append({"repo": al, "file": _node_file(nodes, src)})
            elif rel in _FE_PERM_RELS and tgt.startswith("perm:"):
                perm_fe[tgt[5:]].append({"repo": al, "file": _node_file(nodes, src)})

        for uc in inv.get("unmatchedFeCalls") or ():
            all_fe_calls.append({
                "repo": al,
                "file": uc["file"],
                "fnName": uc.get("fnName", ""),
                "verb": uc["verb"],
                "rawUrl": uc["raw"],
                "uiConsumers": [],
            })

        member_summaries.append({
            "alias": al,
            "path": str(m_root),
            "gitHead": _git_head(m_root),
            "endpoints": len(inv.get("endpoints") or ()),
            "tables": len(inv.get("tables") or ()),
            "grpcServices": len(inv.get("grpcServices") or ()),
            "gatewayRewrites": len(inv.get("gatewayRewrites") or ()),
        })

    # 3. Stitch cross-repo HTTP links across the full cluster using shared cluster_rewrites
    #    Strictly separate exact path matches from stripped-prefix fallback and honor gateway targetHint affinity
    def _filter_eps_by_target_hints(cands_ep: list[dict[str, Any]], hints: list[str]) -> list[dict[str, Any]]:
        if len(cands_ep) <= 1 or not hints:
            return cands_ep
        hint_tokens: set[str] = set()
        for h in hints:
            hl = str(h or "").lower()
            # Extract host/service slug from `lb://svc-order-java`, `http://svc-pay:8080`, or route id
            hl_no_scheme = re.sub(r"^[a-z0-9+.-]+://", "", hl).split("/", 1)[0].split(":", 1)[0]
            if hl_no_scheme and hl_no_scheme not in ("localhost", "127.0.0.1", "gateway", "api-gateway", "nginx"):
                hint_tokens.add(hl_no_scheme)
                for seg in re.split(r"[-_.]", hl_no_scheme):
                    if len(seg) >= 3 and seg not in ("svc", "service", "api", "app", "java", "go", "py", "python", "node", "web", "backend", "server"):
                        hint_tokens.add(seg)
        if not hint_tokens:
            return cands_ep
        exact_repo_hits = [
            ep for ep in cands_ep
            if ep["repo"].lower() in hint_tokens or ep["repo"].lower().replace("_", "-") in hint_tokens
        ]
        if exact_repo_hits:
            return exact_repo_hits
        slug_hits = [
            ep for ep in cands_ep
            if any(tok in ep["repo"].lower().replace("_", "-") for tok in hint_tokens)
        ]
        return slug_hits or cands_ep

    cross_http: list[dict[str, Any]] = []
    mesh_orphans: list[dict[str, Any]] = []
    seen_http: set[tuple[str, str, str, str, str]] = set()
    for fc in all_fe_calls:
        rich_cands = rewrite_url_candidates_rich(
            fc["rawUrl"],
            cluster_rewrites,
            strip,
            normalize_url,
            caller_repo=str(fc.get("repo") or ""),
            caller_file=str(fc.get("file") or ""),
        )
        exact_cands = [(u, l, h) for u, l, h, is_s in rich_cands if not is_s]
        stripped_cands = [(u, l, h) for u, l, h, is_s in rich_cands if is_s]
        hit_eps: list[dict[str, Any]] = []
        via_rw = ""
        # Tier 1: Exact unstripped / gateway-rewritten path lookup (prefer verb match when multiple candidates match)
        fallback_tier1: tuple[list[dict[str, Any]], str] | None = None
        for cnorm, rlbl, rhints in exact_cands:
            if cnorm in ep_by_exact:
                narrowed_e = _filter_eps_by_target_hints(ep_by_exact[cnorm], rhints)[:4]
                if fc["verb"] == "ANY" or any(ep["method"] in (fc["verb"], "ANY") for ep in narrowed_e):
                    hit_eps = narrowed_e
                    via_rw = rlbl or ""
                    break
                if fallback_tier1 is None:
                    fallback_tier1 = (narrowed_e, rlbl or "")
        if not hit_eps and fallback_tier1 is not None:
            hit_eps, via_rw = fallback_tier1
        # Tier 2: Exact shape match (`{id}` path params) on unstripped / gateway-rewritten paths
        if not hit_eps:
            for cnorm, rlbl, rhints in exact_cands:
                sh = [ep for ep in all_endpoints if url_shapes_match(cnorm, ep["normPath"])]
                if sh:
                    hit_eps = _filter_eps_by_target_hints(sh, rhints)[:4]
                    via_rw = rlbl or ""
                    break
        # Tier 3: Stripped-prefix fallback (checks BOTH exact & stripped BE tables) ONLY when targetHint disambiguates OR a single backend repo owns the path
        if not hit_eps:
            for cnorm, rlbl, rhints in stripped_cands + exact_cands:
                pool = list(ep_by_exact.get(cnorm, ())) + list(ep_by_stripped.get(cnorm, ()))
                if not pool:
                    pool = [
                        ep for ep in all_endpoints
                        if url_shapes_match(cnorm, ep["normPath"])
                        or (ep["strippedNormPath"] != ep["normPath"] and url_shapes_match(cnorm, ep["strippedNormPath"]))
                    ]
                if not pool:
                    continue
                pool = [
                    ep for ep in pool
                    if prefix_families_compatible(fc["rawUrl"], ep["normPath"], via_rewrite=rlbl)
                ]
                if not pool:
                    continue
                narrowed = _filter_eps_by_target_hints(pool, rhints)
                distinct_repos = {ep["repo"] for ep in narrowed}
                if len(distinct_repos) == 1:
                    hit_eps = narrowed[:4]
                    via_rw = rlbl or ""
                    break
        if hit_eps:
            vf = [ep for ep in hit_eps if fc["verb"] == "ANY" or ep["method"] in (fc["verb"], "ANY")]
            chosen_eps = vf or hit_eps
            matched_backend_repos = sorted({ep["repo"] for ep in chosen_eps})
            for ep in chosen_eps:
                k = (fc["repo"], fc["file"], fc["rawUrl"], ep["repo"], f"{ep['method']} {ep['path']}")
                if k not in seen_http:
                    seen_http.add(k)
                    link_row: dict[str, Any] = {
                        "fromRepo": fc["repo"],
                        "fromFile": fc["file"],
                        "fnName": fc["fnName"],
                        "uiConsumers": fc["uiConsumers"],
                        "rawUrl": fc["rawUrl"],
                        "toRepo": ep["repo"],
                        "toEndpoint": f"{ep['method']} {ep['path']}",
                        "toHandler": f"{ep['controller']}#{ep['handler']}" if ep["handler"] else ep["controller"],
                        "toFile": ep["file"],
                        "viaRewrite": via_rw,
                        "responseDtos": ep["responseDtos"],
                        "writeTables": ep["writeTables"],
                        "readTables": ep.get("readTables", []),
                        "bypassWriters": ep["bypassWriters"],
                    }
                    if len(matched_backend_repos) > 1:
                        link_row["ambiguousBackends"] = matched_backend_repos
                    cross_http.append(link_row)
        elif all_endpoints:
            low_u = fc["rawUrl"].lower()
            if not low_u.startswith(("http://", "https://", "//")):
                mesh_orphans.append(fc)

    cross_grpc = [
        {"service": gc["service"], "clientRepo": gc["repo"], "clientFile": gc["file"], "serverRepo": sv["repo"], "serverFile": sv["file"]}
        for gc in grpc_clients
        for sv in grpc_servers.get(gc["service"], ())
        if gc["repo"] != sv["repo"] or gc["file"] != sv["file"]
    ]
    # Match cross-repo events preserving RocketMQ `topic:tag` isolation (wildcard `*` & untagged subscribers match both tagged & untagged publishers)
    cross_events = []
    for ch, pubs in sorted(event_pubs.items()):
        matched_subs = list(event_subs.get(ch, ()))
        if ch.startswith("mq:"):
            base_mq = ch[3:].split(":", 1)[0]
            wild_keys = (f"mq:{base_mq}:*", f"mq:{base_mq}") if ":" in ch[3:] else (f"mq:{base_mq}:*",)
            for wild_k in wild_keys:
                for sub_it in event_subs.get(wild_k, ()):
                    if sub_it not in matched_subs:
                        matched_subs.append(sub_it)
        if matched_subs:
            cross_events.append({"channel": ch, "publishers": pubs, "subscribers": matched_subs})
    shared_tables = [
        {"table": tbl, "repos": {r: sorted(ws) for r, ws in sorted(rmap_t.items())}}
        for tbl, rmap_t in sorted(table_repos.items())
        if len(rmap_t) >= 2
    ]
    cross_perms = [
        {"permissionCode": code, "frontend": perm_fe[code], "backend": perm_be[code]}
        for code in sorted(set(perm_fe) & set(perm_be))
    ]

    ambiguous_http_cnt = sum(1 for h in cross_http if h.get("ambiguousBackends"))
    registry: dict[str, Any] = {
        "schemaVersion": 1,
        "syncedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "members": member_summaries,
        "gatewayRewrites": cluster_rewrites,
        "summary": {
            "memberRepos": len(member_summaries),
            "totalEndpoints": len(all_endpoints),
            "gatewayRewrites": len(cluster_rewrites),
            "crossRepoHttpLinks": len(cross_http),
            "ambiguousHttpLinks": ambiguous_http_cnt,
            "crossRepoGrpcLinks": len(cross_grpc),
            "crossRepoEventLinks": len(cross_events),
            "crossRepoSharedTables": len(shared_tables),
            "crossRepoPermLinks": len(cross_perms),
            "orphanFrontendCalls": len(mesh_orphans),
        },
        "crossRepoHttpLinks": cross_http,
        "crossRepoGrpcLinks": cross_grpc,
        "crossRepoEventLinks": cross_events,
        "crossRepoSharedTables": shared_tables,
        "crossRepoPermLinks": cross_perms,
        "orphanFrontendCalls": mesh_orphans,
    }
    target_file = out_path or (root / ".cotouch" / "contract-registry.json")
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    registry["registryPath"] = str(target_file)
    registry["ok"] = True
    return registry


def discover_and_apply_mesh_registry(
    root: Path,
    prof: dict[str, Any],
    explicit_registry: str = "",
    has_explicit_peers: bool = False,
    allow_parent_probe: bool = False,
) -> Path | None:
    """Locate a matching `.cotouch/contract-registry.json` containing `root` as a cluster member, inheriting its `gatewayRewrites` and (when authorized) coupled peer repos."""
    root_res = root.resolve()
    cands: list[Path] = []
    if explicit_registry:
        cands.append(Path(explicit_registry).resolve())
    else:
        cands.append(root_res / ".cotouch" / "contract-registry.json")
        if allow_parent_probe and root_res.parent != root_res:
            cands.append(root_res.parent / ".cotouch" / "contract-registry.json")
            try:
                for sib_dir in sorted(root_res.parent.iterdir())[:64]:
                    if sib_dir.is_dir() and not sib_dir.name.startswith("."):
                        reg_c = sib_dir / ".cotouch" / "contract-registry.json"
                        if reg_c.is_file():
                            cands.append(reg_c)
            except OSError:
                pass
    seen_p: set[Path] = set()
    for reg_p in cands:
        if reg_p in seen_p or not reg_p.is_file():
            continue
        seen_p.add(reg_p)
        try:
            reg = json.loads(read_text(reg_p))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(reg, dict):
            continue
        members = reg.get("members") or ()
        if not isinstance(members, list):
            continue
        alias_to_path: dict[str, Path] = {}
        my_alias = ""
        for m in members:
            if not isinstance(m, dict):
                continue
            raw_mp = str(m.get("path") or "").strip()
            if not raw_mp:
                continue
            try:
                mp = Path(raw_mp).resolve()
            except OSError:
                continue
            if not explicit_registry and not allow_parent_probe and mp != root_res and not mp.is_relative_to(root_res):
                continue
            if not mp.is_dir():
                continue
            # Confine auto-discovered member repos inside workspace parent dir (explicit --mesh-registry may span dirs)
            if not explicit_registry and root_res.parent != root_res:
                try:
                    mp.relative_to(root_res.parent)
                except ValueError:
                    continue
            al = str(m.get("alias") or mp.name)
            alias_to_path[al] = mp
            if mp == root_res:
                my_alias = al
        if not my_alias and not explicit_registry:
            continue
        # 1. Always inherit cluster-wide `gatewayRewrites` (pure regex rules; zero external file reads)
        reg_rws = [r for r in (reg.get("gatewayRewrites") or ()) if isinstance(r, dict)]
        if reg_rws:
            def _safe_strip_int(val: Any) -> int:
                try:
                    return int(val or 0)
                except (ValueError, TypeError):
                    return 0

            cur_rws = list(prof.get("gatewayRewrites") or ())
            seen_rw = {
                (str(r.get("matchPrefix") or ""), str(r.get("regexPattern") or ""), str(r.get("replacement") or ""), _safe_strip_int(r.get("stripSegments")))
                for r in cur_rws if isinstance(r, dict)
            }
            for r in reg_rws:
                rk = (str(r.get("matchPrefix") or ""), str(r.get("regexPattern") or ""), str(r.get("replacement") or ""), _safe_strip_int(r.get("stripSegments")))
                if rk not in seen_rw:
                    seen_rw.add(rk)
                    cur_rws.append(r)
            prof["gatewayRewrites"] = cur_rws
        # 2. Only attach external coupled member repos outside `root` when explicit `--mesh-registry` or `--discover-peers` (`allow_parent_probe`) authorized cross-repo scope
        if my_alias and not has_explicit_peers and (bool(explicit_registry) or allow_parent_probe):
            coupled_aliases: set[str] = set()
            for hl in (reg.get("crossRepoHttpLinks") or ()):
                if not isinstance(hl, dict):
                    continue
                if hl.get("toRepo") == my_alias and hl.get("fromRepo"):
                    coupled_aliases.add(str(hl["fromRepo"]))
                elif hl.get("fromRepo") == my_alias and hl.get("toRepo"):
                    coupled_aliases.add(str(hl["toRepo"]))
            for gl in (reg.get("crossRepoGrpcLinks") or ()):
                if not isinstance(gl, dict):
                    continue
                if gl.get("serverRepo") == my_alias and gl.get("clientRepo"):
                    coupled_aliases.add(str(gl["clientRepo"]))
                elif gl.get("clientRepo") == my_alias and gl.get("serverRepo"):
                    coupled_aliases.add(str(gl["serverRepo"]))
            for ev in (reg.get("crossRepoEventLinks") or ()):
                if not isinstance(ev, dict):
                    continue
                pub_rs = {str(p.get("repo") or "") for p in (ev.get("publishers") or ()) if isinstance(p, dict)}
                sub_rs = {str(s.get("repo") or "") for s in (ev.get("subscribers") or ()) if isinstance(s, dict)}
                if my_alias in pub_rs:
                    coupled_aliases.update(sub_rs)
                if my_alias in sub_rs:
                    coupled_aliases.update(pub_rs)
            for st in (reg.get("crossRepoSharedTables") or ()):
                if not isinstance(st, dict) or not isinstance(st.get("repos"), dict):
                    continue
                rs = set(st["repos"].keys())
                if my_alias in rs:
                    coupled_aliases.update(rs)
            coupled_aliases.discard(my_alias)
            existing_abs = {
                (Path(c["path"]) if Path(c["path"]).is_absolute() else (root_res / c["path"])).resolve()
                for c in (prof.get("siblingRepos") or {}).values()
                if isinstance(c, dict) and c.get("path")
            }
            for cal in sorted(coupled_aliases):
                mp = alias_to_path.get(cal)
                if not mp or mp in existing_abs or mp == root_res:
                    continue
                is_be = any((mp / f).is_file() for f in ("pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "pyproject.toml", "manage.py"))
                src_b = "" if is_be else ("src" if (mp / "src").is_dir() else "")
                # Keep readOnly=False so check-diff reads sibling git diffs when multiple repos are edited together!
                prof.setdefault("siblingRepos", {})[cal] = {"path": str(mp), "readOnly": False, "srcBase": src_b}
                existing_abs.add(mp)
        prof["_meshRegistryPath"] = str(reg_p)
        return reg_p
    return None


def run_mesh_status(registry_path: Path) -> dict[str, Any]:
    if not registry_path.is_file():
        return {"ok": False, "error": f"REGISTRY_NOT_FOUND: {registry_path} (run `cotouch mesh sync` first)"}
    try:
        reg = json.loads(read_text(registry_path))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"REGISTRY_INVALID: {registry_path} ({exc})"}
    if not isinstance(reg, dict):
        return {"ok": False, "error": f"REGISTRY_INVALID: {registry_path} (root must be JSON object)"}
    statuses: list[dict[str, Any]] = []
    stale = 0
    for m in reg.get("members") or ():
        if not isinstance(m, dict) or not m.get("path"):
            continue
        mp = Path(str(m["path"]))
        live = _git_head(mp) if mp.is_dir() else "MISSING"
        is_stale = bool(m.get("gitHead") and live != m["gitHead"]) or live == "MISSING"
        if is_stale:
            stale += 1
        statuses.append({
            "alias": str(m.get("alias") or mp.name),
            "path": str(m["path"]),
            "recordedHead": m.get("gitHead", ""),
            "liveHead": live,
            "status": "STALE" if is_stale else "FRESH",
        })
    return {
        "ok": True,
        "registryPath": str(registry_path),
        "syncedAt": reg.get("syncedAt", ""),
        "staleMembers": stale,
        "members": statuses,
        "summary": reg.get("summary", {}),
    }


def run_mesh_impact(registry_path: Path, target: str) -> dict[str, Any]:
    if not registry_path.is_file():
        return {"ok": False, "error": f"REGISTRY_NOT_FOUND: {registry_path} (run `cotouch mesh sync` first)"}
    try:
        reg = json.loads(read_text(registry_path))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"REGISTRY_INVALID: {registry_path} ({exc})"}
    if not isinstance(reg, dict):
        return {"ok": False, "error": f"REGISTRY_INVALID: {registry_path} (root must be JSON object)"}
    q = (target or "").strip().lower()
    if not q:
        return {"ok": False, "error": "TARGET_REQUIRED"}

    all_http = [h for h in (reg.get("crossRepoHttpLinks") or ()) if isinstance(h, dict)]
    all_grpc = [g for g in (reg.get("crossRepoGrpcLinks") or ()) if isinstance(g, dict)]
    all_events = [ev for ev in (reg.get("crossRepoEventLinks") or ()) if isinstance(ev, dict)]
    all_tables = [t for t in (reg.get("crossRepoSharedTables") or ()) if isinstance(t, dict)]
    all_perms = [p for p in (reg.get("crossRepoPermLinks") or ()) if isinstance(p, dict)]

    # Exact table mode when target is `db:table:<name>` or matches a known table name in the registry
    known_reg_tables: set[str] = {str(t.get("table") or "").lower() for t in all_tables if t.get("table")}
    for h in all_http:
        known_reg_tables.update(str(tb).lower() for tb in (h.get("writeTables") or ()))
        known_reg_tables.update(str(tb).lower() for tb in (h.get("readTables") or ()))
    is_explicit_table = q.startswith("db:table:")
    table_q = q[len("db:table:"):] if is_explicit_table else q
    exact_table_mode = is_explicit_table or (table_q in known_reg_tables)

    def _vals_match(vals: list[str], needle: str) -> bool:
        return any(needle in v.lower() for v in vals if v)

    if exact_table_mode:
        http_hits = [
            h for h in all_http
            if table_q in {str(tb).lower() for tb in (h.get("writeTables") or ())}
            or table_q in {str(tb).lower() for tb in (h.get("readTables") or ())}
        ]
        table_hits = [t for t in all_tables if str(t.get("table") or "").lower() == table_q]
        grpc_hits = []
        event_hits = []
        perm_hits = []
    else:
        http_hits = []
        for h in all_http:
            fields_h = [
                str(h.get("fromRepo") or ""),
                str(h.get("toRepo") or ""),
                str(h.get("fromFile") or ""),
                str(h.get("toFile") or ""),
                str(h.get("fnName") or ""),
                str(h.get("rawUrl") or ""),
                str(h.get("toEndpoint") or ""),
                str(h.get("toHandler") or ""),
                str(h.get("viaRewrite") or ""),
                *[str(x) for x in (h.get("uiConsumers") or ())],
                *[str(x) for x in (h.get("responseDtos") or ())],
                *[str(x) for x in (h.get("writeTables") or ())],
                *[str(x) for x in (h.get("readTables") or ())],
                *[str(x) for x in (h.get("bypassWriters") or ())],
            ]
            if _vals_match(fields_h, q):
                http_hits.append(h)
        grpc_hits = [
            g for g in all_grpc
            if _vals_match([
                str(g.get("service") or ""),
                str(g.get("clientRepo") or ""),
                str(g.get("serverRepo") or ""),
                str(g.get("clientFile") or ""),
                str(g.get("serverFile") or ""),
            ], q)
        ]
        event_hits = [
            ev for ev in all_events
            if _vals_match([
                str(ev.get("channel") or ""),
                *[str(p.get("repo") or "") for p in (ev.get("publishers") or ()) if isinstance(p, dict)],
                *[str(p.get("file") or "") for p in (ev.get("publishers") or ()) if isinstance(p, dict)],
                *[str(s.get("repo") or "") for s in (ev.get("subscribers") or ()) if isinstance(s, dict)],
                *[str(s.get("file") or "") for s in (ev.get("subscribers") or ()) if isinstance(s, dict)],
            ], q)
        ]
        table_hits = [
            t for t in all_tables
            if _vals_match([
                str(t.get("table") or ""),
                *list((t.get("repos") or {}).keys()),
                *[str(w) for ws in (t.get("repos") or {}).values() for w in (ws or ())],
            ], q)
        ]
        perm_hits = [
            p for p in all_perms
            if _vals_match([
                str(p.get("permissionCode") or ""),
                *[str(x.get("repo") or "") for x in (p.get("frontend") or ()) if isinstance(x, dict)],
                *[str(x.get("file") or "") for x in (p.get("frontend") or ()) if isinstance(x, dict)],
                *[str(x.get("repo") or "") for x in (p.get("backend") or ()) if isinstance(x, dict)],
                *[str(x.get("file") or "") for x in (p.get("backend") or ()) if isinstance(x, dict)],
            ], q)
        ]

    impacted_repos: set[str] = set()
    for h in http_hits:
        impacted_repos.update((h["fromRepo"], h["toRepo"]))
    for g in grpc_hits:
        impacted_repos.update((g["clientRepo"], g["serverRepo"]))
    for ev in event_hits:
        impacted_repos.update(p["repo"] for p in ev.get("publishers", ()))
        impacted_repos.update(s["repo"] for s in ev.get("subscribers", ()))
    for t in table_hits:
        impacted_repos.update((t.get("repos") or {}).keys())
    for p in perm_hits:
        impacted_repos.update(x["repo"] for x in p.get("frontend", ()) if isinstance(x, dict) and x.get("repo"))
        impacted_repos.update(x["repo"] for x in p.get("backend", ()) if isinstance(x, dict) and x.get("repo"))

    blind_spots: list[dict[str, Any]] = []
    ambig_links = [h for h in http_hits if h.get("ambiguousBackends")]
    if ambig_links:
        seen_ambig: set[tuple[str, str]] = set()
        for ah in ambig_links[:5]:
            ak = (str(ah.get("fromRepo") or ""), str(ah.get("rawUrl") or ""))
            if ak in seen_ambig:
                continue
            seen_ambig.add(ak)
            blind_spots.append({
                "kind": "AMBIGUOUS_MULTI_BACKEND_ROUTE",
                "file": f"{ah['fromRepo']}:{ah['fromFile']}",
                "rawUrl": ah["rawUrl"],
                "candidateRepos": ah["ambiguousBackends"],
                "hint": "Multiple backend repos expose this identical path without a gateway targetHint; verify which backend handles this frontend call or add a gatewayRewrite rule.",
            })

    md: list[str] = [
        f"## Multi-Repo Contract Mesh Impact: `{target}` (`{len(impacted_repos)}` repos impacted)",
        "",
        f"- **Impacted Repositories**: {', '.join(f'`{r}`' for r in sorted(impacted_repos)) or 'None'}",
    ]
    if http_hits:
        md.append(f"\n### Cross-Repo HTTP Links ({len(http_hits)})")
        for h in http_hits[:25]:
            rw = f" [via `{h['viaRewrite']}`]" if h.get("viaRewrite") else ""
            ui = f" -> UI: {', '.join(h['uiConsumers'][:2])}" if h.get("uiConsumers") else ""
            amb = f" [AMBIGUOUS: {', '.join(h['ambiguousBackends'])}]" if h.get("ambiguousBackends") else ""
            md.append(f"- `{h['fromRepo']}:{h['fromFile']}` (`{h['rawUrl']}`){rw} -> `{h['toRepo']}:{h['toEndpoint']}` (`{h['toHandler']}`){ui}{amb}")
    if grpc_hits:
        md.append(f"\n### Cross-Repo gRPC Links ({len(grpc_hits)})")
        for g in grpc_hits[:20]:
            md.append(f"- `grpc:{g['service']}`: client `{g['clientRepo']}:{g['clientFile']}` -> server `{g['serverRepo']}:{g['serverFile']}`")
    if event_hits:
        md.append(f"\n### Cross-Repo Event/MQ Links ({len(event_hits)})")
        for ev in event_hits[:20]:
            md.append(f"- `event:{ev['channel']}`: pub={[(p['repo'], p['file']) for p in ev['publishers'][:3]]} -> sub={[(s['repo'], s['file']) for s in ev['subscribers'][:3]]}")
    if table_hits:
        md.append(f"\n### Shared Database Tables Across Repos ({len(table_hits)})")
        for t in table_hits[:20]:
            md.append(f"- `db:table:{t['table']}`: {t['repos']}")
    if blind_spots:
        md.append(f"\n### Blind Spots & Ambiguous Bindings ({len(blind_spots)})")
        for bs in blind_spots:
            md.append(f"- `{bs['kind']}` on `{bs['file']}` (`{bs['rawUrl']}`) -> candidates: {', '.join(bs['candidateRepos'])} — {bs['hint']}")

    out_mesh: dict[str, Any] = {
        "ok": True,
        "schemaVersion": 1,
        "target": target,
        "matchMode": "exact_table" if exact_table_mode else "structured",
        "impactedRepos": sorted(impacted_repos),
        "httpLinks": http_hits,
        "grpcLinks": grpc_hits,
        "eventLinks": event_hits,
        "sharedTables": table_hits,
        "permLinks": perm_hits,
        "markdown": "\n".join(md),
    }
    if blind_spots:
        out_mesh["blindSpots"] = blind_spots
    return out_mesh
