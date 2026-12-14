#!/usr/bin/env python3
"""Fail-safe plugin hook launcher for `hooks/hooks.json` (zero third-party deps).

Runs `cotouch hook <phase>` using the bundled `engine/` directory when invoked from a
Claude Code / multi-agent plugin, swallowing unexpected errors so a hook never crashes
or stalls an interactive coding session.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ENGINE = Path(__file__).resolve().parent.parent / "engine"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return 0
    try:
        from cotouch.cli import main as cli_main
        return int(cli_main(["hook", *args]) or 0)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 0
    except Exception:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
