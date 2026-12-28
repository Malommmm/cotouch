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

    write_fixture(
        &root,
        "src/api/index.ts",
        "export * from './order';\n",
    );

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
        checkout_unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:order"
        }),
        "Auto-imported useOrderStore property read must emit READS_STORE -> store:order, got: {:?}",
        checkout_unit.edges
    );
    assert!(
        checkout_unit.edges.iter().any(|e| {
            e.relation == EdgeRelation::WritesStore && e.dst_id == "store:order"
        }),
        "Auto-imported useOrderStore action call must emit WRITES_STORE -> store:order, got: {:?}",
        checkout_unit.edges
    );
    assert!(checkout_unit.edges.iter().any(|e| {
        e.relation == EdgeRelation::ReadsStore && e.dst_id == "store:useCartStore"
    }));
    assert!(checkout_unit.edges.iter().any(|e| {
        e.relation == EdgeRelation::WritesStore && e.dst_id == "store:useCartStore"
    }));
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
                ("src/api/order.ts".into(), dummy_digest.clone(), order_api_unit),
                ("src/stores/order.ts".into(), dummy_digest.clone(), pinia_unit),
                ("src/stores/cart.ts".into(), dummy_digest.clone(), zustand_unit),
                ("src/views/Checkout.tsx".into(), dummy_digest.clone(), checkout_unit),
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
        .find(|n| n.kind == NodeKind::TestCase && n.role == NodeRole::TestSuite && n.start_line == 6)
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

    let hostile_resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover hostile"));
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
