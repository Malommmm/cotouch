from __future__ import annotations

import ast
import collections
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
COTOUCH_PKG_DIR = ENGINE_DIR / "cotouch"

if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from cotouch import cli  # noqa: E402
from cotouch.adaptive import detect_wl_topological_deviations, learn_repo_edge_weights  # noqa: E402
from cotouch.audit import run_shape_check  # noqa: E402
from cotouch.check_diff import run_check_diff  # noqa: E402
from cotouch.evolve import (  # noqa: E402
    auto_evolve_rules,
    evaluate_learned_rules,
    load_learned_rules,
    reconcile_rule_telemetry,
    save_learned_rules,
    synthesize_and_verify_rules,
)
from cotouch.guards import _endpoint_version_guards  # noqa: E402
from cotouch.profile import load_profile  # noqa: E402
from cotouch.query import build_traversal_index, rank_coupled_files  # noqa: E402
from cotouch.scan import build_code_graph_payload, scan  # noqa: E402
from cotouch.store import (  # noqa: E402
    load_evo_mined_commits,
    load_evo_mining_cursor,
    open_store,
    sqlite_db_path,
)


def _w(fp: Path, text: str) -> None:
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(text, encoding="utf-8", newline="\n")


def _git(repo: Path, *args: str, stdin_bytes: bytes | None = None) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin_bytes,
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
        raise AssertionError(f"git {' '.join(args)} failed ({proc.returncode}): {err}")
    return (proc.stdout or b"").decode("utf-8", errors="replace").strip()


def _init_git(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "qa@example.com")
    _git(repo, "config", "user.name", "qa")


def _git_commit_all(repo: Path, msg: str, ts_epoch: int = 1730000000) -> str:
    _git(repo, "add", "-A")
    env = dict(os.environ, GIT_AUTHOR_DATE=f"{ts_epoch} +0000", GIT_COMMITTER_DATE=f"{ts_epoch} +0000")
    proc = subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", msg, "--allow-empty"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git commit failed: {proc.stderr}")
    return _git(repo, "rev-parse", "HEAD")


def _fast_import_commits(repo: Path, specs: list[tuple[str, int, dict[str, str]]]) -> None:
    """Create hundreds of real git commits on refs/heads/main in <0.5s via git fast-import."""
    buf: list[bytes] = []
    mark = 0
    for idx, (msg, ts_epoch, files) in enumerate(specs, start=1):
        mark += 1
        msg_b = msg.encode("utf-8")
        buf.append(f"commit refs/heads/main\nmark :{mark}\n".encode("utf-8"))
        buf.append(f"committer qa <qa@example.com> {ts_epoch} +0000\n".encode("utf-8"))
        buf.append(f"data {len(msg_b)}\n".encode("utf-8") + msg_b + b"\n")
        if idx > 1:
            buf.append(f"from :{mark - 1}\n".encode("utf-8"))
        for rel, content in files.items():
            cb = content.encode("utf-8")
            buf.append(f"M 100644 inline {rel}\ndata {len(cb)}\n".encode("utf-8") + cb + b"\n")
    _git(repo, "fast-import", "--quiet", stdin_bytes=b"".join(buf))
    _git(repo, "checkout", "-q", "-f", "main")


def _tarjan_scc(nodes: set[str], adj: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = index
        lowlink[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(adj.get(v, ())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(comp)

    for n in sorted(nodes):
        if n not in indices:
            strongconnect(n)
    return sccs


class P1DecouplingAndVendorTests(unittest.TestCase):
    def test_ast_import_graph_strict_dag_and_frozen_files_untouched(self) -> None:
        py_files = sorted(COTOUCH_PKG_DIR.glob("*.py"))
        mod_names = {p.stem for p in py_files}
        adj: dict[str, set[str]] = {m: set() for m in mod_names}

        for pyf in py_files:
            src_mod = pyf.stem
            tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if node.level == 1:
                        if node.module:
                            tgt = node.module.split(".", 1)[0]
                            if tgt in mod_names:
                                adj[src_mod].add(tgt)
                        else:
                            for alias in node.names:
                                tgt = alias.name.split(".", 1)[0]
                                if tgt in mod_names:
                                    adj[src_mod].add(tgt)
                    elif node.level == 0 and node.module and node.module.startswith("cotouch."):
                        tgt = node.module.split(".", 2)[1]
                        if tgt in mod_names:
                            adj[src_mod].add(tgt)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("cotouch."):
                            tgt = alias.name.split(".", 2)[1]
                            if tgt in mod_names:
                                adj[src_mod].add(tgt)

        for m, deps in adj.items():
            self.assertNotIn(m, deps, f"Self-import detected in {m}.py")
        sccs = [sorted(c) for c in _tarjan_scc(mod_names, adj) if len(c) > 1]
        self.assertEqual(sccs, [], f"Cyclic import SCCs found in engine/cotouch: {sccs}")
        self.assertNotIn("watermark", adj.get("guards", set()))
        self.assertNotIn("audit_core", adj.get("guards", set()))

        diff_frozen = _git(REPO_ROOT, "diff", "--", "engine/cotouch/watermark.py", "gates/fingerprint_vectors.json")
        self.assertEqual(diff_frozen, "", "Frozen Fingerprint Spec v1 files must remain untouched")

    def test_cmd_vendor_bootstrap_from_external_cwd_and_absent_bundled_skills(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "vendored"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["vendor", "--dest", str(dest)])
            self.assertEqual(rc, 0)
            manifest = json.loads((dest / "VENDORED.json").read_text(encoding="utf-8"))
            self.assertIn("cotouch/runtime.py", manifest["files"])
            self.assertIn("cotouch/contracts_jvm.py", manifest["files"])
            self.assertIn("cotouch/check_diff_rules.py", manifest["files"])
            self.assertFalse((dest / "cotouch" / "bundled_skills").exists())

            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            env["PYTHONPATH"] = str(dest)

            ver_proc = subprocess.run(
                [sys.executable, "-m", "cotouch", "--version"],
                cwd=str(dest),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            import cotouch
            self.assertEqual(ver_proc.returncode, 0, ver_proc.stderr)
            self.assertIn(cotouch.__version__, ver_proc.stdout)

            demo_root = REPO_ROOT / "examples" / "demo-shop"
            v_proc = subprocess.run(
                [sys.executable, "-m", "cotouch", "verify", "--root", str(demo_root), "--strict-100"],
                cwd=str(dest),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(v_proc.returncode, 0, v_proc.stderr)
            self.assertTrue(json.loads(v_proc.stdout)["ok"])

            sk_proc = subprocess.run(
                [sys.executable, "-c", "import json; from cotouch.agent_hooks import _load_bundled_skills; print(json.dumps(_load_bundled_skills()))"],
                cwd=str(dest),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(sk_proc.returncode, 0, sk_proc.stderr)
            self.assertEqual(json.loads(sk_proc.stdout), {})

    def test_refactored_facade_reexport_parity(self) -> None:
        from cotouch import agent_hooks, audit, brief, check_diff, contracts, hygiene, lexical

        self.assertTrue(callable(contracts.is_orm_write_method))
        self.assertTrue(callable(contracts._extract_ts_obj_prop_expr))
        self.assertIsInstance(contracts._MP_SERVICE_WRITE_METHODS, (set, frozenset, tuple, list))
        self.assertIsInstance(contracts._JAVA_PRIMITIVE_TYPES, (set, frozenset, tuple, list))
        self.assertTrue(callable(check_diff.collect_diff_deltas))
        self.assertTrue(callable(check_diff.run_check_diff))
        self.assertTrue(callable(lexical.run_locate))
        self.assertTrue(callable(lexical.run_search))
        self.assertTrue(callable(audit.collect_method_downstream))
        self.assertTrue(callable(brief.find_affected_tests))
        self.assertTrue(callable(hygiene.load_flags))
        self.assertTrue(callable(cli._build_runtime_context))
        self.assertTrue(callable(agent_hooks.record_session_query))


class P2IncrementalMiningTests(unittest.TestCase):
    def test_sqlite_v3_to_v4_inplace_migration_preserves_existing_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            _init_git(root)
            dbp = sqlite_db_path(root)
            dbp.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(dbp))
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                        CREATE TABLE scan_slots (profile_digest TEXT PRIMARY KEY, meta_json TEXT NOT NULL, inv_json TEXT NOT NULL, updated_at_ns INTEGER NOT NULL);
                        CREATE TABLE adaptive_weights (head_sha TEXT PRIMARY KEY, payload_json TEXT NOT NULL, updated_at_ns INTEGER NOT NULL);
                        CREATE TABLE rule_telemetry (
                            rule_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL, updated_at_ns INTEGER NOT NULL
                        );
                        CREATE TABLE rule_observations (
                            id INTEGER PRIMARY KEY AUTOINCREMENT, base_sha TEXT NOT NULL,
                            rule_id TEXT NOT NULL, missing_file TEXT NOT NULL, created_at_ns INTEGER NOT NULL
                        );
                        INSERT INTO meta(key, value) VALUES ('schema_version', '3');
                        INSERT INTO scan_slots(profile_digest, meta_json, inv_json, updated_at_ns) VALUES ('dig1', '{"ok":1}', '{}', 100);
                        INSERT INTO adaptive_weights(head_sha, payload_json, updated_at_ns) VALUES ('head1', '{"w":1.5}', 100);
                        INSERT INTO rule_telemetry(rule_id, payload_json, updated_at_ns) VALUES ('EVO-KEEP-1', '{"alpha":4.5,"beta":1.2,"adoptedCount":4}', 100);
                        INSERT INTO rule_observations(base_sha, rule_id, missing_file, created_at_ns) VALUES ('abc', 'EVO-KEEP-1', 'a.java', 100);
                        """
                    )
            finally:
                conn.close()

            migrated = open_store(root, create=True)
            self.assertIsNotNone(migrated)
            try:
                ver = migrated.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
                self.assertEqual(ver, "4")
                tables = {r[0] for r in migrated.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                self.assertIn("evo_mining_cursors", tables)
                self.assertIn("evo_mined_commits", tables)
                rt = json.loads(migrated.execute("SELECT payload_json FROM rule_telemetry WHERE rule_id='EVO-KEEP-1'").fetchone()[0])
                self.assertEqual((rt["alpha"], rt["beta"], rt["adoptedCount"]), (4.5, 1.2, 4))
                aw = migrated.execute("SELECT payload_json FROM adaptive_weights WHERE head_sha='head1'").fetchone()[0]
                self.assertEqual(aw, '{"w":1.5}')
                ss = migrated.execute("SELECT meta_json FROM scan_slots WHERE profile_digest='dig1'").fetchone()[0]
                self.assertEqual(ss, '{"ok":1}')
            finally:
                migrated.close()

    def test_cold_start_deep_baseline_incremental_advance_and_no_new_fix_revalidation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "deep_repo"
            _init_git(root)
            svc_rel = "src/main/java/acme/order/service/OrderService.java"
            xml_rel = "src/main/resources/mapper/OrderMapper.xml"
            misc_rel = "src/main/java/acme/misc/Note0.java"

            svc_code = "package acme.order.service;\npublic class OrderService { void save() {} }\n"
            xml_code = "<mapper namespace=\"acme.order.mapper.OrderMapper\"><select id=\"q\">SELECT 1</select></mapper>\n"

            specs: list[tuple[str, int, dict[str, str]]] = []
            ts = 1720000000
            # Early high-value omission/fix pairs sitting >320 commits behind HEAD (commits 1..9)
            for k in range(3):
                ts += 60
                specs.append((f"feat: update service step {k}", ts, {svc_rel: svc_code + f"// v{k}\n"}))
                ts += 60
                specs.append((f"fix: sync mapper xml step {k}", ts, {svc_rel: svc_code + f"// vf{k}\n", xml_rel: xml_code + f"<!-- f{k} -->\n"}))
            # Push 330 unrelated commits so early fix pairs are beyond the legacy 300-commit fast window
            for idx in range(330):
                ts += 60
                specs.append((f"chore: update unrelated note {idx}", ts, {f"src/main/java/acme/misc/Note{idx % 5}.java": f"// {idx}\n"}))

            _fast_import_commits(root, specs)
            _w(root / "pom.xml", "<project><artifactId>deep</artifactId></project>\n")
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "deep", "monitoredPrefixes": ["src/"]}))
            prof = load_profile(root, root / "docs/cotouch", required=True)
            cg = build_code_graph_payload(scan(root, prof, {}))

            res1 = auto_evolve_rules(root, cg, persist_json=True)
            self.assertTrue(res1["evolved"], res1)
            self.assertGreaterEqual(res1["synthesizedCount"], 1)
            head1 = _git(root, "rev-parse", "HEAD")
            cur1 = load_evo_mining_cursor(root, "")
            self.assertIsNotNone(cur1)
            self.assertEqual(cur1["lastMinedSha"], head1)
            self.assertGreaterEqual(cur1["commitsMined"], 336)

            # Adding a non-fix commit must STILL advance last_mined_sha on no_new_fix_commits path
            ts += 60
            _w(root / misc_rel, "// extra non-fix\n")
            head2 = _git_commit_all(root, "chore: touch misc note", ts)
            res2 = auto_evolve_rules(root, cg, persist_json=True)
            self.assertFalse(res2["evolved"])
            self.assertEqual(res2["reason"], "no_new_fix_commits")
            self.assertTrue(res2.get("cursorAdvanced"))
            cur2 = load_evo_mining_cursor(root, "")
            self.assertEqual(cur2["lastMinedSha"], head2)

            # Repeatedly editing the learned rule's trigger file alone in non-fix commits
            # must trigger FP re-validation on the no_new_fix_commits path and prune noisy rules.
            trig_glob = load_learned_rules(root)[0]["trigger"]["pathGlob"]
            parent_sha = head2
            buf: list[bytes] = []
            for j in range(1, 51):
                ts += 60
                msg_b = f"chore: solo clean trigger edit {j}".encode("utf-8")
                cb = (xml_code + f"<!-- solo_{j} -->\n").encode("utf-8")
                buf.append(f"commit refs/heads/main\nmark :{j}\n".encode("utf-8"))
                buf.append(f"committer qa <qa@example.com> {ts} +0000\n".encode("utf-8"))
                buf.append(f"data {len(msg_b)}\n".encode("utf-8") + msg_b + b"\n")
                if j == 1:
                    buf.append(f"from {parent_sha}\n".encode("utf-8"))
                else:
                    buf.append(f"from :{j - 1}\n".encode("utf-8"))
                buf.append(f"M 100644 inline {trig_glob}\ndata {len(cb)}\n".encode("utf-8") + cb + b"\n")
            _git(root, "fast-import", "--quiet", stdin_bytes=b"".join(buf))
            _git(root, "checkout", "-q", "-f", "main")

            res3 = auto_evolve_rules(root, cg, persist_json=True)
            self.assertEqual(res3["reason"], "no_new_fix_commits")
            self.assertTrue(res3.get("cursorAdvanced"))
            self.assertGreaterEqual(res3.get("prunedCount", 0), 1)
            self.assertEqual(res3["activeCount"], 0)

    def test_seam_crossing_pair_and_rebase_amend_unshallow_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            origin = Path(td) / "origin"
            _init_git(origin)
            _w(origin / "pom.xml", "<project><artifactId>seam</artifactId></project>\n")
            _w(origin / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "seam", "monitoredPrefixes": ["src/"]}))
            a_java = origin / "src/main/java/acme/PayService.java"
            a_xml = origin / "src/main/resources/mapper/PayMapper.xml"
            _w(a_java, "package acme;\npublic class PayService {}\n")
            _w(a_xml, "<mapper namespace=\"acme.PayMapper\"></mapper>\n")
            _git_commit_all(origin, "chore: init", 1721000000)

            # Establish 2 clean->fix seam commits first so support >= 2 after seam #3
            _w(a_java, "package acme;\npublic class PayService { int a=1; }\n")
            _git_commit_all(origin, "feat: step 1 service", 1721000100)
            _w(a_java, "package acme;\npublic class PayService { int a=1; }\n")
            _w(a_xml, "<mapper namespace=\"acme.PayMapper\"><!-- 1 --></mapper>\n")
            _git_commit_all(origin, "fix: step 1 xml", 1721000200)

            # Pre-cursor clean commit editing PayService.java (becomes omission base across seam)
            _w(a_java, "package acme;\npublic class PayService { int a=2; }\n")
            _git_commit_all(origin, "feat: step 2 service", 1721000300)

            prof = load_profile(origin, origin / "docs/cotouch", required=True)
            cg = build_code_graph_payload(scan(origin, prof, {}))
            auto_evolve_rules(origin, cg, min_support=2)
            cur_pre = load_evo_mining_cursor(origin, "")
            self.assertIsNotNone(cur_pre)

            # Post-cursor fix commit completing the seam-crossing pair
            _w(a_java, "package acme;\npublic class PayService { int a=2; }\n")
            _w(a_xml, "<mapper namespace=\"acme.PayMapper\"><!-- 2 --></mapper>\n")
            _git_commit_all(origin, "fix: step 2 xml across cursor seam", 1721000400)
            res_seam = auto_evolve_rules(origin, cg, min_support=2)
            self.assertTrue(res_seam["evolved"])
            self.assertGreaterEqual(res_seam["activeCount"], 1)

            # Diverge history via `git commit --amend` -> cursor SHA becomes unreachable -> safe reset
            _w(a_xml, "<mapper namespace=\"acme.PayMapper\"><!-- amended --></mapper>\n")
            _git(origin, "add", "-A")
            _git(origin, "commit", "--amend", "-qm", "fix: amended post-cursor commit")
            amended_head = _git(origin, "rev-parse", "HEAD")
            res_amend = auto_evolve_rules(origin, cg, min_support=2)
            self.assertTrue(res_amend["evolved"])
            cur_after_amend = load_evo_mining_cursor(origin, "")
            self.assertEqual(cur_after_amend["lastMinedSha"], amended_head)
            commits_stored = load_evo_mined_commits(origin, "")
            self.assertEqual(commits_stored[-1]["sha"], amended_head)

            # Shallow clone -> mine shallow (`isShallow == True`) -> `git fetch --unshallow` -> full recovery
            shallow = Path(td) / "shallow_clone"
            origin_uri = origin.resolve().as_uri()
            proc_cl = subprocess.run(
                ["git", "clone", "--depth", "2", origin_uri, str(shallow)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc_cl.returncode, 0, proc_cl.stderr)
            cg_sh = build_code_graph_payload(scan(shallow, load_profile(shallow, shallow / "docs/cotouch", required=True), {}))
            auto_evolve_rules(shallow, cg_sh, min_support=2)
            cur_sh = load_evo_mining_cursor(shallow, "")
            self.assertTrue(cur_sh["isShallow"])
            self.assertEqual(cur_sh["commitsMined"], 2)

            _git(shallow, "fetch", "--unshallow", "-q")
            res_unsh = auto_evolve_rules(shallow, cg_sh, min_support=2)
            self.assertTrue(res_unsh["evolved"])
            cur_unsh = load_evo_mining_cursor(shallow, "")
            self.assertFalse(cur_unsh["isShallow"])
            self.assertGreaterEqual(cur_unsh["commitsMined"], 5)

    def test_multiprocess_cold_start_sqlite_init_race(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "mp_race"
            _init_git(root)
            _w(root / "pom.xml", "<project><artifactId>mp</artifactId></project>\n")
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "mp", "monitoredPrefixes": ["src/"]}))
            svc = root / "src/main/java/acme/RaceService.java"
            xml = root / "src/main/resources/mapper/RaceMapper.xml"
            _w(svc, "package acme;\npublic class RaceService { int v = 1; }\n")
            _w(xml, "<mapper namespace=\"acme.RaceMapper\"><!-- 1 --></mapper>\n")
            _git_commit_all(root, "feat: step 1", 1721500000)
            _w(svc, "package acme;\npublic class RaceService { int v = 2; }\n")
            _git_commit_all(root, "feat: step 2", 1721500100)
            _w(xml, "<mapper namespace=\"acme.RaceMapper\"><!-- 2 --></mapper>\n")
            head_sha = _git_commit_all(root, "fix: step 2 xml", 1721500200)

            self.assertFalse(sqlite_db_path(root).exists())
            worker_code = (
                "import json, sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from cotouch.evolve import auto_evolve_rules\n"
                "from cotouch.profile import load_profile\n"
                "from cotouch.scan import build_code_graph_payload, scan\n"
                "from cotouch.store import append_evo_mined_commits\n"
                "root = Path(sys.argv[2])\n"
                "wid = int(sys.argv[3])\n"
                "prof = load_profile(root, root / 'docs/cotouch', required=True)\n"
                "cg = build_code_graph_payload(scan(root, prof, {}))\n"
                "append_evo_mined_commits(root, '', sys.argv[4], [{'sha': sys.argv[4], 'ts': 1721500200, 'author': 'qa', 'subject': 'fix: step 2 xml', 'isFix': True, 'files': ['src/main/resources/mapper/RaceMapper.xml']}])\n"
                "res = auto_evolve_rules(root, cg, min_support=1)\n"
                "assert isinstance(res, dict) and 'activeCount' in res, res\n"
            )
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", worker_code, str(ENGINE_DIR), str(root), str(i), head_sha],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                )
                for i in range(6)
            ]
            for idx, p in enumerate(procs):
                out, err = p.communicate(timeout=45)
                self.assertEqual(p.returncode, 0, f"Worker {idx} failed:\nSTDOUT:{out}\nSTDERR:{err}")

            cur = load_evo_mining_cursor(root, "")
            self.assertIsNotNone(cur)
            self.assertEqual(cur["lastMinedSha"], head_sha)
            commits = load_evo_mined_commits(root, "")
            shas = [c["sha"] for c in commits]
            self.assertEqual(len(shas), len(set(shas)), "Duplicate commit SHA stored under concurrent init")


class P3AuthExemptWLTests(unittest.TestCase):
    def test_wl_exempts_explicit_public_markers_across_spring_python_nestjs_without_diluting_cohort(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "auth_ws"
            _w(root / "pom.xml", "<project><artifactId>auth-ws</artifactId></project>\n")
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "auth-ws", "monitoredPrefixes": ["src/", "py_app/", "nest_app/"]}))

            # Spring cohort: 6 authenticated POST mutations + 1 genuinely unprotected POST + explicit exempt POSTs
            ctrl_lines = [
                "package acme.auth;",
                "import org.springframework.web.bind.annotation.*;",
                "import org.springframework.security.access.prepost.PreAuthorize;",
                "import jakarta.annotation.security.PermitAll;",
                "@RestController",
                "@RequestMapping(\"/api/items\")",
                "public class ItemController {",
                "  private ItemService itemService;",
            ]
            for i in range(10):
                ctrl_lines.extend([
                    f"  @PostMapping(\"/m{i}\")",
                    f"  @PreAuthorize(\"hasAuthority('item:write:{i}')\")",
                    f"  public String m{i}(@RequestBody ItemReq req) {{ return itemService.saveItem(req); }}",
                ])
            # Unguarded GET read endpoints establish realistic global baseline (<40% auth rate across all 3 stacks)
            for r_idx in range(25):
                ctrl_lines.extend([
                    f"  @GetMapping(\"/r{r_idx}\")",
                    f"  public String r{r_idx}() {{ return \"ok\"; }}",
                ])
            # Genuinely unprotected sibling mutation -> MUST still be flagged!
            ctrl_lines.extend([
                "  @PostMapping(\"/unguarded\")",
                "  public String unguarded(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                # Explicit auth-exempt endpoints -> MUST all be exempted!
                "  @PostMapping(\"/pub-permit-all\")",
                "  @PermitAll",
                "  public String pubPermitAll(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-sa-ignore\")",
                "  @SaIgnore",
                "  public String pubSaIgnore(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-anon\")",
                "  @Anonymous",
                "  public String pubAnon(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-anon-access\")",
                "  @AnonymousAccess",
                "  public String pubAnonAccess(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-tenant-ignore\")",
                "  @TenantIgnore",
                "  public String pubTenantIgnore(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-ignore-auth\")",
                "  @IgnoreAuth",
                "  public String pubIgnoreAuth(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-no-auth\")",
                "  @NoAuth",
                "  public String pubNoAuth(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-pre-permit\")",
                "  @PreAuthorize(\"permitAll()\")",
                "  public String pubPrePermit(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-pre-anon\")",
                "  @PreAuthorize(\"isAnonymous()\")",
                "  public String pubPreAnon(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/pub-sec-cfg\")",
                "  public String pubSecCfg(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "  @PostMapping(\"/dev-profile-only\")",
                "  public String devProfileOnly(@RequestBody ItemReq req) { return itemService.saveItem(req); }",
                "}",
            ])
            _w(root / "src/main/java/acme/auth/ItemController.java", "\n".join(ctrl_lines) + "\n")
            _w(root / "src/main/java/acme/auth/ItemReq.java", "package acme.auth;\npublic class ItemReq { private String name; }\n")
            _w(root / "src/main/java/acme/auth/ItemService.java", (
                "package acme.auth;\nimport org.springframework.stereotype.Service;\n@Service\n"
                "public class ItemService {\n"
                "  private Object jdbcTemplate;\n"
                "  public String saveItem(ItemReq r) { jdbcTemplate.update(\"UPDATE t_item SET name = ?\", r); return \"ok\"; }\n"
                "}\n"
            ))
            # Prod SecurityConfig permits ONLY /api/items/pub-sec-cfg; @Profile("dev") & /** wildcard must NOT exempt
            _w(root / "src/main/java/acme/auth/SecurityConfig.java", (
                "package acme.auth;\nimport org.springframework.context.annotation.Configuration;\n"
                "@Configuration\npublic class SecurityConfig {\n"
                "  void configure(HttpSecurity http) {\n"
                "    http.authorizeHttpRequests(a -> a.requestMatchers(\"/api/items/pub-sec-cfg\").permitAll());\n"
                "  }\n}\n"
            ))
            _w(root / "src/main/java/acme/auth/DevSecurityConfig.java", (
                "package acme.auth;\nimport org.springframework.context.annotation.Configuration;\n"
                "import org.springframework.context.annotation.Profile;\n"
                "@Configuration\n@Profile(\"dev\")\npublic class DevSecurityConfig {\n"
                "  void configure(HttpSecurity http) {\n"
                "    http.authorizeHttpRequests(a -> a.requestMatchers(\"/api/items/dev-profile-only\", \"/**\").permitAll());\n"
                "  }\n}\n"
            ))

            # Python FastAPI/DRF cohort: 6 guarded + 1 unguarded + @allow_any + @csrf_exempt (must NOT exempt!)
            py_lines = ["from fastapi import APIRouter, Depends\nrouter = APIRouter(prefix='/py')\n"]
            for i in range(10):
                py_lines.append(
                    f"@router.post('/p{i}')\n"
                    f"def py_p{i}(payload: dict):\n    require_permission('py:w:{i}')\n    db.execute('INSERT INTO t_py VALUES (1)')\n    return {{'ok': True}}\n"
                )
            for r_idx in range(20):
                py_lines.append(
                    f"@router.get('/pr{r_idx}')\n"
                    f"def py_pr{r_idx}():\n    return {{'ok': True}}\n"
                )
            py_lines.extend([
                "@router.post('/py-unguarded')\n"
                "def py_unguarded(payload: dict):\n    db.execute('INSERT INTO t_py VALUES (1)')\n    return {'ok': True}\n",
                "@router.post('/py-allow-any')\n@allow_any\n"
                "def py_allow_any(payload: dict):\n    db.execute('INSERT INTO t_py VALUES (1)')\n    return {'ok': True}\n",
                "@router.post('/py-csrf-only')\n@csrf_exempt\n"
                "def py_csrf_only(payload: dict):\n    db.execute('INSERT INTO t_py VALUES (1)')\n    return {'ok': True}\n",
            ])
            _w(root / "py_app/routes.py", "\n".join(py_lines))

            # NestJS cohort: 6 guarded + @Public() + @SkipAuth()
            nest_lines = [
                "import { Controller, Post, UseGuards } from '@nestjs/common';",
                "@Controller('/nest')",
                "export class NestController {",
            ]
            for i in range(10):
                nest_lines.extend([
                    f"  @Post('/n{i}')",
                    f"  async n{i}(dto: any) {{ hasPermission('nest:write:{i}'); return this.repo.save(dto); }}",
                ])
            for r_idx in range(20):
                nest_lines.extend([
                    f"  @Get('/nr{r_idx}')",
                    f"  async nr{r_idx}() {{ return 'ok'; }}",
                ])
            nest_lines.extend([
                "  @Post('/nest-unguarded')",
                "  async nestUnguarded(dto: any) { return this.repo.save(dto); }",
                "  @Post('/nest-public')",
                "  @Public()",
                "  async nestPublic(dto: any) { return this.repo.save(dto); }",
                "  @Post('/nest-skip-auth')",
                "  @SkipAuth()",
                "  async nestSkipAuth(dto: any) { return this.repo.save(dto); }",
                "}",
            ])
            _w(root / "nest_app/nest.controller.ts", "\n".join(nest_lines) + "\n")

            prof = load_profile(root, root / "docs/cotouch", required=True)
            inv = scan(root, prof, {})
            cg = build_code_graph_payload(inv)

            # Version guard classifier must NEVER treat auth-exempt annotations as version guards
            for g in ("PermitAll", "SaIgnore", "Anonymous", "AnonymousAccess", "TenantIgnore", "IgnoreAuth", "NoAuth"):
                mock_nodes = {"api:POST /x": {"method": "POST", "guardAnnotations": [{"name": g}]}}
                self.assertEqual(
                    _endpoint_version_guards("api:POST /x", mock_nodes, {}, {}),
                    [],
                    f"{g} misclassified as version guard",
                )

            findings = detect_wl_topological_deviations(cg, prof)
            perm_outliers = [f["subject"] for f in findings if f.get("missingFeature") == "CHECKS_PERMISSION"]
            for f in findings:
                self.assertEqual(f["severity"], "MEDIUM")
                self.assertEqual(f["confidence"], "HEURISTIC")

            # Verify authExempt metadata directly on Python & NestJS nodes
            self.assertTrue(cg["nodes"]["api:POST /py/py-allow-any"].get("authExempt"))
            self.assertFalse(cg["nodes"]["api:POST /py/py-csrf-only"].get("authExempt"))
            self.assertTrue(cg["nodes"]["api:POST /nest/nest-public"].get("authExempt"))
            self.assertTrue(cg["nodes"]["api:POST /nest/nest-skip-auth"].get("authExempt"))

            joined = "\n".join(perm_outliers)
            self.assertIn("/api/items/unguarded", joined)
            self.assertIn("/api/items/dev-profile-only", joined)
            self.assertIn("/py/py-unguarded", joined)
            self.assertIn("/py/py-csrf-only", joined)
            self.assertIn("/nest/nest-unguarded", joined)

            for exempt_ep in (
                "/api/items/pub-permit-all",
                "/api/items/pub-sa-ignore",
                "/api/items/pub-anon",
                "/api/items/pub-anon-access",
                "/api/items/pub-tenant-ignore",
                "/api/items/pub-ignore-auth",
                "/api/items/pub-no-auth",
                "/api/items/pub-pre-permit",
                "/api/items/pub-pre-anon",
                "/api/items/pub-sec-cfg",
                "/py/py-allow-any",
                "/nest/nest-public",
                "/nest/nest-skip-auth",
            ):
                self.assertNotIn(exempt_ep, joined, f"Exempt endpoint {exempt_ep} should not be flagged")

    def test_hostile_java_char_quote_literal_in_controller_and_security_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "hostile_quote"
            _w(root / "pom.xml", "<project><artifactId>hostile-quote</artifactId></project>\n")
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "hostile-quote", "monitoredPrefixes": ["src/"]}))
            _w(root / "src/main/java/acme/hostile/HostileController.java", (
                "package acme.hostile;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/api/hostile\")\n"
                "public class HostileController {\n"
                "  private static final char QUOTE = '\"';\n"
                "  private static final char SQUOTE = '\\'';\n"
                "  @GetMapping(\"/ping\")\n"
                "  public String ping() { return String.valueOf(QUOTE) + SQUOTE; }\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/hostile/HostileSecurityConfig.java", (
                "package acme.hostile;\n"
                "import org.springframework.context.annotation.Configuration;\n"
                "@Configuration\n"
                "public class HostileSecurityConfig {\n"
                "  private static final char QUOTE = '\"';\n"
                "  void configure(HttpSecurity http) {\n"
                "    String q = String.valueOf(QUOTE);\n"
                "    http.authorizeHttpRequests(a -> a.requestMatchers(\"/api/hostile/ping\").permitAll());\n"
                "  }\n"
                "}\n"
            ))
            prof = load_profile(root, root / "docs/cotouch", required=True)
            inv = scan(root, prof, {})
            cg = build_code_graph_payload(inv)
            ep_node = cg["nodes"].get("api:GET /api/hostile/ping")
            self.assertIsNotNone(ep_node, list(cg["nodes"]))
            self.assertTrue(ep_node.get("authExempt"), ep_node)


class P4PredicateSummaryTests(unittest.TestCase):
    def test_p4_positive_xml_java_python_and_multifunc_calls_http_merge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "p4_pos"
            _init_git(root)
            _w(root / "pom.xml", "<project><artifactId>p4-pos</artifactId></project>\n")
            _w(root / "package.json", '{"name": "p4-fe", "dependencies": {"axios": "^1.7.0"}}\n')
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "p4-pos", "monitoredPrefixes": ["src/", "fe/", "py_svc/"]}))

            _w(root / "src/main/java/acme/order/vo/OrderQueryReqVO.java", (
                "package acme.order.vo;\n"
                "public class OrderQueryReqVO {\n"
                "  private Integer status;\n"
                "  private String type;\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/order/controller/OrderQueryController.java", (
                "package acme.order.controller;\n"
                "import acme.order.vo.OrderQueryReqVO;\n"
                "import acme.order.service.OrderQueryService;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/api/order\")\n"
                "public class OrderQueryController {\n"
                "  private OrderQueryService orderQueryService;\n"
                "  @GetMapping(\"/list\")\n"
                "  public Object list(OrderQueryReqVO req) { return orderQueryService.listOrders(req); }\n"
                "  @PostMapping(\"/create\")\n"
                "  public Object create(@RequestBody OrderQueryReqVO req) { return orderQueryService.createOrder(req); }\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/order/service/OrderQueryService.java", (
                "package acme.order.service;\n"
                "import acme.order.vo.OrderQueryReqVO;\n"
                "import acme.order.mapper.OrderQueryMapper;\n"
                "public class OrderQueryService {\n"
                "  private OrderQueryMapper orderQueryMapper;\n"
                "  public Object listOrders(OrderQueryReqVO req) { return orderQueryMapper.selectOrders(req); }\n"
                "  public Object createOrder(OrderQueryReqVO req) { req.setType(\"A\"); return orderQueryMapper.insertOrder(req); }\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/order/mapper/OrderQueryMapper.java", (
                "package acme.order.mapper;\n"
                "import acme.order.vo.OrderQueryReqVO;\n"
                "public interface OrderQueryMapper {\n"
                "  Object selectOrders(OrderQueryReqVO req);\n"
                "  int insertOrder(OrderQueryReqVO req);\n"
                "}\n"
            ))
            _w(root / "src/main/resources/mapper/OrderQueryMapper.xml", (
                "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                "<mapper namespace=\"acme.order.mapper.OrderQueryMapper\">\n"
                "  <select id=\"selectOrders\" resultType=\"map\">\n"
                "    SELECT id, status FROM t_order WHERE status != 3\n"
                "    <if test=\"type != null\">AND type = #{type}</if>\n"
                "  </select>\n"
                "  <insert id=\"insertOrder\">INSERT INTO t_order(type) VALUES (#{type})</insert>\n"
                "</mapper>\n"
            ))
            # Python FastAPI + SQLAlchemy endpoint with constant status mismatch
            _w(root / "py_svc/orders.py", (
                "from fastapi import APIRouter\n"
                "router = APIRouter(prefix='/api/py-order')\n"
                "@router.get('/items')\n"
                "def list_py_items(state: int = 0):\n"
                "    return db.query(OrderItem).filter(OrderItem.state == 1).all()\n"
            ))
            # FE api file calls /api/order/list from TWO functions (multi-function CALLS_HTTP merge!)
            _w(root / "fe/src/api/orderQuery.ts", (
                "import axios from 'axios';\n"
                "const TARGET_STATUS = 3;\n"
                "export function listPendingOrders() {\n"
                "  return axios.get('/api/order/list', { params: { status: 1 } });\n"
                "}\n"
                "export function listCanceledOrders() {\n"
                "  return axios.get('/api/order/list', { params: { status: TARGET_STATUS } });\n"
                "}\n"
                "export function createOrderTypeB() {\n"
                "  return axios.post('/api/order/create', { type: 'B' });\n"
                "}\n"
                "export function listPyItemsBad() {\n"
                "  return axios.get('/api/py-order/items', { params: { state: 9 } });\n"
                "}\n"
            ))
            _git_commit_all(root, "chore: init p4 positive", 1722000000)

            prof = load_profile(root, root / "docs/cotouch", required=True)
            inv = scan(root, prof, {})
            sc = run_shape_check(inv, root=root, prof=prof)
            pred_findings = [f for f in sc["staticGuardFindings"] if f.get("code") == "IMPLICIT_PREDICATE_FILTER_MISMATCH"]
            self.assertGreaterEqual(len(pred_findings), 3, pred_findings)
            for pf in pred_findings:
                self.assertEqual(pf["severity"], "MEDIUM")
                self.assertEqual(pf["confidence"], "HEURISTIC")
            fields_hit = {(pf["field"], str(pf["frontendValue"])) for pf in pred_findings}
            self.assertIn(("status", "3"), fields_hit)
            self.assertIn(("type", "B"), fields_hit)
            self.assertIn(("state", "9"), fields_hit)

            # Dirty edit on XML + check-diff --strict MUST exit 0 (0.0% heuristic HIGH false-block!)
            _w(root / "src/main/resources/mapper/OrderQueryMapper.xml", (
                "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                "<mapper namespace=\"acme.order.mapper.OrderQueryMapper\">\n"
                "  <select id=\"selectOrders\" resultType=\"map\">\n"
                "    SELECT id, status FROM t_order WHERE deleted = 0\n"
                "    <if test=\"status != null and status != 3\">AND status = #{status}</if>\n"
                "  </select>\n"
                "  <insert id=\"insertOrder\">INSERT INTO t_order(type) VALUES (#{type})</insert>\n"
                "</mapper>\n"
            ))
            cg = build_code_graph_payload(inv)
            cd = run_check_diff(root, prof, root / "docs/cotouch", cg)
            cd_preds = [f for f in cd["findings"] if f.get("code") == "IMPLICIT_PREDICATE_FILTER_MISMATCH"]
            self.assertGreaterEqual(len(cd_preds), 1)
            self.assertTrue(all(f["severity"] == "MEDIUM" for f in cd_preds))

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_strict = cli.main(["check-diff", "--root", str(root), "--strict", "--format", "json"])
            self.assertEqual(rc_strict, 0)
            self.assertEqual(json.loads(buf.getvalue())["highCount"], 0)

    def test_p4_negative_controls_no_false_alarms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "p4_neg"
            _w(root / "pom.xml", "<project><artifactId>p4-neg</artifactId></project>\n")
            _w(root / "package.json", '{"name": "p4-neg-fe", "dependencies": {"axios": "^1.7.0"}}\n')
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "p4-neg", "monitoredPrefixes": ["src/", "fe/"]}))

            _w(root / "src/main/java/acme/neg/NegReqVO.java", (
                "package acme.neg;\npublic class NegReqVO {\n"
                "  private Integer status;\n  private Integer page;\n  private Integer pageSize;\n"
                "  private Integer limit;\n  private Integer deleted;\n}\n"
            ))
            _w(root / "src/main/java/acme/neg/AuditLog.java", "package acme.neg;\npublic class AuditLog { private Integer status; public void setStatus(Integer s){} }\n")
            _w(root / "src/main/java/acme/neg/NegController.java", (
                "package acme.neg;\nimport org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/api/neg\")\npublic class NegController {\n"
                "  private NegService negService;\n"
                "  @GetMapping(\"/list\")\n  public Object list(NegReqVO req) { return negService.list(req); }\n"
                "  @GetMapping(\"/choose-single\")\n  public Object chooseSingle(NegReqVO req) { return negService.chooseSingle(req); }\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/neg/NegService.java", (
                "package acme.neg;\npublic class NegService {\n"
                "  private NegMapper negMapper;\n"
                "  public Object list(NegReqVO req) {\n"
                "    AuditLog log = new AuditLog(); log.setStatus(9);\n"  # secondary entity setter -> must NOT collide
                "    wrapper.eq(req.getStatus() != null, NegDO::getStatus, req.getStatus());\n"  # dynamicBindings -> suppress
                "    return negMapper.selectList(req);\n"
                "  }\n"
                "  public Object chooseSingle(NegReqVO req) { return negMapper.selectChooseSingle(req); }\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/neg/NegMapper.java", (
                "package acme.neg;\npublic interface NegMapper {\n"
                "  Object selectList(NegReqVO req);\n"
                "  Object selectChooseSingle(NegReqVO req);\n"
                "}\n"
            ))
            _w(root / "src/main/resources/mapper/NegMapper.xml", (
                "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
                "<mapper namespace=\"acme.neg.NegMapper\">\n"
                "  <select id=\"selectList\" resultType=\"map\">\n"
                "    SELECT id FROM t_neg WHERE deleted = 0\n"
                "    <choose>\n"
                "      <when test=\"status == 2\">AND status = 2</when>\n"
                "      <otherwise>AND status = 1</otherwise>\n"
                "    </choose>\n"
                "  </select>\n"
                "  <select id=\"selectChooseSingle\" resultType=\"map\">\n"
                "    SELECT id FROM t_neg\n"
                "    <choose>\n"
                "      <when test=\"status == 1\">AND status = 1</when>\n"
                "      <otherwise>AND status = 0</otherwise>\n"
                "    </choose>\n"
                "  </select>\n</mapper>\n"
            ))
            _w(root / "fe/src/api/neg.ts", (
                "import axios from 'axios';\n"
                "export function fetchNeg() {\n"
                "  return axios.get('/api/neg/list', { params: { status: -1, page: 1, pageSize: 20, limit: 10 } });\n"
                "}\n"
                "export function fetchNegChooseSingle() {\n"
                "  return axios.get('/api/neg/choose-single', { params: { status: 3 } });\n"
                "}\n"
            ))
            prof = load_profile(root, root / "docs/cotouch", required=True)
            inv = scan(root, prof, {})
            sc = run_shape_check(inv, root=root, prof=prof)
            preds = [f for f in sc["staticGuardFindings"] if f.get("code") == "IMPLICIT_PREDICATE_FILTER_MISMATCH"]
            self.assertEqual(preds, [], f"Unexpected false-positive predicate alerts: {preds}")


class M6PrototypeTests(unittest.TestCase):
    def test_m61_bipartite_wl_witness_diff_bh_fdr_and_sib_edge_conductance(self) -> None:
        # 1. witnessDiff populated + BH-FDR suppresses weak cohorts under multiple-testing burden
        nodes: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        # Strong cohort: 8 guarded POST endpoints + 1 unguarded POST endpoint sharing service/table
        for i in range(9):
            ep = f"api:POST /api/o/m{i}"
            ctrl = "be:class:OController"
            nodes[ep] = {
                "file": "src/OController.java",
                "role": "api_endpoint",
                "method": "POST",
                "path": f"/api/o/m{i}",
                "handler": f"m{i}",
                "guardAnnotations": ["PreAuthorize"] if i < 8 else [],
                "permissionCodes": [f"o:w:{i}"] if i < 8 else [],
            }
            edges.append({"source": ep, "target": ctrl, "relation": "HANDLED_BY", "symbols": [f"m{i}"]})
        nodes["be:class:OController"] = {"file": "src/OController.java", "role": "controller"}
        # Weak background endpoints (GET read endpoints with no consensus -> add hypothesis denominator)
        for j in range(12):
            ep = f"api:GET /api/o/r{j}"
            nodes[ep] = {
                "file": "src/OController.java",
                "role": "api_endpoint",
                "method": "GET",
                "path": f"/api/o/r{j}",
                "handler": f"r{j}",
                "guardAnnotations": [],
                "permissionCodes": [],
            }
            edges.append({"source": ep, "target": "be:class:OController", "relation": "HANDLED_BY", "symbols": [f"r{j}"]})
        cg = {"nodes": nodes, "edges": edges}
        f_strict_fdr = detect_wl_topological_deviations(cg, fdr_alpha=0.05)
        # Ensure witnessDiff exists whenever any finding is emitted
        for item in f_strict_fdr:
            self.assertTrue(str(item.get("witnessDiff") or "").strip(), item)
        # Extremely tight fdr_alpha=1e-9 must suppress hypotheses via BH-FDR
        self.assertEqual(detect_wl_topological_deviations(cg, fdr_alpha=1e-9), [])

        # 2. Cross-repo sib_map conductance calibration vs root-only default + rank_coupled_files ordering
        with tempfile.TemporaryDirectory() as td:
            be = Path(td) / "be"
            fe = Path(td) / "fe"
            _init_git(be)
            _init_git(fe)
            _w(be / "src/OrderCtrl.java", "class OrderCtrl {}\n")
            _w(be / "src/OrderHelper.java", "class OrderHelper {}\n")
            _w(be / "src/OrderNoise.java", "class OrderNoise {}\n")
            _w(fe / "src/api/order.ts", "export const a = 1;\n")
            _w(fe / "src/api/noise.ts", "export const b = 1;\n")
            ts = 1723000000
            for k in range(8):
                ts += 120
                _w(be / "src/OrderCtrl.java", f"class OrderCtrl {{ int v = {k}; }}\n")
                _w(be / "src/OrderNoise.java", f"class OrderNoise {{ int n = {k}; }}\n")
                _git_commit_all(be, f"be {k}", ts)
                _w(fe / "src/api/order.ts", f"export const a = {k};\n")
                _git_commit_all(fe, f"fe {k}", ts + 20)

            cg_sib = {
                "nodes": {
                    "be:class:OrderCtrl": {"file": "src/OrderCtrl.java", "role": "controller"},
                    "be:class:OrderHelper": {"file": "src/OrderHelper.java", "role": "service"},
                    "be:class:OrderNoise": {"file": "src/OrderNoise.java", "role": "service"},
                    "web:fe:api/order.ts": {"file": "web:src/api/order.ts", "role": "fe_api"},
                    "web:fe:api/noise.ts": {"file": "web:src/api/noise.ts", "role": "fe_api"},
                },
                "edges": [
                    {"source": "web:fe:api/order.ts", "target": "be:class:OrderCtrl", "relation": "CALLS_HTTP"},
                    {"source": "web:fe:api/noise.ts", "target": "be:class:OrderCtrl", "relation": "CALLS_HTTP"},
                    {"source": "be:class:OrderCtrl", "target": "be:class:OrderHelper", "relation": "DEPENDS_ON"},
                ],
            }
            w_root_only = learn_repo_edge_weights(cg_sib, None, root=be, sib_map=None)
            w_with_sib = learn_repo_edge_weights(
                cg_sib,
                None,
                root=be,
                sib_map={"web": {"available": True, "abs": str(fe)}},
            )
            self.assertTrue(w_with_sib["calibrated"])
            self.assertGreater(w_with_sib["weights"]["CALLS_HTTP"], w_root_only["weights"]["CALLS_HTTP"])

            # rank_coupled_files uses learnedEdgeWeights conductance tie-breaking
            cg_ranked = dict(cg_sib, learnedEdgeWeights=dict(w_with_sib["weights"], **{"CALLS_HTTP": 2.4}))
            t_idx = build_traversal_index(cg_ranked)
            ranked = rank_coupled_files(t_idx, ["be:class:OrderCtrl"])
            files_out = ranked["hybridRankedFiles"]
            self.assertIn("web:src/api/order.ts", files_out)

    def test_m62_symbol_hunk_scoped_rules_lifespan_replay_squash_rose_and_decay(self) -> None:
        # 1. Symbol/hunk-scoped learned rule filtering
        cg_sym = {
            "nodes": {
                "be:class:Service": {"file": "src/Service.java", "role": "service", "table": "t_o"},
                "be:xml:Mapper": {"file": "src/Mapper.xml", "role": "mapper_xml", "table": "t_o"},
            },
            "edges": [
                {"source": "be:class:Service", "target": "be:xml:Mapper", "relation": "CALLS_REPO"},
            ],
        }
        rules = [{
            "id": "EVO-SYM-1",
            "status": "ACTIVE",
            "bridge": "graph_1hop",
            "trigger": {"pathGlob": "src/Service.java", "triggerKinds": ["method"], "triggerSymbols": ["submitOrder"]},
            "target": {"pathGlob": "src/Mapper.xml"},
            "message": "Update Mapper.xml when changing submitOrder",
        }]
        self.assertEqual(
            evaluate_learned_rules(
                cg_sym, {"src/Service.java"}, rules,
                touched_methods_by_file={"src/Service.java": {"formatLog"}},
                hunk_kinds_by_file={"src/Service.java": {"method"}},
            )["findings"],
            [],
        )
        hits = evaluate_learned_rules(
            cg_sym, {"src/Service.java"}, rules,
            touched_methods_by_file={"src/Service.java": {"submitOrder"}},
            hunk_kinds_by_file={"src/Service.java": {"method"}},
        )["findings"]
        self.assertEqual(len(hits), 1)
        # Backward compat when touched_methods_by_file is None (e.g. brief.py)
        self.assertEqual(
            len(evaluate_learned_rules(cg_sym, {"src/Service.java"}, rules, touched_methods_by_file=None)["findings"]),
            1,
        )

        # 2. Squash-merge atomic ROSE fallback (mines Mapper<->XML, skips Controller<->Service)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "squash_repo"
            _init_git(root)
            _w(root / "pom.xml", "<project><artifactId>sq</artifactId></project>\n")
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "sq", "monitoredPrefixes": ["src/"]}))
            specs: list[tuple[str, int, dict[str, str]]] = []
            ts = 1724000000
            for k in range(5):
                ts += 100
                specs.append((f"feat: squash PR order #{k}", ts, {
                    "src/main/java/acme/OrderMapper.java": f"interface OrderMapper {{ int f{k}(); }}\n",
                    "src/main/resources/mapper/OrderMapper.xml": f"<mapper><!-- {k} --></mapper>\n",
                    "src/main/java/acme/OrderController.java": f"class OrderController {{ int c{k}; }}\n",
                    "src/main/java/acme/OrderService.java": f"class OrderService {{ int s{k}; }}\n",
                }))
            for k in range(12):
                ts += 100
                specs.append((f"feat: unrelated controller tweak #{k}", ts, {
                    f"src/main/java/acme/Misc{k}.java": f"class Misc{k} {{}}\n",
                }))
            _fast_import_commits(root, specs)
            prof = load_profile(root, root / "docs/cotouch", required=True)
            cg = build_code_graph_payload(scan(root, prof, {}))
            synth = synthesize_and_verify_rules(root, cg, max_commits=50)
            self.assertEqual(synth["minedPairsCount"], 0)
            rose_rules = [r for r in synth["acceptedRules"] if r.get("miningMode") == "rose_atomic"]
            self.assertGreaterEqual(len(rose_rules), 1, synth)
            for rr in rose_rules:
                src_glob = str((rr.get("trigger") or {}).get("pathGlob") or "")
                tgt_glob = str((rr.get("target") or {}).get("pathGlob") or "")
                pair_names = {Path(src_glob).name, Path(tgt_glob).name}
                self.assertNotEqual(pair_names, {"OrderController.java", "OrderService.java"})

        # 2b. Lifespan-corrected replay: deleted historical pair must NOT be resurrected as an active rule
        with tempfile.TemporaryDirectory() as td:
            root_del = Path(td) / "del_repo"
            _init_git(root_del)
            _w(root_del / "pom.xml", "<project><artifactId>del</artifactId></project>\n")
            _w(root_del / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "del", "monitoredPrefixes": ["src/"]}))
            leg_s = "src/main/java/acme/LegacyService.java"
            leg_x = "src/main/resources/mapper/LegacyMapper.xml"
            specs_d: list[tuple[str, int, dict[str, str]]] = []
            ts_d = 1724500000
            for k in range(3):
                ts_d += 60
                specs_d.append((f"feat: legacy {k}", ts_d, {leg_s: f"class LegacyService {{ int v={k}; }}\n"}))
                ts_d += 60
                specs_d.append((f"fix: legacy xml {k}", ts_d, {leg_s: f"class LegacyService {{ int v={k}; }}\n", leg_x: f"<mapper><!-- {k} --></mapper>\n"}))
            _fast_import_commits(root_del, specs_d)
            _git(root_del, "rm", "-q", leg_s, leg_x)
            _w(root_del / "src/main/java/acme/ActiveNote.java", "class ActiveNote {}\n")
            _git_commit_all(root_del, "refactor: delete legacy service and mapper", ts_d + 120)
            prof_d = load_profile(root_del, root_del / "docs/cotouch", required=True)
            cg_d = build_code_graph_payload(scan(root_del, prof_d, {}))
            synth_d = synthesize_and_verify_rules(root_del, cg_d, max_commits=50)
            dead_hits = [
                r for r in synth_d["acceptedRules"]
                if "LegacyService" in str((r.get("trigger") or {}).get("pathGlob") or "")
                or "LegacyMapper" in str((r.get("target") or {}).get("pathGlob") or "")
            ]
            self.assertEqual(dead_hits, [], f"Deleted historical files must not yield active rules: {dead_hits}")

        # 3. Exponential telemetry decay (explicit gamma=0.95 decays prior; default preserves non-decayed counts)
        tel0 = {
            "EVO-DECAY-1": {"ruleId": "EVO-DECAY-1", "alpha": 10.0, "beta": 2.0, "firedCount": 5, "adoptedCount": 5, "ignoredCount": 0, "fpFlags": 0}
        }
        obs = [{"ruleId": "EVO-DECAY-1", "baseSha": "sha1", "editedFile": "a.java", "missingFile": "a.xml"}]
        upd_def, rem_def = reconcile_rule_telemetry(tel0, obs, "sha2", {"sha1": {"a.java", "a.xml"}})
        self.assertEqual(rem_def, [])
        self.assertAlmostEqual(upd_def["EVO-DECAY-1"]["alpha"], 11.0, places=5)
        self.assertAlmostEqual(upd_def["EVO-DECAY-1"]["beta"], 2.0, places=5)
        upd_dec, rem_dec = reconcile_rule_telemetry(tel0, obs, "sha2", {"sha1": {"a.java", "a.xml"}}, gamma=0.95)
        self.assertEqual(rem_dec, [])
        self.assertAlmostEqual(upd_dec["EVO-DECAY-1"]["alpha"], 10.0 * 0.95 + 1.0, places=5)
        self.assertAlmostEqual(upd_dec["EVO-DECAY-1"]["beta"], 2.0 * 0.95, places=5)

    def test_m63_lombok_is_wire_drift_precision_guard_self_invocation_and_result_fold(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "m63_ws"
            _w(root / "pom.xml", "<project><artifactId>m63</artifactId></project>\n")
            _w(root / "package.json", '{"name": "m63-fe", "dependencies": {"axios": "^1.7.0"}}\n')
            _w(root / "docs/cotouch/_meta/project-profile.json", json.dumps({"projectName": "m63", "monitoredPrefixes": ["src/", "fe/"]}))

            _w(root / "src/main/java/acme/m63/OrderDetailVO.java", (
                "package acme.m63;\n"
                "import lombok.Data;\n"
                "import lombok.experimental.Accessors;\n"
                "import java.math.BigDecimal;\n"
                "import com.fasterxml.jackson.annotation.JsonFormat;\n"
                "@Data\n@Accessors(chain = true)\n"
                "public class OrderDetailVO {\n"
                "  private Long orderId;\n"
                "  private BigDecimal payAmount;\n"
                "  @JsonFormat(shape = JsonFormat.Shape.STRING)\n"
                "  private Long safeOrderId;\n"
                "  private Long total;\n"
                "  private boolean isDeleted;\n"
                "}\n"
            ))
            _w(root / "src/main/java/acme/m63/OrderDetailService.java", (
                "package acme.m63;\n"
                "import org.springframework.stereotype.Service;\n"
                "import org.springframework.transaction.annotation.Transactional;\n"
                "@Service\npublic class OrderDetailService {\n"
                "  public OrderDetailVO loadDetail(Long id) {\n"
                "    return this.buildInternal(id);\n"
                "  }\n"
                "  @Transactional\n"
                "  public OrderDetailVO buildInternal(Long id) {\n"
                "    return new OrderDetailVO();\n"
                "  }\n"
                "}\n"
            ))
            # Raw `Result` controller using local variable def-use fold -> must bind RETURNS_DTO -> OrderDetailVO
            _w(root / "src/main/java/acme/m63/OrderDetailController.java", (
                "package acme.m63;\n"
                "import org.springframework.web.bind.annotation.*;\n"
                "@RestController\n@RequestMapping(\"/api/m63\")\n"
                "public class OrderDetailController {\n"
                "  private OrderDetailService orderDetailService;\n"
                "  @GetMapping(\"/detail\")\n"
                "  public Result detail(@RequestParam Long id) {\n"
                "    OrderDetailVO vo = new OrderDetailVO();\n"
                "    return Result.success(vo);\n"
                "  }\n"
                "}\n"
            ))
            _w(root / "fe/src/api/detail.ts", (
                "import axios from 'axios';\n"
                "export interface OrderDetailVO {\n"
                "  orderId: number;\n"
                "  payAmount: number;\n"
                "  safeOrderId: number;\n"
                "  total: number;\n"
                "  isDeleted: boolean;\n"
                "}\n"
                "export function getOrderDetail(id: number) {\n"
                "  return axios.get<OrderDetailVO>('/api/m63/detail', { params: { id } });\n"
                "}\n"
            ))

            prof = load_profile(root, root / "docs/cotouch", required=True)
            inv = scan(root, prof, {})
            # Bounded Result<?> local def-use fold resolved OrderDetailVO
            ret_edges = [
                e for e in (inv.get("edges") or [])
                if e.get("relation") == "RETURNS_DTO" and "OrderDetailVO" in str(e.get("target") or "")
            ]
            self.assertGreaterEqual(len(ret_edges), 1, "Result.success(vo) local def-use fold must bind OrderDetailVO")

            sc = run_shape_check(inv, root=root, prof=prof)
            s_guards = sc["staticGuardFindings"]
            codes = {g["code"] for g in s_guards}
            self.assertIn("LOMBOK_BOOLEAN_IS_WIRE_DRIFT", codes)
            self.assertIn("LOMBOK_ACCESSORS_JACKSON_RISK", codes)
            self.assertIn("JS_PRECISION_LOSS_RISK", codes)
            self.assertIn("SPRING_PROXY_SELF_INVOCATION", codes)

            # Check precision guard excludes @JsonFormat(STRING) safeOrderId and benign counter `total`
            prec_fields = {g["field"] for g in s_guards if g["code"] == "JS_PRECISION_LOSS_RISK"}
            self.assertIn("orderId", prec_fields)
            self.assertIn("payAmount", prec_fields)
            self.assertNotIn("safeOrderId", prec_fields)
            self.assertNotIn("total", prec_fields)
            for g in s_guards:
                self.assertEqual(g["severity"], "MEDIUM")
                self.assertEqual(g["confidence"], "HEURISTIC")

            # Global spring.jackson.generator.write-numbers-as-strings=true suppresses JS_PRECISION_LOSS_RISK
            _w(root / "src/main/resources/application.yml", "spring:\n  jackson:\n    generator:\n      write-numbers-as-strings: true\n")
            inv_wns = scan(root, prof, {})
            sc_wns = run_shape_check(inv_wns, root=root, prof=prof)
            self.assertEqual(
                [g for g in sc_wns["staticGuardFindings"] if g["code"] == "JS_PRECISION_LOSS_RISK"],
                [],
            )


if __name__ == "__main__":
    unittest.main()
