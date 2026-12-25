from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Mapping, Sequence


@dataclass(frozen=True)
class PatchMetrics:
    dependency_manifest_count: int
    dependency_manifest_files: tuple[str, ...]
    production_file_count: int
    production_files: tuple[str, ...]
    production_changed_lines: int
    test_files: tuple[str, ...]
    total_file_count: int
    total_changed_lines: int


@dataclass(frozen=True)
class CandidateEvaluation:
    candidate_id: str
    correct: bool
    failures: tuple[str, ...]
    metrics: PatchMetrics


@dataclass(frozen=True)
class SelectionResult:
    status: str
    winner_id: str | None
    eligible_count: int
    ranked: tuple[CandidateEvaluation, ...]


def _matches(path: str, posix: PurePosixPath, patterns: Sequence[str]) -> bool:
    return any(posix.match(pattern) or fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def inspect_metrics(
    changed_files: Sequence[str],
    line_stats: Mapping[str, Mapping[str, int | None]],
    *,
    test_globs: Sequence[str],
    dependency_manifests: Sequence[str],
) -> PatchMetrics:
    files = tuple(sorted(set(changed_files)))
    manifests = set(dependency_manifests)
    dependencies: list[str] = []
    tests: list[str] = []
    production: list[str] = []
    production_lines = 0
    total_lines = 0

    def changed_lines(path: str) -> int:
        stats = line_stats.get(path, {})
        added, deleted = stats.get("added", 0), stats.get("deleted", 0)
        return (added if isinstance(added, int) else 1_000_000) + (
            deleted if isinstance(deleted, int) else 1_000_000
        )

    for path in files:
        posix = PurePosixPath(path)
        dependency = path in manifests or posix.name in manifests
        test = _matches(path, posix, test_globs)
        lines = changed_lines(path)
        total_lines += lines
        if dependency:
            dependencies.append(path)
        if test:
            tests.append(path)
        if not dependency and not test:
            production.append(path)
            production_lines += lines

    return PatchMetrics(
        dependency_manifest_count=len(dependencies),
        dependency_manifest_files=tuple(dependencies),
        production_file_count=len(production),
        production_files=tuple(production),
        production_changed_lines=production_lines,
        test_files=tuple(tests),
        total_file_count=len(files),
        total_changed_lines=total_lines,
    )


def _rank(item: CandidateEvaluation) -> tuple[int, int, int, int, int, str]:
    metric = item.metrics
    return (
        metric.dependency_manifest_count,
        metric.production_file_count,
        metric.production_changed_lines,
        metric.total_file_count,
        metric.total_changed_lines,
        item.candidate_id,
    )


def select_winner(evaluations: Sequence[CandidateEvaluation]) -> SelectionResult:
    eligible = sorted((item for item in evaluations if item.correct), key=_rank)
    ineligible = sorted(
        (item for item in evaluations if not item.correct), key=lambda item: item.candidate_id
    )
    ranked = tuple(eligible + ineligible)
    if not eligible:
        return SelectionResult("no_winner", None, 0, ranked)
    return SelectionResult("winner", eligible[0].candidate_id, len(eligible), ranked)
