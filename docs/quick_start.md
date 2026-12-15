# Quick start

TREN opens a design as three panes: the scope tree, the focused RTL source,
and the module I/O. This page opens four of the small designs under
`docs/examples/`. Run every command from the repository root.

## Requirements

TREN needs Python 3.11 or newer, `yosys` 0.70 and MikePopoloski's
SystemVerilog `slang` 12.0 on `PATH`. Other programs also carry the name
`slang`; `tren --version-debug` warns when `PATH` resolves the wrong one.
The [README](../README.md) lists the supported install methods. Check that
the command is available:

```sh
tren --version
```

Run every command in this guide from the repository root.

## Start with no project

Run `tren` with no command in a terminal. TREN opens the welcome screen. So
does `tren open` with no target. Without a terminal, `tren` prints the usage
text and `tren open` exits with status 2.

The screen has two menus. The top menu holds the three ways to start a
session, numbered 1 to 3. The bottom menu holds the recent projects, newest
first. Press `tab` or `shift+tab` to switch between the menus. `j`/`k` and the
arrow keys move inside the active menu, and `enter` opens its highlighted row.

The top menu starts a session:

- Open a TREN design file or JSON manifest: give the path.
- Open a single RTL file: give the file, then the top module. Press `enter`
  with no top name to use `top`.
- Open a Vivado project: give a `.xpr` file or a project directory.

In a path prompt, `ctrl+f` opens an fzf picker with the matching files under
the current directory. The picker opens before the file walk ends, so matches
appear while the tree is still being searched. Type a directory by hand when
the picker cannot see it.

The recent menu follows the live session. When you add source files with `a`,
`A`, `f`, or `F`, a session with no design file or manifest keeps the new
file list, and a session with a JSON manifest writes the sources into that
file. A session with a `.tren.toml` design file leaves the file unchanged and
marks the project modified in the top line. Press `w` to save the live design
to the opened design file without a prompt, or `W` for Save As. On a session
that started from source files, the row points at the written design file.
Each change replaces the row that opened the session. A missing entry carries
a `(missing)` marker, and `enter` does not open it. Press `x` in the recent
menu to forget the highlighted entry.

TREN stores the recent list in `$XDG_STATE_HOME/tren/recent.json`. Without
that variable, the file is `~/.local/state/tren/recent.json`. A failed load
returns to the welcome screen with a short message. A backend failure also
shows the error-log path.

## Open one source file

```sh
tren open docs/examples/one-file/counter.sv --top counter
```

TREN imports the target, elaborates it, prints a short summary, and opens the
TUI. The first run takes a few seconds. Later runs use the IR cache and start
at once.

The target is one SystemVerilog file. The top module is `counter`, so the
command passes `--top counter`. The importer records the file. The tree shows
`counter/` with the child scope `u_count/`. The source pane opens on the
`counter` module.

TREN uses `top` as the default top module name. Most designs name the root
module something else, so pass `--top` with the real name.

The file also defines `nibble_counter`. The instance `u_count` is the link
between the two modules.

The same form works for any source file:

```sh
tren open path/to/design.sv --top my_top
```

## Open several source files

```sh
tren open docs/examples/multi-file --top alu_top
```

A directory target is scanned for `*.sv` and `*.v` files. This example holds
`alu_top.sv` and `alu.sv`. The top module is `alu_top`, so the command passes
`--top alu_top`. The tree shows `alu_top/` with `u_alu/` below it.

You can also list the files directly with a repeated `-f`/`--file` option:

```sh
tren open -f docs/examples/multi-file/alu_top.sv \
          -f docs/examples/multi-file/alu.sv --top alu_top
```

`-f` replaces the directory target. The order is kept, so put a file that
defines a macro before the file that uses it. The importer stores each path
relative to the current directory and adds the source directories to the
include path.

## Resolve a black box live

```sh
tren open docs/examples/resolve-black-box/memory_top.sv --top memory_top
```

The top instantiates `ram_model` with no declaration. The tree shows
`u_memory/!` in red, and the pin directions read `unknown`. The directory
also holds `ram_model.sv`, but the command imports only the top file.

Select the red scope and press `f`. Type the path
`docs/examples/resolve-black-box/ram_model.sv` and press enter to add it to the
batch. Press ctrl+enter to commit the batch. TREN re-elaborates the whole
design once. The scope now has a module declaration, real pin directions, and
a normal row. Press `F` to pick the same file in the fzf picker instead.
Without fzf, `F` opens the typed input that `f` uses.

TREN keeps a resolved target at once. A target that stays unresolved opens a
keep-or-discard prompt. Press `enter` to keep the added file, or `escape` to
discard it. A discard leaves the design, the manifest, and the warnings
unchanged.

`f` adds source files. It does not change the top module; press `t` to
switch the top among the modules the opened design declares. A single file
target without `--top` uses `top` as the top module. The session does not
open when the file has no module named `top`; pass `--top` with the real
name before the session starts. A successful `f` or `a` runs one
whole-design elaboration, so a large design takes the full rebuild time.

## Open a Vivado project

```sh
tren open docs/examples/vivado/project.xpr
```

The `.xpr` suffix selects the Vivado importer. The importer reads the
`DesignSrcs` FileSet and the `TopModule` option. The example records `alu_top`
as the top module, so the command does not need `--top`. The project has two
sources under `project.srcs/sources_1/new/`.

A directory that contains an `.xpr` works too. If it holds more than one,
the importer uses `project.xpr` first, then `<dir name>.xpr`:

```sh
tren open docs/examples/vivado
```

The importer also scans the project directory for Verilog sources. This
covers batch and HLS projects whose RTL is outside the FileSet list. See
[Advanced usage](advanced_usage.md) for the details.

## Open an existing design

The target can be any of these forms:

```sh
tren open path/to/rtl --top my_top
tren open path/to/design.sv --top my_top
tren open -f path/to/a.sv -f path/to/b.sv --top my_top
tren open path/to/design.tren.toml
tren open path/to/project.xpr
tren open path/to/manifest.json
```

For a source target, use `--out PATH` to keep the imported manifest. Without
`--out`, the importer keeps the manifest in memory. A manifest target is read
as it is; `--out`, `--name`, `--top`, and `--format` do not apply.

## Use the screen

The screen has three panes. The active pane is darker than the other two.

| Key | Effect |
|---|---|
| `j` `k` | move down/up in the active pane |
| `l` `h` | expand/collapse the highlighted scope in the tree |
| `enter` | show the highlighted module in the source pane |
| `1` `2` `3` | select the tree, source, or I/O pane |
| `z` | zoom the active pane, or restore the three panes |
| `q` | quit |

The full key map, the trace view, the search, the yank formats, and the black
box cuts are in the [README user guide](../README.md#user-guide).

## Next steps

- [Command reference](command_reference.md) lists every command and option.
- [Advanced usage](advanced_usage.md) covers the cache, design files, multiple
  source directories, and hand-written manifests.
- [Examples](examples/README.md) lists the example directories and their
  commands.
