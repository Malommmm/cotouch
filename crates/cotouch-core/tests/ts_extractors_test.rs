use std::fs;
use std::path::Path;
use std::sync::Arc;

use cotouch_core::extractors::{
    detect_is_node_server_pkg, LanguageExtractor, RepoContext, TsContractsExtractor,
    TsModuleResolver,
};
use cotouch_core::schema::{EdgeRelation, NodeKind, NodeRole};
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
fn test_ts_resolver_and_2hop_http_wrapper_and_tauri_invoke_contracts() {
    let outer = tempfile::tempdir().expect("outer tempdir");
    write_fixture(outer.path(), "outside.ts", "export const secret = 1;");
    let root = outer.path().join("web-app");
    fs::create_dir_all(&root).expect("create web-app root");

    // 1. JSONC tsconfig.json with comments + trailing commas + @/* -> src/*
    write_fixture(
        &root,
        "tsconfig.json",
        r#"{
  // Line comment in JSONC tsconfig
  "compilerOptions": {
    /* Block comment before baseUrl */
    "baseUrl": ".",
    "paths": {
      "@/*": ["src/*"],
    },
  },
}"#,
    );

    write_fixture(
        &root,
        "package.json",
        r#"{
  "name": "order-web",
  "dependencies": {
    "vue": "^3.5.0",
    "pinia": "^2.2.0",
    "zustand": "^5.0.0",
    "axios": "^1.7.0",
    "vue-router": "^4.4.0"
  }
}"#,
    );

    // Vite proxy: /dev-api -> /api
    write_fixture(
        &root,
        "vite.config.ts",
        r#"import { defineConfig } from 'vite';
export default defineConfig({
  server: {
    proxy: {
      '/dev-api': {
        target: 'http://localhost:8080',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/dev-api/, '/api'),
      },
    },
  },
});
"#,
    );

    // PRUNE_ALWAYS directory should never be scanned
    write_fixture(
        &root,
        "node_modules/fake-pkg/index.ts",
        "export const ignored = axios.create({ baseURL: '/wrong-prefix' });",
    );

    // 2. 2-hop HTTP wrapper: request.ts (axios.create) -> http.ts (postForm) -> api/order.ts -> api/index.ts barrel
    write_fixture(
        &root,
        "src/utils/request.ts",
        r#"import axios from 'axios';
const service = axios.create({
  baseURL: '/dev-api',
  timeout: 5000,
});

export function rawRequest<T = unknown>(config: { url: string; method: string; data?: unknown }) {
  return service.request<T>(config);
}
"#,
    );

    write_fixture(
        &root,
        "src/utils/http.ts",
        r#"import { rawRequest } from '@/utils/request';

export function postForm<T = unknown>(url: string, data?: Record<string, unknown>) {
  return rawRequest<T>({ url, method: 'POST', data });
}
"#,
    );

    write_fixture(
        &root,
        "src/api/order.ts",
        r#"import axios from 'axios';
import { postForm } from '@/utils/http';

export interface OrderResp {
  orderId: string;
  paidCents: number;
}

export function payOrder(orderId: string, couponCode: string) {
  return postForm<OrderResp>('/orders/pay', { orderId, couponCode });
}

export function fetchOrderDetail(orderId: string) {
  return axios.get<OrderResp>(`/dev-api/orders/${orderId}?includeItems=1`);
}
"#,
    );

    write_fixture(&root, "src/api/index.ts", "export * from './order';\n");

    // 3. Pinia & Zustand stores + auto-imports.d.ts
    write_fixture(
        &root,
        "src/stores/order.ts",
        r#"import { defineStore } from 'pinia';

export const useOrderStore = defineStore('order', {
  state: () => ({
    couponCode: '',
    totalCents: 0,
  }),
  actions: {
    applyCoupon(code: string) {
      this.couponCode = code;
    },
  },
});
"#,
    );

    write_fixture(
        &root,
        "src/stores/cart.ts",
        r#"import { create } from 'zustand';

export const useCartStore = create<{ count: number; inc: () => void }>((set) => ({
  count: 0,
  inc: () => set({ count: 1 }),
}));
"#,
    );

    write_fixture(
        &root,
        "auto-imports.d.ts",
        r#"/* eslint-disable */
export {}
declare global {
  const useOrderStore: typeof import('./src/stores/order')['useOrderStore']
}
"#,
    );

    // 4. Caller component using barrel API, global auto-imported Pinia store, Zustand store, and Tauri invoke
    let checkout_src = r#"import { invoke } from '@tauri-apps/api/core';
import { payOrder } from '@/api';
import { useCartStore } from '@/stores/cart';
import type { OrderResp } from '@/api/order';

export async function submitCheckout(userId: string, payMethod: string) {
  const orderStore = useOrderStore();
  const currentTotal = orderStore.totalCents;
  if (currentTotal > 0) {
    orderStore.applyCoupon('VIP20');
  }
  const cartCount = useCartStore((s) => s.count);
  useCartStore.setState({ count: cartCount + 1 });
  await payOrder('ORD-1', orderStore.couponCode);
  return invoke<OrderResp>('submit_order', { userId, payMethod });
}
"#;
    write_fixture(&root, "src/views/Checkout.tsx", checkout_src);

    // Frontend router in non-server package -> emits fe_page component
    let fe_router_src = r#"import { createRouter, createWebHistory } from 'vue-router';
export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/checkout', name: 'Checkout', component: () => import('@/views/Checkout.tsx') },
  ],
});
"#;
    write_fixture(&root, "src/router/index.ts", fe_router_src);

    assert!(
        !detect_is_node_server_pkg(&root),
        "Frontend vue/pinia package must not be flagged as pure Node server package"
    );

    let resolver = Arc::new(TsModuleResolver::discover(&root).expect("discover TsModuleResolver"));
    assert_eq!(
        resolver.resolve_import("src/views/Checkout.tsx", "@/api/order"),
        Some("src/api/order.ts".to_string())
    );
    assert_eq!(
        resolver.resolve_import("src/views/Checkout.tsx", "@/api"),
        Some("src/api/index.ts".to_string())
    );
    assert_eq!(
        resolver.resolve_import("src/views/Checkout.tsx", "../../outside"),
        None,
        "Root-only boundary must block imports escaping repo_root"
    );
    assert_eq!(
        resolver.resolve_auto_import("useOrderStore"),
        Some("src/stores/order.ts".to_string())
    );
    assert_eq!(
        resolver.rewrite_client_url("/dev-api/orders/pay?trace=1"),
        "/api/orders/pay"
    );
    assert_eq!(
        resolver.rewrite_client_url("orders/pay?trace=1"),
        "/api/orders/pay"
    );

    let extractor = TsContractsExtractor::new(Arc::clone(&resolver));
    assert!(extractor.supports("src/api/order.ts"));
    assert!(extractor.supports("src/views/Checkout.tsx"));
    assert!(!extractor.supports("src-tauri/src/main.rs"));

    let ctx = RepoContext {
        repo_alias: "",
        repo_root: &root,
        is_node_server_pkg: false,
    };

    // Extract barrel src/api/index.ts
    let barrel_unit = extractor
        .extract(&ctx, "src/api/index.ts", "export * from './order';\n")
        .expect("extract barrel");
    assert!(
        barrel_unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::ReExports && e.dst_id == "file:src/api/order.ts"
        }),
        "Barrel export * must emit RE_EXPORTS edge to file:src/api/order.ts, got: {:?}",
        barrel_unit.edges
    );

    // Extract src/api/order.ts -> 2-hop postForm('/orders/pay', { orderId, couponCode }) + template GET
    let order_api_src = fs::read_to_string(root.join("src/api/order.ts")).unwrap();
    let order_api_unit = extractor
        .extract(&ctx, "src/api/order.ts", &order_api_src)
        .expect("extract src/api/order.ts");

    let pay_edge = order_api_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:POST:/api/orders/pay")
        .expect("2-hop postForm must emit CALLS_HTTP to api:POST:/api/orders/pay");
    let pay_meta: Value = serde_json::from_str(&pay_edge.meta_json).expect("valid meta_json");
    assert_eq!(
        pay_meta["payload_fields"],
        serde_json::json!(["couponCode", "orderId"])
    );

    assert!(
        order_api_unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:GET:/api/orders/{}"
        }),
        "Template dynamic URL must normalize ${{orderId}} to {{}} and strip query string, got: {:?}",
        order_api_unit.edges
    );

    // Extract stores
    let pinia_src = fs::read_to_string(root.join("src/stores/order.ts")).unwrap();
    let pinia_unit = extractor
        .extract(&ctx, "src/stores/order.ts", &pinia_src)
        .expect("extract pinia store");
    assert!(pinia_unit.nodes.iter().any(|n| {
        n.kind == NodeKind::Store && n.role == NodeRole::FeStore && n.node_id == "store:order"
    }));

    let zustand_src = fs::read_to_string(root.join("src/stores/cart.ts")).unwrap();
    let zustand_unit = extractor
        .extract(&ctx, "src/stores/cart.ts", &zustand_src)
        .expect("extract zustand store");
    assert!(zustand_unit.nodes.iter().any(|n| {
        n.kind == NodeKind::Store
            && n.role == NodeRole::FeStore
            && n.node_id == "store:useCartStore"
    }));

    // Extract Checkout.tsx: auto-imported Pinia, Zustand, barrel HTTP call, and Tauri invoke
    let checkout_unit = extractor
        .extract(&ctx, "src/views/Checkout.tsx", checkout_src)
        .expect("extract Checkout.tsx");

    assert!(
        checkout_unit
            .edges
            .iter()
            .any(|e| { e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:order" }),
        "Auto-imported useOrderStore property read must emit READS_STORE -> store:order, got: {:?}",
        checkout_unit.edges
    );
    assert!(
        checkout_unit
            .edges
            .iter()
            .any(|e| { e.relation == EdgeRelation::WritesStore && e.dst_id == "store:order" }),
        "Auto-imported useOrderStore action call must emit WRITES_STORE -> store:order, got: {:?}",
        checkout_unit.edges
    );
    assert!(checkout_unit
        .edges
        .iter()
        .any(|e| { e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:useCartStore" }));
    assert!(checkout_unit
        .edges
        .iter()
        .any(|e| { e.relation == EdgeRelation::WritesStore && e.dst_id == "store:useCartStore" }));
    assert!(
        checkout_unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:POST:/api/orders/pay"
        }),
        "Calling payOrder imported via @/api barrel must emit CALLS_HTTP -> api:POST:/api/orders/pay"
    );

    let tauri_edge = checkout_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::TauriInvoke && e.dst_id == "tauri_cmd:submit_order")
        .expect("invoke<OrderResp>('submit_order', ...) must emit TAURI_INVOKE");
    let tauri_meta: Value = serde_json::from_str(&tauri_edge.meta_json).expect("tauri meta_json");
    assert_eq!(tauri_meta["cmd"], "submit_order");
    assert_eq!(
        tauri_meta["arg_keys"],
        serde_json::json!(["payMethod", "userId"])
    );
    assert!(
        checkout_unit.edges.iter().any(|e| {
            e.src_id == tauri_edge.src_id
                && e.relation == EdgeRelation::ReturnsType
                && e.dst_id == "type:OrderResp"
        }),
        "invoke<OrderResp> must emit RETURNS_TYPE -> type:OrderResp"
    );

    // Frontend router emits FePage component
    let fe_router_unit = extractor
        .extract(&ctx, "src/router/index.ts", fe_router_src)
        .expect("extract fe router");
    assert!(fe_router_unit
        .nodes
        .iter()
        .any(|n| n.kind == NodeKind::Component && n.role == NodeRole::FePage));

    // 5. Pure Node Server Router Isolation ("koa" in package.json)
    let server_root = outer.path().join("koa-service");
    write_fixture(
        &server_root,
        "package.json",
        r#"{
  "name": "order-koa-api",
  "dependencies": {
    "koa": "^2.15.0",
    "@koa/router": "^12.0.0"
  }
}"#,
    );
    let koa_router_src = r#"import Router from '@koa/router';
const router = new Router({ prefix: '/api/orders' });

router.post('/pay', async (ctx) => {
  ctx.body = { ok: true };
});

router.get('/:orderId', async (ctx) => {
  ctx.body = { id: ctx.params.orderId };
});

export default router;
"#;
    write_fixture(&server_root, "router/order.ts", koa_router_src);

    assert!(
        detect_is_node_server_pkg(&server_root),
        "Package with koa/@koa/router must set is_node_server_pkg = true"
    );
    let server_resolver =
        Arc::new(TsModuleResolver::discover(&server_root).expect("discover server"));
    let server_extractor = TsContractsExtractor::new(server_resolver);
    let server_ctx = RepoContext {
        repo_alias: "",
        repo_root: &server_root,
        is_node_server_pkg: true,
    };
    let koa_unit = server_extractor
        .extract(&server_ctx, "router/order.ts", koa_router_src)
        .expect("extract koa router");

    assert!(koa_unit.nodes.iter().any(|n| {
        n.kind == NodeKind::Endpoint
            && n.role == NodeRole::Controller
            && n.node_id == "api:POST:/api/orders/pay"
    }));
    assert!(koa_unit.nodes.iter().any(|n| {
        n.kind == NodeKind::Endpoint
            && n.role == NodeRole::Controller
            && n.node_id == "api:GET:/api/orders/{}"
    }));
    assert!(
        koa_unit.nodes.iter().all(|n| n.role != NodeRole::FePage),
        "Pure Node server router must NEVER emit NodeRole::FePage, got: {:?}",
        koa_unit.nodes
    );

    // Verify all emitted units persist cleanly into Schema v5 SQLite Store
    let mut store = Store::open_in_memory().expect("open in-memory store");
    let dummy_digest = FileDigest {
        mtime_ns: 1,
        size_bytes: 100,
        content_sha256: "00".repeat(32),
    };
    store
        .sync_incremental(
            &[
                ("src/api/index.ts".into(), dummy_digest.clone(), barrel_unit),
                (
                    "src/api/order.ts".into(),
                    dummy_digest.clone(),
                    order_api_unit,
                ),
                (
                    "src/stores/order.ts".into(),
                    dummy_digest.clone(),
                    pinia_unit,
                ),
                (
                    "src/stores/cart.ts".into(),
                    dummy_digest.clone(),
                    zustand_unit,
                ),
                (
                    "src/views/Checkout.tsx".into(),
                    dummy_digest.clone(),
                    checkout_unit,
                ),
                ("router/order.ts".into(), dummy_digest, koa_unit),
            ],
            &[],
        )
        .expect("SQLite Schema v5 sync_incremental must accept all emitted nodes and edges");
}

#[test]
fn test_ts_dto_extends_omit_pick_partial_and_enums() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let dto_src = r#"export interface BaseAudit {
  id: string;
  createdAt: string;
}

export interface OrderDto extends BaseAudit {
  orderId: string;
  totalCents: number;
  couponCode?: string;
}

export type CreateOrderReq = Omit<OrderDto, 'id' | 'createdAt'>;
export type OrderSummary = Pick<OrderDto, 'orderId' | 'totalCents'>;
export type PatchOrderReq = Partial<OrderSummary> & { remark?: string };

export enum OrderStatus {
  Pending = 0,
  Paid = 1,
  Cancelled = 'CANCELLED',
}
"#;
    write_fixture(tmp.path(), "src/types/order.ts", dto_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };
    let unit = extractor
        .extract(&ctx, "src/types/order.ts", dto_src)
        .expect("extract DTOs");

    let fields_of = |type_id: &str| -> Vec<String> {
        let node = unit
            .nodes
            .iter()
            .find(|n| {
                n.node_id == type_id && n.kind == NodeKind::TypeContract && n.role == NodeRole::Dto
            })
            .unwrap_or_else(|| panic!("missing DTO node {type_id} in {:?}", unit.nodes));
        let meta: Value = serde_json::from_str(&node.meta_json).expect("DTO meta_json");
        meta["fields"]
            .as_array()
            .expect("fields array")
            .iter()
            .map(|v| v.as_str().unwrap().to_string())
            .collect()
    };

    assert_eq!(
        fields_of("type:OrderDto"),
        vec!["couponCode", "createdAt", "id", "orderId", "totalCents"]
    );
    assert_eq!(
        fields_of("type:CreateOrderReq"),
        vec!["couponCode", "orderId", "totalCents"]
    );
    assert_eq!(
        fields_of("type:OrderSummary"),
        vec!["orderId", "totalCents"]
    );
    assert_eq!(
        fields_of("type:PatchOrderReq"),
        vec!["orderId", "remark", "totalCents"]
    );

    let enum_node = unit
        .nodes
        .iter()
        .find(|n| n.node_id == "enum:OrderStatus")
        .expect("missing enum:OrderStatus");
    assert_eq!(enum_node.kind, NodeKind::EnumType);
    assert_eq!(enum_node.role, NodeRole::EnumDef);
}

#[test]
fn test_vitest_tests_target_and_crlf_chinese_utf8_line_offsets() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "tsconfig.json",
        r#"{ "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } } }"#,
    );
    write_fixture(
        tmp.path(),
        "src/api/order.ts",
        "export function payOrder(id: string) { return fetch('/api/orders/pay'); }\n",
    );
    write_fixture(tmp.path(), "src/api/index.ts", "export * from './order';\n");

    let test_src = concat!(
        "// 第一行：订单优惠券支付回归测试（多字节 UTF-8 + CRLF）\r\n",
        "import { describe, it, expect } from 'vitest';\r\n",
        "import { payOrder } from '@/api';\r\n",
        "\r\n",
        "describe('订单支付模块', () => {\r\n",
        "  it('校验满减优惠券并调用支付接口', async () => {\r\n",
        "    const res = await payOrder('ORD-888');\r\n",
        "    expect(res).toBeDefined();\r\n",
        "  });\r\n",
        "});\r\n",
    );
    write_fixture(tmp.path(), "src/api/order.spec.ts", test_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };

    let test_unit = extractor
        .extract(&ctx, "src/api/order.spec.ts", test_src)
        .expect("extract vitest spec");

    let test_node = test_unit
        .nodes
        .iter()
        .find(|n| {
            n.kind == NodeKind::TestCase && n.role == NodeRole::TestSuite && n.start_line == 6
        })
        .unwrap_or_else(|| {
            panic!(
                "Expected TestCase node on CRLF line 6 without UTF-8 drift, got: {:?}",
                test_unit.nodes
            )
        });
    assert_eq!(test_node.end_line, 9);
    assert!(
        test_unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::TestsTarget && e.dst_id == "file:src/api/order.ts"
        }),
        "Vitest spec importing from @/api barrel must emit TESTS_TARGET -> file:src/api/order.ts, got: {:?}",
        test_unit.edges
    );

    // Verify extract_script_block shifts CRLF + multi-byte UTF-8 lines by line_offset
    let sfc_script = concat!(
        "// 脚本首行：中文多字节字符 🧾\r\n",
        "import { invoke } from '@tauri-apps/api/core';\r\n",
        "export async function confirmPay() {\r\n",
        "  return invoke('confirm_pay', { 备注: '加急订单', orderId: '1' });\r\n",
        "}\r\n",
    );
    let shifted_unit = extractor
        .extract_script_block(&ctx, "src/views/Order.vue", sfc_script, 30, "mp-weixin")
        .expect("extract_script_block with CRLF + Chinese + line_offset");
    let invoke_node = shifted_unit
        .nodes
        .iter()
        .find(|n| n.kind == NodeKind::FeCall)
        .expect("FeCall node in shifted script block");
    assert_eq!(invoke_node.start_line, 34);
    assert_eq!(invoke_node.end_line, 34);
    assert_eq!(invoke_node.platform_tag, "mp-weixin");

    // Hostile Iron Law II input: >300-char multiline call with URL strings ("http://..."), "//" comments,
    // nested lambdas containing ';', and non-exported intermediate wrapper inside http.ts
    fn assert_send_sync<T: Send + Sync>() {}
    assert_send_sync::<TsModuleResolver>();
    assert_send_sync::<TsContractsExtractor>();

    write_fixture(
        tmp.path(),
        "src/utils/hostile_http.ts",
        r#"import axios from 'axios';
const client = axios.create({ baseURL: '/api' });
// Non-exported intermediate helper with URL string in comment http://internal.local:9000/v1
function internalSend(cfg: { url: string; method: string; data?: unknown }) {
  return client.request(cfg);
}
export const postHostile = (url: string, data?: unknown) => internalSend({ url, method: 'POST', data });
"#,
    );
    let hostile_caller = concat!(
        "import { postHostile } from '@/utils/hostile_http';\n",
        "export async function runHostileOrder() {\n",
        "  return postHostile(\n",
        "    '/orders/batch-audit', // inline comment after URL Beside https://cdn.example.com//asset.js\n",
        "    {\n",
        "      callbackUrl: 'https://notify.example.com/hook?mode=1;retry=2',\n",
        "      items: [1, 2, 3].map((x) => { const y = x * 10; return y + 1; }),\n",
        "      extraNote: '超过三百字符的跨行复杂表达式与嵌套分号箭头函数及中文多字节校验字段',\n",
        "      auditTag: '//not-a-comment//still-string',\n",
        "    }\n",
        "  );\n",
        "}\n",
    );
    assert!(hostile_caller.len() > 300);
    write_fixture(tmp.path(), "src/api/hostile.ts", hostile_caller);

    let hostile_resolver =
        Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover hostile"));
    let hostile_ext = TsContractsExtractor::new(hostile_resolver);
    let hostile_unit = hostile_ext
        .extract(&ctx, "src/api/hostile.ts", hostile_caller)
        .expect("extract hostile >300-char multiline call");
    let hostile_edge = hostile_unit
        .edges
        .iter()
        .find(|e| e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:POST:/api/orders/batch-audit")
        .expect("Non-exported intermediate 2-hop wrapper with >300-char multiline args must emit CALLS_HTTP");
    let hmeta: Value = serde_json::from_str(&hostile_edge.meta_json).unwrap();
    assert_eq!(
        hmeta["payload_fields"],
        serde_json::json!(["auditTag", "callbackUrl", "extraNote", "items"])
    );
}

fn write_fixture_bytes(root: &Path, rel: &str, bytes: &[u8]) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create fixture parent dir");
    }
    fs::write(full, bytes).expect("write raw byte fixture");
}

#[test]
fn test_root_only_blocks_sibling_prefix_and_mid_codepoint_utf8_paths() {
    let outer = tempfile::tempdir().expect("outer tempdir");

    // 1. ASCII sibling sharing repo_root prefix: `app` vs `app-peer/src/secret.ts`
    let app_root = outer.path().join("app");
    let peer_root = outer.path().join("app-peer");
    write_fixture(&app_root, "src/index.ts", "export const ok = 1;\n");
    write_fixture(&app_root, "src/local.ts", "export const localVal = 2;\n");
    write_fixture(&peer_root, "src/secret.ts", "export const leaked = 999;\n");

    let resolver = TsModuleResolver::discover(&app_root).expect("discover app");
    assert_eq!(
        resolver.resolve_import("src/index.ts", "./local"),
        Some("src/local.ts".to_string())
    );
    assert_eq!(
        resolver.resolve_import("src/index.ts", "../../app-peer/src/secret"),
        None,
        "Sibling directory sharing ASCII prefix `app-peer` must NOT bypass root-only guard"
    );
    assert_eq!(
        resolver.resolve_import("../app-peer/src/secret.ts", "./secret"),
        None,
        "`from_rel` containing `..` parent traversal must be rejected"
    );

    // 2. Non-ASCII UTF-8 mid-codepoint boundary: `ab` (2 ASCII bytes after parent sep) vs `a订单`
    // (`'a'` is 1 byte, `'订'` is 3 UTF-8 bytes — byte index `root.len()` falls mid-codepoint inside `'订'`).
    let utf8_short_root = outer.path().join("ab");
    let utf8_mid_peer = outer.path().join("a订单");
    write_fixture(&utf8_short_root, "src/index.ts", "export const x = 1;\n");
    write_fixture(&utf8_mid_peer, "secret.ts", "export const y = 2;\n");

    let short_resolver = TsModuleResolver::discover(&utf8_short_root).expect("discover ab");
    assert_eq!(
        short_resolver.resolve_import("src/index.ts", "../../a订单/secret"),
        None,
        "Mid-codepoint UTF-8 sibling path must return None without panicking"
    );

    // 3. Non-ASCII UTF-8 root with non-ASCII sibling sharing CJK prefix: `应用-订` vs `应用-订单`
    let cjk_root = outer.path().join("应用-订");
    let cjk_peer = outer.path().join("应用-订单");
    write_fixture(&cjk_root, "src/index.ts", "export const a = 1;\n");
    write_fixture(&cjk_root, "src/helper.ts", "export const b = 2;\n");
    write_fixture(&cjk_peer, "src/secret.ts", "export const c = 3;\n");

    let cjk_resolver = TsModuleResolver::discover(&cjk_root).expect("discover CJK root");
    assert_eq!(
        cjk_resolver.resolve_import("src/index.ts", "./helper"),
        Some("src/helper.ts".to_string())
    );
    assert_eq!(
        cjk_resolver.resolve_import("src/index.ts", "../../应用-订单/src/secret"),
        None,
        "CJK sibling prefix `应用-订单` vs `应用-订` must return None without panicking"
    );
}

#[test]
fn test_react_jsx_elements_fragments_and_class_declarations_extract_contracts() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "tsconfig.json",
        r#"{ "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } } }"#,
    );
    write_fixture(
        tmp.path(),
        "src/api/order.ts",
        r#"import axios from 'axios';
export interface OrderResp { orderId: string; ok: boolean; }
const api = axios.create({ baseURL: '/api' });
export const payOrder = (orderId: string, coupon: string) =>
  api.post<OrderResp>('/orders/pay', { orderId, coupon });
export const cancelOrder = (orderId: string, reason: string) =>
  api.post('/orders/cancel', { orderId, reason });
"#,
    );
    write_fixture(
        tmp.path(),
        "src/stores/order.ts",
        r#"import { defineStore } from 'pinia';
export const useOrderStore = defineStore('order', {
  state: () => ({ totalCents: 100, couponCode: '' }),
  actions: { applyCoupon(c: string) { this.couponCode = c; } },
});
"#,
    );
    write_fixture(
        tmp.path(),
        "src/stores/cart.ts",
        r#"import { create } from 'zustand';
export const useCartStore = create<{ count: number; reset: () => void }>((set) => ({
  count: 1,
  reset: () => set({ count: 0 }),
}));
"#,
    );

    let tsx_src = r#"import { invoke } from '@tauri-apps/api/core';
import { payOrder, cancelOrder, type OrderResp } from '@/api/order';
import { useOrderStore } from '@/stores/order';
import { useCartStore } from '@/stores/cart';

export class OrderServiceClient {
  initialSnap = useCartStore.getState();

  async cancelFromClass(orderId: string) {
    useCartStore.setState({ count: 0 });
    await cancelOrder(orderId, 'customer_abort');
    return invoke('class_cancel_order', { orderId, source: 'class_method' });
  }
}

export default function OrderCheckoutPanel(props: { extra?: Record<string, unknown> }) {
  const orderStore = useOrderStore();
  return (
    <>
      <section {...props.extra} data-coupon={orderStore.couponCode}>
        <span className="price">{orderStore.totalCents}</span>
        <button
          onClick={async () => {
            orderStore.applyCoupon('REACT20');
            await payOrder('ORD-9', orderStore.couponCode);
            await invoke<OrderResp>('jsx_submit_order', { userId: 'u1', channel: 'tsx' });
          }}
        >
          Confirm
        </button>
      </section>
    </>
  );
}
"#;
    write_fixture(tmp.path(), "src/components/OrderCheckoutPanel.tsx", tsx_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };

    let unit = extractor
        .extract(&ctx, "src/components/OrderCheckoutPanel.tsx", tsx_src)
        .expect("extract TSX component + ClassDeclaration");

    // JSX store reads & writes
    assert!(
        unit.edges
            .iter()
            .any(|e| e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:order"),
        "JSX attribute/child expression reading orderStore must emit READS_STORE, got: {:?}",
        unit.edges
    );
    assert!(
        unit.edges
            .iter()
            .any(|e| e.relation == EdgeRelation::WritesStore && e.dst_id == "store:order"),
        "JSX onClick handler calling orderStore.applyCoupon must emit WRITES_STORE, got: {:?}",
        unit.edges
    );
    // Class property/method store reads & writes
    assert!(
        unit.edges
            .iter()
            .any(|e| e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:useCartStore"),
        "Class property initializer reading useCartStore.getState() must emit READS_STORE"
    );
    assert!(
        unit.edges
            .iter()
            .any(|e| e.relation == EdgeRelation::WritesStore && e.dst_id == "store:useCartStore"),
        "Class method calling useCartStore.setState(...) must emit WRITES_STORE"
    );

    // JSX + Class HTTP calls
    assert!(
        unit.edges.iter().any(
            |e| e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:POST:/api/orders/pay"
        ),
        "JSX onClick calling payOrder(...) must emit CALLS_HTTP -> api:POST:/api/orders/pay"
    );
    assert!(
        unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:POST:/api/orders/cancel"
        }),
        "ClassDeclaration method calling cancelOrder(...) must emit CALLS_HTTP -> api:POST:/api/orders/cancel"
    );

    // JSX + Class Tauri invokes
    let jsx_tauri = unit
        .edges
        .iter()
        .find(|e| {
            e.relation == EdgeRelation::TauriInvoke && e.dst_id == "tauri_cmd:jsx_submit_order"
        })
        .expect("JSX onClick invoke<OrderResp>('jsx_submit_order') must emit TAURI_INVOKE");
    let jsx_meta: Value = serde_json::from_str(&jsx_tauri.meta_json).unwrap();
    assert_eq!(
        jsx_meta["arg_keys"],
        serde_json::json!(["channel", "userId"])
    );
    assert!(unit.edges.iter().any(|e| {
        e.src_id == jsx_tauri.src_id
            && e.relation == EdgeRelation::ReturnsType
            && e.dst_id == "type:OrderResp"
    }));

    let cls_tauri = unit
        .edges
        .iter()
        .find(|e| {
            e.relation == EdgeRelation::TauriInvoke && e.dst_id == "tauri_cmd:class_cancel_order"
        })
        .expect("Class method invoke('class_cancel_order') must emit TAURI_INVOKE");
    let cls_meta: Value = serde_json::from_str(&cls_tauri.meta_json).unwrap();
    assert_eq!(
        cls_meta["arg_keys"],
        serde_json::json!(["orderId", "source"])
    );
}

#[test]
fn test_export_default_axios_instances_method_calls_wrappers_and_stores() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "tsconfig.json",
        r#"{ "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } } }"#,
    );
    write_fixture(
        tmp.path(),
        "vite.config.ts",
        r#"import { defineConfig } from 'vite';
export default defineConfig({
  server: {
    proxy: {
      '/dev-api': {
        target: 'http://localhost:8080',
        rewrite: (p) => p.replace(/^\/dev-api/, '/api'),
      },
    },
  },
});
"#,
    );

    // 1. `const service = axios.create(...); export default service;` + named `export const namedService`
    write_fixture(
        tmp.path(),
        "src/utils/default_request.ts",
        r#"import axios from 'axios';
const service = axios.create({ baseURL: '/dev-api' });
export const namedService = axios.create({ baseURL: '/dev-api' });
export default service;
"#,
    );

    // 2. Default-exported + named wrapper functions calling `.post` / `.get` on default-imported `request`
    write_fixture(
        tmp.path(),
        "src/utils/default_http.ts",
        r#"import request from '@/utils/default_request';
export default async function postViaDefault(url: string, data?: Record<string, unknown>) {
  return await request.post(url, data);
}
export const getViaDefault = (url: string, params?: Record<string, unknown>) =>
  request.get(url, { params });
"#,
    );

    // 3. Default-exported Pinia store
    let default_store_src = r#"import { defineStore } from 'pinia';
export default defineStore('refund', {
  state: () => ({ status: 'idle' }),
  actions: { markDone() { this.status = 'done'; } },
});
"#;
    write_fixture(tmp.path(), "src/stores/refund.ts", default_store_src);

    // 4. Caller exercising direct `.post`/`.get` on default & named axios instances + 2-hop default wrapper + default store
    let caller_src = r#"import request, { namedService } from '@/utils/default_request';
import postViaDefault, { getViaDefault } from '@/utils/default_http';
import useRefundStore from '@/stores/refund';

export async function processRefund(orderId: string, amountCents: number) {
  const refundStore = useRefundStore();
  if (refundStore.status === 'idle') {
    refundStore.markDone();
  }
  await request.post('/orders/refund', { orderId, amountCents });
  await namedService.get('/orders/refund-detail', { params: { orderId }, headers: { 'X-Trace': '1' } });
  await postViaDefault('/orders/appeal', { orderId, reason: 'damaged' });
  return getViaDefault('/orders/appeal-list', { page: 1, pageSize: 20 });
}
"#;
    write_fixture(tmp.path(), "src/views/RefundFlow.ts", caller_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };

    let store_unit = extractor
        .extract(&ctx, "src/stores/refund.ts", default_store_src)
        .expect("extract default store");
    assert!(
        store_unit
            .nodes
            .iter()
            .any(|n| n.kind == NodeKind::Store && n.node_id == "store:refund"),
        "Default-exported defineStore('refund', ...) must emit store:refund node, got: {:?}",
        store_unit.nodes
    );

    let unit = extractor
        .extract(&ctx, "src/views/RefundFlow.ts", caller_src)
        .expect("extract RefundFlow.ts");

    let check_http = |dst: &str, expected_fields: serde_json::Value| {
        let edge = unit
            .edges
            .iter()
            .find(|e| e.relation == EdgeRelation::CallsHttp && e.dst_id == dst)
            .unwrap_or_else(|| panic!("Expected CALLS_HTTP to {dst}, got: {:?}", unit.edges));
        let meta: Value = serde_json::from_str(&edge.meta_json).unwrap();
        assert_eq!(
            meta["payload_fields"], expected_fields,
            "payload_fields mismatch for {dst}"
        );
    };

    check_http(
        "api:POST:/api/orders/refund",
        serde_json::json!(["amountCents", "orderId"]),
    );
    check_http(
        "api:GET:/api/orders/refund-detail",
        serde_json::json!(["orderId"]),
    );
    check_http(
        "api:POST:/api/orders/appeal",
        serde_json::json!(["orderId", "reason"]),
    );
    check_http(
        "api:GET:/api/orders/appeal-list",
        serde_json::json!(["page", "pageSize"]),
    );

    assert!(unit
        .edges
        .iter()
        .any(|e| e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:refund"));
    assert!(unit
        .edges
        .iter()
        .any(|e| e.relation == EdgeRelation::WritesStore && e.dst_id == "store:refund"));
}

#[test]
fn test_lossy_utf8_disk_reads_discover_legacy_gbk_wrappers_env_and_configs() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "tsconfig.json",
        r#"{ "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } } }"#,
    );

    // Raw non-UTF-8 GBK bytes (0xB6 0xA9 0xB5 0xA5 = "订单" in GBK, invalid UTF-8) in .env, vite.config.ts, and wrapper .ts
    let mut env_bytes = b"# ".to_vec();
    env_bytes.extend_from_slice(&[0xB6, 0xA9, 0xB5, 0xA5]);
    env_bytes.extend_from_slice(b"\nVITE_BASE_API=/legacy-api\n");
    write_fixture_bytes(tmp.path(), ".env", &env_bytes);

    let mut vite_bytes = b"// ".to_vec();
    vite_bytes.extend_from_slice(&[0xB6, 0xA9, 0xB5, 0xA5]);
    vite_bytes.extend_from_slice(
        br#"
export default {
  server: {
    proxy: {
      '/legacy-api': {
        target: 'http://localhost:8080',
        rewrite: (p) => p.replace(/^\/legacy-api/, '/api'),
      },
    },
  },
};
"#,
    );
    write_fixture_bytes(tmp.path(), "vite.config.ts", &vite_bytes);

    let mut wrapper_bytes = b"// GBK legacy comment: ".to_vec();
    wrapper_bytes.extend_from_slice(&[0xB6, 0xA9, 0xB5, 0xA5, 0xBC, 0xC6, 0xCB, 0xE3]);
    wrapper_bytes.extend_from_slice(
        br#"
import axios from 'axios';
const legacyClient = axios.create({ baseURL: import.meta.env.VITE_BASE_API });
export function postLegacy(url: string, data?: Record<string, unknown>) {
  return legacyClient.post(url, data);
}
"#,
    );
    write_fixture_bytes(tmp.path(), "src/utils/legacy_gbk.ts", &wrapper_bytes);

    let caller_src = r#"import { postLegacy } from '@/utils/legacy_gbk';
export function syncLegacyOrder(orderId: string) {
  return postLegacy('/orders/legacy-sync', { orderId });
}
"#;
    write_fixture(tmp.path(), "src/api/legacy_caller.ts", caller_src);

    let resolver = Arc::new(
        TsModuleResolver::discover(tmp.path())
            .expect("discover must decode non-UTF-8 GBK files lossily without failing"),
    );
    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };
    let unit = extractor
        .extract(&ctx, "src/api/legacy_caller.ts", caller_src)
        .expect("extract caller of GBK wrapper");

    assert!(
        unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::CallsHttp && e.dst_id == "api:POST:/api/orders/legacy-sync"
        }),
        "Non-UTF-8 GBK wrapper + .env + vite.config.ts must still resolve and rewrite to api:POST:/api/orders/legacy-sync, got: {:?}",
        unit.edges
    );
}

#[test]
fn test_minified_files_pruned_across_supports_discover_and_resolve_import() {
    let tmp = tempfile::tempdir().expect("tempdir");
    for ext in [
        "min.js", "min.mjs", "min.cjs", "min.ts", "min.tsx", "min.jsx",
    ] {
        write_fixture(
            tmp.path(),
            &format!("src/vendor/sdk.{ext}"),
            "import axios from 'axios'; export const bad = axios.create({ baseURL: '/polluted' });\n",
        );
    }
    write_fixture(tmp.path(), "src/app.ts", "export const clean = 1;\n");

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(Arc::clone(&resolver));

    for ext in [
        "min.js", "min.mjs", "min.cjs", "min.ts", "min.tsx", "min.jsx",
    ] {
        let rel = format!("src/vendor/sdk.{ext}");
        assert!(
            !extractor.supports(&rel),
            "LanguageExtractor::supports must reject minified file {rel}"
        );
        assert_eq!(
            resolver.resolve_import("src/app.ts", &format!("./vendor/sdk.{ext}")),
            None,
            "resolve_import must reject minified target ./vendor/sdk.{ext}"
        );
    }
    assert_eq!(
        resolver.resolve_import("src/app.ts", "./vendor/sdk.min"),
        None,
        "Extensionless import resolving to sdk.min.* must also be rejected"
    );
    assert_eq!(
        resolver.rewrite_client_url("/orders/check"),
        "/orders/check",
        "Minified files must not pollute discovered default_base_url"
    );
}

#[test]
fn test_frontend_app_with_mock_server_dev_deps_is_not_node_server_pkg() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "package.json",
        r#"{
  "name": "react-shop-with-mock-express",
  "dependencies": {
    "react": "^19.0.0",
    "react-dom": "^19.0.0",
    "react-router-dom": "^7.1.0"
  },
  "devDependencies": {
    "express": "^4.21.0",
    "koa": "^2.15.0"
  }
}"#,
    );
    let routes_src = r#"import OrdersView from '../views/OrdersView';
export const routes = [
  { path: '/orders', name: 'Orders', element: <OrdersView /> },
];
"#;
    write_fixture(tmp.path(), "src/router/routes.tsx", routes_src);
    write_fixture(
        tmp.path(),
        "src/views/OrdersView.tsx",
        "export default function OrdersView() { return <div>Orders</div>; }\n",
    );

    assert!(
        !detect_is_node_server_pkg(tmp.path()),
        "Frontend React/Vue repo with express/koa in devDependencies must NOT be classified as pure Node server"
    );

    let ctx = RepoContext::new("", tmp.path());
    assert!(!ctx.is_node_server_pkg);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(resolver);

    let router_unit = extractor
        .extract(&ctx, "src/router/routes.tsx", routes_src)
        .expect("extract routes.tsx");
    assert!(
        router_unit
            .nodes
            .iter()
            .any(|n| n.kind == NodeKind::Component && n.role == NodeRole::FePage),
        "Frontend router in mocked app must emit FePage route component, got: {:?}",
        router_unit.nodes
    );

    let view_unit = extractor
        .extract(
            &ctx,
            "src/views/OrdersView.tsx",
            "export default function OrdersView() { return <div>Orders</div>; }\n",
        )
        .expect("extract OrdersView.tsx");
    assert!(view_unit
        .nodes
        .iter()
        .any(|n| n.kind == NodeKind::File && n.role == NodeRole::FePage));
}

#[test]
fn test_external_urls_preserved_fetch_isolated_from_axios_base_and_same_file_env_baseurl() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(tmp.path(), ".env", "VITE_BASE_API=/dev-api\n");
    write_fixture(
        tmp.path(),
        "vite.config.ts",
        r#"export default {
  server: {
    proxy: {
      '/dev-api': {
        target: 'http://localhost:8080',
        rewrite: (p) => p.replace(/^\/dev-api/, '/api'),
      },
    },
  },
};
"#,
    );
    // Unrelated axios.create with baseURL in another file
    write_fixture(
        tmp.path(),
        "src/utils/other_client.ts",
        "import axios from 'axios';\nexport const other = axios.create({ baseURL: '/dev-api' });\n",
    );

    let mixed_src = r#"import axios from 'axios';

const sameFileClient = axios.create({
  baseURL: import.meta.env.VITE_BASE_API,
});

export async function runMixedCalls(syncId: string, amount: number) {
  // 1. Same-file axios.create using .env VITE_BASE_API (/dev-api -> /api)
  await sameFileClient.post('/orders/sync', { syncId });

  // 2. Native fetch('/health') must NOT inherit Axios baseURL (/dev-api -> /api)
  await fetch('/health');

  // 3. Native fetch('/dev-api/ready') DOES apply Vite dev proxy (/dev-api -> /api)
  await fetch('/dev-api/ready');

  // 4. External http(s):// and // URLs must skip both baseURL prepending and dev-proxy rewrites
  await fetch('https://api.stripe.com/v1/charges?currency=usd', {
    method: 'POST',
    body: { amount },
  });
  await sameFileClient.get('https://s3.amazonaws.com/my-bucket/invoices/2026?sig=abc');
  await fetch('//cdn.example.com/assets/config.json#v2');
}
"#;
    write_fixture(tmp.path(), "src/api/mixed.ts", mixed_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    assert_eq!(
        resolver.rewrite_client_url("https://api.stripe.com/v1/charges?currency=usd"),
        "https://api.stripe.com/v1/charges",
        "External https:// URL must not have host stripped or local baseURL prepended"
    );
    assert_eq!(
        resolver.rewrite_client_url("//cdn.example.com/assets/config.json#v2"),
        "//cdn.example.com/assets/config.json",
        "Protocol-relative //host URL must preserve origin"
    );

    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };
    let unit = extractor
        .extract(&ctx, "src/api/mixed.ts", mixed_src)
        .expect("extract mixed.ts");

    let http_dsts: Vec<&str> = unit
        .edges
        .iter()
        .filter(|e| e.relation == EdgeRelation::CallsHttp)
        .map(|e| e.dst_id.as_str())
        .collect();

    assert!(
        http_dsts.contains(&"api:POST:/api/orders/sync"),
        "Same-file axios.create with import.meta.env.VITE_BASE_API must resolve .env + Vite proxy to api:POST:/api/orders/sync, got: {http_dsts:?}"
    );
    assert!(
        http_dsts.contains(&"api:GET:/health") && !http_dsts.contains(&"api:GET:/api/health"),
        "Native fetch('/health') must NOT inherit Axios baseURL, got: {http_dsts:?}"
    );
    assert!(
        http_dsts.contains(&"api:GET:/api/ready"),
        "Native fetch('/dev-api/ready') must still apply Vite proxy rewrite, got: {http_dsts:?}"
    );
    assert!(
        http_dsts.contains(&"api:POST:https://api.stripe.com/v1/charges")
            && !http_dsts.contains(&"api:POST:/api/v1/charges")
            && !http_dsts.contains(&"api:POST:/v1/charges"),
        "External Stripe URL must preserve https://api.stripe.com origin, got: {http_dsts:?}"
    );
    assert!(
        http_dsts.contains(&"api:GET:https://s3.amazonaws.com/my-bucket/invoices/2026"),
        "External URL passed to axios.create instance must also skip baseURL prepending, got: {http_dsts:?}"
    );
    assert!(
        http_dsts.contains(&"api:GET://cdn.example.com/assets/config.json"),
        "Protocol-relative // URL must preserve //cdn.example.com origin, got: {http_dsts:?}"
    );
}

#[test]
fn test_multi_statement_http_wrappers_do_not_shadow_on_preceding_local_calls() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "tsconfig.json",
        r#"{ "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } } }"#,
    );
    write_fixture(
        tmp.path(),
        "vite.config.ts",
        r#"export default {
  server: {
    proxy: {
      '/dev-api': {
        target: 'http://localhost:8080',
        rewrite: (p) => p.replace(/^\/dev-api/, '/api'),
      },
    },
  },
};
"#,
    );
    write_fixture(
        tmp.path(),
        "src/utils/request.ts",
        r#"import axios from 'axios';
const service = axios.create({ baseURL: '/dev-api' });
export default service;
"#,
    );
    write_fixture(
        tmp.path(),
        "src/utils/multi_stmt_http.ts",
        r#"import request from '@/utils/request';

export async function authedPost(url: string, data?: Record<string, unknown>) {
  const token = localStorage.getItem('token');
  const res = await request.post(url, data, { headers: { Authorization: token } });
  return res.data;
}

export function timedPost(url: string, data?: Record<string, unknown>) {
  const ts = Date.now();
  return request.post(url, data);
}

export async function tryWrappedPut(url: string, data?: Record<string, unknown>) {
  try {
    const traceId = crypto.randomUUID();
    console.debug('trace', traceId);
    return (await request.put(url, data)).data;
  } catch (err) {
    console.error(err);
    throw err;
  }
}

export function chainedDelete(url: string, params?: Record<string, unknown>) {
  console.info('deleting', url);
  return request.delete(url, { params }).then((r) => r.data);
}
"#,
    );

    let caller_src = r#"import { authedPost, timedPost, tryWrappedPut, chainedDelete } from '@/utils/multi_stmt_http';

export async function runMultiStmtFlows(orderId: string, couponCode: string) {
  await authedPost('/orders/authed-pay', { orderId, couponCode });
  await timedPost('/orders/timed-confirm', { orderId });
  await tryWrappedPut('/orders/try-update', { orderId, status: 'PAID' });
  return chainedDelete('/orders/chained-remove', { orderId, force: true });
}
"#;
    write_fixture(tmp.path(), "src/views/MultiStmtCaller.ts", caller_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let extractor = TsContractsExtractor::new(resolver);
    let ctx = RepoContext {
        repo_alias: "",
        repo_root: tmp.path(),
        is_node_server_pkg: false,
    };
    let unit = extractor
        .extract(&ctx, "src/views/MultiStmtCaller.ts", caller_src)
        .expect("extract MultiStmtCaller.ts");

    let assert_call = |dst: &str, expected_fields: serde_json::Value| {
        let edge = unit
            .edges
            .iter()
            .find(|e| e.relation == EdgeRelation::CallsHttp && e.dst_id == dst)
            .unwrap_or_else(|| panic!("Expected CALLS_HTTP to {dst}, got: {:?}", unit.edges));
        let meta: Value = serde_json::from_str(&edge.meta_json).unwrap();
        assert_eq!(
            meta["payload_fields"], expected_fields,
            "payload_fields mismatch on {dst}"
        );
    };

    assert_call(
        "api:POST:/api/orders/authed-pay",
        serde_json::json!(["couponCode", "orderId"]),
    );
    assert_call(
        "api:POST:/api/orders/timed-confirm",
        serde_json::json!(["orderId"]),
    );
    assert_call(
        "api:PUT:/api/orders/try-update",
        serde_json::json!(["orderId", "status"]),
    );
    assert_call(
        "api:DELETE:/api/orders/chained-remove",
        serde_json::json!(["force", "orderId"]),
    );
}
