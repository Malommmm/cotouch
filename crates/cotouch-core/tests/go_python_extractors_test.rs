use std::fs;

use cotouch_core::extractors::go_web::GoWebExtractor;
use cotouch_core::extractors::py_fastapi::PyFastApiExtractor;
use cotouch_core::extractors::{LanguageExtractor, RepoContext};
use cotouch_core::schema::{
    Confidence, EdgeRelation, ExtractedUnit, NodeKind, NodeRole, Provenance,
};
use serde_json::Value;

fn parse_meta(meta_json: &str) -> Value {
    serde_json::from_str(meta_json).expect("meta_json must be valid JSON")
}

fn find_node<'a>(unit: &'a ExtractedUnit, id: &str) -> &'a cotouch_core::schema::NodeRow {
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

fn has_edge(unit: &ExtractedUnit, src: &str, rel: EdgeRelation, dst: &str) -> bool {
    unit.edges
        .iter()
        .any(|e| e.src_id == src && e.relation == rel && e.dst_id == dst)
}

#[test]
fn test_go_embedded_struct_fields_table_name_and_route_groups() {
    let go_src = r#"package order

import (
    "context"
    "net/http"
    "testing"
    "github.com/gin-gonic/gin"
    "github.com/gofiber/fiber/v2"
    "github.com/go-chi/chi/v5"
    "gorm.io/gorm"
)

type BaseModel struct {
    ID       int64  `json:"id"`
    SafeID   int64  `json:"safe_id,string"`
    TenantID uint64 `json:"tenant_id"`
    Ignored  string `json:"-" gorm:"-"`
}

type Order struct {
    BaseModel
    *AuditMeta
    model.TraceMeta
    OrderNo string `json:"order_no" gorm:"column:order_no"`
    Amount  int64  `json:"amount_cents"`
}

func (Order) TableName() string { return "t_orders" }

type PayOrderReq struct {
    OrderID int64  `json:"order_id,string"`
    Channel string `json:"channel"`
}

type PayOrderResp struct {
    Status string `json:"status"`
}

type orderGrpcServer struct{}

func (s *orderGrpcServer) PayOrder(ctx context.Context, req *PayOrderReq) (*PayOrderResp, error) {
    return &PayOrderResp{}, nil
}

func registerGrpc(s any) {
    pb.RegisterOrderServiceServer(s, &orderGrpcServer{})
}

var db *gorm.DB

func setupRoutes(r *gin.Engine, app *fiber.App, cr chi.Router) {
    v1 := r.Group("/api/v1")
    v1.Use(AuthMiddleware())
    orders := v1.Group("/orders")
    orders.POST("/:id/pay", payHandler)
    orders.GET("/:id", getOrderHandler)
    orders.GET("/health", AllowAny, healthHandler)

    fApi := app.Group("/fiber/v1")
    fApi.Post("/orders/:id/cancel", cancelFiberHandler)

    cr.Route("/chi/v1", func(r chi.Router) {
        r.Use(RequireAuth)
        r.Get("/orders/{id}", getChiOrderHandler)
    })
}

func payHandler(c *gin.Context) {
    var req PayOrderReq
    _ = c.ShouldBindJSON(&req)
    var o Order
    db.Table("t_orders").Where("id = ?", req.OrderID).Updates(&o)
    var resp PayOrderResp
    c.JSON(http.StatusOK, resp)
}

func getOrderHandler(c *gin.Context) {
    var o Order
    db.Model(&Order{}).First(&o)
    c.JSON(http.StatusOK, o)
}

func healthHandler(c *gin.Context) {
    c.JSON(http.StatusOK, gin.H{"ok": true})
}

func cancelFiberHandler() {}
func getChiOrderHandler() {}

func TestPayOrder(t *testing.T) {
    var o Order
    _ = o
    payHandler(nil)
}
"#;

    let tmp = tempfile::tempdir().unwrap();
    let rel = "internal/order/order_test.go";
    let full = tmp.path().join(rel);
    fs::create_dir_all(full.parent().unwrap()).unwrap();
    fs::write(&full, go_src).unwrap();

    let ext = GoWebExtractor;
    assert!(ext.supports(rel));
    assert!(!ext.supports("assets/app.min.go"));
    let ctx = RepoContext::new("svc", tmp.path());
    let unit = ext.extract(&ctx, rel, go_src).unwrap();
    let qfile = ctx.qualify_file(rel);

    let file_node = find_node(&unit, &format!("file:{qfile}"));
    assert_eq!(file_node.kind, NodeKind::File);
    assert_eq!(file_node.provenance, Provenance::Treesitter);
    assert_eq!(file_node.confidence, Confidence::Exact);

    // BaseModel precision risks: id & tenant_id flagged, safe_id (,string) & Ignored (-) exempt.
    let base = find_node(&unit, "type:BaseModel");
    assert_eq!(base.kind, NodeKind::TypeContract);
    assert_eq!(base.role, NodeRole::Dto);
    let base_meta = parse_meta(&base.meta_json);
    let base_fields: Vec<&str> = base_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(base_fields.contains(&"id"));
    assert!(base_fields.contains(&"safe_id"));
    assert!(!base_fields.contains(&"-"));
    assert!(!base_fields.contains(&"Ignored"));
    let base_risks: Vec<&str> = base_meta["js_precision_risks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(base_risks.contains(&"id"));
    assert!(base_risks.contains(&"tenant_id"));
    assert!(!base_risks.contains(&"safe_id"));

    // Order embeds BaseModel, AuditMeta, TraceMeta and NEVER swallows OrderNo.
    let order = find_node(&unit, "type:Order");
    assert_eq!(order.role, NodeRole::Entity);
    let order_meta = parse_meta(&order.meta_json);
    assert_eq!(order_meta["table_name"], "t_orders");
    let order_fields: Vec<&str> = order_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(order_fields.contains(&"order_no"), "got {order_fields:?}");
    assert!(order_fields.contains(&"amount_cents"));
    let order_cols: Vec<&str> = order_meta["db_columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(order_cols.contains(&"order_no"));
    assert!(order_cols.contains(&"amount"));
    assert!(has_edge(
        &unit,
        "type:Order",
        EdgeRelation::EmbedsStruct,
        "type:BaseModel"
    ));
    assert!(has_edge(
        &unit,
        "type:Order",
        EdgeRelation::EmbedsStruct,
        "type:AuditMeta"
    ));
    assert!(has_edge(
        &unit,
        "type:Order",
        EdgeRelation::EmbedsStruct,
        "type:TraceMeta"
    ));
    assert!(has_edge(
        &unit,
        "type:Order",
        EdgeRelation::ReadsTable,
        "table:t_orders"
    ));

    // Gin nested route groups, auth inheritance, AllowAny override, Fiber & Chi PascalCase.
    let pay_ep = find_node(&unit, "api:POST:/api/v1/orders/{}/pay");
    let pay_meta = parse_meta(&pay_ep.meta_json);
    assert_eq!(pay_meta["has_auth"], true);
    assert_eq!(pay_meta["is_public"], false);
    assert!(has_edge(
        &unit,
        "api:POST:/api/v1/orders/{}/pay",
        EdgeRelation::AcceptsType,
        "type:PayOrderReq"
    ));
    assert!(has_edge(
        &unit,
        "api:POST:/api/v1/orders/{}/pay",
        EdgeRelation::ReturnsType,
        "type:PayOrderResp"
    ));
    assert!(has_edge(
        &unit,
        "api:POST:/api/v1/orders/{}/pay",
        EdgeRelation::WritesTable,
        "table:t_orders"
    ));

    // Read-only sibling handler MUST NOT inherit write edge!
    let get_ep = find_node(&unit, "api:GET:/api/v1/orders/{}");
    assert_eq!(parse_meta(&get_ep.meta_json)["has_auth"], true);
    assert!(has_edge(
        &unit,
        "api:GET:/api/v1/orders/{}",
        EdgeRelation::ReadsTable,
        "table:t_orders"
    ));
    assert!(!has_edge(
        &unit,
        "api:GET:/api/v1/orders/{}",
        EdgeRelation::WritesTable,
        "table:t_orders"
    ));

    let health_ep = find_node(&unit, "api:GET:/api/v1/orders/health");
    let health_meta = parse_meta(&health_ep.meta_json);
    assert_eq!(health_meta["is_public"], true);
    assert_eq!(health_meta["has_auth"], false);

    assert!(unit
        .nodes
        .iter()
        .any(|n| n.node_id == "api:POST:/fiber/v1/orders/{}/cancel"));
    let chi_ep = find_node(&unit, "api:GET:/chi/v1/orders/{}");
    assert_eq!(parse_meta(&chi_ep.meta_json)["has_auth"], true);

    // gRPC Register*Server -> ImplementsGrpc to api:GRPC:/OrderService/PayOrder
    assert!(has_edge(
        &unit,
        "type:orderGrpcServer",
        EdgeRelation::ImplementsGrpc,
        "api:GRPC:/OrderService/PayOrder"
    ));

    // Go Test* -> TestCase + TestsTarget
    let tid = format!("test:{qfile}::TestPayOrder");
    let tnode = find_node(&unit, &tid);
    assert_eq!(tnode.kind, NodeKind::TestCase);
    assert_eq!(tnode.role, NodeRole::TestSuite);
    assert!(has_edge(
        &unit,
        &tid,
        EdgeRelation::TestsTarget,
        "type:Order"
    ));
}

#[test]
fn test_python_fastapi_router_pydantic_sqlalchemy_and_pytest() {
    let tmp = tempfile::tempdir().unwrap();
    let repo_root = tmp.path();
    fs::create_dir_all(repo_root.join("app")).unwrap();
    fs::write(
        repo_root.join("app/helper.py"),
        "def calc_fee(x: int) -> int:\n    return x\n",
    )
    .unwrap();

    let py_src = r#"from enum import Enum
from typing import List, Optional
from fastapi import APIRouter, Depends, FastAPI, Security
from flask import Blueprint
from pydantic import BaseModel
from sqlalchemy import Column, Integer, String, delete, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from app.helper import calc_fee

class Base(DeclarativeBase):
    pass

class OrderStatus(str, Enum):
    PENDING = "PENDING"
    PAID = "PAID"
    CANCELLED = "CANCELLED"

class OrderBase(BaseModel):
    order_no: str

class OrderOut(OrderBase):
    status: OrderStatus
    total: int

class CancelOrderIn(BaseModel):
    reason: str

class OrderModel(Base):
    __tablename__ = "trade_order"
    id: Mapped[int] = mapped_column("order_id", Integer, primary_key=True)
    status = Column(String)

app = FastAPI()
router = APIRouter(prefix="/orders")
bp = Blueprint("orders_bp", __name__, url_prefix="/legacy")

def get_db():
    return None

def require_admin():
    return True

@router.post("/{order_id}/cancel", response_model=OrderOut, dependencies=[Depends(require_admin)])
async def cancel_order(order_id: int, req: CancelOrderIn, db: Session = Depends(get_db)):
    calc_fee(order_id)
    db.execute(update(OrderModel).where(OrderModel.id == order_id).values(status=OrderStatus.CANCELLED))
    return OrderOut(order_no="A1", status=OrderStatus.CANCELLED, total=10)

@router.get("/{order_id}", response_model=Optional[OrderOut])
def get_order(order_id: int, db: Session = Depends(get_db)):
    row = db.execute(select(OrderModel).where(OrderModel.id == order_id)).scalar()
    return row

@router.get("/public/ping", dependencies=[Depends(AllowAny)])
def ping_public():
    return {"ok": True}

@public
@bp.route("/items", methods=["GET", "POST"])
def legacy_items():
    return []

@router.get("/admin/audit")
def admin_audit(user=Security(require_admin, scopes=["audit:read"])):
    return []

app.include_router(router, prefix="/api")

def test_cancel_order():
    calc_fee(1)
    cancel_order(1, CancelOrderIn(reason="x"), None)
"#;

    let rel = "app/orders.py";
    fs::write(repo_root.join(rel), py_src).unwrap();

    let ext = PyFastApiExtractor;
    assert!(ext.supports(rel));
    assert!(!ext.supports("app/bundle.min.py"));
    let ctx = RepoContext::new("py", repo_root);
    let unit = ext.extract(&ctx, rel, py_src).unwrap();
    let qfile = ctx.qualify_file(rel);

    // EnumType + variants
    let en = find_node(&unit, "enum:OrderStatus");
    assert_eq!(en.kind, NodeKind::EnumType);
    assert_eq!(en.role, NodeRole::EnumDef);
    let en_meta = parse_meta(&en.meta_json);
    let members: Vec<&str> = en_meta["members"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert_eq!(members, vec!["PENDING", "PAID", "CANCELLED"]);

    // Pydantic DTO + inheritance
    let out = find_node(&unit, "type:OrderOut");
    assert_eq!(out.role, NodeRole::Dto);
    assert!(has_edge(
        &unit,
        "type:OrderOut",
        EdgeRelation::EmbedsStruct,
        "type:OrderBase"
    ));

    // SQLAlchemy Entity + table_name + mapped_column override
    let ent = find_node(&unit, "type:OrderModel");
    assert_eq!(ent.role, NodeRole::Entity);
    let ent_meta = parse_meta(&ent.meta_json);
    assert_eq!(ent_meta["table_name"], "trade_order");
    let cols: Vec<&str> = ent_meta["db_columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(cols.contains(&"order_id"), "got {cols:?}");
    assert!(cols.contains(&"status"));
    assert!(has_edge(
        &unit,
        "type:OrderModel",
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));

    // FastAPI include_router prefix + auth vs DB session dep vs AllowAny
    let cancel_ep_id = "api:POST:/api/orders/{}/cancel";
    let cancel_ep = find_node(&unit, cancel_ep_id);
    assert_eq!(cancel_ep.kind, NodeKind::Endpoint);
    assert_eq!(parse_meta(&cancel_ep.meta_json)["has_auth"], true);
    assert!(has_edge(
        &unit,
        cancel_ep_id,
        EdgeRelation::ReturnsType,
        "type:OrderOut"
    ));
    assert!(has_edge(
        &unit,
        cancel_ep_id,
        EdgeRelation::AcceptsType,
        "type:CancelOrderIn"
    ));
    assert!(has_edge(
        &unit,
        cancel_ep_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));
    assert!(has_edge(
        &unit,
        cancel_ep_id,
        EdgeRelation::DispatchesEnum,
        "enum:OrderStatus"
    ));

    // Read-only handler using ONLY Depends(get_db) MUST have has_auth=false and NO WritesTable!
    let get_ep_id = "api:GET:/api/orders/{}";
    let get_ep = find_node(&unit, get_ep_id);
    let get_meta = parse_meta(&get_ep.meta_json);
    assert_eq!(get_meta["has_auth"], false);
    assert_eq!(get_meta["is_public"], false);
    assert!(has_edge(
        &unit,
        get_ep_id,
        EdgeRelation::ReturnsType,
        "type:OrderOut"
    ));
    assert!(has_edge(
        &unit,
        get_ep_id,
        EdgeRelation::ReadsTable,
        "table:trade_order"
    ));
    assert!(!has_edge(
        &unit,
        get_ep_id,
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));

    // Explicit public: AllowAny & @public
    let ping_ep = find_node(&unit, "api:GET:/api/orders/public/ping");
    assert_eq!(parse_meta(&ping_ep.meta_json)["is_public"], true);
    assert_eq!(parse_meta(&ping_ep.meta_json)["has_auth"], false);

    let flask_post = find_node(&unit, "api:POST:/legacy/items");
    assert_eq!(parse_meta(&flask_post.meta_json)["is_public"], true);
    assert!(unit
        .nodes
        .iter()
        .any(|n| n.node_id == "api:GET:/legacy/items"));

    // Security(scopes=["audit:read"]) -> PermCode + GuardsAuth
    let audit_ep_id = "api:GET:/api/orders/admin/audit";
    let audit_ep = find_node(&unit, audit_ep_id);
    assert_eq!(parse_meta(&audit_ep.meta_json)["has_auth"], true);
    assert!(has_edge(
        &unit,
        audit_ep_id,
        EdgeRelation::GuardsAuth,
        "perm:audit:read"
    ));

    // Pytest TestsTarget -> sibling imported file + local endpoint
    let tid = format!("test:{qfile}::test_cancel_order");
    let tnode = find_node(&unit, &tid);
    assert_eq!(tnode.kind, NodeKind::TestCase);
    assert_eq!(tnode.role, NodeRole::TestSuite);
    assert!(has_edge(
        &unit,
        &tid,
        EdgeRelation::TestsTarget,
        &format!("file:{}", ctx.qualify_file("app/helper.py"))
    ));
    assert!(has_edge(
        &unit,
        &tid,
        EdgeRelation::TestsTarget,
        cancel_ep_id
    ));
}

#[test]
fn test_hostile_go_utf8_tags_author_mw_and_python_docstring_allowany() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    fs::create_dir_all(root.join("pkg")).unwrap();
    fs::write(
        root.join("pkg/helper.go"),
        "package pkg\ntype SiblingModel struct{}\nfunc SiblingFn() {}\n",
    )
    .unwrap();
    let go_src = r#"package pkg
import "testing"
type Note struct {
    Body string `json:"body" gorm:"comment:订单备注;column:note_body"`
    Dash string `json:"-,"`
}
func (Note) TableName() string { return "t_notes" }
func authorMiddleware() {}
func listNotes() {}
func setup(r *Engine) {
    r.GET("/notes", authorMiddleware, listNotes)
}
func TestSibling(t *testing.T) {
    var s SiblingModel
    _ = s
    SiblingFn()
}
"#;
    let g_rel = "pkg/note_test.go";
    fs::write(root.join(g_rel), go_src).unwrap();
    let g_ctx = RepoContext::new("go", root);
    let g_unit = GoWebExtractor.extract(&g_ctx, g_rel, go_src).unwrap();
    let note_meta = parse_meta(&find_node(&g_unit, "type:Note").meta_json);
    assert!(note_meta["db_columns"]
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v == "note_body"));
    assert!(note_meta["fields"]
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v == "-"));
    // `authorMiddleware` MUST NOT trigger false-positive `has_auth: true`.
    assert_eq!(
        parse_meta(&find_node(&g_unit, "api:GET:/notes").meta_json)["has_auth"],
        false
    );
    assert!(has_edge(
        &g_unit,
        &format!("test:{}::TestSibling", g_ctx.qualify_file(g_rel)),
        EdgeRelation::TestsTarget,
        &format!("file:{}", g_ctx.qualify_file("pkg/helper.go"))
    ));

    let py_src = r#"from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy.orm import DeclarativeBase, Session
from sqlalchemy import Column, Integer

class Base(DeclarativeBase):
    pass

class Item(Base):
    __tablename__ = "items"
    id = Column(Integer, primary_key=True)

app = FastAPI()
v1 = APIRouter(prefix="/v1")
items = APIRouter(prefix="/items")

def get_author():
    return "anon"

@items.delete("/{item_id}", dependencies=[Depends(get_author)])
def purge_item(item_id: int, db: Session):
    """Docstring note: permission_classes = [AllowAny] is NOT code."""
    db.query(Item).filter(Item.id == item_id).delete()
    return None

v1.include_router(items)
app.include_router(v1, prefix="/api")
"#;
    let p_rel = "pkg/items.py";
    fs::write(root.join(p_rel), py_src).unwrap();
    let p_ctx = RepoContext::new("py", root);
    let p_unit = PyFastApiExtractor.extract(&p_ctx, p_rel, py_src).unwrap();
    let ep_id = "api:DELETE:/api/v1/items/{}";
    let ep_meta = parse_meta(&find_node(&p_unit, ep_id).meta_json);
    assert_eq!(ep_meta["is_public"], false);
    assert_eq!(ep_meta["has_auth"], false);
    assert!(has_edge(
        &p_unit,
        ep_id,
        EdgeRelation::WritesTable,
        "table:items"
    ));
    assert!(!has_edge(
        &p_unit,
        ep_id,
        EdgeRelation::ReadsTable,
        "table:items"
    ));
}

#[test]
fn test_fix_r1_top_level_roles_nested_orm_columns_auth_acronyms_and_depends_accepts() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();

    // 1. Top-level Go dir role + 2. Nested GORM subquery + 4. Auth word boundaries & acronyms.
    let go_src = r#"package handler
type Order struct { ID int64 }
func (Order) TableName() string { return "t_orders" }
func publicationMiddleware() {}
func publicKeyMiddleware() {}
func JWTAuth() {}
func RBACGuard() {}
func setup(r *Engine) {
    auth := r.Group("/secure", JWTAuth)
    auth.POST("/pub", publicationMiddleware, updateWithSubquery)
    auth.POST("/pkey", publicKeyMiddleware, updateWithSubquery)
    r.GET("/rbac", RBACGuard, readHandler)
}
func updateWithSubquery() {
    var o Order
    db.Table("t_orders").Where("id IN (?)", db.Table("t_blacklist").Select("id")).Updates(&o)
}
func readHandler() {}
"#;
    let g_rel = "handler/order.go";
    fs::create_dir_all(root.join("handler")).unwrap();
    fs::write(root.join(g_rel), go_src).unwrap();
    let g_ctx = RepoContext::new("go", root);
    let g_unit = GoWebExtractor.extract(&g_ctx, g_rel, go_src).unwrap();
    assert_eq!(
        find_node(&g_unit, &format!("file:{}", g_ctx.qualify_file(g_rel))).role,
        NodeRole::Controller
    );
    let pub_meta = parse_meta(&find_node(&g_unit, "api:POST:/secure/pub").meta_json);
    assert_eq!(pub_meta["has_auth"], true);
    assert_eq!(pub_meta["is_public"], false);
    let pkey_meta = parse_meta(&find_node(&g_unit, "api:POST:/secure/pkey").meta_json);
    assert_eq!(pkey_meta["has_auth"], true);
    assert_eq!(pkey_meta["is_public"], false);
    assert_eq!(
        parse_meta(&find_node(&g_unit, "api:GET:/rbac").meta_json)["has_auth"],
        true
    );
    assert!(has_edge(
        &g_unit,
        "api:POST:/secure/pub",
        EdgeRelation::WritesTable,
        "table:t_orders"
    ));
    assert!(has_edge(
        &g_unit,
        "api:POST:/secure/pub",
        EdgeRelation::ReadsTable,
        "table:t_blacklist"
    ));

    // 1. Top-level Py dir roles + 2. Enum inside query().filter().update()
    // + 3. Column(String(32), name="...") + 4. OAuth2PasswordBearer/oauth2_scheme
    // + 5. Depends/Annotated params excluded from AcceptsType.
    let py_src = r#"from enum import Enum
from typing import Annotated
from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import DeclarativeBase, Session

class Base(DeclarativeBase):
    pass

class OrderStatus(str, Enum):
    CANCELLED = "CANCELLED"

class User(BaseModel):
    uid: int

class OrderModel(Base):
    __tablename__ = "trade_order"
    id = Column(Integer, name="order_id", primary_key=True)
    status = Column(String(32), name="order_status")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")
router = APIRouter(prefix="/orders")

@router.post("/a")
def act_a(current_user: User = Depends(oauth2_scheme), db: Session = None):
    db.query(OrderModel).filter(OrderModel.status == OrderStatus.CANCELLED).update({"status": "X"})
    return None

@router.post("/b")
def act_b(current_user: Annotated[User, Depends(require_admin)]):
    return None
"#;
    let p_rel = "routers/orders.py";
    fs::create_dir_all(root.join("routers")).unwrap();
    fs::write(root.join(p_rel), py_src).unwrap();
    let p_ctx = RepoContext::new("py", root);
    let p_unit = PyFastApiExtractor.extract(&p_ctx, p_rel, py_src).unwrap();
    assert_eq!(
        find_node(&p_unit, &format!("file:{}", p_ctx.qualify_file(p_rel))).role,
        NodeRole::Controller
    );
    let m_unit = PyFastApiExtractor
        .extract(&p_ctx, "models/order.py", "pass\n")
        .unwrap();
    assert_eq!(
        find_node(
            &m_unit,
            &format!("file:{}", p_ctx.qualify_file("models/order.py"))
        )
        .role,
        NodeRole::Entity
    );
    let cols = parse_meta(&find_node(&p_unit, "type:OrderModel").meta_json);
    let col_list: Vec<&str> = cols["db_columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert!(col_list.contains(&"order_id"), "got {col_list:?}");
    assert!(col_list.contains(&"order_status"), "got {col_list:?}");

    assert_eq!(
        parse_meta(&find_node(&p_unit, "api:POST:/orders/a").meta_json)["has_auth"],
        true
    );
    assert!(has_edge(
        &p_unit,
        "api:POST:/orders/a",
        EdgeRelation::WritesTable,
        "table:trade_order"
    ));
    assert!(has_edge(
        &p_unit,
        "api:POST:/orders/a",
        EdgeRelation::DispatchesEnum,
        "enum:OrderStatus"
    ));
    assert!(!has_edge(
        &p_unit,
        "api:POST:/orders/a",
        EdgeRelation::AcceptsType,
        "type:User"
    ));
    assert_eq!(
        parse_meta(&find_node(&p_unit, "api:POST:/orders/b").meta_json)["has_auth"],
        true
    );
    assert!(!has_edge(
        &p_unit,
        "api:POST:/orders/b",
        EdgeRelation::AcceptsType,
        "type:User"
    ));
}

#[test]
fn test_python_aliased_multiline_imported_enum_and_docstring_immunity() {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path();
    fs::create_dir_all(root.join("app")).unwrap();
    fs::write(
        root.join("app/enums.py"),
        r#"from enum import Enum

"""
class FakeEnum(Enum):
    NOPE = "nope"
"""

class PayState(
    str,
    Enum,
):
    PENDING = "pending"
    PAID = "paid"

class SpacedState (Enum):
    OPEN = "open"
"#,
    )
    .unwrap();
    let worker_src = r#"from app.enums import PayState as PS, SpacedState, FakeEnum

def handle(s):
    if s == PS.PAID:
        return 1
    if s == SpacedState.OPEN:
        return 2
    if s == FakeEnum.NOPE:
        return 3
    return 0
"#;
    let w_rel = "app/worker.py";
    fs::write(root.join(w_rel), worker_src).unwrap();
    let ctx = RepoContext::new("py", root);
    let unit = PyFastApiExtractor.extract(&ctx, w_rel, worker_src).unwrap();
    let fn_id = format!("fn:{}::handle", ctx.qualify_file(w_rel));

    assert!(
        has_edge(&unit, &fn_id, EdgeRelation::DispatchesEnum, "enum:PayState"),
        "aliased multiline imported enum PS.PAID must emit enum:PayState: {:?}",
        unit.edges
    );
    assert!(
        has_edge(
            &unit,
            &fn_id,
            EdgeRelation::DispatchesEnum,
            "enum:SpacedState"
        ),
        "spaced class header SpacedState (Enum): must emit enum:SpacedState: {:?}",
        unit.edges
    );
    assert!(
        !has_edge(&unit, &fn_id, EdgeRelation::DispatchesEnum, "enum:FakeEnum"),
        "FakeEnum inside docstring must NOT emit DISPATCHES_ENUM: {:?}",
        unit.edges
    );
    assert!(
        !has_edge(&unit, &fn_id, EdgeRelation::DispatchesEnum, "enum:PS"),
        "alias name PS must map to canonical enum:PayState, not enum:PS: {:?}",
        unit.edges
    );
}
