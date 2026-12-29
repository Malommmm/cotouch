use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

use proc_macro2::TokenTree;
use serde_json::{json, Value};
use sqlparser::{
    ast::{AlterTableOperation, ObjectType, Statement},
    dialect::{Dialect, GenericDialect, MySqlDialect, PostgreSqlDialect, SQLiteDialect},
    parser::Parser as SqlParser,
};
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
};

use super::sql_ast::{analyze_sql_query, obj_last_lower};
use super::{expr_path_str, expr_str_lit, make_node};
use crate::extractors::rust_tauri::{path_str, push_edge};
use crate::extractors::{read_lossy, RepoContext};
use crate::schema::{EdgeRelation, EdgeRow, NodeKind, NodeRole, NodeRow, Provenance};

pub(super) struct InlineSqlxVisitor {
    pub(super) sqlx_in_scope: bool,
    pub(super) queries: Vec<(String, usize)>,
}
impl<'ast> Visit<'ast> for InlineSqlxVisitor {
    fn visit_macro(&mut self, mac: &'ast syn::Macro) {
        let p = path_str(&mac.path);
        if p.starts_with("sqlx::query")
            || matches!(p.as_str(), "query_as" | "query_scalar")
            || (self.sqlx_in_scope && p == "query")
        {
            if let Some(sql) = mac.tokens.clone().into_iter().find_map(|tt| match tt {
                TokenTree::Literal(l) => syn::parse_str::<syn::LitStr>(&l.to_string())
                    .ok()
                    .map(|s| s.value()),
                _ => None,
            }) {
                self.queries.push((sql, mac.span().start().line.max(1)));
            }
        }
        visit::visit_macro(self, mac);
    }
    fn visit_expr_call(&mut self, c: &'ast syn::ExprCall) {
        if expr_path_str(&c.func).is_some_and(|p| {
            p.starts_with("sqlx::query")
                || (self.sqlx_in_scope
                    && matches!(p.as_str(), "query" | "query_as" | "query_scalar"))
        }) {
            if let Some(sql) = c.args.first().and_then(expr_str_lit) {
                self.queries.push((sql, c.span().start().line.max(1)));
            }
        }
        visit::visit_expr_call(self, c);
    }
}

pub(super) struct MigTable {
    qfile: String,
    lines: (usize, usize),
    columns: BTreeMap<String, String>,
    dropped: BTreeSet<String>,
}
pub(super) fn replay_sql_migrations(
    ctx: &RepoContext<'_>,
    root: &Path,
    mig_files: &[String],
    nodes: &mut BTreeMap<String, NodeRow>,
) -> (BTreeMap<String, MigTable>, BTreeSet<String>) {
    let (mut tables, mut dropped_tables) = (BTreeMap::<String, MigTable>::new(), BTreeSet::new());
    for rel in mig_files {
        let Some(raw) = read_lossy(&root.join(rel)) else {
            continue;
        };
        let (qfile, lcnt) = (ctx.qualify_file(rel), raw.lines().count().max(1));
        for stmt in parse_sql_multi(&raw, None) {
            match stmt {
                Statement::CreateTable(ct) => {
                    let tname = obj_last_lower(&ct.name);
                    dropped_tables.remove(&tname);
                    let e = tables.entry(tname).or_insert_with(|| MigTable {
                        qfile: qfile.clone(),
                        lines: (1, lcnt),
                        columns: BTreeMap::new(),
                        dropped: BTreeSet::new(),
                    });
                    (e.qfile, e.lines) = (qfile.clone(), (1, lcnt));
                    for col in &ct.columns {
                        let cn = col.name.value.to_ascii_lowercase();
                        e.dropped.remove(&cn);
                        e.columns.insert(cn, col.data_type.to_string());
                    }
                }
                Statement::AlterTable(at) => {
                    if let Some(tbl) = tables.get_mut(&obj_last_lower(&at.name)) {
                        for op in &at.operations {
                            match op {
                                AlterTableOperation::AddColumn { column_def: cd, .. } => {
                                    let cn = cd.name.value.to_ascii_lowercase();
                                    tbl.dropped.remove(&cn);
                                    tbl.columns.insert(cn, cd.data_type.to_string());
                                }
                                AlterTableOperation::DropColumn { column_names, .. } => {
                                    for id in column_names {
                                        let cn = id.value.to_ascii_lowercase();
                                        tbl.columns.remove(&cn);
                                        tbl.dropped.insert(cn);
                                    }
                                }
                                AlterTableOperation::RenameColumn {
                                    old_column_name: o,
                                    new_column_name: n,
                                } => {
                                    let (oc, nc) = (
                                        o.value.to_ascii_lowercase(),
                                        n.value.to_ascii_lowercase(),
                                    );
                                    let dt =
                                        tbl.columns.remove(&oc).unwrap_or_else(|| "UNKNOWN".into());
                                    tbl.dropped.insert(oc);
                                    tbl.dropped.remove(&nc);
                                    tbl.columns.insert(nc, dt);
                                }
                                _ => {}
                            }
                        }
                    }
                }
                Statement::Drop {
                    object_type: ObjectType::Table,
                    names,
                    ..
                } => {
                    for n in &names {
                        let t = obj_last_lower(n);
                        tables.remove(&t);
                        dropped_tables.insert(t);
                    }
                }
                _ => {}
            }
        }
    }
    for (tname, st) in &tables {
        nodes.insert(format!("table:{tname}"), make_node(format!("table:{tname}"), &st.qfile, NodeKind::Table, NodeRole::DbTable, tname.clone(), st.lines, Provenance::SqlAst, json!({"columns": st.columns.keys().collect::<Vec<_>>(), "column_types": st.columns, "dropped_columns": st.dropped})));
    }
    (tables, dropped_tables)
}
pub(super) fn ingest_sqlx_query_file(
    ctx: &RepoContext<'_>,
    root: &Path,
    rel: &str,
    tables: &BTreeMap<String, MigTable>,
    dropped_tables: &BTreeSet<String>,
    nodes: &mut BTreeMap<String, NodeRow>,
    edges: &mut BTreeMap<(String, String, EdgeRelation), EdgeRow>,
) {
    let Some((lcnt, doc)) = read_lossy(&root.join(rel)).and_then(|r| {
        serde_json::from_str::<Value>(&r)
            .ok()
            .map(|v| (r.lines().count().max(1), v))
    }) else {
        return;
    };
    let (Some(sql), db_name) = (
        doc.get("query").and_then(Value::as_str),
        doc.get("db_name").and_then(Value::as_str),
    ) else {
        return;
    };
    let is_dqs_db = db_name.is_some_and(|s| {
        let l = s.to_ascii_lowercase();
        l.contains("sqlite") || l.contains("mysql") || l.contains("maria")
    });
    let (qfile, info) = (ctx.qualify_file(rel), analyze_sql_query(sql, db_name));
    let (nid, all_touched) = (
        format!("sqlx_query:{qfile}"),
        info.reads.union(&info.writes).cloned().collect::<Vec<_>>(),
    );
    let known_touched: Vec<&String> = all_touched
        .iter()
        .filter(|t| tables.contains_key(*t))
        .collect();
    let strict_unqual =
        known_touched.len() == all_touched.len() && info.ctes.is_empty() && !info.has_derived;
    let mut drift_set: BTreeSet<(String, String)> = all_touched
        .iter()
        .filter(|t| dropped_tables.contains(*t))
        .map(|t| (t.clone(), "*".into()))
        .collect();
    for (qual, col, qstyle) in &info.col_refs {
        if qual.is_none() && (info.proj_aliases.contains(col) || info.ctes.contains(col)) {
            continue;
        }
        if let Some(q) = qual {
            let target = info.aliases.get(q).unwrap_or(q);
            if tables
                .get(target)
                .is_some_and(|mt| !mt.columns.contains_key(col))
            {
                drift_set.insert((target.clone(), col.clone()));
            }
        } else if !known_touched.is_empty()
            && !known_touched
                .iter()
                .any(|t| tables[*t].columns.contains_key(col))
        {
            if let Some(blamed) = known_touched
                .iter()
                .find(|t| tables[**t].dropped.contains(col))
            {
                drift_set.insert(((*blamed).clone(), col.clone()));
            } else if strict_unqual && !(is_dqs_db && *qstyle == Some('"')) {
                drift_set.insert((known_touched[0].clone(), col.clone()));
            }
        }
    }
    let drifts: Vec<Value> = drift_set.into_iter().map(|(tbl, col)| json!({"code": "SQLX_SCHEMA_DRIFT", "table": tbl, "missing_column": col, "query_file": qfile})).collect();
    for (set, rel_k) in [
        (&info.reads, EdgeRelation::ReadsTable),
        (&info.writes, EdgeRelation::WritesTable),
    ] {
        for t in set {
            push_edge(
                edges,
                &nid,
                &format!("table:{t}"),
                rel_k,
                &qfile,
                1,
                json!({}),
            );
        }
    }
    let (stem, ref_cols) = (
        rel.rsplit('/')
            .next()
            .unwrap_or(rel)
            .trim_end_matches(".json")
            .to_string(),
        info.col_refs
            .iter()
            .filter(|(q, _, qs)| q.is_some() || !(is_dqs_db && *qs == Some('"')))
            .map(|(_, c, _)| c.as_str())
            .collect::<BTreeSet<_>>(),
    );
    nodes.insert(nid.clone(), make_node(nid, &qfile, NodeKind::MacroCall, NodeRole::Repository, stem, (1, lcnt), Provenance::Sqlx, json!({"query": sql, "tables": all_touched, "referenced_columns": ref_cols, "sqlx_schema_drift": drifts})));
}
pub(super) fn parse_sql_multi(sql: &str, db_name: Option<&str>) -> Vec<Statement> {
    let (pg, my, sq, ge): (&dyn Dialect, &dyn Dialect, &dyn Dialect, &dyn Dialect) = (
        &PostgreSqlDialect {},
        &MySqlDialect {},
        &SQLiteDialect {},
        &GenericDialect {},
    );
    let l = db_name.unwrap_or("").to_ascii_lowercase();
    let order = if l.contains("mysql") || l.contains("maria") {
        [my, sq, ge, pg]
    } else if l.contains("sqlite") {
        [sq, my, ge, pg]
    } else {
        [pg, ge, my, sq]
    };
    order
        .into_iter()
        .find_map(|d| SqlParser::parse_sql(d, sql).ok())
        .unwrap_or_default()
}
