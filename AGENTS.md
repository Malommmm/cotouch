# AGENTS.md — cotouch Maintainer & Coding Agent Charter

## 1. Communication & Release Hard Gates
- **Plain Language First ("说人话")**: Lead with direct conclusions, expected real-world impact, and trade-off choices before code details. When >1 product/UX trade-off exists, present 2–3 concise options before writing large diffs.
- **No Unapproved Releases**: NEVER push to `main`, create Git tags, or publish GitHub/PyPI releases unless the user explicitly commands it in the current turn. Stage pre-release verification on a temporary branch (`release/vX.Y.Z`) first.

## 2. Non-Negotiable Architecture & Security Invariants
- **100% Local Offline Native Rust Engine (`v5` Branch)**: Modular native Rust single-binary workspace (`crates/cotouch-core` + `crates/cotouch-cli`, `< 500` LOC per `extractors/*.rs` module; legacy `Pure Python 3.10+ Stdlib Only` constraint retired on `v5`), zero LLM API calls, 100% offline execution. During M1, existing `engine/cotouch/*.py`, `gates/`, and root `pyproject.toml` remain frozen untouched.
- **Root-Only Default Scope**: Bare-repository CLI and MCP calls MUST never traverse or read `root.parent` (`../*`) unless explicit peer paths (`--peer`, `--repo`, `COTOUCH_PEERS`, `--mesh-registry`, or `--discover-peers`) are passed.
- **Frozen Fingerprint Spec v1**: NEVER alter SHA-256 hashing logic in `engine/cotouch/watermark.py` or `gates/fingerprint_vectors.json`.
- **0.0% `--strict` False-Block Redline**: Only 100% deterministic contract breaks may be `HIGH`. Heuristic/inferred findings stay `MEDIUM` or `blindSpots` handoffs.
- **Subtraction Before Addition**: Before adding a new CLI subcommand, flag, or README section, check whether it can merge into an existing entry point or replace a redundant one. Keep `README.md` and `README.zh-CN.md` under 160 lines.

## 3. Iron Law I — Class-of-Bug Elimination (`NO POINT FIXES WITHOUT SYMMETRIC SWEEP`)
Every bug report is a symptom of a broader pattern. Before editing code:
1. **Sweep Symmetric Paths Across Modules**:
   - Extractors & Rewrites: `scan.py` ↔ `contracts.py` ↔ `channels.py` ↔ `gateway.py`
   - Graph & FTS5 Ranking: `query.py` ↔ `brief.py` ↔ `lexical.py` ↔ `store.py`
   - Whole-Repo Audit & Diff Gate: `audit.py` (`route-map` / `shape-check` / `mesh`) ↔ `check_diff.py`
   - Entrypoints & Hooks: `cli.py` ↔ `mcp_server.py` ↔ `agent_hooks.py`
2. **Encode Permanent AST / Parity Guards in `tests/test_engine.py`**:
   - Never rely on prompt memory when a mechanical test in `tests/test_engine.py` can permanently forbid an anti-pattern (e.g., bare `.startswith()` on method prefixes, `subprocess` text mode missing `encoding="utf-8"`, `skills/` vs `engine/cotouch/bundled_skills/` drift, broken links in `skills/*/SKILL.md`, or `root-only` boundary leaks).

## 4. Iron Law II — Adversarial & Fresh Verification (`NO CLAIMS WITHOUT FRESH EXIT-0`)
- **Hostile Parser Inputs**: Test every parser/regex change against `>300`-char multiline expressions, nested `(...)` / lambdas with `;`, Java `"""..."""` text blocks & `')'` char literals, JS URL strings (`http://`, `//host/...`) beside real `//` comments, and UTF-8 Unicode output.
- **Visual Browser Proof**: Any edit to `export_html.py` or `graph_template.html` MUST be inspected in a headless browser at `1440x900` (`0` console errors, `0` overlapping pill labels).
- **Mandatory Pre-Completion Command Suite**:
  ```bash
  python3 tests/test_engine.py
  python3 gates/pytest/test_cotouch_gate.py -v && node --test gates/vitest/cotouchGate.mjs
  python3 scripts/cotouch_cli.py verify --root examples/demo-shop --strict-100
  python3 benchmarks/run_omission_benchmark.py
  ```

## 5. Pre-Release Checklist (Only When Explicitly Commanded to Release)
1. Copy `skills/{cotouch,cotouch-audit,cotouch-curate}/SKILL.md` → `engine/cotouch/bundled_skills/*/SKILL.md` (byte-identical; all external links in `skills/*/SKILL.md` must use `https://` for `@microsoft/vally` `valid-refs` compliance).
2. Sync identical version across all 6 files: `engine/cotouch/__init__.py`, `pyproject.toml`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `gemini-extension.json`, and update `CHANGELOG.md`.
