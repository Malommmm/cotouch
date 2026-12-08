---
name: deep-graph
description: >-
  全栈业务与代码血缘知识图谱（docs/deep-graph/）的单一引擎与协议：profile 驱动的覆盖率/死链校验、
  三指纹水位（监控树/图谱内容/门禁引擎）、文档图 ∪ 代码图爆炸半径查询、T0/T1/T2 改动分级、
  TLA+ 不变量锚点。用于：为任意项目新建图谱（Mode A）；仓库已有 docs/deep-graph/ 但没有项目级
  图谱技能时的日常守护（Mode B）；图谱过期或由旧引擎生成时的迁移修复（Mode C）。
  仓库已有项目级图谱技能（如 .agents/skills/ 下绑定本仓 profile 的薄技能）时，以项目技能为准，
  本技能只提供引擎与升级（vendor）。只读问答/E2E 消费图谱时不要触发写入义务。
---

# deep-graph（引擎 v2）

单一引擎，项目只保留 `_meta/project-profile.json` 和薄封装。引擎目录：本插件根目录的 `engine/deep_graph/`（相对本 `SKILL.md` 为 `../../engine/deep_graph/`）。

```bash
# 下文 CLI 指本插件根目录下的 scripts/deep_graph_cli.py（相对本 SKILL.md 为 ../../scripts/deep_graph_cli.py）
python <plugin-root>/scripts/deep_graph_cli.py <doctor|init|scan|draft|verify|fix-anchors|sync|query|triage|eval|export-html|fingerprint|vendor> [--root .]
```

项目内一律通过 vendored 副本调用（例：`python scripts/docs/sync_deep_graph.py ...`），**禁止手改 vendored 引擎**；
升级只走 `vendor --dest <engineDir>` + `sync --advance-watermark --repin-gate "<谁批准+原因>"`。

参考：[profile-reference.md](../../references/profile-reference.md)（全部配置项与指纹规范）·
[node-templates-and-anchors.md](../../references/node-templates-and-anchors.md)（节点模板/锚点/雷达/AMBIGUOUS）·
[error-codes.md](../../references/error-codes.md)（每个错误码怎么修）·
[delegation-protocol.md](../../references/delegation-protocol.md)（子智能体委派）· [CHANGELOG.md](../../CHANGELOG.md)

---

## 0. 模式路由（先判定，再动手）

| 判定 | 模式 |
| --- | --- |
| 用户只是提问、做 E2E、看图谱 | **Mode D 只读消费**：只用 `query`/`triage`，不推进水位、不改节点 |
| 无 `docs/deep-graph/`，用户要求建图 | 先过 **Mode 0 值不值得建**，再 **Mode A** |
| 有图谱，`graph-state.json` 的 `engine.version` ≠ 当前引擎，或无 `project-profile.json`，或 `sync --status` 大面积失配 | **Mode C 迁移/修复** |
| 有图谱且有项目级图谱技能 | 服从项目技能；本技能仅作引擎/升级 |
| 有图谱、无项目技能 | **Mode B 日常守护** |

**Mode 0 值不值得建**：先运行 `doctor` 机械诊断代码量、兄弟仓、多 XML 共享表与状态机热点，按返回的 `SKIP_OR_README_ONLY` / `LITE` / `FULL` 建议与用户确认，不满足时只建轻量 README。

## 1. Mode A：新建

1. `doctor` → `init [--preset auto|spring-mybatis-vue|fastapi|nestjs|go] [--dry-run]`：生成目录、技术栈预设 profile、账本、`.gitignore`（`.obsidian/`、`graph.html`、`code-graph.json`）。
2. `scan --out <scratch>/seed.json --write-code-graph` + `draft --out-dir <scratch>/drafts`：自动按代码图聚类起草能力域与跨模块共享表血缘骨架（预填真实端点、服务、表、XML 与前端调用），大幅减少手敲锚点开销。
   扫描说明要如实：Spring 路由是结构化注解解析；其他框架与前端调用是启发式（INFERRED）。
3. 编辑 profile：`monitoredDirs`、`siblingRepos`（只读/可选/`monitoredPrefixes`）、`coverage` 规则、`radar`（6–10 项，**写项目真实漏改陷阱**）、
   `tla.dirs`、`triage`。项目事实只能写在 profile，不得改引擎。
4. **停下来请用户确认**：读写边界、节点粒度（20–60 个高内聚节点，用骨架+差异表，不做 M×N 文件）、`[AMBIGUOUS:AMB-xxx]` 清单、雷达条目。
5. 按 [delegation-protocol.md](../../references/delegation-protocol.md) 分批写节点；每批 `verify --stage authoring`，全部完成后 `verify --strict-100`。
6. 首次 `sync --advance-watermark --repin-gate "<用户批准>"`，再接入原生门禁（Java/Pytest/Vitest，按 profile 复算三指纹，并跑 `fingerprint_vectors.json`），
   在 `AGENTS.md` 写 5 行路由规则。大型遗留项目达不到 100% 时，用带 `owner/expires/reason` 的 `suppressions` 建基线，逐步清零，**不许放宽引擎**。

## 2. Mode B：日常守护

1. **编码前**：`triage`（默认取水位以来的改动，或 `--files`）。
   - **T0**（测试/文档/样式、或不在监控树）：不走雷达。
   - **T1**：读受影响节点，只核对这些节点列出的雷达行。
   - **T2**（命中 `t2Globs`、TLA 锚点节点、状态机热点、兄弟仓契约）：全量雷达清单 + TLA+ 状态机形式化校验（把全部写入通道/旁路送进 `.tla` 的 `Next` 并跑通 `tlc2.TLC` 0 违例；如已安装 `tla-state-audit` 技能则自动加载）+ 前端回执。
2. **查爆炸半径、写入通道与字段血缘**：
   - `query --impact <类|VO|DO|表|端点|文件>`：同时看 `docNodes`（未直接锚定的 VO/DO/规则类会自动经 1 跳代码图桥接到所属业务节点，聚焦节点优先于目录节点）和 `codeGraph`（含 1:1 接口/实现与 Mapper/XML 零跳配对及上帝节点阻尼）。
   - `query --writers <表|实体>`：从代码图机械导出改写该表的全部 XML 写语句、常规服务及旁路/定时任务写入方（直接喂给 TLA+ `.tla` 模型的 `Next` 动作集，可选配合 `tla-state-audit`）。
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
- `PROVISIONAL_RULE` / `DEFERRED` 在账本里必须有复核日期。

## 5. 输出纪律

- `verify` 只打印前 30 条错误；需要全量时加 `--report <scratch>/verify.json`，不要反复重跑。
- `ANCHOR_DENSITY` 警告说明节点在堆清单刷覆盖率：可跑 `fix-anchors --advise-density` 查看可剥离的冗余标量列锚点，改为语义表格（步骤/规则/雷达行），不要再加锚点。
- `unverified` 计数非零 = 有锚点无法机械校验（例如兄弟仓缺失、路由无配置），交付说明里必须如实写出。
- 交付时说明 T 级、受影响节点、ack 理由、是否 repin、验证命令与结果。
- 评估防漏改实效与治理健康度时运行 `eval [--since YYYY-MM-DD] [--split-at auto]`：重点看建图后的样本外桶 `postGraph`（合并召回率、推荐集合中位数、零命中率、按文件角色的漏掉分布）以及 `governance`（反复被 `--ack` 的粗粒度节点与敷衍 ack 警告）。
