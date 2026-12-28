# `cotouch` 零配置日常使用指南（Level-0 · 95% 默认场景）

> 第一次接触 `cotouch`？先运行 `cotouch demo`（10 秒内在临时项目里亲眼看到跨层漏改拦截，不碰你的任何文件）。

默认情况下，`cotouch` 运行在 **`Level-0` 零文档模式**：不需要创建 `docs/cotouch/` 目录、不需要手写任何架构 Markdown、不需要安装第三方 Python 包或向量数据库。所有图谱与 FTS5 词法索引均保存在单个本地文件 `.git/cotouch.sqlite` 中（0 仓库污染）。

---

## 1. 单仓、前后端分离双仓与多仓集群接入

> **最小权限安全边界（`root-only` 默认作用域）**：对任意裸仓库直接运行 `cotouch` 或 MCP 工具时，引擎严格只读取 `--root` 目录内部，绝不自动越界扫描未授权的父目录或隔壁文件夹。跨仓库分析均通过显式 `--peer` 或 `mesh sync` 授权开启。

### A. 单仓库 / 同仓多包 Monorepo

```bash
cd <your-repo>
cotouch setup                  # 默认：无感 Grep 图谱增广 + 5 行常驻规则 + 内置 SKILL.md + MCP + Git 钩子
# cotouch setup --strict       # 进阶：开启 AI 交卷 Stop 硬拦停与 HOLD 改前硬门禁
# cotouch setup --target all   # 一次性写入 Claude / Cursor / Windsurf / Antigravity / Codex / Copilot 配置
# cotouch setup --uninstall    # 一键干净卸载所有由 cotouch 写入的钩子、规则块、MCP 与内置 Skill
```

### B. 前后端分离双独立 Git 仓（显式 `--peer` 一次绑定）

在后端仓（或前端仓）冷启动时显式指定一次隔壁仓库路径，`setup` 会将 `--peer` 自动固化进本地 IDE 钩子、MCP 启动参数与 Git `pre-commit` 脚本中，后续日常对话无需重复传参：

```bash
cd /work/mall-backend
cotouch setup --peer ../mall-admin-web
# 或者显式授权扫描一次同级目录互补前后端仓：
# cotouch setup --discover-peers
```

单次命令行临时联扫也可直接传 `--peer`（支持多个 `--peer`，或环境变量 `COTOUCH_PEERS=../web,../admin`）：

```bash
cotouch shape-check --peer ../mall-admin-web
cotouch check-diff  --peer ../mall-admin-web --strict
```

### C. N 仓微服务网格（网关 + 多后端服务 + 多前端）

使用 `mesh sync` 生成显式集群契约注册表，穿透跨仓网关重写、HTTP、gRPC `.proto`、RocketMQ `Topic:Tag` 与共享物理表：

```bash
cotouch mesh sync   --repos gw=../api-gateway,order=../order-svc,pay=../pay-svc,web=../admin-web --out .cotouch/contract-registry.json
cotouch mesh impact --mesh-registry .cotouch/contract-registry.json --target "POST /api/orders/create"
cotouch check-diff  --mesh-registry .cotouch/contract-registry.json --strict
```

---

## 2. 常用 CLI 命令速查表

日常在 AI 助手里只需正常用自然语言对话（或输入唯一口令 `/cotouch` / `cotouch auto`）。需要在终端或脚本里直接调用时，常用命令如下：

| 命令 | 何时使用 | 示例 |
| --- | --- | --- |
| **`cotouch auto [输入]`** | 零记忆智能单入口 | `cotouch auto`（有改动跑 `check-diff`，干净工作区跑 `shape-check`）<br/>`cotouch auto "订单超时取消"`（自动走 `locate`）<br/>`cotouch auto OrderService#cancel`（自动走 `brief`） |
| **`cotouch locate "<关键词>"`** | 不知道具体文件名时冷启动找入口 | `cotouch locate "优惠券退回 ERR_COUPON_409"` |
| **`cotouch brief <目标>`** | 改代码前看跨层爆炸半径与旁路写手 | `cotouch brief OrderService#capturePayment`<br/>`cotouch brief "POST /api/orders/cancel"`<br/>`cotouch brief src/views/order/detail.vue` |
| **`cotouch check-diff`** | 改完代码 / 提交前查跨层漏改 | `cotouch check-diff`（日常检查）<br/>`cotouch check-diff --strict`（存在 `HIGH` 确定性断链时返回 `exit 1`） |
| **`cotouch shape-check`** | Day-1 存量体检（无需 `git diff`） | `cotouch shape-check --peer ../web`（查 404 孤儿接口、6 层 DTO↔TS 字段错位、权限缺口、1-WL 同群离群与线序列化精度隐患）<br/>`cotouch shape-check --since-watermark`（仅对滞后水位区间的兄弟仓增量做契约对账） |
| **`cotouch eval --learn-rules`** | 从 Git 历史自动提炼本仓专属共改规则 | `cotouch eval --learn-rules --apply-rules`（CEGIS/ROSE 历史回放验证后写入团队共享 `.cotouch/learned-rules.json`；日常 `setup` / `post-commit` 也会自动增量演化） |
| **`cotouch prune --prune-learned-rules`** | 淘汰低采纳率的陈旧演化规则 | `cotouch prune --prune-learned-rules`（基于 Beta-Binomial 后验精度将高频被忽略规则归档为 `DISABLED` 墓碑，防止重新复活） |
| **`cotouch route-map`** | 导出前端 → 网关 → 后端 → 表全景路由图 | `cotouch route-map --peer ../web --include-unused` |
| **`cotouch api-impact`** | 评估修改单个 HTTP 接口的风险档案 | `cotouch api-impact "POST /order/update/close" --peer ../web` |
| **`cotouch trace <起点> <终点>`** | 追踪任意两点间的最短跨栈路径 | `cotouch trace orderDetail.vue oms_order --peer ../mall` |
| **`cotouch query --writers`** | 穷举某张表 / Store / 缓存 / MQ 的所有写点 | `cotouch query --writers oms_order` |
| **`cotouch query --field`** | 追踪单个字段的跨层血缘 | `cotouch query --field oms_order.pay_type` |
| **`cotouch export`** | 导出零 CDN 单文件交互式五泳道 HTML 图谱 | `cotouch export --diff --out /tmp/diff-graph.html`<br/>`cotouch export --focus OrderService --out /tmp/order.html` |

---

## 3. 内网 GitLab CI / GitHub Actions 合并请求（MR / PR）一行卡点

`cotouch` 100% 离线运行、零外部依赖，非常适合在内网自建 GitLab Runner 或 Jenkins 中拦截跨层漏改（仅 `HIGH` 确定性契约断链返回非零退出码）：

```bash
# GitLab CI Merge Request 示例
pip install cotouch
cotouch check-diff --root . --base "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --strict
```

---

## 4. 如何处理 `MEDIUM` 旁路提醒与 `blindSpots` 盲区交接？

1. **确认无需联动的 `MEDIUM` 提醒（`// cotouch-ack` 行内消音）**：
   - `HIGH` 代表 100% 确定性的契约破坏（如删了前端正在读的 VO 字段、Mapper 接口找不到 XML SQL、前端 URL 改成 404），必须修复。
   - `MEDIUM` 代表共享表/共享缓存/MQ 旁路联动提醒（如你改了手动关单状态，引擎提醒你 `@Scheduled OrderTimeOutCancelTask` 也在写同一张表）。如果你核实后确认定时任务无需跟着改，只需在当前改动行尾或文件顶部加一行注释即可永久消音该条提醒：
     ```java
     order.setStatus(CLOSED); // cotouch-ack: OrderTimeOutCancelTask (已核实超时任务走独立状态分支)
     ```
     *(Python / YAML / SQL 分别使用 `# cotouch-ack: ...` 或 `-- cotouch-ack: ...`)*
2. **看到 `blindSpots` 时该怎么办？**
   - 当后端返回无泛型 `Result<?>` / `Map`（`RAW_RESPONSE_WRAPPER`）或前端用了高度动态的自定义请求工厂（`LOW_FE_EXTRACTION`）时，静态规则不会硬猜避免误报，而是输出 `blindSpots` 点名具体那 1–2 个文件（并附上 FTS5 `[HEURISTIC]` 候选线索），提醒你或宿主 AI 直接打开该文件核对一眼。

---

## 5. 常见问题排障（FAQ）

- **Q：Windows 终端或 Cursor/Windsurf 没有自动生成规则文件？**
  - 默认 `cotouch setup` 会自动探测仓库已有的 IDE 目录（并默认配置 Claude Code + Git 钩子）。如果你使用 Cursor / Windsurf / Antigravity / Trae / Codex，只需显式指定一次：`cotouch setup --target cursor`（或 `--target all`）。
- **Q：前端用了项目自定义的请求封装函数（如 `defHttp.post({ url })`），`route-map` 识别率偏低怎么办？**
  - 引擎已内置常见 Axios / Alova / Ky / `uni.request` 封装识别；若是特殊自研工厂，`shape-check` 会诚实报出 `LOW_FE_EXTRACTION` 与候选文件，你也可在可选配置文件中声明 `frontendRequestHelpers` 补充自定义方法名。
- **Q：需要树语法级（`tree-sitter`）可选增强精度吗？**
  - 默认纯 Python 标准库零依赖即可开箱运行；若本机环境允许安装二进制 wheel，可选执行 `pip install "cotouch[ast]"` 自动启用 Java / TypeScript / Vue / Go 的 `tree-sitter` 解析加速。
