"""Session-scoped query unlock & hook deduplication state (L1 leaf above `common`)."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

DEDUP_TTL_SECONDS = 7200  # 2 hours
RECENT_QUERY_WINDOW_SECONDS = 600  # 10 min cross-process unlock window for CLI/MCP -> Hook

_GENERIC_BRIEF_STEMS = {
    "index", "main", "app", "service", "services", "controller", "controllers",
    "router", "routes", "route", "store", "stores", "types", "utils", "config", "mod", "__init__",
}


def _seen_cache_file(root: Path, session_id: str) -> Path:
    key = hashlib.sha256(f"{root.resolve()}::{session_id or 'default'}".encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-hook-seen-{key}.json"


def _session_state_file(root: Path, session_id: str) -> Path:
    key = hashlib.sha256(f"{root.resolve()}::{session_id or 'default'}".encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-hook-sess-{key}.json"


def _load_session_state(root: Path, session_id: str) -> dict[str, Any]:
    fp = _session_state_file(root, session_id)
    now = time.time()
    if not fp.is_file():
        return {"lastQueryAt": 0.0, "briefedFiles": {}}
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"lastQueryAt": 0.0, "briefedFiles": {}}
        last_q = float(raw.get("lastQueryAt", 0.0))
        if now - last_q > DEDUP_TTL_SECONDS:
            last_q = 0.0
        bf_raw = raw.get("briefedFiles") or {}
        bf = {
            str(k): float(v)
            for k, v in bf_raw.items()
            if isinstance(v, (int, float)) and now - float(v) < DEDUP_TTL_SECONDS
        } if isinstance(bf_raw, dict) else {}
        return {"lastQueryAt": last_q, "briefedFiles": bf}
    except (OSError, ValueError, TypeError):
        return {"lastQueryAt": 0.0, "briefedFiles": {}}


def _resolve_rel_inside_root(root: Path, raw_target: str) -> str:
    if not raw_target:
        return ""
    p = Path(raw_target)
    absp = p.resolve() if p.is_absolute() else (root / p).resolve()
    try:
        return absp.relative_to(root.resolve()).as_posix()
    except ValueError:
        return ""


def record_session_query(
    root: Path,
    kind: str = "brief",
    targets: list[str] | tuple[str, ...] = (),
    session_id: str = "",
) -> None:
    """Record that a graph query ran for `root` so `--strict` pre-search/pre-edit hooks unlock without deadlock."""
    now = time.time()
    sess_ids = {"default"}
    env_sid = os.environ.get("CLAUDE_SESSION_ID", "").strip()
    if env_sid:
        sess_ids.add(env_sid)
    if session_id.strip():
        sess_ids.add(session_id.strip())
    norm_targets: list[str] = []
    for t in targets:
        if not t:
            continue
        t_clean = str(t).split("#", 1)[0]
        if ":" in t_clean and t_clean.rsplit(":", 1)[-1].isdigit():
            t_clean = t_clean.rsplit(":", 1)[0]
        rel_resolved = _resolve_rel_inside_root(root, t_clean)
        norm_targets.append(rel_resolved or t_clean.replace("\\", "/"))
        st_low = Path(t_clean).stem.lower()
        if st_low and len(st_low) >= 4 and st_low not in _GENERIC_BRIEF_STEMS:
            norm_targets.append(st_low)
    for sid in sess_ids:
        st = _load_session_state(root, sid)
        st["lastQueryAt"] = now
        st["lastKind"] = kind
        bf = st.setdefault("briefedFiles", {})
        for nt in norm_targets:
            if nt:
                bf[nt] = now
        try:
            _session_state_file(root, sid).write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def _has_recent_graph_query(root: Path, session_id: str) -> bool:
    now = time.time()
    if session_id:
        st_exact = _load_session_state(root, session_id)
        if st_exact["lastQueryAt"] > 0:
            return True
    st_def = _load_session_state(root, "default")
    return st_def["lastQueryAt"] > 0 and (now - st_def["lastQueryAt"]) <= RECENT_QUERY_WINDOW_SECONDS


def _is_file_briefed(root: Path, session_id: str, rel_file: str) -> bool:
    now = time.time()
    rel_norm = rel_file.replace("\\", "/")
    stem_low = Path(rel_norm).stem.lower()
    keys = [rel_norm]
    if stem_low and len(stem_low) >= 4 and stem_low not in _GENERIC_BRIEF_STEMS:
        keys.append(stem_low)
    for sid, window in ((session_id, DEDUP_TTL_SECONDS), ("default", RECENT_QUERY_WINDOW_SECONDS)):
        if not sid:
            continue
        st = _load_session_state(root, sid)
        bf = st.get("briefedFiles") or {}
        for k in keys:
            ts = bf.get(k)
            if ts and (now - float(ts)) <= window:
                return True
    return False


def _already_seen_and_mark(root: Path, session_id: str, rel_file: str) -> bool:
    fp = _seen_cache_file(root, session_id)
    now = time.time()
    seen: dict[str, float] = {}
    if fp.is_file():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                seen = {k: float(v) for k, v in raw.items() if now - float(v) < DEDUP_TTL_SECONDS}
        except (OSError, ValueError, TypeError):
            seen = {}
    if rel_file in seen:
        return True
    seen[rel_file] = now
    try:
        fp.write_text(json.dumps(seen, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return False
