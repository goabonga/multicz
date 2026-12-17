# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""``multicz bump`` - compute and apply the bump plan to all configured files."""

from __future__ import annotations

import hashlib
import shlex
import subprocess
from pathlib import Path

import typer

from ...changelog import update_changelog_file
from ...config import ComponentMatcher
from ...formats import write_value
from ...plugins import has_errors, run_enrich_changelog, run_post_plan
from ...state import (
    STATE_SCHEMA_VERSION,
    ComponentState,
    State,
    now_iso,
    write_state,
)
from ...writers import WriteContext
from ...writers import impl_for as writer_impl_for
from .. import app, err, presenters
from .._shared import (
    _build_plan_or_exit,
    _cascade_entries_for,
    _component_relevant_commits,
    _load,
    _parse_force_specs,
)
from ..results import AppliedBump, BumpResult, GitSummary


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if result.returncode != 0:
        err.print(
            f"[red]git {' '.join(args)} failed ({result.returncode}):[/] {result.stderr.strip()}"
        )
        raise typer.Exit(code=1)
    return result.stdout


def _porcelain_paths(repo: Path) -> set[str]:
    """Repo-relative paths currently dirty in the working tree.

    Used to identify candidate paths to hash before/after running
    ``post_bump`` hooks. A pure set diff would miss a file that's
    dirty both before and after with different content - the
    canonical case being ``uv run`` itself silently re-syncing
    ``uv.lock`` before multicz even gets to run.
    """
    out = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        return set()
    paths: set[str] = set()
    for line in out.stdout.splitlines():
        if len(line) < 4:
            continue
        rest = line[3:]
        # Renames render as "OLD -> NEW"; we care about the new path only.
        if " -> " in rest:
            rest = rest.split(" -> ", 1)[1]
        paths.add(rest)
    return paths


def _hash_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _run_post_bump_hook(repo: Path, command: str) -> None:
    """Execute a single ``post_bump`` shell command in ``repo``."""
    args = shlex.split(command)
    if not args:
        return
    # stderr, so `multicz bump --output json | jq` stays parseable.
    err.print(f"  [dim]post_bump:[/] {command}")
    result = subprocess.run(args, cwd=repo, capture_output=True, text=True)
    if result.returncode != 0:
        err.print(f"[red]post_bump hook failed[/] (exit {result.returncode}): {command}")
        if result.stderr.strip():
            err.print(result.stderr.strip())
        raise typer.Exit(code=1)


def _is_finalize(planned) -> bool:
    """A finalize op is any planned bump that turns a pre-release into a
    final version (either via --finalize or auto-finalize when --pre isn't
    set on a current pre-release)."""
    return planned.current.is_prerelease and planned.pre is None


def _release_commit_message(
    bumps: list[AppliedBump],
    template: str,
) -> str:
    """Render the release commit message from a template with placeholders.

    Available placeholders:

    * ``{summary}``    - ``api 1.2.0 -> 1.3.0, chart 0.4.0 -> 0.5.0``
    * ``{components}`` - ``api v1.3.0, chart v0.5.0`` (versions only, ``v`` prefixed)
    * ``{body}``       - bullet list with kind annotations
    * ``{count}``      - number of components bumped

    Literal ``{`` and ``}`` in a template should be escaped as ``{{`` / ``}}``.
    """
    summary = ", ".join(f"{b.component} {b.current} -> {b.next}" for b in bumps)
    components = ", ".join(f"{b.component} v{b.next}" for b in bumps)
    body = "\n".join(f"- {b.component}: {b.current} -> {b.next} ({b.kind})" for b in bumps)
    rendered = template.format(
        summary=summary,
        components=components,
        body=body,
        count=len(bumps),
    )
    if not rendered.endswith("\n"):
        rendered += "\n"
    return rendered


@app.command()
def bump(
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Plan only, do not write."),
    component: list[str] = typer.Option(
        None,
        "--component",
        "-c",
        help="Restrict to these components (repeatable).",
    ),
    output: str = typer.Option("text", "--output", "-o", help="text | json"),
    commit: bool = typer.Option(
        False,
        "--commit",
        "-C",
        help="Stage written files and create a chore(release) commit.",
    ),
    tag: bool = typer.Option(
        False,
        "--tag",
        "-t",
        help="Create one annotated git tag per bumped component.",
    ),
    push: bool = typer.Option(
        False,
        "--push",
        help="Push the release commit and tags to origin (--follow-tags).",
    ),
    no_changelog: bool = typer.Option(
        False,
        "--no-changelog",
        help="Skip CHANGELOG.md updates even if components declare one.",
    ),
    pre: str = typer.Option(
        None,
        "--pre",
        help="Enter or continue a pre-release cycle with this label "
        "(e.g. 'rc', 'alpha', 'beta'). Increments the counter when "
        "the current version is already in the same cycle.",
    ),
    finalize: bool = typer.Option(
        False,
        "--finalize",
        help="Drop a pre-release suffix and ship the final version. Works "
        "even when there are no new commits since the rc tag.",
    ),
    commit_message: str = typer.Option(
        None,
        "--commit-message",
        "-m",
        help="Verbatim release commit message (overrides the project's "
        "release_commit_message template). Like 'git commit -m', no "
        "placeholders are expanded - the string is used as-is.",
    ),
    force: list[str] = typer.Option(
        None,
        "--force",
        help="Force-bump <name>:<kind>. Repeatable. Bypasses commit "
        "detection - use for manual rebuilds (e.g. weekly base "
        "image refresh: `--force api:patch`).",
    ),
    sign: bool = typer.Option(
        False,
        "--sign",
        help="GPG-sign the release commit AND tags. Equivalent to setting "
        "[project].sign_commits=true and [project].sign_tags=true. "
        "Either source enables signing; the CLI flag never disables.",
    ),
    summary: Path = typer.Option(
        None,
        "--summary",
        help="Append a markdown summary of what was released to this file. "
        "Wire to $GITHUB_STEP_SUMMARY in CI to surface the release on "
        "the workflow run page.",
        dir_okay=False,
    ),
    no_post_bump: bool = typer.Option(
        False,
        "--no-post-bump",
        help="Skip post_bump shell hooks for this run, even when "
        '[project].post_bump_policy = "allow". Hooks are also skipped '
        '(loudly) when the policy is "deny" - this flag silences the '
        "warning in that case.",
    ),
) -> None:
    """Compute and apply the bump plan to all configured files."""
    if pre is not None and finalize:
        err.print("[red]--pre and --finalize are mutually exclusive[/]")
        raise typer.Exit(code=1)
    if commit_message is not None and not commit:
        err.print("[red]--commit-message requires --commit[/]")
        raise typer.Exit(code=1)

    repo, config = _load()
    forced = _parse_force_specs(force, config) if force else {}
    plan = _build_plan_or_exit(repo, config, pre=pre, finalize=finalize, force=forced or None)

    if component:
        plan.bumps = {n: b for n, b in plan.bumps.items() if n in set(component)}

    if not plan:
        presenters.render_bump_empty(output=output)
        return

    # Plugin hook — gate the bump on installed plugins (deprecation
    # removal policy, license check, etc.). Errors abort here BEFORE
    # any write touches the repo. Warnings + infos surface but proceed.
    violations = run_post_plan(config, repo, plan)
    # In JSON mode the violations are printed once: alone when they
    # abort the bump, otherwise inside the bump result document.
    if violations and (output != "json" or has_errors(violations)):
        presenters.render_plugin_violations(violations, output=output)
    if has_errors(violations):
        raise typer.Exit(code=1)

    matcher = ComponentMatcher(config.components)
    applied: list[AppliedBump] = []
    written: list[Path] = []
    changelogs_updated: list[str] = []
    for planned in plan:
        comp = config.components[planned.component]
        new_version = str(planned.next)

        is_final = _is_finalize(planned)
        strategy = config.project.finalize_strategy
        use_stable_since = is_final and strategy in {"consolidate", "promote"}

        # 1. bump_files + mirrors: rewrite the version literal in
        #    every declared sink so external tooling (Docker, helm, uv,
        #    npm, ...) sees the new version.
        targets: list[tuple[Path, str | None]] = []
        for bump_file in comp.bump_files:
            targets.append((repo / bump_file.file, bump_file.key))
        for mirror in comp.mirrors:
            targets.append((repo / mirror.file, mirror.key))
        for file, key in targets:
            if not dry_run:
                write_value(file, key, new_version)
                if file not in written:
                    written.append(file)

        # 2. Markdown changelog (keep-a-changelog).
        if comp.changelog and not no_changelog and not dry_run:
            relevant = _component_relevant_commits(
                planned.component,
                config,
                repo,
                matcher,
                since_stable=use_stable_since,
            )
            # Surface mirror/trigger cascades as a Dependencies
            # section: when a release is purely cascade-driven
            # (e.g. chart bumps because api updated appVersion),
            # this is the only thing that explains *why* the
            # release exists.
            cascade_entries = _cascade_entries_for(planned, plan, config)
            # Let plugins (e.g. deprecation) contribute custom sections
            # — Deprecated / Removed / SECURITY / etc.
            plugin_entries = run_enrich_changelog(config, repo, plan, planned.component)
            changelog_path = repo / comp.changelog
            update_changelog_file(
                changelog_path,
                new_version,
                relevant,
                sections=config.project.changelog_sections,
                bump_rules=config.bump_rules_for(planned.component),
                breaking_title=config.project.breaking_section_title,
                other_title=config.project.other_section_title,
                drop_prereleases=is_final and strategy == "promote",
                cascades=cascade_entries,
                cascade_title=config.project.cascade_section_title,
                cascade_format=config.project.cascade_changelog_format,
                plugin_sections=plugin_entries,
            )
            if changelog_path not in written:
                written.append(changelog_path)
            changelogs_updated.append(str(comp.changelog))

        # 3. Writers (debian-changelog, ...). Writers may *also* be the
        #    version source when bump_files is empty - in that case the
        #    planner already resolved the version against the writer
        #    via _current_version, and we just append the new stanza.
        if comp.writers and not dry_run:
            relevant = _component_relevant_commits(
                planned.component,
                config,
                repo,
                matcher,
                since_stable=use_stable_since,
            )
            for writer in comp.writers:
                impl = writer_impl_for(writer)
                ctx = WriteContext(
                    repo=repo,
                    component_name=planned.component,
                    component=comp,
                    writer=writer,
                    planned=planned,
                    new_version=new_version,
                    config=config,
                    relevant_commits=tuple(relevant),
                    is_finalize=is_final,
                )
                modified = impl.write(ctx)
                for path in modified:
                    if path not in written:
                        written.append(path)
                    rel = path.relative_to(repo) if path.is_relative_to(repo) else path
                    changelogs_updated.append(str(rel))

        applied.append(
            AppliedBump(
                component=planned.component,
                current=str(planned.current),
                next=new_version,
                kind=planned.kind,
            )
        )

    # 4. Root CHANGELOG.md (aggregated cross-component view). Opt-in
    # via `[project] root_changelog = "<path>"`. Built from the same
    # per-component commit lookup the markdown writer used above so the
    # root and per-component files stay consistent.
    root_changelog_setting = config.project.root_changelog
    if root_changelog_setting and not no_changelog and not dry_run and applied:
        from ...changelog import ComponentBumpDigest, update_root_changelog_file
        from ...planner.reasons import MirrorReason, TriggerReason

        digests: list[ComponentBumpDigest] = []
        for planned in plan:
            comp = config.components[planned.component]
            is_final_d = _is_finalize(planned)
            use_stable_d = is_final_d and config.project.finalize_strategy in {
                "consolidate",
                "promote",
            }
            commits = tuple(
                _component_relevant_commits(
                    planned.component,
                    config,
                    repo,
                    matcher,
                    since_stable=use_stable_d,
                )
            )
            cascade_from: str | None = None
            for reason in planned.reasons:
                if isinstance(reason, (MirrorReason, TriggerReason)):
                    upstream_version = next(
                        (str(p.next) for p in plan if p.component == reason.upstream),
                        None,
                    )
                    cascade_from = (
                        f"{reason.upstream} {upstream_version}"
                        if upstream_version
                        else reason.upstream
                    )
                    break
            digests.append(
                ComponentBumpDigest(
                    component=planned.component,
                    current=str(planned.current),
                    next_version=str(planned.next),
                    kind=planned.kind,
                    cascade_from=cascade_from,
                    commits=commits,
                )
            )
        root_path = repo / root_changelog_setting
        update_root_changelog_file(
            root_path,
            digests,
            sections=config.project.changelog_sections,
            bump_rules=config.project.bump_rules,
            breaking_title=config.project.breaking_section_title,
            other_title=config.project.other_section_title,
        )
        if root_path not in written:
            written.append(root_path)
        changelogs_updated.append(str(root_changelog_setting))

    commit_sha: str | None = None
    pushed = False
    # Optional state file: written before the commit so it lands in the
    # release commit alongside the version-file changes.
    if not dry_run and config.project.state_file is not None:
        state_path = repo / config.project.state_file
        try:
            head_before = _git(repo, "rev-parse", "HEAD").strip()
        except Exception:
            head_before = ""
        components_state: dict[str, ComponentState] = {}
        for b in applied:
            tag_name: str | None = None
            if tag:
                tag_name = config.tag_format_for(b.component).format(
                    component=b.component, version=b.next
                )
            components_state[b.component] = ComponentState(
                version=b.next,
                tag=tag_name,
                tag_sha=None,
            )
        state_obj = State(
            version=STATE_SCHEMA_VERSION,
            git_head=head_before,
            git_head_short=head_before[:7] if head_before else "",
            timestamp=now_iso(),
            components=components_state,
        )
        write_state(state_path, state_obj)
        if state_path not in written:
            written.append(state_path)

    sign_commits_flag = sign or config.project.sign_commits
    sign_tags_flag = sign or config.project.sign_tags

    # post_bump hooks: run after every file write (bump_files, mirrors,
    # changelog, state) so commands like `uv lock`, `npm install
    # --package-lock-only`, `cargo update --workspace`, `helm dependency
    # update` see the new pyproject.toml / package.json / Chart.yaml /
    # Cargo.toml. Files modified by hooks are auto-detected and folded
    # into ``written`` so they ride the release commit.
    #
    # Detection compares content hashes - not just the dirty-paths set -
    # because the entry point is typically ``uv run multicz bump``, and
    # ``uv run`` re-syncs the venv (which can rewrite ``uv.lock``) before
    # multicz code runs at all. By the time we snapshot, uv.lock is
    # already in the dirty set; a set diff would miss the *second*
    # rewrite the post_bump hook performs against the new pyproject. The
    # hash comparison catches it.
    if not dry_run and applied:
        hook_components = [b.component for b in applied if config.components[b.component].post_bump]
        policy_allows = config.project.post_bump_policy == "allow"
        if hook_components and not policy_allows and not no_post_bump:
            # Configured hooks but policy denies them: warn loudly.
            # Pass --no-post-bump to silence this warning in CI.
            err.print(
                f"[yellow]post_bump hooks skipped[/] for "
                f"{', '.join(hook_components)}: "
                f'set [cyan]project.post_bump_policy = "allow"[/] in '
                f"multicz.toml to enable, or pass [cyan]--no-post-bump[/] to "
                f"silence this warning."
            )
        elif hook_components and policy_allows and not no_post_bump:
            before_dirty = _porcelain_paths(repo)
            before_hashes: dict[str, str | None] = {
                relpath: _hash_file(repo / relpath) for relpath in before_dirty
            }
            for name in hook_components:
                for command in config.components[name].post_bump:
                    _run_post_bump_hook(repo, command)
            after_dirty = _porcelain_paths(repo)
            hook_modified: set[str] = {
                relpath
                for relpath in after_dirty
                if relpath not in before_dirty
                or _hash_file(repo / relpath) != before_hashes.get(relpath)
            }
            for relpath in sorted(hook_modified):
                path = (repo / relpath).resolve()
                if path.is_file() and path not in written:
                    written.append(path)

    if not dry_run and commit and written:
        rel_paths = [str(p.relative_to(repo)) for p in written]
        _git(repo, "add", "--", *rel_paths)
        if commit_message is not None:
            msg = commit_message  # CLI override is verbatim, no placeholders
        else:
            msg = _release_commit_message(applied, config.project.release_commit_message)
        commit_args = ["commit", "-m", msg]
        if sign_commits_flag:
            commit_args.insert(1, "-S")  # before -m so git accepts it
        _git(repo, *commit_args)
        commit_sha = _git(repo, "rev-parse", "HEAD").strip()

    tags_created: list[str] = []
    if not dry_run and tag:
        for b in applied:
            tag_name = config.tag_format_for(b.component).format(
                component=b.component, version=b.next
            )
            tag_args = ["tag"]
            if sign_tags_flag:
                # -s creates a signed annotated tag; -m supplies the message.
                tag_args.append("-s")
            tag_args.extend(["-m", f"{b.component} {b.next}", tag_name])
            _git(repo, *tag_args)
            tags_created.append(tag_name)

    if not dry_run and push:
        _git(repo, "push", "--follow-tags")
        pushed = True

    git_summary = GitSummary(
        commit_sha=commit_sha,
        tags=tuple(tags_created),
        pushed=pushed,
        signed_commit=bool(sign_commits_flag and commit_sha),
        signed_tags=bool(sign_tags_flag and tags_created),
    )
    result = BumpResult(
        bumps=tuple(applied),
        dry_run=dry_run,
        git=git_summary,
        changelogs=tuple(changelogs_updated),
    )

    # Write the markdown summary for both --output json and --output text
    # so a CI step can simultaneously capture JSON for jq AND populate
    # $GITHUB_STEP_SUMMARY in the same invocation.
    if summary is not None:
        presenters.append_bump_summary(summary, result, config)

    presenters.render_bump_result(result, config, output=output, violations=violations)
