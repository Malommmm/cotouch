"""Git diff delta collection, comment-preserving normalization, and workspace diff helpers."""
from __future__ import annotations

import collections
import re
import subprocess
from pathlib import Path
from typing import Any

from .common import is_git_repo, read_text
from .contracts_common import strip_comments_preserve_strings
from .profile import siblings
from .scan import is_production_source

_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


_DIFF_HUNK_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


_SQL_ALTER_ADD_COL_RE = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?[`\"']?([A-Za-z_][A-Za-z0-9_]*)[`\"']?\s+"
    r"ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?([A-Za-z_][A-Za-z0-9_]*)[`\"']?\s+[A-Za-z]",
    re.I,
)


_SQL_CREATE_TABLE_HDR_RE = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?([A-Za-z_][A-Za-z0-9_]*)[`\"']?\s*\(",
    re.I,
)


_SQL_COL_DEF_LINE_RE = re.compile(
    r"^\s*[`\"']?([a-zA-Z_][a-zA-Z0-9_]*)[`\"']?\s+"
    r"(?:BIGINT|INT|INTEGER|SMALLINT|TINYINT|VARCHAR|CHAR|TEXT|LONGTEXT|DECIMAL|NUMERIC|DOUBLE|FLOAT|BOOLEAN|BOOL|"
    r"DATETIME|TIMESTAMP|DATE|TIME|JSON|JSONB|UUID|BYTEA|BLOB|SERIAL|BIGSERIAL)\b",
    re.I,
)


_SQL_CONSTRAINT_KEYWORDS = {
    "primary", "foreign", "unique", "key", "index", "constraint", "check", "create", "alter", "drop",
}


_COTOUCH_ACK_RE = re.compile(r"\bcotouch-(?:ack|ignore)\s*:\s*([^\n\r*]+)", re.I)


_LOG_STMT_RE = re.compile(
    r"^(?:(?:this\.)?(?:log|logger|LOG|LOGGER|_log|_logger)\s*\.\s*(?:trace|debug|info|warn|warning|error|fatal|isDebugEnabled|isInfoEnabled|isWarnEnabled)\s*\("
    r"|System\s*\.\s*(?:out|err)\s*\.\s*print(?:ln|f)?\s*\("
    r"|console\s*\.\s*(?:log|debug|info|warn|error|trace)\s*\("
    r"|(?:logging|logger|log)\s*\.\s*(?:debug|info|warning|warn|error|critical|exception)\s*\("
    r"|fmt\s*\.\s*Print(?:ln|f)?\s*\()"
)


_BRACE_SCAFFOLD_RE = re.compile(r"^[\s{}();]*$|^\}?\s*else\s*\{?$|^\{\s*$")


def _is_comment_or_blank(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    return s.startswith(("//", "/*", "*", "*/", "#", "--", "<!--", "import ", "package "))


def _strip_line_comments_by_ext(rel: str, line: str) -> str:
    low = rel.lower()
    s = line.strip()
    if not s:
        return ""
    if low.endswith((".xml", ".html")):
        return re.sub(r"<!--.*?-->", "", line).strip()
    if low.endswith(".sql"):
        if s.startswith("--") or s.startswith("/*") or s.startswith("*"):
            return ""
        in_q: str | None = None
        out_chars: list[str] = []
        i = 0
        while i < len(line):
            ch = line[i]
            if in_q:
                out_chars.append(ch)
                if ch == in_q:
                    in_q = None
                i += 1
            elif ch in ("'", '"', "`"):
                in_q = ch
                out_chars.append(ch)
                i += 1
            elif ch == "-" and i + 1 < len(line) and line[i + 1] == "-":
                break
            else:
                out_chars.append(ch)
                i += 1
        return strip_comments_preserve_strings("".join(out_chars)).strip()
    if low.endswith(".py"):
        if s.startswith("#"):
            return ""
        in_q = None
        out_chars = []
        i = 0
        while i < len(line):
            ch = line[i]
            if in_q:
                out_chars.append(ch)
                if ch == "\\" and i + 1 < len(line):
                    out_chars.append(line[i + 1])
                    i += 2
                    continue
                if ch == in_q:
                    in_q = None
                i += 1
            elif ch in ("'", '"'):
                in_q = ch
                out_chars.append(ch)
                i += 1
            elif ch == "#":
                break
            else:
                out_chars.append(ch)
                i += 1
        return "".join(out_chars).strip()
    if s.startswith(("/*", "*", "*/", "//", "<!--")):
        return ""
    return strip_comments_preserve_strings(line).strip()


def _normalize_code_for_cancel(rel: str, line: str) -> str:
    cleaned = _strip_line_comments_by_ext(rel, line)
    if not cleaned:
        return ""
    return " ".join(cleaned.split())


def _annotate_effective_delta(rel: str, entry: dict[str, Any]) -> None:
    """Cancel out removed/added line pairs that are identical after comment stripping & whitespace normalization,
    and parse inline `cotouch-ack: <TargetOrRule>` acknowledgements from raw added lines.
    """
    acks: set[str] = set()
    for raw_ln in entry.get("added", ()):
        for m in _COTOUCH_ACK_RE.finditer(raw_ln):
            for tok in re.split(r"[,;\s]+", m.group(1).strip()):
                t = tok.strip().strip("`'\"").lower()
                if t:
                    acks.add(t)
    entry["ackTokens"] = sorted(acks)

    rem_pairs = [(ln, _normalize_code_for_cancel(rel, ln)) for ln in entry.get("removed", ())]
    add_pairs = [(ln, _normalize_code_for_cancel(rel, ln)) for ln in entry.get("added", ())]

    rem_counts = collections.Counter(norm for _, norm in rem_pairs if norm)
    add_counts = collections.Counter(norm for _, norm in add_pairs if norm)
    shared = rem_counts & add_counts

    rem_cancel = dict(shared)
    eff_rem: list[str] = []
    for raw_ln, norm in rem_pairs:
        if not norm:
            continue
        if rem_cancel.get(norm, 0) > 0:
            rem_cancel[norm] -= 1
            continue
        eff_rem.append(raw_ln)

    add_cancel = dict(shared)
    eff_add: list[str] = []
    for raw_ln, norm in add_pairs:
        if not norm:
            continue
        if add_cancel.get(norm, 0) > 0:
            add_cancel[norm] -= 1
            continue
        eff_add.append(raw_ln)

    entry["effectiveRemoved"] = eff_rem
    entry["effectiveAdded"] = eff_add


def _is_log_only_delta(rel: str, delta: dict[str, Any]) -> bool:
    """Return True when every effective code change in `delta` is purely logging (plus optional `{` / `} else {` braces)."""
    eff_lines = [
        _normalize_code_for_cancel(rel, ln)
        for ln in (delta.get("effectiveAdded", ()) + delta.get("effectiveRemoved", ()))
    ]
    non_empty = [ln for ln in eff_lines if ln and not _is_comment_or_blank(ln)]
    if not non_empty:
        return True
    has_log = False
    for ln in non_empty:
        if _BRACE_SCAFFOLD_RE.match(ln):
            continue
        if _LOG_STMT_RE.match(ln):
            has_log = True
            continue
        return False
    return has_log


def collect_diff_deltas(root: Path, base_ref: str = "", staged_only: bool = False) -> dict[str, dict[str, Any]]:
    """Parse git unified diff (+ untracked production files when unstaged) into per-file line deltas."""
    if not is_git_repo(root):
        return {}

    diff_cmd = [
        "git", "-c", "core.quotepath=false", "-C", str(root),
        "diff", "-U0", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/",
    ]
    if staged_only:
        diff_cmd.append("--cached")
    elif base_ref:
        diff_cmd.append(base_ref)
    else:
        has_head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).returncode == 0
        if has_head:
            diff_cmd.append("HEAD")

    proc = subprocess.run(diff_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    raw_diff = proc.stdout if proc.returncode == 0 else ""

    # If unborn repo and not staged_only, also union staged diff
    if not staged_only and not base_ref and "HEAD" not in diff_cmd:
        p_cached = subprocess.run(
            [
                "git", "-c", "core.quotepath=false", "-C", str(root),
                "diff", "-U0", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "--cached",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if p_cached.returncode == 0 and p_cached.stdout:
            raw_diff = raw_diff + "\n" + p_cached.stdout

    deltas: dict[str, dict[str, Any]] = {}
    cur_file = ""
    for raw_ln in raw_diff.splitlines():
        m = _DIFF_FILE_RE.match(raw_ln)
        if m:
            cur_file = m.group(2).strip().replace("\\", "/")
            deltas.setdefault(cur_file, {
                "file": cur_file,
                "added": [],
                "removed": [],
                "hunkRanges": [],
                "isNew": False,
                "isDeleted": False,
            })
            continue
        if not cur_file:
            continue
        entry = deltas[cur_file]
        hm = _DIFF_HUNK_RE.match(raw_ln)
        if hm:
            ns = int(hm.group(3))
            nc = int(hm.group(4)) if hm.group(4) is not None else 1
            entry["hunkRanges"].append((ns, max(ns, ns + nc - 1)))
        elif raw_ln.startswith("new file mode"):
            entry["isNew"] = True
        elif raw_ln.startswith("deleted file mode"):
            entry["isDeleted"] = True
        elif raw_ln.startswith("+") and not raw_ln.startswith("+++"):
            entry["added"].append(raw_ln[1:])
        elif raw_ln.startswith("-") and not raw_ln.startswith("---"):
            entry["removed"].append(raw_ln[1:])

    if not staged_only and not base_ref:
        untracked = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(root), "ls-files", "--others", "--exclude-standard"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if untracked.returncode == 0:
            for u_rel in untracked.stdout.splitlines():
                rel = u_rel.strip().replace("\\", "/")
                if not rel or rel in deltas or not is_production_source(rel):
                    continue
                fp = root / rel
                if fp.is_file() and fp.suffix.lower() in (
                    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql", ".prisma", ".proto"
                ):
                    deltas[rel] = {
                        "file": rel,
                        "added": read_text(fp).splitlines(),
                        "removed": [],
                        "hunkRanges": [],
                        "isNew": True,
                        "isDeleted": False,
                    }
    for rel, entry in deltas.items():
        _annotate_effective_delta(rel, entry)
    return deltas


def _load_old_new_file_texts(
    root: Path,
    sib_map: dict[str, dict[str, Any]],
    rel: str,
    delta: dict[str, Any],
    base_ref: str = "",
    staged_only: bool = False,
) -> tuple[str, str]:
    """Load `(old_text_at_base_ref, current_or_staged_text)` for a primary or sibling Git file."""
    repo_dir = root
    raw_rel = rel
    if ":" in rel and not Path(rel).drive:
        al, sub = rel.split(":", 1)
        scfg = sib_map.get(al)
        if not scfg or not scfg.get("available"):
            return "", ""
        repo_dir = scfg["abs"]
        raw_sib = delta.get("rawSiblingRel") or ""
        raw_rel = raw_sib.split(":", 1)[1] if ":" in raw_sib else sub
    if not (repo_dir / ".git").exists():
        return "", ""
    ref_base = (base_ref.split("..", 1)[0] if ".." in base_ref else base_ref) or "HEAD"
    try:
        cp_old = subprocess.run(
            ["git", "-C", str(repo_dir), "show", f"{ref_base}:{raw_rel}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
        )
    except (OSError, subprocess.SubprocessError):
        cp_old = None
    if not cp_old or cp_old.returncode != 0 or not cp_old.stdout:
        return "", ""
    old_txt = cp_old.stdout
    if delta.get("isDeleted"):
        return old_txt, ""
    if staged_only:
        try:
            cp_new = subprocess.run(
                ["git", "-C", str(repo_dir), "show", f":{raw_rel}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
            )
            new_txt = cp_new.stdout if (cp_new and cp_new.returncode == 0) else ""
        except (OSError, subprocess.SubprocessError):
            new_txt = ""
    else:
        cur_fp = repo_dir / raw_rel
        new_txt = read_text(cur_fp) if cur_fp.is_file() else ""
    return old_txt, new_txt


def _resolve_workspace_file(root: Path, sib_map: dict[str, dict[str, Any]], file_key: str) -> Path:
    if ":" in file_key and not Path(file_key).drive:
        alias, sub_rel = file_key.split(":", 1)
        scfg = sib_map.get(alias)
        if scfg and scfg.get("available"):
            src_root = scfg["abs"] / scfg["srcBase"] if scfg.get("srcBase") else scfg["abs"]
            cand = src_root / sub_rel
            if cand.is_file():
                return cand
            return scfg["abs"] / sub_rel
    return root / file_key


def collect_workspace_diff_deltas(
    root: Path,
    prof: dict[str, Any],
    base_ref: str = "",
    staged_only: bool = False,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Collect unified git diff deltas across primary repo AND writable sibling frontend/backend Git repos."""
    deltas = collect_diff_deltas(root, base_ref=base_ref, staged_only=staged_only)
    sib_map = siblings(root, prof)
    for alias, s in sorted(sib_map.items()):
        if not s.get("available") or s.get("readOnly"):
            continue
        sib_abs = s["abs"]
        if not is_git_repo(sib_abs):
            continue
        sib_base = ""
        if base_ref:
            # Only diff sibling against base_ref if that ref exists in the sibling repo (e.g. branch name), never on single-repo SHA replay
            if re.fullmatch(r"[0-9a-fA-F]{7,40}(?:~\d+|\^\d*)?", base_ref) or base_ref.startswith("HEAD"):
                continue
            chk = subprocess.run(
                ["git", "-C", str(sib_abs), "rev-parse", "--verify", base_ref],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            if chk.returncode != 0:
                continue
            sib_base = base_ref
        s_deltas = collect_diff_deltas(sib_abs, base_ref=sib_base, staged_only=staged_only)
        src_base = (s.get("srcBase") or "").strip("/")
        prefix_strip = (src_base + "/") if src_base else ""
        for s_rel, s_entry in s_deltas.items():
            norm_s = s_rel[len(prefix_strip):] if (prefix_strip and s_rel.startswith(prefix_strip)) else s_rel
            qual_key = f"{alias}:{norm_s}"
            copied = dict(s_entry)
            copied["file"] = qual_key
            copied["rawSiblingRel"] = f"{alias}:{s_rel}"
            deltas[qual_key] = copied
    return deltas, sib_map


def _extract_added_sql_columns(root: Path, rel: str, delta: dict[str, Any]) -> dict[str, list[str]]:
    """Return {table_lower: [added_col_lower, ...]} from effective added lines in a .sql migration."""
    out: dict[str, list[str]] = collections.defaultdict(list)
    eff_added = delta.get("effectiveAdded") if "effectiveAdded" in delta else (delta.get("added") or ())
    if not eff_added:
        return {}
    added_joined = "\n".join(_strip_line_comments_by_ext(rel, ln) for ln in eff_added)
    for tbl, col in _SQL_ALTER_ADD_COL_RE.findall(added_joined):
        tl, cl = tbl.lower(), col.lower()
        if cl not in _SQL_CONSTRAINT_KEYWORDS and cl not in out[tl]:
            out[tl].append(cl)

    # Also detect CREATE TABLE columns when a migration adds a CREATE TABLE or adds lines inside one
    fp = root / rel
    if not fp.is_file():
        return dict(out)
    full_txt = "\n".join(_strip_line_comments_by_ext(rel, ln) for ln in read_text(fp).splitlines())
    added_set = {_strip_line_comments_by_ext(rel, ln).rstrip(",") for ln in eff_added if _strip_line_comments_by_ext(rel, ln)}
    for m in _SQL_CREATE_TABLE_HDR_RE.finditer(full_txt):
        tbl = m.group(1).lower()
        depth = 1
        i = m.end()
        n = len(full_txt)
        while i < n and depth > 0:
            if full_txt[i] == "(":
                depth += 1
            elif full_txt[i] == ")":
                depth -= 1
            i += 1
        body = full_txt[m.end():max(m.end(), i - 1)]
        # Only report CREATE TABLE columns as unsynced if an Entity for `tbl` already exists (checked by caller)
        for bln in body.splitlines():
            s_ln = bln.strip().rstrip(",")
            if not delta.get("isNew") and s_ln not in added_set:
                continue
            cm = _SQL_COL_DEF_LINE_RE.match(s_ln)
            if cm:
                cl = cm.group(1).lower()
                if cl not in _SQL_CONSTRAINT_KEYWORDS and cl not in out[tbl]:
                    out[tbl].append(cl)
    return dict(out)


def _touched_methods_for_entity(emeta: dict[str, Any], delta: dict[str, Any]) -> list[str]:
    if delta.get("isNew") or delta.get("isDeleted"):
        return []
    spans = emeta.get("methodSpans") or ()
    hranges = delta.get("hunkRanges") or ()
    if not spans or not hranges:
        return []
    out: list[str] = []
    for ms in spans:
        sl, el = int(ms["startLine"]), int(ms["endLine"])
        if any(sl <= he and el >= hs for hs, he in hranges):
            if ms["name"] not in out:
                out.append(ms["name"])
    return out


def _pretty_ent(ent: str) -> str:
    for pfx in ("be:class:", "be:py:", "be:ts:", "be:go:", "be:xml:"):
        if ent.startswith(pfx):
            tail = ent[len(pfx):]
            return Path(tail).name if "/" in tail else tail
    return ent

