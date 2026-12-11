---
name: cotouch-curate
description: >-
  Periodic Knowledge Factory Curator workflow for cotouch graphs (`prune`, `flags`,
  `eval`, and safe node retirement). Use periodically, before releases, or when asked
  to clean up stale `PENDING_DEPLOY`/`PROVISIONAL_RULE` statuses, split bloated or
  high-churn `--ack` nodes, resolve working-agent `flags.jsonl` signals, or safely
  delete/merge obsolete documentation nodes without breaking `verify --strict-100`.
---

# cotouch-curate

Decouples **working agents (sensors)** from **knowledge maintenance (curators)** so long-term domain graphs never rot into bloated, append-only noise.

## 1. During Feature Work (Working Agent = Sensor Only)

When a working agent hits a stale rule, custom HTTP wrapper gap, ViewModel false positive, or bloated node mid-task, **do NOT stall the feature or append sprint progress into long-term nodes**. Drop a 1-second structured flag instead:

```bash
python <plugin-root>/scripts/cotouch_cli.py flag --root <repo> \
  --kind <gap|stale-rule|false-positive|custom-factory|bypass|bloat|other> \
  --target <node-or-file-or-rule> \
  --note "<concise factual observation>"
```

## 2. During Periodic Curation (Curator Pass -> One Human-Reviewed PR)

Run the read-only hygiene & governance audit first:

```bash
python <plugin-root>/scripts/cotouch_cli.py prune --root <repo>
python <plugin-root>/scripts/cotouch_cli.py flags --root <repo>
python <plugin-root>/scripts/cotouch_cli.py eval  --root <repo>
```

Then apply disciplined **subtraction and promotion** in a single reviewable PR:

1. **Enforce State vs. Knowledge Separation (TTL Cleanup)**:
   - Long-term nodes (`capabilities/`, `flows/`, `lineage/`, `infra/`) store durable truth (`ACTIVE`, `LEGACY_COMPAT`, `CONTRACT_DRIFT`).
   - For every `OVERDUE` or `MISSING_REVIEW_DATE` `PENDING_DEPLOY`, `PROVISIONAL_RULE`, `DEFERRED`, or `BLOCKED_EXTERNAL` item reported by `prune` / `verify`: either **verify against code and promote to `ACTIVE`**, **move ephemeral delivery status to `ledgers/` with an explicit `review_by: YYYY-MM-DD`**, or **delete it**.
   - Delete every expired entry under `suppressions` in `_meta/project-profile.json`.
2. **Prune & Split Bloated / High-Churn Nodes (Fight Context Dilution)**:
   - Inspect `bloatedNodes` (`>250` lines, `>18KB`, or anchor density `>= 0.85/line`) and `highChurnAckNodes` (repeatedly `--ack`ed without content edits).
   - Strip pure anchor-dump checklists into concise semantic tables, or split over-broad nodes along real domain boundaries.
3. **Safe Deletion / Merging (`prune --retire`)**:
   - Before deleting or merging an obsolete node, run:
     ```bash
     python <plugin-root>/scripts/cotouch_cli.py prune --root <repo> --retire <subdir/node.md>
     ```
   - Migrate or confirm code-removal of every `uniqueAnchorsToMigrateOrConfirmDeleted` item and `rulesToMigrateOrRetire`, update every `inboundWikilinks` caller, then delete the node cleanly.
4. **Close the Loop on Working-Agent Flags**:
   - Triage each open `FLG-*` item from `cotouch flags` (promote verified gaps into radar checkpoints / rules / `project-profile.json`, or dismiss obsolete flags) and close it:
     ```bash
     python <plugin-root>/scripts/cotouch_cli.py flags --root <repo> --resolve <FLG-ID> --resolution "<what changed>"
     ```
5. **Gate & Hand Off for Human Review**:
   - Run `verify --strict-100` and `sync --status` (never auto-advance or weaken gates without approval). Present the pruned diff summary for human sign-off.
