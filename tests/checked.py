# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""A repository with components that have no version, for the tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from multicz.cli import app

CONFIG = """
[components.roles]
paths = ["roles/**"]
bump_files = [{file = "VERSION"}]

[components.test-shared]
versioned = false
paths = ["shared.py"]

[components.test-ssh]
versioned = false
paths = ["roles/ssh/**", "tests/ssh/**"]
exclude_paths = ["**/*.md"]
depends_on = ["test-shared"]

[components.test-k3s]
versioned = false
paths = ["roles/k3s/**"]
depends_on = ["test-cilium"]

[components.test-cilium]
versioned = false
paths = ["roles/cilium/**"]
depends_on = ["test-k3s"]
"""
FILES = {
    "VERSION": "0.1.0\n",
    "shared.py": "a\n",
    "roles/ssh/main": "a\n",
    "roles/ssh/README.md": "a\n",
    "roles/k3s/main": "a\n",
    "roles/cilium/main": "a\n",
    "tests/ssh/test": "a\n",
}
ALL = {"test-shared", "test-ssh", "test-k3s", "test-cilium"}

# A changed path, and what has to be checked again.
REACHES: list[tuple[str, set[str]]] = [
    ("roles/ssh/main", {"test-ssh"}),
    ("roles/ssh/new", {"test-ssh"}),
    ("tests/ssh/test", {"test-ssh"}),
    ("roles/ssh/README.md", set()),
    ("shared.py", {"test-shared", "test-ssh"}),
    ("roles/k3s/main", {"test-k3s", "test-cilium"}),
    ("elsewhere", set()),
]


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(repo: Path, message: str, **files: str) -> str:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def run(*args: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == code, result.output
    return result.output
