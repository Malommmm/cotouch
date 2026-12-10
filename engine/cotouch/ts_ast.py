"""Optional progressive `tree-sitter` AST backend (`pip install cotouch[ast]`) with 100% zero-dependency stdlib fallback.

When `tree-sitter` grammar wheels (or `tree-sitter-language-pack` / `tree-sitter-languages`) are present in the Python
environment, `cotouch` automatically upgrades Java, TypeScript/TSX/Vue-script, and Go parsing to full concrete syntax trees
(exact method/function spans, parameter & local-variable receiver call resolution, and Go struct field tags).
When absent—or when `COTOUCH_DISABLE_TREESITTER=1` is set—`cotouch` falls back cleanly to pure Python stdlib with 0 warnings.
"""
from __future__ import annotations

import os
import re
from typing import Any

_PARSER_CACHE: dict[str, Any] | None = None
_PROVIDER_NAME: str = "stdlib-fallback"

_VUE_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>([\s\S]*?)</script>", re.I)
_GO_JSON_TAG_RE = re.compile(r'\bjson:"([^",]+)')
_GO_GORM_COL_RE = re.compile(r'\bcolumn:([A-Za-z0-9_]+)')


def _init_parsers() -> tuple[dict[str, Any], str]:
    global _PARSER_CACHE, _PROVIDER_NAME
    if _PARSER_CACHE is not None:
        return _PARSER_CACHE, _PROVIDER_NAME
    if os.environ.get("COTOUCH_DISABLE_TREESITTER") == "1":
        return {}, "stdlib-fallback (disabled via env)"

    parsers: dict[str, Any] = {}
    provider = "stdlib-fallback"

    # Strategy 1: Official modular `tree-sitter` >= 0.21 + per-language grammar wheels
    try:
        import tree_sitter as ts  # type: ignore[import-not-found]

        def _make_official_parser(lang_capsule: Any) -> Any:
            try:
                lang_obj = ts.Language(lang_capsule)
            except TypeError:
                lang_obj = lang_capsule
            try:
                return ts.Parser(lang_obj)
            except TypeError:
                p = ts.Parser()
                p.set_language(lang_obj)
                return p

        try:
            import tree_sitter_java as ts_java  # type: ignore[import-not-found]
            parsers["java"] = _make_official_parser(ts_java.language())
        except Exception:
            pass
        try:
            import tree_sitter_typescript as ts_ts  # type: ignore[import-not-found]
            parsers["typescript"] = _make_official_parser(ts_ts.language_typescript())
            parsers["tsx"] = _make_official_parser(ts_ts.language_tsx())
        except Exception:
            pass
        try:
            import tree_sitter_go as ts_go  # type: ignore[import-not-found]
            parsers["go"] = _make_official_parser(ts_go.language())
        except Exception:
            pass
        if parsers:
            provider = "tree-sitter"
    except Exception:
        pass

    # Strategy 2: Community multi-grammar bundles (`tree_sitter_language_pack` or `tree_sitter_languages`)
    if len(parsers) < 4:
        for pkg_name in ("tree_sitter_language_pack", "tree_sitter_languages"):
            try:
                mod = __import__(pkg_name)
                get_p = getattr(mod, "get_parser", None)
                if not callable(get_p):
                    continue
                for lang_k in ("java", "typescript", "tsx", "go"):
                    if lang_k not in parsers:
                        try:
                            p_inst = get_p(lang_k)
                            if p_inst is not None:
                                parsers[lang_k] = p_inst
                        except Exception:
                            pass
                if parsers and provider == "stdlib-fallback":
                    provider = pkg_name.replace("_", "-")
            except Exception:
                pass

    _PARSER_CACHE = parsers
    _PROVIDER_NAME = provider
    return parsers, provider


def reset_ast_cache() -> None:
    """Clear memoized parser discovery (used in tests when toggling `COTOUCH_DISABLE_TREESITTER`)."""
    global _PARSER_CACHE, _PROVIDER_NAME
    _PARSER_CACHE = None
    _PROVIDER_NAME = "stdlib-fallback"


def ast_backend_status() -> dict[str, Any]:
    parsers, provider = _init_parsers()
    langs = sorted(parsers.keys())
    return {
        "available": bool(langs),
        "provider": provider if langs else "stdlib-fallback",
        "languages": langs,
        "signature": f"ts:{','.join(langs)}" if langs else "stdlib",
    }


def _node_text(src_bytes: bytes, node: Any) -> str:
    if node is None:
        return ""
    txt = getattr(node, "text", None)
    if isinstance(txt, (bytes, bytearray)):
        return txt.decode("utf-8", errors="replace")
    if isinstance(txt, str):
        return txt
    sb = int(getattr(node, "start_byte", 0))
    eb = int(getattr(node, "end_byte", 0))
    return src_bytes[sb:eb].decode("utf-8", errors="replace")


def _child_by_field(node: Any, field_name: str) -> Any:
    fn = getattr(node, "child_by_field_name", None)
    if callable(fn):
        res = fn(field_name)
        if res is not None:
            return res
    fields = getattr(node, "fields", None)
    if isinstance(fields, dict):
        return fields.get(field_name)
    return None


def _extract_simple_type_name(src_bytes: bytes, type_node: Any) -> str:
    if type_node is None:
        return ""
    nt = getattr(type_node, "type", "")
    if nt in ("type_identifier", "identifier"):
        return _node_text(src_bytes, type_node).strip()
    if nt == "generic_type":
        for ch in getattr(type_node, "children", ()):
            if getattr(ch, "type", "") in ("type_identifier", "scoped_type_identifier"):
                return _node_text(src_bytes, ch).rsplit(".", 1)[-1].strip()
    if nt == "scoped_type_identifier":
        return _node_text(src_bytes, type_node).rsplit(".", 1)[-1].strip()
    raw = _node_text(src_bytes, type_node).split("<", 1)[0].replace("[]", "").strip()
    return raw.rsplit(".", 1)[-1].strip()


def _walk_nodes(root_node: Any) -> list[Any]:
    out: list[Any] = []
    stack = [root_node]
    while stack:
        cur = stack.pop()
        if cur is None:
            continue
        out.append(cur)
        children = getattr(cur, "children", None) or ()
        for ch in reversed(children):
            stack.append(ch)
    return out


def enrich_java_with_ast(txt: str, stem: str, tree_root: Any = None) -> dict[str, Any] | None:
    """Use Java Tree-sitter AST to extract exact method spans and field/parameter/local receiver calls."""
    src_bytes = txt.encode("utf-8")
    root = tree_root
    if root is None:
        parsers, _ = _init_parsers()
        parser = parsers.get("java")
        if parser is None:
            return None
        try:
            root = parser.parse(src_bytes).root_node
        except Exception:
            return None

    field_vars: dict[str, str] = {}
    all_nodes = _walk_nodes(root)
    for nd in all_nodes:
        if getattr(nd, "type", "") == "field_declaration":
            tnode = _child_by_field(nd, "type")
            tname = _extract_simple_type_name(src_bytes, tnode)
            if not tname or not tname[:1].isupper() or tname == stem:
                continue
            for ch in getattr(nd, "children", ()):
                if getattr(ch, "type", "") == "variable_declarator":
                    nm_node = _child_by_field(ch, "name")
                    vname = _node_text(src_bytes, nm_node).strip()
                    if vname:
                        field_vars[vname] = tname

    methods: list[dict[str, Any]] = []
    fn_calls: dict[str, set[str]] = {}
    method_mapper_calls: dict[str, dict[str, set[str]]] = {}
    method_collab_calls: dict[str, dict[str, set[str]]] = {}
    all_mapper_calls: dict[str, set[str]] = {}
    all_collab_calls: dict[str, set[str]] = {}

    for nd in all_nodes:
        ntype = getattr(nd, "type", "")
        if ntype not in ("method_declaration", "constructor_declaration"):
            continue
        nm_node = _child_by_field(nd, "name")
        mname = _node_text(src_bytes, nm_node).strip()
        if not mname:
            continue
        sl = int(nd.start_point[0]) + 1
        el = int(nd.end_point[0]) + 1
        methods.append({"name": mname, "startLine": sl, "endLine": el})

        scoped_vars = dict(field_vars)
        used_syms: set[str] = fn_calls.setdefault(mname, set())
        sub_nodes = _walk_nodes(nd)
        for sub in sub_nodes:
            st = getattr(sub, "type", "")
            if st == "type_identifier":
                tsym = _node_text(src_bytes, sub).strip()
                if tsym and tsym != stem:
                    used_syms.add(tsym)
            elif st == "formal_parameter":
                pt = _extract_simple_type_name(src_bytes, _child_by_field(sub, "type"))
                pn = _node_text(src_bytes, _child_by_field(sub, "name")).strip()
                if pt and pn and pt[:1].isupper() and pt != stem:
                    scoped_vars[pn] = pt
                    used_syms.add(pt)
            elif st == "local_variable_declaration":
                lt = _extract_simple_type_name(src_bytes, _child_by_field(sub, "type"))
                if lt and lt[:1].isupper() and lt != stem:
                    used_syms.add(lt)
                    for ch in getattr(sub, "children", ()):
                        if getattr(ch, "type", "") == "variable_declarator":
                            ln_nm = _node_text(src_bytes, _child_by_field(ch, "name")).strip()
                            if ln_nm:
                                scoped_vars[ln_nm] = lt

        for sub in sub_nodes:
            if getattr(sub, "type", "") != "method_invocation":
                continue
            obj_node = _child_by_field(sub, "object")
            meth_node = _child_by_field(sub, "name")
            called_m = _node_text(src_bytes, meth_node).strip()
            if not called_m:
                continue
            obj_raw = _node_text(src_bytes, obj_node).strip() if obj_node is not None else ""
            if obj_raw.startswith("this."):
                obj_raw = obj_raw[5:]
            recv_type = scoped_vars.get(obj_raw, "")
            if not recv_type and obj_raw[:1].isupper() and "." not in obj_raw and obj_raw != stem:
                recv_type = obj_raw
            if recv_type:
                used_syms.add(recv_type)
                used_syms.add(called_m)
                if recv_type.endswith(("Mapper", "Repository", "Dao", "Repo")):
                    method_mapper_calls.setdefault(mname, {}).setdefault(recv_type, set()).add(called_m)
                    all_mapper_calls.setdefault(recv_type, set()).add(called_m)
                else:
                    method_collab_calls.setdefault(mname, {}).setdefault(recv_type, set()).add(called_m)
                    all_collab_calls.setdefault(recv_type, set()).add(called_m)

    return {
        "methods": methods[:160],
        "functions": list(dict.fromkeys(m["name"] for m in methods))[:160],
        "functionCalls": {k: sorted(v) for k, v in fn_calls.items()},
        "mapperCalls": {k: sorted(v) for k, v in all_mapper_calls.items()},
        "collabCalls": {k: sorted(v) for k, v in all_collab_calls.items()},
        "methodMapperCalls": {m: {k: sorted(v) for k, v in mp.items()} for m, mp in method_mapper_calls.items()},
        "methodCollabCalls": {m: {k: sorted(v) for k, v in cp.items()} for m, cp in method_collab_calls.items()},
    }


def enrich_ts_with_ast(txt: str, ext: str, tree_root: Any = None) -> dict[str, Any] | None:
    """Use TypeScript/TSX Tree-sitter AST (including Vue `<script>` blocks) for exact function spans & call footprints."""
    script_txt = txt
    line_offset = 0
    if ext == ".vue" and tree_root is None:
        m_sc = _VUE_SCRIPT_BLOCK_RE.search(txt)
        if not m_sc:
            return None
        script_txt = m_sc.group(1)
        line_offset = txt.count("\n", 0, m_sc.start(1))

    src_bytes = script_txt.encode("utf-8")
    root = tree_root
    if root is None:
        parsers, _ = _init_parsers()
        lang_key = "tsx" if ext in (".tsx", ".jsx") else "typescript"
        parser = parsers.get(lang_key) or parsers.get("typescript")
        if parser is None:
            return None
        try:
            root = parser.parse(src_bytes).root_node
        except Exception:
            return None

    spans: list[dict[str, Any]] = []
    fn_calls: dict[str, set[str]] = {}
    for nd in _walk_nodes(root):
        nt = getattr(nd, "type", "")
        fn_name = ""
        body_node = nd
        if nt in ("function_declaration", "method_definition"):
            fn_name = _node_text(src_bytes, _child_by_field(nd, "name")).strip()
        elif nt == "variable_declarator":
            val_node = _child_by_field(nd, "value")
            if val_node is not None and getattr(val_node, "type", "") in ("arrow_function", "function_expression"):
                fn_name = _node_text(src_bytes, _child_by_field(nd, "name")).strip()
                body_node = nd
        if not fn_name or fn_name == "constructor":
            continue
        sl = int(nd.start_point[0]) + 1 + line_offset
        el = int(nd.end_point[0]) + 1 + line_offset
        spans.append({"name": fn_name, "startLine": sl, "endLine": el})
        used = fn_calls.setdefault(fn_name, set())
        for sub in _walk_nodes(body_node):
            if getattr(sub, "type", "") in ("identifier", "type_identifier", "property_identifier"):
                id_txt = _node_text(src_bytes, sub).strip()
                if id_txt and id_txt != fn_name:
                    used.add(id_txt)

    return {
        "functions": list(dict.fromkeys(s["name"] for s in spans))[:160],
        "methodSpans": spans[:160],
        "functionCalls": {k: sorted(v) for k, v in fn_calls.items()},
    }


def enrich_go_with_ast(txt: str, camel_to_snake_fn: Any, tree_root: Any = None) -> dict[str, Any] | None:
    """Use Go Tree-sitter AST to extract function/method spans and struct field JSON/GORM column contracts."""
    src_bytes = txt.encode("utf-8")
    root = tree_root
    if root is None:
        parsers, _ = _init_parsers()
        parser = parsers.get("go")
        if parser is None:
            return None
        try:
            root = parser.parse(src_bytes).root_node
        except Exception:
            return None

    spans: list[dict[str, Any]] = []
    fn_calls: dict[str, set[str]] = {}
    fields: list[dict[str, Any]] = []
    seen_f: set[str] = set()

    for nd in _walk_nodes(root):
        nt = getattr(nd, "type", "")
        if nt in ("function_declaration", "method_declaration"):
            fn_name = _node_text(src_bytes, _child_by_field(nd, "name")).strip()
            if not fn_name:
                continue
            sl = int(nd.start_point[0]) + 1
            el = int(nd.end_point[0]) + 1
            spans.append({"name": fn_name, "startLine": sl, "endLine": el})
            used = fn_calls.setdefault(fn_name, set())
            for sub in _walk_nodes(nd):
                if getattr(sub, "type", "") in ("identifier", "field_identifier", "type_identifier"):
                    tok = _node_text(src_bytes, sub).strip()
                    if tok and tok != fn_name:
                        used.add(tok)
        elif nt == "type_spec":
            owner = _node_text(src_bytes, _child_by_field(nd, "name")).strip()
            t_body = _child_by_field(nd, "type")
            if owner and t_body is not None and getattr(t_body, "type", "") == "struct_type":
                for f_nd in _walk_nodes(t_body):
                    if getattr(f_nd, "type", "") != "field_declaration":
                        continue
                    fname = ""
                    ftag = ""
                    for ch in getattr(f_nd, "children", ()):
                        ct = getattr(ch, "type", "")
                        if ct == "field_identifier" and not fname:
                            fname = _node_text(src_bytes, ch).strip()
                        elif ct in ("raw_string_literal", "interpreted_string_literal"):
                            ftag = _node_text(src_bytes, ch).strip("`\"'")
                    if fname and f"{owner}.{fname}" not in seen_f:
                        seen_f.add(f"{owner}.{fname}")
                        gm = _GO_GORM_COL_RE.search(ftag)
                        jm = _GO_JSON_TAG_RE.search(ftag)
                        col = (gm.group(1) if gm else (jm.group(1) if (jm and jm.group(1) != "-") else camel_to_snake_fn(fname))).lower()
                        fields.append({"name": jm.group(1) if (jm and jm.group(1) != "-") else fname, "column": col, "persisted": True, "type": "go", "owner": owner})

    return {
        "functions": list(dict.fromkeys(s["name"] for s in spans))[:160],
        "methodSpans": spans[:160],
        "functionCalls": {k: sorted(v) for k, v in fn_calls.items()},
        "fields": fields[:80],
    }
