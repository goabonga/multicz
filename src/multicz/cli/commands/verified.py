# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``multicz verified`` - the record of what the checks passed on."""

from __future__ import annotations

from collections.abc import Callable

import typer

from ...commits import GitError
from ...verified import (
    RECORD_REF,
    FollowRefusedError,
    RecordError,
    fingerprints,
    follow,
    load_record,
    record,
)
from .. import app, err, presenters
from .._shared import _load

# Told apart from an error (1) and from a wrong command line (2).
REFUSED = 3

verified_app = typer.Typer(
    name="verified",
    help=f"Record which contents passed their checks, in {RECORD_REF}.",
    no_args_is_help=True,
)
app.add_typer(verified_app)


def _or_exit[T](call: Callable[[], T]) -> T:
    try:
        return call()
    except FollowRefusedError as exc:
        err.print(f"[red]refused:[/] {exc}", highlight=False)
        raise typer.Exit(code=REFUSED) from exc
    except (GitError, RecordError) as exc:
        err.print(f"[red]error:[/] {exc}", highlight=False)
        raise typer.Exit(code=1) from exc


@verified_app.command("record")
def record_command(
    names: list[str] = typer.Argument(..., help="Components whose checks passed."),
    at: str = typer.Option("HEAD", "--at", help="Revision that was checked."),
) -> None:
    """Record that components passed their checks.

    Only for components declared with ``versioned = false``. The record
    stays in the local repository until refs/multicz/verified is pushed.
    """
    repo, config = _load()
    for name in names:
        if name not in config.checked:
            reason = "has a version" if name in config.components else "is unknown"
            err.print(f"[red]component {name} {reason}[/]: only versioned = false can be recorded")
            raise typer.Exit(code=1)
    presenters.render_verified_changes(_or_exit(lambda: record(repo, config, names, at)))


@verified_app.command("follow")
def follow_command(
    rev: str = typer.Argument(..., help="The revision that was checked before the release."),
) -> None:
    """Carry the record over the release commits made since a revision.

    A release commit rewrites version numbers: without this, everything
    that holds one would have to be checked again. Exits with 3, and
    records nothing, when a commit since then is not a release commit.
    """
    repo, config = _load()
    presenters.render_verified_changes(_or_exit(lambda: follow(repo, config, rev)))


@verified_app.command("show")
def show_command(
    output: str = typer.Option("text", "--output", "-o", help="text | json"),
) -> None:
    """Show, for each component, whether its contents at HEAD are verified."""
    repo, config = _load()
    known = _or_exit(lambda: load_record(repo))
    current = _or_exit(lambda: fingerprints(repo, config))
    presenters.render_verified(current, known, output=output)
