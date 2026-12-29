use std::fs;
use std::path::Path;

use cotouch_core::extractors::{
    discover_rust_crate_roots, ingest_rust_sqlx_and_passive_contracts, LanguageExtractor,
    RepoContext, RustTauriExtractor,
};
use cotouch_core::schema::{Confidence, EdgeRelation, NodeKind, NodeRole, Provenance};
use cotouch_core::{FileDigest, Store};
use serde_json::Value;

fn write_fixture(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create fixture parent dir");
    }
    fs::write(full, content).expect("write fixture file");
}

#[test]
fn test_tauri_and_missing_cargo_lock_fallback_and_sqlx_drift() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let root = tmp.path();

    // 1. 2-crate Rust workspace WITHOUT Cargo.lock -> must fall back cleanly to Cargo.toml [workspace] members
    write_fixture(
        root,
        "Cargo.toml",
        r#"# Workspace manifest without Cargo.lock
[workspace]
resolver = "2"
members = [
    "crates/*",
    "src-tauri",
]
exclude = [
    "crates/excluded-bench",
]
"#,
    );
    write_fixture(
        root,
        "crates/domain/Cargo.toml",
        "[package]\nname = \"domain\"\nversion = \"0.1.0\"\nedition = \"2021\"\n[dependencies]\nbroken_ws_inherit_probe = { workspace = true }\n",
    );
    write_fixture(
        root,
        "crates/domain/src/lib.rs",
        "pub struct OrderId(pub i64);\n",
    );
    write_fixture(
        root,
        "crates/excluded-bench/Cargo.toml",
        "[package]\nname = \"excluded-bench\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
    );
    write_fixture(
        root,
        "src-tauri/Cargo.toml",
        "[package]\nname = \"app-tauri\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
    );

    assert!(
        !root.join("Cargo.lock").exists(),
        "fixture must NOT have Cargo.lock"
    );
    if let Ok(meta_out) = std::process::Command::new("cargo")
        .args([
            "metadata",
            "--offline",
            "--no-deps",
            "--format-version",
            "1",
            "--manifest-path",
        ])
        .arg(root.join("Cargo.toml"))
        .current_dir(root)
        .output()
    {
        assert!(
            !meta_out.status.success(),
            "cargo metadata --offline --no-deps MUST fail on uninherited workspace dep so parse_cargo_toml_fallback is genuinely exercised"
        );
    }

    let crate_roots = discover_rust_crate_roots(root);
    let rel_names: Vec<String> = crate_roots
        .iter()
        .map(|p| p.file_name().unwrap().to_string_lossy().into_owned())
        .collect();
    assert_eq!(
        rel_names,
        vec!["domain".to_string(), "src-tauri".to_string()],
        "discover_rust_crate_roots must resolve glob + explicit members and honor exclude without Cargo.lock"
    );

    // 2 & 3. Tauri commands: camelCase default vs rename_all = "snake_case", runtime arg stripping, and i64 precision risk
    let tauri_rs = r#"use serde::{Deserialize, Serialize};

pub struct App;

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct OrderResp {
    pub order_id: String,
    pub final_cents: i64,
}

#[tauri::command]
pub async fn submit_order(
    state: tauri::State<'_, App>,
    app: tauri::AppHandle,
    user_id: String,
    total_cents: i64,
) -> Result<OrderResp, String> {
    let _ = (&state, &app, &user_id, total_cents);
    todo!()
}

#[tauri::command(async, rename_all = "snake_case")]
pub fn cancel_order(
    win: tauri::Window,
    webview: &tauri::WebviewWindow,
    headers: tauri::http::HeaderMap,
    order_id: String,
) -> Result<(), String> {
    let _ = (&win, webview, headers, order_id);
    Ok(())
}
"#;
    write_fixture(root, "src-tauri/src/commands.rs", tauri_rs);

    let ctx = RepoContext::new("", root);
    let extractor = RustTauriExtractor::new();
    assert!(extractor.supports("src-tauri/src/commands.rs"));
    let cmd_unit = extractor
        .extract(&ctx, "src-tauri/src/commands.rs", tauri_rs)
        .expect("extract tauri commands");

    let submit_node = cmd_unit
        .nodes
        .iter()
        .find(|n| n.node_id == "tauri_cmd:submit_order")
        .expect("tauri_cmd:submit_order must exist");
    assert_eq!(submit_node.kind, NodeKind::TauriCmd);
    assert_eq!(submit_node.role, NodeRole::Controller);
    assert_eq!(submit_node.provenance, Provenance::Syn);
    assert_eq!(submit_node.confidence, Confidence::Exact);
    let submit_meta: Value = serde_json::from_str(&submit_node.meta_json).expect("valid meta_json");
    assert_eq!(
        submit_meta["expected_args"],
        serde_json::json!(["totalCents", "userId"]),
        "injected State/AppHandle must be stripped and remaining args camelCased & sorted"
    );
    assert_eq!(
        submit_meta["js_precision_risks"],
        serde_json::json!(["totalCents"])
    );
    assert_eq!(submit_meta["precision_code"], "JS_PRECISION_LOSS_RISK");

    assert!(
        cmd_unit.edges.iter().any(|e| {
            e.src_id == "tauri_cmd:submit_order"
                && e.dst_id == "type:OrderResp"
                && e.relation == EdgeRelation::ReturnsType
        }),
        "Result<OrderResp, String> must unwrap Ok type to ReturnsType -> type:OrderResp"
    );

    let cancel_node = cmd_unit
        .nodes
        .iter()
        .find(|n| n.node_id == "tauri_cmd:cancel_order")
        .expect("tauri_cmd:cancel_order must exist");
    let cancel_meta: Value = serde_json::from_str(&cancel_node.meta_json).expect("valid meta_json");
    assert_eq!(
        cancel_meta["expected_args"],
        serde_json::json!(["order_id"]),
        "rename_all = snake_case must preserve order_id and strip Window/WebviewWindow/HeaderMap"
    );
    assert_eq!(cancel_meta["js_precision_risks"], serde_json::json!([]));

    // 4. SQLx migrations replay + .sqlx/query-1.json column drift detection
    write_fixture(
        root,
        "migrations/001.sql",
        r#"CREATE TABLE orders (
    id BIGINT PRIMARY KEY,
    user_id TEXT NOT NULL,
    total_cents BIGINT NOT NULL,
    legacy_discount INTEGER DEFAULT 0
);
"#,
    );
    // Reversible .down.sql must NOT wipe out forward table state
    write_fixture(root, "migrations/001.down.sql", "DROP TABLE orders;\n");
    write_fixture(
        root,
        "migrations/002_drop.sql",
        "ALTER TABLE orders DROP COLUMN legacy_discount;\n",
    );
    write_fixture(
        root,
        ".sqlx/query-1.json",
        r#"{
  "db_name": "PostgreSQL",
  "query": "SELECT id, user_id, legacy_discount, COUNT(*) AS summary_cnt FROM orders WHERE id = $1 GROUP BY id, user_id, legacy_discount ORDER BY summary_cnt",
  "hash": "a1b2c3d4"
}"#,
    );

    let passive_unit =
        ingest_rust_sqlx_and_passive_contracts(&ctx).expect("ingest sqlx and migrations");

    let orders_tbl = passive_unit
        .nodes
        .iter()
        .find(|n| n.node_id == "table:orders")
        .expect("table:orders node must be emitted from migrations");
    assert_eq!(orders_tbl.kind, NodeKind::Table);
    assert_eq!(orders_tbl.role, NodeRole::DbTable);
    assert_eq!(orders_tbl.provenance, Provenance::SqlAst);
    let tbl_meta: Value = serde_json::from_str(&orders_tbl.meta_json).unwrap();
    assert_eq!(
        tbl_meta["columns"],
        serde_json::json!(["id", "total_cents", "user_id"])
    );
    assert_eq!(
        tbl_meta["dropped_columns"],
        serde_json::json!(["legacy_discount"])
    );

    let sqlx_node = passive_unit
        .nodes
        .iter()
        .find(|n| n.provenance == Provenance::Sqlx && n.kind == NodeKind::MacroCall)
        .expect(".sqlx/query-1.json MacroCall node must exist");
    assert_eq!(sqlx_node.role, NodeRole::Repository);
    let sqlx_meta: Value = serde_json::from_str(&sqlx_node.meta_json).unwrap();
    let drifts = sqlx_meta["sqlx_schema_drift"]
        .as_array()
        .expect("sqlx_schema_drift array");
    assert_eq!(
        drifts.len(),
        1,
        "only legacy_discount should be flagged (projection alias summary_cnt must NOT be flagged): {drifts:?}"
    );
    assert_eq!(drifts[0]["code"], "SQLX_SCHEMA_DRIFT");
    assert_eq!(drifts[0]["table"], "orders");
    assert_eq!(drifts[0]["missing_column"], "legacy_discount");
    assert_eq!(drifts[0]["query_file"], ".sqlx/query-1.json");

    assert!(passive_unit.edges.iter().any(|e| {
        e.src_id == sqlx_node.node_id
            && e.dst_id == "table:orders"
            && e.relation == EdgeRelation::ReadsTable
    }));
}

#[test]
fn test_root_only_workspace_escape_and_prune_always_rejection() {
    let outer = tempfile::tempdir().expect("outer tempdir");
    write_fixture(
        outer.path(),
        "outside-secret/Cargo.toml",
        "[package]\nname = \"outside-secret\"\nversion = \"0.1.0\"\n",
    );
    write_fixture(
        outer.path(),
        "outside-secret/migrations/001.sql",
        "CREATE TABLE leaked_secret (id INT);\n",
    );

    let root = outer.path().join("app-repo");
    fs::create_dir_all(&root).unwrap();
    write_fixture(
        &root,
        "Cargo.toml",
        r#"[package]
name = "root-pkg"
version = "0.1.0"
edition = "2021"

[workspace]
members = [
    "crates/valid-core",
    "../outside-secret",
    "target/cached-pkg",
    "node_modules/vendor-pkg",
]
"#,
    );
    write_fixture(&root, "src/lib.rs", "pub fn ok() {}\n");
    write_fixture(
        &root,
        "crates/valid-core/Cargo.toml",
        "[package]\nname = \"valid-core\"\nversion = \"0.1.0\"\n",
    );
    write_fixture(
        &root,
        "target/cached-pkg/Cargo.toml",
        "[package]\nname = \"cached-pkg\"\nversion = \"0.1.0\"\n",
    );
    write_fixture(
        &root,
        "target/migrations/001.sql",
        "CREATE TABLE target_garbage (id INT);\n",
    );
    write_fixture(
        &root,
        "node_modules/vendor-pkg/Cargo.toml",
        "[package]\nname = \"vendor-pkg\"\nversion = \"0.1.0\"\n",
    );
    write_fixture(
        &root,
        ".git/migrations/001.sql",
        "CREATE TABLE git_internal (id INT);\n",
    );
    write_fixture(
        &root,
        ".hidden-cache/openapi.yaml",
        "openapi: '3.0.0'\npaths:\n  /leaked:\n    get:\n      responses:\n        '200':\n          description: ok\n",
    );

    let roots = discover_rust_crate_roots(&root);
    assert_eq!(
        roots.len(),
        2,
        "must include ONLY root-pkg and crates/valid-core, rejecting ../outside-secret, target/*, and node_modules/*: {roots:?}"
    );
    assert!(roots
        .iter()
        .all(|p| !p.to_string_lossy().contains("outside-secret")));
    assert!(roots
        .iter()
        .all(|p| !p.to_string_lossy().contains("cached-pkg")));

    let ctx = RepoContext::new("backend", &root);
    let unit = ingest_rust_sqlx_and_passive_contracts(&ctx).unwrap();
    assert!(
        unit.nodes.is_empty(),
        "must not ingest anything from ../outside-secret, target/, .git/, or .hidden-cache/: {:?}",
        unit.nodes
    );
}

#[test]
fn test_serde_dto_rename_all_field_rename_skip_and_i64_precision_exemption() {
    let tmp = tempfile::tempdir().unwrap();
    let src = r#"use serde::{Deserialize, Serialize};
use tauri::command;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CreateOrderReq {
    pub buyer_name: String,
    #[serde(rename = "total_amount_cents")]
    pub raw_total: i64,
    pub optional_quota: Option<u64>,
    pub batch_ids: Vec<i128>,
    #[serde(serialize_with = "crate::serde_str::as_str")]
    pub stringified_snowflake: u64,
    #[serde(with = "crate::serde_str::i64_str")]
    pub stringified_balance: i64,
    #[serde(skip)]
    pub internal_nonce: u64,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum OrderLifecycle {
    PendingApproval,
    PaidInFull,
    #[serde(rename = "VOIDED_MANUAL")]
    Cancelled,
    #[serde(skip)]
    InternalDebugOnly,
}

#[command]
pub fn preview_order(
    channel: tauri::ipc::Channel<String>,
    raw_req: tauri::ipc::Request<'_>,
    payload_dto: CreateOrderReq,
    batch_limits: Option<Vec<u64>>,
) -> OrderLifecycle {
    let _ = (channel, raw_req, payload_dto, batch_limits);
    OrderLifecycle::PendingApproval
}
"#;

    let ctx = RepoContext::new("desktop", tmp.path());
    let unit = RustTauriExtractor::default()
        .extract(&ctx, "src/dto.rs", src)
        .expect("extract serde DTOs");

    let dto = unit
        .nodes
        .iter()
        .find(|n| n.node_id == "type:CreateOrderReq")
        .expect("type:CreateOrderReq");
    assert_eq!(dto.kind, NodeKind::TypeContract);
    assert_eq!(dto.role, NodeRole::Dto);
    assert_eq!(dto.file, "desktop:src/dto.rs");
    let dto_meta: Value = serde_json::from_str(&dto.meta_json).unwrap();
    assert_eq!(
        dto_meta["fields"],
        serde_json::json!([
            "batchIds",
            "buyerName",
            "optionalQuota",
            "stringifiedBalance",
            "stringifiedSnowflake",
            "total_amount_cents"
        ])
    );
    assert_eq!(
        dto_meta["js_precision_risks"],
        serde_json::json!(["batchIds", "optionalQuota", "total_amount_cents"]),
        "serialize_with, with, and skip fields must NOT be flagged in js_precision_risks"
    );

    let enm = unit
        .nodes
        .iter()
        .find(|n| n.node_id == "enum:OrderLifecycle")
        .expect("enum:OrderLifecycle");
    assert_eq!(enm.kind, NodeKind::EnumType);
    assert_eq!(enm.role, NodeRole::EnumDef);
    let enm_meta: Value = serde_json::from_str(&enm.meta_json).unwrap();
    assert_eq!(
        enm_meta["variants"],
        serde_json::json!(["PAID_IN_FULL", "PENDING_APPROVAL", "VOIDED_MANUAL"])
    );

    let cmd = unit
        .nodes
        .iter()
        .find(|n| n.node_id == "tauri_cmd:preview_order")
        .expect("bare #[command] with use tauri::command in scope must be detected");
    let cmd_meta: Value = serde_json::from_str(&cmd.meta_json).unwrap();
    assert_eq!(
        cmd_meta["expected_args"],
        serde_json::json!(["batchLimits", "payloadDto"])
    );
    assert_eq!(
        cmd_meta["js_precision_risks"],
        serde_json::json!(["batchLimits"])
    );
    assert!(unit.edges.iter().any(|e| {
        e.src_id == "tauri_cmd:preview_order"
            && e.dst_id == "type:CreateOrderReq"
            && e.relation == EdgeRelation::AcceptsType
    }));
    assert!(unit.edges.iter().any(|e| {
        e.src_id == "tauri_cmd:preview_order"
            && e.dst_id == "enum:OrderLifecycle"
            && e.relation == EdgeRelation::ReturnsType
    }));
}

#[test]
fn test_axum_nested_routes_actix_scope_and_inline_sqlx_table_edges() {
    let tmp = tempfile::tempdir().unwrap();
    // Hostile inputs included: >300-char multiline expression, raw SQL string with ';' and ')' inside literal, UTF-8 Chinese
    let padding_comment = "x".repeat(320);
    let src = format!(
        r##"use axum::{{extract::{{Json, Path, Query}}, routing::{{delete, get, post, put}}, Router}};
use actix_web::{{post, route, web, HttpResponse}};
use serde::{{Deserialize, Serialize}};

#[derive(Deserialize)]
pub struct OrderFilter {{ pub keyword: String }}
#[derive(Deserialize)]
pub struct CreateOrderBody {{ pub item_title: String }}
#[derive(Serialize)]
pub struct OrderView {{ pub id: i64, pub note: String }}
#[derive(Deserialize)]
pub struct CheckoutPayload {{ pub coupon_name: String }}
#[derive(Serialize)]
pub struct CheckoutReceipt {{ pub receipt_no: String }}

pub fn build_app() -> Router {{
    let orders_sub = Router::new()
        .route("/", get(list_orders).post(create_order))
        .route("/:order_id", delete(remove_order));

    Router::new()
        .nest("/api/orders", orders_sub)
        .layer(/* {padding_comment} */ tower_layer())
        .route("/api/users/{{user_id}}/profile", put(save_profile))
}}

fn tower_layer() -> () {{ () }}

async fn list_orders(Query(_f): Query<OrderFilter>) -> Json<Vec<OrderView>> {{
    let _rows = sqlx::query_as!(
        OrderView,
        r#"SELECT o.id, o.note FROM orders o JOIN order_tags t ON t.order_id = o.id WHERE o.note != '优惠券); --'"#
    );
    Json(vec![])
}}

async fn create_order(Json(_body): Json<CreateOrderBody>) -> Result<(axum::http::StatusCode, Json<OrderView>), String> {{
    let _ = sqlx::query!("INSERT INTO orders (note) VALUES ($1)", "订单优惠券;)");
    Ok((axum::http::StatusCode::CREATED, Json(OrderView {{ id: 1, note: ')'.to_string() }})))
}}

async fn remove_order(Path(_id): Path<i64>) -> axum::http::StatusCode {{
    let _ = sqlx::query("DELETE FROM orders WHERE id = $1");
    axum::http::StatusCode::NO_CONTENT
}}

async fn save_profile(Path(_uid): Path<String>, Json(_b): Json<CreateOrderBody>) -> &'static str {{
    let _ = sqlx::query_scalar::<_, i64>("UPDATE user_profiles SET updated_at = NOW() WHERE uid = $1 RETURNING 1");
    "ok"
}}

#[post("/checkout")]
pub async fn do_checkout(body: web::Json<CheckoutPayload>) -> actix_web::Result<web::Json<CheckoutReceipt>> {{
    let _ = body;
    todo!()
}}

#[route("/ping", method = "GET")]
pub async fn ping_health() -> HttpResponse {{
    todo!()
}}

pub fn configure_actix(cfg: &mut web::ServiceConfig) {{
    cfg.service(web::scope("/v1/shop").service(do_checkout));
}}

pub struct OrderRepo;
impl OrderRepo {{
    pub async fn archive_old(&self) {{
        let _ = sqlx::query!("UPDATE archived_orders SET archived = true");
    }}
}}
"##
    );

    let ctx = RepoContext::new("", tmp.path());
    let unit = RustTauriExtractor::new()
        .extract(&ctx, "src/routes.rs", &src)
        .expect("extract axum + actix + inline sqlx");

    let endpoint_ids: Vec<&str> = unit
        .nodes
        .iter()
        .filter(|n| n.kind == NodeKind::Endpoint)
        .map(|n| n.node_id.as_str())
        .collect();

    assert!(
        endpoint_ids.contains(&"api:GET:/api/orders"),
        "got: {endpoint_ids:?}"
    );
    assert!(
        endpoint_ids.contains(&"api:POST:/api/orders"),
        "got: {endpoint_ids:?}"
    );
    assert!(
        endpoint_ids.contains(&"api:DELETE:/api/orders/{}"),
        "got: {endpoint_ids:?}"
    );
    assert!(
        endpoint_ids.contains(&"api:PUT:/api/users/{}/profile"),
        "got: {endpoint_ids:?}"
    );
    assert!(
        endpoint_ids.contains(&"api:POST:/v1/shop/checkout"),
        "got: {endpoint_ids:?}"
    );
    assert!(
        endpoint_ids.contains(&"api:GET:/ping"),
        "got: {endpoint_ids:?}"
    );
    assert!(
        !endpoint_ids.contains(&"api:DELETE:/{}"),
        "nested sub-router routes must not leak unprefixed root route: {endpoint_ids:?}"
    );

    // DTO edges
    let has_edge = |src_id: &str, dst_id: &str, rel: EdgeRelation| {
        unit.edges
            .iter()
            .any(|e| e.src_id == src_id && e.dst_id == dst_id && e.relation == rel)
    };
    assert!(has_edge(
        "api:GET:/api/orders",
        "type:OrderFilter",
        EdgeRelation::AcceptsType
    ));
    assert!(has_edge(
        "api:GET:/api/orders",
        "type:OrderView",
        EdgeRelation::ReturnsType
    ));
    assert!(has_edge(
        "api:POST:/api/orders",
        "type:CreateOrderBody",
        EdgeRelation::AcceptsType
    ));
    assert!(has_edge(
        "api:POST:/api/orders",
        "type:OrderView",
        EdgeRelation::ReturnsType
    ));
    assert!(has_edge(
        "api:POST:/v1/shop/checkout",
        "type:CheckoutPayload",
        EdgeRelation::AcceptsType
    ));
    assert!(has_edge(
        "api:POST:/v1/shop/checkout",
        "type:CheckoutReceipt",
        EdgeRelation::ReturnsType
    ));
    // Primitive Path<i64> must NOT emit AcceptsType -> type:i64
    assert!(!has_edge(
        "api:DELETE:/api/orders/{}",
        "type:i64",
        EdgeRelation::AcceptsType
    ));

    // Inline SQLx table edges
    assert!(has_edge(
        "api:GET:/api/orders",
        "table:orders",
        EdgeRelation::ReadsTable
    ));
    assert!(has_edge(
        "api:GET:/api/orders",
        "table:order_tags",
        EdgeRelation::ReadsTable
    ));
    assert!(has_edge(
        "api:POST:/api/orders",
        "table:orders",
        EdgeRelation::WritesTable
    ));
    assert!(has_edge(
        "api:DELETE:/api/orders/{}",
        "table:orders",
        EdgeRelation::WritesTable
    ));
    assert!(has_edge(
        "api:PUT:/api/users/{}/profile",
        "table:user_profiles",
        EdgeRelation::WritesTable
    ));
    assert!(has_edge(
        "file:src/routes.rs",
        "table:archived_orders",
        EdgeRelation::WritesTable
    ));
}

#[test]
fn test_passive_openapi_yaml_json_proto_tests_blindspot_and_store_sync() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();

    write_fixture(
        root,
        "contracts/swagger.json",
        r##"{"swagger":"2.0","basePath":"/legacy","paths":{"/invoices/{id}":{"get":{"responses":{"200":{"schema":{"$ref":"#/definitions/InvoiceDto"}}}}}},"definitions":{"InvoiceDto":{"type":"object","properties":{"invoiceId":{"type":"string"},"totalCents":{"type":"integer","format":"int64"}}}}}"##,
    );

    write_fixture(
        root,
        "contracts/openapi.yaml",
        r#"openapi: "3.0.3"
info:
  title: Payment Service
  version: "1.0.0"
paths:
  /api/v2/payments/{paymentId}:
    post:
      operationId: capturePayment
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: '#/components/schemas/CaptureReq'
      responses:
        '200':
          description: captured
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/CaptureResp'
components:
  schemas:
    CaptureReq:
      type: object
      required: [amountCents]
      properties:
        amountCents:
          type: integer
          format: int64
        currency:
          type: string
    CaptureResp:
      type: object
      properties:
        receiptId:
          type: string
        status:
          $ref: '#/components/schemas/CaptureState'
    CaptureState:
      type: string
      enum: [CAPTURED, FAILED]
"#,
    );

    write_fixture(
        root,
        "proto/billing.proto",
        r#"syntax = "proto3";
package billing.v1;

// Line comment with http://example.com/not-a-comment
/* Block comment with rpc FakeRpc (Fake) returns (Fake); */
service BillingService {
  rpc ChargeOrder (ChargeReq) returns (ChargeResp);
}

message ChargeReq {
  string order_id = 1;
  int64 amount_cents = 2;
}

message ChargeResp {
  bool accepted = 1;
}

enum BillingTier {
  TIER_FREE = 0;
  TIER_PRO = 1;
}
"#,
    );

    let rs_src = r#"macro_rules! local_helper {
    () => {};
}

declare_dynamic_routes!(orders, refunds);

#[tauri::command]
pub async fn refund_order(order_id: String) -> Result<bool, String> {
    let _ = order_id;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_refund_order_flow() {
        let ok = refund_order("ORD-100".to_string()).await.unwrap();
        assert!(ok);
    }
}
"#;
    write_fixture(root, "src/refunds.rs", rs_src);

    let ctx = RepoContext::new("", root);
    let passive = ingest_rust_sqlx_and_passive_contracts(&ctx).expect("ingest openapi + proto");
    let rs_unit = RustTauriExtractor::new()
        .extract(&ctx, "src/refunds.rs", rs_src)
        .expect("extract refunds.rs");

    // Verify OpenAPI nodes & edges
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "api:POST:/api/v2/payments/{}"
            && n.kind == NodeKind::Endpoint
            && n.provenance == Provenance::Openapi
    }));
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "type:CaptureReq"
            && n.kind == NodeKind::TypeContract
            && n.provenance == Provenance::Openapi
    }));
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "enum:CaptureState"
            && n.kind == NodeKind::EnumType
            && n.provenance == Provenance::Openapi
    }));
    assert!(passive.edges.iter().any(|e| {
        e.src_id == "api:POST:/api/v2/payments/{}"
            && e.dst_id == "type:CaptureReq"
            && e.relation == EdgeRelation::AcceptsType
    }));
    assert!(passive.edges.iter().any(|e| {
        e.src_id == "api:POST:/api/v2/payments/{}"
            && e.dst_id == "type:CaptureResp"
            && e.relation == EdgeRelation::ReturnsType
    }));
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "api:GET:/legacy/invoices/{}"
            && n.kind == NodeKind::Endpoint
            && n.provenance == Provenance::Openapi
    }));
    assert!(passive.edges.iter().any(|e| {
        e.src_id == "api:GET:/legacy/invoices/{}"
            && e.dst_id == "type:InvoiceDto"
            && e.relation == EdgeRelation::ReturnsType
    }));

    // Verify Proto nodes & edges
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "api:GRPC:/billing.v1.BillingService/ChargeOrder"
            && n.kind == NodeKind::Endpoint
            && n.role == NodeRole::RpcProto
            && n.provenance == Provenance::Proto
    }));
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "type:ChargeReq"
            && n.kind == NodeKind::TypeContract
            && n.provenance == Provenance::Proto
    }));
    assert!(passive.nodes.iter().any(|n| {
        n.node_id == "enum:BillingTier"
            && n.kind == NodeKind::EnumType
            && n.provenance == Provenance::Proto
    }));
    assert!(passive.edges.iter().any(|e| {
        e.src_id == "api:GRPC:/billing.v1.BillingService/ChargeOrder"
            && e.dst_id == "type:ChargeReq"
            && e.relation == EdgeRelation::AcceptsType
    }));
    assert!(passive.edges.iter().any(|e| {
        e.src_id == "api:GRPC:/billing.v1.BillingService/ChargeOrder"
            && e.dst_id == "type:ChargeResp"
            && e.relation == EdgeRelation::ReturnsType
    }));

    // Verify #[tokio::test] inside #[cfg(test)] mod tests + item macro BLIND_SPOT (excluding macro_rules!)
    let test_node = rs_unit
        .nodes
        .iter()
        .find(|n| n.kind == NodeKind::TestCase && n.name == "test_refund_order_flow")
        .expect("#[tokio::test] inside mod tests must emit TestCase");
    assert_eq!(test_node.role, NodeRole::TestSuite);
    assert_eq!(test_node.provenance, Provenance::Syn);
    assert!(rs_unit.edges.iter().any(|e| {
        e.src_id == test_node.node_id
            && e.dst_id == "tauri_cmd:refund_order"
            && e.relation == EdgeRelation::TestsTarget
    }));

    let macro_nodes: Vec<_> = rs_unit
        .nodes
        .iter()
        .filter(|n| n.kind == NodeKind::MacroCall)
        .collect();
    assert_eq!(
        macro_nodes.len(),
        1,
        "only declare_dynamic_routes! should emit MacroCall BLIND_SPOT, not macro_rules!: {macro_nodes:?}"
    );
    assert_eq!(macro_nodes[0].confidence, Confidence::BlindSpot);
    assert_eq!(macro_nodes[0].provenance, Provenance::Syn);

    // Verify Schema v5 Store::sync_incremental persistence without constraint violations
    let mut store = Store::open_in_memory().expect("open in-memory store");
    let d1 = FileDigest::compute(&root.join("contracts/openapi.yaml")).unwrap();
    let d2 = FileDigest::compute(&root.join("src/refunds.rs")).unwrap();
    store
        .sync_incremental(
            &[
                ("contracts/openapi.yaml".to_string(), d1, passive),
                ("src/refunds.rs".to_string(), d2, rs_unit),
            ],
            &[],
        )
        .expect(
            "Store::sync_incremental must persist all Rust/OpenAPI/Proto nodes & edges cleanly",
        );

    let persisted_count: i64 = store
        .conn()
        .query_row("SELECT COUNT(*) FROM nodes", [], |r| r.get(0))
        .unwrap();
    assert!(persisted_count >= 10);
}

#[test]
fn test_fix_r1_walk_glob_parent_escape_and_windows_drive_prefix_rejected() {
    let outer = tempfile::tempdir().expect("outer tempdir");
    write_fixture(
        outer.path(),
        "sibling-secret/Cargo.toml",
        "[package]\nname = \"sibling-secret\"\nversion = \"0.1.0\"\n",
    );

    let root = outer.path().join("workspace-root");
    fs::create_dir_all(&root).unwrap();
    // Force cargo metadata --no-deps failure via uninherited workspace dependency so fallback glob walker runs
    write_fixture(
        &root,
        "Cargo.toml",
        r#"[workspace]
members = [
    "../*",
    "../sibling-secret",
    "C:/Windows/*",
    "/abs/escape/*",
    "crates/safe-member",
]
"#,
    );
    write_fixture(
        &root,
        "crates/safe-member/Cargo.toml",
        "[package]\nname = \"safe-member\"\nversion = \"0.1.0\"\n[dependencies]\nforce_fallback = { workspace = true }\n",
    );

    let roots = discover_rust_crate_roots(&root);
    let names: Vec<String> = roots
        .iter()
        .map(|p| p.file_name().unwrap().to_string_lossy().into_owned())
        .collect();
    assert_eq!(
        names,
        vec!["safe-member".to_string()],
        "fallback glob walker must reject ../*, ../sibling-secret, drive-prefixed, and absolute patterns"
    );
}

#[test]
fn test_fix_r1_unclosed_proto_blocks_at_eof_never_panic() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();

    // Exact 3-token EOF right after `{` (`toks.len() == i + 3`)
    write_fixture(
        root,
        "proto/truncated_brace.proto",
        "message TruncatedAtOpenBrace {",
    );
    // Truncated mid-message without closing `}` — must not panic or drop last field
    write_fixture(
        root,
        "proto/truncated_field.proto",
        "syntax = \"proto3\";\nmessage PartialOrder {\n  string last_field = 1;",
    );
    // Truncated mid-service rpc block at EOF
    write_fixture(
        root,
        "proto/truncated_service.proto",
        "service PartialSvc { rpc Create (PartialOrder) returns (PartialOrder) {",
    );

    let ctx = RepoContext::new("", root);
    let unit = ingest_rust_sqlx_and_passive_contracts(&ctx)
        .expect("unclosed .proto blocks at EOF must not panic");

    assert!(unit
        .nodes
        .iter()
        .any(|n| n.node_id == "type:TruncatedAtOpenBrace"));
    let partial = unit
        .nodes
        .iter()
        .find(|n| n.node_id == "type:PartialOrder")
        .expect("type:PartialOrder must be emitted");
    let meta: Value = serde_json::from_str(&partial.meta_json).unwrap();
    assert_eq!(meta["fields"], serde_json::json!(["last_field"]));
    assert!(unit
        .nodes
        .iter()
        .any(|n| n.node_id == "api:GRPC:/PartialSvc/Create"));
}

#[test]
fn test_fix_r1_non_serde_pub_structs_and_enums_not_emitted_as_dtos() {
    let tmp = tempfile::tempdir().unwrap();
    let src = r#"use serde::Serialize;

pub struct AppState {
    pub max_conns: usize,
}

pub(crate) struct OrderRepository {
    pub shard_id: u64,
}

pub enum InternalError {
    DbDown,
    Timeout(u64),
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PublicOrderDto {
    pub order_id: String,
    pub amount_cents: i64,
}
"#;
    let ctx = RepoContext::new("", tmp.path());
    let unit = RustTauriExtractor::new()
        .extract(&ctx, "src/service.rs", src)
        .unwrap();

    let ids: Vec<&str> = unit.nodes.iter().map(|n| n.node_id.as_str()).collect();
    assert!(ids.contains(&"type:PublicOrderDto"), "got: {ids:?}");
    assert!(
        !ids.contains(&"type:AppState"),
        "non-DTO pub struct must not emit TypeContract: {ids:?}"
    );
    assert!(
        !ids.contains(&"type:OrderRepository"),
        "non-DTO pub(crate) struct must not emit TypeContract: {ids:?}"
    );
    assert!(
        !ids.contains(&"enum:InternalError"),
        "non-DTO pub enum must not emit EnumType: {ids:?}"
    );
}

#[test]
fn test_fix_r1_sqlx_db_name_dialect_unknown_views_ctes_and_schema_qualified_insert() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();

    write_fixture(
        root,
        "migrations/001_init.sql",
        "CREATE TABLE public.orders (id BIGINT PRIMARY KEY, status TEXT NOT NULL, legacy_discount INT);\n",
    );
    write_fixture(
        root,
        "migrations/002_drop.sql",
        "ALTER TABLE public.orders DROP COLUMN legacy_discount;\n",
    );

    // 1. SQLite & MySQL double-quoted string literals must NOT be treated as missing column identifiers
    write_fixture(
        root,
        ".sqlx/query-sqlite.json",
        r#"{"db_name":"SQLite","query":"SELECT id, status FROM orders WHERE status = \"paid\""}"#,
    );
    write_fixture(
        root,
        ".sqlx/query-mysql.json",
        r#"{"db_name":"MySQL","query":"SELECT id, status FROM orders WHERE status = \"shipped\""}"#,
    );

    // 2. Query joining known `orders` with untracked view `v_rollup` and CTE `c(cte_col)` must NOT blame `orders` for `view_col` or `cte_col`
    write_fixture(
        root,
        ".sqlx/query-mixed-view-cte.json",
        r#"{"db_name":"PostgreSQL","query":"WITH c(cte_col) AS (SELECT id FROM orders) SELECT id, view_col, cte_col FROM orders JOIN v_rollup ON v_rollup.order_id = orders.id JOIN c ON c.id = orders.id"}"#,
    );

    // 3. Schema-qualified INSERT INTO public.orders must normalize to table:orders AND detect dropped legacy_discount
    write_fixture(
        root,
        ".sqlx/query-schema-insert.json",
        r#"{"db_name":"PostgreSQL","query":"INSERT INTO public.orders (id, status, legacy_discount) VALUES ($1, $2, $3)"}"#,
    );

    let ctx = RepoContext::new("", root);
    let unit = ingest_rust_sqlx_and_passive_contracts(&ctx).unwrap();

    let drifts_for = |qfile: &str| -> Vec<Value> {
        let nid = format!("sqlx_query:{qfile}");
        let node = unit
            .nodes
            .iter()
            .find(|n| n.node_id == nid)
            .unwrap_or_else(|| panic!("missing {nid}"));
        let meta: Value = serde_json::from_str(&node.meta_json).unwrap();
        meta["sqlx_schema_drift"].as_array().unwrap().clone()
    };

    assert!(
        drifts_for(".sqlx/query-sqlite.json").is_empty(),
        "SQLite double-quoted literal \"paid\" must not trigger SQLX_SCHEMA_DRIFT: {:?}",
        drifts_for(".sqlx/query-sqlite.json")
    );
    assert!(
        drifts_for(".sqlx/query-mysql.json").is_empty(),
        "MySQL double-quoted literal \"shipped\" must not trigger SQLX_SCHEMA_DRIFT: {:?}",
        drifts_for(".sqlx/query-mysql.json")
    );
    assert!(
        drifts_for(".sqlx/query-mixed-view-cte.json").is_empty(),
        "unqualified columns in queries joining untracked views/CTEs must not falsely blame orders: {:?}",
        drifts_for(".sqlx/query-mixed-view-cte.json")
    );

    let ins_drifts = drifts_for(".sqlx/query-schema-insert.json");
    assert_eq!(
        ins_drifts.len(),
        1,
        "schema-qualified INSERT must detect dropped legacy_discount: {ins_drifts:?}"
    );
    assert_eq!(ins_drifts[0]["table"], "orders");
    assert_eq!(ins_drifts[0]["missing_column"], "legacy_discount");
    assert!(unit.edges.iter().any(|e| {
        e.src_id == "sqlx_query:.sqlx/query-schema-insert.json"
            && e.dst_id == "table:orders"
            && e.relation == EdgeRelation::WritesTable
    }));
    assert!(!unit.edges.iter().any(|e| e.dst_id == "table:public.orders"));
}

#[test]
fn test_fix_r1_axum_typed_local_router_and_explicit_return() {
    let tmp = tempfile::tempdir().unwrap();
    let src = r#"use axum::{routing::{get, post}, Router};

pub struct AppState;

pub fn item_sub_routes() -> Router<AppState> {
    let sub: Router<AppState> = Router::new().route("/:item_id", get(get_item));
    return sub;
}

pub fn build_api() -> Router<AppState> {
    let app: axum::Router<AppState> = Router::new()
        .nest("/api/items", item_sub_routes())
        .route("/api/ready", post(mark_ready));
    return app;
}

async fn get_item() -> &'static str { "item" }
async fn mark_ready() -> &'static str { "ready" }
"#;
    let ctx = RepoContext::new("", tmp.path());
    let unit = RustTauriExtractor::new()
        .extract(&ctx, "src/router.rs", src)
        .unwrap();

    let eps: Vec<&str> = unit
        .nodes
        .iter()
        .filter(|n| n.kind == NodeKind::Endpoint)
        .map(|n| n.node_id.as_str())
        .collect();
    assert!(eps.contains(&"api:GET:/api/items/{}"), "got: {eps:?}");
    assert!(eps.contains(&"api:POST:/api/ready"), "got: {eps:?}");
    assert!(
        !eps.contains(&"api:GET:/{}"),
        "nested sub-router must not leak unprefixed route: {eps:?}"
    );
}
