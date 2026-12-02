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
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tren.picker import (  # noqa: E402
    PickerError,
    fzf_command,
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


if __name__ == "__main__":
    unittest.main()
