# Changelog

## 5.0.0 — 2026-12-29

Rewrite `cotouch` into a **100% offline native Rust single-binary workspace (`crates/cotouch-core` + `crates/cotouch-cli`)**, retire the legacy 50k-LOC Python regex engine, unify all 7 package/plugin manifests on `5.0.0`, and ship dual-channel `pip` (`maturin` `bindings = "bin"`) + `npx` (`@cotouch/cli-*`) distribution (zero LLM calls, zero outbound network traffic, strict `root-only` default scope, frozen `gates/fingerprint_vectors.json` SHA-256):

- **Native Rust CPG, Giant-Page Slicer & Requirement Timeline**:
  - `cotouch slice`: Full-Page Structural Skeleton TOC (`<=85` lines) + 1–2 hop field-sensitive coupled regions across Vue 2/3, Svelte 4/5 Runes, React/TSX, and uni-app (`pages.json` + `#ifdef` + `uni.request`). Deterministic 3,200-line Vue SFC compresses to 15 lines (`99.53%` compression, `56.09ms` warm CLI median / `67.93ms` p95).
  - `cotouch brief` / `cotouch status` / `cotouch check`: PPR+BM25 blast radius, same-table bypass writers, affected tests, path trace (`--to`), deterministic `HIGH` contract rules (`TAURI_ARG_MISMATCH`, `FE_ORPHAN_API`, `DTO_FIELD_MISSING`, `SQLX_SCHEMA_DRIFT`, `UNBOUND_MAPPER_XML_METHOD`, `DDL_COLUMN_UNSYNCED`, `ENTITY_FIELD_UNSYNCED`, `STORE_MEMBER_MISSING`, `PERMISSION_CODE_UNSYNCED`, `SERVER_ACTION_BROKEN`), and `MEDIUM` advisories (`BYPASS_WRITER_UNTOUCHED`, `ENUM_CONSUMER_UNTOUCHED`, `STORE_BYPASS_MUTATOR_UNTOUCHED`, `EVENT_CONSUMER_UNTOUCHED`, `CACHE_CHANNEL_UNTOUCHED`, `SIBLING_OVERRIDE_ASYMMETRY`, `COHORT_AUTH_ASYMMETRY`, `SPRING_PROXY_SELF_INVOCATION`, `LOMBOK_BOOLEAN_IS_WIRE_DRIFT`, `JACKSON_FORMAT_CONFLICT`, `JS_PRECISION_LOSS_RISK`, `COCHANGE_REMINDER`).
  - `cotouch timeline` & compaction-immune `[cotouch ledger]`: human-confirmed versioned requirement evolution anchored to files/regions, on-demand region Git history, and automatic `[cotouch ledger]` footer appended on every `cotouch mcp` tool call and `SessionStart(compact)` / `Stop` hook.
- **Modular Multi-Stack AST Extractors (`< 500` LOC each)**: Rust (Axum, SQLx, Postgres migrations, OpenAPI, Tauri, `.proto`), Java/Kotlin (Spring MVC & AOP, MyBatis/MyBatis-Plus XML & `<include>`, JPA, SQL DDL), Python (FastAPI, SQLAlchemy, Flask, Django), Go (Gin/Echo/Fiber/Chi, GORM, gRPC `.proto`), TypeScript/JS (`oxc` parser/resolver, Next.js App Router & Server Actions, Prisma, Drizzle, Zod, Pinia/Zustand), Vue, Svelte 4/5 Runes, uni-app, and gateway rewrites (Nginx / Spring Cloud Gateway / Vite).
- **Offline Multi-Lane HTML Dashboard (`cotouch export`)**: zero-CDN single-file HTML CPG & checklist dashboard verified at `1440x900`.
- **Legacy Cutover, Unified Manifests & Dual-Channel CI/CD**:
  - Retired legacy Python regex engine, `pre-search` (`Grep|Glob`) hook, and duplicate skill manifests; consolidated onto single canonical `skills/cotouch/SKILL.md` (all links `https://`) and `hooks/hooks.json` (`post-edit`, `stop`, `session-start` with offline `command -v cotouch` guard).
  - Synced all 7 manifests (`Cargo.toml`, `pyproject.toml`, `npm/cotouch/package.json`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `gemini-extension.json`) to `5.0.0`, added `npm/scripts/stage-platform-packages.mjs`, switched `Dockerfile` to multi-stage Alpine Rust (`ENTRYPOINT ["cotouch", "mcp"]`), updated `.github/workflows/{ci.yml,publish-pypi.yml}`, and rewrote `<160`-line bilingual READMEs.
- **Measured `v5.0.0` Benchmarks**: `10/10` omission faults caught & `0/6` false alarms (`F1 = 1.0000`); `0/80 (0.0%)` `--strict` HIGH false blocks on `mall` + `RuoYi-Vue-Plus` (`3.8%` MEDIUM) and `0/93 (0.0%)` adding `realworld-axum-sqlx` (`3.2%` MEDIUM); `6/6` real-repo adversarial faults caught & `0/7` false alarms (`13/13` passed); `ruoyi-vue-pro` (8,653 files / 212k edges) full `--all` check in `4.43s`.

## 4.0.0 — 2026-12-28

升级为**自进化跨层契约引擎（Self-Evolving Cross-Layer Contract Engine）与 44 模块平铺无环架构（L0–L15 DAG）**，同时裁撤 `v1/v2` 历史兼容命令行壳（严格保持纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 本地离线、不改动 `Fingerprint Spec v1`、`--strict` 0.0% 启发式误拦；143 项单元测试 + Python/Node 原生门禁 + 10 故障遗漏基准 `10/10` 捕获 / `0/6` 误报全绿）：

- **平铺无环引擎重构与 `v4.0.0` 历史兼容入口统一裁撤（`engine/cotouch/*` + `cli.py` + `verify.py`）**：
  - 将原 `contracts.py`（6,038 行）与 `check_diff.py#run_check_diff`（2,536 行）拆分为 `contracts_{common,jvm,py,ts}.py`、`diff_git.py`、`check_diff_rules.py`、`audit_core.py`、`lexical_core.py`、`flags_store.py`、`session_state.py`、`runtime.py` 等 44 个平铺模块（完整兼容 `vendor` 单目录平铺拷贝协议与 8 个 Python 模块门面重导出），消除全部 3 组函数内延迟导入环（`import-cycle: 3 -> 0`，`watermark.py` 0 字节改动）。
  - 统一裁撤 `v1/v2` 遗留 CLI 兼容别名：移除 `scripts/deep_graph_cli.py`、`verify --batch`、`install-hooks`（统一为 `cotouch setup`）与 `export-html`（统一为 `cotouch export`）。
- **自进化闭环一 — 在线经验贝叶斯 PPR 校准、真二部图 2-hop 1-WL + 分域 BH-FDR 与免鉴权识别（`adaptive.py` + `scan.py` + `query.py` + `brief.py`）**：
  - 基于同仓与显式 `--peer` 跨仓 Git 共改历史自动校准 PPR 边权重（持久化至 `.git/cotouch.sqlite` `STORE_SCHEMA_VERSION = 4`）。
  - 升级为真二部图 2-hop 1-WL 结构同群聚类（特征屏蔽防标签自泄漏）+ 分域 Benjamini-Hochberg FDR（`q <= 0.05`）+ 1 行反事实 `witnessDiff`（`WL_TOPOLOGICAL_DEVIATION` `MEDIUM`）；内置 1 跳写表效应着色与显式公开免鉴权识别（`@PermitAll`、`@Anonymous`、`@AnonymousAccess`、`@SaIgnore`、`@TenantIgnore`、Spring Security `.permitAll()`、FastAPI/DRF `AllowAny`、NestJS `@Public`）。
- **自进化闭环二 — SQLite `lastMinedSha` 增量游标、生命周期 CEGIS + 跨层 ROSE 与生存淘汰（`evolve.py` + `store.py` + `hygiene.py`）**：
  - SQLite `v3 -> v4` 原地无损迁移（单 `BEGIN IMMEDIATE` 事务防多进程冷启动竞态），新增 `lastMinedSha` 增量游标（深冷启动 `600/300` 基线 + 秒级增量扫描 + `rebase`/`amend` 安全回退）。
  - 支持符号/hunk 作用域触发、`git log --name-status` 历史生命周期回放（消除 `HEAD` 幸存者偏差）、非编译跨层限定 ROSE 共变挖掘（解锁 Squash-Merge 仓库）与指数遗忘因子遥测衰减；保持双层存储（后台 `post-commit` 写 SQLite 零脏文件，`setup`/`sync` 物化 `.cotouch/learned-rules.json` 并保留 `DISABLED`/`RETIRED` 墓碑防复活）。
- **自进化闭环三 — 语法引导对抗变异模糊测试与反例语料回放（`fuzz_harness.py`）**：内置 Java 15+ 文本块、字符字面量（含 `'"'`/`')'`/`';'`）、`8000` 字符堆叠注解及 TS/Vue 敌意变异生成器、Zeller `ddmin` 最小反例收缩器与失败语料持久化自动回放。
- **跨栈语义谓词摘要与跨层静默缺陷守卫套件（`guards.py` + `contracts_*` + `audit_core.py` + `check_diff_rules.py`）**：
  - **跨栈轻量谓词摘要（`IMPLICIT_PREDICATE_FILTER_MISMATCH` `MEDIUM`）**：提取前端常量/`const` 字面量 `boundParams`，对齐后端 ReqVO → MyBatis XML `<if test>` / `<choose><when>`、Java Wrapper 与 Python ORM 条件分支，捕获合法布尔/枚举实参触发的隐式过滤。
  - **跨语言枚举门控、Jackson 格式与只读仓滞后对账**：新增 `ENUM_FRONTEND_GATE_UNTOUCHED` / `ENUM_FRONTEND_DISPATCH_GAP`、`JACKSON_FORMAT_DESERIALIZER_CONFLICT` / `JACKSON_FORMAT_SERIALIZER_CONFLICT`、以及 `shape-check --since-watermark` / `READONLY_SIBLING_LAG_OVERLAP` / `READONLY_SIBLING_LAG_TRIPLET_DRIFT`。
  - **生产静默故障守卫**：新增 Lombok `boolean isXxx` 线别名与 `@Accessors` 风险（`LOMBOK_BOOLEAN_IS_WIRE_DRIFT` / `LOMBOK_ACCESSORS_JACKSON_RISK`）、`Long`/`BigInteger`/`BigDecimal` → TS `number` 53 位精度丢失（`JS_PRECISION_LOSS_RISK`，自动豁免 `ToStringSerializer` 与全局字符串序列化配置）、Spring 同类 `this.` 自调用绕过 AOP 代理（`SPRING_PROXY_SELF_INVOCATION`）及局部有界 `Result<?>` def-use 折叠。

## 3.10.0 — 2026-12-23

聚焦**6 类通用零 Token 静态契约与对称性守卫（Rules A–F）**与**可选图谱 `e2e_harness` 门禁校验**，填补前后端权威动作裁决漂移、同基类/同接口兄弟不对称、Badge-List-Action 耦合漏改、共享版本切面连续写自冲突、过窄前置守卫真子集、Vue `<Teleport>` 静态层级遮挡与双读模型投影脱节 6 大真实漏检盲区（严格保持纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 本地离线、不改动 `Fingerprint Spec v1`、`--strict` 0% 启发式误拦；98 项单元测试含对抗/Tree-sitter 开关一致性/SQLite 热缓存往返守卫 + Python/Node 原生门禁 + 10 故障遗漏基准 `10/10` 捕获 / `0/6` 误报全绿）：

- **规则 A — 前端未消费后端权威动作/身份字段（`LEGACY_STATUS_PREDICATE` `MEDIUM`，`guards.py` + `contracts.py` + `audit.py` + `check_diff.py`）**：当后端分页/详情 DTO 暴露 `identity` / `actions` / `canApprove` 等权威裁决字段（支持 `auditPolicies.authorityFields` 自定义扩展）时，检测绑定该接口的 Vue/TS 视图与 Composable 是否仍凭本地 `status === '...'` + 权限守卫推断审批/操作按钮，严格隔离 `<template>` 与 `<script>` 注释并过滤普通管理页误报。
- **规则 B — 同基类/同接口兄弟对称性矩阵与枚举分发缺口（`SIBLING_OVERRIDE_ASYMMETRY` / `SIBLING_IMPL_PATTERN_ASYMMETRY` / `ENUM_DISPATCH_COVERAGE_GAP` `MEDIUM`，`guards.py` + `contracts.py` + `brief.py` + `audit.py` + `check_diff.py` + `agent_hooks.py`）**：
  - 自动构建抽象模板类（含 2 跳中间抽象基类、`Boolean.FALSE`/`false` 归一化）钩子覆写矩阵与同接口（含 3 跳间接实现）兄弟协作调用矩阵，高亮少数孤立子类及其覆写的旧钩子；`brief`（含通过调用方反查）自动免折叠并置顶最多 2 个孤立子类，`check-diff` 同时捕获新增孤立子类与仅改 Enum 未同步 `Map.of`/`Map.ofEntries` 注册表的缺口。
  - 枚举常量解析全面兼容字符串/字符字面量（`')'`、`';'`）、Java 15+ 文本块（`"""..."""`）与嵌套注解参数。
- **规则 C — 显式声明的耦合契约三元组与端口覆盖门禁（`COUPLED_TRIPLET_UNSYNCED` / `COUPLED_TRIPLET_READONLY_PEER` + `DEAD_TRIPLET_MEMBER` / `UNCOVERED_TRIPLET_PORT_IMPL`，`guards.py` + `check_diff.py` + `verify.py` + `profile.py` + `schemas/project-profile.schema.json`）**：支持在 `project-profile.json` 声明 `coupledTriplets`（如角标计数 × 列表查询 × 按钮动作）与 `portTripletCoverage`；改动过滤/权限/状态有效代码（忽略注释/日志/删除文件，按标识符与驼峰词边界匹配，严格同仓防跨仓同名撞车）时，对可写 `strict: true` 对端报 `HIGH`，对 `readOnly: true` 兄弟仓自动降级 `MEDIUM` 提示出回执不死锁；`verify` 严格校验成员路径（含拼写错误兄弟别名拦截）与接口实现 100% 覆盖。
- **规则 D — 共享写版本切面多步连续写自冲突（`SEQUENTIAL_WRITE_VERSION_DRIFT` `MEDIUM`，`guards.py` + `contracts.py` + `scan.py`）**：合并 Spring 类级与方法级守卫注解并关联 AOP 切面，识别同一前端事件链（含 `await a(); return b();` 与 `beforeWrite` 回调，排除互斥 `return`/多回调字面量/读前缀辅助函数与 `advanceVersion = false` 豁免）未刷新上下文连续调用两个共用版本递增守卫的写接口。
- **规则 E — 规范化/投影函数前置守卫过窄真子集（`NARROW_CALL_GUARD_SUBSET` `MEDIUM`，`guards.py` + `channels.py`）**：基于字符串/文本块安全的键集合提取与调用对分析（支持同类、静态工具类及 Spring 小写注入字段调用），当前置布尔守卫检查的键集 `S'` 是目标规范化/投影函数处理键集 `S` 的真子集（`S' ⊂ S`）时输出精确未覆盖键清单。
- **规则 F 与 `e2e_harness` 门禁（`TELEPORT_STATIC_ZINDEX` / `DEPRECATED_ENDPOINT_PROJECTION_HINT` / `multiReadProjections` / `INVALID_E2E_HARNESS` / `MISSING_E2E_HARNESS`，`guards.py` + `brief.py` + `audit.py` + `verify.py` + `mcp_server.py` + `cache.py`）**：检测 Vue `<Teleport to="body">` 硬编码静态 `z-index`（CSS 与行内样式，支持 `:style="{ 'z-index': z }"`/`useZIndex` 豁免）、`auditPolicies.endpointReplacements` 废弃投影端点提示、`brief`/`mcp_server`/`pre-edit` 钩子输出写表独立读模型/快照投影，以及 `flows/*.md` 可选 `e2e_harness` YAML 块结构校验（缓存格式升至 `CACHE_FORMAT_VERSION = 31` / `FILE_RECORDS_FORMAT_VERSION = 23`）。

## 3.9.0 — 2026-12-15

聚焦**新手 10 秒零准备体验**与**用户全局 git 配置导致 `check-diff` 静默漏报的修复**（严格保持纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 本地离线、不改动 `Fingerprint Spec v1`；90 项单元测试 + Python/Node 原生门禁 + 10 故障遗漏基准 `10/10` 捕获 / `0/6` 误报全绿）：

- **新手一键体验（`cotouch demo`）与 README 首屏重写**：新增零准备、100% 离线的交互演示命令 `cotouch demo`（在一次性临时前后端项目中真实触发跨层漏改拦截并自动清理，支持 `--keep` 保留目录试用，不碰用户文件与全局 git 配置，按系统语言自动输出中文或英文），配套中英文终端演示 GIF（`assets/demo.gif` / `assets/demo-en.gif`，可用 `scripts/record_demo_gif.sh [zh|en]` 重录）并重写中英文 `README` 首屏，将“代码不出本机”与 10 秒体验前置。
- **修复：全局 `diff.noprefix` / `diff.mnemonicPrefix` 导致 `check-diff` 静默漏报（`check_diff.py` + `evo.py`）**：所有解析补丁文本的 `git diff` / `git log -p` 调用显式固定 `--src-prefix=a/ --dst-prefix=b/`（并补齐 `--no-color --no-ext-diff`），新增永久守卫测试禁止遗漏这些参数。

## 3.8.0 — 2026-12-14

聚焦**严格 `root-only` 默认安全边界与显式 `--peer` 持久化**、**大型 Spring Boot 项目长返回语句/Lambda 控制器防漏扫（P0）**、**全仓 Windows 中文代码页（CP936/GBK）UTF-8 免疫**及**门面文档物理分家瘦身**（严格保持纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 本地离线、不改动 `Fingerprint Spec v1`；76 项单元测试含全仓 AST/文档/版本一致性守卫 + Python/Node 原生门禁 + 10 故障遗漏基准 `10/10` 捕获 / `0/6` 误报全绿）：

- **严格 `root-only` 默认作用域与显式 `--peer` 全端持久化（`cli.py` + `mcp_server.py` + `audit.py` + `assist.py` + `agent_hooks.py` + `SECURITY.md`）**：
  - **裸仓零越界读取**：所有裸调 CLI 与 MCP 请求默认严格限制在 `--root` 仓库目录内（`siblingRepos = {}`），彻底移除未授权时对父目录 `root.parent`（`../*`）兄弟仓库及父级 `.cotouch/contract-registry.json` 的自动探测与外部路径 `stat()` 读取，满足插件市场最小权限工作区信任边界。
  - **显式 `--peer` 一次绑定永久生效**：前后端分离双仓与多仓项目在 `cotouch setup --peer ../<fe-repo>`（或显式授权 `--discover-peers`）激活时，自动把 `--peer "<path>"` 持久化写入 `.claude/settings.local.json` 钩子、6 端 `always_on` 常驻规则、各 IDE `mcp.json` / `.codex/config.toml`（`cotouch mcp --peer` 默认参数）以及 Git `pre-commit` / `post-commit` / `post-checkout` 钩子；同时改进 `cotouch setup --uninstall`，自动清理卸载后遗留的空受管 IDE 配置目录。
- **Spring Controller 路由解析器防漏扫与定界符加固（P0，`scan.py`）**：
  - 修复 `_infer_raw_result_dto_types` 中 `_RAW_RESULT_RETURN_RE` 220 字符非分号截断缺陷：改为前瞻匹配至 `(?=\()` 并复用 `_balanced_end()` 精确提取任意长度的平衡圆括号体，完整支持 >220 字符跨行嵌套构造器与含 `;` 的 Stream Lambda（既不抛出 `Unterminated Java delimiters` 丢弃整类 Controller，又能从长表达式与 Lambda 中正常推断 `inferredResponseTypes`）。
  - 双层异常隔离与 Java 15+ 语法补齐：在 `_infer_raw_result_dto_types` 与 `parse_spring_controller` 双层隔离 `ValueError`，确保辅助 DTO 推断绝不连坐中断已确认的路由提取；为 `_TOKEN`、`_STRING`、`_literal` 与 `_balanced_end` 补齐 Java 15+ 文本块（`"""..."""`）识别，为 `_split_args` 补齐单引号字符字面量（如 `','`、`')'`）跳过。
- **全仓子进程 UTF-8 显式声明与永久 AST 守卫（`cli.py` + `audit.py` + `check_diff.py` + `common.py` + `tests/` + `benchmarks/`）**：
  - 全局补齐仓库内全部 9 处带 `text=True` 的 `subprocess.run` / `check_output` 缺失 `encoding="utf-8"`（及 `common._git()` 的 `errors="replace"`），根治中文 Windows（CP936/GBK）下的 `UnicodeDecodeError`；新增全仓 AST 不变量单测永久禁止无显式 `encoding=` 的文本态子进程调用。
- **门面文档瘦身、二级指南物理分家与维护者宪章（`README*` + `docs/` + `skills/` + `references/` + `AGENTS.md` + `CLAUDE.md`）**：
  - 中英文首页 `README.zh-CN.md` / `README.md` 从 372 行（45 KB）精简至 128 行（12 KB）以内，拆出日常零配置全指南 `docs/guide-zero-config.md`（95% 用户）与高危核心域契约保险箱专册 `docs/governance-vault.md`（5% 可选 Level-1/2）；上下翻转 `references/error-codes.md` 将 `check-diff` / `shape-check` / `blindSpots` 置顶。
  - 提纯主技能 `skills/cotouch/SKILL.md` 为 65 行纯英文 Level-0 日常防漏改指令（治理维护统一归入 `cotouch-curate`），同步 `bundled_skills/` 字节级一致；新增根目录 `AGENTS.md` 与 `CLAUDE.md`（`@AGENTS.md` 单一事实源）维护者宪章，并在 `tests/test_engine.py` 固化 README 行数/相对链接、`bundled_skills` 字节一致性、`vally` HTTPS 外链与 6 文件版本号一致性守卫。

## 3.7.0 — 2026-12-14

聚焦**零记忆触发体验、PyPI 一条龙闭环安装、离线图谱渲染重构与 4 套真实开源脚手架硬伤修复**（严格保持纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 本地离线、不改动 `Fingerprint Spec v1`；74 项单元测试 + Python/Node 原生门禁 + 10 故障遗漏基准 `10/10` 捕获 / `0/6` 误报全绿）：

- **零记忆被动护航与 PyPI 一条龙闭环安装（`agent_hooks.py` + `cli.py` + `lexical.py` + `hooks/hooks.json` + `scripts/cotouch_hook.py` + `pyproject.toml` + `skills/`）**：
  - **PyPI 内置 `SKILL.md` 与 `cotouch setup` 一次闭环**：将 3 份 `SKILL.md` 同步打包进 `engine/cotouch/bundled_skills/`，运行 `uv tool install cotouch`（或 `pip install cotouch`）后在项目根目录跑一次 `cotouch setup`，一次性写齐 6 端极简 5 行 `always_on` 常驻规则（Cursor / Windsurf / Antigravity / `CLAUDE.md` / `AGENTS.md` / Copilot）、Claude Hooks、MCP、Git Hooks 与各端 `SKILL.md`（支持 `--no-rules` / `--no-skills` / `--no-warmup` / `--uninstall` 干净撤销），并在首次冷扫预热 `.git/cotouch.sqlite` 后打印 4 行激活回执单。
  - **非阻断 `pre-search` 图谱增广与 `SessionStart(compact)` 压缩恢复**：默认模式（不加 `--strict`）在 AI 执行 `Grep`/`Glob` 或 `rg` 时静默从本地 `.git/cotouch.sqlite` FTS5 + 图谱注入 3–5 条精简关联线索（`try_enrich_query_from_store`），零打断、同会话去重；新增 `SessionStart(compact)` 钩子在长对话上下文压缩后自动补回护栏提醒；同步内置插件级 `hooks/hooks.json` 与 fail-safe 启动器 `scripts/cotouch_hook.py`。
  - **新增 `cotouch auto` 零记忆智能入口与 3 层 Skill 自动回退**：按工作区状态与输入形态自动分流至 `check-diff` / `shape-check` / `brief` / `locate`；全部 3 份 `SKILL.md` 升级为 `cotouch` → `<plugin-root>/scripts/cotouch_cli.py` → `uvx cotouch` 三层自动探测（并给 `cotouch-curate` 加上 `disable-model-invocation: true`）；清理遗留 `deep-graph` / `domain-graph` 历史别名，聚焦单一 `cotouch` 品牌入口。
  - **`run_doctor` 默认对齐 Level-0 零文档体验（`assist.py`）**：对普通及前后端分离双仓项目默认返回 `LEVEL_0_ZERO_DOC`（`recommendedLevel: 0`、`recommendedCommand: "cotouch setup"`），仅在已有 `docs/cotouch/` 或 TLA+/超大规模高状态机热点时提示可选 Level-1/2 CI 门禁。
- **主流开源脚手架兼容性与对称守卫加固（`gateway.py` + `check_diff.py` + `lexical.py` + `contracts.py` + `scan.py` + `channels.py` + `audit.py`）**：
  - **Axios / Fetch / OpenAPI `baseURL` + `.env` / `config/*.env.js` 前缀补全与子包隔离**：自动解析 `axios.create({ baseURL })`、`axios.defaults.baseURL`、`createAlova`、`ky`、`OpenAPI.BASE` 配合 `.env*` 与 Vue CLI 2 `config/dev.env.js`（字符串安全去注释保留 `http://`/`https://`/`//` 协议相对字面量与多行三元表达式，忠实还原 `/admin` + `/admin/list` → `/admin/admin/list` 拼装），提取路径前缀并按仓库与 Monorepo 子包严格隔离（`scopeRepo`/`scopeDir`），与 Vite → Nginx → Gateway 多跳重写链无缝串联，根治 `vue-element-admin` / `litemall` 体系路由失配。
  - **`check-diff` 对称前端 404/405 拦截（Rule 11b `FRONTEND_ENDPOINT_ORPHANED`）**：修改前端 API 文件把原本命中的后端 URL 或 HTTP 动词改坏为 404 孤儿 / 405 方法冲突时直接触发 `HIGH` 阻断（支持精确/重写路径与分离双仓剥离前缀双层匹配）；前后端同步改名、第三方外链与静态资源保持 `0%` 误报。
  - **`UNMODELED_BRIDGE_TERMS` 深度降噪**：桥接词抽取前剥离 Java/Python/Go/JS/TS `import`/`package` 声明行，过滤跨语言标准库/框架包名与通用成员访问（如 `this.items.toString`），并收紧 `isSpecial` 判定，只保留真正业务错误码、配置键与事件常量。
  - **Python 多模型共文件写表隔离与 Java `GET` 接口写表/权限去串台**：Python AST 按类记录 `classTables` 并追踪局部模型变量类型（如 `db_item = Item.model_validate(...)` → `session.add(db_item)`），回退写表仅映射当前文件实际导入的模型符号；Java 权限注解解析前瞻 12 行兼容多层堆叠注解（`@RequiresPermissions` + `@RequiresPermissionsDesc` + `@GetMapping`），`route-map` / `mesh` 按 handler 方法隔离权限/事件/缓存并禁止 `GET` 接口吸收无作用域整类写表。
- **离线可视化图谱 `export-html` 全面重构（`export_html.py` + `graph_template.html` + `cli.py`）**：
  - 修复 `.stage` 缺 `min-width: 0` 导致 `<canvas>` 在 1440px 下把右侧边栏挤出视口的布局崩溃，并将 `doc` 与 `swimlane` 两种模式顶栏统一收紧为严格 1440px 单行。
  - `doc` 模式升级为 5 列清晰泳道（`Capabilities / Flows / Lineage / Infra & Jobs / Ledgers`）+ 2D 碰撞检测胶囊标签 + 模式自适应筛选按钮/热点快捷跳转/默认最短路径追踪，彻底消除 703 边毛线球塌缩与 80% 标签被隐藏问题。
  - 节点胶囊支持直接点击/悬停命中，跳转改用安全的 `data-jmp` 事件委托（消除内联转义风险）；`export-html --diff` 改为内存实时增量扫描（不再读旧 `_meta/code-graph.json` 也不污染元数据）、收紧聚焦节点上限并新增红/绿/蓝三态 Diff 状态横幅。

## 3.6.0 — 2026-12-14

借鉴无向量化多跳检索（SAG2）工程思想并全面响应社区实测反馈（修复 [#6](https://github.com/Malommmm/cotouch/issues/6) 与 [#7](https://github.com/Malommmm/cotouch/issues/7)），同时完成**交互门面收纳、统一 `blindSpots` 盲区交接与 4 项同类根因架构加固**。在**严格保持纯 Python 3.10+ 标准库零依赖、0 大模型 Token、100% 离线、不改动 Fingerprint Spec v1** 的前提下完成核心升级（71 项单元测试含全引擎 AST 不变量守卫 + Python/Node 原生门禁全绿，10 故障遗漏基准保持 `10/10` 捕获 / `0/6` 误报，80 提交真实开源仓历史回放保持 `0/80` `--strict` 误拦、13 组真实故障注入 `6/6` 捕获 / `0/7` 误报）：

- **P0：图遍历防饥饿与多通道证据精排（`query.py` + `brief.py`）**：
  - **通道分桶尾槽轮转（`expand_smart_bfs`）**：在 `hop2_cap` 截断前保留高亲和力头部顺序，并将尾部槽位按 `code_structural`、`data_contract`、`async_channel`、`http_fe` 四大通道轮转交错，消除高频 DTO/VO 扇出挤死 2 跳 MQ 消费者与前端 API 调用方的饥饿问题。
  - **正交多通道二阶段证据提权（`rank_coupled_files`）**：仅当候选文件与种子存在 $\ge 2$ 个独立正交通道（物理表/XML/Store、Event/MQ、Cache/Lock、权限/配置、Spring AOP、HTTP/DTO、稀有桥接词）交叉印证时给予上限 `+20%` 的确定性提权，同时补齐 `controller`/`vo` 种子表通道反查。
  - **Top-10 局部角色多样性保底（`compose_delivered_brief_tiers`）**：限制单一匀质角色（`vo`/`service`/`other`）在 Must-Check 中的过度堆叠并严格守住旁路写手 Top-3 上限，绝不动摇 `#1`、直连 1 跳核心、旁路写手与 AOP 切面。
- **P2：单文件 SQLite 持久化底座、多 `--peer` LRU 槽位与索引局部子图引擎（新增 `store.py`，重构 `cache.py` / `evo.py` / `cli.py` / `mcp_server.py`）**：
  - **统一单文件 `.git/cotouch.sqlite`（`STORE_SCHEMA_VERSION = 2`）**：将原本分散的 4 份全量 JSON 缓存整合为单文件 SQLite（`PRAGMA journal_mode = DELETE`，零 `-wal`/`-shm` 伴生锁文件，Windows `unlink()` 安全，损坏/版本不匹配自动重建），缓存版本升至 `CACHE_FORMAT_VERSION = 30` / `FILE_RECORDS_FORMAT_VERSION = 22`。
  - **多 `--peer` LRU 扫描槽位（[#7](https://github.com/Malommmm/cotouch/issues/7)）**：在同一 `.git/cotouch.sqlite` 内新增 `scan_slots`（最多保留最近 5 个 `profile_digest` 槽位并自动晋升激活），在 `--peer fe1` 与 `--peer fe2` 之间反复切换实现即时缓存命中、告别重复冷扫。
  - **索引局部子图加载（`try_load_local_code_graph`）与行级增量 `UPSERT`**：在 `brief`、`query --writers`、`hook pre-edit` 及 MCP `cotouch_brief`/`cotouch_writers` 路径中按 SQLite 节点/边索引只加载目标周围有界 4 跳局部子图（并透传全库预计算的 `globalDegrees` 保证 Hub 阻尼、`sweepMode` 与 PPR 度归一化等价）；实测 `macrozheng/mall` 纯 SQL 局部子图加载 **13.4 ms**（全量 `54.5 ms`，**4.1×** 提速）、端到端热 `brief` 耗时降 `14.1%`，2,505 文件仓热 `brief` 耗时降 `17.4%`、`file_records` 单文件编辑仅行级更新 1 行。
- **P1：零依赖 SQLite FTS5 双语词法引擎、统计桥接词与 Agentic 多跳检索（新增 `lexical.py`，接入 `query.py` / `brief.py` / `evo.py` / `audit.py` / `cli.py` / `mcp_server.py` / `agent_hooks.py`）**：
  - **零依赖代码 + 中英双语分词器与 FTS5 增量索引**：保留精确复合业务符（`sys:user:create`、`ERR_ORDER_4001`、`/api/...`、`oms_order`）、驼峰/蛇形拆词与无词典中文 2-gram，增量收录主仓及兄弟仓代码、配置、SQL、Markdown/ADR 文档块与最近 300 条 Git 提交，运行时自动探测 FTS5 并在缺失环境无缝回退至标准库 `lex_fallback`。
  - **SAG2 纯统计桥接词与第 4 路 `[HEURISTIC]` RRF 融合（校准权重 `0.45`）**：按全库 `lex_df` 稀有度（`2 <= df <= min(12, max(6, int(0.015 * N)))`）与方法切片聚焦加权抽取稀有跨文件暗号（错误码、常量、配置键），分桥接词轮转召回；纯词法命中严格标 `[HEURISTIC]` 并仅输出 `unmodeledBridgeTerms`，绝不触发 `HOLD` 或 `--strict` `HIGH` 拦截。3 个真实开源仓严格无泄漏历史共变实测：
    - `elunez/eladmin`（Java JPA）：`MustCheck@10` **`34.05% → 36.82%`（`+2.77pp`）**，`Hybrid R@38` **`59.23% → 63.31%`（`+4.08pp`）**；
    - `macrozheng/mall`（Java MyBatis）：`MustCheck@10` **`45.70% → 47.08%`（`+1.38pp`）**，`Hybrid R@38` **`66.40% → 68.33%`（`+1.93pp`）**；
    - `Netflix/dispatch`（Python FastAPI + Vue）：`Static R@10` **`20.47% → 27.34%`（`+6.87pp`）**，`MustCheck@10` **`26.33% → 31.17%`（`+4.84pp`）**，`Hybrid R@38` **`48.15% → 53.93%`（`+5.78pp`）**。
  - **新增 `cotouch locate` 与 `cotouch search` 命令 + 10 工具 MCP `2025-11-25` 契约**：`locate "<自然语言/中文概念/错误码>"` 一键完成 FTS5 BM25 入口定位 + 确定性图谱爆炸半径交底（同时支持 `brief` 零命中自动回退并解锁 `--strict` 预搜钩子）；`search` 支持宿主 Agent 指定桥接 `terms`、`excludeFiles` 去重、`kinds` 过滤与 `--expand-bridges` 本地 2 跳扩展；MCP 服务扩展为 10 个只读工具（新增 `cotouch_locate`、`cotouch_search`）。
  - **多跳 `WHY` 历史决策检索与 `LOW_FE_EXTRACTION` 启发式补盲**：`whyContext` 自动以表/MQ/缓存/权限/稀有错误码为锚点反查全仓 ADR/文档与历史提交；`route-map` / `shape-check` 触发 `LOW_FE_EXTRACTION` 时自动附带 `[HEURISTIC]` 级别的 `heuristicFrontendCandidates` 线索（保留盲区警告，不增加 `HIGH` 误报）。
- **Spring / MyBatis-Plus 精度加固、同类根因统一收口与多仓/前端边缘修复（[#6](https://github.com/Malommmm/cotouch/issues/6) & [#7](https://github.com/Malommmm/cotouch/issues/7)，`channels.py` / `contracts.py` / `scan.py` / `audit.py` / `brief.py` / `query.py` / `assist.py` / `check_diff.py`）**：
  - **全链路方法级作用域统一（#6.1 + `brief` 对齐）**：修复 `ServiceImpl --IMPLEMENTS--> Service` 反向回弹丢失方法作用域及 Mapper/XML 回退全类表的缺陷，为 `be:xml:* -> db:table:*` 边挂全量 SQL 语句 ID `symbols`，支持 MyBatis-Plus 继承 `IService` 读写方法与 `getBaseMapper()`；抽象公共方法级下游追踪器 `collect_method_downstream` 并接入 `brief`，让 `cotouch brief "POST /order/cancelUserOrder"` 与 `Controller#method`/`Facade#method` 精准浮出同表异步/MQ 旁路写手，同时保证同 Controller 下只读 `GET` 接口零写表串扰。
  - **类内私有辅助方法 4 跳闭包传播与全引擎词边界守卫（#6.2）**：纯标准库模式补齐类内小写方法调用与 `this::` 方法引用解析，`methodWriteTables` 与 `query --writers` 升级为有界 4 跳不动点闭包；全引擎统一方法名读写启发式词边界（`is_orm_write_method` + `_PURE_READ_CALL_RE`，并新增全引擎 AST 不变量单测禁止裸 `startswith`），杜绝 `"can"` 误伤 `cancelOrder`/`cancelTimeOutOrder` 及 `deletedCount`/`savedFilter`/`updatedAt` 被误判为写表，且确保已解析的精确写表方法永远优先于名称启发式。
  - **真实计数与展示截断彻底解耦（#6.3）**：`brief` 在切片截断前保留 `aopAdvisingTotal`、`bypassWriterTotal` 与 `invisibleChannels.channelTotals`，Decision Gate 与 Markdown 均基于未截断真实总数报告并在截断时显式注明 `+N more`。
  - **无泛型 `Result<?>` / `AjaxResult` 轻量级局部 DTO 推断（#6.4）**：解析方法体 `return Result.success(vo)` 局部类型并输出 `INFERRED` 级 `RETURNS_DTO`（在 `check-diff` 中降级为 `MEDIUM`，绝不误拦 `--strict`）；无法推断的动态 `Map` 标记 `rawResponseWrapper` 并在 `blindSpots` 诚实提示。
  - **Lombok `@Data`/`@Getter`/`@Value`/`@FieldDefaults` 包级私有字段支持（#6.5）**：在类体深度 `brace_depth == 1` 精准提取无访问修饰符字段（同步覆盖 `check-diff` 字段增删比对），过滤方法局部变量与 `static` 常量。
  - **多仓/前端 5 项精准修复（#7）**：修复 `generic`/未识别工程误把隔壁 Vue 仓吸成兄弟仓的缺陷（#7.1）；Vue `<el-form-item prop="...">` 不再混入表格列 `__table_props__`（结构白名单，同步免疫其他 UI 库表单组件）（#7.2）；`mesh impact` 改为表名精确成员匹配 + 结构化字段匹配，并标出多后端同路径歧义 `AMBIGUOUS_MULTI_BACKEND_ROUTE`（#7.3）；区分前端存储写入 `WRITES_STORAGE` 与清理 `EVICTS_KEY`（覆盖 `localStorage`/`sessionStorage`/`Cookies`/`uni`/`wx`）（#7.4.2）；纯 Node/Koa/Express/Fastify/Hono/NestJS 包在 `package.json` 级别与文件级双层隔离，不再误判为 `fe_route`（#7.4.3）。
- **交互门面收纳与统一 `blindSpots` 交接协议（`cli.py` + `query.py` + `brief.py` + `audit.py` + `mcp_server.py` + `README*` + `skills/`）**：
  - **`brief` 原生支持 HTTP 路由目标**：`cotouch brief "POST /api/orders/cancel"` 自动锁定对应端点、Controller 方法切片与方法级下游旁路写手；CLI `--help`、MCP `instructions` 与中英文文档统一收拢为**日常 3 步核心流（`locate` → `brief` → `check-diff`）+ Day-1（`shape-check`/`setup`）**，高阶与治理命令折叠分层且保持 100% 向后兼容。
  - **统一结构化 `blindSpots` 交接字段**：在 `brief`、`route-map`、`shape-check`、`mesh impact` 命中静态边界（无泛型 `Result<?>`、自定义请求工厂 `LOW_FE_EXTRACTION`、多后端路径歧义、无静态边目标）时按需输出精简 `blindSpots`，明确告知宿主大模型哪 1–2 个文件需要语义补查。

## 3.5.0 — 2026-12-14

响应社区实测反馈（修复 [#4](https://github.com/Malommmm/cotouch/issues/4) 与 [#5](https://github.com/Malommmm/cotouch/issues/5)），全面补齐 **Spring / MyBatis-Plus 隐式写点与方法级收敛** 及 **uni-app 生态预设与全栈扫描支持**（64 项单测全绿，保持纯 Python 3.10+ 标准库零依赖）：

- **Spring / MyBatis-Plus 扫描精度升级与假阳性收敛（[#4](https://github.com/Malommmm/cotouch/issues/4)，`channels.py` + `contracts.py` + `query.py` + `audit.py` + `brief.py` + `scan.py`）**：
  - **MyBatis-Plus `IService<E>` / `ServiceImpl<M, E>` / `BaseMapper<E>` 泛型写入补全**：跨接口/继承链传播 `mpServiceEntity` 并解析 `@TableName`（含反引号表名与多参数注解顺序），即使 `Mapper.xml` 仅含 `<select>` 或无 XML，调用 `save`/`saveBatch`/`saveOrUpdate*`/`update`/`updateById`/`remove*`/`lambdaUpdate` 及 `BaseMapper.update(Wrapper)` 均精确产出 `WRITES_TABLE` 与 `methodWriteTables`。
  - **MyBatis XML 与原生 SQL 引号表名兼容**：SQL 读写表提取剥离可选反引号（`` `orders` ``）、双引号（`"orders"`）、方括号（`[orders]`）及库名前缀（`` `shop`.`order_item` ``），消除带反引号 SQL 漏报。
  - **Spring `@Async` 与 `TransactionSynchronization.afterCommit()` 异步/延迟写通道识别**：新增方法级 `@Async` 写表归因（`asyncWriteTables`）与 `afterCommit()` / `afterCompletion()` / `@TransactionalEventListener` 回调块解析，产出 `DEFERS_AFTER_COMMIT` 边并在 `query --writers`、`brief` 与 `api-impact` 中按 `async_method` / `after_commit` 纳入异步/旁路写手。
  - **方法级收敛 `CALLS_WRITE_SERVICE` 与 `api-impact`**：`query --writers` 按目标 Service 实际调用的方法与 `methodWriteTables` 过滤只读消费方（如仅调用 `getOrderSummary` 的只读工具不再误报），并对每条写手输出 `confidence`（`EXACT` / `INFERRED` / `HEURISTIC`）与 `calledMethods`；`api-impact` / `route-map` 的下游追踪收敛至端点对应的 Controller `handler_fn` 及其 1 跳调用方法，多接口 Controller 不再将无关 Service 与无关表扩散到当前端点。
- **新增 `uni-app` 预设与全栈扫描支持（[#5](https://github.com/Malommmm/cotouch/issues/5)，`presets.py` + `assist.py` + `common.py` + `contracts.py` + `scan.py` + `channels.py` + `cache.py` + `cli.py` + `profile.py`）**：
  - **`uni-app` 技术栈识别与 `doctor` 误报修复**：通过根目录或 `src/` 下的 `pages.json` + `manifest.json` 识别 `uni-app` 栈与内置 `"uni-app"` 预设；`doctor` 拆分主仓与兄弟仓后缀统计，根除纯 uni-app/前端仓因兄弟仓或 `uni_modules` 原生插件而误报 `jvm-spring` 的问题。
  - **默认忽略 `unpackage/` 与 `uni_modules/`**：在 `PRUNE_ALWAYS`（不触碰 Fingerprint Spec v1 `FP_PRUNE_DIRS`）、网关配置扫描、网格扫描与缓存遍历中默认跳过 `unpackage/`、`uni_modules/` 与 `nativeplugins/`，避免编译产物与第三方插件污染耗时、LOC、`stateHotspots` 与 `godNodes`。
  - **完整 `pages.json` 分包路由与页面跳转提取**：支持 JSONC 注释（含 `#ifdef` 条件编译注释）与尾逗号，解析 `pages[]`、`subPackages[]`/`subpackages[]`（`root + "/" + path`）、`tabBar.list[]`、`preloadRule` 及 `.vue`/`.nvue`/`.uvue` 视图（同时支持主仓与 `--peer` 兄弟仓）；新增 `uni.navigateTo`/`redirectTo`/`reLaunch`/`switchTab` 页面跳转边（`NAVIGATES_TO`）及 `uni.$emit`/`uni.$on`/`uni.setStorage`/`uni.getStorage` 通道识别。
  - **`uni.request` / `uni.uploadFile` 与跨文件二次封装自动追踪**：原生提取 `uni.request`/`uni.uploadFile`/`wx.request`/`Taro.request` 及 `baseUrl + '/...'` 动态前缀拼接；新增 2-Pass 跨文件 HTTP 包装函数追踪（支持多跳委托如 `postRequestForm -> request -> uni.request`、ES `import`/`export`、CommonJS `require`/`module.exports`、桶重导出及 `class` 封装），同时支持在 `project-profile.json` 中通过 `frontendRequestHelpers` 配置自定义全局请求封装函数。
- **缓存与生态升级（`cache.py`）**：
  - 缓存格式升级至 `CACHE_FORMAT_VERSION = 27` / `FILE_RECORDS_FORMAT_VERSION = 19`，纳入 `.nvue`/`.uvue`、`pages.json`/`manifest.json` 与 `frontendRequestHelpers` 变更失效。

## 3.4.0 — 2026-12-11

面向真实企业级双仓与多语言微服务集群的全面闭环升级（两轮共 21 项极限盲区对抗回归全线通关，62 项单元测试全绿，继续保持纯 Python 3.10+ 标准库零依赖）：

- **3 跳网关重写、Vite 正则与 `.env` 动态代理键、Spring `context-path` 与多服务防串台（`gateway.py` + `scan.py` + `audit.py` + `check_diff.py`）**：
  - 修复 Vite 官方转义斜杠正则 `path.replace(/^\/custom-api/, '')` 匹配失效 Bug，支持 `new RegExp(..., flags)`、`.env*`（`development` 覆盖 `production`，含子目录 `vite.config.*` 与反斜杠安全转义）及 `[env.VITE_PROXY]` 动态代理键展开。
  - `rewrite_url_candidates_rich` 升级为真 3 跳链式重写（`Vite → Nginx → Spring Cloud Gateway`）并透传 `targetHint` 与 `is_stripped` 标记；提取并应用 `server.servlet.context-path`（同步接入 `check-diff` Rule 11）。
  - `run_mesh_sync` 与 `scan.py` 拆分 `ep_by_exact` / `ep_by_stripped` 严格分层 + `targetHint` 亲和性过滤 + 互斥 API 前缀族守卫（`prefix_families_compatible`，禁止 `/api/v1/*` 与 `/app-api/*` 跨前缀族误连），消除多微服务 `/list` 串台。
- **多仓网格 `mesh` ↔ `check-diff` 合脑、RocketMQ `Topic:Tag` 隔离与多语言跨文件路由（`audit.py` + `channels.py` + `contracts.py` + `gateway.py` + `cli.py` + `mcp_server.py`）**：
  - 新增 `discover_and_apply_mesh_registry` 与 `--mesh-registry`（及 MCP 参数透传）：`check-diff` / `brief` / `shape-check` 自动发现同集群 `.cotouch/contract-registry.json`，自动继承全集群 `gatewayRewrites` 与耦合仓，无需手动拼长串 `--peer`。
  - RocketMQ 全面保留 `Topic:Tag` 隔离：解析 `@RocketMQMessageListener(topic, selectorExpression)`（含 `TAG_A || TAG_B`、常量 Tag `MqConst.TAG_A` 与 `*`/默认通配符）及 `TOPIC_CONST + ":TAG"` 拼接，异 Tag 零串台且无 Tag 发布者与 `*`/默认消费者双向连通。
  - 打通 FastAPI/Flask 3 跳跨文件 `include_router(prefix=...)`（含零前缀中间 router 与 sibling 相对导入）、Go Gin/Echo/Fiber/Chi 跨文件 `*gin.RouterGroup` 挂载（按 receiver/包限定，消除重名 `Register` 笛卡尔冲突）并持久化 `routerMountPrefixes` 供 Rule 11 使用；支持 Java gRPC 静态工厂 `XxxGrpc.newBlockingStub`/`newBlockingV2Stub`。
- **深度跨仓契约守卫：6 层嵌套 DTO、TS 工具类型、MapStruct、MyBatis `<include>`、Pinia/Zustand 删成员与 `.proto` 破坏性拦截（`contracts.py` + `check_diff.py` + `evo.py` + `profile.py`）**：
  - 支持前端跨文件 `import` URL 常量与桶重导出、TS `Omit`/`Pick`/`Partial`/`Required`/`Readonly`/`&` 工具类型、单行紧凑 TS/Zod 接口解析、6 层深度嵌套 DTO（+ Jackson 无参 getter 与 7 跳 TS 导入 BFS）、ES6 解构重命名（并过滤 `useXxx()` 自定义 Composable 包装对象误伤）及后端自定义组合路由元注解（如 `@AdminRestController`）。
  - 新增 4 项 `HIGH` 确定性跨层阻断规则：`MAPSTRUCT_MAPPING_BROKEN`（`@Mapping(source, target)` 异名破坏）、`XML_INCLUDE_COLUMN_UNSYNCED`（跨 XML `<include refid>` 改列 + 全局 MyBatis-Plus `table-prefix`）、`STORE_MEMBER_REMOVED`（Pinia Setup/Options 与柯里化 TS Zustand `create<S>()(...)` 经 `stores/index.ts` 桶导出删改成员阻断）与 Rule 13 `PROTO_CONTRACT_BREAKING_CHANGE`（`.proto` 删改服务/RPC/消息字段跨仓阻断）。
  - 修复 `--peer` 含 `=` 号路径劈裂 Bug 并补充 `SIBLING_REPO_UNAVAILABLE` 预警；`evo.py` Git 历史共变扩展至 `.json`/`.yml`/`.properties` 业务配置字典与 `scripts/*.py` 伴生脚本。
- **Spring AOP 跨类 `@Pointcut`、`bean()`、`IService+` 与方法级防连坐（`channels.py` + `scan.py` + `brief.py` + `query.py`）**：
  - 全 JVM 扫描 `@Pointcut` 并在 Pass-2 展开跨类 `CommonPointcuts.sharedOps()`（同步剔除 `!pointcut()` / `!(...)` 反向误命中并注册到 Rule 10b）；支持 `bean(*Service)` 与显式 `@Service("name")`；修复 `IService+.*(..)` 先剥方法 glob 再匹配传递 `superTypes` 祖先树；`ADVISES` 边引入按切点隔离的 `advisedPoints`，`brief Class#readOnlyMethod` 与 `query` 逐切点精确过滤，未切只读方法不再被连坐误报。
- **缓存一致性与文档升级（`cache.py` + `README.md` + `README.zh-CN.md`）**：
  - 缓存格式升级至 `CACHE_FORMAT_VERSION = 26` / `FILE_RECORDS_FORMAT_VERSION = 18`，纳入 `.cjs` 与 `.env*` 哈希，修复 sibling `srcBase` 路径偏移与 `functionCalls` 缓存原地脏写；同步更新中英文 README 展示 10 项企业级多仓核心能力与客观互补的生态定位。

## 3.3.0 — 2026-12-11

全面补齐隐式链路、强执行门禁、嵌套契约与自动化分发短板：新增 **Spring AOP 切面解析（`ADVISES`）**、**受影响测试反推（`affectedTests`）**、**三档边置信度透出（`EXACT` / `INFERRED` / `HEURISTIC`）**、**改前决策门禁（`ALLOW` / `WARN` / `HOLD`）**、**`--strict` 强拦截钩子（`pre-search` / `pre-edit` / `stop`）**、**6 大 IDE 一键 `setup` + `post-commit` / `post-checkout` 自动保鲜**、**2–3 层嵌套 DTO 契约比对**、**破坏性路由变更守卫**、**零配置 `WHY` 历史决策挖掘** 与 **PyPI OIDC 自动发布流水线**：

- **Spring AOP 暗链、受影响测试反推与三档边置信度（`channels.py` + `contracts.py` + `scan.py` + `query.py` + `brief.py` + `audit.py` + `check_diff.py`）**：
  - 新增 Spring AOP 平衡括号点切解析器：识别 `@Aspect`、`@Pointcut` 引用展开、`@Around`/`@Before`/`@After`/`@AfterReturning`/`@AfterThrowing`、`@annotation`/`@within`（支持方法参数名类型绑定，如 `@Before("@annotation(scopeRule)")`）以及 `execution`/`within` 包类通配符，产出带方法切片精度的 `ADVISES` 边（注解精确匹配为 `EXACT`，通配符为 `INFERRED`）；在 `check-diff` 新增 Rule 10（`AOP_ANNOTATION_REMOVED` `HIGH` 与 `AOP_ASPECT_CHANGED` `MEDIUM`）。
  - 扫描阶段内置多语言轻量测试索引 `testIndex`（JUnit / Pytest / Vitest / Go test，复用按文件增量缓存），`brief`、`check-diff` 与 MCP 同步输出 `affectedTests` 及可直接执行的精准测试命令（`runHint`）。
  - `brief` 触点与 `trace` 每跳统一透出 `[EXACT]` / `[INFERRED]` / `[HEURISTIC]` 置信度徽章，并在 `brief` 顶部输出结构化决策门禁 `decision`（`ALLOW` / `WARN` / `HOLD`）。
- **硬门禁 Hook 闭环与多 IDE 自动保鲜 `setup`（`agent_hooks.py` + `cli.py` + `mcp_server.py`）**：
  - `cotouch hook` 扩展至 4 个阶段：`pre-search [--strict]`（未查图谱前拦截盲目 `Grep`/`Glob`，调用任一 `cotouch` 查询或 MCP 工具即自动解锁零死锁）、`pre-edit [--strict]`（`HOLD` 裁决未交底前拒绝编辑，并展示 AOP 与受影响测试）、`post-edit`、`stop [--strict]`（存在未修 `HIGH` 跨层契约损坏时阻断 AI 提前结单，遵循 `stop_hook_active` 防循环协议）。
  - `cotouch setup` / `install-hooks` 写死当前 Python 解释器绝对路径，新增 `--strict` 与 `codex` / `gemini` / `windsurf` / `trae` 多端配置，并为 Git 自动安装 `pre-commit` + 非阻塞 `post-commit` / `post-checkout` 增量缓存刷新钩子（配合 `scan --quiet`）。
- **2–3 层嵌套 DTO 路径契约比对、破坏性路由变更守卫与零配置 `WHY` 决策挖掘（`contracts.py` + `audit.py` + `check_diff.py` + `evo.py` + `brief.py`）**：
  - `shape-check` 扩展 Check A2：解析 TS Interface 属性类型与数组标记，递归核对 2–3 层嵌套响应对象/数组路径（如 `items[].legacyDiscount`、`items[].tax.oldVatCode`），产出高精度 `TS_NESTED_FIELD_MISMATCH`（`HIGH`）。
  - `check-diff` 新增 Rule 11（`BREAKING_API_ROUTE_CHANGE` `HIGH`）：基于 `CALLS_HTTP` 保留的前端实际 `callVerb` 与 `git show HEAD` 对比，精准拦截删除后端路由或更改 HTTP Method（如 `GET` → `POST`）而前端未同步的破坏性变更。
  - `brief` 新增零配置 `whyContext` 历史决策挖掘：自动聚合目标文件内联 `WHY:`/`INVARIANT:`/`ADR-*` 注释、本地 `docs/adr/` 文档及 Git 提交历史里的故障/防呆说明。
  - 缓存格式升级至 `CACHE_FORMAT_VERSION = 20` / `FILE_RECORDS_FORMAT_VERSION = 12`；新增 `.github/workflows/publish-pypi.yml`（PyPI OIDC Trusted Publisher + wheel 冒烟测试）。

## 3.2.0 — 2026-12-11

混合两段式全栈审计升级（`${BASE}` 模板对象与位置参数请求解析修复、精确端点级 TS 响应 DTO 绑定、仓/目录作用域过滤、诚实盲区遥测与通道边名对齐）与 Knowledge Factory 知识卫生闭环（状态/知识分层 TTL、`flag`/`flags` 轻量插旗、`prune [--retire]` 减法体检与独立 `cotouch-curate` 整理技能）：

- **TS 请求解析硬伤修复与通道边名对齐（`contracts.py` + `scan.py` + `audit.py` + `cache.py`）**：
  - 新增平衡括号/引号/模板字面量 `${...}` 属性解析器 `_extract_ts_obj_prop_expr`（带顶层键位 `at_key` 状态机与 ES6 简写 `{ url }` 支持），彻底修复 `request<T>({ url: `${BASE}/xxx`, method: 'post' })` 及位置参数模板请求 `request.post(`${BASE}/create`, payload)` 漏提问题，隔绝嵌套 `data: { url, method }` 与三元表达式干扰；支持同文件两层 URL 常量与拼接常量（`const BASE = '/api' + '/billing'`）折叠。
  - 对齐 `audit.py` 与 `channels.py` 的 5 组通道边名（`CHECKS_PERMISSION`、`GUARDS_UI_PERMISSION`、`HANDLES_EVENT`、`CACHES_KEY`、`EVICTS_KEY`），完整恢复全栈权限码、缓存与事件通道审计。
  - 缓存格式升级至 `CACHE_FORMAT_VERSION = 18` / `FILE_RECORDS_FORMAT_VERSION = 10`。
- **`shape-check` 精准降噪、多仓作用域过滤与诚实盲区自曝（`audit.py` + `cli.py` + `mcp_server.py` + `skills/`）**：
  - `shape-check` 默认仅检查高信噪比 TypeScript 接口强契约（Vue/React 模板启发式降级为 `--include-ui-heuristics` 可选项并过滤 `v-for="d in ..."` 单字符循环变量）；Check A 剔除请求/查询类 TS 类型并改用 3 级端点精确绑定（`CALLS_HTTP` 携带的纯响应类型 `responseDtoTypes` → 后端 DTO 符号词干匹配 → 小文件最优匹配），根除同文件多接口笛卡尔积误报。
  - `route-map` 与 `shape-check` 新增 `--only-repo`（冷扫跳过未选兄弟仓且不覆写共享全仓缓存，拼错别名报 `UNKNOWN_ONLY_REPO`）、`--exclude`、`--all-unmonitored`（默认自动尊重 `project-profile.json` 兄弟仓 `monitoredPrefixes` 路径段边界）与 `--limit 0` 无截断 JSON 底座导出；MCP `cotouch_route_map` / `cotouch_shape_check` 同步开放对应可选参数，保持 8 工具向后兼容。
  - 新增诚实提取覆盖率遥测 `coverage`（`LOW_FE_EXTRACTION`，剔除纯 `*Mapper`/`*Helper`/`*Factory` 定义与类型桶文件干扰）与 `permissionAudit`（`LOW_FE_PERMISSION_COVERAGE` + `backendPermissions` 全量导出），并在 `skills/cotouch/SKILL.md` 与 `skills/cotouch-audit/SKILL.md` 固化“引擎底座 + 盲区交棒 AI 写定向脚本”的混合两段式审计协议。
- **Knowledge Factory 知识卫生与安全减法闭环（`hygiene.py` + `verify.py` + `profile.py` + `skills/cotouch-curate/`）**：
  - `verify` 新增长期节点瞬时状态与 TTL 校验（`TRANSIENT_STATUS_IN_LONG_TERM_NODE`、`REVIEW_DATE_MISSING`、`REVIEW_OVERDUE`、`NODE_SIZE_BLOAT`，默认警告不破旧 CI，profile 设 `enforceReviewDates: true` 可升级为强阻断），支持 frontmatter `review_by`、规则表状态列尾注/第 6 列与账本 `Due` 列校验，并校验 `suppressions[].expires` 合法日历日期。
  - 新增零摩擦施工插旗命令 `cotouch flag` / `cotouch flags`（真正文件追加 UTC + 4 位随机十六进制防分支合并冲突 ID 至 `ledgers/flags.jsonl`，不触发水位漂移）与只读减法体检命令 `cotouch prune [--retire <node>]`（诊断臃肿/高密节点、高频重复 ack 节点、超期临时状态、过期豁免与未结 flag，并基于无向 wikilink BFS 精确算出退役节点是否会造成 `DEAD_WIKILINK` 或 `ORPHAN_NODE` 级联）。
  - 新增第 3 个独立技能 **`skills/cotouch-curate/SKILL.md`**，将“施工期只插旗”与“整理期集中剪枝提 PR”解耦。

## 3.1.1 — 2026-12-10

MCP `2025-11-25` 工具契约完整性加固（Server `instructions`、全量只读 `annotations`、`outputSchema` + `structuredContent`）与 GitHub 安全治理补全（CodeQL v4 + Dependabot）：

- **MCP `2025-11-25` 协议与工具定义质量加固（`mcp_server.py`）**：
  - `initialize` 新增结构化 `instructions` 与 `serverInfo.title`，明确声明全量 8 工具为 100% 本地只读、零 Token 静态分析，明确区分 7 个零配置开箱工具与唯一需要 `docs/cotouch/` 的 `cotouch_verify`，并给出完整的 8 工具路由指南。
  - 为全部 8 个工具补齐标准 MCP `annotations`（`title`、`readOnlyHint: true`、`destructiveHint: false`、`idempotentHint: true`、`openWorldHint: false`）、完整 JSON Schema `outputSchema` 及运行时一一对应的 `structuredContent`（含空结果/未命中分支规范化），并补全所有参数默认值、上下界及交互优先级（`targets`/`diff`、`staged`/`base`、`peers` 自动认亲、`openapi`/`actuator` 增强）。
- **仓库安全扫描与依赖维护治理（`.github/workflows/codeql.yml` + `.github/dependabot.yml`）**：
  - 新增 `github/codeql-action@v4`（`python` + `actions`，`build-mode: none`）代码安全扫描工作流与每周自动检查 `github-actions` / `pip` 的 Dependabot 配置。

## 3.1.0 — 2026-12-10

全栈存量契约体检套件（`route-map` / `shape-check` / `api-impact` / `trace`）、零配置网关路径重写破壁（Vite / Vue CLI / Webpack / Next.js / Spring Cloud Gateway / Nginx）、Go 嵌套路由组与 gRPC `.proto` 跨仓桥接、OpenAPI/Actuator 运行时快照注入、多仓契约网格（`mesh`）、8 工具 MCP 服务与独立审计技能 `cotouch-audit`：

- **零配置网关/代理路径重写、Go 路由组拼接、gRPC `.proto` 与外部快照（`gateway.py` + `scan.py` + `cache.py`）**：
  - 自动扫描并解析项目内已有的路由重写配置：前端 `vite.config.*` / `vue.config.*` / `webpack.config.*` / `next.config.*` 代理 `rewrite`/`pathRewrite`、后端 Spring Cloud Gateway `application*.yml`（`Path` + `StripPrefix` / `RewritePath`）以及 Nginx `*.conf`（`location` + `proxy_pass` / `rewrite`），支持两级链式重写（如 Vite 剥离 `/dev-api` → Spring Cloud Gateway `StripPrefix=2` → 后端 `@GetMapping`）并在 `CALLS_HTTP` 边保留 `viaRewrite` 溯源标记。
  - 修复 Go Gin/Echo/Fiber/Chi 嵌套 `Group()`/`Route()` 路由前缀拼接（含 Go 1.22 ServeMux `"POST /path"` 语法）并新增 `.proto` 服务定义与 Go/Java/Python/TS 跨仓 gRPC 客户端/服务端桥接（`CALLS_GRPC` / `IMPLEMENTS_GRPC`）。
  - 新增可选 `--openapi <file>`（OpenAPI 3.x / Swagger 2.0 JSON）与 `--actuator <file>`（Spring Boot `/actuator/mappings` JSON）运行时快照注入，补齐动态路由与响应 Schema 字段。
- **开箱即用的存量全栈契约体检与双点最短路径追踪（`audit.py` + `contracts.py` + `cli.py`）**：
  - **`cotouch route-map`**：无需 `git diff`，一键生成《前端 UI 页面 → API Client/Hook → 网关重写 → 后端 Controller#method → Service → DB 表 & 旁路任务》端到端映射矩阵，并揪出前端调了但后端不存在的 `ORPHAN_FRONTEND_CALL`（404 候选，附模糊最近路由建议）。
  - **`cotouch shape-check`**：无需 `git diff`，对全库 DTO/OpenAPI 响应字段与前端 TS `interface`（`HIGH`）及接收者分组 `.vue`/`.tsx` 模板字段绑定（`uiFieldGroups`，`MEDIUM`）做静态对账，同时检出 404 孤儿请求与跨端权限码缺口（`--strict` 仅阻断确定性 `HIGH` 问题；在真实 `macrozheng/mall` + `mall-admin-web` 上 `51` 个 DTO 绑定接口实现 `0` 误拦）。
  - **`cotouch api-impact <endpoint|Controller>`**：改接口前一键输出风险等级（`HIGH`/`MEDIUM`/`LOW`）、下游前端 UI/Store/权限码、数据库表、置顶 `@Scheduled`/MQ 旁路写入方及存量字段漂移（13,619 文件多模块大仓仅 **`0.43s`**）。
  - **`cotouch trace <source> <target>`**：跨仓加权最短路径搜索，4–5 跳直接给出从前端 `.vue` 页面穿越 HTTP/网关直达底层数据库表或 `@Scheduled` 旁路任务的逐跳证据链。
- **多仓微服务契约网格（`cotouch mesh`）、8 工具 MCP 与双技能拆分（`audit.py` + `mcp_server.py` + `skills/`）**：
  - `cotouch mesh sync|status|impact|routes` 支持任意 `1 网关 + N 微服务 + M 前端` 多仓集群共享重写规则并生成持久化 `.cotouch/contract-registry.json`，跨 HTTP、gRPC、MQ/Event、共享 DB 表与权限码秒查跨集群影响面。
  - `cotouch mcp` 扩展为 8 个语义明确的原生工具（`cotouch_brief`、`cotouch_route_map`、`cotouch_shape_check`、`cotouch_api_impact`、`cotouch_trace`、`cotouch_writers`、`cotouch_check_diff`、`cotouch_verify`），并新增专为存量接口审计与链路追踪设计的独立技能 `skills/cotouch-audit/SKILL.md`（与 `skills/cotouch/SKILL.md` 均通过 `@microsoft/vally` 全项校验）。

## 3.0.0 — 2026-12-10

跨前后端字段级 JSON 契约血缘（`RETURNS_DTO` / `ACCEPTS_DTO` ↔ 前端 TS 泛型与 `.vue`/`.tsx` 模板字段绑定）、前后端双独立 Git 仓零配置合体与双仓 `git diff` 联合验漏、五层泳道全栈爆炸半径交互看板（CoTouch Lens），以及开源许可证切换为 **MIT**：

- **跨语言字段级 DTO/VO ↔ HTTP ↔ 前端 TS/Vue 契约血缘与 `FRONTEND_DTO_FIELD_UNSYNCED`（`contracts.py` + `scan.py` + `query.py` + `check_diff.py`）**：
  - 自动解包后端 Controller 嵌套泛型请求/响应载体（如 `CommonResult<PageResult<UserRespVO>>`、`@RequestBody OmsReceiverInfoParam`、FastAPI `response_model=` 与 NestJS DTO），支持 Java 模型继承链字段合并（如 `OmsOrderDetail extends OmsOrder`）与包限定校验注解（`@jakarta.validation.constraints.NotBlank` / `@TableField(exist = false)`），在 `api:*` 节点构建 `RETURNS_DTO` / `ACCEPTS_DTO` 契约边。
  - 前端新增平衡尖括号 TS 泛型 HTTP 请求解析器（兼容 `request.get<PageResult<UserVO>>({ url: ... })`、`enum Api` / `const BASE` 常量折叠、`'/order/' + id` 动态路径与 `?id=` 参数剥离、精确归属外层导出函数名）与 `.vue` / `.tsx` 模板及 `ref.value.<field>` 数据绑定字段提取（`uiFields`）。
  - `check-diff` 新增确定性 `HIGH` 规则 **`FRONTEND_DTO_FIELD_UNSYNCED`**：当后端删改响应 DTO/Entity 字段而前端耦合 `.vue` 页面或 TS `interface` 仍引用该字段未同步，或后端 `@RequestBody` 新增必填字段而前端调用表单未同步时精准阻断；`query --field` 升级为 6 层全栈字段血缘（DB 列 ↔ Entity ↔ MyBatis XML ↔ DTO/VO ↔ HTTP 接口 ↔ 前端 `.vue`/TS 绑定）。
- **前后端双独立 Git 仓（Separated Multi-Repo）零配置双向合体与增量缓存（`assist.py` + `profile.py` + `cli.py` + `cache.py` + `scan.py` + `brief.py`）**：
  - 基于项目结构标识（Maven 子模块前缀、`pom.xml` / `package.json` 标识词与互补技术栈）实现双向零参数自动认亲（异名前后端独立双仓自动配对，同级无关项目零误配），同时新增 `--peer <path>` 参数与 `COTOUCH_PEERS` 环境变量。
  - 支持从前端仓运行 `brief` 反向穿透兄弟后端仓直达底层数据库表与 `@Scheduled` / MQ 旁路写入方，以及双 Git 仓工作区联合 `collect_workspace_diff_deltas` 与兄弟仓单文件增量缓存复用：在 **13,619 文件的超大型多模块 Spring Boot + Vue 3 双独立仓**上自动桥接 **3,155 条跨仓 HTTP 边与 3,410 条 DTO 契约边**，热缓存仅 **0.63s**；新增可复现双仓基准 `benchmarks/run_dual_repo_benchmark.py`（`5/5` 跨仓故障 100% 捕获，双仓同步修改等 `0/4` 误报）。
- **五层泳道全栈爆炸半径交互看板 CoTouch Lens（`export_html.py` + `graph_template.html`）**：
  - `cotouch export` 升级为离线零 CDN 五层架构泳道视图（`① Frontend UI & Store` → `② HTTP & DTO Contract` → `③ Controller & Service` → `④ Mapper · XML · Entity` → `⑤ DB · MQ · Cache · Bypass`），支持 `--focus <Target>`、`--diff` 改动告警叠加、跨层最短路径追踪与一键导出 PNG。
- **开源协议切换为 MIT**：全仓许可证由 Apache-2.0 切换为更适合企业内网 vendoring 与 AI Skill 生态零摩擦商用的 **MIT License**。

## 2.9.0 — 2026-12-10

三期全栈隐式数据通道收官、真实大仓零误拦 `HIGH/MEDIUM` 分级校准、MBG 无注解实体 `<resultMap>` 反向映射、上游入口链追溯、多编辑器一键 `setup` 及 7 仓公开基准 + 80 笔真实提交回放验证：

- **两级 `check-diff` 阻断/提醒校准、行尾注释等价抵消、纯日志过滤与 `cotouch-ack` 行内确认（`check_diff.py` + `cli.py`）**：
  - **确定性断链阻断（`HIGH`）vs 跨通道联动提醒（`MEDIUM`）严格分层**：`--strict`（及 `--fail-on high`）仅阻断 100% 确定性的跨层契约损坏（`UNBOUND_MAPPER_XML_METHOD`、`DDL_COLUMN_UNSYNCED` 实体缺列、`ENTITY_FIELD_UNSYNCED` 显式 `<resultMap>` 缺映射、`FRONTEND_API_CONTRACT_UNSYNCED` 后端删改路由致前端孤儿调用、`PERMISSION_CODE_UNSYNCED` 前后端权限码失配）；同表/同 Store 旁路写入方、枚举消费方、MQ 事件与缓存通道统一归为 `MEDIUM` 提醒（永不误拦 `git commit --strict`，可选 `--fail-on medium` 强制拦截），并支持在改动代码行或注释中通过 `// cotouch-ack: <TargetOrRule>` 显式确认消音。
  - **等价代码行抵消与纯日志编辑静默**：在剥离各语言行内/行尾注释与归一化空白后对增删行做多重集抵消（如 `setStatus(4);` → `setStatus(4); // closed` 有效变更行归零），并自动识别纯日志改动（`log.*` / `logger.*` / `console.*` 及外围 `} else {` 括号骨架），在 `macrozheng/mall` + `dromara/RuoYi-Vue-Plus` 连续 **80 笔真实历史提交回放**中实现 **`0 / 80`（`0.0%`）`--strict` 误拦**与 **0 条纯日志误报**。
- **传统 MyBatis / MyBatis-Generator（MBG）无 `@TableName` POJO 反向实体绑定（`contracts.py` + `scan.py`）**：
  - 解析 MyBatis `.xml` 中独立 `<resultMap id="BaseResultMap" type="...">` 块（自动排除 `extends` 派生聚合视图与 `*VO/*DTO/*Detail/*Example`），将无 `@TableName` / `@Entity` 注解的标准 MyBatis POJO（如 `mall` 中的 70+ 个 MBG 模型类 `OmsOrder`）自动提升为 `entity` 节点并绑定 `MAPS_TABLE` 与非泛型 Mapper `MANAGES_ENTITY` 三角闭环，补齐 MBG 实体新增字段漏改 `<resultMap>` 与 DDL 新增列漏改 MBG 实体的双向 `HIGH` 检出。
- **方法级切片、函数级 Git Hunk 共变与全栈隐式数据通道（`channels.py` + `evo.py` + `ts_ast.py` + `brief.py` + `agent_hooks.py`）**：
  - **方法级精准切片与上游执行入口链追溯**：`brief`、`query`、`PreToolUse` Hook 与 `check-diff` 全面支持 `Class#method` 与 `file:line` 方法级切片，并在 `brief` 顶部新增方法级 **Upstream Entrypoints**（自动回溯调用该方法的具体 HTTP 路由、前端页面路由、`@RabbitListener` / MQ 消费者与 `@Scheduled` 任务）；`evo.py` 新增按需单文件函数级 Git diff hunk 历史共变挖掘。
  - **全栈隐式通道全覆盖**：后端打通 `event:*`（Spring `@EventListener`、RabbitMQ 含 `QueueEnum` `.ttl` 死信延迟转发、Kafka、RocketMQ、Python Celery `@shared_task` ↔ `.delay()`）、`cache:*`（`@Cacheable`/`@CacheEvict`、`RedisTemplate`/`RedisUtils`/`CacheUtils`）、`lock:*`（Redisson、`@Lock4j`、`@DistributedLock`）与 `config:*`；前端打通 TanStack Query `queryKey`（含 TkDodo key 工厂）↔ `invalidateQueries`、SWR、RTK Query Tags、Nuxt `useAsyncData`、Vue/React 模块级单例 Composable / `createGlobalState` / Jotai & Valtio Atom，以及前后端跨栈 RBAC 权限桥接（`@PreAuthorize` / `@SaCheckPermission` / `@RequiresPermissions` ↔ `v-hasPermi` / `v-auth` / `hasAuth`）；新增 Go `struct` `json`/`gorm` 标签血缘与可选渐进式 `tree-sitter` AST 后端（`pip install "cotouch[ast]"`）。
  - **单文件 `<0.15s~0.43s` 增量图缓存与一键多编辑器 `cotouch setup`**：新增单文件级增量重解析缓存（`.git/cotouch-file-records.json` + Git 快照戳）及 `cotouch setup`（兼容 `install-hooks`，支持 `--target auto|claude|cursor|mcp|git|all` 一键挂载 Claude Code 零轮次 Hook、Cursor/MCP 4 工具服务与安全 Git pre-commit 门禁）。
- **冻结引擎全新盲测仓 `elunez/eladmin` + 真实大仓历史回放/故障注入审计 + `GitNexus 1.6.12` 同场对比（`benchmarks/`）**：
  - 冻结 `v2.9.0` 引擎（`SHA-256: 7b8bf5cb63602b1e8cd16877b3c03514db87daf8c4e8e4faad822f740de2bd47`）后，在从未接触的 `elunez/eladmin`（Spring Boot + JPA + Redis + `@PreAuthorize`）上完成纯盲测（静态 `R@10/38/71` 全面领先 `untyped_import` 与 `codebase-memory-mcp 0.12.1`，聚焦提交 `R@10` 达 `47.22%` vs `import+evo` `43.33%`），并新增 `benchmarks/run_real_repo_audit.py`（80 笔真实提交回放 + `mall`/`RuoYi-Vue-Plus` 13 组对抗注入 `6/6` 检出、`0/7` 误报）与 `benchmarks/run_omission_benchmark.py`。

## 2.8.1 — 2026-12-09

全链路品牌统一为 **`cotouch`** 与 `brief` 必查层置顶/折叠信噪比加固补丁：

- **五名合一升级为 `cotouch`**：GitHub 仓库（`Malommmm/cotouch`）、PyPI 包名（`cotouch`）、CLI 主命令（`cotouch`）、Python 包（`engine/cotouch/`）与 Agent Skill 统一为 `cotouch`，保留 `deep-graph` / `domain-graph` CLI 别名与 `docs/deep-graph/` 旧目录无感回退。
- **真绕过 vs 共同写入方严格分离 + 最多置顶 3 条 + 同接口策略实现折叠（`contracts.py` + `query.py` + `brief.py`）**：修复 `*-admin` 启动模块名误匹配导致的伪 `bypass` 标签，基于协作者方法调用过滤纯只读 `select*`/`get*` 依赖，将同业务接口的多个策略实现（如 4 个 `IAuthStrategy`）自动折叠为单行摘要，并将 `Must-Check` 中的真绕过写入方按置信度排序严格限制为最多 **3 条**。
- **基准测试直接评测最终交付 `brief` 列表（`benchmarks/`）**：新增 `cotouch_delivered_brief_static` 与 `cotouch_delivered_brief_hybrid` 预测器，在全部 6 个公开仓库上直接评测置顶与折叠后的用户实际可见列表。

## 2.8.0 — 2026-12-09

类型化局部 Push PageRank + Git 演化耦合 RRF 分层排序、多级泛型 `BaseMapperPlus` 继承链推导，以及 6 仓库 × 3 大技术栈（Java / Python FastAPI / 纯前端 Vue3+Pinia）跨栈盲测：

- **三信号 RRF 融合排序与 `brief` 双层可解释输出（`query.py` + `evo.py` + `brief.py`）**：
  - 新增零依赖 **类型化局部 Push 个性化 PageRank（`rank_typed_ppr`，Andersen–Chung–Lang 算法）**：以边类型权重与节点度数阻尼替代原 2 跳 BFS 硬截断，毫秒级穿透 3+ 跳跨层契约链路，同时通过相对概率底线防止连通图长尾噪音膨胀。
  - 新增零依赖 **本地 Git 历史演化耦合挖掘（`evo.py`）**：单次 `git log --no-merges --no-renames` 提取 ROSE/TARMAQ 平滑共改置信度并按 `HEAD` 增量缓存至 `.git/`，自动过滤 `>30` 文件的混杂扫荡式提交（Herzig & Zeller），在浅克隆或无历史新文件上自动无缝降级为纯静态图模式。
  - `brief` 升级为 **必查层（`mustCheckTouchpoints` Top 10，附具体图路径与历史共改次数说明）** + **扩展雷达层（`extendedTouchpoints`）** + **高入度符号扫荡模式预警（`sweepMode`，`inDegree >= 20` 时提示走全量符号引用搜索）**，保持 `schemaVersion: 1` 向下兼容。
- **多级自定义泛型 Mapper 基类与 `ServiceImpl<M, T>` 继承链推导（`contracts.py`）**：
  - 自动沿接口泛型参数继承链（最多 4 跳，如 `SysOssMapper extends BaseMapperPlus<SysOss, SysOssVo>` → `MpjBaseMapper<T>` → `BaseMapper<T>`）及外部 Starter 基类推导 `MANAGES_ENTITY` 与 `READS_TABLE`，并识别 `extends ServiceImpl<FooMapper, FooEntity>` 继承的隐式 `baseMapper` / `IService` 写方法（`save`、`updateById`、`removeById`、`lambdaUpdate`），打通 `RuoYi-Vue-Plus` 与 `JeecgBoot` 等企业自定义封装的表级写入与旁路通道。
- **公开 6 仓库 × 3 大技术栈对称 `@k` 盲测套件（`benchmarks/`，`benchmarkSchemaVersion: 3`）**：
  - 在冻结 `engine/` 逻辑代码后，新增 **3 个跨技术栈纯盲测仓库**：`jeecgboot/JeecgBoot`（Java + Vue 3 Monorepo）、`Netflix/dispatch`（Python FastAPI + SQLAlchemy）与 `pure-admin/vue-pure-admin`（纯前端 Vue 3 + Pinia + TypeScript），连同 `mall`、`ruoyi-vue-pro`、`RuoYi-Vue-Plus` 形成 6 仓公开基准。
  - 严格分离纯静态对比与在线过去时历史融合对比，新增 `2..10` 文件聚焦提交与 `11..25` 文件扫荡提交分层统计，并同时评测 `codebase-memory-mcp 0.12.1` 原生 `trace_path(mode="calls")` 调用链与完整导出结构图。
  - README 明确划分为 **Level-0 零文档即刻护栏** 与 **Level-1/2 活契约与水位门禁治理** 两层定位，并为所有支持技术栈标注实测成熟度分级（`Production` vs `Beta`）。

## 2.7.0 — 2026-12-09

可选零依赖 MCP 服务端、多仓库对称 `@k` 盲测基准（同场对标 `codebase-memory-mcp`）与企业级原生 SQL / 函数级切片加固：

- **可选薄 MCP 服务端与稳定 JSON 契约（`mcp_server.py` + `brief.py` + `cli.py`）**：
  - 新增 `deep-graph mcp` 零依赖 stdio JSON-RPC 服务端（暴露 `deep_graph_brief`、`deep_graph_writers`、`deep_graph_verify` 三个核心工具），并为 `brief --format json` 提供稳定的 `schemaVersion: 1` 输出契约。
  - 启动时强制将 `stdout`/`stderr` 重配为 UTF-8，彻底消除中文 Windows 默认 GBK 管道下的字符乱码；`doctor` 与生产代码扫描默认排除 `examples/`、`fixtures/`、`samples/`、`benchmarks/`、`gates/` 与测试目录。
- **公开三仓库对称 `@k` 盲测套件与 `codebase-memory-mcp` 同场评测（`benchmarks/`）**：
  - 升级 `benchmarks/run_oss_benchmark.py` 至 `benchmarkSchemaVersion: 2`：消除字母序与单边预算不对称，对所有图预测方法采用双边对称前 `k` 截断（`k = 10, 20, 38, 71`），基线使用 Adamic-Adar 多路径连接度排序；修复全新克隆仓库上的冷/热增量缓存计时流程（显式校验 `warmCacheHitVerified: true`）。
  - 在不改动一行 `engine/` 逻辑的前提下，新增对纯盲测仓库 `macrozheng/mall`（625 生产文件、104 个 MyBatis XML）与 `dromara/RuoYi-Vue-Plus`（731 生产文件）及主评测仓 `YunaiV/ruoyi-vue-pro`（7,331 生产文件）的完整评测，并支持 `--with-codebase-memory` 通过 MCP stdio 直接拉起真实的 `codebase-memory-mcp v0.12.1` 同场对比。
- **执行点原生 SQL 写表识别、Python 函数级切片与多模块增强（`contracts.py` + `query.py` + `eval.py`）**：
  - 支持 `JdbcTemplate` / `NamedParameterJdbcTemplate`（含常量引用与 Java 15+ `"""` 文本块）、`EntityManager.createNativeQuery`（含字符串拼接）、`@Select/@Update/@Insert/@Delete/@Query` 注解及 Python `execute(text(...))` 原生 SQL 读写表提取，严格忽略未执行常量与日志字符串。
  - Python 标准库 `ast` 支持函数级符号调用切片（在依赖边上标注命中的具体符号并阻断无关 V/Λ 型扩散）；Java 多模块仓支持二级 Maven/Gradle 子模块自动发现、无 XML `BaseMapper<DO>` 默认 `READS_TABLE` 绑定、`import static`（`USES_CONSTANTS`）阻尼建模与 `eval --no-renames` 克隆提速。

## 2.6.0 — 2026-12-09

前端与全栈一等公民适配、Level-0 零文档即刻模式、团队 PR 零冲突 `structural` 水位、Python 标准库 `ast` 精准解析与 `brief` 一键防漏改交底单：

- **前端、Next.js/Nuxt 与同仓 Monorepo 一等公民支持（`scan.py` + `contracts.py` + `verify.py` + `presets.py` + `assist.py`）**：
  - 新增 `vue`、`react`、`nextjs` 三套预设及 8 项前端专属爆炸半径雷达（`FRONTEND_RADAR`），`doctor` 与 `draft` 原生支持纯前端及全栈项目诊断与节点自动起草。
  - 新增前端页面路由解析（Vue Router 平衡花括号嵌套 `children`、React Router `<Route>`、Next.js App/Pages Router `page.tsx` 与 Nuxt `pages/`）与服务端全栈路由解析（Next.js `app/**/route.ts`、Nuxt `server/api/`、Express/Hono），打通同仓 Monorepo 跨子包 `@/` 别名解析与主仓 `CALLS_HTTP` 边（纯前端仓自动建立外部 API 消费契约节点）。
  - 新增 Pinia / Zustand / Redux Toolkit 全局 Store 建模（`state:store:<id>`，区分 `READS_STORE` 与 `WRITES_STORE`），`query --writers <store>` 支持分离常规组件写点与路由守卫/拦截器异步旁路写点。
  - 新增主仓语义化前端锚点（`@fe-route`、`@fe-store`、`@fe-view`、`@fe-api`、`@fe-file`）及 `feRoutes` / `feStores` 100% 覆盖率分母校验与 `fix-anchors` 重命名自动修复。
- **Level-0 零文档即刻模式与 `deep-graph brief`（`brief.py` + `cli.py` + `export_html.py`）**：
  - `brief`、`query`、`triage`、`export`（原 `export-html` 新增短别名）与 `eval` 支持在未创建 `docs/deep-graph/` 的任意裸仓库直接运行，内存构图且零工作区文件污染；`export` 在无 Markdown 节点时自动投影交互式代码与数据契约血缘图。
  - 新增 `deep-graph brief [<targets> | --diff]`：一条命令汇总风险等级、耦合代码触点、共享表/Store 正常与旁路写入方、命中 `RULE-*` 与雷达检查点，输出高信噪比 Markdown 交底单（`--format json` 提供稳定的 `schemaVersion: 1` 输出契约）；同时新增可选的零依赖极薄 3 工具 stdio MCP 服务（`deep-graph mcp`）。
  - 启动时强制将 `stdout`/`stderr` 重配为 UTF-8，消除中文 Windows 默认 GBK 管道下的字符乱码；`doctor` 与生产代码扫描默认排除 `examples/`、`fixtures/`、`samples/`、`benchmarks/`、`gates/` 与测试目录。
- **团队 PR 零冲突 `structural` 水位模式（`watermark.py` + 三语言原生门禁）**：
  - `project-profile.json` 新增 `"watermarkMode": "strict-tree" | "structural"`：`"structural"` 模式仅锁定架构契约表面（HTTP 端点、前端页面路由、表/列、Store、DTO/Entity 字段、写边与 TLA+ 不变量）及契约文件（`.sql/.prisma/.tla/.bpmn/.docx`），普通内部逻辑 PR 无需改动 `graph-state.json`，彻底消除多人并行分支合并冲突；同步对齐 Pytest、Node/Vitest 与 Java/JUnit 原生门禁默认 `monitoredExtensions`。
- **零依赖多语言解析精度拉齐（`contracts.py` + `common.py` + `query.py`）**：
  - 使用 Python 标准库 `ast` 重写 Python 解析器，将 FastAPI/Flask/Django 路由、SQLAlchemy/SQLModel/Django ORM 模型、Pydantic/dataclass 字段、相对模块导入、AST 级 ORM 与 `execute(text(...))` 原生 SQL 读写边提升至 `EXTRACTED` 精度，并支持**函数级符号调用切片**与单调依赖遍历（消除经公共工具模块或 CLI 路由器的全仓 V/Λ 型假阳性扩散）。
  - Java/Kotlin 侧新增基于执行点作用域的原生 SQL 解析（支持 `JdbcTemplate` Java 15+ `"""` 文本块、`EntityManager.createNativeQuery`、`@Select/@Update/@Insert/@Delete/@Query` 注解写表识别，严格忽略普通字符串变量与日志中的 SQL 文本）。
  - TypeScript 侧新增 Drizzle ORM（`pgTable`/`mysqlTable`/`sqliteTable` 表列定义与读写边）、Prisma `READS_TABLE` 边、Zod `z.object` 契约字段提取，并支持按接口/Schema 名称（如 `CheckoutForm.totalAmount`）与单复数归一化精准执行 `query --field`；`glob_to_regex` 补齐 `{a,b}` 花括号扩展。
- **公开大型仓库可复现评测基线与企业多模块增强（`benchmarks/` + `contracts.py` + `cli.py` + `eval.py`）**：
  - 新增 `benchmarks/run_oss_benchmark.py` 与 `YunaiV/ruoyi-vue-pro`（7,331 个生产源码文件、300 笔真实多文件提交、2,100 个种子触点）零文档一键复现评测套件与实测报告（`benchmarks/results/ruoyi-vue-pro.json`），同场对比 `same_dir`、`fd`、`rg`、无阻尼全量 Import 2-hop 与同预算 Import 2-hop 基线。
  - 补强大型多模块 Java 仓库零配置解析：支持二级 Maven/Gradle 嵌套子模块自动发现、无 XML 的 MyBatis-Plus `BaseMapper<DO>` / `JpaRepository<Entity>` 默认 `READS_TABLE` 绑定、`import static` 常量引用（`USES_CONSTANTS`）阻尼建模、`package-info.java` 排除及 `eval` 在 `--filter=blob:none` 克隆下的 `--no-renames` 提速。

## 2.5.0 — 2026-12-08

品牌与全链路命名统一升级为 **`deep-graph`**：

- **包名、CLI、目录与插件全面统一为 `deep-graph`**：
  - Python 引擎包统一为 `engine/deep_graph/`（`ENGINE_NAME = "deep-graph"`），打包名与主命令统一为 `deep-graph`（`pyproject.toml` 同时保留 `domain-graph` 兼容命令入口），独立脚本入口统一为 `scripts/deep_graph_cli.py`。
  - 默认图谱目录更新为 `docs/deep-graph`（CLI 在未显式传 `--graph-dir` 且目标仓仅存在旧版 `docs/domain-graph` 时自动兼容回退识别）；`vendor` 命令升级旧目录时自动清理历史 `domain_graph/` 残留包。
  - 全部根插件与技能清单（`plugin.json`、`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`、`SKILL.md`、`skills/deep-graph/SKILL.md`）、三语言原生门禁（`DeepGraphGateTest.java`、`test_deep_graph_gate.py`、`deepGraphGate.mjs`，环境变量优先读 `DEEP_GRAPH_ROOT` / `DEEP_GRAPH_DIR` 并向下兼容 `DOMAIN_GRAPH_*`）、`hooks/pre-commit` 与合成示例 `examples/demo-shop/docs/deep-graph/` 全部对齐。
- **`eval` 目录重命名历史溯源加固**：
  - `detect_graph_birth` 优先通过 `git log --follow --diff-filter=A -- <graphDir>/README.md` 穿透 `git mv docs/domain-graph docs/deep-graph` 目录迁移，确保防泄露时间切分始终锚定真实首次建图提交。

## 2.4.1 — 2026-12-08

开源发布前查漏补缺与跨平台健壮性加固：

- **Windows CRLF 与跨语言门禁码点一致性修复**：
  - 修复 `common.read_text()` / `parse_frontmatter()` 在 Windows CRLF（`\r\n`）换行符下无法识别 Markdown Frontmatter 的问题（指纹计算 `file_digest` 仍保持原始字节规范不变）。
  - 修复 `gates/junit/DomainGraphGateTest.java` 默认 `String.compareTo`（UTF-16 码元序）在高位 BMP 字符（如全角括号 `（` `U+FF08`）与辅助平面字符（如 `U+1F4C4`）并存时偏离 Fingerprint Spec v1 Unicode 码点序的问题；补齐第 3 组跨语言黄金测试向量 `unicode-codepoint-order-vs-utf16`（Python / Java 17 / Node 20 三端逐字节通过），并支持无 profile 独立运行与 `DOMAIN_GRAPH_ROOT` / `DOMAIN_GRAPH_DIR` 环境变量。
  - 修复 `hooks/pre-commit` 在 Windows Git Bash 下的 Python 解释器探测（避开 Microsoft Store 空桩）并支持从 `project-profile.json` 动态读取 `engineDir`；为 `hooks/pre-commit` 与 `scripts/domain_graph_cli.py` 补齐 Git `+x` 可执行权限位。
- **Prisma `@@map` 精确映射与 `triage` 顶层桥接输出**：
  - `scan.py` 直接复用 `schema.prisma` 解析出的 `model -> @@map` 映射关系生成 `EXTRACTED` 级 `WRITES_TABLE` 边，兼容不规则复数与自定义表名前缀。
  - `triage` 顶层 JSON 新增 `inferredImpactNodes`，在仅修改未直接锚定的 `VO/DO/Rule` 类时直接汇总 1 跳代码图桥接到的业务节点。
- **多智能体根插件打包、开箱示例与双语文档**：
  - 将多智能体插件清单迁移为仓库根目录标准结构（`plugin.json` + `skills/domain-graph/SKILL.md` + `assets/logo.svg`、`.claude-plugin/plugin.json`、`.codex-plugin/plugin.json`、`gemini-extension.json`），保留根 `SKILL.md` 兼容直接克隆安装。
  - 新增零配置可运行的合成示例项目 `examples/demo-shop/`（Spring + MyBatis + Flyway SQL + TLA+ + 结构化 `RULE-*` + 漏改雷达）并纳入三平台 CI 自测；补齐 `README.zh-CN.md`、`CONTRIBUTING.md` 及 `project-profile.schema.json` / `profile-reference.md` 遗漏字段。

## 2.4.0 — 2026-12-08

成熟化阶段 4 & 5：跨技术栈预设与多语言扫描补强、三语言通用原生门禁、结构化真相规则行、`ack` 质量把关与开源 CI 矩阵。

- **跨技术栈预设与扫描增强（`presets.py` + `scan.py` + `contracts.py`）**：
  - `init --preset <auto|spring-mybatis-vue|spring-mybatis|fastapi|nestjs|go|generic> [--dry-run]`：支持自动探测技术栈生成预设 profile，并提供不落盘预览模式。
  - 补强非 Java 栈抽取：FastAPI `APIRouter(prefix=...)` 路由拼接与 SQLAlchemy 写识别、NestJS 无参/带参 `@Controller` + Prisma `schema.prisma` 模型/列解析与写调用识别、Go `Gin/Chi/net-http 1.22` 路由与 SQL 读写边。
- **真相层规则结构化与 `ack` 质量把关（`verify.py` + `query.py` + `watermark.py`）**：
  - 支持结构化规则表行 `| RULE-XXX-01 | 规则描述 | 应然来源编号 | @anchor | 状态 |`：自动校验全局 ID 唯一性、应然来源非空、实然代码锚点存在与状态合法性（可选 `requireStructuredRules` 设为必填）；新增 `query --rule <ID|关键词>` 精确检索并接入 `query --drifts`。
  - `sync --advance-watermark` 新增 `WEAK_ACK_REASON`（过短或 `ok`/`无影响` 等敷衍理由）与 `DUPLICATE_BULK_ACK`（3 个以上节点复制粘贴同一理由）告警，支持 `rejectWeakAcks: true` 升级为硬阻断。
- **跨语言通用原生门禁、钩子与多工具开源封装**：
  - 新增 `gates/junit/DomainGraphGateTest.java`、`gates/pytest/test_domain_graph_gate.py`、`gates/vitest/domainGraphGate.mjs` 三套零外部进程门禁模板，三语言共享跑通 `fingerprint_vectors.json`。
  - 新增可选 `hooks/pre-commit`、多智能体清单 `plugins/{claude-code,codex,antigravity,gemini-cli}/`、`SECURITY.md` 与 GitHub Actions 三平台（Ubuntu / Windows / macOS × Python 3.10–3.13 + Node 20）CI 工作流。

## 2.3.0 — 2026-12-08

成熟化阶段 3：增量缓存提速、Git 重命名自动修锚与近似候选、`doctor` 建图顾问与 `draft` 节点自动起草。

- **增量扫描缓存（`engine/domain_graph/cache.py`）**：
  - 基于文件 `(size, mtime_ns)` 清单签名与 Git index 同款 2 秒防竞态内容摘要（racy-clean guard），缓存自动存放于 `.git/domain-graph-scan-cache.json`（不污染工作区、不干扰图谱内容指纹）。
  - 热缓存命中时，`scan` / `verify` 在数千文件多仓项目上从 ~10 秒降至 **< 0.3 秒**（支持 `--no-cache` 强制冷扫）。
- **`DEAD_*` 近似候选与 `fix-anchors` 自动修锚（`engine/domain_graph/assist.py`）**：
  - `verify` 所有 `DEAD_*` 断链错误自动附带编辑距离最相近的候选提示（`did you mean: ...?`）。
  - 新增 `fix-anchors [--since-ref <sha>] [--apply] [--include-inferred] [--advise-density]`：结合主仓与兄弟仓 `git diff -M` 重命名检测（`EXTRACTED` 确定性替换）与高置信度模糊匹配（`INFERRED`），一键修复类/XML/前端文件/节点改名后的失效锚点，并给出超密度节点的冗余标量列剥离建议。
- **`doctor` 建图顾问与 `draft` 节点自动起草**：
  - 新增 `doctor`：无需前置 profile 即可统计主/兄弟仓代码规模、技术栈、多 XML 共享表、状态机热点与 TLA 模型，机械输出 `SKIP_OR_README_ONLY` / `LITE` / `FULL` 建图建议与推荐预设。
  - 新增 `draft [--out-dir <dir>] [--write]`：根据全类型代码图自动按领域模块聚类起草 `capabilities/cap-*.md` 与跨模块共享表 `lineage/shared-*.md` 骨架（预填真实端点、服务、表、读写 XML、前端模块与雷达模板，永不覆盖已有节点）。

## 2.2.0 — 2026-12-08

成熟化阶段 2：数据契约层、全类型代码图、读写边分离、字段级血缘与聚焦降噪排序。

- **全类型与数据契约层入图（`engine/domain_graph/contracts.py`）**：
  - 突破以往仅限 `*Controller/*Service/*Mapper` 的后缀过滤，按 `package` + `import` 消歧纳入全部生产类型：`ReqVO/RespVO/VO/DTO`（`USES_CONTRACT`）、`DO/Entity`（`@TableName`/`@Table`/命名约定 → `MAPS_TABLE`）、`Mapper<DO>`（`MANAGES_ENTITY`）、`Convert`（`USES_CONVERT`/`CONVERTS_TYPE` + `@Mapping`）、`Enum`（`USES_ENUM`）、定时任务/监听器（`job`）及全部领域规则与组件类（`component`）。
  - 同名类按包后缀自动消歧，消除简单类名覆盖冲突；补齐前端兄弟仓 `.vue/.tsx/.ts` 模块导入边（`FE_IMPORTS`）及 Python/TypeScript 模型抽取。
- **读写分离与 TLA+ 写入通道机械导出（`query --writers`）**：
  - MyBatis XML 解析 `<sql>` 片段引用并按语句拆分为 `READS_TABLE`、`WRITES_TABLE` 与 `LOCKS_TABLE`（`FOR UPDATE`）；同步识别业务层对 ORM 写方法的直接调用（`CALLS_REPO_WRITE`）。
  - 新增 `query --writers <表|实体>`，一键导出常规写入服务、旁路/定时任务写入通道（`bypassAndAsyncWriters`）、入口控制器与未覆盖写入方，直接供 TLA+ `Next` 建模消费。
- **跨层字段血缘（`query --field`）**：提取数据库列、`DO/Entity` 字段（含 `@TableField`）、`VO/DTO` 字段、MapStruct `@Mapping` 与 XML `resultMap`/`#{param}`，支持 `query --field <表.列|类.字段|字段名>`（及 `query --impact <table>.<col>` 自动联动）。
- **1:1 零跳配对、上帝节点阻尼与聚焦桥接**：
  - `Interface <-> Impl`（单/双实现）与 `Mapper <-> Mapper.xml` 作为零跳结构配对，解决分层调用链跨 4 跳断连问题；2 跳遍历自动阻断高入度枢纽与枚举的反向扩散。
  - 未直接锚定的 `VO/DO/组件类` 在 `query`、`triage` 与 `eval` 中自动经 1 跳代码邻居桥接至所属 `flows/lineage/infra` 节点，并对宽泛目录节点降噪。
- **独立开源仓库化**：补齐 `pyproject.toml`（零依赖 `domain-graph` CLI）、Apache-2.0 `LICENSE`、`README.md` 与 `schemas/*.schema.json`，全仓文档与代码 100% 去除特定项目内部术语。

## 2.1.0 — 2026-12-08

成熟化阶段 1：内置历史回放评测与治理健康度度量（`eval`）。

- 新增 `eval` 子命令（`engine/domain_graph/eval.py`）：完全按 `project-profile.json` 监控范围回放真实 Git 共同修改提交，零项目硬编码。
- **防答案泄露时间切分（`--split-at auto|<ref>|<ISO>|none`）**：自动识别图谱首次入库提交时间，分桶输出 `overall`、`postGraph`（建图后严格样本外）与 `preGraph`（建图前历史参照）。
- **多维预测对比**：同时评测 `docGraph`、`docFocused`（剔除目录/账本型宽泛节点）、`codeGraph`、`union` 与 `focusedUnion` 的召回率、精确率、推荐集合大小（中位数 / P90）、零命中率，以及按文件角色（`ReqVO`、`RespVO`、`VO/DTO`、`DO/Entity`、`Convert`、`Enum`、`Controller`、`Service`、`Mapper`、`MapperXML` 等）的漏掉率分布。
- **治理遥测（`governance`）**：聚合 `graph-state.json` 历史推进记录中的累计 `ack`、反复被 `ack` 的粗粒度热点节点比例、过短/敷衍 `ack` 警告、`repin` 次数、豁免到期状态与超密度节点计数。
- `scan()` 新增统一 `entityNodes` 映射（向后兼容 `_meta/code-graph.json`），为阶段 2 接入数据契约层（VO/DO/Convert/Enum 与读写边）预留统一实体表。

## 2.0.0 — 2026-12-08

按甲方评审报告整改（单引擎 + 堵门禁漏洞 + 补回代码图 + 决策框架 + 委派协议）。

### 架构
- 引擎改为可 vendor 的包 `engine/domain_graph/`（common/profile/scan/verify/watermark/query/triage/export_html/cli），
  `scripts/domain_graph_cli.py` 仅为兼容入口；HTML 模板独立为 `graph_template.html`。
- 删除所有特定项目的默认配置（旧版残留的兄弟仓路径、领域枚举、类名正则与模块范围）；
  没有 `project-profile.json` 直接报 `PROFILE_MISSING`，不再静默兜底。
- 覆盖率规则完全由 profile `coverage[]` 声明（files/list/regex/dirs/endpoints/mapperXmls/dbDocTables/dbViews/tla，支持分组与文本提及）。
- 指纹规范 v1 文档化，并提供 `fingerprint_vectors.json` 共享测试向量供原生门禁（Java 等）对齐。

### 扫描准确性
- Spring 路由改为结构化注解解析（数组路径、无参 Mapping、`method=` 属性、注释剥离），`@ControllerAdvice` 不再误判为控制器；
  非字面量路由报告 `ROUTE_PARSE_SKIPPED`，不猜。
- 迁移按版本号自然排序执行 CREATE / ALTER ADD / DROP / RENAME COLUMN / DROP TABLE|VIEW。
- 状态机原型正则收紧并可在 profile 覆盖；热点全量返回计数，不再静默截断；支持 `hotspotExclude`。
- 完整代码图落盘 `_meta/code-graph.json`（不再只留 200 条样本）。

### 门禁
- 水位改为三枚内容指纹：监控树 / 图谱内容（推进后再改图谱即失配）/ 门禁引擎（vendored 引擎 + 薄封装 + 原生门禁）。
- `advance` 要求：strict 校验通过且非 degraded；受影响节点要么内容有变化，要么逐个 `--ack 节点=理由`；
  门禁变更必须 `--repin-gate "<批准理由>"`，记入 `gateHistory`。
- 对齐只看内容指纹；base 提交不可达（rebase/squash/amend）只影响受影响清单；兄弟仓只看 `monitoredPrefixes` 内的提交；
  推进时记录 `dirtyAtAdvance`，已覆盖的未提交改动提交后不会重复报受影响。
- fail-closed：缺必需兄弟仓即报错；`EMPTY_DENOMINATOR` 防止空分母放行；无法校验的锚点计入 `unverified`。
- `[AMBIGUOUS:AMB-xxx]` 必须带 ID 且登记到账本（不再因“链接了账本”而豁免）；雷达改为按 id 解析行，`N/A` 必须带理由；
  Java 成员校验剥离注释；新增 `ANCHOR_DENSITY` 警告；`suppressions`（owner/reason/expires，过期即报错）。

### 决策与流程
- 新增 `triage`（T0/T1/T2 机械分级）；`query --impact` 返回文档节点 ∪ 代码图邻居，并列出“代码可达但图谱未覆盖”的实体；
  `--path` 默认绕开账本类枢纽节点；过短查询被拒绝。
- SKILL.md 重写为中文：Mode 0/A/B/C/D 路由、两轴真相层级、输出纪律；新增 profile 参考、错误码手册、委派协议。
- `--batch N` 由命名阶段 `--stage scaffold|authoring|strict` 取代（旧参数仍兼容）；`--report` 输出完整错误清单。

## 1.x
- 单文件 2032 行 CLI（已备份，不再维护）。
