# TREN - TUI RTL Explorer & Navigator

[![CI](https://github.com/DiegoRosales/tren/actions/workflows/ci.yml/badge.svg)](https://github.com/DiegoRosales/tren/actions/workflows/ci.yml)

![TREN showing an RTL hierarchy](./docs/screenshots/example1.png "TREN")

TREN puts an RTL hierarchy, its source, and its ports in one terminal screen.
Think of it as a file browser for a design, with source navigation and signal
tracing built in. When you need to find where a signal goes, you can follow the
connections instead of opening files until the hierarchy makes sense.

TREN is an early alpha. It uses yosys for connectivity and slang for
elaboration details. It shows unresolved modules as red black boxes.

## Get started

Try out TREN with Nix:

```sh
nix run github:DiegoRosales/tren -- <args>
nix run github:DiegoRosales/tren -- open path/to/design.sv --top my_top
```

Or install the current release with pip:

```sh
pip install "tren @ git+https://github.com/DiegoRosales/tren@v0.0.1-alpha"
tren open path/to/design.sv --top my_top
```

TREN needs Python 3.11 or newer, plus these tools on `PATH`:

| Tool | Version | Source |
|---|---|---|
| `yosys` | 0.70 | <https://github.com/YosysHQ/yosys> |
| `slang` | 12.0 | <https://github.com/MikePopoloski/slang> |
| `fzf` | 0.74.5 | <https://github.com/junegunn/fzf> (optional, for the source pickers) |
| `git` | 2.56.0 | <https://git-scm.com> (optional, for git mode in the pickers) |

Install the tools with your system package manager or build them from their
source repositories. The Nix flake provides a development shell with the
required versions.

`A` and `F` use `fzf` to pick source files. `a` and `f` take typed paths
instead. Without `fzf`, `A` and `F` open the typed input and say why. Inside
the `a` or `f` input, `ctrl+f` opens the same picker and adds the selected
files to the pending batch. The picker opens before the file walk ends, so
matches appear while the tree is still being searched. Inside a git
repository, press `ctrl+g` in the picker to list only the files that git
tracks. Set `picker.git_mode = true` to start the picker in that mode.

For a local checkout, run the example from the repository root:

```sh
nix develop
tren open docs/examples/one-file/counter.sv --top counter
```

The first run elaborates the design and creates a cache. Later runs reuse the
cache when the manifest and source files have not changed.

To install the source checkout in a virtual environment:

```sh
git clone https://github.com/DiegoRosales/tren
cd tren
git checkout v0.0.1-alpha
python -m venv .venv
. .venv/bin/activate
pip install -e .
```

## Documentation

- [Quick start](docs/quick_start.md) walks through opening example designs.
- [Command reference](docs/command_reference.md) lists commands, options, and
  manifest fields.
- [Advanced usage](docs/advanced_usage.md) covers design files, parameters,
  defines, caches, Vivado projects, and HLS imports.
- [Configuration](docs/configuration.md) describes configuration files and
  settings.
- [Examples](docs/examples/README.md) lists openable designs.
- [License](LICENSE) contains the MIT license terms.
- [Release process](docs/release.md) and [verification strategy](docs/verification.md)
  describe project maintenance.

## User guide

### Opening a design

Open a source file, a directory, a design file, a Vivado project, or a JSON
manifest. Pass `--top` when the top module is not named `top`. A single file
target without `--top` uses `top`; when the file has no module named `top`,
the session does not open.

```sh
tren open path/to/rtl --top my_top
tren open path/to/design.sv --top my_top
tren open -f rtl/top.sv -f rtl/alu.sv --top my_top
tren open path/to/design.tren.toml
tren open path/to/project.xpr
tren open path/to/manifest.json
```

If a directory holds exactly one design file, `tren open` uses it. A design
file can name a `root`; TREN then treats that directory as the session root,
so the file can live outside the RTL tree.

### Start with no project

Run `tren` in a terminal, with no command, and TREN opens a welcome screen. So
does `tren open` with no target. Without a terminal, both keep the scripted
behaviour: bare `tren` prints the usage text, and `tren open` exits with
status 2.

The screen has two menus. The top menu holds the three ways to start a
session, numbered 1 to 3. The bottom menu holds your recent sessions, newest
first. Press `tab` or `shift+tab` to switch between them; the active menu has
the brighter border. `j`/`k` and the arrow keys move inside the active menu
only, and `enter` opens its highlighted row.

The recent menu follows the live session. Add source files with `a`, `A`, `f`,
or `F`. A session with no design file or manifest keeps the new file list, so
a reopen loads the same sources. A session with a JSON manifest writes the
sources into it and keeps the row on it. A session with a `.tren.toml` design
file leaves the file unchanged and marks the project modified in the top line.
Press `w` to save the design file, or `W` to save it as another file; on a
session that started from source files, the row then points at that design
file. Each change replaces the row that
opened the session, so a session never leaves a trail of stale rows. A path
that no longer exists stays in the list with a `(missing)` marker, and `enter`
does not open it. Press `x` in the recent menu to forget the highlighted
entry; that never deletes a project file, a design file, a manifest, or a
cache entry. The list lives in `$XDG_STATE_HOME/tren/recent.json`, or in
`~/.local/state/tren/recent.json` when the variable is unset or not absolute.

The three actions are:

- **Open a TREN design file or JSON manifest** asks for the path. A
  `.tren.toml` design file reopens with its saved sources and settings.
- **Open a single RTL file** asks for the file, then for the top module. An
  empty top answer means `top`.
- **Open a Vivado project** asks for a `.xpr` file or a project directory.

In a path prompt, `ctrl+f` opens an fzf picker with the matching files under
the current directory: project files, RTL files, or design files and
manifests. The picker opens before the file walk ends, so matches appear while
the tree is still being searched. Type a directory by hand when the picker
cannot see it.

A failed load returns to the welcome screen with a short message. A backend
failure also shows the path of the error log. Quitting the explorer exits
TREN; it does not return to the welcome screen.

| Key | Effect |
|---|---|
| `tab` `shift+tab` | switch between the start menu and the recent menu |
| `j` `k` or the arrow keys | move inside the active menu |
| `enter` | open the highlighted row of the active menu |
| `1` `2` `3` | start the action with that number |
| `x` | forget the highlighted recent entry (recent menu only) |
| `ctrl+f` | pick a path in a path prompt |
| `escape` `q` | quit |

Use `-D NAME[=VALUE]` to define a macro. Use `-G NAME=VALUE` to override a
top-level parameter. Both options can be repeated. For design files and other
options, see the [command reference](docs/command_reference.md).

Press `w` in the explorer to save the open design to its `.tren.toml` design
file without a prompt. A session with no design file asks for the path first.
`W` is Save As: it always shows the path prompt, prefilled with the opened
file, and overwrites an existing file only after a second `enter`. `tren open`
reopens the written file, so a session that started from one source file keeps
its sources, includes, macros and top module. TREN never overwrites an opened
design file on its own. When a live change differs from the file - a new
source, a resolved black box, or a new top module - the top line marks
`project modified (w to save)` until you press `w`, which overwrites the
opened file without a prompt.

For a Vivado project, TREN also reads the RTL includes. It ignores comments
and checks every preprocessor branch. If an include is not in the project and
`XILINX_VIVADO` is set, TREN finds it in the Vivado install and passes its
directory to slang. Without the variable it warns and continues. A guarded
include does not warn, because its branch may be inactive.

TREN reads plain Verilog and SystemVerilog. When a design uses something
yosys's own parser cannot handle - a package, an assignment pattern, a
streaming operator - TREN quietly switches to yosys's slang frontend, and the
hierarchy, ports and traces look the same as before.

Missing RTL is the normal case, so TREN never stops for it. When a module is
instantiated but never declared, TREN builds a placeholder from the
instantiation itself, tells you which modules it invented, and opens the
design anyway. Everything around the missing block stays explorable; the
placeholder's port directions are unknown, because guessing one would quietly
drop a driver from a trace. `tren stub` prints exactly what TREN assumed, so
you can check it, or use it as the starting point for a real declaration.

When the backends fail, `tren open`, `tren elaborate`, and `tren stub` keep
the terminal report short, but write the whole story to `tren_error.log` in
the current directory: every line of tool output, the command that produced
it, and the warnings from the import. The command they show you is quoted
the way a shell wants it, so you can copy it straight back into the terminal.
Pass `--error-log PATH` to put that file somewhere else.

TREN also writes `tren.log` on every backend run, so you can see what it
did behind a quiet terminal: the yosys and slang command lines, their full
output, and the steps around them, from the import and the cache hit or miss
down to the modules it had to invent. Lines carry origin tags such as
`[TREN]` and `[YOSYS]`, and labels such as `[WARNING]` and `[ERROR]`. When
the design has a black box, the log names it and says what is missing: the
module declaration, the module body, or a body hidden by a `(* blackbox *)`
attribute. The file is replaced on each run. `--nolog` turns it off,
`--log PATH` writes it somewhere else, and `--enable-log-ts` adds inline
timestamps.

### The screen

The screen has three panes: the hierarchy tree, the focused RTL source, and
module parameters and ports. Select a pane with `1`, `2`, or `3`. The active
pane is darker than the other panes. Press `z` to zoom it.

The tree starts at the top module. Expand scopes to see their child scopes,
ports, and nets. Selecting a module shows its instantiation in the parent;
the top module opens at its declaration. Selecting a port or net shows its
declaration. The I/O pane shows resolved parameter values and port directions.

The `?` key opens a cheatsheet. The full key map is below.

Rarely used bindings hide in plain sight: press `ctrl+p` for the command
palette, type a few letters, and every matching command shows the key that
runs it. This is how you reach `X`, `;` or `ctrl+e` without memorising the
footer.

### Keys

All bindings work from any pane unless noted; `x` below means the active
pane.

<!-- keys:begin -->

| Key | Effect |
|---|---|
| `1` `2` `3` | select the tree / source / I/O pane |
| `z` | zoom the active pane to the full width, or restore the three columns |
| `n` | toggle line numbers in the RTL view |
| `j` `k` | move down/up: in the tree, through the visible nodes; in source, scroll; in I/O, select a port |
| `pageup` `pagedown` | move a screen up/down in the active pane: in the tree, jump to the next/previous page of nodes; in source, scroll a screen; in I/O, select a port a page away |
| `l` | tree: expand the highlighted scope (reveal its children) |
| `h` | tree: collapse the highlighted scope (hide its children) |
| `arrows` | aliases: down/up = j/k, right/left = l/h |
| `enter` | show the selection in the centre RTL pane with context - tree, the highlighted module; I/O, the selected port's declaration |
| `ctrl+u` | tree: step up one level, current scope first - a port/net leaf jumps to its own module, a module row to its parent |
| `/` | open the global search: fuzzy find over modules, instances, ports, nets and files (type to filter, enter to commit, n/N next/prev match, tab switches results/matched-lines pane, ctrl+enter to jump) |
| `a` | add source files as one batch: type a path and press enter to add it, press ctrl+f to pick files with fzf, then ctrl+enter (or enter on an empty line) to re-elaborate once |
| `A` | pick source files with fzf and add them as one batch (tab adds a file, enter applies; without fzf, opens the a input) |
| `f` | type the path of the files that declare the selected unresolved scope: enter adds each path, then ctrl+enter re-elaborates once; if the scope stays unresolved, keep or discard the files |
| `F` | pick the files that declare the selected unresolved scope with fzf and re-elaborate (tab adds a file, enter applies; the search starts with the module name; without fzf, opens the f input) |
| `t` | switch the top module: pick from every declared module, roots first, and re-elaborate the whole design |
| `w` | write the live design to the opened design file (.tren.toml) without a prompt, or ask for a path when none is opened, and clear the project-modified mark |
| `W` | save the live design as a TREN design file (.tren.toml) at a chosen path, prefilled with the opened file; an existing file asks for a second enter |
| `ctrl+e` | open $EDITOR on the design file, or create a temporary one for this session when none exists; offer to reload the design when the file changed |
| `y` | yank the selection through the current path format and clipboard provider |
| `Y` | cycle the yank format (sv -> vivado -> yosys -> vcd) and the status path preview |
| `d` `L` | trace drivers / loads of the selected signal (opens the trace split; in the trace pane, switch direction) |
| `X` | cut/restore the highlighted scope (treat it as a black box) |
| `;` | dump the current trace path as text |
| `e` | open $EDITOR at the selection's declaration - a scope's instantiation in its parent, a port/net's own declaration |
| `E` | open $EDITOR at the module definition (the module's declaration line); on a top module both e and E land there |
| `ctrl+p` | open the command palette: type to fuzzy find a command, the row shows its key, enter runs it |
| `?` | open this navigation cheatsheet |
| `q` | quit |

In the **trace split**: `enter` or `l` expands the row: into the far net, or a cell into its pins, `backspace` or `h` collapses one trace level (at the root, closes the split), `j` `k` move down/up through the trace tree, `d` `L` switch the trace between drivers and loads, `escape` closes the split. The arrows alias j/k and l/h. The split is a bordered pane below the source view. The pane title names the net whose rows hold the cursor, with the visible row range.

<!-- keys:end -->

### Searching and paths

Press `/` to search modules, instances, ports, nets, and source files. The
finder ranks matches and shows a source preview. Press `enter` to keep the
finder open and move between matches. Press `ctrl+enter` to select a result in
the tree.

Press `y` to copy the selected hierarchical path. Press `Y` to cycle the path
format. TREN supports SystemVerilog, Vivado, yosys, and VCD formats. Clipboard
behavior is controlled by `yank.provider`; see [advanced usage](docs/advanced_usage.md#choose-a-clipboard-provider).

| Format | Example |
|---|---|
| `sv` | `top.u_core.g[0].u_alu_g.result` |
| `vivado` | `u_core/g\[0\]/u_alu_g/result` |
| `yosys` | `top/u_core/g[0]/u_alu_g/result` |
| `vcd` | `top.u_core.g[0].u_alu_g.result` |

### Tracing signals

Select a port or net, then press `d` to trace drivers or `L` to trace loads.
Expand boundary rows to cross module ports. Expand cell rows to follow the
logic on the other side of their pins. The trace keeps the selected bits when
a connection crosses a bus slice.

### Black boxes and cuts

A module without a body appears as a black box with its ports. Press `X` on a
scope to cut it from a trace. Press `X` again to restore the scope.
An instance with no module declaration appears as a red row. TREN shows its
connected pin names and widths, but their directions are unknown.

### Settings

`tren config` shows the active settings and their origins. See the
[configuration guide](docs/configuration.md) for configuration layers and
keys.

## Development

Enter the default dev shell before running project commands:

```sh
nix develop
make check
```

`make check` runs the unit suite and both headless UI drives. See the
[verification strategy](docs/verification.md) for the full test plan and other
gates. See [technical concepts](docs/tech-concepts.md) for the architecture.
The dev shell uses Python 3.14, textual 8.2.8, rust 1.99, yosys 0.70, and
sv-lang 12.0. The planned rewrite target is ratatui 0.30.2.

## Reading Vitis HLS RTL output (no Xilinx needed)

From inside the default dev shell, the committed `rtl_output` exports can be
imported and opened without Xilinx tools. `BLOCK` defaults to `fft_wrapper`:

```sh
make hls-import
make hls-elaborate
make hls-run
```

To rebuild an export, enter the Xilinx FHS shell and configure the Vitis path:

```sh
nix develop .#xilinx
make setup_xilinx XILINX_VITIS=/path/to/Vitis
make fft_wrapper_HLS
```

The Xilinx shell is interactive. The first entry can take time to build.
See [advanced usage](docs/advanced_usage.md#import-hls-output) for the import
steps and [verification](docs/verification.md) for the tested artefacts.
