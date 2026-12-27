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
from .scan import is_production_source, is_test_source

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


def extract_search_query_from_payload(payload: dict[str, Any]) -> str:
    """Extract search pattern/query from Grep/Glob/Bash tool inputs for fast graph enrichment."""
    ti = payload.get("tool_input") or payload.get("input") or payload.get("arguments") or {}
    if isinstance(ti, dict):
        for k in ("pattern", "query", "Query", "Pattern", "glob"):
            val = ti.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
        cmd = ti.get("command")
        if isinstance(cmd, str) and cmd.strip():
            # Extract first non-flag search term after `rg` or `grep`
            import shlex
            try:
                toks = shlex.split(cmd)
            except ValueError:
                toks = cmd.split()
            for i, tok in enumerate(toks):
                base = Path(tok).name.lower()
                if base in ("rg", "grep", "egrep", "fgrep", "ag"):
                    for nxt in toks[i + 1 :]:
                        if nxt.startswith("-"):
                            continue
                        if len(nxt) >= 3:
                            return nxt
                    break
    for k in ("pattern", "query"):
        val = payload.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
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
    if ev_name in ("SessionStart", "sessionStart"):
        if ev_name == "sessionStart" or os.environ.get("CURSOR_PLUGIN_ROOT"):
            return json.dumps({"additional_context": text.strip()}, ensure_ascii=False) + "\n"
        return json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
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
    """Graph-first `PreToolUse` hook for Grep/Glob: enriches searches from warm SQLite graph (default) or denies (`--strict`) until graph queried."""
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

    if strict:
        if _has_recent_graph_query(root, sess_id):
            return {"triggered": False, "denied": False, "reason": "graph_already_queried", "text": "", "output": ""}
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

    # Default non-blocking mode: enrich Grep/Glob with fast (<30ms) warm SQLite graph hits & hidden bypasses
    search_q = extract_search_query_from_payload(pl)
    if search_q:
        from .lexical import try_enrich_query_from_store
        enriched = try_enrich_query_from_store(root, search_q, limit=4)
        if enriched and enriched.get("hits"):
            dedup_q = "__enrich__:" + " ".join(enriched.get("terms") or [search_q.lower()])[:80]
            if not no_dedup and _already_seen_and_mark(root, sess_id, dedup_q):
                return {"triggered": False, "denied": False, "reason": "deduplicated_in_session", "text": "", "output": ""}
            top_files = [h["file"] for h in enriched["hits"][:4]]
            lines = [
                f'[cotouch graph context for "{search_q[:60]}"] Warm local graph hits (0 tokens):',
                f"  - Top matched files: {', '.join(top_files)}",
            ]
            meta_parts: list[str] = []
            if enriched.get("tables"):
                meta_parts.append("DB tables: " + ", ".join(enriched["tables"][:4]))
            if enriched.get("routes"):
                meta_parts.append("Routes: " + ", ".join(enriched["routes"][:3]))
            if meta_parts:
                lines.append("  - " + " | ".join(meta_parts))
            if enriched.get("bypassWriters"):
                lines.append("  - Same-table bypass/async writers: " + ", ".join(enriched["bypassWriters"][:3]))
            if enriched.get("coupledFrontend"):
                lines.append("  - Coupled frontend callers: " + ", ".join(enriched["coupledFrontend"][:3]))
            if enriched.get("aopAspects"):
                lines.append("  - Spring AOP aspects: " + ", ".join(enriched["aopAspects"][:3]))
            lines.append(f"  - Before editing `{top_files[0]}`, run `cotouch brief {top_files[0]}` (or MCP `cotouch_brief`) for full blast radius.")
            text = "\n".join(lines) + "\n"
            return {
                "triggered": True,
                "denied": False,
                "reason": "graph_enriched",
                "enriched": enriched,
                "text": text,
                "output": format_hook_response(text, pl, "PreToolUse", deny=False),
            }

    if _has_recent_graph_query(root, sess_id):
        return {"triggered": False, "denied": False, "reason": "graph_already_queried", "text": "", "output": ""}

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


def _looks_like_code_workspace(root: Path) -> bool:
    from .store import sqlite_db_path
    if sqlite_db_path(root).is_file():
        return True
    markers = (
        "pom.xml", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml",
        "requirements.txt", "go.mod", "Cargo.toml", "pages.json", "src", "app",
    )
    return any((root / m).exists() for m in markers)


def run_session_start_hook(
    root: Path,
    payload: dict[str, Any] | None = None,
    compact_only: bool = True,
) -> dict[str, Any]:
    """Post-compaction `SessionStart` anchor: re-injects 4-line cotouch reminder after context compaction (0 bytes on idle chat)."""
    pl = payload or {}
    source = str(pl.get("source") or pl.get("reason") or pl.get("trigger") or "").strip().lower()
    if compact_only and source and source not in ("compact", "compaction", "resume"):
        return {"triggered": False, "reason": "non_compact_session_start", "text": "", "output": ""}
    if not _looks_like_code_workspace(root):
        return {"triggered": False, "reason": "non_code_workspace", "text": "", "output": ""}
    text = (
        "[cotouch guardrail active — 0 LLM tokens, 100% local]\n"
        "- Before editing backend services/DTOs/XML/SQL/proto or frontend API/stores: silently run `cotouch brief <target>` (or MCP `cotouch_brief`).\n"
        "- Before concluding edits: silently run `cotouch check-diff` (or MCP `cotouch_check_diff`) and resolve all HIGH cross-layer breaks.\n"
        "- Unsure which command to pick? Run `cotouch auto` (auto-routes to locate/brief/check-diff/shape-check).\n"
    )
    ev_default = "SessionStart"
    if not pl.get("hook_event_name") and not pl.get("hookEventName"):
        pl = dict(pl)
        pl["hook_event_name"] = ev_default
    return {
        "triggered": True,
        "reason": "session_context_anchor",
        "text": text,
        "output": format_hook_response(text, pl, ev_default, deny=False),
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
    if not rel or not is_production_source(rel) or is_test_source(rel) or rel.lower().endswith(".d.ts"):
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
    sym_d = br.get("siblingSymmetry") or {}
    sym_alerts: list[str] = []
    for oa in (sym_d.get("overrideAsymmetries") or ())[:2]:
        outs = ", ".join(f"{o['className']}={o['effectiveValue']}" for o in (oa.get("outliers") or ())[:3])
        sym_alerts.append(f"{oa['baseClass']}#{oa['hookMethod']} ({oa['majorityCount']}/{oa['totalSubclasses']}={oa['majorityValue']}; outliers: {outs})")
    for pa in (sym_d.get("patternAsymmetries") or ())[:2]:
        outs = ", ".join(o["className"] for o in (pa.get("outliers") or ())[:3])
        sym_alerts.append(f"{pa['interface']}->{pa['patternCall']} ({pa['coveredCount']}/{pa['totalImpls']}; missing: {outs})")
    for eg in (sym_d.get("enumDispatchGaps") or ())[:2]:
        sym_alerts.append(f"{eg['enum']} dispatch gap ({', '.join(eg.get('missingConstants') or ())})")
    mrps = br.get("multiReadProjections") or []
    mrp_alerts = [
        f"{m['table']} -> {', '.join(r['name'] for r in (m.get('readers') or ())[:3])}"
        for m in mrps[:3]
    ]
    has_hazard = bool(
        verdict in ("HOLD", "WARN") or bypasses or aop_aspects or xml_or_mappers or ev_consumers or cache_or_locks or tla_specs or sweep.get("triggered") or sym_alerts or mrp_alerts or br.get("tier") == "T2"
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
    if sym_alerts:
        lines.append(f"  - Sibling symmetry outliers: {'; '.join(sym_alerts[:3])}")
    if mrp_alerts:
        lines.append(f"  - Independent read models / snapshots on written tables: {'; '.join(mrp_alerts[:3])}")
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


def _resolve_mcp_server_entry(root: Path, peer_specs: list[str] | None = None) -> tuple[str, list[str]]:
    peer_args: list[str] = []
    for p in (peer_specs or ()):
        if p and str(p).strip():
            peer_args.extend(["--peer", str(p).strip()])
    found = shutil.which("cotouch")
    if found:
        return Path(os.path.abspath(found)).as_posix(), ["mcp", "--root", root.resolve().as_posix(), *peer_args]
    py_exe = Path(os.path.abspath(sys.executable)).as_posix()
    cli_script = Path(__file__).resolve().parents[2] / "scripts" / "cotouch_cli.py"
    if cli_script.is_file():
        return py_exe, [cli_script.as_posix(), "mcp", "--root", root.resolve().as_posix(), *peer_args]
    return py_exe, ["-m", "cotouch", "mcp", "--root", root.resolve().as_posix(), *peer_args]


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


RULE_MARKER_START = "<!-- cotouch:start -->"
RULE_MARKER_END = "<!-- cotouch:end -->"

def _build_always_on_rule_body(peer_cli_flags: str = "") -> str:
    return (
        f"{RULE_MARKER_START}\n"
        "## cotouch — Automatic Cross-Layer Omission Guardrail\n"
        f"- **Before editing** any backend service, controller, DTO/VO, mapper/XML, SQL/schema, `.proto`, or frontend API/store/view: silently run `cotouch brief <target>{peer_cli_flags}` (or MCP `cotouch_brief`) — do NOT wait for the user to mention `cotouch`.\n"
        f"- **When searching unfamiliar business logic or error codes**: run `cotouch locate \"<query>\"{peer_cli_flags}` (or MCP `cotouch_locate`) before blind multi-file grep, and pass this rule to code-exploration subagents.\n"
        f"- **Before finishing edits**: silently run `cotouch check-diff{peer_cli_flags}` (or MCP `cotouch_check_diff`) and resolve all `HIGH` cross-layer contract breaks before declaring done.\n"
        "- **Static blind spots**: whenever output includes `blindSpots` (`RAW_RESPONSE_WRAPPER`, `LOW_FE_EXTRACTION`, etc.), read the 1–2 named files directly instead of assuming 0 findings means clean.\n"
        f"- **Single shortcut**: if unsure which command to pick, run `cotouch auto{peer_cli_flags}` (auto-routes to `locate`, `brief`, `check-diff`, or `shape-check`).\n"
        f"{RULE_MARKER_END}\n"
    )


_ALWAYS_ON_RULE_BODY = _build_always_on_rule_body()

_CURSOR_MDC_HEADER = (
    "---\n"
    "description: Automatic cross-layer blast-radius and post-edit omission guardrail via local cotouch engine (0 LLM tokens, offline).\n"
    "alwaysApply: true\n"
    "---\n\n"
)

_TRIGGER_ALWAYS_ON_HEADER = (
    "---\n"
    "trigger: always_on\n"
    "description: Automatic cross-layer blast-radius and post-edit omission guardrail via local cotouch engine (0 LLM tokens, offline).\n"
    "---\n\n"
)


def _upsert_marked_rule_file(rule_path: Path, block: str, dry_run: bool) -> str:
    """Idempotently insert or update a `<!-- cotouch:start -->...<!-- cotouch:end -->` block."""
    import re as _re
    if rule_path.is_file():
        existing = rule_path.read_text(encoding="utf-8", errors="replace")
        pat = _re.compile(r"(?s)<!--\s*cotouch:start\s*-->.*?<!--\s*cotouch:end\s*-->\n?")
        if pat.search(existing):
            updated = pat.sub(block, existing, count=1)
            status = "updated"
        else:
            sep = "\n\n" if existing.strip() else ""
            updated = existing.rstrip() + sep + block
            status = "appended"
    else:
        updated = block
        status = "created"
    if not dry_run:
        rule_path.parent.mkdir(parents=True, exist_ok=True)
        rule_path.write_text(updated, encoding="utf-8", newline="\n")
    return status


def _remove_marked_rule_file(rule_path: Path, dry_run: bool) -> bool:
    import re as _re
    if not rule_path.is_file():
        return False
    existing = rule_path.read_text(encoding="utf-8", errors="replace")
    pat = _re.compile(r"(?s)\n*<!--\s*cotouch:start\s*-->.*?<!--\s*cotouch:end\s*-->\n*")
    if not pat.search(existing):
        return False
    cleaned = pat.sub("\n", existing).strip()
    if not dry_run:
        if cleaned:
            rule_path.write_text(cleaned + "\n", encoding="utf-8", newline="\n")
        else:
            rule_path.unlink()
    return True


def _run_setup_warmup(
    root: Path,
    installed: list[str],
    rules_written: list[str],
    strict: bool = False,
    peer_specs: list[str] | None = None,
    prof: dict[str, Any] | None = None,
    sib: dict[str, dict[str, Any]] | None = None,
    skill_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """Run first-time cold-start scan + FTS5 index warm-up into `.git/cotouch.sqlite` and build activation receipt."""
    t0 = time.perf_counter()
    from .assist import run_doctor
    from .cli import _build_runtime_context
    from .lexical import ensure_lexical_index
    from .scan import build_code_graph_payload, scan
    from .store import sqlite_db_path

    gdir = (root / "docs/cotouch").resolve()
    if prof is None or sib is None:
        _, gdir, prof, sib = _build_runtime_context(root, "docs/cotouch", peer_specs or [], required=False)
    inv = scan(root, prof, sib, use_cache=True)
    cg = build_code_graph_payload(inv)
    lex_meta = ensure_lexical_index(root, prof, sib)
    doc = run_doctor(root, gdir, peer_specs or [])
    from .evolve import auto_evolve_rules
    evo_rules_info = auto_evolve_rules(root, cg, sib_map=sib, graph_dir=gdir, persist_json=True)
    learned_cnt = int(evo_rules_info.get("activeCount") or 0)
    elapsed = round(time.perf_counter() - t0, 2)

    file_count = len(inv.get("files") or [])
    if not file_count:
        file_count = len({str(m.get("file") or "") for m in (cg.get("nodes") or {}).values() if m.get("file")})
    edges = cg.get("edges") or []
    http_edges = sum(1 for e in edges if e.get("relation") == "CALLS_HTTP")
    dto_edges = sum(1 for e in edges if e.get("relation") in ("RETURNS_DTO", "ACCEPTS_DTO", "BINDS_DTO_FIELD"))
    avail_sibs = [
        f"{alias} ({sinfo.get('path') or (Path(sinfo['abs']).name if sinfo.get('abs') else alias)})"
        for alias, sinfo in sorted(sib.items())
        if sinfo.get("available")
    ]
    sp = sqlite_db_path(root)
    try:
        store_rel = sp.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        store_rel = sp.as_posix()

    stack_label = str(doc.get("recommendedPreset") or prof.get("preset") or "auto")
    wired_items: list[str] = []
    for p_str in installed:
        try:
            wired_items.append(Path(p_str).resolve().relative_to(root.resolve()).as_posix())
        except ValueError:
            wired_items.append(Path(p_str).name)
    for r_str in rules_written:
        try:
            rel_r = Path(r_str).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel_r = Path(r_str).name
        if rel_r not in wired_items:
            wired_items.append(rel_r)

    mode_tag = "--strict hard gate" if strict else "default auto-enrich + alert"
    receipt_lines = [
        f"[cotouch] Cold-start complete ({mode_tag}; cache: {store_rel}, FTS: {lex_meta.get('mode', 'fts5')})",
        f"  - Workspace: {root.name} ({stack_label}, {file_count} indexed files, warm-up {elapsed:.2f}s -> subsequent queries ~0.15s)",
    ]
    if avail_sibs:
        receipt_lines.append(
            f"  - Linked peer repo(s): {', '.join(avail_sibs)} ({http_edges} HTTP bridges, {dto_edges} DTO edges)"
        )
    else:
        receipt_lines.append(
            f"  - Graph bridges: {http_edges} HTTP calls, {dto_edges} DTO edges (root-only scope; pass --peer ../<sibling> for separated repos)"
        )
    skill_suffix = ""
    if skill_dirs:
        skill_suffix = f" | Skills: {skill_dirs[0]}" + (f" (+{len(skill_dirs) - 1} IDE dirs)" if len(skill_dirs) > 1 else "")
    if wired_items or skill_suffix:
        wired_part = f"{', '.join(wired_items[:6])}" + (f" (+{len(wired_items) - 6} more)" if len(wired_items) > 6 else "")
        receipt_lines.append(f"  - Auto-wired guardrails: {wired_part}{skill_suffix}")
    if learned_cnt > 0:
        receipt_lines.append(f"  - Auto-learned rules: {learned_cnt} CEGIS-verified co-change rule(s) -> .cotouch/learned-rules.json")
    has_other_ide = any(
        any(tok in w for tok in (".cursor/", ".windsurf/", ".trae/", ".agent/", ".codex/"))
        for w in wired_items
    )
    if not has_other_ide:
        receipt_lines.append("  - Using Cursor / Windsurf / Antigravity / Trae / Codex? Run: `cotouch setup --target cursor` (or `windsurf|antigravity|trae|codex|all`)")
    receipt_lines.append("  - Next step: no commands to memorize — ask your AI to edit code normally, or type `/cotouch` / `cotouch auto` anytime.")

    return {
        "elapsedSec": elapsed,
        "stack": stack_label,
        "fileCount": file_count,
        "siblings": avail_sibs,
        "httpEdges": http_edges,
        "dtoEdges": dto_edges,
        "storePath": store_rel,
        "ftsBackend": lex_meta.get("mode", "fts5"),
        "learnedRulesCount": learned_cnt,
        "receipt": "\n".join(receipt_lines),
    }


_BUNDLED_SKILL_NAMES = ("cotouch", "cotouch-audit", "cotouch-curate")


def _load_bundled_skills() -> dict[str, str]:
    """Load SKILL.md payloads from repo `skills/` (checkout) or package `bundled_skills/` (PyPI wheel)."""
    pkg_dir = Path(__file__).resolve().parent
    candidates = [pkg_dir.parent.parent / "skills", pkg_dir / "bundled_skills"]
    out: dict[str, str] = {}
    for sname in _BUNDLED_SKILL_NAMES:
        for base in candidates:
            fp = base / sname / "SKILL.md"
            if fp.is_file():
                try:
                    out[sname] = fp.read_text(encoding="utf-8")
                except OSError:
                    continue
                break
    return out


def install_hooks(
    root: Path,
    target: str = "auto",
    dry_run: bool = False,
    strict: bool = False,
    with_rules: bool = True,
    with_skills: bool = True,
    warmup: bool = False,
    peer_specs: list[str] | None = None,
    discover_peers: bool = False,
) -> dict[str, Any]:
    """Configure zero-turn AI editor hooks, 6-platform always-on rules, bundled SKILL.md files, multi-IDE MCP configs, Git hooks, and optional cold-start warm-up."""
    eff_peers = [str(p).strip() for p in (peer_specs or ()) if str(p).strip()]
    if discover_peers and not eff_peers:
        from .assist import _discover_candidate_siblings
        eff_peers = [str(cfg["path"]) for cfg in _discover_candidate_siblings(root.resolve()).values() if cfg.get("path")]
    peer_cli_flags = "".join(f' --peer "{p}"' for p in eff_peers)

    cmd_base = _resolve_hook_cli_command()
    installed: list[str] = []
    rules_written: list[str] = []
    skills_written: list[str] = []
    actions: list[dict[str, Any]] = []

    do_claude = target in ("claude", "all", "auto")
    do_git = target in ("git", "all", "auto") and (root / ".git").is_dir()
    do_cursor = target in ("cursor", "all") or (target == "auto" and (root / ".cursor").is_dir())
    do_codex = target in ("codex", "all") or (target == "auto" and (root / ".codex").is_dir())
    do_gemini = target in ("gemini", "all") or (target == "auto" and (root / ".gemini").is_dir())
    do_antigravity = target in ("antigravity", "gemini", "all") or (target == "auto" and ((root / ".agent").is_dir() or (root / ".gemini").is_dir()))
    do_windsurf = target in ("windsurf", "all") or (target == "auto" and (root / ".windsurf").is_dir())
    do_trae = target in ("trae", "all") or (target == "auto" and (root / ".trae").is_dir())
    do_copilot = target in ("copilot", "all") or (target == "auto" and (root / ".github" / "copilot-instructions.md").is_file())
    do_agents_md = target in ("codex", "agents", "all") or (target == "auto" and ((root / "AGENTS.md").is_file() or (root / ".codex").is_dir() or (root / ".agents").is_dir()))
    do_claude_md = target in ("claude", "all") or (target == "auto" and (root / "CLAUDE.md").is_file())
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
        pre_edit_cmd = f"{cmd_base} hook pre-edit{peer_cli_flags}{strict_flag}"
        pre_search_cmd = f"{cmd_base} hook pre-search{strict_flag}"
        post_edit_cmd = f"{cmd_base} hook post-edit{peer_cli_flags}"
        stop_cmd = f"{cmd_base} hook stop{peer_cli_flags}{strict_flag}"
        session_start_cmd = f"{cmd_base} hook session-start"

        def _upsert_claude_hook(ev_key: str, matcher: str | None, tag: str, h_cmd: str, status_msg: str) -> None:
            ev_list = hooks_obj.setdefault(ev_key, [])
            hook_item = {"type": "command", "command": h_cmd, "statusMessage": status_msg}
            for entry in ev_list:
                raw_e = json.dumps(entry)
                if "cotouch" in raw_e and tag in raw_e:
                    entry["hooks"] = [hook_item]
                    if matcher is not None:
                        entry["matcher"] = matcher
                    return
            new_entry: dict[str, Any] = {"hooks": [hook_item]}
            if matcher is not None:
                new_entry["matcher"] = matcher
            ev_list.append(new_entry)

        _upsert_claude_hook(
            "PreToolUse", "Edit|MultiEdit|Write", "hook pre-edit", pre_edit_cmd,
            "Checking cross-layer impact with cotouch...",
        )
        _upsert_claude_hook(
            "PreToolUse", "Grep|Glob", "hook pre-search", pre_search_cmd,
            "Enforcing graph-first search guard..." if strict else "Enriching search with cotouch graph...",
        )
        _upsert_claude_hook(
            "PostToolUse", "Edit|MultiEdit|Write", "hook post-edit", post_edit_cmd,
            "Checking cross-layer contracts with cotouch...",
        )
        _upsert_claude_hook(
            "Stop", None, "hook stop", stop_cmd,
            "Verifying cross-layer contracts before handover...",
        )
        _upsert_claude_hook(
            "SessionStart", "compact", "hook session-start", session_start_cmd,
            "Restoring cotouch guardrail after compaction...",
        )

        actions.append({
            "target": "claude",
            "path": str(settings_path),
            "strict": strict,
            "preCommand": pre_edit_cmd,
            "preSearchCommand": pre_search_cmd,
            "postCommand": post_edit_cmd,
            "stopCommand": stop_cmd,
            "sessionStartCommand": session_start_cmd,
        })
        if not dry_run:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            installed.append(str(settings_path))

    # Always-on 5-line routing rules across major AI coding tools (opt-out via --no-rules)
    if with_rules:
        rule_body = _build_always_on_rule_body(peer_cli_flags)
        dedicated_rules = (
            ("cursor-rule", do_cursor, root / ".cursor" / "rules" / "cotouch.mdc", _CURSOR_MDC_HEADER + rule_body),
            ("windsurf-rule", do_windsurf, root / ".windsurf" / "rules" / "cotouch.md", _TRIGGER_ALWAYS_ON_HEADER + rule_body),
            ("antigravity-rule", do_antigravity, root / ".agent" / "rules" / "cotouch.md", _TRIGGER_ALWAYS_ON_HEADER + rule_body),
        )
        for r_target, enabled, r_path, r_content in dedicated_rules:
            if not enabled:
                continue
            actions.append({"target": r_target, "path": str(r_path), "mode": "always_on"})
            if not dry_run:
                r_path.parent.mkdir(parents=True, exist_ok=True)
                r_path.write_text(r_content, encoding="utf-8", newline="\n")
                rules_written.append(str(r_path))

        marked_rules = (
            ("claude-md", do_claude_md, root / "CLAUDE.md"),
            ("agents-md", do_agents_md, root / "AGENTS.md"),
            ("copilot-md", do_copilot, root / ".github" / "copilot-instructions.md"),
        )
        for r_target, enabled, r_path in marked_rules:
            if not enabled:
                continue
            st_mode = _upsert_marked_rule_file(r_path, rule_body, dry_run=dry_run)
            actions.append({"target": r_target, "path": str(r_path), "mode": st_mode})
            if not dry_run:
                rules_written.append(str(r_path))

    # Bundled SKILL.md installation into IDE skill directories (closes the PyPI vs skills.sh gap; opt-out via --no-skills)
    if with_skills:
        bundled = _load_bundled_skills()
        if bundled:
            skill_roots = (
                ("claude-skills", do_claude, root / ".claude" / "skills"),
                ("cursor-skills", do_cursor, root / ".cursor" / "skills"),
                ("antigravity-skills", do_antigravity, root / ".agent" / "skills"),
                ("windsurf-skills", do_windsurf, root / ".windsurf" / "skills"),
                ("agents-skills", do_codex or do_agents_md, root / ".agents" / "skills"),
            )
            for s_target, enabled, s_base in skill_roots:
                if not enabled:
                    continue
                for sname, scontent in bundled.items():
                    sp_file = s_base / sname / "SKILL.md"
                    actions.append({"target": s_target, "skill": sname, "path": str(sp_file)})
                    if not dry_run:
                        sp_file.parent.mkdir(parents=True, exist_ok=True)
                        sp_file.write_text(scontent, encoding="utf-8", newline="\n")
                        skills_written.append(str(sp_file))

    m_cmd, m_args = _resolve_mcp_server_entry(root, peer_specs=eff_peers)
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
        pre_line = f'{cmd_base} check-diff --root "$ROOT"{peer_cli_flags} --staged --format compact --strict'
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
        refresh_line = f'({cmd_base} scan --root "$ROOT"{peer_cli_flags} --quiet </dev/null >/dev/null 2>&1 || true) &'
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

    warmup_info: dict[str, Any] | None = None
    if warmup and not dry_run:
        try:
            # Summarize installed skill folders concisely in the warm-up receipt (e.g. `.claude/skills/cotouch*`)
            skill_dirs = sorted({
                Path(p).resolve().parent.parent.relative_to(root.resolve()).as_posix() + "/cotouch*"
                for p in skills_written
                if Path(p).resolve().is_relative_to(root.resolve())
            })
            warmup_info = _run_setup_warmup(
                root,
                installed=installed,
                rules_written=rules_written,
                strict=strict,
                peer_specs=eff_peers,
                skill_dirs=skill_dirs,
            )
        except Exception as ex:
            warmup_info = {"error": str(ex), "receipt": ""}

    res: dict[str, Any] = {
        "ok": True,
        "dryRun": dry_run,
        "strict": strict,
        "target": target,
        "withRules": with_rules,
        "withSkills": with_skills,
        "installed": installed,
        "rulesWritten": rules_written,
        "skillsWritten": skills_written,
        "actions": actions,
    }
    if warmup_info is not None:
        res["warmup"] = warmup_info
        if warmup_info.get("receipt"):
            res["receipt"] = warmup_info["receipt"]
    return res


def uninstall_hooks(
    root: Path,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Cleanly remove cotouch-managed hooks, always-on rules, bundled skills, and MCP entries without touching unrelated user configs."""
    import re as _re
    removed: list[str] = []

    # 1. Claude settings.local.json
    settings_path = root / ".claude" / "settings.local.json"
    if settings_path.is_file():
        try:
            cfg = json.loads(settings_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            cfg = {}
        hooks_obj = cfg.get("hooks")
        if isinstance(hooks_obj, dict):
            changed = False
            for ev_key in list(hooks_obj.keys()):
                ev_list = hooks_obj.get(ev_key)
                if not isinstance(ev_list, list):
                    continue
                kept = [e for e in ev_list if "cotouch" not in json.dumps(e)]
                if len(kept) != len(ev_list):
                    changed = True
                if kept:
                    hooks_obj[ev_key] = kept
                else:
                    hooks_obj.pop(ev_key, None)
            if changed:
                if not dry_run:
                    if not hooks_obj:
                        cfg.pop("hooks", None)
                    if cfg:
                        settings_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
                    else:
                        settings_path.unlink()
                removed.append(str(settings_path))

    # 2. Dedicated IDE rule files
    for dedicated in (
        root / ".cursor" / "rules" / "cotouch.mdc",
        root / ".windsurf" / "rules" / "cotouch.md",
        root / ".agent" / "rules" / "cotouch.md",
    ):
        if dedicated.is_file():
            if not dry_run:
                dedicated.unlink()
            removed.append(str(dedicated))

    # 3. Marked blocks in shared markdown rule files
    for shared_md in (root / "CLAUDE.md", root / "AGENTS.md", root / ".github" / "copilot-instructions.md"):
        if _remove_marked_rule_file(shared_md, dry_run=dry_run):
            removed.append(str(shared_md))

    # 4. Bundled SKILL.md files installed by cotouch setup
    for s_base in (
        root / ".claude" / "skills",
        root / ".cursor" / "skills",
        root / ".agent" / "skills",
        root / ".windsurf" / "skills",
        root / ".agents" / "skills",
    ):
        for sname in _BUNDLED_SKILL_NAMES:
            sp_file = s_base / sname / "SKILL.md"
            if not sp_file.is_file():
                continue
            head = sp_file.read_text(encoding="utf-8", errors="replace")[:300]
            if f"name: {sname}" not in head:
                continue
            if not dry_run:
                sp_file.unlink()
                try:
                    sp_file.parent.rmdir()
                    s_base.rmdir()
                except OSError:
                    pass
            removed.append(str(sp_file))

    # 5. JSON MCP configs
    for mcp_path in (
        root / ".cursor" / "mcp.json",
        root / ".gemini" / "settings.json",
        root / ".windsurf" / "mcp.json",
        root / ".trae" / "mcp.json",
        root / ".mcp.json",
    ):
        if not mcp_path.is_file():
            continue
        try:
            m_cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        servers = m_cfg.get("mcpServers")
        if isinstance(servers, dict) and "cotouch" in servers:
            if not dry_run:
                servers.pop("cotouch", None)
                if not servers:
                    m_cfg.pop("mcpServers", None)
                if m_cfg:
                    mcp_path.write_text(json.dumps(m_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
                else:
                    mcp_path.unlink()
            removed.append(str(mcp_path))

    # 6. Codex config.toml
    codex_toml = root / ".codex" / "config.toml"
    if codex_toml.is_file():
        existing_toml = codex_toml.read_text(encoding="utf-8", errors="replace")
        sec_re = _re.compile(r"(?ms)\n*^\[mcp_servers\.cotouch\]\s*\n.*?(?=^\[|\Z)")
        if sec_re.search(existing_toml):
            cleaned_toml = sec_re.sub("", existing_toml).strip()
            if not dry_run:
                if cleaned_toml:
                    codex_toml.write_text(cleaned_toml + "\n", encoding="utf-8", newline="\n")
                else:
                    codex_toml.unlink()
            removed.append(str(codex_toml))

    # 7. Git hooks managed by cotouch setup
    hooks_dir = root / ".git" / "hooks"
    for gh_name in ("pre-commit", "post-commit", "post-checkout"):
        gh_path = hooks_dir / gh_name
        if not gh_path.is_file():
            continue
        txt = gh_path.read_text(encoding="utf-8", errors="replace")
        if "Managed by `cotouch setup`" in txt:
            if not dry_run:
                gh_path.unlink()
            removed.append(str(gh_path))

    # 8. Prune empty IDE config directories touched by this uninstall (never deletes non-empty or unrelated dirs)
    if not dry_run and removed:
        root_res = root.resolve()
        managed_top = {".claude", ".cursor", ".agent", ".agents", ".windsurf", ".trae", ".gemini", ".codex", ".github"}
        for rem_str in removed:
            cur = Path(rem_str).resolve().parent
            while cur != root_res and cur.is_relative_to(root_res):
                rel_parts = cur.relative_to(root_res).parts
                if not rel_parts or rel_parts[0] not in managed_top:
                    break
                try:
                    cur.rmdir()
                except OSError:
                    break
                cur = cur.parent

    return {"ok": True, "dryRun": dry_run, "removed": removed}

