# TREN examples

Each directory holds a small design. Run commands from the repository root.

| Example | Command | Shows |
|---|---|---|
| `one-file/` | `tren open docs/examples/one-file/counter.sv --top counter` | One source file with a child instance. |
| `multi-file/` | `tren open docs/examples/multi-file --top alu_top` | A directory scan of two sources. |
| `multi-dir/` | `tren open docs/examples/multi-dir/design.tren.toml` | A design file with sources in several directories. |
| `define/` | `tren open docs/examples/define/design.tren.toml` | A design file with a macro define. |
| `generate/` | `tren open docs/examples/generate/design.tren.toml` | A parameter that selects generated lanes. |
| `parameter/` | `tren open docs/examples/parameter/design.tren.toml` | A top-level parameter override. |
| `unresolved-module/` | `tren open docs/examples/unresolved-module/memory_top.sv --top memory_top` | A memory instance with no declaration. |
| `resolve-black-box/` | `tren open docs/examples/resolve-black-box/memory_top.sv --top memory_top` | An unresolved instance and the file that declares it. |
| `vivado/` | `tren open docs/examples/vivado/project.xpr` | A Vivado project with a FileSet and TopModule. |

Design files record `top`, so `tren open` needs no `--top`. The Vivado project
records `alu_top` in its `TopModule`. The define, generate, and parameter
examples set `TOPW`, `LANES`, and `WIDTH`.

For the unresolved-module example, select `u_memory` and press `f` to add
`ram_model.sv` from the resolve-black-box example. See
[Quick start](../quick_start.md) and [Advanced usage](../advanced_usage.md).
