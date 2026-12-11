# 错误码手册

格式统一为 `CODE [target]: detail`；`suppressions` 按 `code` + `target`(glob) 匹配。
**通用原则：先修图谱或代码；确认是扫描器误报才加带到期日的 suppression；禁止改引擎/放宽 profile 来过门禁。**

## verify

| 错误码 | 含义 | 修复 |
| --- | --- | --- |
| `MISSING_FILE` | 缺 README 或 profile | `init`，或从参考文档创建 profile |
| `PROFILE_MISSING` / `PROFILE_TOO_NEW` | 无 profile / 引擎过旧 | 写 profile / 升级引擎（vendor） |
| `SIBLING_UNAVAILABLE` | 必需兄弟仓不存在（fail-closed） | 检出兄弟仓；临时只读排查可加 `--allow-missing-siblings`（结果为 degraded，不能推进水位） |
| `FRONTMATTER_MISSING` / `DUPLICATE_NODE_ID` / `INVALID_STATUS` | 头部字段问题 | 补齐 `id kind title status owners truth_sources`；状态只能用 8 种 |
| `DEAD_TRUTH_SOURCE` | 真相来源文件不存在 | 改成现行文档路径 |
| `AMBIGUOUS_WITHOUT_ID` | `[AMBIGUOUS]` 没写 ID | 改为 `[AMBIGUOUS:AMB-001 问题]` |
| `UNTRACKED_AMBIGUOUS_RULE` | ID 未登记到账本 | 在账本表格加一行（ID/节点/问题/负责人/日期）；只链接账本不算登记 |
| `RADAR_INCOMPLETE` / `RADAR_NA_WITHOUT_REASON` | 雷达缺项 / N/A 无理由 | 每个雷达项写成列表或表格行；不适用写 `N/A（理由）` |
| `MISSING_STRUCTURED_RULES` / `DUPLICATE_RULE_ID` | 启用了强制结构化规则但缺 `RULE-*` 行 / 规则编号重复 | 按 `| RULE-XXX-01 | 规则描述 | 应然来源编号 | @anchor | 状态 |` 填写并保持全局唯一 |
| `RULE_MISSING_OUGHT_SOURCE` / `RULE_MISSING_IS_ANCHOR` / `RULE_INVALID_STATUS` | 结构化规则行缺应然来源 / 缺实然代码锚点 / 状态非法 | 补齐决策或契约编号、代码锚点，状态使用 8 种合法枚举 |
| `DEAD_WIKILINK` / `ORPHAN_NODE` | 断链 / README 不可达 | 修链接；从 README 或父节点链入 |
| `DEAD_JAVA_ANCHOR` / `DEAD_JAVA_MEMBER` / `INVALID_PORT_ANCHOR` | 类/成员不存在（注释里的同名词不算）/ Port 不在 api 包 | 改锚点；成员改名后同步 |
| `DEAD_CODE_FILE` / `DEAD_CODE_SYMBOL` | `@be-py/go/ts` 或主仓 `@fe-view/file/api` 失效 | 改路径或符号（可跑 `fix-anchors --apply` 自动跟踪 Git 重命名） |
| `DEAD_FE_ROUTE` / `DEAD_FE_ROUTE_NAME` / `DEAD_FE_STORE` | 主仓 `@fe-route` 页面路由或路由名不存在 / `@fe-store` Store ID 或文件不存在 | 与 Vue Router / React Router / Next.js 页面路由或 Pinia/Zustand/Redux Store 定义对齐 |
| `MALFORMED_API_ANCHOR` / `FORBIDDEN_BROAD_WILDCARD` / `DEAD_API_ANCHOR` | 端点锚点格式错 / 通配过宽 / 无匹配端点 | `@be-api:GET /x/{id}`；参数名不同可匹配（统一归一为 `{param}`）；`*` 只用在末段以下 |
| `EMPTY_DENOMINATOR` | 有锚点但扫描到 0 个端点/表 | 检查 `endpointScan` / `database` 配置——这是配置错误，不是图谱错误 |
| `DEAD_XML_ANCHOR` / `DEAD_XML_SQL_ID` | XML 或语句 id 不存在 | 键为 `resources/` 之后的路径 |
| `DEAD_DB_TABLE` / `DEAD_DB_COLUMN` | 表/列不存在（已应用迁移里的 ADD/DROP/RENAME） | 改锚点；新列先补迁移与字典 |
| `DEAD_BPMN_ANCHOR` / `DEAD_DOCX_ANCHOR` | 流程/模板不存在 | 改键；模板可写相对 `docxBases` 的路径 |
| `DEAD_TLA_SPEC` / `DEAD_TLA_SYMBOL` | 模型/符号不存在 | 与 `.tla` 形式化模型同步（可选配合 `tla-state-audit`） |
| `DEAD_WEB_FILE` / `DEAD_WEB_SYMBOL` / `DEAD_ADMIN_FILE` / `DEAD_ADMIN_SYMBOL` | 兄弟仓文件/符号不存在 | 路径相对兄弟仓 `srcBase`；`#[SECTION]` 形式不校验符号 |
| `DEAD_ROUTE_KEY` / `DEAD_ROUTE_PATH` | 路由 entryKey/路径不存在 | 按 profile `siblingRepos.*.routes` 抽取结果修正 |
| `INVALID_<CUSTOM>` | 自定义锚点不匹配 `customAnchors` 正则 | 修锚点 |
| `UNCOVERED_*` | 分母元素没有被任何语义节点覆盖 | 写进**负责它的**流程/血缘节点的语义行，不要堆到清单节点 |
| `UNCOVERED_TLA_SPEC` / `UNCOVERED_TLA_INVARIANT` | TLA 模型/不变量未锚定 | 在对应 lineage/infra 节点写 `@tla-spec:<Model>.tla#Inv_*` |
| `COVERAGE_SOURCE_MISSING` / `UNKNOWN_COVERAGE_TYPE` | 覆盖规则配置错 | 修 profile |
| `INVALID_SUPPRESSION` / `SUPPRESSION_EXPIRED` | 豁免缺字段 / 已过期 | 补全；过期的要么修掉根因，要么经用户同意续期 |
| `WATERMARK_OUT_OF_SYNC` | `--check-watermark` 时水位失配 | 见 sync |

警告：`ANCHOR_DENSITY`（清单式刷覆盖）、`NODE_SIZE_BLOAT`（单节点超过 `maxNodeLinesWarn`，有上下文稀释风险，跑 `cotouch prune` 拆分或瘦身）、`TRANSIENT_STATUS_IN_LONG_TERM_NODE`（长期节点混入 `PENDING_DEPLOY`/`DEFERRED`/`PROVISIONAL_RULE`/`BLOCKED_EXTERNAL` 等瞬时交付状态）、`REVIEW_DATE_MISSING` / `REVIEW_OVERDUE`（临时状态缺 `review_by: YYYY-MM-DD` 或已过期；在 profile 中设 `enforceReviewDates: true` 可升级为强阻断错误）、`UNUSED_SUPPRESSION`（删掉）、`ROUTE_PARSE_SKIPPED`（非字面量路由，扫描器不猜）、`DUPLICATE_SIMPLE_CLASS_NAMES`（同名类，按简单类名的锚点有歧义）。

## sync --advance-watermark

| 拒绝原因 | 修复 |
| --- | --- |
| `STRICT_VERIFY_FAILED` | 先让 `verify --strict-100` 通过 |
| `DEGRADED_RUN` | 兄弟仓缺失，不能推进 |
| `STALE_IMPACTED_NODES` | 列出的节点受改动影响但内容没变：更新节点，或逐个 `--ack 节点=理由` |
| `GATE_CHANGED_REQUIRES_REPIN` / `BOOTSTRAP_REQUIRES_REPIN` | 引擎/薄封装/原生门禁变了（或首次 v2 推进）：**先取得用户批准**，再 `--repin-gate "谁批准+原因"` |
| `WEAK_ACK_REJECTED` / `WEAK_ACK_REASON` / `DUPLICATE_BULK_ACK` | `--ack` 理由过短/敷衍（如 `ok`/`无影响`）或批量复制粘贴同一句理由 | 逐节点写清为什么本次代码变更不改变该节点的业务规则 |

## sync --status 备注

`LEGACY_STATE`（v1 写的水位，需迁移）、`BASE_UNREACHABLE`（base 提交不可达，只影响受影响清单，不影响对齐判定）。
