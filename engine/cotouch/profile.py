"""Project profile (`<graphDir>/_meta/project-profile.json`): the only place project facts live."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from . import PROFILE_SCHEMA_VERSION

_PEER_ALIAS_SPEC_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]{0,31})=(.+)$")

PROFILE_REL = "_meta/project-profile.json"

DEFAULT_RADAR = [{"id": n, "name": ""} for n in ("①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩")]

DEFAULT_PROFILE: dict[str, Any] = {
    "schemaVersion": PROFILE_SCHEMA_VERSION,
    "projectName": "",
    "graphDir": "docs/cotouch",
    # Vendored engine directory (relative to root). Its *.py/*.html/*.json files are part of
    # the gate fingerprint, together with `gateFiles` (wrappers, native test gates).
    "engineDir": None,
    "gateFiles": [],
    # Watermark scope (fingerprint spec v1). Gate files / graph dir must NOT be listed here.
    "monitoredDirs": [],
    "monitoredFiles": [],
    "monitoredExtensions": [".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql",
                            ".yaml", ".yml", ".json", ".md", ".docx", ".properties", ".prisma"],
    "exemptPrefixes": [],
    "watermarkMode": "strict-tree",
    "structuralExtensions": [".sql", ".prisma", ".tla", ".bpmn", ".docx"],
    # Sibling repos: alias -> {path, readOnly, optional, srcBase, monitoredPrefixes, routes}
    "siblingRepos": {},
    # Anchor prefix family -> sibling alias (e.g. `@web-vue:` resolves inside sibling `web`).
    "anchorRepos": {"web": "web", "adm": "admin"},
    "requireSiblings": True,
    "frontendUrlStripPrefixes": [],
    "frontendRoutes": {},
    "radar": DEFAULT_RADAR,
    "radarNodePrefixes": ["lineage/"],
    "portPathMarkers": ["/api/", ".api."],
    "tla": {"dirs": [], "invariantPrefix": "Inv_", "excludeNameContains": ["_TTrace_"], "stateIndex": None},
    "slugExpansions": {},
    "database": {"docFiles": [], "migrationDirs": [], "extraTables": {}},
    "docxBases": [],
    "forbiddenApiPatterns": ["/*", "/**"],
    "customAnchors": {},
    "endpointScan": {"include": ["**"], "exclude": []},
    "auditPolicies": {},
    "coupledTriplets": [],
    "portTripletCoverage": [],
    "stateArchetypes": None,          # None -> engine defaults; dict name -> regex overrides
    "hotspotExclude": [],
    "coverage": [],
    "suppressions": [],
    "ledger": "ledgers/pending-and-drift-ledger.md",
    "ambiguousIdPattern": "AMB-[0-9]{3,}",
    "ruleIdPattern": "RULE-[A-Z0-9][A-Z0-9_-]{2,}",
    "requireStructuredRules": False,
    "rejectWeakAcks": False,
    "enforceReviewDates": False,
    "maxNodeLinesWarn": 250,
    "anchorDensityWarn": 1.0,
    "pathExcludePrefixes": ["ledgers/"],
    "exportHtmlOnAdvance": True,
    "eval": {
        "include": [],
        "exclude": [],
        "extensions": [".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml"],
        "broadNodePrefixes": ["capabilities/", "ledgers/"],
    },
    "triage": {
        "t0Globs": ["**/src/test/**", "**/*.spec.ts", "**/*.test.ts", "**/i18n/**", "**/locales/**"],
        "t0Except": [],
        "t2Globs": ["**/db/migration/**", "**/*.bpmn20.xml", "**/*.bpmn", "**/*.docx", "docs/contracts/**"],
        "t2WhenNodeHasTla": True,
        "t2WhenStateHotspot": True,
        "t2WhenSiblingChanged": True,
    },
}


class ProfileError(Exception):
    pass


def _merge(base: Any, over: Any) -> Any:
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = _merge(base.get(k), v) if k in base else v
        return out
    return copy.deepcopy(over)


def profile_path(graph_dir: Path) -> Path:
    return graph_dir / PROFILE_REL


def load_profile(root: Path, graph_dir: Path, repo_args: list[str] | None = None, required: bool = True) -> dict[str, Any]:
    path = profile_path(graph_dir)
    if not path.is_file():
        if required:
            raise ProfileError(
                f"PROFILE_MISSING: {path.as_posix()} not found. Run `init` (Mode A) or create it from "
                "references/profile-reference.md. The engine never falls back to project-specific defaults."
            )
        raw: dict[str, Any] = {}
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schemaVersion", PROFILE_SCHEMA_VERSION) > PROFILE_SCHEMA_VERSION:
        raise ProfileError(f"PROFILE_TOO_NEW: schemaVersion {raw['schemaVersion']} > engine {PROFILE_SCHEMA_VERSION}")
    prof = _merge(copy.deepcopy(DEFAULT_PROFILE), raw)
    prof["_graphDirAbs"] = graph_dir
    for spec in repo_args or []:
        raw_spec = spec.strip()
        ro_plain = raw_spec.endswith(":readonly")
        rw_plain = raw_spec.endswith(":rw")
        path_plain = raw_spec[: -len(":readonly")] if ro_plain else (raw_spec[: -len(":rw")] if rw_plain else raw_spec)
        bare_cand = Path(path_plain)
        bare_abs = bare_cand if bare_cand.is_absolute() else (root / bare_cand).resolve()
        m_alias = None if bare_abs.is_dir() else _PEER_ALIAS_SPEC_RE.match(raw_spec)
        if not m_alias:
            nl_c = bare_abs.name.lower()
            is_be_peer = any((bare_abs / f).is_file() for f in ("pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "pyproject.toml", "manage.py"))
            clean_slug = re.sub(r"[^a-z0-9_]", "_", nl_c).strip("_")[:18] or "peer"
            base_al = "backend" if is_be_peer else ("admin" if "admin" in nl_c else ("web" if any(x in nl_c for x in ("web", "ui", "fe", "frontend")) else clean_slug))
            alias = base_al
            idx_a = 2
            while alias in prof["siblingRepos"] and prof["siblingRepos"][alias].get("path") != path_plain:
                alias = f"{base_al}{idx_a}"
                idx_a += 1
            src_b = "" if (is_be_peer or (bare_abs / "pages.json").is_file()) else ("src" if (bare_abs / "src").is_dir() else "")
            prof["siblingRepos"][alias] = {"path": path_plain, "readOnly": ro_plain, "srcBase": src_b, "explicit": True}
            continue
        alias, rhs = m_alias.group(1), m_alias.group(2)
        ro = rhs.endswith(":readonly")
        is_rw = rhs.endswith(":rw")
        rhs = rhs[: -len(":readonly")] if ro else (rhs[: -len(":rw")] if is_rw else rhs)
        cur = prof["siblingRepos"].get(alias.strip(), {})
        p_rhs = Path(rhs)
        abs_rhs = p_rhs if p_rhs.is_absolute() else (root / p_rhs).resolve()
        is_be_rhs = any((abs_rhs / f).is_file() for f in ("pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "pyproject.toml", "manage.py"))
        default_sb = cur.get("srcBase", "" if (is_be_rhs or (abs_rhs / "pages.json").is_file()) else ("src" if (abs_rhs / "src").is_dir() else ""))
        eff_ro = True if ro else (False if is_rw else cur.get("readOnly", False))
        prof["siblingRepos"][alias.strip()] = {**cur, "path": rhs, "readOnly": eff_ro, "srcBase": default_sb, "explicit": True}
    return prof


def siblings(root: Path, prof: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for alias, cfg in prof.get("siblingRepos", {}).items():
        p = Path(cfg["path"])
        absp = p.resolve() if p.is_absolute() else (root / p).resolve()
        out[alias] = {
            "alias": alias,
            "path": cfg["path"],
            "abs": absp,
            "readOnly": bool(cfg.get("readOnly", False)),
            "optional": bool(cfg.get("optional", False)),
            "explicit": bool(cfg.get("explicit", False)),
            "srcBase": cfg.get("srcBase", ""),
            "monitoredPrefixes": cfg.get("monitoredPrefixes", []),
            "routes": cfg.get("routes"),
            "available": absp.is_dir(),
        }
    return out


def write_default_profile(root: Path, graph_dir: Path, sib: dict[str, dict[str, Any]], monitored_dirs: list[str]) -> Path:
    path = profile_path(graph_dir)
    rel_graph = graph_dir.relative_to(root).as_posix()
    data = {
        "schemaVersion": PROFILE_SCHEMA_VERSION,
        "projectName": root.name,
        "graphDir": rel_graph,
        "engineDir": None,
        "gateFiles": [],
        "monitoredDirs": monitored_dirs,
        "monitoredFiles": [],
        "exemptPrefixes": [f"{rel_graph}/"],
        "siblingRepos": {a: {"path": s["path"], "readOnly": s["readOnly"]} for a, s in sib.items()},
        "radar": DEFAULT_RADAR,
        "coverage": [
            {"id": "controllers", "code": "UNCOVERED_CONTROLLER", "type": "endpointControllers", "anchors": ["be-java"]},
            {"id": "mapper-xml", "code": "UNCOVERED_MAPPER_XML", "type": "mapperXmls", "anchors": ["be-xml"]},
        ],
        "suppressions": [],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path
