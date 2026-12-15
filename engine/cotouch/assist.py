"""Authoring & maintenance assistance: `doctor` (Mode 0), `draft` (node skeleton generator),
and `fix-anchors` (Git rename auto-repair + high-confidence fuzzy suggestions + density slimming)."""
from __future__ import annotations

import collections
import difflib
import re
from pathlib import Path
from typing import Any, Iterable

from .common import WIKILINK_RE, _git, anchor_regex, is_git_repo, read_text, walk_source
from .profile import load_profile, siblings
from .scan import is_production_source, scan
from .ts_ast import ast_backend_status
from .verify import _ApiIndex, expand_slugs
from .watermark import _primary_state, load_state

_STRUCTURAL_COL_KEEP_RE = re.compile(
    r"(?:^id$|_id$|status|state|stage|phase|version|lock|lease|deleted|revoked|cancelled|round|type|code|year)",
    re.I,
)
_LAYER_DIRS = {
    "src", "main", "java", "kotlin", "resources", "mapper", "mappers", "internal", "api",
    "controller", "controllers", "admin", "app", "service", "services", "impl", "dal",
    "dao", "repository", "repositories", "domain", "model", "models", "entity", "entities",
    "dataobject", "vo", "dto", "schemas", "convert", "enums", "adapter", "port", "ports",
    "routes", "routers", "handlers", "views", "pages", "components", "composables", "stores", "utils",
}


# ----------------------------------------------------------------------------- doctor (Mode 0)

_REPO_IDENTITY_STOPWORDS = {
    "ui", "web", "fe", "frontend", "front", "admin", "app", "mobile", "h5", "mp", "mini",
    "portal", "console", "dashboard", "client", "server", "backend", "be", "service",
    "services", "api", "boot", "cloud", "pro", "plus", "new", "vue", "vue2", "vue3",
    "react", "next", "nuxt", "vite", "ts", "js", "java", "go", "py", "python", "master",
    "main", "dev", "v1", "v2", "v3", "parent", "root", "framework", "module", "modules",
    "common", "core", "system", "starter", "dependencies", "bom", "org", "com", "net",
    "io", "cn", "github", "gitee", "gitlab", "apache", "springframework", "maven",
}


def _is_uniapp_repo(repo_dir: Path) -> bool:
    return (
        ((repo_dir / "pages.json").is_file() and (repo_dir / "manifest.json").is_file())
        or ((repo_dir / "src/pages.json").is_file() and (repo_dir / "src/manifest.json").is_file())
    )


def _repo_stack_kind(repo_dir: Path) -> str:
    has_be = any(
        (repo_dir / f).is_file()
        for f in ("pom.xml", "build.gradle", "build.gradle.kts", "go.mod", "pyproject.toml", "requirements.txt", "manage.py")
    )
    if not has_be:
        # Multi-module JVM/Go repo where pom.xml or go.mod lives one level down
        try:
            for c in repo_dir.iterdir():
                if c.is_dir() and not c.name.startswith(".") and ((c / "pom.xml").is_file() or (c / "build.gradle").is_file()):
                    has_be = True
                    break
        except OSError:
            pass
    has_fe = _is_uniapp_repo(repo_dir) or (
        (repo_dir / "package.json").is_file() and (
            (repo_dir / "src").is_dir()
            or any(
                (repo_dir / f).is_file()
                for f in ("vite.config.ts", "vite.config.js", "vue.config.js", "next.config.js", "next.config.mjs", "next.config.ts", "nuxt.config.ts")
            )
        )
    )
    if has_be and has_fe:
        return "fullstack"
    if has_be:
        return "be"
    if has_fe:
        return "fe"
    return ""


def _repo_identity_tokens(repo_dir: Path) -> set[str]:
    toks: set[str] = {
        t for t in re.split(r"[^a-z0-9]+", repo_dir.name.lower())
        if len(t) >= 3 and t not in _REPO_IDENTITY_STOPWORDS
    }
    try:
        prefix_counts: collections.Counter[str] = collections.Counter()
        for c in repo_dir.iterdir():
            if c.is_dir() and not c.name.startswith(".") and "-" in c.name:
                lead = c.name.lower().split("-", 1)[0]
                if len(lead) >= 3 and lead not in _REPO_IDENTITY_STOPWORDS:
                    prefix_counts[lead] += 1
        for lead, cnt in prefix_counts.items():
            if cnt >= 2:
                toks.add(lead)
    except OSError:
        pass
    pom = repo_dir / "pom.xml"
    if pom.is_file():
        try:
            head = pom.read_text(encoding="utf-8", errors="replace")[:2500].lower()
            for m in re.findall(r"<(?:groupId|artifactId)>([^<]+)</(?:groupId|artifactId)>", head)[:4]:
                for t in re.split(r"[^a-z0-9]+", m):
                    if len(t) >= 4 and t not in _REPO_IDENTITY_STOPWORDS:
                        toks.add(t)
        except OSError:
            pass
    pkg_json = repo_dir / "package.json"
    if pkg_json.is_file():
        try:
            head = pkg_json.read_text(encoding="utf-8", errors="replace")[:2048].lower()
            nm = re.search(r'"name"\s*:\s*"([^"]+)"', head)
            if nm:
                for t in re.split(r"[^a-z0-9]+", nm.group(1)):
                    if len(t) >= 3 and t not in _REPO_IDENTITY_STOPWORDS:
                        toks.add(t)
        except OSError:
            pass
    return toks


def _discover_candidate_siblings(root: Path) -> dict[str, dict[str, Any]]:
    parent = root.parent
    if not parent.is_dir():
        return {}
    base = root.name.lower()
    root_kind = _repo_stack_kind(root)
    if not root_kind:
        return {}
    root_toks = _repo_identity_tokens(root)
    out: dict[str, dict[str, Any]] = {}
    try:
        entries = sorted(parent.iterdir())
    except OSError:
        return {}
    if len(entries) > 60:
        return {}
    for p in entries:
        if not p.is_dir() or p == root or p.name.startswith("."):
            continue
        nl = p.name.lower()
        p_kind = _repo_stack_kind(p)
        if not p_kind:
            continue
        complementary = (
            (root_kind in ("be", "fullstack") and p_kind == "fe")
            or (root_kind == "fe" and p_kind in ("be", "fullstack"))
        )
        if not complementary:
            continue
        p_toks = _repo_identity_tokens(p)
        matched = nl.startswith(base + "-") or base.startswith(nl + "-") or bool(root_toks and (root_toks & p_toks))
        if not matched:
            continue
        if p_kind in ("be", "fullstack"):
            base_alias = "backend"
            src_base = ""
        else:
            base_alias = "admin" if "admin" in nl else ("web" if any(x in nl for x in ("web", "fe", "frontend", "ui")) else re.sub(r"[^a-z0-9_]", "_", nl)[:16])
            src_base = "src" if (p / "src").is_dir() and not (p / "pages.json").is_file() else ""
        alias = base_alias
        idx = 2
        while alias in out:
            alias = f"{base_alias}{idx}"
            idx += 1
        out[alias] = {"path": f"../{p.name}", "readOnly": False, "srcBase": src_base, "kind": p_kind}
    return out


def run_doctor(
    root: Path,
    graph_dir: Path,
    repo_args: list[str] | None = None,
    discover_peers: bool = False,
) -> dict[str, Any]:
    has_profile = (graph_dir / "_meta/project-profile.json").is_file()
    prof = load_profile(root, graph_dir, repo_args or [], required=False)
    if discover_peers and not has_profile and not prof.get("siblingRepos"):
        prof["siblingRepos"] = _discover_candidate_siblings(root)
    sib = siblings(root, prof)
    inv = scan(root, prof, sib, use_cache=True)

    code_exts = {".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue", ".xml", ".sql"}
    prod_files = 0
    approx_loc = 0
    primary_ext_counts: collections.Counter[str] = collections.Counter()
    sib_ext_counts: collections.Counter[str] = collections.Counter()
    for r in inv["primaryRels"]:
        ext = "." + r.rsplit(".", 1)[-1].lower() if "." in r else ""
        if ext in code_exts and is_production_source(r):
            prod_files += 1
            primary_ext_counts[ext] += 1
            fp = root / r
            if fp.is_file():
                approx_loc += read_text(fp).count("\n") + 1

    sib_prod_files = 0
    for alias, s in sib.items():
        if not s["available"]:
            continue
        si = inv["siblings"].get(alias, {})
        for r in si.get("files", ()):
            ext = "." + r.rsplit(".", 1)[-1].lower() if "." in r else ""
            if ext in code_exts and not r.endswith((".spec.ts", ".test.ts")):
                sib_prod_files += 1
                sib_ext_counts[ext] += 1

    is_uniapp = _is_uniapp_repo(root)
    stacks: list[str] = []
    has_next_or_nuxt = any(
        (root / cfg).is_file()
        for cfg in ("next.config.js", "next.config.mjs", "next.config.ts", "nuxt.config.ts", "nuxt.config.js")
    ) or any("/app/" in f"/{r}" and r.endswith(("/page.tsx", "/page.jsx", "/route.ts", "/route.js")) for r in inv["primaryRels"])
    has_nest_ctrl = any(
        r.endswith(".ts") and (root / r).is_file() and "@Controller" in read_text(root / r)
        for r in inv["primaryRels"][:400]
    )
    primary_has_jvm = bool(primary_ext_counts[".java"] or primary_ext_counts[".kt"])
    primary_has_vue = bool(primary_ext_counts[".vue"] or primary_ext_counts[".nvue"] or primary_ext_counts[".uvue"])
    if is_uniapp:
        stacks.append("uni-app")
    if primary_has_jvm:
        stacks.append("spring-mybatis" if inv["mapperXmls"] else "jvm-spring")
    if primary_ext_counts[".py"]:
        stacks.append("python")
    if has_next_or_nuxt:
        stacks.append("nextjs")
    if primary_ext_counts[".ts"] or primary_ext_counts[".tsx"] or (primary_has_jvm and (sib_ext_counts[".ts"] or sib_ext_counts[".tsx"])):
        stacks.append("typescript")
    if (primary_ext_counts[".tsx"] or primary_ext_counts[".jsx"]) and not primary_has_vue and not is_uniapp:
        stacks.append("react")
    if primary_has_vue or (primary_has_jvm and (sib_ext_counts[".vue"] or sib_ext_counts[".nvue"] or sib_ext_counts[".uvue"])):
        stacks.append("vue")
    if primary_ext_counts[".go"]:
        stacks.append("go")
    if inv["tables"]:
        stacks.append("sql-schema")
    if inv["tla"]:
        stacks.append("tla-plus")

    avail_sibs = sum(1 for s in sib.values() if s["available"])
    multi_q = len(inv["multiQueryTables"])
    hotspots = len(inv["stateHotspots"])
    tla_cnt = len(inv["tla"])
    fe_route_cnt = len(inv.get("feRoutes", {}))
    fe_store_cnt = len(inv.get("feStores", {}))

    score = 0
    reasons: list[str] = []
    if approx_loc >= 25_000:
        score += 2
        reasons.append(f"large primary codebase (~{approx_loc:,} LOC across {prod_files} production files)")
    elif approx_loc >= 5_000:
        score += 1
        reasons.append(f"medium primary codebase (~{approx_loc:,} LOC)")
    if avail_sibs >= 1:
        score += 2
        reasons.append(f"{avail_sibs} sibling repository/repositories detected ({', '.join(a for a, s in sib.items() if s['available'])})")
    if multi_q >= 3:
        score += 2
        reasons.append(f"{multi_q} database tables queried/written across >=3 Mapper XMLs")
    elif multi_q >= 1:
        score += 1
        reasons.append(f"{multi_q} shared multi-XML table(s)")
    if fe_route_cnt >= 10:
        score += 2
        reasons.append(f"{fe_route_cnt} frontend page routes")
    elif fe_route_cnt >= 3:
        score += 1
        reasons.append(f"{fe_route_cnt} frontend page routes")
    if fe_store_cnt >= 3:
        score += 2
        reasons.append(f"{fe_store_cnt} shared frontend state stores")
    elif fe_store_cnt >= 1:
        score += 1
        reasons.append(f"{fe_store_cnt} shared frontend state store(s)")
    if hotspots >= 5:
        score += 2
        reasons.append(f"{hotspots} implicit state-machine hotspot files")
    elif hotspots >= 2:
        score += 1
        reasons.append(f"{hotspots} implicit state-machine hotspot files")
    if tla_cnt >= 1:
        score += 2
        reasons.append(f"{tla_cnt} TLA+ formal specification(s) present")

    existing_graph = (graph_dir / "README.md").is_file()
    if existing_graph:
        verdict = "LEVEL_1_ACTIVE"
        recommended_level = 1
        recommended_cmd = "cotouch verify && cotouch setup"
        advice = "Existing governed domain graph detected (`docs/cotouch/`). Run `cotouch setup` for live IDE guardrails and keep `verify`/`advance` active in CI."
    elif tla_cnt >= 1 or (approx_loc >= 50_000 and hotspots >= 5 and score >= 7):
        verdict = "LEVEL_0_WITH_OPTIONAL_GATES"
        recommended_level = 0
        recommended_cmd = "cotouch setup"
        advice = (
            "Start with Level-0 Zero-Doc (`cotouch setup`, then `brief`/`check-diff` — zero Markdown docs required). "
            "Because this repo has TLA+ specs or high state-machine criticality, you may optionally add Level-1/2 CI watermark gates (`cotouch init --preset auto`) for core modules later."
        )
    elif score <= 1:
        verdict = "LEVEL_0_COMPACT"
        recommended_level = 0
        recommended_cmd = "cotouch setup"
        advice = "Compact codebase with low cross-layer coupling. Use Level-0 Zero-Doc (`cotouch setup`, or ad-hoc `brief`/`check-diff`) directly with zero Markdown docs."
    else:
        verdict = "LEVEL_0_ZERO_DOC"
        recommended_level = 0
        recommended_cmd = "cotouch setup"
        advice = "Level-0 Zero-Doc recommended: run `cotouch setup` inside the repo root and use `brief`/`check-diff`/`shape-check` directly with zero Markdown docs or config overhead."

    preset = (
        "spring-mybatis-vue" if ("spring-mybatis" in stacks and "vue" in stacks) else
        "spring-mybatis" if "spring-mybatis" in stacks else
        "uni-app" if ("uni-app" in stacks and not primary_has_jvm) else
        "fastapi" if ("python" in stacks and inv["endpoints"]) else
        "go" if "go" in stacks else
        "nextjs" if ("nextjs" in stacks or (fe_route_cnt and inv["endpoints"] and not has_nest_ctrl)) else
        "nestjs" if has_nest_ctrl else
        "vue" if "vue" in stacks else
        "react" if "react" in stacks else
        "nestjs" if ("typescript" in stacks and inv["endpoints"]) else
        "generic"
    )
    return {
        "ok": True,
        "verdict": verdict,
        "recommendedLevel": recommended_level,
        "recommendedCommand": recommended_cmd,
        "complexityScore": score,
        "advice": advice,
        "recommendedPreset": preset,
        "existingGraphDetected": existing_graph,
        "existingProfileDetected": has_profile,
        "astBackend": ast_backend_status(),
        "detectedStacks": stacks,
        "signals": {
            "primaryProductionFiles": prod_files,
            "primaryApproxLoc": approx_loc,
            "siblingReposAvailable": avail_sibs,
            "siblingProductionFiles": sib_prod_files,
            "endpoints": len(inv["endpoints"]),
            "feRoutes": fe_route_cnt,
            "feStores": fe_store_cnt,
            "tables": len(inv["tables"]),
            "mapperXmls": len(inv["mapperXmls"]),
            "multiQueryTables": multi_q,
            "stateHotspots": hotspots,
            "tlaSpecs": tla_cnt,
        },
        "reasons": reasons,
    }


# ----------------------------------------------------------------------------- fix-anchors

def _best_fuzzy(query: str, pool: Iterable[str], min_ratio: float = 0.80, min_gap: float = 0.05) -> tuple[str | None, float]:
    cands = sorted({c for c in pool if c})
    if not cands or not query:
        return None, 0.0
    scored = sorted(((difflib.SequenceMatcher(None, query.lower(), c.lower()).ratio(), c) for c in cands), reverse=True)
    top_r, top_c = scored[0]
    if top_r < min_ratio:
        return None, top_r
    if len(scored) > 1 and (top_r - scored[1][0]) < min_gap:
        return None, top_r
    return top_c, top_r


def _collect_git_renames(repo: Path, base_ref: str = "") -> list[tuple[str, str]]:
    if not is_git_repo(repo):
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    refs = [r for r in (base_ref, "HEAD~15", "HEAD") if r]
    for ref in refs:
        proc = _git(repo, "diff", "-M55%", "--name-status", ref)
        if proc.returncode != 0:
            continue
        for ln in proc.stdout.splitlines():
            parts = ln.strip().split("\t")
            if len(parts) >= 3 and parts[0].startswith("R"):
                pair = (parts[1].strip(), parts[2].strip())
                if pair not in seen:
                    seen.add(pair)
                    pairs.append(pair)
        if pairs:
            break
    return pairs


def fix_anchors(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    since_ref: str = "",
    apply: bool = False,
    include_inferred: bool = False,
    advise_density: bool = False,
) -> dict[str, Any]:
    inv = scan(root, prof, sib, use_cache=True)
    state = load_state(graph_dir) or {}
    prim_base = since_ref or _primary_state(state).get("baseCommitSha") or ""

    rename_java: dict[str, str] = {}
    rename_xml: dict[str, str] = {}
    rename_code: dict[str, str] = {}
    rename_wiki: dict[str, str] = {}
    rel_g = graph_dir.relative_to(root).as_posix().rstrip("/") + "/" if graph_dir.is_relative_to(root) else ""

    for old_p, new_p in _collect_git_renames(root, prim_base):
        if old_p.endswith((".java", ".kt")) and new_p.endswith((".java", ".kt")):
            rename_java[Path(old_p).stem] = Path(new_p).stem
        if old_p.endswith(".xml") and new_p.endswith(".xml"):
            ok = old_p.split("resources/", 1)[-1] if "resources/" in old_p else old_p
            nk = new_p.split("resources/", 1)[-1] if "resources/" in new_p else new_p
            rename_xml[ok] = nk
        rename_code[old_p] = new_p
        if rel_g and old_p.startswith(rel_g) and new_p.startswith(rel_g) and old_p.endswith(".md") and new_p.endswith(".md"):
            rename_wiki[old_p[len(rel_g):-3]] = new_p[len(rel_g):-3]

    rename_sib: dict[str, dict[str, str]] = {}
    for alias, s in sib.items():
        if not s["available"]:
            continue
        s_base = (state.get("repos", {}).get(alias) or {}).get("lastSyncedSha") or ""
        sb = (s.get("srcBase") or "").strip("/")
        rmap: dict[str, str] = {}
        for old_p, new_p in _collect_git_renames(s["abs"], s_base):
            o_sub = old_p[len(sb) + 1:] if sb and old_p.startswith(sb + "/") else old_p
            n_sub = new_p[len(sb) + 1:] if sb and new_p.startswith(sb + "/") else new_p
            rmap[o_sub] = n_sub
        rename_sib[alias] = rmap

    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    slugs = prof.get("slugExpansions", {})
    api = _ApiIndex(inv["endpoints"])
    ep_pool = [f"{e['method']} {e['path']}" for e in inv["endpoints"]]
    md_files = sorted(p for p in graph_dir.rglob("*.md") if not any(seg.startswith(".") for seg in p.relative_to(graph_dir).parts))
    node_stems = {p.relative_to(graph_dir).as_posix()[:-3] for p in md_files}

    repairs: list[dict[str, Any]] = []
    density_advice: list[dict[str, Any]] = []
    d_warn = float(prof.get("anchorDensityWarn", 1.0) or 0.0)
    files_modified = 0

    for md in md_files:
        rel = md.relative_to(graph_dir).as_posix()
        raw = read_text(md)
        replacements: dict[str, tuple[str, str, str]] = {}  # old_literal -> (new_literal, confidence, source)

        # 1. Wikilinks
        for wm in WIKILINK_RE.finditer(raw):
            target = wm.group(1).strip()
            t_stem = target[:-3] if target.endswith(".md") else target
            if t_stem in node_stems:
                continue
            full_tok = wm.group(0)
            suffix = full_tok[2 + len(wm.group(1)):]  # preserves #heading|alias]]
            if t_stem in rename_wiki and rename_wiki[t_stem] in node_stems:
                replacements[full_tok] = (f"[[{rename_wiki[t_stem]}{suffix}", "EXTRACTED", "git-rename")
            else:
                cand, ratio = _best_fuzzy(t_stem, node_stems)
                if cand:
                    replacements[full_tok] = (f"[[{cand}{suffix}", "INFERRED", f"fuzzy({ratio:.2f})")

        # 2. Typed anchors
        db_col_anchors: dict[str, list[str]] = collections.defaultdict(list)
        db_table_anchored: set[str] = set()
        n_anchors = 0

        for am in a_re.finditer(raw):
            n_anchors += 1
            full_tok = am.group(0)
            kind, spec = am.group(1), am.group(2).strip()
            if kind in ("be-java", "be-port", "be-gate"):
                cls_part, sep, member = spec.partition("#")
                simple = re.split(r"[./]", cls_part.strip())[-1]
                if not inv["javaByName"].get(simple):
                    if simple in rename_java and inv["javaByName"].get(rename_java[simple]):
                        new_cls = cls_part.strip()[:-len(simple)] + rename_java[simple]
                        replacements[full_tok] = (f"`@{kind}:{new_cls}{sep}{member}`", "EXTRACTED", "git-rename")
                    else:
                        cand, ratio = _best_fuzzy(simple, inv["javaByName"].keys())
                        if cand:
                            new_cls = cls_part.strip()[:-len(simple)] + cand
                            replacements[full_tok] = (f"`@{kind}:{new_cls}{sep}{member}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif kind in ("be-py", "be-go", "be-ts", "fe-view", "fe-file", "fe-api"):
                fpart, sep, sym = spec.partition("#")
                fp_clean = fpart.strip()
                if not (root / fp_clean).is_file():
                    if fp_clean in rename_code and (root / rename_code[fp_clean]).is_file():
                        replacements[full_tok] = (f"`@{kind}:{rename_code[fp_clean]}{sep}{sym}`", "EXTRACTED", "git-rename")
                    else:
                        cand, ratio = _best_fuzzy(fp_clean, inv["primaryRels"])
                        if cand:
                            replacements[full_tok] = (f"`@{kind}:{cand}{sep}{sym}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif kind == "fe-store":
                spart, sep, sym = spec.partition("#")
                sclean = spart.strip()
                fe_stores = inv.get("feStores", {})
                if sclean not in fe_stores and not (root / sclean).is_file():
                    if sclean in rename_code and (root / rename_code[sclean]).is_file():
                        replacements[full_tok] = (f"`@fe-store:{rename_code[sclean]}{sep}{sym}`", "EXTRACTED", "git-rename")
                    else:
                        cand, ratio = _best_fuzzy(sclean, list(fe_stores.keys()) + list(inv["primaryRels"]))
                        if cand:
                            replacements[full_tok] = (f"`@fe-store:{cand}{sep}{sym}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif kind == "fe-route":
                raw_rp = spec.split("(", 1)[0].strip()
                norm_rp = re.sub(r":([A-Za-z_]\w*)", r"{\1}", raw_rp)
                norm_rp = re.sub(r"/+", "/", norm_rp).rstrip("/") or "/"
                fe_routes = inv.get("feRoutes", {})
                if fe_routes and norm_rp not in fe_routes and not norm_rp.endswith("/*"):
                    cand, ratio = _best_fuzzy(norm_rp, fe_routes.keys(), min_ratio=0.82)
                    if cand:
                        replacements[full_tok] = (f"`@fe-route:{cand}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif kind == "be-xml":
                xpart, sep, sql_id = spec.partition("#")
                xclean = xpart.strip()
                if "{" not in xclean:
                    xi = inv["mapperXmls"].get(xclean)
                    if xi is None:
                        if xclean in rename_xml and rename_xml[xclean] in inv["mapperXmls"]:
                            replacements[full_tok] = (f"`@be-xml:{rename_xml[xclean]}{sep}{sql_id}`", "EXTRACTED", "git-rename")
                        else:
                            cand, ratio = _best_fuzzy(xclean, inv["mapperXmls"].keys())
                            if cand:
                                replacements[full_tok] = (f"`@be-xml:{cand}{sep}{sql_id}`", "INFERRED", f"fuzzy({ratio:.2f})")
                    elif sql_id.strip() and sql_id.strip() not in xi["sqlIds"]:
                        cand, ratio = _best_fuzzy(sql_id.strip(), xi["sqlIds"])
                        if cand:
                            replacements[full_tok] = (f"`@be-xml:{xclean}#{cand}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif kind == "be-db":
                tname, sep, cname = spec.lower().partition(".")
                tname, cname = tname.strip(), cname.strip()
                if not cname:
                    db_table_anchored.add(tname)
                else:
                    db_col_anchors[tname].append(cname)
                if inv["tables"]:
                    if tname not in inv["tables"]:
                        cand, ratio = _best_fuzzy(tname, inv["tables"].keys())
                        if cand:
                            replacements[full_tok] = (f"`@be-db:{cand}{sep}{cname}`", "INFERRED", f"fuzzy({ratio:.2f})")
                    elif cname and cname != "*" and inv["tables"][tname] and cname not in inv["tables"][tname]:
                        cand, ratio = _best_fuzzy(cname, inv["tables"][tname])
                        if cand:
                            replacements[full_tok] = (f"`@be-db:{tname}.{cand}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif kind == "be-api":
                parts = spec.split(None, 1)
                if len(parts) == 2 and "{" not in parts[1] and "*" not in parts[1]:
                    verb, pat = parts[0].upper(), parts[1].strip()
                    if inv["endpoints"] and not api.match(verb, pat, slugs):
                        cand, ratio = _best_fuzzy(f"{verb} {pat}", ep_pool, min_ratio=0.84)
                        if cand:
                            replacements[full_tok] = (f"`@be-api:{cand}`", "INFERRED", f"fuzzy({ratio:.2f})")
            elif not kind.endswith("-route") and kind.split("-", 1)[0] in prof.get("anchorRepos", {}):
                alias = prof["anchorRepos"][kind.split("-", 1)[0]]
                si = inv["siblings"].get(alias, {})
                if si.get("available"):
                    fpart, sep, sym = spec.partition("#")
                    fclean = fpart.strip()
                    if not (si["srcRoot"] / fclean).is_file():
                        rmap = rename_sib.get(alias, {})
                        if fclean in rmap and (si["srcRoot"] / rmap[fclean]).is_file():
                            replacements[full_tok] = (f"`@{kind}:{rmap[fclean]}{sep}{sym}`", "EXTRACTED", "git-rename")
                        else:
                            cand, ratio = _best_fuzzy(fclean, si.get("files", ()))
                            if cand:
                                replacements[full_tok] = (f"`@{kind}:{cand}{sep}{sym}`", "INFERRED", f"fuzzy({ratio:.2f})")

        updated = raw
        for old_tok, (new_tok, conf, src) in sorted(replacements.items()):
            will_apply = bool(apply and (conf == "EXTRACTED" or include_inferred))
            repairs.append({"node": rel, "old": old_tok, "new": new_tok, "confidence": conf, "source": src, "applied": will_apply})
            if will_apply:
                updated = updated.replace(old_tok, new_tok)
        if updated != raw:
            md.write_text(updated, encoding="utf-8", newline="\n")
            files_modified += 1

        lines = max(1, raw.count("\n"))
        if advise_density and d_warn > 0 and (n_anchors / lines) > d_warn:
            removable: list[str] = []
            for tname, cols in sorted(db_col_anchors.items()):
                if tname in db_table_anchored or len(cols) >= 2:
                    for c in cols:
                        if not _STRUCTURAL_COL_KEEP_RE.search(c):
                            removable.append(f"@be-db:{tname}.{c}")
            proj = round(max(0, n_anchors - len(removable)) / lines, 2)
            density_advice.append({
                "node": rel,
                "anchors": n_anchors,
                "lines": lines,
                "currentDensity": round(n_anchors / lines, 2),
                "removableScalarDbColumns": len(removable),
                "projectedDensity": proj,
                "sampleRemovable": removable[:12],
                "tip": "Keep table-level `@be-db:<table>` and key/state/version columns; drop scalar column anchors and split `<br>` multi-anchor cells into semantic rows.",
            })

    out: dict[str, Any] = {
        "ok": True,
        "applyMode": apply,
        "includeInferred": include_inferred,
        "proposedCount": len(repairs),
        "appliedCount": sum(1 for r in repairs if r["applied"]),
        "filesModified": files_modified,
        "repairs": repairs,
    }
    if advise_density:
        out["densityAdvice"] = sorted(density_advice, key=lambda x: -x["currentDensity"])
    return out


# ----------------------------------------------------------------------------- draft

def _infer_capability(file_rel: str) -> str:
    parts = [p for p in Path(file_rel).parts[:-1] if p not in (".", "")]
    low_parts = [p.lower() for p in parts]
    for marker in ("module", "modules", "domain", "domains", "features", "apps", "pkg"):
        if marker in low_parts:
            idx = low_parts.index(marker)
            tail = [p for p in parts[idx + 1:] if p.lower() not in _LAYER_DIRS]
            if len(tail) >= 2 and marker == "module":
                return tail[1].lower()
            if tail:
                return tail[0].lower()
    meaningful = [p.lower() for p in parts if p.lower() not in _LAYER_DIRS and not p.lower().startswith(("com", "org", "cn", "io", "net"))]
    return meaningful[-1] if meaningful else "core"


def draft_nodes(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    out_dir: Path | None = None,
    write_to_graph: bool = False,
    max_nodes: int = 25,
) -> dict[str, Any]:
    inv = scan(root, prof, sib, use_cache=True)
    nodes_meta = inv.get("entityNodes", {})
    edges = inv.get("edges", [])

    clusters: dict[str, dict[str, Any]] = collections.defaultdict(
        lambda: {"controllers": set(), "services": set(), "components": set(), "entities": set(),
                 "xmls": set(), "tables": set(), "endpoints": set(), "feFiles": set(),
                 "feViews": set(), "feApis": set(), "feRoutes": set(), "feStores": set(), "hotspots": set()}
    )
    ent_cap: dict[str, str] = {}
    xml_bound_cap: dict[str, str] = {}
    for nid, meta in nodes_meta.items():
        if nid.startswith(("fe:", "route:", "state:store:", "api:")) or meta.get("role") == "mapper_xml":
            continue
        f = meta.get("file", "")
        if not f:
            continue
        cap = _infer_capability(f)
        ent_cap[nid] = cap
        role = meta.get("role", "")
        c = clusters[cap]
        if role == "controller":
            c["controllers"].add(nid)
        elif role == "service":
            c["services"].add(nid)
        elif role in ("component", "job"):
            c["components"].add(nid)
        elif role == "entity":
            c["entities"].add(nid)
            if meta.get("table"):
                c["tables"].add(meta["table"])
        elif role == "fe_view":
            c["feViews"].add(f)
        elif role == "fe_api":
            c["feApis"].add(f)
        elif role == "fe_store":
            c["feStores"].add(f)

    for rpath, rinfo in (inv.get("feRoutes") or {}).items():
        rcap = _infer_capability(rinfo.get("viewFile") or rinfo["file"])
        clusters[rcap]["feRoutes"].add(rpath)
    for sid, sinfo in (inv.get("feStores") or {}).items():
        if ":" not in sinfo["file"]:
            scap = _infer_capability(sinfo["file"])
            clusters[scap]["feStores"].add(sid)

    for e in edges:
        if e["relation"] == "BINDS_XML" and e["source"] in ent_cap:
            xml_bound_cap[e["target"]] = ent_cap[e["source"]]
    for nid, meta in nodes_meta.items():
        if meta.get("role") == "mapper_xml":
            cap = xml_bound_cap.get(nid) or _infer_capability(meta.get("file", ""))
            ent_cap[nid] = cap
            clusters[cap]["xmls"].add(nid[7:])

    for ep in inv["endpoints"]:
        cap = _infer_capability(ep["file"])
        clusters[cap]["endpoints"].add(f"{ep['method']} {ep['path']}")

    for hs in inv["stateHotspots"]:
        cap = _infer_capability(hs["file"])
        clusters[cap]["hotspots"].add((hs["file"], hs["symbol"]))

    # Map XML -> tables and FE -> API -> Controller
    api_to_cap: dict[str, str] = {}
    for e in edges:
        s, t, r = e["source"], e["target"], e["relation"]
        if r == "HANDLED_BY" and t in ent_cap:
            api_to_cap[s] = ent_cap[t]
        elif r in ("READS_TABLE", "WRITES_TABLE", "LOCKS_TABLE", "MAPS_TABLE") and s in ent_cap and t.startswith("db:table:"):
            clusters[ent_cap[s]]["tables"].add(t[9:])

    fe_api_cap: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        if e["relation"] == "CALLS_HTTP" and e["target"] in api_to_cap:
            cap = api_to_cap[e["target"]]
            clusters[cap]["feFiles"].add(e["source"])
            fe_api_cap[e["source"]].add(cap)
    for e in edges:
        if e["relation"] == "FE_IMPORTS" and e["target"] in fe_api_cap:
            for cap in fe_api_cap[e["target"]]:
                clusters[cap]["feFiles"].add(e["source"])

    # Identify cross-capability / multi-XML shared-table lineage candidates
    table_caps: dict[str, set[str]] = collections.defaultdict(set)
    for cap, info in clusters.items():
        for t in info["tables"]:
            table_caps[t].add(cap)
    table_writers: dict[str, set[str]] = collections.defaultdict(set)
    table_readers: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        if e["target"].startswith("db:table:"):
            t = e["target"][9:]
            if e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE"):
                table_writers[t].add(e["source"])
            elif e["relation"] == "READS_TABLE":
                table_readers[t].add(e["source"])

    ranked_caps = sorted(
        clusters.items(),
        key=lambda kv: -(
            len(kv[1]["endpoints"]) * 2
            + len(kv[1]["feRoutes"]) * 2
            + len(kv[1]["services"])
            + len(kv[1]["feViews"])
            + len(kv[1]["tables"])
            + len(kv[1]["feStores"])
        ),
    )[:max_nodes]

    truth_default = f"{prof['graphDir'].strip('/')}/README.md"
    sib_family = {v: k for k, v in prof.get("anchorRepos", {}).items()}
    target_base = graph_dir if write_to_graph else out_dir
    written_files: list[str] = []
    skipped_existing: list[str] = []
    cap_summaries: list[dict[str, Any]] = []

    for cap, info in ranked_caps:
        slug = re.sub(r"[^a-z0-9_-]+", "-", cap.lower()).strip("-") or "core"
        rel_md = f"capabilities/cap-{slug}.md"
        cap_summaries.append({
            "capability": cap,
            "suggestedNode": rel_md,
            "controllers": len(info["controllers"]),
            "endpoints": len(info["endpoints"]),
            "feRoutes": len(info["feRoutes"]),
            "feViews": len(info["feViews"]),
            "feStores": len(info["feStores"]),
            "services": len(info["services"]),
            "entities": len(info["entities"]),
            "xmls": len(info["xmls"]),
            "tables": len(info["tables"]),
            "feFiles": len(info["feFiles"]),
            "stateHotspots": sorted({sym for _, sym in info["hotspots"]})[:10],
        })
        if target_base is not None:
            out_p = target_base / rel_md
            if out_p.exists():
                skipped_existing.append(rel_md)
            else:
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(_render_cap_draft(slug, cap, info, truth_default, sib_family), encoding="utf-8", newline="\n")
                written_files.append(rel_md)

    shared_tables = sorted(
        (t for t in set(table_caps) if len(table_caps[t]) >= 2 or len(table_writers[t] | table_readers[t]) >= 3),
        key=lambda t: -(len(table_caps[t]) * 3 + len(table_writers[t]) * 2 + len(table_readers[t])),
    )[:max(5, max_nodes // 3)]

    lineage_summaries: list[dict[str, Any]] = []
    radar_cfg = prof.get("radar", [])
    for t in shared_tables:
        slug = re.sub(r"[^a-z0-9_-]+", "-", t.lower()).strip("-")
        rel_md = f"lineage/shared-{slug}.md"
        lineage_summaries.append({
            "table": t,
            "suggestedNode": rel_md,
            "sharedAcrossCapabilities": sorted(table_caps[t]),
            "writers": sorted(table_writers[t]),
            "readers": sorted(table_readers[t]),
        })
        if target_base is not None:
            out_p = target_base / rel_md
            if out_p.exists():
                skipped_existing.append(rel_md)
            else:
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(
                    _render_lineage_draft(slug, t, table_caps[t], table_writers[t], table_readers[t], radar_cfg, truth_default),
                    encoding="utf-8", newline="\n",
                )
                written_files.append(rel_md)

    return {
        "ok": True,
        "capabilityClusters": cap_summaries,
        "sharedLineageCandidates": lineage_summaries,
        "writtenFiles": written_files,
        "skippedExistingFiles": skipped_existing,
        "targetDir": str(target_base) if target_base else None,
    }


def _fmt_cls(nid: str) -> str:
    if nid.startswith("be:py:"):
        return f"`@be-py:{nid[6:]}`"
    if nid.startswith("be:ts:"):
        return f"`@be-ts:{nid[6:]}`"
    if nid.startswith("be:go:"):
        return f"`@be-go:{nid[6:]}`"
    if nid.startswith("be:class:"):
        return f"`@be-java:{nid[9:].rsplit('.', 1)[-1]}`"
    return f"`{nid}`"


def _fmt_hotspot(file_rel: str, sym: str) -> str:
    if file_rel.endswith(".py"):
        return f"`@be-py:{file_rel}`"
    if file_rel.endswith(".vue"):
        return f"`@fe-view:{file_rel}`"
    if file_rel.endswith((".tsx", ".jsx")):
        return f"`@fe-view:{file_rel}`"
    if file_rel.endswith((".ts", ".js")):
        return f"`@be-ts:{file_rel}`"
    if file_rel.endswith(".go"):
        return f"`@be-go:{file_rel}`"
    return f"`@be-java:{sym}`"


def _fmt_fe(fnid: str, sib_family: dict[str, str]) -> str:
    _, alias, frel = fnid.split(":", 2)
    fam = sib_family.get(alias, alias)
    kind = f"{fam}-vue" if frel.endswith(".vue") else (f"{fam}-api" if frel.startswith("api/") else f"{fam}-ts")
    return f"`@{kind}:{frel}`"


def _render_cap_draft(slug: str, cap: str, info: dict[str, Any], truth_default: str, sib_family: dict[str, str]) -> str:
    lines = [
        "---",
        f"id: cap.{slug.replace('-', '_')}",
        "kind: capability",
        f"title: {cap} capability boundary and full-stack asset map (DRAFT)",
        "status: ACTIVE",
        "owners:",
        f"  backend: [{cap}]",
        "truth_sources:",
        f"  - {truth_default}",
        "---",
        "",
        f"# {cap} Capability (`capabilities/cap-{slug}`)",
        "",
        "> **TODO (Authoring)**: Fill in business boundaries, core invariants, and cross-module port contracts.",
        "",
        "## 1. Controllers & Endpoints (`[EXTRACTED]`)",
        "",
        "| Endpoint | Handler / Notes |",
        "| --- | --- |",
    ]
    for ep in sorted(info["endpoints"])[:60]:
        lines.append(f"| `@be-api:{ep}` | TODO: business guard / permission |")
    if not info["endpoints"]:
        lines.append("| (none) | Internal capability without direct HTTP endpoints |")
    lines += ["", "## 2. Core Services, Domain Components & Hotspots", ""]
    for s in sorted(info["controllers"] | info["services"])[:40]:
        lines.append(f"- {_fmt_cls(s)}")
    if info["hotspots"]:
        lines.append(f"- State-machine hotspots (`[TLA_CANDIDATE]`): {', '.join(_fmt_hotspot(f, h) for f, h in sorted(info['hotspots'])[:15])}")
    lines += ["", "## 3. Persistence Tables & Mapper XMLs", ""]
    for t in sorted(info["tables"])[:40]:
        lines.append(f"- `@be-db:{t}`")
    for x in sorted(info["xmls"])[:30]:
        lines.append(f"- `@be-xml:{x}`")
    if info["feRoutes"] or info["feViews"] or info["feStores"] or info["feApis"]:
        lines += ["", "## 3b. Primary Frontend Routes, Views & Stores (`[EXTRACTED]`)", ""]
        for rp in sorted(info["feRoutes"])[:40]:
            lines.append(f"- `@fe-route:{rp}`")
        for st in sorted(info["feStores"])[:20]:
            lines.append(f"- `@fe-store:{st}`")
        for vw in sorted(info["feViews"])[:30]:
            lines.append(f"- `@fe-view:{vw}`")
        for fa in sorted(info["feApis"])[:20]:
            lines.append(f"- `@fe-api:{fa}`")
    if info["feFiles"]:
        lines += ["", "## 4. Connected Frontend Modules (`[INFERRED]`)", ""]
        for fn in sorted(info["feFiles"])[:30]:
            lines.append(f"- {_fmt_fe(fn, sib_family)}")
    lines += ["", "## 5. Related Nodes", "", "- [[ledgers/pending-and-drift-ledger]]", ""]
    return "\n".join(lines)


def _render_lineage_draft(slug: str, table: str, caps: set[str], writers: set[str], readers: set[str],
                          radar_cfg: list[dict[str, str]], truth_default: str) -> str:
    def fmt_src(ent: str) -> str:
        if ent.startswith("be:xml:"):
            return f"`@be-xml:{ent[7:]}`"
        if ent.startswith(("be:class:", "be:py:", "be:ts:", "be:go:")):
            return _fmt_cls(ent)
        return f"`{ent}`"

    w_str = ", ".join(fmt_src(x) for x in sorted(writers)) or "TODO"
    r_str = ", ".join(fmt_src(x) for x in sorted(readers)) or "TODO"
    lines = [
        "---",
        f"id: lineage.shared_{slug.replace('-', '_')}",
        "kind: field_rule_lineage",
        f"title: Shared table {table} cross-module read/write lineage (DRAFT)",
        "status: ACTIVE",
        "owners:",
        f"  backend: [{', '.join(sorted(caps))}]",
        "truth_sources:",
        f"  - {truth_default}",
        "---",
        "",
        f"# Shared Lineage: `{table}`",
        "",
        f"- **Table**: `@be-db:{table}` (shared across: `{', '.join(sorted(caps))}`)",
        f"- **Write / Lock Channels (`[EXTRACTED]`)**: {w_str}",
        f"- **Read Channels (`[EXTRACTED]`)**: {r_str}",
        "",
        "## Blast-Radius Radar",
        "",
    ]
    for item in radar_cfg:
        rid = item["id"]
        rname = item.get("name", "")
        hint = f"Verify all readers/writers: {w_str}; {r_str}" if "XML" in rname or rid == "⑧" else "TODO: fill concrete touchpoints or N/A (reason)"
        lines.append(f"- **{rid} {rname}**: {hint}".rstrip())
    lines += ["", "## Related Nodes", "", "- [[ledgers/pending-and-drift-ledger]]", ""]
    return "\n".join(lines)
