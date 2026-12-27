from __future__ import annotations

import io
import json
import os
import tempfile
import tracemalloc
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from patch_tournament.cli import main
from tests.helpers import init_repo, run


class GuardCliTests(unittest.TestCase):
    def _snapshot(self, repo: Path, path: Path) -> dict[str, object]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = main([
                "snapshot", "--repo", str(repo), "--output", str(path),
                "--format", "json",
            ])
        self.assertEqual(exit_code, 0)
        self.assertTrue(path.is_file())
        return json.loads(stdout.getvalue())

    def test_snapshot_then_guard_reports_only_changes_made_after_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "task-snapshot.json"
            init_repo(repo, {"app.py": "VALUE = 1\n"})
            (repo / "legacy.py").write_text("LEGACY = True\n", encoding="utf-8")

            created = self._snapshot(repo, snapshot_path)
            (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main([
                    "guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                    "--format", "json",
                ])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(created["schema_version"], 2)
            self.assertEqual(created["status"], "snapshot_created")
            self.assertEqual(exit_code, 0)
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(payload["status"], "observed")
            self.assertEqual(payload["facts"]["changed_files"], ["app.py"])
            self.assertNotIn("verdict", payload)
            self.assertNotIn("suggested_action", payload)

    def test_guard_snapshot_memory_is_bounded_for_large_unchanged_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "snapshot.json"
            init_repo(repo, {"app.py": "VALUE = 1\n", "empty.txt": ""})
            # Repeated binary assets are common in repositories with fixtures.
            # They are unchanged by the task, but the guard reconstructs all of them.
            for i in range(6):
                (repo / f"asset-{i}.bin").write_bytes(bytes([0, i, 255, 42]) * (512 * 1024))
            self.assertEqual(run(["git", "add", "-A"], repo).returncode, 0)
            self.assertEqual(run(["git", "commit", "-m", "large assets"], repo).returncode, 0)
            self._snapshot(repo, snapshot_path)
            (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            stdout = io.StringIO()
            tracemalloc.start()
            try:
                with redirect_stdout(stdout):
                    status = main(["guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                                   "--format", "json"])
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertEqual(status, 0, stdout.getvalue())
            self.assertEqual(json.loads(stdout.getvalue())["facts"]["changed_files"], ["app.py"])
            print(f"guard peak Python allocations: {peak} bytes")
            self.assertLess(peak, 4 * 1024 * 1024)

    def test_guard_preserves_preexisting_crlf_edits(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "snapshot.json"
            init_repo(repo, {"app.txt": "base\n"})
            (repo / "app.txt").write_bytes("old 中文\r\n".encode("utf-8"))
            self._snapshot(repo, snapshot_path)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main([
                    "guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                    "--format", "json",
                ])
            self.assertEqual(exit_code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["status"], "empty")
            self.assertEqual(payload["facts"]["changed_files"], [])

    @unittest.skipIf(os.name == "nt", "Windows cannot represent these filenames")
    def test_guard_preserves_distinct_paths_containing_carriage_returns(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "snapshot.json"
            cr, lf, crlf = "name\r.txt", "name\n.txt", "name\r\n.txt"
            init_repo(repo, {cr: "base CR\n", lf: "base LF\n", crlf: "base CRLF\n"})
            dirty = "prior\r.txt"
            new = "new\r.txt"
            (repo / dirty).write_text("prior edit\n", encoding="utf-8")
            self._snapshot(repo, snapshot_path)

            (repo / cr).write_text("changed CR\n", encoding="utf-8")
            (repo / crlf).unlink()
            (repo / new).write_text("new file\n", encoding="utf-8")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = main([
                    "guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                    "--format", "json",
                ])
            self.assertEqual(exit_code, 0, stdout.getvalue())
            facts = json.loads(stdout.getvalue())["facts"]
            self.assertEqual(facts["changed_files"], sorted([cr, crlf, new]))
            self.assertEqual(facts["statuses"], {cr: "M", crlf: "D", new: "A"})
            self.assertEqual(facts["line_stats"], {
                cr: {"added": 1, "deleted": 1},
                crlf: {"added": 0, "deleted": 1},
                new: {"added": 1, "deleted": 0},
            })

    def test_no_task_change_is_empty_not_pass(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "task-snapshot.json"
            init_repo(repo, {"app.py": "VALUE = 1\n"})
            self._snapshot(repo, snapshot_path)
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main([
                    "guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                    "--format", "json",
                ])

            self.assertEqual(exit_code, 0)
            self.assertEqual(json.loads(stdout.getvalue())["status"], "empty")

    def test_explicit_protected_path_violation_uses_exit_code_three(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "task-snapshot.json"
            init_repo(repo, {"pyproject.toml": "[project]\nname='demo'\n"})
            self._snapshot(repo, snapshot_path)
            (repo / "pyproject.toml").write_text(
                "[project]\nname='changed'\n", encoding="utf-8"
            )
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main([
                    "guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                    "--protect", "pyproject.toml", "--format", "json",
                ])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(exit_code, 3)
            self.assertEqual(payload["status"], "constraint_violation")

    def test_malformed_snapshot_is_a_structured_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            snapshot_path = Path(raw) / "broken.json"
            init_repo(repo, {"app.py": "VALUE = 1\n"})
            snapshot_path.write_text("not json", encoding="utf-8")
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                exit_code = main([
                    "guard", "--repo", str(repo), "--snapshot", str(snapshot_path),
                    "--format", "json",
                ])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(exit_code, 1)
            self.assertEqual(payload["schema_version"], 2)
            self.assertEqual(payload["status"], "error")
            self.assertTrue(payload["error"])


if __name__ == "__main__":
    unittest.main()
