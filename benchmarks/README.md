# Public Reproducible Benchmark: `YunaiV/ruoyi-vue-pro`

Every number in this benchmark is generated on a public, MIT-licensed open-source enterprise repository in **100% Zero-Doc Mode** (`0` hand-written `docs/deep-graph/*.md` files, `0` third-party Python packages, `0` historical commit data fed into the scanner).

> **Anti-Overfitting Guarantee**: `tests/test_engine.py` (`test_profile_required_and_no_project_hardcoding`) mechanically asserts in CI that the `deep-graph` engine, presets, schemas, CLI, gates, and skills contain **zero occurrences** of `ruoyi-vue-pro`'s package or module identifiers (`yudao`, `iocoder`).

---

## Reproduce in One Command (~15–30 Seconds)

```bash
python benchmarks/run_oss_benchmark.py \
  --clone-url https://github.com/YunaiV/ruoyi-vue-pro.git \
  --commit 8a508568ae57887b5cd45ccc9485561343200459 \
  --max-commits 300 \
  --out benchmarks/results/ruoyi-vue-pro.json
```

If you already have a local checkout of `ruoyi-vue-pro`:

```bash
python benchmarks/run_oss_benchmark.py \
  --repo-dir /path/to/ruoyi-vue-pro \
  --commit 8a508568ae57887b5cd45ccc9485561343200459
```

Full machine-readable output is committed at [`benchmarks/results/ruoyi-vue-pro.json`](results/ruoyi-vue-pro.json).

---

## Target Repository Snapshot

- **Repository**: [`YunaiV/ruoyi-vue-pro`](https://github.com/YunaiV/ruoyi-vue-pro) (Spring Boot + MyBatis-Plus + MyBatis XML + Multi-Module Maven)
- **Pinned Commit**: `8a508568ae57887b5cd45ccc9485561343200459` (`2026-12-08T23:10:10+08:00`)
- **Monitored Production Files**: `7,331` (~679k LOC across 40+ nested Maven modules)
- **Extracted Assets**: `3,619` HTTP endpoints, `443` DB tables, `29` Mapper XMLs, `7,330` typed code/contract nodes, `39,743` typed edges, `165` implicit state-machine hotspots
- **Scan Latency**: `12.44 s` cold full scan · **`0.92 s` warm incremental cache hit**

---

## 1. Historical Co-Change Replay (`300` Commits · `2,100` Seed Instances)

**Protocol**: Replay the most recent `300` non-merge Git commits touching `2..25` production source files (`2,100` leave-one-out seed instances). Given **1 seed file** `s` from a commit, each predictor outputs a candidate set of coupled files `P(s)` without seeing any commit history. We measure how well `P(s)` recovers the remaining co-changed files in that commit.

| Predictor | Mean Recall | Median Recall | Mean Precision | F1 | `>=1` Hit Rate | Empty Rate | Median Predicted Files (p90) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`same_dir`** *(same folder siblings)* | 9.67% | 0.00% | 28.12% | 0.1439 | 45.67% | 14.86% | 2.0 (8.0) |
| **`domain_stem_fd`** *(`fd <CoreDomain>*`)* | 11.85% | 0.00% | 16.28% | 0.1371 | 36.05% | 36.48% | 5.0 (9.0) |
| **`exact_grep_rg`** *(`rg \b<SeedClass>\b`)* | 13.19% | 4.55% | **28.80%** | 0.1809 | 50.29% | 27.05% | 2.0 (14.0) |
| **`untyped_import_2hop_uncapped`** *(all Java imports, no hub damping)* | **67.39%** | **71.43%** | 5.19% | 0.0964 | **94.71%** | 2.29% | **699.0 (2,291.0)** ⚠️ |
| **`untyped_import_2hop_budget38`** *(all Java imports, capped at 38 files)* | 35.94% | 30.00% | 10.43% | 0.1617 | 83.62% | 2.29% | 38.0 (38.0) |
| **`deep-graph` (Zero-Doc 2-hop Contract + Table Graph)** | **49.08%** | **47.06%** | 14.05% | **0.2185** | **90.38%** | **0.33%** | **38.0 (71.0)** |

### Key Takeaways from the Numbers

1. **Why `rg` / `fd` miss cross-layer bugs**: `exact_grep_rg` achieves only **13.19% mean recall** (and returns **0 relevant files nearly half the time**), because `Controller`, `ReqVO`, `RespVO`, `DO`, `Mapper`, `Mapper.xml`, and `ErrorCodeConstants` rarely reference each other directly in 1 hop.
2. **Why naive 2-hop AST/import graphs blow up LLM context**: An uncapped 2-hop import traversal reaches `67.39%` recall only by dumping a **median of 699 files (`p90 = 2,291` files—31% of the repository!)** per seed through shared framework/enum/constant hubs, collapsing precision to `5.19%` (`F1 = 0.0964`).
3. **At the exact same 38-file agent context budget**, `deep-graph`'s role-typed contract edges (`USES_CONTRACT`, `USES_ENTITY`, `MANAGES_ENTITY`, `BINDS_XML`, `READS/WRITES_TABLE`, `USES_CONSTANTS`), `1:1` Service/Impl & Mapper/XML zero-hop pairing, and hub damping lift mean recall from **`35.94%` → `49.08%`** (`+36.6%` relative lift; median recall `30.00%` → `47.06%`) and achieve the **highest F1 (`0.2185`)** across all predictors.

---

## 2. Recall Breakdown by Target Architectural Role (Same 38-File Budget)

| Co-Changed File Role | Instances | `exact_grep_rg` | `untyped_import_2hop_budget38` | **`deep-graph` (Zero-Doc)** |
| --- | :---: | :---: | :---: | :---: |
| **`Service`** | 5,612 | 16.96% | 33.16% | **56.77%** |
| **`Controller`** | 1,963 | 15.33% | 23.18% | **42.79%** |
| **`ReqVO`** | 1,695 | 1.71% | 35.34% | **42.54%** |
| **`Mapper`** | 1,459 | 6.85% | 23.37% | **39.68%** |
| **`DO / Entity`** | 1,156 | 3.55% | 37.20% | **42.39%** |
| **`Enum`** | 1,123 | 0.98% | 30.45% | **32.68%** |
| **`RespVO`** | 1,040 | 1.63% | 22.31% | **30.58%** |
| **`MapperXML` (`.xml`)** | 315 | 7.62% | **0.00%** *(0.00% even uncapped!)* | **42.22%** |
| **`VO / DTO`** | 205 | 6.83% | 47.80% | **60.00%** |
| **`Convert` (MapStruct)** | 94 | 25.53% | 47.87% | **53.19%** |

Notice **`MapperXML`**: pure Java import graphs achieve **0.00% recall** (even uncapped at 2,291 files) because `.java` files never `import` `.xml` files, whereas `deep-graph` binds `<mapper namespace>` and SQL table `READS/WRITES/LOCKS` automatically (**42.22% recall** in Zero-Doc mode).

---

## 3. Automated Table Write-Channel & Scheduled-Job Bypass Audit

Generic call/import graphs and `grep` cannot answer *"Who mutates this database table, and which paths are background/scheduled bypasses?"* Running `deep-graph query --writers <table>` on `ruoyi-vue-pro` in Zero-Doc Mode extracts:

| Target Table | Normal Business Writers | Scheduled / Async Bypass Writers Discovered Automatically | Entry Controllers |
| --- | --- | --- | :---: |
| **`pay_order`** | `PayOrderServiceImpl`, `PayNotifyServiceImpl`, `PayRefundServiceImpl`, `PayAppServiceImpl`, `PayOrderApiImpl`, `PayWalletRechargeServiceImpl`, `PayWalletServiceImpl`, `WalletPayClient` *(8)* | **`PayOrderExpireJob`**, **`PayOrderSyncJob`** *(2 `@Scheduled` jobs)* | 10 |
| **`trade_order`** | `TradeOrderUpdateServiceImpl`, `AfterSaleServiceImpl` *(cross-subdomain refund)*, `TradeCombinationOrderHandler`, `TradeCouponOrderHandler`, `TradeOrderApiImpl` *(5)* | **`TradeOrderAutoCancelJob`**, **`TradeOrderAutoCommentJob`**, **`TradeOrderAutoReceiveJob`** *(3 `@Scheduled` jobs)* | 6 |
| **`pay_refund`** | `PayRefundServiceImpl`, `PayNotifyServiceImpl`, `PayAppServiceImpl`, `PayRefundApiImpl`, `PayWalletServiceImpl`, `WalletPayClient` *(6)* | **`PayRefundSyncJob`** *(1 `@Scheduled` job)* | 8 |
