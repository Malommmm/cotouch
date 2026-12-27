"""Track C: Git follow-up omission rule synthesis, CEGIS historical replay & Bayesian survival tracking.

Pure Python 3.10+ standard library — zero external dependencies, zero eval/exec, 100% offline.
"""
from __future__ import annotations

import collections
import datetime
import fnmatch
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .common import _git, git_head, is_git_repo
from .scan import is_production_source, is_test_source
from .store import (
    load_auto_learned_rules_from_store,
    save_auto_learned_rules_to_store,
)

LEARNED_RULES_SCHEMA_VERSION = 1
MAX_RULE_FANOUT = 4

_FIX_INTENT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:fix(?:ed|es|ing)?|bug(?:fix)?|sync(?:ed|ing)?|miss(?:ed|ing)?|omit(?:ted)?|"
    r"forgot|forget|patch|hotfix|repair|follow[- ]?up)\b|补|漏|同步|修复|遗漏",
    re.I,
)
_FLAG_PAIR_RE = re.compile(
    r"([A-Za-z0-9_.:/-]+\.[A-Za-z0-9]+)\s*(?:->|=>|-->)\s*([A-Za-z0-9_.:/-]+\.[A-Za-z0-9]+)"
)
_NOISE_BASENAMES = frozenset({
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "composer.lock",
    "cargo.lock", "poetry.lock", "uv.lock", "package.json", "tsconfig.json",
    "jsconfig.json", "pom.xml", "build.gradle", "build.gradle.kts",
    "settings.gradle", "settings.gradle.kts", "go.mod", "go.sum",
    "pyproject.toml", "cargo.toml", "docker-compose.yml", "docker-compose.yaml",
    ".eslintrc.json", ".prettierrc.json", "prettierrc.json",
})
_CANDIDATE_EXTS = frozenset({
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue",
    ".xml", ".sql", ".prisma", ".proto", ".yml", ".yaml", ".properties", ".json",
})
_VIRTUAL_PREFIXES = (
    "api:", "db:table:", "state:store:", "event:", "cache:", "lock:", "perm:", "config:",
)
_GENERIC_STEM_TOKENS = frozenset({
    "service", "impl", "controller", "rest", "mapper", "dao", "xml",
    "entity", "do", "vo", "dto", "req", "resp", "enum", "gate",
    "view", "page", "store", "api", "client", "helper", "util", "utils",
    "handler", "listener", "job", "task", "aspect", "config", "manager",
    "component", "index", "model", "schema", "router", "route", "common",
})
_ROLE_PRIORITY = {
    "enum": 0,
    "entity": 1,
    "mapper_xml": 2,
    "mapper": 3,
    "controller": 4,
    "service": 5,
    "job": 6,
    "fe_store": 7,
    "store": 7,
    "fe_api": 8,
    "fe_view": 9,
    "fe_route": 9,
    "fe_module": 10,
    "ts_module": 10,
    "component": 11,
    "dto": 12,
    "vo": 12,
}
_GLOB_RX_CACHE: dict[str, re.Pattern[str]] = {}


def learned_rules_path(root: Path) -> Path:
    return root / ".cotouch" / "learned-rules.json"


def normalize_repo_rel_path(rel: str, alias: str = "", src_base: str = "") -> str:
    norm = rel.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    al = alias.strip()
    if not al:
        return norm
    prefix = f"{al}:"
    if norm.startswith(prefix):
        norm = norm[len(prefix):].lstrip("/")
    sb = src_base.replace("\\", "/").strip("/")
    if sb:
        if norm == sb:
            norm = ""
        elif norm.startswith(sb + "/"):
            norm = norm[len(sb) + 1:]
    return f"{prefix}{norm}"


def _strip_alias_prefix(rel: str) -> tuple[str, str]:
    if ":" in rel and not Path(rel).drive:
        al, rest = rel.split(":", 1)
        return al, rest
    return "", rel


def _is_candidate_source_file(unprefixed_rel: str) -> bool:
    norm = unprefixed_rel.replace("\\", "/").lstrip("/")
    if not norm or norm.startswith(".") or "/." in norm:
        return False
    low = norm.lower()
    base = low.rsplit("/", 1)[-1]
    if "." not in base or base in _NOISE_BASENAMES:
        return False
    if low.startswith((".cotouch/", ".git/", "node_modules/", "dist/", "build/", "target/", "docs/")):
        return False
    if low.endswith(".d.ts"):
        return False
    ext = "." + base.rsplit(".", 1)[-1]
    if ext not in _CANDIDATE_EXTS:
        return False
    return is_production_source(norm) and not is_test_source(norm)


def _match_glob(path: str, pattern: str) -> bool:
    if not pattern or not path:
        return False
    cached = _GLOB_RX_CACHE.get(pattern)
    if cached is not None:
        return bool(cached.match(path))

    # Collapse redundant wildcards to avoid backtracking while keeping strict literal escaping
    norm_pat = re.sub(r"\*{3,}", "**", pattern)
    while "/**/**/" in norm_pat:
        norm_pat = norm_pat.replace("/**/**/", "/**/")

    has_sep = "/" in norm_pat or ":" in norm_pat
    star_rx = "[^/]*" if has_sep else ".*"
    parts: list[str] = ["^"]
    i = 0
    n = len(norm_pat)
    while i < n:
        if norm_pat.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
        elif norm_pat.startswith("**", i):
            parts.append(".*")
            i += 2
        elif norm_pat[i] == "*":
            parts.append(star_rx)
            i += 1
        elif norm_pat[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(norm_pat[i]))
            i += 1
    parts.append("$")
    try:
        rx = re.compile("".join(parts))
    except re.error:
        return fnmatch.fnmatchcase(path, pattern)
    if len(_GLOB_RX_CACHE) < 2048:
        _GLOB_RX_CACHE[pattern] = rx
    return bool(rx.match(path))


def _valid_rule_entry(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    rid = obj.get("id")
    trig = obj.get("trigger")
    tgt = obj.get("target")
    bridge = obj.get("bridge")
    if not isinstance(rid, str) or not rid.strip():
        return False
    if not isinstance(trig, dict) or not isinstance(trig.get("pathGlob"), str) or not trig["pathGlob"].strip():
        return False
    if not isinstance(tgt, dict) or not isinstance(tgt.get("pathGlob"), str) or not tgt["pathGlob"].strip():
        return False
    if not isinstance(bridge, str) or not bridge.strip():
        return False
    return True


def load_learned_rules(
    root: Path,
    include_inactive: bool = False,
    *,
    include_store: bool = True,
) -> list[dict[str, Any]]:
    path = learned_rules_path(root)
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if path.is_file():
        raw: Any = None
        try:
            raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError, TypeError):
            raw = None
        if isinstance(raw, dict) and isinstance(raw.get("rules"), list):
            for item in raw["rules"]:
                if not _valid_rule_entry(item):
                    continue
                rid = str(item["id"])
                seen_ids.add(rid)
                status = str(item.get("status") or "ACTIVE").upper()
                if include_inactive or status == "ACTIVE":
                    out.append(dict(item))
    if include_store:
        _, store_rules = load_auto_learned_rules_from_store(root)
        for item in store_rules:
            if not _valid_rule_entry(item):
                continue
            rid = str(item["id"])
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            status = str(item.get("status") or "ACTIVE").upper()
            if include_inactive or status == "ACTIVE":
                out.append(dict(item))
    return out


def save_learned_rules(root: Path, rules: list[dict[str, Any]], *, replace: bool = False) -> Path:
    path = learned_rules_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean_incoming = [dict(r) for r in rules if _valid_rule_entry(r)]

    if replace:
        final_rules = clean_incoming
    else:
        existing = load_learned_rules(root, include_inactive=True, include_store=False)
        by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for ex in existing:
            eid = str(ex["id"])
            by_id[eid] = ex
            order.append(eid)
        for inc in clean_incoming:
            iid = str(inc["id"])
            prev = by_id.get(iid)
            if prev is not None:
                prev_status = str(prev.get("status") or "ACTIVE").upper()
                merged = dict(inc)
                if prev_status in ("DISABLED", "RETIRED"):
                    merged["status"] = prev_status
                elif not merged.get("status"):
                    merged["status"] = "ACTIVE"
                by_id[iid] = merged
            else:
                item = dict(inc)
                if not item.get("status"):
                    item["status"] = "ACTIVE"
                by_id[iid] = item
                order.append(iid)
        final_rules = [by_id[rid] for rid in order]

    payload = {
        "schemaVersion": LEARNED_RULES_SCHEMA_VERSION,
        "updatedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rules": final_rules,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def _read_repo_commits(
    repo: Path,
    alias: str,
    src_base: str,
    max_commits: int,
    repo_order: int,
) -> list[dict[str, Any]]:
    if not is_git_repo(repo):
        return []
    proc = _git(
        repo,
        "log",
        "--no-merges",
        "--no-renames",
        "--name-only",
        "--format=@@COMMIT@@%H\t%at\t%an\t%ae\t%s",
        f"-n{max_commits}",
    )
    if proc.returncode != 0 or not proc.stdout:
        return []

    parsed_newest_first: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    cur_files: set[str] = set()

    def _flush() -> None:
        if cur is not None and cur_files:
            cur["files"] = sorted(cur_files)
            parsed_newest_first.append(cur)

    for raw_ln in proc.stdout.splitlines():
        if raw_ln.startswith("@@COMMIT@@"):
            _flush()
            cur_files = set()
            hdr = raw_ln[len("@@COMMIT@@"):]
            parts = hdr.split("\t", 4)
            sha = parts[0].strip() if len(parts) > 0 else ""
            try:
                ts = int(parts[1].strip()) if len(parts) > 1 and parts[1].strip() else 0
            except ValueError:
                ts = 0
            an = parts[2].strip() if len(parts) > 2 else ""
            ae = parts[3].strip() if len(parts) > 3 else ""
            subj = parts[4].strip() if len(parts) > 4 else ""
            author = (ae or an).lower()
            cur = {
                "sha": sha,
                "ts": ts,
                "author": author,
                "subject": subj,
                "repoAlias": alias,
                "isFix": bool(_FIX_INTENT_RE.search(subj)),
                "repoOrder": repo_order,
                "files": [],
            }
        else:
            rel = raw_ln.strip().replace("\\", "/")
            if rel and cur is not None and _is_candidate_source_file(rel):
                norm = normalize_repo_rel_path(rel, alias, src_base)
                cur_files.add(norm)
    _flush()

    # Convert to oldest-first chronological order
    parsed_oldest_first = list(reversed(parsed_newest_first))
    for seq_idx, c in enumerate(parsed_oldest_first):
        c["seqIdx"] = seq_idx
    return parsed_oldest_first


def _merge_repo_timelines(repo_streams: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """K-way chronological merge that strictly preserves intra-repo Git parent->child (`seqIdx`) causal order."""
    non_empty = [s for s in repo_streams if s]
    if not non_empty:
        return []
    if len(non_empty) == 1:
        return list(non_empty[0])
    cursors = [0] * len(non_empty)
    merged: list[dict[str, Any]] = []
    while True:
        best_stream = -1
        best_key: tuple[int, int, int] | None = None
        for s_idx, stream in enumerate(non_empty):
            pos = cursors[s_idx]
            if pos >= len(stream):
                continue
            head = stream[pos]
            cand_key = (int(head["ts"]), 1 if head["isFix"] else 0, int(head["repoOrder"]))
            if best_key is None or cand_key < best_key:
                best_key = cand_key
                best_stream = s_idx
        if best_stream < 0:
            break
        merged.append(non_empty[best_stream][cursors[best_stream]])
        cursors[best_stream] += 1
    return merged


def mine_followup_omission_pairs(
    root: Path,
    sib_map: dict[str, dict[str, Any]] | None = None,
    flags: list[dict[str, Any]] | None = None,
    *,
    max_commits: int = 400,
    max_gap_commits: int = 5,
    max_gap_hours: float = 72.0,
) -> dict[str, Any]:
    repo_streams: list[list[dict[str, Any]]] = [_read_repo_commits(root, "", "", max_commits, 0)]

    # Strict root-only invariant: only access explicit sib_map entries
    if sib_map:
        for order_idx, (alias, scfg) in enumerate(sorted(sib_map.items()), start=1):
            if not isinstance(scfg, dict) or not scfg.get("available"):
                continue
            abs_dir = scfg.get("abs")
            if abs_dir is None:
                continue
            peer_path = Path(abs_dir)
            src_base = str(scfg.get("srcBase") or "")
            repo_streams.append(_read_repo_commits(peer_path, alias, src_base, max_commits, order_idx))

    # Preserve intra-repo causal seqIdx order while tie-breaking cross-repo same-second commits so non-fix precedes fix
    timeline = _merge_repo_timelines(repo_streams)

    pairs: list[dict[str, Any]] = []
    seen_pair_keys: set[tuple[str, str, str, str]] = set()
    omission_base_shas: set[str] = set()
    fix_shas: set[str] = set()

    for idx_fix, c_fix in enumerate(timeline):
        if not c_fix["isFix"]:
            continue
        fix_files = c_fix["files"]
        if not fix_files or len(fix_files) > 10:
            continue
        fix_sha12 = c_fix["sha"][:12]
        matched_any = False
        matched_repos_for_fix: set[str] = set()
        same_repo_seen = 0

        for idx_base in range(idx_fix - 1, -1, -1):
            c_base = timeline[idx_base]
            same_repo = c_base["repoAlias"] == c_fix["repoAlias"]
            if same_repo:
                same_repo_seen += 1
                if (c_fix["seqIdx"] - c_base["seqIdx"]) > max_gap_commits and same_repo_seen > max_gap_commits + 1:
                    if not sib_map or (c_fix["ts"] - c_base["ts"]) > max_gap_hours * 3600.0:
                        break
                    continue
            elif (c_fix["ts"] - c_base["ts"]) > min(4.0, max_gap_hours) * 3600.0 and same_repo_seen > max_gap_commits:
                break
            if c_base["isFix"]:
                continue
            if c_base["repoAlias"] in matched_repos_for_fix:
                continue
            base_files = c_base["files"]
            if not base_files or len(base_files) > 12:
                continue
            dt_hours = (c_fix["ts"] - c_base["ts"]) / 3600.0
            cross_repo = not same_repo
            if cross_repo:
                if dt_hours < 0.0 or dt_hours > min(4.0, max_gap_hours):
                    continue
                if c_base["author"] and c_fix["author"] and c_base["author"] != c_fix["author"]:
                    continue
            else:
                if dt_hours < 0.0 or dt_hours > max_gap_hours:
                    continue
                if (c_fix["seqIdx"] - c_base["seqIdx"]) > max_gap_commits:
                    continue

            fix_file_set = set(fix_files)
            base_sha12 = c_base["sha"][:12]
            matched_this_base = False
            for src in base_files:
                if src in fix_file_set:
                    continue
                for dst in fix_files:
                    if src == dst:
                        continue
                    pkey = (src, dst, base_sha12, fix_sha12)
                    if pkey in seen_pair_keys:
                        continue
                    seen_pair_keys.add(pkey)
                    pairs.append({
                        "src": src,
                        "dst": dst,
                        "kind": "followup_fix",
                        "baseSha": base_sha12,
                        "fixSha": fix_sha12,
                        "gapHours": round(dt_hours, 3),
                        "crossRepo": cross_repo,
                        "subject": c_fix["subject"],
                    })
                    matched_any = True
                    matched_this_base = True
            if matched_this_base:
                omission_base_shas.add(base_sha12)
                matched_repos_for_fix.add(c_base["repoAlias"])
        if matched_any:
            fix_shas.add(fix_sha12)

    # Ingest open gap/bypass flags referencing explicit `src -> dst` file paths
    for flg in (flags or ()):
        if not isinstance(flg, dict):
            continue
        if str(flg.get("status", "open")).lower() != "open":
            continue
        if str(flg.get("kind", "")).lower() not in ("gap", "bypass"):
            continue
        blob = f"{flg.get('target', '')} {flg.get('note', '')}"
        for m in _FLAG_PAIR_RE.finditer(blob):
            src_f = m.group(1).strip().replace("\\", "/")
            dst_f = m.group(2).strip().replace("\\", "/")
            if src_f and dst_f and src_f != dst_f:
                pkey = (src_f, dst_f, str(flg.get("id", "flag")), "")
                if pkey not in seen_pair_keys:
                    seen_pair_keys.add(pkey)
                    pairs.append({
                        "src": src_f,
                        "dst": dst_f,
                        "kind": "flag",
                        "baseSha": "",
                        "fixSha": "",
                        "gapHours": 0.0,
                        "crossRepo": _strip_alias_prefix(src_f)[0] != _strip_alias_prefix(dst_f)[0],
                        "subject": str(flg.get("note") or ""),
                    })

    # Build cleanCommits (newest-first) excluding omission bases & fix commits,
    # and enriching non-fix commits with same-author cross-repo atomic syncs within 4h.
    clean_commits: list[dict[str, Any]] = []
    for idx, c in enumerate(timeline):
        sha12 = c["sha"][:12]
        if c["isFix"] or sha12 in omission_base_shas or sha12 in fix_shas:
            continue
        if not (1 <= len(c["files"]) <= 20):
            continue
        synced = set(c["files"])
        for j in range(max(0, idx - 4), min(len(timeline), idx + 5)):
            if j == idx:
                continue
            other = timeline[j]
            if other["isFix"] or other["repoAlias"] == c["repoAlias"]:
                continue
            if abs(other["ts"] - c["ts"]) <= 4 * 3600:
                if not c["author"] or not other["author"] or c["author"] == other["author"]:
                    synced.update(other["files"])
        clean_commits.append({
            "sha": c["sha"],
            "ts": c["ts"],
            "author": c["author"],
            "subject": c["subject"],
            "repoAlias": c["repoAlias"],
            "isFix": False,
            "files": list(c["files"]),
            "syncedFiles": sorted(synced),
        })

    clean_commits.reverse()
    return {
        "pairs": pairs,
        "commits": list(reversed(timeline)),
        "cleanCommits": clean_commits,
        "commitsParsed": len(timeline),
    }


def _split_ident_tokens(stem: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", stem)
    raw_toks = re.split(r"[^A-Za-z0-9]+", spaced)
    out: list[str] = []
    for t in raw_toks:
        low = t.lower()
        if not low or low in _GENERIC_STEM_TOKENS or len(low) < 2:
            continue
        out.append(low)
    return out


def _file_domain_tokens(rel: str) -> list[str]:
    _, unprefixed = _strip_alias_prefix(rel)
    base = unprefixed.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return _split_ident_tokens(stem)


def _infer_role_from_path(rel: str) -> str:
    _, unprefixed = _strip_alias_prefix(rel)
    low = unprefixed.lower()
    base = low.rsplit("/", 1)[-1]
    if base.endswith(("enum.java", "enum.kt", "enum.py")):
        return "enum"
    if low.endswith((".ts", ".tsx", ".js", ".jsx", ".vue")):
        if "/store" in f"/{low}" or "/stores" in f"/{low}":
            return "fe_store"
        if "/api/" in f"/{low}":
            return "fe_api"
        return "fe_module"
    if low.endswith(".xml"):
        return "mapper_xml"
    if low.endswith("mapper.java"):
        return "mapper"
    if low.endswith("controller.java"):
        return "controller"
    if low.endswith("service.java") or low.endswith("serviceimpl.java"):
        return "service"
    if low.endswith("job.java"):
        return "job"
    if low.endswith(".sql"):
        return "sql_migration"
    return "module"


def _build_cg_context(
    cg: dict[str, Any],
    extra_files: list[str] | None = None,
    all_known_files: list[tuple[str, str, str]] | None = None,
) -> dict[str, Any]:
    file_roles: dict[str, set[str]] = collections.defaultdict(set)
    nid_to_file: dict[str, str] = {}
    file_enum_consts: dict[str, set[str]] = collections.defaultdict(set)
    file_gate_lits: dict[str, set[str]] = collections.defaultdict(set)

    nodes = cg.get("nodes") or {}
    for nid, meta in nodes.items():
        if not isinstance(meta, dict):
            continue
        f = str(meta.get("file") or "").replace("\\", "/")
        role = str(meta.get("role") or "")
        if not nid.startswith(_VIRTUAL_PREFIXES) and f:
            nid_to_file[nid] = f
            if role:
                file_roles[f].add(role)
            for c in (meta.get("enumConstants") or ()):
                if isinstance(c, str) and c:
                    file_enum_consts[f].add(c)
            for g in (meta.get("enumLiteralGates") or ()):
                if isinstance(g, dict):
                    for lit in (g.get("literals") or g.get("constants") or ()):
                        if isinstance(lit, str) and lit:
                            file_gate_lits[f].add(lit)
            for lit in (meta.get("enumStringLiterals") or ()):
                if isinstance(lit, str) and lit:
                    file_gate_lits[f].add(lit)
            for d in (meta.get("enumDispatches") or ()):
                if isinstance(d, dict):
                    for lit in (d.get("constants") or d.get("literals") or ()):
                        if isinstance(lit, str) and lit:
                            file_gate_lits[f].add(lit)
                    en = str(d.get("enum") or d.get("enumName") or "")
                    if en:
                        file_gate_lits[f].add(en)
        elif nid.startswith(_VIRTUAL_PREFIXES) and f:
            # Virtual node still records its backing file if not otherwise known
            pass

    for _, f_raw, role in (all_known_files or ()):
        f = str(f_raw or "").replace("\\", "/")
        if f:
            _, unp_k = _strip_alias_prefix(f)
            if not _is_candidate_source_file(unp_k):
                continue
            if role:
                file_roles[f].add(str(role))
            elif f not in file_roles:
                file_roles[f].add(_infer_role_from_path(f))

    for f_raw in (extra_files or ()):
        f = str(f_raw or "").replace("\\", "/")
        if f and f not in file_roles:
            _, unp = _strip_alias_prefix(f)
            if _is_candidate_source_file(unp):
                file_roles[f].add(_infer_role_from_path(f))

    adj_1hop: dict[str, set[str]] = collections.defaultdict(set)
    virt_files: dict[str, set[str]] = collections.defaultdict(set)
    for e in (cg.get("edges") or ()):
        if not isinstance(e, dict):
            continue
        s = str(e.get("source") or e.get("from") or e.get("src") or "")
        t = str(e.get("target") or e.get("to") or e.get("dst") or "")
        sf = nid_to_file.get(s, "")
        tf = nid_to_file.get(t, "")
        if sf and tf and sf != tf:
            adj_1hop[sf].add(tf)
            adj_1hop[tf].add(sf)
        elif sf and t.startswith(_VIRTUAL_PREFIXES):
            virt_files[t].add(sf)
        elif tf and s.startswith(_VIRTUAL_PREFIXES):
            virt_files[s].add(tf)

    adj_2hop: dict[str, set[str]] = collections.defaultdict(set)
    for vf_set in virt_files.values():
        if 2 <= len(vf_set) <= 40:
            vf_list = list(vf_set)
            for fa in vf_list:
                for fb in vf_list:
                    if fa != fb:
                        adj_2hop[fa].add(fb)

    primary_role: dict[str, str] = {}
    for f, rset in file_roles.items():
        if rset:
            primary_role[f] = min(rset, key=lambda r: (_ROLE_PRIORITY.get(r, 99), r))
        else:
            primary_role[f] = _infer_role_from_path(f)

    known_files = sorted(file_roles.keys())
    token_df: collections.Counter[str] = collections.Counter()
    for kf in known_files:
        for tok in set(_file_domain_tokens(kf)):
            token_df[tok] += 1
    n_known = len(known_files)
    # Continuous corpus DF cutoff: ubiquitous prefix tokens (>8% of files and >8 occurrences; naturally inactive on <=8-file fixtures)
    high_df_cutoff = max(8, int(0.08 * n_known))
    high_df_tokens: frozenset[str] = frozenset(
        tok for tok, df_cnt in token_df.items() if df_cnt > high_df_cutoff
    )

    return {
        "fileRoles": file_roles,
        "primaryRole": primary_role,
        "adj1Hop": adj_1hop,
        "adj2Hop": adj_2hop,
        "enumConsts": file_enum_consts,
        "gateLits": file_gate_lits,
        "knownFiles": known_files,
        "highDfTokens": high_df_tokens,
        "inSubgraphFiles": set(nid_to_file.values()),
    }


def _file_has_role(fpath: str, role: str, ctx: dict[str, Any]) -> bool:
    if not role:
        return True
    rset = ctx["fileRoles"].get(fpath)
    if not rset:
        return _infer_role_from_path(fpath) == role
    return role in rset


def _distinctive_domain_tokens(rel: str, ctx: dict[str, Any]) -> list[str]:
    high_df = ctx.get("highDfTokens") or frozenset()
    return [t for t in _file_domain_tokens(rel) if t not in high_df]


def _bridge_matches(
    src: str,
    dst: str,
    bridge: str,
    ctx: dict[str, Any],
    *,
    local_subgraph: bool = False,
) -> bool:
    if src == dst:
        return False
    if bridge in ("exact_pair", "any"):
        return True
    if bridge == "graph_1hop":
        if local_subgraph and dst not in ctx["inSubgraphFiles"]:
            return True
        return dst in ctx["adj1Hop"].get(src, ())
    if bridge == "graph_2hop_channel":
        if local_subgraph and dst not in ctx["inSubgraphFiles"]:
            return True
        return dst in ctx["adj2Hop"].get(src, ()) or dst in ctx["adj1Hop"].get(src, ())
    if bridge == "shared_enum_family":
        ec_s = ctx["enumConsts"].get(src, set())
        gl_d = ctx["gateLits"].get(dst, set())
        ec_d = ctx["enumConsts"].get(dst, set())
        gl_s = ctx["gateLits"].get(src, set())
        if (ec_s and gl_d and (ec_s & gl_d)) or (ec_d and gl_s and (ec_d & gl_s)):
            return True
        # Stem-family fallback only when at least one side is an enum/gate file
        roles_both = ctx["fileRoles"].get(src, set()) | ctx["fileRoles"].get(dst, set())
        if "enum" in roles_both or "enum" in src.lower() or "enum" in dst.lower() or "gate" in dst.lower():
            toks_s = _distinctive_domain_tokens(src, ctx)
            toks_d = _distinctive_domain_tokens(dst, ctx)
            if toks_s and toks_d and set(toks_s) == set(toks_d):
                return True
        return False
    if bridge == "shared_stem_token":
        toks_s = _distinctive_domain_tokens(src, ctx)
        toks_d = _distinctive_domain_tokens(dst, ctx)
        if not toks_s or not toks_d:
            return False
        set_s, set_d = set(toks_s), set(toks_d)
        if set_s == set_d:
            return True
        overlap = set_s & set_d
        if not overlap:
            return False
        min_len = min(len(set_s), len(set_d))
        max_len = max(len(set_s), len(set_d))
        if min_len >= 2:
            return len(overlap) >= min_len and (len(overlap) * 2 >= max_len)
        return max_len <= 2 and any(len(t) >= 5 for t in overlap)
    return False


def _common_suffix_word_boundary(names: list[str]) -> str:
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    rev = [n[::-1] for n in names]
    min_len = min(len(r) for r in rev)
    common_len = 0
    for i in range(min_len):
        ch = rev[0][i]
        if all(r[i] == ch for r in rev[1:]):
            common_len += 1
        else:
            break
    if common_len == 0:
        return ""
    suf = names[0][len(names[0]) - common_len:]
    # Trim leading partial lowercase fragment before an uppercase or separator boundary if suffix crosses into ext
    if "." in suf:
        stem_part, ext_part = suf.rsplit(".", 1)
        if stem_part:
            m_upper = re.search(r"[A-Z][A-Za-z0-9]*$", stem_part)
            if m_upper and len(m_upper.group(0)) >= 2:
                return m_upper.group(0) + "." + ext_part
            m_sep = re.search(r"[_-]([A-Za-z0-9]+)$", stem_part)
            if m_sep:
                return m_sep.group(0) + "." + ext_part
        return "." + ext_part
    return ""


def _lgg_path_glob(
    paths: list[str],
    *,
    broad: bool = False,
    counterexamples: set[str] | None = None,
) -> str:
    uniq = sorted({p.replace("\\", "/") for p in paths if p})
    if not uniq:
        return ""
    if len(uniq) == 1 and not broad:
        return uniq[0]

    aliases = {_strip_alias_prefix(p)[0] for p in uniq}
    alias_prefix = (next(iter(aliases)) + ":") if len(aliases) == 1 and next(iter(aliases)) else ""
    rels = [_strip_alias_prefix(p)[1] if alias_prefix else p for p in uniq]

    exts = {"." + r.rsplit(".", 1)[-1] if "." in r.rsplit("/", 1)[-1] else "" for r in rels}
    common_ext = next(iter(exts)) if len(exts) == 1 else ""

    split_dirs = [r.split("/")[:-1] for r in rels]
    filenames = [r.rsplit("/", 1)[-1] for r in rels]

    common_dir_parts: list[str] = []
    if split_dirs:
        min_d = min(len(d) for d in split_dirs)
        for i in range(min_d):
            seg = split_dirs[0][i]
            if all(d[i] == seg for d in split_dirs[1:]):
                common_dir_parts.append(seg)
            else:
                break

    if broad:
        top_dir = common_dir_parts[0] if common_dir_parts else ""
        fn_broad = f"*{common_ext}" if common_ext else "*"
        if top_dir:
            return f"{alias_prefix}{top_dir}/**/{fn_broad}"
        return f"{alias_prefix}**/{fn_broad}" if alias_prefix else fn_broad

    common_suf = _common_suffix_word_boundary(filenames)
    if common_suf and common_suf != common_ext:
        fn_pat = f"*{common_suf}"
    elif common_ext:
        fn_pat = f"*{common_ext}"
    else:
        fn_pat = "*"

    # Check if a tighter basename suffix alone already excludes all counterexamples
    if counterexamples and fn_pat != "*" and fn_pat != f"*{common_ext}":
        if not any(_match_glob(ce, fn_pat) for ce in counterexamples):
            if common_dir_parts:
                return f"{alias_prefix}{'/'.join(common_dir_parts)}/**/{fn_pat}"
            return f"{alias_prefix}{fn_pat}"

    common_dir = "/".join(common_dir_parts)
    if all(d == common_dir_parts for d in split_dirs):
        return f"{alias_prefix}{common_dir}/{fn_pat}" if common_dir else f"{alias_prefix}{fn_pat}"
    if common_dir:
        return f"{alias_prefix}{common_dir}/**/{fn_pat}"
    return f"{alias_prefix}**/{fn_pat}" if alias_prefix else fn_pat


def _is_specific_glob(pat: str) -> bool:
    """Reject overly broad top-level wildcard globs like `*.java` or `*Controller.java`."""
    if not pat:
        return False
    if "*" not in pat and "?" not in pat:
        return True
    _, rel = _strip_alias_prefix(pat)
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    if not parts:
        return False
    dir_segs = [d for d in parts[:-1] if "*" not in d and "?" not in d]
    fname = parts[-1]
    stem = fname.rsplit(".", 1)[0] if "." in fname else fname
    concrete_stem = re.sub(r"[*?]+", "", stem)
    return (len(dir_segs) >= 2) or (len(dir_segs) >= 1 and len(concrete_stem) >= 4)


def _replay_candidate(
    trig_role: str,
    trig_glob: str,
    tgt_role: str,
    tgt_glob: str,
    bridge: str,
    mined_pairs: list[dict[str, Any]],
    clean_commits: list[dict[str, Any]],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    # 1. Recall hits from mined omission pairs matched by this rule
    matched_pairs: list[dict[str, Any]] = []
    distinct_events: set[str] = set()
    for idx_p, p in enumerate(mined_pairs):
        src, dst = p["src"], p["dst"]
        if not (_match_glob(src, trig_glob) and _match_glob(dst, tgt_glob)):
            continue
        if not _file_has_role(src, trig_role, ctx):
            continue
        if not _file_has_role(dst, tgt_role, ctx):
            continue
        if _bridge_matches(src, dst, bridge, ctx):
            matched_pairs.append(p)
            ev_key = str(p.get("fixSha") or p.get("baseSha") or f"flag_{idx_p}")
            distinct_events.add(ev_key)

    # Pre-filter candidate trigger & target universes and cap per-trigger fan-out
    trig_universe = [
        f for f in ctx["knownFiles"]
        if _match_glob(f, trig_glob) and _file_has_role(f, trig_role, ctx)
    ]
    tgt_universe = [
        f for f in ctx["knownFiles"]
        if _match_glob(f, tgt_glob) and _file_has_role(f, tgt_role, ctx)
    ]
    preds_cache: dict[str, list[str]] = {}
    max_fanout = 0
    for s_f in trig_universe:
        p_list = [dst for dst in tgt_universe if dst != s_f and _bridge_matches(s_f, dst, bridge, ctx)]
        preds_cache[s_f] = p_list
        if len(p_list) > max_fanout:
            max_fanout = len(p_list)

    recall_hits = len(distinct_events)
    fp_count = 0
    fp_examples: set[str] = set()

    for c in clean_commits:
        c_files = c["files"]
        c_synced = set(c.get("syncedFiles") or c_files)
        commit_hit = False
        commit_fp = False
        for src in c_files:
            if not _match_glob(src, trig_glob) or not _file_has_role(src, trig_role, ctx):
                continue
            preds = preds_cache.get(src)
            if preds is None:
                preds = [dst for dst in tgt_universe if dst != src and _bridge_matches(src, dst, bridge, ctx)]
                preds_cache[src] = preds
                if len(preds) > max_fanout:
                    max_fanout = len(preds)
            if not preds:
                continue
            # Isomorphic universal check: runtime `evaluate_learned_rules` warns on EVERY untouched `dst` in `preds`
            missing_preds = [dst for dst in preds if dst not in c_synced]
            if not missing_preds:
                commit_hit = True
            else:
                commit_fp = True
                fp_examples.add(src)
        if commit_fp:
            fp_count += 1
        elif commit_hit:
            recall_hits += 1

    eval_count = len(clean_commits)
    fp_rate = fp_count / max(1, eval_count) if eval_count > 0 else 0.0
    trigger_precision = recall_hits / max(1, recall_hits + fp_count)
    sample_commits = sorted({str(p.get("fixSha") or p.get("baseSha") or "") for p in matched_pairs if p.get("fixSha") or p.get("baseSha")})[:6]
    return {
        "support": len(distinct_events),
        "recallHits": recall_hits,
        "falsePositives": fp_count,
        "evaluatedCommits": eval_count,
        "fpRate": round(fp_rate, 6),
        "triggerPrecision": round(trigger_precision, 6),
        "maxFanout": max_fanout,
        "sampleCommits": sample_commits,
        "fpExamples": fp_examples,
    }


def _make_rule_id(trig_role: str, trig_glob: str, tgt_role: str, tgt_glob: str, bridge: str) -> str:
    raw = f"{trig_role}|{trig_glob}|{tgt_role}|{tgt_glob}|{bridge}"
    return "LRN-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _pick_best_bridge(pairs: list[dict[str, Any]], ctx: dict[str, Any]) -> str:
    for br in ("graph_1hop", "graph_2hop_channel", "shared_enum_family", "shared_stem_token"):
        if all(_bridge_matches(p["src"], p["dst"], br, ctx) for p in pairs):
            return br
    return "exact_pair"


def synthesize_and_verify_rules(
    root: Path,
    cg: dict[str, Any],
    sib_map: dict[str, dict[str, Any]] | None = None,
    flags: list[dict[str, Any]] | None = None,
    *,
    max_commits: int = 400,
    max_replay_commits: int = 200,
    max_fp_rate: float = 0.02,
    min_support: int = 2,
) -> dict[str, Any]:
    mined = mine_followup_omission_pairs(root, sib_map=sib_map, flags=flags, max_commits=max_commits)
    pairs = mined["pairs"]
    clean_commits = mined["cleanCommits"][:max_replay_commits]

    extra_files: list[str] = []
    for p in pairs:
        extra_files.append(p["src"])
        extra_files.append(p["dst"])
    for c in clean_commits:
        extra_files.extend(c["files"])
    ctx = _build_cg_context(cg, extra_files=extra_files)

    # Group mined pairs by (src_role, dst_role, src_alias, dst_alias, src_ext, dst_ext)
    groups: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for p in pairs:
        src, dst = p["src"], p["dst"]
        sr = ctx["primaryRole"].get(src) or _infer_role_from_path(src)
        dr = ctx["primaryRole"].get(dst) or _infer_role_from_path(dst)
        sa, sr_rel = _strip_alias_prefix(src)
        da, dr_rel = _strip_alias_prefix(dst)
        sext = "." + sr_rel.rsplit(".", 1)[-1] if "." in sr_rel.rsplit("/", 1)[-1] else ""
        dext = "." + dr_rel.rsplit(".", 1)[-1] if "." in dr_rel.rsplit("/", 1)[-1] else ""
        groups[(sr, dr, sa, da, sext, dext)].append(p)

    accepted_rules: list[dict[str, Any]] = []
    rejected_rules: list[dict[str, Any]] = []
    seen_rule_ids: set[str] = set()

    def _passes(ev: dict[str, Any], tg: str, dg: str, br: str) -> bool:
        if ev.get("maxFanout", 0) > MAX_RULE_FANOUT:
            return False
        has_wild = ("*" in tg or "?" in tg or "*" in dg or "?" in dg)
        if has_wild:
            if br in ("exact_pair", "any"):
                return False
            if not (_is_specific_glob(tg) and _is_specific_glob(dg)):
                return False
            if ev.get("maxFanout", 0) < 1:
                return False
        else:
            if br == "exact_pair":
                has_aff = (
                    any(
                        _bridge_matches(tg, dg, b_chk, ctx)
                        for b_chk in ("graph_1hop", "graph_2hop_channel", "shared_enum_family", "shared_stem_token")
                    )
                    or bool(set(_distinctive_domain_tokens(tg, ctx)) & set(_distinctive_domain_tokens(dg, ctx)))
                )
                if not has_aff and ev["support"] < max(min_support, 3):
                    return False
        return (
            ev["support"] >= min_support
            and ev["fpRate"] <= max_fp_rate
            and ev["triggerPrecision"] >= 0.55
        )

    def _build_rule(tr: str, tg: str, dr: str, dg: str, br: str, ev: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": _make_rule_id(tr, tg, dr, dg, br),
            "status": "ACTIVE",
            "trigger": {"role": tr, "pathGlob": tg},
            "target": {"role": dr, "pathGlob": dg},
            "bridge": br,
            "evidence": {
                "support": ev["support"],
                "evaluatedCommits": ev["evaluatedCommits"],
                "recallHits": ev["recallHits"],
                "falsePositives": ev["falsePositives"],
                "fpRate": ev["fpRate"],
                "triggerPrecision": ev["triggerPrecision"],
                "sampleCommits": ev["sampleCommits"],
            },
            "message": f"Learned co-change rule ({br}): edits matching `{tg}` historically required syncing `{dg}`.",
        }

    for (sr, dr, _, _, _, _), g_pairs in sorted(groups.items()):
        srcs = [p["src"] for p in g_pairs]
        dsts = [p["dst"] for p in g_pairs]
        best_bridge = _pick_best_bridge(g_pairs, ctx)

        # Round 0: Broad Anti-Unification glob (use permissive probe to collect FP counterexamples)
        r0_trig_glob = _lgg_path_glob(srcs, broad=True)
        r0_tgt_glob = _lgg_path_glob(dsts, broad=True)
        ev0 = _replay_candidate("", r0_trig_glob, dr, r0_tgt_glob, "any", pairs, clean_commits, ctx)
        if best_bridge != "exact_pair":
            r1_trig_glob = _lgg_path_glob(srcs, broad=False)
            r1_tgt_glob = _lgg_path_glob(dsts, broad=False)
            ev1_check = _replay_candidate(sr, r1_trig_glob, dr, r1_tgt_glob, best_bridge, pairs, clean_commits, ctx)
            if _passes(ev1_check, r1_trig_glob, r1_tgt_glob, best_bridge):
                rule = _build_rule(sr, r1_trig_glob, dr, r1_tgt_glob, best_bridge, ev1_check)
                if rule["id"] not in seen_rule_ids:
                    seen_rule_ids.add(rule["id"])
                    accepted_rules.append(rule)
                continue
            ev0_concrete = _replay_candidate(sr, r0_trig_glob, dr, r0_tgt_glob, best_bridge, pairs, clean_commits, ctx)
            if _passes(ev0_concrete, r0_trig_glob, r0_tgt_glob, best_bridge):
                rule = _build_rule(sr, r0_trig_glob, dr, r0_tgt_glob, best_bridge, ev0_concrete)
                if rule["id"] not in seen_rule_ids:
                    seen_rule_ids.add(rule["id"])
                    accepted_rules.append(rule)
                continue

        # Round 1: Tighten pathGlob using counterexamples from Round 0 (with broad stem bridge when applicable)
        r1_trig_glob = _lgg_path_glob(srcs, broad=False, counterexamples=ev0["fpExamples"])
        r1_tgt_glob = _lgg_path_glob(dsts, broad=False)
        r1_bridge = "shared_stem_token" if all(_bridge_matches(p["src"], p["dst"], "shared_stem_token", ctx) for p in g_pairs) else best_bridge
        if r1_bridge != "exact_pair":
            ev1 = _replay_candidate(sr, r1_trig_glob, dr, r1_tgt_glob, r1_bridge, pairs, clean_commits, ctx)
            if _passes(ev1, r1_trig_glob, r1_tgt_glob, r1_bridge):
                if best_bridge not in (r1_bridge, "exact_pair"):
                    ev_best = _replay_candidate(sr, r1_trig_glob, dr, r1_tgt_glob, best_bridge, pairs, clean_commits, ctx)
                    if _passes(ev_best, r1_trig_glob, r1_tgt_glob, best_bridge):
                        ev1, r1_bridge = ev_best, best_bridge
                rule = _build_rule(sr, r1_trig_glob, dr, r1_tgt_glob, r1_bridge, ev1)
                if rule["id"] not in seen_rule_ids:
                    seen_rule_ids.add(rule["id"])
                    accepted_rules.append(rule)
                continue

        # Round 2: Tighten bridge (graph_1hop -> graph_2hop_channel -> shared_enum_family -> shared_stem_token)
        accepted_r2 = False
        if best_bridge not in (r1_bridge, "exact_pair"):
            ev2 = _replay_candidate(sr, r1_trig_glob, dr, r1_tgt_glob, best_bridge, pairs, clean_commits, ctx)
            if _passes(ev2, r1_trig_glob, r1_tgt_glob, best_bridge):
                rule = _build_rule(sr, r1_trig_glob, dr, r1_tgt_glob, best_bridge, ev2)
                if rule["id"] not in seen_rule_ids:
                    seen_rule_ids.add(rule["id"])
                    accepted_rules.append(rule)
                accepted_r2 = True
        if accepted_r2:
            continue

        # Round 3: Tighten to exact_pair
        by_exact: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
        for p in g_pairs:
            by_exact[(p["src"], p["dst"])].append(p)
        for (esrc, edst), epairs in sorted(by_exact.items()):
            ev3 = _replay_candidate(sr, esrc, dr, edst, "exact_pair", epairs, clean_commits, ctx)
            if _passes(ev3, esrc, edst, "exact_pair"):
                rule = _build_rule(sr, esrc, dr, edst, "exact_pair", ev3)
                if rule["id"] not in seen_rule_ids:
                    seen_rule_ids.add(rule["id"])
                    accepted_rules.append(rule)
            else:
                rejected_rules.append({
                    "id": _make_rule_id(sr, esrc, dr, edst, "exact_pair"),
                    "trigger": {"role": sr, "pathGlob": esrc},
                    "target": {"role": dr, "pathGlob": edst},
                    "bridge": "exact_pair",
                    "evidence": {
                        "support": ev3["support"],
                        "evaluatedCommits": ev3["evaluatedCommits"],
                        "recallHits": ev3["recallHits"],
                        "falsePositives": ev3["falsePositives"],
                        "fpRate": ev3["fpRate"],
                        "triggerPrecision": ev3["triggerPrecision"],
                    },
                    "reason": (
                        "MAX_FANOUT_EXCEEDED" if ev3.get("maxFanout", 0) > MAX_RULE_FANOUT
                        else "LOW_SUPPORT" if ev3["support"] < min_support
                        else "HIGH_FP_RATE" if ev3["fpRate"] > max_fp_rate
                        else "LOW_TRIGGER_PRECISION" if ev3["triggerPrecision"] < 0.55
                        else "LOW_DOMAIN_AFFINITY"
                    ),
                })

    return {
        "ok": True,
        "acceptedRules": accepted_rules,
        "rejectedRules": rejected_rules,
        "minedPairsCount": len(pairs),
        "evaluatedCommits": len(clean_commits),
        "commitsParsed": mined["commitsParsed"],
    }


def compute_posterior_precision(
    entry: dict[str, Any] | None,
    prior_alpha: float = 3.0,
    prior_beta: float = 1.0,
) -> float:
    if entry is None:
        return prior_alpha / max(1e-9, prior_alpha + prior_beta)
    if "alpha" in entry and "beta" in entry:
        try:
            a = float(entry["alpha"])
            b = float(entry["beta"])
            if a + b > 0:
                return a / (a + b)
        except (TypeError, ValueError):
            pass
    if "posteriorPrecision" in entry:
        try:
            return float(entry["posteriorPrecision"])
        except (TypeError, ValueError):
            pass
    return prior_alpha / max(1e-9, prior_alpha + prior_beta)


def evaluate_learned_rules(
    cg: dict[str, Any],
    changed_files: set[str],
    rules: list[dict[str, Any]],
    telemetry: dict[str, dict[str, Any]] | None = None,
    *,
    all_known_files: list[tuple[str, str, str]] | None = None,
    dampen_threshold: float = 0.35,
) -> dict[str, list[dict[str, Any]]]:
    findings: list[dict[str, Any]] = []
    dampened: list[dict[str, Any]] = []
    if not changed_files or not rules:
        return {"findings": findings, "dampenedBlindSpots": dampened}

    norm_changed = {
        norm_f
        for f in changed_files
        if f and _is_candidate_source_file(_strip_alias_prefix(norm_f := f.replace("\\", "/"))[1])
    }
    if not norm_changed:
        return {"findings": findings, "dampenedBlindSpots": dampened}
    ctx = _build_cg_context(cg, extra_files=sorted(norm_changed), all_known_files=all_known_files)
    local_subgraph = bool(cg.get("localSubgraph"))
    seen_hits: set[tuple[str, str, str]] = set()

    for rule in rules:
        if not _valid_rule_entry(rule):
            continue
        if str(rule.get("status") or "ACTIVE").upper() != "ACTIVE":
            continue
        rid = str(rule["id"])
        trig = rule["trigger"]
        tgt = rule["target"]
        trig_glob = str(trig["pathGlob"])
        tgt_glob = str(tgt["pathGlob"])
        trig_role = str(trig.get("role") or "")
        tgt_role = str(tgt.get("role") or "")
        bridge = str(rule["bridge"])

        t_entry = (telemetry or {}).get(rid)
        precision = compute_posterior_precision(t_entry)
        is_dampened = t_entry is not None and precision < dampen_threshold

        matched_srcs = [src for src in sorted(norm_changed) if _match_glob(src, trig_glob)]
        if not matched_srcs:
            continue

        candidate_dsts = [
            dst for dst in ctx["knownFiles"]
            if dst not in norm_changed
            and _match_glob(dst, tgt_glob)
            and _file_has_role(dst, tgt_role, ctx)
        ]
        if not candidate_dsts:
            continue

        for src in matched_srcs:
            if not _file_has_role(src, trig_role, ctx):
                continue
            for dst in candidate_dsts:
                if src == dst or (rid, src, dst) in seen_hits:
                    continue
                if not _bridge_matches(src, dst, bridge, ctx, local_subgraph=local_subgraph):
                    continue
                seen_hits.add((rid, src, dst))
                item = {
                    "code": "LEARNED_COCHANGE_RULE",
                    "ruleId": rid,
                    "severity": "MEDIUM",
                    "confidence": "HEURISTIC",
                    "editedFile": src,
                    "missingFile": dst,
                    "bridge": bridge,
                    "message": str(
                        rule.get("message")
                        or f"Learned co-change rule {rid}: edits to {src} historically required syncing {dst}."
                    ),
                }
                if is_dampened:
                    item["posteriorPrecision"] = round(precision, 6)
                    dampened.append(item)
                else:
                    findings.append(item)

    return {"findings": findings, "dampenedBlindSpots": dampened}


def reconcile_rule_telemetry(
    telemetry: dict[str, dict[str, Any]],
    pending_observations: list[dict[str, str]],
    current_head_sha: str,
    changed_files_by_base_sha: dict[str, set[str]],
    false_positive_flags: list[dict[str, Any]] | None = None,
    *,
    prior_alpha: float = 3.0,
    prior_beta: float = 1.0,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    updated: dict[str, dict[str, Any]] = {}
    for rid, row in (telemetry or {}).items():
        if not isinstance(row, dict):
            continue
        updated[rid] = {
            "ruleId": str(row.get("ruleId") or rid),
            "alpha": float(row.get("alpha", prior_alpha)),
            "beta": float(row.get("beta", prior_beta)),
            "firedCount": int(row.get("firedCount", 0)),
            "adoptedCount": int(row.get("adoptedCount", 0)),
            "ignoredCount": int(row.get("ignoredCount", 0)),
            "fpFlags": int(row.get("fpFlags", 0)),
            "appliedFlagIds": list(row.get("appliedFlagIds") or []),
            "posteriorPrecision": compute_posterior_precision(row, prior_alpha, prior_beta),
        }

    def _ensure_row(rid: str) -> dict[str, Any]:
        if rid not in updated:
            updated[rid] = {
                "ruleId": rid,
                "alpha": float(prior_alpha),
                "beta": float(prior_beta),
                "firedCount": 0,
                "adoptedCount": 0,
                "ignoredCount": 0,
                "fpFlags": 0,
                "appliedFlagIds": [],
                "posteriorPrecision": prior_alpha / max(1e-9, prior_alpha + prior_beta),
            }
        return updated[rid]

    remaining: list[dict[str, str]] = []
    for obs in (pending_observations or ()):
        if not isinstance(obs, dict):
            continue
        rule_id = str(obs.get("ruleId") or "").strip()
        base_sha = str(obs.get("baseSha") or "").strip()
        missing_file = str(obs.get("missingFile") or "").replace("\\", "/").strip()
        edited_file = str(obs.get("editedFile") or "").replace("\\", "/").strip()

        # Never track degenerate in-file self-touch observations (e.g. WL_TOPOLOGICAL_DEVIATION)
        if (
            not rule_id
            or not missing_file
            or rule_id.startswith("WL_TOPOLOGICAL_DEVIATION")
            or (edited_file and edited_file == missing_file)
        ):
            continue

        if current_head_sha and base_sha and base_sha != current_head_sha:
            if base_sha in changed_files_by_base_sha:
                changed_set = {f.replace("\\", "/") for f in changed_files_by_base_sha[base_sha]}
                row = _ensure_row(rule_id)
                row["firedCount"] += 1
                if missing_file in changed_set:
                    row["alpha"] += 1.0
                    row["adoptedCount"] += 1
                else:
                    row["beta"] += 1.0
                    row["ignoredCount"] += 1
            # Once HEAD advances beyond base_sha, observation is settled (or expired if unreachable)
            continue

        remaining.append(dict(obs))

    for flg in (false_positive_flags or ()):
        if not isinstance(flg, dict):
            continue
        if str(flg.get("kind", "false-positive")).lower() != "false-positive":
            continue
        tgt = str(flg.get("target") or "").strip()
        if not tgt:
            continue
        fid = str(flg.get("id") or f"{tgt}:{flg.get('at', '')}")
        row = _ensure_row(tgt)
        if fid not in row["appliedFlagIds"]:
            row["appliedFlagIds"].append(fid)
            row["beta"] += 2.5
            row["fpFlags"] += 1

    for row in updated.values():
        row["posteriorPrecision"] = round(compute_posterior_precision(row, prior_alpha, prior_beta), 6)

    return updated, remaining


def _composite_head_signature(root: Path, sib_map: dict[str, dict[str, Any]] | None = None) -> tuple[str, dict[str, str]]:
    head_map: dict[str, str] = {}
    prim_sha, _ = git_head(root)
    if not prim_sha:
        return "", {}
    head_map[""] = prim_sha
    parts = [f"root={prim_sha}"]
    if sib_map:
        for alias, scfg in sorted(sib_map.items()):
            if not isinstance(scfg, dict) or not scfg.get("available") or not scfg.get("abs"):
                continue
            p_abs = Path(scfg["abs"])
            if not is_git_repo(p_abs):
                continue
            p_sha, _ = git_head(p_abs)
            if p_sha:
                head_map[alias] = p_sha
                parts.append(f"{alias}={p_sha}")
    return "|".join(parts), head_map


def _parse_head_signature(sig: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for seg in (sig or "").split("|"):
        if "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        if k == "flags":
            continue
        if v:
            out["" if k == "root" else k] = v
    return out


def _materialize_store_rules_if_needed(root: Path, store_rules: list[dict[str, Any]]) -> bool:
    if not store_rules:
        return False
    json_path = learned_rules_path(root)
    if not json_path.is_file():
        save_learned_rules(root, store_rules, replace=False)
        return True
    existing_json_ids = {
        str(r["id"]) for r in load_learned_rules(root, include_inactive=True, include_store=False)
    }
    if any(str(r.get("id") or "") not in existing_json_ids for r in store_rules if _valid_rule_entry(r)):
        save_learned_rules(root, store_rules, replace=False)
        return True
    return False


def _has_new_fix_commits_since(
    root: Path,
    sib_map: dict[str, dict[str, Any]] | None,
    prev_map: dict[str, str],
    curr_map: dict[str, str],
) -> bool:
    for key, curr_sha in curr_map.items():
        prev_sha = prev_map.get(key, "")
        if not prev_sha:
            return True
        if prev_sha == curr_sha:
            continue
        repo_p = root if key == "" else Path((sib_map or {}).get(key, {}).get("abs", ""))
        if not repo_p or not is_git_repo(repo_p):
            continue
        proc = _git(repo_p, "log", "--no-merges", "--format=%s", f"{prev_sha}..{curr_sha}")
        if proc.returncode != 0:
            # Rebase or force-push made prev_sha unreachable -> re-evaluate safely
            return True
        for subj in (proc.stdout or "").splitlines():
            if _FIX_INTENT_RE.search(subj):
                return True
    return False


def auto_evolve_rules(
    root: Path,
    cg: dict[str, Any],
    sib_map: dict[str, dict[str, Any]] | None = None,
    graph_dir: Path | None = None,
    *,
    persist_json: bool = False,
    force: bool = False,
    max_commits: int = 400,
    max_fp_rate: float = 0.02,
    min_support: int = 2,
) -> dict[str, Any]:
    """Incrementally synthesize & verify project co-change rules across setup, sync, and post-commit hooks."""
    if not is_git_repo(root):
        return {"evolved": False, "reason": "not_git_repo", "activeCount": len(load_learned_rules(root))}
    comp_sig, curr_heads = _composite_head_signature(root, sib_map)
    if not comp_sig:
        return {"evolved": False, "reason": "no_git_head", "activeCount": len(load_learned_rules(root))}

    flags_list: list[dict[str, Any]] = []
    gdir = graph_dir or (root / "docs/cotouch")
    for cand_flag_p in (gdir / "ledgers/flags.jsonl", root / ".cotouch/flags.jsonl"):
        if cand_flag_p.is_file():
            try:
                raw_lines = cand_flag_p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                raw_lines = []
            for raw_ln in raw_lines:
                s_ln = raw_ln.strip()
                if not s_ln:
                    continue
                try:
                    obj = json.loads(s_ln)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    flags_list.append(obj)
            break
    open_gap_blobs = sorted(
        f"{f.get('id', '')}:{f.get('target', '')}:{f.get('note', '')}"
        for f in flags_list
        if str(f.get("status", "open")).lower() == "open"
        and str(f.get("kind", "")).lower() in ("gap", "bypass")
        and bool(_FLAG_PAIR_RE.search(f"{f.get('target', '')} {f.get('note', '')}"))
    )
    if open_gap_blobs:
        f_dig = hashlib.sha256("\n".join(open_gap_blobs).encode("utf-8")).hexdigest()[:12]
        comp_sig = f"{comp_sig}|flags={f_dig}"

    last_sig, prev_store_rules = load_auto_learned_rules_from_store(root)
    if not force and last_sig == comp_sig:
        persisted = _materialize_store_rules_if_needed(root, prev_store_rules) if persist_json else False
        return {
            "evolved": False,
            "reason": "up_to_date",
            "activeCount": len(load_learned_rules(root)),
            "persistedJson": persisted,
        }

    if not force and last_sig:
        old_flag_tok = next((s for s in last_sig.split("|") if s.startswith("flags=")), "")
        new_flag_tok = next((s for s in comp_sig.split("|") if s.startswith("flags=")), "")
        prev_heads = _parse_head_signature(last_sig)
        if old_flag_tok == new_flag_tok and prev_heads and not _has_new_fix_commits_since(root, sib_map, prev_heads, curr_heads):
            save_auto_learned_rules_to_store(root, comp_sig, prev_store_rules)
            persisted = _materialize_store_rules_if_needed(root, prev_store_rules) if persist_json else False
            return {
                "evolved": False,
                "reason": "no_new_fix_commits",
                "activeCount": len(load_learned_rules(root)),
                "persistedJson": persisted,
            }

    synth = synthesize_and_verify_rules(
        root,
        cg,
        sib_map=sib_map,
        flags=flags_list,
        max_commits=max_commits,
        max_fp_rate=max_fp_rate,
        min_support=min_support,
    )
    accepted = list(synth.get("acceptedRules") or [])
    save_auto_learned_rules_to_store(root, comp_sig, accepted)
    persisted = False
    if persist_json and (accepted or learned_rules_path(root).is_file()):
        save_learned_rules(root, accepted, replace=False)
        persisted = True
    return {
        "evolved": True,
        "synthesizedCount": len(accepted),
        "activeCount": len(load_learned_rules(root)),
        "persistedJson": persisted,
    }
