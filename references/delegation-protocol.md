# 子智能体委派协议

> **适用范围（Level-1/2 契约保险箱）**：本协议仅适用于为大型仓库构建或维护 `docs/cotouch/` 架构节点时的多子智能体分工；日常零配置防漏改请参考 [`docs/guide-zero-config.md`](../docs/guide-zero-config.md)。

## 1. 什么时候委派

| 场景 | 委派？ | 给谁 | 返回 |
| --- | --- | --- | --- |
| Mode A：消化 `scan` 全量种子（端点上千条） | ✅ | `researcher`（只读调研智能体） | ≤ 1 页摘要：能力边界候选、上帝节点、共享表、热点 |
| Mode A：按能力阅读真相来源（契约/需求） | ✅ 按能力并行 | `researcher`（只读调研智能体） | 每能力：应然规则清单 + 冲突点（拟 `AMB-xxx`） |
| Mode A：写节点 | ✅ 每个子智能体 ≤ 6 个节点，按能力划分所有权 | `coder`（轻量编码智能体） | 见第 3 节返回格式 |
| 每批写完：语义抽检 | ✅ 写和审必须是不同智能体 | `reviewer`（只读审查智能体） | 抽 5–10% 的“规则 ↔ 代码”对：一致/不一致/证据 |
| Mode B：T0 / T1 | ❌ 主智能体自己做 | — | 委派往返比收益大 |
| Mode B：T2 且受影响节点 > 5，或兄弟仓拉取后变更 > 50 个文件 | ✅ 按节点所有权并行 | `coder`（轻量编码智能体） | 同第 3 节 |
| TLA 建模与 TLC | ✅ | 独立子智能体（可选加载 `tla-state-audit`） | 输入为图谱给出的全部写入通道；返回模型 diff + TLC 结果 |
| 浏览器 E2E | ✅ | `browser`（浏览器智能体） | 只返回文字结论；截图不进主会话 |
| `/swarm` 工作者 | ✅ | — | brief 中必须写明 CLI 命令（工作者没有 MCP，也读不到规则） |

> **各工具角色映射**：Claude Code（`Explore` / 通用 subagent）、Codex（只读沙盒 / 写沙盒 subagent）、Antigravity（`research` / 轻量编码与只读审查 subagent / `browser`）。

## 2. 上下文包（每次委派必须附带）

1. `project-profile.json` 路径与关键字段（雷达、覆盖规则、兄弟仓读写边界）。
2. Phase 0 已确认的决策与 `AMB-xxx` 结论（逐条，含来源编号）。
3. 节点模板（[node-templates-and-anchors.md](node-templates-and-anchors.md)）与本批负责的种子切片（文件清单/端点清单）。
4. **允许写入的文件清单**；`README.md`、账本、其他批次的节点一律禁止写入。
5. 禁止事项：不得修改引擎、profile、门禁测试；不得加 suppression；不得写只读兄弟仓。

## 3. 返回格式

```text
nodesWritten: [lineage/x.md, ...]
anchorsAdded: <数量>（抽样 5 条）
ambiguousFound: [AMB-0xx: 问题 | 证据]
hubPatches: README / 账本 / 相关节点需要追加的链接或行（由主智能体合并）
verify: `verify --stage authoring` 的 errorCount 与前 10 条
```

## 4. 合并与停止条件

- 枢纽文件（README、账本、双向 `related_nodes`）只由主智能体**串行**合并 `hubPatches`。
- 每个子智能体最多重试 2 次；verify 仍失败就停止，把错误原样带回，由主智能体或用户裁决。
- 发现扫描器误报时，子智能体只上报，不自行处理；是否加 suppression（含 owner/expires）由主智能体请示用户后决定。
