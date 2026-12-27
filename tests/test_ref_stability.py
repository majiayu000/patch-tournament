"""A tournament compares candidates against one exact source revision."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import init_repo


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


class RefStabilityTests(unittest.TestCase):
    def run_case(self, move_during: str | None, ref_kind: str = 'branch') -> tuple[dict, bytes]:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repo = root / "repo"
            coordination = (
                "import sys, time\n"
                "from pathlib import Path\n"
                "def synchronize(phase):\n"
                "    trigger, ready, release = sys.argv[1:]\n"
                "    if trigger != phase:\n"
                "        return\n"
                "    ready, release = Path(ready), Path(release)\n"
                "    ready.touch()\n"
                "    deadline = time.monotonic() + 15\n"
                "    while not release.exists():\n"
                "        if time.monotonic() > deadline:\n"
                "            raise RuntimeError('test synchronization timed out')\n"
                "        time.sleep(0.02)\n"
            )
            base = init_repo(repo, {
                "value.py": "VALUE = 1\n",
                "coordinate.py": coordination,
                "check.py": (
                    "from coordinate import synchronize\n"
                    "from value import VALUE\n"
                    "if VALUE == 1:\n"
                    "    synchronize('baseline')\n"
                    "assert VALUE == 2\n"
                ),
                "agent.py": (
                    "from coordinate import synchronize\n"
                    "from value import VALUE\n"
                    "from pathlib import Path\n"
                    "synchronize('candidate')\n"
                    "if VALUE == 1:\n"
                    "    Path('value.py').write_text('VALUE = 2\\n')\n"
                ),
            })
            # Make a successor commit before launching the CLI. Move only a
            # separate non-checked-out branch, as a concurrent fetch might.
            (repo / "value.py").write_text("VALUE = 3\n")
            git(repo, "add", "value.py")
            git(repo, "commit", "--quiet", "-m", "concurrent upstream change")
            future = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "--quiet", "--detach", base)
            ref = "refs/heads/tournament-base"
            git(repo, "update-ref", ref, base)
            configured_ref = {
                "branch": ref,
                "commit": base,
                "tree": git(repo, "rev-parse", f"{base}^{{tree}}"),
            }[ref_kind]

            (root / "issue.md").write_text("Set VALUE to 2.\n")
            config = root / "tournament.toml"
            ready, release = root / "ready", root / "release"
            suffix = [move_during or "none", str(ready), str(release)]
            config.write_text(f'''version=1
[project]
repo="repo"
ref={json.dumps(configured_ref)}
[[sources]]
kind="issue"
path="issue.md"
visible=true
[candidates]
adapter="command"
command={json.dumps([sys.executable, "-B", "agent.py", *suffix])}
count=1
concurrency=1
timeout_seconds=25
[[checks]]
id="regression"
kind="reproduction"
command={json.dumps([sys.executable, "-B", "check.py", *suffix])}
evidence_paths=["check.py", "coordinate.py"]
baseline="fail"
timeout_seconds=25
[safety]
report_only=true
''')
            output = root / "output"
            src = str(Path(__file__).resolve().parents[1] / "src")
            env = {**os.environ, "PYTHONPATH": src, "PYTHONDONTWRITEBYTECODE": "1"}
            process = subprocess.Popen(
                [sys.executable, "-m", "patch_tournament", "run",
                 "--config", str(config), "--output", str(output)],
                cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                if move_during:
                    deadline = time.monotonic() + 15
                    while not ready.exists():
                        self.assertIsNone(process.poll(), "CLI exited before synchronization")
                        self.assertLess(time.monotonic(), deadline, "CLI did not reach synchronization")
                        time.sleep(0.02)
                    git(repo, "update-ref", ref, future, base)
                    release.touch()
                stdout, stderr = process.communicate(timeout=40)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

            self.assertEqual(git(repo, "rev-parse", ref), future if move_during else base)
            self.assertEqual(git(repo, "rev-parse", "HEAD"), base)
            self.assertEqual((repo / "value.py").read_text(), "VALUE = 1\n")
            report = json.loads((output / "report.json").read_text())
            self.assertEqual(process.returncode, 0, (stdout, stderr, report))
            self.assertEqual(report["winner_id"], "c01")
            self.assertEqual(report["candidates"]["c01"]["changed_files"], ["value.py"])
            # Ignore wall-clock durations, not statuses or exact output.
            candidate = report["candidates"]["c01"]
            candidate["generation"].pop("duration_seconds")
            for check in candidate["checks"]:
                check["result"].pop("duration_seconds")
            return report, (output / "winner.patch").read_bytes()

    def test_concurrent_ref_update_does_not_change_tournament_revision(self) -> None:
        control = self.run_case(None)
        for ref_kind in ("commit", "tree"):
            with self.subTest(ref_kind=ref_kind):
                self.assertEqual(self.run_case(None, ref_kind), control)
        for phase in ("baseline", "candidate"):
            with self.subTest(phase=phase):
                self.assertEqual(self.run_case(phase), control)


if __name__ == "__main__":
    unittest.main()
