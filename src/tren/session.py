"""Project state for a live design session.

A `Project` pairs the design with the manifest that produced it. The TUI
receives this state once; later work adds source files and re-elaborates.
`manifest_path` is None when the manifest lives only in memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .ir import Design
from .manifest import Manifest


@dataclass(frozen=True)
class Project:
    """The design, its inputs and where the manifest is written."""

    manifest: Manifest
    design: Design
    root: Path
    cache: Path
    manifest_path: Path | None = None
