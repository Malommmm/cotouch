use std::collections::BTreeSet;

use oxc_ast::ast::*;

use super::dto::{expr_to_url_string, extract_object_keys, key_str, obj_str, stmt_decl};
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
                let mut used = Vec::new();
                for p in &op.properties {
                    if let Some(v) = p.value.get_identifier_name() {
                        let m = key_str(&p.key).unwrap_or_else(|| v.to_string());
                        self.st
                            .store_ref_vars
                            .insert(v.to_string(), (sid.clone(), m.clone()));
                        used.push(m);
                    }
                }
                self.push_store_edge(
                    anchor,
                    &sid,
                    EdgeRelation::ReadsStore,
                    line,
                    &used,
                    &[],
                    false,
                );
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
            let used = extract_selector_members(sel);
            let is_act = used.len() == 1 && spec.actions.contains(&used[0]);
            self.push_store_edge(
                anchor,
                &spec.store_node_id,
                if is_act {
                    EdgeRelation::WritesStore
                } else {
                    EdgeRelation::ReadsStore
                },
                line,
                &used,
                &[],
                false,
            );
            if is_act {
                if let Some(id) = pat.get_identifier_name() {
                    self.st
                        .store_action_vars
                        .insert(id.to_string(), (spec.store_node_id, used[0].clone()));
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
                        let m = key_str(&p.key).unwrap_or_else(|| loc.to_string());
                        if spec.actions.contains(&m) {
                            self.st
                                .store_action_vars
                                .insert(loc.to_string(), (spec.store_node_id.clone(), m));
                        } else {
                            self.st
                                .store_ref_vars
                                .insert(loc.to_string(), (spec.store_node_id.clone(), m.clone()));
                            self.push_store_edge(
                                anchor,
                                &spec.store_node_id,
                                EdgeRelation::ReadsStore,
                                line,
                                &[m],
                                &[],
                                false,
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
    let (mut skey, mut actions, mut state_keys, mut members, mut incomplete) = (
        var_name.to_string(),
        BTreeSet::new(),
        Vec::new(),
        BTreeSet::new(),
        false,
    );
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
                    for prop in &obj.properties {
                        match prop {
                            ObjectPropertyKind::SpreadProperty(_) => incomplete = true,
                            ObjectPropertyKind::MethodProperty(m)
                                if key_str(&m.key).as_deref() == Some("state") =>
                            {
                                incomplete |= visit_returned_objects(
                                    m.value.body.as_deref(),
                                    None,
                                    &mut |so| state_keys.extend(extract_object_keys(so)),
                                );
                            }
                            ObjectPropertyKind::ObjectProperty(op) => {
                                let k = key_str(&op.key);
                                let val = op.value.get_inner_expression();
                                match k.as_deref() {
                                    Some("actions") => {
                                        if let Expression::ObjectExpression(ao) = val {
                                            actions.extend(extract_object_keys(ao));
                                            incomplete |= obj_has_spread(ao);
                                        } else {
                                            incomplete = true;
                                        }
                                    }
                                    Some("getters") => {
                                        if let Expression::ObjectExpression(go) = val {
                                            members.extend(extract_object_keys(go));
                                            incomplete |= obj_has_spread(go);
                                        } else {
                                            incomplete = true;
                                        }
                                    }
                                    Some("state") => {
                                        incomplete |= visit_fn_returned_objects(val, &mut |so| {
                                            state_keys.extend(extract_object_keys(so));
                                        });
                                    }
                                    _ => {}
                                }
                            }
                            _ => {}
                        }
                    }
                }
                Expression::ArrowFunctionExpression(_) | Expression::FunctionExpression(_) => {
                    incomplete |= visit_fn_returned_objects(arg, &mut |ro| {
                        members.extend(extract_object_keys(ro));
                    });
                    if let Expression::ArrowFunctionExpression(af) = arg {
                        if let ArrowFunctionBody::FunctionBody(fb) = &af.body {
                            collect_setup_store_locals(fb, &mut actions, &mut state_keys);
                        }
                    } else if let Expression::FunctionExpression(f) = arg {
                        if let Some(fb) = &f.body {
                            collect_setup_store_locals(fb, &mut actions, &mut state_keys);
                        }
                    }
                }
                _ => {}
            }
        }
    } else if let Some(arg0) = call
        .arguments
        .first()
        .and_then(Argument::as_expression)
        .map(Expression::get_inner_expression)
    {
        incomplete |= visit_fn_returned_objects(arg0, &mut |so| {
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
        });
    }
    members.extend(state_keys.iter().cloned());
    members.extend(actions.iter().cloned());
    Some((
        StoreSpec {
            store_node_id: format!("store:{skey}"),
            actions,
            members,
            members_incomplete: incomplete,
        },
        state_keys,
    ))
}

fn obj_has_spread(obj: &ObjectExpression<'_>) -> bool {
    obj.properties
        .iter()
        .any(|p| matches!(p, ObjectPropertyKind::SpreadProperty(_)))
}

fn visit_fn_returned_objects(
    expr: &Expression<'_>,
    on_obj: &mut impl FnMut(&ObjectExpression<'_>),
) -> bool {
    match expr.get_inner_expression() {
        Expression::ArrowFunctionExpression(af) => match &af.body {
            ArrowFunctionBody::FunctionBody(fb) => visit_returned_objects(Some(fb), None, on_obj),
            _ => visit_returned_objects(None, af.body.as_expression(), on_obj),
        },
        Expression::FunctionExpression(f) => {
            visit_returned_objects(f.body.as_deref(), None, on_obj)
        }
        _ => true,
    }
}

fn visit_returned_objects(
    body: Option<&FunctionBody<'_>>,
    expr_body: Option<&Expression<'_>>,
    on_obj: &mut impl FnMut(&ObjectExpression<'_>),
) -> bool {
    if let Some(e) = expr_body {
        return match e.get_inner_expression() {
            Expression::ObjectExpression(o) => {
                on_obj(o);
                obj_has_spread(o)
            }
            _ => true,
        };
    }
    let Some(fb) = body else { return true };
    let (mut saw_ret, mut incomplete) = (false, false);
    for s in &fb.statements {
        if let Statement::ReturnStatement(r) = s {
            saw_ret = true;
            if let Some(Expression::ObjectExpression(o)) =
                r.argument.as_ref().map(Expression::get_inner_expression)
            {
                on_obj(o);
                incomplete |= obj_has_spread(o);
            } else {
                incomplete = true;
            }
        }
    }
    !saw_ret || incomplete
}

fn collect_setup_store_locals(
    fb: &FunctionBody<'_>,
    actions: &mut BTreeSet<String>,
    state_keys: &mut Vec<String>,
) {
    for s in &fb.statements {
        if let Some((Declaration::FunctionDeclaration(f), _)) = stmt_decl(s) {
            if let Some(id) = &f.id {
                actions.insert(id.name.to_string());
            }
        } else if let Some((Declaration::VariableDeclaration(vd), _)) = stmt_decl(s) {
            for d in &vd.declarations {
                if let (Some(n), Some(init)) = (d.id.get_identifier_name(), &d.init) {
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

fn extract_selector_members(expr: &Expression<'_>) -> Vec<String> {
    let mut out = BTreeSet::new();
    let (param, body_expr, stmts) = match expr.get_inner_expression() {
        Expression::ArrowFunctionExpression(af) => (
            af.params
                .items
                .first()
                .and_then(|p| p.pattern.get_identifier_name()),
            af.body.as_expression(),
            match &af.body {
                ArrowFunctionBody::FunctionBody(fb) => Some(fb.statements.as_slice()),
                _ => None,
            },
        ),
        Expression::FunctionExpression(f) => (
            f.params
                .items
                .first()
                .and_then(|p| p.pattern.get_identifier_name()),
            None,
            f.body.as_deref().map(|b| b.statements.as_slice()),
        ),
        _ => return Vec::new(),
    };
    let Some(pname) = param else {
        return Vec::new();
    };
    if let Some(e) = body_expr {
        collect_param_props(e, pname.as_str(), &mut out);
    }
    if let Some(ss) = stmts {
        for s in ss {
            if let Statement::ReturnStatement(r) = s {
                if let Some(a) = &r.argument {
                    collect_param_props(a, pname.as_str(), &mut out);
                }
            }
        }
    }
    out.into_iter().collect()
}

fn collect_param_props(expr: &Expression<'_>, pname: &str, out: &mut BTreeSet<String>) {
    match expr.get_inner_expression() {
        Expression::StaticMemberExpression(sm) => {
            if sm
                .object
                .get_identifier_reference()
                .is_some_and(|i| i.name.as_str() == pname)
            {
                out.insert(sm.property.name.to_string());
            } else {
                collect_param_props(&sm.object, pname, out);
            }
        }
        Expression::ObjectExpression(o) => {
            for p in o
                .properties
                .iter()
                .filter_map(ObjectPropertyKind::as_property)
            {
                collect_param_props(&p.value, pname, out);
            }
        }
        Expression::ArrayExpression(arr) => {
            for el in &arr.elements {
                if let Some(e) = el.as_expression() {
                    collect_param_props(e, pname, out);
                }
            }
        }
        _ => {}
    }
}

pub(super) fn extract_patch_keys(expr: &Expression<'_>) -> Vec<String> {
    match expr.get_inner_expression() {
        Expression::ObjectExpression(o) => extract_object_keys(o),
        Expression::ArrowFunctionExpression(af) => {
            let pname = af
                .params
                .items
                .first()
                .and_then(|p| p.pattern.get_identifier_name())
                .map(|s| s.as_str());
            let mut out = BTreeSet::new();
            if let Some(Expression::ObjectExpression(o)) = af
                .body
                .as_expression()
                .map(Expression::get_inner_expression)
            {
                out.extend(extract_object_keys(o));
            } else if let (Some(pn), ArrowFunctionBody::FunctionBody(fb)) = (pname, &af.body) {
                for s in &fb.statements {
                    match s {
                        Statement::ReturnStatement(r) => {
                            if let Some(Expression::ObjectExpression(o)) =
                                r.argument.as_ref().map(Expression::get_inner_expression)
                            {
                                out.extend(extract_object_keys(o));
                            }
                        }
                        Statement::ExpressionStatement(es) => {
                            if let Expression::AssignmentExpression(a) =
                                es.expression.get_inner_expression()
                            {
                                if let Some(MemberExpression::StaticMemberExpression(sm)) = a
                                    .left
                                    .as_simple_assignment_target()
                                    .and_then(|t| t.as_member_expression())
                                {
                                    if sm
                                        .object
                                        .get_identifier_reference()
                                        .is_some_and(|i| i.name.as_str() == pn)
                                    {
                                        out.insert(sm.property.name.to_string());
                                    }
                                }
                            }
                        }
                        _ => {}
                    }
                }
            }
            out.into_iter().collect()
        }
        _ => Vec::new(),
    }
}
