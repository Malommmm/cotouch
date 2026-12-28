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
    "select", "get", "find", "query", "list", "page", "count", "exist", "exists", "has", "is",
    "load", "fetch", "search", "read", "peek", "convert", "to", "build", "parse",
    "format", "check", "validate", "verify",
    "detail", "details", "info", "summary", "summarize", "stat", "stats", "calc", "calculate", "compute", "export",
    "view", "show", "preview", "lookup", "resolve", "describe", "inspect",
    "can", "should", "allow", "match", "assemble", "render",
)
_PURE_READ_CALL_RE = re.compile(
    r"^(?:" + "|".join(_PURE_READ_CALL_PREFIXES) + r")(?:$|[A-Z_0-9])"
)
_FE_BYPASS_OR_ASYNC_RE = re.compile(
    r"(?:^|[/._:-])(?:guard|guards|interceptor|interceptors|middleware|worker|workers|socket|websocket|persist|polling|sync|admin|recovery|backfill)(?:[/._:-]|[A-Z]|$)"
    r"|(?:Guard|Guards|Interceptor|Interceptors|Middleware|Worker)(?:\.[A-Za-z0-9]+)?$",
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


_VIRTUAL_NODE_PREFIXES = ("db:table:", "state:store:", "api:", "event:", "cache:", "lock:", "perm:", "config:")
_GENERIC_MODULE_STEMS = {
    "index", "service", "services", "models", "model", "views", "view",
    "schemas", "schema", "enums", "enum", "flows", "flow", "tasks", "task",
    "hook", "hooks", "types", "utils", "form", "route", "routes", "router",
    "controller", "controllers", "api", "store", "stores", "dao", "repo",
    "repository", "config", "constants", "__init__",
}

_EDGE_TIER = {
    "IMPLEMENTS": 0, "<-IMPLEMENTS": 0, "BINDS_XML": 0, "<-BINDS_XML": 0,
    "MANAGES_ENTITY": 0, "<-MANAGES_ENTITY": 0, "DEPENDS_ON": 0, "<-DEPENDS_ON": 0,
    "FE_IMPORTS": 0, "<-FE_IMPORTS": 0, "RENDERS_VIEW": 0, "<-RENDERS_VIEW": 0,
    "MAPS_STORE": 0, "<-MAPS_STORE": 0,
    "CALLS_REPO_WRITE": 0, "<-CALLS_REPO_WRITE": 0, "CALLS_REPO": 0, "<-CALLS_REPO": 0,
    "PUBLISHES_EVENT": 0, "<-PUBLISHES_EVENT": 0, "HANDLES_EVENT": 0, "<-HANDLES_EVENT": 0,
    "DEFERS_AFTER_COMMIT": 0, "<-DEFERS_AFTER_COMMIT": 0,
    "NAVIGATES_TO": 1, "<-NAVIGATES_TO": 1,
    "ADVISES": 0, "<-ADVISES": 0,
    "CHECKS_PERMISSION": 0, "<-CHECKS_PERMISSION": 0, "GUARDS_UI_PERMISSION": 0, "<-GUARDS_UI_PERMISSION": 0,
    "CONVERTS_TYPE": 1, "<-CONVERTS_TYPE": 1, "USES_CONVERT": 1, "<-USES_CONVERT": 1,
    "USES_ENTITY": 1, "<-USES_ENTITY": 1, "USES_CONTRACT": 1, "<-USES_CONTRACT": 1,
    "CACHES_KEY": 1, "<-CACHES_KEY": 1, "EVICTS_KEY": 1, "<-EVICTS_KEY": 1, "WRITES_STORAGE": 1, "<-WRITES_STORAGE": 1,
    "LOCKS_KEY": 1, "<-LOCKS_KEY": 1,
    "READS_CONFIG": 1, "<-READS_CONFIG": 1,
    "USES_CONSTANTS": 2, "<-USES_CONSTANTS": 2,
    "WRITES_TABLE": 1, "<-WRITES_TABLE": 1, "LOCKS_TABLE": 1, "<-LOCKS_TABLE": 1,
    "WRITES_STORE": 1, "<-WRITES_STORE": 1, "READS_STORE": 1, "<-READS_STORE": 1,
    "CALLS_HTTP": 1, "<-CALLS_HTTP": 1, "HANDLED_BY": 1, "<-HANDLED_BY": 1,
    "RETURNS_DTO": 0, "<-RETURNS_DTO": 0, "ACCEPTS_DTO": 0, "<-ACCEPTS_DTO": 0,
}

_PPR_EDGE_WEIGHT = {
    "IMPLEMENTS": 1.0, "BINDS_XML": 1.0, "RENDERS_VIEW": 0.95, "MAPS_STORE": 0.95,
    "MANAGES_ENTITY": 0.9, "MAPS_TABLE": 0.85,
    "CALLS_REPO_WRITE": 0.9, "CALLS_REPO": 0.8,
    "PUBLISHES_EVENT": 0.9, "HANDLES_EVENT": 0.9, "DEFERS_AFTER_COMMIT": 0.9,
    "NAVIGATES_TO": 0.7,
    "ADVISES": 0.85,
    "CHECKS_PERMISSION": 0.85, "GUARDS_UI_PERMISSION": 0.85,
    "EVICTS_KEY": 0.85, "WRITES_STORAGE": 0.85, "CACHES_KEY": 0.75, "LOCKS_KEY": 0.85,
    "READS_CONFIG": 0.65,
    "WRITES_TABLE": 0.85, "LOCKS_TABLE": 0.85, "READS_TABLE": 0.6,
    "WRITES_STORE": 0.85, "READS_STORE": 0.65,
    "CALLS_HTTP": 0.85, "HANDLED_BY": 0.85,
    "RETURNS_DTO": 0.85, "ACCEPTS_DTO": 0.85,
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
    if via in ("RETURNS_DTO", "<-RETURNS_DTO"):
        return "endpoint response DTO contract"
    if via in ("ACCEPTS_DTO", "<-ACCEPTS_DTO"):
        return "endpoint request DTO contract"
    if via in ("PUBLISHES_EVENT", "<-HANDLES_EVENT"):
        return "async event / MQ subscriber"
    if via in ("HANDLES_EVENT", "<-PUBLISHES_EVENT"):
        return "async event / MQ publisher"
    if via == "DEFERS_AFTER_COMMIT":
        return "deferred afterCommit async callback target"
    if via == "<-DEFERS_AFTER_COMMIT":
        return "triggers deferred afterCommit callback"
    if via in ("NAVIGATES_TO", "<-NAVIGATES_TO"):
        return "uni-app / page route navigation"
    if via == "<-ADVISES":
        return "Spring AOP aspect advising this file"
    if via == "ADVISES":
        return "advised target intercepted by this AOP aspect"
    if via in ("WRITES_STORAGE", "<-WRITES_STORAGE"):
        return "writes shared frontend storage key"
    if via in ("CACHES_KEY", "<-CACHES_KEY", "EVICTS_KEY", "<-EVICTS_KEY"):
        return "shares cache key (read / evict)"
    if via in ("LOCKS_KEY", "<-LOCKS_KEY"):
        return "competes on shared distributed lock"
    if via in ("CHECKS_PERMISSION", "<-CHECKS_PERMISSION", "GUARDS_UI_PERMISSION", "<-GUARDS_UI_PERMISSION"):
        return "shares RBAC permission code"
    if via in ("READS_CONFIG", "<-READS_CONFIG"):
        return "shares config / feature-flag key"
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


def classify_touchpoint_confidence(via: str, hop: int, reasons: list[str] | None = None, edge_conf: str = "") -> str:
    """Normalize a touchpoint's linkage into EXACT / INFERRED / HEURISTIC for transparent agent & human triage."""
    if edge_conf == "HEURISTIC" or via in ("GIT_HISTORY", "LEXICAL_BRIDGE"):
        return "HEURISTIC"
    if edge_conf == "EXTRACTED":
        return "EXACT"
    if edge_conf == "INFERRED":
        return "INFERRED"
    if hop == 0:
        return "EXACT"
    raw_via = via[2:] if via.startswith("<-") else via
    base_via = raw_via.split("(", 1)[0]
    if base_via in ("BYPASS_WRITER", "BYPASS_STORE_WRITER", "PPR-3hop"):
        return "INFERRED"
    exact_rels = {
        "IMPLEMENTS", "BINDS_XML", "MANAGES_ENTITY", "CALLS_REPO_WRITE", "CALLS_REPO",
        "MAPS_TABLE", "MAPS_STORE", "WRITES_TABLE", "LOCKS_TABLE", "WRITES_STORE",
        "RETURNS_DTO", "ACCEPTS_DTO", "HANDLED_BY", "CALLS_HTTP", "DEPENDS_ON",
        "FE_IMPORTS", "RENDERS_VIEW", "USES_CONTRACT", "USES_ENTITY", "USES_CONVERT",
        "CONVERTS_TYPE", "ADVISES", "IMPLEMENTS_GRPC", "CALLS_GRPC",
        "DEFERS_AFTER_COMMIT", "NAVIGATES_TO",
    }
    if hop == 1 and base_via in exact_rels:
        return "EXACT"
    if reasons and any(r.startswith(("AOP aspect advising", "writes same table:", "paired MyBatis XML", "interface / implementation pair")) for r in reasons):
        return "EXACT"
    return "INFERRED"


def _domain_affinity_token(ent: str) -> str:
    tail = ent
    for pfx in ("be:class:", "be:py:", "be:ts:", "be:go:", "be:xml:"):
        if tail.startswith(pfx):
            tail = tail[len(pfx):]
            break
    else:
        if tail.startswith("fe:"):
            parts = tail.split(":", 2)
            tail = parts[2] if len(parts) == 3 else tail
    if "/" in tail:
        segs = [s for s in tail.split("/") if s and s not in ("src", "app", "apps", "packages", "main", "java", "kotlin", "resources")]
        if not segs:
            return tail
        last = segs[-1].rsplit(".", 1)[0] if "." in segs[-1] else segs[-1]
        if last.lower() in _GENERIC_MODULE_STEMS and len(segs) >= 2:
            return f"{segs[-2]}/{last}"
        return last
    return tail.rsplit(".", 1)[-1]


def _common_prefix_len(a: str, b: str) -> int:
    sa = _domain_affinity_token(a)
    sb = _domain_affinity_token(b)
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
    edge_conf: dict[tuple[str, str], str] = {}
    _conf_rank = {"EXTRACTED": 3, "INFERRED": 2, "HEURISTIC": 1}
    for e in cg.get("edges", []):
        s, t, r = e["source"], e["target"], e["relation"]
        adj[s].add((t, r))
        adj[t].add((s, "<-" + r))
        ec = e.get("confidence", "INFERRED")
        for pair in ((s, t), (t, s)):
            prev_c = edge_conf.get(pair)
            if prev_c is None or _conf_rank.get(ec, 0) > _conf_rank.get(prev_c, 0):
                edge_conf[pair] = ec
        if e.get("symbols"):
            edge_symbols[(s, t)].update(e["symbols"])
        if not s.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:")) and not t.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:")):
            deg[s] += 1
            deg[t] += 1
            out_deg[s] += 1
            in_deg[t] += 1
        else:
            if s.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:")):
                deg[s] += 1
            if t.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:")):
                deg[t] += 1
        if r == "IMPLEMENTS":
            impls_of[t].add(s)
        elif r == "BINDS_XML":
            xml_pairs[s].add(t)
            xml_pairs[t].add(s)

    gdeg = cg.get("globalDegrees") or {}
    for nid, dvals in gdeg.items():
        if isinstance(dvals, (list, tuple)) and len(dvals) >= 3:
            gd, gin, gout = int(dvals[0]), int(dvals[1]), int(dvals[2])
            if gd > deg[nid]:
                deg[nid] = gd
            if gin > in_deg[nid]:
                in_deg[nid] = gin
            if gout > out_deg[nid]:
                out_deg[nid] = gout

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
            "nodes": cg.get("nodes", {}), "edgeSymbols": edge_symbols, "edgeConf": edge_conf,
            "rawEdges": cg.get("edges", []), "globalDegrees": gdeg,
            "learnedEdgeWeights": dict(cg.get("learnedEdgeWeights") or {})}


_BFS_BUCKET_QUOTAS: tuple[tuple[str, int], ...] = (
    ("data_contract", 2),
    ("http_dto", 2),
    ("async_channel", 2),
    ("code_structural", 3),
    ("low_priority", 1),
)
_BFS_DATA_RELS = frozenset({
    "BINDS_XML", "WRITES_TABLE", "LOCKS_TABLE", "MAPS_TABLE", "MANAGES_ENTITY",
    "CALLS_REPO_WRITE", "CALLS_REPO", "WRITES_STORE", "MAPS_STORE",
})
_BFS_HTTP_DTO_RELS = frozenset({
    "CALLS_HTTP", "HANDLED_BY", "RETURNS_DTO", "ACCEPTS_DTO",
    "RENDERS_VIEW", "NAVIGATES_TO", "IMPLEMENTS_GRPC", "CALLS_GRPC",
})
_BFS_ASYNC_RELS = frozenset({
    "PUBLISHES_EVENT", "HANDLES_EVENT", "DEFERS_AFTER_COMMIT",
    "CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE", "LOCKS_KEY", "ADVISES",
    "CHECKS_PERMISSION", "GUARDS_UI_PERMISSION", "READS_CONFIG",
})
_BFS_STRUCTURAL_RELS = frozenset({
    "IMPLEMENTS", "USES_CONTRACT", "USES_ENTITY", "USES_CONVERT",
    "CONVERTS_TYPE", "DEPENDS_ON", "FE_IMPORTS", "READS_TABLE", "READS_STORE",
})


def _bfs_channel_bucket(rel: str, is_cross_http_view: bool = False) -> str:
    if is_cross_http_view:
        return "http_dto"
    base = rel[2:] if rel.startswith("<-") else rel
    if base in _BFS_DATA_RELS:
        return "data_contract"
    if base in _BFS_HTTP_DTO_RELS:
        return "http_dto"
    if base in _BFS_ASYNC_RELS:
        return "async_channel"
    if base in _BFS_STRUCTURAL_RELS:
        return "code_structural"
    return "low_priority"


def _interleave_bfs_candidates(
    candidates: list[tuple[tuple[int, int, int, str], str, str, str]],
    hop2_cap: int = 22,
) -> list[tuple[tuple[int, int, int, str], str, str, str]]:
    """Preserve top global-affinity BFS head order while reserving tail slots via round-robin across underrepresented channels."""
    candidates.sort(key=lambda x: x[0])
    if not hop2_cap or len(candidates) <= hop2_cap:
        return candidates
    head_keep = max(1, hop2_cap - 4) if hop2_cap >= 12 else max(1, hop2_cap // 2)
    head = candidates[:head_keep]
    tail = candidates[head_keep:]
    if not tail:
        return head
    buckets: dict[str, list[tuple[tuple[int, int, int, str], str, str, str]]] = collections.defaultdict(list)
    for item in tail:
        buckets[item[3]].append(item)
    if len(buckets) <= 1:
        return candidates
    head_counts = collections.Counter(item[3] for item in head)
    # Prioritize underrepresented cross-layer channels first when filling reserved tail slots
    bucket_order = sorted(
        buckets.keys(),
        key=lambda b: (0 if head_counts.get(b, 0) == 0 else 1, next((i for i, (bn, _) in enumerate(_BFS_BUCKET_QUOTAS) if bn == b), 9)),
    )
    cursors = {k: 0 for k in buckets}
    interleaved_tail: list[tuple[tuple[int, int, int, str], str, str, str]] = []
    remaining = len(tail)
    while remaining > 0:
        progressed = False
        for bname in bucket_order:
            blist = buckets[bname]
            cur = cursors[bname]
            if cur >= len(blist):
                continue
            interleaved_tail.append(blist[cur])
            cursors[bname] = cur + 1
            remaining -= 1
            progressed = True
        if not progressed:
            break
    return head + interleaved_tail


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
        candidates: list[tuple[tuple[int, int, int, str], str, str, str]] = []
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
                # Method/function-level precision at Hop 1 across JVM, Python, and TypeScript/Vue (including Hop-0 interface partners)
                if d == 1 and target_symbol and (cur in seeds or seen[cur][0] == 0):
                    cur_fn_map = (nodes.get(cur) or {}).get("functionCalls") or {}
                    if rel.startswith("<-") and rel not in ("<-IMPLEMENTS", "<-BINDS_XML", "<-RENDERS_VIEW"):
                        syms_in = edge_symbols.get((nb, cur))
                        cur_short = cur.rsplit(":", 1)[-1].rsplit(".", 1)[-1].rsplit("/", 1)[-1]
                        if syms_in and "*" not in syms_in and syms_in != {cur_short} and target_symbol not in syms_in:
                            continue
                    elif not rel.startswith("<-") and rel not in ("IMPLEMENTS", "BINDS_XML", "MAPS_TABLE", "MAPS_STORE", "MANAGES_ENTITY"):
                        fn_used = set(cur_fn_map.get(target_symbol) or ())
                        syms_out = edge_symbols.get((cur, nb))
                        if fn_used and syms_out and "*" not in syms_out and not (fn_used & syms_out):
                            continue
                # Monotonic program-slicing on generic code imports:
                # 1) Never V-bounce (A -> common <- B) except through domain entity/contract/fe_api modules with bounded fan-in
                # 2) Never Lambda-bounce through orchestrators (A <- cli -> B)
                # 3) Do not expand transitive DEPENDS_ON -> DEPENDS_ON utility chains (typed data/repo/HTTP/store/event/cache edges still expand)
                is_cross_http_view = bool(d >= 2 and cur not in seeds and cur_via == "<-CALLS_HTTP" and rel in ("<-FE_IMPORTS", "<-DEPENDS_ON"))
                if is_cross_http_view:
                    # Filter FE view importers down to views importing the specific API wrapper function(s) that called our matched api:* endpoint
                    api_fns: set[str] = set()
                    for cand_api, _ in adj.get(cur, ()):
                        if cand_api.startswith("api:") and cand_api in seen:
                            api_fns.update(edge_symbols.get((cur, cand_api)) or ())
                    imp_syms = edge_symbols.get((nb, cur)) or set()
                    if api_fns and imp_syms and "*" not in imp_syms and not (api_fns & imp_syms):
                        continue
                if d >= 2 and cur not in seeds:
                    if cur_via.startswith((
                        "DEPENDS_ON", "FE_IMPORTS", "USES_ENUM", "USES_CONSTANTS",
                        "CACHES_KEY", "<-CACHES_KEY", "EVICTS_KEY", "<-EVICTS_KEY", "WRITES_STORAGE", "<-WRITES_STORAGE", "LOCKS_KEY", "<-LOCKS_KEY",
                        "PUBLISHES_EVENT", "<-PUBLISHES_EVENT", "HANDLES_EVENT", "<-HANDLES_EVENT",
                        "CHECKS_PERMISSION", "<-CHECKS_PERMISSION", "GUARDS_UI_PERMISSION", "<-GUARDS_UI_PERMISSION",
                        "READS_CONFIG", "<-READS_CONFIG", "ADVISES", "<-ADVISES",
                    )):
                        if cur_via in ("ADVISES", "<-ADVISES") and rel in ("ADVISES", "<-ADVISES"):
                            continue
                        if rel in ("DEPENDS_ON", "FE_IMPORTS"):
                            if not (cur_role in ("fe_api", "fe_store") and out_deg[cur] <= 10 and _common_prefix_len(seed_ref, nb) >= 4):
                                continue
                        if rel in ("<-DEPENDS_ON", "<-FE_IMPORTS"):
                            is_domain_contract = cur_role in ("entity", "vo", "fe_api", "fe_store") and in_deg[cur] <= 10
                            if not ((in_deg[cur] <= 6 or is_domain_contract) and _common_prefix_len(seed_ref, nb) >= 4):
                                continue
                    if cur_via.startswith(("<-DEPENDS_ON", "<-FE_IMPORTS")) and rel in ("DEPENDS_ON", "FE_IMPORTS"):
                        if not (out_deg[cur] <= 8 and _common_prefix_len(seed_ref, nb) >= 4):
                            continue
                    if rel in ("DEPENDS_ON", "FE_IMPORTS", "USES_CONSTANTS", "USES_CONTRACT") and in_deg[nb] > hub_cap * 2:
                        if _common_prefix_len(seed_ref, nb) < 5:
                            continue
                if d >= 2 and cur not in seeds and not cur.startswith("db:table:"):
                    if rel.startswith("<-") and in_deg[cur] > hub_cap:
                        continue
                    if not rel.startswith("<-") and out_deg[cur] > 28:
                        nb_role = (nodes.get(nb) or {}).get("role", "")
                        if nb_role == "vo" and _common_prefix_len(seed_ref, nb) < 7:
                            continue
                tier = -1 if is_cross_http_view else _EDGE_TIER.get(rel, 2)
                pref_bonus = -12 if is_cross_http_view else -_common_prefix_len(seed_ref, nb)
                learned_w = t_idx.get("learnedEdgeWeights") or {}
                if learned_w:
                    base_rel = rel[2:] if rel.startswith("<-") else rel
                    try:
                        edge_w = float(learned_w.get(base_rel, _PPR_EDGE_WEIGHT.get(base_rel, 0.4)))
                    except (TypeError, ValueError):
                        edge_w = _PPR_EDGE_WEIGHT.get(base_rel, 0.4)
                else:
                    edge_w = 0.0
                bucket_name = _bfs_channel_bucket(rel, is_cross_http_view=is_cross_http_view)
                candidates.append(((pref_bonus // 4, tier, -round(edge_w, 4), in_deg[nb], nb), nb, rel, bucket_name))

        if d >= 2:
            ordered_candidates = _interleave_bfs_candidates(candidates, hop2_cap=hop2_cap)
        else:
            candidates.sort(key=lambda x: x[0])
            ordered_candidates = candidates
        nxt: list[str] = []
        hop_added = 0
        for _, nb, rel, _ in ordered_candidates:
            # Never truncate Hop 1 direct dependencies; only cap transitive Hop >= 2 expansion
            if d >= 2 and hop2_cap and hop_added >= hop2_cap:
                break
            if nb in seen:
                continue
            if nb.startswith("api:"):
                # If reached via CALLS_HTTP from an API wrapper module imported by a seed FE view, filter out sibling endpoints not imported by that seed view
                if rel == "CALLS_HTTP":
                    fe_callers_of_nb = [c for c, cr in adj.get(nb, ()) if cr == "<-CALLS_HTTP" and c in seen and c not in seeds]
                    if fe_callers_of_nb:
                        allow_ep = False
                        for fc in fe_callers_of_nb:
                            ep_fns = edge_symbols.get((fc, nb)) or set()
                            seed_importers = [s0 for s0 in seeds if (fc, "FE_IMPORTS") in adj.get(s0, ()) or (fc, "DEPENDS_ON") in adj.get(s0, ())]
                            if not ep_fns or not seed_importers:
                                allow_ep = True
                                break
                            for s0 in seed_importers:
                                s_syms = edge_symbols.get((s0, fc)) or set()
                                if not s_syms or "*" in s_syms or (ep_fns & s_syms):
                                    allow_ep = True
                                    break
                        if not allow_ep:
                            continue
                seen[nb] = (d, rel)
                for ctrl, hrel in adj.get(nb, ()):
                    if hrel in ("HANDLED_BY", "<-CALLS_HTTP", "RETURNS_DTO", "ACCEPTS_DTO") and ctrl not in seen:
                        if d == 1 and target_symbol and hrel == "HANDLED_BY" and rel != "<-HANDLED_BY":
                            pass
                        if d == 1 and target_symbol and rel == "<-HANDLED_BY":
                            ep_hdl_syms = edge_symbols.get((nb, seeds[0])) if seeds else None
                            if ep_hdl_syms and target_symbol not in ep_hdl_syms:
                                continue
                        add_with_partners(ctrl, d, hrel, nxt)
                        hop_added += 1
            elif nb.startswith("event:"):
                seen[nb] = (d, rel)
                if deg[nb] <= 12:
                    for peer, erel in adj.get(nb, ()):
                        if erel in ("<-HANDLES_EVENT", "<-PUBLISHES_EVENT", "HANDLES_EVENT", "PUBLISHES_EVENT") and peer not in seen:
                            add_with_partners(peer, d, erel, nxt)
                            hop_added += 1
            elif nb.startswith(("cache:", "lock:")):
                seen[nb] = (d, rel)
                if deg[nb] <= 10:
                    for peer, crel in adj.get(nb, ()):
                        if crel in ("<-CACHES_KEY", "<-EVICTS_KEY", "<-WRITES_STORAGE", "<-LOCKS_KEY", "CACHES_KEY", "EVICTS_KEY", "WRITES_STORAGE", "LOCKS_KEY") and peer not in seen:
                            add_with_partners(peer, d, crel, nxt)
                            hop_added += 1
            elif nb.startswith("perm:"):
                seen[nb] = (d, rel)
                if deg[nb] <= 10:
                    for peer, prel in adj.get(nb, ()):
                        if prel in ("<-CHECKS_PERMISSION", "<-GUARDS_UI_PERMISSION", "CHECKS_PERMISSION", "GUARDS_UI_PERMISSION") and peer not in seen:
                            add_with_partners(peer, d, prel, nxt)
                            hop_added += 1
            elif nb.startswith("config:"):
                seen[nb] = (d, rel)
                if deg[nb] <= 8:
                    for peer, cfgrel in adj.get(nb, ()):
                        if cfgrel in ("<-READS_CONFIG", "READS_CONFIG") and peer not in seen:
                            add_with_partners(peer, d, cfgrel, nxt)
                            hop_added += 1
            else:
                add_with_partners(nb, d, rel, nxt)
                if not nb.startswith(("db:table:", "state:store:")):
                    hop_added += 1
        frontier = nxt
    return seen


def _ensure_ppr_index(t_idx: dict[str, Any]) -> tuple[dict[str, dict[str, float]], dict[str, float], dict[str, int]]:
    cached = t_idx.get("_pprCache")
    if cached is not None:
        return cached
    nodes = t_idx.get("nodes") or {}
    learned_w = t_idx.get("learnedEdgeWeights") or {}
    w_adj: dict[str, dict[str, float]] = collections.defaultdict(dict)
    for e in t_idx.get("rawEdges", ()):
        s, t, r = e["source"], e["target"], e["relation"]
        if s == t:
            continue
        if r in learned_w:
            try:
                w = float(learned_w[r])
            except (TypeError, ValueError):
                w = _PPR_EDGE_WEIGHT.get(r, 0.4)
        else:
            w = _PPR_EDGE_WEIGHT.get(r, 0.4)
            if r in ("DEPENDS_ON", "FE_IMPORTS"):
                t_role = (nodes.get(t) or {}).get("role", "")
                if t_role in ("entity", "vo", "fe_api", "fe_store", "fe_view"):
                    w = 0.8
        if w_adj[s].get(t, 0.0) < w:
            w_adj[s][t] = w
        if w_adj[t].get(s, 0.0) < w:
            w_adj[t][s] = w
    gdeg = t_idx.get("globalDegrees") or {}
    w_deg = {u: sum(nbs.values()) for u, nbs in w_adj.items()}
    n_deg = {
        u: max(len(nbs), int(gdeg[u][3]) if (u in gdeg and len(gdeg[u]) >= 4) else 0)
        for u, nbs in w_adj.items()
    }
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
    slice_scope_set = seed_set | {
        p_ent for s in valid_seeds
        for p_ent, p_rel in (t_idx.get("partners") or {}).get(s, ())
        if p_rel in ("IMPLEMENTS", "<-IMPLEMENTS")
    }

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

        if target_symbol and u in slice_scope_set:
            fn_map = (nodes.get(u) or {}).get("functionCalls") or {}
            fn_used = set(fn_map.get(target_symbol) or ())
            u_short = u.rsplit(":", 1)[-1].rsplit(".", 1)[-1].rsplit("/", 1)[-1]
            allowed_nbs: list[tuple[str, float]] = []
            for v, w in w_adj[u].items():
                syms_in = edge_symbols.get((v, u))
                if syms_in and "*" not in syms_in and syms_in != {u_short} and target_symbol not in syms_in:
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
    ent_pub_events: dict[str, set[str]] = collections.defaultdict(set)
    ent_sub_events: dict[str, set[str]] = collections.defaultdict(set)
    ent_read_caches: dict[str, set[str]] = collections.defaultdict(set)
    ent_evict_caches: dict[str, set[str]] = collections.defaultdict(set)
    ent_locks: dict[str, set[str]] = collections.defaultdict(set)
    ent_perms: dict[str, set[str]] = collections.defaultdict(set)
    ent_configs: dict[str, set[str]] = collections.defaultdict(set)
    ent_aop_pairs: dict[tuple[str, str], tuple[str, list[str], list[dict[str, Any]]]] = {}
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
        elif t_e.startswith("event:"):
            ek = (nodes.get(t_e) or {}).get("channelKey") or t_e.split(":", 2)[-1]
            if r_e == "PUBLISHES_EVENT":
                ent_pub_events[s_e].add(ek)
            elif r_e == "HANDLES_EVENT":
                ent_sub_events[s_e].add(ek)
        elif t_e.startswith("cache:"):
            ck = t_e[6:]
            if r_e == "CACHES_KEY":
                ent_read_caches[s_e].add(ck)
            elif r_e in ("EVICTS_KEY", "WRITES_STORAGE"):
                ent_evict_caches[s_e].add(ck)
        elif t_e.startswith("lock:") and r_e == "LOCKS_KEY":
            ent_locks[s_e].add(t_e[5:])
        elif t_e.startswith("perm:") and r_e in ("CHECKS_PERMISSION", "GUARDS_UI_PERMISSION"):
            ent_perms[s_e].add(t_e[5:])
        elif t_e.startswith("config:") and r_e == "READS_CONFIG":
            ent_configs[s_e].add(t_e[7:])
        elif r_e == "ADVISES":
            syms_a = [x for x in (e.get("symbols") or ()) if x != "*"]
            ent_aop_pairs[(s_e, t_e)] = (e.get("confidence", "INFERRED"), syms_a, list(e.get("advisedPoints") or ()))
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
        "entPubEvents": ent_pub_events,
        "entSubEvents": ent_sub_events,
        "entReadCaches": ent_read_caches,
        "entEvictCaches": ent_evict_caches,
        "entLocks": ent_locks,
        "entPerms": ent_perms,
        "entConfigs": ent_configs,
        "entAopPairs": ent_aop_pairs,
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
    lexical_partners: list[dict[str, Any]] | None = None,
    lexical_weight: float = 0.45,
) -> dict[str, Any]:
    """Fuse Smart-BFS hard contracts, Typed Local-Push PPR, optional Git evo coupling, and optional lexical bridge terms via RRF."""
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
            if ent.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:")):
                continue
            fk = _file_key(ent)
            if fk and fk not in bfs_meta:
                bfs_meta[fk] = (ent, d, rel)
                bfs_files.append(fk)

        ppr_ents = rank_typed_ppr(t_idx, seeds, target_symbol=target_symbol)
        ppr_files = []
        ppr_meta = {}
        for ent, sc in ppr_ents:
            if ent.startswith(_VIRTUAL_NODE_PREFIXES):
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

    lex_files: list[str] = []
    lex_meta: dict[str, dict[str, Any]] = {}
    for lp in (lexical_partners or ()):
        lf = str(lp.get("file") or "")
        if not lf or lf in excl_files or (allowed_files is not None and lf not in allowed_files):
            continue
        if lf not in lex_meta:
            lex_meta[lf] = lp
            lex_files.append(lf)

    if evo_files or (lex_files and lexical_weight > 0):
        fuse_lists: list[list[str]] = []
        fuse_weights: list[float] = []
        if evo_files:
            fuse_lists.append(evo_files)
            fuse_weights.append(1.0)
        fuse_lists.extend([ppr_files, bfs_files])
        fuse_weights.extend([1.0, 1.0])
        if lex_files and lexical_weight > 0:
            fuse_lists.append(lex_files)
            fuse_weights.append(float(lexical_weight))
        raw_hybrid = rrf_fuse(fuse_lists, weights=fuse_weights)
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
    ent_pub_events = ts_maps["entPubEvents"]
    ent_sub_events = ts_maps["entSubEvents"]
    ent_read_caches = ts_maps["entReadCaches"]
    ent_evict_caches = ts_maps["entEvictCaches"]
    ent_locks = ts_maps["entLocks"]
    ent_perms = ts_maps["entPerms"]
    ent_configs = ts_maps["entConfigs"]
    file_to_primary_ent = ts_maps["fileToPrimaryEnt"]

    seed_partners = set(seeds)
    for s in seeds:
        for p_ent, _ in (t_idx.get("partners") or {}).get(s, ()):
            seed_partners.add(p_ent)
    seed_written_tables: set[str] = set()
    seed_mapped_tables: set[str] = set()
    seed_written_stores: set[str] = set()
    seed_pub_events: set[str] = set()
    seed_sub_events: set[str] = set()
    seed_caches: set[str] = set()
    seed_locks: set[str] = set()
    seed_perms: set[str] = set()
    seed_configs: set[str] = set()
    for sp in seed_partners:
        if target_symbol and sp in seeds:
            mw = ((nodes.get(sp) or {}).get("methodWriteTables") or {}).get(target_symbol)
            if mw is not None:
                seed_written_tables.update(mw)
            else:
                seed_written_tables.update(ent_writes_tables.get(sp, ()))
            fn_used_sp = set(((nodes.get(sp) or {}).get("functionCalls") or {}).get(target_symbol) or ())
            if fn_used_sp:
                seed_pub_events.update(k for k in ent_pub_events.get(sp, ()) if k in fn_used_sp)
                seed_sub_events.update(k for k in ent_sub_events.get(sp, ()) if k in fn_used_sp)
                seed_caches.update(k for k in (ent_read_caches.get(sp, set()) | ent_evict_caches.get(sp, set())) if k in fn_used_sp)
                seed_locks.update(k for k in ent_locks.get(sp, ()) if k in fn_used_sp)
                seed_perms.update(k for k in ent_perms.get(sp, ()) if k in fn_used_sp)
                seed_configs.update(k for k in ent_configs.get(sp, ()) if k in fn_used_sp)
                continue
        else:
            seed_written_tables.update(ent_writes_tables.get(sp, ()))
        seed_mapped_tables.update(ent_maps_tables.get(sp, ()))
        seed_written_stores.update(ent_writes_stores.get(sp, ()))
        seed_pub_events.update(ent_pub_events.get(sp, ()))
        seed_sub_events.update(ent_sub_events.get(sp, ()))
        seed_caches.update(ent_read_caches.get(sp, ()))
        seed_caches.update(ent_evict_caches.get(sp, ()))
        seed_locks.update(ent_locks.get(sp, ()))
        seed_perms.update(ent_perms.get(sp, ()))
        seed_configs.update(ent_configs.get(sp, ()))
    seed_focus_tables = seed_written_tables | seed_mapped_tables
    if not seed_focus_tables and not target_symbol and seeds:
        if all((nodes.get(s) or {}).get("role") in ("controller", "vo") for s in seeds):
            adj_map = t_idx.get("adj") or {}
            for sp in seed_partners:
                for nb, nrel in adj_map.get(sp, ()):
                    if nrel in ("DEPENDS_ON", "USES_ENTITY", "IMPLEMENTS", "<-RETURNS_DTO", "<-ACCEPTS_DTO"):
                        nb_role = (nodes.get(nb) or {}).get("role", "")
                        if nb_role in ("service", "entity", "mapper"):
                            seed_focus_tables.update(ent_writes_tables.get(nb, ()))
                            seed_focus_tables.update(ent_maps_tables.get(nb, ()))

    aop_pairs = ts_maps.get("entAopPairs") or {}
    edge_conf_map = t_idx.get("edgeConf") or {}
    seed_with_partners = list(seeds) + [
        p_ent for sd in seeds for p_ent, _ in (t_idx.get("partners") or {}).get(sd, ())
    ]

    _HTTP_DTO_RELS = frozenset({
        "CALLS_HTTP", "<-CALLS_HTTP", "HANDLED_BY", "<-HANDLED_BY",
        "RETURNS_DTO", "<-RETURNS_DTO", "ACCEPTS_DTO", "<-ACCEPTS_DTO",
    })

    scored_items: list[tuple[float, str, bool, bool, dict[str, Any]]] = []
    boosted_score_by_file: dict[str, float] = {}
    for f, rrf_sc in hybrid_pairs:
        bm = bfs_meta.get(f)
        pm = ppr_meta.get(f)
        em = evo_meta.get(f)
        lm = lex_meta.get(f)
        is_gen = is_generated_boilerplate(f)
        strong_evo = bool(em and ((em[1] >= 3 and (em[1] / max(1, em[2])) >= 0.25) or (em[1] >= 2 and em[2] <= 5)))
        strong_lex = bool(lm and (len(lm.get("bridgeTerms") or ()) >= 2 or lm.get("isSpecial")))

        # Require genuinely strong history (>=25%) or strong multi/special bridge token if candidate has zero static support
        if bm is None and pm is None and not strong_evo and not strong_lex:
            boosted_score_by_file[f] = rrf_sc
            continue

        ent_id = (bm[0] if bm else (pm[0] if pm else file_to_primary_ent.get(f, f"file:{f}")))
        role = (nodes.get(ent_id) or {}).get("role", "")
        hop = bm[1] if bm is not None else (3 if pm is not None else 2)
        via = (
            bm[2] if bm is not None
            else ("PPR-3hop" if pm is not None else ("GIT_HISTORY" if strong_evo else "LEXICAL_BRIDGE"))
        )

        reasons: list[str] = []
        ev_dims: set[str] = set()
        shared_w_tbls = sorted((ent_writes_tables.get(ent_id, set())) & seed_focus_tables)
        shared_m_tbls = sorted((ent_maps_tables.get(ent_id, set())) & seed_focus_tables)
        shared_w_stores = sorted((ent_writes_stores.get(ent_id, set())) & seed_written_stores)
        if shared_w_tbls:
            ev_dims.add("data_channel")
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
            ev_dims.add("data_channel")
            st_lbl = ", ".join(shared_w_stores[:2])
            if _FE_BYPASS_OR_ASYNC_RE.search(ent_id) or _FE_BYPASS_OR_ASYNC_RE.search(f):
                reasons.append(f"bypass mutator of same store: {st_lbl}")
            else:
                reasons.append(f"mutates same store: {st_lbl}")

        consumed_ev = sorted(ent_sub_events.get(ent_id, set()) & seed_pub_events)
        published_ev = sorted(ent_pub_events.get(ent_id, set()) & seed_sub_events)
        shared_ck = sorted((ent_read_caches.get(ent_id, set()) | ent_evict_caches.get(ent_id, set())) & seed_caches)
        shared_lk = sorted(ent_locks.get(ent_id, set()) & seed_locks)
        shared_pm = sorted(ent_perms.get(ent_id, set()) & seed_perms)
        shared_cf = sorted(ent_configs.get(ent_id, set()) & seed_configs)
        if consumed_ev:
            ev_dims.add("event_mq")
            reasons.append(f"consumes event/MQ channel: {', '.join(consumed_ev[:2])}")
        elif published_ev:
            ev_dims.add("event_mq")
            reasons.append(f"publishes event/MQ channel: {', '.join(published_ev[:2])}")
        if shared_ck:
            ev_dims.add("cache_lock")
            reasons.append(f"shares cache key: {', '.join(shared_ck[:3])}")
        if shared_lk:
            ev_dims.add("cache_lock")
            reasons.append(f"competes on distributed lock: {', '.join(shared_lk[:2])}")
        if shared_pm:
            ev_dims.add("perm_config")
            reasons.append(f"shares permission code: {', '.join(shared_pm[:2])}")
        if shared_cf:
            ev_dims.add("perm_config")
            reasons.append(f"shares config key: {', '.join(shared_cf[:2])}")

        if bm is not None:
            if bm[2] in ("BINDS_XML", "<-BINDS_XML"):
                ev_dims.add("data_channel")
            elif bm[2] in ("DEFERS_AFTER_COMMIT", "<-DEFERS_AFTER_COMMIT"):
                ev_dims.add("event_mq")
            elif bm[2] in _HTTP_DTO_RELS:
                ev_dims.add("http_dto")
            h_txt = humanize_edge_reason(bm[1], bm[2], role=role)
            redundant_tbl_phrase = bool(
                (shared_w_tbls and h_txt in ("writes same database table", "mutates shared mapper / repository"))
                or ((consumed_ev or published_ev) and h_txt.startswith("async event / MQ"))
                or (shared_ck and h_txt == "shares cache key (read / evict)")
                or (shared_lk and h_txt == "competes on shared distributed lock")
                or (shared_pm and h_txt == "shares RBAC permission code")
                or (shared_cf and h_txt == "shares config / feature-flag key")
            )
            if h_txt not in reasons and not redundant_tbl_phrase:
                reasons.append(h_txt)
        elif pm is not None and not reasons:
            reasons.append("coupled via 2–3 hop contract / call chain")

        if strong_evo and em is not None:
            reasons.append(f"modified together in {em[1]}/{em[2]} past commits")
        if strong_lex and lm is not None:
            bterms = [str(t) for t in (lm.get("bridgeTerms") or ())][:3]
            if bterms:
                if bm is not None or pm is not None or strong_evo:
                    ev_dims.add("bridge_term")
                    reasons.append(f"shares rare bridge token: {', '.join(bterms)}")
                else:
                    reasons.append(f"shared rare token [HEURISTIC]: {', '.join(bterms)}")
        if is_gen:
            reasons.append("generated boilerplate (low priority)")

        resolved_edge_conf = ""
        for sd in seed_with_partners:
            if (ent_id, sd) in aop_pairs:
                ac, asyms, a_pts = aop_pairs[(ent_id, sd)]
                if a_pts and target_symbol:
                    pts_hit = [
                        ap for ap in a_pts
                        if ap.get("classWide") or target_symbol in (ap.get("methods") or ())
                    ]
                    if not pts_hit:
                        continue
                    resolved_edge_conf = "EXTRACTED" if any(ap.get("confidence") == "EXTRACTED" for ap in pts_hit) else "INFERRED"
                    lbl_a = ", ".join(ap["pointcut"] for ap in pts_hit[:2])
                else:
                    resolved_edge_conf = ac
                    lbl_a = ", ".join([s for s in asyms if s.startswith(("@", "execution:", "within:", "bean:"))][:2]) or ", ".join(asyms[:2])
                ev_dims.add("aop")
                tag_a = f"AOP aspect advising this file: {lbl_a}" if lbl_a else "Spring AOP aspect advising this file"
                reasons = [tag_a] + [r for r in reasons if r != "Spring AOP aspect advising this file"]
                break
            if (sd, ent_id) in aop_pairs:
                ac, asyms, _ = aop_pairs[(sd, ent_id)]
                resolved_edge_conf = ac
                ev_dims.add("aop")
                lbl_a = ", ".join([s for s in asyms if s.startswith(("@", "execution:", "within:", "bean:"))][:2]) or ", ".join(asyms[:2])
                tag_a = f"advised by this AOP aspect via {lbl_a}" if lbl_a else "advised target intercepted by this AOP aspect"
                reasons = [tag_a] + [r for r in reasons if r != "advised target intercepted by this AOP aspect"]
                break
        if not resolved_edge_conf and hop <= 1:
            for sd in seed_with_partners:
                ec_hit = edge_conf_map.get((sd, ent_id))
                if ec_hit:
                    resolved_edge_conf = ec_hit
                    break

        # Stage-2 confirmed-evidence context boost (multi-channel independent evidence corroboration)
        # + learned edge-conductance calibration from `learnedEdgeWeights`.
        ev_mult = 1.0
        if not is_gen and len(ev_dims) >= 2:
            ev_mult = 1.0 + min(0.20, 0.08 * len(ev_dims))
        learned_w = t_idx.get("learnedEdgeWeights") or {}
        cond_mult = 1.0
        if not is_gen and learned_w and bm is not None:
            base_via = bm[2][2:] if bm[2].startswith("<-") else bm[2]
            if base_via in learned_w:
                try:
                    w_l = float(learned_w[base_via])
                    w_p = float(_PPR_EDGE_WEIGHT.get(base_via, 0.7))
                    if w_p > 0.0 and w_l > 0.0:
                        cond_mult = max(0.80, min(1.25, (w_l / w_p) ** 0.35))
                except (TypeError, ValueError):
                    cond_mult = 1.0
        boosted_sc = rrf_sc * ev_mult * cond_mult
        boosted_score_by_file[f] = boosted_sc

        item: dict[str, Any] = {
            "entity": ent_id,
            "file": f,
            "role": role,
            "hop": hop,
            "via": via,
            "confidence": classify_touchpoint_confidence(via, hop, reasons, edge_conf=resolved_edge_conf),
            "rrfScore": round(boosted_sc, 5),
            "reasons": reasons,
        }
        if len(ev_dims) >= 2:
            item["evidenceChannels"] = len(ev_dims)
        if em:
            item["coChangedCommits"] = em[1]
            item["seedTotalCommits"] = em[2]
        if strong_lex and lm is not None:
            item["bridgeTerms"] = [str(t) for t in (lm.get("bridgeTerms") or ())][:4]

        strong_enough = bool(
            bm is not None
            or strong_evo
            or strong_lex
            or (pm is not None and top_ppr_score > 0 and pm[1] >= 0.08 * top_ppr_score)
        )
        scored_items.append((boosted_sc, f, is_gen, strong_enough, item))

    scored_items.sort(key=lambda x: (-x[0], x[1]))
    must_check: list[dict[str, Any]] = []
    extended: list[dict[str, Any]] = []
    for _, _, is_gen, strong_enough, item in scored_items:
        # Never let generated boilerplate (*Example.java) consume Top-10 Must-Check slots
        if not is_gen and len(must_check) < must_limit:
            must_check.append(item)
        elif len(extended) < extended_limit and strong_enough:
            extended.append(item)

    hybrid_ranked = [
        f for f, _ in sorted(boosted_score_by_file.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    if not evo_files and precomputed_static is None:
        static_ranked = list(hybrid_ranked)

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


def resolve_code_target(
    raw_target: str,
    ents: list[str],
    nodes_meta: dict[str, Any] | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Resolve `Class#method`, `file#method`, `file:line[-end]`, `Class:line`, or plain file/symbol into seeds + method slice."""
    spec = raw_target.strip()
    explicit_sym = ""
    line_range: tuple[int, int] | None = None

    if "#" in spec:
        base_part, _, explicit_sym = spec.partition("#")
        base_part = base_part.strip()
        explicit_sym = explicit_sym.strip()
    else:
        m_ln = re.match(r"^(.+):(\d+)(?:-(\d+))?$", spec)
        if m_ln and not re.match(r"^[A-Za-z]$", m_ln.group(1)):
            base_part = m_ln.group(1).strip()
            s_ln = int(m_ln.group(2))
            e_ln = int(m_ln.group(3)) if m_ln.group(3) else s_ln
            line_range = (min(s_ln, e_ln), max(s_ln, e_ln))
        else:
            base_part = spec

    # Direct HTTP route target resolution (e.g. `POST /api/orders/cancel` or `/api/orders/list`)
    m_route = re.match(r"^(?:(GET|POST|PUT|DELETE|PATCH|ANY)\s+)?(/[A-Za-z0-9_{}:./-]+)$", base_part, re.I)
    is_existing_abs_file = bool(base_part.startswith("/") and Path(base_part).is_file())
    if m_route and not is_existing_abs_file and nodes_meta:
        want_verb = (m_route.group(1) or "").upper()
        want_path = re.sub(r"/+", "/", m_route.group(2).strip()).rstrip("/") or "/"
        want_path_low = want_path.lower()
        api_hits: list[str] = []
        for nid, meta in sorted(nodes_meta.items()):
            if not nid.startswith("api:") or not isinstance(meta, dict):
                continue
            ep_verb = str(meta.get("method") or "ANY").upper()
            ep_path = re.sub(r"/+", "/", str(meta.get("path") or nid[4:].split(" ", 1)[-1]).strip()).rstrip("/") or "/"
            if want_verb and want_verb != "ANY" and ep_verb not in (want_verb, "ANY"):
                continue
            ep_low = ep_path.lower()
            if ep_low == want_path_low or ep_low.endswith(want_path_low) or want_path_low.endswith(ep_low):
                api_hits.append(nid)
        if api_hits:
            seeds_r: list[str] = []
            files_r: list[str] = []
            matched_sym_r: str | None = explicit_sym or None
            matched_span_r: tuple[int, int] | None = None
            for an in api_hits[:4]:
                if an not in seeds_r:
                    seeds_r.append(an)
                am = nodes_meta.get(an) or {}
                af = str(am.get("file") or "")
                ah = str(am.get("handler") or "")
                if af:
                    if af not in files_r:
                        files_r.append(af)
                    for cnid, cm in nodes_meta.items():
                        if cnid.startswith("be:") and (cm or {}).get("file") == af and cnid not in seeds_r:
                            seeds_r.append(cnid)
                            if ah and len(api_hits) == 1 and not matched_sym_r:
                                matched_sym_r = ah
                                for ms in (cm or {}).get("methodSpans", ()):
                                    if ms.get("name") == ah:
                                        matched_span_r = (int(ms["startLine"]), int(ms["endLine"]))
                                        break
            return {
                "seeds": seeds_r,
                "symbol": matched_sym_r,
                "span": matched_span_r,
                "files": files_r,
                "lineRange": line_range,
                "matchedEndpoints": api_hits[:4],
            }

    norm_rel = ""
    if ("/" in base_part or "\\" in base_part or base_part.endswith((".java", ".kt", ".py", ".ts", ".tsx", ".js", ".jsx", ".vue", ".go", ".xml"))):
        cand_p = Path(base_part)
        if root is not None:
            full_p = (root / cand_p) if not cand_p.is_absolute() else cand_p
            if full_p.is_file():
                try:
                    norm_rel = full_p.resolve().relative_to(root.resolve()).as_posix()
                except ValueError:
                    norm_rel = cand_p.as_posix()
        if not norm_rel:
            norm_rel = base_part.replace("\\", "/").lstrip("./")

    seeds: list[str] = []
    matched_sym: str | None = None
    if norm_rel and nodes_meta:
        strip_src = norm_rel[4:] if norm_rel.startswith("src/") else norm_rel
        seeds = [
            nid for nid, m in nodes_meta.items()
            if (m or {}).get("file") in (norm_rel, strip_src)
            or str((m or {}).get("file") or "").endswith((":" + norm_rel, ":" + strip_src))
        ]
    if not seeds:
        lookup_q = (f"{Path(norm_rel).stem}#{explicit_sym}" if (norm_rel and explicit_sym) else (Path(norm_rel).stem if norm_rel else (f"{base_part}#{explicit_sym}" if explicit_sym else base_part)))
        seeds, matched_sym = _match_code_seeds(ents, lookup_q.lower(), nodes_meta)

    matched_span: tuple[int, int] | None = None
    if seeds and nodes_meta:
        if line_range is not None:
            ls, le = line_range
            for s_nid in seeds:
                for ms in (nodes_meta.get(s_nid) or {}).get("methodSpans", ()):
                    if ms["startLine"] <= le and ms["endLine"] >= ls:
                        matched_sym = ms["name"]
                        matched_span = (int(ms["startLine"]), int(ms["endLine"]))
                        break
                if matched_sym:
                    break
        elif explicit_sym or matched_sym:
            want = (explicit_sym or matched_sym or "").lower()
            for s_nid in seeds:
                for ms in (nodes_meta.get(s_nid) or {}).get("methodSpans", ()):
                    q_low = str(ms.get("qualName") or ms["name"]).lower()
                    n_low = str(ms["name"]).lower()
                    if n_low == want or q_low == want or q_low.endswith("." + want):
                        matched_sym = ms["name"]
                        matched_span = (int(ms["startLine"]), int(ms["endLine"]))
                        break
                if matched_span:
                    break
            if not matched_sym and explicit_sym:
                matched_sym = explicit_sym

    seed_files: list[str] = []
    if norm_rel and (root is None or (root / norm_rel).is_file()):
        seed_files.append(norm_rel)
    if nodes_meta:
        for s_nid in seeds:
            sf = (nodes_meta.get(s_nid) or {}).get("file", "")
            if sf and sf not in seed_files:
                seed_files.append(sf)

    return {
        "seeds": seeds,
        "symbol": matched_sym,
        "span": matched_span,
        "files": seed_files,
        "lineRange": line_range,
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
    t_idx = build_traversal_index(cg)
    nodes_meta = cg.get("nodes", {})
    ents = sorted(set(t_idx["adj"]) | set(nodes_meta))
    resolved = resolve_code_target(term, ents, nodes_meta)
    seeds, matched_sym = resolved["seeds"], resolved["symbol"]
    seen = expand_smart_bfs(t_idx, seeds, depth=depth, target_symbol=matched_sym)
    rows = []
    edge_syms = t_idx.get("edgeSymbols") or {}
    for order_idx, (ent, (d, rel)) in sorted(enumerate(seen.items()), key=lambda x: (x[1][1][0], x[0])):
        if ent.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:")) and d > 0:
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
            if resolved.get("span"):
                row["matchedSpan"] = list(resolved["span"])
        if meta.get("role"):
            row["role"] = meta["role"]
        if meta.get("file"):
            row["file"] = meta["file"]
        rows.append(row)
    uncovered = [r["entity"] for r in rows if not r["coveredBy"] and not r["entity"].startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:"))]
    out_res: dict[str, Any] = {
        "seeds": seeds,
        "reachable": len(rows),
        "neighbors": rows[:limit],
        "uncoveredByGraph": uncovered[:limit],
        "uncoveredCount": len(uncovered),
    }
    if matched_sym:
        out_res["matchedSymbol"] = matched_sym
    if resolved.get("span"):
        out_res["matchedSpan"] = list(resolved["span"])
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


def _run_invisible_channel_writers_query(target: str, cg: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve `query --writers` against `event:*`, `cache:*`, `lock:*`, `perm:*`, or `config:*` virtual channels."""
    q = target.strip().lower()
    nodes_meta = cg.get("nodes") or {}
    edges = cg.get("edges") or []
    for pfx in (
        "event:spring:", "event:mq:", "event:celery:", "event:signal:", "event:fe_bus:", "event:",
        "cache:query:", "cache:fe_storage:", "cache:", "lock:", "perm:", "config:",
    ):
        if q.startswith(pfx):
            q = q[len(pfx):]
            break
    if not q:
        return None

    virt_nodes = [n for n in nodes_meta if n.startswith(("event:", "cache:", "lock:", "perm:", "config:"))]
    exact = [
        n for n in virt_nodes
        if ((nodes_meta.get(n) or {}).get("channelKey", "").lower() == q)
        or (n.split(":", 1)[-1].lower() == q)
        or (n.rsplit(":", 1)[-1].lower() == q)
    ]
    matched = exact or [n for n in virt_nodes if q in n.lower()]
    if not matched:
        return None

    m_set = set(matched)
    kinds = {n.split(":", 1)[0] for n in matched}
    target_kind = (
        "event" if "event" in kinds else
        "cache" if "cache" in kinds else
        "lock" if "lock" in kinds else
        "permission" if "perm" in kinds else
        "config"
    )
    producers_or_evictors: list[dict[str, Any]] = []
    consumers_or_cachers: list[dict[str, Any]] = []
    for e in edges:
        if e["target"] not in m_set:
            continue
        src = e["source"]
        smeta = nodes_meta.get(src) or {}
        row = {
            "entity": src,
            "role": smeta.get("role", "unknown"),
            "file": smeta.get("file", ""),
            "channel": f"{e['relation']} -> {e['target']}",
            "evidence": e.get("evidence", ""),
        }
        if e["relation"] in ("PUBLISHES_EVENT", "EVICTS_KEY", "WRITES_STORAGE", "LOCKS_KEY", "CHECKS_PERMISSION"):
            producers_or_evictors.append(row)
        elif e["relation"] in ("HANDLES_EVENT", "CACHES_KEY", "GUARDS_UI_PERMISSION", "READS_CONFIG"):
            consumers_or_cachers.append(row)

    return {
        "mode": "writers",
        "target": target,
        "found": True,
        "targetKind": target_kind,
        "channels": sorted(matched),
        "producersOrEvictors": producers_or_evictors,
        "consumersOrReaders": consumers_or_cachers,
        "normalWriters": producers_or_evictors,
        "bypassAndAsyncWriters": [x for x in consumers_or_cachers if x.get("role") == "job"],
    }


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
    force_store = q.startswith("state:store:") or (q.startswith("use") and len(q) > 3) or q.endswith(("atom", "store"))
    q_store = q[12:] if q.startswith("state:store:") else re.sub(r"^use(.+?)(?:store)?$", r"\1", q)
    matched_stores: set[str] = set()
    for sid in known_stores:
        sid_norm = sid.lower().replace("-", "").replace("_", "")
        if sid.lower() == q_store or sid.lower() == q or sid_norm == q_store.replace("-", "").replace("_", ""):
            matched_stores.add(sid)
    if not matched_stores:
        for sid, smeta in (cg.get("feStores") or {}).items():
            if smeta.get("hook", "").lower() == q or sid.lower().replace("-", "_") == q_store.replace("-", "_"):
                matched_stores.add(sid)
        for nid, nmeta in nodes_meta.items():
            if nid.startswith("state:store:") and (nmeta or {}).get("hook", "").lower() == q:
                matched_stores.add(nid[12:])
        if not matched_stores and force_store:
            matched_stores.update(s for s in known_stores if q_store in s.lower().replace("-", ""))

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
        ch_res = _run_invisible_channel_writers_query(target, cg)
        if ch_res is not None:
            return ch_res
        return {"mode": "writers", "target": target, "found": False, "tables": [], "stores": [],
                "hint": "No matching database table, mapped entity, frontend store, cache key, event/MQ topic, or lock found"}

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

    # Include 1:1 interface counterparts & direct 1-hop service/job callers (filtering out read-only callers via method-level write maps)
    impl_to_ifaces: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        if e["relation"] == "IMPLEMENTS":
            impl_to_ifaces[e["source"]].add(e["target"])
    base_direct_set = set(direct_writers)
    write_ports = {iface for w in base_direct_set for iface in impl_to_ifaces.get(w, ())}
    base_targets = base_direct_set | write_ports

    # Map each write service / interface -> methods confirmed to write `matched_tables` & all parsed methods
    target_write_methods: dict[str, set[str]] = collections.defaultdict(set)
    target_all_methods: dict[str, set[str]] = collections.defaultdict(set)
    for w in base_direct_set:
        wmeta = nodes_meta.get(w) or {}
        w_funcs = set(wmeta.get("functions") or ())
        w_mwt = wmeta.get("methodWriteTables") or {}
        w_hits = {mn for mn, tbls in w_mwt.items() if set(tbls) & matched_tables}
        # Bounded 4-hop intra-class helper propagation
        w_fc = wmeta.get("functionCalls") or {}
        if w_hits and w_fc:
            for _ in range(4):
                progressed_wh = False
                for cm, syms in w_fc.items():
                    if cm not in w_hits and any(s in w_hits for s in syms):
                        w_hits.add(cm)
                        progressed_wh = True
                if not progressed_wh:
                    break
        target_write_methods[w].update(w_hits)
        target_all_methods[w].update(w_funcs)
        for iface in impl_to_ifaces.get(w, ()):
            target_write_methods[iface].update(w_hits)
            target_all_methods[iface].update(w_funcs)

    writer_confidence: dict[str, str] = {w: "EXACT" for w in direct_writers}
    writer_called_methods: dict[str, list[str]] = {}
    after_commit_callers: set[str] = set()

    # Capture deferred `TransactionSynchronization.afterCommit()` callers targeting write services
    for e in edges:
        if e["relation"] == "DEFERS_AFTER_COMMIT" and e["target"] in base_targets:
            src = e["source"]
            called_ac = [m for m in (e.get("symbols") or ()) if m]
            tgt_wm = target_write_methods.get(e["target"], set())
            tgt_am = target_all_methods.get(e["target"], set())
            if called_ac and tgt_wm and tgt_am and not any(m in tgt_wm for m in called_ac) and all(m in tgt_am for m in called_ac):
                continue
            after_commit_callers.add(src)
            if src not in direct_writers:
                direct_writers[src] = f"AFTER_COMMIT -> {e['target']}"
                writer_confidence[src] = "EXACT"
                if called_ac:
                    writer_called_methods[src] = sorted(set(called_ac))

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
            tgt = e["target"]
            tgt_wm = target_write_methods.get(tgt, set())
            tgt_am = target_all_methods.get(tgt, set())
            if ev.startswith("calls:"):
                called_ms = [m for m in ev[6:].split(",") if m]
                if called_ms and tgt_wm and tgt_am:
                    matched_wm = [m for m in called_ms if m in tgt_wm]
                    if matched_wm:
                        direct_writers[src] = f"CALLS_WRITE_SERVICE -> {tgt}"
                        writer_confidence[src] = "EXACT"
                        writer_called_methods[src] = sorted(set(matched_wm))
                    elif all(m in tgt_am for m in called_ms):
                        # Every invoked method on target was parsed and confirmed NOT to write `matched_tables`
                        continue
                    elif all(_PURE_READ_CALL_RE.match(m) for m in called_ms):
                        continue
                    else:
                        direct_writers[src] = f"CALLS_WRITE_SERVICE -> {tgt}"
                        writer_confidence[src] = "HEURISTIC"
                        writer_called_methods[src] = sorted(set(called_ms))
                else:
                    if called_ms and all(_PURE_READ_CALL_RE.match(m) for m in called_ms):
                        continue
                    direct_writers[src] = f"CALLS_WRITE_SERVICE -> {tgt}"
                    writer_confidence[src] = "INFERRED"
                    if called_ms:
                        writer_called_methods[src] = sorted(set(called_ms))
            else:
                # No observed method call (class-level field/import reference only): keep conservatively only for async jobs
                if srole == "job" or _ASYNC_OR_BYPASS_SYMBOL_RE.search(src.rsplit(":", 1)[-1].rsplit(".", 1)[-1]):
                    direct_writers[src] = f"CALLS_WRITE_SERVICE -> {tgt}"
                    writer_confidence[src] = "HEURISTIC"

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
        async_wt = set(meta.get("asyncWriteTables") or ()) & matched_tables
        ac_wt = set(meta.get("afterCommitWriteTables") or ()) & matched_tables
        bypass_kind = ""
        if w in after_commit_callers or ac_wt:
            bypass_kind = "after_commit"
        elif async_wt:
            bypass_kind = "async_method"
        elif (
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
            "confidence": writer_confidence.get(w, "INFERRED"),
            "implements": sorted(impl_to_ifaces.get(w, ())),
            "coveredBy": cov,
        }
        if w in writer_called_methods:
            item["calledMethods"] = writer_called_methods[w]
        if async_wt and meta.get("asyncMethods"):
            item["asyncMethods"] = list(meta["asyncMethods"])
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
        if meta.get("role") not in ("vo", "fe_module", "fe_api", "fe_store", "fe_view", "ts_module") and not nid.startswith("be:go:"):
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

    # Trace API endpoints exposing matched Entities/DTOs and Frontend UI templates/forms binding the field
    matched_contract_nids = set(entity_seed_ids) | {x["entity"] for x in contract_hits}
    api_hits: list[dict[str, Any]] = []
    matched_api_nids: set[str] = set()
    for e in cg.get("edges", ()):
        if e["source"].startswith("api:") and e["relation"] in ("RETURNS_DTO", "ACCEPTS_DTO") and e["target"] in matched_contract_nids:
            matched_api_nids.add(e["source"])
            ameta = nodes_meta.get(e["source"]) or {}
            api_hits.append({
                "endpoint": e["source"][4:],
                "direction": "response" if e["relation"] == "RETURNS_DTO" else "request",
                "dto": e["target"],
                "controllerFile": ameta.get("file", ""),
                "handler": ameta.get("handler", ""),
            })
    ui_hits: list[dict[str, Any]] = []
    for nid, meta in sorted(nodes_meta.items()):
        ui_f = meta.get("uiFields") or ()
        if not ui_f:
            continue
        if domain_scope and nid not in domain_scope:
            file_l_u = (meta.get("file") or "").lower()
            if qual_l and qual_l not in file_l_u and qual_stem not in file_l_u:
                continue
        matched_uf = [uf for uf in ui_f if uf.lower() == prop_l or camel_to_snake(uf) == col_snake]
        if matched_uf:
            ui_hits.append({
                "entity": nid,
                "role": meta.get("role"),
                "file": meta.get("file", ""),
                "uiFields": matched_uf,
                "inDomainNeighborhood": bool(nid in domain_scope) if domain_scope else None,
            })

    return {
        "mode": "field",
        "fieldSpec": field_spec,
        "normalized": {"column": col_snake, "property": prop_camel, "qualifier": qual or None},
        "dbColumns": db_cols[:30],
        "entityFields": entity_hits[:30],
        "contractFields": contract_hits[:50],
        "apiEndpoints": api_hits[:30],
        "frontendUiBindings": ui_hits[:40],
        "converts": convert_hits[:20],
        "xmlReferences": xml_hits[:30],
        "docNodes": doc_hits[:15],
    }


def run_query(graph_dir: Path, prof: dict[str, Any], impact: str | None = None, path_pair: list[str] | None = None,
              god_nodes: bool = False, drifts: bool = False, tla_only: bool = False,
              writers: str | None = None, field: str | None = None, rule: str | None = None,
              code_graph: dict[str, Any] | None = None, depth: int = 2,
              root: Path | None = None, sib: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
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
        exact_rules = [
            {"node": r, **rrow}
            for r, i in sorted(nodes.items())
            for rrow in i.get("rules", [])
            if rq in rrow["ruleId"].lower() or rq in rrow["statement"].lower()
            or rq in rrow["oughtSource"].lower() or any(rq in a.lower() for a in rrow["isAnchors"])
        ]
        if exact_rules:
            return {"mode": "rule", "query": rule, "count": len(exact_rules), "rules": exact_rules}
        from .lexical_core import tokenize_code_and_text
        rq_toks = set(tokenize_code_and_text(rq))
        scored_rules: list[tuple[int, dict[str, Any]]] = []
        if len(rq_toks) >= 2:
            for r, i in sorted(nodes.items()):
                for rrow in i.get("rules", []):
                    blob = f"{rrow['ruleId']} {rrow['statement']} {rrow['oughtSource']} {' '.join(rrow['isAnchors'])}".lower()
                    overlap = rq_toks & set(tokenize_code_and_text(blob))
                    if len(overlap) >= max(2, (len(rq_toks) + 1) // 2):
                        scored_rules.append((len(overlap) * 10, {"node": r, **rrow}))
        scored_rules.sort(key=lambda x: (-x[0], x[1]["node"], x[1]["ruleId"]))
        matched_rules = [row for _, row in scored_rules]
        return {"mode": "rule", "query": rule, "count": len(matched_rules), "rules": matched_rules}
    if god_nodes:
        ranked = sorted(({"node": r, "title": i["title"], "status": i["status"], "inLinks": len(in_e[r]), "outLinks": len(out_e[r]),
                          "anchorCount": len(i["anchors"]), "hubScore": len(in_e[r]) * 3 + len(out_e[r])}
                         for r, i in nodes.items() if r != "README.md"), key=lambda x: (-x["hubScore"], x["node"]))
        out: dict[str, Any] = {"mode": "god-nodes", "docHubs": ranked[:15]}
        if code_graph:
            deg = collections.Counter(e["target"] for e in code_graph["edges"]) + collections.Counter(e["source"] for e in code_graph["edges"])
            out["codeHubs"] = [{"entity": n, "degree": c} for n, c in deg.most_common(40) if not n.startswith(("api:", "event:", "cache:", "lock:", "perm:", "config:"))][:15]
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

    # Optional FTS5 BM25 boost for multi-word / bilingual doc queries when graph_dir exists
    if root is not None and nodes and graph_dir.is_dir():
        try:
            gdir_rel = graph_dir.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            gdir_rel = "docs/cotouch"
        from .lexical_core import search_doc_nodes_bm25
        for doc_rel, bscore in search_doc_nodes_bm25(root, prof, sib, impact or "", graph_dir_rel=gdir_rel, limit=8):
            if doc_rel not in nodes or doc_rel == "README.md":
                continue
            bm25_bonus = max(2, min(14, int(round(bscore * 2.0))))
            if doc_rel in hits_by_node:
                old_sc, old_obj = hits_by_node[doc_rel]
                new_sc = old_sc + bm25_bonus
                old_obj["score"] = new_sc
                hits_by_node[doc_rel] = (new_sc, old_obj)
            else:
                i = nodes[doc_rel]
                focus_bonus = 0 if doc_rel.startswith(broad_prefixes) else 4
                tot_sc = bm25_bonus + focus_bonus
                hits_by_node[doc_rel] = (tot_sc, {
                    "node": doc_rel, "title": i["title"], "status": i["status"], "score": tot_sc,
                    "matchedVia": "bm25", "tlaSpecs": i["tlaSpecs"], "matchedAnchors": [],
                    "blastRadiusRadar": i["radarLines"],
                    "neighbors": sorted((out_e[doc_rel] | in_e[doc_rel]) - {"README.md"}),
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
        has_matched_fn = bool((cg_res.get("seeds") or []) and cg_res.get("matchedSymbol"))
        if ("." in (impact or "") or ("#" in (impact or "") and not has_matched_fn)) and not (impact or "").strip().startswith("/"):
            res["fieldLineage"] = run_field_query(graph_dir, prof, impact or "", code_graph)
    else:
        res["codeGraph"] = {"note": "code graph unavailable; run `scan --write-code-graph` (or query --refresh-code-graph)"}
    return res
