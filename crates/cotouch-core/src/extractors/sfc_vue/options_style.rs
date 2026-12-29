use std::collections::HashSet;

use oxc_ast::ast::*;
use oxc_span::{GetSpan, Span};

use super::expr_visitor::ExprVisitor;
use super::helpers::{extract_css_classes, is_lifecycle_hook, slice_span};
use super::sfc_parser::{find_sub, skip_js_str_or_tpl, TplEl};
use super::{sk, PageBuilder, RegionDraft};
use crate::extractors::ts_contracts::key_str;
use crate::extractors::LineIndex;
use crate::fingerprint_ast::{ast_merkle_hash, AstHashNode};
use crate::schema::RegionKind;
use crate::slicer::SkeletonItem;

impl PageBuilder {
    pub(super) fn process_options_api(
        &mut self,
        obj: &ObjectExpression<'_>,
        src: &str,
        lines: &LineIndex,
    ) {
        for prop in &obj.properties {
            let (Some(k), sp) = (prop.key().and_then(key_str), lines.span_lines(prop.span()))
            else {
                continue;
            };
            match k.as_str() {
                "props" | "emits" | "provide" | "inject" => {
                    self.skel.contracts_di.push(sk(k, sp, None))
                }
                "setup" => {
                    let stmts_opt = match prop {
                        ObjectPropertyKind::MethodProperty(m) => {
                            m.value.body.as_ref().map(|b| b.statements.as_slice())
                        }
                        ObjectPropertyKind::ObjectProperty(o) => {
                            match o.value.get_inner_expression() {
                                Expression::FunctionExpression(f) => {
                                    f.body.as_ref().map(|b| b.statements.as_slice())
                                }
                                Expression::ArrowFunctionExpression(af) => match &af.body {
                                    ArrowFunctionBody::FunctionBody(fb) => {
                                        Some(fb.statements.as_slice())
                                    }
                                    _ => None,
                                },
                                _ => None,
                            }
                        }
                        _ => None,
                    };
                    if let Some(stmts) = stmts_opt {
                        self.prescan_state(stmts);
                        for s in stmts {
                            self.process_comp_stmt(s, src, lines, false);
                        }
                    }
                }
                "data" => {
                    if let ObjectPropertyKind::MethodProperty(m) = prop {
                        for s in m.value.body.iter().flat_map(|fb| fb.statements.iter()) {
                            if let Statement::ReturnStatement(r) = s {
                                if let Some(Expression::ObjectExpression(dobj)) =
                                    r.argument.as_ref().map(Expression::get_inner_expression)
                                {
                                    for op in dobj.properties.iter().filter_map(|p| match p {
                                        ObjectPropertyKind::ObjectProperty(o) => Some(o),
                                        _ => None,
                                    }) {
                                        if let Some(dk) = key_str(&op.key) {
                                            self.emit_ast_region(
                                                "state",
                                                &dk,
                                                RegionKind::StateDecl,
                                                &dk,
                                                lines.span_lines(op.span),
                                                js_span_hash("State", src, op.span),
                                                |vis| {
                                                    vis.d.writes.insert(dk.clone());
                                                    vis.visit_expr(&op.value, false);
                                                },
                                            );
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                "methods" | "computed" | "watch" => {
                    if let Some(Expression::ObjectExpression(sub)) =
                        prop.as_property().map(|o| o.value.get_inner_expression())
                    {
                        for mp in &sub.properties {
                            let Some(mk) = mp.key().and_then(key_str) else {
                                continue;
                            };
                            let (msp, kind, pref) = (
                                lines.span_lines(mp.span()),
                                if k == "methods" {
                                    RegionKind::HandlerFn
                                } else {
                                    RegionKind::ComputedWatch
                                },
                                if k == "methods" {
                                    "handler"
                                } else {
                                    k.as_str()
                                },
                            );
                            if k == "methods" {
                                self.skel.handlers.push(sk(&mk, msp, None));
                            } else {
                                self.skel.lifecycle.push(sk(format!("{k}:{mk}"), msp, None));
                            }
                            self.emit_ast_region(
                                pref,
                                &mk,
                                kind,
                                &mk,
                                msp,
                                js_span_hash("Opt", src, mp.span()),
                                |vis| {
                                    if k == "computed" {
                                        vis.d.writes.insert(mk.clone());
                                    } else if k == "watch" {
                                        vis.d.reads.insert(mk.clone());
                                    }
                                    match mp {
                                        ObjectPropertyKind::MethodProperty(m) => {
                                            for s in m
                                                .value
                                                .body
                                                .iter()
                                                .flat_map(|b| b.statements.iter())
                                            {
                                                vis.visit_stmt(s);
                                            }
                                        }
                                        ObjectPropertyKind::ObjectProperty(o) => {
                                            vis.visit_expr(&o.value, false)
                                        }
                                        _ => {}
                                    }
                                },
                            );
                        }
                    }
                }
                _ if is_lifecycle_hook(&k) => {
                    self.skel.lifecycle.push(sk(&k, sp, None));
                    self.emit_ast_region(
                        "watch",
                        &format!("{k}-L{}", sp.0),
                        RegionKind::ComputedWatch,
                        &k,
                        sp,
                        js_span_hash("Watch", src, prop.span()),
                        |vis| match prop {
                            ObjectPropertyKind::MethodProperty(m) => {
                                for s in m.value.body.iter().flat_map(|b| b.statements.iter()) {
                                    vis.visit_stmt(s);
                                }
                            }
                            ObjectPropertyKind::ObjectProperty(o) => {
                                vis.visit_expr(&o.value, false)
                            }
                            _ => {}
                        },
                    );
                }
                _ => {}
            }
        }
    }
    pub(crate) fn emit_ast_region(
        &mut self,
        prefix: &str,
        slug: &str,
        kind: RegionKind,
        label: &str,
        sp: (usize, usize),
        hash_node: AstHashNode,
        f: impl FnOnce(&mut ExprVisitor<'_>),
    ) {
        let rid = self.alloc_id(prefix, slug, sp.0);
        let mut d = RegionDraft {
            region_id: rid,
            kind: Some(kind),
            label: label.into(),
            span: sp,
            fingerprint: ast_merkle_hash(&hash_node),
            ..Default::default()
        };
        {
            let mut vis = ExprVisitor {
                bld: self,
                locals: HashSet::new(),
                d: &mut d,
            };
            f(&mut vis);
        }
        self.drafts.push(d);
    }
    pub(crate) fn extract_style(
        &mut self,
        body: &str,
        base_off: usize,
        sp: (usize, usize),
        lines: &LineIndex,
    ) {
        let (mut clean, mut i) = (body.as_bytes().to_vec(), 0usize);
        while i < clean.len() {
            if matches!(clean[i], b'\'' | b'"') {
                i = skip_js_str_or_tpl(&clean, i);
            } else if clean[i..].starts_with(b"/*") {
                clean[i] = b' ';
                clean[i + 1] = b' ';
                i += 2;
                while i < clean.len() {
                    if clean[i..].starts_with(b"*/") {
                        clean[i] = b' ';
                        clean[i + 1] = b' ';
                        i += 2;
                        break;
                    }
                    if clean[i] != b'\n' {
                        clean[i] = b' ';
                    }
                    i += 1;
                }
            } else if clean[i..].starts_with(b"//") && (i == 0 || clean[i - 1] != b':') {
                while i < clean.len() && clean[i] != b'\n' {
                    clean[i] = b' ';
                    i += 1;
                }
            } else {
                i += 1;
            }
        }
        let s = String::from_utf8_lossy(&clean);
        let (sb, mut k, mut seg, mut rule_nodes, mut seen_cls, mut stack) = (
            s.as_bytes(),
            0usize,
            0usize,
            Vec::new(),
            HashSet::new(),
            Vec::<(String, usize, Vec<usize>, Vec<AstHashNode>)>::new(),
        );
        let push_decl =
            |raw_d: &str, st: &mut Vec<(String, usize, Vec<usize>, Vec<AstHashNode>)>| {
                let d = raw_d.trim();
                if !d.is_empty() {
                    if let Some(t) = st.last_mut() {
                        t.3.push(AstHashNode::new(
                            "CssDecl",
                            Some(d.split_whitespace().collect::<Vec<_>>().join(" ")),
                            vec![],
                        ));
                    }
                }
            };
        let pop_rule = |end_b: usize,
                        st: &mut Vec<(String, usize, Vec<usize>, Vec<AstHashNode>)>,
                        skel_cls: &mut [SkeletonItem],
                        rules: &mut Vec<AstHashNode>|
         -> bool {
            let Some((sel, soff, cidxs, items)) = st.pop() else {
                return false;
            };
            let rsp = lines.span_lines(Span::new(
                (base_off + soff) as u32,
                (base_off + end_b) as u32,
            ));
            for ci in cidxs {
                skel_cls[ci].start_line = rsp.0;
                skel_cls[ci].end_line = rsp.1;
            }
            if !sel.is_empty() {
                let n = AstHashNode::new(
                    "CssRule",
                    Some(sel.split_whitespace().collect::<Vec<_>>().join(" ")),
                    items,
                );
                if let Some(p) = st.last_mut() {
                    p.3.push(n);
                } else {
                    rules.push(n);
                }
            }
            true
        };
        while k < sb.len() {
            if matches!(sb[k], b'\'' | b'"') {
                k = skip_js_str_or_tpl(sb, k);
                continue;
            }
            if sb[k] == b'#' && sb.get(k + 1) == Some(&b'{') {
                k += 2;
                while k < sb.len() && sb[k] != b'}' {
                    k += 1;
                }
                k = (k + 1).min(sb.len());
                continue;
            }
            match sb[k] {
                b'{' => {
                    let (hdr, mut cidxs) = (&s[seg..k], Vec::new());
                    let (sel_raw, soff) = (
                        hdr.trim().to_string(),
                        seg + hdr.find(|c: char| !c.is_whitespace()).unwrap_or(0),
                    );
                    for cls in extract_css_classes(&sel_raw) {
                        if seen_cls.insert(cls.clone()) {
                            cidxs.push(self.skel.css_classes.len());
                            self.skel
                                .css_classes
                                .push(sk(format!(".{cls}"), (0, 0), None));
                        }
                    }
                    stack.push((sel_raw, soff, cidxs, Vec::new()));
                    seg = k + 1;
                }
                b';' => {
                    push_decl(&s[seg..k], &mut stack);
                    seg = k + 1;
                }
                b'}' => {
                    push_decl(&s[seg..k], &mut stack);
                    let _ = pop_rule(
                        k + 1,
                        &mut stack,
                        &mut self.skel.css_classes,
                        &mut rule_nodes,
                    );
                    seg = k + 1;
                }
                _ => {}
            }
            k += 1;
        }
        push_decl(&s[seg..sb.len()], &mut stack);
        while pop_rule(
            sb.len(),
            &mut stack,
            &mut self.skel.css_classes,
            &mut rule_nodes,
        ) {}
        let rid = self.alloc_id("style", &format!("L{}", sp.0), sp.0);
        self.drafts.push(RegionDraft {
            region_id: rid,
            kind: Some(RegionKind::StyleBlock),
            label: "style".into(),
            span: sp,
            fingerprint: ast_merkle_hash(&AstHashNode::new("StyleBlock", None, rule_nodes)),
            ..Default::default()
        });
    }
}

pub(crate) fn tpl_to_hash(el: &TplEl) -> AstHashNode {
    let mut attrs: Vec<String> = el
        .attrs
        .iter()
        .map(|a| {
            a.v.as_ref().map_or_else(
                || a.k.clone(),
                |val| {
                    format!(
                        "{}={}",
                        a.k,
                        val.split_whitespace().collect::<Vec<_>>().join(" ")
                    )
                },
            )
        })
        .collect();
    attrs.sort();
    let mut children: Vec<AstHashNode> = el.children.iter().map(tpl_to_hash).collect();
    for m in &el.mustaches {
        children.push(AstHashNode::new(
            "Mustache",
            Some(m.split_whitespace().collect::<Vec<_>>().join(" ")),
            vec![],
        ));
    }
    AstHashNode::new(format!("Tag:{}", el.tag), Some(attrs.join(";")), children)
}
pub(crate) fn js_span_hash(kind: &str, src: &str, sp: Span) -> AstHashNode {
    let (raw, mut i, mut toks) = (slice_span(src, sp), 0usize, Vec::new());
    let b = raw.as_bytes();
    while i < b.len() {
        if b[i].is_ascii_whitespace() {
            i += 1;
        } else if b[i..].starts_with(b"//") {
            i = find_sub(b, i + 2, b"\n").map_or(b.len(), |p| p + 1);
        } else if b[i..].starts_with(b"/*") {
            i = find_sub(b, i + 2, b"*/").map_or(b.len(), |p| p + 2);
        } else if matches!(b[i], b'\'' | b'"' | b'`') {
            let end = skip_js_str_or_tpl(b, i).min(b.len());
            toks.push(AstHashNode::new("Lit", Some(raw[i..end].into()), vec![]));
            i = end;
        } else if b[i].is_ascii_alphanumeric() || matches!(b[i], b'_' | b'$') || b[i] >= 0x80 {
            let s = i;
            while i < b.len()
                && (b[i].is_ascii_alphanumeric() || matches!(b[i], b'_' | b'$') || b[i] >= 0x80)
            {
                i += 1;
            }
            toks.push(AstHashNode::new("Id", Some(raw[s..i].into()), vec![]));
        } else {
            toks.push(AstHashNode::new(
                "Op",
                Some((b[i] as char).to_string()),
                vec![],
            ));
            i += 1;
        }
    }
    AstHashNode::new(kind, None, toks)
}
#[cfg(test)]
mod tests {
    #[test]
    fn test_js_span_hash_unclosed_quote_trailing_backslash() {
        for s in [
            "const a = \"订单\\",
            "const b = '🧾\\",
            "const c = `核销 ${`it's\\",
        ] {
            let _ = super::js_span_hash("Fn", s, oxc_span::Span::new(0, s.len() as u32));
        }
    }
}
