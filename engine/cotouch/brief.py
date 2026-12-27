"""`brief`: one-shot, token-compact anti-omission briefing for AI coding agents (works in Zero-Doc & Full modes)."""
from __future__ import annotations

import collections
import itertools
import re
from pathlib import Path
from typing import Any

from .common import git_changed, git_head, git_untracked
from .evo import load_or_build_evo_index, mine_file_why_context, rank_evo_partners
from .query import (
    _GENERIC_MODULE_STEMS,
    _match_code_seeds,
    build_traversal_index,
    classify_touchpoint_confidence,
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
    protected_unfold_files: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Collapse >=min_group sibling strategy/service implementations of the same domain interface into 1 summary touchpoint."""
    unfold = protected_unfold_files or set()
    by_iface: dict[str, list[int]] = {}
    for idx, it in enumerate(items):
        if it.get("hop") == 0 or it.get("role") in ("mapper", "mapper_xml", "entity", "vo", "enum", "constants"):
            continue
        if it.get("file") and it["file"] in unfold:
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


_DIVERSE_KEY_ROLES = frozenset({
    "mapper_xml", "mapper", "entity", "job", "aspect",
    "fe_view", "fe_api", "fe_store", "convert", "controller",
})


def _is_diversity_protected(idx: int, item: dict[str, Any]) -> bool:
    if idx == 0 or int(item.get("hop", 2)) == 0:
        return True
    via = str(item.get("via") or "")
    if via in ("BYPASS_WRITER", "BYPASS_STORE_WRITER", "<-ADVISES"):
        return True
    reasons = item.get("reasons") or ()
    return any(r.startswith(("bypass ", "AOP aspect", "sibling asymmetry outlier")) for r in reasons)


def _apply_top_k_role_diversity(
    must_list: list[dict[str, Any]],
    ext_list: list[dict[str, Any]],
    max_same_role: int = 5,
    max_swaps: int = 2,
    score_floor_ratio: float = 0.80,
    exclude_promo_files: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Local Top-K diversity ordering: prevent >=max_same_role homogeneous backend items from crowding out tied cross-layer roles."""
    if len(must_list) < max_same_role or not ext_list:
        return must_list, ext_list
    excl_promo = exclude_promo_files or set()
    evictable_homogeneous_roles = {"vo", "service", "other", "component"}
    must = list(must_list)
    ext = list(ext_list)
    swaps = 0
    while swaps < max_swaps:
        role_counts = collections.Counter((it.get("role") or "other") for it in must)
        over_roles = {r for r, c in role_counts.items() if c >= max_same_role and r in evictable_homogeneous_roles}
        if not over_roles:
            break
        evict_idx = -1
        for i in range(len(must) - 1, 0, -1):
            r_i = must[i].get("role") or "other"
            if r_i in over_roles and not _is_diversity_protected(i, must[i]):
                evict_idx = i
                break
        if evict_idx < 0:
            break
        evict_score = float(must[evict_idx].get("rrfScore") or 0.0)
        promo_idx = -1
        for j, cand in enumerate(ext[:10]):
            c_file = cand.get("file", "")
            if c_file in excl_promo:
                continue
            c_role = cand.get("role") or "other"
            if c_role not in _DIVERSE_KEY_ROLES or role_counts.get(c_role, 0) > 0:
                continue
            if is_generated_boilerplate(c_file):
                continue
            c_score = float(cand.get("rrfScore") or 0.0)
            if evict_score > 0 and c_score < score_floor_ratio * evict_score:
                continue
            promo_idx = j
            break
        if promo_idx < 0:
            break
        evicted = must.pop(evict_idx)
        promoted = ext.pop(promo_idx)
        must.append(promoted)
        ext.insert(0, evicted)
        swaps += 1
    return must, ext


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
    confirmed_write_tables: set[str] | None = None,
    confirmed_downstream_services: set[str] | None = None,
    protected_unfold_files: set[str] | None = None,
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
    for item in _fold_touchpoint_sibling_impls(
        raw_must, impl_to_ifaces, nodes_meta, seed_files, protected_unfold_files=protected_unfold_files
    ):
        coupled_must.setdefault(item["file"], item)
    folded_slots_freed = max(0, len(raw_must) - len(coupled_must))
    for item in _fold_touchpoint_sibling_impls(
        [dict(x) for x in ranked_bundle.get("extended", [])],
        impl_to_ifaces,
        nodes_meta,
        seed_files,
        protected_unfold_files=protected_unfold_files,
    ):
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

    confirmed_wt = set(confirmed_write_tables or ())
    bypass_service_family = set(seed_family) | set(confirmed_downstream_services or ())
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
        if not tbl_names or not (
            (seed_family & w_ents)
            or any(f"db:table:{t}" in seed_family for t in tbl_names)
            or any(t in confirmed_wt for t in tbl_names)
        ):
            continue
        seed_owned_table_writers.append(w)
        t_lbl = tbl_names[0]
        for bw in w.get("bypassAndAsyncWriters", []):
            bf = bw.get("file", "")
            if not bf or bf in seed_files or bw["entity"] in seed_family:
                continue
            chan = bw.get("channel", "")
            bkind = bw.get("bypassKind", "async_or_job")
            calls_seed = chan.startswith("CALLS_WRITE_SERVICE -> ") and chan.split("->", 1)[1].strip() in bypass_service_family
            is_direct_table = not chan.startswith("CALLS_WRITE_SERVICE")
            # Confidence order: 1 = @Scheduled/@Async/afterCommit/MQ/Listener (direct SQL/repo OR calling seed/downstream service),
            # 2 = Back-office direct bypass writer, 3 = Indirect @Scheduled/Listener via another peer service.
            if bkind in ("async_or_job", "async_method", "after_commit") and (is_direct_table or calls_seed):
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
        if not st_names or not ((seed_family & sw_ents) or any(f"state:store:{s}" in seed_family for s in st_names)):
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
    overflow_bypass_files = {bf for bf, _ in overflow_bypasses}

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

    # Pin up to 2 unfolded sibling-asymmetry outliers right after hop-0 & bypasses so they stay visible in Must-Check
    unfold_set = set(protected_unfold_files or ())
    if unfold_set:
        unfold_pinned = 0
        for uf in sorted(unfold_set):
            if unfold_pinned >= 2 or uf in seed_files or uf in pinned_must:
                continue
            existing_u = coupled_must.pop(uf, None) or coupled_ext.pop(uf, None)
            if existing_u is not None:
                rs = list(existing_u.get("reasons") or [])
                if not any(r.startswith("sibling asymmetry outlier") for r in rs):
                    existing_u["reasons"] = ["sibling asymmetry outlier (unfolded)"] + rs
                pinned_must[uf] = existing_u
                unfold_pinned += 1

    for f_key, item in coupled_must.items():
        if f_key in overflow_bypass_files and int(item.get("hop", 2)) >= 2:
            coupled_ext = {f_key: item, **coupled_ext}
        elif len(pinned_must) < must_limit:
            pinned_must[f_key] = item
        else:
            coupled_ext = {f_key: item, **coupled_ext}

    # Refill Must-Check only for slots freed by sibling implementation folding, and never promote generated boilerplate or overflow bypasses
    if folded_slots_freed > 0:
        refilled = 0
        for f_key, item in list(coupled_ext.items()):
            if len(pinned_must) >= must_limit or refilled >= folded_slots_freed:
                break
            if is_generated_boilerplate(f_key) or (f_key in overflow_bypass_files and int(item.get("hop", 2)) >= 2):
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
    must_list, ext_list = _apply_top_k_role_diversity(must_list, ext_list, exclude_promo_files=overflow_bypass_files)
    must_list = must_list[:must_limit]
    ext_list = ext_list[:extended_limit]
    for it in must_list + ext_list:
        if not it.get("confidence"):
            it["confidence"] = classify_touchpoint_confidence(
                it.get("via", ""), int(it.get("hop", 2)), it.get("reasons") or []
            )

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
        "bypassWriterTotal": len(bypass_by_file),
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
        aop_only, aop_adv_total = _collect_brief_aop_channels(cg, seed_set, active_symbol=active_symbol)
        out_inv: dict[str, Any] = {"events": [], "caches": [], "locks": [], "permissions": [], "configs": [], "aopAspects": aop_only}
        if aop_adv_total > 0:
            out_inv["aopAdvisingTotal"] = aop_adv_total
        return out_inv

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
            writers_s = sorted({e["source"] for e in ves if e["relation"] == "WRITES_STORAGE"})
            evictors = sorted({e["source"] for e in ves if e["relation"] in ("EVICTS_KEY", "WRITES_STORAGE")})
            row_ck: dict[str, Any] = {"channel": vid, "key": key, "readers": readers, "evictors": evictors}
            if writers_s:
                row_ck["writers"] = writers_s
            ck_rows.append(row_ck)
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
    aop_rows, aop_adv_total = _collect_brief_aop_channels(cg, seed_set, active_symbol=active_symbol)
    raw_totals = {
        "events": len(ev_rows),
        "caches": len(ck_rows),
        "locks": len(lk_rows),
        "permissions": len(pm_rows),
        "configs": len(cf_rows),
        "aopAdvising": aop_adv_total,
    }
    res_inv: dict[str, Any] = {
        "events": ev_rows[:6],
        "caches": ck_rows[:6],
        "locks": lk_rows[:6],
        "permissions": pm_rows[:6],
        "configs": cf_rows[:6],
        "aopAspects": aop_rows,
    }
    if aop_adv_total > 0:
        res_inv["aopAdvisingTotal"] = aop_adv_total
    truncated_totals = {
        k: v for k, v in raw_totals.items()
        if (k == "aopAdvising" and v > sum(1 for a in aop_rows if a.get("direction") == "advises"))
        or (k != "aopAdvising" and v > len(res_inv[k]))
    }
    if truncated_totals:
        res_inv["channelTotals"] = raw_totals
    return res_inv


def _collect_brief_aop_channels(
    cg: dict[str, Any],
    seed_set: set[str],
    active_symbol: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    nodes = cg.get("nodes") or {}
    edges = cg.get("edges") or []
    rows: list[dict[str, Any]] = []
    seen_k: set[tuple[str, str, str]] = set()
    for e in edges:
        if e.get("relation") != "ADVISES":
            continue
        src, dst = e["source"], e["target"]
        advised_pts = e.get("advisedPoints")
        if advised_pts and isinstance(advised_pts, list):
            for ap in advised_pts:
                pt_lbl = str(ap.get("pointcut") or "AOP")
                raw_c = str(ap.get("confidence") or e.get("confidence", "INFERRED"))
                norm_c = "EXACT" if raw_c == "EXTRACTED" else ("HEURISTIC" if raw_c == "HEURISTIC" else "INFERRED")
                ev_str = str(ap.get("evidence") or e.get("evidence", ""))
                if dst in seed_set:
                    if active_symbol and not ap.get("classWide") and active_symbol not in (ap.get("methods") or ()):
                        continue
                    k = ("advised_by", src, pt_lbl)
                    if k not in seen_k:
                        seen_k.add(k)
                        rows.append({
                            "direction": "advised_by",
                            "aspect": src,
                            "aspectFile": (nodes.get(src) or {}).get("file", ""),
                            "target": dst,
                            "pointcut": pt_lbl,
                            "confidence": norm_c,
                            "evidence": ev_str,
                        })
                if src in seed_set and src != dst:
                    k = ("advises", dst, pt_lbl)
                    if k not in seen_k:
                        seen_k.add(k)
                        rows.append({
                            "direction": "advises",
                            "aspect": src,
                            "target": dst,
                            "targetFile": (nodes.get(dst) or {}).get("file", ""),
                            "pointcut": pt_lbl,
                            "confidence": norm_c,
                            "evidence": ev_str,
                        })
            continue
        syms = [s for s in (e.get("symbols") or ()) if s != "*"]
        pointcut_lbl = next((s for s in syms if s.startswith(("@", "execution:", "within:", "bean:"))), syms[0] if syms else "AOP")
        raw_conf = e.get("confidence", "INFERRED")
        norm_conf = "EXACT" if raw_conf == "EXTRACTED" else ("HEURISTIC" if raw_conf == "HEURISTIC" else "INFERRED")
        if dst in seed_set:
            if active_symbol and "*" not in (e.get("symbols") or ()) and active_symbol not in syms:
                continue
            k = ("advised_by", src, pointcut_lbl)
            if k not in seen_k:
                seen_k.add(k)
                rows.append({
                    "direction": "advised_by",
                    "aspect": src,
                    "aspectFile": (nodes.get(src) or {}).get("file", ""),
                    "target": dst,
                    "pointcut": pointcut_lbl,
                    "confidence": norm_conf,
                    "evidence": e.get("evidence", ""),
                })
        if src in seed_set and src != dst:
            k = ("advises", dst, pointcut_lbl)
            if k not in seen_k:
                seen_k.add(k)
                rows.append({
                    "direction": "advises",
                    "aspect": src,
                    "target": dst,
                    "targetFile": (nodes.get(dst) or {}).get("file", ""),
                    "pointcut": pointcut_lbl,
                    "confidence": norm_conf,
                    "evidence": e.get("evidence", ""),
                })
    rows.sort(key=lambda r: (0 if r["direction"] == "advised_by" else 1, 0 if r["confidence"] == "EXACT" else 1, r["aspect"], r["target"]))
    advising_total = len({r["target"] for r in rows if r["direction"] == "advises"})
    return rows[:10], advising_total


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


def compute_brief_decision(data: dict[str, Any]) -> dict[str, Any]:
    """Structured pre-edit Decision Gate (ALLOW / WARN / HOLD) summarizing highest-impact guardrails."""
    hold_reasons: list[str] = []
    warn_reasons: list[str] = []

    tla = data.get("tlaSpecs") or []
    if tla:
        hold_reasons.append(f"touches TLA+ formal safety invariant(s): {', '.join(tla[:3])}")

    sweep = data.get("sweepMode") or {}
    if sweep.get("triggered"):
        hold_reasons.append(f"high fan-in shared contract ({sweep.get('maxInDegree', 0)} direct dependents)")

    must = data.get("mustCheckTouchpoints") or []
    bypasses = [
        _pretty_entity_name(x["entity"])
        for x in must
        if any(r.startswith(("bypass writer", "bypass mutator")) for r in (x.get("reasons") or ()))
    ]
    bypass_total = max(len(bypasses), int(data.get("bypassWriterTotal") or 0))
    inv_ch = data.get("invisibleChannels") or {}
    ch_totals = inv_ch.get("channelTotals") or {}
    aop_list = inv_ch.get("aopAspects") or []
    advising_targets = [a for a in aop_list if a.get("direction") == "advises"]
    advising_total = max(
        len(advising_targets),
        int(inv_ch.get("aopAdvisingTotal") or 0),
        int(ch_totals.get("aopAdvising") or 0),
    )
    advised_by = [a for a in aop_list if a.get("direction") == "advised_by"]

    if advising_total > 0:
        hold_reasons.append(f"editing Spring @Aspect advising {advising_total} target(s)")
    if bypass_total >= 2:
        bp_preview = ", ".join(bypasses[:3])
        if bypass_total > len(bypasses[:3]) and bp_preview:
            bp_preview = f"{bp_preview}, +{bypass_total - len(bypasses[:3])} more"
        elif not bp_preview:
            bp_preview = f"{bypass_total} total"
        hold_reasons.append(f"multiple bypass/async writers on same data channel ({bp_preview})")
    elif data.get("tier") == "T2" and (bypass_total > 0 or advised_by):
        hold_reasons.append(f"T2 high-risk file with hidden bypass/AOP channels ({', '.join((bypasses or [a['pointcut'] for a in advised_by])[:2])})")

    if bypass_total > 0 and not hold_reasons:
        warn_reasons.append(f"same-table/store bypass writer(s): {', '.join(bypasses[:3]) or f'{bypass_total} total'}")
    if advised_by:
        warn_reasons.append(f"intercepted by Spring AOP aspect(s): {', '.join(a['pointcut'] for a in advised_by[:3])}")
    if inv_ch.get("events"):
        ev_tot = max(len(inv_ch["events"]), int(ch_totals.get("events") or 0))
        ev_lbl = ", ".join(e["key"] for e in inv_ch["events"][:2])
        if ev_tot > 2:
            ev_lbl = f"{ev_lbl}, +{ev_tot - 2} more"
        warn_reasons.append(f"async Event/MQ channel(s): {ev_lbl}")
    if inv_ch.get("caches") or inv_ch.get("locks"):
        keys = [c["key"] for c in inv_ch.get("caches", [])[:2]] + [lk["key"] for lk in inv_ch.get("locks", [])[:2]]
        ck_lk_tot = max(len(inv_ch.get("caches", [])), int(ch_totals.get("caches") or 0)) + max(
            len(inv_ch.get("locks", [])), int(ch_totals.get("locks") or 0)
        )
        key_lbl = ", ".join(keys[:3])
        if ck_lk_tot > len(keys[:3]):
            key_lbl = f"{key_lbl}, +{ck_lk_tot - len(keys[:3])} more"
        warn_reasons.append(f"shared cache/lock key(s): {key_lbl}")
    if any(x.get("role") in ("mapper", "mapper_xml") for x in must):
        warn_reasons.append("coupled MyBatis Mapper / XML contract")
    sym = data.get("siblingSymmetry") or {}
    if sym.get("overrideAsymmetries"):
        oa0 = sym["overrideAsymmetries"][0]
        warn_reasons.append(
            f"sibling override asymmetry on {oa0['baseClass']}#{oa0['hookMethod']} ({len(oa0['outliers'])} outlier(s))"
        )
    elif sym.get("patternAsymmetries"):
        pa0 = sym["patternAsymmetries"][0]
        warn_reasons.append(
            f"sibling implementation pattern asymmetry on {pa0['interface']} ({pa0['patternCall']})"
        )
    if data.get("tier") == "T2" and not hold_reasons:
        warn_reasons.append("T2 high-risk trigger file")

    if hold_reasons:
        return {"verdict": "HOLD", "reasons": hold_reasons[:4]}
    if warn_reasons:
        return {"verdict": "WARN", "reasons": warn_reasons[:4]}
    return {"verdict": "ALLOW", "reasons": ["no hidden bypass writers, AOP aspects, or TLA+ invariants detected"]}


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
            if ie["relation"] == "RENDERS_VIEW" and ie["source"].startswith(("route:", "fe:route:")):
                rpath = ie["source"][9:] if ie["source"].startswith("fe:route:") else ie["source"][6:]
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
    include_lexical_bridges: bool = True,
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
            qres = run_query(graph_dir, prof, impact=term, code_graph=cg, depth=depth, root=root, sib=sib)
            for dn in qres.get("docNodes", []):
                doc_hits.setdefault(dn["node"], dn)

    # Zero-seed auto-fallback: when caller passed a natural-language phrase or unmodeled term, locate code seeds via FTS5
    locate_fallback_files: list[str] = []
    if resolved_targets and not all_matched_seeds and not all_seed_files and include_lexical_bridges:
        from .lexical import run_search
        sres = run_search(root, prof, sib, query=" ".join(resolved_targets[:4]), kinds=["code"], limit=3)
        for h in sres.get("hits") or ():
            hf = h.get("file") or ""
            if not hf:
                continue
            locate_fallback_files.append(hf)
            res_fb = resolve_code_target(hf, all_ents, nodes_meta, root=root)
            all_seed_files.add(hf)
            for sf in res_fb["files"]:
                all_seed_files.add(sf)
            for s in res_fb["seeds"]:
                if s not in all_matched_seeds:
                    all_matched_seeds.append(s)

    active_sym = matched_sym_first if len(resolved_targets) == 1 else None
    evo_idx = load_or_build_evo_index(root, seed_files=(sorted(all_seed_files) or None), need_commits=bool(active_sym))
    evo_partners = rank_evo_partners(
        evo_idx,
        sorted(all_seed_files),
        existing_only_root=root,
        root=root,
        seed_methods=seed_methods_map if active_sym else None,
    )
    lex_bundle: dict[str, Any] = {"bridgeTerms": [], "candidates": []}
    if include_lexical_bridges and all_seed_files:
        from .lexical import retrieve_bridge_candidates
        seed_spans = {sf: sp for sf, (_, sp) in seed_methods_map.items() if sp is not None}
        lex_bundle = retrieve_bridge_candidates(
            root,
            sorted(all_seed_files),
            prof,
            sib,
            seed_spans=seed_spans or None,
        )
    ranked_bundle = rank_coupled_files(
        t_idx,
        all_matched_seeds,
        seed_files=all_seed_files,
        evo_partners=evo_partners,
        lexical_partners=lex_bundle.get("candidates") or None,
        target_symbol=active_sym,
        must_limit=10,
        extended_limit=20,
    )
    touched_stores.update(ranked_bundle["touchedStores"])
    confirmed_write_tables: set[str] = set()
    confirmed_ds_services: set[str] = set()
    if active_sym:
        # Scope table channels precisely to tables written by the sliced method (including Controller/Facade -> Service -> Mapper -> XML)
        has_scoped_mw = False
        for s in all_matched_seeds:
            mwt = (nodes_meta.get(s) or {}).get("methodWriteTables")
            if mwt is not None:
                has_scoped_mw = True
                confirmed_write_tables.update(mwt.get(active_sym, ()))
        backend_method_seeds = [s for s in all_matched_seeds if s.startswith(("api:", "be:class:", "be:mod:"))]
        if backend_method_seeds:
            from .audit import collect_method_downstream
            ds_m = collect_method_downstream(cg, backend_method_seeds, active_sym)
            confirmed_ds_services.update(ds_m.get("serviceNodes") or ())
            if ds_m.get("writeTables"):
                has_scoped_mw = True
                confirmed_write_tables.update(ds_m["writeTables"])
            elif ds_m.get("methodScoped"):
                # Method was positively resolved and confirmed read-only (no write tables)
                has_scoped_mw = True
        if has_scoped_mw:
            touched_tables.update(confirmed_write_tables)
        else:
            touched_tables.update(ranked_bundle["touchedTables"])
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
        touched_tables.update(ranked_bundle["touchedTables"])
        api_seeds = [s for s in all_matched_seeds if s.startswith("api:")]
        if api_seeds:
            from .audit import collect_method_downstream
            ds_api = collect_method_downstream(cg, api_seeds, None)
            confirmed_ds_services.update(ds_api.get("serviceNodes") or ())
            if ds_api.get("writeTables"):
                confirmed_write_tables.update(ds_api["writeTables"])
                touched_tables.update(confirmed_write_tables)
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
        elif all_matched_seeds and all(
            (nodes_meta.get(s) or {}).get("role") in ("controller", "vo")
            for s in all_matched_seeds
        ):
            base_h1 = set(seed_and_hop1)
            for oe in cg.get("edges", []):
                if oe["source"] in base_h1 and oe["relation"] in ("IMPLEMENTS", "USES_ENTITY", "CALLS_REPO_WRITE"):
                    seed_and_hop1.add(oe["target"])
                elif oe["target"] in base_h1 and oe["relation"] == "IMPLEMENTS":
                    seed_and_hop1.add(oe["source"])
        for edge in cg.get("edges", []):
            if edge["source"] in seed_and_hop1:
                if edge["target"].startswith("db:table:"):
                    touched_tables.add(edge["target"][9:])
                elif edge["target"].startswith("state:store:"):
                    touched_stores.add(edge["target"][12:])

    # Expand interface/impl partners so briefing `OrderService` also surfaces AOP aspects & channels on `OrderServiceImpl`
    channel_seeds = list(dict.fromkeys(
        list(all_matched_seeds)
        + [p_ent for sd in all_matched_seeds for p_ent, _ in (t_idx.get("partners") or {}).get(sd, ())]
    ))
    invisible_channels = _collect_brief_invisible_channels(cg, channel_seeds, active_symbol=active_sym)
    upstream_entrypoints = _collect_upstream_entrypoints(cg, all_matched_seeds, active_symbol=active_sym)

    table_writers = [run_writers_query(graph_dir, prof, f"db:table:{t}", cg) for t in sorted(touched_tables)[:6]]
    store_writers = [run_writers_query(graph_dir, prof, f"state:store:{s}", cg) for s in sorted(touched_stores)[:6]]

    from .guards import (
        analyze_sibling_symmetry,
        collect_multi_read_projections,
        detect_cross_lang_enum_consumers,
    )
    sym_focus = (
        set(all_matched_seeds)
        | set(channel_seeds)
        | {x["entity"] for x in list(ranked_bundle["mustCheck"]) + list(ranked_bundle["extended"]) if x.get("entity")}
    )
    sym_res = analyze_sibling_symmetry(
        nodes_meta,
        cg.get("edges", []),
        prof=prof,
        focus_entities=sym_focus if sym_focus else None,
        mode="brief",
    )
    cross_lang_enum_gates: list[dict[str, Any]] = []
    cross_lang_enum_files: set[str] = set()
    for seed_ent in all_matched_seeds:
        if (nodes_meta.get(seed_ent) or {}).get("role") == "enum":
            fe_res = detect_cross_lang_enum_consumers(nodes_meta, seed_ent, mode="brief", limit=8)
            for hit in fe_res["findings"]:
                cross_lang_enum_gates.append(hit)
                if hit.get("frontendFile"):
                    cross_lang_enum_files.add(hit["frontendFile"])
    # Scope multi-read projections strictly to tables actually WRITTEN by the seed (not read-only queries)
    brief_write_tables: set[str] = set(confirmed_write_tables)
    if not (active_sym and confirmed_write_tables):
        writer_seeds: set[str] = set(all_matched_seeds) | set(channel_seeds) | set(confirmed_ds_services)
        if any((nodes_meta.get(s) or {}).get("role") == "controller" or s.startswith("api:") for s in all_matched_seeds):
            for edge in cg.get("edges", []):
                if edge["source"] in set(all_matched_seeds) and edge["relation"] in ("HANDLED_BY", "DEPENDS_ON"):
                    if (nodes_meta.get(edge["target"]) or {}).get("role") == "service":
                        writer_seeds.add(edge["target"])
        repo_write_targets: set[str] = set()
        for edge in cg.get("edges", []):
            if edge["source"] in writer_seeds:
                if edge["relation"] == "WRITES_TABLE" and edge["target"].startswith("db:table:"):
                    brief_write_tables.add(edge["target"][9:])
                elif edge["relation"] == "CALLS_REPO_WRITE":
                    repo_write_targets.add(edge["target"])
        if repo_write_targets:
            for edge in cg.get("edges", []):
                if (
                    edge["source"] in repo_write_targets
                    and edge["relation"] in ("WRITES_TABLE", "MAPS_TABLE")
                    and edge["target"].startswith("db:table:")
                ):
                    brief_write_tables.add(edge["target"][9:])
    multi_read_projections = collect_multi_read_projections(
        nodes_meta, cg.get("edges", []), brief_write_tables, all_seed_files
    )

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
        confirmed_write_tables=confirmed_write_tables or None,
        confirmed_downstream_services=confirmed_ds_services or None,
        protected_unfold_files=(set(sym_res.get("unfoldFiles") or ()) | cross_lang_enum_files) or None,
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
    # Pin up to 2 direct Spring AOP aspects advising the target if not already in Must-Check
    seen_must_files = {x.get("file", "") for x in must_list}
    ext_by_file = {x.get("file", ""): idx for idx, x in enumerate(ext_list)}
    aop_pinned = 0
    for aop in invisible_channels.get("aopAspects", []):
        if aop.get("direction") != "advised_by" or aop_pinned >= 2:
            continue
        af = aop.get("aspectFile", "")
        if not af or af in seen_must_files or af in all_seed_files:
            continue
        if af in ext_by_file:
            promoted = ext_list.pop(ext_by_file[af])
            ext_by_file = {x.get("file", ""): idx for idx, x in enumerate(ext_list)}
        else:
            promoted = {
                "entity": aop["aspect"],
                "file": af,
                "role": "aspect",
                "hop": 1,
                "via": "<-ADVISES",
                "confidence": aop.get("confidence", "EXACT"),
                "rrfScore": 0.98,
                "reasons": [f"AOP aspect advising this file: {aop['pointcut']}"],
            }
        must_list.insert(min(len(must_list), 3), promoted)
        seen_must_files.add(af)
        aop_pinned += 1
    # Pin up to 5 cross-language frontend enum literal gate files (e.g. `new Set(['ARCHIVE_MANAGER'])`)
    fe_enum_pinned = 0
    for feg in cross_lang_enum_gates:
        if fe_enum_pinned >= 5:
            break
        ff_g = feg.get("frontendFile", "")
        if not ff_g or ff_g in seen_must_files or ff_g in all_seed_files:
            continue
        if ff_g in ext_by_file:
            promoted_g = ext_list.pop(ext_by_file[ff_g])
            ext_by_file = {x.get("file", ""): idx for idx, x in enumerate(ext_list)}
        else:
            promoted_g = {
                "entity": feg["frontendEntity"],
                "file": ff_g,
                "role": (nodes_meta.get(feg["frontendEntity"]) or {}).get("role", "fe_module"),
                "hop": 1,
                "via": "<-ENUM_LITERAL_GATE",
                "confidence": "EXTRACTED",
                "rrfScore": 0.96,
                "reasons": [feg["reason"]],
            }
        must_list.insert(min(len(must_list), 3 + fe_enum_pinned), promoted_g)
        seen_must_files.add(ff_g)
        fe_enum_pinned += 1

    from .evolve import evaluate_learned_rules, load_learned_rules
    from .store import list_all_store_file_nodes, load_rule_telemetry

    learned_rules_matched: list[dict[str, Any]] = []
    active_learned_rules = load_learned_rules(root)
    if active_learned_rules and all_seed_files:
        lr_tel = load_rule_telemetry(root)
        all_known_nodes = list_all_store_file_nodes(root) if cg.get("localSubgraph") else None
        lr_eval = evaluate_learned_rules(
            cg,
            all_seed_files,
            active_learned_rules,
            lr_tel,
            all_known_files=all_known_nodes,
        )
        known_file_ent: dict[str, tuple[str, str]] = {}
        for nid_k, meta_k in nodes_meta.items():
            fk = str((meta_k or {}).get("file") or "")
            if fk and not nid_k.startswith(("api:", "db:table:", "state:store:", "event:", "cache:", "lock:", "perm:", "config:")):
                known_file_ent.setdefault(fk, (nid_k, str((meta_k or {}).get("role") or "module")))
        for nid_k, fk, rk in (all_known_nodes or ()):
            if fk:
                known_file_ent.setdefault(fk, (nid_k, rk or "module"))

        by_file_must = {x.get("file", ""): x for x in must_list if x.get("file")}
        by_file_ext = {x.get("file", ""): x for x in ext_list if x.get("file")}
        for hit in lr_eval.get("findings") or ():
            learned_rules_matched.append(hit)
            dst_f = str(hit.get("missingFile") or "")
            if not dst_f or dst_f in all_seed_files:
                continue
            reason_s = f"Learned rule `{hit['ruleId']}` ({hit.get('bridge', '')}): {hit.get('message', '')}"
            existing_tp = by_file_must.get(dst_f) or by_file_ext.get(dst_f)
            if existing_tp is not None:
                rs = list(existing_tp.get("reasons") or [])
                if reason_s not in rs:
                    rs.append(reason_s)
                    existing_tp["reasons"] = rs
                continue
            dst_ent, dst_role = known_file_ent.get(dst_f, (f"file:{dst_f}", "module"))
            tp_dict = {
                "entity": dst_ent,
                "file": dst_f,
                "role": dst_role,
                "hop": 2,
                "via": "LEARNED_COCHANGE_RULE",
                "confidence": "HEURISTIC",
                "rrfScore": 0.92,
                "reasons": [reason_s],
            }
            if len(must_list) < 10:
                must_list.append(tp_dict)
                by_file_must[dst_f] = tp_dict
            else:
                ext_list.insert(0, tp_dict)
                by_file_ext[dst_f] = tp_dict

    if len(must_list) > 10:
        ext_list = must_list[10:] + ext_list
        must_list = must_list[:10]
        ext_list = ext_list[:20]

    hop1_ents = [x["entity"] for x in must_list if int(x.get("hop", 9)) <= 1]
    affected_tests = find_affected_tests(
        cg,
        seed_entities=all_matched_seeds,
        seed_files=all_seed_files,
        hop1_entities=hop1_ents,
        touched_tables=touched_tables,
        limit=8,
    )
    why_anchors: list[str] = list(sorted(touched_tables))
    for ev in (invisible_channels.get("events") or ()):
        if ev.get("key"):
            why_anchors.append(str(ev["key"]))
    for ck in (invisible_channels.get("caches") or ()):
        if ck.get("key"):
            why_anchors.append(str(ck["key"]))
    for lk in (invisible_channels.get("locks") or ()):
        if lk.get("key"):
            why_anchors.append(str(lk["key"]))
    for pm in (invisible_channels.get("permissions") or ()):
        if pm.get("key"):
            why_anchors.append(str(pm["key"]))
    for cf in (invisible_channels.get("configs") or ()):
        if cf.get("key"):
            why_anchors.append(str(cf["key"]))
    for bt in (lex_bundle.get("bridgeTerms") or ()):
        if bt.get("isSpecial") and bt.get("term"):
            why_anchors.append(str(bt["term"]))
    why_context = mine_file_why_context(
        root,
        sorted(all_seed_files),
        max_items=8,
        anchors=why_anchors or None,
        prof=prof,
        sib=sib,
    )

    # Surface concise unmodeledBridgeTerms ONLY when rare special bridge terms link to files without explicit static edges
    static_1hop_files = {
        x.get("file", "") for x in (must_list + ext_list)
        if x.get("via") not in ("LEXICAL_BRIDGE", "GIT_HISTORY") and int(x.get("hop", 9)) <= 1
    }
    unmodeled_bridges: list[dict[str, Any]] = []
    lex_only_by_term: dict[str, list[str]] = collections.defaultdict(list)
    for cand in (lex_bundle.get("candidates") or ()):
        cf = str(cand.get("file") or "")
        if not cf or cf in all_seed_files or cf in static_1hop_files:
            continue
        for bt_str in (cand.get("bridgeTerms") or ()):
            if cf not in lex_only_by_term[bt_str]:
                lex_only_by_term[bt_str].append(cf)
    for bt in (lex_bundle.get("bridgeTerms") or ()):
        t_str = str(bt.get("term") or "")
        if not bt.get("isSpecial") or t_str not in lex_only_by_term:
            continue
        unmodeled_bridges.append({
            "term": t_str,
            "df": int(bt.get("df", 0)),
            "confidence": "HEURISTIC",
            "candidateFiles": lex_only_by_term[t_str][:5],
        })
        if len(unmodeled_bridges) >= 5:
            break

    blind_spots: list[dict[str, Any]] = []
    # 1. Unresolved raw Result<?>/AjaxResult response wrappers on seed files/methods
    raw_wrapper_eps: list[str] = []
    for nid_w, meta_w in sorted(nodes_meta.items()):
        if not nid_w.startswith("api:") or not isinstance(meta_w, dict) or not meta_w.get("rawResponseWrapper"):
            continue
        ef_w = str(meta_w.get("file") or "")
        if ef_w and ef_w in all_seed_files:
            eh_w = str(meta_w.get("handler") or "")
            if active_sym and eh_w and eh_w != active_sym:
                continue
            raw_wrapper_eps.append(f"{nid_w[4:]} ({ef_w}#{eh_w})" if eh_w else f"{nid_w[4:]} ({ef_w})")
    if raw_wrapper_eps:
        blind_spots.append({
            "kind": "RAW_RESPONSE_WRAPPER",
            "count": len(raw_wrapper_eps),
            "samples": raw_wrapper_eps[:5],
            "hint": "Handler returns untyped wrapper (Result<?>/AjaxResult/Map) whose payload DTO could not be statically inferred; inspect return body directly for response field changes.",
        })
    if unmodeled_bridges:
        blind_spots.append({
            "kind": "UNMODELED_BRIDGE_TERMS",
            "count": len(unmodeled_bridges),
            "terms": [u["term"] for u in unmodeled_bridges[:4]],
            "candidateFiles": sorted({cf for u in unmodeled_bridges for cf in u.get("candidateFiles", ())})[:5],
            "hint": "Rare shared error codes or config/event literals point outside static call edges; verify whether these candidate files also require updates.",
        })
    if resolved_targets and not all_matched_seeds and not locate_fallback_files:
        blind_spots.append({
            "kind": "NO_STATIC_GRAPH_EDGES",
            "targets": resolved_targets[:5],
            "hint": "No static cross-layer graph nodes matched these targets (may use dynamic dispatch, reflection, or an unmodeled framework); inspect callers semantically.",
        })

    data: dict[str, Any] = {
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
        "affectedTests": affected_tests,
        "whyContext": why_context,
        "docNodes": list(doc_hits.values())[:8],
        "rules": rules[:15],
        "tlaSpecs": sorted(tla_specs),
        "radarItems": [{"node": n, "line": ln} for n, ln in radars[:15]],
        "learnedRulesMatched": learned_rules_matched,
    }
    if delivered.get("bypassWriterTotal"):
        data["bypassWriterTotal"] = int(delivered["bypassWriterTotal"])
    if sym_res["overrideAsymmetries"] or sym_res["patternAsymmetries"] or sym_res["enumDispatchGaps"]:
        data["siblingSymmetry"] = {
            "overrideAsymmetries": sym_res["overrideAsymmetries"][:8],
            "patternAsymmetries": sym_res["patternAsymmetries"][:8],
            "enumDispatchGaps": sym_res["enumDispatchGaps"][:8],
        }
    if multi_read_projections:
        data["multiReadProjections"] = multi_read_projections
    if cross_lang_enum_gates:
        data["crossLanguageEnumGates"] = cross_lang_enum_gates[:10]
    if unmodeled_bridges:
        data["unmodeledBridgeTerms"] = unmodeled_bridges
    if locate_fallback_files:
        data["locateFallbackFiles"] = locate_fallback_files
    if blind_spots:
        data["blindSpots"] = blind_spots
    data["decision"] = compute_brief_decision(data)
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
    if d.get("locateFallbackFiles"):
        lines.append(
            "- **Auto-Located Seeds (FTS5 Fallback)**: "
            + ", ".join(f"`{f}`" for f in d["locateFallbackFiles"][:3])
        )
    dec = d.get("decision") or {}
    if dec.get("verdict"):
        d_why = "; ".join(dec.get("reasons") or [])
        lines.append(f"- **Decision Gate**: `{dec['verdict']}`" + (f" — {d_why}" if d_why else ""))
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
            conf_tag = f"[{nb['confidence']}] " if nb.get("confidence") else ""
            why = "; ".join(nb.get("reasons") or [f"hop {nb['hop']} via `{nb['via']}`"])
            lines.append(f"- {conf_tag}[{why}] `{_pretty_entity_name(nb['entity'])}`{role}{loc}")
    if ext_tps:
        lines.append("\n## Extended Neighborhood (Worth Scanning)")
        for nb in ext_tps[:12]:
            loc = f" (`{nb['file']}`)" if nb.get("file") else ""
            role = f" [{nb['role']}]" if nb.get("role") else ""
            conf_tag = f"[{nb['confidence']}] " if nb.get("confidence") else ""
            why = "; ".join(nb.get("reasons") or [f"hop {nb['hop']} via `{nb['via']}`"])
            lines.append(f"- {conf_tag}[{why}] `{_pretty_entity_name(nb['entity'])}`{role}{loc}")

    tws = d.get("tableWriteChannels", [])
    if tws:
        lines.append("\n## Shared Table Writers & Bypass Channels")
        for w in tws:
            tbl = ", ".join(w.get("tables", []))
            norm_src = w.get("groupedNormalWriters") or w.get("normalWriters", [])
            norm = ", ".join(_format_writer_chip(x) for x in norm_src[:6]) or "_none_"
            byp = ", ".join(_format_writer_chip(x) for x in w.get("bypassAndAsyncWriters", [])[:6]) or "_none_"
            lines.append(f"- **Table `{tbl}`** — normal/peer writers: {norm}; async/bypass writers: {byp}")

    mrps = d.get("multiReadProjections") or []
    if mrps:
        lines.append("\n## Multi-Read / Snapshot Projections")
        for mrp in mrps[:5]:
            rchips = ", ".join(f"`{r['name']}` (`{r['file']}`)" for r in mrp.get("readers", [])[:6])
            lines.append(f"- **Table `{mrp['table']}`** — independent read models / snapshots: {rchips}")

    sym_d = d.get("siblingSymmetry") or {}
    if any(sym_d.get(k) for k in ("overrideAsymmetries", "patternAsymmetries", "enumDispatchGaps")):
        lines.append("\n## Sibling Override & Pattern Asymmetry Matrix")
        for oa in (sym_d.get("overrideAsymmetries") or [])[:5]:
            out_s = ", ".join(
                f"`{o['className']}`={o['effectiveValue']}"
                + (f" (legacy: {', '.join(o['relatedLegacyHooks'])})" if o.get("relatedLegacyHooks") else "")
                for o in oa.get("outliers", [])[:5]
            )
            lines.append(
                f"- **`{oa['baseClass']}#{oa['hookMethod']}`** — {oa['majorityCount']}/{oa['totalSubclasses']} override to `{oa['majorityValue']}`; "
                f"**outlier(s) (unfolded)**: {out_s}"
            )
        for pa in (sym_d.get("patternAsymmetries") or [])[:5]:
            out_s = ", ".join(f"`{o['className']}`" for o in pa.get("outliers", [])[:5])
            lines.append(
                f"- **Interface `{pa['interface']}`** — {pa['coveredCount']}/{pa['totalImpls']} call `{pa['patternCall']}`; "
                f"**missing in**: {out_s}"
            )
        for eg in (sym_d.get("enumDispatchGaps") or [])[:5]:
            miss_s = ", ".join(f"`{c}`" for c in eg.get("missingConstants", []))
            lines.append(
                f"- **Enum Dispatch `{eg['enum']}`** (`{eg['file']}:{eg['line']}`) — {eg['coveredCount']}/{eg['totalCount']} covered; **missing**: {miss_s}"
            )

    fe_egates = d.get("crossLanguageEnumGates") or []
    if fe_egates:
        lines.append("\n## Cross-Language Frontend Enum Literal Gates")
        for feg in fe_egates[:6]:
            mc_s = ", ".join(f"`{c}`" for c in (feg.get("matchedConstants") or [])[:5])
            glbl = f"`{feg['gateName']}` ({feg['gateKind']})" if feg.get("gateName") else f"`{feg['gateKind']}`"
            lines.append(
                f"- **`{feg['enum']}`** → `{feg['frontendFile']}:{feg['line']}` {glbl} hardcodes {mc_s}"
            )

    sws = d.get("storeWriteChannels", [])
    if sws:
        lines.append("\n## Frontend Store Writers & Async Mutators")
        for w in sws:
            st = ", ".join(w.get("stores", []))
            norm = ", ".join(f"`{_pretty_entity_name(x['entity'])}`" for x in w.get("normalWriters", [])[:6]) or "_none_"
            byp = ", ".join(f"`{_pretty_entity_name(x['entity'])}`" for x in w.get("bypassAndAsyncWriters", [])[:6]) or "_none_"
            lines.append(f"- **Store `{st}`** — normal writers: {norm}; guard/interceptor/async writers: {byp}")

    inv_ch = d.get("invisibleChannels") or {}
    if any(inv_ch.get(k) for k in ("events", "caches", "locks", "permissions", "configs", "aopAspects")):
        lines.append("\n## Async Event/MQ, AOP, Cache, Permission & Lock Channels")
        displayed_advising = 0
        for aop in inv_ch.get("aopAspects", []):
            if aop.get("direction") == "advised_by":
                lines.append(f"- **Spring AOP `{aop['pointcut']}`** [{aop['confidence']}] — advised by `{_pretty_entity_name(aop['aspect'])}` (`{aop.get('aspectFile', '')}`)")
            else:
                displayed_advising += 1
                lines.append(f"- **Spring AOP `{aop['pointcut']}`** [{aop['confidence']}] — advises `{_pretty_entity_name(aop['target'])}` (`{aop.get('targetFile', '')}`)")
        aop_adv_total = int(inv_ch.get("aopAdvisingTotal") or 0)
        if aop_adv_total > displayed_advising:
            lines.append(f"- _(... plus {aop_adv_total - displayed_advising} more advised target(s); {aop_adv_total} total)_")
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
        ch_totals = inv_ch.get("channelTotals") or {}
        if ch_totals:
            extra_notes = [
                f"{lbl}: +{int(ch_totals[k]) - len(inv_ch.get(k) or [])} more ({ch_totals[k]} total)"
                for k, lbl in (("events", "events"), ("caches", "caches"), ("locks", "locks"), ("permissions", "permissions"), ("configs", "configs"))
                if int(ch_totals.get(k) or 0) > len(inv_ch.get(k) or [])
            ]
            if extra_notes:
                lines.append(f"- _(... truncated channels — {'; '.join(extra_notes)})_")

    if d.get("unmodeledBridgeTerms"):
        lines.append("\n## Unmodeled Rare Bridge Terms `[HEURISTIC]`")
        for ub in d["unmodeledBridgeTerms"][:5]:
            cfiles = ", ".join(f"`{cf}`" for cf in ub.get("candidateFiles", [])[:4])
            lines.append(f"- **`{ub['term']}`** (df={ub.get('df', 0)}) → {cfiles}")
    if d.get("learnedRulesMatched"):
        lines.append("\n## Learned Co-Change Rules (`learnedRulesMatched` · `[HEURISTIC]`)")
        for lm in d["learnedRulesMatched"][:6]:
            lines.append(f"- **`{lm['ruleId']}`** (`{lm['editedFile']}` -> `{lm['missingFile']}`, via `{lm.get('bridge', '')}`)")

    aff_tests = d.get("affectedTests") or []
    if aff_tests:
        lines.append("\n## Affected Tests to Run")
        for at in aff_tests[:6]:
            why_t = "; ".join(at.get("reasons") or [])
            lines.append(f"- [{at['confidence']}] `{at['file']}` ({why_t}) → `{at['runHint']}`")

    why_ctx = d.get("whyContext") or []
    if why_ctx:
        lines.append("\n## Historical Rationale (WHY Context)")
        for wc in why_ctx[:6]:
            if wc.get("source") == "comment":
                lines.append(f"- **[{wc['tag']}]** `{wc['file']}:{wc['line']}` — {wc['summary']}")
            elif wc.get("source") == "adr":
                lines.append(f"- **[ADR]** `{wc['file']}` ({wc.get('matchedSymbol', '')}) — {wc['summary']}")
            elif wc.get("source") == "adr_or_doc_anchor":
                ancs = ", ".join(f"`{a}`" for a in (wc.get("matchedAnchors") or ())[:3])
                lines.append(f"- **[Doc via {ancs}]** `{wc['file']}` — {wc['summary']}")
            elif wc.get("source") == "git_commit_anchor":
                ancs = ", ".join(f"`{a}`" for a in (wc.get("matchedAnchors") or ())[:3])
                lines.append(f"- **[Git `{wc.get('sha', '')}` via {ancs}]** {wc['summary']}")
            else:
                det = f" ({wc['detail']})" if wc.get("detail") else ""
                lines.append(f"- **[Git `{wc.get('sha', '')}` · {wc.get('date', '')}]** {wc['summary']}{det}")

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

    if d.get("blindSpots"):
        lines.append("\n## Static Boundaries & LLM Handoff (`blindSpots`)")
        for bs in d["blindSpots"][:5]:
            samples = bs.get("samples") or bs.get("candidateFiles") or bs.get("targets") or ()
            s_lbl = (" → " + ", ".join(f"`{x}`" for x in samples[:4])) if samples else ""
            lines.append(f"- **`{bs['kind']}`**{s_lbl}: {bs.get('hint', '')}")

    return "\n".join(lines) + "\n"
