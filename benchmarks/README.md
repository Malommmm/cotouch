# Public Multi-Stack Benchmark Suite (`v5.0.0` Native Rust Gate & Legacy `Schema v3` Baseline)

Every metric below is generated on public open-source repositories in **100% Zero-Doc Mode** (`0` hand-written `docs/cotouch/*.md` files, `0` external LLM API calls, `100%` offline execution).

## `v5.0.0` Native Rust Real-Repo Benchmark Gate (`target/release/cotouch`, SHA-256 `6920506e3b00...`)

All three v5 benchmark runners invoke the compiled native Rust `cotouch` binary (`COTOUCH_BIN` → `target/release/cotouch(.exe)` → `cotouch` on `PATH`) with **zero** Python `engine/` imports:

```bash
cargo build --release -p cotouch-cli
python benchmarks/run_omission_benchmark.py --out benchmarks/results/omission-benchmark.json
python benchmarks/run_real_repo_audit.py --out benchmarks/results/real-repo-audit.json
python benchmarks/run_v5_real_repo_gate.py --out benchmarks/results/v5-multistack-gate.json
```

Committed v5 raw JSON artifacts: [`results/v5-multistack-gate.json`](results/v5-multistack-gate.json) · [`results/real-repo-audit.json`](results/real-repo-audit.json) · [`results/omission-benchmark.json`](results/omission-benchmark.json)

### A. Multi-Stack Cold / Warm Native CLI Latency & Graph Scale (7 Established OSS Repos + 1 Rust Axum/SQLx Repo)

| Repository (`Pinned Commit`) | Ecosystem | Indexed Files | Nodes / Edges | Extracted (`EP / Table / Store / XML / Type / Regions`) | Channels (`Event / Cache / Lock / Perm`) | Cold CLI → Warm CLI Median | `check --all` (`H / M`) |
| --- | --- | ---: | :---: | :---: | :---: | :---: | :---: |
| [`elunez/eladmin`](https://github.com/elunez/eladmin) (`6d7cddc64178`) | Spring Boot + JPA + Redis + RBAC | 503 | `1,314 / 1,226` | `144 / 37 / 0 / 0 / 224 / 1,031` | `0 / 0 / 0 / 8` | `1,414.8 ms` → **`309.6 ms`** | `3 / 67` |
| [`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot) (`909c80430912`) | Java + Vue 3 Monorepo | 2,869 | `6,797 / 5,897` | `1,017 / 175 / 12 / 64 / 959 / 6,054` | `1 / 13 / 0 / 277` | `52,003.3 ms` → **`1,010.1 ms`** | `14 / 307` |
| [`Netflix/dispatch`](https://github.com/Netflix/dispatch) (`dd2837e82a0b`) | Python FastAPI + SQLAlchemy + Vue | 1,307 | `2,794 / 1,597` | `336 / 17 / 0 / 0 / 322 / 2,596` | `0 / 0 / 0 / 0` | `5,669.9 ms` → **`471.3 ms`** | `111 / 2` |
| [`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin) (`02d4399d7c0f`) | Pure Vue 3 + Pinia + TS | 483 | `711 / 49` | `3 / 0 / 6 / 0 / 90 / 1,661` | `0 / 0 / 0 / 3` | `1,346.5 ms` → **`293.4 ms`** | `0 / 0` |
| [`macrozheng/mall`](https://github.com/macrozheng/mall) (`dcaa93b31503`) | Java Spring + MyBatis XML | 642 | `1,797 / 1,714` | `239 / 76 / 0 / 104 / 293 / 0` | `2 / 0 / 0 / 0` | `1,466.6 ms` → **`311.2 ms`** | `15 / 102` |
| [`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro) (`8a508568ae57`) | Java Spring + MyBatis-Plus (7k+ files) | 8,653 | `46,508 / 212,678` | `3,565 / 618 / 0 / 29 / 6,123 / 33` | `8 / 3 / 2 / 1,477` | `37,570.8 ms` → **`2,770.5 ms`** | `339 / 4,506` |
| [`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus) (`835246ebeb7b`) | Java + `BaseMapperPlus<T,V>` | 827 | `2,693 / 2,173` | `296 / 91 / 0 / 32 / 665 / 0` | `12 / 19 / 0 / 145` | `1,778.3 ms` → **`520.9 ms`** | `7 / 133` |
| [`launchbadge/realworld-axum-sqlx`](https://github.com/launchbadge/realworld-axum-sqlx) (`f1b256547732`) | Rust Axum + SQLx + Postgres Migrations | 16 | `53 / 48` | `10 / 5 / 0 / 0 / 21 / 0` | `0 / 0 / 0 / 0` | `318.1 ms` → **`199.9 ms`** | `0 / 6` |

### B. `v5.0.0` Accuracy, False-Block & Giant-Page `slice` Gates

| Gate | Result | Threshold | Status |
| --- | :---: | :---: | :---: |
| **Omission Benchmark (`run_omission_benchmark.py`)** | `10/10` (`100.0%`) caught, `0/6` (`0.0%`) false alarms, **`F1 = 1.0000`** *(total `6.082 s` on Windows, avg CLI `236.12 ms`; F07 reports native code `FE_ORPHAN_API`)* | `10/10`, `0/6`, `F1 = 1.0` | PASS |
| **80-Commit Real-Repo Audit (`run_real_repo_audit.py`)** | `mall` (`40`) + `RuoYi-Vue-Plus` (`40`): **`0/80` (`0.0%`)** `--strict` `HIGH` false blocks; **`3/80` (`3.8%`)** `MEDIUM` reminders (`dcaa93b3`, `ae882b8e`, `56b73f04`) | `0.0%` `HIGH`, `< 5.0%` `MEDIUM` | PASS |
| **13-Case Real-Repo Adversarial Suite** | **`6/6`** faults caught with exact strict exit codes (`MALL_F1..F3` exit 1; `MALL_F4..F5`, `RVP_F6` exit 0); **`0/7`** false alarms (`MALL_N5` suppressed `3` via inline `cotouch-ack`; `91a71f5c` & `42b5dd19` clean) | `6/6` caught, `0/7` false alarms | PASS |
| **93-Commit Multi-Stack Gate (`run_v5_real_repo_gate.py`)** | `mall` (`40`, `0H/1M`) + `RuoYi-Vue-Plus` (`40`, `0H/2M`) + `realworld-axum-sqlx` (`13`, `0H/0M`): **`0/93` (`0.0%`)** `HIGH`, **`3/93` (`3.2%`)** `MEDIUM` | `>= 80` commits, `0.0%` `HIGH`, `< 5.0%` `MEDIUM` | PASS |
| **Giant-Page `cotouch slice` (3,200-line Vue SFC fixture)** | **`15 / 3,200`** lines (**`99.53%`** compressed), warm CLI **`57.98 ms`** median (`63.04 ms` p95); Rust library hot `slice_region` (`slicer_test`, 3,216-line CRLF Chinese Vue): **`2.401 ms`** (`41 / 3,216` lines, `98.7%` compressed) | `>= 85%` compression, `< 30 ms` lib, `< 70 ms` warm CLI | PASS |

- **Omission baseline comparison (`v5.0.0`, `Schema v2`)**: `compiler_and_syntax_gate` `0/10` (`F1 0.0000`), `direct_call_graph_1hop` `1/10` & `5/6` false alarms (`F1 0.1250`), `naive_import_1hop_guard` `2/10` & `6/6` false alarms (`F1 0.2222`), **`cotouch check` `10/10` & `0/6` false alarms (`F1 1.0000`)**.
- **Real-OSS giant-SFC observation (honest gap)**: None of the 3 cloned frontend OSS repos contained a single SFC `>= 3,000` lines; the largest was `jeecgboot-vue3/src/views/super/airag/aiapp/components/AiAppSettingModal.vue` (`2,106` lines), which returned `0` extracted regions (`regionCount: 0`, warm CLI `829.39 ms` including full 2,869-file index check) — tracked as a post-v5 `sfc_vue` Options-API / `<BasicModal>` follow-up.

---

## Historical `v2.9` / `v3.0` Python Engine Baseline (`Schema v3` Reference)

The sections below retain the prior Python-engine `Recall@k`, `codebase-memory-mcp 0.12.1`, and `GitNexus 1.6.12` comparison artifacts for historical reference (`eladmin.json`, `jeecg-boot.json`, `netflix-dispatch.json`, `vue-pure-admin.json`, `mall.json`, `ruoyi-vue-pro.json`, `ruoyi-vue-plus.json`, `dual-repo-benchmark.json`, `token-savings-benchmark.json`).

## Methodological & Anti-Overfitting Guarantees (`Schema v3`)

1. **Transparent Freeze & Split Provenance (`v2.8` vs `v2.9`)**:
   - **Fresh Post-Freeze `v2.9.0` Blind Holdout**: Before cloning or evaluating **[`elunez/eladmin`](https://github.com/elunez/eladmin)** (`6d7cddc64178`, 21k+★ Spring Boot + JPA `@Entity` + `@Query` + Redis + `@PreAuthorize` RBAC), all 23 `engine/cotouch/*.py` files were frozen at `v2.9.0` (**`SHA-256: 7b8bf5cb63602b1e8cd16877b3c03514db87daf8c4e8e4faad822f740de2bd47`**, verified via `benchmarks/run_real_repo_audit.py`) and never modified afterward.
   - **Prior `v2.8` Holdouts (Re-evaluated at `v2.9`)**: **[`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot)**, **[`Netflix/dispatch`](https://github.com/Netflix/dispatch)**, and **[`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin)** were originally selected as blind holdouts at `v2.8.0` and re-evaluated after `v2.9.0`'s channel and incremental-cache upgrades; we label them `blind-at-v28-reevaluated-v29` rather than claiming untouched `v2.9` blindness.
   - **Development Benchmarks**: **[`macrozheng/mall`](https://github.com/macrozheng/mall)**, **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro)**, and **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus)**.
2. **Symmetric Top-`k` Truncation (`k = 10, 20, 38, 71`)**: Every ranked method produces an ordered candidate list `ordered` and is strictly truncated to `ordered[:k]` (`maxPredictedFiles <= k` on both sides).
3. **Strict Separation of Static vs. Past-History Signals**:
   - **Static-only comparison (`0` Git commit history)**: `untyped_import_2hop_connectivity` (Adamic-Adar), `codebase_memory_mcp_native_calls_2hop`, `codebase_memory_mcp_2hop_connectivity`, and **`cotouch_static`** (`RRF(Typed Local-Push PPR, Smart-BFS)`).
   - **Past-history-fused comparison (strictly leak-free online temporal split)**: `import_2hop_plus_evo` vs **`cotouch_hybrid`** (`RRF(Past-Git-Evo, Typed-PPR, Smart-BFS)`), where predictions for test commit $t$ only observe commits strictly older than $t$ (filtering $>30$-file tangled sweeps).
4. **Transparent Competitor Evaluation (`codebase-memory-mcp 0.12.1`)**:
   - Because `codebase-memory-mcp`'s native `trace_path` tool accepts a `function_name` and defaults to `mode="calls"`, we report **both** its native bidirectional 2-hop call-trace projection (`codebase_memory_mcp_native_calls_2hop`) **and** a steelmanned Adamic-Adar connectivity ranking over its full exported Tree-sitter structural graph (`CALLS`, `USAGE`, `IMPORTS`, `IMPLEMENTS`, `INHERITS`, `OVERRIDE`, `WRITES`, `HANDLES`, `DECORATES`, `HTTP_CALLS`, `ASYNC_CALLS`).
   - Repositories with $\le 2,000$ production files run `index_repository(mode="full")`; repositories with $> 2,000$ files (`ruoyi-vue-pro`, 7,331 files) run `mode="fast"` because `mode="full"`'s quadratic TF-IDF doc-similarity pass exceeded 135s while `fast` builds the full Tree-sitter structural graph in ~25s.
5. **Tangled-Commit Stratification (Herzig & Zeller, MSR 2013)**: Each JSON artifact reports both all evaluated commits (`2..25` files) and focused `2..10`-file logical co-changes (`focusedCommitsCurveAtK`) separated from `11..25`-file sweeping refactors (`sweepingCommitsCurveAtK`).

---

## Reproduce Any Repository in One Command

```bash
# Post-freeze v2.9.0 untouched blind holdout (Spring Boot + JPA + Redis + @PreAuthorize RBAC)
python benchmarks/run_oss_benchmark.py --preset eladmin          --with-codebase-memory --out benchmarks/results/eladmin.json

# Prior v2.8 multi-stack holdouts re-evaluated at v2.9 (Java+Vue3, Python FastAPI, Pure Vue3+Pinia)
python benchmarks/run_oss_benchmark.py --preset jeecg-boot       --with-codebase-memory --out benchmarks/results/jeecg-boot.json
python benchmarks/run_oss_benchmark.py --preset netflix-dispatch --with-codebase-memory --out benchmarks/results/netflix-dispatch.json
python benchmarks/run_oss_benchmark.py --preset vue-pure-admin   --with-codebase-memory --out benchmarks/results/vue-pure-admin.json

# Development & prior Java benchmarks
python benchmarks/run_oss_benchmark.py --preset mall             --with-codebase-memory --out benchmarks/results/mall.json
python benchmarks/run_oss_benchmark.py --preset ruoyi-vue-pro    --with-codebase-memory --out benchmarks/results/ruoyi-vue-pro.json
python benchmarks/run_oss_benchmark.py --preset ruoyi-vue-plus   --with-codebase-memory --out benchmarks/results/ruoyi-vue-plus.json

# Real-repository 80-commit historical false-block replay + 13 adversarial fault/benign injections (mall + RuoYi-Vue-Plus)
python benchmarks/run_real_repo_audit.py --out benchmarks/results/real-repo-audit.json

# Controlled 10-fault + 6-clean-control cross-layer omission benchmark (with codebase-memory-mcp)
python benchmarks/run_omission_benchmark.py --with-codebase-memory --out benchmarks/results/omission-benchmark.json

# Separated Dual-Repo (Frontend Git Repo + Backend Git Repo) full-stack benchmark (mall + mall-admin-web & ruoyi-vue-pro + yudao-ui-admin-vue3)
python benchmarks/run_dual_repo_benchmark.py --workspace <dir-with-repo-pairs> --out benchmarks/results/dual-repo-benchmark.json

# Pre-edit exploration token & turn savings benchmark (steelmanned grep+read vs cotouch brief/query/api-impact across eladmin + mall dual-repo)
python benchmarks/run_token_savings_benchmark.py --workspace /tmp/cotouch-bench-repos --out benchmarks/results/token-savings-benchmark.json
```

*(Omit `--with-codebase-memory` to run 100% offline with zero external binary download.)*

Committed raw JSON artifacts:
- [`results/token-savings-benchmark.json`](results/token-savings-benchmark.json) · [`results/dual-repo-benchmark.json`](results/dual-repo-benchmark.json) · [`results/eladmin.json`](results/eladmin.json) · [`results/real-repo-audit.json`](results/real-repo-audit.json) · [`results/omission-benchmark.json`](results/omission-benchmark.json)
- [`results/jeecg-boot.json`](results/jeecg-boot.json) · [`results/netflix-dispatch.json`](results/netflix-dispatch.json) · [`results/vue-pure-admin.json`](results/vue-pure-admin.json)
- [`results/mall.json`](results/mall.json) · [`results/ruoyi-vue-pro.json`](results/ruoyi-vue-pro.json) · [`results/ruoyi-vue-plus.json`](results/ruoyi-vue-plus.json)

---

## 1. Repository & Extraction Overview Across 3 Ecosystems

| Repository (`Pinned Commit`) | Ecosystem & Split | Prod Files | Extracted Assets (`Endpoints / FE Routes / Virtual Stores / Tables / XMLs / Methods`) | Invisible Channels (`Event·MQ / Cache / Lock / Perm / Config`) | `cotouch` Cold → Warm Cache | `codebase-memory-mcp` Code→Table Edges |
| --- | --- | ---: | :---: | :---: | :---: | :---: |
| **[`elunez/eladmin`](https://github.com/elunez/eladmin)** (`6d7cddc64178`) | Spring Boot + JPA + Redis + RBAC · **`v2.9` Untouched Blind Holdout** | 473 | `138 / 9 / 0 / 45 / 0 / 1,231` | `1 / 9 / 0 / 59 / 2` | `2.26 s` → **`0.11 s`** | **0** |
| **[`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot)** (`909c80430912`) | Java + Vue 3 Monorepo · `v2.8` Holdout *(re-run v2.9)* | 1,838 | `932 / 178 / 22 (11 Pinia + 11 Composable) / 174 / 74 / 7,705` | `52 / 22 / 0 / 277 / 6` | `27.73 s` → **`0.19 s`** | **0** |
| **[`Netflix/dispatch`](https://github.com/Netflix/dispatch)** (`dd2837e82a0b`) | Python FastAPI + SQLAlchemy · `v2.8` Holdout *(re-run v2.9)* | 1,214 | `290 / 83 / 0 / 8 / 0 / 2,590` | `29 / 6 / 0 / 0 / 4` | `5.26 s` → **`0.12 s`** | **0** |
| **[`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin)** (`02d4399d7c0f`) | Pure Vue 3 + Pinia + TS · `v2.8` Holdout *(re-run v2.9)* | 462 | `0 / 121 / 7 (6 Pinia + 1 Composable) / 0 / 0 / 618` | `10 / 0 / 0 / 3 / 0` | `2.73 s` → **`0.13 s`** | **0** |
| **[`macrozheng/mall`](https://github.com/macrozheng/mall)** (`dcaa93b31503`) | Java Spring + MyBatis XML · Dev Benchmark | 625 | `246 / 0 / 0 / 76 / 104 / 3,945` | `1 / 4 / 0 / 0 / 8` | `2.64 s` → **`0.13 s`** | **0** |
| **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro)** (`8a508568ae57`) | Java Spring + MyBatis-Plus · Dev Benchmark | 7,331 | `3,619 / 0 / 0 / 443 / 29 / 25,756` | `25 / 26 / 4 / 1,481 / 3` | `28.23 s` → **`0.43 s`** | **0** |
| **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus)** (`835246ebeb7b`) | Java + `BaseMapperPlus<T,V>` · Dev Benchmark | 731 | `292 / 0 / 0 / 82 / 32 / 3,090` | `12 / 21 / 0 / 140 / 0` | `2.76 s` → **`0.15 s`** | **0** |

---

## 2. Symmetric `Recall@k` Across All 6 Repositories (`ordered[:k]` Hard Cap on Every Method)

### A. Pure Static Comparison (`0` Git Commit History Used)

| Repository | `cbm` Native `trace_path` (`R@10 / R@38`) | `cbm` Exported Graph + AA (`R@10 / R@38 / R@71`) | `untyped_import` + AA (`R@10 / R@38 / R@71`) | **`cotouch` Static (`RRF(PPR, BFS)`)** (`R@10 / R@38 / R@71`) |
| --- | :---: | :---: | :---: | :---: |
| **`eladmin`** *(JPA+RBAC `v2.9` Blind)* | 18.38% / 40.63% | 22.30% / 49.02% / 59.43% | 22.65% / 43.36% / 47.20% | **22.78% / 49.32% / 64.16%** |
| **`JeecgBoot`** *(Java+Vue3)* | 16.53% / 28.93% | 29.82% / **47.94%** / **56.60%** | 29.20% / 39.60% / 42.27% | **30.17%** / 44.84% / 54.19% |
| **`vue-pure-admin`** *(Vue3+Pinia Blind)* | 11.82% / 24.20% | 22.14% / 41.29% / 47.73% | **32.33%** / 51.26% / 55.39% | 31.29% / **53.98%** / **64.83%** |
| **`Netflix/dispatch`** *(FastAPI Blind)* | 17.22% / 28.14% | **22.21%** / 39.86% / 48.49% | 21.63% / **41.63%** / 49.04% | 20.52% / 41.31% / **50.52%** |
| **`macrozheng/mall`** *(Java+XML)* | 14.38% / 23.73% | 30.75% / 49.62% / 58.34% | 34.56% / 46.58% / 49.69% | **42.86% / 63.00% / 70.26%** |
| **`ruoyi-vue-pro`** *(Java Large)* | 11.02% / 18.73% | 21.10% / 37.93% / 48.36% | 24.90% / 45.44% / 52.27% | **27.51% / 50.88% / 63.31%** |
| **`RuoYi-Vue-Plus`** *(Java Custom Base)* | 15.90% / 32.13% | 30.55% / 53.35% / 66.01% | 31.61% / 54.74% / 63.61% | **33.34% / 56.80% / 68.45%** |

- Replacing hard 2-hop BFS pruning with **Typed Local-Push PPR + Smart-BFS RRF + Event/MQ/Cache/Permission/Config/Lock channels** eliminates the previous large-budget recall drop: **with zero Git history**, `cotouch_static` beats `untyped_import_2hop_connectivity` at every `k ∈ {10, 38, 71}` across **all 4 Java repositories** and at `k ∈ {38, 71}` on `vue-pure-admin` (`+9.44pp` over `untyped_import` on `vue-pure-admin @71`, `+16.42pp` on `mall @38`).

### B. Full Production Mode: Past Git History + Post-Pinning Delivered `brief` (`cotouch_delivered_brief_hybrid`)

Both raw RRF (`cotouch_hybrid`) and the **exact user-facing `cotouch brief` output after Top-3 confidence-ranked bypass pinning & sibling implementation folding** (`cotouch_delivered_brief_hybrid`) are measured side-by-side against `import_2hop_plus_evo`:

| Repository | `import + Git history` `R@10 / R@38` | `cotouch` Raw Hybrid `R@10` | **`cotouch` Delivered `brief` `R@10`** *(All / Focused `2..10`f)* | **`cotouch` Delivered `brief` `R@38 / R@71`** | `MapperXML` Recall (`@38`) |
| --- | :---: | :---: | :---: | :---: | :---: |
| **`eladmin`** *(JPA+RBAC `v2.9` Blind)* | **28.81%** / 52.40% | 27.15% | 27.17% / **47.22%** *(vs `43.33%`)* | **56.31% / 67.50%** | — |
| **`JeecgBoot`** *(Java+Vue3)* | 32.30% / 42.00% | **32.92%** | **32.42%** / **43.52%** | **47.21% / 56.11%** | — |
| **`vue-pure-admin`** *(Vue3+Pinia Blind)* | **37.89%** / 56.60% | 37.27% | 37.23% / **45.05%** | **59.34% / 68.83%** | — |
| **`Netflix/dispatch`** *(FastAPI Blind)* | **30.25%** / **51.40%** | 28.48% | 27.35% / 32.85% | 49.44% / **60.40%** | — |
| **`macrozheng/mall`** *(Java+XML)* | 41.35% / 53.49% | **44.77%** | **44.47%** / **60.76%** | **66.20% / 73.10%** | **62.96%** *(cbm: 0.29%)* |
| **`ruoyi-vue-pro`** *(Java Large)* | **33.42%** / 56.51% | 32.29% | 31.95% / **40.29%** | **57.45% / 69.70%** | **68.25%** *(cbm: 0.00%)* |
| **`RuoYi-Vue-Plus`** *(Java Custom Base)* | **40.25%** / 58.98% | 40.06% | 39.46% / **53.09%** | **61.44% / 71.03%** | **36.00%** *(cbm: 0.00%)* |

- **Honest Cross-Stack Observation**: At `@10`, `cotouch`'s delivered `brief` performs on par (`±1.5pp` on Java/Vue) with `import_2hop_plus_evo` while surfacing true `@Scheduled` / MQ / `@EventListener` bypass writers (capped at `<= 3` slots so core Mappers, Entities, and DTOs are never crowded out) and leading across all 5 Java & Vue repositories at `@38` (`+11.78pp` on `mall`, `+5.35pp` on `JeecgBoot`, `+2.66pp` on `vue-pure-admin`, `+2.15pp` on `RuoYi-Vue-Plus`). On `Netflix/dispatch`—where FastAPI `views.py`, `service.py`, `models.py`, and `flows.py` sit in one folder and directly `import` each other—plain Python imports + Git history (`51.40% @38`) perform slightly ahead of `cotouch` (`49.11% @38`), while `cotouch` contributes AST-level FastAPI endpoint topology (`290` endpoints) and SQLAlchemy `WRITES_TABLE` channel separation.

---

## 3. Automated Table & Store Write-Channel / Bypass Discovery Across Stacks

Across all 6 repositories, `codebase-memory-mcp 0.12.1` extracts **`0` code-to-table edges**. `cotouch query --writers` extracts:

- **`dromara/RuoYi-Vue-Plus` (`BaseMapperPlus<Entity, Vo>` + true-bypass vs. peer-writer separation)**: Resolves custom 2-parameter base mappers automatically—separating peer writers on `sys_user` (`SysUserServiceImpl`, `SysLoginService`, `SysRegisterService`, plus 4 folded `IAuthStrategy` implementations) from the **2 true async/batch listeners** (`SysUserImportListener`, `UserLoginSuccessListener`), while filtering out read-only `selectById` callers (`WorkflowSideEffectListener`).
- **`jeecgboot/JeecgBoot` (Blind Holdout Monorepo)**: Simultaneously extracts backend table write channels (`sys_dict`, `sys_role_permission`, `sys_user_role`, `sys_user_position`) and Vue 3 Pinia store write channels (`app-user`, `app`, `app-multiple-tab`, `app-permission`).
- **`Netflix/dispatch` (Blind Holdout FastAPI)**: Separates SQLAlchemy ORM writers across `incident`, `project`, `participant`, and `organization`.
- **`pure-admin/vue-pure-admin` (Blind Holdout Vue 3 + Pinia)**: Extracts Pinia store readers vs. mutators across `pure-app`, `pure-epTheme`, and `pure-multiTags`.
- **`macrozheng/mall` & `YunaiV/ruoyi-vue-pro`**: Separates `@Scheduled` cron jobs (`OrderTimeOutCancelTask`, `PayOrderExpireJob`, `PayOrderSyncJob`, `TradeOrderAutoCancelJob`) and back-office admin mutators (`OmsOrderServiceImpl`) from normal portal/payment services.

---

## 4. Post-Edit Cross-Layer Omission & False-Alarm Benchmark (`cotouch check-diff`)

Pre-edit Top-`k` ranking measures *"which files should an agent read first?"*, whereas `cotouch check-diff` answers **"after an edit compiles cleanly, did it silently break a hidden cross-layer contract?"** [`run_omission_benchmark.py`](run_omission_benchmark.py) runs **10 classic full-stack cross-layer omission faults (`F01`–`F10`)** alongside **6 everyday clean edits (`N01`–`N06`)** on the exact same Git diffs:

| Verification Method | Production Omissions Caught (`10` Faults) | False Alarms on Clean Edits (`6` Controls) | Precision | F1 | Why |
| --- | :---: | :---: | :---: | :---: | --- |
| **Compiler & Syntax Check** *(SQL / Java / XML / TS / Vue)* | `0 / 10` (`0.0%`) | `0 / 6` (`0.0%`) | `0.0000` | `0.0000` | Every cross-layer omission is 100% syntactically & type-valid inside its own layer. |
| **`codebase-memory-mcp 0.12.1` (`CALLS` 1-hop)** | `1 / 10` (`10.0%`) | `6 / 6` (`100.0%`) | `0.1429` | `0.1176` | Only links direct intra-language function calls (`useAuthStore` → `permissionGuard`); misfires on every benign edit. |
| **`naive_import_1hop_guard`** *(1-hop static `import`)* | `2 / 10` (`20.0%`) | `5 / 6` (`83.3%`) | `0.2857` | `0.2353` | Catches direct enum/store imports (`F04`, `F06`), misses all 8 non-import cross-layer channels, and spams false alarms. |
| **`codebase-memory-mcp 0.12.1` (`mode="full"` All Edges 1-hop)** | `3 / 10` (`30.0%`) | `6 / 6` (`100.0%`) | `0.3333` | `0.3158` | Misses all 7 cross-stack/non-AST bindings (`.xml`, `.sql`, `<resultMap>`, `@Scheduled` table bypass, HTTP route, MQ queue, RBAC code) while alerting on 100% of clean edits. |
| **`cotouch check-diff` *(Zero-Doc Mode)*** | **`10 / 10` (`100.0%`)** | **`0 / 6` (`0.0%`)** | **`1.0000`** | **`1.0000`** | Validates specific structural & invisible-channel contracts (`XML`, `DDL`, `<resultMap>`, `Enum→Job`, `Table/Store bypass`, `BE↔FE route`, `MQ`, `Cache`, `RBAC`) with method-level noise suppression. |

### Scenario-by-Scenario Breakdown ([`results/omission-benchmark.json`](results/omission-benchmark.json))

- **10 Cross-Layer Omission Faults Caught (`10 / 10` exact missing target file identified)**:
  - `F01_UNBOUND_MAPPER_XML` (`UNBOUND_MAPPER_XML_METHOD`): `OrderMapper.java` adds method missing from `OrderMapper.xml`.
  - `F02_DDL_COLUMN_UNSYNCED` (`DDL_COLUMN_UNSYNCED`): `V2__add_risk_flag.sql` adds column missing from `TradeOrderDO.java`.
  - `F03_ENTITY_RESULTMAP_UNSYNCED` (`ENTITY_FIELD_UNSYNCED`): `TradeOrderDO.java` adds persisted field missing from explicit `<resultMap>` in `OrderMapper.xml`.
  - `F04_ENUM_CRON_UNTOUCHED` (`ENUM_CONSUMER_UNTOUCHED`): `OrderStatusEnum.java` adds `WAIT_RISK_AUDIT` while `@Scheduled` `OrderExpireJob.java` is untouched.
  - `F05_TABLE_BYPASS_CRON_UNTOUCHED` (`BYPASS_WRITER_UNTOUCHED`): `TradeOrderService.java#payOrder` modifies status write logic while `@Scheduled` table writer `OrderExpireJob.java` (zero direct import) is untouched.
  - `F06_PINIA_STORE_GUARD_BYPASS` (`STORE_BYPASS_MUTATOR_UNTOUCHED`): `useAuthStore.ts` changes state keys while router guard `permissionGuard.ts` (`$patch` mutator) is untouched.
  - `F07_BE_ROUTE_FE_CALLER_DRIFT` (`FRONTEND_API_CONTRACT_UNSYNCED`): `OrderController.java` renames `/api/orders/refund` while `orderApi.ts` (`axios.post`) is untouched.
  - `F08_MQ_PUBLISHER_CONSUMER_DRIFT` (`EVENT_CONSUMER_UNTOUCHED`): `NotifyDispatchService.java` alters `"order.paid.queue"` payload while `@RabbitListener` `PointsGrantConsumer.java` (zero direct import) is untouched.
  - `F09_REDIS_CACHE_EVICT_DRIFT` (`CACHE_CHANNEL_UNTOUCHED`): `OrderQueryService.java` alters Redis key `"trade:order:detail"` serialization while evictor `TradeOrderService.java#cancelOrder` is untouched.
  - `F10_RBAC_PERMISSION_DRIFT` (`PERMISSION_CODE_UNSYNCED`): `OrderController.java` renames `@PreAuthorize` `'trade:order:refund'` while `OrderRefund.vue` (`v-hasPermi`) is untouched.
- **6 Clean Negative-Control Edits (`0 / 6` False Alarms for `cotouch check-diff`)**:
  - `N01_COMMENT_ONLY_EDIT` (Javadoc edit in core write service), `N02_READ_METHOD_IN_WRITE_SERVICE` (editing pure read method `getOrderSummary` inside a service that also writes DB & Redis), `N03_INLINE_SELECT_ANNOTATION_MAPPER` (`@Select` inline SQL needing no XML), `N04_TRANSIENT_ENTITY_FIELD` (`@TableField(exist = false)`), `N05_ADDITIVE_NEW_CONTROLLER_ENDPOINT` (adding `/health` without breaking existing routes), and `N06_SYNCED_FULLSTACK_RBAC_AND_MAPPER` (properly synced `Controller` + `Vue` + `Mapper` + `XML`).

> **Scope Boundary**: This suite evaluates deterministic structural and cross-channel contract omissions across a controlled full-stack Spring + MyBatis + MQ + Redis + Vue 3 + Pinia fixture; `check-diff` does not claim to prove arbitrary algorithmic correctness inside business formulas.

---

## 5. Real-Repository Historical False-Block Audit & Adversarial Fault Injection ([`results/real-repo-audit.json`](results/real-repo-audit.json))

Because synthetic fixtures can overstate real-world signal-to-noise ratio, [`run_real_repo_audit.py`](run_real_repo_audit.py) tests the frozen `v3.0.0` engine (`SHA-256: 0c8eb6ecc0f71f559bf2f83d515bdbf3624c5e73200d452e5a767678c329c743`) directly on **`macrozheng/mall`** (`625` prod files) and **`dromara/RuoYi-Vue-Plus`** (`731` prod files):

1. **80-Commit Real Historical Replay (`40` consecutive commits on `mall` + `40` on `RuoYi-Vue-Plus`, `1..25` code files)**:
   - **`--strict` (`HIGH`) False-Block Rate**: **`0 / 80` (`0.0%`)** — not a single merged historical commit was blocked by `--strict`.
   - **`MEDIUM` Non-Blocking Reminder Rate**: **`2 / 80` (`2.5%`)** — surfaced only on `ae882b8e` (modified `sys_oss_config` cache initialization loop) and `56b73f04` (modified `WorkflowCopyEvent` publisher), with **`0` false warnings on pure log edits (`91a71f5c`, `42b5dd19`)**.
2. **Real-Repo Adversarial Fault Injection + Benign Edit Controls (`13` diffs on `mall` & `RuoYi-Vue-Plus`)**:
   - **6 / 6 Real Faults Caught (`100%`)**:
     - `MALL_F1`: `PortalOrderDao.java` adds `markPaidBatch` without XML (`HIGH` · blocks `--strict` → `PortalOrderDao.xml`)
     - `MALL_F2`: `OmsOrder.java` (plain MyBatis-Generator POJO **without** `@TableName`) adds `riskFlag` missing in `OmsOrderMapper.xml` `<resultMap>` (`HIGH` · blocks `--strict` → `OmsOrderMapper.xml`)
     - `MALL_F3`: `document/sql/mall.sql` adds `oms_order.risk_flag` missing in `OmsOrder.java` (`HIGH` · blocks `--strict` → `OmsOrder.java`)
     - `MALL_F4`: `OmsPortalOrderServiceImpl.java#cancelOrder` alters `oms_order` status write (`MEDIUM` non-blocking advisory → `OrderTimeOutCancelTask.java`, `CancelOrderReceiver.java`, `OmsOrderServiceImpl.java`)
     - `MALL_F5`: `CancelOrderSender.java` alters RabbitMQ `QUEUE_TTL_ORDER_CANCEL` publish logic (`MEDIUM` non-blocking advisory → `CancelOrderReceiver.java`)
     - `RVP_F6`: `SysOssConfigServiceImpl.java` alters `sys_oss_config` cache population (`MEDIUM` non-blocking advisory → `OssFactory.java`, `OssConfigChangeListener.java`)
   - **0 / 7 False Alarms on Real Benign Edits (`0.0%`)**:
     - Trailing inline comment on status write (`cancelOrder.setStatus(4); // closed`), own-line comment, blank line, read-only query comment, inline `// cotouch-ack: OrderTimeOutCancelTask, OmsOrderServiceImpl, CancelOrderReceiver` (`3` findings cleanly acknowledged), and real `RuoYi-Vue-Plus` log-only commits `91a71f5c` (`log.error` text edit) & `42b5dd19` (`} else { log.info(...); }`).

---

## 6. Architectural Comparison with `GitNexus 1.6.12` (Source-Verified Against Published Package)

Direct inspection of `gitnexus@1.6.12` (`package/dist/_shared/lbug/schema-constants.js`, `languages.js`, and `package.json`) confirms how the two tools differ and complement each other:

| Dimension | `GitNexus 1.6.12` | `cotouch 3.0.0` |
| --- | --- | --- |
| **License & Enterprise Use** | **`PolyForm-Noncommercial-1.0.0`** *(commercial / internal company repos require paid license)* | **`MIT`** *(100% free for commercial & internal company GitLab repos)* |
| **Install Footprint & Telemetry** | `230.6 MB` unpacked + `node-gyp` C++ compile (`@ladybugdb/core`, `tree-sitter@0.21.1`) + `@scarf/scarf` telemetry | **`0` required dependencies** *(pure Python 3.10+ stdlib + optional `cotouch[ast]`)* · **`0` telemetry** · `0.11s–0.63s` warm cache |
| **Separated Dual-Repo `DTO ↔ Vue` Field Contract** | ❌ Single-repo AST focus; no cross-repo `RespVO` field → `.vue` template break guard | ✅ **Zero-flag dual-repo pairing (`3,155` HTTP & `3,410` DTO edges on `ruoyi-vue-pro` + `yudao-ui-admin-vue3`), dual-repo `git diff`, `FRONTEND_DTO_FIELD_UNSYNCED` (`5/5` caught, `0/4` false alarms)** |
| **Language Breadth & Call Processes** | **18 languages** (Tree-sitter + Cobol), `Process` execution-flow clustering, `Route` & `Destination` nodes | Focused depth on **Java/Kotlin (Spring/MyBatis/JPA), Vue/React/TS, Python (FastAPI), Go** + upstream entrypoint tracing |
| **DB Tables, `.sql` DDL & MyBatis `.xml`** | ❌ **No `Table` node in `NODE_TABLES`**; `.sql` and `.xml` are absent from `SupportedLanguages` | ✅ **`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`**, `.sql` DDL replay, `.xml` SQL + MBG `<resultMap>` entity binding & bypass writer separation |
| **Cache, Store, Lock & RBAC Channels** | ❌ No Cache, Frontend Store, Distributed Lock, or Permission nodes in `NODE_TABLES` | ✅ **Redis/`@Cacheable`/TanStack `queryKey`/SWR, Pinia/Zustand/Composable ↔ Router Guard, Redisson/`@Lock4j`, `@PreAuthorize`/`@SaCheckPermission` ↔ `v-hasPermi`/`v-auth`** |
| **Post-Edit Git Diff Check** | `detect_changes`: maps `git diff` onto touched AST symbols & call-graph `Process` flows | `check-diff`: two-tier **`HIGH` deterministic contract errors** (`0/80` false blocks on real history) + **`MEDIUM` co-change reminders** (`cotouch-ack`) |


