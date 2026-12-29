# AGENTS.md — cotouch Maintainer & Coding Agent Charter

## 1. Communication & Release Hard Gates
- **Plain Language First ("说人话")**: Lead with direct conclusions, expected real-world impact, and trade-off choices before code details. When >1 product/UX trade-off exists, present 2–3 concise options before writing large diffs.
- **No Unapproved Releases**: NEVER push to `main`, create Git tags, or publish PyPI/npm/GitHub releases unless the user explicitly commands it in the current turn. Stage pre-release verification on a temporary branch (`release/vX.Y.Z`) first.

## 2. Non-Negotiable Architecture & Security Invariants
- **100% Local Offline Native Rust Engine (`v5`)**: Modular native Rust single-binary workspace (`crates/cotouch-core` + `crates/cotouch-cli`), zero LLM API calls, zero outbound network traffic, 100% offline execution. Keep every file under `crates/cotouch-core/src/extractors/`, `crates/cotouch-core/src/check_rules_m2/`, `crates/cotouch-core/src/check_rules_m2.rs`, and `crates/cotouch-cli/src/export_html.rs` strictly `< 500` lines (enforced by `tests/test_repo_hygiene.py`).
- **Root-Only Default Scope**: Bare-repository CLI and MCP calls MUST never traverse or read `root.parent` (`../*`) unless explicit peer paths (`--peer`) are passed. MCP `root` and `export_path` arguments MUST stay confined inside the startup workspace root.
- **Frozen Fingerprint Spec v1**: NEVER alter SHA-256 hashing logic in `fingerprint_v1` or `gates/fingerprint_vectors.json` (verified by SHA-256 lock in `tests/test_repo_hygiene.py`).
- **0.0% `--strict` False-Block Redline**: Only 100% deterministic contract breaks may be `HIGH`. Heuristic or inferred findings stay `MEDIUM`.
- **Subtraction Before Addition**: Before adding a new CLI subcommand, flag, or README section, check whether it can merge into an existing entry point or replace a redundant one. Keep `README.md` and `README.zh-CN.md` strictly `< 160` lines.

## 3. Iron Law I — Class-of-Bug Elimination (`NO POINT FIXES WITHOUT SYMMETRIC SWEEP`)
Every bug report is a symptom of a broader pattern. Before editing code:
1. **Sweep Symmetric Paths Across Modules**:
   - Extractors: `crates/cotouch-core/src/extractors/{jvm_spring,jvm_model,mybatis_xml,py_fastapi,go_web,rust_axum_sqlx,rust_tauri,sfc_vue,sfc_svelte,ts_contracts,ts_nextjs,ts_orm_query,ts_resolver,uniapp,gateway}.rs`
   - Verification Rules: `crates/cotouch-core/src/brief_check.rs` ↔ `crates/cotouch-core/src/check_rules_m2.rs` ↔ `crates/cotouch-core/src/check_rules_m2/{advisory,advisory_static,rbac_ack,server_actions}.rs`
   - Entrypoints & Hooks: `crates/cotouch-cli/src/{main,mcp_stdio,setup_hooks,export_html}.rs` ↔ `hooks/{hooks.json,pre-commit}`
2. **Encode Permanent Guards in `tests/test_repo_hygiene.py` & Rust Tests**:
   - Never rely on prompt memory when a mechanical test can permanently forbid an anti-pattern (e.g., manifest version drift, legacy dead-path refs, machine-local home paths, non-HTTPS `SKILL.md` links, oversized modules, or `README*.md >= 160` lines).

## 4. Iron Law II — Adversarial & Fresh Verification (`NO CLAIMS WITHOUT FRESH EXIT-0`)
- **Hostile Parser Inputs**: Test parser changes against `>300`-char multiline expressions, nested delimiters/lambdas, Java text blocks & char literals, Svelte/Vue `#ifdef` and nested blocks, URL strings beside comments, and UTF-8 Unicode output.
- **Visual Browser Proof**: Any edit to `crates/cotouch-cli/src/export_html.rs` or its embedded HTML/SVG dashboard MUST be inspected in a headless browser at `1440x900` (`0` console errors, `0` overlapping labels).
- **Mandatory Pre-Completion Command Suite**:
  ```bash
  cargo fmt --all -- --check
  RUSTFLAGS="-D warnings" cargo test --workspace
  python tests/test_repo_hygiene.py -v
  python gates/pytest/test_cotouch_gate.py -v
  node --test gates/vitest/cotouchGate.mjs
  python benchmarks/run_omission_benchmark.py
  ```

## 5. Pre-Release Checklist (Only When Explicitly Commanded to Release)
1. Ensure `skills/cotouch/SKILL.md` uses only `https://` external URLs and contains zero retired legacy paths.
2. Sync identical version across all 7 manifests: `Cargo.toml`, `pyproject.toml`, `npm/cotouch/package.json`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `gemini-extension.json`, and update `CHANGELOG.md`.
