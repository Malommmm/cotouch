# Contributing to `cotouch`

Thank you for contributing to `cotouch`. Every change must preserve the offline native Rust architecture, strict workspace boundaries, and cross-language fingerprint parity:

## 1. Core Invariants

1. **100% Local Offline Native Rust Engine**: `crates/cotouch-core` and `crates/cotouch-cli` must never invoke LLMs or make outbound network calls. Extractor and rule modules (`extractors/`, `check_rules_m2/`, `check_rules_m2.rs`, `export_html.rs`) stay strictly `< 500` lines each.
2. **Root-Only Default Scope**: Bare calls must never traverse `root.parent` unless explicit `--peer` paths are passed.
3. **Frozen Fingerprint Spec v1 & Portable Gates**:
   - `gates/fingerprint_vectors.json` SHA-256 is frozen and verified in `tests/test_repo_hygiene.py`.
   - Rust `fingerprint_v1`, Python (`gates/pytest/test_cotouch_gate.py`), Node (`gates/vitest/cotouchGate.mjs`), and JUnit (`gates/junit/CotouchGateTest.java`) must remain byte-for-byte identical on `gates/fingerprint_vectors.json` (including Unicode code-point path ordering and CRLF normalization).
4. **Zero-Dependency Portable Gates**: `gates/pytest/` uses Python stdlib only; `gates/vitest/` uses Node 18+ built-ins only; `gates/junit/` uses JDK 17 + JUnit 5 + Jackson in test scope.
5. **Single Canonical Skill & Manifest Sync**: Keep `skills/cotouch/SKILL.md` as the single canonical Agent Skills manifest (folder name matching `name: cotouch`, all external URLs `https://`) alongside all 7 synchronized package/plugin manifests and `README.md` / `README.zh-CN.md` (`< 160` lines each).

## 2. Running Verification Locally

```bash
# 1. Format & full Rust workspace tests (warnings denied)
cargo fmt --all -- --check
RUSTFLAGS="-D warnings" cargo test --workspace

# 2. Repository hygiene guardrails (versions, vectors, README length, legacy refs, paths, <500 LOC)
python tests/test_repo_hygiene.py -v

# 3. Cross-language native watermark gates & golden vectors
python gates/pytest/test_cotouch_gate.py -v
node --test gates/vitest/cotouchGate.mjs

# 4. Cross-layer omission benchmark (requires release binary)
cargo build --release -p cotouch-cli
python benchmarks/run_omission_benchmark.py
```
