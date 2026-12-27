from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from cotouch.evolve import (
    LEARNED_RULES_SCHEMA_VERSION,
    compute_posterior_precision,
    evaluate_learned_rules,
    learned_rules_path,
    load_learned_rules,
    mine_followup_omission_pairs,
    normalize_repo_rel_path,
    reconcile_rule_telemetry,
    save_learned_rules,
    synthesize_and_verify_rules,
)
from cotouch.profile import load_profile, siblings
from cotouch.scan import build_code_graph_payload, scan


def _w(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _git_init(repo: Path, email: str = "dev@acme.test", name: str = "Dev") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True, text=True, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "config", "user.email", email], check=True, capture_output=True, text=True, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "config", "user.name", name], check=True, capture_output=True, text=True, encoding="utf-8")


def _git_commit(repo: Path, files: dict[str, str], msg: str, timestamp: int | None = None) -> str:
    for rel, body in files.items():
        _w(repo / rel, body)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True, text=True, encoding="utf-8")
    env = None
    if timestamp is not None:
        import os

        env = dict(os.environ)
        ts_str = f"{timestamp} +0000"
        env["GIT_AUTHOR_DATE"] = ts_str
        env["GIT_COMMITTER_DATE"] = ts_str
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", msg],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


class EvolveTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mine_followup_fix_pairs_and_sibling_srcbase_normalization(self) -> None:
        self.assertEqual(
            normalize_repo_rel_path("src/views/order/orderNodeGate.ts", "web", "src"),
            "web:views/order/orderNodeGate.ts",
        )
        self.assertEqual(
            normalize_repo_rel_path("./src/main/java/demo/Order.java"),
            "src/main/java/demo/Order.java",
        )
        self.assertEqual(
            normalize_repo_rel_path("web:views/order/orderNodeGate.ts", "web", "src"),
            "web:views/order/orderNodeGate.ts",
        )

        # Put primary & sibling under a shared parent, and verify root-only mode never reads sibling.
        ws = self.tmp_path / "ws_cross"
        be = ws / "be"
        web = ws / "web"
        _git_init(be)
        _git_init(web)

        base_ts = 1_750_000_000
        _git_commit(
            be,
            {"src/main/java/demo/OrderService.java": "package demo;\npublic class OrderService {}\n"},
            "init backend",
            timestamp=base_ts,
        )
        _git_commit(
            web,
            {"src/views/common/home.ts": "export const home = true;\n"},
            "init web",
            timestamp=base_ts,
        )

        # Pair 1: OrderNodeEnum -> 30 min later fix: sync frontend gate
        _git_commit(
            be,
            {"src/main/java/demo/enums/OrderNodeEnum.java": "package demo.enums;\npublic enum OrderNodeEnum { DRAFT, SUBMITTED }\n"},
            "feat: add OrderNodeEnum SUBMITTED",
            timestamp=base_ts + 3600,
        )
        _git_commit(
            web,
            {"src/views/order/orderNodeGate.ts": "export const ORDER_GATES = ['DRAFT', 'SUBMITTED'];\n"},
            "fix: sync frontend gate for order node",
            timestamp=base_ts + 5400,
        )

        # Pair 2: ReviewNodeEnum -> 45 min later fix: sync frontend gate
        _git_commit(
            be,
            {"src/main/java/demo/enums/ReviewNodeEnum.java": "package demo.enums;\npublic enum ReviewNodeEnum { PENDING, APPROVED }\n"},
            "feat: add ReviewNodeEnum APPROVED",
            timestamp=base_ts + 10800,
        )
        _git_commit(
            web,
            {"src/views/review/reviewNodeGate.ts": "export const REVIEW_GATES = ['PENDING', 'APPROVED'];\n"},
            "fix: sync frontend gate for review node",
            timestamp=base_ts + 13500,
        )

        # 30 clean backend commits unrelated to enums
        for idx in range(30):
            _git_commit(
                be,
                {"src/main/java/demo/OrderService.java": f"package demo;\npublic class OrderService {{ int v = {idx}; }}\n"},
                f"chore: update order service step {idx}",
                timestamp=base_ts + 20000 + idx * 600,
            )

        # Root-only scope (sib_map={}) must NOT read ../web
        root_only_res = mine_followup_omission_pairs(be, sib_map={})
        self.assertFalse(
            any(p["dst"].startswith("web:") for p in root_only_res["pairs"]),
            root_only_res["pairs"],
        )

        # Explicit sib_map extracts both cross-repo omission pairs with normalized web: paths
        sib_map = {"web": {"available": True, "abs": web, "srcBase": "src"}}
        cross_res = mine_followup_omission_pairs(be, sib_map=sib_map)
        pair_set = {(p["src"], p["dst"]) for p in cross_res["pairs"]}
        self.assertIn(
            ("src/main/java/demo/enums/OrderNodeEnum.java", "web:views/order/orderNodeGate.ts"),
            pair_set,
        )
        self.assertIn(
            ("src/main/java/demo/enums/ReviewNodeEnum.java", "web:views/review/reviewNodeGate.ts"),
            pair_set,
        )

    def test_cegis_tightens_broad_glob_and_blocks_rare_trigger_low_precision(self) -> None:
        ws = self.tmp_path / "ws_cegis"
        be = ws / "be"
        web = ws / "web"
        _git_init(be)
        _git_init(web)

        base_ts = 1_750_100_000
        _git_commit(
            be,
            {
                "src/main/java/demo/service/OrderService.java": "package demo.service;\npublic class OrderService {}\n",
                "src/main/java/demo/service/UserService.java": "package demo.service;\npublic class UserService {}\n",
                "src/main/java/demo/helper/RareHelper.java": "package demo.helper;\npublic class RareHelper {}\n",
            },
            "init be",
            timestamp=base_ts,
        )
        _git_commit(
            web,
            {
                "src/views/order/orderNodeGate.ts": "export const A = ['INIT'];\n",
                "src/views/review/reviewNodeGate.ts": "export const B = ['INIT'];\n",
                "src/views/misc/rareView.ts": "export const R = 1;\n",
            },
            "init web",
            timestamp=base_ts,
        )

        # Two valid enum -> gate follow-up pairs
        _git_commit(
            be,
            {"src/main/java/demo/enums/OrderNodeEnum.java": "package demo.enums;\npublic enum OrderNodeEnum { A, B }\n"},
            "feat: update OrderNodeEnum",
            timestamp=base_ts + 1000,
        )
        _git_commit(
            web,
            {"src/views/order/orderNodeGate.ts": "export const A = ['A', 'B'];\n"},
            "fix: sync orderNodeGate",
            timestamp=base_ts + 2000,
        )
        _git_commit(
            be,
            {"src/main/java/demo/enums/ReviewNodeEnum.java": "package demo.enums;\npublic enum ReviewNodeEnum { C, D }\n"},
            "feat: update ReviewNodeEnum",
            timestamp=base_ts + 4000,
        )
        _git_commit(
            web,
            {"src/views/review/reviewNodeGate.ts": "export const B = ['C', 'D'];\n"},
            "fix: sync reviewNodeGate",
            timestamp=base_ts + 5000,
        )

        # Noisy rare trigger: 1 omission pair RareHelper -> rareView, followed by 2 clean commits
        # touching RareHelper WITHOUT rareView across 100 unrelated commits.
        # Even though fp_rate = 2/100 <= 0.02, trigger_precision = 1/(1+2) = 0.33 < 0.50 -> MUST BE REJECTED!
        _git_commit(
            be,
            {"src/main/java/demo/helper/RareHelper.java": "package demo.helper;\npublic class RareHelper { int x = 1; }\n"},
            "feat: rare helper change",
            timestamp=base_ts + 7000,
        )
        _git_commit(
            web,
            {"src/views/misc/rareView.ts": "export const R = 2;\n"},
            "fix: sync rareView",
            timestamp=base_ts + 7600,
        )
        for clean_i in range(2):
            _git_commit(
                be,
                {"src/main/java/demo/helper/RareHelper.java": f"package demo.helper;\npublic class RareHelper {{ int x = {clean_i + 10}; }}\n"},
                f"refactor: internal rare helper cleanup {clean_i}",
                timestamp=base_ts + 9000 + clean_i * 500,
            )

        # 100 clean commits on services that would trigger broad `src/**/*.java`
        for idx in range(100):
            svc = "OrderService" if idx % 2 == 0 else "UserService"
            _git_commit(
                be,
                {f"src/main/java/demo/service/{svc}.java": f"package demo.service;\npublic class {svc} {{ int c = {idx}; }}\n"},
                f"chore: service logic {idx}",
                timestamp=base_ts + 15000 + idx * 300,
            )

        cg = {
            "nodes": {
                "be:enum:OrderNodeEnum": {
                    "file": "src/main/java/demo/enums/OrderNodeEnum.java",
                    "role": "enum",
                    "enumConstants": ["A", "B"],
                },
                "be:enum:ReviewNodeEnum": {
                    "file": "src/main/java/demo/enums/ReviewNodeEnum.java",
                    "role": "enum",
                    "enumConstants": ["C", "D"],
                },
                "be:class:OrderService": {"file": "src/main/java/demo/service/OrderService.java", "role": "service"},
                "be:class:UserService": {"file": "src/main/java/demo/service/UserService.java", "role": "service"},
                "be:class:RareHelper": {"file": "src/main/java/demo/helper/RareHelper.java", "role": "service"},
                "fe:mod:orderNodeGate": {
                    "file": "web:views/order/orderNodeGate.ts",
                    "role": "fe_module",
                    "enumLiteralGates": [{"name": "A", "literals": ["A", "B"]}],
                },
                "fe:mod:reviewNodeGate": {
                    "file": "web:views/review/reviewNodeGate.ts",
                    "role": "fe_module",
                    "enumLiteralGates": [{"name": "B", "literals": ["C", "D"]}],
                },
                "fe:mod:rareView": {"file": "web:views/misc/rareView.ts", "role": "fe_module"},
            },
            "edges": [],
        }

        sib_map = {"web": {"available": True, "abs": web, "srcBase": "src"}}
        res = synthesize_and_verify_rules(
            be,
            cg,
            sib_map=sib_map,
            max_commits=400,
            max_replay_commits=200,
            max_fp_rate=0.02,
            min_support=1,
        )
        accepted = res["acceptedRules"]
        self.assertTrue(accepted, res)
        enum_rules = [r for r in accepted if "Enum.java" in r["trigger"]["pathGlob"]]
        self.assertTrue(enum_rules, accepted)
        for r in enum_rules:
            self.assertLessEqual(r["evidence"]["fpRate"], 0.02)
            self.assertGreaterEqual(r["evidence"]["triggerPrecision"], 0.50)

        # Ensure RareHelper -> rareView was NOT accepted
        rare_accepted = [
            r for r in accepted
            if "RareHelper" in r["trigger"]["pathGlob"] or "rareView" in r["target"]["pathGlob"]
        ]
        self.assertEqual(rare_accepted, [], rare_accepted)
        self.assertTrue(
            any("RareHelper" in str(rej) or "rareView" in str(rej) for rej in res.get("rejectedRules", [])),
            res.get("rejectedRules"),
        )

    def test_evaluate_learned_rules_supports_off_subgraph_catalog_and_dampening(self) -> None:
        # Simulate localSubgraph where target node is NOT in cg["nodes"]
        cg_sub = {
            "localSubgraph": True,
            "nodes": {
                "be:enum:OrderNodeEnum": {
                    "file": "src/main/java/demo/enums/OrderNodeEnum.java",
                    "role": "enum",
                }
            },
            "edges": [],
        }
        all_known = [
            ("be:enum:OrderNodeEnum", "src/main/java/demo/enums/OrderNodeEnum.java", "enum"),
            ("fe:mod:orderNodeGate", "web:views/order/orderNodeGate.ts", "fe_module"),
        ]
        active_rule = {
            "id": "LRN-active01",
            "status": "ACTIVE",
            "trigger": {"role": "enum", "pathGlob": "src/main/java/**/enums/*Enum.java"},
            "target": {"role": "fe_module", "pathGlob": "web:views/**/*Gate.ts"},
            "bridge": "shared_enum_family",
            "evidence": {"support": 2, "fpRate": 0.0, "triggerPrecision": 1.0},
            "message": "Sync frontend gate when enum changes.",
        }
        noisy_rule = {
            "id": "LRN-noisy02",
            "status": "ACTIVE",
            "trigger": {"role": "enum", "pathGlob": "*Enum.java"},
            "target": {"role": "fe_module", "pathGlob": "web:views/**/*Gate.ts"},
            "bridge": "shared_stem_token",
            "evidence": {"support": 2, "fpRate": 0.01, "triggerPrecision": 0.6},
            "message": "Noisy rule.",
        }
        telemetry = {
            "LRN-active01": {"ruleId": "LRN-active01", "alpha": 5.0, "beta": 1.0, "posteriorPrecision": 5.0 / 6.0},
            "LRN-noisy02": {"ruleId": "LRN-noisy02", "alpha": 1.0, "beta": 5.0, "posteriorPrecision": 1.0 / 6.0},
        }

        ev = evaluate_learned_rules(
            cg_sub,
            {"src/main/java/demo/enums/OrderNodeEnum.java"},
            [active_rule, noisy_rule],
            telemetry,
            all_known_files=all_known,
            dampen_threshold=0.35,
        )
        self.assertEqual(len(ev["findings"]), 1, ev)
        f = ev["findings"][0]
        self.assertEqual(f["code"], "LEARNED_COCHANGE_RULE")
        self.assertEqual(f["severity"], "MEDIUM")
        self.assertEqual(f["confidence"], "HEURISTIC")
        self.assertEqual(f["ruleId"], "LRN-active01")
        self.assertEqual(f["editedFile"], "src/main/java/demo/enums/OrderNodeEnum.java")
        self.assertEqual(f["missingFile"], "web:views/order/orderNodeGate.ts")

        self.assertEqual(len(ev["dampenedBlindSpots"]), 1, ev)
        d = ev["dampenedBlindSpots"][0]
        self.assertEqual(d["ruleId"], "LRN-noisy02")
        self.assertEqual(d["severity"], "MEDIUM")

    def test_reconcile_rule_telemetry_adoption_ignore_and_idempotent_fp_flags(self) -> None:
        self.assertAlmostEqual(compute_posterior_precision(None), 0.75)

        pending = [
            {"baseSha": "sha1", "ruleId": "LRN-1", "editedFile": "src/A.java", "missingFile": "web:views/aGate.ts"},
            {"baseSha": "sha2", "ruleId": "LRN-2", "editedFile": "src/B.java", "missingFile": "web:views/bGate.ts"},
            # Degenerate self-touch observation (editedFile == missingFile) must be ignored
            {"baseSha": "sha1", "ruleId": "WL_TOPOLOGICAL_DEVIATION", "editedFile": "src/C.java", "missingFile": "src/C.java"},
            # Unresolved observation at current HEAD must remain pending
            {"baseSha": "sha3", "ruleId": "LRN-1", "editedFile": "src/A.java", "missingFile": "web:views/aGate.ts"},
        ]
        changed_by_base = {
            "sha1": {"web:views/aGate.ts"},
            "sha2": {"src/B.java"},  # missingFile was NOT touched
        }
        fp_flags = [
            {"id": "FLG-1", "kind": "false-positive", "target": "LRN-2"},
            {"id": "FLG-2", "kind": "false-positive", "target": "WL_TOPOLOGICAL_DEVIATION:endpoint_mutation:CHECKS_PERMISSION"},
            {"id": "FLG-3", "kind": "false-positive", "target": "WL_TOPOLOGICAL_DEVIATION"},
        ]

        t1, rem1 = reconcile_rule_telemetry({}, pending, "sha3", changed_by_base, fp_flags)
        self.assertEqual(len(rem1), 1)
        self.assertEqual(rem1[0]["baseSha"], "sha3")

        # LRN-1 adopted: prior (3, 1) + (1, 0) = (4, 1)
        self.assertEqual(t1["LRN-1"]["alpha"], 4.0)
        self.assertEqual(t1["LRN-1"]["beta"], 1.0)
        self.assertEqual(t1["LRN-1"]["adoptedCount"], 1)

        # LRN-2 ignored (+1 beta) + fp flag (+2.5 beta): prior (3, 1) -> (3, 4.5)
        self.assertEqual(t1["LRN-2"]["alpha"], 3.0)
        self.assertAlmostEqual(t1["LRN-2"]["beta"], 4.5)
        self.assertEqual(t1["LRN-2"]["ignoredCount"], 1)
        self.assertEqual(t1["LRN-2"]["fpFlags"], 1)

        # WL_TOPOLOGICAL_DEVIATION self-touch ignored, fp flags applied
        self.assertNotIn("adoptedCount", {k: v for k, v in t1["WL_TOPOLOGICAL_DEVIATION"].items() if v != 0})
        self.assertAlmostEqual(t1["WL_TOPOLOGICAL_DEVIATION"]["beta"], 3.5)
        self.assertAlmostEqual(t1["WL_TOPOLOGICAL_DEVIATION:endpoint_mutation:CHECKS_PERMISSION"]["beta"], 3.5)

        # Re-running with the same flags must be strictly idempotent via appliedFlagIds
        t2, rem2 = reconcile_rule_telemetry(t1, rem1, "sha3", changed_by_base, fp_flags)
        self.assertAlmostEqual(t2["LRN-2"]["beta"], 4.5)
        self.assertAlmostEqual(t2["WL_TOPOLOGICAL_DEVIATION:endpoint_mutation:CHECKS_PERMISSION"]["beta"], 3.5)
        self.assertEqual(len(rem2), 1)

    def test_save_learned_rules_merge_vs_replace_and_malformed_json_resilience(self) -> None:
        ws = self.tmp_path / "ws_store"
        ws.mkdir()

        r1 = {
            "id": "LRN-11111111",
            "status": "DISABLED",
            "trigger": {"role": "enum", "pathGlob": "*Enum.java"},
            "target": {"role": "fe_module", "pathGlob": "*Gate.ts"},
            "bridge": "shared_enum_family",
            "evidence": {"support": 2},
            "message": "Rule 1",
        }
        r2 = {
            "id": "LRN-22222222",
            "status": "ACTIVE",
            "trigger": {"role": "enum", "pathGlob": "*Status.java"},
            "target": {"role": "fe_module", "pathGlob": "*Status.ts"},
            "bridge": "shared_stem_token",
            "evidence": {"support": 3},
            "message": "Rule 2",
        }
        save_learned_rules(ws, [r1, r2], replace=True)
        doc = json.loads(learned_rules_path(ws).read_text(encoding="utf-8"))
        self.assertEqual(doc["schemaVersion"], LEARNED_RULES_SCHEMA_VERSION)

        # Default load returns only ACTIVE
        self.assertEqual([r["id"] for r in load_learned_rules(ws)], ["LRN-22222222"])
        self.assertEqual(len(load_learned_rules(ws, include_inactive=True)), 2)

        # Merge save (replace=False) attempting to re-activate LRN-11111111 preserves existing DISABLED status
        r1_active_attempt = dict(r1, status="ACTIVE", message="Updated msg")
        save_learned_rules(ws, [r1_active_attempt], replace=False)
        all_after = {r["id"]: r for r in load_learned_rules(ws, include_inactive=True)}
        self.assertEqual(all_after["LRN-11111111"]["status"], "DISABLED")
        self.assertIn("LRN-22222222", all_after)

        # Replace save drops pruned rules
        save_learned_rules(ws, [r2], replace=True)
        self.assertEqual([r["id"] for r in load_learned_rules(ws, include_inactive=True)], ["LRN-22222222"])

        # Corrupted JSON returns [] safely
        learned_rules_path(ws).write_text("{corrupt json", encoding="utf-8")
        self.assertEqual(load_learned_rules(ws, include_inactive=True), [])

    def test_zero_eval_exec_security(self) -> None:
        ws = self.tmp_path / "ws_sec"
        ws.mkdir()
        malicious_rule = {
            "id": "LRN-evil9999",
            "status": "ACTIVE",
            "trigger": {"role": "enum", "pathGlob": "__import__('os').system('echo PWNED')*"},
            "target": {"role": "fe_module", "pathGlob": "(?:[a-z]+)+$(?{eval('1/0')})"},
            "bridge": "shared_stem_token",
            "evidence": {"support": 2},
            "message": "Evil",
        }
        save_learned_rules(ws, [malicious_rule], replace=True)
        loaded = load_learned_rules(ws)
        self.assertEqual(len(loaded), 1)
        cg = {
            "nodes": {
                "a": {"file": "src/main/java/demo/OrderEnum.java", "role": "enum"},
                "b": {"file": "web:views/orderGate.ts", "role": "fe_module"},
            },
            "edges": [],
        }
        res = evaluate_learned_rules(
            cg,
            {"src/main/java/demo/OrderEnum.java"},
            loaded,
        )
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["dampenedBlindSpots"], [])

        # AST check: engine/cotouch/evolve.py must contain zero eval/exec calls
        import ast

        evolve_src = (ENGINE_DIR / "cotouch/evolve.py").read_text(encoding="utf-8")
        tree = ast.parse(evolve_src)
        forbidden_calls = [
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec")
        ]
        self.assertEqual(forbidden_calls, [])

    def test_real_scan_payload_bridges_source_target_and_enum_dispatches(self) -> None:
        ws = self.tmp_path / "ws_real_scan"
        be = ws / "be"
        web = ws / "web"
        _git_init(be)
        _git_init(web)

        base_ts = 1_750_200_000
        _git_commit(
            be,
            {
                "pom.xml": "<project><artifactId>real-scan-demo</artifactId></project>\n",
                "src/main/java/demo/entity/OrderDO.java": (
                    "package demo.entity;\n"
                    "public class OrderDO { private Long id; private String status; }\n"
                ),
                "src/main/java/demo/enums/OrderNodeEnum.java": (
                    "package demo.enums;\n"
                    "public enum OrderNodeEnum { DRAFT_NODE, SUBMITTED_NODE, APPROVED_NODE; }\n"
                ),
                "src/main/java/demo/mapper/OrderMapper.java": (
                    "package demo.mapper;\n"
                    "import demo.entity.OrderDO;\n"
                    "public interface OrderMapper { int updateStatus(OrderDO order); }\n"
                ),
                "src/main/resources/mapper/OrderMapper.xml": (
                    '<mapper namespace="demo.mapper.OrderMapper">\n'
                    '  <update id="updateStatus">UPDATE orders SET status = #{status}</update>\n'
                    "</mapper>\n"
                ),
                "src/main/java/demo/controller/OrderController.java": (
                    "package demo.controller;\n"
                    "import org.springframework.web.bind.annotation.*;\n"
                    "@RestController\n@RequestMapping(\"/orders\")\n"
                    "public class OrderController {\n"
                    "  @PostMapping(\"/submit\")\n"
                    "  public Boolean submit() { return true; }\n"
                    "}\n"
                ),
                "src/main/java/demo/service/OrderDispatchService.java": (
                    "package demo.service;\n"
                    "import demo.enums.OrderNodeEnum;\n"
                    "import java.util.Map;\n"
                    "public class OrderDispatchService {\n"
                    "  public static final Map<OrderNodeEnum, String> LABELS = Map.of(\n"
                    "    OrderNodeEnum.DRAFT_NODE, \"d\",\n"
                    "    OrderNodeEnum.SUBMITTED_NODE, \"s\",\n"
                    "    OrderNodeEnum.APPROVED_NODE, \"a\"\n"
                    "  );\n"
                    "}\n"
                ),
            },
            "init be",
            timestamp=base_ts,
        )
        _git_commit(
            web,
            {
                "package.json": '{"name": "web-real"}\n',
                "src/api/request.ts": "export default { post: (u: string) => u }\n",
                "src/api/order.ts": (
                    "import request from './request'\n"
                    "export const submitOrder = () => request.post('/orders/submit')\n"
                ),
                "src/views/order/orderNodeGate.ts": (
                    "export const ORDER_NODE_SET = new Set(['DRAFT_NODE', 'SUBMITTED_NODE', 'APPROVED_NODE'])\n"
                ),
            },
            "init web",
            timestamp=base_ts,
        )

        # Follow-up 1 (graph_1hop): OrderMapper.java -> fix OrderMapper.xml
        _git_commit(
            be,
            {
                "src/main/java/demo/mapper/OrderMapper.java": (
                    "package demo.mapper;\n"
                    "import demo.entity.OrderDO;\n"
                    "public interface OrderMapper { int updateStatus(OrderDO order); int closeOrder(Long id); }\n"
                ),
            },
            "feat: add closeOrder to OrderMapper",
            timestamp=base_ts + 1000,
        )
        _git_commit(
            be,
            {
                "src/main/resources/mapper/OrderMapper.xml": (
                    '<mapper namespace="demo.mapper.OrderMapper">\n'
                    '  <update id="updateStatus">UPDATE orders SET status = #{status}</update>\n'
                    '  <update id="closeOrder">UPDATE orders SET status = \'CLOSED\' WHERE id = #{id}</update>\n'
                    "</mapper>\n"
                ),
            },
            "fix: sync OrderMapper.xml closeOrder statement",
            timestamp=base_ts + 2000,
        )

        # Follow-up 2 (graph_2hop_channel via api:POST /orders/submit): OrderController.java -> fix web:api/order.ts
        _git_commit(
            be,
            {
                "src/main/java/demo/controller/OrderController.java": (
                    "package demo.controller;\n"
                    "import org.springframework.web.bind.annotation.*;\n"
                    "@RestController\n@RequestMapping(\"/orders\")\n"
                    "public class OrderController {\n"
                    "  @PostMapping(\"/submit\")\n"
                    "  public Boolean submit() { return true; }\n"
                    "  public int v = 1;\n"
                    "}\n"
                ),
            },
            "feat: adjust OrderController submit",
            timestamp=base_ts + 4000,
        )
        _git_commit(
            web,
            {
                "src/api/order.ts": (
                    "import request from './request'\n"
                    "export const submitOrder = () => request.post('/orders/submit')\n"
                    "export const v = 1\n"
                ),
            },
            "fix: sync web api order.ts",
            timestamp=base_ts + 5000,
        )

        # Follow-up 3 (shared_enum_family via enumConstants + enumLiteralGates): OrderNodeEnum.java -> fix web:views/order/orderNodeGate.ts
        _git_commit(
            be,
            {
                "src/main/java/demo/enums/OrderNodeEnum.java": (
                    "package demo.enums;\n"
                    "public enum OrderNodeEnum { DRAFT_NODE, SUBMITTED_NODE, APPROVED_NODE, CLOSED_NODE; }\n"
                ),
            },
            "feat: add CLOSED_NODE to OrderNodeEnum",
            timestamp=base_ts + 7000,
        )
        _git_commit(
            web,
            {
                "src/views/order/orderNodeGate.ts": (
                    "export const ORDER_NODE_SET = new Set(['DRAFT_NODE', 'SUBMITTED_NODE', 'APPROVED_NODE', 'CLOSED_NODE'])\n"
                ),
            },
            "fix: sync orderNodeGate.ts enum constants",
            timestamp=base_ts + 8000,
        )

        _w(be / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "real-scan-demo",
            "graphDir": "docs/cotouch",
            "siblingRepos": {"web": {"path": "../web", "readOnly": True, "srcBase": "src"}},
        }))
        prof = load_profile(be, be / "docs/cotouch", required=True)
        sib_map = siblings(be, prof)
        cg = build_code_graph_payload(scan(be, prof, sib_map, use_cache=False))

        # Verify canonical scan.py/contracts.py schemas in real payload
        self.assertTrue(any("source" in e and "target" in e for e in cg["edges"]), cg["edges"])
        disp_node = cg["nodes"]["be:class:OrderDispatchService"]
        self.assertTrue(
            any("constants" in d and "enum" in d for d in disp_node.get("enumDispatches") or ()),
            disp_node,
        )

        res = synthesize_and_verify_rules(be, cg, sib_map=sib_map, min_support=1)
        bridges = {(r["trigger"]["pathGlob"], r["target"]["pathGlob"], r["bridge"]) for r in res["acceptedRules"]}
        self.assertIn(
            ("src/main/java/demo/mapper/OrderMapper.java", "src/main/resources/mapper/OrderMapper.xml", "graph_1hop"),
            bridges,
            res,
        )
        self.assertIn(
            ("src/main/java/demo/controller/OrderController.java", "web:api/order.ts", "graph_2hop_channel"),
            bridges,
            res,
        )
        self.assertIn(
            ("src/main/java/demo/enums/OrderNodeEnum.java", "web:views/order/orderNodeGate.ts", "shared_enum_family"),
            bridges,
            res,
        )

        # Also verify evaluate_learned_rules matches both TS enumLiteralGates and Java enumDispatches via shared_enum_family
        # (OrderNodeEnum vs OrderDispatchService have distinct stems, so match relies strictly on enumDispatches["constants"])
        explicit_enum_rule = {
            "id": "LRN-enumdisp1",
            "status": "ACTIVE",
            "trigger": {"role": "enum", "pathGlob": "*OrderNodeEnum.java"},
            "target": {"role": "service", "pathGlob": "*OrderDispatchService.java"},
            "bridge": "shared_enum_family",
            "message": "Sync OrderDispatchService",
        }
        ev = evaluate_learned_rules(
            cg,
            {"src/main/java/demo/enums/OrderNodeEnum.java", "src/main/java/demo/controller/OrderController.java"},
            res["acceptedRules"] + [explicit_enum_rule],
        )
        found_pairs = {(f["editedFile"], f["missingFile"], f["bridge"]) for f in ev["findings"]}
        self.assertIn(
            ("src/main/java/demo/enums/OrderNodeEnum.java", "web:views/order/orderNodeGate.ts", "shared_enum_family"),
            found_pairs,
            ev,
        )
        self.assertIn(
            ("src/main/java/demo/enums/OrderNodeEnum.java", "src/main/java/demo/service/OrderDispatchService.java", "shared_enum_family"),
            found_pairs,
            ev,
        )
        self.assertIn(
            ("src/main/java/demo/controller/OrderController.java", "web:api/order.ts", "graph_2hop_channel"),
            found_pairs,
            ev,
        )

    def test_specific_glob_rejects_bare_wildcards(self) -> None:
        from cotouch.evolve import _is_specific_glob

        self.assertFalse(_is_specific_glob("*.java"))
        self.assertFalse(_is_specific_glob("*Controller.java"))
        self.assertFalse(_is_specific_glob("web:*.vue"))
        self.assertTrue(_is_specific_glob("src/main/java/**/enums/*Enum.java"))
        self.assertTrue(_is_specific_glob("web:views/order/*Gate.ts"))
        self.assertTrue(_is_specific_glob("src/OrderService.java"))

    def test_excludes_colocated_specs_and_enforces_idf_and_replay_runtime_isomorphism(self) -> None:
        ws = self.tmp_path / "ws_idf_iso"
        be = ws / "be"
        web = ws / "web"
        _git_init(be)
        _git_init(web)

        base_ts = 1_750_300_000
        # 45 classes sharing ubiquitous prefix tokens `acme` + `project` (>8% DF across workspace)
        be_init: dict[str, str] = {}
        nodes: dict[str, dict] = {}
        for i in range(42):
            f_rel = f"src/main/java/acme/project/internal/service/AcmeProjectUnit{i}Service.java"
            be_init[f_rel] = f"package acme.project.internal.service;\npublic class AcmeProjectUnit{i}Service {{}}\n"
            nodes[f"be:class:AcmeProjectUnit{i}Service"] = {"file": f_rel, "role": "service"}

        xml_rel = "src/main/resources/mapper/project/AcmeProjectContentDiffMapper.xml"
        diff_svc_rel = "src/main/java/acme/project/internal/service/AcmeProjectContentDiffService.java"
        stage_svc_rel = "src/main/java/acme/project/internal/service/AcmeProjectStageService.java"
        route_ctrl_rel = "src/main/java/acme/project/internal/controller/AcmeProjectRouteController.java"
        be_init[xml_rel] = "<mapper namespace=\"acme.Diff\"/>\n"
        be_init[diff_svc_rel] = "package acme.project.internal.service;\npublic class AcmeProjectContentDiffService {}\n"
        be_init[stage_svc_rel] = "package acme.project.internal.service;\npublic class AcmeProjectStageService {}\n"
        be_init[route_ctrl_rel] = "package acme.project.internal.controller;\npublic class AcmeProjectRouteController {}\n"
        nodes["be:xml:AcmeProjectContentDiffMapper.xml"] = {"file": xml_rel, "role": "mapper_xml"}
        nodes["be:class:AcmeProjectContentDiffService"] = {"file": diff_svc_rel, "role": "service"}
        nodes["be:class:AcmeProjectStageService"] = {"file": stage_svc_rel, "role": "service"}
        nodes["be:class:AcmeProjectRouteController"] = {"file": route_ctrl_rel, "role": "controller"}

        _git_commit(be, be_init, "init backend", timestamp=base_ts)
        _git_commit(
            web,
            {
                "src/views/EstablishForm.vue": "<template><div/></template>\n",
                "src/views/EstablishForm.spec.ts": "describe('EstablishForm', () => {})\n",
                "src/views/BudgetForm.spec.ts": "describe('BudgetForm', () => {})\n",
            },
            "init web",
            timestamp=base_ts,
        )
        nodes["fe:web:views/EstablishForm.vue"] = {"file": "web:views/EstablishForm.vue", "role": "fe_view"}

        # 1) Co-located *.spec.ts follow-up fixes MUST be ignored as unit tests (never enter learned rules)
        for k in range(3):
            _git_commit(
                web,
                {"src/views/EstablishForm.vue": f"<template><div>{k}</div></template>\n"},
                f"feat: update EstablishForm {k}",
                timestamp=base_ts + 500 + k * 600,
            )
            _git_commit(
                web,
                {
                    "src/views/EstablishForm.spec.ts": f"describe('EstablishForm', () => {{ const v = {k}; }})\n",
                    "src/views/BudgetForm.spec.ts": f"describe('BudgetForm', () => {{ const v = {k}; }})\n",
                },
                f"fix: update spec assertions {k}",
                timestamp=base_ts + 700 + k * 600,
            )

        # 2) Two follow-up fixes from xml_rel to two different services so Round 0/1 proposes `internal/**/*.java`
        for k, dst_rel in enumerate((stage_svc_rel, diff_svc_rel)):
            _git_commit(
                be,
                {xml_rel: f"<mapper namespace=\"acme.Diff\"><!-- {k} --></mapper>\n"},
                f"feat: xml update {k}",
                timestamp=base_ts + 4000 + k * 2000,
            )
            _git_commit(
                be,
                {dst_rel: f"package acme.project.internal.service;\npublic class {Path(dst_rel).stem} {{ int v = {k}; }}\n"},
                f"fix: sync service {k}",
                timestamp=base_ts + 4400 + k * 2000,
            )
        # Repeat once more so support >= 2
        for k, dst_rel in enumerate((stage_svc_rel, diff_svc_rel)):
            _git_commit(
                be,
                {xml_rel: f"<mapper namespace=\"acme.Diff\"><!-- r2_{k} --></mapper>\n"},
                f"feat: xml update r2 {k}",
                timestamp=base_ts + 9000 + k * 2000,
            )
            _git_commit(
                be,
                {dst_rel: f"package acme.project.internal.service;\npublic class {Path(dst_rel).stem} {{ int r = {k}; }}\n"},
                f"fix: sync service r2 {k}",
                timestamp=base_ts + 9400 + k * 2000,
            )

        # 3) Clean commits touching xml_rel + ONLY diff_svc_rel (1 of 44 `AcmeProject*Service.java` files)
        for idx in range(15):
            _git_commit(
                be,
                {
                    xml_rel: f"<mapper namespace=\"acme.Diff\"><!-- clean {idx} --></mapper>\n",
                    diff_svc_rel: f"package acme.project.internal.service;\npublic class AcmeProjectContentDiffService {{ int c = {idx}; }}\n",
                },
                f"feat: atomic diff xml and diff service {idx}",
                timestamp=base_ts + 20000 + idx * 500,
            )
        for idx in range(40):
            u_rel = f"src/main/java/acme/project/internal/service/AcmeProjectUnit{idx % 10}Service.java"
            _git_commit(
                be,
                {u_rel: f"package acme.project.internal.service;\npublic class AcmeProjectUnit{idx % 10}Service {{ int u = {idx}; }}\n"},
                f"chore: unit service {idx}",
                timestamp=base_ts + 35000 + idx * 300,
            )

        sib_map = {"web": {"available": True, "abs": web, "srcBase": "src"}}
        cg = {"nodes": nodes, "edges": []}
        synth = synthesize_and_verify_rules(be, cg, sib_map=sib_map, min_support=2)
        accepted = synth["acceptedRules"]

        # Must contain ZERO *.spec.ts / *.test.ts rules
        self.assertFalse(
            any(".spec." in r["trigger"]["pathGlob"] or ".spec." in r["target"]["pathGlob"] for r in accepted),
            accepted,
        )
        # Must NEVER accept high-fanout wildcard rules like `internal/**/*.java` that spray 40+ warnings at runtime
        ev_runtime = evaluate_learned_rules(cg, {xml_rel, diff_svc_rel}, accepted)
        self.assertLessEqual(
            len(ev_runtime["findings"]),
            2,
            f"Wildcard fan-out leak detected ({len(ev_runtime['findings'])} findings): {accepted}",
        )

    def test_auto_evolve_lifecycle_sqlite_store_and_json_override(self) -> None:
        from cotouch.evolve import auto_evolve_rules

        ws = self.tmp_path / "ws_auto_evo"
        be = ws / "be"
        _git_init(be)
        base_ts = 1_750_400_000
        _git_commit(
            be,
            {
                "src/main/java/demo/FeeRule.java": "package demo;\npublic class FeeRule {}\n",
                "src/main/java/demo/FeeBudgetEffect.java": "package demo;\npublic class FeeBudgetEffect {}\n",
                "src/main/java/demo/OtherSvc.java": "package demo;\npublic class OtherSvc {}\n",
            },
            "init",
            timestamp=base_ts,
        )
        for k in range(2):
            _git_commit(
                be,
                {"src/main/java/demo/FeeRule.java": f"package demo;\npublic class FeeRule {{ int v = {k}; }}\n"},
                f"feat: fee rule {k}",
                timestamp=base_ts + 1000 + k * 2000,
            )
            _git_commit(
                be,
                {"src/main/java/demo/FeeBudgetEffect.java": f"package demo;\npublic class FeeBudgetEffect {{ int v = {k}; }}\n"},
                f"fix: sync FeeBudgetEffect {k}",
                timestamp=base_ts + 1300 + k * 2000,
            )
        for idx in range(25):
            _git_commit(
                be,
                {"src/main/java/demo/OtherSvc.java": f"package demo;\npublic class OtherSvc {{ int x = {idx}; }}\n"},
                f"chore: other {idx}",
                timestamp=base_ts + 10000 + idx * 300,
            )

        cg = {
            "nodes": {
                "be:class:FeeRule": {"file": "src/main/java/demo/FeeRule.java", "role": "component"},
                "be:class:FeeBudgetEffect": {"file": "src/main/java/demo/FeeBudgetEffect.java", "role": "service"},
                "be:class:OtherSvc": {"file": "src/main/java/demo/OtherSvc.java", "role": "service"},
            },
            "edges": [],
        }

        # 1) Background post-commit mode (persist_json=False): stores in SQLite, zero .cotouch/ untracked files!
        r_bg = auto_evolve_rules(be, cg, persist_json=False)
        self.assertTrue(r_bg["evolved"], r_bg)
        self.assertGreaterEqual(r_bg["activeCount"], 1)
        self.assertFalse(learned_rules_path(be).exists())
        loaded_from_sqlite = load_learned_rules(be)
        self.assertGreaterEqual(len(loaded_from_sqlite), 1)

        # 2) Subsequent non-fix commit skips full CEGIS replay
        _git_commit(
            be,
            {"src/main/java/demo/OtherSvc.java": "package demo;\npublic class OtherSvc { int x = 999; }\n"},
            "chore: non-fix commit",
            timestamp=base_ts + 30000,
        )
        r_skip = auto_evolve_rules(be, cg, persist_json=False)
        self.assertFalse(r_skip["evolved"], r_skip)
        self.assertEqual(r_skip.get("reason"), "no_new_fix_commits")

        # 3) Explicit DISABLED tombstone in .cotouch/learned-rules.json overrides SQLite auto-learned rule
        disabled_copy = dict(loaded_from_sqlite[0], status="DISABLED")
        save_learned_rules(be, [disabled_copy], replace=True)
        self.assertEqual([r["id"] for r in load_learned_rules(be) if r["id"] == disabled_copy["id"]], [])

        # 4) `prune --prune-learned-rules` preserves valid DISABLED tombstones in JSON so disabled rules never resurrect
        from cotouch.hygiene import run_prune_audit
        pr = run_prune_audit(be, {}, be / "docs/cotouch", prune_learned_rules=True)
        self.assertTrue(pr["ok"])
        retained_in_json = load_learned_rules(be, include_inactive=True, include_store=False)
        self.assertIn(disabled_copy["id"], [r["id"] for r in retained_in_json])
        self.assertEqual([r["id"] for r in load_learned_rules(be) if r["id"] == disabled_copy["id"]], [])

        # 5) Co-located *.spec.ts in changed_files never triggers broad `**/*.ts` learned rules
        broad_ts_rule = {
            "id": "LRN-broadts1",
            "status": "ACTIVE",
            "trigger": {"role": "fe_module", "pathGlob": "web:views/**/*.ts"},
            "target": {"role": "fe_view", "pathGlob": "web:views/**/*.vue"},
            "bridge": "shared_stem_token",
            "message": "Should not fire on spec",
        }
        cg_ts = {
            "nodes": {"fe:web:views/OrderForm.vue": {"file": "web:views/OrderForm.vue", "role": "fe_view"}},
            "edges": [],
        }
        ev_spec = evaluate_learned_rules(cg_ts, {"web:views/OrderForm.spec.ts"}, [broad_ts_rule])
        self.assertEqual(ev_spec["findings"], [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
