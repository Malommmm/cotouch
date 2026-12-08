# Security Policy

## Execution & Write Boundaries

`domain-graph` is designed to operate deterministically on local source repositories with **zero network access** and **zero third-party runtime dependencies**:

1. **No Network / No Telemetry**: The engine uses only the Python 3.10+ standard library and invokes only the local `git` binary via `subprocess.run` (without `shell=True`). It never makes HTTP, DNS, or socket connections.
2. **Read-Only Sibling Guarantee**: Sibling repositories configured in `siblingRepos` (such as separate frontend repositories) are **strictly read-only**. No command in `domain-graph` writes, creates, or deletes files inside sibling repositories.
3. **Explicit Write Scope**:
   - `init`: writes only inside `<graphDir>/` and appends ignore rules to `<root>/.gitignore` (use `init --dry-run` to preview before writing).
   - `scan` / `verify` / `query` / `triage` / `eval`: write only local scan cache (`.git/domain-graph-scan-cache.json` or OS temp dir) and optional `--out` / `--write-code-graph` targets.
   - `draft` / `fix-anchors --apply`: write only inside `<graphDir>/` (or `--out-dir`); `draft` never overwrites existing Markdown nodes.
   - `sync --advance-watermark`: writes `<graphDir>/_meta/graph-state.json`, `<graphDir>/_meta/code-graph.json`, and (when enabled) `<graphDir>/_meta/graph.html`.
   - `vendor --dest <dir>`: writes only inside `<dir>`.
4. **Anti-Tampering Gate**: The vendored engine and native gate files are pinned by `gateFingerprint` inside `graph-state.json`. Modifying gate or engine files blocks watermark advancement until explicitly re-pinned with a human-approved `--repin-gate` audit entry.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories on this repository rather than opening a public issue. Include a minimal reproduction and affected version.
