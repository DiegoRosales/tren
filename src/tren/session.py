"""Project state for a live design session.

A `Project` pairs the design with the manifest that produced it. The TUI
receives this state once; later work adds source files and re-elaborates.
`manifest_path` is None when the manifest lives only in memory.
`design_path` names the `.tren.toml` design file the session opened or
wrote; None when the session has no design file yet. `design_root` is the
root directory that file names, so a later write keeps the key.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .ir import Design
from .manifest import Manifest


@dataclass(frozen=True)
class Project:
    """The design, its inputs and where the design file is written."""

    manifest: Manifest
    design: Design
    root: Path
    cache: Path
    manifest_path: Path | None = None
    design_path: Path | None = None
    design_root: Path | None = None
