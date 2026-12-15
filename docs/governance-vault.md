# Level-1/2 高危核心域契约保险箱指南（可选 `docs/cotouch/` 治理）

> **阅读提示**：**95% 的日常开发与跨仓防漏改场景完全不需要开启本模式**（直接使用零文档的 [`docs/guide-zero-config.md`](guide-zero-config.md) 即可）。
> 本指南仅面向**资金清结算、账务账本、库存扣减、复杂并发状态机**等 5% 绝不容许业务规则随人员更迭静默腐化的高危核心模块。

---

## 1. 三级渐进式防护对比

| 等级 | 目录占用 | 适用场景 | 核心防线 |
| --- | --- | --- | --- |
| **`Level-0`（默认 95%）** | `0` 个受跟踪文件（仅 `.git/cotouch.sqlite`） | 日常功能开发、重构、前后端分离与微服务防漏改 | `locate` → `brief` → `check-diff` + IDE/Git 自动钩子 |
| **`Level-1`（Lite 轻量锁核）** | `docs/cotouch/` 下仅建 6–15 个核心血缘节点 + `"watermarkMode": "structural"` | 只想把支付/订单状态机几个核心模块的业务规则与并发锁死，不希望普通 PR 冲突 | 结构化 `RULE-*` 真相表 + 仅锁契约表面的零冲突水位 + CI 门禁 |
| **`Level-2`（Full 全量门禁）** | `docs/cotouch/` 全量分母覆盖 + TLA+ `@tla-spec` + 三语言零进程原生门禁 | 金融级核心域、强审计合规交付 | 100% 端点/表/XML/TLA+ 不变量分母覆盖 + `Fingerprint Spec v1` 三指纹强校验 |

---

## 2. 核心生命周期（Mode A / B / C）

### Mode A：首次初始化核心域保险箱

1. **评估与生成骨架**：
   ```bash
   cotouch doctor --root <repo>
   cotouch init   --root <repo> --preset auto
   ```
   多人并行提 PR 的团队建议在 `docs/cotouch/_meta/project-profile.json` 中设置 `"watermarkMode": "structural"`（仅锁定路由、表/列、DTO、Store、TLA+ 契约表面，日常修改方法内部实现不会触发 `graph-state.json` 合并冲突）。
2. **基于代码图自动起草节点骨架**：
   ```bash
   cotouch scan  --root <repo> --write-code-graph
   cotouch draft --root <repo> --out-dir /tmp/cotouch-drafts
   ```
3. **锚定关键业务规则与雷达检查点**：
   - 按 [`references/node-templates-and-anchors.md`](../references/node-templates-and-anchors.md) 编写高内聚节点（区分**应然业务规则**与**实然代码锚点**，不一致处标记 `CONTRACT_DRIFT` 或登记 `[AMBIGUOUS:AMB-xxx]` 台账）。
   - 涉及高并发状态流转的表可挂载 `.tla` 形式化规约锚点（`@tla-spec:OrderSettlement.tla#Inv_NoDoubleCapture`），后续任何触及该表的改动会自动升级为 `T2` 最高审查等级。
4. **严格校验与首次水位锁定**：
   ```bash
   cotouch verify --root <repo> --strict-100
   cotouch sync   --root <repo> --advance-watermark --repin-gate "<批准人 + 首次建库原因>"
   ```

### Mode B：日常契约守护与知识卫生（施工与整理分离）

- **施工期（零拖慢开发）**：开发 Agent 改前跑 `cotouch brief` / `cotouch triage`；遇到过时规则或自定义封装盲区时，不硬塞临时流水账，直接 1 秒插旗：
  ```bash
  cotouch flag --root <repo> --kind stale-rule --target lineage/order.md --note "退款状态新增部分退分支"
  ```
- **提交与水位同步**：若有类/文件重命名，先跑 `cotouch fix-anchors --apply` 自动修复锚点 → 更新受影响节点（确无需改动的节点逐个 `--ack <节点>=<具体原因>`，禁止敷衍批量盖章）→ `cotouch verify --strict-100` → `cotouch sync --advance-watermark`。
- **整理期（发版前集中剪枝）**：使用 `/cotouch-curate` 技能运行 `cotouch prune`、`cotouch flags` 与 `cotouch eval`，清理过期 `PENDING_DEPLOY`/`PROVISIONAL_RULE`、拆分臃肿节点并安全退役废弃节点（`cotouch prune --retire <node.md>`）。

### Mode C：固定版本 Vendor 与零 Python 进程原生 CI 门禁

- 需要将引擎版本锁定进业务仓时运行：`cotouch vendor --dest scripts/cotouch_engine`（严禁手改 vendored 引擎文件，升级后须经批准执行 `--repin-gate`）。
- 仓库 [`gates/`](../gates/) 目录提供了逐字节对齐 `Fingerprint Spec v1` 的 **Java JUnit 5**（`CotouchGateTest.java`）、**Node Vitest**（`cotouchGate.mjs`）与 **Python Pytest**（`test_cotouch_gate.py`）三套零外部进程原生测试门禁，可直接放进现有 `mvn test` / `npm test` / `pytest` 流水线运行。

---

## 3. 配套规范参考手册

- [`references/profile-reference.md`](../references/profile-reference.md) —— `project-profile.json` 字段详解与 `Fingerprint Spec v1` 三指纹规范
- [`references/node-templates-and-anchors.md`](../references/node-templates-and-anchors.md) —— 节点目录结构、`@be-*`/`@fe-*`/`@tla-spec` 锚点语法与 `RULE-*` 真相表
- [`references/delegation-protocol.md`](../references/delegation-protocol.md) —— 大规模存量建档时的读写审分离多子智能体委派协议
- [`references/error-codes.md`](../references/error-codes.md) —— `check-diff`、`shape-check` 与 `verify`/`sync` 全量错误码手册
