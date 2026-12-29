use crate::extractors::{
    ingest_rust_sqlx_and_passive_contracts, is_minified, normalize_disk_path, rel_under_root,
    uniapp::{apply_platform_tags, UniAppPagesExtractor},
    GatewayRewriteChain, GoWebExtractor, LanguageExtractor, NextJsExtractor, PyFastApiExtractor,
    RepoContext, RustTauriExtractor, SvelteRegionExtractor, TsContractsExtractor, TsModuleResolver,
    TsOrmQueryExtractor, VueTsxRegionExtractor,
};
use crate::indexer_m2::{
    compute_gw_config_fingerprint, is_go_file, is_gw_config_file, is_jvm_file,
    is_mapper_xml_candidate, is_py_file, is_sql_file, merge_changed_units_by_qfile,
    merge_gateway_units, merge_unit_into, run_m2_repo_pipeline, RepoM2Inputs,
};
use crate::schema::{Confidence, EdgeRelation, ExtractedUnit, Provenance};
use crate::timeline::{rebind_anchors_by_fingerprint, sync_external_timeline_to_store};
use crate::{CotouchError, FileDigest, Result, Store};
use rusqlite::{params, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    fs,
    path::{Component, Path, PathBuf},
    process::Command,
    sync::Arc,
    time::UNIX_EPOCH,
};

pub const INDEXER_PRUNE_DIRS: &[&str] = &[
    "unpackage",
    "uni_modules",
    "nativeplugins",
    "node_modules",
    "target",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
];
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FileRoute {
    VueTsx,
    Svelte,
    UniPages,
    TsJs,
    Rust,
    Passive,
    Jvm,
    Xml,
    Sql,
    Go,
    Python,
    Prisma,
    GatewayCfg,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
struct RosePair {
    src: String,
    dst: String,
    support: usize,
    confidence: f64,
}

pub fn index_workspace(root: &Path, peers: &[(String, PathBuf)]) -> Result<Store> {
    let mut store = Store::open(root)?;
    index_into_store(&mut store, root, peers)?;
    Ok(store)
}
pub fn index_workspace_readonly(root: &Path, peers: &[(String, PathBuf)]) -> Result<Store> {
    let mut store = Store::open_in_memory()?;
    if let Ok(Some(disk_store)) = Store::open_readonly_if_exists(root) {
        let seeded = store.seed_cache_from(&disk_store);
        drop(disk_store);
        if seeded.is_err() {
            store = Store::open_in_memory()?;
        }
    }
    index_into_store(&mut store, root, peers)?;
    Ok(store)
}

pub fn index_into_store(store: &mut Store, root: &Path, peers: &[(String, PathBuf)]) -> Result<()> {
    let norm_root = normalize_disk_path(root);
    if !norm_root.is_dir() {
        return Err(CotouchError::Message(format!(
            "workspace root is not a directory: {}",
            root.display()
        )));
    }
    let (mut repos, mut seen_aliases) = (vec![(String::new(), norm_root.clone())], HashSet::new());
    for (alias, peer_path) in peers {
        let clean = alias.trim();
        if clean.is_empty() || clean.contains(['/', '\\', ':']) {
            return Err(CotouchError::Message(format!(
                "invalid peer alias '{alias}'"
            )));
        }
        if !seen_aliases.insert(clean.to_string()) {
            continue;
        }
        let norm_peer = normalize_disk_path(peer_path);
        if !norm_peer.is_dir() {
            return Err(CotouchError::Message(format!(
                "peer '{clean}' is not a directory: {}",
                peer_path.display()
            )));
        }
        repos.push((clean.to_string(), norm_peer));
    }
    let active_peers: Vec<(&str, String)> = repos
        .iter()
        .skip(1)
        .map(|(a, p)| (a.as_str(), p.to_string_lossy().into_owned()))
        .collect();
    store.conn().execute("INSERT INTO meta (key, value) VALUES ('active_peers_json', ?1) ON CONFLICT(key) DO UPDATE SET value = excluded.value", params![serde_json::to_string(&active_peers)?])?;

    let (existing_digests, backend_owned_ids) = (
        load_existing_digests(store)?,
        load_backend_owned_contract_ids(store)?,
    );
    let cur_gw_fp = compute_gw_config_fingerprint(&repos);
    let prev_gw_fp: Option<String> = store
        .conn()
        .query_row("SELECT value FROM meta WHERE key = 'gw_cfg_fp'", [], |r| {
            r.get(0)
        })
        .ok();
    let force_gw = prev_gw_fp.as_deref() != Some(cur_gw_fp.as_str());
    let (mut seen_qfiles, mut mtime_updates, mut changed_units) =
        (HashSet::new(), Vec::new(), Vec::new());
    let mut repo_m2: Vec<(String, PathBuf, RepoM2Inputs)> = Vec::new();
    for (alias, repo_dir) in &repos {
        let m2_in = scan_single_repo(
            store,
            alias,
            repo_dir,
            &existing_digests,
            &mut seen_qfiles,
            &mut mtime_updates,
            &mut changed_units,
        )?;
        repo_m2.push((alias.clone(), repo_dir.clone(), m2_in));
    }
    let deleted_files: Vec<String> = existing_digests
        .keys()
        .filter(|qf| !seen_qfiles.contains(*qf))
        .cloned()
        .collect();
    for (alias, _, m2_in) in &mut repo_m2 {
        if !m2_in.m2_dirty {
            let pref = (!alias.is_empty()).then(|| format!("{alias}:"));
            m2_in.m2_dirty = deleted_files.iter().any(|qf| {
                pref.as_deref()
                    .map_or_else(|| !qf.contains(':'), |p| qf.starts_with(p))
                    && crate::indexer_m2::is_m2_workspace_file(strip_alias(qf))
            });
        }
    }
    let need_gw = force_gw || repo_m2.iter().any(|(_, _, m)| m.m2_dirty && m.has_jvm);
    let mut sql_table_overrides = HashSet::new();
    if need_gw {
        let (gw_chain, gw_units) = GatewayRewriteChain::discover(&repos)?;
        for (alias, repo_dir, m2_in) in &repo_m2 {
            if m2_in.m2_dirty || (force_gw && m2_in.has_jvm) {
                let ctx = RepoContext::new(alias, repo_dir);
                run_m2_repo_pipeline(
                    &ctx,
                    m2_in,
                    &gw_chain,
                    &mut changed_units,
                    &mut sql_table_overrides,
                )?;
            }
        }
        merge_gateway_units(
            &repos,
            &gw_chain,
            gw_units,
            force_gw,
            &mut changed_units,
            &mut |_, repo_dir| {
                Ok(TsContractsExtractor::new(Arc::new(
                    TsModuleResolver::discover(repo_dir)?,
                )))
            },
        )?;
        if force_gw {
            store.conn().execute(
                "INSERT INTO meta (key, value) VALUES ('gw_cfg_fp', ?1) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                params![cur_gw_fp],
            )?;
        }
    } else {
        let empty_gw = GatewayRewriteChain::default();
        for (alias, repo_dir, m2_in) in &repo_m2 {
            if m2_in.m2_dirty {
                let ctx = RepoContext::new(alias, repo_dir);
                run_m2_repo_pipeline(
                    &ctx,
                    m2_in,
                    &empty_gw,
                    &mut changed_units,
                    &mut sql_table_overrides,
                )?;
            }
        }
    }

    if !mtime_updates.is_empty() {
        let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
        {
            let mut stmt = tx.prepare(
                "UPDATE file_digests SET mtime_ns = ?1, size_bytes = ?2 WHERE file = ?3",
            )?;
            for (qf, mtime_ns, sz) in &mtime_updates {
                stmt.execute(params![mtime_ns, *sz as i64, qf])?;
            }
        }
        tx.commit()?;
    }

    let active_files: HashSet<String> = changed_units
        .iter()
        .map(|(_, qf, _, _)| qf.clone())
        .chain(deleted_files.iter().cloned())
        .collect();
    let prepared: Vec<(u8, String, FileDigest, ExtractedUnit)> = changed_units
        .into_iter()
        .map(|(tier, qf, digest, mut unit)| {
            if tier == 0 {
                namespace_fe_unit(&mut unit);
                unit.nodes.retain(|n| {
                    backend_owned_ids
                        .get(&n.node_id)
                        .is_none_or(|owner| active_files.contains(owner))
                });
            }
            (tier, qf, digest, unit)
        })
        .collect();
    let sync_batch = merge_changed_units_by_qfile(prepared, &sql_table_overrides);

    let mutated = !sync_batch.is_empty() || !deleted_files.is_empty();
    store.sync_incremental(&sync_batch, &deleted_files)?;
    sync_external_timeline_to_store(&norm_root, store)?;
    for (qf, _, _) in &sync_batch {
        let _ = rebind_anchors_by_fingerprint(store, qf)?;
    }
    mark_missing_anchors_needs_review(store, &repos, &deleted_files)?;
    mine_rose_cochanges(&norm_root, store, mutated)
}

fn rewrite_fe_type_id(id: &str) -> Option<String> {
    if let Some(rest) = id.strip_prefix("type:").filter(|r| !r.starts_with("fe:")) {
        Some(format!("type:fe:{rest}"))
    } else {
        id.strip_prefix("enum:")
            .filter(|r| !r.starts_with("fe:"))
            .map(|rest| format!("enum:fe:{rest}"))
    }
}

fn namespace_fe_unit(unit: &mut ExtractedUnit) {
    for n in &mut unit.nodes {
        if let Some(nid) = rewrite_fe_type_id(&n.node_id) {
            n.node_id = nid;
        }
    }
    for e in &mut unit.edges {
        if let Some(s) = rewrite_fe_type_id(&e.src_id) {
            e.src_id = s;
        }
        if let Some(d) = rewrite_fe_type_id(&e.dst_id) {
            e.dst_id = d;
        }
    }
    for r in &mut unit.regions {
        if r.calls_nodes_json.contains("\"type:") || r.calls_nodes_json.contains("\"enum:") {
            if let Ok(calls) = serde_json::from_str::<Vec<String>>(&r.calls_nodes_json) {
                let mapped: Vec<String> = calls
                    .into_iter()
                    .map(|c| rewrite_fe_type_id(&c).unwrap_or(c))
                    .collect();
                if let Ok(s) = serde_json::to_string(&mapped) {
                    r.calls_nodes_json = s;
                }
            }
        }
    }
}

fn mark_missing_anchors_needs_review(
    store: &Store,
    repos: &[(String, PathBuf)],
    deleted_files: &[String],
) -> Result<()> {
    let del_set: HashSet<&str> = deleted_files.iter().map(String::as_str).collect();
    let rows: Vec<(String, String)> = store.conn().prepare(
        "SELECT a.anchor_id, a.file FROM req_anchors a JOIN req_timeline t ON t.req_id = a.req_id AND t.version = a.req_version WHERE a.bind_state NOT IN ('RETIRED', 'NEEDS_REVIEW') AND t.status != 'PLANNED'",
    )?.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<_, _>>()?;
    for (anc_id, qfile) in rows {
        let (alias, rel) = match qfile.split_once(':') {
            Some((a, r)) if a.len() > 1 && !a.contains(['/', '\\']) => (a, r),
            _ => ("", qfile.as_str()),
        };
        let on_disk = !del_set.contains(qfile.as_str())
            && !Path::new(rel)
                .components()
                .any(|c| matches!(c, Component::ParentDir))
            && repos
                .iter()
                .find(|(ra, _)| ra == alias)
                .is_some_and(|(_, dir)| dir.join(rel).is_file());
        if !on_disk {
            store.conn().execute(
                "UPDATE req_anchors SET bind_state = 'NEEDS_REVIEW' WHERE anchor_id = ?1",
                params![anc_id],
            )?;
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn scan_single_repo(
    store: &Store,
    alias: &str,
    repo_dir: &Path,
    existing: &HashMap<String, FileDigest>,
    seen_qfiles: &mut HashSet<String>,
    mtime_updates: &mut Vec<(String, i64, u64)>,
    changed_units: &mut Vec<(u8, String, FileDigest, ExtractedUnit)>,
) -> Result<RepoM2Inputs> {
    let ctx = RepoContext::new(alias, repo_dir);
    let mut disk_files = Vec::new();
    walk_repo_root_only(repo_dir, repo_dir, &mut disk_files)?;
    disk_files.sort_by(|a, b| a.0.cmp(&b.0));

    let (cfg_key, cur_cfg_fp) = (
        format!("ts_cfg_fp:{alias}"),
        compute_ts_config_fingerprint(repo_dir),
    );
    let prev_cfg_fp: Option<String> = store
        .conn()
        .query_row(
            "SELECT value FROM meta WHERE key = ?1",
            params![cfg_key],
            |r| r.get(0),
        )
        .ok();
    let force_ts = prev_cfg_fp.as_deref() != Some(cur_cfg_fp.as_str());

    let known_actions = load_known_server_actions(store);
    let mut ts_pipe: Option<(
        VueTsxRegionExtractor,
        Arc<TsContractsExtractor>,
        NextJsExtractor,
    )> = None;
    let rust_ext = RustTauriExtractor::new();
    let go_ext = GoWebExtractor;
    let py_ext = PyFastApiExtractor;
    let orm_ext = TsOrmQueryExtractor;
    let (mut passive_files, mut passive_changed) = (Vec::new(), false);
    let mut m2 = RepoM2Inputs::new();

    for (rel, full_path, route) in disk_files {
        let qfile = ctx.qualify_file(&rel);
        seen_qfiles.insert(qfile.clone());
        let meta = fs::metadata(&full_path)?;
        let mtime_ns = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos().min(i64::MAX as u128) as i64)
            .unwrap_or(0);
        let size_bytes = meta.len();
        let needs_ts = force_ts
            && matches!(
                route,
                FileRoute::VueTsx | FileRoute::Svelte | FileRoute::TsJs
            );
        let is_mig_sql = is_migration_sql(&rel);

        if !needs_ts {
            if let Some(prev) = existing
                .get(&qfile)
                .filter(|p| p.mtime_ns == mtime_ns && p.size_bytes == size_bytes)
            {
                if route == FileRoute::Passive {
                    passive_files.push((qfile.clone(), prev.clone()));
                }
                match route {
                    FileRoute::Jvm => {
                        m2.has_jvm = true;
                        m2.jvm_files.push((rel, full_path, prev.clone()));
                    }
                    FileRoute::Xml => m2.xml_files.push((rel, full_path, prev.clone())),
                    FileRoute::Sql => m2.sql_files.push((rel, full_path, prev.clone())),
                    _ => {}
                }
                continue;
            }
        }
        let raw_bytes = fs::read(&full_path)?;
        let digest = FileDigest {
            mtime_ns,
            size_bytes,
            content_sha256: format!("{:x}", Sha256::digest(&raw_bytes)),
        };
        if !needs_ts
            && existing
                .get(&qfile)
                .is_some_and(|p| p.content_sha256 == digest.content_sha256)
        {
            mtime_updates.push((qfile.clone(), mtime_ns, size_bytes));
            if route == FileRoute::Passive {
                passive_files.push((qfile.clone(), digest.clone()));
            }
            match route {
                FileRoute::Jvm => {
                    m2.has_jvm = true;
                    m2.jvm_files.push((rel, full_path, digest));
                }
                FileRoute::Xml => m2.xml_files.push((rel, full_path, digest)),
                FileRoute::Sql => m2.sql_files.push((rel, full_path, digest)),
                _ => {}
            }
            continue;
        }
        if route == FileRoute::Passive {
            passive_changed = true;
            passive_files.push((qfile, digest));
            continue;
        }
        if is_mig_sql {
            passive_changed = true;
        }
        match route {
            FileRoute::Jvm => {
                m2.has_jvm = true;
                m2.m2_dirty = true;
                m2.jvm_files.push((rel, full_path, digest));
                continue;
            }
            FileRoute::Xml => {
                m2.m2_dirty = true;
                m2.xml_files.push((rel, full_path, digest));
                continue;
            }
            FileRoute::Sql => {
                m2.m2_dirty = true;
                m2.sql_files.push((rel, full_path, digest));
                continue;
            }
            FileRoute::GatewayCfg => {
                changed_units.push((2u8, qfile, digest, ExtractedUnit::default()));
                continue;
            }
            _ => {}
        }
        let src = String::from_utf8_lossy(&raw_bytes);
        let (tier, unit) = match route {
            FileRoute::VueTsx => {
                let pipe = ensure_ts_pipeline(repo_dir, &mut ts_pipe, &known_actions)?;
                let mut u = pipe.0.extract(&ctx, &rel, &src)?;
                if !rel.to_ascii_lowercase().ends_with(".vue") {
                    merge_unit_into(&mut u, pipe.2.extract(&ctx, &rel, &src)?);
                    merge_unit_into(&mut u, orm_ext.extract(&ctx, &rel, &src)?);
                    apply_platform_tags(&src, &mut u);
                }
                (0u8, u)
            }
            FileRoute::Svelte => {
                let pipe = ensure_ts_pipeline(repo_dir, &mut ts_pipe, &known_actions)?;
                let svelte_ext = SvelteRegionExtractor::new(Arc::clone(&pipe.1));
                (0u8, svelte_ext.extract(&ctx, &rel, &src)?)
            }
            FileRoute::UniPages => (0u8, UniAppPagesExtractor.extract(&ctx, &rel, &src)?),
            FileRoute::TsJs => {
                let pipe = ensure_ts_pipeline(repo_dir, &mut ts_pipe, &known_actions)?;
                let mut u = pipe.1.extract(&ctx, &rel, &src)?;
                merge_unit_into(&mut u, pipe.2.extract(&ctx, &rel, &src)?);
                merge_unit_into(&mut u, orm_ext.extract(&ctx, &rel, &src)?);
                apply_platform_tags(&src, &mut u);
                (0u8, u)
            }
            FileRoute::Prisma => (1u8, orm_ext.extract(&ctx, &rel, &src)?),
            FileRoute::Rust => (1u8, rust_ext.extract(&ctx, &rel, &src)?),
            FileRoute::Go => (1u8, go_ext.extract(&ctx, &rel, &src)?),
            FileRoute::Python => (1u8, py_ext.extract(&ctx, &rel, &src)?),
            _ => unreachable!(),
        };
        changed_units.push((tier, qfile, digest, unit));
    }

    if !passive_changed {
        let pref = (!alias.is_empty()).then(|| format!("{alias}:"));
        passive_changed = existing.keys().any(|qf| {
            let clean = strip_alias(qf);
            pref.as_deref()
                .map_or_else(|| !qf.contains(':'), |p| qf.starts_with(p))
                && !seen_qfiles.contains(qf)
                && (matches!(classify_file_route(clean), Some(FileRoute::Passive))
                    || is_migration_sql(clean))
        });
    }
    if passive_changed && !passive_files.is_empty() {
        let passive_all = ingest_rust_sqlx_and_passive_contracts(&ctx)?;
        let mut by_file: BTreeMap<String, (FileDigest, ExtractedUnit)> = passive_files
            .into_iter()
            .map(|(qf, dg)| (qf, (dg, ExtractedUnit::default())))
            .collect();
        for node in passive_all.nodes {
            // Single authoritative owner: sql_ddl.rs (via indexer_m2) owns all `table:*` nodes.
            if node.kind == crate::schema::NodeKind::Table {
                continue;
            }
            if let Some((_, u)) = by_file.get_mut(&node.file) {
                u.nodes.push(node);
            }
        }
        for edge in passive_all.edges {
            let ef = edge
                .evidence
                .rsplit_once(':')
                .map_or(edge.evidence.as_str(), |(f, _)| f);
            if let Some((_, u)) = by_file.get_mut(ef) {
                u.edges.push(edge);
            }
        }
        for (qf, (dg, u)) in by_file {
            changed_units.push((1u8, qf, dg, u));
        }
    }
    if force_ts {
        store.conn().execute(
            "INSERT INTO meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            params![cfg_key, cur_cfg_fp],
        )?;
    }
    Ok(m2)
}

fn is_migration_sql(rel: &str) -> bool {
    let l = rel.replace('\\', "/").to_ascii_lowercase();
    l.ends_with(".sql") && !l.ends_with(".down.sql") && l.split('/').any(|s| s == "migrations")
}

fn load_known_server_actions(store: &Store) -> HashSet<String> {
    store
        .conn()
        .prepare("SELECT node_id FROM nodes WHERE kind = 'server_action' AND file != ''")
        .and_then(|mut s| {
            let rows = s.query_map([], |r| r.get::<_, String>(0))?;
            rows.collect::<std::result::Result<HashSet<_>, _>>()
        })
        .unwrap_or_default()
}

fn ensure_ts_pipeline<'a>(
    repo_dir: &Path,
    slot: &'a mut Option<(
        VueTsxRegionExtractor,
        Arc<TsContractsExtractor>,
        NextJsExtractor,
    )>,
    known_actions: &HashSet<String>,
) -> Result<&'a (
    VueTsxRegionExtractor,
    Arc<TsContractsExtractor>,
    NextJsExtractor,
)> {
    if slot.is_none() {
        let resolver = Arc::new(TsModuleResolver::discover(repo_dir)?);
        let ts_ext = Arc::new(TsContractsExtractor::new(Arc::clone(&resolver)));
        let next_ext = NextJsExtractor::with_known_actions(resolver, known_actions.clone());
        *slot = Some((
            VueTsxRegionExtractor::new(Arc::clone(&ts_ext)),
            ts_ext,
            next_ext,
        ));
    }
    Ok(slot.as_ref().unwrap())
}

fn walk_repo_root_only(
    norm_root: &Path,
    dir: &Path,
    out: &mut Vec<(String, PathBuf, FileRoute)>,
) -> Result<()> {
    for entry in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fname) = (entry.file_type(), entry.file_name()) else {
            continue;
        };
        let Some(ns) = fname.to_str().filter(|s| {
            !ft.is_symlink() && !INDEXER_PRUNE_DIRS.contains(s) && !s.starts_with("~$")
        }) else {
            continue;
        };
        let path = entry.path();
        if ft.is_dir() && (ns == ".sqlx" || !ns.starts_with('.')) {
            let sub = normalize_disk_path(&path);
            if sub == norm_root || rel_under_root(&sub, norm_root).is_some() {
                walk_repo_root_only(norm_root, &sub, out)?;
            }
        } else if ft.is_file() && !ns.starts_with('.') && !is_minified(ns) {
            let nf = normalize_disk_path(&path);
            if let Some(rel) = rel_under_root(&nf, norm_root).filter(|r| !is_pruned_rel_path(r)) {
                if let Some(route) = classify_file_route(&rel) {
                    out.push((rel, nf, route));
                }
            }
        }
    }
    Ok(())
}

pub(crate) fn is_pruned_rel_path(rel: &str) -> bool {
    let norm = rel.trim().replace('\\', "/");
    let clean = norm.strip_prefix("./").unwrap_or(&norm).trim_matches('/');
    if clean.is_empty() || is_minified(clean) {
        return true;
    }
    let segs: Vec<&str> = clean.split('/').collect();
    segs.last()
        .is_some_and(|f| f.starts_with("~$") || f.starts_with('.'))
        || segs.iter().enumerate().any(|(i, s)| {
            INDEXER_PRUNE_DIRS.contains(s)
                || (i + 1 < segs.len() && s.starts_with('.') && *s != ".sqlx")
        })
}

fn classify_file_route(rel: &str) -> Option<FileRoute> {
    if is_pruned_rel_path(rel) {
        return None;
    }
    let l = rel.to_ascii_lowercase();
    let f = l.rsplit('/').next().unwrap_or(&l);
    if [".vue", ".tsx", ".jsx"].iter().any(|e| l.ends_with(e)) {
        Some(FileRoute::VueTsx)
    } else if l.ends_with(".svelte") {
        Some(FileRoute::Svelte)
    } else if f == "pages.json" {
        Some(FileRoute::UniPages)
    } else if [".d.ts", ".ts", ".js", ".mts", ".mjs", ".cts", ".cjs"]
        .iter()
        .any(|e| l.ends_with(e))
    {
        Some(FileRoute::TsJs)
    } else if l.ends_with(".prisma") {
        Some(FileRoute::Prisma)
    } else if l.ends_with(".rs") {
        Some(FileRoute::Rust)
    } else if is_jvm_file(rel) {
        Some(FileRoute::Jvm)
    } else if is_go_file(rel) {
        Some(FileRoute::Go)
    } else if is_py_file(rel) {
        Some(FileRoute::Python)
    } else if is_sql_file(rel) {
        Some(FileRoute::Sql)
    } else if is_mapper_xml_candidate(rel) {
        Some(FileRoute::Xml)
    } else if is_gw_config_file(rel) {
        Some(FileRoute::GatewayCfg)
    } else if ((l.starts_with(".sqlx/") || l.contains("/.sqlx/"))
        && f.starts_with("query-")
        && f.ends_with(".json"))
        || matches!(
            f,
            "openapi.json"
                | "openapi.yaml"
                | "openapi.yml"
                | "swagger.json"
                | "swagger.yaml"
                | "swagger.yml"
        )
        || [
            ".openapi.json",
            ".openapi.yaml",
            ".openapi.yml",
            ".swagger.json",
            ".swagger.yaml",
            ".swagger.yml",
        ]
        .iter()
        .any(|s| f.ends_with(s))
        || f.ends_with(".proto")
    {
        Some(FileRoute::Passive)
    } else {
        None
    }
}

fn compute_ts_config_fingerprint(repo_dir: &Path) -> String {
    let mut h = Sha256::new();
    if let Ok(entries) = fs::read_dir(repo_dir) {
        let mut names: Vec<String> = entries
            .flatten()
            .filter_map(|e| e.file_name().into_string().ok())
            .filter(|n| {
                matches!(n.as_str(), "tsconfig.json" | "package.json" | ".env")
                    || n.starts_with(".env.")
            })
            .collect();
        names.sort();
        for n in names {
            if let Ok(b) = fs::read(repo_dir.join(&n)) {
                h.update(n.as_bytes());
                h.update(b"\0");
                h.update(&b);
                h.update(b"\n");
            }
        }
    }
    format!("{:x}", h.finalize())[..16].to_string()
}

fn load_existing_digests(store: &Store) -> Result<HashMap<String, FileDigest>> {
    store
        .conn()
        .prepare("SELECT file, mtime_ns, size_bytes, content_sha256 FROM file_digests")?
        .query_map([], |r| {
            Ok((
                r.get(0)?,
                FileDigest {
                    mtime_ns: r.get(1)?,
                    size_bytes: r.get::<_, i64>(2)?.max(0) as u64,
                    content_sha256: r.get(3)?,
                },
            ))
        })?
        .collect::<std::result::Result<HashMap<_, _>, _>>()
        .map_err(Into::into)
}

fn load_backend_owned_contract_ids(store: &Store) -> Result<HashMap<String, String>> {
    store.conn().prepare("SELECT node_id, file FROM nodes WHERE file != '' AND provenance IN ('syn', 'openapi', 'proto', 'treesitter', 'xml_ast', 'sql_ast', 'gateway_cfg') AND kind IN ('type_contract', 'enum_type', 'endpoint', 'tauri_cmd')")?
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<HashMap<_, _>, _>>().map_err(Into::into)
}

fn mine_rose_cochanges(norm_root: &Path, store: &mut Store, graph_mutated: bool) -> Result<()> {
    if !has_own_git(norm_root, norm_root) {
        return Ok(());
    }
    let Some(head_sha) = read_git_head_fast(norm_root) else {
        return Ok(());
    };

    let prev_sha: Option<String> = store
        .conn()
        .query_row(
            "SELECT value FROM meta WHERE key = 'last_mined_sha'",
            [],
            |r| r.get(0),
        )
        .ok();
    let cached: Option<Vec<RosePair>> = store
        .conn()
        .query_row(
            "SELECT value FROM meta WHERE key = 'rose_pairs_json'",
            [],
            |r| r.get::<_, String>(0),
        )
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok());
    if prev_sha.as_deref() == Some(head_sha.as_str()) && cached.is_some() && !graph_mutated {
        return Ok(());
    }

    let pairs = match cached.filter(|_| prev_sha.as_deref() == Some(head_sha.as_str())) {
        Some(p) => p,
        None => compute_rose_pairs(
            &run_git_isolated(
                norm_root,
                &[
                    "-c",
                    "core.quotepath=false",
                    "log",
                    "--src-prefix=a/",
                    "--dst-prefix=b/",
                    "--no-color",
                    "--no-ext-diff",
                    "-n",
                    "80",
                    "--name-only",
                    "--pretty=format:COMMIT:%H",
                ],
            )
            .unwrap_or_default(),
        ),
    };
    let file_nodes: HashSet<String> = store
        .conn()
        .prepare("SELECT node_id FROM nodes WHERE kind = 'file'")?
        .query_map([], |r| r.get(0))?
        .collect::<std::result::Result<_, _>>()?;

    let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
    tx.execute("DELETE FROM edges WHERE relation = 'COCHANGES_WITH'", [])?;
    {
        let mut ins = tx.prepare("INSERT INTO edges (src_id, dst_id, relation, confidence, evidence, meta_json) VALUES (?1, ?2, ?3, ?4, ?5, ?6) ON CONFLICT(src_id, dst_id, relation) DO UPDATE SET confidence = excluded.confidence, evidence = excluded.evidence, meta_json = excluded.meta_json")?;
        for p in &pairs {
            let (s_id, d_id) = (format!("file:{}", p.src), format!("file:{}", p.dst));
            if !file_nodes.contains(&s_id) || !file_nodes.contains(&d_id) {
                continue;
            }
            let meta = json!({"provenance": Provenance::GitCochange, "support": p.support, "confidence": (p.confidence * 1000.0).round() / 1000.0});
            ins.execute(params![
                s_id,
                d_id,
                EdgeRelation::CochangesWith,
                Confidence::Inferred,
                format!(
                    "git_cochange:support={},conf={:.2}",
                    p.support, p.confidence
                ),
                meta.to_string()
            ])?;
        }
    }
    for (k, v) in [
        ("last_mined_sha", head_sha.to_string()),
        ("rose_pairs_json", serde_json::to_string(&pairs)?),
    ] {
        tx.execute("INSERT INTO meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = excluded.value", params![k, v])?;
    }
    tx.commit()?;
    Ok(())
}

fn compute_rose_pairs(log_out: &str) -> Vec<RosePair> {
    let (mut commits, mut cur, mut active) =
        (Vec::<BTreeSet<String>>::new(), BTreeSet::new(), false);
    for line in log_out.lines().map(str::trim) {
        if line.starts_with("COMMIT:") {
            if active && (2..=10).contains(&cur.len()) {
                commits.push(std::mem::take(&mut cur));
            } else {
                cur.clear();
            }
            active = true;
        } else if active && !line.is_empty() && !is_pruned_rel_path(line) {
            cur.insert(line.replace('\\', "/"));
        }
    }
    if active && (2..=10).contains(&cur.len()) {
        commits.push(cur);
    }

    let (mut f_cnt, mut p_cnt) = (
        HashMap::<String, usize>::new(),
        BTreeMap::<(String, String), usize>::new(),
    );
    for files in &commits {
        let v: Vec<&String> = files.iter().collect();
        for f in &v {
            *f_cnt.entry((*f).clone()).or_insert(0) += 1;
        }
        for (i, a) in v.iter().enumerate() {
            for (j, b) in v.iter().enumerate() {
                if i != j {
                    *p_cnt.entry(((*a).clone(), (*b).clone())).or_insert(0) += 1;
                }
            }
        }
    }
    p_cnt
        .into_iter()
        .filter_map(|((src, dst), sup)| {
            if sup < 3 {
                return None;
            }
            let conf = (sup as f64) / (*f_cnt.get(&src)? as f64);
            (conf >= 0.80).then_some(RosePair {
                src,
                dst,
                support: sup,
                confidence: conf,
            })
        })
        .collect()
}

pub(crate) fn strip_alias(qf: &str) -> &str {
    match qf.split_once(':') {
        Some((a, r)) if a.len() > 1 && !a.contains(['/', '\\']) => r,
        _ => qf,
    }
}
pub(crate) fn has_own_git(root: &Path, norm_root: &Path) -> bool {
    root.join(".git").exists() || norm_root.join(".git").exists()
}

pub fn read_git_head_fast(norm_root: &Path) -> Option<String> {
    let (gitdir, common_dir) = resolve_git_dirs(norm_root)?;
    if let Ok(raw_head) = fs::read_to_string(gitdir.join("HEAD")) {
        let head = raw_head.trim();
        if let Some(ref_rest) = head.strip_prefix("ref:") {
            let ref_name = ref_rest.trim();
            if is_safe_git_ref_path(ref_name) {
                for base in [&gitdir, &common_dir] {
                    if let Some(sha) = read_loose_ref(base, ref_name) {
                        return Some(sha);
                    }
                }
                for base in [&gitdir, &common_dir] {
                    if let Some(sha) = read_packed_ref(base, ref_name) {
                        return Some(sha);
                    }
                }
            }
        } else if is_valid_git_sha(head) {
            return Some(head.to_ascii_lowercase());
        }
    }
    run_git_isolated(norm_root, &["rev-parse", "HEAD"])
        .ok()
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| is_valid_git_sha(s))
}

fn resolve_git_dirs(norm_root: &Path) -> Option<(PathBuf, PathBuf)> {
    let dot_git = norm_root.join(".git");
    let gitdir = if dot_git.is_dir() {
        dot_git
    } else if dot_git.is_file() {
        let raw = fs::read_to_string(&dot_git).ok()?;
        let rest = raw
            .lines()
            .find_map(|l| l.trim().strip_prefix("gitdir:"))?
            .trim();
        if rest.is_empty() {
            return None;
        }
        let p = Path::new(rest);
        let resolved = if p.is_absolute() {
            p.to_path_buf()
        } else {
            norm_root.join(p)
        };
        if !resolved.is_dir() {
            return None;
        }
        resolved
    } else {
        return None;
    };
    let common_dir = fs::read_to_string(gitdir.join("commondir"))
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .map(|rel| {
            let p = Path::new(&rel);
            if p.is_absolute() {
                p.to_path_buf()
            } else {
                gitdir.join(p)
            }
        })
        .filter(|p| p.is_dir())
        .unwrap_or_else(|| gitdir.clone());
    Some((gitdir, common_dir))
}

fn is_safe_git_ref_path(ref_name: &str) -> bool {
    !ref_name.is_empty()
        && !ref_name.starts_with('/')
        && !ref_name.contains(['\\', '\0'])
        && !Path::new(ref_name).components().any(|c| {
            matches!(
                c,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
}

fn is_valid_git_sha(s: &str) -> bool {
    matches!(s.len(), 40 | 64) && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn read_loose_ref(base: &Path, ref_name: &str) -> Option<String> {
    let raw = fs::read_to_string(base.join(ref_name)).ok()?;
    let sha = raw.trim();
    is_valid_git_sha(sha).then(|| sha.to_ascii_lowercase())
}

fn read_packed_ref(base: &Path, ref_name: &str) -> Option<String> {
    let raw = fs::read_to_string(base.join("packed-refs")).ok()?;
    for line in raw.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') || trimmed.starts_with('^') {
            continue;
        }
        if let Some((sha, name)) = trimmed.split_once(' ') {
            if name.trim() == ref_name && is_valid_git_sha(sha) {
                return Some(sha.to_ascii_lowercase());
            }
        }
    }
    None
}

pub(crate) fn run_git_isolated(norm_root: &Path, args: &[&str]) -> Result<String> {
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(norm_root).args(args);
    if let Some(p) = norm_root.parent() {
        cmd.env("GIT_CEILING_DIRECTORIES", p);
    }
    let out = cmd.output()?;
    if !out.status.success() {
        return Err(CotouchError::Message(format!(
            "git failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        )));
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_read_git_head_fast_handles_loose_packed_detached_and_worktree() {
        let ws = tempfile::tempdir().unwrap();
        let non_git = ws.path().join("plain");
        fs::create_dir_all(&non_git).unwrap();
        assert_eq!(read_git_head_fast(&non_git), None);

        let repo = ws.path().join("repo");
        fs::create_dir_all(repo.join(".git/refs/heads")).unwrap();
        let loose_sha = "1111111111111111111111111111111111111111";
        fs::write(repo.join(".git/HEAD"), "ref: refs/heads/main\n").unwrap();
        fs::write(repo.join(".git/refs/heads/main"), format!("{loose_sha}\n")).unwrap();
        assert_eq!(read_git_head_fast(&repo).as_deref(), Some(loose_sha));

        // Remove loose ref and put it in packed-refs.
        let packed_sha = "2222222222222222222222222222222222222222";
        fs::remove_file(repo.join(".git/refs/heads/main")).unwrap();
        fs::write(
            repo.join(".git/packed-refs"),
            format!("# pack-refs with: peeled fully-peeled sorted\n{packed_sha} refs/heads/main\n^3333333333333333333333333333333333333333\n"),
        )
        .unwrap();
        assert_eq!(read_git_head_fast(&repo).as_deref(), Some(packed_sha));

        // Linked worktree sharing commondir packed-refs.
        let wt = ws.path().join("linked-wt");
        let wt_git = repo.join(".git/worktrees/linked-wt");
        fs::create_dir_all(&wt).unwrap();
        fs::create_dir_all(&wt_git).unwrap();
        fs::write(wt.join(".git"), format!("gitdir: {}\n", wt_git.display())).unwrap();
        fs::write(wt_git.join("commondir"), "../..\n").unwrap();
        fs::write(wt_git.join("HEAD"), "ref: refs/heads/main\n").unwrap();
        assert_eq!(read_git_head_fast(&wt).as_deref(), Some(packed_sha));

        // Detached HEAD.
        let detached_sha = "4444444444444444444444444444444444444444";
        fs::write(repo.join(".git/HEAD"), format!("{detached_sha}\n")).unwrap();
        assert_eq!(read_git_head_fast(&repo).as_deref(), Some(detached_sha));
    }

    #[test]
    fn test_index_workspace_readonly_seeds_warm_cache_and_writes_zero_bytes() {
        let ws = tempfile::tempdir().unwrap();
        let repo = ws.path().join("warm-ro");
        fs::create_dir_all(repo.join(".git")).unwrap();
        fs::create_dir_all(repo.join("src")).unwrap();
        fs::write(repo.join("src/a.ts"), "export const a = 1;\n").unwrap();

        // Warm the on-disk `.git/cotouch.sqlite` store.
        {
            let store = index_workspace(&repo, &[]).unwrap();
            // Inject a sentinel node owned by unchanged `src/a.ts` to prove warm read-only seeding
            // skips re-parsing unchanged files instead of rebuilding from scratch.
            store
                .conn()
                .execute(
                    "INSERT INTO nodes (node_id, file, kind, role, name, start_line, end_line, platform_tag, provenance, confidence, meta_json)
                     VALUES ('file:sentinel:warm-cache', 'src/a.ts', 'file', 'shared_util', 'warm_sentinel', 1, 1, '*', 'oxc', 'EXACT', '{}')",
                    [],
                )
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
        let db_path = repo.join(".git/cotouch.sqlite");
        let before_bytes = fs::read(&db_path).unwrap();

        // Add a brand-new file on disk without updating the disk DB.
        fs::write(repo.join("src/b.ts"), "export const b = 2;\n").unwrap();

        let ro_store = index_workspace_readonly(&repo, &[]).unwrap();
        let sentinel_count: i64 = ro_store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM nodes WHERE node_id = 'file:sentinel:warm-cache'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(
            sentinel_count, 1,
            "index_workspace_readonly must seed cached nodes/digests and skip re-parsing unchanged src/a.ts"
        );
        let b_count: i64 = ro_store
            .conn()
            .query_row(
                "SELECT COUNT(*) FROM nodes WHERE file = 'src/b.ts'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert!(
            b_count >= 1,
            "new file src/b.ts must still be indexed in memory"
        );

        assert_eq!(
            fs::read(&db_path).unwrap(),
            before_bytes,
            "index_workspace_readonly must write 0 bytes to .git/cotouch.sqlite"
        );
        assert!(!repo.join(".git/cotouch.sqlite-wal").exists());
        assert!(!repo.join(".git/cotouch.sqlite-shm").exists());
    }
}
