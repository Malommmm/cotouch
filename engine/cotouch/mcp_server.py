"""Opt-in 8-tool MCP stdio server (pure Python stdlib, JSON-RPC 2.0 over stdio).

Default `cotouch` Skill mode pays 0 resident MCP tokens. Users or MCP registries that want
native MCP discovery can mount `cotouch mcp` (exposes 8 focused tools: brief, route_map,
shape_check, api_impact, trace, writers, check_diff, verify).
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, BinaryIO

from . import __version__
from .audit import build_route_map, run_api_impact, run_shape_check, run_trace
from .brief import build_brief
from .check_diff import run_check_diff
from .query import run_writers_query
from .scan import scan
from .verify import verify

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "cotouch_brief",
        "description": "One-shot anti-omission briefing before editing (supports file, Class, Class#method, or file:line method-level slicing): coupled touchpoints, normal & bypass table/store writers, async Event/MQ & Cache/Lock channels, rules, and radar.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Repository root path (defaults to server --root or '.')"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling frontend/backend repository paths for separated multi-repo projects"},
                "targets": {"type": "array", "items": {"type": "string"}, "description": "Symbols, Class#method, file:line, files, tables, or stores to brief on"},
                "diff": {"type": "boolean", "description": "Auto-detect targets from git working tree diff"},
                "openapi": {"type": "array", "items": {"type": "string"}, "description": "Optional OpenAPI/Swagger JSON snapshot file path(s)"},
                "actuator": {"type": "array", "items": {"type": "string"}, "description": "Optional Spring Boot Actuator /actuator/mappings JSON snapshot path(s)"},
            },
        },
    },
    {
        "name": "cotouch_route_map",
        "description": "Full-stack Frontend UI -> API Client -> Gateway/Proxy Rewrite -> Backend Handler -> DB Tables & @Scheduled/MQ Bypass map, plus orphan frontend HTTP calls (404 candidates) across single or separated repos.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Repository root path"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling repo paths"},
                "filter": {"type": "string", "description": "Optional substring filter (path, controller, table, or UI file)"},
                "matchedOnly": {"type": "boolean", "description": "Only return routes that have matched frontend callers"},
                "openapi": {"type": "array", "items": {"type": "string"}, "description": "Optional OpenAPI JSON snapshot path(s)"},
                "actuator": {"type": "array", "items": {"type": "string"}, "description": "Optional Spring Actuator mappings JSON snapshot path(s)"},
            },
        },
    },
    {
        "name": "cotouch_shape_check",
        "description": "Day-1 whole-repo static audit of backend DTO/OpenAPI response shapes vs frontend TypeScript interfaces & Vue/React template field reads (0 git diff required). Flags FIELD_MISMATCH, 404 orphan calls, and missing backend permissions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Repository root path"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling repo paths"},
                "filter": {"type": "string", "description": "Optional substring filter"},
                "openapi": {"type": "array", "items": {"type": "string"}, "description": "Optional OpenAPI JSON snapshot path(s)"},
                "actuator": {"type": "array", "items": {"type": "string"}, "description": "Optional Spring Actuator mappings JSON snapshot path(s)"},
            },
        },
    },
    {
        "name": "cotouch_api_impact",
        "description": "Pre-change API impact dossier for an endpoint path (e.g. 'POST /order/cancelUserOrder') or Controller: lists downstream frontend UI consumers, query keys, permissions, gateway rewrites, DB tables, bypass writers, existing shape mismatches, and risk level.",
        "inputSchema": {
            "type": "object",
            "required": ["target"],
            "properties": {
                "root": {"type": "string", "description": "Repository root path"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling repo paths"},
                "target": {"type": "string", "description": "Endpoint path (e.g. 'POST /order/cancelUserOrder' or '/system/user/get') or Controller name"},
                "openapi": {"type": "array", "items": {"type": "string"}, "description": "Optional OpenAPI JSON snapshot path(s)"},
                "actuator": {"type": "array", "items": {"type": "string"}, "description": "Optional Spring Actuator mappings JSON snapshot path(s)"},
            },
        },
    },
    {
        "name": "cotouch_trace",
        "description": "Find shortest cross-stack path(s) between any two files, symbols, API endpoints, frontend views, stores, gRPC services, or database tables (e.g. trace from orderDetail.vue to oms_order or OrderTimeOutCancelTask).",
        "inputSchema": {
            "type": "object",
            "required": ["source", "target"],
            "properties": {
                "root": {"type": "string", "description": "Repository root path"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling repo paths"},
                "source": {"type": "string", "description": "Start file, symbol, API route, store, or table"},
                "target": {"type": "string", "description": "Destination file, symbol, API route, store, table, or bypass job"},
                "maxDepth": {"type": "integer", "description": "Maximum hop depth (default 8)"},
            },
        },
    },
    {
        "name": "cotouch_writers",
        "description": "List every normal, scheduled-job, raw-SQL, MQ/Event, Cache-evictor, or guard/interceptor bypass writer touching a DB table, frontend store, cache key, event/MQ topic, or distributed lock.",
        "inputSchema": {
            "type": "object",
            "required": ["target"],
            "properties": {
                "root": {"type": "string", "description": "Repository root path"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling repo paths"},
                "target": {"type": "string", "description": "Table name, entity class, frontend store ID/hook, cache key, event/MQ topic, or lock key"},
            },
        },
    },
    {
        "name": "cotouch_check_diff",
        "description": "Post-edit cross-layer omission detector on git diff across primary & sibling repos: catches DTO-to-Vue field drift, broken HTTP routes, RBAC permission drift, unbound MyBatis Mapper->XML methods, unsynced SQL/Entity/<resultMap> columns, and untouched same-table/store bypass writers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Repository root path (defaults to server --root or '.')"},
                "peers": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling frontend/backend repository paths for separated multi-repo projects"},
                "base": {"type": "string", "description": "Optional git base ref (e.g. origin/main or HEAD~1)"},
                "staged": {"type": "boolean", "description": "Inspect staged index diff only"},
            },
        },
    },
    {
        "name": "cotouch_verify",
        "description": "Run strict 100% denominator coverage, dead-anchor, and optional watermark alignment verification for repositories with docs/cotouch/.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "description": "Repository root path"},
                "checkWatermark": {"type": "boolean", "description": "Also verify graph-state.json watermark alignment"},
            },
        },
    },
]


def handle_mcp_request(req: dict[str, Any], default_root: str = ".", default_graph_dir: str = "docs/cotouch") -> dict[str, Any] | None:
    from .cli import _ctx, _get_code_graph, _verify_out
    from .watermark import status

    msg_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if msg_id is None:
        return None  # JSON-RPC notification

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err_rpc(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        req_proto = params.get("protocolVersion") or MCP_PROTOCOL_VERSION
        return ok({
            "protocolVersion": req_proto if isinstance(req_proto, str) else MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "cotouch", "version": __version__},
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": MCP_TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        targs = params.get("arguments") or {}
        ns = argparse.Namespace(
            root=targs.get("root") or default_root,
            graph_dir=default_graph_dir,
            repo=[],
            peer=list(targs.get("peers") or []),
            openapi=list(targs.get("openapi") or []),
            actuator=list(targs.get("actuator") or []),
        )
        try:
            if name in ("cotouch_brief", "deep_graph_brief"):
                r_p, g_p, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(r_p, g_p, prof, sib)
                res = build_brief(r_p, prof, g_p, sib, targets=list(targs.get("targets") or []), cg=cg, use_diff=bool(targs.get("diff", False)))
                return ok({"content": [{"type": "text", "text": res["markdown"]}], "isError": False})
            if name == "cotouch_route_map":
                r_p, _, prof, sib = _ctx(ns, required=False)
                inv = scan(r_p, prof, sib)
                res = build_route_map(inv, filter_query=str(targs.get("filter") or ""), include_unused=not bool(targs.get("matchedOnly", False)))
                return ok({"content": [{"type": "text", "text": res["markdown"]}], "isError": False})
            if name == "cotouch_shape_check":
                r_p, _, prof, sib = _ctx(ns, required=False)
                inv = scan(r_p, prof, sib)
                res = run_shape_check(inv, filter_query=str(targs.get("filter") or ""))
                return ok({"content": [{"type": "text", "text": res["markdown"]}], "isError": False})
            if name == "cotouch_api_impact":
                tgt = str(targs.get("target") or "").strip()
                if not tgt:
                    return ok({"content": [{"type": "text", "text": "Missing required argument: target"}], "isError": True})
                r_p, _, prof, sib = _ctx(ns, required=False)
                inv = scan(r_p, prof, sib)
                res = run_api_impact(inv, target=tgt)
                return ok({"content": [{"type": "text", "text": res["markdown"]}], "isError": False})
            if name == "cotouch_trace":
                src = str(targs.get("source") or "").strip()
                tgt = str(targs.get("target") or "").strip()
                if not src or not tgt:
                    return ok({"content": [{"type": "text", "text": "Missing required arguments: source and target"}], "isError": True})
                r_p, _, prof, sib = _ctx(ns, required=False)
                inv = scan(r_p, prof, sib)
                res = run_trace(inv, source=src, target=tgt, root=r_p, max_depth=int(targs.get("maxDepth") or 8))
                return ok({"content": [{"type": "text", "text": res["markdown"]}], "isError": False})
            if name in ("cotouch_writers", "deep_graph_writers"):
                tgt = str(targs.get("target") or "").strip()
                if not tgt:
                    return ok({"content": [{"type": "text", "text": "Missing required argument: target"}], "isError": True})
                r_p, g_p, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(r_p, g_p, prof, sib)
                wres = run_writers_query(g_p, prof, tgt, cg)
                return ok({"content": [{"type": "text", "text": json.dumps(wres, ensure_ascii=False, indent=2)}], "isError": False})
            if name in ("cotouch_check_diff", "deep_graph_check_diff"):
                r_p, g_p, prof, sib = _ctx(ns, required=False)
                cg = _get_code_graph(r_p, g_p, prof, sib)
                dres = run_check_diff(r_p, prof, g_p, cg, base_ref=str(targs.get("base") or ""), staged_only=bool(targs.get("staged", False)))
                return ok({"content": [{"type": "text", "text": dres["markdown"]}], "isError": False})
            if name in ("cotouch_verify", "deep_graph_verify"):
                r_p, g_p, prof, sib = _ctx(ns, required=True)
                inv = scan(r_p, prof, sib)
                vres = verify(r_p, prof, g_p, sib, stage="strict", inv=inv)
                if targs.get("checkWatermark") and vres["ok"]:
                    st = status(r_p, prof, g_p, sib, inv=inv)
                    if not st["aligned"]:
                        vres["ok"] = False
                        vres["errors"].append(f"WATERMARK_OUT_OF_SYNC: {json.dumps(st.get('checks'), ensure_ascii=False)}")
                out_v = _verify_out(vres, None)
                return ok({"content": [{"type": "text", "text": json.dumps(out_v, ensure_ascii=False, indent=2)}], "isError": not out_v["ok"]})
            return err_rpc(-32601, f"Unknown tool: {name}")
        except Exception as ex:
            return ok({"content": [{"type": "text", "text": f"cotouch error: {ex}"}], "isError": True})
    return err_rpc(-32601, f"Method not found: {method}")


def serve_stdio(default_root: str = ".", default_graph_dir: str = "docs/cotouch",
                in_stream: BinaryIO | None = None, out_stream: BinaryIO | None = None) -> int:
    inp = in_stream or sys.stdin.buffer
    out = out_stream or sys.stdout.buffer
    while True:
        line = inp.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue
        use_headers = False
        if stripped.lower().startswith(b"content-length:"):
            use_headers = True
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hline = inp.readline()
                if not hline or not hline.strip():
                    break
            raw_body = inp.read(length)
        else:
            raw_body = stripped
        try:
            req = json.loads(raw_body.decode("utf-8"))
        except Exception:
            continue
        resp = handle_mcp_request(req, default_root=default_root, default_graph_dir=default_graph_dir)
        if resp is not None:
            enc = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            if use_headers:
                out.write(f"Content-Length: {len(enc)}\r\n\r\n".encode("ascii") + enc)
            else:
                out.write(enc + b"\n")
            out.flush()
    return 0
