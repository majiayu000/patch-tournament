"""Guard compares Git leaves, not the contents reached through directory links."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from patch_tournament.cli import main
from tests.helpers import init_repo, run


class GuardSymlinkTransitionsTests(unittest.TestCase):
    def test_directory_and_symlink_transitions(self) -> None:
        for to_link in (True, False):
            for same in (True, False):
                with self.subTest(to_link=to_link, same=same), tempfile.TemporaryDirectory() as raw:
                    root = Path(raw)
                    repo = root / "repo"
                    path = repo / "module"
                    value = "same\n" if same else "other\n"
                    init_repo(repo, {"module/leaf.txt": "same\n", "target/leaf.txt": value})
                    if not to_link:
                        (path / "leaf.txt").unlink()
                        path.rmdir()
                        path.symlink_to("target")
                        self.assertEqual(run(["git", "add", "-A"], repo).returncode, 0)
                        self.assertEqual(run(["git", "commit", "-m", "link baseline"], repo).returncode, 0)
                    snapshot = root / "snapshot.json"
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["snapshot", "--repo", str(repo), "--output", str(snapshot)]), 0)
                    if to_link:
                        (path / "leaf.txt").unlink()
                        path.rmdir()
                        path.symlink_to("target")
                    else:
                        path.unlink()
                        path.mkdir()
                        (path / "leaf.txt").write_text("same\n")
                    stdout = io.StringIO()
                    with redirect_stdout(stdout):
                        code = main(["guard", "--repo", str(repo), "--snapshot", str(snapshot), "--format", "json"])
                    self.assertEqual(code, 0, stdout.getvalue())
                    facts = json.loads(stdout.getvalue())["facts"]
                    self.assertEqual(facts["statuses"], {
                        "module": "A" if to_link else "D",
                        "module/leaf.txt": "D" if to_link else "A",
                    })
                    self.assertEqual(facts["line_stats"], {
                        "module": {"added": int(to_link), "deleted": int(not to_link)},
                        "module/leaf.txt": {"added": int(not to_link), "deleted": int(to_link)},
                    })
                    self.assertEqual(facts["text_changed_lines"], 2)
                    self.assertEqual((repo / "target/leaf.txt").read_text(), value)
