use std::collections::BTreeSet;

use oxc_ast::ast::*;
use serde_json::json;

use super::dto::{expr_to_url_string, extract_object_keys, key_str, obj_prop, obj_str, stmt_decl};
use super::FileExtractCtx;
use crate::extractors::ts_resolver::StoreSpec;
use crate::schema::EdgeRelation;

impl<'a> FileExtractCtx<'a> {
    pub(super) fn try_bind_store(
        &mut self,
        pat: &BindingPattern<'_>,
        init: &Expression<'_>,
        anchor: &str,
    ) -> bool {
        let Expression::CallExpression(call) = init else {
            return false;
        };
        let line = self.lines.span_lines(call.span).0;
        if call.callee.is_specific_id("storeToRefs") {
            let sid = call
                .arguments
                .first()
                .and_then(Argument::as_expression)
                .and_then(|a| match a.get_inner_expression() {
                    Expression::Identifier(v) => self.st.store_vars.get(v.name.as_str()).cloned(),
                    Expression::CallExpression(ic) => ic
                        .callee
                        .get_identifier_reference()
                        .and_then(|i| self.resolve_store_ident(i.name.as_str()))
                        .map(|s| s.store_node_id),
                    _ => None,
                });
            if let (Some(sid), BindingPattern::ObjectPattern(op)) = (sid, pat) {
                for p in &op.properties {
                    if let Some(v) = p.value.get_identifier_name() {
                        self.st.store_ref_vars.insert(v.to_string(), sid.clone());
                    }
                }
                self.push_edge(anchor, &sid, EdgeRelation::ReadsStore, line, json!({}));
                return true;
            }
        }
        let Some(spec) = call
            .callee
            .get_identifier_reference()
            .and_then(|i| self.resolve_store_ident(i.name.as_str()))
        else {
            return false;
        };
        if let Some(sel) = call.arguments.first().and_then(Argument::as_expression) {
            let is_act = matches!(sel.get_inner_expression(), Expression::ArrowFunctionExpression(af) if matches!(af.body.as_expression().map(Expression::get_inner_expression), Some(Expression::StaticMemberExpression(sm)) if spec.actions.contains(sm.property.name.as_str())));
            self.push_edge(
                anchor,
                &spec.store_node_id,
                if is_act {
                    EdgeRelation::WritesStore
                } else {
                    EdgeRelation::ReadsStore
                },
                line,
                json!({}),
            );
            if is_act {
                if let Some(id) = pat.get_identifier_name() {
                    self.st
                        .store_action_vars
                        .insert(id.to_string(), spec.store_node_id);
                }
            }
            return true;
        }
        match pat {
            BindingPattern::BindingIdentifier(id) => {
                self.st
                    .store_vars
                    .insert(id.name.to_string(), spec.store_node_id);
            }
            BindingPattern::ObjectPattern(op) => {
                for p in &op.properties {
                    if let Some(loc) = p.value.get_identifier_name() {
                        if spec.actions.contains(&key_str(&p.key).unwrap_or_default()) {
                            self.st
                                .store_action_vars
                                .insert(loc.to_string(), spec.store_node_id.clone());
                        } else {
                            self.st
                                .store_ref_vars
                                .insert(loc.to_string(), spec.store_node_id.clone());
                            self.push_edge(
                                anchor,
                                &spec.store_node_id,
                                EdgeRelation::ReadsStore,
                                line,
                                json!({}),
                            );
                        }
                    }
                }
            }
            _ => {}
        }
        true
    }
    pub(super) fn resolve_store_ident(&self, name: &str) -> Option<StoreSpec> {
        self.st
            .local_stores
            .get(name)
            .cloned()
            .or_else(|| match self.st.imports.get(name) {
                Some((sp, im)) => self.extractor.resolver.lookup_store(
                    &self.extractor.resolver.resolve_import(self.rel_path, sp)?,
                    im,
                ),
                None => self.extractor.resolver.lookup_auto_import_store(name),
            })
    }
}

pub(crate) fn match_store_def(
    var_name: &str,
    call: &CallExpression<'_>,
) -> Option<(StoreSpec, Vec<String>)> {
    let cname = call
        .callee
        .get_identifier_reference()
        .or_else(|| match call.callee.get_inner_expression() {
            Expression::CallExpression(ic) => ic.callee.get_identifier_reference(),
            _ => None,
        })?
        .name
        .as_str();
    if cname != "defineStore" && cname != "create" {
        return None;
    }
    let (mut skey, mut actions, mut state_keys) =
        (var_name.to_string(), BTreeSet::new(), Vec::new());
    if cname == "defineStore" {
        if let Some(s) = call
            .arguments
            .first()
            .and_then(Argument::as_expression)
            .and_then(expr_to_url_string)
        {
            skey = s;
        }
        for arg in call
            .arguments
            .iter()
            .filter_map(Argument::as_expression)
            .map(Expression::get_inner_expression)
        {
            match arg {
                Expression::ObjectExpression(obj) => {
                    if let Some(id_p) = obj_str(obj, "id") {
                        skey = id_p;
                    }
                    if let Some(Expression::ObjectExpression(ao)) =
                        obj_prop(obj, "actions").map(Expression::get_inner_expression)
                    {
                        actions.extend(extract_object_keys(ao));
                    }
                    if let Some(Expression::ArrowFunctionExpression(af)) =
                        obj_prop(obj, "state").map(Expression::get_inner_expression)
                    {
                        if let Some(Expression::ObjectExpression(so)) = af
                            .body
                            .as_expression()
                            .map(Expression::get_inner_expression)
                        {
                            state_keys = extract_object_keys(so);
                        }
                    }
                }
                Expression::ArrowFunctionExpression(af) => {
                    if let ArrowFunctionBody::FunctionBody(fb) = &af.body {
                        for s in &fb.statements {
                            if let Some((Declaration::FunctionDeclaration(f), _)) = stmt_decl(s) {
                                if let Some(id) = &f.id {
                                    actions.insert(id.name.to_string());
                                }
                            } else if let Some((Declaration::VariableDeclaration(vd), _)) =
                                stmt_decl(s)
                            {
                                for d in &vd.declarations {
                                    if let (Some(n), Some(init)) =
                                        (d.id.get_identifier_name(), &d.init)
                                    {
                                        if init.get_inner_expression().is_function() {
                                            actions.insert(n.to_string());
                                        } else {
                                            state_keys.push(n.to_string());
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                _ => {}
            }
        }
    } else if let Some(Expression::ArrowFunctionExpression(af)) = call
        .arguments
        .first()
        .and_then(Argument::as_expression)
        .map(Expression::get_inner_expression)
    {
        if let Some(Expression::ObjectExpression(so)) = af
            .body
            .as_expression()
            .map(Expression::get_inner_expression)
        {
            for p in &so.properties {
                if let Some(k) = p.key().and_then(key_str) {
                    if p.as_property()
                        .is_none_or(|op| op.value.get_inner_expression().is_function())
                    {
                        actions.insert(k);
                    } else {
                        state_keys.push(k);
                    }
                }
            }
        }
    }
    Some((
        StoreSpec {
            store_node_id: format!("store:{skey}"),
            actions,
        },
        state_keys,
    ))
}
