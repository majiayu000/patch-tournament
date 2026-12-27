"""Git's repository root is pathname data, not stripped text."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import init_repo


class RepositoryRootTests(unittest.TestCase):
    def test_snapshot_and_guard_preserve_repository_root(self) -> None:
        names = ["ordinary", "interior space", "tail\u2003", "tail\u00a0"]
        if os.name != "nt":
            names += ["trailing ", "trailing\r", "trailing\n", "trailing\r\n"]
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            for index, name in enumerate(names):
                with self.subTest(name=name):
                    repo = root / name
                    init_repo(repo, {"app.txt": "base\n"})
                    nested = repo / "nested"
                    nested.mkdir()
                    snapshot = root / f"snapshot-{index}.json"
                    result = subprocess.run([
                        sys.executable, "-m", "patch_tournament", "snapshot",
                        "--repo", str(nested), "--output", str(snapshot), "--format", "json",
                    ], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout)["repository"], str(repo.resolve()))
                    (repo / "app.txt").write_text("changed\n", encoding="utf-8")
                    guarded = subprocess.run([
                        sys.executable, "-m", "patch_tournament", "guard",
                        "--repo", str(nested), "--snapshot", str(snapshot), "--format", "json",
                    ], capture_output=True, text=True)
                    self.assertEqual(guarded.returncode, 0, guarded.stdout + guarded.stderr)
                    facts = json.loads(guarded.stdout)["facts"]
                    self.assertEqual(facts["changed_files"], ["app.txt"])
                    self.assertEqual(facts["line_stats"], {"app.txt": {"added": 1, "deleted": 1}})

    def test_hook_preserves_repository_root(self) -> None:
        from patch_tournament.codex_hook import handle_event
        from tests.test_codex_hook import hook_event

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repo = root / "hook\u2003"
            init_repo(repo, {"app.txt": "base\n"})
            data = root / "plugin-data"
            self.assertEqual(handle_event(hook_event("PreToolUse", repo), data), {})
            (repo / "app.txt").write_text("changed\n", encoding="utf-8")
            result = handle_event(hook_event("Stop", repo), data)
            self.assertIn("M app.txt (+1/-1)", result["systemMessage"])
