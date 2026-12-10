"""`brief`: one-shot, token-compact anti-omission briefing for AI coding agents (works in Zero-Doc & Full modes)."""
from __future__ import annotations

import collections
import itertools
import re
from pathlib import Path
from typing import Any

from .common import git_changed, git_head, git_untracked
from .evo import load_or_build_evo_index, rank_evo_partners
from .query import (
    _match_code_seeds,
    build_traversal_index,
    code_neighbors,
    is_generated_boilerplate,
    load_graph,
    rank_coupled_files,
    resolve_code_target,
    run_query,
    run_writers_query,
)
from .triage import triage
from .watermark import reverse_index


MAX_PINNED_BYPASS = 3
_FRAMEWORK_BASE_IFACE_RE = re.compile(
    r"^(?:I?Base[A-Z]\w*|MpjBase\w*|MPJBase\w*|IService|ServiceImpl|JpaRepository|CrudRepository|"
    r"PagingAndSortingRepository|MongoRepository|Serializable|Comparable|Cloneable)$"
)


def _fold_touchpoint_sibling_impls(
    items: list[dict[str, Any]],
    impl_to_ifaces: dict[str, list[str]],
    nodes_meta: dict[str, Any],
    seed_files: set[str],
    min_group: int = 3,
) -> list[dict[str, Any]]:
    """Collapse >=min_group sibling strategy/service implementations of the same domain interface into 1 summary touchpoint."""
    by_iface: dict[str, list[int]] = {}
    for idx, it in enumerate(items):
        if it.get("hop") == 0 or it.get("role") in ("mapper", "mapper_xml", "entity", "vo", "enum", "constants"):
            continue
        for iface in impl_to_ifaces.get(it.get("entity", ""), ()):
            iname = iface.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            if not _FRAMEWORK_BASE_IFACE_RE.match(iname):
                by_iface.setdefault(iface, []).append(idx)

    folded_idxs: set[int] = set()
    rep_at: dict[int, dict[str, Any]] = {}
    for iface, idxs in sorted(by_iface.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        active = [i for i in idxs if i not in folded_idxs]
        if len(active) < min_group:
            continue
        imeta = nodes_meta.get(iface) or {}
        ifile = imeta.get("file", "") or items[active[0]].get("file", "")
        if not ifile or ifile in seed_files:
            continue
        members = [items[i] for i in active]
        sample = ", ".join(_pretty_entity_name(m["entity"]) for m in members[:3])
        extra = f", +{len(members) - 3} more" if len(members) > 3 else ""
        base_rs = [r for r in (members[0].get("reasons") or []) if not r.startswith("modified together")]
        fold_lbl = f"{len(members)} implementations ({sample}{extra})"
        rep_at[active[0]] = {
            **members[0],
            "entity": iface,
            "file": ifile,
            "role": imeta.get("role", members[0].get("role", "service")),
            "foldedCount": len(members),
            "foldedFiles": [m["file"] for m in members if m.get("file")],
            "reasons": ([base_rs[0], fold_lbl] if base_rs else [fold_lbl]),
        }
        folded_idxs.update(active)

    out: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for idx, it in enumerate(items):
        cand = rep_at[idx] if idx in rep_at else (None if idx in folded_idxs else it)
        if cand is None:
            continue
        fk = cand.get("file", "")
        if fk and fk in seen_files:
            continue
        if fk:
            seen_files.add(fk)
        out.append(cand)
    return out


def compose_delivered_brief_tiers(
    ranked_bundle: dict[str, Any],
    seed_entities: list[str],
    seed_files: set[str],
    t_idx: dict[str, Any],
    cg: dict[str, Any],
    table_writers: list[dict[str, Any]],
    store_writers: list[dict[str, Any]],
    base_ranked_files: list[str] | None = None,
    must_limit: int = 10,
    extended_limit: int = 20,
    max_pinned_bypasses: int = MAX_PINNED_BYPASS,
    impl_to_ifaces: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Produce the exact post-pinning, post-folding Must-Check & Extended lists delivered by `cotouch brief`."""
    nodes_meta = cg.get("nodes", {})
    if impl_to_ifaces is None:
        impl_to_ifaces = {}
        for edge in cg.get("edges", []):
            if edge["relation"] == "IMPLEMENTS":
                impl_to_ifaces.setdefault(edge["source"], []).append(edge["target"])

    raw_must = [dict(x) for x in ranked_bundle.get("mustCheck", [])]
    coupled_must: dict[str, dict[str, Any]] = {}
    coupled_ext: dict[str, dict[str, Any]] = {}
    for item in _fold_touchpoint_sibling_impls(raw_must, impl_to_ifaces, nodes_meta, seed_files):
        coupled_must.setdefault(item["file"], item)
    folded_slots_freed = max(0, len(raw_must) - len(coupled_must))
    for item in _fold_touchpoint_sibling_impls([dict(x) for x in ranked_bundle.get("extended", [])], impl_to_ifaces, nodes_meta, seed_files):
        if item["file"] not in coupled_must:
            coupled_ext.setdefault(item["file"], item)

    seed_family = set(seed_entities)
    for s in seed_entities:
        for p_ent, _ in (t_idx.get("partners") or {}).get(s, ()):
            seed_family.add(p_ent)
    is_fe_only_seed = bool(seed_entities) and all(
        s.startswith(("fe:", "route:", "be:ts:")) and (nodes_meta.get(s) or {}).get("role") in ("fe_view", "fe_api", "fe_route", "fe_store", "fe_module")
        for s in seed_entities
    )
    if is_fe_only_seed:
        for item in itertools.chain(coupled_must.values(), coupled_ext.values()):
            ent_i = item.get("entity", "")
            if (nodes_meta.get(ent_i) or {}).get("role") in ("controller", "service", "entity", "vo"):
                seed_family.add(ent_i)
                tbl_i = (nodes_meta.get(ent_i) or {}).get("table")
                if tbl_i:
                    seed_family.add(f"db:table:{tbl_i}")

    bypass_by_file: dict[str, dict[str, Any]] = {}
    cowriter_by_file: dict[str, list[str]] = {}
    seed_owned_table_writers: list[dict[str, Any]] = []

    for w in table_writers:
        if not w.get("found"):
            continue
        w_ents = (
            {x["entity"] for x in w.get("normalWriters", [])}
            | {x["entity"] for x in w.get("bypassAndAsyncWriters", [])}
            | set(w.get("mappedEntities", []))
            | {x["xml"] for x in w.get("xmlWriteChannels", [])}
        )
        tbl_names = w.get("tables", [])
        if not tbl_names or not ((seed_family & w_ents) or any(f"db:table:{t}" in seed_family for t in tbl_names)):
            continue
        seed_owned_table_writers.append(w)
        t_lbl = tbl_names[0]
        for bw in w.get("bypassAndAsyncWriters", []):
            bf = bw.get("file", "")
            if not bf or bf in seed_files or bw["entity"] in seed_family:
                continue
            chan = bw.get("channel", "")
            bkind = bw.get("bypassKind", "async_or_job")
            calls_seed = chan.startswith("CALLS_WRITE_SERVICE -> ") and chan.split("->", 1)[1].strip() in seed_family
            is_direct_table = not chan.startswith("CALLS_WRITE_SERVICE")
            # Confidence order: 1 = @Scheduled/MQ/Listener (direct SQL/repo OR calling seed directly),
            # 2 = Back-office direct bypass writer, 3 = Indirect @Scheduled/Listener via another peer service.
            if bkind == "async_or_job" and (is_direct_table or calls_seed):
                conf_tier = 1
            elif bkind == "backoffice_direct":
                conf_tier = 2
            else:
                conf_tier = 3
            entry = bypass_by_file.setdefault(bf, {
                "entity": bw["entity"],
                "file": bf,
                "role": bw.get("role", "job"),
                "hop": 2,
                "via": "BYPASS_WRITER",
                "rrfScore": 0.99,
                "confidenceTier": conf_tier,
                "tables": [],
            })
            entry["confidenceTier"] = min(entry["confidenceTier"], conf_tier)
            if t_lbl not in entry["tables"]:
                entry["tables"].append(t_lbl)
        for nw in w.get("normalWriters", []):
            nf = nw.get("file", "")
            if nf and nf not in seed_files and nw["entity"] not in seed_family:
                lst = cowriter_by_file.setdefault(nf, [])
                if t_lbl not in lst:
                    lst.append(t_lbl)

    seed_owned_store_writers: list[dict[str, Any]] = []
    for sw in store_writers:
        if not sw.get("found"):
            continue
        sw_ents = (
            {x["entity"] for x in sw.get("normalWriters", [])}
            | {x["entity"] for x in sw.get("bypassAndAsyncWriters", [])}
            | set(sw.get("storeDefinitions", []))
        )
        st_names = sw.get("stores", [])
        if not st_names or not ((seed_family & sw_ents) or any(f"state:store:{s}" in st_names and f"state:store:{s}" in seed_family for s in st_names)):
            continue
        seed_owned_store_writers.append(sw)
        s_lbl = st_names[0]
        for bw in sw.get("bypassAndAsyncWriters", []):
            bf = bw.get("file", "")
            if not bf or bf in seed_files or bw["entity"] in seed_family:
                continue
            entry = bypass_by_file.setdefault(bf, {
                "entity": bw["entity"],
                "file": bf,
                "role": bw.get("role", "frontend"),
                "hop": 2,
                "via": "BYPASS_STORE_WRITER",
                "rrfScore": 0.99,
                "confidenceTier": 1,
                "stores": [],
            })
            entry.setdefault("stores", [])
            if s_lbl not in entry["stores"]:
                entry["stores"].append(s_lbl)

    # Enrich items with accurate true-bypass vs peer-co-writer labels
    for pool in (coupled_must, coupled_ext):
        for f_key, item in pool.items():
            if f_key in bypass_by_file:
                bp = bypass_by_file[f_key]
                if bp.get("tables"):
                    tag = f"bypass writer of same table: {', '.join(bp['tables'][:3])}"
                else:
                    tag = f"bypass mutator of same store: {', '.join(bp.get('stores', [])[:2])}"
                item["reasons"] = [tag] + [r for r in item.get("reasons", []) if not r.startswith(("bypass ", "writes same table:", "peer writer "))]
            elif f_key in cowriter_by_file:
                role = item.get("role", "")
                prefix = "writes same table" if role in ("mapper", "mapper_xml") else "peer writer of same table"
                tag = f"{prefix}: {', '.join(cowriter_by_file[f_key][:3])}"
                if not any(r.startswith(("writes same table:", "peer writer of same table:", "bypass writer of same table:")) for r in item.get("reasons", [])):
                    item["reasons"] = [tag] + list(item.get("reasons", []))

    # Rank true bypasses by confidence tier & existing neighborhood presence, capped strictly at max_pinned_bypasses (default 3)
    sorted_bypasses = sorted(
        bypass_by_file.items(),
        key=lambda kv: (
            kv[1].get("confidenceTier", 3),
            0 if kv[0] in coupled_must else (1 if kv[0] in coupled_ext else 2),
            kv[0],
        ),
    )
    pinned_bypasses = sorted_bypasses[:max_pinned_bypasses]
    overflow_bypasses = sorted_bypasses[max_pinned_bypasses:]

    pinned_must: dict[str, dict[str, Any]] = {}
    for f_key, item in list(coupled_must.items()):
        if item.get("hop") == 0:
            pinned_must[f_key] = coupled_must.pop(f_key)

    for bf, bp in pinned_bypasses:
        existing = coupled_must.pop(bf, None) or coupled_ext.pop(bf, None)
        if existing is not None:
            pinned_must[bf] = existing
        else:
            why = (
                [f"bypass writer of same table: {', '.join(bp['tables'][:3])}"]
                if bp.get("tables")
                else [f"bypass mutator of same store: {', '.join(bp.get('stores', [])[:2])}"]
            )
            pinned_must[bf] = {
                "entity": bp["entity"],
                "file": bf,
                "role": bp["role"],
                "hop": bp["hop"],
                "via": bp["via"],
                "rrfScore": bp["rrfScore"],
                "reasons": why,
            }

    for f_key, item in coupled_must.items():
        if len(pinned_must) < must_limit:
            pinned_must[f_key] = item
        else:
            coupled_ext = {f_key: item, **coupled_ext}

    # Refill Must-Check only for slots freed by sibling implementation folding, and never promote generated boilerplate
    if folded_slots_freed > 0:
        refilled = 0
        for f_key, item in list(coupled_ext.items()):
            if len(pinned_must) >= must_limit or refilled >= folded_slots_freed:
                break
            if is_generated_boilerplate(f_key):
                continue
            pinned_must[f_key] = coupled_ext.pop(f_key)
            refilled += 1

    for bf, bp in overflow_bypasses:
        if bf not in pinned_must and bf not in coupled_ext:
            why = (
                [f"bypass writer of same table: {', '.join(bp['tables'][:3])}"]
                if bp.get("tables")
                else [f"bypass mutator of same store: {', '.join(bp.get('stores', [])[:2])}"]
            )
            coupled_ext[bf] = {
                "entity": bp["entity"],
                "file": bf,
                "role": bp["role"],
                "hop": bp["hop"],
                "via": bp["via"],
                "rrfScore": bp["rrfScore"],
                "reasons": why,
            }

    must_list = list(pinned_must.values())[:must_limit]
    ext_list = list(coupled_ext.values())[:extended_limit]

    delivered_files: list[str] = []
    seen_df: set[str] = set(seed_files)
    for it in must_list + ext_list:
        fk = it.get("file", "")
        if fk and fk not in seen_df:
            seen_df.add(fk)
            delivered_files.append(fk)
    for fk in (base_ranked_files or []):
        if fk and fk not in seen_df:
            seen_df.add(fk)
            delivered_files.append(fk)

    active_tws = seed_owned_table_writers if seed_owned_table_writers else [w for w in table_writers if w.get("found")]
    active_sws = seed_owned_store_writers if seed_owned_store_writers else [w for w in store_writers if w.get("found")]
    return {
        "mustCheck": must_list,
        "extended": ext_list,
        "deliveredRankedFiles": delivered_files,
        "tableWriteChannels": active_tws,
        "storeWriteChannels": active_sws,
    }


def _default_diff_targets(root: Path, prof: dict[str, Any], graph_dir: Path, sib: dict[str, dict[str, Any]]) -> list[str]:
    if (graph_dir / "_meta/graph-state.json").is_file():
        tr = triage(root, prof, graph_dir, sib, files=None)
        files = [r["file"] for r in tr.get("files", []) if not r["file"].endswith(" files)")]
        if files:
            return files
    head, _ = git_head(root)
    changed = (git_changed(root, head) or []) if head else []
    out = sorted({r for r in changed + git_untracked(root) if (root / r).is_file()})
    return out


def _collect_brief_invisible_channels(
    cg: dict[str, Any],
    seed_entities: list[str],
    active_symbol: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    nodes = cg.get("nodes") or {}
    edges = cg.get("edges") or []
    seed_set = set(seed_entities)
    allowed_keys: set[str] | None = None
    if active_symbol:
        ak: set[str] = set()
        for s in seed_entities:
            fc = (nodes.get(s) or {}).get("functionCalls") or {}
            ak.update(fc.get(active_symbol) or ())
        if ak:
            allowed_keys = ak

    touched_virt: set[str] = set()
    for e in edges:
        if e["source"] in seed_set and e["target"].startswith(("event:", "cache:", "lock:", "perm:", "config:")):
            v = e["target"]
            ckey = (nodes.get(v) or {}).get("channelKey") or v.split(":", 1)[-1]
            if allowed_keys is not None and ckey not in allowed_keys:
                continue
            touched_virt.add(v)

    if not touched_virt:
        return {"events": [], "caches": [], "locks": [], "permissions": [], "configs": []}

    by_virt: dict[str, list[dict[str, Any]]] = {}
    for e in edges:
        if e["target"] in touched_virt:
            by_virt.setdefault(e["target"], []).append(e)

    ev_rows: list[dict[str, Any]] = []
    ck_rows: list[dict[str, Any]] = []
    lk_rows: list[dict[str, Any]] = []
    pm_rows: list[dict[str, Any]] = []
    cf_rows: list[dict[str, Any]] = []
    for vid in sorted(touched_virt):
        vmeta = nodes.get(vid) or {}
        key = vmeta.get("channelKey") or vid.split(":", 1)[-1]
        ves = by_virt.get(vid, [])
        if vid.startswith("event:"):
            pubs = sorted({e["source"] for e in ves if e["relation"] == "PUBLISHES_EVENT"})
            subs = sorted({e["source"] for e in ves if e["relation"] == "HANDLES_EVENT"})
            ev_rows.append({"channel": vid, "kind": vmeta.get("channelKind", "event"), "key": key, "publishers": pubs, "consumers": subs})
        elif vid.startswith("cache:"):
            readers = sorted({e["source"] for e in ves if e["relation"] == "CACHES_KEY"})
            evictors = sorted({e["source"] for e in ves if e["relation"] == "EVICTS_KEY"})
            ck_rows.append({"channel": vid, "key": key, "readers": readers, "evictors": evictors})
        elif vid.startswith("lock:"):
            holders = sorted({e["source"] for e in ves if e["relation"] == "LOCKS_KEY"})
            lk_rows.append({"channel": vid, "key": key, "holders": holders})
        elif vid.startswith("perm:"):
            checkers = sorted({e["source"] for e in ves if e["relation"] == "CHECKS_PERMISSION"})
            guards = sorted({e["source"] for e in ves if e["relation"] == "GUARDS_UI_PERMISSION"})
            if len(checkers) + len(guards) >= 2 or (checkers and guards):
                pm_rows.append({"channel": vid, "key": key, "backendCheckers": checkers, "frontendGuards": guards})
        elif vid.startswith("config:"):
            readers_c = sorted({e["source"] for e in ves if e["relation"] == "READS_CONFIG"})
            if len(readers_c) >= 2:
                cf_rows.append({"channel": vid, "key": key, "readers": readers_c})
    return {
        "events": ev_rows[:6],
        "caches": ck_rows[:6],
        "locks": lk_rows[:6],
        "permissions": pm_rows[:6],
        "configs": cf_rows[:6],
    }


def _collect_upstream_entrypoints(
    cg: dict[str, Any],
    seed_entities: list[str],
    active_symbol: str | None = None,
) -> list[dict[str, Any]]:
    """Trace 1-2 hops upstream from target entities/methods to surface HTTP endpoints, UI routes, MQ consumers & cron jobs."""
    if not seed_entities:
        return []
    nodes = cg.get("nodes") or {}
    edges = cg.get("edges") or []
    out_edges: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    in_edges: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in edges:
        out_edges[e["source"]].append(e)
        in_edges[e["target"]].append(e)

    # Expand seeds with any directly implemented interfaces (Spring controllers/jobs usually inject the interface)
    seed_targets: set[str] = set(seed_entities)
    for s in seed_entities:
        for oe in out_edges.get(s, ()):
            if oe["relation"] == "IMPLEMENTS":
                seed_targets.add(oe["target"])

    call_rels = {"DEPENDS_ON", "CALLS_REPO", "CALLS_REPO_WRITE", "USES_CONVERT", "MANAGES_ENTITY"}
    reached: list[str] = []
    seen_u: set[str] = set()
    for s in seed_entities:
        if s not in seen_u:
            seen_u.add(s)
            reached.append(s)

    hop1: list[str] = []
    for tgt in sorted(seed_targets):
        for ie in in_edges.get(tgt, ()):
            if ie["relation"] not in call_rels:
                continue
            src = ie["source"]
            if src in seen_u:
                continue
            syms = ie.get("symbols") or []
            # When slicing a single method, prefer callers whose extracted call symbols match `active_symbol`
            if active_symbol and syms:
                stem_only = [x for x in syms if x and not x[0].isupper()]
                if stem_only and active_symbol not in stem_only:
                    continue
            seen_u.add(src)
            hop1.append(src)
            reached.append(src)

    # Expand Hop-1 interfaces + 1 more hop upstream to reach Controller / Job / Listener / View layers
    hop1_expanded = set(hop1)
    for h in hop1:
        for oe in out_edges.get(h, ()):
            if oe["relation"] == "IMPLEMENTS":
                hop1_expanded.add(oe["target"])
    for tgt in sorted(hop1_expanded):
        for ie in in_edges.get(tgt, ()):
            if ie["relation"] in call_rels and ie["source"] not in seen_u:
                seen_u.add(ie["source"])
                reached.append(ie["source"])

    entries: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for u in reached:
        umeta = nodes.get(u) or {}
        ufile = umeta.get("file", "")
        # 1. HTTP endpoints handled by `u` (method-scoped when `active_symbol` and `functionCalls` are present)
        active_ctrl_handlers: set[str] | None = None
        if active_symbol and u not in seed_entities:
            fcalls = umeta.get("functionCalls") or {}
            if fcalls:
                matched_hdls = {m_nm for m_nm, callees in fcalls.items() if active_symbol in (callees or ())}
                if matched_hdls:
                    active_ctrl_handlers = matched_hdls
        elif active_symbol and u in seed_entities:
            active_ctrl_handlers = {active_symbol}
        for ie in in_edges.get(u, ()):
            if ie["relation"] == "HANDLED_BY" and ie["source"].startswith("api:"):
                ep_syms = ie.get("symbols") or []
                if active_ctrl_handlers is not None and ep_syms and not (set(ep_syms) & active_ctrl_handlers):
                    continue
                ep = ie["source"][4:]
                # If slicing a specific controller method or service method, cap noise per controller
                fe_callers = sorted({
                    _pretty_entity_name(ce["source"])
                    for ce in in_edges.get(ie["source"], ())
                    if ce["relation"] == "CALLS_HTTP"
                })
                key = ("http", ep)
                if key not in seen_keys:
                    seen_keys.add(key)
                    entries.append({
                        "kind": "http",
                        "trigger": ep,
                        "handler": u,
                        "file": ufile,
                        "frontendCallers": fe_callers[:3],
                    })
        # 2. Event/MQ consumers or @Scheduled jobs reaching target
        ev_trigs = [
            (nodes.get(oe["target"]) or {}).get("channelKey") or oe["target"].split(":", 2)[-1]
            for oe in out_edges.get(u, ())
            if oe["relation"] == "HANDLES_EVENT" and oe["target"].startswith("event:")
        ]
        if ev_trigs:
            for evk in sorted(set(ev_trigs))[:2]:
                key = ("event", f"{u}:{evk}")
                if key not in seen_keys:
                    seen_keys.add(key)
                    entries.append({"kind": "event_consumer", "trigger": evk, "handler": u, "file": ufile})
        elif umeta.get("role") == "job" and u not in seed_entities:
            key = ("job", u)
            if key not in seen_keys:
                seen_keys.add(key)
                entries.append({"kind": "scheduled_or_job", "trigger": "@Scheduled/Job", "handler": u, "file": ufile})
        # 3. Frontend declarative routes rendering view `u`
        for ie in in_edges.get(u, ()):
            if ie["relation"] == "RENDERS_VIEW" and ie["source"].startswith("fe:route:"):
                rpath = ie["source"][9:]
                key = ("fe_route", rpath)
                if key not in seen_keys:
                    seen_keys.add(key)
                    entries.append({"kind": "fe_route", "trigger": rpath, "handler": u, "file": ufile})
        if len(entries) >= 8:
            break
    return entries[:6]


def build_brief(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    targets: list[str],
    cg: dict[str, Any],
    use_diff: bool = False,
    depth: int = 2,
) -> dict[str, Any]:
    resolved_targets = list(targets)
    diff_files: list[str] = []
    if use_diff or not resolved_targets:
        diff_files = _default_diff_targets(root, prof, graph_dir, sib)
        for df in diff_files:
            if df not in resolved_targets:
                resolved_targets.append(df)

    def _strip_target_locator(t: str) -> str:
        base = t.partition("#")[0] if "#" in t else t
        m_ln = re.match(r"^(.+):(\d+)(?:-\d+)?$", base)
        if m_ln and not re.match(r"^[A-Za-z]$", m_ln.group(1)):
            base = m_ln.group(1)
        return base

    file_candidates = [
        _strip_target_locator(t) for t in resolved_targets if (root / _strip_target_locator(t)).is_file()
    ] or diff_files
    tr = triage(root, prof, graph_dir, sib, files=file_candidates) if file_candidates else {
        "tier": "T1", "fileCount": 0, "impactedNodes": [], "inferredImpactNodes": [], "requiredActions": [], "files": [],
    }

    idx = reverse_index(graph_dir, prof)
    g = load_graph(graph_dir, prof)
    has_docs = any(k != "README.md" for k in g["nodes"])

    touched_tables: set[str] = set()
    touched_stores: set[str] = set()
    doc_hits: dict[str, dict[str, Any]] = {}

    t_idx = build_traversal_index(cg)
    nodes_meta = cg.get("nodes", {})
    all_ents = sorted(set(t_idx["adj"]) | set(nodes_meta))
    evo_idx = load_or_build_evo_index(root)

    all_matched_seeds: list[str] = []
    all_seed_files: set[str] = {Path(fc).as_posix() for fc in file_candidates}
    matched_sym_first: str | None = None
    method_slices: list[dict[str, Any]] = []
    seed_methods_map: dict[str, tuple[str, tuple[int, int] | None]] = {}

    for tgt in resolved_targets[:12]:
        res_t = resolve_code_target(tgt, all_ents, nodes_meta, root=root)
        for sf in res_t["files"]:
            all_seed_files.add(sf)
        for s in res_t["seeds"]:
            if s not in all_matched_seeds:
                all_matched_seeds.append(s)
        if res_t["symbol"]:
            if matched_sym_first is None:
                matched_sym_first = res_t["symbol"]
            for sf in res_t["files"]:
                seed_methods_map[sf] = (res_t["symbol"], res_t["span"])
            method_slices.append({
                "target": tgt,
                "entity": res_t["seeds"][0] if res_t["seeds"] else tgt,
                "method": res_t["symbol"],
                "span": list(res_t["span"]) if res_t["span"] else None,
                "file": res_t["files"][0] if res_t["files"] else "",
            })

        base_clean = _strip_target_locator(tgt)
        is_path_tgt = ("/" in base_clean or "\\" in base_clean) and (root / base_clean).is_file()
        term = Path(base_clean).stem if is_path_tgt else base_clean
        if len(term.strip()) >= 3:
            qres = run_query(graph_dir, prof, impact=term, code_graph=cg, depth=depth)
            for dn in qres.get("docNodes", []):
                doc_hits.setdefault(dn["node"], dn)

    active_sym = matched_sym_first if len(resolved_targets) == 1 else None
    evo_partners = rank_evo_partners(
        evo_idx,
        sorted(all_seed_files),
        existing_only_root=root,
        root=root,
        seed_methods=seed_methods_map if active_sym else None,
    )
    ranked_bundle = rank_coupled_files(
        t_idx,
        all_matched_seeds,
        seed_files=all_seed_files,
        evo_partners=evo_partners,
        target_symbol=active_sym,
        must_limit=10,
        extended_limit=20,
    )
    touched_tables.update(ranked_bundle["touchedTables"])
    touched_stores.update(ranked_bundle["touchedStores"])
    if active_sym:
        # Scope table channels precisely to tables touched by the sliced method when methodWriteTables is available
        has_scoped_mw = False
        for s in all_matched_seeds:
            mwt = (nodes_meta.get(s) or {}).get("methodWriteTables")
            if mwt is not None:
                has_scoped_mw = True
                touched_tables.update(mwt.get(active_sym, ()))
        if not has_scoped_mw:
            seed_and_hop1 = set(all_matched_seeds) | {
                item["entity"] for item in ranked_bundle["mustCheck"] if item.get("hop", 9) <= 1
            }
            for edge in cg.get("edges", []):
                if edge["source"] in seed_and_hop1:
                    if edge["target"].startswith("db:table:"):
                        touched_tables.add(edge["target"][9:])
                    elif edge["target"].startswith("state:store:"):
                        touched_stores.add(edge["target"][12:])
    else:
        seed_and_hop1 = set(all_matched_seeds) | {
            item["entity"] for item in ranked_bundle["mustCheck"] if item.get("hop", 9) <= 1
        }
        if all_matched_seeds and all(
            (nodes_meta.get(s) or {}).get("role") in ("fe_view", "fe_api", "fe_route", "fe_store", "fe_module")
            for s in all_matched_seeds
        ):
            for item in list(ranked_bundle["mustCheck"]) + list(ranked_bundle["extended"]):
                ent_i = item.get("entity", "")
                if (nodes_meta.get(ent_i) or {}).get("role") in ("entity", "controller", "service", "vo"):
                    seed_and_hop1.add(ent_i)
                    # Also include superclasses of HTTP-bridged response DTOs (e.g. OmsOrderDetail -> OmsOrder -> oms_order)
                    for oe in cg.get("edges", []):
                        if oe["source"] == ent_i and oe["relation"] in ("IMPLEMENTS", "USES_ENTITY"):
                            seed_and_hop1.add(oe["target"])
        for edge in cg.get("edges", []):
            if edge["source"] in seed_and_hop1:
                if edge["target"].startswith("db:table:"):
                    touched_tables.add(edge["target"][9:])
                elif edge["target"].startswith("state:store:"):
                    touched_stores.add(edge["target"][12:])

    invisible_channels = _collect_brief_invisible_channels(cg, all_matched_seeds, active_symbol=active_sym)
    upstream_entrypoints = _collect_upstream_entrypoints(cg, all_matched_seeds, active_symbol=active_sym)

    table_writers = [run_writers_query(graph_dir, prof, f"db:table:{t}", cg) for t in sorted(touched_tables)[:6]]
    store_writers = [run_writers_query(graph_dir, prof, f"state:store:{s}", cg) for s in sorted(touched_stores)[:6]]

    delivered = compose_delivered_brief_tiers(
        ranked_bundle=ranked_bundle,
        seed_entities=all_matched_seeds,
        seed_files=all_seed_files,
        t_idx=t_idx,
        cg=cg,
        table_writers=table_writers,
        store_writers=store_writers,
        base_ranked_files=ranked_bundle.get("hybridRankedFiles") or ranked_bundle.get("staticRankedFiles"),
        must_limit=10,
        extended_limit=20,
        max_pinned_bypasses=MAX_PINNED_BYPASS,
    )

    rules: list[dict[str, Any]] = []
    radars: list[tuple[str, str]] = []
    tla_specs: set[str] = set()
    for nrel, dn in sorted(doc_hits.items()):
        ninfo = g["nodes"].get(nrel, {})
        for rrow in ninfo.get("rules", []):
            rules.append({"node": nrel, **rrow})
        for rln in dn.get("blastRadiusRadar", [])[:10]:
            radars.append((nrel, rln))
        tla_specs.update(dn.get("tlaSpecs", []))

    must_list = delivered["mustCheck"]
    ext_list = delivered["extended"]
    data = {
        "schemaVersion": 1,
        "ok": True,
        "mode": "full-graph" if has_docs else "zero-doc",
        "targets": resolved_targets,
        "methodSlices": method_slices,
        "tier": tr["tier"],
        "triageFiles": tr.get("files", []),
        "sweepMode": ranked_bundle["sweepMode"],
        "evolutionaryHistory": {
            "available": bool(evo_idx.get("available", False)),
            "commitsParsed": int(evo_idx.get("commitsParsed", 0)),
        },
        "mustCheckTouchpoints": must_list,
        "extendedTouchpoints": ext_list,
        "coupledTouchpoints": (must_list + ext_list)[:30],
        "tableWriteChannels": delivered["tableWriteChannels"],
        "storeWriteChannels": delivered["storeWriteChannels"],
        "invisibleChannels": invisible_channels,
        "upstreamEntrypoints": upstream_entrypoints,
        "docNodes": list(doc_hits.values())[:8],
        "rules": rules[:15],
        "tlaSpecs": sorted(tla_specs),
        "radarItems": [{"node": n, "line": ln} for n, ln in radars[:15]],
    }
    data["markdown"] = render_brief_markdown(data)
    return data


def _pretty_entity_name(ent: str) -> str:
    for pfx in ("be:class:", "be:py:", "be:ts:", "be:go:", "be:xml:"):
        if ent.startswith(pfx):
            tail = ent[len(pfx):]
            return Path(tail).name if "/" in tail else tail
    if ent.startswith("fe:"):
        parts = ent.split(":", 2)
        return f"{parts[1]}:{Path(parts[2]).name}" if len(parts) == 3 else ent
    return ent


def _format_writer_chip(x: dict[str, Any]) -> str:
    fc = int(x.get("foldedCount") or 0)
    if fc >= 3:
        iname = _pretty_entity_name(x["entity"])
        via = _pretty_entity_name(x.get("viaTarget", "")) if x.get("viaTarget") else ""
        via_sfx = f" via `{via}`" if via else ""
        return f"`{fc} {iname} impls`{via_sfx}"
    return f"`{_pretty_entity_name(x['entity'])}`"


def render_brief_markdown(d: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# cotouch Guardrail Brief ({d['mode']} | Tier: {d['tier']})",
        f"- **Targets**: {', '.join(f'`{t}`' for t in d['targets']) or '_(working tree clean)_'}",
    ]
    if d.get("methodSlices"):
        s_chips = []
        for ms in d["methodSlices"][:4]:
            loc = f" (lines {ms['span'][0]}–{ms['span'][1]})" if ms.get("span") else ""
            s_chips.append(f"`{_pretty_entity_name(ms['entity'])}#{ms['method']}`{loc}")
        lines.append(f"- **Method Slice**: {', '.join(s_chips)}")
    if d.get("upstreamEntrypoints"):
        ep_chips = []
        for ep in d["upstreamEntrypoints"][:5]:
            h_lbl = _pretty_entity_name(ep["handler"])
            if ep["kind"] == "http":
                fe_sfx = f" ← {', '.join(f'`{c}`' for c in ep['frontendCallers'])}" if ep.get("frontendCallers") else ""
                ep_chips.append(f"`{ep['trigger']}` (`{h_lbl}`{fe_sfx})")
            elif ep["kind"] == "event_consumer":
                ep_chips.append(f"Event/MQ `{ep['trigger']}` → `{h_lbl}`")
            elif ep["kind"] == "fe_route":
                ep_chips.append(f"Route `{ep['trigger']}` → `{h_lbl}`")
            else:
                ep_chips.append(f"`{ep['trigger']}` `{h_lbl}`")
        lines.append(f"- **Upstream Entrypoints**: {', '.join(ep_chips)}")
    hotspots = [f"`{r['file']}` ({'; '.join(r['reasons'])})" for r in d.get("triageFiles", []) if r.get("tier") == "T2"]
    if hotspots:
        lines.append(f"- **High-Risk Triggers**: {', '.join(hotspots[:6])}")
    if d.get("tlaSpecs"):
        lines.append(f"- **TLA+ Safety Invariants**: {', '.join(f'`{t}`' for t in d['tlaSpecs'])}")
    sweep = d.get("sweepMode") or {}
    if sweep.get("triggered"):
        hubs = ", ".join(f"`{_pretty_entity_name(h['entity'])}` (in-degree {h['inDegree']})" for h in sweep.get("hubEntities", [])[:4])
        lines.append(f"- **Sweep-Mode Advisory**: {hubs} — {sweep.get('guidance', '')}")

    must_tps = d.get("mustCheckTouchpoints", [])
    ext_tps = d.get("extendedTouchpoints", [])
    if must_tps:
        lines.append("\n## Must-Check Coupled Files (Top Priority)")
        for nb in must_tps:
            loc = f" (`{nb['file']}`)" if nb.get("file") else ""
            role = f" [{nb['role']}]" if nb.get("role") else ""
            why = "; ".join(nb.get("reasons") or [f"hop {nb['hop']} via `{nb['via']}`"])
            lines.append(f"- [{why}] `{_pretty_entity_name(nb['entity'])}`{role}{loc}")
    if ext_tps:
        lines.append("\n## Extended Neighborhood (Worth Scanning)")
        for nb in ext_tps[:12]:
            loc = f" (`{nb['file']}`)" if nb.get("file") else ""
            role = f" [{nb['role']}]" if nb.get("role") else ""
            why = "; ".join(nb.get("reasons") or [f"hop {nb['hop']} via `{nb['via']}`"])
            lines.append(f"- [{why}] `{_pretty_entity_name(nb['entity'])}`{role}{loc}")

    tws = d.get("tableWriteChannels", [])
    if tws:
        lines.append("\n## Shared Table Writers & Bypass Channels")
        for w in tws:
            tbl = ", ".join(w.get("tables", []))
            norm_src = w.get("groupedNormalWriters") or w.get("normalWriters", [])
            norm = ", ".join(_format_writer_chip(x) for x in norm_src[:6]) or "_none_"
            byp = ", ".join(_format_writer_chip(x) for x in w.get("bypassAndAsyncWriters", [])[:6]) or "_none_"
            lines.append(f"- **Table `{tbl}`** — normal/peer writers: {norm}; async/bypass writers: {byp}")

    sws = d.get("storeWriteChannels", [])
    if sws:
        lines.append("\n## Frontend Store Writers & Async Mutators")
        for w in sws:
            st = ", ".join(w.get("stores", []))
            norm = ", ".join(f"`{_pretty_entity_name(x['entity'])}`" for x in w.get("normalWriters", [])[:6]) or "_none_"
            byp = ", ".join(f"`{_pretty_entity_name(x['entity'])}`" for x in w.get("bypassAndAsyncWriters", [])[:6]) or "_none_"
            lines.append(f"- **Store `{st}`** — normal writers: {norm}; guard/interceptor/async writers: {byp}")

    inv_ch = d.get("invisibleChannels") or {}
    if any(inv_ch.get(k) for k in ("events", "caches", "locks", "permissions", "configs")):
        lines.append("\n## Async Event/MQ, Cache, Permission & Lock Channels")
        for ev in inv_ch.get("events", []):
            pubs = ", ".join(f"`{_pretty_entity_name(p)}`" for p in ev.get("publishers", [])[:5]) or "_none_"
            subs = ", ".join(f"`{_pretty_entity_name(s)}`" for s in ev.get("consumers", [])[:5]) or "_none_"
            lines.append(f"- **Event/MQ `{ev['key']}`** ({ev['kind']}) — publishers: {pubs}; consumers: {subs}")
        for ck in inv_ch.get("caches", []):
            rds = ", ".join(f"`{_pretty_entity_name(r)}`" for r in ck.get("readers", [])[:5]) or "_none_"
            evs = ", ".join(f"`{_pretty_entity_name(e)}`" for e in ck.get("evictors", [])[:5]) or "_none_"
            lines.append(f"- **Cache `{ck['key']}`** — readers: {rds}; writers/evictors: {evs}")
        for lk in inv_ch.get("locks", []):
            hds = ", ".join(f"`{_pretty_entity_name(h)}`" for h in lk.get("holders", [])[:6]) or "_none_"
            lines.append(f"- **Distributed Lock `{lk['key']}`** — competing holders: {hds}")
        for pm in inv_ch.get("permissions", []):
            bcs = ", ".join(f"`{_pretty_entity_name(b)}`" for b in pm.get("backendCheckers", [])[:5]) or "_none_"
            fgs = ", ".join(f"`{_pretty_entity_name(g)}`" for g in pm.get("frontendGuards", [])[:5]) or "_none_"
            lines.append(f"- **Permission `{pm['key']}`** — backend endpoints: {bcs}; frontend UI guards: {fgs}")
        for cf in inv_ch.get("configs", []):
            rds_c = ", ".join(f"`{_pretty_entity_name(r)}`" for r in cf.get("readers", [])[:6]) or "_none_"
            lines.append(f"- **Config `{cf['key']}`** — coupled readers: {rds_c}")

    if d.get("rules"):
        lines.append("\n## Enforced Domain Rules (Ought vs Is)")
        for r in d["rules"][:10]:
            lines.append(f"- **`{r['ruleId']}`** [{r['status']}] ({r['oughtSource']}): {r['statement']}")

    if d.get("radarItems"):
        lines.append("\n## Blast-Radius Checkpoints")
        seen_r: set[str] = set()
        for item in d["radarItems"]:
            if item["line"] not in seen_r:
                seen_r.add(item["line"])
                lines.append(f"- ({item['node']}) {item['line']}")

    return "\n".join(lines) + "\n"
