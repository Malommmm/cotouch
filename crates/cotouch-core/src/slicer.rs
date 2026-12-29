use crate::extractors::{
    normalize_disk_path, rel_under_root, sfc_svelte::SvelteRegionExtractor,
    sfc_vue::VueTsxRegionExtractor, LanguageExtractor, RepoContext, TsContractsExtractor,
    TsModuleResolver,
};
use crate::schema::{
    Confidence, NodeKind, NodeRole, NodeRow, PageRegionRow, Provenance, RegionKind,
};
use crate::{CotouchError, Result, Store};
use rusqlite::params;
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet, HashSet, VecDeque},
    fs,
    path::{Component, Path, PathBuf},
    sync::Arc,
};

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub(crate) struct SkeletonItem {
    pub label: String,
    pub start_line: usize,
    pub end_line: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
}
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub(crate) struct PageSkeletonMeta {
    pub blocks: Vec<SkeletonItem>,
    pub ui_outline: Vec<SkeletonItem>,
    pub contracts_di: Vec<SkeletonItem>,
    pub lifecycle: Vec<SkeletonItem>,
    pub state_summary: Vec<SkeletonItem>,
    pub handlers: Vec<SkeletonItem>,
    pub css_classes: Vec<SkeletonItem>,
}

fn default_platform_tag() -> String {
    "*".into()
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SlicedRegionChunk {
    pub region_id: String,
    pub kind: RegionKind,
    pub label: String,
    pub start_line: usize,
    pub end_line: usize,
    #[serde(default = "default_platform_tag")]
    pub platform_tag: String,
    pub code: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SliceBundle {
    pub file: String,
    pub seed_region_id: String,
    pub total_file_lines: usize,
    pub skeleton_toc: String,
    pub sliced_lines: usize,
    pub regions: Vec<SlicedRegionChunk>,
    pub coupled_contracts: Vec<NodeRow>,
    pub active_requirements: Vec<String>,
}

struct ParsedRegion {
    row: PageRegionRow,
    reads: BTreeSet<String>,
    writes: BTreeSet<String>,
    calls: BTreeSet<String>,
}

pub fn slice_region(
    repo_root: &Path,
    store: &Store,
    file: &str,
    selector: Option<&str>,
    max_hops: usize,
) -> Result<SliceBundle> {
    let (eff_root, eff_alias, clean_rel, store_file, raw_src) =
        resolve_and_read_root_only(repo_root, store, file)?;
    let src_lines: Vec<&str> = raw_src.lines().collect();
    let total_file_lines = src_lines.len();

    let mut all_rows = load_store_regions(store, &store_file)?;
    if all_rows.is_empty() && store_file != clean_rel {
        all_rows = load_store_regions(store, &clean_rel)?;
    }
    if all_rows.is_empty() {
        let resolver = Arc::new(TsModuleResolver::discover(&eff_root)?);
        let ts_ext = Arc::new(TsContractsExtractor::new(resolver));
        let vue_ext = VueTsxRegionExtractor::new(Arc::clone(&ts_ext));
        let svelte_ext = SvelteRegionExtractor::new(ts_ext);
        let ctx = RepoContext::new(&eff_alias, &eff_root);
        if vue_ext.supports(&clean_rel) {
            all_rows = vue_ext.extract(&ctx, &clean_rel, &raw_src)?.regions;
        } else if svelte_ext.supports(&clean_rel) {
            all_rows = svelte_ext.extract(&ctx, &clean_rel, &raw_src)?.regions;
        }
    }

    let skel_meta = all_rows
        .iter()
        .find(|r| r.region_kind == RegionKind::PageSkeleton)
        .and_then(|r| serde_json::from_str::<PageSkeletonMeta>(&r.meta_json).ok())
        .unwrap_or_default();

    let candidates: Vec<ParsedRegion> = all_rows
        .into_iter()
        .filter(|r| r.region_kind != RegionKind::PageSkeleton)
        .map(|row| ParsedRegion {
            reads: serde_json::from_str(&row.reads_vars_json).unwrap_or_default(),
            writes: serde_json::from_str(&row.writes_vars_json).unwrap_or_default(),
            calls: serde_json::from_str(&row.calls_nodes_json).unwrap_or_default(),
            row,
        })
        .collect();

    let skeleton_toc = render_skeleton_toc(&store_file, total_file_lines, &skel_meta, &candidates);

    let (seed_region_id, selected_indices) = match selector.map(str::trim).filter(|s| !s.is_empty())
    {
        Some(sel) => {
            let seed_idx = match_selector(&candidates, sel).ok_or_else(|| {
                CotouchError::Message(format!(
                    "no region matching selector '{sel}' in {store_file}"
                ))
            })?;
            (
                candidates[seed_idx].row.region_id.clone(),
                bfs_coupled_regions(&candidates, seed_idx, max_hops.min(2)),
            )
        }
        None => (
            format!("{store_file}::#skeleton"),
            default_overview_indices(&candidates),
        ),
    };

    let (mut regions, mut call_targets) = (Vec::<SlicedRegionChunk>::new(), BTreeSet::new());
    for &idx in &selected_indices {
        let pr = &candidates[idx];
        let sl = pr.row.start_line.max(1);
        let el = pr.row.end_line.max(sl).min(total_file_lines.max(1));
        if regions
            .iter()
            .any(|c| c.start_line <= sl && el <= c.end_line)
        {
            continue;
        }
        let code = if total_file_lines == 0 || sl > total_file_lines {
            String::new()
        } else {
            src_lines[(sl - 1)..el].join("\n")
        };
        call_targets.extend(pr.calls.iter().cloned());
        regions.push(SlicedRegionChunk {
            region_id: pr.row.region_id.clone(),
            kind: pr.row.region_kind,
            label: pr.row.label.clone(),
            start_line: sl,
            end_line: el,
            platform_tag: if pr.row.platform_tag.is_empty() {
                "*".into()
            } else {
                pr.row.platform_tag.clone()
            },
            code,
        });
    }
    regions.sort_by_key(|c| (c.start_line, c.end_line));
    let sliced_lines = regions.iter().map(|c| c.end_line - c.start_line + 1).sum();

    let coupled_contracts = query_coupled_contracts(store, &store_file, &regions, &call_targets)?;
    let active_requirements =
        query_active_requirements(store, &store_file, &regions, &coupled_contracts)?;

    Ok(SliceBundle {
        file: store_file,
        seed_region_id,
        total_file_lines,
        skeleton_toc,
        sliced_lines,
        regions,
        coupled_contracts,
        active_requirements,
    })
}

fn lookup_authorized_peer_root(store: &Store, alias: &str) -> Option<PathBuf> {
    let raw: String = store
        .conn()
        .query_row(
            "SELECT value FROM meta WHERE key = 'active_peers_json'",
            [],
            |r| r.get(0),
        )
        .ok()?;
    let peers: Vec<(String, String)> = serde_json::from_str(&raw).ok()?;
    peers
        .into_iter()
        .find(|(a, _)| a == alias)
        .map(|(_, p)| normalize_disk_path(Path::new(&p)))
}

fn resolve_and_read_root_only(
    repo_root: &Path,
    store: &Store,
    file: &str,
) -> Result<(PathBuf, String, String, String, String)> {
    let trimmed = file.trim();
    if trimmed.is_empty() {
        return Err("empty file path".into());
    }
    let (alias_opt, raw_rel, base_root) = match trimmed.split_once(':') {
        Some((a, rest)) if a.len() > 1 && !a.contains(['/', '\\']) => {
            let peer_root = lookup_authorized_peer_root(store, a).ok_or_else(|| {
                CotouchError::Message(format!(
                    "unauthorized or unknown peer alias '{a}' in '{file}'"
                ))
            })?;
            (Some(a), rest.trim(), peer_root)
        }
        _ => (None, trimmed, normalize_disk_path(repo_root)),
    };
    if raw_rel.is_empty() || raw_rel.starts_with('-') {
        return Err(format!("invalid file path '{file}'").into());
    }
    let req_path = Path::new(raw_rel);
    if req_path.is_absolute() {
        let _ = (alias_opt
            .is_none()
            .then(|| rel_under_root(req_path, repo_root))
            .flatten())
        .or_else(|| rel_under_root(req_path, &base_root))
        .ok_or_else(|| {
            CotouchError::Message(format!(
                "path '{file}' escapes repository root (root-only boundary)"
            ))
        })?;
    } else if req_path
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(format!("path '{file}' escapes repository root (root-only boundary)").into());
    }
    let full = if req_path.is_absolute() {
        req_path.to_path_buf()
    } else {
        base_root.join(req_path)
    };
    if !full.is_file() {
        return Err(format!("file not found under repo root: '{file}'").into());
    }
    let norm_full = normalize_disk_path(&full);
    let clean_rel = rel_under_root(&norm_full, &base_root)
        .ok_or_else(|| CotouchError::Message(format!("path '{file}' escapes repository root")))?;
    let qualified = alias_opt.map_or_else(|| clean_rel.clone(), |a| format!("{a}:{clean_rel}"));
    let store_file = if has_store_rows(store, &qualified) || alias_opt.is_some() {
        qualified
    } else {
        find_aliased_store_file(store, &clean_rel).unwrap_or_else(|| clean_rel.clone())
    };
    Ok((
        base_root,
        alias_opt.unwrap_or("").to_string(),
        clean_rel,
        store_file,
        String::from_utf8_lossy(&fs::read(&norm_full)?).into_owned(),
    ))
}

fn find_aliased_store_file(store: &Store, clean_rel: &str) -> Option<String> {
    let suffix = format!(":{clean_rel}");
    let n = suffix.chars().count() as i64;
    store.conn().query_row(
        "SELECT file FROM page_regions WHERE length(file) > ?1 AND substr(file, length(file) - ?1 + 1) = ?2 AND instr(substr(file, 1, length(file) - ?1), '/') = 0 ORDER BY file ASC LIMIT 1",
        params![n, suffix], |r| r.get::<_, String>(0),
    ).ok().filter(|f| f.ends_with(&suffix))
}

fn has_store_rows(store: &Store, f: &str) -> bool {
    store
        .conn()
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM page_regions WHERE file = ?1)",
            params![f],
            |r| r.get::<_, i64>(0),
        )
        .unwrap_or(0)
        > 0
}

fn load_store_regions(store: &Store, file: &str) -> Result<Vec<PageRegionRow>> {
    let mut stmt = store.conn().prepare(
        "SELECT region_id, file, region_kind, label, start_line, end_line, platform_tag,
                reads_vars_json, writes_vars_json, calls_nodes_json, meta_json, ast_fingerprint
         FROM page_regions WHERE file = ?1 ORDER BY start_line ASC, end_line ASC",
    )?;
    let rows = stmt.query_map(params![file], |r| {
        Ok(PageRegionRow {
            region_id: r.get(0)?,
            file: r.get(1)?,
            region_kind: r.get(2)?,
            label: r.get(3)?,
            start_line: r.get(4)?,
            end_line: r.get(5)?,
            platform_tag: r.get(6)?,
            reads_vars_json: r.get(7)?,
            writes_vars_json: r.get(8)?,
            calls_nodes_json: r.get(9)?,
            meta_json: r.get(10)?,
            ast_fingerprint: r.get(11)?,
        })
    })?;
    rows.collect::<std::result::Result<Vec<_>, _>>()
        .map_err(Into::into)
}

fn match_selector(cands: &[ParsedRegion], sel: &str) -> Option<usize> {
    if let Some(i) = cands
        .iter()
        .position(|c| c.row.region_id.eq_ignore_ascii_case(sel))
    {
        return Some(i);
    }
    let line_tok = sel.trim_start_matches(':').trim_start_matches(['L', 'l']);
    if let Ok(ln) = line_tok
        .split('-')
        .next()
        .unwrap_or(line_tok)
        .parse::<usize>()
    {
        if ln >= 1 {
            return cands
                .iter()
                .enumerate()
                .filter(|(_, c)| c.row.start_line <= ln && ln <= c.row.end_line)
                .min_by_key(|(_, c)| c.row.end_line.saturating_sub(c.row.start_line))
                .map(|(i, _)| i);
        }
    }
    let needle = sel.trim_start_matches('#').to_ascii_lowercase();
    let kind_rank = |k: RegionKind| match k {
        RegionKind::UiModal | RegionKind::UiForm | RegionKind::UiTable | RegionKind::UiSection => {
            0usize
        }
        RegionKind::HandlerFn | RegionKind::ComputedWatch => 1,
        RegionKind::StateDecl => 2,
        RegionKind::StyleBlock | RegionKind::PageSkeleton => 3,
    };
    cands
        .iter()
        .enumerate()
        .filter_map(|(i, c)| {
            let rid_l = c.row.region_id.to_ascii_lowercase();
            let slug = rid_l.rsplit_once('#').map_or("", |(_, s)| s);
            let short = rid_l.rsplit_once("::").map_or(rid_l.as_str(), |(_, s)| s);
            let tier = if short == needle || slug == needle {
                0usize
            } else if slug.contains(&needle)
                || c.row.label.to_ascii_lowercase().contains(&needle)
                || short.contains(&needle)
            {
                1
            } else if c
                .reads
                .iter()
                .chain(c.writes.iter())
                .any(|v| v.to_ascii_lowercase().contains(&needle))
            {
                2
            } else {
                return None;
            };
            Some(((tier, kind_rank(c.row.region_kind), c.row.start_line), i))
        })
        .min_by_key(|(s, _)| *s)
        .map(|(_, i)| i)
}

fn is_ui_kind(k: RegionKind) -> bool {
    matches!(
        k,
        RegionKind::UiModal | RegionKind::UiForm | RegionKind::UiTable | RegionKind::UiSection
    )
}

fn bfs_coupled_regions(cands: &[ParsedRegion], seed_idx: usize, max_hops: usize) -> Vec<usize> {
    let seed_is_ui = is_ui_kind(cands[seed_idx].row.region_kind);
    let (mut visited, mut queue, mut ordered) = (
        HashSet::from([seed_idx]),
        VecDeque::from([(seed_idx, 0usize)]),
        vec![seed_idx],
    );
    let mut total_lines = cands[seed_idx].row.end_line - cands[seed_idx].row.start_line + 1;

    while let Some((cur_idx, hop)) = queue.pop_front() {
        if hop >= max_hops {
            continue;
        }
        let cur = &cands[cur_idx];
        for (cand_idx, cand) in cands.iter().enumerate() {
            if visited.contains(&cand_idx)
                || cand.row.region_kind == RegionKind::StyleBlock
                || (seed_is_ui && is_ui_kind(cand.row.region_kind))
            {
                continue;
            }
            let call_coupled = cur.calls.contains(&cand.row.region_id)
                || (!is_ui_kind(cur.row.region_kind) && cand.calls.contains(&cur.row.region_id));
            let var_coupled = cur.reads.iter().any(|v| cand.writes.contains(v))
                || cur
                    .writes
                    .iter()
                    .any(|v| cand.reads.contains(v) || cand.writes.contains(v));
            if !call_coupled && !var_coupled {
                continue;
            }
            let span_len = cand.row.end_line - cand.row.start_line + 1;
            if (hop + 1 >= 2 && total_lines + span_len > 250)
                || (total_lines + span_len > 260 && cand.row.region_kind == RegionKind::StateDecl)
            {
                continue;
            }
            visited.insert(cand_idx);
            total_lines += span_len;
            ordered.push(cand_idx);
            queue.push_back((cand_idx, hop + 1));
        }
    }
    ordered
}

fn default_overview_indices(cands: &[ParsedRegion]) -> Vec<usize> {
    let (mut out, mut used) = (Vec::new(), 0usize);
    for (i, c) in cands
        .iter()
        .enumerate()
        .filter(|(_, c)| c.row.region_kind != RegionKind::StyleBlock)
    {
        let len = c.row.end_line - c.row.start_line + 1;
        if used + len <= 120 {
            out.push(i);
            used += len;
        }
    }
    if out.is_empty() {
        if let Some((i, _)) = cands
            .iter()
            .enumerate()
            .filter(|(_, c)| c.row.region_kind != RegionKind::StyleBlock)
            .min_by_key(|(_, c)| c.row.end_line - c.row.start_line + 1)
        {
            out.push(i);
        }
    }
    out
}

fn render_skeleton_toc(
    file: &str,
    total_lines: usize,
    skel: &PageSkeletonMeta,
    cands: &[ParsedRegion],
) -> String {
    let mut lines = Vec::with_capacity(80);
    lines.push(format!("# Page Skeleton: {file} ({total_lines} lines)"));
    if !skel.blocks.is_empty() {
        lines.push(format!(
            "Blocks: {}",
            skel.blocks
                .iter()
                .map(fmt_item)
                .collect::<Vec<_>>()
                .join(" | ")
        ));
    }
    let ui_items: Vec<String> = if !skel.ui_outline.is_empty() {
        skel.ui_outline.iter().map(fmt_item).collect()
    } else {
        cands
            .iter()
            .filter(|c| is_ui_kind(c.row.region_kind))
            .map(|c| {
                format!(
                    "{} [L{}-L{}]",
                    c.row.label, c.row.start_line, c.row.end_line
                )
            })
            .collect()
    };
    push_packed_section(
        &mut lines,
        "UI Regions",
        &ui_items,
        if ui_items.len() <= 22 { 1 } else { 2 },
        24,
    );
    push_packed_section(
        &mut lines,
        "Props/DI",
        &skel.contracts_di.iter().map(fmt_item).collect::<Vec<_>>(),
        3,
        5,
    );
    push_packed_section(
        &mut lines,
        "State",
        &skel.state_summary.iter().map(fmt_item).collect::<Vec<_>>(),
        2,
        6,
    );
    push_packed_section(
        &mut lines,
        "Lifecycle/Watch",
        &skel.lifecycle.iter().map(fmt_item).collect::<Vec<_>>(),
        3,
        8,
    );
    push_packed_section(
        &mut lines,
        "Handlers",
        &skel.handlers.iter().map(fmt_item).collect::<Vec<_>>(),
        3,
        10,
    );
    push_packed_tail_preserving(
        &mut lines,
        "CSS Classes",
        &skel.css_classes.iter().map(fmt_item).collect::<Vec<_>>(),
        4,
        16,
    );
    if lines.len() > 85 {
        lines.truncate(85);
    }
    lines.join("\n")
}

fn fmt_item(it: &SkeletonItem) -> String {
    match &it.detail {
        Some(d) => format!("{} ({d}) [L{}-L{}]", it.label, it.start_line, it.end_line),
        None => format!("{} [L{}-L{}]", it.label, it.start_line, it.end_line),
    }
}

fn push_packed_section(
    out: &mut Vec<String>,
    title: &str,
    items: &[String],
    per_line: usize,
    max_lines: usize,
) {
    if items.is_empty() {
        return;
    }
    out.push(format!("{title}:"));
    for chunk in items.chunks(per_line).take(max_lines) {
        out.push(format!("  {}", chunk.join(" | ")));
    }
}

fn push_packed_tail_preserving(
    out: &mut Vec<String>,
    title: &str,
    items: &[String],
    per_line: usize,
    max_lines: usize,
) {
    if items.is_empty() {
        return;
    }
    out.push(format!("{title} ({} rules):", items.len()));
    let chunks: Vec<String> = items
        .chunks(per_line)
        .map(|c| format!("  {}", c.join(" | ")))
        .collect();
    if chunks.len() <= max_lines {
        out.extend(chunks);
    } else {
        let (head, tail) = (max_lines / 2, max_lines - (max_lines / 2) - 1);
        out.extend_from_slice(&chunks[..head]);
        out.push(format!(
            "  ... ({} more style lines omitted) ...",
            chunks.len() - head - tail
        ));
        out.extend_from_slice(&chunks[chunks.len() - tail..]);
    }
}

fn query_coupled_contracts(
    store: &Store,
    file: &str,
    regions: &[SlicedRegionChunk],
    call_ids: &BTreeSet<String>,
) -> Result<Vec<NodeRow>> {
    let overlaps = |sl: usize, el: usize| {
        regions
            .iter()
            .any(|r| sl <= r.end_line && el >= r.start_line)
    };
    let (mut matched, mut seed_ids) = (BTreeMap::<String, NodeRow>::new(), BTreeSet::new());
    {
        let mut stmt = store.conn().prepare("SELECT node_id, file, kind, role, name, start_line, end_line, platform_tag, provenance, confidence, meta_json FROM nodes WHERE file = ?1 AND kind != 'file'")?;
        for nr in stmt.query_map(params![file], read_node_row)? {
            let n = nr?;
            if call_ids.contains(&n.node_id)
                || (n.start_line > 0 && overlaps(n.start_line, n.end_line))
            {
                seed_ids.insert(n.node_id.clone());
                matched.insert(n.node_id.clone(), n);
            }
        }
    }
    let mut hop_targets = BTreeSet::new();
    {
        let mut estmt = store
            .conn()
            .prepare("SELECT dst_id, evidence FROM edges WHERE src_id = ?1")?;
        for sid in &seed_ids {
            for d in estmt.query_map(params![sid], |r| r.get::<_, String>(0))? {
                hop_targets.insert(d?);
            }
        }
        for pair in estmt.query_map(params![format!("file:{file}")], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
        })? {
            let (dst, ev) = pair?;
            if ev
                .rsplit_once(':')
                .and_then(|(_, l)| l.parse::<usize>().ok())
                .is_some_and(|ln| overlaps(ln, ln))
            {
                hop_targets.insert(dst);
            }
        }
    }
    let mut second_targets = BTreeSet::new();
    {
        let mut estmt = store.conn().prepare("SELECT dst_id FROM edges WHERE src_id = ?1 AND relation IN ('ACCEPTS_TYPE', 'RETURNS_TYPE')")?;
        for tid in &hop_targets {
            for d in estmt.query_map(params![tid], |r| r.get::<_, String>(0))? {
                second_targets.insert(d?);
            }
        }
    }
    hop_targets.extend(second_targets);
    {
        let mut nstmt = store.conn().prepare("SELECT node_id, file, kind, role, name, start_line, end_line, platform_tag, provenance, confidence, meta_json FROM nodes WHERE node_id = ?1")?;
        for tid in hop_targets {
            if !matched.contains_key(&tid) {
                if let Ok(n) = nstmt.query_row(params![tid], read_node_row) {
                    matched.insert(tid, n);
                }
            }
        }
    }
    Ok(matched.into_values().collect())
}

fn read_node_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<NodeRow> {
    Ok(NodeRow {
        node_id: r.get(0)?,
        file: r.get(1)?,
        kind: r.get::<_, NodeKind>(2).unwrap_or(NodeKind::File),
        role: r.get::<_, NodeRole>(3).unwrap_or(NodeRole::SharedUtil),
        name: r.get(4)?,
        start_line: r.get(5)?,
        end_line: r.get(6)?,
        platform_tag: r.get(7)?,
        provenance: r.get::<_, Provenance>(8).unwrap_or(Provenance::Oxc),
        confidence: r.get::<_, Confidence>(9).unwrap_or(Confidence::Inferred),
        meta_json: r.get(10)?,
    })
}

fn query_active_requirements(
    store: &Store,
    file: &str,
    regions: &[SlicedRegionChunk],
    contracts: &[NodeRow],
) -> Result<Vec<String>> {
    let mut stmt = store.conn().prepare(
        "SELECT t.req_id, t.version, t.status, t.superseded_by, t.title, t.rule_summary, a.target_id, a.bind_state
         FROM req_anchors a JOIN req_timeline t ON t.req_id = a.req_id AND t.version = a.req_version
         WHERE a.file = ?1 AND a.bind_state != 'RETIRED' AND t.status IN ('ACTIVE', 'SUPERSEDED')
         ORDER BY CASE t.status WHEN 'ACTIVE' THEN 0 ELSE 1 END, t.req_id ASC, t.version DESC",
    )?;
    let (file_node, skel_id, mut seen, mut out) = (
        format!("file:{file}"),
        format!("{file}::#skeleton"),
        HashSet::new(),
        Vec::new(),
    );
    let rows = stmt.query_map(params![file], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, i64>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, String>(4)?,
            r.get::<_, String>(5)?,
            r.get::<_, String>(6)?,
            r.get::<_, String>(7)?,
        ))
    })?;
    for row in rows {
        let (req_id, ver, status, sup_by, title, summary, target, bind_state) = row?;
        let ok = ["", "*", file].contains(&target.as_str())
            || target == file_node
            || target == skel_id
            || regions
                .iter()
                .any(|rg| rg.region_id == target || rg.region_id.ends_with(&format!("::{target}")))
            || contracts.iter().any(|c| c.node_id == target);
        if !ok || !seen.insert((req_id.clone(), ver)) {
            continue;
        }
        let tag = if status == "ACTIVE" {
            if bind_state == "NEEDS_REVIEW" {
                "[ACTIVE][NEEDS_REVIEW]".into()
            } else {
                "[ACTIVE]".into()
            }
        } else if sup_by.is_empty() {
            "[SUPERSEDED]".into()
        } else {
            format!("[SUPERSEDED by {sup_by}]")
        };
        out.push(format!("{tag} {req_id}@v{ver}: {title} — {summary}"));
    }
    Ok(out)
}
