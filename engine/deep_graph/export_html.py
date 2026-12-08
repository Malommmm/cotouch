"""`export-html`: standalone, zero-CDN interactive explorer (template: graph_template.html)."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .query import load_graph


def export_html(graph_dir: Path, prof: dict[str, Any], out: Path) -> dict[str, Any]:
    g = load_graph(graph_dir, prof)
    nodes, edges, seen = [], [], set()
    for rel, i in g["nodes"].items():
        if rel == "README.md":
            continue
        nodes.append({"id": rel, "label": Path(rel).stem, "title": i["title"], "layer": rel.split("/", 1)[0] if "/" in rel else "root",
                      "status": i["status"], "driftTags": i["driftTags"], "degree": len(g["in"][rel]) + len(g["out"][rel]),
                      "inDegree": len(g["in"][rel]), "outDegree": len(g["out"][rel]), "anchors": i["anchors"],
                      "tlaSpecs": i["tlaSpecs"], "radar": i["radarLines"]})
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
