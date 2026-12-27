"""Command line entry: python -m cotouch <subcommand> (or scripts/cotouch_cli.py)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from . import ENGINE_NAME, __version__
from .common import file_digest
from .profile import ProfileError, load_profile, siblings, write_default_profile
from .scan import build_code_graph_payload, load_code_graph, scan, summary, write_code_graph
from .verify import stage_from_batch, verify

GITIGNORE_LINES = [".obsidian/", "{g}/_meta/graph.html", "{g}/_meta/code-graph.json", "**/cotouch/__pycache__/"]


def _resolve_graph_dir(root: Path, raw_graph_dir: str) -> Path:
    gdir_arg = Path(raw_graph_dir)
    gdir = gdir_arg if gdir_arg.is_absolute() else (root / gdir_arg)
    return gdir.resolve()


def _dump(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=lambda o: sorted(o) if isinstance(o, set) else str(o)))


def _discover_monitored_dirs(root: Path) -> list[str]:
    mon = [
        d for d in (
            "src", "app", "pages", "server", "router", "stores", "store",
            "pkg", "internal", "cmd", "db", "alembic", "prisma", "docs/contracts",
        )
        if (root / d).is_dir()
    ]
    is_uniapp_root = (root / "pages.json").is_file() and (root / "manifest.json").is_file()
    if is_uniapp_root:
        for ud in ("api", "common", "components", "utils"):
            if (root / ud).is_dir():
                mon.append(ud)
    for c in sorted(root.iterdir()) if root.is_dir() else []:
        if not c.is_dir() or c.name.startswith(".") or c.name in (
            "node_modules", "target", "dist", "build", "docs", "examples", "example",
            "fixtures", "fixture", "samples", "benchmarks", "gates", "tests", "test",
            "script", "scripts", "sql", "unpackage", "uni_modules", "nativeplugins",
        ):
            continue
        if is_uniapp_root and c.name.startswith(("pages-", "pages_", "subpkg", "package")):
            mon.append(c.name)
        if (c / "__init__.py").is_file():
            mon.append(c.name)
        for leaf1 in ("src", "app", "pages", "server"):
            if (c / leaf1).is_dir():
                mon.append(f"{c.name}/{leaf1}")
        for sub in sorted(c.iterdir()):
            if not sub.is_dir() or sub.name.startswith(".") or sub.name in (
                "node_modules", "target", "dist", "build", "src", "app", "pages", "server", "test", "tests",
                "unpackage", "uni_modules", "nativeplugins",
            ):
                continue
            if c.name in ("backend", "server", "api", "apps", "packages") and (sub / "__init__.py").is_file():
                mon.append(f"{c.name}/{sub.name}")
            for leaf in ("src", "app", "pages", "server"):
                if (sub / leaf).is_dir():
                    mon.append(f"{c.name}/{sub.name}/{leaf}")
    return sorted(set(mon))


def _merged_repo_specs(args: argparse.Namespace) -> list[str]:
    specs = list(getattr(args, "repo", None) or [])
    for p in (getattr(args, "peer", None) or []):
        if p and p not in specs:
            specs.append(p)
    env_peers = os.environ.get("COTOUCH_PEERS", "").strip()
    if env_peers:
        for ep in [x.strip() for x in env_peers.replace(";", ",").split(",") if x.strip()]:
            if ep not in specs:
                specs.append(ep)
    return specs


def _build_runtime_context(
    root: Path,
    raw_graph_dir: str = "docs/cotouch",
    repo_specs: list[str] | None = None,
    required: bool = True,
    cli_oa: list[str] | None = None,
    cli_act: list[str] | None = None,
    explicit_reg: str = "",
    discover_peers: bool = False,
) -> tuple[Path, Path, dict[str, Any], dict[str, Any]]:
    root = root.resolve()
    gdir = _resolve_graph_dir(root, raw_graph_dir)
    has_prof = (gdir / "_meta/project-profile.json").is_file()
    specs = list(repo_specs or [])
    prof = load_profile(root, gdir, specs, required=required)
    if not required and not has_prof:
        if not prof.get("projectName"):
            prof["projectName"] = root.name
        if discover_peers and not prof.get("siblingRepos"):
            from .assist import _discover_candidate_siblings
            prof["siblingRepos"] = _discover_candidate_siblings(root)
        if not prof.get("monitoredDirs"):
            prof["monitoredDirs"] = _discover_monitored_dirs(root)
        if not prof.get("frontendUrlStripPrefixes"):
            prof["frontendUrlStripPrefixes"] = ["/admin-api", "/app-api", "/dev-api", "/prod-api", "/stage-api", "/api/v1", "/api"]
        if not (prof.get("database") or {}).get("migrationDirs"):
            migs = [
                d for d in ("db/migration", "db/migrations", "migrations", "alembic/versions", "prisma/migrations", "src/main/resources/db/migration")
                if (root / d).is_dir()
            ]
            for c in sorted(root.iterdir()) if root.is_dir() else []:
                if c.is_dir() and not c.name.startswith(".") and (c / "src/main/resources/db/migration").is_dir():
                    migs.append(f"{c.name}/src/main/resources/db/migration")
            prof["database"]["migrationDirs"] = sorted(set(migs))
    if cli_oa or cli_act:
        snaps = dict(prof.get("snapshots") or {})
        if cli_oa:
            snaps["openapi"] = list(snaps.get("openapi") or []) + list(cli_oa)
        if cli_act:
            snaps["actuator"] = list(snaps.get("actuator") or []) + list(cli_act)
        prof["snapshots"] = snaps
    reg_path = explicit_reg.strip() or os.environ.get("COTOUCH_MESH_REGISTRY", "").strip()
    if reg_path or discover_peers or (not required and (root / ".cotouch" / "contract-registry.json").is_file()):
        from .audit import discover_and_apply_mesh_registry
        discover_and_apply_mesh_registry(
            root,
            prof,
            explicit_registry=reg_path,
            has_explicit_peers=bool(specs or (has_prof and prof.get("siblingRepos"))),
            allow_parent_probe=bool(discover_peers),
        )
    return root, gdir, prof, siblings(root, prof)


def _ctx(args: argparse.Namespace, required: bool = True) -> tuple[Path, Path, dict[str, Any], dict[str, Any]]:
    return _build_runtime_context(
        Path(args.root),
        raw_graph_dir=args.graph_dir,
        repo_specs=_merged_repo_specs(args),
        required=required,
        cli_oa=list(getattr(args, "openapi", None) or []),
        cli_act=list(getattr(args, "actuator", None) or []),
        explicit_reg=str(getattr(args, "mesh_registry", "") or ""),
        discover_peers=bool(getattr(args, "discover_peers", False)),
    )


def _attach_adaptive_edge_weights(
    root: Path,
    cg: dict[str, Any] | None,
    *,
    force_retrain: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(cg, dict):
        return cg
    from .common import git_head
    from .store import load_adaptive_weights, save_adaptive_weights
    head_sha, _ = git_head(root)
    if cg.get("localSubgraph"):
        if head_sha:
            cached_w = load_adaptive_weights(root, head_sha)
            if cached_w and cached_w.get("calibrated") and isinstance(cached_w.get("weights"), dict):
                cg["learnedEdgeWeights"] = dict(cached_w["weights"])
        return cg
    cached_w = None if (force_retrain or not head_sha) else load_adaptive_weights(root, head_sha)
    if cached_w is not None:
        if cached_w.get("calibrated") and isinstance(cached_w.get("weights"), dict):
            cg["learnedEdgeWeights"] = dict(cached_w["weights"])
        return cg
    if not head_sha:
        return cg
    from .adaptive import learn_repo_edge_weights
    from .evo import load_or_build_evo_index
    evo_idx = load_or_build_evo_index(root, need_commits=True)
    learned = learn_repo_edge_weights(cg, evo_idx)
    if learned.get("calibrated") or head_sha:
        save_adaptive_weights(root, head_sha, learned)
    if learned.get("calibrated") and isinstance(learned.get("weights"), dict):
        cg["learnedEdgeWeights"] = dict(learned["weights"])
    return cg


def _get_code_graph(
    root: Path,
    gdir: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    refresh: bool = False,
    target_hints: list[str] | None = None,
) -> dict[str, Any]:
    cg = None if refresh else load_code_graph(gdir)
    if cg is not None:
        return _attach_adaptive_edge_weights(root, cg, force_retrain=refresh) or cg
    if not refresh and target_hints and not ((gdir / "_meta/project-profile.json").is_file() or gdir.is_dir()):
        from .cache import try_load_local_code_graph
        local_cg = try_load_local_code_graph(root, prof, sib, target_hints)
        if local_cg is not None:
            return _attach_adaptive_edge_weights(root, local_cg, force_retrain=False) or local_cg
    inv = scan(root, prof, sib)
    if (gdir / "_meta/project-profile.json").is_file() or gdir.is_dir():
        write_code_graph(gdir, inv)
        cg_out = load_code_graph(gdir) or build_code_graph_payload(inv)
        return _attach_adaptive_edge_weights(root, cg_out, force_retrain=refresh) or cg_out
    cg_out = build_code_graph_payload(inv)
    return _attach_adaptive_edge_weights(root, cg_out, force_retrain=refresh) or cg_out


def _verify_out(res: dict[str, Any], report: str | None) -> dict[str, Any]:
    if report:
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        Path(report).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"ok": res["ok"], "stage": res["stage"], "degraded": res["degraded"], "stats": res["stats"],
            "errorCount": len(res["errors"]), "sampleErrors": res["errors"][:30],
            "warningCount": len(res["warnings"]), "sampleWarnings": res["warnings"][:15],
            **({"fullReport": report} if report else {"hint": "pass --report <file> for the complete error list"} if len(res["errors"]) > 30 else {})}


def cmd_scan(a: argparse.Namespace) -> int:
    root, gdir, prof, sib = _ctx(a, required=False)
    inv = scan(root, prof, sib, use_cache=not a.no_cache)
    if a.write_code_graph:
        write_code_graph(gdir, inv)
    if getattr(a, "quiet", False) and not a.out:
        from .evolve import auto_evolve_rules
        cg_bg = build_code_graph_payload(inv)
        auto_evolve_rules(root, cg_bg, sib_map=sib, graph_dir=gdir, persist_json=False)
        return 0
    s = summary(inv)
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        full = {k: v for k, v in inv.items() if k not in ("primaryRels",)}
        out.write_text(json.dumps(full, ensure_ascii=False, indent=2, default=lambda o: sorted(o) if isinstance(o, set) else str(o)) + "\n",
                       encoding="utf-8", newline="\n")
        s["savedFullSeedTo"] = str(out)
    if not getattr(a, "quiet", False):
        _dump(s)
    return 0


def cmd_init(a: argparse.Namespace) -> int:
    from .presets import available_presets, build_preset_profile
    root = Path(a.root).resolve()
    gdir_arg = Path(a.graph_dir)
    gdir = (gdir_arg if gdir_arg.is_absolute() else (root / gdir_arg)).resolve()
    mon_sorted = _discover_monitored_dirs(root)
    repo_specs = _merged_repo_specs(a)
    want_discover = bool(getattr(a, "discover_peers", False))
    tmp = load_profile(root, gdir, repo_specs, required=False)
    preset_choice = (getattr(a, "preset", "") or "").strip()
    if preset_choice == "auto":
        from .assist import run_doctor
        preset_choice = run_doctor(root, gdir, repo_specs, discover_peers=want_discover).get("recommendedPreset", "generic")
    gi = root / ".gitignore"
    txt = gi.read_text(encoding="utf-8") if gi.is_file() else ""
    g = gdir.relative_to(root).as_posix()
    add = [ln.format(g=g) for ln in GITIGNORE_LINES if ln.format(g=g) not in txt]
    if getattr(a, "dry_run", False):
        _dump({
            "ok": True,
            "dryRun": True,
            "preset": preset_choice or "default",
            "availablePresets": available_presets(),
            "wouldCreateDirs": [f"{g}/{sub}" for sub in ("_meta", "capabilities", "flows", "lineage", "infra", "ledgers")],
            "monitoredDirsDetected": mon_sorted,
            "gitignorePreviewAdd": add,
        })
        return 0
    for sub in ("_meta", "capabilities", "flows", "lineage", "infra", "ledgers"):
        (gdir / sub).mkdir(parents=True, exist_ok=True)
    created = []
    prof_path = gdir / "_meta/project-profile.json"
    if not prof_path.exists():
        if preset_choice:
            if want_discover and not tmp.get("siblingRepos"):
                from .assist import _discover_candidate_siblings
                tmp["siblingRepos"] = _discover_candidate_siblings(root)
            pdata = build_preset_profile(preset_choice, root, gdir, siblings(root, tmp), mon_sorted)
            prof_path.write_text(json.dumps(pdata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        else:
            write_default_profile(root, gdir, siblings(root, tmp), mon_sorted)
        created.append(str(prof_path))
    ledger = gdir / "ledgers/pending-and-drift-ledger.md"
    if not ledger.exists():
        ledger.write_text(
            "---\nid: ledger.pending_and_drift\nkind: ledger_index\ntitle: Pending, drift and ambiguous items\nstatus: ACTIVE\n"
            "owners: [all]\ntruth_sources:\n  - " + f"{gdir.relative_to(root).as_posix()}/README.md\n---\n\n"
            "# Pending / Drift / Ambiguous Ledger\n\n| ID | Node | Question / drift | Owner | Opened | Due |\n| --- | --- | --- | --- | --- | --- |\n",
            encoding="utf-8", newline="\n")
        created.append(str(ledger))
    readme = gdir / "README.md"
    if not readme.exists():
        readme.write_text("# Domain Knowledge Graph\n\n## Entry Index\n- [[ledgers/pending-and-drift-ledger]]\n", encoding="utf-8", newline="\n")
        created.append(str(readme))
    if add:
        gi.write_text(txt + ("" if txt.endswith("\n") or not txt else "\n") + "\n".join(add) + "\n", encoding="utf-8", newline="\n")
    _dump({"ok": True, "preset": preset_choice or "default", "created": created, "gitignoreAdded": add,
           "next": "review _meta/project-profile.json, then run `scan --write-code-graph` and `draft`"})
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    root, gdir, prof, sib = _ctx(a)
    stage = a.stage or ("strict" if a.strict_100 else stage_from_batch(a.batch))
    inv = scan(root, prof, sib, use_cache=not a.no_cache) if stage != "scaffold" else None
    res = verify(root, prof, gdir, sib, stage=stage, allow_missing_siblings=a.allow_missing_siblings, inv=inv)
    if a.check_watermark and res["ok"]:
        from .watermark import status
        st = status(root, prof, gdir, sib, inv=inv)
        if not st["aligned"]:
            res["ok"] = False
            res["errors"].append(f"WATERMARK_OUT_OF_SYNC [graph-state]: {json.dumps({k: st.get(k) for k in ('checks', 'notes', 'siblings', 'impactedGraphNodes')}, ensure_ascii=False)}")
    _dump(_verify_out(res, a.report))
    return 0 if res["ok"] else 1


def cmd_sync(a: argparse.Namespace) -> int:
    from .watermark import advance, parse_acks, status
    root, gdir, prof, sib = _ctx(a)
    if a.advance_watermark:
        try:
            acks = parse_acks(a.ack)
        except ValueError as ex:
            _dump({"ok": False, "reason": str(ex)})
            return 2
        inv = scan(root, prof, sib)
        vres = verify(root, prof, gdir, sib, stage="strict", inv=inv)
        res = advance(root, prof, gdir, sib, acks, a.repin_gate, vres, inv=inv)
        if res["ok"]:
            write_code_graph(gdir, inv)
            if prof.get("autoLearnRulesOnSync", True):
                from .evolve import auto_evolve_rules
                cg_sync = load_code_graph(gdir) or build_code_graph_payload(inv)
                res["learnedRules"] = auto_evolve_rules(root, cg_sync, sib_map=sib, graph_dir=gdir, persist_json=True)
            if prof.get("exportHtmlOnAdvance", True):
                from .export_html import export_html
                res["html"] = export_html(gdir, prof, gdir / "_meta/graph.html")
        print(json.dumps(res, ensure_ascii=False, indent=2), file=sys.stdout if res["ok"] else sys.stderr)
        return 0 if res["ok"] else 1
    st = status(root, prof, gdir, sib)
    _dump(st)
    return 1 if a.require_aligned and not st["aligned"] else 0


def cmd_query(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .query import run_query
    root, gdir, prof, sib = _ctx(a, required=False)
    cg = None
    if not a.no_code_graph and (a.impact or a.god_nodes or a.writers or a.field):
        q_hints = [a.writers] if (a.writers and not a.impact and not a.god_nodes and not a.field) else None
        cg = _get_code_graph(root, gdir, prof, sib, refresh=a.refresh_code_graph, target_hints=q_hints)
    record_session_query(root, kind="query", targets=[x for x in (a.impact, a.writers, a.field) if x])
    _dump(run_query(gdir, prof, impact=a.impact or None, path_pair=a.path, god_nodes=a.god_nodes, drifts=a.drifts,
                    tla_only=a.tla, writers=a.writers or None, field=a.field or None, rule=a.rule or None,
                    code_graph=None if a.no_code_graph else cg, depth=a.depth, root=root, sib=sib))
    return 0


def cmd_triage(a: argparse.Namespace) -> int:
    from .triage import triage
    root, gdir, prof, sib = _ctx(a, required=False)
    _dump(triage(root, prof, gdir, sib, files=a.files or None))
    return 0


def cmd_brief(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .brief import build_brief
    root, gdir, prof, sib = _ctx(a, required=False)
    b_targets = list(a.targets or [])
    cg = _get_code_graph(
        root, gdir, prof, sib,
        refresh=a.refresh_code_graph,
        target_hints=(b_targets if (b_targets and not a.diff) else None),
    )
    res = build_brief(root, prof, gdir, sib, targets=b_targets, cg=cg, use_diff=a.diff, depth=a.depth)
    record_session_query(root, kind="brief", targets=b_targets + list(res.get("targets") or []))
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"])
    return 0


def cmd_locate(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .lexical import run_locate
    root, gdir, prof, sib = _ctx(a, required=False)
    query_text = " ".join(a.query or []).strip()
    cg = None if a.no_code_graph else _get_code_graph(root, gdir, prof, sib, refresh=a.refresh_code_graph)
    res = run_locate(root, prof, gdir, sib, query=query_text, cg=cg, limit=a.limit)
    seed_files = [m["file"] for m in (res.get("seedMatches") or [])[:5] if m.get("file")]
    record_session_query(root, kind="locate", targets=[query_text] + seed_files)
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    return 0


def cmd_search(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .lexical import run_search
    root, _, prof, sib = _ctx(a, required=False)
    query_text = " ".join(a.query or []).strip()
    terms_list: list[str] = []
    for raw_t in (a.terms or ()):
        for part in str(raw_t).split(","):
            if part.strip():
                terms_list.append(part.strip())
    excl_list: list[str] = []
    for raw_e in (a.exclude or ()):
        for part in str(raw_e).split(","):
            if part.strip():
                excl_list.append(part.strip())
    kind_list: list[str] = []
    for raw_k in (a.kind or ()):
        for part in str(raw_k).split(","):
            if part.strip():
                kind_list.append(part.strip().lower())
    res = run_search(
        root, prof, sib,
        query=query_text,
        terms=terms_list or None,
        exclude_files=excl_list or None,
        kinds=kind_list or None,
        expand_bridges=bool(a.expand_bridges),
        limit=a.limit,
    )
    record_session_query(root, kind="search", targets=([query_text] if query_text else []) + terms_list)
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    return 0


def cmd_check_diff(a: argparse.Namespace) -> int:
    from .check_diff import run_check_diff
    root, gdir, prof, sib = _ctx(a, required=False)
    cg = _get_code_graph(root, gdir, prof, sib, refresh=a.refresh_code_graph)
    res = run_check_diff(root, prof, gdir, cg, base_ref=a.base or "", staged_only=a.staged)
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k not in ("markdown", "compact")})
    elif a.format == "compact":
        if res["compact"]:
            sys.stdout.write(res["compact"])
    else:
        sys.stdout.write(res["markdown"])
    fail_lvl = getattr(a, "fail_on", "") or ("high" if a.strict else "none")
    if fail_lvl == "medium":
        return 1 if not res["clean"] else 0
    if fail_lvl == "high":
        return 1 if not res["ok"] else 0
    return 0


def cmd_hook(a: argparse.Namespace) -> int:
    from .agent_hooks import (
        extract_target_file_from_payload,
        parse_hook_stdin_payload,
        run_post_edit_hook,
        run_pre_edit_hook,
        run_pre_search_hook,
        run_session_start_hook,
        run_stop_hook,
    )
    raw_in = ""
    if not a.file and not sys.stdin.isatty():
        try:
            raw_in = sys.stdin.read()
        except OSError:
            raw_in = ""
    pl = parse_hook_stdin_payload(raw_in)
    if pl.get("cwd") and a.root == ".":
        a.root = str(pl["cwd"])
    root = Path(a.root).resolve()
    if a.phase == "pre-search":
        res = run_pre_search_hook(root, payload=pl, strict=a.strict, no_dedup=a.no_dedup)
    elif a.phase == "session-start":
        res = run_session_start_hook(root, payload=pl, compact_only=not a.no_dedup)
    else:
        root, gdir, prof, sib = _ctx(a, required=False)
        hook_hints: list[str] | None = None
        if a.phase == "pre-edit":
            raw_f = extract_target_file_from_payload(pl, explicit_file=a.file)
            if raw_f:
                hook_hints = [raw_f]
        cg = _get_code_graph(root, gdir, prof, sib, refresh=False, target_hints=hook_hints)
        if a.phase == "pre-edit":
            res = run_pre_edit_hook(
                root, prof, gdir, sib, cg,
                payload=pl, explicit_file=a.file, no_dedup=a.no_dedup, strict=a.strict,
            )
        elif a.phase == "stop":
            res = run_stop_hook(root, prof, gdir, cg, payload=pl, strict=a.strict)
        else:
            res = run_post_edit_hook(root, prof, gdir, cg, payload=pl, include_medium=a.include_medium)
    if res.get("output"):
        sys.stdout.write(res["output"])
    return 0


def cmd_install_hooks(a: argparse.Namespace) -> int:
    from .agent_hooks import install_hooks, uninstall_hooks
    root = Path(a.root).resolve()
    if getattr(a, "uninstall", False):
        res = uninstall_hooks(root, dry_run=a.dry_run)
        if getattr(a, "format", "text") == "json":
            _dump(res)
        else:
            rem = res.get("removed") or []
            if rem:
                print(f"[cotouch] Removed {len(rem)} cotouch-managed config/hook file(s): " + ", ".join(Path(x).name for x in rem))
            else:
                print("[cotouch] No cotouch-managed hooks or rules found to remove.")
        return 0
    res = install_hooks(
        root,
        target=a.target,
        dry_run=a.dry_run,
        strict=a.strict,
        with_rules=not getattr(a, "no_rules", False),
        with_skills=not getattr(a, "no_skills", False),
        warmup=not getattr(a, "no_warmup", False),
        peer_specs=_merged_repo_specs(a),
        discover_peers=bool(getattr(a, "discover_peers", False)),
    )
    if getattr(a, "format", "text") == "json" or not res.get("receipt"):
        _dump(res)
    else:
        print(res["receipt"])
    return 0


def _git_has_dirty_code_changes(root: Path, sib: dict[str, dict[str, Any]]) -> bool:
    """Return True if root or any available sibling repo has uncommitted source-code changes."""
    import subprocess
    roots_to_check = [root] + [
        Path(sinfo["abs"]) for sinfo in (sib or {}).values() if sinfo.get("available") and sinfo.get("abs")
    ]
    code_exts = {
        ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx",
        ".vue", ".nvue", ".uvue", ".xml", ".sql", ".prisma", ".proto",
        ".yml", ".yaml", ".properties", ".conf",
    }
    for r in roots_to_check:
        if not (r / ".git").exists():
            continue
        try:
            proc = subprocess.run(
                ["git", "-C", str(r), "status", "--porcelain", "--untracked-files=normal"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            )
            if proc.returncode != 0:
                continue
            for line in proc.stdout.splitlines():
                if len(line) < 4:
                    continue
                rel = line[3:].strip().strip('"')
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip().strip('"')
                if not rel or rel.startswith(".") or rel.startswith("docs/"):
                    continue
                if Path(rel).suffix.lower() not in code_exts:
                    continue
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def _looks_like_brief_target(root: Path, targets: list[str]) -> bool:
    """Decide whether `cotouch auto <targets...>` points to a concrete code/route target (`brief`) vs natural language (`locate`)."""
    import re as _re
    if not targets:
        return False
    joined = " ".join(targets).strip()
    # Explicit HTTP method + route (e.g. "POST /api/orders/cancel") or raw route ("/order/close")
    if _re.match(r"^(?:GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s+/\S+$", joined, _re.I):
        return True
    if len(targets) == 1 and joined.startswith("/") and " " not in joined:
        return True
    # Any non-ASCII / CJK query is natural language -> `locate`
    if any(ord(ch) > 127 for ch in joined):
        return False
    if len(targets) > 1:
        # Multiple explicit existing file paths or Class#method slices -> `brief`; prose sentence -> `locate`
        return all(
            ("#" in t)
            or (":" in t and t.rsplit(":", 1)[-1].isdigit())
            or (root / t).exists()
            or ("/" in t and "." in Path(t).name)
            for t in targets
        )
    tok = targets[0].strip()
    # Screaming constant / error code (e.g. ERR_ORDER_4001) -> `locate`
    if _re.match(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$", tok):
        return False
    if "#" in tok or (":" in tok and tok.rsplit(":", 1)[-1].isdigit()):
        return True
    if (root / tok).exists():
        return True
    if "/" in tok or Path(tok).suffix.lower() in (
        ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue", ".xml", ".sql", ".prisma", ".proto",
    ):
        return True
    # CamelCase class name (e.g. OrderService, OmsOrder) or snake_case table name (e.g. oms_order)
    if _re.match(r"^[A-Z][A-Za-z0-9]{2,}$", tok) or _re.match(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$", tok):
        return True
    return False


def cmd_auto(a: argparse.Namespace) -> int:
    """Single zero-memorization smart entry: routes automatically to `check-diff`, `shape-check`, `brief`, or `locate`."""
    from .agent_hooks import record_session_query
    from .audit import run_shape_check, scan_for_audit
    from .brief import build_brief
    from .check_diff import run_check_diff
    from .lexical import run_locate

    root, gdir, prof, sib = _ctx(a, required=False)
    targets = [t for t in (a.targets or []) if t and t.strip()]

    # 1. Zero-argument mode: dirty tree -> `check-diff`; clean tree -> `shape-check`
    if not targets:
        if _git_has_dirty_code_changes(root, sib):
            cg = _get_code_graph(root, gdir, prof, sib, refresh=a.refresh_code_graph)
            res = run_check_diff(root, prof, gdir, cg)
            record_session_query(root, kind="check-diff", targets=res.get("changedFiles") or [])
            if a.format == "json":
                _dump({"routedTo": "check-diff", **res})
            else:
                print("> **[cotouch auto → `check-diff`]** Detected uncommitted changes; verifying cross-layer contracts.\n")
                print(res["markdown"])
            return 1 if (a.strict and not res.get("ok")) else 0

        inv = scan_for_audit(root, prof, sib, use_cache=not a.refresh_code_graph)
        res = run_shape_check(inv, max_mismatches=a.limit or 100, root=root, prof=prof, sib=sib)
        record_session_query(root, kind="shape-check", targets=[])
        if a.format == "json":
            _dump({"routedTo": "shape-check", **res})
        else:
            print("> **[cotouch auto → `shape-check`]** Working tree is clean; running Day-1 full-stack contract audit.\n")
            print(res["markdown"])
        if a.strict:
            high_issues = (res.get("summary") or {}).get("highMismatches", 0) + (res.get("summary") or {}).get("orphanFrontendCalls", 0)
            return 1 if high_issues > 0 else 0
        return 0

    # 2. Concrete file / Class#method / route / table / symbol -> `brief` (falling back to `locate` if unresolved)
    if _looks_like_brief_target(root, targets):
        cg = _get_code_graph(root, gdir, prof, sib, refresh=a.refresh_code_graph, target_hints=targets)
        res = build_brief(root, prof, gdir, sib, targets=targets, cg=cg)
        if res.get("matchedNodes") or res.get("resolvedFiles") or res.get("mustCheckTouchpoints"):
            record_session_query(root, kind="brief", targets=targets + list(res.get("resolvedFiles") or []))
            if a.format == "json":
                _dump({"routedTo": "brief", **res})
            else:
                print(f"> **[cotouch auto → `brief`]** Pre-edit blast radius for `{', '.join(targets)}`.\n")
                print(res["markdown"])
            return 0
        # Unresolved single token -> fall through cleanly to `locate`!

    # 3. Natural language, Chinese concepts, error codes, or unresolved query -> `locate`
    q_text = " ".join(targets).strip()
    cg = _get_code_graph(root, gdir, prof, sib, refresh=a.refresh_code_graph)
    res = run_locate(root, prof, gdir, sib, q_text, cg=cg, limit=a.limit or 8)
    seed_files = [m["file"] for m in (res.get("seedMatches") or []) if m.get("file")]
    record_session_query(root, kind="locate", targets=seed_files)
    if a.format == "json":
        _dump({"routedTo": "locate", **res})
    else:
        print(f'> **[cotouch auto → `locate`]** Locating entrypoints & graph impact for `"{q_text}"`.\n')
        print(res["markdown"])
    return 0


def cmd_eval(a: argparse.Namespace) -> int:
    from .eval import run_eval
    root, gdir, prof, sib = _ctx(a, required=False)
    res = run_eval(
        root, prof, gdir, sib,
        since=a.since or None, until=a.until or None,
        split_at=a.split_at, min_files=a.min_files, max_files=a.max_files,
        max_commits=a.max_commits, depth=a.depth, scope=a.scope or None,
        include_sql=a.include_sql,
        learn_rules=bool(getattr(a, "learn_rules", False)),
        apply_rules=bool(getattr(a, "apply_rules", False)),
        max_fp_rate=float(getattr(a, "max_fp_rate", 0.02)),
        min_support=int(getattr(a, "min_support", 2)),
    )
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    _dump(res)
    return 0 if res.get("ok") else 1


def cmd_doctor(a: argparse.Namespace) -> int:
    from .assist import run_doctor
    root = Path(a.root).resolve()
    gdir = _resolve_graph_dir(root, a.graph_dir)
    _dump(run_doctor(root, gdir, _merged_repo_specs(a), discover_peers=bool(getattr(a, "discover_peers", False))))
    return 0


def cmd_draft(a: argparse.Namespace) -> int:
    from .assist import draft_nodes
    root, gdir, prof, sib = _ctx(a, required=False)
    out_dir = Path(a.out_dir).resolve() if a.out_dir else None
    _dump(draft_nodes(root, prof, gdir, sib, out_dir=out_dir, write_to_graph=a.write, max_nodes=a.max_nodes))
    return 0


def cmd_fix_anchors(a: argparse.Namespace) -> int:
    from .assist import fix_anchors
    root, gdir, prof, sib = _ctx(a)
    _dump(fix_anchors(root, prof, gdir, sib, since_ref=a.since_ref, apply=a.apply,
                      include_inferred=a.include_inferred, advise_density=a.advise_density))
    return 0


def cmd_export(a: argparse.Namespace) -> int:
    from .check_diff import run_check_diff
    from .export_html import export_html
    root, gdir, prof, sib = _ctx(a, required=False)
    focus_list = list(getattr(a, "focus", None) or [])
    use_diff = bool(getattr(a, "diff", False))
    has_md = gdir.is_dir() and any(p.name != "README.md" for p in gdir.rglob("*.md")) and not focus_list and not use_diff
    if has_md:
        cg = None
    elif use_diff:
        cg = build_code_graph_payload(scan(root, prof, sib))
    else:
        cg = _get_code_graph(root, gdir, prof, sib)
    diff_rep = run_check_diff(root, prof, gdir, cg) if (use_diff and cg is not None) else None
    if a.out:
        out_p = Path(a.out)
    elif gdir.is_dir() and not focus_list and not use_diff:
        out_p = gdir / "_meta/graph.html"
    else:
        out_p = root / "cotouch.html"
    _dump(export_html(gdir, prof, out_p, code_graph=cg, root=root, focus_targets=focus_list, diff_report=diff_rep))
    return 0


def cmd_fingerprint(a: argparse.Namespace) -> int:
    from .watermark import compute_fingerprints
    root, _, prof, sib = _ctx(a)
    fps = compute_fingerprints(root, prof, sib=sib)
    if not a.verbose:
        fps.pop("gateFileDigests")
    _dump(fps)
    return 0


def cmd_vendor(a: argparse.Namespace) -> int:
    src = Path(__file__).resolve().parent
    dest = Path(a.dest).resolve()
    pkg = dest / "cotouch"
    pkg.mkdir(parents=True, exist_ok=True)
    keep = {p.name for p in src.iterdir() if p.suffix in (".py", ".html", ".json")}
    for p in pkg.iterdir():
        if p.is_file() and p.suffix in (".py", ".html", ".json") and p.name not in keep:
            p.unlink()
    for name in sorted(keep):
        shutil.copyfile(src / name, pkg / name)
    shutil.rmtree(pkg / "__pycache__", ignore_errors=True)
    manifest = {"engine": ENGINE_NAME, "version": __version__,
                "files": {f"cotouch/{n}": file_digest(pkg / n) for n in sorted(keep)}}
    (dest / "VENDORED.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    (dest / "README.md").write_text(
        f"# Vendored `{ENGINE_NAME}` engine v{__version__}\n\nDo NOT edit these files. They are pinned by the gate fingerprint "
        "(`gateFingerprint` in graph-state.json).\nUpgrade: `python <skill>/scripts/cotouch_cli.py vendor --dest <this dir>` "
        "then `sync --advance-watermark --repin-gate \"<approval + reason>\"`.\n", encoding="utf-8", newline="\n")
    _dump({"ok": True, "vendoredTo": str(dest), "version": __version__, "files": len(keep)})
    return 0


def cmd_route_map(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .audit import build_route_map, scan_for_audit
    root, _, prof, sib = _ctx(a, required=False)
    inv = scan_for_audit(root, prof, sib, use_cache=not a.no_cache, only_repos=a.only_repo)
    res = build_route_map(
        inv,
        filter_query=a.filter or "",
        include_unused=not a.matched_only,
        max_rows=a.limit,
        only_repos=a.only_repo,
        exclude_prefixes=a.exclude,
        respect_monitored_prefixes=not a.all_unmonitored,
        root=root,
        prof=prof,
        sib=sib,
    )
    record_session_query(root, kind="route-map")
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    return 0


def cmd_shape_check(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .audit import run_shape_check, scan_for_audit
    root, gdir, prof, sib = _ctx(a, required=False)
    inv = scan_for_audit(root, prof, sib, use_cache=not a.no_cache, only_repos=a.only_repo)
    res = run_shape_check(
        inv,
        filter_query=a.filter or "",
        max_mismatches=a.limit,
        only_repos=a.only_repo,
        exclude_prefixes=a.exclude,
        include_ui_heuristics=a.include_ui_heuristics,
        respect_monitored_prefixes=not a.all_unmonitored,
        root=root,
        prof=prof,
        sib=sib,
        since_watermark=bool(getattr(a, "since_watermark", False)),
        graph_dir=gdir,
    )
    record_session_query(root, kind="shape-check")
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    if a.strict and res["summary"]["highCount"] > 0:
        return 1
    return 0


def cmd_api_impact(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .audit import run_api_impact
    root, _, prof, sib = _ctx(a, required=False)
    inv = scan(root, prof, sib, use_cache=not a.no_cache)
    res = run_api_impact(inv, target=a.target)
    record_session_query(root, kind="api-impact", targets=[a.target])
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    return 0 if res.get("ok") else 1


def cmd_trace(a: argparse.Namespace) -> int:
    from .agent_hooks import record_session_query
    from .audit import run_trace
    root, _, prof, sib = _ctx(a, required=False)
    inv = scan(root, prof, sib, use_cache=not a.no_cache)
    res = run_trace(inv, source=a.source, target=a.target, root=root, max_depth=a.max_depth, max_paths=a.max_paths)
    record_session_query(root, kind="trace", targets=[a.source, a.target])
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    return 0


def cmd_mesh(a: argparse.Namespace) -> int:
    from .audit import run_mesh_impact, run_mesh_status, run_mesh_sync
    root = Path(a.root).resolve()
    raw_reg = a.registry or getattr(a, "mesh_registry", "") or ""
    reg_path = Path(raw_reg).resolve() if raw_reg else (root / ".cotouch" / "contract-registry.json")
    action = a.action
    if action == "sync":
        specs = list(a.repos or []) + list(a.peer or [])
        res = run_mesh_sync(
            root,
            specs,
            out_path=reg_path,
            auto_discover=a.auto,
            openapi_paths=list(a.openapi or []),
            actuator_paths=list(a.actuator or []),
        )
        _dump({k: v for k, v in res.items() if k not in ("crossRepoHttpLinks", "orphanFrontendCalls")} if a.format != "json" else res)
        return 0 if res.get("ok") else 1
    if action == "status":
        res = run_mesh_status(reg_path)
        _dump(res)
        return 0 if res.get("ok") else 1
    if action == "routes":
        if not reg_path.is_file():
            _dump({"ok": False, "error": f"REGISTRY_NOT_FOUND: {reg_path} (run `cotouch mesh sync` first)"})
            return 1
        try:
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            _dump({"ok": False, "error": f"REGISTRY_INVALID: {reg_path} ({exc})"})
            return 1
        if not isinstance(reg, dict):
            _dump({"ok": False, "error": f"REGISTRY_INVALID: {reg_path} (root must be JSON object)"})
            return 1
        links = reg.get("crossRepoHttpLinks") or []
        if a.target:
            ql = a.target.lower()
            links = [h for h in links if ql in json.dumps(h, ensure_ascii=False).lower()]
        if a.format == "json":
            _dump({"ok": True, "summary": reg.get("summary", {}), "crossRepoHttpLinks": links, "orphanFrontendCalls": reg.get("orphanFrontendCalls", [])})
        else:
            lines = [f"## Multi-Repo Contract Mesh Routes (`{len(links)}` cross-repo HTTP links)", ""]
            for h in links[:150]:
                rw = f" [via `{h['viaRewrite']}`]" if h.get("viaRewrite") else ""
                lines.append(f"- `{h['fromRepo']}:{h['fromFile']}` (`{h['rawUrl']}`){rw} -> `{h['toRepo']}:{h['toEndpoint']}` (`{h['toHandler']}`)")
            sys.stdout.write("\n".join(lines) + "\n")
        return 0
    if action == "impact":
        res = run_mesh_impact(reg_path, target=a.target or "")
        if a.format == "json":
            _dump({k: v for k, v in res.items() if k != "markdown"})
        else:
            sys.stdout.write(res.get("markdown", json.dumps(res, ensure_ascii=False)) + "\n")
        return 0 if res.get("ok") else 1
    return 1


def cmd_flag(a: argparse.Namespace) -> int:
    from .hygiene import add_flag
    root, gdir, _, _ = _ctx(a, required=False)
    res = add_flag(root, gdir, kind=a.kind, target=a.target, note=a.note, author=a.author or "")
    _dump(res)
    return 0 if res.get("ok") else 1


def cmd_flags(a: argparse.Namespace) -> int:
    from .hygiene import list_flags, resolve_flag
    root, gdir, _, _ = _ctx(a, required=False)
    if a.resolve:
        res = resolve_flag(root, gdir, flag_id=a.resolve, resolution=a.resolution or "")
    else:
        res = list_flags(root, gdir, include_resolved=a.all)
    _dump(res)
    return 0 if res.get("ok") else 1


def cmd_prune(a: argparse.Namespace) -> int:
    from .hygiene import run_prune_audit
    root, gdir, prof, sib = _ctx(a, required=False)
    res = run_prune_audit(
        root, prof, gdir,
        retire_target=a.retire or "",
        sib_map=sib,
        prune_learned_rules=bool(getattr(a, "prune_learned_rules", False)),
    )
    if not res.get("ok"):
        _dump(res)
        return 1
    if a.format == "json":
        _dump({k: v for k, v in res.items() if k != "markdown"})
    else:
        sys.stdout.write(res["markdown"] + "\n")
    return 0


def cmd_mcp(a: argparse.Namespace) -> int:
    from .mcp_server import serve_stdio
    return serve_stdio(
        default_root=a.root,
        default_graph_dir=a.graph_dir,
        default_peers=_merged_repo_specs(a),
    )


def cmd_demo(a: argparse.Namespace) -> int:
    from .demo import run_demo
    return run_demo(keep=a.keep)


def build_parser() -> argparse.ArgumentParser:
    epilog = (
        "New here? Run `cotouch demo` first (10 s, touches none of your files).\n\n"
        "Recommended Workflow (Zero-Setup — works on any repo, 0 LLM tokens):\n"
        "  Start Once per Repo (Cold-Start Warm-Up + Auto-Hooks + Always-On IDE Rules):\n"
        "    setup          1-command activation for Claude/Cursor/Codex/Antigravity/Windsurf/Copilot + Git\n\n"
        "  Zero-Memorization Shortcut (Auto-Routes Anything):\n"
        "    auto [target]  Dirty tree -> check-diff | Clean tree -> shape-check | Symbol/Route -> brief | Prose -> locate\n\n"
        "  Daily Core 3 (Called Automatically by AI Agents & Hooks):\n"
        "    1. locate      Find code seeds + impact from natural language / error codes\n"
        "    2. brief       Pre-edit blast radius (files, Class#method, POST /api/..., tables, stores)\n"
        "    3. check-diff  Post-edit omission detector on git diff (--strict for CI)\n\n"
        "  Day-1 Audit & Multi-Repo Tools:\n"
        "    shape-check | route-map | api-impact | trace | search | query | mesh | export | doctor | mcp | hook\n\n"
        "  Optional Level-1/2 Contract Vault (only if you maintain docs/cotouch/):\n"
        "    init | draft | verify | sync | fix-anchors | flag | flags | prune | triage | scan | vendor"
    )
    p = argparse.ArgumentParser(
        prog="cotouch",
        description=f"{ENGINE_NAME} engine v{__version__} — Zero-LLM-token cross-layer code impact & omission guardrail",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--root", default=".")
        sp.add_argument("--graph-dir", default="docs/cotouch")
        sp.add_argument("--repo", action="append", default=[], help="override sibling: alias=path[:readonly] (or bare path)")
        sp.add_argument("--peer", action="append", default=[], help="explicit sibling frontend/backend repo path for separated multi-repo workspaces")
        sp.add_argument("--discover-peers", action="store_true", help="opt in to discovering complementary sibling repos in parent directory (default is strict root-only scope)")
        sp.add_argument("--openapi", action="append", default=[], help="optional OpenAPI/Swagger JSON snapshot to enrich routes & response schemas")
        sp.add_argument("--actuator", action="append", default=[], help="optional Spring Boot Actuator /actuator/mappings JSON snapshot")
        sp.add_argument("--mesh-registry", default="", help="optional path to contract-registry.json from `cotouch mesh sync`")

    s = sub.add_parser(
        "demo",
        help="10-second guided demo: watch cotouch catch an AI omission in a throwaway project (touches none of your files)",
    )
    s.add_argument("--keep", action="store_true", help="keep the generated temporary demo project so you can try editing it in your IDE")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("scan", help="inventory + code graph + hotspots (summary to stdout)")
    common(s)
    s.add_argument("--out", default="")
    s.add_argument("--write-code-graph", action="store_true")
    s.add_argument("--no-cache", action="store_true", help="bypass incremental scan cache")
    s.add_argument("--quiet", action="store_true", help="suppress stdout summary (used by post-commit/post-checkout cache refresh)")
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("doctor", help="Mode 0 readiness check: assess codebase coupling and whether a graph is worth building")
    common(s)
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("init", help="scaffold graph dir, default/preset profile, ledger, .gitignore")
    common(s)
    s.add_argument("--preset", default="", help="stack preset: auto | spring-mybatis-vue | spring-mybatis | fastapi | nestjs | nextjs | vue | react | go | generic")
    s.add_argument("--dry-run", action="store_true", help="preview files and .gitignore lines without writing")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("draft", help="auto-draft capability and shared-table lineage Markdown skeletons from code graph")
    common(s)
    s.add_argument("--out-dir", default="", help="directory to write draft Markdown skeletons into")
    s.add_argument("--write", action="store_true", help="write non-existing draft nodes directly into graphDir (never overwrites)")
    s.add_argument("--max-nodes", type=int, default=25)
    s.set_defaults(fn=cmd_draft)

    s = sub.add_parser("verify", help="structural + coverage gate")
    common(s)
    s.add_argument("--stage", choices=["scaffold", "authoring", "strict"])
    s.add_argument("--strict-100", action="store_true")
    s.add_argument("--batch", type=int, default=None, help="legacy: 1=scaffold, 2-5=authoring, 6=strict")
    s.add_argument("--check-watermark", action="store_true")
    s.add_argument("--allow-missing-siblings", action="store_true")
    s.add_argument("--no-cache", action="store_true", help="bypass incremental scan cache")
    s.add_argument("--report", default="")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("fix-anchors", help="detect Git renames & fuzzy matches for broken anchors/wikilinks (+ density slimming advice)")
    common(s)
    s.add_argument("--since-ref", default="", help="base git ref for rename detection (defaults to watermark baseCommitSha)")
    s.add_argument("--apply", action="store_true", help="apply deterministic git-rename repairs in place")
    s.add_argument("--include-inferred", action="store_true", help="with --apply, also apply high-confidence fuzzy repairs")
    s.add_argument("--advise-density", action="store_true", help="report removable scalar @be-db:table.col anchors on dense nodes")
    s.set_defaults(fn=cmd_fix_anchors)

    s = sub.add_parser("sync", help="watermark status / guarded advance")
    common(s)
    s.add_argument("--status", action="store_true")
    s.add_argument("--require-aligned", action="store_true")
    s.add_argument("--advance-watermark", action="store_true")
    s.add_argument("--ack", action="append", default=[], help="<node>=<reason> for an impacted node left unchanged")
    s.add_argument("--repin-gate", default=None, help="explicit, user-approved reason for a gate/engine change")
    s.set_defaults(fn=cmd_sync)

    s = sub.add_parser("query", help="doc graph + code graph + table writers + field lineage lookup")
    common(s)
    s.add_argument("--impact", "--symbol", dest="impact", default="")
    s.add_argument("--writers", default="", help="export all write/bypass/job channels mutating a table or entity (for TLA+)")
    s.add_argument("--field", default="", help="trace field lineage across DB column, DO/Entity, VO/DTO, Convert, XML, and docs")
    s.add_argument("--rule", default="", help="search structured truth rule rows (RULE-* ID, decision ref, statement, or anchor)")
    s.add_argument("--path", nargs=2, metavar=("START", "END"))
    s.add_argument("--god-nodes", action="store_true")
    s.add_argument("--drifts", action="store_true")
    s.add_argument("--tla", action="store_true")
    s.add_argument("--depth", type=int, default=2)
    s.add_argument("--refresh-code-graph", action="store_true")
    s.add_argument("--no-code-graph", action="store_true")
    s.set_defaults(fn=cmd_query)

    s = sub.add_parser("triage", help="T0/T1/T2 risk tier of current (or given) changes")
    common(s)
    s.add_argument("--files", nargs="*")
    s.set_defaults(fn=cmd_triage)

    s = sub.add_parser("brief", help="one-shot Markdown/JSON guardrail briefing (coupled touchpoints, writers, rules & radar)")
    common(s)
    s.add_argument("targets", nargs="*", help="symbols, files, tables, or stores to brief on")
    s.add_argument("--diff", action="store_true", help="auto-populate targets from git working tree / watermark diff")
    s.add_argument("--depth", type=int, default=2)
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.add_argument("--refresh-code-graph", action="store_true")
    s.set_defaults(fn=cmd_brief)

    s = sub.add_parser("check-diff", help="post-edit cross-layer omission check on git diff (DDL/Entity/XML/Enum/Bypass/Store)")
    common(s)
    s.add_argument("--base", default="", help="optional git base ref (e.g. origin/main or HEAD~1)")
    s.add_argument("--staged", action="store_true", help="inspect staged index changes only (for pre-commit)")
    s.add_argument("--format", choices=["markdown", "json", "compact"], default="markdown")
    s.add_argument("--strict", action="store_true", help="exit 1 when deterministic HIGH cross-layer contract errors are found")
    s.add_argument("--fail-on", choices=["none", "high", "medium"], default="", help="exit 1 threshold: high (same as --strict) or medium (also fail on co-change reminders)")
    s.add_argument("--refresh-code-graph", action="store_true")
    s.set_defaults(fn=cmd_check_diff)

    s = sub.add_parser("auto", help="single zero-memorization entry: auto-routes to check-diff (dirty tree), shape-check (clean tree), brief (file/symbol/route), or locate (natural language)")
    common(s)
    s.add_argument("targets", nargs="*", help="optional file, Class#method, HTTP route, table, error code, or natural-language query")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.add_argument("--strict", action="store_true", help="exit 1 on deterministic HIGH breaks when routing to check-diff or shape-check")
    s.add_argument("--limit", type=int, default=0, help="optional result limit override")
    s.add_argument("--refresh-code-graph", action="store_true")
    s.set_defaults(fn=cmd_auto)

    s = sub.add_parser("hook", help="zero-turn PreToolUse / PostToolUse / Stop / SessionStart agent hook adapter (0 output when clean)")
    common(s)
    s.add_argument("phase", choices=["pre-search", "pre-edit", "post-edit", "stop", "session-start"])
    s.add_argument("--file", default="", help="explicit file path (otherwise parsed from hook JSON on stdin)")
    s.add_argument("--no-dedup", action="store_true", help="bypass per-session file deduplication (or compact-only filter on session-start)")
    s.add_argument("--include-medium", action="store_true", help="also surface medium checkpoints in post-edit")
    s.add_argument("--strict", action="store_true", help="enforce hard PreToolUse deny (pre-search / HOLD pre-edit) or Stop block on HIGH breaks")
    s.set_defaults(fn=cmd_hook)

    s = sub.add_parser("install-hooks", aliases=["setup"], help="one-command cold-start activation: hooks, 6-platform always-on rules, MCP, Git hooks & cache warm-up receipt")
    s.add_argument("--root", default=".")
    s.add_argument(
        "--target",
        choices=["auto", "all", "claude", "cursor", "codex", "agents", "antigravity", "gemini", "windsurf", "trae", "copilot", "mcp", "git"],
        default="auto",
    )
    s.add_argument("--peer", action="append", default=[], help="explicit sibling frontend/backend repo path to bind into hooks & MCP")
    s.add_argument("--repo", action="append", default=[], help="explicit sibling alias=path spec to bind into hooks & MCP")
    s.add_argument("--discover-peers", action="store_true", help="opt in to discovering complementary sibling repos in parent directory and persisting explicit --peer flags")
    s.add_argument("--strict", action="store_true", help="enable graph-first pre-search deny, HOLD pre-edit deny, and strict Stop gate in Claude hooks")
    s.add_argument("--no-rules", action="store_true", help="skip writing always-on IDE rule files (.cursor/rules, AGENTS.md, CLAUDE.md, etc.)")
    s.add_argument("--no-skills", action="store_true", help="skip installing bundled SKILL.md files into IDE skills directories (.claude/skills, .cursor/skills, etc.)")
    s.add_argument("--no-warmup", action="store_true", help="skip initial cold-start scan & SQLite FTS5 cache warm-up")
    s.add_argument("--uninstall", action="store_true", help="cleanly remove cotouch-managed hooks, always-on rules, and MCP entries")
    s.add_argument("--format", choices=["text", "json"], default="text", help="output activation receipt text (default) or full JSON")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_install_hooks)

    s = sub.add_parser("eval", help="historical co-change replay benchmark (anti-leakage split) + governance telemetry")
    common(s)
    s.add_argument("--since", default="", help="git --since filter (e.g. 2026-11-01)")
    s.add_argument("--until", default="", help="git --until filter")
    s.add_argument("--split-at", default="auto", help="temporal split: auto (graph birth commit) | <ref/ISO> | none")
    s.add_argument("--min-files", type=int, default=2)
    s.add_argument("--max-files", type=int, default=25)
    s.add_argument("--max-commits", type=int, default=500)
    s.add_argument("--depth", type=int, default=2)
    s.add_argument("--scope", action="append", default=[], help="optional glob(s) narrowing evaluated paths")
    s.add_argument("--include-sql", action="store_true", help="include .sql migration files in co-change sets")
    s.add_argument("--learn-rules", action="store_true", help="mine historical follow-up omissions and verify candidate rules via CEGIS replay")
    s.add_argument("--apply-rules", action="store_true", help="persist verified rules to .cotouch/learned-rules.json")
    s.add_argument("--max-fp-rate", type=float, default=0.02, help="max false-positive commit rate for CEGIS rule acceptance (default 0.02)")
    s.add_argument("--min-support", type=int, default=2, help="minimum historical omission support count for rule synthesis (default 2)")
    s.add_argument("--out", default="", help="optional JSON report output path")
    s.set_defaults(fn=cmd_eval)

    s = sub.add_parser("export-html", aliases=["export"], help="standalone 5-lane full-stack blast-radius HTML explorer (Zero-Doc & Full modes)")
    common(s)
    s.add_argument("--out", default="")
    s.add_argument("--focus", action="append", default=[], help="center blast-radius lens around specific symbol(s), Class#method, or file(s)")
    s.add_argument("--diff", action="store_true", help="highlight current git diff blast radius and check-diff alerts")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("fingerprint", help="print live fingerprints (monitored / graph / gate)")
    common(s)
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(fn=cmd_fingerprint)

    s = sub.add_parser("vendor", help="copy this engine into a project (pinned by gateFingerprint)")
    s.add_argument("--dest", required=True)
    s.set_defaults(fn=cmd_vendor)

    s = sub.add_parser("route-map", help="full-stack Frontend UI -> Gateway Rewrite -> Backend Handler -> DB Table & Bypass map + 404 orphan detector")
    common(s)
    s.add_argument("--filter", default="", help="optional substring filter (path, controller, table, or UI file)")
    s.add_argument("--only-repo", action="append", default=[], help="restrict sibling repos included in audit (comma-separated or repeatable; always keeps primary; e.g. --only-repo web)")
    s.add_argument("--exclude", action="append", default=[], help="exclude repo or path prefix/glob (comma-separated or repeatable; e.g. --exclude admin:api/mall/,crm/)")
    s.add_argument("--all-unmonitored", action="store_true", help="include sibling files outside project-profile monitoredPrefixes")
    s.add_argument("--matched-only", action="store_true", help="only show routes with matched frontend callers")
    s.add_argument("--limit", type=int, default=200, help="max routes returned (0 = unlimited; useful with --format json)")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.add_argument("--no-cache", action="store_true")
    s.set_defaults(fn=cmd_route_map)

    s = sub.add_parser("shape-check", help="Day-1 whole-repo static DTO/Schema <-> Frontend TS interface field drift & orphan contract audit (0 git diff needed)")
    common(s)
    s.add_argument("--filter", default="", help="optional substring filter")
    s.add_argument("--only-repo", action="append", default=[], help="restrict sibling repos included in audit (comma-separated or repeatable; always keeps primary; e.g. --only-repo web)")
    s.add_argument("--exclude", action="append", default=[], help="exclude repo or path prefix/glob (comma-separated or repeatable; e.g. --exclude admin:api/mall/,crm/)")
    s.add_argument("--all-unmonitored", action="store_true", help="include sibling files outside project-profile monitoredPrefixes")
    s.add_argument("--since-watermark", action="store_true", help="incremental audit scoped to sibling files modified since graph-state lastSyncedSha..HEAD (including readOnly peers)")
    s.add_argument("--include-ui-heuristics", action="store_true", help="opt in to heuristic Vue/React template receiver checks (higher ViewModel false-positive rate)")
    s.add_argument("--limit", type=int, default=100, help="max field mismatches returned (0 = unlimited)")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.add_argument("--strict", action="store_true", help="exit 1 if HIGH field mismatches or orphan FE HTTP calls are found")
    s.add_argument("--no-cache", action="store_true")
    s.set_defaults(fn=cmd_shape_check)

    s = sub.add_parser("api-impact", help="focused pre-change impact report for an API endpoint path or Controller")
    common(s)
    s.add_argument("target", help="endpoint path (e.g. 'POST /order/cancelUserOrder' or '/system/user/get') or Controller name")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.add_argument("--no-cache", action="store_true")
    s.set_defaults(fn=cmd_api_impact)

    s = sub.add_parser("trace", help="shortest cross-stack path between any two files, symbols, API routes, stores, gRPC services, or DB tables")
    common(s)
    s.add_argument("source", help="start symbol, file, API route, table, or store")
    s.add_argument("target", help="end symbol, file, API route, table, store, or bypass job")
    s.add_argument("--max-depth", type=int, default=8)
    s.add_argument("--max-paths", type=int, default=3)
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.add_argument("--no-cache", action="store_true")
    s.set_defaults(fn=cmd_trace)

    s = sub.add_parser("mesh", help="multi-repo contract mesh (Gateway + N Microservices + M Frontends -> persistent contract-registry.json)")
    common(s)
    s.add_argument("action", choices=["sync", "status", "impact", "routes"])
    s.add_argument("--repos", action="append", default=[], help="comma-separated alias=path entries (or repeatable)")
    s.add_argument("--auto", action="store_true", help="auto-discover sibling project directories under parent folder")
    s.add_argument("--registry", default="", help="path to contract-registry.json (defaults to <root>/.cotouch/contract-registry.json)")
    s.add_argument("--target", default="", help="target symbol, route, service, table, or repo for mesh impact/routes")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.set_defaults(fn=cmd_mesh)

    s = sub.add_parser("flag", help="record a lightweight working-agent gap/stale-rule/false-positive flag for later Curator review (0 blocking)")
    common(s)
    s.add_argument("--kind", choices=["gap", "stale-rule", "false-positive", "custom-factory", "bypass", "bloat", "other"], default="gap")
    s.add_argument("--target", required=True, help="file path, doc node, endpoint, or RULE-ID")
    s.add_argument("--note", required=True, help="concise factual observation for the Curator pass")
    s.add_argument("--author", default="", help="optional agent or engineer identifier")
    s.set_defaults(fn=cmd_flag)

    s = sub.add_parser("flags", help="list open working-agent flags or resolve one during a Curator pass")
    common(s)
    s.add_argument("--all", action="store_true", help="include resolved flags")
    s.add_argument("--resolve", default="", help="flag ID (e.g. FLG-20261211-001) to mark resolved")
    s.add_argument("--resolution", default="", help="short explanation of how the Curator resolved the flag")
    s.set_defaults(fn=cmd_flags)

    s = sub.add_parser("prune", help="read-only Knowledge Factory hygiene, TTL, anti-hoarding, and safe node-retirement advisor")
    common(s)
    s.add_argument("--retire", default="", help="optional doc node path (e.g. flows/legacy.md) to compute safe deletion/migration plan")
    s.add_argument("--prune-learned-rules", action="store_true", help="remove dampened/inactive or dead-glob rules from .cotouch/learned-rules.json")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.set_defaults(fn=cmd_prune)

    s = sub.add_parser("locate", help="natural-language / business-intent locator: FTS5 BM25 seed discovery + deterministic graph impact (Zero-Doc)")
    common(s)
    s.add_argument("query", nargs="+", help="natural-language task, Chinese/English concept, error code, or route keywords")
    s.add_argument("--limit", type=int, default=8, help="max candidate code/config/sql seed matches (default 8)")
    s.add_argument("--no-code-graph", action="store_true", help="skip graph neighborhood enrichment (BM25 ranking only)")
    s.add_argument("--refresh-code-graph", action="store_true")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.set_defaults(fn=cmd_locate)

    s = sub.add_parser("search", help="Agentic bounded FTS5 lexical + optional 1-round statistical bridge-term search over code, config, SQL, docs & commits")
    common(s)
    s.add_argument("query", nargs="*", help="optional free-text search query (English/Chinese/code symbols)")
    s.add_argument("--terms", action="append", default=[], help="explicit bridge terms or exact identifiers (repeatable or comma-separated)")
    s.add_argument("--exclude", action="append", default=[], help="already-inspected file paths to exclude from results (repeatable or comma-separated)")
    s.add_argument("--kind", action="append", default=[], help="restrict document kinds: code, config, sql, doc, commit (repeatable or comma-separated)")
    s.add_argument("--expand-bridges", action="store_true", help="run 1 local statistical bridge-term expansion round over top hits")
    s.add_argument("--limit", type=int, default=15, help="max hits returned (default 15)")
    s.add_argument("--format", choices=["markdown", "json"], default="markdown")
    s.set_defaults(fn=cmd_search)

    s = sub.add_parser("mcp", help="run opt-in 10-tool MCP server over stdio (brief, locate, search, route_map, shape_check, api_impact, trace, writers, check_diff, verify)")
    common(s)
    s.set_defaults(fn=cmd_mcp)
    return p


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except ProfileError as ex:
        print(json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
