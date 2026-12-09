"""`export-html`: standalone, zero-CDN interactive explorer (template: graph_template.html)."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .query import load_graph


def _code_layer_of(nid: str, role: str) -> str:
    if nid.startswith(("db:table:", "state:store:")) or role in ("entity", "vo", "store", "fe_store"):
        return "lineage"
    if nid.startswith("route:") or role in ("controller", "fe_route", "fe_view", "fe_api"):
        return "capabilities"
    if role in ("job", "external_api", "enum"):
        return "infra"
    return "flows"


def _export_zero_doc_code_graph(cg: dict[str, Any], name: str, out: Path) -> dict[str, Any]:
    raw_nodes = cg.get("nodes", {})
    raw_edges = [e for e in cg.get("edges", []) if not e["source"].startswith("api:") and not e["target"].startswith("api:")]
    # Bridge through `api:*` nodes so FE -> API -> Controller renders as a clean edge in code-graph explorer
    api_callers: dict[str, list[str]] = {}
    api_handlers: dict[str, list[str]] = {}
    for e in cg.get("edges", []):
        if e["relation"] == "CALLS_HTTP" and e["target"].startswith("api:"):
            api_callers.setdefault(e["target"], []).append(e["source"])
        elif e["relation"] == "HANDLED_BY" and e["source"].startswith("api:"):
            api_handlers.setdefault(e["source"], []).append(e["target"])
    for api_id, callers in api_callers.items():
        handlers = api_handlers.get(api_id, [])
        if handlers:
            for c in callers:
                for h in handlers:
                    raw_edges.append({"source": c, "target": h, "relation": "CALLS_HTTP"})
        else:
            for c in callers:
                raw_edges.append({"source": c, "target": api_id, "relation": "CALLS_HTTP"})

    in_deg: dict[str, int] = {}
    out_deg: dict[str, int] = {}
    all_ids: set[str] = set()
    for e in raw_edges:
        s, t = e["source"], e["target"]
        if s == t:
            continue
        out_deg[s] = out_deg.get(s, 0) + 1
        in_deg[t] = in_deg.get(t, 0) + 1
        all_ids.add(s)
        all_ids.add(t)
    for nid in raw_nodes:
        if not nid.startswith("api:"):
            all_ids.add(nid)

    ranked_ids = sorted(all_ids, key=lambda n: (-(in_deg.get(n, 0) * 2 + out_deg.get(n, 0)), n))[:180]
    keep = set(ranked_ids)
    edges = []
    seen_e: set[tuple[str, str]] = set()
    kin: dict[str, int] = {n: 0 for n in keep}
    kout: dict[str, int] = {n: 0 for n in keep}
    for e in raw_edges:
        s, t = e["source"], e["target"]
        if s in keep and t in keep and s != t and (s, t) not in seen_e:
            seen_e.add((s, t))
            edges.append({"source": s, "target": t})
            kout[s] += 1
            kin[t] += 1

    nodes = []
    for nid in ranked_ids:
        meta = raw_nodes.get(nid) or {}
        role = meta.get("role") or ("table" if nid.startswith("db:table:") else ("store" if nid.startswith("state:store:") else "code"))
        tail = nid.split(":", 2)[-1] if nid.count(":") >= 2 else nid.split(":", 1)[-1]
        label = Path(tail).name if "/" in tail and not nid.startswith(("route:", "api:")) else tail
        anchors = [f"role:{role}"]
        if meta.get("file"):
            anchors.append(f"file:{meta['file']}")
        if meta.get("table"):
            anchors.append(f"table:{meta['table']}")
        if nid.startswith("db:table:"):
            cols = (cg.get("tables") or {}).get(nid[9:], [])
            anchors.extend(f"col:{c}" for c in cols[:20])
        nodes.append({
            "id": nid,
            "label": label[:32],
            "title": f"{label} ({role})",
            "layer": _code_layer_of(nid, role),
            "status": "ACTIVE",
            "driftTags": [],
            "degree": kin[nid] + kout[nid],
            "inDegree": kin[nid],
            "outDegree": kout[nid],
            "anchors": anchors,
            "tlaSpecs": [],
            "radar": [],
        })
    degs = sorted((n["inDegree"] * 2 + n["outDegree"] for n in nodes), reverse=True)
    th = degs[min(7, len(degs) - 1)] if degs else 999
    for n in nodes:
        n["isGodNode"] = (n["inDegree"] * 2 + n["outDegree"]) >= th and n["degree"] >= 3
    tpl = (Path(__file__).parent / "graph_template.html").read_text(encoding="utf-8")
    doc = (tpl.replace("__DATA_JSON__", json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False).replace("</", "<\\/"))
              .replace("__TITLE__", html.escape(f"{name} Code & Contract Lineage ({len(nodes)} Entities)"))
              .replace("__HEADING__", html.escape(f"{name} Code & Contract Lineage (Zero-Doc Mode)"))
              .replace("__NODE_COUNT__", str(len(nodes))))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8", newline="\n")
    return {"exportedHtml": str(out), "mode": "zero-doc-code-graph", "nodeCount": len(nodes), "edgeCount": len(edges)}


def export_html(graph_dir: Path, prof: dict[str, Any], out: Path, code_graph: dict[str, Any] | None = None) -> dict[str, Any]:
    g = load_graph(graph_dir, prof)
    nodes, edges, seen = [], [], set()
    for rel, i in g["nodes"].items():
        if rel == "README.md":
            continue
        nodes.append({"id": rel, "label": Path(rel).stem, "title": i["title"], "layer": rel.split("/", 1)[0] if "/" in rel else "root",
                      "status": i["status"], "driftTags": i["driftTags"], "degree": len(g["in"][rel]) + len(g["out"][rel]),
                      "inDegree": len(g["in"][rel]), "outDegree": len(g["out"][rel]), "anchors": i["anchors"],
                      "tlaSpecs": i["tlaSpecs"], "radar": i["radarLines"]})
    name = prof.get("projectName") or "Project"
    if not nodes and code_graph is not None:
        return _export_zero_doc_code_graph(code_graph, name, out)
    ids = {n["id"] for n in nodes}
    for u, vs in g["out"].items():
        for v in vs:
            if u in ids and v in ids and (u, v) not in seen:
                seen.add((u, v))
                edges.append({"source": u, "target": v})
    degs = sorted((n["inDegree"] * 2 + n["outDegree"] for n in nodes), reverse=True)
    th = degs[min(7, len(degs) - 1)] if degs else 999
    for n in nodes:
        n["isGodNode"] = (n["inDegree"] * 2 + n["outDegree"]) >= th and n["degree"] >= 3
    name = prof.get("projectName") or "Project"
    tpl = (Path(__file__).parent / "graph_template.html").read_text(encoding="utf-8")
    doc = (tpl.replace("__DATA_JSON__", json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False).replace("</", "<\\/"))
              .replace("__TITLE__", html.escape(f"{name} Domain Graph ({len(nodes)} Nodes)"))
              .replace("__HEADING__", html.escape(f"{name} Domain Graph"))
              .replace("__NODE_COUNT__", str(len(nodes))))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8", newline="\n")
    return {"exportedHtml": str(out), "nodeCount": len(nodes), "edgeCount": len(edges)}
