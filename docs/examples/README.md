# TREN examples

Each directory is a small, openable design. Run the commands from the
repository root.

| Example | Command | Shows |
|---|---|---|
| `one-file/` | `tren open docs/examples/one-file/counter.sv --top counter` | One source file with a top module and one child instance. |
| `multi-file/` | `tren open docs/examples/multi-file --top alu_top` | A directory scan of two source files. |
| `multi-dir/` | `tren open docs/examples/multi-dir/design.tren.toml` | A design file with sources in two directories and a header in a third. |
| `define/` | `tren open docs/examples/define/design.tren.toml` | A design file with a macro define. |
| `generate/` | `tren open docs/examples/generate/design.tren.toml` | A design file whose top-level parameter selects the generated lanes. |
| `parameter/` | `tren open docs/examples/parameter/design.tren.toml` | A design file with a top-level parameter override. |
| `unresolved-module/` | `tren open docs/examples/unresolved-module/memory_top.sv --top memory_top` | A memory instance with no module declaration. Its row is red, and its pin directions are unknown. |
| `vivado/` | `tren open docs/examples/vivado/project.xpr` | A Vivado project with a DesignSrcs FileSet and a TopModule. |

The one-file, multi-file and unresolved-module examples pass `--top` because
the default top module name `top` is rare. The Vivado project records `alu_top`
in its `TopModule`, so the importer reads it from the `.xpr`. A design file
records `top` in the file, so `tren open` needs no `--top`. The define example
sets `TOPW=16` in its `[defines]` table. The generate example sets `LANES=4` in
its `[params]` table, which generates four lanes and the wide branch. The
parameter example sets `WIDTH=16` in its `[params]` table.

The unresolved-module example omits the `ram_model` declaration. TREN shows
`u_memory/!` in red. Expand the row to see its connected pin names and widths.
The pin directions read `unknown` because no declaration provides them.

See [Quick start](../quick_start.md) for a walkthrough and
[Advanced usage](../advanced_usage.md) for the cache, the multi-directory
design file, the define example, the generate example, and the parameter
override.
