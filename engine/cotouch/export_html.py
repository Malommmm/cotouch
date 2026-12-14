"""`export-html`: standalone, zero-CDN 5-lane full-stack blast-radius & domain-graph explorer."""
from __future__ import annotations

import collections
import html
import json
from pathlib import Path
from typing import Any

from .query import build_traversal_index, expand_smart_bfs, load_graph, resolve_code_target


def _swimlane_of(nid: str, role: str) -> str:
    if nid.startswith(("fe:", "route:", "state:store:")) or role in ("fe_view", "fe_route", "fe_api", "fe_store", "fe_module", "store"):
        return "frontend"
    if nid.startswith(("api:", "perm:")) or role in ("api_endpoint", "external_api", "vo", "permission"):
        return "contract"
    if role in ("controller", "service", "ts_module"):
        return "service"
    if nid.startswith("be:xml:") or role in ("mapper", "mapper_xml", "entity", "convert"):
        return "persistence"
    if nid.startswith(("db:table:", "cache:", "event:", "lock:", "config:")) or role in ("table", "job", "enum", "constants"):
        return "data_bypass"
    return "service"


def _legacy_layer_of(lane: str) -> str:
    return {
        "frontend": "capabilities",
        "contract": "capabilities",
        "service": "flows",
        "persistence": "lineage",
        "data_bypass": "infra",
    }.get(lane, "flows")


def _export_zero_doc_code_graph(
    cg: dict[str, Any],
    name: str,
    out: Path,
    root: Path | None = None,
    focus_targets: list[str] | None = None,
    diff_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw_nodes = cg.get("nodes", {})
    all_raw_edges = cg.get("edges", [])

    # Keep api:* endpoints that act as active cross-stack bridges (FE <-> BE or DTO contract carriers)
    api_deg: collections.Counter[str] = collections.Counter()
    api_has_fe: set[str] = set()
    api_has_dto: set[str] = set()
    for e in all_raw_edges:
        s, t, r = e["source"], e["target"], e["relation"]
        if t.startswith("api:") and r == "CALLS_HTTP":
            api_has_fe.add(t)
            api_deg[t] += 2
        elif s.startswith("api:") and r in ("RETURNS_DTO", "ACCEPTS_DTO"):
            api_has_dto.add(s)
            api_deg[s] += 1
        elif s.startswith("api:") and r == "HANDLED_BY":
            api_deg[s] += 1

    active_apis = api_has_fe | api_has_dto
    raw_edges: list[dict[str, Any]] = []
    for e in all_raw_edges:
        s, t, r = e["source"], e["target"], e["relation"]
        if (s.startswith("api:") and s not in active_apis) or (t.startswith("api:") and t not in active_apis):
            continue
        if s != t:
            raw_edges.append({"source": s, "target": t, "relation": r})

    in_deg: dict[str, int] = {}
    out_deg: dict[str, int] = {}
    all_ids: set[str] = set()
    for e in raw_edges:
        s, t = e["source"], e["target"]
        out_deg[s] = out_deg.get(s, 0) + 1
        in_deg[t] = in_deg.get(t, 0) + 1
        all_ids.add(s)
        all_ids.add(t)
    for nid in raw_nodes:
        if not nid.startswith("api:") or nid in active_apis:
            all_ids.add(nid)

    # Map check-diff findings by file first so alert nodes are guaranteed inclusion
    findings_by_file: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    raw_findings = (diff_report or {}).get("findings") or []
    for fd in raw_findings:
        if fd.get("missingFile"):
            findings_by_file[fd["missingFile"]].append(fd)
        if fd.get("editedFile"):
            findings_by_file[fd["editedFile"]].append(fd)

    alert_ids: set[str] = set()
    for nid, meta in raw_nodes.items():
        if meta.get("file") and meta["file"] in findings_by_file:
            alert_ids.add(nid)

    # Resolve focus / diff seed entities so they + their neighborhood are guaranteed to be included and highlighted
    focus_seed_ids: set[str] = set()
    blast_ids: set[str] = set()
    ents_list = sorted(raw_nodes.keys())
    targets_to_resolve = list(focus_targets or [])
    if diff_report:
        targets_to_resolve.extend(diff_report.get("changedFiles") or [])
    if targets_to_resolve:
        t_idx = build_traversal_index(cg)
        for tgt in targets_to_resolve:
            resolved = resolve_code_target(tgt, ents_list, raw_nodes, root=root)
            for sn in resolved["seeds"]:
                focus_seed_ids.add(sn)
        if focus_seed_ids:
            expanded = expand_smart_bfs(t_idx, sorted(focus_seed_ids), depth=2, hub_cap=20, table_hub_cap=12, hop2_cap=35)
            blast_ids = set(expanded.keys()) | alert_ids
            # Pull active api:* bridges directly touching focused/alert/blast nodes (prefer FE-linked endpoints)
            for e in raw_edges:
                if e["source"] in blast_ids and e["target"].startswith("api:"):
                    if e["target"] in api_has_fe or e["source"] in focus_seed_ids or e["source"] in alert_ids:
                        blast_ids.add(e["target"])
                elif e["target"] in blast_ids and e["source"].startswith("api:"):
                    if e["source"] in api_has_fe or e["target"] in focus_seed_ids or e["target"] in alert_ids:
                        blast_ids.add(e["source"])

    def _lane_of_id(nid: str) -> str:
        meta = raw_nodes.get(nid) or {}
        role = meta.get("role") or (
            "table" if nid.startswith("db:table:") else (
                "store" if nid.startswith("state:store:") else (
                    "api_endpoint" if nid.startswith("api:") else "code"
                )
            )
        )
        return _swimlane_of(nid, role)

    def _is_bypass_id(nid: str) -> bool:
        meta = raw_nodes.get(nid) or {}
        role = meta.get("role") or (
            "table" if nid.startswith("db:table:") else (
                "store" if nid.startswith("state:store:") else (
                    "api_endpoint" if nid.startswith("api:") else "code"
                )
            )
        )
        non_bypass_roles = {
            "entity", "vo", "table", "mapper", "mapper_xml",
            "api_endpoint", "external_api", "fe_api", "fe_view", "fe_route",
        }
        if role == "job":
            return True
        if role in non_bypass_roles:
            return False
        return any(x in nid.lower() for x in ("task", "job", "receiver", "listener", "consumer", "guard"))

    # Keep swimlanes balanced; when focusing on a diff or target, avoid flooding the view with unrelated nodes
    has_focus_or_diff = bool(focus_seed_ids or alert_ids)
    cap = 75 if has_focus_or_diff else 150
    lane_caps = (
        {"frontend": 18, "contract": 20, "service": 18, "persistence": 18, "data_bypass": 14}
        if has_focus_or_diff
        else {"frontend": 32, "contract": 38, "service": 32, "persistence": 32, "data_bypass": 24}
    )
    lane_counts: collections.Counter[str] = collections.Counter()
    ranked_ids: list[str] = []
    chosen: set[str] = set()

    def _try_add(nid: str, force: bool = False) -> None:
        if nid in chosen or nid not in all_ids:
            return
        ln = _lane_of_id(nid)
        if not force and (len(ranked_ids) >= cap or lane_counts[ln] >= lane_caps.get(ln, 32)):
            return
        chosen.add(nid)
        ranked_ids.append(nid)
        lane_counts[ln] += 1

    # Tier 1: focused seeds and alert nodes (always included)
    for nid in sorted(focus_seed_ids):
        _try_add(nid, force=True)
    for nid in sorted(alert_ids - focus_seed_ids):
        _try_add(nid, force=True)

    # Tier 2: blast neighborhood prioritized by bypass/FE/connectedness
    blast_ordered = sorted(
        blast_ids - chosen,
        key=lambda n: (
            0 if _is_bypass_id(n) else (1 if n.startswith(("fe:", "db:table:", "state:store:")) else (2 if n in api_has_fe else 3)),
            -(in_deg.get(n, 0) * 2 + out_deg.get(n, 0)),
            n,
        ),
    )
    for nid in blast_ordered:
        _try_add(nid)

    # Tier 3: round-robin balanced fill across lanes from remaining graph
    # When focusing on a diff/symbol with an already informative blast neighborhood (>=18 nodes), keep it crisp!
    fill_target = min(cap, 32) if has_focus_or_diff else cap
    if len(ranked_ids) < fill_target:
        rest_by_lane: dict[str, list[str]] = collections.defaultdict(list)
        for n in all_ids:
            if n not in chosen:
                rest_by_lane[_lane_of_id(n)].append(n)
        for ln, arr in rest_by_lane.items():
            arr.sort(
                key=lambda n: (
                    0 if _is_bypass_id(n) else (1 if n in api_has_fe or n.startswith("fe:") else 2),
                    -(in_deg.get(n, 0) * 2 + out_deg.get(n, 0)),
                    n,
                )
            )
        lane_order = ["frontend", "data_bypass", "service", "persistence", "contract"]
        while len(ranked_ids) < fill_target:
            progressed = False
            for ln in lane_order:
                arr = rest_by_lane.get(ln)
                while arr and len(ranked_ids) < fill_target and lane_counts[ln] < lane_caps[ln]:
                    cand = arr.pop(0)
                    if cand not in chosen:
                        _try_add(cand)
                        progressed = True
                        break
            if not progressed:
                break

    keep = set(ranked_ids)

    edges: list[dict[str, Any]] = []
    seen_e: set[tuple[str, str, str]] = set()
    kin: dict[str, int] = {n: 0 for n in keep}
    kout: dict[str, int] = {n: 0 for n in keep}
    for e in raw_edges:
        s, t, r = e["source"], e["target"], e.get("relation", "DEPENDS_ON")
        if s in keep and t in keep and s != t and (s, t, r) not in seen_e:
            seen_e.add((s, t, r))
            edges.append({"source": s, "target": t, "relation": r})
            kout[s] += 1
            kin[t] += 1

    nodes: list[dict[str, Any]] = []
    for nid in ranked_ids:
        meta = raw_nodes.get(nid) or {}
        role = meta.get("role") or (
            "table" if nid.startswith("db:table:") else (
                "store" if nid.startswith("state:store:") else (
                    "api_endpoint" if nid.startswith("api:") else "code"
                )
            )
        )
        lane = _swimlane_of(nid, role)
        is_bypass = _is_bypass_id(nid)
        if nid.startswith("api:"):
            label = nid[4:]
        else:
            tail = nid.split(":", 2)[-1] if nid.count(":") >= 2 else nid.split(":", 1)[-1]
            if "/" in tail and not nid.startswith("route:"):
                p_tail = Path(tail)
                if p_tail.name.lower() in {"index.vue", "index.ts", "index.js", "index.tsx", "index.jsx", "page.tsx", "page.ts", "route.ts", "route.js", "__init__.py"} and p_tail.parent.name:
                    label = f"{p_tail.parent.name}/{p_tail.name}"
                else:
                    label = p_tail.name
            else:
                label = tail
        f_path = meta.get("file", "")
        node_findings = findings_by_file.get(f_path, [])
        has_high_alert = any(f.get("severity") == "HIGH" for f in node_findings)
        anchors = [f"role:{role}", f"lane:{lane}"]
        if f_path:
            anchors.append(f"file:{f_path}")
        if meta.get("table"):
            anchors.append(f"table:{meta['table']}")
        if nid.startswith("db:table:"):
            cols = (cg.get("tables") or {}).get(nid[9:], [])
            anchors.extend(f"col:{c}" for c in cols[:24])
        if meta.get("responseTypes"):
            anchors.extend(f"returns:{rt}" for rt in meta["responseTypes"])
        if meta.get("requestTypes"):
            anchors.extend(f"accepts:{qt}" for qt in meta["requestTypes"])
        if meta.get("fields"):
            anchors.extend(f"field:{f['name']}" + (" (required)" if f.get("required") else "") for f in meta["fields"][:24])
        if meta.get("uiFields"):
            anchors.extend(f"ui-bind:{uf}" for uf in meta["uiFields"][:24])
        radar_msgs = [f"[{f['severity']}] {f['code']}: {f['message']}" for f in node_findings]
        nodes.append({
            "id": nid,
            "label": label[:36],
            "title": f"{label} ({role})",
            "role": role,
            "lane": lane,
            "layer": _legacy_layer_of(lane),
            "file": f_path,
            "isBypass": bool(is_bypass),
            "isFocus": nid in focus_seed_ids,
            "inBlast": nid in blast_ids,
            "status": "ALERT_HIGH" if has_high_alert else ("ALERT_MED" if node_findings else "ACTIVE"),
            "driftTags": [f["code"] for f in node_findings],
            "degree": kin[nid] + kout[nid],
            "inDegree": kin[nid],
            "outDegree": kout[nid],
            "anchors": anchors,
            "tlaSpecs": [],
            "radar": radar_msgs,
        })

    degs = sorted((n["inDegree"] * 2 + n["outDegree"] for n in nodes), reverse=True)
    th = degs[min(7, len(degs) - 1)] if degs else 999
    for n in nodes:
        n["isGodNode"] = (n["inDegree"] * 2 + n["outDegree"]) >= th and n["degree"] >= 3

    # Build quick-jump presets (focused seed, alert targets, bypass writers, top FE page & DB table)
    presets: list[dict[str, str]] = []
    seen_preset: set[str] = set()

    def _add_preset(nid: str, tag: str, label: str) -> None:
        if nid in keep and nid not in seen_preset and len(presets) < 6:
            seen_preset.add(nid)
            presets.append({"id": nid, "tag": tag, "label": label})

    for n in nodes:
        if n["isFocus"]:
            _add_preset(n["id"], "SEED", n["label"])
    for n in nodes:
        if n["status"] == "ALERT_HIGH" and n["lane"] == "frontend":
            _add_preset(n["id"], "FE ALERT", n["label"])
    for n in nodes:
        if n["status"] == "ALERT_HIGH" and n["lane"] != "frontend":
            _add_preset(n["id"], "ALERT", n["label"])
    for n in nodes:
        if n["isBypass"]:
            _add_preset(n["id"], "BYPASS", n["label"])
    for n in nodes:
        if n["lane"] == "data_bypass" and n["role"] == "table":
            _add_preset(n["id"], "TABLE", n["label"])
    for n in nodes:
        if n["lane"] == "frontend":
            _add_preset(n["id"], "FRONTEND", n["label"])

    # Suggest a default cross-stack trace pair (Frontend -> DB table) when both exist
    trace_pair: list[str] = []
    fe_cands = [n for n in nodes if n["lane"] == "frontend" and n["degree"] > 0]
    fe_cands.sort(key=lambda n: (0 if n["status"] == "ALERT_HIGH" else 1, -n["degree"]))
    tbl_cands = [n for n in nodes if n["role"] == "table" and n["degree"] > 0]
    tbl_cands.sort(key=lambda n: -n["degree"])
    if fe_cands and tbl_cands:
        trace_pair = [fe_cands[0]["id"], tbl_cands[0]["id"]]

    diff_meta: dict[str, Any] | None = None
    if diff_report is not None:
        diff_meta = {
            "enabled": True,
            "changedFileCount": int(diff_report.get("changedFileCount") or len(diff_report.get("changedFiles") or [])),
            "highCount": int(diff_report.get("highCount") or 0),
            "mediumCount": int(diff_report.get("mediumCount") or 0),
        }

    payload = {
        "mode": "swimlane",
        "focusIds": sorted(focus_seed_ids),
        "findings": raw_findings[:20],
        "diffMeta": diff_meta,
        "presets": presets,
        "tracePair": trace_pair,
        "summary": {
            "totalNodes": len(nodes),
            "totalEdges": len(edges),
            "bypassCount": sum(1 for n in nodes if n["isBypass"]),
            "alertCount": sum(1 for n in nodes if n["status"] != "ACTIVE"),
            "laneCounts": dict(collections.Counter(n["lane"] for n in nodes)),
        },
        "nodes": nodes,
        "edges": edges,
    }
    tpl = (Path(__file__).parent / "graph_template.html").read_text(encoding="utf-8")
    doc = (
        tpl.replace("__DATA_JSON__", json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"))
        .replace("__TITLE__", html.escape(f"{name} — CoTouch Full-Stack Blast Radius Lens ({len(nodes)} Entities)"))
        .replace("__HEADING__", html.escape(f"{name} · CoTouch Lens"))
        .replace("__NODE_COUNT__", str(len(nodes)))
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8", newline="\n")
    return {
        "exportedHtml": str(out),
        "mode": "zero-doc-code-graph",
        "nodeCount": len(nodes),
        "edgeCount": len(edges),
        "focusedSeeds": sorted(focus_seed_ids),
    }


def export_html(
    graph_dir: Path,
    prof: dict[str, Any],
    out: Path,
    code_graph: dict[str, Any] | None = None,
    root: Path | None = None,
    focus_targets: list[str] | None = None,
    diff_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    g = load_graph(graph_dir, prof)
    nodes, edges, seen = [], [], set()
    if not focus_targets and diff_report is None:
        for rel, i in g["nodes"].items():
            if rel == "README.md":
                continue
            layer = rel.split("/", 1)[0] if "/" in rel else "flows"
            if layer not in ("capabilities", "flows", "lineage", "infra", "ledgers"):
                layer = "flows"
            nodes.append({
                "id": rel, "label": Path(rel).stem, "title": i["title"],
                "layer": layer,
                "lane": layer,
                "status": i["status"], "driftTags": i["driftTags"],
                "degree": len(g["in"][rel]) + len(g["out"][rel]),
                "inDegree": len(g["in"][rel]), "outDegree": len(g["out"][rel]),
                "anchors": i["anchors"], "tlaSpecs": i["tlaSpecs"], "radar": i["radarLines"],
            })
    name = prof.get("projectName") or "Project"
    if not nodes and code_graph is not None:
        return _export_zero_doc_code_graph(
            code_graph, name, out, root=root, focus_targets=focus_targets, diff_report=diff_report
        )
    ids = {n["id"] for n in nodes}
    for u, vs in g["out"].items():
        for v in vs:
            if u in ids and v in ids and (u, v) not in seen:
                seen.add((u, v))
                edges.append({"source": u, "target": v, "relation": "LINKS"})
    degs = sorted((n["inDegree"] * 2 + n["outDegree"] for n in nodes), reverse=True)
    th = degs[min(7, len(degs) - 1)] if degs else 999
    for n in nodes:
        n["isGodNode"] = (n["inDegree"] * 2 + n["outDegree"]) >= th and n["degree"] >= 3

    # Build quick-jump presets & summary for doc mode (drifts, ledgers, top hubs across layers)
    doc_presets: list[dict[str, str]] = []
    seen_p: set[str] = set()

    def _add_doc_preset(nid: str, tag: str, label: str) -> None:
        if nid in ids and nid not in seen_p and len(doc_presets) < 6:
            seen_p.add(nid)
            doc_presets.append({"id": nid, "tag": tag, "label": label})

    for n in sorted(nodes, key=lambda x: -x["degree"]):
        if n["driftTags"] or n["status"] != "ACTIVE":
            _add_doc_preset(n["id"], "DRIFT", n["label"])
    for n in sorted(nodes, key=lambda x: -x["degree"]):
        if n["layer"] == "ledgers":
            _add_doc_preset(n["id"], "LEDGER", n["label"])
    for n in sorted(nodes, key=lambda x: -x["degree"]):
        if n["isGodNode"]:
            _add_doc_preset(n["id"], n["layer"].upper()[:6], n["label"])

    cap_cands = sorted([n for n in nodes if n["layer"] == "capabilities" and n["degree"] > 0], key=lambda x: -x["degree"])
    lin_cands = sorted([n for n in nodes if n["layer"] in ("lineage", "infra") and n["degree"] > 0], key=lambda x: -x["degree"])
    doc_trace = [cap_cands[0]["id"], lin_cands[0]["id"]] if (cap_cands and lin_cands) else []

    doc_payload = {
        "mode": "doc",
        "presets": doc_presets,
        "tracePair": doc_trace,
        "summary": {
            "totalNodes": len(nodes),
            "totalEdges": len(edges),
            "bypassCount": 0,
            "alertCount": sum(1 for n in nodes if n["status"] != "ACTIVE" or bool(n["driftTags"])),
            "laneCounts": dict(collections.Counter(n["layer"] for n in nodes)),
        },
        "nodes": nodes,
        "edges": edges,
    }
    tpl = (Path(__file__).parent / "graph_template.html").read_text(encoding="utf-8")
    doc = (
        tpl.replace("__DATA_JSON__", json.dumps(doc_payload, ensure_ascii=False).replace("</", "<\\/"))
        .replace("__TITLE__", html.escape(f"{name} Domain Graph ({len(nodes)} Nodes)"))
        .replace("__HEADING__", html.escape(f"{name} · CoTouch Domain Graph"))
        .replace("__NODE_COUNT__", str(len(nodes)))
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8", newline="\n")
    return {"exportedHtml": str(out), "mode": "doc", "nodeCount": len(nodes), "edgeCount": len(edges)}
