## Summary

- What problem or extractor/contract-rule gap does this PR solve?

## Checklist

- [ ] **100% local offline native Rust engine**: Changes stay inside `crates/cotouch-core` / `crates/cotouch-cli` (no LLM calls, no outbound network calls, extractor and rule modules `< 500` lines).
- [ ] **Root-only boundary & frozen Fingerprint Spec v1**: No traversal of `root.parent` without explicit `--peer`; `gates/fingerprint_vectors.json` SHA-256 unchanged.
- [ ] **Verification suite passes**:
  - `cargo fmt --all -- --check`
  - `RUSTFLAGS="-D warnings" cargo test --workspace`
  - `python tests/test_repo_hygiene.py -v`
  - `python gates/pytest/test_cotouch_gate.py -v`
  - `node --test gates/vitest/cotouchGate.mjs`
  - `python benchmarks/run_omission_benchmark.py`
- [ ] **Docs & manifests synced**: `skills/cotouch/SKILL.md` remains the single canonical skill (all external links `https://`), `README.md` / `README.zh-CN.md` stay `< 160` lines, and all 7 manifest versions match when bumping.
