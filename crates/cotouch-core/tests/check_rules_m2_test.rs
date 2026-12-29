use std::fs;
use std::path::Path;
use std::process::Command;

use cotouch_core::schema::ChecklistSeverity;
use cotouch_core::{index_workspace, run_check, CheckOptions};

fn write_file(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dir");
    }
    fs::write(full, content).expect("write file");
}

fn git(repo: &Path, args: &[&str]) {
    let status = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .status()
        .expect("run git");
    assert!(status.success(), "git {args:?} failed");
}

fn init_git_repo(repo: &Path) {
    git(repo, &["init", "-q"]);
    git(repo, &["config", "user.email", "bench@example.com"]);
    git(repo, &["config", "user.name", "Benchmark"]);
    git(repo, &["add", "-A"]);
    git(repo, &["commit", "-qm", "baseline"]);
}

fn baseline_files() -> Vec<(&'static str, &'static str)> {
    vec![
        (
            "db/migration/V1__init.sql",
            "CREATE TABLE trade_order (\n  id BIGINT PRIMARY KEY,\n  status VARCHAR(32) NOT NULL,\n  amount_cents INT NOT NULL\n);\n",
        ),
        (
            "src/main/java/acme/trade/TradeOrderDO.java",
            "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableField;\nimport com.baomidou.mybatisplus.annotation.TableName;\n\n@TableName(\"trade_order\")\npublic class TradeOrderDO {\n  private Long id;\n  private String status;\n  private Integer amountCents;\n  public void setStatus(String s) { this.status = s; }\n}\n",
        ),
        (
            "src/main/java/acme/trade/OrderStatusEnum.java",
            "package acme.trade;\n\npublic enum OrderStatusEnum {\n  CREATED,\n  PAID,\n  CANCELLED;\n}\n",
        ),
        (
            "src/main/java/acme/trade/OrderMapper.java",
            "package acme.trade;\nimport org.apache.ibatis.annotations.Mapper;\nimport org.apache.ibatis.annotations.Select;\n\n@Mapper\npublic interface OrderMapper {\n  TradeOrderDO selectById(Long id);\n  int updateStatus(TradeOrderDO row);\n}\n",
        ),
        (
            "src/main/resources/mapper/OrderMapper.xml",
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<mapper namespace=\"acme.trade.OrderMapper\">\n  <resultMap id=\"BaseResultMap\" type=\"acme.trade.TradeOrderDO\">\n    <id column=\"id\" property=\"id\"/>\n    <result column=\"status\" property=\"status\"/>\n    <result column=\"amount_cents\" property=\"amountCents\"/>\n  </resultMap>\n  <select id=\"selectById\" resultMap=\"BaseResultMap\">\n    SELECT id, status, amount_cents FROM trade_order WHERE id = #{id}\n  </select>\n  <update id=\"updateStatus\">\n    UPDATE trade_order SET status = #{status} WHERE id = #{id}\n  </update>\n</mapper>\n",
        ),
        (
            "src/main/java/acme/trade/TradeOrderService.java",
            "package acme.trade;\nimport org.springframework.data.redis.core.StringRedisTemplate;\nimport org.springframework.stereotype.Service;\n\n@Service\npublic class TradeOrderService {\n  private final OrderMapper orderMapper;\n  private final StringRedisTemplate redisTemplate;\n\n  public TradeOrderService(OrderMapper orderMapper, StringRedisTemplate redisTemplate) {\n    this.orderMapper = orderMapper;\n    this.redisTemplate = redisTemplate;\n  }\n\n  public TradeOrderDO getOrderSummary(Long id) {\n    return orderMapper.selectById(id);\n  }\n\n  public void payOrder(Long id) {\n    TradeOrderDO row = new TradeOrderDO();\n    OrderStatusEnum target = OrderStatusEnum.PAID;\n    orderMapper.updateStatus(row);\n  }\n\n  public void cancelOrder(Long id) {\n    TradeOrderDO row = new TradeOrderDO();\n    orderMapper.updateStatus(row);\n    redisTemplate.delete(\"trade:order:detail\");\n  }\n}\n",
        ),
        (
            "src/main/java/acme/trade/OrderQueryService.java",
            "package acme.trade;\nimport org.springframework.data.redis.core.StringRedisTemplate;\nimport org.springframework.stereotype.Service;\n\n@Service\npublic class OrderQueryService {\n  private final OrderMapper orderMapper;\n  private final StringRedisTemplate redisTemplate;\n\n  public OrderQueryService(OrderMapper orderMapper, StringRedisTemplate redisTemplate) {\n    this.orderMapper = orderMapper;\n    this.redisTemplate = redisTemplate;\n  }\n\n  public TradeOrderDO getDetail(Long id) {\n    String cached = redisTemplate.opsForValue().get(\"trade:order:detail\");\n    TradeOrderDO row = orderMapper.selectById(id);\n    redisTemplate.opsForValue().set(\"trade:order:detail\", String.valueOf(row));\n    return row;\n  }\n}\n",
        ),
        (
            "src/main/java/acme/job/OrderExpireJob.java",
            "package acme.job;\nimport acme.trade.OrderMapper;\nimport acme.trade.OrderStatusEnum;\nimport acme.trade.TradeOrderDO;\nimport org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n\n@Component\npublic class OrderExpireJob {\n  private final OrderMapper orderMapper;\n\n  public OrderExpireJob(OrderMapper orderMapper) {\n    this.orderMapper = orderMapper;\n  }\n\n  @Scheduled(cron = \"0 */5 * * * ?\")\n  public void closeExpiredOrders() {\n    OrderStatusEnum expiredFrom = OrderStatusEnum.CREATED;\n    orderMapper.updateStatus(new TradeOrderDO());\n  }\n}\n",
        ),
        (
            "src/main/java/acme/mq/NotifyDispatchService.java",
            "package acme.mq;\nimport org.springframework.amqp.rabbit.core.RabbitTemplate;\nimport org.springframework.stereotype.Service;\n\n@Service\npublic class NotifyDispatchService {\n  private final RabbitTemplate rabbitTemplate;\n\n  public NotifyDispatchService(RabbitTemplate rabbitTemplate) {\n    this.rabbitTemplate = rabbitTemplate;\n  }\n\n  public void publishOrderPaid(Long orderId) {\n    rabbitTemplate.convertAndSend(\"order.paid.queue\", String.valueOf(orderId));\n  }\n}\n",
        ),
        (
            "src/main/java/acme/mq/PointsGrantConsumer.java",
            "package acme.mq;\nimport org.springframework.amqp.rabbit.annotation.RabbitListener;\nimport org.springframework.stereotype.Component;\n\n@Component\npublic class PointsGrantConsumer {\n  @RabbitListener(queues = \"order.paid.queue\")\n  public void onOrderPaid(String payload) {\n    Long.valueOf(payload);\n  }\n}\n",
        ),
        (
            "src/main/java/acme/web/OrderController.java",
            "package acme.web;\nimport acme.trade.TradeOrderDO;\nimport acme.trade.TradeOrderService;\nimport org.springframework.security.access.prepost.PreAuthorize;\nimport org.springframework.web.bind.annotation.GetMapping;\nimport org.springframework.web.bind.annotation.PostMapping;\nimport org.springframework.web.bind.annotation.RequestMapping;\nimport org.springframework.web.bind.annotation.RestController;\n\n@RestController\n@RequestMapping(\"/api/orders\")\npublic class OrderController {\n  private final TradeOrderService tradeOrderService;\n\n  public OrderController(TradeOrderService tradeOrderService) {\n    this.tradeOrderService = tradeOrderService;\n  }\n\n  @GetMapping(\"/summary\")\n  public TradeOrderDO summary(Long id) {\n    return tradeOrderService.getOrderSummary(id);\n  }\n\n  @PostMapping(\"/refund\")\n  @PreAuthorize(\"@ss.hasPermi('trade:order:refund')\")\n  public void refund(Long id) {\n    tradeOrderService.cancelOrder(id);\n  }\n}\n",
        ),
        (
            "web/src/store/useAuthStore.ts",
            "import { defineStore } from 'pinia'\n\nexport const useAuthStore = defineStore('auth-session', {\n  state: () => ({\n    token: '',\n    roles: [] as string[],\n  }),\n  actions: {\n    setToken(next: string) {\n      this.token = next\n    },\n  },\n})\n",
        ),
        (
            "web/src/router/permissionGuard.ts",
            "import { useAuthStore } from '../store/useAuthStore'\n\nexport function installPermissionGuard(router: any) {\n  router.beforeEach((to: any, _from: any, next: any) => {\n    const authStore = useAuthStore()\n    if (to.query.token) {\n      authStore.$patch({ token: String(to.query.token) })\n    }\n    next()\n  })\n}\n",
        ),
        (
            "web/src/api/orderApi.ts",
            "import axios from 'axios'\n\nexport function fetchOrderSummary(id: number) {\n  return axios.get('/api/orders/summary', { params: { id } })\n}\n\nexport function requestOrderRefund(id: number) {\n  return axios.post('/api/orders/refund', { id })\n}\n",
        ),
        (
            "web/src/views/OrderRefund.vue",
            "<template>\n  <div class=\"refund-panel\">\n    <button v-hasPermi=\"['trade:order:refund']\" @click=\"onRefund\">Refund</button>\n  </div>\n</template>\n<script setup lang=\"ts\">\nimport { useAuthStore } from '../store/useAuthStore'\nimport { requestOrderRefund } from '../api/orderApi'\n\nconst authStore = useAuthStore()\nasync function onRefund() {\n  if (authStore.token) {\n    await requestOrderRefund(1)\n  }\n}\n</script>\n",
        ),
    ]
}

fn baseline_content(rel: &str) -> &'static str {
    baseline_files()
        .into_iter()
        .find(|(p, _)| *p == rel)
        .unwrap()
        .1
}

#[test]
fn test_small_cohort_auth_asymmetry_medium_only_and_public_exemptions() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    let base_ctrl = |fourth_ann: &str| {
        format!(
            r#"package acme.web;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/orders")
public class OrderController {{
  @PostMapping("/create")
  @PreAuthorize("hasAuthority('order:write')")
  public void create() {{}}

  @PostMapping("/pay")
  @PreAuthorize("hasAuthority('order:write')")
  public void pay() {{}}

  @PostMapping("/ship")
  @PreAuthorize("hasAuthority('order:write')")
  public void ship() {{}}

  @PostMapping("/callback")
  {fourth_ann}
  public void callback() {{}}
}}
"#
        )
    };

    write_file(
        repo,
        "src/main/java/acme/web/OrderController.java",
        &base_ctrl(""),
    );
    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let chk = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert_eq!(
        chk.high_count, 0,
        "cohort asymmetry must NEVER be HIGH: {chk:?}"
    );
    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "COHORT_AUTH_ASYMMETRY"
                && f.target_file == "src/main/java/acme/web/OrderController.java"
        }),
        "expected MEDIUM COHORT_AUTH_ASYMMETRY, got {:?}",
        chk.findings
    );

    for ann in ["@PermitAll", "@SaIgnore", "@Anonymous", "@Public"] {
        write_file(
            repo,
            "src/main/java/acme/web/OrderController.java",
            &base_ctrl(ann),
        );
        let st = index_workspace(repo, &[]).expect("reindex");
        let rep = run_check(
            repo,
            &st,
            &CheckOptions {
                all: true,
                git_range: None,
            },
        )
        .expect("check exempt");
        assert!(
            rep.findings.is_empty(),
            "expected 0 findings with {ann}, got {:?}",
            rep.findings
        );
    }
}

#[test]
fn test_m2_omission_benchmark_10_faults_and_6_clean_controls() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    for (rel, content) in baseline_files() {
        write_file(repo, rel, content);
    }
    init_git_repo(repo);
    let _ = index_workspace(repo, &[]).expect("warm baseline index");

    let f05 = baseline_content("src/main/java/acme/trade/TradeOrderService.java").replace(
        "    OrderStatusEnum target = OrderStatusEnum.PAID;\n    orderMapper.updateStatus(row);",
        "    OrderStatusEnum target = OrderStatusEnum.PAID;\n    row.setStatus(\"PAID_VERIFIED\");\n    orderMapper.updateStatus(row);",
    );
    let f07 = baseline_content("src/main/java/acme/web/OrderController.java")
        .replace("@PostMapping(\"/refund\")", "@PostMapping(\"/v2/refund\")");
    let f08 = baseline_content("src/main/java/acme/mq/NotifyDispatchService.java").replace(
        "rabbitTemplate.convertAndSend(\"order.paid.queue\", String.valueOf(orderId));",
        "rabbitTemplate.convertAndSend(\"order.paid.queue\", \"{\\\"orderId\\\":\" + orderId + \"}\");",
    );
    let f09 = baseline_content("src/main/java/acme/trade/OrderQueryService.java").replace(
        "redisTemplate.opsForValue().set(\"trade:order:detail\", String.valueOf(row));",
        "redisTemplate.opsForValue().set(\"trade:order:detail\", \"v2:\" + String.valueOf(row));",
    );
    let f10 = baseline_content("src/main/java/acme/web/OrderController.java")
        .replace("trade:order:refund", "trade:order:chargeback");

    let faults: Vec<(&str, &str, ChecklistSeverity, &str, Vec<(&str, String)>)> = vec![
        (
            "F01_UNBOUND_MAPPER_XML",
            "UNBOUND_MAPPER_XML_METHOD",
            ChecklistSeverity::High,
            "src/main/resources/mapper/OrderMapper.xml",
            vec![(
                "src/main/java/acme/trade/OrderMapper.java",
                "package acme.trade;\nimport org.apache.ibatis.annotations.Mapper;\nimport org.apache.ibatis.annotations.Select;\n\n@Mapper\npublic interface OrderMapper {\n  TradeOrderDO selectById(Long id);\n  int updateStatus(TradeOrderDO row);\n  int lockPendingOrder(Long id);\n}\n".into(),
            )],
        ),
        (
            "F02_DDL_COLUMN_UNSYNCED",
            "DDL_COLUMN_UNSYNCED",
            ChecklistSeverity::High,
            "src/main/java/acme/trade/TradeOrderDO.java",
            vec![(
                "db/migration/V2__add_risk_flag.sql",
                "ALTER TABLE trade_order ADD COLUMN risk_flag VARCHAR(16);\n".into(),
            )],
        ),
        (
            "F03_ENTITY_RESULTMAP_UNSYNCED",
            "ENTITY_FIELD_UNSYNCED",
            ChecklistSeverity::High,
            "src/main/resources/mapper/OrderMapper.xml",
            vec![(
                "src/main/java/acme/trade/TradeOrderDO.java",
                "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableField;\nimport com.baomidou.mybatisplus.annotation.TableName;\n\n@TableName(\"trade_order\")\npublic class TradeOrderDO {\n  private Long id;\n  private String status;\n  private Integer amountCents;\n  private Integer couponCents;\n  public void setStatus(String s) { this.status = s; }\n}\n".into(),
            )],
        ),
        (
            "F04_ENUM_CRON_UNTOUCHED",
            "ENUM_CONSUMER_UNTOUCHED",
            ChecklistSeverity::Medium,
            "src/main/java/acme/job/OrderExpireJob.java",
            vec![(
                "src/main/java/acme/trade/OrderStatusEnum.java",
                "package acme.trade;\n\npublic enum OrderStatusEnum {\n  CREATED,\n  WAIT_RISK_AUDIT,\n  PAID,\n  CANCELLED;\n}\n".into(),
            )],
        ),
        (
            "F05_TABLE_BYPASS_CRON_UNTOUCHED",
            "BYPASS_WRITER_UNTOUCHED",
            ChecklistSeverity::Medium,
            "src/main/java/acme/job/OrderExpireJob.java",
            vec![("src/main/java/acme/trade/TradeOrderService.java", f05)],
        ),
        (
            "F06_PINIA_STORE_GUARD_BYPASS",
            "STORE_MEMBER_MISSING",
            ChecklistSeverity::High,
            "web/src/router/permissionGuard.ts",
            vec![(
                "web/src/store/useAuthStore.ts",
                "import { defineStore } from 'pinia'\n\nexport const useAuthStore = defineStore('auth-session', {\n  state: () => ({\n    accessToken: '',\n    roles: [] as string[],\n  }),\n  actions: {\n    setToken(next: string) {\n      this.accessToken = next\n    },\n  },\n})\n".into(),
            )],
        ),
        (
            "F07_BE_ROUTE_FE_CALLER_DRIFT",
            "FE_ORPHAN_API",
            ChecklistSeverity::High,
            "web/src/api/orderApi.ts",
            vec![("src/main/java/acme/web/OrderController.java", f07)],
        ),
        (
            "F08_MQ_PUBLISHER_CONSUMER_DRIFT",
            "EVENT_CONSUMER_UNTOUCHED",
            ChecklistSeverity::Medium,
            "src/main/java/acme/mq/PointsGrantConsumer.java",
            vec![("src/main/java/acme/mq/NotifyDispatchService.java", f08)],
        ),
        (
            "F09_REDIS_CACHE_EVICT_DRIFT",
            "CACHE_CHANNEL_UNTOUCHED",
            ChecklistSeverity::Medium,
            "src/main/java/acme/trade/TradeOrderService.java",
            vec![("src/main/java/acme/trade/OrderQueryService.java", f09)],
        ),
        (
            "F10_RBAC_PERMISSION_DRIFT",
            "PERMISSION_CODE_UNSYNCED",
            ChecklistSeverity::High,
            "web/src/views/OrderRefund.vue",
            vec![("src/main/java/acme/web/OrderController.java", f10)],
        ),
    ];

    let n01 = baseline_content("src/main/java/acme/trade/TradeOrderService.java").replace(
        "  public void payOrder(Long id) {",
        "  // Payment transition SLA: idempotent within 5 minutes\n  public void payOrder(Long id) {",
    );
    let n02 = baseline_content("src/main/java/acme/trade/TradeOrderService.java").replace(
        "    return orderMapper.selectById(id);",
        "    if (id == null) { return null; }\n    return orderMapper.selectById(id);",
    );
    let n05 = baseline_content("src/main/java/acme/web/OrderController.java").replace(
        "  @GetMapping(\"/summary\")",
        "  @GetMapping(\"/health\")\n  public String health() { return \"ok\"; }\n\n  @GetMapping(\"/summary\")",
    );
    let n06_ctrl = baseline_content("src/main/java/acme/web/OrderController.java")
        .replace("trade:order:refund", "trade:order:chargeback");
    let n06_vue = baseline_content("web/src/views/OrderRefund.vue")
        .replace("trade:order:refund", "trade:order:chargeback");
    let n06_xml = baseline_content("src/main/resources/mapper/OrderMapper.xml").replace(
        "</mapper>",
        "  <update id=\"lockPendingOrder\">\n    UPDATE trade_order SET status = 'LOCKED' WHERE id = #{id}\n  </update>\n</mapper>",
    );

    let cleans: Vec<(&str, Vec<(&str, String)>)> = vec![
        ("N01_COMMENT_ONLY_EDIT", vec![("src/main/java/acme/trade/TradeOrderService.java", n01)]),
        ("N02_READ_METHOD_IN_WRITE_SERVICE", vec![("src/main/java/acme/trade/TradeOrderService.java", n02)]),
        (
            "N03_INLINE_SELECT_ANNOTATION_MAPPER",
            vec![(
                "src/main/java/acme/trade/OrderMapper.java",
                "package acme.trade;\nimport org.apache.ibatis.annotations.Mapper;\nimport org.apache.ibatis.annotations.Select;\n\n@Mapper\npublic interface OrderMapper {\n  TradeOrderDO selectById(Long id);\n  int updateStatus(TradeOrderDO row);\n  @Select(\"SELECT COUNT(1) FROM trade_order\")\n  long countAll();\n}\n".into(),
            )],
        ),
        (
            "N04_TRANSIENT_ENTITY_FIELD",
            vec![(
                "src/main/java/acme/trade/TradeOrderDO.java",
                "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableField;\nimport com.baomidou.mybatisplus.annotation.TableName;\n\n@TableName(\"trade_order\")\npublic class TradeOrderDO {\n  private Long id;\n  private String status;\n  private Integer amountCents;\n  @TableField(exist = false)\n  private String statusDisplayLabel;\n  public void setStatus(String s) { this.status = s; }\n}\n".into(),
            )],
        ),
        ("N05_ADDITIVE_NEW_CONTROLLER_ENDPOINT", vec![("src/main/java/acme/web/OrderController.java", n05)]),
        (
            "N06_SYNCED_FULLSTACK_RBAC_AND_MAPPER",
            vec![
                ("src/main/java/acme/web/OrderController.java", n06_ctrl),
                ("web/src/views/OrderRefund.vue", n06_vue),
                (
                    "src/main/java/acme/trade/OrderMapper.java",
                    "package acme.trade;\nimport org.apache.ibatis.annotations.Mapper;\nimport org.apache.ibatis.annotations.Select;\n\n@Mapper\npublic interface OrderMapper {\n  TradeOrderDO selectById(Long id);\n  int updateStatus(TradeOrderDO row);\n  int lockPendingOrder(Long id);\n}\n".into(),
                ),
                ("src/main/resources/mapper/OrderMapper.xml", n06_xml),
            ],
        ),
    ];

    let mut tp = 0usize;
    for (id, expected_code, expected_sev, expected_file, edits) in &faults {
        git(repo, &["reset", "--hard", "-q", "HEAD"]);
        git(repo, &["clean", "-fdq"]);
        for (rel, body) in edits {
            write_file(repo, rel, body);
        }
        let store = index_workspace(repo, &[]).expect("index fault");
        let rep = run_check(repo, &store, &CheckOptions::default()).expect("check fault");
        let matched = rep.findings.iter().any(|f| {
            f.code == *expected_code
                && f.severity == *expected_sev
                && f.target_file == *expected_file
        });
        assert!(
            matched,
            "FAULT {id} missed ({expected_sev:?} {expected_code} @ {expected_file}); findings={:?}",
            rep.findings
        );
        tp += 1;
    }

    let mut fp = 0usize;
    for (id, edits) in &cleans {
        git(repo, &["reset", "--hard", "-q", "HEAD"]);
        git(repo, &["clean", "-fdq"]);
        for (rel, body) in edits {
            write_file(repo, rel, body);
        }
        let store = index_workspace(repo, &[]).expect("index clean");
        let rep = run_check(repo, &store, &CheckOptions::default()).expect("check clean");
        if !rep.findings.is_empty() {
            fp += 1;
        }
        assert!(
            rep.findings.is_empty(),
            "CLEAN {id} produced false alarm(s): {:?}",
            rep.findings
        );
    }

    let precision = tp as f64 / (tp + fp) as f64;
    let recall = tp as f64 / faults.len() as f64;
    let f1 = 2.0 * precision * recall / (precision + recall);
    assert_eq!(tp, 10);
    assert_eq!(fp, 0);
    assert!((f1 - 1.0).abs() < 1e-9);
}

#[test]
fn test_gateway_3hop_fe_orphan_api_match_and_rename_break() {
    let ws = tempfile::tempdir().expect("tempdir");
    let web = ws.path().join("web");
    let gw = ws.path().join("gw");
    let be = ws.path().join("be");

    write_file(
        &web,
        "vite.config.ts",
        r#"import { defineConfig } from 'vite';
export default defineConfig({
  server: { proxy: { '/dev-api': { target: 'http://nginx:80', rewrite: (p) => p.replace(/^\/dev-api/, '') } } }
});
"#,
    );
    write_file(
        &web,
        "src/api/order.ts",
        "import axios from 'axios';\nexport function refund(id: number) { return axios.post('/dev-api/mall/svc/orders/refund', { id }); }\n",
    );
    write_file(
        &gw,
        "nginx.conf",
        "server {\n  location /mall/ {\n    proxy_pass http://order-svc/;\n  }\n}\n",
    );
    write_file(
        &be,
        "src/main/resources/application.yml",
        "server:\n  servlet:\n    context-path: /svc\n",
    );
    let ctrl = |route: &str| {
        format!(
            r#"package acme.web;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RestController;
@RestController
public class OrderController {{
  @PostMapping("{route}")
  public void refund() {{}}
}}
"#
        )
    };
    write_file(
        &be,
        "src/main/java/acme/web/OrderController.java",
        &ctrl("/orders/refund"),
    );
    init_git_repo(&web);
    init_git_repo(&gw);
    init_git_repo(&be);

    let peers = vec![
        ("gw".to_string(), gw.clone()),
        ("be".to_string(), be.clone()),
    ];
    let store = index_workspace(&web, &peers).expect("index multi-repo");
    let be_ep_cnt: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE kind = 'endpoint' AND provenance = 'treesitter'",
            [],
            |r| r.get(0),
        )
        .expect("count be endpoints");
    assert_eq!(be_ep_cnt, 1, "expected indexed Spring controller endpoint");
    let gw_node_cnt: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE kind = 'gateway_config' AND file = 'vite.config.ts'",
            [],
            |r| r.get(0),
        )
        .expect("count vite gateway config");
    assert_eq!(
        gw_node_cnt, 1,
        "expected merged vite.config.ts GatewayConfig node"
    );
    let vite_file_cnt: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = 'file:vite.config.ts'",
            [],
            |r| r.get(0),
        )
        .expect("count vite file node");
    assert_eq!(
        vite_file_cnt, 1,
        "expected TS file:vite.config.ts preserved after merge"
    );
    let ok_rep = run_check(
        &web,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check aligned");
    assert!(
        ok_rep.findings.iter().all(|f| f.code != "FE_ORPHAN_API"),
        "aligned 3-hop gateway route must NOT emit FE_ORPHAN_API: {:?}",
        ok_rep.findings
    );

    write_file(
        &be,
        "src/main/java/acme/web/OrderController.java",
        &ctrl("/v2/orders/refund"),
    );
    let store2 = index_workspace(&web, &peers).expect("reindex renamed");
    let brk_rep = run_check(&web, &store2, &CheckOptions::default()).expect("check break");
    assert!(
        brk_rep.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "FE_ORPHAN_API"
                && f.target_file == "src/api/order.ts"
        }),
        "renamed 3-hop route must emit HIGH FE_ORPHAN_API, got {:?}",
        brk_rep.findings
    );
}

#[test]
fn test_m2_jvm_advisories_and_cotouch_ack_suppression() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();

    write_file(
        repo,
        "src/main/java/acme/svc/ProxySelfService.java",
        r#"package acme.svc;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class ProxySelfService {
  public void outer() {
    inner();
  }
  @Transactional
  public void inner() {}
}
"#,
    );
    write_file(
        repo,
        "src/main/java/acme/dto/BoolFlagDTO.java",
        r#"package acme.dto;
import lombok.Data;

@Data
public class BoolFlagDTO {
  private boolean isDefault;
}
"#,
    );
    write_file(
        repo,
        "src/main/java/acme/dto/BadFormatDTO.java",
        r#"package acme.dto;
import com.fasterxml.jackson.annotation.JsonFormat;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;

public class BadFormatDTO {
  @JsonFormat(pattern = "yyyy-MM-dd")
  @JsonDeserialize(using = PlainDeserializer.class)
  private String startDate;
}
"#,
    );
    write_file(
        repo,
        "src/main/java/acme/dto/PlainDeserializer.java",
        "package acme.dto;\npublic class PlainDeserializer {}\n",
    );
    write_file(
        repo,
        "src/main/java/acme/dto/SafeFormatDTO.java",
        r#"package acme.dto;
import com.fasterxml.jackson.annotation.JsonFormat;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;

public class SafeFormatDTO {
  @JsonFormat(pattern = "yyyy-MM-dd")
  @JsonDeserialize(using = CtxDeserializer.class)
  private String endDate;
}
"#,
    );
    write_file(
        repo,
        "src/main/java/acme/dto/CtxDeserializer.java",
        "package acme.dto;\nimport com.fasterxml.jackson.databind.deser.ContextualDeserializer;\npublic class CtxDeserializer implements ContextualDeserializer {}\n",
    );
    write_file(
        repo,
        "src/main/java/acme/pay/PayStrategy.java",
        "package acme.pay;\npublic interface PayStrategy {\n  void charge(long cents);\n}\n",
    );
    write_file(
        repo,
        "src/main/java/acme/pay/AlipayStrategy.java",
        "package acme.pay;\npublic class AlipayStrategy implements PayStrategy {\n  public void charge(long cents) {\n    long fee = cents / 100;\n  }\n}\n",
    );
    write_file(
        repo,
        "src/main/java/acme/pay/WechatStrategy.java",
        "package acme.pay;\npublic class WechatStrategy implements PayStrategy {\n  public void charge(long cents) {\n    long fee = cents / 100;\n  }\n}\n",
    );
    // Mapper + XML for testing HIGH cannot be suppressed by cotouch-ack
    write_file(
        repo,
        "src/main/java/acme/dao/ItemMapper.java",
        "package acme.dao;\nimport org.apache.ibatis.annotations.Mapper;\n@Mapper\npublic interface ItemMapper {\n  int findItem(Long id);\n}\n",
    );
    write_file(
        repo,
        "src/main/resources/mapper/ItemMapper.xml",
        "<!-- cotouch-ack: UNBOUND_MAPPER_XML_METHOD -->\n<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<mapper namespace=\"acme.dao.ItemMapper\">\n</mapper>\n",
    );

    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let all_rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check all");

    let has = |code: &str, file: &str, sev: ChecklistSeverity| {
        all_rep
            .findings
            .iter()
            .any(|f| f.code == code && f.target_file == file && f.severity == sev)
    };
    assert!(
        has(
            "SPRING_PROXY_SELF_INVOCATION",
            "src/main/java/acme/svc/ProxySelfService.java",
            ChecklistSeverity::Medium
        ),
        "findings={:?}",
        all_rep.findings
    );
    assert!(
        has(
            "LOMBOK_BOOLEAN_IS_WIRE_DRIFT",
            "src/main/java/acme/dto/BoolFlagDTO.java",
            ChecklistSeverity::Medium
        ),
        "findings={:?}",
        all_rep.findings
    );
    assert!(
        has(
            "JACKSON_FORMAT_CONFLICT",
            "src/main/java/acme/dto/BadFormatDTO.java",
            ChecklistSeverity::Medium
        ),
        "findings={:?}",
        all_rep.findings
    );
    assert!(
        all_rep
            .findings
            .iter()
            .all(|f| !(f.code == "JACKSON_FORMAT_CONFLICT"
                && f.target_file == "src/main/java/acme/dto/SafeFormatDTO.java")),
        "cross-file ContextualDeserializer must exempt SafeFormatDTO: {:?}",
        all_rep.findings
    );
    // HIGH finding MUST NOT be suppressed by cotouch-ack
    assert!(
        has(
            "UNBOUND_MAPPER_XML_METHOD",
            "src/main/resources/mapper/ItemMapper.xml",
            ChecklistSeverity::High
        ),
        "cotouch-ack must NEVER suppress HIGH findings: {:?}",
        all_rep.findings
    );

    // Inline cotouch-ack suppresses MEDIUM
    write_file(
        repo,
        "src/main/java/acme/dto/BoolFlagDTO.java",
        "// cotouch-ack: LOMBOK_BOOLEAN_IS_WIRE_DRIFT\npackage acme.dto;\nimport lombok.Data;\n\n@Data\npublic class BoolFlagDTO {\n  private boolean isDefault;\n}\n",
    );
    // Edit AlipayStrategy.charge -> SIBLING_OVERRIDE_ASYMMETRY on WechatStrategy.java
    write_file(
        repo,
        "src/main/java/acme/pay/AlipayStrategy.java",
        "package acme.pay;\npublic class AlipayStrategy implements PayStrategy {\n  public void charge(long cents) {\n    long fee = cents / 50;\n  }\n}\n",
    );
    let store2 = index_workspace(repo, &[]).expect("reindex");
    let diff_rep = run_check(repo, &store2, &CheckOptions::default()).expect("check diff");
    assert!(
        diff_rep
            .findings
            .iter()
            .all(|f| f.code != "LOMBOK_BOOLEAN_IS_WIRE_DRIFT"),
        "cotouch-ack must suppress MEDIUM LOMBOK_BOOLEAN_IS_WIRE_DRIFT: {:?}",
        diff_rep.findings
    );
    assert!(
        diff_rep.findings.iter().any(|f| {
            f.code == "SIBLING_OVERRIDE_ASYMMETRY"
                && f.severity == ChecklistSeverity::Medium
                && f.target_file == "src/main/java/acme/pay/WechatStrategy.java"
        }),
        "expected MEDIUM SIBLING_OVERRIDE_ASYMMETRY on WechatStrategy.java: {:?}",
        diff_rep.findings
    );
}

#[test]
fn test_go_embedded_struct_dto_and_python_fastapi_check() {
    // 1. Go embedded struct DTO check
    let ws_go = tempfile::tempdir().expect("tempdir go");
    let go_repo = ws_go.path();
    write_file(
        go_repo,
        "internal/order/handler.go",
        r#"package order
import (
  "net/http"
  "github.com/gin-gonic/gin"
)
type BaseMeta struct {
  TenantCode string `json:"tenant_code"`
}
type CreateOrderReq struct {
  BaseMeta
  ItemId string `json:"item_id"`
}
func setup(r *gin.Engine) {
  r.POST("/api/go/orders", createOrder)
}
func createOrder(c *gin.Context) {
  var req CreateOrderReq
  _ = c.ShouldBindJSON(&req)
  c.JSON(http.StatusOK, gin.H{"ok": true})
}
"#,
    );
    write_file(
        go_repo,
        "web/api.ts",
        "import axios from 'axios';\nexport function createGoOrder() {\n  return axios.post('/api/go/orders', { tenant_code: 't1', item_id: 'i1', ghost_field: 'x' });\n}\n",
    );
    init_git_repo(go_repo);
    let go_store = index_workspace(go_repo, &[]).expect("index go");
    let go_rep = run_check(
        go_repo,
        &go_store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check go");
    assert!(
        go_rep.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "DTO_FIELD_MISSING"
                && f.message.contains("ghost_field")
                && !f.message.contains("tenant_code")
        }),
        "Go embedded BaseMeta.tenant_code must pass while ghost_field fails: {:?}",
        go_rep.findings
    );

    // 2. Python FastAPI DTO + cohort auth asymmetry check
    let ws_py = tempfile::tempdir().expect("tempdir py");
    let py_repo = ws_py.path();
    write_file(
        py_repo,
        "app/orders.py",
        r#"from fastapi import APIRouter, Depends
from pydantic import BaseModel

router = APIRouter(prefix="/api/py/orders")

class PayBody(BaseModel):
    order_id: str

def require_user():
    return "u"

@router.post("/a")
def a(user=Depends(require_user)):
    return {"ok": True}

@router.post("/b")
def b(user=Depends(require_user)):
    return {"ok": True}

@router.post("/c")
def c(body: PayBody):
    return {"ok": True}
"#,
    );
    write_file(
        py_repo,
        "web/py_api.ts",
        "import axios from 'axios';\nexport function payPy() {\n  return axios.post('/api/py/orders/c', { order_id: '1', extra_bad: true });\n}\n",
    );
    init_git_repo(py_repo);
    let py_store = index_workspace(py_repo, &[]).expect("index py");
    let py_rep = run_check(
        py_repo,
        &py_store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check py");
    assert!(
        py_rep.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "DTO_FIELD_MISSING"
                && f.message.contains("extra_bad")
        }),
        "expected FastAPI DTO_FIELD_MISSING for extra_bad: {:?}",
        py_rep.findings
    );
    assert!(
        py_rep.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "COHORT_AUTH_ASYMMETRY"
                && f.target_file == "app/orders.py"
        }),
        "expected FastAPI MEDIUM COHORT_AUTH_ASYMMETRY: {:?}",
        py_rep.findings
    );
}

#[test]
fn test_fix_r1_cross_pkg_resultmap_fqcn_mismatch_has_zero_false_blocks() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "src/main/java/acme/trade/OrderDO.java",
        "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableName;\n@TableName(\"trade_order\")\npublic class OrderDO {\n  private Long id;\n  private String status;\n  private Integer amountCents;\n  private Integer extraField;\n}\n",
    );
    write_file(
        repo,
        "src/main/resources/mapper/OtherOrderMapper.xml",
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<mapper namespace=\"com.other.OrderMapper\">\n  <resultMap id=\"BaseResultMap\" type=\"com.other.OrderDO\">\n    <id column=\"id\" property=\"id\"/>\n    <result column=\"status\" property=\"status\"/>\n    <result column=\"amount_cents\" property=\"amountCents\"/>\n  </resultMap>\n</mapper>\n",
    );
    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert!(
        rep.findings
            .iter()
            .all(|f| f.code != "ENTITY_FIELD_UNSYNCED"),
        "com.other.OrderDO must NOT match acme.trade.OrderDO: {:?}",
        rep.findings
    );
}

#[test]
fn test_fix_r1_perm_delimiter_match_and_last_guard_deletion() {
    // (a) Removing `order:write:all` while FE keeps `order:write` -> 0 findings.
    let ws_a = tempfile::tempdir().expect("tempdir a");
    let repo_a = ws_a.path();
    let ctrl_a = |perm: &str| {
        format!(
            "package acme.web;\nimport org.springframework.security.access.prepost.PreAuthorize;\nimport org.springframework.web.bind.annotation.PostMapping;\nimport org.springframework.web.bind.annotation.RestController;\n@RestController\npublic class OrderController {{\n  @PostMapping(\"/write\")\n  @PreAuthorize(\"hasAuthority('{perm}')\")\n  public void write() {{}}\n}}\n"
        )
    };
    write_file(
        repo_a,
        "src/main/java/acme/web/OrderController.java",
        &ctrl_a("order:write:all"),
    );
    write_file(
        repo_a,
        "web/src/views/Order.vue",
        "<template><button v-hasPermi=\"['order:write']\">W</button></template>\n<script setup lang=\"ts\"></script>\n",
    );
    init_git_repo(repo_a);
    let _ = index_workspace(repo_a, &[]).expect("baseline a");
    write_file(
        repo_a,
        "src/main/java/acme/web/OrderController.java",
        &ctrl_a("order:admin"),
    );
    let st_a = index_workspace(repo_a, &[]).expect("reindex a");
    let rep_a = run_check(repo_a, &st_a, &CheckOptions::default()).expect("check a");
    assert!(
        rep_a
            .findings
            .iter()
            .all(|f| f.code != "PERMISSION_CODE_UNSYNCED"),
        "removing order:write:all must NOT match order:write: {:?}",
        rep_a.findings
    );

    // (b) Deleting the ONLY @PreAuthorize on OrderController.java while Vue keeps v-hasPermi.
    let ws_b = tempfile::tempdir().expect("tempdir b");
    let repo_b = ws_b.path();
    write_file(
        repo_b,
        "src/main/java/acme/web/OrderController.java",
        "package acme.web;\nimport org.springframework.security.access.prepost.PreAuthorize;\nimport org.springframework.web.bind.annotation.PostMapping;\nimport org.springframework.web.bind.annotation.RestController;\n@RestController\npublic class OrderController {\n  @PostMapping(\"/refund\")\n  @PreAuthorize(\"@ss.hasPermi('trade:order:refund')\")\n  public void refund() {}\n}\n",
    );
    write_file(
        repo_b,
        "web/src/views/OrderRefund.vue",
        "<template><button v-hasPermi=\"['trade:order:refund']\">R</button></template>\n<script setup lang=\"ts\"></script>\n",
    );
    init_git_repo(repo_b);
    let _ = index_workspace(repo_b, &[]).expect("baseline b");
    write_file(
        repo_b,
        "src/main/java/acme/web/OrderController.java",
        "package acme.web;\nimport org.springframework.web.bind.annotation.PostMapping;\nimport org.springframework.web.bind.annotation.RestController;\n@RestController\npublic class OrderController {\n  @PostMapping(\"/refund\")\n  public void refund() {}\n}\n",
    );
    let st_b = index_workspace(repo_b, &[]).expect("reindex b");
    let rep_b = run_check(repo_b, &st_b, &CheckOptions::default()).expect("check b");
    assert!(
        rep_b.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "PERMISSION_CODE_UNSYNCED"
                && f.target_file == "web/src/views/OrderRefund.vue"
                && f.related_files
                    .iter()
                    .any(|r| r == "src/main/java/acme/web/OrderController.java")
        }),
        "deleting the ONLY @PreAuthorize must flag orphaned Vue permission: {:?}",
        rep_b.findings
    );
}

#[test]
fn test_fix_r1_sqlx_incremental_preserves_table_meta_and_migration_delete_updates_drift() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "migrations/001_init.sql",
        "CREATE TABLE orders (id BIGINT PRIMARY KEY, status TEXT NOT NULL);\n",
    );
    write_file(
        repo,
        "migrations/002_add_note.sql",
        "ALTER TABLE orders ADD COLUMN note TEXT;\n",
    );
    write_file(
        repo,
        "sql/003_extra_col.sql",
        "ALTER TABLE orders ADD COLUMN channel TEXT;\n",
    );
    write_file(
        repo,
        ".sqlx/query-001.json",
        "{\"db_name\":\"PostgreSQL\",\"query\":\"SELECT id, status, note FROM orders\"}\n",
    );
    init_git_repo(repo);

    // 1. Baseline index: table:orders has source_files spanning all 3 SQL files & includes `channel`.
    let st1 = index_workspace(repo, &[]).expect("baseline index");
    let meta1: String = st1
        .conn()
        .query_row(
            "SELECT meta_json FROM nodes WHERE node_id = 'table:orders'",
            [],
            |r| r.get(0),
        )
        .expect("table:orders meta");
    assert!(
        meta1.contains("source_files")
            && meta1.contains("channel")
            && meta1.contains("sql/003_extra_col.sql"),
        "meta1={meta1}"
    );

    // 2. Edit ONLY .sqlx/query-001.json (m2_dirty == false): must preserve source_files & `channel`.
    write_file(
        repo,
        ".sqlx/query-001.json",
        "{\"db_name\":\"PostgreSQL\",\"query\":\"SELECT id, note FROM orders\"}\n",
    );
    let st2 = index_workspace(repo, &[]).expect("reindex after sqlx edit");
    let meta2: String = st2
        .conn()
        .query_row(
            "SELECT meta_json FROM nodes WHERE node_id = 'table:orders'",
            [],
            |r| r.get(0),
        )
        .expect("table:orders meta after sqlx edit");
    assert!(
        meta2.contains("source_files")
            && meta2.contains("channel")
            && meta2.contains("sql/003_extra_col.sql"),
        "editing .sqlx must NOT overwrite table:orders metadata: {meta2}"
    );
    let drift2: String = st2
        .conn()
        .query_row(
            "SELECT meta_json FROM nodes WHERE node_id = 'sqlx_query:.sqlx/query-001.json'",
            [],
            |r| r.get(0),
        )
        .expect("sqlx meta2");
    assert!(
        drift2.contains("\"sqlx_schema_drift\":[]"),
        "unexpected drift before delete: {drift2}"
    );

    // 3. Delete migrations/002_add_note.sql -> must recompute .sqlx drift for `orders.note`.
    fs::remove_file(repo.join("migrations/002_add_note.sql")).expect("remove migration");
    let st3 = index_workspace(repo, &[]).expect("reindex after migration delete");
    let drift3: String = st3
        .conn()
        .query_row(
            "SELECT meta_json FROM nodes WHERE node_id = 'sqlx_query:.sqlx/query-001.json'",
            [],
            |r| r.get(0),
        )
        .expect("sqlx meta3");
    assert!(
        drift3.contains("note"),
        "deleting migrations/002_add_note.sql must recompute sqlx_schema_drift: {drift3}"
    );
    let rep3 =
        run_check(repo, &st3, &CheckOptions::default()).expect("check after migration delete");
    assert!(
        rep3.findings
            .iter()
            .any(|f| f.severity == ChecklistSeverity::High
                && f.code == "SQLX_SCHEMA_DRIFT"
                && f.message.contains("orders.note")),
        "expected HIGH SQLX_SCHEMA_DRIFT for orders.note: {:?}",
        rep3.findings
    );
}

#[test]
fn test_fix_r2_cross_package_same_name_mapper_no_false_unbound() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "src/main/java/acme/alpha/OrderMapper.java",
        "package acme.alpha;\nimport org.apache.ibatis.annotations.Mapper;\n@Mapper\npublic interface OrderMapper { String selectAlpha(Long id); }\n",
    );
    write_file(
        repo,
        "src/main/resources/mapper/alpha/OrderMapper.xml",
        "<mapper namespace=\"acme.alpha.OrderMapper\">\n  <select id=\"selectAlpha\">SELECT id FROM t_alpha WHERE id = #{id}</select>\n</mapper>\n",
    );
    write_file(
        repo,
        "src/main/java/acme/beta/OrderMapper.java",
        "package acme.beta;\nimport org.apache.ibatis.annotations.Mapper;\n@Mapper\npublic interface OrderMapper { String selectBeta(Long id); }\n",
    );
    write_file(
        repo,
        "src/main/resources/mapper/beta/OrderMapper.xml",
        "<mapper namespace=\"acme.beta.OrderMapper\">\n  <select id=\"selectBeta\">SELECT id FROM t_beta WHERE id = #{id}</select>\n</mapper>\n",
    );
    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert!(
        rep.findings
            .iter()
            .all(|f| f.code != "UNBOUND_MAPPER_XML_METHOD"),
        "cross-package same-name mappers must NOT false-trigger UNBOUND_MAPPER_XML_METHOD: {:?}",
        rep.findings
    );
}

#[test]
fn test_fix_r2_pinia_state_method_block_and_incomplete_guard() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "web/src/store/useMethodStore.ts",
        "import { defineStore } from 'pinia'\nexport const useMethodStore = defineStore('method-auth', {\n  state() {\n    return { token: '' }\n  },\n  actions: { setToken() {} },\n})\n",
    );
    write_file(
        repo,
        "web/src/store/useBlockStore.ts",
        "import { defineStore } from 'pinia'\nexport const useBlockStore = defineStore('block-auth', {\n  state: () => {\n    return { token: '' }\n  },\n  actions: { setToken() {} },\n})\n",
    );
    write_file(
        repo,
        "web/src/store/useDynStore.ts",
        "import { defineStore } from 'pinia'\ndeclare function createInitialState(): any\nexport const useDynStore = defineStore('dyn-auth', {\n  state: () => createInitialState(),\n  actions: { setToken() {} },\n})\n",
    );
    write_file(
        repo,
        "web/src/store/useSpreadStore.ts",
        "import { defineStore } from 'pinia'\nconst defaults = { roles: [] }\nexport const useSpreadStore = defineStore('spread-auth', {\n  state: () => ({ ...defaults, token: '' }),\n})\n",
    );
    write_file(
        repo,
        "web/src/store/useZustandBlock.ts",
        "import { create } from 'zustand'\nexport const useZustandBlock = create((set: any) => {\n  return { count: 0, inc: () => set({}) }\n})\n",
    );
    write_file(
        repo,
        "web/src/views/Consumer.ts",
        "import { useMethodStore } from '../store/useMethodStore'\nimport { useBlockStore } from '../store/useBlockStore'\nimport { useDynStore } from '../store/useDynStore'\nimport { useSpreadStore } from '../store/useSpreadStore'\nimport { useZustandBlock } from '../store/useZustandBlock'\nexport function useAll() {\n  const m = useMethodStore()\n  m.$patch({ token: 'a' })\n  const b = useBlockStore()\n  b.$patch({ token: 'b' })\n  const d = useDynStore()\n  const sp = useSpreadStore()\n  const z = useZustandBlock((s: any) => s.count)\n  return [m.token, b.token, d.dynamicField, sp.roles, z]\n}\n",
    );
    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    for nid in ["store:dyn-auth", "store:spread-auth"] {
        let meta: String = store
            .conn()
            .query_row(
                "SELECT meta_json FROM nodes WHERE node_id = ?1",
                [nid],
                |r| r.get(0),
            )
            .expect("store meta");
        assert!(
            meta.contains("\"members_incomplete\":true"),
            "{nid} must record members_incomplete=true: {meta}"
        );
    }
    let rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert!(
        rep.findings
            .iter()
            .all(|f| f.code != "STORE_MEMBER_MISSING"),
        "expected 0 STORE_MEMBER_MISSING across method/block/dynamic/spread/zustand stores: {:?}",
        rep.findings
    );
}

#[test]
fn test_fix_r2_go_gorm_model_embed_no_false_ddl_column_unsynced() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "db/V1__orders.sql",
        "CREATE TABLE t_orders (id BIGINT, created_at TIMESTAMP, order_no VARCHAR(64));\n",
    );
    write_file(
        repo,
        "models/order.go",
        "package models\nimport \"gorm.io/gorm\"\ntype Order struct {\n\tgorm.Model\n\tOrderNo string `gorm:\"column:order_no\"`\n}\nfunc (Order) TableName() string { return \"t_orders\" }\n",
    );
    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert_eq!(
        rep.high_count, 0,
        "unexpected HIGH findings: {:?}",
        rep.findings
    );
    assert!(
        rep.findings.iter().all(|f| f.code != "DDL_COLUMN_UNSYNCED"),
        "gorm.Model embedded entity must NOT false-trigger DDL_COLUMN_UNSYNCED: {:?}",
        rep.findings
    );
}

#[test]
fn test_fix_r2_permission_code_all_mode_medium_only() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "src/main/java/acme/web/OrderController.java",
        "package acme.web;\nimport org.springframework.security.access.prepost.PreAuthorize;\nimport org.springframework.web.bind.annotation.PostMapping;\nimport org.springframework.web.bind.annotation.RestController;\n@RestController\npublic class OrderController {\n  @PostMapping(\"/admin\")\n  @PreAuthorize(\"hasRole('ADMIN')\")\n  public void adminOnly() {}\n  @PostMapping(\"/internal\")\n  @PreAuthorize(\"@ss.hasPermi('order:internal')\")\n  public void internalOp() {}\n  @PostMapping(\"/refund\")\n  @PreAuthorize(\"@ss.hasPermi('order:refund')\")\n  public void refund() {}\n}\n",
    );
    write_file(
        repo,
        "web/src/views/OrderRefund.vue",
        "<template><button v-hasPermi=\"['order:refund']\">Refund</button></template>\n<script setup lang=\"ts\"></script>\n",
    );
    init_git_repo(repo);
    let store = index_workspace(repo, &[]).expect("index");
    let rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("check");
    assert_eq!(
        rep.high_count, 0,
        "unpaired permission codes in --all mode must NOT be HIGH: {:?}",
        rep.findings
    );
    assert!(
        rep.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "PERMISSION_CODE_UNSYNCED"
                && f.message.contains("order:internal")
        }),
        "expected MEDIUM advisory for unpaired backend permission order:internal: {:?}",
        rep.findings
    );
}

#[test]
fn test_fix_r1_direct_writing_axum_endpoint_flagged_as_bypass_writer() {
    let ws = tempfile::tempdir().expect("tempdir");
    let repo = ws.path();
    write_file(
        repo,
        "migrations/001_orders.sql",
        "CREATE TABLE orders (id BIGINT PRIMARY KEY, status TEXT NOT NULL);\n",
    );
    write_file(
        repo,
        "src/api/orders.rs",
        "use axum::{routing::post, Router};\npub fn app() -> Router { Router::new().route(\"/api/orders\", post(create_order)) }\npub async fn create_order() { let _ = sqlx::query!(\"INSERT INTO orders (id, status) VALUES ($1, $2)\", 1_i64, \"OPEN\"); }\n",
    );
    write_file(
        repo,
        "src/admin/orders.rs",
        "use axum::{routing::post, Router};\npub fn admin_app() -> Router { Router::new().route(\"/admin/orders/close\", post(close_order)) }\npub async fn close_order() { let _ = sqlx::query!(\"UPDATE orders SET status = $1 WHERE id = $2\", \"CLOSED\", 1_i64); }\n",
    );
    init_git_repo(repo);
    write_file(
        repo,
        "src/api/orders.rs",
        "use axum::{routing::post, Router};\npub fn app() -> Router { Router::new().route(\"/api/orders\", post(create_order)) }\npub async fn create_order() { let _ = sqlx::query!(\"INSERT INTO orders (id, status) VALUES ($1, $2)\", 1_i64, \"PENDING\"); }\n",
    );
    let store = index_workspace(repo, &[]).expect("index");
    let rep = run_check(
        repo,
        &store,
        &CheckOptions {
            all: false,
            git_range: None,
        },
    )
    .expect("check");
    assert!(
        rep.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::Medium
                && f.code == "BYPASS_WRITER_UNTOUCHED"
                && f.target_file == "src/admin/orders.rs"
        }),
        "direct-writing Axum endpoint src/admin/orders.rs MUST be flagged as BYPASS_WRITER_UNTOUCHED: {:?}",
        rep.findings
    );
}
