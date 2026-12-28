"""Explicit argument arrays preserve the caller's empty argument slots."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from patch_tournament.config import ConfigError, load_config
from tests.helpers import init_repo
from tests.test_config import VALID_CONFIG


class CommandArgumentsTests(unittest.TestCase):
    def test_command_arrays_retain_empty_operands_for_both_roles(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "repo").mkdir()
            (root / "issue.md").write_text("fixture", encoding="utf-8")
            config_path = root / "tournament.toml"
            for value in ("", " x ", "Unicode 日本語", "  ", "--flag"):
                for role, original, args in (
                    ("candidate", '["python3", "agent.py"]', ["python3", "agent.py", value, "last"]),
                    ("check", '["python3", "-m", "unittest"]', ["python3", "-m", "unittest", "first", value]),
                ):
                    with self.subTest(role=role, value=value):
                        text = VALID_CONFIG.replace(original, json.dumps(args, ensure_ascii=False))
                        config_path.write_text(text, encoding="utf-8")
                        config = load_config(config_path)
                        actual = config.candidates.command if role == "candidate" else config.checks[0].command
                        self.assertEqual(actual, tuple(args))

    def test_invalid_executable_and_non_string_operands_remain_invalid(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "repo").mkdir()
            (root / "issue.md").write_text("fixture", encoding="utf-8")
            config_path = root / "tournament.toml"
            for original in ('["python3", "agent.py"]', '["python3", "-m", "unittest"]'):
                for invalid in ('[]', '[""]', '["", "operand"]', '[1, "operand"]',
                                '["python3", 1]', '["python3", true]', '"python3"'):
                    with self.subTest(original=original, invalid=invalid):
                        config_path.write_text(VALID_CONFIG.replace(original, invalid), encoding="utf-8")
                        with self.assertRaisesRegex(ConfigError, "array of arguments"):
                            load_config(config_path)

    def test_cli_delivers_empty_and_nonempty_operands_unchanged(self):
        # Trusted local fixtures exercise empty arguments at either or both
        # command roles, with exact output parity to a valid nonempty control.
        reference_patch = None
        text = "text with spaces"
        for candidate_operand, check_operand in ((text, text), ("", text), (text, ""), ("", "")):
            with tempfile.TemporaryDirectory() as raw, self.subTest(
                candidate_operand=candidate_operand, check_operand=check_operand
            ):
                root = Path(raw)
                repo = root / "repo"
                candidate_args = ["first", candidate_operand, "last", candidate_operand]
                check_args = ["first", check_operand, "last", check_operand]
                init_repo(repo, {
                    "value.py": "VALUE = 1\n",
                    "agent.py": (
                        "import sys\nfrom pathlib import Path\n"
                        f"assert sys.argv[1:] == {candidate_args!r}\n"
                        "Path('value.py').write_text('VALUE = 2\\n', encoding='utf-8')\n"
                    ),
                    "check.py": (
                        "import sys\nfrom value import VALUE\n"
                        # Distinct exit code in baseline confirms argument parsing
                        # succeeds; candidate succeeds only with exactly these args.
                        f"if sys.argv[1:] != {check_args!r}: raise SystemExit(19)\n"
                        "raise SystemExit(0 if VALUE == 2 else 1)\n"
                    ),
                })
                (root / "issue.md").write_text("Change VALUE to two.\n", encoding="utf-8")
                candidate = json.dumps([sys.executable, "agent.py", *candidate_args])
                check = json.dumps([sys.executable, "-B", "check.py", *check_args])
                config_path = root / "tournament.toml"
                config_path.write_text(
                    VALID_CONFIG.replace('["python3", "agent.py"]', candidate)
                    .replace('["python3", "-m", "unittest"]', check)
                    .replace("count = 3", "count = 1")
                    .replace("concurrency = 2", "concurrency = 1")
                    .replace("test_regression.py", "check.py"),
                    encoding="utf-8",
                )
                output = root / "output"
                project = Path(__file__).resolve().parents[1]
                result = subprocess.run(
                    [sys.executable, "-m", "patch_tournament", "run", "--config",
                     str(config_path), "--output", str(output)],
                    cwd=project, env={**os.environ, "PYTHONPATH": str(project / "src")},
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("winner=c01", result.stdout)
                report = json.loads((output / "report.json").read_text(encoding="utf-8"))
                candidate_report = report["candidates"]["c01"]
                self.assertEqual(report["status"], "winner")
                self.assertEqual(candidate_report["generation"]["returncode"], 0)
                self.assertEqual(candidate_report["checks"][0]["result"]["returncode"], 0)
                self.assertEqual(candidate_report["changed_files"], ["value.py"])
                self.assertEqual((repo / "value.py").read_text(encoding="utf-8"), "VALUE = 1\n")
                patch_bytes = (output / "winner.patch").read_bytes()
                if reference_patch is None:
                    reference_patch = patch_bytes
                else:
                    self.assertEqual(patch_bytes, reference_patch)


if __name__ == "__main__":
    unittest.main()
