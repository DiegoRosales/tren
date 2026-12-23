# Quick start

TREN opens a design as three panes: the scope tree, the focused RTL source,
and the Signals pane. This page opens the small designs under `docs/examples/`.
Run every command from the repository root.

## Requirements

TREN needs Python 3.11 or newer, `yosys` 0.70, and MikePopoloski's `slang`
12.0 on `PATH`. Other programs also carry the name `slang`;
`tren --version-debug` warns when `PATH` resolves the wrong one. The
[README](../README.md) lists the install methods. Check that TREN runs:

```sh
tren --version
```

## Start with no project

Run `tren` with no command in a terminal. TREN opens the welcome screen. So
does `tren open` with no target. Without a terminal, `tren` prints the usage
text and `tren open` exits with status 2.

The welcome screen has a start menu and a recent menu. Use `tab` and
`shift+tab` to switch menus, `j` and `k` to move, and `enter` to open a row.
The start menu opens a design file, a single RTL file, or a Vivado project. In
a path prompt, `ctrl+f` opens an fzf picker. Press `x` in the recent menu to
forget an entry. The recent list is stored in
`$XDG_STATE_HOME/tren/recent.json`, or `~/.local/state/tren/recent.json`.

## Open one source file

```sh
tren open docs/examples/one-file/counter.sv --top counter
```

TREN imports the source, elaborates it, prints a summary, and opens the TUI.
The first run creates a cache; later runs use it. The tree shows `counter/`
with `u_count/` below it. The source pane opens on `counter`.

`top` is the default top module name. Pass `--top` when the root module has
another name.

## Open several source files

```sh
tren open docs/examples/multi-file --top alu_top
```

A directory target scans for `*.sv` and `*.v` files. You can also list the
files directly:

```sh
tren open -f docs/examples/multi-file/alu_top.sv \
          -f docs/examples/multi-file/alu.sv --top alu_top
```

`-f` replaces the directory target. The file order is kept.

## Resolve a black box live

```sh
tren open docs/examples/resolve-black-box/memory_top.sv --top memory_top
```

The top instantiates `ram_model` with no declaration. The tree shows
`u_memory/!` in red, and the pin directions read `unknown`.

Select the red scope and press `f`. Type
`docs/examples/resolve-black-box/ram_model.sv` and press enter. Press
`ctrl+enter` to commit the batch. TREN re-elaborates the design, and the scope
now has a declaration and real pin directions. Press `F` to pick the file in
the fzf picker instead.

A target that stays unresolved opens a keep-or-discard prompt. Press `enter`
to keep the added file, or `escape` to discard it.

## Open a Vivado project

```sh
tren open docs/examples/vivado/project.xpr
```

The `.xpr` suffix selects the Vivado importer. The example records `alu_top`
as its top module, so the command does not need `--top`. A directory that
contains an `.xpr` file works too:

```sh
tren open docs/examples/vivado
```

See [Advanced usage](advanced_usage.md) for the Vivado importer rules.

## Open an existing design

The target can be any of these forms:

```sh
tren open path/to/rtl --top my_top
tren open path/to/design.sv --top my_top
tren open -f path/to/a.sv -f path/to/b.sv --top my_top
tren open path/to/design.tren.toml
tren open path/to/project.xpr
```

Without `--out`, the importer keeps the design in memory. A `.tren.toml`
design file is read as it is. A `.json` target stops with an error.

## Use the screen

The screen has three panes. The active pane is darker than the other two.

| Key | Effect |
|---|---|
| `j` `k` | move down/up in the active pane |
| `l` `h` | expand/collapse the highlighted scope |
| `enter` | show the highlighted module in the source pane |
| `1` `2` `3` | select the tree, source, or Signals pane |
| `z` | zoom the active pane, or restore the three panes |
| `q` | quit |

See the [README user guide](../README.md#user-guide) for the full key map,
trace view, search, yank formats, and black-box cuts.

## Next steps

- [Command reference](command_reference.md) lists every command and option.
- [Advanced usage](advanced_usage.md) covers caches, design files, and
  intermediate steps.
- [Examples](examples/README.md) lists the example directories.
