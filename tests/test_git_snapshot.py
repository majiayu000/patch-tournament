from __future__ import annotations

import os
import hashlib
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from patch_tournament.git_snapshot import (
    capture_inspection,
    create_snapshot,
    escaping_symlinks,
    link_target_escapes,
)
from tests.helpers import init_repo, run


class GitSnapshotTests(unittest.TestCase):
    def test_link_target_escapes_matches_snapshot_policy(self) -> None:
        self.assertTrue(link_target_escapes("evil", "/tmp/outside"))
        self.assertTrue(link_target_escapes("evil", "../outside"))
        self.assertTrue(link_target_escapes("nested/evil", "../../outside"))
        self.assertFalse(link_target_escapes("evil", "sibling.txt"))
        self.assertFalse(link_target_escapes("nested/evil", "../sibling.txt"))

    def test_link_target_escapes_rejects_nul_targets(self) -> None:
        for target in ("..\x00/etc/passwd", "/\x00inside", "value.py\x00suffix", "\x00inside"):
            for value in (target, target.encode()):
                with self.subTest(target=value):
                    self.assertTrue(link_target_escapes("evil", value))

    def test_escaping_symlinks_detects_workspace_links(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "ok").symlink_to("value.py")
            (workspace / "escape").symlink_to("../outside")
            (workspace / "abs").symlink_to("/tmp/patch-tournament-evil-target")
            (workspace / "value.py").write_text("VALUE = 2\n", encoding="utf-8")

            found = escaping_symlinks(workspace, ("ok", "escape", "abs", "value.py", "missing"))

            self.assertEqual(found, ("escape", "abs"))

    def test_escaping_symlinks_uses_index_blob_not_worktree_readlink(self) -> None:
        """Staged escaping links stay detectable under --assume-unchanged worktree swaps."""
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            init_repo(source, {"value.py": "VALUE = 1\n"})
            workspace = root / "workspace"
            create_snapshot(source, "HEAD", workspace)

            (workspace / "value.py").write_text("VALUE = 2\n", encoding="utf-8")
            (workspace / "evil").symlink_to("/tmp/patch-tournament-evil-target")
            self.assertEqual(run(["git", "add", "value.py", "evil"], workspace).returncode, 0)
            (workspace / "evil").unlink()
            (workspace / "evil").symlink_to("value.py")
            self.assertEqual(
                run(["git", "update-index", "--assume-unchanged", "evil"], workspace).returncode, 0
            )

            inspection = capture_inspection(workspace)
            found = escaping_symlinks(workspace, inspection.changed_files)

            self.assertIn("evil", inspection.changed_files)
            self.assertIn("/tmp/patch-tournament-evil-target", inspection.patch)
            self.assertEqual(found, ("evil",))

    def test_snapshot_preserves_blobs_modes_links_and_ignored_tracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            init_repo(source, {
                ".gitattributes": "hidden.txt export-ignore\nversion.txt export-subst\n",
                "hidden.txt": "keep\n", "version.txt": "$Format:%H$\n",
                "run.sh": "#!/bin/sh\nexit 0\n",
            })
            (source / ".gitignore").write_text("hidden.txt\n")
            (source / "binary.dat").write_bytes(b"\x00\xff\x01")
            (source / "run.sh").chmod(0o755)
            (source / "link").symlink_to("hidden.txt")
            self.assertEqual(run(["git", "add", "-A"], source).returncode, 0)
            self.assertEqual(run(["git", "commit", "-m", "fixture"], source).returncode, 0)
            destination = root / "snapshot"
            create_snapshot(source, "HEAD", destination)
            self.assertEqual((destination / "hidden.txt").read_text(), "keep\n")
            self.assertEqual((destination / "version.txt").read_text(), "$Format:%H$\n")
            self.assertEqual((destination / "binary.dat").read_bytes(), b"\x00\xff\x01")
            self.assertTrue((destination / "run.sh").stat().st_mode & 0o111)
            self.assertTrue((destination / "link").is_symlink())
            self.assertIn("hidden.txt", run(["git", "ls-files"], destination).stdout)
            self.assertEqual(capture_inspection(destination).changed_files, ())

    def test_snapshot_streams_chunk_boundaries_with_exact_tree_and_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            init_repo(source, {"empty.txt": "", "notes.txt": "baseline\n"})
            chunk = 1024 * 1024
            for i, size in enumerate((chunk - 1, chunk, chunk + 1, 2 * chunk + 17)):
                content = (bytes([0, i, 255, 42]) * (size // 4 + 1))[:size]
                (source / f"asset-{i}").write_bytes(content)
            self.assertEqual(run(["git", "add", "-A"], source).returncode, 0)
            self.assertEqual(run(["git", "commit", "-m", "chunk fixtures"], source).returncode, 0)
            destination = root / "snapshot"
            create_snapshot(source, "HEAD", destination)
            self.assertEqual(run(["git", "rev-parse", "HEAD^{tree}"], source).stdout,
                             run(["git", "rev-parse", "HEAD^{tree}"], destination).stdout)
            for i in range(4):
                name = f"asset-{i}"
                self.assertEqual(hashlib.sha256((source / name).read_bytes()).digest(),
                                 hashlib.sha256((destination / name).read_bytes()).digest())
            self.assertEqual((destination / "empty.txt").read_bytes(), b"")
            self.assertEqual(capture_inspection(destination).changed_files, ())

    @unittest.skipIf(os.name == "nt", "Windows cannot represent these filenames")
    def test_snapshot_and_inspection_preserve_carriage_return_path_names(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            names = ["name\r.txt", "name\n.txt", "name\r\n.txt"]
            init_repo(source, {name: f"content {i}\n" for i, name in enumerate(names)})
            destination = root / "snapshot"
            create_snapshot(source, "HEAD", destination)
            for i, name in enumerate(names):
                with self.subTest(name=name):
                    self.assertEqual((destination / name).read_text(), f"content {i}\n")
            for name in names:
                (destination / name).write_text("edited\n")
            inspection = capture_inspection(destination)
            self.assertEqual(inspection.changed_files, tuple(sorted(names)))
            self.assertEqual(inspection.line_stats, {
                name: {"added": 1, "deleted": 1} for name in names
            })

    def test_snapshot_rejects_links_outside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            init_repo(source, {"app.py": "VALUE = 1\n"})
            (source / "escape").symlink_to("../outside")
            self.assertEqual(run(["git", "add", "escape"], source).returncode, 0)
            self.assertEqual(run(["git", "commit", "-m", "link"], source).returncode, 0)
            with self.assertRaisesRegex(RuntimeError, "link escapes"):
                create_snapshot(source, "HEAD", root / "snapshot")

    def test_snapshot_ignores_inherited_commit_signing(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            init_repo(source, {"app.py": "VALUE = 1\n"})
            global_config = root / "gitconfig"
            global_config.write_text(
                "[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = /bin/false\n",
                encoding="utf-8",
            )

            with patch.dict("os.environ", {"GIT_CONFIG_GLOBAL": str(global_config)}):
                snapshot_head = create_snapshot(source, "HEAD", root / "snapshot")

            self.assertTrue(snapshot_head)

    def test_snapshot_supports_a_committed_empty_tree(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            source.mkdir()
            run(["git", "init", "--quiet"], source)
            run(["git", "config", "user.name", "Patch Tournament Tests"], source)
            run(["git", "config", "user.email", "tests@example.invalid"], source)
            result = run(
                ["git", "commit", "--allow-empty", "--quiet", "-m", "baseline"],
                source,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            snapshot = root / "snapshot"
            snapshot_head = create_snapshot(source, "HEAD", snapshot)

            self.assertTrue(snapshot_head)
            self.assertEqual(run(["git", "ls-files"], snapshot).stdout, "")

    def test_snapshot_and_diff_include_committed_and_untracked_changes(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "source"
            baseline = init_repo(source, {"app.py": "VALUE = 1\n"})
            snapshot = root / "snapshot"

            snapshot_head = create_snapshot(source, "HEAD", snapshot)
            (snapshot / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            run(["git", "add", "app.py"], snapshot)
            run(["git", "commit", "--quiet", "-m", "agent committed"], snapshot)
            (snapshot / "new.py").write_text("NEW = True\n", encoding="utf-8")

            inspection = capture_inspection(snapshot)

            self.assertNotEqual(snapshot_head, baseline)
            self.assertEqual(inspection.changed_files, ("app.py", "new.py"))
            self.assertIn("diff --git a/app.py b/app.py", inspection.patch)
            self.assertIn("diff --git a/new.py b/new.py", inspection.patch)
            self.assertEqual((source / "app.py").read_text(), "VALUE = 1\n")


if __name__ == "__main__":
    unittest.main()
