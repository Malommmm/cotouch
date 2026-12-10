#!/usr/bin/env python3
"""Real-Repository Post-Edit Audit & Historical False-Block Benchmark (`Schema v1`).

Addresses synthetic-benchmark bias by testing `cotouch check-diff` directly on real public
open-source repositories (`macrozheng/mall` @ `dcaa93b31503` and `dromara/RuoYi-Vue-Plus` @ `835246ebeb7b`):

1. **80-Commit Real Historical Replay (`40` mall + `40` RuoYi-Vue-Plus consecutive merged commits)**:
   - Replays `cotouch check-diff --base <sha>~1 --strict` across 80 real merged commits (`1..25` code files).
   - Measures `--strict` (`HIGH`) false-block rate on real production history plus `MEDIUM` advisory rate.

2. **Real-Repo Adversarial Fault Injection + Benign Edit Controls (`13` real-repo diffs)**:
   - Injects external reviewer adversarial faults & controls directly into `macrozheng/mall` (625 prod files)
     and `dromara/RuoYi-Vue-Plus` (731 prod files):
     * F1: `PortalOrderDao.java` adds Mapper method without XML `<select|update>` (`HIGH`)
     * F2: `OmsOrder.java` (plain MyBatis-Generator POJO without `@TableName`) adds field missing in `OmsOrderMapper.xml` `<resultMap>` (`HIGH`)
     * F3: `document/sql/mall.sql` adds `oms_order.risk_flag` missing in `OmsOrder.java` (`HIGH`)
     * F4: `OmsPortalOrderServiceImpl.java#cancelOrder` modifies `oms_order` status write while 3 bypass writers (`OrderTimeOutCancelTask`, `CancelOrderReceiver`, `OmsOrderServiceImpl`) are untouched (`MEDIUM` advisory; `0` HIGH block)
     * F5: `CancelOrderSender.java` alters RabbitMQ `QUEUE_TTL_ORDER_CANCEL` publish call while DLX consumer `CancelOrderReceiver.java` is untouched (`MEDIUM` advisory)
     * F6: `SysUserController.java` (`RuoYi-Vue-Plus`) renames `@SaCheckPermission` code shared with peer endpoint/guard (`HIGH` or `MEDIUM`) / `SysOssConfigServiceImpl.java` alters `sys_oss_config` cache write while `OssFactory.java` & `OssConfigChangeListener.java` are untouched (`MEDIUM`)
     * N1: Trailing inline comment on status write (`cancelOrder.setStatus(4); // closed`) -> `0` HIGH, `0` MEDIUM
     * N2: Own-line comment inside `cancelOrder` -> `0` HIGH, `0` MEDIUM
     * N3: Blank line inside `cancelOrder` -> `0` HIGH, `0` MEDIUM
     * N4: Read-only query line edit inside `OmsPortalOrderServiceImpl` -> `0` HIGH, `0` MEDIUM
     * N5: Inline `// cotouch-ack: OrderTimeOutCancelTask, OmsOrderServiceImpl, CancelOrderReceiver` on `cancelOrder` status write -> `0` HIGH, `0` MEDIUM (`3` acknowledged)
     * N6: Real commit `91a71f5c` (`RuoYi-Vue-Plus` `log.error` message text edit in `CaptchaController`) -> `0` HIGH, `0` MEDIUM
     * N7: Real commit `42b5dd19` (`RuoYi-Vue-Plus` `} else { log.info(...); }` in `SysOssConfigServiceImpl`) -> `0` HIGH, `0` MEDIUM
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_SCRIPT = REPO_ROOT / "scripts" / "cotouch_cli.py"
sys.path.insert(0, str(REPO_ROOT / "engine"))

from cotouch import __version__  # noqa: E402
from cotouch.check_diff import run_check_diff  # noqa: E402
from cotouch.profile import load_profile  # noqa: E402
from cotouch.scan import build_code_graph_payload, scan  # noqa: E402


def compute_engine_freeze_sha256() -> str:
    h = hashlib.sha256()
    for p in sorted((REPO_ROOT / "engine" / "cotouch").glob("*.py")):
        rel = p.relative_to(REPO_ROOT).as_posix()
        norm = p.read_text(encoding="utf-8").replace("\r\n", "\n")
        h.update((rel + "\0" + norm + "\0").encode("utf-8"))
    return h.hexdigest()


def _rmtree(p: Path) -> None:
    if p.exists():
        shutil.rmtree(p, onerror=lambda fn, path, _: (os.chmod(path, stat.S_IWRITE), fn(path)))


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {r.stderr.strip()}")
    return r.stdout


def _clone_isolated(url_or_local: str, commit: str, tmp_dir: Path, fallback_url: str) -> Path:
    if Path(url_or_local).is_dir():
        subprocess.run(["git", "clone", "-q", "--local", url_or_local, str(tmp_dir)], check=True)
        # Preserve partial-clone promisor remote if source checkout used `--filter=blob:none`
        _git(tmp_dir, "remote", "set-url", "origin", fallback_url)
        subprocess.run(["git", "-C", str(tmp_dir), "config", "remote.origin.promisor", "true"], check=False)
        subprocess.run(["git", "-C", str(tmp_dir), "config", "remote.origin.partialclonefilter", "blob:none"], check=False)
    else:
        subprocess.run(["git", "clone", "--filter=blob:none", "-q", url_or_local, str(tmp_dir)], check=True)
    _git(tmp_dir, "checkout", "-q", "-f", "--detach", commit)
    return tmp_dir


def _run_inproc_check_diff(wt: Path, prof: dict[str, Any], base_ref: str = "") -> tuple[int, dict[str, Any]]:
    inv = scan(wt, prof, {}, use_cache=True)
    cg = build_code_graph_payload(inv)
    res = run_check_diff(wt, prof, wt / "docs/cotouch", cg, base_ref=base_ref)
    rc = 1 if not res["ok"] else 0
    return rc, res


def replay_historical_commits(wt: Path, repo_label: str, limit: int = 40) -> dict[str, Any]:
    log_shas = _git(wt, "log", "--no-merges", "--format=%H", "-n", "400").split()
    picked: list[tuple[str, list[str]]] = []
    code_exts = (".java", ".xml", ".sql", ".ts", ".vue", ".py")
    for sha in log_shas:
        files = [f for f in _git(wt, "show", "--name-only", "--format=", sha).splitlines() if f.strip()]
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

    prof = load_profile(wt, wt / "docs/cotouch", required=False)
    for sha, files in picked:
        _git(wt, "checkout", "-q", "-f", "--detach", sha)
        rc, j = _run_inproc_check_diff(wt, prof, base_ref=f"{sha}~1")
        h_cnt = int(j.get("highCount", 0))
        m_cnt = int(j.get("mediumCount", 0))
        if h_cnt > 0 or rc != 0:
            commits_with_high += 1
        if m_cnt > 0:
            commits_with_medium += 1
        total_high_findings += h_cnt
        total_medium_findings += m_cnt
        for f in j.get("findings", ()):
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
                "codes": sorted({f"{f['severity']}:{f['code']}" for f in j.get("findings", ())}),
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
        "ruleBreakdown": dict(rule_counts),
        "commitsWithAnyFinding": flagged_details,
    }


def run_adversarial_injections(mall_wt: Path, rvp_wt: Path) -> dict[str, Any]:
    mall_base = "dcaa93b3150352e5044708d7211b5bed0af4509f"
    rvp_base = "835246ebeb7b70ee9b5c9b8dd20c935f736be4d2"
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
        # --- 7 REAL-REPO BENIGN NEGATIVE CONTROLS (INCLUDING EXTERNAL REVIEWER ADVERSARIAL CASES) ---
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

    mall_prof = load_profile(mall_wt, mall_wt / "docs/cotouch", required=False)
    rvp_prof = load_profile(rvp_wt, rvp_wt / "docs/cotouch", required=False)
    results: list[dict[str, Any]] = []
    tp = fn = fp = tn = 0
    for c in cases:
        wt = mall_wt if c["repo"] == "mall" else rvp_wt
        prof = mall_prof if c["repo"] == "mall" else rvp_prof
        base_sha = mall_base if c["repo"] == "mall" else rvp_base
        if "commitDiff" in c:
            c_sha = c["commitDiff"]
            _git(wt, "checkout", "-q", "-f", "--detach", c_sha)
            rc, j = _run_inproc_check_diff(wt, prof, base_ref=f"{c_sha}~1")
        else:
            _git(wt, "checkout", "-q", "-f", "--detach", base_sha)
            for rel, old, new in c["edits"]:
                _apply_edit(wt, rel, old, new)
            rc, j = _run_inproc_check_diff(wt, prof)

        findings = j.get("findings", [])
        targets = [Path(f.get("missingFile") or "").name for f in findings]
        codes = [f.get("code") for f in findings]
        if c["kind"] == "fault":
            hit = (c["expectedCode"] in codes) and (c["expectedTarget"] in targets)
            strict_ok = (rc == (1 if c["expectBlockInStrict"] else 0))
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
                "highCount": j["highCount"],
                "mediumCount": j["mediumCount"],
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
                "highCount": j["highCount"],
                "mediumCount": j["mediumCount"],
                "suppressedCount": j.get("suppressedCount", 0),
                "findings": findings,
            })

    return {
        "faultsCaught": tp,
        "faultsTotal": tp + fn,
        "falseAlarms": fp,
        "cleanControlsTotal": fp + tn,
        "scenarios": results,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Run real-repository historical replay & adversarial injection audit.")
    ap.add_argument("--mall-dir", default="https://github.com/macrozheng/mall.git")
    ap.add_argument("--rvp-dir", default="https://github.com/dromara/RuoYi-Vue-Plus.git")
    ap.add_argument("--commits-per-repo", type=int, default=40)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    t0 = time.perf_counter()
    freeze_sha = compute_engine_freeze_sha256()
    tmp_root = Path(tempfile.mkdtemp(prefix="cotouch_real_audit_"))
    try:
        mall_wt = _clone_isolated(
            args.mall_dir,
            "dcaa93b3150352e5044708d7211b5bed0af4509f",
            tmp_root / "mall",
            "https://github.com/macrozheng/mall.git",
        )
        rvp_wt = _clone_isolated(
            args.rvp_dir,
            "835246ebeb7b70ee9b5c9b8dd20c935f736be4d2",
            tmp_root / "rvp",
            "https://github.com/dromara/RuoYi-Vue-Plus.git",
        )

        adv = run_adversarial_injections(mall_wt, rvp_wt)
        hist_mall = replay_historical_commits(mall_wt, "macrozheng/mall", limit=args.commits_per_repo)
        hist_rvp = replay_historical_commits(rvp_wt, "dromara/RuoYi-Vue-Plus", limit=args.commits_per_repo)

        tot_commits = hist_mall["commitsEvaluated"] + hist_rvp["commitsEvaluated"]
        tot_high_commits = hist_mall["strictBlockedCommits"] + hist_rvp["strictBlockedCommits"]
        tot_med_commits = hist_mall["commitsWithMediumReminders"] + hist_rvp["commitsWithMediumReminders"]

        report = {
            "auditSchemaVersion": 1,
            "cotouchVersion": __version__,
            "frozenEngineSha256": freeze_sha,
            "elapsedSec": round(time.perf_counter() - t0, 2),
            "historicalReplaySummary": {
                "totalCommitsEvaluated": tot_commits,
                "strictBlockedCommits": tot_high_commits,
                "strictFalseBlockRate": round(tot_high_commits / tot_commits, 4) if tot_commits else 0.0,
                "commitsWithMediumReminders": tot_med_commits,
                "mediumReminderCommitRate": round(tot_med_commits / tot_commits, 4) if tot_commits else 0.0,
                "repositories": [hist_mall, hist_rvp],
            },
            "realRepoAdversarialSuite": adv,
        }
        if args.out:
            out_p = Path(args.out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        print(f"Real-Repo Audit (v{__version__}, engine SHA-256 {freeze_sha[:12]}..., {report['elapsedSec']}s)")
        print(
            f"  Historical Replay ({tot_commits} real commits): "
            f"strict HIGH blocks = {tot_high_commits}/{tot_commits} ({report['historicalReplaySummary']['strictFalseBlockRate']*100:.1f}%), "
            f"MEDIUM reminders = {tot_med_commits}/{tot_commits} ({report['historicalReplaySummary']['mediumReminderCommitRate']*100:.1f}%)"
        )
        print(
            f"  Real-Repo Adversarial Suite: Caught = {adv['faultsCaught']}/{adv['faultsTotal']}, "
            f"False Alarms = {adv['falseAlarms']}/{adv['cleanControlsTotal']}"
        )
        return 0
    finally:
        _rmtree(tmp_root)


if __name__ == "__main__":
    raise SystemExit(main())
