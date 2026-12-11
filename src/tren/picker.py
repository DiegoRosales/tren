"""Pick files with fzf.

``pick_sources`` runs the multi-select source picker for one live batch. The
``A`` key and ``ctrl+f`` inside the ``a`` input use it. ``pick_paths`` runs a
single-select path picker for the welcome screen, so the user can choose a
project, an RTL file or a design file without typing the path.

Both pickers offer git mode when the root is inside a git work tree: ctrl+g
toggles between every file under the root and the files that git tracks.
``picker.git_mode`` starts the picker in git mode. The toggle reloads the
list inside fzf, and ``python -m tren.picker`` lists the reload candidates
with the same rules as the first list.

fzf prints the selected paths as NUL-separated bytes, so a filename that is
not valid UTF-8 still round-trips. fzf is optional: a session without it falls
back to the typed input.
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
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
GIT_TOGGLE = "ctrl-g"
# The directory that holds the running package. A packaged tren adds its
# site-packages inside the launcher, so a bare python cannot import tren.
# The reload script puts this directory on PYTHONPATH for the lister.
PACKAGE_ROOT = Path(__file__).resolve().parent.parent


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


def _normalise_suffixes(suffixes: Iterable[str]) -> tuple[str, ...]:
    """Suffixes with a leading dot, so a compound suffix stays whole."""
    return tuple(
        suffix if suffix.startswith(".") else f".{suffix}"
        for suffix in suffixes
    )


def _basename_excluder(
    names: Iterable[str],
) -> Callable[[Path], bool] | None:
    """A filter that drops the given file names, or None when empty."""
    wanted = frozenset(names)
    if not wanted:
        return None
    return lambda path: Path(path).name in wanted


def _under(path: Path, directory: Path) -> bool:
    """True when path is inside directory, or is directory itself."""
    try:
        path.relative_to(directory)
    except ValueError:
        return False
    return True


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


def _git_run(
    root: Path, *arguments: str
) -> subprocess.CompletedProcess[bytes] | None:
    """Run git in root and capture its bytes, or None when git cannot run."""
    if shutil.which("git") is None:
        return None
    try:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True,
        )
    except OSError:
        return None


def git_work_tree(root: str | Path) -> bool:
    """True when git is on PATH and root is inside a git work tree."""
    proc = _git_run(Path(root), "rev-parse", "--is-inside-work-tree")
    return (
        proc is not None
        and proc.returncode == 0
        and proc.stdout.strip() == b"true"
    )


def iter_git_candidates(
    root: str | Path,
    *,
    suffixes: Iterable[str],
    skip: Iterable[str | Path] = (),
    exclude_basenames: Iterable[str] = (),
) -> Iterator[Path]:
    """Yield the files that git tracks under root and that match a suffix.

    ``root`` may sit below the work tree root. git lists only the files at or
    below the current directory, so one call covers the picker's tree. A
    tracked path that is missing from the work tree is not a candidate. The
    suffix rule matches ``iter_path_candidates``: a file matches when its
    name ends with the suffix, so a compound suffix such as ``.tren.toml``
    works.

    git mode lists files only. A directory cannot be tracked, so a caller
    that asks for directories receives the matching files instead.
    """
    root = Path(root).resolve()
    wanted = tuple(
        suffix for suffix in _normalise_suffixes(suffixes) if suffix != "."
    )
    if not wanted:
        return
    proc = _git_run(
        root,
        "ls-files",
        "-z",
        "--",
        *(f"*{suffix}" for suffix in wanted),
    )
    if proc is None or proc.returncode != 0:
        return
    skipped = tuple(Path(path).resolve() for path in skip)
    exclude = _basename_excluder(exclude_basenames)
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        path = root / os.fsdecode(raw)
        if skipped and any(_under(path.resolve(), s) for s in skipped):
            continue
        if exclude is not None and exclude(path):
            continue
        if path.is_file():
            yield path


def source_candidates(
    root: str | Path, *, skip: Iterable[str | Path] = ()
) -> list[Path]:
    """Every ``.sv`` and ``.v`` file under root, sorted, as absolute paths.

    The walk skips the directories in ``SKIP_DIRS``. ``skip`` names further
    directories, such as the session cache. A symlinked directory is not
    followed, so a link cycle cannot hang the picker.
    """
    return sorted(iter_source_candidates(root, skip=skip))


def fzf_command(
    fzf: str | Path,
    *,
    query: str | None = None,
    bind: str | None = None,
    header: str = HEADER,
) -> list[str]:
    """The fzf command line: multi-select, NUL I/O, and a module preview.

    Tab adds a file to the selection and enter commits the batch. ``query``
    fills the search box at start, so the picker opens on the matching file.
    fzf reads a trailing ``$`` as a suffix anchor, and a SystemVerilog module
    name can end in ``$``. A literal search keeps that name. ``bind`` adds
    key bindings, and ``header`` replaces the default header.
    """
    command = [
        str(fzf),
        "--multi",
        "--read0",
        "--print0",
        "--header",
        header,
        "--preview",
        PREVIEW,
        "--preview-window",
        "up:3:wrap",
    ]
    if bind:
        command.append(f"--bind={bind}")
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
    exclude_basenames: Iterable[str] = (),
) -> Iterator[Path]:
    """Yield every path under root that matches, in walk order.

    A suffix matches when the file name ends with it, so a compound suffix
    such as ``.tren.toml`` works. A suffix without a leading dot gets one.
    ``include_dirs`` adds every directory below the root, except the root
    itself. ``exclude_basenames`` drops paths with those names, such as the
    bare ``.tren.toml`` project configuration file.
    """
    root = Path(root).resolve()
    wanted = _normalise_suffixes(suffixes)
    exclude = _basename_excluder(exclude_basenames)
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
    exclude_basenames: Iterable[str] = (),
) -> list[Path]:
    """Every file under root with a matching suffix, sorted, as absolute paths.

    A suffix matches when the file name ends with it, so a compound suffix
    such as ``.tren.toml`` works. A suffix without a leading dot gets one.
    ``include_dirs`` adds every directory below the root, except the root
    itself. ``exclude_basenames`` drops paths with those names, such as the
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
            exclude_basenames=exclude_basenames,
        )
    )


def path_fzf_command(
    fzf: str | Path,
    *,
    bind: str | None = None,
    header: str = PATH_HEADER,
) -> list[str]:
    """The single-select fzf command line: NUL I/O and a select header.

    Without ``--multi``, enter prints one path and ends the picker. ``bind``
    adds key bindings, and ``header`` replaces the default header.
    """
    command = [
        str(fzf),
        "--read0",
        "--print0",
        "--header",
        header,
    ]
    if bind:
        command.append(f"--bind={bind}")
    return command


@dataclass(frozen=True)
class CandidateSpec:
    """What one picker lists, so a reload can list the same set again."""

    root: Path
    suffixes: tuple[str, ...]
    include_dirs: bool = False
    skip: tuple[Path, ...] = ()
    exclude_basenames: tuple[str, ...] = ()


def _lister_arguments(
    spec: CandidateSpec, *, git: bool
) -> list[str]:
    """The command line that lists the candidates of one mode."""
    arguments = [
        sys.executable,
        "-m",
        "tren.picker",
        "--root",
        str(spec.root),
    ]
    if git:
        arguments.append("--git")
    for suffix in spec.suffixes:
        arguments.extend(["--suffix", suffix])
    if spec.include_dirs:
        arguments.append("--include-dirs")
    for path in spec.skip:
        arguments.extend(["--skip", str(path)])
    for name in spec.exclude_basenames:
        arguments.extend(["--exclude-basename", name])
    return arguments


def _git_header(base: str) -> str:
    """The header for a picker that offers the ctrl+g toggle.

    The hint names both modes, so it stays true in either one. The list
    shows the active mode without a second process that races the reload.
    """
    return f"{base}  |  ctrl+g: tracked / all files"


def _write_script(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _write_toggle(
    directory: Path,
    spec: CandidateSpec,
    *,
    initial_git: bool,
) -> str:
    """Write the ctrl+g toggle script and return the fzf bind.

    The script keeps the mode in a flag file and replaces the fzf list with
    the other mode. The reload streams the new list as the lister finds
    files, the same way the first list fills.
    """
    flag = directory / "git.flag"
    if initial_git:
        flag.touch()
    toggle = directory / "toggle.sh"
    all_command = shlex.join(_lister_arguments(spec, git=False))
    git_command = shlex.join(_lister_arguments(spec, git=True))
    _write_script(
        toggle,
        "#!/bin/sh\n"
        "set -eu\n"
        f"export PYTHONPATH={shlex.quote(str(PACKAGE_ROOT))}"
        '"${PYTHONPATH:+:$PYTHONPATH}"\n'
        'directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\n'
        'if [ -e "$directory/git.flag" ]; then\n'
        '    rm -f "$directory/git.flag"\n'
        f"    exec {all_command}\n"
        "fi\n"
        ': > "$directory/git.flag"\n'
        f"exec {git_command}\n",
    )
    return f"{GIT_TOGGLE}:reload({shlex.quote(str(toggle))})"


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


def _toggle_for(
    directory: Path,
    spec: CandidateSpec,
    *,
    git_mode: bool,
    base_header: str,
) -> tuple[str | None, str]:
    """The ctrl+g bind and the start header for one picker run.

    git mode needs the work tree and the git binary. Without them the picker
    lists every file and has no toggle.
    """
    if not git_work_tree(spec.root):
        return None, base_header
    bind = _write_toggle(directory, spec, initial_git=git_mode)
    return bind, _git_header(base_header)


def pick_paths(
    root: str | Path,
    *,
    suffixes: Iterable[str],
    include_dirs: bool = False,
    skip: Iterable[str | Path] = (),
    exclude_basenames: Iterable[str] = (),
    fzf: str | Path | None = None,
    git_mode: bool = False,
) -> list[Path] | None:
    """Run fzf over the matching paths under root.

    Return the selected paths, or None when the user aborts. Return an empty
    list when root has no matching path. Raise ``PickerError`` when fzf cannot
    start or exits with an error. ``exclude_basenames`` drops paths with those
    names, such as the bare ``.tren.toml`` project configuration file.

    Inside a git work tree, ctrl+g toggles git mode. ``git_mode`` starts the
    picker in that mode. git mode lists tracked files only, so a request for
    directories returns files.
    """
    root = Path(root).resolve()
    executable = fzf_path() if fzf is None else Path(fzf)
    if executable is None:
        raise PickerError("fzf not found")
    suffixes = tuple(suffixes)
    exclude_basenames = tuple(exclude_basenames)
    skip = tuple(Path(path) for path in skip)
    spec = CandidateSpec(
        root=root,
        suffixes=suffixes,
        include_dirs=include_dirs,
        skip=skip,
        exclude_basenames=exclude_basenames,
    )
    with tempfile.TemporaryDirectory(prefix="tren-picker-") as directory:
        bind, header = _toggle_for(
            Path(directory),
            spec,
            git_mode=git_mode,
            base_header=PATH_HEADER,
        )
        if git_mode and bind is not None:
            candidates = iter_git_candidates(
                root,
                suffixes=suffixes,
                skip=skip,
                exclude_basenames=exclude_basenames,
            )
        else:
            candidates = iter_path_candidates(
                root,
                suffixes=suffixes,
                include_dirs=include_dirs,
                skip=skip,
                exclude_basenames=exclude_basenames,
            )
        return _run_picker(
            path_fzf_command(executable, bind=bind, header=header),
            root,
            candidates,
        )


def pick_sources(
    root: str | Path,
    *,
    skip: Iterable[str | Path] = (),
    fzf: str | Path | None = None,
    query: str | None = None,
    git_mode: bool = False,
) -> list[Path] | None:
    """Run fzf over the source files under root.

    Return the selected paths, or None when the user aborts or accepts no
    match. Return an empty list when root has no source file. Raise
    ``PickerError`` when fzf cannot start or exits with an error. ``query``
    fills the search box at start, so a module name selects its file.

    Inside a git work tree, ctrl+g toggles git mode. ``git_mode`` starts the
    picker in that mode, which lists tracked source files only.

    Filenames can hold bytes that are not valid UTF-8. The subprocess
    round-trips them through surrogate escapes instead of failing the picker.
    """
    root = Path(root).resolve()
    executable = fzf_path() if fzf is None else Path(fzf)
    if executable is None:
        raise PickerError("fzf not found")
    skip = tuple(Path(path) for path in skip)
    spec = CandidateSpec(
        root=root,
        suffixes=SOURCE_SUFFIXES,
        skip=skip,
    )
    with tempfile.TemporaryDirectory(prefix="tren-picker-") as directory:
        bind, header = _toggle_for(
            Path(directory),
            spec,
            git_mode=git_mode,
            base_header=HEADER,
        )
        if git_mode and bind is not None:
            candidates = iter_git_candidates(
                root, suffixes=SOURCE_SUFFIXES, skip=skip
            )
        else:
            candidates = iter_source_candidates(root, skip=skip)
        return _run_picker(
            fzf_command(
                executable, query=query, bind=bind, header=header
            ),
            root,
            candidates,
        )


def _write_candidates(candidates: Iterable[Path], root: Path) -> None:
    """Print the candidates as NUL-separated paths relative to root."""
    output = sys.stdout.buffer
    for path in candidates:
        output.write(os.fsencode(os.path.relpath(path, root)))
        output.write(b"\0")
    output.flush()


def main(argv: Sequence[str] | None = None) -> int:
    """List picker candidates for one fzf reload.

    fzf runs this through the ctrl+g toggle. The options mirror the picker
    that started fzf, so a reload lists the same set of files under the other
    mode: tracked files with ``--git``, every file under root without it.
    """
    parser = argparse.ArgumentParser(
        prog="python -m tren.picker",
        description="List the candidates of one fzf picker mode.",
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument(
        "--git", action="store_true", help="list git-tracked files only"
    )
    parser.add_argument(
        "--suffix", action="append", default=[],
        help="keep file names that end with this suffix (repeatable)",
    )
    parser.add_argument(
        "--include-dirs", action="store_true",
        help="also list directories below root",
    )
    parser.add_argument(
        "--skip", type=Path, action="append", default=[],
        help="do not list files under this directory (repeatable)",
    )
    parser.add_argument(
        "--exclude-basename", action="append", default=[],
        help="drop files with this name (repeatable)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    suffixes = tuple(args.suffix)
    skip = tuple(args.skip)
    exclude_basenames = tuple(args.exclude_basename)
    if args.git:
        candidates: Iterator[Path] = iter_git_candidates(
            root,
            suffixes=suffixes,
            skip=skip,
            exclude_basenames=exclude_basenames,
        )
    else:
        candidates = iter_path_candidates(
            root,
            suffixes=suffixes,
            include_dirs=args.include_dirs,
            skip=skip,
            exclude_basenames=exclude_basenames,
        )
    _write_candidates(candidates, root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
