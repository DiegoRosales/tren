"""Elaboration runner: a manifest -> the TREN IR.

The input is a ``.tren.toml`` design file.

Wraps the pinned CLIs (versions recorded in README.md):

- ``slang-hier --params`` - the leaf instance tree (generate paths included)
  plus per-instance resolved parameters (``W=32'd32``). It does not list the
  generate block nodes themselves. A manifest top-level override reaches
  slang as ``-G NAME=VALUE``.
- ``yosys ... ; hierarchy -top <top>; proc; write_json`` - connectivity
  (per net bit, drivers/loads within the module), boundary links (submodule
  cell ports), black-box detection and ports, and net widths/src. The yosys
  rules from AGENTS.md apply: ``proc`` required, never ``opt``, never
  ``flatten``; bit IDs are positional-only across scopes. The read pass is
  ``read_verilog -sv``, with ``read_slang --keep-hierarchy`` as the fallback
  for a design it cannot parse (a package import, an assignment pattern, a
  streaming operator).
- ``slang --ast-json --ast-json-source-info --ast-json-detailed-types`` -
  declarations (parameter kinds, source locations for ports) and the
  ``GenerateBlock`` / ``GenerateBlockArray`` nodes that become generate
  scopes.

Scopes are keyed by their hierarchical instance path (``top.u_core.g[0]``)
and carry their resolved params; generate blocks become their own scopes
(``module is None``). The hand-written fixture
(tests/fixtures/demo-tree.json) is the module-keyed stand-in for UI tests;
this module produces the real, path-keyed IR.

Usage (from the repo root, inside the nix dev shell):

    nix develop . -c bash -c "PYTHONPATH=src python -m tren.elaborate tests/rtl/demo.tren.toml"
    nix develop . -c bash -c "PYTHONPATH=src python -m tren.elaborate --refresh tests/rtl/demo.tren.toml"
"""

from __future__ import annotations

import argparse
import json
import os
import re
from bisect import bisect_right
import subprocess
import sys
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence

from . import log
from .bits import cell_directions, unmangle
from .cache import IrCache
from .config import ConfigError, load_config
from .ir import (
    BitLink,
    BoundaryLink,
    Cell,
    CellPin,
    Design,
    Endpoint,
    Instance,
    Net,
    NetConnectivity,
    Param,
    Port,
    Scope,
)
from .designfile import load_manifest
from .manifest import FRONTENDS, Manifest
from .stubs import Stub, infer as infer_stubs, render as render_stubs, summary as stub_summary
from .tools import slang_warning

# --------------------------------------------------------------------------
# CLI wrappers
# --------------------------------------------------------------------------

_HIER_RE = re.compile(
    r'Module="(?P<module>[^"]+)" Instance="(?P<inst>[^"]+)" File="(?P<file>[^"]+)"'
    r"(?: Parameters: (?P<params>.*))?$"
)


# Backend tolerance defaults. These only ever help a *viewer*:
# TREN's premise is that unresolved modules are normal black boxes, and it
# wants the net graph, not a synthesis result. The design-specific flags
# (timescale, use-before-declare, copy-instantiation warnings) travel in the
# manifest's `slang_flags` / `yosys_flags`.
_SLANG_DEFAULT_FLAGS = ("--ignore-unknown-modules",)
_YOSYS_DEFAULT_FLAGS = ("-nolatches",)

# sv-elab (the yosys `read_slang` backend) rejects these outright. A manifest
# that lists them for slang-hier must still elaborate here, so drop them.
_SLANG_READ_UNSUPPORTED = frozenset({"--ignore-unknown-modules"})


def _run(cmd: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True
    )
    logger = log.active()
    if logger is not None:
        logger.backend(
            cmd,
            cwd=cwd,
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )
    if proc.returncode == 0:
        return proc.stdout
    # slang uses exit 3 for warnings as well as errors. A warning-only run
    # still produced the hierarchy or AST the caller reads.
    stderr = (proc.stderr or "").lower()
    if proc.returncode == 3 and "error:" not in stderr:
        return proc.stdout
    raise subprocess.CalledProcessError(
        proc.returncode, cmd, output=proc.stdout, stderr=proc.stderr
    )


def _tool_diagnostics(proc: subprocess.CalledProcessError, limit: int = 40) -> str:
    """Trimmed tool stderr for the user - the reason flames are shown TOK_ID."""
    text = (proc.stderr or proc.stdout or "").strip()
    lines = text.splitlines()
    if len(lines) <= limit:
        return text
    return "..." + "\n".join(lines[-limit:])


def _effective_incdirs(manifest: Manifest) -> tuple[str, ...]:
    """Manifest incdirs plus the directory of every manifest source.

    The importers write this floor into a new manifest. A hand-written
    manifest lists only sources, so the elaborator applies the floor again:
    yosys searches the cwd and the including file's directory, slang searches
    only that directory and the ``-I`` dirs. ``.`` covers a source at the
    root, because slang does not search the cwd.
    """
    dirs = {d for d in manifest.incdirs if d}
    for source in manifest.sources:
        dirs.add(os.path.dirname(source) or ".")
    return tuple(sorted(dirs))


def parse_hier_line(line: str) -> dict[str, Any] | None:
    """Parse one slang-hier ``Module=... Instance=...`` line."""
    m = _HIER_RE.match(line.strip())
    if m is None:
        return None
    params: dict[str, str] = {}
    if m.group("params"):
        for part in m.group("params").split(", "):
            key, _, value = part.partition("=")
            params[key.strip()] = value.strip()
    return {
        "inst": m.group("inst"),
        "module": m.group("module"),
        "file": m.group("file"),
        "params": params,
    }


def run_slang_hier(manifest: Manifest, root: Path) -> list[dict[str, Any]]:
    """Scope tree + resolved params: ``slang-hier --params`` parsed.

    Sources/incdirs are passed as manifest-relative paths - the subprocess
    runs with ``cwd=root``, so tool-reported src stays ``tests/rtl/demo.sv:...``
    (relative) rather than absolute.
    """
    args = ["slang-hier", "--params"] + list(_SLANG_DEFAULT_FLAGS)
    for flag in manifest.slang_flags:
        args.append(flag)
    for inc in _effective_incdirs(manifest):
        args += ["-I", str(inc)]
    for name, value in manifest.defines_map().items():
        args += ["-D", f"{name}={value}" if value else name]
    for name, value in manifest.params_map().items():
        args += ["-G", f"{name}={value}"]
    args += [str(s) for s in manifest.sources]
    nodes: list[dict[str, Any]] = []
    for line in _run(args, root).splitlines():
        node = parse_hier_line(line)
        if node is not None:
            nodes.append(node)
    return nodes


def _top_is_instantiated(hier_nodes: list[dict[str, Any]], top: str) -> bool:
    """True when the manifest top is a module some other module instantiates.

    slang-hier names a root with ``inst == top``. An instantiated module
    appears only in the ``module`` field of another node, so it has no root
    node of its own.
    """
    if any(node.get("inst") == top for node in hier_nodes):
        return False
    return any(node.get("module") == top for node in hier_nodes)


def _slang_read_args(
    manifest: Manifest,
    read_flags: tuple[str, ...],
    top_instantiated: bool = False,
) -> list[str]:
    """``read_slang`` option arguments, without the source files.

    ``--keep-hierarchy`` is the point of this backend: without it sv-elab
    inlines every submodule into the top. ``--empty-blackboxes`` keeps a
    body-less module as one shared black-box module instead of cloning it per
    instance. The two together give the same scope shape ``read_verilog``
    gives, with module names spelled ``<module>$<instance path>``.

    With ``--keep-hierarchy``, an instantiated module is cloned as
    ``<module>$<instance path>``, so ``hierarchy -top <module>`` cannot find
    it. ``--top <module>`` makes read_slang instantiate that module as the
    plain top instead. Do not pass it for a root: the netlist then keeps every
    other root, as it does today. The ``-G`` options apply to that top.

    TREN reads structure, not a synthesis result. Vivado IP ships simulation
    models with delays and initial blocks, and sv-elab rejects both unless
    told to ignore them. ``--ignore-timing`` drops the delays.
    ``--ignore-initial`` drops the initial blocks, which also removes
    simulation-only system tasks such as ``$value$plusargs``.

    The caller appends the stub file and the manifest sources, so every
    option stays ahead of every file name.
    """
    args = [
        "--keep-hierarchy",
        "--empty-blackboxes",
        "--ignore-timing",
        "--ignore-initial",
    ]
    if top_instantiated:
        args += ["--top", manifest.top]
    for flag in read_flags:
        if flag not in _SLANG_READ_UNSUPPORTED:
            args.append(flag)
    for inc in _effective_incdirs(manifest):
        args += ["-I", str(inc)]
    for name, value in manifest.defines_map().items():
        args += ["-D", f"{name}={value}" if value else name]
    for name, value in manifest.params_map().items():
        args += ["-G", f"{name}={value}"]
    return args


def _yosys_verilog_script(manifest: Manifest, out_json: str) -> str:
    read_args: list[str] = list(_YOSYS_DEFAULT_FLAGS)
    for flag in manifest.yosys_flags:
        read_args.append(flag)
    for name, value in manifest.defines_map().items():
        read_args.append(f"-D{name}={value}" if value else f"-D{name}")
    for inc in _effective_incdirs(manifest):
        read_args.append(f"-I{inc}")
    sources = " ".join(read_args + [str(s) for s in manifest.sources])
    overrides = "".join(
        f"chparam -set {name} {value} {manifest.top}; "
        for name, value in manifest.params_map().items()
    )
    return (
        f"read_verilog -sv {sources}; "
        f"{overrides}"
        f"hierarchy -top {manifest.top}; "
        "proc; "
        f"write_json {out_json}"
    )


def _yosys_slang_script(
    manifest: Manifest,
    out_json: str,
    stub_path: str | None = None,
    top_instantiated: bool = False,
) -> str:
    parts = _slang_read_args(
        manifest, manifest.slang_flags, top_instantiated
    )
    if stub_path:
        parts.append(stub_path)
    parts.extend(str(source) for source in manifest.sources)
    return (
        f"read_slang {' '.join(parts)}; "
        f"hierarchy -top {manifest.top}; "
        "proc; "
        f"write_json {out_json}"
    )


def run_yosys(
    manifest: Manifest,
    root: Path,
    out_json: str,
    frontend: str | None = None,
    make_stubs: Callable[[], str | None] | None = None,
    *,
    top_instantiated: bool = False,
) -> str:
    """Netlist for connectivity/boundaries/black-box ports (srcs relative).

    Return the frontend that produced it: ``verilog`` or ``slang``.

    ``read_verilog`` cannot parse assignment patterns (``'{default: ...}``),
    streaming operators (``{<<8{...}}``) or a package import, so a design
    that uses them has no netlist at all. ``read_slang`` (the sv-elab
    frontend built into yosys) elaborates them. It has no tolerance for an
    instantiated module with no declaration, though, and ``read_verilog``
    has: try ``read_verilog`` first, and fall back to ``read_slang`` only
    when it fails.

    ``top_instantiated`` says the manifest top is not a root. The
    ``read_slang`` pass then names it with ``--top``, because
    ``--keep-hierarchy`` clones an instantiated module under its instance
    path. ``read_verilog`` keeps plain module names and needs no such flag.

    ``make_stubs`` writes inferred black-box declarations and returns their
    path. It runs only when the ``read_slang`` attempt starts, so a design
    that ``read_verilog`` parses never pays for it.
    """
    frontend = frontend or manifest.frontend
    if frontend not in FRONTENDS:
        raise ValueError(
            f"frontend must be one of {', '.join(FRONTENDS)}, got {frontend!r}"
        )
    order = ("verilog", "slang") if frontend == "auto" else (frontend,)
    for position, name in enumerate(order):
        if name == "verilog":
            script = _yosys_verilog_script(manifest, out_json)
        else:
            stub_path = make_stubs() if make_stubs is not None else None
            script = _yosys_slang_script(
                manifest, out_json, stub_path, top_instantiated
            )
        try:
            _run(["yosys", "-Q", "-p", script], root)
            return name
        except subprocess.CalledProcessError:
            if position == len(order) - 1:
                raise
    raise AssertionError("unreachable: the frontend order is never empty")


def run_slang_ast(manifest: Manifest, root: Path, out_json: str) -> dict:
    """Elaborated AST for declarations (param kinds, source locations)."""
    args = [
        "slang",
        "--ast-json",
        out_json,
        "--ast-json-source-info",
        "--ast-json-detailed-types",
    ] + list(_SLANG_DEFAULT_FLAGS)
    for flag in manifest.slang_flags:
        args.append(flag)
    for inc in _effective_incdirs(manifest):
        args += ["-I", str(inc)]
    for name, value in manifest.defines_map().items():
        args += ["-D", f"{name}={value}" if value else name]
    for name, value in manifest.params_map().items():
        args += ["-G", f"{name}={value}"]
    args += [str(s) for s in manifest.sources]
    _run(args, root)
    return json.loads(Path(out_json).read_text())


# --------------------------------------------------------------------------
# slang --ast-json declaration extraction (targeted, defensive)
# --------------------------------------------------------------------------


def _ast_src(node: dict) -> str | None:
    f = node.get("source_file")
    if not f:
        return None
    return f"{f}:{node.get('source_line')}:{node.get('source_column')}"


def _src_pos(src: str | None) -> tuple[str, int, int] | None:
    """'tests/rtl/demo.sv:45:38' -> ('tests/rtl/demo.sv', 45, 38)."""
    if not src:
        return None
    parts = src.rsplit(":", 2)
    if len(parts) != 3:
        return None
    file, line, col = parts
    if not file or not line.isdigit() or not col.isdigit():
        return None
    return file, int(line), int(col)


def _type_string(node: dict | None) -> str | None:
    """Source-faithful type string from a slang --ast-json type node.

    PackedArrayType -> 'logic [31:0]', ScalarType -> 'logic', integer/other
    typedefs -> their name. Unknown shapes yield None (degrade gracefully).
    """
    if not isinstance(node, dict):
        return None
    kind = node.get("kind")
    if kind == "PackedArrayType":
        el = node.get("elementType") or {}
        base = el.get("name") if isinstance(el, dict) else None
        return f"{base or 'logic'} {node.get('range') or ''}".strip()
    if kind in ("ScalarType", "PredefinedIntegerType", "FloatingPointType",
                "EnumType", "StringType", "BooleanType", "PredefinedRealType"):
        return node.get("name")
    return None


def _net_type_string(node: dict) -> str | None:
    """Declared type of a Variable/Net member: 'wire [3:0]', 'reg [3:0]'.

    A net keeps its net type ('wire', 'tri', ...) apart from the data type,
    so slang reports a `wire [3:0]` as net type wire and element type logic.
    A variable carries no net type; its data type names the keyword. The
    range joins the keyword, so a leaf reads as the declaration.
    """
    net_type = (node.get("netType") or {}).get("name")
    rng = _type_range(node.get("type"))
    if net_type:
        return f"{net_type} {rng}" if rng else net_type
    return _type_string(node.get("type"))


def _type_range(node: dict | None) -> str | None:
    """Declared range of a slang type node ('[7:1]'), or None for a scalar.

    slang keeps the range as the source writes it - verified sv-lang 12:
    ``logic [0:7]`` stays '[0:7]' and ``logic [15:8]`` stays '[15:8]' - and
    resolves a parametrised bound to the instance's value.
    """
    if not isinstance(node, dict) or node.get("kind") != "PackedArrayType":
        return None
    rng = node.get("range")
    return rng or None


def _decl_default(lines: list[str], src: str | None) -> str | None:
    """Source-text default of a parameter at its declaration span.

    slang's --ast-json resolves the parameter *value* but does not expose the
    declared default (verified sv-lang 12: only resolved value + the
    per-instance initializer exist). TREN reads the default where it is
    written: the same source line as the declaration, the text after the
    first '=' up to the next terminator (',', ';', or a ')' that closes the
    declaration) or end of line.

    A bracket that the default opens itself does not end it: the scan keeps
    the whole expression of ``parameter B = (32 / 8);`` and stops on the
    ')' of ``#(parameter int W = 8)`` only because that one is unbalanced.
    """
    pos = _src_pos(src)
    if pos is None or not lines:
        return None
    _, line, col = pos
    if not 1 <= line <= len(lines):
        return None
    text = lines[line - 1]
    after = text[max(0, col - 1):] if col else text
    eq = after.find("=")
    if eq >= 0:
        rest = after[eq + 1:]
    else:
        # the AST column can land just past the initialiser on a single-line
        # declaration; fall back to the whole line when that still finds one
        eq = text.find("=")
        if eq < 0:
            return None
        rest = text[eq + 1:]
    end = len(rest)
    depth = 0
    for i, ch in enumerate(rest):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                end = i
                break
            depth -= 1
        elif ch in ",;" and depth == 0:
            end = i
            break
    tok = rest[:end].strip()
    return tok or None


def _src_line(src: str | None) -> int | None:
    """Leading line number of a src string ('tests/rtl/demo.sv:77.14-77.65')."""
    if not src:
        return None
    m = re.search(r":(\d+)", src)
    return int(m.group(1)) if m is not None else None


_SPAN_RE = re.compile(
    r"^(?P<file>.+):(?P<line>\d+)\.(?P<col>\d+)"
    r"-(?P<end_line>\d+)\.(?P<end_col>\d+)$"
)
_POINT_RE = re.compile(
    r"^(?P<file>.+):(?P<line>\d+)(?P<sep>[:.])(?P<col>\d+)$"
)


def _source_index(
    file: str,
    root: Path | None,
    cache: dict[str, tuple[str, str, list[int]] | None],
) -> tuple[str, str, list[int]] | None:
    if file in cache:
        return cache[file]
    p = Path(file)
    if not p.is_absolute() and root is not None:
        p = root / file
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        cache[file] = None
        return None
    starts = [0]
    for index, char in enumerate(text):
        if char == "\n":
            starts.append(index + 1)
    cache[file] = (text, _mask_non_code(text), starts)
    return cache[file]


def _mask_non_code(text: str) -> str:
    """Blank strings, line comments and block comments, keeping offsets."""
    chars = list(text)
    index = 0
    length = len(chars)
    in_string = False
    in_line_comment = False
    in_block_comment = False
    while index < length:
        char = text[index]
        if in_line_comment:
            if char == "\n":
                in_line_comment = False
            else:
                chars[index] = " "
            index += 1
            continue
        if in_block_comment:
            if text.startswith("*/", index):
                chars[index] = " "
                chars[index + 1] = " "
                index += 2
                in_block_comment = False
            else:
                if char != "\n":
                    chars[index] = " "
                index += 1
            continue
        if in_string:
            if char == "\n":
                in_string = False
                index += 1
                continue
            if char == "\\":
                chars[index] = " "
                if index + 1 < length and text[index + 1] != "\n":
                    chars[index + 1] = " "
                    index += 2
                else:
                    index += 1
                continue
            chars[index] = " "
            if char == '"':
                in_string = False
            index += 1
            continue
        if text.startswith("//", index):
            in_line_comment = True
            chars[index] = " "
            chars[index + 1] = " "
            index += 2
            continue
        if text.startswith("/*", index):
            in_block_comment = True
            chars[index] = " "
            chars[index + 1] = " "
            index += 2
            continue
        if char == '"':
            in_string = True
            chars[index] = " "
        index += 1
    return "".join(chars)


def _skip_back_whitespace(text: str, pos: int) -> int:
    while pos > 0 and text[pos - 1].isspace():
        pos -= 1
    return pos


def _statement_end(
    masked: str, starts: list[int], offset: int
) -> tuple[int, int] | None:
    depth = 0
    index = offset
    length = len(masked)
    while index < length:
        char = masked[index]
        if char == "(":
            depth += 1
        elif char == ")":
            if depth > 0:
                depth -= 1
        elif char == ";" and depth == 0:
            line = bisect_right(starts, index)
            return line, index - starts[line - 1] + 1
        index += 1
    return None


def _expand_instance_src(
    src: str | None,
    root: Path | None,
    cache: dict[str, tuple[str, str, list[int]] | None],
) -> str | None:
    """Include a multiline parameter override in an instance src span.

    Yosys starts an instance cell span at the instance name, after the closing
    parameter parenthesis. Scan backwards over the parameter block so the
    source pane highlights the override lines too. A point src from
    ``read_slang`` also gains the rest of the instance statement.
    """
    if not src:
        return src
    head, sep, tail = src.partition("|")
    match = _SPAN_RE.match(head)
    point = None if match is not None else _POINT_RE.match(head)
    if match is None and point is None:
        return src
    if match is not None:
        file = match.group("file")
        start_line = int(match.group("line"))
        col = int(match.group("col"))
        end_line = int(match.group("end_line"))
        end_col = int(match.group("end_col"))
    else:
        assert point is not None
        file = point.group("file")
        start_line = int(point.group("line"))
        col = int(point.group("col"))
        end_line = start_line
        end_col = col
    indexed = _source_index(file, root, cache)
    if indexed is None:
        return src
    text, masked, starts = indexed
    if start_line < 1 or start_line > len(starts):
        return src
    offset = starts[start_line - 1] + col - 1
    if offset < 0 or offset >= len(masked):
        return src
    before = offset
    while True:
        before = _skip_back_whitespace(masked, before)
        if before >= 2 and masked[before - 2 : before] == "*)":
            open_attribute = masked.rfind("(*", 0, before - 2)
            if open_attribute != -1:
                before = open_attribute
                continue
        break
    if before == 0 or masked[before - 1] != ")":
        return src
    depth = 0
    open_index = None
    index = before - 1
    while index >= 0:
        char = masked[index]
        if char == ")":
            depth += 1
        elif char == "(":
            depth -= 1
            if depth == 0:
                open_index = index
                break
        index -= 1
    if open_index is None:
        return src
    hash_index = _skip_back_whitespace(masked, open_index)
    if hash_index == 0 or masked[hash_index - 1] != "#":
        return src
    token_end = _skip_back_whitespace(masked, hash_index - 1)
    token_start = token_end
    while token_start > 0:
        char = masked[token_start - 1]
        if char.isspace() or char in ";{},()=#":
            break
        token_start -= 1
    if token_start == token_end:
        return src
    new_line = bisect_right(starts, token_start)
    new_col = token_start - starts[new_line - 1] + 1
    if point is not None:
        end = _statement_end(masked, starts, offset)
        if end is None:
            return src
        end_line, end_col = end
        if new_line == start_line and end_line == start_line:
            return src
    elif new_line >= start_line:
        return src
    expanded = f"{file}:{new_line}.{new_col}-{end_line}.{end_col}"
    if sep:
        expanded = f"{expanded}|{tail}"
    return expanded


def _range_width(rng: str) -> int | None:
    m = re.fullmatch(r"\[(-?\d+)\s*:\s*(-?\d+)\]", rng)
    if m is None:
        return None
    return abs(int(m.group(1)) - int(m.group(2))) + 1


def _type_width(node: dict) -> int | None:
    kind = node.get("kind")
    if kind == "ScalarType":
        return 1
    if kind == "PackedArrayType":
        return _range_width(node.get("range") or "")
    return None


def _blackbox_attributes(ast: dict) -> set[str]:
    """Module names with a ``(* blackbox *)`` attribute in the AST."""
    names: set[str] = set()
    for definition in ast.get("definitions") or []:
        if not isinstance(definition, dict):
            continue
        for attribute in definition.get("attributes") or []:
            if isinstance(attribute, dict) and attribute.get("name") == "blackbox":
                name = definition.get("name")
                if name:
                    names.add(name)
                break
    return names


def _body_module(instance: dict) -> str | None:
    body = instance.get("body")
    if isinstance(body, dict):
        return body.get("name")
    return None


def _parse_ast_decls(
    ast: dict, root: Path | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (module_decls, generate_info).

    module_decls[module] = {"params": {name: {value, default, isLocal, src}},
                            "ports": {name: {direction, width, type, range, src}},
                            "nets": {name: {type, range, src}},
                            "blackbox": bool}
    generate_info[instance][path] = {"kind": "array" | "block", "count": N,
                                     "src": ...}

    An array records its loop path plus one "block" entry per active index.
    A named or anonymous generate-if/case block records its own path. The
    zero-width array records only the "array" entry, so no scope appears.
    The key is the instance path, not the module: two instances of one
    module can activate different generate branches.

    A net of a generate block carries the block path yosys gives it
    ("g[0].gr"), so the two layers join on one name.

    ``root`` anchors the AST's relative source paths when reading declared
    parameter defaults from the source text (slang does not expose them).
    """
    decls: dict[str, dict[str, Any]] = {}
    generates: dict[str, dict[str, Any]] = {}
    src_cache: dict[str, list[str]] = {}
    blackbox_defs = _blackbox_attributes(ast)

    def lines_for(src: str | None) -> list[str]:
        if not src:
            return []
        file = src.rsplit(":", 2)[0]
        if file not in src_cache:
            try:
                p = Path(file)
                if not p.is_absolute() and root is not None:
                    p = root / file
                src_cache[file] = p.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            except OSError:
                src_cache[file] = []
        return src_cache[file]

    def decl(module: str) -> dict[str, Any]:
        return decls.setdefault(
            module,
            {
                "params": {},
                "ports": {},
                "nets": {},
                "blackbox": module in blackbox_defs,
            },
        )

    def visit_members(
        members: list[dict], module: str, instance: str, prefix: str = ""
    ) -> None:
        for m in members or []:
            kind = m.get("kind")
            if kind in ("Parameter", "LocalParameter"):
                src = _ast_src(m)
                decl(module)["params"][m["name"]] = {
                    "value": m.get("value", ""),
                    "default": _decl_default(lines_for(src), src),
                    "isLocal": bool(m.get("isLocal")),
                    "src": src,
                    "type": _type_string(m.get("type")),
                }
            elif kind == "Port":
                direction = {
                    "In": "in",
                    "Out": "out",
                    "InOut": "inout",
                }.get(m.get("direction"), "in")
                decl(module)["ports"][m["name"]] = {
                    "direction": direction,
                    "width": _type_width(m.get("type")),
                    "type": _type_string(m.get("type")),
                    "range": _type_range(m.get("type")),
                    "src": _ast_src(m),
                }
            elif kind in ("Variable", "Net"):
                # The body declarations: 'logic [W-1:0] x' and 'wire [3:0] w'.
                # A port appears here a second time, with the same type.
                decl(module)["nets"][f"{prefix}{m['name']}"] = {
                    "type": _net_type_string(m),
                    "range": _type_range(m.get("type")),
                    "src": _ast_src(m),
                }
            elif kind == "Instance":
                sub = _body_module(m)
                body = m.get("body")
                if sub is not None and isinstance(body, dict):
                    child_path = f"{instance}.{prefix}{m['name']}"
                    visit_members(body.get("members"), sub, child_path)
            elif kind == "GenerateBlockArray":
                blocks = [b for b in (m.get("members") or []) if b.get("kind") == "GenerateBlock"]
                array_path = f"{prefix}{m['name']}"
                generates.setdefault(instance, {})[array_path] = {
                    "kind": "array",
                    "count": len(blocks),
                    "src": _ast_src(m),
                }
                # slang leaves the block names empty; yosys spells them
                # 'g[0]' - index the blocks in order, as the generate scopes
                # above do.
                for i, block in enumerate(blocks):
                    block_path = f"{array_path}[{i}]"
                    generates[instance][block_path] = {
                        "kind": "block",
                        "count": 1,
                        "src": _ast_src(block) or _ast_src(m),
                    }
                    visit_members(
                        block.get("members"), module, instance, f"{block_path}."
                    )
            elif kind == "GenerateBlock":
                name = m.get("name") or ""
                if not name:
                    visit_members(m.get("members"), module, instance, prefix)
                    continue
                block_path = f"{prefix}{name}"
                generates.setdefault(instance, {})[block_path] = {
                    "kind": "block",
                    "count": 1,
                    "src": _ast_src(m),
                }
                visit_members(
                    m.get("members"), module, instance, f"{block_path}."
                )

    # The design lists one Instance per top-level module, not one per design:
    # a source set whose modules are not all reachable from a single top gets
    # several. Walking only the first left every other module without
    # declarations, so its ports carried no src and the TUI could not
    # highlight a port declaration.
    members = (ast.get("design") or {}).get("members") or []
    for root_instance in (m for m in members if m.get("kind") == "Instance"):
        body = root_instance.get("body")
        if not isinstance(body, dict):
            continue
        module = _body_module(root_instance) or root_instance.get("name") or ""
        instance = root_instance.get("name") or module
        visit_members(body.get("members"), module, instance)
        # The instance node carries the module declaration span. Keep it on
        # the module even when no member owns the exact same source line.
        if module in decls:
            decls[module]["src"] = _ast_src(root_instance) or _ast_src(body)
    return decls, generates


# --------------------------------------------------------------------------
# IR assembly
# --------------------------------------------------------------------------


def _is_blackbox(mod: dict) -> bool:
    return bool((mod.get("attributes") or {}).get("blackbox"))


def _module_base(key: str) -> str:
    """Source module name of a yosys netlist module key.

    ``read_verilog`` mangles a parameterised module as
    ``$paramod\\core\\W=...``; ``read_slang --keep-hierarchy`` clones a
    module once per instance as ``core$top.u_core``. Both spell the source
    name first, and neither a module nor an instance name can hold ``$``.
    """
    base, _ = unmangle(key)
    if base == key:
        return key.partition("$")[0]
    return base


def module_key(
    modules: dict[str, Any],
    module: str,
    path: str,
    base_to_key: dict[str, str] | None = None,
) -> str | None:
    """Netlist key of ``module`` as instantiated at ``path``, or None.

    A ``read_slang`` netlist names the module after the instance path, so
    two instances of one module become two keys. A module that is not cloned
    (the top, or a shared black box) keeps its plain name. ``base_to_key``
    covers the ``read_verilog`` netlist, whose keys are ``$paramod``-mangled
    and carry the source name nowhere but inside the mangle.
    """
    exact = f"{module}${path}"
    if exact in modules:
        return exact
    if module in modules:
        return module
    if base_to_key is not None:
        return base_to_key.get(module)
    return None


def _ports_for(mod: dict, decl: dict[str, Any] | None) -> tuple[Port, ...]:
    """Ports of one module: yosys for the bits, slang's declaration for the rest.

    Direction comes from slang where it has an opinion (the overlay
    is the source-faithful layer, yosys is connectivity), falling back to the
    netlist for modules the AST walk never reached. They agree on the demo;
    the declaration is simply the one that stays right when they don't.

    Width stays yosys's bit count: it is what the connectivity map indexes.
    A module the netlist does not hold - an ancestor left behind when a
    non-root module becomes the top - has no bit count, so the declaration's
    width is the only one there is.
    """
    ports: list[Port] = []
    decl_ports = (decl or {}).get("ports") or {}
    net_ports = mod.get("ports") or {}
    if not net_ports:
        for name, p in decl_ports.items():
            width = p.get("width")
            ports.append(
                Port(
                    name=name,
                    direction=p.get("direction") or "unknown",
                    width=width if isinstance(width, int) else 1,
                    src=p.get("src"),
                    type=p.get("type"),
                    range=p.get("range"),
                )
            )
        return tuple(ports)
    for name, p in net_ports.items():
        decl_port = decl_ports.get(name) or {}
        direction = decl_port.get("direction") or {
            "input": "in",
            "output": "out",
            "inout": "inout",
        }.get(p.get("direction"), "in")
        ports.append(
            Port(
                name=name,
                direction=direction,
                width=len(p.get("bits") or []),
                src=decl_port.get("src"),
                type=decl_port.get("type"),
                range=decl_port.get("range"),
            )
        )
    return tuple(ports)  # source (declaration) order; yosys JSON is stable


def _bit_key(b: Any) -> int:
    """Bit id for IR use. Yosys emits non-integer tokens ('0', 'x') for
    constant / don't-care positions of a net - those carry no connectivity
    and are represented as -1 (never a real node id, so they can never match
    a cell connection in the hit map)."""
    if isinstance(b, int):
        return b
    try:
        return int(b)
    except (TypeError, ValueError):
        return -1


def _nets_for(mod: dict, decl: dict[str, Any] | None = None) -> tuple[Net, ...]:
    """Nets of one module: yosys for the bits, slang for the type and range.

    yosys carries a bit count only, so a net declared ``wire [7:1]`` or
    ``logic [0:7]`` has no type or range to show without the overlay. A net
    the AST walk never reached keeps both None, and the reader falls back to
    the width.
    """
    decl_nets = (decl or {}).get("nets") or {}
    nets: list[Net] = []
    for name, n in (mod.get("netnames") or {}).items():
        if name.startswith("$"):
            continue
        bits = n.get("bits") or []
        decl_net = decl_nets.get(name) or {}
        nets.append(
            Net(
                name=name,
                width=len(bits),
                bits=tuple(_bit_key(b) for b in bits),
                src=(n.get("attributes") or {}).get("src"),
                range=decl_net.get("range"),
                type=decl_net.get("type"),
            )
        )
    return tuple(sorted(nets, key=lambda n: n.name))


def _cells_for(mod: dict, modules: dict[str, Any]) -> tuple[Cell, ...]:
    """Internal netlist cells of one module, with their pin directions.

    Submodule instance cells are skipped: they are the scope's `instances`
    and the trace crosses them by boundary, never as a cell. A cell row in
    the trace steps to the nets on its other side, so the directions matter:
    the inputs of a cell that drives the traced net, the outputs of a cell
    that loads it. An unresolved instance keeps `unknown` pins: the tree
    must not invent an input side for it.
    """
    cells: list[Cell] = []
    for name, cell in sorted((mod.get("cells") or {}).items()):
        ctype = cell.get("type", "")
        if ctype in modules:
            continue
        directions = cell_directions(cell, ctype, modules)
        pins: list[CellPin] = []
        for port in cell.get("connections") or {}:
            direction = "unknown" if directions is None else directions.get(port, "unknown")
            pins.append(
                CellPin(
                    name=port,
                    direction=direction,
                    width=len(cell.get("connections", {}).get(port) or []),
                )
            )
        cells.append(
            Cell(
                name=name,
                type=ctype,
                src=(cell.get("attributes") or {}).get("src"),
                pins=tuple(sorted(pins, key=lambda p: p.name)),
            )
        )
    return tuple(cells)


def _params_for(
    node: dict[str, Any], decl: dict[str, Any] | None
) -> tuple[Param, ...]:
    decl_params = (decl or {}).get("params") or {}
    params = []
    for name, value in (node.get("params") or {}).items():
        d = decl_params.get(name) or {}
        kind = "localparam" if d.get("isLocal") else "parameter"
        params.append(
            Param(
                name=name,
                value=value,
                default=d.get("default"),
                kind=kind,
                type=d.get("type"),
                src=d.get("src"),
            )
        )
    return tuple(params)


def _scope_keys(
    netlist: dict,
    module_of: dict[str, str],
    base_to_key: dict[str, str],
) -> dict[str, str]:
    """Map each module scope path to the netlist key it elaborates.

    A parent module cell names its child's netlist key in ``type``, so walking
    the cells top-down pairs every instance with its own ``$paramod`` or
    ``read_slang`` clone. Matching by base name alone gives two instances with
    different parameter values the first key's netlist.
    """
    modules = netlist["modules"]
    keys: dict[str, str] = {}
    roots: list[str] = []
    for path in module_of:
        parent = _parent(path)
        while parent is not None and parent not in module_of:
            parent = _parent(parent)
        if parent is None:
            roots.append(path)
    for path in sorted(roots):
        key = module_key(modules, module_of[path], path, base_to_key)
        if key:
            keys[path] = key
    changed = True
    while changed:
        changed = False
        for path, key in list(keys.items()):
            mod = modules.get(key) or {}
            for name, cell in (mod.get("cells") or {}).items():
                child = f"{path}.{name}"
                cell_type = cell.get("type", "")
                if (
                    child in module_of
                    and child not in keys
                    and cell_type in modules
                ):
                    keys[child] = cell_type
                    changed = True
    for path, base in module_of.items():
        if path not in keys:
            key = module_key(modules, base, path, base_to_key)
            if key:
                keys[path] = key
    return keys


def _canonical_scope_keys(
    module_of: dict[str, str],
    scope_keys: dict[str, str],
    scopes: dict[str, Scope],
) -> dict[str, str]:
    """Map identical module variants to one shared connectivity key.

    ``read_slang`` clones every instance, even when two instances resolve the
    same parameters. Their netlists carry the same cell and net names, so one
    representative key is enough for connectivity and the TUI caches.
    """
    signature_of: dict[str, tuple] = {}
    groups: dict[tuple, list[str]] = {}
    for path, key in scope_keys.items():
        scope = scopes.get(path)
        params = (
            tuple(sorted((param.name, param.value) for param in scope.params))
            if scope is not None
            else ()
        )
        signature = (module_of.get(path, _module_base(key)), params)
        signature_of[path] = signature
        groups.setdefault(signature, []).append(key)
    representatives = {
        signature: min(keys) for signature, keys in groups.items()
    }
    return {
        path: representatives[signature_of[path]] for path in scope_keys
    }


def _build_connectivity(
    netlist: dict,
    base_to_key: dict[str, str],
    module_keys: dict[str, str] | None = None,
) -> tuple[NetConnectivity, ...]:
    """Connectivity for every elaborated module variant.

    ``NetConnectivity.scope`` is the source module name; ``module_key`` is the
    netlist key of that variant. Two instances of one module with different
    parameters have separate keys, so each gets its own bit-level graph. A
    caller without a path-to-key map still gets one variant per module base.
    """
    if module_keys is None:
        module_keys = {
            key: _module_base(key) for key in base_to_key.values()
        }
    out: list[NetConnectivity] = []
    for key, base in sorted(
        module_keys.items(), key=lambda item: (item[1], item[0])
    ):
        mod = netlist["modules"].get(key) or {}
        if not mod.get("cells"):
            continue
        named_bits = {
            tuple(n.get("bits") or [])
            for name, n in (mod.get("netnames") or {}).items()
            if not name.startswith("$")
        }
        seen_bits = set(named_bits)
        hits: dict[int, list[tuple[str, str, int, str | None]]] = {}
        for cname, cell in sorted((mod.get("cells") or {}).items()):
            directions = cell_directions(cell, cell.get("type", ""), netlist.get("modules"))
            for port, conn in (cell.get("connections") or {}).items():
                direction = None if directions is None else directions.get(port)
                if direction == "inout":
                    direction = None
                for pos, b in enumerate(conn):
                    if isinstance(b, int):
                        hits.setdefault(b, []).append((cname, port, pos, direction))
        for nname, n in sorted((mod.get("netnames") or {}).items()):
            bits = n.get("bits") or []
            # A `$` name is a yosys intermediate wire (the cone through cells
            # needs it) unless another name already carries the same bits;
            # then that name is the one to trace.
            if nname.startswith("$") and tuple(bits) in seen_bits:
                continue
            seen_bits.add(tuple(bits))
            links: list[BitLink] = []
            for position, b in enumerate(bits):
                rows = sorted(hits.get(_bit_key(b), []), key=lambda r: (r[0], r[1], r[2]))
                drivers = tuple(Endpoint(cell=c, port=p, bit=pos) for (c, p, pos, d) in rows if d == "out")
                loads = tuple(Endpoint(cell=c, port=p, bit=pos) for (c, p, pos, d) in rows if d == "in")
                unknown = tuple(Endpoint(cell=c, port=p, bit=pos) for (c, p, pos, d) in rows if d is None)
                links.append(
                    BitLink(
                        position=position,
                        drivers=drivers,
                        loads=loads,
                        unknown=unknown,
                    )
                )
            out.append(
                NetConnectivity(
                    scope=base,
                    module_key=key,
                    net=nname,
                    bits=tuple(links),
                )
            )
    return tuple(sorted(out, key=lambda c: (c.scope, c.module_key, c.net)))


def _build_boundaries(
    netlist: dict,
    module_of: dict[str, str],
    base_to_key: dict[str, str],
    scope_keys: dict[str, str] | None = None,
) -> tuple[BoundaryLink, ...]:
    out: list[BoundaryLink] = []
    for path, base in sorted(module_of.items()):
        key = (scope_keys or {}).get(path) or module_key(
            netlist["modules"], base, path, base_to_key
        )
        if not key:
            continue
        mod = netlist["modules"].get(key) or {}
        for cname, cell in sorted((mod.get("cells") or {}).items()):
            if cell.get("type") not in netlist["modules"]:
                continue  # internal $cell or unresolved - not a hierarchy edge
            child_path = f"{path}.{cname}"
            for port in (cell.get("connections") or {}):
                out.append(
                    BoundaryLink(
                        instance=cname,
                        port=port,
                        parent_scope=path,
                        child_scope=child_path,
                    )
                )
    return tuple(
        sorted(set(out), key=lambda b: (b.parent_scope, b.instance, b.port))
    )


def _parent(path: str) -> str | None:
    parts = path.rsplit(".", 1)
    return parts[0] if len(parts) == 2 else None


def _reroot_at_top(
    scopes: dict[str, Scope],
    module_of: dict[str, str],
    top: str,
    manifest: Manifest,
) -> tuple[dict[str, Scope], dict[str, str]]:
    """Re-root the scope tree when the manifest top is an instantiated module.

    slang-hier walks the design from every module no other module
    instantiates, so it lists a non-root top only at its instance path. The
    manifest names a module, not an instance. Promote the shallowest scope of
    that module to the top path and keep every other scope, so the source set
    still lists its other declared modules. The promoted root keeps the old
    parent scope as a separate root with no children.

    The promoted root takes its declaration defaults, not the overrides of the
    instance it came from, with the manifest's top-level `-G` values applied.
    """
    if top in scopes and _parent(top) is None:
        return scopes, module_of
    matches = [scope for scope in scopes.values() if scope.module == top]
    if not matches:
        return scopes, module_of
    chosen = min(matches, key=lambda scope: (scope.name.count("."), scope.name))
    overrides = manifest.params_map()
    root_params = tuple(
        replace(
            param,
            value=overrides.get(
                param.name,
                param.default if param.default is not None else param.value,
            ),
        )
        for param in chosen.params
    )
    prefix = chosen.name
    renamed: dict[str, Scope] = {}
    renamed_modules: dict[str, str] = {}
    for name, scope in scopes.items():
        if name == prefix:
            new_name = top
            scope = replace(scope, params=root_params)
        elif name.startswith(f"{prefix}."):
            new_name = top + name[len(prefix):]
        else:
            new_name = name
        renamed[new_name] = replace(scope, name=new_name)
        if name in module_of:
            renamed_modules[new_name] = module_of[name]
    return renamed, renamed_modules


def build_design(
    manifest: Manifest,
    hier_nodes: list[dict[str, Any]],
    netlist: dict,
    ast_decls: tuple[dict[str, Any], dict[str, Any]],
    root: Path,
    frontend: str = "read_verilog",
) -> Design:
    decls, generates = ast_decls
    source_cache: dict[str, tuple[str, str, list[int]] | None] = {}

    base_to_key: dict[str, str] = {}
    for key in netlist["modules"]:
        base_to_key.setdefault(_module_base(key), key)

    # --- module scopes (from slang-hier), ports/nets/blackbox from yosys ----
    scopes: dict[str, Scope] = {}
    module_of: dict[str, str] = {}
    for node in hier_nodes:
        module_of[node["inst"]] = node["module"]
    scope_keys = _scope_keys(netlist, module_of, base_to_key)
    for node in hier_nodes:
        path = node["inst"]
        base = node["module"]
        key = scope_keys.get(path) or module_key(
            netlist["modules"], base, path, base_to_key
        )
        mod = netlist["modules"].get(key) or {}
        decl = decls.get(base) or {}
        scopes[path] = Scope(
            name=path,
            module=base,
            module_key=key,
            blackbox=_is_blackbox(mod),
            params=_params_for(node, decl),
            ports=_ports_for(mod, decl),
            nets=_nets_for(mod, decl),
            cells=_cells_for(mod, netlist["modules"]),
            src=(
                (mod.get("attributes") or {}).get("src")
                or (decl or {}).get("src")
                or node.get("file")
            ),
            blackbox_attr=bool(decl.get("blackbox")),
        )

    # --- generate scopes: active blocks from the AST, per module instance ---
    # slang-hier lists only the leaf instances, not the generate blocks on
    # the path. Walk the AST block paths once per module instance, so an
    # if/case/nested block becomes a scope even when it holds no instance
    # and has no array index. The zero-width array has no block entry.
    for path in sorted(module_of):
        for rel, gen in (generates.get(path) or {}).items():
            if gen.get("kind") != "block":
                continue
            gpath = f"{path}.{rel}"
            if gpath in scopes:
                continue
            scopes[gpath] = Scope(
                name=gpath,
                module=None,
                src=gen.get("src"),
            )

    # --- unresolved module scopes: yosys cells slang did not report --------
    # slang-hier omits an instance when its module declaration is absent.
    # Yosys still keeps the cell and its connected port names in the netlist.
    for path, base in tuple(module_of.items()):
        key = scope_keys.get(path) or module_key(
            netlist["modules"], base, path, base_to_key
        )
        mod = netlist["modules"].get(key) or {} if key else {}
        for name, cell in sorted((mod.get("cells") or {}).items()):
            cell_type = cell.get("type", "")
            if cell_type in netlist["modules"] or cell_type.startswith("$"):
                continue
            child_path = f"{path}.{name}"
            if child_path in scopes:
                continue
            directions = cell_directions(cell, cell_type, netlist["modules"])
            ports = tuple(
                Port(
                    name=port,
                    direction=(directions or {}).get(port, "unknown"),
                    width=len(bits),
                )
                for port, bits in (cell.get("connections") or {}).items()
            )
            scopes[child_path] = Scope(
                name=child_path,
                module=cell_type,
                blackbox=True,
                unresolved=True,
                ports=ports,
                src=_expand_instance_src(
                    (cell.get("attributes") or {}).get("src"),
                    root,
                    source_cache,
                ),
            )
            module_of[child_path] = cell_type

    # A non-root top is listed at its instance path by slang-hier. Rename
    # that subtree to the module name before the instances are rebuilt.
    scopes, module_of = _reroot_at_top(scopes, module_of, manifest.top, manifest)
    scope_keys = _scope_keys(netlist, module_of, base_to_key)
    for path, key in scope_keys.items():
        scope = scopes.get(path)
        if scope is None or scope.module is None or scope.module_key == key:
            continue
        mod = netlist["modules"].get(key) or {}
        decl = decls.get(scope.module) or {}
        scopes[path] = replace(
            scope,
            module_key=key,
            blackbox=_is_blackbox(mod),
            ports=_ports_for(mod, decl),
            nets=_nets_for(mod, decl),
            cells=_cells_for(mod, netlist["modules"]),
            src=(
                (mod.get("attributes") or {}).get("src")
                or (decl or {}).get("src")
                or scope.src
            ),
        )
    canonical_keys = _canonical_scope_keys(module_of, scope_keys, scopes)
    for path, key in canonical_keys.items():
        scope = scopes.get(path)
        if (
            scope is not None
            and scope.module is not None
            and scope.module_key != key
        ):
            scopes[path] = replace(scope, module_key=key)

    # --- instances: direct child scopes; src = instantiation site ----------
    # The instance's src is the *instantiation in the parent* (the yosys cell
    # src, e.g. tests/rtl/demo.sv:77.14-77.65), not the child module's declaration -
    # that is what the source pane focuses. Fall back to the child scope's own
    # src for a generate-block row (it has no yosys cell). Children are
    # ordered by src line (source order), name as tiebreak.
    for path, scope in scopes.items():
        children = [q for q in scopes if _parent(q) == path]
        # A generate block is transparent to yosys: the cell for a child
        # instance lives in the nearest enclosing module, under the whole
        # dotted path ('g_if.u_if'), not in the generate scope itself.
        container = path
        while container not in module_of:
            parent = _parent(container)
            if parent is None:
                container = ""
                break
            container = parent
        key = (
            scope_keys.get(container)
            or module_key(
                netlist["modules"],
                module_of.get(container, ""),
                container,
                base_to_key,
            )
            if container
            else None
        )
        mod = netlist["modules"].get(key) or {} if key else {}
        insts: list[Instance] = []
        for q in children:
            name = q.rsplit(".", 1)[1]
            cell_path = q[len(container) + 1:] if container else name
            cell = (mod.get("cells") or {}).get(cell_path) or {}
            cell_src = _expand_instance_src(
                (cell.get("attributes") or {}).get("src"),
                root,
                source_cache,
            )
            insts.append(
                Instance(
                    name=name,
                    module=scopes[q].module,
                    params=scopes[q].params,
                    blackbox=scopes[q].blackbox,
                    src=cell_src or scopes[q].src,
                )
            )
        insts.sort(key=lambda i: (_src_line(i.src) or 10**9, i.name))
        scopes[path] = replace(scope, instances=tuple(insts))

    module_keys = {
        key: _module_base(key)
        for key in canonical_keys.values()
        if key in netlist["modules"]
    }
    return Design(
        top=manifest.top,
        scopes=tuple(sorted(scopes.values(), key=lambda s: s.name)),
        connectivity=_build_connectivity(netlist, base_to_key, module_keys),
        boundaries=_build_boundaries(
            netlist, module_of, base_to_key, scope_keys
        ),
        created_by=(
            f"tren.elaborate ({frontend} + slang-hier + slang --ast-json)"
        ),
    )


# --------------------------------------------------------------------------
# Public entry point + CLI
# --------------------------------------------------------------------------


def _drop_stub_modules(netlist: dict, stub_modules: frozenset[str]) -> None:
    """Remove the inferred declarations from the netlist again.

    They exist only so the elaboration accepts the instantiations. With them
    removed, the instance carries no ``port_directions`` and its module is
    absent, which is the shape TREN already reads as a black box: ports from
    the cell, directions unknown.
    """
    modules = netlist.get("modules") or {}
    for module in stub_modules:
        modules.pop(module, None)
    for mod in modules.values():
        for cell in (mod.get("cells") or {}).values():
            if cell.get("type") in stub_modules:
                cell.pop("port_directions", None)


def _stub_writer(
    stubs: dict[str, Stub],
    directory: Path,
    manifest: Manifest,
    root: Path,
    cache: IrCache | None,
    warnings: list[str] | None,
) -> Callable[[], str | None]:
    """A callable that writes the stub file once and returns its path."""
    state: dict[str, str | None] = {}

    def write() -> str | None:
        if "path" in state:
            return state["path"]
        if not stubs:
            state["path"] = None
            return None
        path = (
            cache.stub_path(manifest)
            if cache is not None
            else directory / "tren-stubs.sv"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_stubs(stubs, source=manifest.name))
        state["path"] = str(path)
        if warnings is not None:
            # Without a cache the file lives in the elaboration's temporary
            # directory and is gone when the run ends. Naming it in the
            # warning would point the user at a file that no longer exists.
            shown = path if cache is not None else None
            text = stub_summary(stubs, shown)
            if text:
                warnings.append(text)
        return state["path"]

    return write


def elaborate(
    manifest: Manifest,
    root: str | Path,
    *,
    cache: IrCache | None = None,
    refresh: bool = False,
    frontend: str | None = None,
    warnings_out: list[str] | None = None,
) -> Design:
    root = Path(root)
    warning = slang_warning()
    if warning is not None and warnings_out is not None:
        warnings_out.append(warning)
    if cache is not None and not refresh:
        hit = cache.get(manifest)
        if hit is not None:
            log.note(f"cache hit: {cache.path(manifest)}")
            _log_blackboxes(hit)
            return hit
        log.note(f"cache miss: {cache.path(manifest)}")
    log.note(
        f"elaborate {manifest.name}: top={manifest.top}, "
        f"{len(manifest.sources)} source(s)"
    )
    hier_nodes = run_slang_hier(manifest, root)
    top_instantiated = _top_is_instantiated(hier_nodes, manifest.top)
    with tempfile.TemporaryDirectory(prefix="tren-elab-") as td:
        ast_path = str(Path(td) / "ast.json")
        run_slang_ast(manifest, root, ast_path)
        ast = json.loads(Path(ast_path).read_text())
        stubs = infer_stubs(ast, root)
        if stubs:
            log.note(f"[BLACKBOX] inferred: {', '.join(sorted(stubs))}")
        netlist_path = str(Path(td) / "netlist.json")
        used = run_yosys(
            manifest,
            root,
            netlist_path,
            frontend,
            _stub_writer(stubs, Path(td), manifest, root, cache, warnings_out),
            top_instantiated=top_instantiated,
        )
        netlist = json.loads(Path(netlist_path).read_text())
    log.note(f"netlist frontend: read_{used}")
    if used == "slang":
        _drop_stub_modules(netlist, frozenset(stubs))
    design = build_design(
        manifest,
        hier_nodes,
        netlist,
        _parse_ast_decls(ast, root=root),
        root,
        frontend=f"read_{used}",
    )
    _log_blackboxes(design)
    if cache is not None:
        path = cache.put(manifest, design)
        log.note(f"cache write: {path}")
    return design


def tool_failure_message(exc: subprocess.CalledProcessError) -> str:
    """One backend failure as stderr-ready text (no Python traceback).

    The command line is shell-quoted, so the user can paste it and run it
    again. A yosys ``-p`` script is one argument with semicolons in it, and
    an unquoted copy of that argument is not a valid command.
    """
    tool = (exc.cmd[0] if isinstance(exc.cmd, list) and exc.cmd else "backend").split("/")[-1]
    return (
        f"elaborate: {tool} failed (exit {exc.returncode})\n"
        f"{_tool_diagnostics(exc)}\n"
        f"full command: {log.command_text(exc.cmd)}"
    )


def error_log_text(
    exc: subprocess.CalledProcessError,
    *,
    root: str | Path | None = None,
    warnings: Sequence[str] = (),
    command: str | None = None,
) -> str:
    """Full failure text for a log file: command, warnings and output."""
    cmd = exc.cmd
    tool = "backend"
    if isinstance(cmd, (list, tuple)) and cmd:
        tool = str(cmd[0]).split("/")[-1]
    lines = [
        "TREN error log",
        f"written: {datetime.now().astimezone().isoformat(timespec='seconds')}",
    ]
    if command:
        lines.append(f"command: {command}")
    if root is not None:
        lines.append(f"backend cwd: {Path(root).resolve()}")
    lines.extend(
        [
            "",
            f"backend: {tool}",
            f"exit code: {exc.returncode}",
            f"backend command: {log.command_text(cmd)}",
        ]
    )
    if warnings:
        lines.extend(["", "warnings:"])
        for warning in warnings:
            parts = warning.splitlines() or [""]
            lines.append(f"  [WARNING] {parts[0]}")
            lines.extend(f"  {part}" for part in parts[1:])
    stderr = (exc.stderr or "").rstrip("\n")
    stdout = (exc.stdout or "").rstrip("\n")
    lines.extend(["", "stderr:", stderr or "(no output)"])
    if stdout:
        lines.extend(["", "stdout:", stdout])
    return "\n".join(lines) + "\n"


def write_error_log(
    exc: subprocess.CalledProcessError,
    *,
    root: str | Path | None = None,
    warnings: Sequence[str] = (),
    path: str | Path = "tren_error.log",
    command: str | None = None,
) -> Path | None:
    """Write the full failure to ``path``. Return the path, or None on failure."""
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            error_log_text(exc, root=root, warnings=warnings, command=command),
            encoding="utf-8",
        )
    except (OSError, UnicodeError):
        return None
    return target.resolve()


def report_failure(
    exc: subprocess.CalledProcessError,
    *,
    root: str | Path | None = None,
    warnings: Sequence[str] = (),
    path: str | Path = "tren_error.log",
    prog: str = "tren",
    argv: Sequence[str] | None = None,
) -> Path | None:
    """Print the trimmed failure and write the full log. Return the log path."""
    print(tool_failure_message(exc), file=sys.stderr)
    log.error(f"failure: exit {exc.returncode}")
    log_path = write_error_log(
        exc,
        root=root,
        warnings=warnings,
        path=path,
        command=log.cli_command(prog, argv),
    )
    if log_path is None:
        log.print_warning("could not write the error log")
    else:
        print(f"full log: {log_path}", file=sys.stderr)
    return log_path


def design_summary(design: Design) -> list[str]:
    """The lines ``tren elaborate`` prints after a successful build."""
    n_scopes = len(design.scopes)
    n_modules = sum(1 for s in design.scopes if s.module is not None)
    n_gen = n_scopes - n_modules
    n_bb = sum(1 for s in design.scopes if s.blackbox)
    core = design.scope("top.u_core")
    param_example = ""
    if core is not None and core.params:
        p = core.params[0]
        param_example = f", e.g. {p.name}={p.value!r} ({p.kind})"
    return [
        f"top={design.top}: {n_scopes} scopes "
        f"({n_modules} modules, {n_gen} generate, {n_bb} black-box){param_example}",
        f"  connectivity: {sum(len(c.bits) for c in design.connectivity)} bit-links "
        f"across {len(design.connectivity)} nets",
        f"  boundaries:   {len(design.boundaries)}",
    ]


def blackbox_summary(design: Design) -> list[str]:
    """One log line per black box: its scope and what the design cannot see.

    An unresolved module has no declaration, so its port count covers only
    the ports the instantiation connects. A module marked with a
    ``(* blackbox *)`` attribute has a body the design cannot read. Any other
    black box has no module body. A declared module's port count is its
    declared port count.
    """
    lines: list[str] = []
    for scope in design.scopes:
        if not scope.blackbox:
            continue
        count = len(scope.ports)
        count_text = "1 port" if count == 1 else f"{count} ports"
        if scope.unresolved:
            reason = "no module declaration"
            ports = f"{count_text} from the instantiation"
        elif scope.blackbox_attr:
            reason = "module body unavailable, marked (* blackbox *)"
            ports = f"{count_text} declared"
        else:
            reason = "no module body"
            ports = f"{count_text} declared"
        lines.append(
            f"[BLACKBOX] {scope.name} ({scope.module or '?'}), "
            f"{reason}, {ports}"
        )
    return lines


def _log_blackboxes(design: Design) -> None:
    for line in blackbox_summary(design):
        log.note(line)


def _report_warnings(warnings: Sequence[str]) -> None:
    """Print each warning and put it in the run log."""
    for warning in warnings:
        _warn(warning)


def _warn(message: str) -> None:
    log.print_warning(message)
    log.warning(message)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "manifest",
        type=Path,
        help=(
            ".tren.toml design file (sources relative to --root)"
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="repo root for relative paths",
    )
    parser.add_argument(
        "--cache", type=Path, default=None,
        help="cache directory (default: the cache.dir setting)",
    )
    parser.add_argument("--refresh", action="store_true", help="rebuild even on a cache hit")
    parser.add_argument(
        "--error-log", type=Path, default=Path("tren_error.log"),
        help="write the full backend failure to this file (default: tren_error.log)",
    )
    log.add_arguments(parser)
    parser.add_argument(
        "--frontend", choices=FRONTENDS, default=None,
        help=(
            "yosys frontend for the netlist pass (default: the design file's "
            "frontend, itself 'auto': read_verilog, then read_slang on failure)"
        ),
    )
    args = parser.parse_args(argv)

    logger = log.from_args(args, command=log.cli_command("tren elaborate", argv))
    log.set_active(logger)
    try:
        return _elaborate(args, argv)
    finally:
        log.set_active(None)
        if logger is not None:
            logger.close()


def _elaborate(args: argparse.Namespace, argv: list[str] | None) -> int:
    try:
        settings = load_config().config
    except ConfigError as exc:
        print(f"tren: {exc}", file=sys.stderr)
        log.error(str(exc))
        return 2
    cache = args.cache if args.cache is not None else Path(settings.cache_dir)

    warnings: list[str] = []
    try:
        manifest = load_manifest(args.manifest, root=args.root)
    except (OSError, ValueError) as exc:
        print(f"tren: {exc}", file=sys.stderr)
        log.error(str(exc))
        return 2
    log.note(f"manifest: {args.manifest}")
    duplicate_params = manifest.duplicate_params()
    duplicate_defines = manifest.duplicate_defines()
    for name, value in duplicate_defines.items():
        _warn(
            f"macro {name} is defined more than once; "
            f"using the last value {value}"
        )
    for name, value in duplicate_params.items():
        _warn(
            f"parameter {name} is defined more than once; "
            f"using the last value {value}"
        )
    if duplicate_params:
        manifest = replace(manifest, params=tuple(manifest.params_map().items()))
    if duplicate_defines:
        manifest = replace(manifest, defines=tuple(manifest.defines_map().items()))
    try:
        design = elaborate(
            manifest,
            args.root,
            cache=IrCache(cache, root=args.root),
            refresh=args.refresh,
            frontend=args.frontend,
            warnings_out=warnings,
        )
    except subprocess.CalledProcessError as exc:
        _report_warnings(warnings)
        report_failure(
            exc,
            root=args.root,
            warnings=warnings,
            path=args.error_log,
            prog="tren elaborate",
            argv=argv,
        )
        return 1
    except OSError as exc:
        # A missing backend (for example slang-hier beside a slang that is
        # not the SystemVerilog one) must not lose the warnings that explain
        # why.
        _report_warnings(warnings)
        print(f"tren: {exc}", file=sys.stderr)
        log.error(str(exc))
        return 2

    _report_warnings(warnings)
    for line in design_summary(design):
        print(line)
        log.note(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
