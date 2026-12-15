"""Reproducible separated Multi-Repo (Frontend Git Repo + Backend Git Repo) benchmark for `cotouch`.

Validates zero-config dual-repo discovery, bidirectional Frontend<->Backend<->DB-Table<->Bypass `brief`
penetration, 6-layer `query --field` lineage, and cross-repository `check-diff` fault detection +
synchronized dual-repo negative controls on two flagship open-source full-stack pairs:
  1. `macrozheng/mall` (Spring Boot + MyBatis + RabbitMQ) <-> `macrozheng/mall-admin-web` (Vue 3 + TS + Pinia)
  2. `YunaiV/ruoyi-vue-pro` (Multi-module Spring Boot + MyBatis-Plus) <-> `yudaocode/yudao-ui-admin-vue3` (Vue 3 + TS)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from cotouch import __version__  # noqa: E402
from cotouch.assist import _discover_candidate_siblings  # noqa: E402
from cotouch.brief import build_brief  # noqa: E402
from cotouch.check_diff import run_check_diff  # noqa: E402
from cotouch.cli import _ctx, _get_code_graph  # noqa: E402
from cotouch.query import run_field_query  # noqa: E402


def compute_engine_freeze_sha256() -> str:
    h = hashlib.sha256()
    for p in sorted((REPO_ROOT / "engine" / "cotouch").glob("*.py")):
        rel = p.relative_to(REPO_ROOT).as_posix()
        norm = p.read_text(encoding="utf-8").replace("\r\n", "\n")
        h.update((rel + "\0" + norm + "\0").encode("utf-8"))
    return h.hexdigest()


def _git_head_sha(repo: Path) -> str:
    p = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return p.stdout.strip()[:12] if p.returncode == 0 else "unknown"


def _git_reset_clean(repo: Path) -> None:
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "."], capture_output=True)
    subprocess.run(["git", "-C", str(repo), "clean", "-fd"], capture_output=True)


def _ns(root: Path, peer: Path | None = None) -> argparse.Namespace:
    return argparse.Namespace(root=str(root), graph_dir="docs/cotouch", repo=[], peer=[str(peer)] if peer else [])


def evaluate_mall_pair(ws: Path) -> dict[str, Any]:
    be = ws / "mall"
    fe = ws / "mall-admin-web"
    _git_reset_clean(be)
    _git_reset_clean(fe)

    auto_be_to_fe = _discover_candidate_siblings(be)
    auto_fe_to_be = _discover_candidate_siblings(fe)

    # Cold & warm scan + graph metrics from backend root
    t0 = time.perf_counter()
    root_b, gdir_b, prof_b, sib_b = _ctx(_ns(be, fe), required=False)
    cg_b = _get_code_graph(root_b, gdir_b, prof_b, sib_b, refresh=True)
    cold_s = round(time.perf_counter() - t0, 3)

    t1 = time.perf_counter()
    _ = _get_code_graph(root_b, gdir_b, prof_b, sib_b, refresh=False)
    warm_s = round(time.perf_counter() - t1, 3)

    edges = cg_b.get("edges", [])
    http_bridges = sum(1 for e in edges if e["relation"] == "CALLS_HTTP")
    dto_edges = sum(1 for e in edges if e["relation"] in ("RETURNS_DTO", "ACCEPTS_DTO"))

    # Bidirectional brief: 1) BE Controller#detail -> FE .vue view, 2) FE orderDetail.vue -> BE DB table & @Scheduled job
    b_be = build_brief(root_b, prof_b, gdir_b, sib_b, targets=["OmsOrderController#detail"], cg=cg_b)
    be_brief_files = [x["file"] for x in b_be["mustCheckTouchpoints"] + b_be["extendedTouchpoints"]]

    root_f, gdir_f, prof_f, sib_f = _ctx(_ns(fe, be), required=False)
    cg_f = _get_code_graph(root_f, gdir_f, prof_f, sib_f, refresh=True)
    b_fe = build_brief(root_f, prof_f, gdir_f, sib_f, targets=["src/views/oms/order/orderDetail.vue"], cg=cg_f)
    fe_brief_files = [x["file"] for x in b_fe["mustCheckTouchpoints"] + b_fe["extendedTouchpoints"]]
    fe_brief_tables = [w["tables"][0] for w in b_fe.get("tableWriteChannels", []) if w.get("tables")]
    fe_brief_bypasses = [
        bw["entity"]
        for w in b_fe.get("tableWriteChannels", [])
        for bw in w.get("bypassAndAsyncWriters", [])
    ]

    fq = run_field_query(gdir_b, prof_b, "OmsOrder.payType", cg_b)

    # Adversarial cross-repo fault & negative-control cases
    cases: list[dict[str, Any]] = []
    oms_order_java = be / "mall-mbg/src/main/java/com/macro/mall/model/OmsOrder.java"
    recv_param_java = be / "mall-admin/src/main/java/com/macro/mall/dto/OmsReceiverInfoParam.java"
    order_ctrl_java = be / "mall-admin/src/main/java/com/macro/mall/controller/OmsOrderController.java"
    fe_detail_vue = fe / "src/views/oms/order/orderDetail.vue"
    fe_list_vue = fe / "src/views/oms/order/index.vue"
    fe_order_types = fe / "src/types/order.d.ts"
    if not fe_order_types.is_file():
        fe_order_types = fe / "src/types/order.ts"

    def _run_case(cid: str, kind: str, desc: str, mutator: Any, expect_high_code: str | None) -> None:
        _git_reset_clean(be)
        _git_reset_clean(fe)
        try:
            mutator()
            cg_live = _get_code_graph(root_b, gdir_b, prof_b, sib_b, refresh=True)
            res = run_check_diff(root_b, prof_b, gdir_b, cg_live)
            high_codes = [f["code"] for f in res["findings"] if f["severity"] == "HIGH"]
            missing_targets = [f["missingFile"] for f in res["findings"] if f["severity"] == "HIGH"]
            passed = (expect_high_code in high_codes) if expect_high_code else (len(high_codes) == 0)
            cases.append({
                "id": cid,
                "kind": kind,
                "description": desc,
                "expectedHigh": expect_high_code,
                "highFindings": high_codes,
                "flaggedMissingFiles": missing_targets,
                "passed": passed,
            })
        finally:
            _git_reset_clean(be)
            _git_reset_clean(fe)

    # DF01: Backend renames OmsOrder.payType -> paymentChannel while frontend repo is untouched
    def _df01() -> None:
        txt = oms_order_java.read_text(encoding="utf-8")
        oms_order_java.write_text(txt.replace("private Integer payType;", "private Integer paymentChannel;", 1), encoding="utf-8")

    _run_case("DF01", "fault", "Backend OmsOrder renames payType -> paymentChannel while mall-admin-web Vue views untouched", _df01, "FRONTEND_DTO_FIELD_UNSYNCED")

    # DF02: Backend OmsReceiverInfoParam adds @NotBlank required field while orderDetail.vue untouched
    def _df02() -> None:
        txt = recv_param_java.read_text(encoding="utf-8")
        idx = txt.rfind("}")
        inject = "    @jakarta.validation.constraints.NotBlank\n    private String receiverEmail;\n"
        recv_param_java.write_text(txt[:idx] + inject + txt[idx:], encoding="utf-8")

    _run_case("DF02", "fault", "Backend OmsReceiverInfoParam adds @NotBlank receiverEmail while orderDetail.vue form untouched", _df02, "FRONTEND_DTO_FIELD_UNSYNCED")

    # DF03: Backend OmsOrderController renames route /update/close -> /update/closeBatch while mall-admin-web apis/order.ts untouched
    def _df03() -> None:
        txt = order_ctrl_java.read_text(encoding="utf-8")
        order_ctrl_java.write_text(txt.replace('"/update/close"', '"/update/closeBatch"', 1), encoding="utf-8")

    _run_case("DF03", "fault", "Backend OmsOrderController renames /update/close route while mall-admin-web apis/order.ts untouched", _df03, "FRONTEND_API_CONTRACT_UNSYNCED")

    # DN01: Synchronized dual-repo edit — Backend renames payType (+ bound XML resultMap) AND sibling Git repo mall-admin-web updates coupled Vue/TS files
    oms_order_xml = be / "mall-mbg/src/main/resources/com/macro/mall/mapper/OmsOrderMapper.xml"
    def _dn01() -> None:
        _df01()
        if oms_order_xml.is_file():
            oms_order_xml.write_text(
                oms_order_xml.read_text(encoding="utf-8").replace('property="payType"', 'property="paymentChannel"'),
                encoding="utf-8",
            )
        for fp in (fe_detail_vue, fe_list_vue, fe_order_types):
            if fp.is_file():
                ft = fp.read_text(encoding="utf-8")
                fp.write_text(ft.replace("payType", "paymentChannel"), encoding="utf-8")

    _run_case("DN01", "negative_control", "Synchronized dual-repo rename of payType across BOTH mall and mall-admin-web Git worktrees", _dn01, None)

    # DN02: Additive optional response field on OmsOrder (backward-compatible)
    def _dn02() -> None:
        txt = oms_order_java.read_text(encoding="utf-8")
        idx = txt.rfind("}")
        oms_order_java.write_text(txt[:idx] + "    private String buyerInternalTag;\n" + txt[idx:], encoding="utf-8")

    _run_case("DN02", "negative_control", "Backward-compatible optional field added to OmsOrder (no XML BaseResultMap break if @TableField(exist=false))",
              lambda: oms_order_java.write_text(
                  oms_order_java.read_text(encoding="utf-8").replace(
                      "private Integer payType;",
                      "private Integer payType;\n    @com.baomidou.mybatisplus.annotation.TableField(exist = false)\n    private String transientDisplayTag;",
                      1,
                  ),
                  encoding="utf-8",
              ),
              None)

    # DN03: Trailing comment on OmsOrder.payType
    _run_case(
        "DN03", "negative_control", "Trailing comment added to OmsOrder.payType field declaration",
        lambda: oms_order_java.write_text(
            oms_order_java.read_text(encoding="utf-8").replace("private Integer payType;", "private Integer payType; // 1=alipay, 2=wechat", 1),
            encoding="utf-8",
        ),
        None,
    )

    return {
        "pair": "macrozheng/mall + macrozheng/mall-admin-web",
        "backendHead": _git_head_sha(be),
        "frontendHead": _git_head_sha(fe),
        "zeroFlagDiscovery": {
            "fromBackend": sorted(auto_be_to_fe.keys()),
            "fromFrontend": sorted(auto_fe_to_be.keys()),
        },
        "coldScanSeconds": cold_s,
        "warmCacheSeconds": warm_s,
        "crossRepoHttpEdges": http_bridges,
        "endpointDtoContractEdges": dto_edges,
        "beToFeBriefHits": [f for f in be_brief_files if f.startswith("admin:")],
        "feToBeBriefBackendHits": [f for f in fe_brief_files if f.startswith("backend:")][:8],
        "feToBePenetratedTables": fe_brief_tables,
        "feToBePenetratedBypassJobs": sorted(set(fe_brief_bypasses)),
        "sixLayerFieldQuery": {
            "field": "OmsOrder.payType",
            "entityCount": len(fq["entityFields"]),
            "xmlResultMapCount": len(fq["xmlReferences"]),
            "dtoContractCount": len(fq["contractFields"]),
            "apiEndpointCount": len(fq["apiEndpoints"]),
            "frontendVueBindings": [x["file"] for x in fq["frontendUiBindings"]],
        },
        "adversarialCases": cases,
    }


def evaluate_yudao_pair(ws: Path) -> dict[str, Any]:
    be = ws / "ruoyi-vue-pro"
    fe = ws / "yudao-ui-admin-vue3"
    _git_reset_clean(be)
    _git_reset_clean(fe)

    auto_be_to_fe = _discover_candidate_siblings(be)
    auto_fe_to_be = _discover_candidate_siblings(fe)

    t0 = time.perf_counter()
    root_b, gdir_b, prof_b, sib_b = _ctx(_ns(be, fe), required=False)
    cg_b = _get_code_graph(root_b, gdir_b, prof_b, sib_b, refresh=True)
    cold_s = round(time.perf_counter() - t0, 3)

    t1 = time.perf_counter()
    _ = _get_code_graph(root_b, gdir_b, prof_b, sib_b, refresh=False)
    warm_s = round(time.perf_counter() - t1, 3)

    edges = cg_b.get("edges", [])
    nodes = cg_b.get("nodes", {})
    http_bridges = sum(1 for e in edges if e["relation"] == "CALLS_HTTP")
    dto_edges = sum(1 for e in edges if e["relation"] in ("RETURNS_DTO", "ACCEPTS_DTO"))
    perm_nodes = sum(1 for n in nodes if n.startswith("perm:"))

    b_be = build_brief(root_b, prof_b, gdir_b, sib_b, targets=["UserRespVO"], cg=cg_b)
    be_brief_files = [x["file"] for x in b_be["mustCheckTouchpoints"] + b_be["extendedTouchpoints"]]

    user_vo_java = be / "yudao-module-system/src/main/java/cn/iocoder/yudao/module/system/controller/admin/user/vo/user/UserRespVO.java"
    user_ctrl_java = be / "yudao-module-system/src/main/java/cn/iocoder/yudao/module/system/controller/admin/user/UserController.java"
    fe_user_index_vue = fe / "src/views/system/user/index.vue"

    cases: list[dict[str, Any]] = []

    def _run_ycase(cid: str, kind: str, desc: str, mutator: Any, expect_high_code: str | None) -> None:
        _git_reset_clean(be)
        _git_reset_clean(fe)
        try:
            mutator()
            cg_live = _get_code_graph(root_b, gdir_b, prof_b, sib_b, refresh=True)
            res = run_check_diff(root_b, prof_b, gdir_b, cg_live)
            high_codes = [f["code"] for f in res["findings"] if f["severity"] == "HIGH"]
            missing_targets = [f["missingFile"] for f in res["findings"] if f["severity"] == "HIGH"]
            passed = (expect_high_code in high_codes) if expect_high_code else (len(high_codes) == 0)
            cases.append({
                "id": cid,
                "kind": kind,
                "description": desc,
                "expectedHigh": expect_high_code,
                "highFindings": high_codes,
                "flaggedMissingFiles": missing_targets[:6],
                "passed": passed,
            })
        finally:
            _git_reset_clean(be)
            _git_reset_clean(fe)

    # YF01: Backend UserRespVO renames nickname -> displayNickname while yudao-ui-admin-vue3 untouched
    _run_ycase(
        "YF01", "fault",
        "Backend UserRespVO renames nickname -> displayNickname while yudao-ui-admin-vue3 TS/Vue consumers untouched",
        lambda: user_vo_java.write_text(
            user_vo_java.read_text(encoding="utf-8").replace("private String nickname;", "private String displayNickname;", 1),
            encoding="utf-8",
        ),
        "FRONTEND_DTO_FIELD_UNSYNCED",
    )

    # YF02: Backend UserController changes RBAC permission system:user:create -> system:user:create-v2 while frontend v-hasPermi untouched
    _run_ycase(
        "YF02", "fault",
        "Backend UserController mutates @PreAuthorize('system:user:create') while yudao-ui-admin-vue3 v-hasPermi untouched",
        lambda: user_ctrl_java.write_text(
            user_ctrl_java.read_text(encoding="utf-8").replace("system:user:create", "system:user:create-v2", 1),
            encoding="utf-8",
        ),
        "PERMISSION_CODE_UNSYNCED",
    )

    # YN01: Synchronized cross-repo RBAC permission rename across BOTH ruoyi-vue-pro and yudao-ui-admin-vue3
    def _yn01() -> None:
        user_ctrl_java.write_text(
            user_ctrl_java.read_text(encoding="utf-8").replace("system:user:create", "system:user:create-v2", 1),
            encoding="utf-8",
        )
        if fe_user_index_vue.is_file():
            fe_user_index_vue.write_text(
                fe_user_index_vue.read_text(encoding="utf-8").replace("system:user:create", "system:user:create-v2"),
                encoding="utf-8",
            )

    _run_ycase("YN01", "negative_control", "Synchronized cross-repo RBAC permission update in BOTH ruoyi-vue-pro and yudao-ui-admin-vue3", _yn01, None)

    return {
        "pair": "YunaiV/ruoyi-vue-pro + yudaocode/yudao-ui-admin-vue3",
        "backendHead": _git_head_sha(be),
        "frontendHead": _git_head_sha(fe),
        "zeroFlagDiscovery": {
            "fromBackend": sorted(auto_be_to_fe.keys()),
            "fromFrontend": sorted(auto_fe_to_be.keys()),
        },
        "totalGraphNodes": len(nodes),
        "totalGraphEdges": len(edges),
        "coldScanSeconds": cold_s,
        "warmCacheSeconds": warm_s,
        "crossRepoHttpEdges": http_bridges,
        "endpointDtoContractEdges": dto_edges,
        "rbacPermissionChannels": perm_nodes,
        "beToFeBriefHits": [f for f in be_brief_files if f.startswith("admin:")],
        "adversarialCases": cases,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", required=True, help="Directory containing separated FE+BE repo pairs")
    ap.add_argument("--out", default=str(REPO_ROOT / "benchmarks/results/dual-repo-benchmark.json"))
    args = ap.parse_args()

    ws = Path(args.workspace).resolve()
    mall_res = evaluate_mall_pair(ws)
    yudao_res = evaluate_yudao_pair(ws)

    all_cases = mall_res["adversarialCases"] + yudao_res["adversarialCases"]
    fault_cases = [c for c in all_cases if c["kind"] == "fault"]
    neg_cases = [c for c in all_cases if c["kind"] == "negative_control"]

    report = {
        "benchmark": "cotouch-separated-dual-repo-benchmark",
        "cotouchVersion": __version__,
        "frozenEngineSha256": compute_engine_freeze_sha256(),
        "generatedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "summary": {
            "repoPairsEvaluated": 2,
            "faultsCaught": sum(1 for c in fault_cases if c["passed"]),
            "faultsTotal": len(fault_cases),
            "falseAlarms": sum(1 for c in neg_cases if not c["passed"]),
            "negativeControlsTotal": len(neg_cases),
            "allPassed": all(c["passed"] for c in all_cases),
        },
        "pairs": [mall_res, yudao_res],
    }
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    for pair in report["pairs"]:
        print(f"=== {pair['pair']} ===")
        print("  warmCacheSeconds:", pair["warmCacheSeconds"], "crossRepoHttpEdges:", pair["crossRepoHttpEdges"], "dtoEdges:", pair["endpointDtoContractEdges"])
        print("  beToFeBriefHits:", pair["beToFeBriefHits"])
        if "feToBePenetratedTables" in pair:
            print("  feToBePenetratedTables:", pair["feToBePenetratedTables"], "bypassJobs:", pair["feToBePenetratedBypassJobs"])
        for c in pair["adversarialCases"]:
            print(f"  [{c['id']}] {'PASS' if c['passed'] else 'FAIL'} expected={c['expectedHigh']} got={c['highFindings']} missing={c['flaggedMissingFiles']}")
    return 0 if report["summary"]["allPassed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
