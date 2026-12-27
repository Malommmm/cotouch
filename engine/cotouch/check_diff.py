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

from .adaptive import detect_wl_topological_deviations
from .channels import extract_permission_codes_from_text
from .common import git_changed, git_head, is_git_repo, read_text
from .evolve import (
    compute_posterior_precision,
    evaluate_learned_rules,
    load_learned_rules,
    normalize_repo_rel_path,
    reconcile_rule_telemetry,
)
from .hygiene import flags_file_path, load_flags
from .store import (
    list_all_store_file_nodes,
    load_rule_observations,
    load_rule_telemetry,
    save_rule_observations,
    save_rule_telemetry,
)
from .contracts import (
    _JAVA_PRIMITIVE_TYPES,
    _JVM_PKG_FIELD_LINE_RE,
    _LOMBOK_FIELD_ANNOT_RE,
    _extract_jvm_enum_constants,
    _extract_jvm_fields,
    camel_to_snake,
    snake_to_camel,
    strip_comments_preserve_strings,
)
from .profile import siblings
from .query import run_writers_query
from .scan import is_production_source, is_test_source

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


def _balanced_slice(src: str, open_idx: int, open_ch: str, close_ch: str, limit: int = 24000) -> tuple[str, int] | None:
    """Return `(inner_body, end_exclusive)` for a balanced bracket/brace/paren pair skipping JS strings."""
    if open_idx < 0 or open_idx >= len(src) or src[open_idx] != open_ch:
        return None
    depth = 0
    in_q = ""
    esc = False
    end_lim = min(len(src), open_idx + limit)
    for i in range(open_idx, end_lim):
        ch = src[i]
        if in_q:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = ""
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return src[open_idx + 1 : i], i + 1
    return None


_STORE_SKIP_KEYS = {
    "if", "for", "while", "return", "const", "let", "var", "function", "async", "await",
    "true", "false", "null", "undefined", "this", "super", "new", "try", "catch",
    "switch", "case", "default", "state", "getters", "actions", "persist", "type", "interface",
}


def _extract_js_obj_top_keys(body: str) -> set[str]:
    """Extract top-level property/method/shorthand keys from a JS/TS object literal body."""
    keys: set[str] = set()
    parts: list[str] = []
    cur: list[str] = []
    d_brace = d_brack = d_paren = 0
    in_q = ""
    esc = False
    for ch in body:
        if in_q:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = ""
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            cur.append(ch)
        elif ch == "{":
            d_brace += 1
            cur.append(ch)
        elif ch == "}":
            d_brace = max(0, d_brace - 1)
            cur.append(ch)
        elif ch == "[":
            d_brack += 1
            cur.append(ch)
        elif ch == "]":
            d_brack = max(0, d_brack - 1)
            cur.append(ch)
        elif ch == "(":
            d_paren += 1
            cur.append(ch)
        elif ch == ")":
            d_paren = max(0, d_paren - 1)
            cur.append(ch)
        elif ch == "," and d_brace == 0 and d_brack == 0 and d_paren == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur))
    for seg in parts:
        s = seg.strip()
        if not s or s.startswith("..."):
            continue
        m = re.match(r"^(?:async\s+|get\s+|set\s+)?([a-zA-Z_$][\w$]*)\s*(?:\(|:|,|$)", s)
        if m:
            nm = m.group(1)
            if len(nm) >= 2 and nm not in _STORE_SKIP_KEYS:
                keys.add(nm)
    return keys


def _extract_store_exported_members(src: str) -> set[str]:
    """Extract exported state/getter/action member names from Pinia (Setup or Options) or Zustand store source."""
    if not src.strip():
        return set()
    clean = strip_comments_preserve_strings(src)
    members: set[str] = set()
    # 1. Pinia `defineStore(...)` (Setup Store `return { ... }` OR Options Store `state`/`getters`/`actions`)
    def _second_arg_head(args_s: str) -> str:
        d_b = d_k = d_p = 0
        iq = ""
        es = False
        for i_a, ch_a in enumerate(args_s):
            if iq:
                if es:
                    es = False
                elif ch_a == "\\":
                    es = True
                elif ch_a == iq:
                    iq = ""
                continue
            if ch_a in ("'", '"', "`"):
                iq = ch_a
            elif ch_a == "{":
                d_b += 1
            elif ch_a == "}":
                d_b = max(0, d_b - 1)
            elif ch_a == "[":
                d_k += 1
            elif ch_a == "]":
                d_k = max(0, d_k - 1)
            elif ch_a == "(":
                d_p += 1
            elif ch_a == ")":
                d_p = max(0, d_p - 1)
            elif ch_a == "," and d_b == 0 and d_k == 0 and d_p == 0:
                return args_s[i_a + 1 :].lstrip()
        return args_s.lstrip()

    for dm in re.finditer(r"\bdefineStore\s*\(", clean):
        bal = _balanced_slice(clean, dm.end() - 1, "(", ")")
        if not bal:
            continue
        args_body = bal[0]
        second_arg = _second_arg_head(args_body)
        is_options = second_arg.startswith("{")
        # Setup Store: callback body `() => { ... return { a, b } }` or `function() { ... return { a, b } }`
        setup_m = re.search(r"(?:=>|function\s*(?:[A-Za-z_]\w*)?\s*\([^)]*\))\s*\{", second_arg) if not is_options else None
        if setup_m and not is_options:
            cb_bal = _balanced_slice(second_arg, setup_m.end() - 1, "{", "}")
            if cb_bal:
                cb_body = cb_bal[0]
                # Scan at brace-depth 0 inside setup callback for `return { ... }` or `return ({ ... })`
                depth = 0
                in_q = ""
                esc = False
                i = 0
                n_cb = len(cb_body)
                while i < n_cb:
                    ch = cb_body[i]
                    if in_q:
                        if esc:
                            esc = False
                        elif ch == "\\":
                            esc = True
                        elif ch == in_q:
                            in_q = ""
                        i += 1
                        continue
                    if ch in ("'", '"', "`"):
                        in_q = ch
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth = max(0, depth - 1)
                    elif depth == 0 and cb_body.startswith("return", i) and (i == 0 or not (cb_body[i - 1].isalnum() or cb_body[i - 1] == "_")):
                        rm = re.match(r"return\s*(?:\(\s*)?\{", cb_body[i : i + 32])
                        if rm:
                            r_bal = _balanced_slice(cb_body, i + rm.end() - 1, "{", "}")
                            if r_bal:
                                members.update(_extract_js_obj_top_keys(r_bal[0]))
                                i = r_bal[1]
                                continue
                    i += 1
        # Options Store: `state`, `getters`, `actions`
        if is_options or not members:
            for st_m in re.finditer(r"\bstate\s*(?::\s*(?:\([^)]*\)|[a-zA-Z_]\w*)\s*=>\s*(?:\(\s*)?\{|\(\s*\)\s*\{[\s\S]{0,160}?\breturn\s*(?:\(\s*)?\{)", args_body):
                s_bal = _balanced_slice(args_body, st_m.end() - 1, "{", "}")
                if s_bal:
                    members.update(_extract_js_obj_top_keys(s_bal[0]))
            for sec_m in re.finditer(r"\b(?:getters|actions)\s*:\s*\{", args_body):
                sec_bal = _balanced_slice(args_body, sec_m.end() - 1, "{", "}")
                if sec_bal:
                    members.update(_extract_js_obj_top_keys(sec_bal[0]))
    # 2. Zustand `create<State>()((set, get) => ({ ... }))` and `create((set) => ({ ... }))` (multiline & curried TS safe)
    for zm in re.finditer(r"\b(?:create|createStore)\s*(?:<[^>]{0,200}>)?\s*\(", clean):
        z_bal = _balanced_slice(clean, zm.end() - 1, "(", ")")
        if not z_bal:
            continue
        z_body, z_end = z_bal
        # Support Zustand v4/v5 curried TypeScript `create<MyState>()((set) => ({ ... }))`
        if not z_body.strip():
            nxt_s = clean[z_end : z_end + 40].lstrip()
            if nxt_s.startswith("("):
                off_p = clean.find("(", z_end)
                z_bal2 = _balanced_slice(clean, off_p, "(", ")") if off_p >= 0 else None
                if z_bal2:
                    z_body = z_bal2[0]
        obj_m = re.search(r"=>\s*\(\s*\{|\breturn\s*(?:\(\s*)?\{", z_body)
        if obj_m:
            o_bal = _balanced_slice(z_body, obj_m.end() - 1, "{", "}")
            if o_bal:
                members.update(_extract_js_obj_top_keys(o_bal[0]))
    return members


def _consumer_used_store_members(
    ctxt_raw: str,
    hook_names: set[str],
    candidate_members: list[str],
    is_direct_importer: bool = False,
) -> list[str]:
    """Return subset of `candidate_members` actively referenced via store hook/variable/storeToRefs/mapActions in a consumer file."""
    if not ctxt_raw or not candidate_members:
        return []
    # Strip HTML comments and JS comments while preserving Vue `<template>` expressions
    ctxt = re.sub(r"<!--[\s\S]*?-->", " ", ctxt_raw)
    ctxt = strip_comments_preserve_strings(ctxt)
    active_hooks = [h for h in sorted(hook_names) if h and re.search(rf"\b{re.escape(h)}\b", ctxt)]
    if not active_hooks and not is_direct_importer:
        return []
    store_vars: set[str] = set()
    destructured: set[str] = set()
    for h in active_hooks:
        for vm in re.finditer(rf"\b(?:const|let|var)\s+([a-zA-Z_$][\w$]*)\s*=\s*{re.escape(h)}\s*\(", ctxt):
            store_vars.add(vm.group(1))
        for dm in re.finditer(rf"\{{([^}}]{{1,400}})\}}\s*=\s*(?:storeToRefs\s*\(\s*)?{re.escape(h)}\s*\([^)]*\)", ctxt):
            destructured.update(_extract_js_obj_top_keys(dm.group(1)))
        for mm in re.finditer(rf"\bmap(?:State|Actions|Stores|WritableState)\s*\(\s*{re.escape(h)}\s*,\s*\[([^\]]{{1,400}})\]", ctxt):
            destructured.update(re.findall(r"""['"]([a-zA-Z_$][\w$]*)['"]""", mm.group(1)))
    for sv in sorted(store_vars):
        for dm in re.finditer(rf"\{{([^}}]{{1,400}})\}}\s*=\s*(?:storeToRefs\s*\(\s*{re.escape(sv)}\s*\)|{re.escape(sv)}\b)", ctxt):
            destructured.update(_extract_js_obj_top_keys(dm.group(1)))
    hit: list[str] = []
    for sym in candidate_members:
        if sym in destructured:
            hit.append(sym)
            continue
        if any(re.search(rf"\b{re.escape(sv)}\s*\.\s*{re.escape(sym)}\b", ctxt) for sv in store_vars):
            hit.append(sym)
            continue
        if any(
            re.search(rf"\b{re.escape(h)}\s*\(\s*\)\s*\.\s*{re.escape(sym)}\b", ctxt)
            or re.search(rf"\b{re.escape(h)}\s*\.\s*getState\s*\(\s*\)\s*\.\s*{re.escape(sym)}\b", ctxt)
            or re.search(rf"\b{re.escape(h)}\s*\(\s*(?:\([^)]{{0,120}}\)|[a-zA-Z_$][\w$]*)\s*=>[^;{{}}]{{0,160}}\.\s*{re.escape(sym)}\b", ctxt)
            for h in active_hooks
        ):
            hit.append(sym)
            continue
    return hit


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

    # Reconcile pending learned-rule observations on HEAD advance & sync false-positive flags
    head_sha, _ = git_head(root)
    rule_telemetry = load_rule_telemetry(root)
    pending_obs = load_rule_observations(root)
    fp_path = flags_file_path(root, graph_dir)
    fp_flags = [
        fl for fl in (load_flags(fp_path) if fp_path.is_file() else ())
        if str(fl.get("kind", "")).lower() == "false-positive"
    ]
    if pending_obs or fp_flags:
        changed_by_base: dict[str, set[str]] = {}
        if head_sha and pending_obs:
            for bsha in {str(o.get("baseSha") or "") for o in pending_obs}:
                if not bsha or bsha == head_sha:
                    continue
                prim_diff = git_changed(root, bsha, head_sha)
                if prim_diff is None:
                    continue
                cset: set[str] = {f.replace("\\", "/") for f in prim_diff}
                if sib_map:
                    ts_proc = subprocess.run(
                        ["git", "-C", str(root), "show", "-s", "--format=%at", bsha],
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                    )
                    if ts_proc.returncode == 0 and ts_proc.stdout.strip().isdigit():
                        since_ts = max(0, int(ts_proc.stdout.strip()) - 60)
                        for al_p, scfg_p in sorted(sib_map.items()):
                            if not scfg_p.get("available") or not scfg_p.get("abs"):
                                continue
                            peer_abs = Path(scfg_p["abs"])
                            if not is_git_repo(peer_abs):
                                continue
                            s_proc = subprocess.run(
                                ["git", "-c", "core.quotepath=false", "-C", str(peer_abs),
                                 "log", "--no-merges", "--name-only", f"--since={since_ts}", "--format="],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                            )
                            if s_proc.returncode == 0 and s_proc.stdout:
                                sb_p = str(scfg_p.get("srcBase") or "")
                                for sln in s_proc.stdout.splitlines():
                                    srel = sln.strip()
                                    if srel:
                                        cset.add(normalize_repo_rel_path(srel, al_p, sb_p))
                changed_by_base[bsha] = cset
        updated_tel, remaining_obs = reconcile_rule_telemetry(
            rule_telemetry,
            pending_obs,
            head_sha,
            changed_by_base,
            false_positive_flags=fp_flags,
        )
        if updated_tel != rule_telemetry:
            save_rule_telemetry(root, updated_tel)
        if remaining_obs != pending_obs:
            save_rule_observations(root, remaining_obs)
        rule_telemetry = updated_tel
        pending_obs = remaining_obs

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
        det = details or {}
        if code == "BREAKING_API_ROUTE_CHANGE":
            sub_key = str(det.get("endpoint", ""))
        elif code == "FRONTEND_ENDPOINT_ORPHANED":
            sub_key = str(det.get("newCall", ""))
        elif code in ("SIBLING_OVERRIDE_ASYMMETRY", "SIBLING_IMPL_PATTERN_ASYMMETRY"):
            sub_key = str(det.get("hookMethod") or det.get("patternCall") or "")
        elif code in ("COUPLED_TRIPLET_UNSYNCED", "COUPLED_TRIPLET_READONLY_PEER"):
            sub_key = f"{det.get('tripletId', '')}:{det.get('missingRole', '')}"
        elif code == "SEQUENTIAL_WRITE_VERSION_DRIFT":
            sub_key = f"{det.get('firstEndpoint', '')}->{det.get('secondEndpoint', '')}"
        elif code == "NARROW_CALL_GUARD_SUBSET":
            sub_key = f"{det.get('guardSymbol', '')}->{det.get('targetSymbol', '')}:{det.get('line', '')}"
        elif code in ("LEGACY_STATUS_PREDICATE", "TELEPORT_STATIC_ZINDEX", "DEPRECATED_ENDPOINT_PROJECTION_HINT", "ENUM_DISPATCH_COVERAGE_GAP"):
            sub_key = str(det.get("endpoint") or det.get("line") or det.get("enum") or "")
        elif code == "ENUM_FRONTEND_GATE_UNTOUCHED":
            sub_key = f"{det.get('enum', '')}:{det.get('line', '')}:{det.get('gateKind', '')}"
        elif code in ("JACKSON_FORMAT_DESERIALIZER_CONFLICT", "JACKSON_FORMAT_SERIALIZER_CONFLICT"):
            sub_key = f"{det.get('targetType', '')}:{det.get('handlerClass', '')}:{det.get('field', '')}"
        elif code == "READONLY_SIBLING_LAG_OVERLAP":
            sub_key = f"{det.get('siblingAlias', '')}:{missing_file}"
        elif code == "LEARNED_COCHANGE_RULE":
            sub_key = str(det.get("ruleId", ""))
        elif code == "WL_TOPOLOGICAL_DEVIATION":
            sub_key = f"{det.get('cohortKey', '')}:{det.get('missingFeature', '')}"
        else:
            sub_key = ""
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
            **det,
        }
        file_acks = set((deltas.get(source_file) or {}).get("ackTokens") or ()) | global_ack_tokens
        if file_acks:
            m_path = Path(missing_file)
            match_keys = {
                "all", "*", code.lower(),
                m_path.stem.lower(), m_path.name.lower(), missing_file.lower(),
            }
            for extra_ack_k in (
                "tripletId", "hookMethod", "enum", "guardSymbol", "handlerClass",
                "siblingAlias", "ruleId", "missingFeature", "cohortKey",
            ):
                if det.get(extra_ack_k):
                    match_keys.add(str(det[extra_ack_k]).lower())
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
    # Rule 4: ENUM_CONSUMER_UNTOUCHED & Cross-Language ENUM_FRONTEND_GATE_UNTOUCHED
    # ------------------------------------------------------------------
    from .guards import detect_cross_lang_enum_consumers as _detect_fe_enum_consumers
    for rel, delta in deltas.items():
        if delta["isDeleted"]:
            continue
        enum_nids = [n for n in file_to_ents.get(rel, ()) if (nodes.get(n) or {}).get("role") == "enum"]
        if not enum_nids and rel.endswith(".py") and any("(Enum)" in ln or "Enum):" in ln for ln in read_text(root / rel).splitlines()[:40] if (root / rel).is_file()):
            enum_nids = file_to_ents.get(rel, [])
        if not enum_nids:
            continue
        pat_enum = _JAVA_ENUM_CONST_RE if rel.endswith((".java", ".kt")) else _PY_ENUM_CONST_RE
        added_consts: set[str] = set()
        removed_consts: set[str] = set()
        used_ast_enum_diff = False
        if rel.endswith((".java", ".kt")):
            old_e_txt, cur_e_txt = _load_old_new_file_texts(
                root, sib_map, rel, delta, base_ref=base_ref, staged_only=staged_only
            )
            if old_e_txt and cur_e_txt:
                e_stem = Path(rel).stem
                old_ec = set(_extract_jvm_enum_constants(strip_comments_preserve_strings(old_e_txt), e_stem))
                cur_ec = set(_extract_jvm_enum_constants(strip_comments_preserve_strings(cur_e_txt), e_stem))
                if old_ec or cur_ec:
                    added_consts = cur_ec - old_ec
                    removed_consts = old_ec - cur_ec
                    used_ast_enum_diff = True
        if not used_ast_enum_diff:
            eff_add_enum = [_strip_line_comments_by_ext(rel, ln) for ln in delta.get("effectiveAdded", delta["added"])]
            eff_rem_enum = [_strip_line_comments_by_ext(rel, ln) for ln in delta.get("effectiveRemoved", delta["removed"])]
            added_consts = {m.group(1) for ln in eff_add_enum for m in [pat_enum.match(ln)] if m}
            removed_consts = {m.group(1) for ln in eff_rem_enum for m in [pat_enum.match(ln)] if m}
        added_net = sorted(added_consts - removed_consts)
        removed_net = sorted(removed_consts - added_consts)
        delta_consts = sorted(set(added_net) | set(removed_net))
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
                    {"changedConstants": delta_consts, "consumerKind": "job", "enum": _pretty_ent(enid)},
                )
            if 0 < len(untouched_regular) <= 8:
                for rnid, rfile in untouched_regular[:3]:
                    emit(
                        "ENUM_CONSUMER_UNTOUCHED",
                        "MEDIUM",
                        rel,
                        rfile,
                        f"Enum `{_pretty_ent(enid)}` modified constant(s) `{c_lbl}`; consumer `{_pretty_ent(rnid)}` (`{rfile}`) was untouched.",
                        {"changedConstants": delta_consts, "enum": _pretty_ent(enid)},
                    )
            elif len(untouched_regular) > 8:
                # High-fanout enum: surface high-signal dispatch consumers targeting THIS enum (not unrelated enums)
                en_short = _pretty_ent(enid).rsplit(".", 1)[-1]
                en_const_pool = set((nodes.get(enid) or {}).get("enumConstants") or ()) | set(delta_consts)
                hi_sig = []
                for rnid, rfile in untouched_regular:
                    disps = (nodes.get(rnid) or {}).get("enumDispatches") or ()
                    if any(
                        (str(d.get("enum") or "") == en_short)
                        or (
                            not d.get("enum")
                            and len(set(d.get("constants") or ()) & en_const_pool) >= 2
                        )
                        for d in disps
                    ):
                        hi_sig.append((rnid, rfile))
                for rnid, rfile in hi_sig[:3]:
                    emit(
                        "ENUM_CONSUMER_UNTOUCHED",
                        "MEDIUM",
                        rel,
                        rfile,
                        (
                            f"Enum `{_pretty_ent(enid)}` modified constant(s) `{c_lbl}`; dispatch consumer "
                            f"`{_pretty_ent(rnid)}` (`{rfile}`) was untouched ({len(untouched_regular)} total Java references)."
                        ),
                        {
                            "changedConstants": delta_consts,
                            "enum": _pretty_ent(enid),
                            "consumerKind": "dispatch",
                            "totalUntouchedJavaConsumers": len(untouched_regular),
                        },
                    )

            fe_enum_res = _detect_fe_enum_consumers(
                nodes,
                enid,
                added_consts=added_net,
                removed_consts=removed_net,
                changed_files=changed_set,
                mode="diff",
                limit=8,
            )
            for fe_hit in fe_enum_res["findings"]:
                emit(
                    "ENUM_FRONTEND_GATE_UNTOUCHED",
                    "MEDIUM",
                    rel,
                    fe_hit["frontendFile"],
                    fe_hit["reason"],
                    {
                        "enum": fe_hit["enum"],
                        "changedConstants": delta_consts,
                        "gateKind": fe_hit["gateKind"],
                        "gateName": fe_hit["gateName"],
                        "line": fe_hit["line"],
                        "matchedConstants": fe_hit["matchedConstants"],
                        "track": fe_hit["track"],
                    },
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
    ref_parents_by_stem: dict[str, set[str]] | None = None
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
            #     + Deterministic HIGH `STORE_MEMBER_REMOVED` when exported state/action is deleted while `.vue`/`.ts` consumers still reference it!
            for oe in out_edges.get(enid, ()):
                if oe["relation"] == "MAPS_STORE" and oe["target"].startswith("state:store:"):
                    st_id = oe["target"][12:]
                    st_nid = oe["target"]
                    sq = run_writers_query(graph_dir, prof, st_nid, cg)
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
                    # Check deleted/renamed Pinia or Zustand exported state/getters/actions against all untouched consumers (incl. barrel re-exports)
                    old_st_txt, new_st_txt = _load_old_new_file_texts(root, sib_map, rel, delta, base_ref=base_ref, staged_only=staged_only)
                    if old_st_txt:
                        old_st_members = _extract_store_exported_members(old_st_txt)
                        new_st_members = _extract_store_exported_members(new_st_txt)
                        removed_st_members = sorted(old_st_members - new_st_members)
                        if removed_st_members:
                            hook_names: set[str] = set()
                            st_hook = str((nodes.get(st_nid) or {}).get("hook") or "")
                            if st_hook:
                                hook_names.add(st_hook)
                            for hm in re.finditer(r"\bexport\s+const\s+(use[A-Z]\w*)\s*=", old_st_txt):
                                hook_names.add(hm.group(1))
                            # Candidate consumer nodes: direct READS_STORE/WRITES_STORE + 1-hop & 2-hop FE_IMPORTS (through barrel `stores/index.ts`)
                            cand_consumers: dict[str, bool] = {}  # nid -> is_direct_store_user
                            for ie_s in in_edges.get(st_nid, ()):
                                if ie_s["relation"] in ("READS_STORE", "WRITES_STORE") and ie_s["source"] != enid:
                                    cand_consumers[ie_s["source"]] = True
                            hop1_imps = [
                                ie_i["source"] for ie_i in in_edges.get(enid, ())
                                if ie_i["relation"] in ("FE_IMPORTS", "DEPENDS_ON") and ie_i["source"] != enid
                            ]
                            for h1 in hop1_imps:
                                cand_consumers.setdefault(h1, True)
                                for ie_i2 in in_edges.get(h1, ()):
                                    if ie_i2["relation"] in ("FE_IMPORTS", "DEPENDS_ON") and ie_i2["source"] != enid:
                                        cand_consumers.setdefault(ie_i2["source"], False)
                            emitted_store_breaks = 0
                            for cnid in sorted(cand_consumers):
                                if emitted_store_breaks >= 8:
                                    break
                                cfile = (nodes.get(cnid) or {}).get("file", "")
                                raw_cf = cfile.split(":", 1)[1] if (":" in cfile and not Path(cfile).drive) else cfile
                                if not cfile or cfile in changed_set or raw_cf in changed_set:
                                    continue
                                cfp = _resolve_workspace_file(root, sib_map, cfile)
                                if not cfp.is_file():
                                    continue
                                broken_syms = _consumer_used_store_members(
                                    read_text(cfp),
                                    hook_names,
                                    removed_st_members,
                                    is_direct_importer=cand_consumers[cnid],
                                )
                                if broken_syms:
                                    emitted_store_breaks += 1
                                    emit(
                                        "STORE_MEMBER_REMOVED",
                                        "HIGH",
                                        rel,
                                        cfile,
                                        (
                                            f"Store `{st_id}` (`{rel}`) removed exported state/action `{', '.join(broken_syms[:4])}`, "
                                            f"while consumer `{cfile}` still references it and was untouched."
                                        ),
                                        {"store": st_id, "removedMembers": broken_syms[:8]},
                                    )
            # 6B: Backend Controller route annotation removed/renamed while coupled FE API caller untouched
            if emeta.get("role") == "controller":
                custom_ann_toks = tuple(f"@{nm}" for nm in (cg.get("customControllerAnnotations") or ()))
                route_toks = ("Mapping", "@Get(", "@Post(", "@Put(", "@Delete(", "@Patch(", "@router.", "@app.") + custom_ann_toks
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

            # 6C: Backend DTO/VO/Entity/POJO field removed/renamed (or new @NotNull request field added) while coupled Frontend TS/Vue/React consumer untouched
            if emeta.get("role") in ("vo", "entity", "component") and not enid.startswith("fe:") and (emeta.get("fields") or emeta.get("role") in ("vo", "entity")):
                eff_add_dto = delta.get("effectiveAdded", delta["added"])
                eff_rem_dto = delta.get("effectiveRemoved", delta["removed"])
                rem_dto_fields: set[str] = set()
                add_dto_fields: set[str] = set()
                rem_java_fields: set[str] = set()
                add_java_fields: set[str] = set()
                add_req_fields: set[str] = set()
                if rel.endswith((".java", ".kt")):
                    known_ent_fields = {str(f.get("name") or "") for f in (emeta.get("fields") or ()) if isinstance(f, dict)}
                    old_dto_txt, cur_dto_txt = _load_old_new_file_texts(
                        root, sib_map, rel, delta, base_ref=base_ref, staged_only=staged_only
                    )
                    if not cur_dto_txt:
                        cur_dto_path = _resolve_workspace_file(root, sib_map, rel)
                        cur_dto_txt = read_text(cur_dto_path) if cur_dto_path.is_file() else ""
                    is_lombok_add = bool(cur_dto_txt and _LOMBOK_FIELD_ANNOT_RE.search(cur_dto_txt))
                    is_lombok_rem = bool(
                        (old_dto_txt and _LOMBOK_FIELD_ANNOT_RE.search(old_dto_txt)) or is_lombok_add
                    )
                    add_pkg_names: set[str] | None = None
                    if is_lombok_add and cur_dto_txt:
                        cur_extracted = {
                            str(f.get("name") or "")
                            for f in _extract_jvm_fields(strip_comments_preserve_strings(cur_dto_txt), None)
                            if f.get("name")
                        }
                        if cur_extracted:
                            add_pkg_names = cur_extracted
                    rem_pkg_names: set[str] | None = None
                    if is_lombok_rem and old_dto_txt:
                        old_extracted = {
                            str(f.get("name") or "")
                            for f in _extract_jvm_fields(strip_comments_preserve_strings(old_dto_txt), None)
                            if f.get("name")
                        }
                        if old_extracted:
                            rem_pkg_names = old_extracted | known_ent_fields

                    def _match_java_field_line(cln: str, allow_pkg: bool, allowed_pkg_names: set[str] | None = None) -> re.Match[str] | None:
                        fm_m = _JAVA_FIELD_ADD_RE.match(cln)
                        if fm_m:
                            return fm_m
                        if allow_pkg:
                            lhs_m = cln.split("=", 1)[0]
                            if "(" not in lhs_m and "static " not in lhs_m:
                                cand_m = _JVM_PKG_FIELD_LINE_RE.match(cln)
                                if cand_m:
                                    c_t = cand_m.group(1).strip()
                                    base_t = c_t.split("<", 1)[0].split("[", 1)[0].rsplit(".", 1)[-1].strip()
                                    if base_t and (base_t[0].isupper() or base_t in _JAVA_PRIMITIVE_TYPES):
                                        if allowed_pkg_names is None or cand_m.group(2) in allowed_pkg_names:
                                            return cand_m
                        return None

                    req_pending = False
                    json_pending: str | None = None
                    for ln in eff_add_dto:
                        clean_ln = _strip_line_comments_by_ext(rel, ln)
                        if re.search(r"@(?:[\w.]+\.)?(?:NotNull|NotBlank|NotEmpty|NonNull)\b", clean_ln):
                            req_pending = True
                        jm_a = re.search(r'@(?:[\w.]+\.)?(?:JsonProperty|SerializedName)\s*\(\s*(?:value\s*=\s*)?"([A-Za-z0-9_.-]+)"', clean_ln)
                        if jm_a:
                            json_pending = jm_a.group(1)
                        fm_a = _match_java_field_line(clean_ln, is_lombok_add, add_pkg_names)
                        if fm_a:
                            raw_fn_a = fm_a.group(2)
                            fn_a = json_pending or raw_fn_a
                            if raw_fn_a not in ("serialVersionUID", "log", "logger", "LOG"):
                                add_java_fields.add(raw_fn_a)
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
                        fm_r = _match_java_field_line(clean_ln, is_lombok_rem, rem_pkg_names)
                        if fm_r:
                            raw_fn_r = fm_r.group(2)
                            fn_r = json_rem_pending or raw_fn_r
                            if raw_fn_r not in ("serialVersionUID", "log", "logger", "LOG"):
                                rem_java_fields.add(raw_fn_r)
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
                removed_java_only = (rem_java_fields - add_java_fields) | removed_only
                added_req_only = add_req_fields - rem_dto_fields
                if removed_only or removed_java_only or added_req_only:
                    # 6C-0: MapStruct `@Mapping(source="...", target="...")` source/target field removal check (deterministic compile-time break)
                    if removed_java_only:
                        enid_stem = enid.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
                        for ie_cv in in_edges.get(enid, ()):
                            if ie_cv["relation"] != "CONVERTS_TYPE":
                                continue
                            cv_nid = ie_cv["source"]
                            cv_meta = nodes.get(cv_nid) or {}
                            cv_file = cv_meta.get("file", "")
                            cv_raw = cv_file.split(":", 1)[1] if (":" in cv_file and not Path(cv_file).drive) else cv_file
                            cv_specs = cv_meta.get("mappingSpecs") or [
                                {"source": str(s), "target": str(t), "sourceTypes": [], "targetTypes": []}
                                for s, t in (cv_meta.get("mappings") or ())
                            ]
                            if not cv_file or not cv_specs:
                                continue
                            broken_maps: list[tuple[str, str]] = []
                            for sp in cv_specs:
                                s_str, t_str = str(sp.get("source") or ""), str(sp.get("target") or "")
                                src_ts = set(sp.get("sourceTypes") or ())
                                tgt_ts = set(sp.get("targetTypes") or ())
                                segs_s = set(s_str.split(".")) | {s_str}
                                segs_t = set(t_str.split(".")) | {t_str}
                                is_src_match = (enid_stem in src_ts) or (not src_ts and not tgt_ts)
                                is_tgt_match = (enid_stem in tgt_ts)
                                if is_src_match and (segs_s & removed_java_only):
                                    broken_maps.append((s_str, t_str))
                                elif is_tgt_match and (segs_t & removed_java_only):
                                    broken_maps.append((s_str, t_str))
                            if not broken_maps:
                                continue
                            # Trace downstream target VOs & frontend consumers through this converter
                            ds_vos: list[str] = []
                            ds_apis: set[str] = set()
                            for oe_cv in out_edges.get(cv_nid, ()):
                                if oe_cv["relation"] == "CONVERTS_TYPE" and oe_cv["target"] != enid:
                                    t_vo = oe_cv["target"]
                                    if (nodes.get(t_vo) or {}).get("role") == "vo":
                                        ds_vos.append(_pretty_ent(t_vo))
                                        for ie_vo in in_edges.get(t_vo, ()):
                                            if ie_vo["source"].startswith("api:") and ie_vo["relation"] == "RETURNS_DTO":
                                                ds_apis.add(ie_vo["source"])
                            ds_fe_files = sorted({
                                (nodes.get(ce["source"]) or {}).get("file", "")
                                for a_n in ds_apis
                                for ce in in_edges.get(a_n, ())
                                if ce["relation"] == "CALLS_HTTP" and (nodes.get(ce["source"]) or {}).get("file")
                            })
                            if cv_file not in changed_set and cv_raw not in changed_set:
                                m_desc = ", ".join(f"{s}->{t}" for s, t in broken_maps[:4])
                                ds_hint = ""
                                if ds_vos:
                                    ds_hint += f" (maps into `{', '.join(sorted(set(ds_vos))[:3])}`"
                                    if ds_fe_files:
                                        ds_hint += f" -> frontend `{', '.join(ds_fe_files[:2])}`"
                                    ds_hint += ")"
                                emit(
                                    "MAPSTRUCT_MAPPING_BROKEN",
                                    "HIGH",
                                    rel,
                                    cv_file,
                                    (
                                        f"Model `{_pretty_ent(enid)}` (`{rel}`) removed/renamed field(s) used by MapStruct "
                                        f"`@Mapping` `{m_desc}` in `{_pretty_ent(cv_nid)}` (`{cv_file}`){ds_hint}, while converter was untouched."
                                    ),
                                    {
                                        "brokenMappings": [{"source": s, "target": t} for s, t in broken_maps],
                                        "downstreamVos": sorted(set(ds_vos)),
                                        "downstreamFrontendFiles": ds_fe_files,
                                    },
                                )

                    # Collect endpoints returning or accepting `enid` or any ancestor/container VO up to 6 hops (inheritance + deep nesting)
                    dto_family: set[str] = {enid}
                    fam_frontier: list[tuple[str, int]] = [(enid, 0)]
                    if ref_parents_by_stem is None:
                        ref_parents_by_stem = collections.defaultdict(set)
                        for cand_dn, cand_dm in nodes.items():
                            if cand_dn.startswith("fe:") or cand_dm.get("role") not in ("vo", "entity", "component"):
                                continue
                            for f_c in (cand_dm.get("fields") or ()):
                                if isinstance(f_c, dict):
                                    for rt_c in (f_c.get("refTypes") or ()):
                                        ref_parents_by_stem[str(rt_c)].add(cand_dn)
                    while fam_frontier:
                        cur_d, f_depth = fam_frontier.pop(0)
                        if f_depth >= 6:
                            continue
                        next_parents: set[str] = set()
                        for sub_e in in_edges.get(cur_d, ()):
                            if sub_e["relation"] in ("IMPLEMENTS", "USES_CONTRACT", "USES_ENTITY") and (nodes.get(sub_e["source"]) or {}).get("role") in ("vo", "entity", "component"):
                                next_parents.add(sub_e["source"])
                        cur_stem = cur_d.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
                        cur_file_d = str((nodes.get(cur_d) or {}).get("file") or "")
                        cur_mod_d = cur_file_d.split("/src/", 1)[0] if "/src/" in cur_file_d else ""
                        stem_cands = ref_parents_by_stem.get(cur_stem, set())
                        if cur_mod_d and len(stem_cands) > 1:
                            same_mod_p = {p for p in stem_cands if str((nodes.get(p) or {}).get("file") or "").startswith(cur_mod_d + "/")}
                            next_parents.update(same_mod_p or stem_cands)
                        else:
                            next_parents.update(stem_cands)
                        for np_d in next_parents:
                            if np_d not in dto_family:
                                dto_family.add(np_d)
                                fam_frontier.append((np_d, f_depth + 1))

                    resp_apis = {
                        ie["source"]
                        for d_nid in dto_family
                        for ie in in_edges.get(d_nid, ())
                        if ie["source"].startswith("api:") and ie["relation"] == "RETURNS_DTO"
                    }
                    exact_resp_apis = {
                        ie["source"]
                        for d_nid in dto_family
                        for ie in in_edges.get(d_nid, ())
                        if ie["source"].startswith("api:") and ie["relation"] == "RETURNS_DTO" and ie.get("confidence") != "INFERRED"
                    }
                    req_apis = {
                        ie["source"]
                        for d_nid in dto_family
                        for ie in in_edges.get(d_nid, ())
                        if ie["source"].startswith("api:") and ie["relation"] == "ACCEPTS_DTO"
                    }

                    def _trace_coupled_fe_consumers(api_set: set[str]) -> list[tuple[str, str, list[str], list[str], bool]]:
                        """Return `(fe_nid, via_api, edge_resp_dtos, edge_all_dtos, is_api_client)` walking 2 hops upstream (`api -> composable -> view`)."""
                        hits_fe: list[tuple[str, str, list[str], list[str], bool]] = []
                        seen_fe: set[tuple[str, str]] = set()
                        for api_n in sorted(api_set):
                            for ce in in_edges.get(api_n, ()):
                                if ce["relation"] != "CALLS_HTTP":
                                    continue
                                fc = ce["source"]
                                call_fns = set(ce.get("symbols") or ())
                                edge_rdtos = [str(x) for x in (ce.get("responseDtoTypes") or ()) if x]
                                edge_all_dtos = [str(x) for x in (ce.get("dtoTypes") or ()) if x]
                                if (fc, api_n) not in seen_fe:
                                    seen_fe.add((fc, api_n))
                                    hits_fe.append((fc, api_n, edge_rdtos, edge_all_dtos, True))
                                # Walk 2 hops upstream from API client (`api.ts <- composable.ts <- Page.vue`)
                                up_q: list[tuple[str, int]] = [(fc, 0)]
                                up_seen: set[str] = {fc}
                                while up_q:
                                    cur_u, ud = up_q.pop(0)
                                    if ud >= 2:
                                        continue
                                    for vie in in_edges.get(cur_u, ()):
                                        if vie["relation"] not in ("FE_IMPORTS", "DEPENDS_ON"):
                                            continue
                                        imp_syms = set(vie.get("symbols") or ())
                                        if ud == 0 and call_fns and imp_syms and "*" not in imp_syms and not (call_fns & imp_syms):
                                            continue
                                        vn = vie["source"]
                                        if vn in up_seen:
                                            continue
                                        up_seen.add(vn)
                                        up_q.append((vn, ud + 1))
                                        if (vn, api_n) not in seen_fe:
                                            seen_fe.add((vn, api_n))
                                            hits_fe.append((vn, api_n, [], [], False))
                        return hits_fe

                    def _collect_scoped_ts_fields(client_nid: str, root_type_names: list[str]) -> dict[str, set[str]]:
                        """Collect `ts_file -> field_names` reachable from `root_type_names` (first-seen owner wins per BFS distance; up to 7 import hops & 6 nested hops)."""
                        if not root_type_names:
                            return {}
                        owners_to_objs: dict[str, list[tuple[str, dict[str, Any]]]] = {}
                        bfs_q: list[tuple[str, int]] = [(client_nid, 0)]
                        bfs_seen: set[str] = {client_nid}
                        while bfs_q:
                            cn, cd = bfs_q.pop(0)
                            cm = nodes.get(cn) or {}
                            cf = str(cm.get("file") or "")
                            per_file: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
                            for fo in (cm.get("fields") or ()):
                                if isinstance(fo, dict) and fo.get("owner") and fo.get("name"):
                                    per_file[str(fo["owner"])].append((cf, fo))
                            for own_k, pairs in per_file.items():
                                if own_k not in owners_to_objs:
                                    owners_to_objs[own_k] = pairs
                            if cd >= 7:
                                continue
                            for oe_t in out_edges.get(cn, ()):
                                if oe_t["relation"] in ("FE_IMPORTS", "DEPENDS_ON"):
                                    tn = oe_t["target"]
                                    if tn not in bfs_seen:
                                        bfs_seen.add(tn)
                                        bfs_q.append((tn, cd + 1))
                        by_file: dict[str, set[str]] = collections.defaultdict(set)
                        t_q: list[tuple[str, int]] = [(rn, 0) for rn in root_type_names if rn in owners_to_objs]
                        t_seen: set[str] = set()
                        while t_q:
                            tnm, td = t_q.pop(0)
                            if tnm in t_seen or td > 6:
                                continue
                            t_seen.add(tnm)
                            for cf, fo in owners_to_objs.get(tnm, ()):
                                if cf and fo.get("name"):
                                    by_file[cf].add(str(fo["name"]))
                                for r_sub in (fo.get("refTypes") or ()):
                                    if r_sub in owners_to_objs and r_sub not in t_seen:
                                        t_q.append((r_sub, td + 1))
                        return by_file

                    if removed_only and resp_apis:
                        for fnid, via_api, edge_rdtos, _, is_api_cli in _trace_coupled_fe_consumers(resp_apis):
                            resp_sev = "HIGH" if via_api in exact_resp_apis else "MEDIUM"
                            fmeta = nodes.get(fnid) or {}
                            ffile = fmeta.get("file", "")
                            raw_ff = ffile.split(":", 1)[1] if (":" in ffile and not Path(ffile).drive) else ffile
                            if not ffile:
                                continue
                            scoped_by_file = _collect_scoped_ts_fields(fnid, edge_rdtos) if (is_api_cli and edge_rdtos) else {}
                            if scoped_by_file:
                                for tf_path, tf_fields in sorted(scoped_by_file.items()):
                                    raw_tf = tf_path.split(":", 1)[1] if (":" in tf_path and not Path(tf_path).drive) else tf_path
                                    if tf_path in changed_set or raw_tf in changed_set:
                                        continue
                                    broken_f_sc = sorted(
                                        rf for rf in removed_only
                                        if rf in tf_fields or snake_to_camel(rf) in tf_fields or camel_to_snake(rf) in tf_fields
                                    )
                                    if broken_f_sc:
                                        emit(
                                            "FRONTEND_DTO_FIELD_UNSYNCED",
                                            resp_sev,
                                            rel,
                                            tf_path,
                                            (
                                                f"Backend DTO `{_pretty_ent(enid)}` (`{rel}`) removed/renamed field(s) `{', '.join(broken_f_sc[:4])}` "
                                                f"(exposed via `{via_api[4:]}`), while coupled frontend type `{tf_path}` still references `{', '.join(broken_f_sc[:4])}` and was untouched."
                                            ),
                                            {"endpoint": via_api[4:], "brokenFields": broken_f_sc},
                                        )
                                continue
                            if ffile in changed_set or raw_ff in changed_set:
                                continue
                            fe_refs = set(fmeta.get("uiFields") or ()) | {f["name"] for f in (fmeta.get("fields") or ())}
                            broken_fields = sorted(
                                rf for rf in removed_only
                                if rf in fe_refs or snake_to_camel(rf) in fe_refs or camel_to_snake(rf) in fe_refs
                            )
                            if broken_fields:
                                emit(
                                    "FRONTEND_DTO_FIELD_UNSYNCED",
                                    resp_sev,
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
                        for fnid, via_api, edge_rdtos, edge_all_dtos, is_api_cli in _trace_coupled_fe_consumers(write_req_apis):
                            fmeta = nodes.get(fnid) or {}
                            ffile = fmeta.get("file", "")
                            raw_ff = ffile.split(":", 1)[1] if (":" in ffile and not Path(ffile).drive) else ffile
                            if not ffile:
                                continue
                            req_dto_cands = [d for d in edge_all_dtos if d not in edge_rdtos] or edge_all_dtos
                            scoped_req = _collect_scoped_ts_fields(fnid, req_dto_cands) if (is_api_cli and req_dto_cands) else {}
                            if scoped_req:
                                for tf_path, tf_fields in sorted(scoped_req.items()):
                                    raw_tf = tf_path.split(":", 1)[1] if (":" in tf_path and not Path(tf_path).drive) else tf_path
                                    if tf_path in changed_set or raw_tf in changed_set:
                                        continue
                                    missing_req_sc = sorted(
                                        af for af in added_req_only
                                        if af not in tf_fields and snake_to_camel(af) not in tf_fields
                                    )
                                    if missing_req_sc:
                                        emit(
                                            "FRONTEND_DTO_FIELD_UNSYNCED",
                                            "HIGH",
                                            rel,
                                            tf_path,
                                            (
                                                f"Backend request DTO `{_pretty_ent(enid)}` (`{rel}`) added required field(s) `{', '.join(missing_req_sc[:4])}` "
                                                f"on `{via_api[4:]}`, while coupled frontend request type `{tf_path}` does not send `{', '.join(missing_req_sc[:4])}` and was untouched."
                                            ),
                                            {"endpoint": via_api[4:], "missingRequiredFields": missing_req_sc},
                                        )
                                continue
                            if fmeta.get("role") not in ("fe_view", "fe_store") and not (fmeta.get("fields")):
                                continue
                            if ffile in changed_set or raw_ff in changed_set:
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
                elif oe["relation"] in ("CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE") and tgt_v.startswith("cache:"):
                    ckey = tgt_v[6:]
                    comp_rels = ("EVICTS_KEY", "WRITES_STORAGE") if oe["relation"] == "CACHES_KEY" else ("CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE")
                    peers = sorted({
                        ie["source"] for ie in in_edges.get(tgt_v, ())
                        if ie["relation"] in comp_rels and ie["source"] != enid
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
                                    f"`{_pretty_ent(enid)}` (`{rel}`) modified cache/storage logic on key `{ckey}`, while coupled reader/writer `{_pretty_ent(pnid)}` (`{pfile}`) was untouched.",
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
    from .scan import _spring_context_path_for_file, normalize_url, parse_spring_controller, url_shapes_match
    strip_pfxs = prof.get("frontendUrlStripPrefixes", [])
    spring_ctx_paths = cg.get("springContextPaths") or {}
    router_mount_pfxs = cg.get("routerMountPrefixes") or {}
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
        _custom_ctrl_markers = tuple(f"@{nm}" for nm in (cg.get("customControllerAnnotations") or ()))
        _route_annot_markers = (
            "Mapping", "@Get(", "@Post(", "@Put(", "@Delete(", "@Patch(",
            ".get(", ".post(", ".put(", ".delete(", ".patch(",
            ".GET(", ".POST(", ".PUT(", ".DELETE(", ".PATCH(", ".Handle(", ".HandleFunc(", ".Group(",
        ) + _custom_ctrl_markers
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
                        custom_anns = cg.get("customControllerAnnotations") or {}
                        ctx_pfx = _spring_context_path_for_file(rel, spring_ctx_paths)
                        res_eps: set[tuple[str, str]] = set()
                        for ep in parse_spring_controller(src_txt, raw_rel, custom_ctrl_anns=custom_anns):
                            raw_ep_p = ep["path"]
                            if ctx_pfx and not raw_ep_p.startswith(ctx_pfx + "/") and raw_ep_p != ctx_pfx:
                                raw_ep_p = ctx_pfx.rstrip("/") + "/" + raw_ep_p.lstrip("/")
                            res_eps.add((ep["method"].upper(), normalize_url(raw_ep_p, strip_pfxs)))
                        return res_eps
                    except (ValueError, AttributeError):
                        return set()
                if raw_rel.endswith(".py"):
                    from .contracts import analyze_python_file
                    py_mounts = list(router_mount_pfxs.get(rel) or ())
                    res_py: set[tuple[str, str]] = set()
                    for ep in (analyze_python_file(src_txt, raw_rel).get("endpoints") or ()):
                        raw_p = ep["path"]
                        if py_mounts:
                            for mp_p in py_mounts:
                                full_p = raw_p if (raw_p == mp_p or raw_p.startswith(mp_p + "/")) else (mp_p.rstrip("/") + "/" + raw_p.lstrip("/"))
                                res_py.add((ep["method"].upper(), normalize_url(full_p, strip_pfxs)))
                        else:
                            res_py.add((ep["method"].upper(), normalize_url(raw_p, strip_pfxs)))
                    return res_py
                if raw_rel.endswith(".go"):
                    from .gateway import parse_go_routes_with_groups
                    go_mounts = list(router_mount_pfxs.get(rel) or ())
                    res_go: set[tuple[str, str]] = set()
                    for ep in parse_go_routes_with_groups(src_txt, raw_rel, Path(raw_rel).stem):
                        raw_p = ep["path"]
                        if go_mounts:
                            for mp_g in go_mounts:
                                full_p = raw_p if (raw_p == mp_g or raw_p.startswith(mp_g + "/")) else (mp_g.rstrip("/") + "/" + raw_p.lstrip("/"))
                                res_go.add((ep["method"].upper(), normalize_url(full_p, strip_pfxs)))
                        else:
                            res_go.add((ep["method"].upper(), normalize_url(raw_p, strip_pfxs)))
                    return res_go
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

    # ------------------------------------------------------------------
    # Rule 11b: FRONTEND_ENDPOINT_ORPHANED (Symmetric guard: frontend edited a matched API URL/verb into a 404/405 orphan)
    # ------------------------------------------------------------------
    # Build complete catalog of currently active backend endpoints (exact + stripped paths + controller file)
    active_be_full: list[tuple[str, str, str, str]] = []  # (method, norm_exact, norm_stripped, be_file)
    for e in edges:
        if e.get("relation") == "HANDLED_BY" and e["source"].startswith("api:"):
            ameta = nodes.get(e["source"]) or {}
            am = str(ameta.get("method", "ANY")).upper()
            raw_ap = str(ameta.get("path", e["source"].split(" ", 1)[-1]))
            be_f = str((nodes.get(e["target"]) or {}).get("file") or ameta.get("file") or "")
            active_be_full.append((am, normalize_url(raw_ap, []), normalize_url(raw_ap, strip_pfxs), be_f))

    if active_be_full:
        from .contracts import analyze_ts_file as _analyze_ts_for_diff
        from .gateway import prefix_families_compatible as _pfx_compat
        from .gateway import rewrite_url_candidates_rich as _rw_cands_rich

        gw_rws = list(cg.get("gatewayRewrites") or ())
        fe_exts = (".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue")
        extra_fe_helpers = prof.get("frontendRequestHelpers") if isinstance(prof.get("frontendRequestHelpers"), dict) else None
        _fe_static_exts = (".png", ".jpg", ".jpeg", ".svg", ".gif", ".ico", ".css", ".js", ".json", ".woff", ".woff2", ".html")

        def _match_fe_call_to_be(
            verb: str, raw_u: str, caller_repo: str, caller_file: str
        ) -> tuple[bool, str, str, set[str]]:
            """Return `(matched_exact_verb, matched_be_label, matched_be_file, allowed_verbs_on_path)`."""
            low_u = (raw_u or "").strip().lower()
            if (
                not low_u
                or low_u.startswith(("http://", "https://", "//", "ws://", "wss://"))
                or low_u.endswith(_fe_static_exts)
                or len(normalize_url(raw_u, strip_pfxs)) <= 2
            ):
                return True, "", "", set()  # Ignore external/asset/trivial strings (0 FP)
            rcands = _rw_cands_rich(
                raw_u, gw_rws, strip_pfxs, normalize_url,
                caller_repo=caller_repo, caller_file=caller_file,
            )
            path_verbs: set[str] = set()
            path_be_file = ""
            # Tier 1: exact / gateway-or-baseURL-rewritten path against backend exact normPath
            for cand_norm, rw_lbl, _hints, is_s in rcands:
                if is_s:
                    continue
                for be_m, be_exact, _be_strip, be_f in active_be_full:
                    if cand_norm == be_exact or url_shapes_match(cand_norm, be_exact):
                        path_verbs.add(be_m)
                        if not path_be_file and be_f:
                            path_be_file = be_f
                        if verb == "ANY" or be_m in (verb, "ANY"):
                            return True, f"{be_m} {be_exact}", be_f, path_verbs
            # Tier 2: stripped-prefix fallback (mirrors scan.py: handles backend `/api/v1/...` called as `/...` when FE baseURL isn't statically parsed)
            for cand_norm, rw_lbl, _hints, _is_s in rcands:
                for be_m, be_exact, be_strip, be_f in active_be_full:
                    if not _pfx_compat(raw_u, be_exact, via_rewrite=rw_lbl):
                        continue
                    if cand_norm == be_strip or url_shapes_match(cand_norm, be_strip):
                        path_verbs.add(be_m)
                        if not path_be_file and be_f:
                            path_be_file = be_f
                        if verb == "ANY" or be_m in (verb, "ANY"):
                            return True, f"{be_m} {be_exact}", be_f, path_verbs
            return False, "", path_be_file, path_verbs

        for rel, delta in deltas.items():
            if delta.get("isDeleted") or not rel.endswith(fe_exts):
                continue
            eff_changed = delta.get("effectiveAdded", delta["added"]) + delta.get("effectiveRemoved", delta["removed"])
            if not any("/" in ln for ln in eff_changed):
                continue
            old_fe_txt, new_fe_txt = _load_old_new_file_texts(
                root, sib_map, rel, delta, base_ref=base_ref, staged_only=staged_only
            )
            if not old_fe_txt or not new_fe_txt:
                continue
            if ":" in rel and not Path(rel).drive:
                c_repo, c_sub = rel.split(":", 1)
                raw_sib = delta.get("rawSiblingRel") or ""
                c_file = raw_sib.split(":", 1)[1] if ":" in raw_sib else c_sub
            else:
                c_repo, c_file = "", rel
            if c_file.lower().endswith(".d.ts") or is_test_source(c_file):
                continue
            old_calls = (_analyze_ts_for_diff(old_fe_txt, c_file, set(), has_routes=False, extra_http_helpers=extra_fe_helpers).get("httpCalls") or [])
            new_calls = (_analyze_ts_for_diff(new_fe_txt, c_file, set(), has_routes=False, extra_http_helpers=extra_fe_helpers).get("httpCalls") or [])
            if not old_calls or not new_calls:
                continue

            old_sigs = {(str(c.get("verb") or "ANY").upper(), normalize_url(str(c.get("raw") or ""), [])) for c in old_calls}
            new_sigs = {(str(c.get("verb") or "ANY").upper(), normalize_url(str(c.get("raw") or ""), [])) for c in new_calls}

            # Only consider previously-matched calls that disappeared AND newly-introduced calls that now fail to match any backend endpoint
            removed_matched: list[tuple[dict[str, Any], str, str]] = []
            for oc in old_calls:
                ov = str(oc.get("verb") or "ANY").upper()
                oraw = str(oc.get("raw") or "")
                if (ov, normalize_url(oraw, [])) in new_sigs:
                    continue
                ok_m, be_lbl, be_f, _ = _match_fe_call_to_be(ov, oraw, c_repo, c_file)
                if ok_m and be_lbl:
                    removed_matched.append((oc, be_lbl, be_f))
            if not removed_matched:
                continue

            for nc in new_calls:
                nv = str(nc.get("verb") or "ANY").upper()
                nraw = str(nc.get("raw") or "")
                if (nv, normalize_url(nraw, [])) in old_sigs:
                    continue
                ok_new, _, path_be_f, path_verbs = _match_fe_call_to_be(nv, nraw, c_repo, c_file)
                if ok_new:
                    continue
                # Pair with the matching removed call (same enclosing function first, else first removed matched call in this file)
                nfn = str(nc.get("fnName") or "")
                paired = next((x for x in removed_matched if nfn and str(x[0].get("fnName") or "") == nfn), removed_matched[0])
                p_oc, p_be_lbl, p_be_f = paired
                target_be_f = path_be_f or p_be_f or rel
                if path_verbs:
                    reason_s = f"HTTP method `{nv}` is not served on `{nraw}` (backend only exposes `{'/'.join(sorted(path_verbs))}`)"
                else:
                    reason_s = f"`{nv} {nraw}` matches no active backend endpoint (404 orphan)"
                emit(
                    "FRONTEND_ENDPOINT_ORPHANED",
                    "HIGH",
                    rel,
                    target_be_f,
                    (
                        f"Frontend `{Path(rel).name}` changed HTTP call from `{p_oc.get('verb', 'ANY')} {p_oc.get('raw', '')}` "
                        f"(previously matched `{p_be_lbl}` in `{target_be_f}`) to `{nv} {nraw}`, but {reason_s}."
                    ),
                    {
                        "oldCall": f"{p_oc.get('verb', 'ANY')} {p_oc.get('raw', '')}",
                        "newCall": f"{nv} {nraw}",
                        "previousEndpoint": p_be_lbl,
                        "allowedMethods": sorted(path_verbs),
                    },
                )

    # ------------------------------------------------------------------
    # Rule 12: XML_INCLUDE_COLUMN_UNSYNCED (Shared MyBatis `<sql id="...">` fragment changed/removed columns included by other XMLs)
    # ------------------------------------------------------------------
    _xml_sql_frag_re = re.compile(r'<sql\b[^>]*\bid\s*=\s*["\']([^"\']+)["\'][^>]*>([\s\S]*?)</sql>', re.I)
    _xml_ident_re = re.compile(r"\b([a-z][a-z0-9_]{1,})\b")
    _xml_sql_kw_skip = {
        "select", "from", "where", "and", "or", "as", "on", "in", "is", "not", "null", "true", "false",
        "join", "left", "right", "inner", "outer", "group", "order", "by", "having", "limit", "offset",
        "distinct", "case", "when", "then", "else", "end", "asc", "desc", "set", "values", "into",
        "update", "insert", "delete", "if", "test", "trim", "prefix", "suffix", "include", "refid",
        "choose", "otherwise", "foreach", "collection", "item", "separator", "open", "close",
    }
    for rel, delta in deltas.items():
        if delta["isDeleted"] or not rel.endswith(".xml"):
            continue
        xml_nids = [n for n in file_to_ents.get(rel, ()) if n.startswith("be:xml:")]
        if not xml_nids:
            continue
        # Resolve repo_dir & raw_rel for comparing `<sql id="...">` bodies before vs after (strictly scoped to included fragments!)
        repo_dir_x = root
        raw_rel_x = rel
        if ":" in rel and not Path(rel).drive:
            al_x, sub_x = rel.split(":", 1)
            scfg_x = sib_map.get(al_x)
            if not scfg_x or not scfg_x.get("available"):
                continue
            repo_dir_x = scfg_x["abs"]
            raw_sib_x = delta.get("rawSiblingRel") or ""
            raw_rel_x = raw_sib_x.split(":", 1)[1] if ":" in raw_sib_x else sub_x
        if not (repo_dir_x / ".git").exists():
            continue
        ref_base_x = (base_ref.split("..", 1)[0] if ".." in base_ref else base_ref) or "HEAD"
        try:
            cp_old_x = subprocess.run(
                ["git", "-C", str(repo_dir_x), "show", f"{ref_base_x}:{raw_rel_x}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
            )
        except (OSError, subprocess.SubprocessError):
            cp_old_x = None
        if not cp_old_x or cp_old_x.returncode != 0 or not cp_old_x.stdout:
            continue
        old_xml_txt = re.sub(r"<!--[\s\S]*?-->", " ", cp_old_x.stdout)
        if staged_only:
            try:
                cp_new_x = subprocess.run(
                    ["git", "-C", str(repo_dir_x), "show", f":{raw_rel_x}"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
                )
                new_xml_raw = cp_new_x.stdout if (cp_new_x and cp_new_x.returncode == 0) else ""
            except (OSError, subprocess.SubprocessError):
                new_xml_raw = ""
        else:
            cur_xp = repo_dir_x / raw_rel_x
            new_xml_raw = read_text(cur_xp) if cur_xp.is_file() else ""
        new_xml_txt = re.sub(r"<!--[\s\S]*?-->", " ", new_xml_raw)
        old_frags_x = {m.group(1).strip(): m.group(2) for m in _xml_sql_frag_re.finditer(old_xml_txt)}
        new_frags_x = {m.group(1).strip(): m.group(2) for m in _xml_sql_frag_re.finditer(new_xml_txt)}

        def _frag_col_tokens(body_s: str) -> set[str]:
            plain = re.sub(r"<[^>]+>|[#$]\{[^}]+\}", " ", body_s).lower()
            return {t for t in _xml_ident_re.findall(plain) if t not in _xml_sql_kw_skip}

        for xnid in xml_nids:
            consumer_xmls = [
                (ie["source"], list(ie.get("symbols") or ()))
                for ie in in_edges.get(xnid, ())
                if ie["relation"] == "DEPENDS_ON" and ie["source"].startswith("be:xml:")
            ]
            if not consumer_xmls:
                continue
            for c_xnid, inc_syms in consumer_xmls:
                changed_fids: list[str] = []
                dropped_cols_set: set[str] = set()
                added_cols_set: set[str] = set()
                for fid in inc_syms:
                    old_b = old_frags_x.get(fid)
                    new_b = new_frags_x.get(fid)
                    if old_b is None or re.sub(r"\s+", " ", old_b).strip() == re.sub(r"\s+", " ", new_b or "").strip():
                        continue
                    changed_fids.append(fid)
                    o_toks = _frag_col_tokens(old_b)
                    n_toks = _frag_col_tokens(new_b or "")
                    dropped_cols_set.update(o_toks - n_toks)
                    added_cols_set.update(n_toks - o_toks)
                if not changed_fids:
                    continue
                dropped_cols = sorted(dropped_cols_set)
                c_xmeta = nodes.get(c_xnid) or {}
                c_xfile = c_xmeta.get("file", "")
                raw_cxf = c_xfile.split(":", 1)[1] if (":" in c_xfile and not Path(c_xfile).drive) else c_xfile
                if not c_xfile or c_xfile in changed_set or raw_cxf in changed_set:
                    continue
                c_mapped_cols = {str(cp[0]).lower() for cp in (c_xmeta.get("columnProps") or ()) if len(cp) >= 2}
                broken_xcols = [c for c in dropped_cols if c in c_mapped_cols]
                # Also check entities mapped to tables touched by this consumer XML
                c_ent_cols: dict[str, set[str]] = {}
                for oe_cx in out_edges.get(c_xnid, ()):
                    if oe_cx["target"].startswith("db:table:"):
                        t_cx = oe_cx["target"][9:]
                        for e_cx in table_to_entities.get(t_cx, ()):
                            em_cx = nodes.get(e_cx) or {}
                            ef_cx = em_cx.get("file", "")
                            raw_ef_cx = ef_cx.split(":", 1)[1] if (":" in ef_cx and not Path(ef_cx).drive) else ef_cx
                            if ef_cx and ef_cx not in changed_set and raw_ef_cx not in changed_set:
                                c_ent_cols[ef_cx] = {
                                    (f.get("column") or camel_to_snake(f.get("name") or "")).lower()
                                    for f in (em_cx.get("fields") or ())
                                }
                if broken_xcols:
                    emit(
                        "XML_INCLUDE_COLUMN_UNSYNCED",
                        "HIGH",
                        rel,
                        c_xfile,
                        (
                            f"Shared MyBatis `<sql>` fragment in `{rel}` ({', '.join(changed_fids[:3])}) removed/renamed column(s) "
                            f"`{', '.join(broken_xcols[:4])}`, while consumer `<include>` XML `{c_xfile}` still maps them in `<resultMap>`."
                        ),
                        {"fragments": changed_fids, "brokenColumns": broken_xcols},
                    )
                else:
                    matched_ent = False
                    for ef_cx, ecols in sorted(c_ent_cols.items()):
                        ent_broken = [c for c in dropped_cols if c in ecols]
                        if ent_broken:
                            matched_ent = True
                            emit(
                                "XML_INCLUDE_COLUMN_UNSYNCED",
                                "HIGH",
                                rel,
                                ef_cx,
                                (
                                    f"Shared MyBatis `<sql>` fragment in `{rel}` ({', '.join(changed_fids[:3])}) removed/renamed column(s) "
                                    f"`{', '.join(ent_broken[:4])}` included by `{c_xfile}`, while entity `{ef_cx}` still declares them."
                                ),
                                {"fragments": changed_fids, "consumerXml": c_xfile, "brokenColumns": ent_broken},
                            )
                    if not matched_ent and (dropped_cols or added_cols_set):
                        emit(
                            "XML_INCLUDE_FRAGMENT_CHANGED",
                            "MEDIUM",
                            rel,
                            c_xfile,
                            (
                                f"Shared MyBatis `<sql>` fragment in `{rel}` ({', '.join(changed_fids[:3])}) changed columns, "
                                f"while consumer XML `{c_xfile}` (which `<include>`s it) was untouched."
                            ),
                            {"fragments": changed_fids},
                        )

    # ------------------------------------------------------------------
    # Rule 13: PROTO_CONTRACT_BREAKING_CHANGE (Deleted/renamed `.proto` service, RPC, message, or field with untouched gRPC clients/servers)
    # ------------------------------------------------------------------
    from .gateway import parse_proto_file
    for rel, delta in deltas.items():
        if not rel.endswith(".proto"):
            continue
        old_p_txt, new_p_txt = _load_old_new_file_texts(root, sib_map, rel, delta, base_ref=base_ref, staged_only=staged_only)
        if not old_p_txt:
            continue
        old_p = parse_proto_file(old_p_txt, rel)
        new_p = parse_proto_file(new_p_txt, rel) if new_p_txt else {"services": [], "messages": {}}
        old_svcs = {s["name"]: s for s in (old_p.get("services") or ())}
        new_svcs = {s["name"]: s for s in (new_p.get("services") or ())}
        breaking_items: list[str] = []
        affected_svcs: set[str] = set()
        for sname, osvc in sorted(old_svcs.items()):
            if sname not in new_svcs:
                breaking_items.append(f"removed service `{sname}`")
                affected_svcs.add(sname)
                continue
            old_rpcs = {r["name"]: r for r in (osvc.get("rpcs") or ())}
            new_rpcs = {r["name"]: r for r in (new_svcs[sname].get("rpcs") or ())}
            for rname, orpc in sorted(old_rpcs.items()):
                if rname not in new_rpcs:
                    breaking_items.append(f"removed rpc `{sname}.{rname}`")
                    affected_svcs.add(sname)
                else:
                    nrpc = new_rpcs[rname]
                    if orpc["requestType"] != nrpc["requestType"] or orpc["responseType"] != nrpc["responseType"]:
                        breaking_items.append(
                            f"changed rpc `{sname}.{rname}` ({orpc['requestType']}->{orpc['responseType']} to {nrpc['requestType']}->{nrpc['responseType']})"
                        )
                        affected_svcs.add(sname)
        old_msgs = old_p.get("messages") or {}
        new_msgs = new_p.get("messages") or {}
        msg_to_svcs: dict[str, set[str]] = collections.defaultdict(set)
        for sname, osvc in old_svcs.items():
            for r in (osvc.get("rpcs") or ()):
                if r.get("requestType"):
                    msg_to_svcs[r["requestType"]].add(sname)
                if r.get("responseType"):
                    msg_to_svcs[r["responseType"]].add(sname)
        broken_msgs: dict[str, list[str]] = {}
        for mname, oflds in sorted(old_msgs.items()):
            if mname not in new_msgs:
                breaking_items.append(f"removed message `{mname}`")
                broken_msgs[mname] = list(oflds)
                affected_svcs.update(msg_to_svcs.get(mname) or old_svcs.keys())
            else:
                dropped_f = sorted(set(oflds) - set(new_msgs[mname]))
                if dropped_f:
                    breaking_items.append(f"removed field(s) `{mname}.{', '.join(dropped_f[:3])}`")
                    broken_msgs[mname] = dropped_f
                    affected_svcs.update(msg_to_svcs.get(mname) or old_svcs.keys())
        if not breaking_items:
            continue

        peer_files: list[tuple[str, str]] = []
        seen_pf: set[str] = set()
        for sname in sorted(affected_svcs):
            for ie_g in in_edges.get(f"grpc:{sname}", ()):
                if ie_g["relation"] in ("CALLS_GRPC", "IMPLEMENTS_GRPC"):
                    pfile = (nodes.get(ie_g["source"]) or {}).get("file", "")
                    raw_pf = pfile.split(":", 1)[1] if (":" in pfile and not Path(pfile).drive) else pfile
                    if pfile and pfile not in changed_set and raw_pf not in changed_set and pfile not in seen_pf:
                        seen_pf.add(pfile)
                        plabel = "gRPC client" if ie_g["relation"] == "CALLS_GRPC" else "gRPC server"
                        peer_files.append((pfile, plabel))
        # Fallback for message-only `.proto` files (strip comments, skip generated stubs, require proto/gRPC context for short generic names)
        if not peer_files and broken_msgs:
            msg_field_variants: dict[str, set[str]] = {}
            for mn, flds in broken_msgs.items():
                vars_f: set[str] = set()
                for fl in flds:
                    cm = snake_to_camel(fl)
                    pc = cm[0].upper() + cm[1:] if cm else fl
                    vars_f.update({fl, cm, pc, f"get{pc}", f"set{pc}", f"Get{pc}"})
                msg_field_variants[mn] = vars_f
            _proto_gen_suffixes = (".pb.go", "_pb2.py", "_pb2_grpc.py", "Grpc.java", "OuterClass.java")
            for nid_p, meta_p in sorted(nodes.items()):
                pfile = str(meta_p.get("file") or "")
                raw_pf = pfile.split(":", 1)[1] if (":" in pfile and not Path(pfile).drive) else pfile
                if not pfile or pfile in changed_set or raw_pf in changed_set or pfile in seen_pf:
                    continue
                if not pfile.endswith((".java", ".kt", ".go", ".py", ".ts", ".js")) or pfile.endswith(_proto_gen_suffixes):
                    continue
                pfp = _resolve_workspace_file(root, sib_map, pfile)
                if not pfp.is_file():
                    continue
                ptxt = strip_comments_preserve_strings(read_text(pfp))
                has_grpc_ctx = bool(re.search(r"\b(?:grpc|proto|protobuf|pb\.|Stub|Servicer|BlockingStub)\b", ptxt, re.I))
                for mn, vars_f in msg_field_variants.items():
                    is_specific_mn = len(mn) >= 7 or mn.endswith(("Request", "Response", "Reply", "Payload", "Message", "Proto"))
                    if not (has_grpc_ctx or is_specific_mn):
                        continue
                    if re.search(rf"\b{re.escape(mn)}\b", ptxt) and any(re.search(rf"\b{re.escape(vf)}\b", ptxt) for vf in vars_f):
                        seen_pf.add(pfile)
                        peer_files.append((pfile, "gRPC consumer"))
                        break
        for pfile, plabel in peer_files[:8]:
            emit(
                "PROTO_CONTRACT_BREAKING_CHANGE",
                "HIGH",
                rel,
                pfile,
                f"gRPC schema `{rel}` has breaking change(s) ({'; '.join(breaking_items[:4])}), while {plabel} `{pfile}` was untouched.",
                {"breakingChanges": breaking_items[:8], "services": sorted(affected_svcs)},
            )

    # ------------------------------------------------------------------
    # Rules 14-18: Sibling Symmetry, Coupled Triplets, Sequential Write Drift, Narrow Call Guards & UI Authority/Overlay
    # ------------------------------------------------------------------
    from .audit import _collect_dto_fields_for_node, _collect_frontend_consumers
    from .guards import (
        _canonical_member_variants,
        analyze_sibling_symmetry,
        check_coupled_triplets,
        collect_sibling_lag_state,
        detect_endpoint_replacements,
        detect_jackson_format_conflicts,
        detect_narrow_call_guards,
        detect_sequential_write_version_drift,
        detect_teleport_static_zindex,
        detect_unconsumed_authority_fields,
    )

    # Rule 14: Sibling Hook Override Asymmetry, Sibling Interface Pattern Asymmetry & Enum Dispatch Gaps
    effective_changed_set: set[str] = {
        rel_f for rel_f, dv in deltas.items()
        if not dv.get("isDeleted") and not _is_log_only_delta(rel_f, dv)
    }
    added_txt_by_file: dict[str, str] = {}
    for rel_f, dv in deltas.items():
        if rel_f not in effective_changed_set:
            continue
        eff_a = dv["effectiveAdded"] if "effectiveAdded" in dv else (dv.get("added") or ())
        eff_r = dv["effectiveRemoved"] if "effectiveRemoved" in dv else (dv.get("removed") or ())
        cleaned_lns = [_strip_line_comments_by_ext(rel_f, ln) for ln in (list(eff_a) + list(eff_r))]
        added_txt_by_file[rel_f] = "\n".join(c for c in cleaned_lns if c and c.strip())
    touched_methods_by_file: dict[str, set[str]] = collections.defaultdict(set)
    for rel_f, dv in deltas.items():
        if rel_f not in effective_changed_set:
            continue
        for ent_f in file_to_ents.get(rel_f, ()):
            touched_methods_by_file[rel_f].update(_touched_methods_for_entity(nodes.get(ent_f) or {}, dv))
    sym_diff = analyze_sibling_symmetry(
        nodes,
        edges,
        prof=prof,
        changed_files=effective_changed_set,
        changed_added_text_by_file=added_txt_by_file,
        touched_methods_by_file=touched_methods_by_file,
        mode="diff",
    )
    for oa in sym_diff["overrideAsymmetries"]:
        fam_src = next(
            (r["file"] for r in oa["matrix"] if r["file"] in effective_changed_set),
            oa["baseFile"] if oa["baseFile"] in effective_changed_set else (oa["baseFile"] or changed_files[0]),
        )
        for out_item in oa["outliers"][:6]:
            src_f = out_item["file"] if out_item.get("file") in effective_changed_set else fam_src
            leg_sfx = (
                f" (overrides legacy hook: {', '.join(out_item['relatedLegacyHooks'])})"
                if out_item.get("relatedLegacyHooks")
                else ""
            )
            emit(
                "SIBLING_OVERRIDE_ASYMMETRY",
                "MEDIUM",
                src_f,
                out_item["file"] or out_item["className"],
                (
                    f"`{oa['baseClass']}#{oa['hookMethod']}`: {oa['majorityCount']}/{oa['totalSubclasses']} concrete sibling(s) "
                    f"override to `{oa['majorityValue']}`, while `{out_item['className']}` stays at `{out_item['effectiveValue']}`{leg_sfx}."
                ),
                {
                    "baseClass": oa["baseClass"],
                    "hookMethod": oa["hookMethod"],
                    "majorityValue": oa["majorityValue"],
                    "outlierValue": out_item["effectiveValue"],
                    "totalSubclasses": oa["totalSubclasses"],
                },
            )
    for pa in sym_diff["patternAsymmetries"]:
        fam_src = next(
            (f for f in (pa.get("implFiles") or ()) if f in effective_changed_set),
            pa["interfaceFile"] if pa["interfaceFile"] in effective_changed_set else (pa["interfaceFile"] or changed_files[0]),
        )
        for out_item in pa["outliers"][:6]:
            src_f = out_item["file"] if out_item.get("file") in effective_changed_set else fam_src
            emit(
                "SIBLING_IMPL_PATTERN_ASYMMETRY",
                "MEDIUM",
                src_f,
                out_item["file"] or out_item["className"],
                (
                    f"Interface `{pa['interface']}`: {pa['coveredCount']}/{pa['totalImpls']} sibling implementation(s) "
                    f"invoke `{pa['patternCall']}`, while `{out_item['className']}` lacks this call."
                ),
                {
                    "interface": pa["interface"],
                    "patternCall": pa["patternCall"],
                    "coveredCount": pa["coveredCount"],
                    "totalImpls": pa["totalImpls"],
                },
            )
    for eg in sym_diff["enumDispatchGaps"]:
        src_f = eg["enumFile"] if (eg.get("enumFile") and eg["enumFile"] in effective_changed_set) else eg["file"]
        emit(
            "ENUM_DISPATCH_COVERAGE_GAP",
            "MEDIUM",
            src_f,
            eg["file"],
            (
                f"`{eg['file']}:{eg['line']}` dispatches {eg['coveredCount']}/{eg['totalCount']} constants of `{eg['enum']}`; "
                f"verify missing constant(s): {', '.join(f'`{c}`' for c in eg['missingConstants'])}."
            ),
            {"enum": eg["enum"], "line": eg["line"], "missingConstants": eg["missingConstants"]},
        )

    # Rule 15: Coupled Contract Triplets (Badge-List-Action; HIGH for writable strict peers, MEDIUM for readOnly peers)
    for tf in check_coupled_triplets(
        deltas,
        prof,
        sib_map=sib_map,
        strip_comment_fn=_strip_line_comments_by_ext,
        is_log_only_fn=_is_log_only_delta,
    ):
        emit(
            tf["code"],
            tf["severity"],
            tf["editedFile"],
            tf["missingFile"],
            tf["message"],
            {
                "tripletId": tf["tripletId"],
                "editedRole": tf["editedRole"],
                "missingRole": tf["missingRole"],
                "readOnlyPeer": tf["readOnlyPeer"],
            },
        )

    # Rule 16: Sequential Write Version Drift (same version-advancing guard across two consecutive UI write calls)
    for sw in detect_sequential_write_version_drift(
        nodes, out_edges, in_edges, prof=prof, focus_files=effective_changed_set
    ):
        src_f = sw["frontendFile"] if sw["frontendFile"] in effective_changed_set else (
            sw["firstBackendFile"] if sw["firstBackendFile"] in effective_changed_set else sw["secondBackendFile"]
        )
        miss_f = sw["firstBackendFile"] if src_f == sw["frontendFile"] else sw["frontendFile"]
        emit(
            "SEQUENTIAL_WRITE_VERSION_DRIFT",
            "MEDIUM",
            src_f or sw["frontendFile"],
            miss_f or sw["frontendFile"],
            sw["reason"],
            {
                "firstEndpoint": sw["firstEndpoint"],
                "secondEndpoint": sw["secondEndpoint"],
                "guardAnnotations": sw["guardAnnotations"],
                "line": sw["line"],
            },
        )

    # Rule 17: Narrow Call-Guard Subset (guard checks strict proper subset of keys handled by target projection/normalizer)
    for ng in detect_narrow_call_guards(nodes, focus_files=effective_changed_set):
        if ng["file"] in effective_changed_set:
            src_f = ng["file"]
        else:
            cand_clss = {
                str(ng.get("guardSymbol") or "").split("#", 1)[0],
                str(ng.get("targetSymbol") or "").split("#", 1)[0],
            } - {""}
            src_f = next(
                (
                    str((nodes.get(nid_c) or {}).get("file") or "")
                    for nid_c in nodes
                    if nid_c.startswith("be:class:")
                    and nid_c.rsplit(".", 1)[-1] in cand_clss
                    and str((nodes.get(nid_c) or {}).get("file") or "") in effective_changed_set
                ),
                ng["file"],
            )
        emit(
            "NARROW_CALL_GUARD_SUBSET",
            "MEDIUM",
            src_f,
            ng["file"],
            ng["reason"],
            {
                "guardSymbol": ng["guardSymbol"],
                "targetSymbol": ng["targetSymbol"],
                "uncoveredKeys": ng["uncoveredKeys"],
                "line": ng["line"],
            },
        )

    # Rule 18: UI Authority Field Unconsumed, Teleport Static Z-Index & Deprecated Endpoint Replacements
    for tz in detect_teleport_static_zindex(nodes, focus_files=effective_changed_set):
        emit(
            "TELEPORT_STATIC_ZINDEX",
            "MEDIUM",
            tz["frontendFile"],
            tz["frontendFile"],
            tz["reason"],
            {"line": tz["line"], "zIndex": tz["zIndex"]},
        )

    # Collect affected APIs + UI/hook files when DTOs, controllers, or UI views/composables changed
    diff_api_resp_fields: dict[str, set[str]] = {}
    diff_api_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] = {}
    diff_all_api_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] = {}
    rule20_req_api_consumers: dict[str, list[tuple[str, list[str], dict[str, Any]]]] = {}
    api_trigger_file_by_label: dict[str, str] = {}
    affected_ui_files: set[str] = {
        rel_f for rel_f in effective_changed_set if rel_f.endswith((".vue", ".tsx", ".jsx", ".ts", ".js"))
    }
    changed_dto_or_api_nids: set[str] = {ent for rel_f in effective_changed_set for ent in file_to_ents.get(rel_f, ())}
    for api_nid, api_meta in nodes.items():
        if not api_nid.startswith("api:") or api_meta.get("role") == "external_api":
            continue
        ep_file = str(api_meta.get("file") or "")
        dto_hit = ep_file in effective_changed_set
        req_dto_hit = False
        trigger_f = ep_file if dto_hit else ""
        rfields: set[str] = set()
        for oe in out_edges.get(api_nid, ()):
            if oe.get("relation") == "RETURNS_DTO":
                if oe["target"] in changed_dto_or_api_nids:
                    dto_hit = True
                    if not trigger_f:
                        trigger_f = str((nodes.get(oe["target"]) or {}).get("file") or "")
                rfields.update(_collect_dto_fields_for_node(nodes, oe["target"], out_edges))
            elif oe.get("relation") == "ACCEPTS_DTO" and oe["target"] in changed_dto_or_api_nids:
                req_dto_hit = True
                if not trigger_f:
                    trigger_f = str((nodes.get(oe["target"]) or {}).get("file") or "")
        cons_list: list[tuple[str, list[str], dict[str, Any]]] = []
        ui_touched = False
        for ie in in_edges.get(api_nid, ()):
            if ie.get("relation") != "CALLS_HTTP":
                continue
            fns = list(ie.get("symbols") or ())
            cons = _collect_frontend_consumers(ie["source"], fns, nodes, in_edges, out_edges)
            cons_list.append((ie["source"], fns, cons))
            fe_client_f = str((nodes.get(ie["source"]) or {}).get("file") or "")
            bound_fe = set(cons.get("uiFiles") or ()) | set(cons.get("hookFiles") or ())
            if (bound_fe & affected_ui_files) or (fe_client_f in affected_ui_files):
                ui_touched = True
                if fe_client_f in effective_changed_set:
                    affected_ui_files.update(bound_fe)
                    if not trigger_f:
                        trigger_f = fe_client_f
        if cons_list and (dto_hit or ui_touched or req_dto_hit):
            ep_p = str(api_meta.get("path") or api_nid[4:].split(" ", 1)[-1])
            ep_lbl_k = f"{api_meta.get('method', 'ANY')} {ep_p}"
            if trigger_f:
                api_trigger_file_by_label[ep_lbl_k] = trigger_f
            if req_dto_hit and not (dto_hit or ui_touched):
                rule20_req_api_consumers[api_nid] = cons_list
            else:
                diff_all_api_consumers[api_nid] = cons_list
                if dto_hit:
                    for _, _, c_obj in cons_list:
                        affected_ui_files.update(c_obj.get("uiFiles") or ())
                        affected_ui_files.update(c_obj.get("hookFiles") or ())
                if len(rfields) >= 2:
                    diff_api_resp_fields[api_nid] = rfields
                    diff_api_consumers[api_nid] = cons_list

    if diff_api_resp_fields:
        for af in detect_unconsumed_authority_fields(
            nodes, out_edges, diff_api_resp_fields, diff_api_consumers, prof=prof, focus_files=affected_ui_files
        ):
            src_f = (
                af["frontendFile"]
                if af["frontendFile"] in effective_changed_set
                else api_trigger_file_by_label.get(af["endpoint"], af["frontendFile"])
            )
            emit(
                "LEGACY_STATUS_PREDICATE",
                "MEDIUM",
                src_f,
                af["frontendFile"],
                af["reason"],
                {
                    "endpoint": af["endpoint"],
                    "line": af["line"],
                    "unconsumedAuthorityFields": af["unconsumedAuthorityFields"],
                },
            )
    if diff_all_api_consumers:
        for er in detect_endpoint_replacements(
            nodes, diff_all_api_consumers, prof=prof, focus_files=affected_ui_files
        ):
            src_f = (
                er["frontendFile"]
                if er["frontendFile"] in effective_changed_set
                else api_trigger_file_by_label.get(er["endpoint"], er["frontendFile"])
            )
            emit(
                "DEPRECATED_ENDPOINT_PROJECTION_HINT",
                "MEDIUM",
                src_f,
                er["frontendFile"],
                er["reason"],
                {"endpoint": er["endpoint"], "recommendedEndpoint": er["recommendedEndpoint"]},
            )

    # Rule 19: Jackson @JsonFormat vs Global Non-Contextual Deserializer/Serializer Conflict (MEDIUM)
    for jf in detect_jackson_format_conflicts(
        nodes, edges, focus_files=effective_changed_set, mode="diff"
    ):
        emit(
            jf["code"],
            "MEDIUM",
            jf.get("editedFile") or changed_files[0],
            jf.get("missingFile") or jf.get("handlerFile") or jf.get("registrationFile") or "",
            jf["reason"],
            {
                "targetType": jf["targetType"],
                "handlerClass": jf["handlerClass"],
                "handlerFile": jf["handlerFile"],
                "registrationFile": jf["registrationFile"],
                "registrationLine": jf["registrationLine"],
                "hasZeroFallbackRisk": jf["hasZeroFallbackRisk"],
                **({"field": jf["field"], "dtoClass": jf["dtoClass"]} if jf.get("field") else {"affectedCount": jf.get("affectedCount", 0)}),
            },
        )

    # Rule 20: Read-Only Sibling Watermark Lag Overlap (non-blocking MEDIUM only on coupled files)
    sibling_lag_report: dict[str, Any] | None = None
    has_ro_sib = any(s.get("available") and s.get("readOnly") for s in sib_map.values())
    if has_ro_sib and graph_dir:
        ro_lag = collect_sibling_lag_state(
            root, prof, graph_dir, sib_map, only_read_only=True
        )
        lagging_sibs = {
            al: info for al, info in (ro_lag.get("siblings") or {}).items()
            if not info.get("aligned") and (
                info.get("commitLag", 0) > 0
                or info.get("unreachable")
                or info.get("changedFiles")
                or info.get("deletedFiles")
            )
        }
        if lagging_sibs:
            sibling_lag_report = {
                "siblings": lagging_sibs,
                "totalLagCommits": ro_lag["totalLagCommits"],
                "totalLagFiles": ro_lag["totalLagFiles"],
                "blindSpots": ro_lag["blindSpots"],
            }
            if ro_lag["lagFiles"]:
                coupled_fe_src: dict[str, tuple[str, str]] = {}
                for api_nid_l, clist_l in list(diff_all_api_consumers.items()) + list(rule20_req_api_consumers.items()):
                    ameta_l = nodes.get(api_nid_l) or {}
                    ep_lbl_l = f"{ameta_l.get('method', 'ANY')} {ameta_l.get('path', api_nid_l[4:].split(' ', 1)[-1])}"
                    src_be_l = api_trigger_file_by_label.get(ep_lbl_l) or str(ameta_l.get("file") or changed_files[0])
                    for c_nid_l, _, c_obj_l in clist_l:
                        fe_cands = [str((nodes.get(c_nid_l) or {}).get("file") or "")]
                        fe_cands.extend(c_obj_l.get("uiFiles") or ())
                        fe_cands.extend(c_obj_l.get("hookFiles") or ())
                        for fe_f in fe_cands:
                            if not fe_f or ":" not in fe_f:
                                continue
                            for cv in _canonical_member_variants(fe_f, prof, sib_map):
                                coupled_fe_src.setdefault(cv, (src_be_l, f"endpoint `{ep_lbl_l}`"))
                for trip in (prof.get("coupledTriplets") or ()):
                    if not isinstance(trip, dict):
                        continue
                    tid_l = str(trip.get("id") or "triplet")
                    t_members = [
                        str(mf) for fl in (trip.get("members") or {}).values() for mf in (fl or ()) if str(mf).strip()
                    ]
                    edited_t = next(
                        (mf for mf in t_members if _canonical_member_variants(mf, prof, sib_map) & effective_changed_set),
                        "",
                    )
                    if edited_t:
                        for mf in t_members:
                            if mf != edited_t and ":" in mf:
                                for cv in _canonical_member_variants(mf, prof, sib_map):
                                    coupled_fe_src.setdefault(cv, (edited_t, f"coupled triplet `{tid_l}`"))
                overlap_emitted = 0
                for al_l, sinfo_l in sorted(lagging_sibs.items()):
                    lag_entries_l = list(sinfo_l.get("changedFiles") or ()) + list(sinfo_l.get("deletedFiles") or ())
                    deleted_set_l = set(sinfo_l.get("deletedFiles") or ())
                    for lf_norm in lag_entries_l:
                        if overlap_emitted >= 5:
                            break
                        hit_src = None
                        for cv in _canonical_member_variants(lf_norm, prof, sib_map):
                            if cv in coupled_fe_src:
                                hit_src = coupled_fe_src[cv]
                                break
                        if hit_src:
                            src_be, why_coupled = hit_src
                            verb_l = "deleted" if lf_norm in deleted_set_l else "modified"
                            emit(
                                "READONLY_SIBLING_LAG_OVERLAP",
                                "MEDIUM",
                                src_be,
                                lf_norm,
                                (
                                    f"Read-only sibling `{al_l}` lags watermark by {sinfo_l.get('commitLag', 0)} commit(s) "
                                    f"and {verb_l} coupled file `{lf_norm}` ({why_coupled}); run "
                                    "`cotouch shape-check --since-watermark` to audit lagging contracts."
                                ),
                                {
                                    "siblingAlias": al_l,
                                    "commitLag": int(sinfo_l.get("commitLag") or 0),
                                    "coupledVia": why_coupled,
                                },
                            )
                            overlap_emitted += 1

    # Rule 21: Learned Git Omission Co-Change Rules & 1-WL Topological Deviations (MEDIUM / dampened -> blindSpots)
    diff_blind_spots: list[dict[str, Any]] = []
    learned_rules = load_learned_rules(root)
    if learned_rules:
        known_store_nodes = list_all_store_file_nodes(root) if cg.get("localSubgraph") else None
        lr_eval = evaluate_learned_rules(
            cg,
            effective_changed_set,
            learned_rules,
            rule_telemetry,
            all_known_files=known_store_nodes,
        )
        for lr_fnd in lr_eval.get("findings") or ():
            emit(
                "LEARNED_COCHANGE_RULE",
                "MEDIUM",
                lr_fnd["editedFile"],
                lr_fnd["missingFile"],
                lr_fnd["message"],
                {
                    "ruleId": lr_fnd["ruleId"],
                    "bridge": lr_fnd.get("bridge", ""),
                    "confidence": lr_fnd.get("confidence", "HEURISTIC"),
                },
            )
        diff_blind_spots.extend(lr_eval.get("dampenedBlindSpots") or ())

    covered_diff_enum_files: set[tuple[str, str]] = set()
    for ex_f in findings:
        if ex_f.get("code") in (
            "ENUM_DISPATCH_COVERAGE_GAP",
            "ENUM_FRONTEND_DISPATCH_GAP",
            "ENUM_FRONTEND_GATE_UNTOUCHED",
            "ENUM_CONSUMER_UNTOUCHED",
        ):
            en_ex = str(ex_f.get("enum") or "").rsplit(".", 1)[-1]
            if en_ex:
                covered_diff_enum_files.add((str(ex_f.get("missingFile") or ""), en_ex))
                covered_diff_enum_files.add((str(ex_f.get("editedFile") or ""), en_ex))

    for wf in detect_wl_topological_deviations(cg, prof, focus_files=effective_changed_set):
        ck_w = str(wf.get("cohortKey") or "")
        mf_w = str(wf.get("missingFeature") or "")
        if mf_w.startswith("ENUM_CONST:"):
            enum_nm_w = mf_w[len("ENUM_CONST:"):].split(".", 1)[0]
            w_f = str(wf.get("file") or wf.get("editedFile") or "")
            if (w_f, enum_nm_w) in covered_diff_enum_files:
                continue
        t_glob = rule_telemetry.get("WL_TOPOLOGICAL_DEVIATION")
        t_spec = rule_telemetry.get(f"WL_TOPOLOGICAL_DEVIATION:{ck_w}:{mf_w}")
        is_wl_dampened = (
            (t_glob is not None and compute_posterior_precision(t_glob) < 0.35)
            or (t_spec is not None and compute_posterior_precision(t_spec) < 0.35)
        )
        if is_wl_dampened:
            diff_blind_spots.append({
                **wf,
                "dampened": True,
            })
        else:
            emit(
                "WL_TOPOLOGICAL_DEVIATION",
                "MEDIUM",
                wf["editedFile"],
                wf["missingFile"],
                wf["message"],
                {
                    "subject": wf.get("subject", ""),
                    "missingFeature": mf_w,
                    "cohortKey": ck_w,
                    "consensus": wf.get("consensus", ""),
                    "pValue": wf.get("pValue", 0.0),
                    "exemplarPeers": wf.get("exemplarPeers", []),
                    "confidence": wf.get("confidence", "HEURISTIC"),
                },
            )

    # Record pending co-change rule observations (never record in-file WL_TOPOLOGICAL_DEVIATION)
    if head_sha and not base_ref and not staged_only:
        obs_keys = {(str(o.get("baseSha") or ""), str(o.get("ruleId") or ""), str(o.get("missingFile") or "")) for o in pending_obs}
        next_obs = list(pending_obs)
        obs_changed = False
        for fnd in findings:
            if fnd.get("code") != "LEARNED_COCHANGE_RULE":
                continue
            rid_f = str(fnd.get("ruleId") or "")
            ed_f = str(fnd.get("editedFile") or "")
            ms_f = str(fnd.get("missingFile") or "")
            if not rid_f or not ms_f or ms_f == ed_f:
                continue
            okey = (head_sha, rid_f, ms_f)
            if okey not in obs_keys:
                obs_keys.add(okey)
                next_obs.append({"baseSha": head_sha, "ruleId": rid_f, "missingFile": ms_f})
                obs_changed = True
        if obs_changed:
            save_rule_observations(root, next_obs)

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
    if sibling_lag_report:
        result["siblingLag"] = sibling_lag_report
    if diff_blind_spots:
        result["blindSpots"] = diff_blind_spots
    result["markdown"] = render_check_diff_markdown(result)
    result["compact"] = render_check_diff_compact(result)
    return result


def render_check_diff_markdown(d: dict[str, Any]) -> str:
    if d.get("changedFileCount", 0) == 0:
        return "# cotouch Post-Edit Diff Check\n- Working tree diff is clean (`0` changed files).\n"
    ack_note = f" (`{d['suppressedCount']}` acknowledged via `cotouch-ack`)" if d.get("suppressedCount") else ""
    lag_lines: list[str] = []
    slag = d.get("siblingLag") or {}
    for al, sinfo in sorted((slag.get("siblings") or {}).items()):
        if sinfo.get("unreachable"):
            lag_lines.append(
                f"> **Sibling Lag Note**: Read-only sibling `{al}` watermark `{str(sinfo.get('savedSha', ''))[:12]}` is unreachable; "
                f"run `cotouch shape-check --only-repo {al}` and refresh watermark."
            )
        elif sinfo.get("commitLag", 0) > 0 or sinfo.get("changedFiles") or sinfo.get("deletedFiles"):
            n_lag_f = len(sinfo.get("changedFiles") or ()) + len(sinfo.get("deletedFiles") or ())
            lag_lines.append(
                f"> **Sibling Lag Note**: Read-only sibling `{al}` lags watermark by `{sinfo.get('commitLag', 0)}` commit(s) "
                f"(`{n_lag_f}` monitored file(s)); run `cotouch shape-check --since-watermark`."
            )
    if d.get("clean"):
        lines_ok = [
            f"# cotouch Post-Edit Diff Check — PASS (`0` omissions across `{d['changedFileCount']}` edited file(s)){ack_note}",
            f"- **Checked Files**: {', '.join(f'`{f}`' for f in d['changedFiles'][:10])}",
        ]
        lines_ok.extend(lag_lines)
        if d.get("blindSpots"):
            lines_ok.append("\n## Dampened Heuristic Blind Spots (`blindSpots` · Low Historical Precision)")
            for bs in d["blindSpots"][:8]:
                lbl = bs.get("ruleId") or bs.get("cohortKey") or bs.get("code", "HEURISTIC")
                lines_ok.append(f"- **[DAMPENED · `{lbl}`]** {bs.get('message', '')}")
        if d.get("affectedTests"):
            lines_ok.append("\n## Affected Tests to Run")
            for at in d["affectedTests"][:6]:
                lines_ok.append(f"- [{at['confidence']}] `{at['file']}` ({'; '.join(at.get('reasons') or [])}) → `{at['runHint']}`")
        return "\n".join(lines_ok) + "\n"
    lines = [
        f"# cotouch Post-Edit Diff Check (`{d['highCount']}` High Errors · `{d['mediumCount']}` Co-Change Reminders across `{d['changedFileCount']}` edited file(s)){ack_note}",
    ]
    lines.extend(lag_lines)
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
    if d.get("blindSpots"):
        lines.append("\n## Dampened Heuristic Blind Spots (`blindSpots` · Low Historical Precision)")
        for bs in d["blindSpots"][:8]:
            lbl = bs.get("ruleId") or bs.get("cohortKey") or bs.get("code", "HEURISTIC")
            lines.append(f"- **[DAMPENED · `{lbl}`]** {bs.get('message', '')}")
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
