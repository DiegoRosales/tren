"""The TREN design file: the `.tren.toml` file that `tren open` reopens.

The file holds every `Manifest` field plus the optional `root` key. The key
names the directory that the relative `sources` and `incdirs` entries
resolve from. Without that key, paths are relative to the design file, so a
design and its file survive a move together. A relative `root` value
resolves from the design file. A session-only temporary draft is the
exception: its paths are relative to the session root, because the draft does
not move with the design. Paths in memory are relative to the session root,
the same anchor the elaborator uses.

The read and the write are lossless when the caller passes the file's root
to `write_design_file` as ``design_root``. Without that argument the write
drops the key, because `Manifest` has no root field.

An unknown key, a wrong type or malformed TOML stops the read with an error
that names the path. A typo therefore cannot change the design in silence.
"""

from __future__ import annotations

import hashlib
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .manifest import FRONTENDS, Manifest

DESIGN_SUFFIX = ".tren.toml"
DEFAULT_DESIGN_NAME = "design" + DESIGN_SUFFIX


@dataclass(frozen=True)
class DesignDigest:
    """The content hash, size and mtime of one design file.

    The hash is the comparison key. Size and mtime are recorded for diagnosis
    only: an edit in the same second keeps both values and still changes the
    bytes.
    """

    sha256: str
    size: int
    mtime_ns: int

    @classmethod
    def read(cls, path: str | Path) -> DesignDigest:
        """Read the file and return its digest."""
        path = Path(path)
        return cls.of_bytes(path.read_bytes(), path)

    @classmethod
    def of_bytes(cls, data: bytes, path: str | Path) -> DesignDigest:
        """Hash these bytes with the size and mtime of the named file."""
        path = Path(path)
        stat = path.stat()
        return cls(
            sha256=hashlib.sha256(data).hexdigest(),
            size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
        )

    def matches(self, other: DesignDigest | None) -> bool:
        """True when both digests name the same file content."""
        return other is not None and self.sha256 == other.sha256


def _read_toml(path: Path, data: bytes | None = None) -> dict:
    try:
        text = path.read_text() if data is None else data.decode()
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: invalid TOML: {exc}") from exc


_STRING_FIELDS = ("name", "root", "top", "frontend")
_ARRAY_FIELDS = ("sources", "incdirs", "slang_flags", "yosys_flags", "blackboxes")
_PAIR_FIELDS = ("defines", "params")
_FIELDS = _STRING_FIELDS + _ARRAY_FIELDS + _PAIR_FIELDS


def is_project_config_name(path: str | Path) -> bool:
    """True only for the bare ``.tren.toml`` name.

    That name is the project configuration file.
    """
    return Path(path).name == DESIGN_SUFFIX


def is_design_file(path: str | Path) -> bool:
    """True for a named ``.tren.toml`` file; existence is not checked.

    The bare ``.tren.toml`` name is the project configuration file, not a
    design file, so it returns False.
    """
    name = Path(path).name
    return not is_project_config_name(name) and name.endswith(DESIGN_SUFFIX)


def _string(data: dict, key: str, default: str, path: Path) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ValueError(
            f"{path}: {key!r} must be a string, "
            f"got {type(value).__name__}"
        )
    return value


def _strings(data: dict, key: str, path: Path) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise ValueError(f"{path}: {key!r} must be an array of strings")
    return tuple(value)


def _pairs(data: dict, key: str, path: Path) -> tuple[tuple[str, str], ...]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"{path}: {key!r} must be a table of strings")
    pairs: list[tuple[str, str]] = []
    for name, item in value.items():
        if not isinstance(item, str):
            raise ValueError(
                f"{path}: {key!r} value for {name!r} must be a string, "
                f"got {type(item).__name__}"
            )
        pairs.append((name, item))
    return tuple(pairs)


def _design_root(data: dict, path: Path) -> Path | None:
    """The root directory the file names, resolved; None when it names none.

    A relative value resolves from the design file's directory. The value
    must be a non-empty string that names an existing directory.
    """
    value = data.get("root")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(
            f"{path}: 'root' must be a string, got {type(value).__name__}"
        )
    if not value.strip():
        raise ValueError(f"{path}: 'root' must not be empty")
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = path.resolve().parent / candidate
    candidate = candidate.resolve()
    if not candidate.is_dir():
        raise ValueError(
            f"{path}: 'root' must name a directory, got {candidate}"
        )
    return candidate


def design_file_root(path: str | Path, data: bytes | None = None) -> Path | None:
    """The root directory a design file names, or None when it names none.

    A relative value resolves from the design file's directory. A wrong type,
    an empty value or a value that is not a directory raises ValueError with
    the path. ``data`` is the file content when the caller already read it;
    the parse then uses those bytes, not a new read.
    """
    path = Path(path)
    return _design_root(_read_toml(path, data), path)


def _root_relative(entry: str, base: Path, root: Path) -> str:
    """Express a design-file path relative to the session root."""
    candidate = Path(entry)
    if not candidate.is_absolute():
        candidate = base / candidate
    return os.path.relpath(candidate, root)


def _file_relative(entry: str, root: Path, base: Path) -> str:
    """Express a root-relative manifest path relative to ``base``."""
    candidate = Path(entry)
    if not candidate.is_absolute():
        candidate = root / candidate
    return os.path.relpath(candidate, base)


def read_design_file(
    path: str | Path,
    *,
    root: str | Path,
    data: bytes | None = None,
    base: str | Path | None = None,
) -> Manifest:
    """Read a ``.tren.toml`` design file into a Manifest.

    ``root`` anchors the returned paths. Source and incdir entries convert
    from the directory the file's ``root`` key names, or from the file's own
    directory when it names none. A ``base`` argument replaces both anchors.
    A blackbox glob or module name stays verbatim. A missing field takes its
    default. An unknown key, a wrong type, a bad ``frontend``, a bad ``root``
    and invalid TOML raise ValueError with the path. ``data`` is the file
    content when the caller already read it; the parse then uses those bytes,
    not a new read.
    """
    path = Path(path)
    root = Path(root).resolve()
    data = _read_toml(path, data)
    for key in data:
        if key not in _FIELDS:
            raise ValueError(f"{path}: unknown design file key: {key!r}")

    name = _string(data, "name", "design", path)
    top = _string(data, "top", "top", path)
    frontend = _string(data, "frontend", "auto", path)
    if frontend not in FRONTENDS:
        raise ValueError(
            f"{path}: 'frontend' must be one of {', '.join(FRONTENDS)}, "
            f"got {frontend!r}"
        )

    file_root = _design_root(data, path)
    if base is not None:
        base = Path(base).resolve()
    elif file_root is not None:
        base = file_root
    else:
        base = path.resolve().parent
    sources = tuple(
        _root_relative(entry, base, root)
        for entry in _strings(data, "sources", path)
    )
    incdirs = tuple(
        _root_relative(entry, base, root)
        for entry in _strings(data, "incdirs", path)
    )
    return Manifest(
        name=name,
        sources=sources,
        incdirs=incdirs,
        defines=_pairs(data, "defines", path),
        params=_pairs(data, "params", path),
        top=top,
        blackboxes=_strings(data, "blackboxes", path),
        slang_flags=_strings(data, "slang_flags", path),
        yosys_flags=_strings(data, "yosys_flags", path),
        frontend=frontend,
    )


def design_file_top(
    path: str | Path, data: bytes | None = None
) -> str | None:
    """The top module a design file names, or None when it names none.

    A caller that reloads a design file can keep the live top when the file
    omits the field. A wrong type raises ValueError with the path. ``data``
    is the file content when the caller already read it; the parse then uses
    those bytes, not a new read.
    """
    path = Path(path)
    data = _read_toml(path, data)
    value = data.get("top")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(
            f"{path}: 'top' must be a string, got {type(value).__name__}"
        )
    return value


def _ascii_char(char: str) -> str:
    """One character as ASCII.

    A printable ASCII character stays verbatim. A control character uses
    ``\\b``, ``\\t``, ``\\n``, ``\\f``, ``\\r`` or ``\\u00XX``. A code point
    above U+007F uses ``\\uXXXX`` up to U+FFFF and ``\\UXXXXXXXX`` above. A
    surrogate code point raises ValueError: TOML rejects a surrogate escape.
    """
    code = ord(char)
    if char == "\b":
        return "\\b"
    if char == "\t":
        return "\\t"
    if char == "\n":
        return "\\n"
    if char == "\f":
        return "\\f"
    if char == "\r":
        return "\\r"
    if 0x20 <= code <= 0x7E:
        return char
    if 0xD800 <= code <= 0xDFFF:
        raise ValueError(
            f"cannot write surrogate code point U+{code:04X} as ASCII"
        )
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    return f"\\U{code:08x}"


def _toml_string(value: str) -> str:
    """A TOML basic string. The output is ASCII.

    ``"`` and ``\\`` take a short escape. Every other character goes through
    ``_ascii_char``. A surrogate code point raises ValueError.
    """
    parts = ['"']
    for char in value:
        if char == '"':
            parts.append('\\"')
        elif char == "\\":
            parts.append("\\\\")
        else:
            parts.append(_ascii_char(char))
    parts.append('"')
    return "".join(parts)


def _comment_text(value: str) -> str:
    """Comment text that is ASCII and stays on one line.

    A printable ASCII character stays verbatim. Every other character takes
    the ``_ascii_char`` escape, so a newline cannot break the comment.
    """
    return "".join(_ascii_char(char) for char in value)


def _toml_array(key: str, values: tuple[str, ...]) -> str:
    if not values:
        return f"{key} = []"
    if len(values) == 1:
        return f"{key} = [{_toml_string(values[0])}]"
    body = "\n".join(f"  {_toml_string(value)}," for value in values)
    return f"{key} = [\n{body}\n]"


def _merged(pairs: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """A TOML table cannot repeat a key, so the last value wins."""
    merged: dict[str, str] = {}
    for name, value in pairs:
        merged[name] = value
    return merged


def write_design_file(
    manifest: Manifest,
    path: str | Path,
    root: str | Path,
    *,
    base: str | Path | None = None,
    design_root: str | Path | None = None,
) -> Path:
    """Write ``manifest`` as a ``.tren.toml`` design file; return the path.

    ``root`` anchors the manifest's relative paths. The file stores its
    sources and incdirs relative to its own directory, or relative to ``base``
    when the caller gives one. ``design_root`` writes the ``root`` key and
    makes that directory the anchor instead. A write without ``design_root``
    drops an existing ``root`` key. When the anchor is not the file's own
    directory, the header names it instead of a reopen command. ``path``
    resolves from ``root`` when it is relative, and ``~`` is accepted. Parent
    directories are made. The write is ASCII: a non-ASCII value becomes a
    ``\\uXXXX`` or ``\\UXXXXXXXX`` escape. A value with a surrogate code point
    raises ValueError and writes nothing.
    """
    root = Path(root).resolve()
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = root / target
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if design_root is not None:
        design_root = Path(design_root).expanduser().resolve()
        base = design_root
    elif base is None:
        base = target.parent
    else:
        base = Path(base).resolve()

    if base == target.parent:
        header = (
            "# TREN design file. Reopen with: "
            f"tren open {_comment_text(target.name)}"
        )
    else:
        header = (
            "# TREN design file. Paths are relative to "
            f"{_comment_text(str(base))}."
        )
    lines = [
        header,
        f"name = {_toml_string(manifest.name)}",
        f"top = {_toml_string(manifest.top)}",
        f"frontend = {_toml_string(manifest.frontend)}",
    ]
    if design_root is not None:
        lines.append(
            f"root = {_toml_string(os.path.relpath(design_root, target.parent))}"
        )
    lines.extend(
        [
            _toml_array(
                "sources",
                tuple(_file_relative(s, root, base) for s in manifest.sources),
            ),
            _toml_array(
                "incdirs",
                tuple(_file_relative(i, root, base) for i in manifest.incdirs),
            ),
            _toml_array("slang_flags", manifest.slang_flags),
            _toml_array("yosys_flags", manifest.yosys_flags),
            _toml_array("blackboxes", manifest.blackboxes),
        ]
    )
    defines = _merged(manifest.defines)
    params = _merged(manifest.params)
    if defines:
        lines.append("")
        lines.append("[defines]")
        lines.extend(
            f"{_toml_string(name)} = {_toml_string(value)}"
            for name, value in defines.items()
        )
    if params:
        lines.append("")
        lines.append("[params]")
        lines.extend(
            f"{_toml_string(name)} = {_toml_string(value)}"
            for name, value in params.items()
        )
    target.write_text("\n".join(lines) + "\n")
    return target


def check_design_file_target(path: str | Path) -> None:
    """Raise ValueError when ``path`` is not a named design file.

    The bare ``.tren.toml`` name is the project configuration file. A
    ``.json`` name is rejected as a JSON manifest. Any other name must end
    with ``.tren.toml``.
    """
    path = Path(path)
    if is_project_config_name(path):
        raise ValueError(
            f"{path}: {DESIGN_SUFFIX} is the project configuration file, "
            "not a design file; add a name before the suffix"
        )
    if path.suffix.lower() == ".json":
        raise ValueError(
            f"{path}: JSON manifests are not supported; use a "
            f"{DESIGN_SUFFIX} design file"
        )
    if not is_design_file(path):
        raise ValueError(
            f"{path}: not a design file; use a name ending with "
            f"{DESIGN_SUFFIX}"
        )


def load_manifest(path: str | Path, *, root: str | Path) -> Manifest:
    """Read a ``.tren.toml`` design file.

    The bare ``.tren.toml`` name is the project configuration file. A
    ``.json`` name, or any other name, raises ValueError with the path.
    """
    path = Path(path)
    check_design_file_target(path)
    return read_design_file(path, root=root)
