## Summary

- What problem or scanner/gate gap does this PR solve?

## Checklist

- [ ] **Zero runtime dependencies**: Uses only Python 3.10+ stdlib (and Node 18+ / JDK 17 test stdlib for portable gates).
- [ ] **Zero project hardcoding**: Project-specific facts remain strictly in `project-profile.json`.
- [ ] **Tests & golden vectors pass**:
  - `python tests/test_engine.py -v`
  - `python gates/pytest/test_deep_graph_gate.py -v`
  - `node --test gates/vitest/deepGraphGate.mjs`
  - `python scripts/deep_graph_cli.py verify --root examples/demo-shop --strict-100`
- [ ] **Docs & schemas synced** (if profile/state keys or `SKILL.md` changed, updated both `SKILL.md` and `skills/deep-graph/SKILL.md`).
