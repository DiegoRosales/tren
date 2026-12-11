"""The welcome screen: open a project before a design is loaded.

``tren`` and ``tren open`` with no target start this screen when both stdin
and stdout are terminals. It shows two menus. The first menu holds the three
ways to start a session: a TREN design file or JSON manifest, one RTL file,
and a Vivado project. The second menu holds the recent projects, newest
first.

The app returns a :class:`LaunchRequest` for the caller to load, or ``None``
when the user quits. It stays separate from ``TrenApp``: the explorer owns a
design, and the welcome screen runs before one exists.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from .config import Config
from .designfile import DESIGN_SUFFIX
from .picker import PickerError, fzf_path, pick_paths
from .recent import RecentEntry, RecentStore

HINT = "tab: switch menu  enter: open  1-3: start  x: forget  q: quit"
PROMPT_HINT = "enter: accept  escape: cancel"
PICKER_HINT = "enter: accept  ctrl+f: pick file  escape: cancel"

ACTION_TITLE = "Open a design"
RECENT_TITLE = "Recent sessions"


def can_run_tui() -> bool:
    """True when both standard streams are terminals."""
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError):
        return False


def _absolute(path: str | Path, root: Path) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


@dataclass(frozen=True)
class LaunchRequest:
    """One way to open a design; the input of the normal load path."""

    target: Path | None = None
    files: tuple[str, ...] = ()
    top: str | None = None
    name: str | None = None
    defines: tuple[tuple[str, str], ...] = ()
    params: tuple[tuple[str, str], ...] = ()
    format: str = "auto"
    root: Path | None = None

    def __post_init__(self) -> None:
        root = Path.cwd() if self.root is None else Path(self.root)
        object.__setattr__(self, "root", root)
        object.__setattr__(
            self, "files", tuple(str(Path(path)) for path in self.files)
        )
        if self.target is not None:
            object.__setattr__(self, "target", Path(self.target))
        if self.target is not None and self.files:
            raise ValueError("give a target or source files, not both")
        if self.target is None and not self.files:
            raise ValueError("a target or at least one source file is required")
        if self.format not in ("auto", "f", "vivado"):
            raise ValueError("format must be auto, f or vivado")
        if self.files and self.format != "auto":
            raise ValueError("a source file list does not take a format")

    def load_kwargs(self) -> dict[str, object]:
        """Keywords for ``bringup.load_target``."""
        return {
            "target": self.target,
            "files": list(self.files) if self.files else None,
            "root": self.root,
            "name": self.name,
            "top": self.top,
            "defines": list(self.defines),
            "params": list(self.params),
            "fmt": self.format,
        }

    def to_entry(self, opened: float | None = None) -> RecentEntry:
        base = Path.cwd()
        root = Path(self.root)
        return RecentEntry(
            target=(
                None
                if self.target is None
                else _absolute(self.target, base)
            ),
            files=tuple(str(_absolute(path, base)) for path in self.files),
            top=self.top,
            name=self.name,
            defines=self.defines,
            params=self.params,
            format=self.format,
            root=root.expanduser().resolve(),
            opened=time.time() if opened is None else opened,
        )

    @classmethod
    def from_entry(cls, entry: RecentEntry) -> LaunchRequest:
        """Build the request that reopens a recent entry.

        A design file or a JSON manifest carries its own top module, name,
        defines and parameters, so the request must not send them back:
        ``load_target`` rejects those options for such a target. This also
        repairs an entry that an older build stored with them.
        """
        # bringup imports this module, so import it inside the method.
        from .bringup import is_manifest_target

        request = cls(
            target=entry.target,
            files=entry.files,
            top=entry.top,
            name=entry.name,
            defines=entry.defines,
            params=entry.params,
            format=entry.format,
            root=entry.root,
        )
        if request.target is not None and is_manifest_target(request.target):
            return replace(
                request, top=None, name=None, defines=(), params=()
            )
        return request


@dataclass(frozen=True)
class Action:
    """One new-session action. Add another tool by adding another row."""

    id: str
    label: str
    format: str


ACTIONS: tuple[Action, ...] = (
    Action(
        "design",
        "Open a TREN design file (.tren.toml) or JSON manifest",
        "auto",
    ),
    Action("rtl", "Open a single RTL file", "auto"),
    Action("vivado", "Open a Vivado project", "vivado"),
)


@dataclass(frozen=True)
class WelcomeRow:
    """A recent entry or one of the fixed actions."""

    kind: str
    label: str
    action: str | None = None
    entry: RecentEntry | None = None


def _recent_label(entry: RecentEntry) -> str:
    if entry.target is not None:
        text = str(entry.target)
    elif len(entry.files) == 1:
        text = entry.files[0]
    elif entry.files:
        text = f"{len(entry.files)} source files: {entry.files[0]}"
    else:
        text = "(empty entry)"
    if entry.name:
        text = f"{entry.name}: {text}"
    return text


class PromptScreen(ModalScreen[str | None]):
    """A small modal with one input. Escape cancels, enter accepts.

    A prompt with suffixes offers ``ctrl+f``: the app opens a path picker and
    fills the input with the chosen path. The modal stays open, so the user
    can edit the path and press enter.
    """

    DEFAULT_CSS = """
    PromptScreen {
        align: center middle;
    }
    PromptScreen #prompt-box {
        width: 80%;
        max-width: 100;
        height: auto;
        padding: 1 2;
        border: round $primary;
        background: $surface;
    }
    PromptScreen #prompt-title {
        text-style: bold;
    }
    PromptScreen #prompt-hint {
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("escape", "cancel", "cancel", show=False),
        Binding("ctrl+f", "pick", "pick file", priority=True),
    ]

    def __init__(
        self,
        title: str,
        placeholder: str = "",
        *,
        suffixes: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self.prompt_title = title
        self.placeholder = placeholder
        self.suffixes = tuple(suffixes)

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt-box"):
            yield Label(self.prompt_title, id="prompt-title")
            yield Input(
                placeholder=self.placeholder,
                select_on_focus=False,
                id="prompt-input",
            )
            hint = PICKER_HINT if self.suffixes else PROMPT_HINT
            yield Label(hint, id="prompt-hint")

    def on_mount(self) -> None:
        self.query_one("#prompt-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._accept(event.value)

    def action_pick(self) -> None:
        """Fill the input with the path that the welcome picker returns."""
        if not self.suffixes:
            return
        picker = getattr(self.app, "pick_path", None)
        if picker is None:
            return
        chosen = picker(self.suffixes)
        if chosen is None:
            return
        field = self.query_one("#prompt-input", Input)
        field.value = str(chosen)
        field.cursor_position = len(field.value)
        field.focus()

    def _accept(self, value: str) -> None:
        text = value.strip()
        if not text:
            self.app.bell()
            return
        self.dismiss(text)

    def action_cancel(self) -> None:
        self.dismiss(None)


class TopPrompt(PromptScreen):
    """Ask for the top module. An empty answer means ``top``."""

    def __init__(self) -> None:
        super().__init__("Top module", "top")

    def _accept(self, value: str) -> None:
        self.dismiss(value.strip() or "top")


PathPicker = Callable[..., list[Path] | None]


class WelcomeApp(App[LaunchRequest | None]):
    """Recent projects and the ways to start a session."""

    TITLE = "tren"
    BINDINGS = [
        Binding("j", "cursor_down", "down", priority=True),
        Binding("k", "cursor_up", "up", priority=True),
        Binding("tab", "toggle_panel", "switch menu", priority=True),
        Binding(
            "shift+tab", "toggle_panel", "switch menu", show=False, priority=True
        ),
        Binding("1", "start(1)", "open action 1", show=False),
        Binding("2", "start(2)", "open action 2", show=False),
        Binding("3", "start(3)", "open action 3", show=False),
        Binding("x", "forget", "forget", priority=True),
        Binding("q", "quit_welcome", "quit"),
        Binding("escape", "quit_welcome", "quit", show=False),
    ]

    DEFAULT_CSS = """
    WelcomeApp {
        background: $surface;
    }
    WelcomeApp #welcome {
        width: 100%;
        height: 100%;
        padding: 2 4;
    }
    WelcomeApp #welcome-title {
        text-style: bold;
    }
    WelcomeApp #welcome-subtitle {
        color: $text-muted;
        padding-bottom: 1;
    }
    WelcomeApp #actions {
        height: auto;
        max-height: 35%;
        border: round $primary;
    }
    WelcomeApp #recents {
        height: auto;
        max-height: 35%;
        margin-top: 1;
        border: round $primary;
    }
    WelcomeApp OptionList:focus {
        border: round $accent;
    }
    WelcomeApp #banner {
        color: $warning;
        padding-bottom: 1;
    }
    WelcomeApp #status {
        color: $warning;
        height: auto;
    }
    WelcomeApp #hint {
        color: $text-muted;
        padding-top: 1;
    }
    """

    def __init__(
        self,
        *,
        settings: Config | None = None,
        store: RecentStore | None = None,
        root: str | Path | None = None,
        cwd: str | Path | None = None,
        error: str | None = None,
        error_log: str | Path | None = None,
    ) -> None:
        super().__init__()
        self.settings = Config() if settings is None else settings
        self.theme = self.settings.theme
        self.store = RecentStore() if store is None else store
        self.root = Path.cwd() if root is None else Path(root)
        self.cwd = Path.cwd() if cwd is None else Path(cwd)
        self.error = error
        self.error_log = None if error_log is None else Path(error_log)
        self.action_rows: list[WelcomeRow] = []
        self.recent_rows: list[WelcomeRow] = []
        self.active_panel = "actions"
        self.status_text = ""
        self._recents = self.store.load()
        self._action_list: OptionList | None = None
        self._recent_list: OptionList | None = None
        self._status: Static | None = None
        # A Pilot drive injects a picker, so the test never runs real fzf.
        self.picker: PathPicker | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="welcome"):
            yield Static("TREN", id="welcome-title")
            yield Static(
                "Open a project, a source file, or a recent design.",
                id="welcome-subtitle",
                markup=False,
            )
            if self.error:
                yield Static(
                    self._banner_text(), id="banner", markup=False
                )
            yield OptionList(id="actions", markup=False)
            yield OptionList(id="recents", markup=False)
            yield Static("", id="status", markup=False)
            yield Static(HINT, id="hint", markup=False)

    def on_mount(self) -> None:
        self._action_list = self.query_one("#actions", OptionList)
        self._recent_list = self.query_one("#recents", OptionList)
        self._status = self.query_one("#status", Static)
        self._action_list.border_title = ACTION_TITLE
        self._recent_list.border_title = RECENT_TITLE
        self._set_rows()
        self._action_list.focus()

    def _banner_text(self) -> str:
        text = self.error or ""
        if self.error_log is not None:
            text = f"{text}\nerror log: {self.error_log}"
        return text

    def _set_rows(
        self, *, select_actions: int = 0, select_recents: int = 0
    ) -> None:
        self.action_rows = [
            WelcomeRow(
                "action",
                f"{index}) {action.label}",
                action=action.id,
            )
            for index, action in enumerate(ACTIONS, start=1)
        ]
        self.recent_rows = [
            WelcomeRow("recent", _recent_label(entry), entry=entry)
            for entry in self._recents
        ]
        self._fill(
            self._action_list, self.action_rows, select_actions, "action"
        )
        self._fill(
            self._recent_list, self.recent_rows, select_recents, "recent"
        )

    @staticmethod
    def _fill(
        widget: OptionList | None,
        rows: list[WelcomeRow],
        select: int,
        prefix: str,
    ) -> None:
        if widget is None:
            return
        widget.clear_options()
        widget.add_options(
            [
                Option(WelcomeApp._row_text(row), id=f"{prefix}-{index}")
                for index, row in enumerate(rows)
            ]
        )
        widget.highlighted = min(select, len(rows) - 1) if rows else None

    @staticmethod
    def _row_text(row: WelcomeRow) -> str:
        if row.kind == "recent" and row.entry is not None:
            if row.entry.missing():
                return f"(missing) {row.label}"
        return row.label

    def _set_status(self, message: str) -> None:
        self.status_text = message
        if self._status is not None:
            self._status.update(message, layout=False)

    def _active_list(self) -> OptionList | None:
        if self.active_panel == "actions":
            return self._action_list
        return self._recent_list

    def action_toggle_panel(self) -> None:
        """tab and shift+tab switch between the two menus.

        A prompt owns the screen at that point, so the menus stay as they are
        and the prompt keeps the focus.
        """
        if len(self.screen_stack) > 1:
            return
        self.active_panel = (
            "recents" if self.active_panel == "actions" else "actions"
        )
        target = self._active_list()
        if target is not None:
            target.focus()

    def action_start(self, number: int) -> None:
        """A digit starts the action with that number."""
        index = number - 1
        if index < 0 or index >= len(self.action_rows):
            return
        self.active_panel = "actions"
        if self._action_list is not None:
            self._action_list.highlighted = index
            self._action_list.focus()
        self._activate_action(index)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Make the menu that took the focus the active menu.

        A mouse click focuses a list without going through `tab`, so the
        active menu has to follow the focus.
        """
        if event.widget is self._action_list:
            self.active_panel = "actions"
        elif event.widget is self._recent_list:
            self.active_panel = "recents"

    def action_cursor_down(self) -> None:
        target = self._active_list()
        if target is not None and target.option_count:
            target.action_cursor_down()

    def action_cursor_up(self) -> None:
        target = self._active_list()
        if target is not None and target.option_count:
            target.action_cursor_up()

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        event.stop()
        if event.option_list is self._action_list:
            self.active_panel = "actions"
            self._activate_action(event.option_index)
        elif event.option_list is self._recent_list:
            self.active_panel = "recents"
            self._activate_recent(event.option_index)

    def _activate_action(self, index: int) -> None:
        if index < 0 or index >= len(self.action_rows):
            return
        action = self.action_rows[index].action
        if action is not None:
            self._start_action(action)

    def _activate_recent(self, index: int) -> None:
        if index < 0 or index >= len(self.recent_rows):
            return
        row = self.recent_rows[index]
        entry = row.entry
        if entry is None:
            return
        if entry.missing():
            self._set_status(f"{row.label} is missing")
            self.bell()
            return
        try:
            request = LaunchRequest.from_entry(entry)
        except ValueError as exc:
            self._set_status(f"cannot reopen {row.label}: {exc}")
            self.bell()
            return
        self.exit(request)

    def _start_action(self, action_id: str) -> None:
        action = next(
            (item for item in ACTIONS if item.id == action_id), None
        )
        if action is None:
            return
        suffixes = {
            "vivado": (".xpr",),
            "rtl": (".sv", ".v"),
            "design": (".tren.toml", ".json"),
        }.get(action_id, ())
        if action_id == "rtl":
            self.push_screen(
                PromptScreen(
                    "RTL file", "path/to/design.sv", suffixes=suffixes
                ),
                self._start_rtl,
            )
            return
        placeholder = {
            "vivado": "project.xpr or project dir",
            "design": "design.tren.toml or manifest.json",
        }.get(action_id, "path")
        self.push_screen(
            PromptScreen(
                action.label, placeholder, suffixes=suffixes
            ),
            lambda value: self._finish_action(action, value),
        )

    def _finish_action(self, action: Action, value: str | None) -> None:
        if value is None:
            return
        self.exit(
            LaunchRequest(
                target=_absolute(value, self.cwd),
                format=action.format,
                root=self.root,
            )
        )

    def _start_rtl(self, value: str | None) -> None:
        if value is None:
            return
        path = _absolute(value, self.cwd)
        self.push_screen(TopPrompt(), lambda top: self._finish_rtl(path, top))

    def _finish_rtl(self, path: Path, top: str | None) -> None:
        if top is None:
            return
        self.exit(
            LaunchRequest(
                target=path,
                top=top or "top",
                format="auto",
                root=self.root,
            )
        )

    def action_forget(self) -> None:
        if self.active_panel != "recents" or self._recent_list is None:
            return
        index = self._recent_list.highlighted
        if index is None or index >= len(self.recent_rows):
            return
        row = self.recent_rows[index]
        if row.entry is None:
            return
        try:
            self._recents = self.store.forget(row.entry)
        except OSError as exc:
            self._set_status(f"could not update the recent list: {exc}")
            return
        actions = (
            self._action_list.highlighted if self._action_list is not None else 0
        )
        self._set_rows(
            select_actions=0 if actions is None else actions,
            select_recents=index,
        )
        self._set_status(f"forgot {row.label}")

    def pick_path(self, suffixes: tuple[str, ...]) -> Path | None:
        """Return the path the picker selects, or None.

        fzf needs the terminal that textual is using, so the app suspends
        while it runs. A Pilot drive cannot suspend; its test injects a
        picker that returns the selection directly.
        """
        executable = None
        if self.picker is None:
            executable = fzf_path()
            if executable is None:
                self.notify(
                    "fzf is not installed; type the path",
                    severity="warning",
                    timeout=6,
                    markup=False,
                )
                return None

        def run() -> list[Path] | None:
            if self.picker is not None:
                return self.picker(self.cwd, suffixes=suffixes)
            return pick_paths(
                self.cwd,
                suffixes=suffixes,
                fzf=executable,
                exclude_basenames=(DESIGN_SUFFIX,),
                git_mode=self.settings.picker_git_mode,
            )

        try:
            found = self._suspend_for(run)
        except PickerError as exc:
            self.notify(
                str(exc),
                title="picker failed",
                severity="error",
                timeout=8,
                markup=False,
            )
            return None
        if found is None:
            return None
        if not found:
            self.notify(
                f"no matching file under {self.cwd}",
                severity="warning",
                timeout=6,
                markup=False,
            )
            return None
        return found[0]

    def _suspend_for(
        self, run: Callable[[], list[Path] | None]
    ) -> list[Path] | None:
        driver = getattr(self, "_driver", None)
        can_suspend = driver is not None and getattr(driver, "can_suspend", False)
        if not can_suspend:
            return run()
        with self.suspend():
            return run()

    def action_quit_welcome(self) -> None:
        self.exit(None)
