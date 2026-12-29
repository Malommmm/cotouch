use std::fmt;

pub mod brief_check;
pub mod check_rules_m2;
pub mod extractors;
pub mod fingerprint_ast;
pub mod indexer;
pub(crate) mod indexer_m2;
pub mod ledger;
pub mod schema;
pub mod slicer;
pub mod store;
pub mod timeline;

pub use brief_check::{
    is_safe_git_range, is_safe_git_ref, normalize_git_range, run_brief, run_check, BriefHit,
    BriefReport, CheckFinding, CheckOptions, CheckReport, TableWriterInfo,
};
pub use fingerprint_ast::{ast_merkle_hash, ddmin_shrink, AstHashNode};
pub use indexer::{index_into_store, index_workspace, index_workspace_readonly};
pub use ledger::{
    format_mcp_ledger_footer, refresh_diff_ledger, ChecklistItemRow, FileDiffHunks, LedgerSnapshot,
};
pub use store::{fingerprint_v1, FileDigest, Store};

#[derive(Debug)]
pub enum CotouchError {
    Io(std::io::Error),
    Sqlite(rusqlite::Error),
    Json(serde_json::Error),
    Yaml(serde_yaml::Error),
    Message(String),
}

impl fmt::Display for CotouchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(err) => write!(f, "I/O error: {err}"),
            Self::Sqlite(err) => write!(f, "SQLite error: {err}"),
            Self::Json(err) => write!(f, "JSON error: {err}"),
            Self::Yaml(err) => write!(f, "YAML error: {err}"),
            Self::Message(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for CotouchError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io(err) => Some(err),
            Self::Sqlite(err) => Some(err),
            Self::Json(err) => Some(err),
            Self::Yaml(err) => Some(err),
            Self::Message(_) => None,
        }
    }
}

impl From<std::io::Error> for CotouchError {
    fn from(err: std::io::Error) -> Self {
        Self::Io(err)
    }
}

impl From<rusqlite::Error> for CotouchError {
    fn from(err: rusqlite::Error) -> Self {
        Self::Sqlite(err)
    }
}

impl From<serde_json::Error> for CotouchError {
    fn from(err: serde_json::Error) -> Self {
        Self::Json(err)
    }
}

impl From<serde_yaml::Error> for CotouchError {
    fn from(err: serde_yaml::Error) -> Self {
        Self::Yaml(err)
    }
}

impl From<String> for CotouchError {
    fn from(msg: String) -> Self {
        Self::Message(msg)
    }
}

impl From<&str> for CotouchError {
    fn from(msg: &str) -> Self {
        Self::Message(msg.to_string())
    }
}

pub type Result<T> = std::result::Result<T, CotouchError>;

#[cfg(test)]
mod tests {
    use serde::{Deserialize, Serialize};
    use sha2::{Digest, Sha256};

    #[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
    struct ToolchainSpikeReport {
        fts5_matched_rows: usize,
        ts_statement_count: usize,
        parse_error_count: usize,
        syn_fn_start_line: usize,
        sql_statement_count: usize,
        sha256_prefix: String,
    }

    fn verify_toolchain_spike() -> std::result::Result<ToolchainSpikeReport, String> {
        let conn = rusqlite::Connection::open_in_memory().map_err(|e| e.to_string())?;
        conn.execute_batch(
            "CREATE VIRTUAL TABLE t USING fts5(body, tokenize = 'unicode61');
             INSERT INTO t VALUES ('订单优惠券');",
        )
        .map_err(|e| e.to_string())?;
        let fts5_matched_rows: usize = conn
            .query_row(
                "SELECT COUNT(*) FROM t WHERE t MATCH '\"订单优惠券\"'",
                [],
                |row| row.get(0),
            )
            .map_err(|e| e.to_string())?;

        let alloc = oxc_allocator::Allocator::default();
        let ret =
            oxc_parser::Parser::new(&alloc, "const x: number = 1;", oxc_span::SourceType::ts())
                .parse();
        let is_var_decl = matches!(
            ret.program.body.first(),
            Some(oxc_ast::ast::Statement::VariableDeclaration(_))
        );
        if !is_var_decl {
            return Err("expected TypeScript VariableDeclaration AST node".to_string());
        }

        let _resolver = oxc_resolver::Resolver::new(oxc_resolver::ResolveOptions::default());
        let _walker_ty = std::any::type_name::<ignore::WalkBuilder>();

        let tokens: proc_macro2::TokenStream = "fn step0_probe() {}"
            .parse()
            .map_err(|e: proc_macro2::LexError| e.to_string())?;
        let item_fn: syn::ItemFn = syn::parse2(tokens).map_err(|e| e.to_string())?;
        let syn_fn_start_line = item_fn.sig.ident.span().start().line;

        let sql_stmts = sqlparser::parser::Parser::parse_sql(
            &sqlparser::dialect::GenericDialect {},
            "CREATE TABLE orders (id BIGINT PRIMARY KEY);",
        )
        .map_err(|e| e.to_string())?;

        let digest_hex = format!("{:x}", Sha256::digest(b"cotouch-v5-step0"));
        let report = ToolchainSpikeReport {
            fts5_matched_rows,
            ts_statement_count: ret.program.body.len(),
            parse_error_count: ret.diagnostics.len(),
            syn_fn_start_line,
            sql_statement_count: sql_stmts.len(),
            sha256_prefix: digest_hex[..12].to_string(),
        };

        let json = serde_json::to_string(&report).map_err(|e| e.to_string())?;
        let yaml = serde_yaml::to_string(&report).map_err(|e| e.to_string())?;
        let decoded_json: ToolchainSpikeReport =
            serde_json::from_str(&json).map_err(|e| e.to_string())?;
        let decoded_yaml: ToolchainSpikeReport =
            serde_yaml::from_str(&yaml).map_err(|e| e.to_string())?;
        if decoded_json != report || decoded_yaml != report {
            return Err("serde JSON/YAML round-trip mismatch".to_string());
        }

        Ok(report)
    }

    #[test]
    fn test_step0_bundled_sqlite_fts5_and_oxc_static_link_spike() {
        let report =
            verify_toolchain_spike().expect("Step 0 static C/Rust toolchain spike must succeed");
        assert_eq!(
            report.fts5_matched_rows, 1,
            "FTS5 unicode61 query for Chinese payload must match 1 row"
        );
        assert_eq!(
            report.parse_error_count, 0,
            "oxc_parser TypeScript parse must report 0 syntax errors"
        );
        assert_eq!(
            report.ts_statement_count, 1,
            "oxc_parser must parse 1 TypeScript statement"
        );
        assert_eq!(report.syn_fn_start_line, 1);
        assert_eq!(report.sql_statement_count, 1);
        assert_eq!(report.sha256_prefix.len(), 12);

        let tmp = tempfile::tempdir().expect("tempdir must succeed");
        let entries = ignore::WalkBuilder::new(tmp.path()).build().count();
        assert!(
            entries >= 1,
            "ignore WalkBuilder must traverse tempdir root"
        );
    }

    #[test]
    fn test_m2_task0_treesitter_grammars_and_quick_xml_link_cleanly() {
        let mut p = tree_sitter::Parser::new();
        p.set_language(&tree_sitter_java::LANGUAGE.into()).unwrap();
        p.set_language(&tree_sitter_kotlin_ng::LANGUAGE.into())
            .unwrap();
        p.set_language(&tree_sitter_go::LANGUAGE.into()).unwrap();
        p.set_language(&tree_sitter_python::LANGUAGE.into())
            .unwrap();
        let mut xml = quick_xml::Reader::from_str("<mapper namespace=\"a.B\"/>");
        assert!(xml.read_event().is_ok());
    }
}
