use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::Deserialize;
use serde_json::Value;

#[derive(Debug, Deserialize)]
struct GoldenSuite {
    #[allow(dead_code)]
    suite: String,
    cases: Vec<GoldenCase>,
}

#[derive(Debug, Deserialize)]
struct GoldenCase {
    id: String,
    #[allow(dead_code)]
    category: String,
    #[serde(default)]
    files: BTreeMap<String, String>,
    #[serde(default)]
    raw_hex_files: BTreeMap<String, String>,
    #[serde(default)]
    git_config: BTreeMap<String, String>,
    #[serde(default)]
    peers: BTreeMap<String, BTreeMap<String, String>>,
    #[serde(default)]
    sibling_unregistered: BTreeMap<String, BTreeMap<String, String>>,
    #[serde(default)]
    existing_repo_rel: Option<String>,
    #[serde(default)]
    git_edits: BTreeMap<String, Option<String>>,
    #[serde(default)]
    peer_git_edits: BTreeMap<String, BTreeMap<String, Option<String>>>,
    command: String,
    #[serde(default)]
    query: Option<String>,
    #[serde(default)]
    to: Option<String>,
    #[serde(default)]
    target: Option<String>,
    #[serde(default)]
    extra_args: Vec<String>,
    #[serde(default)]
    assert_high_codes: Vec<String>,
    #[serde(default)]
    assert_medium_codes: Vec<String>,
    #[serde(default)]
    assert_absent_codes: Vec<String>,
    #[serde(default)]
    assert_zero_findings: Option<bool>,
    #[serde(default)]
    assert_target_files: Vec<String>,
    #[serde(default)]
    assert_related_files: Vec<String>,
    #[serde(default)]
    assert_brief_hits: Vec<String>,
    #[serde(default)]
    assert_table_writers: Vec<String>,
    #[serde(default)]
    assert_affected_tests: Vec<String>,
    #[serde(default)]
    assert_stdout_contains: Vec<String>,
    #[serde(default)]
    assert_stdout_absent: Vec<String>,
    #[serde(default)]
    assert_strict_exit_code: Option<i32>,
    #[serde(default)]
    assert_zero_pollution: Option<bool>,
}

fn cotouch_bin() -> &'static str {
    env!("CARGO_BIN_EXE_cotouch")
}

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(Path::parent)
        .expect("workspace root")
        .to_path_buf()
}

fn write_bytes(base: &Path, rel: &str, bytes: &[u8]) {
    let full = base.join(rel);
    if let Some(parent) = full.parent() {
        fs::create_dir_all(parent).expect("create parent dirs");
    }
    fs::write(&full, bytes).expect("write fixture file");
}

fn decode_hex(hex: &str) -> Vec<u8> {
    let clean: String = hex.chars().filter(|c| !c.is_whitespace()).collect();
    assert_eq!(clean.len() % 2, 0, "hex string must have even length");
    (0..clean.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&clean[i..i + 2], 16).expect("valid hex byte"))
        .collect()
}

fn copy_dir_recursive(src: &Path, dst: &Path) {
    fs::create_dir_all(dst).expect("create dst dir");
    for entry in fs::read_dir(src).expect("read src dir") {
        let entry = entry.expect("dir entry");
        let name = entry.file_name();
        let name_s = name.to_string_lossy();
        if matches!(name_s.as_ref(), ".git" | "target" | "node_modules") {
            continue;
        }
        let sp = entry.path();
        let dp = dst.join(&name);
        if entry.file_type().expect("file type").is_dir() {
            copy_dir_recursive(&sp, &dp);
        } else {
            fs::copy(&sp, &dp).expect("copy file");
        }
    }
}

fn run_git(repo: &Path, ceiling: &Path, args: &[&str]) {
    let out = Command::new("git")
        .arg("-C")
        .arg(repo)
        .env("GIT_CEILING_DIRECTORIES", ceiling)
        .args(args)
        .output()
        .expect("spawn git");
    assert!(
        out.status.success(),
        "git {:?} failed in {}: stdout={} stderr={}",
        args,
        repo.display(),
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
}

fn init_and_commit_repo(repo: &Path, ceiling: &Path, git_cfg: Option<&BTreeMap<String, String>>) {
    fs::create_dir_all(repo).expect("create repo dir");
    run_git(repo, ceiling, &["init", "-q"]);
    run_git(repo, ceiling, &["config", "user.name", "Golden Runner"]);
    run_git(
        repo,
        ceiling,
        &["config", "user.email", "golden@acme.local"],
    );
    run_git(repo, ceiling, &["config", "commit.gpgsign", "false"]);
    if let Some(cfg) = git_cfg {
        for (k, v) in cfg {
            run_git(repo, ceiling, &["config", k, v]);
        }
    }
    run_git(repo, ceiling, &["add", "-A"]);
    run_git(
        repo,
        ceiling,
        &["commit", "--allow-empty", "-qm", "baseline"],
    );
}

fn apply_edits(base: &Path, edits: &BTreeMap<String, Option<String>>) {
    for (rel, body) in edits {
        let full = base.join(rel);
        match body {
            Some(content) => write_bytes(base, rel, content.as_bytes()),
            None => {
                if full.exists() {
                    fs::remove_file(&full).expect("remove edited file");
                }
            }
        }
    }
}

fn file_matches(actual: &str, expected: &str) -> bool {
    actual == expected
        || actual.ends_with(&format!("/{expected}"))
        || actual.ends_with(&format!(":{expected}"))
}

fn run_golden_case(suite_name: &str, case: &GoldenCase) -> usize {
    let ws = tempfile::tempdir().expect("create tempdir");
    let ceiling = ws.path();
    let ledger_dir = ws.path().join("ledgers");
    let repo = ws.path().join("app");

    if let Some(rel_existing) = &case.existing_repo_rel {
        let src = repo_root().join(rel_existing);
        assert!(
            src.is_dir(),
            "[{}] existing_repo_rel '{}' not found",
            case.id,
            src.display()
        );
        copy_dir_recursive(&src, &repo);
    } else {
        fs::create_dir_all(&repo).expect("create app dir");
    }

    for (rel, content) in &case.files {
        write_bytes(&repo, rel, content.as_bytes());
    }
    for (rel, hex) in &case.raw_hex_files {
        write_bytes(&repo, rel, &decode_hex(hex));
    }
    init_and_commit_repo(&repo, ceiling, Some(&case.git_config));

    let mut peer_args: Vec<(String, PathBuf)> = Vec::new();
    for (alias, pfiles) in &case.peers {
        let pdir = ws.path().join(alias);
        fs::create_dir_all(&pdir).expect("create peer dir");
        for (rel, content) in pfiles {
            write_bytes(&pdir, rel, content.as_bytes());
        }
        init_and_commit_repo(&pdir, ceiling, None);
        peer_args.push((alias.clone(), pdir));
    }

    for (sib_name, sfiles) in &case.sibling_unregistered {
        let sdir = ws.path().join(sib_name);
        fs::create_dir_all(&sdir).expect("create sibling dir");
        for (rel, content) in sfiles {
            write_bytes(&sdir, rel, content.as_bytes());
        }
        init_and_commit_repo(&sdir, ceiling, None);
    }

    apply_edits(&repo, &case.git_edits);
    for (alias, pedits) in &case.peer_git_edits {
        let pdir = ws.path().join(alias);
        apply_edits(&pdir, pedits);
    }

    let mut cmd = Command::new(cotouch_bin());
    cmd.current_dir(&repo)
        .env("COTOUCH_LEDGER_DIR", &ledger_dir)
        .env("GIT_CEILING_DIRECTORIES", ceiling)
        .arg("--root")
        .arg(&repo);
    for (alias, pdir) in &peer_args {
        cmd.arg("--peer").arg(format!("{alias}={}", pdir.display()));
    }

    let mut is_json = false;
    match case.command.as_str() {
        "check" => {
            cmd.arg("check");
            if case.assert_strict_exit_code.is_some() {
                cmd.arg("--strict");
            }
            cmd.arg("--json");
            is_json = true;
        }
        "check_all" => {
            cmd.args(["check", "--all"]);
            if case.assert_strict_exit_code.is_some() {
                cmd.arg("--strict");
            }
            cmd.arg("--json");
            is_json = true;
        }
        "brief" => {
            let q = case.query.as_deref().expect("brief requires query");
            cmd.args(["brief", q]);
            if let Some(to) = &case.to {
                cmd.args(["--to", to]);
            }
            cmd.arg("--json");
            is_json = true;
        }
        "slice" => {
            let t = case.target.as_deref().expect("slice requires target");
            cmd.args(["slice", t, "--json"]);
            is_json = true;
        }
        "status" => {
            cmd.args(["status", "--json"]);
            is_json = true;
        }
        "bare_readonly" => {}
        other => panic!("[{suite_name}::{}] unsupported command '{other}'", case.id),
    }
    for extra in &case.extra_args {
        cmd.arg(extra);
    }

    let out = cmd.output().expect("spawn cotouch");
    let stdout = String::from_utf8_lossy(&out.stdout).into_owned();
    let stderr = String::from_utf8_lossy(&out.stderr).into_owned();
    let exit_code = out.status.code().unwrap_or(-1);
    let mut assertions = 0usize;

    if let Some(exp_code) = case.assert_strict_exit_code {
        assert_eq!(
            exit_code, exp_code,
            "[{suite_name}::{}] strict exit code mismatch (got {exit_code}, want {exp_code})\nstdout={stdout}\nstderr={stderr}",
            case.id
        );
        assertions += 1;
    } else {
        assert!(
            out.status.success(),
            "[{suite_name}::{}] command '{}' failed (exit {exit_code})\nstdout={stdout}\nstderr={stderr}",
            case.id,
            case.command
        );
    }

    if case.assert_zero_pollution == Some(true) {
        for forbidden in [
            ".git/cotouch.sqlite",
            ".git/hooks/pre-commit",
            ".claude",
            ".cursor",
            ".mcp.json",
            "AGENTS.md",
        ] {
            assert!(
                !repo.join(forbidden).exists(),
                "[{suite_name}::{}] bare command polluted '{forbidden}'",
                case.id
            );
            assertions += 1;
        }
        assert!(
            !ledger_dir.exists(),
            "[{suite_name}::{}] bare command created ledger dir",
            case.id
        );
        assertions += 1;
    }

    for needle in &case.assert_stdout_contains {
        assert!(
            stdout.contains(needle),
            "[{suite_name}::{}] stdout missing '{needle}'\nstdout={stdout}",
            case.id
        );
        assertions += 1;
    }
    for forbidden in &case.assert_stdout_absent {
        assert!(
            !stdout.contains(forbidden),
            "[{suite_name}::{}] stdout unexpectedly contained '{forbidden}'\nstdout={stdout}",
            case.id
        );
        assertions += 1;
    }

    if is_json {
        let val: Value = serde_json::from_str(&stdout).unwrap_or_else(|e| {
            panic!(
                "[{suite_name}::{}] invalid JSON output: {e}\nstdout={stdout}\nstderr={stderr}",
                case.id
            )
        });

        if matches!(case.command.as_str(), "check" | "check_all") {
            let findings = val["findings"].as_array().expect("findings array");
            let high_codes: BTreeSet<&str> = findings
                .iter()
                .filter(|f| f["severity"] == "HIGH")
                .filter_map(|f| f["code"].as_str())
                .collect();
            let med_codes: BTreeSet<&str> = findings
                .iter()
                .filter(|f| f["severity"] == "MEDIUM")
                .filter_map(|f| f["code"].as_str())
                .collect();
            let all_codes: BTreeSet<&str> = high_codes.union(&med_codes).copied().collect();

            if case.assert_zero_findings == Some(true) {
                assert!(
                    findings.is_empty(),
                    "[{suite_name}::{}] expected 0 findings, got:\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            for code in &case.assert_high_codes {
                assert!(
                    high_codes.contains(code.as_str()),
                    "[{suite_name}::{}] missing HIGH code '{code}' (got high={high_codes:?}, med={med_codes:?})\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            for code in &case.assert_medium_codes {
                assert!(
                    med_codes.contains(code.as_str()),
                    "[{suite_name}::{}] missing MEDIUM code '{code}' (got high={high_codes:?}, med={med_codes:?})\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            for code in &case.assert_absent_codes {
                assert!(
                    !all_codes.contains(code.as_str()),
                    "[{suite_name}::{}] unexpected code '{code}' present (got high={high_codes:?}, med={med_codes:?})\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            for exp_tf in &case.assert_target_files {
                let matched = findings.iter().any(|f| {
                    f["target_file"]
                        .as_str()
                        .is_some_and(|tf| file_matches(tf, exp_tf))
                });
                assert!(
                    matched,
                    "[{suite_name}::{}] missing target_file '{exp_tf}' in findings:\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            for exp_rf in &case.assert_related_files {
                let matched = findings.iter().any(|f| {
                    f["related_files"].as_array().is_some_and(|arr| {
                        arr.iter()
                            .filter_map(Value::as_str)
                            .any(|rf| file_matches(rf, exp_rf))
                    })
                });
                assert!(
                    matched,
                    "[{suite_name}::{}] missing related_file '{exp_rf}' in findings:\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
        } else if case.command == "brief" {
            let hits = val["coupled_hits"].as_array().expect("coupled_hits array");
            let seeds = val["seeds"].as_array().expect("seeds array");
            let trace = val["path_trace"].as_array().expect("path_trace array");
            for needle in &case.assert_brief_hits {
                let found = hits.iter().any(|h| {
                    h["node_id"].as_str().is_some_and(|s| s.contains(needle))
                        || h["name"].as_str().is_some_and(|s| s.contains(needle))
                        || h["file"]
                            .as_str()
                            .is_some_and(|s| file_matches(s, needle) || s.contains(needle))
                }) || seeds
                    .iter()
                    .filter_map(Value::as_str)
                    .any(|s| s.contains(needle))
                    || trace
                        .iter()
                        .filter_map(Value::as_str)
                        .any(|s| s.contains(needle));
                assert!(
                    found,
                    "[{suite_name}::{}] brief missing hit '{needle}'\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            let writers = val["table_writers"]
                .as_array()
                .expect("table_writers array");
            for spec in &case.assert_table_writers {
                let (want_def, needle) = match spec.strip_prefix("deferred:") {
                    Some(rest) => (true, rest),
                    None => (false, spec.as_str()),
                };
                let found = writers.iter().any(|w| {
                    let def_ok = !want_def || w["is_deferred"].as_bool() == Some(true);
                    def_ok
                        && (w["file"]
                            .as_str()
                            .is_some_and(|s| file_matches(s, needle) || s.contains(needle))
                            || w["writer_node_id"]
                                .as_str()
                                .is_some_and(|s| s.contains(needle))
                            || w["table"].as_str().is_some_and(|s| s == needle))
                });
                assert!(
                    found,
                    "[{suite_name}::{}] brief missing table_writer '{spec}'\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
            let tests = val["affected_tests"]
                .as_array()
                .expect("affected_tests array");
            for needle in &case.assert_affected_tests {
                let found = tests.iter().any(|t| {
                    t["name"].as_str().is_some_and(|s| s.contains(needle))
                        || t["file"]
                            .as_str()
                            .is_some_and(|s| file_matches(s, needle) || s.contains(needle))
                });
                assert!(
                    found,
                    "[{suite_name}::{}] brief missing affected_test '{needle}'\n{stdout}",
                    case.id
                );
                assertions += 1;
            }
        }
    }

    assertions
}

fn run_suite(file_name: &str, min_cases: usize) -> (usize, usize, Vec<String>) {
    let path = repo_root().join("tests/golden").join(file_name);
    let raw = fs::read_to_string(&path)
        .unwrap_or_else(|e| panic!("failed to read golden suite {}: {e}", path.display()));
    let suite: GoldenSuite = serde_json::from_str(&raw)
        .unwrap_or_else(|e| panic!("failed to parse golden suite {file_name}: {e}"));
    assert!(
        suite.cases.len() >= min_cases,
        "suite {file_name} must have >= {min_cases} cases, got {}",
        suite.cases.len()
    );
    let mut seen_ids = BTreeSet::new();
    let mut total_assertions = 0usize;
    let mut failures = Vec::new();
    for case in &suite.cases {
        assert!(
            seen_ids.insert(case.id.clone()),
            "duplicate case id '{}' in {file_name}",
            case.id
        );
        match std::panic::catch_unwind(|| run_golden_case(file_name, case)) {
            Ok(a) => total_assertions += a,
            Err(payload) => {
                let msg = payload
                    .downcast_ref::<String>()
                    .cloned()
                    .or_else(|| payload.downcast_ref::<&str>().map(|s| (*s).to_string()))
                    .unwrap_or_else(|| "panic".to_string());
                failures.push(msg);
            }
        }
    }
    eprintln!(
        "[golden] {file_name}: {} cases, {} assertions ({} failed)",
        suite.cases.len(),
        total_assertions,
        failures.len()
    );
    (suite.cases.len(), total_assertions, failures)
}

#[test]
fn test_m2_golden_parity_all_suites() {
    let suites = [
        ("jvm_spring_mybatis.json", 25usize),
        ("go_python_polyglot.json", 18usize),
        ("gateway_channels_issues_4_to_7.json", 20usize),
        ("hostile_parsers_and_clean_controls.json", 18usize),
    ];
    let mut total_cases = 0usize;
    let mut total_assertions = 0usize;
    let mut all_failures = Vec::new();
    for (name, min_cases) in suites {
        let (c, a, f) = run_suite(name, min_cases);
        total_cases += c;
        total_assertions += a;
        all_failures.extend(f);
    }
    assert!(
        all_failures.is_empty(),
        "{} golden case(s) failed:\n\n{}",
        all_failures.len(),
        all_failures.join("\n\n---\n\n")
    );
    assert!(
        total_cases >= 80,
        "expected >= 80 total golden cases, got {total_cases}"
    );
    assert!(
        total_assertions >= 150,
        "expected >= 150 total behavioral assertions, got {total_assertions}"
    );
    eprintln!("[golden] TOTAL: {total_cases} cases, {total_assertions} assertions PASSED");
}

fn walk_rs_files(dir: &Path, out: &mut Vec<PathBuf>) {
    if !dir.is_dir() {
        return;
    }
    for entry in fs::read_dir(dir).expect("read dir") {
        let entry = entry.expect("dir entry");
        let p = entry.path();
        if entry.file_type().expect("file type").is_dir() {
            walk_rs_files(&p, out);
        } else if p.extension().and_then(|e| e.to_str()) == Some("rs") {
            out.push(p);
        }
    }
}

#[test]
fn test_m2_mechanical_fmt_and_500_loc_guard() {
    let root = repo_root();
    let mut files = Vec::new();
    walk_rs_files(&root.join("crates/cotouch-core/src/extractors"), &mut files);
    let check_rules = root.join("crates/cotouch-core/src/check_rules_m2.rs");
    assert!(check_rules.is_file(), "check_rules_m2.rs must exist");
    files.push(check_rules);
    walk_rs_files(
        &root.join("crates/cotouch-core/src/check_rules_m2"),
        &mut files,
    );
    files.sort();
    assert!(!files.is_empty(), "expected extractor .rs files");

    let mut violations = Vec::new();
    for f in &files {
        let raw = fs::read_to_string(f).expect("read rs file");
        let lines = raw.lines().count();
        if lines >= 500 {
            let rel = f.strip_prefix(&root).unwrap_or(f);
            violations.push(format!("{}: {lines} lines (limit < 500)", rel.display()));
        }
    }
    assert!(
        violations.is_empty(),
        "500-LOC mechanical guard failed:\n{}",
        violations.join("\n")
    );

    let cargo = std::env::var_os("CARGO").unwrap_or_else(|| "cargo".into());
    let fmt_out = Command::new(&cargo)
        .current_dir(&root)
        .args(["fmt", "--all", "--", "--check"])
        .output()
        .expect("spawn cargo fmt");
    assert!(
        fmt_out.status.success(),
        "cargo fmt --all -- --check failed:\nstdout={}\nstderr={}",
        String::from_utf8_lossy(&fmt_out.stdout),
        String::from_utf8_lossy(&fmt_out.stderr)
    );
}
