# domain-graph

**Stop "fix one place, forget three" regressions across multi-layer and multi-repo codebases.**

`domain-graph` combines a **deterministic, zero-dependency code & data-contract lineage graph** (`code-graph.json`) with **human/agent-curated domain truth nodes** (`docs/domain-graph/*.md`), guarded by a **three-fingerprint anti-Goodhart watermark gate** and optional **TLA+ formal invariant anchoring**.

- **Zero runtime dependencies**: Pure Python 3.10+ standard library + `git`. No vector database, no network calls, no native build steps.
- **Tool-agnostic**: Works as a standalone CLI (`domain-graph` / `python scripts/domain_graph_cli.py`) and as an Agent Skill (`SKILL.md`) for Claude Code, Codex, Antigravity, Cursor, and Gemini CLI.
- **Anti-Goodhart gates**: Content-addressed fingerprints (`monitoredTree`, `graphContent`, `gateEngine`), mandatory per-node `--ack <node>=<reason>`, explicit `--repin-gate` audit trail, `[AMBIGUOUS:AMB-xxx]` ledger enforcement, and cross-language `fingerprint_vectors.json` for native JUnit / Pytest / Vitest gates.
- **Built-in historical replay benchmark (`eval`)**: Quantifies actual co-change recall, predicted set size, zero-hit rate, and per-role miss distribution with automatic pre/post-graph temporal anti-leakage splits.

---

## Quickstart (60 Seconds)

```bash
# Optional editable install (or invoke python scripts/domain_graph_cli.py directly)
pip install -e .

# 1. Scaffold docs/domain-graph/ and _meta/project-profile.json
domain-graph init --root /path/to/your-project

# 2. Scan routes, full-type code & contract graph, READ/WRITE table edges, and state hotspots
domain-graph scan --root /path/to/your-project --write-code-graph

# 3. Query blast radius, table writers (for TLA+ modeling), or field lineage
domain-graph query --root /path/to/your-project --impact OrderService
domain-graph query --root /path/to/your-project --writers orders
domain-graph query --root /path/to/your-project --field orders.total_amount

# 4. Triage a change set into T0 / T1 / T2 risk tiers
domain-graph triage --root /path/to/your-project

# 5. Verify 100% denominator coverage + anchor liveness, then advance watermark
domain-graph verify --root /path/to/your-project --strict-100
domain-graph sync --root /path/to/your-project --advance-watermark --repin-gate "initial bootstrap"

# 6. Measure co-change recall on real git history (with temporal anti-leakage split)
domain-graph eval --root /path/to/your-project --split-at auto
```

---

## Honest Capability Matrix

| Stack / Layer | Precision | What is Extracted |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **Structural (`EXTRACTED`)** | Balanced-delimiter annotation parser (`@RequestMapping` arrays, method attributes, comment stripping; excludes `@ControllerAdvice`), package/import-disambiguated full-type graph (`Controller`, `Service`, `Component/Rule/Guard`, `ReqVO/RespVO/DTO`, `DO/Entity`, `Convert`, `Enum`, `Mapper`, `Job`), `@TableName` / `@TableField` bindings, and direct ORM write calls. |
| **MyBatis Mapper XML & SQL DDL** | **Structural (`EXTRACTED`)** | Natural-version-ordered DDL replay (`CREATE`, `ALTER ADD/DROP/RENAME COLUMN`, `DROP TABLE/VIEW`), `<resultMap>` column-property bindings, `<include refid>` resolution, and statement-level **`READS_TABLE` vs `WRITES_TABLE`** separation. |
| **FastAPI / NestJS / Go / Vue / React** | **Heuristic (`INFERRED`)** | Route decorators, SQLAlchemy `__tablename__` / TypeORM `@Entity`, Pydantic/TS DTO interfaces, frontend HTTP calls, and intra-repo TS/Vue/Python module imports (`FE_IMPORTS` / `DEPENDS_ON`). |
| **TLA+ Formal Models (`.tla`)** | **Structural (`EXTRACTED`)** | Module symbols & `Inv_*` safety invariants anchored via `@tla-spec:Model.tla#Inv_*`, auto-escalating future edits to `T2`. |

---

## Relationship to Graphify

`domain-graph` is complementary to [Graphify](https://github.com/Graphify-Labs/graphify):
- **From Graphify's philosophy**: deterministic local extraction, confidence tags (`EXTRACTED` / `INFERRED` / `AMBIGUOUS`), God-Node hub ranking, and zero-CDN interactive `graph.html`.
- **What `domain-graph` adds**: two-axis business truth (`ought` from contracts/decisions vs `is` from code, surfacing `CONTRACT_DRIFT`), project-specific Blast-Radius Radars, READ/WRITE channel export for TLA+ state machines, non-circular three-fingerprint watermark gates, and historical co-change replay evaluation (`eval`).

---

## Repository Layout

- `engine/domain_graph/` — Pure-stdlib Python package (also vendorable into target projects via `domain-graph vendor --dest <dir>`).
- `gates/` — Portable zero-dependency native watermark gates (`junit/DomainGraphGateTest.java`, `pytest/test_domain_graph_gate.py`, `vitest/domainGraphGate.mjs`), all verified against shared `fingerprint_vectors.json`.
- `hooks/pre-commit` — Optional 0-token Git pre-commit check (`triage` + `sync --status --require-aligned`).
- `plugins/` — Multi-agent plugin descriptors for Claude Code, Codex, Antigravity, and Gemini CLI.
- `SKILL.md` & `references/` — Agent Skill specification, profile reference, error-code troubleshooting, node templates, and subagent delegation protocol.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & multi-stack E2E suite (`python tests/test_engine.py -v`).

## License

Apache-2.0. See [LICENSE](LICENSE).
