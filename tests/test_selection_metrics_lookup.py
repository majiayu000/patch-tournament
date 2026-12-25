"""One line-stat lookup per unique changed path."""
import unittest
from collections import Counter

from patch_tournament.selection import inspect_metrics


class CountedStats(dict):
    def __init__(self, values):
        super().__init__(values)
        self.lookups = Counter()

    def get(self, key, default=None):
        self.lookups[key] += 1
        return super().get(key, default)


class SelectionMetricsLookupTests(unittest.TestCase):
    def test_each_path_contributes_once_to_both_line_totals(self):
        paths = ["src/a.py", "src/b.bin", "src/a.py", "tests/test_a.py",
                 "sub/package.json", "unknown.txt", "tests/package.json"]
        stats = CountedStats({
            "src/a.py": {"added": 3, "deleted": 4},
            "src/b.bin": {"added": None, "deleted": None},
            "tests/test_a.py": {"added": 8, "deleted": 1},
            "sub/package.json": {"added": 0, "deleted": 2},
            "tests/package.json": {"added": 1, "deleted": 0},
        })
        metrics = inspect_metrics(paths, stats, test_globs=("tests/**",),
                                  dependency_manifests=("package.json",))
        self.assertEqual(metrics.production_files, ("src/a.py", "src/b.bin", "unknown.txt"))
        self.assertEqual(metrics.dependency_manifest_files, ("sub/package.json", "tests/package.json"))
        self.assertEqual(metrics.test_files, ("tests/package.json", "tests/test_a.py"))
        self.assertEqual(metrics.production_changed_lines, 2_000_007)
        self.assertEqual(metrics.total_changed_lines, 2_000_019)
        self.assertEqual(stats.lookups, Counter(dict.fromkeys(set(paths), 1)))
