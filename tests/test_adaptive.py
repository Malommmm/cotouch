from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from cotouch.adaptive import (
    DEFAULT_PPR_WEIGHTS,
    detect_wl_topological_deviations,
    hypergeom_upper_tail_p,
    learn_repo_edge_weights,
)


class AdaptiveKernelTest(unittest.TestCase):
    def test_cold_start_and_local_subgraph_return_uncalibrated_priors(self) -> None:
        cg = {
            "nodes": {
                "fe:api/order.ts": {"file": "fe/src/api/order.ts", "role": "fe_api"},
                "be:class:OrderController": {"file": "be/src/OrderController.java", "role": "controller"},
            },
            "edges": [
                {"source": "fe:api/order.ts", "target": "be:class:OrderController", "relation": "CALLS_HTTP"},
            ],
        }
        # 1. < 5 focused commits
        few_commits = {
            "available": True,
            "fileList": ["fe/src/api/order.ts", "be/src/OrderController.java"],
            "commits": {f"c{i:010d}": [0, 1] for i in range(4)},
        }
        res_few = learn_repo_edge_weights(cg, few_commits)
        self.assertFalse(res_few["calibrated"])
        self.assertEqual(res_few["commitsUsed"], 0)
        self.assertEqual(res_few["weights"], DEFAULT_PPR_WEIGHTS)

        # 2. Empty fileList (need_commits=False)
        empty_files = {
            "available": True,
            "fileList": [],
            "commits": {f"c{i:010d}": [0, 1] for i in range(10)},
        }
        res_empty = learn_repo_edge_weights(cg, empty_files)
        self.assertFalse(res_empty["calibrated"])
        self.assertEqual(res_empty["weights"], DEFAULT_PPR_WEIGHTS)

        # 3. localSubgraph == True must refuse to calibrate
        sub_cg = dict(cg, localSubgraph=True)
        enough_commits = {
            "available": True,
            "fileList": ["fe/src/api/order.ts", "be/src/OrderController.java"],
            "commits": {f"c{i:010d}": [0, 1] for i in range(12)},
        }
        res_sub = learn_repo_edge_weights(sub_cg, enough_commits)
        self.assertFalse(res_sub["calibrated"])
        self.assertEqual(res_sub["commitsUsed"], 0)
        self.assertEqual(res_sub["weights"], DEFAULT_PPR_WEIGHTS)

    def test_edge_weight_learner_decodes_int_commits_and_boosts_cochanging_2hop_virtual_channels(self) -> None:
        ctrl_file = "svc/src/main/java/demo/OrderController.java"
        fe_file = "web/src/api/order.ts"
        dep_file = "svc/src/main/java/demo/OrderHelper.java"
        cg = {
            "nodes": {
                "fe:api/order.ts": {"file": fe_file, "role": "fe_api"},
                # api:* carries controller's file in scan.py, so learner must detect virtual nodes by ID prefix
                "api:POST /orders": {"file": ctrl_file, "role": "api_endpoint", "method": "POST", "path": "/orders"},
                "be:class:OrderController": {"file": ctrl_file, "role": "controller"},
                "be:class:OrderHelper": {"file": dep_file, "role": "service"},
            },
            "edges": [
                {"source": "fe:api/order.ts", "target": "api:POST /orders", "relation": "CALLS_HTTP"},
                {"source": "api:POST /orders", "target": "be:class:OrderController", "relation": "HANDLED_BY"},
                {"source": "be:class:OrderController", "target": "be:class:OrderHelper", "relation": "DEPENDS_ON"},
            ],
        }
        file_list = [fe_file, ctrl_file, dep_file]
        # 25 focused commits co-changing fe_file + ctrl_file, while dep_file never co-changes
        commits = {f"sha{idx:09d}": [0, 1] for idx in range(25)}
        evo_idx = {"available": True, "fileList": file_list, "commits": commits}

        res = learn_repo_edge_weights(cg, evo_idx)
        self.assertTrue(res["calibrated"])
        self.assertEqual(res["commitsUsed"], 25)
        self.assertGreater(res["weights"]["CALLS_HTTP"], DEFAULT_PPR_WEIGHTS["CALLS_HTTP"])
        self.assertGreater(res["weights"]["HANDLED_BY"], DEFAULT_PPR_WEIGHTS["HANDLED_BY"])
        self.assertLess(res["weights"]["DEPENDS_ON"], DEFAULT_PPR_WEIGHTS["DEPENDS_ON"])

    def test_wl_endpoint_cohort_catches_missing_mutation_guard_without_flagging_get_endpoints(self) -> None:
        ctrl1 = "svc/src/main/java/demo/order/controller/OrderController.java"
        ctrl2 = "svc/src/main/java/demo/order/controller/OrderBatchController.java"
        nodes: dict[str, dict] = {
            "be:class:AuditAspect": {"file": "svc/src/main/java/demo/aspect/AuditAspect.java", "role": "aspect"},
            "be:class:OrderController": {"file": ctrl1, "role": "controller"},
            "be:class:OrderBatchController": {"file": ctrl2, "role": "controller"},
            "perm:order:edit": {"file": "", "role": "permission_code"},
        }
        edges: list[dict] = []

        # 6 POST endpoints with AuditAspect + CHECKS_PERMISSION
        post_specs = [
            ("create", ctrl1, "be:class:OrderController"),
            ("update", ctrl1, "be:class:OrderController"),
            ("submit", ctrl1, "be:class:OrderController"),
            ("approve", ctrl2, "be:class:OrderBatchController"),
            ("reject", ctrl2, "be:class:OrderBatchController"),
            ("archive", ctrl2, "be:class:OrderBatchController"),
        ]
        ctrl1_methods: list[str] = []
        ctrl2_methods: list[str] = []
        for idx, (mname, cfile, cnid) in enumerate(post_specs):
            apid = f"api:POST /orders/{mname}"
            nodes[apid] = {
                "file": cfile,
                "role": "api_endpoint",
                "method": "POST",
                "path": f"/orders/{mname}",
                "handler": mname,
            }
            edges.append({"source": apid, "target": cnid, "relation": "HANDLED_BY", "symbols": [mname]})
            edges.append({
                "source": cnid,
                "target": "perm:order:edit",
                "relation": "CHECKS_PERMISSION",
                "evidence": f"{cfile}#{mname}",
            })
            if cnid == "be:class:OrderController":
                ctrl1_methods.append(mname)
            else:
                ctrl2_methods.append(mname)

        # 1 new POST endpoint lacks CHECKS_PERMISSION (even with @RestController/@Slf4j in guardAnnotations)
        nodes["api:POST /orders/forceClose"] = {
            "file": ctrl1,
            "role": "api_endpoint",
            "method": "POST",
            "path": "/orders/forceClose",
            "handler": "forceClose",
            "guardAnnotations": [{"name": "RestController", "args": {}}, {"name": "Slf4j", "args": {}}],
        }
        edges.append({
            "source": "api:POST /orders/forceClose",
            "target": "be:class:OrderController",
            "relation": "HANDLED_BY",
            "symbols": ["forceClose"],
        })
        ctrl1_methods.append("forceClose")

        # 3 GET endpoints have no permission guard and must NOT be flagged
        for gname in ("list", "detail", "export"):
            apid = f"api:GET /orders/{gname}"
            nodes[apid] = {
                "file": ctrl1,
                "role": "api_endpoint",
                "method": "GET",
                "path": f"/orders/{gname}",
                "handler": gname,
            }
            edges.append({"source": apid, "target": "be:class:OrderController", "relation": "HANDLED_BY", "symbols": [gname]})
            ctrl1_methods.append(gname)

        # Add 20 unrelated endpoints elsewhere in the repo without CHECKS_PERMISSION so N=30, K=6, n=7, k=6
        # Also verify merged CHECKS_PERMISSION edge (single evidence on ctrl1#create + functionCalls on update/submit)
        nodes["be:class:OrderController"]["functionCalls"] = {
            "create": ["order:edit"],
            "update": ["order:edit"],
            "submit": ["order:edit"],
        }
        edges = [
            e for e in edges
            if not (e.get("relation") == "CHECKS_PERMISSION" and e.get("source") == "be:class:OrderController" and e.get("evidence") != f"{ctrl1}#create")
        ]
        for e in edges:
            if e.get("relation") == "CHECKS_PERMISSION" and e.get("source") == "be:class:OrderController":
                e["symbols"] = ["order:edit"]
        for i in range(20):
            o_ctrl = f"svc/src/main/java/demo/pub/Pub{i}Controller.java"
            ocnid = f"be:class:Pub{i}Controller"
            nodes[ocnid] = {"file": o_ctrl, "role": "controller"}
            apid = f"api:POST /pub/item{i}"
            nodes[apid] = {
                "file": o_ctrl,
                "role": "api_endpoint",
                "method": "POST",
                "path": f"/pub/item{i}",
                "handler": f"item{i}",
            }
            edges.append({"source": apid, "target": ocnid, "relation": "HANDLED_BY", "symbols": [f"item{i}"]})

        edges.append({
            "source": "be:class:AuditAspect",
            "target": "be:class:OrderController",
            "relation": "ADVISES",
            "advisedPoints": [{"pointcut": "execution(* OrderController.*(..))", "methods": ctrl1_methods, "classWide": False}],
        })
        edges.append({
            "source": "be:class:AuditAspect",
            "target": "be:class:OrderBatchController",
            "relation": "ADVISES",
            "advisedPoints": [{"pointcut": "execution(* OrderBatchController.*(..))", "methods": ctrl2_methods, "classWide": False}],
        })

        findings = detect_wl_topological_deviations({"nodes": nodes, "edges": edges})
        perm_findings = [f for f in findings if f["missingFeature"] == "CHECKS_PERMISSION"]
        self.assertEqual(len(perm_findings), 1, f"Expected single forceClose finding, got: {findings}")
        hit = perm_findings[0]
        self.assertEqual(hit["code"], "WL_TOPOLOGICAL_DEVIATION")
        self.assertEqual(hit["severity"], "MEDIUM")
        self.assertEqual(hit["confidence"], "HEURISTIC")
        self.assertEqual(hit["file"], ctrl1)
        self.assertEqual(hit["editedFile"], ctrl1)
        self.assertEqual(hit["missingFile"], ctrl1)
        self.assertIn("forceClose", hit["subject"])
        self.assertEqual(hit["consensus"], "6/7")
        self.assertLessEqual(hit["pValue"], 0.02)
        self.assertFalse(any("GET /orders/" in f["subject"] for f in findings))

        # Verify actual auth guardAnnotation (e.g. PreAuthorize) resolves CHECKS_PERMISSION cleanly
        nodes["api:POST /orders/forceClose"]["guardAnnotations"] = [
            {"name": "RestController", "args": {}},
            {"name": "PreAuthorize", "args": {"value": "hasRole('ADMIN')"}},
        ]
        guarded_findings = detect_wl_topological_deviations({"nodes": nodes, "edges": edges})
        self.assertEqual([f for f in guarded_findings if f["missingFeature"] == "CHECKS_PERMISSION"], [])

    def test_wl_table_writer_and_cross_lang_enum_cohorts(self) -> None:
        nodes: dict[str, dict] = {
            "db:table:orders": {"file": "", "role": "db_table"},
            "cache:order:detail": {"file": "", "role": "cache_key"},
            "be:class:OrderXmlMapper": {"file": "svc/src/main/java/demo/OrderXmlMapper.java", "role": "mapper"},
            "be:xml:OrderXmlMapper.xml": {"file": "svc/src/main/resources/mapper/OrderXmlMapper.xml", "role": "mapper_xml"},
            "be:class:OrderEnum": {
                "file": "svc/src/main/java/demo/OrderStatusEnum.java",
                "role": "enum",
                "enumConstants": [
                    "ORDER_DRAFT",
                    "ORDER_PENDING",
                    "ORDER_APPROVED",
                    "ORDER_REJECTED",
                    "ORDER_CANCELLED",
                ],
            },
        }
        edges: list[dict] = [
            {"source": "be:class:OrderXmlMapper", "target": "be:xml:OrderXmlMapper.xml", "relation": "BINDS_XML"},
            {"source": "be:xml:OrderXmlMapper.xml", "target": "db:table:orders", "relation": "WRITES_TABLE"},
        ]

        # 5 services write `orders` (4 via methodWriteTables, 1 via CALLS_REPO_WRITE -> Mapper -> BINDS_XML -> WRITES_TABLE)
        # and all 5 emit EVICTS_KEY -> cache:order:detail
        for i in range(5):
            snid = f"be:class:OrderSvc{i}"
            sfile = f"svc/src/main/java/demo/svc/OrderSvc{i}.java"
            smeta: dict[str, object] = {"file": sfile, "role": "service"}
            if i < 4:
                smeta["methodWriteTables"] = {"save": ["orders"]}
            else:
                edges.append({"source": snid, "target": "be:class:OrderXmlMapper", "relation": "CALLS_REPO_WRITE"})
            nodes[snid] = smeta
            edges.append({"source": snid, "target": "cache:order:detail", "relation": "EVICTS_KEY"})

        # 6th writer omits cache eviction
        outlier_svc_file = "svc/src/main/java/demo/svc/OrderImportService.java"
        nodes["be:class:OrderImportService"] = {
            "file": outlier_svc_file,
            "role": "service",
            "methodWriteTables": {"importRows": ["orders"]},
        }

        # 20 background services writing unrelated tables (no cache eviction) -> N=26, K=5, n=6, k=5
        for j in range(20):
            bnid = f"be:class:BgService{j}"
            nodes[bnid] = {
                "file": f"svc/src/main/java/demo/bg/BgService{j}.java",
                "role": "service",
                "methodWriteTables": {"run": [f"bg_table_{j}"]},
            }

        # Cross-lang enum consumers: 5 gates include ORDER_CANCELLED, 1 gate omits ORDER_CANCELLED
        for i in range(5):
            fnid = f"fe:views/order/Gate{i}.ts"
            nodes[fnid] = {
                "file": f"web/src/views/order/Gate{i}.ts",
                "role": "fe_module",
                "enumLiteralGates": [
                    {
                        "kind": "record",
                        "name": "STATUS_LABELS",
                        "line": 10,
                        "literals": ["ORDER_DRAFT", "ORDER_PENDING", "ORDER_APPROVED", "ORDER_REJECTED", "ORDER_CANCELLED"],
                    }
                ],
            }
        outlier_gate_file = "web/src/views/order/SummaryGate.ts"
        nodes["fe:views/order/SummaryGate.ts"] = {
            "file": outlier_gate_file,
            "role": "fe_module",
            "enumLiteralGates": [
                {
                    "kind": "switch",
                    "name": "renderStatus",
                    "line": 22,
                    "literals": ["ORDER_DRAFT", "ORDER_PENDING", "ORDER_APPROVED", "ORDER_REJECTED"],
                }
            ],
        }
        # Extra unrelated frontend modules for population baseline
        for j in range(20):
            nodes[f"fe:views/misc/Misc{j}.ts"] = {"file": f"web/src/views/misc/Misc{j}.ts", "role": "fe_module"}

        cg = {"nodes": nodes, "edges": edges}
        all_findings = detect_wl_topological_deviations(cg)
        self.assertTrue(
            any(f["file"] == outlier_svc_file and f["missingFeature"] == "EVICTS_KEY" and f["pValue"] <= 0.02 for f in all_findings),
            f"Missing EVICTS_KEY deviation on OrderImportService: {all_findings}",
        )
        self.assertTrue(
            any(f["file"] == outlier_gate_file and "ORDER_CANCELLED" in f["missingFeature"] and f["pValue"] <= 0.02 for f in all_findings),
            f"Missing ORDER_CANCELLED deviation on SummaryGate: {all_findings}",
        )

        # focus_files filter restricts output strictly to touched files
        focused = detect_wl_topological_deviations(cg, focus_files={outlier_svc_file})
        self.assertTrue(len(focused) >= 1)
        self.assertTrue(all(f["file"] == outlier_svc_file for f in focused))

    def test_hypergeom_exact_bounds(self) -> None:
        self.assertLess(hypergeom_upper_tail_p(30, 7, 7, 6), 0.005)
        self.assertGreater(hypergeom_upper_tail_p(20, 18, 6, 5), 0.20)
        self.assertEqual(hypergeom_upper_tail_p(10, 5, 4, 0), 1.0)
        self.assertEqual(hypergeom_upper_tail_p(10, 3, 4, 4), 0.0)

        # Small-repo exhaustive binomial fallback: N=7, K=6, n=7, k=6 (0.5**6 = 0.015625 <= 0.02)
        nodes: dict[str, dict] = {"cache:item:k": {"file": "", "role": "cache_key"}, "db:table:items": {"file": "", "role": "db_table"}}
        edges: list[dict] = []
        for i in range(7):
            snid = f"be:class:ItemSvc{i}"
            nodes[snid] = {
                "file": f"svc/src/main/java/demo/ItemSvc{i}.java",
                "role": "service",
                "methodWriteTables": {"save": ["items"]},
            }
            if i < 6:
                edges.append({"source": snid, "target": "cache:item:k", "relation": "EVICTS_KEY"})
        small_hits = detect_wl_topological_deviations({"nodes": nodes, "edges": edges})
        self.assertEqual(len(small_hits), 1)
        self.assertEqual(small_hits[0]["file"], "svc/src/main/java/demo/ItemSvc6.java")
        self.assertEqual(small_hits[0]["consensus"], "6/7")
        self.assertLessEqual(small_hits[0]["pValue"], 0.02)

    def test_cross_repo_peer_edges_not_crushed_and_partial_set_whitelists_ignored(self) -> None:
        ctrl_file = "svc/src/main/java/demo/OrderController.java"
        peer_fe = "web:api/order.ts"
        svc_file = "svc/src/main/java/demo/OrderService.java"
        xml_file = "svc/src/main/resources/mapper/OrderMapper.xml"
        helper_file = "svc/src/main/java/demo/OrderHelper.java"
        cg = {
            "nodes": {
                "fe:web:api/order.ts": {"file": peer_fe, "role": "fe_api"},
                "api:POST /orders": {"file": ctrl_file, "role": "api_endpoint", "method": "POST", "path": "/orders"},
                "be:class:OrderController": {"file": ctrl_file, "role": "controller"},
                "be:class:OrderService": {"file": svc_file, "role": "service"},
                "be:xml:OrderMapper.xml": {"file": xml_file, "role": "mapper_xml"},
                "be:class:OrderHelper": {"file": helper_file, "role": "service"},
                "be:class:NodeEnum": {
                    "file": "svc/src/main/java/demo/NodeEnum.java",
                    "role": "enum",
                    "enumConstants": ["NODE_ALPHA", "NODE_BETA", "NODE_GAMMA", "NODE_DELTA", "NODE_OMEGA"],
                },
            },
            "edges": [
                {"source": "fe:web:api/order.ts", "target": "api:POST /orders", "relation": "CALLS_HTTP"},
                {"source": "api:POST /orders", "target": "be:class:OrderController", "relation": "HANDLED_BY"},
                {"source": "be:class:OrderService", "target": "be:xml:OrderMapper.xml", "relation": "BINDS_XML"},
                {"source": "be:class:OrderService", "target": "be:class:OrderHelper", "relation": "DEPENDS_ON"},
            ],
        }
        # Single-repo evo_idx from primary backend repo (never contains `web:*` paths; helper never co-changes)
        evo_idx = {
            "available": True,
            "fileList": [ctrl_file, svc_file, xml_file, helper_file],
            "commits": {f"c{i:09d}": [0, 1, 2] for i in range(20)},
        }
        res = learn_repo_edge_weights(cg, evo_idx)
        self.assertTrue(res["calibrated"])
        # Cross-repo `web:*` CALLS_HTTP must NOT be penalized for being in a separate Git repo
        self.assertEqual(res["weights"]["CALLS_HTTP"], DEFAULT_PPR_WEIGHTS["CALLS_HTTP"])
        self.assertGreater(res["weights"]["BINDS_XML"], DEFAULT_PPR_WEIGHTS["BINDS_XML"])

        # Partial 1-element `set` whitelist must NOT enter 1-WL exhaustive enum dispatch cohorts
        for i in range(5):
            cg["nodes"][f"fe:web:views/Map{i}.ts"] = {
                "file": f"web:views/Map{i}.ts",
                "role": "fe_module",
                "enumLiteralGates": [{
                    "kind": "record",
                    "name": "LABELS",
                    "line": 1,
                    "literals": ["NODE_ALPHA", "NODE_BETA", "NODE_GAMMA", "NODE_DELTA", "NODE_OMEGA"],
                }],
            }
        cg["nodes"]["fe:web:views/AllowSet.ts"] = {
            "file": "web:views/AllowSet.ts",
            "role": "fe_module",
            "enumLiteralGates": [{
                "kind": "set",
                "name": "ALLOW_SET",
                "line": 5,
                "literals": ["NODE_ALPHA"],
            }],
        }
        wl_hits = detect_wl_topological_deviations(cg)
        self.assertFalse(any(h["file"] == "web:views/AllowSet.ts" for h in wl_hits), wl_hits)

    def test_wl_distinguishes_readonly_post_preview_check_and_skips_write_aspect_on_get(self) -> None:
        ctrl_file = "svc/src/main/java/demo/project/controller/ProjectRuleController.java"
        bpm_ctrl1 = "svc/src/main/java/demo/bpm/controller/BpmTaskController.java"
        bpm_ctrl2 = "svc/src/main/java/demo/bpm/controller/BpmCopyController.java"
        nodes: dict[str, dict] = {
            "be:class:ProjectWriteAspect": {"file": "svc/src/main/java/demo/aspect/ProjectWriteAspect.java", "role": "aspect"},
            "be:class:BpmWriteGuard": {"file": "svc/src/main/java/demo/aspect/BpmWriteGuard.java", "role": "aspect"},
            "be:class:ProjectRuleController": {
                "file": ctrl_file,
                "role": "controller",
                "methodWriteTables": {
                    "create": ["project_rule"],
                    "update": ["project_rule"],
                    "save": ["project_rule"],
                    "submit": ["project_rule"],
                    "approve": ["project_rule"],
                    "delete": ["project_rule"],
                    "archive": ["project_rule"],
                    "publish": ["project_rule"],
                    "forceSave": ["project_rule"],
                },
            },
            "be:class:BpmTaskController": {"file": bpm_ctrl1, "role": "controller"},
            "be:class:BpmCopyController": {"file": bpm_ctrl2, "role": "controller"},
        }
        edges: list[dict] = []

        advised_methods = ["create", "update", "save", "submit", "approve", "delete", "archive", "publish"]
        for mname in advised_methods + ["forceSave"]:
            apid = f"api:POST /project/rule/{mname}"
            nodes[apid] = {"file": ctrl_file, "role": "api_endpoint", "method": "POST", "path": f"/project/rule/{mname}", "handler": mname}
            edges.append({"source": apid, "target": "be:class:ProjectRuleController", "relation": "HANDLED_BY", "symbols": [mname]})

        # Read-only RPC POST endpoints (0 DB writes: /preview/{id} and /completion-score-check)
        for path_s, hname in (
            ("/project/rule/field-classification/preview/{id}", "previewFieldClassification"),
            ("/project/rule/member-adjust/completion-score-check", "checkMemberAdjustCompletionScore"),
        ):
            apid = f"api:POST {path_s}"
            nodes[apid] = {"file": ctrl_file, "role": "api_endpoint", "method": "POST", "path": path_s, "handler": hname}
            edges.append({"source": apid, "target": "be:class:ProjectRuleController", "relation": "HANDLED_BY", "symbols": [hname]})

        # Mutating POST named `/check-and- lock` delegating 1-hop via Controller functionCalls -> ServiceImpl methodWriteTables MUST stay MUTATION
        svc_iface = "be:class:ProjectRuleService"
        svc_impl = "be:class:ProjectRuleServiceImpl"
        nodes[svc_iface] = {"file": "svc/src/main/java/demo/project/service/ProjectRuleService.java", "role": "service"}
        nodes[svc_impl] = {
            "file": "svc/src/main/java/demo/project/service/ProjectRuleServiceImpl.java",
            "role": "service",
            "methodWriteTables": {"checkOrderInDb": ["project_rule"]},
        }
        nodes["be:class:ProjectRuleController"]["functionCalls"] = {"checkMutatingDelegate": ["checkOrderInDb"]}
        edges.append({"source": "be:class:ProjectRuleController", "target": svc_iface, "relation": "DEPENDS_ON"})
        edges.append({"source": svc_impl, "target": svc_iface, "relation": "IMPLEMENTS"})
        nodes["api:POST /project/rule/delegate-check"] = {
            "file": ctrl_file,
            "role": "api_endpoint",
            "method": "POST",
            "path": "/project/rule/delegate-check",
            "handler": "checkMutatingDelegate",
        }
        edges.append({
            "source": "api:POST /project/rule/delegate-check",
            "target": "be:class:ProjectRuleController",
            "relation": "HANDLED_BY",
            "symbols": ["checkMutatingDelegate"],
        })

        edges.append({
            "source": "be:class:ProjectWriteAspect",
            "target": "be:class:ProjectRuleController",
            "relation": "ADVISES",
            "advisedPoints": [{"pointcut": "@annotation(WriteGuard)", "methods": advised_methods, "classWide": False}],
        })

        # 7 GET endpoints on BpmTaskController matched by class-wide BpmWriteGuard + 1 GET on BpmCopyController without it
        for i in range(7):
            apid = f"api:GET /bpm/task/q{i}"
            nodes[apid] = {"file": bpm_ctrl1, "role": "api_endpoint", "method": "GET", "path": f"/bpm/task/q{i}", "handler": f"q{i}"}
            edges.append({"source": apid, "target": "be:class:BpmTaskController", "relation": "HANDLED_BY", "symbols": [f"q{i}"]})
        nodes["api:GET /bpm/copy/page"] = {"file": bpm_ctrl2, "role": "api_endpoint", "method": "GET", "path": "/bpm/copy/page", "handler": "getCopyPage"}
        edges.append({"source": "api:GET /bpm/copy/page", "target": "be:class:BpmCopyController", "relation": "HANDLED_BY", "symbols": ["getCopyPage"]})
        edges.append({
            "source": "be:class:BpmWriteGuard",
            "target": "be:class:BpmTaskController",
            "relation": "ADVISES",
            "advisedPoints": [{"pointcut": "within(BpmTaskController)", "methods": [], "classWide": True}],
        })

        # Background unrelated endpoints for hypergeometric population baseline
        for i in range(25):
            oc = f"svc/src/main/java/demo/misc/Misc{i}Controller.java"
            onid = f"be:class:Misc{i}Controller"
            nodes[onid] = {"file": oc, "role": "controller"}
            apid = f"api:POST /misc/op{i}"
            nodes[apid] = {"file": oc, "role": "api_endpoint", "method": "POST", "path": f"/misc/op{i}", "handler": f"op{i}"}
            edges.append({"source": apid, "target": onid, "relation": "HANDLED_BY", "symbols": [f"op{i}"]})

        findings = detect_wl_topological_deviations({"nodes": nodes, "edges": edges})
        subjects = [f["subject"] for f in findings]
        self.assertTrue(any("forceSave" in s for s in subjects), findings)
        self.assertTrue(any("checkMutatingDelegate" in s for s in subjects), findings)
        self.assertFalse(any("previewFieldClassification" in s for s in subjects), findings)
        self.assertFalse(any("checkMemberAdjustCompletionScore" in s for s in subjects), findings)
        self.assertFalse(any("getCopyPage" in s for s in subjects), findings)


if __name__ == "__main__":
    unittest.main()
