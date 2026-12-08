#!/usr/bin/env python3
"""Standalone CLI entry point for the deep-graph engine (see engine/deep_graph/)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

from deep_graph.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
