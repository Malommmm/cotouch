# Contributing to `cotouch`

Thank you for contributing to `cotouch`. To keep the engine deterministic, portable, and tamper-evident across projects, every change must respect the following invariants:

## 1. Core Invariants

1. **Zero Runtime Dependencies**: `engine/cotouch/` and `gates/` must use only the language standard library (Python 3.10+ stdlib for the engine and Pytest gate; Node 18+ built-ins for `cotouchGate.mjs`; JDK 17 + JUnit 5 + Jackson in test scope for `CotouchGateTest.java`) plus local `git`. Never add PyPI runtime dependencies or network calls.
2. **Zero Project Hardcoding**: Project-specific paths, package prefixes, table names, or sibling repo names belong strictly in `<graphDir>/_meta/project-profile.json`, never in `engine/cotouch/`.
3. **Fingerprint Spec v1 & Schema Compatibility**:
   - Changing `FINGERPRINT_ALGO` (`v1`) invalidates pinned watermarks in downstream repositories and is treated as a major breaking change.
   - Any addition to `project-profile.json` or `graph-state.json` must be backward-compatible with existing v2 files and reflected in `schemas/*.schema.json` and `references/profile-reference.md`.
   - Python (`engine/cotouch/common.py`), Pytest (`gates/pytest/test_cotouch_gate.py`), Node (`gates/vitest/cotouchGate.mjs`), and JUnit (`gates/junit/CotouchGateTest.java`) must remain byte-for-byte identical on `engine/cotouch/fingerprint_vectors.json` (including Unicode code-point path ordering and CRLF normalization).
4. **Agent Plugin & Skill Spec Compliance**: Keep `skills/cotouch/SKILL.md` as the single canonical Agent Skills v1.0.0 manifest (folder name matching `name: cotouch`, self-contained links) alongside root `plugin.json` and `mcp.json`.

## 2. Running Verification Locally

```bash
# 1. Engine & multi-stack E2E regression suite
python tests/test_engine.py -v

# 2. Cross-language native watermark gates & golden vectors
python gates/pytest/test_cotouch_gate.py -v
node --test gates/vitest/cotouchGate.mjs

# 3. Synthetic demo-shop showcase dogfooding
python scripts/cotouch_cli.py verify --root examples/demo-shop --strict-100
```
