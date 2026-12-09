"""Graph query: doc graph ∪ hub-damped full-type code graph, table writers export (for TLA+), and field lineage."""
from __future__ import annotations

import collections
import math
import re
from pathlib import Path
from typing import Any

from .common import WIKILINK_RE, anchor_regex, parse_frontmatter, read_text
from .contracts import camel_to_snake, snake_to_camel
from .evo import rrf_fuse
from .verify import parse_rule_rows
from .watermark import reverse_index

_ASYNC_OR_BYPASS_SYMBOL_RE = re.compile(
    r"(?:Job|Task|Schedule|Scheduler|Cron|Timer|Worker|Listener|Consumer|Receiver|Subscriber|"
    r"Recovery|Reconcil\w*|Compensat\w*|Backfill|Correction|Revoke|Restore|Custody|Closure|Handoff)"
    r"(?:Impl|Service|ServiceImpl|Component|Handler|Processor|Runner)?$"
    r"|(?:^|[_/.-])(?:recovery|backfill|reconcile|cron|worker|listener|consumer|subscriber|schedule|scheduled)(?:[_/.-]|$)",
    re.I,
)
_ADMIN_SYMBOL_RE = re.compile(
    r"(?:^|:|\.)Admin[A-Z]\w*|[A-Za-z0-9_]Admin(?:Service|ServiceImpl|Controller|Facade|Component|Handler)$"
)
_ADMIN_MODULE_PATH_RE = re.compile(r"(?:^|/)(?:[a-z0-9_-]+-admin|admin)(?:/|$)", re.I)
_STOREFRONT_MODULE_PATH_RE = re.compile(
    r"(?:^|/)(?:[a-z0-9_-]+-(?:portal|app|front|shop|mall|member|mobile|wap)|portal|storefront)(?:/|$)",
    re.I,
)
_PURE_READ_CALL_PREFIXES = (
    "select", "get", "find", "query", "list", "page", "count", "exist", "has", "is",
    "load", "fetch", "search", "read", "peek", "convert", "to", "build", "parse",
    "format", "check", "validate", "verify",
)
_FE_BYPASS_OR_ASYNC_RE = re.compile(
    r"(?:^|[/._:-])(?:guard|guards|interceptor|interceptors|middleware|worker|workers|socket|websocket|persist|polling|sync|admin|recovery|backfill)(?:[/._:-]|[A-Z]|$)",
    re.I,
)


def load_graph(graph_dir: Path, prof: dict[str, Any]) -> dict[str, Any]:
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    rule_id_re = re.compile(prof.get("ruleIdPattern", "RULE-[A-Z0-9][A-Z0-9_-]{2,}"))
    r_ids = [it["id"] for it in prof.get("radar", [])]
    nodes: dict[str, dict[str, Any]] = {}
    md_iter = sorted(graph_dir.rglob("*.md")) if graph_dir.is_dir() else []
    for p in md_iter:
        if any(s.startswith(".") for s in p.relative_to(graph_dir).parts):
            continue
        rel = p.relative_to(graph_dir).as_posix()
        raw = read_text(p)
        fm, body = parse_frontmatter(raw)
        h1 = re.search(r"^#\s+(.+)$", body, re.M)
        anchors = [f"@{m.group(1)}:{m.group(2).strip()}" for m in a_re.finditer(raw)]
        radar = [ln.strip() for ln in body.splitlines()
                 if any(i in ln for i in r_ids) and re.match(r"^\s*(?:[-*+]|\d+\.|\|)", ln)]
        rules = parse_rule_rows(body, rule_id_re, a_re)
        nodes[rel] = {
            "rel": rel, "id": fm.get("id", rel[:-3]), "kind": fm.get("kind", "index"),
            "status": fm.get("status", "ACTIVE"), "title": fm.get("title") or (h1.group(1).strip() if h1 else rel),
            "anchors": anchors, "tlaSpecs": [a for a in anchors if a.startswith("@tla-spec:")],
            "driftTags": sorted(set(re.findall(r"\[(?:CONTRACT_DRIFT|AMBIGUOUS)[^\]]*\]", raw))),
            "radarLines": radar, "rules": rules, "raw": raw,
        }
    out_e: dict[str, set[str]] = {r: set() for r in nodes}
    in_e: dict[str, set[str]] = {r: set() for r in nodes}
    for r, info in nodes.items():
        for m in WIKILINK_RE.finditer(info["raw"]):
            t = m.group(1).strip()
            tmd = t if t.endswith(".md") else f"{t}.md"
            if tmd in nodes and tmd != r:
                out_e[r].add(tmd)
                in_e[tmd].add(r)
    return {"nodes": nodes, "out": out_e, "in": in_e}


def _resolve(g: dict[str, Any], q: str) -> list[str]:
    ql = q.strip().lower()
    for r, i in g["nodes"].items():
        if ql in (r.lower(), r[:-3].lower(), i["id"].lower(), Path(r).stem.lower()):
            return [r]
    hits = [r for r, i in g["nodes"].items() if ql in r.lower() or ql in i["title"].lower() or ql in i["id"].lower()]
    return hits or [r for r, i in g["nodes"].items() if ql in i["raw"].lower() and r != "README.md"][:5]


def _entity_nodes(entity: str, idx: dict[str, set[str]]) -> list[str]:
    if entity.startswith("be:class:"):
        raw_cls = entity[9:]
        simple = raw_cls.rsplit(".", 1)[-1]
        return sorted(set(idx.get("cls:" + raw_cls, ())) | set(idx.get("cls:" + simple, ())))
    if entity.startswith(("be:xml:", "be:py:", "be:go:", "be:ts:")):
        return sorted(idx.get("path:" + entity.split(":", 2)[2], ()))
    if entity.startswith("db:table:"):
        return sorted(idx.get("table:" + entity[9:], ()))
    if entity.startswith("state:store:"):
        return sorted(idx.get("store:" + entity[12:], ()))
    if entity.startswith("route:"):
        return sorted(idx.get("route:" + entity[6:], ()))
    if entity.startswith("fe:"):
        _, alias, f = entity.split(":", 2)
        return sorted(idx.get(f"sib:{alias}:{f}", ()))
    return []


_EDGE_TIER = {
    "IMPLEMENTS": 0, "<-IMPLEMENTS": 0, "BINDS_XML": 0, "<-BINDS_XML": 0,
    "MANAGES_ENTITY": 0, "<-MANAGES_ENTITY": 0, "DEPENDS_ON": 0, "<-DEPENDS_ON": 0,
    "FE_IMPORTS": 0, "<-FE_IMPORTS": 0, "RENDERS_VIEW": 0, "<-RENDERS_VIEW": 0,
    "MAPS_STORE": 0, "<-MAPS_STORE": 0,
    "CALLS_REPO_WRITE": 0, "<-CALLS_REPO_WRITE": 0, "CALLS_REPO": 0, "<-CALLS_REPO": 0,
    "CONVERTS_TYPE": 1, "<-CONVERTS_TYPE": 1, "USES_CONVERT": 1, "<-USES_CONVERT": 1,
    "USES_ENTITY": 1, "<-USES_ENTITY": 1, "USES_CONTRACT": 1, "<-USES_CONTRACT": 1,
    "USES_CONSTANTS": 2, "<-USES_CONSTANTS": 2,
    "WRITES_TABLE": 1, "<-WRITES_TABLE": 1, "LOCKS_TABLE": 1, "<-LOCKS_TABLE": 1,
    "WRITES_STORE": 1, "<-WRITES_STORE": 1, "READS_STORE": 1, "<-READS_STORE": 1,
    "CALLS_HTTP": 1, "<-CALLS_HTTP": 1,
}

_PPR_EDGE_WEIGHT = {
    "IMPLEMENTS": 1.0, "BINDS_XML": 1.0, "RENDERS_VIEW": 0.95, "MAPS_STORE": 0.95,
    "MANAGES_ENTITY": 0.9, "MAPS_TABLE": 0.85,
    "CALLS_REPO_WRITE": 0.9, "CALLS_REPO": 0.8,
    "WRITES_TABLE": 0.85, "LOCKS_TABLE": 0.85, "READS_TABLE": 0.6,
    "WRITES_STORE": 0.85, "READS_STORE": 0.65,
    "CALLS_HTTP": 0.8, "HANDLED_BY": 0.85,
    "USES_CONTRACT": 0.8, "USES_ENTITY": 0.8,
    "USES_CONVERT": 0.75, "CONVERTS_TYPE": 0.75,
    "DEPENDS_ON": 0.6, "FE_IMPORTS": 0.65,
    "USES_ENUM": 0.3, "USES_CONSTANTS": 0.2,
}

_GENERATED_BOILERPLATE_RE = re.compile(
    r"(?:^|/)(?:generated|generated-sources|__generated__)/"
    r"|(?:Example\.java|\.pb\.go|_pb2(?:_grpc)?\.py|\.generated\.ts|\.g\.dart)$"
)


def is_generated_boilerplate(file_path: str) -> bool:
    if not file_path:
        return False
    norm = file_path.replace("\\", "/")
    if norm.endswith("Example.java"):
        low = f"/{norm.lower()}"
        return any(seg in low for seg in ("/mbg/", "/model/", "/domain/", "/entity/", "/po/", "/dal/", "/dao/"))
    return bool(_GENERATED_BOILERPLATE_RE.search(norm))


def humanize_edge_reason(hop: int, via: str, role: str = "") -> str:
    if hop == 0:
        if via == "BINDS_XML":
            return "paired MyBatis XML SQL mapper"
        if via in ("IMPLEMENTS", "<-IMPLEMENTS"):
            return "interface / implementation pair"
        return "target file"
    if via in ("BINDS_XML", "<-BINDS_XML") or role == "mapper_xml":
        return "MyBatis XML SQL mapper"
    if via == "CALLS_REPO_WRITE":
        return "mapper / repository write dependency"
    if via == "<-CALLS_REPO_WRITE":
        return "service mutating data via this mapper" if hop == 1 else "mutates shared mapper / repository"
    if via in ("CALLS_REPO", "<-CALLS_REPO"):
        return "mapper / repository collaborator"
    if via in ("MANAGES_ENTITY", "<-MANAGES_ENTITY", "USES_ENTITY", "<-USES_ENTITY"):
        return "table entity model"
    if via in ("USES_CONTRACT", "<-USES_CONTRACT"):
        return "request / response DTO contract"
    if via in ("USES_CONVERT", "<-USES_CONVERT", "CONVERTS_TYPE", "<-CONVERTS_TYPE"):
        return "DTO / entity converter"
    if via in ("WRITES_TABLE", "<-WRITES_TABLE", "LOCKS_TABLE", "<-LOCKS_TABLE"):
        return "writes same database table"
    if via in ("READS_TABLE", "<-READS_TABLE", "MAPS_TABLE", "<-MAPS_TABLE"):
        return "reads or maps same database table"
    if via in ("WRITES_STORE", "<-WRITES_STORE"):
        return "mutates shared frontend store"
    if via in ("READS_STORE", "<-READS_STORE", "MAPS_STORE", "<-MAPS_STORE"):
        return "reads or defines shared frontend store"
    if via in ("CALLS_HTTP", "<-CALLS_HTTP", "HANDLED_BY", "<-HANDLED_BY"):
        return "frontend-backend HTTP API endpoint"
    if via in ("RENDERS_VIEW", "<-RENDERS_VIEW"):
        return "route view component"
    if via in ("FE_IMPORTS", "<-FE_IMPORTS"):
        return "frontend module import"
    if via in ("USES_ENUM", "<-USES_ENUM"):
        return "shared status / type enum"
    if via in ("USES_CONSTANTS", "<-USES_CONSTANTS"):
        return "shared error-code / constants"
    if via.startswith("<-DEPENDS_ON(") and via.endswith(")"):
        return f"direct caller of `{via[13:-1]}`"
    if via == "<-DEPENDS_ON":
        return "direct caller" if hop == 1 else "upstream caller"
    if via == "DEPENDS_ON":
        return "direct dependency" if hop == 1 else "transitive dependency"
    if via in ("IMPLEMENTS", "<-IMPLEMENTS"):
        return "interface / base-type collaborator"
    return "coupled contract / call neighbor"


def _common_prefix_len(a: str, b: str) -> int:
    sa = a.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
    sb = b.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
    n = min(len(sa), len(sb))
    i = 0
    while i < n and sa[i] == sb[i]:
        i += 1
    return i


def build_traversal_index(cg: dict[str, Any]) -> dict[str, Any]:
    adj: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)
    deg: collections.Counter[str] = collections.Counter()
    in_deg: collections.Counter[str] = collections.Counter()
    out_deg: collections.Counter[str] = collections.Counter()
    impls_of: dict[str, set[str]] = collections.defaultdict(set)
    xml_pairs: dict[str, set[str]] = collections.defaultdict(set)

    edge_symbols: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for e in cg.get("edges", []):
        s, t, r = e["source"], e["target"], e["relation"]
        adj[s].add((t, r))
        adj[t].add((s, "<-" + r))
        if e.get("symbols"):
            edge_symbols[(s, t)].update(e["symbols"])
        if not s.startswith("api:") and not t.startswith("api:"):
            deg[s] += 1
            deg[t] += 1
            out_deg[s] += 1
            in_deg[t] += 1
        if r == "IMPLEMENTS":
            impls_of[t].add(s)
        elif r == "BINDS_XML":
            xml_pairs[s].add(t)
            xml_pairs[t].add(s)

    partners: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)
    for k, vs in xml_pairs.items():
        if len(vs) <= 2:
            for v in vs:
                partners[k].add((v, "BINDS_XML"))
    for iface, impls in impls_of.items():
        if 1 <= len(impls) <= 2:
            for im in impls:
                partners[iface].add((im, "<-IMPLEMENTS"))
                partners[im].add((iface, "IMPLEMENTS"))
    return {"adj": adj, "deg": deg, "inDeg": in_deg, "outDeg": out_deg, "partners": partners,
            "nodes": cg.get("nodes", {}), "edgeSymbols": edge_symbols, "rawEdges": cg.get("edges", [])}


def expand_smart_bfs(t_idx: dict[str, Any], seeds: list[str], depth: int = 2,
                     hub_cap: int = 16, table_hub_cap: int = 8, hop2_cap: int = 22,
                     target_symbol: str | None = None) -> dict[str, tuple[int, str]]:
    adj, deg, in_deg, out_deg, partners, nodes = (
        t_idx["adj"], t_idx["deg"], t_idx["inDeg"], t_idx["outDeg"], t_idx["partners"], t_idx["nodes"]
    )
    edge_symbols: dict[tuple[str, str], set[str]] = t_idx.get("edgeSymbols") or {}
    seen: dict[str, tuple[int, str]] = {}
    seed_ref = seeds[0] if seeds else ""

    def add_with_partners(ent: str, d: int, rel: str, bucket: list[str]) -> None:
        if ent not in seen:
            seen[ent] = (d, rel)
            bucket.append(ent)
        for p_ent, p_rel in partners.get(ent, ()):
            if p_ent not in seen:
                eff_rel = p_rel if (d == 0 or p_rel == "BINDS_XML") else rel
                seen[p_ent] = (d, eff_rel)
                bucket.append(p_ent)

    frontier: list[str] = []
    for s in seeds:
        add_with_partners(s, 0, "seed", frontier)

    for d in range(1, depth + 1):
        candidates: list[tuple[tuple[int, int, int, str], str, str]] = []
        for cur in frontier:
            cur_via = seen[cur][1]
            cur_role = (nodes.get(cur) or {}).get("role", "")
            if d >= 2 and cur not in seeds:
                if cur_role in ("enum", "constants"):
                    continue
                if cur.startswith("db:table:") and deg[cur] > table_hub_cap:
                    continue
            for nb, rel in adj.get(cur, ()):
                if nb in seen:
                    continue
                # Function-level Python precision at Hop 1: filter both incoming callers and outgoing callees to the matched symbol
                if d == 1 and target_symbol and cur in seeds:
                    if rel == "<-DEPENDS_ON":
                        syms = edge_symbols.get((nb, cur))
                        if syms and "*" not in syms and target_symbol not in syms:
                            continue
                    elif rel == "DEPENDS_ON":
                        fn_map = (nodes.get(cur) or {}).get("functionCalls") or {}
                        fn_used = set(fn_map.get(target_symbol) or ())
                        syms_out = edge_symbols.get((cur, nb))
                        if fn_used and syms_out and "*" not in syms_out and not (fn_used & syms_out):
                            continue
                # Monotonic program-slicing on generic code imports:
                # 1) Never V-bounce (A -> common <- B)
                # 2) Never Lambda-bounce through orchestrators (A <- cli -> B)
                # 3) Do not expand transitive DEPENDS_ON -> DEPENDS_ON utility chains (typed data/repo/HTTP/store edges still expand)
                if d >= 2 and cur not in seeds:
                    if cur_via.startswith(("DEPENDS_ON", "FE_IMPORTS", "USES_ENUM", "USES_CONSTANTS")):
                        if rel in ("DEPENDS_ON", "FE_IMPORTS"):
                            continue
                        if rel in ("<-DEPENDS_ON", "<-FE_IMPORTS"):
                            # Allow tight same-domain local helper co-changes (<=6 callers + >=4-char shared prefix), block global utils
                            if not (in_deg[cur] <= 6 and _common_prefix_len(seed_ref, nb) >= 4):
                                continue
                    if cur_via.startswith(("<-DEPENDS_ON", "<-FE_IMPORTS")) and rel in ("DEPENDS_ON", "FE_IMPORTS"):
                        if not (out_deg[cur] <= 8 and _common_prefix_len(seed_ref, nb) >= 4):
                            continue
                if d >= 2 and cur not in seeds and not cur.startswith("db:table:"):
                    if rel.startswith("<-") and in_deg[cur] > hub_cap:
                        continue
                    if not rel.startswith("<-") and out_deg[cur] > 28:
                        nb_role = (nodes.get(nb) or {}).get("role", "")
                        if nb_role == "vo" and _common_prefix_len(seed_ref, nb) < 7:
                            continue
                tier = _EDGE_TIER.get(rel, 2)
                pref_bonus = -_common_prefix_len(seed_ref, nb)
                candidates.append(((pref_bonus // 4, tier, in_deg[nb], nb), nb, rel))

        candidates.sort(key=lambda x: x[0])
        nxt: list[str] = []
        hop_added = 0
        for _, nb, rel in candidates:
            # Never truncate Hop 1 direct dependencies; only cap transitive Hop >= 2 expansion
            if d >= 2 and hop2_cap and hop_added >= hop2_cap:
                break
            if nb in seen:
                continue
            if nb.startswith("api:"):
                seen[nb] = (d, rel)
                for ctrl, hrel in adj.get(nb, ()):
                    if hrel in ("HANDLED_BY", "<-CALLS_HTTP") and ctrl not in seen:
                        add_with_partners(ctrl, d, hrel, nxt)
                        hop_added += 1
            else:
                add_with_partners(nb, d, rel, nxt)
                if not nb.startswith("db:table:"):
                    hop_added += 1
        frontier = nxt
    return seen


def _ensure_ppr_index(t_idx: dict[str, Any]) -> tuple[dict[str, dict[str, float]], dict[str, float], dict[str, int]]:
    cached = t_idx.get("_pprCache")
    if cached is not None:
        return cached
    w_adj: dict[str, dict[str, float]] = collections.defaultdict(dict)
    for e in t_idx.get("rawEdges", ()):
        s, t, r = e["source"], e["target"], e["relation"]
        if s == t:
            continue
        w = _PPR_EDGE_WEIGHT.get(r, 0.4)
        if w_adj[s].get(t, 0.0) < w:
            w_adj[s][t] = w
        if w_adj[t].get(s, 0.0) < w:
            w_adj[t][s] = w
    w_deg = {u: sum(nbs.values()) for u, nbs in w_adj.items()}
    n_deg = {u: len(nbs) for u, nbs in w_adj.items()}
    res = (w_adj, w_deg, n_deg)
    t_idx["_pprCache"] = res
    return res


def rank_typed_ppr(
    t_idx: dict[str, Any],
    seeds: list[str],
    alpha: float = 0.25,
    eps: float = 1e-5,
    beta: float = 0.5,
    max_pushes: int = 180_000,
    target_symbol: str | None = None,
) -> list[tuple[str, float]]:
    """Andersen-Chung-Lang local-push Personalized PageRank over typed code/contract/table edges."""
    if not seeds:
        return []
    w_adj, w_deg, n_deg = _ensure_ppr_index(t_idx)
    valid_seeds = [s for s in seeds if s in w_adj]
    if not valid_seeds:
        return []

    edge_symbols: dict[tuple[str, str], set[str]] = t_idx.get("edgeSymbols") or {}
    nodes = t_idx.get("nodes") or {}
    seed_set = set(valid_seeds)

    p: dict[str, float] = collections.defaultdict(float)
    r: dict[str, float] = collections.defaultdict(float)
    q: collections.deque[str] = collections.deque()
    in_q: set[str] = set()
    init_mass = 1.0 / len(valid_seeds)
    for s in valid_seeds:
        r[s] += init_mass
        if s not in in_q:
            q.append(s)
            in_q.add(s)

    pushes = 0
    while q and pushes < max_pushes:
        u = q.popleft()
        in_q.discard(u)
        ru = r[u]
        du = w_deg.get(u, 0.0)
        ndu = max(1, n_deg.get(u, 1))
        if du <= 0.0 or ru < eps * ndu:
            continue
        pushes += 1
        p[u] += alpha * ru
        r[u] = 0.0
        spread = (1.0 - alpha) * ru

        if target_symbol and u in seed_set:
            fn_map = (nodes.get(u) or {}).get("functionCalls") or {}
            fn_used = set(fn_map.get(target_symbol) or ())
            allowed_nbs: list[tuple[str, float]] = []
            for v, w in w_adj[u].items():
                syms_in = edge_symbols.get((v, u))
                if syms_in and "*" not in syms_in and target_symbol not in syms_in:
                    continue
                syms_out = edge_symbols.get((u, v))
                if fn_used and syms_out and "*" not in syms_out and not (fn_used & syms_out):
                    continue
                allowed_nbs.append((v, w))
            eff_du = sum(w for _, w in allowed_nbs) or du
            for v, w in allowed_nbs:
                r[v] += spread * w / eff_du
                if v not in in_q and r[v] >= eps * max(1, n_deg.get(v, 1)):
                    q.append(v)
                    in_q.add(v)
        else:
            inv_du = spread / du
            for v, w in w_adj[u].items():
                r[v] += inv_du * w
                if v not in in_q and r[v] >= eps * max(1, n_deg.get(v, 1)):
                    q.append(v)
                    in_q.add(v)

    scored: list[tuple[str, float]] = []
    for ent, mass in p.items():
        if ent in seed_set or mass <= 0.0:
            continue
        norm = mass / (max(1, n_deg.get(ent, 1)) ** beta)
        scored.append((ent, norm))
    scored.sort(key=lambda kv: (-kv[1], kv[0]))
    return scored


def _ensure_table_store_maps(t_idx: dict[str, Any]) -> dict[str, Any]:
    cached = t_idx.get("_tableStoreMaps")
    if cached is not None:
        return cached
    nodes = t_idx.get("nodes") or {}
    ent_writes_tables: dict[str, set[str]] = collections.defaultdict(set)
    ent_maps_tables: dict[str, set[str]] = collections.defaultdict(set)
    ent_writes_stores: dict[str, set[str]] = collections.defaultdict(set)
    xml_write_tbls: dict[str, set[str]] = collections.defaultdict(set)
    mapper_write_tbls: dict[str, set[str]] = collections.defaultdict(set)
    raw_edges = t_idx.get("rawEdges", ())
    for e in raw_edges:
        s_e, t_e, r_e = e["source"], e["target"], e["relation"]
        if t_e.startswith("db:table:"):
            tname = t_e[9:]
            if r_e in ("WRITES_TABLE", "LOCKS_TABLE"):
                ent_writes_tables[s_e].add(tname)
                if s_e.startswith("be:xml:"):
                    xml_write_tbls[s_e].add(tname)
                elif s_e.startswith("be:class:"):
                    mapper_write_tbls[s_e].add(tname)
            elif r_e == "MAPS_TABLE":
                ent_maps_tables[s_e].add(tname)
        elif t_e.startswith("state:store:") and r_e == "WRITES_STORE":
            ent_writes_stores[s_e].add(t_e[12:])
    for e in raw_edges:
        if e["relation"] == "BINDS_XML" and e["target"] in xml_write_tbls:
            mapper_write_tbls[e["source"]].update(xml_write_tbls[e["target"]])
            ent_writes_tables[e["source"]].update(xml_write_tbls[e["target"]])
    for e in raw_edges:
        if e["relation"] == "CALLS_REPO_WRITE" and e["target"] in mapper_write_tbls:
            ent_writes_tables[e["source"]].update(mapper_write_tbls[e["target"]])
    file_to_primary_ent: dict[str, str] = {}
    for ent, meta in nodes.items():
        f = meta.get("file", "")
        if f and f not in file_to_primary_ent:
            file_to_primary_ent[f] = ent
    cached = {
        "entWritesTables": ent_writes_tables,
        "entMapsTables": ent_maps_tables,
        "entWritesStores": ent_writes_stores,
        "fileToPrimaryEnt": file_to_primary_ent,
    }
    t_idx["_tableStoreMaps"] = cached
    return cached


def rank_coupled_files(
    t_idx: dict[str, Any],
    seeds: list[str],
    seed_files: set[str] | None = None,
    evo_partners: list[tuple[str, float, int, int]] | None = None,
    allowed_files: set[str] | None = None,
    target_symbol: str | None = None,
    must_limit: int = 10,
    extended_limit: int = 28,
    precomputed_static: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fuse Smart-BFS hard contracts, Typed Local-Push PPR, and optional Git evolutionary coupling via RRF."""
    nodes = t_idx.get("nodes") or {}
    in_deg = t_idx.get("inDeg") or {}
    excl_files = set(seed_files or ())
    for s in seeds:
        sf = (nodes.get(s) or {}).get("file")
        if sf:
            excl_files.add(sf)

    def _file_key(ent: str) -> str:
        meta = nodes.get(ent) or {}
        f = meta.get("file", "")
        if not f and ent.startswith("fe:"):
            f = ent
        if not f or f in excl_files:
            return ""
        if allowed_files is not None and f not in allowed_files:
            return ""
        return f

    if precomputed_static is not None:
        touched_tables = set(precomputed_static["touchedTables"])
        touched_stores = set(precomputed_static["touchedStores"])
        bfs_files = precomputed_static["_bfsFiles"]
        bfs_meta = precomputed_static["_bfsMeta"]
        ppr_files = precomputed_static["_pprFiles"]
        ppr_meta = precomputed_static["_pprMeta"]
        top_ppr_score = precomputed_static["_topPprScore"]
        raw_static_pairs = precomputed_static["_rawStaticPairs"]
        static_ranked = precomputed_static["staticRankedFiles"]
    else:
        bfs_seen = expand_smart_bfs(t_idx, seeds, depth=2, target_symbol=target_symbol)
        touched_tables = set()
        touched_stores = set()
        bfs_files = []
        bfs_meta = {}
        for ent, (d, rel) in bfs_seen.items():
            if ent.startswith("db:table:"):
                touched_tables.add(ent[9:])
                continue
            if ent.startswith("state:store:"):
                touched_stores.add(ent[12:])
                continue
            if ent.startswith("api:"):
                continue
            fk = _file_key(ent)
            if fk and fk not in bfs_meta:
                bfs_meta[fk] = (ent, d, rel)
                bfs_files.append(fk)

        ppr_ents = rank_typed_ppr(t_idx, seeds, target_symbol=target_symbol)
        ppr_files = []
        ppr_meta = {}
        for ent, sc in ppr_ents:
            if ent.startswith(("db:table:", "state:store:", "api:")):
                continue
            fk = _file_key(ent)
            if fk and fk not in ppr_meta:
                ppr_meta[fk] = (ent, sc)
                ppr_files.append(fk)
        top_ppr_score = ppr_meta[ppr_files[0]][1] if ppr_files else 0.0
        raw_static_pairs = rrf_fuse([ppr_files, bfs_files], weights=[1.0, 1.0])
        static_pairs_pen = sorted(
            ((f, sc * (0.15 if is_generated_boilerplate(f) else 1.0)) for f, sc in raw_static_pairs),
            key=lambda kv: (-kv[1], kv[0]),
        )
        static_ranked = [f for f, _ in static_pairs_pen]

    evo_files: list[str] = []
    evo_meta: dict[str, tuple[float, int, int]] = {}
    for pf, conf, cnt, ns in (evo_partners or ()):
        if pf in excl_files or (allowed_files is not None and pf not in allowed_files):
            continue
        if pf not in evo_meta:
            evo_meta[pf] = (conf, cnt, ns)
            evo_files.append(pf)

    if evo_files:
        raw_hybrid = rrf_fuse([evo_files, ppr_files, bfs_files], weights=[1.0, 1.0, 1.0])
    else:
        raw_hybrid = raw_static_pairs

    hybrid_pairs = sorted(
        ((f, sc * (0.15 if is_generated_boilerplate(f) else 1.0)) for f, sc in raw_hybrid),
        key=lambda kv: (-kv[1], kv[0]),
    )
    hybrid_ranked = [f for f, _ in hybrid_pairs]

    ts_maps = _ensure_table_store_maps(t_idx)
    ent_writes_tables = ts_maps["entWritesTables"]
    ent_maps_tables = ts_maps["entMapsTables"]
    ent_writes_stores = ts_maps["entWritesStores"]
    file_to_primary_ent = ts_maps["fileToPrimaryEnt"]

    seed_partners = set(seeds)
    for s in seeds:
        for p_ent, _ in (t_idx.get("partners") or {}).get(s, ()):
            seed_partners.add(p_ent)
    seed_written_tables: set[str] = set()
    seed_mapped_tables: set[str] = set()
    seed_written_stores: set[str] = set()
    for sp in seed_partners:
        seed_written_tables.update(ent_writes_tables.get(sp, ()))
        seed_mapped_tables.update(ent_maps_tables.get(sp, ()))
        seed_written_stores.update(ent_writes_stores.get(sp, ()))
    seed_focus_tables = seed_written_tables | seed_mapped_tables

    must_check: list[dict[str, Any]] = []
    extended: list[dict[str, Any]] = []
    for f, rrf_sc in hybrid_pairs:
        bm = bfs_meta.get(f)
        pm = ppr_meta.get(f)
        em = evo_meta.get(f)
        is_gen = is_generated_boilerplate(f)
        strong_evo = bool(em and ((em[1] >= 3 and (em[1] / max(1, em[2])) >= 0.25) or (em[1] >= 2 and em[2] <= 5)))

        # Require genuinely strong history (>=25% co-change confidence) if candidate has zero static graph support
        if bm is None and pm is None and not strong_evo:
            continue

        ent_id = (bm[0] if bm else (pm[0] if pm else file_to_primary_ent.get(f, f"file:{f}")))
        role = (nodes.get(ent_id) or {}).get("role", "")
        hop = bm[1] if bm is not None else (3 if pm is not None else 2)
        via = bm[2] if bm is not None else ("PPR-3hop" if pm is not None else "GIT_HISTORY")

        reasons: list[str] = []
        shared_w_tbls = sorted((ent_writes_tables.get(ent_id, set())) & seed_focus_tables)
        shared_m_tbls = sorted((ent_maps_tables.get(ent_id, set())) & seed_focus_tables)
        shared_w_stores = sorted((ent_writes_stores.get(ent_id, set())) & seed_written_stores)
        if shared_w_tbls:
            tbl_lbl = ", ".join(shared_w_tbls[:3])
            ent_sym = ent_id.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
            if role == "job" or _ASYNC_OR_BYPASS_SYMBOL_RE.search(ent_sym):
                reasons.append(f"bypass writer of same table: {tbl_lbl}")
            elif role in ("mapper", "mapper_xml"):
                reasons.append(f"writes same table: {tbl_lbl}")
            else:
                reasons.append(f"peer writer of same table: {tbl_lbl}")
        elif shared_m_tbls:
            reasons.append(f"maps table: {', '.join(shared_m_tbls[:2])}")
        if shared_w_stores:
            st_lbl = ", ".join(shared_w_stores[:2])
            if _FE_BYPASS_OR_ASYNC_RE.search(ent_id) or _FE_BYPASS_OR_ASYNC_RE.search(f):
                reasons.append(f"bypass mutator of same store: {st_lbl}")
            else:
                reasons.append(f"mutates same store: {st_lbl}")

        if bm is not None:
            h_txt = humanize_edge_reason(bm[1], bm[2], role=role)
            redundant_tbl_phrase = bool(
                shared_w_tbls and h_txt in ("writes same database table", "mutates shared mapper / repository")
            )
            if h_txt not in reasons and not redundant_tbl_phrase:
                reasons.append(h_txt)
        elif pm is not None and not reasons:
            reasons.append("coupled via 2–3 hop contract / call chain")

        if strong_evo and em is not None:
            reasons.append(f"modified together in {em[1]}/{em[2]} past commits")
        if is_gen:
            reasons.append("generated boilerplate (low priority)")

        item: dict[str, Any] = {
            "entity": ent_id,
            "file": f,
            "role": role,
            "hop": hop,
            "via": via,
            "rrfScore": round(rrf_sc, 5),
            "reasons": reasons,
        }
        if em:
            item["coChangedCommits"] = em[1]
            item["seedTotalCommits"] = em[2]

        # Never let generated boilerplate (*Example.java) consume Top-10 Must-Check slots
        if not is_gen and len(must_check) < must_limit:
            must_check.append(item)
        elif len(extended) < extended_limit:
            strong_enough = (
                bm is not None
                or strong_evo
                or (pm is not None and top_ppr_score > 0 and pm[1] >= 0.08 * top_ppr_score)
            )
            if strong_enough:
                extended.append(item)

    sweep_hubs = [
        {"entity": s, "inDegree": int(in_deg.get(s, 0)), "file": (nodes.get(s) or {}).get("file", "")}
        for s in seeds
        if int(in_deg.get(s, 0)) >= 20
    ]
    max_in_deg = max((int(in_deg.get(s, 0)) for s in seeds), default=0)

    return {
        "staticRankedFiles": static_ranked,
        "hybridRankedFiles": hybrid_ranked,
        "mustCheck": must_check,
        "extended": extended,
        "touchedTables": touched_tables,
        "touchedStores": touched_stores,
        "_bfsFiles": bfs_files,
        "_bfsMeta": bfs_meta,
        "_pprFiles": ppr_files,
        "_pprMeta": ppr_meta,
        "_topPprScore": top_ppr_score,
        "_rawStaticPairs": raw_static_pairs,
        "sweepMode": {
            "triggered": bool(sweep_hubs),
            "maxInDegree": max_in_deg,
            "hubEntities": sweep_hubs,
            "guidance": (
                "High-fan-in shared symbol/contract detected (>=20 direct dependents). "
                "If changing a method signature, enum value, or field name, run exhaustive symbol reference search (`rg -w`) instead of relying only on top-K ranking."
                if sweep_hubs else ""
            ),
        },
    }


def _match_code_seeds(ents: list[str], q: str, nodes_meta: dict[str, Any] | None = None) -> tuple[list[str], str | None]:
    # Support explicit `module#func` or `module.func` or bare `func_name` lookup
    mod_part, sym_part = "", ""
    if "#" in q:
        mod_part, _, sym_part = q.partition("#")
    exact = [n for n in ents if n.lower().rsplit(":", 1)[-1].rsplit("/", 1)[-1].split(".")[0] == (mod_part or q)
             or n.lower().rsplit(":", 1)[-1].rsplit(".", 1)[-1] == (mod_part or q)]
    if exact and sym_part and nodes_meta:
        for n in exact:
            for fn in (nodes_meta.get(n) or {}).get("functions", ()):
                if fn.lower() == sym_part or fn.lower().endswith("." + sym_part):
                    return [n], fn.rsplit(".", 1)[-1]
        return exact, None
    if exact:
        return exact, None
    if nodes_meta:
        fn_hits: list[tuple[str, str]] = []
        mod_q, _, fn_q = q.rpartition(".") if "." in q else ("", "", q)
        for n in ents:
            meta = nodes_meta.get(n) or {}
            if mod_q and mod_q not in n.lower():
                continue
            for fn in meta.get("functions", ()):
                fn_low = fn.lower()
                if fn_low == fn_q or fn_low.endswith("." + fn_q):
                    fn_hits.append((n, fn.rsplit(".", 1)[-1]))
            for cls_nm in meta.get("classes", ()):
                if cls_nm.lower() == fn_q:
                    fn_hits.append((n, cls_nm))
        if fn_hits:
            return sorted({n for n, _ in fn_hits}), fn_hits[0][1]
    return [n for n in ents if q in n.lower()][:10], None


def code_neighbors(cg: dict[str, Any], term: str, idx: dict[str, set[str]], depth: int = 2, limit: int = 60) -> dict[str, Any]:
    q = term.strip().lower()
    t_idx = build_traversal_index(cg)
    nodes_meta = cg.get("nodes", {})
    ents = sorted(set(t_idx["adj"]) | set(nodes_meta))
    seeds, matched_sym = _match_code_seeds(ents, q, nodes_meta)
    seen = expand_smart_bfs(t_idx, seeds, depth=depth, target_symbol=matched_sym)
    rows = []
    edge_syms = t_idx.get("edgeSymbols") or {}
    for order_idx, (ent, (d, rel)) in sorted(enumerate(seen.items()), key=lambda x: (x[1][1][0], x[0])):
        if ent.startswith("api:") and d > 0:
            continue
        meta = nodes_meta.get(ent) or {}
        via_label = rel
        if d == 1 and seeds and rel == "<-DEPENDS_ON" and edge_syms.get((ent, seeds[0])):
            s_list = sorted(s for s in edge_syms[(ent, seeds[0])] if s != "*")
            if s_list:
                via_label = f"<-DEPENDS_ON({','.join(s_list[:4])})"
        row: dict[str, Any] = {"entity": ent, "hop": d, "via": via_label, "coveredBy": _entity_nodes(ent, idx)}
        if d == 0 and matched_sym:
            row["matchedSymbol"] = matched_sym
        if meta.get("role"):
            row["role"] = meta["role"]
        if meta.get("file"):
            row["file"] = meta["file"]
        rows.append(row)
    uncovered = [r["entity"] for r in rows if not r["coveredBy"] and not r["entity"].startswith("api:")]
    out_res: dict[str, Any] = {
        "seeds": seeds,
        "reachable": len(rows),
        "neighbors": rows[:limit],
        "uncoveredByGraph": uncovered[:limit],
        "uncoveredCount": len(uncovered),
    }
    if matched_sym:
        out_res["matchedSymbol"] = matched_sym
    return out_res


def fold_writer_entries(
    entries: list[dict[str, Any]],
    nodes_meta: dict[str, Any],
    min_group: int = 3,
) -> list[dict[str, Any]]:
    """Collapse >=min_group sibling implementations of the same interface sharing one write channel."""
    groups: dict[tuple[str, str], list[int]] = collections.defaultdict(list)
    for idx, item in enumerate(entries):
        chan = item.get("channel", "")
        if not chan.startswith("CALLS_WRITE_SERVICE -> "):
            continue
        for iface in item.get("implements", ()):
            groups[(iface, chan)].append(idx)

    folded_idxs: set[int] = set()
    rep_at: dict[int, dict[str, Any]] = {}
    for (iface, chan), idxs in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        active = [i for i in idxs if i not in folded_idxs]
        if len(active) < min_group:
            continue
        members = [entries[i] for i in active]
        imeta = nodes_meta.get(iface) or {}
        via_tgt = chan.split("->", 1)[1].strip() if "->" in chan else ""
        rep_at[active[0]] = {
            "entity": iface,
            "role": imeta.get("role", members[0].get("role", "service")),
            "file": imeta.get("file", members[0].get("file", "")),
            "channel": chan,
            "viaTarget": via_tgt,
            "foldedCount": len(members),
            "foldedEntities": [m["entity"] for m in members],
            "coveredBy": sorted({c for m in members for c in m.get("coveredBy", ())}),
        }
        folded_idxs.update(active)

    out: list[dict[str, Any]] = []
    for idx, item in enumerate(entries):
        if idx in rep_at:
            out.append(rep_at[idx])
        elif idx not in folded_idxs:
            out.append(item)
    return out


def _run_store_writers_query(
    graph_dir: Path,
    prof: dict[str, Any],
    target: str,
    matched_stores: set[str],
    cg: dict[str, Any],
) -> dict[str, Any]:
    nodes_meta = cg.get("nodes", {})
    edges = cg.get("edges", [])
    s_nodes = {f"state:store:{s}" for s in matched_stores}
    idx = reverse_index(graph_dir, prof)
    g = load_graph(graph_dir, prof)

    defs = sorted(e["source"] for e in edges if e["relation"] == "MAPS_STORE" and e["target"] in s_nodes)
    direct_writers: dict[str, str] = {}
    readers: list[str] = []
    for e in edges:
        if e["target"] in s_nodes:
            if e["relation"] == "WRITES_STORE":
                direct_writers[e["source"]] = f"WRITES_STORE -> {e['target']}"
            elif e["relation"] == "READS_STORE":
                readers.append(e["source"])

    normal_writers, bypass_writers, uncovered_writers = [], [], []
    tla_specs: set[str] = set()
    covering_docs: set[str] = set()
    for sn in s_nodes:
        covering_docs.update(_entity_nodes(sn, idx))
    for dnode in defs:
        covering_docs.update(_entity_nodes(dnode, idx))

    for w in sorted(direct_writers):
        meta = nodes_meta.get(w) or {}
        cov = _entity_nodes(w, idx)
        covering_docs.update(cov)
        if not cov:
            uncovered_writers.append(w)
        item = {
            "entity": w,
            "role": meta.get("role", "unknown"),
            "file": meta.get("file", ""),
            "channel": direct_writers[w],
            "coveredBy": cov,
        }
        fstr = meta.get("file", "")
        if _FE_BYPASS_OR_ASYNC_RE.search(w) or _FE_BYPASS_OR_ASYNC_RE.search(fstr):
            bypass_writers.append(item)
        else:
            normal_writers.append(item)

    for doc_rel in covering_docs:
        if doc_rel in g["nodes"]:
            tla_specs.update(g["nodes"][doc_rel]["tlaSpecs"])

    return {
        "mode": "writers",
        "targetKind": "store",
        "target": target,
        "found": True,
        "stores": sorted(matched_stores),
        "storeDefinitions": defs,
        "normalWriters": normal_writers,
        "bypassAndAsyncWriters": bypass_writers,
        "readers": sorted(set(readers)),
        "uncoveredWriters": uncovered_writers,
        "tlaSpecs": sorted(tla_specs),
        "coveringDocNodes": sorted(covering_docs),
    }


def run_writers_query(graph_dir: Path, prof: dict[str, Any], target: str, cg: dict[str, Any]) -> dict[str, Any]:
    raw_t = target.strip()
    q = raw_t.lower()
    nodes_meta = cg.get("nodes", {})
    edges = cg.get("edges", [])
    known_stores = (
        set((cg.get("feStores") or {}).keys())
        | {n[12:] for n in nodes_meta if n.startswith("state:store:")}
        | {e["target"][12:] for e in edges if e["target"].startswith("state:store:")}
    )
    force_store = q.startswith("state:store:") or (q.startswith("use") and q.endswith("store"))
    q_store = q[12:] if q.startswith("state:store:") else re.sub(r"^use(.+)store$", r"\1", q)
    matched_stores: set[str] = set()
    if q_store in known_stores:
        matched_stores.add(q_store)
    else:
        for sid, smeta in (cg.get("feStores") or {}).items():
            if smeta.get("hook", "").lower() == q or sid.lower().replace("-", "_") == q_store.replace("-", "_"):
                matched_stores.add(sid)
        if not matched_stores and force_store:
            matched_stores.update(s for s in known_stores if q_store in s.lower())

    if force_store and matched_stores:
        return _run_store_writers_query(graph_dir, prof, target, matched_stores, cg)

    if q.startswith("db:table:"):
        q = q[9:]
    known_tables = set(cg.get("tables", {})) | {e["target"][9:] for e in edges if e["target"].startswith("db:table:")}

    matched_tables: set[str] = set()
    if q in known_tables:
        matched_tables.add(q)
    else:
        # Check if target names a DO/Entity mapped to a table
        for nid, meta in nodes_meta.items():
            if meta.get("table") and (nid.lower().endswith(":" + q) or nid.lower().endswith("." + q)):
                matched_tables.add(meta["table"])
        if not matched_tables:
            matched_tables.update(t for t in known_tables if q in t)

    if not matched_tables:
        if not matched_stores:
            matched_stores.update(s for s in known_stores if q_store in s.lower())
        if matched_stores:
            return _run_store_writers_query(graph_dir, prof, target, matched_stores, cg)
        return {"mode": "writers", "target": target, "found": False, "tables": [], "stores": [],
                "hint": "No matching database table, mapped entity, or frontend store found"}

    t_nodes = {f"db:table:{t}" for t in matched_tables}
    idx = reverse_index(graph_dir, prof)
    g = load_graph(graph_dir, prof)

    entities = sorted(e["source"] for e in edges if e["relation"] == "MAPS_TABLE" and e["target"] in t_nodes)
    ent_set = set(entities)
    xml_writes = [
        {"xml": e["source"], "table": e["target"][9:], "relation": e["relation"], "evidence": e.get("evidence", "")}
        for e in edges if e["target"] in t_nodes and e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE") and e["source"].startswith("be:xml:")
    ]
    write_xml_set = {x["xml"] for x in xml_writes}

    # Mappers capable of writing to the table
    xml_bound_mappers = {e["source"] for e in edges if e["relation"] == "BINDS_XML" and e["target"] in write_xml_set}
    entity_mappers = {e["source"] for e in edges if e["relation"] == "MANAGES_ENTITY" and e["target"] in ent_set}
    direct_table_mappers = {e["source"] for e in edges if e["relation"] == "WRITES_TABLE" and e["target"] in t_nodes and e["source"].startswith("be:class:")}
    all_write_mappers = xml_bound_mappers | entity_mappers | direct_table_mappers

    # Services/components calling write methods on those mappers, or writing directly to tables (Py/TS/Go)
    direct_writers: dict[str, str] = {}
    for e in edges:
        if e["target"] in t_nodes and e["relation"] in ("WRITES_TABLE", "LOCKS_TABLE") and not e["source"].startswith("be:xml:"):
            srole = (nodes_meta.get(e["source"]) or {}).get("role", "")
            if srole != "mapper":
                direct_writers[e["source"]] = f"{e['relation']} -> {e['target']}"
        if e["target"] in all_write_mappers and e["relation"] == "CALLS_REPO_WRITE":
            direct_writers[e["source"]] = f"CALLS_REPO_WRITE -> {e['target']}"
        elif e["target"] in xml_bound_mappers and e["relation"] == "CALLS_REPO" and e["source"] not in direct_writers:
            # Conservative fallback when XML has write statements and caller calls repo
            direct_writers[e["source"]] = f"CALLS_REPO(xml-has-writes) -> {e['target']}"

    # Include 1:1 interface counterparts & direct 1-hop service/job callers (filtering out read-only callers)
    impl_to_ifaces: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        if e["relation"] == "IMPLEMENTS":
            impl_to_ifaces[e["source"]].add(e["target"])
    base_direct_set = set(direct_writers)
    write_ports = {iface for w in base_direct_set for iface in impl_to_ifaces.get(w, ())}
    base_targets = base_direct_set | write_ports
    read_only_name_re = re.compile(
        r"(?:Query|Read|Screen|Overview|Export|Detail|Source|Profile|Translation|Translator|Convert|Converter|Validator)"
        r"(?:Service|ServiceImpl|Component|Impl)?$"
    )
    for e in edges:
        if e["relation"] == "DEPENDS_ON" and e["target"] in base_targets:
            src = e["source"]
            srole = (nodes_meta.get(src) or {}).get("role", "")
            if src in direct_writers or srole not in ("service", "component", "job") or read_only_name_re.search(src):
                continue
            ev = e.get("evidence", "")
            if ev.startswith("calls:"):
                called_ms = [m for m in ev[6:].split(",") if m]
                if called_ms and all(m.startswith(_PURE_READ_CALL_PREFIXES) for m in called_ms):
                    continue
            direct_writers[src] = f"CALLS_WRITE_SERVICE -> {e['target']}"

    writer_and_ifaces = set(direct_writers) | {iface for w in direct_writers for iface in impl_to_ifaces.get(w, ())}
    entry_controllers = sorted({
        e["source"] for e in edges
        if e["target"] in writer_and_ifaces and (nodes_meta.get(e["source"]) or {}).get("role") == "controller"
    })

    has_storefront_writer = any(
        _STOREFRONT_MODULE_PATH_RE.search((nodes_meta.get(w) or {}).get("file", ""))
        for w in base_direct_set
    )

    normal_writers, bypass_writers, uncovered_writers = [], [], []
    tla_specs: set[str] = set()
    covering_docs: set[str] = set()
    for t in t_nodes:
        covering_docs.update(_entity_nodes(t, idx))

    for w in sorted(direct_writers):
        meta = nodes_meta.get(w) or {}
        cov = _entity_nodes(w, idx)
        covering_docs.update(cov)
        if not cov:
            uncovered_writers.append(w)
        f_path = meta.get("file", "")
        chan = direct_writers[w]
        sym_tail = w.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
        f_stem = Path(f_path).stem if f_path else ""
        is_direct_repo_or_sql = not chan.startswith("CALLS_WRITE_SERVICE")
        bypass_kind = ""
        if (
            meta.get("role") == "job"
            or _ASYNC_OR_BYPASS_SYMBOL_RE.search(sym_tail)
            or _ASYNC_OR_BYPASS_SYMBOL_RE.search(f_stem)
        ):
            bypass_kind = "async_or_job"
        elif is_direct_repo_or_sql and (
            _ADMIN_SYMBOL_RE.search(sym_tail)
            or (
                has_storefront_writer
                and _ADMIN_MODULE_PATH_RE.search(f_path)
                and not _STOREFRONT_MODULE_PATH_RE.search(f_path)
            )
        ):
            bypass_kind = "backoffice_direct"

        item: dict[str, Any] = {
            "entity": w,
            "role": meta.get("role", "unknown"),
            "file": f_path,
            "channel": chan,
            "implements": sorted(impl_to_ifaces.get(w, ())),
            "coveredBy": cov,
        }
        if bypass_kind:
            item["bypassKind"] = bypass_kind
            bypass_writers.append(item)
        else:
            normal_writers.append(item)

    for doc_rel in covering_docs:
        if doc_rel in g["nodes"]:
            tla_specs.update(g["nodes"][doc_rel]["tlaSpecs"])

    return {
        "mode": "writers",
        "target": target,
        "found": True,
        "tables": sorted(matched_tables),
        "mappedEntities": entities,
        "xmlWriteChannels": sorted(xml_writes, key=lambda x: (x["xml"], x["relation"])),
        "normalWriters": normal_writers,
        "groupedNormalWriters": fold_writer_entries(normal_writers, nodes_meta),
        "bypassAndAsyncWriters": bypass_writers,
        "entryControllers": entry_controllers,
        "uncoveredWriters": uncovered_writers,
        "tlaSpecs": sorted(tla_specs),
        "coveringDocNodes": sorted(covering_docs),
    }


def run_field_query(graph_dir: Path, prof: dict[str, Any], field_spec: str, cg: dict[str, Any]) -> dict[str, Any]:
    raw = field_spec.strip()
    if "#" in raw:
        qual, _, fpart = raw.partition("#")
    elif "." in raw:
        qual, _, fpart = raw.rpartition(".")
    else:
        qual, fpart = "", raw
    qual_l = qual.strip().lower()
    qual_stem = (
        (qual_l[:-3] + "y") if qual_l.endswith("ies") and len(qual_l) > 4
        else (qual_l[:-1] if qual_l.endswith("s") and len(qual_l) > 3 else qual_l)
    )
    fpart = fpart.strip()
    col_snake = camel_to_snake(fpart)
    prop_camel = snake_to_camel(col_snake)
    prop_l = prop_camel.lower()

    tables = cg.get("tables", {})
    nodes_meta = cg.get("nodes", {})

    db_cols = [
        {"table": t, "column": c}
        for t, cols in sorted(tables.items())
        for c in cols
        if (c == col_snake or c == fpart.lower()) and (not qual_l or qual_l in t)
    ]
    matched_table_names = {x["table"] for x in db_cols}

    entity_hits = []
    entity_seed_ids: list[str] = []
    for nid, meta in sorted(nodes_meta.items()):
        if meta.get("role") != "entity":
            continue
        if qual_l and not (qual_l in nid.lower() or (meta.get("table") and qual_l in meta["table"])):
            if matched_table_names and meta.get("table") not in matched_table_names:
                continue
        for f in meta.get("fields", []):
            if f["column"] == col_snake or f["name"].lower() == prop_l:
                entity_hits.append({"entity": nid, "file": meta.get("file", ""), "table": meta.get("table"), "field": f["name"], "column": f["column"]})
                entity_seed_ids.append(nid)

    # Compute domain neighborhood if we anchored onto specific table(s) or entity(ies)
    domain_scope: set[str] = set()
    if qual_l and (entity_seed_ids or matched_table_names):
        t_idx = build_traversal_index(cg)
        seeds = entity_seed_ids + [f"db:table:{t}" for t in matched_table_names]
        domain_scope = set(expand_smart_bfs(t_idx, seeds, depth=3, hub_cap=30, table_hub_cap=15, hop2_cap=0))

    contract_hits = []
    for nid, meta in sorted(nodes_meta.items()):
        if meta.get("role") not in ("vo", "fe_module", "fe_api", "fe_store", "fe_view", "ts_module"):
            continue
        nid_l = nid.lower()
        file_l = meta.get("file", "").lower()
        f_list = meta.get("fields", [])
        owner_matches = bool(qual_l) and any(
            qual_l in (f.get("owner") or "").lower() or qual_stem in (f.get("owner") or "").lower()
            for f in f_list
        )
        name_matches_qual = (bool(qual_l) and (qual_l in nid_l or qual_l in file_l or qual_stem in nid_l or qual_stem in file_l)) or owner_matches
        if qual_l and not domain_scope and not name_matches_qual:
            continue
        if domain_scope and nid not in domain_scope and not name_matches_qual:
            continue
        for f in f_list:
            if owner_matches and qual_l and f.get("owner") and qual_l not in f["owner"].lower() and qual_stem not in f["owner"].lower():
                continue
            if f["column"] == col_snake or f["name"].lower() == prop_l:
                hit_obj: dict[str, Any] = {
                    "entity": nid,
                    "role": meta.get("role"),
                    "file": meta.get("file", ""),
                    "field": f["name"],
                    "inDomainNeighborhood": bool(nid in domain_scope) if domain_scope else None,
                }
                if f.get("owner"):
                    hit_obj["owner"] = f["owner"]
                contract_hits.append(hit_obj)

    convert_hits = []
    for nid, meta in sorted(nodes_meta.items()):
        if meta.get("role") != "convert":
            continue
        if domain_scope and nid not in domain_scope:
            continue
        mapped = [pair for pair in meta.get("mappings", []) if prop_l in pair[0].lower() or prop_l in pair[1].lower()]
        if mapped or (domain_scope and nid in domain_scope):
            convert_hits.append({"entity": nid, "file": meta.get("file", ""), "explicitMappings": mapped})

    xml_hits = []
    for nid, meta in sorted(nodes_meta.items()):
        if meta.get("role") != "mapper_xml":
            continue
        if domain_scope and nid not in domain_scope:
            continue
        c_matches = [cp for cp in meta.get("columnProps", []) if cp[0] == col_snake or cp[1].lower() == prop_l]
        p_matches = [p for p in meta.get("paramProps", []) if p.lower() == prop_l or camel_to_snake(p) == col_snake]
        if c_matches or p_matches:
            xml_hits.append({"xml": nid, "file": meta.get("file", ""), "resultMap": c_matches, "params": p_matches})

    g = load_graph(graph_dir, prof)
    doc_hits = []
    for r, info in g["nodes"].items():
        if r == "README.md":
            continue
        raw_l = info["raw"].lower()
        if col_snake in raw_l or prop_l in raw_l:
            if not qual_l or qual_l in raw_l or any(t in raw_l for t in matched_table_names):
                doc_hits.append({"node": r, "title": info["title"], "status": info["status"]})

    return {
        "mode": "field",
        "fieldSpec": field_spec,
        "normalized": {"column": col_snake, "property": prop_camel, "qualifier": qual or None},
        "dbColumns": db_cols[:30],
        "entityFields": entity_hits[:30],
        "contractFields": contract_hits[:50],
        "converts": convert_hits[:20],
        "xmlReferences": xml_hits[:30],
        "docNodes": doc_hits[:15],
    }


def run_query(graph_dir: Path, prof: dict[str, Any], impact: str | None = None, path_pair: list[str] | None = None,
              god_nodes: bool = False, drifts: bool = False, tla_only: bool = False,
              writers: str | None = None, field: str | None = None, rule: str | None = None,
              code_graph: dict[str, Any] | None = None, depth: int = 2) -> dict[str, Any]:
    if writers:
        if not code_graph:
            return {"mode": "writers", "error": "CODE_GRAPH_REQUIRED: run without --no-code-graph"}
        return run_writers_query(graph_dir, prof, writers, code_graph)
    if field:
        if not code_graph:
            return {"mode": "field", "error": "CODE_GRAPH_REQUIRED: run without --no-code-graph"}
        return run_field_query(graph_dir, prof, field, code_graph)

    g = load_graph(graph_dir, prof)
    nodes, out_e, in_e = g["nodes"], g["out"], g["in"]
    if rule:
        rq = rule.strip().lower()
        matched_rules = [
            {"node": r, **rrow}
            for r, i in sorted(nodes.items())
            for rrow in i.get("rules", [])
            if rq in rrow["ruleId"].lower() or rq in rrow["statement"].lower()
            or rq in rrow["oughtSource"].lower() or any(rq in a.lower() for a in rrow["isAnchors"])
        ]
        return {"mode": "rule", "query": rule, "count": len(matched_rules), "rules": matched_rules}
    if god_nodes:
        ranked = sorted(({"node": r, "title": i["title"], "status": i["status"], "inLinks": len(in_e[r]), "outLinks": len(out_e[r]),
                          "anchorCount": len(i["anchors"]), "hubScore": len(in_e[r]) * 3 + len(out_e[r])}
                         for r, i in nodes.items() if r != "README.md"), key=lambda x: (-x["hubScore"], x["node"]))
        out: dict[str, Any] = {"mode": "god-nodes", "docHubs": ranked[:15]}
        if code_graph:
            deg = collections.Counter(e["target"] for e in code_graph["edges"]) + collections.Counter(e["source"] for e in code_graph["edges"])
            out["codeHubs"] = [{"entity": n, "degree": c} for n, c in deg.most_common(40) if not n.startswith("api:")][:15]
        return out
    if drifts:
        items = [{"node": r, "title": i["title"], "status": i["status"], "driftTags": i["driftTags"]} for r, i in nodes.items()
                 if r != "README.md" and (i["status"] != "ACTIVE" or i["driftTags"] or "[CONTRACT_DRIFT" in i["raw"] or "[AMBIGUOUS" in i["raw"])]
        rule_drifts = [{"node": r, **rrow} for r, i in sorted(nodes.items()) for rrow in i.get("rules", []) if rrow["status"] != "ACTIVE"]
        return {"mode": "drifts", "count": len(items), "items": items, "ruleDrifts": rule_drifts}
    if tla_only:
        items = [{"node": r, "title": i["title"], "tlaSpecs": i["tlaSpecs"]} for r, i in nodes.items() if i["tlaSpecs"] or "[TLA_CANDIDATE]" in i["raw"]]
        return {"mode": "tla", "count": len(items), "totalInvariantAnchors": sum(len(i["tlaSpecs"]) for i in items), "items": items}
    if path_pair:
        excl = tuple(prof.get("pathExcludePrefixes", [])) + ("README.md",)
        starts, ends = _resolve(g, path_pair[0]), set(_resolve(g, path_pair[1]))
        adj: dict[str, set[str]] = collections.defaultdict(set)
        for u, vs in out_e.items():
            for v in vs:
                if not u.startswith(excl) and not v.startswith(excl):
                    adj[u].add(v)
                    adj[v].add(u)
        queue = collections.deque([[s] for s in starts])
        seen = set(starts)
        while queue:
            cur = queue.popleft()
            if cur[-1] in ends:
                return {"mode": "path", "found": True, "hopCount": len(cur) - 1,
                        "nodes": [{"node": n, "title": nodes[n]["title"], "status": nodes[n]["status"]} for n in cur],
                        "excludedHubs": list(excl)}
            for nb in sorted(adj[cur[-1]]):
                if nb not in seen:
                    seen.add(nb)
                    queue.append(cur + [nb])
        return {"mode": "path", "found": False, "starts": starts, "ends": sorted(ends), "excludedHubs": list(excl)}

    q = (impact or "").strip().lower()
    if len(q) < 3:
        return {"mode": "impact", "error": "QUERY_TOO_SHORT: use >= 3 characters (class, table, endpoint path, file)"}

    broad_prefixes = tuple((prof.get("eval") or {}).get("broadNodePrefixes") or ["capabilities/", "ledgers/"]) + ("README.md",)
    idx = reverse_index(graph_dir, prof)
    cg_res = code_neighbors(code_graph, q, idx, depth=depth) if code_graph else None

    hits_by_node: dict[str, tuple[int, dict[str, Any]]] = {}
    for r, i in nodes.items():
        if r == "README.md":
            continue
        m_anc = [a for a in i["anchors"] if q in a.lower()]
        m_rad = [ln for ln in i["radarLines"] if q in ln.lower()]
        sc = len(m_anc) * 10 + len(m_rad) * 5 + (12 if q in i["title"].lower() or q in i["id"].lower() or q in r.lower() else 0)
        if sc == 0 and q in i["raw"].lower():
            sc = 2
        if sc:
            focus_bonus = 0 if r.startswith(broad_prefixes) else 8
            hits_by_node[r] = (sc + focus_bonus, {
                "node": r, "title": i["title"], "status": i["status"], "score": sc + focus_bonus,
                "tlaSpecs": i["tlaSpecs"], "matchedAnchors": m_anc[:20],
                "blastRadiusRadar": i["radarLines"],
                "neighbors": sorted((out_e[r] | in_e[r]) - {"README.md"}),
            })

    # Bridge unanchored VO/DO/Component queries via 1-hop code neighbors into owning doc nodes
    if cg_res:
        for nb in cg_res.get("neighbors", []):
            if nb["hop"] <= 1 and nb.get("coveredBy"):
                for doc_rel in nb["coveredBy"]:
                    if doc_rel not in hits_by_node and doc_rel in nodes and doc_rel != "README.md":
                        i = nodes[doc_rel]
                        base_sc = 6 if not doc_rel.startswith(broad_prefixes) else 2
                        hits_by_node[doc_rel] = (base_sc, {
                            "node": doc_rel, "title": i["title"], "status": i["status"], "score": base_sc,
                            "bridgedVia": nb["entity"], "tlaSpecs": i["tlaSpecs"], "matchedAnchors": [],
                            "blastRadiusRadar": i["radarLines"],
                            "neighbors": sorted((out_e[doc_rel] | in_e[doc_rel]) - {"README.md"}),
                        })

    ranked_hits = sorted(hits_by_node.values(), key=lambda x: (-x[0], x[1]["node"]))
    res: dict[str, Any] = {"mode": "impact", "query": impact, "matchCount": len(ranked_hits), "docNodes": [h[1] for h in ranked_hits[:8]]}
    if cg_res is not None:
        res["codeGraph"] = cg_res
        if ("." in (impact or "") or "#" in (impact or "")) and not (impact or "").strip().startswith("/"):
            res["fieldLineage"] = run_field_query(graph_dir, prof, impact or "", code_graph)
    else:
        res["codeGraph"] = {"note": "code graph unavailable; run `scan --write-code-graph` (or query --refresh-code-graph)"}
    return res
