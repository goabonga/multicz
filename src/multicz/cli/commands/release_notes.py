# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``multicz release-notes`` - generate release notes for a bump or past tag."""

from __future__ import annotations

import re
from pathlib import Path

import typer
from packaging.version import Version

from ...changelog import CascadeEntry, render_body, section_blocks
from ...commits import (
    file_at,
    previous_stable_tag,
    previous_tag,
    project_commits,
    tag_prefix,
    tags_pointing_at,
)
from ...config import ComponentMatcher
from ...planner import owned_files
from ...plugins import ChangelogEntry, run_enrich_changelog
from .. import app, err, presenters
from .._shared import (
    _build_plan_or_exit,
    _cascade_entries_for,
    _commit_header,
    _component_relevant_commits,
    _load,
)
from ..results import ReleaseNotesSection


def _component_for_tag(config, tag: str) -> str | None:
    """Find the component whose tag_format produces a prefix that ``tag`` starts with."""
    best_match: tuple[int, str] | None = None
    for name in config.components:
        prefix = tag_prefix(config.tag_format_for(name), name)
        if tag.startswith(prefix):
            # Prefer the longest match (more specific prefix wins)
            score = len(prefix)
            if best_match is None or score > best_match[0]:
                best_match = (score, name)
    return best_match[1] if best_match else None


def _filtered_commits_in_range(
    name: str, config, repo: Path, matcher, *, since: str | None, end: str
):
    """Same filtering as _component_relevant_commits but for a custom range."""
    release_re = re.compile(config.project.release_commit_pattern)
    ignored = config.ignored_types_for(name)
    return [
        c
        for c in project_commits(repo, config.project, since, end)
        if c.is_conventional
        and not release_re.match(_commit_header(c))
        and c.type.lower() not in ignored
        and owned_files(config, repo, matcher, name, c.files)
    ]


def _cascade_entries_from_sibling_tags(
    config, repo: Path, matcher, tag: str, owner: str
) -> list[CascadeEntry]:
    """Reconstruct cascade entries for a past tag from sibling tags.

    The ``--tag`` path of ``release-notes`` runs against a tag that
    already exists, so the planner state that produced the cascade isn't
    available anymore. But every component that bumped on the same
    chore(release) commit has its tag pointing at the same SHA, and the
    config's ``mirrors`` / ``depends_on`` graph is static — together
    they tell us which siblings cascaded into ``owner``:

    * **depends_on**: when ``owner.depends_on`` lists a sibling
      component that also tagged at this SHA, that's a trigger cascade.
    * **mirrors**: when a sibling's ``mirrors`` writes into ``owner``'s
      tracked paths, that's a mirror cascade — the optional
      ``changelog_section`` / ``changelog_format`` overrides on the
      mirror declaration are picked up too, so the rendered line
      matches what ``bump`` wrote into the per-component CHANGELOG.

    First entry per upstream wins (depends_on takes priority over
    mirrors when both apply), mirroring the dedup behavior of
    ``_cascade_entries_for``.
    """
    sibling_tags = tags_pointing_at(repo, tag)
    sibling_versions: dict[str, str] = {}
    for sib in sibling_tags:
        if sib == tag:
            continue
        sib_owner = _component_for_tag(config, sib)
        if sib_owner is None or sib_owner == owner:
            continue
        sib_prefix = tag_prefix(config.tag_format_for(sib_owner), sib_owner)
        sibling_versions[sib_owner] = sib[len(sib_prefix) :]

    entries: list[CascadeEntry] = []
    seen: set[str] = set()
    owner_comp = config.components[owner]

    for upstream in owner_comp.depends_on:
        if upstream in sibling_versions and upstream not in seen:
            entries.append(
                CascadeEntry(
                    upstream=upstream,
                    upstream_version=sibling_versions[upstream],
                )
            )
            seen.add(upstream)

    for sib_name, sib_version in sibling_versions.items():
        if sib_name in seen:
            continue
        sib_comp = config.components[sib_name]
        for mirror in sib_comp.mirrors:
            if matcher.match(str(mirror.file)) == owner:
                entries.append(
                    CascadeEntry(
                        upstream=sib_name,
                        upstream_version=sib_version,
                        section=mirror.changelog_section,
                        format=mirror.changelog_format,
                    )
                )
                seen.add(sib_name)
                break
    return entries


def _plugin_sections_from_changelog(
    config, repo: Path, owner: str, tag: str, version: str, commits, cascades
) -> list[ChangelogEntry]:
    """Read back the sections plugins wrote into ``owner``'s changelog.

    Plugins compute their sections against the working tree and the
    latest tags, so calling them again for a past tag would describe
    today's state. The changelog committed with the release holds what
    they wrote at the time: every H3 of the ``## [<version>]`` section
    that the commits and cascades do not produce is taken as a plugin
    section. The file is read at ``tag``, so later edits do not leak in.
    """
    changelog = config.components[owner].changelog
    if changelog is None:
        return []
    text = file_at(repo, tag, changelog.as_posix())
    if text is None:
        return []
    own = render_body(
        commits,
        sections=config.project.changelog_sections,
        bump_rules=config.bump_rules_for(owner),
        breaking_title=config.project.breaking_section_title,
        other_title=config.project.other_section_title,
        cascades=cascades,
        cascade_title=config.project.cascade_section_title,
        cascade_format=config.project.cascade_changelog_format,
    )
    own_titles = {line[4:].strip() for line in own.splitlines() if line.startswith("### ")}
    return [
        ChangelogEntry(section=title, component=owner, lines=tuple(items))
        for title, items in section_blocks(text, version)
        if title not in own_titles and items
    ]


@app.command(name="release-notes")
def release_notes_cmd(
    component: str = typer.Argument(
        None,
        help="Component to render notes for. Required unless --all or --tag is set.",
    ),
    all_: bool = typer.Option(
        False,
        "--all",
        help="Render notes for every component with a planned bump.",
    ),
    tag: str = typer.Option(
        None,
        "--tag",
        help="Render notes for a past release tag (e.g. api-v1.3.0).",
    ),
    output: str = typer.Option(
        "md",
        "--output",
        "-o",
        help="md | text | json",
    ),
) -> None:
    """Generate release notes for an upcoming bump or a past tag.

    Designed for piping into ``gh release create`` or pasting into a
    GitHub/GitLab Release UI: no file is written, the output IS the
    notes.

    \b
    Default (notes for the upcoming bump - same set as `plan`):
      multicz release-notes api
      multicz release-notes --all

    Retrospective (what shipped in a tagged release):
      multicz release-notes --tag api-v1.3.0

    Stable release tags look at commits since the previous *stable*
    tag (so v1.3.0 lists everything since v1.2.0, not just since
    v1.3.0-rc.2). Pre-release tags use the immediately previous tag
    so each rc shows only the delta.
    """
    if tag is None and not all_ and component is None:
        err.print("[red]specify a component, --all, or --tag <tag>[/]")
        raise typer.Exit(code=1)
    if tag is not None and (all_ or component is not None):
        err.print("[red]--tag is exclusive with a component name and --all[/]")
        raise typer.Exit(code=1)

    repo, config = _load()
    matcher = ComponentMatcher(config.components)

    sections: list[ReleaseNotesSection] = []

    if tag is not None:
        owner = _component_for_tag(config, tag)
        if owner is None:
            err.print(f"[red]tag {tag!r} doesn't match any component's tag_format[/]")
            raise typer.Exit(code=1)
        prefix = tag_prefix(config.tag_format_for(owner), owner)
        target_version = Version(tag[len(prefix) :])
        if target_version.is_prerelease:
            prev = previous_tag(repo, prefix, tag)
        else:
            prev = previous_stable_tag(repo, prefix, tag)
        commits = _filtered_commits_in_range(owner, config, repo, matcher, since=prev, end=tag)
        cascades = _cascade_entries_from_sibling_tags(config, repo, matcher, tag, owner)
        sections.append(
            ReleaseNotesSection(
                component=owner,
                from_version=prev[len(prefix) :] if prev else None,
                to_version=str(target_version),
                commits=tuple(commits),
                cascades=tuple(cascades),
                plugin_sections=tuple(
                    _plugin_sections_from_changelog(
                        config, repo, owner, tag, tag[len(prefix) :], commits, cascades
                    )
                ),
            )
        )
    else:
        plan_obj = _build_plan_or_exit(repo, config)
        if all_:
            targets = list(plan_obj.bumps)
        else:
            if component not in config.components:
                err.print(f"[red]unknown component:[/] {component}")
                raise typer.Exit(code=1)
            targets = [component]

        for name in targets:
            bump = plan_obj.bumps.get(name)
            if bump is None:
                presenters.render_release_notes_no_pending(name)
                return
            commits = _component_relevant_commits(name, config, repo, matcher)
            sections.append(
                ReleaseNotesSection(
                    component=name,
                    from_version=str(bump.current),
                    to_version=bump.next,
                    commits=tuple(commits),
                    # Cascades only attach to upcoming bumps - past tag mode
                    # has no plan reasons to draw from.
                    cascades=tuple(_cascade_entries_for(bump, plan_obj, config)),
                    # Plugin contributions for this component (Deprecated /
                    # Removed sections from the built-in deprecation plugin,
                    # plus anything third-party plugins add).
                    plugin_sections=tuple(run_enrich_changelog(config, repo, plan_obj, name)),
                )
            )

    if not sections:
        presenters.render_release_notes_empty(output=output)
        return

    multi = len(sections) > 1 or all_
    presenters.render_release_notes(sections, config, output=output, multi=multi)
