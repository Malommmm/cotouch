"""Shared runtime context, profile resolution, and cached code-graph loader for CLI, MCP, hooks, and demo."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .adaptive import learn_repo_edge_weights
from .assist import _discover_candidate_siblings
from .audit import discover_and_apply_mesh_registry
from .cache import try_load_local_code_graph
from .common import git_head
from .evo import load_or_build_evo_index
from .profile import load_profile, siblings
from .scan import build_code_graph_payload, load_code_graph, scan, write_code_graph
from .store import load_adaptive_weights, save_adaptive_weights


def _resolve_graph_dir(root: Path, raw_graph_dir: str) -> Path:
    gdir_arg = Path(raw_graph_dir)
    gdir = gdir_arg if gdir_arg.is_absolute() else (root / gdir_arg)
    return gdir.resolve()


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


def _adaptive_cache_key(head_sha: str, sib_map: dict[str, dict[str, Any]] | None) -> str:
    if not head_sha or not sib_map:
        return head_sha
    sib_parts: list[str] = []
    for alias, scfg in sorted(sib_map.items()):
        if not isinstance(scfg, dict) or not scfg.get("available"):
            continue
        abs_p = scfg.get("abs")
        s_sha = ""
        if abs_p is not None:
            s_sha, _ = git_head(Path(abs_p))
        sib_parts.append(f"{alias}={s_sha or 'nogit'}")
    if not sib_parts:
        return head_sha
    sib_digest = hashlib.sha1("|".join(sib_parts).encode("utf-8")).hexdigest()[:12]
    return f"{head_sha}|sib:{sib_digest}"


def _attach_adaptive_edge_weights(
    root: Path,
    cg: dict[str, Any] | None,
    *,
    force_retrain: bool = False,
    sib_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(cg, dict):
        return cg
    head_sha, _ = git_head(root)
    cache_key = _adaptive_cache_key(head_sha, sib_map)
    if cg.get("localSubgraph"):
        if cache_key:
            cached_w = load_adaptive_weights(root, cache_key)
            if cached_w and cached_w.get("calibrated") and isinstance(cached_w.get("weights"), dict):
                cg["learnedEdgeWeights"] = dict(cached_w["weights"])
        return cg
    cached_w = None if (force_retrain or not cache_key) else load_adaptive_weights(root, cache_key)
    if cached_w is not None:
        if cached_w.get("calibrated") and isinstance(cached_w.get("weights"), dict):
            cg["learnedEdgeWeights"] = dict(cached_w["weights"])
        return cg
    if not head_sha:
        return cg
    evo_idx = load_or_build_evo_index(root, need_commits=True)
    learned = learn_repo_edge_weights(cg, evo_idx, sib_map=sib_map, root=root)
    if learned.get("calibrated") or cache_key:
        save_adaptive_weights(root, cache_key, learned)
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
        return _attach_adaptive_edge_weights(root, cg, force_retrain=refresh, sib_map=sib) or cg
    if not refresh and target_hints and not ((gdir / "_meta/project-profile.json").is_file() or gdir.is_dir()):
        local_cg = try_load_local_code_graph(root, prof, sib, target_hints)
        if local_cg is not None:
            return _attach_adaptive_edge_weights(root, local_cg, force_retrain=False, sib_map=sib) or local_cg
    inv = scan(root, prof, sib)
    if (gdir / "_meta/project-profile.json").is_file() or gdir.is_dir():
        write_code_graph(gdir, inv)
        cg_out = load_code_graph(gdir) or build_code_graph_payload(inv)
        return _attach_adaptive_edge_weights(root, cg_out, force_retrain=refresh, sib_map=sib) or cg_out
    cg_out = build_code_graph_payload(inv)
    return _attach_adaptive_edge_weights(root, cg_out, force_retrain=refresh, sib_map=sib) or cg_out


def _verify_out(res: dict[str, Any], report: str | None) -> dict[str, Any]:
    if report:
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        Path(report).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"ok": res["ok"], "stage": res["stage"], "degraded": res["degraded"], "stats": res["stats"],
            "errorCount": len(res["errors"]), "sampleErrors": res["errors"][:30],
            "warningCount": len(res["warnings"]), "sampleWarnings": res["warnings"][:15],
            **({"fullReport": report} if report else {"hint": "pass --report <file> for the complete error list"} if len(res["errors"]) > 30 else {})}
