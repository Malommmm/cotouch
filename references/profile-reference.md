# `project-profile.json` 参考与指纹规范 v1

> **适用范围（Level-1/2 契约保险箱）**：本文档仅适用于启用了 `docs/cotouch/` 持久化治理目录的仓库；日常 95% 零配置用户请直接查阅 [`docs/guide-zero-config.md`](../docs/guide-zero-config.md)。

位置：`<graphDir>/_meta/project-profile.json`（它本身属于图谱内容指纹，改了就要重新推进水位）。
没有 profile 时引擎直接报 `PROFILE_MISSING`，**不会**回退到任何项目默认值。

## 1. 配置项

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `schemaVersion` | 2 | 高于引擎支持版本时报 `PROFILE_TOO_NEW` |
| `projectName` | "" | 用于 graph.html 标题 |
| `graphDir` | `docs/cotouch` | 图谱目录（自动从监控树豁免） |
| `engineDir` | null | vendored 引擎目录；其 `*.py/*.html/*.json` 计入门禁指纹并自动豁免 |
| `gateFiles` | [] | 薄封装、原生门禁测试等；计入门禁指纹并自动豁免 |
| `monitoredDirs` / `monitoredFiles` / `monitoredExtensions` | — | 监控树范围。**不要放进度/待办这类状态文档**，否则水位频繁失效 |
| `exemptPrefixes` | [] | 额外豁免前缀 |
| `watermarkMode` | `"strict-tree"` | 水位模式：`"strict-tree"`（全监控源码逐字节哈希，适合单兵/强管控）或 `"structural"`（团队 PR 零冲突模式：仅锁定端点、前端路由、表/列、DTO 字段、Store、写边与 TLA+ 契约表面及 `structuralExtensions` 契约文件） |
| `structuralExtensions` | `[".sql",".prisma",".tla",".bpmn",".docx"]` | `watermarkMode="structural"` 时由零进程原生门禁直接做字节指纹校验的契约文件后缀 |
| `siblingRepos.<alias>` | — | `path`、`readOnly`、`optional`、`srcBase`（锚点与覆盖规则的相对根）、`monitoredPrefixes`（只有这些前缀的提交才算失配）、`routes`（`files` glob + `keyPattern`/`pathPattern`，用于校验 `*-route` 锚点） |
| `anchorRepos` | `{"web":"web","adm":"admin"}` | 锚点前缀族 → 兄弟仓别名 |
| `requireSiblings` | true | strict 下缺失必需兄弟仓即 `SIBLING_UNAVAILABLE`（fail-closed） |
| `frontendUrlStripPrefixes` | [] | 前端调用 URL 归一化时去掉的网关前缀 |
| `frontendRoutes` | `{}` | 可选 `{"files": ["**/router/**/*.ts"]}` 覆盖主仓声明式前端路由扫描范围 |
| `radar` | ①–⑩ | `[{id, name}]`；`radarNodePrefixes` 下的节点必须逐项以列表/表格行出现，`N/A` 必须带 `(理由)` |
| `radarNodePrefixes` | `["lineage/"]` | 需要雷达的节点目录 |
| `portPathMarkers` | `["/api/", ".api."]` | `@be-port` 必须位于这些路径 |
| `tla` | — | `dirs`、`invariantPrefix`（默认 `Inv_`）、`excludeNameContains`、`stateIndex`（可选：文件→模型映射） |
| `slugExpansions` | {} | `{type}` 等占位符展开 |
| `database` | — | `docFiles`（Markdown 字典）、`migrationDirs`（按版本号自然排序执行 CREATE/ALTER ADD/DROP/RENAME/DROP TABLE）、`extraTables`（引擎自管表） |
| `docxBases` | [] | 模板锚点可写成相对这些目录的路径 |
| `forbiddenApiPatterns` | `["/*","/**"]` | 禁止的过宽 `@be-api` 通配 |
| `customAnchors` | {} | `{kind: {pattern}}`，按正则全匹配校验（如 `endorse-scope`） |
| `endpointScan` | `include ["**"]` | 路由扫描范围 |
| `stateArchetypes` / `hotspotExclude` | 引擎默认 | 覆盖状态机原型正则 / 排除上游模块 |
| `coverage` | [] | 覆盖率规则，见下 |
| `suppressions` | [] | `{code, target(glob), reason, owner, expires}`，全部必填；过期即报错且失效；未命中会警告 |
| `ledger` / `ambiguousIdPattern` | `ledgers/pending-and-drift-ledger.md` / `AMB-[0-9]{3,}` | `[AMBIGUOUS:AMB-001 ...]` 必须带 ID 且在账本中出现 |
| `ruleIdPattern` / `requireStructuredRules` | `RULE-[A-Z0-9][A-Z0-9_-]{2,}` / `false` | 结构化真相规则表行校验正则与是否强制要求 `radarNodePrefixes` 节点包含规则表 |
| `rejectWeakAcks` | `false` | 为 `true` 时将过短/敷衍或批量重复的 `--ack` 升级为推进阻断（`WEAK_ACK_REJECTED`） |
| `enforceReviewDates` | `false` | 为 `true` 时将长期节点或 `RULE-*` 行上缺失/过期的 `review_by`（`REVIEW_DATE_MISSING`、`REVIEW_OVERDUE`）升级为强阻断错误 |
| `maxNodeLinesWarn` | `250` | 非账本节点超过该行数时触发 `NODE_SIZE_BLOAT` 警告（设为 `0` 关闭） |
| `preset` | — | `init --preset` 生成时记录的技术栈预设名称（说明性字段） |
| `anchorDensityWarn` | 1.0 | 锚点/行 超过阈值时警告（清单式刷覆盖） |
| `pathExcludePrefixes` | `["ledgers/"]` | `query --path` 不经过的枢纽节点 |
| `exportHtmlOnAdvance` | `true` | `sync --advance-watermark` 成功后是否自动刷新 `_meta/graph.html` |
| `eval` | 见引擎 | 历史回放评测参数：`include`、`exclude`、`extensions`、`broadNodePrefixes` |
| `triage` | 见引擎 | `t0Globs`、`t0Except`、`t2Globs`、`t2WhenNodeHasTla`、`t2WhenStateHotspot`、`t2WhenSiblingChanged`、`actions` |

## 2. 覆盖率规则（`coverage[]`）

公共字段：`id`、`code`（默认 `UNCOVERED_<ID>`）、`repo`（`primary` 或兄弟仓别名；兄弟仓规则的路径相对其 `srcBase`）、
`include`/`exclude`（glob，支持 `**`）、`anchors`（哪些锚点类型算覆盖）、`ignore`（键白名单）、`groups`（`{组名: 键前缀}`，每组至少覆盖一个）、
`coverage: "text"` + `patterns`（`{key}` 文本提及即算覆盖，用于包名等）。

| `type` | 键 |
| --- | --- |
| `files`（默认） | `key`: `stem` / `name` / `bpmn` / `relpath`（配 `keyBase`） |
| `list` | `values` |
| `regex` | `file` 中 `pattern` 的捕获组（可先用 `blockPattern` 截取） |
| `dirs` | `path` 下的直接子目录名 |
| `endpoints` | 扫描到的端点 `METHOD /path`（按端点所在文件过滤） |
| `endpointControllers` / `mapperXmls` | 控制器类名 / Mapper XML 键 |
| `dbDocTables` / `dbViews` | 数据字典表 / 迁移中的视图 |
| `feRoutes` / `feStores` | 主仓前端页面路由（默认匹配 `@fe-route`） / 前端全局 Store（Pinia/Zustand/Redux，默认匹配 `@fe-store`） |
| `tla` | 每个 `.tla` 与（`requireAllInvariants`）每个不变量 |

## 3. 指纹规范 v1（Python 引擎与原生门禁必须逐字节一致）

1. 文件筛选：路径任一段以 `.` 开头、文件名以 `~$` 开头、或任一目录段为 `target`/`node_modules`/`__pycache__` 时跳过。
2. 路径为仓库根相对 POSIX 字符串，按码点排序。
3. 单文件摘要：读取字节，除 `.docx`（大小写不敏感）外把 CRLF 换成 LF，取 sha256 hex。
4. 指纹 = 对每个文件依次喂入 UTF-8 的 `rel + "\0" + digest + "\n"` 后取 sha256 hex。
5. 三个集合：
   - **monitored**：`monitoredDirs` 下扩展名命中且未豁免的文件 ∪ 存在的 `monitoredFiles`；豁免 = `exemptPrefixes` + `graphDir/` + `engineDir/` + `gateFiles`。
   - **graphContent**：`graphDir` 下 `.md/.json`，排除 `_meta/graph-state.json`、`_meta/code-graph.json`、`_meta/scan-cache.json`。
   - **gate**：`engineDir` 下 `.py/.html/.json` ∪ 存在的 `gateFiles`。
6. 一致性：`engine/cotouch/fingerprint_vectors.json` 是共享测试向量，原生门禁必须跑通。

## 4. `graph-state.json`（schema 2）

`engine{name,version,fingerprintAlgo}`、`repos.primary{baseCommitSha(仅溯源),monitoredTreeFingerprint,dirtyAtAdvance}`、
`repos.<alias>.lastSyncedSha`、`graphContentFingerprint`、`gateFingerprint`、`gateFileDigests`、`nodeHashes`、
`lastAdvance{impactedNodes,updatedNodes,acks}`、`gateHistory[]`（每次 repin 的理由，保留 20 条）。
对齐判定只看内容指纹（rebase/squash/amend 导致 base 不可达不会误报失配）；兄弟仓只看 `monitoredPrefixes` 内的提交。
