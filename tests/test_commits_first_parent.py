# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``commits_in_range(first_parent=True)``: the first-parent history only."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from multicz.commits.git import commits_in_range, commits_since


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout


def _commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """``develop`` merges an ``upstream`` branch holding two upstream commits.

    The merge brings ``upstream.txt`` only; ``Dockerfile`` changes on
    ``develop`` itself, before the merge.
    """
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _commit(tmp_path, {"Dockerfile": "FROM a\n", "upstream.txt": "0\n"}, "chore: init")
    _git(tmp_path, "tag", "v1.0.0")
    _git(tmp_path, "switch", "-q", "-c", "upstream")
    _commit(tmp_path, {"upstream.txt": "1\n"}, "feat: upstream feature")
    _commit(tmp_path, {"upstream.txt": "2\n"}, "fix: upstream fix")
    _git(tmp_path, "switch", "-q", "develop")
    _commit(tmp_path, {"Dockerfile": "FROM b\n"}, "fix(docker): bump the base image")
    _git(
        tmp_path,
        "merge",
        "-q",
        "--no-ff",
        "-m",
        "fix(upstream): catch up with upstream da51aab",
        "upstream",
    )
    return tmp_path


def _subjects(commits) -> list[str]:
    return [c.subject for c in commits]


def test_default_lists_every_non_merge_commit(repo: Path) -> None:
    commits = commits_in_range(repo, "v1.0.0", "HEAD")
    assert sorted(_subjects(commits)) == [
        "bump the base image",
        "upstream feature",
        "upstream fix",
    ]


def test_first_parent_lists_the_merge_and_not_the_merged_commits(repo: Path) -> None:
    commits = commits_in_range(repo, "v1.0.0", "HEAD", first_parent=True)
    assert _subjects(commits) == ["bump the base image", "catch up with upstream da51aab"]
    merge = commits[-1]
    assert (merge.type, merge.scope) == ("fix", "upstream")


def test_merge_files_are_the_diff_with_the_first_parent(repo: Path) -> None:
    merge = commits_in_range(repo, "v1.0.0", "HEAD", first_parent=True)[-1]
    assert merge.files == ("upstream.txt",)


def test_first_parent_keeps_the_files_of_a_normal_commit(repo: Path) -> None:
    [default] = [c for c in commits_in_range(repo, "v1.0.0") if c.scope == "docker"]
    [first] = [
        c for c in commits_in_range(repo, "v1.0.0", first_parent=True) if c.scope == "docker"
    ]
    assert first == default


def test_commits_since_forwards_first_parent(repo: Path) -> None:
    assert _subjects(commits_since(repo, "v1.0.0", first_parent=True)) == [
        "bump the base image",
        "catch up with upstream da51aab",
    ]


def test_linear_history_gives_the_same_commits(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _commit(tmp_path, {"a.txt": "0\n"}, "chore: init")
    _git(tmp_path, "tag", "v1.0.0")
    _commit(tmp_path, {"a.txt": "1\n", "b.txt": "1\n"}, "feat: one")
    _commit(tmp_path, {"b.txt": "2\n"}, "fix: two")
    assert commits_in_range(tmp_path, "v1.0.0", first_parent=True) == commits_in_range(
        tmp_path, "v1.0.0"
    )
