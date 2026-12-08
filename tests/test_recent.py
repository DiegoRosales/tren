"""Unit tests for the recent-project store.

The store is plain JSON in the user state directory. A bad file must never
stop the welcome screen, and the store must never touch a project file.

Run:  nix develop . -c bash -c "PYTHONPATH=src python -m unittest discover -s tests"
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tren.recent import (  # noqa: E402
    MAX_ENTRIES,
    RecentEntry,
    RecentStore,
    entry_from_project,
    recent_path,
    state_directory,
)

from tren.ir import Design  # noqa: E402
from tren.manifest import Manifest  # noqa: E402
from tren.session import Project  # noqa: E402


class PathTests(unittest.TestCase):
    def test_xdg_state_home_is_used_when_absolute(self) -> None:
        env = {"XDG_STATE_HOME": "/var/state", "HOME": "/home/person"}
        self.assertEqual(
            recent_path(env), Path("/var/state/tren/recent.json")
        )

    def test_the_home_fallback_is_used_when_xdg_is_unset(self) -> None:
        env = {"HOME": "/home/person"}
        self.assertEqual(
            recent_path(env),
            Path("/home/person/.local/state/tren/recent.json"),
        )

    def test_a_relative_xdg_state_home_is_ignored(self) -> None:
        env = {"XDG_STATE_HOME": "relative/state", "HOME": "/home/person"}
        self.assertEqual(
            state_directory(env), Path("/home/person/.local/state")
        )

    def test_the_recent_file_override_wins(self) -> None:
        override = Path(tempfile.gettempdir()) / "tren-recent-test" / "recent.json"
        env = {
            "XDG_STATE_HOME": "/var/state",
            "TREN_RECENT_FILE": str(override),
        }
        self.assertEqual(recent_path(env), override.resolve())

    def test_the_environment_is_read_when_no_mapping_is_given(self) -> None:
        with mock.patch.dict(
            os.environ, {"XDG_STATE_HOME": "/var/state"}, clear=True
        ):
            self.assertEqual(
                recent_path(), Path("/var/state/tren/recent.json")
            )


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="tren-recent-")
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.store = RecentStore(self.root / "state" / "recent.json")

    def _entry(self, name: str, opened: float = 1.0) -> RecentEntry:
        return RecentEntry(
            target=self.root / name,
            top="top",
            root=self.root,
            opened=opened,
        )

    def test_save_and_load_round_trip_the_full_request(self) -> None:
        entry = RecentEntry(
            target=self.root / "project.xpr",
            top="alu_top",
            name="alu",
            defines=(("SYNTHESIS", "1"),),
            params=(("WIDTH", "16"),),
            format="vivado",
            root=self.root,
            opened=123.5,
        )
        self.store.add(entry)
        self.assertEqual(self.store.load(), [entry])
        self.assertEqual(self.store.entries(), [entry])

    def test_save_creates_the_parent_and_leaves_no_temp_file(self) -> None:
        self.store.save([self._entry("a.sv")])
        self.assertTrue(self.store.path.is_file())
        self.assertEqual(
            list(self.store.path.parent.glob("*.tmp-*")), []
        )

    def test_a_corrupt_file_gives_an_empty_list(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text("{not json")
        self.assertEqual(self.store.load(), [])

    def test_a_file_that_is_not_utf8_gives_an_empty_list(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_bytes(b"\xff\xfe\x00not utf8")
        self.assertEqual(self.store.load(), [])

    def test_a_non_object_file_gives_an_empty_list(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text("[]")
        self.assertEqual(self.store.load(), [])

    def test_a_bad_entry_is_skipped_and_the_rest_survive(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(
            '{"version": 1, "entries": ['
            '{"target": 5},'
            '{"top": "no-target"},'
            '{"target": "/project/a.sv", "opened": 2}'
            "]}"
        )
        loaded = self.store.load()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].target, Path("/project/a.sv"))

    def test_an_entry_with_a_target_and_files_is_skipped(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(
            '{"version": 1, "entries": ['
            '{"target": "/project/a.sv", "files": ["/project/b.sv"]}'
            "]}"
        )
        self.assertEqual(self.store.load(), [])

    def test_a_file_entry_with_a_format_is_skipped(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(
            '{"version": 1, "entries": ['
            '{"files": ["/project/a.sv"], "format": "f"}'
            "]}"
        )
        self.assertEqual(self.store.load(), [])

    def test_an_out_of_range_open_time_is_skipped(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(
            '{"version": 1, "entries": ['
            '{"target": "/project/a.sv", "opened": 1e400}'
            "]}"
        )
        self.assertEqual(self.store.load(), [])

    def test_a_path_with_a_null_byte_is_skipped(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(
            '{"version": 1, "entries": ['
            '{"target": "/project/\\u0000a.sv"}'
            "]}"
        )
        self.assertEqual(self.store.load(), [])

    def test_an_unknown_format_is_skipped(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text(
            '{"version": 1, "entries": ['
            '{"target": "/project/a.sv", "format": "bogus"}'
            "]}"
        )
        self.assertEqual(self.store.load(), [])

    def test_a_missing_file_gives_an_empty_list(self) -> None:
        self.assertEqual(self.store.load(), [])

    def test_add_puts_the_newest_first(self) -> None:
        self.store.add(self._entry("old.sv", opened=1))
        self.store.add(self._entry("new.sv", opened=2))
        self.assertEqual(
            [entry.target.name for entry in self.store.load()],
            ["new.sv", "old.sv"],
        )

    def test_a_repeated_request_moves_to_the_top(self) -> None:
        old = self._entry("a.sv", opened=1)
        other = self._entry("b.sv", opened=2)
        self.store.save([old, other])
        self.store.add(self._entry("a.sv", opened=3))
        loaded = self.store.load()
        self.assertEqual(
            [entry.target.name for entry in loaded], ["a.sv", "b.sv"]
        )
        self.assertEqual(loaded[0].opened, 3)

    def test_the_list_is_capped(self) -> None:
        for index in range(MAX_ENTRIES + 3):
            self.store.add(self._entry(f"d{index}.sv", opened=float(index)))
        loaded = self.store.load()
        self.assertEqual(len(loaded), MAX_ENTRIES)
        self.assertEqual(loaded[0].target.name, f"d{MAX_ENTRIES + 2}.sv")
        self.assertEqual(loaded[-1].target.name, "d3.sv")

    def test_forget_removes_one_entry(self) -> None:
        first = self._entry("a.sv")
        second = self._entry("b.sv")
        self.store.save([first, second])
        remaining = self.store.forget(first)
        self.assertEqual(remaining, [second])
        self.assertEqual(self.store.load(), [second])

    def test_update_replaces_the_old_key_and_moves_to_the_front(self) -> None:
        old = self._entry("a.sv", opened=1)
        other = self._entry("b.sv", opened=2)
        self.store.save([other, old])
        new = RecentEntry(
            files=(str(self.root / "a.sv"), str(self.root / "c.sv")),
            top="top",
            root=self.root,
            opened=3,
        )
        remaining = self.store.update(old.key, new)
        self.assertEqual(remaining, [new, other])
        self.assertEqual(self.store.load(), [new, other])

    def test_update_adds_the_entry_when_the_old_key_is_absent(self) -> None:
        other = self._entry("b.sv", opened=2)
        self.store.save([other])
        new = self._entry("a.sv", opened=3)
        remaining = self.store.update(("not", "here"), new)
        self.assertEqual(remaining, [new, other])

    def test_update_removes_a_duplicate_new_key(self) -> None:
        old = self._entry("a.sv", opened=1)
        new = self._entry("a.sv", opened=2)
        other = self._entry("b.sv", opened=3)
        self.store.save([old, new, other])
        remaining = self.store.update(old.key, new)
        self.assertEqual(remaining, [new, other])
        self.assertEqual(len(self.store.load()), 2)

    def test_update_caps_the_list(self) -> None:
        entries = [
            self._entry(f"d{index}.sv", opened=float(index))
            for index in range(MAX_ENTRIES)
        ]
        self.store.save(entries)
        new = self._entry("new.sv", opened=99)
        remaining = self.store.update(entries[0].key, new)
        self.assertEqual(len(remaining), MAX_ENTRIES)
        self.assertEqual(remaining[0], new)
        self.assertNotIn(entries[0], remaining)

    def test_a_newer_schema_is_read_but_never_overwritten(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        original = (
            '{"version": 2, "entries": ['
            '{"target": "/project/a.sv", "opened": 1}'
            "]}"
        )
        self.store.path.write_text(original)
        loaded = self.store.load()
        self.assertEqual(len(loaded), 1)
        with self.assertRaises(OSError):
            self.store.add(loaded[0])
        self.assertEqual(self.store.path.read_text(), original)

    def test_an_invalid_schema_version_gives_an_empty_list(self) -> None:
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_text('{"version": "two", "entries": []}')
        self.assertEqual(self.store.load(), [])

    def test_forget_does_not_touch_the_project_file(self) -> None:
        project = self.root / "a.sv"
        project.write_text("module top; endmodule\n")
        entry = self._entry("a.sv")
        self.store.add(entry)
        self.store.forget(entry)
        self.assertTrue(project.is_file())


class EntryFromProjectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="tren-project-")
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)

    def _project(self, **kwargs) -> Project:
        manifest = kwargs.pop(
            "manifest", Manifest(sources=("a.sv",), top="alu_top")
        )
        return Project(
            manifest=manifest,
            design=Design(top=manifest.top),
            root=self.root,
            cache=self.root / "cache",
            **kwargs,
        )

    def test_a_design_file_is_the_target(self) -> None:
        design = self.root / "design.tren.toml"
        entry = entry_from_project(
            self._project(design_path=design), name="alu", opened=5.0
        )
        self.assertEqual(entry.target, design)
        self.assertEqual(entry.files, ())
        self.assertEqual(entry.defines, ())
        self.assertEqual(entry.params, ())
        self.assertIsNone(entry.top)
        self.assertIsNone(entry.name)
        self.assertEqual(entry.root, self.root.resolve())
        self.assertEqual(entry.format, "auto")
        self.assertEqual(entry.opened, 5.0)

    def test_a_manifest_is_the_target_when_no_design_file_exists(self) -> None:
        manifest = self.root / "manifest.json"
        manifest.write_text("{}")
        entry = entry_from_project(
            self._project(manifest_path=manifest), opened=5.0
        )
        self.assertEqual(entry.target, manifest)
        self.assertEqual(entry.files, ())
        self.assertIsNone(entry.top)

    def test_a_session_with_no_file_lists_its_sources(self) -> None:
        manifest = Manifest(
            sources=("a.sv", "rtl/b.sv"),
            top="alu_top",
            defines=(("SYNTHESIS", "1"),),
            params=(("WIDTH", "16"),),
        )
        entry = entry_from_project(
            self._project(manifest=manifest),
            name="alu",
            opened=5.0,
        )
        self.assertIsNone(entry.target)
        self.assertEqual(
            entry.files,
            (
                str((self.root / "a.sv").resolve()),
                str((self.root / "rtl" / "b.sv").resolve()),
            ),
        )
        self.assertEqual(entry.defines, (("SYNTHESIS", "1"),))
        self.assertEqual(entry.params, (("WIDTH", "16"),))
        self.assertEqual(entry.name, "alu")


class MissingTargetTests(unittest.TestCase):
    def test_an_existing_target_is_available(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "design.tren.toml"
            target.write_text("")
            self.assertFalse(RecentEntry(target=target).missing())

    def test_a_missing_target_is_missing(self) -> None:
        self.assertTrue(
            RecentEntry(target=Path("/nonexistent/design.tren.toml")).missing()
        )

    def test_every_file_must_exist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            present = root / "a.sv"
            present.write_text("")
            self.assertFalse(RecentEntry(files=(str(present),)).missing())
            self.assertTrue(
                RecentEntry(
                    files=(str(present), str(root / "gone.sv"))
                ).missing()
            )

    def test_an_empty_request_is_missing(self) -> None:
        self.assertTrue(RecentEntry().missing())


if __name__ == "__main__":
    unittest.main()
