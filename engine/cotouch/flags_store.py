"""Read-only JSONL flag loader & path resolution (L1 leaf above `common`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import read_text

VALID_FLAG_KINDS = (
    "gap",
    "stale-rule",
    "false-positive",
    "custom-factory",
    "bypass",
    "bloat",
    "other",
)


def flags_file_path(root: Path, graph_dir: Path) -> Path:
    if (graph_dir / "_meta/project-profile.json").is_file() or (graph_dir / "ledgers").is_dir():
        return graph_dir / "ledgers/flags.jsonl"
    return root / ".cotouch/flags.jsonl"


def _load_flags_with_meta(path: Path) -> tuple[list[dict[str, Any]], int]:
    if not path.is_file():
        return [], 0
    out: list[dict[str, Any]] = []
    malformed = 0
    for raw in read_text(path).splitlines():
        s = raw.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and obj.get("id"):
                out.append(obj)
            else:
                malformed += 1
        except json.JSONDecodeError:
            malformed += 1
    return out, malformed


def load_flags(path: Path) -> list[dict[str, Any]]:
    items, _ = _load_flags_with_meta(path)
    return items
