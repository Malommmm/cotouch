"""Zero-dependency SQLite FTS5 lexical engine, SAG2 statistical bridge-term extraction,
natural-language `locate`, Agentic multi-hop `search`, multi-hop `WHY` retrieval, and
`LOW_FE_EXTRACTION` heuristic frontend candidate recovery.

Pure Python 3.10+ stdlib only (`sqlite3`, `re`, `math`), 100% offline, 0 LLM tokens, with
automatic graceful fallback to `lex_fallback` if SQLite FTS5 is unavailable on a platform.
"""
from __future__ import annotations

import collections
import contextlib
import hashlib
import math
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from .common import is_git_repo, read_text, walk_source
from .store import fts5_available, open_store, sqlite_db_path

LEX_FORMAT_VERSION = 1

_CODE_EXTS = {
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx",
    ".vue", ".nvue", ".uvue", ".xml", ".prisma", ".proto", ".graphql", ".gql",
}
_SQL_EXTS = {".sql"}
_CONFIG_EXTS = {".yml", ".yaml", ".properties", ".json", ".toml", ".ini", ".conf"}
_DOC_EXTS = {".md", ".mdx", ".rst", ".txt"}
_SKIP_CONFIG_BASENAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "composer.lock",
    "cargo.lock", "poetry.lock", "uv.lock", "go.sum",
    "code-graph.json", "graph-state.json",
}
_SKIP_LEX_DIR_SEGS = (
    "/node_modules/", "/dist/", "/build/", "/target/", "/.git/",
    "/__pycache__/", "/.venv/", "/venv/", "/unpackage/", "/uni_modules/",
    "/.idea/", "/.vscode/", "/.obsidian/", "/coverage/", "/.next/", "/.nuxt/",
)

_COMPOUND_TOK_RE = re.compile(
    r"(?:(?:/[A-Za-z0-9_.\-{}:]+){2,}"
    r"|[A-Za-z][A-Za-z0-9_-]*(?::[A-Za-z0-9_.*-]+){1,4}"
    r"|[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+){1,4}"
    r"|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+){1,5})"
)
_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,63}")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_QUOTED_LIT_RE = re.compile(r"""["']([A-Za-z0-9_:/.\-]{4,64})["']""")
_UPPER_CONST_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,}(?:_[A-Z0-9]+)+)\b")
_MD_HEADING_RE = re.compile(r"^#{1,3}\s+(.+)$")

_FTS_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "in", "on", "of", "to",
    "for", "and", "or", "it", "be", "by", "at", "as", "if", "do", "no", "not",
})

_BRIDGE_STOPWORDS = frozenset({
    # Language keywords
    "public", "private", "protected", "static", "final", "abstract", "class",
    "interface", "enum", "struct", "trait", "extends", "implements", "return",
    "import", "imports", "export", "exports", "default", "package", "module",
    "from", "const", "let", "var", "function", "func", "async", "await", "yield",
    "def", "lambda", "self", "cls", "this", "super", "new", "void", "null",
    "none", "nil", "true", "false", "undefined", "typeof", "instanceof",
    "try", "catch", "except", "finally", "throw", "throws", "raise", "assert",
    "while", "switch", "case", "break", "continue", "else", "elif", "with",
    "pass", "global", "nonlocal", "using", "namespace", "typedef", "readonly",
    # Primitive & container types
    "string", "integer", "long", "short", "byte", "char", "boolean", "bool",
    "double", "float", "decimal", "bigdecimal", "number", "object", "list",
    "array", "arraylist", "hashmap", "hashset", "linkedhashmap", "dict", "map",
    "set", "tuple", "optional", "promise", "record", "any", "unknown", "never",
    "date", "localdate", "localdatetime", "instant", "timestamp", "uuid",
    # Generic framework/boilerplate identifiers
    "result", "results", "response", "request", "params", "param", "query",
    "body", "header", "headers", "data", "value", "values", "item", "items",
    "entry", "entries", "info", "detail", "details", "meta", "metadata",
    "util", "utils", "common", "base", "core", "shared", "helper", "helpers",
    "service", "services", "controller", "controllers", "mapper", "mappers",
    "repository", "repositories", "entity", "entities", "model", "models",
    "domain", "dto", "dtos", "vo", "vos", "bo", "po", "impl", "index", "main",
    "config", "configuration", "properties", "options", "settings", "context",
    "error", "errors", "exception", "exceptions", "logger", "log", "logging",
    "override", "autowired", "resource", "component", "bean", "beans", "inject",
    "serviceimpl", "restcontroller", "requestmapping", "getmapping", "postmapping",
    "putmapping", "deletemapping", "requestbody", "requestparam", "pathvariable",
    "transactional", "nullable", "notnull", "notblank", "notempty", "valid",
    "lombok", "slf4j", "serializable", "serialversionuid", "tostring", "equals",
    "hashcode", "getter", "setter", "builder", "noargsconstructor", "allargsconstructor",
    "requiredargsconstructor", "generated", "suppresswarnings", "deprecated",
    "type", "types", "kind", "name", "names", "title", "label", "desc",
    "description", "remark", "code", "message", "msg", "status", "state",
    "count", "total", "page", "pages", "pagenum", "pagesize", "size", "limit",
    "offset", "sort", "order", "orderby", "asc", "desc", "create", "created",
    "update", "updated", "delete", "deleted", "remove", "removed", "insert",
    "select", "find", "fetch", "save", "load", "init", "start", "stop", "run",
    "exec", "execute", "handle", "process", "check", "validate", "parse",
    "format", "convert", "build", "render", "open", "close", "read", "write",
    "send", "emit", "watch", "computed", "props", "setup", "template", "script",
    "style", "scoped", "lang", "html", "div", "span", "form", "input", "button",
    "table", "column", "width", "height", "color", "class", "flex", "grid",
    "padding", "margin", "border", "text", "icon", "slot", "modelvalue",
    "http", "https", "json", "xml", "yaml", "utf8", "charset", "content",
    "application", "localhost", "example", "test", "tests", "spec", "mock",
    "java", "javax", "jakarta", "springframework", "spring", "mybatis",
    "baomidou", "apache", "google", "fasterxml", "jackson", "hibernate",
    "typing", "pathlib", "collections", "datetime", "functools", "itertools",
    "unittest", "pytest", "fastapi", "pydantic", "sqlalchemy", "django",
    "vue", "react", "pinia", "vuex", "axios", "router", "store", "stores",
    "create_time", "update_time", "created_at", "updated_at", "deleted_at",
    "is_deleted", "create_by", "update_by", "creator", "updater", "tenant_id",
    "serial_version_uid", "content_type", "authorization",
})

_GENERIC_ROUTE_SEGS = frozenset({
    "api", "v1", "v2", "v3", "admin", "admin-api", "app-api", "portal", "web",
    "list", "page", "info", "get", "set", "add", "save", "create", "update",
    "edit", "delete", "remove", "del", "query", "search", "export", "import",
    "detail", "details", "status", "batch", "all", "tree", "options", "simple",
    "index", "home", "health", "ping", "public", "internal", "common", "base",
})


_STDLIB_AND_PKG_PREFIXES = (
    # Java / JVM
    "java.", "javax.", "jakarta.", "lombok.", "sun.", "jdk.",
    "org.springframework.", "org.apache.", "org.slf4j.", "org.hibernate.",
    "org.mybatis.", "org.junit.", "org.mockito.", "org.aspectj.",
    "org.redisson.", "org.quartz.", "org.json.", "org.yaml.",
    "com.baomidou.", "com.fasterxml.", "com.google.", "com.alibaba.",
    "com.github.", "com.zaxxer.", "com.mysql.", "com.sun.",
    "io.swagger.", "io.netty.", "io.jsonwebtoken.", "io.micrometer.",
    "cn.hutool.", "ch.qos.",
    # Python stdlib & major frameworks
    "os.", "sys.", "re.", "json.", "math.", "time.", "datetime.", "typing.",
    "pathlib.", "collections.", "functools.", "itertools.", "logging.",
    "asyncio.", "uuid.", "enum.", "dataclasses.", "subprocess.", "shutil.",
    "tempfile.", "io.", "hashlib.", "base64.", "urllib.", "http.",
    "pydantic.", "fastapi.", "starlette.", "sqlalchemy.", "sqlmodel.",
    "alembic.", "django.", "flask.", "pytest.", "unittest.", "httpx.", "requests.",
    # Go stdlib & major modules
    "github.com/", "golang.org/", "gopkg.in/", "google.golang.org/",
    "gorm.io/", "go.uber.org/", "go.opentelemetry.io/",
    "net/", "encoding/", "database/", "crypto/", "runtime/", "reflect/",
    "fmt.", "errors.", "strings.", "strconv.", "bytes.", "context.",
    "sync.", "filepath.", "gin.", "gorm.", "zap.",
    # JS / TS / Vue / React runtime & UI kits
    "console.", "window.", "document.", "process.", "object.", "array.",
    "string.", "number.", "date.", "promise.", "symbol.",
    "this.", "self.", "cls.", "super.", "props.", "emit.", "router.",
    "route.", "store.", "vue.", "react.", "axios.", "lodash.", "dayjs.",
    "moment.", "element-ui", "element-plus", "ant-design", "node_modules/",
    "@vue/", "@element-plus/", "@vitejs/", "@types/", "@tanstack/", "@pinia/",
    # Relative module imports
    "./", "../", "@/", "~/",
)
_NOISE_MEMBER_SUFFIXES = frozenset({
    "length", "size", "tostring", "valueof", "isempty", "isblank", "equals",
    "hashcode", "getclass", "foreach", "map", "filter", "reduce", "push",
    "pop", "shift", "unshift", "trim", "split", "join", "slice", "replace",
    "includes", "startswith", "endswith", "append", "extend", "items", "keys",
    "values", "get", "set", "put", "add", "remove", "delete", "clear", "close",
    "flush", "format", "info", "warn", "warning", "error", "debug", "trace",
    "log", "print", "println", "printf", "sprintf", "errorf", "value", "data",
    "code", "msg", "message", "status", "ok", "id", "name", "type", "index",
})
_IMPORT_PKG_LINE_RE = re.compile(
    r"(?m)^\s*(?:package\s+[A-Za-z0-9_.*]+;?|import\s+(?:static\s+)?[^\n]+|from\s+[A-Za-z0-9_.']+\s+import\s+[^\n]+|#include\s+[^\n]+)\s*$"
)
_GO_IMPORT_BLOCK_RE = re.compile(r"(?ms)^\s*import\s*\([^)]*\)")


def _strip_import_package_lines(text: str) -> str:
    """Remove import/package declarations before bridge-term extraction so dependency/package paths never leak as unmodeled bridges."""
    cleaned = _GO_IMPORT_BLOCK_RE.sub("", text)
    cleaned = _IMPORT_PKG_LINE_RE.sub("", cleaned)
    return cleaned


def _is_bridge_noise_term(tok: str) -> bool:
    """Return True if `tok` looks like a stdlib/framework/package path or generic member access rather than a domain bridge literal."""
    low = (tok or "").strip().lower()
    if not low or low in _BRIDGE_STOPWORDS:
        return True
    if low.startswith(_STDLIB_AND_PKG_PREFIXES):
        return True
    # Go single-segment stdlib imports or relative asset paths
    if low.startswith(("http://", "https://", "www.", "file://", "data:")):
        return True
    # Dotted member calls like `req.get`, `user.tostring`, `ctx.json`, `list.size`
    if "." in low and ":" not in low and "/" not in low:
        parts = low.split(".")
        if parts[0] in _BRIDGE_STOPWORDS or parts[-1] in _NOISE_MEMBER_SUFFIXES:
            return True
        # Deep Java/Python package-like FQNs with >=3 lowercase alpha segments (e.g. `org.foo.bar.baz`)
        if len(parts) >= 3 and parts[0] in ("com", "org", "net", "io", "cn", "edu", "gov", "app", "pkg", "src", "internal", "cmd"):
            return True
    # CSS/MIME/generic content-type or file extension strings
    if low in ("application/json", "application/octet-stream", "multipart/form-data", "text/plain", "text/html", "utf-8"):
        return True
    return False


def _is_valid_compound(tok: str) -> bool:
    if len(tok) < 4 or len(tok) > 80:
        return False
    if tok.startswith(("http://", "https://", "www.")):
        return False
    if tok.endswith((".java", ".kt", ".py", ".ts", ".tsx", ".js", ".jsx", ".vue", ".go", ".xml", ".md", ".json", ".css", ".scss", ".less", ".svg", ".png", ".jpg")):
        return False
    if tok.startswith(_STDLIB_AND_PKG_PREFIXES):
        return False
    if tok.replace(".", "").replace("-", "").replace("_", "").replace("/", "").replace(":", "").isdigit():
        return False
    return True


def tokenize_code_and_text(text: str, *, for_bridge: bool = False) -> list[str]:
    """Zero-dependency bilingual (code + English + CJK bigram) tokenizer."""
    if not text:
        return []
    tokens: list[str] = []
    stops = _BRIDGE_STOPWORDS if for_bridge else _FTS_STOPWORDS

    # 1. Preserve compound symbols (permissions, config keys, URL paths, error codes, snake_case tables)
    for m in _COMPOUND_TOK_RE.finditer(text):
        raw = m.group(0).strip(".:/-_").lower()
        if m.group(0).startswith("/"):
            raw = "/" + raw.lstrip("/")
        if _is_valid_compound(raw) and raw not in stops and (not for_bridge or not _is_bridge_noise_term(raw)):
            tokens.append(raw)

    # 2. ASCII identifiers + CamelCase/snake_case sub-tokens
    for m in _IDENT_RE.finditer(text):
        ident = m.group(0)
        low = ident.lower()
        if len(low) >= 2 and low not in stops:
            tokens.append(low)
        parts = _CAMEL_SPLIT_RE.findall(ident.replace("_", " "))
        if len(parts) > 1:
            for p in parts:
                pl = p.lower()
                if len(pl) >= 2 and pl not in stops and not pl.isdigit():
                    tokens.append(pl)

    # 3. Dictionary-free CJK bigrams (exact match for 1-char runs, sliding bigrams for >=2 chars)
    for m in _CJK_RUN_RE.finditer(text):
        run = m.group(0)
        n = len(run)
        if n == 1:
            if not for_bridge:
                tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])

    return tokens


def _extract_special_bridge_set(text: str) -> set[str]:
    """Identify high-signal string literals, UPPER_SNAKE constants, and delimited keys (beta=1.30)."""
    specials: set[str] = set()
    for m in _QUOTED_LIT_RE.finditer(text):
        val = m.group(1).strip()
        low = val.lower()
        if _is_valid_compound(low) and not _is_bridge_noise_term(low):
            if any(ch in val for ch in (":", "_", ".", "/", "-")) or val.isupper():
                specials.add(low)
    for m in _UPPER_CONST_RE.finditer(text):
        low = m.group(1).lower()
        if len(low) >= 5 and not _is_bridge_noise_term(low):
            specials.add(low)
    return specials


def _format_fts_or_query(terms: list[str], max_terms: int = 24) -> str:
    """Safely double-quote every term for SQLite FTS5 MATCH so punctuation/operators never raise syntax errors."""
    clean: list[str] = []
    seen: set[str] = set()
    for t in terms:
        s = t.strip().lower()
        if not s or s in seen:
            continue
        seen.add(s)
        escaped = s.replace('"', '""')
        clean.append(f'"{escaped}"')
        if len(clean) >= max_terms:
            break
    return " OR ".join(clean)


def _split_markdown_chunks(text: str, max_chars: int = 1500) -> list[tuple[str, str]]:
    """Split markdown/doc files by heading into <=1500 char chunks: [(heading_title, chunk_body)]."""
    lines = text.splitlines()
    chunks: list[tuple[str, str]] = []
    cur_title = ""
    cur_lines: list[str] = []
    cur_len = 0

    def _flush() -> None:
        nonlocal cur_lines, cur_len
        body = "\n".join(cur_lines).strip()
        if body:
            chunks.append((cur_title, body[:max_chars]))
        cur_lines = []
        cur_len = 0

    for ln in lines:
        hm = _MD_HEADING_RE.match(ln.strip())
        if hm:
            if cur_lines:
                _flush()
            cur_title = hm.group(1).strip()[:120]
            cur_lines.append(ln)
            cur_len = len(ln) + 1
            continue
        if cur_len + len(ln) + 1 > max_chars and cur_lines:
            _flush()
        cur_lines.append(ln)
        cur_len += len(ln) + 1
    if cur_lines:
        _flush()
    return chunks[:40]


def _lex_fast_stamp(root: Path, sib: dict[str, dict[str, Any]]) -> str:
    """Reuse workspace git fast stamp when available for <2ms lexical cache checks."""
    from .cache import compute_workspace_git_fast_stamp
    gst = compute_workspace_git_fast_stamp(root, sib)
    return gst or ""


def _collect_lex_source_entries(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect candidate source/config/sql/doc files across primary & available sibling repos."""
    extra_ignore = {d.strip("/").lower() for d in (prof.get("ignoreDirs") or ()) if d and d.strip("/")}
    entries: list[dict[str, Any]] = []

    def _scan_dir(base_dir: Path, alias: str) -> None:
        if not base_dir.is_dir():
            return
        for fp in walk_source(base_dir):
            try:
                rel = fp.relative_to(base_dir).as_posix()
            except ValueError:
                continue
            low_rel = f"/{rel.lower()}"
            if any(seg in low_rel for seg in _SKIP_LEX_DIR_SEGS):
                continue
            if extra_ignore and any(part in extra_ignore for part in rel.lower().split("/")[:-1]):
                continue
            base_l = fp.name.lower()
            ext = fp.suffix.lower()
            if ext == ".xml" and (
                base_l in ("pom.xml", "settings.xml", "web.xml", "checkstyle.xml", "spotbugs.xml", "persistence.xml")
                or base_l.startswith(("logback", "log4j", "ehcache", "assembly"))
            ):
                kind = "config"
                max_bytes = 64 * 1024
            elif ext in _CODE_EXTS:
                kind = "code"
                max_bytes = 256 * 1024
            elif ext in _SQL_EXTS:
                kind = "sql"
                max_bytes = 256 * 1024
            elif ext in _CONFIG_EXTS:
                if base_l in _SKIP_CONFIG_BASENAMES or base_l.endswith(".min.js") or base_l.endswith(".lock"):
                    continue
                kind = "config"
                max_bytes = 64 * 1024
            elif ext in _DOC_EXTS:
                if not (
                    rel.lower().startswith(("docs/", "doc/", "adr/", "rfc/", "rfcs/"))
                    or base_l.startswith(("readme", "changelog", "architecture", "design", "adr"))
                ):
                    continue
                kind = "doc"
                max_bytes = 256 * 1024
            else:
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size <= 0 or st.st_size > max_bytes:
                continue
            rel_key = f"{alias}:{rel}" if alias else rel
            sig = f"{st.st_mtime_ns}:{st.st_size}"
            entries.append({
                "rel": rel_key,
                "fp": fp,
                "kind": kind,
                "sig": sig,
            })

    _scan_dir(root, "")
    for alias, sinfo in sorted((sib or {}).items()):
        if not sinfo.get("available"):
            continue
        sp = Path(sinfo["path"])
        src_base = str(sinfo.get("srcBase") or "").strip("/")
        target_dir = (sp / src_base) if src_base and (sp / src_base).is_dir() else sp
        _scan_dir(target_dir, alias)

    return entries


def _collect_recent_commits_for_lex(root: Path, max_commits: int = 300) -> tuple[str, list[dict[str, Any]]]:
    if not is_git_repo(root):
        return "", []
    try:
        hp = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
        )
        head_sha = hp.stdout.strip() if hp.returncode == 0 else ""
        if not head_sha:
            return "", []
        cp = subprocess.run(
            [
                "git", "-C", str(root), "log", f"-n{max_commits}", "--no-merges",
                "--date=short", "--format=%h%x1f%ad%x1f%s%x1f%b%x1e",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "", []
    if cp.returncode != 0 or not cp.stdout:
        return head_sha, []
    commits: list[dict[str, Any]] = []
    for rec in cp.stdout.split("\x1e"):
        rec = rec.strip()
        if not rec:
            continue
        parts = rec.split("\x1f")
        if len(parts) < 3:
            continue
        sha, dt, subj = parts[0].strip(), parts[1].strip(), parts[2].strip()
        body = (parts[3] if len(parts) > 3 else "").strip()[:800]
        if not sha or not subj:
            continue
        commits.append({
            "doc_key": f"commit:{sha}",
            "sha": sha,
            "date": dt,
            "title": f"{sha} ({dt}) {subj}"[:180],
            "body": f"{subj}\n{body}".strip(),
        })
    return head_sha, commits


def ensure_lexical_index(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Lazily build or incrementally sync the FTS5 (or fallback) lexical index inside `.git/cotouch.sqlite`."""
    use_fts5 = fts5_available()
    mode = "fts5" if use_fts5 else "fallback"
    conn = open_store(root, create=True)
    if conn is None:
        return {"ready": False, "mode": mode, "reused": False, "docs": 0}
    try:
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta").fetchall()}
        fast_stamp = _lex_fast_stamp(root, sib or {})
        if (
            not force
            and fast_stamp
            and meta.get("lex_format_version") == str(LEX_FORMAT_VERSION)
            and meta.get("lex_mode") == mode
            and meta.get("lex_stamp") == fast_stamp
            and int(meta.get("lex_total_docs") or 0) > 0
        ):
            return {
                "ready": True,
                "mode": mode,
                "reused": True,
                "docs": int(meta.get("lex_total_docs") or 0),
                "codeDocs": int(meta.get("lex_total_code_docs") or 0),
            }

        same_fmt = (
            meta.get("lex_format_version") == str(LEX_FORMAT_VERSION)
            and meta.get("lex_mode") == mode
        )
        existing_docs: dict[str, tuple[str, str, str]] = {}
        if same_fmt:
            for dk, dkind, sig, dterms in conn.execute(
                "SELECT doc_key, doc_kind, sig, distinct_terms FROM lex_docs"
            ).fetchall():
                existing_docs[str(dk)] = (str(dkind), str(sig), str(dterms))

        entries = _collect_lex_source_entries(root, prof, sib or {})
        desired_keys: set[str] = set()
        upserts: list[tuple[str, str, str, str, str, str, str, str, str, str]] = []
        # Each upsert tuple: (doc_key, doc_kind, file, title, sig, distinct_terms_str, preview, title_toks, path_sym_toks, body_toks)
        df_delta: collections.Counter[str] = collections.Counter()

        # Check commits lazily by head_sha
        head_sha = ""
        if is_git_repo(root):
            try:
                hp = subprocess.run(
                    ["git", "-C", str(root), "rev-parse", "HEAD"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3,
                )
                if hp.returncode == 0:
                    head_sha = hp.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                head_sha = ""

        # Track file->doc_keys for doc chunk reuse
        existing_by_file: dict[str, list[tuple[str, str, str]]] = collections.defaultdict(list)
        if same_fmt:
            for dk, df_file, sig, dterms in conn.execute(
                "SELECT doc_key, file, sig, distinct_terms FROM lex_docs WHERE doc_kind = 'doc'"
            ).fetchall():
                existing_by_file[str(df_file)].append((str(dk), str(sig), str(dterms)))

        for ent in entries:
            rel = ent["rel"]
            kind = ent["kind"]
            sig = ent["sig"]
            fp: Path = ent["fp"]

            if kind != "doc":
                dk = f"{kind}:{rel}"
                desired_keys.add(dk)
                prev = existing_docs.get(dk)
                if prev is not None and prev[1] == sig:
                    continue
                if prev is not None and prev[2]:
                    for old_t in prev[2].split():
                        df_delta[old_t] -= 1
                raw = read_text(fp)
                if not raw.strip():
                    continue
                stem = Path(rel.split(":", 1)[-1]).stem
                title_toks = " ".join(tokenize_code_and_text(stem))
                path_sym_toks = " ".join(tokenize_code_and_text(rel))
                body_toks_list = tokenize_code_and_text(raw)
                body_toks = " ".join(body_toks_list[:4000])
                distinct_set = set(body_toks_list[:4000]) | set(path_sym_toks.split())
                for t in distinct_set:
                    df_delta[t] += 1
                preview_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()][:3]
                preview = " | ".join(preview_lines)[:220]
                upserts.append((
                    dk, kind, rel, stem, sig,
                    " ".join(sorted(distinct_set))[:12000],
                    preview, title_toks, path_sym_toks, body_toks,
                ))
            else:
                prev_chunks = existing_by_file.get(rel) or []
                if prev_chunks and all(csig == sig for _, csig, _ in prev_chunks):
                    for cdk, _, _ in prev_chunks:
                        desired_keys.add(cdk)
                    continue
                for cdk, _, cdterms in prev_chunks:
                    for old_t in cdterms.split():
                        df_delta[old_t] -= 1
                raw = read_text(fp)
                if not raw.strip():
                    continue
                chunks = _split_markdown_chunks(raw, max_chars=1500)
                if not chunks:
                    chunks = [(Path(rel).stem, raw[:1500])]
                for ci, (ctitle, cbody) in enumerate(chunks):
                    cdk = f"doc:{rel}#c{ci}"
                    desired_keys.add(cdk)
                    t_label = ctitle or Path(rel).stem
                    title_toks = " ".join(tokenize_code_and_text(t_label))
                    path_sym_toks = " ".join(tokenize_code_and_text(rel))
                    body_toks_list = tokenize_code_and_text(cbody)
                    body_toks = " ".join(body_toks_list[:2000])
                    distinct_set = set(body_toks_list[:2000]) | set(title_toks.split()) | set(path_sym_toks.split())
                    for t in distinct_set:
                        df_delta[t] += 1
                    preview = re.sub(r"\s+", " ", cbody).strip()[:220]
                    upserts.append((
                        cdk, "doc", rel, t_label, sig,
                        " ".join(sorted(distinct_set))[:12000],
                        preview, title_toks, path_sym_toks, body_toks,
                    ))

        # Commits: only re-index when head_sha changed or format changed
        commits_up_to_date = same_fmt and bool(head_sha) and meta.get("lex_commit_head") == head_sha
        if commits_up_to_date:
            for dk, (dkind, _, _) in existing_docs.items():
                if dkind == "commit":
                    desired_keys.add(dk)
        elif head_sha:
            _, commits = _collect_recent_commits_for_lex(root, max_commits=300)
            for cm in commits:
                cdk = cm["doc_key"]
                desired_keys.add(cdk)
                prev = existing_docs.get(cdk)
                if prev is not None and prev[1] == cm["sha"]:
                    continue
                if prev is not None and prev[2]:
                    for old_t in prev[2].split():
                        df_delta[old_t] -= 1
                title_toks = " ".join(tokenize_code_and_text(cm["title"]))
                body_toks_list = tokenize_code_and_text(cm["body"])
                body_toks = " ".join(body_toks_list[:800])
                distinct_set = set(body_toks_list[:800]) | set(title_toks.split())
                for t in distinct_set:
                    df_delta[t] += 1
                upserts.append((
                    cdk, "commit", cm["sha"], cm["title"], cm["sha"],
                    " ".join(sorted(distinct_set))[:6000],
                    cm["title"][:220], title_toks, cm["sha"], body_toks,
                ))

        removed_keys = [dk for dk in existing_docs if dk not in desired_keys]
        for rdk in removed_keys:
            r_kind, _, r_dterms = existing_docs[rdk]
            # Doc chunks already decremented above if their file changed; only decrement if not already handled
            if r_kind != "doc":
                for old_t in r_dterms.split():
                    df_delta[old_t] -= 1
            else:
                # Check if its file disappeared entirely
                r_file = rdk[4:].rsplit("#c", 1)[0]
                if not any(e["rel"] == r_file and e["kind"] == "doc" for e in entries):
                    for old_t in r_dterms.split():
                        df_delta[old_t] -= 1

        with conn:
            if not same_fmt:
                conn.execute("DELETE FROM lex_docs")
                conn.execute("DELETE FROM lex_df")
                conn.execute("DELETE FROM lex_fallback")
                if use_fts5:
                    conn.execute("DELETE FROM lex_fts")
                # Recompute clean df from upserts only
                df_delta.clear()
                for row in upserts:
                    for t in row[5].split():
                        df_delta[t] += 1
            else:
                if removed_keys:
                    for i in range(0, len(removed_keys), 250):
                        batch = removed_keys[i : i + 250]
                        ph = ",".join("?" for _ in batch)
                        conn.execute(f"DELETE FROM lex_docs WHERE doc_key IN ({ph})", batch)
                        if use_fts5:
                            conn.execute(f"DELETE FROM lex_fts WHERE doc_key IN ({ph})", batch)
                        else:
                            conn.execute(f"DELETE FROM lex_fallback WHERE doc_key IN ({ph})", batch)
                if upserts:
                    up_keys = [r[0] for r in upserts]
                    for i in range(0, len(up_keys), 250):
                        batch = up_keys[i : i + 250]
                        ph = ",".join("?" for _ in batch)
                        if use_fts5:
                            conn.execute(f"DELETE FROM lex_fts WHERE doc_key IN ({ph})", batch)
                        else:
                            conn.execute(f"DELETE FROM lex_fallback WHERE doc_key IN ({ph})", batch)

            if upserts:
                conn.executemany(
                    "INSERT OR REPLACE INTO lex_docs(doc_key, doc_kind, file, title, sig, distinct_terms, preview) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(r[0], r[1], r[2], r[3], r[4], r[5], r[6]) for r in upserts],
                )
                if use_fts5:
                    conn.executemany(
                        "INSERT INTO lex_fts(doc_key, doc_kind, title_toks, path_sym_toks, body_toks) "
                        "VALUES (?, ?, ?, ?, ?)",
                        [(r[0], r[1], r[7], r[8], r[9]) for r in upserts],
                    )
                else:
                    conn.executemany(
                        "INSERT OR REPLACE INTO lex_fallback(doc_key, doc_kind, title_toks, path_sym_toks, body_toks) "
                        "VALUES (?, ?, ?, ?, ?)",
                        [(r[0], r[1], r[7], r[8], r[9]) for r in upserts],
                    )

            # Apply lex_df deltas in batches
            nonzero_df = [(t, d) for t, d in df_delta.items() if d != 0]
            if nonzero_df:
                if not same_fmt:
                    pos_rows = [(t, d) for t, d in nonzero_df if d > 0]
                    if pos_rows:
                        conn.executemany("INSERT OR REPLACE INTO lex_df(term, df) VALUES (?, ?)", pos_rows)
                else:
                    terms_list = [t for t, _ in nonzero_df]
                    cur_df: dict[str, int] = {}
                    for i in range(0, len(terms_list), 300):
                        batch = terms_list[i : i + 300]
                        ph = ",".join("?" for _ in batch)
                        for t_db, df_db in conn.execute(
                            f"SELECT term, df FROM lex_df WHERE term IN ({ph})", batch
                        ).fetchall():
                            cur_df[str(t_db)] = int(df_db)
                    to_upsert: list[tuple[str, int]] = []
                    to_del: list[tuple[str]] = []
                    for t, d in nonzero_df:
                        nv = cur_df.get(t, 0) + d
                        if nv > 0:
                            to_upsert.append((t, nv))
                        elif t in cur_df:
                            to_del.append((t,))
                    if to_upsert:
                        conn.executemany("INSERT OR REPLACE INTO lex_df(term, df) VALUES (?, ?)", to_upsert)
                    if to_del:
                        conn.executemany("DELETE FROM lex_df WHERE term = ?", to_del)

            total_docs = int(conn.execute("SELECT COUNT(*) FROM lex_docs").fetchone()[0])
            code_docs = int(
                conn.execute(
                    "SELECT COUNT(*) FROM lex_docs WHERE doc_kind IN ('code', 'config', 'sql')"
                ).fetchone()[0]
            )
            conn.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                [
                    ("lex_format_version", str(LEX_FORMAT_VERSION)),
                    ("lex_mode", mode),
                    ("lex_stamp", fast_stamp),
                    ("lex_commit_head", head_sha),
                    ("lex_total_docs", str(total_docs)),
                    ("lex_total_code_docs", str(code_docs)),
                ],
            )
        return {
            "ready": True,
            "mode": mode,
            "reused": False,
            "docs": total_docs,
            "codeDocs": code_docs,
            "updatedDocs": len(upserts),
            "removedDocs": len(removed_keys),
        }
    except (sqlite3.Error, OSError):
        return {"ready": False, "mode": mode, "reused": False, "docs": 0}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _search_lex_conn(
    conn: sqlite3.Connection,
    terms: list[str],
    *,
    kinds: list[str] | None = None,
    exclude_files: set[str] | None = None,
    only_files: set[str] | None = None,
    limit: int = 20,
    term_weights: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Execute BM25 search via FTS5 when available, or pure-Python BM25 over `lex_fallback`."""
    clean_terms = list(dict.fromkeys(t.strip().lower() for t in terms if t and t.strip()))[:24]
    if not clean_terms:
        return []
    excl = exclude_files or set()
    only = only_files if only_files is not None else None
    kind_set = set(kinds) if kinds else None
    use_fts5 = fts5_available()

    hits: list[dict[str, Any]] = []
    if use_fts5:
        fts_q = _format_fts_or_query(clean_terms, max_terms=24)
        if not fts_q:
            return []
        sql = (
            "SELECT d.doc_key, d.doc_kind, d.file, d.title, d.preview, d.distinct_terms, "
            "bm25(lex_fts, 0.0, 0.0, 3.0, 2.0, 1.0) AS rank_score "
            "FROM lex_fts JOIN lex_docs d ON d.doc_key = lex_fts.doc_key "
            "WHERE lex_fts MATCH ? "
        )
        params: list[Any] = [fts_q]
        if kind_set:
            ph = ",".join("?" for _ in kind_set)
            sql += f"AND d.doc_kind IN ({ph}) "
            params.extend(sorted(kind_set))
        if only is not None:
            if not only:
                return []
            only_list = sorted(only)[:400]
            ph = ",".join("?" for _ in only_list)
            sql += f"AND d.file IN ({ph}) "
            params.extend(only_list)
        fetch_cap = max(limit * 4, 60)
        sql += "ORDER BY rank_score ASC LIMIT ?"
        params.append(fetch_cap)
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            rows = []
        tset = set(clean_terms)
        for dk, dkind, fpath, title, preview, dterms, rscore in rows:
            f_str = str(fpath)
            if f_str in excl:
                continue
            dt_set = set(str(dterms).split())
            matched = sorted(tset & dt_set)
            # SQLite FTS5 bm25() returns negative scores (more negative = stronger match).
            # On tiny repos where a query token appears in >=50% of docs, IDF <= 0; fall back to matched-term count.
            raw_pos = -float(rscore)
            score = raw_pos if raw_pos > 0.0 else (0.1 * len(matched) + 0.001)
            if term_weights and matched:
                w_boost = sum(term_weights.get(t, 1.0) for t in matched) / max(1, len(matched))
                score *= w_boost
            hits.append({
                "docKey": str(dk),
                "kind": str(dkind),
                "file": f_str,
                "title": str(title),
                "score": round(score, 4),
                "matchedTerms": matched[:10],
                "preview": str(preview),
            })
        hits.sort(key=lambda h: (-h["score"], h["file"], h["docKey"]))
        return hits[:limit]

    # Graceful non-FTS5 fallback using lex_fallback + lex_df
    total_row = conn.execute("SELECT COUNT(*) FROM lex_docs").fetchone()
    n_docs = max(1, int(total_row[0]) if total_row else 1)
    ph_t = ",".join("?" for _ in clean_terms)
    df_map = {
        str(t): int(df)
        for t, df in conn.execute(f"SELECT term, df FROM lex_df WHERE term IN ({ph_t})", clean_terms).fetchall()
    }
    idf_map = {
        t: math.log(1.0 + (n_docs - df_map.get(t, 1) + 0.5) / (df_map.get(t, 1) + 0.5))
        for t in clean_terms
    }
    sql = (
        "SELECT d.doc_key, d.doc_kind, d.file, d.title, d.preview, "
        "f.title_toks, f.path_sym_toks, f.body_toks "
        "FROM lex_fallback f JOIN lex_docs d ON d.doc_key = f.doc_key WHERE 1=1 "
    )
    params = []
    if kind_set:
        ph = ",".join("?" for _ in kind_set)
        sql += f"AND d.doc_kind IN ({ph}) "
        params.extend(sorted(kind_set))
    if only is not None:
        if not only:
            return []
        only_list = sorted(only)[:400]
        ph = ",".join("?" for _ in only_list)
        sql += f"AND d.file IN ({ph}) "
        params.extend(only_list)
    for dk, dkind, fpath, title, preview, t_toks, p_toks, b_toks in conn.execute(sql, params).fetchall():
        f_str = str(fpath)
        if f_str in excl:
            continue
        tc = collections.Counter(str(t_toks).split())
        pc = collections.Counter(str(p_toks).split())
        bc = collections.Counter(str(b_toks).split())
        sc = 0.0
        matched: list[str] = []
        for t in clean_terms:
            tf = 3.0 * tc.get(t, 0) + 2.0 * pc.get(t, 0) + 1.0 * bc.get(t, 0)
            if tf > 0:
                matched.append(t)
                tw = (term_weights or {}).get(t, 1.0)
                sc += tw * idf_map[t] * ((tf * 2.2) / (tf + 1.2))
        if sc > 0:
            hits.append({
                "docKey": str(dk),
                "kind": str(dkind),
                "file": f_str,
                "title": str(title),
                "score": round(sc, 4),
                "matchedTerms": sorted(matched)[:10],
                "preview": str(preview),
            })
    hits.sort(key=lambda h: (-h["score"], h["file"], h["docKey"]))
    return hits[:limit]


def _resolve_disk_path(root: Path, sib: dict[str, dict[str, Any]] | None, rel_key: str) -> Path | None:
    if ":" in rel_key and not Path(rel_key).drive:
        alias, inner = rel_key.split(":", 1)
        sinfo = (sib or {}).get(alias)
        if sinfo and sinfo.get("available"):
            sp = Path(sinfo["path"])
            src_base = str(sinfo.get("srcBase") or "").strip("/")
            cand = (sp / src_base / inner) if src_base else (sp / inner)
            if cand.is_file():
                return cand
            cand2 = sp / inner
            if cand2.is_file():
                return cand2
        return None
    p = root / rel_key
    return p if p.is_file() else None


def extract_bridge_terms(
    root: Path,
    seed_files: list[str],
    sib: dict[str, dict[str, Any]] | None = None,
    *,
    seed_spans: dict[str, tuple[int, int]] | None = None,
    seed_weights: dict[str, float] | None = None,
    max_terms: int = 12,
) -> list[dict[str, Any]]:
    """SAG2 statistical bridge-term extraction over seed files using global SQLite `lex_df`.

    Formula:
        score(t, d) = (1 + log(tf)) * log(1 + (N - df + 0.5)/(df + 0.5)) * (1 + g_q) * w_r * beta_kind
    Strict admission gate:
        2 <= df(t) <= min(12, max(6, int(0.015 * N)))
    """
    if not seed_files:
        return []
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta").fetchall()}
        n_total = max(1, int(meta.get("lex_total_docs") or 0))
        n_code = max(1, int(meta.get("lex_total_code_docs") or n_total))
        bridge_df_cap = min(12, max(6, int(0.015 * max(n_code, 20))))

        seed_stems = {
            Path(sf.split(":", 1)[-1]).stem.lower()
            for sf in seed_files
            if sf
        }
        per_seed_tf: list[tuple[str, collections.Counter[str], set[str], set[str], float]] = []
        cand_terms: set[str] = set()

        for sf in seed_files[:8]:
            fp = _resolve_disk_path(root, sib, sf)
            if fp is None:
                continue
            raw = read_text(fp)
            if not raw.strip():
                continue
            sp = (seed_spans or {}).get(sf)
            if sp and sp[0] > 0:
                lines = raw.splitlines()
                s_idx = max(0, sp[0] - 1)
                e_idx = min(len(lines), sp[1])
                active_txt = _strip_import_package_lines("\n".join(lines[s_idx:e_idx]))
                tf_ctr = collections.Counter(tokenize_code_and_text(active_txt, for_bridge=True))
                specials = _extract_special_bridge_set(active_txt)
                span_terms = set(tf_ctr.keys())
            else:
                clean_raw = _strip_import_package_lines(raw)
                tf_ctr = collections.Counter(tokenize_code_and_text(clean_raw, for_bridge=True))
                specials = _extract_special_bridge_set(clean_raw)
                span_terms = set()
            wr = float((seed_weights or {}).get(sf, 1.0))
            per_seed_tf.append((sf, tf_ctr, specials, span_terms, wr))
            for t in tf_ctr:
                if t in _BRIDGE_STOPWORDS or t in seed_stems or _is_bridge_noise_term(t):
                    continue
                is_comp = any(c in t for c in (":", ".", "/", "_", "-"))
                if (is_comp and len(t) >= 5) or (not is_comp and len(t) >= 4):
                    if not t.isdigit():
                        cand_terms.add(t)

        if not cand_terms:
            return []

        df_map: dict[str, int] = {}
        cands_sorted = sorted(cand_terms)
        for i in range(0, len(cands_sorted), 300):
            batch = cands_sorted[i : i + 300]
            ph = ",".join("?" for _ in batch)
            for t_db, df_db in conn.execute(
                f"SELECT term, df FROM lex_df WHERE term IN ({ph})", batch
            ).fetchall():
                df_map[str(t_db)] = int(df_db)

        best_by_term: dict[str, dict[str, Any]] = {}
        for sf, tf_ctr, specials, span_terms, wr in per_seed_tf:
            for t, tf in tf_ctr.items():
                df = df_map.get(t, 0)
                if df < 2 or df > bridge_df_cap:
                    continue
                if t not in cand_terms:
                    continue
                idf = math.log(1.0 + (n_total - df + 0.5) / (df + 0.5))
                gq = 1.0 if t in span_terms else 0.0
                is_spec = (t in specials or ":" in t or t.startswith("/")) and not _is_bridge_noise_term(t)
                beta = 1.30 if is_spec else 1.0
                score = (1.0 + math.log(max(1, tf))) * idf * (1.0 + gq) * wr * beta
                prev = best_by_term.get(t)
                if prev is None or score > prev["score"]:
                    best_by_term[t] = {
                        "term": t,
                        "score": round(score, 4),
                        "df": df,
                        "tf": tf,
                        "seedFile": sf,
                        "isSpecial": bool(is_spec),
                        "inSlice": bool(gq > 0),
                    }

        ranked = sorted(
            best_by_term.values(),
            key=lambda x: (-x["score"], x["df"], x["term"]),
        )
        return ranked[:max_terms]
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def retrieve_bridge_candidates(
    root: Path,
    seed_files: list[str],
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None = None,
    *,
    seed_spans: dict[str, tuple[int, int]] | None = None,
    max_terms: int = 12,
    per_term_limit: int = 8,
    max_candidates: int = 24,
) -> dict[str, Any]:
    """Extract statistical bridge terms from `seed_files` and retrieve round-robin interleaved peer files."""
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    if not idx_stat.get("ready"):
        return {"bridgeTerms": [], "candidates": [], "mode": idx_stat.get("mode", "fallback")}

    bridge_terms = extract_bridge_terms(
        root,
        seed_files,
        sib or {},
        seed_spans=seed_spans,
        max_terms=max_terms,
    )
    if not bridge_terms:
        return {"bridgeTerms": [], "candidates": [], "mode": idx_stat.get("mode", "fallback")}

    conn = open_store(root, create=False)
    if conn is None:
        return {"bridgeTerms": bridge_terms, "candidates": [], "mode": idx_stat.get("mode", "fallback")}
    try:
        excl = set(seed_files)
        per_term_lists: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for bt in bridge_terms:
            hits = _search_lex_conn(
                conn,
                [bt["term"]],
                kinds=["code", "config", "sql"],
                exclude_files=excl,
                limit=per_term_limit,
            )
            if hits:
                per_term_lists.append((bt, hits))

        # Per-term round-robin interleaving (prevents one bridge term from monopolizing the candidate pool)
        by_file: dict[str, dict[str, Any]] = {}
        ordered_files: list[str] = []
        max_len = max((len(lst) for _, lst in per_term_lists), default=0)
        for pos in range(max_len):
            for bt, lst in per_term_lists:
                if pos >= len(lst):
                    continue
                h = lst[pos]
                f = h["file"]
                if f not in by_file:
                    if len(ordered_files) >= max_candidates:
                        continue
                    ordered_files.append(f)
                    by_file[f] = {
                        "file": f,
                        "kind": h["kind"],
                        "score": 0.0,
                        "bridgeTerms": [],
                        "isSpecial": False,
                    }
                rec = by_file[f]
                if bt["term"] not in rec["bridgeTerms"]:
                    rec["bridgeTerms"].append(bt["term"])
                    rec["score"] = round(rec["score"] + bt["score"] * (1.0 / (pos + 1.0)), 4)
                    if bt["isSpecial"]:
                        rec["isSpecial"] = True

        # Preserve round-robin diversity while preferring multi-term bridge agreement
        candidates = [by_file[f] for f in ordered_files]
        candidates.sort(key=lambda c: (-len(c["bridgeTerms"]), -c["score"], c["file"]))
        return {
            "bridgeTerms": bridge_terms,
            "candidates": candidates[:max_candidates],
            "mode": idx_stat.get("mode", "fallback"),
        }
    except sqlite3.Error:
        return {"bridgeTerms": bridge_terms, "candidates": [], "mode": idx_stat.get("mode", "fallback")}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def search_why_docs_and_commits(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None,
    anchors: list[str],
    exclude_files: set[str] | None = None,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    """Multi-hop WHY retrieval over indexed `doc` and `commit` chunks using confirmed table/MQ/cache/perm/bridge anchors."""
    clean_anchors = list(dict.fromkeys(
        a.strip().lower() for a in anchors if a and len(a.strip()) >= 4 and a.strip().lower() not in _BRIDGE_STOPWORDS
    ))[:12]
    if not clean_anchors:
        return []
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    if not idx_stat.get("ready"):
        return []
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        hits = _search_lex_conn(
            conn,
            clean_anchors,
            kinds=["doc", "commit"],
            exclude_files=exclude_files or set(),
            limit=max_items * 2,
        )
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for h in hits:
            if not h["matchedTerms"]:
                continue
            if h["kind"] == "doc":
                sig = f"doc:{h['file']}:{h['title']}"
                if sig in seen:
                    continue
                seen.add(sig)
                out.append({
                    "source": "adr_or_doc_anchor",
                    "file": h["file"],
                    "title": h["title"],
                    "matchedAnchors": h["matchedTerms"][:4],
                    "summary": f"{h['title']}: {h['preview'][:150]}" if h["title"] else h["preview"][:180],
                })
            else:
                sig = f"git:{h['file']}"
                if sig in seen:
                    continue
                seen.add(sig)
                out.append({
                    "source": "git_commit_anchor",
                    "sha": h["file"],
                    "matchedAnchors": h["matchedTerms"][:4],
                    "summary": h["title"][:180],
                })
            if len(out) >= max_items:
                break
        return out
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def search_doc_nodes_bm25(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None,
    query: str,
    graph_dir_rel: str = "docs/cotouch",
    limit: int = 8,
) -> list[tuple[str, float]]:
    """Return `[(doc_rel_under_graph_dir, bm25_score), ...]` for upgrading `cotouch query --impact`."""
    toks = tokenize_code_and_text(query)
    if not toks:
        return []
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    if not idx_stat.get("ready"):
        return []
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        hits = _search_lex_conn(conn, toks, kinds=["doc"], limit=limit * 3)
        prefix = graph_dir_rel.strip("/") + "/"
        best: dict[str, float] = {}
        for h in hits:
            f = h["file"]
            if f.startswith(prefix):
                rel_doc = f[len(prefix):]
                if rel_doc != "README.md":
                    best[rel_doc] = max(best.get(rel_doc, 0.0), float(h["score"]))
        return sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def recover_low_fe_candidates(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None,
    unmatched_routes: list[dict[str, Any]],
    unparsed_api_files: list[str],
    backend_perms: list[str] | None = None,
    max_candidates: int = 15,
) -> list[dict[str, Any]]:
    """Heuristic FE candidate recovery when `LOW_FE_EXTRACTION` fires (always tagged `[HEURISTIC]`)."""
    if not unparsed_api_files or (not unmatched_routes and not backend_perms):
        return []
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    if not idx_stat.get("ready"):
        return []
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        # Collect rare tail segments from unmatched backend routes + backend permission codes
        seg_to_routes: dict[str, list[str]] = collections.defaultdict(list)
        for r in unmatched_routes[:200]:
            ep = f"{r.get('method', 'ANY')} {r.get('path', '')}".strip()
            path = str(r.get("path") or "")
            segs = [
                s.strip("{}:").lower()
                for s in path.split("/")
                if s.strip() and not s.startswith(("{", ":"))
            ]
            for s in segs[-2:]:
                if len(s) >= 4 and s not in _GENERIC_ROUTE_SEGS and s not in _BRIDGE_STOPWORDS:
                    if ep not in seg_to_routes[s]:
                        seg_to_routes[s].append(ep)
            # Also allow exact 2-segment suffix (e.g. "/order/cancel")
            if len(segs) >= 2:
                suf = f"/{segs[-2]}/{segs[-1]}"
                if ep not in seg_to_routes[suf]:
                    seg_to_routes[suf].append(ep)

        perm_set = {p.strip().lower() for p in (backend_perms or ()) if len(p.strip()) >= 5}
        query_terms = list(seg_to_routes.keys())[:30] + sorted(perm_set)[:20]
        if not query_terms:
            return []

        only_set = set(unparsed_api_files)
        # Run in batches of 20 terms to stay inside FTS5 query limits
        by_file: dict[str, dict[str, Any]] = {}
        for i in range(0, len(query_terms), 20):
            batch = query_terms[i : i + 20]
            hits = _search_lex_conn(
                conn,
                batch,
                kinds=["code"],
                only_files=only_set,
                limit=max_candidates * 2,
            )
            for h in hits:
                f = h["file"]
                rec = by_file.setdefault(f, {
                    "confidence": "HEURISTIC",
                    "frontendFile": f,
                    "score": 0.0,
                    "matchedTokens": [],
                    "candidateRoutes": [],
                    "candidatePermissions": [],
                })
                rec["score"] = round(rec["score"] + float(h["score"]), 4)
                for mt in h["matchedTerms"]:
                    if mt not in rec["matchedTokens"]:
                        rec["matchedTokens"].append(mt)
                    for ep in seg_to_routes.get(mt, ())[:4]:
                        if ep not in rec["candidateRoutes"] and len(rec["candidateRoutes"]) < 6:
                            rec["candidateRoutes"].append(ep)
                    if mt in perm_set and mt not in rec["candidatePermissions"] and len(rec["candidatePermissions"]) < 6:
                        rec["candidatePermissions"].append(mt)

        results = [
            rec for rec in by_file.values()
            if rec["candidateRoutes"] or rec["candidatePermissions"]
        ]
        results.sort(key=lambda r: (-len(r["candidateRoutes"]) - len(r["candidatePermissions"]), -r["score"], r["frontendFile"]))
        return results[:max_candidates]
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def run_search(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]] | None = None,
    *,
    query: str = "",
    terms: list[str] | None = None,
    exclude_files: list[str] | None = None,
    kinds: list[str] | None = None,
    expand_bridges: bool = False,
    limit: int = 15,
) -> dict[str, Any]:
    """Agentic SAG2 bounded lexical + optional 1-round statistical bridge-term search."""
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    mode = str(idx_stat.get("mode", "fallback"))
    q_toks = tokenize_code_and_text(query) if query else []
    explicit_terms: list[str] = []
    term_weights: dict[str, float] = {}
    for raw_t in (terms or ()):
        s = raw_t.strip()
        if not s:
            continue
        low = s.lower()
        explicit_terms.append(low)
        term_weights[low] = 1.6
        for sub in tokenize_code_and_text(s):
            if sub not in term_weights:
                explicit_terms.append(sub)
                term_weights[sub] = 1.25
    all_terms = list(dict.fromkeys(explicit_terms + q_toks))
    valid_kinds = [k for k in (kinds or ()) if k in ("code", "config", "sql", "doc", "commit")] or None
    excl_set = {f.strip().replace("\\", "/").lstrip("./") for f in (exclude_files or ()) if f and f.strip()}
    lim = max(1, min(100, int(limit)))

    hits: list[dict[str, Any]] = []
    if idx_stat.get("ready") and all_terms:
        conn = open_store(root, create=False)
        if conn is not None:
            try:
                hits = _search_lex_conn(
                    conn,
                    all_terms,
                    kinds=valid_kinds,
                    exclude_files=excl_set,
                    limit=lim,
                    term_weights=term_weights or None,
                )
            finally:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    bridge_terms_out: list[dict[str, Any]] = []
    bridge_hits_out: list[dict[str, Any]] = []
    if expand_bridges and hits:
        seed_code_files = [
            h["file"] for h in hits
            if h["kind"] in ("code", "config", "sql")
        ][:3]
        if seed_code_files:
            br = retrieve_bridge_candidates(
                root,
                seed_code_files,
                prof,
                sib or {},
                max_terms=10,
                per_term_limit=6,
                max_candidates=12,
            )
            bridge_terms_out = br["bridgeTerms"]
            seen_round1 = {h["file"] for h in hits} | excl_set
            for cand in br["candidates"]:
                if cand["file"] in seen_round1:
                    continue
                if not cand.get("isSpecial") and len(cand.get("bridgeTerms") or ()) < 2:
                    continue
                bridge_hits_out.append({
                    "file": cand["file"],
                    "kind": cand["kind"],
                    "hop": 2,
                    "confidence": "HEURISTIC",
                    "score": cand["score"],
                    "bridgeTerms": cand["bridgeTerms"][:5],
                })

    md: list[str] = [
        f"## CoTouch Lexical Search (`{len(hits)}` hits · backend=`{mode}`"
        + (f" · `+{len(bridge_hits_out)}` hop-2 bridge hits" if bridge_hits_out else "")
        + ")",
        "",
    ]
    if query:
        md.append(f"- **Query**: `{query}`")
    if terms:
        md.append(f"- **Bridge Terms**: " + ", ".join(f"`{t}`" for t in terms[:10]))
    if exclude_files:
        md.append(f"- **Excluded Files**: `{len(excl_set)}`")
    md.append("")
    if not hits:
        md.append("_No matching indexed documents found._")
    else:
        for idx, h in enumerate(hits, 1):
            mt_s = f" · matched: `{', '.join(h['matchedTerms'][:5])}`" if h["matchedTerms"] else ""
            md.append(f"{idx}. **[{h['kind']}] `{h['file']}`** (`{h['title']}`, score={h['score']:.2f}){mt_s}")
            if h["preview"]:
                md.append(f"   > {h['preview'][:160]}")
    if bridge_hits_out:
        md.append("")
        md.append("### Hop-2 Statistical Bridge Candidates `[HEURISTIC]`")
        for bh in bridge_hits_out[:10]:
            md.append(f"- **`{bh['file']}`** ({bh['kind']}) — shared rare terms: `{', '.join(bh['bridgeTerms'])}`")

    return {
        "ok": True,
        "schemaVersion": 1,
        "query": query,
        "terms": list(terms or []),
        "ftsBackend": mode,
        "totalHits": len(hits),
        "hits": hits,
        "bridgeTerms": bridge_terms_out,
        "bridgeExpandedHits": bridge_hits_out,
        "markdown": "\n".join(md),
    }


def run_locate(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]] | None,
    query: str,
    cg: dict[str, Any] | None = None,
    *,
    limit: int = 8,
) -> dict[str, Any]:
    """Natural-language / business-intent locator: FTS5 BM25 seed discovery -> deterministic graph neighborhood."""
    from .brief import build_brief

    q_clean = (query or "").strip()
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    mode = str(idx_stat.get("mode", "fallback"))
    lim = max(1, min(30, int(limit)))

    if not q_clean:
        return {
            "ok": True,
            "schemaVersion": 1,
            "found": False,
            "query": "",
            "ftsBackend": mode,
            "seedMatches": [],
            "routeMatches": [],
            "tableMatches": [],
            "graphImpact": {},
            "recommendedCommand": "",
            "markdown": "_Empty query; pass a business concept, error code, route fragment, or natural-language description._",
        }

    q_toks = tokenize_code_and_text(q_clean)
    code_hits: list[dict[str, Any]] = []
    doc_hits: list[dict[str, Any]] = []
    if idx_stat.get("ready") and q_toks:
        conn = open_store(root, create=False)
        if conn is not None:
            try:
                code_hits = _search_lex_conn(conn, q_toks, kinds=["code", "sql", "config"], limit=lim)
                doc_hits = _search_lex_conn(conn, q_toks, kinds=["doc", "commit"], limit=4)
            finally:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    # Also match HTTP endpoints & DB tables directly in the code graph if available
    route_matches: list[dict[str, Any]] = []
    table_matches: list[str] = []
    if cg:
        q_tok_set = {t for t in q_toks if len(t) >= 2}
        nodes_meta = cg.get("nodes") or {}
        for nid, meta in sorted(nodes_meta.items()):
            if nid.startswith("api:"):
                ep_text = f"{nid[4:]} {meta.get('handler', '')} {meta.get('file', '')}".lower()
                ep_toks = set(tokenize_code_and_text(ep_text))
                overlap = q_tok_set & ep_toks
                if overlap:
                    route_matches.append({
                        "endpoint": nid[4:],
                        "file": meta.get("file", ""),
                        "handler": meta.get("handler", ""),
                        "matchedTerms": sorted(overlap)[:6],
                    })
        route_matches.sort(key=lambda r: (-len(r["matchedTerms"]), r["endpoint"]))
        route_matches = route_matches[:6]
        for tbl in sorted((cg.get("tables") or {}).keys()):
            tbl_toks = set(tokenize_code_and_text(tbl))
            if q_tok_set & tbl_toks:
                table_matches.append(tbl)
        table_matches = table_matches[:6]

    # Pick top 1-3 code seeds and run deterministic brief graph analysis around them
    top_code_seeds: list[str] = []
    for h in code_hits:
        if h["kind"] == "code" and h["file"] not in top_code_seeds:
            top_code_seeds.append(h["file"])
            if len(top_code_seeds) >= 3:
                break
    if not top_code_seeds and route_matches:
        for rm in route_matches:
            if rm["file"] and rm["file"] not in top_code_seeds:
                top_code_seeds.append(rm["file"])
                if len(top_code_seeds) >= 2:
                    break

    graph_impact: dict[str, Any] = {}
    if top_code_seeds and cg is not None:
        br = build_brief(
            root, prof, graph_dir, sib or {},
            targets=top_code_seeds, cg=cg, include_lexical_bridges=False,
        )
        graph_impact = {
            "seedTargets": top_code_seeds,
            "tier": br.get("tier", "T1"),
            "decision": br.get("decision") or {"verdict": "ALLOW", "reasons": []},
            "mustCheckTouchpoints": (br.get("mustCheckTouchpoints") or [])[:8],
            "upstreamEntrypoints": (br.get("upstreamEntrypoints") or [])[:6],
            "tableWriteChannels": (br.get("tableWriteChannels") or [])[:4],
            "storeWriteChannels": (br.get("storeWriteChannels") or [])[:4],
            "invisibleChannels": br.get("invisibleChannels") or {},
        }

    seed_matches = code_hits[:lim] + [h for h in doc_hits if h["file"] not in {x["file"] for x in code_hits}][:3]
    found = bool(seed_matches or route_matches or table_matches)
    rec_cmd = f"cotouch brief {top_code_seeds[0]}" if top_code_seeds else ""

    md: list[str] = [
        f"## CoTouch Locate: `{q_clean}` (`{len(code_hits)}` code/config/sql hits · backend=`{mode}`)",
        "",
    ]
    if not found:
        md.append("_No matching code, routes, tables, or docs found. Try broader keywords or run `cotouch route-map`._")
    else:
        if code_hits:
            md.append("### Top Candidate Files (BM25)")
            for i, h in enumerate(code_hits[:lim], 1):
                mt_s = f" — `{', '.join(h['matchedTerms'][:5])}`" if h["matchedTerms"] else ""
                md.append(f"{i}. **[{h['kind']}] `{h['file']}`** (score={h['score']:.2f}){mt_s}")
        if route_matches:
            md.append("")
            md.append("### Matched HTTP Routes")
            for rm in route_matches[:5]:
                md.append(f"- **`{rm['endpoint']}`** (`{rm['file']}`)")
        if table_matches:
            md.append("")
            md.append("### Matched Database Tables")
            md.append("- " + ", ".join(f"`{t}`" for t in table_matches))
        if graph_impact:
            dec = graph_impact.get("decision") or {}
            md.append("")
            md.append(f"### Deterministic Graph Impact Around Top Seed(s) (`{dec.get('verdict', 'ALLOW')}`)")
            for tp in (graph_impact.get("mustCheckTouchpoints") or [])[:6]:
                rsn = "; ".join((tp.get("reasons") or ())[:2])
                md.append(f"- **`{tp['file']}`** (`{tp.get('role', '')}`, hop={tp.get('hop', '?')})" + (f" — {rsn}" if rsn else ""))
            byp = [
                f"`{bw['file']}` ({tw['tables'][0]})"
                for tw in (graph_impact.get("tableWriteChannels") or ())
                if tw.get("tables")
                for bw in (tw.get("bypassAndAsyncWriters") or ())[:3]
            ]
            if byp:
                md.append(f"- **Bypass/Async Writers**: " + ", ".join(byp[:5]))
        if doc_hits:
            md.append("")
            md.append("### Related Docs / ADRs / Commits")
            for dh in doc_hits[:3]:
                md.append(f"- **[{dh['kind']}] `{dh['file']}`**: {dh['title'][:120]}")
        if rec_cmd:
            md.append("")
            md.append(f"**Next Step**: Run `{rec_cmd}` for the full pre-edit brief.")

    return {
        "ok": True,
        "schemaVersion": 1,
        "found": found,
        "query": q_clean,
        "ftsBackend": mode,
        "seedMatches": seed_matches,
        "routeMatches": route_matches,
        "tableMatches": table_matches,
        "graphImpact": graph_impact,
        "recommendedCommand": rec_cmd,
        "markdown": "\n".join(md),
    }


def _strip_regex_escapes_for_query(raw: str) -> str:
    # Strip regex escape sequences like \b, \s+, \d+, \w before tokenizing Grep patterns
    cleaned = re.sub(r"\\[bBdDsSwW]", " ", raw or "")
    cleaned = re.sub(r"[\\^$*+?()\[\]{}|]", " ", cleaned)
    return cleaned.strip()


def try_enrich_query_from_store(
    root: Path,
    query: str,
    limit: int = 5,
) -> dict[str, Any] | None:
    """Fast read-only SQLite lookup for `PreToolUse` (Grep/Glob) enrichment.

    Never triggers a cold scan; returns None immediately if `.git/cotouch.sqlite` does not exist
    or has no useful matches for `query`.
    """
    q_clean = _strip_regex_escapes_for_query(query)
    if not q_clean or len(q_clean) < 2:
        return None
    sp = sqlite_db_path(root)
    if not sp.is_file():
        return None

    terms = [
        t for t in tokenize_code_and_text(q_clean)
        if len(t) >= 2 and t not in _FTS_STOPWORDS
    ]
    if not terms:
        return None

    try:
        try:
            conn = sqlite3.connect(f"file:{sp.as_posix()}?mode=ro", uri=True, timeout=0.5)
        except sqlite3.Error:
            conn = sqlite3.connect(str(sp), timeout=0.5)
    except sqlite3.Error:
        return None

    try:
        with contextlib.closing(conn):
            hits: list[dict[str, Any]] = []
            # 1. Primary path: SQLite FTS5 / fallback BM25 over lex_docs
            try:
                cnt_row = conn.execute("SELECT COUNT(*) FROM lex_docs").fetchone()
                has_lex = bool(cnt_row and int(cnt_row[0]) > 0)
            except sqlite3.Error:
                has_lex = False

            if has_lex:
                raw_hits = _search_lex_conn(conn, terms, kinds=["code", "sql", "config"], limit=limit)
                seen_files: set[str] = set()
                for h in raw_hits:
                    f = h.get("file") or ""
                    if f and f not in seen_files:
                        seen_files.add(f)
                        hits.append({"file": f, "kind": h.get("kind", "code"), "score": h.get("score", 0.0)})

            # 2. Fallback path: match directly against indexed graph `nodes` when lex_docs isn't populated yet
            if not hits:
                try:
                    t_lows = [t.lower() for t in terms[:8] if len(t) >= 3]
                    if t_lows:
                        ph = ",".join("?" for _ in t_lows)
                        rows = conn.execute(
                            f"SELECT DISTINCT file, role FROM nodes WHERE file != '' AND short_name IN ({ph}) LIMIT ?",
                            t_lows + [limit],
                        ).fetchall()
                        for f, role in rows:
                            hits.append({"file": str(f), "kind": str(role or "code"), "score": 1.0})
                        if not hits:
                            like_tok = t_lows[0]
                            rows2 = conn.execute(
                                "SELECT DISTINCT file, role FROM nodes WHERE file != '' AND (short_name LIKE ? OR lower(file) LIKE ?) LIMIT ?",
                                (f"%{like_tok}%", f"%{like_tok}%", limit),
                            ).fetchall()
                            for f, role in rows2:
                                hits.append({"file": str(f), "kind": str(role or "code"), "score": 0.5})
                except sqlite3.Error:
                    pass

            if not hits:
                return None

            # 3. Enrich top 3 matched files with coupled tables, HTTP routes, AOP aspects, and same-table bypass writers
            top_files = [h["file"] for h in hits[:3]]
            tables: list[str] = []
            routes: list[str] = []
            aop_aspects: list[str] = []
            bypass_writers: list[str] = []
            coupled_fe: list[str] = []
            try:
                ph_f = ",".join("?" for _ in top_files)
                node_rows = conn.execute(
                    f"SELECT node_id, file, role FROM nodes WHERE file IN ({ph_f})",
                    top_files,
                ).fetchall()
                seed_nids = [str(r[0]) for r in node_rows]
                if seed_nids:
                    ph_n = ",".join("?" for _ in seed_nids)
                    out_edges = conn.execute(
                        f"SELECT source, target, relation FROM edges WHERE source IN ({ph_n}) LIMIT 200",
                        seed_nids,
                    ).fetchall()
                    in_edges = conn.execute(
                        f"SELECT source, target, relation FROM edges WHERE target IN ({ph_n}) LIMIT 200",
                        seed_nids,
                    ).fetchall()
                    table_nids: set[str] = {n for n in seed_nids if n.startswith("db:table:")}
                    api_nids: set[str] = {n for n in seed_nids if n.startswith("api:")}
                    for src, tgt, rel in out_edges:
                        tgt_s = str(tgt)
                        if rel in ("WRITES_TABLE", "READS_TABLE", "LOCKS_TABLE") and tgt_s.startswith("db:table:"):
                            table_nids.add(tgt_s)
                        elif rel in ("CALLS_HTTP", "EXPOSES_ENDPOINT") and tgt_s.startswith("api:"):
                            api_nids.add(tgt_s)
                    for src, tgt, rel in in_edges:
                        src_s = str(src)
                        if rel == "ADVISES":
                            aop_aspects.append(src_s.rsplit(":", 1)[-1])
                        elif rel in ("HANDLED_BY", "CALLS_HTTP", "EXPOSES_ENDPOINT") and src_s.startswith("api:"):
                            api_nids.add(src_s)
                    tables = sorted(t[9:] for t in table_nids)[:6]
                    routes = sorted(a[4:] for a in api_nids)[:5]

                    # Same-table bypass/async writers
                    if table_nids:
                        tn_list = sorted(table_nids)[:6]
                        ph_t = ",".join("?" for _ in tn_list)
                        wr_rows = conn.execute(
                            f"SELECT DISTINCT n.file, n.role, e.target FROM edges e "
                            f"JOIN nodes n ON n.node_id = e.source "
                            f"WHERE e.relation IN ('WRITES_TABLE', 'LOCKS_TABLE') AND e.target IN ({ph_t}) LIMIT 60",
                            tn_list,
                        ).fetchall()
                        top_set = set(top_files)
                        for wf, wrole, wtgt in wr_rows:
                            wf_s = str(wf)
                            wr_s = str(wrole or "")
                            if not wf_s or wf_s in top_set:
                                continue
                            if wr_s in ("job", "listener", "mq_consumer", "scheduled", "async") or any(
                                kw in Path(wf_s).stem for kw in ("Job", "Task", "Consumer", "Receiver", "Listener", "Cron", "Worker")
                            ):
                                entry = f"{wf_s} ({str(wtgt)[9:]})"
                                if entry not in bypass_writers:
                                    bypass_writers.append(entry)

                    # Cross-repo / frontend callers of matched API endpoints
                    if api_nids:
                        an_list = sorted(api_nids)[:6]
                        ph_a = ",".join("?" for _ in an_list)
                        fe_rows = conn.execute(
                            f"SELECT DISTINCT n.file FROM edges e "
                            f"JOIN nodes n ON n.node_id = e.source "
                            f"WHERE e.relation = 'CALLS_HTTP' AND e.target IN ({ph_a}) LIMIT 20",
                            an_list,
                        ).fetchall()
                        top_set = set(top_files)
                        for (ff,) in fe_rows:
                            ff_s = str(ff)
                            if ff_s and ff_s not in top_set and ff_s not in coupled_fe:
                                coupled_fe.append(ff_s)
            except sqlite3.Error:
                pass

            return {
                "query": q_clean,
                "terms": terms[:8],
                "hits": hits[:limit],
                "tables": tables,
                "routes": routes,
                "aopAspects": sorted(set(aop_aspects))[:4],
                "bypassWriters": bypass_writers[:4],
                "coupledFrontend": coupled_fe[:4],
            }
    except sqlite3.Error:
        return None

