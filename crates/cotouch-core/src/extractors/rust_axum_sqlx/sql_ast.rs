use std::collections::{BTreeSet, HashMap, HashSet};

use sqlparser::ast::{
    Expr as SqlExpr, ObjectName, Query, SelectItem, SetExpr, Statement, TableFactor, TableWithJoins,
};

use super::sql_migrations::parse_sql_multi;

#[derive(Default)]
pub(crate) struct SqlQueryInfo {
    pub(crate) reads: BTreeSet<String>,
    pub(crate) writes: BTreeSet<String>,
    pub(super) aliases: HashMap<String, String>,
    pub(super) ctes: HashSet<String>,
    pub(super) proj_aliases: HashSet<String>,
    pub(super) has_derived: bool,
    pub(super) col_refs: Vec<(Option<String>, String, Option<char>)>,
}

pub(crate) fn analyze_sql_query(sql: &str, db_name: Option<&str>) -> SqlQueryInfo {
    let mut info = SqlQueryInfo::default();
    for s in parse_sql_multi(sql, db_name) {
        visit_sql_stmt(&s, &mut info);
    }
    info
}
fn visit_sql_stmt(stmt: &Statement, info: &mut SqlQueryInfo) {
    match stmt {
        Statement::Query(q) => visit_sql_query(q, info),
        Statement::Insert(ins) => {
            let t = last_ident_lower(&ins.table.to_string());
            if !t.is_empty() {
                for c in &ins.columns {
                    info.col_refs
                        .push((Some(t.clone()), obj_last_lower(c), None));
                }
                info.writes.insert(t);
            }
            if let Some(src) = &ins.source {
                visit_sql_query(src, info);
            }
            if let Some(ret) = &ins.returning {
                visit_select_items(ret, info);
            }
        }
        Statement::Update(up) => {
            if let Some(t) = record_tf(&up.table.relation, false, info) {
                for a in &up.assignments {
                    if let Some(last) = a.target.to_string().rsplit('.').next() {
                        info.col_refs
                            .push((Some(t.clone()), clean_ident_str(last), None));
                    }
                    visit_sql_expr(&a.value, info);
                }
            }
            for j in &up.table.joins {
                visit_join(j, info);
            }
            if let Some(e) = &up.selection {
                visit_sql_expr(e, info);
            }
            if let Some(ret) = &up.returning {
                visit_select_items(ret, info);
            }
        }
        Statement::Delete(del) => {
            let (sqlparser::ast::FromTable::WithFromKeyword(tbls)
            | sqlparser::ast::FromTable::WithoutKeyword(tbls)) = &del.from;
            for twj in tbls {
                record_tf(&twj.relation, false, info);
                for j in &twj.joins {
                    visit_join(j, info);
                }
            }
            if let Some(e) = &del.selection {
                visit_sql_expr(e, info);
            }
            if let Some(ret) = &del.returning {
                visit_select_items(ret, info);
            }
        }
        _ => {}
    }
}
fn visit_sql_query(q: &Query, info: &mut SqlQueryInfo) {
    if let Some(with) = &q.with {
        for cte in &with.cte_tables {
            info.ctes.insert(cte.alias.name.value.to_ascii_lowercase());
            for ca in &cte.alias.columns {
                info.proj_aliases.insert(ca.name.value.to_ascii_lowercase());
            }
            visit_sql_query(&cte.query, info);
        }
    }
    visit_set_expr(&q.body, info);
    if let Some(sqlparser::ast::OrderByKind::Expressions(es)) = q.order_by.as_ref().map(|o| &o.kind)
    {
        for oe in es {
            visit_sql_expr(&oe.expr, info);
        }
    }
}
fn visit_set_expr(se: &SetExpr, info: &mut SqlQueryInfo) {
    match se {
        SetExpr::Select(sel) => {
            for twj in &sel.from {
                visit_twj(twj, info);
            }
            visit_select_items(&sel.projection, info);
            for e in sel.selection.iter().chain(sel.having.iter()) {
                visit_sql_expr(e, info);
            }
            if let sqlparser::ast::GroupByExpr::Expressions(es, _) = &sel.group_by {
                for e in es {
                    visit_sql_expr(e, info);
                }
            }
        }
        SetExpr::Query(q) => visit_sql_query(q, info),
        SetExpr::SetOperation { left, right, .. } => {
            visit_set_expr(left, info);
            visit_set_expr(right, info);
        }
        SetExpr::Insert(s) | SetExpr::Update(s) | SetExpr::Delete(s) => visit_sql_stmt(s, info),
        _ => {}
    }
}
fn visit_select_items(items: &[SelectItem], info: &mut SqlQueryInfo) {
    for si in items {
        match si {
            SelectItem::UnnamedExpr(e) => visit_sql_expr(e, info),
            SelectItem::ExprWithAlias { expr, alias } => {
                info.proj_aliases.insert(alias.value.to_ascii_lowercase());
                visit_sql_expr(expr, info);
            }
            _ => {}
        }
    }
}
fn visit_twj(twj: &TableWithJoins, info: &mut SqlQueryInfo) {
    record_tf(&twj.relation, true, info);
    for j in &twj.joins {
        visit_join(j, info);
    }
}
fn visit_join(j: &sqlparser::ast::Join, info: &mut SqlQueryInfo) {
    record_tf(&j.relation, true, info);
    use sqlparser::ast::{JoinConstraint as JC, JoinOperator as JO};
    if let JO::Join(c)
    | JO::Inner(c)
    | JO::Left(c)
    | JO::LeftOuter(c)
    | JO::Right(c)
    | JO::RightOuter(c)
    | JO::FullOuter(c) = &j.join_operator
    {
        match c {
            JC::On(e) => visit_sql_expr(e, info),
            JC::Using(cols) => {
                for id in cols {
                    info.col_refs.push((None, obj_last_lower(id), None));
                }
            }
            _ => {}
        }
    }
}
fn record_tf(tf: &TableFactor, is_read: bool, info: &mut SqlQueryInfo) -> Option<String> {
    match tf {
        TableFactor::Table { name, alias, .. } => {
            let t = obj_last_lower(name);
            (!info.ctes.contains(&t) && !t.is_empty()).then(|| {
                if let Some(a) = alias {
                    info.aliases
                        .insert(a.name.value.to_ascii_lowercase(), t.clone());
                }
                if is_read {
                    info.reads.insert(t.clone());
                } else {
                    info.writes.insert(t.clone());
                }
                t
            })
        }
        TableFactor::Derived { subquery, .. } => {
            info.has_derived = true;
            visit_sql_query(subquery, info);
            None
        }
        TableFactor::NestedJoin {
            table_with_joins, ..
        } => {
            visit_twj(table_with_joins, info);
            None
        }
        _ => None,
    }
}
fn visit_sql_expr(e: &SqlExpr, info: &mut SqlQueryInfo) {
    match e {
        SqlExpr::Identifier(id) => {
            info.col_refs
                .push((None, id.value.to_ascii_lowercase(), id.quote_style))
        }
        SqlExpr::CompoundIdentifier(ids) if ids.len() >= 2 => info.col_refs.push((
            Some(ids[ids.len() - 2].value.to_ascii_lowercase()),
            ids[ids.len() - 1].value.to_ascii_lowercase(),
            ids[ids.len() - 1].quote_style,
        )),
        SqlExpr::BinaryOp { left, right, .. } => {
            visit_sql_expr(left, info);
            visit_sql_expr(right, info);
        }
        SqlExpr::UnaryOp { expr, .. }
        | SqlExpr::Nested(expr)
        | SqlExpr::Cast { expr, .. }
        | SqlExpr::IsNull(expr)
        | SqlExpr::IsNotNull(expr) => visit_sql_expr(expr, info),
        SqlExpr::Subquery(sq) | SqlExpr::Exists { subquery: sq, .. } => visit_sql_query(sq, info),
        SqlExpr::Between {
            expr, low, high, ..
        } => {
            for x in [expr.as_ref(), low.as_ref(), high.as_ref()] {
                visit_sql_expr(x, info);
            }
        }
        SqlExpr::Tuple(es) => {
            for x in es {
                visit_sql_expr(x, info);
            }
        }
        SqlExpr::Function(f) => {
            if let sqlparser::ast::FunctionArguments::List(al) = &f.args {
                for a in &al.args {
                    if let sqlparser::ast::FunctionArg::Unnamed(
                        sqlparser::ast::FunctionArgExpr::Expr(fe),
                    ) = a
                    {
                        visit_sql_expr(fe, info);
                    }
                }
            }
        }
        SqlExpr::Case {
            operand,
            conditions,
            else_result,
            ..
        } => {
            for op in operand.iter().chain(else_result.iter()) {
                visit_sql_expr(op, info);
            }
            for cw in conditions {
                visit_sql_expr(&cw.condition, info);
                visit_sql_expr(&cw.result, info);
            }
        }
        _ => {}
    }
}

pub(super) fn obj_last_lower(name: &ObjectName) -> String {
    last_ident_lower(&name.to_string())
}
fn last_ident_lower(s: &str) -> String {
    clean_ident_str(s.rsplit('.').next().unwrap_or(""))
}
fn clean_ident_str(s: &str) -> String {
    s.trim()
        .trim_matches(|c| matches!(c, '"' | '`' | '\'' | '[' | ']'))
        .to_ascii_lowercase()
}
