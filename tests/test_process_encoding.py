from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from patch_tournament.process import run_command
from tests.helpers import init_repo


class ProcessEncodingTests(unittest.TestCase):
    def test_completed_commands_keep_status_and_diagnostic_text(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            for payload in (b"ascii\r\n", "中文🙂\r\n".encode(), b"bad\xff\xfe\r\n"):
                for code in (0, 7):
                    with self.subTest(payload=payload, code=code):
                        script = (
                            "import os; "
                            f"os.write(1, {payload!r}); os.write(2, {payload!r}); "
                            f"raise SystemExit({code})"
                        )
                        result = run_command(
                            [sys.executable, "-c", script], Path(raw), timeout_seconds=5
                        )
                        expected = payload.decode("utf-8", errors="replace").replace("\r\n", "\n")
                        self.assertEqual(result.stdout, expected)
                        self.assertEqual(result.stderr, expected)
                        self.assertEqual(result.returncode, code)
                        self.assertEqual(result.status, "passed" if code == 0 else "failed")

    def test_run_cli_writes_report_even_with_non_utf8_diagnostics(self) -> None:
        source = Path(__file__).resolve().parents[1] / "src"
        for payload in (b"clean\n", b"legacy\xff\n"):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                repo = root / "repo"
                init_repo(repo, {
                    "value.py": "VALUE = 1\n",
                    "agent.py": (
                        "import os\nfrom pathlib import Path\n"
                        f"os.write(1, {payload!r})\n"
                        "Path('value.py').write_text('VALUE = 2\\n')\n"
                    ),
                    "check.py": (
                        "import os\nfrom value import VALUE\n"
                        f"os.write(2, {payload!r})\n"
                        "raise SystemExit(0 if VALUE == 2 else 7)\n"
                    ),
                })
                (root / "issue.md").write_text("Make VALUE equal two.\n")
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
id="regression"
kind="reproduction"
command=["python3", "check.py"]
evidence_paths=["check.py"]
baseline="fail"
timeout_seconds=20
[safety]
report_only=true
''')
                output = root / "output"
                cli = subprocess.run(
                    [sys.executable, "-m", "patch_tournament", "run", "--config",
                     str(config), "--output", str(output)],
                    env={**os.environ, "PYTHONPATH": str(source)},
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(cli.returncode, 0, cli.stderr)
                report = json.loads((output / "report.json").read_text())
                self.assertEqual(report["winner_id"], "c01")
                candidate = report["candidates"]["c01"]
                expected = payload.decode("utf-8", errors="replace")
                self.assertEqual(candidate["generation"]["stdout"], expected)
                self.assertEqual(candidate["checks"][0]["result"]["stderr"], expected)
                self.assertEqual(candidate["checks"][0]["result"]["returncode"], 0)
                self.assertEqual((repo / "value.py").read_text(), "VALUE = 1\n")


if __name__ == "__main__":
    unittest.main()
