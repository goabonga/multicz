# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``[project] first_parent``: an upstream caught up by merge."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from multicz.cli import app

COMPONENTS = """
[components.app]
paths = ["src/**"]
bump_files = [{ file = "src/version.txt", key = "regex:(?P<version>.+)" }]
changelog = "CHANGELOG.md"

[components.image]
paths = ["Dockerfile"]
bump_files = [{ file = "Dockerfile", key = "regex:# version (?P<version>.+)" }]
"""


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


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project: str) -> Path:
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _commit(
        tmp_path,
        {
            "multicz.toml": f"[project]\n{project}\n{COMPONENTS}",
            "src/version.txt": "1.0.0",
            "src/app.go": "0\n",
            "Dockerfile": "# version 1.0.0\nFROM a\n",
        },
        "chore: init",
    )
    _git(tmp_path, "tag", "app-v1.0.0")
    _git(tmp_path, "tag", "image-v1.0.0")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _catch_up(repo: Path, message: str) -> None:
    """Merge an ``upstream`` branch whose own commits touch ``src/`` only."""
    _git(repo, "switch", "-q", "-c", "upstream")
    _commit(repo, {"src/app.go": "1\n"}, "feat: upstream feature")
    _commit(repo, {"src/app.go": "2\n"}, "fix: upstream fix")
    _git(repo, "switch", "-q", "develop")
    _git(repo, "merge", "-q", "--no-ff", "-m", message, "upstream")


def _plan(*args: str) -> dict:
    result = CliRunner().invoke(app, ["plan", "--output", "json", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)["bumps"]


@pytest.mark.parametrize(
    ("project", "kind", "subjects"),
    [
        ("", "minor", {"upstream feature", "upstream fix"}),
        ("first_parent = false", "minor", {"upstream feature", "upstream fix"}),
        ("first_parent = true", "patch", {"catch up with go-gitea da51aab"}),
    ],
)
def test_only_the_merge_message_counts_with_first_parent(
    tmp_path, monkeypatch, project: str, kind: str, subjects: set[str]
):
    repo = _repo(tmp_path, monkeypatch, project)
    _catch_up(repo, "fix(upstream): catch up with go-gitea da51aab")
    bumps = _plan()
    assert bumps["app"]["kind"] == kind
    assert {r["subject"] for r in bumps["app"]["reasons"]} == subjects


def test_a_merge_bumps_only_the_components_it_touches(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, "first_parent = true")
    _commit(repo, {"Dockerfile": "# version 1.0.0\nFROM b\n"}, "fix(image): bump base")
    _git(repo, "tag", "image-v1.0.1")
    _catch_up(repo, "fix(upstream): catch up with go-gitea da51aab")
    bumps = _plan()
    assert set(bumps) == {"app"}
    changed = CliRunner().invoke(app, ["changed", "--output", "json"])
    assert json.loads(changed.stdout)["changed"] == ["app"]


@pytest.mark.parametrize(
    ("policy", "kind"),
    [("ignore", None), ("patch", "patch")],
)
def test_a_non_conventional_merge_follows_unknown_commit_policy(
    tmp_path, monkeypatch, policy: str, kind: str | None
):
    repo = _repo(tmp_path, monkeypatch, f'first_parent = true\nunknown_commit_policy = "{policy}"')
    _catch_up(repo, "Merge branch 'upstream' into develop")
    bumps = _plan()
    assert (bumps["app"]["kind"] if "app" in bumps else None) == kind


def test_a_non_conventional_merge_is_refused_under_error(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, 'first_parent = true\nunknown_commit_policy = "error"')
    _catch_up(repo, "Merge branch 'upstream' into develop")
    result = CliRunner().invoke(app, ["plan"])
    assert result.exit_code == 1
    assert "Merge branch 'upstream' into develop" in result.output


def test_linear_history_plans_the_same(tmp_path, monkeypatch):
    plans = []
    for project in ("", "first_parent = true"):
        root = tmp_path / (project.split()[0] if project else "default")
        root.mkdir()
        repo = _repo(root, monkeypatch, project)
        _commit(repo, {"src/app.go": "1\n"}, "feat: one")
        _commit(repo, {"Dockerfile": "# version 1.0.0\nFROM b\n"}, "fix(image): two")
        plans.append(
            {name: (b["kind"], [r["subject"] for r in b["reasons"]]) for name, b in _plan().items()}
        )
    assert plans[0] == plans[1]
    assert set(plans[0]) == {"app", "image"}


def test_changelog_and_release_notes_list_the_merge_once(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, "first_parent = true")
    _catch_up(repo, "fix(upstream): catch up with go-gitea da51aab")
    notes = CliRunner().invoke(app, ["release-notes", "app"])
    assert "catch up with go-gitea da51aab" in notes.output
    assert "upstream feature" not in notes.output
    bump = CliRunner().invoke(app, ["bump", "--commit", "--tag"])
    assert bump.exit_code == 0, bump.output
    changelog = (repo / "CHANGELOG.md").read_text()
    assert changelog.count("catch up with go-gitea da51aab") == 1
    assert "upstream feature" not in changelog
    past = CliRunner().invoke(app, ["release-notes", "--tag", "app-v1.0.1"])
    assert "catch up with go-gitea da51aab" in past.output
    assert "upstream fix" not in past.output
