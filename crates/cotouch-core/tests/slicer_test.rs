use std::fmt::Write as _;
use std::fs;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use cotouch_core::extractors::{
    LanguageExtractor, RepoContext, TsContractsExtractor, TsModuleResolver, VueTsxRegionExtractor,
};
use cotouch_core::schema::{NodeKind, RegionKind};
use cotouch_core::slicer::slice_region;
use cotouch_core::{FileDigest, Store};
use rusqlite::params;
use serde_json::Value;

fn write_fixture(root: &Path, rel: &str, content: &str) {
    let full = root.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create fixture parent dir");
    }
    fs::write(full, content.as_bytes()).expect("write fixture file");
}

fn build_3200_line_crlf_chinese_vue() -> String {
    let mut lines: Vec<String> = Vec::with_capacity(3400);

    lines.push("<template>".into());
    lines.push("  <div class=\"order-workbench-shell\">".into());
    lines.push("    <!-- 顶部多字节中文横幅与步骤切换：订单履约中心 🧾 -->".into());
    lines.push("    <div v-if=\"step === 1\" class=\"step-panel\">".into());
    lines.push("      <h2>第一步：订单筛选与批次校验</h2>".into());
    for i in 1..=20 {
        lines.push(format!("      <p class=\"step-tip\">步骤一校验规则说明第 {i} 条：核对跨境清关与税费明细</p>"));
    }
    lines.push("    </div>".into());

    lines.push("    <div v-if=\"step === 2\" class=\"step-panel\">".into());
    lines.push("      <h2>第二步：订单结算与优惠券核销工作台</h2>".into());
    for i in 1..=20 {
        lines.push(format!("      <p class=\"step-tip\">步骤二结算审计提示第 {i} 条：支持满减券与门店折扣叠加</p>"));
    }
    lines.push("    </div>".into());

    // Query form with <el-form-item prop="queryKeyword"> (must NEVER be classified as table_columns)
    lines.push("    <el-form ref=\"queryFormRef\" :model=\"queryForm\" label-width=\"110px\">".into());
    lines.push("      <el-form-item label=\"订单检索词\" prop=\"queryKeyword\">".into());
    lines.push("        <el-input v-model=\"queryForm.queryKeyword\" placeholder=\"输入订单号/手机号/收件人\" />".into());
    lines.push("      </el-form-item>".into());
    lines.push("      <el-form-item label=\"渠道来源\" prop=\"channelCode\">".into());
    lines.push("        <el-input v-model=\"queryForm.channelCode\" />".into());
    lines.push("      </el-form-item>".into());
    lines.push("      <el-button type=\"primary\" @click=\"handleSearchOrders\">查询订单</el-button>".into());
    lines.push("    </el-form>".into());

    // Main response display table with <el-table-column prop="orderNo">
    lines.push("    <el-table ref=\"orderTableRef\" :data=\"state.orderRows\" border>".into());
    lines.push("      <el-table-column label=\"订单编号\" prop=\"orderNo\" width=\"180\" />".into());
    lines.push("      <el-table-column label=\"实付分值\" prop=\"paidCents\" width=\"140\" />".into());
    lines.push("      <el-table-column label=\"履约状态\" prop=\"fulfillStatus\" />".into());
    lines.push("    </el-table>".into());

    // 11 unrelated modals (~155 lines each -> ~1,705 lines)
    let modal_slugs = [
        ("logistics", "物流轨迹弹窗"),
        ("invoice", "电子发票弹窗"),
        ("refund", "售后退款弹窗"),
        ("remark", "客服备注弹窗"),
        ("split", "拆单发货弹窗"),
        ("merge", "合单揽收弹窗"),
        ("audit", "风控人工审核弹窗"),
        ("export", "账单导出弹窗"),
        ("assign", "仓配指派弹窗"),
        ("history", "操作流水弹窗"),
        ("print", "面单打印弹窗"),
    ];

    for (idx, (slug, cn_title)) in modal_slugs.iter().enumerate() {
        let n = idx + 1;
        lines.push(format!(
            "    <el-dialog v-model=\"state.{slug}Visible\" title=\"{cn_title}\" width=\"720px\">"
        ));
        lines.push(format!("      <div class=\"modal-body-{slug}\">"));
        lines.push(format!("        <span>当前子模块：{cn_title}（编号 #{n}）</span>"));
        lines.push(format!(
            "        <el-table :data=\"state.unrelatedRows{n}\" stripe>"
        ));
        lines.push(format!(
            "          <el-table-column label=\"明细项\" prop=\"itemCode{n}\" />"
        ));
        lines.push(format!(
            "          <el-table-column label=\"备注说明\" prop=\"itemNote{n}\" />"
        ));
        lines.push("        </el-table>".into());
        for row_i in 1..=140 {
            lines.push(format!(
                "        <div class=\"aux-row-{slug}\">辅助说明字段 {cn_title} 行 #{row_i}：{{{{ state.unrelatedSummary{n} }}}}</div>"
            ));
        }
        lines.push("      </div>".into());
        lines.push("      <template #footer>".into());
        lines.push(format!(
            "        <el-button @click=\"handleSubmitModal{n}\">保存{cn_title}</el-button>"
        ));
        lines.push("      </template>".into());
        lines.push("    </el-dialog>".into());
    }

    // Modal #12: Target `modal#coupon` (~32 lines)
    lines.push("    <el-dialog v-model=\"state.couponVisible\" title=\"优惠券核销与重算\" width=\"560px\">".into());
    lines.push("      <div class=\"coupon-panel\">".into());
    lines.push("        <span class=\"coupon-badge\">{{ couponSummary }}</span>".into());
    lines.push("        <el-input v-model=\"state.couponCode\" placeholder=\"请输入大促满减优惠券码\" />".into());
    lines.push("        <p class=\"coupon-hint\">核销后将实时同步实付金额与风控流水</p>".into());
    lines.push("      </div>".into());
    lines.push("      <template #footer>".into());
    lines.push("        <el-button @click=\"resetCouponModal\">重置券码</el-button>".into());
    lines.push("        <el-button type=\"primary\" @click=\"handleApplyCoupon\">确认核销</el-button>".into());
    lines.push("      </template>".into());
    lines.push("    </el-dialog>".into());

    lines.push("  </div>".into());
    lines.push("</template>".into());
    lines.push(String::new());

    // <script setup lang="ts"> (~1,050 lines)
    lines.push("<script setup lang=\"ts\">".into());
    lines.push("import axios from 'axios';".into());
    lines.push("import { computed, inject, onMounted, provide, reactive, ref, watch } from 'vue';".into());
    lines.push("import { invoke } from '@tauri-apps/api/core';".into());
    lines.push(String::new());
    lines.push("export interface CouponVerifyDto {".into());
    lines.push("  couponCode: string;".into());
    lines.push("  discountCents: number;".into());
    lines.push("  ruleTitle: string;".into());
    lines.push("}".into());
    lines.push(String::new());
    lines.push("const props = defineProps<{ merchantId: string; tenantName?: string }>();".into());
    lines.push("const emit = defineEmits<{ (e: 'coupon-applied', discountCents: number): void }>();".into());
    lines.push("const tenantTheme = inject('tenantTheme', 'light');".into());
    lines.push("provide('orderCtx', { merchantId: props.merchantId, tenantTheme });".into());
    lines.push(String::new());
    lines.push("const step = ref(2);".into());
    lines.push("const queryForm = reactive({".into());
    lines.push("  queryKeyword: '',".into());
    lines.push("  channelCode: 'APP',".into());
    lines.push("});".into());
    lines.push(String::new());

    // Giant reactive state object covering all 12 modals
    lines.push("const state = reactive({".into());
    lines.push("  orderRows: [] as Array<{ orderNo: string; paidCents: number; fulfillStatus: string }>,".into());
    for (idx, (slug, cn_title)) in modal_slugs.iter().enumerate() {
        let n = idx + 1;
        lines.push(format!("  {slug}Visible: false,"));
        lines.push(format!("  unrelatedRows{n}: [] as Array<Record<string, unknown>>,"));
        lines.push(format!("  unrelatedSummary{n}: '{cn_title}默认摘要',"));
    }
    lines.push("  couponVisible: false,".into());
    lines.push("  couponCode: '',".into());
    lines.push("  couponDiscountCents: 0,".into());
    lines.push("  couponAuditNote: '',".into());
    lines.push("});".into());
    lines.push(String::new());

    lines.push("onMounted(async () => {".into());
    lines.push("  await handleSearchOrders();".into());
    lines.push("});".into());
    lines.push(String::new());

    lines.push("async function handleSearchOrders() {".into());
    lines.push("  const res = await axios.get('/api/orders/list', { params: { keyword: queryForm.queryKeyword } });".into());
    lines.push("  state.orderRows = res.data || [];".into());
    lines.push("}".into());
    lines.push(String::new());

    // Unrelated handlers for the 11 other modals (~75 lines each -> ~825 lines)
    for (idx, (slug, cn_title)) in modal_slugs.iter().enumerate() {
        let n = idx + 1;
        lines.push(format!("async function handleSubmitModal{n}() {{"));
        lines.push(format!("  if (!state.{slug}Visible) {{ return; }}"));
        for step_i in 1..=65 {
            lines.push(format!(
                "  const localCheck{n}_{step_i} = `{cn_title}-校验步骤-{step_i}-${{state.unrelatedSummary{n}}}`;"
            ));
            if step_i == 65 {
                lines.push(format!("  state.unrelatedSummary{n} = localCheck{n}_{step_i};"));
            }
        }
        lines.push(format!(
            "  await axios.post('/api/orders/modal-{slug}', {{ rows: state.unrelatedRows{n} }});"
        ));
        lines.push(format!("  state.{slug}Visible = false;"));
        lines.push("}".into());
        lines.push(String::new());
    }

    // Coupon computed + 2-hop watch + Object.assign reset + API/Tauri apply handler
    lines.push("const couponSummary = computed(() => {".into());
    lines.push("  return state.couponDiscountCents > 0".into());
    lines.push("    ? `已核销立减 ${state.couponDiscountCents} 分`".into());
    lines.push("    : '当前未核销任何优惠券';".into());
    lines.push("});".into());
    lines.push(String::new());

    lines.push("watch(".into());
    lines.push("  () => state.couponDiscountCents,".into());
    lines.push("  (nextCents) => {".into());
    lines.push("    state.couponAuditNote = nextCents > 0 ? `优惠生效:${nextCents}` : '无优惠';".into());
    lines.push("    emit('coupon-applied', nextCents);".into());
    lines.push("  }".into());
    lines.push(");".into());
    lines.push(String::new());

    lines.push("function resetCouponModal() {".into());
    lines.push("  Object.assign(state, { couponCode: '', couponDiscountCents: 0 });".into());
    lines.push("}".into());
    lines.push(String::new());

    lines.push("async function handleApplyCoupon() {".into());
    lines.push("  const cleanCode = state.couponCode.trim();".into());
    lines.push("  if (!cleanCode) {".into());
    lines.push("    return;".into());
    lines.push("  }".into());
    lines.push("  const verifyRes = await axios.post<CouponVerifyDto>('/api/coupons/verify', {".into());
    lines.push("    couponCode: cleanCode,".into());
    lines.push("    merchantId: props.merchantId,".into());
    lines.push("  });".into());
    lines.push("  state.couponDiscountCents = verifyRes.data.discountCents;".into());
    lines.push("  await invoke<CouponVerifyDto>('apply_coupon_cmd', { couponCode: cleanCode });".into());
    lines.push("}".into());
    lines.push("</script>".into());
    lines.push(String::new());

    // <style scoped> padding out to >= 3,220 physical CRLF lines, ending with `.coupon-badge`
    lines.push("<style scoped>".into());
    lines.push(".order-workbench-shell {".into());
    lines.push("  padding: 16px;".into());
    lines.push("  background: #f7f8fa;".into());
    lines.push("}".into());
    let mut style_idx = 1usize;
    while lines.len() < 3210 {
        let mut block = String::new();
        let _ = write!(block, ".workbench-card-{style_idx} {{");
        lines.push(block);
        lines.push(format!("  margin-bottom: {}px;", (style_idx % 16) + 4));
        lines.push("  border-radius: 6px;".into());
        lines.push("}".into());
        style_idx += 1;
    }
    lines.push(".coupon-badge {".into());
    lines.push("  display: inline-block;".into());
    lines.push("  color: #d93026;".into());
    lines.push("  font-weight: 600;".into());
    lines.push("}".into());
    lines.push("</style>".into());

    // Join with Windows CRLF (`\r\n`) + trailing `\r\n`
    let mut out = lines.join("\r\n");
    out.push_str("\r\n");
    out
}

#[test]
fn test_slice_utf8_crlf_3200_line_vue_skeleton_and_field_sensitive_slice() {
    let tmp = tempfile::tempdir().expect("tempdir");
    write_fixture(
        tmp.path(),
        "package.json",
        r#"{ "name": "order-workbench-web", "dependencies": { "vue": "^3.5.0", "axios": "^1.7.0" } }"#,
    );

    let vue_rel = "src/views/OrderWorkbench.vue";
    let vue_src = build_3200_line_crlf_chinese_vue();
    let orig_lines: Vec<&str> = vue_src.lines().collect();
    assert!(
        orig_lines.len() >= 3200,
        "generated fixture must be >= 3200 CRLF lines, got {}",
        orig_lines.len()
    );
    assert!(
        vue_src.contains("\r\n"),
        "generated fixture must use CRLF line endings"
    );
    write_fixture(tmp.path(), vue_rel, &vue_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover resolver"));
    let ts_ext = Arc::new(TsContractsExtractor::new(resolver));
    let vue_ext = VueTsxRegionExtractor::new(ts_ext);
    assert!(vue_ext.supports(vue_rel));
    assert!(!vue_ext.supports("src/views/OrderWorkbench.min.vue"));

    let ctx = RepoContext::new("", tmp.path());
    let unit = vue_ext
        .extract(&ctx, vue_rel, &vue_src)
        .expect("extract 3,200-line UTF-8 CRLF Vue SFC");

    // Check #3: `<el-form-item prop="queryKeyword">` MUST NOT be recorded as a response table column!
    let mut saw_form_query_keyword = false;
    let mut saw_table_order_no = false;
    for reg in &unit.regions {
        let meta: Value = serde_json::from_str(&reg.meta_json).unwrap_or_default();
        if let Some(cols) = meta.get("table_columns").and_then(Value::as_array) {
            let col_names: Vec<&str> = cols.iter().filter_map(Value::as_str).collect();
            assert!(
                !col_names.contains(&"queryKeyword") && !col_names.contains(&"channelCode"),
                "<el-form-item prop> must NEVER leak into table_columns, got {:?} in {}",
                col_names,
                reg.region_id
            );
            if col_names.contains(&"orderNo") {
                saw_table_order_no = true;
            }
        }
        if let Some(fields) = meta.get("form_fields").and_then(Value::as_array) {
            let field_names: Vec<&str> = fields.iter().filter_map(Value::as_str).collect();
            if field_names.contains(&"queryKeyword") {
                saw_form_query_keyword = true;
            }
        }
    }
    assert!(
        saw_form_query_keyword,
        "Expected <el-form-item prop=\"queryKeyword\"> in form_fields"
    );
    assert!(
        saw_table_order_no,
        "Expected <el-table-column prop=\"orderNo\"> in table_columns"
    );

    let mut store = Store::open_in_memory().expect("open store");
    let digest = FileDigest::compute(&tmp.path().join(vue_rel)).expect("compute digest");
    store
        .sync_incremental(&[(vue_rel.to_string(), digest, unit)], &[])
        .expect("sync_incremental");

    // Warm check + hot execution latency measurement (< 30ms, zero subprocesses)
    let t0 = Instant::now();
    let bundle = slice_region(tmp.path(), &store, vue_rel, Some("coupon"), 2)
        .expect("slice_region for modal#coupon");
    let hot_elapsed = t0.elapsed();
    println!(
        "[BENCH] 3200-line CRLF Chinese Vue hot slice_region: {:.3} ms | total_lines={} | sliced_lines={} | toc_lines={}",
        hot_elapsed.as_secs_f64() * 1000.0,
        bundle.total_file_lines,
        bundle.sliced_lines,
        bundle.skeleton_toc.lines().count()
    );

    assert!(
        hot_elapsed < Duration::from_millis(30),
        "Hot slice_region on 3,200-line CRLF Chinese .vue must finish in < 30ms, took {:?}",
        hot_elapsed
    );

    // Check #1: Full-page skeleton TOC <= 85 lines, listing all 12 modals, step === 2, provide, onMounted, and .coupon-badge
    let toc_line_count = bundle.skeleton_toc.lines().count();
    assert!(
        toc_line_count <= 85,
        "skeleton_toc must be <= 85 lines, got {} lines:\n{}",
        toc_line_count,
        bundle.skeleton_toc
    );
    for expected_marker in [
        "step === 2",
        "provide",
        "onMounted",
        ".coupon-badge",
        "modal#coupon",
        "modal#logistics",
        "modal#print",
        "[L",
    ] {
        assert!(
            bundle.skeleton_toc.contains(expected_marker),
            "skeleton_toc missing '{}' in:\n{}",
            expected_marker,
            bundle.skeleton_toc
        );
    }

    // Check #2: Field-sensitive 2-hop slice <= 260 lines (>= 85% compression), excluding all 11 unrelated modals
    assert_eq!(bundle.total_file_lines, orig_lines.len());
    assert!(
        bundle.seed_region_id.ends_with("modal#coupon"),
        "Expected seed_region_id ending with modal#coupon, got {}",
        bundle.seed_region_id
    );
    assert!(
        bundle.sliced_lines <= 260,
        "Expected sliced_lines <= 260 on 3,200-line page, got {} lines across regions: {:?}",
        bundle.sliced_lines,
        bundle
            .regions
            .iter()
            .map(|r| (&r.region_id, r.start_line, r.end_line))
            .collect::<Vec<_>>()
    );

    let joined_code: String = bundle
        .regions
        .iter()
        .map(|r| r.code.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(
        joined_code.contains("优惠券核销与重算"),
        "Sliced regions must include modal#coupon Chinese UI template"
    );
    assert!(
        joined_code.contains("function handleApplyCoupon"),
        "Hop 1 must include handleApplyCoupon"
    );
    assert!(
        joined_code.contains("Object.assign(state, { couponCode: ''"),
        "Hop 1 must include resetCouponModal via field-sensitive Object.assign literal key state.couponCode"
    );
    assert!(
        joined_code.contains("const couponSummary = computed"),
        "Hop 1 must include computed couponSummary"
    );
    assert!(
        joined_code.contains("state.couponAuditNote = nextCents"),
        "Hop 2 must include watch(() => state.couponDiscountCents) coupled through handleApplyCoupon/couponSummary"
    );

    for forbidden in [
        "unrelatedRows",
        "物流轨迹弹窗",
        "面单打印弹窗",
        "handleSubmitModal1",
        "handleSubmitModal11",
    ] {
        assert!(
            !joined_code.contains(forbidden),
            "Unrelated modal code '{}' leaked into coupon slice!",
            forbidden
        );
    }

    // Verify exact 1-based CRLF line numbers with zero UTF-8 drift
    for chunk in &bundle.regions {
        assert!(chunk.start_line >= 1 && chunk.end_line >= chunk.start_line);
        assert!(chunk.end_line <= orig_lines.len());
        let expected_slice = orig_lines[(chunk.start_line - 1)..chunk.end_line].join("\n");
        assert_eq!(
            chunk.code, expected_slice,
            "1-based CRLF line mismatch on region {} [L{}-L{}]",
            chunk.region_id, chunk.start_line, chunk.end_line
        );
    }

    // Coupled HTTP + Tauri + DTO contracts surfaced from SQLite
    let contract_ids: Vec<&str> = bundle
        .coupled_contracts
        .iter()
        .map(|n| n.node_id.as_str())
        .collect();
    assert!(
        contract_ids.contains(&"api:POST:/api/coupons/verify"),
        "Expected coupled Endpoint api:POST:/api/coupons/verify, got {:?}",
        contract_ids
    );
    assert!(
        contract_ids.contains(&"tauri_cmd:apply_coupon_cmd"),
        "Expected coupled TauriCmd tauri_cmd:apply_coupon_cmd, got {:?}",
        contract_ids
    );
    assert!(
        contract_ids.contains(&"type:CouponVerifyDto"),
        "Expected coupled DTO type:CouponVerifyDto, got {:?}",
        contract_ids
    );
    assert!(
        !contract_ids
            .iter()
            .any(|id| id.contains("modal-logistics") || id.contains("/api/orders/list")),
        "Unrelated endpoints must NOT leak into coupon coupled_contracts, got {:?}",
        contract_ids
    );
}

#[test]
fn test_dynamic_object_assign_records_alias_flag_without_exploding_slice() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let vue_rel = "src/views/DynamicAssign.vue";
    let vue_src = concat!(
        "<template>\r\n",
        "  <el-dialog v-model=\"state.couponVisible\" title=\"优惠券\">\r\n",
        "    <el-input v-model=\"state.couponCode\" />\r\n",
        "  </el-dialog>\r\n",
        "  <el-dialog v-model=\"state.otherVisible\" title=\"其他弹窗\">\r\n",
        "    <span>{{ state.otherSecret }}</span>\r\n",
        "  </el-dialog>\r\n",
        "</template>\r\n",
        "<script setup lang=\"ts\">\r\n",
        "import { reactive } from 'vue';\r\n",
        "const state = reactive({ couponVisible: false, couponCode: '', otherVisible: false, otherSecret: 'x' });\r\n",
        "function hydrateFromServer(dynamicPayload: Record<string, unknown>) {\r\n",
        "  Object.assign(state, dynamicPayload);\r\n",
        "}\r\n",
        "function clearCouponOnly() {\r\n",
        "  Object.assign(state, { couponCode: 'INIT' });\r\n",
        "}\r\n",
        "function touchOtherOnly() {\r\n",
        "  state.otherSecret = 'updated';\r\n",
        "}\r\n",
        "</script>\r\n",
    );
    write_fixture(tmp.path(), vue_rel, vue_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let vue_ext = VueTsxRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));
    let ctx = RepoContext::new("", tmp.path());
    let unit = vue_ext.extract(&ctx, vue_rel, vue_src).expect("extract");

    let hydrate_reg = unit
        .regions
        .iter()
        .find(|r| r.region_kind == RegionKind::HandlerFn && r.label.contains("hydrateFromServer"))
        .expect("hydrateFromServer region");
    let writes: Vec<String> = serde_json::from_str(&hydrate_reg.writes_vars_json).unwrap();
    assert!(
        !writes.contains(&"state".to_string()),
        "Dynamic Object.assign(state, payload) must NOT pollute writes_vars_json with wildcard 'state', got {:?}",
        writes
    );
    let meta: Value = serde_json::from_str(&hydrate_reg.meta_json).unwrap();
    assert_eq!(meta["dynamic_assign_alias"], Value::Bool(true));

    let mut store = Store::open_in_memory().expect("store");
    let digest = FileDigest::compute(&tmp.path().join(vue_rel)).expect("digest");
    store
        .sync_incremental(&[(vue_rel.to_string(), digest, unit)], &[])
        .expect("sync");

    let bundle = slice_region(tmp.path(), &store, vue_rel, Some("coupon"), 2).expect("slice");
    let code = bundle
        .regions
        .iter()
        .map(|r| r.code.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(code.contains("clearCouponOnly"));
    assert!(!code.contains("otherSecret = 'updated'"));
    assert!(!code.contains("其他弹窗"));
}

#[test]
fn test_gumtree_ast_fingerprint_invariant_across_formatting_comments_and_40_line_shift() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let v1_src = concat!(
        "<template>\n",
        "  <el-dialog v-model=\"state.couponVisible\" title=\"优惠券\"><span class=\"coupon-badge\">{{ state.couponCode }}</span></el-dialog>\n",
        "</template>\n",
        "<script setup lang=\"ts\">\n",
        "import { reactive } from 'vue';\n",
        "const state = reactive({ couponVisible: false, couponCode: 'VIP' });\n",
        "function applyCoupon() { const next = state.couponCode; return next; }\n",
        "</script>\n",
        "<style scoped>\n",
        ".coupon-badge { color: red; font-weight: bold; }\n",
        "</style>\n",
    );

    let mut shifted_prefix = String::new();
    for i in 1..=42 {
        let _ = writeln!(shifted_prefix, "<!-- 顶部新增占位注释第 {i} 行 -->");
    }
    let v2_reformatted = format!(
        concat!(
            "{prefix}<template>\r\n",
            "  <!-- 内部格式化注释 -->\r\n",
            "  <el-dialog\r\n",
            "    v-model=\"state.couponVisible\"\r\n",
            "    title=\"优惠券\"\r\n",
            "  >\r\n",
            "    <span class=\"coupon-badge\">{{{{ state.couponCode }}}}</span>\r\n",
            "  </el-dialog>\r\n",
            "</template>\r\n",
            "<script setup lang=\"ts\">\r\n",
            "// 新增脚本注释\r\n",
            "import {{ reactive }} from 'vue';\r\n",
            "const state = reactive({{\r\n",
            "  couponVisible: false,\r\n",
            "  couponCode: 'VIP',\r\n",
            "}});\r\n",
            "/* 多行块注释 */\r\n",
            "function applyCoupon() {{\r\n",
            "  const next =\r\n",
            "    state.couponCode; // 行尾注释\r\n",
            "  return next;\r\n",
            "}}\r\n",
            "</script>\r\n",
            "<style scoped>\r\n",
            "/* 样式注释 */\r\n",
            ".coupon-badge {{\r\n",
            "  color: red;\r\n",
            "  font-weight: bold;\r\n",
            "}}\r\n",
            "</style>\r\n",
        ),
        prefix = shifted_prefix
    );

    let v3_mutated = v1_src.replace("couponCode", "promoCode");

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let vue_ext = VueTsxRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));
    let ctx = RepoContext::new("", tmp.path());

    let u1 = vue_ext.extract(&ctx, "src/Coupon.vue", v1_src).expect("u1");
    let u2 = vue_ext
        .extract(&ctx, "src/Coupon.vue", &v2_reformatted)
        .expect("u2");
    let u3 = vue_ext
        .extract(&ctx, "src/Coupon.vue", &v3_mutated)
        .expect("u3");

    let find_fp = |regions: &[cotouch_core::schema::PageRegionRow], kind: RegionKind| {
        let r = regions
            .iter()
            .find(|r| r.region_kind == kind)
            .unwrap_or_else(|| panic!("missing region {:?}", kind));
        assert_eq!(r.ast_fingerprint.len(), 32);
        assert!(r
            .ast_fingerprint
            .chars()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
        (r.start_line, r.ast_fingerprint.clone())
    };

    for kind in [
        RegionKind::UiModal,
        RegionKind::HandlerFn,
        RegionKind::StyleBlock,
    ] {
        let (l1, fp1) = find_fp(&u1.regions, kind);
        let (l2, fp2) = find_fp(&u2.regions, kind);
        let (_, fp3) = find_fp(&u3.regions, kind);
        assert!(
            l2 >= l1 + 40,
            "{:?} must shift by >= 40 lines ({} -> {})",
            kind,
            l1,
            l2
        );
        assert_eq!(
            fp1, fp2,
            "{:?} GumTree ast_fingerprint must remain identical across formatting, comments, and +40-line shifts",
            kind
        );
        if kind != RegionKind::StyleBlock {
            assert_ne!(
                fp1, fp3,
                "{:?} GumTree ast_fingerprint must change when identifier changes",
                kind
            );
        }
    }
}

#[test]
fn test_react_tsx_slicing_active_requirements_and_root_only_guard() {
    let outer = tempfile::tempdir().expect("outer");
    write_fixture(outer.path(), "SecretOutside.vue", "<template><div/></template>\n");
    let root = outer.path().join("react-shop");
    fs::create_dir_all(&root).expect("create react-shop");
    write_fixture(
        &root,
        "package.json",
        r#"{ "name": "react-shop", "dependencies": { "react": "^19.0.0" } }"#,
    );

    let tsx_rel = "src/views/CheckoutBench.tsx";
    let tsx_src = r#"import React, { useContext, useEffect, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';

export interface RedeemResp {
  discountCents: number;
}

const OrderCtx = React.createContext({ tenantId: 'T1' });

export function CheckoutBench(props: { orderId: string }) {
  const ctx = useContext(OrderCtx);
  const [couponOpen, setCouponOpen] = useState(false);
  const [couponCode, setCouponCode] = useState('');
  const [addressOpen, setAddressOpen] = useState(false);
  const [addressDetail, setAddressDetail] = useState('');

  useEffect(() => {
    void ctx.tenantId;
  }, [ctx.tenantId]);

  function resetCouponInput() {
    setCouponCode('');
  }

  async function redeemCouponNow() {
    return invoke<RedeemResp>('redeem_coupon_cmd', {
      orderId: props.orderId,
      couponCode,
    });
  }

  async function saveAddressNow() {
    return invoke('save_address_cmd', { addressDetail });
  }

  return (
    <div className="checkout-bench">
      <Form id="filterForm">
        <Form.Item name="searchKeyword">
          <input value={props.orderId} readOnly />
        </Form.Item>
      </Form>
      <Table id="itemsTable">
        <Table.Column dataIndex="skuCode" />
      </Table>
      <Modal id="coupon" open={couponOpen}>
        <input value={couponCode} onChange={(e) => setCouponCode(e.target.value)} />
        <button onClick={resetCouponInput}>Reset</button>
        <button onClick={redeemCouponNow}>Redeem</button>
      </Modal>
      <Modal id="address" open={addressOpen}>
        <input value={addressDetail} onChange={(e) => setAddressDetail(e.target.value)} />
        <button onClick={saveAddressNow}>Save</button>
      </Modal>
    </div>
  );
}
"#;
    write_fixture(&root, tsx_rel, tsx_src);

    let resolver = Arc::new(TsModuleResolver::discover(&root).expect("discover"));
    let vue_ext = VueTsxRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));
    assert!(vue_ext.supports(tsx_rel));

    let ctx = RepoContext::new("", &root);
    let unit = vue_ext.extract(&ctx, tsx_rel, tsx_src).expect("extract tsx");

    // Verify Form.Item vs Table.Column isolation in JSX
    for reg in &unit.regions {
        let meta: Value = serde_json::from_str(&reg.meta_json).unwrap_or_default();
        if let Some(cols) = meta.get("table_columns").and_then(Value::as_array) {
            let names: Vec<&str> = cols.iter().filter_map(Value::as_str).collect();
            assert!(!names.contains(&"searchKeyword"));
        }
    }

    let mut store = Store::open_in_memory().expect("store");
    let digest = FileDigest::compute(&root.join(tsx_rel)).expect("digest");
    store
        .sync_incremental(&[(tsx_rel.to_string(), digest, unit)], &[])
        .expect("sync");

    // Seed req_timeline + req_anchors (ACTIVE, SUPERSEDED, RETIRED, and unrelated region)
    store
        .conn()
        .execute_batch(
            "INSERT INTO req_timeline (req_id, version, status, superseded_by, title, rule_summary, change_reason, commit_sha, created_at)
             VALUES
               ('REQ-ORDER-11', 1, 'SUPERSEDED', 'REQ-ORDER-11@v2', '满100减20旧规', '仅限首单可用', '大促升级', 'aaa111', '2026-12-01T00:00:00Z'),
               ('REQ-ORDER-11', 2, 'ACTIVE', '', '满100减20可叠加门店券', '允许与VIP折扣同享', '双十二新规', 'bbb222', '2026-12-15T00:00:00Z'),
               ('REQ-OLD-99', 1, 'RETIRED', '', '已下线旧规', '已废弃', '', '', '2026-01-01T00:00:00Z'),
               ('REQ-ADDR-02', 1, 'ACTIVE', '', '地址校验规则', '省市区必填', '', '', '2026-12-10T00:00:00Z');",
        )
        .expect("insert req_timeline");
    let coupon_target = format!("{tsx_rel}::modal#coupon");
    let addr_target = format!("{tsx_rel}::modal#address");
    store
        .conn()
        .execute(
            "INSERT INTO req_anchors (anchor_id, req_id, req_version, file, target_id, ast_fingerprint, bind_state, updated_at)
             VALUES
               ('a1', 'REQ-ORDER-11', 1, ?1, ?2, '', 'BOUND', 1),
               ('a2', 'REQ-ORDER-11', 2, ?1, ?2, '', 'BOUND', 2),
               ('a3', 'REQ-OLD-99', 1, ?1, ?2, '', 'BOUND', 3),
               ('a4', 'REQ-ADDR-02', 1, ?1, ?3, '', 'BOUND', 4)",
            params![tsx_rel, coupon_target, addr_target],
        )
        .expect("insert req_anchors");

    let bundle = slice_region(&root, &store, tsx_rel, Some("coupon"), 2).expect("slice tsx");
    let code = bundle
        .regions
        .iter()
        .map(|r| r.code.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(code.contains("redeemCouponNow"));
    assert!(code.contains("resetCouponInput"));
    assert!(!code.contains("saveAddressNow"));
    assert!(bundle
        .coupled_contracts
        .iter()
        .any(|n| n.kind == NodeKind::TauriCmd && n.node_id == "tauri_cmd:redeem_coupon_cmd"));

    assert!(
        bundle
            .active_requirements
            .iter()
            .any(|r| r.starts_with("[ACTIVE]") && r.contains("REQ-ORDER-11")),
        "Expected [ACTIVE] REQ-ORDER-11 in {:?}",
        bundle.active_requirements
    );
    assert!(
        bundle
            .active_requirements
            .iter()
            .any(|r| r.starts_with("[SUPERSEDED") && r.contains("REQ-ORDER-11")),
        "Expected [SUPERSEDED ...] REQ-ORDER-11 in {:?}",
        bundle.active_requirements
    );
    assert!(
        !bundle
            .active_requirements
            .iter()
            .any(|r| r.contains("REQ-OLD-99") || r.contains("REQ-ADDR-02")),
        "RETIRED or unrelated modal requirements must not leak into coupon slice: {:?}",
        bundle.active_requirements
    );

    // Line-number selector `:L<line>` and `None` selector
    let modal_line = bundle
        .regions
        .iter()
        .find(|r| r.kind == RegionKind::UiModal)
        .expect("UiModal chunk")
        .start_line;
    let by_line =
        slice_region(&root, &store, tsx_rel, Some(&format!(":L{modal_line}")), 1).expect(":L");
    assert_eq!(by_line.seed_region_id, coupon_target);

    let overview = slice_region(&root, &store, tsx_rel, None, 1).expect("None selector");
    assert!(overview.skeleton_toc.contains("useEffect"));

    // Root-only guard blocks escaping `repo_root` (both relative `..` and absolute outside path)
    assert!(
        slice_region(&root, &store, "../SecretOutside.vue", None, 1).is_err(),
        "slice_region must reject '../SecretOutside.vue' escaping repo_root"
    );
    let abs_outside = outer.path().join("SecretOutside.vue");
    assert!(
        slice_region(&root, &store, &abs_outside.to_string_lossy(), None, 1).is_err(),
        "slice_region must reject absolute paths outside repo_root before touching disk"
    );

    // Arrow-function React .tsx component + Object.assign(refObj.value, { ... }) support
    let arrow_tsx_rel = "src/views/ArrowPromo.tsx";
    let arrow_tsx_src = r#"import React, { useState } from 'react';
export const ArrowPromo = (props: { shopId: string }) => {
  const [promoCode, setPromoCode] = useState('');
  const [noise, setNoise] = useState('n');
  const clearPromo = () => setPromoCode('');
  const touchNoise = () => setNoise('m');
  if (!props.shopId) { return null; }
  return (
    <div>
      <Dialog id="promo">
        <input value={promoCode} onChange={(e) => setPromoCode(e.target.value)} />
        <button onClick={clearPromo}>Clear</button>
      </Dialog>
      <Dialog id="noise">
        <span>{noise}</span>
        <button onClick={touchNoise}>Noise</button>
      </Dialog>
    </div>
  );
};
"#;
    write_fixture(&root, arrow_tsx_rel, arrow_tsx_src);
    let arrow_slice = slice_region(&root, &store, arrow_tsx_rel, Some("promo"), 2)
        .expect("cold fallback slice on arrow-fn .tsx component");
    let arrow_code = arrow_slice.regions.iter().map(|r| r.code.as_str()).collect::<Vec<_>>().join("\n");
    assert!(arrow_code.contains("clearPromo"));
    assert!(!arrow_code.contains("touchNoise"));
}

#[test]
fn test_hostile_vue_quoted_gt_script_close_in_string_and_vue2_options_api() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let vue_rel = "src/views/HostileOptions.vue";
    let vue_src = concat!(
        "<template>\r\n",
        "  <div v-if=\"step > 1 && totalCents >= 100\" class=\"step-box\">\r\n",
        "    <el-dialog id=\"coupon\" :visible=\"couponOpen\" title=\"复杂表达式优惠券\">\r\n",
        "      <span>{{ badgeText }}</span>\r\n",
        "      <el-input v-model=\"couponCode\" />\r\n",
        "      <el-button @click=\"applyPromo\">应用</el-button>\r\n",
        "    </el-dialog>\r\n",
        "    <el-dialog id=\"other\" :visible=\"otherOpen\" title=\"无关弹窗\">\r\n",
        "      <span>{{ otherNote }}</span>\r\n",
        "    </el-dialog>\r\n",
        "  </div>\r\n",
        "</template>\r\n",
        "<script lang=\"ts\">\r\n",
        "import { defineComponent } from 'vue';\r\n",
        "// 恶意注释包含 </script> 与 https://cdn.example.com//bundle.js\r\n",
        "const HOSTILE_LITERAL = '</script> https://notify.example.com/callback?x=1;y=2 )';\r\n",
        "export default defineComponent({\r\n",
        "  props: ['merchantId'],\r\n",
        "  data() {\r\n",
        "    return {\r\n",
        "      step: 2,\r\n",
        "      totalCents: 500,\r\n",
        "      couponOpen: false,\r\n",
        "      couponCode: '',\r\n",
        "      otherOpen: false,\r\n",
        "      otherNote: 'untouched',\r\n",
        "    };\r\n",
        "  },\r\n",
        "  computed: {\r\n",
        "    badgeText(): string {\r\n",
        "      return [1, 2, 3].map((n) => { const k = n * 2; return `${this.couponCode}-${k}`; }).join(';');\r\n",
        "    },\r\n",
        "  },\r\n",
        "  methods: {\r\n",
        "    applyPromo() {\r\n",
        "      const longExpr = `${HOSTILE_LITERAL}-超过三百字符的跨行复杂表达式校验与内嵌箭头函数分号及多字节中文优惠券核销状态同步-${[10, 20].map((v) => { const m = v + 1; return m; }).join(',')}`;\r\n",
        "      this.couponCode = longExpr.slice(0, 12);\r\n",
        "    },\r\n",
        "    mutateOtherOnly() {\r\n",
        "      this.otherNote = 'changed';\r\n",
        "    },\r\n",
        "  },\r\n",
        "  mounted() {\r\n",
        "    void HOSTILE_LITERAL;\r\n",
        "  },\r\n",
        "});\r\n",
        "</script>\r\n",
    );
    write_fixture(tmp.path(), vue_rel, vue_src);

    let resolver = Arc::new(TsModuleResolver::discover(tmp.path()).expect("discover"));
    let vue_ext = VueTsxRegionExtractor::new(Arc::new(TsContractsExtractor::new(resolver)));
    let unit = vue_ext
        .extract(&RepoContext::new("", tmp.path()), vue_rel, vue_src)
        .expect("extract hostile Vue 2 Options API SFC");

    let mut store = Store::open_in_memory().expect("store");
    let digest = FileDigest::compute(&tmp.path().join(vue_rel)).expect("digest");
    store
        .sync_incremental(&[(vue_rel.to_string(), digest, unit)], &[])
        .expect("sync");

    let bundle = slice_region(tmp.path(), &store, vue_rel, Some("coupon"), 2).expect("slice");
    assert!(bundle.skeleton_toc.contains("step > 1"));
    assert!(bundle.skeleton_toc.contains("props"));
    assert!(bundle.skeleton_toc.contains("mounted"));
    let code = bundle
        .regions
        .iter()
        .map(|r| r.code.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    assert!(code.contains("applyPromo"));
    assert!(code.contains("badgeText"));
    assert!(!code.contains("mutateOtherOnly"));
    assert!(!code.contains("无关弹窗"));
}

