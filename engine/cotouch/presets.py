"""Built-in stack presets for `cotouch init --preset <name|auto>`."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from . import PROFILE_SCHEMA_VERSION

UNIVERSAL_RADAR = [
    {"id": "①", "name": "Polymorphic / strategy / subtype overrides"},
    {"id": "②", "name": "Cross-stage carryover & state overlay"},
    {"id": "③", "name": "Admin governance / recovery / bypass channels"},
    {"id": "④", "name": "Validation / revision whitelist & diff"},
    {"id": "⑤", "name": "Optimistic version / lease / concurrency locks"},
    {"id": "⑥", "name": "Audit logs, notifications & badges"},
    {"id": "⑦", "name": "Ledger / billing / period-lock invariants"},
    {"id": "⑧", "name": "Multi-query / multi-XML shared table readers"},
    {"id": "⑨", "name": "Document / Excel / report export templates"},
    {"id": "⑩", "name": "Architecture gates, TLA+ specs & frontend sync"},
]

FRONTEND_RADAR = [
    {"id": "①", "name": "Route guards, menu visibility & button permission codes"},
    {"id": "②", "name": "Global store, URL query & browser storage state sync"},
    {"id": "③", "name": "Form validation rules vs backend DTO field contract drift"},
    {"id": "④", "name": "KeepAlive / query-cache invalidation & back-navigation refresh"},
    {"id": "⑤", "name": "Concurrent request race cancellation & double-submit locks"},
    {"id": "⑥", "name": "Optimistic update rollback & error / empty state fallbacks"},
    {"id": "⑦", "name": "Modal / drawer multi-entry reuse & dirty-state reset"},
    {"id": "⑧", "name": "Watermark gate, E2E specs & API contract handoff"},
]

PRESETS: dict[str, dict[str, Any]] = {
    "spring-mybatis-vue": {
        "monitoredExtensions": [".java", ".kt", ".xml", ".sql", ".yaml", ".yml", ".json", ".md", ".docx", ".properties"],
        "anchorRepos": {"web": "web", "adm": "admin"},
        "requireSiblings": True,
        "frontendUrlStripPrefixes": ["/admin-api", "/app-api", "/api"],
        "coverage": [
            {"id": "controllers", "code": "UNCOVERED_CONTROLLER", "type": "endpointControllers", "anchors": ["be-java", "be-port"]},
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "mapper-xml", "code": "UNCOVERED_MAPPER_XML", "type": "mapperXmls"},
            {"id": "db-views", "code": "UNCOVERED_DB_VIEW", "type": "dbViews"},
            {"id": "tla", "type": "tla", "requireAllInvariants": True},
        ],
        "triage": {
            "t0Globs": ["**/src/test/**", "**/*.spec.ts", "**/*.test.ts"],
            "t0Except": ["**/architecture/**"],
            "t2Globs": ["**/db/migration/**", "**/*.bpmn20.xml", "**/*.bpmn", "**/*.docx", "**/mapper/**/*.xml", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "spring-mybatis": {
        "monitoredExtensions": [".java", ".kt", ".xml", ".sql", ".yaml", ".yml", ".json", ".properties"],
        "requireSiblings": False,
        "coverage": [
            {"id": "controllers", "code": "UNCOVERED_CONTROLLER", "type": "endpointControllers", "anchors": ["be-java", "be-port"]},
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "mapper-xml", "code": "UNCOVERED_MAPPER_XML", "type": "mapperXmls"},
            {"id": "tla", "type": "tla", "requireAllInvariants": True},
        ],
        "triage": {
            "t0Globs": ["**/src/test/**"],
            "t0Except": ["**/architecture/**"],
            "t2Globs": ["**/db/migration/**", "**/*.bpmn*", "**/mapper/**/*.xml", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": False,
        },
    },
    "fastapi": {
        "monitoredExtensions": [".py", ".sql", ".yaml", ".yml", ".json", ".md"],
        "requireSiblings": False,
        "coverage": [
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "tla", "type": "tla", "requireAllInvariants": True},
        ],
        "triage": {
            "t0Globs": ["tests/**", "**/test_*.py", "**/*_test.py"],
            "t0Except": [],
            "t2Globs": ["**/alembic/versions/**", "**/migrations/**", "**/db/migration/**", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "nestjs": {
        "monitoredExtensions": [".ts", ".tsx", ".prisma", ".sql", ".json", ".yaml", ".yml"],
        "requireSiblings": False,
        "coverage": [
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "tla", "type": "tla", "requireAllInvariants": True},
        ],
        "triage": {
            "t0Globs": ["**/*.spec.ts", "**/*.e2e-spec.ts", "**/*.test.ts", "test/**"],
            "t0Except": [],
            "t2Globs": ["**/prisma/schema.prisma", "**/prisma/migrations/**", "**/migrations/**", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "vue": {
        "monitoredExtensions": [".vue", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml"],
        "requireSiblings": False,
        "frontendUrlStripPrefixes": ["/admin-api", "/app-api", "/api"],
        "radar": FRONTEND_RADAR,
        "coverage": [
            {"id": "fe-routes", "code": "UNCOVERED_FE_ROUTE", "type": "feRoutes"},
            {"id": "fe-stores", "code": "UNCOVERED_FE_STORE", "type": "feStores"},
        ],
        "triage": {
            "t0Globs": ["**/*.spec.ts", "**/*.test.ts", "**/__tests__/**", "**/i18n/**", "**/locales/**"],
            "t0Except": [],
            "t2Globs": ["**/router/**", "**/routes/**", "**/stores/**", "**/store/**", "**/api/**", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "uni-app": {
        "monitoredExtensions": [".vue", ".nvue", ".uvue", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml"],
        "requireSiblings": False,
        "frontendUrlStripPrefixes": ["/admin-api", "/app-api", "/api"],
        "radar": FRONTEND_RADAR,
        "coverage": [
            {"id": "fe-routes", "code": "UNCOVERED_FE_ROUTE", "type": "feRoutes"},
            {"id": "fe-stores", "code": "UNCOVERED_FE_STORE", "type": "feStores"},
        ],
        "triage": {
            "t0Globs": [
                "**/*.spec.ts", "**/*.test.ts", "**/__tests__/**", "**/i18n/**", "**/locales/**",
                "**/unpackage/**", "**/uni_modules/**", "**/nativeplugins/**",
            ],
            "t0Except": [],
            "t2Globs": [
                "pages.json", "src/pages.json", "manifest.json", "src/manifest.json",
                "**/stores/**", "**/store/**", "**/api/**", "**/common/request*", "docs/contracts/**",
            ],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "react": {
        "monitoredExtensions": [".tsx", ".ts", ".jsx", ".js", ".json", ".yaml", ".yml"],
        "requireSiblings": False,
        "frontendUrlStripPrefixes": ["/admin-api", "/app-api", "/api"],
        "radar": FRONTEND_RADAR,
        "coverage": [
            {"id": "fe-routes", "code": "UNCOVERED_FE_ROUTE", "type": "feRoutes"},
            {"id": "fe-stores", "code": "UNCOVERED_FE_STORE", "type": "feStores"},
        ],
        "triage": {
            "t0Globs": ["**/*.spec.ts", "**/*.spec.tsx", "**/*.test.ts", "**/*.test.tsx", "**/__tests__/**", "**/i18n/**", "**/locales/**"],
            "t0Except": [],
            "t2Globs": ["**/router/**", "**/routes/**", "**/stores/**", "**/store/**", "**/api/**", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "nextjs": {
        "monitoredExtensions": [".tsx", ".ts", ".jsx", ".js", ".vue", ".prisma", ".sql", ".json", ".yaml", ".yml"],
        "requireSiblings": False,
        "frontendUrlStripPrefixes": [],
        "coverage": [
            {"id": "fe-routes", "code": "UNCOVERED_FE_ROUTE", "type": "feRoutes"},
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "fe-stores", "code": "UNCOVERED_FE_STORE", "type": "feStores"},
            {"id": "tla", "type": "tla", "requireAllInvariants": True},
        ],
        "triage": {
            "t0Globs": ["**/*.spec.ts", "**/*.spec.tsx", "**/*.test.ts", "**/*.test.tsx", "**/__tests__/**"],
            "t0Except": [],
            "t2Globs": ["**/prisma/schema.prisma", "**/prisma/migrations/**", "**/migrations/**", "**/app/api/**", "**/server/api/**", "**/stores/**", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "go": {
        "monitoredExtensions": [".go", ".sql", ".yaml", ".yml", ".json"],
        "requireSiblings": False,
        "coverage": [
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "tla", "type": "tla", "requireAllInvariants": True},
        ],
        "triage": {
            "t0Globs": ["**/*_test.go"],
            "t0Except": [],
            "t2Globs": ["**/migrations/**", "**/db/migration/**", "docs/contracts/**"],
            "t2WhenNodeHasTla": True,
            "t2WhenStateHotspot": True,
            "t2WhenSiblingChanged": True,
        },
    },
    "generic": {
        "requireSiblings": False,
        "coverage": [
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
        ],
    },
}


def available_presets() -> list[str]:
    return ["auto"] + sorted(PRESETS.keys())


def build_preset_profile(
    preset_name: str,
    root: Path,
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    monitored_dirs: list[str],
) -> dict[str, Any]:
    key = preset_name if preset_name in PRESETS else "generic"
    tpl = copy.deepcopy(PRESETS[key])
    rel_graph = graph_dir.relative_to(root).as_posix()
    mig_dirs = [
        d for d in (
            "db/migration", "db/migrations", "migrations", "alembic/versions", "prisma/migrations",
            "src/main/resources/db/migration",
        )
        if (root / d).is_dir()
    ]
    for child in sorted(root.iterdir()) if root.is_dir() else []:
        if child.is_dir() and not child.name.startswith("."):
            sub_mig = child / "src/main/resources/db/migration"
            if sub_mig.is_dir():
                mig_dirs.append(sub_mig.relative_to(root).as_posix())
    tla_dirs = [d for d in ("formal", "formal/tla", "tla", "docs/verification/tla-state-machines") if (root / d).is_dir()]
    sib_cfg = {
        a: {
            "path": s["path"],
            "readOnly": s["readOnly"],
            **({"srcBase": "src", "monitoredPrefixes": ["src/"]} if (s["abs"] / "src").is_dir() and not (s["abs"] / "pages.json").is_file() else {}),
        }
        for a, s in sib.items()
    }
    monitored_files = [
        mf for mf in ("prisma/schema.prisma", "pages.json", "manifest.json", "src/pages.json", "src/manifest.json")
        if (root / mf).is_file()
    ]
    data: dict[str, Any] = {
        "schemaVersion": PROFILE_SCHEMA_VERSION,
        "projectName": root.name,
        "preset": key,
        "graphDir": rel_graph,
        "engineDir": None,
        "gateFiles": [],
        "monitoredDirs": monitored_dirs,
        "monitoredFiles": monitored_files,
        "exemptPrefixes": [f"{rel_graph}/"],
        "siblingRepos": sib_cfg,
        "radar": copy.deepcopy(UNIVERSAL_RADAR),
        "database": {"docFiles": [], "migrationDirs": sorted(set(mig_dirs)), "extraTables": {}},
        "tla": {"dirs": tla_dirs, "invariantPrefix": "Inv_", "excludeNameContains": ["_TTrace_"], "stateIndex": None},
        "suppressions": [],
    }
    data.update(tpl)
    if not sib_cfg:
        data["requireSiblings"] = False
    return data
