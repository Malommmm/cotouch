use std::collections::{BTreeMap, HashSet};

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_parser::Parser;
use oxc_span::{SourceType, Span};
use serde_json::json;

use super::sfc_parser::{skip_js_str_or_tpl, TplAttr, TplEl};
use crate::extractors::ts_contracts::{extract_perm_codes, stmt_decl};
use crate::schema::{
    Confidence, EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, Provenance, RegionKind,
};

pub(crate) fn collect_tpl_perm_codes(
    el: &TplEl,
    qfile: &str,
    file_id: &str,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let line = el.lines.0;
    for at in &el.attrs {
        let norm_key: String =
            at.k.split('.')
                .next()
                .unwrap_or(&at.k)
                .chars()
                .filter(|&c| c != '-')
                .map(|c| c.to_ascii_lowercase())
                .collect();
        if !matches!(
            norm_key.as_str(),
            "vhaspermi" | "vhasrole" | "vauth" | "vpermission"
        ) {
            continue;
        }
        let Some(raw) = at.v.as_deref().map(str::trim).filter(|s| !s.is_empty()) else {
            continue;
        };
        let alloc = Allocator::default();
        let wrapped = format!("({raw})");
        let ret = Parser::new(&alloc, &wrapped, SourceType::ts()).parse();
        let mut codes = Vec::new();
        if let Some(Statement::ExpressionStatement(es)) = ret.program.body.first() {
            codes = extract_perm_codes(&es.expression);
        }
        if codes.is_empty()
            && raw.contains(':')
            && !raw.contains(char::is_whitespace)
            && !raw.contains(['(', ')', '[', ']', '{', '}', '\'', '"'])
        {
            codes.push(raw.to_string());
        }
        for code in codes {
            let pid = format!("perm:{code}");
            nodes.insert(
                pid.clone(),
                NodeRow {
                    node_id: pid.clone(),
                    file: qfile.to_string(),
                    kind: NodeKind::PermCode,
                    role: NodeRole::ChannelKey,
                    name: code.clone(),
                    start_line: line,
                    end_line: line,
                    platform_tag: "*".into(),
                    provenance: Provenance::SfcSlicer,
                    confidence: Confidence::Exact,
                    meta_json: json!({ "directive": at.k, "code": code }).to_string(),
                },
            );
            edges.insert(
                (file_id.to_string(), pid.clone(), EdgeRelation::GuardsAuth),
                EdgeRow {
                    src_id: file_id.to_string(),
                    dst_id: pid,
                    relation: EdgeRelation::GuardsAuth,
                    confidence: Confidence::Exact,
                    evidence: format!("{qfile}:{line}"),
                    meta_json: json!({ "directive": at.k, "code": code }).to_string(),
                },
            );
        }
    }
    for ch in &el.children {
        collect_tpl_perm_codes(ch, qfile, file_id, nodes, edges);
    }
}

pub(super) fn slice_span<'a>(src: &'a str, sp: Span) -> &'a str {
    &src[(sp.start as usize).min(src.len())..(sp.end as usize).min(src.len())]
}
pub(super) fn lit_str(e: &Expression<'_>) -> Option<String> {
    match e.get_inner_expression() {
        Expression::StringLiteral(s) => s.value.as_str().map(String::from),
        _ => None,
    }
}
pub(crate) fn is_lifecycle_hook(n: &str) -> bool {
    matches!(
        n,
        "onBeforeMount"
            | "onMounted"
            | "onBeforeUpdate"
            | "onUpdated"
            | "onBeforeUnmount"
            | "onUnmounted"
            | "onActivated"
            | "onDeactivated"
            | "onLoad"
            | "onShow"
            | "onReady"
            | "useEffect"
            | "useLayoutEffect"
            | "beforeMount"
            | "mounted"
            | "created"
            | "beforeUpdate"
            | "updated"
            | "beforeUnmount"
            | "unmounted"
            | "beforeDestroy"
            | "destroyed"
            | "activated"
            | "deactivated"
    )
}
pub(super) fn is_builtin_ident(n: &str) -> bool {
    matches!(
        n,
        "true"
            | "false"
            | "null"
            | "undefined"
            | "Math"
            | "JSON"
            | "Object"
            | "Array"
            | "String"
            | "Number"
            | "Boolean"
            | "Promise"
            | "Date"
            | "console"
            | "window"
            | "document"
            | "$event"
            | "event"
            | "props"
            | "emit"
    )
}
pub(crate) fn is_form_item_tag(t: &str) -> bool {
    matches!(
        t,
        "el-form-item"
            | "a-form-item"
            | "van-field"
            | "n-form-item"
            | "u-form-item"
            | "form-item"
            | "form.item"
            | "formitem"
    )
}
pub(crate) fn is_table_col_tag(t: &str) -> bool {
    matches!(
        t,
        "el-table-column"
            | "a-table-column"
            | "vxe-column"
            | "u-table-column"
            | "table-column"
            | "table.column"
            | "tablecolumn"
            | "column"
    )
}
pub(crate) fn find_attr(attrs: &[TplAttr], keys: &[&str]) -> Option<String> {
    keys.iter().find_map(|&k| {
        attrs
            .iter()
            .find(|a| a.k.eq_ignore_ascii_case(k))
            .and_then(|a| a.v.clone())
            .filter(|v| !v.trim().is_empty())
    })
}
pub(crate) fn classify_ui_tag(tag: &str, attrs: &[TplAttr], depth: usize) -> Option<RegionKind> {
    if is_form_item_tag(tag) || is_table_col_tag(tag) {
        return None;
    }
    let local = tag.rsplit('.').next().unwrap_or(tag);
    if matches!(
        tag,
        "el-dialog"
            | "el-drawer"
            | "a-modal"
            | "a-drawer"
            | "van-popup"
            | "van-dialog"
            | "n-modal"
            | "n-drawer"
            | "u-popup"
            | "u-modal"
            | "uni-popup"
            | "uni-modal"
            | "uni-drawer"
    ) || matches!(local, "modal" | "dialog" | "drawer")
        || (local.len() > 5
            && (local.ends_with("modal") || local.ends_with("dialog") || local.ends_with("drawer")))
    {
        Some(RegionKind::UiModal)
    } else if matches!(tag, "el-form" | "a-form" | "van-form" | "n-form" | "u-form")
        || local == "form"
        || (local.len() > 4 && local.ends_with("form"))
    {
        Some(RegionKind::UiForm)
    } else if matches!(tag, "el-table" | "a-table" | "n-data-table" | "vxe-table")
        || local == "table"
        || (local.len() > 5 && local.ends_with("table"))
    {
        Some(RegionKind::UiTable)
    } else if matches!(tag, "section" | "main" | "el-tab-pane" | "a-tab-pane")
        || (depth <= 3
            && attrs
                .iter()
                .any(|a| matches!(a.k.as_str(), "v-if" | "v-else-if" | "v-else" | "v-show")))
    {
        Some(RegionKind::UiSection)
    } else {
        None
    }
}
pub(crate) fn describe_ui_tag(
    kind: RegionKind,
    attrs: &[TplAttr],
    sl: usize,
) -> (&'static str, String, Option<String>) {
    let prefix = match kind {
        RegionKind::UiModal => "modal",
        RegionKind::UiForm => "form",
        RegionKind::UiTable => "table",
        _ => "section",
    };
    let detail = [
        "v-if",
        "v-else-if",
        "v-model",
        "v-model:visible",
        ":model",
        ":data",
        "open",
        "visible",
    ]
    .iter()
    .find_map(|&k| {
        attrs.iter().find(|a| a.k.eq_ignore_ascii_case(k)).map(|a| {
            a.v.as_ref()
                .map_or_else(|| a.k.clone(), |v| format!("{}=\"{v}\"", a.k))
        })
    });
    let raw = find_attr(
        attrs,
        &[
            "id",
            "data-region",
            "v-model",
            "v-model:visible",
            "v-model:open",
            "open",
            "visible",
            ":visible",
            ":model",
            "model",
            ":data",
            "ref",
            "v-if",
            "v-else-if",
            "@register",
            "v-on:register",
            "name",
        ],
    );
    (
        prefix,
        raw.map(|s| derive_slug(&s))
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| format!("L{sl}")),
        detail,
    )
}
pub(crate) fn derive_slug(raw: &str) -> String {
    let toks: Vec<&str> = raw
        .split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
        .filter(|s| !s.is_empty())
        .collect();
    if toks.len() >= 2 && toks[0] == "step" {
        return format!("step-{}", toks[1].to_ascii_lowercase());
    }
    let mut stem = toks.last().copied().unwrap_or("").to_string();
    for p in ["show", "open", "is", "has"] {
        if stem.len() > p.len()
            && stem.starts_with(p)
            && stem.as_bytes()[p.len()].is_ascii_uppercase()
        {
            stem = stem[p.len()..].to_string();
            break;
        }
    }
    while let Some(next) = [
        "visible", "modal", "dialog", "drawer", "popup", "open", "show", "flag", "ref", "form",
        "table", "rows", "list", "data", "model",
    ]
    .iter()
    .find(|&&suf| stem.len() > suf.len() && stem.to_ascii_lowercase().ends_with(suf))
    .map(|suf| stem[..stem.len() - suf.len()].to_string())
    {
        stem = next;
    }
    let mut out = String::new();
    for (i, ch) in stem.chars().enumerate() {
        if ch.is_ascii_uppercase() && i > 0 {
            out.push('-');
        }
        if ch.is_ascii_alphanumeric() {
            out.push(ch.to_ascii_lowercase());
        }
    }
    out
}
pub(super) fn extend_vfor_locals(attrs: &[TplAttr], base: &HashSet<String>) -> HashSet<String> {
    let mut out = base.clone();
    if let Some((lhs, _)) = find_attr(attrs, &["v-for"])
        .as_deref()
        .and_then(|vf| vf.split_once(" in ").or_else(|| vf.split_once(" of ")))
    {
        for tok in lhs
            .split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
            .filter(|s| !s.is_empty())
        {
            out.insert(tok.to_string());
        }
    }
    out
}
pub(crate) fn collect_param_locals(params: &FormalParameters<'_>) -> HashSet<String> {
    let mut out = HashSet::new();
    for p in &params.items {
        collect_pat_locals(&p.pattern, &mut out);
    }
    out
}
pub(super) fn collect_pat_locals(pat: &BindingPattern<'_>, out: &mut HashSet<String>) {
    match pat {
        BindingPattern::BindingIdentifier(id) => {
            out.insert(id.name.to_string());
        }
        BindingPattern::AssignmentPattern(ap) => collect_pat_locals(&ap.left, out),
        BindingPattern::ObjectPattern(op) => {
            for p in &op.properties {
                collect_pat_locals(&p.value, out);
            }
        }
        BindingPattern::ArrayPattern(ap) => {
            for el in &ap.elements {
                if let Some(bp) = el.as_binding_pattern() {
                    collect_pat_locals(bp, out);
                }
            }
        }
    }
}
fn expr_has_jsx(e: &Expression<'_>) -> bool {
    match e.get_inner_expression() {
        Expression::JSXElement(_) | Expression::JSXFragment(_) => true,
        Expression::ConditionalExpression(c) => {
            expr_has_jsx(&c.consequent) || expr_has_jsx(&c.alternate)
        }
        Expression::LogicalExpression(l) => expr_has_jsx(&l.right),
        _ => false,
    }
}
fn stmt_has_jsx(s: &Statement<'_>) -> bool {
    match s {
        Statement::ReturnStatement(r) => r.argument.as_ref().is_some_and(expr_has_jsx),
        Statement::BlockStatement(b) => b.body.iter().any(stmt_has_jsx),
        Statement::IfStatement(i) => {
            stmt_has_jsx(&i.consequent) || i.alternate.as_ref().is_some_and(|a| stmt_has_jsx(a))
        }
        _ => false,
    }
}
pub(super) fn extract_component_fn<'a>(
    stmt: &'a Statement<'a>,
) -> Option<(Span, Option<String>, &'a [Statement<'a>])> {
    if let Some(f) = match stmt {
        Statement::ExportDefaultDeclaration(ed) => match &ed.declaration {
            ExportDefaultDeclarationKind::FunctionDeclaration(f) => Some(f.as_ref()),
            _ => None,
        },
        _ => match stmt_decl(stmt).map(|(d, _)| d) {
            Some(Declaration::FunctionDeclaration(f)) => Some(f.as_ref()),
            _ => None,
        },
    } {
        let b = f.body.as_ref()?;
        return b.statements.iter().any(stmt_has_jsx).then(|| {
            (
                f.span,
                f.params
                    .items
                    .first()
                    .and_then(|p| p.pattern.get_identifier_name().map(|s| s.to_string())),
                b.statements.as_slice(),
            )
        });
    }
    let Some((Declaration::VariableDeclaration(vd), _)) = stmt_decl(stmt) else {
        return None;
    };
    vd.declarations.iter().find_map(|d| {
        match d.init.as_ref().map(Expression::get_inner_expression) {
            Some(Expression::ArrowFunctionExpression(af)) => match &af.body {
                ArrowFunctionBody::FunctionBody(fb) if fb.statements.iter().any(stmt_has_jsx) => {
                    Some((
                        d.span,
                        af.params
                            .items
                            .first()
                            .and_then(|p| p.pattern.get_identifier_name().map(|s| s.to_string())),
                        fb.statements.as_slice(),
                    ))
                }
                _ => None,
            },
            _ => None,
        }
    })
}
pub(super) fn extract_css_classes(sel: &str) -> Vec<String> {
    let (b, mut i, mut out) = (sel.as_bytes(), 0usize, Vec::new());
    while i + 1 < b.len() {
        if matches!(b[i], b'\'' | b'"') {
            i = skip_js_str_or_tpl(b, i);
        } else if b[i] == b'.'
            && (b[i + 1].is_ascii_alphabetic() || matches!(b[i + 1], b'_' | b'-'))
        {
            let s = i + 1;
            i = s;
            while i < b.len() && (b[i].is_ascii_alphanumeric() || matches!(b[i], b'-' | b'_')) {
                i += 1;
            }
            out.push(sel[s..i].to_string());
        } else {
            i += 1;
        }
    }
    out
}
