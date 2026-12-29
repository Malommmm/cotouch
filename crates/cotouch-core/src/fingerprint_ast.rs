use std::fmt::Write as _;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AstHashNode {
    pub kind: String,
    pub label: Option<String>,
    pub children: Vec<AstHashNode>,
}

impl AstHashNode {
    pub fn new(kind: impl Into<String>, label: Option<String>, children: Vec<AstHashNode>) -> Self {
        Self {
            kind: kind.into(),
            label,
            children,
        }
    }
}

/// GumTree bottom-up AST Merkle hash (16-byte SHA-256 prefix encoded as 32 lowercase hex chars).
/// Whitespace and comments excluded from the AST do not affect the hash, whereas any change in
/// node kind, token label, or child structure changes the Merkle digest.
pub fn ast_merkle_hash(node: &AstHashNode) -> String {
    let mut hasher = Sha256::new();
    hasher.update(b"cotouch:gumtree:v1\0");
    hasher.update((node.kind.len() as u64).to_le_bytes());
    hasher.update(node.kind.as_bytes());
    match &node.label {
        Some(lbl) => {
            hasher.update([1u8]);
            hasher.update((lbl.len() as u64).to_le_bytes());
            hasher.update(lbl.as_bytes());
        }
        None => {
            hasher.update([0u8]);
        }
    }
    hasher.update((node.children.len() as u64).to_le_bytes());
    for child in &node.children {
        let child_hash = ast_merkle_hash(child);
        hasher.update(child_hash.as_bytes());
    }
    let digest = hasher.finalize();
    let mut out = String::with_capacity(32);
    for byte in &digest[..16] {
        let _ = write!(out, "{byte:02x}");
    }
    out
}

/// Zeller & Hildebrandt `ddmin` delta-debugging shrinker (IEEE TSE 2002).
/// Given an input slice for which `predicate` holds, returns a 1-minimal subslice preserving order.
pub fn ddmin_shrink<T: Clone, F: FnMut(&[T]) -> bool>(items: &[T], mut predicate: F) -> Vec<T> {
    if items.is_empty() {
        return Vec::new();
    }
    if predicate(&[]) {
        return Vec::new();
    }

    let mut cur = items.to_vec();
    let mut n = 2usize;

    while cur.len() >= 2 {
        let len = cur.len();
        n = n.min(len);
        let mut reduced = false;

        // 1. Try reducing directly to one of the n partitions (Delta_i).
        for i in 0..n {
            let start = i * len / n;
            let end = (i + 1) * len / n;
            let subset = &cur[start..end];
            if predicate(subset) {
                cur = subset.to_vec();
                n = 2;
                reduced = true;
                break;
            }
        }
        if reduced {
            continue;
        }

        // 2. Try reducing to a complement (cur \ Delta_i). When n == 2, complements equal the two halves already checked.
        if n > 2 {
            for i in 0..n {
                let start = i * len / n;
                let end = (i + 1) * len / n;
                let mut complement = Vec::with_capacity(len - (end - start));
                complement.extend_from_slice(&cur[..start]);
                complement.extend_from_slice(&cur[end..]);
                if predicate(&complement) {
                    cur = complement;
                    n = (n - 1).max(2);
                    reduced = true;
                    break;
                }
            }
            if reduced {
                continue;
            }
        }

        // 3. Increase granularity or terminate at 1-minimality (n == len).
        if n < len {
            n = (n * 2).min(len);
        } else {
            break;
        }
    }

    cur
}

#[cfg(test)]
mod tests {
    use oxc_allocator::Allocator;
    use oxc_ast::ast::{BinaryExpression, Expression, Statement, VariableDeclaration};
    use oxc_parser::Parser;
    use oxc_span::SourceType;

    use super::*;

    fn ts_expr_to_hash_node(expr: &Expression<'_>) -> AstHashNode {
        match expr {
            Expression::Identifier(id) => AstHashNode {
                kind: "Identifier".to_string(),
                label: Some(id.name.as_str().to_string()),
                children: vec![],
            },
            Expression::NumericLiteral(num) => AstHashNode {
                kind: "NumericLiteral".to_string(),
                label: Some(num.value.to_string()),
                children: vec![],
            },
            Expression::StringLiteral(s) => AstHashNode {
                kind: "StringLiteral".to_string(),
                label: s.value.as_str().map(str::to_string),
                children: vec![],
            },
            Expression::BinaryExpression(bin) => bin_to_hash_node(bin),
            Expression::ParenthesizedExpression(paren) => ts_expr_to_hash_node(&paren.expression),
            _ => AstHashNode {
                kind: "OtherExpr".to_string(),
                label: None,
                children: vec![],
            },
        }
    }

    fn bin_to_hash_node(bin: &BinaryExpression<'_>) -> AstHashNode {
        AstHashNode {
            kind: "BinaryExpression".to_string(),
            label: Some(bin.operator.as_str().to_string()),
            children: vec![
                ts_expr_to_hash_node(&bin.left),
                ts_expr_to_hash_node(&bin.right),
            ],
        }
    }

    fn var_decl_to_hash_node(decl: &VariableDeclaration<'_>) -> AstHashNode {
        AstHashNode {
            kind: format!("VariableDeclaration:{:?}", decl.kind),
            label: None,
            children: decl
                .declarations
                .iter()
                .map(|d| AstHashNode {
                    kind: "VariableDeclarator".to_string(),
                    label: d.id.get_identifier_name().map(|s| s.as_str().to_string()),
                    children: d
                        .init
                        .as_ref()
                        .map(ts_expr_to_hash_node)
                        .into_iter()
                        .collect(),
                })
                .collect(),
        }
    }

    fn parse_ts_program_tree(src: &str) -> AstHashNode {
        let alloc = Allocator::default();
        let ret = Parser::new(&alloc, src, SourceType::ts()).parse();
        assert!(ret.diagnostics.is_empty(), "TS snippet must parse cleanly");
        AstHashNode {
            kind: "Program".to_string(),
            label: None,
            children: ret
                .program
                .body
                .iter()
                .map(|stmt| match stmt {
                    Statement::VariableDeclaration(vd) => var_decl_to_hash_node(vd),
                    Statement::ExpressionStatement(es) => AstHashNode {
                        kind: "ExpressionStatement".to_string(),
                        label: None,
                        children: vec![ts_expr_to_hash_node(&es.expression)],
                    },
                    _ => AstHashNode {
                        kind: "Statement".to_string(),
                        label: None,
                        children: vec![],
                    },
                })
                .collect(),
        }
    }

    #[test]
    fn test_ast_merkle_hash_invariant_under_formatting_and_ddmin_shrinks() {
        let compact = "const couponCode = 'VIP20';\nconst finalCents = totalCents - 2000;";
        let reformatted_with_comments = r#"
            // Leading comment added during code formatting
            const   couponCode   =   'VIP20' ;

            /* Multi-line block comment
               with extra blank lines and indentation */
            const finalCents =
                totalCents   -   2000 ; // trailing comment
        "#;
        let structurally_changed_ident =
            "const promoCode = 'VIP20';\nconst finalCents = totalCents - 2000;";
        let structurally_changed_op =
            "const couponCode = 'VIP20';\nconst finalCents = totalCents + 2000;";

        let h_compact = ast_merkle_hash(&parse_ts_program_tree(compact));
        let h_reformatted = ast_merkle_hash(&parse_ts_program_tree(reformatted_with_comments));
        let h_ident = ast_merkle_hash(&parse_ts_program_tree(structurally_changed_ident));
        let h_op = ast_merkle_hash(&parse_ts_program_tree(structurally_changed_op));

        assert_eq!(
            h_compact.len(),
            32,
            "GumTree Merkle hash must be 16-byte lowercase hex (32 chars)"
        );
        assert!(
            h_compact
                .chars()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()),
            "Merkle hash must be lowercase hex"
        );
        assert_eq!(
            h_compact, h_reformatted,
            "Merkle hash must be invariant under whitespace, newlines, and comment insertion"
        );
        assert_ne!(
            h_compact, h_ident,
            "Merkle hash must change when an identifier label changes"
        );
        assert_ne!(
            h_compact, h_op,
            "Merkle hash must change when a binary operator changes"
        );

        let lines: Vec<usize> = (0..200).collect();
        let minimal = ddmin_shrink(&lines, |subset| {
            subset.contains(&42) && subset.contains(&137)
        });
        assert_eq!(minimal, vec![42, 137]);
    }
}
