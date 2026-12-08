<p align="center">
  <img src="assets/logo.svg" width="96" height="96" alt="deep-graph logo"/>
</p>

<h1 align="center">deep-graph</h1>

<p align="center">
  <b>Stop "fix one place, forget three" regressions across multi-layer and multi-repo codebases.</b>
  <br/>
  Zero-dependency code &amp; data-contract lineage + two-axis business truth + anti-Goodhart CI watermark gates + TLA+ state-machine bridge for AI coding agents.
</p>

<p align="center">
  <a href="README.md"><b>English</b></a> &nbsp;&middot;&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/Malommmm/deep-graph/actions/workflows/ci.yml"><img src="https://github.com/Malommmm/deep-graph/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License: Apache-2.0"/></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/Dependencies-0%20(Pure%20Stdlib)-10B981" alt="Zero Dependencies"/>
</p>

---

AI coding agents are fast at editing the file you point them to—and notoriously prone to missing the **coupled touchpoints** that don't show up in a simple `grep`: a second MyBatis XML querying the same table, a `ReqVO`/`RespVO` field rename across sibling frontend repos, an admin recovery/scheduled-job bypass mutating a locked state column, or an informal business rule where code silently drifted from confirmed product decisions.

`deep-graph` solves that problem by combining:
1. **Deterministic local code & data-contract lineage (`_meta/code-graph.json`)** — routes, controllers, services, domain rule components, `ReqVO/RespVO/DTO`, `DO/Entity`, MapStruct `Convert`, enums, statement-level `READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE` edges, and frontend API calls.
2. **Two-axis domain truth nodes (`docs/deep-graph/*.md`)** — plain Obsidian-compatible Markdown separating **ought** (confirmed contracts/decisions) from **is** (code reality), surfacing `[CONTRACT_DRIFT]`, `[AMBIGUOUS:AMB-xxx]` ledgers, and project-specific **Blast-Radius Radars**.
3. **Three-fingerprint anti-Goodhart watermark gates** — content-addressed SHA-256 watermarks over the monitored source tree, graph content, and the gate engine itself, verifiable in <1s inside native **JUnit 5**, **Pytest**, or **Node/Vitest** suites with zero external processes.
4. **Spatial-to-temporal TLA+ bridge** — mechanically exports every normal, async, and admin-bypass table writer (`query --writers`) into TLA+ `Next` actions, and escalates edits touching `@tla-spec:Model.tla#Inv_*` invariants to `T2` formal review.

<p align="center">
  <img src="assets/graph-preview.svg" width="900" alt="deep-graph interactive explorer, normal vs bypass write channels, two-axis business rules, and Blast-Radius Radar"/>
</p>

---

## See It in Action (10 Seconds, Zero Install)

Clone the repository and run directly against the bundled [`examples/demo-shop/`](examples/demo-shop/) showcase using only Python 3.10+ standard library:

```bash
python scripts/deep_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/deep_graph_cli.py query  --root examples/demo-shop --writers orders
python scripts/deep_graph_cli.py query  --root examples/demo-shop --field orders.total_cents
python scripts/deep_graph_cli.py query  --root examples/demo-shop --rule RULE-ORD-01
```

Example `query --writers orders` output (exporting all write & bypass channels for TLA+ state-machine modeling):

```json
{
  "mode": "writers",
  "target": "orders",
  "found": true,
  "tables": ["orders"],
  "mappedEntities": ["be:class:OrderDO"],
  "xmlWriteChannels": [
    { "xml": "be:xml:mapper/OrderMapper.xml", "relation": "LOCKS_TABLE",  "evidence": "mapper/OrderMapper.xml#lockForCapture" },
    { "xml": "be:xml:mapper/OrderMapper.xml", "relation": "WRITES_TABLE", "evidence": "mapper/OrderMapper.xml#markCaptured" }
  ],
  "normalWriters": [
    { "entity": "be:class:OrderService", "role": "service", "channel": "CALLS_REPO_WRITE -> be:class:OrderMapper" }
  ],
  "bypassAndAsyncWriters": [
    { "entity": "be:class:OrderRecoveryJob", "role": "job", "channel": "CALLS_REPO_WRITE -> be:class:OrderMapper" }
  ],
  "tlaSpecs": [
    "@tla-spec:OrderSettlement.tla#Inv_CapturedAmountImmutable",
    "@tla-spec:OrderSettlement.tla#Inv_NoDoubleCapture"
  ]
}
```

What lives inside a project's `docs/deep-graph/`:

```text
docs/deep-graph/
├── README.md                      # Entry index (100% of nodes reachable via [[wikilinks]])
├── _meta/
│   ├── project-profile.json       # All project-specific facts, coverage rules & radar items
│   ├── graph-state.json           # Pinned 3-fingerprint watermark, per-node acks & gateHistory
│   ├── code-graph.json            # Full local code & data-contract graph (gitignored)
│   └── graph.html                 # Zero-CDN standalone interactive explorer (gitignored)
├── capabilities/                  # Module boundaries & public API / port topology
├── flows/                         # End-to-end flows + heterogeneous delta matrices
├── lineage/                       # Cross-module field/state rules + mandatory Blast-Radius Radar
├── infra/                         # Cross-cutting locks, permissions, exports, jobs & legacy compat
└── ledgers/                       # Tracked [AMBIGUOUS:AMB-xxx], [CONTRACT_DRIFT] & gate indexes
```

---

## When to Reach for `deep-graph` (and When Not To)

Run `deep-graph doctor --root /path/to/project` first—it scores your codebase and tells you honestly when a full graph is overkill:

| Codebase Profile | `doctor` Verdict | Recommended Setup |
| --- | --- | --- |
| Small single-service app (<5k LOC, 1 repo, low table sharing) | `SKIP_OR_README_ONLY` | Keep a single `ARCHITECTURE.md`. Don't pay maintenance tax you don't need. |
| Medium service (5k–25k LOC, shared tables or stateful workflows) | `LITE` | `init --preset auto` + `scan --write-code-graph` + 6–15 focused `flows/` & `lineage/` nodes for `query` and `triage`. |
| Complex / multi-repo system (25k+ LOC, separate FE/admin repos, multi-XML shared tables, concurrency locks, TLA+ specs) | `FULL` | 20–60 cohesive nodes + project-specific Blast-Radius Radar + 100% denominator coverage + native JUnit/Pytest/Vitest watermark gate. |

---

## Quickstart on Your Project (60 Seconds)

```bash
# Install the `deep-graph` CLI directly from GitHub via uv or pipx (zero dependencies):
uv tool install git+https://github.com/Malommmm/deep-graph.git
# Or: pipx install git+https://github.com/Malommmm/deep-graph.git

# 1. Assess coupling signals, then scaffold docs/deep-graph/ with stack auto-detection
deep-graph doctor --root /path/to/your-project
deep-graph init   --root /path/to/your-project --preset auto

# 2. Scan routes, full-type contract graph & READ/WRITE edges; auto-draft node skeletons
deep-graph scan  --root /path/to/your-project --write-code-graph
deep-graph draft --root /path/to/your-project --out-dir /tmp/drafts

# 3. Query blast radius, table writers, cross-layer field lineage, or structured rules
deep-graph query --root /path/to/your-project --impact OrderService
deep-graph query --root /path/to/your-project --writers orders
deep-graph query --root /path/to/your-project --field orders.total_amount
deep-graph query --root /path/to/your-project --rule RULE-ORD-01

# 4. Triage changes into T0 / T1 / T2 before coding; auto-repair renamed anchors after refactoring
deep-graph triage      --root /path/to/your-project
deep-graph fix-anchors --root /path/to/your-project --apply

# 5. Enforce 100% denominator coverage & zero dead anchors, then advance the 3-fingerprint watermark
deep-graph verify --root /path/to/your-project --strict-100
deep-graph sync   --root /path/to/your-project --advance-watermark --repin-gate "initial bootstrap"

# 6. Benchmark actual co-change recall on your Git history (with anti-leakage temporal split)
deep-graph eval --root /path/to/your-project --split-at auto
```

## Multi-Agent Installation (CLI-First, Zero MCP Schema Tax)

`deep-graph` runs via lightweight on-demand CLI calls rather than mounting 20+ resident MCP tool schemas into every prompt turn:

- **Global CLI (`uv` / `pipx` via Git URL)**: `uv tool install git+https://github.com/Malommmm/deep-graph.git` (or `pipx install git+https://github.com/Malommmm/deep-graph.git`)
- **Antigravity Plugin**: `git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/deep-graph` (discovers `plugin.json` + `skills/deep-graph/SKILL.md`)
- **Claude Code / Codex Skill**: `git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/deep-graph` or `~/.agents/skills/deep-graph` (root `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` included)
- **Gemini CLI Extension**: `gemini extensions install https://github.com/Malommmm/deep-graph.git` (discovers `gemini-extension.json` → `SKILL.md`)
- **Vendored inside a project (recommended for CI pinning)**: `python scripts/deep_graph_cli.py vendor --dest <your-repo>/scripts/deep_graph_engine`

---

## Evaluation & Benchmarks (`deep-graph eval`)

Instead of claiming "AI understands your code better" without proof, `deep-graph` ships a built-in historical co-change replay benchmark (`eval`). It replays real multi-file Git commits, splits history at the exact commit where the graph entered the repository (`--split-at auto`) to prevent **answer leakage**, and measures how well a single seed file predicts the rest of the co-changed files.

Measured on a 3-repository production enterprise system (~3,700 monitored backend/SQL/contract files + 2 frontend repositories, 54 graph nodes, strict out-of-sample `postGraph` bucket):

| Metric | v2.1 Baseline (thin suffix graph) | v2.5 Full Contract + Focused Union |
| --- | --- | --- |
| **Out-of-sample seed zero-hit rate** | 33.7% | **2.1%** |
| **`ReqVO` / `RespVO` contract miss rate** | 100.0% | **30.8% – 34.7%** |
| **Out-of-sample co-change recall** | 34.4% (median 64 predicted files) | **57.2%** (compact ≤39 files) / **66.4%** (full union) |
| **Warm `verify --strict-100` latency** | ~10.5 s | **< 0.3 s** (2s racy-clean `.git/` scan cache) |

Reproduce on your own repository anytime with `deep-graph eval --root . --split-at auto`.

---

## Honest Capability Matrix

| Stack / Layer | Precision | What is Extracted |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **Structural (`EXTRACTED`)** | Balanced-delimiter annotation parser (`@RequestMapping` arrays, method attributes, comment stripping; excludes `@ControllerAdvice`), package/import-disambiguated full-type graph (`Controller`, `Service`, `Component/Rule/Guard`, `ReqVO/RespVO/DTO`, `DO/Entity`, `Convert`, `Enum`, `Mapper`, `Job`), `@TableName` / `@TableField` bindings, and direct ORM write calls. |
| **MyBatis Mapper XML & SQL DDL** | **Structural (`EXTRACTED`)** | Natural-version-ordered DDL replay (`CREATE`, `ALTER ADD/DROP/RENAME COLUMN`, `DROP TABLE/VIEW`), `<resultMap>` column-property bindings, `<include refid>` resolution, and statement-level **`READS_TABLE` vs `WRITES_TABLE` vs `LOCKS_TABLE`** separation. |
| **FastAPI / NestJS + Prisma / Go / Vue / React** | **Heuristic (`INFERRED`)** | `APIRouter(prefix=...)` & NestJS/Go route handlers, Prisma `schema.prisma` (`@@map` / `@map`) & SQLAlchemy `__tablename__` / TypeORM `@Entity`, Pydantic/TS DTO interfaces, frontend HTTP calls, and intra-repo TS/Vue/Python module imports (`FE_IMPORTS` / `DEPENDS_ON`). |
| **TLA+ Formal Models (`.tla`)** | **Structural (`EXTRACTED`)** | Module symbols & `Inv_*` safety invariants anchored via `@tla-spec:Model.tla#Inv_*`, auto-escalating future edits to `T2`. |

---

## How `deep-graph` Compares to Graphify

`deep-graph` was directly inspired by [Graphify](https://github.com/Graphify-Labs/graphify) and targets a **complementary layer** of the engineering stack (you can use both side by side):

| Dimension | [Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify) | `deep-graph` |
| --- | --- | --- |
| **Primary Goal** | Rapid bottom-up multimodal comprehension of any codebase, docs, PDFs, images, and papers | Preventing cross-layer/multi-repo omissions & contract drift during day-2 feature and bug-fix evolution |
| **Runtime Dependencies** | `tree-sitter` (~40 languages), `networkx`, Leiden (`graspologic`), optional vision/whisper | **Zero third-party packages** (pure Python 3.10+ stdlib + `git`; vendorable in 18 files) |
| **Truth Model** | Single-axis discovery (`EXTRACTED` / `INFERRED` / `AMBIGUOUS` over existing artifacts) | **Two-axis truth** (**ought** from decisions/contracts vs **is** from code, surfacing `CONTRACT_DRIFT` & ledger-enforced `[AMBIGUOUS:AMB-xxx]`) |
| **Domain & Contract Depth** | Broad ~40-language call/import AST + Leiden community clustering | Deep enterprise data-contract lineage (`Table.col ↔ XML/ORM ↔ DO ↔ Convert ↔ ReqVO/RespVO ↔ FE`) + statement-level `READS` vs `WRITES` vs `LOCKS` |
| **CI Enforcement** | Post-commit / `--watch` auto-rebuild hooks | **Fail-closed anti-Goodhart CI gates**: 100% denominator coverage, 3-fingerprint watermarks, per-node `--ack` quality checks, `--repin-gate` audit history, native JUnit/Pytest/Vitest zero-process runners |
| **Formal Verification Bridge** | Architectural graph queries | Direct **`query --writers` → TLA+ `Next`** action export + `@tla-spec:Model.tla#Inv_*` `T2` escalation |

---

## Privacy & Security Boundaries

- **100% Local & Offline**: Uses only Python 3.10+ standard library and local `git` (`subprocess.run` without `shell=True`). Zero HTTP/DNS calls, zero API keys, zero telemetry.
- **Read-Only Sibling Guarantee**: External sibling repositories configured in `siblingRepos` (e.g. separate frontend repos) are strictly read-only—no command ever writes inside them.
- **Tamper-Evident Gate Pinning**: Vendored engine files and native gate tests are hashed by `gateFingerprint`; relaxing a gate blocks watermark advancement until explicitly approved via `--repin-gate`. See [SECURITY.md](SECURITY.md).

---

## Inspirations & Acknowledgments

`deep-graph` stands on the shoulders of several open-source projects and engineering ideas. We gratefully acknowledge:

- **[Graphify (`Graphify-Labs/graphify`)](https://github.com/Graphify-Labs/graphify)** *(Apache-2.0, by Safi Shamsi & Graphify Labs)* — Inspired our core conviction that coding agents need a **local, deterministic, traversable graph rather than a vector store**, as well as edge confidence tiers (`EXTRACTED` / `INFERRED` / `AMBIGUOUS`), God-Node hub ranking, SHA-256 incremental caching, and standalone zero-CDN `graph.html` exploration. *(`deep-graph` is an independent clean-room Python stdlib implementation and is not affiliated with or endorsed by Graphify Labs.)*
- **[TLA+ & TLC Model Checker (`tlaplus/tlaplus`)](https://github.com/tlaplus/tlaplus)** *(MIT, created by Leslie Lamport & the TLA+ Foundation)* — Inspired our spatial-to-temporal verification bridge: pairing static code-lineage graphs with formal state-machine invariants (`@tla-spec`) and mechanical write/bypass channel extraction (`query --writers`) to catch multi-transaction races and deadlocks that static call graphs cannot see.
- **[Everything Claude Code (`affaan-m/ECC`)](https://github.com/affaan-m/ECC)** *(MIT, by Affaan Mustafa & contributors)* — Inspired our **CLI-first, multi-agent shell packaging** (one repository cleanly serving Claude Code, Codex, Antigravity, Cursor, and Gemini CLI without resident MCP token bloat), the `doctor` readiness advisor, opt-in 0-token pre-commit hooks, and honest capability/security boundaries.
- **[Obsidian](https://obsidian.md/) & Plain-Markdown Wikilink Knowledge Bases** — Inspired keeping human/agent-curated domain truth in plain `[[wikilink]]` Markdown files that render natively as an interactive Obsidian vault with zero proprietary lock-in.
- **[Andrej Karpathy's LLM Coding Guidelines](https://x.com/karpathy/status/2015883857489522876)** — Inspired our anti-sycophancy and anti-guessing guardrails: surfacing `[AMBIGUOUS:AMB-xxx]` conflicts explicitly in a tracked ledger instead of letting agents silently invent business rules, and grounding improvements in verifiable `eval` metrics.

---

## Repository Layout

- `engine/deep_graph/` — Pure-stdlib Python engine (vendorable via `deep-graph vendor --dest <dir>`).
- `examples/demo-shop/` — Runnable synthetic showcase (Spring + MyBatis + Flyway SQL + TLA+ + 100% verified domain graph).
- `gates/` — Zero-dependency native watermark gates (`junit/DeepGraphGateTest.java`, `pytest/test_deep_graph_gate.py`, `vitest/deepGraphGate.mjs`), verified against shared `fingerprint_vectors.json`.
- `hooks/pre-commit` — Optional 0-token Git pre-commit check (`triage` + `sync --status --require-aligned`).
- `SKILL.md`, `skills/deep-graph/SKILL.md` & `references/` — Agent Skill workflow, [profile reference](references/profile-reference.md), [error-code manual](references/error-codes.md), [node templates](references/node-templates-and-anchors.md), and [subagent delegation protocol](references/delegation-protocol.md).
- `plugin.json`, `.claude-plugin/`, `.codex-plugin/`, `gemini-extension.json` — Root plugin manifests across AI coding assistants.
- `schemas/` — JSON Schemas for `project-profile.json` and `graph-state.json`.
- `tests/` — Stdlib `unittest` regression & 4-stack E2E suite (`python tests/test_engine.py -v`).

## Contributing & License

Contributions, worked examples, and language-scanner improvements are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).
