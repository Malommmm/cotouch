"""Zero-turn `PreToolUse` / `PostToolUse` / `Stop` agent hooks & 1-command multi-IDE setup (Claude Code, Cursor, Codex, Gemini CLI, Windsurf, Trae, Git).

Design goals:
- 0 extra LLM tool-call turns in default mode; opt-in `--strict` Decision Gate (`ALLOW`/`WARN`/`HOLD`) & graph-first search guard.
- 0 token noise on safe files: outputs 0 bytes unless the file touches shared table/store bypass writers, Spring AOP aspects, bound XMLs, T2/TLA+ invariants, or >=20 fan-in hubs.
- Per-session deduplication + automatic session query unlock (running `cotouch brief` / MCP tools immediately unlocks `--strict` search/edit guards).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .brief import _pretty_entity_name, build_brief
from .check_diff import run_check_diff
from .common import read_text
from .scan import is_production_source

DEDUP_TTL_SECONDS = 7200  # 2 hours
RECENT_QUERY_WINDOW_SECONDS = 600  # 10 min cross-process unlock window for CLI/MCP -> Hook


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


_GENERIC_BRIEF_STEMS = {
    "index", "main", "app", "service", "services", "controller", "controllers",
    "router", "routes", "route", "store", "stores", "types", "utils", "config", "mod", "__init__",
}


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


def parse_hook_stdin_payload(raw_stdin: str) -> dict[str, Any]:
    s = (raw_stdin or "").strip()
    if not s:
        return {}
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


def extract_target_file_from_payload(payload: dict[str, Any], explicit_file: str = "") -> str:
    if explicit_file:
        return explicit_file
    ti = payload.get("tool_input") or payload.get("input") or payload.get("arguments") or {}
    if isinstance(ti, dict):
        for k in ("file_path", "path", "target_file", "Path", "filePath", "file"):
            val = ti.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        edits = ti.get("edits")
        if isinstance(edits, list) and edits and isinstance(edits[0], dict):
            p = edits[0].get("path") or edits[0].get("file_path")
            if isinstance(p, str) and p.strip():
                return p.strip()
    for k in ("file_path", "path", "file"):
        val = payload.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _locate_edit_line_from_payload(fp: Path, payload: dict[str, Any]) -> int:
    """Locate 1-based line number of an upcoming Edit/MultiEdit target inside `fp` for method-level slicing."""
    if not fp.is_file():
        return 0
    ti = payload.get("tool_input") or payload.get("input") or payload.get("arguments") or {}
    if not isinstance(ti, dict):
        return 0
    for lk in ("start_line", "StartLine", "line", "lineNumber"):
        lv = ti.get(lk)
        if isinstance(lv, int) and lv > 0:
            return lv
    snippet = ""
    for sk in ("old_string", "old_str", "target", "Target", "oldText"):
        sv = ti.get(sk)
        if isinstance(sv, str) and sv.strip():
            snippet = sv
            break
    if not snippet:
        edits = ti.get("edits") or ti.get("Edits")
        if isinstance(edits, list) and edits and isinstance(edits[0], dict):
            for sk in ("old_string", "old_str", "target", "Target"):
                sv = edits[0].get(sk)
                if isinstance(sv, str) and sv.strip():
                    snippet = sv
                    break
    if not snippet:
        return 0
    txt = read_text(fp)
    pos = txt.find(snippet)
    if pos == -1:
        first_non_empty = next((ln.strip() for ln in snippet.splitlines() if len(ln.strip()) >= 12), "")
        if first_non_empty:
            pos = txt.find(first_non_empty)
    return (txt.count("\n", 0, pos) + 1) if pos >= 0 else 0


def _resolve_rel_inside_root(root: Path, raw_target: str) -> str:
    if not raw_target:
        return ""
    p = Path(raw_target)
    absp = p.resolve() if p.is_absolute() else (root / p).resolve()
    try:
        return absp.relative_to(root.resolve()).as_posix()
    except ValueError:
        return ""


def format_hook_response(
    text: str,
    payload: dict[str, Any],
    event_default: str,
    deny: bool = False,
) -> str:
    if not text.strip():
        return ""
    ev_name = payload.get("hook_event_name") or payload.get("hookEventName") or ""
    if ev_name in ("PreToolUse", "PostToolUse"):
        if deny and ev_name == "PreToolUse":
            return json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": text.strip(),
                }
            }, ensure_ascii=False) + "\n"
        return json.dumps({
            "hookSpecificOutput": {
                "hookEventName": ev_name,
                "additionalContext": text.strip(),
            }
        }, ensure_ascii=False) + "\n"
    if ev_name == "Stop":
        if deny:
            return json.dumps({"decision": "block", "reason": text.strip()}, ensure_ascii=False) + "\n"
        return json.dumps({"systemMessage": text.strip()}, ensure_ascii=False) + "\n"
    return text if text.endswith("\n") else (text + "\n")


def run_pre_search_hook(
    root: Path,
    payload: dict[str, Any] | None = None,
    strict: bool = False,
    no_dedup: bool = False,
) -> dict[str, Any]:
    """Graph-first `PreToolUse` hook for Grep/Glob: nudges (default) or denies (`--strict`) raw code searches until the graph is queried once."""
    pl = payload or {}
    sess_id = str(pl.get("session_id") or pl.get("sessionId") or os.environ.get("CLAUDE_SESSION_ID") or "")
    raw_path = extract_target_file_from_payload(pl)
    if raw_path:
        rel_p = _resolve_rel_inside_root(root, raw_path)
        if rel_p and (
            rel_p.startswith(("docs/", ".git/", ".claude/", ".cursor/", "node_modules/"))
            or Path(rel_p).suffix.lower() in (".md", ".json", ".yml", ".yaml", ".toml", ".txt")
        ):
            return {"triggered": False, "denied": False, "reason": "non_code_search_path", "text": "", "output": ""}
    if _has_recent_graph_query(root, sess_id):
        return {"triggered": False, "denied": False, "reason": "graph_already_queried", "text": "", "output": ""}

    if strict:
        text = (
            "[cotouch --strict | graph-first guard] Query the local code knowledge graph once before running raw Grep/Glob "
            "on source code: run `cotouch brief <target>` or `cotouch locate \"<query>\"` (or MCP `cotouch_brief` / `cotouch_locate` / `cotouch_route_map`). "
            "Raw search unlocks automatically immediately after a graph query.\n"
        )
        return {
            "triggered": True,
            "denied": True,
            "reason": "strict_graph_first_required",
            "text": text,
            "output": format_hook_response(text, pl, "PreToolUse", deny=True),
        }

    if not no_dedup and _already_seen_and_mark(root, sess_id, "__pre_search_nudge__"):
        return {"triggered": False, "denied": False, "reason": "deduplicated_in_session", "text": "", "output": ""}
    text = (
        "[cotouch pre-search] Tip: run `cotouch brief <target>` or `cotouch locate \"<query>\"` (or MCP `cotouch_brief` / `cotouch_locate`) "
        "first to locate entry files and see hidden table bypasses, Spring AOP aspects, and cross-repo callers in 1 call instead of blind Grep/Glob.\n"
    )
    return {
        "triggered": True,
        "denied": False,
        "reason": "graph_first_nudge",
        "text": text,
        "output": format_hook_response(text, pl, "PreToolUse", deny=False),
    }


def run_pre_edit_hook(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    cg: dict[str, Any],
    payload: dict[str, Any] | None = None,
    explicit_file: str = "",
    no_dedup: bool = False,
    strict: bool = False,
) -> dict[str, Any]:
    pl = payload or {}
    raw_file = extract_target_file_from_payload(pl, explicit_file=explicit_file)
    rel = _resolve_rel_inside_root(root, raw_file)
    if not rel or not is_production_source(rel):
        return {"triggered": False, "denied": False, "verdict": "ALLOW", "reason": "non_production_or_outside_root", "text": "", "output": ""}
    ext = Path(rel).suffix.lower()
    if ext not in (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql", ".prisma"):
        return {"triggered": False, "denied": False, "verdict": "ALLOW", "reason": "unsupported_ext", "text": "", "output": ""}

    sess_id = str(pl.get("session_id") or pl.get("sessionId") or os.environ.get("CLAUDE_SESSION_ID") or "")
    fp_full = root / rel
    edit_line = _locate_edit_line_from_payload(fp_full, pl) if fp_full.is_file() else 0

    # If editing a brand-new file that does not exist on disk yet, pass its stem; if edit line is known, slice to enclosing method
    target_arg = (f"{rel}:{edit_line}" if edit_line > 0 else rel) if fp_full.is_file() else Path(rel).stem
    br = build_brief(root, prof, graph_dir, sib, targets=[target_arg], cg=cg)
    m_slices = br.get("methodSlices") or []
    sliced_meth = m_slices[0]["method"] if m_slices else ""
    decision = br.get("decision") or {"verdict": "ALLOW", "reasons": []}
    verdict = str(decision.get("verdict") or "ALLOW")

    must = br.get("mustCheckTouchpoints") or []
    bypasses = [
        f"{_pretty_entity_name(x['entity'])} ({x['file']})"
        for x in must
        if any(r.startswith(("bypass writer", "bypass mutator")) for r in (x.get("reasons") or ()))
    ]
    xml_or_mappers = [
        f"{_pretty_entity_name(x['entity'])} ({x['file']})"
        for x in must
        if x.get("role") in ("mapper_xml", "mapper", "entity")
    ]
    dto_or_callers = [
        _pretty_entity_name(x["entity"])
        for x in must
        if x.get("role") in ("vo", "convert", "controller", "fe_view", "fe_store")
    ]
    inv_ch = br.get("invisibleChannels") or {}
    aop_aspects = [
        f"{a['pointcut']} ({_pretty_entity_name(a['aspect'])})" if a.get("direction") == "advised_by"
        else f"advises {_pretty_entity_name(a['target'])} ({a['pointcut']})"
        for a in (inv_ch.get("aopAspects") or ())
    ]
    ev_consumers = [
        f"{ev['key']} -> {', '.join(_pretty_entity_name(c) for c in ev.get('consumers', [])[:3])}"
        for ev in (inv_ch.get("events") or ())
        if ev.get("consumers")
    ]
    cache_or_locks = [
        f"cache:{ck['key']}" for ck in (inv_ch.get("caches") or ())
    ] + [
        f"lock:{lk['key']}" for lk in (inv_ch.get("locks") or ())
    ]
    tla_specs = br.get("tlaSpecs") or []
    sweep = br.get("sweepMode") or {}
    aff_tests = br.get("affectedTests") or []
    has_hazard = bool(
        verdict in ("HOLD", "WARN") or bypasses or aop_aspects or xml_or_mappers or ev_consumers or cache_or_locks or tla_specs or sweep.get("triggered") or br.get("tier") == "T2"
    )
    if not has_hazard:
        return {"triggered": False, "denied": False, "verdict": "ALLOW", "reason": "low_risk_no_hidden_channels", "file": rel, "text": "", "output": ""}

    hdr_loc = f"`{rel}#{sliced_meth}`" if sliced_meth else f"`{rel}`"
    # In `--strict` mode, HOLD-verdict edits are denied until the agent reviews `cotouch brief <file>` once in this session
    if strict and verdict == "HOLD" and not _is_file_briefed(root, sess_id, rel):
        why_hold = "; ".join(decision.get("reasons") or ["high-impact invariants or bypass writers"])
        deny_lines = [
            f"[cotouch --strict | HOLD] Blocked unbriefed high-risk edit to {hdr_loc}: {why_hold}.",
            f"  - Run `cotouch brief {rel}` (or MCP `cotouch_brief`) first to review coupled touchpoints and unlock editing.",
        ]
        if bypasses:
            deny_lines.append(f"  - Bypass writers: {', '.join(bypasses[:3])}")
        if aop_aspects:
            deny_lines.append(f"  - Spring AOP: {', '.join(aop_aspects[:3])}")
        if tla_specs:
            deny_lines.append(f"  - TLA+ invariants: {', '.join(tla_specs[:3])}")
        dtext = "\n".join(deny_lines) + "\n"
        return {
            "triggered": True,
            "denied": True,
            "verdict": verdict,
            "file": rel,
            "method": sliced_meth,
            "text": dtext,
            "output": format_hook_response(dtext, pl, "PreToolUse", deny=True),
        }

    dedup_key = f"{rel}#{sliced_meth}" if sliced_meth else rel
    if not no_dedup and _already_seen_and_mark(root, sess_id, dedup_key):
        return {"triggered": False, "denied": False, "verdict": verdict, "reason": "deduplicated_in_session", "file": rel, "text": "", "output": ""}

    lines = [f"[cotouch pre-edit | {verdict}] Editing {hdr_loc}:"]
    if decision.get("reasons") and verdict in ("HOLD", "WARN"):
        lines.append(f"  - Decision Gate: {verdict} — {'; '.join(decision['reasons'][:2])}")
    if bypasses:
        lines.append(f"  - Same-table/store bypass writers to verify: {', '.join(bypasses[:3])}")
    if aop_aspects:
        lines.append(f"  - Spring AOP interceptors: {', '.join(aop_aspects[:3])}")
    if ev_consumers:
        lines.append(f"  - Async Event/MQ channels: {'; '.join(ev_consumers[:3])}")
    if cache_or_locks:
        lines.append(f"  - Shared Cache/Lock keys: {', '.join(cache_or_locks[:4])}")
    if xml_or_mappers:
        lines.append(f"  - Coupled Mapper / XML / Entity: {', '.join(xml_or_mappers[:4])}")
    if dto_or_callers:
        lines.append(f"  - Coupled DTO / callers: {', '.join(dto_or_callers[:5])}")
    if tla_specs:
        lines.append(f"  - TLA+ safety invariants: {', '.join(tla_specs[:3])}")
    if sweep.get("triggered"):
        lines.append(f"  - High fan-in ({sweep.get('maxInDegree')} dependents): run full symbol search (`rg -w`) if changing signatures.")
    if aff_tests:
        lines.append(f"  - Affected tests to run after edit: {', '.join(t['runHint'] for t in aff_tests[:2])}")
    text = "\n".join(lines) + "\n"
    return {
        "triggered": True,
        "denied": False,
        "verdict": verdict,
        "file": rel,
        "method": sliced_meth,
        "text": text,
        "output": format_hook_response(text, pl, "PreToolUse", deny=False),
    }


def run_post_edit_hook(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    cg: dict[str, Any],
    payload: dict[str, Any] | None = None,
    include_medium: bool = False,
) -> dict[str, Any]:
    pl = payload or {}
    res = run_check_diff(root, prof, graph_dir, cg)
    should_alert = (res["highCount"] > 0) or (include_medium and res["mediumCount"] > 0)
    if not should_alert:
        return {"triggered": False, "highCount": res["highCount"], "mediumCount": res["mediumCount"], "text": "", "output": ""}
    text = res["compact"]
    aff_tests = res.get("affectedTests") or []
    if aff_tests:
        text = text.rstrip("\n") + f"\n  - Affected tests: {', '.join(t['runHint'] for t in aff_tests[:2])}\n"
    return {
        "triggered": True,
        "highCount": res["highCount"],
        "mediumCount": res["mediumCount"],
        "text": text,
        "output": format_hook_response(text, pl, "PostToolUse", deny=False),
    }


def run_stop_hook(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    cg: dict[str, Any],
    payload: dict[str, Any] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Completion (`Stop`) gate: catches deterministic HIGH cross-layer contract breaks before an agent declares done."""
    pl = payload or {}
    # Always honor Claude Code's anti-infinite-loop flag
    if pl.get("stop_hook_active"):
        return {"triggered": False, "blocked": False, "reason": "stop_hook_already_active", "text": "", "output": ""}
    res = run_check_diff(root, prof, graph_dir, cg)
    if res["changedFileCount"] == 0 or res["highCount"] == 0:
        return {"triggered": False, "blocked": False, "highCount": res["highCount"], "mediumCount": res["mediumCount"], "text": "", "output": ""}
    highs = [f for f in res.get("findings", []) if f.get("severity") == "HIGH"]
    lines = [
        f"[cotouch Stop Gate] {res['highCount']} deterministic HIGH cross-layer contract error(s) remain in the working tree:",
    ]
    for f in highs[:5]:
        lines.append(f"  - [{f['code']}] {f['message']}")
    aff_tests = res.get("affectedTests") or []
    if aff_tests:
        lines.append(f"  - Run affected tests: {', '.join(t['runHint'] for t in aff_tests[:2])}")
    lines.append("  - Fix the broken contract(s) (or re-verify with `cotouch check-diff`) before concluding.")
    text = "\n".join(lines) + "\n"
    return {
        "triggered": True,
        "blocked": bool(strict),
        "highCount": res["highCount"],
        "mediumCount": res["mediumCount"],
        "text": text,
        "output": format_hook_response(text, pl, "Stop", deny=bool(strict)),
    }


def _resolve_hook_cli_command() -> str:
    found = shutil.which("cotouch")
    if found:
        return f'"{Path(os.path.abspath(found)).as_posix()}"'
    # Preserve virtualenv symlink (never `.resolve()`, which dereferences `.venv/bin/python` to system Python)
    py_exe = Path(os.path.abspath(sys.executable)).as_posix()
    cli_script = Path(__file__).resolve().parents[2] / "scripts" / "cotouch_cli.py"
    if cli_script.is_file():
        return f'"{py_exe}" "{cli_script.as_posix()}"'
    return f'"{py_exe}" -m cotouch'


def _resolve_mcp_server_entry(root: Path) -> tuple[str, list[str]]:
    found = shutil.which("cotouch")
    if found:
        return Path(os.path.abspath(found)).as_posix(), ["mcp", "--root", root.resolve().as_posix()]
    py_exe = Path(os.path.abspath(sys.executable)).as_posix()
    cli_script = Path(__file__).resolve().parents[2] / "scripts" / "cotouch_cli.py"
    if cli_script.is_file():
        return py_exe, [cli_script.as_posix(), "mcp", "--root", root.resolve().as_posix()]
    return py_exe, ["-m", "cotouch", "mcp", "--root", root.resolve().as_posix()]


def _install_git_hook_script(git_hook: Path, marker: str, script_body: str, append_snippet: str, dry_run: bool) -> None:
    if dry_run:
        return
    git_hook.parent.mkdir(parents=True, exist_ok=True)
    if git_hook.is_file():
        existing = git_hook.read_text(encoding="utf-8", errors="replace")
        if marker not in existing:
            merged = existing.rstrip() + "\n\n" + append_snippet.lstrip("\n")
            git_hook.write_text(merged, encoding="utf-8", newline="\n")
    else:
        git_hook.write_text(script_body, encoding="utf-8", newline="\n")
    try:
        git_hook.chmod(git_hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass


def install_hooks(
    root: Path,
    target: str = "auto",
    dry_run: bool = False,
    strict: bool = False,
) -> dict[str, Any]:
    """Configure zero-turn AI editor hooks, multi-IDE MCP configs, and auto-fresh Git hooks."""
    cmd_base = _resolve_hook_cli_command()
    installed: list[str] = []
    actions: list[dict[str, Any]] = []

    do_claude = target in ("claude", "all", "auto")
    do_git = target in ("git", "all", "auto") and (root / ".git").is_dir()
    do_cursor = target in ("cursor", "all") or (target == "auto" and (root / ".cursor").is_dir())
    do_codex = target in ("codex", "all") or (target == "auto" and (root / ".codex").is_dir())
    do_gemini = target in ("gemini", "all") or (target == "auto" and (root / ".gemini").is_dir())
    do_windsurf = target in ("windsurf", "all") or (target == "auto" and (root / ".windsurf").is_dir())
    do_trae = target in ("trae", "all") or (target == "auto" and (root / ".trae").is_dir())
    do_mcp = target in ("mcp", "all") or (target == "auto" and (root / ".mcp.json").is_file())

    if do_claude:
        settings_path = root / ".claude" / "settings.local.json"
        cfg: dict[str, Any] = {}
        if settings_path.is_file():
            try:
                cfg = json.loads(settings_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                cfg = {}
        hooks_obj = cfg.setdefault("hooks", {})
        strict_flag = " --strict" if strict else ""
        pre_edit_cmd = f"{cmd_base} hook pre-edit{strict_flag}"
        pre_search_cmd = f"{cmd_base} hook pre-search{strict_flag}"
        post_edit_cmd = f"{cmd_base} hook post-edit"
        stop_cmd = f"{cmd_base} hook stop{strict_flag}"

        def _upsert_claude_hook(ev_key: str, matcher: str | None, tag: str, h_cmd: str) -> None:
            ev_list = hooks_obj.setdefault(ev_key, [])
            for entry in ev_list:
                raw_e = json.dumps(entry)
                if "cotouch" in raw_e and tag in raw_e:
                    entry["hooks"] = [{"type": "command", "command": h_cmd}]
                    if matcher is not None:
                        entry["matcher"] = matcher
                    return
            new_entry: dict[str, Any] = {"hooks": [{"type": "command", "command": h_cmd}]}
            if matcher is not None:
                new_entry["matcher"] = matcher
            ev_list.append(new_entry)

        _upsert_claude_hook("PreToolUse", "Edit|MultiEdit|Write", "hook pre-edit", pre_edit_cmd)
        if strict:
            _upsert_claude_hook("PreToolUse", "Grep|Glob", "hook pre-search", pre_search_cmd)
        else:
            # Remove any previously installed strict `pre-search` hook when switching back to default mode
            pre_list = hooks_obj.get("PreToolUse") or []
            hooks_obj["PreToolUse"] = [
                entry for entry in pre_list
                if not ("cotouch" in json.dumps(entry) and "hook pre-search" in json.dumps(entry))
            ]
        _upsert_claude_hook("PostToolUse", "Edit|MultiEdit|Write", "hook post-edit", post_edit_cmd)
        _upsert_claude_hook("Stop", None, "hook stop", stop_cmd)

        actions.append({
            "target": "claude",
            "path": str(settings_path),
            "strict": strict,
            "preCommand": pre_edit_cmd,
            "preSearchCommand": pre_search_cmd if strict else "",
            "postCommand": post_edit_cmd,
            "stopCommand": stop_cmd,
        })
        if not dry_run:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            installed.append(str(settings_path))

    m_cmd, m_args = _resolve_mcp_server_entry(root)
    json_mcp_targets = (
        ("cursor", do_cursor, root / ".cursor" / "mcp.json"),
        ("gemini", do_gemini, root / ".gemini" / "settings.json"),
        ("windsurf", do_windsurf, root / ".windsurf" / "mcp.json"),
        ("trae", do_trae, root / ".trae" / "mcp.json"),
        ("mcp", do_mcp, root / ".mcp.json"),
    )
    for mcp_target, enabled, mcp_path in json_mcp_targets:
        if not enabled:
            continue
        m_cfg: dict[str, Any] = {}
        if mcp_path.is_file():
            try:
                m_cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                m_cfg = {}
        servers = m_cfg.setdefault("mcpServers", {})
        servers["cotouch"] = {"command": m_cmd, "args": m_args}
        actions.append({"target": mcp_target, "path": str(mcp_path), "command": m_cmd, "args": m_args})
        if not dry_run:
            mcp_path.parent.mkdir(parents=True, exist_ok=True)
            mcp_path.write_text(json.dumps(m_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            installed.append(str(mcp_path))

    if do_codex:
        import re as _re
        codex_toml = root / ".codex" / "config.toml"
        args_toml = ", ".join(json.dumps(a) for a in m_args)
        toml_block = f'[mcp_servers.cotouch]\ncommand = {json.dumps(m_cmd)}\nargs = [{args_toml}]\n'
        actions.append({"target": "codex", "path": str(codex_toml), "command": m_cmd, "args": m_args})
        if not dry_run:
            codex_toml.parent.mkdir(parents=True, exist_ok=True)
            existing_toml = codex_toml.read_text(encoding="utf-8", errors="replace") if codex_toml.is_file() else ""
            sec_re = _re.compile(r"(?ms)^\[mcp_servers\.cotouch\]\s*\n.*?(?=^\[|\Z)")
            if sec_re.search(existing_toml):
                updated_toml = sec_re.sub(toml_block + "\n", existing_toml, count=1)
            else:
                updated_toml = (existing_toml.rstrip() + "\n\n" + toml_block).lstrip("\n")
            codex_toml.write_text(updated_toml, encoding="utf-8", newline="\n")
            installed.append(str(codex_toml))

    if do_git:
        hooks_dir = root / ".git" / "hooks"
        # 1. pre-commit: blocks ONLY deterministic HIGH cross-layer contract breaks
        pre_commit = hooks_dir / "pre-commit"
        pre_line = f'{cmd_base} check-diff --root "$ROOT" --staged --format compact --strict'
        pre_body = (
            "#!/usr/bin/env sh\n"
            "# Managed by `cotouch setup` — blocks ONLY deterministic HIGH cross-layer contract breaks.\n"
            "set -eu\n"
            'ROOT="$(git rev-parse --show-toplevel)"\n'
            f"{pre_line}\n"
        )
        pre_append = f'# cotouch post-edit omission gate\nROOT="$(git rev-parse --show-toplevel)"\n{pre_line}\n'
        actions.append({"target": "git", "hook": "pre-commit", "path": str(pre_commit), "command": pre_line})
        _install_git_hook_script(pre_commit, "check-diff", pre_body, pre_append, dry_run)
        if not dry_run:
            installed.append(str(pre_commit))

        # 2. post-commit & post-checkout: truly non-blocking background incremental cache refresh
        refresh_line = f'({cmd_base} scan --root "$ROOT" --quiet </dev/null >/dev/null 2>&1 || true) &'
        for gh_name in ("post-commit", "post-checkout"):
            gh_path = hooks_dir / gh_name
            branch_guard = '[ "${3:-1}" = "1" ] || exit 0\n' if gh_name == "post-checkout" else ""
            gh_body = (
                "#!/usr/bin/env sh\n"
                "# Managed by `cotouch setup` — refreshes local incremental scan cache asynchronously.\n"
                f"{branch_guard}"
                'ROOT="$(git rev-parse --show-toplevel)"\n'
                f"{refresh_line}\n"
            )
            gh_append = (
                f'# cotouch incremental cache refresh\n'
                + ('if [ "${3:-1}" = "1" ]; then\n' if gh_name == "post-checkout" else "")
                + f'ROOT="$(git rev-parse --show-toplevel)"\n{refresh_line}\n'
                + ("fi\n" if gh_name == "post-checkout" else "")
            )
            actions.append({"target": "git", "hook": gh_name, "path": str(gh_path), "command": refresh_line})
            _install_git_hook_script(gh_path, "cotouch", gh_body, gh_append, dry_run)
            if not dry_run:
                installed.append(str(gh_path))

    return {
        "ok": True,
        "dryRun": dry_run,
        "strict": strict,
        "target": target,
        "installed": installed,
        "actions": actions,
    }
