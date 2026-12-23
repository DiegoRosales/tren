"""Declarative key map for the TUI.

One list drives both the on-screen navigation cheatsheet (`?`) and the README
"Keys" table, so the two cannot drift. The key strings and effects are plain
text; each consumer formats them (markdown backticks for the README table,
column padding for the TUI overlay).

`COMMANDS` is the second list: the app actions the command palette (`ctrl+p`)
offers. It names one action per row and the key that also reaches that action,
so the palette hint and the binding cannot drift. Motions and pane selects
stay out of it: `COMMAND_EXCLUDED_ACTIONS` names those bindings, and
`tests/test_tui.py` asserts that every other `TrenApp` binding is a command.
A new action must therefore land in `COMMANDS` or in that exclusion set.

Regenerate the README block after a binding change:
    nix develop . -c python tools/guide.py     (or: make guide)

`tests/test_keys.py` asserts the committed README block still matches this
list, so a forgotten regen fails `make test`.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KeyDoc:
    keys: str  # one or more keys, space separated ("j k", "e E", "1 2 3")
    effect: str


@dataclass(frozen=True)
class CommandDoc:
    name: str  # the palette row
    key: str  # the key that reaches the same action (the Binding key form)
    action: str  # the TrenApp action name without the "action_" prefix


COMMANDS: tuple[CommandDoc, ...] = (
    CommandDoc("Zoom the active pane", "z", "toggle_zoom"),
    CommandDoc("Toggle the line numbers", "n", "toggle_line_numbers"),
    CommandDoc("Go up one level", "ctrl+u", "go_up_level"),
    CommandDoc("Search the design", "/", "open_search"),
    CommandDoc("Add source files", "a", "add_sources"),
    CommandDoc("Pick source files with fzf", "A", "add_sources_fzf"),
    CommandDoc("Resolve the unresolved scope", "f", "resolve"),
    CommandDoc("Resolve the unresolved scope with fzf", "F", "resolve_fzf"),
    CommandDoc("Switch the top module", "t", "switch_top"),
    CommandDoc("Save the design file", "w", "save_design"),
    CommandDoc("Save the design file as", "W", "save_design_as"),
    CommandDoc("Edit the design file", "ctrl+e", "edit_design_file"),
    CommandDoc("Yank the selection", "y", "yank"),
    CommandDoc("Cycle the yank format", "Y", "cycle_format"),
    CommandDoc("Trace the drivers", "d", "trace_drivers"),
    CommandDoc("Trace the loads", "L", "trace_loads"),
    CommandDoc("Cut or restore the scope", "X", "toggle_cut"),
    CommandDoc("Dump the trace path", ";", "dump_trace"),
    CommandDoc("Open the editor at the declaration", "e", "open_editor"),
    CommandDoc(
        "Open the editor at the module definition",
        "E",
        "open_module_definition",
    ),
    CommandDoc("Show the cheatsheet", "?", "show_cheatsheet"),
    CommandDoc("Quit tren", "q", "quit"),
)

# Bindings the palette does not offer: navigation, the trace split's own
# keys, and the palette key itself.
COMMAND_EXCLUDED_ACTIONS: frozenset[str] = frozenset(
    {
        "select_pane_tree",
        "select_pane_source",
        "select_pane_ports",
        "next_item",
        "prev_item",
        "expand",
        "collapse",
        "prev_page",
        "next_page",
        "focus_source",
        "close_trace",
        "trace_back",
        "command_palette",
    }
)


SCREEN_KEYS: tuple[KeyDoc, ...] = (
    KeyDoc("1 2 3", "select the tree / source / Signals pane"),
    KeyDoc("z", "zoom the active pane to the full width, or restore the three columns"),
    KeyDoc("n", "toggle line numbers in the RTL view"),
    KeyDoc("j k", "move down/up: in the tree, through the visible nodes; in source, scroll; in Signals, move through the visible rows"),
    KeyDoc("pageup pagedown", "move a screen up/down in the active pane: in the tree, jump to the next/previous page of nodes; in source, scroll a screen; in Signals, move a page through the rows and clamp at the ends"),
    KeyDoc("l", "tree: expand the highlighted scope (reveal its children); Signals: expand the selected section header"),
    KeyDoc("h", "tree: collapse the highlighted scope (hide its children); Signals: collapse the section of the selected row"),
    KeyDoc("arrows", "aliases: down/up = j/k, right/left = l/h"),
    KeyDoc("enter", "show the selection in the centre RTL pane with context - tree, the highlighted module; Signals, toggle a section header or focus a port or signal declaration"),
    KeyDoc("ctrl+u", "tree: step up one level, current scope first - a port/net leaf jumps to its own module, a module row to its parent"),
    KeyDoc("/", "open the global search: fuzzy find over modules, instances, ports, nets and files (type to filter, enter to commit, n/N next/prev match, tab switches results/matched-lines pane, ctrl+enter to jump)"),
    KeyDoc("a", "add source files as one batch: type a path and press enter to add it, press ctrl+f to pick files with fzf, then ctrl+enter (or enter on an empty line) to re-elaborate once"),
    KeyDoc("A", "pick source files with fzf and add them as one batch (tab adds a file, enter applies; without fzf, opens the a input)"),
    KeyDoc("f", "type the path of the files that declare the selected unresolved scope: enter adds each path, then ctrl+enter re-elaborates once; if the scope stays unresolved, keep or discard the files"),
    KeyDoc("F", "pick the files that declare the selected unresolved scope with fzf and re-elaborate (tab adds a file, enter applies; the search starts with the module name; without fzf, opens the f input)"),
    KeyDoc("t", "switch the top module: pick from every declared module, roots first, and re-elaborate the whole design"),
    KeyDoc("w", "write the live design to the opened design file (.tren.toml) without a prompt, or ask for a path when none is opened, and clear the project-modified mark"),
    KeyDoc("W", "save the live design as a TREN design file (.tren.toml) at a chosen path, prefilled with the opened file; an existing file asks for a second enter"),
    KeyDoc("ctrl+e", "open $EDITOR on the design file, or create a temporary one for this session when none exists; offer to reload the design when the file changed"),
    KeyDoc("y", "yank the selection through the current path format and clipboard provider"),
    KeyDoc("Y", "cycle the yank format (sv -> vivado -> yosys -> vcd) and the status path preview"),
    KeyDoc("d L", "trace drivers / loads of the selected signal (opens the trace split; in the trace pane, switch direction)"),
    KeyDoc("X", "cut/restore the highlighted scope (treat it as a black box)"),
    KeyDoc(";", "dump the current trace path as text"),
    KeyDoc("e", "open $EDITOR at the selection's declaration - a scope's instantiation in its parent, a port/net's own declaration"),
    KeyDoc("E", "open $EDITOR at the module definition (the module's declaration line); on a top module both e and E land there"),
    KeyDoc("ctrl+p", "open the command palette: type to fuzzy find a command, the row shows its key, enter runs it"),
    KeyDoc("?", "open this navigation cheatsheet"),
    KeyDoc("q", "quit"),
)

TRACE_KEYS: tuple[KeyDoc, ...] = (
    KeyDoc("enter or l", "expands the row: into the far net, or a cell into its pins"),
    KeyDoc("backspace or h", "collapses one trace level (at the root, closes the split)"),
    KeyDoc("j k", "move down/up through the trace tree"),
    KeyDoc("d L", "switch the trace between drivers and loads"),
    KeyDoc("escape", "closes the split"),
)

# README markers around the regenerated block (tools/guide.py rewrites only
# what sits between them).
KEYS_BEGIN = "<!-- keys:begin -->"
KEYS_END = "<!-- keys:end -->"


def _backtick_keys(keys: str) -> str:
    """'enter or right' -> '`enter` or `right`' - one backtick per key."""
    tokens = (token if token == "or" else f"`{token}`" for token in keys.split())
    return " ".join(tokens)


def render_keys_table() -> str:
    """The README table body for the main screen keys."""
    lines = ["| Key | Effect |", "|---|---|"]
    lines.extend(
        f"| {_backtick_keys(doc.keys)} | {doc.effect} |" for doc in SCREEN_KEYS
    )
    return "\n".join(lines)


def render_trace_paragraph() -> str:
    """The README prose the trace-split keys: one sentence of bindings, the
    arrow aliases, and the pane chrome (a bordered pane below the source)."""
    phrases = ", ".join(f"{_backtick_keys(doc.keys)} {doc.effect}" for doc in TRACE_KEYS)
    return (
        f"In the **trace split**: {phrases}."
        " The arrows alias j/k and l/h."
        " The split is a bordered pane below the source view."
        " The pane title names the net whose rows hold the cursor, with the"
        " visible row range."
    )


def render_readme_block() -> str:
    """The whole README "Keys" generated block, markers included."""
    return "\n".join(
        [
            KEYS_BEGIN,
            "",
            render_keys_table(),
            "",
            render_trace_paragraph(),
            "",
            KEYS_END,
        ]
    )