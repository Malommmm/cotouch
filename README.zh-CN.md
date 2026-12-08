# domain-graph

[English](README.md) | 简体中文

**终结多层与多仓代码库中“改一处、漏三处”的跨层漏改回归。**

`domain-graph` 将**确定性、零依赖的全类型代码与数据契约血缘图**（`code-graph.json`）与**人类/智能体共同维护的业务真相节点**（`docs/domain-graph/*.md`）结合在一起，并由**三指纹防作弊水位门禁**与可选的 **TLA+ 形式化不变量锚点**协同守护。

- **零运行时依赖**：纯 Python 3.10+ 标准库 + `git`。无需向量数据库、零联网请求、无需原生编译。
- **跨智能体工具通用**：既可作为独立 CLI（`domain-graph` / `python scripts/domain_graph_cli.py`）使用，也可直接作为 Antigravity、Claude Code、Codex、Cursor 与 Gemini CLI 的原生插件/技能安装。
- **反古德哈特（Anti-Goodhart）门禁**：基于内容寻址的三枚指纹（`monitoredTree` 监控源码、`graphContent` 图谱内容、`gateEngine` 门禁引擎）、强制逐节点 `--ack <节点>=<理由>`（内置敷衍理由与批量粘贴拦截）、显式 `--repin-gate` 审计留痕、`[AMBIGUOUS:AMB-xxx]` 账本闭环，以及 Python / JUnit / Vitest 共享的跨语言黄金测试向量 `fingerprint_vectors.json`。
- **内置历史回放评测（`eval`）**：基于真实 Git 共同修改历史量化召回率、推荐集合中位数、零命中率及各文件角色漏掉分布，自动按图谱入库拓扑节点做防答案泄露前后切分。

---

## 10 秒零配置体验（内置 `examples/demo-shop`）

```bash
# 无需 pip install，直接用 Python 3.10+ 标准库运行：
python scripts/domain_graph_cli.py verify --root examples/demo-shop --strict-100
python scripts/domain_graph_cli.py query --root examples/demo-shop --writers orders
python scripts/domain_graph_cli.py query --root examples/demo-shop --field orders.total_cents
python scripts/domain_graph_cli.py query --root examples/demo-shop --rule RULE-ORD-01
```

## 60 秒接入你的项目

```bash
# 可选安装全局命令（或直接调用 python scripts/domain_graph_cli.py）
pip install -e .

# 1. 机械评估项目是否值得建图，并按自动识别的技术栈预设初始化
domain-graph doctor --root /path/to/your-project
domain-graph init --root /path/to/your-project --preset auto

# 2. 扫描路由、全类型代码与契约图、读写分离边，并自动聚类起草节点骨架
domain-graph scan --root /path/to/your-project --write-code-graph
domain-graph draft --root /path/to/your-project --out-dir /tmp/drafts

# 3. 查询爆炸半径、表写入通道（供 TLA+ Next 建模）、跨层字段血缘或结构化规则
domain-graph query --root /path/to/your-project --impact OrderService
domain-graph query --root /path/to/your-project --writers orders
domain-graph query --root /path/to/your-project --field orders.total_amount
domain-graph query --root /path/to/your-project --rule RULE-ORD-01

# 4. 编码前对改动集做 T0 / T1 / T2 机械风险分级
domain-graph triage --root /path/to/your-project

# 5. 严格校验 100% 分母覆盖率与锚点存活后推进三指纹水位
domain-graph verify --root /path/to/your-project --strict-100
domain-graph sync --root /path/to/your-project --advance-watermark --repin-gate "initial bootstrap"

# 6. 在真实 Git 历史提交上评测共同修改召回率（自动时间切分防泄露）
domain-graph eval --root /path/to/your-project --split-at auto
```

## 多智能体工具安装

- **Antigravity 插件**：`git clone https://github.com/Malommmm/deep-graph.git ~/.gemini/config/plugins/domain-graph`（自动识别根目录 `plugin.json` + `skills/domain-graph/SKILL.md`）
- **Claude Code / Codex 技能**：`git clone https://github.com/Malommmm/deep-graph.git ~/.claude/skills/domain-graph` 或 `~/.agents/skills/domain-graph`（同时内置 `.claude-plugin/plugin.json` 与 `.codex-plugin/plugin.json`）
- **Gemini CLI 扩展**：`gemini extensions install https://github.com/Malommmm/deep-graph.git`（自动识别 `gemini-extension.json` -> `SKILL.md`）
- **项目内固定版本副本（推荐用于 CI 门禁钉死）**：`python scripts/domain_graph_cli.py vendor --dest <your-repo>/scripts/domain_graph_engine`

---

## 诚实的能力边界矩阵

| 技术栈 / 层级 | 解析精度 | 抽取范围 |
| --- | --- | --- |
| **Java / Kotlin + Spring MVC** | **结构化确定性（`EXTRACTED`）** | 平衡括号注解解析（`@RequestMapping` 数组、`method=` 属性、剥离注释、排除 `@ControllerAdvice`）、按 `package + import` 消歧的全类型代码图（`Controller`、`Service`、`Component/Rule/Guard`、`ReqVO/RespVO/DTO`、`DO/Entity`、`Convert`、`Enum`、`Mapper`、`Job`）、`@TableName` / `@TableField` 映射及 ORM 写方法调用。 |
| **MyBatis Mapper XML & SQL DDL** | **结构化确定性（`EXTRACTED`）** | 按版本号自然排序重放 DDL（`CREATE`、`ALTER ADD/DROP/RENAME COLUMN`、`DROP TABLE/VIEW`）、`<resultMap>` 字段映射、`<include refid>` 片段展开，以及语句级 **`READS_TABLE` / `WRITES_TABLE` / `LOCKS_TABLE`** 分离。 |
| **FastAPI / NestJS + Prisma / Go / Vue / React** | **启发式（`INFERRED`）** | `APIRouter(prefix=...)` 与 NestJS/Go 路由装饰器、Prisma `schema.prisma`（`@@map` / `@map`）与 SQLAlchemy `__tablename__` / TypeORM `@Entity`、Pydantic/TS DTO 接口、前端 HTTP 调用及仓内模块导入（`FE_IMPORTS` / `DEPENDS_ON`）。 |
| **TLA+ 形式化模型（`.tla`）** | **结构化确定性（`EXTRACTED`）** | 模块符号与 `Inv_*` 安全不变量，经 `@tla-spec:Model.tla#Inv_*` 锚定后自动将后续触及改动升级为 `T2`。 |

---

## 与 Graphify 的关系

`domain-graph` 与 [Graphify](https://github.com/Graphify-Labs/graphify) 互补而非竞争：
- **吸收自 Graphify 的工程理念**：本地确定性抽取、三级置信度标签（`EXTRACTED` / `INFERRED` / `AMBIGUOUS`）、上帝节点（God-Node）枢纽识别，以及零外部 CDN 的单文件交互式 `graph.html`。
- **`domain-graph` 解决的额外问题**：双轴业务真相管理（需求/决策契约的“应然” vs 代码实现的“实然”，精准暴露 `CONTRACT_DRIFT`）、项目专属防漏改雷达（Blast-Radius Radar）、面向 TLA+ 状态机的全量写入/旁路通道机械导出、非循环三指纹水位门禁，以及基于 Git 共同修改历史的量化回放评测（`eval`）。

## 贡献与安全策略

请参阅 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。开源许可证为 Apache-2.0（见 [LICENSE](LICENSE)）。
