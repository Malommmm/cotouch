# `cotouch` v5 零配置使用指南

> 首次体验 `cotouch`？先执行 `cotouch demo`（在临时沙盒中演示超大 Vue 页面切片与 Tauri 跨层契约检查，结束自动清理，不碰你的任何文件）。

`cotouch` v5 为 **100% 离线原生 Rust 单二进制引擎**，零云端请求、零大模型 Token、默认严格 `root-only` 边界。本地代码图谱缓存保存在 `.git/cotouch.sqlite` 中，人工确认的需求演化时间线默认保存在仓库外的 `~/.cotouch/ledgers/<repo_id>/timeline.jsonl`（可通过 `COTOUCH_LEDGER_DIR` 覆写），保持业务工作区零污染。

---

## 1. 双渠道安装（`pip` / `npx` / Docker）

```bash
# 渠道 A：Python / PyPI（maturin 原生二进制 wheel）
pip install cotouch          # 或: uv tool install cotouch

# 渠道 B：Node / npm（自动匹配 @cotouch/cli-{darwin,linux,win32}-{arm64,x64}）
npx cotouch --version

# 渠道 C：离线 Docker MCP 服务（非 root 用户）
docker build -t cotouch .
docker run --rm -i -v "$PWD:/workspace" cotouch
```

---

## 2. 单仓与前后端分离双仓接入

> **最小权限边界（`root-only`）**：未显式传入 `--peer` 时，`cotouch` 严格只读写 `--root` 目录内部，绝不扫描上级或同级目录。

```bash
# 单仓 / Monorepo
cd <your-repo>
cotouch setup                              # 写入 .mcp.json、4 行 always_on 规则、Claude hooks 与 Git pre-commit
# cotouch setup --strict                   # 安装同时对全仓执行一次 --all 严格检查
# cotouch setup --uninstall                # 干净移除全部 cotouch 写入配置与 .git/cotouch.sqlite

# 前后端分离双仓（显式 --peer 一次绑定并持久化进 MCP / hooks）
cd /work/mall-backend
cotouch setup --peer admin=../mall-admin-web
```

---

## 3. 核心命令速查表

| 命令 | 用途 | 常用示例 |
| --- | --- | --- |
| `cotouch demo` | 零污染沙盒体验切片与跨层检查 | `cotouch demo` |
| `cotouch setup` | 接入 MCP、4 行规则、Claude hooks 与 `pre-commit` | `cotouch setup --peer ../web` |
| `cotouch slice` | 返回 `<=85` 行全页骨架目录与 1–2 跳字段级耦合切片 | `cotouch slice src/views/Order.vue:coupon --max-hops 2` |
| `cotouch brief` | 改前爆炸半径、同表旁路写手、受影响测试与最短路径 | `cotouch brief "POST /api/orders" --to orders` |
| `cotouch status` | 只读查看当前未提交改动清单与 `[cotouch ledger]` | `cotouch status --json` |
| `cotouch check` | 跨层契约校验（默认未提交 diff） | `cotouch check --strict` / `--all` / `--base HEAD~1` / `--since-watermark` |
| `cotouch timeline` | 管理人工确认的需求演化记录与局部 Git 历史 | `cotouch timeline add --id REQ-1 --title "..." --summary "..." --anchor src/a.ts:fn` |
| `cotouch export` | 导出 100% 离线零 CDN 单文件 HTML 图谱与清单看板 | `cotouch export --checklist --out /tmp/cotouch.html` |

*（隐藏兼容/集成入口：`mcp`、`hook <stage>`、`fingerprint`、`check-diff`、`shape-check`。）*

---

## 4. MCP 工具与防压缩 `[cotouch ledger]`

`cotouch mcp` 通过 stdio 提供 5 个精简工具：

- `cotouch_slice`：读 `>300` 行 Vue / Svelte / React / uni-app 页面前先切结构骨架与耦合区域。
- `cotouch_brief`：改前查询跨层影响、旁路写手、受影响测试及路径追踪。
- `cotouch_status`：只读获取未提交改动账本。
- `cotouch_check`：执行跨层契约校验（支持 `all`、`base` 与启动时已授权的 `peers` 子集）。
- `cotouch_timeline`：查询/新增/绑定/导出人工确认的需求演化记录及区域 Git 历史。

每次 MCP 返回及 `SessionStart(compact)` / `Stop` 钩子都会自动附带 `[cotouch ledger]` 摘要，防止长对话压缩后遗忘未修的 `[!] HIGH` 断链。

---

## 5. CI 门禁与 `// cotouch-ack` 消音

```bash
# CI / PR 门禁示例（仅确定性 HIGH 返回 exit 1）
cotouch check --root . --base "$BASE_SHA" --strict
```

核实无需同步修改的 `MEDIUM` 提醒，可在对应行尾或文件顶部添加注释静默：

```java
order.setStatus(CLOSED); // cotouch-ack: OrderTimeOutCancelTask
```

Python / YAML 使用 `# cotouch-ack: <Target>`，SQL 使用 `-- cotouch-ack: <Target>`。
