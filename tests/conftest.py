# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""Fixtures shared by several test modules."""

from __future__ import annotations

from pathlib import Path

import pytest

from .checked import CONFIG, FILES, commit, git


@pytest.fixture
def checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    for key, value in {
        "user.name": "t",
        "user.email": "t@example.com",
        "commit.gpgsign": "false",
    }.items():
        git(tmp_path, "config", key, value)
    commit(tmp_path, "feat: start", **{"multicz.toml": CONFIG, **FILES})
    monkeypatch.chdir(tmp_path)
    return tmp_path
