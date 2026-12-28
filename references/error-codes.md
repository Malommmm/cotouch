# 错误码与 `blindSpots` 速查手册

> **日常零配置用户（Level-0）只需看第 1、2 节**；第 3 节仅适用于启用了 `docs/cotouch/`（Level-1/2 契约保险箱）的仓库。

---

## 1. `check-diff`（改完代码后的跨层防漏改守卫）

- **`HIGH`（确定性契约断链）**：100% 存在跨层不匹配，`--strict` 与 Git `pre-commit` 会直接返回非零退出码拦停，必须修复后再提交。
- **`MEDIUM`（隐式通道联动提醒）**：默认不阻断退出码；核实确认目标无需同步修改时，在改动行尾或文件顶部加注释 `// cotouch-ack: <目标名或原因>`（Python 用 `# cotouch-ack: ...`，SQL 用 `-- cotouch-ack: ...`）即可静默。

| 错误码 | 级别 | 含义 | 修复建议 |
| --- | :---: | --- | --- |
| `FRONTEND_DTO_FIELD_UNSYNCED` | `HIGH` | 后端 DTO/VO 删除或重命名了字段，但耦合前端 TS/Vue 仍直接引用旧字段 | 同步更新对应前端页面/接口类型，或保留向后兼容字段 |
| `BREAKING_API_ROUTE_CHANGE` | `HIGH` | 后端删除/重命名接口路径或变更 HTTP 方法，但前端调用方未同步 | 同步更新前端 API 调用路径或 HTTP 方法 |
| `FRONTEND_ENDPOINT_ORPHANED` | `HIGH` | 前端把原本命中后端路由的 URL 或 HTTP 方法改成了 404 孤儿 / 405 方法冲突 | 核对后端 Controller 路由与方法，修正拼写或同步修改后端 |
| `ENTITY_FIELD_UNSYNCED` | `HIGH` | 后端实体增删改字段，但关联 MyBatis `Mapper.xml`（`<resultMap>` / SQL）未同步 | 同步更新对应 `Mapper.xml` 映射与列清单 |
| `DDL_COLUMN_UNSYNCED` | `HIGH` | SQL 迁移脚本新增/删改列，但对应后端 Entity / XML 未同步 | 同步更新实体类字段与 ORM 映射 |
| `UNBOUND_MAPPER_XML_METHOD` | `HIGH` | Java Mapper 接口新增/改名方法在绑定 `Mapper.xml` 中找不到对应 `<select>/<update>/<insert>/<delete>` id | 在对应 `Mapper.xml` 中补齐或同步 SQL 语句 id |
| `XML_INCLUDE_COLUMN_UNSYNCED` / `XML_INCLUDE_FRAGMENT_CHANGED` | `HIGH` / `MEDIUM` | 公共 `<sql id="...">` 片段删改列，但 `<include>` 该片段的其他 XML 未同步 | 核对所有引用该片段的 `Mapper.xml` 与返回结果映射 |
| `MAPSTRUCT_MAPPING_BROKEN` | `HIGH` | DTO/Entity 字段删改导致 MapStruct `@Mapping(source/target=...)` 失效 | 同步调整 MapStruct Mapper 接口注解 |
| `STORE_MEMBER_REMOVED` | `HIGH` | Pinia / Zustand Store 删除了 state/action/getter 成员，但消费组件仍在引用 | 同步更新所有消费该 Store 成员的前端组件 |
| `PERMISSION_CODE_UNSYNCED` | `HIGH` | 后端 `@PreAuthorize`/`@SaCheckPermission`/`@RequiresPermissions` 与前端 `v-hasPermi`/`v-auth` 权限码漂移 | 保持前后端权限标识符一致 |
| `AOP_ANNOTATION_REMOVED` | `HIGH` | 移除了被 Spring `@Aspect` 拦截的自定义注解（如 `@DataScope`/`@TenantGuard`） | 确认是否真的要解除该切面守卫，误删则补回 |
| `PROTO_CONTRACT_BREAKING_CHANGE` | `HIGH` | `.proto` 删除或重命名了 service / RPC / message / field，但耦合 gRPC 客户端/服务端未同步 | 同步更新跨仓 gRPC 实现或保持字段号向后兼容 |
| `BYPASS_WRITER_UNTOUCHED` | `MEDIUM` | 修改了表写逻辑或状态流转，同表存在未触碰的 `@Scheduled`/`@Async`/`afterCommit`/MQ 旁路写手 | 核对这些异步/定时任务是否需要同步状态逻辑（无需则 `// cotouch-ack`） |
| `STORE_BYPASS_MUTATOR_UNTOUCHED` | `MEDIUM` | 修改了前端 Store 状态，存在未触碰的路由守卫/拦截器/WebSocket 旁路写手 | 检查旁路写手对新状态字段的兼容 |
| `FRONTEND_API_CONTRACT_UNSYNCED` | `MEDIUM` | 后端接口或无泛型包装返回体发生结构变动，关联前端未触碰 | 人工核对前端接口契约 |
| `CACHE_CHANNEL_UNTOUCHED` / `EVENT_CONSUMER_UNTOUCHED` / `ENUM_CONSUMER_UNTOUCHED` / `AOP_ASPECT_CHANGED` | `MEDIUM` | 共享缓存 Key、MQ/事件载荷、枚举或 `@Aspect` 切面自身发生变化，关联消费端未同步 | 逐项确认是否需要联动，无需则加 `// cotouch-ack` |
| `COUPLED_TRIPLET_UNSYNCED` / `COUPLED_TRIPLET_READONLY_PEER` | `HIGH` / `MEDIUM` | 显式声明的耦合三元组（如角标计数 × 列表查询 × 按钮视角）改了一方过滤/权限/状态逻辑但同组对端未同步（`readOnly: true` 兄弟仓自动降级 `MEDIUM` 提示出回执，不死锁） | 同步修改同组可写成员或加 `// cotouch-ack: <triplet-id>`；只读前端则核对并出具回执 |
| `SIBLING_OVERRIDE_ASYMMETRY` / `SIBLING_IMPL_PATTERN_ASYMMETRY` / `ENUM_DISPATCH_COVERAGE_GAP` | `MEDIUM` | 同基类兄弟子类钩子覆写不对称（含仍覆写旧钩子的孤立子类）、同接口兄弟实现关键调用缺失，或枚举分发表遗漏少数常量 | 核对高亮的孤立/历史兼容子类与枚举缺口（无需同步则 `// cotouch-ack`） |
| `SEQUENTIAL_WRITE_VERSION_DRIFT` | `MEDIUM` | 前端同一交互链未刷新上下文连续调用两个共用版本递增切面的写接口，易自触发版本冲突 | 前序辅助写接口标记免推版本参数（如 `advanceVersion = false`）或前端两步之间重采上下文 |
| `NARROW_CALL_GUARD_SUBSET` | `MEDIUM` | 前置布尔守卫检查的键集合是目标规范化/投影函数处理键集合的真子集（`S' ⊂ S`），导致部分字段被守卫误跳过 | 放宽前置守卫覆盖全量处理键或移除过窄短路条件 |
| `LEGACY_STATUS_PREDICATE` / `TELEPORT_STATIC_ZINDEX` / `DEPRECATED_ENDPOINT_PROJECTION_HINT` | `MEDIUM` | 后端已下发权威动作/身份字段而前端仍用 `status + perm` 兜底；Vue `<Teleport to="body">` 硬编码 `z-index` 缺动态层级；只读弹窗仍调 profile 标记已取代的旧端点 | 改为消费权威字段、接入 `useZIndex().nextZIndex()`、切至全链路只读投影端点 |
| `ENUM_FRONTEND_GATE_UNTOUCHED` | `MEDIUM` | 后端枚举增删常量，但前端 TS/Vue 中硬编码引用该枚举既有常量的 `Set`/`Array`/`Record`/`switch` 门控文件未同步 | 核对前端枚举白名单或分发表是否需补齐/清理对应常量（无需则 `// cotouch-ack`） |
| `JACKSON_FORMAT_DESERIALIZER_CONFLICT` / `JACKSON_FORMAT_SERIALIZER_CONFLICT` | `MEDIUM` | 全局或字段级自定义 Jackson 编解码器未实现 `ContextualDeserializer`/`ContextualSerializer`，运行时会静默无视 DTO 字段上的 `@JsonFormat` | 让自定义编解码器实现 `Contextual*` 接口按字段 `@JsonFormat` 派发，或改用标准 JSR-310 编解码器 |
| `READONLY_SIBLING_LAG_OVERLAP` | `MEDIUM` | `readOnly: true` 兄弟仓水位落后于其 `HEAD`，且滞后提交修改了与当前改动耦合的文件 | 运行 `cotouch shape-check --since-watermark` 核对滞后区间契约并推进水位 |
| `WL_TOPOLOGICAL_DEVIATION` | `MEDIUM` | 二部图 2-hop 1-WL 结构同群（分域 BH-FDR `q <= 0.05`）中当前节点缺失同群主流切面/权限/枚举特征（附反事实 `witnessDiff`，显式公开注解自动豁免） | 核对是否漏挂写守卫切面、权限注解或枚举分支（确属特例则 `// cotouch-ack`） |
| `LEARNED_COCHANGE_OMISSION` | `MEDIUM` | 命中经本仓 Git 历史挖掘并通过生命周期 CEGIS 回放验证（`fpRate <= 2%`，支持符号/hunk 作用域）的演化联动规则（`.cotouch/learned-rules.json` 或 SQLite） | 核对提示的历史强耦合目标文件是否需同步（无需则 `// cotouch-ack` 自动衰减该规则权重） |
| `IMPLICIT_PREDICATE_FILTER_MISMATCH` | `MEDIUM` | 前端硬传合法常量布尔/枚举实参（`boundParams`），命中后端 MyBatis XML `<if test>` / ORM 状态或范围过滤谓词分支 | 核对当前页面视角是否预期触发该过滤分支（无需改则 `// cotouch-ack`） |
| `LOMBOK_BOOLEAN_IS_WIRE_DRIFT` / `LOMBOK_ACCESSORS_JACKSON_RISK` | `MEDIUM` | Lombok 基本类型 `boolean isXxx` 被 Jackson 序列化为 `xxx` 而前端仍读 `isXxx`，或 `@Accessors(chain/fluent=true)` 引发反序列化异常 | 统一改用包装类型 `Boolean` / 显式 `@JsonProperty`，或调整前端字段名 |
| `JS_PRECISION_LOSS_RISK` | `MEDIUM` | 后端 DTO 暴露未转字符串的 `Long` / `BigInteger` / `BigDecimal` ID 或金额字段，前端 TS 以 `number` 接收存在 `> 2^53 - 1` 静默精度截断风险 | 后端加 `@JsonSerialize(using = ToStringSerializer.class)` 并在前端改为 `string` |
| `SPRING_PROXY_SELF_INVOCATION` | `MEDIUM` | Spring 组件内部通过 `this.xxx()`（或隐式同类直接调用）调用带 `@Transactional` / `@Async` / `@Cache*` / 自定义 AOP 守卫的方法，导致代理切面静默失效 | 拆至独立 Bean、自注入代理引用或通过 `AopContext.currentProxy()` 调用 |

---

## 2. `shape-check` 与 `blindSpots`（存量体检与诚实盲区交接）

| 代码 | 类别 | 含义 | 处理方式 |
| --- | :---: | --- | --- |
| `ORPHAN_FRONTEND_CALL` | `shape-check` | 前端发起的 HTTP 请求在后端找不到任何匹配路由（穿透 `baseURL` 与网关重写后仍无匹配） | 排查拼写错误、已下线废弃接口，或通过 `--peer` / `--openapi` 补齐目标服务 |
| `TS_INTERFACE_FIELD_MISMATCH` / `TS_NESTED_FIELD_MISMATCH` | `shape-check` | 前端 TS/Zod 接口（含 6 层深层嵌套）引用的字段在后端返回 VO 中不存在 | 对齐后端返回 DTO 或修正前端类型定义 |
| `UI_TEMPLATE_FIELD_MISMATCH` | `shape-check` | Vue 模板表格列/插值绑定的字段在后端返回 DTO 中缺失（`--include-ui-heuristics`） | 核对接口响应结构与模板绑定字段 |
| `PERMISSION_CODE_MISMATCH` | `shape-check` | 同一路由前后端 RBAC 权限码不一致 | 对齐前后端权限码 |
| `LEGACY_STATUS_PREDICATE` / `SIBLING_OVERRIDE_ASYMMETRY` / `SIBLING_IMPL_PATTERN_ASYMMETRY` / `ENUM_DISPATCH_COVERAGE_GAP` / `SEQUENTIAL_WRITE_VERSION_DRIFT` / `NARROW_CALL_GUARD_SUBSET` / `TELEPORT_STATIC_ZINDEX` / `DEPRECATED_ENDPOINT_PROJECTION_HINT` | `shape-check` (`MEDIUM`) | 存量全库扫描检出的静态契约与对称性风险（权威字段未消费、兄弟钩子/接口模式不对称、枚举分发表缺口、连续写版本冲突、窄门控真子集、浮层硬编码 `z-index`、旧端点替换提示） | 逐项核查并对齐（不触发 `--strict` 误拦） |
| `ENUM_FRONTEND_DISPATCH_GAP` / `JACKSON_FORMAT_DESERIALIZER_CONFLICT` / `JACKSON_FORMAT_SERIALIZER_CONFLICT` / `READONLY_SIBLING_LAG_TRIPLET_DRIFT` / `WL_TOPOLOGICAL_DEVIATION` / `IMPLICIT_PREDICATE_FILTER_MISMATCH` / `LOMBOK_BOOLEAN_IS_WIRE_DRIFT` / `LOMBOK_ACCESSORS_JACKSON_RISK` / `JS_PRECISION_LOSS_RISK` / `SPRING_PROXY_SELF_INVOCATION` | `shape-check` (`MEDIUM`) | 存量或 `--since-watermark` 检出的前端枚举分发表缺口、Jackson `@JsonFormat` 覆盖、滞后兄弟仓三元组漂移、1-WL 结构离群、跨栈常量实参谓词过滤、Lombok/Long 线序列化精度与 Spring 同类自调用代理失效 | 逐项核查契约一致性（不触发 `--strict` 误拦） |
| `RAW_RESPONSE_WRAPPER` | `blindSpots` | 后端返回无泛型 `Result<?>` / `AjaxResult` / 动态 `Map`，静态规则无法 100% 穷举字段 | 交由 AI 直接打开对应 Controller 方法阅读返回体 |
| `LOW_FE_EXTRACTION` | `blindSpots` | 前端使用非常规自定义请求工厂导致静态 URL 抽取覆盖率偏低 | 结合附带的 `heuristicFrontendCandidates` 核查，或在 profile 配置 `frontendRequestHelpers` |
| `AMBIGUOUS_MULTI_BACKEND_ROUTE` | `blindSpots` | 多仓网格中多个后端暴露完全相同的路径且无网关分流规则 | 确认目标后端服务或补充网关重写规则 |
| `UNMODELED_BRIDGE_TERMS` | `blindSpots` | 通过本地 FTS5 统计发现跨文件共享的稀有业务错误码/配置键/事件常量 | 顺手核查命中的 1–2 个候选文件是否需要联动 |
| `NO_STATIC_GRAPH_EDGES` | `blindSpots` | 目标文件无静态图谱连边（如纯动态配置或独立脚本） | 结合 `locate`/`search` 词法线索直接阅读源码 |

---

## 3. `[仅 Level-1/2 契约保险箱]` `verify` 与 `sync` 水位门禁错误码

格式统一为 `CODE [target]: detail`；`suppressions` 按 `code` + `target`(glob) 匹配。先修图谱或代码；确认是扫描器误报才加带到期日的 suppression；禁止改引擎或放宽 profile 来过门禁。

### `verify`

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
| `MISSING_STRUCTURED_RULES` / `DUPLICATE_RULE_ID` | 启用了强制结构化规则但缺 `RULE-*` 行 / 规则编号重复 | 按 `\| RULE-XXX-01 \| 规则描述 \| 应然来源编号 \| @anchor \| 状态 \|` 填写并保持全局唯一 |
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
| `DEAD_TRIPLET_MEMBER` / `UNCOVERED_TRIPLET_PORT_IMPL` | `coupledTriplets` 声明了不存在的文件 / 指定接口存在未登记进三元组的实现类 | 修正路径或将新实现的适配器补登进 `coupledTriplets` |
| `INVALID_E2E_HARNESS` / `MISSING_E2E_HARNESS` | `flows/*.md` 中 `e2e_harness` YAML 缺必填键（`flow_id` / `mandatory_gates[].id` / `required_trace_key`）或开启强制项后缺失 | 按规范补齐 `e2e_harness` 块 |
| `WATERMARK_OUT_OF_SYNC` | `--check-watermark` 时水位失配 | 见下方 `sync --advance-watermark` |

警告：`ANCHOR_DENSITY`（清单式刷覆盖）、`NODE_SIZE_BLOAT`（单节点超过 `maxNodeLinesWarn`，跑 `cotouch prune` 拆分或瘦身）、`TRANSIENT_STATUS_IN_LONG_TERM_NODE`（长期节点混入瞬时交付状态）、`REVIEW_DATE_MISSING` / `REVIEW_OVERDUE`（临时状态缺 `review_by: YYYY-MM-DD` 或已过期）、`UNUSED_SUPPRESSION`（删掉）、`ROUTE_PARSE_SKIPPED`（非字面量动态路由，扫描器不猜）、`DUPLICATE_SIMPLE_CLASS_NAMES`（同名类按简单类名锚点有歧义）。

### `sync --advance-watermark` 与 `sync --status`

| 拒绝原因 | 修复 |
| --- | --- |
| `STRICT_VERIFY_FAILED` | 先让 `verify --strict-100` 通过 |
| `DEGRADED_RUN` | 兄弟仓缺失，不能推进 |
| `STALE_IMPACTED_NODES` | 列出的节点受改动影响但内容没变：更新节点，或逐个 `--ack 节点=理由` |
| `GATE_CHANGED_REQUIRES_REPIN` / `BOOTSTRAP_REQUIRES_REPIN` | 引擎/薄封装/原生门禁变了（或首次 v2 推进）：**先取得用户批准**，再 `--repin-gate "谁批准+原因"` |
| `WEAK_ACK_REJECTED` / `WEAK_ACK_REASON` / `DUPLICATE_BULK_ACK` | `--ack` 理由过短/敷衍或批量复制同一句理由；逐节点写清具体业务原因 |

`sync --status` 备注：`LEGACY_STATE`（旧版写的水位，需迁移）、`BASE_UNREACHABLE`（base 提交不可达，只影响受影响清单，不影响对齐判定）。
