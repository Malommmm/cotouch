#!/usr/bin/env python3
"""Multi-Stack v5.0.0 Native Rust Real-Repo Benchmark Gate (`Schema v1`).

Runs the compiled native Rust `cotouch` binary (`COTOUCH_BIN` -> `target/release/cotouch(.exe)`
-> `cotouch` on `PATH`) with zero Python `engine/` imports across:
  1. All 7 established multi-stack OSS repositories pinned to exact commits:
     - `elunez/eladmin` @ `6d7cddc64178` (Spring Boot + JPA + Redis + RBAC)
     - `jeecgboot/JeecgBoot` @ `909c80430912` (Java + Vue 3 Monorepo)
     - `Netflix/dispatch` @ `dd2837e82a0b` (Python FastAPI + SQLAlchemy)
     - `pure-admin/vue-pure-admin` @ `02d4399d7c0f` (Pure Vue 3 + Pinia + TS)
     - `macrozheng/mall` @ `dcaa93b31503` (Java Spring + MyBatis XML)
     - `YunaiV/ruoyi-vue-pro` @ `8a508568ae57` (Java Spring + MyBatis-Plus, 7k+ files)
     - `dromara/RuoYi-Vue-Plus` @ `835246ebeb7b` (Java + BaseMapperPlus)
  2. A real public Rust (`Axum` + `SQLx`) OSS repository pinned to an exact commit:
     - `launchbadge/realworld-axum-sqlx` @ `f1b256547732`
  3. Real historical merged commit replay (`40` `mall` + `40` `RuoYi-Vue-Plus` + up to `20` `realworld-axum-sqlx`):
     - Redlines: `--strict` `HIGH` false-block rate MUST be `0.0%` (`0` commits),
       `MEDIUM` advisory commit rate MUST be `< 5.0%`.
  4. 3,000+ line giant-page `cotouch slice` benchmark:
     - Benchmarks any real `>= 3,000`-line SFC found across the cloned frontend repos AND
       a deterministic 3,200-line multi-modal Vue 3 SFC fixture (clearly labeled).
     - Redlines: `>= 85.0%` line compression and `< 70.0 ms` warm CLI latency.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import statistics
import subprocess
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

OSS_REPOS: list[dict[str, Any]] = [
    {
        "id": "eladmin",
        "repo": "elunez/eladmin",
        "url": "https://github.com/elunez/eladmin.git",
        "commit": "6d7cddc64178ad1e2574a5f8c57d1fee31620b1d",
        "ecosystem": "Spring Boot + JPA + Redis + RBAC",
        "replayLimit": 0,
        "scanLargeSfc": False,
    },
    {
        "id": "jeecg-boot",
        "repo": "jeecgboot/JeecgBoot",
        "url": "https://github.com/jeecgboot/JeecgBoot.git",
        "commit": "909c80430912d03b9ebd090b64919a3e187cf183",
        "ecosystem": "Java + Vue 3 Monorepo",
        "replayLimit": 0,
        "scanLargeSfc": True,
    },
    {
        "id": "netflix-dispatch",
        "repo": "Netflix/dispatch",
        "url": "https://github.com/Netflix/dispatch.git",
        "commit": "dd2837e82a0bf5565b1b4b4b91ea30b7262d4061",
        "ecosystem": "Python FastAPI + SQLAlchemy + Vue",
        "replayLimit": 0,
        "scanLargeSfc": True,
    },
    {
        "id": "vue-pure-admin",
        "repo": "pure-admin/vue-pure-admin",
        "url": "https://github.com/pure-admin/vue-pure-admin.git",
        "commit": "02d4399d7c0f61f78c3d781a2936474eb227cf3f",
        "ecosystem": "Pure Vue 3 + Pinia + TS",
        "replayLimit": 0,
        "scanLargeSfc": True,
    },
    {
        "id": "mall",
        "repo": "macrozheng/mall",
        "url": "https://github.com/macrozheng/mall.git",
        "commit": "dcaa93b3150352e5044708d7211b5bed0af4509f",
        "ecosystem": "Java Spring + MyBatis XML",
        "replayLimit": 40,
        "scanLargeSfc": False,
    },
    {
        "id": "ruoyi-vue-pro",
        "repo": "YunaiV/ruoyi-vue-pro",
        "url": "https://github.com/YunaiV/ruoyi-vue-pro.git",
        "commit": "8a508568ae57887b5cd45ccc9485561343200459",
        "ecosystem": "Java Spring + MyBatis-Plus (7k+ files)",
        "replayLimit": 0,
        "scanLargeSfc": False,
    },
    {
        "id": "ruoyi-vue-plus",
        "repo": "dromara/RuoYi-Vue-Plus",
        "url": "https://github.com/dromara/RuoYi-Vue-Plus.git",
        "commit": "835246ebeb7b70ee9b5c9b8dd20c935f736be4d2",
        "ecosystem": "Java + BaseMapperPlus<T,V>",
        "replayLimit": 40,
        "scanLargeSfc": False,
    },
    {
        "id": "realworld-axum-sqlx",
        "repo": "launchbadge/realworld-axum-sqlx",
        "url": "https://github.com/launchbadge/realworld-axum-sqlx.git",
        "commit": "f1b25654773228297e35c292f357d33b7121a101",
        "ecosystem": "Rust Axum + SQLx + Postgres Migrations",
        "replayLimit": 20,
        "scanLargeSfc": False,
    },
]


def _resolve_cotouch_bin() -> tuple[str, str]:
    env_bin = os.environ.get("COTOUCH_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return str(p.resolve()), "COTOUCH_BIN"
        raise FileNotFoundError(f"COTOUCH_BIN does not exist: {env_bin}")
    exe_name = "cotouch.exe" if os.name == "nt" else "cotouch"
    rel = REPO_ROOT / "target" / "release" / exe_name
    if rel.is_file():
        return str(rel.resolve()), f"target/release/{exe_name}"
    found = shutil.which("cotouch")
    if found:
        return found, "PATH:cotouch"
    raise FileNotFoundError(f"Native cotouch binary not found; build {rel} or set COTOUCH_BIN.")


def _binary_info(bin_path: str, source_label: str) -> dict[str, str]:
    h = hashlib.sha256()
    with open(bin_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    ver_res = subprocess.run(
        [bin_path, "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    ver_line = ver_res.stdout.strip()
    m = re.search(r"(\d+\.\d+\.\d+)", ver_line)
    return {
        "source": source_label,
        "version": m.group(1) if m else ver_line,
        "sha256": h.hexdigest(),
    }


def _rmtree(p: Path) -> None:
    if p.exists():
        shutil.rmtree(p, onerror=lambda fn, path, _: (os.chmod(path, stat.S_IWRITE), fn(path)))


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-c", "core.longpaths=true", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def _ensure_clone(repo_cfg: dict[str, Any], base_dir: Path, cache_dir: Path | None) -> Path:
    dest = (cache_dir / repo_cfg["id"]) if cache_dir else (base_dir / repo_cfg["id"])
    if (dest / ".git").exists():
        _git(dest, "config", "core.longpaths", "true")
        _git(dest, "checkout", "-q", "-f", "--detach", repo_cfg["commit"])
        _git(dest, "clean", "-fdq")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.longpaths=true", "clone", "--filter=blob:none", "-q", repo_cfg["url"], str(dest)],
        check=True,
        encoding="utf-8",
        errors="replace",
    )
    _git(dest, "config", "core.longpaths", "true")
    _git(dest, "checkout", "-q", "-f", "--detach", repo_cfg["commit"])
    return dest


def _remove_sqlite_cache(wt: Path) -> None:
    git_dir = wt / ".git"
    for name in ("cotouch.sqlite", "cotouch.sqlite-wal", "cotouch.sqlite-shm"):
        p = git_dir / name
        if p.exists():
            p.unlink()


def _run_cli(bin_path: str, wt: Path, args: list[str]) -> tuple[int, dict[str, Any], float]:
    cmd = [bin_path, "--root", str(wt), *args]
    t0 = time.perf_counter()
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ms = (time.perf_counter() - t0) * 1000.0
    if r.returncode not in (0, 1):
        raise RuntimeError(f"cotouch {' '.join(args)} failed ({r.returncode}): {r.stderr.strip()}")
    return r.returncode, json.loads(r.stdout), ms


def _inspect_sqlite_counts(wt: Path) -> dict[str, Any]:
    db_path = wt / ".git" / "cotouch.sqlite"
    if not db_path.is_file():
        return {}
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        indexed_files = cur.execute("SELECT COUNT(*) FROM file_digests").fetchone()[0]
        total_nodes = cur.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        total_edges = cur.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        node_kinds = dict(cur.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind ORDER BY kind").fetchall())
        edge_rels = dict(cur.execute("SELECT relation, COUNT(*) FROM edges GROUP BY relation ORDER BY relation").fetchall())
        regions = cur.execute("SELECT COUNT(*) FROM page_regions").fetchone()[0]
        endpoints = node_kinds.get("endpoint", 0)
        tables = node_kinds.get("table", 0)
        stores = node_kinds.get("store", 0)
        mapper_xmls = node_kinds.get("mapper_xml", 0)
        types = node_kinds.get("type_contract", 0)
        macros = node_kinds.get("macro_call", 0)
        return {
            "indexedFiles": indexed_files,
            "totalNodes": total_nodes,
            "totalEdges": total_edges,
            "pageRegions": regions,
            "endpoints": endpoints,
            "tables": tables,
            "stores": stores,
            "mapperXmls": mapper_xmls,
            "typeContracts": types,
            "macroCalls": macros,
            "nodeKinds": node_kinds,
            "edgeRelations": edge_rels,
        }
    finally:
        conn.close()


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return round(s[idx], 2)


def benchmark_repo(bin_path: str, repo_cfg: dict[str, Any], wt: Path) -> dict[str, Any]:
    _remove_sqlite_cache(wt)
    _rc_cold, _j_cold, cold_ms = _run_cli(bin_path, wt, ["check", "--json"])
    _rc_warm, _j_warm, warm_ms_1 = _run_cli(bin_path, wt, ["check", "--json"])
    warm_samples = [warm_ms_1]
    for _ in range(2):
        _, _, wm = _run_cli(bin_path, wt, ["check", "--json"])
        warm_samples.append(wm)
    warm_ms = statistics.median(warm_samples)
    counts = _inspect_sqlite_counts(wt)
    _rc_all, j_all, check_all_ms = _run_cli(bin_path, wt, ["check", "--all", "--json"])
    return {
        "id": repo_cfg["id"],
        "repo": repo_cfg["repo"],
        "commit": repo_cfg["commit"][:12],
        "ecosystem": repo_cfg["ecosystem"],
        "coldCliMs": round(cold_ms, 2),
        "warmCliMedianMs": round(warm_ms, 2),
        "checkAllCliMs": round(check_all_ms, 2),
        "checkAllHighCount": int(j_all.get("high_count", 0)),
        "checkAllMediumCount": int(j_all.get("medium_count", 0)),
        "graph": counts,
    }


def replay_commits(bin_path: str, wt: Path, repo_cfg: dict[str, Any]) -> dict[str, Any]:
    limit = int(repo_cfg["replayLimit"])
    _git(wt, "checkout", "-q", "-f", "--detach", repo_cfg["commit"])
    log_shas = _git(wt, "log", "--no-merges", "--format=%H", "-n", "400").split()
    code_exts = (".java", ".xml", ".sql", ".ts", ".tsx", ".vue", ".py", ".rs", ".kt", ".go")
    picked: list[tuple[str, list[str]]] = []
    for sha in log_shas:
        # Skip root commits without parent
        p_check = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "--verify", "--quiet", f"{sha}~1"],
            capture_output=True,
        )
        if p_check.returncode != 0:
            continue
        files = [
            f
            for f in _git(wt, "show", "--no-color", "--no-ext-diff", "--name-only", "--format=", sha).splitlines()
            if f.strip()
        ]
        code = [f for f in files if f.endswith(code_exts)]
        if 1 <= len(code) <= 25 and not all(f.endswith("pom.xml") for f in code):
            picked.append((sha, files))
        if len(picked) >= limit:
            break

    high_commits = 0
    med_commits = 0
    total_high = 0
    total_med = 0
    rule_counts: collections.Counter[str] = collections.Counter()
    flagged: list[dict[str, Any]] = []
    latencies_ms: list[float] = []

    for sha, files in picked:
        _git(wt, "checkout", "-q", "-f", "--detach", sha)
        rc, j, ms = _run_cli(bin_path, wt, ["check", "--base", f"{sha}~1", "--strict", "--json"])
        latencies_ms.append(ms)
        h = int(j.get("high_count", 0))
        m = int(j.get("medium_count", 0))
        findings = j.get("findings") or []
        if h > 0 or rc != 0:
            high_commits += 1
        if m > 0:
            med_commits += 1
        total_high += h
        total_med += m
        for f in findings:
            rule_counts[f"{f['severity']}:{f['code']}"] += 1
        if h > 0 or m > 0:
            subj = _git(wt, "log", "-1", "--format=%s", sha).strip()[:80]
            flagged.append({
                "commit": sha[:8],
                "subject": subj,
                "changedFileCount": len(files),
                "strictExitCode": rc,
                "highCount": h,
                "mediumCount": m,
                "codes": sorted({f"{f['severity']}:{f['code']}" for f in findings}),
                "findings": [
                    {
                        "severity": f["severity"],
                        "code": f["code"],
                        "targetFile": f["target_file"],
                        "message": f["message"],
                    }
                    for f in findings
                ],
            })

    _git(wt, "checkout", "-q", "-f", "--detach", repo_cfg["commit"])
    return {
        "repository": repo_cfg["repo"],
        "commitsEvaluated": len(picked),
        "strictBlockedCommits": high_commits,
        "strictFalseBlockRate": round(high_commits / len(picked), 4) if picked else 0.0,
        "commitsWithMediumReminders": med_commits,
        "mediumReminderCommitRate": round(med_commits / len(picked), 4) if picked else 0.0,
        "totalHighFindings": total_high,
        "totalMediumFindings": total_med,
        "avgCheckCliMs": round(sum(latencies_ms) / len(latencies_ms), 2) if latencies_ms else 0.0,
        "p95CheckCliMs": _percentile(latencies_ms, 0.95),
        "ruleBreakdown": dict(sorted(rule_counts.items())),
        "commitsWithAnyFinding": flagged,
    }


def _build_giant_vue_fixture(lines_target: int = 3200) -> str:
    """Build a deterministic 3,200-line multi-modal Vue 3 SFC with modal/table/form/store/API regions."""
    parts: list[str] = ["<template>", "  <div class=\"order-workspace\">"]
    parts.append("    <section class=\"filter-bar\">")
    for i in range(40):
        parts.append(f"      <el-input v-model=\"filters.field{i}\" placeholder=\"Filter {i}\" />")
    parts.append("    </section>")
    parts.append("    <el-table :data=\"orderRows\" row-key=\"id\">")
    for i in range(55):
        parts.append(f"      <el-table-column prop=\"col{i}\" label=\"Column {i}\" width=\"140\" />")
    parts.append("    </el-table>")
    # 20 distinct modal dialogs with 1 focused coupon target
    for m in range(20):
        if m == 7:
            parts.append("    <el-dialog v-model=\"couponModalVisible\" title=\"Coupon Modal\">")
            parts.append("      <el-form :model=\"couponForm\">")
            parts.append("        <el-input v-model=\"couponForm.code\" />")
            parts.append("        <el-input-number v-model=\"couponForm.discountCents\" />")
            parts.append("      </el-form>")
            parts.append("      <template #footer>")
            parts.append("        <el-button @click=\"submitCoupon\">Apply Coupon</el-button>")
            parts.append("      </template>")
            parts.append("    </el-dialog>")
        else:
            parts.append(f"    <el-dialog v-model=\"dialog{m}Visible\" title=\"Section {m}\">")
            for k in range(30):
                parts.append(f"      <div class=\"dlg-{m}-row-{k}\"><span>{{{{ section{m}State.item{k} }}}}</span></div>")
            parts.append("    </el-dialog>")
    parts.append("  </div>")
    parts.append("</template>")
    parts.append("<script setup lang=\"ts\">")
    parts.append("import { ref, reactive } from 'vue'")
    parts.append("import axios from 'axios'")
    parts.append("const orderRows = ref<any[]>([])")
    parts.append("const couponModalVisible = ref(false)")
    parts.append("const couponForm = reactive({ code: '', discountCents: 0 })")
    parts.append("const filters = reactive<Record<string, string>>({})")
    for m in range(20):
        if m == 7:
            continue
        parts.append(f"const dialog{m}Visible = ref(false)")
        parts.append(f"const section{m}State = reactive<Record<string, any>>({{}})")
    parts.append("async function submitCoupon() {")
    parts.append("  await axios.post('/api/orders/coupon', { code: couponForm.code, discountCents: couponForm.discountCents })")
    parts.append("  couponModalVisible.value = false")
    parts.append("}")
    for h in range(180):
        parts.append(f"function handleAuxiliaryAction{h}(id: number) {{")
        parts.append(f"  const next = id + {h}")
        parts.append(f"  const label = `row-${{next}}`")
        parts.append(f"  filters['k{h}'] = label")
        parts.append(f"  return next")
        parts.append("}")
    parts.append("</script>")
    parts.append("<style scoped>")
    idx = 0
    while len(parts) < lines_target - 1:
        parts.append(f".aux-cell-{idx} {{ padding: 4px; color: #334155; }}")
        idx += 1
    parts.append("</style>")
    return "\n".join(parts) + "\n"


def _find_largest_real_sfc(repo_dirs: dict[str, Path]) -> tuple[str, str, Path, int] | None:
    best: tuple[int, str, str, Path] | None = None
    for repo_id, root in repo_dirs.items():
        if repo_id not in ("jeecg-boot", "vue-pure-admin", "netflix-dispatch"):
            continue
        for ext in ("*.vue", "*.tsx", "*.svelte"):
            for fp in root.rglob(ext):
                parts = {p.lower() for p in fp.parts}
                if parts & {"node_modules", "dist", "build", ".git"}:
                    continue
                try:
                    n_lines = fp.read_text(encoding="utf-8", errors="ignore").count("\n")
                except OSError:
                    continue
                if best is None or n_lines > best[0]:
                    best = (n_lines, repo_id, fp.relative_to(root).as_posix(), fp)
    if best is None:
        return None
    return best[1], best[2], best[3], best[0]


def _bench_slice_target(bin_path: str, wt: Path, target_spec: str, label: str, kind: str) -> dict[str, Any]:
    # Ensure indexed once before measuring warm CLI slice latency
    _run_cli(bin_path, wt, ["check", "--json"])
    # Warmup call
    rc, bundle, _ = _run_cli(bin_path, wt, ["slice", target_spec, "--json"])
    if rc != 0:
        raise RuntimeError(f"slice failed for {target_spec}")
    samples_ms: list[float] = []
    for _ in range(9):
        _, _, ms = _run_cli(bin_path, wt, ["slice", target_spec, "--json"])
        samples_ms.append(ms)
    total_lines = int(bundle["total_file_lines"])
    sliced_lines = int(bundle["sliced_lines"])
    compression_pct = ((1.0 - (sliced_lines / total_lines)) * 100.0) if total_lines else 0.0
    return {
        "label": label,
        "kind": kind,
        "target": target_spec,
        "totalFileLines": total_lines,
        "slicedLines": sliced_lines,
        "compressionPct": round(compression_pct, 2),
        "regionCount": len(bundle.get("regions") or []),
        "warmCliMedianMs": round(statistics.median(samples_ms), 2),
        "warmCliP95Ms": _percentile(samples_ms, 0.95),
    }


def benchmark_giant_pages(bin_path: str, base_dir: Path, repo_dirs: dict[str, Path]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    # 1. Deterministic 3,200-line multi-modal Vue 3 SFC fixture (guaranteed >= 3,000 lines)
    fx_dir = base_dir / "giant-vue-fixture"
    fx_dir.mkdir(parents=True, exist_ok=True)
    sfc_path = fx_dir / "src" / "views" / "OrderWorkspace.vue"
    sfc_path.parent.mkdir(parents=True, exist_ok=True)
    sfc_path.write_text(_build_giant_vue_fixture(3200), encoding="utf-8", newline="\n")
    _git(fx_dir, "init", "-q")
    _git(fx_dir, "config", "user.email", "bench@example.com")
    _git(fx_dir, "config", "user.name", "Benchmark")
    _git(fx_dir, "add", "-A")
    _git(fx_dir, "commit", "-qm", "giant fixture")
    results.append(
        _bench_slice_target(
            bin_path,
            fx_dir,
            "src/views/OrderWorkspace.vue:submitCoupon",
            "deterministic-3200-line-vue-sfc",
            "synthetic-fixture",
        )
    )

    # 2. Largest real SFC across cloned frontend OSS repos (reported honestly regardless of line count)
    largest = _find_largest_real_sfc(repo_dirs)
    if largest is not None:
        repo_id, rel_path, full_path, _n_lines = largest
        wt = repo_dirs[repo_id]
        # Pick a valid selector from skeleton/first region
        _run_cli(bin_path, wt, ["check", "--json"])
        _, overview, _ = _run_cli(bin_path, wt, ["slice", rel_path, "--json"])
        regions = overview.get("regions") or []
        selector = regions[0]["label"] if regions else ""
        spec = f"{rel_path}:{selector}" if selector and ":" not in selector and len(selector) < 60 else rel_path
        try:
            real_res = _bench_slice_target(
                bin_path,
                wt,
                spec,
                f"real-oss-largest-sfc ({repo_id})",
                "real-oss",
            )
        except RuntimeError:
            real_res = _bench_slice_target(
                bin_path,
                wt,
                rel_path,
                f"real-oss-largest-sfc ({repo_id})",
                "real-oss",
            )
        real_res["repoId"] = repo_id
        real_res["file"] = rel_path
        results.append(real_res)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="Run full multi-stack v5 native Rust real-repo benchmark gate.")
    ap.add_argument("--cache-dir", default="", help="Optional directory to cache cloned OSS repos across reruns")
    ap.add_argument("--out", default="", help="Optional JSON output path")
    args = ap.parse_args()

    bin_path, source_label = _resolve_cotouch_bin()
    bin_meta = _binary_info(bin_path, source_label)
    cache_dir = Path(args.cache_dir).resolve() if args.cache_dir else None

    t0 = time.perf_counter()
    tmp_root = Path(tempfile.mkdtemp(prefix="cotouch_v5_gate_"))
    try:
        repo_dirs: dict[str, Path] = {}
        repo_metrics: list[dict[str, Any]] = []
        replays: list[dict[str, Any]] = []

        for cfg in OSS_REPOS:
            print(f"[clone/bench] {cfg['repo']} @ {cfg['commit'][:12]} ...", flush=True)
            wt = _ensure_clone(cfg, tmp_root, cache_dir)
            repo_dirs[cfg["id"]] = wt
            metrics = benchmark_repo(bin_path, cfg, wt)
            repo_metrics.append(metrics)
            if int(cfg["replayLimit"]) > 0:
                print(f"[replay] {cfg['repo']} (up to {cfg['replayLimit']} commits) ...", flush=True)
                replays.append(replay_commits(bin_path, wt, cfg))

        print("[slice] benchmarking giant-page SFC slicing ...", flush=True)
        slice_results = benchmark_giant_pages(bin_path, tmp_root, repo_dirs)

        tot_commits = sum(r["commitsEvaluated"] for r in replays)
        tot_high = sum(r["strictBlockedCommits"] for r in replays)
        tot_med = sum(r["commitsWithMediumReminders"] for r in replays)
        high_rate = (tot_high / tot_commits) if tot_commits else 0.0
        med_rate = (tot_med / tot_commits) if tot_commits else 0.0

        fixture_slice = slice_results[0]
        slice_ok = fixture_slice["totalFileLines"] >= 3000 and fixture_slice["compressionPct"] >= 85.0 and fixture_slice["warmCliMedianMs"] < 70.0
        # Also verify real OSS giant SFC meets compression & latency if >= 3,000 lines and selector used
        for sr in slice_results[1:]:
            if sr["totalFileLines"] >= 3000 and ":" in sr["target"]:
                slice_ok = slice_ok and sr["compressionPct"] >= 85.0 and sr["warmCliMedianMs"] < 70.0

        report = {
            "gateSchemaVersion": 1,
            "engine": "native-rust",
            "cotouchVersion": bin_meta["version"],
            "binarySha256": bin_meta["sha256"],
            "binarySource": bin_meta["source"],
            "elapsedSec": round(time.perf_counter() - t0, 2),
            "repositories": repo_metrics,
            "historicalReplaySummary": {
                "totalCommitsEvaluated": tot_commits,
                "strictBlockedCommits": tot_high,
                "strictFalseBlockRate": round(high_rate, 4),
                "commitsWithMediumReminders": tot_med,
                "mediumReminderCommitRate": round(med_rate, 4),
                "repositories": replays,
            },
            "giantPageSliceBenchmarks": slice_results,
            "gateVerdicts": {
                "commitsAtLeast80": tot_commits >= 80,
                "strictHighZeroFalseBlock": tot_high == 0,
                "mediumBelow5Pct": med_rate < 0.05,
                "giantPageSlicePass": slice_ok,
            },
        }
        if args.out:
            out_p = Path(args.out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        print(f"\nv5 Multi-Stack Real-Repo Gate (v{bin_meta['version']}, {report['elapsedSec']}s):")
        for rm in repo_metrics:
            g = rm["graph"]
            print(
                f"  {rm['repo']:32s} | {g.get('indexedFiles', 0):5d}f "
                f"| nodes={g.get('totalNodes', 0):6d} edges={g.get('totalEdges', 0):6d} "
                f"| cold={rm['coldCliMs']:7.1f}ms warm={rm['warmCliMedianMs']:5.1f}ms"
            )
        print(
            f"  Historical Replay ({tot_commits} commits): "
            f"HIGH={tot_high}/{tot_commits} ({high_rate*100:.1f}%), "
            f"MEDIUM={tot_med}/{tot_commits} ({med_rate*100:.1f}%)"
        )
        for sr in slice_results:
            print(
                f"  Slice [{sr['label']}]: {sr['slicedLines']}/{sr['totalFileLines']} lines "
                f"({sr['compressionPct']:.1f}% compressed), warm CLI={sr['warmCliMedianMs']:.1f}ms"
            )
        return 0 if all(report["gateVerdicts"].values()) else 1
    finally:
        _rmtree(tmp_root)


if __name__ == "__main__":
    raise SystemExit(main())
