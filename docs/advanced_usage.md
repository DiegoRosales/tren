# Advanced usage

This page covers the IR cache, design files, parameters, defines, `read_slang`
fallback, Vivado projects, and HLS imports. Run commands from the repository
root.

## Use the cache

`tren open` elaborates a design once and writes the IR to `.cache/tren`. A
later run with the same design and sources uses the cache and does not run
yosys or slang.

An edit to a source, a design file change, or a new IR schema invalidates the
entry. A corrupt entry is ignored and rebuilt. Read `tren.log` to see a
`cache hit` or `cache miss` line.

Select another cache directory with `--cache`, or force a rebuild with
`--refresh`:

```sh
tren open docs/examples/one-file/counter.sv --top counter --cache .cache/example-ir
tren open docs/examples/one-file/counter.sv --top counter --refresh
```

### Run the steps by hand

```sh
mkdir -p .cache/one-file
tren import docs/examples/one-file/counter.sv --top counter \
    --out .cache/one-file/design.tren.toml
tren elaborate .cache/one-file/design.tren.toml \
    --cache .cache/one-file/ir
tren open .cache/one-file/design.tren.toml \
    --cache .cache/one-file/ir
```

The design file stores source paths relative to itself. Keep that layout when
you move the file, or pass `--root` to `tren elaborate` and `tren open`.

## Use a design file

A design file is TOML with the `.tren.toml` suffix. It holds every design
field: sources, include directories, macros, parameters, top module,
frontend, tool flags, and black boxes.

`docs/examples/multi-dir/design.tren.toml`:

```toml
name = "alu_top"
top = "alu_top"
frontend = "auto"
sources = [
  "rtl/alu_top.sv",
  "ip/alu.sv",
]
incdirs = [
  "include",
  "ip",
  "rtl",
]
slang_flags = [
  "--allow-use-before-declare",
  "--timescale=1ns/1ps",
  "-Wno-redefinition",
]
yosys_flags = []
blackboxes = []
```

Open it:

```sh
tren open docs/examples/multi-dir/design.tren.toml
```

A directory with one design file opens that file. Paths are relative to the
design file. An unknown key, wrong type, or malformed TOML stops the read with
an error.

An optional `root` key names the directory for relative `sources` and
`incdirs`. `tren open` also changes its working directory to that root. The
run log, error log, `--out`, and cache stay in the invocation directory. A
`--root` option that disagrees with the key is ignored: the key wins.

Keep source directories in `incdirs` when headers sit beside sources.
`tren import` adds every source directory to the incdirs.

### Save the design

Press `w` to write the live design to the opened `.tren.toml` file without a
prompt. When no design file is open, `w` asks for a path. Press `W` for Save
As. A typed path with no suffix gets `.tren.toml` appended. An existing file
asks for a second `enter` before it is overwritten.

A live source add, black-box resolve, or top switch changes the live design
only. The opened design file stays unchanged, and the top line marks
`project modified (w to save)` until you press `w` or `W`.

`--out` applies only to a source target. `tren open <source> --out
<file>.tren.toml` and `tren import <source> --out <file>.tren.toml` write the
same file from the command line. A directory writes `design.tren.toml` in
that directory. A path with no suffix gets `.tren.toml` appended. A `.json`
target stops with an error: JSON manifests are not supported.

Press `ctrl+e` to open the session design file in `$EDITOR`. With no design
file, TREN writes a temporary `draft.tren.toml` and opens that. A changed
design file prompts for reload. A bad file or failed backend reload keeps the
live design and marks `design file changed (ctrl+e)`. A successful reload
adopts the edited design file and does not rewrite it.

## Resolve a black box live

`f` adds the files that declare the selected unresolved scope. `F` picks the
files with fzf. `a` adds source files as a batch, and `A` opens the picker
directly. Press `ctrl+f` in the `a` or `f` input to use the picker. Inside a
Git repository, `ctrl+g` toggles git mode in any picker. `picker.git_mode =
true` starts the picker in git mode.

```sh
tren open docs/examples/resolve-black-box/memory_top.sv --top memory_top
```

Select `memory_top.u_memory`, press `f`, type
`docs/examples/resolve-black-box/ram_model.sv`, and press enter. Press
`ctrl+enter` to commit the batch. Press `F` to pick the file with fzf instead.

TREN elaborates the whole design once. A resolved target is kept at once. A
target that stays unresolved opens a keep-or-discard prompt. `enter` keeps the
new source and its warnings. `escape` restores the live design and warnings.

`f` and `F` refuse an already resolved scope, a user cut, a `(* blackbox *)`
module, and a rebuild in progress. Without fzf, `F` uses the typed input.

An opened design file stays unchanged after a resolve. Press `w` or `W` to
save the live design to it.

## Switch the top module

Press `t` to pick another declared module as the top. Root modules come first.
The switch runs one whole-design rebuild. A failed rebuild keeps the old
design and top. User cuts stay when their scope path still exists.
A non-root module becomes a top at its own module name.

## Use a `.f` filelist

A `.f` filelist lists sources and options. Paths resolve from the filelist
directory.

```text
+incdir+include
+define+SYNTHESIS
-G WIDTH=16
rtl/top.sv
rtl/alu.sv
```

| Form | Effect |
|---|---|
| a path | A source file. |
| `+incdir+DIR`, `+incdir DIR`, `-I DIR`, `--include-directory DIR` | An include directory. |
| `+define+NAME`, `+define+NAME=VALUE` | A preprocessor define. |
| `-D NAME`, `-D NAME=VALUE`, `--define-macro NAME=VALUE` | A preprocessor define. |
| `-G NAME=VALUE` | A top-level parameter override. |
| `// comment` | A line comment. |
| `"path with spaces.sv"` | A quoted path. |

The last value wins for a repeated `-G` name. The importer does not follow a
nested `-f` filelist and warns about options it cannot carry into the design
file.

## Override a top-level parameter

```sh
tren open docs/examples/parameter/param_top.sv --top param_top
tren open docs/examples/parameter/param_top.sv --top param_top -G WIDTH=16
```

The Signals pane shows an 8-bit port by default and a 16-bit port with the
override. Repeat `-G` for more parameters. A value must be one token. A
repeated name warns; the last value wins.

A design file records the same value:

```toml
[params]
"WIDTH" = "16"
```

Open `docs/examples/parameter/design.tren.toml` to use it. The design file
field reads `"WIDTH" = "16"`. The elaborator passes the override to both
backends.

## Generate from a top-level parameter

```sh
tren open docs/examples/generate/generate_top.sv --top generate_top
tren open docs/examples/generate/generate_top.sv --top generate_top -G LANES=4
```

The default shows `g[0]` and `g[1]`. With `LANES=4` the tree shows `g[0]`
through `g[3]` and the `g_wide` block. Inactive branches and zero-width loops
have no scope. The lanes are chained, so a load on one lane output crosses to
the next 8-bit slice.

`docs/examples/generate/design.tren.toml` records `LANES = "4"` in `[params]`.

## Define a macro

```sh
tren open docs/examples/define/define_top.sv --top define_top -D TOPW=16
```

No value means `1`: `-D SYNTHESIS` is the same as `-D SYNTHESIS=1`. Repeat
`-D` for more macros. A repeated name warns; the last value wins.

`docs/examples/define/design.tren.toml` records `TOPW = "16"` in `[defines]`.
The design file field reads `"TOPW" = "16"`.

## Use several source directories

```sh
tren open docs/examples/multi-dir/design.tren.toml
tren elaborate docs/examples/multi-dir/design.tren.toml
```

`--root` anchors relative design-file paths and is the working directory for
the backends. A design file resolves its own paths first.

## Write a design file by hand

```toml
# .cache/one-file/design.tren.toml
name = "counter"
top = "counter"
frontend = "auto"
sources = ["../../docs/examples/one-file/counter.sv"]
incdirs = ["../../docs/examples/one-file"]
slang_flags = [
  "--allow-use-before-declare",
  "--timescale=1ns/1ps",
  "-Wno-redefinition",
]
yosys_flags = []
blackboxes = []
```

Open it:

```sh
tren open .cache/one-file/design.tren.toml --cache .cache/one-file/ir
```

Paths are relative to the design file. The elaborator adds source directories
to the incdirs. Keep `slang_flags` when Vivado or yosys accepts a construct
that slang rejects by default. Set `frontend = "slang"` to force `read_slang`.

## SystemVerilog that `read_verilog` cannot parse

`read_verilog` stops at a package import, an assignment pattern
(`'{default: ...}`), and a streaming operator (`{<<8{...}}`). The netlist pass
then falls back to `read_slang`:

```sh
tren elaborate tests/sv/sv_constructs.tren.toml
```

`read_slang` accepts no undeclared module. TREN writes a body-less declaration
for each missing module beside the IR cache and warns:

```text
  [WARNING] no declaration for 2 module(s); elaborated as inferred black boxes: vendor_ip, vendor_pos
  stub: .cache/tren/<key>.stubs.sv
```

Use `tren stub` to write or inspect the same file:

```sh
tren stub tests/sv/missing_rtl.tren.toml
tren stub tests/sv/missing_rtl.tren.toml --out tests/sv/vendor_stubs.sv
```

The stub is a hint: port order follows the instantiation, positional
connections are named `p0`, `p1`, and every port is an `input`. TREN drops
the stubs from the netlist before building the IR, so the box looks like any
other unresolved module.

## Use a Vivado project

The Vivado importer reads the `.xpr` FileSets and the `TopModule` option. It
also scans the project directory for `*.v` and `*.sv` files.

```sh
tren open docs/examples/vivado/project.xpr
tren open docs/examples/vivado
```

Both forms select the Vivado importer. With several `.xpr` files, it uses
`project.xpr`, then `<dir name>.xpr`. The example records `alu_top` as its
top module.

The importer resolves these Vivado path variables:

| Variable | Directory under the project |
|---|---|
| `$PPRDIR` | `.` |
| `$PSRCDIR` | `<project>.srcs` |
| `$PGENDIR` | `<project>.gen` |
| `$PRUNDIR` | `<project>.runs` |
| `$PCACHEDIR` | `<project>.cache` |
| `$PIPUSERFILESDIR` | `<project>.ip_user_files` |

A renamed `.xpr` falls back to the only directory with the matching suffix.
A `.vh` or `.svh` FileSet entry adds its directory to the incdirs; it is not a
source. A `.bd` entry is dropped with a warning. Missing FileSet files warn.

The importer scans RTL sources for `` `include `` names and resolves them from
`XILINX_VIVADO` when they are not in the filelist. It warns about a missing
include only outside a conditional. Component XMLs drop simulation models
when a synthesis model exists. Directory scans skip generated directories,
IP stubs, and simulation netlists, and keep one copy of each file name.

Pass `--top` to override the recorded top or to set one when none is recorded:

```sh
tren open path/to/project.xpr --top my_top
```

## Import HLS output

A Vitis HLS export is a directory of generated Verilog:

```sh
tren import tests/hls_examples/hls/fft_wrapper/rtl_output \
    --top fft_wrapper --out .cache/hls/fft_wrapper.tren.toml
tren elaborate .cache/hls/fft_wrapper.tren.toml
```

The committed `rtl_output/` exports need no Xilinx install. See the
[README HLS section](../README.md#reading-vitis-hls-rtl-output-no-xilinx-needed)
for the `make hls-*` shortcuts and the Vitis rebuild flow.

## Choose a clipboard provider

| Provider | Effect |
|---|---|
| `auto` (default) | Use tmux inside a tmux session, otherwise OSC 52. |
| `tmux` | Use `tmux load-buffer -w -`. |
| `osc52` | Write a raw OSC 52 sequence. |

Use an explicit provider when the automatic choice is wrong:

```toml
[yank]
provider = "tmux"
```

## Set the configuration

TREN reads defaults, a system file, a user file, and the nearest project
`.tren.toml`. A later layer replaces the same key. A project file cannot set
`editor.command`. See the [configuration page](configuration.md).
