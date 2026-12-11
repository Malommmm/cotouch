"""Opt-in 8-tool MCP stdio server (pure Python stdlib, JSON-RPC 2.0 over stdio).

Default `cotouch` Skill mode pays 0 resident MCP tokens. Users or MCP registries that want
native MCP discovery can mount `cotouch mcp` (exposes 8 read-only local analysis tools:
brief, route_map, shape_check, api_impact, trace, writers, check_diff, verify).
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, BinaryIO

from . import __version__
from .audit import build_route_map, run_api_impact, run_shape_check, run_trace, scan_for_audit
from .brief import build_brief
from .check_diff import run_check_diff
from .query import run_writers_query
from .scan import scan
from .verify import verify

MCP_PROTOCOL_VERSION = "2025-11-25"

MCP_SERVER_INSTRUCTIONS = """CoTouch is a strictly read-only, 100% local, zero-LLM-token code knowledge graph and blast-radius analysis server. None of its tools modify tracked source files or call external network services; all tools are idempotent for a given repository state (only ephemeral scan caches under `.git/` may be updated).

Zero-Setup vs Governance Scope:
- 7 of the 8 tools (`cotouch_brief`, `cotouch_route_map`, `cotouch_shape_check`, `cotouch_api_impact`, `cotouch_trace`, `cotouch_writers`, `cotouch_check_diff`) work out-of-the-box on ANY bare Git or source repository with NO `docs/cotouch/` directory required.
- ONLY `cotouch_verify` requires an initialized `docs/cotouch/_meta/project-profile.json` governance directory.

Tool Selection Guide:
- Before editing a file, class, or method: call `cotouch_brief` (broad coupled files, upstream entrypoints, shared table/store writers, and async channels).
- Before modifying a specific HTTP endpoint or Controller: call `cotouch_api_impact` (single-endpoint risk tier, frontend consumers, permissions, DB tables, bypass writers, and shape mismatches).
- Before modifying a single DB table, frontend store, cache key, MQ/event topic, or distributed lock: call `cotouch_writers` (exhaustive list of normal and async/bypass writers).
- To inventory all frontend-to-backend routes or find 404 orphan frontend calls: call `cotouch_route_map`.
- To run a Day-1 whole-repo DTO-to-frontend field mismatch and RBAC permission audit with no Git diff: call `cotouch_shape_check`.
- To trace the shortest dependency path between two specific nodes (e.g. a `.vue` view to a DB table or scheduled job): call `cotouch_trace`.
- After editing code (before committing or opening a PR): call `cotouch_check_diff` (detects cross-layer omissions in uncommitted, staged, or branch Git diffs).
- To enforce strict coverage, dead-anchor, and watermark checks on an existing `docs/cotouch/` directory: call `cotouch_verify`.

Multi-Repo, Scoping & Coverage Honesty:
- `root` defaults to the server's `--root` directory (or `.` if unset).
- Complementary sibling frontend/backend repositories adjacent to `root` are auto-discovered when `peers` is omitted; pass `peers` explicitly to override, or use `onlyRepos`/`exclude` on `cotouch_route_map` and `cotouch_shape_check` to drop unused scaffold directories.
- Optional `openapi` and `actuator` JSON snapshot paths enrich static route and DTO resolution for dynamic or gateway-defined endpoints.
- Always check `coverage.warnings` (`LOW_FE_EXTRACTION`, `LOW_FE_PERMISSION_COVERAGE`) returned by `cotouch_route_map` and `cotouch_shape_check`: when custom request factories or standalone permission tables cause low static frontend extraction, do not assume `orphanFrontendCalls: 0` or `permissionMismatches: 0` is clean; reuse the deterministic `routes` and `backendPermissions` arrays for targeted verification."""


def _as_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [val] if val.strip() else []
    if isinstance(val, (list, tuple, set)):
        return [str(x) for x in val if str(x).strip()]
    return [str(val)] if str(val).strip() else []


def _ro_annotations(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }


_PROP_ROOT: dict[str, Any] = {
    "type": "string",
    "description": "Absolute or relative path to the primary Git/source repository to analyze. Defaults to the server's configured --root directory (or '.' if unset).",
}
_PROP_PEERS: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Optional sibling frontend/backend repository paths for separated multi-repo projects (e.g. ['../web-admin']). When omitted, complementary sibling repositories adjacent to root are auto-discovered.",
}
_PROP_OPENAPI: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Optional OpenAPI 3.x or Swagger 2.0 JSON file path(s) to supplement static route and response-DTO discovery for dynamic endpoints.",
}
_PROP_ACTUATOR: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Optional Spring Boot /actuator/mappings JSON snapshot path(s) to supplement static route discovery with runtime-registered endpoints.",
}


MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "cotouch_brief",
        "title": "Pre-Edit Blast-Radius Brief",
        "description": (
            "Generate a read-only, local pre-edit impact brief for files, classes, method slices (`Class#method`, `file:line`), "
            "tables, or frontend stores. Use BEFORE editing code to inspect top coupled files, upstream entrypoints, shared "
            "table/store writers (including scheduled/MQ bypass writers), async cache/event/lock channels, and domain rules; "
            "works zero-setup on any bare repository. Prefer `cotouch_writers` for an exhaustive writer list of one data channel, "
            "`cotouch_api_impact` for a single HTTP endpoint, or `cotouch_check_diff` after making edits. If `targets` is omitted "
            "and the Git working tree is clean, returns `ok: true` with empty touchpoint lists."
        ),
        "annotations": _ro_annotations("Pre-Edit Blast-Radius Brief"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Files, classes, method slices ('OrderService#cancelOrder', 'src/OrderService.java:42'), database tables, or frontend stores to brief on. When omitted or empty, automatically falls back to modified files in the Git working tree.",
                },
                "diff": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, merges uncommitted Git working-tree modified files into targets even if explicit targets are provided. Defaults to false (auto-enabled only when targets is omitted/empty).",
                },
                "openapi": _PROP_OPENAPI,
                "actuator": _PROP_ACTUATOR,
            },
        },
        "outputSchema": {
            "type": "object",
            "required": [
                "ok",
                "schemaVersion",
                "mode",
                "tier",
                "targets",
                "mustCheckTouchpoints",
                "extendedTouchpoints",
                "tableWriteChannels",
                "storeWriteChannels",
                "upstreamEntrypoints",
                "markdown",
            ],
            "properties": {
                "ok": {"type": "boolean", "description": "True when analysis completed successfully."},
                "schemaVersion": {"type": "integer", "description": "Brief output contract schema version (currently 1)."},
                "mode": {"type": "string", "enum": ["zero-doc", "full-graph"], "description": "Whether the repository ran in zero-doc mode or with docs/cotouch/ governance."},
                "tier": {"type": "string", "description": "Risk triage tier (T0, T1, or T2)."},
                "targets": {"type": "array", "items": {"type": "string"}, "description": "Resolved target files or symbols analyzed."},
                "methodSlices": {"type": "array", "items": {"type": "object"}, "description": "Resolved Class#method or file:line method spans."},
                "upstreamEntrypoints": {"type": "array", "items": {"type": "object"}, "description": "HTTP endpoints, frontend routes, MQ consumers, or scheduled jobs invoking the target."},
                "mustCheckTouchpoints": {"type": "array", "items": {"type": "object"}, "description": "Top-priority coupled files and pinned bypass writers to inspect before editing."},
                "extendedTouchpoints": {"type": "array", "items": {"type": "object"}, "description": "Secondary coupled neighborhood files."},
                "tableWriteChannels": {"type": "array", "items": {"type": "object"}, "description": "Normal and async/bypass writers for database tables touched by the target."},
                "storeWriteChannels": {"type": "array", "items": {"type": "object"}, "description": "Normal and guard/async mutators for frontend stores touched by the target."},
                "invisibleChannels": {"type": "object", "description": "Coupled event/MQ, Spring AOP aspect, cache, distributed lock, permission, and config channels."},
                "decision": {"type": "object", "description": "Structured pre-edit Decision Gate verdict (`ALLOW`, `WARN`, or `HOLD`) with plain-language reasons."},
                "affectedTests": {"type": "array", "items": {"type": "object"}, "description": "Targeted test files exercising the edited file(s), coupled collaborators, or touched tables, with run hints."},
                "whyContext": {"type": "array", "items": {"type": "object"}, "description": "Zero-doc historical rationale mined from inline WHY/INVARIANT comments, local ADRs, and Git commit history."},
                "rules": {"type": "array", "items": {"type": "object"}, "description": "Applicable domain rules when docs/cotouch/ is present."},
                "markdown": {"type": "string", "description": "Human-readable Markdown rendering of the brief."},
            },
        },
    },
    {
        "name": "cotouch_route_map",
        "title": "Full-Stack Route & Orphan Map",
        "description": (
            "Build a read-only, local catalog mapping every backend HTTP endpoint across frontend UI views, API clients, "
            "gateway/proxy rewrites (Vite, Nginx, Spring Cloud Gateway), controllers, DTOs, database tables, and bypass writers, "
            "while flagging orphan frontend HTTP calls (404 candidates). Use for whole-repo endpoint discovery or finding broken "
            "frontend API URLs; works zero-setup on any bare repository. Prefer `cotouch_api_impact` to deep-dive one endpoint, "
            "or `cotouch_shape_check` to audit DTO-to-UI field mismatches. Returns `ok: true` with empty `routes` if no endpoints "
            "match `filter`."
        ),
        "annotations": _ro_annotations("Full-Stack Route & Orphan Map"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "filter": {
                    "type": "string",
                    "default": "",
                    "description": "Optional case-insensitive substring matching endpoint path, controller/handler, database table, or frontend UI file. Omit or leave empty to return all discovered routes.",
                },
                "matchedOnly": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, returns only backend routes with at least one matched frontend caller (still reports orphanFrontendCalls). Defaults to false (includes unreferenced backend routes).",
                },
                "onlyRepos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional sibling repository aliases to include (always keeps primary; e.g. ['web'] skips unrelated admin/scaffold sibling repos).",
                },
                "exclude": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional repo or path prefixes/globs to exclude from route matching and orphan detection (e.g. ['admin:api/mall/', 'crm/']).",
                },
                "limit": {
                    "type": "integer",
                    "default": 200,
                    "minimum": 0,
                    "description": "Maximum route rows returned. Pass 0 for the complete backend endpoint catalog.",
                },
                "allUnmonitored": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, includes sibling files outside project-profile monitoredPrefixes. Defaults to false (respects monitoredPrefixes).",
                },
                "openapi": _PROP_OPENAPI,
                "actuator": _PROP_ACTUATOR,
            },
        },
        "outputSchema": {
            "type": "object",
            "required": ["ok", "schemaVersion", "summary", "routes", "orphanFrontendCalls", "markdown"],
            "properties": {
                "ok": {"type": "boolean"},
                "schemaVersion": {"type": "integer"},
                "summary": {
                    "type": "object",
                    "properties": {
                        "totalEndpoints": {"type": "integer"},
                        "matchedEndpoints": {"type": "integer"},
                        "rewrittenMatches": {"type": "integer"},
                        "unreferencedEndpoints": {"type": "integer"},
                        "orphanFrontendCalls": {"type": "integer"},
                        "gatewayRewritesActive": {"type": "integer"},
                        "truncatedRoutes": {"type": "integer"},
                        "excludedFrontendFiles": {"type": "integer"},
                        "frontendApiExtractionRate": {"type": ["number", "null"]},
                        "coverageWarnings": {"type": "integer"},
                    },
                },
                "coverage": {"type": "object", "description": "Frontend API module extraction coverage metrics and LOW_FE_EXTRACTION blind-spot warnings."},
                "backendPermissions": {"type": "array", "items": {"type": "string"}, "description": "Sorted backend RBAC permission codes discovered from route/controller guards."},
                "gatewayRewrites": {"type": "array", "items": {"type": "object"}, "description": "Auto-discovered Vite/Webpack/Next/Nginx/Spring Cloud Gateway rewrite rules."},
                "routes": {"type": "array", "items": {"type": "object"}, "description": "Matched and unreferenced backend HTTP endpoints with consumers, tables, and bypass writers."},
                "orphanFrontendCalls": {"type": "array", "items": {"type": "object"}, "description": "Frontend HTTP requests with no matching backend route (404 candidates) and closest path suggestions."},
                "markdown": {"type": "string", "description": "Human-readable Markdown route matrix."},
            },
        },
    },
    {
        "name": "cotouch_shape_check",
        "title": "Day-1 Static Contract Shape Audit",
        "description": (
            "Run a read-only, local whole-repo static audit comparing backend DTO/OpenAPI response schemas against frontend "
            "TypeScript interfaces (and opt-in Vue/React template heuristics), with zero Git diff required. Use on Day 1 or during "
            "codebase reviews to detect existing field mismatches (`HIGH` TypeScript interface, optional `MEDIUM` template), 404 orphan "
            "frontend calls, and RBAC permission gaps; works zero-setup on any bare repository. Prefer `cotouch_check_diff` to "
            "check only uncommitted or branch Git edits, or `cotouch_route_map` for an endpoint catalog. Always inspect `coverage.warnings` "
            "before concluding there are zero issues. Returns `ok: true` with empty finding arrays when no drift is found."
        ),
        "annotations": _ro_annotations("Day-1 Static Contract Shape Audit"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "filter": {
                    "type": "string",
                    "default": "",
                    "description": "Optional case-insensitive substring narrowing audited endpoints, field mismatches, and orphan calls (e.g. '/order' or 'OrderDetail'). Omit to audit the entire repository.",
                },
                "onlyRepos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional sibling repository aliases to include (always keeps primary; e.g. ['web'] skips unrelated admin/scaffold sibling repos).",
                },
                "exclude": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional repo or path prefixes/globs to exclude from shape and permission auditing (e.g. ['admin:api/mall/', 'crm/']).",
                },
                "includeUiHeuristics": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, opts in to heuristic Vue/React template receiver field checks (`MEDIUM`, higher ViewModel false-positive rate). Defaults to false (TypeScript interface contracts only).",
                },
                "limit": {
                    "type": "integer",
                    "default": 100,
                    "minimum": 0,
                    "description": "Maximum field mismatches returned. Pass 0 for unlimited results.",
                },
                "allUnmonitored": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, includes sibling files outside project-profile monitoredPrefixes. Defaults to false.",
                },
                "openapi": _PROP_OPENAPI,
                "actuator": _PROP_ACTUATOR,
            },
        },
        "outputSchema": {
            "type": "object",
            "required": ["ok", "schemaVersion", "summary", "mismatches", "orphanCalls", "permissionMismatches", "markdown"],
            "properties": {
                "ok": {"type": "boolean"},
                "schemaVersion": {"type": "integer"},
                "summary": {
                    "type": "object",
                    "properties": {
                        "verifiedEndpoints": {"type": "integer"},
                        "fieldMismatches": {"type": "integer"},
                        "totalMismatchesBeforeLimit": {"type": "integer"},
                        "truncated": {"type": "boolean"},
                        "uiHeuristicsIncluded": {"type": "boolean"},
                        "orphanFrontendCalls": {"type": "integer"},
                        "permissionMismatches": {"type": "integer"},
                        "excludedFrontendFiles": {"type": "integer"},
                        "frontendApiExtractionRate": {"type": ["number", "null"]},
                        "coverageWarnings": {"type": "integer"},
                        "highCount": {"type": "integer"},
                        "mediumCount": {"type": "integer"},
                    },
                },
                "coverage": {"type": "object", "description": "Frontend extraction coverage metrics and blind-spot warnings."},
                "permissionAudit": {"type": "object", "description": "Inline frontend vs backend permission audit coverage summary."},
                "backendPermissions": {"type": "array", "items": {"type": "string"}, "description": "Sorted backend RBAC permission codes for project-tailored cross-checks."},
                "mismatches": {"type": "array", "items": {"type": "object"}, "description": "Backend DTO vs frontend TypeScript interface or template field mismatches."},
                "orphanCalls": {"type": "array", "items": {"type": "object"}, "description": "Frontend HTTP calls missing a backend route (404 candidates)."},
                "permissionMismatches": {"type": "array", "items": {"type": "object"}, "description": "Frontend RBAC permission codes with no matching backend guard."},
                "markdown": {"type": "string", "description": "Human-readable Markdown audit report."},
            },
        },
    },
    {
        "name": "cotouch_api_impact",
        "title": "Single-Endpoint Pre-Change Risk Dossier",
        "description": (
            "Produce a read-only, local pre-change impact dossier for one HTTP endpoint or Controller class, including risk tier "
            "(`HIGH`, `MEDIUM`, `LOW`, or `NONE`), downstream frontend UI consumers, RBAC permissions, gateway rewrites, database "
            "tables, pinned scheduled/MQ bypass writers, and existing DTO shape mismatches. Use BEFORE modifying a specific API "
            "route or request/response DTO; works zero-setup on any bare repository. Prefer `cotouch_route_map` to browse all "
            "routes, or `cotouch_brief` for non-HTTP services and files. Returns `ok: true, found: false, riskLevel: 'NONE'` if "
            "no endpoint matches `target`, or `isError: true` if `target` is blank."
        ),
        "annotations": _ro_annotations("Single-Endpoint Pre-Change Risk Dossier"),
        "inputSchema": {
            "type": "object",
            "required": ["target"],
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "target": {
                    "type": "string",
                    "description": "HTTP endpoint path with optional verb (e.g. 'POST /order/cancelUserOrder' or '/system/user/get') or Controller class name (e.g. 'OrderController').",
                },
                "openapi": _PROP_OPENAPI,
                "actuator": _PROP_ACTUATOR,
            },
        },
        "outputSchema": {
            "type": "object",
            "required": [
                "ok",
                "schemaVersion",
                "found",
                "target",
                "riskLevel",
                "riskReasons",
                "matchedEndpoints",
                "shapeMismatches",
                "markdown",
            ],
            "properties": {
                "ok": {"type": "boolean"},
                "schemaVersion": {"type": "integer"},
                "found": {"type": "boolean", "description": "True if at least one backend endpoint matched target; false otherwise."},
                "target": {"type": "string"},
                "riskLevel": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW", "NONE"], "description": "Deterministic change-risk classification."},
                "riskReasons": {"type": "array", "items": {"type": "string"}, "description": "Plain-language factors explaining the riskLevel."},
                "matchedEndpoints": {"type": "array", "items": {"type": "object"}, "description": "Matched endpoint details including frontend callers, DB tables, and bypass writers."},
                "shapeMismatches": {"type": "array", "items": {"type": "object"}, "description": "Existing DTO-to-frontend field mismatches scoped to the matched endpoint(s)."},
                "markdown": {"type": "string", "description": "Human-readable Markdown impact dossier."},
            },
        },
    },
    {
        "name": "cotouch_trace",
        "title": "Cross-Stack Shortest Path Tracer",
        "description": (
            "Compute read-only, local weighted shortest dependency paths between any two nodes across frontend views, API clients, "
            "gateway rewrites, backend controllers/services, gRPC services, database tables, stores, events, caches, or background "
            "jobs. Use to prove how one specific source connects to one specific target across layers or sibling repos; works "
            "zero-setup on any bare repository. Prefer `cotouch_brief` for broad neighborhood discovery around a single target, "
            "or `cotouch_writers` for all writers of a shared data channel. Returns `ok: true, found: false, paths: []` if either "
            "node is unresolved or no path exists within `maxDepth`, or `isError: true` if `source` or `target` is blank."
        ),
        "annotations": _ro_annotations("Cross-Stack Shortest Path Tracer"),
        "inputSchema": {
            "type": "object",
            "required": ["source", "target"],
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "source": {
                    "type": "string",
                    "description": "Start node: file path or basename (e.g. 'OrderDetail.vue'), class/symbol, HTTP route ('POST /order/create'), frontend store, gRPC service, or table name.",
                },
                "target": {
                    "type": "string",
                    "description": "Destination node: file path, class/symbol, HTTP route, database table (e.g. 'oms_order'), store, event/cache key, or scheduled/MQ job.",
                },
                "maxDepth": {
                    "type": "integer",
                    "default": 8,
                    "minimum": 1,
                    "maximum": 16,
                    "description": "Maximum hop count for shortest-path search (1-16, default 8). Values outside 1-16 are clamped.",
                },
            },
        },
        "outputSchema": {
            "type": "object",
            "required": ["ok", "schemaVersion", "found", "source", "target", "sourceNodes", "targetNodes", "paths", "markdown"],
            "properties": {
                "ok": {"type": "boolean"},
                "schemaVersion": {"type": "integer"},
                "found": {"type": "boolean", "description": "True if at least one path was found within maxDepth hops."},
                "source": {"type": "string"},
                "target": {"type": "string"},
                "sourceNodes": {"type": "array", "items": {"type": "string"}, "description": "Graph node IDs resolved for source (empty if unresolved)."},
                "targetNodes": {"type": "array", "items": {"type": "string"}, "description": "Graph node IDs resolved for target (empty if unresolved)."},
                "paths": {"type": "array", "items": {"type": "object"}, "description": "Up to 3 shortest paths with hop counts and edge-by-edge evidence."},
                "markdown": {"type": "string", "description": "Human-readable hop-by-hop trace report."},
            },
        },
    },
    {
        "name": "cotouch_writers",
        "title": "Exhaustive Channel & Bypass Writer Finder",
        "description": (
            "List every normal writer and async/bypass writer (`@Scheduled` jobs, MQ/event listeners, raw SQL/JdbcTemplate, "
            "admin backdoors, router guards, or cache evictors) mutating one database table, mapped entity, frontend store, "
            "cache key, MQ/event topic, or distributed lock. Use BEFORE changing a schema, state transition, or status invariant; "
            "works zero-setup on any bare repository. Prefer `cotouch_brief` for broader file-level coupling, or `cotouch_trace` "
            "to inspect a path between two specific nodes. Returns `found: false` with empty lists and a `hint` if no matching "
            "channel exists, or `isError: true` if `target` is blank."
        ),
        "annotations": _ro_annotations("Exhaustive Channel & Bypass Writer Finder"),
        "inputSchema": {
            "type": "object",
            "required": ["target"],
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "target": {
                    "type": "string",
                    "description": "Single data channel identifier: database table name ('oms_order'), mapped entity class ('OmsOrder'), frontend store ID/hook ('useCartStore'), cache key, event/MQ topic, or distributed lock key.",
                },
            },
        },
        "outputSchema": {
            "type": "object",
            "required": [
                "mode",
                "target",
                "found",
                "targetKind",
                "tables",
                "stores",
                "channels",
                "normalWriters",
                "bypassAndAsyncWriters",
                "entryControllers",
            ],
            "properties": {
                "mode": {"type": "string", "description": "Query mode identifier ('writers')."},
                "target": {"type": "string"},
                "found": {"type": "boolean", "description": "True if target matched a known table, entity, store, cache, event, or lock."},
                "targetKind": {"type": "string", "enum": ["table", "store", "event", "cache", "lock", "permission", "config", "none"], "description": "Resolved data channel category."},
                "tables": {"type": "array", "items": {"type": "string"}, "description": "Matched database table names."},
                "stores": {"type": "array", "items": {"type": "string"}, "description": "Matched frontend store IDs."},
                "channels": {"type": "array", "items": {"type": "string"}, "description": "Matched invisible channel node IDs (events, caches, locks, permissions, configs)."},
                "normalWriters": {"type": "array", "items": {"type": "object"}, "description": "Standard service/component writers or event producers/evictors."},
                "bypassAndAsyncWriters": {"type": "array", "items": {"type": "object"}, "description": "Scheduled jobs, MQ listeners, raw-SQL writers, backoffice backdoors, or guard/interceptor mutators."},
                "entryControllers": {"type": "array", "items": {"type": "string"}, "description": "HTTP controllers invoking the normal writers."},
                "hint": {"type": "string", "description": "Diagnostic guidance when found is false."},
            },
        },
    },
    {
        "name": "cotouch_check_diff",
        "title": "Post-Edit Cross-Layer Omission Detector",
        "description": (
            "Analyze uncommitted, staged, or branch Git diffs across primary and sibling repositories (read-only, local) to catch "
            "cross-layer omissions after editing: DTO-to-frontend field drift, broken HTTP routes, RBAC permission drift, unbound "
            "MyBatis Mapper-to-XML methods, unsynced SQL/Entity/resultMap columns (`HIGH`), and untouched same-table/store bypass "
            "writers or cache/MQ consumers (`MEDIUM`, suppressible inline via `// cotouch-ack: <Target>`). Use AFTER editing code "
            "and before committing; works zero-setup on any bare repository. Prefer `cotouch_brief` before editing, or "
            "`cotouch_shape_check` for whole-repo audits with no Git diff. Returns `ok: true, clean: true, changedFileCount: 0` "
            "when the diff is empty."
        ),
        "annotations": _ro_annotations("Post-Edit Cross-Layer Omission Detector"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": _PROP_ROOT,
                "peers": _PROP_PEERS,
                "base": {
                    "type": "string",
                    "default": "",
                    "description": "Optional Git base ref to diff against (e.g. 'origin/main' or 'HEAD~1'). Ignored when staged is true; when both base and staged are omitted, diffs uncommitted working-tree changes against HEAD plus untracked files.",
                },
                "staged": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, inspects only staged Git index changes (`git diff --cached`) and takes precedence over base. Defaults to false (full working-tree diff).",
                },
            },
        },
        "outputSchema": {
            "type": "object",
            "required": [
                "schemaVersion",
                "ok",
                "clean",
                "changedFileCount",
                "changedFiles",
                "highCount",
                "mediumCount",
                "suppressedCount",
                "findings",
                "acknowledgedFindings",
                "markdown",
            ],
            "properties": {
                "schemaVersion": {"type": "integer"},
                "ok": {"type": "boolean", "description": "True when highCount is 0 (no deterministic HIGH contract errors)."},
                "clean": {"type": "boolean", "description": "True when both highCount and mediumCount are 0."},
                "changedFileCount": {"type": "integer"},
                "changedFiles": {"type": "array", "items": {"type": "string"}},
                "highCount": {"type": "integer", "description": "Count of deterministic cross-layer contract errors."},
                "mediumCount": {"type": "integer", "description": "Count of cross-channel co-change reminders."},
                "suppressedCount": {"type": "integer", "description": "Count of findings explicitly acknowledged via inline `cotouch-ack` comments."},
                "findings": {"type": "array", "items": {"type": "object"}, "description": "Active omission findings with code, severity, editedFile, missingFile, and message."},
                "acknowledgedFindings": {"type": "array", "items": {"type": "object"}, "description": "Findings suppressed by inline `cotouch-ack` tokens."},
                "affectedTests": {"type": "array", "items": {"type": "object"}, "description": "Targeted test files exercising the edited files and touched tables, with run hints."},
                "markdown": {"type": "string", "description": "Human-readable Markdown omission report."},
            },
        },
    },
    {
        "name": "cotouch_verify",
        "title": "Strict docs/cotouch Governance Verifier",
        "description": (
            "Run read-only, local strict verification of an existing `docs/cotouch/` governance directory: enforces 100% "
            "denominator coverage, checks dead code anchors, validates ledger rules, and optionally checks `graph-state.json` "
            "watermark alignment. This is the ONLY tool in this server that requires `docs/cotouch/_meta/project-profile.json`; "
            "for bare repositories without `docs/cotouch/`, use `cotouch_brief`, `cotouch_shape_check`, or `cotouch_check_diff` "
            "instead. Returns `ok: true` on pass, `ok: false` with `errorCount` and `sampleErrors` on governance violations, or "
            "`isError: true` if `docs/cotouch/` is not initialized."
        ),
        "annotations": _ro_annotations("Strict docs/cotouch Governance Verifier"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": _PROP_ROOT,
                "checkWatermark": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true and structural checks pass, also verifies `graph-state.json` watermark fingerprint alignment against current repository state. Defaults to false.",
                },
            },
        },
        "outputSchema": {
            "type": "object",
            "required": ["ok", "stage", "degraded", "stats", "errorCount", "sampleErrors", "warningCount", "sampleWarnings"],
            "properties": {
                "ok": {"type": "boolean", "description": "True when all strict governance checks (and optional watermark check) pass."},
                "stage": {"type": "string", "description": "Verification strictness stage (strict)."},
                "degraded": {"type": "boolean", "description": "True if a configured sibling repository was unavailable during verification."},
                "stats": {"type": "object", "description": "Coverage denominators, node counts, and rule counts."},
                "errorCount": {"type": "integer"},
                "sampleErrors": {"type": "array", "items": {"type": "string"}, "description": "Up to 30 blocking governance error messages."},
                "warningCount": {"type": "integer"},
                "sampleWarnings": {"type": "array", "items": {"type": "string"}, "description": "Up to 15 non-blocking warning messages."},
                "hint": {"type": "string", "description": "Optional guidance when errorCount exceeds 30."},
            },
        },
    },
]


def _brief_structured(res: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": bool(res.get("ok", True)),
        "schemaVersion": int(res.get("schemaVersion", 1)),
        "mode": str(res.get("mode", "zero-doc")),
        "tier": str(res.get("tier", "T1")),
        "targets": list(res.get("targets") or []),
        "methodSlices": list(res.get("methodSlices") or []),
        "upstreamEntrypoints": list(res.get("upstreamEntrypoints") or []),
        "mustCheckTouchpoints": list(res.get("mustCheckTouchpoints") or []),
        "extendedTouchpoints": list(res.get("extendedTouchpoints") or []),
        "tableWriteChannels": list(res.get("tableWriteChannels") or []),
        "storeWriteChannels": list(res.get("storeWriteChannels") or []),
        "invisibleChannels": dict(res.get("invisibleChannels") or {}),
        "decision": dict(res.get("decision") or {"verdict": "ALLOW", "reasons": []}),
        "affectedTests": list(res.get("affectedTests") or []),
        "whyContext": list(res.get("whyContext") or []),
        "rules": list(res.get("rules") or []),
        "markdown": str(res.get("markdown") or ""),
    }


def _api_impact_structured(res: dict[str, Any], target: str) -> dict[str, Any]:
    found = bool(res.get("found", False))
    return {
        "ok": bool(res.get("ok", True)),
        "schemaVersion": int(res.get("schemaVersion", 1)),
        "found": found,
        "target": str(res.get("target") or target),
        "riskLevel": str(res.get("riskLevel") or ("NONE" if not found else "LOW")),
        "riskReasons": list(res.get("riskReasons") or []),
        "matchedEndpoints": list(res.get("matchedEndpoints") or []),
        "shapeMismatches": list(res.get("shapeMismatches") or []),
        "markdown": str(res.get("markdown") or ""),
    }


def _writers_structured(wres: dict[str, Any], target: str) -> dict[str, Any]:
    found = bool(wres.get("found", False))
    kind = str(wres.get("targetKind") or ("table" if (found and wres.get("tables")) else "none"))
    out: dict[str, Any] = {
        "mode": str(wres.get("mode") or "writers"),
        "target": str(wres.get("target") or target),
        "found": found,
        "targetKind": kind,
        "tables": list(wres.get("tables") or []),
        "stores": list(wres.get("stores") or []),
        "channels": list(wres.get("channels") or []),
        "normalWriters": list(wres.get("normalWriters") or []),
        "bypassAndAsyncWriters": list(wres.get("bypassAndAsyncWriters") or []),
        "entryControllers": list(wres.get("entryControllers") or []),
    }
    if wres.get("hint"):
        out["hint"] = str(wres["hint"])
    for extra in (
        "mappedEntities",
        "xmlWriteChannels",
        "storeDefinitions",
        "readers",
        "producersOrEvictors",
        "consumersOrReaders",
        "uncoveredWriters",
        "tlaSpecs",
        "coveringDocNodes",
    ):
        if extra in wres:
            out[extra] = wres[extra]
    return out


def _check_diff_structured(dres: dict[str, Any]) -> dict[str, Any]:
    return {
        "schemaVersion": int(dres.get("schemaVersion", 1)),
        "ok": bool(dres.get("ok", True)),
        "clean": bool(dres.get("clean", True)),
        "changedFileCount": int(dres.get("changedFileCount", 0)),
        "changedFiles": list(dres.get("changedFiles") or []),
        "highCount": int(dres.get("highCount", 0)),
        "mediumCount": int(dres.get("mediumCount", 0)),
        "suppressedCount": int(dres.get("suppressedCount", 0)),
        "findings": list(dres.get("findings") or []),
        "acknowledgedFindings": list(dres.get("acknowledgedFindings") or []),
        "affectedTests": list(dres.get("affectedTests") or []),
        "markdown": str(dres.get("markdown") or ""),
    }


def handle_mcp_request(req: dict[str, Any], default_root: str = ".", default_graph_dir: str = "docs/cotouch") -> dict[str, Any] | None:
    from .cli import _ctx, _get_code_graph, _verify_out
    from .profile import ProfileError
    from .watermark import status

    msg_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if msg_id is None:
        return None  # JSON-RPC notification

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err_rpc(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        req_proto = params.get("protocolVersion") or MCP_PROTOCOL_VERSION
        return ok({
            "protocolVersion": req_proto if isinstance(req_proto, str) else MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": "cotouch",
                "title": "CoTouch - Code Knowledge Graph & Full-Stack Blast Radius Guard",
                "version": __version__,
            },
            "instructions": MCP_SERVER_INSTRUCTIONS,
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": MCP_TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        targs = params.get("arguments") or {}
        ns = argparse.Namespace(
            root=targs.get("root") or default_root,
            graph_dir=default_graph_dir,
            repo=[],
            peer=list(targs.get("peers") or []),
            openapi=list(targs.get("openapi") or []),
            actuator=list(targs.get("actuator") or []),
            mesh_registry=str(targs.get("meshRegistry") or ""),
        )
        try:
            if name in ("cotouch_brief", "deep_graph_brief"):
                from .agent_hooks import record_session_query
                r_p, g_p, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(r_p, g_p, prof, sib)
                res = build_brief(r_p, prof, g_p, sib, targets=list(targs.get("targets") or []), cg=cg, use_diff=bool(targs.get("diff", False)))
                record_session_query(r_p, kind="brief", targets=list(targs.get("targets") or []) + list(res.get("targets") or []))
                return ok({
                    "content": [{"type": "text", "text": res["markdown"]}],
                    "structuredContent": _brief_structured(res),
                    "isError": False,
                })
            if name == "cotouch_route_map":
                from .agent_hooks import record_session_query
                r_p, _, prof, sib = _ctx(ns, required=False)
                only_r = _as_str_list(targs.get("onlyRepos"))
                excl_p = _as_str_list(targs.get("exclude"))
                try:
                    rm_lim = max(0, int(targs.get("limit") if targs.get("limit") is not None else 200))
                except (TypeError, ValueError):
                    rm_lim = 200
                inv = scan_for_audit(r_p, prof, sib, only_repos=only_r)
                res = build_route_map(
                    inv,
                    filter_query=str(targs.get("filter") or ""),
                    include_unused=not bool(targs.get("matchedOnly", False)),
                    max_rows=rm_lim,
                    only_repos=only_r,
                    exclude_prefixes=excl_p,
                    respect_monitored_prefixes=not bool(targs.get("allUnmonitored", False)),
                )
                record_session_query(r_p, kind="route-map")
                return ok({
                    "content": [{"type": "text", "text": res["markdown"]}],
                    "structuredContent": res,
                    "isError": False,
                })
            if name == "cotouch_shape_check":
                from .agent_hooks import record_session_query
                r_p, _, prof, sib = _ctx(ns, required=False)
                only_r = _as_str_list(targs.get("onlyRepos"))
                excl_p = _as_str_list(targs.get("exclude"))
                try:
                    sc_lim = max(0, int(targs.get("limit") if targs.get("limit") is not None else 100))
                except (TypeError, ValueError):
                    sc_lim = 100
                inv = scan_for_audit(r_p, prof, sib, only_repos=only_r)
                res = run_shape_check(
                    inv,
                    filter_query=str(targs.get("filter") or ""),
                    max_mismatches=sc_lim,
                    only_repos=only_r,
                    exclude_prefixes=excl_p,
                    include_ui_heuristics=bool(targs.get("includeUiHeuristics", False)),
                    respect_monitored_prefixes=not bool(targs.get("allUnmonitored", False)),
                )
                record_session_query(r_p, kind="shape-check")
                return ok({
                    "content": [{"type": "text", "text": res["markdown"]}],
                    "structuredContent": res,
                    "isError": False,
                })
            if name == "cotouch_api_impact":
                from .agent_hooks import record_session_query
                tgt = str(targs.get("target") or "").strip()
                if not tgt:
                    return ok({"content": [{"type": "text", "text": "Missing required argument: target"}], "isError": True})
                r_p, _, prof, sib = _ctx(ns, required=False)
                inv = scan(r_p, prof, sib)
                res = run_api_impact(inv, target=tgt)
                record_session_query(r_p, kind="api-impact", targets=[tgt])
                return ok({
                    "content": [{"type": "text", "text": res["markdown"]}],
                    "structuredContent": _api_impact_structured(res, tgt),
                    "isError": False,
                })
            if name == "cotouch_trace":
                from .agent_hooks import record_session_query
                src = str(targs.get("source") or "").strip()
                tgt = str(targs.get("target") or "").strip()
                if not src or not tgt:
                    return ok({"content": [{"type": "text", "text": "Missing required arguments: source and target"}], "isError": True})
                try:
                    raw_depth = int(targs.get("maxDepth") if targs.get("maxDepth") is not None else 8)
                except (TypeError, ValueError):
                    raw_depth = 8
                depth_clamped = max(1, min(16, raw_depth))
                r_p, _, prof, sib = _ctx(ns, required=False)
                inv = scan(r_p, prof, sib)
                res = run_trace(inv, source=src, target=tgt, root=r_p, max_depth=depth_clamped)
                record_session_query(r_p, kind="trace", targets=[src, tgt])
                return ok({
                    "content": [{"type": "text", "text": res["markdown"]}],
                    "structuredContent": res,
                    "isError": False,
                })
            if name in ("cotouch_writers", "deep_graph_writers"):
                from .agent_hooks import record_session_query
                tgt = str(targs.get("target") or "").strip()
                if not tgt:
                    return ok({"content": [{"type": "text", "text": "Missing required argument: target"}], "isError": True})
                r_p, g_p, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(r_p, g_p, prof, sib)
                wres = run_writers_query(g_p, prof, tgt, cg)
                record_session_query(r_p, kind="writers", targets=[tgt])
                structured = _writers_structured(wres, tgt)
                return ok({
                    "content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False, indent=2)}],
                    "structuredContent": structured,
                    "isError": False,
                })
            if name in ("cotouch_check_diff", "deep_graph_check_diff"):
                r_p, g_p, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(r_p, g_p, prof, sib)
                dres = run_check_diff(r_p, prof, g_p, cg, base_ref=str(targs.get("base") or ""), staged_only=bool(targs.get("staged", False)))
                return ok({
                    "content": [{"type": "text", "text": dres["markdown"]}],
                    "structuredContent": _check_diff_structured(dres),
                    "isError": False,
                })
            if name in ("cotouch_verify", "deep_graph_verify"):
                try:
                    r_p, g_p, prof, sib = _ctx(ns, required=True)
                except ProfileError as pex:
                    return ok({
                        "content": [{
                            "type": "text",
                            "text": (
                                f"cotouch_verify requires an initialized docs/cotouch/ governance directory ({pex}). "
                                "For bare repositories without docs/cotouch/, use cotouch_brief, cotouch_shape_check, or cotouch_check_diff instead."
                            ),
                        }],
                        "isError": True,
                    })
                inv = scan(r_p, prof, sib)
                vres = verify(r_p, prof, g_p, sib, stage="strict", inv=inv)
                if targs.get("checkWatermark") and vres["ok"]:
                    st = status(r_p, prof, g_p, sib, inv=inv)
                    if not st["aligned"]:
                        vres["ok"] = False
                        vres["errors"].append(f"WATERMARK_OUT_OF_SYNC: {json.dumps(st.get('checks'), ensure_ascii=False)}")
                out_v = _verify_out(vres, None)
                return ok({
                    "content": [{"type": "text", "text": json.dumps(out_v, ensure_ascii=False, indent=2)}],
                    "structuredContent": out_v,
                    "isError": False,
                })
            return err_rpc(-32601, f"Unknown tool: {name}")
        except Exception as ex:
            return ok({"content": [{"type": "text", "text": f"cotouch error: {ex}"}], "isError": True})
    return err_rpc(-32601, f"Method not found: {method}")


def serve_stdio(default_root: str = ".", default_graph_dir: str = "docs/cotouch",
                in_stream: BinaryIO | None = None, out_stream: BinaryIO | None = None) -> int:
    inp = in_stream or sys.stdin.buffer
    out = out_stream or sys.stdout.buffer
    while True:
        line = inp.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        use_headers = False
        if stripped.lower().startswith(b"content-length:"):
            use_headers = True
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hline = inp.readline()
                if not hline or not hline.strip():
                    break
            raw_body = inp.read(length)
        else:
            raw_body = stripped
        try:
            req = json.loads(raw_body.decode("utf-8"))
        except Exception:
            continue
        resp = handle_mcp_request(req, default_root=default_root, default_graph_dir=default_graph_dir)
        if resp is not None:
            enc = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            if use_headers:
                out.write(f"Content-Length: {len(enc)}\r\n\r\n".encode("ascii") + enc)
            else:
                out.write(enc + b"\n")
            out.flush()
    return 0
