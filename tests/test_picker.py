"""Unit tests for the fzf source picker.

The subprocess path is exercised with a small script that records its input
and prints one selection, so no terminal is needed. The real fzf UI is a
manual check.
"""

from __future__ import annotations

import os
import shlex
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tren.designfile import is_project_config_name  # noqa: E402
from tren.picker import (  # noqa: E402
    PickerError,
    fzf_command,
    path_candidates,
    path_fzf_command,
    pick_paths,
    pick_sources,
    selection_from_output,
    source_candidates,
)


class SourceCandidateTests(unittest.TestCase):
    def test_collects_sv_and_v_recursively_in_sorted_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sub").mkdir()
            (root / "b.v").write_text("")
            (root / "a.sv").write_text("")
            (root / "sub" / "c.sv").write_text("")
            (root / "notes.txt").write_text("")

            self.assertEqual(
                source_candidates(root),
                sorted(
                    [
                        (root / "a.sv").resolve(),
                        (root / "b.v").resolve(),
                        (root / "sub" / "c.sv").resolve(),
                    ]
                ),
            )

    def test_prunes_version_control_cache_and_build_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in (".git", ".cache", "build", "obj"):
                (root / name).mkdir()
                (root / name / "hidden.sv").write_text("")
            (root / "sub").mkdir()
            (root / "sub" / "visible.sv").write_text("")
            (root / "top.sv").write_text("")

            self.assertEqual(
                source_candidates(root),
                [
                    (root / "sub" / "visible.sv").resolve(),
                    (root / "top.sv").resolve(),
                ],
            )

    def test_an_explicit_skip_prunes_the_session_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = root / "ir_cache"
            cache.mkdir()
            (cache / "top.stubs.sv").write_text("")
            (root / "top.sv").write_text("")

            self.assertEqual(
                source_candidates(root, skip=(cache,)),
                [(root / "top.sv").resolve()],
            )


class SelectionTests(unittest.TestCase):
    def test_resolves_relative_paths_and_ignores_empty_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sub").mkdir()
            self.assertEqual(
                selection_from_output("a.sv\0sub/b.v\0", root),
                [(root / "a.sv").resolve(), (root / "sub" / "b.v").resolve()],
            )

    def test_keeps_an_absolute_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            absolute = (root / "a.sv").resolve()
            self.assertEqual(
                selection_from_output(f"{absolute}\0", root),
                [absolute],
            )


class CommandTests(unittest.TestCase):
    def test_the_command_is_multi_select_nul_terminated_with_a_preview(self) -> None:
        argv = fzf_command("/usr/bin/fzf")
        self.assertEqual(argv[0], "/usr/bin/fzf")
        for flag in ("--multi", "--read0", "--print0", "--preview"):
            self.assertIn(flag, argv)
        self.assertIn("tab: add, enter: apply", argv)
        self.assertIn("{}", argv[argv.index("--preview") + 1])

    def test_a_query_fills_the_search_box(self) -> None:
        argv = fzf_command("/usr/bin/fzf", query="ram_model")
        self.assertIn("--query=ram_model", argv)
        self.assertNotIn("--no-extended", argv)

    def test_a_trailing_dollar_in_the_name_is_a_literal_query(self) -> None:
        argv = fzf_command("/usr/bin/fzf", query="ram_model$")
        self.assertIn("--query=ram_model$", argv)
        self.assertIn("--no-extended", argv)

    def test_no_query_leaves_the_search_box_empty(self) -> None:
        argv = fzf_command("/usr/bin/fzf")
        self.assertFalse(any(arg.startswith("--query") for arg in argv))


class PickSourcesTests(unittest.TestCase):
    def _script(self, root: Path, body: str) -> Path:
        script = root / "fake-fzf"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
        return script

    def test_passes_nul_separated_candidates_and_parses_the_selection(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sub").mkdir()
            (root / "a.sv").write_text("")
            (root / "sub" / "b.v").write_text("")
            captured = root / "input"
            script = self._script(
                root,
                f"cat > {shlex.quote(str(captured))}\n"
                "printf 'sub/b.v\\0'\n",
            )

            self.assertEqual(
                pick_sources(root, fzf=script),
                [(root / "sub" / "b.v").resolve()],
            )
            self.assertEqual(
                captured.read_text().split("\0")[:-1],
                ["a.sv", os.path.join("sub", "b.v")],
            )

    def test_passes_the_query_to_fzf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ram_model.sv").write_text("")
            captured = root / "argv"
            script = self._script(
                root,
                f"printf '%s\\n' \"$@\" > {shlex.quote(str(captured))}\n"
                "printf 'ram_model.sv\\0'\n",
            )

            self.assertEqual(
                pick_sources(root, fzf=script, query="ram_model"),
                [(root / "ram_model.sv").resolve()],
            )
            self.assertIn("--query=ram_model", captured.read_text().split())

    def test_an_abort_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            script = self._script(root, "exit 130\n")
            self.assertIsNone(pick_sources(root, fzf=script))

    def test_no_match_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            script = self._script(root, "exit 1\n")
            self.assertIsNone(pick_sources(root, fzf=script))

    def test_an_fzf_error_raises_picker_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            script = self._script(root, "echo 'boom' >&2\nexit 2\n")
            with self.assertRaises(PickerError) as caught:
                pick_sources(root, fzf=script)
            self.assertIn("fzf failed: boom", str(caught.exception))

    def test_an_fzf_error_on_an_empty_root_still_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script = self._script(root, "echo 'boom' >&2\nexit 2\n")
            with self.assertRaises(PickerError) as caught:
                pick_sources(root, fzf=script)
            self.assertIn("fzf failed: boom", str(caught.exception))

    def test_a_missing_fzf_raises_picker_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            with self.assertRaises(PickerError):
                pick_sources(root, fzf=root / "missing-fzf")

    def test_a_missing_fzf_on_path_raises_picker_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            with mock.patch("tren.picker.fzf_path", return_value=None):
                with self.assertRaises(PickerError):
                    pick_sources(root)

    def test_a_non_utf8_filename_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = os.path.join(os.fsencode(td), b"bad\xff.sv")
            with open(raw, "wb"):
                pass
            script = self._script(root, "cat\n")

            self.assertEqual(
                pick_sources(root, fzf=script),
                [Path(os.fsdecode(raw)).resolve()],
            )

    def test_a_root_with_no_source_file_returns_an_empty_list(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("")
            script = self._script(root, "printf 'a.sv\\0'\n")
            self.assertEqual(pick_sources(root, fzf=script), [])


class StreamingTests(unittest.TestCase):
    def _script(self, root: Path, body: str) -> Path:
        script = root / "fake-fzf"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
        return script

    def test_fzf_starts_before_the_walk_ends(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            marker = root / "started"
            release = threading.Event()
            result: dict[str, list[Path] | None] = {}

            def slow_walk(
                root: str | Path, *, skip: tuple[Path, ...] = ()
            ):
                yield Path(root) / "a.sv"
                release.wait(5)
                yield Path(root) / "b.sv"

            script = self._script(
                root,
                f"touch {shlex.quote(str(marker))}\n"
                "cat > /dev/null\n"
                "exit 130\n",
            )

            def run() -> None:
                result["paths"] = pick_sources(root, fzf=script)

            thread = threading.Thread(target=run)
            with mock.patch("tren.picker.iter_source_candidates", slow_walk):
                thread.start()
                try:
                    deadline = time.monotonic() + 5
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(
                        marker.exists(), "fzf did not start before the walk ended"
                    )
                    self.assertTrue(thread.is_alive())
                finally:
                    release.set()
                    thread.join(5)
            self.assertIsNone(result["paths"])

    def test_an_abort_does_not_wait_for_a_slow_walk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            release = threading.Event()

            def slow_walk(
                root: str | Path, *, skip: tuple[Path, ...] = ()
            ):
                yield Path(root) / "a.sv"
                release.wait(30)

            script = self._script(root, "exit 130\n")
            started = time.monotonic()
            try:
                with mock.patch(
                    "tren.picker.iter_source_candidates", slow_walk
                ):
                    self.assertIsNone(pick_sources(root, fzf=script))
            finally:
                release.set()
            self.assertLess(time.monotonic() - started, 2.0)

    def test_a_walk_failure_stops_fzf_and_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            def broken_walk(
                root: str | Path, *, skip: tuple[Path, ...] = ()
            ):
                yield Path(root) / "a.sv"
                raise OSError("walk failed")

            script = root / "fake-fzf"
            script.write_text(
                f"#!{sys.executable}\n"
                "import sys, time\n"
                "sys.stdin.buffer.read()\n"
                "time.sleep(3)\n"
            )
            script.chmod(0o755)
            started = time.monotonic()
            with mock.patch(
                "tren.picker.iter_source_candidates", broken_walk
            ):
                with self.assertRaises(PickerError) as caught:
                    pick_sources(root, fzf=script)
            self.assertIn("walk failed", str(caught.exception))
            self.assertLess(time.monotonic() - started, 2.0)


class PickPathsTests(unittest.TestCase):
    def _script(self, root: Path, body: str) -> Path:
        script = root / "fake-fzf"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
        return script

    def test_collects_compound_suffixes_and_ignores_the_rest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "design.tren.toml").write_text("")
            (root / "manifest.json").write_text("")
            (root / "a.sv").write_text("")
            (root / "notes.txt").write_text("")
            self.assertEqual(
                path_candidates(root, suffixes=(".tren.toml", ".json")),
                [
                    (root / "design.tren.toml").resolve(),
                    (root / "manifest.json").resolve(),
                ],
            )

    def test_include_dirs_adds_directories_below_the_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project").mkdir()
            (root / "design.tren.toml").write_text("")
            self.assertEqual(
                path_candidates(
                    root,
                    suffixes=(".tren.toml",),
                    include_dirs=True,
                ),
                [
                    (root / "design.tren.toml").resolve(),
                    (root / "project").resolve(),
                ],
            )

    def test_the_command_is_single_select_and_nul_terminated(self) -> None:
        argv = path_fzf_command("/usr/bin/fzf")
        self.assertNotIn("--multi", argv)
        for flag in ("--read0", "--print0", "--header"):
            self.assertIn(flag, argv)
        self.assertIn("enter: select", argv)

    def test_one_path_is_selected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project.xpr").write_text("")
            (root / "a.sv").write_text("")
            captured = root / "input"
            script = self._script(
                root,
                f"cat > {shlex.quote(str(captured))}\n"
                "printf 'project.xpr\\0'\n",
            )
            self.assertEqual(
                pick_paths(root, suffixes=(".xpr",), fzf=script),
                [(root / "project.xpr").resolve()],
            )
            self.assertEqual(
                captured.read_text().split("\0")[:-1], ["project.xpr"]
            )

    def test_no_matching_path_returns_an_empty_list(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.sv").write_text("")
            script = self._script(root, "printf 'a.sv\\0'\n")
            self.assertEqual(
                pick_paths(root, suffixes=(".xpr",), fzf=script), []
            )

    def test_an_abort_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project.xpr").write_text("")
            script = self._script(root, "exit 130\n")
            self.assertIsNone(
                pick_paths(root, suffixes=(".xpr",), fzf=script)
            )

    def test_an_fzf_error_raises_picker_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project.xpr").write_text("")
            script = self._script(root, "echo 'boom' >&2\nexit 2\n")
            with self.assertRaises(PickerError) as caught:
                pick_paths(root, suffixes=(".xpr",), fzf=script)
            self.assertIn("fzf failed: boom", str(caught.exception))

    def test_a_missing_fzf_raises_picker_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "project.xpr").write_text("")
            with mock.patch("tren.picker.fzf_path", return_value=None):
                with self.assertRaises(PickerError):
                    pick_paths(root, suffixes=(".xpr",))

    def test_the_exclude_filter_drops_the_project_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".tren.toml").write_text("")
            (root / "design.tren.toml").write_text("")
            self.assertEqual(
                path_candidates(
                    root,
                    suffixes=(".tren.toml",),
                    exclude=is_project_config_name,
                ),
                [(root / "design.tren.toml").resolve()],
            )

    def test_exclude_keeps_the_config_file_out_of_fzf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".tren.toml").write_text("")
            (root / "design.tren.toml").write_text("")
            captured = root / "input"
            script = self._script(
                root,
                f"cat > {shlex.quote(str(captured))}\n"
                "printf 'design.tren.toml\\0'\n",
            )
            selected = pick_paths(
                root,
                suffixes=(".tren.toml",),
                exclude=is_project_config_name,
                fzf=script,
            )
            self.assertEqual(
                selected, [(root / "design.tren.toml").resolve()]
            )
            self.assertEqual(
                captured.read_text().split("\0")[:-1], ["design.tren.toml"]
            )


if __name__ == "__main__":
    unittest.main()
