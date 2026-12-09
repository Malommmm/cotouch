#!/usr/bin/env python3
"""Reproducible public OSS benchmark for deep-graph (Zero-Doc Mode vs lexical/grep/import baselines).

Usage (anyone can reproduce from scratch):
  python benchmarks/run_oss_benchmark.py \\
      --clone-url https://github.com/YunaiV/ruoyi-vue-pro.git \\
      --commit 8a508568ae57887b5cd45ccc9485561343200459 \\
      --max-commits 300 \\
      --out benchmarks/results/ruoyi-vue-pro.json

Or against an existing local checkout:
  python benchmarks/run_oss_benchmark.py --repo-dir /path/to/ruoyi-vue-pro --out benchmarks/results/ruoyi-vue-pro.json
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from deep_graph import __version__  # noqa: E402
from deep_graph.cli import _ctx  # noqa: E402
from deep_graph.common import _git, read_text  # noqa: E402
from deep_graph.eval import DEFAULT_EVAL_EXTS, classify_role  # noqa: E402
from deep_graph.query import build_traversal_index, expand_smart_bfs, run_writers_query  # noqa: E402
from deep_graph.scan import build_code_graph_payload, is_production_source, scan  # noqa: E402
from deep_graph.watermark import is_monitored_path  # noqa: E402

_ROLE_SUFFIX_RE = re.compile(
    r"(?:UpdateServiceImpl|QueryServiceImpl|ServiceImpl|ServiceSupport|Service|"
    r"AdminController|AppController|Controller|BaseMapper|Mapper|Repository|Dao|"
    r"SaveReqVO|CreateReqVO|UpdateReqVO|PageReqVO|ExportReqVO|ReqVO|RespVO|RespDTO|ReqDTO|DTO|VO|"
    r"Convert|Converter|DO|PO|Entity|Job|Handler|Consumer|Listener|Producer|Enum|Enums|Constants|Utils|Util)$"
)
_IDENT_RE = re.compile(r"\b[A-Z][A-Za-z0-9_]{2,}\b")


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
        tmp_ctx = tempfile.TemporaryDirectory(prefix="dg_oss_bench_")
        target = Path(tmp_ctx.name) / "repo"
    if not (target / ".git").exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--filter=blob:none", "--no-tags", clone_url, str(target)],
            check=True,
        )
    if commit:
        cur = _git(target, "rev-parse", "HEAD").stdout.strip()
        if not cur.startswith(commit):
            subprocess.run(["git", "-C", str(target), "fetch", "--depth=1500", "origin", commit], check=False)
            subprocess.run(["git", "-C", str(target), "checkout", "-q", commit], check=True)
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
        "--format=@@%H|%cI", f"-n{max_commits * 5}",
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


def run_benchmark(
    root: Path,
    max_commits: int = 300,
    min_files: int = 2,
    max_files: int = 25,
    writer_tables: list[str] | None = None,
) -> dict[str, Any]:
    ns = argparse.Namespace(root=str(root), graph_dir="docs/deep-graph", repo=[])
    _, gdir, prof, sib = _ctx(ns, required=False)

    head_proc = _git(root, "log", "-n", "1", "--format=%H|%cI|%s")
    head_sha, _, rest = head_proc.stdout.strip().partition("|")
    head_ts, _, head_subj = rest.partition("|")

    # 1. Measure cold scan vs warm cached scan latency
    t0 = time.perf_counter()
    inv = scan(root, prof, sib, use_cache=False)
    cold_scan_sec = round(time.perf_counter() - t0, 3)

    t1 = time.perf_counter()
    _ = scan(root, prof, sib, use_cache=True)
    warm_scan_sec = round(time.perf_counter() - t1, 3)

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

    # 3. Build indexes for the 5 transparent baselines
    # (a) Same-directory index
    by_dir: dict[str, set[str]] = collections.defaultdict(set)
    for r in prod_files:
        by_dir[str(Path(r).parent.as_posix())].add(r)

    # (b) Exact symbol grep index (`rg \b<ClassName>\b` across all production files)
    stem_mentions: dict[str, set[str]] = collections.defaultdict(set)
    file_stems: dict[str, str] = {}
    by_domain_core: dict[str, set[str]] = collections.defaultdict(set)
    for r in prod_files:
        st = Path(r).stem
        file_stems[r] = st
        core = _ROLE_SUFFIX_RE.sub("", st)
        if core.startswith("App") and len(core) > 6:
            core_alt = core[3:]
            by_domain_core[core_alt.lower()].add(r)
        if len(core) >= 4:
            by_domain_core[core.lower()].add(r)
        txt = read_text(root / r)
        for tok in set(_IDENT_RE.findall(txt)):
            stem_mentions[tok].add(r)

    # (c) Steelmanned Generic AST/Import-Only Graph baselines:
    # Includes ALL code-level import/inheritance edges (Controller, Service, VO, DO, Mapper, Convert, Enum, Constants),
    # treated as uniform untyped `IMPORTS` edges — WITHOUT cross-medium SQL/XML/table/HTTP/store edges and WITHOUT
    # role-typed hub damping / interface-impl zero-hop pairing.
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
    raw_import_adj: dict[str, set[str]] = collections.defaultdict(set)
    for e in inv["edges"]:
        if e["relation"] in code_import_relations:
            s, t = e["source"], e["target"]
            if not s.startswith(("db:", "api:", "route:", "state:")) and not t.startswith(("db:", "api:", "route:", "state:")):
                raw_import_adj[s].add(t)
                raw_import_adj[t].add(s)

    def untyped_import_bfs(starts: list[str], seed_file: str, cap: int | None) -> set[str]:
        visited = set(starts)
        frontier = sorted(starts)
        ordered_files: list[str] = []
        seen_files = {seed_file}
        for _ in range(2):
            nxt: list[str] = []
            for cur in frontier:
                for nb in sorted(raw_import_adj.get(cur, ())):
                    if nb not in visited:
                        visited.add(nb)
                        nxt.append(nb)
                        f = ent_to_file.get(nb)
                        if f and f not in seen_files:
                            seen_files.add(f)
                            ordered_files.append(f)
                            if cap is not None and len(ordered_files) >= cap:
                                return set(ordered_files)
            frontier = nxt
        return set(ordered_files)

    # (d) Full deep-graph Zero-Doc Data-Contract & Table Lineage Graph
    t_idx_full = build_traversal_index({"nodes": nodes, "edges": inv["edges"]})

    caches: dict[str, dict[str, set[str]]] = {
        "same_dir": {},
        "exact_grep_rg": {},
        "domain_stem_fd": {},
        "untyped_import_2hop_budget38": {},
        "untyped_import_2hop_uncapped": {},
        "deep_graph_zero_doc_2hop": {},
    }

    def predict_all(seed: str) -> dict[str, set[str]]:
        if seed in caches["same_dir"]:
            return {k: caches[k][seed] for k in caches}
        s_dir = str(Path(seed).parent.as_posix())
        st = file_stems.get(seed, Path(seed).stem)
        core = _ROLE_SUFFIX_RE.sub("", st)
        if core.startswith("App") and len(core) > 6:
            core_keys = {core.lower(), core[3:].lower()}
        else:
            core_keys = {core.lower()} if len(core) >= 4 else set()

        p_dir = by_dir.get(s_dir, set()) - {seed}
        p_rg = (stem_mentions.get(st, set()) - {seed})
        p_fd = (set().union(*(by_domain_core.get(ck, set()) for ck in core_keys)) if core_keys else set()) - {seed}

        starts = file_to_ents.get(seed, [])
        if starts:
            p_imp_38 = untyped_import_bfs(starts, seed, cap=38)
            p_imp_all = untyped_import_bfs(starts, seed, cap=None)
            seen_dg = expand_smart_bfs(t_idx_full, starts, depth=2)
            p_dg = {ent_to_file[e] for e in seen_dg if e in ent_to_file and ent_to_file[e] != seed}
        else:
            p_imp_38, p_imp_all, p_dg = set(), set(), set()

        out = {
            "same_dir": p_dir,
            "exact_grep_rg": p_rg,
            "domain_stem_fd": p_fd,
            "untyped_import_2hop_budget38": p_imp_38,
            "untyped_import_2hop_uncapped": p_imp_all,
            "deep_graph_zero_doc_2hop": p_dg,
        }
        for k, v in out.items():
            caches[k][seed] = v
        return out

    # 4. Evaluate all 5 predictors on the exact same commits & seeds
    names = list(caches.keys())
    recalls: dict[str, list[float]] = {k: [] for k in names}
    precs: dict[str, list[float]] = {k: [] for k in names}
    sizes: dict[str, list[int]] = {k: [] for k in names}
    non_empty_hits: dict[str, int] = {k: 0 for k in names}
    any_relevant_hits: dict[str, int] = {k: 0 for k in names}
    role_totals: collections.Counter[str] = collections.Counter()
    role_hits: dict[str, collections.Counter[str]] = {k: collections.Counter() for k in names}

    seed_count = 0
    for _, _, files in commits:
        fset = set(files)
        for s in files:
            seed_count += 1
            others = fset - {s}
            preds = predict_all(s)
            for o in others:
                role_totals[classify_role(o)] += 1
            for k in names:
                p = preds[k]
                inter = p & others
                if p:
                    non_empty_hits[k] += 1
                if inter:
                    any_relevant_hits[k] += 1
                recalls[k].append(len(inter) / len(others))
                precs[k].append(len(inter) / len(p) if p else 0.0)
                sizes[k].append(len(p))
                for hit_f in inter:
                    role_hits[k][classify_role(hit_f)] += 1

    comparison: dict[str, Any] = {}
    for k in names:
        mr = statistics.mean(recalls[k]) if recalls[k] else 0.0
        mp = statistics.mean(precs[k]) if precs[k] else 0.0
        f1 = (2 * mr * mp / (mr + mp)) if (mr + mp) > 0 else 0.0
        comparison[k] = {
            "meanRecall": round(mr, 4),
            "medianRecall": round(float(statistics.median(recalls[k])), 4) if recalls[k] else 0.0,
            "meanPrecision": round(mp, 4),
            "f1FromMeans": round(f1, 4),
            "atLeastOneHitRate": round(any_relevant_hits[k] / max(1, seed_count), 4),
            "emptyPredictionRate": round(1.0 - (non_empty_hits[k] / max(1, seed_count)), 4),
            "medianPredictedFiles": round(float(statistics.median(sizes[k])), 1) if sizes[k] else 0.0,
            "p90PredictedFiles": round(_pct([float(x) for x in sizes[k]], 0.9), 1),
        }

    role_recall_table: dict[str, Any] = {}
    for role, tot in sorted(role_totals.items(), key=lambda kv: -kv[1]):
        role_recall_table[role] = {
            "instances": tot,
            "recallByPredictor": {k: round(role_hits[k][role] / tot, 4) for k in names},
        }

    # 5. Table Write-Channel & Scheduled-Job Bypass Audit Showcase
    cg_payload = build_code_graph_payload(inv)
    audit_targets = writer_tables or ["pay_order", "trade_order", "pay_refund"]
    writer_audits: dict[str, Any] = {}
    for tbl in audit_targets:
        wq = run_writers_query(gdir, prof, tbl, cg_payload)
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

    return {
        "benchmarkSchemaVersion": 1,
        "engineVersion": __version__,
        "mode": "zero-doc (0 hand-written Markdown files; 100% automated stdlib extraction)",
        "repository": {
            "name": root.name,
            "headCommit": head_sha,
            "headTimestamp": head_ts,
            "headSubject": head_subj,
            "monitoredProductionFiles": len(prod_files),
            "endpointsExtracted": len(inv["endpoints"]),
            "tablesExtracted": len(inv["tables"]),
            "mapperXmlsExtracted": len(inv["mapperXmls"]),
            "entityNodesExtracted": len(inv["entityNodes"]),
            "typedEdgesExtracted": len(inv["edges"]),
            "stateHotspotsDetected": len(inv["stateHotspots"]),
        },
        "latencySeconds": {
            "coldFullScan": cold_scan_sec,
            "warmIncrementalCacheHit": warm_scan_sec,
        },
        "evaluationProtocol": {
            "commitsEvaluated": len(commits),
            "seedInstances": seed_count,
            "minFilesPerCommit": min_files,
            "maxFilesPerCommit": max_files,
            "antiLeakage": "Zero-Doc Mode uses 0 human-written graph documents; no historical commit information is fed into scan()",
        },
        "predictors": comparison,
        "recallByTargetRole": role_recall_table,
        "writeChannelAndBypassAudits": writer_audits,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Reproducible OSS co-change & write-channel benchmark for deep-graph")
    ap.add_argument("--clone-url", default="https://github.com/YunaiV/ruoyi-vue-pro.git")
    ap.add_argument("--repo-dir", default="", help="reuse an existing local checkout instead of temp cloning")
    ap.add_argument("--commit", default="8a508568ae57887b5cd45ccc9485561343200459")
    ap.add_argument("--max-commits", type=int, default=300)
    ap.add_argument("--min-files", type=int, default=2)
    ap.add_argument("--max-files", type=int, default=25)
    ap.add_argument("--tables", nargs="*", default=["pay_order", "trade_order", "pay_refund"])
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    repo_path, tmp_ctx = prepare_checkout(args.clone_url, args.repo_dir, args.commit)
    try:
        report = run_benchmark(
            repo_path,
            max_commits=args.max_commits,
            min_files=args.min_files,
            max_files=args.max_files,
            writer_tables=args.tables,
        )
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(rendered, encoding="utf-8", newline="\n")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
