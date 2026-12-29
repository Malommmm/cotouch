use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
    process::Command,
};

use serde_json::Value;

use crate::extractors::{normalize_disk_path, read_lossy, rel_under_root, PRUNE_ALWAYS};

pub fn discover_rust_crate_roots(repo_root: &Path) -> Vec<PathBuf> {
    let norm_root = normalize_disk_path(repo_root);
    if !norm_root.is_dir() {
        return Vec::new();
    }
    let mut out = BTreeSet::new();
    if norm_root.join("Cargo.toml").is_file() {
        resolve_manifest_dir(&norm_root, &norm_root, &mut out);
    } else {
        scan_nested_manifests(&norm_root, &norm_root, &mut out);
    }
    out.into_iter().collect()
}
fn is_under_or_eq_root(p: &Path, norm_root: &Path) -> bool {
    p == norm_root || rel_under_root(p, norm_root).is_some()
}
fn is_allowed_crate(dir: &Path, norm_root: &Path) -> Option<PathBuf> {
    if !is_under_or_eq_root(dir, norm_root) {
        return None;
    }
    let norm = normalize_disk_path(dir);
    (is_under_or_eq_root(&norm, norm_root) && norm.join("Cargo.toml").is_file()).then_some(norm)
}
fn resolve_manifest_dir(manifest_dir: &Path, norm_root: &Path, out: &mut BTreeSet<PathBuf>) {
    if let Some(pkgs) = try_cargo_metadata(manifest_dir, norm_root).filter(|p| !p.is_empty()) {
        out.extend(pkgs);
        return;
    }
    parse_cargo_toml_fallback(manifest_dir, norm_root, out);
}
fn try_cargo_metadata(manifest_dir: &Path, norm_root: &Path) -> Option<Vec<PathBuf>> {
    let out = Command::new("cargo")
        .args([
            "metadata",
            "--offline",
            "--no-deps",
            "--format-version",
            "1",
            "--manifest-path",
        ])
        .arg(manifest_dir.join("Cargo.toml"))
        .current_dir(manifest_dir)
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let val: Value = serde_json::from_slice(&out.stdout).ok()?;
    Some(
        val.get("packages")?
            .as_array()?
            .iter()
            .filter_map(|pkg| {
                Path::new(pkg.get("manifest_path")?.as_str()?)
                    .parent()
                    .and_then(|d| is_allowed_crate(d, norm_root))
            })
            .collect(),
    )
}
fn parse_cargo_toml_fallback(manifest_dir: &Path, norm_root: &Path, out: &mut BTreeSet<PathBuf>) {
    let Some(raw) = read_lossy(&manifest_dir.join("Cargo.toml")) else {
        return;
    };
    let cleaned = strip_toml_comments(&raw);
    let (mut sec, mut has_pkg, mut members, mut excludes, mut i) =
        (String::new(), false, Vec::new(), Vec::new(), 0usize);
    let lines: Vec<&str> = cleaned.lines().collect();
    while i < lines.len() {
        let line = lines[i].trim();
        if line.starts_with('[') && line.ends_with(']') && !line.starts_with("[[") {
            sec = line[1..line.len() - 1].trim().to_string();
            if sec == "package" {
                has_pkg = true;
            }
            i += 1;
            continue;
        }
        if sec == "workspace" {
            if let Some((k, rest)) = line.split_once('=').map(|(k, r)| (k.trim(), r)) {
                if k == "members" || k == "exclude" {
                    let (arr, next_i) = collect_bracket_block(&lines, i, rest);
                    let items = extract_quoted_strings(&arr);
                    if k == "members" {
                        members.extend(items);
                    } else {
                        excludes.extend(items);
                    }
                    i = next_i;
                    continue;
                }
            }
        }
        i += 1;
    }
    if has_pkg {
        if let Some(ok) = is_allowed_crate(manifest_dir, norm_root) {
            out.insert(ok);
        }
    }
    let excluded: BTreeSet<PathBuf> = excludes
        .iter()
        .flat_map(|p| expand_member_glob(manifest_dir, p, norm_root))
        .collect();
    for p in members
        .iter()
        .flat_map(|pat| expand_member_glob(manifest_dir, pat, norm_root))
    {
        if !excluded.contains(&p) {
            out.insert(p);
        }
    }
}
fn strip_toml_comments(raw: &str) -> String {
    raw.lines()
        .map(|line| {
            let (mut dq, mut sq, mut esc, mut buf) = (false, false, false, String::new());
            for ch in line.chars() {
                if esc {
                    buf.push(ch);
                    esc = false;
                } else if dq && ch == '\\' {
                    buf.push(ch);
                    esc = true;
                } else if ch == '"' && !sq {
                    dq = !dq;
                    buf.push(ch);
                } else if ch == '\'' && !dq {
                    sq = !sq;
                    buf.push(ch);
                } else if ch == '#' && !dq && !sq {
                    break;
                } else {
                    buf.push(ch);
                }
            }
            buf
        })
        .collect::<Vec<_>>()
        .join("\n")
}
fn collect_bracket_block(lines: &[&str], start: usize, first_rhs: &str) -> (String, usize) {
    let (mut buf, mut depth, mut i, mut seen) = (String::new(), 0i32, start, false);
    while i < lines.len() {
        for ch in (if i == start { first_rhs } else { lines[i] }).chars() {
            if ch == '[' {
                depth += 1;
                seen = true;
            } else if ch == ']' {
                depth -= 1;
            }
            buf.push(ch);
        }
        i += 1;
        if seen && depth <= 0 {
            break;
        }
    }
    (buf, i)
}
fn extract_quoted_strings(s: &str) -> Vec<String> {
    let (mut out, mut cur, mut quote, mut esc) = (Vec::new(), String::new(), None, false);
    for ch in s.chars() {
        match quote {
            Some(_) if esc => {
                cur.push(ch);
                esc = false;
            }
            Some('"') if ch == '\\' => esc = true,
            Some(q) if ch == q => {
                out.push(std::mem::take(&mut cur));
                quote = None;
            }
            Some(_) => cur.push(ch),
            None if ch == '"' || ch == '\'' => quote = Some(ch),
            None => {}
        }
    }
    out
}
fn expand_member_glob(base: &Path, pattern: &str, norm_root: &Path) -> Vec<PathBuf> {
    let clean = pattern.trim().replace('\\', "/");
    if clean.is_empty()
        || clean.starts_with('/')
        || clean.contains(':')
        || Path::new(&clean).is_absolute()
    {
        return Vec::new();
    }
    let segs: Vec<&str> = clean
        .split('/')
        .filter(|s| !s.is_empty() && *s != ".")
        .collect();
    let mut out = Vec::new();
    walk_glob(base, &segs, norm_root, &mut out);
    out
}
fn walk_glob(cur: &Path, segs: &[&str], norm_root: &Path, out: &mut Vec<PathBuf>) {
    if !is_under_or_eq_root(cur, norm_root) {
        return;
    }
    let Some((&head, tail)) = segs.split_first() else {
        if let Some(ok) = is_allowed_crate(cur, norm_root) {
            out.push(ok);
        }
        return;
    };
    if head == ".." {
        if cur != norm_root {
            if let Some(p) = cur.parent().filter(|p| is_under_or_eq_root(p, norm_root)) {
                walk_glob(p, tail, norm_root, out);
            }
        }
    } else if head.contains('*') {
        let Ok(entries) = fs::read_dir(cur) else {
            return;
        };
        for e in entries.flatten() {
            let (Ok(ft), name) = (e.file_type(), e.file_name()) else {
                continue;
            };
            if name.to_str().is_some_and(|ns| {
                ft.is_dir()
                    && !ft.is_symlink()
                    && !ns.starts_with('.')
                    && !PRUNE_ALWAYS.contains(&ns)
                    && wildcard_match(head, ns)
            }) {
                walk_glob(&e.path(), tail, norm_root, out);
            }
        }
    } else if !head.starts_with('.') && !PRUNE_ALWAYS.contains(&head) {
        let next = cur.join(head);
        if is_under_or_eq_root(&next, norm_root)
            && fs::symlink_metadata(&next)
                .ok()
                .is_some_and(|m| m.file_type().is_dir())
        {
            walk_glob(&next, tail, norm_root, out);
        }
    }
}
fn wildcard_match(pat: &str, text: &str) -> bool {
    if pat == "*" {
        return true;
    }
    match pat.split_once('*') {
        Some((a, b)) if !b.contains('*') => {
            text.starts_with(a) && text.ends_with(b) && text.len() >= a.len() + b.len()
        }
        _ => pat == text,
    }
}
fn scan_nested_manifests(root: &Path, dir: &Path, out: &mut BTreeSet<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for e in entries.flatten() {
        let (Ok(ft), fnm) = (e.file_type(), e.file_name()) else {
            continue;
        };
        let Some(ns) = fnm.to_str() else { continue };
        if !ft.is_dir() || ft.is_symlink() || ns.starts_with('.') || PRUNE_ALWAYS.contains(&ns) {
            continue;
        }
        let p = e.path();
        if p.join("Cargo.toml").is_file() {
            resolve_manifest_dir(&p, root, out);
        } else {
            scan_nested_manifests(root, &p, out);
        }
    }
}
