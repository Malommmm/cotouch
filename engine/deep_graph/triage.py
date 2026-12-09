"""`triage`: mechanical T0 / T1 / T2 risk tier for a change set (decides radar depth, TLA, handoff)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import anchor_regex, git_changed, git_head, git_untracked, glob_match, read_text
from .query import _entity_nodes, build_traversal_index, expand_smart_bfs
from .scan import compile_archetypes, is_production_source, load_code_graph, state_archetypes_of
from .watermark import impacted_nodes, is_monitored_path, reverse_index, status

DEFAULT_ACTIONS = {
    "T0": ["No radar walk required.", "Run the native gate / `sync --status` before closing out."],
    "T1": ["Read every impacted node; walk only the radar rows those nodes list.",
           "Update impacted nodes, then `verify --strict-100` and `sync --advance-watermark` (ack untouched impacted nodes with a reason)."],
    "T2": ["Walk the FULL radar on every impacted lineage node and write the checklist before editing.",
           "Verify every impacted @tla-spec / state hotspot (via `tlc2.TLC` or optional `tla-state-audit` skill); feed all `query --writers` channels into `Next`; TLC must pass.",
           "If a sibling repo contract changes: issue a focused frontend handoff instead of editing read-only repos.",
           "Delegate per the delegation protocol when impacted nodes > 5."],
}
_RANK = {"T0": 0, "T1": 1, "T2": 2}


def triage(root: Path, prof: dict[str, Any], graph_dir: Path, sib: dict[str, dict[str, Any]],
           files: list[str] | None = None) -> dict[str, Any]:
    cfg = prof.get("triage", {})
    sib_changed: dict[str, list[str]] = {}
    if files is None:
        if (graph_dir / "_meta/graph-state.json").is_file():
            st = status(root, prof, graph_dir, sib)
            files = st.get("primary", {}).get("changedSinceWatermark", [])
            sib_changed = {a: r.get("changedFiles", []) for a, r in st.get("siblings", {}).items() if r.get("changedFiles")}
        else:
            head, _ = git_head(root)
            changed = (git_changed(root, head) or []) if head else []
            files = sorted({r for r in changed + git_untracked(root) if (root / r).is_file()})
    idx = reverse_index(graph_dir, prof)
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    tla_nodes = ({p.relative_to(graph_dir).as_posix() for p in graph_dir.rglob("*.md")
                  if any(m.group(1) == "tla-spec" for m in a_re.finditer(read_text(p)))}
                 if graph_dir.is_dir() else set())
    arch = compile_archetypes(prof)
    cg = load_code_graph(graph_dir)
    t_idx = build_traversal_index(cg) if cg else None
    file_to_ents: dict[str, list[str]] = {}
    if cg:
        for ent, meta in (cg.get("nodes") or {}).items():
            if meta.get("file") and not ent.startswith("fe:"):
                file_to_ents.setdefault(meta["file"], []).append(ent)
    rows = []
    for f in files:
        reasons: list[str] = []
        tier = "T1"
        imp = set(impacted_nodes(root, [f], {}, idx, sib))
        inferred_imp: set[str] = set()
        if not imp and t_idx and f in file_to_ents:
            for ent, (hd, _) in expand_smart_bfs(t_idx, file_to_ents[f], depth=1).items():
                if hd <= 1:
                    inferred_imp.update(_entity_nodes(ent, idx))
        effective_imp = imp | inferred_imp
        if glob_match(f, cfg.get("t2Globs", [])):
            reasons.append("matches triage.t2Globs")
        if cfg.get("t2WhenNodeHasTla", True) and (effective_imp & tla_nodes):
            reasons.append("impacts TLA-anchored node(s): " + ", ".join(sorted(effective_imp & tla_nodes)))
        if cfg.get("t2WhenStateHotspot", True) and (root / f).is_file() and is_production_source(f) and f.endswith((".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue")):
            hit = state_archetypes_of(read_text(root / f), arch)
            if len(hit) >= 2:
                reasons.append("state-machine hotspot: " + ", ".join(hit))
        if reasons:
            tier = "T2"
        elif glob_match(f, cfg.get("t0Globs", [])) and not glob_match(f, cfg.get("t0Except", [])):
            tier, reasons = "T0", ["matches triage.t0Globs"]
        elif not is_monitored_path(f, prof):
            tier, reasons = "T0", ["outside the monitored tree"]
        else:
            reasons.append("monitored source, no T2 trigger")
        row_obj: dict[str, Any] = {"file": f, "tier": tier, "reasons": reasons, "impactedNodes": sorted(imp)}
        if inferred_imp:
            row_obj["inferredNodesViaCodeGraph"] = sorted(inferred_imp)
        rows.append(row_obj)
    for alias, fl in sib_changed.items():
        if cfg.get("t2WhenSiblingChanged", True):
            rows.append({"file": f"{alias}:({len(fl)} files)", "tier": "T2", "reasons": ["sibling repo contract changed"],
                         "impactedNodes": sorted(impacted_nodes(root, [], {alias: fl}, idx, sib))})
    tier = max((r["tier"] for r in rows), key=_RANK.get, default="T0")
    nodes = sorted({n for r in rows for n in r["impactedNodes"]})
    inferred_nodes = sorted({n for r in rows for n in r.get("inferredNodesViaCodeGraph", []) if n not in nodes})
    actions = {**DEFAULT_ACTIONS, **(cfg.get("actions") or {})}
    return {"tier": tier, "fileCount": len(files), "impactedNodes": nodes,
            "inferredImpactNodes": inferred_nodes, "requiredActions": actions[tier],
            "files": sorted(rows, key=lambda r: (-_RANK[r["tier"]], r["file"]))}
