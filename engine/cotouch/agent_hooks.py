"""Zero-turn `PreToolUse` / `PostToolUse` agent hooks & 1-command hook installer (Claude Code, Cursor, Git pre-commit).

Design goals:
- 0 extra LLM tool-call turns: fires automatically when an AI coding agent edits a production file.
- 0 token noise on safe files: outputs 0 bytes unless the file touches shared table/store bypass writers, bound XMLs, T2/TLA+ invariants, or >=20 fan-in hubs.
- Per-session deduplication: warns at most once per `(session, file)` within 2 hours so repeated edits to the same file pay 0 extra tokens.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from .brief import _pretty_entity_name, build_brief
from .check_diff import run_check_diff
from .common import read_text
from .scan import is_production_source

DEDUP_TTL_SECONDS = 7200  # 2 hours


def _seen_cache_file(root: Path, session_id: str) -> Path:
    key = hashlib.sha256(f"{root.resolve()}::{session_id or 'default'}".encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-hook-seen-{key}.json"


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


def format_hook_response(text: str, payload: dict[str, Any], event_default: str) -> str:
    if not text.strip():
        return ""
    # When invoked by Claude Code hooks JSON protocol, wrap in hookSpecificOutput.additionalContext
    ev_name = payload.get("hook_event_name") or payload.get("hookEventName") or ""
    if ev_name in ("PreToolUse", "PostToolUse"):
        return json.dumps({
            "hookSpecificOutput": {
                "hookEventName": ev_name,
                "additionalContext": text.strip(),
            }
        }, ensure_ascii=False) + "\n"
    return text if text.endswith("\n") else (text + "\n")


def run_pre_edit_hook(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    cg: dict[str, Any],
    payload: dict[str, Any] | None = None,
    explicit_file: str = "",
    no_dedup: bool = False,
) -> dict[str, Any]:
    pl = payload or {}
    raw_file = extract_target_file_from_payload(pl, explicit_file=explicit_file)
    rel = _resolve_rel_inside_root(root, raw_file)
    if not rel or not is_production_source(rel):
        return {"triggered": False, "reason": "non_production_or_outside_root", "text": "", "output": ""}
    ext = Path(rel).suffix.lower()
    if ext not in (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql", ".prisma"):
        return {"triggered": False, "reason": "unsupported_ext", "text": "", "output": ""}

    sess_id = str(pl.get("session_id") or pl.get("sessionId") or os.environ.get("CLAUDE_SESSION_ID") or "")
    fp_full = root / rel
    edit_line = _locate_edit_line_from_payload(fp_full, pl) if fp_full.is_file() else 0

    # If editing a brand-new file that does not exist on disk yet, pass its stem; if edit line is known, slice to enclosing method
    target_arg = (f"{rel}:{edit_line}" if edit_line > 0 else rel) if fp_full.is_file() else Path(rel).stem
    br = build_brief(root, prof, graph_dir, sib, targets=[target_arg], cg=cg)
    m_slices = br.get("methodSlices") or []
    sliced_meth = m_slices[0]["method"] if m_slices else ""
    dedup_key = f"{rel}#{sliced_meth}" if sliced_meth else rel
    if not no_dedup and _already_seen_and_mark(root, sess_id, dedup_key):
        return {"triggered": False, "reason": "deduplicated_in_session", "file": rel, "text": "", "output": ""}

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
    has_hazard = bool(
        bypasses or xml_or_mappers or ev_consumers or cache_or_locks or tla_specs or sweep.get("triggered") or br.get("tier") == "T2"
    )
    if not has_hazard:
        return {"triggered": False, "reason": "low_risk_no_hidden_channels", "file": rel, "text": "", "output": ""}

    hdr_loc = f"`{rel}#{sliced_meth}`" if sliced_meth else f"`{rel}`"
    lines = [f"[cotouch pre-edit guardrail] Editing {hdr_loc}:"]
    if bypasses:
        lines.append(f"  - Same-table/store bypass writers to verify: {', '.join(bypasses[:3])}")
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
    text = "\n".join(lines) + "\n"
    return {
        "triggered": True,
        "file": rel,
        "method": sliced_meth,
        "text": text,
        "output": format_hook_response(text, pl, "PreToolUse"),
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
    return {
        "triggered": True,
        "highCount": res["highCount"],
        "mediumCount": res["mediumCount"],
        "text": text,
        "output": format_hook_response(text, pl, "PostToolUse"),
    }


def _resolve_hook_cli_command() -> str:
    if shutil.which("cotouch"):
        return "cotouch"
    cli_script = Path(__file__).resolve().parents[2] / "scripts" / "cotouch_cli.py"
    if cli_script.is_file():
        return f'python "{cli_script.as_posix()}"'
    return "python -m cotouch"


def _resolve_mcp_server_entry(root: Path) -> tuple[str, list[str]]:
    cli_script = Path(__file__).resolve().parents[2] / "scripts" / "cotouch_cli.py"
    if cli_script.is_file():
        return "python", [cli_script.as_posix(), "mcp", "--root", root.resolve().as_posix()]
    return "cotouch", ["mcp", "--root", root.resolve().as_posix()]


def install_hooks(root: Path, target: str = "all", dry_run: bool = False) -> dict[str, Any]:
    """Configure zero-turn AI editor hooks, stdio MCP server config, and/or Git pre-commit omission gate."""
    cmd_base = _resolve_hook_cli_command()
    installed: list[str] = []
    actions: list[dict[str, Any]] = []

    do_claude = target in ("claude", "all", "auto")
    do_git = target in ("git", "all", "auto") and (root / ".git").is_dir()
    do_cursor = target == "cursor" or (target == "auto" and (root / ".cursor").is_dir())
    do_mcp = target == "mcp" or (target == "auto" and (root / ".mcp.json").is_file())

    if do_claude:
        settings_path = root / ".claude" / "settings.local.json"
        cfg: dict[str, Any] = {}
        if settings_path.is_file():
            try:
                cfg = json.loads(settings_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                cfg = {}
        hooks_obj = cfg.setdefault("hooks", {})
        pre_cmd = f"{cmd_base} hook pre-edit"
        post_cmd = f"{cmd_base} hook post-edit"

        for ev_key, h_cmd in (("PreToolUse", pre_cmd), ("PostToolUse", post_cmd)):
            ev_list = hooks_obj.setdefault(ev_key, [])
            already = any("hook " in json.dumps(entry) and "cotouch" in json.dumps(entry) for entry in ev_list)
            if not already:
                ev_list.append({
                    "matcher": "Edit|MultiEdit|Write",
                    "hooks": [{"type": "command", "command": h_cmd}],
                })
        actions.append({"target": "claude", "path": str(settings_path), "preCommand": pre_cmd, "postCommand": post_cmd})
        if not dry_run:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            installed.append(str(settings_path))

    for mcp_target, mcp_path in (("cursor", root / ".cursor" / "mcp.json"), ("mcp", root / ".mcp.json")):
        if (mcp_target == "cursor" and not do_cursor) or (mcp_target == "mcp" and not do_mcp):
            continue
        m_cfg: dict[str, Any] = {}
        if mcp_path.is_file():
            try:
                m_cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                m_cfg = {}
        servers = m_cfg.setdefault("mcpServers", {})
        m_cmd, m_args = _resolve_mcp_server_entry(root)
        servers["cotouch"] = {"command": m_cmd, "args": m_args}
        actions.append({"target": mcp_target, "path": str(mcp_path), "command": m_cmd, "args": m_args})
        if not dry_run:
            mcp_path.parent.mkdir(parents=True, exist_ok=True)
            mcp_path.write_text(json.dumps(m_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            installed.append(str(mcp_path))

    if do_git:
        git_hook = root / ".git" / "hooks" / "pre-commit"
        hook_line = f'{cmd_base} check-diff --root "$ROOT" --staged --format compact --strict'
        script_body = (
            "#!/usr/bin/env sh\n"
            "# Managed by `cotouch setup` — blocks ONLY deterministic HIGH cross-layer contract breaks.\n"
            "set -eu\n"
            'ROOT="$(git rev-parse --show-toplevel)"\n'
            f"{hook_line}\n"
        )
        actions.append({"target": "git", "path": str(git_hook), "command": hook_line})
        if not dry_run:
            git_hook.parent.mkdir(parents=True, exist_ok=True)
            if git_hook.is_file():
                existing = git_hook.read_text(encoding="utf-8", errors="replace")
                if "check-diff" not in existing:
                    merged = existing.rstrip() + f"\n\n# cotouch post-edit omission gate\nROOT=\"$(git rev-parse --show-toplevel)\"\n{hook_line}\n"
                    git_hook.write_text(merged, encoding="utf-8", newline="\n")
            else:
                git_hook.write_text(script_body, encoding="utf-8", newline="\n")
            try:
                git_hook.chmod(git_hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            except OSError:
                pass
            installed.append(str(git_hook))

    return {
        "ok": True,
        "dryRun": dry_run,
        "target": target,
        "installed": installed,
        "actions": actions,
    }
