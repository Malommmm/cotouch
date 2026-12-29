use crate::extractors::{
    canonicalize_http_path, is_external_url, normalize_disk_path, GatewayRewriteChain,
};
use crate::indexer::{has_own_git, is_pruned_rel_path, run_git_isolated, strip_alias};
use crate::indexer_m2::{load_active_repos, split_qfile_alias};
use crate::ledger::{
    parse_semantic_diff, removed_mentions_http_path, semantic_code_fp, FileDiffHunks,
};
use crate::schema::{
    ChecklistSeverity, Confidence, EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, Provenance,
};
use crate::{Result, Store};
use rusqlite::params;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::{
    fs,
    path::{Path, PathBuf},
};

const HTTP_VERBS: &[&str] = &["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"];

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BriefHit {
    pub node_id: String,
    pub file: String,
    pub kind: NodeKind,
    pub role: NodeRole,
    pub name: String,
    pub start_line: usize,
    pub end_line: usize,
    pub rrf_score: f64,
    pub ppr_score: f64,
    pub bm25_rank: Option<usize>,
    pub via_relations: Vec<EdgeRelation>,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TableWriterInfo {
    pub table: String,
    pub writer_node_id: String,
    pub file: String,
    pub start_line: usize,
    pub is_deferred: bool,
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BriefReport {
    pub query: String,
    pub seeds: Vec<String>,
    pub coupled_hits: Vec<BriefHit>,
    pub path_trace: Vec<String>,
    pub table_writers: Vec<TableWriterInfo>,
    pub affected_tests: Vec<NodeRow>,
    pub active_requirements: Vec<String>,
    pub blind_spots: Vec<NodeRow>,
}
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckOptions {
    pub all: bool,
    pub git_range: Option<String>,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckFinding {
    pub severity: ChecklistSeverity,
    pub code: String,
    pub target_file: String,
    pub start_line: usize,
    pub end_line: usize,
    pub item_key: String,
    pub message: String,
    pub related_files: Vec<String>,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckReport {
    pub all_mode: bool,
    pub touched_files: Vec<String>,
    pub findings: Vec<CheckFinding>,
    pub high_count: usize,
    pub medium_count: usize,
    #[serde(default)]
    pub suppressed_count: usize,
}
pub(crate) struct GraphSnap {
    pub(crate) nodes: BTreeMap<String, NodeRow>,
    pub(crate) edges: Vec<EdgeRow>,
    pub(crate) file_nodes: HashMap<String, Vec<String>>,
    adj: HashMap<String, Vec<(String, Option<EdgeRelation>, f64)>>,
}

pub(crate) fn mk_finding(
    sev: ChecklistSeverity,
    code: &str,
    loc: (&str, usize, usize),
    key: String,
    msg: String,
    related: Vec<String>,
) -> CheckFinding {
    CheckFinding {
        severity: sev,
        code: code.into(),
        target_file: loc.0.into(),
        start_line: loc.1,
        end_line: loc.2,
        item_key: key,
        message: msg,
        related_files: related,
    }
}

pub fn run_brief(
    store: &Store,
    target_or_query: &str,
    to_dst: Option<&str>,
) -> Result<BriefReport> {
    let g = load_graph(store)?;
    let bm25_ranks = query_fts5_bm25(store, target_or_query, &g)?;
    let seeds = resolve_seeds(target_or_query, &g, &bm25_ranks);
    let ppr_scores = local_push_ppr(&g, &seeds, 0.20, 1e-4);

    let mut ppr_order: Vec<(&String, &f64)> =
        ppr_scores.iter().filter(|(_, s)| **s > 0.0).collect();
    ppr_order.sort_by(|a, b| b.1.total_cmp(a.1).then_with(|| a.0.cmp(b.0)));
    let ppr_ranks: HashMap<&str, usize> = ppr_order
        .iter()
        .enumerate()
        .map(|(i, (id, _))| (id.as_str(), i + 1))
        .collect();
    let cand_ids: BTreeSet<&str> = ppr_ranks
        .keys()
        .copied()
        .chain(bm25_ranks.keys().map(String::as_str))
        .filter(|id| g.nodes.contains_key(*id))
        .collect();

    let (mut coupled_hits, mut scored_tests) = (Vec::new(), Vec::new());
    for id in cand_ids {
        let n = &g.nodes[id];
        let (ppr, b_rk) = (
            ppr_scores.get(id).copied().unwrap_or(0.0),
            bm25_ranks.get(id).copied(),
        );
        let rrf = ppr_ranks.get(id).map_or(0.0, |r| 1.0 / (60.0 + *r as f64))
            + b_rk.map_or(0.0, |r| 1.0 / (60.0 + r as f64));
        if n.kind == NodeKind::TestCase {
            scored_tests.push((rrf, n.clone()));
            continue;
        }
        if is_unresolved(n) {
            continue;
        }
        let rels: BTreeSet<_> = g
            .adj
            .get(id)
            .into_iter()
            .flatten()
            .filter_map(|(nb, ropt, _)| {
                ropt.filter(|_| ppr_scores.contains_key(nb) || seeds.contains(nb))
            })
            .collect();
        coupled_hits.push(BriefHit {
            node_id: n.node_id.clone(),
            file: n.file.clone(),
            kind: n.kind,
            role: n.role,
            name: n.name.clone(),
            start_line: n.start_line,
            end_line: n.end_line,
            rrf_score: rrf,
            ppr_score: ppr,
            bm25_rank: b_rk,
            via_relations: rels.into_iter().collect(),
        });
    }
    coupled_hits.sort_by(|a, b| {
        b.rrf_score
            .total_cmp(&a.rrf_score)
            .then_with(|| b.ppr_score.total_cmp(&a.ppr_score))
            .then_with(|| a.node_id.cmp(&b.node_id))
    });
    coupled_hits.truncate(30);

    let active_set: HashSet<&str> = seeds
        .iter()
        .map(String::as_str)
        .chain(coupled_hits.iter().map(|h| h.node_id.as_str()))
        .collect();
    let active_files: BTreeSet<String> = active_set
        .iter()
        .filter_map(|id| g.nodes.get(*id).map(|n| n.file.clone()))
        .filter(|f| !f.is_empty())
        .collect();

    for e in g.edges.iter().filter(|e| {
        e.relation == EdgeRelation::TestsTarget && active_set.contains(e.dst_id.as_str())
    }) {
        if let Some(tn) = g
            .nodes
            .get(&e.src_id)
            .filter(|t| !scored_tests.iter().any(|(_, x)| x.node_id == t.node_id))
        {
            scored_tests.push((0.01, tn.clone()));
        }
    }
    scored_tests.sort_by(|a, b| {
        b.0.total_cmp(&a.0)
            .then_with(|| a.1.node_id.cmp(&b.1.node_id))
    });
    let affected_tests = scored_tests.into_iter().map(|(_, n)| n).collect();

    let (mut table_writers, mut seen_tw) = (Vec::new(), HashSet::new());
    for e in g.edges.iter().filter(|e| {
        e.relation == EdgeRelation::WritesTable
            && (active_set.contains(e.dst_id.as_str()) || active_set.contains(e.src_id.as_str()))
    }) {
        let tbl = e
            .dst_id
            .strip_prefix("table:")
            .unwrap_or(&e.dst_id)
            .to_string();
        if seen_tw.insert((tbl.clone(), e.src_id.clone())) {
            let wn = g.nodes.get(&e.src_id);
            let def = wn.is_some_and(|n| {
                n.role == NodeRole::JobConsumer
                    || n.meta_json.contains("\"deferred\":true")
                    || n.meta_json.contains("\"async\":true")
            });
            table_writers.push(TableWriterInfo {
                table: tbl,
                writer_node_id: e.src_id.clone(),
                file: wn.map_or_else(String::new, |n| n.file.clone()),
                start_line: wn.map_or(0, |n| n.start_line),
                is_deferred: def,
            });
        }
    }
    table_writers.sort_by(|a, b| (&a.table, &a.writer_node_id).cmp(&(&b.table, &b.writer_node_id)));

    let blind_spots = g
        .nodes
        .values()
        .filter(|n| {
            n.confidence == Confidence::BlindSpot
                && (active_files.contains(&n.file) || active_set.contains(n.node_id.as_str()))
        })
        .cloned()
        .collect();
    let active_requirements = query_requirements_for_files(store, &active_files)?;
    let path_trace = match to_dst.map(str::trim).filter(|s| !s.is_empty()) {
        Some(dq) => bfs_shortest_path(
            &g,
            &seeds,
            &resolve_seeds(dq, &g, &query_fts5_bm25(store, dq, &g)?),
        ),
        None => Vec::new(),
    };
    Ok(BriefReport {
        query: target_or_query.into(),
        seeds,
        coupled_hits,
        path_trace,
        table_writers,
        affected_tests,
        active_requirements,
        blind_spots,
    })
}

pub fn run_check(root: &Path, store: &Store, opts: &CheckOptions) -> Result<CheckReport> {
    let (touched_files, diff_by_file) = if opts.all {
        (Vec::new(), HashMap::new())
    } else {
        collect_semantic_touched_files(root, store, opts.git_range.as_deref())?
    };
    if !opts.all && touched_files.is_empty() {
        return Ok(CheckReport {
            all_mode: false,
            touched_files,
            findings: Vec::new(),
            high_count: 0,
            medium_count: 0,
            suppressed_count: 0,
        });
    }
    let touched_set: HashSet<&str> = touched_files.iter().map(String::as_str).collect();
    let mig_touched: Vec<String> = touched_files
        .iter()
        .filter(|f| {
            let l = strip_alias(f).to_ascii_lowercase();
            l.ends_with(".sql") && l.split('/').any(|s| s == "migrations")
        })
        .cloned()
        .collect();
    let g = load_graph(store)?;
    let has_tauri_cmd = g
        .nodes
        .values()
        .any(|n| !is_unresolved(n) && n.kind == NodeKind::TauriCmd);
    let has_js_frontend = has_tauri_cmd
        || store
            .conn()
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM file_digests WHERE lower(file) LIKE '%.vue' OR lower(file) LIKE '%.svelte' OR lower(file) LIKE '%.ts' OR lower(file) LIKE '%.tsx' OR lower(file) LIKE '%.jsx' OR lower(file) LIKE '%.js')",
                [],
                |r| r.get::<_, i64>(0),
            )
            .unwrap_or(0)
            > 0;
    let has_rust_be = has_tauri_cmd
        || g.nodes
            .values()
            .any(|n| !is_unresolved(n) && n.provenance == Provenance::Syn);
    let has_openapi_file: i64 = store.conn().query_row("SELECT EXISTS(SELECT 1 FROM file_digests WHERE lower(file) LIKE '%openapi.%' OR lower(file) LIKE '%swagger.%')", [], |r| r.get(0)).unwrap_or(0);
    let has_http_be = has_openapi_file > 0
        || g.nodes.values().any(|n| {
            !is_unresolved(n)
                && ((n.kind == NodeKind::Endpoint
                    && n.node_id.starts_with("api:")
                    && !n.node_id.starts_with("api:GRPC:"))
                    || n.provenance == Provenance::Openapi
                    || (n.provenance == Provenance::Treesitter && n.role == NodeRole::Controller)
                    || (n.provenance == Provenance::Oxc
                        && matches!(n.role, NodeRole::Controller | NodeRole::Service))
                    || (n.provenance == Provenance::Syn && !has_tauri_cmd))
        });
    let gw_chain = if g.edges.iter().any(|e| {
        e.relation == EdgeRelation::CallsHttp && g.nodes.get(&e.dst_id).is_none_or(is_unresolved)
    }) {
        GatewayRewriteChain::discover(&load_active_repos(root, store))
            .map(|(c, _)| c)
            .unwrap_or_default()
    } else {
        GatewayRewriteChain::default()
    };

    let mut out_edges: HashMap<&str, Vec<&EdgeRow>> = HashMap::new();
    for e in &g.edges {
        out_edges.entry(e.src_id.as_str()).or_default().push(e);
    }
    let mut findings = Vec::new();
    let touches_any =
        |fs: &[String]| opts.all || fs.iter().any(|f| touched_set.contains(f.as_str()));

    for e in &g.edges {
        match e.relation {
            EdgeRelation::TauriInvoke => {
                let Some(caller) = g.nodes.get(&e.src_id) else {
                    continue;
                };
                let cmd_opt = g.nodes.get(&e.dst_id).filter(|n| !is_unresolved(n));
                let rel_files = non_empty_files(&[&caller.file, cmd_opt.map_or("", |n| &n.file)]);
                if cmd_opt.is_some() && !touches_any(&rel_files) {
                    continue;
                }
                let (sent, cloc) = (
                    json_str_set(&caller.meta_json, "arg_keys"),
                    (&caller.file[..], caller.start_line, caller.end_line),
                );
                match cmd_opt {
                    None if has_rust_be => {
                        let mut rfs = rel_files;
                        if !opts.all && !touches_any(&rfs) {
                            for (tf, diff) in &diff_by_file {
                                if diff.removed_text.contains(&caller.name) {
                                    rfs.push(tf.clone());
                                }
                            }
                        }
                        if touches_any(&rfs) {
                            findings.push(mk_finding(
                                ChecklistSeverity::High,
                                "TAURI_ARG_MISMATCH",
                                cloc,
                                format!("break:TAURI_ARG_MISMATCH:{}", caller.node_id),
                                format!("unresolved #[tauri::command] '{}'", caller.name),
                                rfs,
                            ));
                        }
                    }
                    Some(cmd) => {
                        let exp = json_str_set(&cmd.meta_json, "expected_args");
                        let req = if parse_json(&cmd.meta_json)
                            .is_some_and(|v| v.get("required_args").is_some())
                        {
                            json_str_set(&cmd.meta_json, "required_args")
                        } else {
                            exp.clone()
                        };
                        let exact = parse_json(&caller.meta_json)
                            .and_then(|v| v.get("args_exact")?.as_bool())
                            .unwrap_or(true);
                        if !(sent.is_subset(&exp) && (!exact || req.is_subset(&sent))) {
                            findings.push(mk_finding(
                                ChecklistSeverity::High,
                                "TAURI_ARG_MISMATCH",
                                cloc,
                                format!("break:TAURI_ARG_MISMATCH:{}", caller.node_id),
                                format!(
                                    "invoke('{}') sent {:?} != expected {:?} (required {:?}, {})",
                                    cmd.name, sent, exp, req, cmd.file
                                ),
                                rel_files,
                            ));
                        }
                        check_dto_mismatch(
                            &g,
                            &out_edges,
                            caller,
                            cmd,
                            &sent,
                            true,
                            &touched_set,
                            opts.all,
                            &mut findings,
                        );
                    }
                    None => {}
                }
            }
            EdgeRelation::CallsHttp => {
                let Some(caller) = g.nodes.get(&e.src_id) else {
                    continue;
                };
                let Some((m, path)) = e
                    .dst_id
                    .strip_prefix("api:")
                    .and_then(|s| s.split_once(':'))
                    .filter(|(_, p)| !is_external_url(p))
                else {
                    continue;
                };
                let mut cands = vec![path.to_string()];
                let mut ep_opt = g
                    .nodes
                    .get(&e.dst_id)
                    .filter(|n| !is_unresolved(n))
                    .or_else(|| {
                        g.nodes
                            .get(&format!("api:ANY:{path}"))
                            .filter(|n| !is_unresolved(n))
                    });
                if ep_opt.is_none() {
                    let (fe_alias, _) = split_qfile_alias(&caller.file);
                    let mut seen_c: HashSet<String> = cands.iter().cloned().collect();
                    for c in gw_chain.expand_fe_url_candidates(fe_alias, path) {
                        if seen_c.insert(c.clone()) {
                            cands.push(c);
                        }
                    }
                    if let Some(raw_p) = parse_json(&caller.meta_json)
                        .and_then(|v| v.get("raw_path")?.as_str().map(String::from))
                        .filter(|s| !s.is_empty() && !is_external_url(s))
                    {
                        for c in gw_chain.expand_fe_url_candidates(fe_alias, &raw_p) {
                            if seen_c.insert(c.clone()) {
                                cands.push(c);
                            }
                        }
                    }
                    for cand in &cands {
                        ep_opt = g
                            .nodes
                            .get(&format!("api:{m}:{cand}"))
                            .filter(|n| !is_unresolved(n))
                            .or_else(|| {
                                g.nodes
                                    .get(&format!("api:ANY:{cand}"))
                                    .filter(|n| !is_unresolved(n))
                            });
                        if ep_opt.is_some() {
                            break;
                        }
                    }
                    if ep_opt.is_none() {
                        for cand in &cands {
                            ep_opt = crate::check_rules_m2::server_actions::match_param_endpoint(
                                &g, m, cand,
                            );
                            if ep_opt.is_some() {
                                break;
                            }
                        }
                    }
                }
                match ep_opt {
                    None => {
                        let mut rel_files = non_empty_files(&[&caller.file]);
                        let mut deleted_in_diff = false;
                        if !opts.all {
                            for (tf, diff) in &diff_by_file {
                                if cands
                                    .iter()
                                    .any(|c| removed_mentions_http_path(tf, &diff.removed_text, c))
                                {
                                    deleted_in_diff = true;
                                    if !rel_files.contains(tf) {
                                        rel_files.push(tf.clone());
                                    }
                                }
                            }
                        }
                        if (has_http_be || deleted_in_diff) && touches_any(&rel_files) {
                            findings.push(mk_finding(
                                ChecklistSeverity::High,
                                "FE_ORPHAN_API",
                                (&caller.file, caller.start_line, caller.end_line),
                                format!("break:FE_ORPHAN_API:{}", caller.node_id),
                                format!("orphan HTTP call {m} {path} has no backend endpoint"),
                                rel_files,
                            ));
                        }
                    }
                    Some(ep) => check_dto_mismatch(
                        &g,
                        &out_edges,
                        caller,
                        ep,
                        &json_str_set(&caller.meta_json, "payload_fields"),
                        false,
                        &touched_set,
                        opts.all,
                        &mut findings,
                    ),
                }
            }
            EdgeRelation::CochangesWith if !opts.all && opts.git_range.is_none() => {
                if let (Some(src), Some(dst)) = (
                    e.src_id.strip_prefix("file:"),
                    e.dst_id.strip_prefix("file:"),
                ) {
                    if touched_set.contains(src) && !touched_set.contains(dst) {
                        findings.push(mk_finding(
                            ChecklistSeverity::Medium,
                            "COCHANGE_REMINDER",
                            (dst, 1, 1),
                            format!("remind:COCHANGE:{src}->{dst}"),
                            format!("{dst} historically co-changes with {src} ({})", e.evidence),
                            vec![src.into()],
                        ));
                    }
                }
            }
            _ => {}
        }
    }

    let mut js_boundary_dsts: HashSet<&str> = HashSet::new();
    let mut incoming_files_by_dst: HashMap<&str, Vec<&str>> = HashMap::new();
    for e in &g.edges {
        if matches!(
            e.relation,
            EdgeRelation::AcceptsType | EdgeRelation::ReturnsType | EdgeRelation::EmbedsStruct
        ) {
            js_boundary_dsts.insert(e.dst_id.as_str());
        }
        if let Some(sn) = g.nodes.get(&e.src_id).filter(|x| !x.file.is_empty()) {
            incoming_files_by_dst
                .entry(e.dst_id.as_str())
                .or_default()
                .push(sn.file.as_str());
        }
    }

    for n in g.nodes.values() {
        if n.kind == NodeKind::MacroCall {
            if let Some(drifts) = parse_json(&n.meta_json)
                .and_then(|v| v.get("sqlx_schema_drift")?.as_array().cloned())
                .filter(|a| !a.is_empty())
            {
                let mut rfiles = non_empty_files(&[&n.file]);
                rfiles.extend(mig_touched.iter().cloned());
                for tbl in drifts
                    .iter()
                    .filter_map(|d| d.get("table").and_then(Value::as_str))
                {
                    if let Some(tn) = g
                        .nodes
                        .get(&format!("table:{tbl}"))
                        .filter(|x| !x.file.is_empty())
                    {
                        if !rfiles.contains(&tn.file) {
                            rfiles.push(tn.file.clone());
                        }
                    }
                }
                if touches_any(&rfiles) {
                    let cols: Vec<String> = drifts
                        .iter()
                        .map(|d| {
                            format!(
                                "{}.{}",
                                d.get("table").and_then(Value::as_str).unwrap_or("?"),
                                d.get("missing_column")
                                    .and_then(Value::as_str)
                                    .unwrap_or("?")
                            )
                        })
                        .collect();
                    findings.push(mk_finding(
                        ChecklistSeverity::High,
                        "SQLX_SCHEMA_DRIFT",
                        (&n.file, n.start_line, n.end_line),
                        format!("break:SQLX_SCHEMA_DRIFT:{}", n.node_id),
                        format!(
                            "SQLx query references missing schema columns: {}",
                            cols.join(", ")
                        ),
                        rfiles,
                    ));
                }
            }
        }
        if matches!(n.kind, NodeKind::TauriCmd | NodeKind::TypeContract)
            && !is_unresolved(n)
            && !is_any_lang_test_file(&n.file)
        {
            let risks = json_str_set(&n.meta_json, "js_precision_risks");
            if risks.is_empty() {
                continue;
            }
            let risk_in_diff = opts.all
                || diff_by_file.get(&n.file).is_some_and(|d| {
                    d.is_new_file
                        || risks.iter().any(|rf| {
                            let sn = crate::check_rules_m2::camel_to_snake_lower(rf);
                            crate::check_rules_m2::text_has_ident(&d.added_text, rf)
                                || crate::check_rules_m2::text_has_ident(&d.added_text, &sn)
                        })
                });
            if !risk_in_diff {
                continue;
            }
            let crosses_js = opts.all
                || n.kind == NodeKind::TauriCmd
                || (has_js_frontend && js_boundary_dsts.contains(n.node_id.as_str()));
            if !crosses_js {
                continue;
            }
            let mut rfiles = non_empty_files(&[&n.file]);
            if let Some(srcs) = incoming_files_by_dst.get(n.node_id.as_str()) {
                for &sf in srcs {
                    if !rfiles.iter().any(|x| x == sf) {
                        rfiles.push(sf.to_string());
                    }
                }
            }
            if touches_any(&rfiles) {
                findings.push(mk_finding(ChecklistSeverity::Medium, "JS_PRECISION_LOSS_RISK", (&n.file, n.start_line, n.end_line), format!("remind:JS_PRECISION_LOSS_RISK:{}", n.node_id), format!("64/128-bit integer fields {:?} on {} risk >2^53-1 JS Number precision loss", risks, n.name), rfiles));
            }
        }
    }

    let suppressed_count = crate::check_rules_m2::evaluate_m2_rules(
        root,
        store,
        &g,
        opts,
        &touched_files,
        &diff_by_file,
        &mut findings,
    )?;

    findings.sort_by(|a, b| {
        (&a.severity, &a.code, &a.item_key).cmp(&(&b.severity, &b.code, &b.item_key))
    });
    findings.dedup_by(|a, b| a.item_key == b.item_key);
    let high_count = findings
        .iter()
        .filter(|f| f.severity == ChecklistSeverity::High)
        .count();
    let medium_count = findings.len() - high_count;
    Ok(CheckReport {
        all_mode: opts.all,
        touched_files,
        findings,
        high_count,
        medium_count,
        suppressed_count,
    })
}

#[allow(clippy::too_many_arguments)]
fn check_dto_mismatch(
    g: &GraphSnap,
    out_edges: &HashMap<&str, Vec<&EdgeRow>>,
    caller: &NodeRow,
    target: &NodeRow,
    payload: &BTreeSet<String>,
    is_tauri: bool,
    touched_set: &HashSet<&str>,
    all_mode: bool,
    out: &mut Vec<CheckFinding>,
) {
    let t_outs = out_edges
        .get(target.node_id.as_str())
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    let (cloc, mut base_files) = (
        (&caller.file[..], caller.start_line, caller.end_line),
        non_empty_files(&[&caller.file, &target.file]),
    );
    let untyped_body = target.meta_json.contains("\"accepts_untyped_body\":true");
    if !is_tauri && !payload.is_empty() && !untyped_body {
        let (mut be_fields, mut req_inc) = (BTreeSet::new(), false);
        for te in t_outs.iter().filter(|e| {
            e.relation == EdgeRelation::AcceptsType && !e.meta_json.contains("\"source\":\"path\"")
        }) {
            let (fs, df, inc) = collect_dto_fields(g, out_edges, &te.dst_id, &mut HashSet::new());
            req_inc |= inc;
            be_fields.extend(fs);
            for f in df {
                if !base_files.contains(&f) {
                    base_files.push(f);
                }
            }
        }
        if !req_inc
            && !be_fields.is_empty()
            && (all_mode || base_files.iter().any(|f| touched_set.contains(f.as_str())))
        {
            let miss: Vec<&String> = payload.difference(&be_fields).collect();
            if !miss.is_empty() {
                out.push(mk_finding(
                    ChecklistSeverity::High,
                    "DTO_FIELD_MISSING",
                    cloc,
                    format!("break:DTO_FIELD_MISSING:req:{}", caller.node_id),
                    format!(
                        "payload fields {:?} missing on backend request DTO for {}",
                        miss, target.name
                    ),
                    base_files.clone(),
                ));
            }
        }
    }
    for ce in out_edges
        .get(caller.node_id.as_str())
        .into_iter()
        .flatten()
        .filter(|e| e.relation == EdgeRelation::ReturnsType)
    {
        let (fe_ret, fe_files, _) =
            collect_dto_fields(g, out_edges, &ce.dst_id, &mut HashSet::new());
        if fe_ret.is_empty() {
            continue;
        }
        let (mut be_ret, mut rfiles, mut be_inc) = (BTreeSet::new(), base_files.clone(), false);
        for f in fe_files {
            if !rfiles.contains(&f) {
                rfiles.push(f);
            }
        }
        for te in t_outs
            .iter()
            .filter(|e| e.relation == EdgeRelation::ReturnsType && e.dst_id != ce.dst_id)
        {
            let (fs, df, inc) = collect_dto_fields(g, out_edges, &te.dst_id, &mut HashSet::new());
            be_inc |= inc;
            be_ret.extend(fs);
            for f in df {
                if !rfiles.contains(&f) {
                    rfiles.push(f);
                }
            }
        }
        if !be_inc
            && !be_ret.is_empty()
            && (all_mode || rfiles.iter().any(|f| touched_set.contains(f.as_str())))
        {
            let miss: Vec<&String> = fe_ret.difference(&be_ret).collect();
            if !miss.is_empty() {
                out.push(mk_finding(
                    ChecklistSeverity::High,
                    "DTO_FIELD_MISSING",
                    cloc,
                    format!(
                        "break:DTO_FIELD_MISSING:resp:{}:{}",
                        caller.node_id, ce.dst_id
                    ),
                    format!(
                        "FE DTO {} expects fields {:?} missing on backend {}",
                        ce.dst_id, miss, target.name
                    ),
                    rfiles,
                ));
            }
        }
    }
}

fn collect_dto_fields(
    g: &GraphSnap,
    out_edges: &HashMap<&str, Vec<&EdgeRow>>,
    id: &str,
    vis: &mut HashSet<String>,
) -> (BTreeSet<String>, Vec<String>, bool) {
    if !vis.insert(id.into()) {
        return (BTreeSet::new(), Vec::new(), false);
    }
    let Some(n) = g.nodes.get(id).filter(|n| !is_unresolved(n)) else {
        let is_enum = id
            .strip_prefix("type:")
            .and_then(|s| g.nodes.get(&format!("enum:{s}")))
            .is_some_and(|e| !is_unresolved(e));
        return (BTreeSet::new(), Vec::new(), !is_enum);
    };
    if n.kind != NodeKind::TypeContract {
        return (BTreeSet::new(), non_empty_files(&[&n.file]), false);
    }
    let (mut fields, mut files, mut inc) = (
        json_str_set(&n.meta_json, "fields"),
        non_empty_files(&[&n.file]),
        n.meta_json.contains("\"untyped_flatten\":true"),
    );
    for e in out_edges
        .get(id)
        .into_iter()
        .flatten()
        .filter(|e| e.relation == EdgeRelation::EmbedsStruct)
    {
        let (sf, sfl, sinc) = collect_dto_fields(g, out_edges, &e.dst_id, vis);
        fields.extend(sf);
        files.extend(sfl);
        inc |= sinc;
    }
    (fields, files, inc)
}

fn load_graph(store: &Store) -> Result<GraphSnap> {
    let (mut nodes, mut file_nodes, mut adj) = (
        BTreeMap::new(),
        HashMap::<String, Vec<String>>::new(),
        HashMap::<String, Vec<(String, Option<EdgeRelation>, f64)>>::new(),
    );
    for nr in store.conn().prepare("SELECT node_id, file, kind, role, name, start_line, end_line, platform_tag, provenance, confidence, meta_json FROM nodes")?
        .query_map([], |r| Ok(NodeRow { node_id: r.get(0)?, file: r.get(1)?, kind: r.get(2)?, role: r.get(3)?, name: r.get(4)?, start_line: r.get(5)?, end_line: r.get(6)?, platform_tag: r.get(7)?, provenance: r.get(8)?, confidence: r.get(9)?, meta_json: r.get(10)? }))? {
        let n = nr?;
        if !n.file.is_empty() { file_nodes.entry(n.file.clone()).or_default().push(n.node_id.clone()); }
        nodes.insert(n.node_id.clone(), n);
    }
    let edges: Vec<EdgeRow> = store
        .conn()
        .prepare("SELECT src_id, dst_id, relation, confidence, evidence, meta_json FROM edges")?
        .query_map([], |r| {
            Ok(EdgeRow {
                src_id: r.get(0)?,
                dst_id: r.get(1)?,
                relation: r.get(2)?,
                confidence: r.get(3)?,
                evidence: r.get(4)?,
                meta_json: r.get(5)?,
            })
        })?
        .collect::<std::result::Result<_, _>>()?;
    for e in &edges {
        let w = if e.relation == EdgeRelation::CochangesWith {
            0.45
        } else {
            1.0
        };
        adj.entry(e.src_id.clone())
            .or_default()
            .push((e.dst_id.clone(), Some(e.relation), w));
        adj.entry(e.dst_id.clone())
            .or_default()
            .push((e.src_id.clone(), Some(e.relation), w));
    }
    for (file, nids) in &file_nodes {
        let fid = format!("file:{file}");
        if nodes.contains_key(&fid) {
            for nid in nids.iter().filter(|id| *id != &fid) {
                adj.entry(fid.clone())
                    .or_default()
                    .push((nid.clone(), None, 0.6));
                adj.entry(nid.clone())
                    .or_default()
                    .push((fid.clone(), None, 0.6));
            }
        }
    }
    Ok(GraphSnap {
        nodes,
        edges,
        file_nodes,
        adj,
    })
}

fn query_fts5_bm25(
    store: &Store,
    raw_query: &str,
    g: &GraphSnap,
) -> Result<HashMap<String, usize>> {
    let toks: Vec<&str> = raw_query
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|t| !t.is_empty())
        .take(16)
        .collect();
    if toks.is_empty() {
        return Ok(HashMap::new());
    }
    let fts_expr = toks
        .iter()
        .map(|t| format!("\"{}\"", t.replace('"', "\"\"")))
        .collect::<Vec<_>>()
        .join(" OR ");
    let mut hits: Vec<(String, String)> = store.conn().prepare("SELECT target_id, file FROM lex_fts WHERE lex_fts MATCH ?1 ORDER BY bm25(lex_fts) ASC LIMIT 40")?
        .query_map(params![fts_expr], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<_, _>>()?;
    if hits.len() < 5 {
        for cjk in toks.iter().filter(|t| !t.is_ascii()) {
            let pat = format!("%{cjk}%");
            hits.extend(store.conn().prepare("SELECT target_id, file FROM lex_fts WHERE symbols LIKE ?1 OR tokens LIKE ?1 LIMIT 20")?
                .query_map(params![pat], |r| Ok((r.get(0)?, r.get(1)?)))?.collect::<std::result::Result<Vec<_>, _>>()?);
        }
    }
    let (mut ranks, mut r) = (HashMap::new(), 1usize);
    for (tid, file) in hits {
        if g.nodes.contains_key(&tid) {
            if !ranks.contains_key(&tid) {
                ranks.insert(tid, r);
                r += 1;
            }
        } else if !file.is_empty() {
            for nid in g.file_nodes.get(&file).into_iter().flatten() {
                if !ranks.contains_key(nid) {
                    ranks.insert(nid.clone(), r);
                    r += 1;
                }
            }
        }
    }
    Ok(ranks)
}

fn resolve_seeds(
    raw_query: &str,
    g: &GraphSnap,
    bm25_ranks: &HashMap<String, usize>,
) -> Vec<String> {
    let (q, mut seeds) = (raw_query.trim(), BTreeSet::new());
    if g.nodes.contains_key(q) {
        seeds.insert(q.into());
    }
    if let Some(tn) = q.strip_prefix("type:") {
        let fe = format!("type:fe:{tn}");
        if g.nodes.contains_key(&fe) {
            seeds.insert(fe);
        }
    }
    if let Some((m, p)) = q.split_once(char::is_whitespace) {
        if HTTP_VERBS.contains(&m.to_ascii_uppercase().as_str()) && p.trim().starts_with('/') {
            let aid = format!(
                "api:{}:{}",
                m.to_ascii_uppercase(),
                canonicalize_http_path(p.trim())
            );
            if g.nodes.contains_key(&aid) {
                seeds.insert(aid);
            }
        }
    }
    let q_file = q.split_once("::").map_or(q, |(f, _)| f).replace('\\', "/");
    let q_clean = q_file.trim_start_matches("./");
    for cand in [
        format!("table:{}", q.to_ascii_lowercase()),
        format!("tauri_cmd:{q}"),
        format!("file:{q_clean}"),
    ] {
        if g.nodes.contains_key(&cand) {
            seeds.insert(cand);
        }
    }
    for n in g.nodes.values() {
        if n.name == q
            || (!q_clean.is_empty()
                && (n.file == q_clean
                    || n.file.ends_with(&format!("/{q_clean}"))
                    || n.file.ends_with(&format!(":{q_clean}"))))
        {
            seeds.insert(n.node_id.clone());
        }
    }
    if seeds.is_empty() {
        let mut ord: Vec<(&String, &usize)> = bm25_ranks.iter().collect();
        ord.sort_by_key(|(_, rk)| **rk);
        for (id, _) in ord.into_iter().take(6) {
            seeds.insert(id.clone());
        }
    }
    seeds.into_iter().collect()
}

fn local_push_ppr(g: &GraphSnap, seeds: &[String], alpha: f64, eps: f64) -> HashMap<String, f64> {
    let mut est = HashMap::new();
    if seeds.is_empty() {
        return est;
    }
    let (init, mut res, mut q, mut in_q, mut steps) = (
        1.0 / (seeds.len() as f64),
        HashMap::new(),
        VecDeque::new(),
        HashSet::new(),
        0usize,
    );
    for s in seeds {
        res.insert(s.clone(), init);
        q.push_back(s.clone());
        in_q.insert(s.clone());
    }
    while let Some(u) = q.pop_front() {
        in_q.remove(&u);
        let r = res.remove(&u).unwrap_or(0.0);
        if r <= 0.0 {
            continue;
        }
        *est.entry(u.clone()).or_insert(0.0) += alpha * r;
        let Some(nbs) = g.adj.get(&u).filter(|v| !v.is_empty()) else {
            continue;
        };
        let sum_w: f64 = nbs.iter().map(|(_, _, w)| *w).sum();
        for (v, _, w) in nbs {
            let e = res.entry(v.clone()).or_insert(0.0);
            *e += (1.0 - alpha) * r * (*w / sum_w);
            let nr = *e;
            if nr / (g.adj.get(v).map_or(1, Vec::len).max(1) as f64) >= eps
                && in_q.insert(v.clone())
            {
                q.push_back(v.clone());
            }
        }
        steps += 1;
        if steps >= 50_000 {
            break;
        }
    }
    for (u, r) in res {
        if r > 0.0 {
            *est.entry(u).or_insert(0.0) += alpha * r;
        }
    }
    est
}

fn bfs_shortest_path(g: &GraphSnap, starts: &[String], goals: &[String]) -> Vec<String> {
    let goal_set: HashSet<&str> = goals.iter().map(String::as_str).collect();
    let (mut prev, mut q, mut hit) = (
        HashMap::<String, Option<(String, Option<EdgeRelation>)>>::new(),
        VecDeque::new(),
        None,
    );
    for s in starts {
        if prev.insert(s.clone(), None).is_none() {
            q.push_back(s.clone());
        }
    }
    while let Some(cur) = q.pop_front() {
        if goal_set.contains(cur.as_str()) {
            hit = Some(cur);
            break;
        }
        for (nb, rel, _) in g.adj.get(&cur).into_iter().flatten() {
            if !prev.contains_key(nb) {
                prev.insert(nb.clone(), Some((cur.clone(), *rel)));
                q.push_back(nb.clone());
            }
        }
    }
    let Some(mut cur) = hit else {
        return Vec::new();
    };
    let mut chain = vec![cur.clone()];
    while let Some(Some((p, rel))) = prev.get(&cur) {
        chain.push(rel.map_or_else(|| p.clone(), |r| format!("{p} --[{r}]--> {cur}")));
        cur = p.clone();
    }
    chain.reverse();
    chain.dedup();
    chain
}

pub(crate) fn query_requirements_for_files(
    store: &Store,
    files: &BTreeSet<String>,
) -> Result<Vec<String>> {
    if files.is_empty() {
        return Ok(Vec::new());
    }
    let mut stmt = store.conn().prepare("SELECT t.req_id, t.version, t.status, t.superseded_by, t.title, t.rule_summary, a.bind_state FROM req_anchors a JOIN req_timeline t ON t.req_id = a.req_id AND t.version = a.req_version WHERE a.file = ?1 AND a.bind_state != 'RETIRED' AND t.status IN ('ACTIVE', 'SUPERSEDED')")?;
    let mut merged: BTreeMap<(String, i64), (u8, bool, String, String, String)> = BTreeMap::new();
    for file in files {
        for row in stmt.query_map(params![file], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, i64>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, String>(4)?,
                r.get::<_, String>(5)?,
                r.get::<_, String>(6)?,
            ))
        })? {
            let (req_id, ver, st, sup_by, title, summary, bind_st) = row?;
            let (rk, rev) = (u8::from(st != "ACTIVE"), bind_st == "NEEDS_REVIEW");
            merged
                .entry((req_id, ver))
                .and_modify(|e| {
                    e.0 = e.0.min(rk);
                    e.1 |= rev;
                })
                .or_insert((rk, rev, sup_by, title, summary));
        }
    }
    let mut items: Vec<_> = merged.into_iter().collect();
    items.sort_by(
        |((id_a, va), (ra, rva, _, _, _)), ((id_b, vb), (rb, rvb, _, _, _))| {
            (ra, !*rva, id_a, std::cmp::Reverse(*va)).cmp(&(
                rb,
                !*rvb,
                id_b,
                std::cmp::Reverse(*vb),
            ))
        },
    );
    Ok(items
        .into_iter()
        .map(|((req_id, ver), (rk, rev, sup_by, title, summary))| {
            let tag = if rk == 0 {
                if rev {
                    "[ACTIVE][NEEDS_REVIEW]".into()
                } else {
                    "[ACTIVE]".into()
                }
            } else if sup_by.is_empty() {
                "[SUPERSEDED]".into()
            } else {
                format!("[SUPERSEDED by {sup_by}]")
            };
            format!("{tag} {req_id}@v{ver}: {title} — {summary}")
        })
        .collect())
}

pub fn is_safe_git_ref(s: &str) -> bool {
    !s.is_empty()
        && !s.starts_with('-')
        && !s.starts_with('.')
        && !s.ends_with('.')
        && !s.contains("..")
        && !s.contains("//")
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '~' | '^' | '_' | '-' | '/'))
}

pub fn is_safe_git_range(raw: &str) -> bool {
    let s = raw.trim();
    if s.is_empty() || s.starts_with('-') {
        return false;
    }
    if let Some((lhs, rhs)) = s.split_once("...") {
        return is_safe_git_ref(lhs) && is_safe_git_ref(rhs);
    }
    if let Some((lhs, rhs)) = s.split_once("..") {
        return is_safe_git_ref(lhs) && is_safe_git_ref(rhs);
    }
    is_safe_git_ref(s)
}

pub fn normalize_git_range(raw: &str) -> Result<String> {
    let s = raw.trim();
    if !is_safe_git_range(s) {
        return Err(format!("invalid git range '{raw}'").into());
    }
    if s.contains("..") {
        Ok(s.to_string())
    } else {
        Ok(format!("{s}..HEAD"))
    }
}

fn collect_semantic_touched_files(
    root: &Path,
    store: &Store,
    git_range: Option<&str>,
) -> Result<(Vec<String>, HashMap<String, FileDiffHunks>)> {
    if git_range.is_some_and(|r| !is_safe_git_range(r)) {
        return Err("invalid git_range (unsafe characters or leading '-')".into());
    }
    let (mut touched, mut diff_map) = (BTreeSet::new(), HashMap::new());
    collect_repo_diff("", root, git_range, &mut touched, &mut diff_map)?;
    if git_range.is_none() {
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
        for (alias, peer_dir) in peers {
            collect_repo_diff(
                &alias,
                &PathBuf::from(peer_dir),
                None,
                &mut touched,
                &mut diff_map,
            )?;
        }
    }
    Ok((touched.into_iter().collect(), diff_map))
}

fn collect_repo_diff(
    alias: &str,
    repo_root: &Path,
    git_range: Option<&str>,
    touched: &mut BTreeSet<String>,
    diff_map: &mut HashMap<String, FileDiffHunks>,
) -> Result<()> {
    let norm_root = normalize_disk_path(repo_root);
    if !has_own_git(repo_root, &norm_root) {
        return Ok(());
    }
    let run_diff = |cmd: &str, extra: &[&str]| {
        let mut args = vec![
            "-c",
            "core.quotepath=false",
            cmd,
            "--unified=0",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--no-color",
            "--no-ext-diff",
        ];
        args.extend_from_slice(extra);
        run_git_isolated(&norm_root, &args)
    };
    let diff_text = match git_range {
        Some(r) if r.contains("..") => match run_diff("diff", &[r]) {
            Ok(txt) => txt,
            Err(orig_err) => {
                resolve_root_or_shallow_diff(&norm_root, r, &run_diff).ok_or(orig_err)??
            }
        },
        Some(r) => run_diff("show", &["--format=", r])?,
        None if run_git_isolated(&norm_root, &["rev-parse", "--verify", "HEAD"]).is_ok() => {
            run_diff("diff", &["HEAD"])?
        }
        None => format!(
            "{}\n{}",
            run_diff("diff", &["--cached"]).unwrap_or_default(),
            run_diff("diff", &[]).unwrap_or_default()
        ),
    };
    parse_semantic_diff(&diff_text, alias, touched, diff_map);
    if git_range.is_none() {
        if let Ok(untracked) = run_git_isolated(
            &norm_root,
            &[
                "-c",
                "core.quotepath=false",
                "ls-files",
                "--others",
                "--exclude-standard",
            ],
        ) {
            for rel in untracked
                .lines()
                .map(str::trim)
                .filter(|l| !l.is_empty())
                .map(|l| l.replace('\\', "/"))
                .filter(|r| !is_pruned_rel_path(r))
            {
                if let Ok(b) = fs::read(norm_root.join(&rel)) {
                    let content = String::from_utf8_lossy(&b).into_owned();
                    if !semantic_code_fp(&rel, &content).is_empty() {
                        let qf = if alias.is_empty() {
                            rel
                        } else {
                            format!("{alias}:{rel}")
                        };
                        let lcnt = content.lines().count().max(1);
                        touched.insert(qf.clone());
                        diff_map.insert(
                            qf,
                            FileDiffHunks {
                                semantic_hunks: vec![(1, lcnt)],
                                body_hunks: vec![(1, lcnt)],
                                removed_text: String::new(),
                                added_text: content,
                                is_new_file: true,
                            },
                        );
                    }
                }
            }
        }
    }
    Ok(())
}

fn resolve_root_or_shallow_diff(
    norm_root: &Path,
    range: &str,
    run_diff: &impl Fn(&str, &[&str]) -> Result<String>,
) -> Option<Result<String>> {
    let (lhs, rhs) = range.split_once("...").or_else(|| range.split_once(".."))?;
    let stem = lhs
        .strip_suffix("~1")
        .or_else(|| lhs.strip_suffix("^1"))
        .or_else(|| lhs.strip_suffix('^'))?;
    if !is_safe_git_ref(stem) || !is_safe_git_ref(rhs) {
        return None;
    }
    let stem_sha = run_git_isolated(
        norm_root,
        &[
            "rev-parse",
            "--verify",
            "--quiet",
            &format!("{stem}^{{commit}}"),
        ],
    )
    .ok()?
    .trim()
    .to_string();
    let rhs_sha = run_git_isolated(
        norm_root,
        &[
            "rev-parse",
            "--verify",
            "--quiet",
            &format!("{rhs}^{{commit}}"),
        ],
    )
    .ok()?
    .trim()
    .to_string();
    let parents =
        run_git_isolated(norm_root, &["rev-list", "--parents", "-n", "1", &stem_sha]).ok()?;
    if parents.split_whitespace().count() != 1 {
        return None;
    }
    let first = match run_diff("show", &["--format=", &stem_sha]) {
        Ok(s) => s,
        Err(e) => return Some(Err(e)),
    };
    if stem_sha == rhs_sha {
        return Some(Ok(first));
    }
    match run_diff("diff", &[&format!("{stem_sha}..{rhs_sha}")]) {
        Ok(rest) => Some(Ok(format!("{first}\n{rest}"))),
        Err(e) => Some(Err(e)),
    }
}

pub(crate) fn is_unresolved(n: &NodeRow) -> bool {
    n.file.is_empty() || n.meta_json.contains("\"unresolved\":true")
}
fn is_any_lang_test_file(qfile: &str) -> bool {
    let norm = format!("/{}", strip_alias(qfile).replace('\\', "/"));
    let orig_base = norm.rsplit('/').next().unwrap_or(&norm);
    let low = norm.to_ascii_lowercase();
    let low_base = low.rsplit('/').next().unwrap_or(&low);
    crate::extractors::is_test_file(&low)
        || ["/src/test/", "/tests/", "/test/"]
            .iter()
            .any(|p| low.contains(p))
        || orig_base.ends_with("Test.java")
        || orig_base.ends_with("Tests.java")
        || orig_base.ends_with("IT.java")
        || orig_base.ends_with("Test.kt")
        || orig_base.ends_with("Tests.kt")
        || low.ends_with("_test.go")
        || low.ends_with("_test.rs")
        || low_base.starts_with("test_")
}

#[cfg(test)]
mod tests {
    use super::is_any_lang_test_file;

    #[test]
    fn test_is_any_lang_test_file_no_domain_false_positives() {
        for prod in [
            "src/main/java/acme/Contest.java",
            "src/main/java/acme/Latest.java",
            "src/main/java/acme/Attest.java",
            "src/main/java/acme/Protest.java",
            "src/main/java/acme/Backtest.java",
            "src/main/kotlin/acme/Contest.kt",
        ] {
            assert!(!is_any_lang_test_file(prod), "prod misclassified: {prod}");
        }
        for tst in [
            "src/test/java/acme/OrderService.java",
            "src/main/java/acme/MybatisPlusH2IntegrationTest.java",
            "src/main/java/acme/OrderTests.java",
            "src/main/java/acme/OrderIT.java",
            "src/main/kotlin/acme/OrderTest.kt",
            "src/main/kotlin/acme/OrderTests.kt",
            "pkg/order_test.go",
            "src/order_test.rs",
            "tests/test_orders.py",
        ] {
            assert!(is_any_lang_test_file(tst), "test missed: {tst}");
        }
    }
}
pub(crate) fn parse_json(s: &str) -> Option<Value> {
    serde_json::from_str(s).ok()
}
pub(crate) fn json_str_set(meta: &str, key: &str) -> BTreeSet<String> {
    parse_json(meta)
        .and_then(|v| v.get(key)?.as_array().cloned())
        .into_iter()
        .flatten()
        .filter_map(|x| x.as_str().map(String::from))
        .collect()
}
pub(crate) fn non_empty_files(fs: &[&str]) -> Vec<String> {
    let mut out = Vec::new();
    for f in fs {
        if !f.is_empty() && !out.iter().any(|x| x == *f) {
            out.push((*f).to_string());
        }
    }
    out
}
