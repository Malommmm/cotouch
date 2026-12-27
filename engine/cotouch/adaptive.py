from __future__ import annotations

import collections
import hashlib
import math
import re
from typing import Any

from .scan import is_production_source, is_test_source

DEFAULT_PPR_WEIGHTS: dict[str, float] = {
    "IMPLEMENTS": 1.0, "BINDS_XML": 1.0, "RENDERS_VIEW": 0.95, "MAPS_STORE": 0.95,
    "MANAGES_ENTITY": 0.9, "MAPS_TABLE": 0.85,
    "CALLS_REPO_WRITE": 0.9, "CALLS_REPO": 0.8,
    "PUBLISHES_EVENT": 0.9, "HANDLES_EVENT": 0.9, "DEFERS_AFTER_COMMIT": 0.9,
    "NAVIGATES_TO": 0.7,
    "ADVISES": 0.85,
    "CHECKS_PERMISSION": 0.85, "GUARDS_UI_PERMISSION": 0.85,
    "EVICTS_KEY": 0.85, "WRITES_STORAGE": 0.85, "CACHES_KEY": 0.75, "LOCKS_KEY": 0.85,
    "READS_CONFIG": 0.65,
    "WRITES_TABLE": 0.85, "LOCKS_TABLE": 0.85, "READS_TABLE": 0.6,
    "WRITES_STORE": 0.85, "READS_STORE": 0.65,
    "CALLS_HTTP": 0.85, "HANDLED_BY": 0.85,
    "RETURNS_DTO": 0.85, "ACCEPTS_DTO": 0.85,
    "USES_CONTRACT": 0.8, "USES_ENTITY": 0.8,
    "USES_CONVERT": 0.75, "CONVERTS_TYPE": 0.75,
    "DEPENDS_ON": 0.6, "FE_IMPORTS": 0.65,
    "USES_ENUM": 0.3, "USES_CONSTANTS": 0.2,
}

_VIRTUAL_BRIDGE_PREFIXES = (
    "api:", "db:table:", "state:store:", "event:", "cache:", "lock:", "perm:", "config:",
)
_READ_HTTP_VERBS = frozenset({"GET", "HEAD", "OPTIONS"})
_MUTATION_HTTP_VERBS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_GENERIC_ENUM_STOPWORDS = frozenset({
    "ENABLE", "ENABLED", "DISABLE", "DISABLED", "ACTIVE", "INACTIVE", "NORMAL", "DELETED",
    "YES", "NO", "TRUE", "FALSE", "NONE", "NULL", "UNKNOWN", "OTHER", "DEFAULT", "ALL",
    "OPEN", "CLOSE", "CLOSED", "SUCCESS", "FAIL", "FAILED", "ERROR", "OK", "PENDING",
    "CREATE", "CREATED", "UPDATE", "UPDATED", "DELETE", "ADD", "EDIT", "REMOVE", "VIEW",
    "LIST", "DETAIL", "EXPORT", "IMPORT", "READ", "WRITE", "PASS", "REJECT", "CANCEL",
    "WAIT", "INIT", "DONE", "FINISH", "FINISHED", "RUNNING", "STOPPED", "DRAFT",
    "ASC", "DESC", "INFO", "WARN", "DEBUG", "TRACE", "FATAL",
    "ADMIN", "USER", "GUEST", "SYSTEM", "PUBLIC", "PRIVATE", "INTERNAL", "EXTERNAL",
    "START", "END", "BEGIN", "STOP", "PAUSE", "RESUME", "RETRY", "TIMEOUT",
    "FIRST", "LAST", "NEXT", "PREV", "LEFT", "RIGHT", "TOP", "BOTTOM",
    "PRIMARY", "SECONDARY", "WARNING", "DANGER", "LIGHT", "DARK",
})
_MAX_VIRTUAL_HUB_DEGREE = 40
_NON_PERM_GUARD_ANNOTS = frozenset({
    "RestController", "Controller", "Service", "Component", "Repository", "Configuration",
    "Slf4j", "Log4j", "Log4j2", "Log", "Data", "Getter", "Setter",
    "RequiredArgsConstructor", "AllArgsConstructor", "NoArgsConstructor", "Builder",
    "CrossOrigin", "RequestMapping", "GetMapping", "PostMapping", "PutMapping",
    "DeleteMapping", "PatchMapping", "ResponseBody", "ResponseStatus", "RestControllerAdvice",
    "ControllerAdvice", "ExceptionHandler", "Validated", "Valid", "Transactional",
    "Async", "Scheduled", "PermitAll", "Anonymous", "IgnoreAuth", "NoAuth", "TenantIgnore",
})
_PERM_GUARD_ANNOT_RE = re.compile(
    r"(?:PreAuthorize|PostAuthorize|Secured|RolesAllowed|SaCheckPermission|SaCheckRole|Auth|Perm|Role|Guard|Access|Security)",
    re.I,
)
_WRITE_ONLY_ASPECT_RE = re.compile(
    r"(?:Write(?:Aspect|Guard|Interceptor)|Mutation(?:Aspect|Guard)|RepeatSubmit|Idempotent)",
    re.I,
)
_API_MUTATION_TOKENS = frozenset({
    "save", "create", "add", "insert", "update", "edit", "modify", "delete", "remove",
    "submit", "approve", "reject", "cancel", "close", "bind", "unbind", "import", "upload",
    "sync", "rebuild", "run", "execute", "apply", "assign", "grant", "revoke", "reset",
    "publish", "archive", "lock", "unlock", "forward", "return", "withdraw", "endorse", "sign",
    "pay", "refund", "transfer", "confirm", "commit", "settle", "audit", "send", "notify",
    "dispatch", "trigger", "start", "stop", "enable", "disable", "activate", "deactivate",
    "login", "logout", "register", "merge", "split", "restore", "rollback", "revert", "clear", "purge",
})
_API_READONLY_QUERY_TOKENS = frozenset({
    "preview", "check", "precheck", "validate", "verify", "query", "search", "list", "page",
    "get", "detail", "details", "count", "stat", "stats", "export", "download", "calc",
    "calculate", "diff", "compare", "parse", "inspect", "exists",
})


def _split_action_tokens(ident: str) -> list[str]:
    if not ident:
        return []
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", ident)
    return [t.lower() for t in re.split(r"[^A-Za-z0-9]+", spaced) if t]


def _handler_delegates_db_write(
    handler: str,
    ctrl_nid: str,
    ctrl_meta: dict[str, Any],
    nodes: dict[str, dict[str, Any]],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
) -> bool:
    if not handler or not ctrl_nid:
        return False
    called_syms = set((ctrl_meta.get("functionCalls") or {}).get(handler) or ())
    if not called_syms:
        return False
    cand_targets: set[str] = set()
    for oe in out_by.get(ctrl_nid, ()):
        rel = oe.get("relation")
        tgt = str(oe.get("target") or "")
        if not tgt:
            continue
        if rel == "CALLS_REPO_WRITE" and (not oe.get("symbols") or (set(oe.get("symbols") or ()) & called_syms)):
            return True
        if rel in ("DEPENDS_ON", "CALLS_REPO"):
            cand_targets.add(tgt)
            for ie in in_by.get(tgt, ()):
                if ie.get("relation") == "IMPLEMENTS" and ie.get("source"):
                    cand_targets.add(str(ie["source"]))
    for cnid in cand_targets:
        cmeta = nodes.get(cnid) or {}
        cmwt = cmeta.get("methodWriteTables")
        if isinstance(cmwt, dict) and any(cmwt.get(fn) for fn in called_syms):
            return True
    return False


def _classify_endpoint_effect_kind(
    verb: str,
    path_str: str,
    handler: str,
    ctrl_nid: str,
    ctrl_meta: dict[str, Any],
    nodes: dict[str, dict[str, Any]],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
) -> str:
    if verb in _READ_HTTP_VERBS:
        return "READ"
    if verb not in _MUTATION_HTTP_VERBS:
        return "OTHER"
    mwt = ctrl_meta.get("methodWriteTables")
    if isinstance(mwt, dict) and handler and mwt.get(handler):
        return "MUTATION"
    if _handler_delegates_db_write(handler, ctrl_nid, ctrl_meta, nodes, out_by, in_by):
        return "MUTATION"
    if verb == "POST":
        h_toks = _split_action_tokens(handler)
        segs = [
            seg for seg in (path_str or "").strip("/").split("/")
            if seg and not (seg.startswith("{") and seg.endswith("}")) and not seg.startswith(":")
        ]
        last_seg = segs[-1] if segs else ""
        p_toks = _split_action_tokens(last_seg)
        all_toks = set(h_toks) | set(p_toks)
        if not (all_toks & _API_MUTATION_TOKENS):
            is_read_h = bool(h_toks and (h_toks[0] in _API_READONLY_QUERY_TOKENS or h_toks[-1] in _API_READONLY_QUERY_TOKENS))
            is_read_p = bool(p_toks and (p_toks[0] in _API_READONLY_QUERY_TOKENS or p_toks[-1] in _API_READONLY_QUERY_TOKENS))
            if is_read_h or is_read_p:
                return "READ_POST"
    return "MUTATION"


def _is_perm_guard_annot(ga: Any) -> bool:
    if not isinstance(ga, dict):
        return False
    name = str(ga.get("name") or "").rsplit(".", 1)[-1].strip()
    if not name or name in _NON_PERM_GUARD_ANNOTS:
        return False
    return bool(_PERM_GUARD_ANNOT_RE.search(name))


def _is_virtual_nid(nid: str) -> bool:
    return nid.startswith(_VIRTUAL_BRIDGE_PREFIXES)


def _short_name(nid: str) -> str:
    if nid.startswith("be:class:"):
        return nid[len("be:class:"):].rsplit(".", 1)[-1]
    if nid.startswith("api:"):
        return nid[len("api:"):]
    if ":" in nid:
        return nid.rsplit(":", 1)[-1]
    return nid


def _repo_alias_of(fpath: str) -> str:
    if ":" in fpath and not (len(fpath) >= 2 and fpath[1] == ":"):
        return fpath.split(":", 1)[0]
    return ""


def _strip_repo_alias(fpath: str) -> str:
    if ":" in fpath and not (len(fpath) >= 2 and fpath[1] == ":"):
        return fpath.split(":", 1)[1]
    return fpath


def _is_prod_file(fpath: str) -> bool:
    if not fpath:
        return False
    rel = _strip_repo_alias(fpath)
    return is_production_source(rel) and not is_test_source(rel) and not rel.lower().endswith(".d.ts")


def _dir_bucket(fpath: str, levels_up: int = 1) -> str:
    alias = ""
    raw = fpath
    if ":" in fpath and not (len(fpath) >= 2 and fpath[1] == ":"):
        alias, raw = fpath.split(":", 1)
    parts = [p for p in raw.replace("\\", "/").split("/") if p]
    if len(parts) <= levels_up:
        base = parts[0] if parts else ""
    else:
        base = "/".join(parts[:-levels_up])
    return f"{alias}:{base}" if alias else base


def _log_comb(n: int, k: int) -> float:
    if k < 0 or k > n:
        return float("-inf")
    if k == 0 or k == n:
        return 0.0
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def hypergeom_upper_tail_p(pop_n: int, pop_k: int, sample_n: int, hits_k: int) -> float:
    """Exact upper-tail hypergeometric p-value P(X >= hits_k) via math.lgamma."""
    if hits_k <= 0:
        return 1.0
    if pop_n <= 0 or pop_k <= 0 or sample_n <= 0:
        return 0.0
    pop_k = min(pop_k, pop_n)
    sample_n = min(sample_n, pop_n)
    max_x = min(pop_k, sample_n)
    if hits_k > max_x:
        return 0.0
    min_x = max(hits_k, sample_n - (pop_n - pop_k))
    log_denom = _log_comb(pop_n, sample_n)
    total = 0.0
    for x in range(min_x, max_x + 1):
        lp = _log_comb(pop_k, x) + _log_comb(pop_n - pop_k, sample_n - x) - log_denom
        total += math.exp(lp)
    return min(1.0, max(0.0, total))


def learn_repo_edge_weights(
    cg: dict[str, Any],
    evo_idx: dict[str, Any] | None,
    prior_weights: dict[str, float] | None = None,
    *,
    max_train_commits: int = 120,
    shrinkage_tau: float = 12.0,
    learning_rate: float = 0.45,
    min_weight: float = 0.12,
    max_weight: float = 1.35,
) -> dict[str, Any]:
    """Calibrate per-relation PPR conductance weights from focused co-change commits."""
    weights = dict(DEFAULT_PPR_WEIGHTS)
    if prior_weights:
        for rel, val in prior_weights.items():
            try:
                weights[str(rel)] = float(val)
            except (TypeError, ValueError):
                continue

    if (
        not isinstance(cg, dict)
        or cg.get("localSubgraph") is True
        or not evo_idx
        or not evo_idx.get("available")
        or not evo_idx.get("fileList")
        or not evo_idx.get("commits")
    ):
        return {
            "calibrated": False,
            "commitsUsed": 0,
            "weights": weights,
            "relationStats": {},
        }

    file_list = evo_idx["fileList"]
    n_files = len(file_list)
    focused_commits: list[set[str]] = []
    # Preserve evo_idx["commits"] insertion order (newest-first); never sort hex SHAs.
    for _sha, idxs in evo_idx["commits"].items():
        if not isinstance(idxs, (list, tuple)):
            continue
        cfiles = {
            str(file_list[i])
            for i in idxs
            if isinstance(i, int) and 0 <= i < n_files and file_list[i]
        }
        if 2 <= len(cfiles) <= 12:
            focused_commits.append(cfiles)
            if len(focused_commits) >= max_train_commits:
                break

    if len(focused_commits) < 5:
        return {
            "calibrated": False,
            "commitsUsed": 0,
            "weights": weights,
            "relationStats": {},
        }

    nodes: dict[str, dict[str, Any]] = cg.get("nodes") or {}
    edges: list[dict[str, Any]] = cg.get("edges") or []

    rel_adj: dict[str, dict[str, set[str]]] = collections.defaultdict(lambda: collections.defaultdict(set))
    virt_inc: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)

    for e in edges:
        src = str(e.get("source") or "")
        tgt = str(e.get("target") or "")
        rel = str(e.get("relation") or "")
        if not src or not tgt or not rel or src == tgt:
            continue
        src_virt = _is_virtual_nid(src)
        tgt_virt = _is_virtual_nid(tgt)
        if not src_virt and not tgt_virt:
            s_file = str((nodes.get(src) or {}).get("file") or "")
            t_file = str((nodes.get(tgt) or {}).get("file") or "")
            if s_file and t_file and s_file != t_file:
                rel_adj[rel][s_file].add(t_file)
                rel_adj[rel][t_file].add(s_file)
        elif src_virt and not tgt_virt:
            t_file = str((nodes.get(tgt) or {}).get("file") or "")
            if t_file:
                virt_inc[src].append((t_file, rel))
        elif tgt_virt and not src_virt:
            s_file = str((nodes.get(src) or {}).get("file") or "")
            if s_file:
                virt_inc[tgt].append((s_file, rel))

    for _vnid, inc_list in virt_inc.items():
        distinct_files = {f for f, _ in inc_list}
        if len(distinct_files) < 2 or len(distinct_files) > _MAX_VIRTUAL_HUB_DEGREE:
            continue
        uniq_inc = sorted(set(inc_list))
        for i, (fa, r1) in enumerate(uniq_inc):
            for fb, r2 in uniq_inc[i + 1:]:
                if fa == fb:
                    continue
                rel_adj[r1][fa].add(fb)
                rel_adj[r1][fb].add(fa)
                rel_adj[r2][fa].add(fb)
                rel_adj[r2][fb].add(fa)

    exposure: dict[str, float] = collections.defaultdict(float)
    hits: dict[str, float] = collections.defaultdict(float)
    for cfiles in focused_commits:
        for rel, adj in rel_adj.items():
            for u in cfiles:
                raw_nbrs = adj.get(u)
                if not raw_nbrs:
                    continue
                u_alias = _repo_alias_of(u)
                # Separate sibling Git repos (`web:*`, `admin:*`) cannot co-appear in `root`'s single-repo `evo_idx`
                nbrs = [v for v in raw_nbrs if _repo_alias_of(v) == u_alias]
                if not nbrs:
                    continue
                exposure[rel] += 1.0
                hit_cnt = sum(1 for v in nbrs if v in cfiles)
                if hit_cnt:
                    hits[rel] += hit_cnt / len(nbrs)

    total_exp = sum(exposure.values())
    if total_exp <= 0.0:
        return {
            "calibrated": False,
            "commitsUsed": 0,
            "weights": weights,
            "relationStats": {},
        }

    p_bar = sum(hits.values()) / total_exp
    relation_stats: dict[str, dict[str, float]] = {}
    for rel in sorted(set(weights) | set(exposure)):
        w_prior = float(weights.get(rel, 0.7))
        nr = exposure.get(rel, 0.0)
        hr = hits.get(rel, 0.0)
        if nr > 0.0:
            p_hat = hr / nr
            shrink = nr / (nr + shrinkage_tau)
            log_ratio = math.log((p_hat + 1e-4) / (p_bar + 1e-4))
            w_new = w_prior * math.exp(learning_rate * shrink * log_ratio)
            lo_bound = max(min_weight, round(0.55 * w_prior, 4))
            hi_bound = min(max_weight, round(1.40 * w_prior, 4))
            w_clamped = round(min(hi_bound, max(lo_bound, w_new)), 4)
            weights[rel] = w_clamped
            relation_stats[rel] = {
                "exposure": round(nr, 3),
                "hits": round(hr, 3),
                "hitRate": round(p_hat, 4),
                "prior": w_prior,
                "weight": w_clamped,
            }

    return {
        "calibrated": True,
        "commitsUsed": len(focused_commits),
        "globalHitRate": round(p_bar, 4),
        "weights": weights,
        "relationStats": relation_stats,
    }


def _wl_hash(token: str) -> str:
    return hashlib.sha1(token.encode("utf-8")).hexdigest()[:12]


def _wl_2iter_colors(
    subjects: list[dict[str, Any]],
    init_key: str,
    exclude_feature: str,
) -> dict[str, str]:
    """Run 2 iterations of 1-WL color refinement excluding the tested feature."""
    colors: dict[str, str] = {}
    for s in subjects:
        colors[s["sid"]] = _wl_hash(str(s[init_key]))

    for _ in range(2):
        next_colors: dict[str, str] = {}
        for s in subjects:
            sid = s["sid"]
            sig_parts = [colors[sid]]
            for tag, val in s.get("structNeighbors", ()):
                if val == exclude_feature:
                    continue
                sig_parts.append(f"{tag}:{val}")
            # Sort multiset of neighborhood labels for canonical 1-WL aggregation
            sig_parts[1:] = sorted(sig_parts[1:])
            next_colors[sid] = _wl_hash("|".join(sig_parts))
        colors = next_colors
    return colors


def _eval_cohort_significance(
    pop_n: int,
    pop_k: int,
    cohort_n: int,
    cohort_k: int,
    min_cohort_size: int,
    min_consensus_ratio: float,
    max_p_value: float,
) -> float | None:
    if cohort_n < min_cohort_size or cohort_k < 1 or cohort_k >= cohort_n:
        return None
    if (cohort_k / cohort_n) < min_consensus_ratio:
        return None
    p_val = hypergeom_upper_tail_p(pop_n, pop_k, cohort_n, cohort_k)
    if p_val <= max_p_value:
        return p_val
    # Small-repo exhaustive consensus fallback when cohort covers nearly all same-role entities
    if (
        pop_n <= cohort_n + 3
        and cohort_n >= 6
        and cohort_k >= 5
        and (cohort_k / cohort_n) >= 0.83
        and (cohort_k / max(1, cohort_n)) >= (pop_k / max(1, pop_n))
    ):
        binom_p = 0.5 ** cohort_k
        if binom_p <= max_p_value:
            return binom_p
    return None


def _advises_matches_handler(edge: dict[str, Any], handler: str) -> bool:
    aps = edge.get("advisedPoints") or ()
    if aps:
        for pt in aps:
            if pt.get("classWide"):
                return True
            if handler and handler in (pt.get("methods") or ()):
                return True
        return False
    syms = set(edge.get("symbols") or ())
    return (not syms) or ("*" in syms) or (bool(handler) and handler in syms)


def _perm_matches_handler(edge: dict[str, Any], ctrl_file: str, handler: str) -> bool:
    ev = str(edge.get("evidence") or "")
    if not ev or "#" not in ev or not handler:
        return True
    return ev == f"{ctrl_file}#{handler}" or ev.endswith(f"#{handler}")


def detect_wl_topological_deviations(
    cg: dict[str, Any],
    prof: dict[str, Any] | None = None,
    *,
    focus_files: set[str] | None = None,
    min_cohort_size: int = 5,
    min_consensus_ratio: float = 0.80,
    max_p_value: float = 0.02,
) -> list[dict[str, Any]]:
    """Detect missing governance/structural invariants via 1-WL cohorts + exact hypergeometric test."""
    _ = prof  # Reserved for profile-aware cohort extensions without breaking caller contract
    if not isinstance(cg, dict):
        return []
    nodes: dict[str, dict[str, Any]] = cg.get("nodes") or {}
    edges: list[dict[str, Any]] = cg.get("edges") or []
    if not nodes:
        return []

    out_by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    in_by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in edges:
        s = str(e.get("source") or "")
        t = str(e.get("target") or "")
        if s and t:
            out_by[s].append(e)
            in_by[t].append(e)

    raw_candidates: list[tuple[tuple[int, float, str, str, str, str], dict[str, Any]]] = []

    def _collect_cohort_outliers(
        subjects: list[dict[str, Any]],
        pop_n: int,
        cohort_label_fn: Any,
        *,
        use_wl_scales: bool = False,
        max_missing_per_subject: int | None = None,
    ) -> None:
        if len(subjects) < min_cohort_size:
            return
        all_feats = sorted({f for s in subjects for f in s["features"]})
        if not all_feats:
            return
        feat_pop_k = {f: sum(1 for s in subjects if f in s["features"]) for f in all_feats}

        scale_keys = ("cohortKey", "cohortKeyBroad") if use_wl_scales else ("cohortKey",)
        subj_missing_counts: collections.Counter[str] = collections.Counter()
        per_feat_hits: list[tuple[int, dict[str, Any], str]] = []

        for scale_idx, skey in enumerate(scale_keys):
            for feat in all_feats:
                pop_k = feat_pop_k[feat]
                if pop_k < min_cohort_size - 1:
                    continue
                if use_wl_scales:
                    colors = _wl_2iter_colors(subjects, skey, feat)
                    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
                    for s in subjects:
                        groups[f"{s[skey]}@{colors[s['sid']]}"].append(s)
                else:
                    groups = collections.defaultdict(list)
                    for s in subjects:
                        groups[str(s[skey])].append(s)

                for gkey, members in sorted(groups.items()):
                    cohort_n = len(members)
                    if cohort_n < min_cohort_size:
                        continue
                    with_feat = [m for m in members if feat in m["features"]]
                    without_feat = [m for m in members if feat not in m["features"]]
                    cohort_k = len(with_feat)
                    p_val = _eval_cohort_significance(
                        pop_n, pop_k, cohort_n, cohort_k,
                        min_cohort_size, min_consensus_ratio, max_p_value,
                    )
                    if p_val is None:
                        continue
                    peer_files = sorted({m["file"] for m in with_feat if m["file"]})
                    ck_label = cohort_label_fn(members[0], gkey)
                    for outlier in without_feat:
                        ofile = outlier["file"]
                        if focus_files is not None and ofile not in focus_files:
                            continue
                        ex_peers = [f for f in peer_files if f != ofile][:2] or peer_files[:2]
                        msg = (
                            f"{outlier['label']} lacks `{feat}` present in {cohort_k}/{cohort_n} "
                            f"topological peers (cohort `{ck_label}`, p={p_val:.4g})."
                        )
                        finding = {
                            "code": "WL_TOPOLOGICAL_DEVIATION",
                            "severity": "MEDIUM",
                            "confidence": "HEURISTIC",
                            "file": ofile,
                            "editedFile": ofile,
                            "missingFile": ofile,
                            "subject": outlier["label"],
                            "missingFeature": feat,
                            "cohortKey": ck_label,
                            "consensus": f"{cohort_k}/{cohort_n}",
                            "pValue": round(p_val, 5),
                            "exemplarPeers": ex_peers,
                            "message": msg,
                        }
                        per_feat_hits.append((scale_idx, finding, outlier["sid"]))

        if max_missing_per_subject is not None:
            for _sidx, fnd, sid in per_feat_hits:
                subj_missing_counts[sid] += 1
            for sidx, fnd, sid in per_feat_hits:
                if subj_missing_counts[sid] > max_missing_per_subject:
                    continue
                sort_k = (sidx, fnd["pValue"], fnd["file"], fnd["cohortKey"], fnd["missingFeature"], fnd["subject"])
                raw_candidates.append((sort_k, fnd))
        else:
            for sidx, fnd, _sid in per_feat_hits:
                sort_k = (sidx, fnd["pValue"], fnd["file"], fnd["cohortKey"], fnd["missingFeature"], fnd["subject"])
                raw_candidates.append((sort_k, fnd))

    def _collect_cohort_outliers_with_pop(
        subjects: list[dict[str, Any]],
        pop_n: int,
        pop_k_by_feat: dict[str, int],
        cohort_label_fn: Any,
        *,
        use_wl_scales: bool = False,
        max_missing_per_subject: int | None = None,
    ) -> None:
        if len(subjects) < min_cohort_size:
            return
        all_feats = sorted({f for s in subjects for f in s["features"]})
        if not all_feats:
            return
        scale_keys = ("cohortKey", "cohortKeyBroad") if use_wl_scales else ("cohortKey",)
        subj_missing_counts: collections.Counter[str] = collections.Counter()
        per_feat_hits: list[tuple[int, dict[str, Any], str]] = []

        for scale_idx, skey in enumerate(scale_keys):
            for feat in all_feats:
                pop_k = pop_k_by_feat.get(feat, 0)
                if pop_k < min_cohort_size - 1:
                    continue
                if use_wl_scales:
                    colors = _wl_2iter_colors(subjects, skey, feat)
                    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
                    for s in subjects:
                        groups[f"{s[skey]}@{colors[s['sid']]}"].append(s)
                else:
                    groups = collections.defaultdict(list)
                    for s in subjects:
                        groups[str(s[skey])].append(s)

                for gkey, members in sorted(groups.items()):
                    cohort_n = len(members)
                    if cohort_n < min_cohort_size:
                        continue
                    with_feat = [m for m in members if feat in m["features"]]
                    without_feat = [m for m in members if feat not in m["features"]]
                    cohort_k = len(with_feat)
                    p_val = _eval_cohort_significance(
                        pop_n, pop_k, cohort_n, cohort_k,
                        min_cohort_size, min_consensus_ratio, max_p_value,
                    )
                    if p_val is None:
                        continue
                    peer_files = sorted({m["file"] for m in with_feat if m["file"]})
                    ck_label = cohort_label_fn(members[0], gkey)
                    for outlier in without_feat:
                        ofile = outlier["file"]
                        if focus_files is not None and ofile not in focus_files:
                            continue
                        ex_peers = [f for f in peer_files if f != ofile][:2] or peer_files[:2]
                        msg = (
                            f"{outlier['label']} lacks `{feat}` present in {cohort_k}/{cohort_n} "
                            f"topological peers (cohort `{ck_label}`, p={p_val:.4g})."
                        )
                        finding = {
                            "code": "WL_TOPOLOGICAL_DEVIATION",
                            "severity": "MEDIUM",
                            "confidence": "HEURISTIC",
                            "file": ofile,
                            "editedFile": ofile,
                            "missingFile": ofile,
                            "subject": outlier["label"],
                            "missingFeature": feat,
                            "cohortKey": ck_label,
                            "consensus": f"{cohort_k}/{cohort_n}",
                            "pValue": round(p_val, 5),
                            "exemplarPeers": ex_peers,
                            "message": msg,
                        }
                        per_feat_hits.append((scale_idx, finding, outlier["sid"]))

        if max_missing_per_subject is not None:
            for _sidx, fnd, sid in per_feat_hits:
                subj_missing_counts[sid] += 1
            for sidx, fnd, sid in per_feat_hits:
                if subj_missing_counts[sid] > max_missing_per_subject:
                    continue
                sort_k = (sidx, fnd["pValue"], fnd["file"], fnd["cohortKey"], fnd["missingFeature"], fnd["subject"])
                raw_candidates.append((sort_k, fnd))
        else:
            for sidx, fnd, _sid in per_feat_hits:
                sort_k = (sidx, fnd["pValue"], fnd["file"], fnd["cohortKey"], fnd["missingFeature"], fnd["subject"])
                raw_candidates.append((sort_k, fnd))

    # ------------------------------------------------------------------
    # 1. Handler-level API endpoint subjects (stratified READ vs MUTATION)
    # ------------------------------------------------------------------
    api_subjects: list[dict[str, Any]] = []
    for nid, meta in sorted(nodes.items()):
        if not (nid.startswith("api:") or meta.get("role") == "api_endpoint"):
            continue
        hand_edges = [e for e in out_by.get(nid, ()) if e.get("relation") == "HANDLED_BY"]
        ctrl_nid = str(hand_edges[0]["target"]) if hand_edges else ""
        ctrl_meta = nodes.get(ctrl_nid) or {}
        api_file = str(meta.get("file") or ctrl_meta.get("file") or "")
        if not _is_prod_file(api_file):
            continue
        ctrl_file = str(ctrl_meta.get("file") or api_file)
        handler = str(meta.get("handler") or "")
        if not handler and hand_edges:
            h_syms = hand_edges[0].get("symbols") or ()
            if h_syms:
                handler = str(h_syms[0] or "")
        verb = str(meta.get("method") or "").upper()
        if not verb and nid.startswith("api:"):
            verb = nid[4:].split(" ", 1)[0].upper()
        path_str = str(meta.get("path") or "")
        if not path_str and nid.startswith("api:") and " " in nid[4:]:
            path_str = nid[4:].split(" ", 1)[1].strip()
        verb_kind = _classify_endpoint_effect_kind(
            verb, path_str, handler, ctrl_nid, ctrl_meta, nodes, out_by, in_by
        )

        feats: set[str] = set()
        struct_nbrs: list[tuple[str, str]] = [
            ("CTRL_ROLE", str(ctrl_meta.get("role") or "controller")),
            ("VERB_KIND", verb_kind),
        ]
        # Method-scoped ADVISES on controller (exclude write-only aspects on pure READ / READ_POST endpoints)
        if ctrl_nid:
            for ie in in_by.get(ctrl_nid, ()):
                if ie.get("relation") == "ADVISES" and _advises_matches_handler(ie, handler):
                    asp_short = _short_name(str(ie.get("source") or ""))
                    if verb_kind in ("READ", "READ_POST") and _WRITE_ONLY_ASPECT_RE.search(asp_short):
                        continue
                    adv_feat = f"ADVISES:{asp_short}"
                    feats.add(adv_feat)
                    struct_nbrs.append(("FEAT", adv_feat))

        # Method-scoped CHECKS_PERMISSION on endpoint or controller, or auth/perm guardAnnotations
        has_perm = any(_is_perm_guard_annot(ga) for ga in (meta.get("guardAnnotations") or ()))
        if not has_perm:
            for oe in out_by.get(nid, ()):
                if oe.get("relation") == "CHECKS_PERMISSION":
                    has_perm = True
                    break
        if not has_perm and ctrl_nid:
            fn_syms = set((ctrl_meta.get("functionCalls") or {}).get(handler, ())) if handler else set()
            for oe in out_by.get(ctrl_nid, ()):
                if oe.get("relation") != "CHECKS_PERMISSION":
                    continue
                e_syms = set(oe.get("symbols") or ())
                if _perm_matches_handler(oe, ctrl_file, handler) or (fn_syms and e_syms and (fn_syms & e_syms)):
                    has_perm = True
                    break
        if has_perm:
            feats.add("CHECKS_PERMISSION")
            struct_nbrs.append(("FEAT", "CHECKS_PERMISSION"))

        dir1 = _dir_bucket(api_file, 1)
        dir2 = _dir_bucket(api_file, 2)
        ep_label = nid[4:] if nid.startswith("api:") else nid
        if handler:
            ep_label = f"{ep_label} ({handler})"
        api_subjects.append({
            "sid": f"{nid}#{handler}",
            "file": api_file,
            "label": ep_label,
            "verbKind": verb_kind,
            "dirBucket": dir1,
            "cohortKey": f"api:{verb_kind}:{dir1}",
            "cohortKeyBroad": f"api:{verb_kind}:{dir2}",
            "structNeighbors": struct_nbrs,
            "features": feats,
        })

    _collect_cohort_outliers(
        api_subjects,
        max(1, len(api_subjects)),
        lambda m, gkey: f"api:{m['verbKind']}:{m['dirBucket']}#{gkey.rsplit('@', 1)[-1][:6]}",
        use_wl_scales=True,
    )

    # ------------------------------------------------------------------
    # 2. Table-writer subjects (methodWriteTables + Mapper/XML + WRITES_TABLE)
    # ------------------------------------------------------------------
    writer_roles = ("service", "job", "controller")
    writer_nodes: list[tuple[str, dict[str, Any], str]] = []
    for nid, meta in sorted(nodes.items()):
        if _is_virtual_nid(nid):
            continue
        role = str(meta.get("role") or "")
        wfile = str(meta.get("file") or "")
        if role in writer_roles and _is_prod_file(wfile):
            writer_nodes.append((nid, meta, wfile))

    table_subjects: list[dict[str, Any]] = []
    writer_feat_counts: collections.Counter[str] = collections.Counter()
    for nid, meta, wfile in writer_nodes:
        role = str(meta.get("role") or "")
        feats_node: set[str] = set()
        for oe in out_by.get(nid, ()):
            rel = str(oe.get("relation") or "")
            if rel in ("LOCKS_KEY", "EVICTS_KEY", "PUBLISHES_EVENT"):
                feats_node.add(rel)
        for ie in in_by.get(nid, ()):
            if ie.get("relation") == "ADVISES":
                feats_node.add(f"ADVISES:{_short_name(str(ie.get('source') or ''))}")
        for fn in feats_node:
            writer_feat_counts[fn] += 1

        written_tables: set[str] = set()
        mwt = meta.get("methodWriteTables") or {}
        if isinstance(mwt, dict):
            for tbls in mwt.values():
                for t in (tbls or ()):
                    tname = str(t).removeprefix("db:table:")
                    if tname:
                        written_tables.add(tname)
        for oe in out_by.get(nid, ()):
            rel = oe.get("relation")
            tgt = str(oe.get("target") or "")
            if rel in ("WRITES_TABLE", "LOCKS_TABLE") and tgt.startswith("db:table:"):
                written_tables.add(tgt[len("db:table:"):])
            elif rel == "CALLS_REPO_WRITE":
                for me in out_by.get(tgt, ()):
                    mrel = me.get("relation")
                    mtgt = str(me.get("target") or "")
                    if mrel in ("WRITES_TABLE", "LOCKS_TABLE") and mtgt.startswith("db:table:"):
                        written_tables.add(mtgt[len("db:table:"):])
                    elif mrel == "BINDS_XML":
                        for xe in out_by.get(mtgt, ()):
                            xtgt = str(xe.get("target") or "")
                            if xe.get("relation") in ("WRITES_TABLE", "LOCKS_TABLE") and xtgt.startswith("db:table:"):
                                written_tables.add(xtgt[len("db:table:"):])

        if not written_tables:
            continue

        for tbl in sorted(written_tables):
            table_subjects.append({
                "sid": f"{nid}@table:{tbl}",
                "file": wfile,
                "label": _short_name(nid),
                "tableName": tbl,
                "roleName": role,
                "cohortKey": f"writer:{role}:db:table:{tbl}",
                "features": feats_node,
            })

    _collect_cohort_outliers_with_pop(
        table_subjects,
        max(len(writer_nodes), 1),
        dict(writer_feat_counts),
        lambda m, _gkey: f"writer:{m['roleName']}:db:table:{m['tableName']}",
        use_wl_scales=False,
    )

    # ------------------------------------------------------------------
    # 3. Cross-language enum consumer subjects (DF distinctive match)
    # ------------------------------------------------------------------
    enum_df: collections.Counter[str] = collections.Counter()
    enum_catalog: dict[str, tuple[str, set[str]]] = {}
    enums_by_short: dict[str, list[str]] = collections.defaultdict(list)
    for nid, meta in sorted(nodes.items()):
        if nid.startswith("be:class:") and meta.get("enumConstants"):
            consts = {str(c) for c in meta["enumConstants"] if str(c)}
            if len(consts) >= 3:
                enum_catalog[nid] = (_short_name(nid), consts)
                enums_by_short[_short_name(nid)].append(nid)
                for c in consts:
                    enum_df[c] += 1

    if enum_catalog:
        prod_consumer_nodes: list[tuple[str, dict[str, Any], str]] = []
        for nid, meta in sorted(nodes.items()):
            if _is_virtual_nid(nid):
                continue
            cfile = str(meta.get("file") or "")
            if (nid.startswith(("fe:", "be:ts:", "be:class:")) or meta.get("enumLiteralGates") or meta.get("enumDispatches")) and _is_prod_file(cfile):
                prod_consumer_nodes.append((nid, meta, cfile))

        # Map enum_nid -> list of consumer subjects
        enum_consumers: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        all_consumer_matched_consts: dict[str, set[str]] = collections.defaultdict(set)

        def _is_distinctive(c: str) -> bool:
            return c not in _GENERIC_ENUM_STOPWORDS and "_" in c and len(c) >= 6 and enum_df.get(c, 0) <= 1

        def _is_semi_distinctive(c: str) -> bool:
            return c not in _GENERIC_ENUM_STOPWORDS and enum_df.get(c, 0) <= 2 and len(c) >= 4

        for nid, meta, cfile in prod_consumer_nodes:
            per_enum_hits: dict[str, set[str]] = collections.defaultdict(set)
            for gate in (meta.get("enumLiteralGates") or ()):
                # Only treat exhaustive dispatch tables (record/switch covering >=50% of enum) as 1-WL enum cohorts;
                # 1-2 element Set/includes whitelists are partial filters, not exhaustive dispatch maps.
                if str(gate.get("kind") or "") not in ("record", "switch"):
                    continue
                glits = {str(x) for x in (gate.get("literals") or ()) if str(x)}
                if not glits:
                    continue
                for enid, (_eshort, econsts) in enum_catalog.items():
                    ov = glits & econsts
                    if len(ov) * 2 < len(econsts):
                        continue
                    if (len(ov) >= 2 and any(_is_semi_distinctive(c) for c in ov)) or any(_is_distinctive(c) for c in ov):
                        per_enum_hits[enid].update(ov)

            for disp in (meta.get("enumDispatches") or ()):
                if str(disp.get("kind") or "switch") not in ("switch", "map"):
                    continue
                dlits = {str(x) for x in (disp.get("constants") or ()) if str(x)}
                if not dlits:
                    continue
                enm = str(disp.get("enum") or "")
                cand_enids = enums_by_short.get(enm, []) if enm else list(enum_catalog.keys())
                for enid in cand_enids:
                    _eshort, econsts = enum_catalog[enid]
                    ov = dlits & econsts
                    if len(ov) * 2 < len(econsts):
                        continue
                    if (enm and len(cand_enids) == 1 and len(ov) >= 2) or (
                        len(ov) >= 2 and any(_is_semi_distinctive(c) for c in ov)
                    ) or any(_is_distinctive(c) for c in ov):
                        per_enum_hits[enid].update(ov)

            for enid, matched in per_enum_hits.items():
                eshort, _econsts = enum_catalog[enid]
                all_consumer_matched_consts[nid].update(matched)
                feats = {f"ENUM_CONST:{eshort}.{c}" for c in matched}
                enum_consumers[enid].append({
                    "sid": f"{nid}@enum:{enid}",
                    "file": cfile,
                    "label": _short_name(nid),
                    "enumName": eshort,
                    "cohortKey": f"enum:{enid}",
                    "features": feats,
                })

        pop_n_enum = max(len(prod_consumer_nodes), 1)
        raw_const_node_df: collections.Counter[str] = collections.Counter()
        for _nid, meta, _cfile in prod_consumer_nodes:
            node_lits: set[str] = set()
            for gate in (meta.get("enumLiteralGates") or ()):
                node_lits.update(str(x) for x in (gate.get("literals") or ()) if str(x))
            for disp in (meta.get("enumDispatches") or ()):
                node_lits.update(str(x) for x in (disp.get("constants") or ()) if str(x))
            for lit in node_lits:
                raw_const_node_df[lit] += 1

        for enid, subj_list in sorted(enum_consumers.items()):
            eshort, econsts = enum_catalog[enid]
            pop_k_map = {
                f"ENUM_CONST:{eshort}.{c}": raw_const_node_df.get(c, 0)
                for c in econsts
            }
            _collect_cohort_outliers_with_pop(
                subj_list,
                pop_n_enum,
                pop_k_map,
                lambda m, _gkey: f"enum:{m['enumName']}",
                use_wl_scales=False,
                max_missing_per_subject=3,
            )

    # Deduplicate by (file, subject, missingFeature), preferring tightest scale & lowest pValue
    raw_candidates.sort(key=lambda item: item[0])
    seen_keys: set[tuple[str, str, str]] = set()
    findings: list[dict[str, Any]] = []
    for _sk, fnd in raw_candidates:
        dk = (fnd["file"], fnd["subject"], fnd["missingFeature"])
        if dk in seen_keys:
            continue
        seen_keys.add(dk)
        findings.append(fnd)

    return findings
