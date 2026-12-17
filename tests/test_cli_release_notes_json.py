# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``multicz release-notes --output json`` carries plugin sections."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from multicz.cli import app

CONFIG = """
[components.api]
paths = ["src/**", "pyproject.toml"]
bump_files = [{ file = "pyproject.toml", key = "project.version" }]

[plugins.deprecation]
mode = "warning"
scan = ["src/*.py"]
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def _commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    _commit(
        tmp_path,
        {
            "multicz.toml": CONFIG,
            "pyproject.toml": '[project]\nname = "x"\nversion = "1.2.0"\n',
            "src/main.py": "x = 1\n",
        },
        "chore: init",
    )
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_json_notes_carry_the_plugin_sections(repo: Path):
    _commit(
        repo,
        {"src/main.py": "# DEPRECATED since=1.3.0 remove_in=2.0.0 - use y\nx = 2\n"},
        "feat: add stuff",
    )
    markdown = CliRunner().invoke(app, ["release-notes", "api"])
    assert "### Deprecated" in markdown.output

    result = CliRunner().invoke(app, ["release-notes", "api", "--output", "json"])
    assert result.exit_code == 0, result.output
    [section] = json.loads(result.stdout)["sections"]
    [plugin_section] = section["plugin_sections"]
    assert plugin_section["section"] == "Deprecated"
    [line] = plugin_section["lines"]
    assert "src/main.py:1" in line


def test_json_notes_without_plugin_output_have_an_empty_list(repo: Path):
    _commit(repo, {"src/main.py": "x = 2\n"}, "feat: add stuff")
    result = CliRunner().invoke(app, ["release-notes", "api", "--output", "json"])
    assert result.exit_code == 0, result.output
    [section] = json.loads(result.stdout)["sections"]
    assert section["plugin_sections"] == []
