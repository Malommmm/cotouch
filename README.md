# domain-graph

English | [简体中文](README.zh-CN.md)

**Stop "fix one place, forget three" regressions across multi-layer and multi-repo codebases.**

`domain-graph` combines a **deterministic, zero-dependency code & data-contract lineage graph** (`code-graph.json`) with **human/agent-curated domain truth nodes** (`docs/domain-graph/*.md`), guarded by a **three-fingerprint anti-Goodhart watermark gate** and optional **TLA+ formal invariant anchoring**.

- **Zero runtime dependencies**: Pure Python 3.10+ standard library + `git`. No vector database, no network calls, no native build steps.
- **Tool-agnostic**: Works as a standalone CLI (`domain-graph` / `python scripts/domain_graph_cli.py`) and as a native plugin/skill for Antigravity, Claude Code, Codex, Cursor, and Gemini CLI.
- **Anti-Goodhart gates**: Content-addressed fingerprints (`monitoredTree`, `graphContent`, `gateEngine`), mandatory per-node `--ack <node>=<reason>` (with weak/duplicate ack enforcement), explicit `--repin-gate` audit trail, `[AMBIGUOUS:AMB-xxx]` ledger enforcement, and cross-language `fingerprint_vectors.json` for native JUnit / Pytest / Vitest gates.
- **Built-in historical replay benchmark (`eval`)**: Quantifies actual co-change recall, predicted set size, zero-hit rate, and per-role miss distribution with automatic pre/post-graph temporal anti-leakage splits.

---

## Try in 10 Seconds (Included `examples/demo-shop`)

```bash
# No pip install required — pure Python 3.10+ stdlib:
python scripts/domain_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/domain_graph_cli.py query --root examples/demo-shop --writers orders
python scripts/domain_graph_cli.py query --root examples/demo-shop --field orders.total_cents
python scripts/domain_graph_cli.py query --root examples/demo-shop --rule RULE-ORD-01
```

## Quickstart on Your Project (60 Seconds)

```bash
# Optional CLI install (or invoke python scripts/domain_graph_cli.py directly)
pip install -e .

# 1. Assess whether your project warrants a domain graph, then scaffold with auto-detected preset
domain-graph doctor --root /path/to/your-project
domain-graph init --root /path/to/your-project --preset auto

# 2. Scan routes, full-type code & contract graph, READ/WRITE table edges, and auto-draft skeletons
domain-graph scan --root /path/to/your-project --write-code-graph
domain-graph draft --root /path/to/your-project --out-dir /tmp/drafts

# 3. Query blast radius, table writers (for TLA+ modeling), field lineage, or structured rules
domain-graph query --root /path/to/your-project --impact OrderService
domain-graph query --root /path/to/your-project --writers orders
domain-graph query --root /path/to/your-project --field orders.total_amount
domain-graph query --root /path/to/your-project --rule RULE-ORD-01

# 4. Triage a change set into T0 / T1 / T2 risk tiers
domain-graph triage --root /path/to/your-project

# 5. Verify 100% denominator coverage + anchor liveness, then advance watermark
domain-graph verify --root /path/to/your-project --strict-100
domain-graph sync --root /path/to/your-project --advance-watermark --repin-gate "initial bootstrap"

# 6. Measure co-change recall on real git history (with temporal anti-leakage split)
domain-graph eval --root /path/to/your-project --split-at auto
```

## Multi-Agent Installation

- **Antigravity Plugin**: `git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/domain-graph` (discovers `plugin.json` + `skills/domain-graph/SKILL.md`)
- **Claude Code / Codex Skill**: `git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/domain-graph` or `~/.agents/skills/domain-graph` (root `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` also included)
- **Gemini CLI Extension**: `gemini extensions install https://github.com/Malommmm/deep-graph.git` (discovers `gemini-extension.json` -> `SKILL.md`)
- **Vendored inside a project (recommended for CI pinning)**: `python scripts/domain_graph_cli.py vendor --dest <your-repo>/scripts/domain_graph_engine`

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

`domain-graph` is complementary to [Graphify](https://github.com/Graphify-Labs/graphify):
- **From Graphify's philosophy**: deterministic local extraction, confidence tags (`EXTRACTED` / `INFERRED` / `AMBIGUOUS`), God-Node hub ranking, and zero-CDN interactive `graph.html`.
- **What `domain-graph` adds**: two-axis business truth (`ought` from contracts/decisions vs `is` from code, surfacing `CONTRACT_DRIFT`), project-specific Blast-Radius Radars, READ/WRITE channel export for TLA+ state machines, non-circular three-fingerprint watermark gates, and historical co-change replay evaluation (`eval`).

---

## Repository Layout

- `engine/domain_graph/` — Pure-stdlib Python package (vendorable into target projects via `domain-graph vendor --dest <dir>`).
- `examples/demo-shop/` — Runnable synthetic showcase with Spring + MyBatis + Flyway SQL + TLA+ + 100% verified domain graph.
- `gates/` — Portable zero-dependency native watermark gates (`junit/DomainGraphGateTest.java`, `pytest/test_domain_graph_gate.py`, `vitest/domainGraphGate.mjs`), all verified against shared `fingerprint_vectors.json`.
- `hooks/pre-commit` — Optional 0-token Git pre-commit check (`triage` + `sync --status --require-aligned`).
- `SKILL.md`, `skills/domain-graph/SKILL.md` & `references/` — Agent Skill specification, profile reference, error-code troubleshooting, node templates, and subagent delegation protocol.
- `plugin.json`, `.claude-plugin/`, `.codex-plugin/`, `gemini-extension.json` — Root plugin manifests across AI coding agents.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & multi-stack E2E suite (`python tests/test_engine.py -v`).

## Contributing & Security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
