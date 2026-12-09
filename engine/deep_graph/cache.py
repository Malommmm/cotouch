"""Racy-clean-safe incremental scan cache stored outside monitored/graph trees (`.git/` or OS temp)."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__

CACHE_FORMAT_VERSION = 5
RACY_WINDOW_NS = 2_000_000_000  # 2 seconds (Git index racy-clean rule)
_SCAN_EXTS = {
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue",
    ".xml", ".sql", ".prisma", ".bpmn", ".docx", ".tla", ".md",
}


def cache_path(root: Path) -> Path:
    git_dir = root / ".git"
    if git_dir.is_dir():
        return git_dir / "deep-graph-scan-cache.json"
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"deep-graph-scan-{key}.json"


def _profile_scan_digest(prof: dict[str, Any]) -> str:
    relevant = {
        k: prof.get(k)
        for k in (
            "endpointScan", "database", "docxBases", "tla", "siblingRepos",
            "frontendUrlStripPrefixes", "frontendRoutes", "hotspotExclude", "stateArchetypes",
        )
    }
    raw = json.dumps(relevant, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _quick_content_hash(fp: Path) -> str:
    return hashlib.sha256(fp.read_bytes()).hexdigest()[:24]


def compute_tree_manifest(
    root: Path,
    primary_files: list[Path],
    sib: dict[str, dict[str, Any]],
    sib_files: dict[str, list[Path]],
    racy_cutoff_ns: int,
    prev_racy: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    h = hashlib.sha256()
    racy: dict[str, str] = {}
    prev = prev_racy or {}

    def feed(prefix: str, base: Path, files: list[Path]) -> None:
        for fp in files:
            if fp.suffix.lower() not in _SCAN_EXTS and not fp.name.endswith(".bpmn20.xml"):
                continue
            rel = f"{prefix}:{fp.relative_to(base).as_posix()}"
            st = fp.stat()
            if st.st_mtime_ns >= racy_cutoff_ns or rel in prev:
                ch = _quick_content_hash(fp)
                racy[rel] = ch
                h.update(f"{rel}\0{st.st_size}\0H:{ch}\n".encode("utf-8"))
            else:
                h.update(f"{rel}\0{st.st_size}\0T:{st.st_mtime_ns}\n".encode("utf-8"))

    feed("primary", root, primary_files)
    for alias in sorted(sib):
        s = sib[alias]
        if not s["available"]:
            h.update(f"sib:{alias}:UNAVAILABLE\n".encode("utf-8"))
            continue
        src_root = s["abs"] / s["srcBase"] if s["srcBase"] else s["abs"]
        feed(f"sib:{alias}", src_root, sib_files.get(alias, []))
    return h.hexdigest(), racy


def _serialize_inv(inv: dict[str, Any]) -> dict[str, Any]:
    return {
        "scannedAt": inv["scannedAt"],
        "primaryRels": inv["primaryRels"],
        "entityNodes": inv["entityNodes"],
        "javaByName": inv["javaByName"],
        "endpoints": inv["endpoints"],
        "controllers": inv["controllers"],
        "services": inv["services"],
        "mappers": inv["mappers"],
        "mapperXmls": inv["mapperXmls"],
        "docTables": {k: sorted(v) for k, v in inv["docTables"].items()},
        "tables": {k: sorted(v) for k, v in inv["tables"].items()},
        "views": sorted(inv["views"]),
        "bpmns": inv["bpmns"],
        "docx": inv["docx"],
        "tla": {
            k: {"rel": v["rel"], "symbols": sorted(v["symbols"]), "invariants": sorted(v["invariants"])}
            for k, v in inv["tla"].items()
        },
        "feRoutes": inv.get("feRoutes", {}),
        "feStores": inv.get("feStores", {}),
        "siblings": {
            a: {
                "available": s["available"],
                "files": sorted(s["files"]),
                "routeKeys": sorted(s["routeKeys"]),
                "routePaths": sorted(s["routePaths"]),
            }
            for a, s in inv["siblings"].items()
        },
        "edges": inv["edges"],
        "godNodes": inv["godNodes"],
        "multiQueryTables": inv["multiQueryTables"],
        "stateHotspots": inv["stateHotspots"],
        "warnings": inv["warnings"],
    }


def _deserialize_inv(data: dict[str, Any], sib: dict[str, dict[str, Any]]) -> dict[str, Any]:
    sib_out: dict[str, dict[str, Any]] = {}
    for a, s in data["siblings"].items():
        entry: dict[str, Any] = {
            "available": s["available"],
            "files": set(s["files"]),
            "routeKeys": set(s["routeKeys"]),
            "routePaths": set(s["routePaths"]),
        }
        if s["available"] and a in sib:
            scfg = sib[a]
            entry["srcRoot"] = scfg["abs"] / scfg["srcBase"] if scfg["srcBase"] else scfg["abs"]
        sib_out[a] = entry
    return {
        **data,
        "docTables": {k: set(v) for k, v in data["docTables"].items()},
        "tables": {k: set(v) for k, v in data["tables"].items()},
        "views": set(data["views"]),
        "tla": {
            k: {"rel": v["rel"], "symbols": set(v["symbols"]), "invariants": set(v["invariants"])}
            for k, v in data["tla"].items()
        },
        "siblings": sib_out,
        "feRoutes": data.get("feRoutes", {}),
        "feStores": data.get("feStores", {}),
        "cacheHit": True,
    }


def try_load_cached_scan(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    primary_files: list[Path],
    sib_files: dict[str, list[Path]],
) -> dict[str, Any] | None:
    cp = cache_path(root)
    if not cp.is_file():
        return None
    try:
        blob = json.loads(cp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if blob.get("formatVersion") != CACHE_FORMAT_VERSION or blob.get("engineVersion") != __version__:
        return None
    if blob.get("profileDigest") != _profile_scan_digest(prof):
        return None
    saved_ns = int(blob.get("savedAtNs") or 0)
    prev_racy = blob.get("racyDigests") or {}
    sig, _ = compute_tree_manifest(root, primary_files, sib, sib_files, saved_ns - RACY_WINDOW_NS, prev_racy)
    if sig != blob.get("treeSignature"):
        return None
    try:
        return _deserialize_inv(blob["inventory"], sib)
    except (KeyError, TypeError):
        return None


def save_cached_scan(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    primary_files: list[Path],
    sib_files: dict[str, list[Path]],
    inv: dict[str, Any],
) -> None:
    now_ns = time.time_ns()
    sig, racy = compute_tree_manifest(root, primary_files, sib, sib_files, now_ns - RACY_WINDOW_NS, None)
    payload = {
        "formatVersion": CACHE_FORMAT_VERSION,
        "engineVersion": __version__,
        "savedAtNs": now_ns,
        "profileDigest": _profile_scan_digest(prof),
        "treeSignature": sig,
        "racyDigests": racy,
        "inventory": _serialize_inv(inv),
    }
    cp = cache_path(root)
    try:
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    except OSError:
        pass
