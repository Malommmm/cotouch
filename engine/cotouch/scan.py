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
    resolve_ts_cross_file_consts_and_types,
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
    parse_go_routes_with_groups_and_meta,
    parse_proto_file,
    prefix_families_compatible,
    rewrite_url_candidates,
    rewrite_url_candidates_rich,
)
from .ts_ast import ast_backend_status

# ----------------------------------------------------------------------------- Spring parser
# Ported from a production-proven, stdlib-only exporter: no regex guessing of routes.

_TOKEN = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/')
_STRING = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"')
_CHAR_LIT = re.compile(r"'(?:\\.|[^'\\])*'")
_STRING_OR_CHAR = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')


def _mask_java_literals(source: str) -> str:
    return _STRING_OR_CHAR.sub(lambda m: " " * len(m.group()), source)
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
        if ch == '"' and source.startswith('"""', i):
            end_tb = source.find('"""', i + 3)
            if end_tb == -1:
                raise ValueError("Unterminated Java text block")
            i = end_tb + 3
            continue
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
        elif text[i] == "'":
            m = _CHAR_LIT.match(text, i)
            if not m:
                raise ValueError("Unterminated char literal")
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
    return "".join(p[3:-3] if p.startswith('"""') and p.endswith('"""') else json.loads(p) for p in parts)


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


_META_SKIP_ANNS = {
    "Target", "Retention", "Documented", "Inherited", "RequestMapping", "ResponseBody",
    "Component", "Indexed", "SuppressWarnings",
}


def parse_spring_controller_meta_annotation(source: str) -> dict[str, Any] | None:
    """Detect custom Spring composed controller meta-annotations (e.g. `@AdminRestController` annotated with `@RestController`)."""
    if "@interface" not in source:
        return None
    clean = _without_comments(source)
    masked = _mask_java_literals(clean)
    decl = re.search(r"@interface\s+(\w+)\s*\{", masked)
    if decl is None:
        return None
    ann_name = decl.group(1)
    meta_anns: list[tuple[str, str]] = []
    i = 0
    while i < decl.start():
        if clean[i] == "@" and re.match(r"@[\w.]+", clean[i:]):
            ann, i = _annotation(clean, i)
            meta_anns.append(ann)
        else:
            i += 1
    names = [n for n, _ in meta_anns]
    is_direct = any(n in ("RestController", "Controller") for n in names)
    parent_anns = [n for n in names if n not in _META_SKIP_ANNS and n not in ("RestController", "Controller")]
    if not is_direct and not parent_anns:
        return None
    base_paths: list[str] = []
    try:
        mm = _mapping(meta_anns)
        if mm:
            base_paths = [p for p in mm[0] if p]
    except ValueError:
        base_paths = []
    # Also capture literal path args passed to parent custom meta-annotations (e.g. `@AdminRestController("/billing")`)
    parent_call_paths: dict[str, list[str]] = {}
    for p_nm, p_txt in meta_anns:
        if p_nm in parent_anns and p_txt.strip():
            attrs_p = _attributes(p_txt)
            raw_pa = attrs_p.get("path", attrs_p.get("value", ""))
            if raw_pa:
                try:
                    p_lits = [p for p in _literal_array(raw_pa) if p]
                    if p_lits:
                        parent_call_paths[p_nm] = p_lits
                except ValueError:
                    pass
    body = clean[decl.end():]
    has_path_alias = bool(re.search(r"@AliasFor\s*\([^)]*RequestMapping", body))
    value_is_bean_name = bool(
        not has_path_alias
        and re.search(r"@AliasFor\s*\([^)]*(?:RestController|Controller|Component)\.class", body)
    )
    return {
        "name": ann_name,
        "isDirect": is_direct,
        "parentAnns": parent_anns,
        "parentCallPaths": parent_call_paths,
        "basePaths": base_paths,
        "hasPathAlias": has_path_alias,
        "valueIsBeanName": value_is_bean_name,
    }


def _extract_java_top_annotations(source: str) -> list[str]:
    clean = _without_comments(source)
    masked = _mask_java_literals(clean)
    decl = re.search(r"(?<!@)\b(?:class|interface)\s+\w+\s*[^{}]*\{", masked)
    if decl is None:
        return []
    out: list[str] = []
    i = 0
    while i < decl.start():
        if clean[i] == "@" and re.match(r"@[\w.]+", clean[i:]):
            (aname, _), i = _annotation(clean, i)
            if aname not in out:
                out.append(aname)
        else:
            i += 1
    return out


_MYBATIS_YAML_PREFIX_RE = re.compile(r"""^\s*table[-_]?[pP]refix\s*:\s*['"]?([A-Za-z0-9_]+)['"]?\s*(?:#.*)?$""")
_MYBATIS_PROP_PREFIX_RE = re.compile(r"""^\s*mybatis[-_]?plus\.[^\n=]*table[-_]?[pP]refix\s*=\s*([A-Za-z0-9_]+)\s*$""", re.M)


_SPRING_CTX_YAML_RE = re.compile(r"""^\s*context[-_]?[pP]ath\s*:\s*['"]?(/[A-Za-z0-9_./-]+)['"]?\s*(?:#.*)?$""")
_SPRING_CTX_PROP_RE = re.compile(r"""^\s*server\.servlet\.context-path\s*=\s*(/[A-Za-z0-9_./-]+)\s*$""", re.M)
_SPRING_JACKSON_WNS_PROP_RE = re.compile(
    r"^\s*spring\.jackson\.generator\.write-numbers-as-strings\s*=\s*(true|false)\s*(?:#.*)?$",
    re.I | re.M,
)
_SPRING_JACKSON_WNS_YAML_RE = re.compile(
    r"""^\s*(?:spring\.jackson\.generator\.)?write[-_]numbers[-_]as[-_]strings\s*:\s*['"]?(true|false)['"]?\s*(?:#.*)?$""",
    re.I,
)


def _extract_spring_jackson_config(repo_file_lists: list[tuple[str, Path, list[Path]]]) -> dict[str, bool]:
    """Extract Spring Boot `spring.jackson.generator.write-numbers-as-strings` per repo/module scope."""
    cfg_map: dict[str, bool] = {}
    base_seen: set[str] = set()
    for repo_prefix, base_dir, flist in repo_file_lists:
        for fp in flist:
            ext = fp.suffix.lower()
            if ext not in (".yml", ".yaml", ".properties"):
                continue
            low_name = fp.name.lower()
            if not low_name.startswith(("application", "bootstrap")):
                continue
            try:
                rel = fp.relative_to(base_dir).as_posix()
            except ValueError:
                rel = fp.name
            if "/test/" in f"/{rel}" or "/tests/" in f"/{rel}" or rel.startswith(_NON_PROD_TOP_DIRS):
                continue
            txt = read_text(fp)
            if "write-numbers-as-strings" not in txt.lower() and "write_numbers_as_strings" not in txt.lower():
                continue
            val_found: bool | None = None
            if ext == ".properties":
                m_p = _SPRING_JACKSON_WNS_PROP_RE.search(txt)
                if m_p:
                    val_found = m_p.group(1).lower() == "true"
            else:
                yaml_stack: list[tuple[int, str]] = []
                for raw_ln in txt.splitlines():
                    st = raw_ln.strip()
                    if not st or st.startswith("#"):
                        continue
                    if st == "---":
                        yaml_stack.clear()
                        continue
                    ind = len(raw_ln) - len(raw_ln.lstrip(" \t"))
                    while yaml_stack and yaml_stack[-1][0] >= ind:
                        yaml_stack.pop()
                    m_dotted = re.match(
                        r"""^spring\.jackson\.generator\.write[-_]numbers[-_]as[-_]strings\s*:\s*['"]?(true|false)['"]?\s*(?:#.*)?$""",
                        st,
                        re.I,
                    )
                    if m_dotted:
                        val_found = m_dotted.group(1).lower() == "true"
                        break
                    m_key = re.match(r"^([A-Za-z0-9_-]+)\s*:", st)
                    if m_key:
                        key_l = m_key.group(1).lower()
                        path_keys = [k for _, k in yaml_stack]
                        if key_l in ("write-numbers-as-strings", "write_numbers_as_strings") and path_keys[-3:] == ["spring", "jackson", "generator"]:
                            m_yv = _SPRING_JACKSON_WNS_YAML_RE.match(raw_ln)
                            if m_yv:
                                val_found = m_yv.group(1).lower() == "true"
                                break
                        yaml_stack.append((ind, key_l))
            if val_found is None:
                continue
            mod_prefix = rel.split("/src/", 1)[0] + "/" if "/src/" in rel else ""
            scope_key = f"{repo_prefix}{mod_prefix}"
            is_base_cfg = low_name in ("application.yml", "application.yaml", "application.properties")
            if is_base_cfg:
                cfg_map[scope_key] = val_found
                base_seen.add(scope_key)
            elif scope_key not in base_seen:
                cfg_map[scope_key] = bool(cfg_map.get(scope_key, False) or val_found)
    return {k: v for k, v in cfg_map.items() if v}


def _extract_spring_context_paths(repo_file_lists: list[tuple[str, Path, list[Path]]]) -> dict[str, str]:
    """Extract Spring Boot `server.servlet.context-path` per repo/module scope (`""`, `"submod/"`, or `"alias:"`)."""
    ctx_map: dict[str, str] = {}
    for repo_prefix, base_dir, flist in repo_file_lists:
        for fp in flist:
            ext = fp.suffix.lower()
            if ext not in (".yml", ".yaml", ".properties"):
                continue
            low_name = fp.name.lower()
            if not low_name.startswith(("application", "bootstrap")):
                continue
            try:
                rel = fp.relative_to(base_dir).as_posix()
            except ValueError:
                rel = fp.name
            if "/test/" in f"/{rel}" or "/tests/" in f"/{rel}" or rel.startswith(_NON_PROD_TOP_DIRS):
                continue
            txt = read_text(fp)
            if "context-path" not in txt.lower() and "contextpath" not in txt.lower():
                continue
            found_ctx = ""
            if ext == ".properties":
                m_p = _SPRING_CTX_PROP_RE.search(txt)
                if m_p:
                    found_ctx = m_p.group(1).strip().rstrip("/")
            else:
                srv_indent: int | None = None
                for raw_ln in txt.splitlines():
                    st = raw_ln.strip()
                    if not st or st.startswith("#"):
                        continue
                    if st == "---":
                        srv_indent = None
                        continue
                    ind = len(raw_ln) - len(raw_ln.lstrip(" \t"))
                    if srv_indent is not None and ind <= srv_indent:
                        srv_indent = None
                    if re.match(r"^server\s*:", st, re.I):
                        srv_indent = ind
                        continue
                    if srv_indent is not None:
                        m_y = _SPRING_CTX_YAML_RE.match(raw_ln)
                        if m_y:
                            found_ctx = m_y.group(1).strip().rstrip("/")
                            break
            if not found_ctx or found_ctx == "/":
                continue
            mod_prefix = rel.split("/src/", 1)[0] + "/" if "/src/" in rel else ""
            scope_key = f"{repo_prefix}{mod_prefix}"
            # Prefer base `application.yml` over profile-specific `application-dev.yml`
            is_base_cfg = low_name in ("application.yml", "application.yaml", "application.properties")
            if scope_key not in ctx_map or is_base_cfg:
                ctx_map[scope_key] = found_ctx
    return ctx_map


def _spring_context_path_for_file(rel: str, ctx_map: dict[str, str]) -> str:
    if not ctx_map:
        return ""
    best_k = ""
    best_v = ""
    is_sib = ":" in rel and not Path(rel).drive
    sib_pfx = rel.split(":", 1)[0] + ":" if is_sib else ""
    for sk, sv in ctx_map.items():
        if is_sib:
            if sk.startswith(sib_pfx) and rel.startswith(sk) and len(sk) >= len(best_k):
                best_k, best_v = sk, sv
        else:
            if ":" not in sk and (sk == "" or rel.startswith(sk)) and len(sk) >= len(best_k):
                best_k, best_v = sk, sv
    return best_v


def _extract_mybatis_table_prefixes(file_lists: list[tuple[Path, list[Path]]]) -> list[str]:
    """Scan Spring `application*.yml`/`yaml`/`properties` and `bootstrap*` configs for MyBatis-Plus global `table-prefix` (scoped under `mybatis` YAML blocks)."""
    prefixes: list[str] = []
    for base_dir, flist in file_lists:
        for fp in flist:
            ext = fp.suffix.lower()
            if ext not in (".yml", ".yaml", ".properties"):
                continue
            low_name = fp.name.lower()
            if not (low_name.startswith(("application", "bootstrap")) or "mybatis" in low_name):
                continue
            try:
                rel = fp.relative_to(base_dir).as_posix()
            except ValueError:
                rel = fp.name
            if "/test/" in f"/{rel}" or "/tests/" in f"/{rel}" or rel.startswith(_NON_PROD_TOP_DIRS):
                continue
            txt = read_text(fp)
            if "mybatis" not in txt.lower():
                continue
            if ext == ".properties":
                for m in _MYBATIS_PROP_PREFIX_RE.finditer(txt):
                    pfx = m.group(1).strip().lower()
                    if pfx and pfx not in prefixes:
                        prefixes.append(pfx)
            else:
                mb_indent: int | None = None
                for raw_ln in txt.splitlines():
                    stripped = raw_ln.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    if stripped == "---":
                        mb_indent = None
                        continue
                    indent = len(raw_ln) - len(raw_ln.lstrip(" \t"))
                    if mb_indent is not None and indent <= mb_indent:
                        mb_indent = None
                    if re.match(r"^mybatis[-_]?plus\s*:", stripped, re.I) or re.match(r"^mybatis\s*:", stripped, re.I):
                        mb_indent = indent
                        continue
                    if mb_indent is not None:
                        m_y = _MYBATIS_YAML_PREFIX_RE.match(raw_ln)
                        if m_y:
                            pfx = m_y.group(1).strip().lower()
                            if pfx and pfx not in prefixes:
                                prefixes.append(pfx)
    return prefixes


_RAW_RESULT_WRAPPER_NAMES = {
    "Result", "R", "AjaxResult", "CommonResult", "ApiResult",
    "RestResponse", "Response", "ResponseEntity", "TableDataInfo", "Object", "Map",
}
_RAW_RESULT_SKIP_TYPES = {
    "StringBuilder", "StringBuffer", "HttpStatus", "HttpHeaders",
    "HashMap", "LinkedHashMap", "ArrayList", "LinkedList", "HashSet",
}
_RAW_RESULT_RETURN_RE = re.compile(
    r"\breturn\s+(?:"
    r"(?:[A-Z]\w*(?:\s*\.\s*[a-zA-Z_]\w*\s*\([^()]{0,120}\))*\s*\.\s*)?(?:success|ok|data|of|body|getDataTable)\s*(?=\()"
    r"|new\s+(?:ResponseEntity|AjaxResult|Result|R|CommonResult|ApiResult)\s*(?:<[^>]*>)?\s*(?=\()"
    r")"
)
_RAW_RESULT_NEW_RE = re.compile(r"\bnew\s+([A-Z][A-Za-z0-9_]*(?:\s*<[^>]*>)?)\s*\(")
_RAW_RESULT_CAST_RE = re.compile(r"\(\s*([A-Z][A-Za-z0-9_]*(?:\s*<[^>]*>)?)\s*\)")
_RAW_RESULT_BUILDER_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\s*\.\s*(?:builder|from|of|valueOf)\s*\(")
_RAW_RESULT_CLASS_ARG_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\s*\.\s*class\b")
_RAW_RESULT_CALL_EXPR_RE = re.compile(r"^(?:this\s*\.\s*)?([a-z_][A-Za-z0-9_]*)\s*\(")
_RAW_RESULT_COLLAB_CALL_RE = re.compile(r"\b([a-z_][A-Za-z0-9_]*)\s*\.\s*([a-zA-Z_]\w*)\s*\(")
_RAW_RESULT_IDENT_RE = re.compile(r"^[a-z_][A-Za-z0-9_]*$")
_RAW_RESULT_DECL_RE = re.compile(
    r"^(?:final\s+)?([A-Za-z_][\w.<>, ?\[\]]*?)\s+([a-z_][A-Za-z0-9_]*)\s*(?:=\s*([\s\S]+))?$"
)
_RAW_RESULT_ASSIGN_RE = re.compile(r"^([a-z_][A-Za-z0-9_]*)\s*=\s*([\s\S]+)$")


def _split_bounded_statements(body: str, max_stmts: int = 80) -> list[str]:
    stmts: list[str] = []
    cur: list[str] = []
    d_p = 0
    in_q = ""
    i, n = 0, len(body)
    while i < n and len(stmts) < max_stmts:
        ch = body[i]
        if in_q:
            cur.append(ch)
            if ch == "\\" and i + 1 < n:
                cur.append(body[i + 1])
                i += 2
                continue
            if ch == in_q:
                in_q = ""
            i += 1
            continue
        if ch == '"' and body.startswith('"""', i):
            end_tb = body.find('"""', i + 3)
            if end_tb == -1:
                cur.append(body[i:])
                break
            cur.append(body[i : end_tb + 3])
            i = end_tb + 3
            continue
        if ch in ('"', "'"):
            in_q = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "(":
            d_p += 1
        elif ch == ")":
            d_p = max(0, d_p - 1)
        elif ch in (";", "{", "}") and d_p == 0:
            s = "".join(cur).strip()
            if s:
                stmts.append(s)
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur and len(stmts) < max_stmts:
        s = "".join(cur).strip()
        if s:
            stmts.append(s)
    return stmts


def _filter_dto_cands(raw_types: list[str]) -> list[str]:
    return [t for t in raw_types if t and t not in _RAW_RESULT_SKIP_TYPES]


def _collect_bounded_local_def_use(
    method_body: str,
    params_inner: str,
    helper_ret_types: dict[str, list[str]] | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]], dict[str, list[tuple[str, str]]]]:
    """Bounded single-method local-variable def-use map (`var_types`, `var_aliases`, `var_calls`)."""
    var_types: dict[str, list[str]] = {}
    var_aliases: dict[str, list[str]] = collections.defaultdict(list)
    var_calls: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)

    def _add_vt(vn: str, dts: list[str]) -> None:
        clean_dts = _filter_dto_cands(dts)
        if not clean_dts:
            return
        cur = var_types.setdefault(vn, [])
        for dt in clean_dts:
            if dt not in cur:
                cur.append(dt)

    if params_inner:
        try:
            p_args = _split_args(params_inner)
        except ValueError:
            p_args = []
        for p_arg in p_args[:20]:
            no_ann = re.sub(r"@[\w.]+\s*(?:\([^)]*\))?", " ", p_arg).strip()
            no_ann = re.sub(r"\b(?:final|val|var)\b", " ", no_ann).strip()
            if " " in no_ann:
                pt, pv = [x.strip() for x in no_ann.rsplit(None, 1)]
                if _RAW_RESULT_IDENT_RE.match(pv):
                    _add_vt(pv, unwrap_dto_type_names(pt))

    bounded_body = "\n".join(method_body.splitlines()[:120])[:8000]
    for stmt in _split_bounded_statements(bounded_body, max_stmts=80):
        st = stmt.strip()
        if not st or st.startswith(("return ", "if ", "if(", "for ", "for(", "while ", "while(", "switch ", "throw ", "try", "catch")):
            continue
        # Strip leading annotations / block prefixes like `else `
        st = re.sub(r"^(?:else\s+|@[\w.]+\s*(?:\([^)]*\))?\s*)+", "", st).strip()
        if not st:
            continue
        rhs = ""
        vname = ""
        dm = _RAW_RESULT_DECL_RE.match(st)
        if dm and dm.group(1) not in ("return", "throw", "new", "else", "case"):
            lhs_t, vname, rhs = dm.group(1).strip(), dm.group(2).strip(), (dm.group(3) or "").strip()
            if lhs_t != "var":
                _add_vt(vname, unwrap_dto_type_names(lhs_t))
        else:
            am = _RAW_RESULT_ASSIGN_RE.match(st)
            if am:
                vname, rhs = am.group(1).strip(), am.group(2).strip()
        if not vname or not rhs or len(var_types) + len(var_aliases) > 40:
            continue
        if _RAW_RESULT_IDENT_RE.match(rhs) and rhs not in ("null", "true", "false", "this", "super"):
            if rhs not in var_aliases[vname]:
                var_aliases[vname].append(rhs)
            continue
        nm = _RAW_RESULT_NEW_RE.search(rhs)
        if nm:
            _add_vt(vname, unwrap_dto_type_names(nm.group(1)))
        cm = _RAW_RESULT_CAST_RE.match(rhs)
        if cm:
            _add_vt(vname, unwrap_dto_type_names(cm.group(1)))
        bm = _RAW_RESULT_BUILDER_RE.search(rhs)
        if bm:
            _add_vt(vname, unwrap_dto_type_names(bm.group(1)))
        clm = _RAW_RESULT_CLASS_ARG_RE.search(rhs)
        if clm:
            _add_vt(vname, unwrap_dto_type_names(clm.group(1)))
        if helper_ret_types:
            hm = _RAW_RESULT_CALL_EXPR_RE.match(rhs)
            if hm and hm.group(1) in helper_ret_types:
                _add_vt(vname, helper_ret_types[hm.group(1)])
        ccm = _RAW_RESULT_COLLAB_CALL_RE.search(rhs)
        if ccm and ccm.group(1) not in ("Result", "R", "AjaxResult", "CommonResult", "ApiResult", "ResponseEntity", "BeanUtil", "JSON", "Collections", "Objects"):
            var_calls[vname].append((ccm.group(1), ccm.group(2)))
    return var_types, var_aliases, var_calls


def _resolve_var_dto_types(
    ident: str,
    var_types: dict[str, list[str]],
    var_aliases: dict[str, list[str]],
) -> list[str]:
    out: list[str] = []
    q: collections.deque[tuple[str, int]] = collections.deque([(ident, 0)])
    visited: set[str] = {ident}
    while q and len(visited) <= 20:
        cur, depth = q.popleft()
        for dt in var_types.get(cur, ()):
            if dt not in out:
                out.append(dt)
        if depth >= 4:
            continue
        for nxt in var_aliases.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                q.append((nxt, depth + 1))
    return out


def _infer_raw_result_dto_types(
    method_body: str,
    params_inner: str,
    helper_ret_types: dict[str, list[str]] | None = None,
) -> list[str]:
    """Bounded local-variable def-use fold for `Result<?>` / raw `Result` / `AjaxResult` / `ResponseEntity` Spring handlers."""
    if not method_body:
        return []
    bounded_body = "\n".join(method_body.splitlines()[:120])[:8000]
    var_types, var_aliases, _ = _collect_bounded_local_def_use(bounded_body, params_inner, helper_ret_types=helper_ret_types)
    out: list[str] = []
    for m in _RAW_RESULT_RETURN_RE.finditer(bounded_body):
        open_idx = m.end()
        if open_idx >= len(bounded_body) or bounded_body[open_idx] != "(":
            continue
        try:
            close_idx = _balanced_end(bounded_body, open_idx)
            raw_args = bounded_body[open_idx + 1 : close_idx - 1].strip()
            if not raw_args:
                continue
            arg_parts = _split_args(raw_args)
        except ValueError:
            continue
        for arg in arg_parts:
            a = arg.strip()
            if not a or a.startswith(('"', "'")) or a in ("null", "true", "false"):
                continue
            cands: list[str] = []
            nm = _RAW_RESULT_NEW_RE.search(a)
            if nm:
                cands.extend(_filter_dto_cands(unwrap_dto_type_names(nm.group(1))))
            if not cands:
                cm = _RAW_RESULT_CAST_RE.search(a)
                if cm:
                    cands.extend(_filter_dto_cands(unwrap_dto_type_names(cm.group(1))))
            if not cands:
                bm = _RAW_RESULT_BUILDER_RE.search(a)
                if bm:
                    cands.extend(_filter_dto_cands(unwrap_dto_type_names(bm.group(1))))
            if not cands:
                clm = _RAW_RESULT_CLASS_ARG_RE.search(a)
                if clm:
                    cands.extend(_filter_dto_cands(unwrap_dto_type_names(clm.group(1))))
            if not cands and helper_ret_types:
                hm = _RAW_RESULT_CALL_EXPR_RE.match(a)
                if hm and hm.group(1) in helper_ret_types:
                    cands.extend(_filter_dto_cands(helper_ret_types[hm.group(1)]))
            if not cands and _RAW_RESULT_IDENT_RE.match(a):
                cands.extend(_resolve_var_dto_types(a, var_types, var_aliases))
            for dt in cands:
                if dt not in out:
                    out.append(dt)
    return out[:4]


def _infer_raw_result_call_targets(method_body: str, params_inner: str) -> list[list[str]]:
    """Extract bounded `[collabVar, methodName]` targets returned via `Result.success(svc.getDetail(...))` or local var."""
    if not method_body:
        return []
    bounded_body = "\n".join(method_body.splitlines()[:120])[:8000]
    _, var_aliases, var_calls = _collect_bounded_local_def_use(bounded_body, params_inner)
    targets: list[list[str]] = []
    seen_t: set[tuple[str, str]] = set()
    for m in _RAW_RESULT_RETURN_RE.finditer(bounded_body):
        open_idx = m.end()
        if open_idx >= len(bounded_body) or bounded_body[open_idx] != "(":
            continue
        try:
            close_idx = _balanced_end(bounded_body, open_idx)
            raw_args = bounded_body[open_idx + 1 : close_idx - 1].strip()
            arg_parts = _split_args(raw_args) if raw_args else []
        except ValueError:
            continue
        for arg in arg_parts:
            a = arg.strip()
            if not a or a.startswith(('"', "'")) or a in ("null", "true", "false"):
                continue
            ccm = _RAW_RESULT_COLLAB_CALL_RE.search(a)
            if ccm:
                pair = (ccm.group(1), ccm.group(2))
                if pair not in seen_t:
                    seen_t.add(pair)
                    targets.append([pair[0], pair[1]])
                continue
            if _RAW_RESULT_IDENT_RE.match(a):
                q: collections.deque[tuple[str, int]] = collections.deque([(a, 0)])
                vis = {a}
                while q:
                    cur, dp = q.popleft()
                    for pair in var_calls.get(cur, ()):
                        if pair not in seen_t:
                            seen_t.add(pair)
                            targets.append([pair[0], pair[1]])
                    if dp < 4:
                        for nxt in var_aliases.get(cur, ()):
                            if nxt not in vis:
                                vis.add(nxt)
                                q.append((nxt, dp + 1))
    return targets[:4]


_SKIP_ENDPOINT_GUARD_ANNOTS = frozenset({
    "GetMapping", "PostMapping", "PutMapping", "DeleteMapping", "PatchMapping", "RequestMapping",
    "Operation", "ApiOperation", "Parameter", "Parameters", "Tag", "Api",
    "PreAuthorize", "PostAuthorize", "Secured", "RolesAllowed", "SaCheckPermission", "SaCheckRole",
    "ResponseBody", "ResponseStatus", "Override", "Deprecated", "SuppressWarnings",
    "Valid", "Validated", "Transactional", "Async", "Scheduled", "EventListener",
    "TransactionalEventListener", "Cacheable", "CacheEvict", "CachePut",
    "Log", "OperateLog", "ApiLog", "DataPermission",
})


_PREAUTH_EXEMPT_RE = re.compile(r"\b(?:permitAll|isAnonymous)\s*\(\s*\)")
_SECURITY_DEV_PROFILES = frozenset({"dev", "test", "local"})
_SECURITY_MATCHER_CALL_RE = re.compile(r"\.\s*(requestMatchers|antMatchers|mvcMatchers)\s*\(")
_SECURITY_PERMIT_TAIL_RE = re.compile(r"^\s*\.\s*(?:permitAll|anonymous)\s*\(\s*\)")
_SECURITY_HTTP_METHOD_RE = re.compile(r"^(?:HttpMethod|RequestMethod)\s*\.\s*(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)$")


def _is_dev_test_local_profile(raw_args: str) -> bool:
    if not raw_args.strip():
        return False
    for lit_m in _STRING.finditer(raw_args):
        raw_s = lit_m.group()
        try:
            val = raw_s[3:-3] if raw_s.startswith('"""') and raw_s.endswith('"""') else json.loads(raw_s)
        except (ValueError, TypeError):
            val = raw_s.strip('"\'')
        if str(val).strip().lower() in _SECURITY_DEV_PROFILES:
            return True
    return False


def _is_broad_security_wildcard(pattern: str) -> bool:
    p = pattern.strip().lower().rstrip("/") or "/"
    if p in ("/", "/*", "/**", "/**/*", "/api", "/api/*", "/api/**", "/api/**/*"):
        return True
    return bool(re.fullmatch(r"/(?:\*+|api/\*+)", p))


def _extract_spring_security_permit_all_rules(source: str, rel: str) -> list[dict[str, str]]:
    """Extract static literal `.requestMatchers/.antMatchers/.mvcMatchers(...).permitAll()` rules from security `@Configuration` classes."""
    if (
        ("@Configuration" not in source and "@EnableWebSecurity" not in source)
        or ("permitAll" not in source and "anonymous" not in source)
        or ("requestMatchers" not in source and "antMatchers" not in source and "mvcMatchers" not in source)
    ):
        return []
    try:
        clean = _without_comments(source)
        masked = _mask_java_literals(clean)
    except Exception:
        return []
    decl = re.search(r"(?<!@)\bclass\s+\w+\s*[^{}]*\{", masked)
    if decl is None:
        return []
    class_ann: list[tuple[str, str]] = []
    i = 0
    while i < decl.start():
        if clean[i] == "@" and re.match(r"@[\w.]+", clean[i:]):
            try:
                ann, i = _annotation(clean, i)
            except ValueError:
                break
            class_ann.append(ann)
        else:
            i += 1
    cls_ann_names = {n for n, _ in class_ann}
    if not (cls_ann_names & {"Configuration", "EnableWebSecurity"}):
        return []
    for n, a_txt in class_ann:
        if n == "Profile" and _is_dev_test_local_profile(a_txt):
            return []

    rules: list[dict[str, str]] = []
    seen_rules: set[tuple[str, str]] = set()
    i = decl.end()
    while i < len(clean):
        while i < len(clean) and clean[i].isspace():
            i += 1
        if i >= len(clean) or clean[i] == "}":
            break
        m_anns: list[tuple[str, str]] = []
        while i < len(clean) and clean[i] == "@":
            try:
                ann, i = _annotation(clean, i)
            except ValueError:
                break
            m_anns.append(ann)
            while i < len(clean) and clean[i].isspace():
                i += 1
        while i < len(clean) and clean[i] not in "{;}":
            if clean[i] in "([":
                try:
                    i = _balanced_end(clean, i)
                except ValueError:
                    return rules
            elif clean[i] == '"':
                sm = _STRING.match(clean, i)
                if not sm:
                    return rules
                i = sm.end()
            elif clean[i] == "'":
                cm = _CHAR_LIT.match(clean, i)
                if not cm:
                    return rules
                i = cm.end()
            else:
                i += 1
        if i >= len(clean) or clean[i] == "}":
            break
        if clean[i] == "{":
            try:
                m_end = _balanced_end(clean, i)
            except ValueError:
                return rules
            skip_member = any(n == "Profile" and _is_dev_test_local_profile(a_txt) for n, a_txt in m_anns)
            if not skip_member:
                body = clean[i + 1 : m_end - 1]
                masked_body = _mask_java_literals(body)
                for mm in _SECURITY_MATCHER_CALL_RE.finditer(masked_body):
                    open_idx = mm.end() - 1
                    try:
                        close_idx = _balanced_end(body, open_idx)
                    except ValueError:
                        continue
                    if not _SECURITY_PERMIT_TAIL_RE.match(body[close_idx : close_idx + 80]):
                        continue
                    args_str = body[open_idx + 1 : close_idx - 1].strip()
                    if not args_str:
                        continue
                    try:
                        raw_args = _split_args(args_str)
                    except ValueError:
                        continue
                    if not raw_args:
                        continue
                    verb = "ANY"
                    pat_args = raw_args
                    hm_m = _SECURITY_HTTP_METHOD_RE.fullmatch(raw_args[0].strip())
                    if hm_m:
                        verb = hm_m.group(1)
                        pat_args = raw_args[1:]
                    for pa in pat_args:
                        try:
                            lit = _literal(pa).strip()
                        except ValueError:
                            continue
                        if not lit:
                            continue
                        pat = "/" + lit.lstrip("/") if lit != "/" else "/"
                        if _is_broad_security_wildcard(pat):
                            continue
                        rk = (verb, pat)
                        if rk not in seen_rules:
                            seen_rules.add(rk)
                            rules.append({"method": verb, "pattern": pat, "file": rel})
            i = m_end
        else:
            i += 1
    return rules


def _ant_path_matches(pattern: str, ep_path: str) -> bool:
    """Match Spring AntPathMatcher static literal pattern against an endpoint path."""
    p_norm = "/" + pattern.strip("/") if pattern.strip("/") else "/"
    e_norm = "/" + ep_path.strip("/") if ep_path.strip("/") else "/"
    if p_norm == e_norm:
        return True
    p_segs = [s for s in p_norm.split("/") if s]
    e_segs = [s for s in e_norm.split("/") if s]

    def _seg_re(seg: str) -> str:
        if seg.startswith("{") and seg.endswith("}"):
            return r"[^/]+"
        parts: list[str] = []
        idx = 0
        while idx < len(seg):
            if seg[idx] == "*":
                parts.append(r"[^/]*")
            elif seg[idx] == "?":
                parts.append(r"[^/]")
            else:
                parts.append(re.escape(seg[idx]))
            idx += 1
        return "".join(parts)

    re_parts: list[str] = ["^"]
    idx = 0
    while idx < len(p_segs):
        seg = p_segs[idx]
        if seg == "**":
            if idx == len(p_segs) - 1:
                re_parts.append(r"(?:/.*)?")
            else:
                re_parts.append(r"(?:/.*)?")
        else:
            re_parts.append("/" + _seg_re(seg))
        idx += 1
    if not p_segs:
        re_parts.append("/")
    re_parts.append("$")
    return bool(re.fullmatch("".join(re_parts), e_norm))


def _extract_endpoint_guard_annots(anns: list[tuple[str, str]]) -> list[dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for raw_name, raw_args in anns:
        simple = raw_name.rsplit(".", 1)[-1]
        if not simple or simple in _SKIP_ENDPOINT_GUARD_ANNOTS:
            continue
        parsed_args: dict[str, str] = {}
        if raw_args.strip():
            try:
                parsed_args = {k: v.strip() for k, v in _attributes(raw_args).items()}
            except ValueError:
                parsed_args = {}
        by_name[simple] = {"name": simple, "args": parsed_args}
    return list(by_name.values())


def parse_spring_controller(
    source: str,
    rel: str,
    custom_ctrl_anns: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Endpoints of a @RestController/@Controller (or custom composed controller meta-annotation) class."""
    source = _without_comments(source)
    masked = _mask_java_literals(source)
    decl = re.search(r"(?<!@)\b(?:class|interface)\s+(\w+)\s*[^{}]*\{", masked)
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
    is_std_ctrl = any(n in ("RestController", "Controller") for n, _ in class_ann)
    matched_custom = [
        (n, t, custom_ctrl_anns[n])
        for n, t in class_ann
        if custom_ctrl_anns and n in custom_ctrl_anns
    ]
    if not is_std_ctrl and not matched_custom:
        return []
    explicit_map = _mapping(class_ann)
    if explicit_map is not None:
        class_paths, class_methods = explicit_map
    elif matched_custom:
        class_paths, class_methods = [""], []
        for _, c_args_txt, c_meta in matched_custom:
            meta_bases = [p for p in (c_meta.get("basePaths") or ()) if p]
            arg_paths: list[str] = []
            if c_args_txt.strip() and not c_meta.get("valueIsBeanName"):
                attrs_c = _attributes(c_args_txt)
                raw_p_attr = attrs_c.get("path", attrs_c.get("value", ""))
                if raw_p_attr:
                    try:
                        arg_paths = [p for p in _literal_array(raw_p_attr) if p]
                    except ValueError:
                        arg_paths = []
            if arg_paths:
                if meta_bases and not c_meta.get("hasPathAlias"):
                    combined: list[str] = []
                    for bp in meta_bases:
                        bp_s = bp.rstrip("/")
                        for ap in arg_paths:
                            if ap == bp_s or ap.startswith(bp_s + "/"):
                                combined.append(ap)
                            else:
                                combined.append(bp_s + "/" + ap.lstrip("/"))
                    class_paths = combined or arg_paths
                else:
                    class_paths = arg_paths
                break
            elif meta_bases:
                class_paths = meta_bases
                break
    else:
        class_paths, class_methods = [""], []
    class_helper_ret_types: dict[str, list[str]] = {}
    for hm in re.finditer(
        r"(?:^|\n)\s*(?:(?:public|protected|private|static|final)\s+)*([A-Za-z_][\w.<>, ?\[\]]+?)\s+([a-z_][A-Za-z0-9_]*)\s*\(",
        masked[decl.end():],
    ):
        r_dts = _filter_dto_cands(unwrap_dto_type_names(hm.group(1)))
        if r_dts:
            class_helper_ret_types[hm.group(2)] = r_dts[:4]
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
                sm = _STRING.match(source, i)
                if not sm:
                    raise ValueError("Unterminated string literal")
                i = sm.end()
            elif source[i] == "'":
                cm = _CHAR_LIT.match(source, i)
                if not cm:
                    raise ValueError("Unterminated char literal")
                i = cm.end()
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
            params_inner = source[p_open + 1 : max(p_open + 1, p_close - 1)].strip()
            resp_types = unwrap_dto_type_names(ret_expr)
            inferred_resp_types: list[str] = []
            raw_call_targets: list[list[str]] = []
            raw_resp_wrapper = False
            if not resp_types and i < len(source) and source[i] == "{":
                ret_upper = set(re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", ret_expr))
                if ret_upper & _RAW_RESULT_WRAPPER_NAMES:
                    try:
                        m_end = _balanced_end(source, i)
                        m_body = source[i + 1 : max(i + 1, m_end - 1)]
                        inferred_resp_types = _infer_raw_result_dto_types(
                            m_body, params_inner, helper_ret_types=class_helper_ret_types
                        )
                        if not inferred_resp_types:
                            raw_call_targets = _infer_raw_result_call_targets(m_body, params_inner)
                    except ValueError:
                        inferred_resp_types = []
                    if not inferred_resp_types:
                        raw_resp_wrapper = True
            req_types: list[str] = []
            body_types: list[str] = []
            query_params: list[str] = []
            _spring_scalar_types = {
                "String", "Integer", "Long", "Short", "Byte", "Boolean", "Double", "Float",
                "BigDecimal", "BigInteger", "int", "long", "short", "byte", "boolean",
                "double", "float", "LocalDate", "LocalDateTime", "LocalTime", "Date",
            }
            if params_inner:
                try:
                    param_args = _split_args(params_inner)
                except ValueError:
                    param_args = []
                for p_arg in param_args:
                    is_body = "@RequestBody" in p_arg
                    is_req_param = "@RequestParam" in p_arg
                    is_other_bind = any(a in p_arg for a in ("@PathVariable", "@RequestHeader", "@CookieValue"))
                    no_ann = re.sub(r"@[\w.]+\s*(?:\([^)]*\))?", " ", p_arg).strip()
                    no_ann = re.sub(r"\b(?:final|val|var)\b", " ", no_ann).strip()
                    if not no_ann:
                        continue
                    if ":" in no_ann:
                        pvar_s, ptype_s = [x.strip() for x in no_ann.split(":", 1)]
                    elif " " in no_ann:
                        ptype_s, pvar_s = [x.strip() for x in no_ann.rsplit(None, 1)]
                    else:
                        ptype_s, pvar_s = "", ""
                    for dt in unwrap_dto_type_names(ptype_s):
                        if dt not in req_types:
                            req_types.append(dt)
                        if is_body and dt not in body_types:
                            body_types.append(dt)
                    if is_req_param:
                        rp_m = re.search(r'@RequestParam\s*\(([^)]*)\)', p_arg)
                        explicit_qp = ""
                        if rp_m:
                            attrs_rp = _attributes(rp_m.group(1))
                            raw_qp = attrs_rp.get("name") or attrs_rp.get("value") or ""
                            if raw_qp:
                                explicit_qp = _literal(raw_qp)
                        qp_name = explicit_qp or pvar_s
                        if qp_name and qp_name not in query_params:
                            query_params.append(qp_name)
                    elif not is_body and not is_other_bind and pvar_s:
                        base_pt = ptype_s.split("<", 1)[0].split("[", 1)[0].rsplit(".", 1)[-1].rstrip("?").strip()
                        if base_pt in _spring_scalar_types and pvar_s not in query_params:
                            query_params.append(pvar_s)
            paths, methods = mm
            method_preauth = [a_args for a_nm, a_args in anns if a_nm.rsplit(".", 1)[-1] == "PreAuthorize"]
            eff_preauth = method_preauth if method_preauth else [
                a_args for a_nm, a_args in class_ann if a_nm.rsplit(".", 1)[-1] == "PreAuthorize"
            ]
            ep_auth_exempt = any(_PREAUTH_EXEMPT_RE.search(pa) for pa in eff_preauth if pa)
            ep_guards = _extract_endpoint_guard_annots(class_ann + anns)
            for prefix, suffix, verb in itertools.product(class_paths, paths, methods or class_methods or ["ANY"]):
                route = "/" + "/".join(p.strip("/") for p in (prefix, suffix) if p.strip("/"))
                ep_item: dict[str, Any] = {
                    "method": verb, "path": route, "controller": decl.group(1),
                    "handler": name.group(1), "file": rel, "parser": "spring",
                }
                if resp_types:
                    ep_item["responseTypes"] = resp_types
                elif inferred_resp_types:
                    ep_item["inferredResponseTypes"] = inferred_resp_types
                elif raw_resp_wrapper:
                    ep_item["rawResponseWrapper"] = True
                    if raw_call_targets:
                        ep_item["rawReturnCallTargets"] = raw_call_targets
                if req_types:
                    ep_item["requestTypes"] = req_types
                if body_types:
                    ep_item["bodyTypes"] = body_types
                if query_params:
                    ep_item["queryParams"] = query_params
                if ep_guards:
                    ep_item["guardAnnotations"] = ep_guards
                if ep_auth_exempt:
                    ep_item["authExempt"] = True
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
_NEST_AUTH_EXEMPT_RE = re.compile(r"@(Public|SkipAuth|AllowAnonymous|IgnoreAuth)\s*(?:\([^)]*\))?")
_GO_ROUTE_RE = re.compile(
    r'(?:\.\s*(GET|POST|PUT|DELETE|PATCH|Get|Post|Put|Delete|Patch)\(\s*"([^"]+)"'
    r'|HandleFunc\(\s*"(GET|POST|PUT|DELETE|PATCH)\s+([^"]+)")'
)
_PRISMA_MODEL_RE = re.compile(r"\bmodel\s+([A-Za-z_]\w*)\s*\{([^}]*)\}", re.S)
_PRISMA_MAP_RE = re.compile(r'@@map\(\s*"([A-Za-z0-9_]+)"\s*\)')
_PRISMA_FIELD_RE = re.compile(r'^\s*([a-zA-Z_]\w*)\s+[A-Za-z_]\w*(?:\?|\[\])?(?:[^\n]*?@map\("([A-Za-z0-9_]+)"\))?', re.M)
_FE_API_CALL_RE = re.compile(
    r"""(?:request|http|axios|api|client|fetch|uni|wx|my|tt|Taro)\s*(?:\.\s*(get|post|put|delete|patch|download|upload|uploadFile|downloadFile|request))?\s*\(\s*(?:<[^>]+>\s*\(\s*)?(?:\{[^}]*?url\s*:\s*)?[`"'](/[A-Za-z0-9_${}\-./]+)[`"']""",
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
_SQL_TABLE_REF_RE = re.compile(
    r"""\b(?:FROM|JOIN|INTO|UPDATE(?:\s+IGNORE)?)\s+(?:[`"\[]?[A-Za-z_]\w*[`"\]]?\s*\.\s*)?[`"\[]?([A-Za-z_][A-Za-z0-9_]*)[`"\]]?""",
    re.I,
)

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


_NODE_SERVER_ROUTER_RE = re.compile(
    r"""(?:require\s*\(\s*['"]|from\s+['"])(?:koa|@koa/router|koa-router|express|fastify|hono|@hapi/hapi|restify|polka|micro)(?:/[^'"]*)?['"]"""
    r"""|\bexpress\s*\.\s*Router\s*\("""
)
_FE_ROUTER_FRAMEWORK_RE = re.compile(
    r"""(?:from\s+['"]|require\s*\(\s*['"])(?:vue-router|react-router(?:-dom)?|@tanstack/react-router|@angular/router|solid-app-router|wouter|vue|react)['"]"""
    r"""|\bcreateRouter\s*\(|\bcreateWeb(?:Hash|History)History\s*\(|\bcreateBrowserRouter\s*\(|\buseRoutes\s*\("""
)
_NODE_SERVER_PKGS = frozenset({
    "koa", "@koa/router", "koa-router", "express", "fastify", "hono",
    "@hapi/hapi", "restify", "polka", "micro", "@nestjs/core", "@nestjs/common",
    "egg", "@midwayjs/core",
})
_FE_UI_PKGS = frozenset({
    "vue", "react", "react-dom", "preact", "solid-js", "svelte", "next", "nuxt",
    "@nuxt/kit", "vue-router", "react-router", "react-router-dom",
    "@tanstack/react-router", "@angular/core", "@dcloudio/uni-app", "@tarojs/taro",
})


def _is_pure_node_server_file(fp: Path, repo_root: Path, pkg_cache: dict[Path, bool]) -> bool:
    """Return True when the nearest package.json up to repo_root declares Node server frameworks without frontend UI frameworks."""
    try:
        root_res = repo_root.resolve()
        cur = fp.parent.resolve()
    except OSError:
        return False
    while True:
        pkg = cur / "package.json"
        if pkg.is_file():
            cached = pkg_cache.get(cur)
            if cached is not None:
                return cached
            is_srv = False
            try:
                raw = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, dict):
                    deps: set[str] = set()
                    for k in ("dependencies", "devDependencies", "peerDependencies"):
                        sec = raw.get(k)
                        if isinstance(sec, dict):
                            deps.update(str(dk).lower() for dk in sec)
                    is_srv = bool(deps & _NODE_SERVER_PKGS) and not bool(deps & _FE_UI_PKGS)
            except (OSError, json.JSONDecodeError, TypeError):
                is_srv = False
            pkg_cache[cur] = is_srv
            return is_srv
        if cur == root_res or cur.parent == cur:
            return False
        cur = cur.parent


def parse_declarative_fe_routes(
    txt: str,
    rel: str,
    known_files: set[str],
) -> list[dict[str, str]]:
    clean = strip_comments_preserve_strings(txt)
    if _NODE_SERVER_ROUTER_RE.search(clean) and not _FE_ROUTER_FRAMEWORK_RE.search(clean):
        return []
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


_JSONC_STRING_OR_TRAIL_COMMA_RE = re.compile(r'"(?:\\.|[^"\\])*"|(,)(?=\s*[}\]])')


def _parse_jsonc(txt: str) -> Any:
    """Parse JSONC (with `//`, `/* */` comments, uni-app `#ifdef` comments, and trailing commas) using stdlib json."""
    no_comments = strip_comments_preserve_strings(txt)
    cleaned = _JSONC_STRING_OR_TRAIL_COMMA_RE.sub(
        lambda m: "" if m.group(1) else m.group(0),
        no_comments,
    )
    return json.loads(cleaned)


def parse_uniapp_pages_json(txt: str, rel: str, known_files: set[str]) -> list[dict[str, Any]]:
    """Parse uni-app `pages.json` (`pages`, `subPackages`/`subpackages`, `tabBar`, `preloadRule`) into FE route entries."""
    try:
        data = _parse_jsonc(txt)
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []

    is_src_cfg = rel.replace("\\", "/").startswith("src/")

    def _resolve_view(raw_page_path: str) -> str:
        clean_p = raw_page_path.strip().strip("/")
        if not clean_p:
            return ""
        bases = [f"src/{clean_p}", clean_p] if is_src_cfg else [clean_p, f"src/{clean_p}"]
        for b in bases:
            for cand in (
                f"{b}.vue", f"{b}.nvue", f"{b}.uvue",
                f"{b}/index.vue", f"{b}/index.nvue", f"{b}/index.uvue",
            ):
                if cand in known_files:
                    return cand
        return ""

    by_path: dict[str, dict[str, Any]] = {}

    def _add_page(page_path: str, title: str = "", kind: str = "uni-page", sub_root: str = "", is_tab: bool = False) -> None:
        cp = page_path.strip().strip("/")
        if not cp:
            return
        rpath = "/" + cp
        if rpath in by_path:
            if title and not by_path[rpath].get("name"):
                by_path[rpath]["name"] = title
            if is_tab:
                by_path[rpath]["isTabBar"] = True
            return
        rec: dict[str, Any] = {
            "path": rpath,
            "rawPath": cp,
            "name": title,
            "file": rel,
            "viewFile": _resolve_view(cp),
            "kind": kind,
            "overwrite": True,
        }
        if sub_root:
            rec["subPackage"] = sub_root
        if is_tab:
            rec["isTabBar"] = True
        by_path[rpath] = rec

    for item in (data.get("pages") or ()):
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            style = item.get("style") if isinstance(item.get("style"), dict) else {}
            title = str(style.get("navigationBarTitleText") or "").strip()
            _add_page(item["path"], title=title, kind="uni-page")

    for sub_key in ("subPackages", "subpackages"):
        for pkg in (data.get(sub_key) or ()):
            if not isinstance(pkg, dict):
                continue
            sub_root = str(pkg.get("root") or "").strip().strip("/")
            for item in (pkg.get("pages") or ()):
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    continue
                sub_p = item["path"].strip().strip("/")
                full_p = f"{sub_root}/{sub_p}" if sub_root else sub_p
                style = item.get("style") if isinstance(item.get("style"), dict) else {}
                title = str(style.get("navigationBarTitleText") or "").strip()
                _add_page(full_p, title=title, kind="uni-subpackage", sub_root=sub_root)

    tab_bar = data.get("tabBar")
    if isinstance(tab_bar, dict):
        for tb in (tab_bar.get("list") or ()):
            if isinstance(tb, dict) and isinstance(tb.get("pagePath"), str):
                _add_page(tb["pagePath"], title=str(tb.get("text") or "").strip(), kind="uni-page", is_tab=True)

    preload = data.get("preloadRule")
    if isinstance(preload, dict):
        for p_key in preload:
            if isinstance(p_key, str) and p_key.strip():
                _add_page(p_key, kind="uni-page")

    return list(by_path.values())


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
        "extendsTypes": sorted(jinfo.get("extendsTypes") or ()),
        "implementsTypes": sorted(jinfo.get("implementsTypes") or ()),
        "tokens": sorted(jinfo.get("tokens") or ()),
        "mapperCalls": {k: sorted(v) for k, v in (jinfo.get("mapperCalls") or {}).items()},
        "collabCalls": {k: sorted(v) for k, v in (jinfo.get("collabCalls") or {}).items()},
    }


def _hydrate_jvm_record(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)
    out["wildcardPkgs"] = set(rec.get("wildcardPkgs") or ())
    out["superTypes"] = set(rec.get("superTypes") or ())
    out["extendsTypes"] = set(rec.get("extendsTypes") or ())
    out["implementsTypes"] = set(rec.get("implementsTypes") or ())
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
    has_uniapp_pages_json = (root / "pages.json").is_file() or (root / "src/pages.json").is_file()
    extra_http_helpers = prof.get("frontendRequestHelpers") if isinstance(prof.get("frontendRequestHelpers"), dict) else None

    ts_known: set[str] = {
        r for fp, r in zip(files, rels)
        if fp.suffix.lower() in (".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue")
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
    raw_meta_ctrls: list[dict[str, Any]] = []
    custom_ctrl_candidates: list[tuple[Path, str, list[str], dict[str, Any]]] = []
    security_permit_all_rules: list[tuple[str, dict[str, str]]] = []
    go_group_calls_by_repo: dict[str, dict[str, list[str]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    go_router_func_defs_by_repo: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    node_srv_pkg_cache: dict[Path, bool] = {}

    for fp, rel in zip(files, rels):
        name = fp.name
        ext = fp.suffix.lower()
        if name.endswith(".bpmn20.xml") or ext == ".bpmn":
            bpmns[name.split(".bpmn")[0]] = rel
            continue
        if ext == ".docx":
            docx_files.append(rel)
            continue
        is_uni_pages = name == "pages.json" and rel in ("pages.json", "src/pages.json")
        if ext not in (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue", ".xml", ".proto") and not is_uni_pages:
            continue
        if ext in (".java", ".kt") and "/src/test/resources/" not in rel and not rel.startswith(("examples/", "example/", "fixtures/", "fixture/", "samples/", "benchmarks/", "gates/")):
            java_by_name[fp.stem].append(rel)

        # Compute racy-safe per-file signature for incremental delta reuse
        f_sig = ""
        cached_rec: dict[str, Any] | None = None
        if use_cache:
            try:
                st = fp.stat()
                ts_sfx = f":TS:{ts_known_digest}" if (ext in (".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue") or is_uni_pages) else ""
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
            if ext in (".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue") and is_production_source(rel) and not glob_match(rel, hotspot_exc):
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
                    meta_ctrl: dict[str, Any] | None = None
                    if ext == ".java" and "@interface" in txt:
                        try:
                            meta_ctrl = parse_spring_controller_meta_annotation(txt)
                        except (ValueError, AttributeError):
                            meta_ctrl = None
                    cls_anns: list[str] = []
                    if ext == ".java" and not is_ctrl and in_ep_scope and "@" in txt:
                        try:
                            cls_anns = _extract_java_top_annotations(txt)
                        except (ValueError, AttributeError):
                            cls_anns = []
                    sec_rules = _extract_spring_security_permit_all_rules(txt, rel) if ext == ".java" else []
                    rec = {
                        "kind": "jvm",
                        "hotspot": rec_hotspot,
                        "warnings": rec_warnings,
                        "endpoints": eps,
                        "controller": ctrl_name,
                        "stem": fp.stem,
                        "jvm": _serialize_jvm_record(jinfo),
                        "grpcRefs": grefs,
                        "metaCtrl": meta_ctrl,
                        "classAnns": cls_anns,
                        "securityPermitAll": sec_rules,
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
                eps_go, go_rmeta = parse_go_routes_with_groups_and_meta(txt, rel, fp.stem) if in_ep_scope else ([], {"groupCalls": {}})
                sql_refs = sorted({t.lower() for t in _SQL_TABLE_REF_RE.findall(txt)})
                sql_writes = sorted(
                    t for t in sql_refs
                    if re.search(
                        rf"""\b(?:INSERT(?:\s+IGNORE)?\s+INTO|UPDATE(?:\s+IGNORE)?|DELETE(?:\s+[A-Za-z_]\w*)?\s+FROM)\s+(?:[`"\[]?[A-Za-z_]\w*[`"\]]?\s*\.\s*)?[`"\[]?{re.escape(t)}\b[`"\]]?""",
                        txt, re.I,
                    )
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
                    "goRouteMeta": go_rmeta,
                    "grpcRefs": extract_grpc_refs(txt, ext),
                }
            elif ext in (".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue") and is_production_source(rel) and rel in ts_known:
                eps_ts: list[dict[str, Any]] = []
                if in_ep_scope:
                    if ext == ".ts" and "@Controller" in txt:
                        clean_nest = strip_comments_preserve_strings(txt)
                        cm = _NEST_CTRL_RE.search(clean_nest)
                        base = (cm.group(1) or "") if cm else ""
                        cls_exempt: list[str] = []
                        if cm is not None:
                            cls_hdr_m = re.search(r"\bclass\s+\w+[^{]*\{", clean_nest[cm.start():])
                            hdr_end = cm.start() + cls_hdr_m.start() if cls_hdr_m else cm.end()
                            hdr_start = max(0, cm.start() - 400)
                            for dm in _NEST_AUTH_EXEMPT_RE.finditer(clean_nest[hdr_start:hdr_end]):
                                if dm.group(1) not in cls_exempt:
                                    cls_exempt.append(dm.group(1))
                        prev_nest_end = 0
                        for m in _NEST_METHOD_RE.finditer(clean_nest):
                            path = "/" + "/".join(p.strip("/") for p in (base, m.group(2) or "") if p.strip("/"))
                            sig_tail = clean_nest[m.end() : m.end() + 280].split("{", 1)[0]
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
                            above_chunk = clean_nest[max(prev_nest_end, m.start() - 400) : m.start()]
                            for sep_ch in ("}", ";", "{"):
                                s_pos = above_chunk.rfind(sep_ch)
                                if s_pos != -1:
                                    above_chunk = above_chunk[s_pos + 1 :]
                            exempt_decs = list(cls_exempt)
                            for dm in _NEST_AUTH_EXEMPT_RE.finditer(above_chunk + "\n" + sig_tail):
                                if dm.group(1) not in exempt_decs:
                                    exempt_decs.append(dm.group(1))
                            if exempt_decs:
                                ep_nest["guardAnnotations"] = [{"name": d, "args": {}} for d in exempt_decs]
                                ep_nest["authExempt"] = True
                            prev_nest_end = m.end()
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
                tinfo = analyze_ts_file(txt, rel, ts_known, has_routes=has_r, extra_http_helpers=extra_http_helpers)
                rec_fe_calls: list[dict[str, Any]] = []
                if not has_r:
                    ts_hcalls = tinfo.get("httpCalls") or ()
                    if ts_hcalls:
                        for hc in ts_hcalls:
                            c_obj_p: dict[str, Any] = {
                                "srcNode": tnid, "repo": "primary", "file": rel,
                                "verb": hc["verb"], "raw": hc["raw"], "norm": normalize_url(hc["raw"], strip),
                                "fnName": hc.get("fnName", ""), "dtoTypes": hc.get("dtoTypes") or [],
                                "responseDtoTypes": hc.get("responseDtoTypes") or [],
                            }
                            if hc.get("boundParams"):
                                c_obj_p["boundParams"] = hc["boundParams"]
                            rec_fe_calls.append(c_obj_p)
                    else:
                        for m in _FE_API_CALL_RE.finditer(txt):
                            raw_u = m.group(2)
                            if len(raw_u) > 3:
                                verb = (m.group(1) or "ANY").upper()
                                if verb in ("UPLOAD", "UPLOADFILE"):
                                    verb = "POST"
                                elif verb in ("DOWNLOAD", "DOWNLOADFILE"):
                                    verb = "GET"
                                elif verb == "REQUEST":
                                    verb = "ANY"
                                rec_fe_calls.append({"srcNode": tnid, "repo": "primary", "file": rel, "verb": verb, "raw": raw_u, "norm": normalize_url(raw_u, strip)})
                    if rec_fe_calls:
                        tel = dict(tinfo.get("apiTelemetry") or {"isApiModule": True, "unresolvedCalls": 0, "customFactoryCalls": 0})
                        tel["extractedCalls"] = len(rec_fe_calls)
                        tinfo["apiTelemetry"] = tel
                rec_routes: list[dict[str, Any]] = []
                is_pure_node_srv = _is_pure_node_server_file(fp, root, node_srv_pkg_cache)
                if not is_pure_node_srv:
                    m_app_page = _NEXT_APP_PAGE_RE.search(rel)
                    if m_app_page:
                        rpath = _fs_segments_to_route(m_app_page.group(1))
                        rec_routes.append({"path": rpath, "rawPath": rpath, "name": "", "file": rel, "viewFile": rel, "kind": "file-route", "overwrite": True})
                    elif not has_uniapp_pages_json:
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
            elif is_uni_pages:
                rec = {
                    "kind": "uniapp_pages",
                    "hotspot": None,
                    "warnings": [],
                    "endpoints": [],
                    "feRoutes": parse_uniapp_pages_json(txt, rel, ts_known),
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
            if rec.get("metaCtrl"):
                raw_meta_ctrls.append(dict(rec["metaCtrl"]))
            if rec.get("classAnns") and not rec.get("endpoints"):
                custom_ctrl_candidates.append((fp, rel, list(rec["classAnns"]), jinfo_hyd))
            for sr in (rec.get("securityPermitAll") or ()):
                security_permit_all_rules.append(("primary", dict(sr)))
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
            for fn_k, pfxs in ((rec.get("goRouteMeta") or {}).get("groupCalls") or {}).items():
                for gp in pfxs:
                    if gp not in go_group_calls_by_repo["primary"][fn_k]:
                        go_group_calls_by_repo["primary"][fn_k].append(gp)
            for qdef in ((rec.get("goRouteMeta") or {}).get("routerFuncDefs") or ()):
                go_router_func_defs_by_repo["primary"][qdef.rsplit(".", 1)[-1]] += 1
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
        elif rkind == "uniapp_pages":
            for rr in (rec.get("feRoutes") or ()):
                r_clean = {k: v for k, v in rr.items() if k != "overwrite"}
                primary_fe_routes[r_clean["path"]] = r_clean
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
            if s.get("explicit") or not s.get("optional"):
                warnings.append(
                    f"SIBLING_REPO_UNAVAILABLE [{alias}]: path `{s['path']}` (resolved `{s['abs'].as_posix()}`) does not exist — cross-repo analysis skipped."
                )
            continue
        src_root = s["abs"] / s["srcBase"] if s["srcBase"] else s["abs"]
        sfiles = sib_walked.get(alias) or walk_source(src_root)
        frels = {p.relative_to(src_root).as_posix() for p in sfiles}
        ts_sib_known = {
            r for r in frels
            if r.lower().endswith((".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue"))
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
            if s_ext not in (".java", ".kt", ".xml", ".py", ".go", ".proto", ".ts", ".js", ".vue", ".nvue", ".uvue", ".tsx", ".jsx"):
                continue
            sib_ckey = f"__sib__:{alias}:{frel}"
            s_sig = ""
            s_cached: dict[str, Any] | None = None
            if use_cache:
                try:
                    st_s = p.stat()
                    ts_sfx_s = f":TS:{ts_sib_digest}" if s_ext in (".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue") else ""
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
                    s_meta_ctrl: dict[str, Any] | None = None
                    if s_ext == ".java" and "@interface" in ftxt:
                        try:
                            s_meta_ctrl = parse_spring_controller_meta_annotation(ftxt)
                        except (ValueError, AttributeError):
                            s_meta_ctrl = None
                    s_cls_anns: list[str] = []
                    if s_ext == ".java" and not seps and "@" in ftxt:
                        try:
                            s_cls_anns = _extract_java_top_annotations(ftxt)
                        except (ValueError, AttributeError):
                            s_cls_anns = []
                    s_sec_rules = _extract_spring_security_permit_all_rules(ftxt, qual_rel) if s_ext == ".java" else []
                    s_rec = {
                        "kind": "jvm", "stem": p.stem, "endpoints": seps,
                        "jvm": _serialize_jvm_record(sjinfo), "grpcRefs": extract_grpc_refs(ftxt, s_ext),
                        "metaCtrl": s_meta_ctrl, "classAnns": s_cls_anns,
                        "securityPermitAll": s_sec_rules,
                    }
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
                    seps_go, s_go_rmeta = parse_go_routes_with_groups_and_meta(ftxt, qual_rel, p.stem)
                    s_sql_refs = sorted({t.lower() for t in _SQL_TABLE_REF_RE.findall(ftxt)})
                    s_sql_writes = sorted(
                        t for t in s_sql_refs
                        if re.search(
                            rf"""\b(?:INSERT(?:\s+IGNORE)?\s+INTO|UPDATE(?:\s+IGNORE)?|DELETE(?:\s+[A-Za-z_]\w*)?\s+FROM)\s+(?:[`"\[]?[A-Za-z_]\w*[`"\]]?\s*\.\s*)?[`"\[]?{re.escape(t)}\b[`"\]]?""",
                            ftxt, re.I,
                        )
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
                        "goRouteMeta": s_go_rmeta,
                        "grpcRefs": extract_grpc_refs(ftxt, s_ext),
                    }
                elif s_ext == ".proto" and is_production_source(frel):
                    ftxt = read_text(p)
                    s_rec = {"kind": "proto", "proto": parse_proto_file(ftxt, qual_rel)}
                elif s_ext in (".ts", ".js", ".vue", ".nvue", ".uvue", ".tsx", ".jsx") and frel in ts_sib_known:
                    ftxt = read_text(p)
                    fnode = f"fe:{alias}:{frel}"
                    ts_info = analyze_ts_file(ftxt, frel, ts_sib_known, extra_http_helpers=extra_http_helpers)
                    rec_sib_calls: list[dict[str, Any]] = []
                    sib_hcalls = ts_info.get("httpCalls") or ()
                    if sib_hcalls:
                        for hc in sib_hcalls:
                            c_obj_s: dict[str, Any] = {
                                "srcNode": fnode, "repo": alias, "file": frel,
                                "verb": hc["verb"], "raw": hc["raw"], "norm": normalize_url(hc["raw"], strip),
                                "fnName": hc.get("fnName", ""), "dtoTypes": hc.get("dtoTypes") or [],
                                "responseDtoTypes": hc.get("responseDtoTypes") or [],
                            }
                            if hc.get("boundParams"):
                                c_obj_s["boundParams"] = hc["boundParams"]
                            rec_sib_calls.append(c_obj_s)
                    else:
                        for m in _FE_API_CALL_RE.finditer(ftxt):
                            raw_u = m.group(2)
                            if len(raw_u) > 3:
                                verb = (m.group(1) or "ANY").upper()
                                if verb in ("UPLOAD", "UPLOADFILE"):
                                    verb = "POST"
                                elif verb in ("DOWNLOAD", "DOWNLOADFILE"):
                                    verb = "GET"
                                elif verb == "REQUEST":
                                    verb = "ANY"
                                rec_sib_calls.append({"srcNode": fnode, "repo": alias, "file": frel, "verb": verb, "raw": raw_u, "norm": normalize_url(raw_u, strip)})
                    if rec_sib_calls:
                        tel_s = dict(ts_info.get("apiTelemetry") or {"isApiModule": True, "unresolvedCalls": 0, "customFactoryCalls": 0})
                        tel_s["extractedCalls"] = len(rec_sib_calls)
                        ts_info["apiTelemetry"] = tel_s
                    rec_sib_routes = (
                        parse_declarative_fe_routes(ftxt, frel, ts_sib_known)
                        if (glob_match(frel, decl_route_globs) and not _is_pure_node_server_file(p, s["abs"], node_srv_pkg_cache))
                        else []
                    )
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
                sj_hyd = _hydrate_jvm_record(s_rec["jvm"])
                jvm_items.append(sj_hyd)
                if s_rec.get("metaCtrl"):
                    raw_meta_ctrls.append(dict(s_rec["metaCtrl"]))
                if s_rec.get("classAnns") and not seps_h:
                    custom_ctrl_candidates.append((p, qual_rel, list(s_rec["classAnns"]), sj_hyd))
                for sr in (s_rec.get("securityPermitAll") or ()):
                    security_permit_all_rules.append((alias, dict(sr)))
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
                for fn_k, pfxs in ((s_rec.get("goRouteMeta") or {}).get("groupCalls") or {}).items():
                    for gp in pfxs:
                        if gp not in go_group_calls_by_repo[alias][fn_k]:
                            go_group_calls_by_repo[alias][fn_k].append(gp)
                for qdef in ((s_rec.get("goRouteMeta") or {}).get("routerFuncDefs") or ()):
                    go_router_func_defs_by_repo[alias][qdef.rsplit(".", 1)[-1]] += 1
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
                    fmeta["functionCalls"] = {k: list(v) for k, v in ts_info["functionCalls"].items()}
                if ts_info.get("apiTelemetry"):
                    fmeta["apiTelemetry"] = ts_info["apiTelemetry"]
                if ts_info.get("uiAuthoritySignals"):
                    fmeta["uiAuthoritySignals"] = ts_info["uiAuthoritySignals"]
                if ts_info.get("teleportStaticZIndex"):
                    fmeta["teleportStaticZIndex"] = ts_info["teleportStaticZIndex"]
                if ts_info.get("sequentialWriteChains"):
                    fmeta["sequentialWriteChains"] = ts_info["sequentialWriteChains"]
                if ts_info.get("enumLiteralGates"):
                    fmeta["enumLiteralGates"] = ts_info["enumLiteralGates"]
                if ts_info.get("enumStringLiterals"):
                    fmeta["enumStringLiterals"] = ts_info["enumStringLiterals"]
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
        # Parse uni-app `pages.json` (root or `src/pages.json`) in sibling repo
        seen_sib_pages: set[Path] = set()
        for sib_pages_fp in (src_root / "pages.json", s["abs"] / "pages.json", s["abs"] / "src/pages.json"):
            if sib_pages_fp.is_file():
                rp_p = sib_pages_fp.resolve()
                if rp_p in seen_sib_pages:
                    continue
                seen_sib_pages.add(rp_p)
                try:
                    p_rel_s = sib_pages_fp.relative_to(src_root).as_posix()
                except ValueError:
                    p_rel_s = sib_pages_fp.relative_to(s["abs"]).as_posix()
                for ur in parse_uniapp_pages_json(read_text(sib_pages_fp), p_rel_s, ts_sib_known):
                    r_path = ur["path"]
                    paths.add(r_path)
                    r_clean = {k: v for k, v in ur.items() if k != "overwrite"}
                    primary_fe_routes[r_path] = {
                        **r_clean,
                        "file": f"{alias}:{p_rel_s}",
                        "viewFile": f"{alias}:{ur['viewFile']}" if ur.get("viewFile") else "",
                        "viewNode": f"fe:{alias}:{ur['viewFile']}" if ur.get("viewFile") else "",
                    }
        if sib_sql_files:
            sib_mig_t: dict[str, set[str]] = {}
            sib_views_t: dict[str, set[str]] = {}
            for sp in sorted(sib_sql_files, key=_version_key):
                apply_sql(read_text(sp), sib_mig_t, sib_views_t)
            for t, cols in itertools.chain(sib_mig_t.items(), sib_views_t.items()):
                tables.setdefault(t.lower(), set()).update(c.lower() for c in cols)
        # Pass-2 cross-file TS URL const, HTTP wrapper helper & utility-type resolution for this sibling repo
        sib_repo_ts = [(fn, ti["file"], alias, ti) for fn, ti in sib_ts_parsed if fn.startswith(f"fe:{alias}:")]
        if sib_repo_ts:
            extra_sib_calls = resolve_ts_cross_file_consts_and_types(
                sib_repo_ts, strip, normalize_url, extra_http_helpers=extra_http_helpers,
            )
            if extra_sib_calls:
                fe_calls.extend(extra_sib_calls)
            sib_bp_by_key: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
            for fn, _, _, ti in sib_repo_ts:
                for hc in (ti.get("httpCalls") or ()):
                    if hc.get("boundParams"):
                        sib_bp_by_key[(fn, hc.get("verb", "ANY"), hc.get("raw", ""), hc.get("fnName", ""))] = hc["boundParams"]
            if sib_bp_by_key:
                for fc in fe_calls:
                    if fc.get("repo") == alias:
                        bp_hit = sib_bp_by_key.get((fc["srcNode"], fc.get("verb", "ANY"), fc.get("raw", ""), fc.get("fnName", "")))
                        if bp_hit:
                            fc["boundParams"] = bp_hit
            for fn, _, _, ti in sib_repo_ts:
                fm = fe_node_meta.get(fn)
                if fm is not None:
                    s_role = ti.get("role") or fm.get("role") or "fe_module"
                    fm["role"] = "fe_module" if s_role == "ts_module" else s_role
                    if ti.get("fields"):
                        fm["fields"] = ti["fields"]
                    if ti.get("apiTelemetry"):
                        fm["apiTelemetry"] = ti["apiTelemetry"]
        sib_inv[alias] = {"available": True, "files": frels, "routeKeys": keys, "routePaths": paths, "srcRoot": src_root}

    # Resolve custom Spring composed controller meta-annotations (up to 2 hops) and re-parse annotated controllers
    custom_ctrl_anns: dict[str, dict[str, Any]] = {}
    for mc in raw_meta_ctrls:
        if mc.get("isDirect"):
            custom_ctrl_anns[mc["name"]] = {
                "basePaths": list(mc.get("basePaths") or ()),
                "hasPathAlias": bool(mc.get("hasPathAlias")),
                "valueIsBeanName": bool(mc.get("valueIsBeanName")),
            }
    for _ in range(2):
        added_mc = False
        for mc in raw_meta_ctrls:
            if mc["name"] in custom_ctrl_anns:
                continue
            parent_pair = next(((p, custom_ctrl_anns[p]) for p in (mc.get("parentAnns") or ()) if p in custom_ctrl_anns), None)
            if parent_pair is not None:
                p_name, parent_hit = parent_pair
                own_bases = list(mc.get("basePaths") or ())
                p_call_paths = list((mc.get("parentCallPaths") or {}).get(p_name) or ())
                p_bases = list(parent_hit.get("basePaths") or ())
                if own_bases:
                    eff_bases = own_bases
                elif p_call_paths:
                    if p_bases and not parent_hit.get("hasPathAlias"):
                        eff_bases = [
                            ap if (ap == bp.rstrip("/") or ap.startswith(bp.rstrip("/") + "/")) else (bp.rstrip("/") + "/" + ap.lstrip("/"))
                            for bp in p_bases for ap in p_call_paths
                        ]
                    else:
                        eff_bases = p_call_paths
                else:
                    eff_bases = p_bases
                custom_ctrl_anns[mc["name"]] = {
                    "basePaths": eff_bases,
                    "hasPathAlias": bool(mc.get("hasPathAlias")) or bool(parent_hit.get("hasPathAlias")),
                    "valueIsBeanName": bool(mc.get("valueIsBeanName")),
                }
                added_mc = True
        if not added_mc:
            break
    if custom_ctrl_anns and custom_ctrl_candidates:
        for cand_fp, cand_rel, cand_anns, cand_jinfo in custom_ctrl_candidates:
            if not any(a in custom_ctrl_anns for a in cand_anns):
                continue
            try:
                cand_eps = parse_spring_controller(read_text(cand_fp), cand_rel, custom_ctrl_anns=custom_ctrl_anns)
            except (ValueError, AttributeError) as ex:
                warnings.append(f"ROUTE_PARSE_SKIPPED [{cand_rel}]: {ex}")
                cand_eps = []
            except OSError:
                cand_eps = []
            if cand_eps:
                endpoints.extend(cand_eps)
                controllers[cand_eps[0]["controller"]] = cand_rel
                cand_jinfo["role"] = "controller"
                services.pop(cand_jinfo.get("stem") or "", None)

    # Pass-2 cross-file TS URL const, HTTP wrapper helper & utility-type resolution for primary repo
    if ts_parsed:
        prim_ts_entries = [(tnid, tinfo["file"], "primary", tinfo) for tnid, tinfo in ts_parsed]
        extra_prim_calls = resolve_ts_cross_file_consts_and_types(
            prim_ts_entries, strip, normalize_url, extra_http_helpers=extra_http_helpers,
        )
        if extra_prim_calls:
            primary_fe_calls.extend(extra_prim_calls)
        prim_bp_by_key: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
        for tnid, tinfo in ts_parsed:
            for hc in (tinfo.get("httpCalls") or ()):
                if hc.get("boundParams"):
                    prim_bp_by_key[(tnid, hc.get("verb", "ANY"), hc.get("raw", ""), hc.get("fnName", ""))] = hc["boundParams"]
        if prim_bp_by_key:
            for fc in primary_fe_calls:
                bp_hit = prim_bp_by_key.get((fc["srcNode"], fc.get("verb", "ANY"), fc.get("raw", ""), fc.get("fnName", "")))
                if bp_hit:
                    fc["boundParams"] = bp_hit

    # Extract MyBatis-Plus global table-prefix & Spring Boot `server.servlet.context-path` across primary + siblings
    mb_file_lists: list[tuple[Path, list[Path]]] = [(root, files)]
    ctx_file_lists: list[tuple[str, Path, list[Path]]] = [("", root, files)]
    for alias, s in sib.items():
        if s["available"] and alias in sib_walked:
            src_root_s = s["abs"] / s["srcBase"] if s.get("srcBase") else s["abs"]
            mb_file_lists.append((src_root_s, sib_walked[alias]))
            ctx_file_lists.append((f"{alias}:", src_root_s, sib_walked[alias]))
    mybatis_table_prefixes = _extract_mybatis_table_prefixes(mb_file_lists)
    spring_context_paths = _extract_spring_context_paths(ctx_file_lists)
    spring_jackson_wns = _extract_spring_jackson_config(ctx_file_lists)
    router_mount_prefixes: dict[str, list[str]] = collections.defaultdict(list)

    # Resolve Django urls.py `viewRef` auth-exempt markers from target views.py symbols
    if py_items:
        py_info_by_rel = {prel: pi for prel, pi in py_items}
        py_mod_by_repo: dict[str, dict[str, str]] = collections.defaultdict(dict)
        for prel, _ in py_items:
            rk = prel.split(":", 1)[0] if (":" in prel and not Path(prel).drive) else "primary"
            raw_p = prel.split(":", 1)[1] if rk != "primary" and prel.startswith(rk + ":") else prel
            if raw_p.endswith(".py"):
                py_mod_by_repo[rk][raw_p[:-3].replace("/", ".")] = prel
            if raw_p.endswith("/__init__.py"):
                py_mod_by_repo[rk][raw_p[:-12].replace("/", ".")] = prel
        for ep in endpoints:
            vref = ep.get("viewRef")
            if not vref or ep.get("authExempt"):
                continue
            ef = ep.get("file", "")
            pinfo = py_info_by_rel.get(ef)
            if not pinfo:
                continue
            rk = ef.split(":", 1)[0] if (":" in ef and not Path(ef).drive) else "primary"
            sym_ref = vref[:-8] if vref.endswith(".as_view") else vref
            matched_guards: list[dict[str, Any]] | None = None
            same_exempt = pinfo.get("authExemptSymbols") or {}
            if sym_ref in same_exempt:
                matched_guards = list(same_exempt[sym_ref])
            else:
                mod_map_r = py_mod_by_repo.get(rk) or {}
                by_loc = {b["local"]: b for b in (pinfo.get("importedBindings") or ()) if b.get("local")}
                target_syms: list[tuple[str, str]] = []
                if "." in sym_ref:
                    head, attr = sym_ref.rsplit(".", 1)
                    b_h = by_loc.get(head)
                    if b_h:
                        cands_m = [f"{b_h['module']}.{b_h['symbol']}" if b_h["module"] and b_h["symbol"] != "*" else b_h["module"], b_h["module"]]
                        for cm in cands_m:
                            if cm in mod_map_r:
                                target_syms.append((mod_map_r[cm], attr))
                            else:
                                for mk, r_hit in mod_map_r.items():
                                    if mk.endswith("." + cm):
                                        target_syms.append((r_hit, attr))
                else:
                    b_l = by_loc.get(sym_ref)
                    if b_l:
                        cands_m = [f"{b_l['module']}.{b_l['symbol']}" if b_l["module"] and b_l["symbol"] != "*" else b_l["module"], b_l["module"]]
                        sym_t = b_l["symbol"] if b_l["symbol"] != "*" else sym_ref
                        for cm in cands_m:
                            if cm in mod_map_r:
                                target_syms.append((mod_map_r[cm], sym_t))
                            else:
                                for mk, r_hit in mod_map_r.items():
                                    if mk.endswith("." + cm):
                                        target_syms.append((r_hit, sym_t))
                for tgt_rel, tgt_sym in target_syms:
                    tgt_pi = py_info_by_rel.get(tgt_rel) or {}
                    tgt_ex = tgt_pi.get("authExemptSymbols") or {}
                    if tgt_sym in tgt_ex:
                        matched_guards = list(tgt_ex[tgt_sym])
                        break
            if matched_guards:
                ep["guardAnnotations"] = matched_guards
                ep["authExempt"] = True

    # Apply Spring Boot `server.servlet.context-path` to matching Spring controller endpoints
    if spring_context_paths:
        for ep in endpoints:
            if ep.get("parser") != "spring":
                continue
            ctx_p = _spring_context_path_for_file(ep.get("file", ""), spring_context_paths)
            if ctx_p and not (ep["path"] == ctx_p or ep["path"].startswith(ctx_p + "/")):
                ep["path"] = ctx_p + ("/" + ep["path"].lstrip("/") if ep["path"] != "/" else "")

    # Pass-2 cross-file Go `*gin.RouterGroup` prefix propagation (qualified receiver/pkg first; bare only when unique in repo)
    if go_group_calls_by_repo:
        extra_go_eps: list[dict[str, Any]] = []
        for ep in endpoints:
            gfn = ep.get("goMountFunc") or ""
            if not gfn:
                continue
            ef = ep.get("file", "")
            repo_k = ef.split(":", 1)[0] if (":" in ef and not Path(ef).drive) else "primary"
            repo_calls = go_group_calls_by_repo.get(repo_k) or {}
            pfxs = list(repo_calls.get(gfn) or ())
            if not pfxs and "." in gfn:
                bare_fn = gfn.rsplit(".", 1)[-1]
                if go_router_func_defs_by_repo.get(repo_k, {}).get(bare_fn, 0) <= 1:
                    pfxs = list(repo_calls.get(bare_fn) or ())
            if not pfxs:
                continue
            orig_p = ep["path"]
            first_pfx = pfxs[0].rstrip("/")
            if first_pfx and not (orig_p == first_pfx or orig_p.startswith(first_pfx + "/")):
                ep["path"] = first_pfx + ("/" + orig_p.lstrip("/") if orig_p != "/" else "")
                ep["parser"] = "go-group"
                if first_pfx not in router_mount_prefixes[ef]:
                    router_mount_prefixes[ef].append(first_pfx)
            for alt_pfx in pfxs[1:]:
                ap = alt_pfx.rstrip("/")
                if ap and not (orig_p == ap or orig_p.startswith(ap + "/")):
                    alt_ep = dict(ep)
                    alt_ep["path"] = ap + ("/" + orig_p.lstrip("/") if orig_p != "/" else "")
                    alt_ep["parser"] = "go-group"
                    extra_go_eps.append(alt_ep)
                    if ap not in router_mount_prefixes[ef]:
                        router_mount_prefixes[ef].append(ap)
        if extra_go_eps:
            endpoints.extend(extra_go_eps)

    # Pass-2 cross-file FastAPI `include_router(prefix=...)` / Flask `register_blueprint(url_prefix=...)` propagation
    if py_items:
        py_by_repo: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
        for prel, pinfo in py_items:
            rk = prel.split(":", 1)[0] if (":" in prel and not Path(prel).drive) else "primary"
            py_by_repo[rk].append((prel, pinfo))
        for rk, repo_pys in py_by_repo.items():
            if not any(pi.get("routerIncludes") for _, pi in repo_pys):
                continue
            mod_to_rel: dict[str, str] = {}
            for prel, _ in repo_pys:
                raw_p = prel.split(":", 1)[1] if rk != "primary" and prel.startswith(rk + ":") else prel
                if raw_p.endswith(".py"):
                    mod_to_rel[raw_p[:-3].replace("/", ".")] = prel
                if raw_p.endswith("/__init__.py"):
                    mod_to_rel[raw_p[:-12].replace("/", ".")] = prel
            # Map `(target_file_rel, router_var_or_empty) -> list[mount_prefix]`
            mount_prefixes: dict[tuple[str, str], list[str]] = collections.defaultdict(list)

            def _resolve_py_mod(mod_str: str) -> str | None:
                if not mod_str:
                    return None
                if mod_str in mod_to_rel:
                    return mod_to_rel[mod_str]
                for mk, r_hit in mod_to_rel.items():
                    if mk.endswith("." + mod_str):
                        return r_hit
                return None

            # Direct include_router bindings (up to 3 hops for chained `app -> v2_router -> sub_router`)
            edges_inc: list[tuple[str, str, str, str, str]] = []  # (src_rel, parent_var, tgt_rel, tgt_var, prefix)
            for prel, pinfo in repo_pys:
                bindings = pinfo.get("importedBindings") or ()
                by_loc = {b["local"]: b for b in bindings if b.get("local")}
                for inc in (pinfo.get("routerIncludes") or ()):
                    texpr = inc.get("targetExpr") or ""
                    ipfx = (inc.get("prefix") or "").rstrip("/")
                    pvar = inc.get("parentVar") or ""
                    if not texpr:
                        continue
                    tgt_rel: str | None = None
                    tgt_var = ""
                    if "." in texpr:
                        head, attr = texpr.rsplit(".", 1)
                        b_h = by_loc.get(head)
                        if b_h:
                            cands_m = [f"{b_h['module']}.{b_h['symbol']}" if b_h["module"] and b_h["symbol"] != "*" else b_h["module"], b_h["module"]]
                            for cm in cands_m:
                                tgt_rel = _resolve_py_mod(cm)
                                if tgt_rel:
                                    break
                            tgt_var = attr
                    else:
                        b_l = by_loc.get(texpr)
                        if b_l:
                            cands_m = [f"{b_l['module']}.{b_l['symbol']}" if b_l["module"] and b_l["symbol"] != "*" else b_l["module"], b_l["module"]]
                            for cm in cands_m:
                                tgt_rel = _resolve_py_mod(cm)
                                if tgt_rel:
                                    break
                            tgt_var = "" if b_l["symbol"] == "*" else b_l["symbol"]
                        elif texpr in (pinfo.get("routerPrefixes") or {}):
                            tgt_rel = prel
                            tgt_var = texpr
                    if tgt_rel and (ipfx or pvar):
                        edges_inc.append((prel, pvar, tgt_rel, tgt_var, ipfx))
            for src_r, pvar, tgt_r, tvar, ipfx in edges_inc:
                if ipfx and ipfx not in mount_prefixes[(tgt_r, tvar)]:
                    mount_prefixes[(tgt_r, tvar)].append(ipfx)
            for _ in range(3):
                progressed_py = False
                for src_r, pvar, tgt_r, tvar, ipfx in edges_inc:
                    parent_pfxs = list(mount_prefixes.get((src_r, pvar), ())) + (list(mount_prefixes.get((src_r, ""), ())) if pvar else [])
                    for pp in parent_pfxs:
                        joined = "/" + "/".join(x.strip("/") for x in (pp, ipfx) if x.strip("/"))
                        if joined != "/" and joined not in mount_prefixes[(tgt_r, tvar)]:
                            mount_prefixes[(tgt_r, tvar)].append(joined)
                            progressed_py = True
                if not progressed_py:
                    break
            if mount_prefixes:
                # Prefer longest/most-specific chained mount prefix for each `(file, routerVar)`
                for ep in endpoints:
                    ef = ep.get("file", "")
                    if ep.get("parser") != "ast" or not ef.endswith(".py"):
                        continue
                    rvar = ep.get("routerVar") or ""
                    cand_pfxs = mount_prefixes.get((ef, rvar)) or mount_prefixes.get((ef, "")) or []
                    if not cand_pfxs:
                        continue
                    best_pfx = max(cand_pfxs, key=len).rstrip("/")
                    if best_pfx and not (ep["path"] == best_pfx or ep["path"].startswith(best_pfx + "/")):
                        ep["path"] = best_pfx + ("/" + ep["path"].lstrip("/") if ep["path"] != "/" else "")
                        if best_pfx not in router_mount_prefixes[ef]:
                            router_mount_prefixes[ef].append(best_pfx)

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

    def add(
        src: str,
        dst: str,
        rel_type: str,
        conf: str,
        ev: str,
        symbols: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        k = (src, dst, rel_type)
        existing = seen.get(k)
        if existing is None:
            e_obj: dict[str, Any] = {"source": src, "target": dst, "relation": rel_type, "confidence": conf, "evidence": ev}
            if symbols:
                e_obj["symbols"] = sorted(set(symbols))
            if extra:
                for ek, ev_val in extra.items():
                    if ek == "advisedPoints" and isinstance(ev_val, list):
                        e_obj["advisedPoints"] = [dict(ap) for ap in ev_val]
                    else:
                        e_obj[ek] = ev_val
            seen[k] = e_obj
            edges.append(e_obj)
        else:
            if conf == "EXTRACTED" and existing.get("confidence") != "EXTRACTED":
                existing["confidence"] = "EXTRACTED"
            if symbols:
                merged = sorted(set(existing.get("symbols") or ()) | set(symbols))
                if merged:
                    existing["symbols"] = merged
            if extra and isinstance(extra.get("advisedPoints"), list):
                cur_aps = list(existing.get("advisedPoints") or ())
                by_pt = {ap["pointcut"]: ap for ap in cur_aps if isinstance(ap, dict) and ap.get("pointcut")}
                for ap in extra["advisedPoints"]:
                    pt_k = ap.get("pointcut", "")
                    if not pt_k:
                        continue
                    prev = by_pt.get(pt_k)
                    if prev is None:
                        cp_ap = dict(ap)
                        cur_aps.append(cp_ap)
                        by_pt[pt_k] = cp_ap
                    else:
                        prev["methods"] = sorted(set(prev.get("methods") or ()) | set(ap.get("methods") or ()))
                        prev["classWide"] = bool(prev.get("classWide") or ap.get("classWide"))
                        if ap.get("confidence") == "EXTRACTED":
                            prev["confidence"] = "EXTRACTED"
                existing["advisedPoints"] = cur_aps

    for it in jvm_items:
        for t in itertools.chain(it.get("rawSqlWriteTables", ()), it.get("rawSqlReadTables", ()), it.get("rawSqlLockTables", ())):
            tables.setdefault(t, set())
    for _, pinfo in py_items:
        for t in itertools.chain(pinfo.get("rawSqlWriteTables", ()), pinfo.get("rawSqlReadTables", ())):
            tables.setdefault(t, set())
    known_tables = set(tables)
    entity_nodes, table_xmls = wire_jvm_and_xml_edges(
        jvm_items, mapper_xmls, known_tables, add, table_prefixes=mybatis_table_prefixes
    )
    for key, xi in mapper_xmls.items():
        xinfo: dict[str, Any] = {"file": xi["file"], "role": "mapper_xml"}
        if xi.get("columnProps"):
            xinfo["columnProps"] = xi["columnProps"]
        if xi.get("baseResultMaps"):
            xinfo["baseResultMaps"] = xi["baseResultMaps"]
        if xi.get("paramProps"):
            xinfo["paramProps"] = xi["paramProps"]
        if xi.get("sqlFragments"):
            xinfo["sqlFragments"] = xi["sqlFragments"]
        if xi.get("xmlPredicates"):
            xinfo["xmlPredicates"] = xi["xmlPredicates"]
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
            pmeta["functionCalls"] = {k: list(v) for k, v in pinfo["functionCalls"].items()}
        if pinfo.get("methodPredicates"):
            pmeta["methodPredicates"] = pinfo["methodPredicates"]
        if pinfo.get("classes"):
            pmeta["classes"] = pinfo["classes"]
        if pinfo["tables"]:
            pmeta["table"] = pinfo["tables"][0]
            py_entity_tables[pnid] = pinfo["tables"]
            cls_tbl_map = pinfo.get("classTables") or {}
            if cls_tbl_map:
                for cls_nm, c_tbl in cls_tbl_map.items():
                    py_class_tables[cls_nm] = [c_tbl]
            elif len(pinfo["tables"]) == 1:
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
        imported_syms_by_dst: dict[str, set[str]] = collections.defaultdict(set)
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
                imported_syms_by_dst[dst_nid].update(uniq_syms)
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
                    imp_syms = imported_syms_by_dst.get(dst_nid) or set()
                    # If file explicitly imported specific symbols from a multi-model `models.py`, ONLY map those symbols' tables!
                    if imp_syms and "*" not in imp_syms and len(py_entity_tables[dst_nid]) > 1:
                        cand_tbls: list[str] = []
                        for s_nm in sorted(imp_syms):
                            for t in py_class_tables.get(s_nm, ()):
                                if t not in cand_tbls:
                                    cand_tbls.append(t)
                    else:
                        cand_tbls = list(py_entity_tables[dst_nid])
                    for t in cand_tbls:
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
                tmeta["functionCalls"] = {k: list(v) for k, v in tinfo["functionCalls"].items()}
            if tinfo.get("apiTelemetry"):
                tmeta["apiTelemetry"] = tinfo["apiTelemetry"]
            if tinfo.get("uiAuthoritySignals"):
                tmeta["uiAuthoritySignals"] = tinfo["uiAuthoritySignals"]
            if tinfo.get("teleportStaticZIndex"):
                tmeta["teleportStaticZIndex"] = tinfo["teleportStaticZIndex"]
            if tinfo.get("sequentialWriteChains"):
                tmeta["sequentialWriteChains"] = tinfo["sequentialWriteChains"]
            if tinfo.get("enumLiteralGates"):
                tmeta["enumLiteralGates"] = tinfo["enumLiteralGates"]
            if tinfo.get("enumStringLiterals"):
                tmeta["enumStringLiterals"] = tinfo["enumStringLiterals"]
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
    # Wire frontend page routes -> rendered views & uni-app page navigations
    for rpath, rinfo in sorted(fe_routes.items()):
        rnid = f"route:{rpath}"
        rmeta: dict[str, Any] = {"file": rinfo["file"], "role": "fe_route", "path": rpath, "name": rinfo.get("name", "")}
        if rinfo.get("subPackage"):
            rmeta["subPackage"] = rinfo["subPackage"]
        if rinfo.get("isTabBar"):
            rmeta["isTabBar"] = True
        entity_nodes[rnid] = rmeta
        vnode = rinfo.get("viewNode") or ""
        vf = rinfo.get("viewFile") or ""
        if vnode and vnode in entity_nodes:
            add(rnid, vnode, "RENDERS_VIEW", "EXTRACTED", rinfo["file"])
        elif vf and f"be:ts:{vf}" in entity_nodes:
            add(rnid, f"be:ts:{vf}", "RENDERS_VIEW", "EXTRACTED", rinfo["file"])
    for caller_nid, tinfo in itertools.chain(ts_parsed, sib_ts_parsed):
        for nav_p in (tinfo.get("navigations") or ()):
            target_rnid = ""
            for cand_p in (nav_p, f"{nav_p}/index", nav_p[:-6] if nav_p.endswith("/index") else ""):
                if cand_p and f"route:{cand_p}" in entity_nodes:
                    target_rnid = f"route:{cand_p}"
                    break
            if target_rnid:
                add(caller_nid, target_rnid, "NAVIGATES_TO", "EXTRACTED", f"uni nav -> {nav_p}")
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
            gmeta["functionCalls"] = {k: list(v) for k, v in ginfo["functionCalls"].items()}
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

    by_exact: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    by_stripped: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for ep in endpoints:
        raw_norm = normalize_url(ep["path"], [])
        stripped_norm = normalize_url(ep["path"], strip) if strip else raw_norm
        ep["normPath"] = raw_norm
        ep["strippedNormPath"] = stripped_norm
        by_exact[raw_norm].append(ep)
        if stripped_norm != raw_norm:
            by_stripped[stripped_norm].append(ep)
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
        if ep.get("inferredResponseTypes"):
            api_meta["inferredResponseTypes"] = ep["inferredResponseTypes"]
        if ep.get("rawResponseWrapper"):
            api_meta["rawResponseWrapper"] = True
        if ep.get("requestTypes"):
            api_meta["requestTypes"] = ep["requestTypes"]
        if ep.get("bodyTypes"):
            api_meta["bodyTypes"] = ep["bodyTypes"]
        if ep.get("queryParams"):
            api_meta["queryParams"] = ep["queryParams"]
        if ep.get("schemaResponseFields"):
            api_meta["schemaResponseFields"] = ep["schemaResponseFields"]
        if ep.get("schemaRequestFields"):
            api_meta["schemaRequestFields"] = ep["schemaRequestFields"]
        if ep.get("schemaRequiredFields"):
            api_meta["schemaRequiredFields"] = ep["schemaRequiredFields"]
        if ep.get("guardAnnotations"):
            api_meta["guardAnnotations"] = ep["guardAnnotations"]
        if ep.get("authExempt"):
            api_meta["authExempt"] = True
        entity_nodes.setdefault(api_nid, api_meta)
        if ep.get("authExempt"):
            entity_nodes[api_nid]["authExempt"] = True
        if ep.get("guardAnnotations") and not entity_nodes[api_nid].get("guardAnnotations"):
            entity_nodes[api_nid]["guardAnnotations"] = ep["guardAnnotations"]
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
        if not ep.get("responseTypes") and not ep.get("inferredResponseTypes") and ep.get("rawReturnCallTargets"):
            ctrl_collab_types: set[str] = {
                e["target"]
                for e in edges
                if e["source"] == cnid and e["relation"] in ("DEPENDS_ON", "USES_CONVERT")
            }
            resolved_dts: list[str] = []
            for _var_nm, call_mn in ep["rawReturnCallTargets"]:
                for tgt_nid in ctrl_collab_types:
                    t_mrets = (entity_nodes.get(tgt_nid) or {}).get("methodReturnTypes") or {}
                    for rdt in (t_mrets.get(call_mn) or ()):
                        if rdt not in resolved_dts:
                            resolved_dts.append(rdt)
            if resolved_dts:
                ep["inferredResponseTypes"] = resolved_dts[:4]
                ep.pop("rawResponseWrapper", None)
                api_meta["inferredResponseTypes"] = ep["inferredResponseTypes"]
                api_meta.pop("rawResponseWrapper", None)
                entity_nodes[api_nid].pop("rawResponseWrapper", None)
        if not ep.get("responseTypes") and ep.get("inferredResponseTypes"):
            inferred_linked = False
            for ir_dt in ep["inferredResponseTypes"]:
                for dto_nid in _pick_dto_nodes(ir_dt, ep["file"]):
                    add(api_nid, dto_nid, "RETURNS_DTO", "INFERRED", f"{ep_ev} (raw-result inferred)", [ir_dt])
                    inferred_linked = True
            if not inferred_linked:
                entity_nodes[api_nid]["rawResponseWrapper"] = True
        for q_dt in (ep.get("requestTypes") or ()):
            for dto_nid in _pick_dto_nodes(q_dt, ep["file"]):
                add(api_nid, dto_nid, "ACCEPTS_DTO", "EXTRACTED", ep_ev, [q_dt])

    # Apply Spring Security `@Configuration` static `.requestMatchers/.antMatchers/.mvcMatchers(...).permitAll()`
    if security_permit_all_rules:
        for ep in endpoints:
            if ep.get("authExempt"):
                continue
            ef = str(ep.get("file") or "")
            ep_repo = ef.split(":", 1)[0] if (":" in ef and not Path(ef).drive) else "primary"
            ep_method = str(ep.get("method") or "ANY").upper()
            ep_path = str(ep.get("path") or "")
            ctx_p = _spring_context_path_for_file(ef, spring_context_paths) if (spring_context_paths and ep.get("parser") == "spring") else ""
            cand_paths = [ep_path]
            if ctx_p and ep_path.startswith(ctx_p + "/"):
                cand_paths.append(ep_path[len(ctx_p):])
            elif ctx_p and ep_path == ctx_p:
                cand_paths.append("/")
            matched_sec = False
            for r_repo, srule in security_permit_all_rules:
                if r_repo != ep_repo:
                    continue
                rm = str(srule.get("method") or "ANY").upper()
                if rm != "ANY" and ep_method not in (rm, "ANY"):
                    continue
                rpat = str(srule.get("pattern") or "")
                if any(_ant_path_matches(rpat, cp) for cp in cand_paths):
                    matched_sec = True
                    break
            if matched_sec:
                ep["authExempt"] = True
                api_nid_sec = f"api:{ep_method} {ep_path}"
                if api_nid_sec in entity_nodes:
                    entity_nodes[api_nid_sec]["authExempt"] = True

    def _ep_repo_key(ep: dict[str, Any]) -> str:
        ef = str(ep.get("file") or "")
        return ef.split(":", 1)[0] if (":" in ef and not Path(ef).drive) else root.name

    def _narrow_by_hints(eps_pool: list[dict[str, Any]], hints: list[str]) -> list[dict[str, Any]]:
        if len(eps_pool) <= 1 or not hints:
            return eps_pool
        hint_toks: list[str] = []
        for h in hints:
            m_h = re.search(r"://([^/:?#]+)", str(h))
            host = (m_h.group(1) if m_h else str(h)).lower().strip()
            if host and host not in ("localhost", "127.0.0.1", "0.0.0.0", "backend", "gateway", "api"):
                hint_toks.append(host)
        if not hint_toks:
            return eps_pool
        matched_h = [
            ep for ep in eps_pool
            if any(ht in _ep_repo_key(ep).lower() or _ep_repo_key(ep).lower() in ht for ht in hint_toks)
        ]
        return matched_h or eps_pool

    def _merge_bound_params(e_rec: dict[str, Any], raw_bps: Any) -> None:
        if not raw_bps:
            return
        cur = list(e_rec.get("boundParams") or ())
        seen_bp = {
            (str(b.get("fnName") or ""), str(b.get("field") or ""), str(b.get("op") or ""), str(b.get("value")), int(b.get("line") or 0))
            for b in cur
        }
        for bp in raw_bps:
            if not isinstance(bp, dict) or not bp.get("field"):
                continue
            bk = (str(bp.get("fnName") or ""), str(bp.get("field") or ""), str(bp.get("op") or ""), str(bp.get("value")), int(bp.get("line") or 0))
            if bk not in seen_bp:
                seen_bp.add(bk)
                cur.append(bp)
        if cur:
            e_rec["boundParams"] = cur

    unmatched_fe_calls: list[dict[str, Any]] = []
    for call in fe_calls:
        src = call["srcNode"]
        c_verb = call.get("verb") or "ANY"
        c_syms = [call["fnName"]] if call.get("fnName") else None
        c_dtos = [d for d in (call.get("dtoTypes") or ()) if d]
        c_resp_dtos = [d for d in (call.get("responseDtoTypes") or ()) if d]
        c_bps = call.get("boundParams") or ()
        raw_u = call["raw"]
        rich_cands = rewrite_url_candidates_rich(
            raw_u,
            gateway_rewrites,
            strip,
            normalize_url,
            caller_repo=str(call.get("repo") or ""),
            caller_file=str(call.get("file") or ""),
        )
        exact_cands = [(u, lbl, hts) for u, lbl, hts, is_s in rich_cands if not is_s]
        stripped_cands = [(u, lbl, hts) for u, lbl, hts, is_s in rich_cands if is_s]
        matched_via: str | None = None
        exact: list[dict[str, Any]] = []
        for cand_norm, rw_label, rhints in exact_cands:
            hit_e = by_exact.get(cand_norm, [])
            if hit_e:
                exact = _narrow_by_hints(hit_e, rhints)
                matched_via = rw_label
                break
        if not exact:
            for cand_norm, rw_label, rhints in stripped_cands + exact_cands:
                pool_s = [
                    ep for ep in (list(by_exact.get(cand_norm, ())) + list(by_stripped.get(cand_norm, ())))
                    if prefix_families_compatible(raw_u, ep["normPath"], via_rewrite=rw_label)
                ]
                if pool_s:
                    narrowed_s = _narrow_by_hints(pool_s, rhints)
                    if len({_ep_repo_key(ep) for ep in narrowed_s}) == 1 or rhints:
                        exact = narrowed_s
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
                        if c_bps:
                            _merge_bound_params(e_rec, c_bps)
        else:
            shaped: list[dict[str, Any]] = []
            for cand_norm, rw_label, rhints in exact_cands:
                sh = [ep for ep in endpoints if url_shapes_match(cand_norm, ep["normPath"])]
                if sh:
                    shaped = _narrow_by_hints(sh, rhints)
                    matched_via = rw_label
                    break
            if not shaped:
                for cand_norm, rw_label, rhints in stripped_cands + exact_cands:
                    sh = [
                        ep for ep in endpoints
                        if (url_shapes_match(cand_norm, ep["normPath"]) or url_shapes_match(cand_norm, ep.get("strippedNormPath", ep["normPath"])))
                        and prefix_families_compatible(raw_u, ep["normPath"], via_rewrite=rw_label)
                    ]
                    if sh:
                        narrowed_sh = _narrow_by_hints(sh, rhints)
                        if len({_ep_repo_key(ep) for ep in narrowed_sh}) == 1 or rhints:
                            shaped = narrowed_sh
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
                        if c_bps:
                            _merge_bound_params(e_rec, c_bps)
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
                        "candidatesTried": [c for c, _, _, _ in rich_cands[:6]],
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
        "customControllerAnnotations": custom_ctrl_anns,
        "springContextPaths": spring_context_paths,
        "springJacksonWriteNumbersAsStrings": spring_jackson_wns,
        "routerMountPrefixes": dict(router_mount_prefixes),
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
        "customControllerAnnotations": inv.get("customControllerAnnotations", {}),
        "springContextPaths": inv.get("springContextPaths", {}),
        "springJacksonWriteNumbersAsStrings": inv.get("springJacksonWriteNumbersAsStrings", {}),
        "routerMountPrefixes": inv.get("routerMountPrefixes", {}),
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
