# deep-graph

English | [简体中文](README.zh-CN.md)

**Stop "fix one place, forget three" regressions across multi-layer and multi-repo codebases.**

`deep-graph` combines a **deterministic, zero-dependency code & data-contract lineage graph** (`code-graph.json`) with **human/agent-curated domain truth nodes** (`docs/deep-graph/*.md`), guarded by a **three-fingerprint anti-Goodhart watermark gate** and optional **TLA+ formal invariant anchoring**.

- **Zero runtime dependencies**: Pure Python 3.10+ standard library + `git`. No vector database, no network calls, no native build steps.
- **Tool-agnostic**: Works as a standalone CLI (`deep-graph` / `python scripts/deep_graph_cli.py`) and as a native plugin/skill for Antigravity, Claude Code, Codex, Cursor, and Gemini CLI.
- **Anti-Goodhart gates**: Content-addressed fingerprints (`monitoredTree`, `graphContent`, `gateEngine`), mandatory per-node `--ack <node>=<reason>` (with weak/duplicate ack enforcement), explicit `--repin-gate` audit trail, `[AMBIGUOUS:AMB-xxx]` ledger enforcement, and cross-language `fingerprint_vectors.json` for native JUnit / Pytest / Vitest gates.
- **Built-in historical replay benchmark (`eval`)**: Quantifies actual co-change recall, predicted set size, zero-hit rate, and per-role miss distribution with automatic pre/post-graph temporal anti-leakage splits.

---

## Try in 10 Seconds (Included `examples/demo-shop`)

```bash
# No pip install required — pure Python 3.10+ stdlib:
python scripts/deep_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/deep_graph_cli.py query --root examples/demo-shop --writers orders
python scripts/deep_graph_cli.py query --root examples/demo-shop --field orders.total_cents
python scripts/deep_graph_cli.py query --root examples/demo-shop --rule RULE-ORD-01
```

## Quickstart on Your Project (60 Seconds)

```bash
# Optional CLI install (or invoke python scripts/deep_graph_cli.py directly)
pip install -e .

# 1. Assess whether your project warrants a domain graph, then scaffold with auto-detected preset
deep-graph doctor --root /path/to/your-project
deep-graph init --root /path/to/your-project --preset auto

# 2. Scan routes, full-type code & contract graph, READ/WRITE table edges, and auto-draft skeletons
deep-graph scan --root /path/to/your-project --write-code-graph
deep-graph draft --root /path/to/your-project --out-dir /tmp/drafts

# 3. Query blast radius, table writers (for TLA+ modeling), field lineage, or structured rules
deep-graph query --root /path/to/your-project --impact OrderService
deep-graph query --root /path/to/your-project --writers orders
deep-graph query --root /path/to/your-project --field orders.total_amount
deep-graph query --root /path/to/your-project --rule RULE-ORD-01

# 4. Triage a change set into T0 / T1 / T2 risk tiers
deep-graph triage --root /path/to/your-project

# 5. Verify 100% denominator coverage + anchor liveness, then advance watermark
deep-graph verify --root /path/to/your-project --strict-100
deep-graph sync --root /path/to/your-project --advance-watermark --repin-gate "initial bootstrap"

# 6. Measure co-change recall on real git history (with temporal anti-leakage split)
deep-graph eval --root /path/to/your-project --split-at auto
```

## Multi-Agent Installation

- **Antigravity Plugin**: `git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/deep-graph` (discovers `plugin.json` + `skills/deep-graph/SKILL.md`)
- **Claude Code / Codex Skill**: `git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/deep-graph` or `~/.agents/skills/deep-graph` (root `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` also included)
- **Gemini CLI Extension**: `gemini extensions install https://github.com/Malommmm/deep-graph.git` (discovers `gemini-extension.json` -> `SKILL.md`)
- **Vendored inside a project (recommended for CI pinning)**: `python scripts/deep_graph_cli.py vendor --dest <your-repo>/scripts/deep_graph_engine`

---

## Honest Capability Matrix

| Stack / Layer | Precision | What is Extracted |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **Structural (`EXTRACTED`)** | Balanced-delimiter annotation parser (`@RequestMapping` arrays, method attributes, comment stripping; excludes `@ControllerAdvice`), package/import-disambiguated full-type graph (`Controller`, `Service`, `Component/Rule/Guard`, `ReqVO/RespVO/DTO`, `DO/Entity`, `Convert`, `Enum`, `Mapper`, `Job`), `@TableName` / `@TableField` bindings, and direct ORM write calls. |
| **MyBatis Mapper XML & SQL DDL** | **Structural (`EXTRACTED`)** | Natural-version-ordered DDL replay (`CREATE`, `ALTER ADD/DROP/RENAME COLUMN`, `DROP TABLE/VIEW`), `<resultMap>` column-property bindings, `<include refid>` resolution, and statement-level **`READS_TABLE` vs `WRITES_TABLE` vs `LOCKS_TABLE`** separation. |
| **FastAPI / NestJS + Prisma / Go / Vue / React** | **Heuristic (`INFERRED`)** | `APIRouter(prefix=...)` & NestJS/Go route handlers, Prisma `schema.prisma` (`@@map` / `@map`) & SQLAlchemy `__tablename__` / TypeORM `@Entity`, Pydantic/TS DTO interfaces, frontend HTTP calls, and intra-repo TS/Vue/Python module imports (`FE_IMPORTS` / `DEPENDS_ON`). |
| **TLA+ Formal Models (`.tla`)** | **Structural (`EXTRACTED`)** | Module symbols & `Inv_*` safety invariants anchored via `@tla-spec:Model.tla#Inv_*`, auto-escalating future edits to `T2`. |

---

## Relationship to Graphify

`deep-graph` is complementary to [Graphify](https://github.com/Graphify-Labs/graphify):
- **From Graphify's philosophy**: deterministic local extraction, confidence tags (`EXTRACTED` / `INFERRED` / `AMBIGUOUS`), God-Node hub ranking, and zero-CDN interactive `graph.html`.
- **What `deep-graph` adds**: two-axis business truth (`ought` from contracts/decisions vs `is` from code, surfacing `CONTRACT_DRIFT`), project-specific Blast-Radius Radars, READ/WRITE channel export for TLA+ state machines, non-circular three-fingerprint watermark gates, and historical co-change replay evaluation (`eval`).

---

## Repository Layout

- `engine/deep_graph/` — Pure-stdlib Python package (vendorable into target projects via `deep-graph vendor --dest <dir>`).
- `examples/demo-shop/` — Runnable synthetic showcase with Spring + MyBatis + Flyway SQL + TLA+ + 100% verified domain graph.
- `gates/` — Portable zero-dependency native watermark gates (`junit/DeepGraphGateTest.java`, `pytest/test_deep_graph_gate.py`, `vitest/deepGraphGate.mjs`), all verified against shared `fingerprint_vectors.json`.
- `hooks/pre-commit` — Optional 0-token Git pre-commit check (`triage` + `sync --status --require-aligned`).
- `SKILL.md`, `skills/deep-graph/SKILL.md` & `references/` — Agent Skill specification, profile reference, error-code troubleshooting, node templates, and subagent delegation protocol.
- `plugin.json`, `.claude-plugin/`, `.codex-plugin/`, `gemini-extension.json` — Root plugin manifests across AI coding agents.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & multi-stack E2E suite (`python tests/test_engine.py -v`).

## Contributing & Security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
