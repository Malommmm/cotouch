# Contributing to `domain-graph`

Thank you for contributing to `domain-graph`. To keep the engine deterministic, portable, and tamper-evident across projects, every change must respect the following invariants:

## 1. Core Invariants

1. **Zero Runtime Dependencies**: `engine/domain_graph/` and `gates/` must use only the language standard library (Python 3.10+ stdlib for the engine and Pytest gate; Node 18+ built-ins for `domainGraphGate.mjs`; JDK 17 + JUnit 5 + Jackson in test scope for `DomainGraphGateTest.java`) plus local `git`. Never add PyPI runtime dependencies or network calls.
2. **Zero Project Hardcoding**: Project-specific paths, package prefixes, table names, or sibling repo names belong strictly in `<graphDir>/_meta/project-profile.json`, never in `engine/domain_graph/`.
3. **Fingerprint Spec v1 & Schema Compatibility**:
   - Changing `FINGERPRINT_ALGO` (`v1`) invalidates pinned watermarks in downstream repositories and is treated as a major breaking change.
   - Any addition to `project-profile.json` or `graph-state.json` must be backward-compatible with existing v2 files and reflected in `schemas/*.schema.json` and `references/profile-reference.md`.
   - Python (`engine/domain_graph/common.py`), Pytest (`gates/pytest/test_domain_graph_gate.py`), Node (`gates/vitest/domainGraphGate.mjs`), and JUnit (`gates/junit/DomainGraphGateTest.java`) must remain byte-for-byte identical on `engine/domain_graph/fingerprint_vectors.json` (including Unicode code-point path ordering and CRLF normalization).
4. **Skill Sync**: Keep root `SKILL.md` and `skills/domain-graph/SKILL.md` aligned so standalone skill clones and root plugin installs expose identical workflows.

## 2. Running Verification Locally

```bash
# 1. Engine & multi-stack E2E regression suite
python tests/test_engine.py -v

# 2. Cross-language native watermark gates & golden vectors
python gates/pytest/test_domain_graph_gate.py -v
node --test gates/vitest/domainGraphGate.mjs

# 3. Synthetic demo-shop showcase dogfooding
python scripts/domain_graph_cli.py verify --root examples/demo-shop --strict-100
```
