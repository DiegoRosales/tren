"""Pick source files for one live batch.

The ``A`` key runs fzf over the source files under the session root. So does
``ctrl+f`` inside the ``a`` input. fzf prints the selected paths as
NUL-separated bytes, and the app merges them into one candidate manifest.
fzf is optional: a session without it falls back to the typed ``a`` input.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

from .importer import SOURCE_SUFFIXES

# Directories that never hold a source file the user wants: version control,
# caches and build output. The walk prunes them, so a large tree stays quick.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".cache",
        "cache",
        ".venv",
        "venv",
        "build",
        "obj",
        "__pycache__",
        "node_modules",
        "target",
    }
)

HEADER = "tab: add, enter: apply"


class PickerError(RuntimeError):
    """fzf could not start, or it exited with an error."""

# Show the first module declaration in the file. fzf runs this through a
# shell and substitutes the selected path for {}.
PREVIEW = (
    "grep -n -m1 -E '^[[:space:]]*module[[:space:]]' -- {} "
    "|| echo 'no module declaration'"
)


def fzf_path() -> Path | None:
    """The ``fzf`` that PATH resolves, or None when there is none."""
    found = shutil.which("fzf")
    return Path(found) if found else None


def source_candidates(
    root: str | Path, *, skip: Iterable[str | Path] = ()
) -> list[Path]:
    """Every ``.sv`` and ``.v`` file under root, sorted, as absolute paths.

    The walk skips the directories in ``SKIP_DIRS``. ``skip`` names further
    directories, such as the session cache. A symlinked directory is not
    followed, so a link cycle cannot hang the picker.
    """
    root = Path(root).resolve()
    skipped = {Path(path).resolve() for path in skip}
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in SKIP_DIRS and (current / name).resolve() not in skipped
        )
        found.extend(
            current / name
            for name in filenames
            if Path(name).suffix in SOURCE_SUFFIXES
        )
    return sorted(found)


def fzf_command(fzf: str | Path) -> list[str]:
    """The fzf command line: multi-select, NUL I/O, and a module preview.

    Tab adds a file to the selection and enter commits the batch.
    """
    return [
        str(fzf),
        "--multi",
        "--read0",
        "--print0",
        "--header",
        HEADER,
        "--preview",
        PREVIEW,
        "--preview-window",
        "up:3:wrap",
    ]


def selection_from_output(output: str, root: str | Path) -> list[Path]:
    """Resolve the NUL-separated paths fzf printed against root."""
    root = Path(root).resolve()
    paths: list[Path] = []
    for item in output.split("\0"):
        if not item:
            continue
        path = Path(item)
        if not path.is_absolute():
            path = root / path
        paths.append(path.resolve())
    return paths


def pick_sources(
    root: str | Path,
    *,
    skip: Iterable[str | Path] = (),
    fzf: str | Path | None = None,
) -> list[Path] | None:
    """Run fzf over the source files under root.

    Return the selected paths, or None when the user aborts or accepts no
    match. Return an empty list when root has no source file. Raise
    ``PickerError`` when fzf cannot start or exits with an error.

    Filenames can hold bytes that are not valid UTF-8. The subprocess
    round-trips them through surrogate escapes instead of failing the picker.
    """
    root = Path(root).resolve()
    executable = fzf_path() if fzf is None else Path(fzf)
    if executable is None:
        raise PickerError("fzf not found")
    candidates = source_candidates(root, skip=skip)
    if not candidates:
        return []
    lines = [os.path.relpath(path, root) for path in candidates]
    try:
        proc = subprocess.run(
            fzf_command(executable),
            cwd=root,
            input="\0".join(lines) + "\0",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
    except OSError as exc:
        raise PickerError(f"could not run fzf: {exc}") from exc
    if proc.returncode in (1, 130):
        return None
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        reason = detail[0] if detail else f"exit status {proc.returncode}"
        raise PickerError(f"fzf failed: {reason}")
    return selection_from_output(proc.stdout, root)
