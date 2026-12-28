"""Racy-clean-safe incremental scan cache stored outside monitored/graph trees (`.git/` or OS temp)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__
from .store import (
    load_file_records_from_store,
    load_local_code_graph_from_store,
    load_scan_slot_from_store,
    load_serialized_inv_from_store,
    read_scan_meta,
    read_scan_slot_meta,
    save_file_records_delta_to_store,
    save_scan_to_store,
    sqlite_db_path,
)
from .ts_ast import ast_backend_status

CACHE_FORMAT_VERSION = 36
FILE_RECORDS_FORMAT_VERSION = 28
RACY_WINDOW_NS = 2_000_000_000  # 2 seconds (Git index racy-clean rule)
_SCAN_EXTS = {
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".nvue", ".uvue",
    ".xml", ".sql", ".prisma", ".bpmn", ".docx", ".tla", ".md",
    ".proto", ".conf", ".yml", ".yaml", ".properties",
}
_ENV_CFG_NAMES = (".env", ".env.local", ".env.development", ".env.development.local", ".env.production")
_UNIAPP_CFG_NAMES = ("pages.json", "manifest.json")


def _is_env_cfg_name(name: str) -> bool:
    return name in _ENV_CFG_NAMES or name.startswith(".env.")


def _is_special_cfg_name(name: str) -> bool:
    return _is_env_cfg_name(name) or name in _UNIAPP_CFG_NAMES


def _iter_env_cfg_files(base: Path) -> list[Path]:
    found: list[Path] = []
    for en in _ENV_CFG_NAMES:
        fp = base / en
        if fp.is_file():
            found.append(fp)
    try:
        for child in sorted(base.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and child.name not in (
                "node_modules", "target", "dist", "build", ".git", "unpackage", "uni_modules", "nativeplugins",
            ):
                for en in _ENV_CFG_NAMES:
                    fp = child / en
                    if fp.is_file():
                        found.append(fp)
    except OSError:
        pass
    return found


def cache_path(root: Path) -> Path:
    return sqlite_db_path(root)


def file_records_cache_path(root: Path) -> Path:
    git_dir = root / ".git"
    if git_dir.is_dir():
        return git_dir / "cotouch-file-records.json"
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-frec-{key}.json"


def compute_git_fast_stamp(root: Path) -> str | None:
    """Compute a <25ms Git HEAD + dirty/untracked content-hash stamp without walking the full source tree."""
    if not (root / ".git").exists():
        return None
    try:
        head_proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        if head_proc.returncode != 0:
            return None
        head_sha = head_proc.stdout.strip()
        st_proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain=v1", "-z", "-uall"],
            capture_output=True, timeout=8,
        )
        if st_proc.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None

    h = hashlib.sha256()
    h.update(f"HEAD:{head_sha}\n".encode("utf-8"))
    entries = st_proc.stdout.split(b"\x00")
    idx = 0
    dirty_items: list[str] = []
    while idx < len(entries):
        raw_e = entries[idx]
        idx += 1
        if len(raw_e) < 4:
            continue
        xy = raw_e[:2].decode("utf-8", errors="replace")
        rel = raw_e[3:].decode("utf-8", errors="replace").replace("\\", "/")
        if "R" in xy or "C" in xy:
            idx += 1  # skip orig_path in -z rename output
        fp = root / rel
        ext = fp.suffix.lower()
        if ext not in _SCAN_EXTS and not rel.endswith(".bpmn20.xml") and not _is_special_cfg_name(fp.name):
            continue
        if fp.is_file():
            try:
                raw_b = fp.read_bytes()
                ch = hashlib.sha256(raw_b).hexdigest()[:24]
                dirty_items.append(f"{xy}:{rel}:{len(raw_b)}:{ch}")
            except OSError:
                dirty_items.append(f"{xy}:{rel}:ERR")
        else:
            dirty_items.append(f"{xy}:{rel}:GONE")
    for line in sorted(dirty_items):
        h.update((line + "\n").encode("utf-8"))
    # Include gitignored `.env*` files so proxy env edits always invalidate fast git cache
    for efp in _iter_env_cfg_files(root):
        try:
            if efp.stat().st_size <= 65536:
                erel = efp.relative_to(root).as_posix()
                eh = hashlib.sha256(efp.read_bytes()).hexdigest()[:24]
                h.update(f"ENV:{erel}:{eh}\n".encode("utf-8"))
        except OSError:
            pass
    return h.hexdigest()


def _profile_scan_digest(prof: dict[str, Any]) -> str:
    relevant = {
        "_astBackend": ast_backend_status()["signature"],
        **{
            k: prof.get(k)
            for k in (
                "endpointScan", "database", "docxBases", "tla", "siblingRepos",
                "frontendUrlStripPrefixes", "frontendRoutes", "frontendRequestHelpers",
                "hotspotExclude", "stateArchetypes", "gatewayRewrites", "snapshots",
            )
        },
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

    def feed(prefix: str, base: Path, files: list[Path], env_base: Path | None = None) -> None:
        for fp in files:
            if fp.suffix.lower() not in _SCAN_EXTS and not fp.name.endswith(".bpmn20.xml") and not _is_special_cfg_name(fp.name):
                continue
            rel = f"{prefix}:{fp.relative_to(base).as_posix()}"
            st = fp.stat()
            if st.st_mtime_ns >= racy_cutoff_ns or rel in prev:
                ch = _quick_content_hash(fp)
                racy[rel] = ch
                h.update(f"{rel}\0{st.st_size}\0H:{ch}\n".encode("utf-8"))
            else:
                h.update(f"{rel}\0{st.st_size}\0T:{st.st_mtime_ns}\n".encode("utf-8"))
        for efp in _iter_env_cfg_files(env_base or base):
            try:
                st = efp.stat()
                if st.st_size <= 65536:
                    erel = f"{prefix}:env:{efp.relative_to(env_base or base).as_posix()}"
                    ch = _quick_content_hash(efp)
                    h.update(f"{erel}\0{st.st_size}\0H:{ch}\n".encode("utf-8"))
            except OSError:
                pass

    feed("primary", root, primary_files, env_base=root)
    for alias in sorted(sib):
        s = sib[alias]
        if not s["available"]:
            h.update(f"sib:{alias}:UNAVAILABLE\n".encode("utf-8"))
            continue
        src_root = s["abs"] / s["srcBase"] if s["srcBase"] else s["abs"]
        feed(f"sib:{alias}", src_root, sib_files.get(alias, []), env_base=s["abs"])
    return h.hexdigest(), racy


def _serialize_inv(inv: dict[str, Any]) -> dict[str, Any]:
    return {
        "scannedAt": inv["scannedAt"],
        "astBackend": inv.get("astBackend") or ast_backend_status(),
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
        "gatewayRewrites": inv.get("gatewayRewrites", []),
        "unmatchedFeCalls": inv.get("unmatchedFeCalls", []),
        "grpcServices": inv.get("grpcServices", {}),
        "snapshots": inv.get("snapshots", []),
        "siblingScopes": inv.get("siblingScopes", {}),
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
        "testIndex": inv.get("testIndex", []),
        "customControllerAnnotations": inv.get("customControllerAnnotations", {}),
        "springContextPaths": inv.get("springContextPaths", {}),
        "springJacksonWriteNumbersAsStrings": inv.get("springJacksonWriteNumbersAsStrings", {}),
        "routerMountPrefixes": inv.get("routerMountPrefixes", {}),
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
        "gatewayRewrites": data.get("gatewayRewrites", []),
        "unmatchedFeCalls": data.get("unmatchedFeCalls", []),
        "grpcServices": data.get("grpcServices", {}),
        "snapshots": data.get("snapshots", []),
        "siblingScopes": data.get("siblingScopes", {}),
        "testIndex": data.get("testIndex", []),
        "customControllerAnnotations": data.get("customControllerAnnotations", {}),
        "springContextPaths": data.get("springContextPaths", {}),
        "springJacksonWriteNumbersAsStrings": data.get("springJacksonWriteNumbersAsStrings", {}),
        "routerMountPrefixes": data.get("routerMountPrefixes", {}),
        "astBackend": data.get("astBackend") or ast_backend_status(),
        "cacheHit": True,
    }


def compute_workspace_git_fast_stamp(root: Path, sib: dict[str, dict[str, Any]]) -> str | None:
    """Zero-walk Git HEAD + dirty-file content digest across primary repo and all available sibling Git repos."""
    primary_stamp = compute_git_fast_stamp(root)
    if not primary_stamp:
        return None
    parts = [f"primary:{primary_stamp}"]
    for alias in sorted(sib):
        s = sib[alias]
        if not s.get("available"):
            parts.append(f"{alias}:UNAVAILABLE")
            continue
        s_stamp = compute_git_fast_stamp(s["abs"])
        if not s_stamp:
            return None
        parts.append(f"{alias}:{s_stamp}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def try_load_local_code_graph(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    raw_targets: list[str],
) -> dict[str, Any] | None:
    """Sub-100ms indexed local-subgraph lookup for `brief`, `PreToolUse` hooks, and `writers` on large repos."""
    if not raw_targets or not cache_path(root).is_file():
        return None
    g_stamp = compute_workspace_git_fast_stamp(root, sib)
    if not g_stamp:
        return None
    expected = {
        "format_version": str(CACHE_FORMAT_VERSION),
        "engine_version": __version__,
        "profile_digest": _profile_scan_digest(prof),
        "git_fast_stamp": g_stamp,
    }
    return load_local_code_graph_from_store(root, expected, raw_targets)


def try_load_git_fast_scan(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Zero-walk warm cache check for single-repo & multi-repo Git workspaces backed by single-file SQLite."""
    if not cache_path(root).is_file():
        return None
    g_stamp = compute_workspace_git_fast_stamp(root, sib)
    if not g_stamp:
        return None
    prof_digest = _profile_scan_digest(prof)
    meta = read_scan_slot_meta(root, prof_digest)
    if not meta:
        return None
    if meta.get("format_version") != str(CACHE_FORMAT_VERSION) or meta.get("engine_version") != __version__:
        return None
    if meta.get("profile_digest") != prof_digest:
        return None
    if meta.get("git_fast_stamp") != g_stamp:
        return None
    data = load_scan_slot_from_store(root, prof_digest, promote=True)
    if data is None:
        return None
    try:
        out = _deserialize_inv(data, sib)
        out["gitFastCacheHit"] = True
        return out
    except (KeyError, TypeError):
        return None


def try_load_cached_scan(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    primary_files: list[Path],
    sib_files: dict[str, list[Path]],
) -> dict[str, Any] | None:
    if not cache_path(root).is_file():
        return None
    prof_digest = _profile_scan_digest(prof)
    meta = read_scan_slot_meta(root, prof_digest)
    if not meta:
        return None
    if meta.get("format_version") != str(CACHE_FORMAT_VERSION) or meta.get("engine_version") != __version__:
        return None
    if meta.get("profile_digest") != prof_digest:
        return None
    saved_ns = int(meta.get("saved_at_ns") or 0)
    try:
        prev_racy = json.loads(meta.get("racy_digests_json") or "{}")
    except json.JSONDecodeError:
        prev_racy = {}
    sig, _ = compute_tree_manifest(root, primary_files, sib, sib_files, saved_ns - RACY_WINDOW_NS, prev_racy)
    if sig != meta.get("tree_signature"):
        return None
    data = load_scan_slot_from_store(root, prof_digest, promote=True)
    if data is None:
        return None
    try:
        return _deserialize_inv(data, sib)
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
    g_stamp = compute_workspace_git_fast_stamp(root, sib) or ""
    meta_fields = {
        "format_version": str(CACHE_FORMAT_VERSION),
        "engine_version": __version__,
        "saved_at_ns": str(now_ns),
        "profile_digest": _profile_scan_digest(prof),
        "tree_signature": sig,
        "git_fast_stamp": g_stamp,
        "racy_digests_json": json.dumps(racy, ensure_ascii=False, separators=(",", ":")),
        "scanned_at": str(inv.get("scannedAt") or ""),
    }
    save_scan_to_store(root, meta_fields, _serialize_inv(inv))


def load_file_records_cache(root: Path, prof: dict[str, Any]) -> tuple[int, dict[str, dict[str, Any]]]:
    return load_file_records_from_store(root, __version__, FILE_RECORDS_FORMAT_VERSION, _profile_scan_digest(prof))


def save_file_records_cache(root: Path, prof: dict[str, Any], records: dict[str, dict[str, Any]]) -> None:
    save_file_records_delta_to_store(root, __version__, FILE_RECORDS_FORMAT_VERSION, _profile_scan_digest(prof), records)
