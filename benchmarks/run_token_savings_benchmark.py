#!/usr/bin/env python3
"""Reproducible Pre-Edit Exploration Token & Turn Savings Benchmark.

Measures, on real public open-source repositories (both single-repo and separated
dual-repo architectures), how much pre-edit exploration context (estimated tokens
at `ceil(chars / 4)`), tool-call turns, and coupled-file recall change when an AI
coding agent runs one `cotouch` command (`brief` / `query --field` / `api-impact`)
versus standard `grep` + `read_file` exploration.

Design & fairness principles:
- Zero fabricated numbers: every file read, grep output, cotouch output, and
  warm-cache wall-clock timing is measured directly on live repositories.
- Steelmanned grep baseline: given the exact entry file and domain/symbol
  queries, allowed to search across both repos on dual-repo tasks, ranked by
  match frequency, capped at 20 file reads, and stops immediately once all
  ground-truth coupled files are discovered.
- Honest `cotouch` accounting: counts 100% of the returned `cotouch` output
  characters PLUS every targeted file read into context (no hidden context,
  no inflated multi-turn multipliers).
- Zero LLM indexing tokens for `cotouch` (pure Python 3.10+ stdlib, 100% local).

Usage:
    python benchmarks/run_token_savings_benchmark.py \
        --workspace /tmp/cotouch-bench-repos \
        --out benchmarks/results/token-savings-benchmark.json
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "engine"))

from cotouch import __version__ as COTOUCH_VERSION  # noqa: E402
from cotouch.audit import run_api_impact  # noqa: E402
from cotouch.brief import build_brief  # noqa: E402
from cotouch.cli import _ctx, _get_code_graph  # noqa: E402
from cotouch.query import run_field_query  # noqa: E402
from cotouch.scan import scan  # noqa: E402

SRC_EXTS = {
    ".java", ".kt", ".xml", ".sql", ".py", ".go", ".ts", ".tsx", ".js", ".jsx",
    ".vue", ".proto", ".yml", ".yaml", ".json", ".properties", ".conf",
}
SKIP_DIRS = {".git", "node_modules", "dist", "build", "target", ".cotouch", ".idea", "__pycache__", "vendor"}
MAX_GREP_READS = 20
MAX_COTOUCH_READS = 14
GREP_SNIPPET_CAP_CHARS = 6000


def est_tokens(chars: int) -> int:
    return math.ceil(chars / 4) if chars > 0 else 0


def git_head(repo: Path) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--short=12", "HEAD"],
            text=True, encoding="utf-8", errors="replace",
        ).strip()
    except Exception:
        return "unknown"


def ensure_repos(ws: Path) -> dict[str, Path]:
    ws.mkdir(parents=True, exist_ok=True)
    mall_pair = ws / "mall-pair"
    mall_pair.mkdir(parents=True, exist_ok=True)
    repos = {
        "mall": (mall_pair / "mall", "https://github.com/macrozheng/mall.git"),
        "mall_web": (mall_pair / "mall-admin-web", "https://github.com/macrozheng/mall-admin-web.git"),
        "eladmin": (ws / "eladmin", "https://github.com/elunez/eladmin.git"),
    }
    out: dict[str, Path] = {}
    for key, (dest, url) in repos.items():
        if not (dest / ".git").exists():
            subprocess.check_call(["git", "clone", "--depth=20", url, str(dest)])
        out[key] = dest
    return out


def iter_source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            p = Path(dp) / fn
            if p.suffix.lower() in SRC_EXTS:
                files.append(p)
    files.sort()
    return files


def normalize_rel(p: Path, root: Path, prefix: str = "") -> str:
    rel = p.relative_to(root).as_posix()
    return f"{prefix}:{rel}" if prefix else rel


def read_text_safe(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def simulate_grep_exploration(
    search_roots: list[tuple[str, Path]],
    entry_key: str,
    entry_path: Path,
    queries: list[str],
    expected: set[str],
) -> dict[str, Any]:
    """Steelmanned grep + read_file exploration baseline."""
    file_index: dict[str, Path] = {}
    for pfx, r in search_roots:
        for fp in iter_source_files(r):
            file_index[normalize_rel(fp, r, pfx)] = fp

    tool_calls = 1  # read entry file
    chars_read = len(read_text_safe(entry_path))
    read_files: list[str] = [entry_key]
    read_set = {entry_key}
    found: set[str] = set()

    scores: dict[str, int] = {}
    for q in queries:
        tool_calls += 1
        pat = re.compile(q, re.IGNORECASE)
        grep_out_chars = 0
        for fk, fp in file_index.items():
            if fk == entry_key:
                continue
            txt = read_text_safe(fp)
            hits = 0
            for ln in txt.splitlines():
                if pat.search(ln):
                    hits += 1
                    if grep_out_chars < GREP_SNIPPET_CAP_CHARS:
                        grep_out_chars += min(160, len(ln) + len(fk) + 8)
            if hits:
                scores[fk] = scores.get(fk, 0) + hits
        chars_read += min(GREP_SNIPPET_CAP_CHARS, grep_out_chars)

    candidates = sorted(scores.keys(), key=lambda k: (-scores[k], k))
    for fk in candidates:
        if len(read_files) - 1 >= MAX_GREP_READS:
            break
        if found >= expected:
            break
        if fk in read_set:
            continue
        read_set.add(fk)
        read_files.append(fk)
        tool_calls += 1
        chars_read += len(read_text_safe(file_index[fk]))
        if fk in expected:
            found.add(fk)

    return {
        "toolCalls": tool_calls,
        "grepCalls": len(queries),
        "filesRead": len(read_files),
        "charsRead": chars_read,
        "estTokens": est_tokens(chars_read),
        "matchedCandidatePool": len(candidates),
        "expectedFound": sorted(found),
        "expectedMissed": sorted(expected - found),
        "recall": round(len(found) / len(expected), 4) if expected else 1.0,
    }


def _resolve_surfaced_file(raw_file: str, primary_root: Path, sibling_map: dict[str, Path]) -> tuple[str, Path] | None:
    if not raw_file:
        return None
    norm = raw_file.replace("\\", "/")
    if ":" in norm:
        alias, rel = norm.split(":", 1)
        if alias in sibling_map:
            cand = sibling_map[alias] / rel
            if cand.exists() and cand.is_file():
                return f"{alias}:{rel}", cand
            cand2 = sibling_map[alias] / "src" / rel
            if cand2.exists() and cand2.is_file():
                return f"{alias}:src/{rel}", cand2
    cand = primary_root / norm
    if cand.exists() and cand.is_file():
        return norm, cand
    for alias, sroot in sibling_map.items():
        scand = sroot / norm
        if scand.exists() and scand.is_file():
            return f"{alias}:{norm}", scand
    return None


def _extract_files_from_command(
    cmd_kind: str,
    payload: dict[str, Any],
    code_graph: dict[str, Any],
    primary_root: Path,
    sibling_map: dict[str, Path],
) -> list[tuple[str, Path]]:
    ordered: list[tuple[str, Path]] = []
    seen: set[str] = set()
    nodes = code_graph.get("nodes") or {}
    name_to_file: dict[str, str] = {}
    for nid, meta in nodes.items():
        f = meta.get("file")
        if f:
            tail = nid.split(":")[-1]
            name_to_file.setdefault(tail, f)
            name_to_file.setdefault(nid, f)

    def _add_raw(raw_f: str) -> None:
        res = _resolve_surfaced_file(raw_f, primary_root, sibling_map)
        if res and res[0] not in seen:
            seen.add(res[0])
            ordered.append(res)

    def _add_entity(ent: str) -> None:
        meta = nodes.get(ent) or {}
        if meta.get("file"):
            _add_raw(meta["file"])
        elif ent in name_to_file:
            _add_raw(name_to_file[ent])

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k in ("file", "controllerFile", "xmlFile"):
                if isinstance(obj.get(k), str):
                    _add_raw(obj[k])
            for k in ("entity", "xml", "dto"):
                if isinstance(obj.get(k), str):
                    _add_entity(obj[k])
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(obj, list):
            for x in obj:
                if isinstance(x, str):
                    head = x.split(" ", 1)[0].split("#")[0]
                    if head in name_to_file:
                        _add_raw(name_to_file[head])
                    elif "/" in head or ":" in head:
                        _add_raw(head)
                elif isinstance(x, (dict, list)):
                    _walk(x)

    if cmd_kind == "brief":
        # Priority order matching the brief Markdown sections top-to-bottom
        for item in payload.get("mustCheckTouchpoints") or []:
            _walk(item)
        for item in payload.get("extendedTouchpoints") or []:
            _walk(item)
        _walk(payload.get("upstreamEntrypoints"))
        _walk(payload.get("tableWriteChannels"))
        _walk(payload.get("storeWriteChannels"))
        _walk(payload.get("invisibleChannels"))
    elif cmd_kind == "field":
        for sec in ("xmlReferences", "frontendUiBindings", "apiEndpoints", "contractFields", "entityFields", "converts"):
            _walk(payload.get(sec))
    elif cmd_kind == "api-impact":
        for ep in payload.get("matchedEndpoints") or []:
            for sec in ("frontendClients", "frontendUiConsumers", "services", "mapperXmls", "bypassWriters", "requestDtos", "responseDtos"):
                _walk(ep.get(sec))
            _walk(ep)
    return ordered


def run_cotouch_exploration(
    primary_root: Path,
    sibling_map: dict[str, Path],
    cmd_kind: str,
    cmd_target: str,
    entry_key: str,
    entry_path: Path,
    expected: set[str],
) -> dict[str, Any]:
    """Run real `cotouch` command (warm cache) + targeted reads of surfaced files."""
    args = argparse.Namespace(
        root=str(primary_root),
        graph_dir="docs/cotouch",
        repo=None,
        peer=[str(p) for p in (sibling_map or {}).values()],
        openapi=None,
        actuator=None,
        mesh_registry=None,
    )
    root, gdir, prof, sib = _ctx(args, required=False)
    if cmd_kind == "api-impact":
        scan(root, prof, sib, use_cache=True)
        cg = _get_code_graph(root, gdir, prof, sib, refresh=False)
        t0 = time.perf_counter()
        inv = scan(root, prof, sib, use_cache=True)
        payload = run_api_impact(inv, target=cmd_target)
        out_text = payload.get("markdown") or ""
        wall_s = time.perf_counter() - t0
    else:
        _get_code_graph(root, gdir, prof, sib, refresh=False)
        t0 = time.perf_counter()
        cg = _get_code_graph(root, gdir, prof, sib, refresh=False)
        if cmd_kind == "brief":
            payload = build_brief(root, prof, gdir, sib, [cmd_target], cg)
            out_text = payload.get("markdown") or ""
        elif cmd_kind == "field":
            payload = run_field_query(gdir, prof, cmd_target, cg)
            out_text = json.dumps(payload, ensure_ascii=False, indent=2)
        else:
            raise ValueError(f"Unknown cmd_kind: {cmd_kind}")
        wall_s = time.perf_counter() - t0

    out_chars = len(out_text)
    tool_calls = 2  # 1 cotouch command + 1 read entry file
    chars_read = out_chars + len(read_text_safe(entry_path))
    read_files: list[str] = [entry_key]
    read_set = {entry_key}
    found: set[str] = set()

    surfaced = _extract_files_from_command(cmd_kind, payload, cg, primary_root, sibling_map)
    for fk, fp in surfaced:
        if len(read_files) - 1 >= MAX_COTOUCH_READS:
            break
        if found >= expected:
            break
        if fk in read_set:
            continue
        read_set.add(fk)
        read_files.append(fk)
        tool_calls += 1
        chars_read += len(read_text_safe(fp))
        if fk in expected:
            found.add(fk)

    return {
        "command": f"cotouch {cmd_kind} {cmd_target}",
        "indexingTokens": 0,
        "warmWallSeconds": round(wall_s, 3),
        "dossierChars": out_chars,
        "dossierEstTokens": est_tokens(out_chars),
        "toolCalls": tool_calls,
        "filesRead": len(read_files),
        "charsRead": chars_read,
        "estTokens": est_tokens(chars_read),
        "surfacedTotal": len(surfaced),
        "expectedFound": sorted(found),
        "expectedMissed": sorted(expected - found),
        "recall": round(len(found) / len(expected), 4) if expected else 1.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Reproducible cotouch token & exploration-turn savings benchmark")
    ap.add_argument("--workspace", default="/tmp/cotouch-bench-repos", help="Directory holding (or cloning) OSS repos")
    ap.add_argument("--out", default=str(REPO_ROOT / "benchmarks/results/token-savings-benchmark.json"), help="Output JSON path")
    args = ap.parse_args()

    repos = ensure_repos(Path(args.workspace).resolve())
    mall = repos["mall"]
    mall_web = repos["mall_web"]
    eladmin = repos["eladmin"]

    tasks = [
        # --- Single-repo tasks (monolith / solo developer relevance) ---
        {
            "id": "SR01",
            "scope": "single-repo",
            "repoLabel": "elunez/eladmin",
            "description": "Edit RoleServiceImpl (find controller, entity, repository & coupled Dept/Menu services)",
            "primaryRoot": eladmin,
            "siblingMap": {},
            "searchRoots": [("", eladmin)],
            "cmdKind": "brief",
            "cmdTarget": "RoleServiceImpl",
            "entryKey": "eladmin/eladmin-system/src/main/java/vip/eladmin/system/service/impl/RoleServiceImpl.java",
            "grepQueries": [r"\bRoleService\b", r"\bsys_role\b"],
            "expected": {
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/controller/RoleController.java",
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/model/entity/Role.java",
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/repository/RoleRepository.java",
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/convert/RoleMapper.java",
            },
        },
        {
            "id": "SR02",
            "scope": "single-repo",
            "repoLabel": "elunez/eladmin",
            "description": "Edit UserServiceImpl (find RoleRepository, RoleServiceImpl, Dept & UserService interface)",
            "primaryRoot": eladmin,
            "siblingMap": {},
            "searchRoots": [("", eladmin)],
            "cmdKind": "brief",
            "cmdTarget": "UserServiceImpl",
            "entryKey": "eladmin/eladmin-system/src/main/java/vip/eladmin/system/service/impl/UserServiceImpl.java",
            "grepQueries": [r"\bUserService\b", r"\bsys_user\b"],
            "expected": {
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/model/entity/User.java",
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/repository/RoleRepository.java",
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/service/impl/RoleServiceImpl.java",
                "eladmin/eladmin-system/src/main/java/vip/eladmin/system/model/entity/Dept.java",
            },
        },
        {
            "id": "SR03",
            "scope": "single-repo",
            "repoLabel": "macrozheng/mall",
            "description": "Edit OmsPortalOrderServiceImpl#cancelOrder (find @Scheduled timeout task, RabbitMQ receiver, PortalOrderDao.xml & OmsOrder)",
            "primaryRoot": mall,
            "siblingMap": {},
            "searchRoots": [("", mall)],
            "cmdKind": "brief",
            "cmdTarget": "OmsPortalOrderServiceImpl#cancelOrder",
            "entryKey": "mall-portal/src/main/java/com/macro/mall/portal/service/impl/OmsPortalOrderServiceImpl.java",
            "grepQueries": [r"\bcancelOrder\b", r"\boms_order\b"],
            "expected": {
                "mall-portal/src/main/java/com/macro/mall/portal/component/CancelOrderReceiver.java",
                "mall-portal/src/main/java/com/macro/mall/portal/component/OrderTimeOutCancelTask.java",
                "mall-portal/src/main/resources/dao/PortalOrderDao.xml",
                "mall-mbg/src/main/java/com/macro/mall/model/OmsOrder.java",
            },
        },
        {
            "id": "SR04",
            "scope": "single-repo",
            "repoLabel": "macrozheng/mall",
            "description": "Modify OmsOrder entity (find XML resultMap, Dao XML, OrderServiceImpl & @Scheduled bypass task)",
            "primaryRoot": mall,
            "siblingMap": {},
            "searchRoots": [("", mall)],
            "cmdKind": "brief",
            "cmdTarget": "OmsOrder",
            "entryKey": "mall-mbg/src/main/java/com/macro/mall/model/OmsOrder.java",
            "grepQueries": [r"\bOmsOrder\b", r"\boms_order\b"],
            "expected": {
                "mall-mbg/src/main/resources/com/macro/mall/mapper/OmsOrderMapper.xml",
                "mall-admin/src/main/resources/dao/OmsOrderDao.xml",
                "mall-admin/src/main/java/com/macro/mall/service/impl/OmsOrderServiceImpl.java",
                "mall-portal/src/main/java/com/macro/mall/portal/component/OrderTimeOutCancelTask.java",
            },
        },
        # --- Separated Dual-Repo tasks (backend <-> separated Vue frontend) ---
        {
            "id": "DR01",
            "scope": "dual-repo",
            "repoLabel": "mall + mall-admin-web",
            "description": "Rename OmsOrder.payType field across separated repos (XML + controller + separated Vue pages)",
            "primaryRoot": mall,
            "siblingMap": {"admin": mall_web},
            "searchRoots": [("", mall), ("admin", mall_web)],
            "cmdKind": "field",
            "cmdTarget": "OmsOrder.payType",
            "entryKey": "mall-mbg/src/main/java/com/macro/mall/model/OmsOrder.java",
            "grepQueries": [r"\bpayType\b", r"\bpay_type\b"],
            "expected": {
                "mall-mbg/src/main/resources/com/macro/mall/mapper/OmsOrderMapper.xml",
                "mall-admin/src/main/java/com/macro/mall/controller/OmsOrderController.java",
                "admin:src/views/oms/order/index.vue",
                "admin:src/views/oms/order/orderDetail.vue",
            },
        },
        {
            "id": "DR02",
            "scope": "dual-repo",
            "repoLabel": "mall + mall-admin-web",
            "description": "Change POST /order/update/close route (service, XML, separated Vue API/views & same-table bypass jobs)",
            "primaryRoot": mall,
            "siblingMap": {"admin": mall_web},
            "searchRoots": [("", mall), ("admin", mall_web)],
            "cmdKind": "api-impact",
            "cmdTarget": "POST /order/update/close",
            "entryKey": "mall-admin/src/main/java/com/macro/mall/controller/OmsOrderController.java",
            "grepQueries": [r"/update/close", r"orderUpdateClose", r"\boms_order\b"],
            "expected": {
                "mall-admin/src/main/java/com/macro/mall/service/impl/OmsOrderServiceImpl.java",
                "admin:src/apis/order.ts",
                "admin:src/views/oms/order/index.vue",
                "admin:src/views/oms/order/orderDetail.vue",
                "mall-portal/src/main/java/com/macro/mall/portal/component/OrderTimeOutCancelTask.java",
            },
        },
        {
            "id": "DR03",
            "scope": "dual-repo",
            "repoLabel": "mall-admin-web + mall",
            "description": "Edit orderDetail.vue in frontend repo (penetrate HTTP into backend controller, DTO & bypass jobs)",
            "primaryRoot": mall_web,
            "siblingMap": {"backend": mall},
            "searchRoots": [("", mall_web), ("backend", mall)],
            "cmdKind": "brief",
            "cmdTarget": "src/views/oms/order/orderDetail.vue",
            "entryKey": "src/views/oms/order/orderDetail.vue",
            "grepQueries": [r"orderDetail", r"/order/"],
            "expected": {
                "src/apis/order.ts",
                "backend:mall-admin/src/main/java/com/macro/mall/controller/OmsOrderController.java",
                "backend:mall-portal/src/main/java/com/macro/mall/portal/component/OrderTimeOutCancelTask.java",
                "backend:mall-portal/src/main/java/com/macro/mall/portal/component/CancelOrderReceiver.java",
            },
        },
        {
            "id": "DR04",
            "scope": "dual-repo",
            "repoLabel": "mall + mall-admin-web",
            "description": "Change GET /returnApply/list endpoint (service, XML mapper, separated Vue API & list page)",
            "primaryRoot": mall,
            "siblingMap": {"admin": mall_web},
            "searchRoots": [("", mall), ("admin", mall_web)],
            "cmdKind": "api-impact",
            "cmdTarget": "GET /returnApply/list",
            "entryKey": "mall-admin/src/main/java/com/macro/mall/controller/OmsOrderReturnApplyController.java",
            "grepQueries": [r"/returnApply/list", r"ReturnApply"],
            "expected": {
                "mall-admin/src/main/java/com/macro/mall/service/impl/OmsOrderReturnApplyServiceImpl.java",
                "mall-mbg/src/main/resources/com/macro/mall/mapper/OmsOrderReturnApplyMapper.xml",
                "admin:src/apis/returnApply.ts",
                "admin:src/views/oms/apply/index.vue",
            },
        },
    ]

    results: list[dict[str, Any]] = []
    for t in tasks:
        entry_path = t["primaryRoot"] / t["entryKey"]
        assert entry_path.exists(), f"Missing entry file: {entry_path}"
        grep_res = simulate_grep_exploration(
            t["searchRoots"], t["entryKey"], entry_path, t["grepQueries"], t["expected"]
        )
        ct_res = run_cotouch_exploration(
            t["primaryRoot"], t["siblingMap"], t["cmdKind"], t["cmdTarget"], t["entryKey"], entry_path, t["expected"]
        )
        tok_saved = grep_res["estTokens"] - ct_res["estTokens"]
        tok_pct = round((tok_saved / grep_res["estTokens"]) * 100, 1) if grep_res["estTokens"] else 0.0
        calls_saved = grep_res["toolCalls"] - ct_res["toolCalls"]
        results.append({
            "id": t["id"],
            "scope": t["scope"],
            "repo": t["repoLabel"],
            "description": t["description"],
            "cotouchCommand": ct_res["command"],
            "expectedCoupledFiles": sorted(t["expected"]),
            "grepBaseline": grep_res,
            "cotouch": ct_res,
            "delta": {
                "tokensSaved": tok_saved,
                "tokenReductionPct": tok_pct,
                "toolCallsSaved": calls_saved,
                "recallGainPctPoints": round((ct_res["recall"] - grep_res["recall"]) * 100, 1),
            },
        })

    def _agg(subset: list[dict[str, Any]]) -> dict[str, Any]:
        g_tok = sum(r["grepBaseline"]["estTokens"] for r in subset)
        c_tok = sum(r["cotouch"]["estTokens"] for r in subset)
        g_calls = sum(r["grepBaseline"]["toolCalls"] for r in subset)
        c_calls = sum(r["cotouch"]["toolCalls"] for r in subset)
        g_found = sum(len(r["grepBaseline"]["expectedFound"]) for r in subset)
        c_found = sum(len(r["cotouch"]["expectedFound"]) for r in subset)
        tot_exp = sum(len(r["expectedCoupledFiles"]) for r in subset)
        avg_dossier_tok = round(sum(r["cotouch"]["dossierEstTokens"] for r in subset) / len(subset)) if subset else 0
        avg_wall = round(sum(r["cotouch"]["warmWallSeconds"] for r in subset) / len(subset), 3) if subset else 0.0
        return {
            "taskCount": len(subset),
            "grepTotalEstTokens": g_tok,
            "cotouchTotalEstTokens": c_tok,
            "tokenReductionPct": round(((g_tok - c_tok) / g_tok) * 100, 1) if g_tok else 0.0,
            "grepAvgToolCalls": round(g_calls / len(subset), 1) if subset else 0.0,
            "cotouchAvgToolCalls": round(c_calls / len(subset), 1) if subset else 0.0,
            "grepRecallPct": round((g_found / tot_exp) * 100, 1) if tot_exp else 100.0,
            "cotouchRecallPct": round((c_found / tot_exp) * 100, 1) if tot_exp else 100.0,
            "cotouchAvgDossierEstTokens": avg_dossier_tok,
            "cotouchAvgWarmSeconds": avg_wall,
            "cotouchIndexingTokens": 0,
        }

    payload = {
        "benchmark": "cotouch-pre-edit-token-savings-benchmark",
        "cotouchVersion": COTOUCH_VERSION,
        "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "methodology": {
            "tokenEstimator": "ceil(chars / 4) on unique context loaded (entry file + grep output / cotouch dossier + read files)",
            "multiTurnNote": "Measures unique context loaded (single-pass conservative lower bound). Real multi-turn agent loops re-send accumulated history on each turn, further amplifying turn-count savings.",
            "grepBudgetMaxReads": MAX_GREP_READS,
            "cotouchBudgetMaxReads": MAX_COTOUCH_READS,
            "grepSteelmanned": "Grep baseline is given both repos on dual-repo tasks, ranked by match frequency, and stops immediately once all expected coupled files are read.",
        },
        "repos": {
            "elunez/eladmin": git_head(eladmin),
            "macrozheng/mall": git_head(mall),
            "macrozheng/mall-admin-web": git_head(mall_web),
        },
        "summary": {
            "overall": _agg(results),
            "singleRepo": _agg([r for r in results if r["scope"] == "single-repo"]),
            "dualRepo": _agg([r for r in results if r["scope"] == "dual-repo"]),
        },
        "tasks": results,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"\n=== CoTouch Pre-Edit Exploration Token Savings (v{COTOUCH_VERSION}) ===")
    print(f"{'ID':<5} {'Scope':<11} {'Grep Calls/Tok/Rec':<24} {'CoTouch Calls/Tok/Rec':<26} {'Tok Saved':<10} {'Warm s'}")
    for r in results:
        g, c, d = r["grepBaseline"], r["cotouch"], r["delta"]
        gs = f"{g['toolCalls']}c / {g['estTokens']:,}t / {g['recall']*100:.0f}%"
        cs = f"{c['toolCalls']}c / {c['estTokens']:,}t / {c['recall']*100:.0f}%"
        print(f"{r['id']:<5} {r['scope']:<11} {gs:<24} {cs:<26} {d['tokenReductionPct']:>6.1f}%   {c['warmWallSeconds']:.2f}s")
    print("\nSummary:", json.dumps(payload["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
