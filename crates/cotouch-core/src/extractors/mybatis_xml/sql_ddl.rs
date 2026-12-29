use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet};

use serde_json::json;
use sqlparser::ast::{AlterTableOperation, ObjectName, ObjectType, Statement};
use sqlparser::dialect::{Dialect, GenericDialect, MySqlDialect, PostgreSqlDialect, SQLiteDialect};
use sqlparser::parser::Parser as SqlParser;

use super::sql_lex::split_sql_statements;
use crate::extractors::RepoContext;
use crate::schema::{Confidence, ExtractedUnit, NodeKind, NodeRole, NodeRow, Provenance};

struct SqlTableState {
    latest_qfile: String,
    latest_lines: (usize, usize),
    columns: BTreeMap<String, String>,
    dropped: BTreeSet<String>,
    source_files: Vec<String>,
}

fn push_source_file(files: &mut Vec<String>, qfile: &str) {
    if !files.iter().any(|f| f == qfile) {
        files.push(qfile.to_string());
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum NatSeg {
    Num(String),
    Text(String),
}

impl PartialOrd for NatSeg {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for NatSeg {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (NatSeg::Num(a), NatSeg::Num(b)) => a.len().cmp(&b.len()).then_with(|| a.cmp(b)),
            (NatSeg::Text(a), NatSeg::Text(b)) => a.cmp(b),
            (NatSeg::Num(_), NatSeg::Text(_)) => Ordering::Less,
            (NatSeg::Text(_), NatSeg::Num(_)) => Ordering::Greater,
        }
    }
}

fn natural_key(name: &str) -> Vec<NatSeg> {
    let mut out = Vec::new();
    let bytes = name.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i].is_ascii_digit() {
            let start = i;
            while i < bytes.len() && bytes[i].is_ascii_digit() {
                i += 1;
            }
            let stripped = name[start..i].trim_start_matches('0');
            out.push(NatSeg::Num(if stripped.is_empty() {
                "0".to_string()
            } else {
                stripped.to_string()
            }));
        } else {
            let start = i;
            while i < bytes.len() && !bytes[i].is_ascii_digit() {
                let ch = name[i..].chars().next().expect("valid utf8 boundary");
                i += ch.len_utf8();
            }
            out.push(NatSeg::Text(name[start..i].to_ascii_lowercase()));
        }
    }
    out
}

pub(super) fn extract_sql_ddl_units(
    ctx: &RepoContext<'_>,
    sql_files: &[(String, String)],
) -> Vec<(String, ExtractedUnit)> {
    let mut ordered: Vec<(Vec<NatSeg>, String, &str, &str)> = sql_files
        .iter()
        .filter(|(rel, _)| !rel.to_ascii_lowercase().ends_with(".down.sql"))
        .map(|(rel, src)| {
            let norm = rel.replace('\\', "/");
            let base = norm.rsplit('/').next().unwrap_or(&norm).to_string();
            (natural_key(&base), norm, rel.as_str(), src.as_str())
        })
        .collect();
    ordered.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

    let mut units_map: BTreeMap<String, ExtractedUnit> = BTreeMap::new();
    let mut tables: BTreeMap<String, SqlTableState> = BTreeMap::new();

    for (_, norm, rel, src) in ordered {
        let qfile = ctx.qualify_file(rel);
        let lcnt = src.lines().count().max(1);
        let fname = norm.rsplit('/').next().unwrap_or(&norm).to_string();
        units_map
            .entry(qfile.clone())
            .or_default()
            .nodes
            .push(NodeRow {
                node_id: format!("file:{qfile}"),
                file: qfile.clone(),
                kind: NodeKind::File,
                role: NodeRole::DbTable,
                name: fname,
                start_line: 1,
                end_line: lcnt,
                platform_tag: String::new(),
                provenance: Provenance::SqlAst,
                confidence: Confidence::Exact,
                meta_json: "{}".into(),
            });

        for raw_stmt in split_sql_statements(src, true) {
            for stmt in parse_ddl_stmt(&raw_stmt) {
                apply_ddl_stmt(stmt, &qfile, (1, lcnt), &mut tables);
            }
        }
    }

    for (tname, st) in tables {
        let columns: Vec<&str> = st.columns.keys().map(String::as_str).collect();
        let dropped: Vec<&str> = st.dropped.iter().map(String::as_str).collect();
        let sources: Vec<&str> = st.source_files.iter().map(String::as_str).collect();
        let meta = json!({
            "columns": columns,
            "column_types": st.columns,
            "dropped_columns": dropped,
            "source_files": sources,
        });
        units_map
            .entry(st.latest_qfile.clone())
            .or_default()
            .nodes
            .push(NodeRow {
                node_id: format!("table:{tname}"),
                file: st.latest_qfile,
                kind: NodeKind::Table,
                role: NodeRole::DbTable,
                name: tname,
                start_line: st.latest_lines.0,
                end_line: st.latest_lines.1,
                platform_tag: String::new(),
                provenance: Provenance::SqlAst,
                confidence: Confidence::Exact,
                meta_json: meta.to_string(),
            });
    }

    units_map.into_iter().collect()
}

fn apply_ddl_stmt(
    stmt: Statement,
    qfile: &str,
    lines: (usize, usize),
    tables: &mut BTreeMap<String, SqlTableState>,
) {
    match stmt {
        Statement::CreateTable(ct) => {
            let tname = obj_last_lower(&ct.name);
            if tname.is_empty() {
                return;
            }
            let st = tables.entry(tname).or_insert_with(|| SqlTableState {
                latest_qfile: qfile.to_string(),
                latest_lines: lines,
                columns: BTreeMap::new(),
                dropped: BTreeSet::new(),
                source_files: Vec::new(),
            });
            st.latest_qfile = qfile.to_string();
            st.latest_lines = lines;
            push_source_file(&mut st.source_files, qfile);
            for col in &ct.columns {
                let cn = clean_ident(&col.name.value);
                st.dropped.remove(&cn);
                st.columns.insert(cn, col.data_type.to_string());
            }
        }
        Statement::AlterTable(at) => {
            let tname = obj_last_lower(&at.name);
            if tname.is_empty() {
                return;
            }
            let st = tables.entry(tname).or_insert_with(|| SqlTableState {
                latest_qfile: qfile.to_string(),
                latest_lines: lines,
                columns: BTreeMap::new(),
                dropped: BTreeSet::new(),
                source_files: Vec::new(),
            });
            st.latest_qfile = qfile.to_string();
            st.latest_lines = lines;
            push_source_file(&mut st.source_files, qfile);
            for op in &at.operations {
                match op {
                    AlterTableOperation::AddColumn { column_def: cd, .. } => {
                        let cn = clean_ident(&cd.name.value);
                        st.dropped.remove(&cn);
                        st.columns.insert(cn, cd.data_type.to_string());
                    }
                    AlterTableOperation::DropColumn { column_names, .. } => {
                        for id in column_names {
                            let cn = clean_ident(&id.value);
                            st.columns.remove(&cn);
                            st.dropped.insert(cn);
                        }
                    }
                    AlterTableOperation::RenameColumn {
                        old_column_name,
                        new_column_name,
                    } => {
                        let oc = clean_ident(&old_column_name.value);
                        let nc = clean_ident(&new_column_name.value);
                        let dt = st.columns.remove(&oc).unwrap_or_else(|| "UNKNOWN".into());
                        st.dropped.insert(oc);
                        st.dropped.remove(&nc);
                        st.columns.insert(nc, dt);
                    }
                    AlterTableOperation::ChangeColumn {
                        old_name,
                        new_name,
                        data_type,
                        ..
                    } => {
                        let oc = clean_ident(&old_name.value);
                        let nc = clean_ident(&new_name.value);
                        if oc != nc {
                            st.columns.remove(&oc);
                            st.dropped.insert(oc);
                        }
                        st.dropped.remove(&nc);
                        st.columns.insert(nc, data_type.to_string());
                    }
                    AlterTableOperation::ModifyColumn {
                        col_name,
                        data_type,
                        ..
                    } => {
                        let cn = clean_ident(&col_name.value);
                        st.dropped.remove(&cn);
                        st.columns.insert(cn, data_type.to_string());
                    }
                    _ => {}
                }
            }
        }
        Statement::Drop {
            object_type: ObjectType::Table,
            names,
            ..
        } => {
            for n in &names {
                tables.remove(&obj_last_lower(n));
            }
        }
        _ => {}
    }
}

fn parse_ddl_stmt(sql: &str) -> Vec<Statement> {
    let dialects: [&dyn Dialect; 4] = [
        &MySqlDialect {},
        &PostgreSqlDialect {},
        &SQLiteDialect {},
        &GenericDialect {},
    ];
    dialects
        .into_iter()
        .find_map(|d| SqlParser::parse_sql(d, sql).ok())
        .unwrap_or_default()
}

fn obj_last_lower(name: &ObjectName) -> String {
    let s = name.to_string();
    clean_ident(s.rsplit('.').next().unwrap_or(&s))
}

fn clean_ident(s: &str) -> String {
    s.trim()
        .trim_matches(|c| matches!(c, '"' | '`' | '\'' | '[' | ']'))
        .to_ascii_lowercase()
}
