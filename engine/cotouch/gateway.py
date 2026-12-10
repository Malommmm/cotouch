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
    r"""(?:['"`](\^?/[A-Za-z0-9_./:-]+)['"`])\s*:\s*\{""",
)
_VITE_REWRITE_RE = re.compile(
    r"""rewrite\s*:\s*(?:\(?\s*[A-Za-z_$]\w*\s*\)?\s*=>|function\s*\([^)]*\)\s*\{)[\s\S]{0,220}?\.replace\s*\(\s*(?:/([^/]+)/[gim]*|new\s+RegExp\s*\(\s*['"`]([^'"`]+)['"`]\s*\)|['"`]([^'"`]+)['"`])\s*,\s*['"`]([^'"`]*)['"`]\s*\)"""
)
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


def _parse_js_proxy_rewrites(txt: str, file_label: str) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    # 1. Vite / Vue CLI / Webpack proxy blocks
    if "proxy" in txt:
        for m in _PROXY_BLOCK_KEY_RE.finditer(txt):
            key = m.group(1)
            prefix = key.lstrip("^")
            if not prefix.startswith("/") or len(prefix) < 2:
                continue
            body = _balanced_brace_slice(txt, m.end() - 1, limit=1600)
            if "target" not in body and "rewrite" not in body and "pathRewrite" not in body:
                continue
            tm = re.search(r"""target\s*:\s*['"`]([^'"`]+)['"`]""", body)
            target_hint = tm.group(1) if tm else ""
            matched_any = False
            rm = _VITE_REWRITE_RE.search(body)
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
            pm = _PATH_REWRITE_BLOCK_RE.search(body)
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
    seen_keys: set[tuple[str, str, str, int]] = set()

    def _add_rule(r: dict[str, Any]) -> None:
        key = (
            str(r.get("matchPrefix") or ""),
            str(r.get("regexPattern") or ""),
            str(r.get("replacement") or ""),
            int(r.get("stripSegments") or 0),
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
        for cfg in _iter_gateway_config_files(rpath):
            rel = cfg.relative_to(rpath).as_posix()
            flabel = f"{alias}:{rel}" if alias else rel
            txt = read_text(cfg)
            if not txt:
                continue
            low = cfg.name.lower()
            if low.endswith((".ts", ".js", ".mjs", ".cjs")):
                for r in _parse_js_proxy_rewrites(txt, flabel):
                    _add_rule(r)
            elif low.endswith((".yml", ".yaml")):
                for r in _parse_spring_gateway_yaml(txt, flabel):
                    _add_rule(r)
            elif low.endswith(".conf"):
                for r in _parse_nginx_conf(txt, flabel):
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


def rewrite_url_candidates(
    raw_url: str,
    rewrites: list[dict[str, Any]],
    strip_prefixes: list[str],
    normalize_fn: Callable[[str, list[str]], str],
) -> list[tuple[str, str | None]]:
    """Return ordered `(normalized_url, rule_label_or_None)` candidates (direct + single/chained rewrites)."""
    out: list[tuple[str, str | None]] = []
    seen: set[str] = set()

    def _push(cand: str, label: str | None) -> None:
        if cand and cand not in seen:
            seen.add(cand)
            out.append((cand, label))

    norm_stripped = normalize_fn(raw_url, strip_prefixes)
    norm_raw = normalize_fn(raw_url, [])
    _push(norm_stripped, None)
    _push(norm_raw, None)

    # First-pass gateway/proxy rewrites (applied to raw URL AND strip-normalized URL)
    first_pass: list[tuple[str, str]] = []
    for r in rewrites:
        for base_u in (norm_raw, norm_stripped):
            rw = apply_gateway_rewrite(base_u, r)
            if rw:
                nrw = normalize_fn(rw, [])
                nrw_s = normalize_fn(rw, strip_prefixes)
                lbl = str(r.get("label") or r.get("source") or "rewrite")
                _push(nrw, lbl)
                _push(nrw_s, lbl)
                first_pass.append((nrw, lbl))

    # Second-pass chained rewrite (e.g. Vite `/dev-api` -> `/gateway/order/list` -> Spring Gateway `StripPrefix=2` -> `/list`)
    for mid_u, lbl1 in first_pass[:8]:
        for r in rewrites:
            rw2 = apply_gateway_rewrite(mid_u, r)
            if rw2:
                nrw2 = normalize_fn(rw2, [])
                lbl2 = str(r.get("label") or r.get("source") or "rewrite")
                if lbl2 != lbl1:
                    _push(nrw2, f"{lbl1} -> {lbl2}")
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


def parse_go_routes_with_groups(txt: str, rel: str, stem: str) -> list[dict[str, Any]]:
    """Resolve Gin/Echo/Fiber/Chi Go router groups (`g := app.Group('/admin'); g.Post('/x', h)`)."""
    clean = _GO_COMMENT_RE.sub(lambda m: "\n" * m.group().count("\n"), txt)
    # 1. Collect parent -> prefix bindings from `child := parent.Group("/pfx")`
    parent_of: dict[str, tuple[str, str]] = {}
    for m in _GO_GROUP_ASSIGN_RE.finditer(clean):
        child, parent, pfx = m.group(1), m.group(2).split(".")[-1], m.group(3)
        parent_of[child] = (parent, pfx)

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

    # 2. Track Chi `r.Route("/orders", func(sub chi.Router) { ... })` scoped spans
    scoped_ranges: list[tuple[int, int, str, str]] = []
    for m in _GO_CHI_ROUTE_RE.finditer(clean):
        outer_var, route_pfx, inner_var = m.group(1), m.group(2), m.group(3)
        open_brace = m.end() - 1
        body = _balanced_brace_slice(clean, open_brace, limit=8000)
        base_pfx = _join_url_parts(_resolve_var_prefix(outer_var), route_pfx)
        scoped_ranges.append((open_brace, open_brace + len(body) + 1, inner_var, base_pfx))

    eps: list[dict[str, Any]] = []
    seen_ep: set[tuple[str, str]] = set()

    def _emit(verb: str, full_path: str, handler: str, parser_tag: str) -> None:
        v = verb.upper()
        if v in ("HANDLEFUNC", "HANDLE", "ANY"):
            v = "ANY"
        p = _join_url_parts(full_path)
        key = (v, p)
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
        eps.append(ep)

    # 3. Direct chained `r.Group("/v1").Post("/orders", h)`
    for m in _GO_CHAINED_GROUP_ROUTE_RE.finditer(clean):
        base_v, grp_p, verb, sub_p, hdl = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5) or ""
        full_p = _join_url_parts(_resolve_var_prefix(base_v), grp_p, sub_p)
        _emit(verb, full_p, hdl, "go-group")

    # 4. Standard & grouped route calls (including Go 1.22 ServeMux `"POST /path"` patterns)
    for m in _GO_ROUTE_CALL_RE.finditer(clean):
        recv, verb, sub_p, hdl = m.group(1), m.group(2), m.group(3).strip(), m.group(4) or ""
        m_go122 = re.match(r"^(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s+(/.*)$", sub_p)
        if m_go122:
            verb = m_go122.group(1)
            sub_p = m_go122.group(2)
        if not sub_p.startswith("/") and recv not in parent_of:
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
            _emit(verb, _join_url_parts(base_pfx, sub_p), hdl, "go-group")
        elif sub_p.startswith("/"):
            _emit(verb, sub_p, hdl, "go-group" if recv in ("r", "e", "app", "router", "mux", "http", "api", "v1", "v2") else "heuristic")
    return eps


# ----------------------------------------------------------------------------- gRPC .proto & Stubs

_PROTO_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.M)
_PROTO_SVC_RE = re.compile(r"\bservice\s+([A-Za-z_]\w*)\s*\{")
_PROTO_RPC_RE = re.compile(
    r"\brpc\s+([A-Za-z_]\w*)\s*\(\s*(?:stream\s+)?([A-Za-z0-9_.]+)\s*\)\s*returns\s*\(\s*(?:stream\s+)?([A-Za-z0-9_.]+)\s*\)"
)
_PROTO_MSG_RE = re.compile(r"\bmessage\s+([A-Za-z_]\w*)\s*\{")
_PROTO_FIELD_RE = re.compile(
    r"^\s*(?:repeated\s+|optional\s+)?(?:map<[^>]+>|[A-Za-z0-9_.]+)\s+([a-zA-Z_]\w*)\s*=\s*\d+",
    re.M,
)

_GRPC_GO_CLIENT_RE = re.compile(r"\bNew([A-Z]\w+)Client\s*\(")
_GRPC_GO_SERVER_RE = re.compile(r"\bRegister([A-Z]\w+)Server\s*\(")
_GRPC_JAVA_CLIENT_RE = re.compile(r"\b([A-Z]\w+?)(?:BlockingStub|FutureStub|Stub)\b")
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
