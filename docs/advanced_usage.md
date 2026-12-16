# Advanced usage

This page covers the intermediate steps: the IR cache, design files, sources in
several directories, hand-written manifests, and the Vivado importer. Run the
commands from the repository root.

## Use the cache

`tren open` elaborates the design once and writes the IR to a cache. The
default directory is `.cache/tren`, from the `cache.dir` setting.

```sh
tren open docs/examples/one-file/counter.sv --top counter
tren open docs/examples/one-file/counter.sv --top counter
```

The first command imports and elaborates. The second command finds the cache
entry and opens at once. It does not run yosys or slang.

The cache key contains three inputs:

- the manifest,
- each source file's path, modification time, and size,
- the IR schema of the running TREN.

An edit to a source, a change to the manifest, or a new IR shape invalidates
the entry. A corrupt entry is ignored and rebuilt.

Read `tren.log` to see which way the cache answered. The file records a
`cache hit` or `cache miss` line with the blob path, then each backend
command that ran. See [Run log](command_reference.md#run-log).

Select another cache directory with `--cache`:

```sh
tren open docs/examples/one-file/counter.sv --top counter --cache .cache/example-ir
```

Force a rebuild with `--refresh`:

```sh
tren open docs/examples/one-file/counter.sv --top counter --refresh
```

### Run the steps by hand

The one-command form is convenient. The separate commands show each step and
let a script stop between them.

```sh
mkdir -p .cache/one-file
tren import docs/examples/one-file/counter.sv --top counter \
    --out .cache/one-file/manifest.json
tren elaborate .cache/one-file/manifest.json \
    --cache .cache/one-file/ir
tren open .cache/one-file/manifest.json \
    --cache .cache/one-file/ir
```

`tren import` writes the manifest. `tren elaborate` builds the IR and prints
the summary. `tren open` reads the manifest and reuses the IR. The second
`tren elaborate` with the same inputs is a cache hit.

The manifest stores source paths relative to the directory where you ran
`tren import`. Keep the manifest and the sources in the same relative layout,
or pass the right `--root` to `tren elaborate` and `tren open`.

## Use a design file

A design file is TOML with the `.tren.toml` suffix. It holds every field of
the manifest: sources, include directories, macros, parameters, the top
module, the frontend, the tool flags and the black boxes. `tren open` reads it
and needs no other option.

`docs/examples/multi-dir/design.tren.toml`:

```toml
# TREN design file. Reopen with: tren open design.tren.toml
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

A directory that holds exactly one design file opens that file, so
`tren open docs/examples/multi-dir` reads the same design. More than one
design file stops with an error. A design file and a `.f` filelist also stop
with an error. Both errors ask for one explicit target.

A source or incdir path is relative to the design file, so the design file and
the RTL keep the same layout. `--root` still anchors the paths in memory and
the tool calls. An unknown key, a wrong type or malformed TOML stops the read
with an error that names the file, so a typo cannot change the design in
silence.

An optional `root` key names the directory that relative `sources` and
`incdirs` entries resolve from. A relative value resolves from the design
file. `tren open` also changes its working directory to that root, so the
pickers and the recent entry share the anchor. The run log, the error log,
`--out` and the cache stay in the directory where you ran the command. A
design file in `proj/config/` can therefore name the source tree next to it:

```toml
root = "../hdl"
sources = ["rtl/alu_top.sv"]
incdirs = ["include", "rtl"]
```

Those entries resolve from `proj/hdl`, not from `proj/config`. A root that
does not name a directory stops the open with an error. An explicit `--root`
that disagrees with the key is ignored with a warning: the key wins. `w` and
`W` keep the root key of the file the session opened.

Keep the source directories in `incdirs` when a header sits next to its
source. `slang` and Vivado resolve a relative `` `include `` from the
including file's directory. yosys also searches the source directory and the
current directory before its `-I` list. `tren import` adds every source
directory to the incdirs, so a design file that it writes already carries
them.

### Save the design

Press `w` in the explorer to save the open design to its `.tren.toml` design
file. TREN overwrites the opened file without a prompt. When the session has no
design file, `w` opens the save screen and asks for a path.

Press `W` for Save As. The screen asks for the path, starting at the design
file the session opened, or at `<design>.tren.toml` in the session root. A
typed path with no suffix gets `.tren.toml` appended. A path with another
suffix is refused. The bare `.tren.toml` name is the project configuration
file, so a design file needs a name before the suffix. If the path names an
existing file, the screen asks for a second `enter` to overwrite it.

TREN never overwrites an opened design file on a live change. A source add, a
black-box resolve, or a top switch changes the live manifest only. The top line
then marks `project modified (w to save)` while the live manifest differs from
the design file. Press `w` to write the opened file and clear the mark. Press
`W` to write it to another path.

To convert an existing JSON manifest, open the manifest and press `w`. The
session reads the manifest and then writes it as a design file.
`tren open manifest.json --out <file>.tren.toml` is refused, because `--out`
applies only to a source target.

You can also write the same file from the command line.
`tren import <target> --out <file>.tren.toml` writes it and exits.
`tren open <target> --out <file>.tren.toml` writes it and opens the explorer.

The design file holds every field of the manifest, so
`tren open <file>.tren.toml` reopens the same sources, include directories,
macros, parameters, top module, frontend, tool flags and black boxes. A
`--out` name that ends with `.tren.toml` writes a design file. Any other name
writes a JSON manifest.

Press `ctrl+e` to open the session design file in `$EDITOR`. When the session
has no design file, `ctrl+e` writes the live manifest to a temporary
`draft.tren.toml` file and opens that file. The temporary file is session-only.
TREN does not make it the session design file, so `w` still saves a real file.
TREN deletes the temporary file when the session ends, when the draft is
unchanged, after a successful reload, when `w` or `W` saves a real design
file, or when the live design changes. A relative `sources` or `incdirs` entry
in the temporary draft resolves from the session root, so `new.sv` means
`<session root>/new.sv`. A saved design file resolves a relative entry from
its own directory instead, or from its `root` key when the file names one,
because the file moves with the design.

After the editor exits, TREN hashes the file. When the hash is the same, the
design needs no reload. When the hash changed, TREN asks whether to reload the
design. Press `enter` to reload the file and replace the live design. Press
`escape` to keep the live design and the temporary draft; the status line then
marks `design file changed (ctrl+e)`. A later `ctrl+e` opens the kept draft and
compares it with the digest taken when TREN wrote it. The mark stays until a
reload succeeds or `w` or `W` writes the live design to a design file.

A successful reload writes the JSON manifest when the session opened one. When
the session opened a saved design file, the reload does not rewrite that file,
so comments and formatting stay.

A reload that reads a bad file or fails in the backends keeps the live design
and the mark. A file that changes again before `enter` is not applied; TREN
shows `design file changed again; press ctrl+e`. When the file names no top
module, the reload keeps the live top and shows a warning. A design-only
session with no manifest shows
`no manifest for this design; cannot create a design file`. The digest covers
the design file only; an edit to a source file that the design file names does
not change the digest.

## Resolve a black box live

`f` adds the files that declare the selected unresolved scope. It takes typed
paths, the same as `a`. `F` picks the files with the fzf picker. `a` also
accepts a typed path and offers the picker on ctrl+f. `A` opens the picker
directly. Both `f` and `F` add the batch and re-elaborate once.

Inside a git repository, press ctrl+g in any fzf picker to toggle git mode,
which lists only the files that git tracks. Press it again to return to every
file under the root. `picker.git_mode = true` starts the picker in git mode.
A tracked file that is missing from the work tree is not listed. The mode
never lists directories.

The example starts unresolved. Open the top file only:

```sh
tren open docs/examples/resolve-black-box/memory_top.sv --top memory_top
```

Select `memory_top.u_memory` and press `f`. Type
`docs/examples/resolve-black-box/ram_model.sv` and press enter, then press
ctrl+enter to commit the batch. Press `F` to pick the file in fzf instead.
`F` starts the picker with the module name in the search box. `ctrl+f` in the
`f` box does the same. Clear or edit the query to see other files.
`picker.module_query = false` starts the picker empty.
TREN appends the files to the live manifest and elaborates the whole design
once. The scope path decides the result:

- a resolved target is kept at once, and TREN selects the row;
- a target that stays unresolved opens a keep-or-discard prompt.

`enter` keeps the added files. The live design and the manifest then carry
the new source, and the rebuild warnings replace the old ones. `escape`
discards the files. A discard leaves the live design, the manifest, and the
warnings unchanged. Neither answer writes a design file; `w` saves to the
opened design file when you choose, and `W` saves to another path.

`f` and `F` refuse these cases, and a notice names the reason:

- the selected scope is already resolved;
- the scope is a user cut, so press `X` to restore it;
- the module carries a `(* blackbox *)` attribute;
- a rebuild is in flight.

Without fzf, `F` falls back to the typed input and says why. `f` needs no
picker.

`f` adds source files. It does not change the top module; press `t` to
switch the top among the modules the opened design declares. A single file
target without `--top` uses `top` as the top module. The session does not
open when the file has no module named `top`; pass `--top` with the real
name before the session starts. A resolved target is written to the JSON
manifest the session opened, when it has one, so the next `tren open` reads
the extra source. A `.tren.toml` design file stays unchanged, and the top line
marks the project modified until `w` writes it or `W` saves it as another file.

`a` and `A` add source files as one batch and rebuild once. `A` falls back to
the typed `a` input when fzf is absent. `a` also works without fzf: type a
path, press enter to add it, then press ctrl+enter to rebuild. A batch can
resolve several scopes at once.

## Use a `.f` filelist

TREN still reads a plain `.f` filelist. It lists sources and options, and the
importer resolves its paths from the filelist directory, the same way the `-F`
form of the slang command file works:

```text
+incdir+include
+define+SYNTHESIS
-G WIDTH=16
rtl/top.sv
rtl/alu.sv
```

The grammar supports these forms:

| Form | Effect |
|---|---|
| a path | A source file. |
| `+incdir+DIR` | An include directory. |
| `+incdir DIR`, `-I DIR`, `--include-directory DIR` | An include directory. |
| `+define+NAME`, `+define+NAME=VALUE` | A preprocessor define. |
| `-D NAME`, `-D NAME=VALUE`, `--define-macro NAME=VALUE` | A preprocessor define. |
| `-G NAME=VALUE` | A top-level parameter override. |
| `// comment` | A line comment. |
| `"path with spaces.sv"` | A quoted path. |

If a `-G` name occurs more than once, the last value wins and the importer
warns.

The importer does not follow a nested `-f` filelist. It warns about an option
it does not carry into the manifest. A flag in the manifest reaches slang,
and slang stops there with its own message.

## Override a top-level parameter

A top-level parameter changes the port ranges and the generated scopes. The
example declares `param_top #(parameter int WIDTH = 8)` in
`docs/examples/parameter/param_top.sv` and instantiates `adder #(WIDTH)`.
Open it with the default width:

```sh
tren open docs/examples/parameter/param_top.sv --top param_top
```

The I/O pane shows the ports as 8 bits wide. Override the parameter with a
repeated `-G`/`--param` option:

```sh
tren open docs/examples/parameter/param_top.sv --top param_top -G WIDTH=16
```

The ports become 16 bits wide and the I/O pane shows `WIDTH = 16`. Repeat
`-G` for more parameters. A value must be one token, for example
`-G WIDTH=16` or `-G MODE=2`. If a name appears more than once, the last
value wins and TREN prints a warning.

A design file can record the same value.
`docs/examples/parameter/design.tren.toml` sets it in its `[params]` table:

```toml
[params]
"WIDTH" = "16"
```

Open the design file:

```sh
tren open docs/examples/parameter/design.tren.toml
```

`tren open` reads the override from the file, so the ports are 16 bits wide.
The command line applies to a source target. This command opens the source
with 32-bit ports:

```sh
tren open docs/examples/parameter/param_top.sv --top param_top -G WIDTH=32
```

To inspect the manifest entry, import the source with the same value:

```sh
tren import docs/examples/parameter/param_top.sv --top param_top \
    -G WIDTH=16 --out .cache/parameter/manifest.json
```

The `params` field then reads `[["WIDTH", "16"]]`. The elaborator passes the
override to both backends: slang receives `-G WIDTH=16`, and yosys receives
`chparam -set WIDTH 16 param_top`.

## Switch the top module

Press `t` to re-elaborate the live design with another declared module as the
top. The picker lists every declared module. Root modules come first, then the
other modules in alphabetical order. A root module is a module that no other
module instantiates. The current top is marked.

The switch runs one whole-design rebuild in the same worker as the other live
actions. The top stays fixed until you switch it again. A failed rebuild keeps
the old design, the old manifest and the old top.

The switch keeps a user cut (`X`) whose scope path still exists in the new
design. It drops a cut whose scope is gone and names the dropped path. A
non-root module becomes a top at its own module name, with its declared
parameter defaults. The source set still lists the other modules, so you can
switch back.

## Generate from a top-level parameter

A top-level parameter can select how many generate blocks exist.
`docs/examples/generate/generate_top.sv` declares
`generate_top #(parameter int LANES = 2)` and a for-generate named `g`. Open
the default:

```sh
tren open docs/examples/generate/generate_top.sv --top generate_top
```

The tree shows `g[0]` and `g[1]`. Override the parameter:

```sh
tren open docs/examples/generate/generate_top.sv --top generate_top -G LANES=4
```

The tree shows `g[0]` through `g[3]`. The source also has an `if (LANES > 2)`
generate block named `g_wide`; it appears only with the override. Inactive
branches and zero-width loops have no scope.

The lanes are chained. `stage[7:0]` starts at `a`, each lane drives the next
8-bit slice, and the last slice drives `y`. Select the output port of
`g[0].u_lane` and press `L`: the load is the next lane input on
`stage[15:8]`, not every lane input on the bus.

A design file can record the same override.
`docs/examples/generate/design.tren.toml` sets it in its `[params]` table:

```toml
[params]
"LANES" = "4"
```

Open the design file:

```sh
tren open docs/examples/generate/design.tren.toml
```

`tren open` reads the parameter from the file. The `params` field of the
manifest reads `[["LANES", "4"]]`. The elaborator resolves the generate
condition before TREN builds the scope tree, so the tree matches the selected
parameter.

## Define a macro

A macro can set a width or select RTL. `docs/examples/define/define_top.sv`
uses `TOPW` in its port ranges:

```sh
tren open docs/examples/define/define_top.sv --top define_top -D TOPW=16
```

The I/O pane shows 16-bit ports. No value means `1`: `-D SYNTHESIS` is the
same as `-D SYNTHESIS=1`. Repeat `-D` for more macros. A value must be one
token. If a name appears more than once, the last value wins and TREN prints
a warning.

A design file can record the same macro.
`docs/examples/define/design.tren.toml` sets it in its `[defines]` table:

```toml
[defines]
"TOPW" = "16"
```

Open the design file:

```sh
tren open docs/examples/define/design.tren.toml
```

`tren open` reads the macro from the file, so the ports are 16 bits wide. The
command line applies to a source target. This command opens the source with
32-bit ports:

```sh
tren open docs/examples/define/define_top.sv --top define_top -D TOPW=32
```

To inspect the manifest entry, import the source with the same value:

```sh
tren import docs/examples/define/define_top.sv --top define_top \
    -D TOPW=16 --out .cache/define/manifest.json
```

The `defines` field then reads `[["TOPW", "16"]]`. The elaborator passes the
define to both backends: slang receives `-D TOPW=16`, and yosys receives
`-DTOPW=16`.

## Use several source directories

A design file can name sources in any number of directories. This example uses
two:

```sh
tren open docs/examples/multi-dir/design.tren.toml
```

The resulting manifest contains these source entries, in file order:

```text
docs/examples/multi-dir/rtl/alu_top.sv
docs/examples/multi-dir/ip/alu.sv
```

Check the design without the explorer:

```sh
tren elaborate docs/examples/multi-dir/design.tren.toml
```

`--root` is the anchor for every relative path in the manifest. It is also
the working directory for yosys and slang. A design file resolves its own
paths first, so moving the design file and the RTL together keeps it valid.

## Write a manifest by hand

A manifest is JSON. This one describes the one-file example:

```json
{
  "name": "counter",
  "sources": ["docs/examples/one-file/counter.sv"],
  "incdirs": ["docs/examples/one-file"],
  "defines": [],
  "params": [],
  "top": "counter",
  "blackboxes": [],
  "slang_flags": [
    "--allow-use-before-declare",
    "--timescale=1ns/1ps",
    "-Wno-redefinition"
  ],
  "yosys_flags": []
}
```

Save it as `.cache/one-file/manifest.json` and open it:

```sh
tren open .cache/one-file/manifest.json --cache .cache/one-file/ir
```

A hand-written manifest needs no importer step. The elaborator adds the
source directories to the incdirs, so the list above may omit them. Keep
`slang_flags` when the design uses a construct that Vivado or yosys accepts
and slang rejects by default. Remove a flag when the design must stay
slang-clean.

Add `"frontend": "slang"` when the design needs `read_slang` every time.
The default, `"auto"`, runs `read_verilog` first and uses `read_slang` only
when `read_verilog` cannot parse the design.

## SystemVerilog that `read_verilog` cannot parse

yosys `read_verilog` stops at a package import, an assignment pattern
(`'{default: ...}`), and a streaming operator (`{<<8{...}}`). The netlist
pass falls back to `read_slang`, the sv-elab frontend that yosys carries, so
these designs elaborate without a separate tool:

```sh
tren elaborate tests/sv/sv_constructs.manifest.json
```

`read_slang` keeps the hierarchy only with `--keep-hierarchy`, which the
elaborator passes. It names each module after its instance path, so the IR
join uses the path, and the scope tree looks the same as for a
`read_verilog` design. The elaborator also passes `--ignore-timing` and
`--ignore-initial`. Vivado IP ships simulation models with delays and
initial blocks, and sv-elab rejects both by default. TREN reads structure,
so it drops them.

sv-elab also stops at an instantiated module that has no declaration, and the
option that used to tolerate one is retired upstream. TREN does not stop with
it: it reads the instantiation back from the AST and writes a body-less
declaration for each missing module, so the design elaborates. The file lands
in the cache directory, next to the IR, and the run warns that it did this:

```text
  [WARNING] no declaration for 2 module(s); elaborated as inferred black boxes: vendor_ip, vendor_pos
  stub: .cache/tren/<key>.stubs.sv
```

Use `tren stub` to see the same file before a run, or to start a real
declaration:

```sh
tren stub tests/sv/missing_rtl.manifest.json
tren stub tests/sv/missing_rtl.manifest.json --out tests/sv/vendor_stubs.sv
```

The stub is a hint, not a model, and the IR treats it that way. Port order
comes from the instantiation, a positional connection is named `p0`, `p1`, and
a width is known only where the connected expression has one. Every port is an
`input`, because that is the only direction that accepts an expression. TREN
drops the stub from the netlist again before it builds the IR, so the box looks
like any other unresolved module: ports from the cell, directions unknown,
nothing invented in a trace.

## Use a Vivado project

The Vivado importer reads the `.xpr` FileSets and the `TopModule` option. It
also scans the project directory for `*.v` and `*.sv` files, because a batch
or HLS project can carry its RTL outside the FileSet list.

```sh
tren open docs/examples/vivado/project.xpr
tren open docs/examples/vivado
```

Both forms select the Vivado importer. The second form finds the `.xpr`
inside the directory. With more than one `.xpr` file it uses `project.xpr`
first, then `<dir name>.xpr`, and reports the candidates. Pass the `.xpr`
file directly to choose another one. Neither form needs `--top`, because the
project records `alu_top` in its `TopModule`.

The importer understands the Vivado path variables. Vivado names each
directory after the project, so `<project>` is the `.xpr` stem:

| Variable | Directory under the project |
|---|---|
| `$PPRDIR` | `.` |
| `$PSRCDIR` | `<project>.srcs` |
| `$PGENDIR` | `<project>.gen` |
| `$PRUNDIR` | `<project>.runs` |
| `$PCACHEDIR` | `<project>.cache` |
| `$PIPUSERFILESDIR` | `<project>.ip_user_files` |

A generated project is called `project.xpr`, so its directories are
`project.srcs` and the rest. A renamed `.xpr` keeps the directory names it
was created with; the importer falls back to the only directory with the
suffix when the stem-named one is absent.

A `.vh` or `.svh` FileSet entry adds its directory to the incdirs. It is not a
source. A `.bd` entry is a block design, not Verilog, so the importer drops it
with a warning. Missing FileSet files also warn.

The importer scans the RTL sources for `` `include `` names. It ignores
comments. If an include is not in the filelist and `XILINX_VIVADO` is set,
the importer finds the header in the Vivado install and adds its directory to
the incdirs. It resolves includes in every preprocessor branch. Without the
variable it warns and lets slang report the missing include. It warns about a
missing include only when the include is outside a conditional, because a
guarded include may be inactive.

The scan also reads the IP component XMLs (`<ip>.xml` or `component.xml`)
under the project. A file in a behavioral simulation file set but not in its
synthesis file set is a simulation model; the scan drops it. It keeps the
behavioral file when the synthesis pair has no Verilog file, as for an IP
whose synthesis side is VHDL. A file in both file sets stays. The synthesis
pair is matched by the rest of the file-set name.

For files outside the component XML file sets, the directory scan skips the
generated directories `<project>.runs`, `<project>.cache`, `<project>.gen`,
`<project>.hw`, `<project>.sim`, `<project>.ip_user_files`, `.Xil`, and
`.git`. It also skips the IP stubs (`ip/.../*_stub.{v,sv}`) and the IP
simulation netlists (`ip/.../*_sim_netlist.{v,sv}`). A `sim/` file is kept
only when the `synth/` tree has no file with the same name. A `simulation/`
file is kept only when the directory has no Verilog `hdl/` sibling. The
component XML overrides these directory rules. It drops a behavioral file
when the synthesis pair has a Verilog file, or when the behavioral file has no
synthesis pair. It keeps the file when the synthesis pair has no Verilog file.
The scan keeps one copy of each file name, the shallowest one, so generated
duplicates do not appear twice.

Pass `--top` when the project has no `TopModule` and no recorded top, or when
you want to override them:

```sh
tren open path/to/project.xpr --top my_top
```

## Import HLS output

A Vitis HLS export is a directory of generated Verilog. Import it as a normal
source directory:

```sh
tren import tests/hls_examples/hls/fft_wrapper/rtl_output \
    --top fft_wrapper --out .cache/hls/fft_wrapper.json
tren elaborate .cache/hls/fft_wrapper.json
```

The committed `rtl_output/` exports need no Xilinx install. The
[README HLS section](../README.md#reading-vitis-hls-rtl-output-no-xilinx-needed)
lists the `make hls-*` shortcuts and the full Vitis rebuild flow.

## Choose a clipboard provider

`yank.provider` selects how `y` writes the path:

- `auto` (default) uses tmux inside a tmux session, otherwise OSC 52;
- `tmux` uses `tmux load-buffer -w -`;
- `osc52` writes a raw OSC 52 sequence.

The tmux provider works with `set-clipboard external`, where tmux ignores
application OSC 52 writes. Use an explicit provider when the automatic
choice is wrong for the terminal:

```toml
[yank]
provider = "tmux"
```

## Set the configuration

TREN reads built-in defaults, a system file, a user file, and the nearest
project `.tren.toml`. A later layer replaces the same key.

```sh
tren config
tren config export
tren config export --out .tren.toml
```

A project file may set the cache directory, the theme, the line numbers, the
hierarchy colours, the yank format, and the clipboard provider. It may not
set a non-empty `editor.command`; keep that in the user or system file. The
[configuration page](configuration.md) lists every key.
