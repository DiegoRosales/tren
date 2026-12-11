"""Pilot tests for the welcome screen.

The app returns a launch request and never loads a design itself, so these
tests use a temporary recent store and no backend.

Run:  nix develop . -c bash -c "PYTHONPATH=src python -m unittest discover -s tests"
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from textual.widgets import Input, OptionList, Static  # noqa: E402

from tren.config import Config  # noqa: E402
from tren.picker import PickerError  # noqa: E402
from tren.recent import RecentEntry, RecentStore  # noqa: E402
from tren.welcome import (  # noqa: E402
    ACTION_TITLE,
    ACTIONS,
    HINT,
    RECENT_TITLE,
    LaunchRequest,
    PromptScreen,
    TopPrompt,
    WelcomeApp,
)


class RequestTests(unittest.TestCase):
    def test_load_kwargs_map_the_field_names(self) -> None:
        request = LaunchRequest(
            target=Path("design.tren.toml"),
            top="alu_top",
            defines=(("A", "1"),),
            params=(("W", "8"),),
            format="auto",
            root=Path("/project"),
        )
        kwargs = request.load_kwargs()
        self.assertEqual(kwargs["target"], Path("design.tren.toml"))
        self.assertIsNone(kwargs["files"])
        self.assertEqual(kwargs["fmt"], "auto")
        self.assertEqual(kwargs["defines"], [("A", "1")])
        self.assertEqual(kwargs["params"], [("W", "8")])
        self.assertEqual(kwargs["root"], Path("/project"))

    def test_a_file_list_keeps_the_given_paths(self) -> None:
        request = LaunchRequest(
            files=("a.sv", "sub/b.sv"),
            top="top",
            format="auto",
            root=Path("/project"),
        )
        self.assertEqual(
            request.load_kwargs()["files"],
            ["a.sv", "sub/b.sv"],
        )

    def test_a_file_list_rejects_an_importer_format(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not take a format"):
            LaunchRequest(
                files=("a.sv",),
                top="top",
                format="f",
                root=Path("/project"),
            )

    def test_an_unknown_format_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "auto, f or vivado"):
            LaunchRequest(
                target=Path("a.sv"),
                format="bogus",
                root=Path("/project"),
            )

    def test_the_stored_entry_resolves_the_paths(self) -> None:
        request = LaunchRequest(
            files=("a.sv",),
            top="top",
            format="auto",
            root=Path("/project"),
        )
        self.assertEqual(
            request.to_entry(opened=1.0).files,
            (str((Path.cwd() / "a.sv").resolve()),),
        )

    def test_a_request_round_trips_through_a_recent_entry(self) -> None:
        request = LaunchRequest(
            target=Path("/project/project.xpr"),
            top="alu_top",
            name="alu",
            format="vivado",
            root=Path("/project"),
        )
        entry = request.to_entry(opened=7.0)
        self.assertEqual(entry.opened, 7.0)
        self.assertEqual(LaunchRequest.from_entry(entry), request)

    def test_a_design_file_entry_drops_the_options_it_cannot_take(self) -> None:
        entry = RecentEntry(
            target=Path("/project/design.tren.toml"),
            top="alu",
            name="alu",
            defines=(("A", "1"),),
            params=(("W", "8"),),
            root=Path("/project"),
        )
        request = LaunchRequest.from_entry(entry)
        self.assertEqual(request.target, entry.target)
        self.assertIsNone(request.top)
        self.assertIsNone(request.name)
        self.assertEqual(request.defines, ())
        self.assertEqual(request.params, ())

    def test_a_source_file_entry_keeps_the_options(self) -> None:
        entry = RecentEntry(
            target=Path("/project/a.sv"),
            top="alu",
            name="alu",
            defines=(("A", "1"),),
            params=(("W", "8"),),
            root=Path("/project"),
        )
        request = LaunchRequest.from_entry(entry)
        self.assertEqual(request.top, "alu")
        self.assertEqual(request.name, "alu")
        self.assertEqual(request.defines, (("A", "1"),))
        self.assertEqual(request.params, (("W", "8"),))


class ActionOrderTests(unittest.TestCase):
    """The numbered menu order; the docs list the actions in this order."""

    def test_the_actions_are_design_rtl_then_vivado(self) -> None:
        self.assertEqual(
            [action.id for action in ACTIONS], ["design", "rtl", "vivado"]
        )


class WelcomeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="tren-welcome-")
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.store = RecentStore(self.root / "recent.json")

    def _source(self, name: str = "a.sv") -> Path:
        path = self.root / name
        path.write_text("module top; endmodule\n")
        return path

    def _entry(self, name: str, opened: float = 1.0) -> RecentEntry:
        path = self._source(name)
        return RecentEntry(
            target=path, top="top", root=self.root, opened=opened
        )

    def _app(self, **kwargs) -> WelcomeApp:
        return WelcomeApp(
            settings=Config(), store=self.store, root=self.root, **kwargs
        )

    def _input(self, app: WelcomeApp) -> Input:
        return app.screen.query_one("#prompt-input", Input)

    async def test_the_two_panels_show_the_actions_and_the_recents(self) -> None:
        old = self._entry("old.sv", opened=1)
        new = self._entry("new.sv", opened=2)
        self.store.save([new, old])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(
                [row.kind for row in app.action_rows], ["action"] * 3
            )
            self.assertEqual(
                [row.action for row in app.action_rows],
                [action.id for action in ACTIONS],
            )
            self.assertEqual(
                [row.label for row in app.action_rows],
                [
                    f"{index}) {action.label}"
                    for index, action in enumerate(ACTIONS, start=1)
                ],
            )
            self.assertEqual(
                [row.kind for row in app.recent_rows], ["recent", "recent"]
            )
            self.assertIn("new.sv", app.recent_rows[0].label)
            self.assertIn("old.sv", app.recent_rows[1].label)
            self.assertEqual(
                app.query_one("#actions", OptionList).option_count, 3
            )
            self.assertEqual(
                app.query_one("#recents", OptionList).option_count, 2
            )
            self.assertEqual(
                str(app.query_one("#actions").border_title), ACTION_TITLE
            )
            self.assertEqual(
                str(app.query_one("#recents").border_title), RECENT_TITLE
            )
            self.assertEqual(str(app.query_one("#hint", Static).content), HINT)

    async def test_tab_switches_the_panel_and_the_focus(self) -> None:
        self.store.save([self._entry("a.sv")])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(app.active_panel, "actions")
            self.assertIs(app.focused, app._action_list)
            await pilot.press("tab")
            await pilot.pause()
            self.assertEqual(app.active_panel, "recents")
            self.assertIs(app.focused, app._recent_list)
            await pilot.press("shift+tab")
            await pilot.pause()
            self.assertEqual(app.active_panel, "actions")
            self.assertIs(app.focused, app._action_list)

    async def test_j_k_and_the_arrows_move_the_active_panel_only(self) -> None:
        self.store.save([self._entry("a.sv"), self._entry("b.sv")])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            actions = app.query_one("#actions", OptionList)
            recents = app.query_one("#recents", OptionList)
            self.assertEqual(actions.highlighted, 0)
            await pilot.press("j")
            self.assertEqual(actions.highlighted, 1)
            await pilot.press("down")
            self.assertEqual(actions.highlighted, 2)
            await pilot.press("k")
            self.assertEqual(actions.highlighted, 1)
            await pilot.press("up")
            self.assertEqual(actions.highlighted, 0)
            self.assertEqual(recents.highlighted, 0)

            await pilot.press("tab")
            await pilot.press("j")
            self.assertEqual(recents.highlighted, 1)
            self.assertEqual(actions.highlighted, 0)
            await pilot.press("tab")
            self.assertEqual(actions.highlighted, 0)
            self.assertEqual(recents.highlighted, 1)

    async def test_enter_acts_on_the_active_panel_only(self) -> None:
        entry = self._entry("a.sv")
        self.store.save([entry])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            await pilot.press("escape")
            await pilot.pause()
            self.assertIsNone(app.return_value)

            await pilot.press("tab")
            await pilot.press("enter")
            await pilot.pause()
        self.assertIsNotNone(app.return_value)
        self.assertEqual(app.return_value.target, entry.target)
        self.assertEqual(app.return_value.top, "top")

    async def test_a_vivado_action_returns_the_vivado_format(self) -> None:
        project = self.root / "project.xpr"
        project.write_text("<Project/>\n")
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("j")
            await pilot.press("j")
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            self._input(app).value = str(project)
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(app.return_value.target, project.resolve())
        self.assertEqual(app.return_value.format, "vivado")

    async def test_the_rtl_action_asks_for_a_file_then_the_top(self) -> None:
        source = self._source("counter.sv")
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("j")
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            self._input(app).value = str(source)
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, TopPrompt)
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(app.return_value.target, source.resolve())
        self.assertEqual(app.return_value.files, ())
        self.assertEqual(app.return_value.top, "top")
        self.assertEqual(app.return_value.format, "auto")

    async def test_the_top_prompt_accepts_another_name(self) -> None:
        source = self._source("counter.sv")
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("j")
            await pilot.press("enter")
            await pilot.pause()
            self._input(app).value = str(source)
            await pilot.press("enter")
            await pilot.pause()
            self._input(app).value = "counter"
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(app.return_value.top, "counter")

    async def test_a_relative_prompt_path_resolves_from_the_invocation_cwd(
        self,
    ) -> None:
        source = self._source("counter.sv")
        project = self.root / "project"
        project.mkdir()
        app = WelcomeApp(
            settings=Config(),
            store=self.store,
            root=project,
            cwd=self.root,
        )
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("j")
            await pilot.press("enter")
            await pilot.pause()
            self._input(app).value = "counter.sv"
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(app.return_value.target, source.resolve())
        self.assertEqual(app.return_value.files, ())
        self.assertEqual(app.return_value.root, project)

    async def test_the_design_action_returns_the_target(self) -> None:
        design = self.root / "design.tren.toml"
        design.write_text("")
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self._input(app).value = str(design)
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(app.return_value.target, design.resolve())
        self.assertEqual(app.return_value.format, "auto")

    async def test_x_forgets_a_recent_entry_and_keeps_the_file(self) -> None:
        first = self._entry("a.sv")
        second = self._entry("b.sv")
        self.store.save([first, second])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("tab")
            await pilot.press("x")
            await pilot.pause()
            self.assertEqual(len(app.recent_rows), 1)
            self.assertIn("forgot", app.status_text)
        self.assertEqual(self.store.load(), [second])
        self.assertTrue((self.root / "a.sv").is_file())

    async def test_x_on_the_action_panel_changes_nothing(self) -> None:
        entry = self._entry("a.sv")
        self.store.save([entry])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(app.active_panel, "actions")
            await pilot.press("x")
            await pilot.pause()
            self.assertEqual(app.status_text, "")
            self.assertEqual(len(app.recent_rows), 1)
        self.assertEqual(self.store.load(), [entry])

    async def test_a_click_on_a_recent_row_opens_it(self) -> None:
        entry = self._entry("a.sv")
        self.store.save([entry])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.click("#recents", offset=(2, 1))
            await pilot.pause()
        self.assertIsNotNone(app.return_value)
        self.assertEqual(app.return_value.target, entry.target)
        self.assertEqual(app.active_panel, "recents")

    async def test_a_digit_starts_that_action(self) -> None:
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("3")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            self.assertEqual(app._action_list.highlighted, 2)
            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("1")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            self.assertEqual(app._action_list.highlighted, 0)
            await pilot.press("escape")
            await pilot.pause()
        self.assertIsNone(app.return_value)

    async def test_tab_in_a_prompt_keeps_the_active_menu(self) -> None:
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            await pilot.press("tab")
            await pilot.pause()
            self.assertEqual(app.active_panel, "actions")
            self.assertIsInstance(app.screen, PromptScreen)
            self.assertIsInstance(app.focused, Input)
            await pilot.press("escape")
            await pilot.pause()
            self.assertIs(app.focused, app._action_list)

    async def test_a_missing_recent_is_marked_and_enter_does_not_open(self) -> None:
        missing = RecentEntry(
            target=self.root / "gone.sv", top="top", root=self.root, opened=1
        )
        self.store.save([missing])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("tab")
            self.assertIn("(missing)", app._row_text(app.recent_rows[0]))
            self.assertIn(
                "(missing)",
                str(
                    app.query_one("#recents")
                    .get_option_at_index(0)
                    .prompt
                ),
            )
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsNone(app.return_value)
            self.assertIn("missing", app.status_text)
            label = app.recent_rows[0].label
            await pilot.press("x")
            await pilot.pause()
            self.assertEqual(app.status_text, f"forgot {label}")

    async def test_a_missing_entry_can_be_forgotten(self) -> None:
        missing = RecentEntry(
            target=self.root / "gone.sv", top="top", root=self.root, opened=1
        )
        self.store.save([missing])
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("tab")
            await pilot.press("x")
            await pilot.pause()
            self.assertEqual(app.recent_rows, [])
        self.assertEqual(self.store.load(), [])

    async def test_an_empty_recents_panel_still_appears(self) -> None:
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            recents = app.query_one("#recents", OptionList)
            self.assertEqual(recents.option_count, 0)
            self.assertEqual(str(recents.border_title), RECENT_TITLE)
            self.assertEqual(app.recent_rows, [])
            await pilot.press("tab")
            self.assertEqual(app.active_panel, "recents")
            await pilot.press("j")
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsNone(app.return_value)

    async def test_the_error_banner_names_the_log(self) -> None:
        log_path = self.root / "tren_error.log"
        app = self._app(error="elaborate: yosys failed", error_log=log_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            banner = str(app.query_one("#banner", Static).content)
            self.assertIn("yosys failed", banner)
            self.assertIn(str(log_path), banner)

    async def test_q_quits_without_a_request(self) -> None:
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("q")
            await pilot.pause()
        self.assertIsNone(app.return_value)

    async def test_escape_quits_without_a_request(self) -> None:
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
        self.assertIsNone(app.return_value)

    async def test_escape_cancels_a_prompt(self) -> None:
        app = self._app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, PromptScreen)
            await pilot.press("escape")
            await pilot.pause()
            self.assertNotIsInstance(app.screen, PromptScreen)
            self.assertIsNone(app.return_value)


class PickerPromptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="tren-welcome-pick-")
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.store = RecentStore(self.root / "recent.json")
        self.calls: list[tuple[Path, tuple[str, ...]]] = []
        self.notes: list[tuple[str, dict]] = []

    def _app(self, **kwargs) -> WelcomeApp:
        app = WelcomeApp(
            settings=Config(),
            store=self.store,
            root=self.root,
            cwd=self.root,
            **kwargs,
        )
        app.notify = lambda message, **options: self.notes.append(
            (message, options)
        )
        return app

    def _picker(self, *paths: Path):
        def pick(root: Path, *, suffixes: tuple[str, ...]):
            self.calls.append((root, tuple(suffixes)))
            return list(paths)

        return pick

    def _abort_picker(self):
        def pick(root: Path, *, suffixes: tuple[str, ...]):
            self.calls.append((root, tuple(suffixes)))
            return None

        return pick

    async def _open_vivado(self, pilot) -> PromptScreen:
        await pilot.press("j")
        await pilot.press("j")
        await pilot.press("enter")
        await pilot.pause()
        screen = pilot.app.screen
        assert isinstance(screen, PromptScreen)
        return screen

    async def _open_rtl(self, pilot) -> PromptScreen:
        await pilot.press("j")
        await pilot.press("enter")
        await pilot.pause()
        screen = pilot.app.screen
        assert isinstance(screen, PromptScreen)
        return screen

    async def _open_design(self, pilot) -> PromptScreen:
        await pilot.press("enter")
        await pilot.pause()
        screen = pilot.app.screen
        assert isinstance(screen, PromptScreen)
        return screen

    async def test_ctrl_f_fills_the_vivado_prompt(self) -> None:
        project = self.root / "project.xpr"
        project.write_text("<Project/>\n")
        app = self._app()
        app.picker = self._picker(project)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_vivado(pilot)
            await pilot.press("ctrl+f")
            await pilot.pause()
            inputwidget = pilot.app.screen.query_one(
                "#prompt-input", Input
            )
            self.assertEqual(inputwidget.value, str(project))
            self.assertIsInstance(pilot.app.screen, PromptScreen)
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(self.calls, [(self.root, (".xpr",))])
        self.assertEqual(app.return_value.target, project.resolve())

    async def test_ctrl_f_fills_the_rtl_prompt(self) -> None:
        source = self.root / "counter.sv"
        source.write_text("module top; endmodule\n")
        app = self._app()
        app.picker = self._picker(source)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_rtl(pilot)
            await pilot.press("ctrl+f")
            await pilot.pause()
            inputwidget = pilot.app.screen.query_one(
                "#prompt-input", Input
            )
            self.assertEqual(inputwidget.value, str(source))
            self.assertEqual(self.calls, [(self.root, (".sv", ".v"))])
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(pilot.app.screen, TopPrompt)
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(app.return_value.target, source.resolve())

    async def test_ctrl_f_fills_the_design_prompt(self) -> None:
        design = self.root / "design.tren.toml"
        design.write_text("")
        app = self._app()
        app.picker = self._picker(design)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_design(pilot)
            await pilot.press("ctrl+f")
            await pilot.pause()
            inputwidget = pilot.app.screen.query_one(
                "#prompt-input", Input
            )
            self.assertEqual(inputwidget.value, str(design))
            await pilot.press("enter")
            await pilot.pause()
        self.assertEqual(
            self.calls, [(self.root, (".tren.toml", ".json"))]
        )
        self.assertEqual(app.return_value.target, design.resolve())

    async def test_ctrl_f_does_nothing_on_the_top_prompt(self) -> None:
        source = self.root / "counter.sv"
        source.write_text("module top; endmodule\n")
        app = self._app()
        app.picker = self._picker(source)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_rtl(pilot)
            pilot.app.screen.query_one("#prompt-input", Input).value = str(
                source
            )
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(pilot.app.screen, TopPrompt)
            inputwidget = pilot.app.screen.query_one(
                "#prompt-input", Input
            )
            await pilot.press("ctrl+f")
            await pilot.pause()
            self.assertEqual(inputwidget.value, "")
            self.assertEqual(self.calls, [])
            await pilot.press("escape")
            await pilot.pause()

    async def test_ctrl_f_abort_leaves_the_input_alone(self) -> None:
        app = self._app()
        app.picker = self._abort_picker()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_vivado(pilot)
            inputwidget = pilot.app.screen.query_one(
                "#prompt-input", Input
            )
            inputwidget.value = "typed.xpr"
            await pilot.press("ctrl+f")
            await pilot.pause()
            self.assertEqual(inputwidget.value, "typed.xpr")
            self.assertEqual(self.notes, [])
            await pilot.press("escape")
            await pilot.pause()

    async def test_ctrl_f_empty_result_notifies(self) -> None:
        app = self._app()
        app.picker = self._picker()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_vivado(pilot)
            inputwidget = pilot.app.screen.query_one(
                "#prompt-input", Input
            )
            inputwidget.value = "typed.xpr"
            await pilot.press("ctrl+f")
            await pilot.pause()
            self.assertEqual(inputwidget.value, "typed.xpr")
            self.assertTrue(
                any(
                    f"no matching file under {self.root}" in message
                    for message, _ in self.notes
                ),
                self.notes,
            )
            await pilot.press("escape")
            await pilot.pause()

    async def test_ctrl_f_picker_error_notifies(self) -> None:
        def broken(root: Path, *, suffixes: tuple[str, ...]):
            raise PickerError("fzf failed: boom")

        app = self._app()
        app.picker = broken
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await self._open_vivado(pilot)
            await pilot.press("ctrl+f")
            await pilot.pause()
            self.assertTrue(
                any("fzf failed: boom" in message for message, _ in self.notes),
                self.notes,
            )
            self.assertIsInstance(pilot.app.screen, PromptScreen)
            await pilot.press("escape")
            await pilot.pause()

    def test_the_picker_uses_the_git_mode_setting(self) -> None:
        app = WelcomeApp(
            settings=Config(picker_git_mode=True),
            store=self.store,
            root=self.root,
            cwd=self.root,
        )
        chosen = self.root / "project.xpr"
        with mock.patch(
            "tren.welcome.fzf_path", return_value=Path("/bin/fzf")
        ), mock.patch(
            "tren.welcome.pick_paths", return_value=[chosen]
        ) as pick:
            self.assertEqual(app.pick_path((".xpr",)), chosen)
        self.assertTrue(pick.call_args.kwargs["git_mode"])

    async def test_ctrl_f_without_fzf_notifies(self) -> None:
        app = self._app()
        with mock.patch("tren.welcome.fzf_path", return_value=None):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await self._open_vivado(pilot)
                inputwidget = pilot.app.screen.query_one(
                    "#prompt-input", Input
                )
                await pilot.press("ctrl+f")
                await pilot.pause()
                self.assertEqual(inputwidget.value, "")
                self.assertTrue(
                    any(
                        "fzf is not installed" in message
                        for message, _ in self.notes
                    ),
                    self.notes,
                )
                await pilot.press("escape")
                await pilot.pause()


if __name__ == "__main__":
    unittest.main()
