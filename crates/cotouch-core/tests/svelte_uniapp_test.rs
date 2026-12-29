use std::fs;
use std::path::Path;
use std::time::{Duration, Instant};

use cotouch_core::extractors::{
    uniapp::{parse_platform_map, resolve_platform_for_span},
    LanguageExtractor, RepoContext, SvelteRegionExtractor, TsContractsExtractor, TsModuleResolver,
    VueTsxRegionExtractor,
};
use cotouch_core::schema::{ChecklistSeverity, EdgeRelation, NodeKind, NodeRole, RegionKind};
use cotouch_core::slicer::slice_region;
use cotouch_core::{index_workspace, run_check, CheckOptions, Store};
use rusqlite::params;
use std::sync::Arc;

fn write_file(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dir");
    }
    fs::write(full, content).expect("write file");
}

fn build_2500_line_svelte5_order_page() -> String {
    let mut lines: Vec<String> = Vec::with_capacity(2600);
    lines.push("<script context=\"module\" lang=\"ts\">".into());
    lines.push("  export const ORDER_PAGE_VERSION = '5.0';".into());
    lines.push("</script>".into());
    lines.push(String::new());
    lines.push("<script lang=\"ts\">".into());
    lines.push("  import { invoke } from '@tauri-apps/api/core';".into());
    lines.push("  import { onMount } from 'svelte';".into());
    lines.push(String::new());
    lines.push("  let { tenantId = 'T1' }: { tenantId?: string } = $props();".into());
    lines.push("  let step = $state(2);".into());
    lines.push("  let form = $state({ couponCode: '', rows: [] as string[] });".into());
    lines.push("  let rawItems = $state.raw([] as string[]);".into());
    lines.push("  let discount = $derived(form.couponCode ? 10 : 0);".into());
    lines.push(
        "  let summary = $derived.by(() => `${tenantId}:${discount}:${rawItems.length}`);".into(),
    );
    lines.push(String::new());
    lines.push("  $effect(() => {".into());
    lines.push("    void summary;".into());
    lines.push("  });".into());
    lines.push(String::new());
    lines.push("  onMount(() => {".into());
    lines.push("    step = 2;".into());
    lines.push("  });".into());
    lines.push(String::new());

    // Add 14 unrelated handlers (~60 lines each -> ~840 lines)
    for i in 1..=14 {
        lines.push(format!("  async function handleUnrelatedPanel{i}() {{"));
        lines.push(format!("    let acc{i} = 0;"));
        for k in 1..=55 {
            lines.push(format!("    acc{i} += {k}; // 面板 {i} 辅助计算步骤 {k}"));
        }
        lines.push(format!("    return acc{i};"));
        lines.push("  }".into());
        lines.push(String::new());
    }

    lines.push("  async function applyCoupon() {".into());
    lines.push("    return invoke('apply_coupon', { couponCode: form.couponCode });".into());
    lines.push("  }".into());
    lines.push("</script>".into());
    lines.push(String::new());

    // Markup with {#if step === 2}, {#each ...}, unrelated dialogs (~900 lines), and target coupon form
    lines.push("{#if step === 1}".into());
    lines.push("  <section class=\"step-one\">".into());
    for i in 1..=40 {
        lines.push(format!(
            "    <p class=\"step1-note\">第一步提示信息 #{i}</p>"
        ));
    }
    lines.push("  </section>".into());
    lines.push("{:else if step === 2}".into());
    lines.push("  <form id=\"couponForm\" class=\"coupon-panel\">".into());
    lines.push("    <input name=\"couponCode\" bind:value={form.couponCode} placeholder=\"输入优惠券码\" />".into());
    lines.push("    <span class=\"coupon-discount\">{discount}</span>".into());
    lines.push("    <button type=\"button\" onclick={applyCoupon}>核销优惠券</button>".into());
    lines.push("  </form>".into());
    lines.push("{/if}".into());
    lines.push(String::new());

    for d in 1..=10 {
        lines.push(format!(
            "<dialog id=\"unrelatedDialog{d}\" class=\"unrelated-dlg\">"
        ));
        lines.push("  {#each form.rows as row, idx (row)}".into());
        lines.push(format!("    <div>无关弹窗 {d} 行 {{idx}}</div>"));
        for r in 1..=80 {
            lines.push(format!(
                "    <p class=\"unrelated-line\">无关内容 {d}-{r}</p>"
            ));
        }
        lines.push("  {/each}".into());
        lines.push(format!(
            "  <button onclick={{handleUnrelatedPanel{d}}}>保存{d}</button>"
        ));
        lines.push("</dialog>".into());
    }
    lines.push(String::new());

    lines.push("<style>".into());
    lines.push(".coupon-panel { padding: 12px; }".into());
    let mut css_idx = 1usize;
    while lines.len() < 2520 {
        lines.push(format!(".filler-card-{css_idx} {{"));
        lines.push(format!("  margin: {}px;", (css_idx % 8) + 2));
        lines.push("}".into());
        css_idx += 1;
    }
    lines.push(".coupon-discount { color: #d93026; }".into());
    lines.push("</style>".into());

    let mut out = lines.join("\r\n");
    out.push_str("\r\n");
    out
}

fn node_exists(store: &Store, node_id: &str, kind: NodeKind, role: Option<NodeRole>) -> bool {
    match role {
        Some(r) => {
            store
                .conn()
                .query_row(
                    "SELECT COUNT(*) FROM nodes WHERE node_id = ?1 AND kind = ?2 AND role = ?3",
                    params![node_id, kind, r],
                    |row| row.get::<_, i64>(0),
                )
                .expect("query node")
                > 0
        }
        None => {
            store
                .conn()
                .query_row(
                    "SELECT COUNT(*) FROM nodes WHERE node_id = ?1 AND kind = ?2",
                    params![node_id, kind],
                    |row| row.get::<_, i64>(0),
                )
                .expect("query node")
                > 0
        }
    }
}

#[test]
fn test_svelte5_runes_slice_and_uniapp_ifdef_pages_json_contracts() {
    // --- Part 1: 2,500-line OrderPage.svelte with Svelte 5 Runes + Tauri TAURI_ARG_MISMATCH ---
    let svelte_ws = tempfile::tempdir().expect("svelte tempdir");
    let svelte_root = svelte_ws.path();
    write_file(
        svelte_root,
        "package.json",
        r#"{"name":"tauri-svelte-shop","dependencies":{"svelte":"^5.0.0","@tauri-apps/api":"^2.0.0"}}"#,
    );
    write_file(
        svelte_root,
        "src-tauri/src/lib.rs",
        r#"#[tauri::command]
pub fn apply_coupon(coupon_code: String, tenant_id: String) -> Result<i32, String> {
    Ok(10)
}
"#,
    );
    let svelte_rel = "src/routes/OrderPage.svelte";
    let svelte_src = build_2500_line_svelte5_order_page();
    let orig_lines: Vec<&str> = svelte_src.lines().collect();
    assert!(
        orig_lines.len() >= 2500,
        "expected >= 2500 lines, got {}",
        orig_lines.len()
    );
    write_file(svelte_root, svelte_rel, &svelte_src);

    let svelte_store = index_workspace(svelte_root, &[]).expect("index svelte workspace");
    let t0 = Instant::now();
    let bundle = slice_region(svelte_root, &svelte_store, svelte_rel, Some("coupon"), 2)
        .expect("slice OrderPage.svelte:coupon");
    let elapsed = t0.elapsed();
    assert!(
        elapsed < Duration::from_millis(30),
        "warm Svelte slice must finish in < 30ms, took {elapsed:?}"
    );
    assert_eq!(bundle.total_file_lines, orig_lines.len());
    for marker in [
        "step-2",
        "$props",
        "onMount",
        ".coupon-discount",
        "applyCoupon",
    ] {
        assert!(
            bundle.skeleton_toc.contains(marker),
            "Svelte skeleton_toc missing '{marker}':\n{}",
            bundle.skeleton_toc
        );
    }
    let joined_code = bundle
        .regions
        .iter()
        .map(|r| r.code.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(
        joined_code.contains("let discount = $derived(form.couponCode ? 10 : 0)"),
        "slice must include coupled $derived region, got:\n{joined_code}"
    );
    assert!(
        joined_code.contains("async function applyCoupon()"),
        "slice must include coupled applyCoupon handler, got:\n{joined_code}"
    );
    assert!(
        !joined_code.contains("handleUnrelatedPanel1"),
        "unrelated handlers must not leak into coupon slice"
    );
    for chunk in &bundle.regions {
        let expected = orig_lines[(chunk.start_line - 1)..chunk.end_line].join("\n");
        assert_eq!(
            chunk.code, expected,
            "1-based CRLF line drift on {} [L{}-L{}]",
            chunk.region_id, chunk.start_line, chunk.end_line
        );
    }

    let chk = run_check(
        svelte_root,
        &svelte_store,
        &CheckOptions {
            all: true,
            git_range: None,
        },
    )
    .expect("run_check on svelte+tauri");
    assert!(
        chk.findings.iter().any(|f| {
            f.severity == ChecklistSeverity::High
                && f.code == "TAURI_ARG_MISMATCH"
                && f.target_file == svelte_rel
        }),
        "run_check must catch TAURI_ARG_MISMATCH on OrderPage.svelte, got: {:?}",
        chk.findings
    );

    // --- Part 2: uni-app pages.json (JSONC + subPackages) + uni.request 2-hop + #ifdef MP-WEIXIN / H5 ---
    let uni_ws = tempfile::tempdir().expect("uniapp tempdir");
    let uni_root = uni_ws.path();
    write_file(
        uni_root,
        "package.json",
        r#"{"name":"uni-shop","dependencies":{"@dcloudio/uni-app":"^3.0.0","vue":"^3.4.0"}}"#,
    );
    write_file(
        uni_root,
        "pages.json",
        r#"{
  // Main pages list (JSONC comment tolerated)
  "pages": [
    {
      "path": "pages/index/index",
      "style": { "navigationBarTitleText": "Home" }
    },
  ],
  /* Subpackages with trailing comma */
  "subPackages": [
    {
      "root": "pages/order",
      "pages": [
        {
          "path": "index",
          "style": { "navigationBarTitleText": "Order Detail" }
        },
        // #ifdef MP-WEIXIN
        {
          "path": "wx-pay",
          "style": { "navigationBarTitleText": "WeChat Pay" }
        },
        // #endif
      ]
    },
  ],
}
"#,
    );
    write_file(
        uni_root,
        "utils/req.ts",
        r#"export function request(url: string, data?: Record<string, unknown>, method = 'POST') {
  return new Promise((resolve, reject) => {
    uni.request({
      url,
      method,
      data,
      success: resolve,
      fail: reject,
    });
  });
}

export function postRequestForm(url: string, data?: Record<string, unknown>) {
  return request(url, data, 'POST');
}
"#,
    );
    write_file(
        uni_root,
        "api/order.ts",
        r#"import { request, postRequestForm } from '../utils/req';

export function payOrder(orderId: string) {
  return request('/api/orders/pay', { orderId });
}

export function submitOrderForm(orderId: string) {
  return postRequestForm('/api/orders/submit', { orderId });
}

// #ifdef H5
export function h5RedirectPay(orderId: string) {
  return uni.request({ url: '/api/orders/h5-pay', method: 'POST', data: { orderId } });
}
// #endif
"#,
    );
    let vue_rel = "pages/order/index.vue";
    write_file(
        uni_root,
        vue_rel,
        r#"<template>
  <view class="order-page">
    <!-- #ifdef MP-WEIXIN -->
    <el-dialog v-model="couponVisible" title="微信优惠券弹窗">
      <input v-model="couponCode" />
    </el-dialog>
    <!-- #endif -->
    <!-- #ifdef H5 || MP-ALIPAY -->
    <section id="webNotice">
      <p>Web / Alipay Notice</p>
    </section>
    <!-- #endif -->
  </view>
</template>
<script setup lang="ts">
import { ref } from 'vue';
const couponVisible = ref(false);
const couponCode = ref('');
// #ifdef H5
fetch('/api/h5/ping');
// #endif
</script>
"#,
    );

    let uni_store = index_workspace(uni_root, &[]).expect("index uniapp workspace");

    // 1. Subpackage + main FePage nodes from JSONC pages.json
    assert!(
        node_exists(
            &uni_store,
            "component:pages.json:route:/pages/index/index",
            NodeKind::Component,
            Some(NodeRole::FePage)
        ),
        "expected main page FePage node"
    );
    assert!(
        node_exists(
            &uni_store,
            "component:pages.json:route:/pages/order/index",
            NodeKind::Component,
            Some(NodeRole::FePage)
        ),
        "expected subPackage FePage node /pages/order/index"
    );
    let wx_page_tag: String = uni_store
        .conn()
        .query_row(
            "SELECT platform_tag FROM nodes WHERE node_id = 'component:pages.json:route:/pages/order/wx-pay'",
            [],
            |r| r.get(0),
        )
        .expect("wx-pay route node");
    assert_eq!(wx_page_tag, "MP-WEIXIN");

    // 2. 1-hop & 2-hop uni.request wrapper CALLS_HTTP edges
    let all_http: Vec<(String, String)> = uni_store
        .conn()
        .prepare(
            "SELECT n.file, e.dst_id FROM edges e JOIN nodes n ON n.node_id = e.src_id
             WHERE e.relation = ?1",
        )
        .expect("prepare")
        .query_map(params![EdgeRelation::CallsHttp], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })
        .expect("query")
        .map(|r| r.unwrap())
        .collect();
    let has_http = |dst: &str| {
        all_http
            .iter()
            .any(|(f, d)| f == "api/order.ts" && d == dst)
    };
    assert!(
        has_http("api:POST:/api/orders/pay"),
        "expected CALLS_HTTP -> api:POST:/api/orders/pay via uni.request wrapper; got {all_http:?}"
    );
    assert!(
        has_http("api:POST:/api/orders/submit"),
        "expected CALLS_HTTP -> api:POST:/api/orders/submit via 2-hop postRequestForm -> request -> uni.request; got {all_http:?}"
    );
    let h5_tag: String = uni_store
        .conn()
        .query_row(
            "SELECT platform_tag FROM nodes WHERE file = 'api/order.ts' AND name = 'POST /api/orders/h5-pay'",
            [],
            |r| r.get(0),
        )
        .expect("h5-pay fe_call node");
    assert_eq!(h5_tag, "H5");

    // 3. Sliced dialog region has platform_tag == "MP-WEIXIN"
    let vue_bundle = slice_region(uni_root, &uni_store, vue_rel, Some("coupon"), 1)
        .expect("slice vue coupon dialog");
    let dialog_chunk = vue_bundle
        .regions
        .iter()
        .find(|r| r.kind == RegionKind::UiModal)
        .expect("coupon UiModal chunk");
    assert_eq!(dialog_chunk.platform_tag, "MP-WEIXIN");

    let web_bundle = slice_region(uni_root, &uni_store, vue_rel, Some("web-notice"), 1)
        .expect("slice web-notice");
    let sec_chunk = web_bundle
        .regions
        .iter()
        .find(|r| r.kind == RegionKind::UiSection)
        .expect("web-notice UiSection chunk");
    assert_eq!(sec_chunk.platform_tag, "H5 || MP-ALIPAY");

    let ping_tag: String = uni_store
        .conn()
        .query_row(
            "SELECT platform_tag FROM nodes WHERE file = 'pages/order/index.vue' AND name = 'GET /api/h5/ping'",
            [],
            |r| r.get(0),
        )
        .expect("vue script #ifdef H5 fetch node");
    assert_eq!(ping_tag, "H5");
}

#[test]
fn test_svelte4_export_let_reactive_and_uniapp_nested_ifdef_wx_request() {
    let ws = tempfile::tempdir().expect("tempdir");
    let root = ws.path();
    let svelte_rel = "src/LegacyCounter.svelte";
    let svelte_src = r#"<script module lang="ts">
  export const UNIT = 'pts';
</script>
<script>
  export let count = 1;
  $: doubled = count * 2;
  $: {
    void doubled;
  }
  function inc() {
    count += 1;
  }
</script>
<section class="counter">
  <span>{doubled}</span>
  <button on:click={inc}>+</button>
</section>
"#;
    write_file(root, svelte_rel, svelte_src);
    let resolver = Arc::new(TsModuleResolver::discover(root).expect("discover"));
    let svelte_ext = SvelteRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));
    assert!(svelte_ext.supports(svelte_rel));
    assert!(!svelte_ext.supports("src/LegacyCounter.min.svelte"));
    let unit = svelte_ext
        .extract(&RepoContext::new("", root), svelte_rel, svelte_src)
        .expect("extract svelte 4");
    assert!(unit
        .regions
        .iter()
        .any(|r| r.region_kind == RegionKind::ComputedWatch && r.label.contains("doubled")));
    assert!(unit
        .regions
        .iter()
        .any(|r| r.region_kind == RegionKind::HandlerFn && r.label == "inc"));
    let skel = unit
        .regions
        .iter()
        .find(|r| r.region_kind == RegionKind::PageSkeleton)
        .expect("skeleton");
    assert!(skel.meta_json.contains("props(count)"));

    // Cold fallback slice_region on unindexed .svelte file
    let empty_store = Store::open_in_memory().expect("empty store");
    let cold = slice_region(root, &empty_store, svelte_rel, Some("doubled"), 1)
        .expect("cold fallback slice .svelte");
    assert!(cold
        .regions
        .iter()
        .any(|r| r.code.contains("$: doubled = count * 2")));

    // Nested #ifdef + #ifndef + wx.request + Vue #ifdef comment containing URL
    let wx_rel = "src/wxApi.ts";
    let wx_src = r#"const docs = "https://example.com/#ifdef";
/* #ifdef APP-PLUS */
wx.request({ url: '/api/wx/login', method: 'POST', data: { code: '1' } });
/* #ifndef H5 */
fetch('/api/native/info');
/* #endif */
/* #endif */
"#;
    write_file(root, wx_rel, wx_src);
    let store = index_workspace(root, &[]).expect("index");
    let wx_tag: String = store
        .conn()
        .query_row(
            "SELECT platform_tag FROM nodes WHERE file = 'src/wxApi.ts' AND name = 'POST /api/wx/login'",
            [],
            |r| r.get(0),
        )
        .expect("wx login node");
    assert_eq!(wx_tag, "APP-PLUS");
    let nested_tag: String = store
        .conn()
        .query_row(
            "SELECT platform_tag FROM nodes WHERE file = 'src/wxApi.ts' AND name = 'GET /api/native/info'",
            [],
            |r| r.get(0),
        )
        .expect("nested native info node");
    assert_eq!(nested_tag, "APP-PLUS && !H5");

    // Partial inner #ifdef must NOT taint outer cross-platform dialog
    let partial_vue = "pages/PartialDialog.vue";
    write_file(
        root,
        partial_vue,
        r#"<template>
  <el-dialog v-model="open" title="Shared">
    <!-- #ifdef MP-WEIXIN -->
    <button>WeChat Only</button>
    <!-- #endif -->
  </el-dialog>
</template>
<script setup lang="ts">
import { ref } from 'vue';
const open = ref(false);
</script>
"#,
    );
    // Svelte #ifdef region propagation
    let svelte_ifdef = "src/WxSvelte.svelte";
    write_file(
        root,
        svelte_ifdef,
        r#"<script lang="ts">
  let open = $state(false);
</script>
<!-- #ifdef MP-WEIXIN -->
<dialog id="wxModal" {open}>
  <span>WeChat Svelte</span>
</dialog>
<!-- #endif -->
"#,
    );
    // Lowercase `subpackages` + JSONC URL string preserved untouched
    write_file(
        root,
        "src/pages.json",
        r#"{
  // lowercase subpackages + URL string with //
  "subpackages": [
    {
      "root": "pkg/demo",
      "pages": [
        { "path": "detail", "style": { "navigationBarTitleText": "https://example.com//ok" } }
      ]
    }
  ]
}
"#,
    );
    let store2 = index_workspace(root, &[]).expect("re-index");
    let partial_bundle =
        slice_region(root, &store2, partial_vue, Some("open"), 1).expect("slice partial dialog");
    let partial_dlg = partial_bundle
        .regions
        .iter()
        .find(|r| r.kind == RegionKind::UiModal)
        .expect("partial UiModal");
    assert_eq!(partial_dlg.platform_tag, "*");

    let svelte_ifdef_bundle =
        slice_region(root, &store2, svelte_ifdef, Some("wx"), 1).expect("slice svelte ifdef");
    let wx_dlg = svelte_ifdef_bundle
        .regions
        .iter()
        .find(|r| r.kind == RegionKind::UiModal)
        .expect("svelte UiModal");
    assert_eq!(wx_dlg.platform_tag, "MP-WEIXIN");

    assert!(
        node_exists(
            &store2,
            "component:src/pages.json:route:/pkg/demo/detail",
            NodeKind::Component,
            Some(NodeRole::FePage)
        ),
        "expected lowercase subpackages FePage node from src/pages.json"
    );

    // Vue extractor still handles standard .vue cleanly
    let vue_ext = VueTsxRegionExtractor::new(Arc::new(TsContractsExtractor::new(Arc::new(
        TsModuleResolver::discover(root).expect("discover"),
    ))));
    assert!(vue_ext.supports("src/a.vue"));
    assert!(!vue_ext.supports("src/a.svelte"));
}

#[test]
fn test_uniapp_ifdef_lexer_ignores_strings_multiline_comments_templates_and_handles_apostrophes() {
    let js_src = [
        r#"const fakeHtml = "<!-- #ifdef MP-WEIXIN -->";"#, // line 1
        r#"const afterFakeHtml = 1;"#,                      // line 2
        r#"const fakeSq = '// #ifdef H5';"#,                // line 3
        r#"const afterFakeSq = 2;"#,                        // line 4
        r#"'a"b'; // #ifdef H5"#,                           // line 5
        r#"const insideRealH5 = 3;"#,                       // line 6
        r#"// #endif"#,                                     // line 7
        r#"/*"#,                                            // line 8
        r#"// #ifdef H5"#,                                  // line 9
        r#"*/"#,                                            // line 10
        r#"const afterBlockComment = 4;"#,                  // line 11
        r#"const tpl = `hello ${`inner`}"#,                 // line 12
        r#"// #ifdef H5"#,                                  // line 13
        r#"end`;"#,                                         // line 14
        r#"const afterTpl = 5;"#,                           // line 15
        r#"<!--"#,                                          // line 16
        r#"// #ifdef H5"#,                                  // line 17
        r#"-->"#,                                           // line 18
        r#"const afterHtmlComment = 6;"#,                   // line 19
        r#"const esc = "a'b"; // #ifdef APP-PLUS"#,         // line 20
        r#"const inApp = 7;"#,                              // line 21
        r#"// #endif"#,                                     // line 22
    ]
    .join("\n");
    let map = parse_platform_map(&js_src);
    assert_eq!(resolve_platform_for_span(&map, 2, 2), "*");
    assert_eq!(resolve_platform_for_span(&map, 4, 4), "*");
    assert_eq!(resolve_platform_for_span(&map, 6, 6), "H5");
    assert_eq!(resolve_platform_for_span(&map, 11, 11), "*");
    assert_eq!(resolve_platform_for_span(&map, 15, 15), "*");
    assert_eq!(resolve_platform_for_span(&map, 19, 19), "*");
    assert_eq!(resolve_platform_for_span(&map, 21, 21), "APP-PLUS");

    let markup_src = [
        r#"<text>don't</text>"#,                                           // line 1
        r#"<!-- #ifdef MP-WEIXIN -->"#,                                    // line 2
        r#"<view>wx1</view>"#,                                             // line 3
        r#"<!-- #endif -->"#,                                              // line 4
        r#"<text>don't</text><!-- #ifdef MP-WEIXIN --><text>it's</text>"#, // line 5
        r#"<view>wx2</view>"#,                                             // line 6
        r#"<!-- #endif -->"#,                                              // line 7
        r#"<text>foo 'bar</text><!-- #ifdef MP-WEIXIN -->"#,               // line 8
        r#"<view>wx3</view>"#,                                             // line 9
        r#"<!-- #endif -->"#,                                              // line 10
        r#"<view>shared</view>"#,                                          // line 11
    ]
    .join("\n");
    let mmap = parse_platform_map(&markup_src);
    assert_eq!(resolve_platform_for_span(&mmap, 3, 3), "MP-WEIXIN");
    assert_eq!(resolve_platform_for_span(&mmap, 6, 6), "MP-WEIXIN");
    assert_eq!(resolve_platform_for_span(&mmap, 9, 9), "MP-WEIXIN");
    assert_eq!(resolve_platform_for_span(&mmap, 11, 11), "*");
}

#[test]
fn test_svelte_unclosed_utf8_brace_and_nested_if_else_usage_collection() {
    let ws = tempfile::tempdir().expect("tempdir");
    let root = ws.path();
    let resolver = Arc::new(TsModuleResolver::discover(root).expect("discover"));
    let svelte_ext = SvelteRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));

    // 1. Unclosed '{' ending in multi-byte UTF-8 must never panic.
    for (name, src) in [
        ("attr.svelte", "<div {中"),
        ("attr_val.svelte", "<div foo={中"),
        ("if_expr.svelte", "{#if 中"),
        ("mustache.svelte", "{中"),
    ] {
        let unit = svelte_ext
            .extract(&RepoContext::new("", root), name, src)
            .unwrap_or_else(|e| panic!("unexpected error on {name}: {e}"));
        assert!(
            unit.regions
                .iter()
                .any(|r| r.region_kind == RegionKind::PageSkeleton),
            "expected PageSkeleton for {name}"
        );
    }

    // 2. Depth-3 {#if} and {:else} inside non-atomic <section> must collect all usage.
    let nested_src = r#"<script lang="ts">
  let showPrimary = $state(true);
  let showDeep = $state(false);
  let primaryVal = $state('');
  let elseVal = $state('');
  let elseText = $state('');
  let deepVal = $state('');
  let deepText = $state('');
  function primaryFn() {}
  function elseFn() {}
  function deepFn() {}
</script>
<section id="outer">
  {#if showPrimary}
    <button class="primary-cls" onclick={primaryFn}>{primaryVal}</button>
  {:else}
    <input name="elseField" bind:value={elseVal} class="else-cls" />
    <button onclick={elseFn}>{elseText}</button>
  {/if}
  <div class="wrap">
    <div class="inner">
      {#if showDeep}
        <input name="deepField" bind:value={deepVal} class="deep-cls" />
        <button onclick={deepFn}>{deepText}</button>
      {/if}
    </div>
  </div>
</section>
"#;
    let unit = svelte_ext
        .extract(&RepoContext::new("", root), "src/Nested.svelte", nested_src)
        .expect("extract Nested.svelte");
    let outer = unit
        .regions
        .iter()
        .find(|r| r.region_kind == RegionKind::UiSection && r.label.contains("outer"))
        .expect("outer UiSection");
    let primary = unit
        .regions
        .iter()
        .find(|r| r.region_kind == RegionKind::UiSection && r.label == "section#primary")
        .expect("depth-1 #if UiSection");
    assert!(primary.reads_vars_json.contains("primaryVal"));
    assert!(primary.meta_json.contains(".primary-cls"));
    assert!(
        !outer.reads_vars_json.contains("primaryVal"),
        "depth-1 #if branch should stay on its own UiSection, got outer reads: {}",
        outer.reads_vars_json
    );
    for var in ["elseVal", "elseText", "showDeep", "deepVal", "deepText"] {
        assert!(
            outer.reads_vars_json.contains(var),
            "outer section missing read '{var}': {}",
            outer.reads_vars_json
        );
    }
    for var in ["elseVal", "deepVal"] {
        assert!(
            outer.writes_vars_json.contains(var),
            "outer section missing write '{var}': {}",
            outer.writes_vars_json
        );
    }
    for ev in ["elseFn", "deepFn"] {
        assert!(
            outer.calls_nodes_json.contains(ev) || outer.meta_json.contains(ev),
            "outer section missing event '{ev}': calls={} meta={}",
            outer.calls_nodes_json,
            outer.meta_json
        );
    }
    for marker in ["elseField", "deepField", ".else-cls", ".deep-cls"] {
        assert!(
            outer.meta_json.contains(marker),
            "outer section missing meta '{marker}': {}",
            outer.meta_json
        );
    }
}
