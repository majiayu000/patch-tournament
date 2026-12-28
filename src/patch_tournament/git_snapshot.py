from __future__ import annotations

import json
import os
import posixpath
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from pathlib import PurePosixPath


BASELINE_REF = "refs/patch-tournament/baseline"


def link_target_escapes(path: str, target: str | bytes) -> bool:
    """Return True if a symlink target is invalid or escapes the workspace root."""
    target = os.fsdecode(target) if isinstance(target, bytes) else target
    # Git can store NUL bytes, but git apply creates only the target's prefix.
    if "\0" in target:
        return True
    link = PurePosixPath(target)
    resolved = posixpath.normpath(str(PurePosixPath(path).parent / link))
    return link.is_absolute() or resolved == ".." or resolved.startswith("../")


def _index_symlink_target(workspace: Path, path: str) -> str | None:
    """Return a non-empty symlink target from the Git index for ``path``, if any.

    Intent-to-add (``git add -N``) records mode ``120000`` with an empty blob; those
    are ignored so callers can fall back to the worktree/patch content.
    """
    try:
        staged = _git(["ls-files", "--stage", "--", path], workspace).stdout.strip()
    except RuntimeError:
        return None
    if not staged:
        return None
    metadata, _staged_path = staged.splitlines()[0].split("\t", 1)
    mode, object_id, _stage = metadata.split()
    if mode != "120000":
        return None
    content = _git(["cat-file", "blob", object_id], workspace, text=False).stdout
    if not content:
        return None
    return os.fsdecode(content)


def escaping_symlinks(workspace: Path, changed_files: Sequence[str]) -> tuple[str, ...]:
    """Return changed paths that are symlinks whose targets escape ``workspace``.

    Prefer the symlink blob stored in the Git index (what ``capture_inspection`` /
    ``winner.patch`` emit) over ``os.readlink`` on the worktree. Staging an escaping
    link, replacing the worktree entry with a safe target, and marking
    ``--assume-unchanged`` must still be detected.
    """
    workspace = workspace.resolve()
    escapes: list[str] = []
    for path in changed_files:
        target = _index_symlink_target(workspace, path)
        if target is None:
            entry = workspace / path
            if not entry.is_symlink():
                continue
            target = os.readlink(entry)
        if link_target_escapes(path, target):
            escapes.append(path)
    return tuple(escapes)


@dataclass(frozen=True)
class GitInspection:
    changed_files: tuple[str, ...]
    line_stats: dict[str, dict[str, int | None]]
    patch: str
    statuses: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class WorktreeSnapshot:
    repository: str
    base_commit: str
    inspection: GitInspection


SNAPSHOT_SCHEMA_VERSION = 2


def _git(
    args: list[str], cwd: Path, *, text: bool = True, input: bytes | None = None
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=text, input=input, check=False
    )
    if result.returncode != 0:
        stderr = result.stderr if text else result.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {stderr.strip()}")
    return result


def _git_z(args: list[str], cwd: Path) -> str:
    # NUL-delimited Git pathnames are data, not physical text lines. Preserve
    # literal CR and CRLF in paths rather than translating them to LF.
    return _git(args, cwd, text=False).stdout.decode("utf-8")


def repository_root_from_output(output: bytes) -> Path:
    """Decode the single Git pathname, removing only its final LF delimiter."""
    return Path(os.fsdecode(output.removesuffix(b"\n"))).resolve()


def resolve_snapshot_tree(source: Path, ref: str) -> str:
    """Resolve a revision once to the immutable tree used for snapshots."""
    return _git(
        ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{tree}}"], source
    ).stdout.strip()


def create_snapshot(source: Path, ref: str, destination: Path) -> str:
    source, destination = source.resolve(), destination.resolve()
    if destination.exists():
        raise FileExistsError(f"snapshot destination already exists: {destination}")
    destination.mkdir(parents=True)
    entries = []
    for record in _git_z(["ls-tree", "-r", "-z", ref], source).split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        mode, kind, object_id = metadata.split()
        _validate_relative_path(path)
        if kind != "blob" or mode not in {"100644", "100755", "120000"}:
            raise RuntimeError(f"unsupported Git entry in snapshot: {path} ({mode})")
        entries.append((mode, path, object_id))
    # Read committed blobs directly: archive attributes must not omit or rewrite files.
    if entries:
        _materialize_blobs(source, destination, entries)
    _git(["init", "--quiet"], destination)
    _git(["config", "user.name", "Patch Tournament"], destination)
    _git(["config", "user.email", "patch-tournament@example.invalid"], destination)
    _git(["add", "--force", "-A"], destination)
    _git(
        [
            "commit", "--no-gpg-sign", "--allow-empty", "--quiet", "-m",
            "patch-tournament baseline",
        ],
        destination,
    )
    head = _git(["rev-parse", "HEAD"], destination).stdout.strip()
    _git(["update-ref", BASELINE_REF, head], destination)
    return head


def _materialize_blobs(
    source: Path, destination: Path, entries: list[tuple[str, str, str]]
) -> None:
    # A single batch preserves the committed-blob semantics without retaining
    # an entire repository's contents or issuing a Git process per file.
    # Spool requests and diagnostics separately so neither pipe can deadlock
    # while the parent is consuming the object stream.
    with tempfile.TemporaryFile() as requests, tempfile.TemporaryFile() as errors:
        for _, _, object_id in entries:
            requests.write(f"{object_id}\n".encode("ascii"))
        requests.seek(0)
        with subprocess.Popen(
            ["git", "cat-file", "--batch"], cwd=source, stdin=requests,
            stdout=subprocess.PIPE, stderr=errors,
        ) as process:
            objects = process.stdout
            assert objects is not None
            try:
                for mode, path, object_id in entries:
                    header = objects.readline().decode("ascii").split()
                    if len(header) != 3 or header[:2] != [object_id, "blob"]:
                        raise RuntimeError(f"unexpected Git object for snapshot: {path}")
                    size = int(header[2])
                    target_path = destination / path
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    if mode == "120000":
                        content = objects.read(size)
                        if len(content) != size or objects.read(1) != b"\n":
                            raise RuntimeError(f"truncated Git blob for snapshot: {path}")
                        if link_target_escapes(path, content):
                            raise RuntimeError(f"Git link escapes snapshot: {path}")
                        target_path.symlink_to(os.fsdecode(content))
                    else:
                        remaining = size
                        with target_path.open("wb") as output:
                            while remaining:
                                chunk = objects.read(min(remaining, 1024 * 1024))
                                if not chunk:
                                    raise RuntimeError(f"truncated Git blob for snapshot: {path}")
                                output.write(chunk)
                                remaining -= len(chunk)
                        if objects.read(1) != b"\n":
                            raise RuntimeError(f"truncated Git blob for snapshot: {path}")
                        target_path.chmod(int(mode, 8) & 0o777)
            finally:
                # If materialization fails, close the reader before waiting
                # for Git so a blocked producer can terminate.
                objects.close()
            if process.wait() != 0:
                errors.seek(0)
                detail = errors.read().decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"git cat-file --batch failed in {source}: {detail}")


def capture_inspection(workspace: Path) -> GitInspection:
    workspace = workspace.resolve()
    _git(["add", "-N", "--all"], workspace)
    names = _git_z(
        ["diff", "--no-renames", "--name-only", "-z", BASELINE_REF, "--"], workspace
    ).split("\0")
    changed_files = tuple(sorted(line for line in names if line))
    stats = _parse_numstat_z(
        _git_z(["diff", "--no-renames", "--numstat", "-z", BASELINE_REF, "--"], workspace)
    )
    # Git text hunks can contain non-UTF-8 bytes and original CRLF endings.
    # Preserve them losslessly through the snapshot JSON and patch application.
    patch = _git(
        ["diff", "--no-renames", "--binary", "--full-index", BASELINE_REF, "--"],
        workspace, text=False,
    ).stdout.decode("utf-8", errors="surrogateescape")
    return GitInspection(changed_files, stats, patch)


def _numstat_counts(added_raw: str, deleted_raw: str) -> dict[str, int | None]:
    return {
        "added": int(added_raw) if added_raw.isdigit() else None,
        "deleted": int(deleted_raw) if deleted_raw.isdigit() else None,
    }


def _parse_numstat_z(output: str) -> dict[str, dict[str, int | None]]:
    stats: dict[str, dict[str, int | None]] = {}
    for record in (record for record in output.split("\0") if record):
        added_raw, deleted_raw, path = record.split("\t", maxsplit=2)
        stats[path] = _numstat_counts(added_raw, deleted_raw)
    return stats


def _untracked_diff(workspace: Path, path: str, *, numstat: bool = False) -> str:
    args = ["git", "diff", "--no-index", "--no-renames"]
    args.extend(["--numstat"] if numstat else ["--binary", "--full-index"])
    args.extend(["--", "/dev/null", path])
    result = subprocess.run(
        args, cwd=workspace, capture_output=True, text=numstat, check=False
    )
    if result.returncode not in {0, 1}:
        stderr = result.stderr if numstat else result.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"git diff for untracked file {path} failed: {stderr.strip()}")
    return result.stdout if numstat else result.stdout.decode("utf-8", errors="surrogateescape")


def capture_worktree_inspection(workspace: Path, base: str) -> GitInspection:
    """Inspect tracked and untracked changes without modifying the Git index."""
    workspace = workspace.resolve()
    statuses: dict[str, str] = {}
    status_output = _git_z(
        ["diff", "--no-renames", "--name-status", "-z", base, "--"], workspace
    )
    status_fields = [field for field in status_output.split("\0") if field]
    if len(status_fields) % 2:
        raise RuntimeError("git returned malformed name-status output")
    for index in range(0, len(status_fields), 2):
        status, path = status_fields[index : index + 2]
        statuses[path] = status

    stats = _parse_numstat_z(
        _git_z(
            ["diff", "--no-renames", "--numstat", "-z", base, "--"], workspace
        )
    )
    patches = [
        _git(
            ["diff", "--no-renames", "--binary", "--full-index", base, "--"],
            workspace, text=False,
        ).stdout.decode("utf-8", errors="surrogateescape")
    ]
    untracked_output = _git_z(
        ["ls-files", "--others", "--exclude-standard", "-z"], workspace
    )
    for path in sorted(path for path in untracked_output.split("\0") if path):
        statuses[path] = "A"
        numstat = _untracked_diff(workspace, path, numstat=True).splitlines()
        if numstat:
            added_raw, deleted_raw, _ = numstat[0].split("\t", maxsplit=2)
            stats[path] = _numstat_counts(added_raw, deleted_raw)
        else:
            stats[path] = {"added": 0, "deleted": 0}
        patches.append(_untracked_diff(workspace, path))

    return GitInspection(tuple(sorted(statuses)), stats, "".join(patches), statuses)


def create_worktree_snapshot(workspace: Path, base: str = "HEAD") -> WorktreeSnapshot:
    """Capture the repository state that exists before an agent starts work."""
    workspace = workspace.resolve()
    repository = repository_root_from_output(
        _git(["rev-parse", "--show-toplevel"], workspace, text=False).stdout
    )
    base_commit = _git(
        ["rev-parse", "--verify", f"{base}^{{commit}}"], repository
    ).stdout.strip()
    return WorktreeSnapshot(
        repository=str(repository),
        base_commit=base_commit,
        inspection=capture_worktree_inspection(repository, base_commit),
    )


def write_worktree_snapshot(snapshot: WorktreeSnapshot, output: Path) -> None:
    payload = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "kind": "worktree_snapshot",
        "repository": snapshot.repository,
        "base_commit": snapshot.base_commit,
        "inspection": {
            "changed_files": list(snapshot.inspection.changed_files),
            "line_stats": snapshot.inspection.line_stats,
            "patch": snapshot.inspection.patch,
            "statuses": snapshot.inspection.statuses,
        },
    }
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with output.open("x", encoding="utf-8") as stream:
        stream.write(serialized)


def read_worktree_snapshot(path: Path) -> WorktreeSnapshot:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid snapshot JSON in {path}: {error.msg}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"invalid snapshot in {path}: root must be an object")
    if payload.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported snapshot schema in {path}: {payload.get('schema_version')!r}"
        )
    if payload.get("kind") != "worktree_snapshot":
        raise ValueError(f"invalid snapshot kind in {path}: {payload.get('kind')!r}")
    repository = payload.get("repository")
    base_commit = payload.get("base_commit")
    raw_inspection = payload.get("inspection")
    if not isinstance(repository, str) or not repository:
        raise ValueError(f"invalid snapshot in {path}: repository must be a string")
    if not isinstance(base_commit, str) or not base_commit:
        raise ValueError(f"invalid snapshot in {path}: base_commit must be a string")
    if not isinstance(raw_inspection, dict):
        raise ValueError(f"invalid snapshot in {path}: inspection must be an object")
    changed_files = raw_inspection.get("changed_files")
    line_stats = raw_inspection.get("line_stats")
    patch = raw_inspection.get("patch")
    statuses = raw_inspection.get("statuses")
    if not isinstance(changed_files, list) or not all(
        isinstance(item, str) for item in changed_files
    ):
        raise ValueError(f"invalid snapshot in {path}: changed_files must be strings")
    if not isinstance(line_stats, dict) or not isinstance(statuses, dict):
        raise ValueError(f"invalid snapshot in {path}: line_stats and statuses must be objects")
    if not isinstance(patch, str):
        raise ValueError(f"invalid snapshot in {path}: patch must be a string")
    for changed_path in changed_files:
        _validate_relative_path(changed_path)
    normalized_stats: dict[str, dict[str, int | None]] = {}
    for changed_path, values in line_stats.items():
        if not isinstance(changed_path, str) or not isinstance(values, dict):
            raise ValueError(f"invalid snapshot in {path}: malformed line_stats")
        added, deleted = values.get("added"), values.get("deleted")
        if not all(value is None or isinstance(value, int) for value in (added, deleted)):
            raise ValueError(f"invalid snapshot in {path}: malformed line count")
        normalized_stats[changed_path] = {"added": added, "deleted": deleted}
    if not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in statuses.items()
    ):
        raise ValueError(f"invalid snapshot in {path}: malformed statuses")
    return WorktreeSnapshot(
        repository=repository,
        base_commit=base_commit,
        inspection=GitInspection(
            changed_files=tuple(changed_files),
            line_stats=normalized_stats,
            patch=patch,
            statuses=dict(statuses),
        ),
    )


def _validate_relative_path(path: str) -> None:
    candidate = PurePosixPath(path)
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.parts:
        raise RuntimeError(f"unsafe path in worktree snapshot: {path!r}")


def _path_state(root: Path, path: Path) -> tuple[str, bool, bytes | str] | None:
    # A Git tree never contains children of a symlink leaf. Inspect
    # ancestors from the root before probing the candidate itself, so a
    # directory-to-link transition cannot compare the link target's files.
    parent = root
    for component in path.relative_to(root).parts[:-1]:
        parent = parent / component
        if parent.is_symlink():
            return None
    if not os.path.lexists(path):
        return None
    if path.is_symlink():
        return ("symlink", False, os.readlink(path))
    # Git reports leaf entries, not directories. A directory at a former
    # file path is therefore absent for that leaf (its children have their
    # own candidates). Detect symlinks first, including links to directories.
    if path.is_dir():
        return None
    if not path.is_file():
        raise RuntimeError(f"unsupported worktree entry: {path}")
    return ("file", bool(path.stat().st_mode & 0o111), path.read_bytes())


def _task_numstat(before: Path | None, after: Path | None) -> dict[str, int | None]:
    # Git's no-index diff can treat a symlink to a directory as a
    # directory instead of its link-target blob. For an added/deleted link,
    # count the target bytes as Git stores them (the missing side is empty).
    if before is None and after is not None and after.is_symlink():
        target = os.fsencode(os.readlink(after))
        return {"added": target.count(b"\n") + int(not target.endswith(b"\n")), "deleted": 0}
    if after is None and before is not None and before.is_symlink():
        target = os.fsencode(os.readlink(before))
        return {"added": 0, "deleted": target.count(b"\n") + int(not target.endswith(b"\n"))}
    before_arg = str(before) if before is not None else "/dev/null"
    after_arg = str(after) if after is not None else "/dev/null"
    result = subprocess.run(
        [
            "git", "diff", "--no-index", "--no-renames", "--numstat", "--",
            before_arg, after_arg,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in {0, 1}:
        raise RuntimeError(
            f"git diff failed while comparing task state: {result.stderr.strip()}"
        )
    if not result.stdout.strip():
        return {"added": 0, "deleted": 0}
    added_raw, deleted_raw, _ = result.stdout.splitlines()[0].split("\t", maxsplit=2)
    return _numstat_counts(added_raw, deleted_raw)


def capture_task_inspection(
    workspace: Path, snapshot: WorktreeSnapshot
) -> GitInspection:
    """Return only changes made after ``snapshot`` was captured."""
    workspace = workspace.resolve()
    repository = repository_root_from_output(
        _git(["rev-parse", "--show-toplevel"], workspace, text=False).stdout
    )
    if repository != Path(snapshot.repository).resolve():
        raise RuntimeError(
            f"snapshot belongs to {snapshot.repository}, not repository {repository}"
        )

    final_inspection = capture_worktree_inspection(repository, snapshot.base_commit)
    candidates = sorted(
        set(snapshot.inspection.changed_files) | set(final_inspection.changed_files)
    )
    for path in candidates:
        _validate_relative_path(path)

    with tempfile.TemporaryDirectory(prefix="patch-tournament-start-") as raw:
        start = Path(raw) / "repository"
        create_snapshot(repository, snapshot.base_commit, start)
        if snapshot.inspection.patch:
            apply_patch_text(start, snapshot.inspection.patch)
        for path, status in snapshot.inspection.statuses.items():
            _validate_relative_path(path)
            entry = start / path
            if status == "A" and not os.path.lexists(entry):
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.touch()

        statuses: dict[str, str] = {}
        stats: dict[str, dict[str, int | None]] = {}
        for path in candidates:
            before = start / path
            after = repository / path
            before_state = _path_state(start, before)
            after_state = _path_state(repository, after)
            if before_state == after_state:
                continue
            if before_state is None:
                statuses[path] = "A"
            elif after_state is None:
                statuses[path] = "D"
            else:
                statuses[path] = "M"
            stats[path] = _task_numstat(
                before if before_state is not None else None,
                after if after_state is not None else None,
            )

    return GitInspection(tuple(statuses), stats, "", statuses)


def apply_patch_text(workspace: Path, patch: str) -> None:
    result = subprocess.run(
        ["git", "apply", "--binary", "--whitespace=nowarn", "-"],
        cwd=workspace,
        input=patch.encode("utf-8", errors="surrogateescape"),
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git apply failed in {workspace}: {stderr}")
