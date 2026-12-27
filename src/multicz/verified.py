# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""Fingerprints of the ``versioned = false`` components, and their record.

A tag tells which commit a component was released at. A component that is
only checked has no release, and which commit it was checked at does not
matter: what matters is whether these exact contents were. Its
*fingerprint* is a hash of the files it owns at a revision, and of the
files of everything it depends on. The record keeps the fingerprint that
each component had when its checks last passed.

The record is a JSON file in a commit that only :data:`RECORD_REF` points
to: it touches neither the working tree, nor the branches, nor the tags,
and two writers cannot overwrite each other, since a push that is not a
fast-forward is refused. multicz never fetches nor pushes it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from .commits import GitError, commits_in_range
from .commits.git import _run_git
from .config import CheckedComponent, Component, ComponentMatcher, Config

RECORD_REF = "refs/multicz/verified"
RECORD_FILE = "verified.json"
_FORMAT = 1
# The record is not somebody's work: its commits carry no real identity.
_IDENTITY = ["-c", "user.name=multicz", "-c", "user.email=multicz@localhost"]


class RecordError(ValueError):
    """The record cannot be read, or must not be written."""


class FollowRefusedError(RecordError):
    """Something else than releases happened since the verified revision."""


def fingerprints(repo: Path, config: Config, rev: str = "HEAD") -> dict[str, str]:
    """The fingerprint of every checked component at ``rev``.

    It covers the path, the mode and the contents of each file. Files that
    are not committed do not count.
    """
    everything: dict[str, Component | CheckedComponent] = {**config.components, **config.checked}
    matcher = ComponentMatcher(everything)
    own = {name: hashlib.sha256() for name in everything}
    # One "<mode> <type> <object>\t<path>" per file, sorted by path.
    for entry in _run_git(["ls-tree", "-r", "-z", rev], repo).split("\0"):
        _, _, path = entry.partition("\t")
        if path:
            for name in matcher.match_all(path):
                own[name].update(f"{entry}\0".encode())

    found = {}
    for name in config.checked:
        total = hashlib.sha256()
        for one in sorted(_with_upstreams(config, name)):
            total.update(f"{one} {own[one].hexdigest()}\0".encode())
        found[name] = total.hexdigest()
    return found


def _with_upstreams(config: Config, name: str) -> set[str]:
    """``name`` and all it depends on, however far. Cycles are fine."""
    seen: set[str] = set()
    stack = [name]
    while stack:
        one = stack.pop()
        if one not in seen:
            seen.add(one)
            comp = config.checked.get(one) or config.components[one]
            stack.extend(comp.depends_on)
    return seen


def load_record(repo: Path) -> dict[str, str]:
    """The verified fingerprints; empty when nothing was recorded yet."""
    tip = _record_tip(repo)
    if tip is None:
        return {}
    try:
        data = json.loads(_run_git(["show", f"{tip}:{RECORD_FILE}"], repo))
        if data["format"] != _FORMAT:
            raise RecordError(
                f"{RECORD_REF} has the format {data['format']}, this multicz only knows {_FORMAT}"
            )
        return {str(name): str(value) for name, value in data["components"].items()}
    except (GitError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise RecordError(f"{RECORD_REF} is not a record of multicz: {exc}") from exc


def unverified(repo: Path, config: Config) -> set[str]:
    """The checked components whose contents at HEAD are not the last verified ones."""
    if not config.checked:
        return set()
    record = load_record(repo)
    return {name for name, value in fingerprints(repo, config).items() if record.get(name) != value}


def changed_between(repo: Path, config: Config, since: str) -> set[str]:
    """The checked components that differ from where HEAD left ``since``."""
    if not config.checked:
        return set()
    base = _run_git(["merge-base", since, "HEAD"], repo).strip()
    before = fingerprints(repo, config, base)
    return {name for name, value in fingerprints(repo, config).items() if before[name] != value}


def record(repo: Path, config: Config, names: Iterable[str], rev: str = "HEAD") -> list[str]:
    """Record that ``names`` were verified with their contents at ``rev``.

    Returns those whose entry changed.
    """
    current = fingerprints(repo, config, rev)
    return _save(repo, config, {name: current[name] for name in names}, f"record {rev}")


def follow(repo: Path, config: Config, rev: str) -> list[str]:
    """Carry what was verified at ``rev`` over the release commits up to HEAD.

    A release commit rewrites versions, hence fingerprints, with nothing
    new to check. Refused when any other commit lies between the two.
    """
    try:
        _run_git(["merge-base", "--is-ancestor", rev, "HEAD"], repo)
    except GitError as exc:
        raise FollowRefusedError(f"{rev} is not a commit before HEAD") from exc
    release = re.compile(config.project.release_commit_pattern)
    for commit in commits_in_range(repo, rev, first_parent=True):
        scope = f"({commit.scope})" if commit.scope else ""
        if not release.match(f"{commit.type}{scope}: {commit.subject}"):
            raise FollowRefusedError(f"{commit.sha[:7]} is not a release commit: {commit.subject}")
    known = load_record(repo)
    before, after = fingerprints(repo, config, rev), fingerprints(repo, config)
    moved = {name: after[name] for name, value in before.items() if known.get(name) == value}
    return _save(repo, config, moved, f"follow {rev}")


def _record_tip(repo: Path) -> str | None:
    out = _run_git(["for-each-ref", "--format=%(objectname)", RECORD_REF], repo).strip()
    return out or None


def _save(repo: Path, config: Config, new: Mapping[str, str], message: str) -> list[str]:
    tip = _record_tip(repo)
    known = load_record(repo)
    changed = [name for name, value in new.items() if known.get(name) != value]
    if not changed:
        return []
    # What is no longer declared would stay for ever.
    merged = {name: v for name, v in {**known, **new}.items() if name in config.checked}
    text = json.dumps({"format": _FORMAT, "components": merged}, indent=2, sort_keys=True)
    blob = _run_git(["hash-object", "-w", "--stdin"], repo, stdin=f"{text}\n").strip()
    tree = _run_git(["mktree"], repo, stdin=f"100644 blob {blob}\t{RECORD_FILE}\n").strip()
    parent = ["-p", tip] if tip else []
    commit = _run_git([*_IDENTITY, "commit-tree", tree, *parent, "-m", message], repo).strip()
    # The last value: refused if somebody else wrote meanwhile.
    _run_git(["update-ref", RECORD_REF, commit, tip or "0" * len(commit)], repo)
    return changed
