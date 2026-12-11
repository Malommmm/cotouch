"""Zero-dependency Git evolutionary coupling miner (ROSE / TARMAQ confidence) and Reciprocal Rank Fusion (RRF)."""
from __future__ import annotations

import collections
import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .common import _git, git_head, is_git_repo
from .scan import is_production_source

EVO_CACHE_FORMAT_VERSION = 4
_HUNK_HDR_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(?:\s*(.*))?$")
_FUNC_IN_HDR_RE = re.compile(
    r"(?:\bdef\s+|\bfunction\s+|\bfunc\s+)([A-Za-z_]\w*)"
    r"|([A-Za-z_]\w*)\s*\("
    r"|(?:const|let|var)\s+([A-Za-z_]\w*)\s*="
)
_CODE_LIKE_EXTS = {
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue",
    ".xml", ".sql", ".prisma",
}
_EVO_CONFIG_AND_SCRIPT_EXTS = {
    ".json", ".yml", ".yaml", ".properties", ".toml", ".sh", ".bash", ".mjs", ".cjs",
}
_EVO_NOISE_BASENAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "composer.lock",
    "cargo.lock", "poetry.lock", "uv.lock", "package.json", "tsconfig.json",
    "jsconfig.json", "pom.xml", "build.gradle", "build.gradle.kts",
    "settings.gradle", "settings.gradle.kts", "go.mod", "go.sum",
    "pyproject.toml", "cargo.toml", "docker-compose.yml", "docker-compose.yaml",
    ".eslintrc.json", ".prettierrc.json", "prettierrc.json",
}
_EVO_EXCLUDED_DIRS = (
    "tests/", "test/", "examples/", "example/", "fixtures/", "fixture/",
    "samples/", "sample/", "benchmarks/", "benchmark/", "docs/",
    "locales/", "i18n/", ".vscode/", ".idea/", ".claude/", ".cotouch/",
    "node_modules/", "dist/", "build/", "target/", ".git/", ".github/",
)


def _evo_cache_path(root: Path) -> Path:
    git_dir = root / ".git"
    if git_dir.is_dir():
        return git_dir / "cotouch-evo-cache.json"
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-evo-{key}.json"


def _evo_method_cache_path(root: Path) -> Path:
    git_dir = root / ".git"
    if git_dir.is_dir():
        return git_dir / "cotouch-evo-methods.json"
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-evo-m-{key}.json"


def _is_evo_candidate(rel: str) -> bool:
    norm = rel.replace("\\", "/")
    low = norm.lower()
    base = low.rsplit("/", 1)[-1]
    if "." not in base:
        return False
    if base in _EVO_NOISE_BASENAMES or base.startswith(("tsconfig.", "vite.config.", "eslint.config.", "jest.config.", "vitest.config.")):
        return False
    if low.startswith(_EVO_EXCLUDED_DIRS) or any(
        seg in f"/{low}" for seg in ("/test/", "/tests/", "/__tests__/", "/__snapshots__/", "/node_modules/", "/dist/", "/target/", "/locales/", "/i18n/")
    ):
        return False
    ext = "." + base.rsplit(".", 1)[-1]
    if ext in _CODE_LIKE_EXTS:
        # Allow both production sources and non-test companion automation/reconciliation scripts under `scripts/`
        if is_production_source(norm):
            return True
        if low.startswith(("scripts/", "script/")) and not base.startswith("test_") and not base.endswith(("_test.py", ".test.ts", ".spec.ts", ".test.js", ".spec.js")):
            return True
        return False
    if ext in _EVO_CONFIG_AND_SCRIPT_EXTS:
        # Allow business config/dictionary files (e.g. `src/main/resources/dict/biz_status.json`) and shell/reconcile scripts
        return True
    return False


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
    empty = {
        "available": False, "headSha": None, "commitsParsed": 0,
        "counts": {}, "co": {}, "fileList": [], "commits": {},
    }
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
                    "fileList": blob.get("fileList") or [],
                    "commits": blob.get("commits") or {},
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
    filtered_commits: list[tuple[str, list[str]]] = []

    cur_sha = ""
    cur_files: set[str] = set()

    def _flush(sha_s: str, fset: set[str]) -> None:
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
                filtered_commits.append((sha_s[:12], ordered))
                for x in ordered:
                    cx = co_raw[x]
                    for y in ordered:
                        if y != x:
                            cx[y] += 1

    for ln in proc.stdout.splitlines():
        if ln.startswith("@@"):
            if cur_sha:
                _flush(cur_sha, cur_files)
            cur_sha = ln[2:].strip()
            cur_files = set()
        else:
            rel = ln.strip()
            if rel and _is_evo_candidate(rel):
                cur_files.add(rel)
    if cur_sha:
        _flush(cur_sha, cur_files)

    # Shallow clones (`git clone --depth 1`) do not have meaningful evolutionary history
    available = commits_parsed >= 5 and bool(co_raw)
    compact_co: dict[str, list[list[Any]]] = {}
    file_list: list[str] = []
    compact_commits: dict[str, list[int]] = {}
    if available:
        for src, ctr in co_raw.items():
            ns = max(1, n_file[src])
            top_items = sorted(ctr.items(), key=lambda kv: (-(kv[1] / (ns + 1.0)), -kv[1], kv[0]))[:top_partners_per_file]
            compact_co[src] = [[dst, cnt] for dst, cnt in top_items]
        file_list = sorted(n_file.keys())
        f_to_idx = {f: idx for idx, f in enumerate(file_list)}
        for sha12, flst in filtered_commits:
            compact_commits[sha12] = [f_to_idx[f] for f in flst if f in f_to_idx]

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
            "fileList": file_list,
            "commits": compact_commits,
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
        "fileList": file_list,
        "commits": compact_commits,
        "cacheHit": False,
    }


def _load_file_method_hunks(
    root: Path,
    head_sha: str,
    seed_file: str,
    max_file_commits: int = 200,
) -> list[dict[str, Any]]:
    """Mine per-commit hunk headers & line ranges for a single `seed_file` (~15–40ms cold, <1ms cached)."""
    mcp = _evo_method_cache_path(root)
    cache_blob: dict[str, Any] = {}
    if mcp.is_file():
        try:
            raw = json.loads(mcp.read_text(encoding="utf-8"))
            if raw.get("formatVersion") == EVO_CACHE_FORMAT_VERSION and raw.get("headSha") == head_sha:
                cache_blob = raw.get("files") or {}
                if seed_file in cache_blob:
                    return cache_blob[seed_file]
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            cache_blob = {}

    proc = _git(
        root, "log", "--no-merges", "--no-renames", "-p", "-U0",
        f"-n{max_file_commits}", "--format=@@COMMIT@@%H", "--", seed_file,
    )
    entries: list[dict[str, Any]] = []
    if proc.returncode == 0 and proc.stdout:
        cur_sha12 = ""
        cur_syms: set[str] = set()
        cur_ranges: list[list[int]] = []

        def _flush_c() -> None:
            if cur_sha12 and (cur_syms or cur_ranges):
                entries.append({
                    "sha": cur_sha12,
                    "syms": sorted(cur_syms),
                    "ranges": cur_ranges[:24],
                })

        for ln in proc.stdout.splitlines():
            if ln.startswith("@@COMMIT@@"):
                _flush_c()
                cur_sha12 = ln[10:].strip()[:12]
                cur_syms = set()
                cur_ranges = []
            elif ln.startswith("@@ "):
                hm = _HUNK_HDR_RE.match(ln)
                if hm:
                    ns = int(hm.group(3))
                    nc = int(hm.group(4)) if hm.group(4) is not None else 1
                    cur_ranges.append([ns, max(ns, ns + nc - 1)])
                    ctx = (hm.group(5) or "").strip()
                    if ctx:
                        for fm in _FUNC_IN_HDR_RE.finditer(ctx):
                            fn_tok = fm.group(1) or fm.group(2) or fm.group(3) or ""
                            if fn_tok and fn_tok not in ("if", "for", "while", "switch", "catch"):
                                cur_syms.add(fn_tok)
            elif (ln.startswith("+") and not ln.startswith("+++")) or (ln.startswith("-") and not ln.startswith("---")):
                body_ln = ln[1:].strip()
                if "(" in body_ln and any(
                    k in body_ln for k in ("def ", "function ", "func ", "public ", "private ", "protected ", "async ")
                ):
                    for fm in _FUNC_IN_HDR_RE.finditer(body_ln):
                        fn_tok = fm.group(1) or fm.group(2) or fm.group(3) or ""
                        if fn_tok and fn_tok not in ("if", "for", "while", "switch", "catch", "return", "new"):
                            cur_syms.add(fn_tok)
        _flush_c()

    cache_blob[seed_file] = entries
    try:
        mcp.parent.mkdir(parents=True, exist_ok=True)
        mcp.write_text(
            json.dumps({"formatVersion": EVO_CACHE_FORMAT_VERSION, "headSha": head_sha, "files": cache_blob}, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    except OSError:
        pass
    return entries


def rank_method_evo_partners(
    root: Path,
    evo_idx: dict[str, Any],
    seed_file: str,
    method_name: str,
    method_span: tuple[int, int] | None = None,
    existing_only_root: Path | None = None,
) -> list[tuple[str, float, int, int]]:
    """Return method-scoped co-change partners `[(partner, conf, co_commits, method_commits)]` for `seed_file#method_name`."""
    if not evo_idx or not evo_idx.get("available") or not method_name:
        return []
    head_sha = evo_idx.get("headSha") or ""
    commits_map: dict[str, list[int]] = evo_idx.get("commits") or {}
    file_list: list[str] = evo_idx.get("fileList") or []
    if not head_sha or not commits_map or not file_list:
        return []

    short_meth = method_name.rsplit(".", 1)[-1]
    hunks = _load_file_method_hunks(root, head_sha, seed_file)
    if not hunks:
        return []

    n_meth = 0
    co_ctr: collections.Counter[str] = collections.Counter()
    for idx_commit, h_entry in enumerate(hunks):
        sha12 = h_entry["sha"]
        matched = short_meth in (h_entry.get("syms") or ())
        # For the 12 most recent commits on this file, line spans remain closely aligned even when xdiff header showed class line
        if not matched and method_span is not None and idx_commit < 12:
            ms, me = method_span
            for rs, re_ln in (h_entry.get("ranges") or ()):
                if rs <= me and re_ln >= ms:
                    matched = True
                    break
        if not matched:
            continue
        f_indices = commits_map.get(sha12)
        if f_indices is None:
            # Single-file commit on this method still increments denominator `n_meth`
            n_meth += 1
            continue
        n_meth += 1
        for fi in f_indices:
            if 0 <= fi < len(file_list):
                pf = file_list[fi]
                if pf != seed_file:
                    co_ctr[pf] += 1

    if n_meth <= 0 or not co_ctr:
        return []

    out: list[tuple[str, float, int, int]] = []
    for pf, cnt in co_ctr.items():
        if existing_only_root is not None and not (existing_only_root / pf).is_file():
            continue
        conf = cnt / (n_meth + 1.0)
        out.append((pf, round(conf, 4), cnt, n_meth))
    out.sort(key=lambda item: (-item[1], -item[2], item[0]))
    return out


def rank_evo_partners(
    evo_idx: dict[str, Any] | None,
    seed_files: list[str],
    existing_only_root: Path | None = None,
    root: Path | None = None,
    seed_methods: dict[str, tuple[str, tuple[int, int] | None]] | None = None,
) -> list[tuple[str, float, int, int]]:
    """Return `[(partner_file, smoothed_confidence, co_commits, seed_commits), ...]` for `seed_files` (with optional method-hunk scoping)."""
    if not evo_idx or not evo_idx.get("available") or not seed_files:
        return []
    co_map = evo_idx.get("co") or {}
    counts = evo_idx.get("counts") or {}
    seed_set = set(seed_files)

    best: dict[str, tuple[float, int, int]] = {}
    for sf in seed_files:
        meth_spec = (seed_methods or {}).get(sf)
        used_method_hunks = False
        if meth_spec and root is not None and meth_spec[0]:
            m_partners = rank_method_evo_partners(
                root, evo_idx, sf, meth_spec[0], method_span=meth_spec[1], existing_only_root=existing_only_root,
            )
            if m_partners:
                used_method_hunks = True
                for partner, m_conf, m_cnt, m_ns in m_partners:
                    if partner in seed_set:
                        continue
                    # Prioritize method-scoped co-change confidence over file-wide noise
                    boosted_conf = min(0.99, m_conf * 1.35)
                    prev = best.get(partner)
                    if prev is None or (boosted_conf, m_cnt) > (prev[0], prev[1]):
                        best[partner] = (boosted_conf, m_cnt, m_ns)

        ns = int(counts.get(sf) or 0)
        if ns <= 0:
            continue
        fallback_scale = 0.35 if used_method_hunks else 1.0
        for entry in co_map.get(sf, ()):
            partner, cnt = str(entry[0]), int(entry[1])
            if partner in seed_set:
                continue
            if existing_only_root is not None and not (existing_only_root / partner).is_file():
                continue
            conf = (cnt / (ns + 1.0)) * fallback_scale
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


_WHY_COMMENT_SLASH_RE = re.compile(
    r"(?:^|\s)(?://|/\*|<!--)\s*(WHY|INVARIANT|DECISION|SAFETY|WARNING|HACK|BUGFIX|IMPORTANT|ADR-\d+)(?::|\s+-\s+)\s*(.{8,220})",
    re.I,
)
_WHY_COMMENT_LINE_RE = re.compile(
    r"^\s*(?:\*|#)\s*(WHY|INVARIANT|DECISION|SAFETY|WARNING|HACK|BUGFIX|IMPORTANT|ADR-\d+)(?::|\s+-\s+)\s*(.{8,220})",
    re.I,
)
_WHY_COMMIT_SIGNAL_RE = re.compile(
    r"\b(?:why|because|prevent|avoid|race|deadlock|lock|bypass|invariant|breaking|security|workaround|compat|revert|fix(?:ed|es)?|bug|regression|must|never|adr-\d+|#\d+)\b",
    re.I,
)


def mine_file_why_context(
    root: Path,
    files: list[str],
    max_items: int = 8,
    max_commits: int = 12,
) -> list[dict[str, Any]]:
    """Zero-doc historical rationale mining from inline `WHY:`/`INVARIANT:` comments, local ADR docs, and Git commit history."""
    clean_files = [
        f for f in dict.fromkeys(files)
        if f and not (":" in f and not Path(f).drive) and (root / f).is_file()
    ][:6]
    if not clean_files:
        return []

    items: list[dict[str, Any]] = []
    seen_sigs: set[str] = set()
    comment_cap = max(3, max_items // 2)

    # 1. Inline rationale comments (`// WHY:`, `# INVARIANT:`, `* SAFETY:`, `// ADR-001:`)
    comment_cnt = 0
    for rel in clean_files:
        if comment_cnt >= comment_cap:
            break
        fp = root / rel
        is_hash_lang = fp.suffix.lower() in (".py", ".yml", ".yaml", ".sh", ".toml", ".rb", ".r")
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for idx, ln in enumerate(lines[:1200], 1):
            m = _WHY_COMMENT_SLASH_RE.search(ln)
            if not m:
                m2 = _WHY_COMMENT_LINE_RE.match(ln)
                if m2 and (not ln.lstrip().startswith("#") or is_hash_lang):
                    m = m2
            if not m:
                continue
            tag = m.group(1).upper()
            body = re.sub(r"\s*(?:\*/|-->)\s*$", "", m.group(2)).strip()
            sig = f"c:{rel}:{body[:60].lower()}"
            if body and sig not in seen_sigs:
                seen_sigs.add(sig)
                items.append({
                    "source": "comment",
                    "tag": tag,
                    "file": rel,
                    "line": idx,
                    "summary": body[:180],
                })
                comment_cnt += 1
                if comment_cnt >= comment_cap or len(items) >= max_items:
                    break

    # 2. Local ADR / decision markdown files mentioning target symbol stem(s) (word-boundary matched)
    stems = sorted({Path(f).stem for f in clean_files if len(Path(f).stem) >= 4})
    if stems and len(items) < max_items:
        stem_res = [(st, re.compile(rf"\b{re.escape(st)}\b")) for st in stems]
        for adr_dir_rel in ("docs/adr", "docs/decisions", "adr"):
            adr_dir = root / adr_dir_rel
            if not adr_dir.is_dir():
                continue
            for md_fp in sorted(adr_dir.glob("*.md"))[:25]:
                try:
                    raw_md = md_fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                hit_stem = next((st for st, rx in stem_res if rx.search(raw_md)), "")
                if not hit_stem:
                    continue
                title = next((ln.lstrip("# ").strip() for ln in raw_md.splitlines() if ln.strip().startswith("#")), md_fp.stem)
                adr_rel = md_fp.relative_to(root).as_posix()
                sig = f"adr:{adr_rel}"
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    items.append({
                        "source": "adr",
                        "file": adr_rel,
                        "matchedSymbol": hit_stem,
                        "summary": title[:180],
                    })
                    if len(items) >= max_items:
                        return items

    # 3. Git commit rationale history touching these target files
    if (root / ".git").exists():
        try:
            cp = subprocess.run(
                [
                    "git", "-C", str(root), "log", f"-n{max_commits}", "--no-merges",
                    "--date=short", "--format=%h%x1f%ad%x1f%s%x1f%b%x1e", "--", *clean_files,
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
            )
        except (OSError, subprocess.SubprocessError):
            cp = None
        if cp and cp.returncode == 0 and cp.stdout:
            for rec in cp.stdout.split("\x1e"):
                rec = rec.strip()
                if not rec:
                    continue
                parts = rec.split("\x1f")
                if len(parts) < 3:
                    continue
                sha, dt, subj = parts[0].strip(), parts[1].strip(), parts[2].strip()
                body_lines = [
                    ln.strip() for ln in (parts[3] if len(parts) > 3 else "").splitlines()
                    if ln.strip() and not ln.strip().lower().startswith(("signed-off-by:", "co-authored-by:", "change-id:"))
                ]
                has_rationale = bool(body_lines) or bool(_WHY_COMMIT_SIGNAL_RE.search(subj))
                if not has_rationale:
                    continue
                sig = f"git:{sha}"
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    entry: dict[str, Any] = {
                        "source": "git_commit",
                        "sha": sha,
                        "date": dt,
                        "summary": subj[:160],
                    }
                    if body_lines:
                        entry["detail"] = body_lines[0][:180]
                    items.append(entry)
                    if len(items) >= max_items:
                        break

    return items[:max_items]
