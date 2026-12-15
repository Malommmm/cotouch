# Security Policy

## Execution, Read & Write Boundaries

`cotouch` operates deterministically on local source repositories with **zero network access**, **zero third-party runtime dependencies**, and **strict `root-only` default scope**:

1. **No Network / No Telemetry**: The engine uses only the Python 3.10+ standard library and invokes only the local `git` binary via `subprocess.run` (never `shell=True`). It makes zero HTTP, DNS, or socket connections.
2. **Strict `Root-Only` Default Read Scope**: Bare-repository CLI and MCP calls read **only** inside the requested `--root` directory and never auto-discover or traverse `root.parent` (`../*`). Separated sibling repositories are analyzed **only** when explicitly authorized via `--peer <path>` / `--repo <alias>=<path>` / `COTOUCH_PEERS`, `--mesh-registry <path>`, `--discover-peers`, or an explicit `siblingRepos` entry in `project-profile.json`.
3. **Read-Only Peer Guarantee**: Explicitly configured peer/sibling repositories are **strictly read-only**. No command in `cotouch` writes, creates, or deletes files inside peer repositories.
4. **Explicit Write Scope**:
   - Read-only / Level-0 commands (`locate`, `search`, `brief`, `check-diff`, `shape-check`, `route-map`, `api-impact`, `trace`, `query`, `mcp`): write only the untracked local SQLite cache (`.git/cotouch.sqlite` inside `--root` or OS temp dir) and optional explicit `--out` targets.
   - `setup`: writes local IDE hooks/rules/MCP/skills inside `--root` (and `.git/hooks/`) when invoked; `setup --uninstall` removes only `cotouch`-managed entries.
   - `init` / `draft` / `fix-anchors --apply` / `sync --advance-watermark`: write only inside `<graphDir>/` (and `.gitignore` on `init`; use `--dry-run` to preview).
   - `vendor --dest <dir>`: writes only inside `<dir>`.
5. **Anti-Tampering Gate**: In Level-1/2 mode, vendored engine and native gate files are pinned by `gateFingerprint` inside `graph-state.json`. Modifying gate or engine files blocks watermark advancement until explicitly re-pinned with a human-approved `--repin-gate` audit entry.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories on this repository rather than opening a public issue. Include a minimal reproduction and affected version.
