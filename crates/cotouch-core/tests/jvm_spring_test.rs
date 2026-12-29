use std::collections::{BTreeSet, HashMap};
use std::fs;
use std::path::Path;

use cotouch_core::extractors::gateway::GatewayRewriteChain;
use cotouch_core::extractors::jvm_model::{JvmModelExtractor, JvmTypeSummary};
use cotouch_core::extractors::jvm_spring::extract_jvm_spring_workspace;
use cotouch_core::extractors::RepoContext;
use cotouch_core::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use serde_json::Value;

fn parse_meta(meta_json: &str) -> Value {
    serde_json::from_str(meta_json).expect("meta_json must be valid JSON")
}

fn collect_all(units: &[(String, ExtractedUnit)]) -> (Vec<&NodeRow>, Vec<&EdgeRow>) {
    let nodes = units.iter().flat_map(|(_, u)| u.nodes.iter()).collect();
    let edges = units.iter().flat_map(|(_, u)| u.edges.iter()).collect();
    (nodes, edges)
}

fn find_node<'a>(nodes: &[&'a NodeRow], id: &str) -> &'a NodeRow {
    nodes
        .iter()
        .copied()
        .find(|n| n.node_id == id)
        .unwrap_or_else(|| {
            panic!(
                "missing node {id}; got {:?}",
                nodes.iter().map(|n| &n.node_id).collect::<Vec<_>>()
            )
        })
}

fn has_edge(edges: &[&EdgeRow], src: &str, rel: EdgeRelation, dst: &str) -> bool {
    edges
        .iter()
        .any(|e| e.src_id == src && e.relation == rel && e.dst_id == dst)
}

fn find_edge<'a>(edges: &'a [&'a EdgeRow], src: &str, rel: EdgeRelation, dst: &str) -> &'a EdgeRow {
    edges
        .iter()
        .copied()
        .find(|e| e.src_id == src && e.relation == rel && e.dst_id == dst)
        .unwrap_or_else(|| {
            panic!(
                "missing edge {src} -[{rel:?}]-> {dst}; got {:?}",
                edges
                    .iter()
                    .filter(|e| e.src_id == src)
                    .map(|e| (e.relation, &e.dst_id))
                    .collect::<Vec<_>>()
            )
        })
}

fn extract_models(ctx: &RepoContext<'_>, files: &[(String, String)]) -> Vec<JvmTypeSummary> {
    let ext = JvmModelExtractor::new();
    let mut models = Vec::new();
    for (rel, src) in files {
        if ext.supports(rel) {
            let (_, mut ts) = ext
                .extract_jvm_models(ctx, rel, src)
                .expect("extract jvm model");
            models.append(&mut ts);
        }
    }
    models
}

#[test]
fn test_jvm_spring_2pass_interface_route_and_auth_inheritance() {
    let tmp = tempfile::tempdir().expect("tempdir");
    fs::create_dir_all(tmp.path().join("src/main/resources")).unwrap();
    fs::write(
        tmp.path().join("src/main/resources/application.yml"),
        "server:\n  servlet:\n    context-path: /gw\n",
    )
    .unwrap();
    let (gateway, _) =
        GatewayRewriteChain::discover(&[("order-svc".into(), tmp.path().to_path_buf())])
            .expect("gateway discover");
    let ctx = RepoContext::new("order-svc", tmp.path());

    let files = vec![
        (
            "src/main/java/com/example/order/Models.java".into(),
            r#"package com.example.order;
public class OrderVO {
    private Long id;
    private String orderNo;
}
public class CreateOrderDTO {
    private String sku;
}
public enum OrderStatus {
    CREATED,
    PAID,
    CANCELLED
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/order/MetaApiController.java".into(),
            r#"package com.example.order;
@RestController
@RequestMapping("/meta")
public @interface MetaApiController {}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/order/OrderApi.java".into(),
            r#"package com.example.order;
@RequestMapping("/api/orders")
@PreAuthorize("hasRole('USER')")
public interface OrderApi {
    @PreAuthorize("hasAuthority('order:read')")
    @GetMapping("/{id}")
    Result<OrderVO> getOrder(@PathVariable Long id);

    @PostMapping("/create")
    @SaCheckPermission("order:create")
    ResponseEntity<Result<OrderVO>> createOrder(@RequestBody CreateOrderDTO dto);

    @GetMapping("/status/{status}")
    @RequiresPermissions("order:status")
    Result<OrderVO> byStatus(@PathVariable OrderStatus status);

    @GetMapping("/raw")
    @PermitAll
    Result<?> getRaw();
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/order/OrderController.java".into(),
            r#"package com.example.order;
@RestController
public class OrderController implements OrderApi {
    @Override
    public Result<OrderVO> getOrder(Long id) {
        Result<OrderVO> res = load(id);
        return res;
    }

    @Override
    public ResponseEntity<Result<OrderVO>> createOrder(CreateOrderDTO dto) {
        return ResponseEntity.ok(Result.ok(new OrderVO()));
    }

    @Override
    public Result<OrderVO> byStatus(OrderStatus status) {
        return Result.ok(new OrderVO());
    }

    @Override
    public Result<?> getRaw() {
        OrderVO vo = new OrderVO();
        return Result.ok(vo);
    }

    @PostMapping("/untyped")
    @SaIgnore
    public Result<OrderVO> untyped(@RequestBody Map<String, Object> body) {
        return Result.ok(new OrderVO());
    }

    private Result<OrderVO> load(Long id) {
        return Result.ok(new OrderVO());
    }
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/order/MultiRouteController.java".into(),
            r#"package com.example.order;
@MetaApiController
@RequestMapping({"/v1/items", "/v2/items"})
public class MultiRouteController {
    @RequestMapping(value = "/submit", method = RequestMethod.POST)
    @PreAuthorize("@ss.hasPermi('item:submit')")
    public Result<OrderVO> submit(@RequestBody CreateOrderDTO req) {
        return Result.ok(new OrderVO());
    }
}
"#
            .into(),
        ),
    ];

    let models = extract_models(&ctx, &files);
    let units = extract_jvm_spring_workspace(&ctx, &files, &models, &gateway, &HashMap::new())
        .expect("extract jvm spring");
    let (nodes, edges) = collect_all(&units);

    // Gateway context-path /gw + interface @RequestMapping("/api/orders") + method @GetMapping("/{id}")
    let get_ep = find_node(&nodes, "api:GET:/gw/api/orders/{}");
    assert_eq!(get_ep.kind, NodeKind::Endpoint);
    assert_eq!(get_ep.role, NodeRole::Controller);
    assert_eq!(get_ep.provenance, Provenance::Treesitter);
    assert_eq!(get_ep.confidence, Confidence::Exact);
    assert_eq!(
        get_ep.file,
        "order-svc:src/main/java/com/example/order/OrderController.java"
    );
    let get_meta = parse_meta(&get_ep.meta_json);
    assert_eq!(get_meta["method"], "GET");
    assert_eq!(get_meta["canonical_path"], "/gw/api/orders/{}");
    assert_eq!(get_meta["controller"], "OrderController");
    assert_eq!(get_meta["class_prefix"], "/gw/api/orders");
    assert_eq!(get_meta["handler"], "getOrder");
    assert_eq!(get_meta["has_auth"], true);
    assert_eq!(get_meta["is_public"], false);
    assert_eq!(get_meta["perm_codes"], serde_json::json!(["order:read"]));

    let perm = find_node(&nodes, "perm:order:read");
    assert_eq!(perm.kind, NodeKind::PermCode);
    assert_eq!(perm.role, NodeRole::ChannelKey);
    assert!(has_edge(
        &edges,
        "api:GET:/gw/api/orders/{}",
        EdgeRelation::GuardsAuth,
        "perm:order:read"
    ));
    assert!(has_edge(
        &edges,
        "api:GET:/gw/api/orders/{}",
        EdgeRelation::ReturnsType,
        "type:OrderVO"
    ));

    // Nested generic wrapper ResponseEntity<Result<OrderVO>> + @RequestBody DTO + @SaCheckPermission
    let create_id = "api:POST:/gw/api/orders/create";
    let create_ep = find_node(&nodes, create_id);
    assert_eq!(parse_meta(&create_ep.meta_json)["has_auth"], true);
    assert!(has_edge(
        &edges,
        create_id,
        EdgeRelation::GuardsAuth,
        "perm:order:create"
    ));
    assert!(has_edge(
        &edges,
        create_id,
        EdgeRelation::ReturnsType,
        "type:OrderVO"
    ));
    assert!(has_edge(
        &edges,
        create_id,
        EdgeRelation::AcceptsType,
        "type:CreateOrderDTO"
    ));

    // @PathVariable enum sets meta_json = {"source": "path"}
    let pv_edge = find_edge(
        &edges,
        "api:GET:/gw/api/orders/status/{}",
        EdgeRelation::AcceptsType,
        "enum:OrderStatus",
    );
    assert_eq!(parse_meta(&pv_edge.meta_json)["source"], "path");
    assert!(has_edge(
        &edges,
        "api:GET:/gw/api/orders/status/{}",
        EdgeRelation::GuardsAuth,
        "perm:order:status"
    ));

    // @PermitAll overrides class-level @PreAuthorize + Result<?> folds local var vo
    let raw_id = "api:GET:/gw/api/orders/raw";
    let raw_meta = parse_meta(&find_node(&nodes, raw_id).meta_json);
    assert_eq!(raw_meta["has_auth"], false);
    assert_eq!(raw_meta["is_public"], true);
    assert!(has_edge(
        &edges,
        raw_id,
        EdgeRelation::ReturnsType,
        "type:OrderVO"
    ));

    // @SaIgnore + @RequestBody Map<String, Object> sets accepts_untyped_body: true
    let untyped_id = "api:POST:/gw/api/orders/untyped";
    let untyped_meta = parse_meta(&find_node(&nodes, untyped_id).meta_json);
    assert_eq!(untyped_meta["is_public"], true);
    assert_eq!(untyped_meta["has_auth"], false);
    assert_eq!(untyped_meta["accepts_untyped_body"], true);

    // Meta-controller @interface + array @RequestMapping({"/v1/items", "/v2/items"})
    for p in [
        "api:POST:/gw/meta/v1/items/submit",
        "api:POST:/gw/meta/v2/items/submit",
    ] {
        let ep = find_node(&nodes, p);
        assert_eq!(
            parse_meta(&ep.meta_json)["controller"],
            "MultiRouteController"
        );
        assert!(has_edge(
            &edges,
            p,
            EdgeRelation::GuardsAuth,
            "perm:item:submit"
        ));
    }
}

#[test]
fn test_jvm_spring_method_scoped_4hop_private_write_closure_isolates_readonly_get() {
    let ctx = RepoContext::new("trade", Path::new("."));
    let gateway = GatewayRewriteChain::default();
    let files = vec![
        (
            "src/main/java/com/example/trade/TradeOrderDO.java".into(),
            r#"package com.example.trade;
@TableName("trade_order")
public class TradeOrderDO {
    private Long id;
    private Integer status;
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/trade/OrderMapper.java".into(),
            r#"package com.example.trade;
@Mapper
public interface OrderMapper extends BaseMapper<TradeOrderDO> {
    TradeOrderDO selectById(Long id);
    int updateStatus(Long id, Integer status);

    @Update("UPDATE inv_stock SET qty = qty - 1 WHERE sku_id = #{skuId}")
    int deductStock(Long skuId);
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/trade/TradeOrderService.java".into(),
            r#"package com.example.trade;
@Service
public class TradeOrderService extends ServiceImpl<OrderMapper, TradeOrderDO> {
    @Autowired
    private OrderMapper orderMapper;
    @Autowired
    private JdbcTemplate jdbcTemplate;

    public TradeOrderDO getOrderSummary(Long id) {
        return orderMapper.selectById(id);
    }

    public void payOrder(Long id) {
        step1(id);
        this.transactionalHelper(id);
    }

    private void step1(Long id) {
        step2(id);
    }

    private void step2(Long id) {
        persist(id);
    }

    private void persist(Long id) {
        orderMapper.updateStatus(id, 2);
    }

    @Transactional
    public void transactionalHelper(Long id) {
        this.updateById(new TradeOrderDO());
    }

    public void recordAudit(Long id) {
        jdbcTemplate.update("UPDATE audit_log SET state = 'OK' WHERE id = ?", id);
    }

    @Scheduled(fixedRate = 60000)
    public void sweepExpired() {
        orderMapper.updateStatus(0L, 9);
    }

    @Async
    public void asyncSync(Long id) {
        this.save(new TradeOrderDO());
    }

    public void deferCommit(Long id) {
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override
            public void afterCommit() {
                orderMapper.deductStock(id);
            }
        });
    }
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/trade/TradeOrderController.java".into(),
            r#"package com.example.trade;
@RestController
@RequestMapping("/trade")
public class TradeOrderController {
    @Autowired
    private TradeOrderService tradeOrderService;

    @GetMapping("/summary/{id}")
    public TradeOrderDO summary(@PathVariable Long id) {
        return tradeOrderService.getOrderSummary(id);
    }

    @PostMapping("/pay/{id}")
    public void pay(@PathVariable Long id) {
        tradeOrderService.payOrder(id);
    }
}
"#
            .into(),
        ),
    ];

    let mut xml_tables = HashMap::new();
    xml_tables.insert(
        ("com.example.trade.OrderMapper".into(), "selectById".into()),
        (BTreeSet::from(["trade_order".into()]), BTreeSet::new()),
    );
    xml_tables.insert(
        (
            "com.example.trade.OrderMapper".into(),
            "updateStatus".into(),
        ),
        (BTreeSet::new(), BTreeSet::from(["trade_order".into()])),
    );

    let models = extract_models(&ctx, &files);
    let units = extract_jvm_spring_workspace(&ctx, &files, &models, &gateway, &xml_tables)
        .expect("extract jvm spring");
    let (nodes, edges) = collect_all(&units);

    let svc_qfile = "trade:src/main/java/com/example/trade/TradeOrderService.java";
    let summary_id = format!("fn:{svc_qfile}::TradeOrderService.getOrderSummary");
    let pay_id = format!("fn:{svc_qfile}::TradeOrderService.payOrder");
    let audit_id = format!("fn:{svc_qfile}::TradeOrderService.recordAudit");
    let sweep_id = format!("fn:{svc_qfile}::TradeOrderService.sweepExpired");
    let async_id = format!("fn:{svc_qfile}::TradeOrderService.asyncSync");
    let defer_id = format!("fn:{svc_qfile}::TradeOrderService.deferCommit");

    let summary_node = find_node(&nodes, &summary_id);
    assert_eq!(summary_node.kind, NodeKind::Component);
    assert_eq!(summary_node.role, NodeRole::Service);
    assert!(summary_node.start_line > 1);
    assert!(has_edge(
        &edges,
        &summary_id,
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));
    assert!(
        !has_edge(
            &edges,
            &summary_id,
            EdgeRelation::WritesTable,
            "table:trade_order"
        ),
        "read-only getOrderSummary must NEVER inherit WRITES_TABLE"
    );

    let pay_node = find_node(&nodes, &pay_id);
    assert!(pay_node.start_line > summary_node.end_line);
    assert!(has_edge(
        &edges,
        &pay_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));
    let pay_meta = parse_meta(&pay_node.meta_json);
    let self_inv = pay_meta["spring_self_invocation"]
        .as_array()
        .expect("payOrder must record spring_self_invocation");
    assert!(self_inv.iter().any(|item| {
        item["caller"] == "payOrder"
            && item["callee"] == "transactionalHelper"
            && item["annotation"] == "Transactional"
    }));

    // Controller isolation across cross-service hop + 4-hop intra-class closure
    assert!(has_edge(
        &edges,
        "api:GET:/trade/summary/{}",
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));
    assert!(!has_edge(
        &edges,
        "api:GET:/trade/summary/{}",
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));
    assert!(has_edge(
        &edges,
        "api:POST:/trade/pay/{}",
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    // Inline JdbcTemplate SQL
    assert!(has_edge(
        &edges,
        &audit_id,
        EdgeRelation::WritesTable,
        "table:audit_log"
    ));

    // @Scheduled, @Async, afterCommit() deferred writers + MP ServiceImpl this.save() + @Update
    let sweep_node = find_node(&nodes, &sweep_id);
    assert_eq!(sweep_node.role, NodeRole::JobConsumer);
    assert_eq!(parse_meta(&sweep_node.meta_json)["deferred"], true);
    assert!(has_edge(
        &edges,
        &sweep_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    let async_node = find_node(&nodes, &async_id);
    assert_eq!(async_node.role, NodeRole::JobConsumer);
    assert_eq!(parse_meta(&async_node.meta_json)["deferred"], true);
    assert!(has_edge(
        &edges,
        &async_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    let defer_node = find_node(&nodes, &defer_id);
    assert_eq!(parse_meta(&defer_node.meta_json)["deferred"], true);
    assert!(has_edge(
        &edges,
        &defer_id,
        EdgeRelation::WritesTable,
        "table:inv_stock"
    ));
}

#[test]
fn test_jvm_spring_channels_enums_aop_sibling_overrides_junit_and_kotlin() {
    let ctx = RepoContext::new("mall", Path::new("."));
    let gateway = GatewayRewriteChain::default();
    let files = vec![
        (
            "src/main/java/com/example/mall/Domain.java".into(),
            r#"package com.example.mall;
public enum OrderStatus {
    CREATED,
    PAID,
    FAILED
}
public class KtOrderVO {
    private Long id;
}
public interface PayStrategy {
    void pay(Long id);
    void refund(Long id);
}
public class AlipayStrategy implements PayStrategy {
    @Override
    public void pay(Long id) {}
    @Override
    public void refund(Long id) {}
}
public class WechatStrategy implements PayStrategy {
    @Override
    public void pay(Long id) {}
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/mall/OrderChannelService.java".into(),
            r#"package com.example.mall;
@Service
public class OrderChannelService {
    @Autowired
    private StringRedisTemplate redisTemplate;
    @Autowired
    private RedissonClient redissonClient;
    @Autowired
    private RabbitTemplate rabbitTemplate;
    @Autowired
    private KafkaTemplate<String, String> kafkaTemplate;
    @Autowired
    private RocketMQTemplate rocketMQTemplate;
    @Autowired
    private ApplicationEventPublisher eventPublisher;

    @Cacheable("order:cache")
    @DistributedLock("lock:order:pay")
    public void handle(OrderStatus status) {
        String v = redisTemplate.opsForValue().get("order:detail");
        redisTemplate.opsForValue().set("order:detail", v);
        redisTemplate.delete("order:old");
        redissonClient.getLock("order:exec");
        rabbitTemplate.convertAndSend("q.order.paid", "ok");
        kafkaTemplate.send("t.order.events", "ok");
        rocketMQTemplate.syncSend("rk.order.notify", "ok");
        eventPublisher.publishEvent(new OrderPaidEvent());
        switch (status) {
            case PAID:
                break;
            default:
                break;
        }
        OrderStatus x = OrderStatus.FAILED;
    }

    @CacheEvict("order:cache")
    @RabbitListener(queues = "q.order.paid")
    public void onRabbit(String msg) {}

    @KafkaListener(topics = "t.order.events")
    public void onKafka(String msg) {}

    @EventListener
    public void onEvent(OrderPaidEvent evt) {}
}

@RocketMQMessageListener(topic = "rk.order.notify", consumerGroup = "g1")
public class OrderRocketConsumer implements RocketMQListener<String> {
    @Override
    public void onMessage(String msg) {}
}

@Aspect
@Component
public class OrderAuditAspect {
    @Around("execution(* com.example.mall.OrderChannelService.*(..))")
    public Object audit(ProceedingJoinPoint pjp) throws Throwable {
        return pjp.proceed();
    }
}
"#
            .into(),
        ),
        (
            "src/test/java/com/example/mall/OrderChannelServiceTest.java".into(),
            r#"package com.example.mall;
import org.junit.jupiter.api.Test;
import com.example.mall.OrderChannelService;
public class OrderChannelServiceTest {
    @Test
    void testHandle() {
        OrderChannelService svc = new OrderChannelService();
        svc.handle(OrderStatus.PAID);
    }
}
"#
            .into(),
        ),
        (
            "src/main/kotlin/com/example/mall/KtOrderController.kt".into(),
            r#"package com.example.mall
@RestController
@RequestMapping("/kt/orders")
class KtOrderController(private val redisTemplate: StringRedisTemplate) {
    @GetMapping("/list")
    @PreAuthorize("hasAuthority('kt:order:list')")
    fun list(status: OrderStatus): Result<List<KtOrderVO>> {
        val raw = redisTemplate.opsForValue().get("kt:order:list")
        when (status) {
            OrderStatus.PAID -> Unit
            else -> Unit
        }
        return Result.ok(emptyList())
    }
}
"#
            .into(),
        ),
    ];

    let models = extract_models(&ctx, &files);
    let units = extract_jvm_spring_workspace(&ctx, &files, &models, &gateway, &HashMap::new())
        .expect("extract jvm spring");
    let (nodes, edges) = collect_all(&units);

    let svc_q = "mall:src/main/java/com/example/mall/OrderChannelService.java";
    let handle_id = format!("fn:{svc_q}::OrderChannelService.handle");
    let rabbit_id = format!("fn:{svc_q}::OrderChannelService.onRabbit");
    let kafka_id = format!("fn:{svc_q}::OrderChannelService.onKafka");
    let evt_id = format!("fn:{svc_q}::OrderChannelService.onEvent");
    let rk_id = format!("fn:{svc_q}::OrderRocketConsumer.onMessage");

    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::ReadsCache,
        "cache:order:cache"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::ReadsCache,
        "cache:order:detail"
    ));
    let set_evict = find_edge(
        &edges,
        &handle_id,
        EdgeRelation::EvictsCache,
        "cache:order:detail",
    );
    assert_eq!(parse_meta(&set_evict.meta_json)["op"], "set");
    let del_evict = find_edge(
        &edges,
        &handle_id,
        EdgeRelation::EvictsCache,
        "cache:order:old",
    );
    assert_eq!(parse_meta(&del_evict.meta_json)["op"], "delete");
    let cache_evict = find_edge(
        &edges,
        &rabbit_id,
        EdgeRelation::EvictsCache,
        "cache:order:cache",
    );
    assert_eq!(parse_meta(&cache_evict.meta_json)["op"], "evict");

    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::LocksKey,
        "lock:order:pay"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::LocksKey,
        "lock:order:exec"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::PublishesEvent,
        "topic:q.order.paid"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::PublishesEvent,
        "topic:t.order.events"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::PublishesEvent,
        "topic:rk.order.notify"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::PublishesEvent,
        "topic:OrderPaidEvent"
    ));
    assert!(has_edge(
        &edges,
        &rabbit_id,
        EdgeRelation::ConsumesEvent,
        "topic:q.order.paid"
    ));
    assert!(has_edge(
        &edges,
        &kafka_id,
        EdgeRelation::ConsumesEvent,
        "topic:t.order.events"
    ));
    assert!(has_edge(
        &edges,
        &rk_id,
        EdgeRelation::ConsumesEvent,
        "topic:rk.order.notify"
    ));
    assert!(has_edge(
        &edges,
        &evt_id,
        EdgeRelation::ConsumesEvent,
        "topic:OrderPaidEvent"
    ));
    assert!(has_edge(
        &edges,
        &handle_id,
        EdgeRelation::DispatchesEnum,
        "enum:OrderStatus"
    ));

    // @Aspect -> AdvisesAop
    let aspect_id = format!("aspect:{svc_q}::OrderAuditAspect");
    let aspect_node = find_node(&nodes, &aspect_id);
    assert_eq!(aspect_node.kind, NodeKind::Component);
    assert_eq!(aspect_node.role, NodeRole::AspectGuard);
    let aop_edge = find_edge(
        &edges,
        &aspect_id,
        EdgeRelation::AdvisesAop,
        &format!("file:{svc_q}"),
    );
    assert!(parse_meta(&aop_edge.meta_json)["pointcut"]
        .as_str()
        .unwrap()
        .contains("OrderChannelService"));

    // Sibling subclass overrides
    let ali_impl = find_edge(
        &edges,
        "type:AlipayStrategy",
        EdgeRelation::Implements,
        "iface:PayStrategy",
    );
    assert_eq!(
        parse_meta(&ali_impl.meta_json)["overridden_methods"],
        serde_json::json!(["pay", "refund"])
    );
    let wx_impl = find_edge(
        &edges,
        "type:WechatStrategy",
        EdgeRelation::Implements,
        "iface:PayStrategy",
    );
    assert_eq!(
        parse_meta(&wx_impl.meta_json)["overridden_methods"],
        serde_json::json!(["pay"])
    );

    // JUnit @Test -> TestsTarget
    let test_id = "test:mall:src/test/java/com/example/mall/OrderChannelServiceTest.java::OrderChannelServiceTest.testHandle";
    let test_node = find_node(&nodes, test_id);
    assert_eq!(test_node.kind, NodeKind::TestCase);
    assert_eq!(test_node.role, NodeRole::TestSuite);
    assert!(has_edge(
        &edges,
        test_id,
        EdgeRelation::TestsTarget,
        "file:mall:src/main/java/com/example/mall/OrderChannelService.java"
    ));

    // Kotlin Spring controller
    let kt_ep_id = "api:GET:/kt/orders/list";
    let kt_ep = find_node(&nodes, kt_ep_id);
    assert_eq!(parse_meta(&kt_ep.meta_json)["has_auth"], true);
    assert!(has_edge(
        &edges,
        kt_ep_id,
        EdgeRelation::GuardsAuth,
        "perm:kt:order:list"
    ));
    assert!(has_edge(
        &edges,
        kt_ep_id,
        EdgeRelation::ReturnsType,
        "type:KtOrderVO"
    ));
    assert!(has_edge(
        &edges,
        kt_ep_id,
        EdgeRelation::ReadsCache,
        "cache:kt:order:list"
    ));
    assert!(has_edge(
        &edges,
        kt_ep_id,
        EdgeRelation::DispatchesEnum,
        "enum:OrderStatus"
    ));
}

#[test]
fn test_jvm_spring_round1_all_review_fixes() {
    let ctx = RepoContext::new("r1", Path::new("."));
    let gateway = GatewayRewriteChain::default();
    let files = vec![
        (
            "src/main/java/com/example/r1/Models.java".into(),
            r#"package com.example.r1;
@TableName("trade_order")
public class TradeOrderDO {
    private Long id;
}
@TableName("audit_log")
public class AuditLogDO {
    private Long id;
}
public class OrderDTO {
    private Long id;
}
@Mapper
public interface OrderMapper extends BaseMapper<TradeOrderDO> {
    TradeOrderDO selectById(Long id);
    int updateStatus(Long id, Integer status);
    int updateCustomStatus(TradeOrderDO row);
    int insertCustomLog(AuditLogDO row);
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/r1/Services.java".into(),
            r#"package com.example.r1;
public interface FlowService {
    void execute(Long id);
}
public abstract class AbstractFlowService implements FlowService {
}
@Service
public class FlowServiceImpl extends AbstractFlowService {
    @Autowired
    private OrderMapper orderMapper;

    @Override
    public void execute(Long id) {
        orderMapper.updateStatus(id, 3);
    }
}
@Service
public class DeepAndOverloadService extends ServiceImpl<OrderMapper, TradeOrderDO> {
    @Autowired
    private OrderMapper orderMapper;
    @Autowired
    private JdbcTemplate jdbcTemplate;

    public TradeOrderDO query(Long id) {
        return orderMapper.selectById(id);
    }

    public void query(OrderDTO dto) {
        orderMapper.updateStatus(1L, 2);
    }

    public void customBaseMapper(TradeOrderDO row, AuditLogDO log) {
        baseMapper.updateCustomStatus(row);
        this.getBaseMapper().insertCustomLog(log);
    }

    public void pgUtf8Sql(Long id) {
        jdbcTemplate.update("UPDATE trade_order SET memo = '已支付' WHERE id::bigint = :id", id);
    }

    public void hop0(Long id) { hop1(id); }
    private void hop1(Long id) { hop2(id); }
    private void hop2(Long id) { hop3(id); }
    private void hop3(Long id) { hop4(id); }
    private void hop4(Long id) { orderMapper.updateStatus(id, 4); }
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/r1/Controllers.java".into(),
            r#"package com.example.r1;
@PermitAll
public abstract class BaseCrudController {
    @GetMapping("/health")
    public String health() {
        return "ok";
    }
}
@RestController
@RequestMapping("/api/r1")
@PreAuthorize("hasRole('ADMIN')")
public class ChildR1Controller extends BaseCrudController {
    @Autowired
    private FlowService flowService;

    @PostMapping("/run/{id}")
    @Async
    public Object runWithSelfInv(@PathVariable Long id) {
        this.txHelper();
        flowService.execute(id);
        var res = new OrderDTO();
        return res;
    }

    @Transactional
    public void txHelper() {}
}
"#
            .into(),
        ),
        (
            "src/main/java/com/example/r1/BudgetDiamond.java".into(),
            r#"package com.example.r1;
@Service
public class BudgetEntry {
    @Autowired
    private BudgetMid mid;
    public void entry() {
        a1();
        mid.hopCross1();
    }
    private void a1() { a2(); }
    private void a2() { a3(); }
    private void a3() { mid.sharedBridge(); }
}
@Service
public class BudgetMid {
    @Autowired
    private BudgetLeaf leaf;
    public void hopCross1() { sharedBridge(); }
    public void sharedBridge() { leaf.writeFinal(); }
}
@Service
public class BudgetLeaf {
    @Autowired
    private OrderMapper orderMapper;
    public void writeFinal() {
        orderMapper.updateStatus(9L, 9);
    }
}
"#
            .into(),
        ),
    ];

    let mut xml_tables = HashMap::new();
    xml_tables.insert(
        ("com.example.r1.OrderMapper".into(), "selectById".into()),
        (BTreeSet::from(["trade_order".into()]), BTreeSet::new()),
    );
    xml_tables.insert(
        ("com.example.r1.OrderMapper".into(), "updateStatus".into()),
        (BTreeSet::new(), BTreeSet::from(["trade_order".into()])),
    );
    xml_tables.insert(
        (
            "com.example.r1.OrderMapper".into(),
            "updateCustomStatus".into(),
        ),
        (BTreeSet::new(), BTreeSet::from(["trade_order".into()])),
    );
    xml_tables.insert(
        (
            "com.example.r1.OrderMapper".into(),
            "insertCustomLog".into(),
        ),
        (BTreeSet::new(), BTreeSet::from(["audit_log".into()])),
    );

    let models = extract_models(&ctx, &files);
    let units = extract_jvm_spring_workspace(&ctx, &files, &models, &gateway, &xml_tables)
        .expect("extract jvm spring round 1");
    let (nodes, edges) = collect_all(&units);

    // Fix #2: overloaded fn: IDs stay distinct; read-only overload has ZERO WRITES_TABLE
    let svc_q = "r1:src/main/java/com/example/r1/Services.java";
    let query_nodes: Vec<&&NodeRow> = nodes
        .iter()
        .filter(|n| {
            n.node_id
                .starts_with(&format!("fn:{svc_q}::DeepAndOverloadService.query#"))
        })
        .collect();
    assert_eq!(
        query_nodes.len(),
        2,
        "expected 2 disambiguated query overloads"
    );
    let ro_node = query_nodes
        .iter()
        .find(|n| {
            has_edge(
                &edges,
                &n.node_id,
                EdgeRelation::ReadsTable,
                "table:trade_order",
            ) && !has_edge(
                &edges,
                &n.node_id,
                EdgeRelation::WritesTable,
                "table:trade_order",
            )
        })
        .expect("read-only query(Long) overload must not carry WRITES_TABLE");
    let rw_node = query_nodes
        .iter()
        .find(|n| {
            has_edge(
                &edges,
                &n.node_id,
                EdgeRelation::WritesTable,
                "table:trade_order",
            )
        })
        .expect("write query(OrderDTO) overload must carry WRITES_TABLE");
    assert_ne!(ro_node.node_id, rw_node.node_id);

    // Fix #7: baseMapper.<custom> and this.getBaseMapper().<custom> hit xml_method_tables
    let bm_id = format!("fn:{svc_q}::DeepAndOverloadService.customBaseMapper");
    assert!(has_edge(
        &edges,
        &bm_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));
    assert!(has_edge(
        &edges,
        &bm_id,
        EdgeRelation::WritesTable,
        "table:audit_log"
    ));

    // Fix #1: UTF-8 literal + PG ::bigint cast SQL still extracts WRITES_TABLE
    let pg_id = format!("fn:{svc_q}::DeepAndOverloadService.pgUtf8Sql");
    assert!(has_edge(
        &edges,
        &pg_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    // Fix #8: exact 4th intra-class hop + Pareto non-dominating cross budget
    let hop0_id = format!("fn:{svc_q}::DeepAndOverloadService.hop0");
    assert!(has_edge(
        &edges,
        &hop0_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));
    let budget_id = "fn:r1:src/main/java/com/example/r1/BudgetDiamond.java::BudgetEntry.entry";
    assert!(has_edge(
        &edges,
        budget_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    // Fix #3, #4, #5, #6: Endpoint carries deferred + self_inv, child @PreAuthorize beats ancestor @PermitAll,
    // no bogus type:var, and abstract intermediate class resolves to FlowServiceImpl
    let run_id = "api:POST:/api/r1/run/{}";
    let run_meta = parse_meta(&find_node(&nodes, run_id).meta_json);
    assert_eq!(run_meta["has_auth"], true);
    assert_eq!(run_meta["is_public"], false);
    assert_eq!(run_meta["deferred"], true);
    assert!(has_edge(
        &edges,
        run_id,
        EdgeRelation::GuardsAuth,
        "perm:ADMIN"
    ));
    assert!(run_meta["spring_self_invocation"]
        .as_array()
        .is_some_and(|arr| arr.iter().any(|x| x["callee"] == "txHelper")));
    assert!(!has_edge(
        &edges,
        run_id,
        EdgeRelation::ReturnsType,
        "type:var"
    ));
    assert!(has_edge(
        &edges,
        run_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    // Fix #9: unoverridden concrete endpoint from abstract base controller
    let health_ep = find_node(&nodes, "api:GET:/api/r1/health");
    let health_meta = parse_meta(&health_ep.meta_json);
    assert_eq!(health_meta["controller"], "ChildR1Controller");
    assert_eq!(health_meta["has_auth"], true);
    assert_eq!(health_meta["is_public"], false);
    assert!(has_edge(
        &edges,
        "api:GET:/api/r1/health",
        EdgeRelation::GuardsAuth,
        "perm:ADMIN"
    ));
}

#[test]
fn test_fix_r1_kotlin_str_consts_and_enum_mq_dlx_parity() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let ctx = RepoContext::new("kt-svc", tmp.path());
    let files = vec![
        (
            "src/main/kotlin/acme/CacheNames.kt".to_string(),
            "package acme\nobject CacheNames {\n  const val SYS_OSS_CONFIG = \"sys_oss_config\"\n}\n".to_string(),
        ),
        (
            "src/main/kotlin/acme/QueueEnum.kt".to_string(),
            "package acme\nenum class QueueEnum(val exchange: String, val queue: String) {\n  QUEUE_TTL_ORDER_CANCEL(\"mall.order.direct.ttl\", \"mall.order.cancel.ttl\")\n}\n".to_string(),
        ),
        (
            "src/main/kotlin/acme/OrderKtService.kt".to_string(),
            "package acme\nimport org.springframework.stereotype.Service\nimport org.springframework.amqp.core.AmqpTemplate\n@Service\nclass OrderKtService(private val amqpTemplate: AmqpTemplate) {\n  fun run(k: String, v: String, id: Long) {\n    CacheUtils.put(CacheNames.SYS_OSS_CONFIG, k, v)\n    amqpTemplate.convertAndSend(QueueEnum.QUEUE_TTL_ORDER_CANCEL.exchange, id)\n  }\n}\n".to_string(),
        ),
    ];
    let models = extract_models(&ctx, &files);
    let units = extract_jvm_spring_workspace(
        &ctx,
        &files,
        &models,
        &GatewayRewriteChain::default(),
        &HashMap::new(),
    )
    .expect("extract kotlin spring");
    let (_, edges) = collect_all(&units);
    assert!(
        edges
            .iter()
            .any(|e| e.relation == EdgeRelation::EvictsCache && e.dst_id == "cache:sys_oss_config"),
        "expected Kotlin CacheNames.SYS_OSS_CONFIG -> cache:sys_oss_config, got: {edges:?}"
    );
    assert!(
        edges.iter().any(|e| e.relation == EdgeRelation::PublishesEvent && e.dst_id == "topic:mall.order.cancel"),
        "expected Kotlin QueueEnum.QUEUE_TTL_ORDER_CANCEL -> topic:mall.order.cancel, got: {edges:?}"
    );
}
