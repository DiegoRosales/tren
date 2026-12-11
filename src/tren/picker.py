"""Pick files with fzf.

``pick_sources`` runs the multi-select source picker for one live batch. The
``A`` key and ``ctrl+f`` inside the ``a`` input use it. ``pick_paths`` runs a
single-select path picker for the welcome screen, so the user can choose a
project, an RTL file or a design file without typing the path.

fzf prints the selected paths as NUL-separated bytes, so a filename that is
not valid UTF-8 still round-trips. fzf is optional: a session without it falls
back to the typed input.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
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
PATH_HEADER = "enter: select"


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


def _walk(root: Path, skip: Iterable[str | Path]) -> Iterator[tuple[Path, list[str]]]:
    """Walk root once, in sorted directory order, and prune the skipped trees.

    A symlinked directory is not followed, so a link cycle cannot hang the
    walk. The names in each directory are sorted, so one walk is repeatable.
    """
    root = Path(root).resolve()
    skipped = {Path(path).resolve() for path in skip}
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in SKIP_DIRS and (current / name).resolve() not in skipped
        )
        yield current, sorted(filenames)


def iter_source_candidates(
    root: str | Path, *, skip: Iterable[str | Path] = ()
) -> Iterator[Path]:
    """Yield every ``.sv`` and ``.v`` file under root in walk order.

    The walk skips the directories in ``SKIP_DIRS``. ``skip`` names further
    directories, such as the session cache.
    """
    for current, filenames in _walk(Path(root), skip):
        for name in filenames:
            if Path(name).suffix in SOURCE_SUFFIXES:
                yield current / name


def source_candidates(
    root: str | Path, *, skip: Iterable[str | Path] = ()
) -> list[Path]:
    """Every ``.sv`` and ``.v`` file under root, sorted, as absolute paths.

    The walk skips the directories in ``SKIP_DIRS``. ``skip`` names further
    directories, such as the session cache. A symlinked directory is not
    followed, so a link cycle cannot hang the picker.
    """
    return sorted(iter_source_candidates(root, skip=skip))


def fzf_command(fzf: str | Path, *, query: str | None = None) -> list[str]:
    """The fzf command line: multi-select, NUL I/O, and a module preview.

    Tab adds a file to the selection and enter commits the batch. ``query``
    fills the search box at start, so the picker opens on the matching file.
    fzf reads a trailing ``$`` as a suffix anchor, and a SystemVerilog module
    name can end in ``$``. A literal search keeps that name.
    """
    command = [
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
    if query:
        command.append(f"--query={query}")
        if query.endswith("$"):
            command.append("--no-extended")
    return command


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


def iter_path_candidates(
    root: str | Path,
    *,
    suffixes: Iterable[str] = (),
    include_dirs: bool = False,
    skip: Iterable[str | Path] = (),
    exclude: Callable[[Path], bool] | None = None,
) -> Iterator[Path]:
    """Yield every path under root that matches, in walk order.

    A suffix matches when the file name ends with it, so a compound suffix
    such as ``.tren.toml`` works. A suffix without a leading dot gets one.
    ``include_dirs`` adds every directory below the root, except the root
    itself. ``exclude`` drops a path that the caller cannot open, such as the
    bare ``.tren.toml`` project configuration file.
    """
    root = Path(root).resolve()
    wanted = tuple(
        suffix if suffix.startswith(".") else f".{suffix}"
        for suffix in suffixes
    )
    for current, filenames in _walk(root, skip):
        if include_dirs and current != root:
            yield current
        for name in filenames:
            path = current / name
            if exclude is not None and exclude(path):
                continue
            if any(name.endswith(suffix) for suffix in wanted):
                yield path


def path_candidates(
    root: str | Path,
    *,
    suffixes: Iterable[str] = (),
    include_dirs: bool = False,
    skip: Iterable[str | Path] = (),
    exclude: Callable[[Path], bool] | None = None,
) -> list[Path]:
    """Every file under root with a matching suffix, sorted, as absolute paths.

    A suffix matches when the file name ends with it, so a compound suffix
    such as ``.tren.toml`` works. A suffix without a leading dot gets one.
    ``include_dirs`` adds every directory below the root, except the root
    itself. ``exclude`` drops a path that the caller cannot open, such as the
    bare ``.tren.toml`` project configuration file. The walk skips
    ``SKIP_DIRS`` and the directories in ``skip``, and it does not follow a
    symlinked directory.
    """
    return sorted(
        iter_path_candidates(
            root,
            suffixes=suffixes,
            include_dirs=include_dirs,
            skip=skip,
            exclude=exclude,
        )
    )


def path_fzf_command(fzf: str | Path) -> list[str]:
    """The single-select fzf command line: NUL I/O and a select header.

    Without ``--multi``, enter prints one path and ends the picker.
    """
    return [
        str(fzf),
        "--read0",
        "--print0",
        "--header",
        PATH_HEADER,
    ]


def _run_picker(
    command: list[str],
    root: Path,
    candidates: Iterator[Path],
) -> list[Path] | None:
    """Run fzf and feed the candidates while it starts.

    The feeder runs in its own thread, so fzf shows its interface before the
    walk ends. The walk already pruned the trees in ``SKIP_DIRS``. When the
    walk finds no candidate, the feeder stops fzf and the result is an empty
    list.
    """
    try:
        proc = subprocess.Popen(
            command,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
        )
    except OSError as exc:
        raise PickerError(f"could not run fzf: {exc}") from exc
    stdin = proc.stdin
    if stdin is None:
        raise PickerError("could not open fzf input")
    # communicate() must not close the pipe that the feeder still writes to.
    proc.stdin = None
    empty = threading.Event()
    stopped = threading.Event()
    failure: list[Exception] = []

    def feed() -> None:
        count = 0
        try:
            for path in candidates:
                if stopped.is_set():
                    return
                stdin.write(os.path.relpath(path, root))
                stdin.write("\0")
                # A flush per path lets fzf show the first matches at once.
                stdin.flush()
                count += 1
        except (BrokenPipeError, ValueError):
            return
        except Exception as exc:  # Stop fzf, then report the walk failure.
            failure.append(exc)
            try:
                proc.terminate()
            except OSError:
                pass
        finally:
            try:
                stdin.close()
            except (BrokenPipeError, ValueError):
                pass
        if count == 0 and not failure:
            empty.set()
            # Give fzf a moment to report its own failure before we stop it.
            deadline = time.monotonic() + 0.25
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

    feeder = threading.Thread(
        target=feed, name="tren-picker-feed", daemon=True
    )
    feeder.start()
    stdout, stderr = proc.communicate()
    # Stop the walk, but do not wait for a slow directory listing to end.
    stopped.set()
    feeder.join(timeout=0.25)
    if failure:
        raise PickerError(f"could not read {root}: {failure[0]}")
    if empty.is_set() and proc.returncode in (0, 1, 130, -15):
        return []
    if proc.returncode in (1, 130):
        return None
    if proc.returncode != 0:
        detail = (stderr or "").strip().splitlines()
        reason = detail[0] if detail else f"exit status {proc.returncode}"
        raise PickerError(f"fzf failed: {reason}")
    return selection_from_output(stdout, root)


def pick_paths(
    root: str | Path,
    *,
    suffixes: Iterable[str],
    include_dirs: bool = False,
    skip: Iterable[str | Path] = (),
    exclude: Callable[[Path], bool] | None = None,
    fzf: str | Path | None = None,
) -> list[Path] | None:
    """Run fzf over the matching paths under root.

    Return the selected paths, or None when the user aborts. Return an empty
    list when root has no matching path. Raise ``PickerError`` when fzf cannot
    start or exits with an error. ``exclude`` drops paths the caller cannot
    open, such as the bare ``.tren.toml`` project configuration file.
    """
    root = Path(root).resolve()
    executable = fzf_path() if fzf is None else Path(fzf)
    if executable is None:
        raise PickerError("fzf not found")
    candidates = iter_path_candidates(
        root,
        suffixes=suffixes,
        include_dirs=include_dirs,
        skip=skip,
        exclude=exclude,
    )
    return _run_picker(path_fzf_command(executable), root, candidates)


def pick_sources(
    root: str | Path,
    *,
    skip: Iterable[str | Path] = (),
    fzf: str | Path | None = None,
    query: str | None = None,
) -> list[Path] | None:
    """Run fzf over the source files under root.

    Return the selected paths, or None when the user aborts or accepts no
    match. Return an empty list when root has no source file. Raise
    ``PickerError`` when fzf cannot start or exits with an error. ``query``
    fills the search box at start, so a module name selects its file.

    Filenames can hold bytes that are not valid UTF-8. The subprocess
    round-trips them through surrogate escapes instead of failing the picker.
    """
    root = Path(root).resolve()
    executable = fzf_path() if fzf is None else Path(fzf)
    if executable is None:
        raise PickerError("fzf not found")
    return _run_picker(
        fzf_command(executable, query=query),
        root,
        iter_source_candidates(root, skip=skip),
    )
