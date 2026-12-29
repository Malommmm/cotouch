use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::extractors::{
    extract_jvm_spring_workspace, extract_mybatis_and_sql_workspace, is_minified,
    normalize_disk_path, rel_under_root, GatewayRewriteChain, JvmModelExtractor, JvmTypeSummary,
    LanguageExtractor, RepoContext, TsContractsExtractor,
};
use crate::indexer::{is_pruned_rel_path, strip_alias};
use crate::schema::{EdgeRelation, ExtractedUnit, NodeRow};
use crate::{FileDigest, Result, Store};

pub(crate) struct RepoM2Inputs {
    pub jvm_files: Vec<(String, PathBuf, FileDigest)>,
    pub xml_files: Vec<(String, PathBuf, FileDigest)>,
    pub sql_files: Vec<(String, PathBuf, FileDigest)>,
    pub m2_dirty: bool,
    pub has_jvm: bool,
}

impl RepoM2Inputs {
    pub(crate) fn new() -> Self {
        Self {
            jvm_files: Vec::new(),
            xml_files: Vec::new(),
            sql_files: Vec::new(),
            m2_dirty: false,
            has_jvm: false,
        }
    }
}

pub(crate) fn is_vite_or_vue_config(rel: &str) -> bool {
    let f = rel
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or(rel)
        .to_ascii_lowercase();
    (f.starts_with("vite.config.") || f.starts_with("vue.config."))
        && [".ts", ".js", ".mjs", ".cjs", ".mts", ".cts"]
            .iter()
            .any(|e| f.ends_with(e))
}

pub(crate) fn is_gw_config_file(rel: &str) -> bool {
    let f = rel
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or(rel)
        .to_ascii_lowercase();
    is_vite_or_vue_config(&f)
        || f == "nginx.conf"
        || f.ends_with(".conf")
        || (f.starts_with("application")
            && (f.ends_with(".yml") || f.ends_with(".yaml") || f.ends_with(".properties")))
}

pub(crate) fn is_mapper_xml_candidate(rel: &str) -> bool {
    let f = rel
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or(rel)
        .to_ascii_lowercase();
    f.ends_with(".xml")
        && !matches!(
            f.as_str(),
            "pom.xml" | "settings.xml" | "androidmanifest.xml"
        )
        && !f.starts_with("checkstyle")
        && !f.starts_with("logback")
        && !f.starts_with("log4j")
}

pub(crate) fn is_sql_file(rel: &str) -> bool {
    let l = rel.to_ascii_lowercase();
    l.ends_with(".sql") && !l.ends_with(".down.sql")
}

pub(crate) fn is_jvm_file(rel: &str) -> bool {
    let l = rel.to_ascii_lowercase();
    !is_minified(&l) && (l.ends_with(".java") || l.ends_with(".kt") || l.ends_with(".kts"))
}

pub(crate) fn is_go_file(rel: &str) -> bool {
    let l = rel.to_ascii_lowercase();
    !is_minified(&l) && l.ends_with(".go")
}

pub(crate) fn is_py_file(rel: &str) -> bool {
    let l = rel.to_ascii_lowercase();
    !is_minified(&l) && l.ends_with(".py")
}

pub(crate) fn is_m2_workspace_file(rel: &str) -> bool {
    is_jvm_file(rel) || is_mapper_xml_candidate(rel) || is_sql_file(rel)
}

pub(crate) fn compute_gw_config_fingerprint(repos: &[(String, PathBuf)]) -> String {
    let mut entries = Vec::new();
    for (alias, dir) in repos {
        let norm = normalize_disk_path(dir);
        if norm.is_dir() {
            let mut rels = Vec::new();
            let _ = walk_gw_files(&norm, &norm, &mut rels);
            rels.sort();
            for rel in rels {
                if let Ok(bytes) = fs::read(norm.join(&rel)) {
                    entries.push((alias.as_str(), rel, format!("{:x}", Sha256::digest(&bytes))));
                }
            }
        }
    }
    let mut h = Sha256::new();
    for (alias, rel, sha) in entries {
        h.update(alias.as_bytes());
        h.update(b":");
        h.update(rel.as_bytes());
        h.update(b"=");
        h.update(sha.as_bytes());
        h.update(b"\n");
    }
    format!("{:x}", h.finalize())[..16].to_string()
}

fn walk_gw_files(norm_root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for entry in fs::read_dir(dir)?.flatten() {
        let (Ok(ft), fname) = (entry.file_type(), entry.file_name()) else {
            continue;
        };
        let Some(ns) = fname
            .to_str()
            .filter(|s| !ft.is_symlink() && !s.starts_with("~$"))
        else {
            continue;
        };
        if crate::indexer::INDEXER_PRUNE_DIRS.contains(&ns) {
            continue;
        }
        let path = entry.path();
        if ft.is_dir() && !ns.starts_with('.') {
            let sub = normalize_disk_path(&path);
            if sub == norm_root || rel_under_root(&sub, norm_root).is_some() {
                walk_gw_files(norm_root, &sub, out)?;
            }
        } else if ft.is_file() && !ns.starts_with('.') && !is_minified(ns) {
            let nf = normalize_disk_path(&path);
            if let Some(rel) = rel_under_root(&nf, norm_root) {
                if !is_pruned_rel_path(&rel) && is_gw_config_file(&rel) {
                    out.push(rel);
                }
            }
        }
    }
    Ok(())
}

pub(crate) fn file_digest_from_disk(path: &Path) -> Result<FileDigest> {
    let meta = fs::metadata(path)?;
    let mtime_ns = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos().min(i64::MAX as u128) as i64)
        .unwrap_or(0);
    let raw = fs::read(path)?;
    Ok(FileDigest {
        mtime_ns,
        size_bytes: meta.len(),
        content_sha256: format!("{:x}", Sha256::digest(&raw)),
    })
}

pub(crate) fn run_m2_repo_pipeline(
    ctx: &RepoContext<'_>,
    inputs: &RepoM2Inputs,
    gw_chain: &GatewayRewriteChain,
    changed_units: &mut Vec<(u8, String, FileDigest, ExtractedUnit)>,
    sql_table_overrides: &mut HashSet<String>,
) -> Result<()> {
    let mut digests: HashMap<String, FileDigest> = HashMap::new();
    let mut jvm_src = Vec::with_capacity(inputs.jvm_files.len());
    for (rel, full, dg) in &inputs.jvm_files {
        let qf = ctx.qualify_file(rel);
        digests.insert(qf, dg.clone());
        let raw = fs::read(full)?;
        jvm_src.push((rel.clone(), String::from_utf8_lossy(&raw).into_owned()));
    }
    let mut xml_src = Vec::with_capacity(inputs.xml_files.len());
    for (rel, full, dg) in &inputs.xml_files {
        let qf = ctx.qualify_file(rel);
        digests.insert(qf, dg.clone());
        let raw = fs::read(full)?;
        xml_src.push((rel.clone(), String::from_utf8_lossy(&raw).into_owned()));
    }
    let mut sql_src = Vec::with_capacity(inputs.sql_files.len());
    for (rel, full, dg) in &inputs.sql_files {
        let qf = ctx.qualify_file(rel);
        digests.insert(qf, dg.clone());
        let raw = fs::read(full)?;
        sql_src.push((rel.clone(), String::from_utf8_lossy(&raw).into_owned()));
    }

    let jvm_ext = JvmModelExtractor::new();
    let mut jvm_units: BTreeMap<String, ExtractedUnit> = BTreeMap::new();
    let mut jvm_models: Vec<JvmTypeSummary> = Vec::new();
    for (rel, src) in &jvm_src {
        let (unit, summaries) = jvm_ext.extract_jvm_models(ctx, rel, src)?;
        jvm_units.insert(ctx.qualify_file(rel), unit);
        jvm_models.extend(summaries);
    }

    let mb = extract_mybatis_and_sql_workspace(ctx, &xml_src, &sql_src, &mut jvm_models)?;
    // Task 4 note: patch promoted unannotated POJOs in-place before spring merge.
    mb.merge_promoted_entities_into_units(&mut jvm_units);

    let spring_units = if jvm_src.is_empty() {
        Vec::new()
    } else {
        extract_jvm_spring_workspace(ctx, &jvm_src, &jvm_models, gw_chain, &mb.method_tables)?
    };

    let mut merged: BTreeMap<String, ExtractedUnit> = BTreeMap::new();
    for (qf, unit) in jvm_units {
        merge_unit_into(merged.entry(qf).or_default(), unit);
    }
    for (qf, unit) in mb.xml_units {
        merge_unit_into(merged.entry(qf).or_default(), unit);
    }
    for (qf, unit) in mb.sql_units {
        for n in &unit.nodes {
            if n.node_id.starts_with("table:") {
                sql_table_overrides.insert(n.node_id.clone());
            }
        }
        merge_unit_into(merged.entry(qf).or_default(), unit);
    }
    // Task 3 note: merge jvm_spring AFTER jvm_model so overridden_methods & endpoint meta win.
    for (qf, unit) in spring_units {
        merge_unit_into(merged.entry(qf).or_default(), unit);
    }

    for (qf, dg) in digests {
        let unit = merged.remove(&qf).unwrap_or_default();
        changed_units.push((2u8, qf, dg, unit));
    }
    for (qf, unit) in merged {
        let rel = strip_alias(&qf);
        let dg = file_digest_from_disk(&ctx.repo_root.join(rel)).unwrap_or(FileDigest {
            mtime_ns: 0,
            size_bytes: 0,
            content_sha256: String::new(),
        });
        changed_units.push((2u8, qf, dg, unit));
    }
    Ok(())
}

pub(crate) fn merge_gateway_units(
    repos: &[(String, PathBuf)],
    gw_chain: &GatewayRewriteChain,
    gw_units: Vec<(String, ExtractedUnit)>,
    force_gw: bool,
    changed_units: &mut Vec<(u8, String, FileDigest, ExtractedUnit)>,
    ts_ext_for_alias: &mut impl FnMut(&str, &Path) -> Result<TsContractsExtractor>,
) -> Result<()> {
    let _ = gw_chain;
    let existing_ts: HashSet<String> = changed_units
        .iter()
        .filter(|(tier, _, _, _)| *tier == 0)
        .map(|(_, qf, _, _)| qf.clone())
        .collect();
    let repo_map: HashMap<&str, &Path> = repos
        .iter()
        .map(|(a, p)| (a.as_str(), p.as_path()))
        .collect();
    let mut emitted_vite = HashSet::new();

    for (qf, gw_unit) in gw_units {
        let (alias, rel) = split_qfile_alias(&qf);
        let Some(repo_dir) = repo_map.get(alias) else {
            continue;
        };
        let full = repo_dir.join(rel);
        let Ok(dg) = file_digest_from_disk(&full) else {
            continue;
        };
        if is_vite_or_vue_config(rel) {
            let already_ts = existing_ts.contains(&qf) || emitted_vite.contains(&qf);
            if !already_ts {
                if !force_gw {
                    continue;
                }
                let raw = fs::read(&full)?;
                let src = String::from_utf8_lossy(&raw);
                let ctx = RepoContext::new(alias, repo_dir);
                let ts_ext = ts_ext_for_alias(alias, repo_dir)?;
                let ts_unit = ts_ext.extract(&ctx, rel, &src)?;
                changed_units.push((0u8, qf.clone(), dg.clone(), ts_unit));
                emitted_vite.insert(qf.clone());
            }
        }
        changed_units.push((3u8, qf, dg, gw_unit));
    }
    Ok(())
}

pub(crate) fn merge_changed_units_by_qfile(
    mut changed_units: Vec<(u8, String, FileDigest, ExtractedUnit)>,
    sql_table_overrides: &HashSet<String>,
) -> Vec<(String, FileDigest, ExtractedUnit)> {
    changed_units.sort_by(|a, b| (a.0, &a.1).cmp(&(b.0, &b.1)));
    let mut out: BTreeMap<String, (FileDigest, ExtractedUnit)> = BTreeMap::new();
    for (tier, qf, dg, mut unit) in changed_units {
        if tier == 1 && !sql_table_overrides.is_empty() {
            unit.nodes
                .retain(|n| !sql_table_overrides.contains(&n.node_id));
        }
        if let Some((old_dg, old_unit)) = out.get_mut(&qf) {
            *old_dg = dg;
            merge_unit_into(old_unit, unit);
        } else {
            out.insert(qf, (dg, unit));
        }
    }
    out.into_iter().map(|(qf, (dg, u))| (qf, dg, u)).collect()
}

pub(crate) fn merge_unit_into(dst: &mut ExtractedUnit, src: ExtractedUnit) {
    let mut node_idx: HashMap<String, usize> = dst
        .nodes
        .iter()
        .enumerate()
        .map(|(i, n)| (n.node_id.clone(), i))
        .collect();
    for n in src.nodes {
        if let Some(&i) = node_idx.get(&n.node_id) {
            if should_replace_node(&dst.nodes[i], &n) {
                dst.nodes[i] = n;
            }
        } else {
            node_idx.insert(n.node_id.clone(), dst.nodes.len());
            dst.nodes.push(n);
        }
    }

    let mut edge_idx: HashMap<(String, String, EdgeRelation), usize> = dst
        .edges
        .iter()
        .enumerate()
        .map(|(i, e)| ((e.src_id.clone(), e.dst_id.clone(), e.relation), i))
        .collect();
    for e in src.edges {
        let key = (e.src_id.clone(), e.dst_id.clone(), e.relation);
        if let Some(&i) = edge_idx.get(&key) {
            let cur = &mut dst.edges[i];
            if e.meta_json != "{}" && !e.meta_json.is_empty() {
                cur.meta_json = merge_json_objects(&cur.meta_json, &e.meta_json);
            }
            if !e.evidence.is_empty() && cur.evidence.is_empty() {
                cur.evidence = e.evidence;
            }
        } else {
            edge_idx.insert(key, dst.edges.len());
            dst.edges.push(e);
        }
    }

    let mut seen_reg: BTreeSet<String> = dst.regions.iter().map(|r| r.region_id.clone()).collect();
    for r in src.regions {
        if seen_reg.insert(r.region_id.clone()) {
            dst.regions.push(r);
        }
    }
}

fn should_replace_node(existing: &NodeRow, incoming: &NodeRow) -> bool {
    if existing.node_id.starts_with("table:") {
        let ex_rich = existing.meta_json.contains("\"source_files\"");
        let in_rich = incoming.meta_json.contains("\"source_files\"");
        if ex_rich && !in_rich {
            return false;
        }
    }
    true
}

fn merge_json_objects(base: &str, overlay: &str) -> String {
    let (Ok(Value::Object(mut b)), Ok(Value::Object(o))) = (
        serde_json::from_str::<Value>(base),
        serde_json::from_str::<Value>(overlay),
    ) else {
        return overlay.to_string();
    };
    for (k, v) in o {
        b.insert(k, v);
    }
    Value::Object(b).to_string()
}

pub(crate) fn load_active_repos(root: &Path, store: &Store) -> Vec<(String, PathBuf)> {
    let mut repos = vec![(String::new(), normalize_disk_path(root))];
    let peers: Vec<(String, String)> = store
        .conn()
        .query_row(
            "SELECT value FROM meta WHERE key = 'active_peers_json'",
            [],
            |r| r.get::<_, String>(0),
        )
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    for (alias, dir) in peers {
        repos.push((alias, normalize_disk_path(&PathBuf::from(dir))));
    }
    repos
}

pub(crate) fn split_qfile_alias(qf: &str) -> (&str, &str) {
    match qf.split_once(':') {
        Some((a, r)) if !a.is_empty() && !a.contains(['/', '\\']) => (a, r),
        _ => ("", qf),
    }
}
