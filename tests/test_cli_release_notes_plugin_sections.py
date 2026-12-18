# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``multicz release-notes --tag`` keeps the sections plugins wrote."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from multicz.cli import app

CONFIG = """
[project]
tag_format = "{component}-v{version}"

[components.google]
paths = ["google/**"]
changelog = "changelogs/google.md"

[components.dev]
paths = ["config/dev/**"]
bump_files = [{ file = "config/dev/config.yaml", key = "version" }]
changelog = "changelogs/dev.md"

[plugins.upstream-notes.upstreams]
dev = ["google"]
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


def _bump(*args: str) -> None:
    result = CliRunner().invoke(app, ["bump", "--commit", "--tag", *args])
    assert result.exit_code == 0, result.output


@pytest.fixture
def released(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``google`` releases a feature, then ``dev`` deploys it."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    _commit(
        tmp_path,
        {
            "multicz.toml": CONFIG,
            "config/dev/config.yaml": "version: 0.1.0\n",
            "google/root.hcl": "a\n",
        },
        "chore: init",
    )
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "tag", "google-v0.1.0")
    _git(tmp_path, "tag", "dev-v0.1.0")
    _commit(tmp_path, {"google/root.hcl": "a\nb\n"}, "feat(google): add the nat")
    _bump("--component", "google")
    _bump("--force", "dev:patch")
    return tmp_path


def test_tag_notes_include_the_plugin_section_of_the_changelog(released: Path):
    assert "### Upstream: google (v0.1.0 → v0.2.0)" in (released / "changelogs/dev.md").read_text()
    result = CliRunner().invoke(app, ["release-notes", "--tag", "dev-v0.1.1"])
    assert result.exit_code == 0, result.output
    assert "_No notable changes._" not in result.output
    assert "### Upstream: google (v0.1.0 → v0.2.0)" in result.output
    assert "- feat(google): add the nat (" in result.output


def test_tag_notes_read_the_changelog_as_it_was_at_the_tag(released: Path):
    changelog = released / "changelogs/dev.md"
    changelog.write_text(changelog.read_text().replace("add the nat", "edited later"))
    _commit(released, {}, "docs: reword the changelog")
    result = CliRunner().invoke(app, ["release-notes", "--tag", "dev-v0.1.1"])
    assert result.exit_code == 0, result.output
    assert "add the nat" in result.output
    assert "edited later" not in result.output


def test_tag_notes_do_not_repeat_commit_sections(released: Path):
    result = CliRunner().invoke(app, ["release-notes", "--tag", "google-v0.2.0"])
    assert result.exit_code == 0, result.output
    assert result.output.count("### Features") == 1
    assert result.output.count("add the nat") == 1


def test_tag_notes_without_a_changelog_at_the_tag_have_no_plugin_section(released: Path):
    # dev-v0.1.0 was tagged before changelogs/dev.md existed.
    result = CliRunner().invoke(app, ["release-notes", "--tag", "dev-v0.1.0"])
    assert result.exit_code == 0, result.output
    assert "### Upstream" not in result.output
