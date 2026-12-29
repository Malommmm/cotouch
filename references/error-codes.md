# `cotouch` v5 错误码速查手册

- **`HIGH`（确定性跨层契约断链）**：在 `cotouch check --strict` 与 Git `pre-commit` 中返回非零退出码阻断提交，必须修复。
- **`MEDIUM`（隐式通道与结构风险提醒）**：默认不阻断退出码；确认无需联动时可在行尾或文件顶部添加 `// cotouch-ack: <Target>`（Python/YAML 用 `# cotouch-ack:`，SQL 用 `-- cotouch-ack:`）静默。

---

## 1. `HIGH` 确定性阻断码

| 错误码 | 含义 | 修复建议 |
| --- | --- | --- |
| `TAURI_ARG_MISMATCH` | 前端 `invoke('cmd', { ... })` 参数与 Rust `#[tauri::command]` 签名不一致 | 对齐前端传参键名或 Rust 参数名/必填项 |
| `FE_ORPHAN_API` | 前端 HTTP 请求在后端找不到匹配路由或 HTTP 方法冲突（含网关重写后） | 修正前端 URL/动词，或补齐 `--peer` 兄弟仓/后端路由 |
| `DTO_FIELD_MISSING` | 后端 DTO/VO/响应模型删改字段，耦合前端 TS/Vue 仍引用旧字段 | 同步更新前后端字段名或保留兼容字段 |
| `SQLX_SCHEMA_DRIFT` | Rust SQLx 查询引用的表列在 Postgres 迁移脚本中不存在或被删除 | 补齐 SQL 迁移列或修正查询列名 |
| `UNBOUND_MAPPER_XML_METHOD` | Java Mapper 接口方法在绑定 `Mapper.xml` 中缺少对应 SQL 语句 id | 在 `Mapper.xml` 中补齐或同步语句 id |
| `DDL_COLUMN_UNSYNCED` | SQL DDL 迁移新增/删改列，但关联实体类未同步 | 同步更新 Entity / Model 字段与映射 |
| `ENTITY_FIELD_UNSYNCED` | 持久化实体字段增删改，但显式 MyBatis `<resultMap>` 或 XML 未同步 | 同步更新对应 `Mapper.xml` 映射列 |
| `STORE_MEMBER_MISSING` | Pinia / Zustand Store 删除或改名成员，但消费组件仍在引用 | 同步更新所有消费该成员的前端组件 |
| `PERMISSION_CODE_UNSYNCED` | 后端权限注解码与前端 `v-hasPermi`/`v-auth` 权限码漂移 | 对齐前后端权限标识符 |
| `SERVER_ACTION_BROKEN` | 前端引用的 Next.js Server Action 导出已删除、改名或跨模块失配 | 修正导入路径/函数名或恢复对应 Server Action |

---

## 2. `MEDIUM` 旁路与静态风险提醒码

| 错误码 | 含义 | 处理建议 |
| --- | --- | --- |
| `BYPASS_WRITER_UNTOUCHED` | 修改写表方法时，存在未触碰的同表 `@Scheduled`/`@Async`/MQ/跨模块写手 | 核对异步/定时写路径是否需要同步（无需则 `// cotouch-ack`） |
| `ENUM_CONSUMER_UNTOUCHED` | 后端状态/类型枚举改动时，耦合的消费方未同步触碰 | 核对所有分支/任务对新枚举值的处理 |
| `STORE_BYPASS_MUTATOR_UNTOUCHED` | 修改 Store 结构时，存在未触碰的路由守卫/拦截器等旁路写入方 | 检查旁路 `$patch`/写入逻辑是否兼容 |
| `EVENT_CONSUMER_UNTOUCHED` | 事件/MQ 发送端变更时，耦合消费方未同步触碰 | 核对消息载荷与消费者反序列化逻辑 |
| `CACHE_CHANNEL_UNTOUCHED` | 缓存写入/清理方变更时，共享同一 Key 的对端未触碰 | 核对缓存结构与失效策略一致性 |
| `SIBLING_OVERRIDE_ASYMMETRY` | 同基类兄弟子类覆写钩子不对称（可能遗漏新钩子或仍覆写旧钩子） | 核对高亮的孤立/历史子类 |
| `COHORT_AUTH_ASYMMETRY` | 同类写接口群中少数端点缺失主流权限/守卫注解 | 核实是否应补齐鉴权或显式豁免 |
| `SPRING_PROXY_SELF_INVOCATION` | Spring 组件内部直接调用同类带切面注解的方法，导致代理失效 | 拆至独立 Bean 或通过代理引用调用 |
| `LOMBOK_BOOLEAN_IS_WIRE_DRIFT` | Lombok 基本类型 `boolean isXxx` 经 Jackson 序列化为 `xxx` 引起字段名偏差 | 改用包装类 `Boolean` 或显式 `@JsonProperty` |
| `JACKSON_FORMAT_CONFLICT` | 自定义 Jackson 编解码器可能静默忽略字段上的 `@JsonFormat` | 确认是否实现 `Contextual*` 按字段派发 |
| `JS_PRECISION_LOSS_RISK` | 64/128 位整型字段暴露给 JS/TS `number` 存在 `> 2^53 - 1` 精度截断风险 | 序列化为字符串并在前端以 `string` 接收 |
| `COCHANGE_REMINDER` | 命中 Git 历史共改耦合文件提醒 | 核对提示文件是否需联动修改（无需则 `// cotouch-ack`） |

---

## 3. 跨语言指纹门禁基准

`gates/fingerprint_vectors.json`（SHA-256 冻结校验见 `tests/test_repo_hygiene.py`）确保 Rust `cotouch fingerprint`、`gates/pytest/test_cotouch_gate.py`、`gates/vitest/cotouchGate.mjs` 与 `gates/junit/CotouchGateTest.java` 在 Unicode 路径排序与 CRLF 归一化下字节级一致。
