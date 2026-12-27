# Self-Evolving Cross-Layer Contract Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use native `/teamwork` (`/swarm`) 3-worker parallel execution (Phase 1 isolated `workspace: "share"` workers `worker-fuzz`, `worker-adaptive`, `worker-evolve` -> Phase 2 Coordinator integration -> Phase 3 `reviewer` adversarial audit) or `superpowers:subagent-driven-development`. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `cotouch`'s zero-dependency self-evolving engine across three parallel tracks—adversarial grammar fuzzing with `ddmin` shrinking, pure-stdlib online PPR edge-weight learning + 1-WL hypergeometric topological deviation detection, and Git follow-up fix rule synthesis with 200-commit CEGIS replay + SQLite Beta-Binomial survival dampening—without adding external dependencies, runtime LLM calls, or new CLI subcommands.

**Architecture:** Phase 1 runs three strictly isolated workers in parallel (`fuzz_harness.py` + `test_grammar_fuzz.py`, `adaptive.py` + `test_adaptive.py`, `evolve.py` + `test_evolve.py`) with zero shared file edits. Phase 2 integrates those three modules into SQLite persistence (`store.py`), PPR traversal (`query.py`), diff/audit/brief pipelines (`check_diff.py`, `audit.py`, `brief.py`), existing CLI entrypoints (`eval`, `prune`), and `mcp_server.py`. Phase 3 runs an independent adversarial reviewer and the 4 mandatory pre-completion gates.

**Tech Stack:** Pure Python 3.10+ standard library (`math`, `random`, `hashlib`, `sqlite3`, `collections`, `fnmatch`, `json`, `re`, `subprocess`, `unittest`), Git CLI, Node.js (`gates/vitest/cotouchGate.mjs`).

**Spec:** `docs/superpowers/specs/2026-12-27-self-evolving-engine-design.md`

## Global Constraints

- **Pure Python 3.10+ Stdlib Only:** Zero third-party runtime or test dependencies (`dependencies = []`); optional `cotouch.ts_ast` differential check runs only when `ts_available()` is True.
- **Root-Only Default Scope:** Bare-repository calls (`sib_map == {}`) MUST NEVER read or `stat()` `root.parent` (`../*`).
- **Frozen Fingerprint Spec v1:** NEVER modify `engine/cotouch/watermark.py` or `gates/fingerprint_vectors.json`. `.cotouch/learned-rules.json` lives outside `docs/cotouch/`.
- **0.0% `--strict` False-Block Redline:** `WL_TOPOLOGICAL_DEVIATION` and `LEARNED_COCHANGE_RULE` MUST ALWAYS use `severity = "MEDIUM"` (or `blindSpots` when dampened), NEVER `"HIGH"`.
- **Zero New CLI Subcommands:** Extend `cotouch eval` (`--learn-rules`, `--apply-rules`, `--max-fp-rate`, `--min-support`) and `cotouch prune` (`--prune-learned-rules`); keep `README.md` and `README.zh-CN.md` untouched (`< 160` lines).
- **Mandatory Repo AST & Token Hygiene Guards (`tests/test_engine.py`):**
  1. Every `subprocess.run` / `check_output` with `text=True` MUST pass `encoding="utf-8"` (and `errors="replace"` for git logs).
  2. Every `git diff -U0` or `git log -p` literal list MUST include `"--no-color"`, `"--no-ext-diff"`, `"--src-prefix=a/"`, `"--dst-prefix=b/"`.
  3. NEVER include repo-banned internal or benchmark-target tokens (checked in `test_engine.py:340-357`) anywhere in `.py`, `.md`, `.json`, or test fixtures; use neutral domain fixtures (`acme`, `demo`, `orders`, `endorsement`, `review`).
  4. Keep `skills/*/SKILL.md` and `engine/cotouch/bundled_skills/*/SKILL.md` byte-identical with `https://`-only external links.

## Review Focus

1. **`localSubgraph` Cache Poisoning & Off-Subgraph Blindness (`>400`-node repos):** `_get_code_graph` returns `cg["localSubgraph"] == True` for `brief`; `learn_repo_edge_weights` must refuse to train/cache on `localSubgraph` graphs, and `brief` must resolve `.cotouch/learned-rules.json` targets against full SQLite `nodes` (`list_all_store_file_nodes`) rather than partial `cg["nodes"]` (pinned in Tasks 2 & 4).
2. **`api:*` Virtual Node File Collision & `GET` vs `POST` Cohort Crosstalk:** `api:*` nodes carry `meta["file"] == controller_file` while `ADVISES`/`CHECKS_PERMISSION` attach to `be:class:<Controller>`; virtual bridge projection must match ID prefix `nid.startswith("api:")`, and 1-WL endpoint cohorts must project `(api_nid, handler)` stratified by `READ` vs `MUTATION` verbs so unguarded `GET` endpoints are never flagged against guarded `POST` endpoints (pinned in Task 2).
3. **Rare-Trigger Denominator Gaming in CEGIS Replay:** A noisy candidate rule firing only once in 200 clean commits (`1/200 = 0.5% <= 2%`) would pass a naive `fp_rate` check; CEGIS must enforce BOTH `fp_rate <= max_fp_rate` AND `trigger_precision = recall_hits / (recall_hits + fp_count) >= 0.50` (pinned in Task 3).
4. **Separated Peer Repo `srcBase` Path Mismatch in `eval` & `prune`:** Peer Git logs emit `src/views/Gate.ts` while `cg` stores `web:views/Gate.ts` (`srcBase: "src"` stripped); `evolve.normalize_repo_rel_path` and `hygiene.run_prune_audit(..., sib_map=sib)` must normalize `srcBase` so peer rules match in `check-diff` and are not falsely deleted as dead globs by `prune --prune-learned-rules` (pinned in Tasks 3 & 4).
5. **In-File `WL_TOPOLOGICAL_DEVIATION` Self-Touch Paradox & Clean `PostToolUse` Invariant:** `WL_TOPOLOGICAL_DEVIATION` has `editedFile == missingFile`; inserting it into co-change `rule_observations` would corrupt `alpha`/`beta`, and dampened `blindSpots` in `check_diff` must NEVER flip `clean` to `False` (pinned in Tasks 3 & 4).

---

## Swarm Execution Topology

```text
Phase 1 (Parallel Swarm Workers — `workspace: "share"`, 0 overlapping files):
  ├─ worker-fuzz      -> Task 1 (`engine/cotouch/fuzz_harness.py`, `tests/test_grammar_fuzz.py`, optional `contracts.py` bugfixes)
  ├─ worker-adaptive  -> Task 2 (`engine/cotouch/adaptive.py`, `tests/test_adaptive.py`)
  └─ worker-evolve    -> Task 3 (`engine/cotouch/evolve.py`, `tests/test_evolve.py`)

Phase 2 (Coordinator Merge & Wiring — after merging Tasks 1–3 cleanly into `feat/self-evolving-engine`):
  └─ coordinator      -> Task 4 (`store.py`, `cache.py`, `query.py`, `check_diff.py`, `audit.py`, `brief.py`, `eval.py`, `hygiene.py`, `cli.py`, `mcp_server.py`, `skills/cotouch-curate/SKILL.md`, `tests/test_engine.py`)

Phase 3 (Independent Swarm Adversarial Review & Full Gate Suite):
  └─ reviewer         -> Task 5 (Read-only diff review + 4 mandatory verification suites)
```

---

### Task 1: Track A — Adversarial Grammar Fuzzer & `ddmin` Shrinker (`worker-fuzz`)

**Files:**
- Create: `engine/cotouch/fuzz_harness.py`
- Create: `tests/test_grammar_fuzz.py`
- Modify (ONLY if fuzzer uncovers a real parser bug): `engine/cotouch/contracts.py`

**Interfaces:**
- Consumes from `engine/cotouch/contracts.py`:
  - `_extract_jvm_fields(clean_txt: str, record_params: str | None) -> list[dict[str, Any]]`
  - `_extract_jvm_enum_constants(clean: str, stem: str) -> list[str]`
  - `_extract_jvm_enum_dispatches(clean: str) -> list[dict[str, Any]]`
  - `_extract_jvm_jackson_info(clean: str, stem: str, extends_types: set[str], implements_types: set[str], super_generics: dict[str, list[str]], methods: list[dict[str, Any]], functions: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]`
  - `extract_ts_enum_literal_gates(raw_txt: str, rel: str) -> tuple[list[dict[str, Any]], list[str]]`
  - `_extract_ts_obj_prop_expr(obj_str: str, prop_name: str) -> str`
- Produces in `engine/cotouch/fuzz_harness.py`:
  - `ddmin_shrink(items: list[Any], is_failure: Callable[[list[Any]], bool], max_checks: int = 400) -> list[Any]`
  - `generate_hostile_java_unit(rng: random.Random, idx: int) -> dict[str, Any]`
  - `generate_hostile_ts_vue_unit(rng: random.Random, idx: int) -> dict[str, Any]`
  - `run_parser_fuzz_campaign(seeds: int = 250, base_seed: int = 20261227) -> dict[str, Any]`

- [ ] **Step 1: Write failing unit & property tests in `tests/test_grammar_fuzz.py`**

```python
import random
import unittest
from cotouch.fuzz_harness import (
    ddmin_shrink,
    generate_hostile_java_unit,
    generate_hostile_ts_vue_unit,
    run_parser_fuzz_campaign,
)


class GrammarFuzzTest(unittest.TestCase):
    def test_ddmin_shrinks_composite_failure_to_1_minimal_subset(self) -> None:
        clauses = [f"noise_{i}" for i in range(18)] + ["BUG_A", "BUG_B"]
        rng = random.Random(42)
        rng.shuffle(clauses)
        minimized = ddmin_shrink(clauses, lambda sub: "BUG_A" in sub and "BUG_B" in sub)
        self.assertEqual(sorted(minimized), ["BUG_A", "BUG_B"])

    def test_hostile_generators_emit_ground_truth_and_hostile_tokens(self) -> None:
        rng = random.Random(20261227)
        j_samples = [generate_hostile_java_unit(rng, i) for i in range(40)]
        self.assertTrue(any("record " in s["source"] for s in j_samples))
        self.assertTrue(any("@JsonFormat" in s["source"] and "https://" in s["source"] for s in j_samples))
        self.assertTrue(any("Boolean.TRUE" in s["source"] for s in j_samples))
        ts_samples = [generate_hostile_ts_vue_unit(rng, i) for i in range(40)]
        self.assertTrue(any(s["rel"].endswith(".vue") and "Don't" in s["source"] for s in ts_samples))
        self.assertTrue(any("Record<string," in s["source"] for s in ts_samples))

    def test_seeded_fuzz_campaign_zero_oracle_mismatches(self) -> None:
        report = run_parser_fuzz_campaign(seeds=250, base_seed=20261227)
        self.assertTrue(report["ok"], f"Fuzz mismatches found: {report['failures'][:2]}")
        self.assertEqual(report["failures"], [])
```

- [ ] **Step 2: Run `python tests/test_grammar_fuzz.py` to verify it fails**

Run: `python tests/test_grammar_fuzz.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'cotouch.fuzz_harness'` (ensure `sys.path.insert(0, str(REPO_ROOT / "engine"))` at top of `tests/test_grammar_fuzz.py`).

- [ ] **Step 3: Implement `engine/cotouch/fuzz_harness.py` (and fix any real parser defect uncovered in `engine/cotouch/contracts.py`)**

Implement Zeller's `ddmin` granularity-doubling shrinker (`n = 2` up to `len(cur)` bounded by `max_checks`), clause-based hostile Java (`class`, `record`, `enum`, `switch`, `@Bean` MVC vs `redisObjectMapper` Jackson config) and TS/Vue (`<template>` apostrophes, template URLs, inline-object `Record`, `Set`, `[...].includes`, `switch`, nested `request({ url, method, data: { url, method } })`) generators where each mutation clause carries a toggleable tag so `ddmin_shrink` can minimize failing AST clauses automatically, and optional `cotouch.ts_ast` differential checks when `ts_available()` is True. If the 250-seed campaign exposes any real `contracts.py` bug, fix it cleanly in `contracts.py` and add a pinned deterministic test method in `tests/test_grammar_fuzz.py`.

- [ ] **Step 4: Run `tests/test_grammar_fuzz.py` and existing `tests/test_engine.py` parser sanity**

Run: `python tests/test_grammar_fuzz.py`
Expected: PASS (`OK`, `< 8s` runtime).

- [ ] **Step 5: Commit Track A in worker workspace**

```bash
git add engine/cotouch/fuzz_harness.py tests/test_grammar_fuzz.py engine/cotouch/contracts.py
git commit -m "feat(fuzz): add hostile grammar mutator, AST oracle & ddmin shrinker"
```

---

### Task 2: Track B — Online Edge-Conductance Learner & 1-WL Topological Deviation Miner (`worker-adaptive`)

**Files:**
- Create: `engine/cotouch/adaptive.py`
- Create: `tests/test_adaptive.py`

**Interfaces:**
- Consumes:
  - `cg: dict[str, Any]` (`{"nodes": dict[str, dict], "edges": list[dict], "localSubgraph"?: bool}`)
  - `evo_idx: dict[str, Any]` (`{"available": bool, "fileList": list[str], "commits": dict[str, list[int]]}`)
  - `cotouch.scan.is_production_source(rel: str) -> bool`
- Produces in `engine/cotouch/adaptive.py`:
  - `DEFAULT_PPR_WEIGHTS: dict[str, float]` (exact mirror of `query._PPR_EDGE_WEIGHT` defaults)
  - `hypergeom_upper_tail_p(pop_n: int, pop_k: int, sample_n: int, hits_k: int) -> float`
  - `learn_repo_edge_weights(cg: dict[str, Any], evo_idx: dict[str, Any] | None, prior_weights: dict[str, float] | None = None, *, max_train_commits: int = 120, shrinkage_tau: float = 12.0, learning_rate: float = 0.45, min_weight: float = 0.12, max_weight: float = 1.35) -> dict[str, Any]`
  - `detect_wl_topological_deviations(cg: dict[str, Any], prof: dict[str, Any] | None = None, *, focus_files: set[str] | None = None, min_cohort_size: int = 5, min_consensus_ratio: float = 0.80, max_p_value: float = 0.02) -> list[dict[str, Any]]`

- [ ] **Step 1: Write failing tests in `tests/test_adaptive.py` covering all Track B contracts and Review Focus #1 & #2**

Include 5 concrete tests:
1. `test_cold_start_and_local_subgraph_return_uncalibrated_priors`: `< 5` focused commits, empty `fileList` (`need_commits=False`), or `cg["localSubgraph"] == True` returns `calibrated=False` and untouched priors.
2. `test_edge_weight_learner_decodes_int_commits_and_boosts_cochanging_2hop_virtual_channels`: `evo_idx["commits"]` uses integer indices into `fileList`; 25 commits repeatedly co-changing `fe:api/order.ts --CALLS_HTTP--> api:POST /orders --HANDLED_BY--> be:class:OrderController` (where `api:POST /orders` has `meta["file"] == controller_file`) while `DEPENDS_ON` neighbors never co-change -> `weights["CALLS_HTTP"] > DEFAULT_PPR_WEIGHTS["CALLS_HTTP"]` and `weights["DEPENDS_ON"] < DEFAULT_PPR_WEIGHTS["DEPENDS_ON"]`.
3. `test_wl_endpoint_cohort_catches_missing_mutation_guard_without_flagging_get_endpoints`: 6 `POST` endpoints on `OrderController` / sibling controllers in `demo/order/controller` have method-scoped `ADVISES` (`AuditAspect`) + `CHECKS_PERMISSION`, 1 new `POST /orders/forceClose` lacks `CHECKS_PERMISSION`, and 3 `GET /orders/*` endpoints have no permission guard -> flags ONLY `POST /orders/forceClose` (`severity == "MEDIUM"`, `editedFile == missingFile`), 0 warnings on `GET` endpoints.
4. `test_wl_table_writer_and_cross_lang_enum_cohorts`: 5 services writing `db:table:orders` via `methodWriteTables` / `CALLS_REPO_WRITE -> Mapper -> WRITES_TABLE` all emit `EVICTS_KEY -> cache:order:detail` while 6th writer `OrderImportService` omits cache eviction -> flagged with `pValue <= 0.02`; `focus_files` filter restricts output strictly to touched files.
5. `test_hypergeom_exact_bounds`: validates `hypergeom_upper_tail_p(30, 7, 7, 6) < 0.005` and `hypergeom_upper_tail_p(20, 18, 6, 5) > 0.20` (common repo-wide noise is NOT flagged as significant unless exhaustive binomial fallback triggers cleanly).

- [ ] **Step 2: Run `python tests/test_adaptive.py` to verify it fails**

Run: `python tests/test_adaptive.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'cotouch.adaptive'`.

- [ ] **Step 3: Implement `engine/cotouch/adaptive.py`**

Follow Section 4.2 of the spec strictly:
- Identify virtual bridge nodes by ID prefix `("api:", "db:table:", "state:store:", "event:", "cache:", "lock:", "perm:", "config:")`.
- Decode `evo_idx["commits"]` in insertion order via `evo_idx["fileList"]`.
- Project handler-level API endpoints (`READ` vs `MUTATION`), indirect table writers (`methodWriteTables` + `CALLS_REPO_WRITE` -> `BINDS_XML` -> `WRITES_TABLE`), and DF-distinctive enum consumers (`enumLiteralGates` / `enumDispatches`).
- Every finding MUST carry `"severity": "MEDIUM"`, `"confidence": "HEURISTIC"`, `"file"`, `"editedFile"`, `"missingFile"`, `"missingFeature"`, `"cohortKey"`, `"consensus"`, `"pValue"`, `"exemplarPeers"`, `"message"`.

- [ ] **Step 4: Run `python tests/test_adaptive.py` to verify all tests pass**

Run: `python tests/test_adaptive.py`
Expected: PASS (`OK`).

- [ ] **Step 5: Commit Track B in worker workspace**

```bash
git add engine/cotouch/adaptive.py tests/test_adaptive.py
git commit -m "feat(adaptive): add online PPR edge-weight learner & 1-WL hypergeometric deviation miner"
```

---

### Task 3: Track C — Git Follow-Up Fix Rule Synthesis, CEGIS Replay & Bayesian Survival (`worker-evolve`)

**Files:**
- Create: `engine/cotouch/evolve.py`
- Create: `tests/test_evolve.py`

**Interfaces:**
- Consumes:
  - `cotouch.common._git`, `cotouch.common.is_git_repo`, `cotouch.scan.is_production_source`
- Produces in `engine/cotouch/evolve.py`:
  - `LEARNED_RULES_SCHEMA_VERSION = 1`
  - `learned_rules_path(root: Path) -> Path`
  - `load_learned_rules(root: Path, include_inactive: bool = False) -> list[dict[str, Any]]`
  - `save_learned_rules(root: Path, rules: list[dict[str, Any]], *, replace: bool = False) -> Path`
  - `normalize_repo_rel_path(rel: str, alias: str = "", src_base: str = "") -> str`
  - `mine_followup_omission_pairs(root: Path, sib_map: dict[str, dict[str, Any]] | None = None, flags: list[dict[str, Any]] | None = None, *, max_commits: int = 400, max_gap_commits: int = 5, max_gap_hours: float = 72.0) -> dict[str, Any]`
  - `synthesize_and_verify_rules(root: Path, cg: dict[str, Any], sib_map: dict[str, dict[str, Any]] | None = None, flags: list[dict[str, Any]] | None = None, *, max_commits: int = 400, max_replay_commits: int = 200, max_fp_rate: float = 0.02, min_support: int = 2) -> dict[str, Any]`
  - `evaluate_learned_rules(cg: dict[str, Any], changed_files: set[str], rules: list[dict[str, Any]], telemetry: dict[str, dict[str, Any]] | None = None, *, all_known_files: list[tuple[str, str, str]] | None = None, dampen_threshold: float = 0.35) -> dict[str, list[dict[str, Any]]]`
  - `compute_posterior_precision(entry: dict[str, Any] | None, prior_alpha: float = 3.0, prior_beta: float = 1.0) -> float`
  - `reconcile_rule_telemetry(telemetry: dict[str, dict[str, Any]], pending_observations: list[dict[str, str]], current_head_sha: str, changed_files_by_base_sha: dict[str, set[str]], false_positive_flags: list[dict[str, Any]] | None = None, *, prior_alpha: float = 3.0, prior_beta: float = 1.0) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]`

- [ ] **Step 1: Write failing tests in `tests/test_evolve.py` covering all Track C contracts and Review Focus #3, #4 & #5**

Include 6 concrete tests using real temporary `git init` repositories:
1. `test_mine_followup_fix_pairs_and_sibling_srcbase_normalization`: creates a primary Java repo + separated `web` Git repo (`srcBase="src"`), commits feature edits touching `OrderNodeEnum.java` / `ReviewNodeEnum.java` followed within 1 hour by `fix: sync frontend gate` commits touching `src/views/order/orderNodeGate.ts` / `src/views/review/reviewNodeGate.ts`, plus 30 clean commits -> `normalize_repo_rel_path("src/views/order/orderNodeGate.ts", "web", "src") == "web:views/order/orderNodeGate.ts"` and `mine_followup_omission_pairs` extracts both cross-repo omission pairs while enforcing `root-only` when `sib_map={}`.
2. `test_cegis_tightens_broad_glob_and_blocks_rare_trigger_low_precision`: broad initial glob `src/**/*.java` causes false positives on clean service commits -> CEGIS Round 1 tightens `trigger.pathGlob` to `*Enum.java` (`fpRate == 0.0`, `triggerPrecision >= 0.50`) and accepts rule; a noisy candidate firing once and failing once across 100 unrelated commits (`fpRate = 0.01 <= 0.02` but `triggerPrecision = 0.5` or `1/(1+2) = 0.33 < 0.50`) is REJECTED by `trigger_precision >= 0.50`!
3. `test_evaluate_learned_rules_supports_off_subgraph_catalog_and_dampening`: verifies `evaluate_learned_rules` resolves off-subgraph targets via `all_known_files`, emits `"severity": "MEDIUM"` with `"editedFile"` and `"missingFile"`, and diverts rules with `posteriorPrecision < 0.35` into `"dampenedBlindSpots"`.
4. `test_reconcile_rule_telemetry_adoption_ignore_and_idempotent_fp_flags`: verifies `baseSha -> current_head_sha` increments `alpha` when `missingFile` was edited, increments `beta` when `missingFile` was omitted, applies `false-positive` flag penalty once via `appliedFlagIds`, and ignores degenerate `editedFile == missingFile` observations.
5. `test_save_learned_rules_merge_vs_replace_and_malformed_json_resilience`: `replace=False` preserves `"DISABLED"` rules; `replace=True` removes pruned rules; corrupted JSON in `.cotouch/learned-rules.json` returns `[]` safely.
6. `test_zero_eval_exec_security`: verifies malicious regex/code strings inside `.cotouch/learned-rules.json` are treated strictly as inert `fnmatchcase` literals.

- [ ] **Step 2: Run `python tests/test_evolve.py` to verify it fails**

Run: `python tests/test_evolve.py`
Expected: FAIL with `ModuleNotFoundError: No module named 'cotouch.evolve'`.

- [ ] **Step 3: Implement `engine/cotouch/evolve.py`**

Implement all functions per Section 4.3 of the spec. Ensure every `subprocess` / `_git` call is UTF-8 safe (`encoding="utf-8"`, `errors="replace"`), never inspects `root.parent` when `sib_map` is empty, and caps every output finding at `severity = "MEDIUM"`.

- [ ] **Step 4: Run `python tests/test_evolve.py` to verify all tests pass**

Run: `python tests/test_evolve.py`
Expected: PASS (`OK`).

- [ ] **Step 5: Commit Track C in worker workspace**

```bash
git add engine/cotouch/evolve.py tests/test_evolve.py
git commit -m "feat(evolve): add git follow-up omission miner, CEGIS replay synthesizer & Bayesian survival tracker"
```

---

### Task 4: Phase 2 — Coordinator Full-Stack Integration & CLI/MCP Parity (`coordinator`)

**Files:**
- Modify: `engine/cotouch/store.py`
- Modify (if `contracts.py` changed in Task 1): `engine/cotouch/cache.py`
- Modify: `engine/cotouch/query.py`
- Modify: `engine/cotouch/check_diff.py`
- Modify: `engine/cotouch/audit.py`
- Modify: `engine/cotouch/brief.py`
- Modify: `engine/cotouch/eval.py`
- Modify: `engine/cotouch/hygiene.py`
- Modify: `engine/cotouch/cli.py`
- Modify: `engine/cotouch/mcp_server.py`
- Modify: `skills/cotouch-curate/SKILL.md`
- Modify: `engine/cotouch/bundled_skills/cotouch-curate/SKILL.md`
- Modify: `tests/test_engine.py`

**Interfaces:**
- Consumes exact `Produces` exports from Tasks 1, 2, and 3.
- Produces:
  - `store.py` (`STORE_SCHEMA_VERSION = 3`): `load_adaptive_weights(root, head_sha)`, `save_adaptive_weights(root, head_sha, payload)`, `load_rule_telemetry(root)`, `save_rule_telemetry(root, telemetry)`, `load_rule_observations(root)`, `save_rule_observations(root, observations)`, `list_all_store_file_nodes(root) -> list[tuple[str, str, str]]`.
  - CLI `cotouch eval --learn-rules [--apply-rules] [--max-fp-rate 0.02] [--min-support 2]` & `cotouch prune [--prune-learned-rules]`.
  - MCP `cotouch_check_diff` (`blindSpots`) & `cotouch_brief` (`learnedRulesMatched`) schema parity.

- [ ] **Step 1: Merge `worker-fuzz`, `worker-adaptive`, and `worker-evolve` branches into `feat/self-evolving-engine` and run Tasks 1–3 tests**

Run: `python tests/test_grammar_fuzz.py; python tests/test_adaptive.py; python tests/test_evolve.py`
Expected: All 3 standalone test files PASS with 0 merge conflicts.

- [ ] **Step 2: Write end-to-end failing integration tests in `tests/test_engine.py`**

Add `test_v312_self_evolving_pipeline_eval_learn_checkdiff_dampen_prune_and_mcp` verifying:
1. `cotouch eval --learn-rules --apply-rules` mines historical `fix:` omissions via `build_code_graph_payload(inv)` and writes `<root>/.cotouch/learned-rules.json` (while zero new top-level CLI subcommands were added).
2. `cotouch brief` (including on `localSubgraph` warm SQLite cache) surfaces `learnedRulesMatched` and learned touchpoint dicts without `KeyError`, and `cotouch_brief` MCP `structuredContent` matches `outputSchema`.
3. `cotouch check-diff` fires `LEARNED_COCHANGE_RULE` (`MEDIUM`) and `WL_TOPOLOGICAL_DEVIATION` (`MEDIUM`, never blocking `--strict`); after recording `cotouch flag --kind false-positive --target <LRN-id>` (or 4 ignored commit advances), `check-diff` auto-dampens the rule into `blindSpots` while keeping `clean: True` and `cotouch_check_diff` MCP `structuredContent` valid.
4. `cotouch prune --peer <web>` preserves valid `web:*` peer rules (not misclassified as dead globs), reports dampened rules under `learnedRuleHealth`, and `cotouch prune --peer <web> --prune-learned-rules` cleanly removes dampened rules.
5. Extend `heuristic_codes` AST guard in `tests/test_engine.py` with `"WL_TOPOLOGICAL_DEVIATION"` and `"LEARNED_COCHANGE_RULE"`.

- [ ] **Step 3: Wire the 8 Phase-2 touchpoints (`store.py`, `cache.py`, `query.py`, `check_diff.py`, `audit.py`, `brief.py`, `eval.py`/`hygiene.py`/`cli.py`, `mcp_server.py`, and byte-identical `cotouch-curate/SKILL.md`)**

Follow Section 4.4 of the spec exactly:
- Never train/cache `adaptive_weights` when `cg.get("localSubgraph")` is True; pass `need_commits=True` to `load_or_build_evo_index` on full-graph calibration.
- Keep `WL_TOPOLOGICAL_DEVIATION` out of co-change `rule_observations` (dampen via `false-positive` flags only).
- Ensure dampened `blindSpots` in `check_diff.py` do not alter `clean = len(findings) == 0`.
- Copy `skills/cotouch-curate/SKILL.md` byte-identically to `engine/cotouch/bundled_skills/cotouch-curate/SKILL.md`.

- [ ] **Step 4: Run integration tests in `tests/test_engine.py`**

Run: `python -m unittest tests.test_engine.EngineTest.test_v312_self_evolving_pipeline_eval_learn_checkdiff_dampen_prune_and_mcp`
Expected: PASS.

- [ ] **Step 5: Commit Phase 2 integration**

```bash
git add -A
git commit -m "feat(engine): integrate adaptive PPR weights, 1-WL deviations, learned rules & Bayesian dampening"
```

---

### Task 5: Phase 3 — Independent Adversarial Code Review & Full Mandatory Gate Suite (`reviewer` + `coordinator`)

**Files:**
- Inspect: `git diff 796b0ac..HEAD` across all new and modified files.

- [ ] **Step 1: Dispatch independent read-only Swarm `reviewer` against `796b0ac..HEAD`**

Check specifically for: `root-only` boundary leaks, `--strict` false-block leaks (`HIGH` severity), `localSubgraph` cache poisoning, Windows UTF-8 subprocess handling, `cli.py` ↔ `mcp_server.py` `outputSchema` mismatches, `skills/` ↔ `bundled_skills/` byte parity, and edge-case `KeyError`/`ZeroDivisionError` bugs. Fix any Critical/Important findings and re-verify.

- [ ] **Step 2: Run the 4 mandatory pre-completion verification suites + 3 new module suites**

Run:
1. `python tests/test_grammar_fuzz.py`
2. `python tests/test_adaptive.py`
3. `python tests/test_evolve.py`
4. `python tests/test_engine.py`
5. `python gates/pytest/test_cotouch_gate.py -v` and `node --test gates/vitest/cotouchGate.mjs`
6. `python scripts/cotouch_cli.py verify --root examples/demo-shop --strict-100`
7. `python benchmarks/run_omission_benchmark.py`

Expected: Fresh Exit 0 across all 7 commands (`10/10` omission faults caught, `0/6` false alarms, `F1 = 1.0000`, `demo-shop` `ok: true` with 0 errors/warnings).
