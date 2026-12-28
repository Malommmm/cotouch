"""Shared graph traversal, method-scoped downstream tracing, DTO/FE consumer collectors & affected-test finder."""
from __future__ import annotations

import collections
import re
from pathlib import Path
from typing import Any

from .contracts_common import (
    _MP_SERVICE_READ_METHODS,
    _MP_SERVICE_WRITE_METHODS,
    camel_to_snake,
    is_orm_write_method,
    snake_to_camel,
)
from .query import _GENERIC_MODULE_STEMS

_BYPASS_ROLES = {"job", "listener", "event_consumer", "guard", "interceptor"}


_BE_PERM_RELS = ("CHECKS_PERMISSION", "GUARDS_PERM")


_FE_PERM_RELS = ("GUARDS_UI_PERMISSION", "CHECKS_PERM")


_ALL_PERM_RELS = _BE_PERM_RELS + _FE_PERM_RELS


_CACHE_RELS = ("CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE", "READS_CACHE", "WRITES_CACHE", "EVICTS_CACHE")


_EVENT_SUB_RELS = ("HANDLES_EVENT", "SUBSCRIBES_EVENT")


_ALL_EVENT_RELS = ("PUBLISHES_EVENT",) + _EVENT_SUB_RELS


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


def _test_run_hint(trec: dict[str, Any], sibling_scopes: dict[str, Any] | None = None) -> str:
    f = trec.get("file", "")
    lang = trec.get("lang", "")
    sib_alias = ""
    raw_f = f
    if ":" in f and not Path(f).drive:
        sib_alias, raw_f = f.split(":", 1)
        src_base = str(((sibling_scopes or {}).get(sib_alias) or {}).get("srcBase") or "").strip("/")
        if src_base and not raw_f.startswith(src_base + "/"):
            raw_f = f"{src_base}/{raw_f}"
    if lang == "java":
        cmd = f"mvn test -Dtest={trec.get('testName') or Path(raw_f).stem}"
    elif lang == "python":
        cmd = f"pytest {raw_f}"
    elif lang == "ts":
        cmd = f"npx vitest run {raw_f}"
    elif lang == "go":
        parent = Path(raw_f).parent.as_posix()
        cmd = f"go test ./{parent}/..." if parent and parent != "." else "go test ./..."
    else:
        cmd = raw_f
    return f"[{sib_alias}] {cmd}" if sib_alias else cmd


def find_affected_tests(
    cg: dict[str, Any],
    seed_entities: list[str],
    seed_files: set[str],
    hop1_entities: list[str] | set[str] = (),
    touched_tables: list[str] | set[str] = (),
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Identify test files that exercise the edited target(s), their direct interfaces/callers, or touched DB tables."""
    test_idx = cg.get("testIndex") or []
    if not test_idx or (not seed_entities and not seed_files):
        return []
    nodes = cg.get("nodes") or {}
    sib_scopes = cg.get("siblingScopes") or {}

    def _stem_variants(ent: str, fpath: str) -> set[str]:
        out: set[str] = set()
        if fpath:
            raw_f = fpath.split(":", 1)[1] if (":" in fpath and not Path(fpath).drive) else fpath
            st = Path(raw_f).stem
            if st and st.lower() not in _GENERIC_MODULE_STEMS:
                out.add(st)
                if st.endswith("Impl") and len(st) > 6:
                    out.add(st[:-4])
        if ent:
            if ent.startswith("be:class:"):
                short = ent[len("be:class:"):].rsplit(".", 1)[-1]
            else:
                short = ent.rsplit(":", 1)[-1].rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if short and len(short) >= 3 and short.lower() not in _GENERIC_MODULE_STEMS:
                out.add(short)
                if short.endswith("Impl") and len(short) > 6:
                    out.add(short[:-4])
        return {x for x in out if len(x) >= 3 and x.lower() not in _GENERIC_MODULE_STEMS}

    primary_stems: set[str] = set()
    for s in seed_entities:
        primary_stems.update(_stem_variants(s, (nodes.get(s) or {}).get("file", "")))
    for sf in seed_files:
        primary_stems.update(_stem_variants("", sf))
    primary_low = {x.lower() for x in primary_stems}

    hop1_stems: set[str] = set()
    for h in hop1_entities:
        if h in seed_entities:
            continue
        hop1_stems.update(_stem_variants(h, (nodes.get(h) or {}).get("file", "")))
    hop1_stems -= primary_stems
    hop1_low = {x.lower() for x in hop1_stems}
    tbl_low = {t.lower() for t in touched_tables if t and len(t) >= 3}

    scored: list[tuple[int, str, dict[str, Any]]] = []
    for trec in test_idx:
        tf = trec.get("file", "")
        if not tf or tf in seed_files:
            continue
        tstem = (trec.get("targetStem") or "").strip()
        tstem_low = tstem.lower()
        refs = trec.get("refs") or []
        refs_low = {r.lower(): r for r in refs if r.lower() not in _GENERIC_MODULE_STEMS}
        sql_low = set(trec.get("sqlTokens") or ())

        score = 0
        conf = "INFERRED"
        reasons: list[str] = []

        if tstem_low and tstem_low not in _GENERIC_MODULE_STEMS:
            if tstem_low in primary_low:
                score += 100
                conf = "EXACT"
                reasons.append(f"naming match for `{tstem}`")
            elif len(tstem_low) >= 6 and any(
                (p.startswith(tstem_low) or tstem_low.startswith(p))
                for p in primary_low
                if len(p) >= 6
            ):
                score += 45
                reasons.append(f"prefix naming match for `{tstem}`")

        direct_hits = sorted({refs_low[p] for p in primary_low if p in refs_low})
        if direct_hits:
            score += 70 + min(20, 5 * len(direct_hits))
            conf = "EXACT"
            reasons.append(f"references {', '.join(f'`{h}`' for h in direct_hits[:3])}")

        hop1_hits = sorted({refs_low[h] for h in hop1_low if h in refs_low})
        if hop1_hits:
            score += 30 + min(15, 5 * len(hop1_hits))
            reasons.append(f"exercises coupled {', '.join(f'`{h}`' for h in hop1_hits[:2])}")

        tbl_hits = sorted(tbl_low & sql_low)
        if tbl_hits:
            score += 20
            reasons.append(f"touches table `{tbl_hits[0]}`")

        if score > 0:
            scored.append((score, tf, {
                "file": tf,
                "lang": trec.get("lang", "other"),
                "confidence": conf,
                "reasons": reasons[:3],
                "runHint": _test_run_hint(trec, sibling_scopes=sib_scopes),
            }))

    scored.sort(key=lambda x: (-x[0], x[1]))
    return [x[2] for x in scored[:limit]]

