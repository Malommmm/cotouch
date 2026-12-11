---
name: cotouch
description: >-
  Zero-token code knowledge graph, full-stack blast radius (impact analysis),
  and cross-repo frontend-backend contract guard (best on Spring/MyBatis +
  Vue/Pinia monorepos or separated dual Git repos; FastAPI beta; Next.js/NestJS/Go
  experimental). Use BEFORE modifying a service, mapper, DB table, SQL migration,
  DTO/VO, HTTP route, or frontend view/store to trace coupled files (including
  MyBatis XMLs, cross-repo DTO-to-Vue field bindings, @Scheduled jobs, MQ/cache
  channels, and route-guard bypasses), and AFTER editing via check-diff.
---

# cotouch

Zero-dependency impact & write-channel guardrail for multi-layer repositories (`../../engine/cotouch/`).

```bash
# CLI entry point relative to plugin root (../../scripts/cotouch_cli.py from this SKILL.md):
python <plugin-root>/scripts/cotouch_cli.py <brief|route-map|shape-check|api-impact|trace|mesh|check-diff|query|flag|flags|prune|setup|hook|install-hooks|export|doctor|init|scan|draft|verify|fix-anchors|sync|triage|eval|fingerprint|vendor|mcp> [--root .] [--peer ../frontend-or-backend-repo] [--openapi openapi.json] [--actuator mappings.json]
```

References: [profile-reference.md](https://github.com/Malommmm/cotouch/blob/main/references/profile-reference.md) ·
[node-templates-and-anchors.md](https://github.com/Malommmm/cotouch/blob/main/references/node-templates-and-anchors.md) ·
[error-codes.md](https://github.com/Malommmm/cotouch/blob/main/references/error-codes.md) ·
[delegation-protocol.md](https://github.com/Malommmm/cotouch/blob/main/references/delegation-protocol.md) · [CHANGELOG.md](https://github.com/Malommmm/cotouch/blob/main/CHANGELOG.md)

---

## 0. Default Workflow: Zero-Setup Pre-Edit Check (No Docs Needed)

Whenever you are **about to modify** a service, mapper/repository, database table, SQL migration, DTO/VO/schema, route, or frontend store—or when the user asks *"what else touches this?"* / *"who writes to this table or store?"*—run these directly on the bare repository (**0 setup files written to the workspace**):

1. **Pre-edit coupled files & hidden writers (`brief` — supports `Class#method` and `file:line` method-level slicing)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py brief --root <repo> <Class#method | path/to/file:line | ClassOrFileOrTableOrStore>
   python <plugin-root>/scripts/cotouch_cli.py brief --root <repo> --diff
   ```
   Review the **Decision Gate** (`ALLOW` / `WARN` / `HOLD`), `Must-Check Coupled Files` (tagged `[EXACT]` / `[INFERRED]` / `[HEURISTIC]`: paired interfaces, MyBatis `.xml` mappers, DTOs, **Spring AOP aspects** advising `@DataScope`/`@RateLimiter`/`execution(...)`, **pinned bypass writers** such as `@Scheduled` jobs, MQ/event listeners, back-office services, or route guards, plus **Async Event/MQ, Cache & Distributed Lock channels**), **`Affected Tests to Run`** (exact `mvn`/`pytest`/`vitest`/`go test` hints), and **`Historical Rationale (WHY Context)`** mined from `WHY:` comments, local ADRs, and Git history.
2. **Targeted table/store/event/cache/lock/permission writer or field-rename check (`query`)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py query --root <repo> --writers <table | store_or_composable | cache_or_queryKey | event_or_mq_topic | lock_key | perm_code>
   python <plugin-root>/scripts/cotouch_cli.py query --root <repo> --field <[TableOrClass.]field_name>
   ```
3. **Post-edit cross-layer omission check (`check-diff` — run AFTER editing, before finishing)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py check-diff --root <repo>
   ```
   Separates **deterministic `HIGH` contract breaks** (`BREAKING_API_ROUTE_CHANGE` for deleted routes or changed HTTP methods with untouched frontend callers, `AOP_ANNOTATION_REMOVED` when an advised Spring AOP annotation is dropped, `UNBOUND_MAPPER_XML_METHOD`, `DDL_COLUMN_UNSYNCED` on Entities, `ENTITY_FIELD_UNSYNCED` including plain MBG POJO `<resultMap>`, `FRONTEND_API_CONTRACT_UNSYNCED`, `FRONTEND_DTO_FIELD_UNSYNCED` catching backend VO/Entity field renames or new `@NotNull` request fields breaking coupled frontend `.vue`/`.tsx`/TS callers across single or separated Git repos, and `PERMISSION_CODE_UNSYNCED` — safe to block in `--strict`) from **non-blocking `MEDIUM` co-change reminders** (`AOP_ASPECT_CHANGED`, `BYPASS_WRITER_UNTOUCHED`, `STORE_BYPASS_MUTATOR_UNTOUCHED`, `ENUM_CONSUMER_UNTOUCHED`, `EVENT_CONSUMER_UNTOUCHED`, `CACHE_CHANNEL_UNTOUCHED`, suppressible inline via `// cotouch-ack: <Target>`), and lists targeted `Affected Tests to Run`. Inspects `git diff` across both primary and sibling Git repos, ignoring trailing comments and log-only edits.
4. **Full-stack contract audit, shortest-path trace & multi-repo mesh (Hybrid Two-Stage Protocol)**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py route-map   --root <repo> [--only-repo <alias>] [--exclude <prefix>] [--filter <q>] [--format json --limit 0]
   python <plugin-root>/scripts/cotouch_cli.py shape-check --root <repo> [--only-repo <alias>] [--exclude <prefix>] [--include-ui-heuristics] [--limit 100] [--strict]
   python <plugin-root>/scripts/cotouch_cli.py api-impact  --root <repo> "<POST /path | Controller>"
   python <plugin-root>/scripts/cotouch_cli.py trace       --root <repo> <source> <target>
   python <plugin-root>/scripts/cotouch_cli.py mesh sync   --repos gw=../gateway,svc=../order-svc,web=../admin-web
   ```
   Automatically parses `vite.config.*`/`vue.config.*`/`webpack`/`next.config.*` proxy rewrites, Spring Cloud Gateway `StripPrefix`/`RewritePath`, Nginx `proxy_pass`/`rewrite`, Go `Group()`/`Route()` router groups, and gRPC `.proto` stubs (plus optional `--openapi` / `--actuator` JSON snapshots).
   - **Division of Labor (Engine vs. AI)**: Trust the deterministic engine directly for `brief`, `query --writers/--field`, `check-diff`, `triage`, `sync --status`, and `verify --strict-100`. For routine feature edits, run fast targeted `brief` / `api-impact` / `check-diff` instead of whole-repo `route-map` / `shape-check`; on large or scaffold-heavy workspaces, scope audits with `--only-repo` / `--exclude` (profile `monitoredPrefixes` are respected automatically).
   - **Blind-Spot Handoff (No False Sense of Security)**: Always inspect `coverage.warnings` (`LOW_FE_EXTRACTION`, `LOW_FE_PERMISSION_COVERAGE`) before drawing conclusions. When a repo uses custom HTTP factories (e.g. `create*Api(...)`), dynamic URL builders, or standalone permission config tables (`src/config/*.ts`, SQL menu seeds), **NEVER treat `orphanFrontendCalls: 0` or `permissionMismatches: 0` as clean**: sample 1–2 frontend API/config files to observe the repo's exact wrapper convention, export `cotouch`'s deterministic backend catalog (`route-map --format json --limit 0` for endpoints/DTOs; `shape-check --format json` for `backendPermissions`), and run a quick 30–60 line project-tailored verification script in `<scratch>/`.
   - **UI Field Checks**: `shape-check` defaults to high-signal TypeScript interface contracts only. If you opt into `--include-ui-heuristics`, semantically filter out aggregated frontend ViewModels and nested child-array objects before reporting mismatches.
5. **Optional one-command multi-IDE/Git setup (`--strict` graph-first & Stop gate + `post-commit`/`post-checkout` auto-fresh cache) & 5-lane HTML explorer**:
   ```bash
   python <plugin-root>/scripts/cotouch_cli.py setup --root <repo> --target auto [--strict]
   python <plugin-root>/scripts/cotouch_cli.py export --root <repo> --focus <Class#method|file> --out <scratch>/graph.html
   ```

---

## 1. Mode Routing (Only When `docs/cotouch/` Exists or User Asks for Persistent Governance)

| Condition | Action |
| --- | --- |
| Normal coding, bug fixing, refactoring, or repo has **no** `docs/cotouch/` | Stay in **Section 0 (Zero-Setup `brief` / `query`)** — do NOT scaffold `docs/cotouch/` unless asked |
| Repo has no `docs/cotouch/` and user explicitly asks to build a domain graph / CI gate | Run `doctor` first (`SKIP_OR_README_ONLY` / `LITE` / `FULL`), confirm with user, then **Mode A** |
| Repo has `docs/cotouch/` AND a project-specific skill under `.agents/skills/` | Follow the project-specific skill; use this skill only for `vendor` upgrades |
| Repo has `docs/cotouch/` with version mismatch or missing `project-profile.json` | **Mode C** (migration / repair) |
| Repo has active `docs/cotouch/` and no project-specific skill | **Mode B** (living contract & watermark maintenance) |

When a repo vendors the engine (`python scripts/docs/sync_cotouch.py ...`), **never edit the vendored engine by hand**; upgrade only via `vendor --dest <engineDir>` + `sync --advance-watermark --repin-gate "<approver + reason>"`.

## 1. Mode A：新建

1. `doctor` → `init [--preset auto|spring-mybatis-vue|spring-mybatis|fastapi|nestjs|nextjs|vue|react|go] [--dry-run]`：生成目录、技术栈预设 profile（纯前端自动装配 8 项 `FRONTEND_RADAR` 与 `feRoutes`/`feStores` 分母）、账本、`.gitignore`。多人并行提 PR 的团队可在 profile 中设置 `"watermarkMode": "structural"`（仅锁定路由/表/DTO/Store/TLA+ 契约表面，避免普通内部逻辑改动冲突 `graph-state.json`）。
2. `scan --out <scratch>/seed.json --write-code-graph` + `draft --out-dir <scratch>/drafts`：自动按代码图聚类起草能力域与跨模块共享表血缘骨架（预填真实端点、前端页面路由、Store、服务、表、XML 与前端调用），大幅减少手敲锚点开销。
   扫描说明要如实：Spring 路由、Python AST、Next.js/Vue/React 路由与 Drizzle/DDL/XML 为结构化解析（`EXTRACTED`）；动态 URL 形状与正则路由为启发式（`INFERRED`）。
3. 编辑 profile：`monitoredDirs`、`siblingRepos`（只读/可选/`monitoredPrefixes`）、`coverage` 规则、`radar`（6–10 项，**写项目真实漏改陷阱**）、
   `tla.dirs`、`triage`。项目事实只能写在 profile，不得改引擎。
4. **停下来请用户确认**：读写边界、节点粒度（20–60 个高内聚节点，用骨架+差异表，不做 M×N 文件）、`[AMBIGUOUS:AMB-xxx]` 清单、雷达条目。
5. 按 [delegation-protocol.md](https://github.com/Malommmm/cotouch/blob/main/references/delegation-protocol.md) 分批写节点；每批 `verify --stage authoring`，全部完成后 `verify --strict-100`。
6. 首次 `sync --advance-watermark --repin-gate "<用户批准>"`，再接入原生门禁（Java/Pytest/Vitest，按 profile 复算三指纹，并跑 `fingerprint_vectors.json`），
   在 `AGENTS.md` 写 5 行路由规则。大型遗留项目达不到 100% 时，用带 `owner/expires/reason` 的 `suppressions` 建基线，逐步清零，**不许放宽引擎**。

## 2. Mode B：日常守护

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

## 3. Mode C：迁移 / 修复

1. 备份旧引擎脚本；写 `project-profile.json`，把旧脚本里的所有硬编码（必需类、门禁测试、分母目录、slug、豁免）逐项搬进 profile。
2. `vendor --dest <engineDir>`；旧脚本改成薄封装（保留历史命令行）；原生门禁改成读 profile 复算三指纹 + 跑共享测试向量。
3. **对账**：新旧引擎在同一仓库的分母数量逐项相等（端点、表、XML、模板、TLA 不变量、前端文件）后，才允许
   `sync --advance-watermark --repin-gate "<迁移批准>"`。

## 4. 真相层级（两条轴，分开记）

- **应然**（业务应该怎样）：用户确认（必须落盘到需求修订/决策记录并带编号）> 现行契约 > 派生文档。
- **实然**（系统现在怎样）：只有代码与库结构。
- 两轴不一致 = `CONTRACT_DRIFT`（节点或规则级）。绝不把代码缺陷写成业务规则。同级来源冲突时标 `[AMBIGUOUS:AMB-xxx]` 并登记账本，问用户。
- `PROVISIONAL_RULE` / `DEFERRED` / `PENDING_DEPLOY` 属于短生命周期交付状态，禁止无限期赖在长期节点正文里：必须带 `review_by: YYYY-MM-DD`（`verify` 会检出 `TRANSIENT_STATUS_IN_LONG_TERM_NODE`、`REVIEW_DATE_MISSING`、`REVIEW_OVERDUE`、`NODE_SIZE_BLOAT`；设 `enforceReviewDates: true` 可升级为强阻断）。
- **施工与整理分离（轻量知识工厂闭环）**：平时干活遇到规则过时、自定义封装盲区、误报或臃肿节点，不要硬塞临时补丁，直接 `cotouch flag --kind <gap|stale-rule|false-positive|custom-factory|bypass|bloat> --target <target> --note "..."` 插旗；定期或发版前运行 `cotouch prune` / `cotouch flags`（或 `cotouch-curate` 技能）集中做减法、合并与安全退役（`cotouch prune --retire <node>`）。

## 5. 输出纪律

- `verify` 只打印前 30 条错误；需要全量时加 `--report <scratch>/verify.json`，不要反复重跑。
- `ANCHOR_DENSITY` 警告说明节点在堆清单刷覆盖率：可跑 `fix-anchors --advise-density` 查看可剥离的冗余标量列锚点，改为语义表格（步骤/规则/雷达行），不要再加锚点。
- `unverified` 计数非零 = 有锚点无法机械校验（例如兄弟仓缺失、路由无配置），交付说明里必须如实写出。
- 交付时说明 T 级、受影响节点、ack 理由、是否 repin、验证命令与结果。
- 评估防漏改实效与治理健康度时运行 `eval [--since YYYY-MM-DD] [--split-at auto]`：重点看建图后的样本外桶 `postGraph`（合并召回率、推荐集合中位数、零命中率、按文件角色的漏掉分布）以及 `governance`（反复被 `--ack` 的粗粒度节点与敷衍 ack 警告）。
