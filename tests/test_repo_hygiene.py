"""Repository hygiene guardrails for cotouch v5 (stdlib unittest, zero third-party deps)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_VERSION = "5.0.0"
FROZEN_VECTORS_SHA256 = "7689e9906a25eedb25a3edd4d5cab3dd853dbba42c92053906b48a5806e60532"
HOME_PATH_RE = re.compile(r"(?:[A-Za-z]:(?:[/\\]{1,2})Users(?:[/\\]{1,2})|/Users/|/home/)([A-Za-z0-9._-]+)")
ALLOWED_HOME_NAMES = {
    "user", "username", "yourname", "your-user", "your_user", "runner", "dev", "example",
    "alice", "bob", "me", "name", "foo", "bar", "admin", "ubuntu", "root", "app", "node",
    "vscode", "coder", "home", "x", "xxx", "you", "someone", "cotouch",
}
LEGACY_NEEDLES = (
    "/".join(("engine", "cotouch")),
    "/".join(("scripts", "cotouch_cli.py")),
    "/".join(("scripts", "cotouch_hook.py")),
    "/".join(("tests", "test_engine.py")),
    "/".join(("tests", "test_p1_p4_upgrades.py")),
    "".join(("bundled", "_skills")),
    "-".join(("cotouch", "curate")),
    "-".join(("cotouch", "audit")),
    "/".join(("docs", "governance-vault.md")),
    " ".join(("-m", "cotouch")),
    "/".join(("", "engine")),
)


def _tracked_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files"], cwd=REPO_ROOT, text=True, encoding="utf-8")
    return [line for line in out.splitlines() if line]


def _toml_section_version(path: Path, section: str) -> str:
    in_section = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_section = line == f"[{section}]"
        elif in_section and (m := re.match(r'^version\s*=\s*"([^"]+)"', line)):
            return m.group(1)
    raise AssertionError(f"Missing version in [{section}] of {path}")


def _read_utf8(rel: str) -> str | None:
    p = REPO_ROOT / rel
    if not p.is_file():
        return None
    raw = p.read_bytes()
    if b"\x00" in raw[:1024]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


class RepoHygieneTest(unittest.TestCase):
    def test_01_manifest_versions_synced_to_5_0_0(self) -> None:
        versions = {
            "Cargo.toml": _toml_section_version(REPO_ROOT / "Cargo.toml", "workspace.package"),
            "pyproject.toml": _toml_section_version(REPO_ROOT / "pyproject.toml", "project"),
        }
        for rel in (
            "npm/cotouch/package.json", "plugin.json", ".claude-plugin/plugin.json",
            ".codex-plugin/plugin.json", "gemini-extension.json",
        ):
            versions[rel] = json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))["version"]
        bad = {k: v for k, v in versions.items() if v != EXPECTED_VERSION}
        self.assertEqual(bad, {}, f"Version drift detected: {bad}")

    def test_02_fingerprint_vectors_frozen_and_verified(self) -> None:
        vec = REPO_ROOT / "gates/fingerprint_vectors.json"
        self.assertTrue(vec.is_file(), "gates/fingerprint_vectors.json must exist")
        self.assertEqual(hashlib.sha256(vec.read_bytes().replace(b"\r\n", b"\n")).hexdigest(), FROZEN_VECTORS_SHA256)
        spec = importlib.util.spec_from_file_location("cotouch_gate", REPO_ROOT / "gates/pytest/test_cotouch_gate.py")
        self.assertTrue(spec is not None and spec.loader is not None)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertGreaterEqual(mod.verify_vectors_file(vec), 3)

    def test_03_readmes_under_160_lines(self) -> None:
        for rel in ("README.md", "README.zh-CN.md"):
            count = len((REPO_ROOT / rel).read_text(encoding="utf-8").splitlines())
            self.assertLess(count, 160, f"{rel} has {count} lines (limit < 160)")

    def test_04_https_skill_urls_and_no_live_legacy_refs(self) -> None:
        bad_urls = [
            f"{s.relative_to(REPO_ROOT).as_posix()}: {m.group(0)}"
            for s in sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
            for m in re.finditer(r"http://[^\s)\]>\"']+", s.read_text(encoding="utf-8"), re.IGNORECASE)
        ]
        self.assertEqual(bad_urls, [], f"Non-HTTPS URLs in SKILL.md: {bad_urls}")
        hits = []
        for rel in _tracked_files():
            if rel in {"CHANGELOG.md", "tests/test_repo_hygiene.py"} or rel.startswith("docs/superpowers/"):
                continue
            if (text := _read_utf8(rel)) is not None:
                norm = re.sub(r"\\+", "/", text)
                if found := [n for n in LEGACY_NEEDLES if n in norm]:
                    hits.append(f"{rel}: {', '.join(found)}")
        self.assertEqual(hits, [], f"Live files reference retired legacy paths: {hits}")

    def test_05_no_local_home_directory_paths(self) -> None:
        hits = [
            f"{rel}:{idx}: {m.group(0)}"
            for rel in _tracked_files()
            if (text := _read_utf8(rel)) is not None
            for idx, line in enumerate(text.splitlines(), 1)
            for m in HOME_PATH_RE.finditer(line)
            if m.group(1).lower() not in ALLOWED_HOME_NAMES and m.group(1)[0] not in "<{$%"
        ]
        self.assertEqual(hits, [], f"Machine-local home paths detected: {hits}")

    def test_06_rust_modules_under_500_lines(self) -> None:
        targets = [
            p for sub in ("crates/cotouch-core/src/extractors", "crates/cotouch-core/src/check_rules_m2")
            if (REPO_ROOT / sub).is_dir() for p in sorted((REPO_ROOT / sub).rglob("*.rs"))
        ] + [p for s in ("crates/cotouch-core/src/check_rules_m2.rs", "crates/cotouch-cli/src/export_html.rs") if (p := REPO_ROOT / s).is_file()]
        self.assertTrue(targets, "No Rust modules found for < 500 line guard")
        oversized = [
            f"{p.relative_to(REPO_ROOT).as_posix()} ({n} lines)"
            for p in targets if (n := len(p.read_text(encoding="utf-8").splitlines())) >= 500
        ]
        self.assertEqual(oversized, [], f"Rust modules >= 500 lines: {oversized}")


if __name__ == "__main__":
    unittest.main()
