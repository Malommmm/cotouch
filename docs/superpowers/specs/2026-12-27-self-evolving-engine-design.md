# Self-Evolving Cross-Layer Contract Engine Design Specification

**Date:** 2026-12-27  
**Branch:** `feat/self-evolving-engine`  
**Status:** Builder-Checked & Ready for Swarm Execution

---

## 1. Intent & Why

Manual rule authoring (`guards.py`) is an `O(N)` deductive treadmill: universal framework rules catch common Spring/MyBatis/Vue pitfalls, but every engineering organization invents project-local implicit contracts (custom enum gate files, module-specific audit/permission conventions, paired reconcilers) and hostile syntax combinations that hand-crafted micro-parsers miss.

Pure runtime neural networks (GNN weights, embeddings, or online LLM calls) are unsuitable for `cotouch` because they violate zero-dependency portability (`Pure Python 3.10+ stdlib`), add multi-second latency, and introduce opaque false positives that trap autonomous coding agents in refactor loops.

Instead, `cotouch` separates **Slow Offline Evolution** from **Fast Deterministic Execution**:
1. **Parser Immune System (Track A):** Grammar-guided adversarial mutation + synthetic ground-truth AST oracle + Zeller `ddmin` Delta-Debugging shrinker to eliminate micro-parser blind spots across Java, TypeScript, and Vue SFCs.
2. **Pure-Stdlib "GNN-Like" Adaptive Kernel (Track B):** Per-repository online PPR edge-conductance learning from historical co-change commits (with Empirical Bayes shrinkage) + 2-iteration Weisfeiler-Leman (1-WL) structural cohort clustering & exact Hypergeometric tail testing (`math.lgamma`) to detect missing edges/guards/constants shared by `>= 80%` of topological peers.
3. **Git Follow-Up Fix Rule Synthesis, CEGIS Historical Replay & Bayesian Survival (Track C):** Mine historical `(base_commit, fix_commit)` omission pairs and `flags.jsonl` reports, generalize declarative rules via Graph Anti-Unification, filter/tighten them recursively against up to 200 historical clean commits (Counterexample-Guided Inductive Synthesis, `fp_rate <= 0.02` and `trigger_precision >= 0.50`), persist shareable rules in `.cotouch/learned-rules.json`, and auto-dampen noisy co-change rules via SQLite Beta-Binomial precision tracking (`Tricorder` loop).

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **Zero-Dependency Runtime & Offline Evolution:** 100% Python 3.10+ standard library (`math`, `random`, `hashlib`, `sqlite3`, `collections`, `fnmatch`, `json`, `re`, `subprocess` with explicit `encoding="utf-8"`).
- **Two-Tier Persistence (User Decision A1):**
  - Shareable, human-auditable structural rules live in `<root>/.cotouch/learned-rules.json` (`schemaVersion: 1`, 100% declarative JSON, zero `eval`/`exec`).
  - Volatile statistical parameters (learned PPR edge weights, Beta-Binomial rule precision counters, pending `check-diff` co-change observations) live inside `<root>/.git/cotouch.sqlite` (`STORE_SCHEMA_VERSION = 3`).
- **Zero New CLI Subcommands (User Decision A2 — Subtraction Before Addition):**
  - Online edge-weight calibration and Beta-Binomial outcome updates run passively inside `scan` / `setup` / `check-diff` with zero extra flags.
  - Historical rule synthesis & 200-commit CEGIS replay merge into `cotouch eval` via `--learn-rules` (dry-run synthesis report under `ruleSynthesis`) and `--apply-rules` (writes passing rules to `.cotouch/learned-rules.json`, `--max-fp-rate` default `0.02`, `--min-support` default `2`).
  - Rule survival & low-precision pruning merge into `cotouch prune` (reports `learnedRuleHealth` and dampened heuristic rules; optional `--prune-learned-rules` removes dampened/dead rules from `.cotouch/learned-rules.json`).
- **Three-Track Collision-Free Swarm Parallelism (User Decision A4):** Phase 1 isolates Tracks A, B, and C into disjoint modules and test suites (`fuzz_harness.py`, `adaptive.py`, `evolve.py`), followed by Phase 2 Coordinator integration and independent adversarial review.

### Non-Goals
- Training or shipping neural weights, external ML libraries (`numpy`, `torch`, `onnx`), or calling external LLM APIs from `cotouch`.
- Synthesizing arbitrary Turing-complete Python predicates in `.cotouch/learned-rules.json`.

### Anti-Goals (Hard Redlines)
- **0.0% `--strict` False-Block Redline:** Findings from `WL_TOPOLOGICAL_DEVIATION` or `LEARNED_COCHANGE_RULE` MUST NEVER have `severity: "HIGH"`. They are capped at `MEDIUM` (and demoted to `blindSpots` when posterior precision `< 0.35`).
- **Root-Only Default Scope:** Bare-repo runs (`sibling_repos == {}`) MUST NOT inspect `root.parent` (`../*`).
- **Frozen Fingerprint Spec v1:** `engine/cotouch/watermark.py` SHA-256 logic and `gates/fingerprint_vectors.json` MUST NOT be altered. `.cotouch/learned-rules.json` MUST NOT pollute `docs/cotouch/` graph fingerprints.
- **Repo AST & Hygiene Guards:** All text subprocess calls MUST specify `encoding="utf-8"`; any `git diff -U0` or `git log -p` literal argument list MUST include `("--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/")`; keep `README.md` and `README.zh-CN.md` `< 160` lines; keep `skills/*/SKILL.md` and `engine/cotouch/bundled_skills/*/SKILL.md` byte-identical; never write repo-banned internal or benchmark-target tokens in any file.

---

## 3. Approaches Considered

1. **Runtime GNN / Embedding Link Predictor:** Rejected. Breaks stdlib-only zero-dependency guarantee, lacks deterministic explainability, and risks high black-box false-alarm rates.
2. **Standalone `cotouch evolve` CLI Subcommand + Single SQLite Blob:** Rejected per User Decisions A1 & A2. Hiding learned structural rules inside `.git/cotouch.sqlite` prevents teammates and CI from inheriting validated project rules, while adding a new top-level CLI subcommand violates `AGENTS.md` Subtraction-Before-Addition.
3. **Selected Approach — Dual-Layer Split (`.cotouch/learned-rules.json` + `.git/cotouch.sqlite`) Integrated into `eval` / `prune` / Passive Runtime:** Preserves 0-dependency `<100ms` runtime, shares validated declarative rules via Git, keeps volatile statistical weights out of working-tree diffs, and adds zero new CLI subcommands.

---

## 4. Detailed Component Architecture & Exact Cross-Module Contracts

### 4.1 Track A — Parser Immune System (`engine/cotouch/fuzz_harness.py` + `tests/test_grammar_fuzz.py`)

**Scope Ownership (Phase 1 Worker `worker-fuzz`):**
- Creates `engine/cotouch/fuzz_harness.py` and `tests/test_grammar_fuzz.py`.
- Exclusive Phase 1 permission to fix newly uncovered micro-parser edge cases in `engine/cotouch/contracts.py` if surfaced by the fuzzer (no other Phase 1 worker touches `contracts.py`; if `contracts.py` changes, Phase 2 bumps `CACHE_FORMAT_VERSION` and `FILE_RECORDS_FORMAT_VERSION` in `cache.py`).

**Core Contracts:**
- `ddmin_shrink(items: list[Any], is_failure: Callable[[list[Any]], bool], max_checks: int = 400) -> list[Any]`:
  Pure-Python Zeller `ddmin` 1-minimal counterexample shrinker.
- `generate_hostile_java_unit(rng: random.Random, idx: int) -> dict[str, Any]`:
  Generates Java `class` / `record` / `enum` / `@Configuration` sources with exact ground-truth expectations (`expectedFields`, `expectedEnumConstants`, `expectedSwitchLabels`, `expectedJackson`) across stacked multiline annotations, nested `@JsonFormat` parens & constant refs, nested generics, URL strings (`https://...//...`), `"""..."""` text blocks, char literals (`')'`, `';'`), `Boolean.TRUE` inside `switch`, and MVC vs `redisObjectMapper` `@Bean` methods.
- `generate_hostile_ts_vue_unit(rng: random.Random, idx: int) -> dict[str, Any]`:
  Generates `.ts` and `.vue` SFCs with ground-truth `expectedGates` and `expectedReqProps` across `<template>` apostrophes (`Don't`), template-literal URLs, inline object type `Record<string, { label: string }>`, `Set`, `[...].includes`, `switch`, and nested `request({ url, method, data: { url, method } })`.
- `run_parser_fuzz_campaign(seeds: int = 250, base_seed: int = 20261227) -> dict[str, Any]`:
  Runs `seeds` Java + `seeds` TS/Vue trials against `contracts.py` (plus optional differential cross-check against `cotouch.ts_ast` when `ts_available()` is True), shrinking any failure via `ddmin_shrink`.

---

### 4.2 Track B — Pure-Stdlib Adaptive Kernel (`engine/cotouch/adaptive.py` + `tests/test_adaptive.py`)

**Scope Ownership (Phase 1 Worker `worker-adaptive`):**
- Creates `engine/cotouch/adaptive.py` and `tests/test_adaptive.py`. Does not modify existing engine files in Phase 1.

**Core Contracts (Aligned to Real `scan.py` / `evo.py` Topology):**

1. **Online Edge-Conductance Learner:**
   ```python
   def learn_repo_edge_weights(
       cg: dict[str, Any],
       evo_idx: dict[str, Any] | None,
       prior_weights: dict[str, float] | None = None,
       *,
       max_train_commits: int = 120,
       shrinkage_tau: float = 12.0,
       learning_rate: float = 0.45,
       min_weight: float = 0.12,
       max_weight: float = 1.35,
   ) -> dict[str, Any]:
   ```
   - **Guard Against Partial / Subgraph Inputs:** If `cg.get("localSubgraph")` is True, or `not evo_idx`, or `not evo_idx.get("available")`, or `not evo_idx.get("fileList")`, or `not evo_idx.get("commits")`, returns `{"calibrated": False, "commitsUsed": 0, "weights": dict(prior_weights or DEFAULT_PPR_WEIGHTS), "relationStats": {}}`.
   - **Exact `evo_idx["commits"]` Decoding:** `evo_idx["commits"]` is `dict[sha12, list[int]]` (insertion-ordered newest-first from `git log`) indexing into `file_list = evo_idx["fileList"]`. Iterates in **dict insertion order** (never sorting hex SHAs!), decoding valid file strings `{file_list[i] for i in idxs if 0 <= i < len(file_list)}` and filtering to focused commits `2 <= len(commit_files) <= 12` up to `max_train_commits`. If `< 5` focused commits remain, returns `calibrated: False`.
   - **Virtual Node Prefix Projection:** Identifies virtual bridge nodes strictly by **node-ID prefix** `nid.startswith(("api:", "db:table:", "state:store:", "event:", "cache:", "lock:", "perm:", "config:"))` (because `api:*` carries `meta["file"] == controller_file` in `scan.py`!). Projects 1-hop file edges (`s_file != t_file`, non-virtual endpoints) AND 2-hop virtual bridges (`file_A --r1--> virt <--r2-- file_B`, `file_A != file_B`, crediting both `r1` and `r2`, capped at hub degree `<= 40` per virtual node).
   - **Empirical Bayes Update:** Computes degree-normalized exposure $N_r$ and co-change hits $H_r$ per relation $r$, global neighbor hit rate $\bar{p}$, and updates `w_r = clip(w_prior * exp(learning_rate * (N_r / (N_r + shrinkage_tau)) * log((p_hat + 1e-4) / (p_bar + 1e-4))), min_weight, max_weight)`.

2. **1-WL Structural Cohort Clustering & Hypergeometric Deviation Detector:**
   ```python
   def detect_wl_topological_deviations(
       cg: dict[str, Any],
       prof: dict[str, Any] | None = None,
       *,
       focus_files: set[str] | None = None,
       min_cohort_size: int = 5,
       min_consensus_ratio: float = 0.80,
       max_p_value: float = 0.02,
   ) -> list[dict[str, Any]]:
   ```
   - **Real `cg` Graph Projections (Critical Topology Alignment):**
     1. **Handler-Level API Endpoint Subjects:** Projects `api:<VERB> <PATH>` (`role == "api_endpoint"`) paired with its `HANDLED_BY -> be:class:<Controller>` edge (`handler = api_meta.get("handler", "")`). Stratifies `verb_kind = "READ"` (`GET`/`HEAD`/`OPTIONS`) vs `"MUTATION"` (`POST`/`PUT`/`PATCH`/`DELETE`). Resolves method-scoped `ADVISES` on the controller node (`any(pt.get("classWide") or handler in (pt.get("methods") or ()) for pt in (e.get("advisedPoints") or ()))`, or wildcard `symbols` when `advisedPoints` is empty) and method-scoped `CHECKS_PERMISSION` (`ev == f"{ctrl_file}#{handler}"` or `"#"` not in `ev`, or `bool(api_meta.get("guardAnnotations"))`).
     2. **Table-Writer Subjects:** Resolves tables written by `service`/`job`/`controller` nodes via `set().union(*meta.get("methodWriteTables", {}).values())` UNION indirect `CALLS_REPO_WRITE -> Mapper -> (WRITES_TABLE | BINDS_XML -> Xml -> WRITES_TABLE) -> db:table:<T>` UNION direct `WRITES_TABLE -> db:table:<T>`. Attaches class-level `LOCKS_KEY`, `EVICTS_KEY`, `PUBLISHES_EVENT`, and `ADVISES` features.
     3. **Cross-Language Enum Gate Subjects:** Matches TS/Vue `meta["enumLiteralGates"]` (`record`/`switch` gates) and Java `meta["enumDispatches"]` against backend `role == "enum"` `meta["enumConstants"]` using constant DF distinctiveness (no graph edge required).
   - **Statistical Test:** Pure-Python `hypergeom_upper_tail_p(N, K, n, k)` via `math.lgamma`. When a cohort covers nearly all same-role entities in a small repo (`N < n + 3`), falls back to binomial consensus surprise `0.5 ** k <= max_p_value` requiring `n >= 6`, `k >= 5`, and `k / n >= 0.83`.
   - **Output Schema (Ready for `check_diff.py` & `audit.py`):**
     ```python
     {
         "code": "WL_TOPOLOGICAL_DEVIATION",
         "severity": "MEDIUM",
         "confidence": "HEURISTIC",
         "file": outlier_file,
         "editedFile": outlier_file,
         "missingFile": outlier_file,
         "subject": subject_label,
         "missingFeature": feat,
         "cohortKey": cohort_key,
         "consensus": f"{k}/{n}",
         "pValue": round(p_val, 5),
         "exemplarPeers": exemplar_files[:2],
         "message": msg,
     }
     ```

---

### 4.3 Track C — Git Omission Rule Synthesis, CEGIS Replay & Bayesian Survival (`engine/cotouch/evolve.py` + `tests/test_evolve.py`)

**Scope Ownership (Phase 1 Worker `worker-evolve`):**
- Creates `engine/cotouch/evolve.py` and `tests/test_evolve.py`. Does not modify existing engine files in Phase 1.

**Pinned Cross-Module Schemas & Function Signatures:**

1. **`.cotouch/learned-rules.json` Rule Entry Schema (`schemaVersion: 1`):**
   ```python
   {
       "id": "LRN-a1b2c3d4",
       "status": "ACTIVE",  # "ACTIVE" | "DISABLED" | "RETIRED"
       "trigger": {"role": "enum", "pathGlob": "src/main/java/**/enums/*Enum.java"},
       "target": {"role": "fe_module", "pathGlob": "web:views/**/*Gate.ts"},
       "bridge": "shared_enum_family",  # "graph_1hop" | "graph_2hop_channel" | "shared_enum_family" | "shared_stem_token" | "exact_pair"
       "evidence": {
           "support": 2,
           "evaluatedCommits": 120,
           "recallHits": 2,
           "falsePositives": 0,
           "fpRate": 0.0,
           "triggerPrecision": 1.0,
           "sampleCommits": ["a1b2c3d4", "e5f6a7b8"],
       },
       "message": "Learned co-change rule: edits to trigger historically required syncing target.",
   }
   ```
   - `learned_rules_path(root: Path) -> Path` (`root / ".cotouch" / "learned-rules.json"`)
   - `load_learned_rules(root: Path, include_inactive: bool = False) -> list[dict[str, Any]]`
   - `save_learned_rules(root: Path, rules: list[dict[str, Any]], *, replace: bool = False) -> Path` (when `replace=False`, merges by `id` preserving existing `"DISABLED"`/`"RETIRED"` status; when `replace=True`, writes the exact `rules` list for `prune --prune-learned-rules`).

2. **Sibling Path Normalization & Multi-Repo Omission Pair Miner:**
   - `normalize_repo_rel_path(rel: str, alias: str = "", src_base: str = "") -> str`:
     Normalizes slashes, strips leading `./`, and if `alias` is non-empty, strips leading `src_base.strip("/") + "/"` (when matching segment boundary) and prepends `f"{alias}:"` so peer Git paths match `cg["nodes"][*]["file"]` 1-to-1!
   - `mine_followup_omission_pairs(root: Path, sib_map: dict[str, dict[str, Any]] | None = None, flags: list[dict[str, Any]] | None = None, *, max_commits: int = 400, max_gap_commits: int = 5, max_gap_hours: float = 72.0) -> dict[str, Any]`:
     Mines intra-repo follow-up fix commits in `root` and each explicit git-backed `sib_map` peer (strictly `root-only` when `sib_map` is empty!), merges cross-repo timelines by `(author, timestamp)` within `<= 4.0` hours when `C_fix` carries an explicit fix-intent subject (`fix`/`bug`/`sync`/`补`/`漏`/`同步`), and ingests open `gap`/`bypass` flags referencing `src -> dst` paths.

3. **Graph Anti-Unification & 3-Round CEGIS Replay Filter:**
   - `synthesize_and_verify_rules(root: Path, cg: dict[str, Any], sib_map: dict[str, dict[str, Any]] | None = None, flags: list[dict[str, Any]] | None = None, *, max_commits: int = 400, max_replay_commits: int = 200, max_fp_rate: float = 0.02, min_support: int = 2) -> dict[str, Any]`
   - Requires BOTH `fp_rate <= max_fp_rate` (`0.02`) AND `trigger_precision = recall_hits / max(1, recall_hits + fp_count) >= 0.50` across `cleanCommits[:max_replay_commits]`, recursively tightening `(pathGlob -> bridge -> exact_pair)` across 3 CEGIS rounds using false-positive commits as counterexamples.

4. **Declarative Matcher & Pure Beta-Binomial Telemetry Reconciler:**
   ```python
   def evaluate_learned_rules(
       cg: dict[str, Any],
       changed_files: set[str],
       rules: list[dict[str, Any]],
       telemetry: dict[str, dict[str, Any]] | None = None,
       *,
       all_known_files: list[tuple[str, str, str]] | None = None,
       dampen_threshold: float = 0.35,
   ) -> dict[str, list[dict[str, Any]]]:
   ```
   - `all_known_files` optional list of `(node_id, file, role)` allows `brief.py` to pass full SQLite `nodes` catalog when `cg.get("localSubgraph")` is True!
   - Emits findings with exact `check_diff`-compatible keys:
     `{"code": "LEARNED_COCHANGE_RULE", "ruleId": r["id"], "severity": "MEDIUM", "confidence": "HEURISTIC", "editedFile": src, "missingFile": dst, "bridge": r["bridge"], "message": msg}` (or diverts to `"dampenedBlindSpots"` when dampened).
   - **Pure Reconciler Signature:**
     ```python
     def reconcile_rule_telemetry(
         telemetry: dict[str, dict[str, Any]],
         pending_observations: list[dict[str, str]],
         current_head_sha: str,
         changed_files_by_base_sha: dict[str, set[str]],
         false_positive_flags: list[dict[str, Any]] | None = None,
         *,
         prior_alpha: float = 3.0,
         prior_beta: float = 1.0,
     ) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
     ```
     - Telemetry row dict keys: `{"ruleId": str, "alpha": float, "beta": float, "firedCount": int, "adoptedCount": int, "ignoredCount": int, "fpFlags": int, "appliedFlagIds": list[str], "posteriorPrecision": float}`.
     - Observation dict keys (ONLY for co-change rules where `missingFile != editedFile` and `missingFile` was untouched at `baseSha`): `{"baseSha": str, "ruleId": str, "missingFile": str}`.
     - In-file anomaly `WL_TOPOLOGICAL_DEVIATION` (`editedFile == missingFile`) is NEVER inserted into `pending_observations`; it is dampened solely via `false-positive` flags matching `WL_TOPOLOGICAL_DEVIATION` or `WL_TOPOLOGICAL_DEVIATION:<cohortKey>:<missingFeature>` (each flag adds `+2.5` to `beta` once, tracked in `appliedFlagIds`).

---

### 4.4 Phase 2 — Coordinator Integration Wiring (8 Touchpoints)

1. **`engine/cotouch/store.py` (`STORE_SCHEMA_VERSION`: `2` -> `3`) & `engine/cotouch/cache.py`:**
   - Adds SQLite tables `adaptive_weights`, `rule_telemetry`, and `rule_observations` plus helper functions `load_adaptive_weights`, `save_adaptive_weights`, `load_rule_telemetry`, `save_rule_telemetry`, `load_rule_observations`, `save_rule_observations`, and `list_all_store_file_nodes(root)`.
   - If Worker A modified `contracts.py`, also bumps `CACHE_FORMAT_VERSION` (`32` -> `33`) and `FILE_RECORDS_FORMAT_VERSION` (`24` -> `25`) in `cache.py`.
2. **`engine/cotouch/query.py` & `engine/cotouch/cli.py` (`_get_code_graph`):**
   - When `not cg.get("localSubgraph")`, loads cached `adaptive_weights(head_sha)` from SQLite or trains via `learn_repo_edge_weights(cg, load_or_build_evo_index(root, need_commits=True))` and caches in SQLite; when `cg.get("localSubgraph")` is True, only reads existing cached `adaptive_weights(head_sha)` from SQLite (never trains on a partial subgraph!). Attaches `cg["learnedEdgeWeights"]`, consumed by `build_traversal_index` -> `_ensure_ppr_index`.
3. **`engine/cotouch/check_diff.py`:**
   - Reconciles SQLite `rule_observations` when `HEAD` advances + syncs `flags.jsonl` `false-positive` flags; runs `evaluate_learned_rules` (`LEARNED_COCHANGE_RULE`, `MEDIUM`) and `detect_wl_topological_deviations(..., focus_files=changed)` (`WL_TOPOLOGICAL_DEVIATION`, `MEDIUM`); registers `"ruleId"`, `"missingFeature"`, `"cohortKey"` in `emit()` `sub_key`/`extra_ack_k`; diverts dampened heuristic hits (`posteriorPrecision < 0.35`) to `blindSpots` without flipping `clean` to `False`; records new co-change `rule_observations` (`missingFile != editedFile`).
4. **`engine/cotouch/audit.py`:**
   - Appends whole-repo `detect_wl_topological_deviations` findings directly into `staticGuardFindings` in `run_shape_check` (`MEDIUM`, respects `in_scope` / `focus_files`, never blocks `--strict`).
5. **`engine/cotouch/brief.py`:**
   - Evaluates active non-dampened `.cotouch/learned-rules.json` rules against seed files (passing `list_all_store_file_nodes(root)` when `cg.get("localSubgraph")` is True), injecting complete touchpoint dicts (`entity`, `file`, `role`, `hop=2`, `via`, `confidence="HEURISTIC"`, `reasons`) and exposing `learnedRulesMatched`.
6. **`engine/cotouch/eval.py`, `engine/cotouch/hygiene.py` & `engine/cotouch/cli.py`:**
   - `cotouch eval --learn-rules [--apply-rules] [--max-fp-rate 0.02] [--min-support 2]` converts `inv` via `build_code_graph_payload(inv)`, runs `synthesize_and_verify_rules`, attaches `"ruleSynthesis"` to `eval` output, and saves `.cotouch/learned-rules.json` when `--apply-rules` is set.
   - `cotouch prune [--prune-learned-rules]` forwards `sib` (`sib_map`) into `run_prune_audit`, reports `learnedRuleHealth` (active, dampened, dead-glob rules respecting `sib_map`), and prunes dampened/dead rules via `save_learned_rules(..., replace=True)` when `--prune-learned-rules` is passed.
7. **`engine/cotouch/mcp_server.py` (`cli.py` ↔ `mcp_server.py` Parity):**
   - Exposes `blindSpots` in `_check_diff_structured` and `cotouch_check_diff.outputSchema`; exposes `learnedRulesMatched` in `_brief_structured` and `cotouch_brief.outputSchema`.
8. **`skills/cotouch-curate/SKILL.md` + `bundled_skills` & `tests/test_engine.py`:**
   - Syncs `cotouch-curate/SKILL.md` byte-identically; extends `heuristic_codes` AST guard in `tests/test_engine.py` with `"WL_TOPOLOGICAL_DEVIATION"` and `"LEARNED_COCHANGE_RULE"` and adds full integration tests.
