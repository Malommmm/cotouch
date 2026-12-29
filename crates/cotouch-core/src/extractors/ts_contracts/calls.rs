use oxc_ast::ast::*;
use serde_json::json;

use super::dto::{expr_to_url_string, extract_object_keys_info, obj_prop, obj_str};
use super::stores::extract_patch_keys;
use super::{extract_perm_codes, FileExtractCtx};
use crate::extractors::canonicalize_http_path;
use crate::extractors::ts_resolver::{apply_member_prop, builtin_seed_spec, http_method_from_prop};
use crate::schema::{EdgeRelation, NodeKind, NodeRole};

impl<'a> FileExtractCtx<'a> {
    pub(super) fn visit_call(&mut self, call: &CallExpression<'_>, anchor: &str) {
        let span @ (sl, _) = self.lines.span_lines(call.span);
        self.visit_args(&call.arguments, anchor);
        let callee = call.callee.get_inner_expression();
        match callee {
            Expression::Identifier(id) => {
                if let Some((sid, member)) =
                    self.st.store_action_vars.get(id.name.as_str()).cloned()
                {
                    self.push_store_edge(
                        anchor,
                        &sid,
                        EdgeRelation::WritesStore,
                        sl,
                        &[member],
                        &[],
                        false,
                    );
                    return;
                }
                if is_rbac_fn(id.name.as_str()) {
                    if let Some(a0) = call.arguments.first().and_then(Argument::as_expression) {
                        for code in extract_perm_codes(a0) {
                            self.emit_perm_code(anchor, &code, sl, id.name.as_str());
                        }
                        return;
                    }
                }
            }
            Expression::StaticMemberExpression(sm) => {
                let prop = sm.property.name.as_str();
                if let Some(oid) = sm.object.get_identifier_reference() {
                    if let Some(sid) = self.st.store_vars.get(oid.name.as_str()).cloned() {
                        if prop == "$patch" {
                            let keys = call
                                .arguments
                                .first()
                                .and_then(Argument::as_expression)
                                .map(extract_patch_keys)
                                .unwrap_or_default();
                            let used = if keys.is_empty() {
                                vec!["$patch".into()]
                            } else {
                                keys.clone()
                            };
                            self.push_store_edge(
                                anchor,
                                &sid,
                                EdgeRelation::WritesStore,
                                sl,
                                &used,
                                &keys,
                                true,
                            );
                        } else if prop != "$subscribe" && prop != "$onAction" {
                            self.push_store_edge(
                                anchor,
                                &sid,
                                EdgeRelation::WritesStore,
                                sl,
                                &[prop.to_string()],
                                &[],
                                false,
                            );
                        }
                        return;
                    }
                    if let Some(spec) = self.resolve_store_ident(oid.name.as_str()) {
                        if prop == "setState" {
                            let keys = call
                                .arguments
                                .first()
                                .and_then(Argument::as_expression)
                                .map(extract_patch_keys)
                                .unwrap_or_default();
                            let used = if keys.is_empty() {
                                vec!["setState".into()]
                            } else {
                                keys.clone()
                            };
                            self.push_store_edge(
                                anchor,
                                &spec.store_node_id,
                                EdgeRelation::WritesStore,
                                sl,
                                &used,
                                &keys,
                                true,
                            );
                            return;
                        }
                        if prop == "getState" {
                            self.push_store_edge(
                                anchor,
                                &spec.store_node_id,
                                EdgeRelation::ReadsStore,
                                sl,
                                &[],
                                &[],
                                false,
                            );
                            return;
                        }
                    }
                } else {
                    self.visit_expr(&sm.object, anchor, false);
                }
                if is_rbac_fn(prop) {
                    if let Some(a0) = call.arguments.first().and_then(Argument::as_expression) {
                        for code in extract_perm_codes(a0) {
                            self.emit_perm_code(anchor, &code, sl, prop);
                        }
                        return;
                    }
                }
            }
            _ => {}
        }
        let arg0 = || {
            call.arguments
                .first()
                .and_then(Argument::as_expression)
                .and_then(expr_to_url_string)
        };
        if self.is_test
            && matches!(callee, Expression::Identifier(id) if matches!(id.name.as_str(), "it" | "test"))
        {
            if let Some(title) = arg0() {
                let tid = format!("test:{}:L{sl}", self.qfile);
                self.add_node(
                    tid.clone(),
                    NodeKind::TestCase,
                    NodeRole::TestSuite,
                    title,
                    span,
                    json!({}),
                );
                self.st.test_ids.push(tid);
                return;
            }
        }
        let is_tauri = match callee {
            Expression::Identifier(id) => self.st.tauri_idents.contains(id.name.as_str()),
            Expression::StaticMemberExpression(sm) if sm.property.name == "invoke" => {
                sm.object.get_identifier_reference().is_some_and(|id| {
                    self.st
                        .imports
                        .get(id.name.as_str())
                        .is_some_and(|(s, _)| s.starts_with("@tauri-apps/api"))
                })
            }
            _ => false,
        };
        let fe_role = match self.file_role {
            NodeRole::FePage | NodeRole::FeComponent | NodeRole::FeApi => self.file_role,
            _ if self.ctx.is_node_server_pkg => NodeRole::Service,
            _ => NodeRole::FeApi,
        };
        if is_tauri {
            if let Some(cmd) = arg0() {
                let (akeys, aexact) = call.arguments.get(1).map_or((Vec::new(), true), |a| {
                    a.as_expression().map_or((Vec::new(), false), |e| {
                        self.extract_arg_keys_info(e, false)
                    })
                });
                let (cid, meta) = (
                    format!("fe_call:{}:tauri:{cmd}:L{sl}", self.qfile),
                    json!({ "cmd": cmd, "arg_keys": akeys, "args_exact": aexact }),
                );
                self.add_node(
                    cid.clone(),
                    NodeKind::FeCall,
                    fe_role,
                    cmd.clone(),
                    span,
                    meta.clone(),
                );
                self.push_edge(
                    &cid,
                    &format!("tauri_cmd:{cmd}"),
                    EdgeRelation::TauriInvoke,
                    sl,
                    meta,
                );
                if let Some(rt) = first_generic_dto(call.type_arguments.as_deref()) {
                    self.push_edge(
                        &cid,
                        &format!("type:{rt}"),
                        EdgeRelation::ReturnsType,
                        sl,
                        json!({}),
                    );
                }
                return;
            }
        }
        if self.ctx.is_node_server_pkg {
            if let Expression::StaticMemberExpression(sm) = callee {
                if let Some(oname) = sm
                    .object
                    .get_identifier_reference()
                    .map(|i| i.name.as_str())
                    .filter(|&n| n != "axios" && !self.st.local_axios.contains_key(n))
                {
                    if sm.property.name == "prefix" {
                        if let Some(p) = arg0() {
                            self.st.router_prefixes.insert(oname.to_string(), p);
                        }
                        return;
                    }
                    if let (Some(m), Some(sub)) =
                        (http_method_from_prop(sm.property.name.as_str()), arg0())
                    {
                        let canon =
                            canonicalize_http_path(&self.st.router_prefixes.get(oname).map_or(
                                sub.clone(),
                                |pr| {
                                    format!(
                                        "{}/{}",
                                        pr.trim_end_matches('/'),
                                        sub.trim_start_matches('/')
                                    )
                                },
                            ));
                        self.add_node(
                            format!("api:{m}:{canon}"),
                            NodeKind::Endpoint,
                            NodeRole::Controller,
                            format!("{m} {canon}"),
                            span,
                            json!({ "method": m, "canonical_path": canon }),
                        );
                        return;
                    }
                }
            }
        }
        if let Some((m, raw_url, base_ov, pfields, pexact)) = self.match_http_call(call) {
            let canon = canonicalize_http_path(
                &self
                    .extractor
                    .resolver
                    .rewrite_url_with_base(&raw_url, base_ov.as_deref()),
            );
            let (cid, meta) = (
                format!("fe_call:{}:{m}:{canon}:L{sl}", self.qfile),
                json!({ "method": m, "raw_path": raw_url, "canonical_path": canon, "payload_fields": pfields, "payload_exact": pexact }),
            );
            self.add_node(
                cid.clone(),
                NodeKind::FeCall,
                fe_role,
                format!("{m} {canon}"),
                span,
                meta.clone(),
            );
            self.push_edge(
                &cid,
                &format!("api:{m}:{canon}"),
                EdgeRelation::CallsHttp,
                sl,
                meta,
            );
            if let Some(rt) = first_generic_dto(call.type_arguments.as_deref()) {
                self.push_edge(
                    &cid,
                    &format!("type:{rt}"),
                    EdgeRelation::ReturnsType,
                    sl,
                    json!({}),
                );
            }
        }
    }
    fn match_http_call(
        &self,
        call: &CallExpression<'_>,
    ) -> Option<(String, String, Option<String>, Vec<String>, bool)> {
        let args = &call.arguments;
        let (obj, prop) = match call.callee.get_inner_expression() {
            Expression::Identifier(id) => (id.name.as_str(), None),
            Expression::StaticMemberExpression(sm) => (
                sm.object.get_identifier_reference()?.name.as_str(),
                Some(sm.property.name.as_str()),
            ),
            _ => return None,
        };
        if obj == "fetch" && prop.is_none() {
            let url = expr_to_url_string(args.first()?.as_expression()?)?;
            let (mut m, mut f, mut ex) = ("GET".to_string(), Vec::new(), true);
            if let Some(Expression::ObjectExpression(init)) = args
                .get(1)
                .and_then(Argument::as_expression)
                .map(Expression::get_inner_expression)
            {
                if let Some(mv) = obj_str(init, "method") {
                    m = mv.to_ascii_uppercase();
                }
                if let Some(b) = obj_prop(init, "body") {
                    (f, ex) = self.extract_arg_keys_info(b, true);
                }
            } else if args.get(1).is_some() {
                ex = false;
            }
            return Some((m, url, None, f, ex));
        }
        let spec =
            builtin_seed_spec(obj, prop, self.st.local_axios.get(obj).cloned()).or_else(|| {
                let (raw, mprop) = match self.st.imports.get(obj) {
                    Some((ms, im)) => {
                        let tf = self.extractor.resolver.resolve_import(self.rel_path, ms)?;
                        if im == "*" {
                            (
                                self.extractor
                                    .resolver
                                    .lookup_http_wrapper_resolved(&tf, prop?)?,
                                None,
                            )
                        } else {
                            (
                                self.extractor
                                    .resolver
                                    .lookup_http_wrapper_resolved(&tf, im)?,
                                prop,
                            )
                        }
                    }
                    None => (
                        self.extractor
                            .resolver
                            .lookup_http_wrapper_resolved(self.rel_path, obj)?,
                        prop,
                    ),
                };
                apply_member_prop(&raw, mprop)
            })?;
        if let Some(ci) = spec.config_param {
            let Expression::ObjectExpression(o) =
                args.get(ci)?.as_expression()?.get_inner_expression()
            else {
                return None;
            };
            let (f, ex) = obj_prop(o, "data")
                .or_else(|| obj_prop(o, "params"))
                .map_or((Vec::new(), true), |e| self.extract_arg_keys_info(e, true));
            return Some((
                obj_str(o, "method")
                    .unwrap_or_else(|| "GET".into())
                    .to_ascii_uppercase(),
                obj_prop(o, "url").and_then(expr_to_url_string)?,
                spec.base_url,
                f,
                ex,
            ));
        }
        let url = match &spec.fixed_url {
            Some(u) => u.clone(),
            None => expr_to_url_string(args.get(spec.url_param?)?.as_expression()?)?,
        };
        let m = spec.method.unwrap_or_else(|| {
            spec.method_param
                .and_then(|i| args.get(i)?.as_expression())
                .and_then(expr_to_url_string)
                .or(spec.default_method)
                .unwrap_or_else(|| "GET".into())
                .to_ascii_uppercase()
        });
        let (f, ex) = spec
            .data_param
            .and_then(|i| args.get(i))
            .map_or((Vec::new(), true), |arg| match arg.as_expression() {
                None => (Vec::new(), false),
                Some(e) if !spec.is_axios_query_cfg => self.extract_arg_keys_info(e, true),
                Some(e) => match e.get_inner_expression() {
                    Expression::ObjectExpression(o) => obj_prop(o, "params")
                        .map_or((Vec::new(), true), |p| self.extract_arg_keys_info(p, true)),
                    _ => (Vec::new(), false),
                },
            });
        Some((m, url, spec.base_url, f, ex))
    }
    fn extract_arg_keys_info(
        &self,
        expr: &Expression<'_>,
        unwrap_json: bool,
    ) -> (Vec<String>, bool) {
        match expr.get_inner_expression() {
            Expression::ObjectExpression(o) => extract_object_keys_info(o),
            Expression::NullLiteral(_) => (Vec::new(), true),
            Expression::Identifier(id) if id.name == "undefined" => (Vec::new(), true),
            Expression::Identifier(id) => self
                .st
                .local_obj_keys
                .get(id.name.as_str())
                .cloned()
                .unwrap_or((Vec::new(), false)),
            Expression::CallExpression(c)
                if unwrap_json && c.callee.is_specific_member_access("JSON", "stringify") =>
            {
                c.arguments
                    .first()
                    .and_then(Argument::as_expression)
                    .map_or((Vec::new(), false), |e| self.extract_arg_keys_info(e, true))
            }
            _ => (Vec::new(), false),
        }
    }
}

fn is_rbac_fn(name: &str) -> bool {
    matches!(
        name,
        "hasPermi" | "hasPermission" | "checkPermi" | "hasAuth"
    )
}

fn first_generic_dto(args: Option<&TSTypeParameterInstantiation<'_>>) -> Option<String> {
    let TSType::TSTypeReference(tr) = args?.params.first()? else {
        return None;
    };
    let TSTypeName::IdentifierReference(id) = &tr.type_name else {
        return None;
    };
    (!matches!(
        id.name.as_str(),
        "any" | "unknown" | "void" | "Record" | "Array"
    ))
    .then(|| id.name.to_string())
}
