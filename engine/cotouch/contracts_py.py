"""Python (FastAPI/Django/Flask/SQLAlchemy/Pydantic) contract analyzer."""
from __future__ import annotations

import ast
import collections
import re
from pathlib import Path
from typing import Any

from .channels import (
    extract_python_channels_and_spans,
)
from .contracts_common import (
    _extract_tables_from_sql_snippet,
    camel_to_snake,
    unwrap_dto_type_names,
)

_PY_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*:", re.M)


_PY_TABLENAME_RE = re.compile(r'^\s*__tablename__\s*=\s*["\']([A-Za-z0-9_]+)["\']', re.M)


_PY_FIELD_RE = re.compile(r"^\s+([a-zA-Z_]\w*)\s*(?::\s*([A-Za-z_][\w.\[\], |]*))?\s*(?:=\s*(?:Column|mapped_column|Field)\b.*)?$", re.M)


_PY_FROM_IMPORT_RE = re.compile(r"^\s*from\s+([\w.]+)\s+import\s+([^\n#]+)", re.M)


_PY_WRITE_RE = re.compile(r"\b(?:session|db)\s*\.\s*(?:add|add_all|delete|execute)\s*\(|\b(?:insert|update|delete)\s*\(\s*([A-Z]\w*)")


_PY_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}


_PY_ENTITY_BASES = {"Model", "DeclarativeBase", "Base", "SQLModel", "Document"}


_PY_VO_BASES = {"BaseModel", "RootModel", "TypedDict", "Schema", "ModelSchema", "Serializer", "ModelSerializer"}


_PY_VO_SUFFIXES = ("Schema", "Request", "Response", "DTO", "Dto", "VO", "Payload", "In", "Out", "Create", "Update")


_PY_DJANGO_PATH_PARAM_RE = re.compile(r"<(?:[A-Za-z_]\w*:)?([A-Za-z_]\w*)>")

_PY_AUTH_EXEMPT_DECOS = frozenset({
    "allowany", "public", "anonymous", "loginexempt", "authexempt", "noauth",
})


def _extract_py_decorator_auth_guards(decorator_list: list[ast.expr]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for dec in decorator_list:
        dec_expr = dec.func if isinstance(dec, ast.Call) else dec
        raw_name = _ast_name(dec_expr)
        if not raw_name:
            continue
        simple = raw_name.rsplit(".", 1)[-1]
        norm = simple.replace("_", "").lower()
        if norm in _PY_AUTH_EXEMPT_DECOS:
            if simple not in seen:
                seen.add(simple)
                out.append({"name": simple, "args": {}})
        elif simple == "permission_classes" and isinstance(dec, ast.Call) and dec.args:
            arg0 = dec.args[0]
            if isinstance(arg0, (ast.List, ast.Tuple, ast.Set)) and arg0.elts:
                elt_names = [_ast_name(el).rsplit(".", 1)[-1] for el in arg0.elts]
                if elt_names and all(en == "AllowAny" for en in elt_names):
                    if "AllowAny" not in seen:
                        seen.add("AllowAny")
                        out.append({"name": "AllowAny", "args": {"source": "permission_classes"}})
        elif simple == "authentication_classes" and isinstance(dec, ast.Call) and dec.args:
            arg0 = dec.args[0]
            if isinstance(arg0, (ast.List, ast.Tuple, ast.Set)) and len(arg0.elts) == 0:
                if "authentication_classes" not in seen:
                    seen.add("authentication_classes")
                    out.append({"name": "authentication_classes", "args": {"empty": "true"}})
    return out


def _extract_py_class_auth_guards(cls_node: ast.ClassDef) -> list[dict[str, Any]]:
    out = _extract_py_decorator_auth_guards(cls_node.decorator_list)
    seen = {g["name"] for g in out}
    for stmt in cls_node.body:
        val_node: ast.expr | None = None
        tgt_names: list[str] = []
        if isinstance(stmt, ast.Assign):
            val_node = stmt.value
            tgt_names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            val_node = stmt.value
            tgt_names = [stmt.target.id]
        if val_node is None or not tgt_names:
            continue
        if "permission_classes" in tgt_names and isinstance(val_node, (ast.List, ast.Tuple, ast.Set)) and val_node.elts:
            elt_names = [_ast_name(el).rsplit(".", 1)[-1] for el in val_node.elts]
            if elt_names and all(en == "AllowAny" for en in elt_names) and "AllowAny" not in seen:
                seen.add("AllowAny")
                out.append({"name": "AllowAny", "args": {"source": "permission_classes"}})
        elif "authentication_classes" in tgt_names and isinstance(val_node, (ast.List, ast.Tuple, ast.Set)) and len(val_node.elts) == 0:
            if "authentication_classes" not in seen:
                seen.add("authentication_classes")
                out.append({"name": "authentication_classes", "args": {"empty": "true"}})
    return out


def _merge_py_guard_annots(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for grp in groups:
        for g in grp:
            nm = str(g.get("name") or "")
            if nm and nm not in seen:
                seen.add(nm)
                merged.append(g)
    return merged


def _ast_const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _ast_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        lhs = _ast_name(node.value)
        return f"{lhs}.{node.attr}" if lhs else node.attr
    if isinstance(node, ast.Subscript):
        return _ast_name(node.value)
    return ""


def _resolve_py_relative_module(rel: str, level: int, mod: str | None) -> str:
    clean_rel = rel.split(":", 1)[1] if (":" in rel and not Path(rel).drive) else rel
    parts = list(Path(clean_rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        pkg = parts[:-1]
    else:
        pkg = parts[:-1]
    up = max(0, level - 1)
    base = pkg[: max(0, len(pkg) - up)]
    if mod:
        base.extend(mod.split("."))
    return ".".join(base)


_PY_SCALAR_ANNO_TYPES = frozenset({
    "int", "float", "bool", "str", "Decimal", "UUID", "date", "datetime", "time",
})


def _extract_py_query_params(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, route_path: str) -> list[str]:
    """Extract FastAPI Query(...) and typed scalar query parameters from an endpoint signature."""
    path_params = set(re.findall(r"\{([A-Za-z_]\w*)\}", route_path or ""))
    args_all = list(fn_node.args.args) + list(fn_node.args.kwonlyargs)
    # Match defaults aligned to positional args + kw_defaults for kwonlyargs
    pos_defaults = [None] * (len(fn_node.args.args) - len(fn_node.args.defaults)) + list(fn_node.args.defaults)
    defaults_all = pos_defaults + list(fn_node.args.kw_defaults)
    qparams: list[str] = []
    for arg_n, def_n in zip(args_all, defaults_all):
        aname = arg_n.arg
        if aname in ("self", "cls") or aname in path_params:
            continue
        is_explicit_query = False
        is_depends_or_body = False
        if isinstance(def_n, ast.Call):
            dfn = _ast_name(def_n.func).rsplit(".", 1)[-1]
            if dfn == "Query":
                is_explicit_query = True
            elif dfn in ("Body", "Path", "Header", "Cookie", "File", "UploadFile", "Form", "Depends", "Security"):
                is_depends_or_body = True
        if is_depends_or_body:
            continue
        ann_str = ast.unparse(arg_n.annotation) if (arg_n.annotation is not None and hasattr(ast, "unparse")) else ""
        if not is_explicit_query:
            if not ann_str:
                continue
            if "Query(" in ann_str:
                is_explicit_query = True
            elif any(x in ann_str for x in ("Body(", "Path(", "Header(", "Cookie(", "Depends(", "Request", "Response", "Session", "BackgroundTasks")):
                continue
            else:
                # Check if annotation is a scalar type (e.g. `int`, `Optional[int]`, `int | None`, `str`)
                toks = set(re.findall(r"\b([A-Za-z_]\w*)\b", ann_str)) - {"Optional", "Union", "Annotated", "None", "Literal"}
                if not toks or not (toks <= _PY_SCALAR_ANNO_TYPES):
                    continue
        if aname not in qparams:
            qparams.append(aname)
    return qparams


def _py_ast_scalar(node: ast.AST | None, scalar_consts: dict[str, int | float | bool | str]) -> tuple[bool, int | float | bool | str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool, str)):
        return True, node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        if isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool):
            return True, -node.operand.value
    if isinstance(node, ast.Name) and node.id in scalar_consts:
        return True, scalar_consts[node.id]
    return False, ""


def _py_ast_literal_seq(node: ast.AST | None, scalar_consts: dict[str, int | float | bool | str]) -> list[int | float | bool | str] | None:
    if not isinstance(node, (ast.List, ast.Tuple, ast.Set)) or not node.elts:
        return None
    vals: list[int | float | bool | str] = []
    for el in node.elts:
        ok, v = _py_ast_scalar(el, scalar_consts)
        if not ok:
            return None
        vals.append(v)
    return vals


def _extract_py_method_predicates(tree: ast.Module) -> dict[str, list[dict[str, Any]]]:
    """Extract SQLAlchemy & Django ORM filter/exclude literal predicates and dynamicBindings per Python function."""
    mod_scalars: dict[str, int | float | bool | str] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            ok, v = _py_ast_scalar(stmt.value, mod_scalars)
            if ok:
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        mod_scalars[tgt.id] = v
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            ok, v = _py_ast_scalar(stmt.value, mod_scalars)
            if ok:
                mod_scalars[stmt.target.id] = v

    out: dict[str, list[dict[str, Any]]] = {}

    def _chain_model_name(expr: ast.AST | None) -> str:
        cur = expr
        while isinstance(cur, ast.Call):
            fn = _ast_name(cur.func)
            if ".objects." in fn:
                return fn.split(".objects.", 1)[0].rsplit(".", 1)[-1]
            if fn.rsplit(".", 1)[-1] in ("query", "select") and cur.args:
                a0 = _ast_name(cur.args[0]).rsplit(".", 1)[-1]
                if a0 and a0[:1].isupper():
                    return a0
            if isinstance(cur.func, ast.Attribute):
                cur = cur.func.value
            else:
                break
        if isinstance(cur, ast.Attribute) and cur.attr == "objects":
            nm = _ast_name(cur.value).rsplit(".", 1)[-1]
            if nm and nm[:1].isupper():
                return nm
        return ""

    def _analyze_fn(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, qual_name: str) -> None:
        loc_scalars = dict(mod_scalars)
        preds: list[dict[str, Any]] = []
        dyn_by_entity: dict[str, set[str]] = collections.defaultdict(set)

        def _inspect_expr(expr: ast.AST | None, in_cond: bool) -> None:
            if expr is None:
                return
            if isinstance(expr, ast.IfExp):
                _inspect_expr(expr.test, in_cond)
                _inspect_expr(expr.body, True)
                _inspect_expr(expr.orelse, True)
                return
            if isinstance(expr, ast.Call):
                cname = _ast_name(expr.func)
                csimple = cname.rsplit(".", 1)[-1]
                if isinstance(expr.func, ast.Attribute):
                    _inspect_expr(expr.func.value, in_cond)
                if csimple in ("filter", "where"):
                    for a in expr.args:
                        _handle_sa_criterion(a, in_cond)
                    for kw in expr.keywords:
                        _handle_django_kw(kw, "eq", _chain_model_name(expr), in_cond)
                elif csimple == "filter_by":
                    ent_fb = _chain_model_name(expr)
                    for kw in expr.keywords:
                        _handle_django_kw(kw, "eq", ent_fb, in_cond)
                elif csimple == "exclude":
                    ent_ex = _chain_model_name(expr)
                    for kw in expr.keywords:
                        _handle_django_kw(kw, "ne", ent_ex, in_cond)
                else:
                    for a in expr.args:
                        _inspect_expr(a, in_cond)
                    for kw in expr.keywords:
                        _inspect_expr(kw.value, in_cond)
                return
            for child in ast.iter_child_nodes(expr):
                if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    _inspect_expr(child, in_cond)

        def _handle_django_kw(kw: ast.keyword, base_op: str, ent_nm: str, in_cond: bool) -> None:
            if not kw.arg:
                return
            raw_k = kw.arg
            if raw_k.endswith("__in"):
                fld = raw_k[:-4]
                op = "not_in" if base_op == "ne" else "in"
                vals = _py_ast_literal_seq(kw.value, loc_scalars)
                if vals is not None:
                    preds.append({
                        "field": fld,
                        "op": op,
                        "values": vals,
                        "entity": ent_nm,
                        "dynamicBindings": [],
                        "conditional": in_cond,
                        "source": "py_orm",
                    })
                else:
                    dyn_by_entity[ent_nm].add(fld)
            else:
                if "__" in raw_k:
                    if raw_k.endswith("__exact"):
                        fld = raw_k[:-7]
                    else:
                        return
                else:
                    fld = raw_k
                ok, val = _py_ast_scalar(kw.value, loc_scalars)
                if ok:
                    preds.append({
                        "field": fld,
                        "op": base_op,
                        "values": [val],
                        "entity": ent_nm,
                        "dynamicBindings": [],
                        "conditional": in_cond,
                        "source": "py_orm",
                    })
                else:
                    dyn_by_entity[ent_nm].add(fld)

        def _handle_sa_criterion(crit: ast.AST, in_cond: bool) -> None:
            if isinstance(crit, ast.Compare) and len(crit.ops) == 1 and len(crit.comparators) == 1:
                op_node = crit.ops[0]
                if not isinstance(op_node, (ast.Eq, ast.NotEq)):
                    return
                op_s = "eq" if isinstance(op_node, ast.Eq) else "ne"
                left, right = crit.left, crit.comparators[0]
                attr_side = None
                val_side = None
                if isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name) and left.value.id[:1].isupper():
                    attr_side, val_side = left, right
                elif isinstance(right, ast.Attribute) and isinstance(right.value, ast.Name) and right.value.id[:1].isupper():
                    attr_side, val_side = right, left
                if attr_side is None:
                    return
                ent_nm = attr_side.value.id  # type: ignore[union-attr]
                fld_nm = attr_side.attr
                ok, val = _py_ast_scalar(val_side, loc_scalars)
                if ok:
                    preds.append({
                        "field": fld_nm,
                        "op": op_s,
                        "values": [val],
                        "entity": ent_nm,
                        "dynamicBindings": [],
                        "conditional": in_cond,
                        "source": "py_orm",
                    })
                else:
                    dyn_by_entity[ent_nm].add(fld_nm)
            elif isinstance(crit, ast.UnaryOp) and isinstance(crit.op, ast.Invert) and isinstance(crit.operand, ast.Call):
                _handle_sa_in_call(crit.operand, "not_in", in_cond)
            elif isinstance(crit, ast.Call):
                fn_c = _ast_name(crit.func)
                if fn_c.endswith(".in_"):
                    _handle_sa_in_call(crit, "in", in_cond)
                elif fn_c.endswith(".not_in"):
                    _handle_sa_in_call(crit, "not_in", in_cond)
                elif fn_c.rsplit(".", 1)[-1] in ("and_", "or_"):
                    sub_cond = in_cond or fn_c.rsplit(".", 1)[-1] == "or_"
                    for a in crit.args:
                        _handle_sa_criterion(a, sub_cond)

        def _handle_sa_in_call(call_n: ast.Call, op_s: str, in_cond: bool) -> None:
            if not isinstance(call_n.func, ast.Attribute):
                return
            recv = call_n.func.value
            if not (isinstance(recv, ast.Attribute) and isinstance(recv.value, ast.Name) and recv.value.id[:1].isupper()):
                return
            ent_nm = recv.value.id
            fld_nm = recv.attr
            vals = _py_ast_literal_seq(call_n.args[0], loc_scalars) if call_n.args else None
            if vals is not None:
                preds.append({
                    "field": fld_nm,
                    "op": op_s,
                    "values": vals,
                    "entity": ent_nm,
                    "dynamicBindings": [],
                    "conditional": in_cond,
                    "source": "py_orm",
                })
            else:
                dyn_by_entity[ent_nm].add(fld_nm)

        def _walk_stmts(stmts: list[ast.stmt], in_cond: bool) -> None:
            for st in stmts:
                if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if isinstance(st, ast.If):
                    _inspect_expr(st.test, in_cond)
                    _walk_stmts(st.body, True)
                    _walk_stmts(st.orelse, True)
                elif isinstance(st, ast.Try):
                    _walk_stmts(st.body, in_cond)
                    for h in st.handlers:
                        _walk_stmts(h.body, True)
                    _walk_stmts(st.orelse, True)
                    _walk_stmts(st.finalbody, in_cond)
                elif isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
                    _walk_stmts(st.body, True)
                    _walk_stmts(st.orelse, True)
                elif isinstance(st, ast.With):
                    for item in st.items:
                        _inspect_expr(item.context_expr, in_cond)
                    _walk_stmts(st.body, in_cond)
                else:
                    if not in_cond:
                        if isinstance(st, ast.Assign):
                            ok, v = _py_ast_scalar(st.value, loc_scalars)
                            if ok:
                                for tgt in st.targets:
                                    if isinstance(tgt, ast.Name):
                                        loc_scalars[tgt.id] = v
                        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
                            ok, v = _py_ast_scalar(st.value, loc_scalars)
                            if ok:
                                loc_scalars[st.target.id] = v
                    _inspect_expr(st, in_cond)

        _walk_stmts(fn_node.body, False)
        if preds:
            for pr in preds:
                ent_k = str(pr.get("entity") or "")
                dyn_f = set(dyn_by_entity.get(ent_k, ())) | set(dyn_by_entity.get("", ()))
                pr["dynamicBindings"] = sorted(dyn_f)
            out[fn_node.name] = preds[:40]
            if qual_name and qual_name != fn_node.name:
                out[qual_name] = preds[:40]

    for top_s in tree.body:
        if isinstance(top_s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _analyze_fn(top_s, top_s.name)
        elif isinstance(top_s, ast.ClassDef):
            for sub_s in top_s.body:
                if isinstance(sub_s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _analyze_fn(sub_s, f"{top_s.name}.{sub_s.name}")

    return out


def _analyze_python_regex_fallback(txt: str, rel: str, has_routes: bool = False) -> dict[str, Any]:
    tables = [m.lower() for m in _PY_TABLENAME_RE.findall(txt)]
    classes = [(m.group(1), m.group(2) or "") for m in _PY_CLASS_RE.finditer(txt)]
    role = "controller" if has_routes else ("entity" if tables else "service")
    for cname, bases in classes:
        if not has_routes and (any(x in bases for x in ("BaseModel", "TypedDict", "Schema")) or cname.endswith(_PY_VO_SUFFIXES)):
            role = "vo"
            break
    fields: list[dict[str, Any]] = []
    if role in ("entity", "vo"):
        seen: set[str] = set()
        for fm in _PY_FIELD_RE.finditer(txt):
            fn = fm.group(1)
            if not fn.startswith("_") and fn not in ("model_config", "Config", "Meta", "objects") and fn not in seen:
                seen.add(fn)
                fields.append({"name": fn, "column": camel_to_snake(fn), "persisted": True, "type": (fm.group(2) or "")[:50]})
    imports = [m.group(1) for m in _PY_FROM_IMPORT_RE.finditer(txt)]
    has_writes = bool(_PY_WRITE_RE.search(txt))
    return {
        "file": rel, "role": role, "tables": tables, "classTables": {}, "fields": fields[:60], "imports": imports,
        "importedBindings": [], "functions": [], "methodSpans": [], "functionCalls": {}, "usedNames": [],
        "classes": [c[0] for c in classes], "hasWrites": has_writes, "hasReads": False,
        "writeSymbols": [], "readSymbols": [], "rawSqlWriteTables": [], "rawSqlReadTables": [],
        "eventsPub": [], "eventsSub": [], "cachesRead": [], "cachesEvict": [], "locks": [],
        "permsCheck": [], "configsRead": [],
        "authExemptSymbols": {},
        "endpoints": [], "parser": "heuristic",
    }


def analyze_python_file(txt: str, rel: str, has_routes: bool = False) -> dict[str, Any]:
    try:
        tree = ast.parse(txt)
    except SyntaxError:
        return _analyze_python_regex_fallback(txt, rel, has_routes=has_routes)

    router_prefixes: dict[str, str] = {}
    router_includes: list[dict[str, str]] = []
    default_prefix = ""
    endpoints: list[dict[str, Any]] = []
    tables: list[str] = []
    fields: list[dict[str, Any]] = []
    seen_fields: set[str] = set()
    imports: set[str] = set()
    imported_bindings: list[dict[str, Any]] = []
    symbol_modules: dict[str, str] = {}
    classes: list[str] = []
    functions: list[str] = []
    function_calls: dict[str, list[str]] = {}
    used_names: set[str] = set()
    raw_sql_writes: set[str] = set()
    raw_sql_reads: set[str] = set()
    has_entity_cls = False
    has_vo_cls = False
    has_writes = False
    has_reads = False
    write_symbols: set[str] = set()
    read_symbols: set[str] = set()
    stem = Path(rel).stem

    # Pass 1: top-level imports, router prefixes, usage identifiers
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used_names.add(node.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
                loc = alias.asname or alias.name.rsplit(".", 1)[-1]
                symbol_modules[loc] = alias.name
                imported_bindings.append({"module": alias.name, "symbol": "*", "local": loc, "isConst": False})
        elif isinstance(node, ast.ImportFrom):
            mod_name = (
                _resolve_py_relative_module(rel, node.level, node.module)
                if node.level and node.level > 0
                else (node.module or "")
            )
            if mod_name:
                imports.add(mod_name)
            for alias in node.names:
                if alias.name == "*":
                    if mod_name:
                        imported_bindings.append({"module": mod_name, "symbol": "*", "local": "*", "isConst": False})
                    continue
                full_sym = f"{mod_name}.{alias.name}" if mod_name else alias.name
                imports.add(full_sym)
                loc = alias.asname or alias.name
                symbol_modules[loc] = mod_name or alias.name
                is_const = bool(re.fullmatch(r"__[a-zA-Z0-9_]+__|[A-Z][A-Z0-9_]+", alias.name))
                imported_bindings.append({"module": mod_name, "symbol": alias.name, "local": loc, "isConst": is_const})
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            fn_name = _ast_name(node.value.func).rsplit(".", 1)[-1]
            if fn_name in ("APIRouter", "Blueprint"):
                pref = ""
                for kw in node.value.keywords:
                    if kw.arg in ("prefix", "url_prefix"):
                        pref = _ast_const_str(kw.value) or ""
                if not pref and fn_name == "Blueprint" and len(node.value.args) >= 3:
                    pref = _ast_const_str(node.value.args[2]) or ""
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        router_prefixes[tgt.id] = pref
                        if not default_prefix and pref:
                            default_prefix = pref

    # Pass 2: classes (ORM entities + DTO/Pydantic/dataclass schemas) & route decorators
    class_tables: dict[str, str] = {}
    class_auth_guards: dict[str, list[dict[str, Any]]] = {}
    auth_exempt_symbols: dict[str, list[dict[str, Any]]] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes.append(node.name)
            cls_guards = _extract_py_class_auth_guards(node)
            if cls_guards:
                class_auth_guards[node.name] = cls_guards
                auth_exempt_symbols[node.name] = cls_guards
            base_simples = {_ast_name(b).rsplit(".", 1)[-1] for b in node.bases}
            decos = {_ast_name(d.func if isinstance(d, ast.Call) else d).rsplit(".", 1)[-1] for d in node.decorator_list}
            sqlmodel_table = any(
                kw.arg == "table" and isinstance(kw.value, ast.Constant) and kw.value.value is True
                for kw in node.keywords
            )
            explicit_tbl: str | None = None
            meta_tbl: str | None = None
            cls_fields: list[dict[str, Any]] = []
            has_orm_cols = False
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for tgt in stmt.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == "__tablename__":
                            explicit_tbl = (_ast_const_str(stmt.value) or "").lower() or None
                        elif isinstance(tgt, ast.Name) and not tgt.id.startswith("_") and tgt.id not in ("model_config", "objects"):
                            col_override = None
                            if isinstance(stmt.value, ast.Call):
                                cfn = _ast_name(stmt.value.func).rsplit(".", 1)[-1]
                                if cfn in ("Column", "mapped_column") or cfn.endswith("Field"):
                                    has_orm_cols = True
                                    if cfn in ("Column", "mapped_column") and stmt.value.args:
                                        s0 = _ast_const_str(stmt.value.args[0])
                                        if s0:
                                            col_override = s0.lower()
                                    for kw in stmt.value.keywords:
                                        if kw.arg == "db_column":
                                            s_db = _ast_const_str(kw.value)
                                            if s_db:
                                                col_override = s_db.lower()
                            cls_fields.append({
                                "name": tgt.id,
                                "column": col_override or camel_to_snake(tgt.id),
                                "persisted": True,
                                "type": "",
                                "owner": node.name,
                            })
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    fn = stmt.target.id
                    if not fn.startswith("_") and fn not in ("model_config",):
                        col_override = None
                        json_alias: str | None = None
                        has_default = stmt.value is not None
                        if isinstance(stmt.value, ast.Call):
                            cfn = _ast_name(stmt.value.func).rsplit(".", 1)[-1]
                            if cfn in ("Column", "mapped_column") and stmt.value.args:
                                s0 = _ast_const_str(stmt.value.args[0])
                                if s0:
                                    col_override = s0.lower()
                            elif cfn == "Field":
                                has_pos_default = bool(
                                    stmt.value.args
                                    and not (isinstance(stmt.value.args[0], ast.Constant) and stmt.value.args[0].value is Ellipsis)
                                )
                                has_kw_default = any(kw.arg in ("default", "default_factory") for kw in stmt.value.keywords)
                                has_default = has_pos_default or has_kw_default
                                for kw in stmt.value.keywords:
                                    if kw.arg in ("alias", "serialization_alias", "validation_alias"):
                                        al = _ast_const_str(kw.value)
                                        if al:
                                            json_alias = al
                        t_str = ast.unparse(stmt.annotation)[:50] if hasattr(ast, "unparse") else ""
                        is_nullable = "None" in t_str or "Optional" in t_str
                        f_entry: dict[str, Any] = {
                            "name": fn,
                            "column": col_override or camel_to_snake(fn),
                            "persisted": True,
                            "type": t_str,
                            "owner": node.name,
                        }
                        if json_alias and json_alias != fn:
                            f_entry["jsonName"] = json_alias
                        if not has_default and not is_nullable:
                            f_entry["required"] = True
                        py_refs = unwrap_dto_type_names(t_str)
                        if py_refs:
                            f_entry["refTypes"] = py_refs
                        if "list[" in t_str.lower() or "sequence[" in t_str.lower() or "set[" in t_str.lower():
                            f_entry["isArray"] = True
                        cls_fields.append(f_entry)
                elif isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
                    for mstmt in stmt.body:
                        if isinstance(mstmt, ast.Assign):
                            for mtgt in mstmt.targets:
                                if isinstance(mtgt, ast.Name) and mtgt.id == "db_table":
                                    meta_tbl = (_ast_const_str(mstmt.value) or "").lower() or None

            is_django_or_orm_model = ("Model" in base_simples and "BaseModel" not in base_simples and "RootModel" not in base_simples)
            is_entity = bool(
                explicit_tbl or meta_tbl or sqlmodel_table
                or (base_simples & {"DeclarativeBase", "Base"} and has_orm_cols)
                or (is_django_or_orm_model and (has_orm_cols or meta_tbl))
            )
            is_vo = (not is_entity) and bool(
                (base_simples & _PY_VO_BASES) or ("dataclass" in decos) or node.name.endswith(_PY_VO_SUFFIXES)
            )
            if is_entity:
                has_entity_cls = True
                tname = explicit_tbl or meta_tbl or camel_to_snake(re.sub(r"(?:Model|Entity|DO|PO)$", "", node.name) or node.name)
                if tname:
                    class_tables[node.name] = tname
                    if tname not in tables:
                        tables.append(tname)
            elif is_vo:
                has_vo_cls = True

            if is_entity or is_vo:
                for cf in cls_fields:
                    if cf["name"] not in seen_fields:
                        seen_fields.add(cf["name"])
                        fields.append(cf)

    py_ch = extract_python_channels_and_spans(tree, rel)
    functions = [s["qualName"] for s in py_ch["methodSpans"]]
    function_calls = py_ch["functionCalls"]

    # Track local variable -> ModelClass bindings so `session.add(db_item)` / `session.delete(item)` resolve exact writeSymbols
    var_model_types: dict[str, set[str]] = collections.defaultdict(set)

    def _record_py_var_type(vname: str, expr: ast.AST | None) -> None:
        if not vname or expr is None:
            return
        if isinstance(expr, ast.Call):
            fn_s = _ast_name(expr.func)
            parts = fn_s.split(".")
            if parts and parts[0][:1].isupper():
                var_model_types[vname].add(parts[0])
            elif len(parts) >= 2 and parts[-2][:1].isupper():
                var_model_types[vname].add(parts[-2])
            elif parts and parts[-1] in ("get", "scalar", "scalars", "first", "one", "one_or_none") and expr.args:
                for a0 in expr.args[:1]:
                    for sub_a in ast.walk(a0):
                        if isinstance(sub_a, ast.Name) and sub_a.id[:1].isupper():
                            var_model_types[vname].add(sub_a.id)

    for vnode in ast.walk(tree):
        if isinstance(vnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg_n in list(vnode.args.args) + list(vnode.args.kwonlyargs):
                if arg_n.annotation is not None and hasattr(ast, "unparse"):
                    for dt in unwrap_dto_type_names(ast.unparse(arg_n.annotation)):
                        if dt[:1].isupper():
                            var_model_types[arg_n.arg].add(dt)
        elif isinstance(vnode, ast.Assign):
            for tgt in vnode.targets:
                if isinstance(tgt, ast.Name):
                    _record_py_var_type(tgt.id, vnode.value)
        elif isinstance(vnode, ast.AnnAssign) and isinstance(vnode.target, ast.Name):
            if vnode.annotation is not None and hasattr(ast, "unparse"):
                for dt in unwrap_dto_type_names(ast.unparse(vnode.annotation)):
                    if dt[:1].isupper():
                        var_model_types[vnode.target.id].add(dt)
            _record_py_var_type(vnode.target.id, vnode.value)

    # Pass 3: route decorators (FastAPI / Flask / Ninja) & Django path(...) + ORM & raw SQL read/write calls
    parent_class_by_fn: dict[int, str] = {}
    for cls_n in tree.body:
        if isinstance(cls_n, ast.ClassDef):
            for sub_n in ast.walk(cls_n):
                if isinstance(sub_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    parent_class_by_fn[id(sub_n)] = cls_n.name
        elif isinstance(cls_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_g = _extract_py_decorator_auth_guards(cls_n.decorator_list)
            if fn_g:
                auth_exempt_symbols[cls_n.name] = fn_g

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_guards = _extract_py_decorator_auth_guards(node.decorator_list)
            cls_guards = class_auth_guards.get(parent_class_by_fn.get(id(node), ""), [])
            ep_guards = _merge_py_guard_annots(cls_guards, fn_guards)
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                dname = _ast_name(dec.func)
                if "." not in dname:
                    continue
                recv, attr = dname.rsplit(".", 1)
                attr_l = attr.lower()
                pref = router_prefixes.get(recv, default_prefix)
                raw_p = _ast_const_str(dec.args[0]) if dec.args else None
                if raw_p is None:
                    for kw in dec.keywords:
                        if kw.arg in ("path", "rule"):
                            raw_p = _ast_const_str(kw.value)
                if attr_l in _PY_HTTP_METHODS and raw_p is not None:
                    full_p = "/" + "/".join(p.strip("/") for p in (pref, raw_p) if p.strip("/"))
                    resp_types: list[str] = []
                    for kw in dec.keywords:
                        if kw.arg == "response_model" and hasattr(ast, "unparse"):
                            resp_types.extend(unwrap_dto_type_names(ast.unparse(kw.value)))
                    if not resp_types and node.returns is not None and hasattr(ast, "unparse"):
                        resp_types.extend(unwrap_dto_type_names(ast.unparse(node.returns)))
                    req_types: list[str] = []
                    for arg_n in list(node.args.args) + list(node.args.kwonlyargs):
                        if arg_n.annotation is not None and hasattr(ast, "unparse"):
                            for dt in unwrap_dto_type_names(ast.unparse(arg_n.annotation)):
                                if dt not in req_types:
                                    req_types.append(dt)
                    qparams = _extract_py_query_params(node, full_p)
                    ep_obj: dict[str, Any] = {
                        "method": attr_l.upper(), "path": full_p, "controller": stem,
                        "handler": node.name, "file": rel, "parser": "ast",
                        "routerVar": recv,
                    }
                    if resp_types:
                        ep_obj["responseTypes"] = list(dict.fromkeys(resp_types))
                    if req_types:
                        ep_obj["requestTypes"] = req_types
                        ep_obj["bodyTypes"] = req_types
                    if qparams:
                        ep_obj["queryParams"] = qparams
                    if ep_guards:
                        ep_obj["guardAnnotations"] = ep_guards
                        ep_obj["authExempt"] = True
                    endpoints.append(ep_obj)
                elif attr_l == "route" and raw_p is not None:
                    methods = ["GET"]
                    for kw in dec.keywords:
                        if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                            ms = [(_ast_const_str(el) or "").upper() for el in kw.value.elts]
                            methods = [m for m in ms if m] or ["GET"]
                    full_p = "/" + "/".join(p.strip("/") for p in (pref, raw_p) if p.strip("/"))
                    for mth in methods:
                        ep_r: dict[str, Any] = {
                            "method": mth, "path": full_p, "controller": stem,
                            "handler": node.name, "file": rel, "parser": "ast", "routerVar": recv,
                        }
                        if ep_guards:
                            ep_r["guardAnnotations"] = ep_guards
                            ep_r["authExempt"] = True
                        endpoints.append(ep_r)
        elif isinstance(node, ast.Call):
            cname = _ast_name(node.func)
            csimple = cname.rsplit(".", 1)[-1]
            # FastAPI `app.include_router(sub_router, prefix="/risk/v2")` / Flask `app.register_blueprint(bp, url_prefix=...)`
            if csimple in ("include_router", "register_blueprint") and node.args:
                parent_v = cname.rsplit(".", 1)[0] if "." in cname else ""
                tgt_expr = _ast_name(node.args[0])
                inc_pref = ""
                for kw in node.keywords:
                    if kw.arg in ("prefix", "url_prefix"):
                        inc_pref = _ast_const_str(kw.value) or ""
                if tgt_expr:
                    eff_pref = "/" + "/".join(p.strip("/") for p in (router_prefixes.get(parent_v, ""), inc_pref) if p.strip("/"))
                    router_includes.append({
                        "parentVar": parent_v,
                        "targetExpr": tgt_expr,
                        "prefix": eff_pref if eff_pref != "/" else "",
                    })
            # Django urls.py: path("orders/<int:id>/", view)
            if csimple in ("path", "re_path") and rel.endswith("urls.py") and len(node.args) >= 2:
                raw_u = _ast_const_str(node.args[0])
                arg1 = node.args[1]
                second_name = _ast_name(arg1.func if isinstance(arg1, ast.Call) else arg1)
                if raw_u is not None and not second_name.endswith("include"):
                    norm_u = "/" + _PY_DJANGO_PATH_PARAM_RE.sub(r"{\1}", raw_u).strip("/")
                    dj_ep: dict[str, Any] = {"method": "ANY", "path": norm_u, "controller": stem, "file": rel, "parser": "ast"}
                    if second_name:
                        dj_ep["viewRef"] = second_name
                    endpoints.append(dj_ep)
            # ORM writes & reads (resolve direct Model symbols and local typed variables like `session.add(db_item)`)
            arg_caps: set[str] = set()
            for a in node.args:
                for n in ast.walk(a):
                    if isinstance(n, ast.Name):
                        if n.id[:1].isupper():
                            arg_caps.add(n.id)
                        elif n.id in var_model_types:
                            arg_caps |= var_model_types[n.id]
            if csimple in ("add", "add_all", "merge", "bulk_save_objects") and "." in cname:
                has_writes = True
                write_symbols |= arg_caps
            elif csimple in ("insert", "update", "delete") and (cname == csimple or cname.startswith(("sa.", "sqlalchemy."))):
                has_writes = True
                write_symbols |= arg_caps
            elif ".objects." in cname:
                model_sym = cname.split(".objects.", 1)[0].rsplit(".", 1)[-1]
                if csimple in ("create", "bulk_create", "update", "bulk_update", "update_or_create", "get_or_create", "delete"):
                    has_writes = True
                    if model_sym[:1].isupper():
                        write_symbols.add(model_sym)
                elif csimple in ("filter", "get", "all", "exclude", "first", "last", "count", "exists", "values", "values_list"):
                    has_reads = True
                    if model_sym[:1].isupper():
                        read_symbols.add(model_sym)
            elif csimple == "delete" and "." in cname:
                has_writes = True
                write_symbols |= arg_caps
            elif csimple in ("select", "query"):
                has_reads = True
                read_symbols |= arg_caps
            # Raw SQL execution sinks in Python (session.execute / cursor.execute / sa.text / read_sql)
            if csimple in ("execute", "executemany", "executescript", "raw", "text", "read_sql", "read_sql_query"):
                sql_chunks: list[str] = []
                for arg_node in node.args:
                    for sub_n in ast.walk(arg_node):
                        if isinstance(sub_n, ast.Constant) and isinstance(sub_n.value, str):
                            sql_chunks.append(sub_n.value)
                if sql_chunks:
                    wt, rt, _ = _extract_tables_from_sql_snippet(" ".join(sql_chunks))
                    if wt:
                        has_writes = True
                        raw_sql_writes |= wt
                    if rt:
                        has_reads = True
                        raw_sql_reads |= rt

    method_predicates = _extract_py_method_predicates(tree)
    effective_routes = has_routes or bool(endpoints)
    role = (
        "controller" if effective_routes else
        "entity" if has_entity_cls else
        "vo" if has_vo_cls else
        "service"
    )
    out_py: dict[str, Any] = {
        "file": rel,
        "role": role,
        "tables": tables,
        "classTables": class_tables,
        "fields": fields[:60],
        "imports": sorted(imports),
        "importedBindings": imported_bindings,
        "functions": functions[:160],
        "methodSpans": py_ch["methodSpans"],
        "functionCalls": function_calls,
        "usedNames": sorted(used_names),
        "symbolModules": symbol_modules,
        "classes": classes,
        "hasWrites": has_writes,
        "hasReads": has_reads,
        "writeSymbols": sorted(write_symbols),
        "readSymbols": sorted(read_symbols),
        "rawSqlWriteTables": sorted(raw_sql_writes),
        "rawSqlReadTables": sorted(raw_sql_reads),
        "eventsPub": py_ch["eventsPub"],
        "eventsSub": py_ch["eventsSub"],
        "cachesRead": py_ch["cachesRead"],
        "cachesEvict": py_ch["cachesEvict"],
        "locks": py_ch["locks"],
        "permsCheck": py_ch["permsCheck"],
        "configsRead": py_ch["configsRead"],
        "routerIncludes": router_includes,
        "routerPrefixes": router_prefixes,
        "authExemptSymbols": auth_exempt_symbols,
        "endpoints": endpoints,
        "parser": "ast",
    }
    if method_predicates:
        out_py["methodPredicates"] = method_predicates
    return out_py

