#!/usr/bin/env python3
"""Real-Repository Post-Edit Audit & Historical False-Block Benchmark (`Schema v2`, native Rust CLI).

Tests the compiled native Rust `cotouch` binary (`COTOUCH_BIN` -> `target/release/cotouch(.exe)`
-> `cotouch` on `PATH`) with zero Python `engine/` imports directly on real public open-source
repositories (`macrozheng/mall` @ `dcaa93b31503` and `dromara/RuoYi-Vue-Plus` @ `835246ebeb7b`):

1. **80-Commit Real Historical Replay (`40` mall + `40` RuoYi-Vue-Plus consecutive merged commits)**:
   - Replays `cotouch check --base <sha>~1 --strict --json` across 80 real merged commits (`1..25` code files).
   - Measures `--strict` (`HIGH`) false-block rate (MUST be `0.0%`) and `MEDIUM` advisory rate (MUST be `< 5.0%`).

2. **Real-Repo Adversarial Fault Injection + Benign Edit Controls (`13` real-repo diffs)**:
   - F1: `PortalOrderDao.java` adds Mapper method without XML `<select|update>` (`HIGH`, strict exit 1)
   - F2: `OmsOrder.java` (plain MyBatis-Generator POJO without `@TableName`) adds field missing in `OmsOrderMapper.xml` `<resultMap>` (`HIGH`, strict exit 1)
   - F3: `document/sql/mall.sql` adds `oms_order.risk_flag` missing in `OmsOrder.java` (`HIGH`, strict exit 1)
   - F4: `OmsPortalOrderServiceImpl.java#cancelOrder` modifies `oms_order` status write (`MEDIUM`, strict exit 0)
   - F5: `CancelOrderSender.java` alters RabbitMQ `QUEUE_TTL_ORDER_CANCEL` publish call (`MEDIUM`, strict exit 0)
   - F6: Real commit `ae882b8e` (`SysOssConfigServiceImpl.java` cache logic drift, `MEDIUM`, strict exit 0)
   - N1..N5: Inline/own-line comments, blank line, read-only query comment, inline `cotouch-ack` suppression
   - N6..N7: Real log-only commits `91a71f5c` and `42b5dd19` (`0` HIGH, `0` MEDIUM)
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
import stat
import subprocess
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MALL_BASE = "dcaa93b3150352e5044708d7211b5bed0af4509f"
RVP_BASE = "835246ebeb7b70ee9b5c9b8dd20c935f736be4d2"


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


def _clone_isolated(url_or_local: str, commit: str, tmp_dir: Path, fallback_url: str) -> Path:
    if Path(url_or_local).is_dir():
        subprocess.run(
            ["git", "-c", "core.longpaths=true", "clone", "-q", "--local", url_or_local, str(tmp_dir)],
            check=True,
            encoding="utf-8",
            errors="replace",
        )
        _git(tmp_dir, "remote", "set-url", "origin", fallback_url)
        subprocess.run(
            ["git", "-C", str(tmp_dir), "config", "remote.origin.promisor", "true"],
            check=False,
        )
        subprocess.run(
            ["git", "-C", str(tmp_dir), "config", "remote.origin.partialclonefilter", "blob:none"],
            check=False,
        )
    else:
        subprocess.run(
            ["git", "-c", "core.longpaths=true", "clone", "--filter=blob:none", "-q", url_or_local, str(tmp_dir)],
            check=True,
            encoding="utf-8",
            errors="replace",
        )
    _git(tmp_dir, "config", "core.longpaths", "true")
    _git(tmp_dir, "checkout", "-q", "-f", "--detach", commit)
    return tmp_dir


def _run_native_check(
    bin_path: str, wt: Path, base_ref: str = ""
) -> tuple[int, dict[str, Any], float]:
    cmd = [bin_path, "--root", str(wt), "check", "--strict", "--json"]
    if base_ref:
        cmd.extend(["--base", base_ref])
    t0 = time.perf_counter()
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if r.returncode not in (0, 1):
        raise RuntimeError(f"cotouch check failed ({r.returncode}): {r.stderr.strip()}")
    return r.returncode, json.loads(r.stdout), elapsed_ms


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return round(s[idx], 2)


def replay_historical_commits(
    bin_path: str, wt: Path, repo_label: str, limit: int = 40
) -> dict[str, Any]:
    log_shas = _git(wt, "log", "--no-merges", "--format=%H", "-n", "400").split()
    picked: list[tuple[str, list[str]]] = []
    code_exts = (".java", ".xml", ".sql", ".ts", ".vue", ".py", ".rs")
    for sha in log_shas:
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

    commits_with_high = 0
    commits_with_medium = 0
    total_high_findings = 0
    total_medium_findings = 0
    rule_counts: collections.Counter[str] = collections.Counter()
    flagged_details: list[dict[str, Any]] = []
    latencies_ms: list[float] = []

    for sha, files in picked:
        _git(wt, "checkout", "-q", "-f", "--detach", sha)
        rc, j, ms = _run_native_check(bin_path, wt, base_ref=f"{sha}~1")
        latencies_ms.append(ms)
        h_cnt = int(j.get("high_count", 0))
        m_cnt = int(j.get("medium_count", 0))
        findings = j.get("findings") or []
        if h_cnt > 0 or rc != 0:
            commits_with_high += 1
        if m_cnt > 0:
            commits_with_medium += 1
        total_high_findings += h_cnt
        total_medium_findings += m_cnt
        for f in findings:
            rule_counts[f"{f['severity']}:{f['code']}"] += 1
        if h_cnt > 0 or m_cnt > 0:
            subj = _git(wt, "log", "-1", "--format=%s", sha).strip()[:80]
            flagged_details.append({
                "commit": sha[:8],
                "subject": subj,
                "changedFileCount": len(files),
                "strictExitCode": rc,
                "highCount": h_cnt,
                "mediumCount": m_cnt,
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

    return {
        "repository": repo_label,
        "commitsEvaluated": len(picked),
        "strictBlockedCommits": commits_with_high,
        "strictFalseBlockRate": round(commits_with_high / len(picked), 4) if picked else 0.0,
        "commitsWithMediumReminders": commits_with_medium,
        "mediumReminderCommitRate": round(commits_with_medium / len(picked), 4) if picked else 0.0,
        "totalHighFindings": total_high_findings,
        "totalMediumFindings": total_medium_findings,
        "avgCheckCliMs": round(sum(latencies_ms) / len(latencies_ms), 2) if latencies_ms else 0.0,
        "p95CheckCliMs": _percentile(latencies_ms, 0.95),
        "ruleBreakdown": dict(sorted(rule_counts.items())),
        "commitsWithAnyFinding": flagged_details,
    }


def run_adversarial_injections(bin_path: str, mall_wt: Path, rvp_wt: Path) -> dict[str, Any]:
    p_portal = "mall-portal/src/main/java/com/macro/mall/portal/"

    def _apply_edit(wt: Path, rel: str, old: str, new: str) -> None:
        fp = wt / rel
        txt = fp.read_text(encoding="utf-8")
        if old not in txt:
            raise AssertionError(f"Anchor {old!r} not found in {rel}")
        fp.write_text(txt.replace(old, new, 1), encoding="utf-8", newline="")

    cases: list[dict[str, Any]] = [
        # --- 6 REAL-REPO CROSS-LAYER FAULTS ---
        {
            "id": "MALL_F1_UNBOUND_MAPPER_XML",
            "repo": "mall",
            "kind": "fault",
            "expectBlockInStrict": True,
            "expectedCode": "UNBOUND_MAPPER_XML_METHOD",
            "expectedTarget": "PortalOrderDao.xml",
            "edits": [(p_portal + "dao/PortalOrderDao.java", "    int releaseSkuStockLock(", "    int markPaidBatch(java.util.List<Long> ids);\n\n    int releaseSkuStockLock(")],
        },
        {
            "id": "MALL_F2_MBG_ENTITY_FIELD_WITHOUT_RESULTMAP",
            "repo": "mall",
            "kind": "fault",
            "expectBlockInStrict": True,
            "expectedCode": "ENTITY_FIELD_UNSYNCED",
            "expectedTarget": "OmsOrderMapper.xml",
            "edits": [("mall-mbg/src/main/java/com/macro/mall/model/OmsOrder.java", "    private static final long serialVersionUID", "    private String riskFlag;\n\n    private static final long serialVersionUID")],
        },
        {
            "id": "MALL_F3_DDL_COLUMN_WITHOUT_MBG_ENTITY",
            "repo": "mall",
            "kind": "fault",
            "expectBlockInStrict": True,
            "expectedCode": "DDL_COLUMN_UNSYNCED",
            "expectedTarget": "OmsOrder.java",
            "edits": [("document/sql/mall.sql", "CREATE TABLE `oms_order`  (", "CREATE TABLE `oms_order`  (\n  `risk_flag` varchar(16) DEFAULT NULL,")],
        },
        {
            "id": "MALL_F4_ORDER_STATUS_WRITE_BYPASS_ADVISORY",
            "repo": "mall",
            "kind": "fault",
            "expectBlockInStrict": False,
            "expectedCode": "BYPASS_WRITER_UNTOUCHED",
            "expectedTarget": "OrderTimeOutCancelTask.java",
            "edits": [(p_portal + "service/impl/OmsPortalOrderServiceImpl.java", "cancelOrder.setStatus(4);", "cancelOrder.setStatus(5);")],
        },
        {
            "id": "MALL_F5_RABBITMQ_DLX_PUBLISHER_DRIFT",
            "repo": "mall",
            "kind": "fault",
            "expectBlockInStrict": False,
            "expectedCode": "EVENT_CONSUMER_UNTOUCHED",
            "expectedTarget": "CancelOrderReceiver.java",
            "edits": [(p_portal + "component/CancelOrderSender.java", "amqpTemplate.convertAndSend(QueueEnum.QUEUE_TTL_ORDER_CANCEL.getExchange()", "Long ttlAdjusted = delayTimes * 2L;\n        amqpTemplate.convertAndSend(QueueEnum.QUEUE_TTL_ORDER_CANCEL.getExchange()")],
        },
        {
            "id": "RVP_F6_SHARED_CACHE_LOGIC_DRIFT",
            "repo": "rvp",
            "kind": "fault",
            "expectBlockInStrict": False,
            "expectedCode": "CACHE_CHANNEL_UNTOUCHED",
            "expectedTarget": "OssFactory.java",
            "commitDiff": "ae882b8e",
        },
        # --- 7 REAL-REPO BENIGN NEGATIVE CONTROLS ---
        {
            "id": "MALL_N1_TRAILING_COMMENT_ON_STATUS_WRITE",
            "repo": "mall",
            "kind": "clean",
            "edits": [(p_portal + "service/impl/OmsPortalOrderServiceImpl.java", "cancelOrder.setStatus(4);", "cancelOrder.setStatus(4); // closed")],
        },
        {
            "id": "MALL_N2_OWN_LINE_COMMENT_IN_CANCEL_ORDER",
            "repo": "mall",
            "kind": "clean",
            "edits": [(p_portal + "service/impl/OmsPortalOrderServiceImpl.java", "            cancelOrder.setStatus(4);", "            // mark order closed\n            cancelOrder.setStatus(4);")],
        },
        {
            "id": "MALL_N3_BLANK_LINE_IN_CANCEL_ORDER",
            "repo": "mall",
            "kind": "clean",
            "edits": [(p_portal + "service/impl/OmsPortalOrderServiceImpl.java", "            cancelOrder.setStatus(4);", "\n            cancelOrder.setStatus(4);")],
        },
        {
            "id": "MALL_N4_READ_ONLY_QUERY_COMMENT",
            "repo": "mall",
            "kind": "clean",
            "edits": [(p_portal + "service/impl/OmsPortalOrderServiceImpl.java", "List<OmsOrder> cancelOrderList = orderMapper.selectByExample(example);", "List<OmsOrder> cancelOrderList = orderMapper.selectByExample(example); // read-only")],
        },
        {
            "id": "MALL_N5_INLINE_COTOUCH_ACK_SUPPRESSION",
            "repo": "mall",
            "kind": "clean",
            "edits": [(p_portal + "service/impl/OmsPortalOrderServiceImpl.java", "cancelOrder.setStatus(4);", "cancelOrder.setStatus(5); // cotouch-ack: OrderTimeOutCancelTask, OmsOrderServiceImpl, CancelOrderReceiver")],
        },
        {
            "id": "RVP_N6_REAL_COMMIT_91A71F5C_LOG_ERROR_TEXT",
            "repo": "rvp",
            "kind": "clean",
            "commitDiff": "91a71f5c",
        },
        {
            "id": "RVP_N7_REAL_COMMIT_42B5DD19_ELSE_LOG_INFO",
            "repo": "rvp",
            "kind": "clean",
            "commitDiff": "42b5dd19",
        },
    ]

    results: list[dict[str, Any]] = []
    tp = fn = fp = tn = 0
    for c in cases:
        wt = mall_wt if c["repo"] == "mall" else rvp_wt
        base_sha = MALL_BASE if c["repo"] == "mall" else RVP_BASE
        if "commitDiff" in c:
            c_sha = c["commitDiff"]
            _git(wt, "checkout", "-q", "-f", "--detach", c_sha)
            rc, j, ms = _run_native_check(bin_path, wt, base_ref=f"{c_sha}~1")
        else:
            _git(wt, "checkout", "-q", "-f", "--detach", base_sha)
            for rel, old, new in c["edits"]:
                _apply_edit(wt, rel, old, new)
            rc, j, ms = _run_native_check(bin_path, wt)

        findings = j.get("findings") or []
        targets = [Path(f.get("target_file") or "").name for f in findings]
        codes = [f.get("code") for f in findings]
        h_cnt = int(j.get("high_count", 0))
        m_cnt = int(j.get("medium_count", 0))
        sup_cnt = int(j.get("suppressed_count", 0))
        if c["kind"] == "fault":
            hit = (c["expectedCode"] in codes) and (c["expectedTarget"] in targets)
            strict_ok = rc == (1 if c["expectBlockInStrict"] else 0)
            if hit and strict_ok:
                tp += 1
            else:
                fn += 1
            results.append({
                "id": c["id"],
                "repo": c["repo"],
                "kind": "fault",
                "matchedExpected": hit,
                "strictGateMatchedExpected": strict_ok,
                "strictExitCode": rc,
                "highCount": h_cnt,
                "mediumCount": m_cnt,
                "latencyMs": round(ms, 2),
                "codes": sorted(set(codes)),
                "flaggedTargets": sorted(set(targets)),
            })
        else:
            has_noise = len(findings) > 0 or rc != 0
            if has_noise:
                fp += 1
            else:
                tn += 1
            results.append({
                "id": c["id"],
                "repo": c["repo"],
                "kind": "clean",
                "falseAlarm": has_noise,
                "strictExitCode": rc,
                "highCount": h_cnt,
                "mediumCount": m_cnt,
                "suppressedCount": sup_cnt,
                "latencyMs": round(ms, 2),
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

    return {
        "faultsCaught": tp,
        "faultsTotal": tp + fn,
        "falseAlarms": fp,
        "cleanControlsTotal": fp + tn,
        "scenarios": results,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Run real-repository historical replay & adversarial injection audit via native cotouch CLI.")
    ap.add_argument("--mall-dir", default="https://github.com/macrozheng/mall.git")
    ap.add_argument("--rvp-dir", default="https://github.com/dromara/RuoYi-Vue-Plus.git")
    ap.add_argument("--commits-per-repo", type=int, default=40)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    bin_path, source_label = _resolve_cotouch_bin()
    bin_meta = _binary_info(bin_path, source_label)

    t0 = time.perf_counter()
    tmp_root = Path(tempfile.mkdtemp(prefix="cotouch_real_audit_"))
    try:
        mall_wt = _clone_isolated(
            args.mall_dir,
            MALL_BASE,
            tmp_root / "mall",
            "https://github.com/macrozheng/mall.git",
        )
        rvp_wt = _clone_isolated(
            args.rvp_dir,
            RVP_BASE,
            tmp_root / "rvp",
            "https://github.com/dromara/RuoYi-Vue-Plus.git",
        )

        adv = run_adversarial_injections(bin_path, mall_wt, rvp_wt)
        hist_mall = replay_historical_commits(bin_path, mall_wt, "macrozheng/mall", limit=args.commits_per_repo)
        hist_rvp = replay_historical_commits(bin_path, rvp_wt, "dromara/RuoYi-Vue-Plus", limit=args.commits_per_repo)

        tot_commits = hist_mall["commitsEvaluated"] + hist_rvp["commitsEvaluated"]
        tot_high_commits = hist_mall["strictBlockedCommits"] + hist_rvp["strictBlockedCommits"]
        tot_med_commits = hist_mall["commitsWithMediumReminders"] + hist_rvp["commitsWithMediumReminders"]
        high_rate = (tot_high_commits / tot_commits) if tot_commits else 0.0
        med_rate = (tot_med_commits / tot_commits) if tot_commits else 0.0

        report = {
            "auditSchemaVersion": 2,
            "engine": "native-rust",
            "cotouchVersion": bin_meta["version"],
            "binarySha256": bin_meta["sha256"],
            "binarySource": bin_meta["source"],
            "elapsedSec": round(time.perf_counter() - t0, 2),
            "historicalReplaySummary": {
                "totalCommitsEvaluated": tot_commits,
                "strictBlockedCommits": tot_high_commits,
                "strictFalseBlockRate": round(high_rate, 4),
                "commitsWithMediumReminders": tot_med_commits,
                "mediumReminderCommitRate": round(med_rate, 4),
                "repositories": [hist_mall, hist_rvp],
            },
            "realRepoAdversarialSuite": adv,
        }
        if args.out:
            out_p = Path(args.out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        print(f"Real-Repo Audit (v{bin_meta['version']} native-rust, binary SHA-256 {bin_meta['sha256'][:12]}..., {report['elapsedSec']}s)")
        print(
            f"  Historical Replay ({tot_commits} real commits): "
            f"strict HIGH blocks = {tot_high_commits}/{tot_commits} ({high_rate*100:.1f}%), "
            f"MEDIUM reminders = {tot_med_commits}/{tot_commits} ({med_rate*100:.1f}%)"
        )
        print(
            f"  Real-Repo Adversarial Suite: Caught = {adv['faultsCaught']}/{adv['faultsTotal']}, "
            f"False Alarms = {adv['falseAlarms']}/{adv['cleanControlsTotal']}"
        )

        gate_ok = (
            tot_commits >= 80
            and tot_high_commits == 0
            and med_rate < 0.05
            and adv["faultsCaught"] == adv["faultsTotal"]
            and adv["falseAlarms"] == 0
        )
        return 0 if gate_ok else 1
    finally:
        _rmtree(tmp_root)


if __name__ == "__main__":
    raise SystemExit(main())
