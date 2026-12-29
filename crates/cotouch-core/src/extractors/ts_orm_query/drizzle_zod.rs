use std::collections::{BTreeMap, HashMap, HashSet};

use oxc_ast::ast::*;
use serde_json::json;

use super::OrmQueryWalker;
use crate::extractors::ts_contracts::{expr_to_url_string, key_str};
use crate::schema::{Confidence, EdgeRelation, EdgeRow, NodeKind, NodeRole};

const DRIZZLE_TABLE_FNS: &[&str] = &["pgTable", "mysqlTable", "sqliteTable"];

impl<'a> OrmQueryWalker<'a> {
    pub(super) fn try_extract_drizzle(
        &mut self,
        var_name: Option<&str>,
        call: &CallExpression<'_>,
        span_lines: (usize, usize),
    ) -> bool {
        let callee_name = match call.callee.get_inner_expression() {
            Expression::Identifier(id) => id.name.as_str(),
            Expression::StaticMemberExpression(sm) => sm.property.name.as_str(),
            _ => return false,
        };
        if !DRIZZLE_TABLE_FNS.contains(&callee_name) {
            return false;
        }
        let Some(tbl_raw) = call
            .arguments
            .first()
            .and_then(Argument::as_expression)
            .and_then(expr_to_url_string)
        else {
            return false;
        };
        let Some(cols_arg) = call.arguments.get(1).and_then(Argument::as_expression) else {
            return false;
        };
        let Some(cols_obj) = unwrap_drizzle_columns_obj(cols_arg) else {
            return false;
        };
        let mut fields = Vec::new();
        let mut cols = Vec::new();
        for p in &cols_obj.properties {
            let ObjectPropertyKind::ObjectProperty(op) = p else {
                continue;
            };
            let Some(fk) = key_str(&op.key) else { continue };
            let col_name = extract_drizzle_col_name(&op.value).unwrap_or_else(|| fk.clone());
            fields.push(fk);
            cols.push(col_name);
        }
        let tbl_low = tbl_raw.to_ascii_lowercase();
        let tbl_id = format!("table:{tbl_low}");
        self.insert_node(
            tbl_id.clone(),
            NodeKind::Table,
            NodeRole::DbTable,
            tbl_low.clone(),
            span_lines,
            // Inferred so authoritative SQL DDL tables (Exact + source_files) always win.
            Confidence::Inferred,
            json!({ "columns": cols, "orm": "drizzle" }),
        );
        if let Some(vn) = var_name {
            let ent_id = format!("type:fe:{vn}");
            self.insert_node(
                ent_id.clone(),
                NodeKind::TypeContract,
                NodeRole::Entity,
                vn.to_string(),
                span_lines,
                Confidence::Exact,
                json!({
                    "table_name": tbl_low,
                    "fields": fields,
                    "persisted_fields": fields,
                    "db_columns": cols,
                    "orm": "drizzle",
                }),
            );
            self.edges.insert(
                (ent_id.clone(), tbl_id.clone(), EdgeRelation::ReadsTable),
                EdgeRow {
                    src_id: ent_id,
                    dst_id: tbl_id,
                    relation: EdgeRelation::ReadsTable,
                    confidence: Confidence::Exact,
                    evidence: format!("{}:{}", self.qfile, span_lines.0),
                    meta_json: "{}".into(),
                },
            );
        }
        true
    }
}

pub(super) fn eval_zod_schema(
    expr: &Expression<'_>,
    known: &HashMap<String, BTreeMap<String, String>>,
) -> Option<BTreeMap<String, String>> {
    let e = expr.get_inner_expression();
    if let Expression::Identifier(id) = e {
        return known.get(id.name.as_str()).cloned();
    }
    let Expression::CallExpression(call) = e else {
        return None;
    };
    let Expression::StaticMemberExpression(sm) = call.callee.get_inner_expression() else {
        return None;
    };
    let prop = sm.property.name.as_str();
    if prop == "object" {
        let is_z = sm
            .object
            .get_identifier_reference()
            .is_some_and(|i| matches!(i.name.as_str(), "z" | "zod"));
        if !is_z {
            return None;
        }
        let Expression::ObjectExpression(obj) = call
            .arguments
            .first()?
            .as_expression()?
            .get_inner_expression()
        else {
            return None;
        };
        return Some(extract_zod_obj_fields(obj));
    }
    let mut base = eval_zod_schema(&sm.object, known)?;
    match prop {
        "extend" | "merge" => {
            if let Some(arg) = call.arguments.first().and_then(Argument::as_expression) {
                if let Expression::ObjectExpression(obj) = arg.get_inner_expression() {
                    base.extend(extract_zod_obj_fields(obj));
                } else if let Some(other) = eval_zod_schema(arg, known) {
                    base.extend(other);
                }
            }
        }
        "omit" => {
            if let Some(Expression::ObjectExpression(obj)) = call
                .arguments
                .first()
                .and_then(Argument::as_expression)
                .map(Expression::get_inner_expression)
            {
                for p in &obj.properties {
                    if let Some(k) = true_flag_prop_key(p) {
                        base.remove(&k);
                    }
                }
            }
        }
        "pick" => {
            if let Some(Expression::ObjectExpression(obj)) = call
                .arguments
                .first()
                .and_then(Argument::as_expression)
                .map(Expression::get_inner_expression)
            {
                let keep: HashSet<String> = obj
                    .properties
                    .iter()
                    .filter_map(true_flag_prop_key)
                    .collect();
                base.retain(|k, _| keep.contains(k));
            }
        }
        _ => {}
    }
    Some(base)
}

fn true_flag_prop_key(p: &ObjectPropertyKind<'_>) -> Option<String> {
    let ObjectPropertyKind::ObjectProperty(op) = p else {
        return None;
    };
    let Expression::BooleanLiteral(b) = op.value.get_inner_expression() else {
        return None;
    };
    b.value.then(|| key_str(&op.key)).flatten()
}

fn unwrap_drizzle_columns_obj<'a>(expr: &'a Expression<'a>) -> Option<&'a ObjectExpression<'a>> {
    match expr.get_inner_expression() {
        Expression::ObjectExpression(o) => Some(o),
        Expression::ArrowFunctionExpression(af) => match &af.body {
            ArrowFunctionBody::FunctionBody(fb) => fb.statements.iter().find_map(|s| match s {
                Statement::ReturnStatement(r) => {
                    match r.argument.as_ref()?.get_inner_expression() {
                        Expression::ObjectExpression(o) => Some(&**o),
                        _ => None,
                    }
                }
                _ => None,
            }),
            _ => match af.body.as_expression()?.get_inner_expression() {
                Expression::ObjectExpression(o) => Some(o),
                _ => None,
            },
        },
        _ => None,
    }
}

fn extract_drizzle_col_name(expr: &Expression<'_>) -> Option<String> {
    let mut cur = expr.get_inner_expression();
    while let Expression::CallExpression(c) = cur {
        if let Expression::StaticMemberExpression(sm) = c.callee.get_inner_expression() {
            if matches!(
                sm.object.get_inner_expression(),
                Expression::CallExpression(_)
            ) {
                cur = &sm.object;
                continue;
            }
        }
        return c
            .arguments
            .first()
            .and_then(Argument::as_expression)
            .and_then(expr_to_url_string);
    }
    None
}

fn extract_zod_obj_fields(obj: &ObjectExpression<'_>) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    for p in &obj.properties {
        if let ObjectPropertyKind::ObjectProperty(op) = p {
            if let Some(k) = key_str(&op.key) {
                out.insert(k, infer_zod_type(&op.value).to_string());
            }
        }
    }
    out
}

fn infer_zod_type(expr: &Expression<'_>) -> &'static str {
    let mut cur = expr.get_inner_expression();
    while let Expression::CallExpression(c) = cur {
        if let Expression::StaticMemberExpression(sm) = c.callee.get_inner_expression() {
            let prop = sm.property.name.as_str();
            if sm
                .object
                .get_identifier_reference()
                .is_some_and(|i| matches!(i.name.as_str(), "z" | "zod"))
            {
                return match prop {
                    "string" | "enum" | "uuid" => "string",
                    "number" => "number",
                    "boolean" => "boolean",
                    "bigint" => "bigint",
                    "array" => "array",
                    "object" => "object",
                    _ => "unknown",
                };
            }
            cur = &sm.object;
        } else {
            break;
        }
    }
    "unknown"
}
