# Command reference

This page lists the TREN commands, options, exit states, and environment
variables. The source is `src/tren/__main__.py`; when this page and the
program disagree, the program is correct.

## Command summary

| Command | Purpose |
|---|---|
| `tren open [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...` | Import the target (or the `-f` file list) unless it is a manifest or a design file, elaborate it, and open the TUI. |
| `tren import [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...` | Write a design manifest, or a design file with `--out <name>.tren.toml`. Do not open the TUI. |
| `tren elaborate <manifest>` | Build the IR from a manifest (JSON or `.tren.toml`) and print a summary. Do not open the TUI. |
| `tren stub <manifest>` | Write the black-box declarations inferred for a manifest (JSON or `.tren.toml`). |
| `tren config` | Show the effective configuration. |
| `tren config export` | Write a complete TOML template. |

Run `tren --help` for the short usage text. Run `tren <command> --help` for
the options of one command. A target alone is not a command: `tren rtl` stops
with an error, and `tren open rtl` opens the design.

## Global options

Use these options as the first argument. They do not open the TUI.

| Option | Effect |
|---|---|
| `-h`, `--help` | Print the usage text and exit 0. |
| `-V`, `--version` | Print the version, the Python version, and the source SHA in a checkout. |
| `--version-debug` | Print the version line, then the interpreter, platform, package path, Git state, dependency versions, external tool versions and paths, and configuration paths. |
| `--debug-config` | Print every effective configuration value as TOML and exit 0. |
| `--debug-config-origins` | Print only the values that a TOML file set, grouped by file, and exit 0. |

`--version-debug` reports the yosys and slang versions and paths from `PATH`.
It prints a warning when either tool is missing, and when `slang` is not the
SystemVerilog compiler (for example the Shader Slang program that kitty puts
on `PATH`). Elaboration prints the same warning before it runs a backend.
The line also reports fzf, which is optional; a missing fzf is not a warning.

`--version-debug` does not read the configuration files. Use `--debug-config`
for the values. See [Configuration](configuration.md) for the configuration
keys.

## `tren open`

```text
tren open [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...
                   [--root DIR] [--cache DIR] [--refresh] [--out PATH]
                   [--error-log PATH] [--log PATH | --nolog] [--name NAME]
                   [--top TOP] [--format auto|f|vivado]
```

`<target>` is a JSON manifest, a `.tren.toml` design file, a `.f` filelist, a
single `.sv` or `.v` file, a source directory, or a Vivado `.xpr`. Give a
target or at least one `-f`/`--file`; the command stops when it gets neither
or both. A `-f` path resolves from the current directory, the same as
`<target>`. `--root` anchors the paths stored in the manifest and the tool
calls, not the input paths. A missing file warns and is skipped; the command
stops when every listed file is missing.

A directory that holds exactly one design file uses that file. More than one
design file stops with an error. A design file and a `.f` filelist also stop
with an error. Both errors ask for one explicit target.

| Option | Default | Effect |
|---|---|---|
| `-f`, `--file PATH` | none | Add a source file. Repeat the option to list several files. The list replaces the target. A missing file warns and is skipped. |
| `-D`, `--define NAME[=VALUE]` | none | Define a macro. No value means `1`. A value must be one token. Repeat the option for more macros. A repeated name warns; the last value wins. A `.f` filelist accepts `-D`, `+define+`, and `--define-macro`. |
| `-G`, `--param NAME=VALUE` | none | Override a top-level parameter. Repeat the option for more parameters. A repeated name warns; the last value wins. A value must be one token. A `.f` filelist accepts the same `-G NAME=VALUE` line. |
| `--root DIR` | current directory | Anchor for stored relative paths and for the backend tools. |
| `--cache DIR` | `cache.dir` | IR cache directory. A relative path resolves from the current directory. |
| `--refresh` | off | Rebuild the IR even when the cache has an entry. |
| `--out PATH` | none | Write the imported manifest. A `.tren.toml` name writes a design file. An existing directory receives `PATH/manifest.json`. |
| `--error-log PATH` | `tren_error.log` | On a backend failure, write the full stdout and stderr, the backend command, the TREN command, and the warnings to this file. |
| `--log PATH` | `tren.log` | Write the run log here. The log holds the backend commands, their full output, and the steps TREN took. |
| `--nolog` | off | Write no run log. Give it or `--log`, not both. |
| `--name NAME` | target name, or the Vivado project name | Design name in the manifest. |
| `--top TOP` | `top`, or the Vivado `TopModule` | Top module. |
| `--format FORMAT` | `auto` | Importer: `auto`, `f`, or `vivado`. It does not apply with `-f`. |

`--out`, `--name`, `--top`, `--define`, `--param`, and `--format` apply only
to a source target. The command stops with an error when the target is a
manifest or a design file. With `-f`, the design name defaults to the root
directory name.

A source target is imported in memory. The manifest is written only when
`--out` is given. A manifest or design file target is read as it is; use
`tren elaborate` when you want to check it without the TUI. `tren open <dir>`
reads a directory that holds one design file. `tren elaborate` takes the
design file path, not the directory.

The default `top` is a fallback. Pass `--top` when the root module has
another name. A Vivado project may record the root in its `TopModule`
option; the importer uses that value when `--top` is absent.

The explorer adds source files to a live design. `f` needs `fzf`. `A` uses
it when present, and falls back to the typed `a` input when it is absent.
`a` works without `fzf`; its `ctrl+f` picker needs it. Without `fzf`, `f`
refuses and names `a`. See
[advanced usage](advanced_usage.md#resolve-a-black-box-live).

The explorer changes the top module in the session. Press `t` to pick from
every declared module, roots first, and re-elaborate the whole design. A
failed rebuild keeps the old top. See
[advanced usage](advanced_usage.md#switch-the-top-module).

A single file target with no `--top` uses `top` as the top module name. The
session does not open when the file has no module named `top`; pass `--top`
with the real name before the session starts. Press `t` to switch the top
among the modules the opened design declares.

## `tren import`

```text
tren import [<target>] [-f PATH]... [-D NAME[=VALUE]]... [-G NAME=VALUE]...
                     [--out PATH] [--name NAME] [--top TOP]
                     [--format auto|f|vivado]
```

`tren import` writes a manifest and exits. It does not elaborate the design
or open the TUI. Give a target or at least one `-f`/`--file`; the command
stops when it gets neither or both.

| Option | Default | Effect |
|---|---|---|
| `-f`, `--file PATH` | none | Add a source file. Repeat the option to list several files. The list replaces the target. A missing file warns and is skipped. |
| `-D`, `--define NAME[=VALUE]` | none | Define a macro. No value means `1`. A value must be one token. Repeat the option for more macros. A repeated name warns; the last value wins. A `.f` filelist accepts `-D`, `+define+`, and `--define-macro`. |
| `-G`, `--param NAME=VALUE` | none | Override a top-level parameter. Repeat the option for more parameters. A repeated name warns; the last value wins. A value must be one token. A `.f` filelist accepts the same `-G NAME=VALUE` line. |
| `--out PATH` | target directory | Manifest file path. A `.tren.toml` name writes a design file. A directory target writes `<target>/manifest.json`; a file target writes `<target parent>/manifest.json`. With `-f`, it writes `<current directory>/manifest.json`. |
| `--name NAME` | target name, or the Vivado project name | Design name in the manifest. With `-f`, it defaults to the root directory name. |
| `--top TOP` | `top`, or the Vivado `TopModule` | Top module. |
| `--format FORMAT` | `auto` | Importer: `auto`, `f`, or `vivado`. It does not apply with `-f`. |

The importer stores source paths relative to the current directory.
With `-f`, the source order is kept and the source directories become
incdirs, the same rule a directory scan uses. A missing file warns and is
skipped; the command stops when every listed file is missing. Run the
command from the project root, or move the manifest and sources together.
The command prints the source count, the top module, the incdirs, the defines,
the parameter overrides, and the slang flags. Importer warnings go to standard
error.

The plain importer has these target rules:

- A `.tren.toml` target is a design file, or the project configuration file
  when the name is bare. The command stops and names `tren open`,
  `tren elaborate` and `tren stub` as the ways to open a design.
- A `.f` filelist uses the filelist grammar and resolves its paths from the
  filelist directory. It can carry `-G NAME=VALUE` parameter overrides.
- A single `.sv` or `.v` file becomes one source.
- A directory with one `.f` file uses that filelist. A directory with more
  than one `.f` file stops with an error.
- A directory with one design file uses that file. A directory with more
  than one design file, or with a design file and a `.f` filelist, stops
  with an error.
- A directory without a `.f` file or a design file is scanned for `*.sv` and
  `*.v` files.
- A directory that contains an `.xpr` file, or a target that is an `.xpr`
  file, selects the Vivado importer. This check runs before the design-file
  rule. With more than one `.xpr` file, the importer uses `project.xpr`
  first, then `<dir name>.xpr`.

## `tren elaborate`

```text
tren elaborate <manifest> [--root DIR] [--cache DIR] [--refresh]
                           [--error-log PATH] [--log PATH | --nolog]
                           [--frontend auto|verilog|slang]
```

`<manifest>` is a JSON manifest or a `.tren.toml` design file.

| Option | Default | Effect |
|---|---|---|
| `--root DIR` | current directory | Anchor for the manifest's relative source paths and the tool calls. |
| `--cache DIR` | `cache.dir` | IR cache directory. |
| `--refresh` | off | Rebuild the IR even when the cache has an entry. |
| `--error-log PATH` | `tren_error.log` | On a backend failure, write the full stdout and stderr, the backend command, the TREN command, and the warnings to this file. |
| `--log PATH` | `tren.log` | Write the run log here. The log holds the backend commands, their full output, and the steps TREN took. |
| `--nolog` | off | Write no run log. Give it or `--log`, not both. |
| `--frontend` | the manifest's `frontend` | yosys frontend for the netlist pass. `auto` runs `read_verilog`, then `read_slang` when the design uses a construct `read_verilog` cannot parse. `verilog` and `slang` never fall back. |

The command runs yosys, `slang-hier`, and `slang --ast-json`, then prints the
scope count, the connectivity count, and the boundary count. Use it to check
a manifest in a script. The [advanced usage](advanced_usage.md) page shows
the intermediate steps.

## `tren stub`

```text
tren stub <manifest> [--root DIR] [--out PATH] [--error-log PATH]
                      [--log PATH | --nolog]
```

`<manifest>` is a JSON manifest or a `.tren.toml` design file.

| Option | Default | Effect |
|---|---|---|
| `--root DIR` | current directory | Anchor for the manifest's relative source paths and the tool calls. |
| `--out PATH` | standard output | Write the stub file here instead of standard output. |
| `--error-log PATH` | `tren_error.log` | On a backend failure, write the full stdout and stderr, the backend command, the TREN command, and the warnings to this file. |
| `--log PATH` | `tren.log` | Write the run log here. The log holds the backend commands, their full output, and the steps TREN took. |
| `--nolog` | off | Write no run log. Give it or `--log`, not both. |

The command reads the instantiations of modules that the source set does not
declare, and writes one body-less `(* blackbox *)` module per missing module.
Elaboration writes the same file by itself into the cache directory, so this
command is for reading what TREN assumes about a design, or for starting a
real declaration. It runs `slang --ast-json`; it does not run yosys.

Port order follows the instantiation, a positional connection is named `p0`,
`p1`, and every port is an `input`. See
[advanced usage](advanced_usage.md#systemverilog-that-read_verilog-cannot-parse).

## `tren config`

```text
tren config [show]
tren config export [--out PATH]
```

`tren config` and `tren config show` print every effective value and the file
that set it. `tren config export` prints a complete TOML file at the current
values.

| Option | Default | Effect |
|---|---|---|
| `--out PATH` | standard output | `tren config export` writes the export to a file. An existing directory receives `PATH/config.toml`. |

The export is a template and a snapshot. A value that a file set keeps its
origin in `show`; the export writes only values. See
[Configuration](configuration.md) for the layers and the keys.

## Exit states

| State | Meaning |
|---|---|
| 0 | The command completed. |
| 1 | A backend tool failed. An uncaught importer error also exits 1. |
| 2 | TREN rejected a command, an argument, or a configuration value. |

`tren open`, `tren elaborate`, and `tren stub` print the last 40 lines of
the failing tool's stderr, prefixed with `...` when trimmed, and the full
command line. The command line is shell-quoted, so the user can paste it and
run it again. They do not print a Python traceback for a backend failure.
They also write the full stdout and stderr, the backend command, the TREN
command, and the warnings to `tren_error.log` in the current directory. Use
`--error-log PATH` to choose another file. A failed log write prints a
warning and does not hide the backend error.

## Run log

`tren open`, `tren elaborate`, and `tren stub` write `tren.log` in the
current directory. The file holds one run:

- the header: the time, the TREN command line and the working directory;
- one entry per TREN step: the manifest, the cache hit or miss, the netlist
  frontend, the inferred black boxes, every black box in the design with what
  it is missing (a module declaration, a module body, or a body hidden by a
  `(* blackbox *)` attribute), and the design summary;
- one block per backend process: the shell-quoted command, the working
  directory, the exit code, and the full stdout and stderr.

The log is per run: each run replaces the file. Use `--log PATH` to
write it elsewhere, or `--nolog` to write no log. Both options work before
or after the command (`tren --nolog open ...` and `tren open --nolog ...`).
A log that cannot be written prints a warning and leaves the run unlogged;
it never stops the elaboration. Backend output can be large on a real
design, so the log is the place to look when the terminal report is not
enough.

## Environment variables

| Variable | Effect |
|---|---|
| `XILINX_VIVADO` | Vivado install root. The Vivado importer searches it for an RTL include that the filelist does not cover. |
| `TREN_EDITOR` | Editor command for `e` and `E`. It wins over the configuration file, `EDITOR`, and `VISUAL`. |
| `EDITOR` | Editor command when `TREN_EDITOR` is unset. |
| `VISUAL` | Editor command when `TREN_EDITOR` and `EDITOR` are unset. |
| `XDG_CONFIG_HOME` | Base for the user configuration file. A relative value is ignored. |
| `HOME` | Base for `~/.config/tren/config.toml` when `XDG_CONFIG_HOME` is unset. |
| `TREN_SYSTEM_CONFIG` | Override the system configuration path. Tests and unusual installs use it. |
| `TREN_USER_CONFIG` | Override the user configuration path. |
| `TREN_PROJECT_CONFIG` | Override the project configuration path. |

## Manifest fields

The manifest is a JSON file. Every path is relative to `--root`, or to the
current directory when `--root` is absent.

A `.tren.toml` design file holds the same fields in TOML. The names stay the
same, except that `defines` and `params` become tables of string to string.
Its source and incdir paths are relative to the design file.

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Design name. |
| `sources` | list of strings | Source files. |
| `incdirs` | list of strings | Include directories. |
| `defines` | list of pairs | Preprocessor defines as `[name, value]`. A repeated name uses the last value; the CLI warns. |
| `params` | list of pairs | Top-level parameter overrides as `[name, value]`. A repeated name uses the last value; the CLI warns. The elaborator passes them to every backend. |
| `top` | string | Top module. |
| `blackboxes` | list of strings | Reserved black-box entries. The normal flow leaves this empty. |
| `slang_flags` | list of strings | Extra arguments for `slang-hier`, `slang --ast-json` and yosys `read_slang`. `--ignore-unknown-modules` is dropped for the last one. |
| `yosys_flags` | list of strings | Extra arguments for yosys `read_verilog`. |
| `frontend` | string | `auto` (default), `verilog` or `slang`. Which yosys frontend builds the netlist. `auto` runs `read_verilog`, then `read_slang` when the design uses a construct `read_verilog` cannot parse. |

Every importer writes the slang tolerances that Vivado and yosys accept. The
[README manifest section](../README.md#manifest-schema-and-backend-tolerance-flags)
explains each flag. Remove a flag when the design must stay slang-clean.
