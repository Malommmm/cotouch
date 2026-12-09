#!/usr/bin/env python3
"""Backward-compatible CLI alias delegating to cotouch (see scripts/cotouch_cli.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from cotouch.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
