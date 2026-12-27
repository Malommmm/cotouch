---
name: cotouch-curate
disable-model-invocation: true
description: >-
  Manual Level-1/2 `docs/cotouch/` Governance Vault & Knowledge Factory Curator
  workflow (`doctor`, `init`, `draft`, `verify --strict-100`, `sync --advance-watermark`,
  `prune`, `flags`, `eval`, and safe node retirement). Invoke explicitly via
  `/cotouch-curate` when initializing a core-domain contract vault, advancing
  watermarks, or running periodic doc hygiene.
---

# cotouch-curate

Manages the optional **Level-1/2 `docs/cotouch/` Contract Vault** (for the 5% high-risk settlement/state-machine modules) and decouples **working agents (sensors)** from **knowledge maintenance (curators)** so long-term graphs never rot into append-only noise.

```bash
# Resolve <cotouch> launcher in priority order:
# 1. cotouch   |   2. python <plugin-root>/scripts/cotouch_cli.py   |   3. uvx cotouch
```

## 1. Initializing or Maintaining a `docs/cotouch/` Vault (Modes A / B / C)

- **Initialize (Mode A — only when user explicitly requests persistent `docs/cotouch/` CI gates)**:
  1. `<cotouch> doctor --root <repo>` → confirm scope with user → `<cotouch> init --root <repo> [--preset auto] [--peer <explicit-peer>]` (set `"watermarkMode": "structural"` in `_meta/project-profile.json` for conflict-free team PRs).
  2. `<cotouch> scan --root <repo> --write-code-graph` + `<cotouch> draft --root <repo> --out-dir <scratch>/drafts` to bootstrap high-cohesion nodes (`20–60` nodes, separating **Ought** business rules `RULE-*` from **Is** code anchors `@be-*`/`@fe-*`/`@tla-spec:*`).
  3. `<cotouch> verify --root <repo> --strict-100` → `<cotouch> sync --root <repo> --advance-watermark --repin-gate "<user approval + reason>"`.
- **Routine Watermark Sync (Mode B)**:
  - Pre-edit: `<cotouch> triage --root <repo>` (`T0` skip radar; `T1` check impacted node radar; `T2` full radar + `.tla` formal invariant verification).
  - Post-edit: `<cotouch> fix-anchors --root <repo> [--apply]` (on renames) → update impacted nodes (or explicit per-node `--ack <node>=<specific reason>`, never bulk rubber-stamp) → `<cotouch> verify --root <repo> --strict-100` → `<cotouch> sync --root <repo> --advance-watermark`.
- **Engine Vendoring (Mode C)**:
  - Upgrade vendored copies exclusively via `<cotouch> vendor --dest <engineDir>` + user-approved `--repin-gate` (never hand-edit vendored engine files or weaken profile rules to pass gates).

## 2. During Feature Work (Working Agent = 1-Second Sensor)

When hitting a stale rule, custom HTTP wrapper gap, false positive, or bloated node mid-task, **do NOT stall feature delivery** — drop a structured flag:

```bash
<cotouch> flag --root <repo> \
  --kind <gap|stale-rule|false-positive|custom-factory|bypass|bloat|other> \
  --target <node-or-file-or-rule> \
  --note "<concise factual observation>"
```

## 3. Periodic Curator Pass (Subtraction & Hygiene PR)

```bash
<cotouch> prune --root <repo> [--prune-learned-rules]
<cotouch> flags --root <repo>
<cotouch> eval  --root <repo> [--learn-rules] [--apply-rules] [--max-fp-rate 0.02] [--min-support 2]
```

1. **TTL & Truth Separation**: Resolve overdue `PENDING_DEPLOY` / `PROVISIONAL_RULE` / `DEFERRED` items (`review_by: YYYY-MM-DD`) and purge expired `suppressions`.
2. **Split Bloated / High-Churn Nodes**: Refactor nodes exceeding `250` lines or anchor density `>= 0.85/line` (`fix-anchors --advise-density`).
3. **Safe Node Retirement**: Run `<cotouch> prune --root <repo> --retire <subdir/node.md>`, migrate remaining unique anchors/rules and inbound `[[wikilinks]]`, then delete cleanly.
4. **Rule Learning & Pruning**: Run `cotouch eval --learn-rules --apply-rules` to mine historical omission pairs and validate rules via CEGIS replay into `.cotouch/learned-rules.json`; use `cotouch prune --prune-learned-rules` to remove dampened or dead-glob rules.
5. **Resolve Flags & Gate**: Close triaged flags (`<cotouch> flags --root <repo> --resolve <FLG-ID> --resolution "..."`), verify with `verify --strict-100`, and hand off for human review.

References: [Governance Vault Guide](https://github.com/Malommmm/cotouch/blob/main/docs/governance-vault.md) · [Profile & Fingerprint Spec v1](https://github.com/Malommmm/cotouch/blob/main/references/profile-reference.md) · [Node Templates & Anchors](https://github.com/Malommmm/cotouch/blob/main/references/node-templates-and-anchors.md) · [Error Codes](https://github.com/Malommmm/cotouch/blob/main/references/error-codes.md)
