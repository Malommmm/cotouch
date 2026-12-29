"""Regression suite for the cotouch engine (stdlib unittest; run: python tests/test_engine.py)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE))

from cotouch import cli  # noqa: E402
from cotouch.assist import draft_nodes, fix_anchors, run_doctor  # noqa: E402
from cotouch.common import fingerprint, fp_walk  # noqa: E402
from cotouch.eval import run_eval  # noqa: E402
from cotouch.profile import ProfileError, load_profile, siblings  # noqa: E402
from cotouch.query import run_query  # noqa: E402
from cotouch.scan import apply_sql, parse_spring_controller, scan, write_code_graph, load_code_graph  # noqa: E402
from cotouch.triage import triage  # noqa: E402
from cotouch.verify import verify  # noqa: E402
from cotouch import watermark as wm  # noqa: E402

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


def _git_init_commit(repo: Path, files: dict[str, str], msg: str = "init") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    for rel, content in files.items():
        _w(repo / rel, content)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", msg], check=True)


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
    _w(root / "tools/engine/cotouch/__init__.py", "# vendored stand-in\n")
    web = tmp / "web"
    _w(web / "src/api/order.ts", "export const listOrders = () => request.get({ url: '/admin-api/orders/list' })\n")
    _w(web / "src/views/orders/Form.vue", "<template><div/></template>\n")
    g = root / "docs/cotouch"
    _w(g / "README.md", "# Graph\n- [[lineage/order]]\n- [[ledgers/pending-and-drift-ledger]]\n")
    _w(g / "lineage/order.md", LINEAGE)
    _w(g / "ledgers/pending-and-drift-ledger.md",
       "---\nid: ledger\nkind: ledger_index\ntitle: Ledger\nstatus: ACTIVE\nowners: [all]\ntruth_sources:\n  - docs/contracts/order.md\n---\n# Ledger\n")
    prof = {
        "schemaVersion": 2, "projectName": "demo", "graphDir": "docs/cotouch",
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
    g = root / "docs/cotouch"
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
        p = self.root / "docs/cotouch/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-db:orders.amount` `@be-api:GET /orders/nope` `@tla-spec:Order.tla#Inv_Missing` `@be-java:OrderService#ghost`\n")
        joined = "\n".join(self.verify()["errors"])
        for code in ("DEAD_DB_COLUMN", "DEAD_API_ANCHOR", "DEAD_TLA_SYMBOL", "DEAD_JAVA_MEMBER"):
            self.assertIn(code, joined)

    def test_member_in_comment_does_not_count(self):
        _w(self.root / "svc/src/main/java/demo/OrderService.java", SERVICE.replace("public void submit", "// ghostly\n    public void submit"))
        p = self.root / "docs/cotouch/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-java:OrderService#ghostly`\n")
        self.assertIn("DEAD_JAVA_MEMBER", "\n".join(self.verify()["errors"]))

    def test_ambiguous_requires_id_and_ledger_registration(self):
        p = self.root / "docs/cotouch/lineage/order.md"
        base = p.read_text(encoding="utf-8")
        _w(p, base + "- [AMBIGUOUS] discount rule? see [[ledgers/pending-and-drift-ledger]]\n")
        self.assertIn("AMBIGUOUS_WITHOUT_ID", "\n".join(self.verify()["errors"]))
        _w(p, base + "- [AMBIGUOUS:AMB-001 discount rule] see [[ledgers/pending-and-drift-ledger]]\n")
        self.assertIn("UNTRACKED_AMBIGUOUS_RULE", "\n".join(self.verify()["errors"]))
        led = self.root / "docs/cotouch/ledgers/pending-and-drift-ledger.md"
        _w(led, led.read_text(encoding="utf-8") + "| AMB-001 | lineage/order | discount rule | PM | 2026-12-01 | 2026-12-15 |\n")
        self.assertTrue(self.verify()["ok"])

    def test_radar_missing_and_na_without_reason(self):
        p = self.root / "docs/cotouch/lineage/order.md"
        txt = p.read_text(encoding="utf-8").replace("- **② Locks**: `@be-java:OrderService#submit` uses optimistic version", "- **② Locks**: N/A")
        _w(p, txt)
        self.assertIn("RADAR_NA_WITHOUT_REASON", "\n".join(self.verify()["errors"]))
        _w(p, txt.replace("N/A", "N/A (no concurrent writer)"))
        self.assertTrue(self.verify()["ok"])
        _w(p, txt.replace("- **② Locks**: N/A", ""))
        self.assertIn("RADAR_INCOMPLETE", "\n".join(self.verify()["errors"]))

    def test_uncovered_denominators(self):
        p = self.root / "docs/cotouch/lineage/order.md"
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
        p = self.root / "docs/cotouch/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-api:GET /orders/legacy`\n")
        pp = self.root / "docs/cotouch/_meta/project-profile.json"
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

        _w(self.root / "tools/engine/cotouch/__init__.py", "# relaxed gate\n")
        rej = wm.advance(self.root, prof, g, sib, {}, None, ok())
        self.assertEqual(rej["reason"], "GATE_CHANGED_REQUIRES_REPIN")
        self.assertIn("tools/engine/cotouch/__init__.py", rej["gateChangedFiles"])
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
        doc = json.loads((ENGINE / "cotouch/fingerprint_vectors.json").read_text(encoding="utf-8"))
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
        (self.root / "docs/cotouch/_meta/project-profile.json").unlink()
        with self.assertRaises(ProfileError):
            ctx(self.root)
        repo_root = ENGINE.parent
        banned_everywhere = ("ky" + "gl", "lin" + "99", "jet" + "brains", "tok" + "less")
        banned_outside_benchmarks = ("yu" + "dao", "io" + "coder")
        banned_in_engine = ("yu" + "dao", "io" + "coder", "jee" + "cg", "macro" + "zheng", "dro" + "mara", "pure-" + "admin")
        for fp in repo_root.rglob("*"):
            rel_parts = fp.relative_to(repo_root).parts
            if (
                not fp.is_file()
                or ".git" in rel_parts
                or "target" in rel_parts
                or "node_modules" in rel_parts
                or "__pycache__" in rel_parts
                or any(p.endswith(".egg-info") for p in rel_parts)
            ):
                continue
            if rel_parts and rel_parts[0] in ("engine", "gates", "schemas", "skills"):
                low_eng = fp.read_text(encoding="utf-8", errors="ignore").lower()
                for b_eng in banned_in_engine:
                    self.assertNotIn(b_eng, low_eng, f"benchmark target token '{b_eng}' leaked into {fp}")
            if fp.suffix.lower() in (".py", ".md", ".json", ".toml", ".html", ".java", ".mjs", ".yml"):
                low = fp.read_text(encoding="utf-8").lower()
                for word in banned_everywhere:
                    self.assertNotIn(word, low, f"forbidden internal token '{word}' found in {fp.relative_to(repo_root)}")
                if not rel_parts or rel_parts[0] != "benchmarks":
                    for word in banned_outside_benchmarks:
                        self.assertNotIn(word, low, f"forbidden OSS-target hardcoding '{word}' found in {fp.relative_to(repo_root)}")

    def test_vendor_copies_and_manifests(self):
        dest = Path(self._tmp.name) / "vend"
        self.assertEqual(cli.main(["vendor", "--dest", str(dest)]), 0)
        man = json.loads((dest / "VENDORED.json").read_text(encoding="utf-8"))
        self.assertIn("cotouch/verify.py", man["files"])
        self.assertIn("cotouch/contracts.py", man["files"])
        self.assertIn("cotouch/eval.py", man["files"])
        self.assertTrue((dest / "cotouch/graph_template.html").is_file())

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
        g = self.root / "docs/cotouch"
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
        p = self.root / "docs/cotouch/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-java:OrderServic` `@be-db:orders.remrk`\n")
        joined = "\n".join(self.verify()["errors"])
        self.assertIn("OrderService", joined)
        self.assertIn("remark", joined)

    def test_fix_anchors_git_rename_and_density_advice(self):
        p = self.root / "docs/cotouch/lineage/order.md"
        _w(p, p.read_text(encoding="utf-8") + "- `@be-db:orders` `@be-db:orders.id` `@be-db:orders.remark` `@be-db:orders.amount2`\n")
        prof_p = self.root / "docs/cotouch/_meta/project-profile.json"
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

        doc = run_doctor(py_root, py_root / "docs/cotouch", [])
        self.assertEqual(doc["recommendedPreset"], "fastapi")
        self.assertEqual(cli.main(["init", "--root", str(py_root), "--preset", "auto", "--dry-run"]), 0)
        self.assertFalse((py_root / "docs/cotouch").exists())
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

        doc = run_doctor(ts_root, ts_root / "docs/cotouch", [])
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
        p = self.root / "docs/cotouch/lineage/order.md"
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
        from cotouch import __version__

        # 1. Windows CRLF (\r\n) Markdown nodes must parse frontmatter cleanly
        p = self.root / "docs/cotouch/lineage/order.md"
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
        for srel in ("skills/cotouch/SKILL.md", "skills/cotouch-audit/SKILL.md", "skills/cotouch-curate/SKILL.md"):
            sp = repo_root / srel
            stxt = sp.read_text(encoding="utf-8")
            for link in re.findall(r"\]\(([^)#]+)\)", stxt):
                if not link.startswith(("http://", "https://")):
                    self.assertTrue((sp.parent / link).is_file(), f"broken link '{link}' in {srel}")
        curate_txt = (repo_root / "skills/cotouch-curate/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("disable-model-invocation: true", curate_txt)
        claude_plugin = json.loads((repo_root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_plugin.get("hooks"), "./hooks/hooks.json")
        plugin_hooks = json.loads((repo_root / "hooks/hooks.json").read_text(encoding="utf-8"))
        self.assertIn("PreToolUse", plugin_hooks.get("hooks") or {})
        self.assertIn("SessionStart", plugin_hooks.get("hooks") or {})
        pyproj_txt = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
        self.assertNotIn("deep-graph =", pyproj_txt)
        self.assertNotIn("domain-graph =", pyproj_txt)

        # 5. `git mv` birth commit preservation when moving an existing graph into docs/cotouch
        from cotouch.eval import detect_graph_birth
        leg = Path(self._tmp.name) / "legacy_rename"
        _w(leg / "docs/old-graph/README.md", "# Old Graph\n")
        _w(leg / "docs/old-graph/_meta/project-profile.json",
           json.dumps({"schemaVersion": 2, "graphDir": "docs/old-graph"}))
        git(leg, "init", "-q")
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "birth")
        birth_sha = subprocess.run(
            ["git", "-C", str(leg), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout.strip()
        git(leg, "mv", "docs/old-graph", "docs/cotouch")
        _w(leg / "docs/cotouch/_meta/project-profile.json", json.dumps({"schemaVersion": 2, "graphDir": "docs/cotouch"}))
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(leg, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "rename to cotouch")
        detected = detect_graph_birth(leg, leg / "docs/cotouch", None)
        self.assertEqual(detected["commit"], birth_sha)

    # ---------------------------------------------------------------- v2.6.0
    def test_v260_vue_standalone_frontend_routes_stores_writers_and_verify(self):
        from cotouch.assist import run_doctor

        fe = Path(self._tmp.name) / "vue_standalone"
        _w(fe / "src/stores/cart.ts", (
            "import { defineStore } from 'pinia';\n"
            "export const useCartStore = defineStore('cart', {\n"
            "  state: () => ({ itemCount: 0, couponCode: '' }),\n"
            "  actions: { addItem() { this.itemCount++; } },\n"
            "});\n"
        ))
        _w(fe / "src/api/orders.ts", (
            "import axios from 'axios';\n"
            "export interface CheckoutForm {\n"
            "  totalAmount: number;\n"
            "  couponCode?: string;\n"
            "}\n"
            "export function submitCheckout(data: CheckoutForm) {\n"
            "  return axios.post('/api/orders/checkout', data);\n"
            "}\n"
        ))
        _w(fe / "src/views/orders/OrderList.vue", (
            "<script setup lang='ts'>\n"
            "import { useCartStore } from '@/stores/cart';\n"
            "const cart = useCartStore();\n"
            "console.log(cart.itemCount);\n"
            "</script>\n"
        ))
        _w(fe / "src/views/orders/OrderDetail.vue", (
            "<script setup lang='ts'>\n"
            "import { useCartStore } from '@/stores/cart';\n"
            "import { submitCheckout } from '@/api/orders';\n"
            "const cart = useCartStore();\n"
            "function buy() { cart.addItem(); submitCheckout({ totalAmount: 100 }); }\n"
            "</script>\n"
        ))
        _w(fe / "src/router/guard.ts", (
            "import { useCartStore } from '@/stores/cart';\n"
            "export function registerAuthGuard(router: any) {\n"
            "  router.beforeEach(() => { const cart = useCartStore(); cart.$reset(); });\n"
            "}\n"
        ))
        _w(fe / "src/router/index.ts", (
            "export const routes = [\n"
            "  {\n"
            "    path: '/orders',\n"
            "    name: 'OrderRoot',\n"
            "    component: () => import('@/views/orders/OrderList.vue'),\n"
            "    children: [\n"
            "      { path: ':id', name: 'OrderDetail', component: () => import('@/views/orders/OrderDetail.vue') },\n"
            "    ],\n"
            "  },\n"
            "];\n"
        ))

        doc = run_doctor(fe, fe / "docs/cotouch")
        self.assertEqual(doc["recommendedPreset"], "vue")
        self.assertEqual(doc["signals"]["feRoutes"], 2)
        self.assertEqual(doc["signals"]["feStores"], 1)

        self.assertEqual(cli.main(["init", "--root", str(fe), "--preset", "auto"]), 0)
        fg, fprof, fsib = ctx(fe)
        self.assertEqual(fprof["preset"], "vue")
        self.assertEqual(len(fprof["radar"]), 8)

        dres = draft_nodes(fe, fprof, fg, fsib, write_to_graph=True)
        self.assertTrue(dres["writtenFiles"])
        _w(fg / "README.md", (fg / "README.md").read_text(encoding="utf-8") + "\n".join(f"- [[{f[:-3]}]]" for f in dres["writtenFiles"]) + "\n")

        finv = scan(fe, fprof, fsib, use_cache=False)
        write_code_graph(fg, finv)
        fcg = load_code_graph(fg)
        edge_set = {(e["source"], e["relation"], e["target"]) for e in finv["edges"]}
        self.assertIn(("route:/orders/{id}", "RENDERS_VIEW", "be:ts:src/views/orders/OrderDetail.vue"), edge_set)
        self.assertIn(("be:ts:src/api/orders.ts", "CALLS_HTTP", "api:POST /orders/checkout"), edge_set)

        sw = run_query(fg, fprof, writers="useCartStore", code_graph=fcg)
        self.assertTrue(sw["found"])
        self.assertEqual(sw["targetKind"], "store")
        self.assertIn("be:ts:src/views/orders/OrderDetail.vue", [x["entity"] for x in sw["normalWriters"]])
        self.assertIn("be:ts:src/router/guard.ts", [x["entity"] for x in sw["bypassAndAsyncWriters"]])
        self.assertIn("be:ts:src/views/orders/OrderList.vue", sw["readers"])

        fq = run_query(fg, fprof, field="CheckoutForm.totalAmount", code_graph=fcg)
        self.assertTrue(any(h["file"] == "src/api/orders.ts" and h["field"] == "totalAmount" for h in fq["contractFields"]))

        vres = verify(fe, fprof, fg, fsib, stage="strict", inv=finv)
        self.assertTrue(vres["ok"], vres["errors"])

        # Breaking an @fe-route or @fe-store anchor fails strict verify cleanly
        cap_md = fg / dres["writtenFiles"][0]
        orig_txt = cap_md.read_text(encoding="utf-8")
        _w(cap_md, orig_txt + "\n- `@fe-route:/nonexistent` `@fe-store:ghostStore`\n")
        bad_res = verify(fe, fprof, fg, fsib, stage="strict", inv=finv)
        self.assertFalse(bad_res["ok"])
        self.assertTrue(any("DEAD_FE_ROUTE" in e for e in bad_res["errors"]))
        self.assertTrue(any("DEAD_FE_STORE" in e for e in bad_res["errors"]))

    def test_v260_nextjs_fullstack_drizzle_zod_and_route_handlers(self):
        from cotouch.assist import run_doctor

        nx = Path(self._tmp.name) / "nextjs_app"
        _w(nx / "next.config.mjs", "export default {};\n")
        _w(nx / "src/db/schema.ts", (
            "import { pgTable, serial, integer } from 'drizzle-orm/pg-core';\n"
            "export const orders = pgTable('orders', {\n"
            "  id: serial('id'),\n"
            "  totalCents: integer('total_cents'),\n"
            "});\n"
        ))
        _w(nx / "src/schemas/order.schema.ts", (
            "import { z } from 'zod';\n"
            "export const OrderInputSchema = z.object({\n"
            "  totalCents: z.number(),\n"
            "  buyerEmail: z.string(),\n"
            "});\n"
        ))
        _w(nx / "src/stores/checkout.ts", (
            "import { create } from 'zustand';\n"
            "export const useCheckoutStore = create((set) => ({\n"
            "  step: 1,\n"
            "  setStep: (s: number) => set({ step: s }),\n"
            "}));\n"
        ))
        _w(nx / "src/app/api/orders/[id]/route.ts", (
            "import { orders } from '@/db/schema';\n"
            "export async function GET(req: Request, db: any) {\n"
            "  return db.select().from(orders);\n"
            "}\n"
            "export async function POST(req: Request, db: any) {\n"
            "  return db.update(orders);\n"
            "}\n"
        ))
        _w(nx / "src/app/(shop)/orders/[id]/page.tsx", (
            "import { useCheckoutStore } from '@/stores/checkout';\n"
            "export default function OrderPage({ id }: { id: string }) {\n"
            "  const store = useCheckoutStore();\n"
            "  store.setStep(2);\n"
            "  fetch(`/api/orders/${id}`);\n"
            "  return <div />;\n"
            "}\n"
        ))

        doc = run_doctor(nx, nx / "docs/cotouch")
        self.assertEqual(doc["recommendedPreset"], "nextjs")
        self.assertEqual(cli.main(["init", "--root", str(nx), "--preset", "nextjs"]), 0)
        ng, nprof, nsib = ctx(nx)
        ninv = scan(nx, nprof, nsib, use_cache=False)
        self.assertIn("/orders/{id}", ninv["feRoutes"])
        self.assertIn("orders", ninv["tables"])
        self.assertIn("total_cents", ninv["tables"]["orders"])
        ep_set = {(e["method"], e["path"], e["parser"]) for e in ninv["endpoints"]}
        self.assertIn(("GET", "/api/orders/{id}", "nextjs"), ep_set)
        self.assertIn(("POST", "/api/orders/{id}", "nextjs"), ep_set)

        edges = {(e["source"], e["relation"], e["target"]) for e in ninv["edges"]}
        self.assertIn(("be:ts:src/app/api/orders/[id]/route.ts", "WRITES_TABLE", "db:table:orders"), edges)
        self.assertIn(("be:ts:src/app/api/orders/[id]/route.ts", "READS_TABLE", "db:table:orders"), edges)
        self.assertIn(("be:ts:src/app/(shop)/orders/[id]/page.tsx", "CALLS_HTTP", "api:GET /api/orders/{id}"), edges)
        self.assertIn(("be:ts:src/app/(shop)/orders/[id]/page.tsx", "WRITES_STORE", "state:store:checkout"), edges)

        ncg = load_code_graph(ng) or {"nodes": ninv["entityNodes"], "edges": ninv["edges"], "tables": {k: sorted(v) for k, v in ninv["tables"].items()}}
        fq = run_query(ng, nprof, field="orders.total_cents", code_graph=ncg)
        self.assertEqual(fq["dbColumns"], [{"table": "orders", "column": "total_cents"}])
        self.assertTrue(any(h["file"] == "src/schemas/order.schema.ts" for h in fq["contractFields"]))

    def test_v260_monorepo_cross_package_imports_and_python_ast(self):
        mono = Path(self._tmp.name) / "fullstack_monorepo"
        _w(mono / "apps/api/src/billing/__init__.py", "")
        _w(mono / "apps/api/src/billing/models.py", (
            "from sqlalchemy import Column, Integer\n"
            "class Invoice:\n"
            "    __tablename__ = 'invoices'\n"
            "    id = Column(Integer)\n"
            "    amount_cents = Column('total_cents', Integer)\n"
        ))
        _w(mono / "apps/api/src/billing/schemas.py", (
            "from dataclasses import dataclass\n"
            "@dataclass\n"
            "class InvoiceOut:\n"
            "    total_cents: int\n"
        ))
        _w(mono / "apps/api/src/billing/service.py", (
            "from .models import Invoice\n"
            "def create_invoice(session):\n"
            "    session.add(Invoice())\n"
        ))
        _w(mono / "apps/api/src/billing/router.py", (
            "from fastapi import APIRouter\n"
            "from .service import create_invoice\n"
            "router = APIRouter(prefix='/invoices')\n"
            "@router.get('/{invoice_id}')\n"
            "async def get_invoice(invoice_id: str):\n"
            "    return {}\n"
        ))
        _w(mono / "apps/web/src/api/invoices.ts", (
            "import axios from 'axios';\n"
            "export const fetchInvoice = (id: string) => axios.get(`/api/invoices/${id}`);\n"
        ))
        _w(mono / "apps/web/src/pages/InvoiceView.tsx", (
            "import { fetchInvoice } from '@/api/invoices';\n"
            "export default function InvoiceView() { fetchInvoice('1'); return <div />; }\n"
        ))
        _w(mono / "apps/web/src/App.tsx", (
            "import InvoiceView from '@/pages/InvoiceView';\n"
            "export function App() {\n"
            "  return <Routes><Route path='/invoices/:id' element={<InvoiceView />} /></Routes>;\n"
            "}\n"
        ))

        self.assertEqual(cli.main(["init", "--root", str(mono), "--preset", "fastapi"]), 0)
        mg, mprof, msib = ctx(mono)
        mprof["frontendUrlStripPrefixes"] = ["/api"]
        mprof["monitoredExtensions"] = [".py", ".ts", ".tsx", ".sql"]
        minv = scan(mono, mprof, msib, use_cache=False)

        edges = {(e["source"], e["relation"], e["target"], e["confidence"]) for e in minv["edges"]}
        self.assertIn(("be:py:apps/api/src/billing/service.py", "DEPENDS_ON", "be:py:apps/api/src/billing/models.py", "EXTRACTED"), edges)
        self.assertIn(("be:py:apps/api/src/billing/service.py", "WRITES_TABLE", "db:table:invoices", "EXTRACTED"), edges)
        self.assertIn(("be:ts:apps/web/src/pages/InvoiceView.tsx", "DEPENDS_ON", "be:ts:apps/web/src/api/invoices.ts", "EXTRACTED"), edges)
        self.assertIn(("route:/invoices/{id}", "RENDERS_VIEW", "be:ts:apps/web/src/pages/InvoiceView.tsx", "EXTRACTED"), edges)
        self.assertTrue(any(
            e["source"] == "be:ts:apps/web/src/api/invoices.ts" and e["relation"] == "CALLS_HTTP" and e["target"] == "api:GET /invoices/{invoice_id}"
            for e in minv["edges"]
        ))

    def test_v260_zero_doc_mode_and_brief_command_no_workspace_pollution(self):
        import io
        from contextlib import redirect_stdout

        bare = Path(self._tmp.name) / "bare_zero_doc"
        _w(bare / "db/migration/V1__init.sql", "CREATE TABLE orders (id BIGINT PRIMARY KEY, total_cents BIGINT);\n")
        _w(bare / "src/orders/models.py", (
            "from sqlalchemy import Column, Integer\n"
            "class Order:\n"
            "    __tablename__ = 'orders'\n"
            "    total_cents = Column(Integer)\n"
        ))
        _w(bare / "src/orders/service.py", (
            "from .models import Order\n"
            "def capture_order(session):\n"
            "    session.add(Order())\n"
        ))
        _w(bare / "src/orders/recovery_job.py", (
            "from .models import Order\n"
            "def run_recovery(session):\n"
            "    session.add(Order())\n"
        ))
        git(bare, "init", "-q")
        git(bare, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(bare, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init bare")

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli.main(["query", "--root", str(bare), "--writers", "orders"]), 0)
        w_out = json.loads(buf.getvalue())
        self.assertTrue(w_out["found"])
        self.assertIn("be:py:src/orders/service.py", [x["entity"] for x in w_out["normalWriters"]])
        self.assertIn("be:py:src/orders/recovery_job.py", [x["entity"] for x in w_out["bypassAndAsyncWriters"]])

        # Modify a file so `brief --diff` picks it up automatically
        _w(bare / "src/orders/service.py", (bare / "src/orders/service.py").read_text(encoding="utf-8") + "# tweak\n")
        buf_md = io.StringIO()
        with redirect_stdout(buf_md):
            self.assertEqual(cli.main(["brief", "--root", str(bare), "--diff"]), 0)
        md_text = buf_md.getvalue()
        self.assertIn("cotouch Guardrail Brief (zero-doc", md_text)
        self.assertIn("recovery_job.py", md_text)

        html_out = Path(self._tmp.name) / "zero_doc_graph.html"
        buf_exp = io.StringIO()
        with redirect_stdout(buf_exp):
            self.assertEqual(cli.main(["export", "--root", str(bare), "--out", str(html_out)]), 0)
        exp_res = json.loads(buf_exp.getvalue())
        self.assertEqual(exp_res["mode"], "zero-doc-code-graph")
        self.assertGreater(exp_res["nodeCount"], 0)
        self.assertTrue(html_out.is_file())

        # Crucial guarantee: Zero-Doc mode never creates docs/cotouch inside a bare repository
        self.assertFalse((bare / "docs/cotouch").exists())

    def test_v260_structural_watermark_mode_pr_safe_and_native_gates(self):
        import os

        p_path = self.root / "docs/cotouch/_meta/project-profile.json"
        raw_p = json.loads(p_path.read_text(encoding="utf-8"))
        raw_p["watermarkMode"] = "structural"
        _w(p_path, json.dumps(raw_p, indent=2) + "\n")

        git(self.root, "init", "-q")
        git(self.root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(self.root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "enable structural mode")

        g, prof, sib = ctx(self.root)
        inv0 = scan(self.root, prof, sib, use_cache=False)
        adv0 = wm.advance(self.root, prof, g, sib, {}, "enable structural watermark mode", verify(self.root, prof, g, sib, inv=inv0), inv=inv0)
        self.assertTrue(adv0["ok"], adv0)
        st0 = wm.status(self.root, prof, g, sib)
        self.assertTrue(st0["aligned"], st0)

        # 1. Internal implementation edit (no route/DTO/SQL/write-target change) stays aligned with 0 state churn
        ctrl_file = self.root / "svc/src/main/java/demo/OrderController.java"
        orig_ctrl = ctrl_file.read_text(encoding="utf-8")
        _w(ctrl_file, orig_ctrl.replace("class OrderController {", "class OrderController {\n  private int helperCalc() { return 42; }"))
        st_internal = wm.status(self.root, prof, g, sib, inv=scan(self.root, prof, sib, use_cache=False))
        self.assertTrue(st_internal["aligned"], st_internal)

        # Pytest and Node/Vitest native gates both pass on internal edit in structural mode
        import shutil
        env_copy = dict(os.environ, COTOUCH_ROOT=str(self.root))
        gate_py = ENGINE.parent / "gates/pytest/test_cotouch_gate.py"
        py_proc = subprocess.run([sys.executable, str(gate_py)], env=env_copy, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(py_proc.returncode, 0, py_proc.stderr)
        if shutil.which("node"):
            gate_mjs = ENGINE.parent / "gates/vitest/cotouchGate.mjs"
            node_proc = subprocess.run(["node", "--test", str(gate_mjs)], env=env_copy, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(node_proc.returncode, 0, node_proc.stderr)

        # 2. Adding a new endpoint mutates structuralSurfaceFingerprint -> misaligned!
        _w(ctrl_file, orig_ctrl.replace("class OrderController {", "class OrderController {\n  @PostMapping(\"/cancel\") void cancel() {}"))
        st_surface = wm.status(self.root, prof, g, sib, inv=scan(self.root, prof, sib, use_cache=False))
        self.assertFalse(st_surface["aligned"])
        self.assertFalse(st_surface["checks"]["structuralSurface"])
        _w(ctrl_file, orig_ctrl)

        # 3. Editing a SQL migration mutates contractFilesFingerprint -> caught by zero-process native gate too!
        sql_file = self.root / "db/migration/V3__idx.sql"
        _w(sql_file, "-- new migration\n")
        py_proc_fail = subprocess.run(
            [sys.executable, str(gate_py)],
            env=env_copy, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertNotEqual(py_proc_fail.returncode, 0)

    def test_adversarial_probe_jdbc_textblock_self_doctor_py_fn_and_mcp(self):
        import io
        from cotouch.mcp_server import serve_stdio

        # 1. Adversarial Java probe: JdbcTemplate text block + @Update annotation + BaseMapper + @Scheduled + log trap
        probe = Path(self._tmp.name) / "probe"
        _w(probe / "src/main/java/acme/pay/PayOrderDO.java", (
            "package acme.pay;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"pay_order\")\n"
            "public class PayOrderDO { private Long id; private String status; }\n"
        ))
        _w(probe / "src/main/java/acme/pay/PayOrderMapper.java", (
            "package acme.pay;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "import org.apache.ibatis.annotations.Mapper;\n"
            "import org.apache.ibatis.annotations.Update;\n"
            "@Mapper\n"
            "public interface PayOrderMapper extends BaseMapper<PayOrderDO> {\n"
            "  @Update(\"UPDATE pay_summary SET total = total + 1 WHERE id = #{id}\")\n"
            "  int bumpSummary(Long id);\n"
            "}\n"
        ))
        _w(probe / "src/main/java/acme/pay/PayService.java", (
            "package acme.pay;\n"
            "import org.springframework.stereotype.Service;\n"
            "import org.springframework.jdbc.core.JdbcTemplate;\n"
            "@Service\n"
            "public class PayService {\n"
            "  private final PayOrderMapper payOrderMapper = null;\n"
            "  private final JdbcTemplate jdbc = null;\n"
            "  public void refund(Long id) {\n"
            "    payOrderMapper.update(null, null);\n"
            "    payOrderMapper.bumpSummary(id);\n"
            "    jdbc.update(\"\"\"\n"
            "      UPDATE pay_ledger SET amount = 0 WHERE order_id = ?\n"
            "      \"\"\", id);\n"
            "    // payOrderMapper.deleteById(id);\n"
            "    String s = \"DELETE FROM audit_log\"; // log string trap\n"
            "  }\n"
            "}\n"
        ))
        _w(probe / "src/main/java/acme/pay/PayRetryJob.java", (
            "package acme.pay;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\n"
            "public class PayRetryJob {\n"
            "  private final PayOrderMapper mapper = null;\n"
            "  @Scheduled(cron = \"0 */5 * * * *\")\n"
            "  public void retry() { mapper.updateById(new PayOrderDO()); }\n"
            "}\n"
        ))
        _w(probe / "src/main/java/acme/pay/PayAdminController.java", (
            "package acme.pay;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/admin/pay\")\n"
            "public class PayAdminController {\n"
            "  private final PayService payService = null;\n"
            "  @PostMapping(\"/{id}/refund\")\n"
            "  public void refund(@PathVariable Long id) { payService.refund(id); }\n"
            "}\n"
        ))

        pprof = load_profile(probe, probe / "docs/cotouch", required=False)
        pinv = scan(probe, pprof, {}, use_cache=False)
        pcg = {"nodes": pinv["entityNodes"], "edges": pinv["edges"], "tables": {k: sorted(v) for k, v in pinv["tables"].items()}}

        w_ledger = run_query(probe / "docs/cotouch", pprof, writers="pay_ledger", code_graph=pcg)
        self.assertTrue(w_ledger["found"])
        self.assertIn("be:class:PayService", [x["entity"] for x in w_ledger["normalWriters"]])
        self.assertIn("be:class:PayAdminController", w_ledger["entryControllers"])

        w_summary = run_query(probe / "docs/cotouch", pprof, writers="pay_summary", code_graph=pcg)
        self.assertTrue(w_summary["found"])
        self.assertIn("be:class:PayService", [x["entity"] for x in w_summary["normalWriters"]])

        w_trap = run_query(probe / "docs/cotouch", pprof, writers="audit_log", code_graph=pcg)
        self.assertFalse(w_trap["found"])

        # 2. Running doctor on cotouch's own repo must exclude examples/demo-shop & tests/
        repo_root = ENGINE.parent
        self_doc = run_doctor(repo_root, repo_root / "docs/cotouch")
        self.assertIn("python", self_doc["detectedStacks"])
        for forbidden_stack in ("jvm-spring", "spring-mybatis", "vue", "typescript", "react", "go"):
            self.assertNotIn(forbidden_stack, self_doc["detectedStacks"])
        self.assertEqual(self_doc["signals"]["endpoints"], 0)
        self.assertEqual(self_doc["signals"]["feRoutes"], 0)
        self.assertEqual(self_doc["recommendedPreset"], "generic")

        # 3. Python function-level impact slicing does not explode to 100% of engine modules
        self_prof = load_profile(repo_root, repo_root / "docs/cotouch", required=False)
        self_inv = scan(repo_root, self_prof, {}, use_cache=False)
        self_cg = {"nodes": self_inv["entityNodes"], "edges": self_inv["edges"], "tables": {}}
        fn_q = run_query(repo_root / "docs/cotouch", self_prof, impact="parse_rule_rows", code_graph=self_cg)
        self.assertEqual(fn_q["codeGraph"]["matchedSymbol"], "parse_rule_rows")
        hop1_ents = [n["entity"] for n in fn_q["codeGraph"]["neighbors"] if n["hop"] == 1]
        self.assertEqual(hop1_ents, ["be:py:engine/cotouch/hygiene.py", "be:py:engine/cotouch/query.py"])

        # 4. Opt-in thin 3-tool MCP stdio server & brief JSON schemaVersion=1
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cotouch_writers", "arguments": {"root": str(probe), "target": "pay_ledger"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "cotouch_brief", "arguments": {"root": str(probe), "targets": ["PayService"]}}},
        ]
        in_buf = io.BytesIO(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"))
        out_buf = io.BytesIO()
        self.assertEqual(serve_stdio(default_root=str(probe), in_stream=in_buf, out_stream=out_buf), 0)
        resps = [json.loads(line) for line in out_buf.getvalue().decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(len(resps), 4)
        self.assertEqual(len(resps[1]["result"]["tools"]), 10)
        self.assertIn("PayService", resps[2]["result"]["content"][0]["text"])
        self.assertIn("pay_ledger", resps[3]["result"]["content"][0]["text"])

    def test_v270_probe2_constant_concat_sql_and_benchmark_connectivity(self):
        import importlib.util

        probe2 = Path(self._tmp.name) / "probe2"
        _w(probe2 / "src/main/java/acme/inv/CouponMapper.java", (
            "package acme.inv;\n"
            "import org.apache.ibatis.annotations.*;\n"
            "@Mapper\n"
            "public interface CouponMapper {\n"
            "  @Update(\"UPDATE coupon SET used = 1 WHERE id = #{id}\")\n"
            "  int markUsed(@Param(\"id\") Long id);\n"
            "  @Select(\"SELECT * FROM coupon_tpl WHERE id = #{id}\")\n"
            "  Object tpl(@Param(\"id\") Long id);\n"
            "}\n"
        ))
        _w(probe2 / "src/main/java/acme/inv/CouponExpireJob.java", (
            "package acme.inv;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\n"
            "import org.springframework.stereotype.Component;\n"
            "@Component\n"
            "public class CouponExpireJob {\n"
            "  private final CouponMapper couponMapper = null;\n"
            "  @Scheduled(fixedDelay = 60000)\n"
            "  public void expire() { couponMapper.markUsed(1L); }\n"
            "}\n"
        ))
        _w(probe2 / "src/main/java/acme/inv/InventoryService.java", (
            "package acme.inv;\n"
            "import org.springframework.stereotype.Service;\n"
            "import org.springframework.jdbc.core.JdbcTemplate;\n"
            "import org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate;\n"
            "import jakarta.persistence.EntityManager;\n"
            "@Service\n"
            "public class InventoryService {\n"
            "  private static final String SQL_DEDUCT = \"UPDATE stock SET qty = qty - ? WHERE sku = ?\";\n"
            "  private static final String UNUSED = \"DELETE FROM ghost_table\";\n"
            "  private final JdbcTemplate jdbc = null;\n"
            "  private final NamedParameterJdbcTemplate named = null;\n"
            "  private final EntityManager em = null;\n"
            "  public void deduct(String sku, int n) {\n"
            "    jdbc.update(SQL_DEDUCT, n, sku);\n"
            "    named.update(\"INSERT INTO stock_log(sku, delta) VALUES (:sku, :d)\", null);\n"
            "    em.createNativeQuery(\"UPDATE \" + \"warehouse_slot\" + \" SET used = used + 1\").executeUpdate();\n"
            "    log.info(\"UPDATE audit_trail done for {}\", sku);\n"
            "    jdbc.queryForList(\"SELECT * FROM price_book WHERE sku = ?\", sku);\n"
            "  }\n"
            "}\n"
        ))

        pprof = load_profile(probe2, probe2 / "docs/cotouch", required=False)
        pinv = scan(probe2, pprof, {}, use_cache=False)
        pcg = {"nodes": pinv["entityNodes"], "edges": pinv["edges"], "tables": {k: sorted(v) for k, v in pinv["tables"].items()}}

        for tbl in ("stock", "stock_log", "warehouse_slot"):
            wq = run_query(probe2 / "docs/cotouch", pprof, writers=tbl, code_graph=pcg)
            self.assertTrue(wq["found"], tbl)
            self.assertIn("be:class:InventoryService", [x["entity"] for x in wq["normalWriters"]])

        for non_write_tbl in ("ghost_table", "audit_trail", "price_book", "coupon_tpl"):
            wq = run_query(probe2 / "docs/cotouch", pprof, writers=non_write_tbl, code_graph=pcg)
            self.assertEqual(len(wq.get("normalWriters", [])) + len(wq.get("bypassAndAsyncWriters", [])), 0, non_write_tbl)

        w_coupon = run_query(probe2 / "docs/cotouch", pprof, writers="coupon", code_graph=pcg)
        self.assertTrue(w_coupon["found"])
        self.assertIn("be:class:CouponExpireJob", [x["entity"] for x in w_coupon["bypassAndAsyncWriters"]])

        # Verify Benchmark Schema v2 connectivity ranking beats alphabetical mega-hub bias
        spec = importlib.util.spec_from_file_location("run_oss_benchmark", ENGINE.parent / "benchmarks/run_oss_benchmark.py")
        bench_mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(bench_mod)
        file_adj = {
            "OrderService.java": {"AaaGlobalResult.java": 1, "ZzzOrderMapper.java": 3, "ZzzOrderConvert.java": 2},
            "ZzzOrderMapper.java": {"OrderService.java": 3, "ZzzOrderConvert.java": 1, "ZzzOrderDO.java": 2},
            "ZzzOrderConvert.java": {"OrderService.java": 2, "ZzzOrderMapper.java": 1, "ZzzOrderDO.java": 2},
            "ZzzOrderDO.java": {"ZzzOrderMapper.java": 2, "ZzzOrderConvert.java": 2},
            "AaaGlobalResult.java": {"OrderService.java": 1, **{f"Other{i}.java": 1 for i in range(100)}},
        }
        file_deg = {k: len(v) for k, v in file_adj.items()}
        ranked = bench_mod.rank_weighted_2hop_connectivity(file_adj, file_deg, "OrderService.java")
        self.assertEqual(ranked[:2], ["ZzzOrderMapper.java", "ZzzOrderConvert.java"])
        self.assertLess(ranked.index("ZzzOrderMapper.java"), ranked.index("AaaGlobalResult.java"))

    def test_v280_transitive_mapper_ppr_evo_rrf_and_tiered_brief(self):
        from cotouch.brief import build_brief
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "v280_app"
        _w(repo / "src/main/java/acme/common/BaseMapperPlus.java", (
            "package acme.common;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "public interface BaseMapperPlus<V, T> extends BaseMapper<T> {}\n"
        ))
        _w(repo / "src/main/java/acme/item/ItemDO.java", (
            "package acme.item;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"inv_item\")\n"
            "public class ItemDO { private Long id; }\n"
        ))
        _w(repo / "src/main/java/acme/item/model/ItemExample.java", (
            "package acme.item.model;\n"
            "public class ItemExample { public static class Criteria {} }\n"
        ))
        _w(repo / "src/main/java/acme/item/ItemVo.java", (
            "package acme.item;\n"
            "public class ItemVo { private Long id; }\n"
        ))
        _w(repo / "src/main/java/acme/item/ItemMapper.java", (
            "package acme.item;\n"
            "import acme.common.BaseMapperPlus;\n"
            "import org.apache.ibatis.annotations.Mapper;\n"
            "@Mapper\n"
            "public interface ItemMapper extends BaseMapperPlus<ItemVo, ItemDO> {}\n"
        ))
        _w(repo / "src/main/java/acme/item/ItemServiceImpl.java", (
            "package acme.item;\n"
            "import acme.item.model.ItemExample;\n"
            "import org.springframework.stereotype.Service;\n"
            "@Service\n"
            "public class ItemServiceImpl extends ServiceImpl<ItemMapper, ItemDO> {\n"
            "  public void archive(ItemDO item) { ItemExample ex = null; this.updateById(item); }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/item/ItemController.java", (
            "package acme.item;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/items\")\n"
            "public class ItemController {\n"
            "  private final ItemServiceImpl svc = null;\n"
            "  @PostMapping(\"/archive\")\n"
            "  public void archive() { svc.archive(null); }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/item/ItemArchiveJob.java", (
            "package acme.item;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\n"
            "public class ItemArchiveJob {\n"
            "  private final ItemServiceImpl svc = null;\n"
            "  @Scheduled(cron = \"0 0 * * * *\")\n"
            "  public void run() { svc.archive(null); }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/audit/AuditHook.java", (
            "package acme.audit;\n"
            "public class AuditHook { public void ping() {} }\n"
        ))
        # High fan-in shared enum (>=20 callers) to trigger Sweep-Mode advisory
        _w(repo / "src/main/java/acme/common/SharedStatusEnum.java", (
            "package acme.common;\n"
            "public enum SharedStatusEnum { ACTIVE, ARCHIVED }\n"
        ))
        for idx in range(21):
            _w(repo / f"src/main/java/acme/consumers/Consumer{idx}.java", (
                "package acme.consumers;\n"
                "import acme.common.SharedStatusEnum;\n"
                f"public class Consumer{idx} {{ SharedStatusEnum s = SharedStatusEnum.ACTIVE; }}\n"
            ))

        git(repo, "init")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "tester")
        # Create >=5 commits and co-change ItemController.java + AuditHook.java twice
        for c_idx in range(3):
            _w(repo / "src/main/java/acme/item/ItemVo.java", f"package acme.item;\npublic class ItemVo {{ int v = {c_idx}; }}\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-m", f"chore-{c_idx}")
        for h_idx in range(2):
            _w(repo / "src/main/java/acme/item/ItemController.java", (
                "package acme.item;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/items\")\n"
                f"public class ItemController {{ private final ItemServiceImpl svc = null; int r = {h_idx}; "
                "@PostMapping(\"/archive\") public void archive() { svc.archive(null); } }\n"
            ))
            _w(repo / "src/main/java/acme/audit/AuditHook.java", f"package acme.audit;\npublic class AuditHook {{ int r = {h_idx}; }}\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-m", f"feat-cochange-{h_idx}")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. Transitive 2-param BaseMapperPlus<V, T> + ServiceImpl<ItemMapper, ItemDO> inherited updateById
        wq = run_query(repo / "docs/cotouch", prof, writers="inv_item", code_graph=cg)
        self.assertTrue(wq["found"])
        self.assertIn("be:class:ItemServiceImpl", [x["entity"] for x in wq["normalWriters"]])
        self.assertIn("be:class:ItemArchiveJob", [x["entity"] for x in wq["bypassAndAsyncWriters"]])
        self.assertIn("be:class:ItemController", wq["entryControllers"])

        # 2. Tiered RRF brief reaches 3-hop ItemDO/ItemMapper AND surfaces Git co-changed AuditHook with explicit reason
        br = build_brief(repo, prof, repo / "docs/cotouch", {}, ["ItemController"], cg)
        self.assertTrue(br["evolutionaryHistory"]["available"])
        all_files = {x["file"] for x in br["coupledTouchpoints"]}
        self.assertIn("src/main/java/acme/item/ItemDO.java", all_files)
        self.assertIn("src/main/java/acme/audit/AuditHook.java", all_files)
        audit_entry = next(x for x in br["coupledTouchpoints"] if x["file"].endswith("AuditHook.java"))
        self.assertTrue(any("past commits" in r for r in audit_entry["reasons"]))
        self.assertIn("## Must-Check Coupled Files", br["markdown"])

        # 3. Brief on ItemServiceImpl pins @Scheduled ItemArchiveJob into Must-Check with human table reason, and keeps ItemExample out of Must-Check
        br_svc = build_brief(repo, prof, repo / "docs/cotouch", {}, ["ItemServiceImpl"], cg)
        must_files = [x["file"] for x in br_svc["mustCheckTouchpoints"]]
        self.assertIn("src/main/java/acme/item/ItemArchiveJob.java", must_files)
        self.assertNotIn("src/main/java/acme/item/model/ItemExample.java", must_files)
        job_item = next(x for x in br_svc["mustCheckTouchpoints"] if x["file"].endswith("ItemArchiveJob.java"))
        self.assertIn("bypass writer of same table: inv_item", job_item["reasons"])

        # 4. Sweep-Mode triggers on high-fan-in SharedStatusEnum (>=20 dependents)
        br_sweep = build_brief(repo, prof, repo / "docs/cotouch", {}, ["SharedStatusEnum"], cg)
        self.assertTrue(br_sweep["sweepMode"]["triggered"])
        self.assertGreaterEqual(br_sweep["sweepMode"]["maxInDegree"], 20)
        self.assertIn("Sweep-Mode Advisory", br_sweep["markdown"])

    def test_round5_true_bypass_vs_peer_writer_top3_cap_and_strategy_folding(self):
        from cotouch.brief import build_brief
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "admin_launcher_app"
        _w(repo / "db/migration/V1__init.sql", "CREATE TABLE acct_user (id BIGINT PRIMARY KEY, email VARCHAR(64));\n")
        _w(repo / "app-system/src/main/java/acme/sys/AcctUser.java", (
            "package acme.sys;\nimport com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"acct_user\")\npublic class AcctUser { private Long id; private String email; }\n"
        ))
        _w(repo / "app-system/src/main/java/acme/sys/AcctUserBo.java", "package acme.sys;\npublic class AcctUserBo { private Long id; }\n")
        _w(repo / "app-system/src/main/java/acme/sys/AcctUserVo.java", "package acme.sys;\npublic class AcctUserVo { private Long id; }\n")
        _w(repo / "app-system/src/main/java/acme/sys/AcctUserMapper.java", (
            "package acme.sys;\nimport com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "public interface AcctUserMapper extends BaseMapper<AcctUser> {}\n"
        ))
        _w(repo / "app-system/src/main/java/acme/sys/IAcctUserService.java", (
            "package acme.sys;\npublic interface IAcctUserService { AcctUserVo selectById(Long id); void register(AcctUserBo bo); }\n"
        ))
        _w(repo / "app-system/src/main/java/acme/sys/AcctUserServiceImpl.java", (
            "package acme.sys;\nimport org.springframework.stereotype.Service;\n@Service\n"
            "public class AcctUserServiceImpl implements IAcctUserService {\n"
            "  private final AcctUserMapper mapper = null;\n"
            "  public AcctUserVo selectById(Long id) { return new AcctUserVo(); }\n"
            "  public void register(AcctUserBo bo) { mapper.insert(new AcctUser()); }\n"
            "}\n"
        ))
        _w(repo / "app-system/src/main/java/acme/sys/AcctUserController.java", (
            "package acme.sys;\nimport org.springframework.web.bind.annotation.*;\n@RestController\n@RequestMapping(\"/users\")\n"
            "public class AcctUserController { private final IAcctUserService svc = null;\n"
            "  @PostMapping public void add(AcctUserBo bo) { svc.register(bo); }\n}\n"
        ))
        # Read-only listener calling selectById ONLY -> must NOT be classified as a table writer at all
        _w(repo / "app-workflow/src/main/java/acme/wf/NotifyReadOnlyListener.java", (
            "package acme.wf;\nimport acme.sys.*;\nimport org.springframework.context.event.EventListener;\n"
            "public class NotifyReadOnlyListener {\n"
            "  private final IAcctUserService userService = null;\n"
            "  @EventListener public void onDone(Object ev) { userService.selectById(1L); }\n"
            "}\n"
        ))
        # Normal services in `app-admin/` launcher module -> peer/normal writers, NEVER labeled bypass!
        _w(repo / "app-admin/src/main/java/acme/web/LoginFacadeService.java", (
            "package acme.web;\nimport acme.sys.*;\nimport org.springframework.stereotype.Service;\n@Service\n"
            "public class LoginFacadeService {\n"
            "  private final AcctUserMapper mapper = null;\n"
            "  public void recordLogin() { mapper.updateById(new AcctUser()); }\n"
            "}\n"
        ))
        _w(repo / "app-admin/src/main/java/acme/web/SignupService.java", (
            "package acme.web;\nimport acme.sys.*;\nimport org.springframework.stereotype.Service;\n@Service\n"
            "public class SignupService {\n"
            "  private final IAcctUserService userService = null;\n"
            "  public void signup(AcctUserBo bo) { userService.register(bo); }\n"
            "}\n"
        ))
        _w(repo / "app-admin/src/main/java/acme/web/IAuthModeStrategy.java", "package acme.web;\npublic interface IAuthModeStrategy { void auth(); }\n")
        for mode in ("Password", "Email", "Sms", "Oauth"):
            _w(repo / f"app-admin/src/main/java/acme/web/{mode}AuthStrategy.java", (
                f"package acme.web;\nimport org.springframework.stereotype.Component;\n@Component\n"
                f"public class {mode}AuthStrategy implements IAuthModeStrategy {{\n"
                "  private final LoginFacadeService loginFacade = null;\n"
                "  public void auth() { loginFacade.recordLogin(); }\n}\n"
            ))
        # 5 genuine @Scheduled / @EventListener bypass writers -> Must-Check pins AT MOST 3!
        for idx in range(1, 6):
            _w(repo / f"app-system/src/main/java/acme/sys/UserSyncJob{idx}.java", (
                f"package acme.sys;\nimport org.springframework.scheduling.annotation.Scheduled;\n"
                f"public class UserSyncJob{idx} {{\n"
                "  private final AcctUserMapper mapper = null;\n"
                "  @Scheduled(fixedDelay = 1000) public void run() { mapper.updateById(new AcctUser()); }\n}\n"
            ))

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        wq = run_query(repo / "docs/cotouch", prof, writers="acct_user", code_graph=cg)
        bypass_ents = {x["entity"] for x in wq["bypassAndAsyncWriters"]}
        normal_ents = {x["entity"] for x in wq["normalWriters"]}
        self.assertNotIn("be:class:NotifyReadOnlyListener", bypass_ents | normal_ents)
        self.assertNotIn("be:class:LoginFacadeService", bypass_ents)
        self.assertNotIn("be:class:SignupService", bypass_ents)
        self.assertIn("be:class:LoginFacadeService", normal_ents)
        self.assertIn("be:class:SignupService", normal_ents)
        for mode in ("Password", "Email", "Sms", "Oauth"):
            self.assertNotIn(f"be:class:{mode}AuthStrategy", bypass_ents)
        grouped_ents = {x["entity"]: x for x in wq["groupedNormalWriters"]}
        self.assertIn("be:class:IAuthModeStrategy", grouped_ents)
        self.assertEqual(grouped_ents["be:class:IAuthModeStrategy"]["foldedCount"], 4)

        br = build_brief(repo, prof, repo / "docs/cotouch", {}, ["AcctUserServiceImpl"], cg)
        must_bypasses = [x for x in br["mustCheckTouchpoints"] if any(r.startswith("bypass writer") for r in x.get("reasons", []))]
        self.assertLessEqual(len(must_bypasses), 3)
        must_ents = {x["entity"] for x in br["mustCheckTouchpoints"]}
        self.assertIn("be:class:AcctUserMapper", must_ents)
        self.assertIn("AcctUserController", must_ents_str := ",".join(must_ents))
        self.assertIn("`4 IAuthModeStrategy impls` via `LoginFacadeService`", br["markdown"])

    def test_phase1_incremental_delta_cache_check_diff_and_zero_turn_hooks(self):
        from cotouch.agent_hooks import install_hooks, parse_hook_stdin_payload, run_post_edit_hook, run_pre_edit_hook
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "phase1_omission_app"
        _w(repo / "db/migration/V1__init.sql", "CREATE TABLE trade_order (id BIGINT PRIMARY KEY, status VARCHAR(32));\n")
        _w(repo / "src/main/java/acme/trade/OrderStatusEnum.java", (
            "package acme.trade;\npublic enum OrderStatusEnum {\n  CREATED,\n  PAID;\n}\n"
        ))
        _w(repo / "src/main/java/acme/trade/TradeOrderDO.java", (
            "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"trade_order\")\npublic class TradeOrderDO {\n  private Long id;\n  private String status;\n}\n"
        ))
        _w(repo / "src/main/java/acme/trade/TradeOrderMapper.java", (
            "package acme.trade;\npublic interface TradeOrderMapper {\n  TradeOrderDO selectById(Long id);\n  int updateStatus(TradeOrderDO row);\n}\n"
        ))
        _w(repo / "src/main/resources/mapper/TradeOrderMapper.xml", (
            "<mapper namespace=\"acme.trade.TradeOrderMapper\">\n"
            "  <resultMap id=\"BaseResultMap\" type=\"acme.trade.TradeOrderDO\">\n"
            "    <id column=\"id\" property=\"id\"/>\n"
            "    <result column=\"status\" property=\"status\"/>\n"
            "    <result column=\"created_by\" property=\"createdBy\"/>\n"
            "  </resultMap>\n"
            "  <select id=\"selectById\">SELECT id, status FROM trade_order WHERE id = #{id}</select>\n"
            "  <update id=\"updateStatus\">UPDATE trade_order SET status = #{status} WHERE id = #{id}</update>\n"
            "</mapper>\n"
        ))
        _w(repo / "src/main/java/acme/trade/TradeOrderService.java", (
            "package acme.trade;\nimport org.springframework.stereotype.Service;\n@Service\n"
            "public class TradeOrderService {\n  private final TradeOrderMapper mapper = null;\n"
            "  public void pay(Long id) { OrderStatusEnum s = OrderStatusEnum.PAID; mapper.updateStatus(new TradeOrderDO()); }\n}\n"
        ))
        _w(repo / "src/main/java/acme/trade/OrderExpireJob.java", (
            "package acme.trade;\nimport org.springframework.scheduling.annotation.Scheduled;\n"
            "public class OrderExpireJob {\n  private final TradeOrderMapper mapper = null;\n"
            "  @Scheduled(fixedDelay = 5000)\n"
            "  public void expire() { OrderStatusEnum s = OrderStatusEnum.CREATED; mapper.updateStatus(new TradeOrderDO()); }\n}\n"
        ))
        _w(repo / "src/main/java/acme/util/FmtUtil.java", "package acme.util;\npublic class FmtUtil { public static String trim(String s) { return s; } }\n")

        git(repo, "init")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Test")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "baseline")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        # 1. Cold scan -> Git fast hit -> Single-file incremental delta reparse parity
        inv_cold = scan(repo, prof, {}, use_cache=True)
        self.assertFalse(inv_cold["cacheHit"])
        inv_warm = scan(repo, prof, {}, use_cache=True)
        self.assertTrue(inv_warm["cacheHit"])
        self.assertTrue(inv_warm.get("gitFastCacheHit"))

        # Edit 1 file (FmtUtil.java) -> incrementalDelta reparses ONLY 1 file and matches cold scan 100%
        _w(repo / "src/main/java/acme/util/FmtUtil.java", "package acme.util;\npublic class FmtUtil { public static String trim(String s) { return s.strip(); } }\n")
        inv_delta = scan(repo, prof, {}, use_cache=True)
        self.assertFalse(inv_delta["cacheHit"])
        self.assertTrue(inv_delta["incrementalDelta"])
        self.assertEqual(inv_delta["reparsedFiles"], 1)
        self.assertGreaterEqual(inv_delta["reusedCachedFiles"], 5)
        inv_truth = scan(repo, prof, {}, use_cache=False)
        self.assertEqual(inv_delta["entityNodes"], inv_truth["entityNodes"])
        self.assertEqual(inv_delta["edges"], inv_truth["edges"])
        git(repo, "checkout", "--", "src/main/java/acme/util/FmtUtil.java")

        # 2. Zero-turn PreToolUse hook: alerts once on TradeOrderService, deduplicates 2nd edit, silent on low-risk FmtUtil
        cg_base = build_code_graph_payload(scan(repo, prof, {}, use_cache=True))
        claude_pl = parse_hook_stdin_payload(json.dumps({
            "hook_event_name": "PreToolUse",
            "session_id": "sess-phase1-test",
            "tool_name": "Edit",
            "tool_input": {"file_path": str(repo / "src/main/java/acme/trade/TradeOrderService.java")},
        }))
        h1 = run_pre_edit_hook(repo, prof, repo / "docs/cotouch", {}, cg_base, payload=claude_pl)
        self.assertTrue(h1["triggered"])
        self.assertIn("OrderExpireJob", h1["text"])
        self.assertIn("hookSpecificOutput", h1["output"])
        h2 = run_pre_edit_hook(repo, prof, repo / "docs/cotouch", {}, cg_base, payload=claude_pl)
        self.assertFalse(h2["triggered"])
        self.assertEqual(h2["reason"], "deduplicated_in_session")
        h_safe = run_pre_edit_hook(repo, prof, repo / "docs/cotouch", {}, cg_base, explicit_file="src/main/java/acme/util/FmtUtil.java", no_dedup=True)
        self.assertFalse(h_safe["triggered"])
        self.assertEqual(h_safe["output"], "")

        # 3. Introduce 4 classic AI omissions in working tree and verify `check-diff` catches ALL 4 deterministically!
        # (a) SQL migration adds column `verify_code` missing from TradeOrderDO
        _w(repo / "db/migration/V2__verify.sql", "ALTER TABLE trade_order ADD COLUMN verify_code VARCHAR(16);\n")
        # (b) TradeOrderMapper adds abstract method `lockWaitVerify` missing from TradeOrderMapper.xml
        _w(repo / "src/main/java/acme/trade/TradeOrderMapper.java", (
            "package acme.trade;\npublic interface TradeOrderMapper {\n  TradeOrderDO selectById(Long id);\n"
            "  int updateStatus(TradeOrderDO row);\n  int lockWaitVerify(Long id);\n}\n"
        ))
        # (c) OrderStatusEnum adds `WAIT_VERIFY` & TradeOrderService updates status logic while @Scheduled OrderExpireJob is untouched
        _w(repo / "src/main/java/acme/trade/OrderStatusEnum.java", (
            "package acme.trade;\npublic enum OrderStatusEnum {\n  CREATED,\n  WAIT_VERIFY,\n  PAID;\n}\n"
        ))
        _w(repo / "src/main/java/acme/trade/TradeOrderService.java", (
            "package acme.trade;\nimport org.springframework.stereotype.Service;\n@Service\n"
            "public class TradeOrderService {\n  private final TradeOrderMapper mapper = null;\n"
            "  public void pay(Long id) { OrderStatusEnum status = OrderStatusEnum.WAIT_VERIFY; mapper.updateStatus(new TradeOrderDO()); }\n}\n"
        ))

        cg_dirty = build_code_graph_payload(scan(repo, prof, {}, use_cache=True))
        cd = run_check_diff(repo, prof, repo / "docs/cotouch", cg_dirty)
        self.assertFalse(cd["ok"])
        codes = {f["code"] for f in cd["findings"]}
        self.assertIn("UNBOUND_MAPPER_XML_METHOD", codes)
        self.assertIn("DDL_COLUMN_UNSYNCED", codes)
        self.assertIn("ENUM_CONSUMER_UNTOUCHED", codes)
        self.assertIn("BYPASS_WRITER_UNTOUCHED", codes)

        post_h = run_post_edit_hook(repo, prof, repo / "docs/cotouch", cg_dirty, payload={"hook_event_name": "PostToolUse"})
        self.assertTrue(post_h["triggered"])
        self.assertIn("UNBOUND_MAPPER_XML_METHOD", post_h["output"])

        # (d) Now add `verifyCode` to TradeOrderDO WITHOUT updating explicit <resultMap> in TradeOrderMapper.xml -> ENTITY_FIELD_UNSYNCED
        _w(repo / "src/main/java/acme/trade/TradeOrderDO.java", (
            "package acme.trade;\nimport com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"trade_order\")\npublic class TradeOrderDO {\n  private Long id;\n  private String status;\n  private String verifyCode;\n}\n"
        ))
        cg_dirty2 = build_code_graph_payload(scan(repo, prof, {}, use_cache=True))
        cd2 = run_check_diff(repo, prof, repo / "docs/cotouch", cg_dirty2)
        codes2 = {f["code"] for f in cd2["findings"]}
        self.assertNotIn("DDL_COLUMN_UNSYNCED", {f["code"] for f in cd2["findings"] if f["missingFile"].endswith("TradeOrderDO.java")})
        self.assertIn("ENTITY_FIELD_UNSYNCED", codes2)

        # (e) Sync TradeOrderMapper.xml & OrderExpireJob -> all HIGH omissions resolved (`ok == True`)!
        _w(repo / "src/main/resources/mapper/TradeOrderMapper.xml", (
            "<mapper namespace=\"acme.trade.TradeOrderMapper\">\n"
            "  <resultMap id=\"BaseResultMap\" type=\"acme.trade.TradeOrderDO\">\n"
            "    <id column=\"id\" property=\"id\"/>\n"
            "    <result column=\"status\" property=\"status\"/>\n"
            "    <result column=\"created_by\" property=\"createdBy\"/>\n"
            "    <result column=\"verify_code\" property=\"verifyCode\"/>\n"
            "  </resultMap>\n"
            "  <select id=\"selectById\">SELECT id, status, verify_code FROM trade_order WHERE id = #{id}</select>\n"
            "  <update id=\"updateStatus\">UPDATE trade_order SET status = #{status} WHERE id = #{id}</update>\n"
            "  <update id=\"lockWaitVerify\">UPDATE trade_order SET status = 'WAIT_VERIFY' WHERE id = #{id}</update>\n"
            "</mapper>\n"
        ))
        _w(repo / "src/main/java/acme/trade/OrderExpireJob.java", (
            "package acme.trade;\nimport org.springframework.scheduling.annotation.Scheduled;\n"
            "public class OrderExpireJob {\n  private final TradeOrderMapper mapper = null;\n"
            "  @Scheduled(fixedDelay = 5000)\n"
            "  public void expire() { if (OrderStatusEnum.WAIT_VERIFY != null) mapper.updateStatus(new TradeOrderDO()); }\n}\n"
        ))
        cg_clean = build_code_graph_payload(scan(repo, prof, {}, use_cache=True))
        cd_clean = run_check_diff(repo, prof, repo / "docs/cotouch", cg_clean)
        self.assertTrue(cd_clean["ok"], cd_clean["findings"])
        self.assertEqual(cd_clean["highCount"], 0)

        # 4. Idempotent `install-hooks` for Claude Code + Git pre-commit
        ih1 = install_hooks(repo, target="all")
        self.assertTrue(ih1["ok"])
        self.assertTrue((repo / ".claude/settings.local.json").is_file())
        self.assertTrue((repo / ".git/hooks/pre-commit").is_file())
        ih2 = install_hooks(repo, target="all")
        claude_cfg = json.loads((repo / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertEqual(len(claude_cfg["hooks"]["PreToolUse"]), 2)
        self.assertEqual(len(claude_cfg["hooks"]["PostToolUse"]), 1)
        self.assertEqual(len(claude_cfg["hooks"]["SessionStart"]), 1)
        self.assertTrue(ih2["ok"])

    def test_phase2_method_level_slicing_and_line_resolution_across_stacks(self):
        from cotouch.agent_hooks import run_pre_edit_hook
        from cotouch.brief import build_brief
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "phase2_slice"
        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        _w(repo / "db/V1__init.sql", "CREATE TABLE trade_orders (id BIGINT PRIMARY KEY, status VARCHAR(32));\n")
        _w(repo / "src/main/java/acme/order/CreateOrderReqVO.java", "package acme.order;\npublic class CreateOrderReqVO { private Long skuId; }\n")
        _w(repo / "src/main/java/acme/order/CancelOrderRespVO.java", "package acme.order;\npublic class CancelOrderRespVO { private String reason; }\n")
        _w(repo / "src/main/java/acme/order/StockReleaseDao.java", (
            "package acme.order;\npublic interface StockReleaseDao {\n  int releaseLockedStock(Long orderId);\n}\n"
        ))
        _w(repo / "src/main/resources/mapper/StockReleaseDao.xml", (
            "<mapper namespace=\"acme.order.StockReleaseDao\">\n"
            "  <update id=\"releaseLockedStock\">UPDATE trade_orders SET status = 'CANCELLED' WHERE id = #{orderId}</update>\n"
            "</mapper>\n"
        ))
        _w(repo / "src/main/java/acme/order/OrderService.java", (
            "package acme.order;\n"
            "public interface OrderService {\n"
            "  Long createOrder(CreateOrderReqVO req);\n"
            "  CancelOrderRespVO cancelOrder(Long orderId);\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/order/OrderServiceImpl.java", (
            "package acme.order;\n"
            "public class OrderServiceImpl implements OrderService {\n"
            "  private StockReleaseDao stockReleaseDao;\n"
            "  public Long createOrder(CreateOrderReqVO req) {\n"
            "    return 1L;\n"
            "  }\n"
            "  public CancelOrderRespVO cancelOrder(Long orderId) {\n"
            "    stockReleaseDao.releaseLockedStock(orderId);\n"
            "    return new CancelOrderRespVO();\n"
            "  }\n"
            "}\n"
        ))
        # Python Celery + TypeScript/Vue EventBus & WebStorage in same polyglot workspace
        _w(repo / "worker/tasks.py", (
            "from celery import shared_task\n"
            "@shared_task\n"
            "def send_cancel_receipt(order_id: int) -> None:\n"
            "    pass\n"
        ))
        _w(repo / "worker/api.py", (
            "from worker.tasks import send_cancel_receipt\n"
            "def health_ping() -> str:\n"
            "    return 'ok'\n"
            "def trigger_cancel(order_id: int) -> None:\n"
            "    send_cancel_receipt.delay(order_id)\n"
        ))
        _w(repo / "web/src/components/OrderToast.vue", (
            "<script setup lang='ts'>\n"
            "import { emitter } from '../bus';\n"
            "function mountToast() {\n"
            "  emitter.on('order:cancelled', () => {});\n"
            "  const draft = localStorage.getItem('checkout_draft_v1');\n"
            "}\n"
            "</script>\n"
        ))
        _w(repo / "web/src/bus.ts", "export const emitter = { emit(k: string) {}, on(k: string, fn: any) {} };\n")
        _w(repo / "web/src/views/OrderActions.vue", (
            "<script setup lang='ts'>\n"
            "import { emitter } from '../bus';\n"
            "function handleCancelClick() {\n"
            "  emitter.emit('order:cancelled');\n"
            "  localStorage.removeItem('checkout_draft_v1');\n"
            "}\n"
            "</script>\n"
        ))

        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. Java method slice by Class#method excludes unrelated CreateOrderReqVO from sibling method
        br_cancel = build_brief(repo, prof, repo / "docs/cotouch", {}, ["OrderServiceImpl#cancelOrder"], cg)
        self.assertEqual(br_cancel["methodSlices"][0]["method"], "cancelOrder")
        must_ents = {x["entity"] for x in br_cancel["mustCheckTouchpoints"]}
        self.assertIn("be:class:CancelOrderRespVO", must_ents)
        self.assertIn("be:class:StockReleaseDao", must_ents)
        self.assertNotIn("be:class:CreateOrderReqVO", must_ents)

        # 2. Line-number target `file:8` resolves automatically to `OrderServiceImpl#cancelOrder`
        br_line = build_brief(repo, prof, repo / "docs/cotouch", {}, ["src/main/java/acme/order/OrderServiceImpl.java:8"], cg)
        self.assertEqual(br_line["methodSlices"][0]["method"], "cancelOrder")
        self.assertIn("OrderServiceImpl#cancelOrder", br_line["markdown"])

        # 3. PreToolUse hook auto-locates `old_string` line -> method slice & deduplicates per method (not whole file)
        h_cancel = run_pre_edit_hook(
            repo, prof, repo / "docs/cotouch", {}, cg,
            payload={
                "hook_event_name": "PreToolUse",
                "session_id": "s-p2",
                "tool_input": {
                    "file_path": str(repo / "src/main/java/acme/order/OrderServiceImpl.java"),
                    "old_string": "stockReleaseDao.releaseLockedStock(orderId);",
                },
            },
        )
        self.assertTrue(h_cancel["triggered"])
        self.assertEqual(h_cancel["method"], "cancelOrder")
        self.assertIn("OrderServiceImpl.java#cancelOrder", h_cancel["text"])

        # Same method in same session -> deduplicated
        h_dup = run_pre_edit_hook(
            repo, prof, repo / "docs/cotouch", {}, cg,
            payload={
                "hook_event_name": "PreToolUse",
                "session_id": "s-p2",
                "tool_input": {
                    "file_path": str(repo / "src/main/java/acme/order/OrderServiceImpl.java"),
                    "old_string": "stockReleaseDao.releaseLockedStock(orderId);",
                },
            },
        )
        self.assertFalse(h_dup["triggered"])
        self.assertEqual(h_dup["reason"], "deduplicated_in_session")

        # 4. Python Celery `.delay()` <-> `@shared_task` & line slicing
        br_py = build_brief(repo, prof, repo / "docs/cotouch", {}, ["worker/api.py:5"], cg)
        self.assertEqual(br_py["methodSlices"][0]["method"], "trigger_cancel")
        py_files = [x["file"] for x in br_py["mustCheckTouchpoints"]]
        self.assertIn("worker/tasks.py", py_files)
        br_ping = build_brief(repo, prof, repo / "docs/cotouch", {}, ["worker/api.py#health_ping"], cg)
        self.assertNotIn("worker/tasks.py", [x["file"] for x in br_ping["mustCheckTouchpoints"]])

        # 5. Vue EventBus & WebStorage invisible channel coupling
        br_vue = build_brief(repo, prof, repo / "docs/cotouch", {}, ["web/src/views/OrderActions.vue#handleCancelClick"], cg)
        vue_must = {x["file"]: x["reasons"] for x in br_vue["mustCheckTouchpoints"]}
        self.assertIn("web/src/components/OrderToast.vue", vue_must)
        joined_why = " | ".join(vue_must["web/src/components/OrderToast.vue"])
        self.assertIn("order:cancelled", joined_why)
        self.assertIn("checkout_draft_v1", joined_why)

    def test_phase2_function_level_git_hunk_cochange_mining(self):
        from cotouch.evo import load_or_build_evo_index, rank_evo_partners

        repo = Path(self._tmp.name) / "phase2_evo"
        _w(repo / "src/MegaLoanService.java", (
            "package loan;\n"
            "public class MegaLoanService {\n"
            "  public int approveLoan(int score) {\n"
            "    int base = 100;\n"
            "    return score + base;\n"
            "  }\n\n"
            "  public int disburseFunds(int amount) {\n"
            "    int fee = 5;\n"
            "    return amount - fee;\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/LoanRiskPolicy.java", "package loan;\npublic class LoanRiskPolicy { int v = 0; }\n")
        _w(repo / "src/TreasuryLedger.java", "package loan;\npublic class TreasuryLedger { int v = 0; }\n")
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Tester")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "init")

        # 3 commits touching ONLY approveLoan + LoanRiskPolicy
        for step in range(1, 4):
            _w(repo / "src/MegaLoanService.java", (
                "package loan;\n"
                "public class MegaLoanService {\n"
                "  public int approveLoan(int score) {\n"
                f"    int base = {100 + step};\n"
                "    return score + base;\n"
                "  }\n\n"
                "  public int disburseFunds(int amount) {\n"
                "    int fee = 5;\n"
                "    return amount - fee;\n"
                "  }\n"
                "}\n"
            ))
            _w(repo / "src/LoanRiskPolicy.java", f"package loan;\npublic class LoanRiskPolicy {{ int v = {step}; }}\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", f"risk-{step}")

        # 3 commits touching ONLY disburseFunds + TreasuryLedger
        for step in range(1, 4):
            _w(repo / "src/MegaLoanService.java", (
                "package loan;\n"
                "public class MegaLoanService {\n"
                "  public int approveLoan(int score) {\n"
                "    int base = 103;\n"
                "    return score + base;\n"
                "  }\n\n"
                "  public int disburseFunds(int amount) {\n"
                f"    int fee = {5 + step};\n"
                "    return amount - fee;\n"
                "  }\n"
                "}\n"
            ))
            _w(repo / "src/TreasuryLedger.java", f"package loan;\npublic class TreasuryLedger {{ int v = {step}; }}\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", f"ledger-{step}")

        evo_idx = load_or_build_evo_index(repo)
        self.assertTrue(evo_idx["available"])

        p_approve = rank_evo_partners(
            evo_idx, ["src/MegaLoanService.java"], existing_only_root=repo, root=repo,
            seed_methods={"src/MegaLoanService.java": ("approveLoan", (3, 6))},
        )
        p_disburse = rank_evo_partners(
            evo_idx, ["src/MegaLoanService.java"], existing_only_root=repo, root=repo,
            seed_methods={"src/MegaLoanService.java": ("disburseFunds", (8, 11))},
        )
        self.assertEqual(p_approve[0][0], "src/LoanRiskPolicy.java")
        self.assertEqual(p_disburse[0][0], "src/TreasuryLedger.java")
        import contextlib
        import sqlite3
        db_file = repo / ".git/cotouch.sqlite"
        self.assertTrue(db_file.is_file())
        self.assertFalse((repo / ".git/cotouch-evo-methods.json").exists())
        with contextlib.closing(sqlite3.connect(str(db_file))) as _c:
            hunk_cnt = _c.execute("SELECT COUNT(*) FROM evo_method_hunks WHERE seed_file = ?", ("src/MegaLoanService.java",)).fetchone()[0]
        self.assertEqual(hunk_cnt, 1)

    def test_phase2_invisible_channels_dlx_cache_lock_and_surgical_check_diff(self):
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.query import run_writers_query
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "phase2_channels"
        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        _w(repo / "db/V1__init.sql", "CREATE TABLE billing_orders (id BIGINT PRIMARY KEY, status VARCHAR(32));\n")
        _w(repo / "src/main/java/acme/bill/CacheConst.java", (
            "package acme.bill;\n"
            "public interface CacheConst {\n"
            "  String BILL_USER_CACHE = \"bill_user_cache\";\n"
            "  String ORDER_LOCK_KEY = \"lock:bill:order\";\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/MqQueueEnum.java", (
            "package acme.bill;\n"
            "public enum MqQueueEnum {\n"
            "  QUEUE_ORDER_CANCEL(\"bill.direct\", \"bill.order.cancel\", \"bill.order.cancel\"),\n"
            "  QUEUE_TTL_ORDER_CANCEL(\"bill.direct.ttl\", \"bill.order.cancel.ttl\", \"bill.order.cancel.ttl\");\n"
            "  MqQueueEnum(String ex, String q, String rk) {}\n"
            "  public String getExchange() { return \"\"; }\n"
            "  public String getRouteKey() { return \"\"; }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/OrderCancelledEvent.java", (
            "package acme.bill;\npublic class OrderCancelledEvent { private final Long orderId; public OrderCancelledEvent(Long id) { this.orderId = id; } }\n"
        ))
        _w(repo / "src/main/java/acme/bill/OrderAuditListener.java", (
            "package acme.bill;\nimport org.springframework.context.event.EventListener;\n"
            "public class OrderAuditListener {\n"
            "  @EventListener\n"
            "  public void onCancelled(OrderCancelledEvent ev) {}\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/OrderCancelMqSender.java", (
            "package acme.bill;\n"
            "public class OrderCancelMqSender {\n"
            "  private Object amqpTemplate;\n"
            "  public void sendDelay(Long id) {\n"
            "    amqpTemplate.convertAndSend(MqQueueEnum.QUEUE_TTL_ORDER_CANCEL.getExchange(), MqQueueEnum.QUEUE_TTL_ORDER_CANCEL.getRouteKey(), id);\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/OrderCancelMqReceiver.java", (
            "package acme.bill;\nimport org.springframework.amqp.rabbit.annotation.RabbitListener;\n"
            "@RabbitListener(queues = \"bill.order.cancel\")\n"
            "public class OrderCancelMqReceiver {\n"
            "  public void handle(Long id) {}\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/BillingOrderMapper.java", (
            "package acme.bill;\npublic interface BillingOrderMapper {\n"
            "  String selectStatus(Long id);\n"
            "  int updateOrderStatus(Long id, String status);\n"
            "}\n"
        ))
        _w(repo / "src/main/resources/mapper/BillingOrderMapper.xml", (
            "<mapper namespace=\"acme.bill.BillingOrderMapper\">\n"
            "  <select id=\"selectStatus\">SELECT status FROM billing_orders WHERE id = #{id}</select>\n"
            "  <update id=\"updateOrderStatus\">UPDATE billing_orders SET status = #{status} WHERE id = #{id}</update>\n"
            "</mapper>\n"
        ))
        _w(repo / "src/main/java/acme/bill/OrderSweepJob.java", (
            "package acme.bill;\nimport org.springframework.scheduling.annotation.Scheduled;\n"
            "public class OrderSweepJob {\n"
            "  private BillingOrderMapper mapper;\n"
            "  private Object redissonClient;\n"
            "  @Scheduled(fixedDelay = 60000)\n"
            "  public void sweep() {\n"
            "    redissonClient.getLock(CacheConst.ORDER_LOCK_KEY);\n"
            "    mapper.updateOrderStatus(1L, \"EXPIRED\");\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/UserCacheEvictor.java", (
            "package acme.bill;\nimport org.springframework.cache.annotation.CacheEvict;\n"
            "public class UserCacheEvictor {\n"
            "  @CacheEvict(cacheNames = \"bill_user_cache\", key = \"#userId\")\n"
            "  public void evictUser(Long userId) {}\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/bill/BillingOrderServiceImpl.java", (
            "package acme.bill;\nimport org.springframework.cache.annotation.Cacheable;\n"
            "public class BillingOrderServiceImpl {\n"
            "  private BillingOrderMapper mapper;\n"
            "  private Object eventPublisher;\n"
            "  private Object redissonClient;\n"
            "  @Cacheable(cacheNames = CacheConst.BILL_USER_CACHE, key = \"#id\")\n"
            "  public String queryStatusOnly(Long id) {\n"
            "    return mapper.selectStatus(id);\n"
            "  }\n"
            "  public void cancelOrder(Long id) {\n"
            "    redissonClient.getLock(CacheConst.ORDER_LOCK_KEY);\n"
            "    mapper.updateOrderStatus(id, \"CANCELLED\");\n"
            "    OrderCancelledEvent ev = new OrderCancelledEvent(id);\n"
            "    eventPublisher.publishEvent(ev);\n"
            "  }\n"
            "}\n"
        ))

        git(repo, "init", "-q")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Tester")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "init channels")

        inv1 = scan(repo, prof, {}, use_cache=True)
        cg1 = build_code_graph_payload(inv1)

        # 1. RabbitMQ TTL queue enum resolves to base consumer queue `bill.order.cancel`
        mq_w = run_writers_query(repo / "docs/cotouch", prof, "bill.order.cancel", cg1)
        self.assertTrue(mq_w["found"])
        self.assertEqual(mq_w["targetKind"], "event")
        self.assertIn("be:class:OrderCancelMqSender", [x["entity"] for x in mq_w["producersOrEvictors"]])
        self.assertIn("be:class:OrderCancelMqReceiver", [x["entity"] for x in mq_w["consumersOrReaders"]])

        # 2. Constant `CacheConst.BILL_USER_CACHE` and literal `"bill_user_cache"` converge to `cache:bill_user_cache`
        ck_w = run_writers_query(repo / "docs/cotouch", prof, "bill_user_cache", cg1)
        self.assertTrue(ck_w["found"])
        self.assertEqual(ck_w["targetKind"], "cache")
        self.assertIn("be:class:BillingOrderServiceImpl", [x["entity"] for x in ck_w["consumersOrReaders"]])
        self.assertIn("be:class:UserCacheEvictor", [x["entity"] for x in ck_w["producersOrEvictors"]])

        # 3. Distributed lock `lock:bill:order` links competing lock holders
        lk_w = run_writers_query(repo / "docs/cotouch", prof, "lock:bill:order", cg1)
        self.assertTrue(lk_w["found"])
        self.assertEqual(lk_w["targetKind"], "lock")
        self.assertEqual(
            sorted(x["entity"] for x in lk_w["producersOrEvictors"]),
            ["be:class:BillingOrderServiceImpl", "be:class:OrderSweepJob"],
        )

        # 4. Surgical `check-diff`: editing ONLY `queryStatusOnly` does NOT trigger false `BYPASS_WRITER_UNTOUCHED`,
        #    while it DOES remind about coupled `UserCacheEvictor` (`CACHE_CHANNEL_UNTOUCHED`)!
        svc_file = repo / "src/main/java/acme/bill/BillingOrderServiceImpl.java"
        orig_svc = svc_file.read_text(encoding="utf-8")
        _w(svc_file, orig_svc.replace("return mapper.selectStatus(id);", "String s = mapper.selectStatus(id);\n    return s;"))
        inv_read_edit = scan(repo, prof, {}, use_cache=True)
        self.assertTrue(inv_read_edit["incrementalDelta"])
        # Verify incremental delta cache produces 100% byte-identical graph to full uncached scan
        inv_fresh = scan(repo, prof, {}, use_cache=False)
        self.assertEqual(inv_read_edit["entityNodes"], inv_fresh["entityNodes"])
        self.assertEqual(inv_read_edit["edges"], inv_fresh["edges"])

        cd_read = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(inv_read_edit))
        read_codes = {f["code"] for f in cd_read["findings"]}
        self.assertNotIn("BYPASS_WRITER_UNTOUCHED", read_codes)
        self.assertNotIn("EVENT_CONSUMER_UNTOUCHED", read_codes)
        self.assertIn("CACHE_CHANNEL_UNTOUCHED", read_codes)

        # 5. Now edit `cancelOrder` (table write + event publish) -> triggers both `BYPASS_WRITER_UNTOUCHED` and `EVENT_CONSUMER_UNTOUCHED`!
        _w(svc_file, orig_svc.replace("mapper.updateOrderStatus(id, \"CANCELLED\");", "mapper.updateOrderStatus(id, \"CLOSED_BY_USER\");"))
        cd_write = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=True)))
        write_codes = {f["code"] for f in cd_write["findings"]}
        self.assertIn("BYPASS_WRITER_UNTOUCHED", write_codes)
        self.assertIn("EVENT_CONSUMER_UNTOUCHED", write_codes)
        br_slice = build_brief(repo, prof, repo / "docs/cotouch", {}, ["BillingOrderServiceImpl#cancelOrder"], build_code_graph_payload(inv_fresh))
        self.assertIn("OrderAuditListener", br_slice["markdown"])
        self.assertIn("lock:bill:order", br_slice["markdown"])

    def test_phase3_tanstack_query_swr_singleton_composables_and_jotai_atoms(self):
        from cotouch.brief import build_brief
        from cotouch.query import run_writers_query
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "phase3_fe_state"
        prof = load_profile(repo, repo / "docs/cotouch", required=False)

        # 1. TanStack Query (inline array key + TkDodo queryKey factory) + SWR + RTK Query
        _w(repo / "src/queries/orderKeys.ts", (
            "export const orderKeys = {\n"
            "  all: ['orders'] as const,\n"
            "  detail: (id: string) => [...orderKeys.all, id] as const,\n"
            "};\n"
        ))
        _w(repo / "src/views/OrderTable.tsx", (
            "import { orderKeys } from '../queries/orderKeys';\n"
            "export function OrderTable() {\n"
            "  const q1 = useQuery({ queryKey: ['invoices', 1] });\n"
            "  const q2 = useSuspenseQuery({ queryKey: orderKeys.detail('42') });\n"
            "  const q3 = useSWR('/api/shipping/rates');\n"
            "  return null;\n"
            "}\n"
        ))
        _w(repo / "src/views/OrderRefundModal.tsx", (
            "import { orderKeys } from '../queries/orderKeys';\n"
            "export function OrderRefundModal(queryClient: any) {\n"
            "  function submitRefund() {\n"
            "    queryClient.invalidateQueries({ queryKey: ['invoices'] });\n"
            "    queryClient.setQueryData({ queryKey: orderKeys.all }, []);\n"
            "    mutate('/api/shipping/rates');\n"
            "  }\n"
            "  return null;\n"
            "}\n"
        ))
        _w(repo / "src/services/rtkBillingApi.ts", (
            "export const billingApi = {\n"
            "  list: { providesTags: ['BillingLedger'] },\n"
            "};\n"
        ))
        _w(repo / "src/services/rtkBillingMutation.ts", (
            "export const billingMut = {\n"
            "  charge: { invalidatesTags: [{ type: 'BillingLedger' }] },\n"
            "};\n"
        ))

        # 2. Singleton stateful composable (`ref` at module scope) vs stateless helper composable + Jotai atom
        _w(repo / "src/composables/useUserSession.ts", (
            "import { ref } from 'vue';\n"
            "const sessionToken = ref('');\n"
            "export function useUserSession() {\n"
            "  function setToken(t: string) { sessionToken.value = t; }\n"
            "  function resetSession() { sessionToken.value = ''; }\n"
            "  return { sessionToken, setToken, resetSession };\n"
            "}\n"
        ))
        _w(repo / "src/composables/useStatelessFmt.ts", (
            "export function useStatelessFmt() {\n"
            "  const prefix = 'USD';\n"
            "  return { fmt: (n: number) => prefix + n };\n"
            "}\n"
        ))
        _w(repo / "src/atoms/checkoutAtom.ts", (
            "import { atom } from 'jotai';\n"
            "export const checkoutDraftAtom = atom<string[]>([]);\n"
        ))
        _w(repo / "src/views/HeaderAvatar.vue", (
            "<script setup lang='ts'>\n"
            "import { useUserSession } from '../composables/useUserSession';\n"
            "import { useStatelessFmt } from '../composables/useStatelessFmt';\n"
            "const { sessionToken } = useUserSession();\n"
            "const { fmt } = useStatelessFmt();\n"
            "</script>\n"
        ))
        _w(repo / "src/views/LoginDialog.vue", (
            "<script setup lang='ts'>\n"
            "import { useUserSession } from '../composables/useUserSession';\n"
            "import { checkoutDraftAtom } from '../atoms/checkoutAtom';\n"
            "function doLogin() {\n"
            "  const { setToken } = useUserSession();\n"
            "  setToken('jwt-123');\n"
            "  const setDraft = useSetAtom(checkoutDraftAtom);\n"
            "  setDraft(['sku-1']);\n"
            "}\n"
            "</script>\n"
        ))
        _w(repo / "src/router/sessionGuard.ts", (
            "import { useUserSession } from '../composables/useUserSession';\n"
            "export function installGuard() {\n"
            "  const { resetSession } = useUserSession();\n"
            "  resetSession();\n"
            "}\n"
        ))

        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # Stateless composable must NOT pollute virtual stores
        self.assertNotIn("state:store:stateless-fmt", cg["nodes"])
        self.assertIn("state:store:user-session", cg["nodes"])
        self.assertIn("state:store:checkoutDraftAtom", cg["nodes"])

        # Singleton composable writers vs readers vs route-guard bypass
        w_sess = run_writers_query(repo / "docs/cotouch", prof, "useUserSession", cg)
        self.assertTrue(w_sess["found"])
        self.assertEqual(w_sess["targetKind"], "store")
        self.assertIn("be:ts:src/views/LoginDialog.vue", [x["entity"] for x in w_sess["normalWriters"]])
        self.assertIn("be:ts:src/router/sessionGuard.ts", [x["entity"] for x in w_sess["bypassAndAsyncWriters"]])
        self.assertIn("be:ts:src/views/HeaderAvatar.vue", w_sess["readers"])

        # Jotai atom writer resolution
        w_atom = run_writers_query(repo / "docs/cotouch", prof, "checkoutDraftAtom", cg)
        self.assertTrue(w_atom["found"])
        self.assertIn("be:ts:src/views/LoginDialog.vue", [x["entity"] for x in w_atom["normalWriters"]])

        # TanStack Query + SWR + RTK Query server-state cache linking
        br_tbl = build_brief(repo, prof, repo / "docs/cotouch", {}, ["src/views/OrderTable.tsx"], cg)
        must_files = {x["file"]: " | ".join(x["reasons"]) for x in br_tbl["mustCheckTouchpoints"]}
        self.assertIn("src/views/OrderRefundModal.tsx", must_files)
        self.assertIn("query:invoices", must_files["src/views/OrderRefundModal.tsx"])
        self.assertIn("query:/api/shipping/rates", must_files["src/views/OrderRefundModal.tsx"])
        w_qfac = run_writers_query(repo / "docs/cotouch", prof, "query:orderKeys", cg)
        self.assertTrue(w_qfac["found"])
        self.assertIn("be:ts:src/views/OrderRefundModal.tsx", [x["entity"] for x in w_qfac["producersOrEvictors"]])
        self.assertIn("be:ts:src/views/OrderTable.tsx", [x["entity"] for x in w_qfac["consumersOrReaders"]])

        w_rtk = run_writers_query(repo / "docs/cotouch", prof, "query:BillingLedger", cg)
        self.assertTrue(w_rtk["found"])
        self.assertIn("be:ts:src/services/rtkBillingMutation.ts", [x["entity"] for x in w_rtk["producersOrEvictors"]])
        self.assertIn("be:ts:src/services/rtkBillingApi.ts", [x["entity"] for x in w_rtk["consumersOrReaders"]])

    def test_phase3_cross_stack_permissions_shared_configs_go_structs_and_check_diff(self):
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.query import run_field_query, run_writers_query
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "phase3_perm_go"
        prof = load_profile(repo, repo / "docs/cotouch", required=False)

        _w(repo / "backend/src/main/java/acme/sys/SysAccountController.java", (
            "package acme.sys;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/sys/account\")\n"
            "public class SysAccountController {\n"
            "  @Value(\"${pay.webhook.signing-secret}\")\n"
            "  private String webhookSecret;\n"
            "  @Value(\"${single.file.only.flag}\")\n"
            "  private String soloFlag;\n"
            "  @PostMapping(\"/reset-pwd\")\n"
            "  @PreAuthorize(\"@ss.hasPermi('system:account:resetPwd')\")\n"
            "  public void resetPwd() {}\n"
            "}\n"
        ))
        _w(repo / "backend/src/main/java/acme/sys/WebhookVerifier.java", (
            "package acme.sys;\n"
            "public class WebhookVerifier {\n"
            "  @Value(\"${pay.webhook.signing-secret}\")\n"
            "  private String secret;\n"
            "}\n"
        ))
        _w(repo / "frontend/src/views/sys/AccountManage.vue", (
            "<template>\n"
            "  <button v-hasPermi=\"['system:account:resetPwd']\">Reset</button>\n"
            "</template>\n"
            "<script setup lang='ts'>\n"
            "const canExport = hasAuth('system:account:export');\n"
            "</script>\n"
        ))
        _w(repo / "db/V1__orders.sql", "CREATE TABLE ledger_entries (id BIGINT PRIMARY KEY, total_cents BIGINT);\n")
        _w(repo / "go-svc/ledger/handler.go", (
            "package ledger\n\n"
            "type LedgerEntryDTO struct {\n"
            "    ID int64 `json:\"id\"`\n"
            "    TotalAmount int64 `json:\"totalAmount\" gorm:\"column:total_cents\"`\n"
            "}\n\n"
            "func HealthCheck() string {\n"
            "    return \"ok\"\n"
            "}\n\n"
            "func SettleEntry(db any) error {\n"
            "    _ = \"UPDATE ledger_entries SET total_cents = 100\"\n"
            "    return nil\n"
            "}\n"
        ))

        git(repo, "init", "-q")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Tester")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "init perm & go")

        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. Shared config materialized (`>=2` nodes), 1-off config omitted (`0` clutter)
        self.assertIn("config:pay.webhook.signing-secret", cg["nodes"])
        self.assertNotIn("config:single.file.only.flag", cg["nodes"])

        # 2. Backend `@PreAuthorize` bridges directly to Vue `v-hasPermi` even with zero HTTP URL in the Vue component!
        br_ctrl = build_brief(repo, prof, repo / "docs/cotouch", {}, ["SysAccountController"], cg)
        must_map = {x["file"]: " | ".join(x["reasons"]) for x in br_ctrl["mustCheckTouchpoints"]}
        self.assertIn("frontend/src/views/sys/AccountManage.vue", must_map)
        self.assertIn("system:account:resetPwd", must_map["frontend/src/views/sys/AccountManage.vue"])
        self.assertIn("backend/src/main/java/acme/sys/WebhookVerifier.java", must_map)

        pw = run_writers_query(repo / "docs/cotouch", prof, "system:account:resetPwd", cg)
        self.assertTrue(pw["found"])
        self.assertEqual(pw["targetKind"], "permission")

        # 3. Go struct `gorm:"column:total_cents"` field lineage + `file.go:line` function slicing
        fq = run_field_query(repo / "docs/cotouch", prof, "ledger_entries.total_cents", cg)
        self.assertTrue(any(h["file"] == "go-svc/ledger/handler.go" for h in fq["contractFields"]))
        br_go = build_brief(repo, prof, repo / "docs/cotouch", {}, ["go-svc/ledger/handler.go:13"], cg)
        self.assertEqual(br_go["methodSlices"][0]["method"], "SettleEntry")

        # 4. Rename permission code on backend controller without updating Vue `v-hasPermi` -> HIGH PERMISSION_CODE_UNSYNCED!
        ctrl_fp = repo / "backend/src/main/java/acme/sys/SysAccountController.java"
        _w(ctrl_fp, ctrl_fp.read_text(encoding="utf-8").replace("system:account:resetPwd", "system:account:changePassword"))
        cg_after = build_code_graph_payload(scan(repo, prof, {}, use_cache=True))
        cd = run_check_diff(repo, prof, repo / "docs/cotouch", cg_after)
        perm_findings = [f for f in cd["findings"] if f["code"] == "PERMISSION_CODE_UNSYNCED"]
        self.assertEqual(len(perm_findings), 1)
        self.assertEqual(perm_findings[0]["severity"], "HIGH")
        self.assertEqual(perm_findings[0]["missingFile"], "frontend/src/views/sys/AccountManage.vue")

    def test_phase3_progressive_treesitter_ast_walkers_and_cache_signature_coherence(self):
        from cotouch.assist import run_doctor
        from cotouch.cache import _profile_scan_digest
        from cotouch.contracts import camel_to_snake
        from cotouch.ts_ast import (
            ast_backend_status,
            enrich_go_with_ast,
            enrich_java_with_ast,
            enrich_ts_with_ast,
            reset_ast_cache,
        )

        class FakeNode:
            def __init__(self, ntype: str, text: str = "", start_line: int = 0, end_line: int = 0, children=None, fields=None):
                self.type = ntype
                self.text = text.encode("utf-8") if text else b""
                self.start_point = (start_line, 0)
                self.end_point = (end_line, 0)
                self.children = list(children or ())
                self.fields = dict(fields or {})

            def child_by_field_name(self, k: str):
                return self.fields.get(k)

        # 1. Verify Java AST walker resolves parameter & local-variable receiver calls (`helper.releaseStock`, `orderRepo.saveOrder`)
        j_field = FakeNode(
            "field_declaration",
            fields={"type": FakeNode("type_identifier", "OrderRepository")},
            children=[FakeNode("variable_declarator", fields={"name": FakeNode("identifier", "orderRepo")})],
        )
        j_param = FakeNode(
            "formal_parameter",
            fields={"type": FakeNode("type_identifier", "StockReleaseHelper"), "name": FakeNode("identifier", "helper")},
        )
        j_inv_repo = FakeNode(
            "method_invocation",
            fields={"object": FakeNode("identifier", "this.orderRepo"), "name": FakeNode("identifier", "saveOrder")},
        )
        j_inv_param = FakeNode(
            "method_invocation",
            fields={"object": FakeNode("identifier", "helper"), "name": FakeNode("identifier", "releaseStock")},
        )
        j_meth = FakeNode(
            "method_declaration",
            start_line=9,
            end_line=18,
            fields={"name": FakeNode("identifier", "cancelWithHelper")},
            children=[j_param, j_inv_repo, j_inv_param],
        )
        j_root = FakeNode("program", children=[j_field, j_meth])
        j_out = enrich_java_with_ast("", "OrderFacade", tree_root=j_root)
        self.assertIsNotNone(j_out)
        self.assertEqual(j_out["methods"], [{"name": "cancelWithHelper", "startLine": 10, "endLine": 19}])
        self.assertEqual(j_out["methodMapperCalls"]["cancelWithHelper"], {"OrderRepository": ["saveOrder"]})
        self.assertEqual(j_out["methodCollabCalls"]["cancelWithHelper"], {"StockReleaseHelper": ["releaseStock"]})

        # 2. Verify TS AST walker (arrow function declarator + function declaration)
        ts_arrow = FakeNode(
            "variable_declarator",
            start_line=4,
            end_line=8,
            fields={
                "name": FakeNode("identifier", "submitOrder"),
                "value": FakeNode("arrow_function", children=[FakeNode("identifier", "cancelOrderApi")]),
            },
            children=[FakeNode("identifier", "cancelOrderApi")],
        )
        ts_out = enrich_ts_with_ast("", ".ts", tree_root=FakeNode("program", children=[ts_arrow]))
        self.assertIsNotNone(ts_out)
        self.assertEqual(ts_out["methodSpans"], [{"name": "submitOrder", "startLine": 5, "endLine": 9}])
        self.assertIn("cancelOrderApi", ts_out["functionCalls"]["submitOrder"])

        # 3. Verify Go AST walker (struct json/gorm tags + method spans)
        go_field = FakeNode(
            "field_declaration",
            children=[
                FakeNode("field_identifier", "PayAmount"),
                FakeNode("raw_string_literal", '`json:"payAmount" gorm:"column:pay_cents"`'),
            ],
        )
        go_struct = FakeNode(
            "type_spec",
            fields={"name": FakeNode("type_identifier", "PayRecord"), "type": FakeNode("struct_type", children=[go_field])},
        )
        go_fn = FakeNode(
            "function_declaration",
            start_line=11,
            end_line=16,
            fields={"name": FakeNode("identifier", "HandlePay")},
            children=[FakeNode("identifier", "PayRecord")],
        )
        go_out = enrich_go_with_ast("", camel_to_snake, tree_root=FakeNode("source_file", children=[go_struct, go_fn]))
        self.assertIsNotNone(go_out)
        self.assertEqual(go_out["fields"][0]["column"], "pay_cents")
        self.assertEqual(go_out["methodSpans"], [{"name": "HandlePay", "startLine": 12, "endLine": 17}])

        # 4. Verify `COTOUCH_DISABLE_TREESITTER=1` fallback & doctor/scan `astBackend` metadata
        import os

        prev_env = os.environ.get("COTOUCH_DISABLE_TREESITTER")
        try:
            os.environ["COTOUCH_DISABLE_TREESITTER"] = "1"
            reset_ast_cache()
            st_disabled = ast_backend_status()
            self.assertFalse(st_disabled["available"])
            self.assertEqual(st_disabled["signature"], "stdlib")
            repo = Path(self._tmp.name) / "phase3_doc"
            _w(repo / "app.py", "def hello(): return 1\n")
            doc_res = run_doctor(repo, repo / "docs/cotouch")
            self.assertEqual(doc_res["astBackend"]["signature"], "stdlib")
            prof = load_profile(repo, repo / "docs/cotouch", required=False)
            self.assertTrue(len(_profile_scan_digest(prof)) == 64)
        finally:
            if prev_env is None:
                os.environ.pop("COTOUCH_DISABLE_TREESITTER", None)
            else:
                os.environ["COTOUCH_DISABLE_TREESITTER"] = prev_env
            reset_ast_cache()

    def test_pyproject_manifest_and_omission_benchmark_suite(self) -> None:
        from cotouch import __version__

        repo_root = Path(__file__).resolve().parents[1]
        pyproj_txt = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
        # Ensure `[project]` scalar/list keys precede `[project.optional-dependencies]` (PEP 621 table scoping)
        self.assertLess(pyproj_txt.index("classifiers = ["), pyproj_txt.index("[project.optional-dependencies]"))
        if sys.version_info >= (3, 11):
            import tomllib

            parsed = tomllib.loads(pyproj_txt)
            proj = parsed["project"]
            self.assertEqual(proj["version"], __version__)
            self.assertIn("keywords", proj)
            self.assertIn("classifiers", proj)
            self.assertEqual(set(proj["optional-dependencies"].keys()), {"ast"})
            for req in proj["optional-dependencies"]["ast"]:
                self.assertNotIn("::", req)

        # Verify 10-fault + 6-clean-control cross-layer omission benchmark deterministically offline
        sys.path.insert(0, str(repo_root / "benchmarks"))
        try:
            from run_omission_benchmark import run_omission_suite

            report = run_omission_suite(with_cbm=False)
            ct = report["summary"]["cotouch_check_diff"]
            self.assertEqual(ct["faultsCaught"], 10)
            self.assertEqual(ct["faultsTotal"], 10)
            self.assertEqual(ct["falseAlarms"], 0)
            self.assertEqual(ct["cleanEditsTotal"], 6)
            self.assertEqual(ct["f1"], 1.0)
        finally:
            if str(repo_root / "benchmarks") in sys.path:
                sys.path.remove(str(repo_root / "benchmarks"))

    def test_v290_mbg_resultmap_semantic_diff_log_filter_cotouch_ack_and_setup(self) -> None:
        from cotouch.agent_hooks import install_hooks
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "v290_mbg_app"
        _w(repo / "db/schema.sql", "CREATE TABLE oms_invoice (id BIGINT PRIMARY KEY, status INT, total_cents INT);\n")
        # Plain MyBatis-Generator POJO with NO @TableName and NO DO/Entity suffix!
        _w(repo / "src/main/java/acme/model/OmsInvoice.java", (
            "package acme.model;\nimport java.io.Serializable;\n"
            "public class OmsInvoice implements Serializable {\n"
            "  private Long id;\n  private Integer status;\n  private Integer totalCents;\n"
            "  public void setStatus(Integer s) { this.status = s; }\n}\n"
        ))
        _w(repo / "src/main/java/acme/mapper/OmsInvoiceMapper.java", (
            "package acme.mapper;\nimport acme.model.OmsInvoice;\n"
            "public interface OmsInvoiceMapper {\n  OmsInvoice selectByPrimaryKey(Long id);\n  int updateByPrimaryKey(OmsInvoice row);\n}\n"
        ))
        _w(repo / "src/main/resources/mapper/OmsInvoiceMapper.xml", (
            "<mapper namespace=\"acme.mapper.OmsInvoiceMapper\">\n"
            "  <resultMap id=\"BaseResultMap\" type=\"acme.model.OmsInvoice\">\n"
            "    <id column=\"id\" property=\"id\"/>\n"
            "    <result column=\"status\" property=\"status\"/>\n"
            "    <result column=\"total_cents\" property=\"totalCents\"/>\n"
            "  </resultMap>\n"
            "  <select id=\"selectByPrimaryKey\" resultMap=\"BaseResultMap\">SELECT id, status, total_cents FROM oms_invoice WHERE id = #{id}</select>\n"
            "  <update id=\"updateByPrimaryKey\">UPDATE oms_invoice SET status = #{status} WHERE id = #{id}</update>\n"
            "</mapper>\n"
        ))
        _w(repo / "src/main/java/acme/service/InvoiceService.java", (
            "package acme.service;\nimport acme.mapper.OmsInvoiceMapper;\nimport acme.model.OmsInvoice;\n"
            "import org.springframework.data.redis.core.StringRedisTemplate;\nimport org.springframework.stereotype.Service;\n"
            "@Service\npublic class InvoiceService {\n  private OmsInvoiceMapper mapper;\n  private StringRedisTemplate redis;\n"
            "  public OmsInvoice queryDetail(Long id) {\n    redis.opsForValue().set(\"inv:detail\", \"1\");\n    log.info(\"loaded invoice\");\n    return mapper.selectByPrimaryKey(id);\n  }\n"
            "  public void closeInvoice(Long id) {\n    OmsInvoice row = new OmsInvoice();\n    row.setStatus(4);\n    mapper.updateByPrimaryKey(row);\n  }\n}\n"
        ))
        _w(repo / "src/main/java/acme/service/InvoiceCacheCleaner.java", (
            "package acme.service;\nimport org.springframework.data.redis.core.StringRedisTemplate;\nimport org.springframework.stereotype.Service;\n"
            "@Service\npublic class InvoiceCacheCleaner {\n  private StringRedisTemplate redis;\n"
            "  public void purge(Long id) { redis.delete(\"inv:detail\"); }\n}\n"
        ))
        _w(repo / "src/main/java/acme/job/InvoiceExpireJob.java", (
            "package acme.job;\nimport acme.mapper.OmsInvoiceMapper;\nimport acme.model.OmsInvoice;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n"
            "@Component\npublic class InvoiceExpireJob {\n  private OmsInvoiceMapper mapper;\n"
            "  @Scheduled(cron = \"0 */5 * * * ?\")\n  public void sweep() { mapper.updateByPrimaryKey(new OmsInvoice()); }\n}\n"
        ))
        _w(repo / "src/main/java/acme/web/InvoiceController.java", (
            "package acme.web;\nimport acme.model.OmsInvoice;\nimport acme.service.InvoiceService;\n"
            "import org.springframework.web.bind.annotation.GetMapping;\nimport org.springframework.web.bind.annotation.PostMapping;\n"
            "import org.springframework.web.bind.annotation.RequestMapping;\nimport org.springframework.web.bind.annotation.RestController;\n"
            "@RestController\n@RequestMapping(\"/invoice\")\npublic class InvoiceController {\n  private InvoiceService service;\n"
            "  @GetMapping(\"/detail\")\n  public OmsInvoice detail(Long id) { return service.queryDetail(id); }\n"
            "  @PostMapping(\"/close\")\n  public void close(Long id) { service.closeInvoice(id); }\n}\n"
        ))
        git(repo, "init", "-q")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        cg0 = build_code_graph_payload(scan(repo, prof, {}, use_cache=True))
        # Verify MBG plain POJO promoted to `entity` with `table == oms_invoice` & method-scoped upstream entrypoints
        self.assertEqual(cg0["nodes"]["be:class:OmsInvoice"]["role"], "entity")
        self.assertEqual(cg0["nodes"]["be:class:OmsInvoice"]["table"], "oms_invoice")
        br = build_brief(repo, prof, repo / "docs/cotouch", {}, ["InvoiceService#closeInvoice"], cg0)
        ep_trigs = [ep["trigger"] for ep in br["upstreamEntrypoints"]]
        self.assertIn("POST /invoice/close", ep_trigs)
        self.assertNotIn("GET /invoice/detail", ep_trigs)

        # 1. Trailing inline comment on status write (`row.setStatus(4); // closed`) -> 0 findings!
        svc_fp = repo / "src/main/java/acme/service/InvoiceService.java"
        orig_svc = svc_fp.read_text(encoding="utf-8")
        _w(svc_fp, orig_svc.replace("row.setStatus(4);", "row.setStatus(4); // closed"))
        cd_comment = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=True)))
        self.assertTrue(cd_comment["clean"], cd_comment["findings"])

        # 2. Pure log-only edit (`} else { log.info(...); }`) inside cache-writing method -> 0 findings!
        _w(svc_fp, orig_svc.replace("log.info(\"loaded invoice\");", "log.warn(\"loaded invoice slow\");"))
        cd_log = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=True)))
        self.assertTrue(cd_log["clean"], cd_log["findings"])

        # 3. Actual status write change -> MEDIUM non-blocking reminder (`ok == True` in `--strict`), suppressible via `cotouch-ack`!
        _w(svc_fp, orig_svc.replace("row.setStatus(4);", "row.setStatus(5);"))
        cd_adv = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=True)))
        self.assertTrue(cd_adv["ok"])  # HIGH == 0 -> safe for `--strict` pre-commit
        self.assertEqual(cd_adv["highCount"], 0)
        self.assertEqual(cd_adv["mediumCount"], 1)
        self.assertEqual(cd_adv["findings"][0]["code"], "BYPASS_WRITER_UNTOUCHED")
        _w(svc_fp, orig_svc.replace("row.setStatus(4);", "row.setStatus(5); // cotouch-ack: InvoiceExpireJob"))
        cd_acked = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=True)))
        self.assertTrue(cd_acked["clean"])
        self.assertEqual(cd_acked["suppressedCount"], 1)
        _w(svc_fp, orig_svc)

        # 4. MBG POJO field added without updating `<resultMap>` -> deterministic HIGH `ENTITY_FIELD_UNSYNCED`!
        mbg_fp = repo / "src/main/java/acme/model/OmsInvoice.java"
        _w(mbg_fp, mbg_fp.read_text(encoding="utf-8").replace("private Integer totalCents;", "private Integer totalCents;\n  private String taxCode;"))
        cd_mbg = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=True)))
        self.assertFalse(cd_mbg["ok"])
        self.assertEqual(cd_mbg["highCount"], 1)
        self.assertEqual(cd_mbg["findings"][0]["code"], "ENTITY_FIELD_UNSYNCED")

        # 5. Multi-editor `cotouch setup --target cursor` wires `.cursor/mcp.json`
        st_res = install_hooks(repo, target="cursor")
        self.assertTrue(st_res["ok"])
        self.assertTrue((repo / ".cursor/mcp.json").is_file())

    def test_v300_dual_repo_dto_to_vue_field_lineage_5lane_export_and_mit_license(self) -> None:
        import argparse
        from cotouch import __version__
        from cotouch.assist import _discover_candidate_siblings
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.cli import _ctx, _get_code_graph
        from cotouch.export_html import export_html
        from cotouch.query import run_field_query

        repo_root = Path(__file__).resolve().parents[1]
        lic_txt = (repo_root / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", lic_txt)
        for mf in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
            m_data = json.loads((repo_root / mf).read_text(encoding="utf-8"))
            self.assertEqual(m_data["version"], __version__)
            self.assertEqual(m_data["license"], "MIT")

        # Build two independent separated Git repositories (`trade-server` + `trade-ui-admin`) plus an unrelated repo (`blog-ui`)
        ws = Path(self._tmp.name) / "v300_dual_ws"
        be = ws / "trade-server"
        fe = ws / "trade-ui-admin"
        unrelated = ws / "blog-ui"
        _w(unrelated / "package.json", '{"name": "blog-ui", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(unrelated / "src/main.ts", "export const x = 1;\n")

        _w(be / "pom.xml", "<project><groupId>com.acme.trade</groupId><artifactId>trade-server</artifactId></project>\n")
        _w(be / "db/V1__init.sql", "CREATE TABLE trade_order (id BIGINT PRIMARY KEY, pay_channel VARCHAR(32), status INT);\n")
        _w(be / "src/main/java/com/acme/trade/model/TradeOrder.java", (
            "package com.acme.trade.model;\n"
            "public class TradeOrder {\n  private Long id;\n  private String payChannel;\n  private Integer status;\n}\n"
        ))
        _w(be / "src/main/java/com/acme/trade/dto/TradeOrderDetailVO.java", (
            "package com.acme.trade.dto;\nimport com.acme.trade.model.TradeOrder;\n"
            "public class TradeOrderDetailVO extends TradeOrder {\n  private String buyerNick;\n}\n"
        ))
        _w(be / "src/main/java/com/acme/trade/dto/TradeDeliveryReqVO.java", (
            "package com.acme.trade.dto;\n"
            "public class TradeDeliveryReqVO {\n  private Long orderId;\n  private String trackingNo;\n}\n"
        ))
        _w(be / "src/main/java/com/acme/trade/mapper/TradeOrderMapper.java", (
            "package com.acme.trade.mapper;\nimport com.acme.trade.model.TradeOrder;\n"
            "public interface TradeOrderMapper {\n  TradeOrder selectById(Long id);\n  int updateStatus(TradeOrder row);\n}\n"
        ))
        _w(be / "src/main/resources/mapper/TradeOrderMapper.xml", (
            "<mapper namespace=\"com.acme.trade.mapper.TradeOrderMapper\">\n"
            "  <resultMap id=\"BaseResultMap\" type=\"com.acme.trade.model.TradeOrder\">\n"
            "    <id column=\"id\" property=\"id\"/>\n"
            "    <result column=\"pay_channel\" property=\"payChannel\"/>\n"
            "    <result column=\"status\" property=\"status\"/>\n"
            "  </resultMap>\n"
            "  <select id=\"selectById\" resultMap=\"BaseResultMap\">SELECT * FROM trade_order WHERE id = #{id}</select>\n"
            "  <update id=\"updateStatus\">UPDATE trade_order SET status = #{status} WHERE id = #{id}</update>\n"
            "</mapper>\n"
        ))
        _w(be / "src/main/java/com/acme/trade/job/TradeTimeoutCloseJob.java", (
            "package com.acme.trade.job;\nimport com.acme.trade.mapper.TradeOrderMapper;\nimport com.acme.trade.model.TradeOrder;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.Component;\n"
            "@Component\npublic class TradeTimeoutCloseJob {\n  private TradeOrderMapper mapper;\n"
            "  @Scheduled(cron = \"0 * * * * ?\")\n  public void closeExpired() { mapper.updateStatus(new TradeOrder()); }\n}\n"
        ))
        _w(be / "src/main/java/com/acme/trade/controller/TradeOrderController.java", (
            "package com.acme.trade.controller;\nimport com.acme.trade.dto.TradeDeliveryReqVO;\nimport com.acme.trade.dto.TradeOrderDetailVO;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/trade/order\")\npublic class TradeOrderController {\n"
            "  @GetMapping(\"/get\")\n  public CommonResult<TradeOrderDetailVO> getDetail(Long id) { return null; }\n"
            "  @PostMapping(\"/deliver\")\n  public CommonResult<Boolean> deliver(@RequestBody TradeDeliveryReqVO req) { return null; }\n}\n"
        ))

        _w(fe / "package.json", '{"name": "trade-ui-admin", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(fe / "src/api/trade/order.ts", (
            "import request from '@/utils/request'\n"
            "export interface TradeOrderDetailVO { id: number; payChannel: string; buyerNick?: string }\n"
            "export const getTradeOrderDetail = (id: number) => request.get<TradeOrderDetailVO>({ url: '/trade/order/get?id=' + id })\n"
            "export const deliverTradeOrder = (data: any) => request.post({ url: '/trade/order/deliver', data })\n"
        ))
        _w(fe / "src/views/trade/orderDetail.vue", (
            "<script setup lang=\"ts\">\nimport { ref } from 'vue'\n"
            "import { getTradeOrderDetail, deliverTradeOrder } from '@/api/trade/order'\n"
            "const order = ref<any>({})\nconst deliveryForm = ref({ orderId: 1, trackingNo: '' })\n"
            "async function load(id: number) { order.value = await getTradeOrderDetail(id); console.log(order.value.payChannel) }\n"
            "async function submit() { await deliverTradeOrder(deliveryForm.value) }\n</script>\n"
            "<template><div>{{ order.payChannel }}<el-input v-model=\"deliveryForm.trackingNo\"/></div></template>\n"
        ))
        for r_dir in (be, fe):
            git(r_dir, "init", "-q")
            git(r_dir, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(r_dir, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")

        # 1. Bidirectional zero-flag discovery pairs trade-server <-> trade-ui-admin and ignores unrelated blog-ui
        sib_from_be = _discover_candidate_siblings(be)
        sib_from_fe = _discover_candidate_siblings(fe)
        self.assertEqual(list(sib_from_be.keys()), ["admin"])
        self.assertEqual(list(sib_from_fe.keys()), ["backend"])

        # 2. Default bare call is strictly root-only (`sf == {}`); explicit `--discover-peers` or `--peer` penetrates across HTTP to trade_order table and @Scheduled TradeTimeoutCloseJob!
        ns_fe_bare = argparse.Namespace(root=str(fe), graph_dir="docs/cotouch", repo=[], peer=[], discover_peers=False)
        _, _, _, sf_bare = _ctx(ns_fe_bare, required=False)
        self.assertEqual(sf_bare, {}, "Bare call must default to strict root-only scope")

        ns_fe = argparse.Namespace(root=str(fe), graph_dir="docs/cotouch", repo=[], peer=[], discover_peers=True)
        rf, gf, pf, sf = _ctx(ns_fe, required=False)
        cg_fe = _get_code_graph(rf, gf, pf, sf, refresh=True)
        br_fe = build_brief(rf, pf, gf, sf, ["src/views/trade/orderDetail.vue"], cg_fe)
        fe_tables = [w["tables"][0] for w in br_fe["tableWriteChannels"] if w.get("tables")]
        self.assertIn("trade_order", fe_tables)
        self.assertTrue(any("TradeTimeoutCloseJob" in x["entity"] for x in br_fe["mustCheckTouchpoints"]))

        # 3. 6-layer field query traces TradeOrder.payChannel from Entity/XML through API Endpoint to Vue UI binding
        ns_be = argparse.Namespace(root=str(be), graph_dir="docs/cotouch", repo=[], peer=[str(fe)])
        rb, gb, pb, sb = _ctx(ns_be, required=False)
        cg_be = _get_code_graph(rb, gb, pb, sb, refresh=True)
        fq = run_field_query(gb, pb, "TradeOrder.payChannel", cg_be)
        self.assertEqual(len(fq["apiEndpoints"]), 1)
        self.assertEqual(fq["apiEndpoints"][0]["endpoint"], "GET /trade/order/get")
        self.assertIn("admin:views/trade/orderDetail.vue", [x["file"] for x in fq["frontendUiBindings"]])

        # 4. Cross-repo DTO field rename breaks untouched Vue view -> HIGH FRONTEND_DTO_FIELD_UNSYNCED; synced dual-repo diff -> 0 false alarms
        to_fp = be / "src/main/java/com/acme/trade/model/TradeOrder.java"
        xml_fp = be / "src/main/resources/mapper/TradeOrderMapper.xml"
        orig_to, orig_xml = to_fp.read_text(encoding="utf-8"), xml_fp.read_text(encoding="utf-8")
        _w(to_fp, orig_to.replace("payChannel", "paymentMethod"))
        _w(xml_fp, orig_xml.replace('property="payChannel"', 'property="paymentMethod"'))
        cd_break = run_check_diff(rb, pb, gb, _get_code_graph(rb, gb, pb, sb, refresh=True))
        self.assertFalse(cd_break["ok"])
        high_codes = [f["code"] for f in cd_break["findings"] if f["severity"] == "HIGH"]
        self.assertIn("FRONTEND_DTO_FIELD_UNSYNCED", high_codes)

        fe_api_fp = fe / "src/api/trade/order.ts"
        fe_vue_fp = fe / "src/views/trade/orderDetail.vue"
        _w(fe_api_fp, fe_api_fp.read_text(encoding="utf-8").replace("payChannel", "paymentMethod"))
        _w(fe_vue_fp, fe_vue_fp.read_text(encoding="utf-8").replace("payChannel", "paymentMethod"))
        cd_synced = run_check_diff(rb, pb, gb, _get_code_graph(rb, gb, pb, sb, refresh=True))
        self.assertTrue(cd_synced["ok"], cd_synced["findings"])

        # 5. 5-lane focused HTML export produces swimlane payload
        html_out = ws / "lens.html"
        ex_res = export_html(gb, pb, html_out, code_graph=cg_be, root=rb, focus_targets=["TradeOrderController#getDetail"])
        self.assertEqual(ex_res["mode"], "zero-doc-code-graph")
        self.assertIn("① FRONTEND UI & STORE", html_out.read_text(encoding="utf-8"))

    def test_v310_gateway_rewrites_go_groups_grpc_snapshots_audit_trace_and_mesh(self):
        import argparse
        import io
        from cotouch.audit import build_route_map, run_api_impact, run_mesh_impact, run_mesh_status, run_mesh_sync, run_shape_check, run_trace
        from cotouch.cli import _ctx
        from cotouch.mcp_server import serve_stdio

        ws = Path(self._tmp.name) / "v310_mesh_ws"
        gw = ws / "acme-gateway"
        svc = ws / "acme-order-svc"
        go_svc = ws / "acme-billing-go"
        fe = ws / "acme-order-web"

        # 1. Gateway repo: Spring Cloud Gateway YAML (StripPrefix=2) + Nginx conf
        _w(gw / "src/main/resources/application.yml", (
            "spring:\n"
            "  cloud:\n"
            "    gateway:\n"
            "      routes:\n"
            "        - id: order-service\n"
            "          uri: lb://acme-order-svc\n"
            "          predicates:\n"
            "            - Path=/gateway/order-svc/**\n"
            "          filters:\n"
            "            - StripPrefix=2\n"
        ))
        _w(gw / "nginx/nginx.conf", (
            "location /edge/billing/ {\n"
            "    proxy_pass http://billing-go/api/v1/;\n"
            "}\n"
        ))

        # 2. Java Backend Microservice repo (Spring MVC + MyBatis + @Scheduled bypass + gRPC server + Actuator/OpenAPI snapshots)
        _w(svc / "pom.xml", "<project><artifactId>acme-order-svc</artifactId></project>\n")
        _w(svc / "db/migration/V1__order.sql", "CREATE TABLE trade_order (id BIGINT, order_no VARCHAR(64), pay_channel INT, total_fee BIGINT);\n")
        _w(svc / "src/main/java/com/acme/order/vo/OrderDetailRespVO.java", (
            "package com.acme.order.vo;\n"
            "public class OrderDetailRespVO {\n"
            "  private Long id;\n"
            "  private String orderNo;\n"
            "  private Integer payChannel;\n"
            "  private Long totalFee;\n"
            "}\n"
        ))
        _w(svc / "src/main/java/com/acme/order/mapper/OrderMapper.java", (
            "package com.acme.order.mapper;\n"
            "public interface OrderMapper { int updateStatus(Long id, Integer status); }\n"
        ))
        _w(svc / "src/main/resources/mapper/OrderMapper.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mapper namespace="com.acme.order.mapper.OrderMapper">\n'
            '  <update id="updateStatus">UPDATE trade_order SET pay_channel = #{status} WHERE id = #{id}</update>\n'
            '</mapper>\n'
        ))
        _w(svc / "src/main/java/com/acme/order/service/OrderService.java", (
            "package com.acme.order.service;\n"
            "import com.acme.order.mapper.OrderMapper;\n"
            "import com.acme.order.vo.OrderDetailRespVO;\n"
            "@Service\n"
            "public class OrderService {\n"
            "  private final OrderMapper orderMapper;\n"
            "  public OrderDetailRespVO getOrder(Long id) { return new OrderDetailRespVO(); }\n"
            "  public void closeOrder(Long id) { orderMapper.updateStatus(id, 4); }\n"
            "}\n"
        ))
        _w(svc / "src/main/java/com/acme/order/job/OrderExpireJob.java", (
            "package com.acme.order.job;\n"
            "import com.acme.order.mapper.OrderMapper;\n"
            "public class OrderExpireJob {\n"
            "  private final OrderMapper orderMapper;\n"
            "  @Scheduled(cron = \"0 */5 * * * ?\")\n"
            "  public void run() { orderMapper.updateStatus(0L, 5); }\n"
            "}\n"
        ))
        _w(svc / "src/main/java/com/acme/order/controller/OrderController.java", (
            "package com.acme.order.controller;\n"
            "import com.acme.order.service.OrderService;\n"
            "import com.acme.order.vo.OrderDetailRespVO;\n"
            "@RestController\n"
            "@RequestMapping(\"/v2/orders\")\n"
            "public class OrderController {\n"
            "  private final OrderService orderService;\n"
            "  @GetMapping(\"/detail\")\n"
            "  @PreAuthorize(\"hasAuthority('order:detail:read')\")\n"
            "  public CommonResult<OrderDetailRespVO> getDetail(Long id) { return CommonResult.success(orderService.getOrder(id)); }\n"
            "  @PostMapping(\"/close\")\n"
            "  public CommonResult<Boolean> closeOrder(Long id) { orderService.closeOrder(id); return CommonResult.success(true); }\n"
            "}\n"
        ))
        _w(svc / "proto/billing.proto", (
            'syntax = "proto3";\n'
            "package acme.billing.v1;\n"
            "service BillingService {\n"
            "  rpc CreateInvoice(CreateInvoiceReq) returns (CreateInvoiceResp);\n"
            "}\n"
            "message CreateInvoiceReq { string order_no = 1; int64 amount = 2; }\n"
        ))
        _w(svc / "src/main/java/com/acme/order/rpc/BillingRpcClient.java", (
            "package com.acme.order.rpc;\n"
            "public class BillingRpcClient {\n"
            "  private BillingServiceBlockingStub stub;\n"
            "  public void bill() { stub.createInvoice(null); }\n"
            "}\n"
        ))

        # External snapshots: Spring Actuator dynamic route + OpenAPI response schema
        oa_path = ws / "openapi.json"
        _w(oa_path, json.dumps({
            "openapi": "3.0.3",
            "paths": {
                "/v2/orders/dynamic-summary": {
                    "get": {
                        "operationId": "dynamicSummary",
                        "tags": ["OrderController"],
                        "responses": {
                            "200": {
                                "content": {
                                    "application/json": {
                                        "schema": {"$ref": "#/components/schemas/SummaryDTO"}
                                    }
                                }
                            }
                        }
                    }
                }
            },
            "components": {
                "schemas": {
                    "SummaryDTO": {
                        "type": "object",
                        "properties": {
                            "orderNo": {"type": "string"},
                            "totalFee": {"type": "integer"},
                            "paidCount": {"type": "integer"}
                        }
                    }
                }
            }
        }))
        act_path = ws / "actuator-mappings.json"
        _w(act_path, json.dumps({
            "contexts": {
                "app": {
                    "mappings": {
                        "dispatcherServlets": {
                            "dispatcherServlet": [
                                {
                                    "details": {
                                        "handlerMethod": {"className": "com.acme.order.controller.OrderController", "name": "actuatorHealthOrder"},
                                        "requestMappingConditions": {"patterns": ["/v2/orders/runtime-export"], "methods": ["POST"]},
                                    }
                                }
                            ]
                        }
                    }
                }
            }
        }))

        # 3. Go Backend Microservice with Fiber/Gin nested router groups (#686) + gRPC server
        _w(go_svc / "go.mod", "module acme/billing\n")
        _w(go_svc / "internal/http/router.go", (
            "package http\n"
            "func RegisterRoutes(app *fiber.App, h *InvoiceHandler) {\n"
            '  api := app.Group("/api/v1")\n'
            '  admin := api.Group("/admin")\n'
            '  admin.Post("/invoices", h.CreateInvoice)\n'
            '  admin.Get("/invoices/:id", h.GetInvoice)\n'
            "}\n"
            "func StartGrpc(s *grpc.Server, srv *BillingServer) {\n"
            "  pb.RegisterBillingServiceServer(s, srv)\n"
            "}\n"
        ))

        # 4. Frontend Vue 3 repo with Vite proxy rewrite, TS interface drift, receiver-scoped UI drift & 404 orphan call
        _w(fe / "package.json", '{"name":"acme-order-web","dependencies":{"vue":"^3.4.0"}}\n')
        _w(fe / "vite.config.ts", (
            "export default {\n"
            "  server: {\n"
            "    proxy: {\n"
            "      '/dev-api': {\n"
            "        target: 'http://localhost:8080',\n"
            "        rewrite: (path) => path.replace(/^\\/dev-api/, '')\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}\n"
        ))
        _w(fe / "src/api/order.ts", (
            "export interface OrderDetailRespVO {\n"
            "  id: number;\n"
            "  orderNo: string;\n"
            "  payChannel: number;\n"
            "  legacyPayCode: string;\n"
            "}\n"
            "export const fetchOrderDetail = (id: number) => request.get<OrderDetailRespVO>({ url: '/dev-api/gateway/order-svc/v2/orders/detail', params: { id } })\n"
            "export const closeTradeOrder = (id: number) => request.post({ url: '/dev-api/gateway/order-svc/v2/orders/close', data: { id } })\n"
            "export const fetchDynamicSummary = () => request.get({ url: '/v2/orders/dynamic-summary' })\n"
            "export const callDeletedEndpoint = () => request.post({ url: '/dev-api/gateway/order-svc/v2/orders/obsolete-cancel' })\n"
            "export const createBillingInvoice = (data: any) => request.post({ url: '/edge/billing/admin/invoices', data })\n"
        ))
        _w(fe / "src/views/order/OrderDetail.vue", (
            "<template>\n"
            "  <div>\n"
            "    <span>{{ order.orderNo }}</span>\n"
            "    <span>{{ order.payChannel }}</span>\n"
            "    <span>{{ order.totalFee }}</span>\n"
            "    <span>{{ order.ghostTaxRate }}</span>\n"
            "    <span>{{ listQuery.pageNum }}</span>\n"
            "  </div>\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import { fetchOrderDetail, closeTradeOrder } from '@/api/order'\n"
            "</script>\n"
        ))

        # Verify A: Chained Vite + Spring Cloud Gateway rewrite + OpenAPI + Actuator snapshots on single scan with peers
        ns = argparse.Namespace(
            root=str(svc),
            graph_dir="docs/cotouch",
            repo=[],
            peer=[str(gw), str(fe)],
            openapi=[str(oa_path)],
            actuator=[str(act_path)],
        )
        r_p, _, prof, sib = _ctx(ns, required=False)
        inv = scan(r_p, prof, sib, use_cache=False)
        self.assertGreaterEqual(len(inv["gatewayRewrites"]), 2)
        ep_keys = {(e["method"], e["path"]) for e in inv["endpoints"]}
        self.assertIn(("GET", "/v2/orders/dynamic-summary"), ep_keys)
        self.assertIn(("POST", "/v2/orders/runtime-export"), ep_keys)

        # Verify B: route-map catches rewritten route + 404 orphan frontend call with fuzzy suggestion
        rmap = build_route_map(inv)
        self.assertGreaterEqual(rmap["summary"]["rewrittenMatches"], 2)
        detail_row = next(r for r in rmap["routes"] if r["path"] == "/v2/orders/detail")
        self.assertEqual(detail_row["status"], "MATCHED_REWRITTEN")
        self.assertTrue(any("OrderDetail.vue" in u for u in detail_row["frontendUiConsumers"]))
        self.assertTrue(any("/obsolete-cancel" in o["rawUrl"] for o in rmap["orphanFrontendCalls"]))

        # Verify C: Day-1 shape-check defaults to high-signal TS interface mismatches (`legacyPayCode`) without heuristic Vue noise,
        # and opts into receiver-scoped UI mismatches (`ghostTaxRate`) via `include_ui_heuristics=True` without false-alarming on `listQuery.pageNum`
        sc = run_shape_check(inv)
        self.assertIs(sc["summary"]["uiHeuristicsIncluded"], False)
        mm_fields = {(m["code"], m["missingField"]) for m in sc["mismatches"]}
        self.assertIn(("TS_INTERFACE_FIELD_MISMATCH", "legacyPayCode"), mm_fields)
        self.assertNotIn(("UI_TEMPLATE_FIELD_MISMATCH", "ghostTaxRate"), mm_fields)
        sc_ui = run_shape_check(inv, include_ui_heuristics=True)
        self.assertIs(sc_ui["summary"]["uiHeuristicsIncluded"], True)
        mm_ui_fields = {(m["code"], m["missingField"]) for m in sc_ui["mismatches"]}
        self.assertIn(("TS_INTERFACE_FIELD_MISMATCH", "legacyPayCode"), mm_ui_fields)
        self.assertIn(("UI_TEMPLATE_FIELD_MISMATCH", "ghostTaxRate"), mm_ui_fields)
        self.assertFalse(any(m["missingField"] == "pageNum" for m in sc_ui["mismatches"]))

        # Verify D: api-impact produces HIGH risk dossier with frontend UI + bypass job + shape mismatch
        imp = run_api_impact(inv, "POST /v2/orders/close")
        self.assertTrue(imp["found"])
        self.assertEqual(imp["riskLevel"], "HIGH")
        self.assertTrue(any("OrderExpireJob" in b for b in imp["matchedEndpoints"][0]["bypassWriters"]))

        # Verify E: trace finds shortest cross-stack path from frontend Vue file through gateway rewrite -> DB table & @Scheduled OrderExpireJob
        tr = run_trace(inv, "OrderDetail.vue", "OrderExpireJob", root=r_p)
        self.assertTrue(tr["found"], tr["markdown"])
        self.assertLessEqual(tr["paths"][0]["hops"], 7)
        path_rels = [e["relation"] for e in tr["paths"][0]["edges"]]
        self.assertIn("CALLS_HTTP", path_rels)
        self.assertTrue("CALLS_REPO_WRITE" in path_rels or "WRITES_TABLE" in path_rels)
        tr_db = run_trace(inv, "OrderDetail.vue", "trade_order", root=r_p)
        self.assertTrue(tr_db["found"], tr_db["markdown"])
        self.assertIn("WRITES_TABLE", [e["relation"] for e in tr_db["paths"][0]["edges"]])

        # Verify F: Multi-repo Contract Mesh across 4 repos (gateway + Java svc + Go Fiber svc + Vue frontend)
        reg_file = ws / "cluster-registry.json"
        mesh_res = run_mesh_sync(
            ws,
            [f"gw={gw}", f"order={svc}", f"billing={go_svc}", f"web={fe}"],
            out_path=reg_file,
        )
        self.assertTrue(mesh_res["ok"])
        self.assertEqual(mesh_res["summary"]["memberRepos"], 4)
        # Nginx rewrite `/edge/billing/admin/invoices` -> `/api/v1/admin/invoices` bridges Vue frontend directly to Go Fiber nested Group() route!
        go_links = [h for h in mesh_res["crossRepoHttpLinks"] if h["toRepo"] == "billing"]
        self.assertTrue(any(h["toEndpoint"] == "POST /api/v1/admin/invoices" for h in go_links), mesh_res["crossRepoHttpLinks"])
        # gRPC .proto stitches Java BillingRpcClient -> Go RegisterBillingServiceServer!
        self.assertTrue(any(g["service"] == "BillingService" and g["clientRepo"] == "order" and g["serverRepo"] == "billing" for g in mesh_res["crossRepoGrpcLinks"]))
        st = run_mesh_status(reg_file)
        self.assertTrue(st["ok"])
        self.assertEqual(st["staleMembers"], 0)
        mi = run_mesh_impact(reg_file, "BillingService")
        self.assertEqual(set(mi["impactedRepos"]), {"billing", "order"})

        # Verify G: 8-tool MCP stdio server serves new route_map, shape_check, api_impact & trace tools
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "cotouch_route_map", "arguments": {"root": str(svc), "peers": [str(gw), str(fe)]}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cotouch_shape_check", "arguments": {"root": str(svc), "peers": [str(gw), str(fe)]}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "cotouch_trace", "arguments": {"root": str(svc), "peers": [str(gw), str(fe)], "source": "OrderDetail.vue", "target": "trade_order"}}},
        ]
        in_buf = io.BytesIO(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"))
        out_buf = io.BytesIO()
        self.assertEqual(serve_stdio(default_root=str(svc), in_stream=in_buf, out_stream=out_buf), 0)
        resps = [json.loads(ln) for ln in out_buf.getvalue().decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(resps[0]["result"]["tools"]), 10)
        self.assertIn("/v2/orders/detail", resps[1]["result"]["content"][0]["text"])
        self.assertIn("legacyPayCode", resps[2]["result"]["content"][0]["text"])
        self.assertIn("trade_order", resps[3]["result"]["content"][0]["text"])

    def test_v311_mcp_2025_11_25_instructions_annotations_output_schema_and_structured_content(self) -> None:
        from cotouch import __version__
        from cotouch.mcp_server import handle_mcp_request

        # 1. Verify initialize returns MCP 2025-11-25 serverInfo.title + zero-setup instructions
        init_resp = handle_mcp_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        })
        self.assertIsNotNone(init_resp)
        init_res = init_resp["result"]
        self.assertEqual(init_res["protocolVersion"], "2025-11-25")
        self.assertEqual(init_res["serverInfo"]["name"], "cotouch")
        self.assertEqual(init_res["serverInfo"]["version"], __version__)
        self.assertTrue(init_res["serverInfo"].get("title"))
        instr = init_res.get("instructions") or ""
        self.assertIn("read-only", instr.lower())
        self.assertIn("docs/cotouch/", instr)
        self.assertIn("cotouch_verify", instr)

        # 2. Verify every tool advertises title, read-only annotations, full parameter descriptions, and object outputSchema
        list_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = list_resp["result"]["tools"]
        self.assertEqual(len(tools), 10)
        tool_by_name = {t["name"]: t for t in tools}
        for name, tool in tool_by_name.items():
            self.assertIn(name, instr, f"Tool {name} missing from server instructions")
            self.assertTrue(tool.get("title"), f"{name} missing title")
            self.assertTrue(tool.get("description"), f"{name} missing description")
            ann = tool.get("annotations") or {}
            self.assertTrue(ann.get("title"), f"{name} missing annotations.title")
            self.assertIs(ann.get("readOnlyHint"), True, f"{name} readOnlyHint must be True")
            self.assertIs(ann.get("destructiveHint"), False, f"{name} destructiveHint must be False")
            self.assertIs(ann.get("idempotentHint"), True, f"{name} idempotentHint must be True")
            self.assertIs(ann.get("openWorldHint"), False, f"{name} openWorldHint must be False")
            in_schema = tool.get("inputSchema") or {}
            self.assertEqual(in_schema.get("type"), "object")
            for pname, pspec in (in_schema.get("properties") or {}).items():
                self.assertTrue(pspec.get("description"), f"{name}.inputSchema.{pname} missing description")
            out_schema = tool.get("outputSchema") or {}
            self.assertEqual(out_schema.get("type"), "object", f"{name} outputSchema must be object")
            self.assertTrue(out_schema.get("required"), f"{name} outputSchema missing required fields")
            self.assertTrue(out_schema.get("properties"), f"{name} outputSchema missing properties")

        def _assert_conforms(tool_name: str, payload: dict[str, object]) -> None:
            schema = tool_by_name[tool_name]["outputSchema"]
            props = schema["properties"]
            type_map = {
                "boolean": bool,
                "integer": int,
                "string": str,
                "array": list,
                "object": dict,
            }
            for req_key in schema["required"]:
                self.assertIn(req_key, payload, f"{tool_name} structuredContent missing required key '{req_key}'")
                expected_t = props[req_key].get("type")
                if expected_t in type_map:
                    val = payload[req_key]
                    if expected_t == "integer":
                        self.assertTrue(isinstance(val, int) and not isinstance(val, bool), f"{tool_name}.{req_key} expected integer, got {type(val)}")
                    else:
                        self.assertIsInstance(val, type_map[expected_t], f"{tool_name}.{req_key} expected {expected_t}, got {type(val)}")
                if "enum" in props[req_key]:
                    self.assertIn(payload[req_key], props[req_key]["enum"], f"{tool_name}.{req_key}={payload[req_key]} not in {props[req_key]['enum']}")
            # Ensure strictly JSON-serializable
            json.dumps(payload, ensure_ascii=False)

        # 3. Exercise all 10 tools (including empty/not-found paths) against synthetic demo-shop & a bare repo
        repo_root = ENGINE.parent
        demo_root = str(repo_root / "examples/demo-shop")
        bare_root = Path(self._tmp.name) / "bare_mcp_repo"
        _w(bare_root / "src/app.py", "def hello():\n    return 'ok'\n")

        cases = [
            ("cotouch_brief", {"root": demo_root, "targets": ["OrderService"]}),
            ("cotouch_brief", {"root": str(bare_root)}),
            ("cotouch_locate", {"root": demo_root, "query": "cancel order timeout"}),
            ("cotouch_locate", {"root": str(bare_root), "query": "nonexistent_symbol_zzz"}),
            ("cotouch_search", {"root": demo_root, "query": "OrderService", "expandBridges": True}),
            ("cotouch_search", {"root": str(bare_root), "terms": ["hello"], "kinds": ["code"]}),
            ("cotouch_route_map", {"root": demo_root}),
            ("cotouch_route_map", {"root": demo_root, "filter": "nonexistent_zzz"}),
            ("cotouch_shape_check", {"root": demo_root}),
            ("cotouch_api_impact", {"root": demo_root, "target": "OrderController"}),
            ("cotouch_api_impact", {"root": demo_root, "target": "/does/not/exist"}),
            ("cotouch_trace", {"root": demo_root, "source": "OrderController", "target": "orders", "maxDepth": 99}),
            ("cotouch_trace", {"root": demo_root, "source": "no_such_a", "target": "no_such_b"}),
            ("cotouch_writers", {"root": demo_root, "target": "orders"}),
            ("cotouch_writers", {"root": demo_root, "target": "ghost_table_xyz"}),
            ("cotouch_check_diff", {"root": str(bare_root)}),
            ("cotouch_verify", {"root": demo_root}),
        ]
        for idx, (tname, targs) in enumerate(cases, start=10):
            resp = handle_mcp_request({
                "jsonrpc": "2.0",
                "id": idx,
                "method": "tools/call",
                "params": {"name": tname, "arguments": targs},
            })
            res = resp["result"]
            self.assertIs(res["isError"], False, f"{tname}({targs}) unexpectedly errored: {res}")
            self.assertTrue(res["content"] and res["content"][0]["type"] == "text")
            self.assertIn("structuredContent", res, f"{tname} missing structuredContent")
            _assert_conforms(tname, res["structuredContent"])

        # Verify specific normalized edge cases
        not_found_imp = handle_mcp_request({
            "jsonrpc": "2.0", "id": 90, "method": "tools/call",
            "params": {"name": "cotouch_api_impact", "arguments": {"root": demo_root, "target": "/does/not/exist"}},
        })["result"]["structuredContent"]
        self.assertIs(not_found_imp["found"], False)
        self.assertEqual(not_found_imp["riskLevel"], "NONE")

        # Verify cotouch_verify on bare repo without docs/cotouch returns helpful isError=True
        bare_verify = handle_mcp_request({
            "jsonrpc": "2.0", "id": 91, "method": "tools/call",
            "params": {"name": "cotouch_verify", "arguments": {"root": str(bare_root)}},
        })["result"]
        self.assertIs(bare_verify["isError"], True)
        self.assertIn("docs/cotouch/", bare_verify["content"][0]["text"])
        self.assertIn("cotouch_brief", bare_verify["content"][0]["text"])

        # Verify blank required arguments return isError=True
        for req_name, bad_args in (
            ("cotouch_locate", {"root": demo_root, "query": "   "}),
            ("cotouch_search", {"root": demo_root, "query": "", "terms": []}),
            ("cotouch_api_impact", {"root": demo_root, "target": "  "}),
            ("cotouch_trace", {"root": demo_root, "source": "a", "target": ""}),
            ("cotouch_writers", {"root": demo_root, "target": ""}),
        ):
            bad_res = handle_mcp_request({
                "jsonrpc": "2.0", "id": 92, "method": "tools/call",
                "params": {"name": req_name, "arguments": bad_args},
            })["result"]
            self.assertIs(bad_res["isError"], True)

    def test_v312_hybrid_audit_template_url_scoping_coverage_and_clean_shape_check(self):
        """Regression test for template-literal `{ url: `${BASE}/...` }` extraction, 2-level const folding,
        honest LOW_FE_EXTRACTION / LOW_FE_PERMISSION_COVERAGE warnings, repo/prefix scoping, and clean shape-check defaults."""
        import argparse
        from cotouch.audit import build_route_map, run_shape_check, scan_for_audit
        from cotouch.cli import _ctx
        from cotouch.mcp_server import handle_mcp_request

        ws = Path(self._tmp.name) / "hybrid_audit_ws"
        be = ws / "billing-be"
        web = ws / "billing-web"
        admin = ws / "billing-admin"

        _w(be / "pom.xml", "<project><artifactId>billing-be</artifactId></project>\n")
        _w(
            be / "src/main/java/com/acme/billing/InvoiceRespVO.java",
            "package com.acme.billing;\n"
            "public class InvoiceRespVO {\n"
            "  private Long id;\n"
            "  private String invoiceNo;\n"
            "  private String buyerTitle;\n"
            "  private Integer totalCents;\n"
            "}\n",
        )
        _w(
            be / "src/main/java/com/acme/billing/InvoiceController.java",
            "package com.acme.billing;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "import org.springframework.security.access.prepost.PreAuthorize;\n"
            "@RestController\n"
            "@RequestMapping(\"/billing/invoice\")\n"
            "public class InvoiceController {\n"
            "  @PreAuthorize(\"hasAuthority('biz:invoice:query')\")\n"
            "  @GetMapping(\"/page\")\n"
            "  public InvoiceRespVO page() { return null; }\n"
            "  @PreAuthorize(\"hasAuthority('biz:invoice:detail')\")\n"
            "  @GetMapping(\"/{id}/detail\")\n"
            "  public InvoiceRespVO detail(@PathVariable Long id) { return null; }\n"
            "  @PreAuthorize(\"hasAuthority('biz:invoice:create')\")\n"
            "  @PostMapping(\"/create\")\n"
            "  public InvoiceRespVO create() { return null; }\n"
            "  @PreAuthorize(\"hasAuthority('biz:invoice:approve')\")\n"
            "  @PostMapping(\"/approve\")\n"
            "  public void approve() {}\n"
            "  @PreAuthorize(\"hasAuthority('biz:invoice:void')\")\n"
            "  @PostMapping(\"/void\")\n"
            "  public void voidInvoice() {}\n"
            "}\n",
        )

        # Active web repo: uses 2-level const chaining + `{ url: `${BASE}/...` }` + nested `data: { url, method }`
        # plus 3 custom factory modules to exercise honest LOW_FE_EXTRACTION telemetry, plus a ViewModel/v-for Vue file.
        _w(web / "package.json", '{"name": "billing-web", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(
            web / "src/api/invoice.ts",
            "import { request } from '@/utils/request'\n"
            "const API_ROOT = '/billing'\n"
            "const BASE = `${API_ROOT}/invoice`\n"
            "export interface InvoicePageQuery {\n"
            "  invoiceNo?: string\n"
            "  buyerTitle?: string\n"
            "  totalCentsMin?: number\n"
            "  totalCentsMax?: number\n"
            "}\n"
            "export interface InvoiceAuditLogVO {\n"
            "  invoiceNo: string\n"
            "  buyerTitle: string\n"
            "  auditActorName: string\n"
            "  auditRemarkText: string\n"
            "}\n"
            "export interface InvoiceDraft {\n"
            "  invoiceNo: string\n"
            "  buyerTitle: string\n"
            "  draftNoteOnly: string\n"
            "}\n"
            "export interface InvoiceItemVO {\n"
            "  invoiceNo: string\n"
            "  buyerTitle: string\n"
            "  totalCents: number\n"
            "  obsoleteTaxTag: string\n"
            "}\n"
            "export const getInvoicePage = (params: InvoicePageQuery) =>\n"
            "  request<InvoiceItemVO>({\n"
            "    url: `${BASE}/page`,\n"
            "    method: 'get',\n"
            "    data: { url: '/nested/ignored', method: 'delete' },\n"
            "    params,\n"
            "  })\n"
            "export const getInvoiceDetail = (id: number) =>\n"
            "  request<InvoiceItemVO>({ url: `${BASE}/${id}/detail`, method: 'get' })\n"
            "export const createInvoicePositional = (cmd: InvoiceDraft) =>\n"
            "  request.post<InvoiceItemVO>(`${BASE}/create`, cmd)\n"
            "export const voidInvoiceTernary = (flag: boolean, cfg: any, fallback: any) =>\n"
            "  request({ params: flag ? cfg.url : fallback, url: `${BASE}/void`, data: { method: 'delete' } })\n"
            "export const callDeletedExport = () =>\n"
            "  request({ url: `${BASE}/deleted-export`, method: 'post' })\n",
        )
        # Pure data-mapper helper under src/api/ must NOT inflate frontendApiFilesScanned
        _w(
            web / "src/api/invoiceMapper.ts",
            "export const mapInvoiceRow = (row: any) => ({ ...row, displayTitle: row.buyerTitle })\n",
        )
        # Standalone concatenated const file (no single-literal const) + HTTP client wrapper file (must not inflate API module count)
        _w(
            web / "src/api/concat.ts",
            "import axios from 'axios'\n"
            "const CONCAT_BASE = '/billing' + '/invoice'\n"
            "export const pageViaConcat = (params: any) => axios.get(`${CONCAT_BASE}/page`, { params })\n",
        )
        _w(
            web / "src/utils/request.ts",
            "export function request<T>(config: any): Promise<T> { return fetch(config.url) as any }\n",
        )
        _w(
            web / "src/views/InvoiceDetail.vue",
            "<template>\n"
            "  <div>{{ invoice.invoiceNo }} {{ invoice.buyerTitle }} {{ invoice.totalCents }} {{ invoice.ghostSummaryLabel }}</div>\n"
            "  <div v-for=\"d in invoice.items\" :key=\"d.id\">{{ d.invoiceNo }} {{ d.buyerTitle }} {{ d.nestedMemo }} {{ d.nestedStamp }}</div>\n"
            "</template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getInvoiceDetail } from '@/api/invoice'\n"
            "const invoice = await getInvoiceDetail(1)\n"
            "userStore.fetch(invoice.id)\n"
            "</script>\n",
        )
        for mod_nm in ("alpha", "beta", "gamma"):
            _w(
                web / f"src/api/{mod_nm}.ts",
                f"import {{ createWorkflowRouteApi }} from '@/utils/factory'\n"
                f"export const {mod_nm}Api = createWorkflowRouteApi('/billing/{mod_nm}')\n",
            )
        # Pure type/barrel files should NOT deflate the API module coverage denominator
        _w(web / "src/api/types.ts", "export interface SharedMeta { traceId: string }\n")
        _w(web / "src/api/index.ts", "export * from './invoice'\n")

        # Noisy admin repo with unmonitored scaffold directory (`api/scaffold/crm.ts`) and prefix-boundary trap (`api/core-legacy/old.ts`)
        _w(admin / "package.json", '{"name": "billing-admin", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(
            admin / "src/api/scaffold/crm.ts",
            "import { request } from '@/utils/request'\n"
            "export const listCrm = () => request({ url: '/crm/legacy/list', method: 'get' })\n",
        )
        _w(
            admin / "src/api/core-legacy/old.ts",
            "import { request } from '@/utils/request'\n"
            "export const legacyCall = () => request({ url: '/legacy/core/old', method: 'get' })\n",
        )
        _w(
            admin / "src/api/core/audit.ts",
            "import { request } from '@/utils/request'\n"
            "export const approveInv = () => request({ url: '/billing/invoice/approve', method: 'post' })\n",
        )

        ns = argparse.Namespace(
            root=str(be),
            graph_dir="docs/cotouch",
            repo=[f"web={web}", f"admin={admin}"],
            peer=[],
            openapi=[],
            actuator=[],
        )
        r_p, _, prof, sib = _ctx(ns, required=False)
        # Configure narrow monitoredPrefixes WITHOUT trailing slash to verify path-segment boundary (`src/api/core` != `src/api/core-legacy`)
        prof["siblingRepos"]["admin"]["monitoredPrefixes"] = ["src/api/core"]
        sib["admin"]["monitoredPrefixes"] = ["src/api/core"]

        inv = scan(r_p, prof, sib, use_cache=True)

        # 1. Verify `{ url: `${BASE}/...` }`, positional `${BASE}/create` with 2nd arg, ternary `.url :` safety,
        # nested `data: { method: 'delete' }` isolation, and concatenated const `'/billing' + '/invoice'`
        rmap = build_route_map(inv, max_rows=0)
        by_ep = {(r["method"], r["path"]): r for r in rmap["routes"]}
        self.assertIn(("GET", "/billing/invoice/page"), by_ep)
        self.assertEqual(by_ep[("GET", "/billing/invoice/page")]["status"], "MATCHED")
        page_client_files = {c["file"] for c in by_ep[("GET", "/billing/invoice/page")]["frontendClients"]}
        self.assertIn("web:api/invoice.ts", page_client_files)
        self.assertIn("web:api/concat.ts", page_client_files)
        self.assertIn(("GET", "/billing/invoice/{id}/detail"), by_ep)
        self.assertEqual(by_ep[("GET", "/billing/invoice/{id}/detail")]["status"], "MATCHED")
        # Positional template literal with 2nd arg (`request.post(`${BASE}/create`, payload)`) must match POST /billing/invoice/create!
        self.assertEqual(by_ep[("POST", "/billing/invoice/create")]["status"], "MATCHED")
        # Preceding ternary `flag ? cfg.url : fallback` & nested `data: { method: 'delete' }` must NOT corrupt URL or verb!
        self.assertEqual(by_ep[("POST", "/billing/invoice/void")]["status"], "MATCHED")
        from cotouch.contracts import extract_ts_http_calls_with_stats
        inv_calls, _ = extract_ts_http_calls_with_stats((web / "src/api/invoice.ts").read_text(encoding="utf-8"), [])
        void_call = next(c for c in inv_calls if c["raw"] == "/billing/invoice/void")
        self.assertEqual(void_call["verb"], "ANY", "nested data.method='delete' must not leak as HTTP verb")
        create_call = next(c for c in inv_calls if c["raw"] == "/billing/invoice/create")
        self.assertEqual(create_call["verb"], "POST")
        # Deleted endpoint is caught as orphan; both `api/scaffold/crm.ts` AND `api/core-legacy/old.ts` are excluded by monitoredPrefixes!
        orphan_urls = {o["rawUrl"] for o in rmap["orphanFrontendCalls"]}
        self.assertIn("/billing/invoice/deleted-export", orphan_urls)
        self.assertNotIn("/crm/legacy/list", orphan_urls)
        self.assertNotIn("/legacy/core/old", orphan_urls)
        self.assertEqual(rmap["summary"]["truncatedRoutes"], 0)
        self.assertGreaterEqual(rmap["coverage"]["excludedByScope"], 2)
        # Utility wrapper `utils/request.ts`, pure data-mapper `api/invoiceMapper.ts`, & `.vue` `userStore.fetch()` must NOT appear in unparsed API modules!
        self.assertFalse(any(
            "utils/request.ts" in f or "InvoiceDetail.vue" in f or "invoiceMapper.ts" in f
            for f in rmap["coverage"]["unparsedApiFileSamples"]
        ))
        # Honest LOW_FE_EXTRACTION warning fired due to the 3 custom factory modules (3/6 extracted, 3 factory calls)
        self.assertEqual(rmap["coverage"]["customApiFactoryCalls"], 3)
        self.assertTrue(any("LOW_FE_EXTRACTION" in w for w in rmap["coverage"]["warnings"]), rmap["coverage"])
        self.assertIn("LOW_FE_EXTRACTION", rmap["markdown"])

        # 2. Verify `--all-unmonitored` reveals excluded scaffold calls, while explicit `--exclude` filters them and scopes `backendPermissions`
        rmap_all = build_route_map(inv, max_rows=0, respect_monitored_prefixes=False)
        self.assertIn("/crm/legacy/list", {o["rawUrl"] for o in rmap_all["orphanFrontendCalls"]})
        self.assertIn("/legacy/core/old", {o["rawUrl"] for o in rmap_all["orphanFrontendCalls"]})
        rmap_ex = build_route_map(inv, max_rows=0, respect_monitored_prefixes=False, exclude_prefixes=["admin:api/scaffold/", "InvoiceController.java"])
        self.assertNotIn("/crm/legacy/list", {o["rawUrl"] for o in rmap_ex["orphanFrontendCalls"]})
        self.assertEqual(rmap_ex["backendPermissions"], [])

        # 3. Verify `scan_for_audit(..., only_repos=["web"])` skips admin WITHOUT clobbering the warm full-workspace cache,
        # and mistyped `--only-repo` alias emits `UNKNOWN_ONLY_REPO` warning!
        inv_web_only = scan_for_audit(r_p, prof, sib, use_cache=True, only_repos=["web"])
        rmap_web = build_route_map(inv_web_only, max_rows=0, only_repos=["web"])
        self.assertEqual(by_ep[("POST", "/billing/invoice/approve")]["status"], "MATCHED")
        by_ep_web = {(r["method"], r["path"]): r for r in rmap_web["routes"]}
        self.assertEqual(by_ep_web[("POST", "/billing/invoice/approve")]["status"], "UNREFERENCED")
        self.assertEqual(by_ep_web[("GET", "/billing/invoice/page")]["status"], "MATCHED")
        # Subsequent full scan MUST still hit warm full-workspace cache intact (including `admin`)
        inv_after = scan(r_p, prof, sib, use_cache=True)
        self.assertTrue(inv_after.get("cacheHit"), "scoped scan_for_audit must not clobber full-workspace cache")
        self.assertIn("admin", inv_after["siblings"])
        # Mistyped `--only-repo` alias triggers explicit UNKNOWN_ONLY_REPO warning instead of silent empty result
        rmap_typo = build_route_map(inv_web_only, max_rows=0, only_repos=["frontend"])
        self.assertTrue(any("UNKNOWN_ONLY_REPO" in w for w in rmap_typo["coverage"]["warnings"]), rmap_typo["coverage"])

        # 4. Verify shape-check defaults (TS interface only, no UI heuristic noise), LOW_FE_PERMISSION_COVERAGE & backendPermissions,
        # and opt-in UI heuristics skipping 1-character `v-for="d in ..."` nested loop receiver even when `d` shares >= 2 DTO fields!
        sc_default = run_shape_check(inv, max_mismatches=0)
        self.assertIs(sc_default["summary"]["uiHeuristicsIncluded"], False)
        mm_def = {(m["code"], m["missingField"]) for m in sc_default["mismatches"]}
        self.assertIn(("TS_INTERFACE_FIELD_MISMATCH", "obsoleteTaxTag"), mm_def)
        # Request query type (`InvoicePageQuery`), non-suffix param (`InvoiceDraft`), and unbound sibling VO (`InvoiceAuditLogVO`) must NOT produce false-positive HIGH mismatches!
        self.assertNotIn(("TS_INTERFACE_FIELD_MISMATCH", "totalCentsMin"), mm_def)
        self.assertNotIn(("TS_INTERFACE_FIELD_MISMATCH", "totalCentsMax"), mm_def)
        self.assertNotIn(("TS_INTERFACE_FIELD_MISMATCH", "draftNoteOnly"), mm_def)
        self.assertNotIn(("TS_INTERFACE_FIELD_MISMATCH", "auditActorName"), mm_def)
        self.assertNotIn(("UI_TEMPLATE_FIELD_MISMATCH", "ghostSummaryLabel"), mm_def)
        self.assertEqual(len(sc_default["backendPermissions"]), 5)
        self.assertTrue(any("LOW_FE_PERMISSION_COVERAGE" in w for w in sc_default["permissionAudit"]["warnings"]))
        self.assertTrue(any("LOW_FE_EXTRACTION" in w for w in sc_default["coverage"]["warnings"]))

        sc_ui = run_shape_check(inv, include_ui_heuristics=True, max_mismatches=0)
        mm_ui = {(m["code"], m["missingField"]) for m in sc_ui["mismatches"]}
        self.assertIn(("UI_TEMPLATE_FIELD_MISMATCH", "ghostSummaryLabel"), mm_ui)
        self.assertNotIn(("UI_TEMPLATE_FIELD_MISMATCH", "nestedMemo"), mm_ui)
        self.assertNotIn(("UI_TEMPLATE_FIELD_MISMATCH", "nestedStamp"), mm_ui)

        # 5. Verify MCP tools accept array AND scalar string scoping params safely without char-splitting
        mcp_rm = handle_mcp_request({
            "jsonrpc": "2.0", "id": 95, "method": "tools/call",
            "params": {"name": "cotouch_route_map", "arguments": {"root": str(be), "peers": [str(web), str(admin)], "onlyRepos": "web", "limit": 0}},
        })["result"]
        self.assertIs(mcp_rm["isError"], False)
        self.assertEqual(mcp_rm["structuredContent"]["summary"]["totalEndpoints"], 5)
        self.assertFalse(any("UNKNOWN_ONLY_REPO" in w for w in mcp_rm["structuredContent"]["coverage"]["warnings"]))
        self.assertEqual(len(mcp_rm["structuredContent"]["backendPermissions"]), 5)

        mcp_sc = handle_mcp_request({
            "jsonrpc": "2.0", "id": 96, "method": "tools/call",
            "params": {"name": "cotouch_shape_check", "arguments": {"root": str(be), "peers": [str(web), str(admin)], "exclude": "admin:api/scaffold/", "includeUiHeuristics": False, "limit": 50}},
        })["result"]
        self.assertIs(mcp_sc["isError"], False)
        self.assertIs(mcp_sc["structuredContent"]["summary"]["uiHeuristicsIncluded"], False)
        self.assertIn("permissionAudit", mcp_sc["structuredContent"])

    def test_v312_knowledge_factory_ttl_verify_flag_and_prune_retirement(self):
        """Verify Knowledge Factory hygiene: transient-status & review_by TTL checks in verify,
        lightweight working-agent flag/flags lifecycle, and read-only prune + safe retirement planner."""
        from cotouch.hygiene import add_flag, list_flags, resolve_flag, run_prune_audit
        from cotouch.profile import load_profile, siblings
        from cotouch.verify import verify

        root = Path(self._tmp.name) / "kf_hygiene_repo"
        gdir = root / "docs/cotouch"
        _w(root / "src/main/java/demo/OrderService.java", "package demo;\npublic class OrderService { void create() {} void legacy() {} }\n")
        _w(root / "docs/contracts/orders.md", "# Orders Spec\n")
        _w(
            gdir / "_meta/project-profile.json",
            json.dumps({
                "schemaVersion": 2,
                "projectName": "kf-demo",
                "graphDir": "docs/cotouch",
                "monitoredDirs": ["src"],
                "requireSiblings": False,
                "maxNodeLinesWarn": 40,
                "suppressions": [
                    {"code": "DEAD_JAVA_ANCHOR", "target": "old.md", "reason": "temp", "owner": "alice", "expires": "2020-01-01"},
                    {"code": "DEAD_JAVA_ANCHOR", "target": "bad.md", "reason": "bad date", "owner": "bob", "expires": "2026-13-01"},
                ],
                "radar": [],
                "coverage": [],
            }),
        )
        _w(
            gdir / "README.md",
            "# Graph\n- [[flows/active-order]]\n- [[flows/pending-launch]]\n- [[flows/overdue-provisional]]\n"
            "- [[flows/ledger-tracked]]\n- [[flows/bridge]]\n- [[capabilities/shared]]\n- [[flows/shared]]\n"
            "- [[ledgers/pending-and-drift-ledger]]\n",
        )
        _w(
            gdir / "ledgers/pending-and-drift-ledger.md",
            "---\nid: ledger.main\nkind: ledger_index\ntitle: Ledger\nstatus: ACTIVE\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "# Ledger\n"
            "| ID | Node | Question / drift | Owner | Opened | Due |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| RULE-ORD-10 | flows/ledger-tracked.md | Future deadline test | alice | 2020-01-01 | 2099-12-31 |\n",
        )
        # Active durable node (bloated > 40 lines to exercise NODE_SIZE_BLOAT)
        _w(
            gdir / "flows/active-order.md",
            "---\nid: flow.active\nkind: flow_stage\ntitle: Active Order\nstatus: ACTIVE\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "Uses `@be-java:OrderService#create` and links [[flows/overdue-provisional]].\n"
            + ("filler line\n" * 45),
        )
        # Transient node WITHOUT valid review_by date (invalid calendar date 2026-13-01 + historical prose "Architecture review 2020-01-01" must both be ignored)
        _w(
            gdir / "flows/pending-launch.md",
            "---\nid: flow.pending\nkind: flow_stage\ntitle: Pending Launch\nstatus: PENDING_DEPLOY\nreview_by: 2026-13-01\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "Architecture review 2020-01-01 approved design. Uses `@be-java:OrderService#create`.\n",
        )
        # Transient node backed by default `| Opened | Due |` ledger row -> MUST pick Due (2099-12-31), NOT Opened (2020-01-01)!
        _w(
            gdir / "flows/ledger-tracked.md",
            "---\nid: flow.ledger_tracked\nkind: flow_stage\ntitle: Ledger Tracked\nstatus: PENDING_DEPLOY\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "| Rule | Desc | Ought | Is | Status | Review By |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| RULE-ORD-02 | Tail date | SPEC-2 | `@be-java:OrderService#create` | PROVISIONAL_RULE (review_by: 2099-06-01) | |\n"
            "| RULE-ORD-03 | Extra col date | SPEC-3 | `@be-java:OrderService#create` | BLOCKED_EXTERNAL | 2099-06-01 |\n"
            "| RULE-ORD-1 | Boundary test (must NOT match RULE-ORD-10) | SPEC-4 | `@be-java:OrderService#create` | BLOCKED_EXTERNAL | |\n",
        )
        # Bridge -> Leaf chain to test ORPHAN_NODE cascade on `--retire flows/bridge.md`
        _w(
            gdir / "flows/bridge.md",
            "---\nid: flow.bridge\nkind: flow_stage\ntitle: Bridge\nstatus: ACTIVE\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "Uses `@be-java:OrderService#create` and links [[flows/leaf]].\n",
        )
        _w(
            gdir / "flows/leaf.md",
            "---\nid: flow.leaf\nkind: flow_stage\ntitle: Leaf\nstatus: ACTIVE\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "Uses `@be-java:OrderService#create`.\n",
        )
        for sub_dir in ("capabilities", "flows"):
            _w(
                gdir / f"{sub_dir}/shared.md",
                f"---\nid: {sub_dir}.shared\nkind: flow_stage\ntitle: Shared {sub_dir}\nstatus: ACTIVE\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
                "Uses `@be-java:OrderService#create`.\n",
            )
        # Overdue provisional node with unique anchor (`OrderService#legacy`) and a structured rule
        _w(
            gdir / "flows/overdue-provisional.md",
            "---\nid: flow.overdue\nkind: flow_stage\ntitle: Overdue Provisional\nstatus: PROVISIONAL_RULE\nreview_by: 2020-05-01\nowners: [core]\ntruth_sources:\n  - docs/contracts/orders.md\n---\n"
            "| Rule | Desc | Ought | Is | Status |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| RULE-ORD-01 | Legacy rule | SPEC-1 | `@be-java:OrderService#legacy` | PROVISIONAL_RULE |\n",
        )

        prof = load_profile(root, gdir, required=True)
        sib = siblings(root, prof)

        # 1. Default verify: checks TTL / invalid calendar date / ledger Opened-vs-Due / inline rule dates / BLOCKED_EXTERNAL / bloat
        v_warn = verify(root, prof, gdir, sib, stage="strict")
        w_blob = "\n".join(v_warn["warnings"])
        e_warn_blob = "\n".join(v_warn["errors"])
        self.assertIn("INVALID_SUPPRESSION [DEAD_JAVA_ANCHOR:bad.md]", e_warn_blob)
        self.assertIn("TRANSIENT_STATUS_IN_LONG_TERM_NODE [flows/pending-launch.md]", w_blob)
        self.assertIn("REVIEW_DATE_MISSING [flows/pending-launch.md]", w_blob)
        self.assertNotIn("REVIEW_OVERDUE [flows/pending-launch.md]", w_blob)
        # Ledger-backed `flows/ledger-tracked.md` picks Due=2099-12-31 (NOT Opened=2020-01-01), and RULE-ORD-02/03 inline dates clear warnings!
        self.assertNotIn("REVIEW_OVERDUE [flows/ledger-tracked.md]", w_blob)
        self.assertNotIn("REVIEW_DATE_MISSING [flows/ledger-tracked.md]", w_blob)
        self.assertNotIn("RULE-ORD-02", w_blob)
        self.assertNotIn("RULE-ORD-03", w_blob)
        # Boundary test: RULE-ORD-1 must NOT borrow RULE-ORD-10's ledger date and BLOCKED_EXTERNAL requires review date
        self.assertIn("REVIEW_DATE_MISSING [flows/ledger-tracked.md#RULE-ORD-1]", w_blob)
        self.assertIn("REVIEW_OVERDUE [flows/overdue-provisional.md]", w_blob)
        self.assertIn("REVIEW_DATE_MISSING [flows/overdue-provisional.md#RULE-ORD-01]", w_blob)
        self.assertIn("NODE_SIZE_BLOAT [flows/active-order.md]", w_blob)

        # 2. With enforceReviewDates=True, missing/overdue review dates elevate into hard errors
        prof_strict = {**prof, "enforceReviewDates": True}
        v_strict = verify(root, prof_strict, gdir, sib, stage="strict")
        e_blob = "\n".join(v_strict["errors"])
        self.assertIn("REVIEW_DATE_MISSING [flows/pending-launch.md]", e_blob)
        self.assertIn("REVIEW_OVERDUE [flows/overdue-provisional.md]", e_blob)
        self.assertIn("REVIEW_DATE_MISSING [flows/ledger-tracked.md#RULE-ORD-1]", e_blob)
        self.assertNotIn("RULE-ORD-02", e_blob)
        self.assertNotIn("RULE-ORD-03", e_blob)

        # 3. Lightweight working-agent flag -> true append preserves malformed lines + open-first duplicate ID resolution
        flags_fp = gdir / "ledgers/flags.jsonl"
        _w(
            flags_fp,
            "not-valid-json-conflict-marker\n"
            + json.dumps({"id": "FLG-DUP-001", "at": "2026-12-01T00:00:00Z", "kind": "gap", "target": "a.ts", "note": "branch A", "status": "open"}) + "\n"
            + json.dumps({"id": "FLG-DUP-001", "at": "2026-12-01T00:01:00Z", "kind": "gap", "target": "b.ts", "note": "branch B", "status": "open"}) + "\n",
        )
        f1 = add_flag(root, gdir, kind="custom-factory", target="src/api/factory.ts", note="Custom createCrudApi wrapper not statically expanded", author="agent-1")
        self.assertTrue(f1["ok"])
        self.assertRegex(f1["flag"]["id"], r"^FLG-\d{8}-[0-9a-f]{4}$")
        self.assertEqual(f1["openCount"], 3)
        self.assertEqual(f1.get("malformedLineCount"), 1)
        # Malformed line must be preserved verbatim (no silent loss on append!)
        self.assertIn("not-valid-json-conflict-marker", flags_fp.read_text(encoding="utf-8"))
        # Resolving duplicate merged ID twice resolves both open entries sequentially; third call returns FLAG_ALREADY_RESOLVED
        self.assertTrue(resolve_flag(root, gdir, "FLG-DUP-001", "fixed branch A")["ok"])
        self.assertTrue(resolve_flag(root, gdir, "FLG-DUP-001", "fixed branch B")["ok"])
        dup_third = resolve_flag(root, gdir, "FLG-DUP-001", "already done")
        self.assertFalse(dup_third["ok"])
        self.assertIn("FLAG_ALREADY_RESOLVED", dup_third["error"])

        # 4. Read-only prune audit + safe retirement plans (orphan cascade, protected README, graphDir prefix, ambiguous target, 0-disable config)
        pr = run_prune_audit(root, prof, gdir, retire_target="docs/cotouch/flows/bridge.md")
        self.assertTrue(pr["ok"])
        self.assertEqual(pr["summary"]["bloatedNodes"], 1)
        self.assertEqual(pr["summary"]["overdueItems"], 1)
        self.assertEqual(pr["summary"]["expiredSuppressions"], 2)
        self.assertEqual(pr["summary"]["openFlags"], 1)
        rp_bridge = pr["retirementPlan"]
        self.assertEqual(rp_bridge["targetNode"], "flows/bridge.md")
        self.assertEqual(rp_bridge["inboundWikilinks"], ["README.md"])
        self.assertEqual(rp_bridge["wouldOrphanNodes"], ["flows/leaf.md"])
        self.assertIs(rp_bridge["safeToDeleteDirectly"], False)

        # Retiring README.md must report isProtected=True & safeToDeleteDirectly=False
        pr_readme = run_prune_audit(root, prof, gdir, retire_target="README.md")
        self.assertIs(pr_readme["retirementPlan"]["isProtected"], True)
        self.assertIs(pr_readme["retirementPlan"]["safeToDeleteDirectly"], False)

        # Ambiguous basename `shared` must return explicit AMBIGUOUS_NODE_TARGET error
        pr_amb = run_prune_audit(root, prof, gdir, retire_target="shared")
        self.assertFalse(pr_amb["ok"])
        self.assertIn("AMBIGUOUS_NODE_TARGET", pr_amb["error"])

        # Disabling bloat & density checks with explicit 0 in profile must be respected by prune
        pr_disabled = run_prune_audit(root, {**prof, "maxNodeLinesWarn": 0, "anchorDensityWarn": 0}, gdir)
        self.assertEqual(pr_disabled["summary"]["bloatedNodes"], 0)

        # 5. Curator resolves the remaining open flag cleanly
        rf = resolve_flag(root, gdir, flag_id=f1["flag"]["id"], resolution="Documented factory in Stage-2 audit notes")
        self.assertTrue(rf["ok"])
        self.assertEqual(rf["openCount"], 0)
        self.assertEqual(len(list_flags(root, gdir, include_resolved=False)["flags"]), 0)
        self.assertEqual(len(list_flags(root, gdir, include_resolved=True)["flags"]), 3)

    def test_v330_spring_aop_affected_tests_confidence_and_decision_gate(self):
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload, scan

        repo = Path(self._tmp.name) / "aop-tests-repo"
        repo.mkdir()
        _w(repo / "src/main/java/com/acme/billing/annotation/DataScope.java", """
package com.acme.billing.annotation;
public @interface DataScope { String deptAlias() default ""; }
""")
        _w(repo / "src/main/java/com/acme/billing/aspect/DataScopeAspect.java", """
package com.acme.billing.aspect;
import org.aspectj.lang.JoinPoint;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
import org.aspectj.lang.annotation.Pointcut;
import com.acme.billing.annotation.DataScope;

@Aspect
public class DataScopeAspect {
    @Pointcut("@annotation(scopeRule)")
    public void dataScopeCut(DataScope scopeRule) {}

    @Before("@annotation(scopeRule)")
    public void applyScope(JoinPoint jp, DataScope scopeRule) {
        String alias = scopeRule.deptAlias();
    }
}
""")
        _w(repo / "src/main/java/com/acme/billing/aspect/AuditExecutionAspect.java", """
package com.acme.billing.aspect;
import org.aspectj.lang.ProceedingJoinPoint;
import org.aspectj.lang.annotation.Around;
import org.aspectj.lang.annotation.Aspect;

@Aspect
public class AuditExecutionAspect {
    @Around("execution(* com.acme.billing.service..*Service*.*(..))")
    public Object traceService(ProceedingJoinPoint pjp) throws Throwable {
        return pjp.proceed();
    }
}
""")
        _w(repo / "src/main/java/com/acme/billing/service/InvoiceService.java", """
package com.acme.billing.service;
import com.acme.billing.annotation.DataScope;

public class InvoiceService {
    @DataScope(deptAlias = "d")
    public void listScopedInvoices() {
        String sql = "SELECT * FROM billing_invoice";
    }

    public void pingHealth() {
        int x = 1;
    }
}
""")
        _w(repo / "src/test/java/com/acme/billing/service/InvoiceServiceTest.java", """
package com.acme.billing.service;
import org.junit.jupiter.api.Test;
public class InvoiceServiceTest {
    @Test
    void testScopedList() {
        InvoiceService svc = new InvoiceService();
        svc.listScopedInvoices();
    }
}
""")
        _w(repo / "src/test/java/com/acme/billing/service/UnrelatedPaymentTest.java", """
package com.acme.billing.service;
public class UnrelatedPaymentTest {
    void testOther() { String s = "payment"; }
}
""")
        git(repo, "init")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "init aop repo")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. Verify ADVISES edges: EXACT for @annotation(param-bound), INFERRED for execution(...)
        advises_edges = [e for e in cg["edges"] if e["relation"] == "ADVISES"]
        by_src = {e["source"]: e for e in advises_edges}
        self.assertIn("be:class:DataScopeAspect", by_src)
        self.assertEqual(by_src["be:class:DataScopeAspect"]["target"], "be:class:InvoiceService")
        self.assertEqual(by_src["be:class:DataScopeAspect"]["confidence"], "EXTRACTED")
        self.assertIn("@DataScope", by_src["be:class:DataScopeAspect"]["symbols"])
        self.assertIn("be:class:AuditExecutionAspect", by_src)
        self.assertEqual(by_src["be:class:AuditExecutionAspect"]["confidence"], "INFERRED")

        # 2. Method-level brief: listScopedInvoices sees @DataScope; pingHealth does NOT see @DataScope (only wildcard execution aspect)
        br_scoped = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["InvoiceService#listScopedInvoices"], cg=cg)
        aop_pts_scoped = {a["pointcut"] for a in br_scoped["invisibleChannels"]["aopAspects"]}
        self.assertIn("@DataScope", aop_pts_scoped)
        self.assertEqual(br_scoped["decision"]["verdict"], "WARN")
        self.assertTrue(all(x.get("confidence") in ("EXACT", "INFERRED", "HEURISTIC") for x in br_scoped["mustCheckTouchpoints"]))
        self.assertIn("[EXACT]", br_scoped["markdown"])

        br_ping = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["InvoiceService#pingHealth"], cg=cg)
        aop_pts_ping = {a["pointcut"] for a in br_ping["invisibleChannels"]["aopAspects"]}
        self.assertNotIn("@DataScope", aop_pts_ping)

        # 3. Editing an @Aspect itself triggers HOLD decision verdict
        br_aspect = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["DataScopeAspect"], cg=cg)
        self.assertEqual(br_aspect["decision"]["verdict"], "HOLD")
        self.assertIn("Decision Gate", br_aspect["markdown"])

        # 4. Affected tests discovery finds InvoiceServiceTest (EXACT + mvn runHint) and skips UnrelatedPaymentTest
        aff_files = [t["file"] for t in br_scoped["affectedTests"]]
        self.assertIn("src/test/java/com/acme/billing/service/InvoiceServiceTest.java", aff_files)
        self.assertNotIn("src/test/java/com/acme/billing/service/UnrelatedPaymentTest.java", aff_files)
        self.assertEqual(br_scoped["affectedTests"][0]["confidence"], "EXACT")
        self.assertIn("mvn test -Dtest=InvoiceServiceTest", br_scoped["affectedTests"][0]["runHint"])

        # 5. check-diff Rule 10 on FRESHLY SCANNED post-edit cg_after (when ADVISES edge is already gone!):
        #    removing sole @DataScope still triggers HIGH AOP_ANNOTATION_REMOVED; editing @Aspect triggers MEDIUM AOP_ASPECT_CHANGED
        _w(repo / "src/main/java/com/acme/billing/service/InvoiceService.java", """
package com.acme.billing.service;
public class InvoiceService {
    public void listScopedInvoices() {
        String sql = "SELECT * FROM billing_invoice";
    }
    public void pingHealth() { int x = 1; }
}
""")
        cg_after_rem = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        cd_rem = run_check_diff(repo, prof, repo / "docs/cotouch", cg_after_rem)
        codes_rem = {(f["code"], f["severity"]) for f in cd_rem["findings"]}
        self.assertIn(("AOP_ANNOTATION_REMOVED", "HIGH"), codes_rem)
        self.assertTrue(any(t["file"].endswith("InvoiceServiceTest.java") for t in cd_rem["affectedTests"]))

        # 6. Verify production `src/main/.../BillingSpec.java` is NOT dropped as a test, and stacked @Order + !within AOP edge cases work
        _w(repo / "src/main/java/com/acme/billing/spec/BillingSpec.java", """
package com.acme.billing.spec;
public class BillingSpec {
    public boolean isValid() { return true; }
}
""")
        _w(repo / "src/main/java/com/acme/billing/aspect/StackedOrderAspect.java", """
package com.acme.billing.aspect;
import org.aspectj.lang.JoinPoint;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
import org.springframework.core.annotation.Order;
import com.acme.billing.annotation.DataScope;

@Aspect
public class StackedOrderAspect {
    @Before("@annotation(ruleParam) && !within(com.acme.billing.spec..*)")
    @Order(1)
    public void enforceStacked(JoinPoint jp, DataScope ruleParam) {}
}
""")
        git(repo, "checkout", "--", "src/main/java/com/acme/billing/service/InvoiceService.java")
        inv_edge = scan(repo, prof, {}, use_cache=False)
        self.assertIn("be:class:BillingSpec", inv_edge["entityNodes"])
        self.assertFalse(any(t["file"].endswith("BillingSpec.java") for t in inv_edge["testIndex"]))
        stacked_edges = [e for e in inv_edge["edges"] if e["source"] == "be:class:StackedOrderAspect" and e["relation"] == "ADVISES"]
        self.assertEqual([e["target"] for e in stacked_edges], ["be:class:InvoiceService"])
        self.assertFalse(any(e["target"] == "be:class:BillingSpec" for e in stacked_edges))

        _w(repo / "src/main/java/com/acme/billing/aspect/DataScopeAspect.java", """
package com.acme.billing.aspect;
import org.aspectj.lang.JoinPoint;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
import com.acme.billing.annotation.DataScope;

@Aspect
public class DataScopeAspect {
    @Before("@annotation(scopeRule)")
    public void applyScope(JoinPoint jp, DataScope scopeRule) {
        String alias = scopeRule.deptAlias() + "_v2";
    }
}
""")
        cg_after_asp = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        cd_asp = run_check_diff(repo, prof, repo / "docs/cotouch", cg_after_asp)
        codes_asp = {(f["code"], f["severity"]) for f in cd_asp["findings"]}
        self.assertIn(("AOP_ASPECT_CHANGED", "MEDIUM"), codes_asp)

    def test_v330_strict_pre_search_hold_pre_edit_stop_gate_and_multi_ide_setup(self):
        from cotouch.agent_hooks import (
            install_hooks,
            record_session_query,
            run_pre_edit_hook,
            run_pre_search_hook,
            run_stop_hook,
        )
        from cotouch.scan import build_code_graph_payload, scan

        repo = Path(self._tmp.name) / "strict-hooks-repo"
        repo.mkdir()
        _w(repo / "src/main/java/com/acme/shop/aspect/TenantAspect.java", """
package com.acme.shop.aspect;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
@Aspect
public class TenantAspect {
    @Before("@annotation(TenantGuard)")
    public void checkTenant() { int x = 1; }
}
""")
        _w(repo / "src/main/java/com/acme/shop/service/OrderService.java", """
package com.acme.shop.service;
public class OrderService {
    @TenantGuard
    public void placeOrder() { int y = 2; }
}
""")
        git(repo, "init")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "init strict hook repo")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        cg = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        sid = "sess-strict-unit-1"

        # 1. pre-search --strict denies raw Grep on src/, ignores docs/, and unlocks after record_session_query
        ps_docs = run_pre_search_hook(
            repo,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"path": "docs/README.md"}},
            strict=True,
        )
        self.assertFalse(ps_docs["triggered"])

        ps_deny = run_pre_search_hook(
            repo,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"path": "src/main/java"}},
            strict=True,
        )
        self.assertTrue(ps_deny["triggered"])
        self.assertTrue(ps_deny["denied"])
        ps_json = json.loads(ps_deny["output"])
        self.assertEqual(ps_json["hookSpecificOutput"]["permissionDecision"], "deny")

        # 2. pre-edit --strict denies unbriefed HOLD edit to @Aspect, then unlocks once briefed
        aspect_rel = "src/main/java/com/acme/shop/aspect/TenantAspect.java"
        pe_deny = run_pre_edit_hook(
            repo, prof, repo / "docs/cotouch", {}, cg,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"file_path": aspect_rel}},
            strict=True,
        )
        self.assertTrue(pe_deny["denied"])
        self.assertEqual(pe_deny["verdict"], "HOLD")
        self.assertEqual(json.loads(pe_deny["output"])["hookSpecificOutput"]["permissionDecision"], "deny")

        # Record a brief query for the aspect -> unlocks BOTH pre-search and pre-edit!
        record_session_query(repo, kind="brief", targets=[aspect_rel], session_id=sid)
        ps_ok = run_pre_search_hook(
            repo,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"path": "src/main/java"}},
            strict=True,
        )
        self.assertFalse(ps_ok["triggered"])

        pe_allow = run_pre_edit_hook(
            repo, prof, repo / "docs/cotouch", {}, cg,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"file_path": aspect_rel}},
            strict=True,
        )
        self.assertFalse(pe_allow["denied"])
        self.assertTrue(pe_allow["triggered"])

        # 3. Stop gate: silent when clean; blocks on HIGH AOP_ANNOTATION_REMOVED; respects stop_hook_active=True
        st_clean = run_stop_hook(repo, prof, repo / "docs/cotouch", cg, payload={"hook_event_name": "Stop"}, strict=True)
        self.assertFalse(st_clean["triggered"])

        _w(repo / "src/main/java/com/acme/shop/service/OrderService.java", """
package com.acme.shop.service;
public class OrderService {
    public void placeOrder() { int y = 2; }
}
""")
        cg_stop_after = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        st_block = run_stop_hook(repo, prof, repo / "docs/cotouch", cg_stop_after, payload={"hook_event_name": "Stop"}, strict=True)
        self.assertTrue(st_block["triggered"])
        self.assertTrue(st_block["blocked"])
        self.assertEqual(json.loads(st_block["output"])["decision"], "block")

        st_loop_guard = run_stop_hook(
            repo, prof, repo / "docs/cotouch", cg_stop_after,
            payload={"hook_event_name": "Stop", "stop_hook_active": True},
            strict=True,
        )
        self.assertFalse(st_loop_guard["triggered"])

        # 4. install_hooks(target="all", strict=True) wires Claude (strict pre-search + pre-edit + post-edit + Stop),
        #    Cursor, Codex, Gemini, Windsurf, Trae, .mcp.json, and async Git pre-commit/post-commit/post-checkout
        inst = install_hooks(repo, target="all", strict=True)
        self.assertTrue(inst["ok"])
        claude_cfg = json.loads((repo / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertTrue(any("pre-search --strict" in json.dumps(x) for x in claude_cfg["hooks"]["PreToolUse"]))
        self.assertTrue(any("pre-edit --strict" in json.dumps(x) for x in claude_cfg["hooks"]["PreToolUse"]))
        self.assertTrue(any("hook stop --strict" in json.dumps(x) for x in claude_cfg["hooks"]["Stop"]))
        self.assertIn("[mcp_servers.cotouch]", (repo / ".codex/config.toml").read_text(encoding="utf-8"))
        for mcp_f in (".cursor/mcp.json", ".gemini/settings.json", ".windsurf/mcp.json", ".trae/mcp.json", ".mcp.json"):
            self.assertIn("cotouch", json.loads((repo / mcp_f).read_text(encoding="utf-8"))["mcpServers"])
        for gh in ("pre-commit", "post-commit", "post-checkout"):
            self.assertTrue((repo / ".git/hooks" / gh).is_file())
        pc_txt = (repo / ".git/hooks/post-commit").read_text(encoding="utf-8")
        pco_txt = (repo / ".git/hooks/post-checkout").read_text(encoding="utf-8")
        self.assertIn("scan --root", pc_txt)
        self.assertIn(") &", pc_txt)
        self.assertIn('${3:-1}', pco_txt)

        # Re-running setup with strict=False cleanly downgrades pre-search --strict to non-blocking Enrich
        install_hooks(repo, target="claude", strict=False)
        claude_relaxed = json.loads((repo / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertFalse(any("pre-search --strict" in json.dumps(x) for x in claude_relaxed["hooks"]["PreToolUse"]))
        self.assertTrue(any("hook pre-search" in json.dumps(x) for x in claude_relaxed["hooks"]["PreToolUse"]))

    def test_v330_nested_dto_paths_breaking_route_guard_and_why_mining(self):
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload, scan

        repo = Path(self._tmp.name) / "wave2-nested-why"
        repo.mkdir()
        _w(repo / "src/main/java/com/acme/order/vo/TaxDetailVO.java", """
package com.acme.order.vo;
public class TaxDetailVO {
    private Double taxRate;
    private Double taxAmount;
}
""")
        _w(repo / "src/main/java/com/acme/order/vo/OrderLineVO.java", """
package com.acme.order.vo;
public class OrderLineVO {
    private Long skuId;
    private String skuName;
    private Double unitPrice;
    private TaxDetailVO tax;
}
""")
        _w(repo / "src/main/java/com/acme/order/vo/OrderDetailRespVO.java", """
package com.acme.order.vo;
import java.util.List;
public class OrderDetailRespVO {
    private Long orderId;
    private String orderNo;
    private List<OrderLineVO> items;
}
""")
        _w(repo / "src/main/java/com/acme/order/controller/OrderController.java", """
package com.acme.order.controller;
import org.springframework.web.bind.annotation.*;
import com.acme.order.vo.OrderDetailRespVO;

@RestController
@RequestMapping("/api/order")
public class OrderController {
    // WHY: Must lock order row before cancelling to prevent double refund race
    @GetMapping("/detail")
    public OrderDetailRespVO getDetail() {
        return new OrderDetailRespVO();
    }

    @DeleteMapping("/cancel")
    public Boolean cancelOrder() {
        return true;
    }
}
""")
        _w(repo / "web/src/api/order.ts", """
import request from '@/utils/request'

export interface TaxDetail {
  taxRate: number
  oldVatCode: string
}

export interface OrderLineItem {
  skuId: number
  skuName: string
  legacyDiscount: number
  tax: TaxDetail
}

export interface OrderDetailResp {
  orderId: number
  orderNo: string
  items: OrderLineItem[]
}

export function fetchOrderDetail() {
  return request.get<OrderDetailResp>('/api/order/detail')
}

export function cancelOrderApi() {
  return request.delete('/api/order/cancel')
}
""")
        _w(repo / "docs/adr/001-order-cancel-lock.md", """
# ADR-001: Idempotent Order Cancellation Lock

All cancel paths routed through `OrderController` must acquire a pessimistic row lock.
""")
        git(repo, "init")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "fix: prevent double refund race in OrderController")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. Recursive 2-3 level nested DTO shape check catches items[].legacyDiscount AND items[].tax.oldVatCode
        sc = run_shape_check(inv)
        nested_mms = [m for m in sc["mismatches"] if m["code"] == "TS_NESTED_FIELD_MISMATCH"]
        nested_paths = {m["missingField"] for m in nested_mms}
        self.assertIn("items[].legacyDiscount", nested_paths)
        self.assertIn("items[].tax.oldVatCode", nested_paths)
        self.assertFalse(any(p.endswith((".skuId", ".skuName", ".taxRate")) for p in nested_paths))

        # 2. Zero-doc WHY rationale mining in brief surfaces inline WHY comment, local ADR, and git commit rationale
        br = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["OrderController"], cg=cg)
        why_sources = {w["source"] for w in br["whyContext"]}
        self.assertIn("comment", why_sources)
        self.assertIn("adr", why_sources)
        self.assertIn("git_commit", why_sources)
        self.assertIn("Historical Rationale (WHY Context)", br["markdown"])

        # 3. Breaking API route guard WITH frontendUrlStripPrefixes=["/api"] (stripped prefix parity!)
        #    and Rule 6B deduplication when Rule 11 fires
        prof_strip = {**prof, "frontendUrlStripPrefixes": ["/api"]}
        _w(repo / "src/main/java/com/acme/order/controller/OrderController.java", """
package com.acme.order.controller;
import org.springframework.web.bind.annotation.*;
import com.acme.order.vo.OrderDetailRespVO;

@RestController
@RequestMapping("/api/order")
public class OrderController {
    // WHY: Must lock order row before cancelling to prevent double refund race
    @PostMapping("/detail")
    public OrderDetailRespVO getDetail() {
        return new OrderDetailRespVO();
    }
}
""")
        cg_after = build_code_graph_payload(scan(repo, prof_strip, {}, use_cache=False))
        cd = run_check_diff(repo, prof_strip, repo / "docs/cotouch", cg_after)
        route_breaks = [f for f in cd["findings"] if f["code"] == "BREAKING_API_ROUTE_CHANGE"]
        self.assertEqual(len(route_breaks), 2)
        self.assertTrue(all(f["severity"] == "HIGH" for f in route_breaks))
        self.assertTrue(any("GET" in f["message"] and "POST" in f["message"] for f in route_breaks))
        self.assertTrue(any("/order/cancel" in f["message"] for f in route_breaks))
        self.assertFalse(any(f["code"] == "FRONTEND_API_CONTRACT_UNSYNCED" for f in cd["findings"]))

        # 4. Moving DELETE /cancel to another controller must NOT false-positive BREAKING_API_ROUTE_CHANGE
        _w(repo / "src/main/java/com/acme/order/controller/OrderCancelController.java", """
package com.acme.order.controller;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api/order")
public class OrderCancelController {
    @DeleteMapping("/cancel")
    public Boolean cancelOrder() { return true; }
}
""")
        cg_moved = build_code_graph_payload(scan(repo, prof_strip, {}, use_cache=False))
        cd_moved = run_check_diff(repo, prof_strip, repo / "docs/cotouch", cg_moved)
        moved_breaks = [f for f in cd_moved["findings"] if f["code"] == "BREAKING_API_ROUTE_CHANGE"]
        self.assertEqual(len(moved_breaks), 1)
        self.assertIn("/order/detail", moved_breaks[0]["endpoint"])

        # 5. WHY comment miner must NOT false-positive on CSS `#warning-modal` or `rate * safety - margin`
        from cotouch.evo import mine_file_why_context
        _w(repo / "web/src/views/noise.vue", """
<template><a href="#warning-modal-dialog">Open</a></template>
<script>const x = rate * safety - margin; const y = "#important-notice-bar";</script>
""")
        why_noise = mine_file_why_context(repo, ["web/src/views/noise.vue"])
        self.assertEqual([w for w in why_noise if w["source"] == "comment"], [])

    def test_v331_stress_peer_equals_and_custom_meta_controller(self) -> None:
        from cotouch.audit import build_route_map, run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import load_profile, siblings
        from cotouch.scan import build_code_graph_payload, scan

        ws = Path(self._tmp.name) / "ws_stress_meta"
        be = ws / "trade-backend"
        # Intentionally place frontend peer inside a CI-style directory containing `=`!
        fe = ws / "env=prod" / "trade-admin-web"
        _w(be / "pom.xml", "<project/>")
        _w(be / "src/main/java/com/acme/common/AdminRestController.java", """
package com.acme.common;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import java.lang.annotation.*;

@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@RestController
@RequestMapping("/admin-api")
public @interface AdminRestController {
    String[] value() default {};
}
""")
        _w(be / "src/main/java/com/acme/common/VipAdminApi.java", """
package com.acme.common;
import java.lang.annotation.*;

@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@AdminRestController
public @interface VipAdminApi {}
""")
        _w(be / "src/main/java/com/acme/trade/vo/DealRespVO.java", """
package com.acme.trade.vo;
public class DealRespVO {
    private Long id;
    private String dealNo;
    private Integer dealStatus;
}
""")
        _w(be / "src/main/java/com/acme/trade/controller/DealAdminController.java", """
package com.acme.trade.controller;
import com.acme.common.AdminRestController;
import com.acme.trade.vo.DealRespVO;
import org.springframework.web.bind.annotation.*;

@AdminRestController("/trade/deal")
public class DealAdminController {
    @GetMapping("/detail")
    public DealRespVO getDealDetail() { return new DealRespVO(); }
}
""")
        _w(be / "src/main/java/com/acme/trade/controller/VipDealController.java", """
package com.acme.trade.controller;
import com.acme.common.VipAdminApi;
import org.springframework.web.bind.annotation.*;

@VipAdminApi
public class VipDealController {
    @GetMapping("/vip/ping")
    public String ping() { return "ok"; }
}
""")
        _w(fe / "package.json", '{"name":"trade-admin-web"}')
        _w(fe / "src/api/deal.ts", """
import request from '@/utils/request'
export interface DealRespVO {
  id: number
  dealNo: string
  dealStatus: number
}
export function getDealDetail() {
  return request<DealRespVO>({ url: '/admin-api/trade/deal/detail', method: 'get' })
}
export function pingVip() {
  return request<string>({ url: '/admin-api/vip/ping', method: 'get' })
}
""")
        for r in (be, fe):
            subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.email", "t@acme.test"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "init"], check=True)

        # 1. Bare `--peer` path containing `=` must NOT split at `=`!
        prof = load_profile(be, be / "docs/cotouch", repo_args=[str(fe)], required=False)
        sib = siblings(be, prof)
        self.assertEqual(len(sib), 1)
        peer_info = next(iter(sib.values()))
        self.assertTrue(peer_info["available"], sib)
        self.assertEqual(peer_info["abs"], fe.resolve())

        # Also test explicit alias + `=` inside path: `web=/.../env=prod/trade-admin-web`
        prof_aliased = load_profile(be, be / "docs/cotouch", repo_args=[f"web={fe}"], required=False)
        sib_a = siblings(be, prof_aliased)
        self.assertTrue(sib_a["web"]["available"], sib_a)

        # Unavailable explicit peer emits warning instead of silent zero
        prof_bad = load_profile(be, be / "docs/cotouch", repo_args=[str(ws / "env=missing/nope")], required=False)
        inv_bad = scan(be, prof_bad, siblings(be, prof_bad), use_cache=False)
        self.assertTrue(any("SIBLING_REPO_UNAVAILABLE" in w for w in inv_bad["warnings"]), inv_bad["warnings"])

        # 2. Custom composed `@AdminRestController` & transitive `@VipAdminApi` endpoints extracted & linked (0 orphan 404s)
        inv = scan(be, prof, sib, use_cache=False)
        ep_paths = {(ep["method"], ep["path"]) for ep in inv["endpoints"]}
        self.assertIn(("GET", "/admin-api/trade/deal/detail"), ep_paths, ep_paths)
        self.assertIn(("GET", "/admin-api/vip/ping"), ep_paths, ep_paths)
        sc = run_shape_check(inv)
        self.assertEqual(sc["orphanCalls"], [], sc["orphanCalls"])
        rm = build_route_map(inv)
        self.assertGreaterEqual(rm["summary"]["matchedEndpoints"], 2)

        # 3. Renaming route on `@AdminRestController` triggers Rule 11 HIGH BREAKING_API_ROUTE_CHANGE
        _w(be / "src/main/java/com/acme/trade/controller/DealAdminController.java", """
package com.acme.trade.controller;
import com.acme.common.AdminRestController;
import com.acme.trade.vo.DealRespVO;
import org.springframework.web.bind.annotation.*;

@AdminRestController("/trade/deal")
public class DealAdminController {
    @PostMapping("/detail")
    public DealRespVO getDealDetail() { return new DealRespVO(); }
}
""")
        cg_after = build_code_graph_payload(scan(be, prof, sib, use_cache=False))
        cd = run_check_diff(be, prof, be / "docs/cotouch", cg_after)
        self.assertTrue(
            any(f["code"] == "BREAKING_API_ROUTE_CHANGE" and f["severity"] == "HIGH" for f in cd["findings"]),
            cd["findings"],
        )

    def test_v331_stress_cross_file_ts_consts_utility_types_and_destructuring(self) -> None:
        from cotouch.audit import build_route_map, run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import load_profile, siblings
        from cotouch.scan import build_code_graph_payload, scan

        ws = Path(self._tmp.name) / "ws_stress_fe"
        be = ws / "trade-backend"
        fe = ws / "trade-admin-web"
        _w(be / "pom.xml", "<project/>")
        _w(be / "src/main/java/com/acme/card/vo/CardRespVO.java", """
package com.acme.card.vo;
public class CardRespVO {
    private Long id;
    private String cardNo;
    private Integer cardStatus;
    private String secretInternalNote;
}
""")
        _w(be / "src/main/java/com/acme/card/vo/VoucherRespVO.java", """
package com.acme.card.vo;
public class VoucherRespVO {
    private Long id;
    private String voucherUrl;
    private Integer amount;
    private String title;
}
""")
        _w(be / "src/main/java/com/acme/card/vo/UnrelatedRespVO.java", """
package com.acme.card.vo;
public class UnrelatedRespVO {
    private Long id;
    private String unrelatedDupField;
}
""")
        _w(be / "src/main/java/com/acme/card/controller/CardController.java", """
package com.acme.card.controller;
import com.acme.card.vo.*;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/admin-api/trade")
public class CardController {
    @GetMapping("/card/detail")
    public CardRespVO getCard() { return new CardRespVO(); }

    @GetMapping("/card/summary")
    public CardRespVO getCardSummary() { return new CardRespVO(); }

    @GetMapping("/voucher/detail")
    public VoucherRespVO getVoucher() { return new VoucherRespVO(); }

    @GetMapping("/unrelated/detail")
    public UnrelatedRespVO getUnrelated() { return new UnrelatedRespVO(); }
}
""")

        _w(fe / "package.json", '{"name":"trade-admin-web"}')
        # Cross-file URL constant + barrel re-export
        _w(fe / "src/constants/apiPaths.ts", """
export const TRADE_API_PREFIX = '/admin-api/trade'
""")
        _w(fe / "src/constants/index.ts", """
export * from './apiPaths'
""")
        # Base TS model in separate types file
        _w(fe / "src/types/card.ts", """
export interface FullCardModel {
  id: number
  cardNo: string
  cardStatus: number
  secretInternalNote: string
}
""")
        # API client using barrel-imported URL const + Omit/Pick/& utility types + unrelated interface
        _w(fe / "src/api/card.ts", """
import request from '@/utils/request'
import { TRADE_API_PREFIX } from '@/constants'
import type { FullCardModel } from '@/types/card'

const CARD_BASE = `${TRADE_API_PREFIX}/card`

export type CardRespVO = Omit<FullCardModel, 'secretInternalNote'>
export type CardSummaryVO = Pick<FullCardModel, 'id' | 'cardNo'> & { displayTag: string }
export interface UnrelatedLocalVO {
  id: number
  unrelatedDupField: string
}

export function getCardDetail() {
  return request<CardRespVO>({ url: `${CARD_BASE}/detail`, method: 'get' })
}
export function getCardSummary() {
  return request<CardSummaryVO>({ url: `${CARD_BASE}/summary`, method: 'get' })
}
""")
        # Untyped (`any`) voucher API + composable using ES6 destructuring rename `{ url: voucherImg }`
        _w(fe / "src/api/voucher.ts", """
import request from '@/utils/request'
import { TRADE_API_PREFIX } from '@/constants'

export function getVoucher(id: number): Promise<any> {
  return request({ url: `${TRADE_API_PREFIX}/voucher/detail`, method: 'get', params: { id } })
}
""")
        _w(fe / "src/composables/useVoucher.ts", """
import { getVoucher } from '@/api/voucher'

export async function useVoucher(id: number) {
  const data: any = await getVoucher(id)
  const { voucherUrl: voucherImg, amount, title } = data
  return { voucherImg, amount, title }
}
""")
        for r in (be, fe):
            subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.email", "t@acme.test"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "init"], check=True)

        prof = load_profile(be, be / "docs/cotouch", repo_args=[f"web={fe}"], required=False)
        sib = siblings(be, prof)
        inv = scan(be, prof, sib, use_cache=False)

        # 1. Cross-file barrel URL constant resolved all 3 endpoints with 0 unresolved calls!
        rm = build_route_map(inv)
        matched_eps = {f"{m['method']} {m['path']}" for m in rm["routes"] if m["status"] in ("MATCHED", "MATCHED_REWRITTEN")}
        self.assertIn("GET /admin-api/trade/card/detail", matched_eps, matched_eps)
        self.assertIn("GET /admin-api/trade/card/summary", matched_eps, matched_eps)
        self.assertIn("GET /admin-api/trade/voucher/detail", matched_eps, matched_eps)
        self.assertEqual(rm["coverage"]["unresolvedHttpCalls"], 0)

        # 2. shape-check catches `displayTag` on `Pick<FullCardModel, ...> & { displayTag }` without false-firing on CardRespVO
        sc = run_shape_check(inv)
        self.assertTrue(
            any(m["code"] == "TS_INTERFACE_FIELD_MISMATCH" and m["missingField"] == "displayTag" for m in sc["mismatches"]),
            sc["mismatches"],
        )
        self.assertFalse(any(m["missingField"] == "secretInternalNote" for m in sc["mismatches"]))

        # 3. Removing `secretInternalNote` (which frontend explicitly Omit'd) must NOT false-positive check-diff!
        _w(be / "src/main/java/com/acme/card/vo/CardRespVO.java", """
package com.acme.card.vo;
public class CardRespVO {
    private Long id;
    private String cardNo;
    private Integer cardStatus;
}
""")
        cg_omit = build_code_graph_payload(scan(be, prof, sib, use_cache=False))
        cd_omit = run_check_diff(be, prof, be / "docs/cotouch", cg_omit)
        self.assertFalse(
            any(f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED" for f in cd_omit["findings"]),
            cd_omit["findings"],
        )

        # 4. Removing `cardNo` (kept by Omit/Pick!) MUST trigger HIGH FRONTEND_DTO_FIELD_UNSYNCED!
        _w(be / "src/main/java/com/acme/card/vo/CardRespVO.java", """
package com.acme.card.vo;
public class CardRespVO {
    private Long id;
    private String cardCode;
    private Integer cardStatus;
    private String secretInternalNote;
}
""")
        cg_card = build_code_graph_payload(scan(be, prof, sib, use_cache=False))
        cd_card = run_check_diff(be, prof, be / "docs/cotouch", cg_card)
        self.assertTrue(
            any(f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED" and f["severity"] == "HIGH" and "cardNo" in (f.get("brokenFields") or []) for f in cd_card["findings"]),
            cd_card["findings"],
        )

        # 5. Renaming `voucherUrl` -> `voucherImageUrl` on untyped `any` endpoint MUST catch ES6 destructuring rename `{ voucherUrl: voucherImg }` in BOTH check-diff AND shape-check --include-ui-heuristics!
        _w(be / "src/main/java/com/acme/card/vo/VoucherRespVO.java", """
package com.acme.card.vo;
public class VoucherRespVO {
    private Long id;
    private String voucherImageUrl;
    private Integer amount;
    private String title;
}
""")
        inv_v = scan(be, prof, sib, use_cache=False)
        cd_v = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(inv_v))
        self.assertTrue(
            any(
                f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED"
                and f["severity"] == "HIGH"
                and "useVoucher.ts" in f["missingFile"]
                and "voucherUrl" in (f.get("brokenFields") or [])
                for f in cd_v["findings"]
            ),
            cd_v["findings"],
        )
        sc_ui = run_shape_check(inv_v, include_ui_heuristics=True)
        self.assertTrue(
            any(
                m["code"] == "UI_TEMPLATE_FIELD_MISMATCH"
                and "useVoucher.ts" in m["frontendFile"]
                and m["missingField"] == "voucherUrl"
                for m in sc_ui["mismatches"]
            ),
            sc_ui["mismatches"],
        )

    def test_v331_stress_deep_4_level_dto_and_mapstruct_break(self) -> None:
        from cotouch.audit import run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import load_profile, siblings
        from cotouch.scan import build_code_graph_payload, scan

        ws = Path(self._tmp.name) / "ws_stress_deep"
        be = ws / "trade-backend"
        fe = ws / "trade-admin-web"
        _w(be / "pom.xml", "<project/>")
        _w(be / "src/main/java/com/acme/trade/entity/OrderDO.java", """
package com.acme.trade.entity;
import com.baomidou.mybatisplus.annotation.TableName;
@TableName("trade_order")
public class OrderDO {
    private Long id;
    private Integer origAmt;
}
""")
        _w(be / "src/main/java/com/acme/trade/vo/ManagerContactVO.java", """
package com.acme.trade.vo;
public class ManagerContactVO {
    private String managerName;
    private String mobile;
}
""")
        _w(be / "src/main/java/com/acme/trade/vo/OriginNodeVO.java", """
package com.acme.trade.vo;
public class OriginNodeVO {
    private String warehouseCode;
    private ManagerContactVO manager;
}
""")
        _w(be / "src/main/java/com/acme/trade/vo/ShippingVO.java", """
package com.acme.trade.vo;
public class ShippingVO {
    private String carrier;
    private OriginNodeVO originNode;
}
""")
        _w(be / "src/main/java/com/acme/trade/vo/OrderRespVO.java", """
package com.acme.trade.vo;
public class OrderRespVO {
    private Long id;
    private Integer displayAmount;
    private ShippingVO shipping;
}
""")
        _w(be / "src/main/java/com/acme/trade/convert/OrderConverter.java", """
package com.acme.trade.convert;
import com.acme.trade.entity.OrderDO;
import com.acme.trade.vo.OrderRespVO;
import org.mapstruct.Mapper;
import org.mapstruct.Mapping;

@Mapper
public interface OrderConverter {
    @Mapping(source = "origAmt", target = "displayAmount")
    OrderRespVO toResp(OrderDO src);
}
""")
        _w(be / "src/main/java/com/acme/trade/controller/OrderController.java", """
package com.acme.trade.controller;
import com.acme.trade.vo.OrderRespVO;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/order")
public class OrderController {
    @GetMapping("/detail")
    public OrderRespVO getDetail() { return new OrderRespVO(); }
}
""")
        _w(fe / "package.json", '{"name":"trade-admin-web"}')
        _w(fe / "src/types/contact.ts", """
export interface ManagerContactVO {
  managerName: string
  mobile: string
}
""")
        _w(fe / "src/types/shipping.ts", """
import type { ManagerContactVO } from './contact'
export interface OriginNodeVO {
  warehouseCode: string
  manager: ManagerContactVO
}
export interface ShippingVO {
  carrier: string
  originNode: OriginNodeVO
}
""")
        _w(fe / "src/api/order.ts", """
import request from '@/utils/request'
import type { ShippingVO } from '@/types/shipping'
export interface OrderRespVO {
  id: number
  displayAmount: number
  shipping: ShippingVO
}
export function getOrderDetail() {
  return request<OrderRespVO>({ url: '/api/order/detail', method: 'get' })
}
""")
        for r in (be, fe):
            subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.email", "t@acme.test"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "init"], check=True)

        prof = load_profile(be, be / "docs/cotouch", repo_args=[f"web={fe}"], required=False)
        sib = siblings(be, prof)

        # 1. Edit ONLY 4th-level leaf `ManagerContactVO.mobile` -> `contactMobile`
        _w(be / "src/main/java/com/acme/trade/vo/ManagerContactVO.java", """
package com.acme.trade.vo;
public class ManagerContactVO {
    private String managerName;
    private String contactMobile;
}
""")
        inv_deep = scan(be, prof, sib, use_cache=False)
        sc_deep = run_shape_check(inv_deep)
        self.assertTrue(
            any(
                m["code"] == "TS_NESTED_FIELD_MISMATCH"
                and m["missingField"] == "shipping.originNode.manager.mobile"
                for m in sc_deep["mismatches"]
            ),
            sc_deep["mismatches"],
        )
        cd_deep = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(inv_deep))
        self.assertTrue(
            any(
                f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED"
                and f["severity"] == "HIGH"
                and "contact.ts" in f["missingFile"]
                and "mobile" in (f.get("brokenFields") or [])
                for f in cd_deep["findings"]
            ),
            cd_deep["findings"],
        )

        # 2. Edit ONLY `OrderDO.origAmt` -> `rawAmount` while MapStruct `@Mapping(source="origAmt", target="displayAmount")` is untouched
        _w(be / "src/main/java/com/acme/trade/entity/OrderDO.java", """
package com.acme.trade.entity;
import com.baomidou.mybatisplus.annotation.TableName;
@TableName("trade_order")
public class OrderDO {
    private Long id;
    private Integer rawAmount;
}
""")
        inv_ms = scan(be, prof, sib, use_cache=False)
        cd_ms = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(inv_ms))
        ms_hits = [f for f in cd_ms["findings"] if f["code"] == "MAPSTRUCT_MAPPING_BROKEN" and f["severity"] == "HIGH"]
        self.assertEqual(len(ms_hits), 1, cd_ms["findings"])
        self.assertIn("OrderConverter.java", ms_hits[0]["missingFile"])
        self.assertIn("OrderRespVO", ms_hits[0].get("downstreamVos") or [])

    def test_v331_stress_mybatis_table_prefix_cross_xml_include_and_evo_configs(self) -> None:
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import load_profile
        from cotouch.scan import build_code_graph_payload, scan

        repo = Path(self._tmp.name) / "ws_stress_mybatis_evo"
        _w(repo / "pom.xml", "<project/>")
        _w(repo / "src/main/resources/application.yml", """
mybatis-plus:
  global-config:
    db-config:
      table-prefix: oms_
""")
        # Entity WITHOUT @TableName — relies purely on `table-prefix: oms_` -> `oms_order_info`
        _w(repo / "src/main/java/com/acme/oms/entity/OrderInfo.java", """
package com.acme.oms.entity;
public class OrderInfo {
    private Long id;
    private String orderNo;
    private String legacyCol;
}
""")
        _w(repo / "src/main/java/com/acme/oms/mapper/OrderInfoMapper.java", """
package com.acme.oms.mapper;
import com.acme.oms.entity.OrderInfo;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
public interface OrderInfoMapper extends BaseMapper<OrderInfo> {
    OrderInfo selectOrderWithSharedCols(Long id);
}
""")
        _w(repo / "src/main/java/com/acme/oms/job/OrderTimeoutJob.java", """
package com.acme.oms.job;
import com.acme.oms.entity.OrderInfo;
import com.acme.oms.mapper.OrderInfoMapper;
import org.springframework.scheduling.annotation.Scheduled;

public class OrderTimeoutJob {
    private OrderInfoMapper orderInfoMapper;
    @Scheduled(fixedDelay = 60000)
    public void closeExpired() {
        orderInfoMapper.update(null, null);
    }
}
""")
        _w(repo / "src/main/resources/mapper/CommonSqlMapper.xml", """
<mapper namespace="com.acme.oms.mapper.CommonSqlMapper">
  <sql id="orderBaseCols">id, order_no, legacy_col</sql>
  <sql id="orderTableFrom">FROM oms_order_info</sql>
</mapper>
""")
        _w(repo / "src/main/resources/mapper/OrderInfoMapper.xml", """
<mapper namespace="com.acme.oms.mapper.OrderInfoMapper">
  <resultMap id="BaseResultMap" type="com.acme.oms.entity.OrderInfo">
    <id column="id" property="id"/>
    <result column="order_no" property="orderNo"/>
    <result column="legacy_col" property="legacyCol"/>
  </resultMap>
  <select id="selectOrderWithSharedCols" resultMap="BaseResultMap">
    SELECT <include refid="com.acme.oms.mapper.CommonSqlMapper.orderBaseCols"/>
    <include refid="com.acme.oms.mapper.CommonSqlMapper.orderTableFrom"/>
    WHERE id = #{id}
  </select>
</mapper>
""")
        # Evo co-change files: enum + config JSON dictionary + reconciliation script + noisy lockfile
        _w(repo / "src/main/java/com/acme/oms/enums/OrderStatusEnum.java", "package com.acme.oms.enums;\npublic enum OrderStatusEnum { INIT }\n")
        _w(repo / "src/main/resources/dict/biz_status.json", '{"INIT": "init"}\n')
        _w(repo / "scripts/finance_reconcile_dict.py", 'STATUSES = ["INIT"]\n')
        _w(repo / "package-lock.json", '{"lockfileVersion": 3}\n')

        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@acme.test"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

        # 5 paired commits touching enum + json dict + python script + noisy package-lock.json
        for idx in range(1, 6):
            _w(repo / "src/main/java/com/acme/oms/enums/OrderStatusEnum.java", f"package com.acme.oms.enums;\npublic enum OrderStatusEnum {{ INIT, S{idx} }}\n")
            _w(repo / "src/main/resources/dict/biz_status.json", f'{{"INIT": "init", "S{idx}": "s{idx}"}}\n')
            _w(repo / "scripts/finance_reconcile_dict.py", f'STATUSES = ["INIT", "S{idx}"]\n')
            _w(repo / "package-lock.json", f'{{"lockfileVersion": 3, "rev": {idx}}}\n')
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", f"add status S{idx}"], check=True)

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. `brief oms_order_info` discovers tableWriteChannels + OrderTimeoutJob bypass writer via `table-prefix: oms_`!
        br_tbl = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["oms_order_info"], cg=cg)
        self.assertTrue(br_tbl["tableWriteChannels"], br_tbl)
        ch = br_tbl["tableWriteChannels"][0]
        self.assertIn("oms_order_info", ch["tables"])
        self.assertTrue(
            any("OrderTimeoutJob" in str(w) for w in (ch.get("bypassAndAsyncWriters") or []) + (ch.get("normalWriters") or [])),
            ch,
        )

        # 2. Cross-XML `<include>` wires DEPENDS_ON edge and expands table reference `oms_order_info`!
        self.assertTrue(
            any(
                e["relation"] == "DEPENDS_ON"
                and "OrderInfoMapper.xml" in e["source"]
                and "CommonSqlMapper.xml" in e["target"]
                for e in cg["edges"]
            ),
            [e for e in cg["edges"] if e["source"].startswith("be:xml:")],
        )
        self.assertTrue(
            any(
                e["relation"] == "READS_TABLE"
                and "OrderInfoMapper.xml" in e["source"]
                and e["target"] == "db:table:oms_order_info"
                for e in cg["edges"]
            ),
            [e for e in cg["edges"] if e["source"].startswith("be:xml:")],
        )

        # 3. Removing `legacy_col` from shared `CommonSqlMapper.xml` triggers HIGH XML_INCLUDE_COLUMN_UNSYNCED!
        _w(repo / "src/main/resources/mapper/CommonSqlMapper.xml", """
<mapper namespace="com.acme.oms.mapper.CommonSqlMapper">
  <sql id="orderBaseCols">id, order_no, new_col</sql>
  <sql id="orderTableFrom">FROM oms_order_info</sql>
</mapper>
""")
        cg_x = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        cd_x = run_check_diff(repo, prof, repo / "docs/cotouch", cg_x)
        self.assertTrue(
            any(
                f["code"] == "XML_INCLUDE_COLUMN_UNSYNCED"
                and f["severity"] == "HIGH"
                and "legacy_col" in (f.get("brokenColumns") or [])
                for f in cd_x["findings"]
            ),
            cd_x["findings"],
        )

        # 4. Evo co-change recalls BOTH `biz_status.json` AND `scripts/finance_reconcile_dict.py`, while excluding `package-lock.json`!
        br_enum = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["OrderStatusEnum"], cg=cg)
        all_coupled_files = {c["file"] for c in (br_enum["mustCheckTouchpoints"] + br_enum["extendedTouchpoints"])}
        self.assertIn("src/main/resources/dict/biz_status.json", all_coupled_files, all_coupled_files)
        self.assertIn("scripts/finance_reconcile_dict.py", all_coupled_files, all_coupled_files)
        self.assertNotIn("package-lock.json", all_coupled_files)

    def test_v331_review_hardening_all_critical_and_important_edge_cases(self) -> None:
        from cotouch.audit import build_route_map, run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import load_profile, siblings
        from cotouch.scan import _extract_mybatis_table_prefixes, build_code_graph_payload, scan

        ws = Path(self._tmp.name) / "ws_review_harden"
        be = ws / "be"
        fe = be / "work=v2" / "fe"  # bare relative path containing `=` inside `be`!
        _w(be / "pom.xml", "<project/>")
        # I8: quartz tablePrefix MUST NOT hijack mybatis-plus table-prefix!
        _w(be / "src/main/resources/application.yml", """
spring:
  quartz:
    properties:
      org:
        quartz:
          jobStore:
            tablePrefix: QRTZ_
mybatis-plus:
  global-config:
    db-config:
      table-prefix: oms_
""")
        self.assertEqual(
            _extract_mybatis_table_prefixes([(be, [be / "src/main/resources/application.yml"])]),
            ["oms_"],
        )

        # C1 + C2 + I2: Custom meta-annotations (beanName AliasFor + 2-hop parent call arg + class-level route rename)
        _w(be / "src/main/java/com/acme/ann/AdminRestController.java", """
package com.acme.ann;
import org.springframework.web.bind.annotation.*;
import java.lang.annotation.*;

@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@RestController
@RequestMapping("/admin-api")
public @interface AdminRestController {
    String[] value() default {};
}
""")
        _w(be / "src/main/java/com/acme/ann/BeanNamedController.java", """
package com.acme.ann;
import org.springframework.core.annotation.AliasFor;
import org.springframework.web.bind.annotation.*;
import java.lang.annotation.*;

@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@RestController
@RequestMapping("/bean-api")
public @interface BeanNamedController {
    @AliasFor(annotation = RestController.class)
    String value() default "";
}
""")
        _w(be / "src/main/java/com/acme/ann/BillingAdminApi.java", """
package com.acme.ann;
import java.lang.annotation.*;

@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@AdminRestController("/billing")
public @interface BillingAdminApi {}
""")
        _w(be / "src/main/java/com/acme/vo/ItemRespVO.java", """
package com.acme.vo;
import com.fasterxml.jackson.annotation.JsonProperty;
public class ItemRespVO {
    private Long id;
    private String itemCode;
    private String title;
    private Integer status;
    private String extraUnused;
}
""")
        _w(be / "src/main/java/com/acme/entity/ItemDO.java", """
package com.acme.entity;
import com.fasterxml.jackson.annotation.JsonProperty;
public class ItemDO {
    private Long id;
    @JsonProperty("orig_code")
    private String origCode;
}
""")
        _w(be / "src/main/java/com/acme/convert/ItemConverter.java", """
package com.acme.convert;
import com.acme.entity.ItemDO;
import com.acme.vo.ItemRespVO;
import org.mapstruct.Mapper;
import org.mapstruct.Mapping;

@Mapper
public interface ItemConverter {
    @Mapping(source = "origCode", target = "itemCode")
    ItemRespVO toResp(ItemDO src);
}
""")
        _w(be / "src/main/java/com/acme/controller/BillingController.java", """
package com.acme.controller;
import com.acme.ann.BillingAdminApi;
import com.acme.vo.ItemRespVO;
import org.springframework.web.bind.annotation.*;

@BillingAdminApi
public class BillingController {
    @GetMapping("/items")
    public ItemRespVO listItems() { return new ItemRespVO(); }
}
""")
        _w(be / "src/main/java/com/acme/controller/BeanCtrl.java", """
package com.acme.controller;
import com.acme.ann.BeanNamedController;
import org.springframework.web.bind.annotation.*;

@BeanNamedController("customSpringBeanName")
public class BeanCtrl {
    @GetMapping("/ping")
    public String ping() { return "ok"; }
}
""")
        _w(be / "src/main/java/com/acme/controller/OrderAdminController.java", """
package com.acme.controller;
import com.acme.ann.AdminRestController;
import com.acme.vo.ItemRespVO;
import org.springframework.web.bind.annotation.*;

@AdminRestController("/v1/orders")
public class OrderAdminController {
    @GetMapping("/detail")
    public ItemRespVO detail() { return new ItemRespVO(); }
}
""")
        # C5: Shared XML with both `<sql>` and an unrelated `<select>`
        _w(be / "src/main/resources/mapper/SharedSqlMapper.xml", """
<mapper namespace="com.acme.mapper.SharedSqlMapper">
  <sql id="baseCols">id, item_code, status</sql>
  <select id="unrelatedPing">SELECT old_unused_col FROM oms_item</select>
</mapper>
""")
        _w(be / "src/main/resources/mapper/ItemMapper.xml", """
<mapper namespace="com.acme.mapper.ItemMapper">
  <resultMap id="BaseResultMap" type="com.acme.entity.ItemDO">
    <id column="id" property="id"/>
    <result column="item_code" property="itemCode"/>
    <result column="status" property="status"/>
    <result column="old_unused_col" property="oldUnusedCol"/>
  </resultMap>
  <select id="listAll" resultMap="BaseResultMap">
    SELECT <include refid="com.acme.mapper.SharedSqlMapper.baseCols"/> FROM oms_item
  </select>
</mapper>
""")

        # C3 + I3 + C4 + I4 + C6 + I6: Semicolon-free TS barrel, `/api/${MOD}/...` deferred const, `interface extends Omit<>`, `=>` arrow type, and unrelated destructuring
        _w(fe / "package.json", '{"name":"fe"}')
        _w(fe / "src/constants/paths.ts", """
export const MOD_PREFIX = 'billing'
export const ORDER_V1_BASE = '/admin-api/v1/orders'
export const ApiMap = {
  LIST: `/admin-api/${MOD_PREFIX}/items`
}
""")
        # Semicolon-free file with `export const` BEFORE `export * from` (C3!)
        _w(fe / "src/constants/index.ts", """
export const cfg = { a: 1 }
export * from './paths'
""")
        _w(fe / "src/types/base.ts", """
export interface BaseItemModel {
  id: number
  itemCode: string
  title: string
  status: number
  legacyField: string
}
""")
        _w(fe / "src/api/item.ts", """
import request from '@/utils/request'
import { MOD_PREFIX, ORDER_V1_BASE, ApiMap } from '@/constants'
import type { BaseItemModel } from '@/types/base'

const LIST_URL = ApiMap.LIST

// C4: interface extends Omit<> must NOT inherit legacyField!
export interface ItemSummary extends Omit<BaseItemModel, 'legacyField'> {
  status: number
}
// I4: arrow `=>` inside intersection must NOT truncate following property `title`!
export type ItemForm = Omit<BaseItemModel, 'legacyField'> & { onDone?: () => void; title: string }

export function fetchBillingItems() {
  return request<ItemSummary>({ url: `/admin-api/${MOD_PREFIX}/items`, method: 'get' })
}
export function fetchViaAlias() {
  return request<ItemForm>({ url: LIST_URL, method: 'get' })
}
export function fetchOrderDetail() {
  return request<ItemSummary>({ url: `${ORDER_V1_BASE}/detail`, method: 'get' })
}
export function fetchBeanPing() {
  return request<string>({ url: '/bean-api/ping', method: 'get' })
}
""")
        # C6: Vue page with unrelated destructuring `{ id, themeMode, collapsed } = useLayoutConfig()` must produce 0 UI heuristic FPs!
        _w(fe / "src/views/ItemView.vue", """
<template><div>{{ themeMode }}</div></template>
<script setup lang="ts">
import { fetchBillingItems } from '@/api/item'
const { id, themeMode, collapsed } = useLayoutConfig()
const load = async () => { await fetchBillingItems() }
</script>
""")

        for r in (be, fe):
            subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.email", "t@acme.test"], check=True)
            subprocess.run(["git", "-C", str(r), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "init"], check=True)

        # I1: Bare relative path containing `=` (`work=v2/fe`) resolves on disk cleanly!
        prof = load_profile(be, be / "docs/cotouch", repo_args=["work=v2/fe"], required=False)
        sib = siblings(be, prof)
        self.assertTrue(next(iter(sib.values()))["available"], sib)
        # I1: Missing explicit peer warning surfaces in route-map & shape-check coverage!
        prof_miss = load_profile(be, be / "docs/cotouch", repo_args=[str(ws / "does-not-exist")], required=False)
        inv_miss = scan(be, prof_miss, siblings(be, prof_miss), use_cache=False)
        rm_miss = build_route_map(inv_miss)
        sc_miss = run_shape_check(inv_miss)
        self.assertTrue(any("SIBLING_REPO_UNAVAILABLE" in w for w in rm_miss["coverage"]["warnings"]))
        self.assertTrue(any("SIBLING_REPO_UNAVAILABLE" in w for w in sc_miss["coverage"]["warnings"]))

        inv = scan(be, prof, sib, use_cache=False)
        ep_paths = {(ep["method"], ep["path"]) for ep in inv["endpoints"]}
        # I2: 2-hop @BillingAdminApi inherits `/admin-api/billing` + `/items`; @BeanNamedController ignores beanName!
        self.assertIn(("GET", "/admin-api/billing/items"), ep_paths, ep_paths)
        self.assertIn(("GET", "/bean-api/ping"), ep_paths, ep_paths)
        self.assertFalse(any("customSpringBeanName" in p for _, p in ep_paths), ep_paths)

        # C3 + I3: Semicolon-free barrel + `/admin-api/${MOD_PREFIX}/items` + `ApiMap.LIST` all matched with 0 orphans!
        sc = run_shape_check(inv, include_ui_heuristics=True)
        self.assertEqual(sc["orphanCalls"], [], sc["orphanCalls"])
        # C4 + I4 + C6: 0 mismatches (no inherited `legacyField`, no truncated `ItemForm`, no `themeMode`/`collapsed` FP!)
        self.assertEqual(sc["mismatches"], [], sc["mismatches"])

        # C1: Renaming class-level `@AdminRestController("/v1/orders")` -> `"/v2/orders"` triggers Rule 11 HIGH!
        _w(be / "src/main/java/com/acme/controller/OrderAdminController.java", """
package com.acme.controller;
import com.acme.ann.AdminRestController;
import com.acme.vo.ItemRespVO;
import org.springframework.web.bind.annotation.*;

@AdminRestController("/v2/orders")
public class OrderAdminController {
    @GetMapping("/detail")
    public ItemRespVO detail() { return new ItemRespVO(); }
}
""")
        # C5 (negative): Editing unrelated `<select>` in SharedSqlMapper.xml must NOT fire Rule 12!
        _w(be / "src/main/resources/mapper/SharedSqlMapper.xml", """
<mapper namespace="com.acme.mapper.SharedSqlMapper">
  <sql id="baseCols">id, item_code, status</sql>
  <select id="unrelatedPing">SELECT new_unused_col FROM oms_item</select>
</mapper>
""")
        # I7: Removing `@JsonProperty("orig_code") private String origCode;` triggers MapStruct HIGH!
        _w(be / "src/main/java/com/acme/entity/ItemDO.java", """
package com.acme.entity;
import com.fasterxml.jackson.annotation.JsonProperty;
public class ItemDO {
    private Long id;
    @JsonProperty("new_code")
    private String newCode;
}
""")
        # I7 (negative): Removing `extraUnused` from target VO `ItemRespVO` must NOT trigger false MapStruct break!
        _w(be / "src/main/java/com/acme/vo/ItemRespVO.java", """
package com.acme.vo;
public class ItemRespVO {
    private Long id;
    private String itemCode;
    private String title;
    private Integer status;
}
""")
        cd1 = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(scan(be, prof, sib, use_cache=False)))
        self.assertTrue(
            any(f["code"] == "BREAKING_API_ROUTE_CHANGE" and f["severity"] == "HIGH" and "/v1/orders/detail" in f["message"] for f in cd1["findings"]),
            cd1["findings"],
        )
        self.assertFalse(
            any(f["code"] in ("XML_INCLUDE_COLUMN_UNSYNCED", "XML_INCLUDE_FRAGMENT_CHANGED") for f in cd1["findings"]),
            cd1["findings"],
        )
        ms_f = [f for f in cd1["findings"] if f["code"] == "MAPSTRUCT_MAPPING_BROKEN"]
        self.assertEqual(len(ms_f), 1, ms_f)
        self.assertIn("ItemDO.java", ms_f[0]["editedFile"])

        # C5 (positive): Removing single-word column `status` inside `<sql id="baseCols">` DOES fire HIGH Rule 12!
        _w(be / "src/main/resources/mapper/SharedSqlMapper.xml", """
<mapper namespace="com.acme.mapper.SharedSqlMapper">
  <sql id="baseCols">id, item_code</sql>
  <select id="unrelatedPing">SELECT old_unused_col FROM oms_item</select>
</mapper>
""")
        cd2 = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(scan(be, prof, sib, use_cache=False)))
        self.assertTrue(
            any(
                f["code"] == "XML_INCLUDE_COLUMN_UNSYNCED"
                and f["severity"] == "HIGH"
                and "status" in (f.get("brokenColumns") or [])
                for f in cd2["findings"]
            ),
            cd2["findings"],
        )

    def test_vite_regex_env_3hop_gateway_and_spring_context_path(self) -> None:
        """Round-2 B1+B2: Vite escaped-slash regex, `[env.VITE_PROXY]` dynamic key, 3-hop Vite->Nginx->SCG, and Spring context-path."""
        from cotouch.audit import build_route_map
        from cotouch.check_diff import run_check_diff
        from cotouch.gateway import extract_gateway_rewrites, rewrite_url_candidates_rich
        from cotouch.scan import build_code_graph_payload, normalize_url

        ws = Path(self._tmp.name) / "r2_gw_3hop"
        be = ws / "svc-order"
        fe = ws / "fe-web"
        gw = ws / "api-gateway"
        be.mkdir(parents=True)
        fe.mkdir(parents=True)
        gw.mkdir(parents=True)

        _w(fe / ".env.development", "VITE_PROXY=/dyn-api\n")
        _w(fe / "vite.config.ts", r"""
import { defineConfig, loadEnv } from 'vite'
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd())
  return {
    server: {
      proxy: {
        '/custom-vite-api': {
          target: 'http://edge-nginx:8080',
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/custom-vite-api/, '/edge-gw'),
        },
        [env.VITE_PROXY]: {
          target: 'http://svc-order:8081',
          changeOrigin: true,
          rewrite: (path) => path.replace(new RegExp('^' + env.VITE_PROXY), ''),
        },
      },
    },
  }
})
""")
        _w(gw / "nginx.conf", """
server {
    location /edge-gw/ {
        proxy_pass http://scg-cluster/scg-gw/;
    }
}
""")
        _w(gw / "application.yml", """
spring:
  cloud:
    gateway:
      routes:
        - id: order-route
          uri: lb://svc-order
          predicates:
            - Path=/scg-gw/order-svc/**
          filters:
            - StripPrefix=2
""")
        _w(be / "src/main/resources/application.yml", """
server:
  port: 8081
  servlet:
    context-path: /order-ctx
""")
        _w(be / "src/main/java/com/acme/order/controller/OrderItemController.java", """
package com.acme.order.controller;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/items")
public class OrderItemController {
    @GetMapping("/list")
    public Object listItems() { return null; }
    @PostMapping("/sync")
    public Object syncItems() { return null; }
}
""")
        _w(fe / "src/api/item.ts", """
import request from './request'
export function fetchItems() {
  return request.get('/custom-vite-api/order-svc/order-ctx/items/list')
}
export function syncItems() {
  return request.post('/dyn-api/order-ctx/items/sync')
}
""")
        for repo_d in (be, fe, gw):
            git(repo_d, "init")
            git(repo_d, "config", "user.email", "t@t")
            git(repo_d, "config", "user.name", "t")
            git(repo_d, "add", "-A")
            git(repo_d, "commit", "-m", "init")

        # 1. Verify B1 (escaped-slash regex) and B2 ([env.VITE_PROXY]) extraction directly
        fe_rws = extract_gateway_rewrites([("fe-web", fe)])
        gw_rws = extract_gateway_rewrites([("api-gateway", gw)])
        fe_prefixes = {r.get("matchPrefix") for r in fe_rws}
        self.assertIn("/custom-vite-api", fe_prefixes, fe_rws)
        self.assertIn("/dyn-api", fe_prefixes, fe_rws)

        # 2. Verify 3-hop chain Vite -> Nginx -> SCG reaches `/order-ctx/items/list` with `svc-order` targetHint!
        rich = rewrite_url_candidates_rich(
            "/custom-vite-api/order-svc/order-ctx/items/list",
            fe_rws + gw_rws,
            [],
            normalize_url,
        )
        matched_3hop = [c for c in rich if c[0] == "/order-ctx/items/list"]
        self.assertTrue(matched_3hop, rich)
        self.assertTrue(any("svc-order" in h for h in matched_3hop[0][2]), matched_3hop)

        # 3. Full scan + route-map matches BOTH frontend calls (3-hop regex + dynamic env proxy) to context-path Spring routes
        prof = load_profile(be, be / "docs/cotouch", required=False)
        prof["siblingRepos"] = {
            "fe-web": {"path": "../fe-web", "srcBase": "src"},
            "api-gateway": {"path": "../api-gateway", "srcBase": ""},
        }
        sib = siblings(be, prof)
        inv = scan(be, prof, sib, use_cache=False)
        rm = build_route_map(inv)
        self.assertEqual(rm["summary"]["orphanFrontendCalls"], 0, rm["orphanFrontendCalls"])
        matched_paths = {e["path"] for e in rm["routes"] if e["frontendClients"]}
        self.assertIn("/order-ctx/items/list", matched_paths, rm["routes"])
        self.assertIn("/order-ctx/items/sync", matched_paths, rm["routes"])

        # 4. Rule 11 check-diff respects Spring `server.servlet.context-path` when a route is deleted
        _w(be / "src/main/java/com/acme/order/controller/OrderItemController.java", """
package com.acme.order.controller;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/items")
public class OrderItemController {
    @PostMapping("/sync")
    public Object syncItems() { return null; }
}
""")
        cd = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(scan(be, prof, sib, use_cache=False)))
        self.assertTrue(
            any(f["code"] == "BREAKING_API_ROUTE_CHANGE" and f["severity"] == "HIGH" and "/order-ctx/items/list" in f["message"] for f in cd["findings"]),
            cd["findings"],
        )

    def test_seven_repo_microservice_mesh_isolation_routers_and_registry_bridge(self) -> None:
        """Round-2 D1+D2+D3+C1+Mesh-Bridge: 7-repo cluster HTTP/RocketMQ isolation, FastAPI/Go routers, static gRPC, mesh->check-diff, Pinia & Proto breaks."""
        from cotouch.audit import discover_and_apply_mesh_registry, run_mesh_sync
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "r2_7repo_cluster"
        gw = ws / "api-gateway"
        svc_order = ws / "svc-order-java"
        svc_member = ws / "svc-member-java"
        svc_pay = ws / "svc-pay-go"
        svc_risk = ws / "svc-risk-python"
        fe_admin = ws / "fe-admin-vue3"
        fe_mall = ws / "fe-mall-h5"
        for d in (gw, svc_order, svc_member, svc_pay, svc_risk, fe_admin, fe_mall):
            d.mkdir(parents=True)

        # 1. api-gateway (SCG routes with service targetHints)
        _w(gw / "application.yml", """
spring:
  cloud:
    gateway:
      routes:
        - id: order-svc
          uri: lb://svc-order-java
          predicates:
            - Path=/gw/order/**
          filters:
            - StripPrefix=2
        - id: pay-svc
          uri: lb://svc-pay-go
          predicates:
            - Path=/gw/pay/**
          filters:
            - StripPrefix=2
        - id: risk-svc
          uri: lb://svc-risk-python
          predicates:
            - Path=/gw/risk/**
          filters:
            - StripPrefix=2
""")

        # 2. svc-order-java (GET /api/v1/list, POST /api/v1/create -> OrderCreateRespVO, RocketMQ :TAG_ORDER_CREATED, static gRPC client)
        _w(svc_order / "pom.xml", "<project><artifactId>svc-order-java</artifactId></project>\n")
        _w(svc_order / "src/main/java/com/acme/order/vo/OrderCreateRespVO.java", """
package com.acme.order.vo;
public class OrderCreateRespVO {
    private Long orderId;
    private String paySerialNo;
}
""")
        _w(svc_order / "src/main/java/com/acme/order/controller/OrderController.java", """
package com.acme.order.controller;
import com.acme.order.vo.OrderCreateRespVO;
import org.springframework.web.bind.annotation.*;
@RestController
@RequestMapping("/api/v1")
public class OrderController {
    @GetMapping("/list")
    public Object listOrders() { return null; }
    @PostMapping("/create")
    public OrderCreateRespVO createOrder() { return null; }
}
""")
        _w(svc_order / "src/main/java/com/acme/order/service/OrderDispatchService.java", """
package com.acme.order.service;
import org.springframework.stereotype.Service;
@Service
public class OrderDispatchService {
    private static final String BUS_TOPIC = "enterprise_bus_topic";
    private Object rocketMQTemplate;
    public void dispatch(Object channel) {
        rocketMQTemplate.convertAndSend(BUS_TOPIC + ":TAG_ORDER_CREATED", "ok");
        Object stub = PaymentServiceGrpc.newBlockingStub(channel);
    }
}
""")

        # 3. svc-member-java (RocketMQ same topic, 3 consumers: TAG_VIP_UPGRADE [unrelated], TAG_ORDER_CREATED||TAG_CANCEL [match], * [wildcard match])
        _w(svc_member / "pom.xml", "<project><artifactId>svc-member-java</artifactId></project>\n")
        _w(svc_member / "src/main/java/com/acme/member/mq/VipUpgradeConsumer.java", """
package com.acme.member.mq;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
@RocketMQMessageListener(topic = "enterprise_bus_topic", consumerGroup = "vip-group", selectorExpression = "TAG_VIP_UPGRADE")
public class VipUpgradeConsumer {
    public void onMessage(String msg) {}
}
""")
        _w(svc_member / "src/main/java/com/acme/member/mq/OrderPointsConsumer.java", """
package com.acme.member.mq;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
@RocketMQMessageListener(topic = "enterprise_bus_topic", consumerGroup = "points-group", selectorExpression = "TAG_ORDER_CREATED || TAG_ORDER_CANCEL")
public class OrderPointsConsumer {
    public void onMessage(String msg) {}
}
""")
        _w(svc_member / "src/main/java/com/acme/member/mq/BusAuditWildcardConsumer.java", """
package com.acme.member.mq;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
@RocketMQMessageListener(topic = "enterprise_bus_topic", consumerGroup = "audit-group", selectorExpression = "*")
public class BusAuditWildcardConsumer {
    public void onMessage(String msg) {}
}
""")

        # 4. svc-pay-go (Go Gin cross-file *gin.RouterGroup + /app-api/list collision trap + payment.proto + Go gRPC server)
        _w(svc_pay / "go.mod", "module acme.com/pay\ngo 1.22\n")
        _w(svc_pay / "proto/payment.proto", """
syntax = "proto3";
package acme.pay.v1;
service PaymentService {
  rpc Charge (ChargeRequest) returns (ChargeReply);
}
message ChargeRequest {
  string order_no = 1;
  string currency_code = 2;
}
message ChargeReply {
  string tx_id = 1;
}
""")
        _w(svc_pay / "internal/server.go", """
package internal
import "github.com/gin-gonic/gin"
func SetupRouter(r *gin.Engine) {
    r.GET("/app-api/list", ListPayments)
    refundGroup := r.Group("/internal/pay/refund")
    RegisterRefundRoutes(refundGroup)
}
func StartGrpc(s any, srv any) {
    RegisterPaymentServiceServer(s, srv)
}
""")
        _w(svc_pay / "internal/refund_routes.go", """
package internal
import "github.com/gin-gonic/gin"
func RegisterRefundRoutes(rg *gin.RouterGroup) {
    rg.POST("/submit", SubmitRefund)
}
""")

        # 5. svc-risk-python (FastAPI cross-file `app.include_router(eval_router, prefix="/risk/v2")`)
        _w(svc_risk / "pyproject.toml", "[project]\nname = 'svc-risk-python'\n")
        _w(svc_risk / "app/routers/evaluate.py", """
from fastapi import APIRouter
eval_router = APIRouter()

@eval_router.post("/evaluate")
def evaluate_risk():
    return {"ok": True}
""")
        _w(svc_risk / "app/main.py", """
from fastapi import FastAPI
from app.routers.evaluate import eval_router
app = FastAPI()
app.include_router(eval_router, prefix="/risk/v2")
""")

        # 6. fe-admin-vue3 (Pinia Setup Store + barrel `stores/index.ts` + OrderAdmin.vue consumer + UserProfile.vue unrelated consumer)
        _w(fe_admin / "package.json", '{"name": "fe-admin-vue3", "dependencies": {"vue": "^3.4.0", "pinia": "^2.1.0"}}')
        _w(fe_admin / "src/stores/order.ts", """
import { defineStore } from 'pinia'
import { ref } from 'vue'
export const useOrderStore = defineStore('order', () => {
  const pendingOrders = ref<string[]>([])
  const activeFilter = ref('all')
  function refreshOrders() { pendingOrders.value = [] }
  return { pendingOrders, activeFilter, refreshOrders }
})
""")
        _w(fe_admin / "src/stores/user.ts", """
import { defineStore } from 'pinia'
import { ref } from 'vue'
export const useUserStore = defineStore('user', () => {
  const displayName = ref('')
  function clear() { displayName.value = '' }
  return { displayName, clear }
})
""")
        _w(fe_admin / "src/stores/index.ts", """
export * from './order'
export * from './user'
""")
        _w(fe_admin / "src/views/OrderAdmin.vue", """
<script setup lang="ts">
import { useOrderStore } from '../stores'
const orderStore = useOrderStore()
function reload() { orderStore.refreshOrders() }
</script>
<template>
  <div>{{ orderStore.pendingOrders.length }}</div>
</template>
""")
        _w(fe_admin / "src/views/UserProfile.vue", """
<script setup lang="ts">
import { useUserStore } from '../stores'
const userStore = useUserStore()
const pendingOrders = []
</script>
<template>
  <div>{{ userStore.displayName }}</div>
</template>
""")

        # 7. fe-mall-h5 (calls all 3 microservices via api-gateway + consumes OrderCreateRespVO.paySerialNo)
        _w(fe_mall / "package.json", '{"name": "fe-mall-h5", "dependencies": {"vue": "^3.4.0"}}')
        _w(fe_mall / "src/api/mall.ts", """
import request from './http'
export interface OrderCreateRes {
  orderId: number
  paySerialNo: string
}
export function listMallOrders() {
  return request.get('/gw/order/api/v1/list')
}
export function createMallOrder(): Promise<OrderCreateRes> {
  return request.post<OrderCreateRes>('/gw/order/api/v1/create')
}
export function submitRefund() {
  return request.post('/gw/pay/internal/pay/refund/submit')
}
export function checkRisk() {
  return request.post('/gw/risk/risk/v2/evaluate')
}
""")

        for repo_d in (gw, svc_order, svc_member, svc_pay, svc_risk, fe_admin, fe_mall):
            git(repo_d, "init")
            git(repo_d, "config", "user.email", "t@t")
            git(repo_d, "config", "user.name", "t")
            git(repo_d, "add", "-A")
            git(repo_d, "commit", "-m", "init cluster repo")

        # --- Assertion A: 7-repo mesh sync (D1 HTTP isolation, D2 RocketMQ Tag isolation, D3 FastAPI/Go routers & static gRPC) ---
        mesh = run_mesh_sync(gw, [], auto_discover=True)
        self.assertEqual(mesh["summary"]["memberRepos"], 7, mesh["summary"])
        self.assertTrue((gw / ".cotouch/contract-registry.json").is_file())

        # D1: `/gw/order/api/v1/list` MUST link ONLY to `svc-order-java`, NEVER `svc-pay-go`'s `/app-api/list`!
        list_links = [lk for lk in mesh["crossRepoHttpLinks"] if lk["fromRepo"] == "fe-mall-h5" and lk["rawUrl"] == "/gw/order/api/v1/list"]
        self.assertEqual(len(list_links), 1, list_links)
        self.assertEqual(list_links[0]["toRepo"], "svc-order-java", list_links)

        # D3 routers: Go cross-file `/internal/pay/refund/submit` and FastAPI `/risk/v2/evaluate` both linked!
        provider_pairs = {(lk["toRepo"], lk["toEndpoint"]) for lk in mesh["crossRepoHttpLinks"]}
        self.assertIn(("svc-pay-go", "POST /internal/pay/refund/submit"), provider_pairs, provider_pairs)
        self.assertIn(("svc-risk-python", "POST /risk/v2/evaluate"), provider_pairs, provider_pairs)

        # D2: RocketMQ Tag isolation (`TAG_ORDER_CREATED` links to OrderPointsConsumer + wildcard BusAuditWildcardConsumer, NOT VipUpgradeConsumer)
        mq_edges = [ev for ev in mesh["crossRepoEventLinks"] if "enterprise_bus_topic" in ev["channel"]]
        self.assertTrue(mq_edges, mesh["crossRepoEventLinks"])
        sub_files = {s["file"] for ev in mq_edges for s in ev["subscribers"]}
        self.assertTrue(any("OrderPointsConsumer" in f for f in sub_files), sub_files)
        self.assertTrue(any("BusAuditWildcardConsumer" in f for f in sub_files), sub_files)
        self.assertFalse(any("VipUpgradeConsumer" in f for f in sub_files), sub_files)

        # D3 Java static gRPC factory: `PaymentServiceGrpc.newBlockingStub(channel)` links `svc-order-java` <-> `svc-pay-go`
        grpc_pay = [g for g in mesh["crossRepoGrpcLinks"] if g["service"] == "PaymentService"]
        self.assertEqual(len(grpc_pay), 1, mesh["crossRepoGrpcLinks"])
        self.assertEqual(grpc_pay[0]["clientRepo"], "svc-order-java", grpc_pay)
        self.assertEqual(grpc_pay[0]["serverRepo"], "svc-pay-go", grpc_pay)

        # --- Assertion B: mesh <-> check-diff auto-discovery (inherits gatewayRewrites WITHOUT `--peer ../api-gateway`) ---
        _w(svc_order / "src/main/java/com/acme/order/vo/OrderCreateRespVO.java", """
package com.acme.order.vo;
public class OrderCreateRespVO {
    private Long orderId;
    private String paymentSerialToken;
}
""")
        prof_ord = load_profile(svc_order, svc_order / "docs/cotouch", required=False)
        prof_ord["siblingRepos"] = {"fe-mall-h5": {"path": "../fe-mall-h5", "srcBase": "src"}}
        self.assertIsNone(discover_and_apply_mesh_registry(svc_order, prof_ord, has_explicit_peers=True, allow_parent_probe=False))
        reg_used = discover_and_apply_mesh_registry(svc_order, prof_ord, has_explicit_peers=True, allow_parent_probe=True)
        self.assertIsNotNone(reg_used)
        self.assertGreater(len(prof_ord.get("gatewayRewrites") or []), 0, prof_ord)
        sib_ord = siblings(svc_order, prof_ord)
        cd_ord = run_check_diff(svc_order, prof_ord, svc_order / "docs/cotouch", build_code_graph_payload(scan(svc_order, prof_ord, sib_ord, use_cache=False)))
        self.assertTrue(
            any(f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED" and f["severity"] == "HIGH" and "fe-mall-h5" in f["missingFile"] for f in cd_ord["findings"]),
            cd_ord["findings"],
        )

        # --- Assertion C: Pinia Setup Store deleted state/action -> HIGH STORE_MEMBER_REMOVED on OrderAdmin.vue (0 FP on UserProfile.vue) ---
        _w(fe_admin / "src/stores/order.ts", """
import { defineStore } from 'pinia'
import { ref } from 'vue'
export const useOrderStore = defineStore('order', () => {
  const activeFilter = ref('all')
  return { activeFilter }
})
""")
        prof_fe = load_profile(fe_admin, fe_admin / "docs/cotouch", required=False)
        cd_fe = run_check_diff(fe_admin, prof_fe, fe_admin / "docs/cotouch", build_code_graph_payload(scan(fe_admin, prof_fe, {}, use_cache=False)))
        st_breaks = [f for f in cd_fe["findings"] if f["code"] == "STORE_MEMBER_REMOVED" and f["severity"] == "HIGH"]
        self.assertEqual(len(st_breaks), 1, cd_fe["findings"])
        self.assertIn("OrderAdmin.vue", st_breaks[0]["missingFile"])
        self.assertFalse(any("UserProfile.vue" in f["missingFile"] for f in st_breaks), st_breaks)

        # --- Assertion D: `.proto` deleted field -> HIGH PROTO_CONTRACT_BREAKING_CHANGE across Go server & Java gRPC client (attached via explicit mesh registry!) ---
        _w(svc_pay / "proto/payment.proto", """
syntax = "proto3";
package acme.pay.v1;
service PaymentService {
  rpc Charge (ChargeRequest) returns (ChargeReply);
}
message ChargeRequest {
  string order_no = 1;
}
message ChargeReply {
  string tx_id = 1;
}
""")
        prof_pay = load_profile(svc_pay, svc_pay / "docs/cotouch", required=False)
        reg_pay = discover_and_apply_mesh_registry(
            svc_pay,
            prof_pay,
            explicit_registry=str(gw / ".cotouch/contract-registry.json"),
            has_explicit_peers=False,
        )
        self.assertIsNotNone(reg_pay)
        self.assertIn("svc-order-java", prof_pay.get("siblingRepos") or {}, prof_pay)
        sib_pay = siblings(svc_pay, prof_pay)
        cd_pay = run_check_diff(svc_pay, prof_pay, svc_pay / "docs/cotouch", build_code_graph_payload(scan(svc_pay, prof_pay, sib_pay, use_cache=False)))
        proto_breaks = [f for f in cd_pay["findings"] if f["code"] == "PROTO_CONTRACT_BREAKING_CHANGE" and f["severity"] == "HIGH"]
        broken_targets = {f["missingFile"] for f in proto_breaks}
        self.assertTrue(any("server.go" in t for t in broken_targets), proto_breaks)
        self.assertTrue(any("OrderDispatchService.java" in t for t in broken_targets), proto_breaks)

    def test_spring_aop_cross_class_pointcut_bean_subtype_and_method_precision(self) -> None:
        """Round-2 A1+A2+A3: Cross-class @Pointcut, bean(*Service), IService+ subtype tree, and method-level brief precision."""
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "r2_aop_precision"
        repo.mkdir()
        _w(repo / "src/main/java/com/acme/aop/CommonPointcuts.java", """
package com.acme.aop;
import org.aspectj.lang.annotation.Pointcut;
public class CommonPointcuts {
    @Pointcut("@annotation(com.acme.aop.AuditAction)")
    public void sharedOps() {}
}
""")
        _w(repo / "src/main/java/com/acme/aop/SharedOpsAspect.java", """
package com.acme.aop;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
@Aspect
public class SharedOpsAspect {
    @Before("com.acme.aop.CommonPointcuts.sharedOps()")
    public void logShared() {}
}
""")
        _w(repo / "src/main/java/com/acme/aop/BeanAndSubtypeAspect.java", """
package com.acme.aop;
import org.aspectj.lang.annotation.Around;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
@Aspect
public class BeanAndSubtypeAspect {
    @Around("bean(*OrderService)")
    public Object wrapBean() { return null; }
    @Before("execution(* com.acme.aop.IBaseOrderService+.*(..))")
    public void guardSubtype() {}
}
""")
        _w(repo / "src/main/java/com/acme/aop/CombinedAspect.java", """
package com.acme.aop;
import org.aspectj.lang.annotation.Around;
import org.aspectj.lang.annotation.Aspect;
@Aspect
public class CombinedAspect {
    @Around("@annotation(AuditAction)")
    public Object onMethodAudit() { return null; }
    @Around("@within(ClassLevelGuard)")
    public Object onClassGuard() { return null; }
}
""")
        _w(repo / "src/main/java/com/acme/aop/IBaseOrderService.java", """
package com.acme.aop;
public interface IBaseOrderService {
    void createOrder();
    String readOnlyGet();
}
""")
        _w(repo / "src/main/java/com/acme/aop/OrderService.java", """
package com.acme.aop;
import org.springframework.stereotype.Service;
@Service
public class OrderService implements IBaseOrderService {
    @CustomFieldTag
    private String internalNote;

    @AuditAction("create")
    @Transactional
    public void createOrder() {
        int x = 1;
    }

    public String readOnlyGet() {
        return internalNote;
    }
}
""")
        _w(repo / "src/main/java/com/acme/aop/GuardedWorker.java", """
package com.acme.aop;
import org.springframework.stereotype.Service;
@Service
@ClassLevelGuard
public class GuardedWorker {
    @AuditAction("mutate")
    public void mutate() { int y = 2; }

    public int inspect() { return 42; }
}
""")
        git(repo, "init")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "init aop r2")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        cg = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        adv_edges = [e for e in cg["edges"] if e["relation"] == "ADVISES"]

        # A1: Cross-class `CommonPointcuts.sharedOps()` wires SharedOpsAspect -> OrderService & GuardedWorker
        shared_tgts = {e["target"] for e in adv_edges if e["source"] == "be:class:SharedOpsAspect"}
        self.assertIn("be:class:OrderService", shared_tgts, adv_edges)
        self.assertIn("be:class:GuardedWorker", shared_tgts, adv_edges)

        # A2: `bean(*OrderService)` and `IBaseOrderService+.*(..)` both wire BeanAndSubtypeAspect -> OrderService
        bs_edges = [e for e in adv_edges if e["source"] == "be:class:BeanAndSubtypeAspect" and e["target"] == "be:class:OrderService"]
        self.assertEqual(len(bs_edges), 1, adv_edges)
        bs_pts = {ap["pointcut"] for ap in (bs_edges[0].get("advisedPoints") or [])}
        self.assertIn("bean:*OrderService", bs_pts, bs_edges)
        self.assertTrue(any("IBaseOrderService+" in p for p in bs_pts), bs_edges)

        # A3 (single method-level annotation): OrderService#createOrder sees @AuditAction; OrderService#readOnlyGet does NOT!
        br_create = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["OrderService#createOrder"], cg=cg)
        pts_create = {a["pointcut"] for a in br_create["invisibleChannels"]["aopAspects"]}
        self.assertIn("@AuditAction", pts_create, pts_create)

        br_ro = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["OrderService#readOnlyGet"], cg=cg)
        pts_ro = {a["pointcut"] for a in br_ro["invisibleChannels"]["aopAspects"]}
        self.assertNotIn("@AuditAction", pts_ro, pts_ro)

        # A3 (mixed aspect with BOTH @AuditAction and @within(ClassLevelGuard)):
        # GuardedWorker#inspect sees @ClassLevelGuard ONLY (never leaked @AuditAction); mutate sees BOTH!
        br_ins = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["GuardedWorker#inspect"], cg=cg)
        pts_ins = {a["pointcut"] for a in br_ins["invisibleChannels"]["aopAspects"]}
        self.assertIn("@ClassLevelGuard", pts_ins, pts_ins)
        self.assertNotIn("@AuditAction", pts_ins, pts_ins)

        br_mut = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["GuardedWorker#mutate"], cg=cg)
        pts_mut = {a["pointcut"] for a in br_mut["invisibleChannels"]["aopAspects"]}
        self.assertIn("@ClassLevelGuard", pts_mut, pts_mut)
        self.assertIn("@AuditAction", pts_mut, pts_mut)

        # A1 + check-diff Rule 10b: Removing `@AuditAction` from OrderService triggers HIGH AOP_ANNOTATION_REMOVED naming SharedOpsAspect!
        _w(repo / "src/main/java/com/acme/aop/OrderService.java", """
package com.acme.aop;
import org.springframework.stereotype.Service;
@Service
public class OrderService implements IBaseOrderService {
    @CustomFieldTag
    private String internalNote;

    @Transactional
    public void createOrder() {
        int x = 1;
    }

    public String readOnlyGet() {
        return internalNote;
    }
}
""")
        cd_aop = run_check_diff(repo, prof, repo / "docs/cotouch", build_code_graph_payload(scan(repo, prof, {}, use_cache=False)))
        self.assertTrue(
            any(f["code"] == "AOP_ANNOTATION_REMOVED" and f["severity"] == "HIGH" and "SharedOpsAspect" in f["message"] for f in cd_aop["findings"]),
            cd_aop["findings"],
        )

    def test_round2_senior_review_edge_cases(self) -> None:
        """Regression guard for Round-2 review findings: C1-C8 (untagged RocketMQ, negated AOP, Tier-3 mesh, .env backslash, curried Zustand, Go Register collision, zero-prefix FastAPI, cache parity)."""
        from cotouch.audit import run_mesh_sync
        from cotouch.check_diff import run_check_diff
        from cotouch.gateway import extract_gateway_rewrites
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "r2_review_edges"

        # 1. C4 + I1: `.env` backslash (`\1`, `\P`) + `.env.development` overrides `.env.production` + `const path = '/tmp'` must not break `(path) => path.replace(...)`
        fe_env = ws / "fe-env"
        fe_env.mkdir(parents=True)
        _w(fe_env / ".env.production", "VITE_BASE_API=https://prod.example.com\nWIN_DIR=C:\\Program\\1\\Files\n")
        _w(fe_env / ".env.development", "VITE_BASE_API=/dev-proxy\n")
        _w(fe_env / "vite.config.ts", r"""
const path = '/unused'
export default {
  server: {
    proxy: {
      [env.VITE_BASE_API]: {
        target: 'http://backend:8080',
        rewrite: (path) => path.replace(new RegExp('^' + env.VITE_BASE_API, 'i'), ''),
      },
    },
  },
}
""")
        rws_env = extract_gateway_rewrites([("fe-env", fe_env)])
        self.assertEqual([r["matchPrefix"] for r in rws_env], ["/dev-proxy"], rws_env)

        # 2. C1 (untagged RocketMQ + const selectorExpression) & C2 (negated AOP `!CommonPointcuts.excluded()`)
        mq_aop = ws / "svc-mq-aop"
        mq_aop.mkdir(parents=True)
        _w(mq_aop / "pom.xml", "<project><artifactId>svc-mq-aop</artifactId></project>\n")
        _w(mq_aop / "src/main/java/com/acme/mq/MqTags.java", """
package com.acme.mq;
public class MqTags {
    public static final String TAG_PAY = "TAG_PAY_OK";
}
""")
        _w(mq_aop / "src/main/java/com/acme/mq/PlainProducer.java", """
package com.acme.mq;
public class PlainProducer {
    private Object rocketMQTemplate;
    public void sendAll() {
        rocketMQTemplate.syncSend("PLAIN_BUS", "hello");
        rocketMQTemplate.convertAndSend("PAY_BUS:TAG_PAY_OK", "paid");
    }
}
""")
        _w(mq_aop / "src/main/java/com/acme/mq/PlainConsumer.java", """
package com.acme.mq;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
@RocketMQMessageListener(topic = "PLAIN_BUS", consumerGroup = "g1")
public class PlainConsumer {
    public void onMessage(String m) {}
}
""")
        _w(mq_aop / "src/main/java/com/acme/mq/ConstTagConsumer.java", """
package com.acme.mq;
import org.apache.rocketmq.spring.annotation.RocketMQMessageListener;
@RocketMQMessageListener(topic = "PAY_BUS", consumerGroup = "g2", selectorExpression = MqTags.TAG_PAY)
public class ConstTagConsumer {
    public void onMessage(String m) {}
}
""")
        _w(mq_aop / "src/main/java/com/acme/aop/NegPointcuts.java", """
package com.acme.aop;
import org.aspectj.lang.annotation.Pointcut;
public class NegPointcuts {
    @Pointcut("@annotation(com.acme.aop.ExcludedOp)")
    public void excludedOps() {}
}
""")
        _w(mq_aop / "src/main/java/com/acme/aop/SafeAspect.java", """
package com.acme.aop;
import org.aspectj.lang.annotation.Aspect;
import org.aspectj.lang.annotation.Before;
@Aspect
public class SafeAspect {
    @Before("execution(* com.acme.aop.IncludedSvc.*(..)) && !com.acme.aop.NegPointcuts.excludedOps()")
    public void guard() {}
}
""")
        _w(mq_aop / "src/main/java/com/acme/aop/IncludedSvc.java", """
package com.acme.aop;
public class IncludedSvc { public void run() {} }
""")
        _w(mq_aop / "src/main/java/com/acme/aop/ExcludedSvc.java", """
package com.acme.aop;
public class ExcludedSvc { @ExcludedOp public void skipMe() {} }
""")
        prof_m = load_profile(mq_aop, mq_aop / "docs/cotouch", required=False)
        inv_m = scan(mq_aop, prof_m, {}, use_cache=False)
        edges_m = inv_m["edges"]
        # C1: PlainConsumer handles `event:mq:PLAIN_BUS` published by PlainProducer; ConstTagConsumer handles `event:mq:PAY_BUS:TAG_PAY_OK`
        self.assertTrue(
            any(e["source"] == "be:class:PlainConsumer" and e["target"] == "event:mq:PLAIN_BUS" and e["relation"] == "HANDLES_EVENT" for e in edges_m),
            [e for e in edges_m if e["relation"] == "HANDLES_EVENT"],
        )
        self.assertTrue(
            any(e["source"] == "be:class:ConstTagConsumer" and e["target"] == "event:mq:PAY_BUS:TAG_PAY_OK" and e["relation"] == "HANDLES_EVENT" for e in edges_m),
            [e for e in edges_m if e["relation"] == "HANDLES_EVENT"],
        )
        # C2: SafeAspect advises IncludedSvc, NEVER ExcludedSvc!
        safe_tgts = {e["target"] for e in edges_m if e["source"] == "be:class:SafeAspect" and e["relation"] == "ADVISES"}
        self.assertIn("be:class:IncludedSvc", safe_tgts, safe_tgts)
        self.assertNotIn("be:class:ExcludedSvc", safe_tgts, safe_tgts)

        # 3. C6 (Go duplicate `Register` receiver methods: zero N^2 Cartesian explosion) + C7 (2-hop zero-prefix FastAPI) + C3 (Tier-3 mesh stripped FE -> unprefixed BE)
        cluster2 = ws / "cluster_c367"
        go_svc = cluster2 / "svc-go-multi"
        py_svc = cluster2 / "svc-py-chain"
        fe_plain = cluster2 / "fe-plain"
        for d in (go_svc, py_svc, fe_plain):
            d.mkdir(parents=True)
        _w(go_svc / "go.mod", "module acme.com/multi\ngo 1.22\n")
        _w(go_svc / "server.go", """
package main
import "github.com/gin-gonic/gin"
func Setup(r *gin.Engine) {
    orderH := NewOrderHandler()
    userH := NewUserHandler()
    og := r.Group("/orders")
    ug := r.Group("/users")
    orderH.Register(og)
    userH.Register(ug)
    r.GET("/plain/health", Health)
}
""")
        _w(go_svc / "order_h.go", """
package main
import "github.com/gin-gonic/gin"
type OrderHandler struct{}
func (h *OrderHandler) Register(rg *gin.RouterGroup) error {
    rg.GET("/list-orders", h.List)
    return nil
}
""")
        _w(go_svc / "user_h.go", """
package main
import "github.com/gin-gonic/gin"
type UserHandler struct{}
func (h *UserHandler) Register(rg *gin.RouterGroup) error {
    rg.GET("/list-users", h.List)
    return nil
}
""")
        _w(py_svc / "pyproject.toml", "[project]\nname='py-chain'\n")
        _w(py_svc / "app/sub.py", """
from fastapi import APIRouter
sub_router = APIRouter()
@sub_router.get("/ping")
def ping(): return {"ok": True}
""")
        _w(py_svc / "app/api.py", """
from fastapi import APIRouter
from .sub import sub_router
api_router = APIRouter()
api_router.include_router(sub_router)
""")
        _w(py_svc / "app/main.py", """
from fastapi import FastAPI
from app.api import api_router
app = FastAPI()
app.include_router(api_router, prefix="/v2/risk")
""")
        _w(fe_plain / "package.json", '{"name": "fe-plain"}')
        _w(fe_plain / "src/api.ts", """
import request from './http'
export const checkHealth = () => request.get('/dev-api/plain/health')
export const checkPy = () => request.get('/v2/risk/ping')
""")
        mesh2 = run_mesh_sync(cluster2 / "svc-go-multi", [], auto_discover=True)
        go_paths = {ep["path"] for ep in scan(go_svc, load_profile(go_svc, go_svc / "docs/cotouch", required=False), {}, use_cache=False)["endpoints"]}
        self.assertIn("/orders/list-orders", go_paths, go_paths)
        self.assertIn("/users/list-users", go_paths, go_paths)
        self.assertNotIn("/users/list-orders", go_paths, go_paths)
        self.assertNotIn("/orders/list-users", go_paths, go_paths)
        py_paths = {ep["path"] for ep in scan(py_svc, load_profile(py_svc, py_svc / "docs/cotouch", required=False), {}, use_cache=False)["endpoints"]}
        self.assertIn("/v2/risk/ping", py_paths, py_paths)
        linked_urls = {(lk["rawUrl"], lk["toEndpoint"]) for lk in mesh2["crossRepoHttpLinks"]}
        self.assertIn(("/dev-api/plain/health", "GET /plain/health"), linked_urls, linked_urls)
        self.assertIn(("/v2/risk/ping", "GET /v2/risk/ping"), linked_urls, linked_urls)

        # 4. C5: Curried TS Zustand `create<CartState>()((set) => ...)` + `(state: CartState) => state.clearCart` + standalone primary repo `DEPENDS_ON`
        fe_zu = ws / "fe-zustand"
        fe_zu.mkdir(parents=True)
        _w(fe_zu / "package.json", '{"name": "fe-zustand", "dependencies": {"react": "^18.0.0", "zustand": "^4.5.0"}}')
        _w(fe_zu / "src/stores/cart.ts", """
import { create } from 'zustand'
interface CartState { items: string[]; clearCart: () => void }
export const useCartStore = create<CartState>()(
  (set) => ({
    items: [],
    clearCart: () => set({ items: [] }),
  })
)
""")
        _w(fe_zu / "src/stores/index.ts", "export * from './cart'\n")
        _w(fe_zu / "src/CartPanel.tsx", """
import { useCartStore } from './stores'
export function CartPanel() {
  const clearCart = useCartStore((state: CartState) => state.clearCart)
  return clearCart
}
""")
        git(fe_zu, "init")
        git(fe_zu, "config", "user.email", "t@t")
        git(fe_zu, "config", "user.name", "t")
        git(fe_zu, "add", "-A")
        git(fe_zu, "commit", "-m", "init zustand")
        _w(fe_zu / "src/stores/cart.ts", """
import { create } from 'zustand'
interface CartState { items: string[] }
export const useCartStore = create<CartState>()(
  (set) => ({
    items: [],
  })
)
""")
        prof_zu = load_profile(fe_zu, fe_zu / "docs/cotouch", required=False)
        cd_zu = run_check_diff(fe_zu, prof_zu, fe_zu / "docs/cotouch", build_code_graph_payload(scan(fe_zu, prof_zu, {}, use_cache=False)))
        self.assertTrue(
            any(f["code"] == "STORE_MEMBER_REMOVED" and f["severity"] == "HIGH" and "CartPanel.tsx" in f["missingFile"] for f in cd_zu["findings"]),
            cd_zu["findings"],
        )

        # 5. Pre-release edge 1 (single-line compact TS interface), edge 2 (composable wrapper destructuring FP guard),
        #    edge 3 (mutually exclusive API prefix families `/api/v1/*` vs `/app-api/*` never cross-fallback without rewrite)
        from cotouch.contracts import analyze_ts_file
        from cotouch.gateway import prefix_families_compatible

        ts_compact = analyze_ts_file(
            "export interface ManagerContactVO { managerName: string; emergencyMobile: string }\n"
            "export const Schema = z.object({ aCode: z.string(), bFlag: z.boolean() })\n",
            "types/contact.ts",
            {"types/contact.ts"},
        )
        compact_names = {f["name"] for f in ts_compact["fields"]}
        self.assertTrue({"managerName", "emergencyMobile", "aCode", "bFlag"} <= compact_names, compact_names)

        ts_modal = analyze_ts_file(
            "<script setup lang='ts'>\n"
            "const { viewModel, refresh } = usePaymentVoucher()\n"
            "const { payVoucherUrl: imgUrl } = await getPaymentVoucher()\n"
            "</script>\n",
            "views/PaymentModal.vue",
            {"views/PaymentModal.vue"},
        )
        self.assertNotIn("viewModel", ts_modal["uiFields"], ts_modal["uiFields"])
        self.assertIn("payVoucherUrl", ts_modal["uiFields"], ts_modal["uiFields"])

        self.assertFalse(prefix_families_compatible("/api/v1/list", "/app-api/list", via_rewrite=None))
        self.assertFalse(prefix_families_compatible("/admin-api/orders", "/app-api/orders", via_rewrite=None))
        self.assertTrue(prefix_families_compatible("/dev-api/plain/health", "/plain/health", via_rewrite=None))
        self.assertTrue(prefix_families_compatible("/api/v1/list", "/app-api/list", via_rewrite="gateway(pay)"))

    def test_v350_issue4_mp_iservice_backticks_async_aftercommit_and_method_scoping(self) -> None:
        """Issue #4 regression: MP IService/BaseMapper XML-less writes, backtick XML tables, @Async/afterCommit bypass, and method-level CALLS_WRITE_SERVICE + api-impact scoping."""
        from cotouch.audit import build_route_map
        from cotouch.brief import build_brief
        from cotouch.query import run_query, run_writers_query
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "issue4_spring"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>issue4-demo</artifactId></project>\n")
        _w(ws / "src/main/resources/db/migration/V1__init.sql", (
            "CREATE TABLE orders (id BIGINT PRIMARY KEY, status INT);\n"
            "CREATE TABLE order_item (id BIGINT PRIMARY KEY, category_id BIGINT, status INT);\n"
            "CREATE TABLE order_daily_stats (id BIGINT PRIMARY KEY, order_id BIGINT);\n"
            "CREATE TABLE report_audit (id BIGINT PRIMARY KEY, summary VARCHAR(64));\n"
        ))

        # Entities
        _w(ws / "src/main/java/com/acme/entity/Order.java", (
            "package com.acme.entity;\n"
            "@TableName(\"`orders`\")\n"
            "public class Order { private Long id; private Integer status; }\n"
        ))
        _w(ws / "src/main/java/com/acme/entity/OrderItem.java", (
            "package com.acme.entity;\n"
            "@TableName(\"order_item\")\n"
            "public class OrderItem { private Long id; private Long categoryId; private Integer status; }\n"
        ))
        _w(ws / "src/main/java/com/acme/entity/OrderDailyStats.java", (
            "package com.acme.entity;\n"
            "@TableName(\"order_daily_stats\")\n"
            "public class OrderDailyStats { private Long id; private Long orderId; }\n"
        ))
        _w(ws / "src/main/java/com/acme/entity/ReportAudit.java", (
            "package com.acme.entity;\n"
            "@TableName(\"report_audit\")\n"
            "public class ReportAudit { private Long id; private String summary; }\n"
        ))

        # Mappers (OrderItemMapper.xml intentionally has ONLY <select>, zero <insert>/<update>/<delete>)
        _w(ws / "src/main/java/com/acme/mapper/OrderMapper.java", (
            "package com.acme.mapper;\n"
            "import com.acme.entity.Order;\n"
            "public interface OrderMapper extends BaseMapper<Order> { Order selectSummary(Long id); }\n"
        ))
        _w(ws / "src/main/java/com/acme/mapper/OrderItemMapper.java", (
            "package com.acme.mapper;\n"
            "import com.acme.entity.OrderItem;\n"
            "public interface OrderItemMapper extends BaseMapper<OrderItem> { java.util.List<OrderItem> selectByCat(Long categoryId); }\n"
        ))
        _w(ws / "src/main/resources/mapper/OrderItemMapper.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mapper namespace="com.acme.mapper.OrderItemMapper">\n'
            '  <select id="selectByCat" resultType="com.acme.entity.OrderItem">SELECT * FROM order_item WHERE category_id = #{categoryId}</select>\n'
            '</mapper>\n'
        ))
        _w(ws / "src/main/java/com/acme/mapper/OrderDailyStatsMapper.java", (
            "package com.acme.mapper;\n"
            "import com.acme.entity.OrderDailyStats;\n"
            "public interface OrderDailyStatsMapper extends BaseMapper<OrderDailyStats> {}\n"
        ))
        _w(ws / "src/main/java/com/acme/mapper/ReportAuditMapper.java", (
            "package com.acme.mapper;\n"
            "import com.acme.entity.ReportAudit;\n"
            "public interface ReportAuditMapper extends BaseMapper<ReportAudit> {}\n"
        ))
        # Scenario 2: Backtick-quoted MySQL table names in Mapper XML
        _w(ws / "src/main/java/com/acme/mapper/ProductMapper.java", (
            "package com.acme.mapper;\n"
            "public interface ProductMapper { int countUsedOrders(); int closeBacktickOrders(Long id); int countShopItems(); }\n"
        ))
        _w(ws / "src/main/resources/mapper/ProductMapper.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mapper namespace="com.acme.mapper.ProductMapper">\n'
            '  <select id="countUsedOrders" resultType="int">\n'
            '    SELECT COUNT(1)\n'
            '    FROM `orders` `o`\n'
            '    WHERE `o`.`status` = 2\n'
            '  </select>\n'
            '  <update id="closeBacktickOrders">\n'
            '    UPDATE `orders` SET `status` = 3 WHERE `id` = #{id}\n'
            '  </update>\n'
            '  <select id="countShopItems" resultType="int">\n'
            '    SELECT COUNT(1) FROM `shop`.`order_item` `oi`\n'
            '  </select>\n'
            '</mapper>\n'
        ))
        _w(ws / "src/main/java/com/acme/mapper/BacktickSelectOnlyMapper.java", (
            "package com.acme.mapper;\n"
            "public interface BacktickSelectOnlyMapper { int countUsedOrders(); }\n"
        ))
        _w(ws / "src/main/resources/mapper/BacktickSelectOnlyMapper.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mapper namespace="com.acme.mapper.BacktickSelectOnlyMapper">\n'
            '  <select id="countUsedOrders" resultType="int">\n'
            '    SELECT COUNT(1)\n'
            '    FROM `orders` `o`\n'
            '    WHERE `o`.`status` = 2\n'
            '  </select>\n'
            '</mapper>\n'
        ))

        # Scenario 1 + 3 + 4 Services
        _w(ws / "src/main/java/com/acme/service/OrderItemService.java", (
            "package com.acme.service;\n"
            "import com.acme.entity.OrderItem;\n"
            "public interface OrderItemService extends IService<OrderItem> {}\n"
        ))
        _w(ws / "src/main/java/com/acme/service/impl/OrderItemServiceImpl.java", (
            "package com.acme.service.impl;\n"
            "import com.acme.entity.OrderItem;\n"
            "import com.acme.mapper.OrderItemMapper;\n"
            "import com.acme.service.OrderItemService;\n"
            "@Service\n"
            "public class OrderItemServiceImpl\n"
            "    extends ServiceImpl<OrderItemMapper, OrderItem>\n"
            "    implements OrderItemService {}\n"
        ))
        _w(ws / "src/main/java/com/acme/service/OrderItemBatchService.java", (
            "package com.acme.service;\n"
            "import com.acme.entity.OrderItem;\n"
            "@Service\n"
            "public class OrderItemBatchService {\n"
            "  @Resource private OrderItemService orderItemService;\n"
            "  public void saveOnlyViaIService(OrderItem item) {\n"
            "    orderItemService.save(item);\n"
            "    orderItemService.saveBatch(java.util.List.of(item));\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/com/acme/service/OrderDailyStatsService.java", (
            "package com.acme.service;\n"
            "import com.acme.entity.Order;\n"
            "public interface OrderDailyStatsService { void buildDailyStatsAsync(Order order); }\n"
        ))
        _w(ws / "src/main/java/com/acme/service/impl/OrderDailyStatsServiceImpl.java", (
            "package com.acme.service.impl;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.entity.OrderDailyStats;\n"
            "import com.acme.mapper.OrderDailyStatsMapper;\n"
            "import com.acme.service.OrderDailyStatsService;\n"
            "@Service\n"
            "public class OrderDailyStatsServiceImpl implements OrderDailyStatsService {\n"
            "  @Resource private OrderDailyStatsMapper dailyStatsMapper;\n"
            "  @Async\n"
            "  public void buildDailyStatsAsync(Order order) {\n"
            "    OrderDailyStats stats = new OrderDailyStats();\n"
            "    dailyStatsMapper.insert(stats);\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/com/acme/service/OrderService.java", (
            "package com.acme.service;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.entity.OrderItem;\n"
            "public interface OrderService {\n"
            "  void create(OrderItem item);\n"
            "  void cleanup(Long categoryId);\n"
            "  void finishOrder(Long id);\n"
            "  void fixOrder();\n"
            "  Order getOrderSummary(Long id);\n"
            "}\n"
        ))
        _w(ws / "src/main/java/com/acme/service/impl/OrderServiceImpl.java", (
            "package com.acme.service.impl;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.entity.OrderItem;\n"
            "import com.acme.mapper.OrderMapper;\n"
            "import com.acme.mapper.OrderItemMapper;\n"
            "import com.acme.service.OrderService;\n"
            "import com.acme.service.OrderItemService;\n"
            "import com.acme.service.OrderDailyStatsService;\n"
            "@Service\n"
            "public class OrderServiceImpl implements OrderService {\n"
            "  @Resource private OrderMapper orderMapper;\n"
            "  @Resource private OrderItemService orderItemService;\n"
            "  @Resource private OrderItemMapper orderItemMapper;\n"
            "  @Resource private OrderDailyStatsService dailyStatsService;\n"
            "  public void create(OrderItem item) {\n"
            "    orderItemService.save(item);\n"
            "    orderItemService.updateById(item);\n"
            "    orderItemService.saveBatch(java.util.List.of(item));\n"
            "  }\n"
            "  public void cleanup(Long categoryId) {\n"
            "    LambdaUpdateWrapper<OrderItem> uw = new LambdaUpdateWrapper<>();\n"
            "    orderItemMapper.update(uw);\n"
            "  }\n"
            "  @Transactional\n"
            "  public void finishOrder(Long id) {\n"
            "    Order order = new Order();\n"
            "    orderMapper.updateById(order);\n"
            "    TransactionSynchronizationManager.registerSynchronization(\n"
            "      new TransactionSynchronization() {\n"
            "        @Override\n"
            "        public void afterCommit() {\n"
            "          dailyStatsService.buildDailyStatsAsync(order);\n"
            "        }\n"
            "      }\n"
            "    );\n"
            "  }\n"
            "  public void fixOrder() {\n"
            "    orderMapper.updateById(new Order());\n"
            "  }\n"
            "  public Order getOrderSummary(Long id) {\n"
            "    return orderMapper.selectSummary(id);\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/com/acme/service/UnrelatedReportService.java", (
            "package com.acme.service;\n"
            "import com.acme.entity.ReportAudit;\n"
            "import com.acme.mapper.ReportAuditMapper;\n"
            "@Service\n"
            "public class UnrelatedReportService {\n"
            "  @Resource private ReportAuditMapper reportAuditMapper;\n"
            "  public void fixReport() {\n"
            "    reportAuditMapper.insert(new ReportAudit());\n"
            "  }\n"
            "}\n"
        ))
        # Scenario 4: Read-only consumer & exact write consumer & multi-endpoint DevOpsController
        _w(ws / "src/main/java/com/acme/tool/OrderReadOnlyTool.java", (
            "package com.acme.tool;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.service.OrderService;\n"
            "@Component\n"
            "public class OrderReadOnlyTool {\n"
            "  @Resource private OrderService orderService;\n"
            "  public Order fetch(Long id) {\n"
            "    return orderService.getOrderSummary(id);\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/com/acme/tool/OrderExactWriteCaller.java", (
            "package com.acme.tool;\n"
            "import com.acme.service.OrderService;\n"
            "@Component\n"
            "public class OrderExactWriteCaller {\n"
            "  @Resource private OrderService orderService;\n"
            "  public void trigger(Long id) {\n"
            "    orderService.finishOrder(id);\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/com/acme/controller/DevOpsController.java", (
            "package com.acme.controller;\n"
            "import com.acme.service.OrderService;\n"
            "import com.acme.service.UnrelatedReportService;\n"
            "@RestController\n"
            "@RequestMapping(\"/dev/opt\")\n"
            "public class DevOpsController {\n"
            "  @Resource private OrderService orderService;\n"
            "  @Resource private UnrelatedReportService reportService;\n"
            "  @GetMapping(\"/fixOrders\")\n"
            "  public void fixOrders() { orderService.fixOrder(); }\n"
            "  @GetMapping(\"/fixReports\")\n"
            "  public void fixReports() { reportService.fixReport(); }\n"
            "  @PostMapping(\"/finishOrder\")\n"
            "  public void finishOrder(Long id) { orderService.finishOrder(id); }\n"
            "}\n"
        ))

        gdir = ws / "docs/cotouch"
        prof = load_profile(ws, gdir, required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. XML-less IService / BaseMapper generic writes
        w_item = run_writers_query(gdir, prof, "order_item", cg=cg)
        item_writer_syms = {x["entity"] for x in w_item["normalWriters"] + w_item["bypassAndAsyncWriters"]}
        self.assertIn("be:class:OrderServiceImpl", item_writer_syms, w_item)
        self.assertIn("be:class:OrderItemBatchService", item_writer_syms, w_item)

        # 2. Backtick-quoted SQL table names in MyBatis XML (`orders`, `shop`.`order_item`)
        xml_edges = [(e["source"], e["relation"], e["target"]) for e in inv["edges"] if e["source"].startswith("be:xml:")]
        self.assertTrue(
            any("ProductMapper" in s and r == "WRITES_TABLE" and t == "db:table:orders" for s, r, t in xml_edges),
            xml_edges,
        )
        self.assertTrue(
            any("ProductMapper" in s and r == "READS_TABLE" and t == "db:table:order_item" for s, r, t in xml_edges),
            xml_edges,
        )
        self.assertTrue(
            any("BacktickSelectOnlyMapper" in s and r == "READS_TABLE" and t == "db:table:orders" for s, r, t in xml_edges),
            xml_edges,
        )
        imp_orders = run_query(gdir, prof, impact="orders", code_graph=cg)
        imp_files = {x.get("file", "") for x in imp_orders.get("codeGraph", {}).get("neighbors", [])}
        self.assertTrue(any("ProductMapper.xml" in f for f in imp_files), imp_orders)
        self.assertTrue(any("BacktickSelectOnlyMapper.xml" in f for f in imp_files), imp_orders)

        # 3. @Async & TransactionSynchronization.afterCommit() deferred write channels
        w_stats = run_writers_query(gdir, prof, "order_daily_stats", cg=cg)
        bypass_by_sym = {x["entity"]: x for x in w_stats["bypassAndAsyncWriters"]}
        self.assertIn("be:class:OrderDailyStatsServiceImpl", bypass_by_sym, w_stats)
        self.assertEqual(bypass_by_sym["be:class:OrderDailyStatsServiceImpl"]["bypassKind"], "async_method")
        self.assertIn("be:class:OrderServiceImpl", bypass_by_sym, w_stats)
        self.assertEqual(bypass_by_sym["be:class:OrderServiceImpl"]["bypassKind"], "after_commit")

        brief_res = build_brief(ws, prof, gdir, {}, ["OrderServiceImpl"], cg=cg)
        brief_all_files = {
            tp.get("file", "")
            for tp in (brief_res.get("mustCheckTouchpoints") or []) + (brief_res.get("extendedTouchpoints") or [])
        }
        self.assertTrue(any("OrderDailyStatsService" in f for f in brief_all_files), brief_all_files)

        # 4a. Method-level CALLS_WRITE_SERVICE filtering (OrderReadOnlyTool excluded; OrderExactWriteCaller kept as EXACT)
        w_orders = run_writers_query(gdir, prof, "orders", cg=cg)
        all_order_writers = {x["entity"]: x for x in w_orders["normalWriters"] + w_orders["bypassAndAsyncWriters"]}
        self.assertNotIn("be:class:OrderReadOnlyTool", all_order_writers, w_orders)
        self.assertIn("be:class:OrderExactWriteCaller", all_order_writers, w_orders)
        self.assertEqual(all_order_writers["be:class:OrderExactWriteCaller"]["confidence"], "EXACT")
        self.assertIn("finishOrder", all_order_writers["be:class:OrderExactWriteCaller"].get("calledMethods", []))

        # 4b. Method-level api-impact scoping on multi-endpoint DevOpsController
        rm = build_route_map(inv, include_unused=True)
        by_path = {r["path"]: r for r in rm["routes"]}
        fix_orders = by_path["/dev/opt/fixOrders"]
        fix_reports = by_path["/dev/opt/fixReports"]
        finish_ep = by_path["/dev/opt/finishOrder"]

        self.assertIn("orders", fix_orders["writeTables"], fix_orders)
        self.assertNotIn("report_audit", fix_orders["writeTables"], fix_orders)
        self.assertNotIn("UnrelatedReportService", fix_orders["services"], fix_orders)

        self.assertIn("report_audit", fix_reports["writeTables"], fix_reports)
        self.assertNotIn("orders", fix_reports["writeTables"], fix_reports)
        self.assertNotIn("OrderServiceImpl", fix_reports["services"], fix_reports)

        self.assertIn("orders", finish_ep["writeTables"], finish_ep)
        self.assertIn("order_daily_stats", finish_ep["writeTables"], finish_ep)
        self.assertTrue(any("OrderDailyStatsServiceImpl" in b for b in finish_ep["bypassWriters"]), finish_ep)

    def test_v350_issue5_uniapp_preset_pages_json_ignores_and_request_wrappers(self) -> None:
        """Issue #5 regression: uni-app preset/doctor (no jvm-spring FP), default ignore unpackage/uni_modules, pages.json subPackages + uni.navigateTo, and uni.request wrapper tracing."""
        from cotouch.assist import run_doctor
        from cotouch.audit import build_route_map
        from cotouch.cli import main as cli_main

        ws = Path(self._tmp.name) / "issue5_uniapp_ws"
        be = ws / "acme-backend"
        uni = ws / "acme-uniapp"
        be.mkdir(parents=True)
        uni.mkdir(parents=True)

        # Spring Boot backend sibling
        _w(be / "pom.xml", "<project><artifactId>acme-backend</artifactId></project>\n")
        _w(be / "src/main/java/com/acme/controller/OrderController.java", (
            "package com.acme.controller;\n"
            "@RestController\n"
            "@RequestMapping(\"/order\")\n"
            "public class OrderController {\n"
            "  @PostMapping(\"/endOrder\")\n"
            "  public String endOrder() { return \"ok\"; }\n"
            "  @GetMapping(\"/endOrderTip\")\n"
            "  public String getOrderTip() { return \"ok\"; }\n"
            "  @PostMapping(\"/uploadProof\")\n"
            "  public String uploadProof() { return \"ok\"; }\n"
            "  @PostMapping(\"/customHook\")\n"
            "  public String customHook() { return \"ok\"; }\n"
            "}\n"
        ))

        # uni-app frontend (HBuilderX root layout with JSONC pages.json, subPackages, tabBar, unpackage/, uni_modules/)
        _w(uni / "manifest.json", '{"name": "acme-uniapp", "appid": "__UNI__ACME001"}\n')
        _w(uni / "pages.json", (
            "// uni-app pages config with JSONC comments & trailing comma\n"
            "{\n"
            "  \"pages\": [\n"
            "    { \"path\": \"pages/login/login\", \"style\": { \"navigationBarTitleText\": \"Login\" } },\n"
            "    { \"path\": \"pages/home/home\", \"style\": { \"navigationBarTitleText\": \"Home\" } },\n"
            "  ],\n"
            "  \"subPackages\": [\n"
            "    {\n"
            "      \"root\": \"pages-order\",\n"
            "      \"pages\": [\n"
            "        // #ifdef MP-WEIXIN\n"
            "        { \"path\": \"detail/detail\", \"style\": { \"navigationBarTitleText\": \"Order Detail\" } },\n"
            "        { \"path\": \"map/map\", \"style\": { \"navigationBarTitleText\": \"Order Map\" } },\n"
            "        // #endif\n"
            "      ]\n"
            "    }\n"
            "  ],\n"
            "  \"tabBar\": {\n"
            "    \"list\": [\n"
            "      { \"pagePath\": \"pages/home/home\", \"text\": \"Home\" }\n"
            "    ]\n"
            "  }\n"
            "}\n"
        ))
        # Build artifacts & third-party plugins (including Android Kotlin UTS code that previously triggered jvm-spring FP)
        _w(uni / "unpackage/cache/wgt/__UNI__ACME001/app-service.js", (
            "const status = 1; if (status == 2) { tryLock(); defineStore('fake'); }\n"
        ))
        _w(uni / "unpackage/resources/__UNI__ACME001/www/view.umd.min.js", "function bundled(){}\n")
        _w(uni / "uni_modules/uview-ui/utssdk/app-android/NativeBridge.kt", (
            "package uts.sdk.modules.uview\nclass NativeBridge { fun ping() = 1 }\n"
        ))

        # Common Promise wrapper around uni.request (Hipple's exact pattern)
        _w(uni / "common/request.js", (
            "const baseUrl = 'https://api.example.com'\n"
            "function getRequest(url, data) { return request(url, data, 'GET') }\n"
            "function postRequest(url, data) { return request(url, JSON.stringify(data), 'POST') }\n"
            "function postRequestForm(url, data) { return request(url, data, 'POST', true) }\n"
            "function putRequest(url, data) { return request(url, data, 'PUT') }\n"
            "function deleteRequest(url, data) { return request(url, data, 'DELETE') }\n"
            "function request(url, data, method, isForm) {\n"
            "  return new Promise((resolve, reject) => {\n"
            "    uni.request({\n"
            "      url: baseUrl + url,\n"
            "      data,\n"
            "      method,\n"
            "      success: (res) => resolve(res.data),\n"
            "      fail: reject\n"
            "    })\n"
            "  })\n"
            "}\n"
            "export { getRequest, postRequest, postRequestForm, putRequest, deleteRequest, request }\n"
        ))
        _w(uni / "api/order.js", (
            "import { getRequest, postRequestForm } from '@/common/request.js'\n"
            "export function endOrder(data) {\n"
            "  return postRequestForm('/order/endOrder', data)\n"
            "}\n"
            "export function getOrderTip(data) {\n"
            "  return getRequest('/order/endOrderTip', data)\n"
            "}\n"
        ))
        _w(uni / "api/file.js", (
            "export function uploadProof(filePath) {\n"
            "  return uni.uploadFile({ url: baseUrl + '/order/uploadProof', filePath, name: 'file' })\n"
            "}\n"
            "export function sendCustomHook(data) {\n"
            "  return this.$postCustom('/order/customHook', data)\n"
            "}\n"
        ))
        _w(uni / "pages/login/login.vue", "<template><view>Login</view></template>\n<script>export default {}</script>\n")
        _w(uni / "pages/home/home.vue", (
            "<template><view>Home</view></template>\n"
            "<script>\n"
            "export default {\n"
            "  methods: {\n"
            "    openDetail(id) {\n"
            "      uni.$emit('order:selected', id)\n"
            "      uni.setStorage({ key: 'last_order_id', data: id })\n"
            "      uni.navigateTo({ url: `/pages-order/detail/detail?id=${id}` })\n"
            "    }\n"
            "  }\n"
            "}\n"
            "</script>\n"
        ))
        _w(uni / "pages-order/detail/detail.vue", (
            "<template><view>Detail</view></template>\n"
            "<script>\n"
            "import { endOrder, getOrderTip } from '@/api/order.js'\n"
            "export default {\n"
            "  onLoad() {\n"
            "    uni.$on('order:selected', () => getOrderTip({}))\n"
            "    uni.getStorage({ key: 'last_order_id' })\n"
            "  },\n"
            "  methods: { submit() { return endOrder({ id: 1 }) } }\n"
            "}\n"
            "</script>\n"
        ))
        _w(uni / "pages-order/map/map.nvue", "<template><view>Map</view></template>\n<script>export default {}</script>\n")

        # 1. Doctor must identify uni-app (NOT jvm-spring even with sibling Spring repo & uni_modules/*.kt)
        doc = run_doctor(uni, uni / "docs/cotouch")
        self.assertIn("uni-app", doc["detectedStacks"], doc)
        self.assertNotIn("jvm-spring", doc["detectedStacks"], doc)
        self.assertNotIn("spring-mybatis", doc["detectedStacks"], doc)
        self.assertEqual(doc["recommendedPreset"], "uni-app", doc)

        # 2. Standalone uni-app scan: ignores unpackage/uni_modules, parses pages.json + subPackages + NAVIGATES_TO + uni.$emit/setStorage
        prof_uni = load_profile(uni, uni / "docs/cotouch", required=False)
        inv_uni = scan(uni, prof_uni, {}, use_cache=False)
        self.assertFalse(any("unpackage/" in r or "uni_modules/" in r for r in inv_uni["primaryRels"]), inv_uni["primaryRels"])
        self.assertEqual(
            set(inv_uni["feRoutes"].keys()),
            {"/pages/login/login", "/pages/home/home", "/pages-order/detail/detail", "/pages-order/map/map"},
            inv_uni["feRoutes"],
        )
        self.assertEqual(inv_uni["feRoutes"]["/pages-order/detail/detail"]["viewFile"], "pages-order/detail/detail.vue")
        self.assertEqual(inv_uni["feRoutes"]["/pages-order/map/map"]["viewFile"], "pages-order/map/map.nvue")
        self.assertTrue(inv_uni["feRoutes"]["/pages/home/home"].get("isTabBar"))

        edge_triples = {(e["source"], e["relation"], e["target"]) for e in inv_uni["edges"]}
        self.assertIn(("route:/pages-order/detail/detail", "RENDERS_VIEW", "be:ts:pages-order/detail/detail.vue"), edge_triples)
        self.assertIn(("be:ts:pages/home/home.vue", "NAVIGATES_TO", "route:/pages-order/detail/detail"), edge_triples)
        self.assertIn(("be:ts:api/order.js", "CALLS_HTTP", "api:POST /order/endOrder"), edge_triples)
        self.assertIn(("be:ts:api/order.js", "CALLS_HTTP", "api:GET /order/endOrderTip"), edge_triples)
        self.assertTrue(any(r == "PUBLISHES_EVENT" and "order:selected" in t for _, r, t in edge_triples), edge_triples)
        self.assertTrue(any(r == "HANDLES_EVENT" and "order:selected" in t for _, r, t in edge_triples), edge_triples)
        self.assertTrue(any(r == "WRITES_STORAGE" and "last_order_id" in t for _, r, t in edge_triples), edge_triples)
        self.assertTrue(any(r == "CACHES_KEY" and "last_order_id" in t for _, r, t in edge_triples), edge_triples)

        # 3. Cross-repo route-map (`--root <spring-backend> --peer <uni-app>`) + custom profile frontendRequestHelpers
        prof_be = load_profile(be, be / "docs/cotouch", [str(uni)], required=False)
        prof_be["frontendRequestHelpers"] = {"$postCustom": {"method": "POST", "urlArg": 0}}
        sib_be = siblings(be, prof_be)
        inv_be = scan(be, prof_be, sib_be, use_cache=False)
        rm = build_route_map(inv_be, include_unused=True)
        by_ep = {f"{r['method']} {r['path']}": r for r in rm["routes"]}
        self.assertEqual(by_ep["POST /order/endOrder"]["status"], "MATCHED", by_ep)
        self.assertEqual(by_ep["GET /order/endOrderTip"]["status"], "MATCHED", by_ep)
        self.assertEqual(by_ep["POST /order/uploadProof"]["status"], "MATCHED", by_ep)
        self.assertEqual(by_ep["POST /order/customHook"]["status"], "MATCHED", by_ep)
        self.assertTrue(
            any("pages-order/detail/detail.vue" in u for u in by_ep["POST /order/endOrder"]["frontendUiConsumers"]),
            by_ep["POST /order/endOrder"],
        )
        # Sibling pages.json routes should also be populated in cross-repo scan
        self.assertIn("/pages-order/detail/detail", inv_be["feRoutes"], inv_be["feRoutes"])
        self.assertEqual(
            rm["coverage"]["frontendApiFilesWithCalls"],
            rm["coverage"]["frontendApiFilesScanned"],
            rm["coverage"],
        )
        self.assertGreaterEqual(rm["coverage"]["frontendApiFilesScanned"], 2, rm["coverage"])

        # 4. `init --preset auto` selects `uni-app` and writes pages.json/manifest.json into monitoredFiles
        rc_init = cli_main(["init", "--root", str(uni), "--preset", "auto"])
        self.assertEqual(rc_init, 0)
        created_prof = json.loads((uni / "docs/cotouch/_meta/project-profile.json").read_text(encoding="utf-8"))
        self.assertEqual(created_prof["preset"], "uni-app")
        self.assertIn("pages.json", created_prof["monitoredFiles"])
        self.assertIn("pages-order", created_prof["monitoredDirs"])

    def test_v360_p0_bfs_interleaving_evidence_boost_and_top_k_diversity(self) -> None:
        from cotouch.brief import _apply_top_k_role_diversity, build_brief
        from cotouch.query import build_traversal_index, expand_smart_bfs, rank_coupled_files

        # 1. Channel-bucket BFS interleaving prevents 25 structural neighbors from starving hop-2 async/HTTP neighbors
        nodes: dict[str, dict[str, Any]] = {
            "be:class:OrderService": {"file": "src/OrderService.java", "role": "service"},
            "be:class:OrderHelper": {"file": "src/OrderHelper.java", "role": "service"},
            "be:class:OrderMqConsumer": {"file": "src/OrderMqConsumer.java", "role": "job"},
            "event:mq:order.paid": {"file": "", "role": "event", "channelKey": "order.paid"},
            "api:POST /orders/pay": {"file": "src/OrderController.java", "role": "endpoint"},
            "fe:web:api/order.ts": {"file": "web:api/order.ts", "role": "fe_api"},
        }
        edges: list[dict[str, Any]] = [
            {"source": "be:class:OrderService", "target": "be:class:OrderHelper", "relation": "DEPENDS_ON", "confidence": "EXTRACTED"},
            {"source": "be:class:OrderHelper", "target": "event:mq:order.paid", "relation": "PUBLISHES_EVENT", "confidence": "EXTRACTED"},
            {"source": "be:class:OrderMqConsumer", "target": "event:mq:order.paid", "relation": "HANDLES_EVENT", "confidence": "EXTRACTED"},
            {"source": "api:POST /orders/pay", "target": "be:class:OrderHelper", "relation": "HANDLED_BY", "confidence": "EXTRACTED"},
            {"source": "fe:web:api/order.ts", "target": "api:POST /orders/pay", "relation": "CALLS_HTTP", "confidence": "EXTRACTED"},
        ]
        for i in range(25):
            nid = f"be:class:OrderSubHelper{i:02d}"
            nodes[nid] = {"file": f"src/OrderSubHelper{i:02d}.java", "role": "vo"}
            edges.append({"source": "be:class:OrderHelper", "target": nid, "relation": "USES_CONTRACT", "confidence": "EXTRACTED"})

        t_idx = build_traversal_index({"nodes": nodes, "edges": edges})
        seen = expand_smart_bfs(t_idx, ["be:class:OrderService"], depth=2, hop2_cap=10)
        self.assertIn("be:class:OrderMqConsumer", seen, f"MQ consumer starved under hop2_cap: {seen}")
        self.assertIn("fe:web:api/order.ts", seen, f"FE API caller starved under hop2_cap: {seen}")

        # 2. Multi-channel confirmed-evidence context boost outranks plain single-channel peer
        ev_nodes = {
            "be:class:PayService": {"file": "src/PayService.java", "role": "service"},
            "be:class:PayPlainPeer": {"file": "src/PayPlainPeer.java", "role": "service"},
            "be:class:PayMultiChanPeer": {"file": "src/PayMultiChanPeer.java", "role": "service"},
            "db:table:pay_order": {"file": "", "role": "table"},
            "cache:pay:status": {"file": "", "role": "cache", "channelKey": "pay:status"},
            "event:spring:PayDoneEvent": {"file": "", "role": "event", "channelKey": "PayDoneEvent"},
        }
        ev_edges = [
            {"source": "be:class:PayService", "target": "be:class:PayPlainPeer", "relation": "DEPENDS_ON", "confidence": "EXTRACTED"},
            {"source": "be:class:PayService", "target": "be:class:PayMultiChanPeer", "relation": "DEPENDS_ON", "confidence": "EXTRACTED"},
            {"source": "be:class:PayService", "target": "db:table:pay_order", "relation": "WRITES_TABLE", "confidence": "EXTRACTED"},
            {"source": "be:class:PayMultiChanPeer", "target": "db:table:pay_order", "relation": "WRITES_TABLE", "confidence": "EXTRACTED"},
            {"source": "be:class:PayService", "target": "cache:pay:status", "relation": "EVICTS_KEY", "confidence": "EXTRACTED"},
            {"source": "be:class:PayMultiChanPeer", "target": "cache:pay:status", "relation": "CACHES_KEY", "confidence": "EXTRACTED"},
            {"source": "be:class:PayService", "target": "event:spring:PayDoneEvent", "relation": "PUBLISHES_EVENT", "confidence": "EXTRACTED"},
            {"source": "be:class:PayMultiChanPeer", "target": "event:spring:PayDoneEvent", "relation": "HANDLES_EVENT", "confidence": "EXTRACTED"},
        ]
        ev_tidx = build_traversal_index({"nodes": ev_nodes, "edges": ev_edges})
        ranked = rank_coupled_files(ev_tidx, ["be:class:PayService"], seed_files={"src/PayService.java"})
        must_by_file = {it["file"]: it for it in ranked["mustCheck"]}
        self.assertEqual(ranked["mustCheck"][0]["file"], "src/PayMultiChanPeer.java", ranked["mustCheck"])
        self.assertGreaterEqual(must_by_file["src/PayMultiChanPeer.java"].get("evidenceChannels", 0), 3)

        # 3. Top-10 local role diversity promotes distinct cross-layer role without touching #1 or losing evicted VO
        must_in = [{"entity": "be:class:MainService", "file": "src/MainService.java", "role": "service", "hop": 1, "via": "DEPENDS_ON", "rrfScore": 0.05}]
        for i in range(5):
            must_in.append({"entity": f"be:class:ItemVO{i}", "file": f"src/ItemVO{i}.java", "role": "vo", "hop": 2, "via": "USES_CONTRACT", "rrfScore": 0.030 - i * 0.001})
        ext_in = [
            {"entity": "be:xml:ItemMapper.xml", "file": "res/ItemMapper.xml", "role": "mapper_xml", "hop": 2, "via": "BINDS_XML", "rrfScore": 0.024},
            {"entity": "fe:web:views/Item.vue", "file": "web:views/Item.vue", "role": "fe_view", "hop": 2, "via": "<-FE_IMPORTS", "rrfScore": 0.023},
        ]
        div_must, div_ext = _apply_top_k_role_diversity(must_in, ext_in, max_same_role=4, max_swaps=2)
        self.assertEqual(div_must[0]["file"], "src/MainService.java")
        div_must_files = {x["file"] for x in div_must}
        self.assertIn("res/ItemMapper.xml", div_must_files)
        self.assertEqual(len(div_must), len(must_in))
        self.assertIn("src/ItemVO4.java", [x["file"] for x in div_ext])

    def test_v360_p2_sqlite_single_file_incremental_and_local_subgraph_equivalence(self) -> None:
        import sqlite3
        from cotouch.brief import build_brief
        from cotouch.cache import try_load_local_code_graph
        from cotouch.query import run_writers_query
        from cotouch.scan import build_code_graph_payload

        repo = Path(self._tmp.name) / "v360_p2_sqlite"
        _w(repo / "db/schema.sql", "CREATE TABLE p2_orders (id BIGINT PRIMARY KEY, status VARCHAR(32));\n")
        _w(repo / "src/main/java/acme/order/P2Order.java", (
            "package acme.order;\n"
            "@TableName(\"p2_orders\")\n"
            "public class P2Order { private Long id; private String status; }\n"
        ))
        _w(repo / "src/main/java/acme/order/P2OrderMapper.java", (
            "package acme.order;\n"
            "public interface P2OrderMapper extends BaseMapper<P2Order> { int updateStatus(Long id, String st); }\n"
        ))
        _w(repo / "src/main/java/acme/order/P2OrderService.java", (
            "package acme.order;\n"
            "@Service\n"
            "public class P2OrderService {\n"
            "  private P2OrderMapper p2OrderMapper;\n"
            "  public void pay(Long id) { p2OrderMapper.updateStatus(id, \"PAID\"); }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/order/P2OrderController.java", (
            "package acme.order;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/p2/orders\")\n"
            "public class P2OrderController {\n"
            "  private P2OrderService p2OrderService;\n"
            "  @PostMapping(\"/pay\") public void pay(Long id) { p2OrderService.pay(id); }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/order/P2OrderTimeoutJob.java", (
            "package acme.order;\n"
            "@Component\n"
            "public class P2OrderTimeoutJob {\n"
            "  private P2OrderMapper p2OrderMapper;\n"
            "  @Scheduled(cron = \"0 */5 * * * *\")\n"
            "  public void closeExpired() { p2OrderMapper.updateStatus(1L, \"CLOSED\"); }\n"
            "}\n"
        ))
        # Add 410 unrelated service classes so total nodes > 400 and local-subgraph mode activates
        for i in range(410):
            _w(repo / f"src/main/java/acme/misc/MiscWorker{i:03d}.java", (
                f"package acme.misc;\n"
                f"@Service\n"
                f"public class MiscWorker{i:03d} {{ public int id() {{ return {i}; }} }}\n"
            ))

        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "T")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init p2 sqlite repo")

        prof = load_profile(repo, repo / "docs/cotouch", required=False)
        inv = scan(repo, prof, {}, use_cache=True)
        full_cg = build_code_graph_payload(inv)

        # 1. Single-file SQLite store with zero WAL/SHM or legacy JSON sidecars
        db_file = repo / ".git/cotouch.sqlite"
        self.assertTrue(db_file.is_file())
        self.assertFalse((repo / ".git/cotouch.sqlite-wal").exists())
        self.assertFalse((repo / ".git/cotouch.sqlite-shm").exists())
        self.assertFalse((repo / ".git/cotouch-scan-cache.json").exists())
        self.assertFalse((repo / ".git/cotouch-file-records.json").exists())

        # 2. Local-subgraph mode loads a tiny slice yet matches full-graph brief & writers output
        local_cg = try_load_local_code_graph(repo, prof, {}, ["src/main/java/acme/order/P2OrderService.java"])
        self.assertIsNotNone(local_cg)
        self.assertTrue(local_cg.get("localSubgraph"))
        self.assertLess(len(local_cg["nodes"]), len(full_cg["nodes"]) // 4)

        b_full = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["src/main/java/acme/order/P2OrderService.java"], cg=full_cg)
        b_local = build_brief(repo, prof, repo / "docs/cotouch", {}, targets=["src/main/java/acme/order/P2OrderService.java"], cg=local_cg)
        self.assertEqual(
            [x["file"] for x in b_full["mustCheckTouchpoints"]],
            [x["file"] for x in b_local["mustCheckTouchpoints"]],
        )
        self.assertEqual(b_full["decision"], b_local["decision"])
        self.assertEqual(b_full["sweepMode"], b_local["sweepMode"])
        self.assertEqual(
            sorted(b["file"] for tw in b_full["tableWriteChannels"] for b in tw.get("bypassAndAsyncWriters", [])),
            sorted(b["file"] for tw in b_local["tableWriteChannels"] for b in tw.get("bypassAndAsyncWriters", [])),
        )

        local_w_cg = try_load_local_code_graph(repo, prof, {}, ["p2_orders"])
        self.assertIsNotNone(local_w_cg)
        w_full = run_writers_query(repo / "docs/cotouch", prof, "p2_orders", full_cg)
        w_local = run_writers_query(repo / "docs/cotouch", prof, "p2_orders", local_w_cg)
        self.assertEqual(
            sorted(x["entity"] for x in w_full["normalWriters"]),
            sorted(x["entity"] for x in w_local["normalWriters"]),
        )
        self.assertEqual(
            sorted(x["entity"] for x in w_full["bypassAndAsyncWriters"]),
            sorted(x["entity"] for x in w_local["bypassAndAsyncWriters"]),
        )

        # 3. Row-level incremental update: editing 1 file changes only 1 row sig in file_records
        import contextlib
        with contextlib.closing(sqlite3.connect(str(db_file))) as conn:
            sigs_before = dict(conn.execute("SELECT rel_key, sig FROM file_records").fetchall())
        _w(repo / "src/main/java/acme/order/P2OrderService.java", (
            "package acme.order;\n"
            "@Service\n"
            "public class P2OrderService {\n"
            "  private P2OrderMapper p2OrderMapper;\n"
            "  public void pay(Long id) { p2OrderMapper.updateStatus(id, \"PAID_V2\"); }\n"
            "}\n"
        ))
        inv2 = scan(repo, prof, {}, use_cache=True)
        self.assertTrue(inv2.get("incrementalDelta"))
        self.assertGreaterEqual(inv2.get("reusedCachedFiles", 0), len(sigs_before) - 2)
        self.assertLessEqual(inv2.get("reparsedFiles", 999), 2)
        with contextlib.closing(sqlite3.connect(str(db_file))) as conn:
            sigs_after = dict(conn.execute("SELECT rel_key, sig FROM file_records").fetchall())
        changed_rows = [k for k in sigs_before if sigs_before[k] != sigs_after.get(k)]
        self.assertEqual(changed_rows, ["src/main/java/acme/order/P2OrderService.java"])

        # 4. Corrupt SQLite DB auto-recovers cleanly without crashing
        db_file.write_bytes(b"corrupted-not-a-sqlite-database-header!!!")
        inv3 = scan(repo, prof, {}, use_cache=True)
        self.assertIn("p2_orders", inv3["tables"])
        self.assertTrue(db_file.is_file())
        with contextlib.closing(sqlite3.connect(str(db_file))) as conn:
            self.assertGreater(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], 400)

    def test_v360_p1_fts5_locate_bridge_agentic_search_why_low_fe_and_fallback(self) -> None:
        from cotouch import store as ct_store
        from cotouch.agent_hooks import run_pre_search_hook
        from cotouch.audit import build_route_map, run_shape_check, scan_for_audit
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.lexical import run_locate, run_search
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "v360_p1_ws"
        repo = ws / "settlement-api"
        fe = ws / "settlement-web"

        _w(repo / "db/V1__settlement.sql", (
            "CREATE TABLE settlement_ledger (id BIGINT PRIMARY KEY, merchant_id BIGINT, freeze_code VARCHAR(64));\n"
        ))
        _w(repo / "src/main/java/acme/settle/SettlementLedger.java", (
            "package acme.settle;\n"
            "@TableName(\"settlement_ledger\")\n"
            "public class SettlementLedger { private Long id; private Long merchantId; private String freezeCode; }\n"
        ))
        _w(repo / "src/main/java/acme/settle/SettlementMapper.java", (
            "package acme.settle;\n"
            "public interface SettlementMapper extends BaseMapper<SettlementLedger> { int markFrozen(Long id, String code); }\n"
        ))
        _w(repo / "src/main/java/acme/settle/SettlementService.java", (
            "package acme.settle;\n"
            "// 商户结算冻结核心逻辑与风控回滚\n"
            "@Service\n"
            "public class SettlementService {\n"
            "  public static final String ERR_SETTLEMENT_9042 = \"ERR_SETTLEMENT_9042\";\n"
            "  private SettlementMapper settlementMapper;\n"
            "  public void freezeMerchant(Long id) {\n"
            "    settlementMapper.markFrozen(id, ERR_SETTLEMENT_9042);\n"
            "  }\n"
            "}\n"
        ))
        # Completely disconnected file sharing ONLY the rare error code ERR_SETTLEMENT_9042 (no imports/table/MQ edges)
        _w(repo / "src/main/java/acme/risk/RiskAlertDispatcher.java", (
            "package acme.risk;\n"
            "@Component\n"
            "public class RiskAlertDispatcher {\n"
            "  public String classifyAlert(String rawCode) {\n"
            "    if (\"ERR_SETTLEMENT_9042\".equals(rawCode)) return \"FREEZE_ESCALATE\";\n"
            "    return \"OK\";\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/acme/settle/SettlementController.java", (
            "package acme.settle;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/settlement\")\n"
            "public class SettlementController {\n"
            "  private SettlementService settlementService;\n"
            "  @PreAuthorize(\"@ss.hasPermi('settle:merchant:freeze')\")\n"
            "  @PostMapping(\"/merchant-freeze\")\n"
            "  public void freeze(Long id) { settlementService.freezeMerchant(id); }\n"
            "  @GetMapping(\"/payout-reconcile\")\n"
            "  public String reconcile() { return \"ok\"; }\n"
            "}\n"
        ))
        # ADR mentions ONLY table `settlement_ledger` and error code `ERR_SETTLEMENT_9042` (NEVER mentions SettlementService)
        _w(repo / "docs/adr/ADR-014-settlement-freeze.md", (
            "# ADR-014: Settlement Ledger Freeze Invariant\n\n"
            "All writes to `settlement_ledger` emitting `ERR_SETTLEMENT_9042` must preserve audit history "
            "and never overwrite prior freeze timestamps.\n"
        ))
        # Unrelated filler classes so global N is realistic for IDF/df thresholds
        for i in range(15):
            _w(repo / f"src/main/java/acme/misc/MiscHelper{i:02d}.java", (
                f"package acme.misc;\n@Component\npublic class MiscHelper{i:02d} {{ public int v() {{ return {i}; }} }}\n"
            ))

        # Sibling FE repo using custom request factory (`createCustomApi`) to trigger LOW_FE_EXTRACTION
        _w(fe / "package.json", '{"name":"settlement-web","dependencies":{"vue":"^3.4.0"}}\n')
        _w(fe / "src/api/settlement.ts", (
            "import { createCustomApi } from './factory';\n"
            "export const freezeMerchantApi = createCustomApi({ endpointKey: 'merchant-freeze', perm: 'settle:merchant:freeze' });\n"
        ))
        _w(fe / "src/api/payout.ts", (
            "import { createCustomApi } from './factory';\n"
            "export const reconcilePayoutApi = createCustomApi({ endpointKey: 'payout-reconcile' });\n"
        ))
        _w(fe / "src/api/audit.ts", (
            "import { createCustomApi } from './factory';\n"
            "export const auditLogApi = createCustomApi({ endpointKey: 'audit-history' });\n"
        ))

        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "T")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "fix: prevent race on settlement_ledger freeze ERR_SETTLEMENT_9042")

        prof = load_profile(repo, repo / "docs/cotouch", [f"web={fe}"], required=False)
        sib = siblings(repo, prof)
        inv = scan(repo, prof, sib, use_cache=True)
        cg = build_code_graph_payload(inv)

        # 1. Chinese + English natural-language `locate` finds SettlementService + route + table + graph impact
        loc_zh = run_locate(repo, prof, repo / "docs/cotouch", sib, query="商户结算冻结 风控", cg=cg)
        self.assertTrue(loc_zh["found"])
        self.assertEqual(loc_zh["ftsBackend"], "fts5")
        loc_files = [m["file"] for m in loc_zh["seedMatches"]]
        self.assertIn("src/main/java/acme/settle/SettlementService.java", loc_files)
        self.assertTrue(loc_zh["graphImpact"].get("mustCheckTouchpoints"))

        # Strict pre-search hook denies before query, unlocks after `cotouch locate` CLI
        import contextlib
        import io
        from cotouch.cli import main as cli_main
        h_deny = run_pre_search_hook(repo, payload={"session_id": "p1_sess", "hook_event_name": "PreToolUse"}, strict=True)
        self.assertTrue(h_deny["denied"])
        self.assertIn("cotouch locate", h_deny["text"])
        buf_loc = io.StringIO()
        with contextlib.redirect_stdout(buf_loc):
            rc_loc = cli_main(["locate", "--root", str(repo), "商户结算冻结", "--format", "json"])
        self.assertEqual(rc_loc, 0)
        self.assertTrue(json.loads(buf_loc.getvalue()).get("found"))
        h_allow = run_pre_search_hook(repo, payload={"session_id": "p1_sess", "hook_event_name": "PreToolUse"}, strict=True)
        self.assertFalse(h_allow["denied"])

        # 2. Rare business token ERR_SETTLEMENT_9042 bridges SettlementService -> RiskAlertDispatcher as [HEURISTIC]
        br = build_brief(repo, prof, repo / "docs/cotouch", sib, targets=["src/main/java/acme/settle/SettlementService.java"], cg=cg)
        all_tps = br["mustCheckTouchpoints"] + br["extendedTouchpoints"]
        risk_tp = next((x for x in all_tps if x["file"] == "src/main/java/acme/risk/RiskAlertDispatcher.java"), None)
        self.assertIsNotNone(risk_tp, f"RiskAlertDispatcher not recalled via bridge token: {all_tps}")
        self.assertEqual(risk_tp["confidence"], "HEURISTIC")
        self.assertEqual(risk_tp["via"], "LEXICAL_BRIDGE")
        self.assertIn("err_settlement_9042", risk_tp.get("bridgeTerms") or [])
        self.assertTrue(any(u["term"] == "err_settlement_9042" for u in br.get("unmodeledBridgeTerms") or []))
        # Lexical bridge must NEVER trigger HOLD decision or HIGH check-diff failure
        self.assertNotEqual(br["decision"]["verdict"], "HOLD")
        _w(repo / "src/main/java/acme/settle/SettlementService.java", (
            "package acme.settle;\n"
            "// 商户结算冻结核心逻辑与风控回滚 v2\n"
            "@Service\n"
            "public class SettlementService {\n"
            "  public static final String ERR_SETTLEMENT_9042 = \"ERR_SETTLEMENT_9042\";\n"
            "  private SettlementMapper settlementMapper;\n"
            "  public void freezeMerchant(Long id) {\n"
            "    settlementMapper.markFrozen(id, ERR_SETTLEMENT_9042);\n"
            "  }\n"
            "}\n"
        ))
        cd = run_check_diff(repo, prof, repo / "docs/cotouch", cg)
        self.assertEqual(cd["highCount"], 0)
        git(repo, "checkout", "--", "src/main/java/acme/settle/SettlementService.java")

        # 3. Multi-hop WHY retrieval finds ADR-014 via table/error-code anchor even though ADR never names SettlementService
        why_files = [w.get("file", "") for w in br.get("whyContext") or ()]
        self.assertIn("docs/adr/ADR-014-settlement-freeze.md", why_files, br.get("whyContext"))

        # 4. Agentic `search` supports explicit `terms`, `excludeFiles`, `kinds`, and `expandBridges`
        s1 = run_search(repo, prof, sib, query="商户结算冻结", kinds=["code"], expand_bridges=True)
        self.assertGreaterEqual(s1["totalHits"], 1)
        self.assertEqual(s1["hits"][0]["file"], "src/main/java/acme/settle/SettlementService.java")
        self.assertTrue(any(bh["file"] == "src/main/java/acme/risk/RiskAlertDispatcher.java" for bh in s1["bridgeExpandedHits"]))
        s2 = run_search(
            repo, prof, sib,
            terms=["ERR_SETTLEMENT_9042"],
            exclude_files=["src/main/java/acme/settle/SettlementService.java"],
            kinds=["code", "doc"],
        )
        s2_files = [h["file"] for h in s2["hits"]]
        self.assertNotIn("src/main/java/acme/settle/SettlementService.java", s2_files)
        self.assertIn("src/main/java/acme/risk/RiskAlertDispatcher.java", s2_files)
        self.assertIn("docs/adr/ADR-014-settlement-freeze.md", s2_files)

        # 5. LOW_FE_EXTRACTION triggers heuristicFrontendCandidates [HEURISTIC] without hiding warning or adding HIGH
        aud_inv = scan_for_audit(repo, prof, sib, use_cache=False)
        rm = build_route_map(aud_inv)
        self.assertTrue(any(w.startswith("LOW_FE_EXTRACTION") for w in rm["coverage"]["warnings"]), rm["coverage"])
        h_cands = rm.get("heuristicFrontendCandidates") or []
        self.assertTrue(h_cands, f"Expected heuristicFrontendCandidates on LOW_FE_EXTRACTION: {rm['coverage']}")
        self.assertTrue(all(hc["confidence"] == "HEURISTIC" for hc in h_cands))
        self.assertTrue(any("settlement.ts" in hc["frontendFile"] for hc in h_cands), h_cands)

        sc = run_shape_check(aud_inv)
        self.assertTrue(any(w.startswith("LOW_FE_EXTRACTION") for w in sc["coverage"]["warnings"]))
        self.assertEqual(sc["summary"]["highCount"], 0)
        self.assertTrue(sc.get("heuristicFrontendCandidates"))

        # 6. Non-FTS5 graceful degradation (`_FORCE_DISABLE_FTS5 = True`) still resolves locate & search cleanly
        prev_flag = ct_store._FORCE_DISABLE_FTS5
        try:
            ct_store._FORCE_DISABLE_FTS5 = True
            loc_fb = run_locate(repo, prof, repo / "docs/cotouch", sib, query="ERR_SETTLEMENT_9042 冻结", cg=cg)
            self.assertEqual(loc_fb["ftsBackend"], "fallback")
            self.assertTrue(loc_fb["found"])
            self.assertIn("src/main/java/acme/settle/SettlementService.java", [m["file"] for m in loc_fb["seedMatches"]])

            s_fb = run_search(repo, prof, sib, terms=["ERR_SETTLEMENT_9042"], exclude_files=["src/main/java/acme/settle/SettlementService.java"])
            self.assertEqual(s_fb["ftsBackend"], "fallback")
            self.assertIn("src/main/java/acme/risk/RiskAlertDispatcher.java", [h["file"] for h in s_fb["hits"]])
        finally:
            ct_store._FORCE_DISABLE_FTS5 = prev_flag

    def test_v360_issue6_method_scoped_downstream_private_helper_aop_total_raw_result_and_lombok_pkg_fields(self) -> None:
        """Issue #6: method-scoped Service->Mapper->XML downstream, 2-hop private helper write propagation,
        real AOP advising total count (>10), raw Result<?>/AjaxResult INFERRED DTO fallback, and Lombok package-private fields."""
        from cotouch.audit import build_route_map, scan_for_audit
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.query import run_writers_query
        from cotouch.scan import build_code_graph_payload, scan

        repo = Path(self._tmp.name) / "issue6-spring-mp"
        _w(repo / "pom.xml", "<project><artifactId>issue6</artifactId></project>\n")
        _w(repo / "sql/schema.sql", (
            "CREATE TABLE oms_order (id BIGINT PRIMARY KEY, order_no VARCHAR(64), status INT);\n"
            "CREATE TABLE oms_audit_log (id BIGINT PRIMARY KEY, order_id BIGINT, action VARCHAR(32));\n"
        ))
        _w(repo / "src/main/java/com/acme/entity/Order.java", (
            "package com.acme.entity;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "import lombok.Data;\n"
            "@Data\n"
            "@TableName(\"oms_order\")\n"
            "public class Order {\n"
            "  private Long id;\n"
            "  private String orderNo;\n"
            "  private Integer status;\n"
            "}\n"
        ))
        # #6.5 Lombok @Data package-private fields (no private/public modifier) + local var inside method
        _w(repo / "src/main/java/com/acme/vo/OrderDetailVo.java", (
            "package com.acme.vo;\n"
            "import java.util.ArrayList;\n"
            "import java.util.List;\n"
            "import lombok.Data;\n"
            "@Data\n"
            "public class OrderDetailVo {\n"
            "  Long id;\n"
            "  String orderNo;\n"
            "  String legacyFlag;\n"
            "  List<String> tags = new ArrayList<>();\n"
            "  static final String IGNORE_CONST = \"X\";\n"
            "  public String helperFormat() {\n"
            "    String localScratch = \"ignore_me\";\n"
            "    return localScratch;\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/mapper/OrderMapper.java", (
            "package com.acme.mapper;\n"
            "import java.util.List;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "import com.acme.entity.Order;\n"
            "public interface OrderMapper extends BaseMapper<Order> {\n"
            "  List<Order> selectOrderList(Long userId);\n"
            "  int cancelOrderStatus(Long id);\n"
            "}\n"
        ))
        _w(repo / "src/main/resources/mapper/OrderMapper.xml", (
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<mapper namespace=\"com.acme.mapper.OrderMapper\">\n"
            "  <select id=\"selectOrderList\" resultType=\"com.acme.entity.Order\">\n"
            "    SELECT id, order_no, status FROM oms_order WHERE status = 1\n"
            "  </select>\n"
            "  <update id=\"cancelOrderStatus\">\n"
            "    UPDATE oms_order SET status = 9 WHERE id = #{id}\n"
            "  </update>\n"
            "  <insert id=\"insertAuditLog\">\n"
            "    INSERT INTO oms_audit_log(order_id, action) VALUES (#{id}, 'CANCEL')\n"
            "  </insert>\n"
            "</mapper>\n"
        ))
        _w(repo / "src/main/java/com/acme/service/OrderService.java", (
            "package com.acme.service;\n"
            "import java.util.List;\n"
            "import com.baomidou.mybatisplus.extension.service.IService;\n"
            "import com.acme.entity.Order;\n"
            "public interface OrderService extends IService<Order> {\n"
            "  List<Order> getOrderList(Long userId);\n"
            "  void cancelOrder(Long id);\n"
            "  void savePatch(Order patch);\n"
            "}\n"
        ))
        # #6.1 read-only method + write method on same ServiceImpl & #6.2 2-hop private helper write chain
        _w(repo / "src/main/java/com/acme/service/impl/OrderServiceImpl.java", (
            "package com.acme.service.impl;\n"
            "import java.util.List;\n"
            "import org.springframework.stereotype.Service;\n"
            "import com.baomidou.mybatisplus.extension.service.impl.ServiceImpl;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.mapper.OrderMapper;\n"
            "import com.acme.service.OrderService;\n"
            "@Service\n"
            "public class OrderServiceImpl extends ServiceImpl<OrderMapper, Order> implements OrderService {\n"
            "  @Override\n"
            "  public List<Order> getOrderList(Long userId) {\n"
            "    return baseMapper.selectOrderList(userId);\n"
            "  }\n"
            "  @Override\n"
            "  public void cancelOrder(Long id) {\n"
            "    baseMapper.cancelOrderStatus(id);\n"
            "  }\n"
            "  @Override\n"
            "  public void savePatch(Order patch) {\n"
            "    writePatch(patch);\n"
            "  }\n"
            "  private void writePatch(Order patch) {\n"
            "    this.updateRecord(patch);\n"
            "  }\n"
            "  private void updateRecord(Order cur) {\n"
            "    this.updateById(cur);\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/service/OrderBatchFacade.java", (
            "package com.acme.service;\n"
            "import org.springframework.stereotype.Service;\n"
            "import com.acme.entity.Order;\n"
            "@Service\n"
            "public class OrderBatchFacade {\n"
            "  private OrderService orderService;\n"
            "  public void syncBatch(Order o) {\n"
            "    orderService.savePatch(o);\n"
            "  }\n"
            "}\n"
        ))
        # #6.4 raw Result<?> returning local OrderDetailVo + unresolved AjaxResult Map
        _w(repo / "src/main/java/com/acme/controller/OrderController.java", (
            "package com.acme.controller;\n"
            "import java.util.Map;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.service.OrderService;\n"
            "import com.acme.vo.OrderDetailVo;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/orders\")\n"
            "public class OrderController {\n"
            "  private OrderService orderService;\n"
            "  @GetMapping(\"/list\")\n"
            "  public Result<?> list(@RequestParam Long userId) {\n"
            "    return Result.success(orderService.getOrderList(userId));\n"
            "  }\n"
            "  @GetMapping(\"/by-id/{id}\")\n"
            "  public Result<Order> byId(@PathVariable Long id) {\n"
            "    return Result.success(orderService.getById(id));\n"
            "  }\n"
            "  @PostMapping(\"/cancel/{id}\")\n"
            "  public Result<?> cancel(@PathVariable Long id) {\n"
            "    orderService.cancelOrder(id);\n"
            "    return Result.success(\"ok\");\n"
            "  }\n"
            "  @GetMapping(\"/detail/{id}\")\n"
            "  public Result<?> detail(@PathVariable Long id) {\n"
            "    OrderDetailVo vo = new OrderDetailVo();\n"
            "    return Result.success(vo);\n"
            "  }\n"
            "  @GetMapping(\"/raw\")\n"
            "  public AjaxResult raw() {\n"
            "    return AjaxResult.success(Map.of(\"ok\", true));\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "web/src/api/order.ts", (
            "import request from '@/utils/request'\n"
            "export function fetchOrderDetail(id: number) {\n"
            "  return request.get(`/api/orders/detail/${id}`)\n"
            "}\n"
        ))
        _w(repo / "web/src/views/OrderDetail.vue", (
            "<template><div>{{ detail.orderNo }} {{ detail.legacyFlag }}</div></template>\n"
            "<script setup lang='ts'>\n"
            "import { ref } from 'vue'\n"
            "import { fetchOrderDetail } from '../api/order'\n"
            "const detail = ref<any>({})\n"
            "fetchOrderDetail(1).then((r: any) => { detail.value = r })\n"
            "</script>\n"
        ))
        # #6.3 Spring @Aspect advising 14 targets (> 10 display cap)
        _w(repo / "src/main/java/com/acme/aop/AuditLogAspect.java", (
            "package com.acme.aop;\n"
            "import org.aspectj.lang.annotation.Aspect;\n"
            "import org.aspectj.lang.annotation.Before;\n"
            "import org.springframework.stereotype.Component;\n"
            "@Aspect\n"
            "@Component\n"
            "public class AuditLogAspect {\n"
            "  @Before(\"@annotation(com.acme.aop.AuditAction)\")\n"
            "  public void logAction() {}\n"
            "}\n"
        ))
        for idx in range(1, 15):
            _w(repo / f"src/main/java/com/acme/service/Target{idx:02d}Service.java", (
                f"package com.acme.service;\n"
                f"import org.springframework.stereotype.Service;\n"
                f"import com.acme.aop.AuditAction;\n"
                f"@Service\n"
                f"public class Target{idx:02d}Service {{\n"
                f"  @AuditAction\n"
                f"  public void run{idx:02d}() {{}}\n"
                f"}}\n"
            ))

        _w(repo / "src/main/java/com/acme/job/OrderCancelJob.java", (
            "package com.acme.job;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\n"
            "import org.springframework.stereotype.Component;\n"
            "import com.acme.service.OrderService;\n"
            "@Component\n"
            "public class OrderCancelJob {\n"
            "  private final OrderService orderService;\n"
            "  public OrderCancelJob(OrderService orderService) { this.orderService = orderService; }\n"
            "  @Scheduled(cron = \"0 */5 * * * ?\")\n"
            "  public void cancelExpired() { orderService.cancelOrder(1L); }\n"
            "}\n"
        ))

        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "T")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init issue6 test")
        prof = load_profile(repo, repo / "docs/cotouch", [], required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # Verify #6.5: Lombok @Data package-private fields extracted, method local var excluded
        vo_meta = cg["nodes"].get("be:class:OrderDetailVo") or {}
        vo_fnames = {f["name"] for f in (vo_meta.get("fields") or ())}
        self.assertTrue({"id", "orderNo", "legacyFlag", "tags"}.issubset(vo_fnames), vo_fnames)
        self.assertNotIn("localScratch", vo_fnames)
        self.assertNotIn("IGNORE_CONST", vo_fnames)

        # Verify #6.1: Method-scoped Service -> Mapper -> XML downstream in route-map
        aud_inv = scan_for_audit(repo, prof, {}, use_cache=False)
        rm = build_route_map(aud_inv)
        by_ep = {f"{r['method']} {r['path']}": r for r in rm["routes"]}
        r_list = by_ep["GET /api/orders/list"]
        self.assertEqual(r_list["writeTables"], [], r_list)
        self.assertEqual(r_list["readTables"], ["oms_order"], r_list)
        r_byid = by_ep["GET /api/orders/by-id/{id}"]
        self.assertEqual(r_byid["writeTables"], [], r_byid)
        self.assertEqual(r_byid["readTables"], ["oms_order"], r_byid)
        r_cancel = by_ep["POST /api/orders/cancel/{id}"]
        self.assertEqual(r_cancel["writeTables"], ["oms_order"], r_cancel)
        self.assertNotIn("oms_audit_log", r_cancel["writeTables"], r_cancel)

        # Verify #6.2 + read-prefix boundary fix: 2-hop private helper write propagation + cancelOrder bypass job
        from cotouch.query import _PURE_READ_CALL_RE
        for non_read in ("cancelOrder", "cancelTimeOutOrder", "toggleStatus", "issueCoupon"):
            self.assertIsNone(_PURE_READ_CALL_RE.match(non_read), non_read)
        for pure_read in ("canEdit", "can_edit", "toDto", "isValid", "existsById", "list"):
            self.assertIsNotNone(_PURE_READ_CALL_RE.match(pure_read), pure_read)

        svc_meta = cg["nodes"].get("be:class:OrderServiceImpl") or {}
        mwt = svc_meta.get("methodWriteTables") or {}
        self.assertEqual(mwt.get("savePatch"), ["oms_order"], mwt)
        self.assertEqual(mwt.get("writePatch"), ["oms_order"], mwt)
        self.assertEqual(mwt.get("updateRecord"), ["oms_order"], mwt)
        wq = run_writers_query(repo / "docs/cotouch", prof, "oms_order", cg=cg)
        all_writer_ids = {w["entity"] for w in (wq.get("normalWriters") or []) + (wq.get("bypassAndAsyncWriters") or [])}
        self.assertIn("be:class:OrderBatchFacade", all_writer_ids, wq)
        self.assertIn("be:class:OrderCancelJob", {w["entity"] for w in (wq.get("bypassAndAsyncWriters") or [])}, wq)
        facade_rec = next(
            w for w in (wq.get("normalWriters") or []) + (wq.get("bypassAndAsyncWriters") or [])
            if w["entity"] == "be:class:OrderBatchFacade"
        )
        self.assertIn("savePatch", facade_rec.get("calledMethods") or [], facade_rec)

        # Verify #6.3: AOP Decision Gate reports real total count (14) instead of truncated 10
        br_aop = build_brief(repo, prof, repo / "docs/cotouch", {}, ["src/main/java/com/acme/aop/AuditLogAspect.java"], cg)
        self.assertEqual(br_aop["decision"]["verdict"], "HOLD", br_aop["decision"])
        self.assertEqual(br_aop["invisibleChannels"].get("aopAdvisingTotal"), 14, br_aop["invisibleChannels"])
        self.assertLessEqual(len(br_aop["invisibleChannels"].get("aopAspects") or []), 10)
        self.assertTrue(
            any("advising 14 target(s)" in r for r in br_aop["decision"]["reasons"]),
            br_aop["decision"],
        )

        # Verify #6.4: Raw Result<?> local DTO inferred as INFERRED (never HIGH in check-diff), raw Map marked rawResponseWrapper
        r_detail = by_ep["GET /api/orders/detail/{id}"]
        self.assertIn("OrderDetailVo", r_detail.get("responseDtos") or [], r_detail)
        detail_edge = next(
            e for e in cg["edges"]
            if e["source"] == "api:GET /api/orders/detail/{id}" and e["relation"] == "RETURNS_DTO"
        )
        self.assertEqual(detail_edge["confidence"], "INFERRED")
        raw_api_meta = cg["nodes"].get("api:GET /api/orders/raw") or {}
        self.assertTrue(raw_api_meta.get("rawResponseWrapper"), raw_api_meta)

        # Removing legacyFlag from OrderDetailVo must emit MEDIUM (not HIGH) since RETURNS_DTO is INFERRED
        _w(repo / "src/main/java/com/acme/vo/OrderDetailVo.java", (
            "package com.acme.vo;\n"
            "import java.util.ArrayList;\n"
            "import java.util.List;\n"
            "import lombok.Data;\n"
            "@Data\n"
            "public class OrderDetailVo {\n"
            "  Long id;\n"
            "  String orderNo;\n"
            "  List<String> tags = new ArrayList<>();\n"
            "}\n"
        ))
        cd = run_check_diff(repo, prof, repo / "docs/cotouch", cg)
        self.assertEqual(cd["highCount"], 0, cd["findings"])
        self.assertTrue(
            any(f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED" and f["severity"] == "MEDIUM" for f in cd["findings"]),
            cd["findings"],
        )

    def test_v360_issue7_generic_siblings_vue_form_prop_mesh_exact_multi_peer_sqlite_storage_and_koa(self) -> None:
        """Issue #7: generic sibling discovery guard, Vue <el-form-item prop> excluded from __table_props__,
        exact structured mesh impact + multi-backend ambiguity, multi-peer LRU SQLite scan_slots,
        uni.setStorageSync WRITES_STORAGE vs removeStorageSync EVICTS_KEY, and Node/Koa router exclusion."""
        from cotouch.assist import _discover_candidate_siblings, run_doctor
        from cotouch.audit import run_mesh_impact, run_mesh_sync, run_shape_check, scan_for_audit
        from cotouch.contracts import extract_ui_field_groups
        from cotouch.query import run_writers_query
        from cotouch.scan import build_code_graph_payload, scan

        ws = Path(self._tmp.name) / "issue7-ws"

        # #7.1 Generic plain-TS project alongside a Vue repo must NOT auto-attach sibling Vue repo
        game_repo = ws / "acme-game"
        admin_vue = ws / "acme-admin"
        _w(game_repo / "package.json", '{"name": "acme-game", "dependencies": {"pixi.js": "^8.0.0"}}\n')
        _w(game_repo / "src/main.ts", "export function tick(dt: number) { return dt * 2; }\n")
        _w(admin_vue / "package.json", '{"name": "acme-admin", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(admin_vue / "src/App.vue", "<template><div>Admin</div></template>\n")
        self.assertEqual(_discover_candidate_siblings(game_repo), {})
        doc_game = run_doctor(game_repo, game_repo / "docs/cotouch")
        self.assertEqual(doc_game.get("candidateSiblings") or {}, {})

        # #7.2 Vue <el-form-item prop="..."> excluded from __table_props__ (only table columns included)
        vue_src = (
            "<template>\n"
            "  <el-table :data='rows'>\n"
            "    <el-table-column prop='orderNo' label='Order No' />\n"
            "    <el-table-column prop='orderAmount' label='Amount' />\n"
            "  </el-table>\n"
            "  <el-form :model='form'>\n"
            "    <el-form-item label='Address Code' prop='addressCode'>\n"
            "      <el-input v-model='form.addressCode' />\n"
            "    </el-form-item>\n"
            "  </el-form>\n"
            "</template>\n"
            "<script setup lang='ts'>\n"
            "const cols = [{ title: 'Status', dataIndex: 'payStatus' }, { prop: 'channelName', label: 'Channel' }]\n"
            "</script>\n"
        )
        groups = extract_ui_field_groups(vue_src, vue_src, "src/views/Order.vue")
        tbl_props = set(groups.get("__table_props__") or ())
        self.assertTrue({"orderNo", "orderAmount", "payStatus", "channelName"}.issubset(tbl_props), tbl_props)
        self.assertNotIn("addressCode", tbl_props)
        self.assertIn("addressCode", groups.get("form") or [])

        # #7.4.3 Pure Node/Koa router/index.js must NOT produce feRoutes
        koa_repo = ws / "acme-koa-api"
        _w(koa_repo / "package.json", '{"name": "acme-koa-api", "dependencies": {"koa": "^2.15.0", "@koa/router": "^12.0.0"}}\n')
        _w(koa_repo / "src/router/index.js", (
            "const Router = require('@koa/router');\n"
            "const router = new Router();\n"
            "const meta = [{ path: '/internal-health', name: 'HealthCheck' }];\n"
            "router.get('/health', async (ctx) => { ctx.body = { ok: true, meta }; });\n"
            "module.exports = router;\n"
        ))
        prof_koa = load_profile(koa_repo, koa_repo / "docs/cotouch", [], required=False)
        inv_koa = scan(koa_repo, prof_koa, {}, use_cache=False)
        self.assertEqual(inv_koa.get("feRoutes") or {}, {}, inv_koa.get("feRoutes"))

        # #7.4.2 uni.setStorageSync (WRITES_STORAGE) vs removeStorageSync (EVICTS_KEY) vs getStorageSync (CACHES_KEY)
        uni_repo = ws / "acme-uni"
        _w(uni_repo / "pages.json", '{"pages": [{"path": "pages/index/index"}]}\n')
        _w(uni_repo / "src/utils/auth.ts", (
            "export function saveToken(t: string) { uni.setStorageSync('session_token_v2', t); }\n"
            "export function clearToken() { uni.removeStorageSync('session_token_v2'); }\n"
            "export function readToken() { return uni.getStorageSync('session_token_v2'); }\n"
        ))
        prof_uni = load_profile(uni_repo, uni_repo / "docs/cotouch", [], required=False)
        inv_uni = scan(uni_repo, prof_uni, {}, use_cache=False)
        cg_uni = build_code_graph_payload(inv_uni)
        st_rels = {
            e["relation"] for e in cg_uni["edges"]
            if e["target"] == "cache:fe_storage:session_token_v2"
        }
        self.assertEqual(st_rels, {"WRITES_STORAGE", "EVICTS_KEY", "CACHES_KEY"}, st_rels)
        wq_st = run_writers_query(uni_repo / "docs/cotouch", prof_uni, "fe_storage:session_token_v2", cg=cg_uni)
        self.assertTrue(wq_st["found"])
        w_chans = {w["channel"] for w in wq_st.get("normalWriters") or ()}
        self.assertTrue(any("WRITES_STORAGE" in c for c in w_chans), w_chans)
        self.assertTrue(any("EVICTS_KEY" in c for c in w_chans), w_chans)

        # #7.3 Exact structured mesh impact (oms_order != oms_order_item) + multi-backend ambiguity + #7.4.1 multi-peer SQLite LRU slots
        mesh_ws = ws / "mesh-cluster"
        svc_a = mesh_ws / "svc-order"
        svc_b = mesh_ws / "svc-billing"
        fe1 = mesh_ws / "web-portal"
        fe2 = mesh_ws / "web-admin"

        _w(svc_a / "pom.xml", "<project><artifactId>svc-order</artifactId></project>\n")
        _w(svc_a / "sql/init.sql", (
            "CREATE TABLE oms_order (id BIGINT PRIMARY KEY, order_no VARCHAR(64));\n"
            "CREATE TABLE oms_order_item (id BIGINT PRIMARY KEY, order_id BIGINT);\n"
        ))
        _w(svc_a / "src/main/java/com/acme/entity/Order.java", (
            "package com.acme.entity;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"oms_order\") public class Order { private Long id; private String orderNo; }\n"
        ))
        _w(svc_a / "src/main/java/com/acme/entity/OrderItem.java", (
            "package com.acme.entity;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"oms_order_item\") public class OrderItem { private Long id; private Long orderId; }\n"
        ))
        _w(svc_a / "src/main/java/com/acme/mapper/OrderMapper.java", (
            "package com.acme.mapper;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "import com.acme.entity.Order;\n"
            "public interface OrderMapper extends BaseMapper<Order> {}\n"
        ))
        _w(svc_a / "src/main/java/com/acme/mapper/OrderItemMapper.java", (
            "package com.acme.mapper;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "import com.acme.entity.OrderItem;\n"
            "public interface OrderItemMapper extends BaseMapper<OrderItem> {}\n"
        ))
        _w(svc_a / "src/main/java/com/acme/controller/OrderApiController.java", (
            "package com.acme.controller;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "import com.acme.entity.Order;\n"
            "import com.acme.entity.OrderItem;\n"
            "import com.acme.mapper.OrderMapper;\n"
            "import com.acme.mapper.OrderItemMapper;\n"
            "@RestController\n"
            "@RequestMapping(\"/api\")\n"
            "public class OrderApiController {\n"
            "  private OrderMapper orderMapper;\n"
            "  private OrderItemMapper orderItemMapper;\n"
            "  @PostMapping(\"/orders/create\")\n"
            "  public void createOrder() { orderMapper.insert(new Order()); }\n"
            "  @PostMapping(\"/order-items/create\")\n"
            "  public void createItem() { orderItemMapper.insert(new OrderItem()); }\n"
            "  @GetMapping(\"/shared/ping\")\n"
            "  public String ping() { return \"ok\"; }\n"
            "}\n"
        ))

        _w(svc_b / "pom.xml", "<project><artifactId>svc-billing</artifactId></project>\n")
        _w(svc_b / "src/main/java/com/acme/BillingController.java", (
            "package com.acme;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/api\")\n"
            "public class BillingController {\n"
            "  @GetMapping(\"/shared/ping\")\n"
            "  public String ping() { return \"billing-ok\"; }\n"
            "}\n"
        ))

        _w(fe1 / "package.json", '{"name": "web-portal", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(fe1 / "src/api/order.ts", (
            "import request from '@/utils/request'\n"
            "export const createOrder = () => request.post('/api/orders/create')\n"
            "export const createOrderItem = () => request.post('/api/order-items/create')\n"
            "export const pingShared = () => request.get('/api/shared/ping')\n"
        ))
        _w(fe2 / "package.json", '{"name": "web-admin", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(fe2 / "src/api/admin.ts", (
            "import request from '@/utils/request'\n"
            "export const adminPing = () => request.get('/api/shared/ping')\n"
        ))

        for r in (svc_a, svc_b, fe1, fe2):
            git(r, "init", "-q")
            git(r, "config", "user.email", "t@example.com")
            git(r, "config", "user.name", "T")
            git(r, "add", ".")
            git(r, "commit", "-qm", "init")

        # #7.3 Mesh sync + exact table impact (oms_order must NOT pull oms_order_item!)
        reg_path = mesh_ws / ".cotouch/contract-registry.json"
        ms = run_mesh_sync(
            mesh_ws,
            [f"svc-order={svc_a}", f"svc-billing={svc_b}", f"web-portal={fe1}"],
            out_path=reg_path,
        )
        self.assertTrue(ms["ok"])
        mi_tbl = run_mesh_impact(reg_path, "oms_order")
        self.assertEqual(mi_tbl["matchMode"], "exact_table", mi_tbl)
        ep_hits = [h["toEndpoint"] for h in mi_tbl["httpLinks"]]
        self.assertIn("POST /api/orders/create", ep_hits, mi_tbl)
        self.assertNotIn("POST /api/order-items/create", ep_hits, mi_tbl)

        mi_amb = run_mesh_impact(reg_path, "/api/shared/ping")
        self.assertEqual(mi_amb["matchMode"], "structured")
        self.assertTrue(
            any(bs["kind"] == "AMBIGUOUS_MULTI_BACKEND_ROUTE" for bs in (mi_amb.get("blindSpots") or ())),
            mi_amb,
        )

        # #7.4.1 Multi-peer LRU SQLite scan_slots: alternating --peer fe1 <-> --peer fe2 both hit cache without cold rescan!
        prof_p1 = load_profile(svc_a, svc_a / "docs/cotouch", [f"portal={fe1}"], required=False)
        sib_p1 = siblings(svc_a, prof_p1)
        prof_p2 = load_profile(svc_a, svc_a / "docs/cotouch", [f"admin={fe2}"], required=False)
        sib_p2 = siblings(svc_a, prof_p2)

        inv_p1_cold = scan(svc_a, prof_p1, sib_p1, use_cache=True)
        self.assertFalse(inv_p1_cold.get("gitFastCacheHit", False))
        inv_p2_cold = scan(svc_a, prof_p2, sib_p2, use_cache=True)
        self.assertFalse(inv_p2_cold.get("gitFastCacheHit", False))

        # Switch back to peer 1 -> MUST hit scan_slots inside the single .git/cotouch.sqlite!
        inv_p1_warm = scan(svc_a, prof_p1, sib_p1, use_cache=True)
        self.assertTrue(inv_p1_warm.get("gitFastCacheHit"), "Expected instant SQLite slot hit switching back to peer 1")
        # Switch back to peer 2 -> MUST also hit scan_slots!
        inv_p2_warm = scan(svc_a, prof_p2, sib_p2, use_cache=True)
        self.assertTrue(inv_p2_warm.get("gitFastCacheHit"), "Expected instant SQLite slot hit switching back to peer 2")
        # Single-file SQLite invariant (zero -wal/-shm sidecars)
        git_files = {p.name for p in (svc_a / ".git").iterdir()}
        self.assertIn("cotouch.sqlite", git_files)
        self.assertNotIn("cotouch.sqlite-wal", git_files)
        self.assertNotIn("cotouch.sqlite-shm", git_files)

    def test_v360_ux_facade_route_brief_and_blind_spots_handoff(self) -> None:
        """UX facade consolidation: `cotouch brief` resolves HTTP route targets natively, emits concise
        `blindSpots` handoff hints on raw Result<?> wrappers & LOW_FE_EXTRACTION without triggering HOLD/HIGH,
        and `cotouch --help` surfaces the grouped Daily Core 3 facade."""
        from cotouch.audit import build_route_map, run_shape_check, scan_for_audit
        from cotouch.brief import build_brief
        from cotouch.cli import build_parser
        from cotouch.scan import build_code_graph_payload, scan

        # 1. Grouped CLI --help surfaces Daily Core 3 cleanly
        help_txt = build_parser().format_help()
        self.assertIn("Daily Core 3", help_txt)
        self.assertIn("locate", help_txt)
        self.assertIn("brief", help_txt)
        self.assertIn("check-diff", help_txt)

        # 2. `brief` accepts an HTTP route (`POST /api/orders/cancel/{id}`) and slices to the handler method + surfaces rawResponseWrapper blindSpots
        repo = Path(self._tmp.name) / "ux-facade-repo"
        _w(repo / "pom.xml", "<project><artifactId>ux</artifactId></project>\n")
        _w(repo / "sql/s.sql", "CREATE TABLE oms_order (id BIGINT PRIMARY KEY, status INT);\n")
        _w(repo / "src/main/java/com/acme/Order.java", (
            "package com.acme;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"oms_order\") public class Order { private Long id; private Integer status; }\n"
        ))
        _w(repo / "src/main/java/com/acme/OrderMapper.java", (
            "package com.acme;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "public interface OrderMapper extends BaseMapper<Order> {}\n"
        ))
        _w(repo / "src/main/java/com/acme/OrderController.java", (
            "package com.acme;\n"
            "import java.util.Map;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/orders\")\n"
            "public class OrderController {\n"
            "  private OrderMapper orderMapper;\n"
            "  @PostMapping(\"/cancel/{id}\")\n"
            "  public AjaxResult cancelOrder(@PathVariable Long id) {\n"
            "    orderMapper.updateById(new Order());\n"
            "    return AjaxResult.success(Map.of(\"ok\", true));\n"
            "  }\n"
            "}\n"
        ))
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "T")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init")

        prof = load_profile(repo, repo / "docs/cotouch", [], required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        br_route = build_brief(repo, prof, repo / "docs/cotouch", {}, ["POST /api/orders/cancel/{id}"], cg)
        self.assertTrue(br_route["ok"])
        self.assertTrue(
            any(ms["method"] == "cancelOrder" for ms in br_route.get("methodSlices") or ()),
            br_route.get("methodSlices"),
        )
        self.assertTrue(
            any("oms_order" in (tw.get("tables") or ()) for tw in br_route.get("tableWriteChannels") or ()),
            br_route.get("tableWriteChannels"),
        )
        self.assertTrue(
            any(bs["kind"] == "RAW_RESPONSE_WRAPPER" for bs in br_route.get("blindSpots") or ()),
            br_route.get("blindSpots"),
        )
        self.assertIn("blindSpots", br_route["markdown"])
        # Blind spots must never escalate verdict to HOLD on their own
        self.assertNotEqual(br_route["decision"]["verdict"], "HOLD")

        aud_inv = scan_for_audit(repo, prof, {}, use_cache=False)
        rm = build_route_map(aud_inv)
        sc = run_shape_check(aud_inv)
        self.assertTrue(any(bs["kind"] == "RAW_RESPONSE_WRAPPER" for bs in rm.get("blindSpots") or ()))
        self.assertTrue(any(bs["kind"] == "RAW_RESPONSE_WRAPPER" for bs in sc.get("blindSpots") or ()))

    def test_v360_root_cause_invariants_method_brief_boundaries_node_pkg_and_totals(self) -> None:
        """Architecture invariants derived from #4-#7:
        1. Zero bare `.startswith(_ORM_WRITE_PREFIXES|_PURE_READ_CALL_PREFIXES)` anywhere in engine/cotouch/*.py
        2. Word-boundary ORM write & read-prefix classification accuracy
        3. Unified method-scoped write-table parity between `route-map` and `brief` on Controller HTTP routes (write vs read)
        4. Package-level pure Node server exclusion (plain JS route arrays & pages/ inside Express/Koa package) vs Vue sibling
        5. Lombok `@FieldDefaults` package-private fields extracted & diff-checked
        6. `brief` un-truncated `channelTotals` preserved when invisible channels exceed display cap
        """
        import ast
        from cotouch.audit import build_route_map, scan_for_audit
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.contracts import is_orm_write_method
        from cotouch.query import _PURE_READ_CALL_RE
        from cotouch.scan import build_code_graph_payload, scan

        # 1. Engine-wide AST invariant: no bare startswith on method-name prefix tuples
        engine_dir = Path(__file__).resolve().parents[1] / "engine" / "cotouch"
        forbidden_prefix_tuples = {"_ORM_WRITE_PREFIXES", "_PURE_READ_CALL_PREFIXES"}
        violations: list[str] = []
        for pyf in sorted(engine_dir.glob("*.py")):
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "startswith"
                    and node.args
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in forbidden_prefix_tuples
                ):
                    violations.append(f"{pyf.name}:{node.lineno} startswith({node.args[0].id})")
        self.assertEqual(violations, [], f"Bare prefix startswith without word boundary: {violations}")

        # 2. Word-boundary checks for ORM write & read heuristics
        for non_write in ("deletedCount", "savedFilter", "updatedAt", "lockerInfo", "removedFlag", "replacementHint"):
            self.assertFalse(is_orm_write_method(non_write), non_write)
        for real_write in ("insert", "insertBatch", "updateById", "delete", "delete_by_id", "saveOrUpdate", "removeById", "lockStock"):
            self.assertTrue(is_orm_write_method(real_write), real_write)
        for non_read in ("cancelOrder", "cancelTimeOutOrder", "toggleStatus", "issueCoupon"):
            self.assertIsNone(_PURE_READ_CALL_RE.match(non_read), non_read)
        for pure_read in ("canEdit", "can_edit", "toDto", "isValid", "existsById"):
            self.assertIsNotNone(_PURE_READ_CALL_RE.match(pure_read), pure_read)

        # 3 & 5 & 6. Spring repo: Controller write vs read brief parity + @FieldDefaults + 8 events channelTotals
        repo = Path(self._tmp.name) / "root-cause-spring"
        _w(repo / "pom.xml", "<project><artifactId>rc-demo</artifactId></project>\n")
        _w(repo / "src/main/resources/sql/schema.sql", "CREATE TABLE oms_order (id BIGINT PRIMARY KEY, status INT, note VARCHAR(64));\n")
        _w(repo / "src/main/java/com/acme/entity/OmsOrder.java", (
            "package com.acme.entity;\n"
            "import com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"oms_order\")\n"
            "public class OmsOrder { private Long id; private Integer status; }\n"
        ))
        _w(repo / "src/main/java/com/acme/vo/OrderSummaryVo.java", (
            "package com.acme.vo;\n"
            "import lombok.AccessLevel;\n"
            "import lombok.experimental.FieldDefaults;\n"
            "@FieldDefaults(level = AccessLevel.PRIVATE)\n"
            "public class OrderSummaryVo {\n"
            "  Long id;\n"
            "  String orderNo;\n"
            "  String riskTag;\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/mapper/OmsOrderMapper.java", (
            "package com.acme.mapper;\n"
            "import com.baomidou.mybatisplus.core.mapper.BaseMapper;\n"
            "import com.acme.entity.OmsOrder;\n"
            "public interface OmsOrderMapper extends BaseMapper<OmsOrder> {\n"
            "  int deletedCount();\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/service/OrderService.java", (
            "package com.acme.service;\n"
            "import java.util.List;\n"
            "import com.acme.vo.OrderSummaryVo;\n"
            "public interface OrderService {\n"
            "  void cancelOrder(Long id);\n"
            "  List<OrderSummaryVo> listOrders();\n"
            "  void publishMany();\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/service/impl/OrderServiceImpl.java", (
            "package com.acme.service.impl;\n"
            "import java.util.List;\n"
            "import org.springframework.context.ApplicationEventPublisher;\n"
            "import org.springframework.stereotype.Service;\n"
            "import com.acme.entity.OmsOrder;\n"
            "import com.acme.mapper.OmsOrderMapper;\n"
            "import com.acme.service.OrderService;\n"
            "import com.acme.vo.OrderSummaryVo;\n"
            "@Service\n"
            "public class OrderServiceImpl implements OrderService {\n"
            "  private final OmsOrderMapper orderMapper;\n"
            "  private final ApplicationEventPublisher eventPublisher;\n"
            "  public OrderServiceImpl(OmsOrderMapper m, ApplicationEventPublisher p) { this.orderMapper = m; this.eventPublisher = p; }\n"
            "  @Override public void cancelOrder(Long id) { orderMapper.updateById(new OmsOrder()); }\n"
            "  @Override public List<OrderSummaryVo> listOrders() { orderMapper.deletedCount(); return List.of(); }\n"
            "  @Override public void publishMany() {\n"
            "    eventPublisher.publishEvent(new EvOneEvent());\n"
            "    eventPublisher.publishEvent(new EvTwoEvent());\n"
            "    eventPublisher.publishEvent(new EvThreeEvent());\n"
            "    eventPublisher.publishEvent(new EvFourEvent());\n"
            "    eventPublisher.publishEvent(new EvFiveEvent());\n"
            "    eventPublisher.publishEvent(new EvSixEvent());\n"
            "    eventPublisher.publishEvent(new EvSevenEvent());\n"
            "    eventPublisher.publishEvent(new EvEightEvent());\n"
            "  }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/job/OrderTimeoutJob.java", (
            "package com.acme.job;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\n"
            "import org.springframework.stereotype.Component;\n"
            "import com.acme.service.OrderService;\n"
            "@Component\n"
            "public class OrderTimeoutJob {\n"
            "  private final OrderService orderService;\n"
            "  public OrderTimeoutJob(OrderService s) { this.orderService = s; }\n"
            "  @Scheduled(cron = \"0 */5 * * * ?\")\n"
            "  public void run() { orderService.cancelOrder(1L); }\n"
            "}\n"
        ))
        _w(repo / "src/main/java/com/acme/controller/OrderController.java", (
            "package com.acme.controller;\n"
            "import java.util.List;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "import com.acme.service.OrderService;\n"
            "import com.acme.vo.OrderSummaryVo;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/orders\")\n"
            "public class OrderController {\n"
            "  private final OrderService orderService;\n"
            "  public OrderController(OrderService s) { this.orderService = s; }\n"
            "  @PostMapping(\"/cancel/{id}\")\n"
            "  public void cancel(@PathVariable Long id) { orderService.cancelOrder(id); }\n"
            "  @GetMapping(\"/list\")\n"
            "  public List<OrderSummaryVo> list() { return orderService.listOrders(); }\n"
            "}\n"
        ))
        _w(repo / "web/package.json", '{"name": "rc-web", "dependencies": {"vue": "^3.4.0"}}\n')
        _w(repo / "web/src/api/orders.ts", (
            "export interface OrderSummaryVo { id: number; orderNo: string; riskTag: string }\n"
            "export function fetchOrders() { return request.get<OrderSummaryVo[]>({ url: '/api/orders/list' }) }\n"
        ))
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "T")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "init rc spring")

        prof = load_profile(repo, repo / "docs/cotouch", [], required=False)
        inv = scan(repo, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # @FieldDefaults fields extracted
        vo_fields = {f["name"] for f in ((cg["nodes"].get("be:class:OrderSummaryVo") or {}).get("fields") or ())}
        self.assertTrue({"id", "orderNo", "riskTag"}.issubset(vo_fields), vo_fields)

        # Route-map vs brief method-scoped write parity (including deletedCount NOT counted as write!)
        rm = build_route_map(scan_for_audit(repo, prof, {}, use_cache=False))
        by_ep = {f"{r['method']} {r['path']}": r for r in rm["routes"]}
        self.assertEqual(by_ep["POST /api/orders/cancel/{id}"]["writeTables"], ["oms_order"])
        self.assertEqual(by_ep["GET /api/orders/list"]["writeTables"], [])

        br_cancel = build_brief(repo, prof, repo / "docs/cotouch", {}, ["POST /api/orders/cancel/{id}"], cg)
        self.assertTrue(
            any("oms_order" in (tw.get("tables") or ()) for tw in br_cancel.get("tableWriteChannels") or ()),
            br_cancel.get("tableWriteChannels"),
        )
        self.assertIn(
            "be:class:OrderTimeoutJob",
            {x["entity"] for x in br_cancel.get("mustCheckTouchpoints") or ()},
            br_cancel.get("mustCheckTouchpoints"),
        )
        br_list = build_brief(repo, prof, repo / "docs/cotouch", {}, ["GET /api/orders/list"], cg)
        self.assertEqual(br_list.get("tableWriteChannels") or [], [], br_list.get("tableWriteChannels"))

        # Un-truncated channelTotals when 8 events exceed display cap of 6
        br_svc = build_brief(repo, prof, repo / "docs/cotouch", {}, ["OrderServiceImpl"], cg)
        inv_ch = br_svc.get("invisibleChannels") or {}
        self.assertEqual(len(inv_ch.get("events") or []), 6)
        self.assertEqual((inv_ch.get("channelTotals") or {}).get("events"), 8, inv_ch)
        self.assertIn("+2 more (8 total)", br_svc["markdown"])

        # Removing a @FieldDefaults package-private field must be caught even on a FRESH post-edit scan (real CLI flow!)
        _w(repo / "src/main/java/com/acme/vo/OrderSummaryVo.java", (
            "package com.acme.vo;\n"
            "import lombok.AccessLevel;\n"
            "import lombok.experimental.FieldDefaults;\n"
            "@FieldDefaults(level = AccessLevel.PRIVATE)\n"
            "public class OrderSummaryVo {\n"
            "  Long id;\n"
            "  String orderNo;\n"
            "}\n"
        ))
        cg_post_edit = build_code_graph_payload(scan(repo, prof, {}, use_cache=False))
        cd_fd = run_check_diff(repo, prof, repo / "docs/cotouch", cg_post_edit)
        self.assertTrue(
            any(f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED" for f in cd_fd.get("findings") or ()),
            cd_fd.get("findings"),
        )

        # 4. Monorepo package-level pure Node server guard (plain JS route array & pages/ inside Express package)
        mono = Path(self._tmp.name) / "root-cause-mono"
        _w(mono / "apps/api/package.json", '{"name": "api-srv", "dependencies": {"express": "^4.19.0"}}\n')
        _w(mono / "apps/api/router/routes.js", (
            "module.exports = [\n"
            "  { path: '/health', name: 'Health', handler: 'health' },\n"
            "  { path: '/v1/orders', name: 'Orders', handler: 'orders' },\n"
            "];\n"
        ))
        _w(mono / "apps/api/pages/health.js", "module.exports = (req, res) => res.json({ ok: true });\n")
        _w(mono / "apps/web/package.json", '{"name": "web-ui", "dependencies": {"vue": "^3.4.0", "vue-router": "^4.3.0"}}\n')
        _w(mono / "apps/web/src/views/Orders.vue", "<template><div>Orders</div></template>\n")
        _w(mono / "apps/web/src/router/index.ts", (
            "import { createRouter } from 'vue-router';\n"
            "import Orders from '../views/Orders.vue';\n"
            "export const routes = [{ path: '/orders', name: 'Orders', component: Orders }];\n"
            "export default createRouter({ routes });\n"
        ))
        prof_m = load_profile(mono, mono / "docs/cotouch", [], required=False)
        inv_m = scan(mono, prof_m, {}, use_cache=False)
        fe_routes_m = inv_m.get("feRoutes") or {}
        self.assertIn("/orders", fe_routes_m, fe_routes_m)
        self.assertNotIn("/health", fe_routes_m, fe_routes_m)
        self.assertNotIn("/v1/orders", fe_routes_m, fe_routes_m)

    # ---------------------------------------------------------------- v3.7.0
    def test_v370_zero_memory_enrich_always_on_rules_warmup_and_auto_router(self):
        import io
        from contextlib import redirect_stdout
        from cotouch.agent_hooks import (
            RULE_MARKER_END,
            RULE_MARKER_START,
            install_hooks,
            run_pre_search_hook,
            run_session_start_hook,
            uninstall_hooks,
        )

        # Build a realistic separated backend + sibling frontend workspace
        ws = Path(self._tmp.name) / "v370-ws"
        be = ws / "order-backend"
        fe = ws / "order-frontend"
        _w(be / "pom.xml", "<project><artifactId>order-backend</artifactId></project>\n")
        _w(be / "src/main/java/acme/order/vo/OrderRespVO.java", (
            "package acme.order.vo;\n"
            "public class OrderRespVO {\n"
            "  private Long orderId;\n"
            "  private Integer payType;\n"
            "}\n"
        ))
        _w(be / "src/main/java/acme/order/controller/OrderController.java", (
            "package acme.order.controller;\n"
            "import acme.order.vo.OrderRespVO;\n"
            "import acme.order.service.OrderService;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/orders\")\n"
            "public class OrderController {\n"
            "  private OrderService orderService;\n"
            "  @PostMapping(\"/cancel\")\n"
            "  public OrderRespVO cancel(@RequestParam Long id) {\n"
            "    return orderService.cancelOrder(id);\n"
            "  }\n"
            "}\n"
        ))
        _w(be / "src/main/java/acme/order/service/OrderService.java", (
            "package acme.order.service;\n"
            "import acme.order.vo.OrderRespVO;\n"
            "public class OrderService {\n"
            "  private Object jdbcTemplate;\n"
            "  // ERR_ORDER_TIMEOUT_9001\n"
            "  public OrderRespVO cancelOrder(Long id) {\n"
            "    jdbcTemplate.update(\"UPDATE oms_order SET status = 4 WHERE id = ?\", id);\n"
            "    return new OrderRespVO();\n"
            "  }\n"
            "}\n"
        ))
        _w(be / "src/main/java/acme/order/job/OrderTimeoutCancelJob.java", (
            "package acme.order.job;\n"
            "import org.springframework.scheduling.annotation.Scheduled;\n"
            "public class OrderTimeoutCancelJob {\n"
            "  private Object jdbcTemplate;\n"
            "  @Scheduled(cron = \"0 */5 * * * ?\")\n"
            "  public void sweepExpired() {\n"
            "    jdbcTemplate.update(\"UPDATE oms_order SET status = 5 WHERE expired = 1\");\n"
            "  }\n"
            "}\n"
        ))
        _w(fe / "package.json", '{"name": "order-frontend", "dependencies": {"vue": "^3.4.0", "axios": "^1.7.0"}}\n')
        _w(fe / "src/api/order.ts", (
            "import axios from 'axios';\n"
            "export interface OrderRespVO { orderId: number; payType: number; }\n"
            "export function cancelOrderApi(id: number) {\n"
            "  return axios.post<OrderRespVO>('/api/orders/cancel', { id });\n"
            "}\n"
        ))
        _w(fe / "src/views/OrderDetail.vue", (
            "<script setup lang='ts'>\n"
            "import { cancelOrderApi } from '@/api/order';\n"
            "const res = await cancelOrderApi(1);\n"
            "</script>\n"
            "<template><div>{{ res.payType }}</div></template>\n"
        ))
        _w(be / "CLAUDE.md", "# Existing Team Rules\nKeep commits small.\n")
        git(be, "init", "-q")
        git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init backend")
        git(fe, "init", "-q")
        git(fe, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(fe, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init frontend")

        # 1. Cold-start `install_hooks(target="all", warmup=True, discover_peers=True)`: writes all 6 always-on rules,
        #    preserves existing CLAUDE.md, warms up `.git/cotouch.sqlite`, pairs opted-in sibling frontend, returns 4-line receipt
        res_setup = install_hooks(be, target="all", strict=False, with_rules=True, warmup=True, discover_peers=True)
        self.assertTrue(res_setup["ok"])
        self.assertTrue((be / ".git/cotouch.sqlite").is_file())
        self.assertIn("warmup", res_setup)
        self.assertIn("receipt", res_setup)
        self.assertIn("Cold-start complete", res_setup["receipt"])
        self.assertGreaterEqual(res_setup["warmup"]["fileCount"], 4)
        self.assertTrue(res_setup["warmup"]["siblings"], res_setup["warmup"])

        # Verify all 6 always-on rule files & idempotent marker preservation
        cursor_mdc = (be / ".cursor/rules/cotouch.mdc").read_text(encoding="utf-8")
        self.assertIn("alwaysApply: true", cursor_mdc)
        self.assertIn(RULE_MARKER_START, cursor_mdc)
        ag_rule = (be / ".agent/rules/cotouch.md").read_text(encoding="utf-8")
        self.assertIn("trigger: always_on", ag_rule)
        ws_rule = (be / ".windsurf/rules/cotouch.md").read_text(encoding="utf-8")
        self.assertIn("trigger: always_on", ws_rule)
        claude_md = (be / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# Existing Team Rules", claude_md)
        self.assertEqual(claude_md.count(RULE_MARKER_START), 1)
        self.assertTrue((be / "AGENTS.md").is_file())
        self.assertTrue((be / ".github/copilot-instructions.md").is_file())

        # Verify statusMessage + SessionStart(compact) in Claude settings.local.json
        c_cfg = json.loads((be / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertTrue(all("statusMessage" in e["hooks"][0] for e in c_cfg["hooks"]["PreToolUse"]))
        self.assertEqual(c_cfg["hooks"]["SessionStart"][0]["matcher"], "compact")

        # Idempotent re-run must not duplicate rule blocks
        install_hooks(be, target="all", strict=False, with_rules=True, warmup=False)
        self.assertEqual((be / "CLAUDE.md").read_text(encoding="utf-8").count(RULE_MARKER_START), 1)

        # 2. Non-blocking `pre-search` Enrich on warm SQLite store (both Grep pattern and Bash `rg`)
        sid = "v370-enrich-sess"
        en_grep = run_pre_search_hook(
            be,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"pattern": "cancelOrder"}},
            strict=False,
        )
        self.assertTrue(en_grep["triggered"], en_grep)
        self.assertFalse(en_grep["denied"])
        self.assertEqual(en_grep["reason"], "graph_enriched")
        self.assertIn("OrderService.java", en_grep["text"])
        self.assertIn("oms_order", en_grep["text"])
        self.assertIn("OrderTimeoutCancelJob.java", en_grep["text"])
        # Same query deduplicates in same session
        en_dup = run_pre_search_hook(
            be,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"pattern": "cancelOrder"}},
            strict=False,
        )
        self.assertFalse(en_dup["triggered"])
        # Bash `rg ERR_ORDER_TIMEOUT_9001` also enriches cleanly
        en_bash = run_pre_search_hook(
            be,
            payload={"hook_event_name": "PreToolUse", "session_id": sid, "tool_input": {"command": "rg -n ERR_ORDER_TIMEOUT_9001 src/"}},
            strict=False,
        )
        self.assertTrue(en_bash["triggered"], en_bash)
        self.assertEqual(en_bash["reason"], "graph_enriched")
        self.assertIn("OrderService.java", en_bash["text"])

        # 3. `SessionStart` compact-recovery hook: fires on compact, silent on startup & empty non-code dir
        ss_compact = run_session_start_hook(be, payload={"hook_event_name": "SessionStart", "source": "compact"})
        self.assertTrue(ss_compact["triggered"])
        ss_json = json.loads(ss_compact["output"])
        self.assertEqual(ss_json["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("cotouch brief", ss_json["hookSpecificOutput"]["additionalContext"])
        ss_cursor = run_session_start_hook(be, payload={"hook_event_name": "sessionStart", "source": "compact"})
        self.assertIn("additional_context", json.loads(ss_cursor["output"]))
        ss_startup = run_session_start_hook(be, payload={"hook_event_name": "SessionStart", "source": "startup"})
        self.assertFalse(ss_startup["triggered"])
        empty_dir = Path(self._tmp.name) / "v370-empty-notes"
        empty_dir.mkdir()
        ss_empty = run_session_start_hook(empty_dir, payload={"hook_event_name": "SessionStart", "source": "compact"})
        self.assertFalse(ss_empty["triggered"])

        # 4. `cotouch auto` zero-memorization smart router:
        #    4a. Clean tree -> shape-check
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_clean = cli.main(["auto", "--root", str(be), "--format", "json"])
        self.assertEqual(rc_clean, 0)
        auto_clean = json.loads(buf.getvalue())
        self.assertEqual(auto_clean["routedTo"], "shape-check")

        #    4b. Explicit Class#method / HTTP route -> brief
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_brief = cli.main(["auto", "--root", str(be), "POST /api/orders/cancel", "--format", "json"])
        self.assertEqual(rc_brief, 0)
        auto_brief = json.loads(buf.getvalue())
        self.assertEqual(auto_brief["routedTo"], "brief")

        #    4c. Error code or natural language -> locate
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_loc = cli.main(["auto", "--root", str(be), "ERR_ORDER_TIMEOUT_9001", "--format", "json"])
        self.assertEqual(rc_loc, 0)
        auto_loc = json.loads(buf.getvalue())
        self.assertEqual(auto_loc["routedTo"], "locate")
        self.assertTrue(auto_loc.get("found"))

        #    4d. Dirty tree -> bare call stays root-only (0 cross-repo bleed), while explicit --peer catches breaking payType removal!
        _w(be / "src/main/java/acme/order/vo/OrderRespVO.java", (
            "package acme.order.vo;\n"
            "public class OrderRespVO {\n"
            "  private Long orderId;\n"
            "  private Integer payChannel;\n"
            "}\n"
        ))
        buf_bare = io.StringIO()
        with redirect_stdout(buf_bare):
            rc_bare = cli.main(["auto", "--root", str(be), "--format", "json", "--strict"])
        self.assertEqual(rc_bare, 0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_dirty = cli.main(["auto", "--root", str(be), "--peer", str(fe), "--format", "json", "--strict"])
        self.assertEqual(rc_dirty, 1)
        auto_dirty = json.loads(buf.getvalue())
        self.assertEqual(auto_dirty["routedTo"], "check-diff")
        self.assertGreater(auto_dirty["highCount"], 0)

        # 5. `uninstall_hooks` cleanly reverts all cotouch configs while keeping user's CLAUDE.md lines intact
        un = uninstall_hooks(be)
        self.assertTrue(un["ok"])
        self.assertFalse((be / ".cursor/rules/cotouch.mdc").exists())
        self.assertFalse((be / ".agent/rules/cotouch.md").exists())
        self.assertFalse((be / ".windsurf/rules/cotouch.md").exists())
        self.assertFalse((be / "AGENTS.md").exists())
        self.assertFalse((be / ".claude/settings.local.json").exists())
        self.assertFalse((be / ".git/hooks/pre-commit").exists())
        rem_claude = (be / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# Existing Team Rules", rem_claude)
        self.assertNotIn(RULE_MARKER_START, rem_claude)
        self.assertNotIn(RULE_MARKER_END, rem_claude)

        # 6. Plugin hook launcher script (`scripts/cotouch_hook.py`) fail-safe smoke check
        launcher = Path(__file__).resolve().parent.parent / "scripts/cotouch_hook.py"
        proc = subprocess.run(
            [sys.executable, str(launcher), "session-start", "--root", str(be)],
            input=json.dumps({"hook_event_name": "SessionStart", "source": "compact"}),
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cotouch guardrail active", proc.stdout)

    def test_v370_export_html_doc_swimlane_diff_layout_and_safety(self) -> None:
        """Regression guard for export-html doc-mode 5-column swimlane layout, diffMeta banners, stale code-graph bypass, focused node cap, and safe data-jmp delegation."""
        import io
        import re
        from contextlib import redirect_stdout
        from cotouch import cli
        from cotouch.export_html import export_html

        ws = Path(self._tmp.name) / "v370_export_html_ws"
        be = ws / "proj-server"
        fe = ws / "proj-web"
        be.mkdir(parents=True)
        fe.mkdir(parents=True)

        # 1. Doc mode with all 5 layers + an unknown subfolder + drift node
        gdir = be / "docs/cotouch"
        _w(gdir / "_meta/project-profile.json", json.dumps({"projectName": "acme-demo", "monitoredPrefixes": ["src/"]}) + "\n")
        _w(gdir / "capabilities/cap-project.md", "---\nstatus: ACTIVE\n---\n# Project Cap\nLinks: [[flows/project-flow]]\n")
        _w(gdir / "flows/project-flow.md", "---\nstatus: DRIFT\n---\n# Project Flow\nLinks: [[lineage/project-lin]]\n")
        _w(gdir / "lineage/project-lin.md", "---\nstatus: ACTIVE\n---\n# Project Lineage\nLinks: [[infra/project-job]]\n")
        _w(gdir / "infra/project-job.md", "---\nstatus: ACTIVE\n---\n# Project Job\nLinks: [[ledgers/project-ledger]]\n")
        _w(gdir / "ledgers/project-ledger.md", "---\nstatus: ACTIVE\n---\n# Project Ledger\n")
        _w(gdir / "misc/custom-note.md", "---\nstatus: ACTIVE\n---\n# Misc Note\n")

        doc_out = ws / "doc_graph.html"
        prof_doc = load_profile(be, gdir, required=False)
        doc_res = export_html(gdir, prof_doc, doc_out)
        self.assertEqual(doc_res["mode"], "doc")
        doc_html = doc_out.read_text(encoding="utf-8")
        # Layout & XSS/escaping safety checks in template
        self.assertIn("min-width:0", doc_html)
        self.assertIn("const DOC_LANES=", doc_html)
        self.assertIn("data-jmp=", doc_html)
        self.assertIn("hitPill", doc_html)
        self.assertNotIn('onclick="jmp(', doc_html)

        m_doc = re.search(r"const DATA=(\{.*?\});\n", doc_html)
        self.assertIsNotNone(m_doc)
        doc_data = json.loads(m_doc.group(1))
        self.assertEqual(doc_data["mode"], "doc")
        self.assertEqual(doc_data["summary"]["totalNodes"], 6)
        self.assertEqual(doc_data["summary"]["alertCount"], 1)
        self.assertEqual(doc_data["summary"]["laneCounts"]["ledgers"], 1)
        self.assertEqual(doc_data["summary"]["laneCounts"]["flows"], 2)  # flows/ + normalized misc/
        self.assertTrue(all(n.get("lane") == n.get("layer") for n in doc_data["nodes"]))
        self.assertTrue(len(doc_data["presets"]) >= 2)
        self.assertEqual(len(doc_data["tracePair"]), 2)

        # 2. Real CLI `export-html --diff` (clean tree + dirty breaking DTO removal, with stale _meta/code-graph.json present!)
        _w(be / "pom.xml", "<project><artifactId>proj-server</artifactId></project>\n")
        _w(fe / "package.json", '{"name":"proj-web","dependencies":{"vue":"^3.4.0"}}\n')
        _w(be / "src/main/java/com/acme/dto/ItemVO.java", (
            "package com.acme.dto;\n"
            "public class ItemVO {\n"
            "  private Long id;\n"
            "  private String itemName;\n"
            "  private Integer legacyScore;\n"
            "}\n"
        ))
        _w(be / "src/main/java/com/acme/controller/ItemController.java", (
            "package com.acme.controller;\n"
            "import com.acme.dto.ItemVO;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/item\")\n"
            "public class ItemController {\n"
            "  @GetMapping(\"/{id}\")\n"
            "  public ItemVO detail(@PathVariable Long id) { return new ItemVO(); }\n"
            "}\n"
        ))
        _w(fe / "src/api/item.ts", "import request from '@/utils/request';\nexport const getItem = (id: number) => request.get(`/api/item/${id}`);\n")
        _w(fe / "src/views/ItemDetail.vue", (
            "<template><div>{{ info.itemName }} - {{ info.legacyScore }}</div></template>\n"
            "<script setup lang=\"ts\">\nimport { ref } from 'vue';\nimport { getItem } from '@/api/item';\n"
            "const info = ref<any>({});\ngetItem(1).then(r => info.value = r);\n</script>\n"
        ))
        # Write a deliberately stale code-graph.json that must NOT be read or overwritten by `--diff`
        stale_cg_path = gdir / "_meta/code-graph.json"
        stale_sentinel = '{"stale": true, "nodes": {}, "edges": []}\n'
        _w(stale_cg_path, stale_sentinel)

        for d in (be, fe):
            git(d, "init")
            git(d, "config", "user.email", "t@t.local")
            git(d, "config", "user.name", "Test")
            git(d, "add", "-A")
            git(d, "commit", "-m", "init")

        # 2a. Clean tree `--diff`
        clean_out = ws / "diff_clean.html"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["export", "--root", str(be), "--peer", str(fe), "--diff", "--out", str(clean_out)])
        self.assertEqual(rc, 0)
        m_clean = re.search(r"const DATA=(\{.*?\});\n", clean_out.read_text(encoding="utf-8"))
        self.assertIsNotNone(m_clean)
        clean_data = json.loads(m_clean.group(1))
        self.assertEqual(clean_data["mode"], "swimlane")
        self.assertEqual(clean_data["diffMeta"], {"enabled": True, "changedFileCount": 0, "highCount": 0, "mediumCount": 0})
        self.assertEqual(stale_cg_path.read_text(encoding="utf-8"), stale_sentinel)

        # 2b. Dirty breaking edit `--diff`: removes `legacyScore` from ItemVO while Vue still binds it
        _w(be / "src/main/java/com/acme/dto/ItemVO.java", (
            "package com.acme.dto;\n"
            "public class ItemVO {\n"
            "  private Long id;\n"
            "  private String itemName;\n"
            "}\n"
        ))
        dirty_out = ws / "diff_dirty.html"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["export", "--root", str(be), "--peer", str(fe), "--diff", "--out", str(dirty_out)])
        self.assertEqual(rc, 0)
        dirty_html = dirty_out.read_text(encoding="utf-8")
        m_dirty = re.search(r"const DATA=(\{.*?\});\n", dirty_html)
        self.assertIsNotNone(m_dirty)
        dirty_data = json.loads(m_dirty.group(1))
        self.assertEqual(dirty_data["diffMeta"]["enabled"], True)
        self.assertEqual(dirty_data["diffMeta"]["changedFileCount"], 1)
        self.assertGreaterEqual(dirty_data["diffMeta"]["highCount"], 1)
        self.assertIn("be:class:ItemVO", dirty_data["focusIds"])
        self.assertTrue(any(f["code"] == "FRONTEND_DTO_FIELD_UNSYNCED" for f in dirty_data["findings"]), dirty_data["findings"])
        self.assertEqual(stale_cg_path.read_text(encoding="utf-8"), stale_sentinel)

        # 3. Focused diff/symbol view on a large 180-node synthetic graph must stay compact (<= 75 nodes, not drowned to 150)
        big_nodes = {f"be:class:Svc{i}": {"file": f"src/Svc{i}.java", "role": "service"} for i in range(180)}
        big_edges = [{"source": "be:class:Svc0", "target": f"be:class:Svc{i}", "relation": "CALLS"} for i in range(1, 6)]
        big_cg = {"nodes": big_nodes, "edges": big_edges, "tables": {}}
        cap_out = ws / "cap_focus.html"
        cap_res = export_html(ws / "no_docs", {"projectName": "big"}, cap_out, code_graph=big_cg, root=ws, focus_targets=["Svc0"])
        self.assertLessEqual(cap_res["nodeCount"], 32, cap_res)

    def test_v370_beginner_audit_bundled_skills_doctor_baseurl_404_bridge_noise_and_crosstalk(self) -> None:
        """Regression guard for beginner UX & 4 real-world OSS scaffold audit fixes:
        1) PyPI bundled SKILL.md parity + cotouch setup install/uninstall
        2) run_doctor defaults to Level-0 Zero-Doc on typical 10k-LOC / multi-repo apps
        3) Axios baseURL + .env / config/dev.env.js monorepo-scoped prefix matching (vue-element-admin/litemall)
        4) Java GET endpoint permission & write-table crosstalk isolation
        5) check-diff symmetric HIGH FRONTEND_ENDPOINT_ORPHANED (404 & 405) with 0 FP on synced/external URLs
        6) UNMODELED_BRIDGE_TERMS stdlib/import/package noise filtering
        7) Python multi-model same-file write-table isolation (FastAPI SQLModel models.py)
        """
        from cotouch.agent_hooks import install_hooks, uninstall_hooks
        from cotouch.assist import run_doctor
        from cotouch.audit import build_route_map
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        repo_root = Path(__file__).resolve().parent.parent
        # 1. Bundled SKILL.md files inside engine/cotouch/bundled_skills must stay byte-identical to skills/
        for sname in ("cotouch", "cotouch-audit", "cotouch-curate"):
            src_sk = repo_root / "skills" / sname / "SKILL.md"
            pkg_sk = repo_root / "engine" / "cotouch" / "bundled_skills" / sname / "SKILL.md"
            self.assertTrue(pkg_sk.is_file(), f"Missing bundled skill: {pkg_sk}")
            self.assertEqual(pkg_sk.read_text(encoding="utf-8"), src_sk.read_text(encoding="utf-8"), sname)

        # Build a realistic litemall-style monorepo: shop-admin (Vue CLI .env) + shop-wx (config/dev.env.js) + Spring Boot backend
        ws = Path(self._tmp.name) / "v370_audit_mono"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>shop-mono</artifactId></project>\n")
        _w(ws / "sql/schema.sql", "CREATE TABLE shop_goods (id BIGINT PRIMARY KEY, goods_sn VARCHAR(64), name VARCHAR(128));\n")
        _w(ws / "shop-admin-api/src/main/java/com/acme/admin/entity/ShopGoods.java", (
            "package com.acme.admin.entity;\n"
            "@TableName(\"shop_goods\")\n"
            "public class ShopGoods {\n  private Long id;\n  private String goodsSn;\n  private String name;\n}\n"
        ))
        _w(ws / "shop-admin-api/src/main/java/com/acme/admin/mapper/ShopGoodsMapper.java", (
            "package com.acme.admin.mapper;\n"
            "import com.acme.admin.entity.ShopGoods;\n"
            "public interface ShopGoodsMapper {\n"
            "  java.util.List<ShopGoods> selectByExample(Object ex);\n"
            "  int deleteByPrimaryKey(Long id);\n"
            "}\n"
        ))
        _w(ws / "shop-admin-api/src/main/resources/mapper/ShopGoodsMapper.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<mapper namespace="com.acme.admin.mapper.ShopGoodsMapper">\n'
            '  <select id="selectByExample" resultType="com.acme.admin.entity.ShopGoods">SELECT id, goods_sn, name FROM shop_goods</select>\n'
            '  <delete id="deleteByPrimaryKey">DELETE FROM shop_goods WHERE id = #{id}</delete>\n'
            '</mapper>\n'
        ))
        _w(ws / "shop-admin-api/src/main/java/com/acme/admin/service/ShopGoodsService.java", (
            "package com.acme.admin.service;\n"
            "import com.acme.admin.mapper.ShopGoodsMapper;\n"
            "import com.acme.admin.entity.ShopGoods;\n"
            "@Service\n"
            "public class ShopGoodsService {\n"
            "  @Resource private ShopGoodsMapper goodsMapper;\n"
            "  public java.util.List<ShopGoods> querySelective() { return goodsMapper.selectByExample(null); }\n"
            "  public int deleteById(Long id) { return goodsMapper.deleteByPrimaryKey(id); }\n"
            "}\n"
        ))
        _w(ws / "shop-admin-api/src/main/java/com/acme/admin/controller/AdminGoodsController.java", (
            "package com.acme.admin.controller;\n"
            "import com.acme.admin.service.ShopGoodsService;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "import org.apache.shiro.authz.annotation.RequiresPermissions;\n"
            "@RestController\n"
            "@RequestMapping(\"/admin/goods\")\n"
            "public class AdminGoodsController {\n"
            "  @Resource private ShopGoodsService goodsService;\n"
            "  @RequiresPermissions(\"admin:goods:list\")\n"
            "  @RequiresPermissionsDesc(menu = {\"Shop\", \"Goods\"}, button = \"List\")\n"
            "  @GetMapping(\"/list\")\n"
            "  public Object list() {\n"
            "    return goodsService.querySelective();\n"
            "  }\n"
            "  @RequiresPermissions(\"admin:goods:delete\")\n"
            "  @RequiresPermissionsDesc(menu = {\"Shop\", \"Goods\"}, button = \"Delete\")\n"
            "  @PostMapping(\"/delete\")\n"
            "  public Object delete(Long id) {\n"
            "    return goodsService.deleteById(id);\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "shop-admin-api/src/main/java/com/acme/admin/controller/AdminAccountController.java", (
            "package com.acme.admin.controller;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/admin/admin\")\n"
            "public class AdminAccountController {\n"
            "  @GetMapping(\"/list\")\n"
            "  public Object list() { return null; }\n"
            "}\n"
        ))
        _w(ws / "shop-wx-api/src/main/java/com/acme/wx/controller/WxGoodsController.java", (
            "package com.acme.wx.controller;\n"
            "import com.acme.admin.service.ShopGoodsService;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/wx/goods\")\n"
            "public class WxGoodsController {\n"
            "  @Resource private ShopGoodsService goodsService;\n"
            "  @GetMapping(\"/list\")\n"
            "  public Object list() { return goodsService.querySelective(); }\n"
            "}\n"
        ))
        # Sub-package A: shop-admin (Vue CLI 3 `.env.development` -> `http://localhost:8080/admin`)
        _w(ws / "shop-admin/package.json", '{"name": "shop-admin", "dependencies": {"vue": "^2.6.0", "axios": "^0.21.0"}}\n')
        _w(ws / "shop-admin/.env.development", "VUE_APP_BASE_API = 'http://localhost:8080/admin'\n")
        _w(ws / "shop-admin/src/utils/request.js", (
            "import axios from 'axios'\n"
            "const service = axios.create({ baseURL: process.env.VUE_APP_BASE_API, timeout: 5000 })\n"
            "export default service\n"
        ))
        _w(ws / "shop-admin/src/api/goods.js", (
            "import request from '@/utils/request'\n"
            "export function listGoods(query) { return request({ url: '/goods/list', method: 'get', params: query }) }\n"
            "export function deleteGoods(data) { return request({ url: '/goods/delete', method: 'post', data }) }\n"
            "export function listAdmins(query) { return request({ url: '/admin/list', method: 'get', params: query }) }\n"
            "export function pingExternal() { return request({ url: 'https://cdn.example.com/status.json', method: 'get' }) }\n"
        ))
        # Sub-package B: shop-wx (Vue CLI 2 `config/dev.env.js` -> `'"http://localhost:8080/wx"'`)
        _w(ws / "shop-wx/package.json", '{"name": "shop-wx", "dependencies": {"vue": "^2.6.0", "axios": "^0.21.0"}}\n')
        _w(ws / "shop-wx/config/dev.env.js", "module.exports = {\n  BASE_API: '\"http://localhost:8080/wx\"'\n}\n")
        _w(ws / "shop-wx/src/utils/request.js", (
            "import axios from 'axios'\n"
            "axios.defaults.baseURL = process.env.BASE_API\n"
            "export default axios\n"
        ))
        _w(ws / "shop-wx/src/api/wxGoods.js", (
            "import request from '@/utils/request'\n"
            "export function fetchWxGoods() { return request({ url: '/goods/list', method: 'get' }) }\n"
        ))

        git(ws, "init")
        git(ws, "config", "user.email", "t@t.local")
        git(ws, "config", "user.name", "Test")
        git(ws, "add", "-A")
        git(ws, "commit", "-m", "init mono")

        # 1b. `cotouch setup` installs SKILL.md alongside rules/hooks/MCP, prints IDE hint when auto-detecting fresh repo, and `--uninstall` cleans them cleanly
        auto_setup = install_hooks(ws, target="auto", warmup=True)
        self.assertTrue(auto_setup["ok"])
        self.assertIn("--target cursor", auto_setup.get("receipt", ""), auto_setup.get("receipt"))
        uninstall_hooks(ws)

        setup_res = install_hooks(ws, target="all", warmup=True)
        self.assertTrue(setup_res["ok"])
        self.assertTrue(setup_res["withSkills"])
        self.assertGreaterEqual(len(setup_res["skillsWritten"]), 9, setup_res["skillsWritten"])
        self.assertTrue((ws / ".claude/skills/cotouch/SKILL.md").is_file())
        self.assertTrue((ws / ".cursor/skills/cotouch-audit/SKILL.md").is_file())
        self.assertTrue((ws / ".agent/skills/cotouch-curate/SKILL.md").is_file())
        self.assertIn("skills/cotouch*", setup_res.get("receipt", ""))
        self.assertNotIn("--target cursor", setup_res.get("receipt", ""), setup_res.get("receipt"))
        un_res = uninstall_hooks(ws)
        self.assertTrue(un_res["ok"])
        self.assertFalse((ws / ".claude/skills/cotouch/SKILL.md").exists())
        self.assertFalse((ws / ".cursor/skills/cotouch-audit/SKILL.md").exists())
        self.assertFalse((ws / ".cursor").exists(), "Empty .cursor dir should be pruned on uninstall")
        self.assertFalse((ws / ".agent").exists(), "Empty .agent dir should be pruned on uninstall")

        # 2. `run_doctor` defaults to Level-0 Zero-Doc (never pushes a normal repo to Mode A)
        doc_res = run_doctor(ws, ws / "docs/cotouch")
        self.assertEqual(doc_res["recommendedLevel"], 0, doc_res)
        self.assertEqual(doc_res["recommendedCommand"], "cotouch setup", doc_res)
        self.assertNotIn("Mode A", doc_res["advice"], doc_res)

        # 3 & 4. Axios baseURL + .env monorepo scoping + `/admin`+`/admin/list` + Java GET permission & write-table isolation
        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        rm = build_route_map(inv, include_unused=True)
        by_ep = {f"{r['method']} {r['path']}": r for r in rm["routes"]}

        admin_list = by_ep["GET /admin/goods/list"]
        admin_del = by_ep["POST /admin/goods/delete"]
        admin_acct_list = by_ep["GET /admin/admin/list"]
        wx_list = by_ep["GET /wx/goods/list"]

        self.assertEqual(admin_list["status"], "MATCHED_REWRITTEN", admin_list)
        self.assertEqual(admin_del["status"], "MATCHED_REWRITTEN", admin_del)
        self.assertEqual(admin_acct_list["status"], "MATCHED_REWRITTEN", admin_acct_list)
        self.assertEqual(wx_list["status"], "MATCHED_REWRITTEN", wx_list)
        # Strict subpackage scoping: shop-admin matches ONLY /admin/*, shop-wx matches ONLY /wx/*
        self.assertTrue(any("shop-admin/src/api/goods.js" in c["file"] for c in admin_list["frontendClients"]), admin_list)
        self.assertTrue(any("shop-admin/src/api/goods.js" in c["file"] for c in admin_acct_list["frontendClients"]), admin_acct_list)
        self.assertFalse(any("shop-wx/" in c["file"] for c in admin_list["frontendClients"]), admin_list)
        self.assertTrue(any("shop-wx/src/api/wxGoods.js" in c["file"] for c in wx_list["frontendClients"]), wx_list)
        self.assertFalse(any("shop-admin/" in c["file"] for c in wx_list["frontendClients"]), wx_list)

        # Java GET permission & write-table isolation (stacked @RequiresPermissions + @RequiresPermissionsDesc)
        self.assertEqual(admin_list["permissions"], ["admin:goods:list"], admin_list)
        self.assertNotIn("admin:goods:delete", admin_list["permissions"], admin_list)
        self.assertEqual(admin_list["writeTables"], [], admin_list)
        self.assertEqual(admin_del["permissions"], ["admin:goods:delete"], admin_del)
        self.assertNotIn("admin:goods:list", admin_del["permissions"], admin_del)
        self.assertIn("shop_goods", admin_del["writeTables"], admin_del)

        # 5. Symmetric `check-diff` FRONTEND_ENDPOINT_ORPHANED (404 typo & 405 method mismatch & 0 FP when synced)
        goods_api = ws / "shop-admin/src/api/goods.js"
        orig_goods_js = goods_api.read_text(encoding="utf-8")
        # 5a. Typo URL `/goods/list` -> `/goods/list-broken` (404)
        _w(goods_api, orig_goods_js.replace("'/goods/list'", "'/goods/list-broken'"))
        cd_404 = run_check_diff(ws, prof, ws / "docs/cotouch", build_code_graph_payload(scan(ws, prof, {}, use_cache=False)))
        self.assertFalse(cd_404["ok"], cd_404)
        self.assertTrue(
            any(f["code"] == "FRONTEND_ENDPOINT_ORPHANED" and f["severity"] == "HIGH" for f in cd_404["findings"]),
            cd_404["findings"],
        )
        # 5b. Wrong HTTP verb `get` -> `delete` on `/goods/list` (405)
        _w(goods_api, orig_goods_js.replace("method: 'get'", "method: 'delete'", 1))
        cd_405 = run_check_diff(ws, prof, ws / "docs/cotouch", build_code_graph_payload(scan(ws, prof, {}, use_cache=False)))
        self.assertFalse(cd_405["ok"], cd_405)
        f405 = [f for f in cd_405["findings"] if f["code"] == "FRONTEND_ENDPOINT_ORPHANED"]
        self.assertTrue(f405 and "GET" in f405[0]["allowedMethods"], cd_405["findings"])
        # 5c. Synced rename on BOTH frontend & backend -> 0 FP!
        ctrl_fp = ws / "shop-admin-api/src/main/java/com/acme/admin/controller/AdminGoodsController.java"
        orig_ctrl = ctrl_fp.read_text(encoding="utf-8")
        _w(goods_api, orig_goods_js.replace("'/goods/list'", "'/goods/catalog'"))
        _w(ctrl_fp, orig_ctrl.replace('"/list"', '"/catalog"'))
        cd_sync = run_check_diff(ws, prof, ws / "docs/cotouch", build_code_graph_payload(scan(ws, prof, {}, use_cache=False)))
        self.assertFalse(
            any(f["code"] == "FRONTEND_ENDPOINT_ORPHANED" for f in cd_sync["findings"]),
            cd_sync["findings"],
        )
        # Restore clean working tree
        _w(goods_api, orig_goods_js)
        _w(ctrl_fp, orig_ctrl)

        # 6. UNMODELED_BRIDGE_TERMS filters stdlib/package/member-access noise while preserving real business error codes
        br_ws = Path(self._tmp.name) / "v370_bridge_noise"
        br_ws.mkdir(parents=True)
        _w(br_ws / "pom.xml", "<project><artifactId>bridge-noise</artifactId></project>\n")
        _w(br_ws / "src/main/java/com/acme/svc/SettleService.java", (
            "package com.acme.svc;\n"
            "import com.fasterxml.jackson.databind.ObjectMapper;\n"
            "import org.springframework.web.bind.annotation.RestController;\n"
            "public class SettleService {\n"
            "  public String freeze() {\n"
            "    String s = this.items.toString();\n"
            "    return \"ERR_SETTLEMENT_FREEZE_409\";\n"
            "  }\n"
            "}\n"
        ))
        _w(br_ws / "src/main/java/com/acme/err/ErrorCatalog.java", (
            "package com.acme.err;\n"
            "import com.fasterxml.jackson.databind.ObjectMapper;\n"
            "import org.springframework.web.bind.annotation.RestController;\n"
            "public class ErrorCatalog {\n"
            "  public static final String FREEZE = \"ERR_SETTLEMENT_FREEZE_409\";\n"
            "  public String dump() { return this.items.toString(); }\n"
            "}\n"
        ))
        # Extra dummy files so df=2 passes the statistical rarity gate (`2 <= df <= cap`)
        for i in range(6):
            _w(br_ws / f"src/main/java/com/acme/other/Dummy{i}.java", f"package com.acme.other;\npublic class Dummy{i} {{ int x = {i}; }}\n")
        prof_b = load_profile(br_ws, br_ws / "docs/cotouch", required=False)
        cg_b = build_code_graph_payload(scan(br_ws, prof_b, {}, use_cache=False))
        br_out = build_brief(br_ws, prof_b, br_ws / "docs/cotouch", {}, ["SettleService"], cg=cg_b)
        ub_spots = [bs for bs in (br_out.get("blindSpots") or ()) if bs.get("kind") == "UNMODELED_BRIDGE_TERMS"]
        all_ub_terms = [t for bs in ub_spots for t in (bs.get("terms") or ())]
        self.assertIn("err_settlement_freeze_409", all_ub_terms, br_out.get("blindSpots"))
        for bad_tok in all_ub_terms:
            self.assertFalse(
                bad_tok.startswith(("com.fasterxml.", "org.springframework.", "this.", "java.")),
                f"Noise token leaked into UNMODELED_BRIDGE_TERMS: {bad_tok}",
            )

        # 7. Python multi-model same-file write-table isolation (FastAPI SQLModel `app/models.py`)
        py_ws = Path(self._tmp.name) / "v370_py_multimodel"
        py_ws.mkdir(parents=True)
        _w(py_ws / "pyproject.toml", "[project]\nname = 'fastapi-multi'\n")
        _w(py_ws / "app/models.py", (
            "from sqlmodel import SQLModel, Field\n"
            "class User(SQLModel, table=True):\n"
            "    id: int | None = Field(default=None, primary_key=True)\n"
            "    email: str\n"
            "class Item(SQLModel, table=True):\n"
            "    id: int | None = Field(default=None, primary_key=True)\n"
            "    title: str\n"
            "class ItemCreate(SQLModel):\n"
            "    title: str\n"
        ))
        _w(py_ws / "app/routes/items.py", (
            "from fastapi import APIRouter\n"
            "from app.models import Item, ItemCreate\n"
            "router = APIRouter(prefix='/api/v1/items')\n"
            "@router.post('/')\n"
            "def create_item(session, item_in: ItemCreate):\n"
            "    db_item = Item.model_validate(item_in)\n"
            "    session.add(db_item)\n"
            "    session.commit()\n"
            "    return db_item\n"
        ))
        _w(py_ws / "app/routes/users.py", (
            "from fastapi import APIRouter\n"
            "from app.models import User\n"
            "router = APIRouter(prefix='/api/v1/users')\n"
            "@router.post('/')\n"
            "def create_user(session, user_in):\n"
            "    db_user = User.model_validate(user_in)\n"
            "    session.add(db_user)\n"
            "    session.commit()\n"
            "    return db_user\n"
        ))
        prof_py = load_profile(py_ws, py_ws / "docs/cotouch", required=False)
        inv_py = scan(py_ws, prof_py, {}, use_cache=False)
        py_writes = {
            (e["source"], e["target"])
            for e in inv_py["edges"]
            if e["relation"] == "WRITES_TABLE"
        }
        self.assertIn(("be:py:app/routes/items.py", "db:table:item"), py_writes, py_writes)
        self.assertNotIn(("be:py:app/routes/items.py", "db:table:user"), py_writes, py_writes)
        self.assertIn(("be:py:app/routes/users.py", "db:table:user"), py_writes, py_writes)
        self.assertNotIn(("be:py:app/routes/users.py", "db:table:item"), py_writes, py_writes)

        # 8. Retest fixes: (a) preserve `http://`/`https://`/`//` inside baseURL string literals while stripping real `//` comments,
        #    and (b) Rule 11b Tier-2 `be_strip` fallback catches FE 404 edits in separated dual repos even without statically parsed `baseURL`
        from cotouch.gateway import _parse_fe_baseurl_rules

        js_proto_rel = (
            "// baseURL: 'http://commented-out.example.com/ignored'\n"
            "axios.defaults.baseURL = process.env.NODE_ENV == 'development' ? '//api.example.com/api/v1' : '//api.example.com/api/v1' // env switch\n"
            "const client2 = axios.create({\n"
            "  baseURL: isDev ?\n"
            "    'http://localhost:8080/portal' :\n"
            "    'https://prod.example.com/portal' // prod\n"
            "})\n"
        )
        parsed_r = _parse_fe_baseurl_rules(js_proto_rel, "src/utils/axios.js", {})
        parsed_repls = [r["replacement"] for r in parsed_r]
        self.assertIn("/api/v1/", parsed_repls, parsed_r)
        self.assertIn("/portal/", parsed_repls, parsed_r)
        self.assertNotIn("/ignored/", parsed_repls, parsed_r)

        dual_parent = Path(self._tmp.name) / "v370_dual_strip_404"
        dual_be = dual_parent / "mall-be"
        dual_fe = dual_parent / "mall-fe"
        dual_be.mkdir(parents=True)
        dual_fe.mkdir(parents=True)
        _w(dual_be / "pom.xml", "<project><artifactId>mall-be</artifactId></project>\n")
        _w(dual_be / "src/main/java/com/acme/api/UserApiController.java", (
            "package com.acme.api;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "@RequestMapping(\"/api/v1\")\n"
            "public class UserApiController {\n"
            "  @GetMapping(\"/user/info\")\n"
            "  public Object getUserInfo() { return null; }\n"
            "}\n"
        ))
        _w(dual_fe / "package.json", '{"name": "mall-fe", "dependencies": {"vue": "^3.4.0", "axios": "^1.6.0"}}\n')
        _w(dual_fe / "src/api/user.js", (
            "import axios from 'axios'\n"
            "export function getUserInfo() { return axios.get('/user/info') }\n"
        ))
        for repo_d in (dual_be, dual_fe):
            git(repo_d, "init")
            git(repo_d, "config", "user.email", "t@t.local")
            git(repo_d, "config", "user.name", "Test")
            git(repo_d, "add", "-A")
            git(repo_d, "commit", "-m", "init")

        # 8a. Without any `baseURL` file in FE, changing `/user/info` -> `/user/info-404` MUST still be blocked via Tier-2 `be_strip`!
        from cotouch.cli import _build_runtime_context

        fe_user_js = dual_fe / "src/api/user.js"
        orig_user_js = fe_user_js.read_text(encoding="utf-8")
        _w(fe_user_js, orig_user_js.replace("'/user/info'", "'/user/info-404'"))
        _root_d, _gdir_d, prof_dual, dual_sibs = _build_runtime_context(dual_fe, repo_specs=[str(dual_be)], required=False)
        self.assertTrue(dual_sibs, prof_dual)
        cd_dual_404 = run_check_diff(
            dual_fe,
            prof_dual,
            dual_fe / "docs/cotouch",
            build_code_graph_payload(scan(dual_fe, prof_dual, dual_sibs, use_cache=False)),
        )
        self.assertFalse(cd_dual_404["ok"], cd_dual_404)
        self.assertTrue(
            any(f["code"] == "FRONTEND_ENDPOINT_ORPHANED" and f["severity"] == "HIGH" for f in cd_dual_404["findings"]),
            cd_dual_404["findings"],
        )
        _w(fe_user_js, orig_user_js)

        # 8b. Adding protocol-relative `axios.defaults.baseURL = ... ? '//api.example.com/api/v1' : ...` upgrades route-map to MATCHED_REWRITTEN
        _w(dual_fe / "src/utils/axios.js", (
            "import axios from 'axios'\n"
            "axios.defaults.baseURL = process.env.NODE_ENV == 'development' ? '//api.example.com/api/v1' : '//api.example.com/api/v1'\n"
            "export default axios\n"
        ))
        rm_dual = build_route_map(scan(dual_fe, prof_dual, dual_sibs, use_cache=False), include_unused=True)
        dual_ep = {f"{r['method']} {r['path']}": r for r in rm_dual["routes"]}["GET /api/v1/user/info"]
        self.assertEqual(dual_ep["status"], "MATCHED_REWRITTEN", dual_ep)

    def test_spring_parser_long_multiline_return_and_lambda_do_not_drop_controller(self) -> None:
        """v3.7.1 P0 & Windows cp936 regression guard:
        1) >220-char multiline nested constructor inside CommonResult<Boolean> return success(...)
        2) >220-char multiline CommonResult<?> DTO inference still extracts OrderSummaryRespVO
        3) Stream Lambda with semicolons inside return CommonResult.success(...) does not raise or drop controller
        4) Java 15+ text blocks with unbalanced delimiters & char literals inside controller do not drop endpoints
        5) Repo-wide AST invariant: zero subprocess.*(..., text=True|universal_newlines=True) without explicit encoding=
        """
        import ast

        java_src = """package com.acme.plan.controller;
import java.util.List;
import java.util.stream.Collectors;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api/plans")
public class PlanWorkflowController {

    @PostMapping("/save")
    public CommonResult<Boolean> savePlan(@RequestBody PlanSaveReqVO req) {
        return success(planApplicationService.saveWorkflowPlanWithAuditTrail(
            new CreatePlanCommand(
                req.getTenantId(),
                req.getOrganizationCode(),
                req.getWorkflowDefinitionKey(),
                req.getPrimaryOwnerUserId(),
                req.getSecondaryReviewerUserId(),
                req.getEffectiveStartTimestamp(),
                req.getEffectiveEndTimestamp(),
                req.getExtendedMetadataPayload()
            )
        ));
    }

    @GetMapping("/summary/{id}")
    public CommonResult<?> getSummary(@PathVariable Long id) {
        return CommonResult.success(
            new OrderSummaryRespVO(
                id,
                summaryRepository.loadPrimaryTitleByOrderId(id),
                summaryRepository.loadSecondaryDescriptionByOrderId(id),
                summaryRepository.loadComputedGrandTotalCentsByOrderId(id),
                summaryRepository.loadFormattedSettlementStateLabelByOrderId(id)
            )
        );
    }

    @GetMapping("/items")
    public CommonResult<?> listItems() {
        return CommonResult.success(
            rawItems.stream().map(one -> {
                LineItemRespVO vo = new LineItemRespVO();
                vo.setId(one.getId());
                vo.setLabel(one.getLabel());
                return vo;
            }).collect(Collectors.toList())
        );
    }

    @PostMapping("/preview")
    public CommonResult<String> previewTemplate(@RequestParam(defaultValue = ",") String sep) {
        char closer = ')';
        String tpl = \"\"\"
            {"hint": "unbalanced ) inside Java text block", "close": ")"}
            \"\"\";
        return success(tpl + sep + closer);
    }
}
"""
        eps = parse_spring_controller(java_src, "src/main/java/com/acme/plan/controller/PlanWorkflowController.java")
        by_key = {(e["method"], e["path"]): e for e in eps}
        self.assertEqual(
            set(by_key.keys()),
            {
                ("POST", "/api/plans/save"),
                ("GET", "/api/plans/summary/{id}"),
                ("GET", "/api/plans/items"),
                ("POST", "/api/plans/preview"),
            },
            eps,
        )
        self.assertIn("OrderSummaryRespVO", by_key[("GET", "/api/plans/summary/{id}")].get("inferredResponseTypes") or [], by_key)
        self.assertIn("LineItemRespVO", by_key[("GET", "/api/plans/items")].get("inferredResponseTypes") or [], by_key)

        # Full scan must emit zero ROUTE_PARSE_SKIPPED warnings
        ws = Path(self._tmp.name) / "v371_long_spring_ctrl"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>plan-svc</artifactId></project>\n")
        _w(ws / "src/main/java/com/acme/plan/controller/PlanWorkflowController.java", java_src)
        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        self.assertFalse(
            [w for w in (inv.get("warnings") or ()) if "ROUTE_PARSE_SKIPPED" in w],
            inv.get("warnings"),
        )
        self.assertEqual(len(inv.get("endpoints") or ()), 4, inv.get("endpoints"))

        # Repo-wide AST invariant: every subprocess.* call using text=True / universal_newlines=True must set encoding=
        repo_root = Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for sub in ("engine", "scripts", "tests", "benchmarks", "gates"):
            base = repo_root / sub
            if not base.is_dir():
                continue
            for pyf in sorted(base.rglob("*.py")):
                tree = ast.parse(pyf.read_text(encoding="utf-8", errors="replace"), filename=str(pyf))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    fn = node.func
                    if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "subprocess"):
                        continue
                    kw = {k.arg: k.value for k in node.keywords if k.arg}
                    uses_text = any(
                        (k in kw and isinstance(kw[k], ast.Constant) and kw[k].value is True)
                        for k in ("text", "universal_newlines")
                    )
                    if uses_text and "encoding" not in kw:
                        offenders.append(f"{pyf.relative_to(repo_root).as_posix()}:{node.lineno}")
        self.assertEqual(offenders, [], f"subprocess text-mode calls missing explicit encoding=: {offenders}")

    def test_v380_root_only_default_scope_explicit_peers_and_doc_invariants(self) -> None:
        """v3.8.0 security boundary & documentation invariants:
        1) Bare CLI & MCP calls are strictly root-only (zero sibling auto-discovery, zero parent mesh registry probing)
        2) Explicit `--peer` / MCP `peers` / `default_peers` & `cotouch setup --peer` cleanly bridge separated repos
        3) `uninstall_hooks` removes empty managed IDE directories
        4) README budget (<160 lines), valid local links, bundled_skills byte parity, and 6-manifest version parity
        """
        import io
        import re
        from contextlib import redirect_stdout
        import cotouch
        from cotouch import cli
        from cotouch.agent_hooks import install_hooks, uninstall_hooks
        from cotouch.assist import run_doctor
        from cotouch.cli import _build_runtime_context
        from cotouch.mcp_server import handle_mcp_request

        ws = Path(self._tmp.name) / "v380_trust_boundary"
        be = ws / "be"
        fe = ws / "fe"
        be.mkdir(parents=True)
        fe.mkdir(parents=True)

        _w(be / "pom.xml", "<project><artifactId>order-api</artifactId></project>\n")
        _w(be / "src/main/java/acme/vo/OrderVO.java", (
            "package acme.vo;\n"
            "public class OrderVO {\n"
            "  private Long id;\n"
            "  private String payType;\n"
            "}\n"
        ))
        _w(be / "src/main/java/acme/web/OrderController.java", (
            "package acme.web;\n"
            "import acme.vo.OrderVO;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n"
            "public class OrderController {\n"
            "  @GetMapping(\"/api/orders/detail\")\n"
            "  public OrderVO detail() { return new OrderVO(); }\n"
            "}\n"
        ))

        _w(fe / "package.json", '{"name": "order-web", "dependencies": {"vue": "^3.4.0", "axios": "^1.7.0"}}\n')
        _w(fe / "src/api/order.ts", (
            "import axios from 'axios';\n"
            "export interface OrderVO { id: number; payType: string; }\n"
            "export const fetchDetail = () => axios.get<OrderVO>('/api/orders/detail');\n"
        ))

        for repo_dir in (be, fe):
            git(repo_dir, "init", "-q")
            git(repo_dir, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(repo_dir, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")

        # Plant a parent `.cotouch/contract-registry.json` AND an uncommitted breaking diff inside sibling `fe`
        parent_reg = ws / ".cotouch" / "contract-registry.json"
        _w(parent_reg, json.dumps({
            "members": [
                {"alias": "be", "path": str(be)},
                {"alias": "fe", "path": str(fe)},
            ],
            "crossRepoHttpLinks": [
                {"fromRepo": "fe", "fromFile": "src/api/order.ts", "rawUrl": "/api/orders/detail", "toRepo": "be", "toEndpoint": "GET /api/orders/detail", "toHandler": "OrderController#detail"},
            ],
            "gatewayRewrites": [],
        }))
        _w(fe / "src/api/order.ts", (
            "import axios from 'axios';\n"
            "export interface OrderVO { id: number; payType: string; }\n"
            "export const fetchDetail = () => axios.get<OrderVO>('/api/orders/detail-broken-404');\n"
        ))

        # 1. Bare CLI calls on `be` MUST stay strictly confined to `be` (zero sibling attachment, zero parent registry read)
        _r, _gd, prof_bare, sib_bare = _build_runtime_context(be, required=False)
        self.assertEqual(sib_bare, {}, sib_bare)
        self.assertNotIn("_meshRegistryPath", prof_bare)

        doc_bare = run_doctor(be, be / "docs/cotouch", [])
        self.assertEqual(doc_bare["signals"]["siblingReposAvailable"], 0, doc_bare)

        buf_cd = io.StringIO()
        with redirect_stdout(buf_cd):
            rc_cd = cli.main(["check-diff", "--root", str(be), "--format", "json", "--strict"])
        self.assertEqual(rc_cd, 0)
        cd_bare_json = json.loads(buf_cd.getvalue())
        self.assertEqual(cd_bare_json["findings"], [], cd_bare_json)

        # Bare `install_hooks` warms up `be` only, and `uninstall_hooks` leaves no empty `.cursor` / `.windsurf` dirs
        res_bare_setup = install_hooks(be, target="all", warmup=True)
        self.assertEqual(res_bare_setup["warmup"]["siblings"], [], res_bare_setup["warmup"])
        un_res = uninstall_hooks(be)
        self.assertTrue(un_res["ok"])
        for empty_cand in (".cursor", ".windsurf", ".agent", ".codex"):
            self.assertFalse((be / empty_cand).exists(), f"{empty_cand} left behind after uninstall")

        # 2. Bare MCP calls MUST be root-only, and schema MUST advertise root-only default scope
        tools_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, default_root=be)
        peers_descs = [
            t["inputSchema"]["properties"]["peers"]["description"]
            for t in tools_resp["result"]["tools"]
            if "peers" in t["inputSchema"].get("properties", {})
        ]
        self.assertTrue(peers_descs)
        for d in peers_descs:
            self.assertIn("root-only", d)
            self.assertNotIn("auto-discovered", d)

        mcp_cd_bare = handle_mcp_request({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "cotouch_check_diff", "arguments": {}},
        }, default_root=be)
        self.assertEqual(mcp_cd_bare["result"]["structuredContent"]["findings"], [])

        # Explicit `peers` (or `default_peers` from `cotouch mcp --peer`) bridges `fe` and catches the 404 diff!
        mcp_cd_peer = handle_mcp_request({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "cotouch_check_diff", "arguments": {"peers": [str(fe)]}},
        }, default_root=be)
        peer_findings = mcp_cd_peer["result"]["structuredContent"]["findings"]
        self.assertTrue(any(f["code"] == "FRONTEND_ENDPOINT_ORPHANED" for f in peer_findings), peer_findings)

        mcp_cd_default_peer = handle_mcp_request({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "cotouch_check_diff", "arguments": {}},
        }, default_root=be, default_peers=[str(fe)])
        def_peer_findings = mcp_cd_default_peer["result"]["structuredContent"]["findings"]
        self.assertTrue(any(f["code"] == "FRONTEND_ENDPOINT_ORPHANED" for f in def_peer_findings), def_peer_findings)

        # 3. `cotouch setup --peer ../fe` persists `--peer "../fe"` across Claude hooks, always-on rules, MCP, Codex & Git hooks
        res_peer_setup = install_hooks(be, target="all", peer_specs=["../fe"], warmup=True)
        self.assertEqual(len(res_peer_setup["warmup"]["siblings"]), 1, res_peer_setup["warmup"])
        claude_cfg = json.loads((be / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertIn('--peer "../fe"', claude_cfg["hooks"]["Stop"][0]["hooks"][0]["command"])
        self.assertIn('--peer "../fe"', (be / ".cursor/rules/cotouch.mdc").read_text(encoding="utf-8"))
        self.assertIn('--peer "../fe"', (be / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertIn("../fe", (be / ".cursor/mcp.json").read_text(encoding="utf-8"))
        self.assertIn("../fe", (be / ".codex/config.toml").read_text(encoding="utf-8"))
        self.assertIn('--peer "../fe"', (be / ".git/hooks/pre-commit").read_text(encoding="utf-8"))
        uninstall_hooks(be)

        # 4. Repo-wide README, Charter, Skill parity & 6-manifest version parity guards
        repo_root = Path(__file__).resolve().parent.parent
        link_re = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
        for rm_name in ("README.md", "README.zh-CN.md"):
            rm_path = repo_root / rm_name
            rm_text = rm_path.read_text(encoding="utf-8")
            rm_lines = rm_text.splitlines()
            self.assertLess(len(rm_lines), 160, f"{rm_name} exceeded 160-line budget ({len(rm_lines)} lines)")
            self.assertNotIn("scripts/cotouch_cli.py", rm_text, f"{rm_name} leaked internal scripts/cotouch_cli.py")
            for target in link_re.findall(rm_text):
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                self.assertTrue((repo_root / target).exists(), f"Broken relative link in {rm_name}: {target}")

        for req_doc in ("AGENTS.md", "CLAUDE.md", "docs/guide-zero-config.md", "docs/governance-vault.md"):
            self.assertTrue((repo_root / req_doc).is_file(), f"Missing required doc: {req_doc}")
        self.assertIn("@AGENTS.md", (repo_root / "CLAUDE.md").read_text(encoding="utf-8"))

        for sname in ("cotouch", "cotouch-audit", "cotouch-curate"):
            src_skill = (repo_root / "skills" / sname / "SKILL.md").read_text(encoding="utf-8")
            bundled_skill = (repo_root / "engine" / "cotouch" / "bundled_skills" / sname / "SKILL.md").read_text(encoding="utf-8")
            self.assertEqual(src_skill, bundled_skill, f"Drift between skills/{sname}/SKILL.md and bundled_skills/{sname}/SKILL.md")
            for target in link_re.findall(src_skill):
                self.assertTrue(
                    target.startswith("https://"),
                    f"Non-HTTPS or relative link inside skills/{sname}/SKILL.md breaks vally valid-refs: {target}",
                )

        expected_ver = cotouch.__version__
        pyproj_txt = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{expected_ver}"', pyproj_txt)
        for jpath in ("plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "gemini-extension.json"):
            jdata = json.loads((repo_root / jpath).read_text(encoding="utf-8"))
            self.assertEqual(jdata["version"], expected_ver, f"Version drift in {jpath}: {jdata['version']} != {expected_ver}")

    def test_demo_catches_frontend_omission_and_cleans_up(self) -> None:
        import io
        import os
        from cotouch.demo import run_demo

        base = Path(self._tmp.name) / "demo_base"
        base.mkdir()
        repo_root = Path(__file__).resolve().parent.parent
        before_ls = sorted(os.listdir(Path.cwd()))
        before_st = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8",
        ).stdout
        buf = io.StringIO()
        rc = run_demo(lang="zh", out=buf, base_dir=base)
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        self.assertIn("orderDetail.vue", out)
        self.assertIn("拦住", out)
        self.assertIn("cotouch setup", out)
        self.assertEqual(list(base.iterdir()), [], "demo temp dir not cleaned")
        self.assertEqual(sorted(os.listdir(Path.cwd())), before_ls)
        self.assertEqual(
            subprocess.run(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                capture_output=True, text=True, encoding="utf-8",
            ).stdout,
            before_st,
        )

    def test_demo_keep_leaves_project(self) -> None:
        import io
        import shutil
        from cotouch.demo import run_demo

        base = Path(self._tmp.name) / "demo_keep_base"
        base.mkdir()
        buf = io.StringIO()
        rc = run_demo(keep=True, lang="en", out=buf, base_dir=base)
        out = buf.getvalue()
        try:
            self.assertEqual(rc, 0, out)
            children = list(base.iterdir())
            self.assertEqual(len(children), 1, children)
            kept = children[0]
            self.assertTrue((kept / "mall-server" / ".git").exists())
            self.assertTrue((kept / "mall-admin-web").is_dir())
            self.assertIn(str(kept), out)
        finally:
            if base.exists():
                shutil.rmtree(base, ignore_errors=True)

    def test_demo_without_git_exits_2(self) -> None:
        import io
        import unittest.mock
        from cotouch.demo import run_demo

        base = Path(self._tmp.name) / "demo_nogit_base"
        base.mkdir()
        buf = io.StringIO()
        with unittest.mock.patch("cotouch.demo.shutil.which", return_value=None):
            rc = run_demo(lang="zh", out=buf, base_dir=base)
        out = buf.getvalue()
        self.assertEqual(rc, 2, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(list(base.iterdir()), [])

    def test_demo_detect_lang(self) -> None:
        import io
        import os
        import unittest.mock
        from cotouch.demo import detect_lang, run_demo

        with unittest.mock.patch.dict(os.environ, {"LANG": "zh_CN.UTF-8"}, clear=True):
            self.assertEqual(detect_lang(), "zh")
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            with unittest.mock.patch("cotouch.demo.locale.getlocale", return_value=("Chinese (Simplified)_China", "936")):
                self.assertEqual(detect_lang(), "zh")
            with unittest.mock.patch("cotouch.demo.locale.getlocale", return_value=("English_United States", "1252")):
                self.assertEqual(detect_lang(), "en")

        base = Path(self._tmp.name) / "demo_en_base"
        base.mkdir()
        buf = io.StringIO()
        rc = run_demo(lang="en", out=buf, base_dir=base)
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        self.assertIn("caught", out)
        self.assertNotIn("拦住", out)

    def test_demo_isolated_from_user_git_config(self) -> None:
        import io
        import os
        import stat
        import unittest.mock
        from cotouch.demo import run_demo

        hooks_dir = Path(self._tmp.name) / "hostile_hooks"
        hooks_dir.mkdir()
        pre_commit = hooks_dir / "pre-commit"
        pre_commit.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        pre_commit.chmod(pre_commit.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        cfg = Path(self._tmp.name) / "hostile.gitconfig"
        cfg.write_text(
            f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {hooks_dir.as_posix()}\n",
            encoding="utf-8",
            newline="\n",
        )
        base = Path(self._tmp.name) / "demo_gitcfg_base"
        base.mkdir()
        buf = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(cfg)}):
            rc = run_demo(lang="en", out=buf, base_dir=base)
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(list(base.iterdir()), [])

    def test_demo_handles_unicode_space_path(self) -> None:
        import io
        from cotouch.demo import run_demo

        base = Path(self._tmp.name) / "用户 目录"
        base.mkdir()
        buf = io.StringIO()
        rc = run_demo(lang="zh", out=buf, base_dir=base)
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(list(base.iterdir()), [])

    def test_demo_cleans_up_on_interrupt(self) -> None:
        import io
        import unittest.mock
        from cotouch.demo import run_demo

        base = Path(self._tmp.name) / "demo_interrupt_base"
        base.mkdir()
        buf = io.StringIO()
        with unittest.mock.patch("cotouch.check_diff.run_check_diff", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run_demo(lang="zh", out=buf, base_dir=base)
        self.assertEqual(list(base.iterdir()), [])

    def test_demo_cli_survives_non_utf8_stdout(self) -> None:
        import os

        repo_root = Path(__file__).resolve().parent.parent
        tmp_cwd = Path(self._tmp.name) / "demo_cp1252_cwd"
        tmp_cwd.mkdir()
        env = {
            k: v for k, v in os.environ.items()
            if k not in ("LC_ALL", "LC_MESSAGES", "LANGUAGE")
        }
        env.update({
            "PYTHONPATH": str(repo_root / "engine"),
            "PYTHONIOENCODING": "cp1252",
            "LANG": "zh_CN.UTF-8",
        })
        proc = subprocess.run(
            [sys.executable, "-m", "cotouch", "demo"],
            cwd=str(tmp_cwd),
            env=env,
            capture_output=True,
        )
        stderr_txt = proc.stderr.decode("utf-8", errors="replace")
        stdout_txt = proc.stdout.decode("utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, stderr_txt)
        self.assertNotIn("UnicodeEncodeError", stderr_txt)
        self.assertIn("拦住", stdout_txt)

    def test_demo_cli_parser(self) -> None:
        args = cli.build_parser().parse_args(["demo", "--keep"])
        self.assertTrue(args.keep)
        self.assertIs(args.fn, cli.cmd_demo)

    def test_readme_hero_targets_newcomers(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for name, trust, gif in (
            ("README.zh-CN.md", "代码不出本机", "assets/demo.gif"),
            ("README.md", "never leaves your machine", "assets/demo-en.gif"),
        ):
            lines = (repo_root / name).read_text(encoding="utf-8").splitlines()
            head = "\n".join(lines[:60])
            self.assertIn("cotouch demo", head, name)
            self.assertIn(gif, head, name)
            self.assertIn(trust, "\n".join(lines[:30]), name)
            self.assertLess(len(lines), 160, name)

    def test_check_diff_and_demo_survive_diff_prefix_gitconfig(self) -> None:
        import argparse
        import ast
        import io
        import os
        import unittest.mock
        from cotouch.check_diff import collect_diff_deltas, run_check_diff
        from cotouch.cli import _ctx, _get_code_graph
        from cotouch.demo import DEMO_BACKEND_FILES, DEMO_FRONTEND_FILES, run_demo

        # Build a standard dual-repo fixture with an uncommitted backend DTO field rename
        ws = Path(self._tmp.name) / "diff_prefix_ws"
        be = ws / "mall-server"
        fe = ws / "mall-admin-web"
        for rel, content in DEMO_BACKEND_FILES.items():
            _w(be / rel, content)
        for rel, content in DEMO_FRONTEND_FILES.items():
            _w(fe / rel, content)
        for r_dir in (be, fe):
            git(r_dir, "init", "-q")
            git(r_dir, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(r_dir, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
        order_fp = be / "src/main/java/com/acme/mall/model/MallOrder.java"
        xml_fp = be / "src/main/resources/mapper/MallOrderMapper.xml"
        _w(order_fp, order_fp.read_text(encoding="utf-8").replace("payChannel", "paymentMethod"))
        _w(xml_fp, xml_fp.read_text(encoding="utf-8").replace('property="payChannel"', 'property="paymentMethod"'))

        # Also build an unborn repo (staged without HEAD) to exercise the --cached fallback path
        unborn = ws / "unborn-repo"
        _w(unborn / "src/App.java", "public class App { int x = 1; }\n")
        git(unborn, "init", "-q")
        git(unborn, "add", "-A")

        configs = (
            ("noprefix", "[diff]\n\tnoprefix = true\n"),
            ("mnemonic", "[diff]\n\tmnemonicPrefix = true\n"),
            ("both", "[diff]\n\tnoprefix = true\n\tmnemonicPrefix = true\n"),
        )
        for label, cfg_body in configs:
            cfg = Path(self._tmp.name) / f"diff_{label}.gitconfig"
            cfg.write_text(cfg_body, encoding="utf-8", newline="\n")
            base = Path(self._tmp.name) / f"demo_diff_{label}"
            base.mkdir()
            buf = io.StringIO()
            with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(cfg)}):
                rc = run_demo(lang="en", out=buf, base_dir=base)
                self.assertEqual(rc, 0, f"{label}: {buf.getvalue()}")

                ns = argparse.Namespace(root=str(be), graph_dir="docs/cotouch", repo=[], peer=[str(fe)], discover_peers=False)
                root, gdir, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(root, gdir, prof, sib, refresh=True)
                cd = run_check_diff(root, prof, gdir, cg)
                high_codes = [f["code"] for f in cd["findings"] if f["severity"] == "HIGH"]
                self.assertIn("FRONTEND_DTO_FIELD_UNSYNCED", high_codes, f"{label}: {cd}")

                unborn_deltas = collect_diff_deltas(unborn)
                self.assertIn("src/App.java", unborn_deltas, f"{label}: {unborn_deltas}")

        # Permanent AST guard: every unified-patch git command in engine/cotouch/ must pin a/ b/ prefixes, --no-color, and --no-ext-diff
        repo_root = Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for pyf in sorted((repo_root / "engine" / "cotouch").rglob("*.py")):
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            for node in ast.walk(tree):
                lits: list[str] = []
                if isinstance(node, ast.List):
                    lits = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                elif isinstance(node, ast.Call):
                    lits = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                else:
                    continue
                is_diff_patch = "diff" in lits and "-U0" in lits
                is_log_patch = "log" in lits and "-p" in lits
                if is_diff_patch or is_log_patch:
                    required = ("--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/")
                    missing = [flag for flag in required if flag not in lits]
                    if missing:
                        offenders.append(f"{pyf.relative_to(repo_root).as_posix()}:{node.lineno} missing {missing}")
        self.assertEqual(offenders, [], f"git patch calls missing deterministic prefix/color flags: {offenders}")

    def test_demo_ts_and_vue_have_distinct_consequences(self) -> None:
        import io
        from cotouch.demo import run_demo

        base_zh = Path(self._tmp.name) / "demo_conseq_zh"
        base_zh.mkdir()
        buf_zh = io.StringIO()
        self.assertEqual(run_demo(lang="zh", out=buf_zh, base_dir=base_zh), 0)
        out_zh = buf_zh.getvalue()
        self.assertIn("类型定义与后端不一致，引用它的页面会取不到值", out_zh)
        self.assertIn("上线后前端按旧字段取值，页面会显示 undefined", out_zh)

        base_en = Path(self._tmp.name) / "demo_conseq_en"
        base_en.mkdir()
        buf_en = io.StringIO()
        self.assertEqual(run_demo(lang="en", out=buf_en, base_dir=base_en), 0)
        out_en = buf_en.getvalue()
        self.assertIn("Type definition no longer matches the backend; pages using it will get empty values", out_en)
        self.assertIn("In production the frontend reads the old field and renders undefined", out_en)

    def test_demo_failure_with_keep_prints_kept_path(self) -> None:
        import io
        import shutil
        import unittest.mock
        from cotouch.demo import run_demo

        base = Path(self._tmp.name) / "demo_fail_keep"
        base.mkdir()
        buf = io.StringIO()
        try:
            with unittest.mock.patch("cotouch.check_diff.run_check_diff", return_value={"ok": True, "findings": []}):
                rc = run_demo(keep=True, lang="zh", out=buf, base_dir=base)
            out = buf.getvalue()
            self.assertEqual(rc, 1, out)
            children = list(base.iterdir())
            self.assertEqual(len(children), 1, children)
            self.assertIn(str(children[0]), out)
        finally:
            if base.exists():
                shutil.rmtree(base, ignore_errors=True)

    def test_demo_git_called_process_error_exits_2(self) -> None:
        import io
        import shutil
        import unittest.mock
        from cotouch.demo import run_demo

        err = subprocess.CalledProcessError(128, ["git", "init"], stderr="fatal: unable to initialize repo")
        base = Path(self._tmp.name) / "demo_git_cpe"
        base.mkdir()
        buf = io.StringIO()
        with unittest.mock.patch("cotouch.demo._init_git_repo", side_effect=err):
            rc = run_demo(keep=False, lang="zh", out=buf, base_dir=base)
        out = buf.getvalue()
        self.assertEqual(rc, 2, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("git", out.lower())
        self.assertEqual(list(base.iterdir()), [])

        # Also verify --keep prints the kept path when git fails
        base_keep = Path(self._tmp.name) / "demo_git_cpe_keep"
        base_keep.mkdir()
        buf_keep = io.StringIO()
        try:
            with unittest.mock.patch("cotouch.demo._init_git_repo", side_effect=err):
                rc_keep = run_demo(keep=True, lang="en", out=buf_keep, base_dir=base_keep)
            out_keep = buf_keep.getvalue()
            self.assertEqual(rc_keep, 2, out_keep)
            self.assertNotIn("Traceback", out_keep)
            children = list(base_keep.iterdir())
            self.assertEqual(len(children), 1, children)
            self.assertIn(str(children[0]), out_keep)
        finally:
            if base_keep.exists():
                shutil.rmtree(base_keep, ignore_errors=True)


    def test_v310_rule_a_unconsumed_authority_field_and_negative_controls(self) -> None:
        """Rule A: Backend exposes authority fields (identity/actions) while Vue uses legacy status+perm predicate."""
        from cotouch.audit import run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "v310_rule_a"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>demo-be</artifactId></project>\n")
        _w(ws / "src/main/java/demo/OutcomeRespVO.java", (
            "package demo;\npublic class OutcomeRespVO {\n"
            "  private Long id;\n  private String status;\n"
            "  private String identity;\n  private java.util.List<String> actions;\n}\n"
        ))
        _w(ws / "src/main/java/demo/OutcomeController.java", (
            "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/api/outcome\")\n"
            "public class OutcomeController {\n"
            "  @GetMapping(\"/page\")\n"
            "  public CommonResult<PageResult<OutcomeRespVO>> page() { return null; }\n}\n"
        ))
        _w(ws / "web/src/api/outcome.ts", (
            "import request from './request'\n"
            "export const getOutcomePage = () => request.get('/api/outcome/page')\n"
        ))
        # Positive: cross-function helper `modeOf(row.status)` + top-level `computed(hasPerm)` without reading identity/actions
        # Comments mentioning `row.identity` / `row.actions` MUST NOT suppress the finding!
        _w(ws / "web/src/views/OutcomeManage.vue", (
            "<template><!-- row.identity --><div>{{ modeOf(row.status) }}</div></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getOutcomePage } from '../api/outcome'\n"
            "// TODO: consume row.actions later\n"
            "const canReview = computed(() => hasPerm(userStore.permissions, 'ky:outcome:review'))\n"
            "function modeOf(status: string) {\n"
            "  if (isManage.value && canReview.value && status === 'UNDER_REVIEW') return 'approve'\n"
            "  return 'view'\n"
            "}\n"
            "const load = () => getOutcomePage()\n"
            "</script>\n"
        ))
        # Negative 1: Properly consumes row.identity & row.actions
        _w(ws / "web/src/views/AwardManage.vue", (
            "<template><div>{{ modeOf(row) }}</div></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getOutcomePage } from '../api/outcome'\n"
            "const canReview = computed(() => hasPerm(userStore.permissions, 'ky:outcome:review'))\n"
            "function modeOf(row: any) {\n"
            "  if (isManage.value && canReview.value && row.identity === 'OFFICE' && row.actions?.length) return 'approve'\n"
            "  return 'view'\n"
            "}\n"
            "const load = () => getOutcomePage()\n"
            "</script>\n"
        ))
        # Negative 2: Pure read-only table view (no permission guard / no approve mode)
        _w(ws / "web/src/views/OutcomePublicList.vue", (
            "<template><div>{{ row.status }}</div></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getOutcomePage } from '../api/outcome'\n"
            "const load = () => getOutcomePage()\n"
            "</script>\n"
        ))
        # Negative 3: Ordinary admin table with status tag + export permission button, NO approve/review action mode
        _w(ws / "web/src/views/NormalAdminTable.vue", (
            "<template><button v-hasPermi=\"['ky:outcome:export']\">Export</button><span>{{ statusLabel(row.status) }}</span></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getOutcomePage } from '../api/outcome'\n"
            "function statusLabel(status: string) {\n"
            "  return status === 'PENDING' ? 'Pending' : 'Other'\n"
            "}\n"
            "const load = () => getOutcomePage()\n"
            "</script>\n"
        ))
        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        sc = run_shape_check(inv, prof=prof)
        leg_hits = [f for f in sc["staticGuardFindings"] if f["code"] == "LEGACY_STATUS_PREDICATE"]
        self.assertEqual(len(leg_hits), 1, leg_hits)
        self.assertEqual(leg_hits[0]["frontendFile"], "web/src/views/OutcomeManage.vue")
        self.assertEqual(leg_hits[0]["severity"], "MEDIUM")
        self.assertEqual(sc["summary"]["highCount"], 0)
        self.assertIn("actions", leg_hits[0]["unconsumedAuthorityFields"])
        self.assertIn("identity", leg_hits[0]["unconsumedAuthorityFields"])

        # Verify check-diff ignores comment-only edits, and fires on real code edits with 0 HIGH false blocks
        subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(ws), check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=str(ws), check=True)
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(ws), check=True)
        p_vue = ws / "web/src/views/OutcomeManage.vue"
        orig_vue = p_vue.read_text(encoding="utf-8")
        p_vue.write_text(orig_vue + "<!-- comment-only touch -->\n", encoding="utf-8")
        inv_c = scan(ws, prof, {}, use_cache=False)
        cd_c = run_check_diff(ws, prof, ws / "docs/cotouch", build_code_graph_payload(inv_c))
        self.assertEqual([f for f in cd_c["findings"] if f["code"] == "LEGACY_STATUS_PREDICATE"], [], cd_c["findings"])

        p_vue.write_text(orig_vue.replace("const load = () => getOutcomePage()", "const pageSize = 20\nconst load = () => getOutcomePage()"), encoding="utf-8")
        inv2 = scan(ws, prof, {}, use_cache=False)
        cg2 = build_code_graph_payload(inv2)
        cd = run_check_diff(ws, prof, ws / "docs/cotouch", cg2)
        cd_leg = [f for f in cd["findings"] if f["code"] == "LEGACY_STATUS_PREDICATE"]
        self.assertEqual(len(cd_leg), 1, cd["findings"])
        self.assertEqual(cd["highCount"], 0)

    def test_v310_rule_b_sibling_override_legacy_hook_brief_unfold_and_enum_gap(self) -> None:
        """Rule B: Abstract hook override asymmetry + legacy hook hint + brief outlier unfold + interface pattern + enum gap."""
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload
        from cotouch.ts_ast import reset_ast_cache
        import os

        ws = Path(self._tmp.name) / "v310_rule_b"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>demo-be</artifactId></project>\n")
        _w(ws / "src/main/java/demo/BaseCompleteService.java", (
            "package demo;\npublic abstract class BaseCompleteService {\n"
            "  protected boolean requirePublicScope() { return true; }\n"
            "  protected boolean usesPublicScopeField() { return true; }\n"
            "}\n"
        ))
        for nm in ("MajorCompleteService", "KeyCompleteService", "HorizontalCompleteService"):
            _w(ws / f"src/main/java/demo/{nm}.java", (
                f"package demo;\npublic class {nm} extends BaseCompleteService {{\n"
                "  @Override\n  protected boolean usesPublicScopeField() {\n    return false;\n  }\n}\n"
            ))
        # Outlier overrides ONLY the legacy hook `requirePublicScope`, not `usesPublicScopeField`!
        _w(ws / "src/main/java/demo/FundPlanCompleteService.java", (
            "package demo;\npublic class FundPlanCompleteService extends BaseCompleteService {\n"
            "  @Override\n  protected boolean requirePublicScope() {\n    return false;\n  }\n}\n"
        ))
        # Interface sibling pattern asymmetry (B2): 3 of 4 PendingBadgePort impls call `authGuard.canReviewAsOffice`
        _w(ws / "src/main/java/demo/AuthGuard.java", "package demo;\npublic class AuthGuard { public boolean canReviewAsOffice(Long u) { return true; } }\n")
        _w(ws / "src/main/java/demo/PendingBadgePort.java", "package demo;\npublic interface PendingBadgePort { int count(Long u); }\n")
        for nm in ("OutcomeBadgePortImpl", "AwardBadgePortImpl", "TaskBadgePortImpl"):
            _w(ws / f"src/main/java/demo/{nm}.java", (
                f"package demo;\npublic class {nm} implements PendingBadgePort {{\n"
                "  private final AuthGuard authGuard;\n"
                f"  public {nm}(AuthGuard authGuard) {{ this.authGuard = authGuard; }}\n"
                "  @Override public int count(Long u) { return authGuard.canReviewAsOffice(u) ? 1 : 0; }\n}\n"
            ))
        _w(ws / "src/main/java/demo/ProjectBadgePortImpl.java", (
            "package demo;\npublic class ProjectBadgePortImpl implements PendingBadgePort {\n"
            "  @Override public int count(Long u) { return 2; }\n}\n"
        ))
        # Enum dispatch coverage gap (B3): 4 of 5 enum constants in Map.ofEntries
        _w(ws / "src/main/java/demo/ProjectKindEnum.java", (
            "package demo;\npublic enum ProjectKindEnum { FUND_PLAN, MAJOR, KEY, HORIZONTAL, MAJOR_KEY; }\n"
        ))
        _w(ws / "src/main/java/demo/KindRuleRegistry.java", (
            "package demo;\nimport java.util.*;\npublic class KindRuleRegistry {\n"
            "  static final Map<ProjectKindEnum, String> RULES = Map.ofEntries(\n"
            "    Map.entry(ProjectKindEnum.FUND_PLAN, \"a\"),\n"
            "    Map.entry(ProjectKindEnum.MAJOR, \"b\"),\n"
            "    Map.entry(ProjectKindEnum.KEY, \"c\"),\n"
            "    Map.entry(ProjectKindEnum.HORIZONTAL, \"d\")\n"
            "  );\n}\n"
        ))

        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        # Verify stdlib & tree-sitter parity
        old_env = os.environ.get("COTOUCH_DISABLE_TREESITTER")
        try:
            for flag in ("1", "0"):
                os.environ["COTOUCH_DISABLE_TREESITTER"] = flag
                reset_ast_cache()
                inv = scan(ws, prof, {}, use_cache=False)
                sc = run_shape_check(inv, prof=prof)
                oas = [f for f in sc["staticGuardFindings"] if f["code"] == "SIBLING_OVERRIDE_ASYMMETRY"]
                self.assertEqual(len(oas), 1, f"flag={flag}: {sc['staticGuardFindings']}")
                self.assertEqual(oas[0]["hookMethod"], "usesPublicScopeField")
                self.assertEqual([o["className"] for o in oas[0]["outliers"]], ["FundPlanCompleteService"])
                self.assertTrue(
                    any("requirePublicScope" in h for h in (oas[0]["outliers"][0].get("relatedLegacyHooks") or ())),
                    oas[0]["outliers"],
                )
                egs = [f for f in sc["staticGuardFindings"] if f["code"] == "ENUM_DISPATCH_COVERAGE_GAP"]
                self.assertEqual(len(egs), 1, egs)
                self.assertEqual(egs[0]["missingConstants"], ["MAJOR_KEY"])
        finally:
            if old_env is None:
                os.environ.pop("COTOUCH_DISABLE_TREESITTER", None)
            else:
                os.environ["COTOUCH_DISABLE_TREESITTER"] = old_env
            reset_ast_cache()

        # Verify brief surfaces siblingSymmetry, WARN decision, and unfolds the outlier instead of burying it in "+N more"
        inv = scan(ws, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)
        br = build_brief(ws, prof, ws / "docs/cotouch", {}, ["BaseCompleteService"], cg=cg)
        self.assertIn("siblingSymmetry", br)
        self.assertEqual(br["decision"]["verdict"], "WARN")
        self.assertIn("FundPlanCompleteService", br["markdown"])
        all_tp_files = [x["file"] for x in br["mustCheckTouchpoints"] + br["extendedTouchpoints"]]
        self.assertIn("src/main/java/demo/FundPlanCompleteService.java", all_tp_files, all_tp_files)

        # Verify check-diff triggers both B1 and B2 when editing a sibling
        subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(ws), check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=str(ws), check=True)
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(ws), check=True)
        _w(ws / "src/main/java/demo/MajorCompleteService.java", (
            "package demo;\npublic class MajorCompleteService extends BaseCompleteService {\n"
            "  @Override\n  protected boolean usesPublicScopeField() {\n    return Boolean.FALSE;\n  }\n}\n"
        ))
        _w(ws / "src/main/java/demo/OutcomeBadgePortImpl.java", (
            "package demo;\npublic class OutcomeBadgePortImpl implements PendingBadgePort {\n"
            "  private final AuthGuard authGuard;\n"
            "  public OutcomeBadgePortImpl(AuthGuard authGuard) { this.authGuard = authGuard; }\n"
            "  @Override public int count(Long u) { return authGuard.canReviewAsOffice(u) ? 2 : 0; }\n}\n"
        ))
        inv2 = scan(ws, prof, {}, use_cache=False)
        cg2 = build_code_graph_payload(inv2)
        cd = run_check_diff(ws, prof, ws / "docs/cotouch", cg2)
        codes = {f["code"] for f in cd["findings"]}
        self.assertIn("SIBLING_OVERRIDE_ASYMMETRY", codes, cd["findings"])
        self.assertIn("SIBLING_IMPL_PATTERN_ASYMMETRY", codes, cd["findings"])
        self.assertEqual(cd["highCount"], 0)

    def test_v310_rule_c_coupled_triplets_strict_vs_readonly_and_verify_port_coverage(self) -> None:
        """Rule C: Declared Badge-List-Action triplet blocks writable peer as HIGH, downgrades readOnly peer to MEDIUM."""
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import siblings
        from cotouch.scan import build_code_graph_payload
        from cotouch.verify import verify

        ws = Path(self._tmp.name) / "v310_rule_c"
        be = ws / "be"
        fe = ws / "fe"
        be.mkdir(parents=True)
        fe.mkdir(parents=True)
        _w(be / "pom.xml", "<project><artifactId>be</artifactId></project>\n")
        _w(be / "src/main/java/demo/BadgePort.java", "package demo;\npublic interface BadgePort { int count(); }\n")
        _w(be / "src/main/java/demo/OrderBadgePortImpl.java", "package demo;\npublic class OrderBadgePortImpl implements BadgePort { public int count() { return 1; } }\n")
        _w(be / "src/main/java/demo/OrderListService.java", (
            "package demo;\npublic class OrderListService {\n  public String filter() { return \"status=PENDING\"; }\n}\n"
        ))
        _w(fe / "src/views/OrderManage.vue", "<template><div>order</div></template>\n")
        _w(be / "docs/cotouch/README.md", "# Graph\n")
        _w(be / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "be",
            "graphDir": "docs/cotouch",
            "siblingRepos": {"web": {"path": "../fe", "readOnly": True, "srcBase": "src"}},
            "coupledTriplets": [{
                "id": "triplet.orders",
                "kind": "badge-list-action",
                "strict": True,
                "members": {
                    "counter": ["src/main/java/demo/OrderBadgePortImpl.java"],
                    "list": ["src/main/java/demo/OrderListService.java"],
                    "action": ["web:src/views/OrderManage.vue"],
                },
            }],
            "portTripletCoverage": [{"interface": "BadgePort", "memberRole": "counter", "severity": "ERROR"}],
        }))
        subprocess.run(["git", "init", "-q"], cwd=str(be), check=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(be), check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=str(be), check=True)
        subprocess.run(["git", "add", "."], cwd=str(be), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(be), check=True)

        prof = load_profile(be, be / "docs/cotouch", required=True)
        sib = siblings(be, prof)
        # Verify strict passes when all BadgePort impls are covered in coupledTriplets
        vres_ok = verify(be, prof, be / "docs/cotouch", sib, stage="strict")
        self.assertTrue(vres_ok["ok"], vres_ok["errors"])

        # Edit OrderListService status filter without touching OrderBadgePortImpl or readOnly web view
        _w(be / "src/main/java/demo/OrderListService.java", (
            "package demo;\npublic class OrderListService {\n  public String filter() { return \"status=UNDER_REVIEW\"; }\n}\n"
        ))
        inv = scan(be, prof, sib, use_cache=False)
        cg = build_code_graph_payload(inv)
        cd = run_check_diff(be, prof, be / "docs/cotouch", cg)
        by_code = {f["code"]: f for f in cd["findings"]}
        self.assertIn("COUPLED_TRIPLET_UNSYNCED", by_code, cd["findings"])
        self.assertEqual(by_code["COUPLED_TRIPLET_UNSYNCED"]["severity"], "HIGH")
        self.assertIn("COUPLED_TRIPLET_READONLY_PEER", by_code, cd["findings"])
        self.assertEqual(by_code["COUPLED_TRIPLET_READONLY_PEER"]["severity"], "MEDIUM")
        self.assertEqual(cd["highCount"], 1)

        # Adding an unregistered BadgePort impl must fail strict verify with UNCOVERED_TRIPLET_PORT_IMPL
        _w(be / "src/main/java/demo/InvoiceBadgePortImpl.java", "package demo;\npublic class InvoiceBadgePortImpl implements BadgePort { public int count() { return 0; } }\n")
        vres_miss = verify(be, prof, be / "docs/cotouch", sib, stage="strict")
        self.assertFalse(vres_miss["ok"])
        self.assertTrue(any("UNCOVERED_TRIPLET_PORT_IMPL" in e and "InvoiceBadgePortImpl" in e for e in vres_miss["errors"]), vres_miss["errors"])

    def test_v310_rule_d_sequential_write_version_drift_and_advance_version_exemption(self) -> None:
        """Rule D: Sequential UI writes sharing a version-advancing guard fire MEDIUM; advanceVersion=false clears it."""
        from cotouch.audit import run_shape_check

        ws = Path(self._tmp.name) / "v310_rule_d"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>demo-be</artifactId></project>\n")
        _w(ws / "src/main/java/demo/DocWriteAspect.java", (
            "package demo;\nimport org.aspectj.lang.annotation.*;\n"
            "@Aspect\npublic class DocWriteAspect {\n"
            "  @Around(\"@annotation(demo.DocAccess)\")\n"
            "  public Object around() { return null; }\n}\n"
        ))
        _w(ws / "src/main/java/demo/DocController.java", (
            "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/api/doc\")\n"
            "public class DocController {\n"
            "  @PostMapping(\"/bind-approval\")\n  @DocAccess(id = \"#p0\")\n"
            "  public Boolean bindApproval(Long id) { return true; }\n"
            "  @PostMapping(\"/forward\")\n  @DocAccess(id = \"#p0\")\n"
            "  public Boolean forward(Long id) { return true; }\n}\n"
        ))
        _w(ws / "web/src/api/doc.ts", (
            "import request from './request'\n"
            "export const bindApprovalAttachment = (d: any) => request.post('/api/doc/bind-approval', d)\n"
            "export const forwardRoute = (d: any) => request.post('/api/doc/forward', d)\n"
        ))
        _w(ws / "web/src/views/ApprovalPanel.vue", (
            "<template><button @click=\"onForwardConfirm\">Go</button></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { bindApprovalAttachment, forwardRoute } from '../api/doc'\n"
            "const writeContext = ref('v1')\n"
            "async function flushApprovalFiles() { return bindApprovalAttachment({}) }\n"
            "function runAction(steps: any) { return runBase({ ...steps, beforeWrite: async () => flushApprovalFiles() }) }\n"
            "async function onForwardConfirm() {\n"
            "  await runAction({ run: () => forwardRoute({}) })\n"
            "}\n"
            "function dispatchExclusive(kind: string) {\n"
            "  if (kind === 'a') return bindApprovalAttachment({})\n"
            "  return forwardRoute({})\n"
            "}\n</script>\n"
        ))
        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        sc = run_shape_check(inv, prof=prof)
        sw = [f for f in sc["staticGuardFindings"] if f["code"] == "SEQUENTIAL_WRITE_VERSION_DRIFT"]
        self.assertEqual(len(sw), 1, sc["staticGuardFindings"])
        self.assertEqual(sw[0]["enclosingFn"], "onForwardConfirm")
        self.assertEqual(sw[0]["firstEndpoint"], "POST /api/doc/bind-approval")
        self.assertEqual(sw[0]["secondEndpoint"], "POST /api/doc/forward")

        # Fixing bind-approval with `advanceVersion = false` must clear the drift warning
        _w(ws / "src/main/java/demo/DocController.java", (
            "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/api/doc\")\n"
            "public class DocController {\n"
            "  @PostMapping(\"/bind-approval\")\n  @DocAccess(id = \"#p0\", advanceVersion = false)\n"
            "  public Boolean bindApproval(Long id) { return true; }\n"
            "  @PostMapping(\"/forward\")\n  @DocAccess(id = \"#p0\")\n"
            "  public Boolean forward(Long id) { return true; }\n}\n"
        ))
        inv2 = scan(ws, prof, {}, use_cache=False)
        sc2 = run_shape_check(inv2, prof=prof)
        sw2 = [f for f in sc2["staticGuardFindings"] if f["code"] == "SEQUENTIAL_WRITE_VERSION_DRIFT"]
        self.assertEqual(sw2, [], sw2)

    def test_v310_rule_e_narrow_call_guard_subset_and_hostile_text_block(self) -> None:
        """Rule E: Predicate guard checking strict subset S' < S of target normalizer keys flags same-class & cross-class callers."""
        from cotouch.audit import run_shape_check

        ws = Path(self._tmp.name) / "v310_rule_e"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>demo-be</artifactId></project>\n")
        _w(ws / "src/main/java/demo/DiffService.java", (
            "package demo;\nimport java.util.*;\npublic class DiffService {\n"
            "  public Map<String, Object> compareForDisplay(Map<String, Object> a, Map<String, Object> b) {\n"
            "    String hint = \"\"\"\n      unbalanced ) inside text block\n      \"\"\";\n"
            "    if (!hasDualIdentityFields(a) && !hasDualIdentityFields(b)) {\n"
            "      return a;\n"
            "    }\n"
            "    return projectReadableContent(a);\n"
            "  }\n"
            "  public static boolean hasDualIdentityFields(Map<String, Object> fields) {\n"
            "    return fields.containsKey(\"leaderUserId\") || fields.containsKey(\"deptId\") || fields.containsKey(\"leaderDeptId\");\n"
            "  }\n"
            "  public static Map<String, Object> projectReadableContent(Map<String, Object> fields) {\n"
            "    if (fields.containsKey(\"leaderUserId\")) fields.put(\"leaderUserId\", \"x\");\n"
            "    if (fields.containsKey(\"deptId\")) fields.put(\"deptId\", \"y\");\n"
            "    if (fields.containsKey(\"leaderDeptId\")) fields.put(\"leaderDeptId\", \"z\");\n"
            "    for (String k : List.of(\"outcomeForm\", \"externalLumpSum\")) {\n"
            "      if (fields.containsKey(k)) fields.put(k, \"ok\");\n"
            "    }\n"
            "    return fields;\n"
            "  }\n}\n"
        ))
        _w(ws / "src/main/java/demo/HistoryReadService.java", (
            "package demo;\nimport java.util.*;\npublic class HistoryReadService {\n"
            "  public Map<String, Object> read(Map<String, Object> base) {\n"
            "    if (base != null && DiffService.hasDualIdentityFields(base)) {\n"
            "      return DiffService.projectReadableContent(base);\n"
            "    }\n"
            "    return base;\n"
            "  }\n}\n"
        ))
        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        sc = run_shape_check(inv, prof=prof)
        ngs = [f for f in sc["staticGuardFindings"] if f["code"] == "NARROW_CALL_GUARD_SUBSET"]
        files_hit = {f["file"] for f in ngs}
        self.assertEqual(files_hit, {"src/main/java/demo/DiffService.java", "src/main/java/demo/HistoryReadService.java"}, ngs)
        for item in ngs:
            self.assertEqual(item["uncoveredKeys"], ["externalLumpSum", "outcomeForm"])

    def test_v310_rule_f_teleport_zindex_endpoint_replacement_multi_read_and_e2e_harness(self) -> None:
        """Rule F + verify e2e_harness: static Teleport z-index, endpoint replacement hint, multi-read projections, harness verify."""
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.scan import build_code_graph_payload
        from cotouch.verify import verify

        ws = Path(self._tmp.name) / "v310_rule_f"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>demo-be</artifactId></project>\n")
        _w(ws / "db/migration/V1__init.sql", "CREATE TABLE ky_project (id BIGINT PRIMARY KEY, leader_user_id BIGINT);\n")
        _w(ws / "src/main/java/demo/KyProjectDO.java", (
            "package demo;\nimport com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"ky_project\")\npublic class KyProjectDO { private Long id; private Long leaderUserId; }\n"
        ))
        _w(ws / "src/main/java/demo/KyProjectMapper.java", "package demo;\npublic interface KyProjectMapper extends BaseMapper<KyProjectDO> {}\n")
        _w(ws / "src/main/java/demo/LeaderChangeService.java", (
            "package demo;\npublic class LeaderChangeService {\n"
            "  private final KyProjectMapper kyProjectMapper;\n"
            "  public LeaderChangeService(KyProjectMapper m) { this.kyProjectMapper = m; }\n"
            "  public void apply(KyProjectDO p) { kyProjectMapper.updateById(p); }\n}\n"
        ))
        _w(ws / "src/main/java/demo/EstablishSnapshotRepository.java", (
            "package demo;\npublic class EstablishSnapshotRepository {\n"
            "  private final KyProjectMapper kyProjectMapper;\n"
            "  public EstablishSnapshotRepository(KyProjectMapper m) { this.kyProjectMapper = m; }\n"
            "  public KyProjectDO readDetail(Long id) { return kyProjectMapper.selectById(id); }\n}\n"
        ))
        _w(ws / "src/main/java/demo/ProjectOverviewReadService.java", (
            "package demo;\npublic class ProjectOverviewReadService {\n"
            "  private final KyProjectMapper kyProjectMapper;\n"
            "  public ProjectOverviewReadService(KyProjectMapper m) { this.kyProjectMapper = m; }\n"
            "  public KyProjectDO readCard(Long id) { return kyProjectMapper.selectById(id); }\n}\n"
        ))
        _w(ws / "src/main/java/demo/ChangeRouteController.java", (
            "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/ky/project/change/route\")\n"
            "public class ChangeRouteController {\n"
            "  @GetMapping(\"/steps\") public String steps() { return \"\"; }\n"
            "  @GetMapping(\"/projection\") public String projection() { return \"\"; }\n}\n"
        ))
        _w(ws / "web/src/api/changeRoute.ts", (
            "import request from './request'\n"
            "export const getSteps = () => request.get('/ky/project/change/route/steps')\n"
        ))
        _w(ws / "web/src/components/ProcessFlowDialog.vue", (
            "<template><div>flow</div></template>\n"
            "<script setup lang=\"ts\">\nimport { getSteps } from '../api/changeRoute'\nconst load = () => getSteps()\n</script>\n"
        ))
        _w(ws / "web/src/components/DiffPopover.vue", (
            "<template><Teleport to=\"body\"><div class=\"pop\">x</div></Teleport></template>\n"
            "<script setup lang=\"ts\">const v = ref(true)</script>\n"
            "<style scoped>.pop { position: fixed; z-index: 3200; }</style>\n"
        ))
        _w(ws / "web/src/components/SafePopover.vue", (
            "<template><Teleport to=\"body\"><div class=\"pop\" :style=\"{ zIndex: z }\">x</div></Teleport></template>\n"
            "<script setup lang=\"ts\">const z = useZIndex().nextZIndex()</script>\n"
            "<style scoped>.pop { position: fixed; z-index: 3200; }</style>\n"
        ))
        _w(ws / "docs/cotouch/README.md", "# Graph\n- [[flows/change]]\n")
        _w(ws / "docs/cotouch/flows/change.md", (
            "---\nid: flow.change\nkind: flow\ntitle: Change\nstatus: ACTIVE\nowners: {be: [demo]}\ntruth_sources: []\n---\n"
            "```yaml e2e_harness\nflow_id: flow.change\nmandatory_gates:\n"
            "  - id: G1_BADGE\n    required_trace_key: badgeParity\n```\n"
        ))
        _w(ws / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "demo",
            "graphDir": "docs/cotouch",
            "auditPolicies": {
                "requireE2eHarnessOnFlows": True,
                "endpointReplacements": [{
                    "from": "GET /ky/*/route/steps",
                    "to": "GET /ky/*/route/projection",
                    "contextGlobs": ["**/ProcessFlowDialog.vue"],
                }],
            },
        }))
        prof = load_profile(ws, ws / "docs/cotouch", required=True)
        inv = scan(ws, prof, {}, use_cache=False)
        sc = run_shape_check(inv, prof=prof)
        tz = [f for f in sc["staticGuardFindings"] if f["code"] == "TELEPORT_STATIC_ZINDEX"]
        self.assertEqual([x["frontendFile"] for x in tz], ["web/src/components/DiffPopover.vue"])
        self.assertEqual(tz[0]["zIndex"], 3200)
        er = [f for f in sc["staticGuardFindings"] if f["code"] == "DEPRECATED_ENDPOINT_PROJECTION_HINT"]
        self.assertEqual(len(er), 1, er)
        self.assertEqual(er[0]["frontendFile"], "web/src/components/ProcessFlowDialog.vue")

        # Multi-read projections in brief
        cg = build_code_graph_payload(inv)
        br = build_brief(ws, prof, ws / "docs/cotouch", {}, ["LeaderChangeService"], cg=cg)
        mrps = br.get("multiReadProjections") or []
        self.assertTrue(any(m["table"] == "ky_project" and len(m["readers"]) >= 2 for m in mrps), mrps)

        # Verify e2e_harness valid -> ok, broken -> INVALID_E2E_HARNESS
        v_ok = verify(ws, prof, ws / "docs/cotouch", {}, stage="strict", inv=inv)
        self.assertTrue(v_ok["ok"], v_ok["errors"])
        _w(ws / "docs/cotouch/flows/change.md", (
            "---\nid: flow.change\nkind: flow\ntitle: Change\nstatus: ACTIVE\nowners: {be: [demo]}\ntruth_sources: []\n---\n"
            "```yaml e2e_harness\nflow_id: flow.change\nmandatory_gates:\n  - id: G1_BAD\n```\n"
        ))
        v_bad = verify(ws, prof, ws / "docs/cotouch", {}, stage="strict", inv=inv)
        self.assertFalse(v_bad["ok"])
        self.assertTrue(any("INVALID_E2E_HARNESS" in e for e in v_bad["errors"]), v_bad["errors"])

    def test_v310_review_hardening_triplets_symmetry_and_caller_unfold(self) -> None:
        """Hardening: 0% strict triplet FP (comment/log/substring/cross-repo), typo alias, 2-hop impl, caller unfold, new outlier, enum edit."""
        from cotouch.agent_hooks import run_pre_edit_hook
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.profile import siblings
        from cotouch.scan import build_code_graph_payload
        from cotouch.verify import verify

        ws = Path(self._tmp.name) / "v310_harden_1"
        be = ws / "be"
        fe = ws / "fe"
        adm = ws / "adm"
        be.mkdir(parents=True)
        fe.mkdir(parents=True)
        adm.mkdir(parents=True)
        _w(be / "pom.xml", "<project><artifactId>be</artifactId></project>\n")
        # 1. Abstract base + intermediate abstract base + 4 majority subclasses (mixing false & Boolean.FALSE) + 1 outlier + caller Controller
        _w(be / "src/main/java/demo/BaseCompleteService.java", (
            "package demo;\npublic abstract class BaseCompleteService {\n"
            "  protected boolean usesPublicScopeField() { return true; }\n"
            "  public void run() {}\n}\n"
        ))
        _w(be / "src/main/java/demo/IntermediateCompleteSupport.java", (
            "package demo;\npublic abstract class IntermediateCompleteSupport extends BaseCompleteService {\n"
            "  @Override protected boolean usesPublicScopeField() { return Boolean.FALSE; }\n}\n"
        ))
        _w(be / "src/main/java/demo/AlphaCompleteService.java", (
            "package demo;\npublic class AlphaCompleteService extends IntermediateCompleteSupport {}\n"
        ))
        for nm, ret_expr in (
            ("BetaCompleteService", "false"),
            ("GammaCompleteService", "Boolean.FALSE"),
            ("DeltaCompleteService", "false"),
            ("EpsilonCompleteService", "false"),
        ):
            _w(be / f"src/main/java/demo/{nm}.java", (
                f"package demo;\npublic class {nm} extends BaseCompleteService {{\n"
                f"  @Override protected boolean usesPublicScopeField() {{ return {ret_expr}; }}\n}}\n"
            ))
        _w(be / "src/main/java/demo/FundPlanCompleteService.java", (
            "package demo;\npublic class FundPlanCompleteService extends BaseCompleteService {\n"
            "  public void finish() {}\n}\n"
        ))
        _w(be / "src/main/java/demo/CompleteController.java", (
            "package demo;\nimport java.util.*;\npublic class CompleteController {\n"
            "  private final List<BaseCompleteService> services;\n"
            "  public CompleteController(List<BaseCompleteService> s) { this.services = s; }\n"
            "  public void trigger() { services.forEach(BaseCompleteService::run); }\n}\n"
        ))
        # 2. Interface sibling pattern asymmetry (shape-check coverage) + 2-hop portTripletCoverage
        _w(be / "src/main/java/demo/AuthGuard.java", "package demo;\npublic class AuthGuard { public boolean canReviewAsOffice(Long u) { return true; } }\n")
        _w(be / "src/main/java/demo/BadgePort.java", "package demo;\npublic interface BadgePort { int count(Long u); }\n")
        _w(be / "src/main/java/demo/AbstractBadgeBase.java", "package demo;\npublic abstract class AbstractBadgeBase implements BadgePort {}\n")
        for nm in ("OrderBadgePortImpl", "AwardBadgePortImpl", "TaskBadgePortImpl"):
            _w(be / f"src/main/java/demo/{nm}.java", (
                f"package demo;\npublic class {nm} implements BadgePort {{\n"
                "  private final AuthGuard authGuard;\n"
                f"  public {nm}(AuthGuard g) {{ this.authGuard = g; }}\n"
                "  @Override public int count(Long u) { return authGuard.canReviewAsOffice(u) ? 1 : 0; }\n}\n"
            ))
        # 2-hop concrete impl (extends AbstractBadgeBase implements BadgePort) missing `canReviewAsOffice`
        _w(be / "src/main/java/demo/TransitiveBadgePortImpl.java", (
            "package demo;\npublic class TransitiveBadgePortImpl extends AbstractBadgeBase {\n"
            "  @Override public int count(Long u) { return 0; }\n}\n"
        ))
        _w(be / "src/main/java/demo/OrderListService.java", (
            "package demo;\npublic class OrderListService {\n"
            "  public String query() {\n"
            "    return \"ok\";\n"
            "  }\n}\n"
        ))
        # 3. Hostile Java enum (nested annotation args, ')' char literal, ';' char literal, text block) + Map.of registry
        _w(be / "src/main/java/demo/HostileKindEnum.java", (
            "package demo;\npublic enum HostileKindEnum {\n"
            "  @Ann(nested(1)) RPAREN(')'),\n"
            "  SEMI(';'),\n"
            "  COMMA(\"a, B\"),\n"
            "  BLOCK(\"\"\"\n    FAKE_CONST,\n  \"\"\"),\n"
            "  EXTRA(\"e\");\n"
            "  HostileKindEnum(Object v) {}\n}\n"
        ))
        _w(be / "src/main/java/demo/HostileKindRegistry.java", (
            "package demo;\nimport java.util.*;\npublic class HostileKindRegistry {\n"
            "  static final Map<HostileKindEnum, String> M = Map.of(\n"
            "    HostileKindEnum.RPAREN, \"1\",\n"
            "    HostileKindEnum.SEMI, \"2\",\n"
            "    HostileKindEnum.COMMA, \"3\",\n"
            "    HostileKindEnum.BLOCK, \"4\"\n"
            "  );\n}\n"
        ))
        _w(fe / "src/views/OrderManage.vue", "<template><div>fe</div></template>\n")
        _w(adm / "src/views/OrderManage.vue", "<template><div>adm</div></template>\n")
        _w(be / "docs/cotouch/README.md", "# Graph\n")
        prof_path = be / "docs/cotouch/_meta/project-profile.json"
        base_prof = {
            "schemaVersion": 2,
            "projectName": "be",
            "graphDir": "docs/cotouch",
            "siblingRepos": {
                "web": {"path": "../fe", "readOnly": True, "srcBase": "src"},
                "admin": {"path": "../adm", "readOnly": False, "srcBase": "src"},
            },
            "coupledTriplets": [{
                "id": "triplet.orders",
                "kind": "badge-list-action",
                "strict": True,
                "members": {
                    "counter": [
                        "./src/main/java/demo/OrderBadgePortImpl.java",
                        "src/main/java/demo/AwardBadgePortImpl.java",
                        "src/main/java/demo/TaskBadgePortImpl.java",
                    ],
                    "list": ["src/main/java/demo/OrderListService.java"],
                    "action": ["web:src/views/OrderManage.vue"],
                },
            }],
            "portTripletCoverage": [{"interface": "BadgePort", "memberRole": "counter", "severity": "ERROR"}],
        }
        _w(prof_path, json.dumps(base_prof))
        subprocess.run(["git", "init", "-q"], cwd=str(be), check=True)
        subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=str(be), check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=str(be), check=True)
        subprocess.run(["git", "add", "."], cwd=str(be), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(be), check=True)

        prof = load_profile(be, be / "docs/cotouch", required=True)
        sib = siblings(be, prof)
        inv = scan(be, prof, sib, use_cache=False)
        cg = build_code_graph_payload(inv)

        # (a) Hostile enum parsed cleanly (5 real constants, NOT FAKE_CONST), and shape-check surfaces B1 + B2 + B3
        enum_meta = next(
            (m for nid, m in inv["entityNodes"].items() if nid.startswith("be:class:") and nid.endswith("HostileKindEnum")),
            {},
        )
        self.assertEqual(enum_meta.get("enumConstants"), ["RPAREN", "SEMI", "COMMA", "BLOCK", "EXTRA"])
        sc = run_shape_check(inv, prof=prof)
        sc_codes = {f["code"] for f in sc["staticGuardFindings"]}
        self.assertIn("SIBLING_OVERRIDE_ASYMMETRY", sc_codes, sc["staticGuardFindings"])
        self.assertIn("SIBLING_IMPL_PATTERN_ASYMMETRY", sc_codes, sc["staticGuardFindings"])
        self.assertIn("ENUM_DISPATCH_COVERAGE_GAP", sc_codes, sc["staticGuardFindings"])
        oa = next(f for f in sc["staticGuardFindings"] if f["code"] == "SIBLING_OVERRIDE_ASYMMETRY")
        self.assertEqual(oa["majorityCount"], 5, oa)  # Alpha (2-hop intermediate) + Beta + Gamma (Boolean.FALSE) + Delta + Epsilon
        self.assertEqual([o["className"] for o in oa["outliers"]], ["FundPlanCompleteService"])

        # (b) Briefing a CALLER (`CompleteController`) must unfold & pin `FundPlanCompleteService` in mustCheckTouchpoints
        br = build_brief(be, prof, be / "docs/cotouch", sib, ["CompleteController"], cg=cg)
        self.assertIn("siblingSymmetry", br)
        must_files = [x["file"] for x in br["mustCheckTouchpoints"]]
        self.assertIn("src/main/java/demo/FundPlanCompleteService.java", must_files, must_files)
        # Pre-edit hook also surfaces sibling symmetry outlier
        hook_res = run_pre_edit_hook(be, prof, be / "docs/cotouch", sib, cg, explicit_file="src/main/java/demo/BaseCompleteService.java", no_dedup=True)
        self.assertTrue(hook_res["triggered"])
        self.assertIn("Sibling symmetry outliers", hook_res["text"])

        # (c) verify_coupled_triplets catches 2-hop uncovered impl (`TransitiveBadgePortImpl`) AND rejects typo alias (`webs:`)
        v_2hop = verify(be, prof, be / "docs/cotouch", sib, stage="strict", inv=inv)
        self.assertFalse(v_2hop["ok"])
        self.assertTrue(any("UNCOVERED_TRIPLET_PORT_IMPL" in e and "TransitiveBadgePortImpl" in e for e in v_2hop["errors"]), v_2hop["errors"])

        typo_prof = json.loads(json.dumps(base_prof))
        typo_prof["coupledTriplets"][0]["members"]["action"] = ["webs:src/views/OrderManage.vue"]
        v_typo = verify(be, typo_prof, be / "docs/cotouch", sib, stage="strict", inv=inv)
        self.assertTrue(any("DEAD_TRIPLET_MEMBER" in e and "webs:" in e for e in v_typo["errors"]), v_typo["errors"])

        # (d) Rule C 0.0% --strict FP controls: comment-only, log-only, and substring words (`preview`/`determine`/`controller`/`permanent`/`anywhere`)
        p_ols = be / "src/main/java/demo/OrderListService.java"
        orig_ols = p_ols.read_text(encoding="utf-8")
        for harmless_src in (
            orig_ols + "// status view perm role mine where comment\n",
            orig_ols.replace('return "ok";', 'log.info("status={}", "PENDING");\n    return "ok";'),
            orig_ols.replace('return "ok";', 'String preview = determineController("permanent", "anywhere");\n    return preview;'),
        ):
            _w(p_ols, harmless_src)
            cd_safe = run_check_diff(be, prof, be / "docs/cotouch", cg)
            trip_hits = [f for f in cd_safe["findings"] if f["code"].startswith("COUPLED_TRIPLET_")]
            self.assertEqual(trip_hits, [], f"False trigger on harmless edit: {trip_hits}")
            self.assertEqual(cd_safe["highCount"], 0)
        _w(p_ols, orig_ols)

        # (e) Rule C cross-repo sibling collision: editing `admin:src/views/OrderManage.vue` MUST NOT trigger `web:src/views/OrderManage.vue`
        from cotouch.guards import check_coupled_triplets
        cross_hits = check_coupled_triplets(
            {"admin:src/views/OrderManage.vue": {"effectiveAdded": ["status === 'PENDING'"], "effectiveRemoved": []}},
            prof,
            sib_map=sib,
        )
        self.assertEqual(cross_hits, [], cross_hits)

        # (f) Editing the Enum file itself (adding 1 constant when 4/5 covered -> keep 5/6 covered) fires ENUM_DISPATCH_COVERAGE_GAP;
        #     adding a brand-new outlier subclass (5/7 = 71.4% >= 70%) fires SIBLING_OVERRIDE_ASYMMETRY
        _w(be / "src/main/java/demo/HostileKindRegistry.java", (
            "package demo;\nimport java.util.*;\npublic class HostileKindRegistry {\n"
            "  static final Map<HostileKindEnum, String> M = Map.of(\n"
            "    HostileKindEnum.RPAREN, \"1\", HostileKindEnum.SEMI, \"2\",\n"
            "    HostileKindEnum.COMMA, \"3\", HostileKindEnum.BLOCK, \"4\", HostileKindEnum.EXTRA, \"5\"\n"
            "  );\n}\n"
        ))
        subprocess.run(["git", "add", "src/main/java/demo/HostileKindRegistry.java"], cwd=str(be), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "cover all 5"], cwd=str(be), check=True)
        _w(be / "src/main/java/demo/HostileKindEnum.java", (
            "package demo;\npublic enum HostileKindEnum {\n"
            "  @Ann(nested(1)) RPAREN(')'), SEMI(';'), COMMA(\"a, B\"), BLOCK(\"b\"), EXTRA(\"e\"), ARCHIVED(\"x\");\n"
            "  HostileKindEnum(Object v) {}\n}\n"
        ))
        _w(be / "src/main/java/demo/NewOutlierCompleteService.java", (
            "package demo;\npublic class NewOutlierCompleteService extends BaseCompleteService {\n"
            "  public void run() {}\n}\n"
        ))
        inv_diff = scan(be, prof, sib, use_cache=False)
        cd_diff = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(inv_diff))
        eg_diff = [f for f in cd_diff["findings"] if f["code"] == "ENUM_DISPATCH_COVERAGE_GAP"]
        self.assertEqual(len(eg_diff), 1, cd_diff["findings"])
        self.assertEqual(eg_diff[0]["editedFile"], "src/main/java/demo/HostileKindEnum.java")
        self.assertEqual(eg_diff[0]["missingFile"], "src/main/java/demo/HostileKindRegistry.java")
        oa_diff = [f for f in cd_diff["findings"] if f["code"] == "SIBLING_OVERRIDE_ASYMMETRY"]
        self.assertTrue(
            any(f["editedFile"] == "src/main/java/demo/NewOutlierCompleteService.java" and f["missingFile"] == "src/main/java/demo/NewOutlierCompleteService.java" for f in oa_diff),
            oa_diff,
        )

    def test_v310_review_hardening_sequential_writes_narrow_guards_overlay_and_warm_cache(self) -> None:
        """Hardening: Rule D await+return & tree-sitter parity + read-prefix guard, Rule E lowercase bean + non-key List.of, Rule F comments/read-only/YAML/warm-cache."""
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.guards import parse_e2e_harness_yaml
        from cotouch.scan import build_code_graph_payload
        from cotouch.ts_ast import reset_ast_cache
        from cotouch.verify import verify
        import os

        ws = Path(self._tmp.name) / "v310_harden_2"
        ws.mkdir(parents=True)
        _w(ws / "pom.xml", "<project><artifactId>demo-be</artifactId></project>\n")
        _w(ws / "db/migration/V1__init.sql", "CREATE TABLE ky_project (id BIGINT PRIMARY KEY, leader_user_id BIGINT);\n")
        _w(ws / "src/main/java/demo/KyProjectDO.java", (
            "package demo;\nimport com.baomidou.mybatisplus.annotation.TableName;\n"
            "@TableName(\"ky_project\")\npublic class KyProjectDO { private Long id; }\n"
        ))
        _w(ws / "src/main/java/demo/KyProjectMapper.java", "package demo;\npublic interface KyProjectMapper extends BaseMapper<KyProjectDO> {}\n")
        _w(ws / "src/main/java/demo/EstablishSnapshotRepository.java", (
            "package demo;\npublic class EstablishSnapshotRepository {\n"
            "  private final KyProjectMapper kyProjectMapper;\n"
            "  public EstablishSnapshotRepository(KyProjectMapper m) { this.kyProjectMapper = m; }\n"
            "  public KyProjectDO readDetail(Long id) { return kyProjectMapper.selectById(id); }\n}\n"
        ))
        _w(ws / "src/main/java/demo/ProjectWriteRepository.java", (
            "package demo;\npublic class ProjectWriteRepository {\n"
            "  private final KyProjectMapper kyProjectMapper;\n"
            "  public ProjectWriteRepository(KyProjectMapper m) { this.kyProjectMapper = m; }\n"
            "  public void savePatch(KyProjectDO d) { kyProjectMapper.updateById(d); }\n}\n"
        ))
        # Rule D: class-level @DocAccess inherited by methods + GET endpoint alongside POST writes
        _w(ws / "src/main/java/demo/DocWriteAspect.java", (
            "package demo;\nimport org.aspectj.lang.annotation.*;\n"
            "@Aspect\npublic class DocWriteAspect {\n"
            "  @Around(\"@annotation(demo.DocAccess)\")\n  public Object around() { return null; }\n}\n"
        ))
        _w(ws / "src/main/java/demo/DocController.java", (
            "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/api/doc\")\n@DocAccess(id = \"#p0\")\n"
            "public class DocController {\n"
            "  @GetMapping(\"/get\") public String getDoc(Long id) { return \"\"; }\n"
            "  @PostMapping(\"/bind-approval\") public Boolean bindApproval(Long id) { return true; }\n"
            "  @PostMapping(\"/forward\") public Boolean forward(Long id) { return true; }\n"
            "  @PostMapping(\"/safe-bind\") @DocAccess(id = \"#p0\", advanceVersion = false)\n"
            "  public Boolean safeBind(Long id) { return true; }\n}\n"
        ))
        _w(ws / "web/src/api/doc.ts", (
            "import request from './request'\n"
            "export const getDoc = (id: any) => request.get('/api/doc/get', { params: { id } })\n"
            "export const bindApprovalAttachment = (d: any) => request.post('/api/doc/bind-approval', d)\n"
            "export const forwardRoute = (d: any) => request.post('/api/doc/forward', d)\n"
            "export const safeBindAttachment = (d: any) => request.post('/api/doc/safe-bind', d)\n"
        ))
        # Direct `await a(); return b();` with nested arrow function inside handler (Tree-sitter parity!) + negative read+write & safeBind+write
        _w(ws / "web/src/views/DirectPanel.vue", (
            "<template><button @click=\"onSubmit\">Submit</button></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getDoc, bindApprovalAttachment, forwardRoute, safeBindAttachment } from '../api/doc'\n"
            "const writeContext = ref('v1')\n"
            "async function onSubmit(rows: any[]) {\n"
            "  const ids = rows.map((r) => r.id)\n"
            "  await bindApprovalAttachment({ ids })\n"
            "  return forwardRoute({ ids })\n"
            "}\n"
            "async function onReadThenWrite(id: number) {\n"
            "  await getDoc(id)\n"
            "  return forwardRoute({ id })\n"
            "}\n"
            "async function onSafeBindThenWrite(id: number) {\n"
            "  await safeBindAttachment({ id })\n"
            "  return forwardRoute({ id })\n"
            "}\n"
            "function onMutuallyExclusiveReturns(kind: string) {\n"
            "  if (kind === 'bind') return bindApprovalAttachment({})\n"
            "  if (kind === 'forward') return forwardRoute({})\n"
            "}\n"
            "function buildActionHandlers() {\n"
            "  return {\n"
            "    bind: () => bindApprovalAttachment({}),\n"
            "    forward: () => forwardRoute({}),\n"
            "  }\n"
            "}\n</script>\n"
        ))
        # Rule E: Spring-injected lowercase bean `diffService` + non-key `List.of("ADMIN","GUEST")` negative + string-literal negative
        _w(ws / "src/main/java/demo/DiffService.java", (
            "package demo;\nimport java.util.*;\npublic class DiffService {\n"
            "  public boolean hasDualIdentityFields(Map<String, Object> fields) {\n"
            "    List<String> roles = List.of(\"ADMIN\", \"GUEST\");\n"
            "    return roles.size() > 0 && (fields.containsKey(\"leaderUserId\") || fields.containsKey(\"deptId\"));\n"
            "  }\n"
            "  public Map<String, Object> projectReadableContent(Map<String, Object> fields) {\n"
            "    if (fields.containsKey(\"leaderUserId\")) fields.put(\"leaderUserId\", \"x\");\n"
            "    if (fields.containsKey(\"deptId\")) fields.put(\"deptId\", \"y\");\n"
            "    if (fields.containsKey(\"outcomeForm\")) fields.put(\"outcomeForm\", \"z\");\n"
            "    return fields;\n"
            "  }\n}\n"
        ))
        _w(ws / "src/main/java/demo/SpringCallerService.java", (
            "package demo;\nimport java.util.*;\npublic class SpringCallerService {\n"
            "  private final DiffService diffService;\n"
            "  public SpringCallerService(DiffService d) { this.diffService = d; }\n"
            "  public Map<String, Object> read(Map<String, Object> base) {\n"
            "    if (!diffService.hasDualIdentityFields(base)) return base;\n"
            "    return diffService.projectReadableContent(base);\n"
            "  }\n"
            "  public String docOnly() { return \"if (!diffService.hasDualIdentityFields(x)) return; diffService.projectReadableContent(x);\"; }\n}\n"
        ))
        # Rule F1: CSS comment negative, script comment `// useZIndex()` must NOT suppress, inline static style caught, kebab `:style="{ 'z-index': z }"` suppresses
        _w(ws / "web/src/components/CommentedZ.vue", (
            "<template><Teleport to=\"body\"><div class=\"pop\">x</div></Teleport></template>\n"
            "<script setup lang=\"ts\">const v = ref(true)</script>\n"
            "<style scoped>.pop { /* z-index: 3200; */ position: fixed; }</style>\n"
        ))
        _w(ws / "web/src/components/ScriptCommentSuppressAttempt.vue", (
            "<template><Teleport to=\"body\"><div style=\"position:fixed; z-index: 3500\">x</div></Teleport></template>\n"
            "<script setup lang=\"ts\">// TODO: useZIndex()\nconst v = ref(true)</script>\n"
        ))
        _w(ws / "web/src/components/KebabDynamicZ.vue", (
            "<template><Teleport to=\"body\"><div :style=\"{ 'z-index': z }\">x</div></Teleport></template>\n"
            "<script setup lang=\"ts\">const z = ref(4000)</script>\n"
            "<style scoped>.pop { z-index: 3200; }</style>\n"
        ))
        # YAML e2e_harness edge cases + flows/README.md skipped
        _w(ws / "docs/cotouch/README.md", "# Graph\n- [[flows/README]]\n- [[flows/change]]\n")
        _w(ws / "docs/cotouch/flows/README.md", (
            "---\nid: flow.index\nkind: flow\ntitle: Flows Index\nstatus: ACTIVE\nowners: {be: [demo]}\ntruth_sources: []\n---\n"
            "# Flows index (no harness required)\n"
        ))
        _w(ws / "docs/cotouch/flows/change.md", (
            "---\nid: flow.change\nkind: flow\ntitle: Change\nstatus: ACTIVE\nowners: {be: [demo]}\ntruth_sources: []\n---\n"
            "```yaml e2e_harness\nflow_id: flow.change # comment\nmandatory_gates:\n"
            "  - id: G1_BADGE\n    required_trace_key: \"badge#parity\" # inline comment\n"
            "    roles:\n      - OFFICE\n      - SIGNER\n"
            "notes: trailing top-level key\n```\n"
        ))
        _w(ws / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "demo",
            "graphDir": "docs/cotouch",
            "auditPolicies": {"requireE2eHarnessOnFlows": True},
        }))

        prof = load_profile(ws, ws / "docs/cotouch", required=True)
        # Verify Tree-sitter ON & OFF parity on direct `await a(); return b();`
        old_env = os.environ.get("COTOUCH_DISABLE_TREESITTER")
        try:
            for flag in ("1", "0"):
                os.environ["COTOUCH_DISABLE_TREESITTER"] = flag
                reset_ast_cache()
                inv = scan(ws, prof, {}, use_cache=False)
                sc = run_shape_check(inv, prof=prof)
                sw = [f for f in sc["staticGuardFindings"] if f["code"] == "SEQUENTIAL_WRITE_VERSION_DRIFT"]
                self.assertEqual([x["enclosingFn"] for x in sw], ["onSubmit"], f"flag={flag}: {sw}")
                ngs = [f for f in sc["staticGuardFindings"] if f["code"] == "NARROW_CALL_GUARD_SUBSET"]
                self.assertEqual(len(ngs), 1, f"flag={flag}: {ngs}")
                self.assertEqual(ngs[0]["file"], "src/main/java/demo/SpringCallerService.java")
                self.assertEqual(ngs[0]["guardKeys"], ["deptId", "leaderUserId"])
                self.assertEqual(ngs[0]["uncoveredKeys"], ["outcomeForm"])
                tz = [f for f in sc["staticGuardFindings"] if f["code"] == "TELEPORT_STATIC_ZINDEX"]
                self.assertEqual([x["frontendFile"] for x in tz], ["web/src/components/ScriptCommentSuppressAttempt.vue"], f"flag={flag}: {tz}")
        finally:
            if old_env is None:
                os.environ.pop("COTOUCH_DISABLE_TREESITTER", None)
            else:
                os.environ["COTOUCH_DISABLE_TREESITTER"] = old_env
            reset_ast_cache()

        # Verify Rule F3 negative controls: read-only seed gets 0 projections; write-only ProjectWriteRepository excluded as reader
        inv_warm1 = scan(ws, prof, {}, use_cache=True, persist_cache=True)
        inv_warm2 = scan(ws, prof, {}, use_cache=True, persist_cache=True)
        sc_warm = run_shape_check(inv_warm2, prof=prof)
        self.assertEqual(
            sorted(f["code"] for f in sc_warm["staticGuardFindings"]),
            ["NARROW_CALL_GUARD_SUBSET", "SEQUENTIAL_WRITE_VERSION_DRIFT", "TELEPORT_STATIC_ZINDEX"],
            sc_warm["staticGuardFindings"],
        )
        cg_warm = build_code_graph_payload(inv_warm2)
        br_ro = build_brief(ws, prof, ws / "docs/cotouch", {}, ["EstablishSnapshotRepository"], cg=cg_warm)
        self.assertEqual(br_ro.get("multiReadProjections") or [], [], br_ro.get("multiReadProjections"))

        # Verify parse_e2e_harness_yaml quoted `#` + nested list + verify skips flows/README.md
        parsed_h = parse_e2e_harness_yaml(
            'flow_id: flow.x # c\nmandatory_gates:\n  - id: G1\n    required_trace_key: "badge#parity" # trailing\n    roles:\n      - OFFICE\nnotes: end\n'
        )
        self.assertEqual(parsed_h["flow_id"], "flow.x")
        self.assertEqual(len(parsed_h["mandatory_gates"]), 1)
        self.assertEqual(parsed_h["mandatory_gates"][0]["required_trace_key"], "badge#parity")
        v_res = verify(ws, prof, ws / "docs/cotouch", {}, stage="strict", inv=inv_warm2)
        self.assertTrue(v_res["ok"], v_res["errors"])

    def test_v311_cross_lang_enum_gates_dual_track_high_fanout_brief_and_audit(self) -> None:
        """Enhancement 1: Cross-language TS/Vue enum gates (Track A multi-const, Track B single-element whitelist Bug #1, Track C removed ref), >8 Java fanout, brief pinning, and shape-check Record/switch gaps."""
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        ws_parent = Path(self._tmp.name) / "v311_enum_ws"
        be = ws_parent / "be"
        web = ws_parent / "web"
        be.mkdir(parents=True)
        web.mkdir(parents=True)
        _git_init_commit(be, {
            "pom.xml": "<project><artifactId>demo-be</artifactId></project>\n",
            "src/main/java/demo/EndorsementNodeEnum.java": (
                "package demo;\n"
                "public enum EndorsementNodeEnum {\n"
                "    ARCHIVE_MANAGER(\"ARCHIVE_MANAGER\", \"档案管理员\", ')'),\n"
                "    RESEARCH_DEPT_LEADER(\"RESEARCH_DEPT_LEADER\", \"\"\"\n"
                "        科研处负责人; 带分号与长文本块\n"
                "        \"\"\", 'a'),\n"
                "    FINANCE_REVIEW(\"FINANCE_REVIEW\", \"财务复核\", 'b'),\n"
                "    DEAN_APPROVAL(\"DEAN_APPROVAL\", \"院长审批\", 'c');\n"
                "    EndorsementNodeEnum(String code, String label, char tag) {}\n"
                "}\n"
            ),
            "src/main/java/demo/CommonStatusEnum.java": (
                "package demo;\n"
                "public enum CommonStatusEnum {\n"
                "    DRAFT, PENDING, APPROVED;\n"
                "}\n"
            ),
            # 10 Java consumers (>8 high-fanout) including 1 unqualified Java switch dispatch consumer
            "src/main/java/demo/NodeSwitchRouter.java": (
                "package demo;\n"
                "public class NodeSwitchRouter {\n"
                "    public String label(EndorsementNodeEnum n) {\n"
                "        switch (n) {\n"
                "            case ARCHIVE_MANAGER: return \"a\";\n"
                "            case RESEARCH_DEPT_LEADER: return \"r\";\n"
                "            case FINANCE_REVIEW: return \"f\";\n"
                "            default: return \"?\";\n"
                "        }\n"
                "    }\n"
                "}\n"
            ),
            **{
                f"src/main/java/demo/RefConsumer{i}Service.java": (
                    f"package demo;\npublic class RefConsumer{i}Service {{\n"
                    f"    public EndorsementNodeEnum get() {{ return EndorsementNodeEnum.ARCHIVE_MANAGER; }}\n"
                    f"}}\n"
                )
                for i in range(1, 10)
            },
        })
        _git_init_commit(web, {
            "package.json": '{"name": "demo-web"}\n',
            # Exact Bug #1: single-element Set(['ARCHIVE_MANAGER']) whitelist!
            "src/views/research/process/_shared/revisionDiffNodeGate.ts": (
                "export const REVISION_DIFF_PARALLEL_SIGNER_ALLOW_NODES = new Set([\n"
                "  'ARCHIVE_MANAGER',\n"
                "])\n"
            ),
            # Multiline Record with unquoted compound keys covering 3/4 constants (triggers shape-check gap!)
            "src/views/research/process/_shared/nodeLabels.ts": (
                "export const ENDORSEMENT_NODE_LABELS: Record<\n"
                "  string,\n"
                "  string\n"
                "> = {\n"
                "  ARCHIVE_MANAGER: '档案管理员',\n"
                "  RESEARCH_DEPT_LEADER: '科研处领导',\n"
                "  FINANCE_REVIEW: '财务复核',\n"
                "}\n"
            ),
            # Vue SFC with switch + HTML/JS comment negative controls + URL string
            "src/views/research/process/_shared/NodeBadge.vue": (
                "<template><!-- 'ARCHIVE_MANAGER' --><div>{{ label }}</div></template>\n"
                "<script setup lang=\"ts\">\n"
                "// const FAKE = new Set(['ARCHIVE_MANAGER'])\n"
                "const docUrl = 'https://example.com//ARCHIVE_MANAGER'\n"
                "function mapNode(code: string) {\n"
                "  switch (code) {\n"
                "    case 'ARCHIVE_MANAGER': return '档案'\n"
                "    case 'RESEARCH_DEPT_LEADER': return '科研'\n"
                "    default: return ''\n"
                "  }\n"
                "}\n"
                "</script>\n"
            ),
            # Standalone literal reference (tested when FINANCE_REVIEW is removed)
            "src/views/research/process/_shared/financeCheck.ts": (
                "export const isFinanceNode = (code: string) => code === 'FINANCE_REVIEW'\n"
            ),
            # Negative control: already contains OFFICE_DIRECTOR
            "src/views/research/process/_shared/alreadySynced.ts": (
                "export const SYNCED_ALLOW = new Set(['ARCHIVE_MANAGER', 'OFFICE_DIRECTOR'])\n"
            ),
            # Negative control: comment only
            "src/views/research/process/_shared/commentOnly.ts": (
                "// export const GHOST = new Set(['ARCHIVE_MANAGER'])\n"
                "/* const GHOST2 = { ARCHIVE_MANAGER: 1, RESEARCH_DEPT_LEADER: 2 } */\n"
                "export const ok = true\n"
            ),
            # Negative control: generic stopwords only
            "src/views/common/genericStatus.ts": (
                "export const GENERIC_SET = new Set(['DRAFT', 'PENDING', 'APPROVED'])\n"
            ),
        })
        _w(be / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "demo-enum",
            "graphDir": "docs/cotouch",
            "siblingRepos": {
                "web": {"path": "../web", "readOnly": True, "srcBase": "src"},
            },
        }))

        prof = load_profile(be, be / "docs/cotouch", required=True)
        sib = siblings(be, prof)
        inv = scan(be, prof, sib, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. Pre-edit `brief` pins single-element whitelist `revisionDiffNodeGate.ts` in mustCheck + crossLanguageEnumGates
        br = build_brief(be, prof, be / "docs/cotouch", sib, ["EndorsementNodeEnum"], cg=cg)
        must_files = [x["file"] for x in br["mustCheckTouchpoints"]]
        self.assertIn("web:views/research/process/_shared/revisionDiffNodeGate.ts", must_files, must_files)
        fe_gates_br = br.get("crossLanguageEnumGates") or []
        self.assertTrue(any(g["frontendFile"].endswith("revisionDiffNodeGate.ts") for g in fe_gates_br), fe_gates_br)
        self.assertIn("Cross-Language Frontend Enum Literal Gates", br["markdown"])

        # 2. Whole-repo `shape-check`: catches frontend 3/4 Record gap + Java unqualified switch gap, NEVER flags 1-element Set whitelist
        sc = run_shape_check(inv, root=be, prof=prof, sib=sib)
        fe_gaps = [f for f in sc["staticGuardFindings"] if f["code"] == "ENUM_FRONTEND_DISPATCH_GAP"]
        self.assertEqual([f["frontendFile"] for f in fe_gaps], ["web:views/research/process/_shared/nodeLabels.ts"], fe_gaps)
        self.assertEqual(fe_gaps[0]["missingConstants"], ["DEAN_APPROVAL"])
        java_gaps = [f for f in sc["staticGuardFindings"] if f["code"] == "ENUM_DISPATCH_COVERAGE_GAP"]
        self.assertEqual([f["file"] for f in java_gaps], ["src/main/java/demo/NodeSwitchRouter.java"], java_gaps)
        self.assertEqual(java_gaps[0]["missingConstants"], ["DEAN_APPROVAL"])

        # 3. `check-diff` adding multiline OFFICE_DIRECTOR (+ generic CommonStatusEnum REJECTED negative test)
        _w(be / "src/main/java/demo/EndorsementNodeEnum.java", (
            "package demo;\n"
            "public enum EndorsementNodeEnum {\n"
            "    ARCHIVE_MANAGER(\"ARCHIVE_MANAGER\", \"档案管理员\", ')'),\n"
            "    RESEARCH_DEPT_LEADER(\"RESEARCH_DEPT_LEADER\", \"\"\"\n"
            "        科研处负责人; 带分号与长文本块\n"
            "        \"\"\", 'a'),\n"
            "    FINANCE_REVIEW(\"FINANCE_REVIEW\", \"财务复核\", 'b'),\n"
            "    DEAN_APPROVAL(\"DEAN_APPROVAL\", \"院长审批\", 'c'),\n"
            "    OFFICE_DIRECTOR(\n"
            "        \"OFFICE_DIRECTOR\",\n"
            "        \"办公室主任\",\n"
            "        'd'\n"
            "    );\n"
            "    EndorsementNodeEnum(String code, String label, char tag) {}\n"
            "}\n"
        ))
        _w(be / "src/main/java/demo/CommonStatusEnum.java", (
            "package demo;\npublic enum CommonStatusEnum {\n    DRAFT, PENDING, APPROVED, REJECTED;\n}\n"
        ))
        inv2 = scan(be, prof, sib, use_cache=False)
        cg2 = build_code_graph_payload(inv2)
        cd = run_check_diff(be, prof, be / "docs/cotouch", cg2)
        self.assertEqual(cd["highCount"], 0, cd["findings"])
        fe_untouched = [f for f in cd["findings"] if f["code"] == "ENUM_FRONTEND_GATE_UNTOUCHED"]
        fe_hit_files = {f["missingFile"] for f in fe_untouched}
        self.assertIn("web:views/research/process/_shared/revisionDiffNodeGate.ts", fe_hit_files, fe_untouched)
        self.assertIn("web:views/research/process/_shared/nodeLabels.ts", fe_hit_files, fe_untouched)
        self.assertIn("web:views/research/process/_shared/NodeBadge.vue", fe_hit_files, fe_untouched)
        self.assertNotIn("web:views/research/process/_shared/alreadySynced.ts", fe_hit_files)
        self.assertNotIn("web:views/research/process/_shared/commentOnly.ts", fe_hit_files)
        self.assertNotIn("web:views/common/genericStatus.ts", fe_hit_files)
        # Verify >8 high-fanout Java consumers still surface high-signal dispatch consumer instead of silent drop
        java_untouched = [f for f in cd["findings"] if f["code"] == "ENUM_CONSUMER_UNTOUCHED"]
        self.assertTrue(
            any(f["missingFile"].endswith("NodeSwitchRouter.java") and f.get("consumerKind") == "dispatch" for f in java_untouched),
            java_untouched,
        )

        # 4. `check-diff` removing FINANCE_REVIEW catches both gate and standalone literal reference
        _w(be / "src/main/java/demo/EndorsementNodeEnum.java", (
            "package demo;\n"
            "public enum EndorsementNodeEnum {\n"
            "    ARCHIVE_MANAGER(\"ARCHIVE_MANAGER\", \"档案管理员\", ')'),\n"
            "    RESEARCH_DEPT_LEADER(\"RESEARCH_DEPT_LEADER\", \"科研处负责人\", 'a'),\n"
            "    DEAN_APPROVAL(\"DEAN_APPROVAL\", \"院长审批\", 'c');\n"
            "    EndorsementNodeEnum(String code, String label, char tag) {}\n"
            "}\n"
        ))
        inv3 = scan(be, prof, sib, use_cache=False)
        cg3 = build_code_graph_payload(inv3)
        cd3 = run_check_diff(be, prof, be / "docs/cotouch", cg3)
        rm_hits = {
            f["missingFile"] for f in cd3["findings"]
            if f["code"] == "ENUM_FRONTEND_GATE_UNTOUCHED" and f.get("track") == "removed_ref"
        }
        self.assertIn("web:views/research/process/_shared/nodeLabels.ts", rm_hits, cd3["findings"])
        self.assertIn("web:views/research/process/_shared/financeCheck.ts", rm_hits, cd3["findings"])

    def test_v311_jackson_jsonformat_vs_non_contextual_deserializer_and_negatives(self) -> None:
        """Enhancement 2: Global non-ContextualDeserializer vs DTO @JsonFormat + direction/override/Redis/inherited-contextual negatives + warm cache."""
        from cotouch.audit import run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "v311_jackson"
        ws.mkdir(parents=True)
        _git_init_commit(ws, {
            "pom.xml": "<project><artifactId>demo-be</artifactId></project>\n",
            # Framework module outside monitoredDirs — scan() still walks full primary repo!
            "platform-framework/src/main/java/fw/TimestampLocalDateTimeDeserializer.java": (
                "package fw;\n"
                "import com.fasterxml.jackson.core.JsonParser;\n"
                "import com.fasterxml.jackson.databind.DeserializationContext;\n"
                "import com.fasterxml.jackson.databind.JsonDeserializer;\n"
                "import java.time.LocalDateTime;\n"
                "public class TimestampLocalDateTimeDeserializer extends JsonDeserializer<LocalDateTime> {\n"
                "    public static final TimestampLocalDateTimeDeserializer INSTANCE = new TimestampLocalDateTimeDeserializer();\n"
                "    @Override\n"
                "    public LocalDateTime deserialize(JsonParser p, DeserializationContext ctxt) {\n"
                "        long ts = p.getValueAsLong();\n"
                "        return LocalDateTime.now();\n"
                "    }\n"
                "}\n"
            ),
            "platform-framework/src/main/java/fw/ContextualBigDecimalDeserializer.java": (
                "package fw;\n"
                "import com.fasterxml.jackson.databind.*;\n"
                "import com.fasterxml.jackson.databind.deser.ContextualDeserializer;\n"
                "import java.math.BigDecimal;\n"
                "public class ContextualBigDecimalDeserializer extends JsonDeserializer<BigDecimal> implements ContextualDeserializer {\n"
                "    public JsonDeserializer<?> createContextual(DeserializationContext c, BeanProperty p) { return this; }\n"
                "    public BigDecimal deserialize(com.fasterxml.jackson.core.JsonParser p, DeserializationContext c) {\n"
                "        String note = \"do not call p.getValueAsLong() here\";\n"
                "        return BigDecimal.ZERO;\n"
                "    }\n"
                "}\n"
            ),
            "platform-framework/src/main/java/fw/InheritedContextualDeserializer.java": (
                "package fw;\n"
                "public class InheritedContextualDeserializer extends ContextualBigDecimalDeserializer {}\n"
            ),
            "platform-framework/src/main/java/fw/BadLocalDateDeserializer.java": (
                "package fw;\n"
                "import com.fasterxml.jackson.databind.JsonDeserializer;\n"
                "import java.time.LocalDate;\n"
                "public class BadLocalDateDeserializer extends JsonDeserializer<LocalDate> {\n"
                "    public LocalDate deserialize(com.fasterxml.jackson.core.JsonParser p, com.fasterxml.jackson.databind.DeserializationContext c) { return null; }\n"
                "}\n"
            ),
            "platform-framework/src/main/java/fw/PlatformJacksonAutoConfiguration.java": (
                "package fw;\n"
                "import com.fasterxml.jackson.databind.module.SimpleModule;\n"
                "import java.math.BigDecimal;\n"
                "import java.time.Instant;\n"
                "import java.time.LocalDateTime;\n"
                "public class PlatformJacksonAutoConfiguration {\n"
                "    public SimpleModule javaTimeModule() {\n"
                "        SimpleModule m = new SimpleModule();\n"
                "        m.addDeserializer(LocalDateTime.class, TimestampLocalDateTimeDeserializer.INSTANCE);\n"
                "        m.addDeserializer(BigDecimal.class, new InheritedContextualDeserializer());\n"
                "        m.addDeserializer(Instant.class, new ExternalJarUnknownDeserializer());\n"
                "        return m;\n"
                "    }\n"
                "}\n"
            ),
            # Scoped Redis ObjectMapper negative control (must NOT trigger on MVC DTO LocalDate)
            "platform-framework/src/main/java/fw/RedisCacheConfig.java": (
                "package fw;\n"
                "import com.fasterxml.jackson.databind.module.SimpleModule;\n"
                "import java.time.LocalDate;\n"
                "public class RedisCacheConfig {\n"
                "    public SimpleModule redisObjectMapper() {\n"
                "        SimpleModule m = new SimpleModule();\n"
                "        m.addDeserializer(LocalDate.class, new BadLocalDateDeserializer());\n"
                "        return m;\n"
                "    }\n"
                "}\n"
            ),
            # Business DTOs & Controller
            "app-module-review/src/main/java/review/MidReviewOutcomeVO.java": (
                "package review;\n"
                "import com.fasterxml.jackson.annotation.JsonFormat;\n"
                "import java.math.BigDecimal;\n"
                "import java.time.Instant;\n"
                "import java.time.LocalDate;\n"
                "import java.time.LocalDateTime;\n"
                "public class MidReviewOutcomeVO {\n"
                "    @JsonFormat(\n"
                "        pattern = \"yyyy-MM-dd HH:mm:ss\",\n"
                "        timezone = \"GMT+8\"\n"
                "    )\n"
                "    private LocalDateTime instructTime;\n"
                "    @JsonFormat(pattern = \"yyyy-MM-dd\")\n"
                "    private LocalDate redisSafeDate;\n"
                "    @JsonFormat(shape = JsonFormat.Shape.STRING)\n"
                "    private BigDecimal contextualAmount;\n"
                "    @JsonFormat(pattern = \"yyyy-MM-dd'T'HH:mm:ss'Z'\")\n"
                "    private Instant unknownJarInstant;\n"
                "}\n"
            ),
            # Java record with hostile parens inside @JsonFormat string
            "app-module-review/src/main/java/review/OutcomeRecordReqVO.java": (
                "package review;\n"
                "import com.fasterxml.jackson.annotation.JsonFormat;\n"
                "import java.time.LocalDateTime;\n"
                "public record OutcomeRecordReqVO(\n"
                "    @JsonFormat(pattern = \"yyyy-MM-dd (HH:mm)\", timezone = \"GMT+8\") LocalDateTime approvedAt\n"
                ") {}\n"
            ),
            # Negative control: pure response VO (RETURNS_DTO only, not ACCEPTS_DTO)
            "app-module-review/src/main/java/review/MidReviewRespVO.java": (
                "package review;\n"
                "import com.fasterxml.jackson.annotation.JsonFormat;\n"
                "import java.time.LocalDateTime;\n"
                "public class MidReviewRespVO {\n"
                "    @JsonFormat(pattern = \"yyyy-MM-dd HH:mm:ss\")\n"
                "    private LocalDateTime instructTime;\n"
                "}\n"
            ),
            # Negative control: field-level @JsonDeserialize(using = ...) override
            "app-module-review/src/main/java/review/OverriddenReqVO.java": (
                "package review;\n"
                "import com.fasterxml.jackson.annotation.JsonFormat;\n"
                "import com.fasterxml.jackson.databind.annotation.JsonDeserialize;\n"
                "import java.time.LocalDateTime;\n"
                "public class OverriddenReqVO {\n"
                "    @JsonFormat(pattern = \"yyyy-MM-dd HH:mm:ss\")\n"
                "    @JsonDeserialize(using = CustomLocalDateTimeDeserializer.class)\n"
                "    private LocalDateTime instructTime;\n"
                "}\n"
            ),
            "app-module-review/src/main/java/review/MidReviewController.java": (
                "package review;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/review/mid-review\")\n"
                "public class MidReviewController {\n"
                "    @PostMapping(\"/outcome\")\n"
                "    public MidReviewRespVO save(@RequestBody MidReviewOutcomeVO req) { return null; }\n"
                "    @PostMapping(\"/outcome-rec\")\n"
                "    public Boolean saveRec(@RequestBody OutcomeRecordReqVO req) { return true; }\n"
                "    @PostMapping(\"/override\")\n"
                "    public Boolean saveOv(@RequestBody OverriddenReqVO req) { return true; }\n"
                "}\n"
            ),
        })
        _w(ws / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "demo-jackson",
            "graphDir": "docs/cotouch",
            "monitoredDirs": ["app-module-review"],
        }))

        prof = load_profile(ws, ws / "docs/cotouch", required=True)
        # Verify cold + warm cache roundtrip preserves Jackson codec & @JsonFormat metadata
        inv1 = scan(ws, prof, {}, use_cache=True, persist_cache=True)
        inv2 = scan(ws, prof, {}, use_cache=True, persist_cache=True)
        sc = run_shape_check(inv2, root=ws, prof=prof)
        jfs = [f for f in sc["staticGuardFindings"] if f["code"] == "JACKSON_FORMAT_DESERIALIZER_CONFLICT"]
        self.assertEqual(len(jfs), 1, jfs)
        self.assertEqual(jfs[0]["severity"], "MEDIUM")
        self.assertEqual(jfs[0]["handlerClass"], "TimestampLocalDateTimeDeserializer")
        self.assertEqual(jfs[0]["targetType"], "LocalDateTime")
        self.assertTrue(jfs[0]["hasZeroFallbackRisk"])
        self.assertEqual(jfs[0]["affectedCount"], 2, jfs[0]["affectedFields"])
        hit_dtos = {(h["dtoClass"], h["field"]) for h in jfs[0]["affectedFields"]}
        self.assertEqual(hit_dtos, {("MidReviewOutcomeVO", "instructTime"), ("OutcomeRecordReqVO", "approvedAt")})
        self.assertIn("1970-01-01", jfs[0]["reason"])
        self.assertEqual(sc["summary"]["highCount"], 0)

        # Verify `check-diff` when making a real DTO edit fires targeted MEDIUM finding (comment-only edit stays silent)
        vo_p = ws / "app-module-review/src/main/java/review/MidReviewOutcomeVO.java"
        orig_vo = vo_p.read_text(encoding="utf-8")
        _w(vo_p, orig_vo.replace("private LocalDateTime instructTime;", "private LocalDateTime instructTime;\n    private String remark;"))
        inv3 = scan(ws, prof, {}, use_cache=False)
        cg3 = build_code_graph_payload(inv3)
        cd = run_check_diff(ws, prof, ws / "docs/cotouch", cg3)
        self.assertEqual(cd["highCount"], 0, cd["findings"])
        jf_diff = [f for f in cd["findings"] if f["code"] == "JACKSON_FORMAT_DESERIALIZER_CONFLICT"]
        self.assertEqual(len(jf_diff), 1, jf_diff)
        self.assertEqual(jf_diff[0]["dtoClass"], "MidReviewOutcomeVO")
        self.assertEqual(jf_diff[0]["field"], "instructTime")

        # Also verify editing the global deserializer itself emits aggregated root-cause MEDIUM finding
        _w(vo_p, orig_vo)
        deser_p = ws / "platform-framework/src/main/java/fw/TimestampLocalDateTimeDeserializer.java"
        _w(deser_p, deser_p.read_text(encoding="utf-8").replace("return LocalDateTime.now();", "if (ts < 0) return null;\n        return LocalDateTime.now();"))
        cd_deser = run_check_diff(ws, prof, ws / "docs/cotouch", build_code_graph_payload(scan(ws, prof, {}, use_cache=False)))
        self.assertEqual(cd_deser["highCount"], 0, cd_deser["findings"])
        jf_deser = [f for f in cd_deser["findings"] if f["code"] == "JACKSON_FORMAT_DESERIALIZER_CONFLICT"]
        self.assertEqual(len(jf_deser), 1, jf_deser)
        self.assertEqual(jf_deser[0]["affectedCount"], 2)

    def test_v311_readonly_sibling_lag_incremental_shape_check_and_check_diff_overlap(self) -> None:
        """Enhancement 3: `shape-check --since-watermark` (CLI + MCP), reverse coupledTriplets on lagging readOnly web repo, `check-diff` overlap alert, and unreachable/aligned/missing watermark blindSpots."""
        from cotouch.audit import run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.mcp_server import handle_mcp_request
        from cotouch.scan import build_code_graph_payload

        ws_parent = Path(self._tmp.name) / "v311_lag_ws"
        be = ws_parent / "be"
        web = ws_parent / "web"
        be.mkdir(parents=True)
        web.mkdir(parents=True)

        _git_init_commit(be, {
            "pom.xml": "<project><artifactId>demo-be</artifactId></project>\n",
            "src/main/java/demo/ProjectChangeController.java": (
                "package demo;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/demo/change\")\n"
                "public class ProjectChangeController {\n"
                "    @GetMapping(\"/page\") public ProjectChangeRespVO page() { return null; }\n"
                "}\n"
            ),
            "src/main/java/demo/ProjectChangeRespVO.java": (
                "package demo;\npublic class ProjectChangeRespVO { private Long id; private String status; }\n"
            ),
            "src/main/java/demo/ProjectChangeMapper.java": (
                "package demo;\npublic interface ProjectChangeMapper { int selectList(); }\n"
            ),
            "src/main/resources/mapper/ProjectChangeMapper.xml": (
                "<mapper namespace=\"demo.ProjectChangeMapper\">\n"
                "  <select id=\"selectList\" resultType=\"int\">SELECT 1 FROM project_change WHERE status = #{status}</select>\n"
                "</mapper>\n"
            ),
            "src/main/java/demo/UnrelatedService.java": (
                "package demo;\npublic class UnrelatedService { public int ping() { return 1; } }\n"
            ),
        })
        _git_init_commit(web, {
            "package.json": '{"name": "demo-web"}\n',
            "src/api/request.ts": "export default { get: (u: string) => u, post: (u: string, d?: any) => u }\n",
            "src/api/change.ts": (
                "import request from './request'\n"
                "export const getChangePage = () => request.get('/demo/change/page')\n"
            ),
            "src/views/change/ChangeManage.vue": (
                "<template><div>{{ list }}</div></template>\n"
                "<script setup lang=\"ts\">\n"
                "import { getChangePage } from '../../api/change'\n"
                "const query = { view: 'MINE' }\n"
                "const list = getChangePage()\n"
                "</script>\n"
            ),
            # Pre-existing legacy issue BEFORE watermark W1 (must be excluded by `--since-watermark`!)
            "src/views/old/LegacyPage.vue": (
                "<template><Teleport to=\"body\"><div class=\"old\">x</div></Teleport></template>\n"
                "<script setup lang=\"ts\">const a = 1</script>\n"
                "<style scoped>.old { z-index: 3100; }</style>\n"
            ),
        })

        w1_sha = subprocess.run(
            ["git", "-C", str(web), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout.strip()
        be_sha = subprocess.run(
            ["git", "-C", str(be), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout.strip()

        # Make 2 lagging commits on readOnly `web` AFTER W1
        _w(web / "src/views/change/ChangeManage.vue", (
            "<template><div>{{ list }}</div></template>\n"
            "<script setup lang=\"ts\">\n"
            "import { getChangePage } from '../../api/change'\n"
            "const query = { view: 'MINE', handling: true, status: 'PENDING' }\n"
            "const list = getChangePage()\n"
            "</script>\n"
        ))
        _w(web / "src/api/lagging.ts", (
            "import request from './request'\n"
            "export const callGhost = () => request.post('/demo/ghost/missing-endpoint')\n"
        ))
        _w(web / "src/assets/unmonitored.ts", "export const x = 1\n")
        subprocess.run(["git", "-C", str(web), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(web), "commit", "-m", "lag commit 1"], check=True, capture_output=True)

        _w(web / "src/views/change/NewOverlay.vue", (
            "<template><Teleport to=\"body\"><div class=\"pop\">x</div></Teleport></template>\n"
            "<script setup lang=\"ts\">const v = true</script>\n"
            "<style scoped>.pop { z-index: 3300; }</style>\n"
        ))
        subprocess.run(["git", "-C", str(web), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(web), "commit", "-m", "lag commit 2"], check=True, capture_output=True)
        w3_sha = subprocess.run(
            ["git", "-C", str(web), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).stdout.strip()

        _w(be / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "demo-lag",
            "graphDir": "docs/cotouch",
            "siblingRepos": {
                "web": {
                    "path": "../web",
                    "readOnly": True,
                    "srcBase": "src",
                    "monitoredPrefixes": ["src/views/", "src/api/"],
                },
            },
            "coupledTriplets": [{
                "id": "change-list-filter",
                "strict": True,
                "members": {
                    "listXml": ["src/main/resources/mapper/ProjectChangeMapper.xml"],
                    "uiPage": ["web:views/change/ChangeManage.vue"],
                },
            }],
        }))
        state_p = be / "docs/cotouch/_meta/graph-state.json"
        _w(state_p, json.dumps({
            "schemaVersion": 2,
            "primary": {"baseCommitSha": be_sha},
            "repos": {"web": {"path": "../web", "readOnly": True, "lastSyncedSha": w1_sha}},
        }))

        prof = load_profile(be, be / "docs/cotouch", required=True)
        sib = siblings(be, prof)
        inv = scan(be, prof, sib, use_cache=False)

        # 1. Incremental `shape-check --since-watermark` focuses ONLY on lagging files (excludes pre-existing LegacyPage.vue)
        sc_lag = run_shape_check(inv, root=be, prof=prof, sib=sib, since_watermark=True, graph_dir=be / "docs/cotouch")
        self.assertEqual(sc_lag["siblingLag"]["totalLagCommits"], 2, sc_lag["siblingLag"])
        self.assertEqual(sc_lag["siblingLag"]["totalLagFiles"], 3, sc_lag["siblingLag"])
        self.assertEqual([o["file"] for o in sc_lag["orphanCalls"]], ["web:api/lagging.ts"])
        tz_files = [f["frontendFile"] for f in sc_lag["staticGuardFindings"] if f["code"] == "TELEPORT_STATIC_ZINDEX"]
        self.assertEqual(tz_files, ["web:views/change/NewOverlay.vue"], tz_files)
        trip_lag = [f for f in sc_lag["staticGuardFindings"] if f["code"] == "READONLY_SIBLING_LAG_TRIPLET_DRIFT"]
        self.assertEqual(len(trip_lag), 1, sc_lag["staticGuardFindings"])
        self.assertEqual(trip_lag[0]["severity"], "MEDIUM")
        self.assertEqual(trip_lag[0]["tripletId"], "change-list-filter")

        # Verify CLI `--since-watermark` & MCP `sinceWatermark: true` parity
        cli_script = Path(__file__).resolve().parents[1] / "scripts/cotouch_cli.py"
        cli_proc = subprocess.run(
            [sys.executable, str(cli_script), "shape-check", "--root", str(be), "--since-watermark", "--format", "json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
        cli_data = json.loads(cli_proc.stdout)
        self.assertEqual(cli_data["siblingLag"]["totalLagCommits"], 2)
        self.assertEqual([o["file"] for o in cli_data["orphanCalls"]], ["web:api/lagging.ts"])

        mcp_resp = handle_mcp_request(
            {
                "jsonrpc": "2.0", "id": 42, "method": "tools/call",
                "params": {"name": "cotouch_shape_check", "arguments": {"root": str(be), "sinceWatermark": True}},
            },
            default_root=str(be),
        )
        assert mcp_resp is not None
        self.assertFalse(mcp_resp["result"]["isError"], mcp_resp)
        self.assertEqual(mcp_resp["result"]["structuredContent"]["siblingLag"]["totalLagCommits"], 2)

        # 2. `check-diff` overlap alert when editing coupled backend XML (MEDIUM only, --strict stays ok!)
        xml_p = be / "src/main/resources/mapper/ProjectChangeMapper.xml"
        _w(xml_p, xml_p.read_text(encoding="utf-8").replace("WHERE status = #{status}", "WHERE status = #{status} AND deleted = 0"))
        cg_lag = build_code_graph_payload(scan(be, prof, sib, use_cache=False))
        cd_ov = run_check_diff(be, prof, be / "docs/cotouch", cg_lag)
        self.assertTrue(cd_ov["ok"], cd_ov["findings"])
        self.assertEqual(cd_ov["highCount"], 0)
        ov_hits = [f for f in cd_ov["findings"] if f["code"] == "READONLY_SIBLING_LAG_OVERLAP"]
        self.assertEqual(len(ov_hits), 1, cd_ov["findings"])
        self.assertEqual(ov_hits[0]["missingFile"], "web:views/change/ChangeManage.vue")
        self.assertIn("Sibling Lag Note", cd_ov["markdown"])

        # Editing an UNCOUPLED backend file must NOT emit READONLY_SIBLING_LAG_OVERLAP (zero noise!)
        subprocess.run(["git", "-C", str(be), "checkout", "--", "src/main/resources/mapper/ProjectChangeMapper.xml"], check=True)
        unrel_p = be / "src/main/java/demo/UnrelatedService.java"
        _w(unrel_p, unrel_p.read_text(encoding="utf-8").replace("return 1;", "return 2;"))
        cd_unrel = run_check_diff(be, prof, be / "docs/cotouch", build_code_graph_payload(scan(be, prof, sib, use_cache=False)))
        self.assertEqual([f for f in cd_unrel["findings"] if f["code"] == "READONLY_SIBLING_LAG_OVERLAP"], [])
        self.assertIn("Sibling Lag Note", cd_unrel["markdown"])

        # 3. Aligned watermark -> 0 findings, 0 verifiedEndpoints
        _w(state_p, json.dumps({
            "schemaVersion": 2,
            "primary": {"baseCommitSha": be_sha},
            "repos": {"web": {"path": "../web", "readOnly": True, "lastSyncedSha": w3_sha}},
        }))
        sc_aligned = run_shape_check(inv, root=be, prof=prof, sib=sib, since_watermark=True, graph_dir=be / "docs/cotouch")
        self.assertEqual(sc_aligned["summary"]["verifiedEndpoints"], 0)
        self.assertEqual(sc_aligned["orphanCalls"], [])
        self.assertEqual(sc_aligned["staticGuardFindings"], [])

        # 4. Unreachable watermark (rebased SHA) -> explicit SIBLING_WATERMARK_UNREACHABLE blindSpot
        _w(state_p, json.dumps({
            "schemaVersion": 2,
            "primary": {"baseCommitSha": be_sha},
            "repos": {"web": {"path": "../web", "readOnly": True, "lastSyncedSha": "deadbeef" * 5}},
        }))
        sc_unreach = run_shape_check(inv, root=be, prof=prof, sib=sib, since_watermark=True, graph_dir=be / "docs/cotouch")
        self.assertTrue(
            any(b["kind"] == "SIBLING_WATERMARK_UNREACHABLE" and b["alias"] == "web" for b in sc_unreach.get("blindSpots") or ()),
            sc_unreach.get("blindSpots"),
        )

        # 5. Missing graph-state.json -> explicit WATERMARK_STATE_MISSING blindSpot
        state_p.unlink()
        sc_nostate = run_shape_check(inv, root=be, prof=prof, sib=sib, since_watermark=True, graph_dir=be / "docs/cotouch")
        self.assertTrue(
            any(b["kind"] == "WATERMARK_STATE_MISSING" for b in sc_nostate.get("blindSpots") or ()),
            sc_nostate.get("blindSpots"),
        )

    def test_v311_ast_guards_no_strict_high_heuristics_and_utf8_subprocess(self) -> None:
        """Permanent AST parity guard: new heuristic rules stay MEDIUM (0% --strict false-block) & subprocess text calls pass utf-8."""
        import ast

        for fname_sub in ("guards.py", "adaptive.py", "evolve.py", "fuzz_harness.py"):
            sub_src = (ENGINE / "cotouch" / fname_sub).read_text(encoding="utf-8")
            tree = ast.parse(sub_src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run":
                    kw_names = {kw.arg for kw in node.keywords if kw.arg}
                    if "text" in kw_names:
                        self.assertIn(
                            "encoding",
                            kw_names,
                            f"subprocess.run(text=True) in {fname_sub} must specify encoding='utf-8'",
                        )

        heuristic_codes = (
            "ENUM_FRONTEND_GATE_UNTOUCHED",
            "ENUM_FRONTEND_DISPATCH_GAP",
            "JACKSON_FORMAT_DESERIALIZER_CONFLICT",
            "JACKSON_FORMAT_SERIALIZER_CONFLICT",
            "READONLY_SIBLING_LAG_OVERLAP",
            "READONLY_SIBLING_LAG_TRIPLET_DRIFT",
            "WL_TOPOLOGICAL_DEVIATION",
            "LEARNED_COCHANGE_RULE",
        )
        for fname in ("guards.py", "check_diff.py", "audit.py", "adaptive.py", "evolve.py"):
            src = (ENGINE / "cotouch" / fname).read_text(encoding="utf-8")
            for hcode in heuristic_codes:
                self.assertNotRegex(
                    src,
                    rf'"{hcode}"\s*,\s*"HIGH"|"severity"\s*:\s*"HIGH"[^}}]{{0,120}}"{hcode}"',
                    f"{fname} must never emit heuristic code {hcode} as HIGH",
                )

    def test_v311_review_hardening_parsers_warm_brief_scoping_and_fp_guards(self) -> None:
        """Review hardening: >400-node warm-cache brief, Java switch w/ Boolean.TRUE, TS inline Record/backtick URL/Vue apostrophe, Track C/superset FPs, Jackson .getInstance/SimpleModule/constant pattern/Redis-in-AutoConfig, and --since-watermark scoping/deleted/diverged."""
        from cotouch.audit import run_shape_check
        from cotouch.brief import build_brief
        from cotouch.check_diff import run_check_diff
        from cotouch.cli import _get_code_graph
        from cotouch.contracts import (
            _extract_jvm_enum_dispatches,
            _extract_jvm_fields,
            extract_ts_enum_literal_gates,
        )
        from cotouch.scan import build_code_graph_payload

        # 1. Hostile parser unit assertions: Java switch w/ Boolean.TRUE & nested switch & string literal
        java_sw = (
            'public class Sw {\n'
            '  String fake = "Map.of(FakeEnum.A, FakeEnum.B, FakeEnum.C)";\n'
            '  Boolean check(NodeEnum n, int x) {\n'
            '    switch (n) {\n'
            '      case ARCHIVE_MANAGER: return Boolean.TRUE;\n'
            '      case RESEARCH_DEPT_LEADER:\n'
            '        switch (x) { case INNER_A: break; case INNER_B: break; }\n'
            '        return BigDecimal.ZERO.signum() == 0;\n'
            '      case FINANCE_REVIEW: return Boolean.FALSE;\n'
            '      default: return Boolean.FALSE;\n'
            '    }\n'
            '  }\n'
            '}\n'
        )
        disps = _extract_jvm_enum_dispatches(java_sw)
        self.assertEqual(len(disps), 1, disps)
        self.assertEqual(disps[0]["kind"], "switch")
        self.assertEqual(disps[0]["constants"], ["ARCHIVE_MANAGER", "RESEARCH_DEPT_LEADER", "FINANCE_REVIEW"])

        # 2. Hostile TS/Vue parser assertions: inline-object Record, backtick URL template, Vue apostrophe, property `.includes`, unquoted single-word keys
        ts_complex = (
            "export const NODE_META: Record<string, { label: string; color: string }> = {\n"
            "  ARCHIVE_MANAGER: { label: 'a', color: 'red' },\n"
            "  RESEARCH_DEPT_LEADER: { label: 'r', color: 'blue' },\n"
            "}\n"
            "export const STAGE_LABELS: Record<string, string> = {\n"
            "  PROPOSAL: '立项',\n"
            "  MIDTERM: '中期',\n"
            "  CONCLUDE: '结项',\n"
            "}\n"
            "function getDocUrl(code: string) {\n"
            "  switch (code) {\n"
            "    case 'ARCHIVE_MANAGER': return `https://docs.example.com/a/${code}`\n"
            "    case 'RESEARCH_DEPT_LEADER': return `https://docs.example.com/r/${code}`\n"
            "    case 'FINANCE_REVIEW': return 'f'\n"
            "    case 'DEAN_APPROVAL': return 'd'\n"
            "  }\n"
            "}\n"
            "export const hit = map['ARCHIVE_MANAGER'].includes('x')\n"
        )
        gates_ts, _ = extract_ts_enum_literal_gates(ts_complex, "src/views/nodeMeta.ts")
        by_name_g = {g["name"]: g for g in gates_ts}
        self.assertIn("NODE_META", by_name_g, gates_ts)
        self.assertEqual(by_name_g["NODE_META"]["literals"], ["ARCHIVE_MANAGER", "RESEARCH_DEPT_LEADER"])
        self.assertIn("STAGE_LABELS", by_name_g, gates_ts)
        self.assertEqual(by_name_g["STAGE_LABELS"]["literals"], ["PROPOSAL", "MIDTERM", "CONCLUDE"])
        self.assertIn("switch", by_name_g, gates_ts)
        self.assertEqual(
            by_name_g["switch"]["literals"],
            ["ARCHIVE_MANAGER", "RESEARCH_DEPT_LEADER", "FINANCE_REVIEW", "DEAN_APPROVAL"],
        )
        self.assertNotIn("inline.includes", by_name_g, gates_ts)

        vue_apostrophe = (
            "<template><div>Don't click here</div></template>\n"
            "<script setup lang=\"ts\">\n"
            "// const GHOST = new Set(['ARCHIVE_MANAGER'])\n"
            "export const ok = true\n"
            "</script>\n"
        )
        gates_vue, lits_vue = extract_ts_enum_literal_gates(vue_apostrophe, "src/views/Safe.vue")
        self.assertEqual(gates_vue, [], gates_vue)
        self.assertEqual(lits_vue, [], lits_vue)

        # 3. Hostile Java fields: multiline `@NotNull(groups = {Create.class})` must NOT wipe `@JsonDeserialize`, constant `pattern = DateUtils.FMT`, and `<` inside record param
        java_fields_src = (
            "public class TrickyReqVO {\n"
            "  @JsonDeserialize(using = SafeDeser.class)\n"
            "  @NotNull(\n"
            "    groups = {Create.class}\n"
            "  )\n"
            "  @JsonFormat(pattern = DateUtils.FORMAT_YMD_HMS)\n"
            "  private LocalDateTime safeTime;\n"
            "  @JsonFormat(pattern = DateUtils.FORMAT_YMD_HMS)\n"
            "  private LocalDateTime unsafeConstPattern;\n"
            "}\n"
        )
        f_list = {f["name"]: f for f in _extract_jvm_fields(java_fields_src, None)}
        self.assertTrue(f_list["safeTime"].get("hasFieldDeserializer"), f_list["safeTime"])
        self.assertEqual(f_list["safeTime"]["jsonFormat"]["pattern"], "DateUtils.FORMAT_YMD_HMS")
        self.assertEqual(f_list["unsafeConstPattern"]["jsonFormat"]["pattern"], "DateUtils.FORMAT_YMD_HMS")
        self.assertFalse(f_list["unsafeConstPattern"].get("hasFieldDeserializer", False))

        rec_fields = {
            f["name"]: f
            for f in _extract_jvm_fields("", '@Custom(flag = a < b) LocalDateTime firstDt, @JsonFormat(pattern = "yyyy-MM-dd") LocalDateTime secondDt')
        }
        self.assertIn("secondDt", rec_fields, rec_fields)
        self.assertEqual(rec_fields["secondDt"]["jsonFormat"]["pattern"], "yyyy-MM-dd")

        # 4. >400-node warm-cache `brief` on an enum + Track C shared-enum FP + superset-enum FP + Rule 4 unrelated-enum hi_sig + Jackson SimpleModule/.getInstance/Redis-in-AutoConfig/DB-entity
        ws_big = Path(self._tmp.name) / "v311_harden_big"
        be_big = ws_big / "be"
        web_big = ws_big / "web"
        be_big.mkdir(parents=True)
        web_big.mkdir(parents=True)
        bulk_files: dict[str, str] = {
            "pom.xml": "<project><artifactId>big-demo</artifactId></project>\n",
            "src/main/java/demo/BaseNodeEnum.java": (
                "package demo;\npublic enum BaseNodeEnum {\n"
                "  ARCHIVE_MANAGER, RESEARCH_DEPT_LEADER, FINANCE_REVIEW, DEAN_APPROVAL, SHARED_REVIEW_NODE;\n"
                "}\n"
            ),
            "src/main/java/demo/ExtNodeEnum.java": (
                "package demo;\npublic enum ExtNodeEnum {\n"
                "  ARCHIVE_MANAGER, RESEARCH_DEPT_LEADER, FINANCE_REVIEW, DEAN_APPROVAL, SHARED_REVIEW_NODE, EXTRA_SUP_NODE;\n"
                "}\n"
            ),
            "src/main/java/demo/OtherOrderEnum.java": (
                "package demo;\npublic enum OtherOrderEnum { ALPHA_ONE, BETA_TWO, GAMMA_THREE, DELTA_FOUR; }\n"
            ),
            # High-fanout (>8) regular consumer that references BaseNodeEnum but only dispatches on OtherOrderEnum (must NOT fire as BaseNodeEnum dispatch!)
            "src/main/java/demo/UnrelatedDispatchHelper.java": (
                "package demo;\nimport java.util.Map;\npublic class UnrelatedDispatchHelper {\n"
                "  public BaseNodeEnum ref() { return BaseNodeEnum.ARCHIVE_MANAGER; }\n"
                "  public static final Map<OtherOrderEnum, String> M = Map.of(\n"
                "    OtherOrderEnum.ALPHA_ONE, \"a\", OtherOrderEnum.BETA_TWO, \"b\", OtherOrderEnum.GAMMA_THREE, \"c\");\n"
                "}\n"
            ),
            # Jackson: SimpleModule bare `addDeserializer` + `.getInstance()` + `redisObjectMapper()` inside `JacksonAutoConfiguration` + DB entity negative
            "src/main/java/fw/CustomTimeDeser.java": (
                "package fw;\nimport com.fasterxml.jackson.databind.JsonDeserializer;\nimport java.time.LocalDateTime;\n"
                "public class CustomTimeDeser extends JsonDeserializer<LocalDateTime> {\n"
                "  public static CustomTimeDeser getInstance() { return new CustomTimeDeser(); }\n"
                "  public LocalDateTime deserialize(com.fasterxml.jackson.core.JsonParser p, com.fasterxml.jackson.databind.DeserializationContext c) { return null; }\n"
                "}\n"
            ),
            "src/main/java/fw/CustomLocalDateDeser.java": (
                "package fw;\nimport com.fasterxml.jackson.databind.JsonDeserializer;\nimport java.time.LocalDate;\n"
                "public class CustomLocalDateDeser extends JsonDeserializer<LocalDate> {\n"
                "  public LocalDate deserialize(com.fasterxml.jackson.core.JsonParser p, com.fasterxml.jackson.databind.DeserializationContext c) { return null; }\n"
                "}\n"
            ),
            "src/main/java/fw/CustomTimeModule.java": (
                "package fw;\nimport com.fasterxml.jackson.databind.module.SimpleModule;\nimport java.time.LocalDateTime;\n"
                "public class CustomTimeModule extends SimpleModule {\n"
                "  public CustomTimeModule() {\n"
                "    addDeserializer(LocalDateTime.class, CustomTimeDeser.getInstance());\n"
                "  }\n"
                "}\n"
            ),
            "src/main/java/fw/JacksonAutoConfiguration.java": (
                "package fw;\nimport com.fasterxml.jackson.databind.module.SimpleModule;\nimport java.time.LocalDate;\n"
                "public class JacksonAutoConfiguration {\n"
                "  public SimpleModule redisObjectMapper() {\n"
                "    SimpleModule m = new SimpleModule();\n"
                "    m.addDeserializer(LocalDate.class, new CustomLocalDateDeser());\n"
                "    return m;\n"
                "  }\n"
                "}\n"
            ),
            "src/main/java/demo/OrderDO.java": (
                "package demo;\nimport com.baomidou.mybatisplus.annotation.TableName;\n"
                "import com.fasterxml.jackson.annotation.JsonFormat;\nimport java.time.LocalDateTime;\n"
                "@TableName(\"t_order\")\npublic class OrderDO {\n"
                "  @JsonFormat(pattern = \"yyyy-MM-dd HH:mm:ss\") private LocalDateTime createTime;\n"
                "}\n"
            ),
            "src/main/java/demo/OrderSaveReqVO.java": (
                "package demo;\nimport com.fasterxml.jackson.annotation.JsonFormat;\n"
                "import java.time.LocalDate;\nimport java.time.LocalDateTime;\n"
                "public class OrderSaveReqVO {\n"
                "  @JsonFormat(pattern = DateUtils.FORMAT_YMD_HMS) private LocalDateTime orderTime;\n"
                "  @JsonFormat(pattern = \"yyyy-MM-dd\") private LocalDate redisDate;\n"
                "}\n"
            ),
            "src/main/java/demo/OrderSaveController.java": (
                "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/demo/order\")\npublic class OrderSaveController {\n"
                "  @PostMapping(\"/save\") public Boolean save(@RequestBody OrderSaveReqVO req) { return true; }\n"
                "}\n"
            ),
        }
        # Populate >400 nodes so `load_local_code_graph_from_store` warm-cache subgraph threshold (>400) activates!
        for i in range(410):
            bulk_files[f"src/main/java/pad/Pad{i}Helper.java"] = f"package pad;\npublic class Pad{i}Helper {{ public int v() {{ return {i}; }} }}\n"
        for i in range(1, 10):
            bulk_files[f"src/main/java/demo/BaseRef{i}Service.java"] = (
                f"package demo;\npublic class BaseRef{i}Service {{ public BaseNodeEnum g() {{ return BaseNodeEnum.ARCHIVE_MANAGER; }} }}\n"
            )
        bulk_files["src/main/java/demo/UniqueGateEnum.java"] = (
            "package demo;\npublic enum UniqueGateEnum { SOLE_ARCHIVE_GATE, SOLE_OFFICE_GATE, SOLE_FINANCE_GATE; }\n"
        )
        _git_init_commit(be_big, bulk_files)
        _git_init_commit(web_big, {
            "package.json": '{"name": "web-big"}\n',
            "src/views/uniqueGate.ts": "export const SOLE_SET = new Set(['SOLE_ARCHIVE_GATE'])\n",
            "src/views/sharedRef.ts": "export const SHARED_SET = new Set(['SHARED_REVIEW_NODE'])\n",
            # 100%-complete Record for BaseNodeEnum (5/5) — must NOT trigger false gap against superset ExtNodeEnum (5/6)!
            "src/views/completeBase.ts": (
                "export const BASE_LABELS: Record<string, string> = {\n"
                "  ARCHIVE_MANAGER: 'a', RESEARCH_DEPT_LEADER: 'r', FINANCE_REVIEW: 'f', DEAN_APPROVAL: 'd', SHARED_REVIEW_NODE: 's',\n"
                "}\n"
            ),
        })
        _w(be_big / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "big-demo",
            "graphDir": "docs/cotouch",
            "siblingRepos": {"web": {"path": "../web", "readOnly": True, "srcBase": "src"}},
        }))
        prof_b = load_profile(be_big, be_big / "docs/cotouch", required=True)
        sib_b = siblings(be_big, prof_b)
        # Warm up SQLite cache (>400 nodes)
        inv_b = scan(be_big, prof_b, sib_b, use_cache=True, persist_cache=True)
        self.assertGreater(len(inv_b["entityNodes"]), 400)
        # `_get_code_graph(..., target_hints=["UniqueGateEnum"])` MUST bypass local subgraph for enums so warm-cache `brief` finds `uniqueGate.ts`!
        cg_warm_b = _get_code_graph(be_big, be_big / "docs/cotouch", prof_b, sib_b, target_hints=["UniqueGateEnum"])
        br_warm_b = build_brief(be_big, prof_b, be_big / "docs/cotouch", sib_b, ["UniqueGateEnum"], cg=cg_warm_b)
        self.assertIn("web:views/uniqueGate.ts", [x["file"] for x in br_warm_b["mustCheckTouchpoints"]], br_warm_b["mustCheckTouchpoints"])

        # Whole-repo `shape-check`: 0 false gap on completeBase.ts vs superset ExtNodeEnum; Jackson catches SimpleModule+.getInstance+DateUtils.FORMAT_YMD_HMS while ignoring Redis-in-AutoConfig & OrderDO!
        sc_b = run_shape_check(inv_b, root=be_big, prof=prof_b, sib=sib_b)
        fe_gaps_b = [f for f in sc_b["staticGuardFindings"] if f["code"] == "ENUM_FRONTEND_DISPATCH_GAP"]
        self.assertEqual(fe_gaps_b, [], fe_gaps_b)
        jf_b = [f for f in sc_b["staticGuardFindings"] if f["code"] == "JACKSON_FORMAT_DESERIALIZER_CONFLICT"]
        self.assertEqual(len(jf_b), 1, jf_b)
        self.assertEqual(jf_b[0]["handlerClass"], "CustomTimeDeser")
        self.assertEqual(jf_b[0]["affectedCount"], 1, jf_b[0]["affectedFields"])
        self.assertEqual(jf_b[0]["affectedFields"][0]["dtoClass"], "OrderSaveReqVO")
        self.assertEqual(jf_b[0]["affectedFields"][0]["field"], "orderTime")

        # Shared-enum deletion FP guard + Rule 4 unrelated-enum hi_sig guard: remove SHARED_REVIEW_NODE from BaseNodeEnum (still in ExtNodeEnum!)
        _w(be_big / "src/main/java/demo/BaseNodeEnum.java", (
            "package demo;\npublic enum BaseNodeEnum {\n"
            "  ARCHIVE_MANAGER, RESEARCH_DEPT_LEADER, FINANCE_REVIEW, DEAN_APPROVAL;\n"
            "}\n"
        ))
        cd_b = run_check_diff(be_big, prof_b, be_big / "docs/cotouch", build_code_graph_payload(scan(be_big, prof_b, sib_b, use_cache=False)))
        self.assertEqual(
            [f for f in cd_b["findings"] if f["code"] == "ENUM_FRONTEND_GATE_UNTOUCHED" and f["missingFile"] == "web:views/sharedRef.ts"],
            [],
            cd_b["findings"],
        )
        self.assertEqual(
            [f for f in cd_b["findings"] if f["code"] == "ENUM_CONSUMER_UNTOUCHED" and f["missingFile"].endswith("UnrelatedDispatchHelper.java")],
            [],
            cd_b["findings"],
        )

        # 5. `--since-watermark` scoping: srcBase-relative monitoredPrefixes, boundary safety, --only-repo, --exclude, deleted file, Request DTO overlap, diverged branch SHA, bare repo blindSpot
        ws_sc = Path(self._tmp.name) / "v311_harden_scope"
        be_s = ws_sc / "be"
        web_s = ws_sc / "web"
        adm_s = ws_sc / "admin"
        be_s.mkdir(parents=True)
        web_s.mkdir(parents=True)
        adm_s.mkdir(parents=True)
        _git_init_commit(be_s, {
            "pom.xml": "<project><artifactId>scope-be</artifactId></project>\n",
            "src/main/java/demo/ItemReqVO.java": "package demo;\npublic class ItemReqVO { private Long id; }\n",
            "src/main/java/demo/ItemController.java": (
                "package demo;\nimport org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/demo/item\")\npublic class ItemController {\n"
                "  @PostMapping(\"/create\") public Boolean create(@RequestBody ItemReqVO req) { return true; }\n"
                "}\n"
            ),
            "src/main/resources/mapper/ExcludedMapper.xml": "<mapper namespace=\"demo.Ex\"><select id=\"s\">SELECT 1</select></mapper>\n",
        })
        _git_init_commit(web_s, {
            "package.json": '{"name": "web-s"}\n',
            "src/api/request.ts": "export default { post: (u: string, d?: any) => u }\n",
            "src/api/item.ts": "import request from './request'\nexport const createItem = (d: any) => request.post('/demo/item/create', d)\n",
            "src/views/excluded/SkipMe.vue": "<template><div/></template>\n<script setup lang=\"ts\">const status = 'A'</script>\n",
        })
        _git_init_commit(adm_s, {
            "package.json": '{"name": "adm-s"}\n',
            "src/api/adm.ts": "export const a = 1\n",
        })
        w1 = subprocess.run(["git", "-C", str(web_s), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()
        a1 = subprocess.run(["git", "-C", str(adm_s), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()
        b1 = subprocess.run(["git", "-C", str(be_s), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()

        # Modify web: edit item.ts, edit excluded/SkipMe.vue, add api-legacy/leak.ts (must NOT match monitoredPrefix "api"!), and delete views/del.vue later
        _w(web_s / "src/api/item.ts", "import request from './request'\nexport const createItem = (d: any) => request.post('/demo/item/create', d)\nexport const ghost = () => request.post('/demo/item/ghost')\n")
        _w(web_s / "src/api-legacy/leak.ts", "import request from './request'\nexport const leakGhost = () => request.post('/demo/leak/ghost')\n")
        _w(web_s / "src/views/excluded/SkipMe.vue", "<template><div/></template>\n<script setup lang=\"ts\">const status = 'PENDING'; const filter = true</script>\n")
        subprocess.run(["git", "-C", str(web_s), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(web_s), "commit", "-q", "-m", "web lag"], check=True, capture_output=True)

        # Profile uses srcBase-relative `monitoredPrefixes: ["views", "api"]` (NO trailing slash & NO `src/` prefix!)
        _w(be_s / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "scope-demo",
            "graphDir": "docs/cotouch",
            "siblingRepos": {
                "web": {"path": "../web", "readOnly": True, "srcBase": "src", "monitoredPrefixes": ["views", "api"]},
                "admin": {"path": "../admin", "readOnly": True, "srcBase": "src"},
            },
            "coupledTriplets": [{
                "id": "excluded-trip",
                "members": {
                    "xml": ["src/main/resources/mapper/ExcludedMapper.xml"],
                    "ui": ["web:views/excluded/SkipMe.vue"],
                },
            }],
        }))
        state_s = be_s / "docs/cotouch/_meta/graph-state.json"
        _w(state_s, json.dumps({
            "schemaVersion": 2,
            "primary": {"baseCommitSha": b1},
            "repos": {
                "web": {"path": "../web", "readOnly": True, "lastSyncedSha": w1},
                "admin": {"path": "../admin", "readOnly": True, "lastSyncedSha": "deadbeef" * 5},
            },
        }))
        prof_s = load_profile(be_s, be_s / "docs/cotouch", required=True)
        sib_s = siblings(be_s, prof_s)
        inv_s = scan(be_s, prof_s, sib_s, use_cache=False)

        # `--only-repo web --exclude web:views/excluded/ --since-watermark`:
        # - Finds `web:api/item.ts` via srcBase-relative `monitoredPrefixes: ["views", "api"]`
        # - Excludes `src/api-legacy/leak.ts` (boundary-safe prefix check!)
        # - Excludes `admin` unreachable blindSpot (`--only-repo web` respected!)
        # - Excludes `web:views/excluded/SkipMe.vue` from reverse coupledTriplets (`--exclude` respected!)
        sc_s = run_shape_check(
            inv_s, root=be_s, prof=prof_s, sib=sib_s,
            only_repos=["web"], exclude_prefixes=["web:views/excluded/"],
            since_watermark=True, graph_dir=be_s / "docs/cotouch",
        )
        self.assertEqual([o["file"] for o in sc_s["orphanCalls"]], ["web:api/item.ts"], sc_s["orphanCalls"])
        self.assertNotIn("admin", sc_s["siblingLag"]["siblings"])
        self.assertFalse(any(b.get("alias") == "admin" for b in sc_s.get("blindSpots") or ()), sc_s.get("blindSpots"))
        self.assertEqual(
            [f for f in sc_s["staticGuardFindings"] if f["code"] == "READONLY_SIBLING_LAG_TRIPLET_DRIFT"],
            [],
            sc_s["staticGuardFindings"],
        )

        # Request DTO (`ACCEPTS_DTO`) edit triggers Rule 20 READONLY_SIBLING_LAG_OVERLAP on `web:api/item.ts`
        _w(be_s / "src/main/java/demo/ItemReqVO.java", "package demo;\npublic class ItemReqVO { private Long id; private String title; }\n")
        cd_req = run_check_diff(be_s, prof_s, be_s / "docs/cotouch", build_code_graph_payload(scan(be_s, prof_s, sib_s, use_cache=False)))
        self.assertTrue(
            any(f["code"] == "READONLY_SIBLING_LAG_OVERLAP" and f["missingFile"] == "web:api/item.ts" for f in cd_req["findings"]),
            cd_req["findings"],
        )

        # Diverged / rolled-back `savedSha` (exists in git history, NOT an ancestor of HEAD!) -> SIBLING_WATERMARK_UNREACHABLE
        w2 = subprocess.run(["git", "-C", str(web_s), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()
        subprocess.run(["git", "-C", str(web_s), "checkout", "-q", "-b", "alt-branch", w1], check=True)
        _w(web_s / "src/api/alt.ts", "export const alt = 1\n")
        subprocess.run(["git", "-C", str(web_s), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(web_s), "commit", "-q", "-m", "alt"], check=True, capture_output=True)
        _w(state_s, json.dumps({
            "schemaVersion": 2,
            "primary": {"baseCommitSha": b1},
            "repos": {"web": {"path": "../web", "readOnly": True, "lastSyncedSha": w2}},
        }))
        sc_div = run_shape_check(inv_s, root=be_s, prof=prof_s, sib=sib_s, only_repos=["web"], since_watermark=True, graph_dir=be_s / "docs/cotouch")
        self.assertTrue(
            any(b["kind"] == "SIBLING_WATERMARK_UNREACHABLE" and b["alias"] == "web" for b in sc_div.get("blindSpots") or ()),
            sc_div.get("blindSpots"),
        )

        # Bare repo with no siblings + `--since-watermark` emits NO_SIBLING_REPOS_CONFIGURED blindSpot (never silent!)
        sc_nosib = run_shape_check(inv_s, root=be_s, prof=prof_s, sib={}, since_watermark=True, graph_dir=be_s / "docs/cotouch")
        self.assertTrue(
            any(b["kind"] == "NO_SIBLING_REPOS_CONFIGURED" for b in sc_nosib.get("blindSpots") or ()),
            sc_nosib.get("blindSpots"),
        )

    def test_v312_self_evolving_pipeline_eval_learn_checkdiff_dampen_prune_and_mcp(self) -> None:
        """End-to-end self-evolving pipeline: zero new subcommands, root-only eval/prune, eval --learn-rules --apply-rules, >400-node warm localSubgraph brief, check-diff LEARNED_COCHANGE_RULE + WL_TOPOLOGICAL_DEVIATION (never HIGH), dampening via flag/commit advances, prune --prune-learned-rules, and MCP outputSchema parity."""
        import argparse
        import contextlib
        import io
        import os

        from cotouch.cli import _get_code_graph, build_parser
        from cotouch.mcp_server import handle_mcp_request

        # 1. Zero new top-level CLI subcommands (`eval` and `prune` extended cleanly)
        parser = build_parser()
        sub_actions = [a for a in parser._subparsers._actions if isinstance(a, argparse._SubParsersAction)]
        self.assertEqual(len(sub_actions), 1)
        cmd_names = set(sub_actions[0].choices.keys())
        self.assertEqual(
            cmd_names,
            {
                "demo", "scan", "doctor", "init", "draft", "verify", "fix-anchors", "sync",
                "query", "triage", "brief", "check-diff", "auto", "hook",
                "setup", "eval", "export", "fingerprint", "vendor",
                "route-map", "shape-check", "api-impact", "trace", "mesh", "flag",
                "flags", "prune", "locate", "search", "mcp",
            },
        )
        # v4.0.0: legacy v1/v2 aliases (`install-hooks`, `export-html`, `verify --batch`, `scripts/deep_graph_cli.py`) retired
        self.assertFalse((Path(__file__).resolve().parents[1] / "scripts/deep_graph_cli.py").exists())
        with self.assertRaises(SystemExit), io.StringIO() as err_buf:
            prev_err = sys.stderr
            sys.stderr = err_buf
            try:
                parser.parse_args(["verify", "--batch", "6"])
            finally:
                sys.stderr = prev_err
        eval_args = parser.parse_args(["eval", "--learn-rules", "--apply-rules", "--max-fp-rate", "0.02", "--min-support", "2"])
        self.assertTrue(eval_args.learn_rules)
        self.assertTrue(eval_args.apply_rules)
        prune_args = parser.parse_args(["prune", "--prune-learned-rules"])
        self.assertTrue(prune_args.prune_learned_rules)

        # 2. Build Zero-Doc primary repo `be` (>400 nodes + 1-WL endpoint cohort) & sibling `web` repo
        ws = Path(self._tmp.name) / "v312_self_evolving_ws"
        be = ws / "be"
        web = ws / "web"
        be.mkdir(parents=True)
        web.mkdir(parents=True)

        be_init_files: dict[str, str] = {
            "pom.xml": "<project><artifactId>acme-evolve</artifactId></project>\n",
            "src/main/java/demo/dispatch/OrderDispatchHandler.java": (
                "package demo.dispatch;\n"
                "public class OrderDispatchHandler {\n"
                "  public String step() { return \"order\"; }\n"
                "}\n"
            ),
            "src/main/java/demo/dispatch/ReviewQuotaHandler.java": (
                "package demo.dispatch;\n"
                "public class ReviewQuotaHandler {\n"
                "  public String step() { return \"review\"; }\n"
                "}\n"
            ),
            "src/main/java/demo/export/BillingSettlementJob.java": (
                "package demo.export;\n"
                "public class BillingSettlementJob {\n"
                "  public String runExport() { return \"billing\"; }\n"
                "}\n"
            ),
            "src/main/java/demo/export/AuditRetentionJob.java": (
                "package demo.export;\n"
                "public class AuditRetentionJob {\n"
                "  public String runExport() { return \"audit\"; }\n"
                "}\n"
            ),
            "src/main/java/demo/aspect/AuditAspect.java": (
                "package demo.aspect;\n"
                "import org.aspectj.lang.annotation.*;\n"
                "@Aspect\n"
                "public class AuditAspect {\n"
                "  @Around(\"@annotation(demo.aspect.AuditLog)\")\n"
                "  public Object log() { return null; }\n"
                "}\n"
            ),
            "src/main/java/demo/order/controller/OrderController.java": (
                "package demo.order.controller;\n"
                "import demo.aspect.AuditLog;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n"
                "@RequestMapping(\"/orders\")\n"
                "public class OrderController {\n"
                "  @AuditLog\n"
                "  @PostMapping(\"/create\")\n"
                "  public Boolean create() { return true; }\n\n"
                "  @AuditLog\n"
                "  @PostMapping(\"/update\")\n"
                "  public Boolean update() { return true; }\n\n"
                "  @AuditLog\n"
                "  @PostMapping(\"/submit\")\n"
                "  public Boolean submit() { return true; }\n\n"
                "  @AuditLog\n"
                "  @PostMapping(\"/approve\")\n"
                "  public Boolean approve() { return true; }\n\n"
                "  @AuditLog\n"
                "  @PostMapping(\"/reject\")\n"
                "  public Boolean reject() { return true; }\n\n"
                "  @AuditLog\n"
                "  @PostMapping(\"/archive\")\n"
                "  public Boolean archive() { return true; }\n"
                "}\n"
            ),
        }
        for i in range(20):
            be_init_files[f"src/main/java/demo/pub/Pub{i}Controller.java"] = (
                f"package demo.pub;\nimport org.springframework.web.bind.annotation.*;\n"
                f"@RestController\n@RequestMapping(\"/pub\")\npublic class Pub{i}Controller {{\n"
                f"  @PostMapping(\"/item{i}\") public Boolean item{i}() {{ return true; }}\n"
                f"}}\n"
            )
        for i in range(405):
            be_init_files[f"src/main/java/demo/pad/Pad{i}Helper.java"] = (
                f"package demo.pad;\npublic class Pad{i}Helper {{ public int v() {{ return {i}; }} }}\n"
            )

        def _commit_at(repo: Path, files: dict[str, str], msg: str, iso_ts: str) -> None:
            for rel, content in files.items():
                _w(repo / rel, content)
            env = dict(os.environ, GIT_AUTHOR_DATE=iso_ts, GIT_COMMITTER_DATE=iso_ts)
            subprocess.run(["git", "-c", "core.autocrlf=false", "-C", str(repo), "add", "--", *files.keys()], check=True, env=env)
            subprocess.run(["git", "-c", "core.autocrlf=false", "-C", str(repo), "commit", "-q", "-m", msg], check=True, env=env)

        _git_init_commit(be, be_init_files, msg="chore: init backend")
        _git_init_commit(web, {
            "package.json": '{"name": "acme-web"}\n',
            "src/views/dispatch/OrderDispatchPage.vue": "<template><div>order v1</div></template>\n",
            "src/views/dispatch/ReviewQuotaPage.vue": "<template><div>review v1</div></template>\n",
            "src/views/export/BillingSettlementView.vue": "<template><div>billing v1</div></template>\n",
            "src/views/export/AuditRetentionView.vue": "<template><div>audit v1</div></template>\n",
        }, msg="chore: init web")

        # Two historical dispatch omission pairs + two historical export omission pairs
        _commit_at(be, {"src/main/java/demo/dispatch/OrderDispatchHandler.java": "package demo.dispatch;\npublic class OrderDispatchHandler {\n  public String step() { return \"order-v2\"; }\n}\n"}, "feat: update order dispatch", "2026-12-01T10:00:00Z")
        _commit_at(web, {"src/views/dispatch/OrderDispatchPage.vue": "<template><div>order v2</div></template>\n"}, "fix: sync order dispatch page", "2026-12-01T10:30:00Z")

        _commit_at(be, {"src/main/java/demo/dispatch/ReviewQuotaHandler.java": "package demo.dispatch;\npublic class ReviewQuotaHandler {\n  public String step() { return \"review-v2\"; }\n}\n"}, "feat: update review quota", "2026-12-02T10:00:00Z")
        _commit_at(web, {"src/views/dispatch/ReviewQuotaPage.vue": "<template><div>review v2</div></template>\n"}, "fix: sync review quota page", "2026-12-02T10:30:00Z")

        _commit_at(be, {"src/main/java/demo/export/BillingSettlementJob.java": "package demo.export;\npublic class BillingSettlementJob {\n  public String runExport() { return \"billing-v2\"; }\n}\n"}, "feat: update billing settlement job", "2026-12-03T10:00:00Z")
        _commit_at(web, {"src/views/export/BillingSettlementView.vue": "<template><div>billing v2</div></template>\n"}, "fix: sync billing settlement view", "2026-12-03T10:30:00Z")

        _commit_at(be, {"src/main/java/demo/export/AuditRetentionJob.java": "package demo.export;\npublic class AuditRetentionJob {\n  public String runExport() { return \"audit-v2\"; }\n}\n"}, "feat: update audit retention job", "2026-12-04T10:00:00Z")
        _commit_at(web, {"src/views/export/AuditRetentionView.vue": "<template><div>audit v2</div></template>\n"}, "fix: sync audit retention view", "2026-12-04T10:30:00Z")

        for k in range(12):
            _commit_at(
                be,
                {f"src/main/java/demo/pad/Pad{k}Helper.java": f"package demo.pad;\npublic class Pad{k}Helper {{ public int v() {{ return {k + 100}; }} }}\n"},
                f"feat: adjust pad {k}",
                f"2026-12-05T{10 + k // 2:02d}:{(k % 2) * 30:02d}:00Z",
            )

        def _run_cli_json(argv: list[str], *, expect_rc: int = 0) -> dict[str, object]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(argv)
            self.assertEqual(rc, expect_rc, f"CLI {argv} returned {rc}: {buf.getvalue()}")
            return json.loads(buf.getvalue())

        # 3. Verify root-only invariant on `eval --learn-rules` when no `--peer` is passed
        eval_root_only = _run_cli_json(["eval", "--root", str(be), "--learn-rules"])
        self.assertEqual(eval_root_only["ruleSynthesis"]["minedPairsCount"], 0, eval_root_only["ruleSynthesis"])
        self.assertEqual(eval_root_only["ruleSynthesis"]["acceptedRules"], [], eval_root_only["ruleSynthesis"])
        self.assertFalse((be / ".cotouch/learned-rules.json").exists())

        # 4. `cotouch eval --peer <web> --learn-rules --apply-rules` writes `<root>/.cotouch/learned-rules.json`
        eval_res = _run_cli_json(["eval", "--root", str(be), "--peer", str(web), "--learn-rules", "--apply-rules"])
        synth = eval_res["ruleSynthesis"]
        self.assertTrue(synth["applied"], synth)
        rules_file = be / ".cotouch/learned-rules.json"
        self.assertTrue(rules_file.is_file())
        saved_rules_doc = json.loads(rules_file.read_text(encoding="utf-8"))
        saved_rules = saved_rules_doc["rules"]
        self.assertEqual(len(saved_rules), 2, saved_rules)
        wf_rule = next(r for r in saved_rules if "Handler" in r["trigger"]["pathGlob"])
        exp_rule = next(r for r in saved_rules if "Job" in r["trigger"]["pathGlob"])
        self.assertTrue(wf_rule["target"]["pathGlob"].startswith("web:"), wf_rule)
        self.assertTrue(exp_rule["target"]["pathGlob"].startswith("web:"), exp_rule)

        # 5. Warm SQLite cache (>400 nodes) and verify `brief` on `localSubgraph` surfaces `learnedRulesMatched` & MCP `outputSchema`
        prof_w = load_profile(be, be / "docs/cotouch", [str(web)], required=False)
        sib_w = siblings(be, prof_w)
        inv_w = scan(be, prof_w, sib_w, use_cache=True, persist_cache=True)
        self.assertGreater(len(inv_w["entityNodes"]), 400)
        cg_local = _get_code_graph(
            be,
            be / "docs/cotouch",
            prof_w,
            sib_w,
            target_hints=["src/main/java/demo/dispatch/OrderDispatchHandler.java"],
        )
        self.assertTrue(cg_local.get("localSubgraph"), "Expected >400-node warm SQLite localSubgraph cache")

        brief_res = _run_cli_json([
            "brief", "--root", str(be), "--peer", str(web), "--format", "json",
            "src/main/java/demo/dispatch/OrderDispatchHandler.java",
        ])
        self.assertTrue(
            any(m["ruleId"] == wf_rule["id"] and m["missingFile"] == "web:views/dispatch/OrderDispatchPage.vue" for m in brief_res.get("learnedRulesMatched") or ()),
            brief_res.get("learnedRulesMatched"),
        )
        all_tps = (brief_res.get("mustCheckTouchpoints") or []) + (brief_res.get("extendedTouchpoints") or [])
        learned_tps = [tp for tp in all_tps if tp.get("file") == "web:views/dispatch/OrderDispatchPage.vue"]
        self.assertEqual(len(learned_tps), 1, all_tps)
        self.assertEqual(learned_tps[0]["via"], "LEARNED_COCHANGE_RULE")

        list_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tool_by_name = {t["name"]: t for t in list_resp["result"]["tools"]}

        def _assert_mcp_schema(tool_name: str, payload: dict[str, object]) -> None:
            schema = tool_by_name[tool_name]["outputSchema"]
            props = schema["properties"]
            type_map = {"boolean": bool, "integer": int, "string": str, "array": list, "object": dict}
            for req_key in schema["required"]:
                self.assertIn(req_key, payload, f"{tool_name} missing required key {req_key}")
                exp_t = props[req_key].get("type")
                if exp_t in type_map:
                    if exp_t == "integer":
                        self.assertTrue(isinstance(payload[req_key], int) and not isinstance(payload[req_key], bool))
                    else:
                        self.assertIsInstance(payload[req_key], type_map[exp_t])
            json.dumps(payload, ensure_ascii=False)

        mcp_brief = handle_mcp_request(
            {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {
                    "name": "cotouch_brief",
                    "arguments": {
                        "root": str(be),
                        "peers": [str(web)],
                        "targets": ["src/main/java/demo/dispatch/OrderDispatchHandler.java"],
                    },
                },
            }
        )["result"]
        self.assertIs(mcp_brief["isError"], False)
        _assert_mcp_schema("cotouch_brief", mcp_brief["structuredContent"])
        self.assertTrue(
            any(m["ruleId"] == wf_rule["id"] for m in mcp_brief["structuredContent"]["learnedRulesMatched"]),
            mcp_brief["structuredContent"]["learnedRulesMatched"],
        )

        # 6. `check-diff` fires LEARNED_COCHANGE_RULE (MEDIUM) and WL_TOPOLOGICAL_DEVIATION (MEDIUM, never blocking --strict)
        ctrl_path = be / "src/main/java/demo/order/controller/OrderController.java"
        ctrl_orig = ctrl_path.read_text(encoding="utf-8")
        ctrl_path.write_text(
            ctrl_orig.replace(
                "public Boolean archive() { return true; }\n}\n",
                "public Boolean archive() { return true; }\n\n  @PostMapping(\"/forceClose\")\n  public Boolean forceClose() { return true; }\n}\n",
            ),
            encoding="utf-8",
        )
        wf_path = be / "src/main/java/demo/dispatch/OrderDispatchHandler.java"
        wf_orig = wf_path.read_text(encoding="utf-8")
        wf_path.write_text(
            wf_orig.replace("\"order-v2\"", "\"order-v3\""),
            encoding="utf-8",
        )

        cd_res = _run_cli_json(["check-diff", "--root", str(be), "--peer", str(web), "--format", "json", "--strict"], expect_rc=0)
        self.assertTrue(cd_res["ok"])
        self.assertEqual(cd_res["highCount"], 0)
        lrn_hits = [f for f in cd_res["findings"] if f["code"] == "LEARNED_COCHANGE_RULE"]
        wl_hits = [f for f in cd_res["findings"] if f["code"] == "WL_TOPOLOGICAL_DEVIATION"]
        self.assertEqual(len(lrn_hits), 1, cd_res["findings"])
        self.assertEqual(lrn_hits[0]["severity"], "MEDIUM")
        self.assertEqual(lrn_hits[0]["missingFile"], "web:views/dispatch/OrderDispatchPage.vue")
        self.assertEqual(len(wl_hits), 1, cd_res["findings"])
        self.assertEqual(wl_hits[0]["severity"], "MEDIUM")
        self.assertEqual(wl_hits[0]["missingFeature"], "ADVISES:AuditAspect")

        mcp_cd_active = handle_mcp_request(
            {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "cotouch_check_diff", "arguments": {"root": str(be), "peers": [str(web)]}},
            }
        )["result"]
        self.assertIs(mcp_cd_active["isError"], False)
        _assert_mcp_schema("cotouch_check_diff", mcp_cd_active["structuredContent"])

        # Restore OrderController so subsequent check-diff only tests the learned rule dampening & clean==True invariant
        ctrl_path.write_text(ctrl_orig, encoding="utf-8")

        # 7. Dampen `wf_rule` via `cotouch flag --kind false-positive` + 3 ignored commit advances -> blindSpots & clean == True
        _run_cli_json([
            "flag", "--root", str(be), "--kind", "false-positive",
            "--target", wf_rule["id"], "--note", "workflow service refactor does not need vue change",
        ])
        for adv_idx in range(3):
            _commit_at(
                be,
                {f"src/main/java/demo/pad/Pad{20 + adv_idx}Helper.java": f"package demo.pad;\npublic class Pad{20 + adv_idx}Helper {{ public int v() {{ return {adv_idx + 99}; }} }}\n"},
                f"chore: advance commit {adv_idx}",
                f"2026-12-06T1{adv_idx}:00:00Z",
            )
            _run_cli_json(["check-diff", "--root", str(be), "--peer", str(web), "--format", "json"])

        cd_dampened = _run_cli_json(["check-diff", "--root", str(be), "--peer", str(web), "--format", "json", "--strict"], expect_rc=0)
        self.assertTrue(cd_dampened["ok"])
        self.assertTrue(cd_dampened["clean"], cd_dampened)
        self.assertEqual(cd_dampened["findings"], [])
        self.assertTrue(
            any(b.get("ruleId") == wf_rule["id"] for b in cd_dampened.get("blindSpots") or ()),
            cd_dampened.get("blindSpots"),
        )

        mcp_cd_dampened = handle_mcp_request(
            {
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "cotouch_check_diff", "arguments": {"root": str(be), "peers": [str(web)]}},
            }
        )["result"]
        self.assertIs(mcp_cd_dampened["isError"], False)
        _assert_mcp_schema("cotouch_check_diff", mcp_cd_dampened["structuredContent"])
        self.assertTrue(mcp_cd_dampened["structuredContent"]["clean"])
        self.assertTrue(mcp_cd_dampened["structuredContent"].get("blindSpots"))

        # 8. `prune` root-only vs `--peer <web>`, `learnedRuleHealth`, and `--prune-learned-rules`
        prune_root_only = _run_cli_json(["prune", "--root", str(be), "--format", "json"])
        # Without --peer, `web:*` files are outside root-only scope so they cannot be verified as live peer targets
        self.assertEqual(prune_root_only["learnedRuleHealth"]["activeCount"], 0)
        self.assertEqual(prune_root_only["learnedRuleHealth"]["deadGlobCount"], 2)

        prune_peer = _run_cli_json(["prune", "--root", str(be), "--peer", str(web), "--format", "json"])
        health = prune_peer["learnedRuleHealth"]
        self.assertEqual(health["total"], 2, health)
        self.assertEqual(health["activeCount"], 1, health)
        self.assertEqual(health["dampenedCount"], 1, health)
        self.assertEqual(health["deadGlobCount"], 0, health)
        self.assertEqual(health["active"][0]["id"], exp_rule["id"], health)
        self.assertEqual(health["dampened"][0]["id"], wf_rule["id"], health)

        prune_clean = _run_cli_json(["prune", "--root", str(be), "--peer", str(web), "--prune-learned-rules", "--format", "json"])
        self.assertTrue(prune_clean["learnedRuleHealth"]["pruned"])
        self.assertEqual(prune_clean["learnedRuleHealth"]["prunedCount"], 1)
        remaining_rules = json.loads(rules_file.read_text(encoding="utf-8"))["rules"]
        self.assertEqual([r["id"] for r in remaining_rules], [exp_rule["id"]])

    def test_v312_real_repo_hardening_long_swagger_aop_and_field_noncontextual_deserializer(self) -> None:
        from cotouch.audit import run_shape_check
        from cotouch.scan import build_code_graph_payload

        ws = Path(self._tmp.name) / "ws_field_harden"
        _w(ws / "pom.xml", "<project><artifactId>field-harden</artifactId></project>\n")
        _w(ws / "src/main/java/demo/aspect/WriteGuard.java", "package demo.aspect;\npublic @interface WriteGuard {}\n")
        _w(ws / "src/main/java/demo/aspect/WriteGuardAspect.java", (
            "package demo.aspect;\n"
            "import org.aspectj.lang.annotation.Aspect;\n"
            "import org.aspectj.lang.annotation.Before;\n"
            "@Aspect\n"
            "public class WriteGuardAspect {\n"
            "  @Before(\"@annotation(demo.aspect.WriteGuard)\")\n"
            "  public void check() {}\n"
            "}\n"
        ))
        long_desc = "Detailed governance specification clause. " * 25  # >1000 chars (>600-char legacy cutoff)
        _w(ws / "src/main/java/demo/web/OutcomeController.java", (
            "package demo.web;\n"
            "import demo.aspect.WriteGuard;\n"
            "import demo.vo.OutcomeSaveReqVO;\n"
            "import io.swagger.v3.oas.annotations.Operation;\n"
            "import org.springframework.web.bind.annotation.*;\n"
            "@RestController\n@RequestMapping(\"/outcomes\")\n"
            "public class OutcomeController {\n"
            "  @PostMapping(\"/bind-approval-file\")\n"
            "  @WriteGuard\n"
            f"  @Operation(summary = \"Bind file\", description = \"{long_desc}\")\n"
            "  public Boolean bindApprovalFile(@RequestBody OutcomeSaveReqVO req) { return true; }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/demo/json/EpochLocalDateTimeDeserializer.java", (
            "package demo.json;\n"
            "import com.fasterxml.jackson.databind.JsonDeserializer;\n"
            "import java.time.LocalDateTime;\n"
            "public class EpochLocalDateTimeDeserializer extends JsonDeserializer<LocalDateTime> {}\n"
        ))
        _w(ws / "src/main/java/demo/json/JsonConfigA.java", (
            "package demo.json;\n"
            "import java.time.LocalDateTime;\n"
            "public class JsonConfigA {\n"
            "  public void init(com.fasterxml.jackson.databind.module.SimpleModule m) {\n"
            "    m.addDeserializer(LocalDateTime.class, new EpochLocalDateTimeDeserializer());\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/demo/json/JsonConfigB.java", (
            "package demo.json;\n"
            "import java.time.LocalDateTime;\n"
            "public class JsonConfigB {\n"
            "  public void init(com.fasterxml.jackson.databind.module.SimpleModule m) {\n"
            "    m.addDeserializer(LocalDateTime.class, new EpochLocalDateTimeDeserializer());\n"
            "  }\n"
            "}\n"
        ))
        _w(ws / "src/main/java/demo/vo/OutcomeSaveReqVO.java", (
            "package demo.vo;\n"
            "import com.fasterxml.jackson.annotation.JsonFormat;\n"
            "import com.fasterxml.jackson.databind.annotation.JsonDeserialize;\n"
            "import demo.json.EpochLocalDateTimeDeserializer;\n"
            "import java.time.LocalDateTime;\n"
            "public class OutcomeSaveReqVO {\n"
            "  @JsonFormat(pattern = \"yyyy-MM-dd HH:mm:ss\")\n"
            "  @JsonDeserialize(using = EpochLocalDateTimeDeserializer.class)\n"
            "  private LocalDateTime instructTime;\n"
            "}\n"
        ))
        prof = load_profile(ws, ws / "docs/cotouch", required=False)
        inv = scan(ws, prof, {}, use_cache=False)
        cg = build_code_graph_payload(inv)

        # 1. >1000-char @Operation must NOT drop method-level ADVISES binding
        adv_edges = [
            e for e in cg["edges"]
            if e.get("relation") == "ADVISES" and "OutcomeController" in e.get("target", "")
        ]
        self.assertEqual(len(adv_edges), 1, cg["edges"])
        self.assertIn("bindApprovalFile", adv_edges[0]["advisedPoints"][0]["methods"])

        # 2. @JsonFormat + @JsonDeserialize(using = NonContextual.class) must be caught AND consolidated to 1 finding
        sc = run_shape_check(inv, root=ws, prof=prof, sib={})
        j_hits = [g for g in sc["staticGuardFindings"] if g["code"] == "JACKSON_FORMAT_DESERIALIZER_CONFLICT"]
        self.assertEqual(len(j_hits), 1, j_hits)
        self.assertEqual(j_hits[0]["affectedCount"], 1)
        self.assertEqual(j_hits[0]["affectedFields"][0]["field"], "instructTime")
        self.assertEqual(len(j_hits[0]["allRegistrations"]), 2)

    def test_v313_closed_loop_lifecycle_parity_guards_and_wl_enum_dedup(self) -> None:
        from cotouch.agent_hooks import install_hooks, uninstall_hooks
        from cotouch.audit import run_shape_check
        from cotouch.check_diff import run_check_diff
        from cotouch.evolve import learned_rules_path
        from cotouch.scan import build_code_graph_payload

        # 1. Permanent class-of-bug AST/source guards across production-file filters & isomorphic CEGIS replay
        engine_pkg = Path(__file__).resolve().parent.parent / "engine/cotouch"
        for mod_name in ("evolve.py", "adaptive.py", "evo.py", "guards.py", "check_diff.py", "eval.py", "agent_hooks.py"):
            mod_txt = (engine_pkg / mod_name).read_text(encoding="utf-8")
            self.assertIn("is_test_source", mod_txt, f"{mod_name} must exclude co-located test files symmetrically")
        evolve_txt = (engine_pkg / "evolve.py").read_text(encoding="utf-8")
        self.assertNotIn(
            "any(dst in c_synced for dst in preds)",
            evolve_txt,
            "evolve.py must enforce universal missing_preds isomorphism between CEGIS replay and runtime evaluation",
        )

        # 2. End-to-end auto-evolution lifecycle: `setup` warm-up -> `.cotouch/learned-rules.json` + background `scan --quiet` -> SQLite
        ws = Path(self._tmp.name) / "ws_closed_loop"
        be = ws / "be"
        be.mkdir(parents=True)
        git(be, "init", "-q")
        _w(be / "pom.xml", "<project><artifactId>closed-loop</artifactId></project>\n")
        _w(be / "src/main/java/demo/FeeRule.java", "package demo;\npublic class FeeRule {}\n")
        _w(be / "src/main/java/demo/FeeEffectService.java", "package demo;\npublic class FeeEffectService { FeeRule r; }\n")
        _w(be / "src/main/java/demo/RouteRule.java", "package demo;\npublic class RouteRule {}\n")
        _w(be / "src/main/java/demo/RouteProjectionService.java", "package demo;\npublic class RouteProjectionService { RouteRule r; }\n")
        _w(be / "src/main/java/demo/NoiseService.java", "package demo;\npublic class NoiseService {}\n")
        git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
        git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init repo")

        for k in range(2):
            _w(be / "src/main/java/demo/FeeRule.java", f"package demo;\npublic class FeeRule {{ int v = {k}; }}\n")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", f"feat: update fee rule {k}")
            _w(be / "src/main/java/demo/FeeEffectService.java", f"package demo;\npublic class FeeEffectService {{ FeeRule r; int v = {k}; }}\n")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", f"fix: sync FeeEffectService {k}")

        for idx in range(20):
            _w(be / "src/main/java/demo/NoiseService.java", f"package demo;\npublic class NoiseService {{ int n = {idx}; }}\n")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", f"chore: noise {idx}")

        setup_res = install_hooks(be, target="claude", warmup=True)
        self.assertTrue(setup_res["ok"])
        self.assertGreaterEqual(setup_res["warmup"]["learnedRulesCount"], 1, setup_res["warmup"])
        self.assertTrue(learned_rules_path(be).is_file())
        self.assertIn("Auto-learned rules:", setup_res["receipt"])
        uninstall_hooks(be)
        initial_json_count = len(json.loads(learned_rules_path(be).read_text(encoding="utf-8"))["rules"])

        # Simulate 2 new follow-up fix omissions on RouteRule -> RouteProjectionService, then run background `scan --quiet`
        for k in range(2):
            _w(be / "src/main/java/demo/RouteRule.java", f"package demo;\npublic class RouteRule {{ int r = {k}; }}\n")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", f"feat: route rule {k}")
            _w(be / "src/main/java/demo/RouteProjectionService.java", f"package demo;\npublic class RouteProjectionService {{ RouteRule r; int v = {k}; }}\n")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
            git(be, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", f"fix: sync RouteProjectionService {k}")

        rc_bg = cli.main(["scan", "--root", str(be), "--quiet"])
        self.assertEqual(rc_bg, 0)
        # Background post-commit scan MUST NOT modify working-tree .cotouch/learned-rules.json right after git commit
        self.assertEqual(
            len(json.loads(learned_rules_path(be).read_text(encoding="utf-8"))["rules"]),
            initial_json_count,
        )

        # Editing RouteRule.java alone immediately fires LEARNED_COCHANGE_RULE from SQLite auto-learned store!
        _w(be / "src/main/java/demo/RouteRule.java", "package demo;\npublic class RouteRule { int r = 99; }\n")
        prof = load_profile(be, be / "docs/cotouch", required=False)
        cg_now = build_code_graph_payload(scan(be, prof, {}, use_cache=False))
        cd_res = run_check_diff(be, prof, be / "docs/cotouch", cg_now)
        self.assertTrue(
            any(
                f["code"] == "LEARNED_COCHANGE_RULE" and "RouteProjectionService.java" in f["missingFile"]
                for f in cd_res["findings"]
            ),
            cd_res["findings"],
        )

        # Subsequent persist_json=True checkpoint (as run by setup / sync --advance-watermark) materializes new SQLite rules into existing JSON!
        from cotouch.evolve import auto_evolve_rules
        mat_res = auto_evolve_rules(be, cg_now, persist_json=True)
        self.assertTrue(mat_res["persistedJson"], mat_res)
        self.assertGreater(
            len(json.loads(learned_rules_path(be).read_text(encoding="utf-8"))["rules"]),
            initial_json_count,
        )

        # 3. Verify ENUM_FRONTEND_DISPATCH_GAP suppresses duplicate 1-WL ENUM_CONST finding on same (file, enum)
        ws_dedup = Path(self._tmp.name) / "ws_enum_dedup"
        be_d = ws_dedup / "be"
        web_d = ws_dedup / "web"
        _w(be_d / "pom.xml", "<project><artifactId>enum-dedup</artifactId></project>\n")
        _w(be_d / "src/main/java/demo/StageKindEnum.java", (
            "package demo;\n"
            "public enum StageKindEnum { STAGE_INIT, STAGE_APPLY, STAGE_MID, STAGE_FINAL, STAGE_ARCHIVE; }\n"
        ))
        _w(web_d / "package.json", '{"name":"web-d"}\n')
        for i in range(5):
            _w(web_d / f"src/views/FullMap{i}.ts", (
                "export const MAP: Record<string, string> = {\n"
                "  STAGE_INIT: 'a', STAGE_APPLY: 'b', STAGE_MID: 'c', STAGE_FINAL: 'd', STAGE_ARCHIVE: 'e',\n"
                "}\n"
            ))
        _w(web_d / "src/views/GapMap.ts", (
            "export const GAP_MAP: Record<string, string> = {\n"
            "  STAGE_INIT: 'a', STAGE_APPLY: 'b', STAGE_MID: 'c', STAGE_FINAL: 'd',\n"
            "}\n"
        ))
        for j in range(15):
            _w(web_d / f"src/views/Other{j}.ts", f"export const v{j} = {j}\n")
        _w(be_d / "docs/cotouch/_meta/project-profile.json", json.dumps({
            "schemaVersion": 2,
            "projectName": "enum-dedup",
            "graphDir": "docs/cotouch",
            "siblingRepos": {"web": {"path": "../web", "readOnly": True, "srcBase": "src"}},
        }))
        prof_d = load_profile(be_d, be_d / "docs/cotouch", required=True)
        sib_d = siblings(be_d, prof_d)
        inv_d = scan(be_d, prof_d, sib_d, use_cache=False)
        sc_d = run_shape_check(inv_d, root=be_d, prof=prof_d, sib=sib_d)
        gap_findings = [
            g for g in sc_d["staticGuardFindings"]
            if g.get("file") == "web:views/GapMap.ts"
        ]
        self.assertTrue(any(g["code"] == "ENUM_FRONTEND_DISPATCH_GAP" for g in gap_findings), gap_findings)
        self.assertFalse(any(g["code"] == "WL_TOPOLOGICAL_DEVIATION" for g in gap_findings), gap_findings)


if __name__ == "__main__":
    unittest.main(verbosity=1)





