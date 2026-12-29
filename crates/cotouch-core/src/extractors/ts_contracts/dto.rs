use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use oxc_ast::ast::*;
use oxc_span::Span;

pub(crate) fn stmt_decl<'a>(stmt: &'a Statement<'a>) -> Option<(&'a Declaration<'a>, bool)> {
    match stmt {
        Statement::ExportDeclaration(ed) => Some((&ed.declaration, true)),
        _ => stmt.as_declaration().map(|d| (d, false)),
    }
}
enum RawDtoAst<'a> {
    Iface(&'a TSInterfaceDeclaration<'a>),
    Alias(&'a TSType<'a>),
}
pub(crate) fn collect_program_dtos(
    program: &Program<'_>,
    ext: &dyn Fn(&str) -> Option<BTreeMap<String, String>>,
) -> Vec<(String, Span, BTreeMap<String, String>)> {
    let raw: Vec<_> = program
        .body
        .iter()
        .filter_map(|s| match stmt_decl(s)?.0 {
            Declaration::TSInterfaceDeclaration(d) => {
                Some((d.id.name.to_string(), d.span, RawDtoAst::Iface(d)))
            }
            Declaration::TSTypeAliasDeclaration(d) => Some((
                d.id.name.to_string(),
                d.span,
                RawDtoAst::Alias(&d.type_annotation),
            )),
            _ => None,
        })
        .collect();
    let map: HashMap<&str, &RawDtoAst<'_>> = raw.iter().map(|(n, _, a)| (n.as_str(), a)).collect();
    raw.iter()
        .filter_map(|(n, sp, _)| {
            let f = eval_dto_name(n, &map, ext, &mut HashSet::new());
            (!f.is_empty()).then(|| (n.clone(), *sp, f))
        })
        .collect()
}
fn eval_dto_name<'a>(
    name: &str,
    map: &HashMap<&str, &RawDtoAst<'a>>,
    ext: &dyn Fn(&str) -> Option<BTreeMap<String, String>>,
    vis: &mut HashSet<String>,
) -> BTreeMap<String, String> {
    if !vis.insert(name.to_string()) {
        return BTreeMap::new();
    }
    let res = match map.get(name) {
        Some(RawDtoAst::Iface(iface)) => {
            let mut f = BTreeMap::new();
            for h in &iface.extends {
                if let TSTypeName::IdentifierReference(id) = &h.type_name {
                    f.extend(eval_dto_name(id.name.as_str(), map, ext, vis));
                }
            }
            collect_sig_fields(&iface.body.body, &mut f);
            f
        }
        Some(RawDtoAst::Alias(ty)) => eval_dto_type(ty, map, ext, vis),
        None => ext(name).unwrap_or_default(),
    };
    vis.remove(name);
    res
}
fn eval_dto_type<'a>(
    ty: &TSType<'a>,
    map: &HashMap<&str, &RawDtoAst<'a>>,
    ext: &dyn Fn(&str) -> Option<BTreeMap<String, String>>,
    vis: &mut HashSet<String>,
) -> BTreeMap<String, String> {
    match ty {
        TSType::TSTypeLiteral(lit) => {
            let mut f = BTreeMap::new();
            collect_sig_fields(&lit.members, &mut f);
            f
        }
        TSType::TSParenthesizedType(p) => eval_dto_type(&p.type_annotation, map, ext, vis),
        TSType::TSIntersectionType(inter) => {
            inter.types.iter().fold(BTreeMap::new(), |mut acc, t| {
                acc.extend(eval_dto_type(t, map, ext, vis));
                acc
            })
        }
        TSType::TSTypeReference(tr) => {
            let TSTypeName::IdentifierReference(id) = &tr.type_name else {
                return BTreeMap::new();
            };
            let ps = tr
                .type_arguments
                .as_ref()
                .map_or(&[][..], |a| a.params.as_slice());
            match id.name.as_str() {
                "Partial" | "Required" | "Readonly" => ps
                    .first()
                    .map_or_else(BTreeMap::new, |i| eval_dto_type(i, map, ext, vis)),
                "Omit" if ps.len() >= 2 => {
                    let mut b = eval_dto_type(&ps[0], map, ext, vis);
                    for k in key_lits(&ps[1], map) {
                        b.remove(&k);
                    }
                    b
                }
                "Pick" if ps.len() >= 2 => {
                    let keep = key_lits(&ps[1], map);
                    eval_dto_type(&ps[0], map, ext, vis)
                        .into_iter()
                        .filter(|(k, _)| keep.contains(k))
                        .collect()
                }
                other => eval_dto_name(other, map, ext, vis),
            }
        }
        _ => BTreeMap::new(),
    }
}
fn key_lits<'a>(ty: &TSType<'a>, map: &HashMap<&str, &RawDtoAst<'a>>) -> HashSet<String> {
    let mut ks = HashSet::new();
    match ty {
        TSType::TSLiteralType(l) => {
            if let TSLiteral::StringLiteral(s) = &l.literal {
                if let Some(v) = s.value.as_str() {
                    ks.insert(v.to_string());
                }
            }
        }
        TSType::TSUnionType(u) => u.types.iter().for_each(|t| ks.extend(key_lits(t, map))),
        TSType::TSTypeReference(tr) => {
            if let TSTypeName::IdentifierReference(id) = &tr.type_name {
                if let Some(RawDtoAst::Alias(a)) = map.get(id.name.as_str()) {
                    ks.extend(key_lits(a, map));
                }
            }
        }
        _ => {}
    }
    ks
}
fn collect_sig_fields(sigs: &[TSSignature<'_>], out: &mut BTreeMap<String, String>) {
    for sig in sigs {
        if let TSSignature::TSPropertySignature(ps) = sig {
            if let Some(k) = key_str(&ps.key) {
                let t =
                    ps.type_annotation
                        .as_ref()
                        .map_or("unknown", |ta| match &ta.type_annotation {
                            TSType::TSStringKeyword(_) => "string",
                            TSType::TSNumberKeyword(_) => "number",
                            TSType::TSBooleanKeyword(_) => "boolean",
                            TSType::TSBigIntKeyword(_) => "bigint",
                            TSType::TSTypeReference(tr) => match &tr.type_name {
                                TSTypeName::IdentifierReference(id) => id.name.as_str(),
                                _ => "object",
                            },
                            _ => "unknown",
                        });
                out.insert(k, t.to_string());
            }
        }
    }
}
fn eval_base_url(val: &Expression<'_>, env_vars: &HashMap<String, String>) -> Option<String> {
    match val.get_inner_expression() {
        Expression::StaticMemberExpression(m) => env_vars
            .get(m.property.name.as_str())
            .cloned()
            .filter(|s| !s.is_empty()),
        Expression::LogicalExpression(l) => {
            eval_base_url(&l.left, env_vars).or_else(|| eval_base_url(&l.right, env_vars))
        }
        _ => expr_to_url_string(val).filter(|s| !s.is_empty()),
    }
}
pub(crate) fn match_axios_create(
    call: &CallExpression<'_>,
    env_vars: &HashMap<String, String>,
) -> Option<Option<String>> {
    call.callee
        .is_specific_member_access("axios", "create")
        .then(|| {
            call.arguments
                .first()
                .and_then(Argument::as_expression)
                .and_then(|a| match a.get_inner_expression() {
                    Expression::ObjectExpression(obj) => {
                        obj_prop(obj, "baseURL").and_then(|v| eval_base_url(v, env_vars))
                    }
                    _ => None,
                })
        })
}

pub(crate) fn key_str(key: &PropertyKey<'_>) -> Option<String> {
    key.static_name().and_then(|n| n.as_str().map(String::from))
}
pub(crate) fn template_to_raw_url(tpl: &TemplateLiteral<'_>) -> String {
    tpl.quasis
        .iter()
        .enumerate()
        .fold(String::new(), |mut a, (i, q)| {
            a.push_str(q.value.raw.as_str());
            if i < tpl.expressions.len() {
                a.push_str("${}");
            }
            a
        })
}
pub(crate) fn expr_to_url_string(expr: &Expression<'_>) -> Option<String> {
    match expr.get_inner_expression() {
        Expression::StringLiteral(s) => s.value.as_str().map(String::from),
        Expression::TemplateLiteral(tpl) => Some(template_to_raw_url(tpl)),
        Expression::BinaryExpression(b) if b.operator.as_str() == "+" => Some(format!(
            "{}{}",
            expr_to_url_string(&b.left).unwrap_or_else(|| "{}".into()),
            expr_to_url_string(&b.right).unwrap_or_else(|| "{}".into())
        )),
        _ => None,
    }
}
pub(super) fn extract_object_keys(obj: &ObjectExpression<'_>) -> Vec<String> {
    obj.properties
        .iter()
        .filter_map(|p| p.key().and_then(key_str))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}
pub(super) fn extract_object_keys_info(obj: &ObjectExpression<'_>) -> (Vec<String>, bool) {
    (
        extract_object_keys(obj),
        !obj.properties
            .iter()
            .any(|p| matches!(p, ObjectPropertyKind::SpreadProperty(_))),
    )
}
pub(super) fn extract_json_stringify_obj(call: &CallExpression<'_>) -> Option<(Vec<String>, bool)> {
    call.callee
        .is_specific_member_access("JSON", "stringify")
        .then(|| {
            match call
                .arguments
                .first()?
                .as_expression()?
                .get_inner_expression()
            {
                Expression::ObjectExpression(o) => Some(extract_object_keys_info(o)),
                _ => None,
            }
        })
        .flatten()
}
pub(crate) fn obj_prop<'a>(obj: &'a ObjectExpression<'a>, key: &str) -> Option<&'a Expression<'a>> {
    obj.find_property(key)?.as_property().map(|p| &p.value)
}
pub(super) fn obj_str(obj: &ObjectExpression<'_>, key: &str) -> Option<String> {
    obj_prop(obj, key).and_then(expr_to_url_string)
}
pub(crate) fn extract_perm_codes(expr: &Expression<'_>) -> Vec<String> {
    let mut out = Vec::new();
    match expr.get_inner_expression() {
        Expression::StringLiteral(s) => {
            if let Some(v) = s.value.as_str().filter(|v| !v.trim().is_empty()) {
                out.push(v.trim().to_string());
            }
        }
        Expression::TemplateLiteral(t) if t.expressions.is_empty() => {
            if let Some(v) = t.quasis.first().map(|q| q.value.raw.as_str().trim()) {
                if !v.is_empty() {
                    out.push(v.to_string());
                }
            }
        }
        Expression::ArrayExpression(arr) => {
            for el in &arr.elements {
                if let Some(e) = el.as_expression() {
                    out.extend(extract_perm_codes(e));
                }
            }
        }
        _ => {}
    }
    out
}
