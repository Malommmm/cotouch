"""Zero-dependency Git evolutionary coupling miner (ROSE / TARMAQ confidence) and Reciprocal Rank Fusion (RRF)."""
from __future__ import annotations

import collections
import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

from .common import _git, git_head, is_git_repo
from .scan import is_production_source

EVO_CACHE_FORMAT_VERSION = 1
_CODE_LIKE_EXTS = {
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue",
    ".xml", ".sql", ".prisma",
}


def _evo_cache_path(root: Path) -> Path:
    git_dir = root / ".git"
    if git_dir.is_dir():
        return git_dir / "deep-graph-evo-cache.json"
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"deep-graph-evo-{key}.json"


def _is_evo_candidate(rel: str) -> bool:
    if "." not in rel:
        return False
    ext = "." + rel.rsplit(".", 1)[-1].lower()
    return ext in _CODE_LIKE_EXTS and is_production_source(rel)


def rrf_fuse(
    ranked_lists: list[list[str]],
    weights: list[float] | None = None,
    k0: int = 60,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion (Cormack et al., SIGIR 2009) over heterogeneous ranked file lists."""
    scores: dict[str, float] = collections.defaultdict(float)
    ws = weights if weights is not None else [1.0] * len(ranked_lists)
    for lst, w in zip(ranked_lists, ws):
        if w <= 0 or not lst:
            continue
        for rank_idx, item in enumerate(lst):
            scores[item] += w / (k0 + rank_idx + 1)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def load_or_build_evo_index(
    root: Path,
    max_commits: int = 4000,
    max_commit_files: int = 30,
    top_partners_per_file: int = 50,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Mine co-change counts from local Git history with HEAD-keyed cache; gracefully degrades on shallow clones."""
    empty = {"available": False, "headSha": None, "commitsParsed": 0, "counts": {}, "co": {}}
    if not is_git_repo(root):
        return empty
    head_sha, _ = git_head(root)
    if not head_sha:
        return empty

    cp = _evo_cache_path(root)
    if use_cache and cp.is_file():
        try:
            blob = json.loads(cp.read_text(encoding="utf-8"))
            if (
                blob.get("formatVersion") == EVO_CACHE_FORMAT_VERSION
                and blob.get("headSha") == head_sha
                and blob.get("maxCommits") == max_commits
                and blob.get("maxCommitFiles") == max_commit_files
            ):
                return {
                    "available": bool(blob.get("available", False)),
                    "headSha": head_sha,
                    "commitsParsed": int(blob.get("commitsParsed", 0)),
                    "counts": blob.get("counts") or {},
                    "co": blob.get("co") or {},
                    "cacheHit": True,
                }
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass

    proc = _git(
        root, "log", "--no-merges", "--no-renames", "--name-only",
        "--format=@@%H", f"-n{max_commits}",
    )
    if proc.returncode != 0 or not proc.stdout:
        return empty

    commits_parsed = 0
    n_file: collections.Counter[str] = collections.Counter()
    co_raw: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)

    cur_sha = ""
    cur_files: set[str] = set()

    def _flush(fset: set[str]) -> None:
        nonlocal commits_parsed
        if not fset:
            return
        commits_parsed += 1
        # Filter tangled/sweeping commits (>max_commit_files) per Herzig & Zeller (MSR 2013)
        if 1 <= len(fset) <= max_commit_files:
            ordered = sorted(fset)
            for x in ordered:
                n_file[x] += 1
            if len(ordered) >= 2:
                for x in ordered:
                    cx = co_raw[x]
                    for y in ordered:
                        if y != x:
                            cx[y] += 1

    for ln in proc.stdout.splitlines():
        if ln.startswith("@@"):
            if cur_sha:
                _flush(cur_files)
            cur_sha = ln[2:].strip()
            cur_files = set()
        else:
            rel = ln.strip()
            if rel and _is_evo_candidate(rel):
                cur_files.add(rel)
    if cur_sha:
        _flush(cur_files)

    # Shallow clones (`git clone --depth 1`) do not have meaningful evolutionary history
    available = commits_parsed >= 5 and bool(co_raw)
    compact_co: dict[str, list[list[Any]]] = {}
    if available:
        for src, ctr in co_raw.items():
            ns = max(1, n_file[src])
            top_items = sorted(ctr.items(), key=lambda kv: (-(kv[1] / (ns + 1.0)), -kv[1], kv[0]))[:top_partners_per_file]
            compact_co[src] = [[dst, cnt] for dst, cnt in top_items]

    counts_dict = dict(n_file) if available else {}
    if use_cache:
        payload = {
            "formatVersion": EVO_CACHE_FORMAT_VERSION,
            "headSha": head_sha,
            "maxCommits": max_commits,
            "maxCommitFiles": max_commit_files,
            "available": available,
            "commitsParsed": commits_parsed,
            "counts": counts_dict,
            "co": compact_co,
        }
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        except OSError:
            pass

    return {
        "available": available,
        "headSha": head_sha,
        "commitsParsed": commits_parsed,
        "counts": counts_dict,
        "co": compact_co,
        "cacheHit": False,
    }


def rank_evo_partners(
    evo_idx: dict[str, Any] | None,
    seed_files: list[str],
    existing_only_root: Path | None = None,
) -> list[tuple[str, float, int, int]]:
    """Return `[(partner_file, smoothed_confidence, co_commits, seed_commits), ...]` for `seed_files`."""
    if not evo_idx or not evo_idx.get("available") or not seed_files:
        return []
    co_map = evo_idx.get("co") or {}
    counts = evo_idx.get("counts") or {}
    seed_set = set(seed_files)

    best: dict[str, tuple[float, int, int]] = {}
    for sf in seed_files:
        ns = int(counts.get(sf) or 0)
        if ns <= 0:
            continue
        for entry in co_map.get(sf, ()):
            partner, cnt = str(entry[0]), int(entry[1])
            if partner in seed_set:
                continue
            if existing_only_root is not None and not (existing_only_root / partner).is_file():
                continue
            conf = cnt / (ns + 1.0)
            prev = best.get(partner)
            if prev is None or (conf, cnt) > (prev[0], prev[1]):
                best[partner] = (conf, cnt, ns)

    ranked = sorted(best.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
    return [(f, round(meta[0], 4), meta[1], meta[2]) for f, meta in ranked]


def build_online_evo_rankings(
    root: Path,
    test_commit_shas: set[str],
    prod_set: set[str],
    max_commit_files: int = 30,
) -> dict[tuple[str, str], list[tuple[str, float, int, int]]]:
    """Strictly leak-free chronological evolutionary replay: each test commit only sees strictly older commits."""
    if not is_git_repo(root) or not test_commit_shas:
        return {}
    proc = _git(root, "log", "--no-merges", "--no-renames", "--name-only", "--format=@@%H", "--reverse")
    if proc.returncode != 0 or not proc.stdout:
        return {}

    hist: list[tuple[str, list[str]]] = []
    cur_sha = ""
    cur_files: list[str] = []
    for ln in proc.stdout.splitlines():
        if ln.startswith("@@"):
            if cur_sha:
                hist.append((cur_sha, cur_files))
            cur_sha = ln[2:].strip()
            cur_files = []
        else:
            rel = ln.strip()
            if rel and _is_evo_candidate(rel):
                cur_files.append(rel)
    if cur_sha:
        hist.append((cur_sha, cur_files))

    n_file: collections.Counter[str] = collections.Counter()
    co: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    evo_rank: dict[tuple[str, str], list[tuple[str, float, int, int]]] = {}

    for sha, files in hist:
        uf = sorted(set(files))
        if sha in test_commit_shas:
            for s in uf:
                if s in prod_set:
                    c = co.get(s)
                    if c and n_file[s] > 0:
                        ns = n_file[s]
                        ranked = sorted(c.items(), key=lambda kv: (-(kv[1] / (ns + 1.0)), -kv[1], kv[0]))
                        evo_rank[(sha, s)] = [
                            (dst, round(cnt / (ns + 1.0), 4), cnt, ns)
                            for dst, cnt in ranked
                            if dst in prod_set and dst != s
                        ]
                    else:
                        evo_rank[(sha, s)] = []
        if 1 <= len(uf) <= max_commit_files:
            for x in uf:
                n_file[x] += 1
            if len(uf) >= 2:
                for x in uf:
                    cx = co[x]
                    for y in uf:
                        if y != x:
                            cx[y] += 1

    return evo_rank
