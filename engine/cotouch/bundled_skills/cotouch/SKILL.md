---
name: cotouch
description: >-
  Automatic zero-LLM-token cross-layer blast radius and omission guardrail for
  backend/frontend/multi-repo projects (Spring/MyBatis/JPA, Python/FastAPI, Go,
  Vue/React/uni-app/Pinia/Zustand). Trigger automatically — even if the user never
  mentions `cotouch` — whenever asked to modify, rename, or delete a service,
  controller, HTTP API route, DTO/VO, MyBatis XML, DB table, SQL migration, `.proto`,
  or frontend store/page; when locating unfamiliar business logic or error codes
  ("哪里在改这张表", "改这个字段会影响哪", "帮我找下订单取消代码在哪", "检查有没有漏改");
  or right before finishing code edits (`check-diff`). Also invoke directly via
  `/cotouch` to cold-start a repo, verify activation, or auto-route.
---

# cotouch

Zero-dependency local impact & cross-layer omission guardrail (0 LLM tokens, pure Python 3.10+ stdlib, single-file `.git/cotouch.sqlite`).

## 0. Engine Resolution & 10-Second Cold Start (Works with `uv`, `pip`, `npx skills add`, or Plugin)

Resolve the CLI automatically in priority order (never fail if installed via `npx skills add` without a local repo checkout):
```bash
# Pick the first available launcher as <cotouch>:
# 1. cotouch                                       (fastest — PyPI `uv tool install cotouch` / `pip install cotouch`)
# 2. python <plugin-root>/scripts/cotouch_cli.py   (full plugin / git clone)
# 3. uvx cotouch                                   (zero-install fallback for `npx skills add Malommmm/cotouch` users)
```

- **Cold-start / First run in a repo** (when `.git/cotouch.sqlite` does not exist yet, or when the user types `/cotouch` to verify installation):
  ```bash
  <cotouch> setup --root <repo>
  ```
  Runs a one-time ~1–5s silent scan into `.git/cotouch.sqlite` (0 tracked docs written), auto-pairs sibling frontend/backend repos in the same parent directory, wires IDE hooks / 5-line `always_on` rules + Git hooks, and prints a 4-line activation receipt confirming everything is live.
- **Zero-memorization shortcut (`/cotouch [anything]`)**:
  ```bash
  <cotouch> auto --root <repo> [file | Class#method | "POST /api/..." | table | "natural-language query"]
  ```
  No arguments + uncommitted edits → `check-diff`; no arguments + clean tree → `shape-check`; concrete file/symbol/route/table → `brief`; natural-language / Chinese / error code → `locate`.

## 1. Daily Core 3 (Zero-Setup Default — No `docs/cotouch/` Needed)

Whenever about to explore, modify, or wrap up changes to a service, mapper, DB table, SQL migration, DTO/VO, HTTP route, `.proto`, or frontend store/view — **silently follow this 3-step loop without waiting for the user to ask**:

1. **`locate` — Cold-start discovery (when exact filenames are unknown)**:
   ```bash
   <cotouch> locate --root <repo> "<natural-language task / Chinese or English concept / error code>"
   ```
   Local stdlib SQLite FTS5 BM25 + deterministic graph impact around top seeds (unlocks `--strict` `pre-search`).
2. **`brief` — Pre-edit blast radius (files, `Class#method`, `file:line`, `POST /api/...`, tables, or stores)**:
   ```bash
   <cotouch> brief --root <repo> "<Class#method | path/to/file:line | POST /api/path | TableOrStore>"
   ```
   Check the **Decision Gate** (`ALLOW`/`WARN`/`HOLD`), `Must-Check Coupled Files` (`[EXACT]`/`[INFERRED]`/`[HEURISTIC]`: MyBatis `.xml`, DTOs, **Spring AOP**, pinned `@Scheduled`/`@Async`/`afterCommit`/MQ/route-guard bypass writers, rare `unmodeledBridgeTerms`), **`Affected Tests`**, **`WHY Context`**, and **`blindSpots`**.
3. **`check-diff` — Post-edit omission check (run right before declaring done)**:
   ```bash
   <cotouch> check-diff --root <repo>
   ```
   Fix all deterministic **`HIGH`** breaks (`BREAKING_API_ROUTE_CHANGE`, `AOP_ANNOTATION_REMOVED`, `UNBOUND_MAPPER_XML_METHOD`, `DDL_COLUMN_UNSYNCED`, `ENTITY_FIELD_UNSYNCED`, `FRONTEND_API_CONTRACT_UNSYNCED`, `FRONTEND_DTO_FIELD_UNSYNCED` incl. Lombok fields, `MAPSTRUCT_MAPPING_BROKEN`, `STORE_MEMBER_REMOVED`, `PROTO_CONTRACT_BREAKING_CHANGE`, `PERMISSION_CODE_UNSYNCED`); review non-blocking **`MEDIUM`** reminders (`// cotouch-ack: <Target>` if intentional).

### Specialist Commands (When Specifically Needed)

```bash
<cotouch> query       --root <repo> --writers <table | store | cache | event | lock | perm>
<cotouch> query       --root <repo> --field <[TableOrClass.]field_name>
<cotouch> search      --root <repo> --terms <rare_code_or_key> [--exclude <seen_file>] [--kind code,doc,commit] [--expand-bridges]
<cotouch> route-map   --root <repo> [--only-repo <alias>] [--exclude <prefix>] [--format json --limit 0]
<cotouch> shape-check --root <repo> [--only-repo <alias>] [--exclude <prefix>] [--include-ui-heuristics] [--strict]
<cotouch> api-impact  --root <repo> "<POST /path | Controller>"
<cotouch> trace       --root <repo> <source> <target>
<cotouch> mesh sync   --repos gw=../gateway,svc=../order-svc,web=../admin-web
<cotouch> export      --root <repo> --focus <Class#method|file> --out <scratch>/graph.html
```

- **Honest Static Boundaries (`blindSpots` Handoff)**: Whenever output includes `blindSpots` or `coverage.warnings` (`RAW_RESPONSE_WRAPPER`, `LOW_FE_EXTRACTION`, `AMBIGUOUS_MULTI_BACKEND_ROUTE`, `UNMODELED_BRIDGE_TERMS`, or `NO_STATIC_GRAPH_EDGES`), **never treat 0 static findings as clean** — inspect the 1–2 named files or `heuristicFrontendCandidates` directly.

References: [profile-reference.md](https://github.com/Malommmm/cotouch/blob/main/references/profile-reference.md) ·
[node-templates-and-anchors.md](https://github.com/Malommmm/cotouch/blob/main/references/node-templates-and-anchors.md) ·
[error-codes.md](https://github.com/Malommmm/cotouch/blob/main/references/error-codes.md) ·
[delegation-protocol.md](https://github.com/Malommmm/cotouch/blob/main/references/delegation-protocol.md) · [CHANGELOG.md](https://github.com/Malommmm/cotouch/blob/main/CHANGELOG.md)

---

## 2. Mode Routing (Only When `docs/cotouch/` Exists or User Asks for Persistent Governance)

| Condition | Action |
| --- | --- |
| Normal coding, bug fixing, refactoring, or repo has **no** `docs/cotouch/` | Stay in **Section 1 (Zero-Setup `locate` / `brief` / `check-diff`)** — do NOT scaffold `docs/cotouch/` unless asked |
| Repo has no `docs/cotouch/` and user explicitly asks to build a domain graph / CI gate | Run `doctor` first (`LEVEL_0_ZERO_DOC` / `LITE` / `FULL`), confirm with user, then **Mode A** |
| Repo has `docs/cotouch/` AND a project-specific skill under `.agents/skills/` | Follow the project-specific skill; use this skill only for `vendor` upgrades |
| Repo has `docs/cotouch/` with version mismatch or missing `project-profile.json` | **Mode C** (migration / repair) |
| Repo has active `docs/cotouch/` and no project-specific skill | **Mode B** (living contract & watermark maintenance) |

When a repo vendors the engine (`python scripts/docs/sync_cotouch.py ...`), **never edit the vendored engine by hand**; upgrade only via `vendor --dest <engineDir>` + `sync --advance-watermark --repin-gate "<approver + reason>"`.

## 3. Mode A：新建

1. `doctor` → `init [--preset auto|spring-mybatis-vue|spring-mybatis|fastapi|nestjs|nextjs|vue|react|go] [--dry-run]`：生成目录、技术栈预设 profile（纯前端自动装配 8 项 `FRONTEND_RADAR` 与 `feRoutes`/`feStores` 分母）、账本、`.gitignore`。多人并行提 PR 的团队可在 profile 中设置 `"watermarkMode": "structural"`（仅锁定路由/表/DTO/Store/TLA+ 契约表面，避免普通内部逻辑改动冲突 `graph-state.json`）。
2. `scan --out <scratch>/seed.json --write-code-graph` + `draft --out-dir <scratch>/drafts`：自动按代码图聚类起草能力域与跨模块共享表血缘骨架（预填真实端点、前端页面路由、Store、服务、表、XML 与前端调用），大幅减少手敲锚点开销。
   扫描说明要如实：Spring 路由、Python AST、Next.js/Vue/React 路由与 Drizzle/DDL/XML 为结构化解析（`EXTRACTED`）；动态 URL 形状与正则路由为启发式（`INFERRED`）。
3. 编辑 profile：`monitoredDirs`、`siblingRepos`（只读/可选/`monitoredPrefixes`）、`coverage` 规则、`radar`（6–10 项，**写项目真实漏改陷阱**）、
   `tla.dirs`、`triage`。项目事实只能写在 profile，不得改引擎。
4. **停下来请用户确认**：读写边界、节点粒度（20–60 个高内聚节点，用骨架+差异表，不做 M×N 文件）、`[AMBIGUOUS:AMB-xxx]` 清单、雷达条目。
5. 按 [delegation-protocol.md](https://github.com/Malommmm/cotouch/blob/main/references/delegation-protocol.md) 分批写节点；每批 `verify --stage authoring`，全部完成后 `verify --strict-100`。
6. 首次 `sync --advance-watermark --repin-gate "<用户批准>"`，再接入原生门禁（Java/Pytest/Vitest，按 profile 复算三指纹，并跑 `fingerprint_vectors.json`），
   在 `AGENTS.md` 写 5 行路由规则。大型遗留项目达不到 100% 时，用带 `owner/expires/reason` 的 `suppressions` 建基线，逐步清零，**不许放宽引擎**。

## 4. Mode B：日常守护

1. **编码前**：`triage`（默认取水位以来的改动，或 `--files`）。
   - **T0**（测试/文档/样式、或不在监控树）：不走雷达。
   - **T1**：读受影响节点，只核对这些节点列出的雷达行。
   - **T2**（命中 `t2Globs`、TLA 锚点节点、状态机热点、兄弟仓契约）：全量雷达清单 + TLA+ 状态机形式化校验（把全部写入通道/旁路送进 `.tla` 的 `Next` 并跑通 `tlc2.TLC` 0 违例；如已安装 `tla-state-audit` 技能则自动加载）+ 前端回执。
2. **查爆炸半径、写入通道、字段血缘与一键交底单**：
   - `brief [<类|文件|表|Store> | --diff]`：一条命令合并 `triage` + 耦合触点 + 表/Store 正常与旁路写入方 + 命中 `RULE-*` + 雷达清单，直接输出高信噪比 Markdown 防漏改交底单（有无 `docs/cotouch/` 均可运行）。
   - `query --impact <类|VO|DO|表|Store|端点|路由|文件>`：同时看 `docNodes` 与 `codeGraph`。
   - `query --writers <表|实体|前端Store>`：机械导出改写目标数据库表（XML/ORM/定时任务）或前端全局 Store（Pinia/Zustand/Redux 常规组件 vs 路由守卫/拦截器异步写点）的全部写入通道。
   - `query --field <[表或类.]字段名>`：跨数据库列、`DO/Entity`、`ReqVO/RespVO/DTO`、`Convert`、Mapper XML 与文档节点追踪字段血缘。
   - `query --rule <RULE-ID|关键词>`：检索结构化业务规则行（`RULE-* | 规则 | 应然来源 | 实然锚点 | 状态`）。
3. **编码后**：如有类/文件/列重命名，先跑 `fix-anchors [--apply]` 自动修复重构断链 → 更新受影响节点 → `verify --strict-100` → `sync --advance-watermark`。
   受影响但确实不需要改的节点，必须逐个 `--ack <节点>=<理由>`（写入 `graph-state.json.lastAdvance`）；禁止批量盖章。
4. **门禁/引擎变更**：`advance` 会报 `GATE_CHANGED_REQUIRES_REPIN`。只有在用户明确批准后才能 `--repin-gate`，理由写清谁批准、为什么。
   **永远不要为了让门禁通过而修改引擎、profile 规则或加 suppression**——先报告用户。

## 5. Mode C：迁移 / 修复

1. 备份旧引擎脚本；写 `project-profile.json`，把旧脚本里的所有硬编码（必需类、门禁测试、分母目录、slug、豁免）逐项搬进 profile。
2. `vendor --dest <engineDir>`；旧脚本改成薄封装（保留历史命令行）；原生门禁改成读 profile 复算三指纹 + 跑共享测试向量。
3. **对账**：新旧引擎在同一仓库的分母数量逐项相等（端点、表、XML、模板、TLA 不变量、前端文件）后，才允许
   `sync --advance-watermark --repin-gate "<迁移批准>"`。

## 6. 真相层级（两条轴，分开记）

- **应然**（业务应该怎样）：用户确认（必须落盘到需求修订/决策记录并带编号）> 现行契约 > 派生文档。
- **实然**（系统现在怎样）：只有代码与库结构。
- 两轴不一致 = `CONTRACT_DRIFT`（节点或规则级）。绝不把代码缺陷写成业务规则。同级来源冲突时标 `[AMBIGUOUS:AMB-xxx]` 并登记账本，问用户。
- `PROVISIONAL_RULE` / `DEFERRED` / `PENDING_DEPLOY` 属于短生命周期交付状态，禁止无限期赖在长期节点正文里：必须带 `review_by: YYYY-MM-DD`（`verify` 会检出 `TRANSIENT_STATUS_IN_LONG_TERM_NODE`、`REVIEW_DATE_MISSING`、`REVIEW_OVERDUE`、`NODE_SIZE_BLOAT`；设 `enforceReviewDates: true` 可升级为强阻断）。
- **施工与整理分离（轻量知识工厂闭环）**：平时干活遇到规则过时、自定义封装盲区、误报或臃肿节点，不要硬塞临时补丁，直接 `cotouch flag --kind <gap|stale-rule|false-positive|custom-factory|bypass|bloat> --target <target> --note "..."` 插旗；定期或发版前运行 `cotouch prune` / `cotouch flags`（或 `cotouch-curate` 技能）集中做减法、合并与安全退役（`cotouch prune --retire <node>`）。

## 7. 输出纪律

- `verify` 只打印前 30 条错误；需要全量时加 `--report <scratch>/verify.json`，不要反复重跑。
- `ANCHOR_DENSITY` 警告说明节点在堆清单刷覆盖率：可跑 `fix-anchors --advise-density` 查看可剥离的冗余标量列锚点，改为语义表格（步骤/规则/雷达行），不要再加锚点。
- `unverified` 计数非零 = 有锚点无法机械校验（例如兄弟仓缺失、路由无配置），交付说明里必须如实写出。
- 交付时说明 T 级、受影响节点、ack 理由、是否 repin、验证命令与结果。
- 评估防漏改实效与治理健康度时运行 `eval [--since YYYY-MM-DD] [--split-at auto]`：重点看建图后的样本外桶 `postGraph`（合并召回率、推荐集合中位数、零命中率、按文件角色的漏掉分布）以及 `governance`（反复被 `--ack` 的粗粒度节点与敷衍 ack 警告）。
