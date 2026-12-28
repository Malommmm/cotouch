"""`check-diff`: post-edit cross-layer omission detector on `git diff` (0 LLM tokens, works in Zero-Doc & Full modes)."""
from __future__ import annotations

import collections
import subprocess
from pathlib import Path
from typing import Any

from .adaptive import detect_wl_topological_deviations
from .audit_core import find_affected_tests
from .channels import extract_permission_codes_from_text
from .check_diff_rules import (
    _BASE_MAPPER_METHODS,
    _HUNK_DIRECT_WRITE_RE,
    _JAVA_ENUM_CONST_RE,
    _JAVA_FIELD_ADD_RE,
    _JAVA_INTERFACE_METHOD_RE,
    _PY_COL_ADD_RE,
    _PY_ENUM_CONST_RE,
    _STATE_OR_LOCK_HUNK_RE,
    _STORE_SKIP_KEYS,
    DiffContext,
    _balanced_slice,
    _consumer_used_store_members,
    _extract_js_obj_top_keys,
    _extract_store_exported_members,
    run_channel_and_aop_rules,
    run_enum_and_bypass_rules,
    run_evolved_and_wl_rules,
    run_mapper_ddl_entity_rules,
    run_route_xml_proto_rules,
    run_store_and_dto_rules,
    run_symmetry_and_guard_rules,
)
from .common import git_changed, git_head, is_git_repo, read_text
from .contracts import (
    _JAVA_PRIMITIVE_TYPES,
    _JVM_PKG_FIELD_LINE_RE,
    _LOMBOK_FIELD_ANNOT_RE,
    _extract_jvm_enum_constants,
    _extract_jvm_fields,
    camel_to_snake,
    snake_to_camel,
    strip_comments_preserve_strings,
)
from .diff_git import (
    _BRACE_SCAFFOLD_RE,
    _COTOUCH_ACK_RE,
    _DIFF_FILE_RE,
    _DIFF_HUNK_RE,
    _LOG_STMT_RE,
    _SQL_ALTER_ADD_COL_RE,
    _SQL_COL_DEF_LINE_RE,
    _SQL_CONSTRAINT_KEYWORDS,
    _SQL_CREATE_TABLE_HDR_RE,
    _annotate_effective_delta,
    _extract_added_sql_columns,
    _is_comment_or_blank,
    _is_log_only_delta,
    _load_old_new_file_texts,
    _normalize_code_for_cancel,
    _pretty_ent,
    _resolve_workspace_file,
    _strip_line_comments_by_ext,
    _touched_methods_for_entity,
    collect_diff_deltas,
    collect_workspace_diff_deltas,
)
from .evolve import (
    compute_posterior_precision,
    evaluate_learned_rules,
    load_learned_rules,
    normalize_repo_rel_path,
    reconcile_rule_telemetry,
)
from .flags_store import flags_file_path, load_flags
from .profile import siblings
from .query import run_writers_query
from .scan import is_production_source, is_test_source
from .store import (
    list_all_store_file_nodes,
    load_rule_observations,
    load_rule_telemetry,
    save_rule_observations,
    save_rule_telemetry,
)


def run_check_diff(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    cg: dict[str, Any],
    base_ref: str = "",
    staged_only: bool = False,
) -> dict[str, Any]:
    deltas, sib_map = collect_workspace_diff_deltas(root, prof, base_ref=base_ref, staged_only=staged_only)
    changed_files = sorted(deltas.keys())
    changed_set = set(changed_files)
    for d_val in deltas.values():
        if d_val.get("rawSiblingRel"):
            changed_set.add(d_val["rawSiblingRel"])
    nodes = cg.get("nodes") or {}
    edges = cg.get("edges") or []

    # Reconcile pending learned-rule observations on HEAD advance & sync false-positive flags
    head_sha, _ = git_head(root)
    rule_telemetry = load_rule_telemetry(root)
    pending_obs = load_rule_observations(root)
    fp_path = flags_file_path(root, graph_dir)
    fp_flags = [
        fl for fl in (load_flags(fp_path) if fp_path.is_file() else ())
        if str(fl.get("kind", "")).lower() == "false-positive"
    ]
    if pending_obs or fp_flags:
        changed_by_base: dict[str, set[str]] = {}
        if head_sha and pending_obs:
            for bsha in {str(o.get("baseSha") or "") for o in pending_obs}:
                if not bsha or bsha == head_sha:
                    continue
                prim_diff = git_changed(root, bsha, head_sha)
                if prim_diff is None:
                    continue
                cset: set[str] = {f.replace("\\", "/") for f in prim_diff}
                if sib_map:
                    ts_proc = subprocess.run(
                        ["git", "-C", str(root), "show", "-s", "--format=%at", bsha],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    if ts_proc.returncode == 0 and ts_proc.stdout.strip().isdigit():
                        since_ts = max(0, int(ts_proc.stdout.strip()) - 60)
                        for al_p, scfg_p in sorted(sib_map.items()):
                            if not scfg_p.get("available") or not scfg_p.get("abs"):
                                continue
                            peer_abs = Path(scfg_p["abs"])
                            if not is_git_repo(peer_abs):
                                continue
                            s_proc = subprocess.run(
                                ["git", "-c", "core.quotepath=false", "-C", str(peer_abs),
                                 "log", "--no-merges", "--name-only", f"--since={since_ts}", "--format="],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                            )
                            if s_proc.returncode == 0 and s_proc.stdout:
                                sb_p = str(scfg_p.get("srcBase") or "")
                                for sln in s_proc.stdout.splitlines():
                                    srel = sln.strip()
                                    if srel:
                                        cset.add(normalize_repo_rel_path(srel, al_p, sb_p))
                changed_by_base[bsha] = cset
        updated_tel, remaining_obs = reconcile_rule_telemetry(
            rule_telemetry,
            pending_obs,
            head_sha,
            changed_by_base,
            false_positive_flags=fp_flags,
        )
        if updated_tel != rule_telemetry:
            save_rule_telemetry(root, updated_tel)
        if remaining_obs != pending_obs:
            save_rule_observations(root, remaining_obs)
        rule_telemetry = updated_tel
        pending_obs = remaining_obs

    if not changed_files:
        res_empty = {
            "schemaVersion": 1,
            "ok": True,
            "clean": True,
            "changedFileCount": 0,
            "changedFiles": [],
            "highCount": 0,
            "mediumCount": 0,
            "findings": [],
            "affectedTests": [],
        }
        res_empty["markdown"] = render_check_diff_markdown(res_empty)
        res_empty["compact"] = ""
        return res_empty

    file_to_ents: dict[str, list[str]] = collections.defaultdict(list)
    for nid, meta in nodes.items():
        f = meta.get("file", "")
        if f:
            file_to_ents[f].append(nid)

    out_edges: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    in_edges: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in edges:
        out_edges[e["source"]].append(e)
        in_edges[e["target"]].append(e)

    findings: list[dict[str, Any]] = []
    acknowledged_findings: list[dict[str, Any]] = []
    seen_finding_keys: set[tuple[str, str, str, str]] = set()
    global_ack_tokens: set[str] = {
        tok for d in deltas.values() for tok in (d.get("ackTokens") or ())
    }

    def emit(code: str, severity: str, source_file: str, missing_file: str, message: str, details: dict[str, Any] | None = None) -> None:
        det = details or {}
        if code == "BREAKING_API_ROUTE_CHANGE":
            sub_key = str(det.get("endpoint", ""))
        elif code == "FRONTEND_ENDPOINT_ORPHANED":
            sub_key = str(det.get("newCall", ""))
        elif code in ("SIBLING_OVERRIDE_ASYMMETRY", "SIBLING_IMPL_PATTERN_ASYMMETRY"):
            sub_key = str(det.get("hookMethod") or det.get("patternCall") or "")
        elif code in ("COUPLED_TRIPLET_UNSYNCED", "COUPLED_TRIPLET_READONLY_PEER"):
            sub_key = f"{det.get('tripletId', '')}:{det.get('missingRole', '')}"
        elif code == "SEQUENTIAL_WRITE_VERSION_DRIFT":
            sub_key = f"{det.get('firstEndpoint', '')}->{det.get('secondEndpoint', '')}"
        elif code == "NARROW_CALL_GUARD_SUBSET":
            sub_key = f"{det.get('guardSymbol', '')}->{det.get('targetSymbol', '')}:{det.get('line', '')}"
        elif code in ("LEGACY_STATUS_PREDICATE", "TELEPORT_STATIC_ZINDEX", "DEPRECATED_ENDPOINT_PROJECTION_HINT", "ENUM_DISPATCH_COVERAGE_GAP"):
            sub_key = str(det.get("endpoint") or det.get("line") or det.get("enum") or "")
        elif code == "ENUM_FRONTEND_GATE_UNTOUCHED":
            sub_key = f"{det.get('enum', '')}:{det.get('line', '')}:{det.get('gateKind', '')}"
        elif code in ("JACKSON_FORMAT_DESERIALIZER_CONFLICT", "JACKSON_FORMAT_SERIALIZER_CONFLICT"):
            sub_key = f"{det.get('targetType', '')}:{det.get('handlerClass', '')}:{det.get('field', '')}"
        elif code == "READONLY_SIBLING_LAG_OVERLAP":
            sub_key = f"{det.get('siblingAlias', '')}:{missing_file}"
        elif code == "LEARNED_COCHANGE_RULE":
            sub_key = str(det.get("ruleId", ""))
        elif code == "WL_TOPOLOGICAL_DEVIATION":
            sub_key = f"{det.get('cohortKey', '')}:{det.get('missingFeature', '')}"
        elif code == "IMPLICIT_PREDICATE_FILTER_MISMATCH":
            sub_key = f"{det.get('endpoint', '')}:{det.get('field', '')}:{det.get('fnName', '')}:{det.get('line', '')}"
        elif code == "LOMBOK_BOOLEAN_IS_WIRE_DRIFT":
            sub_key = f"{det.get('endpoint', '')}:{det.get('dtoClass', '')}:{det.get('javaField', '')}"
        elif code == "LOMBOK_ACCESSORS_JACKSON_RISK":
            sub_key = str(det.get("dtoClass") or "")
        elif code == "JS_PRECISION_LOSS_RISK":
            sub_key = f"{det.get('endpoint', '')}:{det.get('dtoClass', '')}:{det.get('field', '')}"
        elif code == "SPRING_PROXY_SELF_INVOCATION":
            sub_key = f"{det.get('className', '')}:{det.get('callerMethod', '')}->{det.get('targetMethod', '')}:{det.get('line', '')}"
        else:
            sub_key = ""
        k = (code, source_file, missing_file, sub_key)
        if k in seen_finding_keys:
            return
        seen_finding_keys.add(k)
        row = {
            "code": code,
            "severity": severity,
            "editedFile": source_file,
            "missingFile": missing_file,
            "message": message,
            **det,
        }
        file_acks = set((deltas.get(source_file) or {}).get("ackTokens") or ()) | global_ack_tokens
        if file_acks:
            m_path = Path(missing_file)
            match_keys = {
                "all", "*", code.lower(),
                m_path.stem.lower(), m_path.name.lower(), missing_file.lower(),
            }
            for extra_ack_k in (
                "tripletId", "hookMethod", "enum", "guardSymbol", "handlerClass",
                "siblingAlias", "ruleId", "missingFeature", "cohortKey",
                "field", "javaField", "dtoClass", "className", "targetMethod",
            ):
                if det.get(extra_ack_k):
                    match_keys.add(str(det[extra_ack_k]).lower())
            if file_acks & match_keys:
                acknowledged_findings.append(row)
                return
        findings.append(row)

    effective_changed_set: set[str] = {
        rel_f for rel_f, dv in deltas.items()
        if not dv.get("isDeleted") and not _is_log_only_delta(rel_f, dv)
    }
    ctx = DiffContext(
        root=root,
        prof=prof,
        graph_dir=graph_dir,
        cg=cg,
        deltas=deltas,
        sib_map=sib_map,
        changed_files=changed_files,
        changed_set=changed_set,
        effective_changed_set=effective_changed_set,
        nodes=nodes,
        edges=edges,
        file_to_ents=file_to_ents,
        out_edges=out_edges,
        in_edges=in_edges,
        rule_telemetry=rule_telemetry,
        pending_obs=pending_obs,
        base_ref=base_ref,
        staged_only=staged_only,
        emit=emit,
        findings=findings,
        head_sha=head_sha or "",
    )

    run_mapper_ddl_entity_rules(ctx)
    run_enum_and_bypass_rules(ctx)
    run_store_and_dto_rules(ctx)
    run_channel_and_aop_rules(ctx)
    rule11_pairs = run_route_xml_proto_rules(ctx)
    sibling_lag_report = run_symmetry_and_guard_rules(ctx)
    diff_blind_spots = run_evolved_and_wl_rules(ctx)

    # Suppress generic Rule 6B (`FRONTEND_API_CONTRACT_UNSYNCED`) when Rule 11 emitted a precise per-endpoint break for the same pair
    if rule11_pairs:
        findings = [
            f for f in findings
            if not (f["code"] == "FRONTEND_API_CONTRACT_UNSYNCED" and (f["editedFile"], f["missingFile"]) in rule11_pairs)
        ]

    diff_seed_ents = [ent for rel in changed_files for ent in file_to_ents.get(rel, ())]
    diff_hop1_ents: set[str] = set()
    diff_tables: set[str] = set()
    for ent in diff_seed_ents:
        for e in out_edges.get(ent, ()):
            if e["target"].startswith("db:table:"):
                diff_tables.add(e["target"][9:])
            elif e["relation"] in ("IMPLEMENTS", "DEPENDS_ON", "CALLS_REPO", "CALLS_REPO_WRITE"):
                diff_hop1_ents.add(e["target"])
        for e in in_edges.get(ent, ()):
            if e["relation"] in ("IMPLEMENTS", "DEPENDS_ON", "CALLS_REPO", "CALLS_REPO_WRITE"):
                diff_hop1_ents.add(e["source"])
    affected_tests = find_affected_tests(
        cg,
        seed_entities=diff_seed_ents,
        seed_files=changed_set,
        hop1_entities=diff_hop1_ents,
        touched_tables=diff_tables,
        limit=8,
    )

    findings.sort(key=lambda f: (0 if f["severity"] == "HIGH" else 1, f["code"], f["editedFile"], f["missingFile"]))
    high_cnt = sum(1 for f in findings if f["severity"] == "HIGH")
    med_cnt = sum(1 for f in findings if f["severity"] != "HIGH")
    result: dict[str, Any] = {
        "schemaVersion": 1,
        "ok": high_cnt == 0,
        "clean": len(findings) == 0,
        "changedFileCount": len(changed_files),
        "changedFiles": changed_files,
        "highCount": high_cnt,
        "mediumCount": med_cnt,
        "suppressedCount": len(acknowledged_findings),
        "findings": findings,
        "acknowledgedFindings": acknowledged_findings,
        "affectedTests": affected_tests,
    }
    if sibling_lag_report:
        result["siblingLag"] = sibling_lag_report
    if diff_blind_spots:
        result["blindSpots"] = diff_blind_spots
    result["markdown"] = render_check_diff_markdown(result)
    result["compact"] = render_check_diff_compact(result)
    return result


def render_check_diff_markdown(d: dict[str, Any]) -> str:
    if d.get("changedFileCount", 0) == 0:
        return "# cotouch Post-Edit Diff Check\n- Working tree diff is clean (`0` changed files).\n"
    ack_note = f" (`{d['suppressedCount']}` acknowledged via `cotouch-ack`)" if d.get("suppressedCount") else ""
    lag_lines: list[str] = []
    slag = d.get("siblingLag") or {}
    for al, sinfo in sorted((slag.get("siblings") or {}).items()):
        if sinfo.get("unreachable"):
            lag_lines.append(
                f"> **Sibling Lag Note**: Read-only sibling `{al}` watermark `{str(sinfo.get('savedSha', ''))[:12]}` is unreachable; "
                f"run `cotouch shape-check --only-repo {al}` and refresh watermark."
            )
        elif sinfo.get("commitLag", 0) > 0 or sinfo.get("changedFiles") or sinfo.get("deletedFiles"):
            n_lag_f = len(sinfo.get("changedFiles") or ()) + len(sinfo.get("deletedFiles") or ())
            lag_lines.append(
                f"> **Sibling Lag Note**: Read-only sibling `{al}` lags watermark by `{sinfo.get('commitLag', 0)}` commit(s) "
                f"(`{n_lag_f}` monitored file(s)); run `cotouch shape-check --since-watermark`."
            )
    if d.get("clean"):
        lines_ok = [
            f"# cotouch Post-Edit Diff Check — PASS (`0` omissions across `{d['changedFileCount']}` edited file(s)){ack_note}",
            f"- **Checked Files**: {', '.join(f'`{f}`' for f in d['changedFiles'][:10])}",
        ]
        lines_ok.extend(lag_lines)
        if d.get("blindSpots"):
            lines_ok.append("\n## Dampened Heuristic Blind Spots (`blindSpots` · Low Historical Precision)")
            for bs in d["blindSpots"][:8]:
                lbl = bs.get("ruleId") or bs.get("cohortKey") or bs.get("code", "HEURISTIC")
                lines_ok.append(f"- **[DAMPENED · `{lbl}`]** {bs.get('message', '')}")
        if d.get("affectedTests"):
            lines_ok.append("\n## Affected Tests to Run")
            for at in d["affectedTests"][:6]:
                lines_ok.append(f"- [{at['confidence']}] `{at['file']}` ({'; '.join(at.get('reasons') or [])}) → `{at['runHint']}`")
        return "\n".join(lines_ok) + "\n"
    lines = [
        f"# cotouch Post-Edit Diff Check (`{d['highCount']}` High Errors · `{d['mediumCount']}` Co-Change Reminders across `{d['changedFileCount']}` edited file(s)){ack_note}",
    ]
    lines.extend(lag_lines)
    highs = [f for f in d["findings"] if f["severity"] == "HIGH"]
    meds = [f for f in d["findings"] if f["severity"] != "HIGH"]
    if highs:
        lines.append("\n## Deterministic Cross-Layer Contract Errors (`--strict` Blocks Commit)")
        for f in highs:
            lines.append(f"- **[HIGH · `{f['code']}`]** {f['message']}")
    if meds:
        lines.append("\n## Cross-Channel Co-Change Reminders (Non-Blocking in `--strict` · Suppress with `cotouch-ack: <Target>`)")
        for f in meds[:10]:
            lines.append(f"- **[MEDIUM · `{f['code']}`]** {f['message']}")
    if d.get("blindSpots"):
        lines.append("\n## Dampened Heuristic Blind Spots (`blindSpots` · Low Historical Precision)")
        for bs in d["blindSpots"][:8]:
            lbl = bs.get("ruleId") or bs.get("cohortKey") or bs.get("code", "HEURISTIC")
            lines.append(f"- **[DAMPENED · `{lbl}`]** {bs.get('message', '')}")
    if d.get("affectedTests"):
        lines.append("\n## Affected Tests to Run")
        for at in d["affectedTests"][:6]:
            lines.append(f"- [{at['confidence']}] `{at['file']}` ({'; '.join(at.get('reasons') or [])}) → `{at['runHint']}`")
    return "\n".join(lines) + "\n"


def render_check_diff_compact(d: dict[str, Any], max_items: int = 5) -> str:
    """Ultra-compact output for PostToolUse hooks and pre-commit (0 bytes when clean)."""
    if d.get("clean") or not d.get("findings"):
        return ""
    lines = [f"[cotouch check-diff] {d['highCount']} high / {d['mediumCount']} medium potential omission(s):"]
    for f in d["findings"][:max_items]:
        lines.append(f"  - [{f['severity']} · {f['code']}] {f['message']}")
    rem = len(d["findings"]) - max_items
    if rem > 0:
        lines.append(f"  - (+{rem} more; run `cotouch check-diff` for full list)")
    return "\n".join(lines) + "\n"

