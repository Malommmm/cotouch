"""`brief`: one-shot, token-compact anti-omission briefing for AI coding agents (works in Zero-Doc & Full modes)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import git_changed, git_head, git_untracked
from .query import code_neighbors, load_graph, run_query, run_writers_query
from .triage import triage
from .watermark import reverse_index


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

    file_candidates = [t for t in resolved_targets if (root / t).is_file()] or diff_files
    tr = triage(root, prof, graph_dir, sib, files=file_candidates) if file_candidates else {
        "tier": "T1", "fileCount": 0, "impactedNodes": [], "inferredImpactNodes": [], "requiredActions": [], "files": [],
    }

    idx = reverse_index(graph_dir, prof)
    g = load_graph(graph_dir, prof)
    has_docs = any(k != "README.md" for k in g["nodes"])

    coupled: dict[str, dict[str, Any]] = {}
    touched_tables: set[str] = set()
    touched_stores: set[str] = set()
    doc_hits: dict[str, dict[str, Any]] = {}

    for tgt in resolved_targets[:12]:
        term = Path(tgt).stem if ("/" in tgt or "\\" in tgt) and (root / tgt).is_file() else tgt
        if len(term.strip()) < 3:
            continue
        qres = run_query(graph_dir, prof, impact=term, code_graph=cg, depth=depth)
        for dn in qres.get("docNodes", []):
            doc_hits.setdefault(dn["node"], dn)
        cgr = qres.get("codeGraph") or code_neighbors(cg, term, idx, depth=depth)
        for nb in cgr.get("neighbors", []):
            ent = nb["entity"]
            if ent.startswith("db:table:"):
                touched_tables.add(ent[9:])
            elif ent.startswith("state:store:"):
                touched_stores.add(ent[12:])
            else:
                coupled.setdefault(ent, nb)

    # Also inspect direct table/store edges of coupled hop-0/hop-1 nodes
    seed_ents = {e for e, nb in coupled.items() if nb.get("hop", 9) <= 1}
    for edge in cg.get("edges", []):
        if edge["source"] in seed_ents:
            if edge["target"].startswith("db:table:"):
                touched_tables.add(edge["target"][9:])
            elif edge["target"].startswith("state:store:"):
                touched_stores.add(edge["target"][12:])

    table_writers = [run_writers_query(graph_dir, prof, f"db:table:{t}", cg) for t in sorted(touched_tables)[:6]]
    store_writers = [run_writers_query(graph_dir, prof, f"state:store:{s}", cg) for s in sorted(touched_stores)[:6]]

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

    data = {
        "schemaVersion": 1,
        "ok": True,
        "mode": "full-graph" if has_docs else "zero-doc",
        "targets": resolved_targets,
        "tier": tr["tier"],
        "triageFiles": tr.get("files", []),
        "coupledTouchpoints": list(coupled.values())[:30],
        "tableWriteChannels": [w for w in table_writers if w.get("found")],
        "storeWriteChannels": [w for w in store_writers if w.get("found")],
        "docNodes": list(doc_hits.values())[:8],
        "rules": rules[:15],
        "tlaSpecs": sorted(tla_specs),
        "radarItems": [{"node": n, "line": ln} for n, ln in radars[:15]],
    }
    data["markdown"] = render_brief_markdown(data)
    return data


def render_brief_markdown(d: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# deep-graph Guardrail Brief ({d['mode']} | Tier: {d['tier']})",
        f"- **Targets**: {', '.join(f'`{t}`' for t in d['targets']) or '_(working tree clean)_'}",
    ]
    hotspots = [f"`{r['file']}` ({'; '.join(r['reasons'])})" for r in d.get("triageFiles", []) if r.get("tier") == "T2"]
    if hotspots:
        lines.append(f"- **High-Risk Triggers**: {', '.join(hotspots[:6])}")
    if d.get("tlaSpecs"):
        lines.append(f"- **TLA+ Safety Invariants**: {', '.join(f'`{t}`' for t in d['tlaSpecs'])}")

    tps = d.get("coupledTouchpoints", [])
    if tps:
        lines.append("\n## Coupled Code & Contract Touchpoints")
        for nb in tps[:18]:
            loc = f" (`{nb['file']}`)" if nb.get("file") else ""
            role = f" [{nb['role']}]" if nb.get("role") else ""
            lines.append(f"- [hop {nb['hop']} via `{nb['via']}`] `{nb['entity']}`{role}{loc}")

    tws = d.get("tableWriteChannels", [])
    if tws:
        lines.append("\n## Shared Table Writers & Bypass Channels")
        for w in tws:
            tbl = ", ".join(w.get("tables", []))
            norm = ", ".join(f"`{x['entity']}`" for x in w.get("normalWriters", [])[:6]) or "_none_"
            byp = ", ".join(f"`{x['entity']}`" for x in w.get("bypassAndAsyncWriters", [])[:6]) or "_none_"
            lines.append(f"- **Table `{tbl}`** — normal writers: {norm}; async/bypass writers: {byp}")

    sws = d.get("storeWriteChannels", [])
    if sws:
        lines.append("\n## Frontend Store Writers & Async Mutators")
        for w in sws:
            st = ", ".join(w.get("stores", []))
            norm = ", ".join(f"`{x['entity']}`" for x in w.get("normalWriters", [])[:6]) or "_none_"
            byp = ", ".join(f"`{x['entity']}`" for x in w.get("bypassAndAsyncWriters", [])[:6]) or "_none_"
            lines.append(f"- **Store `{st}`** — normal writers: {norm}; guard/interceptor/async writers: {byp}")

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
