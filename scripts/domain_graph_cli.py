#!/usr/bin/env python3
"""Backward-compatible entry point for the domain-graph engine (see engine/domain_graph/)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from domain_graph.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
