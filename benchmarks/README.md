# Public Multi-Repository Benchmark (`Benchmark Schema v2`)

Every metric in this directory is generated on public open-source enterprise repositories in **100% Zero-Doc Mode** (`0` hand-written `docs/deep-graph/*.md` files, `0` third-party Python dependencies for `deep-graph`, `0` commit history fed into `scan()`).

## Methodological Guarantees (`Schema v2`)

1. **Symmetric Top-`k` Truncation (`k = 10, 20, 38, 71`)**: Every graph predictor first produces a deterministic ranked list `ordered` and is **strictly truncated to `ordered[:k]`** (`maxPredictedFiles <= k` on every method — zero asymmetric caps).
2. **Steelmanned Connectivity Ranking (No Alphabetical Truncation)**: Generic import graphs and `codebase-memory-mcp` rank Hop-1 before Hop-2 using **Adamic-Adar hub-penalized multi-path connectivity** (`sum((1 + 0.5*ln(1 + edge_weight)) / ln(2 + deg(u)))`), down-weighting global utility wrappers (`CommonResult`, `R`, `PageParam`) instead of cutting alphabetically.
3. **Zero-Touch Blind Holdout Repositories**: `macrozheng/mall` and `dromara/RuoYi-Vue-Plus` were evaluated with **zero lines of `engine/` logic modified** (`git diff 3039aea v2.7.0 -- engine/` contains only the 1-line `__version__ = "2.7.0"` string bump).
4. **Head-to-Head vs Real External Competitor (`codebase-memory-mcp 0.12.1`)**: Passing `--with-codebase-memory` runs the official [`DeusData/codebase-memory-mcp`](https://github.com/DeusData/codebase-memory-mcp) (`v0.12.1` Tree-sitter + SQLite graph engine) over MCP stdio on the exact same repositories, commits, and seed files.
5. **Verified Cold vs Warm Incremental Cache Timing**: `run_oss_benchmark.py` deletes any pre-existing scan cache first, times a full cache-populating cold scan (`use_cache=True`, `cacheHit == False`), and then times the warm incremental scan (`use_cache=True`, mechanically asserting `warmCacheHitVerified == true`).

---

## Reproduce in One Command

```bash
# 1. Primary large-scale multi-module benchmark (YunaiV/ruoyi-vue-pro, 7,331 prod files)
python benchmarks/run_oss_benchmark.py --preset ruoyi-vue-pro --with-codebase-memory --out benchmarks/results/ruoyi-vue-pro.json

# 2. Untouched blind holdout #1: classic Spring + MyBatis XML e-commerce (macrozheng/mall, 625 prod files, 104 XMLs)
python benchmarks/run_oss_benchmark.py --preset mall --with-codebase-memory --out benchmarks/results/mall.json

# 3. Untouched blind holdout #2: Sa-Token + MyBatis-Plus Bo/Vo architecture (dromara/RuoYi-Vue-Plus, 731 prod files)
python benchmarks/run_oss_benchmark.py --preset ruoyi-vue-plus --with-codebase-memory --out benchmarks/results/ruoyi-vue-plus.json
```

*(Omit `--with-codebase-memory` to run offline with zero external binary download.)*

Committed raw JSON artifacts:
- [`benchmarks/results/ruoyi-vue-pro.json`](results/ruoyi-vue-pro.json)
- [`benchmarks/results/mall.json`](results/mall.json)
- [`benchmarks/results/ruoyi-vue-plus.json`](results/ruoyi-vue-plus.json)

---

## 1. Overview Across All 3 Public Repositories

| Repository (`Pinned Commit`) | Split | Prod Files | Endpoints / Tables / XMLs | `deep-graph` Cold → Warm Cache | `codebase-memory-mcp 0.12.1` Index | `codebase-memory-mcp` Code→Table Edges |
| --- | :---: | ---: | :---: | :---: | :---: | :---: |
| **[`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro)** (`8a508568ae57`) | Primary | 7,331 | 3,619 / 443 / 29 | `13.60 s` → **`1.31 s`** (`hit=true`) | `25.43 s` *(`fast`; `full` >135s)* | **0** |
| **[`macrozheng/mall`](https://github.com/macrozheng/mall)** (`dcaa93b31503`) | **Blind Holdout** | 625 | 246 / 76 / 104 | `1.36 s` → **`0.04 s`** (`hit=true`) | `3.78 s` *(`full`)* | **0** |
| **[`dromara/RuoYi-Vue-Plus`](https://github.com/dromara/RuoYi-Vue-Plus)** (`835246ebeb7b`) | **Blind Holdout** | 731 | 292 / 82 / 32 | `1.17 s` → **`0.11 s`** (`hit=true`) | `7.75 s` *(`full`)* | **0** |

---

## 2. Symmetric `Recall@k` & `F1@k` Curves (`k = 10, 20, 38, 71`)

Every predictor below is hard-capped at `<= k` files per seed (`ordered[:k]`). Format in cells: **`Mean Recall` / `F1`**.

### A. Untouched Blind Holdout #1: `macrozheng/mall` (`138` Commits · `886` Seeds · `104` MyBatis XMLs)

*(Non-RuoYi naming convention: `Param` / `Dto` / `Dao` + heavy MyBatis XML; `0` lines of `engine/` tuned for this repo.)*

| Ranked Predictor *(hard cap `<= k` on every seed)* | `k = 10` (Recall / F1) | `k = 20` (Recall / F1) | `k = 38` (Recall / F1) | `k = 71` (Recall / F1) | `MapperXML` Recall (`@38`) |
| --- | :---: | :---: | :---: | :---: | :---: |
| `untyped_import_2hop_alpha` *(alphabetical — reference only)* | 28.95% / 0.2466 | 36.34% / 0.2448 | 42.81% / 0.2430 | 49.36% / 0.2478 | 0.00% |
| `untyped_import_2hop_connectivity` *(Adamic-Adar)* | 34.56% / 0.2865 | 41.18% / 0.2686 | 46.58% / 0.2543 | 49.69% / 0.2487 | 0.00% |
| **`codebase-memory-mcp 0.12.1`** *(Tree-sitter + connectivity)* | 30.75% / 0.2374 | 40.90% / 0.2057 | 49.62% / 0.1628 | **58.34%** / 0.1241 *(med 71f)* | 0.29% |
| **`deep-graph` (Zero-Doc 2-hop)** | **41.52% / 0.3513** | **48.72% / 0.3205** | **55.53% / 0.3080** | 57.44% / **0.3041** *(med 28f)* | **55.71%** |

- Uncapped 2-hop reference on `mall` (`625` files): `exact_grep_rg` gets `16.83%` recall (`F1 = 0.2283`); `codebase-memory-mcp` uncapped 2-hop dumps a **median of `344.0` files (55% of the entire repository!)**, collapsing precision to `3.52%` (`F1 = 0.0671`).
- At `k = 10, 20, 38`, `deep-graph` wins **both Recall and F1** over every baseline; at `k = 71`, `deep-graph`'s precision damper stops at median `28` files (vs `71` for `codebase-memory-mcp`) and delivers **2.45× higher F1 (`0.3041` vs `0.1241`)**.

### B. Primary Large-Scale Multi-Module Repo: `YunaiV/ruoyi-vue-pro` (`300` Commits · `2,100` Seeds · `7,331` Files)

| Ranked Predictor *(hard cap `<= k` on every seed)* | `k = 10` (Recall / F1) | `k = 20` (Recall / F1) | `k = 38` (Recall / F1) | `k = 71` (Recall / F1) | `MapperXML` Recall (`@38`) |
| --- | :---: | :---: | :---: | :---: | :---: |
| `untyped_import_2hop_alpha` *(alphabetical — reference only)* | 19.55% / 0.1829 | 28.03% / 0.1786 | 35.94% / 0.1617 | 41.27% / 0.1369 | 0.00% |
| `untyped_import_2hop_connectivity` *(Adamic-Adar)* | 24.90% / 0.2295 | 35.33% / 0.2248 | **45.44%** / 0.1990 | **52.37%** / 0.1620 *(med 71f)* | 0.00% |
| **`codebase-memory-mcp 0.12.1`** *(Tree-sitter + connectivity)* | 21.10% / 0.1910 | 29.58% / 0.1805 | 37.93% / 0.1487 | 48.36% / 0.1154 *(med 71f)* | 0.00% |
| **`deep-graph` (Zero-Doc 2-hop)** | **26.69% / 0.2468** | **36.18% / 0.2393** | 44.29% / **0.2217** | 48.43% / **0.2183** *(med 38f)* | **40.32%** *(42.22% full)* |

- Uncapped reference on `ruoyi-vue-pro` (`7,331` files): `exact_grep_rg` gets `13.19%` recall (`F1 = 0.1809`); `untyped_import_2hop_uncapped` dumps median **`699.0` files (`F1 = 0.0964`)**; `codebase-memory-mcp` uncapped 2-hop dumps median **`3,500.0` files (`F1 = 0.0138`)**.
- **`deep-graph` wins F1 at every `k ∈ {10, 20, 38, 71}`** and beats `codebase-memory-mcp 0.12.1` on **both Recall and F1 at every `k ∈ {10, 20, 38, 71}`**, because generic AST `CALLS` + `USAGE` (`209,118` cross-file edges) floods top-`k` slots with framework/DTO getter/helper edges while missing `.xml` SQL mappers.

### C. Untouched Blind Holdout #2: `dromara/RuoYi-Vue-Plus` (`300` Commits · `1,631` Seeds · `731` Files)

| Ranked Predictor *(hard cap `<= k` on every seed)* | `k = 10` (Recall / F1) | `k = 20` (Recall / F1) | `k = 38` (Recall / F1) | `k = 71` (Recall / F1) |
| --- | :---: | :---: | :---: | :---: |
| `untyped_import_2hop_connectivity` *(Adamic-Adar)* | **31.59%** / 0.2380 | **43.55%** / 0.2362 | **54.74%** / 0.2216 | **63.61%** / 0.1987 *(med 71f)* |
| **`codebase-memory-mcp 0.12.1`** *(Tree-sitter + connectivity)* | 30.54% / 0.2155 | 40.68% / 0.1901 | 53.39% / 0.1645 | 62.66% / 0.1455 *(med 71f)* |
| **`deep-graph` (Zero-Doc 2-hop)** | 30.91% / **0.2521** | 39.27% / **0.2431** | 45.88% / **0.2357** *(med 34f)* | 49.73% / **0.2355** *(med 34f)* |

- **Honest Holdout Observation**: On this smaller `731`-file repository, `deep-graph` still achieves the **highest F1 at every `k ∈ {10, 20, 38, 71}`**, while baselines achieve higher raw Recall@38/71 by returning `38..71` files (`5.2%..9.7%` of the entire repo), whereas `deep-graph`'s hub damper stops at median `34` files. We also observed that `RuoYi-Vue-Plus` wraps MyBatis-Plus in a custom 2-parameter `BaseMapperPlus<Entity, Vo>` base interface; we intentionally left `engine/` untouched rather than fitting to the holdout repo.

---

## 3. Automated Table Write-Channel & Bypass-Writer Audits (`deep-graph` vs `codebase-memory-mcp`)

Across all three repositories, `codebase-memory-mcp 0.12.1` extracts **`0` edges between application code and database `Table` nodes** (its `WRITES` edges track in-memory Java class `Field` assignments only). In Zero-Doc Mode, `deep-graph query --writers <table>` automatically separates normal business writers from scheduled/admin/cross-domain bypass channels:

| Repository | Target Table | Normal Business Writers | Scheduled / Admin / Cross-Domain Bypass Writers Discovered Automatically |
| --- | --- | --- | --- |
| **`macrozheng/mall`** *(Blind Holdout)* | **`oms_order`** | `OmsPortalOrderServiceImpl`, `AlipayServiceImpl`, `CancelOrderReceiver` *(RabbitMQ)* | **`OrderTimeOutCancelTask`** *(`@Scheduled` cron job)*, **`OmsOrderServiceImpl`** *(`mall-admin` back-office mutation)* |
| **`macrozheng/mall`** *(Blind Holdout)* | **`pms_sku_stock`** | `OmsPortalOrderServiceImpl`, `AlipayServiceImpl`, `PmsPortalProductServiceImpl`, `CancelOrderReceiver` | **`OrderTimeOutCancelTask`** *(`@Scheduled`)*, **`PmsProductServiceImpl`**, **`PmsSkuStockServiceImpl`** *(`mall-admin`)* |
| **`YunaiV/ruoyi-vue-pro`** | **`pay_order`** | `PayOrderServiceImpl`, `PayNotifyServiceImpl`, `PayRefundServiceImpl`, `PayAppServiceImpl`, +4 services | **`PayOrderExpireJob`**, **`PayOrderSyncJob`** *(2 `@Scheduled` jobs)* |
| **`YunaiV/ruoyi-vue-pro`** | **`trade_order`** | `TradeOrderUpdateServiceImpl`, `AfterSaleServiceImpl` *(cross-subdomain)*, +3 handlers | **`TradeOrderAutoCancelJob`**, **`TradeOrderAutoCommentJob`**, **`TradeOrderAutoReceiveJob`** *(3 `@Scheduled` jobs)* |
