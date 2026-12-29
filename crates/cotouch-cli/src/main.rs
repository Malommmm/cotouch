use std::collections::HashSet;
use std::fmt::Write as _;
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::process::Command;

use clap::{Args, Parser, Subcommand};
use cotouch_core::extractors::{normalize_disk_path, rel_under_root};
use cotouch_core::schema::ReqStatus;
use cotouch_core::slicer::{slice_region, SliceBundle};
use cotouch_core::timeline::{
    add_requirement_event, bind_requirement_anchor, export_client_timeline_markdown,
    list_requirements, query_git_region_history_on_demand, ReqAddInput, ReqTimelineEntry,
};
use cotouch_core::{
    fingerprint_v1, format_mcp_ledger_footer, index_workspace, index_workspace_readonly,
    is_safe_git_ref, normalize_git_range, refresh_diff_ledger, run_brief, run_check, BriefReport,
    CheckOptions, CheckReport, CotouchError, LedgerSnapshot, Result, Store,
};
use rusqlite::params;
use serde_json::{json, Value};

mod mcp_stdio;
mod setup_hooks;

const GIT_EMPTY_TREE_SHA1: &str = "4b825dc642cb6eb9a060e54bf8d69288fbee4904";
const DEFAULT_FP_EXTS: &[&str] = &[
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".rs", ".xml", ".sql",
    ".yaml", ".yml", ".json", ".md", ".docx", ".proto",
];

#[derive(Debug, Parser)]
#[command(
    name = "cotouch",
    version,
    about = "cotouch v5 native cross-layer contract verifier, giant-page slicer & MCP engine"
)]
struct Cli {
    #[arg(long, global = true, default_value = ".")]
    root: PathBuf,

    #[arg(long = "peer", global = true)]
    peers: Vec<String>,

    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Debug, Subcommand)]
enum Commands {
    /// Explicitly configure IDE MCP, 4-line always_on rule, Claude hooks, and Git pre-commit
    Setup(SetupArgs),
    /// Run a zero-pollution sandbox walkthrough showcasing slicing & contract checking
    Demo,
    /// Return Full-Page Structural Skeleton TOC + 1-2 hop coupled regions & contracts
    Slice(SliceArgs),
    /// Compute cross-layer blast radius, same-table writers, affected tests & path trace
    Brief(BriefArgs),
    /// Read-only view of the current uncommitted diff ledger & contract checklist
    Status(StatusArgs),
    /// Run incremental diff or full-workspace cross-layer contract verification
    Check(CheckArgs),
    /// Manage external requirement evolution timeline, region history & client Markdown export
    Timeline(TimelineArgs),
    /// Generate a 100% offline zero-CDN single-file HTML CPG & checklist dashboard
    Export(ExportArgs),

    #[command(hide = true)]
    Mcp,
    #[command(hide = true)]
    Hook(HookArgs),
    #[command(hide = true)]
    Fingerprint(FingerprintArgs),
    #[command(name = "check-diff", hide = true)]
    CheckDiff(CheckArgs),
    #[command(name = "shape-check", hide = true)]
    ShapeCheck(CheckArgs),
}

#[derive(Debug, Args)]
struct SetupArgs {
    #[arg(long)]
    strict: bool,
    #[arg(long)]
    demo: bool,
    #[arg(long)]
    uninstall: bool,
}

#[derive(Debug, Args)]
struct SliceArgs {
    target: String,
    #[arg(long, default_value_t = 2)]
    max_hops: usize,
    #[arg(long)]
    json: bool,
}

#[derive(Debug, Args)]
struct BriefArgs {
    target_or_query: String,
    #[arg(long)]
    to: Option<String>,
    #[arg(long)]
    json: bool,
}

#[derive(Debug, Args)]
struct StatusArgs {
    #[arg(long)]
    json: bool,
}

#[derive(Debug, Clone, Args)]
struct CheckArgs {
    #[arg(long)]
    all: bool,
    #[arg(long)]
    base: Option<String>,
    #[arg(long)]
    strict: bool,
    #[arg(long)]
    deep_typecheck: bool,
    #[arg(long)]
    since_watermark: bool,
    #[arg(long)]
    mesh_registry: Option<PathBuf>,
    #[arg(long)]
    json: bool,
}

#[derive(Debug, Args)]
struct TimelineArgs {
    #[arg(long)]
    export: Option<PathBuf>,
    #[arg(long)]
    file: Option<String>,
    #[arg(long)]
    json: bool,
    #[command(subcommand)]
    action: Option<TimelineAction>,
}

#[derive(Debug, Subcommand)]
enum TimelineAction {
    Add {
        #[arg(long = "id", visible_alias = "req-id")]
        id: Option<String>,
        pos_id: Option<String>,
        #[arg(long)]
        title: String,
        #[arg(long = "summary", visible_alias = "rule-summary")]
        summary: String,
        #[arg(long, default_value = "ACTIVE")]
        status: String,
        #[arg(long)]
        supersedes: Option<i64>,
        #[arg(long = "reason", visible_alias = "change-reason", default_value = "")]
        reason: String,
        #[arg(long = "anchor")]
        anchors: Vec<String>,
    },
    Bind {
        #[arg(long = "id", visible_alias = "req-id")]
        id: Option<String>,
        pos_id: Option<String>,
        #[arg(long)]
        version: Option<i64>,
        #[arg(long)]
        anchor: Option<String>,
        #[arg(long)]
        file: Option<String>,
        #[arg(long, default_value = "*")]
        target: String,
    },
    List {
        #[arg(long)]
        file: Option<String>,
        #[arg(long)]
        json: bool,
    },
    History {
        target: String,
        #[arg(short = 'n', long = "max-count", default_value_t = 10)]
        max_count: usize,
    },
}

#[derive(Debug, Args)]
struct ExportArgs {
    #[arg(long)]
    checklist: bool,
    #[arg(long)]
    focus: Option<String>,
    #[arg(long)]
    out: PathBuf,
}

#[derive(Debug, Args)]
struct HookArgs {
    stage: String,
}

#[derive(Debug, Args)]
struct FingerprintArgs {
    #[arg(long, default_value = "")]
    walk_base: String,
    #[arg(long = "ext")]
    exts: Vec<String>,
}

fn main() {
    let cli = Cli::parse();
    match execute_cli(cli) {
        Ok(code) => {
            if code != 0 {
                std::process::exit(code);
            }
        }
        Err(err) => {
            eprintln!("cotouch error: {err}");
            std::process::exit(1);
        }
    }
}

fn execute_cli(cli: Cli) -> Result<i32> {
    let root = cli.root.clone();
    match cli.command {
        None => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            run_bare_readonly(&root, &peers)?;
            Ok(0)
        }
        Some(Commands::Demo) => {
            println!("{}", setup_hooks::run_setup_demo()?);
            Ok(0)
        }
        Some(Commands::Setup(args)) => {
            if args.demo {
                println!("{}", setup_hooks::run_setup_demo()?);
                Ok(0)
            } else if args.uninstall {
                println!("{}", setup_hooks::run_setup_uninstall(&root)?);
                Ok(0)
            } else {
                let peers = resolve_peers(&root, &cli.peers, None)?;
                let (msg, exit_code) = setup_hooks::run_setup_install(&root, &peers, args.strict)?;
                println!("{msg}");
                Ok(exit_code)
            }
        }
        Some(Commands::Slice(args)) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            let store = index_workspace(&root, &peers)?;
            let (file, sel) = parse_file_and_selector(&args.target);
            let bundle = slice_region(&root, &store, file, sel, args.max_hops)?;
            if args.json {
                println!("{}", serde_json::to_string_pretty(&bundle)?);
            } else {
                println!("{}", format_slice_bundle(&bundle));
            }
            Ok(0)
        }
        Some(Commands::Brief(args)) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            let store = index_workspace(&root, &peers)?;
            let report = run_brief(&store, &args.target_or_query, args.to.as_deref())?;
            if args.json {
                println!("{}", serde_json::to_string_pretty(&report)?);
            } else {
                println!("{}", format_brief_report(&report));
            }
            Ok(0)
        }
        Some(Commands::Status(args)) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            let mut store = index_workspace(&root, &peers)?;
            let snap = refresh_diff_ledger(&root, &mut store, "cli:status")?;
            if args.json {
                println!("{}", serde_json::to_string_pretty(&snap)?);
            } else {
                println!("{}", format_mcp_ledger_footer(&snap));
            }
            Ok(0)
        }
        Some(Commands::Check(args)) | Some(Commands::CheckDiff(args)) => {
            run_check_cmd(&root, &cli.peers, args)
        }
        Some(Commands::ShapeCheck(mut args)) => {
            args.all = true;
            run_check_cmd(&root, &cli.peers, args)
        }
        Some(Commands::Timeline(args)) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            run_timeline_cmd(&root, &peers, args)?;
            Ok(0)
        }
        Some(Commands::Export(args)) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            run_export_cmd(&root, &peers, args)?;
            Ok(0)
        }
        Some(Commands::Mcp) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            mcp_stdio::run_mcp_stdio(&root, &peers)?;
            Ok(0)
        }
        Some(Commands::Hook(args)) => {
            let peers = resolve_peers(&root, &cli.peers, None)?;
            run_hook_cmd(&root, &peers, &args.stage)
        }
        Some(Commands::Fingerprint(args)) => {
            let mut exts: Vec<String> = args
                .exts
                .iter()
                .flat_map(|s| s.split(','))
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(String::from)
                .collect();
            if exts.is_empty() {
                exts = DEFAULT_FP_EXTS.iter().map(|s| (*s).to_string()).collect();
            }
            let (rels, fp) = fingerprint_v1(&root, &args.walk_base, &exts)?;
            let out = json!({
                "expectedRels": rels,
                "files": rels,
                "fingerprint": fp,
            });
            println!("{}", serde_json::to_string_pretty(&out)?);
            Ok(0)
        }
    }
}

fn run_bare_readonly(root: &Path, peers: &[(String, PathBuf)]) -> Result<()> {
    let mut store = index_workspace_readonly(root, peers)?;
    let norm_root = normalize_disk_path(root);
    let dirty = is_git_worktree_dirty(&norm_root)
        || peers
            .iter()
            .any(|(_, p)| is_git_worktree_dirty(&normalize_disk_path(p)));

    if dirty {
        let snap = refresh_diff_ledger(root, &mut store, "cli:bare")?;
        let report = run_check(
            root,
            &store,
            &CheckOptions {
                all: false,
                git_range: None,
            },
        )?;
        println!("{}", format_mcp_ledger_footer(&snap));
        if !report.findings.is_empty() {
            println!("{}", format_check_report(&report, "uncommitted worktree"));
        }
        return Ok(());
    }

    let (head_label, git_range) = if git_isolated(&norm_root, &["rev-parse", "--verify", "HEAD"])
        .is_some()
    {
        let label = git_isolated(&norm_root, &["log", "-1", "--pretty=format:%h %s", "HEAD"])
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "HEAD".to_string());
        let range = if git_isolated(&norm_root, &["rev-parse", "--verify", "HEAD~1"]).is_some() {
            "HEAD~1..HEAD".to_string()
        } else {
            format!("{GIT_EMPTY_TREE_SHA1}..HEAD")
        };
        (label, Some(range))
    } else {
        ("clean workspace".to_string(), None)
    };

    let report = run_check(
        root,
        &store,
        &CheckOptions {
            all: false,
            git_range,
        },
    )?;
    println!(
        "{}",
        format_check_report(&report, &format!("HEAD ({head_label})"))
    );
    println!(
        "Hint: run `cotouch check --all` for a full-workspace audit, or `cotouch setup` to configure IDE MCP & Git hooks."
    );
    Ok(())
}

fn run_check_cmd(root: &Path, raw_peers: &[String], args: CheckArgs) -> Result<i32> {
    let pre_mined_sha = if args.since_watermark && !args.all {
        read_existing_last_mined_sha(root)
    } else {
        None
    };

    let peers = resolve_peers(root, raw_peers, args.mesh_registry.as_deref())?;
    let store = index_workspace(root, &peers)?;

    let (all_mode, git_range, scope_label) = if args.all {
        (true, None, "workspace --all".to_string())
    } else if let Some(raw_base) = args.base.as_deref() {
        let range = normalize_git_range(raw_base)?;
        let lbl = format!("base ({range})");
        (false, Some(range), lbl)
    } else if args.since_watermark {
        let range = resolve_watermark_git_range(root, &store, pre_mined_sha.as_deref());
        let lbl = format!(
            "since-watermark ({})",
            range.as_deref().unwrap_or("uncommitted")
        );
        (false, range, lbl)
    } else {
        (false, None, "uncommitted diff".to_string())
    };

    let report = run_check(
        root,
        &store,
        &CheckOptions {
            all: all_mode,
            git_range,
        },
    )?;

    let deep_notes = if args.deep_typecheck {
        run_offline_deep_typecheck(root)
    } else {
        Vec::new()
    };

    if args.json {
        let mut val = serde_json::to_value(&report)?;
        if args.deep_typecheck {
            if let Some(obj) = val.as_object_mut() {
                obj.insert("deep_typecheck".to_string(), json!(deep_notes));
            }
        }
        println!("{}", serde_json::to_string_pretty(&val)?);
    } else {
        println!("{}", format_check_report(&report, &scope_label));
        for note in &deep_notes {
            println!("{note}");
        }
    }
    Ok(if args.strict && report.high_count > 0 {
        1
    } else {
        0
    })
}

fn read_existing_last_mined_sha(root: &Path) -> Option<String> {
    let git_dir = setup_hooks::resolve_git_dir(root)?;
    let db_path = git_dir.join("cotouch.sqlite");
    if !db_path.is_file() {
        return None;
    }
    let conn = rusqlite::Connection::open(db_path).ok()?;
    conn.query_row(
        "SELECT value FROM meta WHERE key = 'last_mined_sha'",
        [],
        |r| r.get::<_, String>(0),
    )
    .ok()
    .map(|s| s.trim().to_string())
    .filter(|s| is_safe_git_ref(s))
}

fn is_reachable_commit(norm_root: &Path, sha: &str) -> bool {
    is_safe_git_ref(sha)
        && git_isolated(
            norm_root,
            &[
                "rev-parse",
                "--verify",
                "--quiet",
                &format!("{sha}^{{commit}}"),
            ],
        )
        .is_some()
}

fn resolve_watermark_git_range(
    root: &Path,
    store: &Store,
    pre_mined_sha: Option<&str>,
) -> Option<String> {
    let norm_root = normalize_disk_path(root);
    let head_sha = git_isolated(&norm_root, &["rev-parse", "HEAD"])
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());

    // 1. `docs/cotouch/_meta/graph-state.json` -> `repos.primary.baseCommitSha`
    let state_path = norm_root.join("docs/cotouch/_meta/graph-state.json");
    if state_path.is_file() {
        if let Ok(raw) = fs::read_to_string(&state_path) {
            if let Ok(doc) = serde_json::from_str::<Value>(&raw) {
                let sha_opt = doc
                    .get("repos")
                    .and_then(|r| r.get("primary").or_else(|| r.get("backend")))
                    .and_then(|p| p.get("baseCommitSha"))
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| is_reachable_commit(&norm_root, s));
                if let Some(base) = sha_opt {
                    return Some(format!("{base}..HEAD"));
                }
            }
        }
    }

    // 2. Previous `meta('last_mined_sha')` if distinct from current HEAD and reachable
    if let Some(prev) = pre_mined_sha.filter(|s| is_reachable_commit(&norm_root, s)) {
        if head_sha.as_deref() != Some(prev) {
            return Some(format!("{prev}..HEAD"));
        }
    }
    if let Ok(cur_meta) = store.conn().query_row(
        "SELECT value FROM meta WHERE key = 'last_mined_sha'",
        [],
        |r| r.get::<_, String>(0),
    ) {
        let trimmed = cur_meta.trim();
        if is_reachable_commit(&norm_root, trimmed) && head_sha.as_deref() != Some(trimmed) {
            return Some(format!("{trimmed}..HEAD"));
        }
    }

    // 3. Fallback to `HEAD~1..HEAD` (or git empty tree on single-commit / shallow root repo)
    head_sha.as_ref()?;
    if git_isolated(
        &norm_root,
        &["rev-parse", "--verify", "--quiet", "HEAD~1^{commit}"],
    )
    .is_some()
    {
        Some("HEAD~1..HEAD".to_string())
    } else {
        Some(format!("{GIT_EMPTY_TREE_SHA1}..HEAD"))
    }
}

fn run_offline_deep_typecheck(root: &Path) -> Vec<String> {
    let norm_root = normalize_disk_path(root);
    let mut notes = Vec::new();

    if norm_root.join("Cargo.toml").is_file() {
        let mut cmd = Command::new("cargo");
        cmd.args(["check", "--offline"]).current_dir(&norm_root);
        if std::env::var_os("CARGO_TARGET_DIR").is_none() {
            cmd.env(
                "CARGO_TARGET_DIR",
                std::env::temp_dir().join("cotouch-deep-typecheck-target"),
            );
        }
        match cmd.output() {
            Ok(out) if out.status.success() => {
                notes.push("[deep-typecheck] cargo check --offline: PASS".to_string());
            }
            Ok(out) => {
                let err_txt = String::from_utf8_lossy(&out.stderr);
                let first = err_txt
                    .lines()
                    .map(str::trim)
                    .find(|l| l.starts_with("error") || !l.is_empty())
                    .unwrap_or("non-zero exit");
                notes.push(format!(
                    "[deep-typecheck] cargo check --offline: FAIL ({first})"
                ));
            }
            Err(e) => {
                notes.push(format!(
                    "[deep-typecheck] cargo check --offline: SKIPPED ({e})"
                ));
            }
        }
    }

    if norm_root.join("tsconfig.json").is_file() {
        let tsc_candidates = if cfg!(windows) {
            ["node_modules/.bin/tsc.cmd", "node_modules/.bin/tsc"]
        } else {
            ["node_modules/.bin/tsc", "node_modules/.bin/tsc.cmd"]
        };
        if let Some(local_tsc) = tsc_candidates
            .iter()
            .map(|rel| norm_root.join(rel))
            .find(|p| p.is_file())
        {
            match Command::new(&local_tsc)
                .arg("--noEmit")
                .current_dir(&norm_root)
                .output()
            {
                Ok(out) if out.status.success() => {
                    notes.push("[deep-typecheck] local tsc --noEmit: PASS".to_string());
                }
                Ok(out) => {
                    let stdout_txt = String::from_utf8_lossy(&out.stdout);
                    let stderr_txt = String::from_utf8_lossy(&out.stderr);
                    let first = stdout_txt
                        .lines()
                        .chain(stderr_txt.lines())
                        .map(str::trim)
                        .find(|l| !l.is_empty())
                        .unwrap_or("non-zero exit");
                    notes.push(format!(
                        "[deep-typecheck] local tsc --noEmit: FAIL ({first})"
                    ));
                }
                Err(e) => {
                    notes.push(format!(
                        "[deep-typecheck] local tsc --noEmit: SKIPPED ({e})"
                    ));
                }
            }
        } else {
            notes.push(
                "[deep-typecheck] local tsc --noEmit: SKIPPED (no local node_modules/.bin/tsc)"
                    .to_string(),
            );
        }
    }

    if notes.is_empty() {
        notes.push(
            "[deep-typecheck] SKIPPED (no local Cargo.toml or tsconfig.json under root)"
                .to_string(),
        );
    }
    notes
}

fn run_hook_cmd(root: &Path, peers: &[(String, PathBuf)], stage: &str) -> Result<i32> {
    match stage.trim().to_ascii_lowercase().as_str() {
        "session-start" | "compact" | "pre-edit" | "post-edit" => {
            let mut store = index_workspace(root, peers)?;
            let snap = refresh_diff_ledger(root, &mut store, "hook:session")?;
            println!("{}", format_mcp_ledger_footer(&snap));
            Ok(0)
        }
        "stop" => {
            let mut store = index_workspace(root, peers)?;
            let snap = refresh_diff_ledger(root, &mut store, "hook:stop")?;
            let footer = format_mcp_ledger_footer(&snap);
            if !snap.high_breaks.is_empty() && !snap.stop_circuit_tripped {
                eprintln!("{footer}");
                Ok(2)
            } else {
                println!("{footer}");
                Ok(0)
            }
        }
        "pre-commit" => {
            let store = index_workspace(root, peers)?;
            let report = run_check(
                root,
                &store,
                &CheckOptions {
                    all: false,
                    git_range: None,
                },
            )?;
            if report.high_count > 0 {
                eprintln!("{}", format_check_report(&report, "pre-commit --strict"));
                Ok(1)
            } else {
                Ok(0)
            }
        }
        other => Err(CotouchError::Message(format!(
            "unknown hook stage '{other}'"
        ))),
    }
}

fn run_timeline_cmd(root: &Path, peers: &[(String, PathBuf)], args: TimelineArgs) -> Result<()> {
    let mut store = index_workspace(root, peers)?;
    if let Some(export_path) = &args.export {
        let md = export_client_timeline_markdown(&store, args.file.as_deref())?;
        if let Some(parent) = export_path.parent().filter(|p| !p.as_os_str().is_empty()) {
            fs::create_dir_all(parent)?;
        }
        fs::write(export_path, &md)?;
        println!("Exported requirement timeline to {}", export_path.display());
        return Ok(());
    }

    match args.action {
        None => {
            let entries = list_requirements(&store, args.file.as_deref())?;
            if args.json {
                println!("{}", serde_json::to_string_pretty(&entries)?);
            } else {
                println!("{}", format_timeline_entries(&entries));
            }
        }
        Some(TimelineAction::List { file, json }) => {
            let flt = file.as_deref().or(args.file.as_deref());
            let entries = list_requirements(&store, flt)?;
            if json || args.json {
                println!("{}", serde_json::to_string_pretty(&entries)?);
            } else {
                println!("{}", format_timeline_entries(&entries));
            }
        }
        Some(TimelineAction::Add {
            id,
            pos_id,
            title,
            summary,
            status,
            supersedes,
            reason,
            anchors,
        }) => {
            let req_id = id
                .or(pos_id)
                .ok_or_else(|| CotouchError::Message("missing --id <REQ_ID>".into()))?;
            let parsed_status = parse_req_status(&status)?;
            let anchor_targets: Vec<(String, String)> = anchors
                .iter()
                .map(|a| {
                    let (f, sel) = parse_file_and_selector(a);
                    (f.to_string(), sel.unwrap_or("*").to_string())
                })
                .collect();
            let ver = add_requirement_event(
                root,
                &mut store,
                &ReqAddInput {
                    req_id: req_id.clone(),
                    status: parsed_status,
                    supersedes_version: supersedes,
                    title,
                    rule_summary: summary,
                    change_reason: reason,
                    anchor_targets,
                },
            )?;
            println!("Recorded {req_id}@v{ver} ({parsed_status})");
        }
        Some(TimelineAction::Bind {
            id,
            pos_id,
            version,
            anchor,
            file,
            target,
        }) => {
            let req_id = id
                .or(pos_id)
                .ok_or_else(|| CotouchError::Message("missing --id <REQ_ID>".into()))?;
            let (bind_file, bind_target) = if let Some(anc) = anchor {
                let (f, sel) = parse_file_and_selector(&anc);
                (f.to_string(), sel.unwrap_or("*").to_string())
            } else {
                let f = file.ok_or_else(|| {
                    CotouchError::Message("missing --anchor <file[:target]> or --file".into())
                })?;
                (f, target)
            };
            let anc_id = bind_requirement_anchor(
                root,
                &mut store,
                &req_id,
                version,
                &bind_file,
                &bind_target,
            )?;
            println!("Bound {anc_id} ({req_id} -> {bind_file}::{bind_target})");
        }
        Some(TimelineAction::History { target, max_count }) => {
            let (hist_root, clean_file, sl, el) = resolve_history_span(root, &store, &target)?;
            let commits =
                query_git_region_history_on_demand(&hist_root, &clean_file, sl, el, max_count)?;
            if commits.is_empty() {
                println!("No commits found for {clean_file}[L{sl}-L{el}]");
            } else {
                for line in commits {
                    println!("{line}");
                }
            }
        }
    }
    Ok(())
}

fn run_export_cmd(root: &Path, peers: &[(String, PathBuf)], args: ExportArgs) -> Result<()> {
    let mut store = index_workspace(root, peers)?;
    let snap = if args.checklist {
        Some(refresh_diff_ledger(root, &mut store, "cli:export")?)
    } else {
        None
    };

    let focus_ids: Option<HashSet<String>> = match args
        .focus
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        Some(q) => {
            let brief = run_brief(&store, q, None)?;
            let mut ids: HashSet<String> = brief.seeds.into_iter().collect();
            ids.extend(brief.coupled_hits.into_iter().map(|h| h.node_id));
            Some(ids)
        }
        None => None,
    };

    let mut nstmt = store.conn().prepare(
        "SELECT node_id, file, kind, role, name, start_line, end_line, confidence FROM nodes ORDER BY file ASC, start_line ASC, node_id ASC",
    )?;
    let all_nodes: Vec<(String, String, String, String, String, i64, i64, String)> = nstmt
        .query_map([], |r| {
            Ok((
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
                r.get(6)?,
                r.get(7)?,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?;

    let nodes: Vec<_> = all_nodes
        .into_iter()
        .filter(|n| focus_ids.as_ref().is_none_or(|set| set.contains(&n.0)))
        .collect();
    let kept_set: HashSet<&str> = nodes.iter().map(|n| n.0.as_str()).collect();

    let mut estmt = store.conn().prepare(
        "SELECT src_id, dst_id, relation, confidence, evidence FROM edges ORDER BY relation ASC, src_id ASC",
    )?;
    let edges: Vec<(String, String, String, String, String)> = estmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, String>(4)?,
            ))
        })?
        .collect::<std::result::Result<Vec<_>, _>>()?
        .into_iter()
        .filter(|(s, d, _, _, _)| {
            focus_ids.is_none() || kept_set.contains(s.as_str()) || kept_set.contains(d.as_str())
        })
        .collect();

    let html = render_offline_dashboard_html(&nodes, &edges, args.focus.as_deref(), snap.as_ref());
    if let Some(parent) = args.out.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent)?;
    }
    fs::write(&args.out, html)?;
    println!("Exported offline HTML dashboard to {}", args.out.display());
    Ok(())
}

fn render_offline_dashboard_html(
    nodes: &[(String, String, String, String, String, i64, i64, String)],
    edges: &[(String, String, String, String, String)],
    focus: Option<&str>,
    checklist: Option<&LedgerSnapshot>,
) -> String {
    let mut out = String::with_capacity(16_384);
    out.push_str(concat!(
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n",
        "<title>cotouch v5 Offline Contract & Ledger Dashboard</title>\n<style>\n",
        ":root{color-scheme:dark;--bg:#0f172a;--card:#1e293b;--line:#334155;--fg:#f8fafc;--muted:#94a3b8;--hi:#ef4444;--med:#f59e0b;--ok:#22c55e;}\n",
        "body{margin:0;padding:24px;font:14px/1.5 system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--fg);}\n",
        "h1,h2{margin:0 0 12px;} .bar{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:20px;}\n",
        ".stat{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 16px;min-width:140px;}\n",
        ".panel{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:16px;margin-bottom:20px;overflow-x:auto;}\n",
        "input[type=search]{width:100%;max-width:420px;padding:8px 12px;border-radius:6px;border:1px solid var(--line);background:#0b1120;color:var(--fg);margin-bottom:14px;}\n",
        "table{width:100%;border-collapse:collapse;font-size:13px;} th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);}\n",
        ".badge-HIGH{color:var(--hi);font-weight:700;} .badge-MEDIUM{color:var(--med);font-weight:600;} .badge-OK{color:var(--ok);}\n",
        "</style>\n</head>\n<body>\n<h1>cotouch v5 Cross-Layer Graph</h1>\n",
    ));
    let _ = writeln!(
        out,
        "<div class=\"bar\"><div class=\"stat\">Nodes: <strong>{}</strong></div><div class=\"stat\">Edges: <strong>{}</strong></div><div class=\"stat\">Focus: <strong>{}</strong></div></div>",
        nodes.len(),
        edges.len(),
        esc_html(focus.unwrap_or("all"))
    );

    if let Some(snap) = checklist {
        let _ = writeln!(
            out,
            "<div class=\"panel\"><h2>Live Diff Checklist (touched: {}, HIGH: {}, MEDIUM: {})</h2><table><thead><tr><th>Severity</th><th>Status</th><th>Target</th><th>Detail</th></tr></thead><tbody>",
            snap.touched_files.len(),
            snap.high_breaks.len(),
            snap.medium_reminders.len()
        );
        if snap.items.is_empty() {
            out.push_str(
                "<tr><td colspan=\"4\" class=\"badge-OK\">Clean worktree (0 uncommitted breaks)</td></tr>",
            );
        } else {
            for item in &snap.items {
                let _ = writeln!(
                    out,
                    "<tr><td class=\"badge-{}\">{}</td><td>{}</td><td>{} {}</td><td>{}</td></tr>",
                    item.severity,
                    item.severity,
                    item.status,
                    esc_html(&item.target_file),
                    esc_html(&item.display_span),
                    esc_html(&item.context_note)
                );
            }
        }
        out.push_str("</tbody></table></div>\n");
    }

    out.push_str("<input type=\"search\" id=\"flt\" placeholder=\"Filter nodes or edges offline...\" oninput=\"const q=this.value.toLowerCase();document.querySelectorAll('tbody.f tr').forEach(r=>{r.style.display=r.textContent.toLowerCase().includes(q)?'':'none';})\">\n");
    out.push_str("<div class=\"panel\"><h2>CPG Nodes</h2><table><thead><tr><th>Node ID</th><th>Kind / Role</th><th>Name</th><th>Location</th><th>Confidence</th></tr></thead><tbody class=\"f\">");
    for (nid, file, kind, role, name, sl, el, conf) in nodes {
        let _ = writeln!(
            out,
            "<tr><td>{}</td><td>{} / {}</td><td>{}</td><td>{}:L{}-L{}</td><td>{}</td></tr>",
            esc_html(nid),
            esc_html(kind),
            esc_html(role),
            esc_html(name),
            esc_html(file),
            sl,
            el,
            esc_html(conf)
        );
    }
    out.push_str("</tbody></table></div>\n<div class=\"panel\"><h2>Cross-Layer Edges</h2><table><thead><tr><th>Source</th><th>Relation</th><th>Destination</th><th>Confidence</th><th>Evidence</th></tr></thead><tbody class=\"f\">");
    for (src, dst, rel, conf, ev) in edges {
        let _ = writeln!(
            out,
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>",
            esc_html(src),
            esc_html(rel),
            esc_html(dst),
            esc_html(conf),
            esc_html(ev)
        );
    }
    out.push_str("</tbody></table></div>\n</body>\n</html>\n");
    out
}

fn esc_html(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#39;"),
            _ => out.push(ch),
        }
    }
    out
}

pub(crate) fn parse_file_and_selector(raw: &str) -> (&str, Option<&str>) {
    let trimmed = raw.trim();
    if let Some((file, sel)) = trimmed.split_once("::") {
        let sel = sel.trim();
        return (file.trim(), (!sel.is_empty()).then_some(sel));
    }
    let Some(idx) = trimmed.rfind(':') else {
        return (trimmed, None);
    };
    let (before, after_colon) = trimmed.split_at(idx);
    let after = after_colon[1..].trim();
    if idx == 1 && before.as_bytes()[0].is_ascii_alphabetic() {
        return (trimmed, None);
    }
    if !before.contains(['/', '\\', '.']) && after.contains(['/', '\\', '.']) {
        return (trimmed, None);
    }
    if after.is_empty() || after.contains(['/', '\\']) {
        return (trimmed, None);
    }
    (before.trim(), Some(after))
}

pub(crate) fn resolve_peers(
    root: &Path,
    raw_peers: &[String],
    mesh_registry: Option<&Path>,
) -> Result<Vec<(String, PathBuf)>> {
    let norm_root = normalize_disk_path(root);
    let mut out = Vec::new();
    let mut used_aliases = HashSet::new();

    let mut push_peer = |explicit_alias: Option<&str>, raw_path: &Path| {
        let resolved = if raw_path.is_absolute() {
            normalize_disk_path(raw_path)
        } else {
            let under_root = root.join(raw_path);
            if under_root.exists() || !raw_path.is_dir() {
                normalize_disk_path(&under_root)
            } else {
                normalize_disk_path(raw_path)
            }
        };
        if resolved == norm_root {
            return;
        }
        let base_alias = explicit_alias
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(sanitize_alias)
            .unwrap_or_else(|| {
                resolved
                    .file_name()
                    .and_then(|n| n.to_str())
                    .map(sanitize_alias)
                    .unwrap_or_else(|| "peer".to_string())
            });
        let mut alias = base_alias.clone();
        let mut idx = 2usize;
        while !used_aliases.insert(alias.clone()) {
            alias = format!("{base_alias}_{idx}");
            idx += 1;
        }
        out.push((alias, resolved));
    };

    for spec in raw_peers {
        let t = spec.trim();
        if t.is_empty() {
            continue;
        }
        if let Some((lhs, rhs)) = t.split_once('=') {
            if !lhs.trim().is_empty() && !lhs.contains(['/', '\\', ':']) && !rhs.trim().is_empty() {
                push_peer(Some(lhs), Path::new(rhs.trim()));
                continue;
            }
        }
        push_peer(None, Path::new(t));
    }

    if let Some(reg_path) = mesh_registry {
        let resolved_reg = if reg_path.is_absolute() {
            reg_path.to_path_buf()
        } else {
            let under_root = root.join(reg_path);
            if under_root.is_file() || !reg_path.is_file() {
                under_root
            } else {
                reg_path.to_path_buf()
            }
        };
        let raw = fs::read_to_string(&resolved_reg)?;
        let doc: Value = serde_json::from_str(&raw)
            .or_else(|_| serde_yaml::from_str(&raw))
            .map_err(|e| {
                CotouchError::Message(format!(
                    "invalid mesh registry {}: {e}",
                    resolved_reg.display()
                ))
            })?;
        let base = resolved_reg
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(root);
        let target = doc
            .get("peers")
            .or_else(|| doc.get("repos"))
            .or_else(|| doc.get("services"))
            .unwrap_or(&doc);
        match target {
            Value::Object(map) => {
                for (k, v) in map {
                    if let Some(p) = v.as_str().or_else(|| v.get("path").and_then(Value::as_str)) {
                        let cand = Path::new(p);
                        let joined = if cand.is_absolute() {
                            cand.to_path_buf()
                        } else {
                            base.join(cand)
                        };
                        push_peer(Some(k), &joined);
                    }
                }
            }
            Value::Array(arr) => {
                for item in arr {
                    if let Some(p) = item.as_str() {
                        let cand = Path::new(p);
                        let joined = if cand.is_absolute() {
                            cand.to_path_buf()
                        } else {
                            base.join(cand)
                        };
                        push_peer(None, &joined);
                    } else if let Some(p) = item.get("path").and_then(Value::as_str) {
                        let alias = item
                            .get("alias")
                            .or_else(|| item.get("name"))
                            .and_then(Value::as_str);
                        let cand = Path::new(p);
                        let joined = if cand.is_absolute() {
                            cand.to_path_buf()
                        } else {
                            base.join(cand)
                        };
                        push_peer(alias, &joined);
                    }
                }
            }
            _ => {}
        }
    }
    Ok(out)
}

fn sanitize_alias(s: &str) -> String {
    let cleaned: String = s
        .trim()
        .chars()
        .map(|c| {
            if matches!(c, '/' | '\\' | ':') {
                '_'
            } else {
                c
            }
        })
        .collect();
    if cleaned.is_empty() {
        "peer".into()
    } else {
        cleaned
    }
}

pub(crate) fn parse_req_status(raw: &str) -> Result<ReqStatus> {
    raw.trim()
        .to_ascii_uppercase()
        .parse::<ReqStatus>()
        .map_err(CotouchError::Message)
}

pub(crate) fn canonicalize_with_missing_tail(path: &Path) -> PathBuf {
    let (mut cur, mut tail) = (path, Vec::new());
    while !cur.exists() {
        let (Some(name), Some(parent)) = (cur.file_name(), cur.parent()) else {
            break;
        };
        tail.push(name.to_os_string());
        cur = parent;
    }
    let mut base = if cur.exists() {
        normalize_disk_path(cur)
    } else {
        cur.to_path_buf()
    };
    for seg in tail.into_iter().rev() {
        base.push(seg);
    }
    base
}

pub(crate) fn rel_segments_under_norm_root(
    norm_path: &Path,
    norm_root: &Path,
) -> Option<Vec<String>> {
    let mut pc = norm_path.components();
    for rc in norm_root.components() {
        let a = pc.next()?;
        let eq = match (&a, &rc) {
            (Component::Normal(x), Component::Normal(y)) if cfg!(windows) => x
                .to_str()
                .zip(y.to_str())
                .map_or(x == y, |(xs, ys)| xs.eq_ignore_ascii_case(ys)),
            (Component::Prefix(x), Component::Prefix(y)) => x
                .as_os_str()
                .to_string_lossy()
                .eq_ignore_ascii_case(&y.as_os_str().to_string_lossy()),
            _ => a == rc,
        };
        if !eq {
            return None;
        }
    }
    let mut segs = Vec::new();
    for c in pc {
        match c {
            Component::Normal(s) => segs.push(s.to_str()?.to_string()),
            Component::CurDir => {}
            _ => return None,
        }
    }
    Some(segs)
}

fn lookup_store_peer_root(store: &Store, alias: &str) -> Option<PathBuf> {
    let raw: String = store
        .conn()
        .query_row(
            "SELECT value FROM meta WHERE key = 'active_peers_json'",
            [],
            |r| r.get(0),
        )
        .ok()?;
    let peers: Vec<(String, String)> = serde_json::from_str(&raw).ok()?;
    peers
        .into_iter()
        .find(|(a, _)| a == alias)
        .map(|(_, p)| normalize_disk_path(Path::new(&p)))
}

pub(crate) fn resolve_history_span(
    root: &Path,
    store: &Store,
    raw_target: &str,
) -> Result<(PathBuf, String, usize, usize)> {
    let (file, sel_opt) = parse_file_and_selector(raw_target);
    let trimmed_file = file.trim();
    if trimmed_file.is_empty() || trimmed_file.starts_with('-') {
        return Err(CotouchError::Message(format!("invalid file path '{file}'")));
    }
    let (alias_opt, raw_rel, eff_root) = match trimmed_file.split_once(':') {
        Some((a, rest)) if a.len() > 1 && !a.contains(['/', '\\']) => {
            let peer_root = lookup_store_peer_root(store, a).ok_or_else(|| {
                CotouchError::Message(format!(
                    "unauthorized or unknown peer alias '{a}' in '{file}' (escapes repository root)"
                ))
            })?;
            (Some(a), rest.trim(), peer_root)
        }
        _ => (None, trimmed_file, normalize_disk_path(root)),
    };
    if raw_rel.is_empty() || raw_rel.starts_with('-') {
        return Err(CotouchError::Message(format!("invalid file path '{file}'")));
    }
    let req_p = Path::new(raw_rel);
    if req_p
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(CotouchError::Message(format!(
            "path '{file}' escapes repository root (root-only boundary)"
        )));
    }
    let cand = if req_p.is_absolute() {
        req_p.to_path_buf()
    } else {
        eff_root.join(req_p)
    };
    let norm_cand = canonicalize_with_missing_tail(&cand);
    let clean_rel = rel_under_root(&norm_cand, &eff_root).ok_or_else(|| {
        CotouchError::Message(format!(
            "path '{file}' escapes repository root (root-only boundary)"
        ))
    })?;
    let store_file = alias_opt.map_or_else(|| clean_rel.clone(), |a| format!("{a}:{clean_rel}"));

    if let Some(sel) = sel_opt {
        if let Some((sl, el)) = parse_explicit_line_range(sel) {
            return Ok((eff_root, clean_rel, sl, el));
        }
        if let Ok(bundle) = slice_region(root, store, &store_file, Some(sel), 0) {
            if let Some(seed) = bundle
                .regions
                .iter()
                .find(|r| r.region_id == bundle.seed_region_id)
                .or_else(|| bundle.regions.first())
            {
                return Ok((eff_root, clean_rel, seed.start_line, seed.end_line));
            }
        }
        let like_id = format!("%{sel}%");
        if let Ok((sl, el)) = store.conn().query_row(
            "SELECT start_line, end_line FROM nodes WHERE (file = ?1 OR (?4 = 1 AND file LIKE '%:' || ?1)) AND (name = ?2 OR node_id = ?2 OR node_id LIKE ?3) AND start_line > 0 ORDER BY start_line ASC LIMIT 1",
            params![store_file, sel, like_id, i32::from(alias_opt.is_none())],
            |r| Ok((r.get::<_, usize>(0)?, r.get::<_, usize>(1)?)),
        ) {
            return Ok((eff_root, clean_rel, sl, el.max(sl)));
        }
        return Err(CotouchError::Message(format!(
            "no region or symbol matching '{sel}' in {store_file}"
        )));
    }

    let max_lines = fs::read_to_string(&norm_cand)
        .map(|s| s.lines().count().max(1))
        .unwrap_or(1);
    Ok((eff_root, clean_rel, 1, max_lines))
}

fn parse_explicit_line_range(sel: &str) -> Option<(usize, usize)> {
    let clean = sel.trim();
    if let Some((a, b)) = clean
        .split_once('-')
        .or_else(|| clean.split_once(".."))
        .or_else(|| clean.split_once(','))
    {
        let sl: usize = a.trim().trim_start_matches(['L', 'l']).parse().ok()?;
        let el: usize = b.trim().trim_start_matches(['L', 'l']).parse().ok()?;
        if sl >= 1 && el >= sl {
            return Some((sl, el));
        }
    }
    let single: usize = clean.trim_start_matches(['L', 'l']).parse().ok()?;
    (single >= 1).then_some((single, single))
}

pub(crate) fn format_slice_bundle(b: &SliceBundle) -> String {
    let mut out = String::new();
    out.push_str(&b.skeleton_toc);
    let _ = writeln!(
        out,
        "\n\n## Sliced Coupled Regions ({}/{} lines, seed: {})",
        b.sliced_lines, b.total_file_lines, b.seed_region_id
    );
    for r in &b.regions {
        let ptag = if r.platform_tag != "*" && !r.platform_tag.is_empty() {
            format!(" [platform: {}]", r.platform_tag)
        } else {
            String::new()
        };
        let _ = writeln!(
            out,
            "### {} ({}) — {} [L{}-L{}]{ptag}\n{}",
            r.region_id, r.kind, r.label, r.start_line, r.end_line, r.code
        );
    }
    if !b.coupled_contracts.is_empty() {
        let _ = writeln!(
            out,
            "\n## Coupled Contracts ({})",
            b.coupled_contracts.len()
        );
        for c in &b.coupled_contracts {
            let _ = writeln!(
                out,
                "- {} ({}, {}) @ {}:L{}-L{}",
                c.node_id, c.kind, c.role, c.file, c.start_line, c.end_line
            );
        }
    }
    if !b.active_requirements.is_empty() {
        let _ = writeln!(
            out,
            "\n## Active & Superseded Requirements ({})",
            b.active_requirements.len()
        );
        for req in &b.active_requirements {
            let _ = writeln!(out, "- {req}");
        }
    }
    out.trim_end().to_string()
}

pub(crate) fn format_brief_report(r: &BriefReport) -> String {
    let mut out = String::new();
    let _ = writeln!(
        out,
        "[cotouch brief] query=\"{}\" | seeds={} | hits={}",
        r.query,
        r.seeds.len(),
        r.coupled_hits.len()
    );
    if !r.path_trace.is_empty() {
        let _ = writeln!(out, "Path Trace: {}", r.path_trace.join(" -> "));
    }
    for h in &r.coupled_hits {
        let _ = writeln!(
            out,
            "  - {} ({}/{}) @ {}:L{}-L{} [rrf={:.4}]",
            h.node_id, h.kind, h.role, h.file, h.start_line, h.end_line, h.rrf_score
        );
    }
    if !r.table_writers.is_empty() {
        out.push_str("Table Writers:\n");
        for w in &r.table_writers {
            let mode = if w.is_deferred { "deferred" } else { "direct" };
            let _ = writeln!(
                out,
                "  - table:{} <- {} ({}:L{}) [{}]",
                w.table, w.writer_node_id, w.file, w.start_line, mode
            );
        }
    }
    if !r.affected_tests.is_empty() {
        out.push_str("Affected Tests:\n");
        for t in &r.affected_tests {
            let _ = writeln!(out, "  - {} @ {}:L{}", t.node_id, t.file, t.start_line);
        }
    }
    if !r.active_requirements.is_empty() {
        out.push_str("Requirements:\n");
        for req in &r.active_requirements {
            let _ = writeln!(out, "  - {req}");
        }
    }
    if !r.blind_spots.is_empty() {
        out.push_str("Blind Spots:\n");
        for bs in &r.blind_spots {
            let _ = writeln!(out, "  - {} @ {}:L{}", bs.node_id, bs.file, bs.start_line);
        }
    }
    out.trim_end().to_string()
}

pub(crate) fn format_check_report(r: &CheckReport, label: &str) -> String {
    let mut out = String::new();
    let ack_suffix = if r.suppressed_count > 0 {
        format!(" | acked={}", r.suppressed_count)
    } else {
        String::new()
    };
    let _ = writeln!(
        out,
        "[cotouch check] scope={label} | touched={} | HIGH={} | MEDIUM={}{ack_suffix}",
        r.touched_files.len(),
        r.high_count,
        r.medium_count
    );
    for f in &r.findings {
        let _ = writeln!(
            out,
            "  [{}] {} @ {}:L{}-L{} — {}",
            f.severity, f.code, f.target_file, f.start_line, f.end_line, f.message
        );
    }
    out.trim_end().to_string()
}

pub(crate) fn format_timeline_entries(entries: &[ReqTimelineEntry]) -> String {
    if entries.is_empty() {
        return "[cotouch timeline] 0 requirement events recorded.".to_string();
    }
    let mut out = String::new();
    for e in entries {
        let _ = writeln!(
            out,
            "{}@v{} [{}] {} — {}",
            e.req_id, e.version, e.status, e.title, e.rule_summary
        );
        for a in &e.anchors {
            let _ = writeln!(
                out,
                "  anchor: {} :: {} ({})",
                a.file, a.target_id, a.bind_state
            );
        }
    }
    out.trim_end().to_string()
}

fn is_git_worktree_dirty(norm_dir: &Path) -> bool {
    git_isolated(
        norm_dir,
        &["-c", "core.quotepath=false", "status", "--porcelain"],
    )
    .is_some_and(|out| !out.trim().is_empty())
}

fn git_isolated(norm_dir: &Path, args: &[&str]) -> Option<String> {
    if !norm_dir.join(".git").exists() {
        return None;
    }
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(norm_dir).args(args);
    if let Some(parent) = norm_dir.parent() {
        cmd.env("GIT_CEILING_DIRECTORIES", parent);
    }
    let out = cmd.output().ok()?;
    out.status
        .success()
        .then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cli_bootstrap_and_windows_safe_selector_split() {
        let cli = Cli::try_parse_from(["cotouch"]).expect("bare cotouch parse must succeed");
        assert!(cli.command.is_none());
        assert_eq!(cli.root, PathBuf::from("."));

        assert_eq!(
            parse_file_and_selector(r"D:\repo\src\views\Order.vue"),
            (r"D:\repo\src\views\Order.vue", None)
        );
        assert_eq!(
            parse_file_and_selector(r"D:\repo\src\views\Order.vue:modal#coupon"),
            (r"D:\repo\src\views\Order.vue", Some("modal#coupon"))
        );
        assert_eq!(
            parse_file_and_selector("C:/repo/Order.vue:10-25"),
            ("C:/repo/Order.vue", Some("10-25"))
        );
        assert_eq!(
            parse_file_and_selector("web:src/views/Order.vue"),
            ("web:src/views/Order.vue", None)
        );
        assert_eq!(
            parse_file_and_selector("web:src/views/Order.vue:coupon"),
            ("web:src/views/Order.vue", Some("coupon"))
        );
        assert_eq!(
            parse_file_and_selector("src/Order.vue::modal#coupon"),
            ("src/Order.vue", Some("modal#coupon"))
        );
        assert_eq!(
            esc_html("GET http://internal/v1 & <tag>"),
            "GET http://internal/v1 &amp; &lt;tag&gt;"
        );
    }
}
