# SPDX-License-Identifier: MIT
# Copyright (c) 2025 Chris <goabonga@pm.me>

"""multicz config: schema (models.py) + source loading (sources.py) +
path-to-component matching (components.py)."""

from __future__ import annotations

from .components import ComponentMatcher
from .includes import COMPONENT_FILENAME, resolve_includes
from .models import (
    Artifact,
    ChangelogSection,
    CheckedComponent,
    Component,
    Config,
    DebianChangelogWriter,
    FileKey,
    Mirror,
    ProjectSettings,
    Writer,
    _default_changelog_sections,
)
from .sources import (
    CONFIG_FILENAME,
    CONFIG_SOURCES,
    ConfigSource,
    MulticzTomlSource,
    PackageJsonSource,
    PyprojectSource,
    find_config,
    load_config,
)

__all__ = [
    "COMPONENT_FILENAME",
    "CONFIG_FILENAME",
    "CONFIG_SOURCES",
    "Artifact",
    "ChangelogSection",
    "CheckedComponent",
    "Component",
    "ComponentMatcher",
    "Config",
    "ConfigSource",
    "DebianChangelogWriter",
    "FileKey",
    "Mirror",
    "MulticzTomlSource",
    "PackageJsonSource",
    "ProjectSettings",
    "PyprojectSource",
    "Writer",
    "_default_changelog_sections",
    "find_config",
    "load_config",
    "resolve_includes",
]
