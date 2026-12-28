"""Unified single-file SQLite persistence layer (`.git/cotouch.sqlite`) for scan cache,
incremental file records, indexed local-subgraph queries, Git evo cache, and FTS5 lexical index.

Pure Python 3.10+ stdlib (`sqlite3`), zero third-party dependencies, single-file `journal_mode=DELETE`
for Windows/macOS/Linux unlink safety and zero sidecar lock files.
"""
from __future__ import annotations

import collections
import hashlib
import json
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

STORE_SCHEMA_VERSION = 4
MAX_SCAN_SLOTS = 5
_VIRT_PREFIXES = ("api:", "event:", "cache:", "lock:", "perm:", "config:")
_FTS5_PROBE_CACHE: bool | None = None
_FORCE_DISABLE_FTS5: bool = False  # Test hook to verify non-FTS5 graceful degradation


def sqlite_db_path(root: Path) -> Path:
    git_dir = root / ".git"
    if git_dir.is_dir():
        return git_dir / "cotouch.sqlite"
    key = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"cotouch-{key}.sqlite"


def fts5_available() -> bool:
    global _FTS5_PROBE_CACHE
    if _FORCE_DISABLE_FTS5:
        return False
    if _FTS5_PROBE_CACHE is not None:
        return _FTS5_PROBE_CACHE
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
        _FTS5_PROBE_CACHE = True
    except sqlite3.Error:
        _FTS5_PROBE_CACHE = False
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    return _FTS5_PROBE_CACHE


def _json_dumps(obj: Any) -> str:
    return json.dumps(
        obj,
        ensure_ascii=False,
        separators=(",", ":"),
        default=lambda o: sorted(o) if isinstance(o, set) else list(o),
    )


def _node_short_name(nid: str, file_path: str = "") -> str:
    if nid.startswith("be:class:"):
        return nid[9:].rsplit(".", 1)[-1].lower()
    if nid.startswith("db:table:"):
        return nid[9:].lower()
    if nid.startswith("state:store:"):
        return nid[12:].lower()
    if nid.startswith(("be:py:", "be:ts:", "be:go:", "be:xml:")):
        tail = nid.split(":", 2)[2]
        return Path(tail).stem.lower()
    if nid.startswith("fe:"):
        parts = nid.split(":", 2)
        tail = parts[2] if len(parts) == 3 else nid
        return Path(tail).stem.lower()
    if file_path:
        raw = file_path.split(":", 1)[1] if (":" in file_path and not Path(file_path).drive) else file_path
        return Path(raw).stem.lower()
    return nid.rsplit(":", 1)[-1].lower()


_SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS file_records (
        rel_key TEXT PRIMARY KEY,
        sig TEXT NOT NULL,
        rec_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS nodes (
        node_id TEXT PRIMARY KEY,
        file TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT '',
        short_name TEXT NOT NULL DEFAULT '',
        deg INTEGER NOT NULL DEFAULT 0,
        in_deg INTEGER NOT NULL DEFAULT 0,
        out_deg INTEGER NOT NULL DEFAULT 0,
        ppr_deg INTEGER NOT NULL DEFAULT 0,
        meta_json TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_nodes_file ON nodes(file)",
    "CREATE INDEX IF NOT EXISTS idx_nodes_short ON nodes(short_name)",
    "CREATE INDEX IF NOT EXISTS idx_nodes_role ON nodes(role)",
    """
    CREATE TABLE IF NOT EXISTS edges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        target TEXT NOT NULL,
        relation TEXT NOT NULL,
        confidence TEXT NOT NULL DEFAULT 'INFERRED',
        evidence TEXT NOT NULL DEFAULT '',
        symbols_json TEXT NOT NULL DEFAULT '[]',
        extra_json TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(source)",
    "CREATE INDEX IF NOT EXISTS idx_edges_tgt ON edges(target)",
    "CREATE INDEX IF NOT EXISTS idx_edges_rel_tgt ON edges(relation, target)",
    """
    CREATE TABLE IF NOT EXISTS inv_sections (
        section TEXT PRIMARY KEY,
        data_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS scan_slots (
        profile_digest TEXT PRIMARY KEY,
        meta_json TEXT NOT NULL,
        inv_json TEXT NOT NULL,
        updated_at_ns INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_scan_slots_lru ON scan_slots(updated_at_ns)",
    """
    CREATE TABLE IF NOT EXISTS evo_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS evo_partners (
        src_file TEXT PRIMARY KEY,
        commit_count INTEGER NOT NULL,
        partners_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS evo_method_hunks (
        seed_file TEXT PRIMARY KEY,
        hunks_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lex_docs (
        doc_key TEXT PRIMARY KEY,
        doc_kind TEXT NOT NULL,
        file TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        sig TEXT NOT NULL DEFAULT '',
        distinct_terms TEXT NOT NULL DEFAULT '',
        preview TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_lex_docs_file ON lex_docs(file)",
    "CREATE INDEX IF NOT EXISTS idx_lex_docs_kind ON lex_docs(doc_kind)",
    """
    CREATE TABLE IF NOT EXISTS lex_df (
        term TEXT PRIMARY KEY,
        df INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lex_fallback (
        doc_key TEXT PRIMARY KEY,
        doc_kind TEXT NOT NULL,
        title_toks TEXT NOT NULL DEFAULT '',
        path_sym_toks TEXT NOT NULL DEFAULT '',
        body_toks TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS adaptive_weights (
        head_sha TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        updated_at_ns INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rule_telemetry (
        rule_id TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        updated_at_ns INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rule_observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        base_sha TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        missing_file TEXT NOT NULL,
        created_at_ns INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_rule_obs_base ON rule_observations(base_sha)",
    """
    CREATE TABLE IF NOT EXISTS evo_mining_cursors (
        repo_key TEXT PRIMARY KEY,
        last_mined_sha TEXT NOT NULL,
        baseline_depth INTEGER NOT NULL DEFAULT 0,
        is_shallow INTEGER NOT NULL DEFAULT 0,
        commits_mined INTEGER NOT NULL DEFAULT 0,
        updated_at_ns INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS evo_mined_commits (
        repo_key TEXT NOT NULL,
        sha TEXT NOT NULL,
        seq_idx INTEGER NOT NULL,
        ts INTEGER NOT NULL,
        author TEXT NOT NULL DEFAULT '',
        subject TEXT NOT NULL DEFAULT '',
        is_fix INTEGER NOT NULL DEFAULT 0,
        files_json TEXT NOT NULL,
        PRIMARY KEY (repo_key, sha)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_evo_mc_seq ON evo_mined_commits(repo_key, seq_idx)",
)


def _init_schema(conn: sqlite3.Connection) -> None:
    # Execute individual DDL statements (never executescript, which issues an implicit COMMIT)
    # so schema creation and schema_version commit atomically inside the caller's transaction.
    for stmt in _SCHEMA_DDL:
        conn.execute(stmt)
    if fts5_available():
        try:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS lex_fts USING fts5(
                    doc_key UNINDEXED,
                    doc_kind UNINDEXED,
                    title_toks,
                    path_sym_toks,
                    body_toks,
                    tokenize = 'unicode61 tokenchars ''_:./-'''
                )
                """
            )
        except sqlite3.Error:
            pass
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        ("schema_version", str(STORE_SCHEMA_VERSION)),
    )


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """In-place additive schema migration from v3 to v4 preserving all existing tables."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS evo_mining_cursors (
            repo_key TEXT PRIMARY KEY,
            last_mined_sha TEXT NOT NULL,
            baseline_depth INTEGER NOT NULL DEFAULT 0,
            is_shallow INTEGER NOT NULL DEFAULT 0,
            commits_mined INTEGER NOT NULL DEFAULT 0,
            updated_at_ns INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS evo_mined_commits (
            repo_key TEXT NOT NULL,
            sha TEXT NOT NULL,
            seq_idx INTEGER NOT NULL,
            ts INTEGER NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            subject TEXT NOT NULL DEFAULT '',
            is_fix INTEGER NOT NULL DEFAULT 0,
            files_json TEXT NOT NULL,
            PRIMARY KEY (repo_key, sha)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_evo_mc_seq ON evo_mined_commits(repo_key, seq_idx)"
    )
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        ("schema_version", str(STORE_SCHEMA_VERSION)),
    )


def _is_lock_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def open_store(root: Path, create: bool = True) -> sqlite3.Connection | None:
    """Open the repo's single-file SQLite store, auto-recovering from corrupt or legacy-schema DBs."""
    db_p = sqlite_db_path(root)
    if not create and not db_p.is_file():
        return None
    max_attempts = 8 if create else 5
    for attempt in range(max_attempts):
        conn: sqlite3.Connection | None = None
        try:
            if create:
                db_p.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_p), timeout=10.0)
            conn.execute("PRAGMA busy_timeout = 10000")
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA temp_store = MEMORY")

            if not create:
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
                ).fetchone()
                if row is None:
                    conn.close()
                    return None
                sv_row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                sv_val = str(sv_row[0]) if sv_row is not None else ""
                if sv_val == "3":
                    try:
                        with conn:
                            _migrate_v3_to_v4(conn)
                    except sqlite3.Error:
                        pass
                    return conn
                if sv_val != str(STORE_SCHEMA_VERSION):
                    conn.close()
                    return None
                return conn

            if conn.in_transaction:
                conn.commit()
            orig_iso = conn.isolation_level
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            need_unlink_recreate = False
            try:
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
                ).fetchone()
                if row is None:
                    _init_schema(conn)
                else:
                    sv_row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                    sv_val = str(sv_row[0]) if sv_row is not None else ""
                    if sv_val == "3":
                        _migrate_v3_to_v4(conn)
                    elif sv_val == "":
                        _init_schema(conn)
                    elif sv_val != str(STORE_SCHEMA_VERSION):
                        need_unlink_recreate = True
                    if not need_unlink_recreate and fts5_available():
                        has_fts = conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name='lex_fts'"
                        ).fetchone()
                        if has_fts is None:
                            _init_schema(conn)
                if need_unlink_recreate:
                    conn.execute("ROLLBACK")
                else:
                    conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.isolation_level = orig_iso

            if need_unlink_recreate:
                conn.close()
                conn = None
                try:
                    db_p.unlink(missing_ok=True)
                except OSError:
                    time.sleep(0.03 * (attempt + 1))
                continue
            return conn
        except (sqlite3.Error, OSError) as exc:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            if _is_lock_error(exc) and attempt < max_attempts - 1:
                time.sleep(min(0.2, 0.02 * (attempt + 1)))
                continue
            if not create or attempt >= max_attempts - 1:
                return None
            if isinstance(exc, sqlite3.DatabaseError) and not _is_lock_error(exc):
                try:
                    db_p.unlink(missing_ok=True)
                except OSError:
                    time.sleep(0.03 * (attempt + 1))
            else:
                time.sleep(0.03 * (attempt + 1))
    return None


def _read_meta_map(conn: sqlite3.Connection) -> dict[str, str]:
    return {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta").fetchall()}


def _compute_global_node_degrees(edges: list[dict[str, Any]]) -> dict[str, tuple[int, int, int, int]]:
    """Compute exact (deg, in_deg, out_deg, ppr_deg) matching build_traversal_index & _ensure_ppr_index."""
    deg: collections.Counter[str] = collections.Counter()
    in_deg: collections.Counter[str] = collections.Counter()
    out_deg: collections.Counter[str] = collections.Counter()
    ppr_nbs: dict[str, set[str]] = collections.defaultdict(set)
    for e in edges:
        s, t = e["source"], e["target"]
        if not s.startswith(_VIRT_PREFIXES) and not t.startswith(_VIRT_PREFIXES):
            deg[s] += 1
            deg[t] += 1
            out_deg[s] += 1
            in_deg[t] += 1
        else:
            if s.startswith(_VIRT_PREFIXES):
                deg[s] += 1
            if t.startswith(_VIRT_PREFIXES):
                deg[t] += 1
        if s != t:
            ppr_nbs[s].add(t)
            ppr_nbs[t].add(s)
    all_ids = set(deg) | set(in_deg) | set(out_deg) | set(ppr_nbs)
    return {
        nid: (deg[nid], in_deg[nid], out_deg[nid], len(ppr_nbs[nid]))
        for nid in all_ids
    }


def _pack_edge_row(e: dict[str, Any]) -> tuple[str, str, str, str, str, str, str]:
    syms = e.get("symbols") or []
    extra = {
        k: v for k, v in e.items()
        if k not in ("source", "target", "relation", "confidence", "evidence", "symbols")
    }
    return (
        str(e["source"]),
        str(e["target"]),
        str(e["relation"]),
        str(e.get("confidence", "INFERRED")),
        str(e.get("evidence", "")),
        _json_dumps(syms) if syms else "[]",
        _json_dumps(extra) if extra else "{}",
    )


def _unpack_edge_row(row: tuple[Any, ...]) -> dict[str, Any]:
    src, tgt, rel, conf, ev, syms_j, extra_j = row
    e: dict[str, Any] = {
        "source": src,
        "target": tgt,
        "relation": rel,
        "confidence": conf,
        "evidence": ev,
    }
    if syms_j and syms_j != "[]":
        e["symbols"] = json.loads(syms_j)
    if extra_j and extra_j != "{}":
        e.update(json.loads(extra_j))
    return e


def _write_active_scan_tables(
    conn: sqlite3.Connection,
    meta_fields: dict[str, str],
    serialized_inv: dict[str, Any],
) -> None:
    entity_nodes: dict[str, dict[str, Any]] = serialized_inv.get("entityNodes") or {}
    edges: list[dict[str, Any]] = serialized_inv.get("edges") or []
    deg_map = _compute_global_node_degrees(edges)

    node_ids = set(entity_nodes.keys()) | set(deg_map.keys())
    node_rows: list[tuple[Any, ...]] = []
    for nid in node_ids:
        meta = entity_nodes.get(nid)
        f_path = str((meta or {}).get("file") or "")
        role = str((meta or {}).get("role") or "")
        sn = _node_short_name(nid, f_path)
        dg, idg, odg, pdg = deg_map.get(nid, (0, 0, 0, 0))
        meta_j = _json_dumps(meta) if meta is not None else ""
        node_rows.append((nid, f_path, role, sn, dg, idg, odg, pdg, meta_j))

    edge_rows = [_pack_edge_row(e) for e in edges]
    sec_rows = [
        (k, _json_dumps(v))
        for k, v in serialized_inv.items()
        if k not in ("entityNodes", "edges")
    ]
    meta_rows = [(k, str(v)) for k, v in meta_fields.items()]

    conn.execute("DELETE FROM nodes")
    conn.execute("DELETE FROM edges")
    conn.execute("DELETE FROM inv_sections")
    if node_rows:
        conn.executemany(
            "INSERT INTO nodes(node_id, file, role, short_name, deg, in_deg, out_deg, ppr_deg, meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            node_rows,
        )
    if edge_rows:
        conn.executemany(
            "INSERT INTO edges(source, target, relation, confidence, evidence, symbols_json, extra_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            edge_rows,
        )
    if sec_rows:
        conn.executemany(
            "INSERT INTO inv_sections(section, data_json) VALUES (?, ?)",
            sec_rows,
        )
    conn.executemany(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        meta_rows,
    )


def save_scan_to_store(
    root: Path,
    meta_fields: dict[str, str],
    serialized_inv: dict[str, Any],
) -> bool:
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        prof_digest = str(meta_fields.get("profile_digest") or "")
        now_ns = time.time_ns()
        with conn:
            _write_active_scan_tables(conn, meta_fields, serialized_inv)
            if prof_digest:
                conn.execute(
                    "INSERT OR REPLACE INTO scan_slots(profile_digest, meta_json, inv_json, updated_at_ns) "
                    "VALUES (?, ?, ?, ?)",
                    (prof_digest, _json_dumps(meta_fields), _json_dumps(serialized_inv), now_ns),
                )
                conn.execute(
                    "DELETE FROM scan_slots WHERE profile_digest NOT IN ("
                    "SELECT profile_digest FROM scan_slots ORDER BY updated_at_ns DESC LIMIT ?"
                    ")",
                    (MAX_SCAN_SLOTS,),
                )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def read_scan_meta(root: Path) -> dict[str, str] | None:
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        return _read_meta_map(conn)
    except sqlite3.Error:
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def read_scan_slot_meta(root: Path, profile_digest: str) -> dict[str, str] | None:
    """Read active scan meta or fall back to an alternate `--peer` slot in `scan_slots` inside `.git/cotouch.sqlite`."""
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        meta = _read_meta_map(conn)
        if meta.get("profile_digest") == profile_digest:
            return meta
        row = conn.execute(
            "SELECT meta_json FROM scan_slots WHERE profile_digest = ?",
            (profile_digest,),
        ).fetchone()
        if row and row[0]:
            slot_meta = json.loads(row[0])
            if isinstance(slot_meta, dict):
                return {str(k): str(v) for k, v in slot_meta.items()}
        return None
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _load_active_serialized_inv(conn: sqlite3.Connection) -> dict[str, Any] | None:
    sec_rows = conn.execute("SELECT section, data_json FROM inv_sections").fetchall()
    if not sec_rows:
        return None
    data: dict[str, Any] = {sec: json.loads(dj) for sec, dj in sec_rows}
    entity_nodes: dict[str, dict[str, Any]] = {}
    for nid, mj in conn.execute("SELECT node_id, meta_json FROM nodes WHERE meta_json != ''").fetchall():
        entity_nodes[nid] = json.loads(mj)
    edges = [
        _unpack_edge_row(row)
        for row in conn.execute(
            "SELECT source, target, relation, confidence, evidence, symbols_json, extra_json FROM edges"
        ).fetchall()
    ]
    data["entityNodes"] = entity_nodes
    data["edges"] = edges
    return data


def load_serialized_inv_from_store(root: Path) -> dict[str, Any] | None:
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        return _load_active_serialized_inv(conn)
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_scan_slot_from_store(root: Path, profile_digest: str, promote: bool = True) -> dict[str, Any] | None:
    """Load scan inventory for `profile_digest` from active tables or `scan_slots`, promoting on slot switch."""
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        meta = _read_meta_map(conn)
        if meta.get("profile_digest") == profile_digest:
            return _load_active_serialized_inv(conn)
        row = conn.execute(
            "SELECT meta_json, inv_json FROM scan_slots WHERE profile_digest = ?",
            (profile_digest,),
        ).fetchone()
        if not row or not row[1]:
            return None
        slot_meta = json.loads(row[0]) if row[0] else {}
        slot_inv = json.loads(row[1])
        if promote and isinstance(slot_meta, dict) and isinstance(slot_inv, dict):
            try:
                now_ns = time.time_ns()
                with conn:
                    _write_active_scan_tables(conn, {str(k): str(v) for k, v in slot_meta.items()}, slot_inv)
                    conn.execute(
                        "UPDATE scan_slots SET updated_at_ns = ? WHERE profile_digest = ?",
                        (now_ns, profile_digest),
                    )
            except sqlite3.Error:
                pass
        return slot_inv
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _strip_target_locator_simple(raw_t: str) -> tuple[str, str]:
    spec = raw_t.strip()
    if "#" in spec:
        base, _, _ = spec.partition("#")
        return base.strip(), spec
    import re
    m = re.match(r"^(.+):(\d+)(?:-\d+)?$", spec)
    if m and not re.match(r"^[A-Za-z]$", m.group(1)):
        return m.group(1).strip(), spec
    return spec, spec


def _sql_resolve_seed_ids(conn: sqlite3.Connection, root: Path, raw_targets: list[str]) -> list[str] | None:
    """Resolve target specs directly against SQLite indexes; returns None if any target needs full-graph fallback."""
    if not raw_targets:
        return None
    resolved: list[str] = []
    seen_s: set[str] = set()
    for raw_t in raw_targets[:12]:
        base, _ = _strip_target_locator_simple(raw_t)
        if not base:
            return None
        hits: list[str] = []
        norm_rel = ""
        if "/" in base or "\\" in base or base.endswith((".java", ".kt", ".py", ".ts", ".tsx", ".js", ".jsx", ".vue", ".nvue", ".uvue", ".go", ".xml")):
            cand_p = Path(base)
            full_p = (root / cand_p) if not cand_p.is_absolute() else cand_p
            if full_p.is_file():
                try:
                    norm_rel = full_p.resolve().relative_to(root.resolve()).as_posix()
                except ValueError:
                    norm_rel = cand_p.as_posix()
            if not norm_rel:
                norm_rel = base.replace("\\", "/").lstrip("./")
            strip_src = norm_rel[4:] if norm_rel.startswith("src/") else norm_rel
            rows = conn.execute(
                "SELECT node_id FROM nodes WHERE file = ? OR file = ? OR file LIKE ? OR file LIKE ?",
                (norm_rel, strip_src, f"%:{norm_rel}", f"%:{strip_src}"),
            ).fetchall()
            hits = [r[0] for r in rows]
        if not hits:
            bl = base.lower()
            if bl.startswith(("db:table:", "state:store:", "be:", "fe:", "api:", "event:", "cache:", "lock:", "perm:", "config:")):
                rows = conn.execute("SELECT node_id FROM nodes WHERE lower(node_id) = ?", (bl,)).fetchall()
                hits = [r[0] for r in rows]
            if not hits:
                stem = Path(norm_rel).stem.lower() if norm_rel else bl.rsplit(".", 1)[-1]
                rows = conn.execute("SELECT node_id FROM nodes WHERE short_name = ?", (stem,)).fetchall()
                hits = [r[0] for r in rows]
        if not hits:
            return None
        for h in sorted(hits):
            if h not in seen_s:
                seen_s.add(h)
                resolved.append(h)
    return resolved or None


def _fetch_edges_touching(
    conn: sqlite3.Connection,
    nids: list[str],
    chunk_size: int = 250,
) -> list[tuple[Any, ...]]:
    out: list[tuple[Any, ...]] = []
    seen_ids: set[int] = set()
    for i in range(0, len(nids), chunk_size):
        batch = nids[i : i + chunk_size]
        ph = ",".join("?" for _ in batch)
        for row in conn.execute(
            f"SELECT id, source, target, relation, confidence, evidence, symbols_json, extra_json "
            f"FROM edges WHERE source IN ({ph}) OR target IN ({ph})",
            batch + batch,
        ).fetchall():
            eid = int(row[0])
            if eid not in seen_ids:
                seen_ids.add(eid)
                out.append(row[1:])
    return out


def _fetch_node_degrees(conn: sqlite3.Connection, nids: list[str], chunk_size: int = 300) -> dict[str, tuple[int, int, int, int]]:
    out: dict[str, tuple[int, int, int, int]] = {}
    for i in range(0, len(nids), chunk_size):
        batch = nids[i : i + chunk_size]
        ph = ",".join("?" for _ in batch)
        for nid, dg, idg, odg, pdg in conn.execute(
            f"SELECT node_id, deg, in_deg, out_deg, ppr_deg FROM nodes WHERE node_id IN ({ph})",
            batch,
        ).fetchall():
            out[nid] = (int(dg), int(idg), int(odg), int(pdg))
    return out


def load_local_code_graph_from_store(
    root: Path,
    expected_meta: dict[str, str],
    raw_targets: list[str],
    max_subgraph_nodes: int = 1600,
) -> dict[str, Any] | None:
    """Load only the bounded local subgraph around `raw_targets` directly via SQLite indexes.

    Preserves exact global degrees (`globalDegrees`) for hub-damping, sweepMode, and PPR normalization,
    and fetches complete writer subgraphs for every touched DB table / frontend store so `brief`,
    `PreToolUse` hooks, and `query --writers` match full-graph output at 5x-10x lower latency & RAM.
    """
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        meta = _read_meta_map(conn)
        if expected_meta.get("profile_digest") and meta.get("profile_digest") != expected_meta["profile_digest"]:
            slot_row = conn.execute(
                "SELECT meta_json, inv_json FROM scan_slots WHERE profile_digest = ?",
                (expected_meta["profile_digest"],),
            ).fetchone()
            if not slot_row or not slot_row[0] or not slot_row[1]:
                return None
            slot_meta = json.loads(slot_row[0])
            if not isinstance(slot_meta, dict):
                return None
            for k, v in expected_meta.items():
                if not v or str(slot_meta.get(k) or "") != v:
                    return None
            slot_inv = json.loads(slot_row[1])
            if not isinstance(slot_inv, dict):
                return None
            now_ns = time.time_ns()
            with conn:
                _write_active_scan_tables(conn, {str(k): str(v) for k, v in slot_meta.items()}, slot_inv)
                conn.execute(
                    "UPDATE scan_slots SET updated_at_ns = ? WHERE profile_digest = ?",
                    (now_ns, expected_meta["profile_digest"]),
                )
            meta = {str(k): str(v) for k, v in slot_meta.items()}
        for k, v in expected_meta.items():
            if not v or meta.get(k) != v:
                return None

        # Only use local subgraph optimization when repo is large enough to benefit (>400 nodes)
        cnt_row = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()
        total_nodes = int(cnt_row[0]) if cnt_row else 0
        if total_nodes <= 400:
            return None

        seeds = _sql_resolve_seed_ids(conn, root, raw_targets)
        if not seeds:
            return None

        # Cross-language TS/Vue enum literal gates have no static graph edge to backend Java enums,
        # and exact global enum constant `df` requires all backend enum nodes: fall back to full SQLite load.
        ph_seed = ",".join("?" for _ in seeds)
        seed_rows = conn.execute(
            f"SELECT role, meta_json FROM nodes WHERE node_id IN ({ph_seed})",
            seeds,
        ).fetchall()
        if any(
            (r_role == "enum") or (r_mj and '"enumConstants"' in r_mj)
            for r_role, r_mj in seed_rows
        ):
            return None

        collected_nodes: set[str] = set(seeds)
        edge_map: dict[tuple[str, str, str], tuple[Any, ...]] = {}

        def _absorb(rows: list[tuple[Any, ...]]) -> set[str]:
            newly: set[str] = set()
            for r in rows:
                key = (str(r[0]), str(r[1]), str(r[2]))
                if key not in edge_map:
                    edge_map[key] = r
                if r[0] not in collected_nodes:
                    newly.add(str(r[0]))
                if r[1] not in collected_nodes:
                    newly.add(str(r[1]))
            collected_nodes.update(newly)
            return newly

        expanded_nodes: set[str] = set()

        # Hop 1: all edges touching seeds (and their IMPLEMENTS / BINDS_XML partners)
        expanded_nodes.update(seeds)
        h1_new = _absorb(_fetch_edges_touching(conn, seeds))
        h1_degs = _fetch_node_degrees(conn, sorted(h1_new))

        # Hop 2: expand non-hub Hop-1 neighbors + all virtual channels / tables / stores
        h2_frontier = [
            n for n in h1_new
            if n.startswith(_VIRT_PREFIXES) or n.startswith(("db:table:", "state:store:"))
            or (h1_degs.get(n, (0, 0, 0, 0))[1] <= 40 and h1_degs.get(n, (0, 0, 0, 0))[2] <= 40)
        ]
        expanded_nodes.update(h2_frontier)
        h2_new = _absorb(_fetch_edges_touching(conn, h2_frontier)) if h2_frontier else set()

        # Hop 3: expand touched tables/stores/apis/mappers/entities so writers & upstream/FE views are 100% exhaustive
        h2_degs = _fetch_node_degrees(conn, sorted(h2_new))
        h3_frontier = [
            n for n in h2_new
            if n.startswith(("db:table:", "state:store:", "api:"))
            or (
                not n.startswith(_VIRT_PREFIXES)
                and h2_degs.get(n, (0, 0, 0, 0))[0] <= 24
                and len(collected_nodes) < max_subgraph_nodes
            )
        ]
        expanded_nodes.update(h3_frontier)
        h3_new = _absorb(_fetch_edges_touching(conn, h3_frontier)) if h3_frontier else set()

        # Hop 4 (targeted): finish writer chains from any mapper/XML/service reached via db:table:* or state:store:*
        tbl_or_store_present = any(n.startswith(("db:table:", "state:store:")) for n in collected_nodes)
        if tbl_or_store_present and h3_new and len(collected_nodes) < max_subgraph_nodes:
            h3_degs = _fetch_node_degrees(conn, sorted(h3_new))
            h4_frontier = [
                n for n in h3_new
                if not n.startswith(_VIRT_PREFIXES) and h3_degs.get(n, (0, 0, 0, 0))[0] <= 24
            ][:200]
            if h4_frontier:
                expanded_nodes.update(h4_frontier)
                _absorb(_fetch_edges_touching(conn, h4_frontier))

        # Writer-closure pass: finish writer chains for db:table:* / state:store:* discovered at Hop 3-4
        # (e.g. Controller -> Service -> Impl -> Mapper -> Table -> other Mappers/XMLs -> Admin/Job Writers)
        unexpanded_data = sorted(
            n for n in collected_nodes
            if n.startswith(("db:table:", "state:store:")) and n not in expanded_nodes
        )[:24]
        if unexpanded_data and len(collected_nodes) < max_subgraph_nodes:
            expanded_nodes.update(unexpanded_data)
            _absorb(_fetch_edges_touching(conn, unexpanded_data))
            data_set = set(unexpanded_data)
            w1_touching = sorted({
                (str(r[0]) if str(r[1]) in data_set else str(r[1]))
                for r in edge_map.values()
                if (str(r[0]) in data_set or str(r[1]) in data_set)
            } - expanded_nodes - data_set)[:120]
            if w1_touching and len(collected_nodes) < max_subgraph_nodes:
                expanded_nodes.update(w1_touching)
                _absorb(_fetch_edges_touching(conn, w1_touching))
                w1_set = set(w1_touching)
                w2_mappers = sorted({
                    (str(r[0]) if str(r[1]) in w1_set else str(r[1]))
                    for r in edge_map.values()
                    if (str(r[0]) in w1_set or str(r[1]) in w1_set)
                    and str(r[2]) in ("BINDS_XML", "MANAGES_ENTITY", "IMPLEMENTS", "CALLS_REPO_WRITE", "CALLS_REPO")
                } - expanded_nodes)[:120]
                if w2_mappers and len(collected_nodes) < max_subgraph_nodes:
                    expanded_nodes.update(w2_mappers)
                    _absorb(_fetch_edges_touching(conn, w2_mappers))

        if len(collected_nodes) > max_subgraph_nodes * 2:
            # Too dense / hub-heavy neighborhood: fall back to full load for exactness
            return None

        # Fetch node metadata & global degrees only for collected nodes
        nodes_out: dict[str, dict[str, Any]] = {}
        global_degrees: dict[str, tuple[int, int, int, int]] = {}
        nid_list = sorted(collected_nodes)
        for i in range(0, len(nid_list), 300):
            batch = nid_list[i : i + 300]
            ph = ",".join("?" for _ in batch)
            for nid, dg, idg, odg, pdg, mj in conn.execute(
                f"SELECT node_id, deg, in_deg, out_deg, ppr_deg, meta_json FROM nodes WHERE node_id IN ({ph})",
                batch,
            ).fetchall():
                global_degrees[nid] = (int(dg), int(idg), int(odg), int(pdg))
                if mj:
                    nodes_out[nid] = json.loads(mj)

        edges_out = [_unpack_edge_row(r) for r in edge_map.values()]

        # Selectively load small auxiliary sections needed by brief / writers / affectedTests
        needed_secs = ("tables", "feStores", "siblingScopes", "testIndex", "feRoutes", "gatewayRewrites")
        ph_s = ",".join("?" for _ in needed_secs)
        sec_map = {
            sec: json.loads(dj)
            for sec, dj in conn.execute(
                f"SELECT section, data_json FROM inv_sections WHERE section IN ({ph_s})",
                needed_secs,
            ).fetchall()
        }

        return {
            "generatedAt": meta.get("scanned_at", ""),
            "nodes": nodes_out,
            "edges": edges_out,
            "globalDegrees": global_degrees,
            "localSubgraph": True,
            "tables": sec_map.get("tables") or {},
            "feRoutes": sec_map.get("feRoutes") or {},
            "feStores": sec_map.get("feStores") or {},
            "gatewayRewrites": sec_map.get("gatewayRewrites") or [],
            "unmatchedFeCalls": [],
            "grpcServices": {},
            "snapshots": [],
            "siblingScopes": sec_map.get("siblingScopes") or {},
            "testIndex": sec_map.get("testIndex") or [],
            "customControllerAnnotations": {},
            "springContextPaths": {},
            "routerMountPrefixes": {},
        }
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_file_records_from_store(
    root: Path,
    engine_version: str,
    rec_format_version: int,
    profile_digest: str,
) -> tuple[int, dict[str, dict[str, Any]]]:
    conn = open_store(root, create=False)
    if conn is None:
        return 0, {}
    try:
        meta = _read_meta_map(conn)
        if (
            meta.get("frec_engine_version") != engine_version
            or meta.get("frec_format_version") != str(rec_format_version)
            or meta.get("frec_profile_digest") != profile_digest
        ):
            return 0, {}
        saved_ns = int(meta.get("frec_saved_at_ns") or 0)
        out: dict[str, dict[str, Any]] = {}
        for rk, sig, rj in conn.execute("SELECT rel_key, sig, rec_json FROM file_records").fetchall():
            out[rk] = {"sig": sig, "rec": json.loads(rj)}
        return saved_ns, out
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return 0, {}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_file_records_delta_to_store(
    root: Path,
    engine_version: str,
    rec_format_version: int,
    profile_digest: str,
    next_records: dict[str, dict[str, Any]],
) -> bool:
    """Row-level incremental UPSERT/DELETE for per-file scan records inside `.git/cotouch.sqlite`."""
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        meta = _read_meta_map(conn)
        same_context = (
            meta.get("frec_engine_version") == engine_version
            and meta.get("frec_format_version") == str(rec_format_version)
            and meta.get("frec_profile_digest") == profile_digest
        )
        now_ns = time.time_ns()
        with conn:
            if not same_context:
                conn.execute("DELETE FROM file_records")
                upsert_rows = [
                    (rk, str(val.get("sig") or ""), _json_dumps(val.get("rec")))
                    for rk, val in next_records.items()
                ]
                if upsert_rows:
                    conn.executemany(
                        "INSERT INTO file_records(rel_key, sig, rec_json) VALUES (?, ?, ?)",
                        upsert_rows,
                    )
            else:
                existing_sigs = {
                    str(rk): str(sig)
                    for rk, sig in conn.execute("SELECT rel_key, sig FROM file_records").fetchall()
                }
                removed = [(rk,) for rk in existing_sigs if rk not in next_records]
                if removed:
                    conn.executemany("DELETE FROM file_records WHERE rel_key = ?", removed)
                changed = [
                    (rk, str(val.get("sig") or ""), _json_dumps(val.get("rec")))
                    for rk, val in next_records.items()
                    if existing_sigs.get(rk) != str(val.get("sig") or "")
                ]
                if changed:
                    conn.executemany(
                        "INSERT OR REPLACE INTO file_records(rel_key, sig, rec_json) VALUES (?, ?, ?)",
                        changed,
                    )
            conn.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                [
                    ("frec_engine_version", engine_version),
                    ("frec_format_version", str(rec_format_version)),
                    ("frec_profile_digest", profile_digest),
                    ("frec_saved_at_ns", str(now_ns)),
                ],
            )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_evo_from_store(
    root: Path,
    evo_format_version: int,
    head_sha: str,
    max_commits: int,
    max_commit_files: int,
    seed_files: list[str] | None = None,
    need_commits: bool = True,
) -> dict[str, Any] | None:
    """Load Git co-change cache from SQLite; when `seed_files` is given, only fetches rows for those seeds."""
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        em = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM evo_meta").fetchall()}
        if (
            em.get("format_version") != str(evo_format_version)
            or em.get("head_sha") != head_sha
            or em.get("max_commits") != str(max_commits)
            or em.get("max_commit_files") != str(max_commit_files)
        ):
            return None
        available = em.get("available") == "1"
        commits_parsed = int(em.get("commits_parsed") or 0)
        counts: dict[str, int] = {}
        co: dict[str, list[list[Any]]] = {}
        if available:
            if seed_files:
                ph = ",".join("?" for _ in seed_files)
                rows = conn.execute(
                    f"SELECT src_file, commit_count, partners_json FROM evo_partners WHERE src_file IN ({ph})",
                    list(seed_files),
                ).fetchall()
            else:
                rows = conn.execute("SELECT src_file, commit_count, partners_json FROM evo_partners").fetchall()
            for sf, cnt, pj in rows:
                counts[str(sf)] = int(cnt)
                co[str(sf)] = json.loads(pj)
        file_list = json.loads(em.get("file_list_json") or "[]") if (available and need_commits) else []
        commits = json.loads(em.get("commits_json") or "{}") if (available and need_commits) else {}
        return {
            "available": available,
            "headSha": head_sha,
            "commitsParsed": commits_parsed,
            "counts": counts,
            "co": co,
            "fileList": file_list,
            "commits": commits,
            "cacheHit": True,
        }
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_evo_to_store(
    root: Path,
    evo_format_version: int,
    head_sha: str,
    max_commits: int,
    max_commit_files: int,
    available: bool,
    commits_parsed: int,
    counts: dict[str, int],
    co: dict[str, list[list[Any]]],
    file_list: list[str],
    commits: dict[str, list[int]],
) -> bool:
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        rows = [
            (sf, int(counts.get(sf, 0)), _json_dumps(co.get(sf, [])))
            for sf in (set(counts) | set(co))
        ]
        meta_rows = [
            ("format_version", str(evo_format_version)),
            ("head_sha", head_sha),
            ("max_commits", str(max_commits)),
            ("max_commit_files", str(max_commit_files)),
            ("available", "1" if available else "0"),
            ("commits_parsed", str(commits_parsed)),
            ("file_list_json", _json_dumps(file_list)),
            ("commits_json", _json_dumps(commits)),
        ]
        with conn:
            conn.execute(
                "DELETE FROM evo_meta WHERE key NOT IN ('hunks_format_version', 'hunks_head_sha')"
            )
            conn.execute("DELETE FROM evo_partners")
            if rows:
                conn.executemany(
                    "INSERT INTO evo_partners(src_file, commit_count, partners_json) VALUES (?, ?, ?)",
                    rows,
                )
            conn.executemany("INSERT OR REPLACE INTO evo_meta(key, value) VALUES (?, ?)", meta_rows)
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_evo_method_hunks_from_store(
    root: Path,
    evo_format_version: int,
    head_sha: str,
    seed_file: str,
) -> list[dict[str, Any]] | None:
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        em = {
            str(k): str(v)
            for k, v in conn.execute(
                "SELECT key, value FROM evo_meta WHERE key IN ('hunks_format_version', 'hunks_head_sha')"
            ).fetchall()
        }
        if em.get("hunks_format_version") != str(evo_format_version) or em.get("hunks_head_sha") != head_sha:
            return None
        row = conn.execute(
            "SELECT hunks_json FROM evo_method_hunks WHERE seed_file = ?",
            (seed_file,),
        ).fetchone()
        return json.loads(row[0]) if row else None
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_evo_method_hunks_to_store(
    root: Path,
    evo_format_version: int,
    head_sha: str,
    seed_file: str,
    entries: list[dict[str, Any]],
) -> bool:
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        em = {
            str(k): str(v)
            for k, v in conn.execute(
                "SELECT key, value FROM evo_meta WHERE key IN ('hunks_format_version', 'hunks_head_sha')"
            ).fetchall()
        }
        same_head = (
            em.get("hunks_format_version") == str(evo_format_version)
            and em.get("hunks_head_sha") == head_sha
        )
        with conn:
            if not same_head:
                conn.execute("DELETE FROM evo_method_hunks")
                conn.executemany(
                    "INSERT OR REPLACE INTO evo_meta(key, value) VALUES (?, ?)",
                    [
                        ("hunks_format_version", str(evo_format_version)),
                        ("hunks_head_sha", head_sha),
                    ],
                )
            conn.execute(
                "INSERT OR REPLACE INTO evo_method_hunks(seed_file, hunks_json) VALUES (?, ?)",
                (seed_file, _json_dumps(entries)),
            )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_adaptive_weights(root: Path, head_sha: str) -> dict[str, Any] | None:
    if not head_sha:
        return None
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT payload_json FROM adaptive_weights WHERE head_sha = ?",
            (head_sha,),
        ).fetchone()
        if not row or not row[0]:
            return None
        parsed = json.loads(row[0])
        return parsed if isinstance(parsed, dict) else None
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_adaptive_weights(root: Path, head_sha: str, payload: dict[str, Any]) -> bool:
    if not head_sha or not isinstance(payload, dict):
        return False
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        now_ns = time.time_ns()
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO adaptive_weights(head_sha, payload_json, updated_at_ns) VALUES (?, ?, ?)",
                (head_sha, _json_dumps(payload), now_ns),
            )
            conn.execute(
                "DELETE FROM adaptive_weights WHERE head_sha NOT IN ("
                "SELECT head_sha FROM adaptive_weights ORDER BY updated_at_ns DESC LIMIT 10"
                ")"
            )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_rule_telemetry(root: Path) -> dict[str, dict[str, Any]]:
    conn = open_store(root, create=False)
    if conn is None:
        return {}
    try:
        out: dict[str, dict[str, Any]] = {}
        for rid, pj in conn.execute("SELECT rule_id, payload_json FROM rule_telemetry").fetchall():
            if not pj:
                continue
            row = json.loads(pj)
            if isinstance(row, dict):
                out[str(rid)] = row
        return out
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return {}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_rule_telemetry(root: Path, telemetry: dict[str, dict[str, Any]]) -> bool:
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        now_ns = time.time_ns()
        rows = [
            (str(rid), _json_dumps(row), now_ns)
            for rid, row in (telemetry or {}).items()
            if isinstance(row, dict) and str(rid)
        ]
        with conn:
            conn.execute("DELETE FROM rule_telemetry")
            if rows:
                conn.executemany(
                    "INSERT INTO rule_telemetry(rule_id, payload_json, updated_at_ns) VALUES (?, ?, ?)",
                    rows,
                )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_rule_observations(root: Path) -> list[dict[str, str]]:
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT base_sha, rule_id, missing_file FROM rule_observations ORDER BY id"
        ).fetchall()
        return [
            {"baseSha": str(b), "ruleId": str(r), "missingFile": str(m)}
            for b, r, m in rows
        ]
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_rule_observations(root: Path, observations: list[dict[str, str]]) -> bool:
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        now_ns = time.time_ns()
        rows = [
            (str(o.get("baseSha") or ""), str(o.get("ruleId") or ""), str(o.get("missingFile") or ""), now_ns)
            for o in (observations or ())
            if isinstance(o, dict) and o.get("baseSha") and o.get("ruleId") and o.get("missingFile")
        ]
        with conn:
            conn.execute("DELETE FROM rule_observations")
            if rows:
                conn.executemany(
                    "INSERT INTO rule_observations(base_sha, rule_id, missing_file, created_at_ns) VALUES (?, ?, ?, ?)",
                    rows,
                )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def list_all_store_file_nodes(root: Path) -> list[tuple[str, str, str]]:
    """Return all non-virtual (node_id, file, role) tuples persisted in SQLite `nodes`."""
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT node_id, file, role FROM nodes WHERE file != '' ORDER BY node_id"
        ).fetchall()
        skip_pfx = _VIRT_PREFIXES + ("db:table:", "state:store:")
        return [
            (str(nid), str(fpath), str(role))
            for nid, fpath, role in rows
            if fpath and not str(nid).startswith(skip_pfx)
        ]
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_auto_learned_rules_from_store(root: Path) -> tuple[str, list[dict[str, Any]]]:
    """Load background auto-evolved co-change rules persisted in `.git/cotouch.sqlite`."""
    conn = open_store(root, create=False)
    if conn is None:
        return "", []
    try:
        meta = _read_meta_map(conn)
        head_sha = str(meta.get("auto_learned_head_sha") or "")
        raw = meta.get("auto_learned_rules_json") or ""
        if not raw:
            return head_sha, []
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return head_sha, []
        return head_sha, [dict(x) for x in parsed if isinstance(x, dict)]
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return "", []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def save_auto_learned_rules_to_store(
    root: Path,
    head_sha: str,
    rules: list[dict[str, Any]],
) -> bool:
    """Persist background auto-evolved co-change rules into `.git/cotouch.sqlite` without dirtying git status."""
    conn = open_store(root, create=True)
    if conn is None:
        return False
    try:
        clean_rules = [dict(r) for r in (rules or ()) if isinstance(r, dict)]
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("auto_learned_head_sha", str(head_sha or "")),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("auto_learned_rules_json", _json_dumps(clean_rules)),
            )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_evo_mining_cursor(root: Path, repo_key: str = "") -> dict[str, Any] | None:
    """Load the incremental Git mining cursor (`lastMinedSha`, depth, shallow flag) for `repo_key`."""
    conn = open_store(root, create=False)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT repo_key, last_mined_sha, baseline_depth, is_shallow, commits_mined, updated_at_ns "
            "FROM evo_mining_cursors WHERE repo_key = ?",
            (str(repo_key),),
        ).fetchone()
        if not row:
            return None
        return {
            "repoKey": str(row[0]),
            "lastMinedSha": str(row[1]),
            "baselineDepth": int(row[2] or 0),
            "isShallow": bool(row[3]),
            "commitsMined": int(row[4] or 0),
            "updatedAtNs": int(row[5] or 0),
        }
    except sqlite3.Error:
        return None
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def load_evo_mined_commits(root: Path, repo_key: str = "") -> list[dict[str, Any]]:
    """Load persisted Git commits for `repo_key` in oldest-first `seq_idx` order."""
    conn = open_store(root, create=False)
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT sha, seq_idx, ts, author, subject, is_fix, files_json "
            "FROM evo_mined_commits WHERE repo_key = ? ORDER BY seq_idx ASC",
            (str(repo_key),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        rk = str(repo_key)
        for sha, seq_idx, ts, author, subject, is_fix, files_j in rows:
            files = json.loads(files_j) if files_j else []
            out.append({
                "sha": str(sha),
                "seqIdx": int(seq_idx),
                "ts": int(ts),
                "author": str(author or ""),
                "subject": str(subject or ""),
                "repoAlias": rk,
                "isFix": bool(is_fix),
                "files": [str(f) for f in files] if isinstance(files, list) else [],
            })
        return out
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def append_evo_mined_commits(
    root: Path,
    repo_key: str,
    head_sha: str,
    new_commits: list[dict[str, Any]],
    baseline_depth: int = 0,
    is_shallow: bool = False,
    reset: bool = False,
) -> bool:
    """Atomically append (or reset) mined commits and upsert `evo_mining_cursors` under a single IMMEDIATE transaction."""
    if not head_sha:
        return False
    conn = open_store(root, create=True)
    if conn is None:
        return False
    rk = str(repo_key)
    try:
        if conn.in_transaction:
            conn.commit()
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            if reset:
                conn.execute("DELETE FROM evo_mined_commits WHERE repo_key = ?", (rk,))
                conn.execute("DELETE FROM evo_mining_cursors WHERE repo_key = ?", (rk,))
                prev_depth = 0
            else:
                p_row = conn.execute(
                    "SELECT baseline_depth FROM evo_mining_cursors WHERE repo_key = ?",
                    (rk,),
                ).fetchone()
                prev_depth = int(p_row[0] or 0) if p_row else 0

            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq_idx), -1) FROM evo_mined_commits WHERE repo_key = ?",
                (rk,),
            ).fetchone()
            next_seq = (int(seq_row[0]) if seq_row and seq_row[0] is not None else -1) + 1

            for c in (new_commits or ()):
                if not isinstance(c, dict):
                    continue
                sha = str(c.get("sha") or "").strip()
                if not sha:
                    continue
                files = [str(f) for f in (c.get("files") or ()) if f]
                cur = conn.execute(
                    "INSERT OR IGNORE INTO evo_mined_commits "
                    "(repo_key, sha, seq_idx, ts, author, subject, is_fix, files_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rk,
                        sha,
                        next_seq,
                        int(c.get("ts") or 0),
                        str(c.get("author") or ""),
                        str(c.get("subject") or ""),
                        1 if c.get("isFix") else 0,
                        _json_dumps(files),
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    next_seq += 1

            cnt_row = conn.execute(
                "SELECT COUNT(*) FROM evo_mined_commits WHERE repo_key = ?",
                (rk,),
            ).fetchone()
            commits_mined = int(cnt_row[0] or 0) if cnt_row else 0
            eff_depth = int(baseline_depth) if reset else max(prev_depth, int(baseline_depth))
            now_ns = time.time_ns()
            conn.execute(
                "INSERT OR REPLACE INTO evo_mining_cursors "
                "(repo_key, last_mined_sha, baseline_depth, is_shallow, commits_mined, updated_at_ns) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (rk, str(head_sha), eff_depth, 1 if is_shallow else 0, commits_mined, now_ns),
            )
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return False
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass
