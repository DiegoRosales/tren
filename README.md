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

`A` and `F` use `fzf` to pick source files; `a` and `f` take typed paths.
Without `fzf`, `A` and `F` open the typed input. `ctrl+f` in the input opens
the picker, and `ctrl+g` toggles git mode inside a repository.

For a local checkout, run the example from the repository root:

```sh
nix develop
tren open docs/examples/one-file/counter.sv --top counter
```

The first run elaborates the design and creates a cache. Later runs reuse the
cache when the design file and source files have not changed.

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
  design file fields.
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

Open a source file, a directory, a design file, or a Vivado project. Pass
`--top` when the top module is not named `top`. A single file target without
`--top` uses `top`; when the file has no module named `top`, the session does
not open.

```sh
tren open path/to/rtl --top my_top
tren open path/to/design.sv --top my_top
tren open -f rtl/top.sv -f rtl/alu.sv --top my_top
tren open path/to/design.tren.toml
tren open path/to/project.xpr
```

A directory with one design file uses that file. TREN reads only `.tren.toml`
design files; a `.json` target stops with an error. A design file can name a
`root` directory for its relative paths.

### Start with no project

Run `tren` in a terminal, with no command, and TREN opens a welcome screen. So
does `tren open` with no target. Without a terminal, both keep the scripted
behaviour: bare `tren` prints the usage text, and `tren open` exits with
status 2.

The welcome screen has a start menu and a recent menu. Use `tab` and
`shift+tab` to switch menus, `j`/`k` or the arrow keys to move, and `enter` to
open a row. The start menu opens a design file, a single RTL file, or a
Vivado project. Press `x` in the recent menu to forget an entry, and `escape`
or `q` to quit. A failed load returns to the welcome screen.

The recent menu follows the live session. A session with no design file keeps
added sources in memory. An opened `.tren.toml` file stays unchanged and
marks `project modified (w to save)`. Press `w` to save it or `W` for Save As.
The list lives in `$XDG_STATE_HOME/tren/recent.json`, or
`~/.local/state/tren/recent.json`.

Use `-D NAME[=VALUE]` to define a macro and `-G NAME=VALUE` to override a
top-level parameter. Both can be repeated. See the
[command reference](docs/command_reference.md) for design files and options.

Press `w` to save a session to its `.tren.toml` design file without a prompt,
or `W` for Save As with a second confirmation on an existing file. TREN never
overwrites an opened design file on a live change. See
[advanced usage](docs/advanced_usage.md#save-the-design) for details.

TREN reads plain Verilog and SystemVerilog. It uses yosys's slang frontend
when `read_verilog` cannot parse the design. A module with no declaration
becomes a black box with unknown port directions; `tren stub` prints the
placeholder TREN inferred. For a Vivado project, TREN can resolve missing
includes from `XILINX_VIVADO`. See
[advanced usage](docs/advanced_usage.md) for these rules.

When the backends fail, TREN writes the full tool output, command, and
warnings to `tren_error.log`, or to `--error-log PATH`. It prints a short
failure message and the shell-quoted command to rerun. TREN also writes
`tren.log` on every backend run. Lines carry origin tags such as `[TREN]` and
`[YOSYS]`, and labels such as `[WARNING]` and `[ERROR]`. The file is replaced
on each run; `--nolog` turns it off, `--log PATH` moves it, and
`--enable-log-ts` adds inline timestamps. See
[Run log](docs/command_reference.md#run-log).

### The screen

The screen has three panes: the hierarchy tree, the focused RTL source, and
the Signals pane. Select a pane with `1`, `2`, or `3`. The active pane is
darker than the other panes. Press `z` to zoom it.

The tree starts at the top module. Expand scopes to see their child scopes,
ports, and nets. Selecting a module shows its instantiation in the parent;
the top module opens at its declaration. Selecting a parameter, port, signal,
or net shows its declaration. The source pane colours `//` line comments and
`/* ... */` block comments differently from code. The Signals pane shows
Parameters, Local Parameters, Ports, and Signals sections with row counts. Each
section starts expanded. Press `enter` on a header to toggle it, or `h`/`l` to
collapse or expand it. Parameter rows show the declared type, resolved value,
and default. Port rows read as `<direction> <range> <name> (<type>)`; the
parenthesized type is italic and omits the width. The Signals section lists
internal nets, leaves port nets under Ports, and colours wire and reg nets
differently. Selecting a parameter, port, or signal row highlights its
declaration in the source pane. The pane keeps the selected row visible when
the rows exceed the pane height.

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
| `1` `2` `3` | select the tree / source / Signals pane |
| `z` | zoom the active pane to the full width, or restore the three columns |
| `n` | toggle line numbers in the RTL view |
| `j` `k` | move down/up: in the tree, through the visible nodes; in source, scroll; in Signals, move through the visible rows |
| `pageup` `pagedown` | move a screen up/down in the active pane: in the tree, jump to the next/previous page of nodes; in source, scroll a screen; in Signals, move a page through the rows and clamp at the ends |
| `l` | tree: expand the highlighted scope (reveal its children); Signals: expand the selected section header |
| `h` | tree: collapse the highlighted scope (hide its children); Signals: collapse the section of the selected row |
| `arrows` | aliases: down/up = j/k, right/left = l/h |
| `enter` | show the selection in the centre RTL pane with context - tree, the highlighted module; Signals, toggle a section header or focus a port or signal declaration |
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
