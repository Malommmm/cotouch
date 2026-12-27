"""Knowledge Factory hygiene: lightweight working-agent flagging (`flag`/`flags`) and read-only subtraction/pruning advisor (`prune`).

Pure Python 3.10+ standard library — 0 external dependencies, Git-native JSONL storage.
"""
from __future__ import annotations

import collections
import datetime
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

from .common import WIKILINK_RE, _git, anchor_regex, is_git_repo, read_text
from .eval import collect_governance
from .evolve import (
    _match_glob,
    compute_posterior_precision,
    learned_rules_path,
    load_learned_rules,
    normalize_repo_rel_path,
    save_learned_rules,
)
from .store import (
    load_auto_learned_rules_from_store,
    load_rule_telemetry,
    save_auto_learned_rules_to_store,
)
from .verify import extract_review_date, parse_frontmatter, parse_rule_rows, valid_iso_date

VALID_FLAG_KINDS = (
    "gap",
    "stale-rule",
    "false-positive",
    "custom-factory",
    "bypass",
    "bloat",
    "other",
)
TRANSIENT_STATUSES = ("PENDING_DEPLOY", "PROVISIONAL_RULE", "DEFERRED", "BLOCKED_EXTERNAL")
DRIFT_OR_TRANSIENT_STATUSES = TRANSIENT_STATUSES + ("CONTRACT_DRIFT",)


def flags_file_path(root: Path, graph_dir: Path) -> Path:
    if (graph_dir / "_meta/project-profile.json").is_file() or (graph_dir / "ledgers").is_dir():
        return graph_dir / "ledgers/flags.jsonl"
    return root / ".cotouch/flags.jsonl"


def _load_flags_with_meta(path: Path) -> tuple[list[dict[str, Any]], int]:
    if not path.is_file():
        return [], 0
    out: list[dict[str, Any]] = []
    malformed = 0
    for raw in read_text(path).splitlines():
        s = raw.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and obj.get("id"):
                out.append(obj)
            else:
                malformed += 1
        except json.JSONDecodeError:
            malformed += 1
    return out, malformed


def load_flags(path: Path) -> list[dict[str, Any]]:
    items, _ = _load_flags_with_meta(path)
    return items


def _write_flags(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(json.dumps(it, ensure_ascii=False) for it in items) + ("\n" if items else "")
    path.write_text(body, encoding="utf-8", newline="\n")


def add_flag(
    root: Path,
    graph_dir: Path,
    kind: str,
    target: str,
    note: str,
    author: str = "",
) -> dict[str, Any]:
    """Append a lightweight working-agent observation flag for later Curator review (0 workflow blocking, true append)."""
    k = (kind or "other").strip().lower()
    if k not in VALID_FLAG_KINDS:
        return {"ok": False, "error": f"INVALID_FLAG_KIND: '{k}' not in {list(VALID_FLAG_KINDS)}"}
    tgt = (target or "").strip()
    nt = (note or "").strip()
    if not tgt or not nt:
        return {"ok": False, "error": "FLAG_REQUIRED_FIELDS: both --target and --note are required"}

    fp = flags_file_path(root, graph_dir)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_compact = now_utc.strftime("%Y%m%d")
    existing_items, malformed = _load_flags_with_meta(fp)
    existing_ids = {str(it.get("id", "")) for it in existing_items}
    fid = f"FLG-{today_compact}-{secrets.token_hex(2)}"
    while fid in existing_ids:
        fid = f"FLG-{today_compact}-{secrets.token_hex(2)}"

    entry: dict[str, Any] = {
        "id": fid,
        "at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": k,
        "target": tgt,
        "note": nt,
        "status": "open",
    }
    if author.strip():
        entry["author"] = author.strip()
    fp.parent.mkdir(parents=True, exist_ok=True)
    needs_nl = False
    if fp.is_file() and fp.stat().st_size > 0:
        try:
            with fp.open("rb") as rfh:
                rfh.seek(-1, 2)
                needs_nl = rfh.read(1) != b"\n"
        except OSError:
            needs_nl = False
    with fp.open("a", encoding="utf-8", newline="\n") as fh:
        if needs_nl:
            fh.write("\n")
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    res_out: dict[str, Any] = {
        "ok": True,
        "flag": entry,
        "flagsFile": fp.relative_to(root).as_posix() if fp.is_relative_to(root) else str(fp),
        "openCount": sum(1 for it in existing_items if it.get("status", "open") == "open") + 1,
    }
    if malformed:
        res_out["malformedLineCount"] = malformed
    return res_out


def list_flags(root: Path, graph_dir: Path, include_resolved: bool = False) -> dict[str, Any]:
    fp = flags_file_path(root, graph_dir)
    items, malformed = _load_flags_with_meta(fp)
    shown = items if include_resolved else [it for it in items if it.get("status", "open") == "open"]
    out: dict[str, Any] = {
        "ok": True,
        "flagsFile": fp.relative_to(root).as_posix() if fp.is_relative_to(root) else str(fp),
        "totalCount": len(items),
        "openCount": sum(1 for it in items if it.get("status", "open") == "open"),
        "flags": shown,
    }
    if malformed:
        out["malformedLineCount"] = malformed
    return out


def resolve_flag(root: Path, graph_dir: Path, flag_id: str, resolution: str) -> dict[str, Any]:
    fp = flags_file_path(root, graph_dir)
    fid = (flag_id or "").strip()
    res_txt = (resolution or "").strip()
    if not fid:
        return {"ok": False, "error": "FLAG_ID_REQUIRED"}
    if len(res_txt) < 4:
        return {"ok": False, "error": "RESOLUTION_REQUIRED: provide a concise --resolution describing how the Curator addressed this flag"}
    if not fp.is_file():
        return {"ok": False, "error": f"FLAG_NOT_FOUND: {fid}"}

    raw_lines = read_text(fp).splitlines()
    parsed_lines: list[tuple[str, dict[str, Any] | None]] = []
    open_idx: int | None = None
    any_match = False
    for idx_l, raw in enumerate(raw_lines):
        s = raw.strip()
        obj: dict[str, Any] | None = None
        if s:
            try:
                cand = json.loads(s)
                if isinstance(cand, dict) and cand.get("id"):
                    obj = cand
            except json.JSONDecodeError:
                obj = None
        if obj is not None and obj.get("id") == fid:
            any_match = True
            if open_idx is None and obj.get("status", "open") == "open":
                open_idx = idx_l
        parsed_lines.append((raw, obj))

    if not any_match:
        return {"ok": False, "error": f"FLAG_NOT_FOUND: {fid}"}
    if open_idx is None:
        return {"ok": False, "error": f"FLAG_ALREADY_RESOLVED: {fid}"}

    hit = dict(parsed_lines[open_idx][1] or {})
    hit["status"] = "resolved"
    hit["resolvedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    hit["resolution"] = res_txt
    out_lines: list[str] = []
    open_remaining = 0
    for idx_l, (raw, obj) in enumerate(parsed_lines):
        if idx_l == open_idx:
            out_lines.append(json.dumps(hit, ensure_ascii=False))
        else:
            out_lines.append(raw)
            if obj is not None and obj.get("status", "open") == "open":
                open_remaining += 1
    fp.write_text("\n".join(out_lines) + ("\n" if out_lines else ""), encoding="utf-8", newline="\n")
    return {
        "ok": True,
        "flag": hit,
        "openCount": open_remaining,
    }


def _normalize_node_rel(target: str, node_rels: set[str], graph_dir_rel: str = "") -> tuple[str | None, list[str]]:
    q = (target or "").strip().replace("\\", "/")
    if q.startswith("[[") and q.endswith("]]"):
        q = q[2:-2].split("#", 1)[0].strip()
    if q.startswith("./"):
        q = q[2:]
    grel = graph_dir_rel.strip("/")
    if grel and q.startswith(grel + "/"):
        q = q[len(grel) + 1 :]
    if not q:
        return None, []
    if q in node_rels:
        return q, []
    if f"{q}.md" in node_rels:
        return f"{q}.md", []
    cands = [r for r in sorted(node_rels) if r.endswith("/" + q) or r.endswith("/" + q + ".md")]
    if len(cands) == 1:
        return cands[0], []
    if len(cands) > 1:
        return None, cands
    return None, []


def _collect_workspace_known_files(
    root: Path,
    sib_map: dict[str, dict[str, Any]] | None = None,
) -> set[str]:
    """Collect normalized existing repo files within `root` and explicit `sib_map` peers only."""
    known: set[str] = set()
    skip_dirs = {".git", ".cotouch", "node_modules", "target", "dist", "build", "__pycache__"}

    def _collect_one(base: Path, alias: str, src_base: str) -> None:
        if not base.is_dir():
            return
        if is_git_repo(base):
            proc = _git(base, "ls-files", "--cached", "--others", "--exclude-standard")
            if proc.returncode == 0:
                for raw in proc.stdout.splitlines():
                    rel = raw.strip().replace("\\", "/")
                    if rel and (base / rel).is_file():
                        known.add(normalize_repo_rel_path(rel, alias, src_base))
                return
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
            dp = Path(dirpath)
            for fn in filenames:
                fp = dp / fn
                try:
                    rel = fp.relative_to(base).as_posix()
                except ValueError:
                    continue
                known.add(normalize_repo_rel_path(rel, alias, src_base))

    _collect_one(root, "", "")
    if sib_map:
        for alias, scfg in sorted(sib_map.items()):
            if not isinstance(scfg, dict) or not scfg.get("available"):
                continue
            abs_dir = scfg.get("abs")
            if abs_dir is None:
                continue
            _collect_one(Path(abs_dir), alias, str(scfg.get("srcBase") or ""))
    return known


def run_prune_audit(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    retire_target: str = "",
    sib_map: dict[str, dict[str, Any]] | None = None,
    prune_learned_rules: bool = False,
) -> dict[str, Any]:
    """Read-only Knowledge Factory hygiene, anti-hoarding, TTL, and safe-retirement advisor."""
    today = datetime.date.today().isoformat()
    raw_max_lines = prof.get("maxNodeLinesWarn")
    max_lines = 250 if raw_max_lines is None else int(raw_max_lines)
    raw_density = prof.get("anchorDensityWarn")
    dense_base = 1.0 if raw_density is None else float(raw_density)
    dense_thresh = min(0.85, dense_base) if dense_base > 0 else 0.0
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    rule_id_re = re.compile(prof.get("ruleIdPattern", r"RULE-[A-Z0-9][A-Z0-9_-]{2,}"))
    amb_id_re = re.compile(prof.get("ambiguousIdPattern", r"AMB-[0-9]{3,}"))

    ledger_rel = prof.get("ledger", "ledgers/pending-and-drift-ledger.md")
    ledger_p = graph_dir / ledger_rel
    ledger_txt = read_text(ledger_p) if ledger_p.is_file() else ""

    md_files = (
        sorted(p for p in graph_dir.rglob("*.md") if not any(seg.startswith(".") for seg in p.relative_to(graph_dir).parts))
        if graph_dir.is_dir()
        else []
    )
    node_rels = {p.relative_to(graph_dir).as_posix() for p in md_files}

    bloated_nodes: list[dict[str, Any]] = []
    stale_transient: list[dict[str, Any]] = []
    anchors_by_node: dict[str, set[str]] = {}
    inbound_links: dict[str, set[str]] = {r: set() for r in node_rels}
    undirected_adj: dict[str, set[str]] = {r: set() for r in node_rels}
    rules_by_node: dict[str, list[str]] = {}
    ambs_by_node: dict[str, list[str]] = {}
    total_chars = 0

    for md in md_files:
        rel = md.relative_to(graph_dir).as_posix()
        raw = read_text(md)
        total_chars += len(raw)
        lines = max(1, len(raw.splitlines()))
        fm, body = parse_frontmatter(raw)
        anchors_found = {f"@{m.group(1)}:{m.group(2).strip()}" for m in a_re.finditer(raw)}
        anchors_by_node[rel] = anchors_found
        ratio = round(len(anchors_found) / lines, 2)

        for wm in WIKILINK_RE.finditer(raw):
            tgt = wm.group(1).strip()
            tmd = tgt if tgt.endswith(".md") else f"{tgt}.md"
            if tmd in inbound_links and tmd != rel:
                inbound_links[tmd].add(rel)
                undirected_adj[rel].add(tmd)
                undirected_adj[tmd].add(rel)

        if rel != "README.md" and not rel.startswith("ledgers/"):
            reasons: list[str] = []
            if max_lines > 0 and lines > max_lines:
                reasons.append(f"lines={lines} > {max_lines}")
            if len(raw) > 18000:
                reasons.append(f"chars={len(raw)} (>18KB context weight)")
            if dense_thresh > 0 and ratio >= dense_thresh and len(anchors_found) >= 20:
                reasons.append(f"anchorDensity={ratio:.2f}/line (>= {dense_thresh:.2f})")
            if reasons:
                bloated_nodes.append({
                    "node": rel,
                    "lines": lines,
                    "chars": len(raw),
                    "anchors": len(anchors_found),
                    "anchorDensity": ratio,
                    "reasons": reasons,
                })

            st = str(fm.get("status") or "").strip()
            rel_no_ext = rel[:-3] if rel.endswith(".md") else rel
            if st in DRIFT_OR_TRANSIENT_STATUSES:
                rdate = extract_review_date(fm, raw, ledger_txt, match_tokens=(rel, rel_no_ext, fm.get("id", "")))
                state_lbl = (
                    "overdue" if (rdate and rdate < today)
                    else ("missing_review_date" if not rdate else "active_transient")
                )
                stale_transient.append({
                    "scope": "node",
                    "node": rel,
                    "status": st,
                    "reviewBy": rdate,
                    "state": state_lbl,
                    "recommendation": (
                        "Promote to durable ACTIVE rule or remove stale delivery status from long-term node"
                        if st in TRANSIENT_STATUSES
                        else "Resolve drift or record review_by date in ledger"
                    ),
                })

            parsed_rules = parse_rule_rows(body, rule_id_re, a_re)
            rules_by_node[rel] = [r["ruleId"] for r in parsed_rules]
            ambs_by_node[rel] = sorted(set(amb_id_re.findall(body)))
            for rrow in parsed_rules:
                rst = rrow["status"]
                if rst in DRIFT_OR_TRANSIENT_STATUSES:
                    tail_blob = " ".join([rrow.get("statusRaw", "")] + list(rrow.get("extraCells") or ()))
                    rdate = (
                        extract_review_date({}, rrow.get("rawRow", ""))
                        or extract_review_date({}, tail_blob, ledger_txt, match_tokens=(rrow["ruleId"],), allow_bare_tail_date=True)
                    )
                    state_lbl = (
                        "overdue" if (rdate and rdate < today)
                        else ("missing_review_date" if not rdate else "active_transient")
                    )
                    stale_transient.append({
                        "scope": "rule",
                        "node": rel,
                        "ruleId": rrow["ruleId"],
                        "status": rst,
                        "reviewBy": rdate,
                        "state": state_lbl,
                        "recommendation": "Re-verify rule: promote to ACTIVE, fix code drift, or delete obsolete rule",
                    })

    bloated_nodes.sort(key=lambda x: (-x["lines"], -x["anchorDensity"], x["node"]))
    stale_order = {"overdue": 0, "missing_review_date": 1, "active_transient": 2}
    stale_transient.sort(key=lambda x: (stale_order.get(x["state"], 9), x["node"], x.get("ruleId", "")))

    gov = collect_governance(root, graph_dir, prof) if graph_dir.is_dir() else {
        "repeatedAckNodes": [],
        "repeatedAckNodeShare": 0.0,
        "weakAckCount": 0,
    }
    raw_high_churn = list(gov.get("repeatedAckNodes") or ())
    high_churn_acks = [h for h in raw_high_churn if h.get("node") in node_rels] if node_rels else raw_high_churn

    expired_sups: list[dict[str, Any]] = []
    for s in (prof.get("suppressions") or ()):
        exp_raw = str(s.get("expires", "")).strip()
        exp_v = valid_iso_date(exp_raw)
        if not exp_v or exp_v < today:
            expired_sups.append({
                "code": s.get("code", ""),
                "target": s.get("target", ""),
                "expires": exp_raw,
                "invalidDate": exp_v is None,
                "owner": s.get("owner", ""),
                "reason": s.get("reason", ""),
            })

    flags_res = list_flags(root, graph_dir, include_resolved=False)
    open_flags = flags_res["flags"]

    all_learned = load_learned_rules(root, include_inactive=True)
    rule_telemetry = load_rule_telemetry(root) if all_learned else {}
    known_files = _collect_workspace_known_files(root, sib_map=sib_map) if all_learned else set()
    active_learned: list[dict[str, Any]] = []
    dampened_learned: list[dict[str, Any]] = []
    dead_learned: list[dict[str, Any]] = []
    surviving_active: list[dict[str, Any]] = []
    surviving_tombstones: list[dict[str, Any]] = []
    for lr in all_learned:
        rid = str(lr["id"])
        st_lr = str(lr.get("status") or "ACTIVE").upper()
        t_row = rule_telemetry.get(rid)
        prec = compute_posterior_precision(t_row)
        is_manual_tombstone = st_lr in ("DISABLED", "RETIRED")
        is_dampened = is_manual_tombstone or (t_row is not None and prec < 0.35)
        trig_glob = str((lr.get("trigger") or {}).get("pathGlob") or "")
        tgt_glob = str((lr.get("target") or {}).get("pathGlob") or "")
        trig_hit = any(_match_glob(f, trig_glob) for f in known_files)
        tgt_hit = any(_match_glob(f, tgt_glob) for f in known_files)
        is_dead = (not trig_hit) or (not tgt_hit)
        info_lr = {
            "id": rid,
            "status": st_lr,
            "bridge": lr.get("bridge", ""),
            "triggerGlob": trig_glob,
            "targetGlob": tgt_glob,
            "posteriorPrecision": round(prec, 4),
        }
        if is_dead:
            info_lr["health"] = "DEAD_GLOB"
            dead_learned.append(info_lr)
        elif is_dampened:
            info_lr["health"] = "DAMPENED"
            dampened_learned.append(info_lr)
            if is_manual_tombstone:
                surviving_tombstones.append(lr)
        else:
            info_lr["health"] = "ACTIVE"
            active_learned.append(info_lr)
            surviving_active.append(lr)

    pruned_learned_count = 0
    if prune_learned_rules:
        json_exists = learned_rules_path(root).is_file()
        retained_json = surviving_active + (surviving_tombstones if json_exists else [])
        pruned_learned_count = len(all_learned) - len(retained_json)
        if json_exists:
            save_learned_rules(root, retained_json, replace=True)
        last_auto_head, prev_auto_rules = load_auto_learned_rules_from_store(root)
        if last_auto_head or prev_auto_rules:
            surviving_ids = {str(r["id"]) for r in surviving_active}
            kept_auto = [r for r in prev_auto_rules if str(r.get("id") or "") in surviving_ids]
            save_auto_learned_rules_to_store(root, last_auto_head, kept_auto)

    learned_rule_health = {
        "total": len(all_learned),
        "activeCount": len(active_learned),
        "dampenedCount": len(dampened_learned),
        "deadGlobCount": len(dead_learned),
        "prunedCount": pruned_learned_count,
        "pruned": bool(prune_learned_rules),
        "active": active_learned,
        "dampened": dampened_learned,
        "deadGlob": dead_learned,
    }

    retirement_plan: dict[str, Any] | None = None
    if retire_target:
        grel = graph_dir.relative_to(root).as_posix() if graph_dir.is_relative_to(root) else ""
        resolved_node, amb_cands = _normalize_node_rel(retire_target, node_rels, graph_dir_rel=grel)
        if amb_cands:
            return {
                "ok": False,
                "error": f"AMBIGUOUS_NODE_TARGET: '{retire_target}' matches multiple nodes: {', '.join(amb_cands)}",
                "candidates": amb_cands,
            }
        if resolved_node is None:
            return {"ok": False, "error": f"NODE_NOT_FOUND: '{retire_target}' not found under {graph_dir}"}
        is_protected = resolved_node in ("README.md", ledger_rel)
        other_anchors: set[str] = set()
        for nr, aset in anchors_by_node.items():
            if nr != resolved_node:
                other_anchors.update(aset)
        mine = anchors_by_node.get(resolved_node, set())
        unique_anchors = sorted(mine - other_anchors)
        shared_anchors = sorted(mine & other_anchors)

        # Compute ORPHAN_NODE cascade if `resolved_node` were removed from the wikilink graph
        would_orphan: list[str] = []
        if not is_protected and "README.md" in node_rels:
            visited: set[str] = {"README.md"}
            q: collections.deque[str] = collections.deque(["README.md"])
            while q:
                cur = q.popleft()
                for nxt in undirected_adj.get(cur, ()):
                    if nxt == resolved_node or nxt in visited:
                        continue
                    visited.add(nxt)
                    q.append(nxt)
            would_orphan = sorted(node_rels - visited - {resolved_node})

        inbound_list = sorted(inbound_links.get(resolved_node, set()))
        rules_list = rules_by_node.get(resolved_node, [])
        ambs_list = ambs_by_node.get(resolved_node, [])
        retirement_plan = {
            "targetNode": resolved_node,
            "isProtected": is_protected,
            "inboundWikilinks": inbound_list,
            "wouldOrphanNodes": would_orphan,
            "totalAnchors": len(mine),
            "sharedAnchorsCount": len(shared_anchors),
            "uniqueAnchorsCount": len(unique_anchors),
            "uniqueAnchorsToMigrateOrConfirmDeleted": unique_anchors[:80],
            "rulesToMigrateOrRetire": rules_list,
            "ambiguousIdsToClose": ambs_list,
            "safeToDeleteDirectly": (
                not is_protected
                and not inbound_list
                and not would_orphan
                and len(unique_anchors) == 0
                and len(rules_list) == 0
                and len(ambs_list) == 0
            ),
        }

    md_lines: list[str] = [
        f"## Knowledge Hygiene & Prune Report (`{len(md_files)}` nodes · `{total_chars:,}` chars)",
        "",
        f"- **Bloated / Dense Nodes**: `{len(bloated_nodes)}`",
        f"- **High-Churn Repeated-Ack Nodes**: `{len(high_churn_acks)}` (share: `{gov.get('repeatedAckNodeShare', 0.0):.0%}`)",
        f"- **Transient / Drift Items in Long-Term Nodes**: `{len(stale_transient)}` "
        f"(`{sum(1 for x in stale_transient if x['state'] == 'overdue')}` overdue · "
        f"`{sum(1 for x in stale_transient if x['state'] == 'missing_review_date')}` missing `review_by`)",
        f"- **Expired / Invalid Suppressions**: `{len(expired_sups)}`",
        f"- **Open Curator Flags**: `{len(open_flags)}`",
        f"- **Learned Co-Change Rules**: `{learned_rule_health['total']}` total (`{learned_rule_health['activeCount']}` active · `{learned_rule_health['dampenedCount']}` dampened · `{learned_rule_health['deadGlobCount']}` dead-glob"
        + (f" · `{pruned_learned_count}` pruned" if prune_learned_rules else "")
        + ")",
    ]
    if bloated_nodes:
        md_lines.extend(["", "### Bloated / High-Density Nodes (Split or Prune Candidates)"])
        for b in bloated_nodes[:12]:
            md_lines.append(f"- `{b['node']}` — {', '.join(b['reasons'])}")
    if high_churn_acks:
        md_lines.extend(["", "### High-Churn Repeated-Ack Nodes (Over-Broad Scope Candidates)"])
        for h in high_churn_acks[:12]:
            md_lines.append(f"- `{h['node']}` — acked `{h['ackCount']}` times without content update")
    if stale_transient:
        md_lines.extend(["", "### Transient / Drift Items Requiring Promotion or Deletion"])
        for st_it in stale_transient[:20]:
            ref = f"`{st_it['node']}`" + (f" (`{st_it['ruleId']}`)" if st_it.get("ruleId") else "")
            dt = f"review_by={st_it['reviewBy']}" if st_it.get("reviewBy") else "no review_by date"
            md_lines.append(f"- **[{st_it['state'].upper()}]** {ref} · `{st_it['status']}` ({dt})")
    if expired_sups:
        md_lines.extend(["", "### Expired / Invalid Suppressions (Remove from project-profile.json)"])
        for es in expired_sups[:15]:
            lbl = f"invalid date `{es['expires']}`" if es.get("invalidDate") else f"expired `{es['expires']}`"
            md_lines.append(f"- `{es['code']}:{es['target']}` ({lbl}, owner `{es['owner']}`)")
    if open_flags:
        md_lines.extend(["", "### Open Working-Agent Flags (For Next Curator Pass)"])
        for fl in open_flags[:20]:
            md_lines.append(f"- **`{fl['id']}`** `[{fl['kind']}]` `{fl['target']}` — {fl['note']}")
    if dampened_learned or dead_learned:
        md_lines.extend(["", "### Learned Rule Health (Dampened / Dead-Glob Candidates)"])
        for dl in (dampened_learned + dead_learned)[:20]:
            md_lines.append(
                f"- **[{dl['health']}]** `{dl['id']}` (`{dl['triggerGlob']}` -> `{dl['targetGlob']}`, "
                f"precision={dl['posteriorPrecision']:.2f})"
            )
    if retirement_plan:
        md_lines.extend([
            "",
            f"### Safe Retirement Plan: `{retirement_plan['targetNode']}`",
            f"- **Protected Structural File**: `{retirement_plan['isProtected']}`",
            f"- **Inbound `[[wikilink]]` callers to update ({len(retirement_plan['inboundWikilinks'])})**: "
            + (", ".join(f"`{x}`" for x in retirement_plan["inboundWikilinks"]) or "none"),
            f"- **Nodes orphaned if deleted without re-linking ({len(retirement_plan['wouldOrphanNodes'])})**: "
            + (", ".join(f"`{x}`" for x in retirement_plan["wouldOrphanNodes"][:10]) or "none"),
            f"- **Anchors**: `{retirement_plan['sharedAnchorsCount']}` already covered elsewhere (safe to drop) · "
            f"`{retirement_plan['uniqueAnchorsCount']}` unique anchors to migrate or confirm removed from code",
        ])
        if retirement_plan["uniqueAnchorsToMigrateOrConfirmDeleted"]:
            md_lines.append(
                "  - Sample unique anchors: "
                + ", ".join(f"`{a}`" for a in retirement_plan["uniqueAnchorsToMigrateOrConfirmDeleted"][:10])
            )
        md_lines.extend([
            f"- **Structured Rules**: {', '.join(f'`{r}`' for r in retirement_plan['rulesToMigrateOrRetire']) or 'none'}",
            f"- **Open `AMB-*` IDs to close**: {', '.join(f'`{a}`' for a in retirement_plan['ambiguousIdsToClose']) or 'none'}",
            f"- **Safe to delete directly (zero gate break)**: `{retirement_plan['safeToDeleteDirectly']}`",
        ])

    return {
        "ok": True,
        "summary": {
            "totalNodes": len(md_files),
            "totalChars": total_chars,
            "bloatedNodes": len(bloated_nodes),
            "highChurnAckNodes": len(high_churn_acks),
            "repeatedAckNodeShare": gov.get("repeatedAckNodeShare", 0.0),
            "transientOrDriftItems": len(stale_transient),
            "overdueItems": sum(1 for x in stale_transient if x["state"] == "overdue"),
            "missingReviewDateItems": sum(1 for x in stale_transient if x["state"] == "missing_review_date"),
            "expiredSuppressions": len(expired_sups),
            "openFlags": len(open_flags),
            "learnedRulesTotal": learned_rule_health["total"],
            "learnedRulesActive": learned_rule_health["activeCount"],
            "learnedRulesDampened": learned_rule_health["dampenedCount"],
            "learnedRulesDeadGlob": learned_rule_health["deadGlobCount"],
        },
        "bloatedNodes": bloated_nodes,
        "highChurnAckNodes": high_churn_acks,
        "staleTransientItems": stale_transient,
        "expiredSuppressions": expired_sups,
        "openFlags": open_flags,
        "learnedRuleHealth": learned_rule_health,
        "retirementPlan": retirement_plan,
        "markdown": "\n".join(md_lines),
    }
