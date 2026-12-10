# Public Multi-Stack Benchmark Suite (`Benchmark Schema v3`)

Every metric in this directory is generated on public open-source repositories in **100% Zero-Doc Mode** (`0` hand-written `docs/cotouch/*.md` files, `0` third-party Python dependencies for `cotouch`).

## Methodological & Anti-Overfitting Guarantees (`Schema v3`)

1. **Post-Freeze Multi-Stack Blind Holdouts**: Before touching any of the three `v2.8.0` blind holdout repositories—**[`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot)** (Java Spring + MyBatis-Plus + Vue 3 monorepo), **[`Netflix/dispatch`](https://github.com/Netflix/dispatch)** (Python FastAPI + SQLAlchemy + Pydantic), and **[`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin)** (pure Vue 3 + Vite + Vue Router + Pinia + TypeScript)—all `engine/cotouch/*.py` logic files were frozen (`SHA-256: abf936d84615bdd1cefb1552a88d5536d00756fe287ec5a111dbdde9e1baf02b`) and never edited afterward.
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
# Post-freeze v2.8 blind holdouts (Java+Vue3, Python FastAPI, Pure Vue3+Pinia)
python benchmarks/run_oss_benchmark.py --preset jeecg-boot       --with-codebase-memory --out benchmarks/results/jeecg-boot.json
python benchmarks/run_oss_benchmark.py --preset netflix-dispatch --with-codebase-memory --out benchmarks/results/netflix-dispatch.json
python benchmarks/run_oss_benchmark.py --preset vue-pure-admin   --with-codebase-memory --out benchmarks/results/vue-pure-admin.json

# Development & prior Java benchmarks
python benchmarks/run_oss_benchmark.py --preset mall             --with-codebase-memory --out benchmarks/results/mall.json
python benchmarks/run_oss_benchmark.py --preset ruoyi-vue-pro    --with-codebase-memory --out benchmarks/results/ruoyi-vue-pro.json
python benchmarks/run_oss_benchmark.py --preset ruoyi-vue-plus   --with-codebase-memory --out benchmarks/results/ruoyi-vue-plus.json
```

*(Omit `--with-codebase-memory` to run 100% offline with zero external binary download.)*

Committed raw JSON artifacts:
- [`results/jeecg-boot.json`](results/jeecg-boot.json) · [`results/netflix-dispatch.json`](results/netflix-dispatch.json) · [`results/vue-pure-admin.json`](results/vue-pure-admin.json)
- [`results/mall.json`](results/mall.json) · [`results/ruoyi-vue-pro.json`](results/ruoyi-vue-pro.json) · [`results/ruoyi-vue-plus.json`](results/ruoyi-vue-plus.json)

---

## 1. Repository & Extraction Overview Across 3 Ecosystems

| Repository (`Pinned Commit`) | Ecosystem & Split | Prod Files | Extracted Assets (`Endpoints / FE Routes / Virtual Stores / Tables / XMLs / Methods`) | Invisible Channels (`Event·MQ / Cache / Lock / Perm / Config`) | `cotouch` Cold → Warm Cache | `codebase-memory-mcp` Code→Table Edges |
| --- | --- | ---: | :---: | :---: | :---: | :---: |
| **[`jeecgboot/JeecgBoot`](https://github.com/jeecgboot/JeecgBoot)** (`909c80430912`) | Java + Vue 3 Monorepo · **v2.8 Blind Holdout** | 1,838 | `932 / 178 / 22 (11 Pinia + 11 Composable) / 174 / 74 / 7,705` | `52 / 22 / 0 / 277 / 6` | `27.73 s` → **`0.19 s`** | **0** |
| **[`Netflix/dispatch`](https://github.com/Netflix/dispatch)** (`dd2837e82a0b`) | Python FastAPI + SQLAlchemy · **v2.8 Blind Holdout** | 1,214 | `290 / 83 / 0 / 8 / 0 / 2,590` | `29 / 6 / 0 / 0 / 4` | `5.26 s` → **`0.12 s`** | **0** |
| **[`pure-admin/vue-pure-admin`](https://github.com/pure-admin/vue-pure-admin)** (`02d4399d7c0f`) | Pure Vue 3 + Pinia + TS · **v2.8 Blind Holdout** | 462 | `0 / 121 / 7 (6 Pinia + 1 Composable) / 0 / 0 / 618` | `10 / 0 / 0 / 3 / 0` | `2.73 s` → **`0.13 s`** | **0** |
| **[`macrozheng/mall`](https://github.com/macrozheng/mall)** (`dcaa93b31503`) | Java Spring + MyBatis XML · Dev Benchmark | 625 | `246 / 0 / 0 / 76 / 104 / 3,945` | `1 / 4 / 0 / 0 / 8` | `2.64 s` → **`0.13 s`** | **0** |
| **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro)** (`8a508568ae57`) | Java Spring + MyBatis-Plus · Dev Benchmark | 7,331 | `3,619 / 0 / 0 / 443 / 29 / 25,756` | `25 / 26 / 4 / 1,481 / 3` | `28.23 s` → **`0.43 s`** | **0** |
| **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus)** (`835246ebeb7b`) | Java + `BaseMapperPlus<T,V>` · Dev Benchmark | 731 | `292 / 0 / 0 / 82 / 32 / 3,090` | `12 / 21 / 0 / 140 / 0` | `2.76 s` → **`0.15 s`** | **0** |

---

## 2. Symmetric `Recall@k` Across All 6 Repositories (`ordered[:k]` Hard Cap on Every Method)

### A. Pure Static Comparison (`0` Git Commit History Used)

| Repository | `cbm` Native `trace_path` (`R@10 / R@38`) | `cbm` Exported Graph + AA (`R@10 / R@38 / R@71`) | `untyped_import` + AA (`R@10 / R@38 / R@71`) | **`cotouch` Static (`RRF(PPR, BFS)`)** (`R@10 / R@38 / R@71`) |
| --- | :---: | :---: | :---: | :---: |
| **`JeecgBoot`** *(Java+Vue3 Blind)* | 16.53% / 28.93% | 29.82% / **47.94%** / **56.60%** | 29.20% / 39.60% / 42.27% | **30.17%** / 44.84% / 54.19% |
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
| **`JeecgBoot`** *(Java+Vue3 Blind)* | 32.30% / 42.00% | **32.92%** | **32.42%** / **43.52%** | **47.21% / 56.11%** | — |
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
