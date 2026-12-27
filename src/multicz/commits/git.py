# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""Git operations backing commit-history queries.

Resolves the latest tag matching a component's tag prefix, lists the commits
since that tag (or the entire history if no tag exists), and returns parsed
:class:`~multicz.commits.parse.Commit` records via :func:`commits_since` and
:func:`commits_in_range`; :func:`project_commits` is the entry point that
honours the project settings. All subprocess and filesystem I/O lives here.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from packaging.version import InvalidVersion, Version

from .parse import Commit, parse_commit

if TYPE_CHECKING:
    from ..config import ProjectSettings


class GitError(RuntimeError):
    """Raised when a git invocation fails."""


def _run_git(args: list[str], cwd: Path, *, stdin: str | None = None) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            input=stdin,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise GitError(
            f"git {' '.join(args)} failed (exit {exc.returncode}): {exc.stderr.strip()}"
        ) from exc
    return result.stdout


def latest_tag(cwd: Path, prefix: str) -> str | None:
    """Return the highest semver-sorted tag whose name starts with ``prefix``."""
    out = _run_git(["tag", "--list", f"{prefix}*"], cwd)
    versioned: list[tuple[Version, str]] = []
    for line in out.splitlines():
        name = line.strip()
        if not name.startswith(prefix):
            continue
        try:
            versioned.append((Version(name[len(prefix) :]), name))
        except InvalidVersion:
            continue
    if not versioned:
        return None
    versioned.sort(key=lambda pair: pair[0])
    return versioned[-1][1]


def file_at(cwd: Path, rev: str, path: str) -> str | None:
    """Return the content of ``path`` (POSIX, relative to the repository
    root) as it was at ``rev``, or ``None`` when it did not exist there."""
    try:
        return _run_git(["show", f"{rev}:{path}"], cwd)
    except GitError:
        return None


def tags_pointing_at(cwd: Path, rev: str) -> list[str]:
    """Return every tag whose name points at the same commit as ``rev``.

    Used by ``release-notes --tag`` to reconstruct cascade entries from
    sibling tags created in the same chore(release) commit: when a
    release commit bumps api / chart-api / docs in one go, every tag
    lands on the same SHA, and the static config + that sibling list is
    enough to infer "chart-api cascaded from api X.Y.Z" without having
    to rebuild the planner state at the tag's time of writing.

    Always resolves ``rev`` to its underlying commit via ``^{commit}``
    first, so it works regardless of whether ``rev`` is a lightweight
    tag (which already points at the commit) or an annotated tag
    (where ``rev-parse`` returns the tag object's SHA, not the
    commit's). Otherwise ``git tag --points-at`` would only return the
    queried tag itself and the sibling-tag inference would silently
    collapse to a no-op.
    """
    commit_sha = _run_git(["rev-parse", f"{rev}^{{commit}}"], cwd).strip()
    out = _run_git(["tag", "--points-at", commit_sha], cwd)
    return [name.strip() for name in out.splitlines() if name.strip()]


def latest_version(cwd: Path, prefix: str) -> Version | None:
    tag = latest_tag(cwd, prefix)
    if tag is None:
        return None
    return Version(tag[len(prefix) :])


def latest_stable_tag(cwd: Path, prefix: str) -> str | None:
    """Like :func:`latest_tag` but skips pre-release tags.

    Used by the ``consolidate`` and ``promote`` finalize strategies so the
    final section/stanza enumerates every commit since the previous *stable*
    release rather than just commits since the last RC.
    """
    out = _run_git(["tag", "--list", f"{prefix}*"], cwd)
    versioned: list[tuple[Version, str]] = []
    for line in out.splitlines():
        name = line.strip()
        if not name.startswith(prefix):
            continue
        try:
            v = Version(name[len(prefix) :])
        except InvalidVersion:
            continue
        if v.is_prerelease:
            continue
        versioned.append((v, name))
    if not versioned:
        return None
    versioned.sort(key=lambda pair: pair[0])
    return versioned[-1][1]


def commits_since(cwd: Path, since: str | None, *, first_parent: bool = False) -> list[Commit]:
    """List commits between ``since`` (exclusive) and HEAD, in chronological order."""
    return commits_in_range(cwd, since, "HEAD", first_parent=first_parent)


def commits_in_range(
    cwd: Path, since: str | None, end: str = "HEAD", *, first_parent: bool = False
) -> list[Commit]:
    """List commits between ``since`` (exclusive) and ``end`` (inclusive).

    By default merge commits are skipped and every commit they bring in
    is listed. With ``first_parent`` only the first-parent history is
    walked: the commits a merge brings in are left out and the merge
    itself is listed like any other commit, with the files it changes
    against its first parent. A non-merge commit has the same files
    either way.
    """
    range_arg = f"{since}..{end}" if since else end
    walk = ["--first-parent"] if first_parent else ["--no-merges"]
    try:
        sha_out = _run_git(["rev-list", "--reverse", *walk, range_arg], cwd)
    except GitError:
        return []
    shas = [line.strip() for line in sha_out.splitlines() if line.strip()]
    # Diff a merge against its first parent only (git >= 2.31); plain
    # diff-tree prints nothing for a merge, and ``-m`` alone would add
    # the diff against every other parent.
    diff = ["--diff-merges=first-parent"] if first_parent else []

    commits: list[Commit] = []
    for sha in shas:
        message = _run_git(["log", "-1", "--format=%B", sha], cwd).rstrip("\n")
        files_out = _run_git(["diff-tree", "--no-commit-id", "--name-only", "-r", *diff, sha], cwd)
        files = tuple(line.strip() for line in files_out.splitlines() if line.strip())
        commits.append(parse_commit(sha, message, files))
    return commits


def project_commits(
    cwd: Path, project: ProjectSettings, since: str | None, end: str = "HEAD"
) -> list[Commit]:
    """List the commits between ``since`` and ``end`` the way ``project`` asks.

    The one place where the project settings choose how history is
    walked (``first_parent``): every command and plugin lists commits
    through it.
    """
    return commits_in_range(cwd, since, end, first_parent=project.first_parent)


def previous_tag(cwd: Path, prefix: str, current: str) -> str | None:
    """The tag immediately preceding ``current`` for the same prefix."""
    return _adjacent_tag(cwd, prefix, current, stable_only=False)


def previous_stable_tag(cwd: Path, prefix: str, current: str) -> str | None:
    """The previous *stable* (non pre-release) tag for ``prefix``."""
    return _adjacent_tag(cwd, prefix, current, stable_only=True)


def _adjacent_tag(cwd: Path, prefix: str, current: str, *, stable_only: bool) -> str | None:
    out = _run_git(["tag", "--list", f"{prefix}*"], cwd)
    pairs: list[tuple[Version, str]] = []
    for line in out.splitlines():
        name = line.strip()
        if not name.startswith(prefix):
            continue
        try:
            v = Version(name[len(prefix) :])
        except InvalidVersion:
            continue
        if stable_only and v.is_prerelease:
            continue
        pairs.append((v, name))
    pairs.sort(key=lambda p: p[0])
    try:
        cur_v = Version(current[len(prefix) :])
    except (InvalidVersion, ValueError):
        return None
    prev: str | None = None
    for v, name in pairs:
        if v >= cur_v:
            break
        prev = name
    return prev
