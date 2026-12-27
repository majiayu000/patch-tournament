from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from patch_tournament.cli import main
from tests.helpers import init_repo


class GuardPathTransitionsTests(unittest.TestCase):
    def test_guard_attributes_file_directory_transitions(self) -> None:
        for file_to_dir in (True, False):
            for dirty in (True, False):
                with self.subTest(file_to_dir=file_to_dir, dirty=dirty), tempfile.TemporaryDirectory() as raw:
                    root = Path(raw)
                    repo = root / "repo"
                    initial = "module" if file_to_dir else "module/item.py"
                    final = "module/item.py" if file_to_dir else "module"
                    init_repo(repo, {initial: "before\n", "unchanged": "base\n"})
                    if dirty:
                        (repo / initial).write_text("preexisting\n")
                        (repo / "unchanged").write_text("preexisting\n")
                    snapshot = root / "snapshot.json"
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["snapshot", "--repo", str(repo), "--output", str(snapshot), "--format", "json"]), 0)
                    (repo / initial).unlink()
                    if file_to_dir:
                        (repo / "module").mkdir()
                    else:
                        (repo / "module").rmdir()
                    (repo / final).write_text("after\nnew line\n")
                    stdout = io.StringIO()
                    with redirect_stdout(stdout):
                        code = main(["guard", "--repo", str(repo), "--snapshot", str(snapshot), "--format", "json"])
                    self.assertEqual(code, 0, stdout.getvalue())
                    payload = json.loads(stdout.getvalue())
                    self.assertEqual(payload["status"], "observed")
                    facts = payload["facts"]
                    self.assertEqual(facts["changed_files"], ["module", "module/item.py"])
                    self.assertEqual(facts["statuses"], {initial: "D", final: "A"})
                    self.assertEqual(facts["line_stats"], {
                        initial: {"added": 0, "deleted": 1},
                        final: {"added": 2, "deleted": 0},
                    })
                    self.assertEqual(facts["text_changed_lines"], 3)

    def test_preexisting_transition_is_not_attributed_to_task(self) -> None:
        for file_to_dir in (True, False):
            with self.subTest(file_to_dir=file_to_dir), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                repo = root / "repo"
                initial = "module" if file_to_dir else "module/item.py"
                final = "module/item.py" if file_to_dir else "module"
                init_repo(repo, {initial: "base\n", "other": "original\n"})
                (repo / initial).unlink()
                if file_to_dir:
                    (repo / "module").mkdir()
                else:
                    (repo / "module").rmdir()
                (repo / final).write_text("preexisting\n")
                snapshot = root / "snapshot.json"
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["snapshot", "--repo", str(repo), "--output", str(snapshot), "--format", "json"]), 0)
                (repo / "other").write_text("changed\n")
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    code = main(["guard", "--repo", str(repo), "--snapshot", str(snapshot), "--format", "json"])
                self.assertEqual(code, 0, stdout.getvalue())
                payload = json.loads(stdout.getvalue())
                self.assertEqual(payload["facts"]["changed_files"], ["other"])
                self.assertEqual(payload["facts"]["statuses"], {"other": "M"})
                self.assertEqual(payload["facts"]["text_changed_lines"], 2)
