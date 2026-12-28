"""Git text hunks need not be UTF-8; patch transport must retain their bytes."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from patch_tournament.cli import main
from patch_tournament.runner import run_tournament
from patch_tournament.git_snapshot import create_snapshot
from tests.helpers import init_repo, run


def cli(*args: str) -> dict:
    stdout = io.StringIO()
    with redirect_stdout(stdout):
        code = main(list(args))
    if code:
        raise AssertionError((code, stdout.getvalue()))
    return json.loads(stdout.getvalue())


class PatchByteTests(unittest.TestCase):
    def test_snapshot_guard_preserves_preexisting_non_utf8_hunks(self) -> None:
        for kind in ("tracked", "untracked"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                repo = root / "repo"
                init_repo(repo, {"old.txt": "old\n", "other.txt": "base\n"})
                name = "old.txt" if kind == "tracked" else "added.txt"
                entry = repo / name
                entry.write_bytes(b"caf\xe9\nfirst\n")
                snapshot = root / "snapshot.json"
                cli("snapshot", "--repo", str(repo), "--output", str(snapshot), "--format", "json")
                entry.write_bytes(b"caf\xe9\nsecond\n")
                facts = cli("guard", "--repo", str(repo), "--snapshot", str(snapshot),
                            "--format", "json")["facts"]
                self.assertEqual(facts["changed_files"], [name])
                self.assertEqual(facts["statuses"], {name: "M"})
                self.assertEqual(facts["line_stats"], {name: {"added": 1, "deleted": 1}})
                self.assertEqual(entry.read_bytes(), b"caf\xe9\nsecond\n")

    def test_tournament_grades_and_emits_exact_git_patch_bytes(self) -> None:
        for final in (b"caf\xe9\n", b"caf\xff\r\n", "中\n".encode(), b"\x00\xff\n"):
            with self.subTest(final=final), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                repo = root / "repo"
                init_repo(repo, {
                    "data.txt": "base\n",
                    "agent.py": f"from pathlib import Path\nPath('data.txt').write_bytes({final!r})\n",
                    "check.py": f"from pathlib import Path\nassert Path('data.txt').read_bytes() == {final!r}\n",
                })
                (root / "issue.md").write_text("Change data.txt bytes.\n")
                config = root / "tournament.toml"
                config.write_text('''version=1
[project]
repo="repo"
ref="HEAD"
[[sources]]
kind="issue"
path="issue.md"
visible=true
[candidates]
adapter="command"
command=["python3", "agent.py"]
count=1
concurrency=1
timeout_seconds=20
[[checks]]
id="repro"
kind="reproduction"
command=["python3", "check.py"]
evidence_paths=["check.py"]
baseline="fail"
timeout_seconds=20
[safety]
report_only=true
''')
                output = root / "output"
                result = run_tournament(config, output)
                self.assertEqual(result.winner_id, "c01")
                winner = (output / "winner.patch").read_bytes()
                self.assertEqual(winner, (output / "candidates/c01.patch").read_bytes())
                control = root / "control"
                create_snapshot(repo, "HEAD", control)
                (control / "data.txt").write_bytes(final)
                expected = subprocess.check_output(
                    ["git", "diff", "--no-renames", "--binary", "--full-index", "HEAD", "--"],
                    cwd=control,
                )
                self.assertEqual(winner, expected)
                grader = root / "grader"
                create_snapshot(repo, "HEAD", grader)
                subprocess.run(["git", "apply", "--binary", "--whitespace=nowarn", "-"],
                               input=winner, cwd=grader, check=True, capture_output=True)
                self.assertEqual((grader / "data.txt").read_bytes(), final)
                self.assertEqual((repo / "data.txt").read_bytes(), b"base\n")
