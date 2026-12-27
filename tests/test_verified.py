# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""The record of the contents that passed their checks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from multicz.config import load_config
from multicz.verified import RECORD_REF, fingerprints, load_record

from .checked import ALL, CONFIG, REACHES, commit, git, run


def unverified() -> set[str]:
    shown = json.loads(run("verified", "show", "--output", "json"))
    return {name for name, one in shown.items() if not one["verified"]}


def test_everything_is_changed_until_it_is_recorded(checked: Path):
    assert unverified() == ALL
    assert run("verified", "record", "test-shared", "test-k3s").split() == [
        "test-shared",
        "test-k3s",
    ]
    assert unverified() == ALL - {"test-shared", "test-k3s"}
    # Nothing to write the second time.
    tip = git(checked, "rev-parse", RECORD_REF)
    assert run("verified", "record", "test-shared") == ""
    assert git(checked, "rev-parse", RECORD_REF) == tip


@pytest.mark.parametrize(("path", "expected"), REACHES)
def test_a_change_reaches_what_depends_on_it_whatever_its_type(
    checked: Path, path: str, expected: set[str]
):
    run("verified", "record", *ALL)
    commit(checked, "chore: nothing")
    assert unverified() == set()
    commit(checked, "chore: change", **{path: "b\n"})
    assert unverified() == expected


def test_a_removed_file_and_a_new_mode_are_changes(checked: Path):
    run("verified", "record", *ALL)
    (checked / "roles/ssh/main").chmod(0o755)
    commit(checked, "chore: make it a program")
    assert unverified() == {"test-ssh"}
    run("verified", "record", "test-ssh")
    (checked / "roles/k3s/main").unlink()
    commit(checked, "chore: remove it")
    assert unverified() == {"test-k3s", "test-cilium"}


def test_a_failure_does_not_mark_what_depends_on_it(checked: Path):
    run("verified", "record", *ALL)
    commit(checked, "fix: change", **{"shared.py": "b\n"})
    run("verified", "record", "test-ssh")
    assert unverified() == {"test-shared"}


def test_the_same_contents_in_another_commit_are_verified(checked: Path):
    run("verified", "record", *ALL)
    commit(checked, "fix: change", **{"shared.py": "b\n"})
    git(checked, "revert", "--no-edit", "HEAD")
    assert unverified() == set()


def test_two_writers_cannot_overwrite_each_other(checked: Path, tmp_path_factory, monkeypatch):
    run("verified", "record", "test-ssh")
    clone = tmp_path_factory.mktemp("clone")
    git(clone, "clone", "-q", str(checked), ".")
    git(clone, "fetch", "-q", "origin", f"+{RECORD_REF}:{RECORD_REF}")
    run("verified", "record", "test-k3s")
    monkeypatch.chdir(clone)
    run("verified", "record", "test-shared")
    with pytest.raises(subprocess.CalledProcessError):
        git(clone, "push", "-q", "origin", RECORD_REF)


def test_follow_carries_only_what_was_verified_over_releases(checked: Path):
    config = (checked / "multicz.toml").read_text().replace('"shared.py"', '"shared.py", "VERSION"')
    tested = commit(checked, "chore: check the version", **{"multicz.toml": config})
    run("verified", "record", "test-ssh")
    commit(checked, "chore(release): bump roles", **{"VERSION": "0.2.0\n"})
    assert unverified() == ALL
    assert run("verified", "follow", tested).split() == ["test-ssh"]
    assert unverified() == ALL - {"test-ssh"}
    assert run("verified", "follow", "HEAD") == ""


def test_follow_refuses_any_other_commit(checked: Path):
    tested = git(checked, "rev-parse", "HEAD")
    run("verified", "record", *ALL)
    commit(checked, "fix: not a release", **{"shared.py": "b\n"})
    release = commit(checked, "chore(release): bump roles", **{"VERSION": "0.2.0\n"})
    assert "not a release commit" in run("verified", "follow", tested, code=3)
    assert "test-shared" in unverified()
    git(checked, "checkout", "-q", tested)
    assert "not a commit before HEAD" in run("verified", "follow", release, code=3)


def test_record_at_another_revision(checked: Path):
    tested = git(checked, "rev-parse", "HEAD")
    commit(checked, "fix: change", **{"roles/ssh/main": "b\n"})
    run("verified", "record", *ALL, "--at", tested)
    assert unverified() == {"test-ssh"}
    assert "error" in run("verified", "record", "test-ssh", "--at", "nowhere", code=1)


def test_only_what_has_no_version_can_be_recorded(checked: Path):
    assert "has a version" in run("verified", "record", "roles", code=1)
    assert "is unknown" in run("verified", "record", "nothing", code=1)


def test_a_component_that_is_gone_leaves_the_record(checked: Path):
    run("verified", "record", *ALL)
    head, _, _ = CONFIG.partition("[components.test-k3s]")
    commit(checked, "chore: stop checking", **{"multicz.toml": head, "shared.py": "b\n"})
    run("verified", "record", "test-shared")
    assert set(load_record(checked)) == {"test-shared", "test-ssh"}


def test_show(checked: Path):
    run("verified", "record", "test-ssh")
    lines = [line.split(maxsplit=2) for line in run("verified", "show").splitlines()]
    assert {name: state for name, _, state in lines} == {
        name: "verified" if name == "test-ssh" else "not verified" for name in ALL
    }
    shown = json.loads(run("verified", "show", "--output", "json"))
    values = fingerprints(checked, load_config(checked / "multicz.toml"))
    assert shown["test-k3s"] == {"fingerprint": values["test-k3s"], "verified": False}


@pytest.mark.parametrize(
    "text", ['{"format": 2, "components": {}}', "[]", "no json", '{"format": 1, "components": 1}']
)
def test_an_unreadable_record_is_an_error_and_is_kept(checked: Path, text: str):
    run("verified", "record", *ALL)
    (checked / "verified.json").write_text(text)
    git(checked, "add", "verified.json")
    git(
        checked,
        "update-ref",
        RECORD_REF,
        git(checked, "commit-tree", git(checked, "write-tree"), "-m", "x"),
    )
    git(checked, "rm", "-q", "-f", "verified.json")
    tip = git(checked, "rev-parse", RECORD_REF)
    run("verified", "record", "test-ssh", code=1)
    run("verified", "show", code=1)
    assert git(checked, "rev-parse", RECORD_REF) == tip


def test_recording_writes_no_tag_no_branch_no_file(checked: Path):
    run("verified", "record", *ALL)
    assert git(checked, "status", "--porcelain") == ""
    assert git(checked, "tag") == ""
    heads = git(checked, "for-each-ref", "--format=%(refname)", "refs/heads")
    assert heads == "refs/heads/main"
