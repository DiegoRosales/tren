# Command reference

This page lists the TREN commands, options, exit states, and environment
variables. The source is `src/tren/__main__.py`; when this page and the
program disagree, the program is correct.

## Command summary

| Command | Purpose |
|---|---|
| `tren` | With no command in a terminal, open the welcome screen. Without a terminal, print the usage text. |
| `tren open [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...` | Import the target (or the `-f` file list) unless it is a manifest or a design file, elaborate it, and open the TUI. With no target in a terminal, open the welcome screen. |
| `tren import [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...` | Write a design manifest, or a design file with `--out <name>.tren.toml`. Do not open the TUI. |
| `tren elaborate <manifest>` | Build the IR from a manifest (JSON or `.tren.toml`) and print a summary. Do not open the TUI. |
| `tren stub <manifest>` | Write the black-box declarations inferred for a manifest (JSON or `.tren.toml`). |
| `tren config` | Show the effective configuration. |
| `tren config export` | Write a complete TOML template. |

Run `tren --help` for the short usage text. Run `tren <command> --help` for
the options of one command. A target alone is not a command: `tren rtl` stops
with an error, and `tren open rtl` opens the design.

## Start with no project

`tren` with no command opens the welcome screen when standard input and
standard output are both terminals. Without a terminal, `tren` prints the
usage text and exits 0. A leading `--log PATH`, `--nolog`, or
`--enable-log-ts` applies to the welcome screen and to the session it opens.

`tren open` with no target and no `-f`/`--file` follows the same rule. Without
a terminal, the command stops with exit status 2. For `tren open` with no
target, `--out`, `--name`, `--top`, `-D`, `-G`, and `--format` do not apply.
`--root`, `--cache`, `--refresh`, `--error-log`, and the log options apply.

The welcome screen has a start menu and a recent menu. `tab` and `shift+tab`
switch menus. `j`/`k` and the arrow keys move inside the active menu, and
`enter` opens the highlighted row. The start menu opens a design file or
manifest, a single RTL file, or a Vivado project.

| Key | Effect |
|---|---|
| `1` `2` `3` | Start the action with that number. |
| `x` | Forget the highlighted recent entry. It does not delete files. |
| `ctrl+f` | Pick a path in a path prompt. `ctrl+g` toggles git mode in a Git repository. |
| `escape` `q` | Quit. |

The recent list holds 12 entries at most. A session updates its own row when
its state changes. The list lives in `$XDG_STATE_HOME/tren/recent.json`, or
`~/.local/state/tren/recent.json` when `XDG_STATE_HOME` is unset or not
absolute. `TREN_RECENT_FILE` overrides the path. A file from a newer TREN is
read but not overwritten. A failed load returns to the welcome screen with a
message.

## Global options

Use these options as the first argument.

| Option | Effect |
|---|---|
| `-h`, `--help` | Print the usage text and exit 0. |
| `-V`, `--version` | Print the version, the Python version, and the source SHA in a checkout. |
| `--version-debug` | Print the version line, interpreter, platform, package path, Git state, dependency status, and configuration paths. |
| `--debug-config` | Print every effective configuration value as TOML and exit 0. |
| `--debug-config-origins` | Print only the values that a TOML file set, grouped by file, and exit 0. |

`--version-debug` groups dependencies into required and optional sections.
Each line ends in `[OK]` or `[MISSING]`. It warns when yosys or slang is
missing or when `slang` is not the SystemVerilog compiler. It does not read
the configuration files. See [Configuration](configuration.md).

## `tren open`

```text
tren open [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...
                   [--root DIR] [--cache DIR] [--refresh] [--out PATH]
                   [--error-log PATH] [--log PATH | --nolog]
                   [--enable-log-ts] [--name NAME]
                   [--top TOP] [--format auto|f|vivado]
```

`<target>` is a JSON manifest, a `.tren.toml` design file, a `.f` filelist, a
single `.sv` or `.v` file, a source directory, or a Vivado `.xpr`. Give a
target or at least one `-f`/`--file`, not both. `--root` anchors stored paths
and tool calls. A design file's `root` key replaces that anchor and moves the
session to that directory. The run log, error log, `--out`, and cache resolve
from the invocation directory. A directory with one design file uses that
file; more than one design file, or a design file and a `.f` filelist, stop
with an error.

| Option | Default | Effect |
|---|---|---|
| `-f`, `--file PATH` | none | Add a source file. Repeat for more files. The list replaces the target. A missing file warns and is skipped. |
| `-D`, `--define NAME[=VALUE]` | none | Define a macro. No value means `1`. A repeated name warns; the last value wins. |
| `-G`, `--param NAME=VALUE` | none | Override a top-level parameter. A repeated name warns; the last value wins. |
| `--root DIR` | current directory | Anchor for stored relative paths and backend tools. A design file's `root` key wins. |
| `--cache DIR` | `cache.dir` | IR cache directory. A relative path resolves from the invocation directory. |
| `--refresh` | off | Rebuild the IR even when the cache has an entry. |
| `--out PATH` | none | Write the imported manifest. A `.tren.toml` name writes a design file. An existing directory receives `PATH/manifest.json`. |
| `--error-log PATH` | `tren_error.log` | Write the full failure details and warnings here. |
| `--log PATH` | `tren.log` | Write the run log here. |
| `--nolog` | off | Write no run log. Give it or `--log`, not both. |
| `--enable-log-ts` | off | Prefix each run log line with a timestamp. |
| `--name NAME` | target or Vivado project name | Design name in the manifest. |
| `--top TOP` | `top`, or the Vivado `TopModule` | Top module. |
| `--format FORMAT` | `auto` | Importer: `auto`, `f`, or `vivado`. It does not apply with `-f`. |

`--out`, `--name`, `--top`, `--define`, `--param`, and `--format` apply only
to a source target. Without `--out`, the manifest stays in memory. A manifest
or design file target is read as it is. A single file target with no `--top`
uses `top`; the session does not open when no module has that name.

The explorer adds sources with `a`, `A`, `f`, and `F`. Press `t` to switch the
top module. Press `w` or `W` to save a design file. See
[Resolve a black box live](advanced_usage.md#resolve-a-black-box-live),
[Switch the top module](advanced_usage.md#switch-the-top-module), and
[Save the design](advanced_usage.md#save-the-design).

## `tren import`

```text
tren import [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...
                     [--out PATH] [--name NAME] [--top TOP]
                     [--format auto|f|vivado]
```

`tren import` writes a manifest and exits. It does not elaborate or open the
TUI. Give a target or at least one `-f`/`--file`, not both.

| Option | Default | Effect |
|---|---|---|
| `-f`, `--file PATH` | none | Add a source file. Repeat for more files. The list replaces the target. |
| `-D`, `--define NAME[=VALUE]` | none | Define a macro. No value means `1`. A repeated name warns; the last value wins. |
| `-G`, `--param NAME=VALUE` | none | Override a top-level parameter. A repeated name warns; the last value wins. |
| `--out PATH` | target directory | Manifest file path. A `.tren.toml` name writes a design file. |
| `--name NAME` | target or Vivado project name | Design name in the manifest. |
| `--top TOP` | `top`, or the Vivado `TopModule` | Top module. |
| `--format FORMAT` | `auto` | Importer: `auto`, `f`, or `vivado`. It does not apply with `-f`. |

Paths are stored relative to the current directory. With `-f`, the source
order is kept and source directories become incdirs. Importer warnings go to
standard error. Target rules:

- A `.tren.toml` target is a design file, or the project configuration file
  when the name is bare.
- A `.f` filelist uses the filelist grammar and resolves paths from the
  filelist directory. It accepts `-G NAME=VALUE`.
- A single `.sv` or `.v` file becomes one source.
- A directory with one `.f` file uses that filelist. More than one stops with
  an error.
- A directory with one design file uses that file. A directory with a design
  file and a `.f` filelist stops with an error.
- A directory without a `.f` file or design file is scanned for `*.sv` and
  `*.v` files.
- A target that is an `.xpr`, or a directory that contains an `.xpr`, selects
  the Vivado importer. With several `.xpr` files, it uses `project.xpr`, then
  `<dir name>.xpr`.

## `tren elaborate`

```text
tren elaborate <manifest> [--root DIR] [--cache DIR] [--refresh]
                           [--error-log PATH] [--log PATH | --nolog]
                           [--enable-log-ts] [--frontend auto|verilog|slang]
```

`<manifest>` is a JSON manifest or a `.tren.toml` design file.

| Option | Default | Effect |
|---|---|---|
| `--root DIR` | current directory | Anchor for relative source paths and tool calls. |
| `--cache DIR` | `cache.dir` | IR cache directory. |
| `--refresh` | off | Rebuild the IR even when the cache has an entry. |
| `--error-log PATH` | `tren_error.log` | Write the full failure details and warnings here. |
| `--log PATH` | `tren.log` | Write the run log here. |
| `--nolog` | off | Write no run log. Give it or `--log`, not both. |
| `--enable-log-ts` | off | Prefix each run log line with a timestamp. |
| `--frontend` | manifest's `frontend` | yosys frontend for the netlist pass. `auto` tries `read_verilog`, then `read_slang`. `verilog` and `slang` never fall back. |

The command runs yosys, `slang-hier`, and `slang --ast-json`, then prints the
scope, connectivity, and boundary counts. See
[Advanced usage](advanced_usage.md) for the steps.

## `tren stub`

```text
tren stub <manifest> [--root DIR] [--out PATH] [--error-log PATH]
                      [--log PATH | --nolog] [--enable-log-ts]
```

`<manifest>` is a JSON manifest or a `.tren.toml` design file.

| Option | Default | Effect |
|---|---|---|
| `--root DIR` | current directory | Anchor for relative source paths and tool calls. |
| `--out PATH` | standard output | Write the stub file here. |
| `--error-log PATH` | `tren_error.log` | Write the full failure details and warnings here. |
| `--log PATH` | `tren.log` | Write the run log here. |
| `--nolog` | off | Write no run log. Give it or `--log`, not both. |
| `--enable-log-ts` | off | Prefix each run log line with a timestamp. |

The command reads instantiations of modules that the source set does not
declare and writes one body-less `(* blackbox *)` module per missing module.
Port order follows the instantiation, positional connections are named `p0`,
`p1`, and every port is an `input`. See
[Advanced usage](advanced_usage.md#systemverilog-that-read_verilog-cannot-parse).

## `tren config`

```text
tren config [show]
tren config export [--out PATH]
```

`tren config` prints every effective value and the file that set it.
`tren config export` prints a complete TOML file at the current values.

| Option | Default | Effect |
|---|---|---|
| `--out PATH` | standard output | Write the export to a file. An existing directory receives `PATH/config.toml`. |

See [Configuration](configuration.md) for the layers and keys.

## Exit states

| State | Meaning |
|---|---|
| 0 | The command completed. |
| 1 | A backend tool failed. |
| 2 | TREN rejected a command, an argument, or a configuration value. |

`tren open`, `tren elaborate`, and `tren stub` print the last 40 lines of the
failing tool's stderr and the full command line. They write the full stdout,
stderr, command, and warnings to `tren_error.log`, or to `--error-log PATH`.
A failed log write prints a warning and does not hide the backend error.

## Run log

`tren open`, `tren elaborate`, and `tren stub` write `tren.log` in the current
directory. The file holds one run: the header, TREN steps, and one block per
backend process with its command, working directory, exit code, and output.

Lines carry origin tags: `[TREN]`, `[YOSYS]`, `[SLANG]`, or `[SLANG-HIER]`.
Notable entries carry `[WARNING]`, `[ERROR]`, or `[BLACKBOX]`.

Inline timestamps are off by default; `--enable-log-ts` adds them. Use
`--log PATH` to write elsewhere, or `--nolog` to write no log. These options
work before or after the command. A log that cannot be written prints a
warning and leaves the run unlogged. See
[Advanced usage](advanced_usage.md#use-the-cache) for the cache messages.

## Environment variables

| Variable | Effect |
|---|---|
| `XILINX_VIVADO` | Vivado install root for include lookup. |
| `TREN_EDITOR` | Editor command for `e`, `E`, and `ctrl+e`. It wins over the configuration file, `EDITOR`, and `VISUAL`. |
| `EDITOR` | Editor command when `TREN_EDITOR` is unset. |
| `VISUAL` | Editor command when `TREN_EDITOR` and `EDITOR` are unset. |
| `XDG_CONFIG_HOME` | Base for the user configuration file. A relative value is ignored. |
| `XDG_STATE_HOME` | Base for the recent-project list. A relative value is ignored. |
| `HOME` | Base for `~/.config/tren/config.toml` and `~/.local/state/tren/recent.json`. |
| `TREN_RECENT_FILE` | Override the recent-project list path. |
| `TREN_SYSTEM_CONFIG` | Override the system configuration path. |
| `TREN_USER_CONFIG` | Override the user configuration path. |
| `TREN_PROJECT_CONFIG` | Override the project configuration path. |

## Manifest fields

The manifest is a JSON file. Every path is relative to `--root`, or to the
current directory when `--root` is absent. A `.tren.toml` design file holds
the same fields in TOML. The field names stay the same, except that `defines`
and `params` become tables of string to string. Its paths are relative to the
design file, or to the directory its optional `root` key names.

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Design name. |
| `root` | string | Optional root directory for relative `sources` and `incdirs` (design file only). |
| `sources` | list of strings | Source files. |
| `incdirs` | list of strings | Include directories. |
| `defines` | list of pairs | Preprocessor defines as `[name, value]`. The last value wins. |
| `params` | list of pairs | Top-level parameter overrides as `[name, value]`. The last value wins. |
| `top` | string | Top module. |
| `blackboxes` | list of strings | Reserved black-box entries. Leave empty. |
| `slang_flags` | list of strings | Extra arguments for `slang-hier`, `slang --ast-json`, and yosys `read_slang`. |
| `yosys_flags` | list of strings | Extra arguments for yosys `read_verilog`. |
| `frontend` | string | `auto` (default), `verilog`, or `slang`. Which yosys frontend builds the netlist. |

Importers write the slang tolerances that Vivado and yosys accept. Remove a
flag when the design must stay slang-clean.
