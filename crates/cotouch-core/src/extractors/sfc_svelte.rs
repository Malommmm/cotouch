use std::collections::{BTreeMap, HashSet};
use std::sync::Arc;

use oxc_span::Span;

use crate::extractors::sfc_vue::{collect_tpl_perm_codes, sk, PageBuilder};
use crate::extractors::ts_contracts::merge_store_edge_meta;
use crate::extractors::{
    classify_ts_role, is_minified, uniapp, LanguageExtractor, LineIndex, RepoContext,
    TsContractsExtractor,
};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, ExtractedUnit, NodeKind, NodeRow, Provenance,
};
use crate::Result;

mod markup;
mod markup_visit;
mod script;

use markup::{parse_svelte_markup, scan_svelte_blocks};
use markup_visit::visit_svelte_el;
use script::extract_svelte_script;

pub struct SvelteRegionExtractor {
    ts_contracts: Arc<TsContractsExtractor>,
}

impl SvelteRegionExtractor {
    pub fn new(ts_contracts: Arc<TsContractsExtractor>) -> Self {
        Self { ts_contracts }
    }
}

impl LanguageExtractor for SvelteRegionExtractor {
    fn supports(&self, rel_path: &str) -> bool {
        let l = rel_path.to_ascii_lowercase();
        !is_minified(&l) && l.ends_with(".svelte")
    }

    fn extract(&self, ctx: &RepoContext<'_>, rel_path: &str, src: &str) -> Result<ExtractedUnit> {
        let (qfile, file_lines, total_lines) = (
            ctx.qualify_file(rel_path),
            LineIndex::new(src, 0),
            src.lines().count().max(1),
        );
        let (mut nodes, mut edges, mut bld) = (
            BTreeMap::<String, NodeRow>::new(),
            BTreeMap::<(String, String, EdgeRelation), EdgeRow>::new(),
            PageBuilder::new(&qfile, total_lines),
        );
        let mut merge = |sub: ExtractedUnit| {
            for n in sub.nodes {
                nodes.insert(n.node_id.clone(), n);
            }
            for e in sub.edges {
                let key = (e.src_id.clone(), e.dst_id.clone(), e.relation);
                if matches!(
                    e.relation,
                    EdgeRelation::ReadsStore | EdgeRelation::WritesStore
                ) {
                    if let Some(prev) = edges.get_mut(&key) {
                        let v: serde_json::Value =
                            serde_json::from_str(&e.meta_json).unwrap_or_default();
                        let arr = |k: &str| -> Vec<String> {
                            v.get(k)
                                .and_then(|a| a.as_array())
                                .into_iter()
                                .flatten()
                                .filter_map(|x| x.as_str().map(String::from))
                                .collect()
                        };
                        let byp = v
                            .get("is_bypass_mutator")
                            .and_then(|x| x.as_bool())
                            .unwrap_or(false);
                        prev.meta_json = merge_store_edge_meta(
                            &prev.meta_json,
                            &arr("used_members"),
                            &arr("patched_keys"),
                            byp,
                        );
                        continue;
                    }
                }
                edges.insert(key, e);
            }
        };

        let (blocks, markup_ranges) = scan_svelte_blocks(src);
        for blk in &blocks {
            let bsp = file_lines.span_lines(Span::new(blk.outer.0 as u32, blk.outer.1 as u32));
            let body = &src[blk.inner.0..blk.inner.1];
            let is_module = blk
                .attrs
                .iter()
                .any(|(k, v)| k == "module" || (k == "context" && v.as_deref() == Some("module")));
            let lbl = if blk.tag == "script" && is_module {
                "<script module>".into()
            } else {
                format!("<{}>", blk.tag)
            };
            bld.skel.blocks.push(sk(lbl, bsp, None));
            let off = file_lines
                .span_lines(Span::new(blk.inner.0 as u32, blk.inner.0 as u32))
                .0
                - 1;
            if blk.tag == "script" {
                merge(
                    self.ts_contracts
                        .extract_script_block(ctx, rel_path, body, off, "*")?,
                );
                extract_svelte_script(&mut bld, body, off);
            } else if blk.tag == "style" {
                bld.extract_style(body, blk.inner.0, bsp, &file_lines);
            }
        }

        let file_id = format!("file:{qfile}");
        for (ms, me) in markup_ranges {
            for el in &parse_svelte_markup(src, ms, me, &file_lines) {
                collect_tpl_perm_codes(el, &qfile, &file_id, &mut nodes, &mut edges);
                visit_svelte_el(&mut bld, el, 1, &HashSet::new());
            }
        }

        let role = classify_ts_role(rel_path, ctx.is_node_server_pkg);
        nodes
            .entry(file_id.clone())
            .and_modify(|n| {
                n.start_line = 1;
                n.end_line = total_lines;
            })
            .or_insert_with(|| NodeRow {
                node_id: file_id,
                file: qfile.clone(),
                kind: NodeKind::File,
                role,
                name: rel_path.rsplit('/').next().unwrap_or(rel_path).into(),
                start_line: 1,
                end_line: total_lines,
                platform_tag: "*".into(),
                provenance: Provenance::SfcSlicer,
                confidence: Confidence::Exact,
                meta_json: "{}".into(),
            });

        let mut unit = ExtractedUnit {
            regions: bld.finalize(nodes.values()),
            nodes: nodes.into_values().collect(),
            edges: edges.into_values().collect(),
        };
        uniapp::apply_platform_tags(src, &mut unit);
        Ok(unit)
    }
}
