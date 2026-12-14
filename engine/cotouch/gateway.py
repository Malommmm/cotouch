"""Zero-config gateway/proxy URL rewrite parser, Go router-group resolver, gRPC .proto parser, and OpenAPI/Actuator snapshot loader.

Pure Python 3.10+ standard library — zero external dependencies, 100% local/offline.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from .common import read_text

# ----------------------------------------------------------------------------- Gateway / Proxy Rewrites

_GATEWAY_CONFIG_NAMES = {
    "vite.config.ts", "vite.config.js", "vite.config.mjs", "vite.config.cjs",
    "vue.config.js", "vue.config.mjs", "vue.config.cjs",
    "webpack.config.js", "webpack.config.ts", "webpack.config.cjs",
    "next.config.js", "next.config.mjs", "next.config.ts",
    "nginx.conf", "default.conf",
}
_PROXY_BLOCK_KEY_RE = re.compile(
    r"""(?:['"`](\^?/[A-Za-z0-9_./:-]+)['"`]|\[\s*(?:(?:env|import\.meta\.env|process\.env)\.)?([A-Za-z_$][\w$]*)\s*\])\s*:\s*\{""",
)
_VITE_REWRITE_RE = re.compile(
    r"""rewrite\s*:\s*(?:\(?\s*[A-Za-z_$]\w*\s*\)?\s*=>|function\s*\([^)]*\)\s*\{)[\s\S]{0,260}?\.replace\s*\(\s*(?:/((?:\\.|[^/\\\n])+)/[gimsuy]*|new\s+RegExp\s*\(\s*['"`]([^'"`]+)['"`](?:\s*,\s*['"`][gimsuy]*['"`])?\s*\)|['"`]([^'"`]+)['"`])\s*,\s*['"`]([^'"`]*)['"`]\s*\)"""
)
_ENV_LINE_RE = re.compile(r"""^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$""")
_JS_LOCAL_CONST_STR_RE = re.compile(r"""\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*['"`]([^'"`\n]{1,120})['"`]""")
_PATH_REWRITE_BLOCK_RE = re.compile(r"""pathRewrite\s*:\s*\{([^}]{1,1200})\}""", re.S)
_PATH_REWRITE_ENTRY_RE = re.compile(r"""['"`]([^'"`]+)['"`]\s*:\s*['"`]([^'"`]*)['"`]""")
_NEXT_REWRITE_PAIR_RE = re.compile(
    r"""source\s*:\s*['"`](/[^'"`]+)['"`][\s\S]{0,240}?destination\s*:\s*['"`]([^'"`]+)['"`]"""
)
_NGINX_LOCATION_RE = re.compile(r"""\blocation\s+(?:[=~*^]+\s+)?(/[^\s{]+)\s*\{""")
_NGINX_REWRITE_RE = re.compile(r"""\brewrite\s+(\S+)\s+(\S+)(?:\s+(?:last|break|redirect|permanent))?\s*;""")
_NGINX_PROXY_PASS_RE = re.compile(r"""\bproxy_pass\s+(https?://[^/\s;]+)(/[^\s;]*)?\s*;""")
_SCG_PATH_RE = re.compile(r"""Path\s*=\s*([^\s,\]]+)""")
_SCG_STRIP_RE = re.compile(r"""StripPrefix\s*=\s*(\d+)""")
_SCG_REWRITE_RE = re.compile(r"""RewritePath\s*=\s*([^,\n\]]+?)\s*,\s*([^\n\]"']+)""")


def _balanced_brace_slice(txt: str, open_idx: int, limit: int = 2500) -> str:
    depth = 0
    in_s: str | None = None
    esc = False
    end = min(len(txt), open_idx + limit)
    for i in range(open_idx, end):
        ch = txt[i]
        if in_s:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_s:
                in_s = None
            continue
        if ch in ("'", '"', "`"):
            in_s = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return txt[open_idx + 1 : i]
    return txt[open_idx + 1 : end]


def _unescape_js_regex(pat: str) -> str:
    return pat.replace(r"\/", "/")


def _normalize_scg_replacement(repl: str) -> str:
    s = repl.strip().strip("\"'")
    # Convert Spring Cloud Gateway named group `${segment}` / `$\{segment}` to `\1`
    s = re.sub(r"\$\\?\{[A-Za-z_]\w*\}", r"\\1", s)
    return s


def _normalize_scg_regex(pat: str) -> str:
    s = pat.strip().strip("\"'")
    # Convert Java named capture `(?<name>...)` to Python `(?P<name>...)`
    s = re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", s)
    return s


_JS_ENV_PROP_RE = re.compile(r"""^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(['"`])(.+?)\2\s*,?\s*$""")


def _load_vite_env_vars(repo_root: Path) -> dict[str, str]:
    """Read `.env*` and Vue CLI `config/*.env.js` in a dir to resolve proxy keys and Axios `baseURL` vars (dev overrides prod)."""
    env_map: dict[str, str] = {}
    for js_env_rel in ("config/prod.env.js", "config/dev.env.js"):
        jfp = repo_root / js_env_rel
        if not jfp.is_file():
            continue
        try:
            if jfp.stat().st_size > 65536:
                continue
        except OSError:
            continue
        for ln in read_text(jfp).splitlines():
            m = _JS_ENV_PROP_RE.match(ln)
            if not m:
                continue
            k, v = m.group(1), m.group(3).strip()
            if len(v) >= 2 and v[0] in ("'", '"') and v[-1] == v[0]:
                v = v[1:-1]
            if v:
                env_map[k] = v
    for fname in (".env.production", ".env", ".env.local", ".env.development", ".env.development.local"):
        fp = repo_root / fname
        if not fp.is_file():
            continue
        try:
            if fp.stat().st_size > 65536:
                continue
        except OSError:
            continue
        for ln in read_text(fp).splitlines():
            st = ln.strip()
            if not st or st.startswith("#"):
                continue
            m = _ENV_LINE_RE.match(st)
            if not m:
                continue
            k, v = m.group(1), m.group(2).strip()
            if len(v) >= 2 and v[0] in ("'", '"') and v[-1] == v[0]:
                v = v[1:-1]
            elif " #" in v:
                v = v.split(" #", 1)[0].strip()
            if v:
                env_map[k] = v
    return env_map


_FE_BASEURL_SHORTHAND_RE = re.compile(
    r"""\b(?:axios|alova|ky|ofetch)\s*\.\s*create\s*\(\s*\{[^}]{0,400}\bbaseURL\b(?!\s*:)""",
    re.S,
)
_FE_BASEURL_STR_LITERAL_RE = re.compile(r"""['"`]([^'"`\n]{1,200})['"`]""")
_FE_BASEURL_CLIENT_DIRS = {"utils", "util", "api", "apis", "http", "request", "service", "services", "client", "lib", "config", "plugins", "core", "common"}


def _extract_path_prefix_from_baseurl_val(val: str) -> str:
    """Extract a clean leading URL path prefix (e.g. `/admin`, `/api/v1`) from a baseURL string, or empty string."""
    s = (val or "").strip().strip("\"'`")
    if not s or "${" in s or "{" in s:
        return ""
    m_abs = re.match(r"^(?:https?:)?//[^/\s]+(/[^?#\s]*)", s, re.I)
    if m_abs:
        path = m_abs.group(1)
    elif s.startswith("/") and not s.startswith("//"):
        path = s.split("?", 1)[0].split("#", 1)[0]
    else:
        return ""
    path = re.sub(r"/+", "/", path).rstrip("/")
    if not path or path == "/" or len(path) < 2:
        return ""
    if not re.match(r"^/[A-Za-z0-9_./-]+$", path):
        return ""
    return path


def _iter_fe_http_client_files(repo_root: Path) -> list[tuple[Path, Path]]:
    """Return `(fe_pkg_root, client_js_ts_file)` pairs likely defining Axios/Fetch/OpenAPI `baseURL`."""
    if not repo_root.is_dir():
        return []
    pkg_roots: list[Path] = []
    if (repo_root / "package.json").is_file() or (repo_root / "src").is_dir():
        pkg_roots.append(repo_root)
    skip_dirs = {
        ".git", "node_modules", "dist", "build", "target", ".venv", "venv",
        "__pycache__", ".idea", ".vscode", ".next", ".nuxt", "coverage",
        "unpackage", "uni_modules", "nativeplugins", "examples", "fixtures", "tests", "test",
    }
    try:
        for child in sorted(repo_root.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and child.name not in skip_dirs:
                if (child / "package.json").is_file():
                    pkg_roots.append(child)
    except OSError:
        pass

    results: list[tuple[Path, Path]] = []
    seen_files: set[Path] = set()
    for pkg_root in pkg_roots:
        scan_bases = [pkg_root / "src"] if (pkg_root / "src").is_dir() else [pkg_root]
        for base in scan_bases:
            b_depth = len(base.parts)
            stack: list[Path] = [base]
            while stack:
                cur = stack.pop()
                depth = len(cur.parts) - b_depth
                try:
                    entries = sorted(cur.iterdir())
                except OSError:
                    continue
                for p in entries:
                    nm = p.name
                    if p.is_dir():
                        if nm.startswith(".") or nm in skip_dirs or depth >= 4:
                            continue
                        if depth == 0 and nm.lower() not in _FE_BASEURL_CLIENT_DIRS:
                            continue
                        stack.append(p)
                    elif p.is_file() and p.suffix.lower() in (".js", ".ts", ".mjs", ".cjs"):
                        low_n = nm.lower()
                        if low_n.endswith((".d.ts", ".spec.ts", ".test.ts", ".spec.js", ".test.js", ".min.js")):
                            continue
                        if depth == 0 and low_n not in ("main.ts", "main.js", "axios.ts", "axios.js", "request.ts", "request.js", "http.ts", "http.js", "openapi.ts", "openapi.js"):
                            continue
                        if p in seen_files:
                            continue
                        try:
                            if p.stat().st_size > 131072:
                                continue
                        except OSError:
                            continue
                        seen_files.add(p)
                        results.append((pkg_root, p))
    return results


_JS_STR_OR_COMMENT_RE = re.compile(
    r"""'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`|//[^\n]*|/\*[\s\S]*?\*/"""
)
_FE_BASEURL_ASSIGN_RE = re.compile(
    r"""(?:\b(?:baseURL|prefixUrl)\s*:\s*|\bdefaults\.baseURL\s*=\s*|\bOpenAPI\.BASE\s*=\s*)([^\n,;}\)]{1,260}(?:(?:(?<=[?:|+])[ \t]*\n[ \t]*|\n[ \t]*(?:\?|:|\|\||\+))[^\n,;}\)]{1,180}){0,3})"""
)


def _strip_js_comments_keep_strings(txt: str) -> str:
    """Strip JS/TS `//` and `/* ... */` comments without mangling `http://`, `https://`, or `//host/...` inside string literals."""
    return _JS_STR_OR_COMMENT_RE.sub(
        lambda m: m.group(0) if m.group(0)[0] in ("'", '"', "`") else "\n" * m.group(0).count("\n"),
        txt,
    )


def _parse_fe_baseurl_rules(
    txt: str,
    file_label: str,
    env_vars: dict[str, str],
    scope_repo: str = "",
    scope_dir: str = "",
) -> list[dict[str, Any]]:
    """Extract scoped `fe-baseurl` prefix-prepend rules from Axios/Alova/Ky/OpenAPI client files + `.env` vars."""
    if "baseURL" not in txt and "prefixUrl" not in txt and "OpenAPI.BASE" not in txt:
        return []
    clean = _strip_js_comments_keep_strings(txt)
    vars_map: dict[str, str] = dict(env_vars or {})
    # Resolve local const assignments (`const baseURL = process.env.VUE_APP_BASE_API || '/admin'`)
    for cm in re.finditer(
        r"""\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*([^\n;]{1,220})""",
        clean,
    ):
        vn, rhs = cm.group(1), cm.group(2).strip()
        rhs_sub = _substitute_js_env_exprs(rhs, vars_map)
        # Fold `'a' + 'b'` concatenations
        rhs_sub = re.sub(r"""(['"`])([^'"`]*)\1\s*\+\s*(['"`])([^'"`]*)\3""", lambda m: f"'{m.group(2)}{m.group(4)}'", rhs_sub)
        lits = _FE_BASEURL_STR_LITERAL_RE.findall(rhs_sub)
        if lits:
            vars_map[vn] = lits[0]

    exprs: list[str] = [m.group(1).strip() for m in _FE_BASEURL_ASSIGN_RE.finditer(clean)]
    if _FE_BASEURL_SHORTHAND_RE.search(clean) and "baseURL" in vars_map:
        exprs.append(f"'{vars_map['baseURL']}'")

    rules: list[dict[str, Any]] = []
    seen_pfx: set[str] = set()
    for expr in exprs:
        sub = _substitute_js_env_exprs(expr, vars_map)
        # Fold bare `process.env.K` / `import.meta.env.K` even when expression starts at index 0
        for k, v in vars_map.items():
            sub = re.sub(
                rf"""(?<![\w$])(?:(?:process\.env|import\.meta\.env)\.{re.escape(k)}|{re.escape(k)})(?![\w$])""",
                lambda _m, _v=v: f"'{_v}'",
                sub,
            )
        # Fold adjacent string concatenations (`'http://host' + '/api/v1'`)
        for _ in range(3):
            new_sub = re.sub(
                r"""(['"`])([^'"`]*)\1\s*\+\s*(['"`])([^'"`]*)\3""",
                lambda m: f"'{m.group(2)}{m.group(4)}'",
                sub,
            )
            if new_sub == sub:
                break
            sub = new_sub
        for lit in _FE_BASEURL_STR_LITERAL_RE.findall(sub):
            pfx = _extract_path_prefix_from_baseurl_val(lit)
            if not pfx or pfx in seen_pfx:
                continue
            seen_pfx.add(pfx)
            # Match Axios runtime concatenation (`baseURL + url`) faithfully, including `/admin` + `/admin/list` -> `/admin/admin/list`
            # (unrewritten Candidate 0 is always tried first, and Hop 2/3 exclude fe-baseurl so it never double-loops).
            rules.append({
                "source": "fe-baseurl",
                "matchPrefix": "/",
                "regexPattern": r"^/",
                "replacement": f"{pfx}/",
                "stripSegments": 0,
                "targetHint": lit if lit.startswith(("http://", "https://", "//")) else "",
                "scopeRepo": scope_repo,
                "scopeDir": scope_dir,
                "file": file_label,
                "label": f"baseURL({file_label}: +{pfx})",
            })
    return rules


def _substitute_js_env_exprs(body: str, vars_map: dict[str, str]) -> str:
    """Fold simple `'...' + env.VAR` or `` `^${env.VAR}` `` inside Vite rewrite expressions (backslash-safe)."""
    if not vars_map:
        return body
    out = body
    for k, v in vars_map.items():
        # Replace `${env.K}`, `${process.env.K}`, `${import.meta.env.K}`, `${K}` inside template strings
        out = re.sub(
            rf"\$\{{\s*(?:(?:env|process\.env|import\.meta\.env)\.)?{re.escape(k)}\s*\}}",
            lambda _m, _v=v: _v,
            out,
        )
        # Replace `'prefix' + env.K` -> `'prefix<v>'`
        out = re.sub(
            rf"""(['"`])([^'"`]*)\1\s*\+\s*(?:(?:env|process\.env|import\.meta\.env)\.)?{re.escape(k)}\b""",
            lambda m, _v=v: f"{m.group(1)}{m.group(2)}{_v}{m.group(1)}",
            out,
        )
        # Replace bare `env.K` inside `.replace(env.K, ...)` without ever touching arrow params `(path) => ...`
        out = re.sub(
            rf"""(?<=[\(\s,])(?:(?:env|process\.env|import\.meta\.env)\.)?{re.escape(k)}(?=[\s,\)])(?!\s*\)\s*=>)""",
            lambda _m, _v=v: f"'{_v}'",
            out,
        )
    return out


def _parse_js_proxy_rewrites(txt: str, file_label: str, env_vars: dict[str, str] | None = None) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    vars_map: dict[str, str] = dict(env_vars or {})
    for cm in _JS_LOCAL_CONST_STR_RE.finditer(txt):
        vars_map[cm.group(1)] = cm.group(2)
    # 1. Vite / Vue CLI / Webpack proxy blocks
    if "proxy" in txt:
        for m in _PROXY_BLOCK_KEY_RE.finditer(txt):
            key = m.group(1) or vars_map.get(m.group(2) or "", "")
            prefix = key.lstrip("^")
            if not prefix.startswith("/") or len(prefix) < 2:
                continue
            body = _balanced_brace_slice(txt, m.end() - 1, limit=1600)
            if "target" not in body and "rewrite" not in body and "pathRewrite" not in body:
                continue
            body_eff = _substitute_js_env_exprs(body, vars_map)
            tm = re.search(r"""target\s*:\s*['"`]([^'"`]+)['"`]""", body_eff)
            target_hint = tm.group(1) if tm else ""
            matched_any = False
            rm = _VITE_REWRITE_RE.search(body_eff)
            if rm:
                raw_pat = rm.group(1) or rm.group(2) or rm.group(3) or ""
                repl = rm.group(4) or ""
                if rm.group(3):
                    pat = "^" + re.escape(raw_pat)
                else:
                    pat = _unescape_js_regex(raw_pat)
                rules.append({
                    "source": "vite-proxy",
                    "matchPrefix": prefix.rstrip("/") or "/",
                    "regexPattern": pat,
                    "replacement": repl,
                    "stripSegments": 0,
                    "targetHint": target_hint,
                    "file": file_label,
                    "label": f"proxy({file_label}: {prefix} -> {repl or '/'})",
                })
                matched_any = True
            pm = _PATH_REWRITE_BLOCK_RE.search(body_eff)
            if pm:
                for em in _PATH_REWRITE_ENTRY_RE.finditer(pm.group(1)):
                    pat = _unescape_js_regex(em.group(1))
                    repl = em.group(2)
                    rules.append({
                        "source": "webpack-proxy",
                        "matchPrefix": prefix.rstrip("/") or "/",
                        "regexPattern": pat,
                        "replacement": repl,
                        "stripSegments": 0,
                        "targetHint": target_hint,
                        "file": file_label,
                        "label": f"pathRewrite({file_label}: {pat} -> {repl or '/'})",
                    })
                    matched_any = True
            # Handle target with path suffix e.g. target: 'http://localhost:8080/internal' without explicit rewrite
            if not matched_any and target_hint:
                mt_path = re.match(r"^https?://[^/]+(/[^?#]+)", target_hint)
                if mt_path and mt_path.group(1).rstrip("/"):
                    t_pfx = mt_path.group(1).rstrip("/")
                    rules.append({
                        "source": "proxy-target-prefix",
                        "matchPrefix": prefix.rstrip("/") or "/",
                        "regexPattern": "^" + re.escape(prefix.rstrip("/")),
                        "replacement": t_pfx + prefix.rstrip("/"),
                        "stripSegments": 0,
                        "targetHint": target_hint,
                        "file": file_label,
                        "label": f"proxyTarget({file_label}: +{t_pfx})",
                    })
    # 2. Next.js rewrites()
    if "rewrites" in txt and "destination" in txt:
        for nm in _NEXT_REWRITE_PAIR_RE.finditer(txt):
            src_p, dst_p = nm.group(1), nm.group(2)
            src_base = re.sub(r"/:[^/]+(?:\*|\+)?$", "", src_p).rstrip("/")
            dst_only_path = re.sub(r"^https?://[^/]+", "", dst_p)
            dst_base = re.sub(r"/:[^/]+(?:\*|\+)?$", "", dst_only_path).rstrip("/")
            if src_base and src_base != dst_base:
                rules.append({
                    "source": "next-rewrite",
                    "matchPrefix": src_base,
                    "regexPattern": "^" + re.escape(src_base) + r"(?=/|$)",
                    "replacement": dst_base,
                    "stripSegments": 0,
                    "targetHint": dst_p,
                    "file": file_label,
                    "label": f"nextRewrite({file_label}: {src_base} -> {dst_base or '/'})",
                })
    return rules


def _parse_spring_gateway_yaml(txt: str, file_label: str) -> list[dict[str, Any]]:
    if "gateway" not in txt.lower() and "StripPrefix" not in txt and "RewritePath" not in txt:
        return []
    rules: list[dict[str, Any]] = []
    # Split YAML into route blocks on `- id:` (typical Spring Cloud Gateway routes list)
    blocks = re.split(r"(?m)^\s*-\s+id\s*:\s*", txt)
    if len(blocks) <= 1:
        blocks = [txt]
    else:
        blocks = blocks[1:]
    for blk in blocks:
        route_id = blk.splitlines()[0].strip().strip("\"'") if blk.splitlines() else "route"
        uri_m = re.search(r"(?m)^\s*uri\s*:\s*(\S+)", blk)
        target_hint = uri_m.group(1).strip("\"'") if uri_m else route_id
        paths = [p.strip().strip("\"'") for p in _SCG_PATH_RE.findall(blk)]
        # Also support structured YAML predicate: `name: Path` followed by `pattern:` or `patterns:`
        if not paths and re.search(r"\bname\s*:\s*Path\b", blk):
            for pm in re.finditer(r"(?:pattern|patterns)\s*:\s*['\"]?(/[^'\"\n\]]+)", blk):
                paths.append(pm.group(1).strip())
        strip_m = _SCG_STRIP_RE.search(blk)
        if not strip_m and re.search(r"\bname\s*:\s*StripPrefix\b", blk):
            strip_m = re.search(r"\bparts\s*:\s*(\d+)", blk)
        strip_n = int(strip_m.group(1)) if strip_m else 0
        rw_m = _SCG_REWRITE_RE.search(blk)
        rw_pat = _normalize_scg_regex(rw_m.group(1)) if rw_m else ""
        rw_repl = _normalize_scg_replacement(rw_m.group(2)) if rw_m else ""
        if not rw_pat and re.search(r"\bname\s*:\s*RewritePath\b", blk):
            rg = re.search(r"\bregexp\s*:\s*['\"]?([^\n'\"]+)", blk)
            rp = re.search(r"\breplacement\s*:\s*['\"]?([^\n'\"]+)", blk)
            if rg and rp:
                rw_pat = _normalize_scg_regex(rg.group(1))
                rw_repl = _normalize_scg_replacement(rp.group(1))
        for raw_p in paths:
            clean_pfx = re.sub(r"/\*\*.*$", "", raw_p).rstrip("/") or "/"
            if rw_pat:
                rules.append({
                    "source": "spring-cloud-gateway",
                    "matchPrefix": clean_pfx,
                    "regexPattern": rw_pat,
                    "replacement": rw_repl,
                    "stripSegments": 0,
                    "targetHint": target_hint,
                    "file": file_label,
                    "label": f"gateway({route_id}: RewritePath {clean_pfx})",
                })
            elif strip_n > 0:
                rules.append({
                    "source": "spring-cloud-gateway",
                    "matchPrefix": clean_pfx,
                    "regexPattern": "",
                    "replacement": "",
                    "stripSegments": strip_n,
                    "targetHint": target_hint,
                    "file": file_label,
                    "label": f"gateway({route_id}: {clean_pfx} StripPrefix={strip_n})",
                })
    return rules


def _parse_nginx_conf(txt: str, file_label: str) -> list[dict[str, Any]]:
    if "location" not in txt or ("proxy_pass" not in txt and "rewrite" not in txt):
        return []
    rules: list[dict[str, Any]] = []
    # Strip `#` comments
    clean = re.sub(r"(?m)#[^\n]*$", "", txt)
    for m in _NGINX_LOCATION_RE.finditer(clean):
        loc_path = m.group(1).strip()
        if not loc_path.startswith("/") or loc_path == "/":
            continue
        body = _balanced_brace_slice(clean, m.end() - 1, limit=1800)
        pm = _NGINX_PROXY_PASS_RE.search(body)
        target_hint = pm.group(1) if pm else ""
        rw = _NGINX_REWRITE_RE.search(body)
        if rw:
            pat = rw.group(1).strip("\"'")
            repl = re.sub(r"\$(\d+)", r"\\\1", rw.group(2).strip("\"'"))
            rules.append({
                "source": "nginx",
                "matchPrefix": loc_path.rstrip("/") or "/",
                "regexPattern": pat,
                "replacement": repl,
                "stripSegments": 0,
                "targetHint": target_hint,
                "file": file_label,
                "label": f"nginx({file_label}: {loc_path} rewrite)",
            })
        elif pm and pm.group(2) is not None:
            # Trailing slash or path on proxy_pass strips the location prefix and prepends proxy_pass path
            dst_pfx = pm.group(2).rstrip("/")
            src_pfx = loc_path.rstrip("/")
            if src_pfx and src_pfx != dst_pfx:
                rules.append({
                    "source": "nginx",
                    "matchPrefix": src_pfx,
                    "regexPattern": "^" + re.escape(src_pfx) + r"(?=/|$)",
                    "replacement": dst_pfx,
                    "stripSegments": 0,
                    "targetHint": target_hint,
                    "file": file_label,
                    "label": f"nginx({file_label}: {src_pfx} -> {dst_pfx or '/'})",
                })
    return rules


def _iter_gateway_config_files(repo_root: Path) -> list[Path]:
    """Bounded fast scan for Vite/Vue/Webpack/Next/Nginx/Spring-Cloud-Gateway config files."""
    if not repo_root.is_dir():
        return []
    skip_dirs = {
        ".git", "node_modules", "dist", "build", "target", ".venv", "venv",
        "__pycache__", ".idea", ".vscode", ".next", ".nuxt", "coverage",
        "unpackage", "uni_modules", "nativeplugins",
        "examples", "fixtures", "samples", "benchmarks", "tests", "test",
    }
    found: list[Path] = []
    # Root configs + bounded depth <= 5
    root_depth = len(repo_root.parts)
    stack: list[Path] = [repo_root]
    while stack:
        cur = stack.pop()
        depth = len(cur.parts) - root_depth
        try:
            entries = sorted(cur.iterdir())
        except OSError:
            continue
        for p in entries:
            nm = p.name
            if p.is_dir():
                if nm.startswith(".") or nm in skip_dirs or depth >= 5:
                    continue
                stack.append(p)
            elif p.is_file():
                low = nm.lower()
                if low in _GATEWAY_CONFIG_NAMES:
                    found.append(p)
                elif low.endswith(".conf") and ("nginx" in str(p).lower() or "gateway" in str(p).lower() or "proxy" in str(p).lower() or depth <= 2):
                    found.append(p)
                elif low.endswith((".yml", ".yaml")) and (
                    low.startswith(("application", "bootstrap", "gateway"))
                    or "gateway" in str(p).lower()
                ):
                    found.append(p)
    return found


def extract_gateway_rewrites(
    roots: list[tuple[str, Path]],
    profile_rewrites: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract URL rewrite rules across primary + sibling repos plus optional profile overrides."""
    rules: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, int, str, str]] = set()

    def _add_rule(r: dict[str, Any]) -> None:
        key = (
            str(r.get("matchPrefix") or ""),
            str(r.get("regexPattern") or ""),
            str(r.get("replacement") or ""),
            int(r.get("stripSegments") or 0),
            str(r.get("scopeRepo") or ""),
            str(r.get("scopeDir") or ""),
        )
        if key not in seen_keys:
            seen_keys.add(key)
            rules.append(r)

    for pr in (profile_rewrites or ()):
        if isinstance(pr, dict):
            pfx = str(pr.get("matchPrefix") or pr.get("prefix") or "").rstrip("/") or "/"
            _add_rule({
                "source": "profile",
                "matchPrefix": pfx,
                "regexPattern": str(pr.get("regexPattern") or pr.get("pattern") or ""),
                "replacement": str(pr.get("replacement") or ""),
                "stripSegments": int(pr.get("stripSegments") or 0),
                "targetHint": str(pr.get("targetHint") or ""),
                "file": "project-profile.json",
                "label": str(pr.get("label") or f"profile({pfx})"),
            })

    for alias, rpath in roots:
        env_vars = _load_vite_env_vars(rpath)
        for cfg in _iter_gateway_config_files(rpath):
            rel = cfg.relative_to(rpath).as_posix()
            flabel = f"{alias}:{rel}" if alias else rel
            txt = read_text(cfg)
            if not txt:
                continue
            low = cfg.name.lower()
            if low.endswith((".ts", ".js", ".mjs", ".cjs")):
                cfg_env = env_vars
                if cfg.parent != rpath:
                    local_env = _load_vite_env_vars(cfg.parent)
                    if local_env:
                        cfg_env = {**env_vars, **local_env}
                for r in _parse_js_proxy_rewrites(txt, flabel, env_vars=cfg_env):
                    _add_rule(r)
            elif low.endswith((".yml", ".yaml")):
                for r in _parse_spring_gateway_yaml(txt, flabel):
                    _add_rule(r)
            elif low.endswith(".conf"):
                for r in _parse_nginx_conf(txt, flabel):
                    _add_rule(r)
        # Extract Axios/Alova/Ky/OpenAPI `baseURL` + `.env` / `config/*.env.js` path prefixes scoped per FE package
        pkg_env_cache: dict[Path, dict[str, str]] = {rpath: env_vars}
        for pkg_root, cfile in _iter_fe_http_client_files(rpath):
            if pkg_root not in pkg_env_cache:
                local_e = _load_vite_env_vars(pkg_root)
                pkg_env_cache[pkg_root] = {**env_vars, **local_e} if local_e else env_vars
            rel_c = cfile.relative_to(rpath).as_posix()
            flabel_c = f"{alias}:{rel_c}" if alias else rel_c
            txt_c = read_text(cfile)
            if not txt_c:
                continue
            scope_dir = (pkg_root.relative_to(rpath).as_posix().rstrip("/") + "/") if pkg_root != rpath else ""
            for r in _parse_fe_baseurl_rules(
                txt_c,
                flabel_c,
                env_vars=pkg_env_cache[pkg_root],
                scope_repo=alias,
                scope_dir=scope_dir,
            ):
                _add_rule(r)
    return rules


def apply_gateway_rewrite(raw_url: str, rule: dict[str, Any]) -> str | None:
    """Apply one rewrite rule to a clean path (no query string). Returns rewritten path or None."""
    u = raw_url.strip().strip("\"'`").split("?", 1)[0]
    u = re.sub(r"^https?://[^/]+", "", u)
    if not u.startswith("/"):
        u = "/" + u
    pfx = str(rule.get("matchPrefix") or "").rstrip("/")
    if pfx and pfx != "/" and not (u == pfx or u.startswith(pfx + "/")):
        return None
    pat = str(rule.get("regexPattern") or "")
    strip_n = int(rule.get("stripSegments") or 0)
    out = u
    if pat:
        try:
            out, cnt = re.subn(pat, str(rule.get("replacement") or ""), u, count=1)
        except re.error:
            return None
        if cnt == 0:
            return None
    elif strip_n > 0:
        segs = [s for s in u.strip("/").split("/") if s]
        if len(segs) <= strip_n:
            return None
        out = "/" + "/".join(segs[strip_n:])
    else:
        return None
    out = re.sub(r"/+", "/", out)
    if not out.startswith("/"):
        out = "/" + out
    out = out.rstrip("/") or "/"
    return out if out != (u.rstrip("/") or "/") else None


def _rule_matches_caller(rule: dict[str, Any], caller_repo: str, caller_file: str) -> bool:
    """Restrict `fe-baseurl` rules to the repo & monorepo subpackage where the HTTP client lives."""
    if rule.get("source") != "fe-baseurl":
        return True
    if not caller_repo and not caller_file:
        return True
    norm_caller_repo = "" if caller_repo in ("", "primary") else caller_repo
    s_repo = str(rule.get("scopeRepo") or "")
    if s_repo != norm_caller_repo:
        return False
    s_dir = str(rule.get("scopeDir") or "")
    if s_dir and caller_file:
        cf = caller_file.lstrip("/")
        if not cf.startswith(s_dir):
            return False
    return True


def rewrite_url_candidates_rich(
    raw_url: str,
    rewrites: list[dict[str, Any]],
    strip_prefixes: list[str],
    normalize_fn: Callable[[str, list[str]], str],
    *,
    caller_repo: str = "",
    caller_file: str = "",
) -> list[tuple[str, str | None, list[str], bool]]:
    """Return ordered `(normalized_url, rule_label_or_None, target_hints, is_stripped_fallback)` candidates across up to 3 chained rewrites (e.g. baseURL -> Vite -> Nginx -> SCG)."""
    out: list[tuple[str, str | None, list[str], bool]] = []
    seen: dict[tuple[str, bool], int] = {}
    eff_rewrites = [r for r in rewrites if _rule_matches_caller(r, caller_repo, caller_file)]
    # In Hop 2 & Hop 3 only run proxy/gateway rules (never re-prepend fe-baseurl after a gateway strip!)
    chain_rewrites = [r for r in eff_rewrites if r.get("source") != "fe-baseurl"]

    def _push(cand: str, label: str | None, hints: list[str], is_stripped: bool, is_direct: bool = False) -> None:
        if not cand:
            return
        k = (cand, is_stripped)
        if k in seen:
            idx = seen[k]
            old_u, old_l, old_h, old_s = out[idx]
            # Never overwrite the direct unrewritten URL with a cyclic rewrite's bogus label/targetHints!
            if idx == 0 and old_l is None and not old_s and not is_direct:
                return
            merged_h = list(dict.fromkeys(old_h + [h for h in hints if h]))
            out[idx] = (old_u, old_l or label, merged_h, old_s)
            return
        seen[k] = len(out)
        out.append((cand, label, list(dict.fromkeys(h for h in hints if h)), is_stripped))

    norm_raw = normalize_fn(raw_url, [])
    norm_stripped = normalize_fn(raw_url, strip_prefixes)
    # Exact unstripped URL first; stripped fallback tagged explicitly so multi-service meshes never confuse exact vs stripped!
    _push(norm_raw, None, [], False, is_direct=True)
    if norm_stripped != norm_raw:
        _push(norm_stripped, None, [], True, is_direct=True)

    # Hop 1: direct FE baseURL prepend or gateway/proxy rewrites (e.g. Axios baseURL, Vite proxy, Nginx, SCG)
    hop1: list[tuple[str, list[str], list[str], bool]] = []
    for r in eff_rewrites:
        lbl = str(r.get("label") or r.get("source") or "rewrite")
        th = str(r.get("targetHint") or "")
        hints = [th] if th else []
        for base_u, base_is_s in ((norm_raw, False), (norm_stripped, True)):
            if base_is_s and (base_u == norm_raw or r.get("source") == "fe-baseurl"):
                continue
            rw = apply_gateway_rewrite(base_u, r)
            if rw:
                nrw = normalize_fn(rw, [])
                nrw_s = normalize_fn(rw, strip_prefixes)
                _push(nrw, lbl, hints, base_is_s)
                if nrw_s != nrw:
                    _push(nrw_s, lbl, hints, True)
                hop1.append((nrw, [lbl], hints, base_is_s))

    # Hop 2: 2-stage chain (e.g. baseURL -> Vite, Vite -> SCG, or Nginx -> SCG)
    hop2: list[tuple[str, list[str], list[str], bool]] = []
    for mid_u, lbls1, hints1, is_s1 in hop1[:12]:
        for r in chain_rewrites:
            lbl2 = str(r.get("label") or r.get("source") or "rewrite")
            if lbl2 in lbls1:
                continue
            rw2 = apply_gateway_rewrite(mid_u, r)
            if rw2:
                nrw2 = normalize_fn(rw2, [])
                nrw2_s = normalize_fn(rw2, strip_prefixes)
                th2 = str(r.get("targetHint") or "")
                hints2 = hints1 + ([th2] if th2 else [])
                chain_lbl = " -> ".join(lbls1 + [lbl2])
                _push(nrw2, chain_lbl, hints2, is_s1)
                if nrw2_s != nrw2:
                    _push(nrw2_s, chain_lbl, hints2, True)
                hop2.append((nrw2, lbls1 + [lbl2], hints2, is_s1))

    # Hop 3: 3-stage chain (e.g. baseURL -> Vite -> SCG or Vite -> Nginx -> SCG)
    for mid2_u, lbls2, hints2, is_s2 in hop2[:12]:
        for r in chain_rewrites:
            lbl3 = str(r.get("label") or r.get("source") or "rewrite")
            if lbl3 in lbls2:
                continue
            rw3 = apply_gateway_rewrite(mid2_u, r)
            if rw3:
                nrw3 = normalize_fn(rw3, [])
                nrw3_s = normalize_fn(rw3, strip_prefixes)
                th3 = str(r.get("targetHint") or "")
                hints3 = hints2 + ([th3] if th3 else [])
                chain_lbl = " -> ".join(lbls2 + [lbl3])
                _push(nrw3, chain_lbl, hints3, is_s2)
                if nrw3_s != nrw3:
                    _push(nrw3_s, chain_lbl, hints3, True)
    return out


_EXCLUSIVE_API_PREFIX_FAMILIES = (
    "/admin-api", "/app-api", "/rpc-api", "/open-api", "/internal-api",
    "/api/v1", "/api/v2", "/api/v3", "/v1", "/v2", "/v3",
)


def prefix_families_compatible(raw_fe_url: str, be_norm_path: str, via_rewrite: str | None = None) -> bool:
    """Reject stripped-prefix fallback between distinct explicit API namespace families (e.g. `/api/v1/*` vs `/app-api/*`) unless bridged by a rewrite rule."""
    if via_rewrite:
        return True

    def _family(p: str) -> str:
        u = re.sub(r"^https?://[^/]+", "", (p or "").strip().strip("\"'`").split("?", 1)[0])
        if not u.startswith("/"):
            u = "/" + u
        for env_p in ("/dev-api", "/prod-api", "/stage-api"):
            if u == env_p or u.startswith(env_p + "/"):
                u = u[len(env_p) :] or "/"
                break
        for fam in _EXCLUSIVE_API_PREFIX_FAMILIES:
            if u == fam or u.startswith(fam + "/"):
                return fam
        return ""

    fe_fam = _family(raw_fe_url)
    be_fam = _family(be_norm_path)
    return not (fe_fam and be_fam and fe_fam != be_fam)


def rewrite_url_candidates(
    raw_url: str,
    rewrites: list[dict[str, Any]],
    strip_prefixes: list[str],
    normalize_fn: Callable[[str, list[str]], str],
    *,
    caller_repo: str = "",
    caller_file: str = "",
) -> list[tuple[str, str | None]]:
    """Return ordered `(normalized_url, rule_label_or_None)` candidates (direct + up to 3-hop chained rewrites)."""
    rich = rewrite_url_candidates_rich(
        raw_url, rewrites, strip_prefixes, normalize_fn,
        caller_repo=caller_repo, caller_file=caller_file,
    )
    out: list[tuple[str, str | None]] = []
    seen_u: set[str] = set()
    # Preserve exact-first priority while returning unique normalized URLs
    for cand, lbl, _, _ in rich:
        if cand not in seen_u:
            seen_u.add(cand)
            out.append((cand, lbl))
    return out


# ----------------------------------------------------------------------------- Go Router-Group Resolution

_GO_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_GO_GROUP_ASSIGN_RE = re.compile(
    r"""\b([A-Za-z_]\w*)\s*:?=\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\.\s*Group\s*\(\s*['"`]([^'"`]*)['"`]"""
)
_GO_CHI_ROUTE_RE = re.compile(
    r"""\b([A-Za-z_]\w*)\s*\.\s*Route\s*\(\s*['"`]([^'"`]*)['"`]\s*,\s*func\s*\(\s*([A-Za-z_]\w*)\s+[^)]*\)\s*\{"""
)
_GO_ROUTE_CALL_RE = re.compile(
    r"""\b([A-Za-z_]\w*)\s*\.\s*(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS|Any|Get|Post|Put|Delete|Patch|Head|Options|HandleFunc|Handle)\s*\(\s*['"`]([^'"`]+)['"`]\s*(?:,\s*([A-Za-z_][\w.]*))?"""
)
_GO_CHAINED_GROUP_ROUTE_RE = re.compile(
    r"""\b([A-Za-z_]\w*)\s*\.\s*Group\s*\(\s*['"`]([^'"`]*)['"`][^)]*\)\s*\.\s*(GET|POST|PUT|DELETE|PATCH|Get|Post|Put|Delete|Patch)\s*\(\s*['"`]([^'"`]+)['"`]\s*(?:,\s*([A-Za-z_][\w.]*))?"""
)


def _join_url_parts(*parts: str) -> str:
    segs: list[str] = []
    for p in parts:
        cleaned = (p or "").strip().strip("/")
        if cleaned:
            segs.append(cleaned)
    return "/" + "/".join(segs) if segs else "/"


_GO_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z_]\w*)\b", re.M)
_GO_ROUTER_FUNC_RE = re.compile(
    r"\bfunc\s+(?:\(\s*(?:[A-Za-z_]\w*\s+)?\*?([A-Za-z_]\w*)\s*\)\s+)?([A-Za-z_]\w*)\s*\(([^)]{1,320})\)(?:\s*(?:error|\([^)]{1,120}\)|\*?[A-Za-z_][\w.]*))?\s*\{"
)
_GO_ROUTER_PARAM_RE = re.compile(
    r"\b([A-Za-z_]\w*)\s+\*?(?:gin\.(?:RouterGroup|Engine|IRouter|IRoutes)|echo\.(?:Group|Echo)|fiber\.Router|chi\.Router)\b"
)
_GO_ANY_CALL_OPEN_RE = re.compile(r"(?:(?:\b([A-Za-z_]\w*)\s*\.\s*))?([A-Za-z_]\w*)\s*\(")
_GO_INLINE_GROUP_ARG_RE = re.compile(r"""\b([A-Za-z_]\w*)\s*\.\s*Group\s*\(\s*['"`]([^'"`]*)['"`]\s*\)""")
_GO_RECV_VAR_TYPE_RE = re.compile(
    r"\b([a-zA-Z_]\w*)\s*(?::=\s*(?:&|\bNew|\bmake)?\s*(?:[a-zA-Z_]\w*\.)?([A-Z]\w*)\s*(?:\{|\()|\s+\*?(?:[a-zA-Z_]\w*\.)?([A-Z]\w*)\b)"
)
_GO_NON_MOUNT_CALLS = {"Group", "Use", "Any", "GET", "POST", "PUT", "DELETE", "PATCH", "Handle", "HandleFunc", "Route", "Static", "NoRoute"}


def parse_go_routes_with_groups_and_meta(txt: str, rel: str, stem: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Resolve Gin/Echo/Fiber/Chi Go router groups (same-file AND cross-file `*gin.RouterGroup` parameter mounting)."""
    clean = _GO_COMMENT_RE.sub(lambda m: "\n" * m.group().count("\n"), txt)
    pkg_m = _GO_PKG_RE.search(clean)
    go_pkg = pkg_m.group(1) if pkg_m else ""
    # 1. Collect parent -> prefix bindings from `child := parent.Group("/pfx")`
    parent_of: dict[str, tuple[str, str]] = {}
    for m in _GO_GROUP_ASSIGN_RE.finditer(clean):
        child, parent, pfx = m.group(1), m.group(2).split(".")[-1], m.group(3)
        parent_of[child] = (parent, pfx)

    # Local receiver var -> struct type hint (e.g. `orderH := NewOrderHandler()` / `orderH := &OrderHandler{}` -> `OrderHandler`)
    var_type_map: dict[str, str] = {}
    for tm in _GO_RECV_VAR_TYPE_RE.finditer(clean):
        vn = tm.group(1)
        vt = tm.group(2) or tm.group(3) or ""
        if vn and vt and vn not in parent_of:
            var_type_map.setdefault(vn, vt)

    def _resolve_var_prefix(var: str, extra_map: dict[str, str] | None = None) -> str:
        if extra_map and var in extra_map:
            return extra_map[var]
        parts: list[str] = []
        cur = var
        seen_v: set[str] = set()
        while cur in parent_of and cur not in seen_v:
            seen_v.add(cur)
            par, pfx = parent_of[cur]
            parts.append(pfx)
            cur = par
        if extra_map and cur in extra_map:
            parts.append(extra_map[cur])
        parts.reverse()
        return _join_url_parts(*parts) if parts else ""

    def _root_var_of(var: str) -> str:
        cur = var
        seen_v: set[str] = set()
        while cur in parent_of and cur not in seen_v:
            seen_v.add(cur)
            cur = parent_of[cur][0]
        return cur

    # 1b. Collect cross-file router-group call sites (any argument position; qualified by receiver type or pkg when present!)
    group_calls: dict[str, list[str]] = {}

    def _rec_call(qual: str, fn_nm: str, full_gp: str) -> None:
        if not full_gp or full_gp == "/":
            return
        keys = [fn_nm]
        if qual:
            keys.append(f"{qual}.{fn_nm}")
            mapped_t = var_type_map.get(qual)
            if mapped_t:
                keys.append(f"{mapped_t}.{fn_nm}")
        elif go_pkg:
            keys.append(f"{go_pkg}.{fn_nm}")
        for k in keys:
            lst = group_calls.setdefault(k, [])
            if full_gp not in lst:
                lst.append(full_gp)

    for m in _GO_ANY_CALL_OPEN_RE.finditer(clean):
        qual_c, fn_nm = m.group(1) or "", m.group(2)
        if fn_nm in _GO_NON_MOUNT_CALLS:
            continue
        # Extract balanced call argument list `(arg1, arg2, ...)` up to 240 chars
        p_open = m.end() - 1
        depth = 0
        args_s = ""
        for idx_c in range(p_open, min(len(clean), p_open + 260)):
            ch_c = clean[idx_c]
            if ch_c == "(":
                depth += 1
            elif ch_c == ")":
                depth -= 1
                if depth == 0:
                    args_s = clean[p_open + 1 : idx_c]
                    break
        if not args_s:
            continue
        # Check inline `r.Group("/pfx")` in any arg position
        for ig in _GO_INLINE_GROUP_ARG_RE.finditer(args_s):
            full_gp = _join_url_parts(_resolve_var_prefix(ig.group(1)), ig.group(2))
            _rec_call(qual_c, fn_nm, full_gp)
        # Check any group variable passed in any arg position
        for tok_a in re.findall(r"\b([A-Za-z_]\w*)\b", args_s):
            if tok_a in parent_of:
                _rec_call(qual_c, fn_nm, _resolve_var_prefix(tok_a))

    # 1c. Track Go function/method bodies accepting a `*gin.RouterGroup` / `fiber.Router` / `*echo.Group` / `chi.Router` param
    router_func_spans: list[tuple[int, int, str, set[str]]] = []
    router_func_defs: list[str] = []
    for fm in _GO_ROUTER_FUNC_RE.finditer(clean):
        recv_t, fn_nm, params_s = fm.group(1) or "", fm.group(2), fm.group(3)
        rp_vars = {pm.group(1) for pm in _GO_ROUTER_PARAM_RE.finditer(params_s)}
        if not rp_vars:
            continue
        qual_def = f"{recv_t}.{fn_nm}" if recv_t else (f"{go_pkg}.{fn_nm}" if go_pkg else fn_nm)
        open_b = fm.end() - 1
        body_f = _balanced_brace_slice(clean, open_b, limit=12000)
        router_func_spans.append((open_b, open_b + len(body_f) + 1, qual_def, rp_vars))
        router_func_defs.append(qual_def)

    # 2. Track Chi `r.Route("/orders", func(sub chi.Router) { ... })` scoped spans
    scoped_ranges: list[tuple[int, int, str, str]] = []
    for m in _GO_CHI_ROUTE_RE.finditer(clean):
        outer_var, route_pfx, inner_var = m.group(1), m.group(2), m.group(3)
        open_brace = m.end() - 1
        body = _balanced_brace_slice(clean, open_brace, limit=8000)
        base_pfx = _join_url_parts(_resolve_var_prefix(outer_var), route_pfx)
        scoped_ranges.append((open_brace, open_brace + len(body) + 1, inner_var, base_pfx))

    eps: list[dict[str, Any]] = []
    seen_ep: set[tuple[str, str, str]] = set()

    def _enclosing_router_func(pos: int, recv_var: str) -> str:
        root_v = _root_var_of(recv_var)
        for s_f, e_f, fn_nm, rp_vars in router_func_spans:
            if s_f <= pos <= e_f and (recv_var in rp_vars or root_v in rp_vars):
                return fn_nm
        return ""

    def _emit(verb: str, full_path: str, handler: str, parser_tag: str, go_func: str = "") -> None:
        v = verb.upper()
        if v in ("HANDLEFUNC", "HANDLE", "ANY"):
            v = "ANY"
        p = _join_url_parts(full_path)
        key = (v, p, go_func)
        if key in seen_ep:
            return
        seen_ep.add(key)
        ep: dict[str, Any] = {
            "method": v,
            "path": p,
            "controller": stem,
            "file": rel,
            "parser": parser_tag,
        }
        if handler:
            ep["handler"] = handler.split(".")[-1]
        if go_func:
            ep["goMountFunc"] = go_func
        eps.append(ep)

    # 3. Direct chained `r.Group("/v1").Post("/orders", h)`
    for m in _GO_CHAINED_GROUP_ROUTE_RE.finditer(clean):
        base_v, grp_p, verb, sub_p, hdl = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5) or ""
        full_p = _join_url_parts(_resolve_var_prefix(base_v), grp_p, sub_p)
        _emit(verb, full_p, hdl, "go-group", _enclosing_router_func(m.start(), base_v))

    # 4. Standard & grouped route calls (including Go 1.22 ServeMux `"POST /path"` patterns)
    for m in _GO_ROUTE_CALL_RE.finditer(clean):
        recv, verb, sub_p, hdl = m.group(1), m.group(2), m.group(3).strip(), m.group(4) or ""
        m_go122 = re.match(r"^(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s+(/.*)$", sub_p)
        if m_go122:
            verb = m_go122.group(1)
            sub_p = m_go122.group(2)
        go_fn = _enclosing_router_func(m.start(), recv)
        if not sub_p.startswith("/") and recv not in parent_of and not go_fn:
            # Skip non-route calls like `map.Get("key")` or `req.Header.Get("Authorization")`
            if not any(s <= m.start() <= e and iv == recv for s, e, iv, _ in scoped_ranges):
                continue
        pos = m.start()
        extra_scope: dict[str, str] = {}
        for s_pos, e_pos, iv, spfx in scoped_ranges:
            if s_pos <= pos <= e_pos:
                extra_scope[iv] = _join_url_parts(extra_scope.get(iv, ""), spfx) if iv in extra_scope else spfx
        base_pfx = _resolve_var_prefix(recv, extra_scope)
        if base_pfx:
            _emit(verb, _join_url_parts(base_pfx, sub_p), hdl, "go-group", go_fn)
        elif sub_p.startswith("/") or go_fn:
            _emit(verb, sub_p, hdl, "go-group" if (go_fn or recv in ("r", "e", "app", "router", "mux", "http", "api", "v1", "v2")) else "heuristic", go_fn)
    return eps, {"groupCalls": group_calls, "routerFuncDefs": sorted(set(router_func_defs))}


def parse_go_routes_with_groups(txt: str, rel: str, stem: str) -> list[dict[str, Any]]:
    """Resolve Gin/Echo/Fiber/Chi Go router groups (`g := app.Group('/admin'); g.Post('/x', h)`)."""
    eps, _ = parse_go_routes_with_groups_and_meta(txt, rel, stem)
    return eps


# ----------------------------------------------------------------------------- gRPC .proto & Stubs

_PROTO_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.M)
_PROTO_SVC_RE = re.compile(r"\bservice\s+([A-Za-z_]\w*)\s*\{")
_PROTO_RPC_RE = re.compile(
    r"\brpc\s+([A-Za-z_]\w*)\s*\(\s*(?:stream\s+)?([A-Za-z0-9_.]+)\s*\)\s*returns\s*\(\s*(?:stream\s+)?([A-Za-z0-9_.]+)\s*\)"
)
_PROTO_MSG_RE = re.compile(r"\bmessage\s+([A-Za-z_]\w*)\s*\{")
_PROTO_FIELD_RE = re.compile(
    r"^\s*(?:repeated\s+|optional\s+|required\s+)?(?:map<[^>]+>|[A-Za-z0-9_.]+)\s+([a-zA-Z_]\w*)\s*=\s*\d+",
    re.M,
)

_GRPC_GO_CLIENT_RE = re.compile(r"\bNew([A-Z]\w+)Client\s*\(")
_GRPC_GO_SERVER_RE = re.compile(r"\bRegister([A-Z]\w+)Server\s*\(")
_GRPC_JAVA_CLIENT_RE = re.compile(r"\b([A-Z]\w+?)(?:BlockingV2Stub|BlockingStub|FutureStub|Stub)\b")
_GRPC_JAVA_STATIC_CLIENT_RE = re.compile(r"\b([A-Z]\w+?)Grpc\s*\.\s*new(?:BlockingV2|Blocking|Future)?Stub\b")
_GRPC_JAVA_SERVER_RE = re.compile(r"\bextends\s+(?:[\w.]+\.)?([A-Z]\w+?)Grpc\.([A-Z]\w+?)ImplBase\b")
_GRPC_PY_CLIENT_RE = re.compile(r"\b([A-Z]\w+?)Stub\s*\(")
_GRPC_PY_SERVER_RE = re.compile(r"\badd_([A-Z]\w+?)Servicer_to_server\s*\(|\bclass\s+\w+\s*\(\s*(?:[\w.]+\.)?([A-Z]\w+?)Servicer\s*\)")
_GRPC_TS_CLIENT_RE = re.compile(r"\bnew\s+(?:[\w.]+\.)?([A-Z]\w+?)Client\s*\(")
_GRPC_TS_SERVER_RE = re.compile(r"\baddService\s*\(\s*(?:[\w.]+\.)?([A-Z]\w+?)Service\b")


def parse_proto_file(txt: str, rel: str) -> dict[str, Any]:
    clean = _GO_COMMENT_RE.sub("", txt)
    pm = _PROTO_PKG_RE.search(clean)
    pkg = pm.group(1) if pm else ""
    services: list[dict[str, Any]] = []
    for m in _PROTO_SVC_RE.finditer(clean):
        sname = m.group(1)
        body = _balanced_brace_slice(clean, m.end() - 1, limit=6000)
        rpcs = [
            {
                "name": rm.group(1),
                "requestType": rm.group(2).rsplit(".", 1)[-1],
                "responseType": rm.group(3).rsplit(".", 1)[-1],
            }
            for rm in _PROTO_RPC_RE.finditer(body)
        ]
        services.append({
            "name": sname,
            "fqn": f"{pkg}.{sname}" if pkg else sname,
            "file": rel,
            "rpcs": rpcs,
        })
    messages: dict[str, list[str]] = {}
    for m in _PROTO_MSG_RE.finditer(clean):
        mname = m.group(1)
        body = _balanced_brace_slice(clean, m.end() - 1, limit=4000)
        flds = [fm.group(1) for fm in _PROTO_FIELD_RE.finditer(body)]
        if flds:
            messages[mname] = sorted(set(flds))
    return {"file": rel, "package": pkg, "services": services, "messages": messages}


def extract_grpc_refs(txt: str, ext: str) -> dict[str, list[str]]:
    """Extract gRPC service names called (clients) or implemented (servers) in Go/Java/Python/TS."""
    clients: set[str] = set()
    servers: set[str] = set()
    if ext == ".go":
        clients.update(_GRPC_GO_CLIENT_RE.findall(txt))
        servers.update(_GRPC_GO_SERVER_RE.findall(txt))
    elif ext in (".java", ".kt"):
        if "Grpc" in txt or "Stub" in txt:
            for c in _GRPC_JAVA_CLIENT_RE.findall(txt):
                clients.add(re.sub(r"Grpc$", "", c))
            for c in _GRPC_JAVA_STATIC_CLIENT_RE.findall(txt):
                clients.add(c)
            for s1, s2 in _GRPC_JAVA_SERVER_RE.findall(txt):
                servers.add(s1 or s2)
    elif ext == ".py":
        if "Stub" in txt or "Servicer" in txt:
            clients.update(_GRPC_PY_CLIENT_RE.findall(txt))
            for g1, g2 in _GRPC_PY_SERVER_RE.findall(txt):
                servers.add(g1 or g2)
    elif ext in (".ts", ".js", ".tsx", ".jsx"):
        if "grpc" in txt.lower() or "proto" in txt.lower():
            clients.update(_GRPC_TS_CLIENT_RE.findall(txt))
            servers.update(_GRPC_TS_SERVER_RE.findall(txt))
    return {"clients": sorted(c for c in clients if c), "servers": sorted(s for s in servers if s)}


# ----------------------------------------------------------------------------- OpenAPI & Spring Actuator Snapshots

def _resolve_openapi_schema_props(
    schema: Any,
    components: dict[str, Any],
    depth: int = 0,
) -> tuple[set[str], set[str]]:
    """Unwrap OpenAPI `$ref` / `allOf` / `data`/`list`/`records` envelopes into `(fields, required_fields)`."""
    if not isinstance(schema, dict) or depth > 6:
        return set(), set()
    if "$ref" in schema and isinstance(schema["$ref"], str):
        ref_name = schema["$ref"].rsplit("/", 1)[-1]
        target = components.get(ref_name)
        return _resolve_openapi_schema_props(target, components, depth + 1)
    fields: set[str] = set()
    req_fields: set[str] = set()
    for key in ("allOf", "oneOf", "anyOf"):
        if isinstance(schema.get(key), list):
            for sub in schema[key]:
                sf, sr = _resolve_openapi_schema_props(sub, components, depth + 1)
                fields.update(sf)
                req_fields.update(sr)
    if schema.get("type") == "array" and isinstance(schema.get("items"), dict):
        sf, sr = _resolve_openapi_schema_props(schema["items"], components, depth + 1)
        fields.update(sf)
        req_fields.update(sr)
    props = schema.get("properties")
    if isinstance(props, dict):
        # Unwrap common API envelopes (`{code, msg, data: {...}}` or `{list: [...], total}`)
        wrapper_keys = {"code", "msg", "message", "success", "data", "result", "list", "rows", "records", "total"}
        if set(props.keys()) <= wrapper_keys:
            for wk in ("data", "result", "list", "rows", "records"):
                if wk in props:
                    sf, sr = _resolve_openapi_schema_props(props[wk], components, depth + 1)
                    if sf:
                        fields.update(sf)
                        req_fields.update(sr)
        if not fields:
            fields.update(str(k) for k in props.keys())
            for r in (schema.get("required") or ()):
                if isinstance(r, str):
                    req_fields.add(r)
    return fields, req_fields


def parse_openapi_snapshot(fp: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(read_text(fp))
    except Exception:
        return []
    if not isinstance(data, dict) or not isinstance(data.get("paths"), dict):
        return []
    comps = (data.get("components") or {}).get("schemas") or data.get("definitions") or {}
    if not isinstance(comps, dict):
        comps = {}
    base_path = str(data.get("basePath") or "").rstrip("/")
    eps: list[dict[str, Any]] = []
    http_verbs = {"get", "post", "put", "delete", "patch", "head", "options"}
    for raw_path, item in data["paths"].items():
        if not isinstance(item, dict):
            continue
        full_p = _join_url_parts(base_path, raw_path)
        for verb, op in item.items():
            if verb.lower() not in http_verbs or not isinstance(op, dict):
                continue
            resp_fields: set[str] = set()
            for status_code in ("200", "201", "default"):
                r_obj = (op.get("responses") or {}).get(status_code)
                if not isinstance(r_obj, dict):
                    continue
                content = r_obj.get("content") or {}
                r_schema = (
                    (content.get("application/json") or {}).get("schema")
                    or (content.get("*/*") or {}).get("schema")
                    or r_obj.get("schema")
                )
                rf, _ = _resolve_openapi_schema_props(r_schema, comps)
                resp_fields.update(rf)
            req_fields: set[str] = set()
            req_required: set[str] = set()
            rb = op.get("requestBody")
            if isinstance(rb, dict):
                rb_content = rb.get("content") or {}
                rb_schema = (
                    (rb_content.get("application/json") or {}).get("schema")
                    or (rb_content.get("*/*") or {}).get("schema")
                )
                qf, qr = _resolve_openapi_schema_props(rb_schema, comps)
                req_fields.update(qf)
                req_required.update(qr)
            for param in (op.get("parameters") or ()):
                if isinstance(param, dict) and param.get("in") == "body":
                    qf, qr = _resolve_openapi_schema_props(param.get("schema"), comps)
                    req_fields.update(qf)
                    req_required.update(qr)
            op_id = str(op.get("operationId") or "")
            tags = op.get("tags") or []
            ctrl_hint = str(tags[0]) if tags else "OpenAPISnapshot"
            ep: dict[str, Any] = {
                "method": verb.upper(),
                "path": full_p,
                "controller": ctrl_hint,
                "handler": op_id,
                "file": fp.name,
                "parser": "openapi",
            }
            if resp_fields:
                ep["schemaResponseFields"] = sorted(resp_fields)
            if req_fields:
                ep["schemaRequestFields"] = sorted(req_fields)
            if req_required:
                ep["schemaRequiredFields"] = sorted(req_required)
            eps.append(ep)
    return eps


def parse_spring_actuator_mappings(fp: Path) -> list[dict[str, Any]]:
    """Parse Spring Boot Actuator `/actuator/mappings` JSON snapshot."""
    try:
        data = json.loads(read_text(fp))
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    eps: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    contexts = data.get("contexts")
    if not isinstance(contexts, dict):
        return []
    for ctx_val in contexts.values():
        if not isinstance(ctx_val, dict):
            continue
        disp = ((ctx_val.get("mappings") or {}).get("dispatcherServlets") or {})
        if not isinstance(disp, dict):
            continue
        for entries in disp.values():
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict):
                    continue
                det = item.get("details") or {}
                if not isinstance(det, dict):
                    continue
                hm = det.get("handlerMethod") or {}
                cls_fqn = str(hm.get("className") or "")
                handler_nm = str(hm.get("name") or "")
                if cls_fqn.startswith(("org.springframework.", "org.springdoc.", "springfox.")):
                    continue
                simple_cls = cls_fqn.rsplit(".", 1)[-1] if cls_fqn else "ActuatorHandler"
                rmc = det.get("requestMappingConditions") or {}
                patterns = rmc.get("patterns") or []
                methods = rmc.get("methods") or ["ANY"]
                for pat in patterns:
                    if not isinstance(pat, str) or pat.startswith(("/error", "/actuator", "/swagger", "/v3/api-docs")):
                        continue
                    for m in methods:
                        verb = str(m).upper() or "ANY"
                        key = (verb, pat, simple_cls)
                        if key in seen:
                            continue
                        seen.add(key)
                        eps.append({
                            "method": verb,
                            "path": _join_url_parts(pat),
                            "controller": simple_cls,
                            "handler": handler_nm,
                            "file": fp.name,
                            "parser": "actuator",
                        })
    return eps


def load_external_snapshots(
    root: Path,
    prof: dict[str, Any],
    openapi_paths: list[str] | None = None,
    actuator_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Load optional OpenAPI/Swagger and Spring Actuator `/actuator/mappings` JSON snapshots."""
    snap_cfg = prof.get("snapshots") or {}
    oa_list = list(openapi_paths or []) + list(snap_cfg.get("openapi") or [])
    act_list = list(actuator_paths or []) + list(snap_cfg.get("actuator") or [])
    # Auto-detect `.cotouch/snapshots/*.json` if present (non-invasive)
    auto_dir = root / ".cotouch" / "snapshots"
    if auto_dir.is_dir():
        for jp in sorted(auto_dir.glob("*.json")):
            low = jp.name.lower()
            if "actuator" in low or "mapping" in low:
                act_list.append(str(jp))
            elif "openapi" in low or "swagger" in low:
                oa_list.append(str(jp))

    endpoints: list[dict[str, Any]] = []
    sources: list[str] = []
    seen_files: set[str] = set()

    for raw_p in oa_list:
        fp = Path(raw_p) if Path(raw_p).is_absolute() else (root / raw_p)
        if fp.is_file() and str(fp.resolve()) not in seen_files:
            seen_files.add(str(fp.resolve()))
            parsed = parse_openapi_snapshot(fp)
            if parsed:
                endpoints.extend(parsed)
                sources.append(f"openapi:{fp.name}({len(parsed)})")

    for raw_p in act_list:
        fp = Path(raw_p) if Path(raw_p).is_absolute() else (root / raw_p)
        if fp.is_file() and str(fp.resolve()) not in seen_files:
            seen_files.add(str(fp.resolve()))
            parsed = parse_spring_actuator_mappings(fp)
            if parsed:
                endpoints.extend(parsed)
                sources.append(f"actuator:{fp.name}({len(parsed)})")

    return {"endpoints": endpoints, "sources": sources}
