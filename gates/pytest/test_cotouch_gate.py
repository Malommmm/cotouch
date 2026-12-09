"""Portable zero-dependency Pytest / unittest watermark gate for cotouch (Fingerprint Spec v1).

Drop into your project's `tests/` directory (or run directly). Independently recomputes
all three cotouch watermarks without importing the vendored engine, and verifies
`fingerprint_vectors.json` cross-language parity.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

PRUNE_DIRS = {"target", "node_modules", "__pycache__"}
GRAPH_GENERATED = {"_meta/graph-state.json", "_meta/code-graph.json", "_meta/scan-cache.json"}
GRAPH_EXTS = {".md", ".json"}
GATE_EXTS = {".py", ".html", ".json"}
DEFAULT_MONITORED_EXTS = [
    ".java", ".kt", ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".vue", ".xml", ".sql",
    ".yaml", ".yml", ".json", ".md", ".docx", ".properties", ".prisma",
]


def _ext(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def fp_skip(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if parts[-1].startswith("~$"):
        return True
    for seg in parts:
        if seg.startswith("."):
            return True
    return any(seg in PRUNE_DIRS for seg in parts[:-1])


def fp_walk(root: Path, base_rel: str) -> list[str]:
    base = root / base_rel if base_rel else root
    out: list[str] = []
    if not base.is_dir():
        return out
    for cur, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in PRUNE_DIRS)
        for f in sorted(files):
            rel = (Path(cur) / f).relative_to(root).as_posix()
            if not fp_skip(rel):
                out.append(rel)
    return sorted(out)


def file_digest(path: Path) -> str:
    raw = path.read_bytes()
    if not path.name.lower().endswith(".docx"):
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def fingerprint(root: Path, rels: list[str] | set[str]) -> str:
    outer = hashlib.sha256()
    for rel in sorted(set(rels)):
        outer.update(f"{rel}\0{file_digest(root / rel)}\n".encode("utf-8"))
    return outer.hexdigest()


def verify_vectors_file(vectors_path: Path) -> int:
    doc = json.loads(vectors_path.read_text(encoding="utf-8"))
    count = 0
    for case in doc["cases"]:
        with tempfile.TemporaryDirectory() as tmp:
            r = Path(tmp)
            for rel, content in case["files"].items():
                (r / rel).parent.mkdir(parents=True, exist_ok=True)
                (r / rel).write_bytes(content.encode("utf-8"))
            exts = {e.lower() for e in case["extensions"]}
            rels = [x for x in fp_walk(r, case["walkBase"]) if _ext(x) in exts]
            assert rels == case["expectedRels"], f"{case['name']}: {rels} != {case['expectedRels']}"
            assert fingerprint(r, rels) == case["expectedFingerprint"], case["name"]
            count += 1
    return count


class CotouchNativeGateTest(unittest.TestCase):
    def test_golden_vectors_if_present(self) -> None:
        here = Path(__file__).resolve()
        for parent in [here.parent] + list(here.parents):
            cand = parent / "engine/cotouch/fingerprint_vectors.json"
            if cand.is_file():
                self.assertGreaterEqual(verify_vectors_file(cand), 2)
                return

    def test_live_workspace_watermarks_if_configured(self) -> None:
        explicit_dir = os.environ.get("COTOUCH_DIR") or os.environ.get("DEEP_GRAPH_DIR") or os.environ.get("DOMAIN_GRAPH_DIR")
        graph_rel = (explicit_dir or "docs/cotouch").strip("/")
        root_env = os.environ.get("COTOUCH_ROOT") or os.environ.get("DEEP_GRAPH_ROOT") or os.environ.get("DOMAIN_GRAPH_ROOT") or ""
        root = Path(root_env).resolve() if root_env else None
        if root is None:
            cur = Path.cwd().resolve()
            for p in [cur] + list(cur.parents):
                for cand_rel in ([graph_rel] if explicit_dir else ["docs/cotouch", "docs/deep-graph", "docs/domain-graph"]):
                    if (p / cand_rel / "_meta/project-profile.json").is_file():
                        root = p
                        graph_rel = cand_rel
                        break
                if root is not None:
                    break
        elif not explicit_dir and not (root / graph_rel / "_meta/graph-state.json").is_file():
            for cand_rel in ("docs/deep-graph", "docs/domain-graph"):
                if (root / cand_rel / "_meta/graph-state.json").is_file():
                    graph_rel = cand_rel
                    break
        if root is None or not (root / graph_rel / "_meta/graph-state.json").is_file():
            return
        gdir = root / graph_rel
        prof = json.loads((gdir / "_meta/project-profile.json").read_text(encoding="utf-8"))
        state = json.loads((gdir / "_meta/graph-state.json").read_text(encoding="utf-8"))

        exempt = list(prof.get("exemptPrefixes", [])) + [graph_rel + "/"]
        if prof.get("engineDir"):
            exempt.append(prof["engineDir"].strip("/") + "/")
        exempt += list(prof.get("gateFiles", []))
        exts = {e.lower() for e in prof.get("monitoredExtensions", DEFAULT_MONITORED_EXTS)}
        mon_dirs = [d.strip("/") for d in prof.get("monitoredDirs", [])]
        mon_files = set(prof.get("monitoredFiles", []))

        def is_mon(rel: str) -> bool:
            if fp_skip(rel) or any(rel == ex or rel.startswith(ex) for ex in exempt):
                return False
            if rel in mon_files:
                return True
            return _ext(rel) in exts and any(rel.startswith(d + "/") for d in mon_dirs)

        mon = {r for d in mon_dirs for r in fp_walk(root, d) if is_mon(r)}
        mon |= {f for f in mon_files if (root / f).is_file() and is_mon(f)}
        gra = [r for r in fp_walk(root, graph_rel) if _ext(r) in GRAPH_EXTS and r[len(graph_rel) + 1:] not in GRAPH_GENERATED]
        gat = [r for r in fp_walk(root, prof["engineDir"].strip("/")) if _ext(r) in GATE_EXTS] if prof.get("engineDir") else []
        gat += [g for g in prof.get("gateFiles", []) if (root / g).is_file() and not fp_skip(g)]

        prim = state["repos"].get("primary") or state["repos"].get("backend")
        mode = prof.get("watermarkMode", "strict-tree")
        if mode == "structural":
            self.assertEqual(state.get("watermarkMode"), "structural")
            struct_exts = {e.lower() for e in (prof.get("structuralExtensions") or [".sql", ".prisma", ".tla", ".bpmn", ".docx"])}
            contract_mon = {r for r in mon if _ext(r) in struct_exts}
            self.assertEqual(prim["contractFilesFingerprint"], fingerprint(root, contract_mon))
        else:
            self.assertEqual(prim["monitoredTreeFingerprint"], fingerprint(root, mon))
        self.assertEqual(state["graphContentFingerprint"], fingerprint(root, gra))
        self.assertEqual(state["gateFingerprint"], fingerprint(root, gat))


if __name__ == "__main__":
    unittest.main()
