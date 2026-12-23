"""`verify`: structural + coverage gate over graph Markdown nodes, driven 100% by the profile."""
from __future__ import annotations

import collections
import datetime
import difflib
import fnmatch
import re
from pathlib import Path
from typing import Any, Iterable

from .common import (ERR_RE, VALID_STATUSES, WIKILINK_RE, anchor_regex, err, glob_match,
                     parse_frontmatter, read_text, strip_java_comments)
from .scan import normalize_url, scan

STAGES = ("scaffold", "authoring", "strict")
REQUIRED_FM = ("id", "kind", "title", "status", "owners", "truth_sources")
_TRANSIENT_NODE_STATUSES = {"PENDING_DEPLOY", "PROVISIONAL_RULE", "DEFERRED", "BLOCKED_EXTERNAL"}
_TTL_RULE_STATUSES = {"PROVISIONAL_RULE", "DEFERRED", "PENDING_DEPLOY", "BLOCKED_EXTERNAL"}
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_REVIEW_DATE_LABEL_RE = re.compile(
    r"(?:\b(?:review_by|reviewBy|review_date|review\s+by|review\s*[:：=]|expires\s*[:：=]?)\s*(\d{4}-\d{2}-\d{2})"
    r"|(?:复核日|复核日期|到期日)\s*[:：=]?\s*(\d{4}-\d{2}-\d{2}))",
    re.I,
)


def valid_iso_date(s: str) -> str | None:
    m = _ISO_DATE_RE.search(str(s or ""))
    if not m:
        return None
    cand = m.group(1)
    try:
        datetime.date.fromisoformat(cand)
        return cand
    except ValueError:
        return None


def _all_valid_iso_dates(text: str) -> list[str]:
    out: list[str] = []
    for m in _ISO_DATE_RE.finditer(text or ""):
        cand = m.group(1)
        try:
            datetime.date.fromisoformat(cand)
            out.append(cand)
        except ValueError:
            continue
    return out


def _labeled_review_date(text: str) -> str | None:
    for m in _REVIEW_DATE_LABEL_RE.finditer(text or ""):
        cand = m.group(1) or m.group(2)
        if cand:
            v = valid_iso_date(cand)
            if v:
                return v
    return None


def extract_review_date(
    fm: dict[str, str],
    text: str,
    ledger_txt: str = "",
    match_tokens: tuple[str, ...] = (),
    allow_bare_tail_date: bool = False,
) -> str | None:
    """Extract a validated ISO review/expiry date (`YYYY-MM-DD`) from frontmatter, explicit label, rule tail, or ledger Due column."""
    for key in ("review_by", "reviewBy", "expires", "review_date"):
        val = str(fm.get(key) or "").strip()
        v = valid_iso_date(val)
        if v:
            return v
    lbl = _labeled_review_date(text)
    if lbl:
        return lbl
    if allow_bare_tail_date:
        tail_dates = _all_valid_iso_dates(text)
        if tail_dates:
            return tail_dates[-1]
    if ledger_txt and match_tokens:
        tok_res = [
            re.compile(rf"(?<![\w/-]){re.escape(tok)}(?![\w-])")
            for tok in match_tokens
            if tok
        ]
        for ln in ledger_txt.splitlines():
            if any(rx.search(ln) for rx in tok_res):
                lbl_l = _labeled_review_date(ln)
                if lbl_l:
                    return lbl_l
                ln_dates = _all_valid_iso_dates(ln)
                if ln_dates:
                    return ln_dates[-1]  # Prefer last date (`Due`) over earlier `Opened` column
    return None


def stage_from_batch(batch: int | None) -> str:
    if batch is None or batch >= 6:
        return "strict"
    return "scaffold" if batch <= 1 else "authoring"


def expand_slugs(pattern: str, slugs: dict[str, list[str]]) -> list[str]:
    out = [pattern]
    for key, vals in slugs.items():
        tok = "{" + key + "}"
        if vals and any(tok in r for r in out):
            out = [x for r in out for x in ([r.replace(tok, v) for v in vals] if tok in r else [r])]
    return out


class _ApiIndex:
    def __init__(self, endpoints: list[dict[str, Any]]):
        self.endpoints = endpoints
        self.by_norm: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for ep in endpoints:
            self.by_norm[ep.get("normPath") or normalize_url(ep["path"], [])].append(ep)
        self.cache: dict[tuple[str, str], set[str]] = {}

    def match(self, verb: str, pattern: str, slugs: dict[str, list[str]]) -> set[str]:
        key = (verb, pattern)
        if key in self.cache:
            return self.cache[key]
        hits: set[str] = set()
        for exp in expand_slugs(pattern, slugs):
            if "*" in exp:
                rx = re.compile("^" + re.escape(exp).replace(r"\*", "[^/]+(?:/[^/]+)*") + "$")
                cands = [ep for ep in self.endpoints if rx.match(ep["path"])]
            else:
                cands = self.by_norm.get(normalize_url(exp, []), [])
            for ep in cands:
                if verb in ("ANY", "*") or ep["method"] in ("ANY", verb):
                    hits.add(f"{ep['method']} {ep['path']}")
        self.cache[key] = hits
        return hits


def _ambiguous_markers(text: str) -> list[str | None]:
    return [m.group(1) for m in re.finditer(r"\[AMBIGUOUS(?::\s*([^\]\s,;]+))?[^\]]*\]", text)]


def _radar_line(body: str, rid: str) -> str | None:
    m = re.search(rf"^\s*(?:[-*+]\s+|\|\s*|\d+\.\s+)?(?:\*\*)?\s*{re.escape(rid)}(.*)$", body, flags=re.M)
    return m.group(0) if m else None


def _did_you_mean(query: str, pool: Iterable[str], n: int = 3, cutoff: float = 0.55) -> str:
    cands = sorted({c for c in pool if c})
    if not cands or not query:
        return ""
    matches = difflib.get_close_matches(query, cands, n=n, cutoff=cutoff)
    if not matches:
        ql = query.lower()
        matches = [c for c in cands if ql in c.lower() or c.lower() in ql][:n]
    return f" (did you mean: {', '.join(matches)}?)" if matches else ""


_IDENT_TOKEN_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{2,})\b")
_EMPTY_OUGHT_VALUES = {"", "-", "—", "todo", "tbd", "none", "n/a", "na"}


def parse_rule_rows(body: str, rule_id_re: re.Pattern[str], a_re: re.Pattern[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in body.splitlines():
        st = line.strip()
        if not st.startswith("|"):
            continue
        cells = [c.strip() for c in st.strip("|").split("|")]
        if len(cells) < 4:
            continue
        rid = cells[0].strip("`* ")
        if not rule_id_re.fullmatch(rid):
            continue
        stmt = cells[1]
        ought = cells[2]
        is_cell = cells[3]
        status_cell = cells[4] if len(cells) >= 5 else ""
        status_tok = status_cell.strip("`* ").split()[0] if status_cell.strip() else "ACTIVE"
        anchors = [f"@{m.group(1)}:{m.group(2).strip()}" for m in a_re.finditer(is_cell)]
        rows.append({
            "ruleId": rid,
            "statement": stmt,
            "oughtSource": ought,
            "isAnchors": anchors,
            "status": status_tok,
            "statusRaw": status_cell,
            "extraCells": cells[5:] if len(cells) >= 6 else [],
            "rawRow": st,
        })
    return rows


def verify(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]],
    stage: str = "strict",
    allow_missing_siblings: bool = False,
    inv: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    unverified: collections.Counter[str] = collections.Counter()
    degraded = False

    for req in ("README.md", "_meta/project-profile.json"):
        if not (graph_dir / req).is_file():
            errors.append(err("MISSING_FILE", req))
    if stage == "scaffold" or not graph_dir.is_dir():
        return _finish(errors, warnings, {}, unverified, degraded, prof, stage)

    for alias, s in sib.items():
        if s["available"]:
            continue
        if s["optional"] or not prof.get("requireSiblings", True):
            warnings.append(err("SIBLING_UNAVAILABLE", alias, "optional; its anchors and coverage are UNVERIFIED"))
            degraded = True
        elif allow_missing_siblings:
            warnings.append(err("SIBLING_UNAVAILABLE", alias, "degraded run (--allow-missing-siblings); cannot advance watermark"))
            degraded = True
        else:
            errors.append(err("SIBLING_UNAVAILABLE", alias, f"{s['abs']} not found (fail-closed). Check out the repo or pass --allow-missing-siblings for a degraded, non-advanceable run"))

    inv = inv if inv is not None else scan(root, prof, sib)
    a_re = anchor_regex(prof.get("customAnchors", {}).keys())
    slugs: dict[str, list[str]] = prof.get("slugExpansions", {})
    ports = prof.get("portPathMarkers", ["/api/"])
    forbidden = set(prof.get("forbiddenApiPatterns", []))
    api = _ApiIndex(inv["endpoints"])
    pkg_infos = [r for r in inv["primaryRels"] if r.endswith("/package-info.java")]
    ledger_rel = prof.get("ledger", "ledgers/pending-and-drift-ledger.md")
    ledger_txt = read_text(graph_dir / ledger_rel) if (graph_dir / ledger_rel).is_file() else ""
    amb_id_re = re.compile(prof.get("ambiguousIdPattern", "AMB-[0-9]{3,}"))
    rule_id_re = re.compile(prof.get("ruleIdPattern", "RULE-[A-Z0-9][A-Z0-9_-]{2,}"))
    require_rules = bool(prof.get("requireStructuredRules", False))
    enforce_review_dates = bool(prof.get("enforceReviewDates", False))
    max_lines_warn = int(prof.get("maxNodeLinesWarn", 250) or 0)
    today_iso = datetime.date.today().isoformat()
    radar = prof.get("radar", [])
    radar_prefixes = tuple(prof.get("radarNodePrefixes", ["lineage/"]))
    density_warn = float(prof.get("anchorDensityWarn", 0) or 0)
    text_cache: dict[str, str] = {}

    def src_text(path: Path, java: bool = False) -> str:
        k = f"{java}:{path}"
        if k not in text_cache:
            t = read_text(path)
            text_cache[k] = strip_java_comments(t) if java else t
        return text_cache[k]

    md_files = sorted(p for p in graph_dir.rglob("*.md") if not any(seg.startswith(".") for seg in p.relative_to(graph_dir).parts))
    node_rels = {p.relative_to(graph_dir).as_posix() for p in md_files}
    planned: set[str] = set()
    if stage == "authoring" and (graph_dir / "README.md").is_file():
        for m in WIKILINK_RE.finditer(read_text(graph_dir / "README.md")):
            t = m.group(1).strip()
            planned.add(t if t.endswith(".md") else f"{t}.md")

    adj: dict[str, set[str]] = {r: set() for r in node_rels}
    seen_ids: set[str] = set()
    seen_rule_ids: dict[str, str] = {}
    rule_count = 0
    covered: dict[str, set[str]] = collections.defaultdict(set)
    api_patterns = 0
    empty_reported: set[str] = set()
    density: list[tuple[float, str, int, int]] = []
    confidence: collections.Counter[str] = collections.Counter()
    all_text: list[str] = []
    flow_docs: list[tuple[str, str]] = []

    for md in md_files:
        rel = md.relative_to(graph_dir).as_posix()
        raw = read_text(md)
        all_text.append(raw)
        if rel.startswith("flows/") and Path(rel).name.lower() not in ("readme.md", "index.md"):
            flow_docs.append((rel, raw))
        fm, body = parse_frontmatter(raw)
        for tag in ("EXTRACTED", "INFERRED", "AMBIGUOUS", "CONTRACT_DRIFT"):
            confidence[tag] += len(re.findall(rf"\[{tag}(?:[:\s][^\]]*)?\]", raw))

        if rel != "README.md":
            for req in REQUIRED_FM:
                if not fm.get(req):
                    errors.append(err("FRONTMATTER_MISSING", rel, f"missing '{req}'"))
            nid = fm.get("id", "")
            if nid:
                if nid in seen_ids:
                    errors.append(err("DUPLICATE_NODE_ID", rel, nid))
                seen_ids.add(nid)
            st = fm.get("status", "")
            if st and st not in VALID_STATUSES:
                errors.append(err("INVALID_STATUS", rel, st))
            elif st in _TRANSIENT_NODE_STATUSES and not rel.startswith("ledgers/"):
                warnings.append(err(
                    "TRANSIENT_STATUS_IN_LONG_TERM_NODE",
                    rel,
                    f"status={st} mixes ephemeral delivery state into a long-term knowledge node; track transient progress in {ledger_rel} or promote to ACTIVE",
                ))
                rel_no_ext = rel[:-3] if rel.endswith(".md") else rel
                rdate = extract_review_date(fm, raw, ledger_txt, match_tokens=(rel, rel_no_ext, fm.get("id", "")))
                ttl_sink = errors if enforce_review_dates else warnings
                if not rdate:
                    ttl_sink.append(err("REVIEW_DATE_MISSING", rel, f"status={st} requires `review_by: YYYY-MM-DD` in frontmatter or {ledger_rel}"))
                elif rdate < today_iso:
                    ttl_sink.append(err("REVIEW_OVERDUE", rel, f"status={st} review_by {rdate} is overdue (today {today_iso}); promote to ACTIVE or delete"))
            for m in re.finditer(r"-\s+([^\s#]+)", fm.get("truth_sources", "")):
                doc = m.group(1).strip("\"'")
                if doc and not (root / doc).exists():
                    errors.append(err("DEAD_TRUTH_SOURCE", rel, doc))

        if rel != "README.md" and not rel.startswith("ledgers/"):
            for amb_id in _ambiguous_markers(body):
                if not amb_id or not amb_id_re.fullmatch(amb_id):
                    errors.append(err("AMBIGUOUS_WITHOUT_ID", rel, f"use [AMBIGUOUS:<{amb_id_re.pattern}> ...] and register the ID in {ledger_rel}"))
                elif not re.search(rf"(?<![\w-]){re.escape(amb_id)}(?![\w-])", ledger_txt):
                    errors.append(err("UNTRACKED_AMBIGUOUS_RULE", rel, f"{amb_id} not registered in {ledger_rel}"))

        if rel.startswith(radar_prefixes):
            for item in radar:
                line = _radar_line(body, item["id"])
                if line is None:
                    errors.append(err("RADAR_INCOMPLETE", rel, f"missing checkpoint {item['id']} {item.get('name', '')}".rstrip()))
                elif re.search(r"\bN/?A\b", line, re.I) and not re.search(r"N/?A\s*[（(:：]\s*\S", line, re.I):
                    errors.append(err("RADAR_NA_WITHOUT_REASON", rel, f"{item['id']} marked N/A without '(reason)'"))

        if rel != "README.md" and not rel.startswith("ledgers/"):
            parsed_rules = parse_rule_rows(body, rule_id_re, a_re)
            rule_count += len(parsed_rules)
            if require_rules and rel.startswith(radar_prefixes) and not parsed_rules:
                errors.append(err("MISSING_STRUCTURED_RULES", rel, f"expected >=1 rule table row matching {rule_id_re.pattern}"))
            for rrow in parsed_rules:
                rid = rrow["ruleId"]
                if rid in seen_rule_ids:
                    errors.append(err("DUPLICATE_RULE_ID", rel, f"{rid} already defined in {seen_rule_ids[rid]}"))
                else:
                    seen_rule_ids[rid] = rel
                if rrow["oughtSource"].strip().lower() in _EMPTY_OUGHT_VALUES:
                    errors.append(err("RULE_MISSING_OUGHT_SOURCE", rel, f"{rid} requires a decision/contract/doc ID in column 3"))
                if rrow["status"] not in VALID_STATUSES:
                    errors.append(err("RULE_INVALID_STATUS", rel, f"{rid} has invalid status '{rrow['status']}'"))
                elif not rrow["isAnchors"] and rrow["status"] not in ("DEFERRED", "CANCELLED_SKIP", "BLOCKED_EXTERNAL"):
                    errors.append(err("RULE_MISSING_IS_ANCHOR", rel, f"{rid} requires >=1 @anchor in column 4 (code reality)"))
                if rrow["status"] in _TTL_RULE_STATUSES:
                    tail_blob = " ".join([rrow.get("statusRaw", "")] + list(rrow.get("extraCells") or ()))
                    r_rdate = (
                        extract_review_date({}, rrow.get("rawRow", ""))
                        or extract_review_date({}, tail_blob, ledger_txt, match_tokens=(rid,), allow_bare_tail_date=True)
                    )
                    ttl_sink = errors if enforce_review_dates else warnings
                    if not r_rdate:
                        ttl_sink.append(err("REVIEW_DATE_MISSING", f"{rel}#{rid}", f"rule status={rrow['status']} requires a YYYY-MM-DD review date in row or {ledger_rel}"))
                    elif r_rdate < today_iso:
                        ttl_sink.append(err("REVIEW_OVERDUE", f"{rel}#{rid}", f"rule status={rrow['status']} review date {r_rdate} is overdue (today {today_iso})"))

        for m in WIKILINK_RE.finditer(raw):
            t = m.group(1).strip()
            tmd = t if t.endswith(".md") else f"{t}.md"
            if tmd in node_rels:
                adj[rel].add(tmd)
                adj[tmd].add(rel)
            elif tmd not in planned:
                errors.append(err("DEAD_WIKILINK", rel, f"[[{t}]]" + _did_you_mean(tmd, node_rels)))

        n_anchor = 0
        for m in a_re.finditer(raw):
            n_anchor += 1
            kind, spec = m.group(1), m.group(2).strip()
            if kind in ("be-java", "be-port", "be-gate"):
                cls_part, _, member = spec.partition("#")
                cls_part = cls_part.strip()
                simple = re.split(r"[./]", cls_part)[-1]
                cands = inv["javaByName"].get(simple, [])
                if not cands:
                    suffix = cls_part.replace(".", "/") + "/package-info.java"
                    if any(p.endswith(suffix) for p in pkg_infos):
                        covered["be-package"].add(cls_part)
                    else:
                        errors.append(err("DEAD_JAVA_ANCHOR", rel, f"@{kind}:{spec}" + _did_you_mean(simple, inv["javaByName"].keys())))
                    continue
                if kind == "be-port":
                    cands = [c for c in cands if any(pm in c or pm.replace(".", "/") in c for pm in ports)]
                    if not cands:
                        errors.append(err("INVALID_PORT_ANCHOR", rel, f"@be-port:{spec} not under {ports}"))
                        continue
                covered[kind].add(simple)
                if member.strip() and not any(re.search(rf"\b{re.escape(member.strip())}\b", src_text(root / c, java=True)) for c in cands):
                    mem_pool = set().union(*(set(_IDENT_TOKEN_RE.findall(src_text(root / c, java=True))) for c in cands))
                    errors.append(err("DEAD_JAVA_MEMBER", rel, f"@{kind}:{spec}" + _did_you_mean(member.strip(), mem_pool)))
            elif kind in ("be-py", "be-go", "be-ts", "fe-view", "fe-file", "fe-api"):
                fpart, _, sym = spec.partition("#")
                fp = root / fpart.strip()
                if not fp.is_file():
                    errors.append(err("DEAD_CODE_FILE", rel, f"@{kind}:{spec}" + _did_you_mean(fpart.strip(), inv["primaryRels"])))
                    continue
                covered[kind].add(fpart.strip())
                if sym.strip() and not re.search(rf"\b{re.escape(sym.strip())}\b", src_text(fp)):
                    errors.append(err("DEAD_CODE_SYMBOL", rel, f"@{kind}:{spec}" + _did_you_mean(sym.strip(), _IDENT_TOKEN_RE.findall(src_text(fp)))))
            elif kind == "fe-store":
                spart, _, sym = spec.partition("#")
                spart, sym = spart.strip(), sym.strip()
                fe_stores = inv.get("feStores", {})
                if spart in fe_stores:
                    sinfo = fe_stores[spart]
                    covered["fe-store"].add(spart)
                    covered["fe-store"].add(sinfo["file"])
                    sfile = sinfo["file"]
                    if sym:
                        if ":" in sfile:
                            salias, srel = sfile.split(":", 1)
                            si_st = inv["siblings"].get(salias, {})
                            sfp = (si_st["srcRoot"] / srel) if si_st.get("available") else None
                        else:
                            sfp = root / sfile
                        if sfp and sfp.is_file() and not re.search(rf"\b{re.escape(sym)}\b", src_text(sfp)):
                            errors.append(err("DEAD_CODE_SYMBOL", rel, f"@fe-store:{spec}" + _did_you_mean(sym, _IDENT_TOKEN_RE.findall(src_text(sfp)))))
                elif (root / spart).is_file():
                    covered["fe-store"].add(spart)
                    for sid, sinfo in fe_stores.items():
                        if sinfo["file"] == spart:
                            covered["fe-store"].add(sid)
                    if sym and not re.search(rf"\b{re.escape(sym)}\b", src_text(root / spart)):
                        errors.append(err("DEAD_CODE_SYMBOL", rel, f"@fe-store:{spec}" + _did_you_mean(sym, _IDENT_TOKEN_RE.findall(src_text(root / spart)))))
                else:
                    pool = list(fe_stores.keys()) + list(inv["primaryRels"])
                    errors.append(err("DEAD_FE_STORE", rel, f"@fe-store:{spec}" + _did_you_mean(spart, pool)))
            elif kind == "fe-route":
                fe_routes = inv.get("feRoutes", {})
                if not fe_routes:
                    if "feRoutes" not in empty_reported:
                        errors.append(err("EMPTY_DENOMINATOR", "feRoutes", "graph has @fe-route anchors but scanner found 0 frontend routes"))
                        empty_reported.add("feRoutes")
                    continue
                raw_rp = spec.split("(", 1)[0].strip()
                norm_rp = re.sub(r":([A-Za-z_]\w*)", r"{\1}", raw_rp)
                norm_rp = re.sub(r"/+", "/", norm_rp).rstrip("/") or "/"
                if norm_rp.endswith("/*") and len(norm_rp) > 2:
                    pref_rp = norm_rp[:-2]
                    hits_rp = [rp for rp in fe_routes if rp == pref_rp or rp.startswith(pref_rp + "/")]
                else:
                    hits_rp = [norm_rp] if norm_rp in fe_routes else []
                if not hits_rp:
                    errors.append(err("DEAD_FE_ROUTE", rel, f"@fe-route:{spec}" + _did_you_mean(norm_rp, fe_routes.keys())))
                    continue
                nm_m = re.search(r"(?:name|entryKey)=([\w-]+)", spec)
                if nm_m:
                    exp_nm = nm_m.group(1)
                    if not any(fe_routes[rp].get("name") == exp_nm for rp in hits_rp):
                        all_nms = [ri.get("name", "") for ri in fe_routes.values() if ri.get("name")]
                        errors.append(err("DEAD_FE_ROUTE_NAME", rel, f"@fe-route:{spec}" + _did_you_mean(exp_nm, all_nms)))
                        continue
                covered["fe-route"].update(hits_rp)
            elif kind == "be-api":
                parts = spec.split(None, 1)
                if len(parts) != 2:
                    errors.append(err("MALFORMED_API_ANCHOR", rel, spec))
                    continue
                verb, pat = parts[0].upper(), parts[1].strip()
                if pat in forbidden:
                    errors.append(err("FORBIDDEN_BROAD_WILDCARD", rel, spec))
                    continue
                if not inv["endpoints"]:
                    if "endpoints" not in empty_reported:
                        errors.append(err("EMPTY_DENOMINATOR", "endpoints", "graph has @be-api anchors but the scanner found 0 endpoints"))
                        empty_reported.add("endpoints")
                    continue
                hits = api.match(verb, pat, slugs)
                if not hits:
                    ep_pool = [f"{e['method']} {e['path']}" for e in inv["endpoints"]]
                    errors.append(err("DEAD_API_ANCHOR", rel, f"@be-api:{spec}" + _did_you_mean(f"{verb} {pat}", ep_pool)))
                else:
                    api_patterns += 1
                    covered["be-api"].update(hits)
            elif kind == "be-xml":
                xpart, _, sql_id = spec.partition("#")
                for x in expand_slugs(xpart.strip(), slugs):
                    xi = inv["mapperXmls"].get(x)
                    if xi is None:
                        errors.append(err("DEAD_XML_ANCHOR", rel, f"@be-xml:{spec} ({x})" + _did_you_mean(x, inv["mapperXmls"].keys())))
                        continue
                    covered["be-xml"].add(x)
                    if sql_id.strip() and sql_id.strip() not in xi["sqlIds"]:
                        errors.append(err("DEAD_XML_SQL_ID", rel, f"@be-xml:{spec}" + _did_you_mean(sql_id.strip(), xi["sqlIds"])))
            elif kind == "be-db":
                low = spec.lower()
                tname, _, cname = low.partition(".")
                tname, cname = tname.strip(), cname.strip()
                if not inv["tables"]:
                    if "tables" not in empty_reported:
                        errors.append(err("EMPTY_DENOMINATOR", "tables", "graph has @be-db anchors but 0 tables were parsed (check profile.database)"))
                        empty_reported.add("tables")
                    continue
                if tname not in inv["tables"]:
                    errors.append(err("DEAD_DB_TABLE", rel, f"@be-db:{spec}" + _did_you_mean(tname, inv["tables"].keys())))
                    continue
                covered["be-db"].add(tname)
                cols = inv["tables"][tname]
                if cname and cname != "*" and cols and cname not in cols:
                    errors.append(err("DEAD_DB_COLUMN", rel, f"@be-db:{spec}" + _did_you_mean(cname, cols)))
            elif kind == "be-bpmn":
                if spec in inv["bpmns"]:
                    covered["be-bpmn"].add(spec)
                else:
                    errors.append(err("DEAD_BPMN_ANCHOR", rel, spec + _did_you_mean(spec, inv["bpmns"].keys())))
            elif kind == "be-docx":
                for d in expand_slugs(spec, slugs):
                    full = inv["docx"].get(d)
                    if full is None:
                        errors.append(err("DEAD_DOCX_ANCHOR", rel, f"@be-docx:{spec} ({d})" + _did_you_mean(d, inv["docx"].keys())))
                    else:
                        covered["be-docx"].update({d, full})
            elif kind == "tla-spec":
                tfile, _, sym = spec.partition("#")
                tname = Path(tfile.strip()).name
                ti = inv["tla"].get(tname)
                if ti is None:
                    errors.append(err("DEAD_TLA_SPEC", rel, spec + _did_you_mean(tname, inv["tla"].keys())))
                    continue
                covered["tla-spec"].add(tname)
                sym = sym.strip()
                if sym:
                    if sym in ti["symbols"] or re.search(rf"\b{re.escape(sym)}\b", src_text(root / ti["rel"])):
                        if sym in ti["invariants"]:
                            covered["tla-inv"].add(f"{tname}#{sym}")
                    else:
                        errors.append(err("DEAD_TLA_SYMBOL", rel, spec + _did_you_mean(sym, ti["symbols"])))
            elif kind in prof.get("customAnchors", {}):
                pat = prof["customAnchors"][kind].get("pattern", ".*")
                covered[kind].add(spec)
                if not re.fullmatch(pat, spec):
                    errors.append(err("INVALID_" + kind.upper().replace("-", "_"), rel, spec))
            else:  # web-* / adm-* families resolved inside sibling repos
                family = kind.split("-", 1)[0]
                alias = prof.get("anchorRepos", {}).get(family)
                s = sib.get(alias or "")
                si = inv["siblings"].get(alias or "", {})
                label = "ADMIN" if family == "adm" else family.upper()
                if kind.endswith("-route"):
                    ek = re.search(r"entryKey=([\w-]+)", spec)
                    path = spec.split("(", 1)[0].strip()
                    covered[kind].update({path} | ({ek.group(1)} if ek else set()))
                    if not s or not s["available"]:
                        unverified[kind] += 1
                    elif ek and si.get("routeKeys"):
                        if ek.group(1) not in si["routeKeys"]:
                            errors.append(err("DEAD_ROUTE_KEY", rel, f"@{kind}:{spec}" + _did_you_mean(ek.group(1), si["routeKeys"])))
                    elif si.get("routePaths") and path:
                        if not any(path == p or path.endswith("/" + p.lstrip("/")) for p in si["routePaths"]):
                            errors.append(err("DEAD_ROUTE_PATH", rel, f"@{kind}:{spec}" + _did_you_mean(path, si["routePaths"])))
                    else:
                        unverified[kind] += 1
                    continue
                fpart, _, sym = spec.partition("#")
                fpart, sym = fpart.strip(), sym.strip()
                covered[kind].add(fpart)
                if not s or not s["available"]:
                    unverified[kind] += 1
                    continue
                fp = si["srcRoot"] / fpart
                if not fp.is_file():
                    errors.append(err(f"DEAD_{label}_FILE", rel, f"@{kind}:{spec}" + _did_you_mean(fpart, si.get("files", ()))))
                elif sym and not sym.startswith("[") and not re.search(rf"\b{re.escape(sym)}\b", src_text(fp)):
                    errors.append(err(f"DEAD_{label}_SYMBOL", rel, f"@{kind}:{spec}" + _did_you_mean(sym, _IDENT_TOKEN_RE.findall(src_text(fp)))))
        lines = max(1, len(raw.splitlines()))
        if max_lines_warn > 0 and rel != "README.md" and not rel.startswith("ledgers/") and lines > max_lines_warn:
            warnings.append(err("NODE_SIZE_BLOAT", rel, f"{lines} lines (>{max_lines_warn}): risk of context dilution; run `cotouch prune` to split or trim"))
        if density_warn and n_anchor / lines > density_warn:
            density.append((n_anchor / lines, rel, n_anchor, lines))

    for ratio, rel, n, lines in sorted(density, reverse=True):
        warnings.append(err("ANCHOR_DENSITY", rel, f"{n} anchors / {lines} lines ({ratio:.2f}/line): catalog-style listing, consider semantic tables"))

    if stage == "strict":
        visited: set[str] = set()
        queue = collections.deque(["README.md"])
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            queue.extend(adj.get(cur, set()) - visited)
        for orphan in sorted(node_rels - visited):
            errors.append(err("ORPHAN_NODE", orphan, "unreachable from README.md"))
        joined = "\n".join(all_text)
        for rule in prof.get("coverage", []):
            errors.extend(_coverage(rule, inv, root, covered, joined, unverified))
        from .guards import verify_coupled_triplets, verify_e2e_harnesses
        trip_errs, trip_warns = verify_coupled_triplets(inv, prof, root)
        errors.extend(trip_errs)
        warnings.extend(trip_warns)
        e2e_errs, e2e_warns = verify_e2e_harnesses(flow_docs, prof)
        errors.extend(e2e_errs)
        warnings.extend(e2e_warns)

    errors, sup_warn = _apply_suppressions(errors, prof.get("suppressions", []))
    warnings.extend(sup_warn)
    stats = {
        "markdownNodes": len(md_files),
        "coveredJavaClasses": len(covered["be-java"]),
        "coveredGates": len(covered["be-gate"]),
        "coveredTables": len(covered["be-db"]),
        "coveredXmls": len(covered["be-xml"]),
        "coveredEndpoints": len(covered["be-api"]),
        "apiPatternCount": api_patterns,
        "coveredBpmns": len(covered["be-bpmn"]),
        "coveredTlaSpecs": len(covered["tla-spec"]),
        "coveredTlaInvariants": len(covered["tla-inv"]),
        "coveredFeRoutes": len(covered["fe-route"]),
        "coveredFeStores": len({k for k in covered["fe-store"] if k in (inv.get("feStores") or {})}),
        "coveredWebFiles": sum(len(covered[k]) for k in covered if (k.startswith("web-") and k != "web-route") or k in ("fe-view", "fe-file", "fe-api")),
        "coveredAdminFiles": sum(len(covered[k]) for k in ("adm-vue", "adm-api")),
        "structuredRules": rule_count,
        "confidenceMarkers": {k: v for k, v in confidence.items() if v},
        "denominators": {
            "endpoints": len(inv["endpoints"]),
            "tables": len(inv["tables"]),
            "mapperXmls": len(inv["mapperXmls"]),
            "tlaSpecs": len(inv["tla"]),
            "feRoutes": len(inv.get("feRoutes", {})),
            "feStores": len(inv.get("feStores", {})),
        },
        "scanWarnings": len(inv["warnings"]),
    }
    return _finish(errors, warnings, stats, unverified, degraded, prof, stage)


def _coverage(rule: dict[str, Any], inv: dict[str, Any], root: Path,
              covered: dict[str, set[str]], all_text: str, unverified: collections.Counter[str]) -> list[str]:
    rid = rule.get("id", "rule")
    code = rule.get("code") or "UNCOVERED_" + rid.upper().replace("-", "_")
    typ = rule.get("type", "files")
    repo = rule.get("repo", "primary")
    inc, exc = rule.get("include", ["**"]), rule.get("exclude", [])
    out: list[str] = []
    if repo != "primary":
        si = inv["siblings"].get(repo)
        if not si or not si["available"]:
            unverified[f"coverage:{rid}"] += 1
            return out
    if typ == "tla":
        for name, ti in sorted(inv["tla"].items()):
            if name not in covered["tla-spec"]:
                out.append(err("UNCOVERED_TLA_SPEC", name))
            if rule.get("requireAllInvariants", True):
                for i in sorted(ti["invariants"]):
                    if f"{name}#{i}" not in covered["tla-inv"]:
                        out.append(err("UNCOVERED_TLA_INVARIANT", f"{name}#{i}"))
        return out

    keys: set[str]
    if typ == "files":
        base_rels = inv["primaryRels"] if repo == "primary" else sorted(inv["siblings"][repo]["files"])
        mode, kb = rule.get("key", "stem"), rule.get("keyBase", "")
        keys = set()
        for r in base_rels:
            if glob_match(r, inc) and not glob_match(r, exc):
                name = r.rsplit("/", 1)[-1]
                keys.add({"stem": name.rsplit(".", 1)[0], "name": name, "bpmn": name.split(".bpmn")[0],
                          "relpath": r[len(kb):] if kb and r.startswith(kb) else r}[mode])
    elif typ == "list":
        keys = set(rule.get("values", []))
    elif typ == "regex":
        fp = (root if repo == "primary" else inv["siblings"][repo]["srcRoot"]) / rule["file"]
        if not fp.is_file():
            return [err("COVERAGE_SOURCE_MISSING", rid, str(rule["file"]))]
        text = read_text(fp)
        if rule.get("blockPattern"):
            m = re.search(rule["blockPattern"], text)
            text = m.group(1) if m else ""
        keys = set(re.findall(rule["pattern"], text))
    elif typ == "dirs":
        d = (root if repo == "primary" else inv["siblings"][repo]["srcRoot"]) / rule["path"]
        keys = {p.name for p in d.iterdir() if p.is_dir()} if d.is_dir() else set()
    elif typ == "endpoints":
        keys = {f"{ep['method']} {ep['path']}" for ep in inv["endpoints"] if glob_match(ep["file"], inc) and not glob_match(ep["file"], exc)}
    elif typ == "endpointControllers":
        keys = {n for n, f in inv["controllers"].items() if glob_match(f, inc) and not glob_match(f, exc)}
    elif typ == "mapperXmls":
        keys = {k for k, x in inv["mapperXmls"].items() if glob_match(x["file"], inc) and not glob_match(x["file"], exc)}
    elif typ == "dbDocTables":
        keys = set(inv["docTables"])
    elif typ == "dbViews":
        keys = set(inv["views"])
    elif typ == "feRoutes":
        keys = {rp for rp, ri in (inv.get("feRoutes") or {}).items() if glob_match(ri["file"], inc) and not glob_match(ri["file"], exc)}
    elif typ == "feStores":
        keys = {sid for sid, si in (inv.get("feStores") or {}).items() if glob_match(si["file"], inc) and not glob_match(si["file"], exc)}
    else:
        return [err("UNKNOWN_COVERAGE_TYPE", rid, typ)]
    keys -= set(rule.get("ignore", []))

    if rule.get("coverage") == "text":
        pats = rule.get("patterns", ["`{key}`"])
        is_cov = lambda k: any(p.replace("{key}", k) in all_text for p in pats)  # noqa: E731
    else:
        anchors = rule.get("anchors") or {
            "endpoints": ["be-api"], "dbDocTables": ["be-db"], "dbViews": ["be-db"],
            "mapperXmls": ["be-xml"], "endpointControllers": ["be-java"],
            "feRoutes": ["fe-route"], "feStores": ["fe-store"],
        }.get(typ, ["be-java"])
        pool: set[str] = set().union(*(covered[a] for a in anchors)) if anchors else set()
        is_cov = lambda k: k in pool  # noqa: E731
    groups = rule.get("groups")
    if groups:
        for gname, prefix in groups.items():
            gkeys = {k for k in keys if k.startswith(prefix)}
            if gkeys and not any(is_cov(k) for k in gkeys):
                out.append(err(code, gname))
        return out
    return [err(code, k) for k in sorted(keys) if not is_cov(k)]


def _apply_suppressions(errors: list[str], sups: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    today = datetime.date.today().isoformat()
    active: list[dict[str, Any]] = []
    extra: list[str] = []
    warns: list[str] = []
    for s in sups:
        tgt = f"{s.get('code', '?')}:{s.get('target', '?')}"
        if not all(s.get(k) for k in ("code", "target", "reason", "owner", "expires")):
            extra.append(err("INVALID_SUPPRESSION", tgt, "code/target/reason/owner/expires are all required"))
        else:
            exp_v = valid_iso_date(str(s["expires"]))
            if not exp_v:
                extra.append(err("INVALID_SUPPRESSION", tgt, f"invalid expires date '{s['expires']}' (expected valid YYYY-MM-DD)"))
            elif exp_v < today:
                extra.append(err("SUPPRESSION_EXPIRED", tgt, f"expired {exp_v} ({s['reason']})"))
            else:
                active.append({**s, "_used": 0})
    kept: list[str] = []
    for e in errors:
        m = ERR_RE.match(e)
        hit = None
        if m:
            hit = next((s for s in active if s["code"] == m.group(1) and fnmatch.fnmatchcase(m.group(2), s["target"])), None)
        if hit:
            hit["_used"] += 1
        else:
            kept.append(e)
    for s in active:
        if not s["_used"]:
            warns.append(err("UNUSED_SUPPRESSION", f"{s['code']}:{s['target']}", "remove it"))
    return kept + extra, warns


def _finish(errors: list[str], warnings: list[str], stats: dict[str, Any], unverified: collections.Counter[str],
            degraded: bool, prof: dict[str, Any], stage: str) -> dict[str, Any]:
    stats = dict(stats)
    stats["errorCount"] = len(errors)
    stats["warningCount"] = len(warnings)
    stats["unverified"] = dict(unverified)
    return {"ok": not errors, "stage": stage, "degraded": degraded, "errors": errors, "warnings": warnings, "stats": stats}
