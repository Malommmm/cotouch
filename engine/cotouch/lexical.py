"""Lexical facade (`run_locate` + full re-export of `lexical_core`)."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from .brief import build_brief
from .common import is_git_repo, read_text, walk_source
from .store import fts5_available, open_store, sqlite_db_path
from .lexical_core import (
    LEX_FORMAT_VERSION,
    _CODE_EXTS,
    _SQL_EXTS,
    _CONFIG_EXTS,
    _DOC_EXTS,
    _SKIP_CONFIG_BASENAMES,
    _SKIP_LEX_DIR_SEGS,
    _COMPOUND_TOK_RE,
    _IDENT_RE,
    _CAMEL_SPLIT_RE,
    _CJK_RUN_RE,
    _QUOTED_LIT_RE,
    _UPPER_CONST_RE,
    _MD_HEADING_RE,
    _FTS_STOPWORDS,
    _BRIDGE_STOPWORDS,
    _GENERIC_ROUTE_SEGS,
    _STDLIB_AND_PKG_PREFIXES,
    _NOISE_MEMBER_SUFFIXES,
    _IMPORT_PKG_LINE_RE,
    _GO_IMPORT_BLOCK_RE,
    _strip_import_package_lines,
    _is_bridge_noise_term,
    _is_valid_compound,
    tokenize_code_and_text,
    _extract_special_bridge_set,
    _format_fts_or_query,
    _split_markdown_chunks,
    _lex_fast_stamp,
    _collect_lex_source_entries,
    _collect_recent_commits_for_lex,
    ensure_lexical_index,
    _search_lex_conn,
    _resolve_disk_path,
    extract_bridge_terms,
    retrieve_bridge_candidates,
    search_why_docs_and_commits,
    search_doc_nodes_bm25,
    recover_low_fe_candidates,
    run_search,
    _strip_regex_escapes_for_query,
    try_enrich_query_from_store,
)

def run_locate(
    root: Path,
    prof: dict[str, Any],
    graph_dir: Path,
    sib: dict[str, dict[str, Any]] | None,
    query: str,
    cg: dict[str, Any] | None = None,
    *,
    limit: int = 8,
) -> dict[str, Any]:
    """Natural-language / business-intent locator: FTS5 BM25 seed discovery -> deterministic graph neighborhood."""
    q_clean = (query or "").strip()
    idx_stat = ensure_lexical_index(root, prof, sib or {})
    mode = str(idx_stat.get("mode", "fallback"))
    lim = max(1, min(30, int(limit)))

    if not q_clean:
        return {
            "ok": True,
            "schemaVersion": 1,
            "found": False,
            "query": "",
            "ftsBackend": mode,
            "seedMatches": [],
            "routeMatches": [],
            "tableMatches": [],
            "graphImpact": {},
            "recommendedCommand": "",
            "markdown": "_Empty query; pass a business concept, error code, route fragment, or natural-language description._",
        }

    q_toks = tokenize_code_and_text(q_clean)
    code_hits: list[dict[str, Any]] = []
    doc_hits: list[dict[str, Any]] = []
    if idx_stat.get("ready") and q_toks:
        conn = open_store(root, create=False)
        if conn is not None:
            try:
                code_hits = _search_lex_conn(conn, q_toks, kinds=["code", "sql", "config"], limit=lim)
                doc_hits = _search_lex_conn(conn, q_toks, kinds=["doc", "commit"], limit=4)
            finally:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    # Also match HTTP endpoints & DB tables directly in the code graph if available
    route_matches: list[dict[str, Any]] = []
    table_matches: list[str] = []
    if cg:
        q_tok_set = {t for t in q_toks if len(t) >= 2}
        nodes_meta = cg.get("nodes") or {}
        for nid, meta in sorted(nodes_meta.items()):
            if nid.startswith("api:"):
                ep_text = f"{nid[4:]} {meta.get('handler', '')} {meta.get('file', '')}".lower()
                ep_toks = set(tokenize_code_and_text(ep_text))
                overlap = q_tok_set & ep_toks
                if overlap:
                    route_matches.append({
                        "endpoint": nid[4:],
                        "file": meta.get("file", ""),
                        "handler": meta.get("handler", ""),
                        "matchedTerms": sorted(overlap)[:6],
                    })
        route_matches.sort(key=lambda r: (-len(r["matchedTerms"]), r["endpoint"]))
        route_matches = route_matches[:6]
        for tbl in sorted((cg.get("tables") or {}).keys()):
            tbl_toks = set(tokenize_code_and_text(tbl))
            if q_tok_set & tbl_toks:
                table_matches.append(tbl)
        table_matches = table_matches[:6]

    # Pick top 1-3 code seeds and run deterministic brief graph analysis around them
    top_code_seeds: list[str] = []
    for h in code_hits:
        if h["kind"] == "code" and h["file"] not in top_code_seeds:
            top_code_seeds.append(h["file"])
            if len(top_code_seeds) >= 3:
                break
    if not top_code_seeds and route_matches:
        for rm in route_matches:
            if rm["file"] and rm["file"] not in top_code_seeds:
                top_code_seeds.append(rm["file"])
                if len(top_code_seeds) >= 2:
                    break

    graph_impact: dict[str, Any] = {}
    if top_code_seeds and cg is not None:
        br = build_brief(
            root, prof, graph_dir, sib or {},
            targets=top_code_seeds, cg=cg, include_lexical_bridges=False,
        )
        graph_impact = {
            "seedTargets": top_code_seeds,
            "tier": br.get("tier", "T1"),
            "decision": br.get("decision") or {"verdict": "ALLOW", "reasons": []},
            "mustCheckTouchpoints": (br.get("mustCheckTouchpoints") or [])[:8],
            "upstreamEntrypoints": (br.get("upstreamEntrypoints") or [])[:6],
            "tableWriteChannels": (br.get("tableWriteChannels") or [])[:4],
            "storeWriteChannels": (br.get("storeWriteChannels") or [])[:4],
            "invisibleChannels": br.get("invisibleChannels") or {},
        }

    seed_matches = code_hits[:lim] + [h for h in doc_hits if h["file"] not in {x["file"] for x in code_hits}][:3]
    found = bool(seed_matches or route_matches or table_matches)
    rec_cmd = f"cotouch brief {top_code_seeds[0]}" if top_code_seeds else ""

    md: list[str] = [
        f"## CoTouch Locate: `{q_clean}` (`{len(code_hits)}` code/config/sql hits · backend=`{mode}`)",
        "",
    ]
    if not found:
        md.append("_No matching code, routes, tables, or docs found. Try broader keywords or run `cotouch route-map`._")
    else:
        if code_hits:
            md.append("### Top Candidate Files (BM25)")
            for i, h in enumerate(code_hits[:lim], 1):
                mt_s = f" — `{', '.join(h['matchedTerms'][:5])}`" if h["matchedTerms"] else ""
                md.append(f"{i}. **[{h['kind']}] `{h['file']}`** (score={h['score']:.2f}){mt_s}")
        if route_matches:
            md.append("")
            md.append("### Matched HTTP Routes")
            for rm in route_matches[:5]:
                md.append(f"- **`{rm['endpoint']}`** (`{rm['file']}`)")
        if table_matches:
            md.append("")
            md.append("### Matched Database Tables")
            md.append("- " + ", ".join(f"`{t}`" for t in table_matches))
        if graph_impact:
            dec = graph_impact.get("decision") or {}
            md.append("")
            md.append(f"### Deterministic Graph Impact Around Top Seed(s) (`{dec.get('verdict', 'ALLOW')}`)")
            for tp in (graph_impact.get("mustCheckTouchpoints") or [])[:6]:
                rsn = "; ".join((tp.get("reasons") or ())[:2])
                md.append(f"- **`{tp['file']}`** (`{tp.get('role', '')}`, hop={tp.get('hop', '?')})" + (f" — {rsn}" if rsn else ""))
            byp = [
                f"`{bw['file']}` ({tw['tables'][0]})"
                for tw in (graph_impact.get("tableWriteChannels") or ())
                if tw.get("tables")
                for bw in (tw.get("bypassAndAsyncWriters") or ())[:3]
            ]
            if byp:
                md.append(f"- **Bypass/Async Writers**: " + ", ".join(byp[:5]))
        if doc_hits:
            md.append("")
            md.append("### Related Docs / ADRs / Commits")
            for dh in doc_hits[:3]:
                md.append(f"- **[{dh['kind']}] `{dh['file']}`**: {dh['title'][:120]}")
        if rec_cmd:
            md.append("")
            md.append(f"**Next Step**: Run `{rec_cmd}` for the full pre-edit brief.")

    return {
        "ok": True,
        "schemaVersion": 1,
        "found": found,
        "query": q_clean,
        "ftsBackend": mode,
        "seedMatches": seed_matches,
        "routeMatches": route_matches,
        "tableMatches": table_matches,
        "graphImpact": graph_impact,
        "recommendedCommand": rec_cmd,
        "markdown": "\n".join(md),
    }

__all__ = [
    "LEX_FORMAT_VERSION",
    "_CODE_EXTS",
    "_SQL_EXTS",
    "_CONFIG_EXTS",
    "_DOC_EXTS",
    "_SKIP_CONFIG_BASENAMES",
    "_SKIP_LEX_DIR_SEGS",
    "_COMPOUND_TOK_RE",
    "_IDENT_RE",
    "_CAMEL_SPLIT_RE",
    "_CJK_RUN_RE",
    "_QUOTED_LIT_RE",
    "_UPPER_CONST_RE",
    "_MD_HEADING_RE",
    "_FTS_STOPWORDS",
    "_BRIDGE_STOPWORDS",
    "_GENERIC_ROUTE_SEGS",
    "_STDLIB_AND_PKG_PREFIXES",
    "_NOISE_MEMBER_SUFFIXES",
    "_IMPORT_PKG_LINE_RE",
    "_GO_IMPORT_BLOCK_RE",
    "_strip_import_package_lines",
    "_is_bridge_noise_term",
    "_is_valid_compound",
    "tokenize_code_and_text",
    "_extract_special_bridge_set",
    "_format_fts_or_query",
    "_split_markdown_chunks",
    "_lex_fast_stamp",
    "_collect_lex_source_entries",
    "_collect_recent_commits_for_lex",
    "ensure_lexical_index",
    "_search_lex_conn",
    "_resolve_disk_path",
    "extract_bridge_terms",
    "retrieve_bridge_candidates",
    "search_why_docs_and_commits",
    "search_doc_nodes_bm25",
    "recover_low_fe_candidates",
    "run_search",
    "_strip_regex_escapes_for_query",
    "try_enrich_query_from_store",
    "run_locate",
]
