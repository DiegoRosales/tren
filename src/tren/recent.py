"""Recent launch requests for the welcome screen.

A successful open stores the full launch request in the user state directory.
A live session replaces its row when it adds sources or writes a design file,
so the row shows the last state of that session. The file is plain JSON,
separate from the configuration and from the IR cache. The welcome screen
shows the entries newest first. A corrupt or unreadable file gives an empty
list, so a bad history never stops the screen. A file from a newer schema is
read but never rewritten, so a downgrade cannot discard it.
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import log

if TYPE_CHECKING:
    from .session import Project

RECENT_ENV = "TREN_RECENT_FILE"
SCHEMA_VERSION = 1
MAX_ENTRIES = 12


def state_directory(env: Mapping[str, str] | None = None) -> Path:
    """The base state directory: ``$XDG_STATE_HOME`` or ``~/.local/state``.

    A relative ``XDG_STATE_HOME`` is invalid by the XDG specification, so it
    falls back to the home directory.
    """
    values = os.environ if env is None else env
    xdg = values.get("XDG_STATE_HOME", "")
    if xdg and Path(xdg).is_absolute():
        return Path(xdg)
    home = values.get("HOME")
    base = Path(home) if home else Path.home()
    return base / ".local" / "state"


def recent_path(env: Mapping[str, str] | None = None) -> Path:
    """The recent-list path. ``TREN_RECENT_FILE`` overrides it."""
    values = os.environ if env is None else env
    override = values.get(RECENT_ENV)
    if override:
        return Path(override).expanduser().resolve()
    return state_directory(values) / "tren" / "recent.json"


def _pair_list(value: object) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError("expected a list of name/value pairs")
    pairs: list[tuple[str, str]] = []
    for item in value:
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
        ):
            raise ValueError("expected a list of name/value pairs")
        pairs.append((item[0], item[1]))
    return tuple(pairs)


def _string_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise ValueError("expected a list of strings")
    if any("\x00" in item for item in value):
        raise ValueError("a path must not contain a null byte")
    return tuple(value)


def _optional_string(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null")
    return value


def _optional_path(value: object, field: str) -> Path | None:
    text = _optional_string(value, field)
    if text is None:
        return None
    if "\x00" in text:
        raise ValueError(f"{field} must not contain a null byte")
    return Path(text)


@dataclass(frozen=True)
class RecentEntry:
    """One successful open, as the launch request that produced it."""

    target: Path | None = None
    files: tuple[str, ...] = ()
    top: str | None = None
    name: str | None = None
    defines: tuple[tuple[str, str], ...] = ()
    params: tuple[tuple[str, str], ...] = ()
    format: str = "auto"
    root: Path | None = None
    opened: float = 0.0

    @property
    def key(self) -> tuple[object, ...]:
        """The normalised request, without the open time."""
        return (
            None if self.target is None else str(self.target),
            tuple(str(path) for path in self.files),
            self.top or "",
            self.name or "",
            tuple(self.defines),
            tuple(self.params),
            self.format,
            None if self.root is None else str(self.root),
        )

    def missing(self) -> bool:
        """True when the target, or one file of a file list, is gone."""
        try:
            if self.files:
                return not all(Path(path).exists() for path in self.files)
            if self.target is None:
                return True
            return not self.target.exists()
        except (OSError, ValueError):
            return True

    def to_json(self) -> dict[str, object]:
        return {
            "target": None if self.target is None else str(self.target),
            "files": list(self.files),
            "top": self.top,
            "name": self.name,
            "defines": [list(pair) for pair in self.defines],
            "params": [list(pair) for pair in self.params],
            "format": self.format,
            "root": None if self.root is None else str(self.root),
            "opened": self.opened,
        }

    @classmethod
    def from_json(cls, value: object) -> RecentEntry:
        if not isinstance(value, dict):
            raise ValueError("a recent entry must be an object")
        opened = value.get("opened", 0.0)
        if not isinstance(opened, (int, float)) or isinstance(opened, bool):
            raise ValueError("opened must be a number")
        try:
            opened_value = float(opened)
        except (OverflowError, ValueError) as exc:
            raise ValueError("opened must be a finite number") from exc
        if not math.isfinite(opened_value):
            raise ValueError("opened must be a finite number")
        fmt = value.get("format", "auto")
        if not isinstance(fmt, str):
            raise ValueError("format must be a string")
        if fmt not in ("auto", "f", "vivado"):
            raise ValueError("format must be auto, f or vivado")
        entry = cls(
            target=_optional_path(value.get("target"), "target"),
            files=_string_tuple(value.get("files")),
            top=_optional_string(value.get("top"), "top"),
            name=_optional_string(value.get("name"), "name"),
            defines=_pair_list(value.get("defines")),
            params=_pair_list(value.get("params")),
            format=fmt,
            root=_optional_path(value.get("root"), "root"),
            opened=opened_value,
        )
        if entry.target is None and not entry.files:
            raise ValueError("a recent entry has no target or source files")
        if entry.target is not None and entry.files:
            raise ValueError("a recent entry has both a target and source files")
        if entry.files and entry.format != "auto":
            raise ValueError("a source file list does not take a format")
        return entry


def _deduplicate(entries: list[RecentEntry]) -> list[RecentEntry]:
    seen: set[tuple[object, ...]] = set()
    unique: list[RecentEntry] = []
    for entry in entries:
        if entry.key in seen:
            continue
        seen.add(entry.key)
        unique.append(entry)
    return unique


def entry_from_project(
    project: Project,
    *,
    name: str | None = None,
    opened: float | None = None,
) -> RecentEntry:
    """Build the recent entry for the live state of a session.

    A design file wins, then a JSON manifest. A session with neither becomes
    a source-file list, because a later open must reproduce the same files,
    defines and parameters. The path of a source file resolves against the
    project root.

    The entry for a design file or a manifest leaves out the top module and
    the name: the file carries both, and `load_target` rejects those options
    for such a target.
    """
    root = Path(project.root).resolve()
    manifest = project.manifest
    target = (
        project.design_path
        if project.design_path is not None
        else project.manifest_path
    )
    if target is not None:
        return RecentEntry(
            target=Path(target).resolve(),
            format="auto",
            root=root,
            opened=time.time() if opened is None else opened,
        )
    files: list[str] = []
    for source in manifest.sources:
        path = Path(source)
        if not path.is_absolute():
            path = root / path
        files.append(str(path.resolve()))
    return RecentEntry(
        files=tuple(files),
        top=manifest.top,
        name=name,
        defines=manifest.defines,
        params=manifest.params,
        format="auto",
        root=root,
        opened=time.time() if opened is None else opened,
    )


class RecentStore:
    """The recent list on disk. The store never touches a project file."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else recent_path(env)
        self._newer_version: int | None = None

    def load(self) -> list[RecentEntry]:
        """Read the list. A bad file gives an empty list and a log note."""
        self._newer_version = None
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError) as exc:
            log.warning(f"recent list not readable: {self.path}: {exc}")
            return []
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, UnicodeError) as exc:
            log.warning(f"recent list is not valid JSON: {self.path}: {exc}")
            return []
        if not isinstance(data, dict):
            log.warning(f"recent list is not an object: {self.path}")
            return []
        version = data.get("version", SCHEMA_VERSION)
        if not isinstance(version, int) or isinstance(version, bool):
            log.warning(f"recent list has an invalid version: {self.path}")
            return []
        if version > SCHEMA_VERSION:
            self._newer_version = version
            log.warning(
                f"recent list version {version} is newer than "
                f"{SCHEMA_VERSION}: {self.path}"
            )
        raw = data.get("entries", [])
        if not isinstance(raw, list):
            log.warning(f"recent list has no entry array: {self.path}")
            return []
        entries: list[RecentEntry] = []
        for item in raw:
            try:
                entries.append(RecentEntry.from_json(item))
            except (TypeError, ValueError, OverflowError) as exc:
                log.warning(f"recent entry skipped: {self.path}: {exc}")
        return _deduplicate(entries)[:MAX_ENTRIES]

    def save(self, entries: list[RecentEntry]) -> None:
        """Write the list atomically, creating the parent directory.

        A file that a newer schema wrote is read-only. Raising here keeps the
        callers' existing error handling: a history problem never stops a
        session.
        """
        if self._newer_version is not None:
            raise OSError(
                f"{self.path} was written by recent schema version "
                f"{self._newer_version}; this tren reads version "
                f"{SCHEMA_VERSION} and will not overwrite it"
            )
        payload = {
            "version": SCHEMA_VERSION,
            "entries": [entry.to_json() for entry in entries[:MAX_ENTRIES]],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(
            f"{self.path.name}.tmp-{os.getpid()}"
        )
        try:
            temporary.write_text(
                json.dumps(payload, indent=2) + "\n", encoding="utf-8"
            )
            os.replace(temporary, self.path)
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise

    def entries(self) -> list[RecentEntry]:
        return self.load()

    def add(self, entry: RecentEntry) -> list[RecentEntry]:
        """Put the entry first, remove an older match, and save."""
        entries = [entry]
        entries.extend(old for old in self.load() if old.key != entry.key)
        entries = entries[:MAX_ENTRIES]
        self.save(entries)
        return entries

    def update(
        self,
        old_key: tuple[object, ...] | None,
        entry: RecentEntry,
    ) -> list[RecentEntry]:
        """Replace the old entry with the new one and put it first.

        Remove the entry for ``old_key`` and any entry with the new key, then
        prepend the new entry and save. A session that adds sources or writes
        a design file keeps one row, and that row shows the live state.
        """
        entries = [entry]
        for old in self.load():
            if old.key == old_key or old.key == entry.key:
                continue
            entries.append(old)
        entries = entries[:MAX_ENTRIES]
        self.save(entries)
        return entries

    def forget(self, entry: RecentEntry) -> list[RecentEntry]:
        """Remove the entry that matches the given request and save."""
        entries = [old for old in self.load() if old.key != entry.key]
        self.save(entries)
        return entries
