"""Unit tests for the fzf source picker.

The subprocess path is exercised with a small script that records its input
and prints one selection, so no terminal is needed. The real fzf UI is a
manual check.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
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

from tren.designfile import DESIGN_SUFFIX  # noqa: E402
from tren.picker import (  # noqa: E402
    PACKAGE_ROOT,
    CandidateSpec,
    PickerError,
    _write_toggle,
    fzf_command,
    git_work_tree,
    iter_git_candidates,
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
                    exclude_basenames=(DESIGN_SUFFIX,),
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
                exclude_basenames=(DESIGN_SUFFIX,),
                fzf=script,
            )
            self.assertEqual(
                selected, [(root / "design.tren.toml").resolve()]
            )
            self.assertEqual(
                captured.read_text().split("\0")[:-1], ["design.tren.toml"]
            )


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class GitModeTests(unittest.TestCase):
    def _init(self, root: Path) -> None:
        subprocess.run(
            ["git", "-C", str(root), "init", "-q"],
            check=True,
            capture_output=True,
        )

    def _add(self, root: Path, *names: str) -> None:
        subprocess.run(
            ["git", "-C", str(root), "add", "-f", "--", *names],
            check=True,
            capture_output=True,
        )

    def _write(self, root: Path, name: str) -> Path:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        return path

    def _script(self, root: Path, body: str) -> Path:
        script = root / "fake-fzf"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
        return script

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(ROOT / "src"), env.get("PYTHONPATH")))
        )
        return env

    def _clean_env(self) -> dict[str, str]:
        """The test process without PYTHONPATH, like a packaged tren."""
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        return env

    def test_a_plain_directory_is_not_a_work_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(git_work_tree(td))

    def test_a_git_repository_is_a_work_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            self.assertTrue(git_work_tree(root))

    def test_git_candidates_list_tracked_source_files_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            tracked = self._write(root, "tracked.sv")
            self._write(root, "untracked.sv")
            self._write(root, "notes.txt")
            self._add(root, "tracked.sv", "notes.txt")

            self.assertEqual(
                list(iter_git_candidates(root, suffixes=(".sv",))),
                [tracked.resolve()],
            )

    def test_git_candidates_keep_a_compound_suffix_whole(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            design = self._write(root, "design.tren.toml")
            self._write(root, "other.toml")
            self._add(root, "design.tren.toml", "other.toml")

            self.assertEqual(
                list(
                    iter_git_candidates(
                        root, suffixes=(".tren.toml",)
                    )
                ),
                [design.resolve()],
            )

    def test_git_candidates_skip_the_session_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            cache = root / "ir_cache"
            cache.mkdir()
            self._write(root, "ir_cache/top.stubs.sv")
            self._write(root, "top.sv")
            self._add(root, "ir_cache/top.stubs.sv", "top.sv")

            self.assertEqual(
                list(
                    iter_git_candidates(
                        root,
                        suffixes=(".sv",),
                        skip=(cache,),
                    )
                ),
                [(root / "top.sv").resolve()],
            )

    def test_the_picker_sends_the_tracked_files_in_git_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            self._write(root, "tracked.sv")
            self._write(root, "untracked.sv")
            self._add(root, "tracked.sv")
            captured = root / "input"
            script = self._script(
                root,
                f"cat > {shlex.quote(str(captured))}\n"
                "exit 130\n",
            )

            self.assertIsNone(
                pick_sources(root, fzf=script, git_mode=True)
            )
            self.assertEqual(
                captured.read_text().split("\0")[:-1], ["tracked.sv"]
            )

    def test_the_picker_offers_the_toggle_in_a_repository(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            self._write(root, "a.sv")
            self._add(root, "a.sv")
            captured = root / "argv"
            script = self._script(
                root,
                f"printf '%s\\n' \"$@\" > {shlex.quote(str(captured))}\n"
                "exit 130\n",
            )

            pick_sources(root, fzf=script)
            argv = captured.read_text()
            self.assertIn("--bind=ctrl-g:reload(", argv)
            self.assertNotIn("transform-header", argv)
            self.assertIn(
                "tab: add, enter: apply  |  ctrl+g: tracked / all files",
                argv,
            )

    def test_the_header_is_the_same_in_both_start_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            self._write(root, "a.sv")
            self._add(root, "a.sv")
            captured = root / "argv"
            script = self._script(
                root,
                f"printf '%s\\n' \"$@\" > {shlex.quote(str(captured))}\n"
                "exit 130\n",
            )

            pick_sources(root, fzf=script, git_mode=True)
            self.assertIn(
                "tab: add, enter: apply  |  ctrl+g: tracked / all files",
                captured.read_text(),
            )

    def test_the_picker_has_no_toggle_outside_a_repository(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write(root, "a.sv")
            captured = root / "argv"
            script = self._script(
                root,
                f"printf '%s\\n' \"$@\" > {shlex.quote(str(captured))}\n"
                "exit 130\n",
            )

            pick_sources(root, fzf=script, git_mode=True)
            argv = captured.read_text()
            self.assertNotIn("--bind=", argv)
            self.assertIn("tab: add, enter: apply\n", argv)

    def test_the_toggle_switches_between_tracked_and_all_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            self._write(root, "tracked.sv")
            self._write(root, "untracked.sv")
            self._add(root, "tracked.sv")
            control = root / "control"
            control.mkdir()
            spec = CandidateSpec(root.resolve(), (".sv",))
            bind = _write_toggle(control, spec, initial_git=False)
            self.assertEqual(
                bind,
                f"ctrl-g:reload({shlex.quote(str(control / 'toggle.sh'))})",
            )

            self.assertIn(
                str(PACKAGE_ROOT), (control / "toggle.sh").read_text()
            )
            self.assertFalse((control / "header.sh").exists())

            def run() -> subprocess.CompletedProcess[bytes]:
                return subprocess.run(
                    [str(control / "toggle.sh")],
                    capture_output=True,
                    env=self._clean_env(),
                    check=True,
                )

            self.assertEqual(run().stdout, b"tracked.sv\0")
            self.assertEqual(
                sorted(run().stdout.split(b"\0")[:-1]),
                [b"tracked.sv", b"untracked.sv"],
            )

    def test_the_lister_lists_both_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._init(root)
            self._write(root, "tracked.sv")
            self._write(root, "untracked.sv")
            self._add(root, "tracked.sv")

            def run(*arguments: str) -> list[bytes]:
                return subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "tren.picker",
                        "--root",
                        str(root),
                        *arguments,
                    ],
                    capture_output=True,
                    env=self._env(),
                    check=True,
                ).stdout.split(b"\0")[:-1]

            self.assertEqual(
                sorted(run("--suffix", ".sv")),
                [b"tracked.sv", b"untracked.sv"],
            )
            self.assertEqual(
                run("--git", "--suffix", ".sv"), [b"tracked.sv"]
            )


if __name__ == "__main__":
    unittest.main()
