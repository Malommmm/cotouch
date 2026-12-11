"""Inventory scanner: denominators, structural Spring route parsing, code graph, hotspots.

Accuracy notes (be honest in docs): Spring MVC routes use a balanced-delimiter annotation
parser (arrays, no-arg mappings, `method=` attributes, comments; non-literal routes are
reported, never guessed). FastAPI / NestJS / Go routes and FE->API calls are regex
heuristics and are tagged INFERRED unless matched exactly.
"""
from __future__ import annotations

import collections
import datetime
import hashlib
import itertools
import json
import re
import time
from pathlib import Path
from typing import Any

from .cache import (
    RACY_WINDOW_NS,
    _quick_content_hash,
    load_file_records_cache,
    save_cached_scan,
    save_file_records_cache,
    try_load_cached_scan,
    try_load_git_fast_scan,
)
from .common import glob_match, read_text, walk_source
from .channels import wire_invisible_channels
from .contracts import (
    analyze_go_file,
    analyze_jvm_file,
    analyze_python_file,
    analyze_ts_file,
    parse_mapper_xml_v2,
    resolve_ts_import,
    strip_comments_preserve_strings,
    unwrap_dto_type_names,
    wire_jvm_and_xml_edges,
)
from .gateway import (
    extract_gateway_rewrites,
    extract_grpc_refs,
    load_external_snapshots,
    parse_go_routes_with_groups,
    parse_proto_file,
    rewrite_url_candidates,
)
from .ts_ast import ast_backend_status

# ----------------------------------------------------------------------------- Spring parser
# Ported from a production-proven, stdlib-only exporter: no regex guessing of routes.

_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_MAPPINGS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT",
             "DeleteMapping": "DELETE", "PatchMapping": "PATCH", "RequestMapping": None}


def _without_comments(source: str) -> str:
    return _TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m.group()) if m.group().startswith(("//", "/*")) else m.group(), source)


def _balanced_end(source: str, start: int) -> int:
    pairs = {"(": ")", "{": "}", "[": "]"}
    stack = [pairs[source[start]]]
    i = start + 1
    while i < len(source):
        ch = source[i]
        if ch in ('"', "'"):
            q = ch
            i += 1
            while i < len(source):
                if source[i] == "\\":
                    i += 2
                elif source[i] == q:
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in ")}]":
            if not stack or stack.pop() != ch:
                raise ValueError("Unbalanced Java delimiters")
            if not stack:
                return i + 1
        i += 1
    raise ValueError("Unterminated Java delimiters")


def _annotation(source: str, index: int) -> tuple[tuple[str, str], int]:
    m = re.match(r"@([\w.]+)", source[index:])
    if not m:
        raise ValueError("Invalid annotation")
    name = m.group(1).split(".")[-1]
    end = index + m.end()
    while end < len(source) and source[end].isspace():
        end += 1
    if end < len(source) and source[end] == "(":
        close = _balanced_end(source, end)
        return (name, source[end + 1:close - 1]), close
    return (name, ""), end


def _split_args(text: str) -> list[str]:
    parts, start, i = [], 0, 0
    while i < len(text):
        if text[i] == '"':
            m = _STRING.match(text, i)
            if not m:
                raise ValueError("Unterminated string literal")
            i = m.end()
        elif text[i] in "({[":
            i = _balanced_end(text, i)
        elif text[i] == ",":
            parts.append(text[start:i].strip())
            i += 1
            start = i
        else:
            i += 1
    if text[start:].strip():
        parts.append(text[start:].strip())
    return parts


def _attributes(text: str) -> dict[str, str]:
    res: dict[str, str] = {}
    for part in _split_args(text):
        m = re.match(r"^(\w+)\s*=([\s\S]*)$", part)
        if m:
            res[m.group(1)] = m.group(2).strip()
        else:
            res["value"] = part
    return res


def _literal(text: str) -> str:
    parts = _STRING.findall(text)
    if not parts or _STRING.sub("", text).strip().strip("+ \t\r\n"):
        raise ValueError("non-literal route expression: " + text.strip()[:80])
    return "".join(json.loads(p) for p in parts)


def _literal_array(text: str) -> list[str]:
    text = text.strip()
    if text.startswith("{") and text.endswith("}"):
        return [_literal(p) for p in _split_args(text[1:-1])]
    return [_literal(text)]


def _mapping(annotations: list[tuple[str, str]]) -> tuple[list[str], list[str]] | None:
    found = [(n, t) for n, t in annotations if n in _MAPPINGS]
    if not found:
        return None
    if len(found) > 1:
        raise ValueError("multiple MVC mapping annotations on one declaration")
    name, text = found[0]
    attrs = _attributes(text)
    paths = _literal_array(attrs.get("path", attrs.get("value", '""')))
    if _MAPPINGS[name]:
        methods = [_MAPPINGS[name]]
    elif "method" in attrs:
        methods = []
        for v in _split_args(attrs["method"].strip("{} ")):
            m = re.fullmatch(r"(?:RequestMethod\.)?(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|TRACE)", v)
            if not m:
                raise ValueError("non-literal HTTP method: " + v)
            methods.append(m.group(1))
    else:
        methods = []
    return paths, methods


def parse_spring_controller(source: str, rel: str) -> list[dict[str, Any]]:
    """Endpoints of a @RestController/@Controller class ([] for @ControllerAdvice etc.)."""
    source = _without_comments(source)
    masked = _STRING.sub(lambda m: " " * len(m.group()), source)
    decl = re.search(r"\b(?:class|interface)\s+(\w+)\s*[^{}]*\{", masked)
    if decl is None:
        return []
    class_ann: list[tuple[str, str]] = []
    i = 0
    while i < decl.start():
        if source[i] == "@" and re.match(r"@[\w.]+", source[i:]):
            ann, i = _annotation(source, i)
            class_ann.append(ann)
        else:
            i += 1
    if not any(n in ("RestController", "Controller") for n, _ in class_ann):
        return []
    class_paths, class_methods = _mapping(class_ann) or ([""], [])
    i = decl.end()
    out: list[dict[str, Any]] = []
    while i < len(source):
        while i < len(source) and source[i].isspace():
            i += 1
        if i >= len(source) or source[i] == "}":
            break
        anns: list[tuple[str, str]] = []
        while i < len(source) and source[i] == "@":
            ann, i = _annotation(source, i)
            anns.append(ann)
            while i < len(source) and source[i].isspace():
                i += 1
        start = i
        while i < len(source) and source[i] not in "{;}":
            if source[i] in "([":
                i = _balanced_end(source, i)
            elif source[i] == '"':
                i = _STRING.match(source, i).end()
            else:
                i += 1
        mm = _mapping(anns)
        if mm is not None:
            sig_head = source[start:i]
            name = re.search(r"\b(\w+)\s*\(", sig_head)
            if name is None:
                raise ValueError("mapped member is not a method")
            p_open = start + name.end() - 1
            p_close = min(i, _balanced_end(source, p_open)) if p_open < len(source) and source[p_open] == "(" else i
            ret_expr = sig_head[: name.start()]
            tail_after_params = source[p_close:i]
            if ":" in tail_after_params and "throws" not in tail_after_params:
                ret_expr = ret_expr + " " + tail_after_params.split(":", 1)[1]
            resp_types = unwrap_dto_type_names(ret_expr)
            req_types: list[str] = []
            body_types: list[str] = []
            params_inner = source[p_open + 1 : max(p_open + 1, p_close - 1)].strip()
            if params_inner:
                for p_arg in _split_args(params_inner):
                    is_body = "@RequestBody" in p_arg
                    no_ann = re.sub(r"@[\w.]+\s*(?:\([^)]*\))?", " ", p_arg).strip()
                    no_ann = re.sub(r"\b(?:final|val|var)\b", " ", no_ann).strip()
                    if not no_ann:
                        continue
                    ptype_s = no_ann.split(":", 1)[1].strip() if ":" in no_ann else (
                        no_ann.rsplit(None, 1)[0].strip() if " " in no_ann else ""
                    )
                    for dt in unwrap_dto_type_names(ptype_s):
                        if dt not in req_types:
                            req_types.append(dt)
                        if is_body and dt not in body_types:
                            body_types.append(dt)
            paths, methods = mm
            for prefix, suffix, verb in itertools.product(class_paths, paths, methods or class_methods or ["ANY"]):
                route = "/" + "/".join(p.strip("/") for p in (prefix, suffix) if p.strip("/"))
                ep_item: dict[str, Any] = {
                    "method": verb, "path": route, "controller": decl.group(1),
                    "handler": name.group(1), "file": rel, "parser": "spring",
                }
                if resp_types:
                    ep_item["responseTypes"] = resp_types
                if req_types:
                    ep_item["requestTypes"] = req_types
                if body_types:
                    ep_item["bodyTypes"] = body_types
                out.append(ep_item)
        if i >= len(source) or source[i] == "}":
            break
        i = _balanced_end(source, i) if source[i] == "{" else i + 1
    return out


# ----------------------------------------------------------------------------- heuristics

_FASTAPI_PREFIX_RE = re.compile(r'APIRouter\s*\([^)]*\bprefix\s*=\s*["\']([^"\']+)["\']')
_FASTAPI_RE = re.compile(r'@(?:app|router|\w+_router)\.(get|post|put|delete|patch)\(\s*["\']([^"\']*)["\']', re.I)
_NEST_CTRL_RE = re.compile(r'@Controller\(\s*(?:["\']([^"\']*)["\'])?\s*\)')
_NEST_METHOD_RE = re.compile(r'@(Get|Post|Put|Delete|Patch)\(\s*(?:["\']([^"\']*)["\'])?\s*\)')
_GO_ROUTE_RE = re.compile(
    r'(?:\.\s*(GET|POST|PUT|DELETE|PATCH|Get|Post|Put|Delete|Patch)\(\s*"([^"]+)"'
    r'|HandleFunc\(\s*"(GET|POST|PUT|DELETE|PATCH)\s+([^"]+)")'
)
_PRISMA_MODEL_RE = re.compile(r"\bmodel\s+([A-Za-z_]\w*)\s*\{([^}]*)\}", re.S)
_PRISMA_MAP_RE = re.compile(r'@@map\(\s*"([A-Za-z0-9_]+)"\s*\)')
_PRISMA_FIELD_RE = re.compile(r'^\s*([a-zA-Z_]\w*)\s+[A-Za-z_]\w*(?:\?|\[\])?(?:[^\n]*?@map\("([A-Za-z0-9_]+)"\))?', re.M)
_FE_API_CALL_RE = re.compile(
    r"""(?:request|http|axios|api|client|fetch)\s*(?:\.\s*(get|post|put|delete|patch|download|upload))?\s*\(\s*(?:<[^>]+>\s*\(\s*)?(?:\{[^}]*?url\s*:\s*)?[`"'](/[A-Za-z0-9_${}\-./]+)[`"']""",
    re.S,
)
_EXPRESS_ROUTE_RE = re.compile(
    r"""\b(?:app|router|server|hono)\s*\.\s*(get|post|put|delete|patch)\s*\(\s*['"](/[^'"]*)['"]"""
)
_NEXT_APP_ROUTE_RE = re.compile(r"(?:^|/)(?:src/)?app/(?:(.+)/)?route\.(?:ts|tsx|js|jsx)$")
_NEXT_APP_PAGE_RE = re.compile(r"(?:^|/)(?:src/)?app/(?:(.+)/)?page\.(?:tsx|jsx|ts|js)$")
_PAGES_API_RE = re.compile(r"(?:^|/)(?:src/)?pages/api/(.+)\.(?:ts|tsx|js|jsx)$")
_NUXT_SERVER_API_RE = re.compile(r"(?:^|/)server/api/(.+)\.(?:ts|js)$")
_PAGES_VIEW_RE = re.compile(r"(?:^|/)(?:src/)?pages/(.+)\.(?:vue|tsx|jsx)$")
_NEXT_ROUTE_EXPORT_RE = re.compile(
    r"\bexport\s+(?:async\s+)?(?:function|const)\s+(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b"
)
_JSX_ROUTE_RE = re.compile(
    r"""<Route\b([^>]*?)\bpath\s*=\s*['"]([^'"]+)['"]([^>]*)>""",
    re.S,
)
_STATIC_COMP_IMPORT_RE = re.compile(
    r"""import\s+([A-Z][A-Za-z0-9_]*)\s+from\s+['"]([^'"]+)['"]"""
)
_TS_IMPORT_RE = re.compile(r"""from\s+["']([^"']+)["']""")
_XML_NS_RE = re.compile(r'<mapper\s+namespace=["\']([^"\']+)["\']')
_XML_ID_RE = re.compile(r'<(?:select|insert|update|delete)\s+[^>]*?\bid=["\']([^"\']+)["\']')
_SQL_TABLE_REF_RE = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.I)

DEFAULT_STATE_ARCHETYPES = {
    "status_transition": r"\b(?:\w*StatusEnum|\w*StageEnum|\w*StateEnum|canTransit\w*|transitTo\w*|moveToNextStage)\b|\bstatus\s*(?:==|!=)|\.setStatus\(",
    "lock_lease_version": r"@Version\b|\bFOR\s+UPDATE\b|\b(?:EditLease\w*|WriteContext\w*|WriteGuard\w*|data_version|dataVersion|tryLock|optimisticLock)\b",
    "workflow_bpm": r"\b(?:processInstanceId|process_instance_id|parentTaskId|RuntimeService|addSign|cancelSign)\b",
    "multi_round_revision": r"\b(?:attempt_no|attemptNo|round_no|roundNo|submit_round|route_version|routeVersion|resubmi\w+)\b",
    "ledger_period_lock": r"\b(?:\w*Ledger\w*|lockedYear|locked_year|period_lock|assess_lock|PeriodLock\w*)\b",
    "bypass_recovery_custody": r"\b(?:revokeComplete|\w+Correction\w*|\w*Custody\w*|forceRelease|\w+Recovery\w*)\b",
    "cron_dedup_retry": r"@Scheduled\b|\b(?:\w+JobHandler|\w+Job|remain_days|dedupKey|dedup_key)\b",
    "client_store_mutation": r"\b(?:defineStore|createSlice)\b|\.\$(?:patch|reset|subscribe)\s*\(|\.setState\s*\(",
    "route_auth_guard": r"\b(?:beforeEach|beforeRouteEnter|canActivate|v-hasPermi|hasPermission|RequireAuth|useAuthGuard)\b",
    "async_race_cache": r"\b(?:AbortController|invalidateQueries|setQueryData|optimisticUpdate|keep-alive|onActivated)\b",
}


def _fs_segments_to_route(raw_sub: str | None, prefix: str = "") -> str:
    segs: list[str] = []
    if prefix.strip("/"):
        segs.extend(s for s in prefix.strip("/").split("/") if s)
    for seg in (raw_sub or "").split("/"):
        if not seg or seg == "index" or (seg.startswith("(") and seg.endswith(")")) or seg.startswith("@"):
            continue
        m_catch = re.fullmatch(r"\[\[\.\.\.([A-Za-z0-9_]+)\]\]|\[\.\.\.([A-Za-z0-9_]+)\]", seg)
        m_dyn = re.fullmatch(r"\[([A-Za-z0-9_]+)\]", seg)
        if m_catch:
            segs.append("{" + (m_catch.group(1) or m_catch.group(2)) + "}")
        elif m_dyn:
            segs.append("{" + m_dyn.group(1) + "}")
        else:
            segs.append(seg)
    return "/" + "/".join(segs)


def _join_route_prefix(parent: str, child: str) -> str:
    c = child.strip()
    if not c:
        return parent or "/"
    if c.startswith("/"):
        return c
    base = (parent or "").rstrip("/")
    return f"{base}/{c}" if base else f"/{c}"


def parse_declarative_fe_routes(
    txt: str,
    rel: str,
    known_files: set[str],
) -> list[dict[str, str]]:
    clean = strip_comments_preserve_strings(txt)
    comp_imports: dict[str, str] = {}
    for m in _STATIC_COMP_IMPORT_RE.finditer(clean):
        resolved = resolve_ts_import(rel, m.group(2), known_files)
        if resolved:
            comp_imports[m.group(1)] = resolved

    routes: list[dict[str, str]] = []

    def walk_objects(block: str, parent_path: str) -> None:
        i = 0
        n = len(block)
        while i < n:
            if block[i] == "{":
                try:
                    end = _balanced_end(block, i)
                except ValueError:
                    i += 1
                    continue
                inner = block[i + 1:end - 1]
                # Mask nested {...} and [...] to read this object's own properties
                shallow_chars = list(inner)
                j = 0
                children_blocks: list[str] = []
                while j < len(inner):
                    if inner[j] in "{[":
                        try:
                            cend = _balanced_end(inner, j)
                        except ValueError:
                            j += 1
                            continue
                        before = inner[max(0, j - 24):j]
                        if inner[j] == "[" and re.search(r"\bchildren\s*:\s*$", before):
                            children_blocks.append(inner[j + 1:cend - 1])
                        for k in range(j, cend):
                            if shallow_chars[k] != "\n":
                                shallow_chars[k] = " "
                        j = cend
                    else:
                        j += 1
                shallow = "".join(shallow_chars)
                pm = re.search(r"""\bpath\s*:\s*['"]([^'"]*)['"]""", shallow)
                cur_parent = parent_path
                if pm is not None:
                    raw_p = pm.group(1).strip()
                    if raw_p and not raw_p.startswith("*"):
                        full_raw = _join_route_prefix(parent_path, raw_p)
                        norm_p = re.sub(r":([A-Za-z_]\w*)", r"{\1}", full_raw)
                        norm_p = re.sub(r"/+", "/", norm_p).rstrip("/") or "/"
                        nm_m = re.search(r"""\b(?:name|entryKey)\s*:\s*['"]([\w-]+)['"]""", shallow)
                        # Look for dynamic import('...') or static component: CompName in unmasked inner before children
                        view_file = ""
                        imp_m = re.search(r"""\bcomponent\s*:[\s\S]{0,160}?\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)""", inner)
                        if imp_m:
                            view_file = resolve_ts_import(rel, imp_m.group(1), known_files) or ""
                        else:
                            cm = re.search(r"""\bcomponent\s*:\s*([A-Z][A-Za-z0-9_]*)\b""", shallow)
                            if cm and cm.group(1) in comp_imports:
                                view_file = comp_imports[cm.group(1)]
                        routes.append({
                            "path": norm_p,
                            "rawPath": full_raw,
                            "name": nm_m.group(1) if nm_m else "",
                            "file": rel,
                            "viewFile": view_file,
                            "kind": "router-config",
                        })
                        cur_parent = norm_p
                for cb in children_blocks:
                    walk_objects(cb, cur_parent)
                i = end
            else:
                i += 1

    walk_objects(clean, "")

    for jm in _JSX_ROUTE_RE.finditer(clean):
        attrs_all = jm.group(1) + " " + jm.group(3)
        raw_p = jm.group(2).strip()
        if not raw_p or raw_p == "*":
            continue
        full_raw = raw_p if raw_p.startswith("/") else f"/{raw_p}"
        norm_p = re.sub(r":([A-Za-z_]\w*)", r"{\1}", full_raw)
        norm_p = re.sub(r"/+", "/", norm_p).rstrip("/") or "/"
        cm = re.search(r"""(?:element\s*=\s*\{\s*<\s*([A-Z][A-Za-z0-9_]*)|component\s*=\s*\{\s*([A-Z][A-Za-z0-9_]*))""", attrs_all)
        comp_nm = (cm.group(1) or cm.group(2)) if cm else ""
        routes.append({
            "path": norm_p,
            "rawPath": full_raw,
            "name": "",
            "file": rel,
            "viewFile": comp_imports.get(comp_nm, ""),
            "kind": "jsx-route",
        })
    return routes


def compile_archetypes(prof: dict[str, Any]) -> dict[str, re.Pattern[str]]:
    src = dict(DEFAULT_STATE_ARCHETYPES)
    src.update(prof.get("stateArchetypes") or {})
    return {k: re.compile(v) for k, v in src.items() if v}


def state_archetypes_of(text: str, arch: dict[str, re.Pattern[str]]) -> list[str]:
    return [k for k, p in arch.items() if p.search(text)]


_NON_PROD_TOP_DIRS = (
    "scripts/", "script/", "docs/", "sql/",
    "examples/", "example/", "samples/", "sample/",
    "fixtures/", "fixture/", "benchmarks/", "benchmark/", "gates/",
)


def is_production_source(rel: str) -> bool:
    return (
        "/test/" not in f"/{rel}"
        and "/tests/" not in f"/{rel}"
        and "/__tests__/" not in f"/{rel}"
        and not rel.endswith("/package-info.java")
        and rel != "package-info.java"
        and not rel.startswith(_NON_PROD_TOP_DIRS)
    )


_TEST_EXCLUDED_TOP_DIRS = (
    "examples/", "example/", "samples/", "sample/",
    "fixtures/", "fixture/", "benchmarks/", "benchmark/",
)
_TEST_UPPER_REF_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\b")
_TEST_PY_IMPORT_RE = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import\s+([^\n#]+)|import\s+([\w.,\s]+))", re.M)
_TEST_TS_IMPORT_RE = re.compile(r"""(?:from|import)\s+['"]([^'"]+)['"]|require\s*\(\s*['"]([^'"]+)['"]\s*\)""")
_TEST_SQL_IDENT_RE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
_TEST_SKIP_UPPER = {
    "Test", "BeforeEach", "AfterEach", "BeforeAll", "AfterAll", "DisplayName", "Assertions", "Assert",
    "Mockito", "SpringBootTest", "WebMvcTest", "ExtendWith", "Autowired", "MockBean", "Mock", "InjectMocks",
    "String", "Integer", "Long", "Double", "Boolean", "Object", "List", "Map", "Set", "Optional", "Exception",
    "Override", "SuppressWarnings", "System", "Arrays", "Collections", "LocalDate", "LocalDateTime", "BigDecimal",
    "HttpStatus", "ResponseEntity", "MockMvc", "ResultActions", "Matchers", "ArgumentMatchers", "RuntimeException",
}


_TEST_SKIP_PY_MODS = {
    "app", "src", "tests", "test", "services", "service", "models", "model", "utils", "util",
    "common", "core", "api", "schemas", "schema", "routers", "router", "views", "view", "config",
    "typing", "pathlib", "unittest", "pytest", "json", "sys", "os", "re", "datetime", "collections",
}


def is_test_source(rel: str) -> bool:
    norm = f"/{rel}"
    if rel.startswith(_TEST_EXCLUDED_TOP_DIRS) or "/src/test/resources/" in norm:
        return False
    # Never misclassify production `src/main/...` classes (e.g. JPA `*Spec.java` or `AbTest.java`) as tests
    if "/src/main/" in norm:
        return False
    p = Path(rel)
    name = p.name
    stem = p.stem
    ext = p.suffix.lower()
    if ext in (".java", ".kt"):
        return "/src/test/" in norm or stem.endswith(("Test", "Tests", "IT", "Spec"))
    if ext == ".py":
        if name in ("__init__.py", "conftest.py"):
            return False
        return stem.startswith("test_") or stem.endswith("_test") or "/tests/" in norm or "/test/" in norm or rel.startswith("tests/")
    if ext in (".ts", ".tsx", ".js", ".jsx"):
        return name.endswith((".test.ts", ".spec.ts", ".test.tsx", ".spec.tsx", ".test.js", ".spec.js", ".test.jsx", ".spec.jsx")) or "/__tests__/" in norm
    if ext == ".go":
        return stem.endswith("_test")
    return False


def _extract_test_record(rel: str, txt: str) -> dict[str, Any]:
    p = Path(rel)
    ext = p.suffix.lower()
    stem = p.stem
    target_stem = stem
    lang = "other"
    refs: list[str] = []
    seen_r: set[str] = set()

    def _add_ref(tok: str) -> None:
        t = tok.strip()
        if t and len(t) >= 3 and t not in seen_r and len(refs) < 80:
            seen_r.add(t)
            refs.append(t)

    if ext in (".java", ".kt"):
        lang = "java"
        for sfx in ("Tests", "Test", "IT", "Spec"):
            if target_stem.endswith(sfx) and len(target_stem) > len(sfx) + 1:
                target_stem = target_stem[: -len(sfx)]
                break
        for m in _TEST_UPPER_REF_RE.finditer(txt):
            tok = m.group(1)
            if tok != stem and tok not in _TEST_SKIP_UPPER and not tok.endswith(("Test", "Tests", "IT")):
                _add_ref(tok)
    elif ext == ".py":
        lang = "python"
        if target_stem.startswith("test_") and len(target_stem) > 6:
            target_stem = target_stem[5:]
        elif target_stem.endswith("_test") and len(target_stem) > 6:
            target_stem = target_stem[:-5]
        for m in _TEST_PY_IMPORT_RE.finditer(txt):
            if m.group(1):
                for part in m.group(1).split("."):
                    if part.lower() not in _TEST_SKIP_PY_MODS:
                        _add_ref(part)
                for sym in m.group(2).split(","):
                    sn = sym.strip().split(" as ")[0].strip()
                    if sn.lower() not in _TEST_SKIP_PY_MODS:
                        _add_ref(sn)
            elif m.group(3):
                for mod in m.group(3).split(","):
                    for part in mod.strip().split(" as ")[0].split("."):
                        if part.lower() not in _TEST_SKIP_PY_MODS:
                            _add_ref(part)
    elif ext in (".ts", ".tsx", ".js", ".jsx"):
        lang = "ts"
        for sfx in (".test", ".spec"):
            if target_stem.endswith(sfx):
                target_stem = target_stem[: -len(sfx)]
                break
        for m in _TEST_TS_IMPORT_RE.finditer(txt):
            imp = m.group(1) or m.group(2) or ""
            if imp.startswith((".", "@/", "~/")):
                base = Path(imp).stem
                if base and base != "index":
                    _add_ref(base)
                parent_nm = Path(imp).parent.name
                if base == "index" and parent_nm and parent_nm not in (".", "..", "@", "~"):
                    _add_ref(parent_nm)
        for m in _TEST_UPPER_REF_RE.finditer(txt):
            tok = m.group(1)
            if tok not in _TEST_SKIP_UPPER and not tok.endswith(("Test", "Spec")):
                _add_ref(tok)
    elif ext == ".go":
        lang = "go"
        if target_stem.endswith("_test") and len(target_stem) > 6:
            target_stem = target_stem[:-5]
        _add_ref(p.parent.name)
        for m in _TEST_UPPER_REF_RE.finditer(txt):
            tok = m.group(1)
            if not tok.startswith("Test") and tok not in _TEST_SKIP_UPPER:
                _add_ref(tok)

    sql_tokens = sorted(
        {m.group(1) for m in _TEST_SQL_IDENT_RE.finditer(txt) if len(m.group(1)) >= 5},
        key=lambda t: (t.startswith("test_"), t),
    )[:120]
    return {
        "file": rel,
        "lang": lang,
        "testName": stem,
        "targetStem": target_stem,
        "refs": refs,
        "sqlTokens": sql_tokens,
    }


def normalize_url(raw: str, strip_prefixes: list[str]) -> str:
    u = raw.strip().strip("\"'`").split("?", 1)[0]
    for p in strip_prefixes:
        if u.startswith(p.rstrip("/") + "/"):
            u = u[len(p.rstrip("/")):]
            break
    u = re.sub(r"\$\{[^}]+\}", "{param}", u)
    u = re.sub(r":([A-Za-z_]\w*)", "{param}", u)
    u = re.sub(r"\{[^}]+\}", "{param}", u)
    u = re.sub(r"/+", "/", u)
    if not u.startswith("/"):
        u = "/" + u
    return u.rstrip("/") or "/"


def url_shapes_match(a: str, b: str) -> bool:
    sa = [s for s in a.strip("/").split("/") if s]
    sb = [s for s in b.strip("/").split("/") if s]
    return len(sa) == len(sb) and all(x == y or x == "{param}" or y == "{param}" for x, y in zip(sa, sb))


# ----------------------------------------------------------------------------- SQL / DB

def _version_key(p: Path) -> tuple[int, str]:
    m = re.match(r"^[VvRr](\d+)", p.name)
    return (int(m.group(1)) if m else 10**9, p.name)


def _split_top_level(text: str) -> list[str]:
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur))
    return parts


_CONSTRAINT_HEAD = re.compile(r"^(?:PRIMARY|UNIQUE|KEY|INDEX|CONSTRAINT|FOREIGN|CHECK)\b", re.I)
_IDENT = r'[`"\[]?([A-Za-z_][A-Za-z0-9_]*)[`"\]]?'
_QUAL = r'(?:[`"\[]?\w+[`"\]]?\.)?'


def apply_sql(text: str, tables: dict[str, set[str]], views: dict[str, set[str]]) -> None:
    """Apply DDL statements in order (CREATE/ALTER ADD|DROP|RENAME COLUMN/DROP TABLE|VIEW)."""
    for stmt in text.split(";"):
        s = re.sub(r"--[^\n]*", "", stmt).strip()
        if not s:
            continue
        m = re.match(rf"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+{_QUAL}{_IDENT}(?:\s*\(([^)]*)\))?\s+AS\s+([\s\S]*)", s, re.I)
        if m:
            cols: set[str] = set()
            if m.group(2):
                cols = {c.strip().strip('"').lower() for c in m.group(2).split(",") if c.strip()}
            else:
                body = re.split(r"\bFROM\b", m.group(3), maxsplit=1, flags=re.I)[0]
                body = re.sub(r"^\s*SELECT\s+(?:DISTINCT\s+)?", "", body, flags=re.I)
                for item in _split_top_level(body):
                    item = item.strip()
                    am = re.search(r'\bAS\s+"?([A-Za-z0-9_]+)"?\s*$', item, re.I)
                    bm = re.search(r'(?:^|\.)"?([A-Za-z0-9_]+)"?\s*$', item)
                    if am:
                        cols.add(am.group(1).lower())
                    elif bm:
                        cols.add(bm.group(1).lower())
            views[m.group(1).lower()] = cols
            continue
        m = re.match(rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_QUAL}{_IDENT}\s*\(([\s\S]*)\)", s, re.I)
        if m:
            cols = set()
            for item in _split_top_level(m.group(2)):
                it = item.strip()
                if not it or _CONSTRAINT_HEAD.match(it):
                    continue
                cm = re.match(rf"{_IDENT}\s+[A-Za-z]", it)
                if cm:
                    cols.add(cm.group(1).lower())
            tables[m.group(1).lower()] = cols
            continue
        m = re.match(rf"DROP\s+(TABLE|VIEW)\s+(?:IF\s+EXISTS\s+)?{_QUAL}{_IDENT}", s, re.I)
        if m:
            (tables if m.group(1).upper() == "TABLE" else views).pop(m.group(2).lower(), None)
            continue
        m = re.match(rf"ALTER\s+TABLE\s+{_QUAL}{_IDENT}\s+([\s\S]*)", s, re.I)
        if m:
            t = m.group(1).lower()
            rest = m.group(2).strip()
            cols = tables.setdefault(t, set())
            for clause in _split_top_level(rest):
                c = clause.strip()
                rm = re.match(rf"RENAME\s+COLUMN\s+{_IDENT}\s+TO\s+{_IDENT}", c, re.I)
                if rm:
                    cols.discard(rm.group(1).lower())
                    cols.add(rm.group(2).lower())
                    continue
                dm = re.match(rf"DROP\s+(?:COLUMN\s+)?{_IDENT}", c, re.I)
                if dm and dm.group(1).upper() not in ("CONSTRAINT", "INDEX", "PRIMARY", "KEY"):
                    cols.discard(dm.group(1).lower())
                    continue
                am = re.match(r"ADD\s+(?:COLUMN\s+)?\(([\s\S]*)\)\s*$", c, re.I)
                if am:
                    for sub in _split_top_level(am.group(1)):
                        sm = re.match(rf"\s*{_IDENT}\s+[A-Za-z]", sub)
                        if sm:
                            cols.add(sm.group(1).lower())
                    continue
                am = re.match(rf"ADD\s+(?:COLUMN\s+)?{_IDENT}\s+[A-Za-z]", c, re.I)
                if am and am.group(1).upper() not in ("CONSTRAINT", "INDEX", "PRIMARY", "UNIQUE", "KEY", "FOREIGN", "CHECK"):
                    cols.add(am.group(1).lower())


def parse_db_doc(path: Path) -> dict[str, set[str]]:
    tables: dict[str, set[str]] = {}
    if not path.is_file():
        return tables
    cur: str | None = None
    for line in read_text(path).splitlines():
        hm = re.match(r"^#{2,4}\s+(`?)([A-Za-z_][A-Za-z0-9_]*)\1(?:\s|$|（|\()", line.strip())
        if hm:
            name = hm.group(2).lower()
            cur = name if (hm.group(1) or "_" in name) else None
            if cur:
                tables.setdefault(cur, set())
            continue
        if cur and line.lstrip().startswith("|"):
            cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
            if cells and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", cells[0]) and cells[0].lower() not in ("column", "name", "field"):
                tables[cur].add(cells[0].lower())
    return tables


def parse_prisma_schemas(
    root: Path,
    rels: list[str],
    model_map: dict[str, str] | None = None,
) -> dict[str, set[str]]:
    from .contracts import camel_to_snake
    tables: dict[str, set[str]] = {}
    for r in rels:
        if not r.endswith(".prisma"):
            continue
        txt = read_text(root / r)
        for mm in _PRISMA_MODEL_RE.finditer(txt):
            mname, body = mm.group(1), mm.group(2)
            mp = _PRISMA_MAP_RE.search(body)
            tname = (mp.group(1) if mp else camel_to_snake(mname)).lower()
            if model_map is not None:
                model_map[camel_to_snake(mname).lower()] = tname
            cols: set[str] = set()
            for fm in _PRISMA_FIELD_RE.finditer(body):
                fn, col_map = fm.group(1), fm.group(2)
                if not fn.startswith("@@"):
                    cols.add((col_map or camel_to_snake(fn)).lower())
            tables.setdefault(tname, set()).update(cols)
    return tables


# ----------------------------------------------------------------------------- inventory

def _serialize_jvm_record(jinfo: dict[str, Any]) -> dict[str, Any]:
    return {
        **jinfo,
        "wildcardPkgs": sorted(jinfo.get("wildcardPkgs") or ()),
        "superTypes": sorted(jinfo.get("superTypes") or ()),
        "tokens": sorted(jinfo.get("tokens") or ()),
        "mapperCalls": {k: sorted(v) for k, v in (jinfo.get("mapperCalls") or {}).items()},
        "collabCalls": {k: sorted(v) for k, v in (jinfo.get("collabCalls") or {}).items()},
    }


def _hydrate_jvm_record(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)
    out["wildcardPkgs"] = set(rec.get("wildcardPkgs") or ())
    out["superTypes"] = set(rec.get("superTypes") or ())
    out["tokens"] = set(rec.get("tokens") or ())
    out["mappings"] = [tuple(x) for x in (rec.get("mappings") or ())]
    out["mapperCalls"] = {k: set(v) for k, v in (rec.get("mapperCalls") or {}).items()}
    out["collabCalls"] = {k: set(v) for k, v in (rec.get("collabCalls") or {}).items()}
    out.pop("nodeId", None)
    out.pop("managedEntityNode", None)
    return out


def scan(
    root: Path,
    prof: dict[str, Any],
    sib: dict[str, dict[str, Any]],
    use_cache: bool = True,
    persist_cache: bool = True,
    file_records_prof: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if use_cache:
        fast_cached = try_load_git_fast_scan(root, prof, sib)
        if fast_cached is not None:
            return fast_cached

    warnings: list[str] = []
    files = walk_source(root)
    sib_walked: dict[str, list[Path]] = {}
    for alias, s in sib.items():
        if s["available"]:
            src_root = s["abs"] / s["srcBase"] if s["srcBase"] else s["abs"]
            sib_walked[alias] = walk_source(src_root)
    if use_cache:
        cached = try_load_cached_scan(root, prof, sib, files, sib_walked)
        if cached is not None:
            return cached
    rels = [f.relative_to(root).as_posix() for f in files]
    arch = compile_archetypes(prof)
    ep_inc = prof["endpointScan"].get("include", ["**"])
    ep_exc = prof["endpointScan"].get("exclude", [])
    hotspot_exc = prof.get("hotspotExclude", [])
    strip = prof.get("frontendUrlStripPrefixes", [])
    fe_route_cfg = prof.get("frontendRoutes") or {}
    decl_route_globs = list(fe_route_cfg.get("files") or [
        "**/router/**/*.{ts,tsx,js,jsx}", "**/routes/**/*.{ts,tsx,js,jsx}",
        "**/router.{ts,tsx,js,jsx}", "**/routes.{ts,tsx,js,jsx}",
        "**/App.{tsx,jsx}",
    ])
    has_fs_pages_framework = any(
        (root / cfg).is_file()
        for cfg in ("next.config.js", "next.config.mjs", "next.config.ts", "nuxt.config.ts", "nuxt.config.js")
    )

    ts_known: set[str] = {
        r for fp, r in zip(files, rels)
        if fp.suffix.lower() in (".ts", ".tsx", ".js", ".jsx", ".vue")
        and is_production_source(r)
        and not fp.name.endswith((".spec.ts", ".test.ts", ".spec.tsx", ".test.tsx", ".spec.js", ".test.js", ".spec.jsx", ".test.jsx", ".d.ts"))
    }
    ts_known_digest = hashlib.sha256("\n".join(sorted(ts_known)).encode("utf-8")).hexdigest()[:16] if ts_known else ""

    prev_saved_ns, prev_records = load_file_records_cache(root, file_records_prof or prof) if use_cache else (0, {})
    racy_cutoff_ns = (prev_saved_ns - RACY_WINDOW_NS) if prev_saved_ns else (time.time_ns() - RACY_WINDOW_NS)
    next_records: dict[str, dict[str, Any]] = {}
    reused_files_count = 0
    reparsed_files_count = 0

    java_by_name: dict[str, list[str]] = collections.defaultdict(list)
    endpoints: list[dict[str, Any]] = []
    controllers: dict[str, str] = {}
    services: dict[str, str] = {}
    mappers: dict[str, str] = {}
    jvm_items: list[dict[str, Any]] = []
    py_items: list[tuple[str, dict[str, Any]]] = []
    ts_parsed: list[tuple[str, dict[str, Any]]] = []
    go_parsed: list[tuple[str, bool, list[str], list[str], dict[str, Any]]] = []
    mapper_xmls: dict[str, dict[str, Any]] = {}
    bpmns: dict[str, str] = {}
    docx_files: list[str] = []
    hotspots: list[dict[str, Any]] = []
    primary_fe_calls: list[dict[str, str]] = []
    primary_fe_routes: dict[str, dict[str, Any]] = {}
    proto_defs: list[dict[str, Any]] = []
    grpc_refs_by_node: list[tuple[str, dict[str, list[str]], str]] = []
    test_index: list[dict[str, Any]] = []

    for fp, rel in zip(files, rels):
        name = fp.name
        ext = fp.suffix.lower()
        if name.endswith(".bpmn20.xml") or ext == ".bpmn":
            bpmns[name.split(".bpmn")[0]] = rel
            continue
        if ext == ".docx":
            docx_files.append(rel)
            continue
        if ext not in (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".proto"):
            continue
        if ext in (".java", ".kt") and "/src/test/resources/" not in rel and not rel.startswith(("examples/", "example/", "fixtures/", "fixture/", "samples/", "benchmarks/", "gates/")):
            java_by_name[fp.stem].append(rel)

        # Compute racy-safe per-file signature for incremental delta reuse
        f_sig = ""
        cached_rec: dict[str, Any] | None = None
        if use_cache:
            try:
                st = fp.stat()
                ts_sfx = f":TS:{ts_known_digest}" if ext in (".ts", ".tsx", ".js", ".jsx", ".vue") else ""
                prev_entry = prev_records.get(rel)
                prev_was_racy = bool(prev_entry and ":H:" in prev_entry.get("sig", ""))
                if st.st_mtime_ns >= racy_cutoff_ns or prev_was_racy:
                    f_sig = f"{st.st_size}:H:{_quick_content_hash(fp)}{ts_sfx}"
                else:
                    f_sig = f"{st.st_size}:T:{st.st_mtime_ns}{ts_sfx}"
                if prev_entry and prev_entry.get("sig") == f_sig:
                    cached_rec = prev_entry.get("rec")
            except OSError:
                cached_rec = None

        if cached_rec is not None:
            rec = cached_rec
            reused_files_count += 1
        else:
            reparsed_files_count += 1
            txt = read_text(fp)
            rec_warnings: list[str] = []
            rec_hotspot: dict[str, Any] | None = None
            if ext in (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue") and is_production_source(rel) and not glob_match(rel, hotspot_exc):
                hit = state_archetypes_of(txt, arch)
                if len(hit) >= 2:
                    rec_hotspot = {"file": rel, "symbol": fp.stem, "archetypeCount": len(hit), "archetypes": hit}
            in_ep_scope = glob_match(rel, ep_inc) and not glob_match(rel, ep_exc)
            rec = {"kind": "skip", "hotspot": rec_hotspot, "warnings": rec_warnings, "endpoints": []}

            if is_test_source(rel):
                rec = {
                    "kind": "test",
                    "hotspot": None,
                    "warnings": [],
                    "endpoints": [],
                    "test": _extract_test_record(rel, txt),
                }
            elif ext in (".java", ".kt"):
                if is_production_source(rel) and fp.stem != "package-info":
                    is_ctrl = False
                    eps: list[dict[str, Any]] = []
                    ctrl_name = ""
                    if ext == ".java" and in_ep_scope and ("Controller" in txt):
                        try:
                            eps = parse_spring_controller(txt, rel)
                        except (ValueError, AttributeError) as ex:
                            rec_warnings.append(f"ROUTE_PARSE_SKIPPED [{rel}]: {ex}")
                            eps = []
                        if eps:
                            ctrl_name = eps[0]["controller"]
                            is_ctrl = True
                    jinfo = analyze_jvm_file(txt, rel, fp.stem, is_controller=is_ctrl)
                    grefs = extract_grpc_refs(txt, ext)
                    rec = {
                        "kind": "jvm",
                        "hotspot": rec_hotspot,
                        "warnings": rec_warnings,
                        "endpoints": eps,
                        "controller": ctrl_name,
                        "stem": fp.stem,
                        "jvm": _serialize_jvm_record(jinfo),
                        "grpcRefs": grefs,
                    }
            elif ext == ".py" and is_production_source(rel) and not fp.stem.startswith("test_"):
                pinfo = analyze_python_file(txt, rel)
                eps_py: list[dict[str, Any]] = []
                ctrl_py = ""
                if in_ep_scope:
                    if pinfo.get("endpoints"):
                        eps_py.extend(pinfo["endpoints"])
                    elif pinfo.get("parser") != "ast":
                        pm = _FASTAPI_PREFIX_RE.search(txt)
                        prefix = pm.group(1) if pm else ""
                        for m in _FASTAPI_RE.finditer(txt):
                            path = "/" + "/".join(p.strip("/") for p in (prefix, m.group(2) or "") if p.strip("/"))
                            eps_py.append({"method": m.group(1).upper(), "path": path, "controller": fp.stem, "file": rel, "parser": "heuristic"})
                    if eps_py:
                        ctrl_py = fp.stem
                        pinfo["role"] = "controller"
                rec = {
                    "kind": "py",
                    "hotspot": rec_hotspot,
                    "warnings": rec_warnings,
                    "endpoints": eps_py,
                    "controller": ctrl_py,
                    "py": pinfo,
                    "grpcRefs": extract_grpc_refs(txt, ext),
                }
            elif ext == ".go" and is_production_source(rel) and not fp.stem.endswith("_test"):
                eps_go: list[dict[str, Any]] = parse_go_routes_with_groups(txt, rel, fp.stem) if in_ep_scope else []
                sql_refs = sorted({t.lower() for t in _SQL_TABLE_REF_RE.findall(txt)})
                sql_writes = sorted(
                    t for t in sql_refs
                    if re.search(rf"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+{re.escape(t)}\b", txt, re.I)
                )
                ginfo = analyze_go_file(txt, rel, has_routes=bool(eps_go))
                rec = {
                    "kind": "go",
                    "hotspot": rec_hotspot,
                    "warnings": rec_warnings,
                    "endpoints": eps_go,
                    "controller": fp.stem if eps_go else "",
                    "hasRoutes": bool(eps_go),
                    "sqlRefs": sql_refs,
                    "sqlWrites": sql_writes,
                    "go": ginfo,
                    "grpcRefs": extract_grpc_refs(txt, ext),
                }
            elif ext in (".ts", ".tsx", ".js", ".jsx", ".vue") and is_production_source(rel) and rel in ts_known:
                eps_ts: list[dict[str, Any]] = []
                if in_ep_scope:
                    if ext == ".ts" and "@Controller" in txt:
                        cm = _NEST_CTRL_RE.search(txt)
                        base = (cm.group(1) or "") if cm else ""
                        for m in _NEST_METHOD_RE.finditer(txt):
                            path = "/" + "/".join(p.strip("/") for p in (base, m.group(2) or "") if p.strip("/"))
                            sig_tail = txt[m.end() : m.end() + 280].split("{", 1)[0]
                            hm_n = re.search(r"\b(?:async\s+)?([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?::\s*(.+))?", sig_tail, re.S)
                            ep_nest: dict[str, Any] = {"method": m.group(1).upper(), "path": path, "controller": fp.stem, "file": rel, "parser": "heuristic"}
                            if hm_n:
                                ep_nest["handler"] = hm_n.group(1)
                                n_req = unwrap_dto_type_names(hm_n.group(2) or "")
                                n_resp = unwrap_dto_type_names(hm_n.group(3) or "")
                                if n_resp:
                                    ep_nest["responseTypes"] = n_resp
                                if n_req:
                                    ep_nest["requestTypes"] = n_req
                                    if "@Body" in (hm_n.group(2) or ""):
                                        ep_nest["bodyTypes"] = n_req
                            eps_ts.append(ep_nest)
                    m_next_app = _NEXT_APP_ROUTE_RE.search(rel)
                    if m_next_app:
                        rpath = _fs_segments_to_route(m_next_app.group(1))
                        clean_ts = strip_comments_preserve_strings(txt)
                        verbs = list(dict.fromkeys(_NEXT_ROUTE_EXPORT_RE.findall(clean_ts)))
                        for verb in verbs:
                            eps_ts.append({"method": verb, "path": rpath, "controller": fp.stem, "file": rel, "parser": "nextjs"})
                    m_pages_api = _PAGES_API_RE.search(rel)
                    if m_pages_api and not eps_ts:
                        rpath = _fs_segments_to_route(m_pages_api.group(1), prefix="/api")
                        eps_ts.append({"method": "ANY", "path": rpath, "controller": fp.stem, "file": rel, "parser": "nextjs"})
                    m_nuxt_api = _NUXT_SERVER_API_RE.search(rel)
                    if m_nuxt_api and not eps_ts:
                        raw_sub = m_nuxt_api.group(1)
                        verb = "ANY"
                        for mv in ("get", "post", "put", "delete", "patch"):
                            if raw_sub.lower().endswith("." + mv):
                                verb = mv.upper()
                                raw_sub = raw_sub[: -(len(mv) + 1)]
                                break
                        rpath = _fs_segments_to_route(raw_sub, prefix="/api")
                        eps_ts.append({"method": verb, "path": rpath, "controller": fp.stem, "file": rel, "parser": "nuxt"})
                    if not eps_ts and ext in (".ts", ".js"):
                        clean_ts = strip_comments_preserve_strings(txt)
                        for em in _EXPRESS_ROUTE_RE.finditer(clean_ts):
                            eps_ts.append({"method": em.group(1).upper(), "path": em.group(2), "controller": fp.stem, "file": rel, "parser": "heuristic"})
                has_r = bool(eps_ts)
                tnid = f"be:ts:{rel}"
                tinfo = analyze_ts_file(txt, rel, ts_known, has_routes=has_r)
                rec_fe_calls: list[dict[str, Any]] = []
                if not has_r:
                    ts_hcalls = tinfo.get("httpCalls") or ()
                    if ts_hcalls:
                        for hc in ts_hcalls:
                            rec_fe_calls.append({
                                "srcNode": tnid, "repo": "primary", "file": rel,
                                "verb": hc["verb"], "raw": hc["raw"], "norm": normalize_url(hc["raw"], strip),
                                "fnName": hc.get("fnName", ""), "dtoTypes": hc.get("dtoTypes") or [],
                                "responseDtoTypes": hc.get("responseDtoTypes") or [],
                            })
                    else:
                        for m in _FE_API_CALL_RE.finditer(txt):
                            raw_u = m.group(2)
                            if len(raw_u) > 3:
                                verb = (m.group(1) or "ANY").upper()
                                if verb in ("DOWNLOAD", "UPLOAD"):
                                    verb = "POST" if verb == "UPLOAD" else "GET"
                                rec_fe_calls.append({"srcNode": tnid, "repo": "primary", "file": rel, "verb": verb, "raw": raw_u, "norm": normalize_url(raw_u, strip)})
                    if rec_fe_calls:
                        tel = dict(tinfo.get("apiTelemetry") or {"isApiModule": True, "unresolvedCalls": 0, "customFactoryCalls": 0})
                        tel["extractedCalls"] = len(rec_fe_calls)
                        tinfo["apiTelemetry"] = tel
                rec_routes: list[dict[str, Any]] = []
                m_app_page = _NEXT_APP_PAGE_RE.search(rel)
                if m_app_page:
                    rpath = _fs_segments_to_route(m_app_page.group(1))
                    rec_routes.append({"path": rpath, "rawPath": rpath, "name": "", "file": rel, "viewFile": rel, "kind": "file-route", "overwrite": True})
                else:
                    m_pages_view = _PAGES_VIEW_RE.search(rel)
                    if m_pages_view:
                        sub_p = m_pages_view.group(1)
                        fname_only = sub_p.rsplit("/", 1)[-1]
                        is_fs_page_name = has_fs_pages_framework or not fname_only[:1].isupper()
                        if is_fs_page_name and not sub_p.startswith("api/") and "/components/" not in f"/{sub_p}/" and not fname_only.startswith("_"):
                            rpath = _fs_segments_to_route(sub_p)
                            rec_routes.append({"path": rpath, "rawPath": rpath, "name": "", "file": rel, "viewFile": rel, "kind": "file-route", "overwrite": False})
                if glob_match(rel, decl_route_globs):
                    for dr in parse_declarative_fe_routes(txt, rel, ts_known):
                        rec_routes.append({**dr, "overwrite": False})
                rec = {
                    "kind": "ts",
                    "hotspot": rec_hotspot,
                    "warnings": rec_warnings,
                    "endpoints": eps_ts,
                    "controller": fp.stem if has_r else "",
                    "ts": tinfo,
                    "feCalls": rec_fe_calls,
                    "feRoutes": rec_routes,
                    "grpcRefs": extract_grpc_refs(txt, ext),
                }
            elif ext == ".proto" and is_production_source(rel):
                rec = {
                    "kind": "proto",
                    "hotspot": None,
                    "warnings": [],
                    "endpoints": [],
                    "proto": parse_proto_file(txt, rel),
                }
            elif ext == ".xml" and "<mapper" in txt and is_production_source(rel):
                parsed_xml = parse_mapper_xml_v2(txt, rel)
                rec = {
                    "kind": "xml",
                    "hotspot": rec_hotspot,
                    "warnings": rec_warnings,
                    "endpoints": [],
                    "xml": parsed_xml,
                }

        if use_cache and f_sig:
            next_records[rel] = {"sig": f_sig, "rec": rec}

        if rec.get("warnings"):
            warnings.extend(rec["warnings"])
        if rec.get("hotspot"):
            hotspots.append(rec["hotspot"])
        if rec.get("endpoints"):
            endpoints.extend([dict(ep) for ep in rec["endpoints"]])
        if rec.get("controller"):
            controllers[rec["controller"]] = rel

        rkind = rec.get("kind")
        if rkind == "jvm":
            jinfo_hyd = _hydrate_jvm_record(rec["jvm"])
            jvm_items.append(jinfo_hyd)
            if jinfo_hyd["role"] == "service":
                services[rec["stem"]] = rel
            elif jinfo_hyd["role"] == "mapper":
                mappers[rec["stem"]] = rel
            if rec.get("grpcRefs") and (rec["grpcRefs"].get("clients") or rec["grpcRefs"].get("servers")):
                grpc_refs_by_node.append((f"be:class:{rec['stem']}", rec["grpcRefs"], rel))
        elif rkind == "py":
            py_items.append((rel, dict(rec["py"])))
            if rec.get("grpcRefs") and (rec["grpcRefs"].get("clients") or rec["grpcRefs"].get("servers")):
                grpc_refs_by_node.append((f"be:py:{rel}", rec["grpcRefs"], rel))
        elif rkind == "go":
            go_parsed.append((rel, bool(rec["hasRoutes"]), list(rec["sqlRefs"]), list(rec["sqlWrites"]), dict(rec.get("go") or {})))
            if rec.get("grpcRefs") and (rec["grpcRefs"].get("clients") or rec["grpcRefs"].get("servers")):
                grpc_refs_by_node.append((f"be:go:{rel}", rec["grpcRefs"], rel))
        elif rkind == "ts":
            ts_parsed.append((f"be:ts:{rel}", dict(rec["ts"])))
            if rec.get("grpcRefs") and (rec["grpcRefs"].get("clients") or rec["grpcRefs"].get("servers")):
                grpc_refs_by_node.append((f"be:ts:{rel}", rec["grpcRefs"], rel))
            primary_fe_calls.extend(rec.get("feCalls") or ())
            for rr in (rec.get("feRoutes") or ()):
                r_clean = {k: v for k, v in rr.items() if k != "overwrite"}
                if rr.get("overwrite"):
                    primary_fe_routes[r_clean["path"]] = r_clean
                else:
                    primary_fe_routes.setdefault(r_clean["path"], r_clean)
        elif rkind == "proto":
            proto_defs.append(dict(rec["proto"]))
        elif rkind == "xml":
            px = dict(rec["xml"])
            if px.get("columnProps"):
                px["columnProps"] = [tuple(x) for x in px["columnProps"]]
            mapper_xmls[px["key"]] = px
        elif rkind == "test" and rec.get("test"):
            test_index.append(dict(rec["test"]))

    # ---- database
    db = prof.get("database", {})
    doc_tables: dict[str, set[str]] = {}
    for d in db.get("docFiles", []):
        for t, cols in parse_db_doc(root / d).items():
            doc_tables.setdefault(t, set()).update(cols)
    mig_tables: dict[str, set[str]] = {}
    views: dict[str, set[str]] = {}
    mig_dirs = db.get("migrationDirs", [])
    sql_files = [
        root / r for r in rels
        if r.endswith(".sql")
        and (
            any(r.startswith(d.rstrip("/") + "/") for d in mig_dirs)
            if mig_dirs
            else not r.startswith(("examples/", "example/", "fixtures/", "fixture/", "samples/", "benchmarks/", "tests/", "test/"))
        )
    ]
    for sp in sorted(sql_files, key=_version_key):
        apply_sql(read_text(sp), mig_tables, views)
    prisma_model_map: dict[str, str] = {}
    prisma_tables = parse_prisma_schemas(root, rels, prisma_model_map)
    tables: dict[str, set[str]] = {}
    for src in (doc_tables, mig_tables, prisma_tables, views, {k: set(v) for k, v in db.get("extraTables", {}).items()}):
        for t, cols in src.items():
            tables.setdefault(t.lower(), set()).update(c.lower() for c in cols)

    # ---- docx keys
    docx: dict[str, str] = {r: r for r in docx_files}
    for base in prof.get("docxBases", []):
        b = base.rstrip("/") + "/"
        for r in docx_files:
            if r.startswith(b):
                docx[r[len(b):]] = r

    # ---- TLA+
    tla_cfg = prof.get("tla", {})
    inv_prefix = tla_cfg.get("invariantPrefix", "Inv_")
    tla: dict[str, dict[str, Any]] = {}
    for d in tla_cfg.get("dirs", []):
        for fp in sorted((root / d).glob("*.tla")) if (root / d).is_dir() else []:
            if any(x in fp.name for x in tla_cfg.get("excludeNameContains", [])):
                continue
            syms = set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\([^)]*\))?\s*==", read_text(fp), flags=re.M))
            tla[fp.name] = {"rel": fp.relative_to(root).as_posix(), "symbols": syms,
                            "invariants": {s for s in syms if s.startswith(inv_prefix)}}

    # ---- siblings (frontend or backend peer repositories)
    strip = prof.get("frontendUrlStripPrefixes", [])
    sib_inv: dict[str, dict[str, Any]] = {}
    fe_calls: list[dict[str, Any]] = []
    fe_imports: list[tuple[str, str, list[str] | None]] = []
    fe_node_meta: dict[str, dict[str, Any]] = {}
    fe_stores: dict[str, dict[str, Any]] = {}
    sib_ts_parsed: list[tuple[str, dict[str, Any]]] = []
    for alias, s in sib.items():
        if not s["available"]:
            sib_inv[alias] = {"available": False, "files": set(), "routeKeys": set(), "routePaths": set()}
            continue
        src_root = s["abs"] / s["srcBase"] if s["srcBase"] else s["abs"]
        sfiles = sib_walked.get(alias) or walk_source(src_root)
        frels = {p.relative_to(src_root).as_posix() for p in sfiles}
        ts_sib_known = {
            r for r in frels
            if r.lower().endswith((".ts", ".tsx", ".js", ".jsx", ".vue"))
            and is_production_source(r)
            and not r.lower().endswith((".spec.ts", ".test.ts", ".spec.tsx", ".test.tsx", ".spec.js", ".test.js", ".spec.jsx", ".test.jsx", ".d.ts"))
        }
        keys: set[str] = set()
        paths: set[str] = set()
        rcfg = s.get("routes") or {}
        if rcfg:
            for p in walk_source(s["abs"]):
                prel = p.relative_to(s["abs"]).as_posix()
                if glob_match(prel, rcfg.get("files", [])):
                    t = read_text(p)
                    if rcfg.get("keyPattern"):
                        keys.update(re.findall(rcfg["keyPattern"], t))
                    if rcfg.get("pathPattern"):
                        paths.update(re.findall(rcfg["pathPattern"], t))
        sib_sql_files: list[Path] = []
        ts_sib_digest = hashlib.sha256("\n".join(sorted(ts_sib_known)).encode("utf-8")).hexdigest()[:16] if ts_sib_known else ""
        for p in sfiles:
            frel = p.relative_to(src_root).as_posix()
            s_ext = p.suffix.lower()
            qual_rel = f"{alias}:{frel}"
            if s_ext == ".sql" and not frel.startswith(("examples/", "example/", "fixtures/", "tests/", "test/")):
                sib_sql_files.append(p)
                continue
            if s_ext not in (".java", ".kt", ".xml", ".py", ".go", ".proto", ".ts", ".js", ".vue", ".tsx", ".jsx"):
                continue
            sib_ckey = f"__sib__:{alias}:{frel}"
            s_sig = ""
            s_cached: dict[str, Any] | None = None
            if use_cache:
                try:
                    st_s = p.stat()
                    ts_sfx_s = f":TS:{ts_sib_digest}" if s_ext in (".ts", ".tsx", ".js", ".jsx", ".vue") else ""
                    prev_s = prev_records.get(sib_ckey)
                    prev_racy_s = bool(prev_s and ":H:" in prev_s.get("sig", ""))
                    if st_s.st_mtime_ns >= racy_cutoff_ns or prev_racy_s:
                        s_sig = f"{st_s.st_size}:H:{_quick_content_hash(p)}{ts_sfx_s}"
                    else:
                        s_sig = f"{st_s.st_size}:T:{st_s.st_mtime_ns}{ts_sfx_s}"
                    if prev_s and prev_s.get("sig") == s_sig:
                        s_cached = prev_s.get("rec")
                except OSError:
                    s_cached = None

            if s_cached is not None:
                s_rec = s_cached
                reused_files_count += 1
            else:
                reparsed_files_count += 1
                s_rec = {"kind": "skip"}
                if is_test_source(frel):
                    ftxt = read_text(p)
                    trec = _extract_test_record(frel, ftxt)
                    trec["file"] = qual_rel
                    s_rec = {"kind": "test", "test": trec}
                elif s_ext in (".java", ".kt") and is_production_source(frel) and "/src/test/" not in f"/{frel}":
                    ftxt = read_text(p)
                    seps: list[dict[str, Any]] = []
                    if s_ext == ".java":
                        try:
                            seps = parse_spring_controller(ftxt, qual_rel)
                        except ValueError:
                            seps = []
                    sjinfo = analyze_jvm_file(ftxt, qual_rel, p.stem, is_controller=bool(seps))
                    s_rec = {"kind": "jvm", "stem": p.stem, "endpoints": seps, "jvm": _serialize_jvm_record(sjinfo), "grpcRefs": extract_grpc_refs(ftxt, s_ext)}
                elif s_ext == ".xml" and is_production_source(frel):
                    ftxt = read_text(p)
                    if "<mapper" in ftxt:
                        spx = parse_mapper_xml_v2(ftxt, qual_rel)
                        s_rec = {"kind": "xml", "xml": spx}
                elif s_ext == ".py" and is_production_source(frel) and not p.stem.startswith("test_"):
                    ftxt = read_text(p)
                    spinfo = analyze_python_file(ftxt, qual_rel)
                    if spinfo.get("endpoints"):
                        spinfo["role"] = "controller"
                    s_rec = {"kind": "py", "py": spinfo, "grpcRefs": extract_grpc_refs(ftxt, s_ext)}
                elif s_ext == ".go" and is_production_source(frel) and not p.stem.endswith("_test"):
                    ftxt = read_text(p)
                    seps_go = parse_go_routes_with_groups(ftxt, qual_rel, p.stem)
                    s_sql_refs = sorted({t.lower() for t in _SQL_TABLE_REF_RE.findall(ftxt)})
                    s_sql_writes = sorted(
                        t for t in s_sql_refs
                        if re.search(rf"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+{re.escape(t)}\b", ftxt, re.I)
                    )
                    sginfo = analyze_go_file(ftxt, qual_rel, has_routes=bool(seps_go))
                    s_rec = {
                        "kind": "go",
                        "stem": p.stem,
                        "endpoints": seps_go,
                        "hasRoutes": bool(seps_go),
                        "sqlRefs": s_sql_refs,
                        "sqlWrites": s_sql_writes,
                        "go": sginfo,
                        "grpcRefs": extract_grpc_refs(ftxt, s_ext),
                    }
                elif s_ext == ".proto" and is_production_source(frel):
                    ftxt = read_text(p)
                    s_rec = {"kind": "proto", "proto": parse_proto_file(ftxt, qual_rel)}
                elif s_ext in (".ts", ".js", ".vue", ".tsx", ".jsx") and frel in ts_sib_known:
                    ftxt = read_text(p)
                    fnode = f"fe:{alias}:{frel}"
                    ts_info = analyze_ts_file(ftxt, frel, ts_sib_known)
                    rec_sib_calls: list[dict[str, Any]] = []
                    sib_hcalls = ts_info.get("httpCalls") or ()
                    if sib_hcalls:
                        for hc in sib_hcalls:
                            rec_sib_calls.append({
                                "srcNode": fnode, "repo": alias, "file": frel,
                                "verb": hc["verb"], "raw": hc["raw"], "norm": normalize_url(hc["raw"], strip),
                                "fnName": hc.get("fnName", ""), "dtoTypes": hc.get("dtoTypes") or [],
                                "responseDtoTypes": hc.get("responseDtoTypes") or [],
                            })
                    else:
                        for m in _FE_API_CALL_RE.finditer(ftxt):
                            raw_u = m.group(2)
                            if len(raw_u) > 3:
                                verb = (m.group(1) or "ANY").upper()
                                if verb in ("DOWNLOAD", "UPLOAD"):
                                    verb = "POST" if verb == "UPLOAD" else "GET"
                                rec_sib_calls.append({"srcNode": fnode, "repo": alias, "file": frel, "verb": verb, "raw": raw_u, "norm": normalize_url(raw_u, strip)})
                    if rec_sib_calls:
                        tel_s = dict(ts_info.get("apiTelemetry") or {"isApiModule": True, "unresolvedCalls": 0, "customFactoryCalls": 0})
                        tel_s["extractedCalls"] = len(rec_sib_calls)
                        ts_info["apiTelemetry"] = tel_s
                    rec_sib_routes = parse_declarative_fe_routes(ftxt, frel, ts_sib_known) if glob_match(frel, decl_route_globs) else []
                    s_rec = {"kind": "fe_ts", "ts": ts_info, "feCalls": rec_sib_calls, "feRoutes": rec_sib_routes, "grpcRefs": extract_grpc_refs(ftxt, s_ext)}

            if use_cache and s_sig:
                next_records[sib_ckey] = {"sig": s_sig, "rec": s_rec}

            sk = s_rec.get("kind")
            if sk == "jvm":
                java_by_name[s_rec["stem"]].append(qual_rel)
                seps_h = [dict(ep) for ep in (s_rec.get("endpoints") or ())]
                if seps_h:
                    endpoints.extend(seps_h)
                    controllers[seps_h[0]["controller"]] = qual_rel
                jvm_items.append(_hydrate_jvm_record(s_rec["jvm"]))
                if s_rec.get("grpcRefs") and (s_rec["grpcRefs"].get("clients") or s_rec["grpcRefs"].get("servers")):
                    grpc_refs_by_node.append((f"be:class:{s_rec['stem']}", s_rec["grpcRefs"], qual_rel))
            elif sk == "xml":
                spx_h = dict(s_rec["xml"])
                if spx_h.get("columnProps"):
                    spx_h["columnProps"] = [tuple(x) for x in spx_h["columnProps"]]
                mapper_xmls[f"{alias}:{spx_h['key']}"] = spx_h
            elif sk == "py":
                sp_h = dict(s_rec["py"])
                if sp_h.get("endpoints"):
                    endpoints.extend([dict(ep) for ep in sp_h["endpoints"]])
                py_items.append((qual_rel, sp_h))
                if s_rec.get("grpcRefs") and (s_rec["grpcRefs"].get("clients") or s_rec["grpcRefs"].get("servers")):
                    grpc_refs_by_node.append((f"be:py:{qual_rel}", s_rec["grpcRefs"], qual_rel))
            elif sk == "go":
                seps_g = [dict(ep) for ep in (s_rec.get("endpoints") or ())]
                if seps_g:
                    endpoints.extend(seps_g)
                    controllers[s_rec["stem"]] = qual_rel
                go_parsed.append((qual_rel, bool(s_rec.get("hasRoutes")), list(s_rec.get("sqlRefs") or ()), list(s_rec.get("sqlWrites") or ()), dict(s_rec.get("go") or {})))
                if s_rec.get("grpcRefs") and (s_rec["grpcRefs"].get("clients") or s_rec["grpcRefs"].get("servers")):
                    grpc_refs_by_node.append((f"be:go:{qual_rel}", s_rec["grpcRefs"], qual_rel))
            elif sk == "proto":
                proto_defs.append(dict(s_rec["proto"]))
            elif sk == "fe_ts":
                fnode = f"fe:{alias}:{frel}"
                ts_info = dict(s_rec["ts"])
                fe_calls.extend(s_rec.get("feCalls") or ())
                sib_ts_parsed.append((fnode, ts_info))
                if s_rec.get("grpcRefs") and (s_rec["grpcRefs"].get("clients") or s_rec["grpcRefs"].get("servers")):
                    grpc_refs_by_node.append((fnode, s_rec["grpcRefs"], qual_rel))
                imp_sym_dict = ts_info.get("importedSymbols") or {}
                for imp_target in ts_info["imports"]:
                    fe_imports.append((fnode, f"fe:{alias}:{imp_target}", imp_sym_dict.get(imp_target)))
                for st_def in ts_info.get("storesDefined", []):
                    sid = st_def["id"]
                    fe_stores.setdefault(sid, {"id": sid, "file": qual_rel, "node": fnode, "hook": st_def["hook"], "framework": st_def["framework"]})
                sib_role = ts_info.get("role") or "fe_module"
                if sib_role == "ts_module":
                    sib_role = "fe_module"
                fmeta: dict[str, Any] = {"file": qual_rel, "role": sib_role}
                if ts_info["fields"]:
                    fmeta["fields"] = ts_info["fields"]
                if ts_info.get("uiFields"):
                    fmeta["uiFields"] = ts_info["uiFields"]
                if ts_info.get("uiFieldGroups"):
                    fmeta["uiFieldGroups"] = ts_info["uiFieldGroups"]
                if ts_info.get("functions"):
                    fmeta["functions"] = ts_info["functions"]
                if ts_info.get("methodSpans"):
                    fmeta["methodSpans"] = ts_info["methodSpans"]
                if ts_info.get("functionCalls"):
                    fmeta["functionCalls"] = ts_info["functionCalls"]
                if ts_info.get("apiTelemetry"):
                    fmeta["apiTelemetry"] = ts_info["apiTelemetry"]
                fe_node_meta[fnode] = fmeta
                for dr in (s_rec.get("feRoutes") or ()):
                    r_path = dr["path"]
                    if r_path not in primary_fe_routes:
                        primary_fe_routes[r_path] = {
                            **dr,
                            "file": qual_rel,
                            "viewFile": f"{alias}:{dr['viewFile']}" if dr.get("viewFile") else "",
                            "viewNode": f"fe:{alias}:{dr['viewFile']}" if dr.get("viewFile") else "",
                        }
            elif sk == "test" and s_rec.get("test"):
                test_index.append(dict(s_rec["test"]))
        if sib_sql_files:
            sib_mig_t: dict[str, set[str]] = {}
            sib_views_t: dict[str, set[str]] = {}
            for sp in sorted(sib_sql_files, key=_version_key):
                apply_sql(read_text(sp), sib_mig_t, sib_views_t)
            for t, cols in itertools.chain(sib_mig_t.items(), sib_views_t.items()):
                tables.setdefault(t.lower(), set()).update(c.lower() for c in cols)
        sib_inv[alias] = {"available": True, "files": frels, "routeKeys": keys, "routePaths": paths, "srcRoot": src_root}

    # Register Drizzle tables, frontend stores, HTTP calls & routes from pre-parsed primary TS/JS/Vue records
    drizzle_var_tables: dict[str, str] = {}
    fe_routes: dict[str, dict[str, Any]] = dict(primary_fe_routes)
    fe_calls.extend(primary_fe_calls)
    for tnid, tinfo in ts_parsed:
        rel_ts = tinfo["file"]
        for tbl_nm, dcols in tinfo.get("drizzleTables", {}).items():
            tables.setdefault(tbl_nm, set()).update(dcols)
        for vnm, tbl_nm in tinfo.get("drizzleVarToTable", {}).items():
            drizzle_var_tables[vnm] = tbl_nm
        for st_def in tinfo.get("storesDefined", []):
            sid = st_def["id"]
            fe_stores.setdefault(sid, {"id": sid, "file": rel_ts, "node": tnid, "hook": st_def["hook"], "framework": st_def["framework"]})

    # ---- code graph edges
    edges: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add(src: str, dst: str, rel_type: str, conf: str, ev: str, symbols: list[str] | None = None) -> None:
        k = (src, dst, rel_type)
        existing = seen.get(k)
        if existing is None:
            e_obj: dict[str, Any] = {"source": src, "target": dst, "relation": rel_type, "confidence": conf, "evidence": ev}
            if symbols:
                e_obj["symbols"] = sorted(set(symbols))
            seen[k] = e_obj
            edges.append(e_obj)
        elif symbols:
            merged = sorted(set(existing.get("symbols") or ()) | set(symbols))
            if merged:
                existing["symbols"] = merged

    for it in jvm_items:
        for t in itertools.chain(it.get("rawSqlWriteTables", ()), it.get("rawSqlReadTables", ()), it.get("rawSqlLockTables", ())):
            tables.setdefault(t, set())
    for _, pinfo in py_items:
        for t in itertools.chain(pinfo.get("rawSqlWriteTables", ()), pinfo.get("rawSqlReadTables", ())):
            tables.setdefault(t, set())
    known_tables = set(tables)
    entity_nodes, table_xmls = wire_jvm_and_xml_edges(jvm_items, mapper_xmls, known_tables, add)
    for key, xi in mapper_xmls.items():
        xinfo: dict[str, Any] = {"file": xi["file"], "role": "mapper_xml"}
        if xi.get("columnProps"):
            xinfo["columnProps"] = xi["columnProps"]
        if xi.get("baseResultMaps"):
            xinfo["baseResultMaps"] = xi["baseResultMaps"]
        if xi.get("paramProps"):
            xinfo["paramProps"] = xi["paramProps"]
        entity_nodes[f"be:xml:{key}"] = xinfo
    entity_nodes.update(fe_node_meta)

    py_mod_map = {r[:-3].replace("/", "."): f"be:py:{r}" for r, _ in py_items if r.endswith(".py")}
    for r, _ in py_items:
        if r.endswith("/__init__.py"):
            py_mod_map[r[:-12].replace("/", ".")] = f"be:py:{r}"
    py_entity_tables: dict[str, list[str]] = {}
    py_class_tables: dict[str, list[str]] = {}
    for rel, pinfo in py_items:
        pnid = f"be:py:{rel}"
        pmeta: dict[str, Any] = {"file": rel, "role": pinfo["role"]}
        if pinfo["fields"]:
            pmeta["fields"] = pinfo["fields"]
        if pinfo.get("functions"):
            pmeta["functions"] = pinfo["functions"]
        if pinfo.get("methodSpans"):
            pmeta["methodSpans"] = pinfo["methodSpans"]
        if pinfo.get("functionCalls"):
            pmeta["functionCalls"] = pinfo["functionCalls"]
        if pinfo.get("classes"):
            pmeta["classes"] = pinfo["classes"]
        if pinfo["tables"]:
            pmeta["table"] = pinfo["tables"][0]
            py_entity_tables[pnid] = pinfo["tables"]
            for cls_nm in pinfo.get("classes", []):
                py_class_tables[cls_nm] = pinfo["tables"]
        entity_nodes[pnid] = pmeta
        for t in pinfo["tables"]:
            if not known_tables or t in known_tables:
                add(pnid, f"db:table:{t}", "MAPS_TABLE", "EXTRACTED", rel)
        for t in pinfo.get("rawSqlWriteTables", ()):
            add(pnid, f"db:table:{t}", "WRITES_TABLE", "EXTRACTED", f"SQL sink in {rel}")
        for t in pinfo.get("rawSqlReadTables", ()):
            add(pnid, f"db:table:{t}", "READS_TABLE", "EXTRACTED", f"SQL sink in {rel}")
    for rel, pinfo in py_items:
        pnid = f"be:py:{rel}"
        imported_nids: set[str] = set()
        used_set = set(pinfo.get("usedNames") or ())
        bindings = pinfo.get("importedBindings")
        if bindings:
            by_dst: dict[str, list[str]] = collections.defaultdict(list)
            for b in bindings:
                mod_b, sym_b, loc_b, is_c = b["module"], b["symbol"], b["local"], b["isConst"]
                # Resolve either `from pkg.mod import fn` or `from pkg import mod`
                cands_mod = [f"{mod_b}.{sym_b}" if mod_b and sym_b != "*" else mod_b, mod_b]
                dst_hit = None
                for cm in cands_mod:
                    if not cm:
                        continue
                    if cm in py_mod_map:
                        dst_hit = py_mod_map[cm]
                        break
                    for mk, dnid in py_mod_map.items():
                        if mk.endswith("." + cm):
                            dst_hit = dnid
                            break
                    if dst_hit:
                        break
                if not dst_hit or dst_hit == pnid:
                    continue
                if is_c and dst_hit.endswith("/__init__.py"):
                    continue
                if used_set and loc_b != "*" and loc_b not in used_set:
                    continue
                by_dst[dst_hit].append(sym_b)
            for dst_nid, syms in sorted(by_dst.items()):
                imported_nids.add(dst_nid)
                uniq_syms = sorted(set(syms))
                ev = f"symbols: {', '.join(uniq_syms[:8])}"
                add(pnid, dst_nid, "DEPENDS_ON", "EXTRACTED", ev, uniq_syms)
        else:
            for imp in pinfo["imports"]:
                for mod_key, dst_nid in py_mod_map.items():
                    if dst_nid != pnid and (mod_key == imp or mod_key.endswith("." + imp) or imp.startswith(mod_key + ".")):
                        add(pnid, dst_nid, "DEPENDS_ON", "INFERRED", f"import {imp}")
                        imported_nids.add(dst_nid)
        wired_write_tables: set[str] = set()
        for wsym in pinfo.get("writeSymbols", []):
            for t in py_class_tables.get(wsym, ()):
                if not known_tables or t in known_tables:
                    add(pnid, f"db:table:{t}", "WRITES_TABLE", "EXTRACTED", f"AST ORM write({wsym}) in {rel}")
                    wired_write_tables.add(t)
        for rsym in pinfo.get("readSymbols", []):
            for t in py_class_tables.get(rsym, ()):
                if not known_tables or t in known_tables:
                    add(pnid, f"db:table:{t}", "READS_TABLE", "EXTRACTED", f"AST ORM read({rsym}) in {rel}")
        if pinfo.get("hasWrites") and not wired_write_tables:
            for dst_nid in imported_nids:
                if dst_nid in py_entity_tables:
                    for t in py_entity_tables[dst_nid]:
                        if not known_tables or t in known_tables:
                            add(pnid, f"db:table:{t}", "WRITES_TABLE", "INFERRED", f"ORM write in {rel}")
    if ts_parsed:
        ts_entity_tables: dict[str, list[str]] = {}
        for tnid, tinfo in ts_parsed:
            rel = tinfo["file"]
            tmeta: dict[str, Any] = {"file": rel, "role": tinfo["role"]}
            if tinfo["fields"]:
                tmeta["fields"] = tinfo["fields"]
            if tinfo.get("uiFields"):
                tmeta["uiFields"] = tinfo["uiFields"]
            if tinfo.get("uiFieldGroups"):
                tmeta["uiFieldGroups"] = tinfo["uiFieldGroups"]
            if tinfo.get("functions"):
                tmeta["functions"] = tinfo["functions"]
            if tinfo.get("methodSpans"):
                tmeta["methodSpans"] = tinfo["methodSpans"]
            if tinfo.get("functionCalls"):
                tmeta["functionCalls"] = tinfo["functionCalls"]
            if tinfo.get("apiTelemetry"):
                tmeta["apiTelemetry"] = tinfo["apiTelemetry"]
            if tinfo["tables"]:
                tmeta["table"] = tinfo["tables"][0]
                ts_entity_tables[tnid] = tinfo["tables"]
            entity_nodes[tnid] = tmeta
            for t in tinfo["tables"]:
                add(tnid, f"db:table:{t}", "MAPS_TABLE", "EXTRACTED", rel)
            for pm_name in tinfo["prismaWriteModels"]:
                mapped_t = prisma_model_map.get(pm_name.lower())
                cands = ([mapped_t] if mapped_t else []) + [
                    pm_name, pm_name + "s", pm_name + "es",
                    (pm_name[:-1] + "ies") if pm_name.endswith("y") else "",
                ]
                for cand_t in cands:
                    if cand_t and cand_t in known_tables:
                        conf = "EXTRACTED" if cand_t == mapped_t else "INFERRED"
                        add(tnid, f"db:table:{cand_t}", "WRITES_TABLE", conf, f"prisma write in {rel}")
                        break
            for pm_name in tinfo.get("prismaReadModels", []):
                mapped_t = prisma_model_map.get(pm_name.lower())
                cands = ([mapped_t] if mapped_t else []) + [
                    pm_name, pm_name + "s", pm_name + "es",
                    (pm_name[:-1] + "ies") if pm_name.endswith("y") else "",
                ]
                for cand_t in cands:
                    if cand_t and cand_t in known_tables:
                        conf = "EXTRACTED" if cand_t == mapped_t else "INFERRED"
                        add(tnid, f"db:table:{cand_t}", "READS_TABLE", conf, f"prisma read in {rel}")
                        break
            for dvar in tinfo.get("drizzleWriteVars", []):
                dtbl = drizzle_var_tables.get(dvar)
                if dtbl and dtbl in known_tables:
                    add(tnid, f"db:table:{dtbl}", "WRITES_TABLE", "EXTRACTED", f"drizzle write({dvar}) in {rel}")
            for dvar in tinfo.get("drizzleReadVars", []):
                dtbl = drizzle_var_tables.get(dvar)
                if dtbl and dtbl in known_tables:
                    add(tnid, f"db:table:{dtbl}", "READS_TABLE", "EXTRACTED", f"drizzle read({dvar}) in {rel}")
        for tnid, tinfo in ts_parsed:
            imp_syms_map = tinfo.get("importedSymbols") or {}
            for imp_target in tinfo["imports"]:
                dst_nid = f"be:ts:{imp_target}"
                add(tnid, dst_nid, "DEPENDS_ON", "EXTRACTED", "import", imp_syms_map.get(imp_target))
                if tinfo["hasRepoWrites"] and dst_nid in ts_entity_tables:
                    for t in ts_entity_tables[dst_nid]:
                        add(tnid, f"db:table:{t}", "WRITES_TABLE", "INFERRED", f"repo write in {tinfo['file']}")
    # Wire frontend page routes -> rendered views
    for rpath, rinfo in sorted(fe_routes.items()):
        rnid = f"route:{rpath}"
        entity_nodes[rnid] = {"file": rinfo["file"], "role": "fe_route", "path": rpath, "name": rinfo.get("name", "")}
        vnode = rinfo.get("viewNode") or ""
        vf = rinfo.get("viewFile") or ""
        if vnode and vnode in entity_nodes:
            add(rnid, vnode, "RENDERS_VIEW", "EXTRACTED", rinfo["file"])
        elif vf and f"be:ts:{vf}" in entity_nodes:
            add(rnid, f"be:ts:{vf}", "RENDERS_VIEW", "EXTRACTED", rinfo["file"])
    # Wire frontend global stores (Pinia / Zustand / Redux) + singleton stateful composables & atomic stores
    all_virtual_stores: dict[str, dict[str, Any]] = dict(fe_stores)
    for owner_nid, tinfo in itertools.chain(ts_parsed, sib_ts_parsed):
        owner_file = entity_nodes.get(owner_nid, {}).get("file", tinfo["file"])
        for st_def in tinfo.get("singletonStoresDefined", ()):
            sid = st_def["id"]
            all_virtual_stores.setdefault(sid, {
                "id": sid,
                "file": owner_file,
                "node": owner_nid,
                "hook": st_def["hook"],
                "framework": st_def["framework"],
            })

    hook_to_store: dict[str, str] = {}
    node_to_store: dict[str, str] = {}
    for sid, sinfo in sorted(all_virtual_stores.items()):
        snid = f"state:store:{sid}"
        entity_nodes[snid] = {"file": sinfo["file"], "role": "store", "framework": sinfo["framework"], "hook": sinfo["hook"]}
        add(sinfo["node"], snid, "MAPS_STORE", "EXTRACTED", sinfo["file"])
        if sinfo.get("hook"):
            hook_to_store[sinfo["hook"]] = sid
        node_to_store[sinfo["node"]] = sid
    for caller_nid, tinfo in itertools.chain(ts_parsed, sib_ts_parsed):
        wired_stores: set[str] = set()
        merged_hooks: dict[str, bool] = dict(tinfo.get("usedStoreHooks") or {})
        for chook, is_cw in (tinfo.get("usedComposableHooks") or {}).items():
            merged_hooks[chook] = merged_hooks.get(chook, False) or is_cw
        for hook_nm, is_w in merged_hooks.items():
            sid = hook_to_store.get(hook_nm)
            if sid and caller_nid != all_virtual_stores[sid]["node"]:
                add(caller_nid, f"state:store:{sid}", "WRITES_STORE" if is_w else "READS_STORE", "EXTRACTED", f"{hook_nm}() in {tinfo['file']}", [hook_nm])
                wired_stores.add(sid)
        prefix_kind = "fe:" + caller_nid.split(":", 2)[1] + ":" if caller_nid.startswith("fe:") else "be:ts:"
        for imp_target in tinfo.get("imports", []):
            imp_nid = f"{prefix_kind}{imp_target}"
            sid = node_to_store.get(imp_nid)
            if sid and sid not in wired_stores and caller_nid != imp_nid:
                rel_st = "WRITES_STORE" if tinfo.get("hasGenericStoreMutation") else "READS_STORE"
                add(caller_nid, f"state:store:{sid}", rel_st, "INFERRED", f"import store in {tinfo['file']}")
    for rel, has_r, sql_refs, sql_writes, ginfo in go_parsed:
        gnid = f"be:go:{rel}"
        gmeta: dict[str, Any] = {"file": rel, "role": ginfo.get("role") or ("controller" if has_r else "service")}
        if ginfo.get("fields"):
            gmeta["fields"] = ginfo["fields"]
        if ginfo.get("functions"):
            gmeta["functions"] = ginfo["functions"]
        if ginfo.get("methodSpans"):
            gmeta["methodSpans"] = ginfo["methodSpans"]
        if ginfo.get("functionCalls"):
            gmeta["functionCalls"] = ginfo["functionCalls"]
        entity_nodes[gnid] = gmeta
        w_set = set(sql_writes)
        for t in set(sql_refs) & known_tables:
            rel_t = "WRITES_TABLE" if t in w_set else "READS_TABLE"
            add(gnid, f"db:table:{t}", rel_t, "INFERRED", rel)

    # ---- gateway/proxy rewrites + optional OpenAPI/Spring-Actuator snapshot enrichment
    gw_roots: list[tuple[str, Path]] = [("", root)]
    for alias, s in sib.items():
        if s.get("available"):
            gw_roots.append((alias, s["abs"]))
    gateway_rewrites = extract_gateway_rewrites(gw_roots, prof.get("gatewayRewrites"))
    snap_loaded = load_external_snapshots(root, prof)
    snap_sources: list[str] = list(snap_loaded.get("sources") or ())
    if snap_loaded.get("endpoints"):
        existing_ep_idx: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
        for ep in endpoints:
            existing_ep_idx[(ep["method"], normalize_url(ep["path"], []))].append(ep)
            if strip:
                existing_ep_idx[(ep["method"], normalize_url(ep["path"], strip))].append(ep)
        for sep in snap_loaded["endpoints"]:
            s_norm = normalize_url(sep["path"], [])
            s_strip = normalize_url(sep["path"], strip) if strip else s_norm
            matched_eps = existing_ep_idx.get((sep["method"], s_norm)) or existing_ep_idx.get((sep["method"], s_strip))
            if matched_eps:
                for mep in matched_eps:
                    for fk in ("schemaResponseFields", "schemaRequestFields", "schemaRequiredFields"):
                        if sep.get(fk):
                            mep[fk] = sorted(set(mep.get(fk) or ()) | set(sep[fk]))
            else:
                # Try to bind Actuator controller name to a real scanned class file if present
                if sep.get("controller") and sep["controller"] in java_by_name:
                    sep["file"] = java_by_name[sep["controller"]][0]
                endpoints.append(sep)
                existing_ep_idx[(sep["method"], s_norm)].append(sep)

    # ---- gRPC .proto definitions & cross-repo CALLS_GRPC / IMPLEMENTS_GRPC edges
    grpc_services: dict[str, dict[str, Any]] = {}
    for pd in proto_defs:
        for svc in pd.get("services") or ():
            snm = svc["name"]
            gnid = f"grpc:{snm}"
            grpc_services[snm] = {
                "name": snm,
                "fqn": svc["fqn"],
                "file": svc["file"],
                "rpcs": svc.get("rpcs") or [],
            }
            entity_nodes[gnid] = {
                "file": svc["file"],
                "role": "grpc_service",
                "fqn": svc["fqn"],
                "rpcs": [r["name"] for r in (svc.get("rpcs") or ())],
            }
    for src_nid, grefs, fpath in grpc_refs_by_node:
        for sname in grefs.get("clients") or ():
            gnid = f"grpc:{sname}"
            if gnid not in entity_nodes:
                entity_nodes[gnid] = {"file": "", "role": "grpc_service", "fqn": sname, "rpcs": []}
                grpc_services.setdefault(sname, {"name": sname, "fqn": sname, "file": "", "rpcs": []})
            add(src_nid, gnid, "CALLS_GRPC", "EXTRACTED" if grpc_services[sname]["file"] else "INFERRED", fpath, [sname])
        for sname in grefs.get("servers") or ():
            gnid = f"grpc:{sname}"
            if gnid not in entity_nodes:
                entity_nodes[gnid] = {"file": fpath, "role": "grpc_service", "fqn": sname, "rpcs": []}
                grpc_services.setdefault(sname, {"name": sname, "fqn": sname, "file": fpath, "rpcs": []})
            add(src_nid, gnid, "IMPLEMENTS_GRPC", "EXTRACTED", fpath, [sname])

    ctrl_node_by_file = {meta["file"]: nid for nid, meta in entity_nodes.items() if meta.get("role") == "controller"}
    dto_nodes_by_simple: dict[str, list[str]] = collections.defaultdict(list)
    for d_nid, d_meta in entity_nodes.items():
        if d_nid.startswith("be:class:"):
            simp = d_nid.split("be:class:", 1)[1].rsplit(".", 1)[-1]
            dto_nodes_by_simple[simp].append(d_nid)
        elif d_nid.startswith(("be:py:", "be:ts:", "be:go:")):
            for cls_n in (d_meta.get("classes") or ()):
                dto_nodes_by_simple[cls_n].append(d_nid)
            for f_obj in (d_meta.get("fields") or ()):
                if f_obj.get("owner") and d_nid not in dto_nodes_by_simple[f_obj["owner"]]:
                    dto_nodes_by_simple[f_obj["owner"]].append(d_nid)

    def _pick_dto_nodes(dt_name: str, ctrl_file: str) -> list[str]:
        cands = dto_nodes_by_simple.get(dt_name) or []
        if len(cands) <= 1:
            return cands
        ctrl_mod = ctrl_file.split("/src/", 1)[0] if "/src/" in ctrl_file else ""
        if ctrl_mod:
            same_mod = [c for c in cands if (entity_nodes.get(c) or {}).get("file", "").startswith(ctrl_mod + "/")]
            if same_mod:
                return same_mod[:2]
        return cands[:2]

    by_norm: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for ep in endpoints:
        raw_norm = normalize_url(ep["path"], [])
        stripped_norm = normalize_url(ep["path"], strip) if strip else raw_norm
        ep["normPath"] = raw_norm
        ep["strippedNormPath"] = stripped_norm
        by_norm[raw_norm].append(ep)
        if stripped_norm != raw_norm:
            by_norm[stripped_norm].append(ep)
        cnid = ctrl_node_by_file.get(ep["file"], f"be:class:{ep['controller']}")
        ep_hdl = ep.get("handler") or ""
        ep_ev = f"{ep['file']}#{ep_hdl}" if ep_hdl else ep["file"]
        api_nid = f"api:{ep['method']} {ep['path']}"
        api_meta: dict[str, Any] = {
            "file": ep["file"], "role": "api_endpoint", "method": ep["method"], "path": ep["path"],
        }
        if ep_hdl:
            api_meta["handler"] = ep_hdl
        if ep.get("responseTypes"):
            api_meta["responseTypes"] = ep["responseTypes"]
        if ep.get("requestTypes"):
            api_meta["requestTypes"] = ep["requestTypes"]
        if ep.get("bodyTypes"):
            api_meta["bodyTypes"] = ep["bodyTypes"]
        if ep.get("schemaResponseFields"):
            api_meta["schemaResponseFields"] = ep["schemaResponseFields"]
        if ep.get("schemaRequestFields"):
            api_meta["schemaRequestFields"] = ep["schemaRequestFields"]
        if ep.get("schemaRequiredFields"):
            api_meta["schemaRequiredFields"] = ep["schemaRequiredFields"]
        entity_nodes.setdefault(api_nid, api_meta)
        add(
            api_nid,
            cnid,
            "HANDLED_BY",
            "EXTRACTED" if ep["parser"] in ("spring", "ast", "nextjs", "nuxt", "go-group", "actuator", "openapi") else "INFERRED",
            ep_ev,
            [ep_hdl] if ep_hdl else None,
        )
        for r_dt in (ep.get("responseTypes") or ()):
            for dto_nid in _pick_dto_nodes(r_dt, ep["file"]):
                add(api_nid, dto_nid, "RETURNS_DTO", "EXTRACTED", ep_ev, [r_dt])
        for q_dt in (ep.get("requestTypes") or ()):
            for dto_nid in _pick_dto_nodes(q_dt, ep["file"]):
                add(api_nid, dto_nid, "ACCEPTS_DTO", "EXTRACTED", ep_ev, [q_dt])

    unmatched_fe_calls: list[dict[str, Any]] = []
    for call in fe_calls:
        src = call["srcNode"]
        c_verb = call.get("verb") or "ANY"
        c_syms = [call["fnName"]] if call.get("fnName") else None
        c_dtos = [d for d in (call.get("dtoTypes") or ()) if d]
        c_resp_dtos = [d for d in (call.get("responseDtoTypes") or ()) if d]
        raw_u = call["raw"]
        cands = rewrite_url_candidates(raw_u, gateway_rewrites, strip, normalize_url)
        matched_via: str | None = None
        exact: list[dict[str, Any]] = []
        for cand_norm, rw_label in cands:
            hit_e = by_norm.get(cand_norm, [])
            if hit_e:
                exact = hit_e
                matched_via = rw_label
                break
        if exact:
            verb_filtered = [ep for ep in exact if c_verb == "ANY" or ep["method"] in (c_verb, "ANY")]
            chosen_exact = verb_filtered or exact
            seen_ep_ids: set[str] = set()
            ev_txt = f"{raw_u} [via {matched_via}]" if matched_via else raw_u
            for ep in chosen_exact:
                ep_nid = f"api:{ep['method']} {ep['path']}"
                if ep_nid not in seen_ep_ids:
                    seen_ep_ids.add(ep_nid)
                    add(src, ep_nid, "CALLS_HTTP", "EXTRACTED" if len(chosen_exact) <= 2 else "INFERRED", ev_txt, c_syms)
                    e_rec = seen.get((src, ep_nid, "CALLS_HTTP"))
                    if e_rec is not None:
                        if c_verb and c_verb != "ANY":
                            e_rec["callVerb"] = c_verb
                        if matched_via:
                            e_rec["viaRewrite"] = matched_via
                        if c_dtos:
                            e_rec["dtoTypes"] = sorted(set(e_rec.get("dtoTypes") or ()) | set(c_dtos))
                        if c_resp_dtos:
                            e_rec["responseDtoTypes"] = sorted(set(e_rec.get("responseDtoTypes") or ()) | set(c_resp_dtos))
        else:
            shaped: list[dict[str, Any]] = []
            for cand_norm, rw_label in cands:
                sh = [
                    ep for ep in endpoints
                    if url_shapes_match(cand_norm, ep["normPath"]) or url_shapes_match(cand_norm, ep.get("strippedNormPath", ep["normPath"]))
                ]
                if sh:
                    shaped = sh
                    matched_via = rw_label
                    break
            if shaped:
                verb_shaped = [ep for ep in shaped if c_verb == "ANY" or ep["method"] in (c_verb, "ANY")]
                ev_txt = f"template {raw_u} [via {matched_via}]" if matched_via else f"template {raw_u}"
                for ep in (verb_shaped or shaped)[:5]:
                    ep_nid = f"api:{ep['method']} {ep['path']}"
                    add(src, ep_nid, "CALLS_HTTP", "INFERRED", ev_txt, c_syms)
                    e_rec = seen.get((src, ep_nid, "CALLS_HTTP"))
                    if e_rec is not None:
                        if c_verb and c_verb != "ANY":
                            e_rec["callVerb"] = c_verb
                        if matched_via:
                            e_rec["viaRewrite"] = matched_via
                        if c_dtos:
                            e_rec["dtoTypes"] = sorted(set(e_rec.get("dtoTypes") or ()) | set(c_dtos))
                        if c_resp_dtos:
                            e_rec["responseDtoTypes"] = sorted(set(e_rec.get("responseDtoTypes") or ()) | set(c_resp_dtos))
            elif not endpoints:
                ext_api = f"api:{c_verb} {call['norm']}"
                entity_nodes.setdefault(ext_api, {"file": call["file"], "role": "external_api"})
                add(src, ext_api, "CALLS_HTTP", "EXTRACTED", raw_u, c_syms)
            else:
                low_raw = raw_u.strip().lower()
                if (
                    not low_raw.startswith(("http://", "https://", "//", "ws://", "wss://"))
                    and not low_raw.endswith((".png", ".jpg", ".jpeg", ".svg", ".gif", ".ico", ".css", ".js", ".json", ".woff", ".woff2", ".html"))
                    and len(call["norm"]) > 2
                ):
                    unmatched_fe_calls.append({
                        "srcNode": src,
                        "file": f"{call['repo']}:{call['file']}" if call.get("repo") else call["file"],
                        "fnName": call.get("fnName", ""),
                        "verb": c_verb,
                        "raw": raw_u,
                        "norm": call["norm"],
                        "candidatesTried": [c for c, _ in cands[:6]],
                    })
    for fsrc, fdst, fsyms in fe_imports:
        add(fsrc, fdst, "FE_IMPORTS", "EXTRACTED", "module import", fsyms)

    wire_invisible_channels(
        jvm_items,
        py_items,
        list(itertools.chain(ts_parsed, sib_ts_parsed)),
        entity_nodes,
        add,
    )

    deg_in: collections.Counter[str] = collections.Counter(e["target"] for e in edges)
    deg_out: collections.Counter[str] = collections.Counter(e["source"] for e in edges)
    god = sorted(
        ({"entity": n, "inDegree": deg_in[n], "outDegree": deg_out[n], "hubScore": deg_in[n] * 2 + deg_out[n]}
         for n in set(deg_in) | set(deg_out) if not n.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:"))),
        key=lambda x: (-x["hubScore"], x["entity"]),
    )
    multi = sorted(({"table": t, "xmlCount": len(x), "xmlFiles": sorted(x)} for t, x in table_xmls.items() if len(x) >= 3),
                   key=lambda x: (-x["xmlCount"], x["table"]))
    hotspots.sort(key=lambda h: (-h["archetypeCount"], h["file"]))
    dups = sorted(n for n, v in java_by_name.items() if len(v) > 1 and n != "package-info")
    if dups:
        warnings.append(f"DUPLICATE_SIMPLE_CLASS_NAMES [{len(dups)}]: {', '.join(dups[:10])}")

    result = {
        "scannedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "astBackend": ast_backend_status(),
        "cacheHit": False,
        "incrementalDelta": bool(reused_files_count > 0),
        "reusedCachedFiles": reused_files_count,
        "reparsedFiles": reparsed_files_count,
        "primaryRels": rels,
        "entityNodes": entity_nodes,
        "javaByName": dict(java_by_name),
        "endpoints": endpoints,
        "controllers": controllers,
        "services": services,
        "mappers": mappers,
        "mapperXmls": mapper_xmls,
        "docTables": doc_tables,
        "tables": tables,
        "views": set(views),
        "bpmns": bpmns,
        "docx": docx,
        "tla": tla,
        "feRoutes": fe_routes,
        "feStores": fe_stores,
        "gatewayRewrites": gateway_rewrites,
        "unmatchedFeCalls": unmatched_fe_calls,
        "grpcServices": grpc_services,
        "snapshots": snap_sources,
        "siblings": sib_inv,
        "siblingScopes": {
            a: {"srcBase": s.get("srcBase", ""), "monitoredPrefixes": list(s.get("monitoredPrefixes") or [])}
            for a, s in sib.items()
        },
        "edges": edges,
        "godNodes": god,
        "multiQueryTables": multi,
        "stateHotspots": hotspots,
        "testIndex": sorted(test_index, key=lambda x: x["file"]),
        "warnings": warnings,
    }
    if use_cache and persist_cache:
        save_cached_scan(root, prof, sib, files, sib_walked, result)
        save_file_records_cache(root, prof, next_records)
    return result


def summary(inv: dict[str, Any], top: int = 25) -> dict[str, Any]:
    conf = collections.Counter(e["confidence"] for e in inv["edges"])
    rel_counts = collections.Counter(e["relation"] for e in inv["edges"])
    role_counts = collections.Counter(m.get("role", "unknown") for m in (inv.get("entityNodes") or {}).values())
    return {
        "scannedAt": inv["scannedAt"],
        "cacheHit": bool(inv.get("cacheHit", False)),
        "denominators": {
            "endpoints": len(inv["endpoints"]),
            "controllers": len(inv["controllers"]),
            "services": len(inv["services"]),
            "mappers": len(inv["mappers"]),
            "mapperXmls": len(inv["mapperXmls"]),
            "entityNodesByRole": dict(role_counts),
            "tables": len(inv["tables"]),
            "docTables": len(inv["docTables"]),
            "views": len(inv["views"]),
            "bpmns": len(inv["bpmns"]),
            "docxTemplates": len({v for v in inv["docx"].values()}),
            "tlaSpecs": len(inv["tla"]),
            "feRoutes": len(inv.get("feRoutes", {})),
            "feStores": len(inv.get("feStores", {})),
            "gatewayRewrites": len(inv.get("gatewayRewrites", [])),
            "grpcServices": len(inv.get("grpcServices", {})),
            "unmatchedFeCalls": len(inv.get("unmatchedFeCalls", [])),
            "siblings": {a: {"available": s["available"], "files": len(s["files"])} for a, s in inv["siblings"].items()},
        },
        "edgeStats": {"total": len(inv["edges"]), "byConfidence": dict(conf), "byRelation": dict(rel_counts)},
        "godNodes": inv["godNodes"][:top],
        "multiQueryTables": inv["multiQueryTables"][:top],
        "stateHotspots": {"total": len(inv["stateHotspots"]), f"top{top}": inv["stateHotspots"][:top]},
        "warnings": inv["warnings"][:top],
        "warningCount": len(inv["warnings"]),
    }


def build_code_graph_payload(inv: dict[str, Any]) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = dict(inv.get("entityNodes") or {})
    if not nodes:
        for name, rel in list(inv["controllers"].items()) + list(inv["services"].items()) + list(inv["mappers"].items()):
            nodes[f"be:class:{name}"] = {"file": rel}
        for key, xi in inv["mapperXmls"].items():
            nodes[f"be:xml:{key}"] = {"file": xi["file"]}
    tables_out = {t: sorted(cols) for t, cols in (inv.get("tables") or {}).items()}
    return {
        "generatedAt": inv["scannedAt"],
        "nodes": nodes,
        "edges": inv["edges"],
        "tables": tables_out,
        "feRoutes": inv.get("feRoutes", {}),
        "feStores": inv.get("feStores", {}),
        "gatewayRewrites": inv.get("gatewayRewrites", []),
        "unmatchedFeCalls": inv.get("unmatchedFeCalls", []),
        "grpcServices": inv.get("grpcServices", {}),
        "snapshots": inv.get("snapshots", []),
        "siblingScopes": inv.get("siblingScopes", {}),
        "testIndex": inv.get("testIndex", []),
    }


def write_code_graph(graph_dir: Path, inv: dict[str, Any]) -> Path:
    out = graph_dir / "_meta/code-graph.json"
    payload = build_code_graph_payload(inv)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return out


def load_code_graph(graph_dir: Path) -> dict[str, Any] | None:
    p = graph_dir / "_meta/code-graph.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
