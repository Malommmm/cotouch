# 节点模板、锚点、雷达与 TLA+ 协同

> **适用范围（Level-1/2 契约保险箱）**：本文档仅适用于启用了 `docs/cotouch/` 持久化治理目录的仓库；日常 95% 零配置用户无需手写任何节点与锚点，请直接查阅 [`docs/guide-zero-config.md`](../docs/guide-zero-config.md)。

## 1. 目录（20–60 个高内聚节点；用骨架 + 差异表，不做 M 类型 × N 阶段的文件爆炸）

```text
docs/cotouch/
├── README.md                      # 入口，所有节点必须经 [[wikilink]] 可达
├── _meta/
│   ├── project-profile.json       # 项目全部事实（见 profile-reference.md）——计入图谱内容指纹
│   ├── schema.json / coverage-manifest.json   # 可选的说明性文件
│   ├── graph-state.json           # 引擎写入的水位（勿手改）
│   ├── code-graph.json            # 本地代码图缓存（gitignore）
│   └── graph.html                 # 本地可视化（gitignore）
├── capabilities/   # 能力边界与对外端口
├── flows/          # 端到端流程 + 差异矩阵
├── lineage/        # 跨模块字段/公式/状态规则 + 必填雷达
├── infra/          # 横切协议（锁、权限、导出、任务、兼容）
└── ledgers/        # pending-and-drift-ledger（AMB/漂移/临时规则，带 review_by）、flags.jsonl（施工 Agent 插旗队列）、门禁索引、契约索引
```

## 2. Frontmatter 与状态

```yaml
---
id: lineage.billing.settlement_and_lock
kind: field_rule_lineage        # capability | flow_stage | field_rule_lineage | infra_crosscutting | ledger_index
title: 结算金额、包干口径与锁期冲减全链路血缘
status: CONTRACT_DRIFT          # 8 种之一，表示节点整体最差状态
owners:
  backend: [billing]
truth_sources:                  # 必须是仓库内存在的文件
  - docs/contracts/settlement-v2.md
---
```

状态：`ACTIVE` · `PENDING_DEPLOY` · `CONTRACT_DRIFT`（`PENDING_FE_SYNC`/`FE_DEFECT_OPEN`/`DOC_GAP`）· `PROVISIONAL_RULE`（必须写 `review_by: YYYY-MM-DD`）·
`BLOCKED_EXTERNAL`（勿盲目重试，写 `review_by`）· `DEFERRED`（写 `review_by`）· `LEGACY_COMPAT`（清理时不得删除）· `CANCELLED_SKIP`。
**状态与知识分层**：长期节点（`capabilities/`、`flows/`、`lineage/`、`infra/`）尽量只保存持久领域真理（`ACTIVE`、`LEGACY_COMPAT`、`CONTRACT_DRIFT`）；瞬时发版/待对齐进度优先落在 `ledgers/` 并写明 `review_by: YYYY-MM-DD`（否则 `verify` 报 `TRANSIENT_STATUS_IN_LONG_TERM_NODE` / `REVIEW_DATE_MISSING` / `REVIEW_OVERDUE`，`cotouch prune` 会汇总待清扫项）。
**漂移尽量标在规则级**（在具体规则行写 `[CONTRACT_DRIFT: PENDING_FE_SYNC ...]`），节点 `status` 只反映最差状态。

## 3. 置信度与 AMBIGUOUS

- `[EXTRACTED]`：引擎从结构化来源确定性得到（路由注解、DDL、XML）。**人工手写的结论不要标 EXTRACTED。**
- `[INFERRED]`：从文档、命名或启发式推得。
- `[AMBIGUOUS:AMB-001 问题]`：必须带 ID（`ambiguousIdPattern`），并在账本表格中登记同一 ID；只链接账本**不算**登记。

## 4. 锚点（写在反引号里，禁止用行号）

| 类型 | 写法 | 校验 |
| --- | --- | --- |
| 图谱边 | `[[subdir/node]]`、`[[subdir/node#标题]]` | 目标存在且从 README 可达 |
| 后端类/成员 | `` `@be-java:ClassName#member` `` | 类存在；成员按单词匹配，**注释不算** |
| 端口 | `` `@be-port:Type#method` `` | 位于 `portPathMarkers` 路径 |
| 其他语言 | `` `@be-py:pkg/mod.py#sym` `` / `@be-go:` / `@be-ts:` | 文件 + 符号 |
| 端点 | `` `@be-api:POST /api/orders/{id}/submit` `` | 结构化解析出的真实端点；参数名可不同；`{type}` 等按 slug 展开 |
| Mapper XML | `` `@be-xml:mapper/OrderMapper.xml#selectSummary` `` | 文件 + 语句 id |
| 表/列/视图 | `` `@be-db:orders.total_amount` `` | 字典 ∪ 已应用迁移（含 ADD/DROP/RENAME） |
| 流程/模板 | `` `@be-bpmn:key` `` / `` `@be-docx:path.docx` `` | 存在 |
| 门禁测试 | `` `@be-gate:ArchTest` `` | 存在 |
| 主仓前端 | `` `@fe-route:/orders/{id}` `` · `` `@fe-store:cart` `` · `` `@fe-view:src/views/Order.vue#submit` `` · `` `@fe-api:src/api/orders.ts` `` · `` `@fe-file:...` `` | 主仓前端路由（Vue Router / React Router / Next.js / Nuxt）、全局 Store（Pinia / Zustand / Redux）及视图/模块符号 |
| 兄弟仓前端/管理端 | `@web-vue:` `@web-ts:` `@web-api:` `@web-contract:` `@web-tsx:` `@adm-vue:` `@adm-api:`（`#[SECTION]` 不校验符号） | 兄弟仓 `srcBase` 下文件 + 符号；只读仓永不写入 |
| 路由 | `` `@web-route:/orders(entryKey=orders)` `` / `@adm-route:` | 按 profile `routes` 抽取校验；无法校验的计入 `unverified` |
| TLA+ | `` `@tla-spec:Model.tla#Inv_Name` `` | 模型与符号存在；不变量计入覆盖 |
| 自定义 | `customAnchors` 中声明的类型 | 正则全匹配 |

**锚点要写在语义结构里**（流程步骤表、规则表、雷达行）。`ANCHOR_DENSITY` 警告意味着在堆清单刷覆盖率。

## 5. 雷达（profile `radar` 定义，按 id 校验）

`lineage/` 节点必须对每个雷达 id 写一行（列表或表格均可）：

```markdown
- **① 子类覆写**：…
| ⑤ | 并发锁 | N/A（本规则只在单写入方的定时任务中执行） |
```

`N/A` 必须带括号理由，否则 `RADAR_NA_WITHOUT_REASON`。设计雷达时挑本项目真实的漏改陷阱，常见类别：
多态/子类覆写；跨阶段带入与变更叠加；管理侧门（更正/恢复/撤销/代管）；返修白名单与差异；锁/租约/乐观版本；
客户日志/提醒/角标；计分/账本/锁期；多份独立查询；导出模板；门禁登记 + TLA 不变量 + 前端回执。

## 6. 与隐式状态机 / TLA+ 的双向协同（原生 `tlc2.TLC` 或可选 `tla-state-audit`）

1. 图谱 → TLA+：`Next` 关系必须包含**所有**改写状态变量的代码路径。先 `query --impact <状态字段/表>`，
   把节点列出的写入通道和 `codeGraph` 可达的写入方（含管理侧门、代管、定时自愈）全部列入动作集。
2. TLA+ → 图谱：每个 TLC 证明过的不变量用 `@tla-spec:` 锚到对应 lineage/infra 节点，并写清要求的加锁顺序，
   使后续改动经 `triage` 自动升级为 T2，不会回退已证明的并发性质。
