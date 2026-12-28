from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import init_repo


class ReportMarkdownTests(unittest.TestCase):
    def test_failure_labels_stay_in_one_table_cell_without_changing_json(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repo = root / "repo"
            init_repo(repo, {
                "value.py": "VALUE = 1\n",
                "agent.py": (
                    "from pathlib import Path\n"
                    "Path('value.py').write_text('VALUE = 2\\n', encoding='utf-8')\n"
                ),
                "test_value.py": "from value import VALUE\nassert VALUE == 3\n",
            })
            (root / "issue.md").write_text("Make VALUE equal three.\n", encoding="utf-8")
            config = root / "tournament.toml"
            labels = ["plain", "api | cli", "one\r\ntwo\nthree\rfour", r"a\|b", "résumé"]
            exe = json.dumps(sys.executable)
            checks = "".join(
                f'[[checks]]\nid={json.dumps(label, ensure_ascii=False)}\n'
                f'kind="reproduction"\ncommand=[{exe}, "-B", "test_value.py"]\n'
                'evidence_paths=["test_value.py"]\nbaseline="fail"\ntimeout_seconds=20\n'
                for label in labels
            )
            config.write_text(
                'version=1\n[project]\nrepo="repo"\nref="HEAD"\n'
                '[[sources]]\nkind="issue"\npath="issue.md"\nvisible=true\n'
                f'[candidates]\nadapter="command"\ncommand=[{exe}, "agent.py"]\n'
                'count=1\nconcurrency=1\ntimeout_seconds=20\n'
                + checks + '[safety]\nreport_only=true\n',
                encoding="utf-8",
            )
            output = root / "output"
            result = subprocess.run(
                [sys.executable, "-m", "patch_tournament", "run",
                 "--config", str(config), "--output", str(output)],
                env=os.environ.copy(), capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["candidates"]["c01"]["failures"],
                             [f"check:{label}:failed" for label in labels])
            rows = (output / "report.md").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(rows), 9)
            self.assertEqual(rows[-1],
                             r"| c01 | ineligible | 1 | 2 | check:plain:failed, "
                             r"check:api \| cli:failed, check:one two three four:failed, "
                             r"check:a\\\|b:failed, check:résumé:failed |")
            self.assertEqual((repo / "value.py").read_text(encoding="utf-8"), "VALUE = 1\n")


if __name__ == "__main__":
    unittest.main()
