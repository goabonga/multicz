# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""Declaring components with versioned = false."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from multicz.config import Config, load_config

from .checked import ALL, CONFIG, commit, git, run


def test_a_config_may_only_have_checks(checked: Path):
    only = '[[components]]\nname = "a"\nversioned = false\npaths = ["shared.py"]\n'
    commit(checked, "chore: only checks", **{"multicz.toml": only})
    assert Config.model_validate(load_config(checked / "multicz.toml").model_dump()).checked


def test_config_shows_them_with_the_others(checked: Path):
    shown = json.loads(run("config", "--output", "json"))
    assert set(shown["components"]) == {"roles", *ALL}
    assert "checked" not in shown
    assert "versioned = false" in run("config", "-c", "test-ssh")


def test_in_a_component_file_the_paths_are_relative_to_it(checked: Path):
    here = '[components.test-here]\nversioned = false\npaths = ["main"]\n'
    root = f'{CONFIG}\n[[component.path]]\npath = "roles/*"\n'
    commit(checked, "chore: x", **{"multicz.toml": root, "roles/ssh/multicz.component.toml": here})
    assert load_config(checked / "multicz.toml").checked["test-here"].paths == ["roles/ssh/**/main"]
    (checked / "roles/ssh/multicz.component.toml").write_text(f"{here}changelog = 'x'\n")
    with pytest.raises(ValueError, match="changelog"):
        load_config(checked / "multicz.toml")


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ('[components.a]\npaths = ["a"]\ndepends_on = ["b"]\n', "has a version and cannot depend"),
        ("", "unknown component"),
    ],
)
def test_wrong_dependencies_are_refused(tmp_path: Path, text: str, error: str):
    extra = "" if text else 'depends_on = ["missing"]\n'
    path = tmp_path / "multicz.toml"
    path.write_text(f'{text}[components.b]\nversioned = false\npaths = ["b"]\n{extra}')
    with pytest.raises(ValueError, match=error):
        load_config(path)


def test_the_inner_name_is_not_a_table():
    with pytest.raises(ValueError, match="versioned = false"):
        Config.model_validate({"components": {}, "checked": {}})


def test_they_are_never_bumped_nor_tagged(checked: Path):
    commit(checked, "feat: change", **{"roles/ssh/main": "b\n"})
    assert set(json.loads(run("plan", "--output", "json"))["bumps"]) == {"roles"}
    run("bump", "--commit", "--tag")
    assert git(checked, "tag").splitlines() == ["roles-v0.2.0"]
    # They share files on purpose, and overlap_policy is "error".
    assert "overlap" not in run("validate", "--strict")
