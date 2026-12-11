"""`check-diff`: post-edit cross-layer omission detector on `git diff` (0 LLM tokens, works in Zero-Doc & Full modes).

Catches six deterministic classes of "fix one place, forget three" regressions right after an AI or developer edits code:
1. UNBOUND_MAPPER_XML_METHOD      — Java Mapper interface added an abstract method missing from its bound MyBatis `.xml`.
2. DDL_COLUMN_UNSYNCED            — SQL migration / Prisma / Drizzle added a table column missing from mapped Entity or explicit `<resultMap>`.
3. ENTITY_FIELD_UNSYNCED          — Entity added a persisted column field missing from explicit MyBatis `<resultMap>` or paired DTO/Converter.
4. ENUM_CONSUMER_UNTOUCHED        — Enum added/removed a state constant while coupled `@Scheduled` jobs or consumers were untouched.
5. BYPASS_WRITER_UNTOUCHED        — Table write/state logic changed while `@Scheduled` / MQ / listener / back-office bypass writers were untouched.
6. STORE_OR_API_CONTRACT_UNSYNCED — Pinia/Zustand store or backend HTTP endpoint/DTO changed while route-guard mutators or FE API callers were untouched.
"""
from __future__ import annotations

import collections
import re
import subprocess
from pathlib import Path
from typing import Any

from .channels import extract_permission_codes_from_text
from .common import is_git_repo, read_text
from .contracts import camel_to_snake, snake_to_camel, strip_comments_preserve_strings
from .profile import siblings
from .query import run_writers_query
from .scan import is_production_source

_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_DIFF_HUNK_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")
_HUNK_DIRECT_WRITE_RE = re.compile(
    r"\b(?:INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b"
    r"|\.\s*(?:insert|update|delete|save|remove|upsert|execute)[A-Za-z0-9_]*\s*\(",
    re.I,
)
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
_JAVA_INTERFACE_METHOD_RE = re.compile(
    r"^\s*(?!default\b|static\b|private\b)(?:public\s+|abstract\s+)*"
    r"[A-Za-z_][\w.<>, ?\[\]]*\s+([a-z][A-Za-z0-9_]*)\s*\("
)
_BASE_MAPPER_METHODS = {
    "insert", "deleteById", "deleteByMap", "delete", "deleteBatchIds", "updateById", "update",
    "selectById", "selectBatchIds", "selectByMap", "selectOne", "selectCount", "selectList",
    "selectMaps", "selectObjs", "selectPage", "selectMapsPage", "exists", "save", "saveAll",
    "findById", "findAll", "count", "insertOrUpdate", "selectVoById", "selectVoOne", "selectVoList", "selectVoPage",
}
_JAVA_FIELD_ADD_RE = re.compile(
    r"^\s*(?:private|protected|public)\s+(?!static\b)(?:final\s+|transient\s+)*"
    r"([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-zA-Z_]\w*)\s*(?:=[^;]+)?;"
)
_PY_COL_ADD_RE = re.compile(
    r"^\s*([a-z_][a-z0-9_]*)\s*(?::\s*Mapped\[[^\]]+\]|=\s*(?:Column|mapped_column|Field)\s*\()"
)
_JAVA_ENUM_CONST_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]{1,})\s*(?:\([^;{}]*\))?\s*[,;]")
_PY_ENUM_CONST_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]{1,})\s*=\s*[^=\n]+$")
_STATE_OR_LOCK_HUNK_RE = re.compile(
    r"\b(?:status|state|stage|phase|cancel\w*|close\w*|expire\w*|timeout\w*|lock\w*|version|"
    r"refund\w*|settle\w*|capture\w*|approve\w*|reject\w*|revoke\w*|freeze\w*)\b"
    r"|@Version\b|\bFOR\s+UPDATE\b",
    re.I,
)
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

    diff_cmd = ["git", "-C", str(root), "diff", "-U0", "--no-color", "--no-ext-diff"]
    if staged_only:
        diff_cmd.append("--cached")
    elif base_ref:
        diff_cmd.append(base_ref)
    else:
        has_head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True, text=True,
        ).returncode == 0
        if has_head:
            diff_cmd.append("HEAD")

    proc = subprocess.run(diff_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    raw_diff = proc.stdout if proc.returncode == 0 else ""

    # If unborn repo and not staged_only, also union staged diff
    if not staged_only and not base_ref and "HEAD" not in diff_cmd:
        p_cached = subprocess.run(
            ["git", "-C", str(root), "diff", "-U0", "--no-color", "--cached"],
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
            ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if untracked.returncode == 0:
            for u_rel in untracked.stdout.splitlines():
                rel = u_rel.strip().replace("\\", "/")
                if not rel or rel in deltas or not is_production_source(rel):
                    continue
                fp = root / rel
                if fp.is_file() and fp.suffix.lower() in (
                    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql", ".prisma"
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
                capture_output=True, text=True,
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


def run_check_diff(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    cg: dict[str, Any],
    base_ref: str = "",
    staged_only: bool = False,
) -> dict[str, Any]:
    deltas, sib_map = collect_workspace_diff_deltas(root, prof, base_ref=base_ref, staged_only=staged_only)
    changed_files = sorted(deltas.keys())
    changed_set = set(changed_files)
    for d_val in deltas.values():
        if d_val.get("rawSiblingRel"):
            changed_set.add(d_val["rawSiblingRel"])
    nodes = cg.get("nodes") or {}
    edges = cg.get("edges") or []

    if not changed_files:
        res_empty = {
            "schemaVersion": 1,
            "ok": True,
            "clean": True,
            "changedFileCount": 0,
            "changedFiles": [],
            "highCount": 0,
            "mediumCount": 0,
            "findings": [],
            "affectedTests": [],
        }
        res_empty["markdown"] = render_check_diff_markdown(res_empty)
        res_empty["compact"] = ""
        return res_empty

    file_to_ents: dict[str, list[str]] = collections.defaultdict(list)
    for nid, meta in nodes.items():
        f = meta.get("file", "")
        if f:
            file_to_ents[f].append(nid)

    out_edges: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    in_edges: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for e in edges:
        out_edges[e["source"]].append(e)
        in_edges[e["target"]].append(e)

    findings: list[dict[str, Any]] = []
    acknowledged_findings: list[dict[str, Any]] = []
    seen_finding_keys: set[tuple[str, str, str, str]] = set()
    global_ack_tokens: set[str] = {
        tok for d in deltas.values() for tok in (d.get("ackTokens") or ())
    }

    def emit(code: str, severity: str, source_file: str, missing_file: str, message: str, details: dict[str, Any] | None = None) -> None:
        sub_key = str((details or {}).get("endpoint", "")) if code == "BREAKING_API_ROUTE_CHANGE" else ""
        k = (code, source_file, missing_file, sub_key)
        if k in seen_finding_keys:
            return
        seen_finding_keys.add(k)
        row = {
            "code": code,
            "severity": severity,
            "editedFile": source_file,
            "missingFile": missing_file,
            "message": message,
            **(details or {}),
        }
        file_acks = set((deltas.get(source_file) or {}).get("ackTokens") or ()) | global_ack_tokens
        if file_acks:
            m_path = Path(missing_file)
            match_keys = {
                "all", "*", code.lower(),
                m_path.stem.lower(), m_path.name.lower(), missing_file.lower(),
            }
            if file_acks & match_keys:
                acknowledged_findings.append(row)
                return
        findings.append(row)

    # ------------------------------------------------------------------
    # Rule 1: UNBOUND_MAPPER_XML_METHOD (Java MyBatis Mapper added abstract method missing in bound XML)
    # ------------------------------------------------------------------
    for rel, delta in deltas.items():
        if delta["isDeleted"] or not rel.endswith(".java"):
            continue
        ents = [n for n in file_to_ents.get(rel, ()) if (nodes.get(n) or {}).get("role") == "mapper"]
        if not ents:
            continue
        bound_xml_nodes = [
            e["target"]
            for ent in ents
            for e in out_edges.get(ent, ())
            if e["relation"] == "BINDS_XML"
        ]
        if not bound_xml_nodes:
            continue
        fp = root / rel
        if not fp.is_file():
            continue
        full_java = strip_comments_preserve_strings(read_text(fp))
        if "\ninterface " not in "\n" + full_java and " interface " not in full_java:
            continue
        # Collect methods with @Select/@Update/@Insert/@Delete/@*Provider annotations in the Java interface
        annot_methods = set(
            re.findall(
                r"@(?:Select|Update|Insert|Delete|SelectProvider|UpdateProvider|InsertProvider|DeleteProvider)\b[\s\S]{0,400}?\b([a-z][A-Za-z0-9_]*)\s*\(",
                full_java,
            )
        )
        added_methods: list[str] = []
        prev_was_annot = False
        for ln in delta.get("effectiveAdded", delta["added"]):
            st = ln.strip()
            if st.startswith("@") and any(a in st for a in ("Select", "Update", "Insert", "Delete")):
                prev_was_annot = True
                continue
            mm = _JAVA_INTERFACE_METHOD_RE.match(ln)
            if mm:
                mname = mm.group(1)
                if not prev_was_annot and mname not in annot_methods and mname not in _BASE_MAPPER_METHODS:
                    added_methods.append(mname)
            if st and not st.startswith("@"):
                prev_was_annot = False

        if not added_methods:
            continue
        for xnode in bound_xml_nodes:
            xfile = (nodes.get(xnode) or {}).get("file", "")
            if not xfile or not (root / xfile).is_file():
                continue
            xtxt = read_text(root / xfile)
            xml_ids = set(re.findall(r'<(?:select|insert|update|delete)\b[^>]*\bid\s*=\s*["\']([^"\']+)["\']', xtxt, re.I))
            missing_ms = [m for m in dict.fromkeys(added_methods) if m not in xml_ids]
            if missing_ms:
                emit(
                    "UNBOUND_MAPPER_XML_METHOD",
                    "HIGH",
                    rel,
                    xfile,
                    (
                        f"Mapper `{Path(rel).stem}` added method(s) `{', '.join(missing_ms)}`, "
                        f"but bound XML `{xfile}` has no matching `<select|insert|update|delete id=\"...\">` statement."
                    ),
                    {"missingMethods": missing_ms},
                )

    # ------------------------------------------------------------------
    # Rule 2: DDL_COLUMN_UNSYNCED (.sql migration added column missing in mapped Entity or explicit <resultMap>)
    # ------------------------------------------------------------------
    table_to_entities: dict[str, list[str]] = collections.defaultdict(list)
    table_to_xmls: dict[str, list[str]] = collections.defaultdict(list)
    for e in edges:
        if e["target"].startswith("db:table:"):
            tname = e["target"][9:]
            if e["relation"] == "MAPS_TABLE":
                table_to_entities[tname].append(e["source"])
            elif e["source"].startswith("be:xml:") and e["relation"] in ("READS_TABLE", "WRITES_TABLE", "LOCKS_TABLE"):
                if e["source"] not in table_to_xmls[tname]:
                    table_to_xmls[tname].append(e["source"])

    for rel, delta in deltas.items():
        if delta["isDeleted"] or not rel.endswith(".sql"):
            continue
        added_cols_by_tbl = _extract_added_sql_columns(root, rel, delta)
        for tbl, cols in added_cols_by_tbl.items():
            for ent_nid in table_to_entities.get(tbl, ()):
                emeta = nodes.get(ent_nid) or {}
                efile = emeta.get("file", "")
                if not efile:
                    continue
                known_cols = {
                    (f.get("column") or "").lower() for f in (emeta.get("fields") or ())
                } | {
                    camel_to_snake(f.get("name") or "").lower() for f in (emeta.get("fields") or ())
                }
                missing_cols = [c for c in cols if c not in known_cols]
                if missing_cols:
                    sug = ", ".join(f"{c} ({snake_to_camel(c)})" for c in missing_cols[:4])
                    emit(
                        "DDL_COLUMN_UNSYNCED",
                        "HIGH",
                        rel,
                        efile,
                        f"SQL migration `{rel}` added `{tbl}` column(s) `{sug}`, but mapped entity `{_pretty_ent(ent_nid)}` (`{efile}`) does not declare them.",
                        {"table": tbl, "missingColumns": missing_cols},
                    )
            for x_nid in table_to_xmls.get(tbl, ()):
                xmeta = nodes.get(x_nid) or {}
                xfile = xmeta.get("file", "")
                cprops = xmeta.get("columnProps") or []
                if not xfile or len(cprops) < 3:
                    continue
                mapped_xml_cols = {str(cp[0]).lower() for cp in cprops if len(cp) >= 2}
                xtxt_low = read_text(root / xfile).lower() if (root / xfile).is_file() else ""
                missing_xcols = [c for c in cols if c not in mapped_xml_cols and c not in xtxt_low]
                if missing_xcols:
                    emit(
                        "DDL_COLUMN_UNSYNCED",
                        "MEDIUM",
                        rel,
                        xfile,
                        f"SQL migration `{rel}` added `{tbl}.{', '.join(missing_xcols[:4])}`, while `{xfile}` defines an explicit `<resultMap>` without those column(s).",
                        {"table": tbl, "missingColumns": missing_xcols},
                    )

    # ------------------------------------------------------------------
    # Rule 3: ENTITY_FIELD_UNSYNCED (Entity added persisted field missing from explicit <resultMap> or paired Convert/VO)
    # ------------------------------------------------------------------
    for rel, delta in deltas.items():
        if delta["isDeleted"]:
            continue
        ent_nids = [n for n in file_to_ents.get(rel, ()) if (nodes.get(n) or {}).get("role") == "entity"]
        if not ent_nids:
            continue
        eff_add = delta.get("effectiveAdded", delta["added"])
        eff_rem = delta.get("effectiveRemoved", delta["removed"])
        if not eff_add:
            continue
        added_fields: list[tuple[str, str]] = []  # (field_name, col_name)
        if rel.endswith((".java", ".kt")):
            exist_false_pending = False
            explicit_col: str | None = None
            for ln in eff_add:
                if "TableField" in ln and "exist" in ln and "false" in ln:
                    exist_false_pending = True
                if re.search(r"@(?:[\w.]+\.)?Transient\b", ln):
                    exist_false_pending = True
                cm = re.search(r'@(?:[\w.]+\.)?TableField\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_]+)"', ln)
                if cm:
                    explicit_col = cm.group(1).lower()
                fm = _JAVA_FIELD_ADD_RE.match(_strip_line_comments_by_ext(rel, ln))
                if fm:
                    fn = fm.group(2)
                    if not exist_false_pending and fn not in ("serialVersionUID", "log", "logger", "LOG"):
                        added_fields.append((fn, explicit_col or camel_to_snake(fn).lower()))
                    exist_false_pending = False
                    explicit_col = None
        elif rel.endswith(".py"):
            for ln in eff_add:
                pm = _PY_COL_ADD_RE.match(_strip_line_comments_by_ext(rel, ln))
                if pm:
                    fn = pm.group(1)
                    added_fields.append((fn, fn.lower()))

        if not added_fields:
            continue
        removed_names = {
            m.group(2) for ln in eff_rem for m in [_JAVA_FIELD_ADD_RE.match(_strip_line_comments_by_ext(rel, ln))] if m
        }
        truly_new_fields = [(fn, col) for fn, col in added_fields if fn not in removed_names]
        if not truly_new_fields:
            continue

        for enid in ent_nids:
            emeta = nodes.get(enid) or {}
            tbl = (emeta.get("table") or "").lower()
            ent_stem = enid.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            # Check bound MyBatis XML explicit `<resultMap>` targeting this entity
            cand_xmls = set(table_to_xmls.get(tbl, ())) if tbl else set()
            for ie in in_edges.get(enid, ()):
                if ie["relation"] == "MANAGES_ENTITY":
                    for me in out_edges.get(ie["source"], ()):
                        if me["relation"] == "BINDS_XML":
                            cand_xmls.add(me["target"])
            for xnid, xmeta_cand in nodes.items():
                if xnid.startswith("be:xml:"):
                    for rm in (xmeta_cand.get("baseResultMaps") or ()):
                        if (rm.get("type") or "").rsplit(".", 1)[-1] == ent_stem:
                            cand_xmls.add(xnid)
            for xnid in sorted(cand_xmls):
                xmeta = nodes.get(xnid) or {}
                xfile = xmeta.get("file", "")
                if not xfile or xfile in changed_set or not (root / xfile).is_file():
                    continue
                base_rms = xmeta.get("baseResultMaps")
                if base_rms is not None:
                    matching_rms = [
                        rm for rm in base_rms
                        if (rm.get("type") or "").rsplit(".", 1)[-1] == ent_stem and len(rm.get("columnProps") or ()) >= 3
                    ]
                    if not matching_rms:
                        continue
                    cprops = [cp for rm in matching_rms for cp in (rm.get("columnProps") or ())]
                else:
                    cprops = xmeta.get("columnProps") or []
                    if len(cprops) < 3:
                        continue
                mapped_cols = {str(cp[0]).lower() for cp in cprops if len(cp) >= 2}
                mapped_props = {str(cp[1]) for cp in cprops if len(cp) >= 2}
                missing_pairs = [
                    f"{fn} ({col})" for fn, col in truly_new_fields
                    if col not in mapped_cols and fn not in mapped_props
                ]
                if missing_pairs:
                    emit(
                        "ENTITY_FIELD_UNSYNCED",
                        "HIGH",
                        rel,
                        xfile,
                        f"Entity `{_pretty_ent(enid)}` added persisted field(s) `{', '.join(missing_pairs[:4])}`, but explicit `<resultMap>` in `{xfile}` was not updated.",
                        {"missingFields": missing_pairs},
                    )
            # Check directly coupled Convert / VO contracts untouched in diff
            coupled_converts = [
                ie["source"] for ie in in_edges.get(enid, ())
                if ie["relation"] == "CONVERTS_TYPE" and (nodes.get(ie["source"]) or {}).get("file") not in changed_set
            ]
            for cnid in coupled_converts[:2]:
                cfile = (nodes.get(cnid) or {}).get("file", "")
                if cfile:
                    fnames = ", ".join(fn for fn, _ in truly_new_fields[:4])
                    emit(
                        "ENTITY_FIELD_UNSYNCED",
                        "MEDIUM",
                        rel,
                        cfile,
                        f"Entity `{_pretty_ent(enid)}` added field(s) `{fnames}`, while converter `{_pretty_ent(cnid)}` (`{cfile}`) was untouched.",
                    )

    # ------------------------------------------------------------------
    # Rule 4: ENUM_CONSUMER_UNTOUCHED (Enum added/removed constant while coupled jobs/services were untouched)
    # ------------------------------------------------------------------
    for rel, delta in deltas.items():
        if delta["isDeleted"]:
            continue
        enum_nids = [n for n in file_to_ents.get(rel, ()) if (nodes.get(n) or {}).get("role") == "enum"]
        if not enum_nids and rel.endswith(".py") and any("(Enum)" in ln or "Enum):" in ln for ln in read_text(root / rel).splitlines()[:40] if (root / rel).is_file()):
            enum_nids = file_to_ents.get(rel, [])
        if not enum_nids:
            continue
        pat_enum = _JAVA_ENUM_CONST_RE if rel.endswith((".java", ".kt")) else _PY_ENUM_CONST_RE
        eff_add_enum = [_strip_line_comments_by_ext(rel, ln) for ln in delta.get("effectiveAdded", delta["added"])]
        eff_rem_enum = [_strip_line_comments_by_ext(rel, ln) for ln in delta.get("effectiveRemoved", delta["removed"])]
        added_consts = {m.group(1) for ln in eff_add_enum for m in [pat_enum.match(ln)] if m}
        removed_consts = {m.group(1) for ln in eff_rem_enum for m in [pat_enum.match(ln)] if m}
        delta_consts = sorted((added_consts - removed_consts) | (removed_consts - added_consts))
        if not delta_consts:
            continue

        for enid in enum_nids:
            consumers = [
                ie["source"] for ie in in_edges.get(enid, ())
                if ie["relation"] in ("USES_ENUM", "DEPENDS_ON")
            ]
            untouched_jobs: list[tuple[str, str]] = []
            untouched_regular: list[tuple[str, str]] = []
            for cnid in sorted(set(consumers)):
                cmeta = nodes.get(cnid) or {}
                cfile = cmeta.get("file", "")
                if not cfile or cfile in changed_set or not is_production_source(cfile):
                    continue
                if cmeta.get("role") == "job":
                    untouched_jobs.append((cnid, cfile))
                else:
                    untouched_regular.append((cnid, cfile))
            c_lbl = ", ".join(delta_consts[:4])
            for jnid, jfile in untouched_jobs[:3]:
                emit(
                    "ENUM_CONSUMER_UNTOUCHED",
                    "MEDIUM",
                    rel,
                    jfile,
                    f"Enum `{_pretty_ent(enid)}` modified constant(s) `{c_lbl}`, while scheduled/async consumer `{_pretty_ent(jnid)}` (`{jfile}`) was untouched.",
                    {"changedConstants": delta_consts, "consumerKind": "job"},
                )
            if 0 < len(untouched_regular) <= 8:
                for rnid, rfile in untouched_regular[:3]:
                    emit(
                        "ENUM_CONSUMER_UNTOUCHED",
                        "MEDIUM",
                        rel,
                        rfile,
                        f"Enum `{_pretty_ent(enid)}` modified constant(s) `{c_lbl}`; consumer `{_pretty_ent(rnid)}` (`{rfile}`) was untouched.",
                        {"changedConstants": delta_consts},
                    )

    # ------------------------------------------------------------------
    # Rule 5: BYPASS_WRITER_UNTOUCHED (Table write/state logic edited while true bypass writers on same table were untouched)
    # ------------------------------------------------------------------
    # Map modified entities to tables they write (scoped to modified methods when methodSpans + methodWriteTables exist)
    meaningful_changed_ents: dict[str, tuple[str, bool]] = {}  # ent_nid -> (rel, touches_state_or_lock)
    ent_scoped_tables: dict[str, set[str]] = {}
    for rel, delta in deltas.items():
        if delta["isDeleted"] or _is_log_only_delta(rel, delta):
            continue
        eff_all = delta.get("effectiveAdded", delta["added"]) + delta.get("effectiveRemoved", delta["removed"])
        raw_hunk = "\n".join(ln for ln in eff_all if not _is_comment_or_blank(ln))
        clean_hunk = "\n".join(_strip_line_comments_by_ext(rel, ln) for ln in eff_all if _strip_line_comments_by_ext(rel, ln)).strip()
        if not clean_hunk:
            continue
        touches_state = bool(_STATE_OR_LOCK_HUNK_RE.search(clean_hunk))
        hunk_has_direct_write = bool(_HUNK_DIRECT_WRITE_RE.search(clean_hunk))
        for enid in file_to_ents.get(rel, ()):
            emeta = nodes.get(enid) or {}
            t_meths = _touched_methods_for_entity(emeta, delta)
            mwt_map = emeta.get("methodWriteTables")
            if t_meths and mwt_map is not None:
                scoped = {t for m in t_meths for t in mwt_map.get(m, ())}
                if scoped:
                    ent_scoped_tables[enid] = scoped
                elif not hunk_has_direct_write:
                    # Pure read/helper method edited inside a service whose write methods were untouched -> skip noise
                    continue
            meaningful_changed_ents[enid] = (rel, touches_state)

    if meaningful_changed_ents:
        candidate_tables: set[str] = set()
        # Direct table write/map edges + CALLS_REPO_WRITE mapper-bound table edges of edited files (never read-only CALLS_REPO!)
        mapper_to_tables: dict[str, set[str]] = collections.defaultdict(set)
        xml_to_tables: dict[str, set[str]] = collections.defaultdict(set)
        for e in edges:
            if e["target"].startswith("db:table:") and e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE", "MAPS_TABLE"):
                t = e["target"][9:]
                if e["source"].startswith("be:xml:"):
                    if e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE"):
                        xml_to_tables[e["source"]].add(t)
                else:
                    mapper_to_tables[e["source"]].add(t)
        for e in edges:
            if e["relation"] == "BINDS_XML" and e["target"] in xml_to_tables:
                mapper_to_tables[e["source"]].update(xml_to_tables[e["target"]])
            elif e["relation"] == "MANAGES_ENTITY" and e["target"] in mapper_to_tables:
                mapper_to_tables[e["source"]].update(mapper_to_tables[e["target"]])
        for enid in meaningful_changed_ents:
            if enid in ent_scoped_tables:
                candidate_tables.update(ent_scoped_tables[enid])
                continue
            if (nodes.get(enid) or {}).get("role") != "mapper":
                for oe in out_edges.get(enid, ()):
                    if oe["target"].startswith("db:table:") and oe["relation"] in ("WRITES_TABLE", "LOCKS_TABLE", "MAPS_TABLE"):
                        candidate_tables.add(oe["target"][9:])
                    elif oe["relation"] == "CALLS_REPO_WRITE" and oe["target"] in mapper_to_tables:
                        candidate_tables.update(mapper_to_tables[oe["target"]])
            elif enid in xml_to_tables:
                candidate_tables.update(xml_to_tables[enid])

        bypass_candidates_by_src: dict[str, list[tuple[int, str, str, dict[str, Any], bool]]] = collections.defaultdict(list)
        for tbl in sorted(candidate_tables)[:8]:
            wq = run_writers_query(graph_dir, prof, f"db:table:{tbl}", cg)
            if not wq.get("found"):
                continue
            all_w_ents = {x["entity"] for x in (wq.get("normalWriters", []) + wq.get("bypassAndAsyncWriters", []))}
            edited_writers = [
                enid for enid in meaningful_changed_ents
                if enid in all_w_ents and (enid not in ent_scoped_tables or tbl in ent_scoped_tables[enid])
            ]
            if not edited_writers:
                continue
            src_rel, _ = meaningful_changed_ents[edited_writers[0]]
            any_state_hunk = any(meaningful_changed_ents[w][1] for w in edited_writers)
            for bw in wq.get("bypassAndAsyncWriters", []):
                if bw.get("file") and bw["file"] not in changed_set:
                    prio = 0 if bw.get("bypassKind") == "async_or_job" else 1
                    bypass_candidates_by_src[src_rel].append((prio, bw["file"], tbl, bw, any_state_hunk))

        for src_rel, cands in bypass_candidates_by_src.items():
            cands.sort(key=lambda item: (item[0], item[1], item[2]))
            picked: dict[str, tuple[list[str], dict[str, Any], bool]] = {}
            for _, bfile, tbl, bw, any_state_hunk in cands:
                if bfile not in picked:
                    if len(picked) >= 3:
                        continue
                    picked[bfile] = ([tbl], bw, any_state_hunk)
                elif tbl not in picked[bfile][0]:
                    picked[bfile][0].append(tbl)
            for bfile, (tbls, bw, any_state_hunk) in picked.items():
                bkind_lbl = "scheduled/async bypass" if bw.get("bypassKind") == "async_or_job" else "cross-module direct bypass"
                why_state = " (diff modifies status/state/lock logic)" if any_state_hunk else ""
                tbl_lbl = ", ".join(tbls[:3])
                emit(
                    "BYPASS_WRITER_UNTOUCHED",
                    "MEDIUM",
                    src_rel,
                    bfile,
                    (
                        f"`{Path(src_rel).name}` modified write logic on table `{tbl_lbl}`{why_state}, "
                        f"while {bkind_lbl} `{_pretty_ent(bw['entity'])}` (`{bfile}`) also mutates `{tbl_lbl}` and was untouched "
                        f"(add `// cotouch-ack: {Path(bfile).stem}` if intentional)."
                    ),
                    {"table": tbls[0], "tables": tbls, "bypassKind": bw.get("bypassKind", "async_or_job"), "touchesStateLogic": any_state_hunk},
                )

    # ------------------------------------------------------------------
    # Rule 6: STORE_OR_API_CONTRACT_UNSYNCED (Pinia/Zustand store bypass mutators & FE<-BE HTTP contract drift)
    # ------------------------------------------------------------------
    for rel, delta in deltas.items():
        if delta["isDeleted"] or _is_log_only_delta(rel, delta):
            continue
        eff_lines = delta.get("effectiveAdded", delta["added"]) + delta.get("effectiveRemoved", delta["removed"])
        code_lines = [ln for ln in eff_lines if _strip_line_comments_by_ext(rel, ln) and not _is_comment_or_blank(ln)]
        if not code_lines:
            continue
        for enid in file_to_ents.get(rel, ()):
            emeta = nodes.get(enid) or {}
            # 6A: Store definition changed while route-guard / interceptor bypass mutator untouched
            for oe in out_edges.get(enid, ()):
                if oe["relation"] == "MAPS_STORE" and oe["target"].startswith("state:store:"):
                    st_id = oe["target"][12:]
                    sq = run_writers_query(graph_dir, prof, f"state:store:{st_id}", cg)
                    for bw in (sq.get("bypassAndAsyncWriters") or [])[:3]:
                        bfile = bw.get("file", "")
                        if bfile and bfile not in changed_set:
                            emit(
                                "STORE_BYPASS_MUTATOR_UNTOUCHED",
                                "MEDIUM",
                                rel,
                                bfile,
                                f"Store `{st_id}` (`{rel}`) changed, while guard/interceptor mutator `{_pretty_ent(bw['entity'])}` (`{bfile}`) was untouched.",
                                {"store": st_id},
                            )
            # 6B: Backend Controller route annotation removed/renamed while coupled FE API caller untouched
            if emeta.get("role") == "controller":
                route_toks = ("Mapping", "@Get(", "@Post(", "@Put(", "@Delete(", "@Patch(", "@router.", "@app.")
                rem_route_lines = [
                    ln for ln in delta.get("effectiveRemoved", delta["removed"])
                    if not _is_comment_or_blank(ln) and any(tok in ln for tok in route_toks)
                ]
                if rem_route_lines:
                    rem_paths = [
                        p.rstrip("/") or "/"
                        for ln in rem_route_lines
                        for p in re.findall(r'["\'](/[^"\']*)["\']', ln)
                    ]
                    api_nodes = [ie["source"] for ie in in_edges.get(enid, ()) if ie["relation"] == "HANDLED_BY"]
                    fe_callers = {
                        ce["source"]
                        for api_n in api_nodes
                        for ce in in_edges.get(api_n, ())
                        if ce["relation"] == "CALLS_HTTP"
                    }
                    # Also match frontend callers whose target `api:*` node became orphaned after route rename/removal
                    if rem_paths:
                        for cand_n, cand_m in nodes.items():
                            if not cand_n.startswith("api:"):
                                continue
                            has_handler = any(oe["relation"] == "HANDLED_BY" for oe in out_edges.get(cand_n, ()))
                            if has_handler:
                                continue
                            cand_path = (cand_m.get("path") or cand_n.split(" ", 1)[-1]).rstrip("/") or "/"
                            if any(cand_path == rp or cand_path.endswith(rp) for rp in rem_paths):
                                for ce in in_edges.get(cand_n, ()):
                                    if ce["relation"] == "CALLS_HTTP":
                                        fe_callers.add(ce["source"])
                    for fnid in sorted(fe_callers)[:3]:
                        ffile = (nodes.get(fnid) or {}).get("file", "")
                        raw_ff = ffile.split(":", 1)[1] if (":" in ffile and not Path(ffile).drive) else ffile
                        if ffile and ffile not in changed_set and raw_ff not in changed_set:
                            emit(
                                "FRONTEND_API_CONTRACT_UNSYNCED",
                                "HIGH",
                                rel,
                                ffile,
                                f"Controller `{_pretty_ent(enid)}` (`{rel}`) modified route mapping(s), while coupled frontend caller `{ffile}` was untouched.",
                            )

            # 6C: Backend DTO/VO/Entity field removed/renamed (or new @NotNull request field added) while coupled Frontend TS/Vue/React consumer untouched
            if emeta.get("role") in ("vo", "entity") and not enid.startswith("fe:"):
                eff_add_dto = delta.get("effectiveAdded", delta["added"])
                eff_rem_dto = delta.get("effectiveRemoved", delta["removed"])
                rem_dto_fields: set[str] = set()
                add_dto_fields: set[str] = set()
                add_req_fields: set[str] = set()
                if rel.endswith((".java", ".kt")):
                    req_pending = False
                    json_pending: str | None = None
                    for ln in eff_add_dto:
                        clean_ln = _strip_line_comments_by_ext(rel, ln)
                        if re.search(r"@(?:[\w.]+\.)?(?:NotNull|NotBlank|NotEmpty|NonNull)\b", clean_ln):
                            req_pending = True
                        jm_a = re.search(r'@(?:[\w.]+\.)?(?:JsonProperty|SerializedName)\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_.-]+)"', clean_ln)
                        if jm_a:
                            json_pending = jm_a.group(1)
                        fm_a = _JAVA_FIELD_ADD_RE.match(clean_ln)
                        if fm_a:
                            fn_a = json_pending or fm_a.group(2)
                            if fn_a not in ("serialVersionUID", "log", "logger", "LOG"):
                                add_dto_fields.add(fn_a)
                                if req_pending:
                                    add_req_fields.add(fn_a)
                            req_pending = False
                            json_pending = None
                        elif clean_ln.strip() and not clean_ln.strip().startswith("@"):
                            req_pending = False
                            json_pending = None
                    json_rem_pending: str | None = None
                    for ln in eff_rem_dto:
                        clean_ln = _strip_line_comments_by_ext(rel, ln)
                        jm_r = re.search(r'@(?:[\w.]+\.)?(?:JsonProperty|SerializedName)\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_.-]+)"', clean_ln)
                        if jm_r:
                            json_rem_pending = jm_r.group(1)
                        fm_r = _JAVA_FIELD_ADD_RE.match(clean_ln)
                        if fm_r:
                            fn_r = json_rem_pending or fm_r.group(2)
                            if fn_r not in ("serialVersionUID", "log", "logger", "LOG"):
                                rem_dto_fields.add(fn_r)
                            json_rem_pending = None
                        elif clean_ln.strip() and not clean_ln.strip().startswith("@"):
                            json_rem_pending = None
                elif rel.endswith(".py"):
                    py_f_re = re.compile(r"^\s+([a-zA-Z_]\w*)\s*:\s*([^=\n]+?)(?:\s*=\s*(.+))?$")
                    for ln in eff_add_dto:
                        pm_a = py_f_re.match(_strip_line_comments_by_ext(rel, ln))
                        if pm_a and not pm_a.group(1).startswith("_") and pm_a.group(1) != "model_config":
                            fn_a, t_a, rhs_a = pm_a.group(1), pm_a.group(2), (pm_a.group(3) or "").strip()
                            add_dto_fields.add(fn_a)
                            if (not rhs_a or rhs_a.startswith("Field(...)")) and "None" not in t_a and "Optional" not in t_a:
                                add_req_fields.add(fn_a)
                    for ln in eff_rem_dto:
                        pm_r = py_f_re.match(_strip_line_comments_by_ext(rel, ln))
                        if pm_r and not pm_r.group(1).startswith("_"):
                            rem_dto_fields.add(pm_r.group(1))

                removed_only = rem_dto_fields - add_dto_fields
                added_req_only = add_req_fields - rem_dto_fields
                if removed_only or added_req_only:
                    # Collect endpoints returning or accepting `enid` (or a subclass/wrapper DTO inheriting from `enid`, e.g. OmsOrderDetail extends OmsOrder)
                    dto_family = {enid}
                    for sub_e in in_edges.get(enid, ()):
                        if sub_e["relation"] in ("IMPLEMENTS", "USES_CONTRACT", "USES_ENTITY") and (nodes.get(sub_e["source"]) or {}).get("role") == "vo":
                            dto_family.add(sub_e["source"])
                    resp_apis = {
                        ie["source"]
                        for d_nid in dto_family
                        for ie in in_edges.get(d_nid, ())
                        if ie["source"].startswith("api:") and ie["relation"] == "RETURNS_DTO"
                    }
                    req_apis = {
                        ie["source"]
                        for ie in in_edges.get(enid, ())
                        if ie["source"].startswith("api:") and ie["relation"] == "ACCEPTS_DTO"
                    }

                    def _trace_coupled_fe_consumers(api_set: set[str]) -> list[tuple[str, str]]:
                        hits_fe: list[tuple[str, str]] = []
                        seen_fe: set[str] = set()
                        for api_n in sorted(api_set):
                            for ce in in_edges.get(api_n, ()):
                                if ce["relation"] != "CALLS_HTTP":
                                    continue
                                fc = ce["source"]
                                call_fns = set(ce.get("symbols") or ())
                                if fc not in seen_fe:
                                    seen_fe.add(fc)
                                    hits_fe.append((fc, api_n))
                                for vie in in_edges.get(fc, ()):
                                    if vie["relation"] not in ("FE_IMPORTS", "DEPENDS_ON"):
                                        continue
                                    imp_syms = set(vie.get("symbols") or ())
                                    if call_fns and imp_syms and "*" not in imp_syms and not (call_fns & imp_syms):
                                        continue
                                    vn = vie["source"]
                                    if vn not in seen_fe:
                                        seen_fe.add(vn)
                                        hits_fe.append((vn, api_n))
                        return hits_fe

                    if removed_only and resp_apis:
                        for fnid, via_api in _trace_coupled_fe_consumers(resp_apis):
                            fmeta = nodes.get(fnid) or {}
                            ffile = fmeta.get("file", "")
                            raw_ff = ffile.split(":", 1)[1] if (":" in ffile and not Path(ffile).drive) else ffile
                            if not ffile or ffile in changed_set or raw_ff in changed_set:
                                continue
                            fe_refs = set(fmeta.get("uiFields") or ()) | {f["name"] for f in (fmeta.get("fields") or ())}
                            broken_fields = sorted(
                                rf for rf in removed_only
                                if rf in fe_refs or snake_to_camel(rf) in fe_refs or camel_to_snake(rf) in fe_refs
                            )
                            if broken_fields:
                                emit(
                                    "FRONTEND_DTO_FIELD_UNSYNCED",
                                    "HIGH",
                                    rel,
                                    ffile,
                                    (
                                        f"Backend DTO `{_pretty_ent(enid)}` (`{rel}`) removed/renamed field(s) `{', '.join(broken_fields[:4])}` "
                                        f"(exposed via `{via_api[4:]}`), while coupled frontend `{ffile}` still references `{', '.join(broken_fields[:4])}` and was untouched."
                                    ),
                                    {"endpoint": via_api[4:], "brokenFields": broken_fields},
                                )
                    if added_req_only and req_apis:
                        write_req_apis = {a for a in req_apis if not a.startswith("api:GET ")}
                        for fnid, via_api in _trace_coupled_fe_consumers(write_req_apis):
                            fmeta = nodes.get(fnid) or {}
                            if fmeta.get("role") not in ("fe_view", "fe_store") and not (fmeta.get("fields")):
                                continue
                            ffile = fmeta.get("file", "")
                            raw_ff = ffile.split(":", 1)[1] if (":" in ffile and not Path(ffile).drive) else ffile
                            if not ffile or ffile in changed_set or raw_ff in changed_set:
                                continue
                            fe_refs = set(fmeta.get("uiFields") or ()) | {f["name"] for f in (fmeta.get("fields") or ())}
                            missing_req = sorted(
                                af for af in added_req_only
                                if af not in fe_refs and snake_to_camel(af) not in fe_refs
                            )
                            if missing_req:
                                emit(
                                    "FRONTEND_DTO_FIELD_UNSYNCED",
                                    "HIGH",
                                    rel,
                                    ffile,
                                    (
                                        f"Backend request DTO `{_pretty_ent(enid)}` (`{rel}`) added required field(s) `{', '.join(missing_req[:4])}` "
                                        f"on `{via_api[4:]}`, while coupled frontend caller `{ffile}` does not send `{', '.join(missing_req[:4])}` and was untouched."
                                    ),
                                    {"endpoint": via_api[4:], "missingRequiredFields": missing_req},
                                )

            # ------------------------------------------------------------------
            # Rule 7 & 8: EVENT_CONSUMER_UNTOUCHED & CACHE_CHANNEL_UNTOUCHED
            # ------------------------------------------------------------------
            t_meths = set(_touched_methods_for_entity(emeta, delta))
            has_spans = bool(emeta.get("methodSpans")) and not delta.get("isNew")
            for oe in out_edges.get(enid, ()):
                ev_str = oe.get("evidence", "")
                ev_meth = ev_str.rsplit("#", 1)[-1] if "#" in ev_str else ""
                if has_spans and t_meths and ev_meth and ev_meth not in t_meths:
                    continue
                if has_spans and not t_meths and ev_meth:
                    continue
                tgt_v = oe["target"]
                if oe["relation"] == "PUBLISHES_EVENT" and tgt_v.startswith("event:"):
                    ekey = (nodes.get(tgt_v) or {}).get("channelKey") or tgt_v.split(":", 2)[-1]
                    consumers = sorted({
                        ie["source"] for ie in in_edges.get(tgt_v, ())
                        if ie["relation"] == "HANDLES_EVENT" and ie["source"] != enid
                    })
                    if 1 <= len(consumers) <= 6:
                        for cnid in consumers[:3]:
                            cfile = (nodes.get(cnid) or {}).get("file", "")
                            if cfile and cfile not in changed_set and is_production_source(cfile):
                                emit(
                                    "EVENT_CONSUMER_UNTOUCHED",
                                    "MEDIUM",
                                    rel,
                                    cfile,
                                    f"`{_pretty_ent(enid)}` (`{rel}`) modified publisher of event/MQ `{ekey}`, while async consumer `{_pretty_ent(cnid)}` (`{cfile}`) was untouched.",
                                    {"eventChannel": ekey},
                                )
                elif oe["relation"] in ("CACHES_KEY", "EVICTS_KEY") and tgt_v.startswith("cache:"):
                    ckey = tgt_v[6:]
                    comp_rel = "EVICTS_KEY" if oe["relation"] == "CACHES_KEY" else "CACHES_KEY"
                    peers = sorted({
                        ie["source"] for ie in in_edges.get(tgt_v, ())
                        if ie["relation"] in (comp_rel, "EVICTS_KEY") and ie["source"] != enid
                    })
                    if 1 <= len(peers) <= 4:
                        for pnid in peers[:2]:
                            pfile = (nodes.get(pnid) or {}).get("file", "")
                            if pfile and pfile not in changed_set and is_production_source(pfile):
                                emit(
                                    "CACHE_CHANNEL_UNTOUCHED",
                                    "MEDIUM",
                                    rel,
                                    pfile,
                                    f"`{_pretty_ent(enid)}` (`{rel}`) modified cache logic on key `{ckey}`, while coupled cache reader/evictor `{_pretty_ent(pnid)}` (`{pfile}`) was untouched.",
                                    {"cacheKey": ckey},
                                )

            # Also detect edits directly to a Spring Event payload class (`*Event`) whose `@EventListener` consumers were untouched
            estem = enid.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            ev_node_id = f"event:spring:{estem}"
            if ev_node_id in nodes:
                consumers = sorted({ie["source"] for ie in in_edges.get(ev_node_id, ()) if ie["relation"] == "HANDLES_EVENT"})
                if 1 <= len(consumers) <= 6:
                    for cnid in consumers[:3]:
                        cfile = (nodes.get(cnid) or {}).get("file", "")
                        if cfile and cfile not in changed_set and is_production_source(cfile):
                            emit(
                                "EVENT_CONSUMER_UNTOUCHED",
                                "MEDIUM",
                                rel,
                                cfile,
                                f"Event payload `{estem}` (`{rel}`) changed, while `@EventListener` consumer `{_pretty_ent(cnid)}` (`{cfile}`) was untouched.",
                                {"eventChannel": estem},
                            )

    # ------------------------------------------------------------------
    # Rule 9: PERMISSION_CODE_UNSYNCED (Backend @PreAuthorize/@SaCheckPermission <-> Frontend v-hasPermi/hasAuth drift)
    # ------------------------------------------------------------------
    perm_guard_markers = (
        "PreAuthorize", "SaCheckPermission", "RequiresPermissions", "RequirePermission", "@Permissions",
        "v-hasPermi", "v-auth", "v-permission", "v-has", "v-perms", "hasAuth", "hasPerms", "hasPermi",
        "checkPermi", "hasPermission", "canAccess", "require_permission", "require_perm",
    )
    for rel, delta in deltas.items():
        if delta["isDeleted"]:
            continue
        rem_perm_lines = [
            ln for ln in delta.get("effectiveRemoved", delta["removed"])
            if not _is_comment_or_blank(ln) and any(m in ln for m in perm_guard_markers)
        ]
        add_perm_lines = [
            ln for ln in delta.get("effectiveAdded", delta["added"])
            if not _is_comment_or_blank(ln) and any(m in ln for m in perm_guard_markers)
        ]
        if not rem_perm_lines and not add_perm_lines:
            continue
        rem_codes = set(extract_permission_codes_from_text("\n".join(rem_perm_lines)))
        add_codes = set(extract_permission_codes_from_text("\n".join(add_perm_lines)))
        dropped_codes = sorted(rem_codes - add_codes)
        if not dropped_codes:
            continue
        # Look for untouched peer files in the current graph that still reference `perm:<old_code>`
        for old_c in dropped_codes[:4]:
            pnode = f"perm:{old_c}"
            peers = sorted({
                ie["source"] for ie in in_edges.get(pnode, ())
                if ie["relation"] in ("CHECKS_PERMISSION", "GUARDS_UI_PERMISSION")
            })
            for pnid in peers[:3]:
                pfile = (nodes.get(pnid) or {}).get("file", "")
                if not pfile or pfile == rel or pfile in changed_set:
                    continue
                # Strip sibling `alias:` prefix if present when checking production source
                raw_pf = pfile.split(":", 1)[1] if (":" in pfile and not Path(pfile).drive) else pfile
                if not is_production_source(raw_pf):
                    continue
                new_hint = f" (new code(s): `{', '.join(sorted(add_codes - rem_codes)[:2])}`)" if (add_codes - rem_codes) else ""
                emit(
                    "PERMISSION_CODE_UNSYNCED",
                    "HIGH",
                    rel,
                    pfile,
                    f"`{Path(rel).name}` removed/renamed permission code `{old_c}`{new_hint}, while coupled permission peer `{_pretty_ent(pnid)}` (`{pfile}`) still references `{old_c}` and was untouched.",
                    {"permissionCode": old_c},
                )

    # ------------------------------------------------------------------
    # Rule 10: Spring AOP Aspect Change & Removed Advised Custom Annotation
    # ------------------------------------------------------------------
    # Build repo-wide map of advised custom annotations from ALL @Aspect nodes & ADVISES edges
    # so removing the sole/last @DataScope / @TenantGuard still fires on freshly scanned post-edit `cg`.
    annot_to_aspects: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    seen_aa: set[tuple[str, str]] = set()
    for nid_a, meta_a in nodes.items():
        afile_a = str(meta_a.get("file") or "")
        for ann_nm in (meta_a.get("aopAnnotations") or ()):
            if (ann_nm, nid_a) not in seen_aa:
                seen_aa.add((ann_nm, nid_a))
                annot_to_aspects[ann_nm].append((nid_a, afile_a))
    for e_a in edges:
        if e_a.get("relation") == "ADVISES":
            asrc = e_a["source"]
            afile_a = str((nodes.get(asrc) or {}).get("file") or "")
            for sym_a in (e_a.get("symbols") or ()):
                if sym_a.startswith("@"):
                    ann_nm = sym_a[1:]
                    if (ann_nm, asrc) not in seen_aa:
                        seen_aa.add((ann_nm, asrc))
                        annot_to_aspects[ann_nm].append((asrc, afile_a))

    for rel, delta in deltas.items():
        if delta["isDeleted"] or not rel.endswith((".java", ".kt")):
            continue
        eff_add = delta.get("effectiveAdded", delta["added"])
        eff_rem = delta.get("effectiveRemoved", delta["removed"])
        if not eff_add and not eff_rem:
            continue
        if _is_log_only_delta(rel, delta):
            continue
        ents = file_to_ents.get(rel, ())
        for ent in ents:
            # 10a. Editing an @Aspect file that advises other production targets
            advised_out = [e for e in out_edges.get(ent, ()) if e["relation"] == "ADVISES"]
            if advised_out:
                untouched_tgts = sorted({
                    (e["target"], (nodes.get(e["target"]) or {}).get("file", ""))
                    for e in advised_out
                    if (nodes.get(e["target"]) or {}).get("file", "") and (nodes.get(e["target"]) or {}).get("file", "") not in changed_set
                }, key=lambda x: (x[1], x[0]))
                if untouched_tgts:
                    sample = ", ".join(f"`{_pretty_ent(t)}`" for t, _ in untouched_tgts[:3])
                    emit(
                        "AOP_ASPECT_CHANGED",
                        "MEDIUM",
                        rel,
                        untouched_tgts[0][1],
                        f"Spring AOP aspect `{Path(rel).name}` changed; verify `{len(untouched_tgts)}` advised target(s) including {sample}.",
                        {"advisedCount": len(untouched_tgts)},
                    )
            # 10b. Target file removed an annotation advised by any active @Aspect (works even when post-edit cg dropped ADVISES)
            if eff_rem and (nodes.get(ent) or {}).get("role") != "aspect":
                rem_annots = set(re.findall(r"@(?:[a-z_][\w.]*\.)?([A-Z][A-Za-z0-9_]*)\b", "\n".join(eff_rem)))
                add_annots = set(re.findall(r"@(?:[a-z_][\w.]*\.)?([A-Z][A-Za-z0-9_]*)\b", "\n".join(eff_add)))
                dropped_annots = sorted(rem_annots - add_annots)
                for ann_nm in dropped_annots:
                    for aspect_nid, aspect_file in sorted(annot_to_aspects.get(ann_nm, ())):
                        emit(
                            "AOP_ANNOTATION_REMOVED",
                            "HIGH",
                            rel,
                            aspect_file or aspect_nid,
                            f"`{Path(rel).name}` removed `@{ann_nm}` which is intercepted by Spring AOP aspect `{_pretty_ent(aspect_nid)}` (`{aspect_file}`). Confirm removing this cross-cutting guard is intentional.",
                            {"annotation": f"@{ann_nm}", "aspect": aspect_nid},
                        )

    # ------------------------------------------------------------------
    # Rule 11: BREAKING_API_ROUTE_CHANGE (Deleted/renamed backend route or changed HTTP method with untouched frontend callers)
    # ------------------------------------------------------------------
    from .scan import normalize_url, parse_spring_controller, url_shapes_match
    strip_pfxs = prof.get("frontendUrlStripPrefixes", [])
    # Active backend endpoints currently served anywhere in `cg` (prevents false positives when moving an endpoint to another controller)
    active_be_routes: set[tuple[str, str]] = set()
    for e in edges:
        if e.get("relation") == "HANDLED_BY" and e["source"].startswith("api:"):
            ameta = nodes.get(e["source"]) or {}
            am = str(ameta.get("method", "ANY")).upper()
            ap = normalize_url(str(ameta.get("path", e["source"].split(" ", 1)[-1])), strip_pfxs)
            active_be_routes.add((am, ap))

    fe_call_catalog: list[tuple[str, list[str], str]] = []  # (verb, [candidate_norm_paths...], caller_file)
    for e in edges:
        if e.get("relation") == "CALLS_HTTP" and e["target"].startswith("api:"):
            ameta = nodes.get(e["target"]) or {}
            cfile = (nodes.get(e["source"]) or {}).get("file", "")
            if cfile:
                fe_v = str(e.get("callVerb") or ameta.get("method", "ANY")).upper()
                raw_ap = str(ameta.get("path", e["target"].split(" ", 1)[-1]))
                cands_p = list(dict.fromkeys([
                    normalize_url(raw_ap, strip_pfxs),
                    normalize_url(raw_ap, []),
                ]))
                fe_call_catalog.append((fe_v, cands_p, cfile))
    for ufc in (cg.get("unmatchedFeCalls") or ()):
        uf_file = ufc.get("file", "")
        if uf_file:
            uf_repo = ufc.get("repo", "")
            qual_uf = f"{uf_repo}:{uf_file}" if (uf_repo and uf_repo != "primary" and ":" not in uf_file) else uf_file
            raw_cand_list = [str(ufc.get("norm") or normalize_url(ufc.get("raw", ""), strip_pfxs))] + list(ufc.get("candidatesTried") or ())
            cands_u = list(dict.fromkeys(
                normalize_url(c, strip_pfxs) for c in raw_cand_list if c
            ))
            fe_call_catalog.append((str(ufc.get("verb", "ANY")).upper(), cands_u, qual_uf))

    rule11_pairs: set[tuple[str, str]] = set()
    if fe_call_catalog:
        _route_annot_markers = (
            "Mapping", "@Get(", "@Post(", "@Put(", "@Delete(", "@Patch(",
            ".get(", ".post(", ".put(", ".delete(", ".patch(",
            ".GET(", ".POST(", ".PUT(", ".DELETE(", ".PATCH(", ".Handle(", ".HandleFunc(", ".Group(",
        )
        for rel, delta in deltas.items():
            eff_rem = delta.get("effectiveRemoved", delta["removed"])
            if not delta.get("isDeleted") and not any(any(mk in ln for mk in _route_annot_markers) for ln in eff_rem):
                continue
            if not rel.endswith((".java", ".py", ".go", ".ts")):
                continue
            repo_dir = root
            raw_rel = rel
            if ":" in rel and not Path(rel).drive:
                al, sub = rel.split(":", 1)
                scfg = sib_map.get(al)
                if not scfg or not scfg.get("available"):
                    continue
                repo_dir = scfg["abs"]
                raw_sib = delta.get("rawSiblingRel") or ""
                raw_rel = raw_sib.split(":", 1)[1] if ":" in raw_sib else sub
            if not (repo_dir / ".git").exists():
                continue
            ref_base = (base_ref.split("..", 1)[0] if ".." in base_ref else base_ref) or "HEAD"
            try:
                cp_old = subprocess.run(
                    ["git", "-C", str(repo_dir), "show", f"{ref_base}:{raw_rel}"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
                )
            except (OSError, subprocess.SubprocessError):
                cp_old = None
            if not cp_old or cp_old.returncode != 0 or not cp_old.stdout:
                continue
            old_txt = cp_old.stdout
            if staged_only:
                if delta.get("isDeleted"):
                    new_txt = ""
                else:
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
                new_txt = "" if delta.get("isDeleted") or not cur_fp.is_file() else cur_fp.read_text(encoding="utf-8", errors="replace")

            def _extract_eps_for_file(src_txt: str) -> set[tuple[str, str]]:
                if not src_txt.strip():
                    return set()
                if raw_rel.endswith(".java"):
                    try:
                        return {(ep["method"].upper(), normalize_url(ep["path"], strip_pfxs)) for ep in parse_spring_controller(src_txt, raw_rel)}
                    except (ValueError, AttributeError):
                        return set()
                if raw_rel.endswith(".py"):
                    from .contracts import analyze_python_file
                    return {(ep["method"].upper(), normalize_url(ep["path"], strip_pfxs)) for ep in (analyze_python_file(src_txt, raw_rel).get("endpoints") or ())}
                if raw_rel.endswith(".go"):
                    from .gateway import parse_go_routes_with_groups
                    return {(ep["method"].upper(), normalize_url(ep["path"], strip_pfxs)) for ep in parse_go_routes_with_groups(src_txt, raw_rel, Path(raw_rel).stem)}
                if raw_rel.endswith(".ts") and "@Controller" in src_txt:
                    cm_ts = re.search(r"""@Controller\s*\(\s*(?:['"]([^'"]*)['"])?\s*\)""", src_txt)
                    base_ts = (cm_ts.group(1) or "") if cm_ts else ""
                    eps_t: set[tuple[str, str]] = set()
                    for m_ts in re.finditer(r"""@(Get|Post|Put|Delete|Patch)\s*\(\s*(?:['"]([^'"]*)['"])?\s*\)""", src_txt):
                        p_ts = "/" + "/".join(p.strip("/") for p in (base_ts, m_ts.group(2) or "") if p.strip("/"))
                        eps_t.add((m_ts.group(1).upper(), normalize_url(p_ts, strip_pfxs)))
                    return eps_t
                return set()

            old_eps = _extract_eps_for_file(old_txt)
            if not old_eps:
                continue
            new_eps = _extract_eps_for_file(new_txt)
            removed_eps = sorted(old_eps - new_eps)
            if not removed_eps:
                continue
            new_by_path: dict[str, set[str]] = collections.defaultdict(set)
            for nm, np_u in new_eps:
                new_by_path[np_u].add(nm)
            for rm_verb, rm_path in removed_eps[:8]:
                # Skip if endpoint was cleanly moved to another active controller in the workspace
                if (rm_verb, rm_path) in active_be_routes or ("ANY", rm_path) in active_be_routes:
                    continue
                changed_verbs = sorted(new_by_path.get(rm_path, set()) - {rm_verb})
                for fe_verb, fe_cands, fe_file in fe_call_catalog:
                    raw_fe = fe_file.split(":", 1)[1] if (":" in fe_file and not Path(fe_file).drive) else fe_file
                    if fe_file in changed_set or raw_fe in changed_set:
                        continue
                    matched_fe_path = next((fp_c for fp_c in fe_cands if url_shapes_match(rm_path, fp_c)), "")
                    if not matched_fe_path:
                        continue
                    if fe_verb not in ("ANY", rm_verb):
                        continue
                    change_desc = (
                        f"changed HTTP method of `{rm_path}` from `{rm_verb}` to `{'/'.join(changed_verbs)}`"
                        if changed_verbs
                        else f"deleted or renamed endpoint `{rm_verb} {rm_path}`"
                    )
                    rule11_pairs.add((rel, fe_file))
                    emit(
                        "BREAKING_API_ROUTE_CHANGE",
                        "HIGH",
                        rel,
                        fe_file,
                        f"Backend `{Path(rel).name}` {change_desc}, while frontend consumer `{fe_file}` still calls `{fe_verb} {matched_fe_path}` and was untouched.",
                        {"endpoint": f"{rm_verb} {rm_path}", "newMethods": changed_verbs},
                    )

    # Suppress generic Rule 6B (`FRONTEND_API_CONTRACT_UNSYNCED`) when Rule 11 emitted a precise per-endpoint break for the same pair
    if rule11_pairs:
        findings = [
            f for f in findings
            if not (f["code"] == "FRONTEND_API_CONTRACT_UNSYNCED" and (f["editedFile"], f["missingFile"]) in rule11_pairs)
        ]

    from .brief import find_affected_tests
    diff_seed_ents = [ent for rel in changed_files for ent in file_to_ents.get(rel, ())]
    diff_hop1_ents: set[str] = set()
    diff_tables: set[str] = set()
    for ent in diff_seed_ents:
        for e in out_edges.get(ent, ()):
            if e["target"].startswith("db:table:"):
                diff_tables.add(e["target"][9:])
            elif e["relation"] in ("IMPLEMENTS", "DEPENDS_ON", "CALLS_REPO", "CALLS_REPO_WRITE"):
                diff_hop1_ents.add(e["target"])
        for e in in_edges.get(ent, ()):
            if e["relation"] in ("IMPLEMENTS", "DEPENDS_ON", "CALLS_REPO", "CALLS_REPO_WRITE"):
                diff_hop1_ents.add(e["source"])
    affected_tests = find_affected_tests(
        cg,
        seed_entities=diff_seed_ents,
        seed_files=changed_set,
        hop1_entities=diff_hop1_ents,
        touched_tables=diff_tables,
        limit=8,
    )

    findings.sort(key=lambda f: (0 if f["severity"] == "HIGH" else 1, f["code"], f["editedFile"], f["missingFile"]))
    high_cnt = sum(1 for f in findings if f["severity"] == "HIGH")
    med_cnt = sum(1 for f in findings if f["severity"] != "HIGH")
    result: dict[str, Any] = {
        "schemaVersion": 1,
        "ok": high_cnt == 0,
        "clean": len(findings) == 0,
        "changedFileCount": len(changed_files),
        "changedFiles": changed_files,
        "highCount": high_cnt,
        "mediumCount": med_cnt,
        "suppressedCount": len(acknowledged_findings),
        "findings": findings,
        "acknowledgedFindings": acknowledged_findings,
        "affectedTests": affected_tests,
    }
    result["markdown"] = render_check_diff_markdown(result)
    result["compact"] = render_check_diff_compact(result)
    return result


def render_check_diff_markdown(d: dict[str, Any]) -> str:
    if d.get("changedFileCount", 0) == 0:
        return "# cotouch Post-Edit Diff Check\n- Working tree diff is clean (`0` changed files).\n"
    ack_note = f" (`{d['suppressedCount']}` acknowledged via `cotouch-ack`)" if d.get("suppressedCount") else ""
    if d.get("clean"):
        lines_ok = [
            f"# cotouch Post-Edit Diff Check — PASS (`0` omissions across `{d['changedFileCount']}` edited file(s)){ack_note}",
            f"- **Checked Files**: {', '.join(f'`{f}`' for f in d['changedFiles'][:10])}",
        ]
        if d.get("affectedTests"):
            lines_ok.append("\n## Affected Tests to Run")
            for at in d["affectedTests"][:6]:
                lines_ok.append(f"- [{at['confidence']}] `{at['file']}` ({'; '.join(at.get('reasons') or [])}) → `{at['runHint']}`")
        return "\n".join(lines_ok) + "\n"
    lines = [
        f"# cotouch Post-Edit Diff Check (`{d['highCount']}` High Errors · `{d['mediumCount']}` Co-Change Reminders across `{d['changedFileCount']}` edited file(s)){ack_note}",
    ]
    highs = [f for f in d["findings"] if f["severity"] == "HIGH"]
    meds = [f for f in d["findings"] if f["severity"] != "HIGH"]
    if highs:
        lines.append("\n## Deterministic Cross-Layer Contract Errors (`--strict` Blocks Commit)")
        for f in highs:
            lines.append(f"- **[HIGH · `{f['code']}`]** {f['message']}")
    if meds:
        lines.append("\n## Cross-Channel Co-Change Reminders (Non-Blocking in `--strict` · Suppress with `cotouch-ack: <Target>`)")
        for f in meds[:10]:
            lines.append(f"- **[MEDIUM · `{f['code']}`]** {f['message']}")
    if d.get("affectedTests"):
        lines.append("\n## Affected Tests to Run")
        for at in d["affectedTests"][:6]:
            lines.append(f"- [{at['confidence']}] `{at['file']}` ({'; '.join(at.get('reasons') or [])}) → `{at['runHint']}`")
    return "\n".join(lines) + "\n"


def render_check_diff_compact(d: dict[str, Any], max_items: int = 5) -> str:
    """Ultra-compact output for PostToolUse hooks and pre-commit (0 bytes when clean)."""
    if d.get("clean") or not d.get("findings"):
        return ""
    lines = [f"[cotouch check-diff] {d['highCount']} high / {d['mediumCount']} medium potential omission(s):"]
    for f in d["findings"][:max_items]:
        lines.append(f"  - [{f['severity']} · {f['code']}] {f['message']}")
    rem = len(d["findings"]) - max_items
    if rem > 0:
        lines.append(f"  - (+{rem} more; run `cotouch check-diff` for full list)")
    return "\n".join(lines) + "\n"
