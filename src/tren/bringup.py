"""One-command bringup: target -> manifest -> IR -> TUI.

``tren open <target>`` takes a source tree to the explorer in one step. The
target is either a manifest (a JSON manifest or a ``.tren.toml`` design file)
or anything an importer accepts (``.f`` filelist, ``.sv``/``.v`` file, source
directory, Vivado ``.xpr``). A repeated ``-f``/``--file`` option lists the
sources instead of a target. A source target is imported in memory; the
manifest is written only when ``--out`` is given. The elaborator then runs
in-process and the TUI opens the result.

With no target and no ``-f`` option, a terminal opens the welcome screen
(``tren.welcome``) instead. Its selection returns to the same load path.

The two subcommands stay available for scripted, non-interactive use:
``tren import`` writes a manifest and ``tren elaborate`` builds only the IR.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

from . import log
from .config import Config, ConfigError, load_config
from .designfile import (
    DESIGN_SUFFIX,
    design_file_root,
    is_design_file,
    is_project_config_name,
    load_manifest,
    write_design_file,
)
from .elaborate import (
    IrCache,
    design_summary,
    elaborate,
    report_failure,
    tool_failure_message,
    write_error_log,
)
from .importer import import_manifest, import_sources, parse_define, parse_param
from .ir import Design
from .manifest import Manifest
from .recent import RecentStore
from .vivado import find_project_xpr
from .welcome import LaunchRequest, WelcomeApp, can_run_tui


def is_manifest_target(target: str | Path) -> bool:
    """A manifest target is an existing JSON manifest or a design file.

    All other targets are imported.
    """
    target = Path(target)
    return is_design_file(target) or (
        target.is_file() and target.suffix == ".json"
    )


def _manifest_out_path(out: str | Path) -> Path:
    """Resolve ``--out``; an existing directory receives ``manifest.json``."""
    path = Path(out).resolve()
    return path / "manifest.json" if path.is_dir() else path


def _resolved_path(path: str | Path | None) -> Path | None:
    """Resolve a command-line path from the invocation directory.

    The session can move to a design root later. A path the user typed must
    keep the directory it was typed in, so resolve it first. None stays None.
    """
    return None if path is None else Path(path).resolve()


def _write_manifest_file(manifest: Manifest, path: Path, root: Path) -> None:
    """Write a design file for a ``.tren.toml`` name, else a JSON manifest.

    The bare ``.tren.toml`` name raises ValueError: it is the project
    configuration file, not a design file.
    """
    if is_project_config_name(path):
        raise ValueError(
            f"{path}: {DESIGN_SUFFIX} is the project configuration file, "
            "not a design file; add a name before the suffix"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_design_file(path):
        write_design_file(manifest, path, root)
    else:
        manifest.write(path)


def opened_design_file(target: str | Path | None) -> Path | None:
    """The design file a target opens, or None when it does not open one.

    A ``.tren.toml`` target names its design file when the file exists. A
    directory that holds exactly one design file names that file. A ``.f``
    filelist, a source file, a JSON manifest, and a directory with no design
    file or more than one design file name none. A directory with an `.xpr`
    names none: the Vivado importer opens that project instead. The result
    is absolute: the TUI resolves a relative input against the session root,
    which can differ from the invocation directory.
    """
    if target is None:
        return None
    target = Path(target)
    if target.is_dir():
        if find_project_xpr(target) is not None:
            return None
        design_files = sorted(
            p for p in target.glob("*.tren.toml")
            if not is_project_config_name(p)
        )
        if len(design_files) == 1:
            return design_files[0].resolve()
        return None
    if is_design_file(target) and target.is_file():
        return target.resolve()
    return None


def opened_design_root(target: str | Path | None) -> Path | None:
    """The root directory the design file a target opens names, or None.

    The file's ``root`` key anchors its relative paths and the working
    directory of the opened session. A target that opens no design file, or a
    file with no root key, names none.
    """
    path = opened_design_file(target)
    if path is None:
        return None
    return design_file_root(path)


def _anchor_design_root(
    request: LaunchRequest,
    args: argparse.Namespace,
    warnings: list[str],
) -> tuple[LaunchRequest, Path | None]:
    """Name the root a target's design file declares; return the request.

    A relative target becomes absolute before the session moves, so the later
    lookups stay valid. The request root becomes the design root, so the
    tools and the paths in memory share the anchor. A different ``--root``
    cannot win over the file, so it adds a warning. The caller moves to the
    root only after the load succeeds.
    """
    root = opened_design_root(request.target)
    if root is None:
        return request, None
    target = request.target
    if target is not None and not Path(target).is_absolute():
        target = Path(target).resolve()
    request = replace(request, target=target, root=root)
    if args.root_explicit:
        given = Path(args.root).resolve()
        if given != root:
            warnings.append(
                f"the design file root {root} wins over --root {given}"
            )
    return request, root


def _enter_design_root(root: Path | None) -> None:
    """Make the design root the working directory after a successful load."""
    if root is not None:
        os.chdir(root)


def load_target(
    target: str | Path | None = None,
    *,
    files: list[str] | tuple[str, ...] | None = None,
    root: str | Path | None = None,
    cache: str | Path | None = None,
    refresh: bool = False,
    out: str | Path | None = None,
    name: str | None = None,
    top: str | None = None,
    defines: list[tuple[str, str]] | tuple[tuple[str, str], ...] | None = None,
    params: list[tuple[str, str]] | tuple[tuple[str, str], ...] | None = None,
    fmt: str = "auto",
    warnings_out: list[str] | None = None,
) -> tuple[Manifest, Design]:
    """Import (or read) the target, then elaborate it, all in one process.

    ``files`` lists the sources explicitly, as ``-f``/``--file`` does. It
    replaces ``target``; give one or the other. ``root`` is the anchor for
    stored paths and tool invocation (default: current directory); it also
    anchors the paths of a ``.tren.toml`` design file. ``out`` writes the
    imported manifest, or a design file when its name ends with
    ``.tren.toml``; without it the manifest stays in memory.
    ``defines`` and ``params`` are preprocessor defines and top-level
    parameter overrides. Importer warnings go to ``warnings_out`` when
    given, so the caller can show them before the TUI takes the screen.
    """
    root = Path.cwd() if root is None else Path(root)
    if files is not None:
        if target is not None:
            raise ValueError("give a target or -f/--file sources, not both")
        if fmt != "auto":
            raise ValueError("--format does not apply with -f/--file")
        manifest = import_sources(
            files,
            root=root,
            name=name,
            top=top,
            defines=defines,
            params=params,
            warnings_out=warnings_out,
        )
        if out is not None:
            _write_manifest_file(manifest, _manifest_out_path(out), root)
    else:
        if target is None:
            raise ValueError("a target or at least one -f/--file is required")
        target = Path(target)
        if is_manifest_target(target):
            if (
                out is not None
                or name is not None
                or top is not None
                or defines
                or params
                or fmt != "auto"
            ):
                raise ValueError(
                    "--out/--name/--top/--define/--param/--format only apply "
                    "when importing a source target"
                )
            manifest = load_manifest(target, root=root)
            duplicate_params = manifest.duplicate_params()
            duplicate_defines = manifest.duplicate_defines()
            if warnings_out is not None:
                for name, value in duplicate_defines.items():
                    warnings_out.append(
                        f"macro {name} is defined more than once; "
                        f"using the last value {value}"
                    )
                for name, value in duplicate_params.items():
                    warnings_out.append(
                        f"parameter {name} is defined more than once; "
                        f"using the last value {value}"
                    )
            if duplicate_params:
                manifest = replace(
                    manifest, params=tuple(manifest.params_map().items())
                )
            if duplicate_defines:
                manifest = replace(
                    manifest, defines=tuple(manifest.defines_map().items())
                )
        else:
            manifest = import_manifest(
                target,
                root=root,
                name=name,
                top=top,
                defines=defines,
                params=params,
                fmt=fmt,
                warnings_out=warnings_out,
            )
            if out is not None:
                _write_manifest_file(manifest, _manifest_out_path(out), root)
    design = elaborate(
        manifest,
        root,
        cache=IrCache(cache, root=root) if cache is not None else None,
        refresh=refresh,
        warnings_out=warnings_out,
    )
    return manifest, design


def run_tui(
    design: Design,
    root: Path,
    settings: Config | None = None,
    *,
    manifest: Manifest | None = None,
    manifest_path: Path | None = None,
    design_path: Path | None = None,
    design_root: Path | None = None,
    cache: Path | None = None,
    error_log: Path | None = None,
    request: LaunchRequest | None = None,
) -> None:
    """Open the explorer on an elaborated design (a seam for unit tests).

    ``manifest``, ``manifest_path``, ``design_path`` and ``cache`` give the
    app the session state it needs to add sources and write a design file
    later. ``design_root`` is the root the opened design file names, so a
    later write keeps that key. They stay optional for callers that only have
    a design. ``error_log`` is where a live rebuild writes its full failure;
    the CLI's ``--error-log`` reaches it here. ``request`` is the launch
    request that opened the session; the app uses it to keep the recent row
    current.
    """
    from .tui import TrenApp

    TrenApp(
        design,
        root=root,
        settings=settings,
        manifest=manifest,
        manifest_path=manifest_path,
        design_path=design_path,
        design_root=design_root,
        cache=cache,
        error_log=error_log,
        request=request,
    ).run()


def _print_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        print(f"  warning: {warning}", file=sys.stderr)
        log.note(f"warning: {warning}")


def main(argv: list[str] | None = None, *, prog: str = "tren open") -> int:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Import a source target (or read a manifest or design file), "
            "elaborate it and open the TUI. With no target in a terminal, "
            "open the welcome screen."
        ),
    )
    parser.add_argument(
        "target",
        type=Path,
        nargs="?",
        help=(
            "manifest JSON, .tren.toml design file, .f filelist, .sv/.v "
            "file, source directory, or Vivado project"
        ),
    )
    parser.add_argument(
        "-f", "--file", action="append", dest="files", metavar="PATH",
        help="add a source file; repeat the option to list several files",
    )
    parser.add_argument(
        "--root", type=Path, default=None,
        help="anchor for stored relative paths and tools (default: current directory)",
    )
    parser.add_argument(
        "--cache", type=Path, default=None,
        help="IR cache directory (default: the cache.dir setting)",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="rebuild even on a cache hit"
    )
    parser.add_argument(
        "--out", type=Path, default=None,
        help=(
            "write the imported manifest here; a .tren.toml name writes a "
            "design file, a directory writes <dir>/manifest.json "
            "(default: keep it in memory)"
        ),
    )
    parser.add_argument(
        "--error-log", type=Path, default=Path("tren_error.log"),
        help="write the full backend failure to this file (default: tren_error.log)",
    )
    log.add_arguments(parser)
    parser.add_argument(
        "--name", default=None,
        help="design name (default: target name, or the root directory name with -f)",
    )
    parser.add_argument(
        "--top", default=None,
        help="top module (default: 'top', or the Vivado TopModule)",
    )
    parser.add_argument(
        "-D", "--define", action="append", dest="defines",
        metavar="NAME[=VALUE]",
        help="define a macro; repeat the option for more (no value means 1)",
    )
    parser.add_argument(
        "-G", "--param", action="append", dest="params", metavar="NAME=VALUE",
        help="override a top-level parameter; repeat the option for more",
    )
    parser.add_argument(
        "--format", choices=("auto", "f", "vivado"), default="auto",
        help="importer format (default: auto)",
    )
    args = parser.parse_args(argv)
    args.root_explicit = args.root is not None
    args.root = Path.cwd() if args.root is None else Path(args.root)
    # The session can move to a design root. A path the user typed belongs
    # to the directory it was typed in, so resolve it before the move.
    args.cache = _resolved_path(args.cache)
    args.out = _resolved_path(args.out)
    args.error_log = _resolved_path(args.error_log)
    args.log = _resolved_path(args.log)
    if args.files and args.target is not None:
        parser.error("give a target or -f/--file sources, not both")
    if not args.files and args.target is None and not can_run_tui():
        parser.error("a target or at least one -f/--file is required")
    if args.files and args.format != "auto":
        parser.error("--format does not apply with -f/--file")
    try:
        defines = [parse_define(text) for text in (args.defines or [])]
        params = [parse_param(text) for text in (args.params or [])]
    except ValueError as exc:
        parser.error(str(exc))

    logger = log.from_args(args, command=log.cli_command(prog, argv))
    log.set_active(logger)
    try:
        if not args.files and args.target is None:
            return _welcome(args, argv, prog)
        return _open(args, argv, prog, defines, params)
    finally:
        log.set_active(None)
        if logger is not None:
            logger.close()


def record_open(request: LaunchRequest) -> None:
    """Append a successful open to the recent list.

    A state-file failure only writes a log note. The design is open, so a
    history problem must not stop the session.
    """
    try:
        RecentStore().add(request.to_entry(time.time()))
    except OSError as exc:
        log.note(f"recent list not updated: {exc}")


def _request_from_args(
    args: argparse.Namespace,
    defines: list[tuple[str, str]],
    params: list[tuple[str, str]],
) -> LaunchRequest:
    return LaunchRequest(
        target=args.target,
        files=tuple(args.files or ()),
        top=args.top,
        name=args.name,
        defines=tuple(defines),
        params=tuple(params),
        format=args.format,
        root=args.root,
    )


def _load_request(
    request: LaunchRequest,
    *,
    args: argparse.Namespace,
    cache: Path,
    warnings: list[str],
) -> tuple[Manifest, Design]:
    kwargs = request.load_kwargs()
    target = kwargs.pop("target")
    return load_target(
        target,
        cache=cache,
        refresh=args.refresh,
        out=args.out,
        warnings_out=warnings,
        **kwargs,
    )


def _present(
    manifest: Manifest,
    design: Design,
    request: LaunchRequest,
    args: argparse.Namespace,
    settings: Config,
    cache: Path,
    warnings: list[str],
    design_root: Path | None,
) -> None:
    imported = bool(request.files) or not is_manifest_target(request.target)
    if imported:
        print(
            f"imported {len(manifest.sources)} source(s) for {manifest.name} "
            f"(top={manifest.top})"
        )
        log.note(
            f"import: {len(manifest.sources)} source(s) for {manifest.name} "
            f"(top={manifest.top})"
        )
        if args.out is not None:
            out_path = _manifest_out_path(args.out)
            label = "design file" if is_design_file(out_path) else "manifest"
            print(f"  {label}: {out_path}")
            log.note(f"{label} written: {out_path}")
    design_path = opened_design_file(request.target)
    manifest_path: Path | None = None
    if (
        request.target is not None
        and is_manifest_target(request.target)
        and not is_design_file(request.target)
    ):
        manifest_path = Path(request.target)
    elif args.out is not None:
        out_path = _manifest_out_path(args.out)
        if is_design_file(out_path):
            design_path = out_path
            # The writer of --out never writes a root key.
            design_root = None
        else:
            manifest_path = out_path
    _print_warnings(warnings)
    for line in design_summary(design):
        print(line)
        log.note(line)
    log.note("opening the TUI")
    run_tui(
        design,
        Path(request.root),
        settings,
        manifest=manifest,
        manifest_path=manifest_path,
        design_path=design_path,
        design_root=design_root,
        cache=cache,
        error_log=args.error_log,
        request=request,
    )
    log.note("TUI closed")


def _short_failure(exc: subprocess.CalledProcessError) -> str:
    lines = tool_failure_message(exc).splitlines()
    return lines[0] if lines else "the backends failed"


def _open(
    args: argparse.Namespace,
    argv: list[str] | None,
    prog: str,
    defines: list[tuple[str, str]],
    params: list[tuple[str, str]],
) -> int:
    try:
        settings = load_config().config
    except ConfigError as exc:
        print(f"tren: {exc}", file=sys.stderr)
        log.note(f"error: {exc}")
        return 2
    cache = (
        args.cache
        if args.cache is not None
        else Path(settings.cache_dir).resolve()
    )
    request = _request_from_args(args, defines, params)

    warnings: list[str] = []
    try:
        request, design_root = _anchor_design_root(request, args, warnings)
        manifest, design = _load_request(
            request, args=args, cache=cache, warnings=warnings
        )
    except subprocess.CalledProcessError as exc:
        _print_warnings(warnings)
        report_failure(
            exc,
            root=request.root,
            warnings=warnings,
            path=args.error_log,
            prog=prog,
            argv=argv,
        )
        return 1
    except (OSError, ValueError) as exc:
        _print_warnings(warnings)
        print(f"tren: {exc}", file=sys.stderr)
        log.note(f"error: {exc}")
        return 2

    _enter_design_root(design_root)
    record_open(request)
    _present(
        manifest, design, request, args, settings, cache, warnings, design_root
    )
    return 0


def _welcome(
    args: argparse.Namespace,
    argv: list[str] | None,
    prog: str,
) -> int:
    """Run the welcome screen until an open succeeds or the user quits."""
    try:
        settings = load_config().config
    except ConfigError as exc:
        print(f"tren: {exc}", file=sys.stderr)
        log.note(f"error: {exc}")
        return 2
    cache = (
        args.cache
        if args.cache is not None
        else Path(settings.cache_dir).resolve()
    )
    # --out describes an imported source target. A welcome request chooses
    # its own target, so the option cannot apply. Keep the other options.
    welcome_args = argparse.Namespace(**vars(args))
    welcome_args.out = None
    store = RecentStore()
    error: str | None = None
    error_log: Path | None = None
    while True:
        app = WelcomeApp(
            settings=settings,
            store=store,
            root=Path(args.root),
            error=error,
            error_log=error_log,
        )
        request = app.run()
        if request is None:
            return 0
        warnings: list[str] = []
        try:
            request, design_root = _anchor_design_root(
                request, args, warnings
            )
            manifest, design = _load_request(
                request, args=welcome_args, cache=cache, warnings=warnings
            )
        except subprocess.CalledProcessError as exc:
            _print_warnings(warnings)
            error = _short_failure(exc)
            error_log = write_error_log(
                exc,
                root=request.root,
                warnings=warnings,
                path=args.error_log,
                command=log.cli_command(prog, argv),
            )
            log.note(f"welcome: open failed: {error}")
            continue
        except (OSError, ValueError) as exc:
            _print_warnings(warnings)
            error = str(exc)
            error_log = None
            log.note(f"welcome: open failed: {exc}")
            continue
        _enter_design_root(design_root)
        record_open(request)
        _present(
            manifest,
            design,
            request,
            welcome_args,
            settings,
            cache,
            warnings,
            design_root,
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
