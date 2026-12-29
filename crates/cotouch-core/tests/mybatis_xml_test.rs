use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use cotouch_core::extractors::gateway::GatewayRewriteChain;
use cotouch_core::extractors::jvm_model::{JvmModelExtractor, JvmTypeSummary};
use cotouch_core::extractors::jvm_spring::extract_jvm_spring_workspace;
use cotouch_core::extractors::mybatis_xml::extract_mybatis_and_sql_workspace;
use cotouch_core::extractors::RepoContext;
use cotouch_core::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance,
};
use cotouch_core::{FileDigest, Store};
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

fn dummy_digest(seed: &str) -> FileDigest {
    FileDigest {
        mtime_ns: 1,
        size_bytes: seed.len() as u64,
        content_sha256: format!("sha-{seed}"),
    }
}

fn extract_models(
    ctx: &RepoContext<'_>,
    java_files: &[(String, String)],
) -> (Vec<(String, ExtractedUnit)>, Vec<JvmTypeSummary>) {
    let ext = JvmModelExtractor::new();
    let mut units = Vec::new();
    let mut models = Vec::new();
    for (rel, src) in java_files {
        let (unit, ts) = ext.extract_jvm_models(ctx, rel, src).expect("jvm extract");
        units.push((ctx.qualify_file(rel), unit));
        models.extend(ts);
    }
    (units, models)
}

#[test]
fn test_mybatis_xml_resultmap_pojo_binding_cross_xml_include_and_backtick_sql() {
    let ctx = RepoContext::new("mall", Path::new("."));
    let java_files = vec![
        (
            "src/main/java/acme/OrderRecord.java".into(),
            r#"package acme;
public class OrderRecord {
    private Long id;
    private Long amountCents;
    private String status;
}
"#
            .into(),
        ),
        (
            "src/main/java/acme/OrderMapper.java".into(),
            r#"package acme;
import org.apache.ibatis.annotations.Mapper;
@Mapper
public interface OrderMapper {
    OrderRecord findById(Long id);
    int updateStatus(Long id, String status);
    int batchInsert(java.util.List<OrderRecord> items);
}
"#
            .into(),
        ),
    ];
    let (_jvm_units, mut jvm_models) = extract_models(&ctx, &java_files);
    assert_eq!(
        jvm_models
            .iter()
            .find(|m| m.simple_name == "OrderRecord")
            .unwrap()
            .table_name,
        None
    );

    let xml_files = vec![
        (
            "pom.xml".into(),
            r#"<project><modelVersion>4.0.0</modelVersion></project>"#.into(),
        ),
        (
            "src/main/resources/logback.xml".into(),
            r#"<configuration><appender name="STDOUT"/></configuration>"#.into(),
        ),
        (
            "src/main/resources/mapper/CommonMapper.xml".into(),
            r#"<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="acme.Common">
  <sql id="Cols">id, amount_cents, status, note</sql>
  <resultMap id="AuditBaseMap" type="acme.OrderRecord">
    <id column="id" property="id"/>
    <result column="audit_user" property="auditUser"/>
  </resultMap>
</mapper>"#
                .into(),
        ),
        (
            "src/main/resources/mapper/OrderMapper.xml".into(),
            r#"<?xml version="1.0" encoding="UTF-8" ?>
<!-- 订单 mapper 注释 -->
<mapper namespace="acme.OrderMapper">
  <resultMap id="BaseResultMap" type="acme.OrderRecord" extends="Common.AuditBaseMap">
    <result column="amount_cents" property="amountCents"/>
    <result column="status" property="status"/>
    <association property="buyer" javaType="acme.BuyerInfo">
      <result column="buyer_nick" property="nick"/>
    </association>
  </resultMap>

  <select id="findById" resultMap="BaseResultMap">
    <bind name="pattern" value="'%' + kw + '%'"/>
    SELECT <include refid="Common.Cols"/>
    FROM `mall_db`.`trade_order`
    <where>
      <if test="id != null">AND id = #{id}</if>
      <if test="maxId != null">AND id &lt;= #{maxId}</if>
      <if test="minAmt != null"><![CDATA[AND amount_cents >= #{minAmt}]]></if>
      <if test="kw != null">AND note LIKE '%#{kw}%'</if>
      <if test="status == null">AND status = '已支付'</if>
      <if test="ids != null">
        AND id IN
        <foreach collection="ids" item="it" open="(" close=")" separator=",">#{it}</foreach>
      </if>
      <choose>
        <when test="onlyPaid">AND status = 'PAID'</when>
        <otherwise>AND status != 'CANCELLED'</otherwise>
      </choose>
    </where>
    <if test="sortCol != null">ORDER BY ${sortCol}</if>
    LIMIT #{limit}
  </select>

  <update id="updateStatus">
    UPDATE `mall_db`.`trade_order`
    <set>
      <if test="status != null">status = #{status},</if>
      <if test="note != null">note = #{note},</if>
    </set>
    WHERE id = #{id}
  </update>

  <insert id="batchInsert">
    INSERT INTO `mall_db`.`trade_order` (amount_cents, status)
    VALUES
    <foreach collection="items" item="it" separator=",">
      (#{it.amountCents}, #{it.status})
    </foreach>
  </insert>

  <select id="countWithAudit" resultType="int">
    SELECT COUNT(*)
    FROM `mall_db`.`trade_order`
    <trim prefix="WHERE" prefixOverrides="AND |OR ">
      OR EXISTS (SELECT 1 FROM `mall_db`.`order_audit` a WHERE a.order_id = trade_order.id)
    </trim>
  </select>
</mapper>"#
                .into(),
        ),
    ];

    let sql_files = vec![
        (
            "db/migration/V10__alter_order.sql".into(),
            r#"-- UTF-8 注释: 订单表升级
GRANT SELECT ON mall_db.trade_order TO 'ro_user';
ALTER TABLE `mall_db`.`trade_order` DROP COLUMN legacy_code;
ALTER TABLE `mall_db`.`trade_order` RENAME COLUMN note TO memo;
ALTER TABLE `mall_db`.`trade_order` CHANGE COLUMN amount_cents total_cents BIGINT NOT NULL;
"#
            .into(),
        ),
        (
            "db/migration/V2__add_risk_flag.sql".into(),
            r#"ALTER TABLE trade_order ADD COLUMN risk_flag VARCHAR(16);"#.into(),
        ),
        (
            "db/migration/V3__bad_rollback.down.sql".into(),
            r#"ALTER TABLE trade_order ADD COLUMN down_only_col INT;"#.into(),
        ),
        (
            "db/migration/V1__init.sql".into(),
            r#"/* 初始建表 */
CREATE TABLE IF NOT EXISTS `mall_db`.`trade_order` (
    id BIGINT PRIMARY KEY,
    amount_cents BIGINT NOT NULL,
    legacy_code VARCHAR(32),
    note VARCHAR(255) DEFAULT '订单;备注',
    status VARCHAR(32)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"#
            .into(),
        ),
    ];

    let summary = extract_mybatis_and_sql_workspace(&ctx, &xml_files, &sql_files, &mut jvm_models)
        .expect("extract mybatis & sql");

    // 1. Unannotated POJO promoted in-memory AND in promoted_entity_units
    let order_rec = jvm_models
        .iter()
        .find(|m| m.simple_name == "OrderRecord")
        .unwrap();
    assert_eq!(order_rec.table_name.as_deref(), Some("trade_order"));
    assert_eq!(order_rec.role, NodeRole::Entity);

    let (prom_nodes, prom_edges) = collect_all(&summary.promoted_entity_units);
    let prom_node = find_node(&prom_nodes, "type:OrderRecord");
    assert_eq!(prom_node.role, NodeRole::Entity);
    assert_eq!(prom_node.file, "mall:src/main/java/acme/OrderRecord.java");
    let prom_meta = parse_meta(&prom_node.meta_json);
    assert_eq!(prom_meta["table_name"], "trade_order");
    assert_eq!(prom_meta["promoted_from_result_map"], true);
    let prom_fields: Vec<&str> = prom_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(prom_fields.contains(&"amountCents"));
    assert!(has_edge(
        &prom_edges,
        "type:OrderRecord",
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));

    // 2. Non-MyBatis XML skipped; MapperXml + BINDS_XML + resultMap column_props emitted
    let (xml_nodes, xml_edges) = collect_all(&summary.xml_units);
    assert!(
        !xml_nodes
            .iter()
            .any(|n| n.file.ends_with("pom.xml") || n.file.ends_with("logback.xml")),
        "non-MyBatis XML must be skipped"
    );
    let mapper_node = find_node(&xml_nodes, "mapper_xml:acme.OrderMapper");
    assert_eq!(mapper_node.kind, NodeKind::MapperXml);
    assert_eq!(mapper_node.role, NodeRole::MapperXml);
    assert_eq!(mapper_node.provenance, Provenance::XmlAst);
    assert_eq!(mapper_node.confidence, Confidence::Exact);
    let m_meta = parse_meta(&mapper_node.meta_json);
    assert_eq!(m_meta["namespace"], "acme.OrderMapper");
    assert_eq!(m_meta["mapper_simple_name"], "OrderMapper");
    let rm_cols = &m_meta["result_maps"]["BaseResultMap"]["column_props"];
    assert_eq!(rm_cols["amount_cents"], "amountCents");
    assert_eq!(rm_cols["status"], "status");
    assert_eq!(rm_cols["id"], "id", "inherited from Common.AuditBaseMap");
    assert_eq!(rm_cols["audit_user"], "auditUser");
    assert!(
        rm_cols.get("buyer_nick").is_none(),
        "nested <association> result must not leak into parent resultMap column_props"
    );
    assert!(has_edge(
        &xml_edges,
        "iface:OrderMapper",
        EdgeRelation::BindsXml,
        "mapper_xml:acme.OrderMapper"
    ));
    assert!(has_edge(
        &xml_edges,
        "mapper_xml:acme.OrderMapper",
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));
    assert!(has_edge(
        &xml_edges,
        "mapper_xml:acme.OrderMapper",
        EdgeRelation::ReadsTable,
        "table:order_audit"
    ));
    assert!(has_edge(
        &xml_edges,
        "mapper_xml:acme.OrderMapper",
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    // 3. method_tables keyed by BOTH FQCN and simple mapper name
    for key in ["acme.OrderMapper", "OrderMapper"] {
        let (r, w) = summary
            .method_tables
            .get(&(key.into(), "findById".into()))
            .unwrap_or_else(|| panic!("missing findById for {key}"));
        assert!(r.contains("trade_order"));
        assert!(w.is_empty());

        let (_, w_up) = summary
            .method_tables
            .get(&(key.into(), "updateStatus".into()))
            .unwrap_or_else(|| panic!("missing updateStatus for {key}"));
        assert!(w_up.contains("trade_order"));

        let (_, w_ins) = summary
            .method_tables
            .get(&(key.into(), "batchInsert".into()))
            .unwrap_or_else(|| panic!("missing batchInsert for {key}"));
        assert!(w_ins.contains("trade_order"));

        let (r_aud, _) = summary
            .method_tables
            .get(&(key.into(), "countWithAudit".into()))
            .unwrap_or_else(|| panic!("missing countWithAudit for {key}"));
        assert!(r_aud.contains("trade_order"));
        assert!(r_aud.contains("order_audit"));
    }

    // 4. Natural-version-ordered SQL DDL replay + *.down.sql skip
    let (sql_nodes, _) = collect_all(&summary.sql_units);
    assert!(
        !sql_nodes.iter().any(|n| n.file.ends_with(".down.sql")),
        "*.down.sql must be skipped"
    );
    let tbl_node = find_node(&sql_nodes, "table:trade_order");
    assert_eq!(tbl_node.kind, NodeKind::Table);
    assert_eq!(tbl_node.role, NodeRole::DbTable);
    assert_eq!(tbl_node.provenance, Provenance::SqlAst);
    assert_eq!(tbl_node.file, "mall:db/migration/V10__alter_order.sql");
    let t_meta = parse_meta(&tbl_node.meta_json);
    let cols: BTreeSet<&str> = t_meta["columns"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(cols.contains("id"));
    assert!(cols.contains("status"));
    assert!(cols.contains("risk_flag"));
    assert!(cols.contains("memo"));
    assert!(cols.contains("total_cents"));
    assert!(!cols.contains("legacy_code"));
    assert!(!cols.contains("note"));
    assert!(!cols.contains("amount_cents"));
    assert!(!cols.contains("down_only_col"));
    assert_eq!(t_meta["column_types"]["total_cents"], "BIGINT");
    assert_eq!(t_meta["column_types"]["risk_flag"], "VARCHAR(16)");
    let dropped: BTreeSet<&str> = t_meta["dropped_columns"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(dropped.contains("legacy_code"));
    assert!(dropped.contains("note"));
    assert!(dropped.contains("amount_cents"));
    let src_files: Vec<&str> = t_meta["source_files"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert_eq!(
        src_files,
        vec![
            "mall:db/migration/V1__init.sql",
            "mall:db/migration/V2__add_risk_flag.sql",
            "mall:db/migration/V10__alter_order.sql",
        ]
    );
}

#[test]
fn test_mybatis_spring_store_integration_roundtrip() {
    let ctx = RepoContext::new("mall", Path::new("."));
    let java_files = vec![
        (
            "src/main/java/acme/OrderRecord.java".into(),
            r#"package acme;
public class OrderRecord {
    private Long id;
    private Long amountCents;
    private String status;
}
class OrderRecordHelper {
    private String tag;
}
"#
            .into(),
        ),
        (
            "src/main/java/acme/OrderMapper.java".into(),
            r#"package acme;
import org.apache.ibatis.annotations.Mapper;
@Mapper
public interface OrderMapper {
    OrderRecord findById(Long id);
    int markPaid(Long id, String status);
}
"#
            .into(),
        ),
        (
            "src/main/java/acme/TradeOrderService.java".into(),
            r#"package acme;
import org.springframework.stereotype.Service;
@Service
public class TradeOrderService {
    private final OrderMapper orderMapper;
    public TradeOrderService(OrderMapper orderMapper) {
        this.orderMapper = orderMapper;
    }
    public void pay(Long id) {
        orderMapper.markPaid(id, "PAID");
    }
}
"#
            .into(),
        ),
    ];
    let xml_files = vec![(
        "src/main/resources/mapper/OrderMapper.xml".into(),
        r#"<mapper namespace="acme.OrderMapper">
  <resultMap id="BaseResultMap" type="acme.OrderRecord">
    <id column="id" property="id"/>
    <result column="amount_cents" property="amountCents"/>
  </resultMap>
  <select id="findById" resultMap="BaseResultMap">
    SELECT id, amount_cents FROM trade_order WHERE id = #{id}
  </select>
  <update id="markPaid">
    UPDATE trade_order SET status = #{status} WHERE id = #{id}
  </update>
</mapper>"#
            .into(),
    )];
    let sql_files = vec![
        (
            "db/migration/002_init.sql".into(),
            "CREATE TABLE trade_order (id BIGINT PRIMARY KEY, amount_cents BIGINT, status VARCHAR(16));".into(),
        ),
        (
            "db/migration/010_add_memo.sql".into(),
            "ALTER TABLE trade_order ADD COLUMN memo TEXT;".into(),
        ),
    ];

    let (jvm_units, mut jvm_models) = extract_models(&ctx, &java_files);
    let mb = extract_mybatis_and_sql_workspace(&ctx, &xml_files, &sql_files, &mut jvm_models)
        .expect("mybatis");
    let gateway = GatewayRewriteChain::default();
    let spring_units =
        extract_jvm_spring_workspace(&ctx, &java_files, &jvm_models, &gateway, &mb.method_tables)
            .expect("spring");

    let mut unit_map: BTreeMap<String, ExtractedUnit> = jvm_units.into_iter().collect();
    mb.merge_promoted_entities_into_units(&mut unit_map);
    let mut store = Store::open_in_memory().expect("store");
    let mut batch: Vec<(String, FileDigest, ExtractedUnit)> = Vec::new();
    for (f, u) in unit_map
        .into_iter()
        .chain(mb.xml_units)
        .chain(mb.sql_units)
        .chain(spring_units)
    {
        batch.push((f.clone(), dummy_digest(&f), u));
    }
    store.sync_incremental(&batch, &[]).expect("sync");

    let file_exists: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = 'file:mall:src/main/java/acme/OrderRecord.java'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(file_exists, 1, "merge must preserve file:<qfile> node");

    let sibling_exists: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM nodes WHERE node_id = 'type:OrderRecordHelper'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(sibling_exists, 1, "merge must preserve sibling types");

    let (role, meta_str): (String, String) = store
        .conn()
        .query_row(
            "SELECT role, meta_json FROM nodes WHERE node_id = 'type:OrderRecord'",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .expect("OrderRecord persisted");
    assert_eq!(role, "entity");
    let meta = parse_meta(&meta_str);
    assert_eq!(meta["table_name"], "trade_order");
    assert_eq!(meta["promoted_from_result_map"], true);

    let binds: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM edges WHERE src_id = 'iface:OrderMapper' AND dst_id = 'mapper_xml:acme.OrderMapper' AND relation = 'BINDS_XML'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(binds, 1);

    let svc_writes: i64 = store
        .conn()
        .query_row(
            "SELECT COUNT(*) FROM edges e JOIN nodes n ON n.node_id = e.src_id WHERE n.name = 'TradeOrderService.pay' AND e.dst_id = 'table:trade_order' AND e.relation = 'WRITES_TABLE'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(svc_writes, 1);

    let tbl_file: String = store
        .conn()
        .query_row(
            "SELECT file FROM nodes WHERE node_id = 'table:trade_order'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(tbl_file, "mall:db/migration/010_add_memo.sql");
}

#[test]
fn test_mybatis_xml_hostile_cdata_cycles_comments_and_collisions() {
    let ctx = RepoContext::new("svc", Path::new("."));
    let java_files = vec![(
        "src/main/java/acme/OrderDTO.java".into(),
        "package acme;\npublic class OrderDTO { private Long id; }\n".into(),
    )];
    let (_, mut models) = extract_models(&ctx, &java_files);

    let xml_files = vec![
        (
            "bad.xml".into(),
            "<mapper namespace=\"x\"><select id=\"a\">".into(),
        ),
        (
            "mapper/AlphaMapper.xml".into(),
            r#"<mapper namespace="com.alpha.ItemMapper">
  <sql id="FragA">id, <include refid="FragB"/></sql>
  <sql id="FragB">name, <include refid="FragA"/></sql>
  <resultMap id="LoopA" type="acme.OrderDTO" extends="LoopB">
    <result column="id" property="id"/>
  </resultMap>
  <resultMap id="LoopB" type="acme.OrderDTO" extends="LoopA">
    <result column="name" property="name"/>
  </resultMap>
  <select id="save">SELECT <include refid="FragA"/> FROM alpha_item</select>
  <insert id="insertWithKey">
    <selectKey keyProperty="id" resultType="long" order="BEFORE">
      SELECT id FROM seq_table
    </selectKey>
    INSERT INTO alpha_item (name) VALUES (#{name})
  </insert>
  <select id="pickBranch">
    SELECT id FROM
    <choose>
      <when test="archive">alpha_archive</when>
      <otherwise>alpha_live</otherwise>
    </choose>
    WHERE id = #{id}
  </select>
</mapper>"#
                .into(),
        ),
        (
            "mapper/BetaMapper.xml".into(),
            r#"<mapper namespace="com.beta.ItemMapper">
  <update id="save">UPDATE beta_item SET name = #{name} WHERE id = #{id}</update>
</mapper>"#
                .into(),
        ),
    ];

    let sql_files = vec![
        (
            "sql/01_create.sql".into(),
            "CREATE TABLE temp_audit (id INT); CREATE TABLE kept_tbl (id INT);".into(),
        ),
        (
            "sql/02_drop.sql".into(),
            "DROP TABLE IF EXISTS temp_audit;".into(),
        ),
    ];

    let summary = extract_mybatis_and_sql_workspace(&ctx, &xml_files, &sql_files, &mut models)
        .expect("must survive hostile inputs");

    // DTO suffix not promoted
    assert_eq!(models[0].table_name, None);
    assert!(summary.promoted_entity_units.is_empty());

    // FQCN keys separated; simple-name key merged
    let (ar, aw) = &summary.method_tables[&("com.alpha.ItemMapper".into(), "save".into())];
    assert!(ar.contains("alpha_item") && aw.is_empty());
    let (br, bw) = &summary.method_tables[&("com.beta.ItemMapper".into(), "save".into())];
    assert!(br.is_empty() && bw.contains("beta_item"));
    let (mr, mw) = &summary.method_tables[&("ItemMapper".into(), "save".into())];
    assert!(mr.contains("alpha_item") && mw.contains("beta_item"));

    // selectKey table captured without breaking INSERT
    let (kr, kw) = &summary.method_tables[&("com.alpha.ItemMapper".into(), "insertWithKey".into())];
    assert!(kr.contains("seq_table"));
    assert!(kw.contains("alpha_item"));

    // choose alternate branch table captured
    let (pr, _) = &summary.method_tables[&("com.alpha.ItemMapper".into(), "pickBranch".into())];
    assert!(pr.contains("alpha_archive"));
    assert!(pr.contains("alpha_live"));

    // Dropped table excluded while its SQL file node remains
    let (sql_nodes, _) = collect_all(&summary.sql_units);
    assert!(!sql_nodes.iter().any(|n| n.node_id == "table:temp_audit"));
    assert!(sql_nodes.iter().any(|n| n.node_id == "table:kept_tbl"));
    assert!(sql_nodes
        .iter()
        .any(|n| n.node_id == "file:svc:sql/02_drop.sql"));
}

#[test]
fn test_mybatis_promoted_pojo_preserves_wire_filters_and_jackson_conflicts() {
    let ctx = RepoContext::new("mall", Path::new("."));
    let java_files = vec![(
        "src/main/java/acme/InvoiceRecord.java".into(),
        r#"package acme;
import com.fasterxml.jackson.annotation.JsonFormat;
import com.fasterxml.jackson.annotation.JsonIgnore;
import com.fasterxml.jackson.databind.annotation.JsonDeserialize;
import java.time.LocalDateTime;

public class InvoiceRecord {
    private static final long serialVersionUID = 1L;
    private Long id;
    @JsonIgnore
    private String secret;
    @JsonFormat(pattern = "yyyy-MM-dd HH:mm:ss")
    @JsonDeserialize(using = CustomDeser.class)
    private LocalDateTime issuedAt;
}
"#
        .into(),
    )];
    let xml_files = vec![(
        "src/main/resources/mapper/InvoiceMapper.xml".into(),
        r#"<mapper namespace="acme.InvoiceMapper">
  <resultMap id="BaseResultMap" type="acme.InvoiceRecord">
    <id column="id" property="id"/>
    <result column="issued_at" property="issuedAt"/>
  </resultMap>
  <select id="findById" resultMap="BaseResultMap">
    SELECT id, issued_at FROM invoice WHERE id = #{id}
  </select>
</mapper>"#
            .into(),
    )];

    let (jvm_units, mut jvm_models) = extract_models(&ctx, &java_files);
    let orig_node = jvm_units[0]
        .1
        .nodes
        .iter()
        .find(|n| n.node_id == "type:InvoiceRecord")
        .expect("orig InvoiceRecord");
    let orig_meta = parse_meta(&orig_node.meta_json);

    let mb =
        extract_mybatis_and_sql_workspace(&ctx, &xml_files, &[], &mut jvm_models).expect("mybatis");
    let (prom_nodes, _) = collect_all(&mb.promoted_entity_units);
    let prom_node = find_node(&prom_nodes, "type:InvoiceRecord");
    assert_eq!(prom_node.role, NodeRole::Entity);
    let prom_meta = parse_meta(&prom_node.meta_json);

    let fields: BTreeSet<&str> = prom_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(!fields.contains("serialVersionUID"));
    assert!(!fields.contains("secret"));
    assert!(fields.contains("id"));
    assert!(fields.contains("issuedAt"));

    let js_risks: BTreeSet<&str> = prom_meta["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .collect();
    assert!(!js_risks.contains("serialVersionUID"));

    let conflicts = prom_meta["jackson_format_conflicts"].as_array().unwrap();
    assert_eq!(conflicts.len(), 1);
    assert_eq!(conflicts[0]["field"], "issuedAt");
    assert_eq!(conflicts[0]["deserializer"], "CustomDeser");

    // Byte-for-byte parity with original jvm_model metadata plus table_name & promotion flag
    let mut expected = orig_meta;
    expected["table_name"] = serde_json::json!("invoice");
    expected["promoted_from_result_map"] = serde_json::json!(true);
    assert_eq!(prom_meta, expected);
}
