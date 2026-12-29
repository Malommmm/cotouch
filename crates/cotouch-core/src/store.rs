use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::ffi::OsString;
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::time::UNIX_EPOCH;

use rusqlite::{params, Connection, OpenFlags, TransactionBehavior};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::schema::{Confidence, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance};
use crate::Result;

/// Exact Schema v5 DDL from Spec §5.2.
pub const SCHEMA_V5_DDL: &str = r#"
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_digests (
    file            TEXT PRIMARY KEY,
    mtime_ns        INTEGER NOT NULL,
    size_bytes      INTEGER NOT NULL,
    content_sha256  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    node_id         TEXT PRIMARY KEY,
    file            TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL CHECK (
        kind IN (
            'file', 'endpoint', 'tauri_cmd', 'server_action', 'fe_call', 'type_contract', 'enum_type',
            'mapper_xml', 'gateway_config', 'table', 'cache_key', 'lock_key',
            'event_topic', 'perm_code', 'component', 'store', 'interface_trait', 'macro_call', 'test_case'
        )
    ),
    role            TEXT NOT NULL CHECK (
        role IN (
            'controller', 'service', 'repository', 'mapper_xml', 'entity', 'dto', 'enum_def',
              'fe_page', 'fe_component', 'fe_api', 'fe_store', 'gateway', 'db_table',
            'rpc_proto', 'job_consumer', 'aspect_guard', 'channel_key', 'test_suite', 'shared_util'
        )
    ),
    name            TEXT NOT NULL,
    start_line      INTEGER NOT NULL DEFAULT 0,
    end_line        INTEGER NOT NULL DEFAULT 0,
    platform_tag    TEXT NOT NULL DEFAULT '*',
    provenance      TEXT NOT NULL CHECK (
        provenance IN ('oxc', 'syn', 'treesitter', 'sfc_slicer', 'xml_ast', 'sql_ast', 'gateway_cfg', 'openapi', 'proto', 'sqlx', 'scip', 'git_cochange')
    ),
    confidence      TEXT NOT NULL CHECK (confidence IN ('EXACT', 'INFERRED', 'BLIND_SPOT')),
    meta_json       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_nodes_file ON nodes(file);
CREATE INDEX IF NOT EXISTS idx_nodes_kind_role ON nodes(kind, role);

CREATE TABLE IF NOT EXISTS edges (
    edge_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    src_id          TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    dst_id          TEXT NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
    relation        TEXT NOT NULL CHECK (
        relation IN (
            'CALLS_HTTP', 'REWRITES_ROUTE', 'TAURI_INVOKE', 'CALLS_SERVER_ACTION',
            'IMPLEMENTS_GRPC', 'CALLS_GRPC', 'ACCEPTS_TYPE', 'RETURNS_TYPE',
            'BINDS_XML', 'IMPLEMENTS', 'EMBEDS_STRUCT', 'RE_EXPORTS', 'DISPATCHES_ENUM',
            'READS_TABLE', 'WRITES_TABLE', 'READS_STORE', 'WRITES_STORE',
            'READS_CACHE', 'EVICTS_CACHE', 'LOCKS_KEY', 'PUBLISHES_EVENT',
            'CONSUMES_EVENT', 'GUARDS_AUTH', 'ADVISES_AOP', 'TESTS_TARGET', 'COCHANGES_WITH'
        )
    ),
    confidence      TEXT NOT NULL CHECK (confidence IN ('EXACT', 'INFERRED', 'BLIND_SPOT')),
    evidence        TEXT NOT NULL DEFAULT '',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    UNIQUE(src_id, dst_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id, relation);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id, relation);

CREATE TABLE IF NOT EXISTS page_regions (
    region_id        TEXT PRIMARY KEY,
    file             TEXT NOT NULL,
    region_kind      TEXT NOT NULL CHECK (
        region_kind IN ('page_skeleton', 'ui_modal', 'ui_form', 'ui_table', 'ui_section', 'state_decl', 'handler_fn', 'computed_watch', 'style_block')
    ),
    label            TEXT NOT NULL,
    start_line       INTEGER NOT NULL,
    end_line         INTEGER NOT NULL,
    platform_tag     TEXT NOT NULL DEFAULT '*',
    reads_vars_json  TEXT NOT NULL DEFAULT '[]',
    writes_vars_json TEXT NOT NULL DEFAULT '[]',
    calls_nodes_json TEXT NOT NULL DEFAULT '[]',
    meta_json        TEXT NOT NULL DEFAULT '{}',
    ast_fingerprint  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_regions_file ON page_regions(file, start_line, end_line);

CREATE TABLE IF NOT EXISTS task_checklist (
    session_id      TEXT NOT NULL,
    item_key        TEXT NOT NULL,
    item_kind       TEXT NOT NULL CHECK (
        item_kind IN ('TOUCHED_SOURCE', 'COUPLED_BREAK', 'COUPLED_REMINDER', 'REQ_RULE_ACTIVE', 'PENDING_PEER')
    ),
    target_file     TEXT NOT NULL,
    display_span    TEXT NOT NULL DEFAULT '',
    severity        TEXT NOT NULL CHECK (severity IN ('HIGH', 'MEDIUM')),
    status          TEXT NOT NULL DEFAULT 'BROKEN' CHECK (
        status IN ('TOUCHED', 'SYNCED', 'BROKEN', 'REMINDED', 'PENDING_PEER')
    ),
    source_sha      TEXT NOT NULL DEFAULT '',
    fail_streak     INTEGER NOT NULL DEFAULT 0,
    context_note    TEXT NOT NULL DEFAULT '',
    updated_at      INTEGER NOT NULL,
    PRIMARY KEY (session_id, item_key)
);
CREATE INDEX IF NOT EXISTS idx_checklist_session ON task_checklist(session_id, status);

CREATE TABLE IF NOT EXISTS req_timeline (
    req_id          TEXT NOT NULL,
    version         INTEGER NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('PLANNED', 'ACTIVE', 'SUPERSEDED', 'RETIRED')),
    superseded_by   TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL,
    rule_summary    TEXT NOT NULL,
    change_reason   TEXT NOT NULL DEFAULT '',
    commit_sha      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    PRIMARY KEY (req_id, version)
);
CREATE INDEX IF NOT EXISTS idx_req_status ON req_timeline(status);

CREATE TABLE IF NOT EXISTS req_anchors (
    anchor_id       TEXT PRIMARY KEY,
    req_id          TEXT NOT NULL,
    req_version     INTEGER NOT NULL,
    file            TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    ast_fingerprint TEXT NOT NULL DEFAULT '',
    bind_state      TEXT NOT NULL DEFAULT 'BOUND' CHECK (
        bind_state IN ('BOUND', 'NEEDS_REVIEW', 'RETIRED')
    ),
    updated_at      INTEGER NOT NULL,
    FOREIGN KEY (req_id, req_version) REFERENCES req_timeline(req_id, version) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_anchors_file ON req_anchors(file, bind_state);
CREATE INDEX IF NOT EXISTS idx_anchors_target ON req_anchors(target_id);

CREATE VIRTUAL TABLE IF NOT EXISTS lex_fts USING fts5(
    target_id UNINDEXED,
    file,
    symbols,
    tokens,
    tokenize = 'unicode61'
);
"#;

const FP_PRUNE_DIRS: &[&str] = &["target", "node_modules", "__pycache__"];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FileDigest {
    pub mtime_ns: i64,
    pub size_bytes: u64,
    pub content_sha256: String,
}

impl FileDigest {
    pub fn compute(path: &Path) -> Result<Self> {
        let meta = fs::metadata(path)?;
        let mtime_ns = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos().min(i64::MAX as u128) as i64)
            .unwrap_or(0);
        let bytes = fs::read(path)?;
        let content_sha256 = format!("{:x}", Sha256::digest(&bytes));
        Ok(Self {
            mtime_ns,
            size_bytes: meta.len(),
            content_sha256,
        })
    }
}

pub struct Store {
    conn: Connection,
    db_path: Option<PathBuf>,
}

impl Store {
    pub fn open(repo_root: &Path) -> Result<Self> {
        let db_path = resolve_sqlite_path(repo_root)?;
        let conn = Connection::open(&db_path)?;
        Self::init_conn(conn, Some(db_path))
    }

    pub fn open_readonly_if_exists(repo_root: &Path) -> Result<Option<Self>> {
        let Some(db_path) = locate_sqlite_path(repo_root, false)? else {
            return Ok(None);
        };
        if !db_path.is_file() {
            return Ok(None);
        }
        let mut wal_os = OsString::from(db_path.as_os_str());
        wal_os.push("-wal");
        if fs::metadata(Path::new(&wal_os)).is_ok_and(|m| m.len() > 0) {
            return Ok(None);
        }
        let uri = sqlite_ro_immutable_uri(&db_path);
        let Ok(conn) = Connection::open_with_flags(
            &uri,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI,
        ) else {
            return Ok(None);
        };
        let ver: std::result::Result<String, _> = conn.query_row(
            "SELECT value FROM meta WHERE key = 'schema_version'",
            [],
            |r| r.get(0),
        );
        if ver.ok().as_deref() != Some("5") {
            return Ok(None);
        }
        Ok(Some(Self {
            conn,
            db_path: Some(db_path),
        }))
    }

    pub(crate) fn seed_cache_from(&mut self, src: &Store) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;

        {
            let mut sel = src.conn().prepare("SELECT key, value FROM meta")?;
            let mut ins = tx.prepare(
                "INSERT INTO meta (key, value) VALUES (?1, ?2)
                 ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            )?;
            let rows =
                sel.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?;
            for row in rows {
                let (k, v) = row?;
                ins.execute(params![k, v])?;
            }
        }
        {
            let mut sel = src
                .conn()
                .prepare("SELECT file, mtime_ns, size_bytes, content_sha256 FROM file_digests")?;
            let mut ins = tx.prepare(
                "INSERT INTO file_digests (file, mtime_ns, size_bytes, content_sha256)
                 VALUES (?1, ?2, ?3, ?4)",
            )?;
            let rows = sel.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, i64>(2)?,
                    r.get::<_, String>(3)?,
                ))
            })?;
            for row in rows {
                let (f, m, s, h) = row?;
                ins.execute(params![f, m, s, h])?;
            }
        }
        {
            let mut sel = src.conn().prepare(
                "SELECT node_id, file, kind, role, name, start_line, end_line, platform_tag, provenance, confidence, meta_json FROM nodes",
            )?;
            let mut ins = tx.prepare(
                "INSERT INTO nodes (node_id, file, kind, role, name, start_line, end_line, platform_tag, provenance, confidence, meta_json)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
            )?;
            let rows = sel.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                    r.get::<_, String>(4)?,
                    r.get::<_, i64>(5)?,
                    r.get::<_, i64>(6)?,
                    r.get::<_, String>(7)?,
                    r.get::<_, String>(8)?,
                    r.get::<_, String>(9)?,
                    r.get::<_, String>(10)?,
                ))
            })?;
            for row in rows {
                let (a, b, c, d, e, f, g, h, i, j, k) = row?;
                ins.execute(params![a, b, c, d, e, f, g, h, i, j, k])?;
            }
        }
        {
            let mut sel = src.conn().prepare(
                "SELECT src_id, dst_id, relation, confidence, evidence, meta_json FROM edges",
            )?;
            let mut ins = tx.prepare(
                "INSERT INTO edges (src_id, dst_id, relation, confidence, evidence, meta_json)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            )?;
            let rows = sel.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                    r.get::<_, String>(4)?,
                    r.get::<_, String>(5)?,
                ))
            })?;
            for row in rows {
                let (a, b, c, d, e, f) = row?;
                ins.execute(params![a, b, c, d, e, f])?;
            }
        }
        {
            let mut sel = src.conn().prepare(
                "SELECT region_id, file, region_kind, label, start_line, end_line, platform_tag, reads_vars_json, writes_vars_json, calls_nodes_json, meta_json, ast_fingerprint FROM page_regions",
            )?;
            let mut ins = tx.prepare(
                "INSERT INTO page_regions (region_id, file, region_kind, label, start_line, end_line, platform_tag, reads_vars_json, writes_vars_json, calls_nodes_json, meta_json, ast_fingerprint)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            )?;
            let rows = sel.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                    r.get::<_, i64>(4)?,
                    r.get::<_, i64>(5)?,
                    r.get::<_, String>(6)?,
                    r.get::<_, String>(7)?,
                    r.get::<_, String>(8)?,
                    r.get::<_, String>(9)?,
                    r.get::<_, String>(10)?,
                    r.get::<_, String>(11)?,
                ))
            })?;
            for row in rows {
                let (a, b, c, d, e, f, g, h, i, j, k, l) = row?;
                ins.execute(params![a, b, c, d, e, f, g, h, i, j, k, l])?;
            }
        }
        {
            let mut sel = src
                .conn()
                .prepare("SELECT target_id, file, symbols, tokens FROM lex_fts")?;
            let mut ins = tx.prepare(
                "INSERT INTO lex_fts (target_id, file, symbols, tokens) VALUES (?1, ?2, ?3, ?4)",
            )?;
            let rows = sel.query_map([], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                ))
            })?;
            for row in rows {
                let (a, b, c, d) = row?;
                ins.execute(params![a, b, c, d])?;
            }
        }

        tx.commit()?;
        Ok(())
    }

    pub fn open_in_memory() -> Result<Self> {
        let conn = Connection::open_in_memory()?;
        Self::init_conn(conn, None)
    }

    fn init_conn(conn: Connection, db_path: Option<PathBuf>) -> Result<Self> {
        conn.execute_batch("PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;")?;
        if db_path.is_some() {
            let _ = conn.execute_batch("PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL;");
        }
        conn.execute_batch(SCHEMA_V5_DDL)?;
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', '5')
             ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [],
        )?;
        Ok(Self { conn, db_path })
    }

    pub fn conn(&self) -> &Connection {
        &self.conn
    }

    pub fn db_path(&self) -> Option<&Path> {
        self.db_path.as_deref()
    }

    pub fn sync_incremental(
        &mut self,
        changed_units: &[(String, FileDigest, ExtractedUnit)],
        deleted_files: &[String],
    ) -> Result<()> {
        if changed_units.is_empty() && deleted_files.is_empty() {
            return Ok(());
        }

        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;

        let mut touched_files: BTreeSet<&str> = BTreeSet::new();
        for (file, _, _) in changed_units {
            touched_files.insert(file.as_str());
        }
        for df in deleted_files {
            touched_files.insert(df.as_str());
        }

        // Collect all nodes previously owned by any changed or deleted file before upserting,
        // and relax their stale EXACT lock so touched files re-earn ownership strictly from fresh units
        // while untouched files keep their EXACT ownership guard intact.
        let mut prev_node_ids: BTreeSet<String> = BTreeSet::new();
        {
            let mut stmt = tx.prepare("SELECT node_id FROM nodes WHERE file = ?1")?;
            let mut relax_touched =
                tx.prepare("UPDATE nodes SET confidence = 'INFERRED' WHERE file = ?1")?;
            for file in &touched_files {
                let rows = stmt.query_map(params![file], |row| row.get::<_, String>(0))?;
                for nid in rows {
                    prev_node_ids.insert(nid?);
                }
                relax_touched.execute(params![file])?;
            }
        }

        // Step 2: Upsert all NodeRows across changed_units BEFORE modifying edges so incoming
        // edges from untouched files are never cascade-deleted. Record ONLY nodes whose upsert
        // actually claimed/updated ownership (`affected > 0`).
        let mut accepted_nodes_by_id: BTreeMap<&str, (&str, &NodeRow)> = BTreeMap::new();
        let mut cleared_fts_targets: BTreeSet<&str> = BTreeSet::new();
        {
            let mut upsert_node = tx.prepare(
                "INSERT INTO nodes (
                    node_id, file, kind, role, name, start_line, end_line,
                    platform_tag, provenance, confidence, meta_json
                ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)
                ON CONFLICT(node_id) DO UPDATE SET
                    file = excluded.file,
                    kind = excluded.kind,
                    role = excluded.role,
                    name = excluded.name,
                    start_line = excluded.start_line,
                    end_line = excluded.end_line,
                    platform_tag = excluded.platform_tag,
                    provenance = excluded.provenance,
                    confidence = excluded.confidence,
                    meta_json = excluded.meta_json
                WHERE nodes.file = ''
                   OR nodes.file = excluded.file
                   OR excluded.confidence = 'EXACT'
                   OR nodes.confidence != 'EXACT'",
            )?;

            for (unit_file, _, unit) in changed_units {
                for node in &unit.nodes {
                    let owner_file = if node.file.is_empty() {
                        if node.meta_json.contains("\"unresolved\":true") {
                            ""
                        } else {
                            unit_file.as_str()
                        }
                    } else {
                        node.file.as_str()
                    };
                    let affected = upsert_node.execute(params![
                        node.node_id,
                        owner_file,
                        node.kind,
                        node.role,
                        node.name,
                        node.start_line,
                        node.end_line,
                        node.platform_tag,
                        node.provenance,
                        node.confidence,
                        node.meta_json,
                    ])?;
                    if affected > 0 {
                        cleared_fts_targets.insert(node.node_id.as_str());
                        if owner_file.is_empty() {
                            accepted_nodes_by_id.remove(node.node_id.as_str());
                        } else {
                            accepted_nodes_by_id.insert(node.node_id.as_str(), (owner_file, node));
                        }
                    }
                }
            }
        }

        // Step 3: Delete old outgoing edges originating ONLY from nodes previously owned by
        // touched files or newly claimed by accepted upserts (never untouched owners whose upsert returned 0).
        {
            let mut del_src_edges = tx.prepare("DELETE FROM edges WHERE src_id = ?1")?;
            for nid in &prev_node_ids {
                del_src_edges.execute(params![nid])?;
            }
            for nid in accepted_nodes_by_id.keys() {
                if !prev_node_ids.contains(*nid) {
                    del_src_edges.execute(params![nid])?;
                }
            }

            let mut del_evidenced_edges = tx
                .prepare("DELETE FROM edges WHERE evidence = ?1 OR substr(evidence, 1, ?2) = ?3")?;
            for file in &touched_files {
                let prefix = format!("{file}:");
                let prefix_chars = prefix.chars().count();
                del_evidenced_edges.execute(params![file, prefix_chars, prefix])?;
            }
        }

        // Step 4: Downgrade stale nodes that still have incoming edges from OTHER files to
        // unresolved placeholders; delete stale nodes that have zero remaining edges.
        {
            let mut count_edges =
                tx.prepare("SELECT COUNT(*) FROM edges WHERE dst_id = ?1 OR src_id = ?1")?;
            let mut downgrade_node = tx.prepare(
                "UPDATE nodes
                 SET file = '',
                     start_line = 0,
                     end_line = 0,
                     confidence = 'INFERRED',
                     meta_json = '{\"unresolved\":true}'
                 WHERE node_id = ?1",
            )?;
            let mut delete_node = tx.prepare("DELETE FROM nodes WHERE node_id = ?1")?;

            for stale_id in &prev_node_ids {
                if accepted_nodes_by_id.contains_key(stale_id.as_str()) {
                    continue;
                }
                let remaining: i64 = count_edges.query_row(params![stale_id], |r| r.get(0))?;
                if remaining > 0 {
                    downgrade_node.execute(params![stale_id])?;
                } else {
                    delete_node.execute(params![stale_id])?;
                }
            }
        }

        // Step 5: Insert new EdgeRows, auto-creating unresolved placeholder nodes for missing endpoints.
        {
            let mut ensure_placeholder = tx.prepare(
                "INSERT INTO nodes (
                    node_id, file, kind, role, name, start_line, end_line,
                    platform_tag, provenance, confidence, meta_json
                ) VALUES (?1, '', ?2, ?3, ?4, 0, 0, '*', ?5, ?6, '{\"unresolved\":true}')
                ON CONFLICT(node_id) DO NOTHING",
            )?;
            let mut upsert_edge = tx.prepare(
                "INSERT INTO edges (src_id, dst_id, relation, confidence, evidence, meta_json)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)
                 ON CONFLICT(src_id, dst_id, relation) DO UPDATE SET
                     confidence = excluded.confidence,
                     evidence = excluded.evidence,
                     meta_json = excluded.meta_json",
            )?;

            for (_, _, unit) in changed_units {
                for edge in &unit.edges {
                    for endpoint_id in [&edge.src_id, &edge.dst_id] {
                        let (kind, role) = infer_placeholder_kind_role(endpoint_id);
                        ensure_placeholder.execute(params![
                            endpoint_id,
                            kind,
                            role,
                            placeholder_name(endpoint_id),
                            Provenance::Oxc,
                            Confidence::Inferred,
                        ])?;
                    }
                    upsert_edge.execute(params![
                        edge.src_id,
                        edge.dst_id,
                        edge.relation,
                        edge.confidence,
                        edge.evidence,
                        edge.meta_json,
                    ])?;
                }
            }
        }

        // Step 6: Garbage-collect unreferenced unresolved placeholder nodes.
        tx.execute(
            "DELETE FROM nodes
             WHERE file = ''
               AND (meta_json = '{\"unresolved\":true}' OR json_extract(meta_json, '$.unresolved') = 1)
               AND NOT EXISTS (
                   SELECT 1 FROM edges e WHERE e.src_id = nodes.node_id OR e.dst_id = nodes.node_id
               )",
            [],
        )?;

        // Step 7: Replace page_regions, lex_fts, and file_digests for touched files and transferred target_ids.
        {
            let mut del_regions = tx.prepare("DELETE FROM page_regions WHERE file = ?1")?;
            let mut del_fts_by_file = tx.prepare("DELETE FROM lex_fts WHERE file = ?1")?;
            for file in &touched_files {
                del_regions.execute(params![file])?;
                del_fts_by_file.execute(params![file])?;
            }

            let mut del_fts_by_target = tx.prepare("DELETE FROM lex_fts WHERE target_id = ?1")?;
            for stale_id in &prev_node_ids {
                del_fts_by_target.execute(params![stale_id])?;
            }
            for target_id in &cleared_fts_targets {
                if !prev_node_ids.contains(*target_id) {
                    del_fts_by_target.execute(params![target_id])?;
                }
            }

            let mut del_digest = tx.prepare("DELETE FROM file_digests WHERE file = ?1")?;
            for df in deleted_files {
                del_digest.execute(params![df])?;
            }

            let mut upsert_digest = tx.prepare(
                "INSERT INTO file_digests (file, mtime_ns, size_bytes, content_sha256)
                 VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT(file) DO UPDATE SET
                     mtime_ns = excluded.mtime_ns,
                     size_bytes = excluded.size_bytes,
                     content_sha256 = excluded.content_sha256",
            )?;
            let mut upsert_region = tx.prepare(
                "INSERT INTO page_regions (
                    region_id, file, region_kind, label, start_line, end_line,
                    platform_tag, reads_vars_json, writes_vars_json, calls_nodes_json,
                    meta_json, ast_fingerprint
                ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)
                ON CONFLICT(region_id) DO UPDATE SET
                    file = excluded.file,
                    region_kind = excluded.region_kind,
                    label = excluded.label,
                    start_line = excluded.start_line,
                    end_line = excluded.end_line,
                    platform_tag = excluded.platform_tag,
                    reads_vars_json = excluded.reads_vars_json,
                    writes_vars_json = excluded.writes_vars_json,
                    calls_nodes_json = excluded.calls_nodes_json,
                    meta_json = excluded.meta_json,
                    ast_fingerprint = excluded.ast_fingerprint",
            )?;
            let mut insert_fts = tx.prepare(
                "INSERT INTO lex_fts (target_id, file, symbols, tokens) VALUES (?1, ?2, ?3, ?4)",
            )?;

            for (owner_file, node) in accepted_nodes_by_id.values() {
                let symbols = format!("{} {}", node.name, node.node_id);
                let tokens = expand_fts_tokens(&[&node.name, &node.node_id, &node.meta_json]);
                insert_fts.execute(params![node.node_id, owner_file, symbols, tokens])?;
            }

            for (unit_file, digest, unit) in changed_units {
                upsert_digest.execute(params![
                    unit_file,
                    digest.mtime_ns,
                    digest.size_bytes,
                    digest.content_sha256,
                ])?;

                for region in &unit.regions {
                    let owner_file = if region.file.is_empty() {
                        unit_file.as_str()
                    } else {
                        region.file.as_str()
                    };
                    del_fts_by_target.execute(params![region.region_id])?;
                    upsert_region.execute(params![
                        region.region_id,
                        owner_file,
                        region.region_kind,
                        region.label,
                        region.start_line,
                        region.end_line,
                        region.platform_tag,
                        region.reads_vars_json,
                        region.writes_vars_json,
                        region.calls_nodes_json,
                        region.meta_json,
                        region.ast_fingerprint,
                    ])?;

                    let symbols = format!("{} {}", region.label, region.region_id);
                    let tokens = expand_fts_tokens(&[
                        &region.label,
                        &region.region_id,
                        &region.reads_vars_json,
                        &region.writes_vars_json,
                        &region.calls_nodes_json,
                        &region.meta_json,
                    ]);
                    insert_fts.execute(params![region.region_id, owner_file, symbols, tokens])?;
                }
            }
        }

        tx.commit()?;
        Ok(())
    }
}

fn resolve_sqlite_path(repo_root: &Path) -> Result<PathBuf> {
    locate_sqlite_path(repo_root, true)?
        .ok_or_else(|| crate::CotouchError::Message("failed to resolve sqlite path".into()))
}

fn locate_sqlite_path(repo_root: &Path, create_parent_dirs: bool) -> Result<Option<PathBuf>> {
    let dot_git = repo_root.join(".git");
    if dot_git.is_dir() {
        return Ok(Some(dot_git.join("cotouch.sqlite")));
    }
    if dot_git.is_file() {
        let raw = fs::read(&dot_git)?;
        let content = String::from_utf8_lossy(&raw);
        if let Some(line) = content.lines().find(|l| !l.trim().is_empty()) {
            if let Some(rest) = line.trim().strip_prefix("gitdir:") {
                let gitdir_str = rest.trim();
                if !gitdir_str.is_empty() {
                    let gitdir_path = Path::new(gitdir_str);
                    let resolved = if gitdir_path.is_absolute() {
                        gitdir_path.to_path_buf()
                    } else {
                        repo_root.join(gitdir_path)
                    };
                    if resolved.is_dir() {
                        return Ok(Some(resolved.join("cotouch.sqlite")));
                    }
                }
            }
        }
    }

    let base_dir = match std::env::var_os("COTOUCH_LEDGER_DIR") {
        Some(dir) if !dir.is_empty() => PathBuf::from(dir).join("sqlite-cache"),
        _ => std::env::temp_dir().join("cotouch-cache"),
    };
    let canonical = fs::canonicalize(repo_root).unwrap_or_else(|_| repo_root.to_path_buf());
    let repo_hash = format!(
        "{:x}",
        Sha256::digest(canonical.to_string_lossy().as_bytes())
    );
    let cache_dir = base_dir.join(&repo_hash);
    if create_parent_dirs {
        fs::create_dir_all(&cache_dir)?;
    } else if !cache_dir.is_dir() {
        return Ok(None);
    }
    Ok(Some(cache_dir.join("cotouch.sqlite")))
}

fn sqlite_ro_immutable_uri(db_path: &Path) -> String {
    let abs = fs::canonicalize(db_path).unwrap_or_else(|_| db_path.to_path_buf());
    let raw = abs.to_string_lossy();
    let stripped = raw
        .strip_prefix(r"\\?\UNC\")
        .map(|r| format!(r"\\{r}"))
        .or_else(|| raw.strip_prefix(r"\\?\").map(String::from))
        .unwrap_or_else(|| raw.into_owned());
    let slashed = stripped.replace('\\', "/");
    let mut encoded = String::with_capacity(slashed.len() + 32);
    encoded.push_str("file:");
    if !slashed.starts_with('/') {
        encoded.push_str("///");
    } else {
        encoded.push_str("//");
    }
    for byte in slashed.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~' | b'/' | b':') {
            encoded.push(byte as char);
        } else {
            encoded.push_str(&format!("%{byte:02X}"));
        }
    }
    encoded.push_str("?mode=ro&immutable=1");
    encoded
}

fn infer_placeholder_kind_role(node_id: &str) -> (NodeKind, NodeRole) {
    let prefix = node_id.split_once(':').map(|(p, _)| p).unwrap_or("");
    match prefix {
        "api" | "endpoint" => (NodeKind::Endpoint, NodeRole::Controller),
        "tauri_cmd" => (NodeKind::TauriCmd, NodeRole::Controller),
        "server_action" => (NodeKind::ServerAction, NodeRole::Controller),
        "fe_call" => (NodeKind::FeCall, NodeRole::FeApi),
        "table" => (NodeKind::Table, NodeRole::DbTable),
        "store" => (NodeKind::Store, NodeRole::FeStore),
        "type" | "dto" => (NodeKind::TypeContract, NodeRole::Dto),
        "enum" => (NodeKind::EnumType, NodeRole::EnumDef),
        "component" => (NodeKind::Component, NodeRole::FeComponent),
        "mapper_xml" => (NodeKind::MapperXml, NodeRole::MapperXml),
        "gateway" => (NodeKind::GatewayConfig, NodeRole::Gateway),
        "cache" => (NodeKind::CacheKey, NodeRole::ChannelKey),
        "lock" => (NodeKind::LockKey, NodeRole::ChannelKey),
        "event" | "topic" => (NodeKind::EventTopic, NodeRole::ChannelKey),
        "perm" => (NodeKind::PermCode, NodeRole::AspectGuard),
        "test" => (NodeKind::TestCase, NodeRole::TestSuite),
        _ => (NodeKind::File, NodeRole::SharedUtil),
    }
}

fn placeholder_name(node_id: &str) -> &str {
    match node_id.split_once(':') {
        Some((_, rest)) if !rest.is_empty() => rest,
        _ => node_id,
    }
}

fn expand_fts_tokens(parts: &[&str]) -> String {
    let mut out = String::new();
    for part in parts {
        if part.is_empty() {
            continue;
        }
        if !out.is_empty() {
            out.push(' ');
        }
        out.push_str(part);

        // Split camelCase / PascalCase transitions so unicode61 indexes individual identifier words.
        let mut word = String::new();
        let mut prev_lower = false;
        for ch in part.chars() {
            if ch.is_ascii_alphanumeric() {
                let is_upper = ch.is_ascii_uppercase();
                if prev_lower && is_upper && !word.is_empty() {
                    out.push(' ');
                    out.push_str(&word);
                    word.clear();
                }
                word.push(ch);
                prev_lower = ch.is_ascii_lowercase();
            } else {
                if !word.is_empty() {
                    out.push(' ');
                    out.push_str(&word);
                    word.clear();
                }
                prev_lower = false;
            }
        }
        if !word.is_empty() {
            out.push(' ');
            out.push_str(&word);
        }
    }
    out
}

/// Frozen `Fingerprint Spec v1` implementation matching `engine/cotouch/fingerprint_vectors.json` byte-for-byte.
pub fn fingerprint_v1(
    root: &Path,
    walk_base: &str,
    extensions: &[String],
) -> Result<(Vec<String>, String)> {
    let allowed_exts: HashSet<String> = extensions
        .iter()
        .map(|ext| {
            let lower = ext.to_lowercase();
            if lower.is_empty() || lower.starts_with('.') {
                lower
            } else {
                format!(".{lower}")
            }
        })
        .collect();

    let trimmed_base = walk_base.trim_matches('/');
    let start_dir = if trimmed_base.is_empty() {
        root.to_path_buf()
    } else {
        root.join(trimmed_base)
    };

    let mut rels = Vec::new();
    if start_dir.is_dir() {
        collect_fp_files(root, &start_dir, &allowed_exts, &mut rels)?;
    }

    // UTF-8 byte ordering on valid Rust `String`s is mathematically identical to Unicode code point order.
    rels.sort();
    rels.dedup();

    let mut outer = Sha256::new();
    for rel in &rels {
        let digest = file_digest_v1(&root.join(rel))?;
        outer.update(rel.as_bytes());
        outer.update(b"\0");
        outer.update(digest.as_bytes());
        outer.update(b"\n");
    }
    let fp = format!("{:x}", outer.finalize());
    Ok((rels, fp))
}

fn collect_fp_files(
    root: &Path,
    dir: &Path,
    allowed_exts: &HashSet<String>,
    out: &mut Vec<String>,
) -> Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        let file_type = entry.file_type()?;
        let name = entry.file_name();
        let Some(name_str) = name.to_str() else {
            continue;
        };
        if name_str.starts_with('.') {
            continue;
        }
        if file_type.is_dir() {
            if FP_PRUNE_DIRS.contains(&name_str) {
                continue;
            }
            collect_fp_files(root, &path, allowed_exts, out)?;
        } else if file_type.is_file() {
            if name_str.starts_with("~$") {
                continue;
            }
            let Some(rel_posix) = to_rel_posix(root, &path) else {
                continue;
            };
            if fp_skip(&rel_posix) {
                continue;
            }
            let ext = lower_extension(&rel_posix);
            if allowed_exts.contains(&ext) {
                out.push(rel_posix);
            }
        }
    }
    Ok(())
}

fn to_rel_posix(root: &Path, path: &Path) -> Option<String> {
    let rel = path.strip_prefix(root).ok()?;
    let mut parts = Vec::new();
    for comp in rel.components() {
        match comp {
            Component::Normal(seg) => parts.push(seg.to_str()?),
            _ => return None,
        }
    }
    Some(parts.join("/"))
}

fn fp_skip(rel_posix: &str) -> bool {
    let parts: Vec<&str> = rel_posix.split('/').collect();
    let Some(last) = parts.last() else {
        return true;
    };
    if last.starts_with("~$") {
        return true;
    }
    if parts.iter().any(|seg| seg.starts_with('.')) {
        return true;
    }
    parts[..parts.len().saturating_sub(1)]
        .iter()
        .any(|seg| FP_PRUNE_DIRS.contains(seg))
}

fn lower_extension(rel_posix: &str) -> String {
    let name = rel_posix.rsplit('/').next().unwrap_or(rel_posix);
    match name.rsplit_once('.') {
        Some((_, ext)) => format!(".{}", ext.to_lowercase()),
        None => String::new(),
    }
}

fn file_digest_v1(path: &Path) -> Result<String> {
    let raw = fs::read(path)?;
    let is_docx = path
        .file_name()
        .and_then(|n| n.to_str())
        .map(|n| n.to_ascii_lowercase().ends_with(".docx"))
        .unwrap_or(false);

    if is_docx || !raw.windows(2).any(|w| w == b"\r\n") {
        return Ok(format!("{:x}", Sha256::digest(&raw)));
    }

    let mut normalized = Vec::with_capacity(raw.len());
    let mut i = 0;
    while i < raw.len() {
        if i + 1 < raw.len() && raw[i] == b'\r' && raw[i + 1] == b'\n' {
            normalized.push(b'\n');
            i += 2;
        } else {
            normalized.push(raw[i]);
            i += 1;
        }
    }
    Ok(format!("{:x}", Sha256::digest(&normalized)))
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;
    use std::fs;
    use std::path::Path;

    use rusqlite::params;
    use serde::Deserialize;

    use super::*;
    use crate::schema::{
        AnchorBindState, ChecklistKind, ChecklistSeverity, ChecklistStatus, Confidence,
        EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, PageRegionRow, Provenance, RegionKind,
        ReqStatus,
    };

    #[derive(Debug, Deserialize)]
    struct VectorSpecFile {
        algo: String,
        cases: Vec<VectorCase>,
    }

    #[derive(Debug, Deserialize)]
    #[serde(rename_all = "camelCase")]
    struct VectorCase {
        name: String,
        files: BTreeMap<String, String>,
        walk_base: String,
        extensions: Vec<String>,
        expected_rels: Vec<String>,
        expected_fingerprint: String,
    }

    #[test]
    fn test_schema_v5_rejects_unregistered_role_and_supports_page_skeleton() {
        let store = Store::open_in_memory().unwrap();

        let fk_enabled: i64 = store
            .conn()
            .query_row("PRAGMA foreign_keys", [], |row| row.get(0))
            .unwrap();
        assert_eq!(fk_enabled, 1, "PRAGMA foreign_keys must be ON");

        let bad_module = store.conn().execute(
            "INSERT INTO nodes (node_id, kind, role, name, provenance, confidence) VALUES ('n1', 'file', 'module', 'X', 'oxc', 'EXACT')",
            [],
        );
        assert!(
            bad_module.is_err(),
            "legacy invalid role 'module' must be rejected by SQLite CHECK"
        );

        let bad_fe_module = store.conn().execute(
            "INSERT INTO nodes (node_id, kind, role, name, provenance, confidence) VALUES ('n2', 'component', 'fe_module', 'X', 'oxc', 'EXACT')",
            [],
        );
        assert!(
            bad_fe_module.is_err(),
            "legacy invalid role 'fe_module' must be rejected by SQLite CHECK"
        );

        let bad_region = store.conn().execute(
            "INSERT INTO page_regions (region_id, file, region_kind, label, start_line, end_line, ast_fingerprint) VALUES ('r_bad', 'a.vue', 'unknown_block', 'Bad', 1, 5, '00')",
            [],
        );
        assert!(
            bad_region.is_err(),
            "unregistered region_kind must be rejected by SQLite CHECK"
        );

        store
            .conn()
            .execute(
                "INSERT INTO page_regions (region_id, file, region_kind, label, start_line, end_line, ast_fingerprint)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                params![
                    "src/views/OrderPage.vue::#skeleton",
                    "src/views/OrderPage.vue",
                    RegionKind::PageSkeleton,
                    "Full-Page Skeleton",
                    1usize,
                    3200usize,
                    "0123456789abcdef0123456789abcdef"
                ],
            )
            .expect("page_skeleton region_kind must be accepted");

        store
            .conn()
            .execute(
                "INSERT INTO task_checklist (session_id, item_key, item_kind, target_file, severity, status, updated_at)
                 VALUES ('s1', 'k1', ?1, 'src/a.ts', ?2, ?3, 1700000000)",
                params![
                    ChecklistKind::CoupledBreak,
                    ChecklistSeverity::High,
                    ChecklistStatus::Broken
                ],
            )
            .expect("task_checklist CHECK literals must match");

        store
            .conn()
            .execute(
                "INSERT INTO req_timeline (req_id, version, status, title, rule_summary, created_at)
                 VALUES ('REQ-ORDER-11', 1, ?1, 'Coupon stacking', 'Disallow coupon with flash sale', '2026-12-28T00:00:00Z')",
                params![ReqStatus::Active],
            )
            .expect("req_timeline CHECK literals must match");

        store
            .conn()
            .execute(
                "INSERT INTO req_anchors (anchor_id, req_id, req_version, file, target_id, bind_state, updated_at)
                 VALUES ('anc-1', 'REQ-ORDER-11', 1, 'src/views/OrderPage.vue', 'src/views/OrderPage.vue::modal#coupon', ?1, 1700000000)",
                params![AnchorBindState::Bound],
            )
            .expect("req_anchors FK and CHECK literals must match");

        // Verify every single Rust enum variant across all 11 Schema v5 enums is accepted by SQLite CHECK.
        assert_eq!(NodeKind::ALL.len(), 19);
        assert_eq!(NodeRole::ALL.len(), 19);
        assert_eq!(Provenance::ALL.len(), 12);
        assert_eq!(Confidence::ALL.len(), 3);
        assert_eq!(EdgeRelation::ALL.len(), 26);
        assert_eq!(RegionKind::ALL.len(), 9);
        assert_eq!(ChecklistKind::ALL.len(), 5);
        assert_eq!(ChecklistSeverity::ALL.len(), 2);
        assert_eq!(ChecklistStatus::ALL.len(), 5);
        assert_eq!(ReqStatus::ALL.len(), 4);
        assert_eq!(AnchorBindState::ALL.len(), 3);

        for (idx, kind) in NodeKind::ALL.iter().enumerate() {
            let role = NodeRole::ALL[idx % NodeRole::ALL.len()];
            let prov = Provenance::ALL[idx % Provenance::ALL.len()];
            let conf = Confidence::ALL[idx % Confidence::ALL.len()];
            store
                .conn()
                .execute(
                    "INSERT INTO nodes (node_id, kind, role, name, provenance, confidence)
                     VALUES (?1, ?2, ?3, 'N', ?4, ?5)",
                    params![format!("enum_k_{idx}"), kind, role, prov, conf],
                )
                .unwrap();
        }
        for (idx, rel) in EdgeRelation::ALL.iter().enumerate() {
            store
                .conn()
                .execute(
                    "INSERT INTO edges (src_id, dst_id, relation, confidence)
                     VALUES ('enum_k_0', 'enum_k_1', ?1, ?2)",
                    params![rel, Confidence::ALL[idx % Confidence::ALL.len()]],
                )
                .unwrap();
        }
        for (idx, rkind) in RegionKind::ALL.iter().enumerate() {
            store
                .conn()
                .execute(
                    "INSERT INTO page_regions (region_id, file, region_kind, label, start_line, end_line, ast_fingerprint)
                     VALUES (?1, 'a.vue', ?2, 'L', 1, 2, '0123456789abcdef0123456789abcdef')",
                    params![format!("enum_r_{idx}"), rkind],
                )
                .unwrap();
        }
        for (idx, ckind) in ChecklistKind::ALL.iter().enumerate() {
            store
                .conn()
                .execute(
                    "INSERT INTO task_checklist (session_id, item_key, item_kind, target_file, severity, status, updated_at)
                     VALUES ('s_enum', ?1, ?2, 'a.ts', ?3, ?4, 1)",
                    params![
                        format!("ck_{idx}"),
                        ckind,
                        ChecklistSeverity::ALL[idx % ChecklistSeverity::ALL.len()],
                        ChecklistStatus::ALL[idx % ChecklistStatus::ALL.len()],
                    ],
                )
                .unwrap();
        }
        for (idx, rstatus) in ReqStatus::ALL.iter().enumerate() {
            store
                .conn()
                .execute(
                    "INSERT INTO req_timeline (req_id, version, status, title, rule_summary, created_at)
                     VALUES ('REQ-ENUM', ?1, ?2, 'T', 'S', '2026-12-28T00:00:00Z')",
                    params![(idx + 1) as i64, rstatus],
                )
                .unwrap();
        }
        for (idx, bstate) in AnchorBindState::ALL.iter().enumerate() {
            store
                .conn()
                .execute(
                    "INSERT INTO req_anchors (anchor_id, req_id, req_version, file, target_id, bind_state, updated_at)
                     VALUES (?1, 'REQ-ENUM', 1, 'a.vue', 't', ?2, 1)",
                    params![format!("anc_enum_{idx}"), bstate],
                )
                .unwrap();
        }

        // Verify Ruling R2: Store::open path resolution across .git dir, .git gitdir file, and non-git dir.
        let git_repo = tempfile::tempdir().unwrap();
        fs::create_dir_all(git_repo.path().join(".git")).unwrap();
        let s_git = Store::open(git_repo.path()).unwrap();
        assert_eq!(
            s_git.db_path().unwrap(),
            git_repo.path().join(".git/cotouch.sqlite")
        );

        let wt_parent = tempfile::tempdir().unwrap();
        let real_gitdir = wt_parent.path().join("real-git-worktree");
        let wt_repo = wt_parent.path().join("worktree-checkout");
        fs::create_dir_all(&real_gitdir).unwrap();
        fs::create_dir_all(&wt_repo).unwrap();
        fs::write(
            wt_repo.path_buf().join(".git"),
            "gitdir: ../real-git-worktree\n",
        )
        .unwrap();
        let s_wt = Store::open(&wt_repo).unwrap();
        assert!(real_gitdir.join("cotouch.sqlite").is_file());
        assert!(!wt_repo.join("cotouch.sqlite").exists());
        drop(s_wt);

        let non_git = tempfile::tempdir().unwrap();
        let s_nongit = Store::open(non_git.path()).unwrap();
        assert!(
            s_nongit.db_path().unwrap().is_file(),
            "non-git Store::open must create sqlite DB in external cache"
        );
        let entries_in_nongit: Vec<_> = fs::read_dir(non_git.path()).unwrap().collect();
        assert!(
            entries_in_nongit.is_empty(),
            "Store::open on non-git repo must leave 0 dirty files in repo_root"
        );
    }

    trait PathExt {
        fn path_buf(&self) -> PathBuf;
    }

    impl PathExt for Path {
        fn path_buf(&self) -> PathBuf {
            self.to_path_buf()
        }
    }

    #[test]
    fn test_fingerprint_v1_matches_all_three_frozen_vectors() {
        let vectors_path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../engine/cotouch/fingerprint_vectors.json");
        let raw = fs::read_to_string(&vectors_path)
            .expect("engine/cotouch/fingerprint_vectors.json must be readable");
        let spec: VectorSpecFile = serde_json::from_str(&raw).unwrap();
        assert_eq!(spec.algo, "v1");
        assert_eq!(spec.cases.len(), 3);

        for case in &spec.cases {
            let tmp = tempfile::tempdir().unwrap();
            for (rel, content) in &case.files {
                let target = tmp.path().join(rel);
                if let Some(parent) = target.parent() {
                    fs::create_dir_all(parent).unwrap();
                }
                fs::write(&target, content.as_bytes()).unwrap();
            }

            let (rels, fp) = fingerprint_v1(tmp.path(), &case.walk_base, &case.extensions).unwrap();
            assert_eq!(
                rels, case.expected_rels,
                "expectedRels mismatch in case '{}'",
                case.name
            );
            assert_eq!(
                fp, case.expected_fingerprint,
                "expectedFingerprint mismatch in case '{}'",
                case.name
            );
        }
    }

    #[test]
    fn test_sync_incremental_preserves_cross_file_and_orphan_edges_and_updates_fts() {
        let mut store = Store::open_in_memory().unwrap();

        let fe_file = "src/views/OrderWorkbench.vue".to_string();
        let fe_digest = FileDigest {
            mtime_ns: 100,
            size_bytes: 512,
            content_sha256: "aa11".to_string(),
        };
        let fe_unit = ExtractedUnit {
            nodes: vec![NodeRow {
                node_id: "fe_call:src/views/OrderWorkbench.vue:submitOrder".to_string(),
                file: fe_file.clone(),
                kind: NodeKind::FeCall,
                role: NodeRole::FeApi,
                name: "submitOrder".to_string(),
                start_line: 40,
                end_line: 55,
                platform_tag: "*".to_string(),
                provenance: Provenance::Oxc,
                confidence: Confidence::Exact,
                meta_json: "{\"args\":[\"userId\",\"payMethod\"]}".to_string(),
            }],
            edges: vec![
                EdgeRow {
                    src_id: "fe_call:src/views/OrderWorkbench.vue:submitOrder".to_string(),
                    dst_id: "tauri_cmd:submit_order".to_string(),
                    relation: EdgeRelation::TauriInvoke,
                    confidence: Confidence::Exact,
                    evidence: "src/views/OrderWorkbench.vue:44".to_string(),
                    meta_json: "{}".to_string(),
                },
                EdgeRow {
                    src_id: "fe_call:src/views/OrderWorkbench.vue:submitOrder".to_string(),
                    dst_id: "api:POST:/api/orders/legacy-orphan".to_string(),
                    relation: EdgeRelation::CallsHttp,
                    confidence: Confidence::Exact,
                    evidence: "src/views/OrderWorkbench.vue:48".to_string(),
                    meta_json: "{}".to_string(),
                },
            ],
            regions: vec![PageRegionRow {
                region_id: "src/views/OrderWorkbench.vue::modal#coupon".to_string(),
                file: fe_file.clone(),
                region_kind: RegionKind::UiModal,
                label: "订单优惠券抵扣弹窗".to_string(),
                start_line: 120,
                end_line: 185,
                platform_tag: "*".to_string(),
                reads_vars_json: "[\"couponCode\"]".to_string(),
                writes_vars_json: "[\"couponCode\"]".to_string(),
                calls_nodes_json: "[\"tauri_cmd:submit_order\"]".to_string(),
                meta_json: "{}".to_string(),
                ast_fingerprint: "deadbeefcafebabe0123456789abcdef".to_string(),
            }],
        };

        // 1. Sync frontend first before backend exists: orphan/forward targets must auto-create unresolved placeholders.
        store
            .sync_incremental(&[(fe_file.clone(), fe_digest, fe_unit)], &[])
            .expect("frontend sync with forward/orphan edges must succeed under FK=ON");

        let (placeholder_file, placeholder_kind, placeholder_conf): (String, NodeKind, Confidence) =
            store
                .conn()
                .query_row(
                    "SELECT file, kind, confidence FROM nodes WHERE node_id = 'tauri_cmd:submit_order'",
                    [],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                )
                .unwrap();
        assert_eq!(placeholder_file, "");
        assert_eq!(placeholder_kind, NodeKind::TauriCmd);
        assert_eq!(placeholder_conf, Confidence::Inferred);

        let fts_hits: i64 = store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM lex_fts WHERE lex_fts MATCH '\"订单优惠券抵扣弹窗\"'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(fts_hits, 1, "lex_fts must index region Chinese labels");

        // 2. Sync backend file defining `tauri_cmd:submit_order`: must upgrade node in-place without cascade-deleting frontend edge.
        let be_file = "src-tauri/src/commands.rs".to_string();
        let make_be_unit = |start_line: usize| ExtractedUnit {
            nodes: vec![NodeRow {
                node_id: "tauri_cmd:submit_order".to_string(),
                file: be_file.clone(),
                kind: NodeKind::TauriCmd,
                role: NodeRole::Controller,
                name: "submit_order".to_string(),
                start_line,
                end_line: start_line + 18,
                platform_tag: "*".to_string(),
                provenance: Provenance::Syn,
                confidence: Confidence::Exact,
                meta_json: "{\"wireArgs\":[\"payMethod\",\"userId\"]}".to_string(),
            }],
            edges: vec![EdgeRow {
                src_id: "tauri_cmd:submit_order".to_string(),
                dst_id: "table:orders".to_string(),
                relation: EdgeRelation::WritesTable,
                confidence: Confidence::Exact,
                evidence: "src-tauri/src/commands.rs:20".to_string(),
                meta_json: "{}".to_string(),
            }],
            regions: vec![],
        };

        store
            .sync_incremental(
                &[(
                    be_file.clone(),
                    FileDigest {
                        mtime_ns: 200,
                        size_bytes: 340,
                        content_sha256: "bb22".to_string(),
                    },
                    make_be_unit(10),
                )],
                &[],
            )
            .unwrap();

        // 3. Re-sync backend file again (line shift) to prove incoming edge from untouched frontend survives re-sync!
        store
            .sync_incremental(
                &[(
                    be_file.clone(),
                    FileDigest {
                        mtime_ns: 300,
                        size_bytes: 360,
                        content_sha256: "cc33".to_string(),
                    },
                    make_be_unit(28),
                )],
                &[],
            )
            .unwrap();

        let (real_file, real_line, real_conf): (String, usize, Confidence) = store
            .conn()
            .query_row(
                "SELECT file, start_line, confidence FROM nodes WHERE node_id = 'tauri_cmd:submit_order'",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .unwrap();
        assert_eq!(real_file, be_file);
        assert_eq!(real_line, 28);
        assert_eq!(real_conf, Confidence::Exact);

        let incoming_invoke_edges: i64 = store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM edges WHERE dst_id = 'tauri_cmd:submit_order' AND relation = 'TAURI_INVOKE'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(
            incoming_invoke_edges, 1,
            "incoming TAURI_INVOKE edge from untouched frontend must survive backend re-sync"
        );

        // 4. Delete backend file: `tauri_cmd:submit_order` still has incoming edge from frontend, so it must downgrade to unresolved placeholder!
        store
            .sync_incremental(&[], std::slice::from_ref(&be_file))
            .unwrap();

        let (downgraded_file, downgraded_conf): (String, Confidence) = store
            .conn()
            .query_row(
                "SELECT file, confidence FROM nodes WHERE node_id = 'tauri_cmd:submit_order'",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .unwrap();
        assert_eq!(downgraded_file, "");
        assert_eq!(downgraded_conf, Confidence::Inferred);

        let surviving_orphan_edge: i64 = store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM edges WHERE dst_id = 'tauri_cmd:submit_order'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(
            surviving_orphan_edge, 1,
            "orphan frontend edge must survive backend file deletion for run_check"
        );

        let gc_table_nodes: i64 = store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM nodes WHERE node_id = 'table:orders'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(
            gc_table_nodes, 0,
            "unreferenced placeholder table:orders must be garbage-collected when backend is deleted"
        );

        // 5. Delete frontend file: all remaining nodes, placeholders, edges, regions, digests, and FTS rows must clean up to 0.
        store
            .sync_incremental(&[], std::slice::from_ref(&fe_file))
            .unwrap();

        for table in ["nodes", "edges", "page_regions", "file_digests", "lex_fts"] {
            let count: i64 = store
                .conn()
                .query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |r| r.get(0))
                .unwrap();
            assert_eq!(
                count, 0,
                "table '{table}' must be empty after deleting all files"
            );
        }
    }

    #[test]
    fn test_sync_incremental_shared_node_id_ownership_guards_edges_and_lex_fts() {
        let mut store = Store::open_in_memory().unwrap();

        // 1. File B owns `table:orders` with EXACT confidence and an outgoing edge.
        let file_b = "migrations/001_orders.sql".to_string();
        let unit_b = ExtractedUnit {
            nodes: vec![
                NodeRow {
                    node_id: "table:orders".to_string(),
                    file: file_b.clone(),
                    kind: NodeKind::Table,
                    role: NodeRole::DbTable,
                    name: "orders_exact_schema".to_string(),
                    start_line: 1,
                    end_line: 20,
                    platform_tag: "*".to_string(),
                    provenance: Provenance::SqlAst,
                    confidence: Confidence::Exact,
                    meta_json: "{\"cols\":[\"id\",\"total_cents\"]}".to_string(),
                },
                NodeRow {
                    node_id: "type:OrderRecord".to_string(),
                    file: file_b.clone(),
                    kind: NodeKind::TypeContract,
                    role: NodeRole::Entity,
                    name: "OrderRecord".to_string(),
                    start_line: 1,
                    end_line: 20,
                    platform_tag: "*".to_string(),
                    provenance: Provenance::SqlAst,
                    confidence: Confidence::Exact,
                    meta_json: "{}".to_string(),
                },
            ],
            edges: vec![EdgeRow {
                src_id: "table:orders".to_string(),
                dst_id: "type:OrderRecord".to_string(),
                relation: EdgeRelation::ReturnsType,
                confidence: Confidence::Exact,
                evidence: "migrations/001_orders.sql:5".to_string(),
                meta_json: "{}".to_string(),
            }],
            regions: vec![],
        };
        store
            .sync_incremental(
                &[(
                    file_b.clone(),
                    FileDigest {
                        mtime_ns: 10,
                        size_bytes: 100,
                        content_sha256: "b1".to_string(),
                    },
                    unit_b,
                )],
                &[],
            )
            .unwrap();

        // 2. Changed File A emits an INFERRED NodeRow for `table:orders` while File B is untouched.
        //    File B's EXACT node, File B's outgoing edge from `table:orders`, and single FTS row must survive!
        let file_a = "src/repo/report_hint.ts".to_string();
        let unit_a = ExtractedUnit {
            nodes: vec![NodeRow {
                node_id: "table:orders".to_string(),
                file: file_a.clone(),
                kind: NodeKind::Table,
                role: NodeRole::DbTable,
                name: "orders_inferred_hint".to_string(),
                start_line: 8,
                end_line: 9,
                platform_tag: "*".to_string(),
                provenance: Provenance::Oxc,
                confidence: Confidence::Inferred,
                meta_json: "{}".to_string(),
            }],
            edges: vec![],
            regions: vec![],
        };
        store
            .sync_incremental(
                &[(
                    file_a,
                    FileDigest {
                        mtime_ns: 20,
                        size_bytes: 80,
                        content_sha256: "a1".to_string(),
                    },
                    unit_a,
                )],
                &[],
            )
            .unwrap();

        let (owner_after_inferred, conf_after_inferred): (String, Confidence) = store
            .conn()
            .query_row(
                "SELECT file, confidence FROM nodes WHERE node_id = 'table:orders'",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .unwrap();
        assert_eq!(owner_after_inferred, file_b);
        assert_eq!(conf_after_inferred, Confidence::Exact);

        let b_outgoing_edges: i64 = store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM edges WHERE src_id = 'table:orders' AND dst_id = 'type:OrderRecord'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(
            b_outgoing_edges, 1,
            "untouched File B's outgoing edge must NOT be deleted when File A's INFERRED upsert is rejected"
        );

        let fts_rows_for_orders: Vec<String> = {
            let mut stmt = store
                .conn()
                .prepare("SELECT file FROM lex_fts WHERE target_id = 'table:orders'")
                .unwrap();
            stmt.query_map([], |r| r.get::<_, String>(0))
                .unwrap()
                .map(|r| r.unwrap())
                .collect()
        };
        assert_eq!(
            fts_rows_for_orders,
            vec![file_b],
            "rejected INFERRED node upsert must not insert a duplicate lex_fts row under File A"
        );

        // 3. Reverse case: File C owns `api:POST:/api/refund` with INFERRED, then File D claims it with EXACT
        //    while File C is untouched -> ownership transfers to File D and File C's old lex_fts row is cleaned up.
        let file_c = "src/legacy/client_guess.ts".to_string();
        let unit_c = ExtractedUnit {
            nodes: vec![NodeRow {
                node_id: "api:POST:/api/refund".to_string(),
                file: file_c.clone(),
                kind: NodeKind::Endpoint,
                role: NodeRole::Controller,
                name: "refund_guess_c".to_string(),
                start_line: 3,
                end_line: 4,
                platform_tag: "*".to_string(),
                provenance: Provenance::Oxc,
                confidence: Confidence::Inferred,
                meta_json: "{}".to_string(),
            }],
            edges: vec![],
            regions: vec![],
        };
        store
            .sync_incremental(
                &[(
                    file_c,
                    FileDigest {
                        mtime_ns: 30,
                        size_bytes: 60,
                        content_sha256: "c1".to_string(),
                    },
                    unit_c,
                )],
                &[],
            )
            .unwrap();

        let file_d = "src-tauri/src/refund_api.rs".to_string();
        let unit_d = ExtractedUnit {
            nodes: vec![NodeRow {
                node_id: "api:POST:/api/refund".to_string(),
                file: file_d.clone(),
                kind: NodeKind::Endpoint,
                role: NodeRole::Controller,
                name: "refund_exact_d".to_string(),
                start_line: 12,
                end_line: 30,
                platform_tag: "*".to_string(),
                provenance: Provenance::Syn,
                confidence: Confidence::Exact,
                meta_json: "{}".to_string(),
            }],
            edges: vec![],
            regions: vec![],
        };
        store
            .sync_incremental(
                &[(
                    file_d.clone(),
                    FileDigest {
                        mtime_ns: 40,
                        size_bytes: 120,
                        content_sha256: "d1".to_string(),
                    },
                    unit_d,
                )],
                &[],
            )
            .unwrap();

        let fts_rows_for_refund: Vec<String> = {
            let mut stmt = store
                .conn()
                .prepare("SELECT file FROM lex_fts WHERE target_id = 'api:POST:/api/refund'")
                .unwrap();
            stmt.query_map([], |r| r.get::<_, String>(0))
                .unwrap()
                .map(|r| r.unwrap())
                .collect()
        };
        assert_eq!(
            fts_rows_for_refund,
            vec![file_d],
            "transferring node ownership to File D must remove untouched File C's stale lex_fts row"
        );
    }

    #[test]
    fn test_sync_incremental_uses_immediate_transaction_honoring_busy_timeout() {
        use std::sync::{Arc, Barrier};
        use std::thread;

        let repo = tempfile::tempdir().unwrap();
        fs::create_dir_all(repo.path().join(".git")).unwrap();
        // Initialize schema once before concurrent writers start.
        drop(Store::open(repo.path()).unwrap());

        let worker_count = 4usize;
        let writes_per_worker = 8usize;
        let barrier = Arc::new(Barrier::new(worker_count));
        let mut handles = Vec::new();

        for worker_id in 0..worker_count {
            let repo_path = repo.path().to_path_buf();
            let barrier = Arc::clone(&barrier);
            handles.push(thread::spawn(move || {
                let mut store = Store::open(&repo_path).unwrap();
                barrier.wait();
                for step in 0..writes_per_worker {
                    let rel = format!("src/worker_{worker_id}/mod_{step}.ts");
                    let unit = ExtractedUnit {
                        nodes: vec![NodeRow {
                            node_id: format!("file:{rel}"),
                            file: rel.clone(),
                            kind: NodeKind::File,
                            role: NodeRole::SharedUtil,
                            name: format!("mod_{step}"),
                            start_line: 1,
                            end_line: 10,
                            platform_tag: "*".to_string(),
                            provenance: Provenance::Oxc,
                            confidence: Confidence::Exact,
                            meta_json: "{}".to_string(),
                        }],
                        edges: vec![],
                        regions: vec![],
                    };
                    store
                        .sync_incremental(
                            &[(
                                rel,
                                FileDigest {
                                    mtime_ns: (step + 1) as i64,
                                    size_bytes: 64,
                                    content_sha256: format!("{worker_id}_{step}"),
                                },
                                unit,
                            )],
                            &[],
                        )
                        .expect("concurrent sync_incremental must wait on busy_timeout via IMMEDIATE tx without SQLITE_BUSY");
                }
            }));
        }

        for h in handles {
            h.join().unwrap();
        }

        let verify_store = Store::open(repo.path()).unwrap();
        let digest_count: i64 = verify_store
            .conn()
            .query_row("SELECT COUNT(*) FROM file_digests", [], |r| r.get(0))
            .unwrap();
        assert_eq!(digest_count, (worker_count * writes_per_worker) as i64);
    }

    #[test]
    fn test_store_open_broken_gitdir_file_never_creates_parent_dirs_and_falls_back_to_cache() {
        let sandbox = tempfile::tempdir().unwrap();
        let repo_root = sandbox.path().join("broken-worktree-checkout");
        let escaped_outside = sandbox.path().join("escaped-nonexistent-gitdir");
        fs::create_dir_all(&repo_root).unwrap();
        fs::write(
            repo_root.join(".git"),
            "gitdir: ../escaped-nonexistent-gitdir\n",
        )
        .unwrap();

        let store = Store::open(&repo_root).unwrap();
        assert!(
            !escaped_outside.exists(),
            "Store::open must NEVER create missing gitdir directories outside repo_root"
        );
        assert!(
            !repo_root.join("cotouch.sqlite").exists(),
            "Store::open must not pollute broken worktree root with cotouch.sqlite"
        );
        let db_path = store.db_path().unwrap();
        assert!(
            db_path.is_file() && !db_path.starts_with(sandbox.path()),
            "broken gitdir must fall back cleanly to external cache directory"
        );
    }

    #[test]
    fn test_open_readonly_if_exists_never_writes_wal_shm_and_checks_schema_version() {
        let ws = tempfile::tempdir().unwrap();
        let repo = ws.path().join("ro-repo");
        fs::create_dir_all(repo.join(".git")).unwrap();

        assert!(
            Store::open_readonly_if_exists(&repo).unwrap().is_none(),
            "missing cotouch.sqlite must return Ok(None) without creating db"
        );
        assert!(!repo.join(".git/cotouch.sqlite").exists());
        assert!(!repo.join(".git/cotouch.sqlite-wal").exists());
        assert!(!repo.join(".git/cotouch.sqlite-shm").exists());

        // Create schema v5 DB and close so no -wal/-shm remains after checkpoint.
        {
            let store = Store::open(&repo).unwrap();
            store
                .conn()
                .execute("INSERT INTO meta (key, value) VALUES ('probe', 'ok')", [])
                .unwrap();
            let _ = store
                .conn()
                .execute_batch("PRAGMA wal_checkpoint(TRUNCATE);");
        }
        for sidecar in ["cotouch.sqlite-wal", "cotouch.sqlite-shm"] {
            let p = repo.join(".git").join(sidecar);
            if p.exists() {
                fs::remove_file(p).unwrap();
            }
        }

        let ro = Store::open_readonly_if_exists(&repo)
            .unwrap()
            .expect("schema v5 db must open read-only");
        let val: String = ro
            .conn()
            .query_row("SELECT value FROM meta WHERE key = 'probe'", [], |r| {
                r.get(0)
            })
            .unwrap();
        assert_eq!(val, "ok");
        assert!(!repo.join(".git/cotouch.sqlite-wal").exists());
        assert!(!repo.join(".git/cotouch.sqlite-shm").exists());
        drop(ro);

        // Downgrade schema_version to '4' -> open_readonly_if_exists must return Ok(None).
        {
            let store = Store::open(&repo).unwrap();
            store
                .conn()
                .execute(
                    "UPDATE meta SET value = '4' WHERE key = 'schema_version'",
                    [],
                )
                .unwrap();
        }
        assert!(Store::open_readonly_if_exists(&repo).unwrap().is_none());

        // Non-git repo without cache db must return Ok(None) and leave 0 files.
        let non_git = ws.path().join("non-git-empty");
        fs::create_dir_all(&non_git).unwrap();
        assert!(Store::open_readonly_if_exists(&non_git).unwrap().is_none());
        assert_eq!(fs::read_dir(&non_git).unwrap().count(), 0);
    }

    #[test]
    fn test_open_readonly_if_exists_skips_nonempty_wal_without_touching_sidecars() {
        let ws = tempfile::tempdir().unwrap();
        let repo = ws.path().join("wal-repo");
        fs::create_dir_all(repo.join(".git")).unwrap();
        fs::create_dir_all(repo.join("src")).unwrap();
        fs::write(repo.join("src/index.ts"), "export const v = 1;\n").unwrap();

        let wal_path = repo.join(".git/cotouch.sqlite-wal");
        let shm_path = repo.join(".git/cotouch.sqlite-shm");

        // 1. Live uncheckpointed WAL writer keeps non-empty `-wal` and `-shm` on disk.
        let writer = Store::open(&repo).unwrap();
        writer
            .conn()
            .execute(
                "INSERT INTO meta (key, value) VALUES ('wal_probe', 'active')",
                [],
            )
            .unwrap();
        let wal_bytes_live = fs::read(&wal_path).expect("live WAL file must exist");
        assert!(!wal_bytes_live.is_empty(), "live WAL must be non-empty");
        let shm_bytes_live = fs::read(&shm_path).expect("live SHM file must exist");

        assert!(
            Store::open_readonly_if_exists(&repo).unwrap().is_none(),
            "non-empty active WAL must return Ok(None) instead of locking or mutating -shm"
        );
        assert_eq!(fs::read(&wal_path).unwrap(), wal_bytes_live);
        assert_eq!(fs::read(&shm_path).unwrap(), shm_bytes_live);

        // `index_workspace_readonly` must fall back cleanly to cold in-memory indexing.
        let ro_live = crate::index_workspace_readonly(&repo, &[]).unwrap();
        let indexed_live: i64 = ro_live
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM nodes WHERE file = 'src/index.ts'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert!(indexed_live >= 1);
        assert_eq!(fs::read(&wal_path).unwrap(), wal_bytes_live);
        assert_eq!(fs::read(&shm_path).unwrap(), shm_bytes_live);
        drop(ro_live);
        drop(writer);

        // 2. Post-crash non-empty `-wal` with missing `-shm`: must NOT create `-shm` or alter `-wal`.
        let fake_wal = b"uncheckpointed-wal-bytes";
        fs::write(&wal_path, fake_wal).unwrap();
        if shm_path.exists() {
            fs::remove_file(&shm_path).unwrap();
        }
        assert!(Store::open_readonly_if_exists(&repo).unwrap().is_none());
        assert!(
            !shm_path.exists(),
            "open_readonly_if_exists must not create -shm when -wal is non-empty"
        );
        assert_eq!(fs::read(&wal_path).unwrap(), fake_wal);

        let ro_crashed = crate::index_workspace_readonly(&repo, &[]).unwrap();
        let indexed_crashed: i64 = ro_crashed
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM nodes WHERE file = 'src/index.ts'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert!(indexed_crashed >= 1);
        assert!(
            !shm_path.exists(),
            "index_workspace_readonly must not create -shm when -wal is non-empty"
        );
        assert_eq!(fs::read(&wal_path).unwrap(), fake_wal);
    }
}
