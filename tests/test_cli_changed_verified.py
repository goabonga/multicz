# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""multicz changed, for the components without a version."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from multicz.cli import app
from multicz.verified import RECORD_REF, RecordError, load_record

from .checked import ALL, REACHES, commit, git, run


def changed(*args: str) -> set[str]:
    report = json.loads(run("changed", "--output", "json", *args))
    assert not set(report["changed"]) & set(report["unchanged"])
    return {name for name in report["changed"] if name.startswith("test-")}


@pytest.mark.parametrize(("path", "expected"), REACHES)
def test_it_tells_what_was_not_verified_or_differs_from_since(
    checked: Path, path: str, expected: set[str]
):
    assert changed() == ALL
    run("verified", "record", *ALL)
    base = commit(checked, "chore: nothing")
    assert changed() == changed("--since", base) == set()
    commit(checked, "chore: change", **{path: "b\n"})
    assert changed() == changed("--since", base) == expected


def test_since_leaves_out_what_the_other_branch_changed(checked: Path):
    git(checked, "branch", "other")
    commit(checked, "fix: here", **{"roles/ssh/main": "b\n"})
    git(checked, "checkout", "-q", "other")
    commit(checked, "fix: there", **{"roles/k3s/main": "b\n"})
    assert changed("--since", "main") == {"test-k3s", "test-cilium"}


def test_a_shallow_clone_is_enough(checked: Path, tmp_path_factory, monkeypatch):
    run("verified", "record", "test-ssh")
    commit(checked, "chore: nothing")
    clone = tmp_path_factory.mktemp("clone")
    git(clone, "clone", "-q", "--depth=1", f"file://{checked}", ".")
    git(clone, "fetch", "-q", "--depth=1", "origin", f"+{RECORD_REF}:{RECORD_REF}")
    monkeypatch.chdir(clone)
    assert changed() == ALL - {"test-ssh"}
    run("verified", "record", "test-k3s")
    git(clone, "push", "-q", "origin", RECORD_REF)
    monkeypatch.chdir(checked)
    assert changed() == ALL - {"test-ssh", "test-k3s"}


def test_with_an_unreadable_record_nothing_is_verified(checked: Path):
    git(checked, "update-ref", RECORD_REF, "HEAD")
    result = CliRunner().invoke(app, ["changed"])
    assert result.exit_code == 0
    assert "nothing counts as verified" in result.stderr
    assert set(result.stdout.split()) >= ALL


def test_it_lists_them_without_any_other_component(checked: Path):
    only = '[[components]]\nname = "a"\nversioned = false\npaths = ["shared.py"]\n'
    commit(checked, "chore: only checks", **{"multicz.toml": only})
    assert json.loads(run("changed", "--output", "json")) == {"changed": ["a"], "unchanged": []}


def test_changed_fails_on_an_unknown_reference(checked: Path):
    assert "error" in run("changed", "--since", "nowhere", code=1)


def test_a_repository_without_checks_reads_no_record(checked: Path):
    git(checked, "update-ref", RECORD_REF, "HEAD")
    with pytest.raises(RecordError):
        load_record(checked)
    commit(checked, "chore: x", **{"multicz.toml": '[components.a]\npaths = ["shared.py"]\n'})
    run("changed")
    run("changed", "--since", "HEAD")
