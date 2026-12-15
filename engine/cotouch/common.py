"""Shared helpers: file walking, fingerprint spec v1, glob matching, frontmatter, git."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
from typing import Iterable

VALID_STATUSES = {
    "ACTIVE", "PENDING_DEPLOY", "CONTRACT_DRIFT", "PROVISIONAL_RULE",
    "BLOCKED_EXTERNAL", "DEFERRED", "LEGACY_COMPAT", "CANCELLED_SKIP",
}

BASE_ANCHOR_KINDS = [
    "be-java", "be-port", "be-gate", "be-py", "be-go", "be-ts", "be-api", "be-xml", "be-db",
    "be-bpmn", "be-docx", "fe-route", "fe-view", "fe-store", "fe-api", "fe-file",
    "web-route", "web-vue", "web-tsx", "web-api", "web-contract", "web-ts",
    "adm-route", "adm-vue", "adm-api", "tla-spec",
]

WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]")

# Directories never descended into while scanning source trees.
PRUNE_ALWAYS = {"node_modules", "target", "__pycache__", "venv", "unpackage", "uni_modules"}
# Build-output style names pruned only when no ancestor segment is `src`
# (so a Java package called `build` or `out` is still scanned).
PRUNE_OUTSIDE_SRC = {"dist", "build", "out", "vendor", "coverage", "nativeplugins"}

# Fingerprint spec v1 file filter (mirrored byte-for-byte by Java gates).
FP_PRUNE_DIRS = {"target", "node_modules", "__pycache__"}

DECODE_WARNINGS: list[str] = []


def anchor_regex(extra_kinds: Iterable[str] = ()) -> re.Pattern[str]:
    kinds = list(BASE_ANCHOR_KINDS) + [k for k in extra_kinds if k not in BASE_ANCHOR_KINDS]
    kinds.sort(key=len, reverse=True)
    return re.compile(r"`@(" + "|".join(re.escape(k) for k in kinds) + r"):([^`]+)`")


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        txt = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        DECODE_WARNINGS.append(path.as_posix())
        txt = raw.decode("utf-8", errors="replace")
    return txt.replace("\r\n", "\n")


def walk_source(base: Path) -> list[Path]:
    """Deterministic recursive listing for scanning (prunes hidden + build output dirs)."""
    out: list[Path] = []
    if not base.is_dir():
        return out
    for cur, dirs, files in os.walk(base):
        cur_p = Path(cur)
        in_src = "src" in cur_p.relative_to(base).parts or base.name == "src"
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and d not in PRUNE_ALWAYS and (in_src or d not in PRUNE_OUTSIDE_SRC)
        )
        for f in sorted(files):
            if f.startswith(".") or f.startswith("~$"):
                continue
            out.append(cur_p / f)
    return out


def fp_skip(rel_posix: str) -> bool:
    """Fingerprint spec v1 skip rule for a root-relative POSIX path."""
    parts = rel_posix.split("/")
    if parts[-1].startswith("~$"):
        return True
    for seg in parts:
        if seg.startswith("."):
            return True
    return any(seg in FP_PRUNE_DIRS for seg in parts[:-1])


def fp_walk(root: Path, base_rel: str) -> list[str]:
    base = root / base_rel
    out: list[str] = []
    if not base.is_dir():
        return out
    for cur, dirs, files in os.walk(base):
        dirs.sort()
        for f in files:
            rel = (Path(cur) / f).relative_to(root).as_posix()
            if not fp_skip(rel):
                out.append(rel)
    return out


def file_digest(path: Path) -> str:
    raw = path.read_bytes()
    if not path.name.lower().endswith(".docx"):
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def fingerprint(root: Path, rels: Iterable[str]) -> str:
    """Spec v1: sha256 over sorted `rel \\0 sha256(CRLF->LF bytes, except .docx) \\n` lines."""
    outer = hashlib.sha256()
    for rel in sorted(set(rels)):
        outer.update(f"{rel}\0{file_digest(root / rel)}\n".encode("utf-8"))
    return outer.hexdigest()


_GLOB_CACHE: dict[str, re.Pattern[str]] = {}


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    cached = _GLOB_CACHE.get(pattern)
    if cached is not None:
        return cached
    i, out = 0, ["^"]
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "{":
            close = pattern.find("}", i + 1)
            if close != -1 and "/" not in pattern[i + 1:close]:
                alts = [re.escape(x.strip()) for x in pattern[i + 1:close].split(",") if x.strip()]
                out.append("(?:" + "|".join(alts) + ")" if alts else r"\{\}")
                i = close + 1
            else:
                out.append(re.escape(pattern[i]))
                i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    rx = re.compile("".join(out))
    _GLOB_CACHE[pattern] = rx
    return rx


def glob_match(rel: str, patterns: Iterable[str]) -> bool:
    return any(glob_to_regex(p).match(rel) for p in patterns)


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    raw = raw.replace("\r\n", "\n")
    if not raw.startswith("---\n"):
        return {}, raw
    end = raw.find("\n---\n", 4)
    if end < 0:
        return {}, raw
    fm: dict[str, str] = {}
    cur: str | None = None
    for line in raw[4:end].splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")) and ":" in line:
            k, v = line.split(":", 1)
            cur = k.strip()
            fm[cur] = v.strip().strip("\"'")
        elif cur:
            fm[cur] = (fm[cur] + "\n" + line.strip()).strip()
    return fm, raw[end + 5:]


def strip_java_comments(src: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", " ", src)


# ----------------------------------------------------------------------------- git

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def is_git_repo(repo: Path) -> bool:
    return (repo / ".git").exists()


def git_head(repo: Path) -> tuple[str, str]:
    if not is_git_repo(repo):
        return "", ""
    sha = _git(repo, "rev-parse", "HEAD")
    br = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    return (sha.stdout.strip() if sha.returncode == 0 else "", br.stdout.strip() if br.returncode == 0 else "")


def git_changed(repo: Path, base: str, to_ref: str | None = None) -> list[str] | None:
    """Files changed between `base` and `to_ref` (or the working tree when to_ref is None).

    Returns None when the base commit is unreachable (rebase/squash/amend)."""
    if not base or not is_git_repo(repo):
        return None
    args = ["diff", "--name-only", base] + ([to_ref] if to_ref else [])
    proc = _git(repo, *args)
    if proc.returncode != 0:
        return None
    return sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.strip()})


def git_untracked(repo: Path) -> list[str]:
    if not is_git_repo(repo):
        return []
    proc = _git(repo, "ls-files", "--others", "--exclude-standard")
    return sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.strip()}) if proc.returncode == 0 else []


def git_porcelain(repo: Path) -> str:
    if not is_git_repo(repo):
        return ""
    proc = _git(repo, "status", "--porcelain")
    return proc.stdout if proc.returncode == 0 else ""


def err(code: str, target: str, detail: str = "") -> str:
    """Canonical error string `CODE [target]: detail` (suppressions match code + target)."""
    return f"{code} [{target}]" + (f": {detail}" if detail else "")


ERR_RE = re.compile(r"^([A-Z0-9_]+) \[(.*?)\]")
