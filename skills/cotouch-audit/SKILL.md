---
name: cotouch-audit
description: >-
  Day-1 deterministic full-stack API contract audit, route-map, DTO-to-Vue response
  shape-check, cross-stack path trace, and multi-repo microservice mesh (0 LLM tokens,
  no git diff required). Use when asked to trace an API flow from frontend UI/hooks
  through Vite/Nginx/Spring-Cloud-Gateway rewrites to backend handlers and DB tables,
  find 404 orphan frontend calls or existing DTO/UI field mismatches, or map a
  multi-repo cluster (Gateway + N Microservices + M Frontends).
---

# cotouch-audit

Zero-token, read-only full-stack contract audit and API-flow tracing powered by the local `cotouch` deterministic graph engine (no grep guesswork, no LLM indexing tokens, works on bare repositories without any git diff).

## When to Run This Skill

- *"Trace how this frontend page or API call reaches the backend handler, database tables, and background jobs."*
- *"Audit our frontend and backend repos for broken 404 API calls, unused endpoints, or DTO-to-Vue field mismatches."*
- *"What breaks if we change `POST /order/cancelUserOrder` or rename a field on `OrderRespVO`?"*
- *"Map cross-repo HTTP, gRPC, MQ, and shared-table contracts across our gateway, microservices, and frontend repos."*

## Core Audit Commands

Run against any single repo, monorepo, or separated dual/multi-repo workspace (gateway/proxy rewrites from `vite.config.*`, `vue.config.*`, Spring Cloud Gateway YAML, and Nginx `.conf` are parsed automatically):

1. **Full-stack API route map & 404 orphan frontend call detector (`route-map`)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py route-map --root <repo> [--peer <sibling-repo>] [--only-repo <alias>] [--exclude <prefix>] [--filter <path-or-module>] [--format json --limit 0] [--openapi openapi.json] [--actuator actuator-mappings.json]
   ```
   Outputs `Frontend UI Component -> API Client/Hook -> Gateway Rewrite -> Backend Controller#method -> Services -> DB Tables & @Scheduled/MQ Bypass Writers`, `Orphan Frontend HTTP Calls (404 Candidates)`, and honest `coverage` telemetry (`frontendApiExtractionRate`, `unresolvedHttpCalls`, `customApiFactoryCalls`, and `LOW_FE_EXTRACTION` warnings).

2. **Day-1 whole-repo DTO/Schema <-> Frontend response-shape check (`shape-check`)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py shape-check --root <repo> [--peer <sibling-repo>] [--only-repo <alias>] [--exclude <prefix>] [--include-ui-heuristics] [--limit 100] [--strict]
   ```
   Defaults to high-signal TypeScript interface checks (`TS_INTERFACE_FIELD_MISMATCH`), `ORPHAN_FRONTEND_CALL`, and inline `PERMISSION_CODE_MISMATCH` without needing uncommitted `git diff` changes. Pass `--include-ui-heuristics` only when intentionally auditing Vue/React template receivers (`UI_TEMPLATE_FIELD_MISMATCH`). Respects `project-profile.json` sibling `monitoredPrefixes` automatically (override via `--all-unmonitored`).

3. **Pre-change API endpoint risk dossier (`api-impact`)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py api-impact --root <repo> "<METHOD /path | /path | Controller>"
   ```
   Reports deterministic `HIGH`/`MEDIUM`/`LOW` risk, downstream UI consumers, query keys/stores, permissions, gateway rewrites, DB tables, bypass jobs, and active shape mismatches.

4. **Shortest cross-stack path trace (`trace`)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py trace --root <repo> <source-file-or-symbol> <target-table-or-job-or-route>
   ```
   Prints exact hop-by-hop typed edges connecting any two nodes across frontend views, HTTP rewrites, backend services, gRPC `.proto` stubs, DB tables, and bypass writers.

5. **Multi-repo microservice contract mesh (`mesh`)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py mesh sync --repos gw=../gateway,order=../order-svc,pay=../pay-svc,web=../admin-web
   python <plugin-root>/scripts/cotouch_cli.py mesh impact --target "<route-or-table-or-service>"
   python <plugin-root>/scripts/cotouch_cli.py mesh status
   ```

## Hybrid Two-Stage Audit Protocol (Engine Catalog + Project-Tailored Verification)

Static regex/AST extractors cannot predict every custom wrapper factory, merged frontend ViewModel, or standalone permission table. Follow this discipline to avoid both false security and false-positive noise:

1. **Scope Before Scanning**: On large multi-repo or scaffold-heavy workspaces, pass `--only-repo <alias>` (always keeps `primary`, skips unselected sibling repos on cold scans) and `--exclude <prefix>` (e.g. `--exclude admin:api/mall/,crm/`) so unused scaffold modules do not bloat latency or truncation caps. For routine edits to a single feature, use fast targeted `brief` / `api-impact` / `check-diff` instead of whole-repo scans.
2. **Check `blindSpots` & Coverage Warnings First**: Always inspect `blindSpots` (`RAW_RESPONSE_WRAPPER`, `LOW_FE_EXTRACTION`, `AMBIGUOUS_MULTI_BACKEND_ROUTE`) and `coverage.warnings` (`LOW_FE_EXTRACTION`, `LOW_FE_PERMISSION_COVERAGE`) before reporting results. **Never treat `orphanFrontendCalls: 0`, `fieldMismatches: 0`, or `permissionMismatches: 0` as clean** when `blindSpots` or coverage warnings are active.
3. **Reuse Engine JSON & Heuristic FE Leads for Project-Tailored Scripts**: When custom request factories (`create*Api(...)`), dynamic URL builders, or decoupled permission files (`src/config/*.ts`, SQL menu seeds) are present:
   - Start from `heuristicFrontendCandidates` (`[HEURISTIC]` FTS5 leads attached automatically when `LOW_FE_EXTRACTION` fires) alongside the deterministic backend catalog: `route-map --format json --limit 0` (complete backend endpoints, methods, handlers, DTOs) and `shape-check --format json` (`backendPermissions`).
   - Sample 1–2 frontend API/config files to observe the repo's exact convention, then run a short 30–60 line project-tailored Python script in `<scratch>/` joining your tailored frontend extractor against `cotouch`'s backend JSON catalog.
4. **Semantically Filter UI Heuristics**: If you opt into `--include-ui-heuristics`, inspect candidate `.vue`/`.tsx` files before flagging bugs—filter out frontend-merged ViewModels (`computed` aggregates) and nested child-array objects.

Full documentation: [cotouch README](https://github.com/Malommmm/cotouch/blob/main/README.md) · [CHANGELOG](https://github.com/Malommmm/cotouch/blob/main/CHANGELOG.md)
