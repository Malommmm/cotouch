# Security Policy

## Execution, Read & Write Boundaries

`cotouch` v5 is a **100% offline native Rust single-binary engine** built with local AST parsers (`tree-sitter`, `oxc`, `syn`, `sqlparser`, `quick-xml`) and bundled SQLite (`rusqlite`). It enforces zero outbound network access, zero LLM API calls, and a strict `root-only` default scope:

1. **No Network / No Telemetry / No LLM Calls**: The binary makes zero HTTP, DNS, or socket connections and transmits zero source code or telemetry. It invokes only the local `git` executable (never through a shell) for diff, history, and repository-root inspection.
2. **Strict `root-only` Default Read Scope**: Bare CLI and MCP calls read **only** inside `--root` and never traverse or auto-discover `root.parent` (`../*`). Sibling repositories are read **only** when explicitly passed via `--peer <path>` (or `--peer <alias>=<path>`) or `--mesh-registry <path>` on `cotouch check`.
3. **Read-Only Peer Guarantee**: Explicitly authorized `--peer` repositories are strictly read-only. No `cotouch` command creates, modifies, or deletes files inside peer repositories.
4. **MCP Startup-Workspace Confinement (`cotouch mcp`)**:
   - Any tool `root` argument containing `..` or resolving outside the server's startup workspace root is rejected.
   - Any tool `peers` argument must match a subset of the server's pre-authorized startup `--peer` flags.
   - `cotouch_timeline` `export_path` arguments containing `..`, resolving outside the workspace root, resolving to the root directory itself, or targeting `.git` are rejected.
5. **Explicit Write Boundaries**:
   - **Local index cache (`.git/cotouch.sqlite`)**: Indexing, query, and verification commands (`slice`, `brief`, `status`, `check`, `check-diff`, `shape-check`, `mcp`, `hook`) update only `.git/cotouch.sqlite` inside `--root` and never edit tracked source files.
   - **External requirement ledger (`~/.cotouch/ledgers/<repo_id>/timeline.jsonl`)**: Requirement timelines (`cotouch timeline add` / `bind` and MCP `cotouch_timeline`) append ADR events outside the repository (overridable via `COTOUCH_LEDGER_DIR`), keeping `0` requirement files in the business working tree.
   - **Integration setup (`cotouch setup`)**: Writes `.mcp.json`, IDE-specific MCP/rule files when those directories exist (or default `.cursor/rules` and `.claude/settings.local.json`), and the Git `pre-commit` hook inside `--root`. `cotouch setup --uninstall` removes only `cotouch`-managed entries and `.git/cotouch.sqlite`.
   - **Explicit output targets**: `cotouch export --out <path>` and `cotouch timeline --export <path>` write only to the specified target path (confined inside the workspace root when invoked through MCP `export_path`).
   - **Sandbox demo (`cotouch demo`)**: Operates inside an isolated temporary directory and deletes it upon exit.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories on this repository rather than opening a public issue. Include a minimal reproduction and affected version.
