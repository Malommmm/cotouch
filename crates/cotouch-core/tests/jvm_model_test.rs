use std::path::Path;

use cotouch_core::extractors::jvm_model::JvmModelExtractor;
use cotouch_core::extractors::{LanguageExtractor, RepoContext};
use cotouch_core::schema::{Confidence, EdgeRelation, NodeKind, NodeRole, Provenance};
use cotouch_core::{FileDigest, Store};
use serde_json::Value;

fn parse_meta(meta_json: &str) -> Value {
    serde_json::from_str(meta_json).expect("meta_json must be valid JSON")
}

fn find_node<'a>(
    unit: &'a cotouch_core::schema::ExtractedUnit,
    id: &str,
) -> &'a cotouch_core::schema::NodeRow {
    unit.nodes
        .iter()
        .find(|n| n.node_id == id)
        .unwrap_or_else(|| {
            panic!(
                "missing node {id}; got {:?}",
                unit.nodes.iter().map(|n| &n.node_id).collect::<Vec<_>>()
            )
        })
}

fn has_edge(
    unit: &cotouch_core::schema::ExtractedUnit,
    src: &str,
    rel: EdgeRelation,
    dst: &str,
) -> bool {
    unit.edges
        .iter()
        .any(|e| e.src_id == src && e.relation == rel && e.dst_id == dst)
}

#[test]
fn test_jvm_model_hostile_text_blocks_long_swagger_and_lombok_metadata() {
    let long_desc = "desc_".repeat(140); // > 700 chars
    assert!(long_desc.len() > 650);

    let java_src = format!(
        r#"package com.example.order;

import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import com.fasterxml.jackson.annotation.JsonFormat;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;
import com.fasterxml.jackson.databind.annotation.JsonSerialize;
import com.fasterxml.jackson.databind.ser.std.ToStringSerializer;
import java.math.BigInteger;
import java.util.List;
import java.util.Map;

/* @TableName("commented_fake_table") */
@Data
@Schema(
    description = "{long_desc}"
)
public class OrderVO {{
    Long orderId;
    boolean isVip;

    @JsonProperty("is_active")
    boolean isActive;

    @JsonSerialize(using = ToStringSerializer.class)
    Long safeId;

    @JsonFormat(shape = JsonFormat.Shape.STRING)
    Long fmtSafeId;

    @JsonFormat(pattern = "yyyy-MM-dd")
    @JsonDeserialize(using = CustomDeser.class)
    String createdAt;

    @JsonFormat(pattern = "yyyy-MM-dd")
    @JsonDeserialize(using = SafeContextualDeser.class)
    String updatedAt;

    BigInteger traceNo;
    Map<String, List<OrderItemVO>> groupedItems;

    String hostileSql() {{
        char rparen = ')';
        String sql = """
            SELECT ')' FROM fake_textblock_table
            WHERE note = "not a field" AND c = '{{rparen}}'
            """;
        return sql + rparen;
    }}

    public static class OrderItemVO {{
        Long itemId;
        Integer qty;
    }}
}}

class CustomDeser extends JsonDeserializer<String> {{}}

class SafeContextualDeser extends JsonDeserializer<String> implements ContextualDeserializer {{}}

public record OrderReceipt(
    Long receiptId,
    @JsonProperty("total_cents") Integer totalCents
) {{}}

@TableName("trade_order")
public class TradeOrderDO {{
    @TableId("id")
    private Long id;

    @TableField("amount_cents")
    private Integer amountCents;

    private String buyerName;

    @TableField(exist = false)
    private String displayLabel;

    @Transient
    private String tempNote;

    private static final String DEFAULT_CURRENCY = "CNY";
    private transient String cachedHash;
    private final String KIND_CODE = "ORD";

    @Column(name = "unit_price")
    private Integer unitPrice;
}}

@Mapper
public interface OrderMapper extends BaseMapper<TradeOrderDO> {{
    @Select("SELECT ')' FROM trade_order WHERE id = #{{id}}")
    TradeOrderDO findById(Long id);

    @UpdateProvider(type = SqlBuilder.class, method = "update")
    int updateDynamic(TradeOrderDO row);

    List<TradeOrderDO> selectByBuyer(String buyer);

    default int ping() {{
        return 1;
    }}

    static String version() {{
        return "1";
    }}
}}

public enum OrderStatus {{
    CREATED,
    PAID,
    REFUNDED;

    public boolean isTerminal() {{
        return this == REFUNDED;
    }}
}}
"#
    );

    let ext = JvmModelExtractor::new();
    let ctx = RepoContext::new("mall-order", Path::new("."));
    let rel = "src/main/java/com/example/order/OrderBundle.java";
    assert!(ext.supports(rel));
    assert!(!ext.supports("assets/app.min.java"));
    assert!(ext.supports("src/main/kotlin/Model.kt"));
    assert!(ext.supports("build.gradle.kts"));
    assert!(!ext.supports("src/app.ts"));

    let (unit, summaries) = ext
        .extract_jvm_models(&ctx, rel, &java_src)
        .expect("extract java bundle");
    let ext_trait: &dyn LanguageExtractor = &ext;
    assert!(ext_trait.supports(rel));
    let trait_unit = ext_trait
        .extract(&ctx, rel, &java_src)
        .expect("trait extract java bundle");
    assert_eq!(trait_unit.nodes.len(), unit.nodes.len());

    let file_node = find_node(
        &unit,
        "file:mall-order:src/main/java/com/example/order/OrderBundle.java",
    );
    assert_eq!(file_node.kind, NodeKind::File);
    assert_eq!(file_node.provenance, Provenance::Treesitter);

    let vo = find_node(&unit, "type:OrderVO");
    assert_eq!(vo.kind, NodeKind::TypeContract);
    assert_eq!(vo.role, NodeRole::Dto);
    assert_eq!(vo.provenance, Provenance::Treesitter);
    assert_eq!(vo.confidence, Confidence::Exact);
    let vo_meta = parse_meta(&vo.meta_json);
    assert_eq!(vo_meta["fqcn"], "com.example.order.OrderVO");
    let vo_fields: Vec<&str> = vo_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(vo_fields.contains(&"orderId"));
    assert!(vo_fields.contains(&"isVip"));
    assert!(vo_fields.contains(&"is_active"));
    assert!(vo_fields.contains(&"groupedItems"));
    assert!(!vo_fields.contains(&"sql"));
    assert_eq!(
        vo_meta["field_types"]["groupedItems"],
        "Map<String, List<OrderItemVO>>"
    );

    let risks: Vec<&str> = vo_meta["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(risks.contains(&"orderId"));
    assert!(risks.contains(&"traceNo"));
    assert!(!risks.contains(&"safeId"));
    assert!(!risks.contains(&"fmtSafeId"));

    let drifts = vo_meta["lombok_boolean_is_drift"].as_array().unwrap();
    assert_eq!(drifts.len(), 1);
    assert_eq!(drifts[0]["field"], "isVip");
    assert_eq!(drifts[0]["wire"], "vip");

    let conflicts = vo_meta["jackson_format_conflicts"].as_array().unwrap();
    assert_eq!(conflicts.len(), 1);
    assert_eq!(conflicts[0]["field"], "createdAt");
    assert_eq!(conflicts[0]["deserializer"], "CustomDeser");

    let nested_vo = find_node(&unit, "type:OrderItemVO");
    let nested_meta = parse_meta(&nested_vo.meta_json);
    assert_eq!(nested_meta["fqcn"], "com.example.order.OrderVO.OrderItemVO");
    assert!(nested_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v == "itemId"));

    let rec = find_node(&unit, "type:OrderReceipt");
    let rec_meta = parse_meta(&rec.meta_json);
    let rec_fields: Vec<&str> = rec_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(rec_fields.contains(&"receiptId"));
    assert!(rec_fields.contains(&"total_cents"));
    assert!(rec_meta["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v == "receiptId"));

    let entity = find_node(&unit, "type:TradeOrderDO");
    assert_eq!(entity.role, NodeRole::Entity);
    let e_meta = parse_meta(&entity.meta_json);
    assert_eq!(e_meta["table_name"], "trade_order");
    let persisted: Vec<&str> = e_meta["persisted_fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let db_cols: Vec<&str> = e_meta["db_columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(persisted.contains(&"id"));
    assert!(persisted.contains(&"amountCents"));
    assert!(persisted.contains(&"buyerName"));
    assert!(persisted.contains(&"unitPrice"));
    assert!(!persisted.contains(&"displayLabel"));
    assert!(!persisted.contains(&"tempNote"));
    assert!(!persisted.contains(&"DEFAULT_CURRENCY"));
    assert!(!persisted.contains(&"cachedHash"));
    assert!(!persisted.contains(&"KIND_CODE"));
    assert!(db_cols.contains(&"id"));
    assert!(db_cols.contains(&"amount_cents"));
    assert!(db_cols.contains(&"buyer_name"));
    assert!(db_cols.contains(&"unit_price"));
    assert!(!db_cols.contains(&"display_label"));
    assert!(has_edge(
        &unit,
        "type:TradeOrderDO",
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));
    assert!(!unit
        .edges
        .iter()
        .any(|e| { e.src_id == "type:TradeOrderDO" && e.relation == EdgeRelation::WritesTable }));

    let do_sum = summaries
        .iter()
        .find(|s| s.simple_name == "TradeOrderDO")
        .unwrap();
    assert!(!do_sum.fields["displayLabel"].persisted);
    assert_eq!(do_sum.fields["displayLabel"].db_column, None);
    assert!(!do_sum.fields["tempNote"].persisted);
    assert!(!do_sum.fields["DEFAULT_CURRENCY"].persisted);
    assert!(!do_sum.fields["cachedHash"].persisted);
    assert!(!do_sum.fields["KIND_CODE"].persisted);
    assert!(do_sum.fields["amountCents"].persisted);
    assert_eq!(
        do_sum.fields["amountCents"].db_column.as_deref(),
        Some("amount_cents")
    );

    let mapper = find_node(&unit, "iface:OrderMapper");
    assert_eq!(mapper.kind, NodeKind::InterfaceTrait);
    assert_eq!(mapper.role, NodeRole::Repository);
    let m_meta = parse_meta(&mapper.meta_json);
    assert_eq!(m_meta["is_mapper"], true);
    assert_eq!(m_meta["mp_entity"], "TradeOrderDO");
    assert_eq!(
        m_meta["annotated_methods"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap())
            .collect::<Vec<_>>(),
        vec!["findById", "updateDynamic"]
    );
    assert_eq!(
        m_meta["unannotated_methods"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap())
            .collect::<Vec<_>>(),
        vec!["selectByBuyer"]
    );
    let mapper_sum = summaries
        .iter()
        .find(|s| s.simple_name == "OrderMapper")
        .unwrap();
    assert!(mapper_sum.is_mapper);
    assert_eq!(
        mapper_sum.generic_super_args,
        vec![("BaseMapper".to_string(), vec!["TradeOrderDO".to_string()])]
    );

    let status_enum = find_node(&unit, "enum:OrderStatus");
    assert_eq!(status_enum.kind, NodeKind::EnumType);
    assert_eq!(status_enum.role, NodeRole::EnumDef);
    let s_meta = parse_meta(&status_enum.meta_json);
    assert_eq!(
        s_meta["members"],
        serde_json::json!(["CREATED", "PAID", "REFUNDED"])
    );
    assert_eq!(s_meta["variants"], s_meta["members"]);
}

#[test]
fn test_jvm_model_4_level_inheritance_and_mp_service_hierarchy() {
    let java_src = r#"package com.example.trade;

import java.io.Serializable;

public class GrandBaseVO implements Serializable {
    private Long id;
}

public class MidBaseVO extends GrandBaseVO {
    private String tenantId;
}

public class DetailBaseVO extends MidBaseVO {
    private Integer status;
}

public class FullOrderVO extends DetailBaseVO {
    private String orderNo;
}

@Entity
@Table(name = "legacy_item")
public class LegacyItem {
    private Long itemId;
}

public interface OrderService extends IService<TradeOrderDO> {
    void cancel(Long id);
}

@Service
public class OrderServiceImpl extends ServiceImpl<OrderMapper, TradeOrderDO> implements OrderService {
    @Override
    public void cancel(Long id) {}
}
"#;

    let ext = JvmModelExtractor::new();
    let ctx = RepoContext::new("svc", Path::new("."));
    let (unit, summaries) = ext
        .extract_jvm_models(
            &ctx,
            "src/main/java/com/example/trade/Hierarchy.java",
            java_src,
        )
        .expect("extract hierarchy");

    assert!(has_edge(
        &unit,
        "type:FullOrderVO",
        EdgeRelation::EmbedsStruct,
        "type:DetailBaseVO"
    ));
    assert!(has_edge(
        &unit,
        "type:DetailBaseVO",
        EdgeRelation::EmbedsStruct,
        "type:MidBaseVO"
    ));
    assert!(has_edge(
        &unit,
        "type:MidBaseVO",
        EdgeRelation::EmbedsStruct,
        "type:GrandBaseVO"
    ));
    assert!(!has_edge(
        &unit,
        "type:GrandBaseVO",
        EdgeRelation::Implements,
        "iface:Serializable"
    ));

    let legacy = find_node(&unit, "type:LegacyItem");
    assert_eq!(legacy.role, NodeRole::Entity);
    assert!(has_edge(
        &unit,
        "type:LegacyItem",
        EdgeRelation::ReadsTable,
        "table:legacy_item"
    ));

    let svc_iface = find_node(&unit, "iface:OrderService");
    assert_eq!(svc_iface.role, NodeRole::Service);
    assert_eq!(
        parse_meta(&svc_iface.meta_json)["mp_entity"],
        "TradeOrderDO"
    );

    let impl_sum = summaries
        .iter()
        .find(|s| s.simple_name == "OrderServiceImpl")
        .unwrap();
    assert_eq!(
        impl_sum.generic_super_args,
        vec![(
            "ServiceImpl".to_string(),
            vec!["OrderMapper".to_string(), "TradeOrderDO".to_string()]
        )]
    );
    assert!(has_edge(
        &unit,
        "type:OrderServiceImpl",
        EdgeRelation::Implements,
        "iface:OrderService"
    ));
    assert!(!has_edge(
        &unit,
        "type:OrderServiceImpl",
        EdgeRelation::EmbedsStruct,
        "type:ServiceImpl"
    ));
}

#[test]
fn test_jvm_model_kotlin_data_class_enum_interface_and_mapper() {
    let kt_src = r#"package com.shop.model

@TableName("kt_order")
@Data
data class KtOrderDO(
    @TableId("id")
    val id: Long,
    @JsonProperty("order_no")
    val orderNo: String,
    val isVip: Boolean,
    @TableField(exist = false)
    val label: String? = null
)

data class KtOrderVO(
    val orderId: Long?,
    val items: List<String>
) : BaseVO()

enum class KtStatus {
    OPEN,
    CLOSED
}

@Mapper
interface KtOrderMapper : BaseMapper<KtOrderDO> {
    @Select("SELECT 1")
    fun ping(): Int

    fun listAll(): List<KtOrderDO>
}

interface KtOrderService : IService<KtOrderDO>

object KtConstants {
    const val VERSION: Int = 1
}
"#;

    let ext = JvmModelExtractor::new();
    let ctx = RepoContext::new("kt-svc", Path::new("."));
    let (unit, summaries) = ext
        .extract_jvm_models(&ctx, "src/main/kotlin/com/shop/model/Models.kt", kt_src)
        .expect("extract kotlin");

    let kt_do = find_node(&unit, "type:KtOrderDO");
    assert_eq!(kt_do.role, NodeRole::Entity);
    let do_meta = parse_meta(&kt_do.meta_json);
    assert_eq!(do_meta["table_name"], "kt_order");
    assert_eq!(do_meta["fqcn"], "com.shop.model.KtOrderDO");
    let do_fields: Vec<&str> = do_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(do_fields.contains(&"id"));
    assert!(do_fields.contains(&"order_no"));
    assert!(do_fields.contains(&"isVip"));
    assert!(do_fields.contains(&"label"));
    let persisted: Vec<&str> = do_meta["persisted_fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(persisted.contains(&"id"));
    assert!(persisted.contains(&"orderNo"));
    assert!(!persisted.contains(&"label"));
    assert!(do_meta["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v == "id"));
    let drifts = do_meta["lombok_boolean_is_drift"].as_array().unwrap();
    assert_eq!(drifts.len(), 1);
    assert_eq!(drifts[0]["field"], "isVip");
    assert_eq!(drifts[0]["wire"], "vip");
    assert!(has_edge(
        &unit,
        "type:KtOrderDO",
        EdgeRelation::ReadsTable,
        "table:kt_order"
    ));

    let kt_vo = find_node(&unit, "type:KtOrderVO");
    assert_eq!(kt_vo.role, NodeRole::Dto);
    assert!(parse_meta(&kt_vo.meta_json)["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v == "orderId"));
    assert!(has_edge(
        &unit,
        "type:KtOrderVO",
        EdgeRelation::EmbedsStruct,
        "type:BaseVO"
    ));

    let kt_enum = find_node(&unit, "enum:KtStatus");
    assert_eq!(kt_enum.kind, NodeKind::EnumType);
    assert_eq!(
        parse_meta(&kt_enum.meta_json)["members"],
        serde_json::json!(["OPEN", "CLOSED"])
    );

    let kt_mapper = find_node(&unit, "iface:KtOrderMapper");
    assert_eq!(kt_mapper.role, NodeRole::Repository);
    let m_meta = parse_meta(&kt_mapper.meta_json);
    assert_eq!(m_meta["mp_entity"], "KtOrderDO");
    assert_eq!(m_meta["annotated_methods"], serde_json::json!(["ping"]));
    assert_eq!(
        m_meta["unannotated_methods"],
        serde_json::json!(["listAll"])
    );

    let kt_svc = find_node(&unit, "iface:KtOrderService");
    assert_eq!(kt_svc.role, NodeRole::Service);
    assert_eq!(parse_meta(&kt_svc.meta_json)["mp_entity"], "KtOrderDO");

    assert!(summaries
        .iter()
        .any(|s| s.simple_name == "KtOrderDO" && s.is_kotlin));
    assert!(summaries
        .iter()
        .any(|s| s.simple_name == "KtConstants" && s.is_kotlin));

    // Store persistence round-trip check
    let mut store = Store::open_in_memory().expect("open store");
    let digest = FileDigest {
        mtime_ns: 0,
        size_bytes: kt_src.len() as u64,
        content_sha256: "aa".repeat(32),
    };
    store
        .sync_incremental(
            &[(
                "kt-svc:src/main/kotlin/com/shop/model/Models.kt".into(),
                digest,
                unit,
            )],
            &[],
        )
        .expect("store must persist JVM unit cleanly");
}

#[test]
fn test_jvm_model_round1_mapper_leak_final_init_and_kotlin_bool_drift() {
    let ext = JvmModelExtractor::new();
    let ctx = RepoContext::new("mall", Path::new("."));

    // 1. Co-located classes & auxiliary interface in OrderMapper.java must NOT inherit is_mapper
    let mapper_src = r#"package com.example.dao;

public interface OrderMapper {
    OrderRow findOne(Long id);

    class OrderRow {
        Long id;
    }
}

class SqlBuilder {
    String build() {
        return "SELECT 1";
    }
}

interface RowHelper {
    void help();
}
"#;
    let (m_unit, m_sums) = ext
        .extract_jvm_models(
            &ctx,
            "src/main/java/com/example/dao/OrderMapper.java",
            mapper_src,
        )
        .expect("extract OrderMapper.java");

    let mapper_sum = m_sums
        .iter()
        .find(|s| s.simple_name == "OrderMapper")
        .unwrap();
    assert!(mapper_sum.is_mapper);
    assert_eq!(
        find_node(&m_unit, "iface:OrderMapper").role,
        NodeRole::Repository
    );

    for non_mapper in ["OrderRow", "SqlBuilder"] {
        let s = m_sums.iter().find(|s| s.simple_name == non_mapper).unwrap();
        assert!(
            !s.is_mapper,
            "{non_mapper} in OrderMapper.java must not be marked is_mapper"
        );
        assert_eq!(
            find_node(&m_unit, &format!("type:{non_mapper}")).role,
            NodeRole::Dto
        );
    }
    let helper_sum = m_sums
        .iter()
        .find(|s| s.simple_name == "RowHelper")
        .unwrap();
    assert!(!helper_sum.is_mapper);
    assert_eq!(
        find_node(&m_unit, "iface:RowHelper").role,
        NodeRole::Service
    );

    // 2. Initialized camelCase non-static final fields remain persisted/wire-visible
    let final_src = r#"package com.example.model;

import java.util.ArrayList;
import java.util.List;

@TableName("final_init_tbl")
public class FinalInitEntity {
    private final List<Long> ids = new ArrayList<>();
    private final String version = "v1";
    private final String KIND_CODE = "ORD";
}
"#;
    let (f_unit, f_sums) = ext
        .extract_jvm_models(
            &ctx,
            "src/main/java/com/example/model/FinalInitEntity.java",
            final_src,
        )
        .expect("extract FinalInitEntity.java");

    let f_meta = parse_meta(&find_node(&f_unit, "type:FinalInitEntity").meta_json);
    let f_fields: Vec<&str> = f_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let f_persisted: Vec<&str> = f_meta["persisted_fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let f_cols: Vec<&str> = f_meta["db_columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let f_risks: Vec<&str> = f_meta["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(f_fields.contains(&"ids"));
    assert!(f_fields.contains(&"version"));
    assert!(!f_fields.contains(&"KIND_CODE"));
    assert!(f_persisted.contains(&"ids"));
    assert!(f_persisted.contains(&"version"));
    assert!(!f_persisted.contains(&"KIND_CODE"));
    assert!(f_cols.contains(&"ids"));
    assert!(f_cols.contains(&"version"));
    assert!(f_risks.contains(&"ids"));
    let f_sum = f_sums
        .iter()
        .find(|s| s.simple_name == "FinalInitEntity")
        .unwrap();
    assert!(f_sum.fields["ids"].persisted);
    assert!(f_sum.fields["version"].persisted);
    assert!(!f_sum.fields["KIND_CODE"].persisted);

    // 3. Kotlin data class non-null Boolean (without @Data) flags drift; nullable Boolean? (even with @Data) does NOT
    let kt_src = r#"package com.shop.model

data class PlainKtVO(
    val isVip: Boolean,
    val name: String
)

@Data
data class AnnotatedNullableKtVO(
    val isActive: Boolean?,
    val isEnabled: kotlin.Boolean,
    val isReady: kotlin.Boolean?
)
"#;
    let (k_unit, _) = ext
        .extract_jvm_models(&ctx, "src/main/kotlin/com/shop/model/BoolDrift.kt", kt_src)
        .expect("extract BoolDrift.kt");

    let plain_meta = parse_meta(&find_node(&k_unit, "type:PlainKtVO").meta_json);
    assert_eq!(
        plain_meta["lombok_boolean_is_drift"],
        serde_json::json!([{"field": "isVip", "wire": "vip"}])
    );
    let ann_meta = parse_meta(&find_node(&k_unit, "type:AnnotatedNullableKtVO").meta_json);
    assert_eq!(
        ann_meta["lombok_boolean_is_drift"],
        serde_json::json!([{"field": "isEnabled", "wire": "enabled"}])
    );
}
