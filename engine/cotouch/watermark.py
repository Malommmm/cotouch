"""Watermark: content fingerprints (monitored code, graph content, gate engine), impact analysis,
and the guarded `advance` (strict verify + impacted-node ack + gate re-pin)."""
from __future__ import annotations

import collections
import datetime
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import ENGINE_NAME, FINGERPRINT_ALGO, STATE_SCHEMA_VERSION, __version__
from .common import (anchor_regex, file_digest, fingerprint, fp_skip, fp_walk, git_changed, git_head,
                     git_untracked, read_text)

STATE_REL = "_meta/graph-state.json"
GRAPH_GENERATED = {"_meta/graph-state.json", "_meta/code-graph.json", "_meta/scan-cache.json"}
GRAPH_EXTS = {".md", ".json"}
GATE_EXTS = {".py", ".html", ".json"}
DEFAULT_STRUCTURAL_EXTS = (".sql", ".prisma", ".tla", ".bpmn", ".docx")
WEAK_ACK_REASONS = {"ok", "none", "n/a", "na", "no change", "unchanged", "pass", "skip", "无影响", "无需修改", "无需更新", "不涉及"}


def check_ack_quality(used_acks: dict[str, str]) -> list[str]:
    warns: list[str] = []
    by_reason: dict[str, list[str]] = collections.defaultdict(list)
    for node, reason in sorted(used_acks.items()):
        rc = reason.strip()
        by_reason[rc.lower()].append(node)
        if len(rc) < 8 or rc.lower() in WEAK_ACK_REASONS:
            warns.append(f"WEAK_ACK_REASON [{node}]: '{rc}' is too brief/generic; state specifically why the node's rules remain accurate")
    for rlow, nodes in by_reason.items():
        if len(nodes) >= 3:
            warns.append(f"DUPLICATE_BULK_ACK [{', '.join(nodes)}]: identical ack reason repeated across {len(nodes)} nodes")
    return warns


def _ext(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _graph_rel(prof: dict[str, Any]) -> str:
    return prof["graphDir"].strip("/")


def gate_rels(root: Path, prof: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if prof.get("engineDir"):
        out += [r for r in fp_walk(root, prof["engineDir"].strip("/")) if _ext(r) in GATE_EXTS]
    out += [g for g in prof.get("gateFiles", []) if (root / g).is_file() and not fp_skip(g)]
    return sorted(set(out))


def _exempt(prof: dict[str, Any]) -> tuple[str, ...]:
    ex = list(prof.get("exemptPrefixes", [])) + [_graph_rel(prof) + "/"]
    if prof.get("engineDir"):
        ex.append(prof["engineDir"].strip("/") + "/")
    ex += list(prof.get("gateFiles", []))
    return tuple(ex)


def is_monitored_path(rel: str, prof: dict[str, Any]) -> bool:
    if fp_skip(rel) or any(rel == e or rel.startswith(e) for e in _exempt(prof)):
        return False
    if rel in prof.get("monitoredFiles", []):
        return True
    exts = {e.lower() for e in prof.get("monitoredExtensions", [])}
    return _ext(rel) in exts and any(rel.startswith(d.strip("/") + "/") for d in prof.get("monitoredDirs", []))


def monitored_rels(root: Path, prof: dict[str, Any]) -> list[str]:
    out = {r for d in prof.get("monitoredDirs", []) for r in fp_walk(root, d.strip("/")) if is_monitored_path(r, prof)}
    out |= {f for f in prof.get("monitoredFiles", []) if (root / f).is_file() and is_monitored_path(f, prof)}
    return sorted(out)


def graph_rels(root: Path, prof: dict[str, Any]) -> list[str]:
    g = _graph_rel(prof)
    return [r for r in fp_walk(root, g) if _ext(r) in GRAPH_EXTS and r[len(g) + 1:] not in GRAPH_GENERATED]


def compute_structural_surface_fingerprint(inv: dict[str, Any]) -> str:
    """Hash only the architectural contract surface so internal logic edits do not conflict on PRs."""
    from .scan import normalize_url
    lines: set[str] = set()
    for ep in inv.get("endpoints", []):
        lines.add(f"ep:{ep['method']} {normalize_url(ep['path'], [])}\t{ep['file']}")
    for rpath, rinfo in sorted((inv.get("feRoutes") or {}).items()):
        lines.add(f"fe_route:{rpath}\t{rinfo.get('viewFile', '')}\t{rinfo.get('name', '')}")
    for t, cols in sorted((inv.get("tables") or {}).items()):
        lines.add(f"table:{t}\t{','.join(sorted(cols))}")
    for v in sorted(inv.get("views") or ()):
        lines.add(f"view:{v}")
    for sid, sinfo in sorted((inv.get("feStores") or {}).items()):
        lines.add(f"store:{sid}\t{sinfo.get('framework', '')}:{sinfo.get('hook', '')}:{sinfo.get('file', '')}")
    for nid, meta in sorted((inv.get("entityNodes") or {}).items()):
        role = meta.get("role", "")
        if role in ("entity", "vo", "fe_store", "fe_api", "fe_module") and meta.get("fields"):
            flds = ",".join(sorted(f"{f['name']}={f['column']}" for f in meta["fields"]))
            lines.add(f"fields:{nid}\t{role}\t{meta.get('table', '')}\t{flds}")
    for e in inv.get("edges", []):
        if e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE", "MAPS_TABLE", "WRITES_STORE", "MAPS_STORE", "CALLS_HTTP", "HANDLED_BY"):
            lines.add(f"edge:{e['source']}\t{e['relation']}\t{e['target']}")
    for tname, ti in sorted((inv.get("tla") or {}).items()):
        lines.add(f"tla:{tname}\t{','.join(sorted(ti.get('invariants') or ()))}")
    payload = "\n".join(sorted(lines)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_fingerprints(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None = None,
    inv: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mode = prof.get("watermarkMode", "strict-tree")
    mon, gra, gat = monitored_rels(root, prof), graph_rels(root, prof), gate_rels(root, prof)
    struct_exts = {e.lower() for e in (prof.get("structuralExtensions") or DEFAULT_STRUCTURAL_EXTS)}
    contract_rels = [r for r in mon if _ext(r) in struct_exts]
    out: dict[str, Any] = {
        "watermarkMode": mode,
        "monitoredTreeFingerprint": fingerprint(root, mon),
        "monitoredFileCount": len(mon),
        "contractFilesFingerprint": fingerprint(root, contract_rels),
        "contractFileCount": len(contract_rels),
        "graphContentFingerprint": fingerprint(root, gra),
        "graphFileCount": len(gra),
        "gateFingerprint": fingerprint(root, gat),
        "gateFileDigests": {r: file_digest(root / r) for r in gat},
    }
    if mode == "structural":
        if inv is None:
            from .profile import siblings as load_sibs
            from .scan import scan
            inv = scan(root, prof, sib if sib is not None else load_sibs(root, prof), use_cache=True)
        out["structuralSurfaceFingerprint"] = compute_structural_surface_fingerprint(inv)
    return out


def node_hashes(graph_dir: Path) -> dict[str, str]:
    return {p.relative_to(graph_dir).as_posix(): file_digest(p) for p in sorted(graph_dir.rglob("*.md"))
            if not any(s.startswith(".") for s in p.relative_to(graph_dir).parts)}


def load_state(graph_dir: Path) -> dict[str, Any] | None:
    p = graph_dir / STATE_REL
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _primary_state(state: dict[str, Any]) -> dict[str, Any]:
    repos = state.get("repos", {})
    return repos.get("primary") or repos.get("backend") or {}


def _digest_or_none(root: Path, rel: str) -> str | None:
    return file_digest(root / rel) if (root / rel).is_file() else None


def dirty_snapshot(root: Path, prof: dict[str, Any], head: str) -> dict[str, str | None]:
    """Monitored files that differ from HEAD when the watermark is written (already covered by it)."""
    rels = (git_changed(root, head) or []) + git_untracked(root) if head else []
    return {r: _digest_or_none(root, r) for r in sorted(set(rels)) if is_monitored_path(r, prof)}


# ----------------------------------------------------------------------------- impact

def reverse_index(graph_dir: Path, prof: dict[str, Any]) -> dict[str, set[str]]:
    from .verify import expand_slugs
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    slugs = prof.get("slugExpansions", {})
    fam = prof.get("anchorRepos", {})
    idx: dict[str, set[str]] = collections.defaultdict(set)
    for md in (sorted(graph_dir.rglob("*.md")) if graph_dir.is_dir() else []):
        rel = md.relative_to(graph_dir).as_posix()
        for m in a_re.finditer(read_text(md)):
            kind, spec = m.group(1), m.group(2).strip()
            base = spec.split("#", 1)[0].split("(", 1)[0].strip()
            if kind in ("be-java", "be-port", "be-gate"):
                idx["cls:" + re.split(r"[./]", base)[-1]].add(rel)
            elif kind in ("be-xml", "be-docx", "be-py", "be-go", "be-ts", "fe-view", "fe-file", "fe-api"):
                for x in expand_slugs(base, slugs):
                    idx["path:" + x].add(rel)
            elif kind == "fe-store":
                idx["store:" + base].add(rel)
                idx["path:" + base].add(rel)
            elif kind == "fe-route":
                idx["route:" + base].add(rel)
            elif kind == "be-db":
                idx["table:" + base.split(".", 1)[0].lower()].add(rel)
            elif kind == "be-bpmn":
                idx["bpmn:" + base].add(rel)
            elif kind == "tla-spec":
                idx["tla:" + Path(base).name].add(rel)
            elif not kind.endswith("-route") and kind.split("-", 1)[0] in fam:
                idx[f"sib:{fam[kind.split('-', 1)[0]]}:{base}"].add(rel)
    return idx


_SQL_TABLE_TOUCH = re.compile(r'\b(?:TABLE|INTO|UPDATE|FROM|JOIN|VIEW)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?:"?\w+"?\.)?"?([A-Za-z_]\w*)"?', re.I)


def impacted_nodes(root: Path, changed_primary: list[str], changed_sib: dict[str, list[str]],
                   idx: dict[str, set[str]], sib: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """Map changed files to graph nodes (exact class stem, path suffix, touched tables, sibling paths)."""
    path_keys: dict[str, list[str]] = collections.defaultdict(list)
    for k in idx:
        if k.startswith("path:"):
            path_keys[k[5:].rsplit("/", 1)[-1]].append(k[5:])
    hits: dict[str, set[str]] = collections.defaultdict(set)
    for rel in changed_primary:
        name = rel.rsplit("/", 1)[-1]
        for n in idx.get("cls:" + name.split(".", 1)[0], ()):
            hits[n].add(rel)
        for key in path_keys.get(name, ()):
            if rel == key or rel.endswith("/" + key):
                for n in idx["path:" + key]:
                    hits[n].add(rel)
        if ".bpmn" in name:
            for n in idx.get("bpmn:" + name.split(".bpmn")[0], ()):
                hits[n].add(rel)
        if name.endswith(".tla"):
            for n in idx.get("tla:" + name, ()):
                hits[n].add(rel)
        if name.endswith(".sql") and (root / rel).is_file():
            for t in {t.lower() for t in _SQL_TABLE_TOUCH.findall(read_text(root / rel))}:
                for n in idx.get("table:" + t, ()):
                    hits[n].add(rel)
    for alias, files in changed_sib.items():
        sb = (sib.get(alias, {}).get("srcBase") or "").strip("/")
        for rel in files:
            sub = rel[len(sb) + 1:] if sb and rel.startswith(sb + "/") else rel
            for n in idx.get(f"sib:{alias}:{sub}", ()):
                hits[n].add(f"{alias}:{rel}")
    return {n: sorted(v) for n, v in sorted(hits.items())}


def status(root: Path, prof: dict[str, Any], graph_dir: Path, sib: dict[str, dict[str, Any]],
           inv: dict[str, Any] | None = None) -> dict[str, Any]:
    mode = prof.get("watermarkMode", "strict-tree")
    fps = compute_fingerprints(root, prof, sib=sib, inv=inv)
    state = load_state(graph_dir)
    head, branch = git_head(root)
    if state is None:
        return {"aligned": False, "watermarkMode": mode, "reason": "MISSING_STATE_FILE",
                "live": {k: v for k, v in fps.items() if k != "gateFileDigests"}}
    prim = _primary_state(state)
    if mode == "structural":
        checks = {
            "watermarkMode": state.get("watermarkMode", "strict-tree") == "structural",
            "contractFiles": prim.get("contractFilesFingerprint") == fps["contractFilesFingerprint"],
            "structuralSurface": prim.get("structuralSurfaceFingerprint") == fps.get("structuralSurfaceFingerprint"),
            "graphContent": state.get("graphContentFingerprint") == fps["graphContentFingerprint"],
            "gate": state.get("gateFingerprint") == fps["gateFingerprint"],
        }
    else:
        checks = {
            "monitored": prim.get("monitoredTreeFingerprint") == fps["monitoredTreeFingerprint"],
            "graphContent": state.get("graphContentFingerprint") == fps["graphContentFingerprint"],
            "gate": state.get("gateFingerprint") == fps["gateFingerprint"],
        }
    notes: list[str] = []
    if state.get("schemaVersion", 1) < STATE_SCHEMA_VERSION:
        notes.append("LEGACY_STATE: written by engine v1; run advance with --repin-gate once to migrate")
    base = prim.get("baseCommitSha", "")
    changed = git_changed(root, base)
    if changed is None:
        changed = []
        if base:
            notes.append(f"BASE_UNREACHABLE: {base[:12]} (rebase/squash/amend); impact list may be incomplete, alignment still uses content fingerprints")
    changed = sorted({r for r in changed + git_untracked(root) if is_monitored_path(r, prof)})
    dirty = prim.get("dirtyAtAdvance", {})
    changed = [r for r in changed if not (r in dirty and _digest_or_none(root, r) == dirty[r])]
    sib_rep: dict[str, Any] = {}
    sib_changed: dict[str, list[str]] = {}
    sib_ok = True
    for alias, s in sib.items():
        saved = state.get("repos", {}).get(alias, {}).get("lastSyncedSha") or ""
        if not s["available"]:
            ok = s["optional"] or not prof.get("requireSiblings", True)
            sib_ok &= ok
            sib_rep[alias] = {"available": False, "aligned": ok, "note": "optional/unverified" if ok else "missing (fail-closed)"}
            continue
        s_head, _ = git_head(s["abs"])
        if not s_head or s_head == saved:
            sib_rep[alias] = {"available": True, "aligned": True, "changedFiles": []}
            continue
        diff = git_changed(s["abs"], saved, "HEAD")
        prefixes = s.get("monitoredPrefixes") or []
        if diff is None:
            sib_rep[alias] = {"available": True, "aligned": False, "note": f"saved sha {saved[:12] or '<none>'} unreachable"}
            sib_ok = False
            continue
        rel_diff = [d for d in diff if not prefixes or any(d.startswith(p) for p in prefixes)]
        sib_changed[alias] = rel_diff
        sib_ok &= not rel_diff
        sib_rep[alias] = {"available": True, "aligned": not rel_diff, "headSha": s_head, "lastSyncedSha": saved,
                          "changedFiles": rel_diff, "ignoredOutsideMonitoredPrefixes": len(diff) - len(rel_diff)}
    idx = reverse_index(graph_dir, prof)
    imp = impacted_nodes(root, changed, sib_changed, idx, sib)
    tla_specs: set[str] = set()
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    for n in imp:
        p = graph_dir / n
        if p.is_file():
            tla_specs |= {m.group(2).split("#")[0].strip() for m in a_re.finditer(read_text(p)) if m.group(1) == "tla-spec"}
    sidx = (prof.get("tla") or {}).get("stateIndex")
    if sidx and (root / sidx).is_file():
        files_map = json.loads((root / sidx).read_text(encoding="utf-8")).get("files", {})
        for cf in changed:
            tla_specs.update(files_map.get(cf, {}).get("models", []))
    return {
        "aligned": all(checks.values()) and sib_ok,
        "watermarkMode": mode,
        "checks": checks,
        "notes": notes,
        "primary": {
            "branch": branch,
            "baseCommitSha": base,
            "currentHeadSha": head,
            "savedFingerprint": prim.get("monitoredTreeFingerprint", ""),
            "liveFingerprint": fps["monitoredTreeFingerprint"],
            "savedStructuralSurface": prim.get("structuralSurfaceFingerprint", ""),
            "liveStructuralSurface": fps.get("structuralSurfaceFingerprint", ""),
            "monitoredFileCount": fps["monitoredFileCount"],
            "contractFileCount": fps["contractFileCount"],
            "changedSinceWatermark": changed,
        },
        "siblings": sib_rep,
        "impactedGraphNodes": sorted(imp),
        "impactEvidence": imp,
        "impactedTlaSpecs": sorted(tla_specs),
        "gateChangedFiles": sorted(r for r, d in fps["gateFileDigests"].items() if state.get("gateFileDigests", {}).get(r) != d)
        + sorted(r for r in state.get("gateFileDigests", {}) if r not in fps["gateFileDigests"]),
    }


def parse_acks(raw: list[str]) -> dict[str, str]:
    acks: dict[str, str] = {}
    for a in raw or []:
        node, _, reason = a.partition("=")
        node = node.strip()
        if not node or not reason.strip():
            raise ValueError(f"--ack expects <node>=<reason>, got '{a}'")
        acks[node if node.endswith(".md") else node + ".md"] = reason.strip()
    return acks


def advance(root: Path, prof: dict[str, Any], graph_dir: Path, sib: dict[str, dict[str, Any]],
            acks: dict[str, str], repin_reason: str | None, verify_result: dict[str, Any],
            inv: dict[str, Any] | None = None) -> dict[str, Any]:
    if not verify_result["ok"] or verify_result["degraded"]:
        return {"ok": False, "action": "ADVANCE_WATERMARK_REJECTED",
                "reason": "STRICT_VERIFY_FAILED" if not verify_result["ok"] else "DEGRADED_RUN",
                "errorCount": len(verify_result["errors"]), "sampleErrors": verify_result["errors"][:30]}
    prev = load_state(graph_dir)
    mode = prof.get("watermarkMode", "strict-tree")
    fps = compute_fingerprints(root, prof, sib=sib, inv=inv)
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev_gate = (prev or {}).get("gateFingerprint")
    gate_changed = prev_gate != fps["gateFingerprint"]
    if gate_changed and not repin_reason:
        st = status(root, prof, graph_dir, sib, inv=inv) if prev else {"gateChangedFiles": sorted(fps["gateFileDigests"])}
        return {"ok": False, "action": "ADVANCE_WATERMARK_REJECTED",
                "reason": "GATE_CHANGED_REQUIRES_REPIN" if prev_gate else "BOOTSTRAP_REQUIRES_REPIN",
                "gateChangedFiles": st.get("gateChangedFiles", []),
                "hint": "Gate engine/wrappers/native test changed. Re-pin ONLY with explicit user approval: "
                        "--repin-gate \"<who approved + why>\". Never relax a gate to make it pass."}
    updated: list[str] = []
    impacted: list[str] = []
    now_hashes = node_hashes(graph_dir)
    if prev and prev.get("nodeHashes"):
        st = status(root, prof, graph_dir, sib, inv=inv)
        impacted = st["impactedGraphNodes"]
        prev_hashes = prev["nodeHashes"]
        updated = [n for n in impacted if now_hashes.get(n) != prev_hashes.get(n)]
        missing = [n for n in impacted if n not in updated and n not in acks]
        if missing:
            return {"ok": False, "action": "ADVANCE_WATERMARK_REJECTED", "reason": "STALE_IMPACTED_NODES",
                    "staleNodes": {n: st["impactEvidence"].get(n, []) for n in missing},
                    "hint": "Update these nodes to reflect the change, or acknowledge each one explicitly: "
                            "--ack <node>=\"<why the node stays correct>\" (recorded in graph-state.json lastAdvance)."}
    used_acks = {n: r for n, r in acks.items() if n in impacted}
    ack_warnings = check_ack_quality(used_acks)
    if ack_warnings and prof.get("rejectWeakAcks", False):
        return {"ok": False, "action": "ADVANCE_WATERMARK_REJECTED", "reason": "WEAK_ACK_REJECTED", "ackWarnings": ack_warnings}
    head, branch = git_head(root)
    prim_entry: dict[str, Any] = {
        "path": ".",
        "branch": branch,
        "baseCommitSha": head,
        "monitoredTreeFingerprint": fps["monitoredTreeFingerprint"],
        "monitoredFileCount": fps["monitoredFileCount"],
        "contractFilesFingerprint": fps["contractFilesFingerprint"],
        "contractFileCount": fps["contractFileCount"],
        "dirtyAtAdvance": dirty_snapshot(root, prof, head),
    }
    if mode == "structural" and "structuralSurfaceFingerprint" in fps:
        prim_entry["structuralSurfaceFingerprint"] = fps["structuralSurfaceFingerprint"]
    repos: dict[str, Any] = {"primary": prim_entry}
    for alias, s in sib.items():
        s_head, s_br = git_head(s["abs"]) if s["available"] else ("", "")
        repos[alias] = {"path": s["path"], "readOnly": s["readOnly"], "branch": s_br, "lastSyncedSha": s_head or None}
    history = list((prev or {}).get("gateHistory", []))
    if gate_changed:
        history.append({"at": now, "from": prev_gate, "to": fps["gateFingerprint"], "engineVersion": __version__, "reason": repin_reason})
    payload = {
        "schemaVersion": STATE_SCHEMA_VERSION,
        "watermarkMode": mode,
        "engine": {"name": ENGINE_NAME, "version": __version__, "fingerprintAlgo": FINGERPRINT_ALGO},
        "updatedAt": now,
        "antiCircularPolicy": "Alignment = content fingerprints only (monitored tree, graph content, gate engine). "
                              "Graph dir, engineDir and gateFiles are exempt from the monitored tree and pinned by gateFingerprint.",
        "repos": repos,
        "graphContentFingerprint": fps["graphContentFingerprint"],
        "graphFileCount": fps["graphFileCount"],
        "gateFingerprint": fps["gateFingerprint"],
        "gateFileDigests": fps["gateFileDigests"],
        "nodeHashes": now_hashes,
        "lastAdvance": {"at": now, "impactedNodes": impacted, "updatedNodes": updated, "acks": used_acks},
        "gateHistory": history[-20:],
    }
    out = graph_dir / STATE_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    ignored = sorted(n for n in acks if n not in impacted)
    res_out: dict[str, Any] = {
        "ok": True, "action": "ADVANCE_WATERMARK", "impactedNodes": impacted, "updatedNodes": updated,
        "ackedNodes": sorted(used_acks), "ignoredAcks": ignored,
        "gateRepinned": gate_changed, "state": {k: payload[k] for k in ("engine", "graphContentFingerprint", "gateFingerprint")},
    }
    if ack_warnings:
        res_out["ackWarnings"] = ack_warnings
    return res_out
