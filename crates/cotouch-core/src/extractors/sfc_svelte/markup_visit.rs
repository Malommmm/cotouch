use std::collections::HashSet;

use crate::extractors::sfc_vue::{
    classify_ui_tag, derive_slug, describe_ui_tag, find_attr, is_form_item_tag, is_table_col_tag,
    sk, tpl_to_hash, PageBuilder, RegionDraft, TplEl,
};
use crate::fingerprint_ast::ast_merkle_hash;
use crate::schema::RegionKind;

fn extend_each_locals(el: &TplEl, base: &HashSet<String>) -> HashSet<String> {
    if el.tag != "#each" {
        return base.clone();
    }
    let mut out = base.clone();
    if let Some(raw) = find_attr(&el.attrs, &["#each"]) {
        if let Some((_, rhs)) = raw.split_once(" as ") {
            let bind = rhs.split('(').next().unwrap_or(rhs);
            for tok in bind
                .split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                .filter(|s| !s.is_empty())
            {
                out.insert(tok.to_string());
            }
        }
    }
    out
}

fn classify_svelte_el(el: &TplEl, depth: usize) -> Option<RegionKind> {
    if el.tag == "#if" {
        (depth <= 2 && find_attr(&el.attrs, &["#if"]).is_some()).then_some(RegionKind::UiSection)
    } else {
        classify_ui_tag(&el.tag, &el.attrs, depth)
    }
}

pub(super) fn visit_svelte_el(
    bld: &mut PageBuilder,
    el: &TplEl,
    depth: usize,
    locals: &HashSet<String>,
) {
    let sp = el.lines;
    let cl = extend_each_locals(el, locals);
    let Some(kind) = classify_svelte_el(el, depth) else {
        for ch in &el.children {
            visit_svelte_el(bld, ch, depth + 1, &cl);
        }
        return;
    };
    let (prefix, slug, detail) = if el.tag == "#if" {
        let cond = find_attr(&el.attrs, &["#if"]).unwrap_or_default();
        let s = derive_slug(&cond);
        (
            "section",
            if s.is_empty() {
                format!("L{}", sp.0)
            } else {
                s
            },
            Some(format!("{{#if {cond}}}")),
        )
    } else {
        describe_ui_tag(kind, &el.attrs, sp.0)
    };
    let rid = bld.alloc_id(prefix, &slug, sp.0);
    let short = rid
        .split_once("::")
        .map_or(rid.as_str(), |(_, s)| s)
        .to_string();
    bld.skel.ui_outline.push(sk(short.clone(), sp, detail));
    let mut d = RegionDraft {
        region_id: rid,
        kind: Some(kind),
        label: short,
        span: sp,
        fingerprint: ast_merkle_hash(&tpl_to_hash(el)),
        ..Default::default()
    };
    let is_giant_root_modal =
        depth == 1 && kind == RegionKind::UiModal && sp.1.saturating_sub(sp.0) > 120;
    let atomic = !is_giant_root_modal
        && matches!(
            kind,
            RegionKind::UiModal | RegionKind::UiForm | RegionKind::UiTable
        );
    collect_svelte_usage(bld, el, depth, locals, atomic, &mut d);
    bld.drafts.push(d);
    if !atomic {
        for ch in &el.children {
            visit_svelte_el(bld, ch, depth + 1, &cl);
        }
    }
}

fn collect_svelte_usage(
    bld: &PageBuilder,
    el: &TplEl,
    depth: usize,
    locals: &HashSet<String>,
    atomic: bool,
    d: &mut RegionDraft,
) {
    let cl = extend_each_locals(el, locals);
    if is_form_item_tag(&el.tag) || matches!(el.tag.as_str(), "input" | "select" | "textarea") {
        if let Some(f) = find_attr(&el.attrs, &["name", "prop", "field", "path"]) {
            d.form_fields.insert(f);
        }
    } else if is_table_col_tag(&el.tag) {
        if let Some(c) = find_attr(&el.attrs, &["prop", "data-index", "dataindex", "field"]) {
            d.table_columns.insert(c);
        }
    }
    for at in &el.attrs {
        let Some(val) = at.v.as_deref().map(str::trim).filter(|s| !s.is_empty()) else {
            continue;
        };
        if at.k == "class" {
            for cls in val.split_whitespace() {
                d.css_classes.insert(format!(".{cls}"));
            }
        } else if let Some(cls) = at.k.strip_prefix("class:") {
            d.css_classes.insert(format!(".{cls}"));
            bld.parse_js_snippet(val, false, false, &cl, d);
        } else if at.k == "#each" {
            if let Some((lhs, _)) = val.split_once(" as ") {
                bld.parse_js_snippet(lhs.trim(), false, false, locals, d);
            }
        } else if at.k.starts_with("bind:") {
            bld.parse_js_snippet(val, true, false, &cl, d);
        } else if at.is_expr {
            bld.parse_js_snippet(val, false, at.is_event, &cl, d);
        }
    }
    for m in &el.mustaches {
        bld.parse_js_snippet(m, false, false, &cl, d);
    }
    for ch in &el.children {
        if atomic || classify_svelte_el(ch, depth + 1).is_none() {
            collect_svelte_usage(bld, ch, depth + 1, &cl, atomic, d);
        }
    }
}
