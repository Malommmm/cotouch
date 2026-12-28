use std::{collections::{BTreeMap, BTreeSet, HashMap, HashSet}, fs, path::{Component, Path, PathBuf}, process::Command, sync::Arc, time::UNIX_EPOCH};
use rusqlite::{params, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
use crate::extractors::{ingest_rust_sqlx_and_passive_contracts, is_minified, normalize_disk_path, rel_under_root, LanguageExtractor, RepoContext, RustTauriExtractor, TsContractsExtractor, TsModuleResolver, VueTsxRegionExtractor};
use crate::schema::{Confidence, EdgeRelation, ExtractedUnit, Provenance};
use crate::timeline::{rebind_anchors_by_fingerprint, sync_external_timeline_to_store};
use crate::{CotouchError, FileDigest, Result, Store};

pub const INDEXER_PRUNE_DIRS: &[&str] = &["unpackage", "uni_modules", "nativeplugins", "node_modules", "target", "dist", "build", ".next", ".nuxt", ".svelte-kit", ".git", "__pycache__", ".venv", "venv"];
#[derive(Debug, Clone, Copy, PartialEq, Eq)] enum FileRoute { VueTsx, TsJs, Rust, Passive }
#[derive(Debug, Clone, Serialize, Deserialize)] struct RosePair { src: String, dst: String, support: usize, confidence: f64 }

pub fn index_workspace(root: &Path, peers: &[(String, PathBuf)]) -> Result<Store> { let mut store = Store::open(root)?; index_into_store(&mut store, root, peers)?; Ok(store) }
pub fn index_workspace_readonly(root: &Path, peers: &[(String, PathBuf)]) -> Result<Store> { let mut store = Store::open_in_memory()?; index_into_store(&mut store, root, peers)?; Ok(store) }

pub fn index_into_store(store: &mut Store, root: &Path, peers: &[(String, PathBuf)]) -> Result<()> {
    let norm_root = normalize_disk_path(root);
    if !norm_root.is_dir() { return Err(CotouchError::Message(format!("workspace root is not a directory: {}", root.display()))); }
    let (mut repos, mut seen_aliases) = (vec![(String::new(), norm_root.clone())], HashSet::new());
    for (alias, peer_path) in peers {
        let clean = alias.trim();
        if clean.is_empty() || clean.contains(['/', '\\', ':']) { return Err(CotouchError::Message(format!("invalid peer alias '{alias}'"))); }
        if !seen_aliases.insert(clean.to_string()) { continue; }
        let norm_peer = normalize_disk_path(peer_path);
        if !norm_peer.is_dir() { return Err(CotouchError::Message(format!("peer '{clean}' is not a directory: {}", peer_path.display()))); }
        repos.push((clean.to_string(), norm_peer));
    }
    let active_peers: Vec<(&str, String)> = repos.iter().skip(1).map(|(a, p)| (a.as_str(), p.to_string_lossy().into_owned())).collect();
    store.conn().execute("INSERT INTO meta (key, value) VALUES ('active_peers_json', ?1) ON CONFLICT(key) DO UPDATE SET value = excluded.value", params![serde_json::to_string(&active_peers)?])?;

    let (existing_digests, backend_owned_ids) = (load_existing_digests(store)?, load_backend_owned_contract_ids(store)?);
    let (mut seen_qfiles, mut mtime_updates, mut changed_units) = (HashSet::new(), Vec::new(), Vec::new());
    for (alias, repo_dir) in &repos { scan_single_repo(store, alias, repo_dir, &existing_digests, &mut seen_qfiles, &mut mtime_updates, &mut changed_units)?; }
    let deleted_files: Vec<String> = existing_digests.keys().filter(|qf| !seen_qfiles.contains(*qf)).cloned().collect();

    if !mtime_updates.is_empty() {
        let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
        { let mut stmt = tx.prepare("UPDATE file_digests SET mtime_ns = ?1, size_bytes = ?2 WHERE file = ?3")?; for (qf, mtime_ns, sz) in &mtime_updates { stmt.execute(params![mtime_ns, *sz as i64, qf])?; } }
        tx.commit()?;
    }

    changed_units.sort_by(|a, b| (a.0, &a.1).cmp(&(b.0, &b.1)));
    let active_files: HashSet<String> = changed_units.iter().map(|(_, qf, _, _)| qf.clone()).chain(deleted_files.iter().cloned()).collect();
    let sync_batch: Vec<(String, FileDigest, ExtractedUnit)> = changed_units.into_iter().map(|(tier, qf, digest, mut unit)| {
        if tier == 0 { namespace_fe_unit(&mut unit); unit.nodes.retain(|n| backend_owned_ids.get(&n.node_id).is_none_or(|owner| active_files.contains(owner))); }
        (qf, digest, unit)
    }).collect();

    let mutated = !sync_batch.is_empty() || !deleted_files.is_empty();
    store.sync_incremental(&sync_batch, &deleted_files)?;
    sync_external_timeline_to_store(&norm_root, store)?;
    for (qf, _, _) in &sync_batch { let _ = rebind_anchors_by_fingerprint(store, qf)?; }
    mark_missing_anchors_needs_review(store, &repos, &deleted_files)?;
    mine_rose_cochanges(&norm_root, store, mutated)
}

fn rewrite_fe_type_id(id: &str) -> Option<String> {
    if let Some(rest) = id.strip_prefix("type:").filter(|r| !r.starts_with("fe:")) { Some(format!("type:fe:{rest}")) }
    else { id.strip_prefix("enum:").filter(|r| !r.starts_with("fe:")).map(|rest| format!("enum:fe:{rest}")) }
}

fn namespace_fe_unit(unit: &mut ExtractedUnit) {
    for n in &mut unit.nodes { if let Some(nid) = rewrite_fe_type_id(&n.node_id) { n.node_id = nid; } }
    for e in &mut unit.edges {
        if let Some(s) = rewrite_fe_type_id(&e.src_id) { e.src_id = s; }
        if let Some(d) = rewrite_fe_type_id(&e.dst_id) { e.dst_id = d; }
    }
    for r in &mut unit.regions {
        if r.calls_nodes_json.contains("\"type:") || r.calls_nodes_json.contains("\"enum:") {
            if let Ok(calls) = serde_json::from_str::<Vec<String>>(&r.calls_nodes_json) {
                let mapped: Vec<String> = calls.into_iter().map(|c| rewrite_fe_type_id(&c).unwrap_or(c)).collect();
                if let Ok(s) = serde_json::to_string(&mapped) { r.calls_nodes_json = s; }
            }
        }
    }
}

fn mark_missing_anchors_needs_review(store: &Store, repos: &[(String, PathBuf)], deleted_files: &[String]) -> Result<()> {
    let del_set: HashSet<&str> = deleted_files.iter().map(String::as_str).collect();
    let rows: Vec<(String, String)> = store.conn().prepare(
        "SELECT a.anchor_id, a.file FROM req_anchors a JOIN req_timeline t ON t.req_id = a.req_id AND t.version = a.req_version WHERE a.bind_state NOT IN ('RETIRED', 'NEEDS_REVIEW') AND t.status != 'PLANNED'",
    )?.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<_, _>>()?;
    for (anc_id, qfile) in rows {
        let (alias, rel) = match qfile.split_once(':') { Some((a, r)) if a.len() > 1 && !a.contains(['/', '\\']) => (a, r), _ => ("", qfile.as_str()) };
        let on_disk = !del_set.contains(qfile.as_str())
            && !Path::new(rel).components().any(|c| matches!(c, Component::ParentDir))
            && repos.iter().find(|(ra, _)| ra == alias).is_some_and(|(_, dir)| dir.join(rel).is_file());
        if !on_disk { store.conn().execute("UPDATE req_anchors SET bind_state = 'NEEDS_REVIEW' WHERE anchor_id = ?1", params![anc_id])?; }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn scan_single_repo(
    store: &Store, alias: &str, repo_dir: &Path, existing: &HashMap<String, FileDigest>,
    seen_qfiles: &mut HashSet<String>, mtime_updates: &mut Vec<(String, i64, u64)>,
    changed_units: &mut Vec<(u8, String, FileDigest, ExtractedUnit)>,
) -> Result<()> {
    let ctx = RepoContext::new(alias, repo_dir);
    let mut disk_files = Vec::new();
    walk_repo_root_only(repo_dir, repo_dir, &mut disk_files)?;
    disk_files.sort_by(|a, b| a.0.cmp(&b.0));

    let (cfg_key, cur_cfg_fp) = (format!("ts_cfg_fp:{alias}"), compute_ts_config_fingerprint(repo_dir));
    let prev_cfg_fp: Option<String> = store.conn().query_row("SELECT value FROM meta WHERE key = ?1", params![cfg_key], |r| r.get(0)).ok();
    let force_ts = prev_cfg_fp.as_deref() != Some(cur_cfg_fp.as_str());

    let mut ts_pipe: Option<(VueTsxRegionExtractor, Arc<TsContractsExtractor>)> = None;
    let rust_ext = RustTauriExtractor::new();
    let (mut passive_files, mut passive_changed) = (Vec::new(), false);

    for (rel, full_path, route) in disk_files {
        let qfile = ctx.qualify_file(&rel);
        seen_qfiles.insert(qfile.clone());
        let meta = fs::metadata(&full_path)?;
        let mtime_ns = meta.modified().ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_nanos().min(i64::MAX as u128) as i64).unwrap_or(0);
        let size_bytes = meta.len();
        let needs_ts = force_ts && matches!(route, FileRoute::VueTsx | FileRoute::TsJs);

        if !needs_ts {
            if let Some(prev) = existing.get(&qfile).filter(|p| p.mtime_ns == mtime_ns && p.size_bytes == size_bytes) {
                if route == FileRoute::Passive { passive_files.push((qfile, prev.clone())); }
                continue;
            }
        }
        let raw_bytes = fs::read(&full_path)?;
        let digest = FileDigest { mtime_ns, size_bytes, content_sha256: format!("{:x}", Sha256::digest(&raw_bytes)) };
        if !needs_ts && existing.get(&qfile).is_some_and(|p| p.content_sha256 == digest.content_sha256) {
            mtime_updates.push((qfile.clone(), mtime_ns, size_bytes));
            if route == FileRoute::Passive { passive_files.push((qfile, digest)); }
            continue;
        }
        if route == FileRoute::Passive {
            passive_changed = true;
            passive_files.push((qfile, digest));
            continue;
        }
        let src = String::from_utf8_lossy(&raw_bytes);
        let (tier, unit) = match route {
            FileRoute::VueTsx => (0u8, ensure_ts_pipeline(repo_dir, &mut ts_pipe)?.0.extract(&ctx, &rel, &src)?),
            FileRoute::TsJs => (0u8, ensure_ts_pipeline(repo_dir, &mut ts_pipe)?.1.extract(&ctx, &rel, &src)?),
            FileRoute::Rust => (1u8, rust_ext.extract(&ctx, &rel, &src)?),
            FileRoute::Passive => unreachable!(),
        };
        changed_units.push((tier, qfile, digest, unit));
    }

    if !passive_changed {
        let pref = (!alias.is_empty()).then(|| format!("{alias}:"));
        passive_changed = existing.keys().any(|qf| {
            pref.as_deref().map_or_else(|| !qf.contains(':'), |p| qf.starts_with(p))
                && !seen_qfiles.contains(qf)
                && classify_file_route(strip_alias(qf)) == Some(FileRoute::Passive)
        });
    }
    if passive_changed && !passive_files.is_empty() {
        let passive_all = ingest_rust_sqlx_and_passive_contracts(&ctx)?;
        let mut by_file: BTreeMap<String, (FileDigest, ExtractedUnit)> =
            passive_files.into_iter().map(|(qf, dg)| (qf, (dg, ExtractedUnit::default()))).collect();
        for node in passive_all.nodes {
            if let Some((_, u)) = by_file.get_mut(&node.file) { u.nodes.push(node); }
        }
        for edge in passive_all.edges {
            let ef = edge.evidence.rsplit_once(':').map_or(edge.evidence.as_str(), |(f, _)| f);
            if let Some((_, u)) = by_file.get_mut(ef) { u.edges.push(edge); }
        }
        for (qf, (dg, u)) in by_file { changed_units.push((1u8, qf, dg, u)); }
    }
    if force_ts {
        store.conn().execute(
            "INSERT INTO meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            params![cfg_key, cur_cfg_fp],
        )?;
    }
    Ok(())
}

fn ensure_ts_pipeline<'a>(
    repo_dir: &Path, slot: &'a mut Option<(VueTsxRegionExtractor, Arc<TsContractsExtractor>)>,
) -> Result<&'a (VueTsxRegionExtractor, Arc<TsContractsExtractor>)> {
    if slot.is_none() {
        let ts_ext = Arc::new(TsContractsExtractor::new(Arc::new(TsModuleResolver::discover(repo_dir)?)));
        *slot = Some((VueTsxRegionExtractor::new(Arc::clone(&ts_ext)), ts_ext));
    }
    Ok(slot.as_ref().unwrap())
}

fn walk_repo_root_only(norm_root: &Path, dir: &Path, out: &mut Vec<(String, PathBuf, FileRoute)>) -> Result<()> {
    for entry in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fname) = (entry.file_type(), entry.file_name()) else { continue };
        let Some(ns) = fname.to_str().filter(|s| !ft.is_symlink() && !INDEXER_PRUNE_DIRS.contains(s) && !s.starts_with("~$")) else { continue };
        let path = entry.path();
        if ft.is_dir() && (ns == ".sqlx" || !ns.starts_with('.')) {
            let sub = normalize_disk_path(&path);
            if sub == norm_root || rel_under_root(&sub, norm_root).is_some() { walk_repo_root_only(norm_root, &sub, out)?; }
        } else if ft.is_file() && !ns.starts_with('.') && !is_minified(ns) {
            let nf = normalize_disk_path(&path);
            if let Some(rel) = rel_under_root(&nf, norm_root).filter(|r| !is_pruned_rel_path(r)) {
                if let Some(route) = classify_file_route(&rel) { out.push((rel, nf, route)); }
            }
        }
    }
    Ok(())
}

pub(crate) fn is_pruned_rel_path(rel: &str) -> bool {
    let norm = rel.trim().replace('\\', "/");
    let clean = norm.strip_prefix("./").unwrap_or(&norm).trim_matches('/');
    if clean.is_empty() || is_minified(clean) { return true; }
    let segs: Vec<&str> = clean.split('/').collect();
    segs.last().is_some_and(|f| f.starts_with("~$") || f.starts_with('.'))
        || segs.iter().enumerate().any(|(i, s)| INDEXER_PRUNE_DIRS.contains(s) || (i + 1 < segs.len() && s.starts_with('.') && *s != ".sqlx"))
}

fn classify_file_route(rel: &str) -> Option<FileRoute> {
    if is_pruned_rel_path(rel) { return None; }
    let l = rel.to_ascii_lowercase();
    let f = l.rsplit('/').next().unwrap_or(&l);
    if [".vue", ".tsx", ".jsx"].iter().any(|e| l.ends_with(e)) { Some(FileRoute::VueTsx) }
    else if [".d.ts", ".ts", ".js", ".mts", ".mjs", ".cts", ".cjs"].iter().any(|e| l.ends_with(e)) { Some(FileRoute::TsJs) }
    else if l.ends_with(".rs") { Some(FileRoute::Rust) }
    else if (l.ends_with(".sql") && l.split('/').any(|s| s == "migrations") && !l.ends_with(".down.sql"))
        || ((l.starts_with(".sqlx/") || l.contains("/.sqlx/")) && f.starts_with("query-") && f.ends_with(".json"))
        || matches!(f, "openapi.json" | "openapi.yaml" | "openapi.yml" | "swagger.json" | "swagger.yaml" | "swagger.yml")
        || [".openapi.json", ".openapi.yaml", ".openapi.yml", ".swagger.json", ".swagger.yaml", ".swagger.yml"].iter().any(|s| f.ends_with(s))
        || f.ends_with(".proto")
    { Some(FileRoute::Passive) } else { None }
}

fn compute_ts_config_fingerprint(repo_dir: &Path) -> String {
    let mut h = Sha256::new();
    if let Ok(entries) = fs::read_dir(repo_dir) {
        let mut names: Vec<String> = entries.flatten().filter_map(|e| e.file_name().into_string().ok())
            .filter(|n| matches!(n.as_str(), "tsconfig.json" | "package.json" | ".env") || n.starts_with(".env.")).collect();
        names.sort();
        for n in names {
            if let Ok(b) = fs::read(repo_dir.join(&n)) { h.update(n.as_bytes()); h.update(b"\0"); h.update(&b); h.update(b"\n"); }
        }
    }
    format!("{:x}", h.finalize())[..16].to_string()
}

fn load_existing_digests(store: &Store) -> Result<HashMap<String, FileDigest>> {
    store.conn().prepare("SELECT file, mtime_ns, size_bytes, content_sha256 FROM file_digests")?
        .query_map([], |r| Ok((r.get(0)?, FileDigest { mtime_ns: r.get(1)?, size_bytes: r.get::<_, i64>(2)?.max(0) as u64, content_sha256: r.get(3)? })))?
        .collect::<std::result::Result<HashMap<_, _>, _>>().map_err(Into::into)
}

fn load_backend_owned_contract_ids(store: &Store) -> Result<HashMap<String, String>> {
    store.conn().prepare("SELECT node_id, file FROM nodes WHERE file != '' AND provenance IN ('syn', 'openapi', 'proto') AND kind IN ('type_contract', 'enum_type', 'endpoint', 'tauri_cmd')")?
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<HashMap<_, _>, _>>().map_err(Into::into)
}

fn mine_rose_cochanges(norm_root: &Path, store: &mut Store, graph_mutated: bool) -> Result<()> {
    if !has_own_git(norm_root, norm_root) { return Ok(()); }
    let Ok(head_raw) = run_git_isolated(norm_root, &["rev-parse", "HEAD"]) else { return Ok(()) };
    let head_sha = head_raw.trim();
    if head_sha.is_empty() { return Ok(()); }

    let prev_sha: Option<String> = store.conn().query_row("SELECT value FROM meta WHERE key = 'last_mined_sha'", [], |r| r.get(0)).ok();
    let cached: Option<Vec<RosePair>> = store.conn().query_row("SELECT value FROM meta WHERE key = 'rose_pairs_json'", [], |r| r.get::<_, String>(0)).ok().and_then(|s| serde_json::from_str(&s).ok());
    if prev_sha.as_deref() == Some(head_sha) && cached.is_some() && !graph_mutated { return Ok(()); }

    let pairs = match cached.filter(|_| prev_sha.as_deref() == Some(head_sha)) {
        Some(p) => p,
        None => compute_rose_pairs(&run_git_isolated(norm_root, &["-c", "core.quotepath=false", "log", "--src-prefix=a/", "--dst-prefix=b/", "--no-color", "--no-ext-diff", "-n", "80", "--name-only", "--pretty=format:COMMIT:%H"]).unwrap_or_default()),
    };
    let file_nodes: HashSet<String> = store.conn().prepare("SELECT node_id FROM nodes WHERE kind = 'file'")?.query_map([], |r| r.get(0))?.collect::<std::result::Result<_, _>>()?;

    let tx = Transaction::new_unchecked(store.conn(), TransactionBehavior::Immediate)?;
    tx.execute("DELETE FROM edges WHERE relation = 'COCHANGES_WITH'", [])?;
    {
        let mut ins = tx.prepare("INSERT INTO edges (src_id, dst_id, relation, confidence, evidence, meta_json) VALUES (?1, ?2, ?3, ?4, ?5, ?6) ON CONFLICT(src_id, dst_id, relation) DO UPDATE SET confidence = excluded.confidence, evidence = excluded.evidence, meta_json = excluded.meta_json")?;
        for p in &pairs {
            let (s_id, d_id) = (format!("file:{}", p.src), format!("file:{}", p.dst));
            if !file_nodes.contains(&s_id) || !file_nodes.contains(&d_id) { continue; }
            let meta = json!({"provenance": Provenance::GitCochange, "support": p.support, "confidence": (p.confidence * 1000.0).round() / 1000.0});
            ins.execute(params![s_id, d_id, EdgeRelation::CochangesWith, Confidence::Inferred, format!("git_cochange:support={},conf={:.2}", p.support, p.confidence), meta.to_string()])?;
        }
    }
    for (k, v) in [("last_mined_sha", head_sha.to_string()), ("rose_pairs_json", serde_json::to_string(&pairs)?)] {
        tx.execute("INSERT INTO meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = excluded.value", params![k, v])?;
    }
    tx.commit()?;
    Ok(())
}

fn compute_rose_pairs(log_out: &str) -> Vec<RosePair> {
    let (mut commits, mut cur, mut active) = (Vec::<BTreeSet<String>>::new(), BTreeSet::new(), false);
    for line in log_out.lines().map(str::trim) {
        if line.starts_with("COMMIT:") {
            if active && (2..=30).contains(&cur.len()) { commits.push(std::mem::take(&mut cur)); } else { cur.clear(); }
            active = true;
        } else if active && !line.is_empty() && !is_pruned_rel_path(line) { cur.insert(line.replace('\\', "/")); }
    }
    if active && (2..=30).contains(&cur.len()) { commits.push(cur); }

    let (mut f_cnt, mut p_cnt) = (HashMap::<String, usize>::new(), BTreeMap::<(String, String), usize>::new());
    for files in &commits {
        let v: Vec<&String> = files.iter().collect();
        for f in &v { *f_cnt.entry((*f).clone()).or_insert(0) += 1; }
        for (i, a) in v.iter().enumerate() { for (j, b) in v.iter().enumerate() { if i != j { *p_cnt.entry(((*a).clone(), (*b).clone())).or_insert(0) += 1; } } }
    }
    p_cnt.into_iter().filter_map(|((src, dst), sup)| {
        if sup < 2 { return None; }
        let conf = (sup as f64) / (*f_cnt.get(&src)? as f64);
        (conf >= 0.6).then_some(RosePair { src, dst, support: sup, confidence: conf })
    }).collect()
}

pub(crate) fn strip_alias(qf: &str) -> &str {
    match qf.split_once(':') { Some((a, r)) if a.len() > 1 && !a.contains(['/', '\\']) => r, _ => qf }
}
pub(crate) fn has_own_git(root: &Path, norm_root: &Path) -> bool { root.join(".git").exists() || norm_root.join(".git").exists() }
pub(crate) fn run_git_isolated(norm_root: &Path, args: &[&str]) -> Result<String> {
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(norm_root).args(args);
    if let Some(p) = norm_root.parent() { cmd.env("GIT_CEILING_DIRECTORIES", p); }
    let out = cmd.output()?;
    if !out.status.success() { return Err(CotouchError::Message(format!("git failed: {}", String::from_utf8_lossy(&out.stderr).trim()))); }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}
