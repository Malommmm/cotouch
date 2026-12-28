from __future__ import annotations

import collections
import hashlib
import math
import re
from pathlib import Path
from typing import Any

from .common import _git, is_git_repo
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
_AUTH_EXEMPT_ANNOT_NAMES: frozenset[str] = frozenset({
    "permitall", "anonymous", "anonymousaccess", "saignore", "tenantignore",
    "ignoreauth", "noauth", "public", "allowanonymous", "skipauth",
    "loginexempt", "authexempt", "allowany",
})
_PREAUTH_EXEMPT_RE = re.compile(r"\b(?:permitAll|isAnonymous)\s*\(\s*\)")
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


def _norm_annot_simple_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").rsplit(".", 1)[-1].strip().lower())


def _is_perm_guard_annot(ga: Any) -> bool:
    if not isinstance(ga, dict):
        return False
    name = str(ga.get("name") or "").rsplit(".", 1)[-1].strip()
    if not name or name in _NON_PERM_GUARD_ANNOTS:
        return False
    norm = _norm_annot_simple_name(name)
    if norm in _AUTH_EXEMPT_ANNOT_NAMES:
        return False
    if norm == "preauthorize":
        args = ga.get("args") or {}
        if any(_PREAUTH_EXEMPT_RE.search(str(v)) for v in args.values()):
            return False
    return bool(_PERM_GUARD_ANNOT_RE.search(name))


def _is_auth_exempt_endpoint(meta: dict[str, Any]) -> bool:
    if meta.get("authExempt"):
        return True
    for ga in (meta.get("guardAnnotations") or ()):
        if isinstance(ga, dict):
            name = str(ga.get("name") or "")
            norm = _norm_annot_simple_name(name)
            if norm in _AUTH_EXEMPT_ANNOT_NAMES:
                return True
            if norm == "authenticationclasses":
                args = ga.get("args") or {}
                if str(args.get("empty") or "").lower() == "true":
                    return True
            if norm == "preauthorize":
                args = ga.get("args") or {}
                if any(_PREAUTH_EXEMPT_RE.search(str(v)) for v in args.values()):
                    return True
        elif isinstance(ga, str):
            if _norm_annot_simple_name(ga) in _AUTH_EXEMPT_ANNOT_NAMES:
                return True
    return False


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


def _normalize_sib_rel_path(rel: str, alias: str, src_base: str) -> str:
    norm = rel.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if not alias:
        return norm
    pfx = f"{alias}:"
    if norm.startswith(pfx):
        norm = norm[len(pfx):].lstrip("/")
    sb = src_base.replace("\\", "/").strip("/")
    if sb:
        if norm == sb:
            norm = ""
        elif norm.startswith(sb + "/"):
            norm = norm[len(sb) + 1:]
    return f"{pfx}{norm}"


def _read_git_ts_commits(
    repo: Path,
    alias: str = "",
    src_base: str = "",
    max_commits: int = 240,
) -> list[dict[str, Any]]:
    if not is_git_repo(repo):
        return []
    proc = _git(
        repo,
        "log",
        "--no-merges",
        "--no-renames",
        "--name-only",
        "--format=@@COMMIT@@%H\t%at\t%an\t%ae",
        f"-n{max_commits}",
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    commits: list[dict[str, Any]] = []
    cur_sha = ""
    cur_ts = 0
    cur_author = ""
    cur_files: set[str] = set()

    def _flush() -> None:
        if not cur_sha or not cur_files:
            return
        if 1 <= len(cur_files) <= 12:
            commits.append({
                "sha": cur_sha[:12],
                "ts": cur_ts,
                "author": cur_author,
                "alias": alias,
                "files": sorted(cur_files),
            })

    for raw_ln in proc.stdout.splitlines():
        if raw_ln.startswith("@@COMMIT@@"):
            _flush()
            parts = raw_ln[10:].split("\t")
            cur_sha = parts[0].strip() if len(parts) > 0 else ""
            try:
                cur_ts = int(parts[1].strip()) if len(parts) > 1 and parts[1].strip() else 0
            except ValueError:
                cur_ts = 0
            an = parts[2].strip().lower() if len(parts) > 2 else ""
            ae = parts[3].strip().lower() if len(parts) > 3 else ""
            cur_author = ae or an
            cur_files = set()
        else:
            rel = raw_ln.strip().replace("\\", "/")
            if not rel:
                continue
            qual_rel = _normalize_sib_rel_path(rel, alias, src_base)
            if _is_prod_file(qual_rel):
                cur_files.add(qual_rel)
    _flush()
    return commits


def learn_repo_edge_weights(
    cg: dict[str, Any],
    evo_idx: dict[str, Any] | None,
    prior_weights: dict[str, float] | None = None,
    sib_map: dict[str, dict[str, Any]] | None = None,
    *,
    root: Path | None = None,
    max_train_commits: int = 120,
    shrinkage_tau: float = 12.0,
    learning_rate: float = 0.45,
    min_weight: float = 0.12,
    max_weight: float = 1.35,
    max_cross_repo_gap_hours: float = 4.0,
) -> dict[str, Any]:
    """Calibrate per-relation PPR conductance weights from focused co-change commits."""
    weights = dict(DEFAULT_PPR_WEIGHTS)
    if prior_weights:
        for rel, val in prior_weights.items():
            try:
                weights[str(rel)] = float(val)
            except (TypeError, ValueError):
                continue

    if not isinstance(cg, dict) or cg.get("localSubgraph") is True:
        return {
            "calibrated": False,
            "commitsUsed": 0,
            "weights": weights,
            "relationStats": {},
        }

    active_sibs: list[tuple[str, dict[str, Any]]] = []
    if sib_map:
        for alias, scfg in sorted(sib_map.items()):
            if isinstance(scfg, dict) and scfg.get("available"):
                active_sibs.append((str(alias), scfg))

    active_aliases: set[str] = {""} | {al for al, _ in active_sibs}
    focused_commits: list[set[str]] = []

    if active_sibs:
        eff_root = root or (Path(evo_idx["root"]) if isinstance(evo_idx, dict) and evo_idx.get("root") else None)
        prim_commits: list[dict[str, Any]] = []
        if eff_root is not None:
            prim_commits = _read_git_ts_commits(eff_root, "", "", max_commits=max(max_train_commits * 3, 240))
        elif evo_idx and evo_idx.get("fileList") and evo_idx.get("commits"):
            file_list = evo_idx["fileList"]
            n_files = len(file_list)
            ts_map = evo_idx.get("commitTimestamps") or {}
            auth_map = evo_idx.get("commitAuthors") or {}
            for sha, idxs in evo_idx["commits"].items():
                if not isinstance(idxs, (list, tuple)):
                    continue
                cfiles = sorted({
                    str(file_list[i])
                    for i in idxs
                    if isinstance(i, int) and 0 <= i < n_files and file_list[i]
                })
                if 1 <= len(cfiles) <= 12:
                    prim_commits.append({
                        "sha": str(sha)[:12],
                        "ts": int(ts_map.get(sha, 0) or 0),
                        "author": str(auth_map.get(sha, "") or "").lower(),
                        "alias": "",
                        "files": cfiles,
                    })

        sib_commits: list[dict[str, Any]] = []
        for alias, scfg in active_sibs:
            pre_c = scfg.get("commits")
            src_base = str(scfg.get("srcBase") or "")
            if isinstance(pre_c, list):
                for item in pre_c:
                    if not isinstance(item, dict):
                        continue
                    sfiles = sorted({
                        _normalize_sib_rel_path(str(f), alias, src_base)
                        for f in (item.get("files") or ())
                        if f
                    })
                    if 1 <= len(sfiles) <= 12:
                        sib_commits.append({
                            "sha": str(item.get("sha") or "")[:12],
                            "ts": int(item.get("ts") or 0),
                            "author": str(item.get("author") or "").lower(),
                            "alias": alias,
                            "files": sfiles,
                        })
            elif scfg.get("abs") is not None:
                sib_commits.extend(
                    _read_git_ts_commits(Path(scfg["abs"]), alias, src_base, max_commits=max(max_train_commits * 3, 240))
                )

        gap_sec = max(0.0, float(max_cross_repo_gap_hours)) * 3600.0
        used_sib_idxs: set[int] = set()
        for pc in prim_commits:
            merged = set(pc["files"])
            pts = int(pc.get("ts") or 0)
            pauth = str(pc.get("author") or "")
            if pts > 0:
                for s_idx, sc in enumerate(sib_commits):
                    sts = int(sc.get("ts") or 0)
                    if sts <= 0 or abs(sts - pts) > gap_sec:
                        continue
                    sauth = str(sc.get("author") or "")
                    if pauth and sauth and pauth != sauth:
                        continue
                    merged.update(sc["files"])
                    used_sib_idxs.add(s_idx)
            if 2 <= len(merged) <= 12:
                focused_commits.append(merged)
                if len(focused_commits) >= max_train_commits:
                    break
        if len(focused_commits) < max_train_commits:
            for s_idx, sc in enumerate(sib_commits):
                if s_idx in used_sib_idxs:
                    continue
                sfiles = set(sc["files"])
                if 2 <= len(sfiles) <= 12:
                    focused_commits.append(sfiles)
                    if len(focused_commits) >= max_train_commits:
                        break
    else:
        if (
            not evo_idx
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
                # Separate sibling Git repos (`web:*`, `admin:*`) cannot co-appear in `root`'s single-repo `evo_idx`;
                # when explicit `sib_map` commits are ingested, allow cross-repo neighbors in `active_aliases`.
                if active_sibs:
                    nbrs = [v for v in raw_nbrs if _repo_alias_of(v) in active_aliases]
                else:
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
    *,
    bipartite_key: str = "bipartiteNeighbors",
) -> dict[str, str]:
    """Run 2-iteration bipartite 1-WL color refinement excluding the tested feature."""
    u_colors: dict[str, str] = {s["sid"]: _wl_hash(str(s[init_key])) for s in subjects}
    u_to_v: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    v_to_u: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    v_colors: dict[str, str] = {}

    is_perm_excl = exclude_feature == "CHECKS_PERMISSION"
    adv_excl = exclude_feature.startswith("ADVISES:")

    for s in subjects:
        sid = s["sid"]
        seen_edge: set[tuple[str, str]] = set()
        for tag, val in s.get("structNeighbors", ()):
            if val == exclude_feature:
                continue
            if is_perm_excl and tag == "FEAT" and val == "CHECKS_PERMISSION":
                continue
            vid = f"attr:{tag}:{val}"
            if vid not in v_colors:
                v_colors[vid] = _wl_hash(f"{tag}:{val}")
            ek = (vid, tag)
            if ek not in seen_edge:
                seen_edge.add(ek)
                u_to_v[sid].append(ek)
                v_to_u[vid].append((sid, tag))
        for vid, vlabel, rtag in s.get(bipartite_key, ()):
            if vlabel == exclude_feature or vid == exclude_feature:
                continue
            if is_perm_excl and (rtag in ("CHECKS_PERMISSION", "PERM") or vid.startswith("perm:")):
                continue
            if adv_excl and rtag == "ADVISES" and vlabel == exclude_feature:
                continue
            if vid not in v_colors:
                v_colors[vid] = _wl_hash(vlabel)
            ek = (vid, rtag)
            if ek not in seen_edge:
                seen_edge.add(ek)
                u_to_v[sid].append(ek)
                v_to_u[vid].append((sid, rtag))

    for _ in range(2):
        if v_to_u:
            next_v: dict[str, str] = {}
            for vid, inc in v_to_u.items():
                v_sig = [v_colors[vid]]
                v_sig.extend(sorted(f"{rtag}:{u_colors[sid]}" for sid, rtag in inc))
                next_v[vid] = _wl_hash("|".join(v_sig))
            v_colors = next_v

        next_u: dict[str, str] = {}
        for s in subjects:
            sid = s["sid"]
            u_sig = [u_colors[sid]]
            u_sig.extend(sorted(f"{rtag}:{v_colors[vid]}" for vid, rtag in u_to_v.get(sid, ())))
            next_u[sid] = _wl_hash("|".join(u_sig))
        u_colors = next_u

    return u_colors


def _compute_cohort_p_value(
    pop_n: int,
    pop_k: int,
    cohort_n: int,
    cohort_k: int,
) -> float:
    p_val = hypergeom_upper_tail_p(pop_n, pop_k, cohort_n, cohort_k)
    if (
        pop_n <= cohort_n + 3
        and cohort_n >= 6
        and cohort_k >= 5
        and (cohort_k / cohort_n) >= 0.83
        and (cohort_k / max(1, cohort_n)) >= (pop_k / max(1, pop_n))
    ):
        binom_p = 0.5 ** cohort_k
        if binom_p < p_val:
            return binom_p
    return p_val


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
    p_val = _compute_cohort_p_value(pop_n, pop_k, cohort_n, cohort_k)
    if p_val <= max_p_value:
        return p_val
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


def _extract_api_bipartite_topology(
    api_nid: str,
    ctrl_nid: str,
    ctrl_meta: dict[str, Any],
    handler: str,
    nodes: dict[str, dict[str, Any]],
    out_by: dict[str, list[dict[str, Any]]],
    in_by: dict[str, list[dict[str, Any]]],
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]], list[str]]:
    """Extract 2-hop bipartite topology (`api <-> controller/dto <-> service/mapper <-> db:table`) excluding target governance edges."""
    bip_nbrs: list[tuple[str, str, str]] = []
    bip_broad: list[tuple[str, str, str]] = []
    seen_nbrs: set[tuple[str, str, str]] = set()
    seen_broad: set[tuple[str, str, str]] = set()
    touched_tables: set[str] = set()

    def _add_nbr(vid: str, vlabel: str, rtag: str) -> None:
        item = (vid, vlabel, rtag)
        if item not in seen_nbrs:
            seen_nbrs.add(item)
            bip_nbrs.append(item)

    def _add_table(raw_t: str, rtag: str) -> None:
        tname = str(raw_t or "").removeprefix("db:table:").strip()
        if tname:
            touched_tables.add(tname)
            _add_nbr(f"tbl:{tname}", "DB_TABLE", rtag)
            b_item = (f"tbl:{tname}", "DB_TABLE", "DB_TABLE")
            if b_item not in seen_broad:
                seen_broad.add(b_item)
                bip_broad.append(b_item)

    if ctrl_nid:
        _add_nbr(f"ctrl:{ctrl_nid}", f"CTRL:{ctrl_meta.get('role') or 'controller'}", "HANDLED_BY")

    # 1-hop shared DTO / contract edges & 2-hop entity / table links
    for oe in out_by.get(api_nid, ()):
        rel = str(oe.get("relation") or "")
        if rel not in ("ACCEPTS_DTO", "RETURNS_DTO"):
            continue
        dto_nid = str(oe.get("target") or "")
        if not dto_nid:
            continue
        dto_meta = nodes.get(dto_nid) or {}
        dto_role = str(dto_meta.get("role") or "vo")
        dto_shared = sum(
            1 for ie in in_by.get(dto_nid, ())
            if ie.get("relation") in ("ACCEPTS_DTO", "RETURNS_DTO")
        ) >= 2
        if dto_shared:
            _add_nbr(f"dto:{dto_nid}", f"DTO:{rel}:{dto_role}", rel)
        if dto_meta.get("table"):
            _add_table(str(dto_meta["table"]), "DTO_TABLE")
        for de in out_by.get(dto_nid, ()):
            drel = str(de.get("relation") or "")
            dtgt = str(de.get("target") or "")
            if not dtgt:
                continue
            if drel == "MAPS_TABLE" and dtgt.startswith("db:table:"):
                _add_table(dtgt, "DTO_TABLE")
            elif drel in ("USES_ENTITY", "CONVERTS_TYPE"):
                dmeta = nodes.get(dtgt) or {}
                _add_nbr(f"ent:{dtgt}", f"ENT:{dmeta.get('role') or 'entity'}", drel)
                if dmeta.get("table"):
                    _add_table(str(dmeta["table"]), "MAPS_TABLE")
                for ee in out_by.get(dtgt, ()):
                    etgt = str(ee.get("target") or "")
                    if ee.get("relation") == "MAPS_TABLE" and etgt.startswith("db:table:"):
                        _add_table(etgt, "MAPS_TABLE")

    # 2-hop controller -> service/mapper -> mapper_xml -> db:table
    if ctrl_nid:
        called_syms = set((ctrl_meta.get("functionCalls") or {}).get(handler) or ()) if handler else set()
        ctrl_mwt = ctrl_meta.get("methodWriteTables") or {}
        if isinstance(ctrl_mwt, dict) and handler:
            for t in (ctrl_mwt.get(handler) or ()):
                _add_table(str(t), "WRITES_TABLE")

        for oe in out_by.get(ctrl_nid, ()):
            rel = str(oe.get("relation") or "")
            tgt = str(oe.get("target") or "")
            if not tgt or rel == "CHECKS_PERMISSION" or tgt.startswith("perm:"):
                continue
            if rel in ("WRITES_TABLE", "LOCKS_TABLE", "READS_TABLE", "MAPS_TABLE") and tgt.startswith("db:table:"):
                _add_table(tgt, rel)
                continue
            if rel not in ("DEPENDS_ON", "CALLS_REPO", "CALLS_REPO_WRITE"):
                continue
            if called_syms:
                ev = str(oe.get("evidence") or "")
                e_syms = set(oe.get("symbols") or ())
                tgt_short = _short_name(tgt)
                if ev.startswith("calls:"):
                    ev_calls = {x.strip() for x in ev[6:].split(",") if x.strip()}
                    if ev_calls and not (ev_calls & called_syms):
                        continue
                elif rel == "CALLS_REPO_WRITE" and e_syms and "*" not in e_syms and not (e_syms & called_syms):
                    continue
                elif e_syms and "*" not in e_syms and e_syms != {tgt_short} and not (e_syms & called_syms):
                    continue

            cand_svcs = [tgt] + [
                str(ie["source"])
                for ie in in_by.get(tgt, ())
                if ie.get("relation") == "IMPLEMENTS" and ie.get("source")
            ]
            for svc_nid in cand_svcs:
                smeta = nodes.get(svc_nid) or {}
                srole = str(smeta.get("role") or "service")
                _add_nbr(f"svc:{svc_nid}", f"SVC:{srole}", rel)
                smwt = smeta.get("methodWriteTables") or {}
                if isinstance(smwt, dict):
                    if called_syms:
                        for fn in called_syms:
                            fn_short = fn.rsplit(".", 1)[-1]
                            for t in (smwt.get(fn) or smwt.get(fn_short) or ()):
                                _add_table(str(t), "WRITES_TABLE")
                    else:
                        for tbls in smwt.values():
                            for t in (tbls or ()):
                                _add_table(str(t), "WRITES_TABLE")
                for se in out_by.get(svc_nid, ()):
                    srel = str(se.get("relation") or "")
                    stgt = str(se.get("target") or "")
                    if not stgt:
                        continue
                    if srel in ("WRITES_TABLE", "LOCKS_TABLE", "READS_TABLE", "MAPS_TABLE") and stgt.startswith("db:table:"):
                        _add_table(stgt, srel)
                    elif srel in ("CALLS_REPO", "CALLS_REPO_WRITE", "BINDS_XML"):
                        mmeta = nodes.get(stgt) or {}
                        mrole = str(mmeta.get("role") or ("mapper_xml" if stgt.startswith("be:xml:") else "mapper"))
                        _add_nbr(f"svc:{stgt}", f"SVC:{mrole}", srel)
                        for me in out_by.get(stgt, ()):
                            mrel = str(me.get("relation") or "")
                            mtgt = str(me.get("target") or "")
                            if mrel in ("WRITES_TABLE", "LOCKS_TABLE", "READS_TABLE", "MAPS_TABLE") and mtgt.startswith("db:table:"):
                                _add_table(mtgt, mrel)
                            elif mrel == "BINDS_XML":
                                for xe in out_by.get(mtgt, ()):
                                    xrel = str(xe.get("relation") or "")
                                    xtgt = str(xe.get("target") or "")
                                    if xrel in ("WRITES_TABLE", "LOCKS_TABLE", "READS_TABLE", "MAPS_TABLE") and xtgt.startswith("db:table:"):
                                        _add_table(xtgt, xrel)

    return bip_nbrs, bip_broad, sorted(touched_tables)


def _build_witness_diff(
    outlier: dict[str, Any],
    with_feat: list[dict[str, Any]],
    feat: str,
    cohort_k: int,
    cohort_n: int,
) -> str:
    """Build a concise 1-line counterfactual diff contrasting the outlier against its closest 1-WL peer."""
    out_file = str(outlier.get("file") or "")
    out_nbrs = {vid for vid, _vl, _rt in (outlier.get("bipartiteNeighbors") or ())}
    out_tbls = set(outlier.get("touchedTables") or ())

    def _peer_rank(p: dict[str, Any]) -> tuple[int, int, int, str, str]:
        p_nbrs = {vid for vid, _vl, _rt in (p.get("bipartiteNeighbors") or ())}
        p_tbls = set(p.get("touchedTables") or ())
        tbl_ov = len(out_tbls & p_tbls)
        nbr_ov = len(out_nbrs & p_nbrs)
        same_f = 0 if str(p.get("file") or "") == out_file else 1
        return (-tbl_ov, -nbr_ov, same_f, str(p.get("file") or ""), str(p.get("label") or ""))

    closest = min(with_feat, key=_peer_rank)
    shared_tbls = sorted(out_tbls & set(closest.get("touchedTables") or ()))

    ctx_phrase = ""
    if shared_tbls:
        ctx_phrase = f" on db:table:{shared_tbls[0]}"
    elif outlier.get("tableName"):
        ctx_phrase = f" on db:table:{outlier['tableName']}"
    elif outlier.get("enumName"):
        ctx_phrase = f" on enum {outlier['enumName']}"
    elif outlier.get("verbKind"):
        verb_lbl = str(outlier.get("httpMethod") or "").strip()
        vk = str(outlier["verbKind"])
        ctx_phrase = f" on {vk} {verb_lbl}".rstrip()

    ev_detail = ""
    if feat == "CHECKS_PERMISSION":
        pevs = closest.get("permEvidence") or ()
        if pevs:
            ev_detail = f" ({pevs[0]})"
    elif feat.startswith("ADVISES:"):
        ev_detail = f" ({feat.split(':', 1)[1]})"
    else:
        fev = (closest.get("featureEvidence") or {}).get(feat) or ()
        if fev:
            ev_detail = f" ({fev[0]})"

    peer_lbl = str(closest.get("label") or closest.get("file") or "peer")
    out_lbl = str(outlier.get("label") or outlier.get("file") or "outlier")
    if feat.startswith("ENUM_CONST:"):
        const_short = feat.split(":", 1)[1]
        line = (
            f"{cohort_k}/{cohort_n} peers{ctx_phrase} handle {const_short} "
            f"(e.g. {peer_lbl}); outlier {out_lbl} lacks {const_short}"
        )
    else:
        line = (
            f"{cohort_k}/{cohort_n} peers{ctx_phrase} carry {feat}{ev_detail}; "
            f"outlier {out_lbl} lacks {feat}"
        )
    line = " ".join(line.splitlines()).strip()
    if len(line) > 220:
        line = line[:217].rstrip() + "..."
    return line


def detect_wl_topological_deviations(
    cg: dict[str, Any],
    prof: dict[str, Any] | None = None,
    *,
    focus_files: set[str] | None = None,
    min_cohort_size: int = 5,
    min_consensus_ratio: float = 0.80,
    max_p_value: float = 0.02,
    fdr_alpha: float = 0.05,
) -> list[dict[str, Any]]:
    """Detect missing governance/structural invariants via 2-hop bipartite 1-WL cohorts + BH-FDR."""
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

    all_hypotheses_by_domain: dict[str, dict[tuple[str, frozenset[str]], float]] = collections.defaultdict(dict)
    raw_candidates: list[tuple[tuple[int, float, str, str, str, str], dict[str, Any], tuple[str, str, frozenset[str]]]] = []

    def _collect_cohort_outliers(
        subjects: list[dict[str, Any]],
        pop_n: int,
        cohort_label_fn: Any,
        *,
        domain_tag: str = "cohort",
        pop_k_by_feat: dict[str, int] | None = None,
        use_wl_scales: bool = False,
        max_missing_per_subject: int | None = None,
        filter_auth_exempt: bool = False,
    ) -> None:
        if len(subjects) < min_cohort_size:
            return
        all_feats = sorted({f for s in subjects for f in s["features"]})
        if not all_feats:
            return
        if pop_k_by_feat is None:
            feat_pop_k = {f: sum(1 for s in subjects if f in s["features"]) for f in all_feats}
        else:
            feat_pop_k = pop_k_by_feat

        scale_keys = ("cohortKey", "cohortKeyBroad") if use_wl_scales else ("cohortKey",)
        subj_missing_counts: collections.Counter[str] = collections.Counter()
        per_feat_hits: list[tuple[int, dict[str, Any], str, tuple[str, str, frozenset[str]]]] = []
        scale0_tested_by_feat: dict[str, list[frozenset[str]]] = collections.defaultdict(list)

        for scale_idx, skey in enumerate(scale_keys):
            for feat in all_feats:
                is_perm_feat = filter_auth_exempt and (feat == "CHECKS_PERMISSION")
                if is_perm_feat:
                    eff_subjects = [s for s in subjects if not s.get("authExempt")]
                    eff_pop_n = len(eff_subjects)
                    eff_pop_k = sum(1 for s in eff_subjects if feat in s["features"])
                else:
                    eff_pop_n = pop_n
                    eff_pop_k = feat_pop_k.get(feat, 0)
                if eff_pop_n < min_cohort_size or eff_pop_k < min_cohort_size - 1:
                    continue
                if use_wl_scales:
                    b_key = "bipartiteNeighborsBroad" if scale_idx > 0 else "bipartiteNeighbors"
                    colors = _wl_2iter_colors(subjects, skey, feat, bipartite_key=b_key)
                    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
                    for s in subjects:
                        groups[f"{s[skey]}@{colors[s['sid']]}"].append(s)
                else:
                    groups = collections.defaultdict(list)
                    for s in subjects:
                        groups[str(s[skey])].append(s)

                for gkey, members in sorted(groups.items()):
                    eff_members = [m for m in members if not m.get("authExempt")] if is_perm_feat else members
                    cohort_n = len(eff_members)
                    if cohort_n < min_cohort_size:
                        continue
                    with_feat = [m for m in eff_members if feat in m["features"]]
                    without_feat = [m for m in eff_members if feat not in m["features"]]
                    cohort_k = len(with_feat)
                    if cohort_k < 1 or cohort_k >= cohort_n:
                        continue
                    member_sids = frozenset(str(m["sid"]) for m in eff_members)
                    dom_hyps = all_hypotheses_by_domain[domain_tag]
                    if scale_idx == 0:
                        scale0_tested_by_feat[feat].append(member_sids)
                        hyp_sids = member_sids
                        dom_hyps.setdefault(
                            (feat, hyp_sids),
                            _compute_cohort_p_value(eff_pop_n, eff_pop_k, cohort_n, cohort_k),
                        )
                    else:
                        # Avoid double-counting overlapping scale-0/scale-1 views of the same cohort in BH-FDR
                        overlap_s0 = next(
                            (s0 for s0 in scale0_tested_by_feat.get(feat, ()) if s0 == member_sids or s0.issubset(member_sids) or member_sids.issubset(s0)),
                            None,
                        )
                        hyp_sids = overlap_s0 if overlap_s0 is not None else member_sids
                        if overlap_s0 is None:
                            dom_hyps.setdefault(
                                (feat, hyp_sids),
                                _compute_cohort_p_value(eff_pop_n, eff_pop_k, cohort_n, cohort_k),
                            )
                    hyp_key = (domain_tag, feat, hyp_sids)
                    p_val = _eval_cohort_significance(
                        eff_pop_n, eff_pop_k, cohort_n, cohort_k,
                        min_cohort_size, min_consensus_ratio, max_p_value,
                    )
                    if p_val is None:
                        continue
                    peer_files = sorted({m["file"] for m in with_feat if m["file"]})
                    ck_label = cohort_label_fn(eff_members[0], gkey)
                    for outlier in without_feat:
                        ofile = outlier["file"]
                        if focus_files is not None and ofile not in focus_files:
                            continue
                        ex_peers = [f for f in peer_files if f != ofile][:2] or peer_files[:2]
                        witness_diff = _build_witness_diff(outlier, with_feat, feat, cohort_k, cohort_n)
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
                            "witnessDiff": witness_diff,
                            "message": msg,
                        }
                        per_feat_hits.append((scale_idx, finding, outlier["sid"], hyp_key))

        if max_missing_per_subject is not None:
            for _sidx, fnd, sid, _hk in per_feat_hits:
                subj_missing_counts[sid] += 1
            for sidx, fnd, sid, hk in per_feat_hits:
                if subj_missing_counts[sid] > max_missing_per_subject:
                    continue
                sort_k = (sidx, fnd["pValue"], fnd["file"], fnd["cohortKey"], fnd["missingFeature"], fnd["subject"])
                raw_candidates.append((sort_k, fnd, hk))
        else:
            for sidx, fnd, _sid, hk in per_feat_hits:
                sort_k = (sidx, fnd["pValue"], fnd["file"], fnd["cohortKey"], fnd["missingFeature"], fnd["subject"])
                raw_candidates.append((sort_k, fnd, hk))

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
        perm_ev_items: list[str] = []
        for ga in (meta.get("guardAnnotations") or ()):
            if _is_perm_guard_annot(ga):
                g_name = str(ga.get("name") or "").rsplit(".", 1)[-1].strip()
                if g_name:
                    perm_ev_items.append(f"@{g_name}")
        has_perm = bool(perm_ev_items)
        for oe in out_by.get(nid, ()):
            if oe.get("relation") == "CHECKS_PERMISSION":
                has_perm = True
                ptgt = str(oe.get("target") or "").removeprefix("perm:")
                if ptgt:
                    perm_ev_items.append(ptgt)
                break
        if not has_perm and ctrl_nid:
            fn_syms = set((ctrl_meta.get("functionCalls") or {}).get(handler, ())) if handler else set()
            for oe in out_by.get(ctrl_nid, ()):
                if oe.get("relation") != "CHECKS_PERMISSION":
                    continue
                e_syms = set(oe.get("symbols") or ())
                if _perm_matches_handler(oe, ctrl_file, handler) or (fn_syms and e_syms and (fn_syms & e_syms)):
                    has_perm = True
                    ptgt = str(oe.get("target") or "").removeprefix("perm:")
                    if ptgt:
                        perm_ev_items.append(ptgt)
                    break
        if has_perm:
            feats.add("CHECKS_PERMISSION")
            struct_nbrs.append(("FEAT", "CHECKS_PERMISSION"))

        bip_nbrs, bip_broad, touched_tables = _extract_api_bipartite_topology(
            nid, ctrl_nid, ctrl_meta, handler, nodes, out_by, in_by
        )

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
            "httpMethod": verb,
            "dirBucket": dir1,
            "cohortKey": f"api:{verb_kind}:{dir1}",
            "cohortKeyBroad": f"api:{verb_kind}:{dir2}",
            "structNeighbors": struct_nbrs,
            "bipartiteNeighbors": bip_nbrs,
            "bipartiteNeighborsBroad": bip_broad,
            "touchedTables": touched_tables,
            "permEvidence": perm_ev_items[:2],
            "features": feats,
            "authExempt": _is_auth_exempt_endpoint(meta),
        })

    _collect_cohort_outliers(
        api_subjects,
        max(1, len(api_subjects)),
        lambda m, gkey: f"api:{m['verbKind']}:{m['dirBucket']}#{gkey.rsplit('@', 1)[-1][:6]}",
        domain_tag="api",
        use_wl_scales=True,
        filter_auth_exempt=True,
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
        feat_ev: dict[str, list[str]] = collections.defaultdict(list)
        for oe in out_by.get(nid, ()):
            rel = str(oe.get("relation") or "")
            if rel in ("LOCKS_KEY", "EVICTS_KEY", "PUBLISHES_EVENT"):
                feats_node.add(rel)
                tgt_lbl = str(oe.get("target") or "").split(":", 1)[-1]
                if tgt_lbl:
                    feat_ev[rel].append(tgt_lbl)
        for ie in in_by.get(nid, ()):
            if ie.get("relation") == "ADVISES":
                asp_s = _short_name(str(ie.get("source") or ""))
                af = f"ADVISES:{asp_s}"
                feats_node.add(af)
                feat_ev[af].append(asp_s)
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
                "featureEvidence": {k: v[:2] for k, v in feat_ev.items()},
            })

    _collect_cohort_outliers(
        table_subjects,
        max(len(writer_nodes), 1),
        lambda m, _gkey: f"writer:{m['roleName']}:db:table:{m['tableName']}",
        domain_tag="writer",
        pop_k_by_feat=dict(writer_feat_counts),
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
            _collect_cohort_outliers(
                subj_list,
                pop_n_enum,
                lambda m, _gkey: f"enum:{m['enumName']}",
                domain_tag="enum",
                pop_k_by_feat=pop_k_map,
                use_wl_scales=False,
                max_missing_per_subject=3,
            )

    # Benjamini-Hochberg FDR control (q <= fdr_alpha) per domain across evaluated (cohort, feature) hypotheses
    q_by_hkey: dict[tuple[str, str, frozenset[str]], float] = {}
    for dtag, dom_hyps in all_hypotheses_by_domain.items():
        m_hyp = len(dom_hyps)
        if m_hyp <= 0:
            continue
        sorted_hyps = sorted(dom_hyps.items(), key=lambda kv: (kv[1], kv[0][0]))
        running_min = 1.0
        for rank_rev in range(m_hyp - 1, -1, -1):
            (feat_k, sids_k), pv = sorted_hyps[rank_rev]
            rank = rank_rev + 1
            bh_q = min(1.0, (pv * m_hyp) / rank)
            running_min = min(running_min, bh_q)
            q_by_hkey[(dtag, feat_k, sids_k)] = running_min

    # Deduplicate by (file, subject, missingFeature), preferring tightest scale & lowest pValue
    raw_candidates.sort(key=lambda item: item[0])
    seen_keys: set[tuple[str, str, str]] = set()
    findings: list[dict[str, Any]] = []
    for _sk, fnd, hk in raw_candidates:
        q_val = q_by_hkey.get(hk, 1.0)
        if q_val > fdr_alpha:
            continue
        dk = (fnd["file"], fnd["subject"], fnd["missingFeature"])
        if dk in seen_keys:
            continue
        seen_keys.add(dk)
        fnd["qValue"] = round(q_val, 5)
        findings.append(fnd)

    return findings
