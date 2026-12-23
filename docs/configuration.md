# Configuration

TREN merges optional TOML files in a fixed order. A later layer replaces the
same key. The [README](../README.md#settings) gives a short overview.

## Layers

| Layer | Path |
|---|---|
| built-in defaults | - |
| system | `/etc/tren/config.toml` |
| user | `$XDG_CONFIG_HOME/tren/config.toml`, or `~/.config/tren/config.toml` |
| project | `.tren.toml`, the nearest file from the current directory up to the repository root |

The user layer uses `XDG_CONFIG_HOME` only when it is absolute. Outside a Git
repository, TREN searches only the current directory for `.tren.toml`. Inside
a repository, the search stops at the repository root. Discovery starts in
the directory where you start `tren`. A design file's `root` key moves the
session later and does not change which configuration files were read.

Every key is optional. An unknown key, a wrong type, or an invalid value stops
the command and names the file and the key.

## Keys

| Key | Default | Effect |
|---|---|---|
| `cache.dir` | `.cache/tren` | IR cache directory. A relative path resolves from the current directory. |
| `editor.command` | empty | Editor command for `e`, `E`, and `ctrl+e`. `TREN_EDITOR` wins; then this value, `EDITOR`, and `VISUAL`. System and user layers only; a project file may set it empty. |
| `picker.git_mode` | `false` | Start the fzf pickers in git mode. `ctrl+g` toggles the mode. |
| `picker.module_query` | `true` | Start the `F` picker and the `f` box picker with the module name in the query. |
| `tui.theme` | `textual-dark` | Textual theme name for the TUI chrome. |
| `tui.line_numbers` | `true` | Show line numbers at startup. `n` toggles them. |
| `tui.hierarchy.enabled` | `true` | Colour hierarchy rows by kind. `false` gives a monochrome tree. |
| `tui.hierarchy.scope` | `theme` | Module-instance rows. |
| `tui.hierarchy.module` | `theme` | Module definitions and generate blocks. |
| `tui.hierarchy.blackbox` | `theme` | Black boxes and user cuts. |
| `tui.hierarchy.port` | `theme` | Port leaves. |
| `tui.hierarchy.inout` | `theme` | Inout port leaves. |
| `tui.hierarchy.net` | `theme` | Net leaves. |
| `yank.format` | `sv` | Initial format for `y`, `Y`, and the status path: `sv`, `vivado`, `yosys`, or `vcd`. |
| `yank.provider` | `auto` | Clipboard provider for `y`: `auto`, `tmux`, or `osc52`. |

Each `tui.hierarchy` colour key takes `theme`, `none`, a Textual colour name,
or a hex value. A theme colour is lightened when needed for contrast. An
explicit colour is used as written. While hierarchy colouring is enabled, the
Signals pane uses the same port colours.

Example project file:

```toml
[yank]
format = "yosys"
provider = "tmux"

[tui]
line_numbers = false

[tui.hierarchy]
net = "none"
port = "#a6c9ff"
inout = "#d17e92"
```

## Commands

```sh
tren config                              # effective values and origins
tren config export > .tren.toml          # full template at the current values
tren config export --out .tren.toml      # write to a file
tren config export --out config-dir      # writes config-dir/config.toml
```

`--debug-config` and `--debug-config-origins` print values without opening the
TUI. `TREN_SYSTEM_CONFIG`, `TREN_USER_CONFIG`, and `TREN_PROJECT_CONFIG`
override the three file paths. See the
[command reference](command_reference.md) for all options.

## Safety

A project file cannot choose the editor command. `editor.command` is accepted
only from the system and user layers; a non-empty value in `.tren.toml` is an
error. Environment variables (`TREN_EDITOR`, `EDITOR`, `VISUAL`) remain
explicit user choices and are not part of the project layer.
