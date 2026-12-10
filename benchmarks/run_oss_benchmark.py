#!/usr/bin/env python3
"""Reproducible multi-stack public OSS benchmark for cotouch (Benchmark Schema v3).

Evaluates 6 public repositories across 3 ecosystems (Java Spring/MyBatis, Python FastAPI/SQLAlchemy, Pure Vue 3/Pinia/TS):
  - Primary & prior Java repos: `ruoyi-vue-pro`, `mall`, `ruoyi-vue-plus`
  - Post-freeze untouched blind holdouts: `jeecg-boot` (Java+Vue3), `netflix-dispatch` (Python FastAPI), `vue-pure-admin` (Vue3+Pinia)

Methodological guarantees (Schema v3):
1. Symmetric top-k truncation (`k = 10, 20, 38, 71`): every ranked predictor outputs an ordered list and is strictly
   truncated to `ordered[:k]` (`maxPredictedFiles <= k` on both sides).
2. Strict separation of Static vs History-Augmented signals:
   - Static-only comparison (0 Git history): `untyped_import_2hop_connectivity`, `codebase_memory_mcp_native_calls_2hop`,
     `codebase_memory_mcp_2hop_connectivity`, and `cotouch_static` (`RRF(Typed-PPR, Smart-BFS)`).
   - Past-history-augmented comparison (chronological online temporal split; strictly commits older than test commit):
     `import_2hop_plus_evo` vs `cotouch_hybrid` (`RRF(Past-Git-Evo, Typed-PPR, Smart-BFS)`).
3. Tangled-commit stratification (Herzig & Zeller, MSR 2013): reports both overall `2..25`-file commit metrics and
   focused `2..10`-file logical co-change metrics alongside `11..25`-file sweeping commits.
4. Both native `trace_path(mode="calls")` semantics AND full exported structural graph evaluation for `codebase-memory-mcp`.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from cotouch import __version__  # noqa: E402
from cotouch.brief import MAX_PINNED_BYPASS, compose_delivered_brief_tiers  # noqa: E402
from cotouch.cache import cache_path, file_records_cache_path  # noqa: E402
from cotouch.cli import _ctx  # noqa: E402
from cotouch.common import _git, read_text  # noqa: E402
from cotouch.eval import DEFAULT_EVAL_EXTS, classify_role  # noqa: E402
from cotouch.evo import build_online_evo_rankings, rrf_fuse  # noqa: E402
from cotouch.query import build_traversal_index, expand_smart_bfs, rank_coupled_files, run_writers_query  # noqa: E402
from cotouch.scan import build_code_graph_payload, is_production_source, scan  # noqa: E402
from cotouch.watermark import is_monitored_path  # noqa: E402

BUDGET_KS = (10, 20, 38, 71)

PRESET_REPOS: dict[str, dict[str, Any]] = {
    "ruoyi-vue-pro": {
        "clone_url": "https://github.com/YunaiV/ruoyi-vue-pro.git",
        "commit": "8a508568ae57887b5cd45ccc9485561343200459",
        "stack": "java-spring-mybatis",
        "tables": ["pay_order", "trade_order", "pay_refund"],
        "split": "development-benchmark",
    },
    "mall": {
        "clone_url": "https://github.com/macrozheng/mall.git",
        "commit": "dcaa93b3150352e5044708d7211b5bed0af4509f",
        "stack": "java-spring-mybatis-xml",
        "tables": ["oms_order", "pms_sku_stock", "sms_coupon_history"],
        "split": "development-benchmark",
    },
    "ruoyi-vue-plus": {
        "clone_url": "https://github.com/dromara/RuoYi-Vue-Plus.git",
        "commit": "835246ebeb7b70ee9b5c9b8dd20c935f736be4d2",
        "stack": "java-spring-mybatisplus-custom-base",
        "tables": ["sys_oss", "sys_oper_log", "sys_user"],
        "split": "development-benchmark",
    },
    "jeecg-boot": {
        "clone_url": "https://github.com/jeecgboot/JeecgBoot.git",
        "commit": "909c80430912d03b9ebd090b64919a3e187cf183",
        "stack": "java-spring-mybatisplus-vue3-monorepo",
        "tables": [],
        "split": "blind-at-v28-reevaluated-v29",
    },
    "netflix-dispatch": {
        "clone_url": "https://github.com/Netflix/dispatch.git",
        "commit": "dd2837e82a0bf5565b1b4b4b91ea30b7262d4061",
        "stack": "python-fastapi-sqlalchemy-vue",
        "tables": [],
        "split": "blind-at-v28-reevaluated-v29",
    },
    "vue-pure-admin": {
        "clone_url": "https://github.com/pure-admin/vue-pure-admin.git",
        "commit": "02d4399d7c0f61f78c3d781a2936474eb227cf3f",
        "stack": "frontend-vue3-pinia-typescript",
        "tables": [],
        "split": "blind-at-v28-reevaluated-v29",
    },
    "eladmin": {
        "clone_url": "https://github.com/elunez/eladmin.git",
        "commit": "6d7cddc64178ad1e2574a5f8c57d1fee31620b1d",
        "stack": "java-spring-jpa-redis-rbac",
        "tables": ["sys_user", "sys_menu", "sys_role"],
        "split": "untouched-blind-holdout-v29",
    },
}

_ROLE_SUFFIX_RE = re.compile(
    r"(?:UpdateServiceImpl|QueryServiceImpl|ServiceImpl|ServiceSupport|Service|"
    r"AdminController|AppController|Controller|BaseMapper|Mapper|Repository|Dao|"
    r"SaveReqVO|CreateReqVO|UpdateReqVO|PageReqVO|ExportReqVO|ReqVO|RespVO|RespDTO|ReqDTO|DTO|VO|Bo|Vo|Param|"
    r"Convert|Converter|DO|PO|Entity|Job|Task|Receiver|Handler|Consumer|Listener|Producer|Enum|Enums|Constants|Utils|Util)$"
)
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")

_CBM_STRUCTURAL_EDGES = {
    "CALLS", "USAGE", "IMPORTS", "IMPLEMENTS", "INHERITS", "OVERRIDE",
    "WRITES", "HANDLES", "DECORATES", "CALL_REFERENCE", "DEPENDS_ON", "CONFIGURES",
    "HTTP_CALLS", "ASYNC_CALLS", "REFERENCES_FILE",
}
_CBM_NATIVE_CALL_EDGES = {"CALLS", "CALL_REFERENCE", "ASYNC_CALLS", "HTTP_CALLS"}


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))
    return float(s[idx])


def prepare_checkout(clone_url: str, repo_dir: str, commit: str) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if repo_dir:
        target = Path(repo_dir).resolve()
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="dgb_")
        target = Path(tmp_ctx.name) / "r"
    if not (target / ".git").exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "-c", "core.longpaths=true", "clone", "--filter=blob:none", "--no-tags", clone_url, str(target)],
            check=True,
        )
    if commit:
        cur = _git(target, "rev-parse", "HEAD").stdout.strip()
        if not cur.startswith(commit):
            subprocess.run(["git", "-C", str(target), "-c", "core.longpaths=true", "fetch", "--depth=1500", "origin", commit], check=False)
            subprocess.run(["git", "-C", str(target), "-c", "core.longpaths=true", "checkout", "-q", commit], check=True)
    return target, tmp_ctx


def collect_commits(
    root: Path,
    prof: dict[str, Any],
    min_files: int,
    max_files: int,
    max_commits: int,
) -> list[tuple[str, str, list[str]]]:
    exts = {e.lower() for e in DEFAULT_EVAL_EXTS}
    proc = _git(
        root, "log", "--no-merges", "--no-renames", "--name-only",
        "--format=@@%H|%cI", f"-n{max_commits * 10}",
    )
    raw: list[tuple[str, str, set[str]]] = []
    cur_sha, cur_ts, cur_files = "", "", set()
    for ln in proc.stdout.splitlines():
        if ln.startswith("@@"):
            if cur_sha:
                raw.append((cur_sha, cur_ts, cur_files))
            cur_sha, _, cur_ts = ln[2:].strip().partition("|")
            cur_files = set()
        else:
            rel = ln.strip()
            if not rel:
                continue
            ext = "." + rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
            if ext in exts and is_production_source(rel) and is_monitored_path(rel, prof) and (root / rel).is_file():
                cur_files.add(rel)
    if cur_sha:
        raw.append((cur_sha, cur_ts, cur_files))

    selected: list[tuple[str, str, list[str]]] = []
    for sha, ts, fset in raw:
        if min_files <= len(fset) <= max_files:
            selected.append((sha, ts, sorted(fset)))
            if len(selected) >= max_commits:
                break
    return selected


def rank_weighted_2hop_connectivity(
    file_adj: dict[str, dict[str, int]],
    file_deg: dict[str, int],
    seed_file: str,
) -> list[str]:
    """Steelmanned 2-hop graph ranking by Adamic-Adar multi-path connectivity (no alphabetical truncation)."""
    hop1_map = file_adj.get(seed_file)
    if not hop1_map:
        return []
    hop1_set = set(hop1_map.keys()) - {seed_file}
    if not hop1_set:
        return []

    inv_log_deg = {u: 1.0 / math.log(2.0 + file_deg.get(u, 1)) for u in hop1_set}

    hop1_scored: list[tuple[float, int, int, str]] = []
    for u in hop1_set:
        w_su = hop1_map[u]
        u_nbs = file_adj.get(u, {})
        shared = hop1_set.intersection(u_nbs.keys())
        tri_bonus = sum(inv_log_deg[z] for z in shared)
        score1 = (1.0 + 0.5 * math.log1p(w_su) + 0.5 * tri_bonus) * inv_log_deg[u]
        hop1_scored.append((-score1, -len(shared), file_deg.get(u, 1), u))
    hop1_scored.sort()
    ordered = [u for _, _, _, u in hop1_scored]

    excluded = hop1_set | {seed_file}
    hop2_aa: dict[str, float] = collections.defaultdict(float)
    hop2_paths: dict[str, int] = collections.Counter()
    for u in hop1_set:
        w_su = hop1_map[u]
        base_u = inv_log_deg[u]
        for v, w_uv in file_adj.get(u, {}).items():
            if v in excluded:
                continue
            hop2_paths[v] += 1
            hop2_aa[v] += (1.0 + 0.5 * math.log1p(min(w_su, w_uv))) * base_u

    hop2_scored: list[tuple[float, int, int, str]] = []
    for v, aa in hop2_aa.items():
        dv = file_deg.get(v, 1)
        score2 = aa / math.sqrt(math.log(2.0 + dv))
        hop2_scored.append((-score2, -hop2_paths[v], dv, v))
    hop2_scored.sort()
    ordered.extend(v for _, _, _, v in hop2_scored)
    return ordered


def rank_native_call_trace_2hop(
    call_adj: dict[str, dict[str, int]],
    seed_file: str,
) -> list[str]:
    """Exact file-level projection of codebase-memory-mcp's native `trace_path(mode='calls', direction='both', depth=2)`:
    orders Hop-1 callers/callees by call-site multiplicity, followed by Hop-2 callers/callees by path count.
    """
    hop1 = call_adj.get(seed_file)
    if not hop1:
        return []
    h1_files = [u for u, _ in sorted(hop1.items(), key=lambda kv: (-kv[1], kv[0])) if u != seed_file]
    excl = set(h1_files) | {seed_file}
    h2_counts: collections.Counter[str] = collections.Counter()
    for u in h1_files:
        for v, w in call_adj.get(u, {}).items():
            if v not in excl:
                h2_counts[v] += w
    h2_files = [v for v, _ in sorted(h2_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return h1_files + h2_files


def _resolve_cbm_command(cbm_pythonpath: str = "") -> tuple[list[str], dict[str, str]]:
    env = dict(os.environ)
    if cbm_pythonpath:
        env["PYTHONPATH"] = cbm_pythonpath + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    exe = shutil.which("codebase-memory-mcp", path=env.get("PATH"))
    if exe:
        return [exe], env
    probe = subprocess.run(
        [sys.executable, "-m", "codebase_memory_mcp", "--version"],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if probe.returncode == 0:
        return [sys.executable, "-m", "codebase_memory_mcp"], env

    pkg_dir = Path(tempfile.gettempdir()) / "dg_bench_cbm_pkg"
    if not (pkg_dir / "codebase_memory_mcp").exists():
        pkg_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--target", str(pkg_dir), "codebase-memory-mcp==0.12.1"],
            check=True,
        )
    env["PYTHONPATH"] = str(pkg_dir) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return [sys.executable, "-m", "codebase_memory_mcp"], env


def extract_codebase_memory_graph(
    root: Path,
    prod_set: set[str],
    cbm_pythonpath: str = "",
    cbm_mode: str = "auto",
) -> dict[str, Any]:
    """Run real `codebase-memory-mcp` over MCP stdio, extract both its native call-trace graph and full structural graph."""
    resolved_mode = ("fast" if len(prod_set) > 2000 else "full") if cbm_mode == "auto" else cbm_mode
    cmd, env = _resolve_cbm_command(cbm_pythonpath)
    proj_name = f"dg_bench_{root.name}_{os.getpid()}"
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    req_id = 0

    def rpc(method: str, params: dict[str, Any] | None = None, notify: bool = False) -> dict[str, Any]:
        nonlocal req_id
        assert proc.stdin is not None and proc.stdout is not None
        if notify:
            msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                msg["params"] = params
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            return {}
        req_id += 1
        cur_id = req_id
        msg = {"jsonrpc": "2.0", "id": cur_id, "method": method, "params": params or {}}
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        while True:
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError(f"codebase-memory-mcp EOF waiting for id={cur_id} ({method})")
            line = line.strip()
            if not line.startswith("{"):
                continue
            obj = json.loads(line)
            if obj.get("id") == cur_id:
                if "error" in obj:
                    raise RuntimeError(f"codebase-memory-mcp RPC error: {obj['error']}")
                res = obj.get("result") or {}
                if "structuredContent" in res:
                    return res["structuredContent"]
                txt_items = res.get("content") or []
                if txt_items and isinstance(txt_items[0], dict) and txt_items[0].get("text"):
                    try:
                        return json.loads(txt_items[0]["text"])
                    except json.JSONDecodeError:
                        return {"rawText": txt_items[0]["text"]}
                return res

    ver_proc = subprocess.run([*cmd, "--version"], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    cbm_version = ver_proc.stdout.strip() or "codebase-memory-mcp"

    try:
        rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "cotouch-benchmark", "version": __version__},
        })
        rpc("notifications/initialized", notify=True)

        t0 = time.perf_counter()
        rpc("tools/call", {
            "name": "index_repository",
            "arguments": {"repo_path": str(root), "name": proj_name, "mode": resolved_mode},
        })
        index_sec = round(time.perf_counter() - t0, 3)

        schema = rpc("tools/call", {
            "name": "get_graph_schema",
            "arguments": {"project": proj_name, "format": "json"},
        })

        tbl_in = rpc("tools/call", {
            "name": "query_graph",
            "arguments": {
                "project": proj_name,
                "query": "MATCH (a)-[r]->(t:Table) RETURN labels(a), type(r), count(*)",
                "format": "json",
                "max_rows": 100,
            },
        })
        tbl_out = rpc("tools/call", {
            "name": "query_graph",
            "arguments": {
                "project": proj_name,
                "query": "MATCH (t:Table)-[r]->(b) RETURN type(r), labels(b), count(*)",
                "format": "json",
                "max_rows": 100,
            },
        })
        code_to_table_edges = 0
        for row in (tbl_in.get("rows") or []):
            lbls = str(row[0])
            if not any(tag in lbls for tag in ('"File"', '"Module"', '"Folder"')):
                code_to_table_edges += int(row[2])
        for row in (tbl_out.get("rows") or []):
            code_to_table_edges += int(row[2])

        file_adj: dict[str, dict[str, int]] = collections.defaultdict(lambda: collections.Counter())
        call_adj: dict[str, dict[str, int]] = collections.defaultdict(lambda: collections.Counter())
        edge_type_totals: collections.Counter[str] = collections.Counter()
        present_edge_types = [
            str(et["type"]) for et in (schema.get("edge_types") or [])
            if str(et.get("type")) in _CBM_STRUCTURAL_EDGES and int(et.get("count") or 0) > 0
        ]
        present_labels = [
            str(nl["label"]) for nl in (schema.get("node_labels") or [])
            if int(nl.get("count") or 0) > 0
        ]

        def _ingest_query(cypher: str, rtype: str) -> bool:
            offset = 0
            page_size = 90000
            while True:
                page = rpc("tools/call", {
                    "name": "query_graph",
                    "arguments": {
                        "project": proj_name,
                        "query": cypher,
                        "format": "json",
                        "max_rows": page_size,
                        "offset": offset,
                        "max_output_tokens": 1000000,
                    },
                })
                if "error" in page:
                    if "100k rows" in str(page["error"]):
                        return False
                    raise RuntimeError(f"codebase-memory-mcp query_graph error on `{cypher}`: {page['error']}")
                rows = page.get("rows") or []
                for r0, r1, cnt_s in rows:
                    if not r0 or not r1 or r0 == r1:
                        continue
                    f0 = str(r0).replace("\\", "/").lstrip("./")
                    f1 = str(r1).replace("\\", "/").lstrip("./")
                    if f0 != f1 and f0 in prod_set and f1 in prod_set:
                        w = int(cnt_s)
                        file_adj[f0][f1] += w
                        file_adj[f1][f0] += w
                        if rtype in _CBM_NATIVE_CALL_EDGES:
                            call_adj[f0][f1] += w
                            call_adj[f1][f0] += w
                        edge_type_totals[rtype] += w
                returned = int(page.get("returned") or len(rows))
                if not page.get("has_more") or returned <= 0:
                    break
                offset += returned
            return True

        for rtype in present_edge_types:
            ok = _ingest_query(f"MATCH (a)-[r:{rtype}]->(b) RETURN a.file_path, b.file_path, count(*)", rtype)
            if not ok:
                for lbl in present_labels:
                    ok_lbl = _ingest_query(f"MATCH (a:{lbl})-[r:{rtype}]->(b) RETURN a.file_path, b.file_path, count(*)", rtype)
                    if not ok_lbl:
                        raise RuntimeError(f"codebase-memory-mcp exceeded 100k rows even sharded by label {lbl} on {rtype}")

        file_deg = {f: len(nbs) for f, nbs in file_adj.items()}
        return {
            "version": cbm_version,
            "indexMode": resolved_mode,
            "indexModeNote": (
                "mode='fast' skips quadratic TF-IDF SIMILAR_TO doc similarity on >2,000-file repos (full mode exceeded 135s on ruoyi-vue-pro) "
                "while building the complete Tree-sitter structural graph; both native call-trace (`trace_path(mode='calls')` projection) "
                "and full structural graph Adamic-Adar rankings are reported."
            ),
            "indexSeconds": index_sec,
            "monitoredCrossFileStructuralEdges": sum(edge_type_totals.values()),
            "structuralEdgeBreakdown": dict(edge_type_totals.most_common()),
            "codeToDatabaseTableEdges": code_to_table_edges,
            "tableWriteAuditNote": (
                "0 edges between application classes/methods/XML and database Table nodes; "
                "WRITES edges in codebase-memory-mcp only track in-memory class Field assignments."
                if code_to_table_edges == 0 else f"{code_to_table_edges} code-to-table edges found"
            ),
            "fileAdj": file_adj,
            "fileDeg": file_deg,
            "callAdj": call_adj,
        }
    finally:
        try:
            rpc("tools/call", {"name": "delete_project", "arguments": {"project": proj_name}})
        except Exception:
            pass
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def _summarize_predictions(
    preds_by_instance: dict[tuple[str, str], set[str]],
    commits: list[tuple[str, str, list[str]]],
    include_roles: bool = False,
) -> tuple[dict[str, Any], collections.Counter[str]]:
    recalls: list[float] = []
    commit_recalls: list[float] = []
    precs: list[float] = []
    sizes: list[int] = []
    non_empty = 0
    any_hit = 0
    seed_count = 0
    role_hits: collections.Counter[str] = collections.Counter()

    for sha, _, files in commits:
        fset = set(files)
        c_recs: list[float] = []
        for s in files:
            seed_count += 1
            others = fset - {s}
            p = preds_by_instance.get((sha, s), set())
            inter = p & others
            if p:
                non_empty += 1
            if inter:
                any_hit += 1
            r_val = len(inter) / len(others)
            recalls.append(r_val)
            c_recs.append(r_val)
            precs.append(len(inter) / len(p) if p else 0.0)
            sizes.append(len(p))
            if include_roles:
                for hit_f in inter:
                    role_hits[classify_role(hit_f)] += 1
        if c_recs:
            commit_recalls.append(statistics.mean(c_recs))

    mr = statistics.mean(recalls) if recalls else 0.0
    mp = statistics.mean(precs) if precs else 0.0
    f1 = (2 * mr * mp / (mr + mp)) if (mr + mp) > 0 else 0.0
    summary = {
        "meanRecall": round(mr, 4),
        "commitMacroRecall": round(statistics.mean(commit_recalls), 4) if commit_recalls else 0.0,
        "medianRecall": round(float(statistics.median(recalls)), 4) if recalls else 0.0,
        "meanPrecision": round(mp, 4),
        "f1FromMeans": round(f1, 4),
        "atLeastOneHitRate": round(any_hit / max(1, seed_count), 4),
        "emptyPredictionRate": round(1.0 - (non_empty / max(1, seed_count)), 4),
        "medianPredictedFiles": round(float(statistics.median(sizes)), 1) if sizes else 0.0,
        "p90PredictedFiles": round(_pct([float(x) for x in sizes], 0.9), 1),
        "maxPredictedFiles": max(sizes) if sizes else 0,
    }
    return summary, role_hits


def run_benchmark(
    root: Path,
    max_commits: int = 300,
    min_files: int = 2,
    max_files: int = 25,
    writer_tables: list[str] | None = None,
    repo_label: str = "",
    stack_label: str = "",
    split_label: str = "public-benchmark",
    with_cbm: bool = False,
    cbm_pythonpath: str = "",
    cbm_mode: str = "auto",
) -> dict[str, Any]:
    ns = argparse.Namespace(root=str(root), graph_dir="docs/cotouch", repo=[])
    _, gdir, prof, sib = _ctx(ns, required=False)

    head_proc = _git(root, "log", "-n", "1", "--format=%H|%cI|%s")
    head_sha, _, rest = head_proc.stdout.strip().partition("|")
    head_ts, _, head_subj = rest.partition("|")

    # 1. Clean any prior scan cache so cold scan + warm cache hit are 100% reproducible
    cache_path(root).unlink(missing_ok=True)
    file_records_cache_path(root).unlink(missing_ok=True)

    t0 = time.perf_counter()
    inv = scan(root, prof, sib, use_cache=True)
    cold_scan_sec = round(time.perf_counter() - t0, 3)

    t1 = time.perf_counter()
    inv_warm = scan(root, prof, sib, use_cache=True)
    warm_scan_sec = round(time.perf_counter() - t1, 3)
    warm_cache_hit = bool(inv_warm.get("cacheHit", False))

    # 2. Collect monitored production files & historical multi-file commits
    exts = {e.lower() for e in DEFAULT_EVAL_EXTS}
    prod_files = [
        r for r in inv["primaryRels"]
        if ("." in r and "." + r.rsplit(".", 1)[-1].lower() in exts)
        and is_production_source(r)
        and is_monitored_path(r, prof)
    ]
    prod_set = set(prod_files)
    commits = collect_commits(root, prof, min_files=min_files, max_files=max_files, max_commits=max_commits)
    test_shas = {sha for sha, _, _ in commits}
    unique_seeds = sorted({s for _, _, files in commits for s in files})

    # 3. Build online strictly-past evolutionary co-change rankings (0 future leakage)
    t_evo0 = time.perf_counter()
    online_evo = build_online_evo_rankings(root, test_shas, prod_set, max_commit_files=30)
    evo_mine_sec = round(time.perf_counter() - t_evo0, 3)

    # 4. Build lexical / grep indexes
    by_dir: dict[str, set[str]] = collections.defaultdict(set)
    for r in prod_files:
        by_dir[str(Path(r).parent.as_posix())].add(r)

    stem_mentions: dict[str, set[str]] = collections.defaultdict(set)
    file_stems: dict[str, str] = {}
    by_domain_core: dict[str, set[str]] = collections.defaultdict(set)
    for r in prod_files:
        st = Path(r).stem
        if st in ("index", "__init__", "main", "types", "utils", "common"):
            search_tok = f"{Path(r).parent.name}/{st}"
        else:
            search_tok = st
        file_stems[r] = search_tok
        core = _ROLE_SUFFIX_RE.sub("", st)
        if core.startswith("App") and len(core) > 6:
            by_domain_core[core[3:].lower()].add(r)
        if len(core) >= 4 and core.lower() not in ("index", "base", "main", "common", "utils"):
            by_domain_core[core.lower()].add(r)
        txt = read_text(root / r)
        for tok in set(_IDENT_RE.findall(txt)):
            stem_mentions[tok].add(r)

    # 5. Build file-level weighted untyped import graph (ALL code-level import/inheritance edges)
    nodes = dict(inv.get("entityNodes") or {})
    ent_to_file: dict[str, str] = {}
    file_to_ents: dict[str, list[str]] = collections.defaultdict(list)
    for ent, meta in nodes.items():
        f = meta.get("file", "")
        if f in prod_set and not ent.startswith("fe:"):
            ent_to_file[ent] = f
            file_to_ents[f].append(ent)

    code_import_relations = {
        "DEPENDS_ON", "IMPLEMENTS", "CALLS_REPO", "CALLS_REPO_WRITE", "MANAGES_ENTITY",
        "USES_CONTRACT", "USES_ENTITY", "USES_CONVERT", "USES_ENUM", "USES_CONSTANTS", "FE_IMPORTS",
    }
    import_file_adj: dict[str, dict[str, int]] = collections.defaultdict(lambda: collections.Counter())
    for e in inv["edges"]:
        if e["relation"] in code_import_relations:
            s_ent, t_ent = e["source"], e["target"]
            if not s_ent.startswith(("db:", "api:", "route:", "state:")) and not t_ent.startswith(("db:", "api:", "route:", "state:")):
                fs, ft = ent_to_file.get(s_ent), ent_to_file.get(t_ent)
                if fs and ft and fs != ft:
                    import_file_adj[fs][ft] += 1
                    import_file_adj[ft][fs] += 1
    import_file_deg = {f: len(nbs) for f, nbs in import_file_adj.items()}

    # 6. Optional real external competitor: `codebase-memory-mcp`
    cbm_meta: dict[str, Any] | None = None
    if with_cbm:
        cbm_meta = extract_codebase_memory_graph(root, prod_set, cbm_pythonpath=cbm_pythonpath, cbm_mode=cbm_mode)

    # 7. Precompute code-graph writer channels + per-unique-seed static rankings once
    cg_payload = build_code_graph_payload(inv)
    impl_to_ifaces_all: dict[str, list[str]] = {}
    all_table_names: set[str] = set(cg_payload.get("tables") or {})
    all_store_names: set[str] = set(cg_payload.get("feStores") or {})
    ent_direct_tables: dict[str, set[str]] = collections.defaultdict(set)
    ent_direct_stores: dict[str, set[str]] = collections.defaultdict(set)
    for edge in cg_payload.get("edges", []):
        if edge["relation"] == "IMPLEMENTS":
            impl_to_ifaces_all.setdefault(edge["source"], []).append(edge["target"])
        tgt = edge["target"]
        if tgt.startswith("db:table:"):
            tn = tgt[9:]
            all_table_names.add(tn)
            ent_direct_tables[edge["source"]].add(tn)
        elif tgt.startswith("state:store:"):
            sn = tgt[12:]
            all_store_names.add(sn)
            ent_direct_stores[edge["source"]].add(sn)

    writers_by_table: dict[str, dict[str, Any]] = {}
    writers_by_store: dict[str, dict[str, Any]] = {}

    def _deliver_brief(bundle: dict[str, Any], starts: list[str], seed_file: str, base_order: list[str]) -> dict[str, Any]:
        if not starts:
            return {"mustCheck": [], "extended": [], "deliveredRankedFiles": base_order}
        t_set = set(bundle.get("touchedTables") or ())
        s_set = set(bundle.get("touchedStores") or ())
        seed_and_h1 = set(starts) | {it["entity"] for it in bundle.get("mustCheck", []) if it.get("hop", 9) <= 1}
        for se in seed_and_h1:
            t_set.update(ent_direct_tables.get(se, ()))
            s_set.update(ent_direct_stores.get(se, ()))
        tws: list[dict[str, Any]] = []
        for t in sorted(t_set)[:6]:
            if t not in writers_by_table:
                writers_by_table[t] = run_writers_query(gdir, prof, f"db:table:{t}", cg_payload)
            tws.append(writers_by_table[t])
        sws: list[dict[str, Any]] = []
        for s in sorted(s_set)[:6]:
            if s not in writers_by_store:
                writers_by_store[s] = run_writers_query(gdir, prof, f"state:store:{s}", cg_payload)
            sws.append(writers_by_store[s])
        return compose_delivered_brief_tiers(
            ranked_bundle=bundle,
            seed_entities=starts,
            seed_files={seed_file},
            t_idx=t_idx_full,
            cg=cg_payload,
            table_writers=tws,
            store_writers=sws,
            base_ranked_files=base_order,
            must_limit=10,
            extended_limit=20,
            max_pinned_bypasses=MAX_PINNED_BYPASS,
            impl_to_ifaces=impl_to_ifaces_all,
        )

    t_idx_full = build_traversal_index({"nodes": nodes, "edges": inv["edges"]})
    static_seed_cache: dict[str, dict[str, Any]] = {}
    for seed in unique_seeds:
        s_dir = str(Path(seed).parent.as_posix())
        st_tok = file_stems.get(seed, Path(seed).stem)
        raw_stem = Path(seed).stem
        core = _ROLE_SUFFIX_RE.sub("", raw_stem)
        if core.startswith("App") and len(core) > 6:
            core_keys = {core.lower(), core[3:].lower()}
        else:
            core_keys = {core.lower()} if (len(core) >= 4 and core.lower() not in ("index", "base", "main", "common", "utils")) else set()

        p_dir = by_dir.get(s_dir, set()) - {seed}
        p_rg = (stem_mentions.get(st_tok, set()) - {seed}) if "/" not in st_tok else set()
        p_fd = (set().union(*(by_domain_core.get(ck, set()) for ck in core_keys)) if core_keys else set()) - {seed}

        imp_conn_order = rank_weighted_2hop_connectivity(import_file_adj, import_file_deg, seed)
        starts = file_to_ents.get(seed, [])
        dg_static_bundle = rank_coupled_files(
            t_idx_full, starts, seed_files={seed}, evo_partners=None, allowed_files=prod_set,
        ) if starts else {"staticRankedFiles": [], "mustCheck": [], "extended": [], "touchedTables": [], "touchedStores": []}
        dg_static_delivered = _deliver_brief(dg_static_bundle, starts, seed, dg_static_bundle["staticRankedFiles"])

        # Legacy v2.7 BFS-only list for transparent ablation
        if starts:
            seen_bfs = expand_smart_bfs(t_idx_full, starts, depth=2)
            bfs_only_order: list[str] = []
            seen_bf = {seed}
            for ent in seen_bfs:
                f = ent_to_file.get(ent)
                if f and f not in seen_bf:
                    seen_bf.add(f)
                    bfs_only_order.append(f)
        else:
            bfs_only_order = []

        entry: dict[str, Any] = {
            "same_dir": p_dir,
            "exact_grep_rg": p_rg,
            "domain_stem_fd": p_fd,
            "imp_conn": imp_conn_order,
            "dg_bfs_v27": bfs_only_order,
            "dg_static_bundle": dg_static_bundle,
            "dg_static": dg_static_bundle["staticRankedFiles"],
            "dg_static_delivered": dg_static_delivered["deliveredRankedFiles"],
            "dg_static_tiered": {x["file"] for x in (dg_static_bundle["mustCheck"] + dg_static_bundle["extended"])},
            "dg_static_delivered_tiered": {x["file"] for x in (dg_static_delivered["mustCheck"] + dg_static_delivered["extended"])},
        }
        if cbm_meta is not None:
            entry["cbm_conn"] = rank_weighted_2hop_connectivity(cbm_meta["fileAdj"], cbm_meta["fileDeg"], seed)
            entry["cbm_native_calls"] = rank_native_call_trace_2hop(cbm_meta["callAdj"], seed)
        static_seed_cache[seed] = entry

    # 8. Build per-(commit, seed) ranked & natural predictions (needed so online past-only Git Evo is 100% leak-free)
    ranked_inst: dict[str, dict[tuple[str, str], list[str]]] = collections.defaultdict(dict)
    natural_inst: dict[str, dict[tuple[str, str], set[str]]] = collections.defaultdict(dict)

    for sha, _, files in commits:
        for s in files:
            key = (sha, s)
            sc = static_seed_cache[s]
            starts = file_to_ents.get(s, [])
            past_evo = online_evo.get(key, [])
            evo_only_files = [f for f, _, _, _ in past_evo]

            if starts:
                if past_evo:
                    dg_hyb_bundle = rank_coupled_files(
                        t_idx_full, starts, seed_files={s}, evo_partners=past_evo,
                        allowed_files=prod_set, precomputed_static=sc["dg_static_bundle"],
                    )
                    dg_hyb_order = dg_hyb_bundle["hybridRankedFiles"]
                    dg_hyb_tiered = {x["file"] for x in (dg_hyb_bundle["mustCheck"] + dg_hyb_bundle["extended"])}
                    dg_hyb_deliv = _deliver_brief(dg_hyb_bundle, starts, s, dg_hyb_order)
                    dg_hyb_deliv_order = dg_hyb_deliv["deliveredRankedFiles"]
                    dg_hyb_deliv_tiered = {x["file"] for x in (dg_hyb_deliv["mustCheck"] + dg_hyb_deliv["extended"])}
                else:
                    dg_hyb_order = sc["dg_static"]
                    dg_hyb_tiered = sc["dg_static_tiered"]
                    dg_hyb_deliv_order = sc["dg_static_delivered"]
                    dg_hyb_deliv_tiered = sc["dg_static_delivered_tiered"]
            else:
                dg_hyb_order = [f for f, _ in rrf_fuse([evo_only_files], weights=[1.0])]
                dg_hyb_tiered = {f for f, _, cnt, _ in past_evo[:15] if cnt >= 2}
                dg_hyb_deliv_order = dg_hyb_order
                dg_hyb_deliv_tiered = dg_hyb_tiered

            imp_plus_evo = (
                [f for f, _ in rrf_fuse([evo_only_files, sc["imp_conn"]], weights=[1.0, 1.0])]
                if evo_only_files else sc["imp_conn"]
            )

            ranked_inst["untyped_import_2hop_connectivity"][key] = sc["imp_conn"]
            if cbm_meta is not None:
                ranked_inst["codebase_memory_mcp_native_calls_2hop"][key] = sc["cbm_native_calls"]
                ranked_inst["codebase_memory_mcp_2hop_connectivity"][key] = sc["cbm_conn"]
            ranked_inst["cotouch_v27_bfs_only"][key] = sc["dg_bfs_v27"]
            ranked_inst["cotouch_static"][key] = sc["dg_static"]
            ranked_inst["cotouch_delivered_brief_static"][key] = sc["dg_static_delivered"]
            ranked_inst["import_2hop_plus_evo"][key] = imp_plus_evo
            ranked_inst["cotouch_hybrid"][key] = dg_hyb_order
            ranked_inst["cotouch_delivered_brief_hybrid"][key] = dg_hyb_deliv_order

            natural_inst["same_dir"][key] = sc["same_dir"]
            natural_inst["exact_grep_rg"][key] = sc["exact_grep_rg"]
            natural_inst["domain_stem_fd"][key] = sc["domain_stem_fd"]
            natural_inst["untyped_import_2hop_uncapped"][key] = set(sc["imp_conn"])
            if cbm_meta is not None:
                natural_inst["codebase_memory_mcp_2hop_uncapped"][key] = set(sc["cbm_conn"])
            natural_inst["cotouch_static_tiered"][key] = sc["dg_static_tiered"]
            natural_inst["cotouch_delivered_brief_static_tiered"][key] = sc["dg_static_delivered_tiered"]
            natural_inst["cotouch_hybrid_tiered"][key] = dg_hyb_tiered
            natural_inst["cotouch_delivered_brief_tiered"][key] = dg_hyb_deliv_tiered

    # 9. Symmetric Top-k Curve (`k = 10, 20, 38, 71`) across ALL commits AND stratified by focused (2..10) vs sweeping (11..25)
    ranked_names = [
        "untyped_import_2hop_connectivity",
        *(["codebase_memory_mcp_native_calls_2hop", "codebase_memory_mcp_2hop_connectivity"] if cbm_meta is not None else []),
        "cotouch_v27_bfs_only",
        "cotouch_static",
        "cotouch_delivered_brief_static",
        "import_2hop_plus_evo",
        "cotouch_hybrid",
        "cotouch_delivered_brief_hybrid",
    ]

    def _compute_curve(sub_commits: list[tuple[str, str, list[str]]]) -> dict[str, dict[str, Any]]:
        curve: dict[str, dict[str, Any]] = {}
        sub_keys = [(sha, s) for sha, _, fs in sub_commits for s in fs]
        for k in BUDGET_KS:
            k_key = f"k={k}"
            curve[k_key] = {}
            for rname in ranked_names:
                rmap = ranked_inst[rname]
                trunc = {ik: set(rmap[ik][:k]) for ik in sub_keys}
                summ, _ = _summarize_predictions(trunc, sub_commits, include_roles=False)
                curve[k_key][rname] = summ
        return curve

    budget_curve_all = _compute_curve(commits)
    focused_commits = [c for c in commits if len(c[2]) <= 10]
    sweeping_commits = [c for c in commits if len(c[2]) > 10]

    # 10. Top-level natural predictors + @10/@38 snapshots + role breakdown
    all_keys = [(sha, s) for sha, _, fs in commits for s in fs]
    for snap_k in (10, 38):
        natural_inst[f"untyped_import_2hop_conn_at_{snap_k}"] = {
            ik: set(ranked_inst["untyped_import_2hop_connectivity"][ik][:snap_k]) for ik in all_keys
        }
        if cbm_meta is not None:
            natural_inst[f"codebase_memory_mcp_2hop_conn_at_{snap_k}"] = {
                ik: set(ranked_inst["codebase_memory_mcp_2hop_connectivity"][ik][:snap_k]) for ik in all_keys
            }
        natural_inst[f"cotouch_static_at_{snap_k}"] = {
            ik: set(ranked_inst["cotouch_static"][ik][:snap_k]) for ik in all_keys
        }
        natural_inst[f"cotouch_delivered_brief_static_at_{snap_k}"] = {
            ik: set(ranked_inst["cotouch_delivered_brief_static"][ik][:snap_k]) for ik in all_keys
        }
        natural_inst[f"cotouch_hybrid_at_{snap_k}"] = {
            ik: set(ranked_inst["cotouch_hybrid"][ik][:snap_k]) for ik in all_keys
        }
        natural_inst[f"cotouch_delivered_brief_at_{snap_k}"] = {
            ik: set(ranked_inst["cotouch_delivered_brief_hybrid"][ik][:snap_k]) for ik in all_keys
        }

    role_totals: collections.Counter[str] = collections.Counter()
    seed_count = len(all_keys)
    for _, _, files in commits:
        fset = set(files)
        for s in files:
            for o in fset - {s}:
                role_totals[classify_role(o)] += 1

    comparison: dict[str, Any] = {}
    role_hits_by_pred: dict[str, collections.Counter[str]] = {}
    for pname, pmap in natural_inst.items():
        summ, rh = _summarize_predictions(pmap, commits, include_roles=True)
        comparison[pname] = summ
        role_hits_by_pred[pname] = rh

    role_recall_table: dict[str, Any] = {}
    role_pred_cols = [
        "exact_grep_rg",
        "untyped_import_2hop_conn_at_38",
        *(["codebase_memory_mcp_2hop_conn_at_38"] if cbm_meta is not None else []),
        "cotouch_static_at_38",
        "cotouch_hybrid_at_38",
        "cotouch_delivered_brief_at_38",
    ]
    for role, tot in sorted(role_totals.items(), key=lambda kv: -kv[1]):
        role_recall_table[role] = {
            "instances": tot,
            "recallByPredictor": {pname: round(role_hits_by_pred[pname][role] / tot, 4) for pname in role_pred_cols},
        }

    # 11. Automated Table & Frontend Store Write-Channel / Bypass Audits
    cg_payload = build_code_graph_payload(inv)
    audit_tables = list(writer_tables or [])
    if not audit_tables:
        tbl_write_counts: collections.Counter[str] = collections.Counter()
        for e in inv["edges"]:
            if e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE") and e["target"].startswith("db:table:"):
                tbl_write_counts[e["target"][9:]] += 1
        audit_tables = [t for t, _ in tbl_write_counts.most_common(4)]

    writer_audits: dict[str, Any] = {}
    for tbl in audit_tables:
        wq = run_writers_query(gdir, prof, f"db:table:{tbl}", cg_payload)
        if wq.get("found"):
            writer_audits[tbl] = {
                "mappedEntities": wq.get("mappedEntities", []),
                "normalWriterCount": len(wq.get("normalWriters", [])),
                "normalWriters": [x["entity"] for x in wq.get("normalWriters", [])],
                "bypassAndAsyncWriterCount": len(wq.get("bypassAndAsyncWriters", [])),
                "bypassAndAsyncWriters": [
                    {"entity": x["entity"], "role": x["role"], "file": x["file"], "channel": x["channel"]}
                    for x in wq.get("bypassAndAsyncWriters", [])
                ],
                "entryControllerCount": len(wq.get("entryControllers", [])),
                "entryControllers": wq.get("entryControllers", []),
            }

    store_audits: dict[str, Any] = {}
    if inv.get("feStores"):
        st_write_counts: collections.Counter[str] = collections.Counter()
        for e in inv["edges"]:
            if e["relation"] == "WRITES_STORE" and e["target"].startswith("state:store:"):
                st_write_counts[e["target"][12:]] += 1
        top_stores = [st for st, _ in st_write_counts.most_common(4)] or sorted(inv["feStores"].keys())[:3]
        for st_id in top_stores:
            sq = run_writers_query(gdir, prof, f"state:store:{st_id}", cg_payload)
            if sq.get("found"):
                store_audits[st_id] = {
                    "normalWriterCount": len(sq.get("normalWriters", [])),
                    "normalWriters": [x["entity"] for x in sq.get("normalWriters", [])],
                    "bypassAndAsyncWriterCount": len(sq.get("bypassAndAsyncWriters", [])),
                    "bypassAndAsyncWriters": [
                        {"entity": x["entity"], "file": x.get("file", ""), "channel": x.get("channel", "")}
                        for x in sq.get("bypassAndAsyncWriters", [])
                    ],
                    "readerCount": len(sq.get("readers", [])),
                }

    out_report: dict[str, Any] = {
        "benchmarkSchemaVersion": 3,
        "engineVersion": __version__,
        "evaluationSplit": split_label,
        "stack": stack_label or "auto",
        "mode": "zero-doc (0 hand-written Markdown files; 100% automated stdlib extraction)",
        "repository": {
            "name": repo_label or root.name,
            "headCommit": head_sha,
            "headTimestamp": head_ts,
            "headSubject": head_subj,
            "monitoredProductionFiles": len(prod_files),
            "endpointsExtracted": len(inv["endpoints"]),
            "feRoutesExtracted": len(inv.get("feRoutes") or {}),
            "feStoresExtracted": len(inv.get("feStores") or {}),
            "virtualStoresExtracted": sum(1 for k in inv["entityNodes"] if k.startswith("state:store:")),
            "tablesExtracted": len(inv["tables"]),
            "mapperXmlsExtracted": len(inv["mapperXmls"]),
            "methodSpansExtracted": sum(len(m.get("methodSpans") or ()) for m in inv["entityNodes"].values()),
            "eventChannelsExtracted": sum(1 for k in inv["entityNodes"] if k.startswith("event:")),
            "cacheChannelsExtracted": sum(1 for k in inv["entityNodes"] if k.startswith("cache:")),
            "lockChannelsExtracted": sum(1 for k in inv["entityNodes"] if k.startswith("lock:")),
            "permissionChannelsExtracted": sum(1 for k in inv["entityNodes"] if k.startswith("perm:")),
            "configChannelsExtracted": sum(1 for k in inv["entityNodes"] if k.startswith("config:")),
            "astBackend": inv.get("astBackend", {}).get("signature", "stdlib"),
            "entityNodesExtracted": len(inv["entityNodes"]),
            "typedEdgesExtracted": len(inv["edges"]),
            "stateHotspotsDetected": len(inv["stateHotspots"]),
        },
        "latencySeconds": {
            "coldFullScanAndCacheWrite": cold_scan_sec,
            "warmIncrementalCacheHit": warm_scan_sec,
            "warmCacheHitVerified": warm_cache_hit,
            "onlineGitHistoryReplay": evo_mine_sec,
        },
        "evaluationProtocol": {
            "commitsEvaluated": len(commits),
            "focusedCommits_2_to_10_files": len(focused_commits),
            "sweepingCommits_11_to_25_files": len(sweeping_commits),
            "seedInstances": seed_count,
            "uniqueSeedFiles": len(unique_seeds),
            "minFilesPerCommit": min_files,
            "maxFilesPerCommit": max_files,
            "budgetCurveKs": list(BUDGET_KS),
            "antiLeakage": (
                "Static predictors (`cotouch_static`, `untyped_import_2hop_connectivity`, `codebase_memory_mcp_*`) use 0 Git history. "
                "History-fused predictors (`cotouch_hybrid`, `import_2hop_plus_evo`) use strictly chronological online replay "
                "where each test commit only sees commits strictly older than itself."
            ),
        },
        "budgetCurveAtK": budget_curve_all,
        "focusedCommitsCurveAtK": _compute_curve(focused_commits) if focused_commits else {},
        "sweepingCommitsCurveAtK": _compute_curve(sweeping_commits) if sweeping_commits else {},
        "predictors": comparison,
        "recallByTargetRole": role_recall_table,
        "writeChannelAndBypassAudits": writer_audits,
        "storeWriteChannelAudits": store_audits,
    }
    if cbm_meta is not None:
        out_report["externalCompetitor"] = {
            "tool": cbm_meta["version"],
            "indexMode": cbm_meta["indexMode"],
            "indexModeNote": cbm_meta["indexModeNote"],
            "indexSeconds": cbm_meta["indexSeconds"],
            "monitoredCrossFileStructuralEdges": cbm_meta["monitoredCrossFileStructuralEdges"],
            "structuralEdgeBreakdown": cbm_meta["structuralEdgeBreakdown"],
            "codeToDatabaseTableEdges": cbm_meta["codeToDatabaseTableEdges"],
            "tableWriteAuditNote": cbm_meta["tableWriteAuditNote"],
        }
    return out_report


def main() -> int:
    ap = argparse.ArgumentParser(description="Reproducible multi-stack OSS benchmark for cotouch")
    ap.add_argument("--preset", choices=sorted(PRESET_REPOS.keys()), default="")
    ap.add_argument("--clone-url", default="https://github.com/YunaiV/ruoyi-vue-pro.git")
    ap.add_argument("--repo-dir", default="", help="reuse an existing local checkout instead of temp cloning")
    ap.add_argument("--commit", default="8a508568ae57887b5cd45ccc9485561343200459")
    ap.add_argument("--repo-name", default="")
    ap.add_argument("--stack", default="")
    ap.add_argument("--split", default="public-benchmark")
    ap.add_argument("--max-commits", type=int, default=300)
    ap.add_argument("--min-files", type=int, default=2)
    ap.add_argument("--max-files", type=int, default=25)
    ap.add_argument("--tables", nargs="*", default=None)
    ap.add_argument("--with-codebase-memory", action="store_true")
    ap.add_argument("--cbm-mode", choices=["auto", "full", "moderate", "fast"], default="auto")
    ap.add_argument("--cbm-pythonpath", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    clone_url = args.clone_url
    commit = args.commit
    tables = args.tables
    repo_name = args.repo_name
    stack_label = args.stack
    split_label = args.split
    if args.preset:
        p = PRESET_REPOS[args.preset]
        clone_url = p["clone_url"]
        commit = p["commit"]
        if tables is None:
            tables = list(p["tables"])
        if not repo_name:
            repo_name = args.preset
        if not stack_label:
            stack_label = p.get("stack", "")
        split_label = p["split"]

    repo_path, tmp_ctx = prepare_checkout(clone_url, args.repo_dir, commit)
    try:
        report = run_benchmark(
            repo_path,
            max_commits=args.max_commits,
            min_files=args.min_files,
            max_files=args.max_files,
            writer_tables=tables,
            repo_label=repo_name or (args.preset or repo_path.name),
            stack_label=stack_label,
            split_label=split_label,
            with_cbm=args.with_codebase_memory,
            cbm_pythonpath=args.cbm_pythonpath,
            cbm_mode=args.cbm_mode,
        )
    finally:
        if tmp_ctx is not None:
            shutil.rmtree(tmp_ctx.name, onerror=lambda fn, p, _: (os.chmod(p, 0o666), fn(p)))

    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8", newline="\n")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
