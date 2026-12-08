"""Regression suite for the deep-graph engine (stdlib unittest; run: python tests/test_engine.py)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))

from deep_graph import cli  # noqa: E402
from deep_graph.assist import draft_nodes, fix_anchors, run_doctor  # noqa: E402
from deep_graph.common import fingerprint, fp_walk  # noqa: E402
from deep_graph.eval import run_eval  # noqa: E402
from deep_graph.profile import ProfileError, load_profile, siblings  # noqa: E402
from deep_graph.query import run_query  # noqa: E402
from deep_graph.scan import apply_sql, parse_spring_controller, scan, write_code_graph, load_code_graph  # noqa: E402
from deep_graph.triage import triage  # noqa: E402
from deep_graph.verify import verify  # noqa: E402
from deep_graph import watermark as wm  # noqa: E402

CONTROLLER = """package demo;
import org.springframework.web.bind.annotation.*;
/** @RestController in a comment must not matter */
@RestController
@RequestMapping("/orders")
public class OrderController {
    private final OrderService orderService = null;
    @GetMapping({"/list", "simple-list"})
    public Object list() { return "x"; }
    @PostMapping
    public Object create() { return null; }
    @RequestMapping(value = "/sync", method = {RequestMethod.PUT, RequestMethod.PATCH})
    public void sync() {}
}
"""
ADVICE = "package demo;\n@ControllerAdvice(basePackages = \"demo\")\npublic class OrderAdvice { }\n"
CONST_CTRL = "package demo;\n@RestController\npublic class ConstController {\n  @GetMapping(Paths.X)\n  public void x() {}\n}\n"
SERVICE = """package demo;
public class OrderService {
    private OrderMapper orderMapper;
    @Version private Integer version;
    public void submit(Order o) { if (o.status == 1) { o.setStatus(2); } }
}
"""
LINEAGE = """---
id: lineage.order
kind: field_rule_lineage
title: Order lineage
status: ACTIVE
owners: [order]
truth_sources:
  - docs/contracts/order.md
---
# Order
- `@be-java:OrderController#list` handles `@be-api:GET /orders/list` and `@be-api:GET /orders/simple-list`
- `@be-api:POST /orders` / `@be-api:PUT /orders/sync` / `@be-api:PATCH /orders/sync`
- `@be-xml:mapper/OrderMapper.xml#selectOrders` reads `@be-db:orders.remark`
- formal: `@tla-spec:Order.tla#Inv_NoLost`
- web: `@web-api:api/order.ts#listOrders`

## Radar
- **① Variants**: none beyond base
- **② Locks**: `@be-java:OrderService#submit` uses optimistic version
"""


def _w(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def build_fixture(tmp: Path) -> Path:
    root = tmp / "app"
    j = root / "svc/src/main/java/demo"
    _w(j / "OrderController.java", CONTROLLER)
    _w(j / "OrderAdvice.java", ADVICE)
    _w(j / "ConstController.java", CONST_CTRL)
    _w(j / "OrderService.java", SERVICE)
    _w(j / "OrderMapper.java", "package demo;\npublic interface OrderMapper { }\n")
    _w(root / "svc/src/test/java/demo/OrderServiceTest.java", "class OrderServiceTest {}\n")
    _w(root / "svc/src/main/resources/mapper/OrderMapper.xml",
       '<mapper namespace="demo.OrderMapper">\n<select id="selectOrders">SELECT * FROM orders</select>\n</mapper>\n')
    _w(root / "db/migration/V1__init.sql", "CREATE TABLE orders (\n id BIGINT,\n amount DECIMAL(10,2),\n PRIMARY KEY (id)\n);\nCREATE TABLE tmp (x INT);\n")
    _w(root / "db/migration/V2__alter.sql", "ALTER TABLE orders ADD remark VARCHAR(10);\nALTER TABLE orders DROP COLUMN amount;\nDROP TABLE tmp;\n")
    _w(root / "db/migration/V10__later.sql", "ALTER TABLE orders ADD COLUMN amount2 INT;\n")
    _w(root / "docs/contracts/order.md", "# order contract\n")
    _w(root / "formal/Order.tla", "---- MODULE Order ----\nInv_NoLost == TRUE\nNext == TRUE\n====\n")
    _w(root / "tools/engine/deep_graph/__init__.py", "# vendored stand-in\n")
    web = tmp / "web"
    _w(web / "src/api/order.ts", "export const listOrders = () => request.get({ url: '/admin-api/orders/list' })\n")
    _w(web / "src/views/orders/Form.vue", "<template><div/></template>\n")
    g = root / "docs/deep-graph"
    _w(g / "README.md", "# Graph\n- [[lineage/order]]\n- [[ledgers/pending-and-drift-ledger]]\n")
    _w(g / "lineage/order.md", LINEAGE)
    _w(g / "ledgers/pending-and-drift-ledger.md",
       "---\nid: ledger\nkind: ledger_index\ntitle: Ledger\nstatus: ACTIVE\nowners: [all]\ntruth_sources:\n  - docs/contracts/order.md\n---\n# Ledger\n")
    prof = {
        "schemaVersion": 2, "projectName": "demo", "graphDir": "docs/deep-graph",
        "engineDir": "tools/engine", "gateFiles": [],
        "monitoredDirs": ["svc/src", "db"], "monitoredFiles": ["docs/contracts/order.md"],
        "siblingRepos": {"web": {"path": "../web", "readOnly": True, "srcBase": "src", "monitoredPrefixes": ["src/"]}},
        "frontendUrlStripPrefixes": ["/admin-api"],
        "radar": [{"id": "①", "name": "variants"}, {"id": "②", "name": "locks"}],
        "tla": {"dirs": ["formal"]},
        "database": {"migrationDirs": ["db/migration"]},
        "coverage": [
            {"id": "controllers", "code": "UNCOVERED_CONTROLLER", "type": "endpointControllers"},
            {"id": "endpoints", "code": "UNCOVERED_ENDPOINT", "type": "endpoints"},
            {"id": "xml", "code": "UNCOVERED_MAPPER_XML", "type": "mapperXmls"},
            {"id": "tla", "type": "tla"},
        ],
    }
    _w(g / "_meta/project-profile.json", json.dumps(prof, ensure_ascii=False, indent=2))
    return root


def ctx(root: Path, allow: bool = False):
    g = root / "docs/deep-graph"
    prof = load_profile(root, g)
    sib = siblings(root, prof)
    return g, prof, sib


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class EngineTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = build_fixture(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def verify(self, **kw):
        g, prof, sib = ctx(self.root)
        return verify(self.root, prof, g, sib, **kw)

    # ---------------------------------------------------------------- scanners
    def test_spring_parser_arrays_noarg_method_attr_and_advice(self):
        eps = {(e["method"], e["path"]) for e in parse_spring_controller(CONTROLLER, "x")}
        self.assertEqual(eps, {("GET", "/orders/list"), ("GET", "/orders/simple-list"), ("POST", "/orders"),
                               ("PUT", "/orders/sync"), ("PATCH", "/orders/sync")})
        self.assertEqual(parse_spring_controller(ADVICE, "a"), [])
        g, prof, sib = ctx(self.root)
        inv = scan(self.root, prof, sib)
        self.assertNotIn("OrderAdvice", inv["controllers"])
        self.assertTrue(any(w.startswith("ROUTE_PARSE_SKIPPED [svc/src/main/java/demo/ConstController.java]") for w in inv["warnings"]))

    def test_sql_ddl_alter_drop_and_version_order(self):
        g, prof, sib = ctx(self.root)
        inv = scan(self.root, prof, sib)
        self.assertEqual(inv["tables"]["orders"], {"id", "remark", "amount2"})
        self.assertNotIn("tmp", inv["tables"])
        t, v = {}, {}
        apply_sql("CREATE VIEW v_a AS SELECT u.id, u.name AS nick FROM u;", t, v)
        self.assertEqual(v["v_a"], {"id", "nick"})

    # ---------------------------------------------------------------- verify
    def test_valid_graph_passes_and_code_graph_is_wired(self):
        res = self.verify()
        self.assertTrue(res["ok"], res["errors"])
        g, prof, sib = ctx(self.root)
        inv = scan(self.root, prof, sib)
        rels = {(e["source"], e["relation"], e["target"]) for e in inv["edges"]}
        self.assertIn(("fe:web:api/order.ts", "CALLS_HTTP", "api:GET /orders/list"), rels)
        self.assertIn(("be:class:OrderController", "DEPENDS_ON", "be:class:OrderService"), rels)
        self.assertIn(("be:class:OrderService", "CALLS_REPO", "be:class:OrderMapper"), rels)
        self.assertIn(("be:xml:mapper/OrderMapper.xml", "READS_TABLE", "db:table:orders"), rels)

    def test_dead_anchors_detected(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-db:orders.amount` `@be-api:GET /orders/nope` `@tla-spec:Order.tla#Inv_Missing` `@be-java:OrderService#ghost`\n")
        joined = "\n".join(self.verify()["errors"])
        for code in ("DEAD_DB_COLUMN", "DEAD_API_ANCHOR", "DEAD_TLA_SYMBOL", "DEAD_JAVA_MEMBER"):
            self.assertIn(code, joined)

    def test_member_in_comment_does_not_count(self):
        _w(self.root / "svc/src/main/java/demo/OrderService.java", SERVICE.replace("public void submit", "// ghostly\n    public void submit"))
        p = self.root / "docs/deep-graph/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-java:OrderService#ghostly`\n")
        self.assertIn("DEAD_JAVA_MEMBER", "\n".join(self.verify()["errors"]))

    def test_ambiguous_requires_id_and_ledger_registration(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        base = p.read_text(encoding="utf-8")
        _w(p, base + "- [AMBIGUOUS] discount rule? see [[ledgers/pending-and-drift-ledger]]\n")
        self.assertIn("AMBIGUOUS_WITHOUT_ID", "\n".join(self.verify()["errors"]))
        _w(p, base + "- [AMBIGUOUS:AMB-001 discount rule] see [[ledgers/pending-and-drift-ledger]]\n")
        self.assertIn("UNTRACKED_AMBIGUOUS_RULE", "\n".join(self.verify()["errors"]))
        led = self.root / "docs/deep-graph/ledgers/pending-and-drift-ledger.md"
        _w(led, led.read_text(encoding="utf-8") + "| AMB-001 | lineage/order | discount rule | PM | 2026-12-01 | 2026-12-15 |\n")
        self.assertTrue(self.verify()["ok"])

    def test_radar_missing_and_na_without_reason(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        txt = p.read_text(encoding="utf-8").replace("- **② Locks**: `@be-java:OrderService#submit` uses optimistic version", "- **② Locks**: N/A")
        _w(p, txt)
        self.assertIn("RADAR_NA_WITHOUT_REASON", "\n".join(self.verify()["errors"]))
        _w(p, txt.replace("N/A", "N/A (no concurrent writer)"))
        self.assertTrue(self.verify()["ok"])
        _w(p, txt.replace("- **② Locks**: N/A", ""))
        self.assertIn("RADAR_INCOMPLETE", "\n".join(self.verify()["errors"]))

    def test_uncovered_denominators(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8").replace("`@be-api:POST /orders` / ", "").replace("`@tla-spec:Order.tla#Inv_NoLost`", "x"))
        joined = "\n".join(self.verify()["errors"])
        self.assertIn("UNCOVERED_ENDPOINT [POST /orders]", joined)
        self.assertIn("UNCOVERED_TLA_INVARIANT [Order.tla#Inv_NoLost]", joined)

    def test_fail_closed_on_missing_sibling(self):
        (self.root.parent / "web").rename(self.root.parent / "web_gone")
        res = self.verify()
        self.assertIn("SIBLING_UNAVAILABLE [web]", "\n".join(res["errors"]))
        res = self.verify(allow_missing_siblings=True)
        self.assertTrue(res["ok"] and res["degraded"])
        self.assertEqual(res["stats"]["unverified"].get("web-api"), 1)
        g, prof, sib = ctx(self.root)
        out = wm.advance(self.root, prof, g, sib, {}, "x", res)
        self.assertEqual(out["reason"], "DEGRADED_RUN")

    def test_empty_denominator(self):
        for f in (self.root / "db/migration").iterdir():
            f.unlink()
        self.assertIn("EMPTY_DENOMINATOR [tables]", "\n".join(self.verify()["errors"]))

    def test_suppressions_apply_and_expire(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-api:GET /orders/legacy`\n")
        pp = self.root / "docs/deep-graph/_meta/project-profile.json"
        prof = json.loads(pp.read_text(encoding="utf-8"))
        prof["suppressions"] = [{"code": "DEAD_API_ANCHOR", "target": "lineage/*", "reason": "scanner gap", "owner": "me", "expires": "2999-01-01"}]
        _w(pp, json.dumps(prof))
        self.assertTrue(self.verify()["ok"])
        prof["suppressions"][0]["expires"] = "2000-01-01"
        _w(pp, json.dumps(prof))
        joined = "\n".join(self.verify()["errors"])
        self.assertIn("SUPPRESSION_EXPIRED", joined)
        self.assertIn("DEAD_API_ANCHOR", joined)

    # ---------------------------------------------------------------- watermark
    def test_watermark_ack_and_gate_repin(self):
        git(self.root, "init", "-q")
        git(self.root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(self.root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
        g, prof, sib = ctx(self.root)
        ok = lambda: verify(self.root, prof, g, sib)  # noqa: E731
        first = wm.advance(self.root, prof, g, sib, {}, None, ok())
        self.assertEqual(first["reason"], "BOOTSTRAP_REQUIRES_REPIN")
        self.assertTrue(wm.advance(self.root, prof, g, sib, {}, "bootstrap approved", ok())["ok"])
        self.assertTrue(wm.status(self.root, prof, g, sib)["aligned"])

        _w(self.root / "svc/src/main/java/demo/OrderService.java", SERVICE + "// tweak\n")
        st = wm.status(self.root, prof, g, sib)
        self.assertFalse(st["aligned"])
        self.assertIn("lineage/order.md", st["impactedGraphNodes"])
        rej = wm.advance(self.root, prof, g, sib, {}, None, ok())
        self.assertEqual(rej["reason"], "STALE_IMPACTED_NODES")
        acc = wm.advance(self.root, prof, g, sib, wm.parse_acks(["lineage/order=comment only"]), None, ok())
        self.assertTrue(acc["ok"], acc)
        state = wm.load_state(g)
        self.assertEqual(state["lastAdvance"]["acks"], {"lineage/order.md": "comment only"})
        self.assertTrue(wm.status(self.root, prof, g, sib)["aligned"])
        # committing the already-watermarked change must not resurrect it as impacted
        git(self.root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "tweak")
        self.assertEqual(wm.status(self.root, prof, g, sib)["impactedGraphNodes"], [])

        _w(self.root / "tools/engine/deep_graph/__init__.py", "# relaxed gate\n")
        rej = wm.advance(self.root, prof, g, sib, {}, None, ok())
        self.assertEqual(rej["reason"], "GATE_CHANGED_REQUIRES_REPIN")
        self.assertIn("tools/engine/deep_graph/__init__.py", rej["gateChangedFiles"])
        self.assertTrue(wm.advance(self.root, prof, g, sib, {}, "user approved engine upgrade", ok())["ok"])
        self.assertEqual(len(wm.load_state(g)["gateHistory"]), 2)

        # graph edits after advance break alignment; unreachable base sha does not
        state = wm.load_state(g)
        state["repos"]["primary"]["baseCommitSha"] = "0" * 40
        _w(g / "_meta/graph-state.json", json.dumps(state))
        st = wm.status(self.root, prof, g, sib)
        self.assertTrue(st["aligned"], st)
        self.assertTrue(any(n.startswith("BASE_UNREACHABLE") for n in st["notes"]))
        _w(g / "lineage/order.md", LINEAGE + "\n")
        self.assertFalse(wm.status(self.root, prof, g, sib)["checks"]["graphContent"])

    def test_fingerprint_vectors(self):
        doc = json.loads((ENGINE / "deep_graph/fingerprint_vectors.json").read_text(encoding="utf-8"))
        for case in doc["cases"]:
            with tempfile.TemporaryDirectory() as tmp:
                r = Path(tmp)
                for rel, content in case["files"].items():
                    (r / rel).parent.mkdir(parents=True, exist_ok=True)
                    (r / rel).write_bytes(content.encode("utf-8"))
                rels = sorted(x for x in fp_walk(r, case["walkBase"]) if "." + x.rsplit(".", 1)[-1].lower() in case["extensions"])
                self.assertEqual(rels, case["expectedRels"], case["name"])
                self.assertEqual(fingerprint(r, rels), case["expectedFingerprint"], case["name"])

    # ---------------------------------------------------------------- triage / query
    def test_triage_tiers(self):
        g, prof, sib = ctx(self.root)
        res = triage(self.root, prof, g, sib, files=["svc/src/test/java/demo/OrderServiceTest.java"])
        self.assertEqual(res["tier"], "T0")
        res = triage(self.root, prof, g, sib, files=["svc/src/main/java/demo/OrderService.java"])
        self.assertEqual(res["tier"], "T2")
        self.assertTrue(any("TLA-anchored" in r or "hotspot" in r for r in res["files"][0]["reasons"]))
        res = triage(self.root, prof, g, sib, files=["svc/src/main/java/demo/OrderMapper.java"])
        self.assertEqual(res["tier"], "T1")

    def test_query_unions_code_graph(self):
        g, prof, sib = ctx(self.root)
        write_code_graph(g, scan(self.root, prof, sib))
        res = run_query(g, prof, impact="orders", code_graph=load_code_graph(g))
        cg = res["codeGraph"]
        self.assertIn("db:table:orders", cg["seeds"])
        self.assertIn("be:class:OrderMapper", cg["uncoveredByGraph"])
        self.assertIn("QUERY_TOO_SHORT", run_query(g, prof, impact="id")["error"])

    # ---------------------------------------------------------------- hygiene
    def test_profile_required_and_no_project_hardcoding(self):
        (self.root / "docs/deep-graph/_meta/project-profile.json").unlink()
        with self.assertRaises(ProfileError):
            ctx(self.root)
        repo_root = ENGINE.parent
        banned = ("ky" + "gl", "yu" + "dao", "io" + "coder", "lin" + "99", "jet" + "brains", "tok" + "less")
        for fp in repo_root.rglob("*"):
            rel_parts = fp.relative_to(repo_root).parts
            if not fp.is_file() or ".git" in rel_parts or "__pycache__" in rel_parts:
                continue
            if fp.suffix.lower() in (".py", ".md", ".json", ".toml", ".html", ".java", ".mjs", ".yml"):
                low = fp.read_text(encoding="utf-8").lower()
                for word in banned:
                    self.assertNotIn(word, low, f"forbidden internal token '{word}' found in {fp.relative_to(repo_root)}")

    def test_vendor_copies_and_manifests(self):
        dest = Path(self._tmp.name) / "vend"
        self.assertEqual(cli.main(["vendor", "--dest", str(dest)]), 0)
        man = json.loads((dest / "VENDORED.json").read_text(encoding="utf-8"))
        self.assertIn("deep_graph/verify.py", man["files"])
        self.assertIn("deep_graph/contracts.py", man["files"])
        self.assertIn("deep_graph/eval.py", man["files"])
        self.assertTrue((dest / "deep_graph/graph_template.html").is_file())

    def test_stage2_contracts_rw_writers_field_and_bridging(self):
        j = self.root / "svc/src/main/java/demo"
        _w(j / "OrderDO.java", (
            'package demo;\n@TableName("orders")\npublic class OrderDO {\n'
            '    private Long id;\n    private String remark;\n'
            '    @TableField("amount2")\n    private Integer totalAmount;\n}\n'
        ))
        _w(j / "OrderSaveReqVO.java", (
            "package demo;\npublic class OrderSaveReqVO {\n"
            "    private String remark;\n    private Integer totalAmount;\n}\n"
        ))
        _w(j / "OrderConvert.java", (
            "package demo;\n@Mapper\npublic interface OrderConvert {\n"
            '    @Mapping(source = "totalAmount", target = "totalAmount")\n'
            "    OrderDO convert(OrderSaveReqVO vo);\n}\n"
        ))
        _w(j / "OrderRule.java", "package demo;\npublic class OrderRule { public void check(OrderDO d) {} }\n")
        _w(j / "OrderMapper.java", "package demo;\npublic interface OrderMapper extends BaseMapperX<OrderDO> { }\n")
        _w(j / "OrderController.java", CONTROLLER.replace("public Object create()", "public Object create(OrderSaveReqVO req)"))
        _w(j / "OrderService.java", (
            "package demo;\npublic class OrderService {\n"
            "    private OrderMapper orderMapper;\n    private OrderConvert orderConvert;\n    private OrderRule orderRule;\n"
            "    @Version private Integer version;\n"
            "    public void submit(OrderSaveReqVO req) { OrderDO d = orderConvert.convert(req); orderRule.check(d); orderMapper.insert(d); }\n}\n"
        ))
        _w(j / "OrderRecoveryService.java", (
            "package demo;\npublic class OrderRecoveryService {\n"
            "    private OrderMapper orderMapper;\n"
            "    public void recover(OrderDO d) { orderMapper.updateById(d); }\n}\n"
        ))
        _w(self.root / "svc/src/main/resources/mapper/OrderMapper.xml", (
            '<mapper namespace="demo.OrderMapper">\n'
            '<resultMap id="BaseMap" type="demo.OrderDO"><result column="amount2" property="totalAmount"/></resultMap>\n'
            '<select id="selectOrders">SELECT * FROM orders</select>\n'
            '<update id="updateRemark">UPDATE orders SET remark = #{remark} WHERE id = #{id}</update>\n'
            '</mapper>\n'
        ))
        web = Path(self._tmp.name) / "web"
        _w(web / "src/views/orders/Form.vue", "<script setup>\nimport { listOrders } from '@/api/order'\n</script>\n")

        g, prof, sib = ctx(self.root)
        inv = scan(self.root, prof, sib)
        write_code_graph(g, inv)
        cg = load_code_graph(g)
        rels = {(e["source"], e["relation"], e["target"]) for e in inv["edges"]}

        self.assertIn(("be:class:OrderDO", "MAPS_TABLE", "db:table:orders"), rels)
        self.assertIn(("be:class:OrderMapper", "MANAGES_ENTITY", "be:class:OrderDO"), rels)
        self.assertIn(("be:class:OrderController", "USES_CONTRACT", "be:class:OrderSaveReqVO"), rels)
        self.assertIn(("be:class:OrderConvert", "CONVERTS_TYPE", "be:class:OrderDO"), rels)
        self.assertIn(("be:class:OrderService", "CALLS_REPO_WRITE", "be:class:OrderMapper"), rels)
        self.assertIn(("be:xml:mapper/OrderMapper.xml", "WRITES_TABLE", "db:table:orders"), rels)
        self.assertIn(("be:xml:mapper/OrderMapper.xml", "READS_TABLE", "db:table:orders"), rels)
        self.assertIn(("fe:web:views/orders/Form.vue", "FE_IMPORTS", "fe:web:api/order.ts"), rels)

        # Writers query separates normal vs bypass channels & links TLA invariant
        w_res = run_query(g, prof, writers="orders", code_graph=cg)
        self.assertTrue(w_res["found"])
        self.assertIn("be:class:OrderService", [x["entity"] for x in w_res["normalWriters"]])
        self.assertIn("be:class:OrderRecoveryService", [x["entity"] for x in w_res["bypassAndAsyncWriters"]])
        self.assertIn("@tla-spec:Order.tla#Inv_NoLost", w_res["tlaSpecs"])

        # Field lineage query across DB column, DO, ReqVO, Convert, XML, and docs
        f_res = run_query(g, prof, field="orders.remark", code_graph=cg)
        self.assertEqual(f_res["dbColumns"][0], {"table": "orders", "column": "remark"})
        self.assertIn("be:class:OrderDO", [x["entity"] for x in f_res["entityFields"]])
        self.assertIn("be:class:OrderSaveReqVO", [x["entity"] for x in f_res["contractFields"]])
        self.assertIn("be:xml:mapper/OrderMapper.xml", [x["xml"] for x in f_res["xmlReferences"]])

        # Unanchored ReqVO bridges via 1-hop code graph to owning lineage/order.md
        imp_vo = run_query(g, prof, impact="OrderSaveReqVO", code_graph=cg)
        self.assertEqual(imp_vo["docNodes"][0]["node"], "lineage/order.md")
        self.assertIn("bridgedVia", imp_vo["docNodes"][0])

        # Unanchored domain component OrderRule escalates to T2 via bridged TLA node
        tr = triage(self.root, prof, g, sib, files=["svc/src/main/java/demo/OrderRule.java"])
        self.assertEqual(tr["tier"], "T2")
        self.assertIn("lineage/order.md", tr["files"][0].get("inferredNodesViaCodeGraph", []))

    def test_eval_temporal_split_roles_and_governance(self):
        import shutil
        g = self.root / "docs/deep-graph"
        saved_graph = Path(self._tmp.name) / "saved_graph"
        shutil.move(str(g), str(saved_graph))

        git(self.root, "init")
        git(self.root, "config", "user.email", "t@e.st")
        git(self.root, "config", "user.name", "t")
        j = self.root / "svc/src/main/java/demo"
        _w(j / "OrderReqVO.java", "package demo;\npublic class OrderReqVO { public String remark; }\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "pre-1: initial code before graph")

        # Pre-graph co-change commit (should land in preGraph, not postGraph)
        _w(j / "OrderController.java", CONTROLLER + "// pre edit\n")
        _w(j / "OrderReqVO.java", "package demo;\npublic class OrderReqVO { public String remark; public int qty; }\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "pre-2: co-change before graph")

        # Commit the domain graph itself (birth point)
        shutil.move(str(saved_graph), str(g))
        _, prof, sib = ctx(self.root)
        vres = verify(self.root, prof, g, sib, stage="strict")
        self.assertTrue(vres["ok"], vres["errors"])
        wm.advance(self.root, prof, g, sib, {}, "bootstrap approved", vres)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "docs: add domain graph")

        # Post-graph co-change 1: Controller(uses OrderReqVO) + Service + OrderReqVO (hit!) + UnlinkedReqVO (missed!) + weak ack
        ctrl_with_vo = CONTROLLER.replace("public Object create()", "public Object create(OrderReqVO req)")
        _w(j / "UnlinkedReqVO.java", "package demo;\npublic class UnlinkedReqVO { public String x; }\n")
        _w(j / "OrderController.java", ctrl_with_vo + "// post edit 1\n")
        _w(j / "OrderService.java", SERVICE + "// post edit 1\n")
        _w(j / "OrderReqVO.java", "package demo;\npublic class OrderReqVO { public String remark; public int qty; public long ts; }\n")
        _w(j / "UnlinkedReqVO.java", "package demo;\npublic class UnlinkedReqVO { public String x; public int y; }\n")
        vres = verify(self.root, prof, g, sib, stage="strict")
        wm.advance(self.root, prof, g, sib, {"lineage/order.md": "ok"}, None, vres)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "post-1: co-change after graph")

        # Post-graph co-change 2: repeat ack on lineage/order.md with proper reason
        _w(j / "OrderController.java", ctrl_with_vo + "// post edit 2\n")
        _w(j / "OrderService.java", SERVICE + "// post edit 2\n")
        vres = verify(self.root, prof, g, sib, stage="strict")
        wm.advance(self.root, prof, g, sib, {"lineage/order.md": "internal refactor without rule change"}, None, vres)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "post-2: second post-graph change")

        rep = run_eval(self.root, prof, g, sib, split_at="auto")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["temporalSplit"]["source"], "git-first-add")
        self.assertEqual(rep["preGraph"]["commitsEvaluated"], 2)
        self.assertEqual(rep["postGraph"]["commitsEvaluated"], 2)
        self.assertGreater(rep["postGraph"]["predictors"]["union"]["meanRecall"], 0.5)
        roles = {r["role"]: r for r in rep["postGraph"]["missedByRole"]}
        self.assertLess(roles["ReqVO"]["missRate"], 1.0)
        gov = rep["governance"]
        self.assertEqual(gov["repeatedAckNodes"][0]["node"], "lineage/order.md")
        self.assertEqual(gov["repeatedAckNodes"][0]["ackCount"], 2)
        self.assertGreaterEqual(gov["weakAckCount"], 1)

    # ---------------------------------------------------------------- stage 3: cache, fix-anchors, doctor, draft
    def test_incremental_scan_cache_and_racy_invalidation(self):
        g, prof, sib = ctx(self.root)
        inv1 = scan(self.root, prof, sib, use_cache=True)
        self.assertFalse(inv1["cacheHit"])
        inv2 = scan(self.root, prof, sib, use_cache=True)
        self.assertTrue(inv2["cacheHit"])
        self.assertEqual(inv2["tables"]["orders"], {"id", "remark", "amount2"})

        # Same-byte-length edit in the exact same second must invalidate via racy-clean hash check
        ctrl_p = self.root / "svc/src/main/java/demo/OrderController.java"
        _w(ctrl_p, CONTROLLER.replace('"/list"', '"/item"'))
        inv3 = scan(self.root, prof, sib, use_cache=True)
        self.assertFalse(inv3["cacheHit"])
        self.assertIn("/orders/item", {e["path"] for e in inv3["endpoints"]})

    def test_dead_anchor_fuzzy_suggestions(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-java:OrderServic` `@be-db:orders.remrk`\n")
        joined = "\n".join(self.verify()["errors"])
        self.assertIn("OrderService", joined)
        self.assertIn("remark", joined)

    def test_fix_anchors_git_rename_and_density_advice(self):
        p = self.root / "docs/deep-graph/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-db:orders` `@be-db:orders.id` `@be-db:orders.remark` `@be-db:orders.amount2`\n")
        prof_p = self.root / "docs/deep-graph/_meta/project-profile.json"
        raw_prof = json.loads(prof_p.read_text(encoding="utf-8"))
        raw_prof["anchorDensityWarn"] = 0.2
        _w(prof_p, json.dumps(raw_prof, indent=2))

        git(self.root, "init")
        git(self.root, "config", "user.email", "t@e.st")
        git(self.root, "config", "user.name", "t")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "base")

        # Rename OrderService.java -> OrderWorkflowService.java
        old_f = self.root / "svc/src/main/java/demo/OrderService.java"
        new_f = self.root / "svc/src/main/java/demo/OrderWorkflowService.java"
        git(self.root, "mv", str(old_f), str(new_f))
        _w(new_f, SERVICE.replace("OrderService", "OrderWorkflowService"))
        ctrl_p = self.root / "svc/src/main/java/demo/OrderController.java"
        _w(ctrl_p, CONTROLLER.replace("OrderService", "OrderWorkflowService"))

        self.assertFalse(self.verify()["ok"])
        g, prof, sib = ctx(self.root)
        fix_res = fix_anchors(self.root, prof, g, sib, since_ref="HEAD", apply=True, advise_density=True)
        self.assertEqual(fix_res["appliedCount"], 1)
        self.assertEqual(fix_res["repairs"][0]["confidence"], "EXTRACTED")
        self.assertIn("@be-java:OrderWorkflowService#submit", p.read_text(encoding="utf-8"))
        self.assertTrue(self.verify()["ok"], self.verify()["errors"])

        # Density advice flags scalar columns (`remark`, `amount2`) while keeping structural `id`
        advice = fix_res["densityAdvice"][0]
        self.assertIn("@be-db:orders.remark", advice["sampleRemovable"])
        self.assertNotIn("@be-db:orders.id", advice["sampleRemovable"])

    def test_doctor_and_draft_skeletons(self):
        g, prof, sib = ctx(self.root)
        doc = run_doctor(self.root, g, [])
        self.assertTrue(doc["ok"])
        self.assertIn("spring-mybatis", doc["detectedStacks"])
        self.assertIn("tla-plus", doc["detectedStacks"])

        draft_dir = Path(self._tmp.name) / "drafts"
        dres = draft_nodes(self.root, prof, g, sib, out_dir=draft_dir)
        self.assertTrue(dres["ok"])
        self.assertGreaterEqual(len(dres["writtenFiles"]), 1)
        cap_txt = (draft_dir / dres["writtenFiles"][0]).read_text(encoding="utf-8")
        self.assertIn("@be-api:GET /orders/list", cap_txt)
        self.assertIn("@be-db:orders", cap_txt)

    # ---------------------------------------------------------------- stage 4 & 5: multi-stack E2E, rules, ack quality
    def test_fastapi_preset_end_to_end(self):
        py_root = Path(self._tmp.name) / "py_app"
        _w(py_root / "app/models/invoice.py", (
            "class Invoice:\n"
            '    __tablename__ = "invoices"\n'
            "    id: int\n"
            "    total_cents: int\n"
            "    status: str\n"
        ))
        _w(py_root / "app/schemas/invoice.py", (
            "class InvoiceCreateSchema(BaseModel):\n"
            "    total_cents: int\n"
        ))
        _w(py_root / "app/services/invoice_service.py", (
            "from app.models.invoice import Invoice\n"
            "def create_invoice(db, payload):\n"
            "    inv = Invoice()\n"
            "    db.add(inv)\n"
        ))
        _w(py_root / "app/routers/invoices.py", (
            "from app.services.invoice_service import create_invoice\n"
            'router = APIRouter(prefix="/invoices")\n'
            '@router.post("/pay")\n'
            "def pay(): pass\n"
            '@router.get("/{invoice_id}")\n'
            "def get_one(): pass\n"
        ))
        _w(py_root / "alembic/versions/V1__invoices.sql", (
            "CREATE TABLE invoices (id BIGINT, total_cents INT, status VARCHAR(16));\n"
        ))

        doc = run_doctor(py_root, py_root / "docs/deep-graph", [])
        self.assertEqual(doc["recommendedPreset"], "fastapi")
        self.assertEqual(cli.main(["init", "--root", str(py_root), "--preset", "auto", "--dry-run"]), 0)
        self.assertFalse((py_root / "docs/deep-graph").exists())
        self.assertEqual(cli.main(["init", "--root", str(py_root), "--preset", "auto"]), 0)

        g, prof, sib = ctx(py_root)
        dres = draft_nodes(py_root, prof, g, sib, write_to_graph=True)
        readme = g / "README.md"
        links = "\n".join(f"- [[{f[:-3]}]]" for f in dres["writtenFiles"])
        _w(readme, readme.read_text(encoding="utf-8") + links + "\n")

        inv = scan(py_root, prof, sib, use_cache=False)
        write_code_graph(g, inv)
        vres = verify(py_root, prof, g, sib, stage="strict", inv=inv)
        self.assertTrue(vres["ok"], vres["errors"])

        cg = load_code_graph(g)
        w_res = run_query(g, prof, writers="invoices", code_graph=cg)
        self.assertTrue(w_res["found"])
        self.assertIn("be:py:app/services/invoice_service.py", [x["entity"] for x in w_res["normalWriters"]])
        f_res = run_query(g, prof, field="invoices.total_cents", code_graph=cg)
        self.assertEqual(f_res["dbColumns"][0], {"table": "invoices", "column": "total_cents"})

    def test_nestjs_prisma_preset_end_to_end(self):
        ts_root = Path(self._tmp.name) / "nest_app"
        _w(ts_root / "prisma/schema.prisma", (
            "model Subscription {\n"
            "  id Int @id\n"
            "  planCode String @map(\"plan_code\")\n"
            "  status String\n"
            "  @@map(\"subscriptions\")\n"
            "}\n"
        ))
        _w(ts_root / "src/billing/dto/create-sub.dto.ts", (
            "export interface CreateSubDto {\n"
            "  planCode: string;\n"
            "}\n"
        ))
        _w(ts_root / "src/billing/billing.service.ts", (
            "import { CreateSubDto } from './dto/create-sub.dto';\n"
            "export class BillingService {\n"
            "  create(prisma: any, dto: CreateSubDto) { return prisma.subscription.create({ data: dto }); }\n"
            "}\n"
        ))
        _w(ts_root / "src/billing/billing.controller.ts", (
            "import { BillingService } from './billing.service';\n"
            "@Controller('billing')\n"
            "export class BillingController {\n"
            "  @Post('subscribe')\n"
            "  sub() {}\n"
            "  @Get(':id')\n"
            "  one() {}\n"
            "}\n"
        ))

        doc = run_doctor(ts_root, ts_root / "docs/deep-graph", [])
        self.assertEqual(doc["recommendedPreset"], "nestjs")
        self.assertEqual(cli.main(["init", "--root", str(ts_root), "--preset", "auto"]), 0)
        g, prof, sib = ctx(ts_root)
        dres = draft_nodes(ts_root, prof, g, sib, write_to_graph=True)
        readme = g / "README.md"
        _w(readme, readme.read_text(encoding="utf-8") + "\n".join(f"- [[{f[:-3]}]]" for f in dres["writtenFiles"]) + "\n")

        inv = scan(ts_root, prof, sib, use_cache=False)
        write_code_graph(g, inv)
        vres = verify(ts_root, prof, g, sib, stage="strict", inv=inv)
        self.assertTrue(vres["ok"], vres["errors"])
        adv = wm.advance(ts_root, prof, g, sib, {}, "initial nestjs bootstrap", vres)
        self.assertTrue(adv["ok"])

        cg = load_code_graph(g)
        w_res = run_query(g, prof, writers="subscriptions", code_graph=cg)
        self.assertTrue(w_res["found"])
        self.assertIn("be:ts:src/billing/billing.service.ts", [x["entity"] for x in w_res["normalWriters"]])

    def test_go_preset_and_structured_rules_and_ack_quality(self):
        go_root = Path(self._tmp.name) / "go_app"
        _w(go_root / "cmd/api/shipments.go", (
            "package main\n"
            "func register(mux *Mux) {\n"
            '  mux.HandleFunc("POST /shipments/{id}/dispatch", dispatch)\n'
            "}\n"
            'func dispatch() { db.Exec("UPDATE shipments SET status = 2 WHERE id = 1") }\n'
        ))
        _w(go_root / "db/migration/V1__shipments.sql", "CREATE TABLE shipments (id BIGINT, status INT);\n")
        self.assertEqual(cli.main(["init", "--root", str(go_root), "--preset", "go"]), 0)
        gg, gprof, gsib = ctx(go_root)
        ginv = scan(go_root, gprof, gsib, use_cache=False)
        self.assertIn(("POST", "/shipments/{id}/dispatch"), {(e["method"], e["path"]) for e in ginv["endpoints"]})
        self.assertIn(("be:go:cmd/api/shipments.go", "WRITES_TABLE", "db:table:shipments"),
                      {(e["source"], e["relation"], e["target"]) for e in ginv["edges"]})

        # Structured rule rows + query --rule + ack quality enforcement
        p = self.root / "docs/deep-graph/lineage/order.md"
        base_md = p.read_text(encoding="utf-8")
        valid_rules = (
            "\n## Rules\n"
            "| Rule ID | Business Rule | Ought Source | Code Reality | Status |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| RULE-ORD-01 | Paid orders lock amount | DEC-2026-04 | `@be-java:OrderService#submit` | CONTRACT_DRIFT |\n"
        )
        _w(p, base_md + valid_rules)
        res_ok = self.verify()
        self.assertTrue(res_ok["ok"], res_ok["errors"])
        self.assertEqual(res_ok["stats"]["structuredRules"], 1)

        g, prof, sib = ctx(self.root)
        rq = run_query(g, prof, rule="RULE-ORD-01")
        self.assertEqual(rq["count"], 1)
        self.assertEqual(rq["rules"][0]["oughtSource"], "DEC-2026-04")
        dq = run_query(g, prof, drifts=True)
        self.assertEqual(len(dq["ruleDrifts"]), 1)

        # Broken rule rows trigger exact error codes
        bad_rules = (
            "\n## Rules\n"
            "| Rule ID | Business Rule | Ought Source | Code Reality | Status |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| RULE-ORD-01 | Paid orders lock amount | - | none | ACTIVE |\n"
            "| RULE-ORD-01 | Duplicate ID | DEC-2 | `@be-java:OrderService#submit` | BOGUS |\n"
        )
        _w(p, base_md + bad_rules)
        joined_err = "\n".join(self.verify()["errors"])
        for code in ("RULE_MISSING_OUGHT_SOURCE", "RULE_MISSING_IS_ANCHOR", "DUPLICATE_RULE_ID", "RULE_INVALID_STATUS"):
            self.assertIn(code, joined_err)

        # Restore valid node and test weak-ack warning / rejectWeakAcks
        _w(p, base_md + valid_rules)
        git(self.root, "init")
        git(self.root, "config", "user.email", "t@e.st")
        git(self.root, "config", "user.name", "t")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "init")
        g, prof, sib = ctx(self.root)
        wm.advance(self.root, prof, g, sib, {}, "bootstrap", self.verify())
        git(self.root, "add", "-A")
        git(self.root, "commit", "-m", "state")

        _w(self.root / "svc/src/main/java/demo/OrderService.java", SERVICE + "// touch\n")
        prof["rejectWeakAcks"] = True
        rej = wm.advance(self.root, prof, g, sib, {"lineage/order.md": "ok"}, None, self.verify())
        self.assertFalse(rej["ok"])
        self.assertEqual(rej["reason"], "WEAK_ACK_REJECTED")
        prof["rejectWeakAcks"] = False
        warn_adv = wm.advance(self.root, prof, g, sib, {"lineage/order.md": "ok"}, None, self.verify())
        self.assertTrue(warn_adv["ok"])
        self.assertTrue(any("WEAK_ACK_REASON" in w for w in warn_adv["ackWarnings"]))

    def test_v241_crlf_frontmatter_prisma_map_plugins_and_demo_shop(self):
        import re
        from deep_graph import __version__

        # 1. Windows CRLF (\r\n) Markdown nodes must parse frontmatter cleanly
        p = self.root / "docs/deep-graph/lineage/order.md"
        lf_bytes = p.read_bytes().replace(b"\r\n", b"\n")
        p.write_bytes(lf_bytes.replace(b"\n", b"\r\n"))
        res_crlf = self.verify()
        self.assertTrue(res_crlf["ok"], res_crlf["errors"])

        # 2. Prisma irregular @@map table name resolves EXTRACTED WRITES_TABLE + triage inferredImpactNodes
        ts_root = Path(self._tmp.name) / "prisma_custom"
        _w(ts_root / "prisma/schema.prisma", (
            "model TaxCategory {\n"
            "  id Int @id\n"
            "  rateBps Int @map(\"rate_bps\")\n"
            "  @@map(\"tbl_tax_categories\")\n"
            "}\n"
        ))
        _w(ts_root / "src/tax/dto/update-tax.dto.ts", "export interface UpdateTaxDto { rateBps: number; }\n")
        _w(ts_root / "src/tax/tax.service.ts", (
            "import { UpdateTaxDto } from './dto/update-tax.dto';\n"
            "export class TaxService {\n"
            "  save(prisma: any, dto: UpdateTaxDto) { return prisma.taxCategory.update({ data: dto }); }\n"
            "}\n"
        ))
        _w(ts_root / "src/tax/tax.controller.ts", (
            "import { TaxService } from './tax.service';\n"
            "@Controller('tax')\n"
            "export class TaxController { @Post('save') save() {} }\n"
        ))
        self.assertEqual(cli.main(["init", "--root", str(ts_root), "--preset", "nestjs"]), 0)
        tg, tprof, tsib = ctx(ts_root)
        dres = draft_nodes(ts_root, tprof, tg, tsib, write_to_graph=True)
        _w(tg / "README.md", (tg / "README.md").read_text(encoding="utf-8") + "\n".join(f"- [[{f[:-3]}]]" for f in dres["writtenFiles"]) + "\n")
        tinv = scan(ts_root, tprof, tsib, use_cache=False)
        write_code_graph(tg, tinv)
        self.assertIn(
            ("be:ts:src/tax/tax.service.ts", "WRITES_TABLE", "db:table:tbl_tax_categories", "EXTRACTED"),
            {(e["source"], e["relation"], e["target"], e["confidence"]) for e in tinv["edges"]},
        )
        tri = triage(ts_root, tprof, tg, tsib, files=["src/tax/dto/update-tax.dto.ts"])
        self.assertIn("capabilities/cap-tax.md", tri["inferredImpactNodes"])

        # 3. Synthetic showcase examples/demo-shop passes strict verify, writers, field, and rule queries
        repo_root = ENGINE.parent
        demo_root = repo_root / "examples/demo-shop"
        dg, dprof, dsib = ctx(demo_root)
        dinv = scan(demo_root, dprof, dsib, use_cache=False)
        dvres = verify(demo_root, dprof, dg, dsib, stage="strict", inv=dinv)
        self.assertTrue(dvres["ok"], dvres["errors"])
        self.assertEqual(dvres["warnings"], [])
        dcg = {"nodes": dinv["entityNodes"], "edges": dinv["edges"], "tables": {k: sorted(v) for k, v in dinv["tables"].items()}}
        dw = run_query(dg, dprof, writers="orders", code_graph=dcg)
        self.assertIn("be:class:OrderService", [x["entity"] for x in dw["normalWriters"]])
        self.assertIn("be:class:OrderRecoveryJob", [x["entity"] for x in dw["bypassAndAsyncWriters"]])
        self.assertEqual(len(dw["tlaSpecs"]), 2)
        df = run_query(dg, dprof, field="orders.total_cents", code_graph=dcg)
        self.assertEqual(df["dbColumns"], [{"table": "orders", "column": "total_cents"}])
        dr = run_query(dg, dprof, rule="RULE-ORD-01")
        self.assertEqual(dr["count"], 1)

        # 4. Multi-tool root plugin manifests & SKILL.md relative links stay synchronized
        for mrel in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "gemini-extension.json"):
            mdata = json.loads((repo_root / mrel).read_text(encoding="utf-8"))
            self.assertEqual(mdata["version"], __version__, mrel)
        for srel in ("SKILL.md", "skills/deep-graph/SKILL.md"):
            sp = repo_root / srel
            stxt = sp.read_text(encoding="utf-8")
            for link in re.findall(r"\]\(([^)#]+)\)", stxt):
                if not link.startswith(("http://", "https://")):
                    self.assertTrue((sp.parent / link).is_file(), f"broken link '{link}' in {srel}")

        # 5. Legacy docs/domain-graph fallback & git mv birth commit preservation
        from deep_graph.eval import detect_graph_birth
        leg = Path(self._tmp.name) / "legacy_rename"
        _w(leg / ("docs/dom" + "ain-graph/README.md"), "# Legacy Graph\n")
        _w(leg / ("docs/dom" + "ain-graph/_meta/project-profile.json"),
           json.dumps({"schemaVersion": 2, "graphDir": "docs/dom" + "ain-graph"}))
        self.assertEqual(cli.main(["fingerprint", "--root", str(leg)]), 0)
        git(leg, "init", "-q")
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "birth")
        birth_sha = subprocess.run(["git", "-C", str(leg), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        git(leg, "mv", "docs/dom" + "ain-graph", "docs/deep-graph")
        _w(leg / "docs/deep-graph/_meta/project-profile.json", json.dumps({"schemaVersion": 2, "graphDir": "docs/deep-graph"}))
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "rename to deep-graph")
        detected = detect_graph_birth(leg, leg / "docs/deep-graph", None)
        self.assertEqual(detected["commit"], birth_sha)


if __name__ == "__main__":
    unittest.main(verbosity=1)
