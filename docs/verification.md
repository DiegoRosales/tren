# TREN - Verification strategy

How TREN is verified at every level, from pure logic to a real terminal, and
what each layer does not catch.

Two rules from `AGENTS.md` shape everything here:

1. **Verify against the installed tool; never assert a flag, output format
   or package name from memory.** yosys/slang are the source of truth for
   what the IR contains; testing only shadows them.
2. **Headless-first, real-terminal-when-it-matters.** Everything the tool
   *computes* is asserted in-process (fast, deterministic, CI-able). Anything
   that depends on how the terminal *renders* or on OSC/ty semantics is
   verified against a real terminal.

## 1. The verification layers

| Layer | What it checks | Where | CI? |
|---|---|---|---|
| 1. Unit tests | pure logic: parsers, IR model, yank formats, importer grammar, bit-key handling | `tests/*.py`, `make test` | yes |
| 2. Elaboration acceptance | yosys + slang-hier + slang against the real pinned tools, including the live black-box resolution | `tests/test_elaborate.py`, `tests/test_docs.py`, `tests/test_tui.py` | yes (skips w/o tools) |
| 3. Headless UI drives | the real TUI driven by textual Pilot | `test_drive.py`, `make drive` / `drive-real` | yes |
| 4. Real-terminal round trip | OSC 52 bytes + `$EDITOR` invocation, and the rendered active-pane cue, status path formats, yank marker and tmux provider, on a real terminal | `tools/osc52_roundtrip.sh`, `make roundtrip`, `tools/pane_cue_capture.sh`, `make pane-cue` | no (needs tmux/pty) |
| 5. Scale / cache profile | lazy-load materialisation + elaboration cache | `tools/profile_1k_scopes.py`, `make profile` | no |
| 6. Importers on real artefacts | importers read real Vivado/HLS RTL workspaces | `make test-import-rtl` / `make hls-*` (manual) | no (reference workspaces live outside CI) |

`make check` = layers 1 + 3 (the CI workflow's exact steps). Layer 4/5 run
locally; layer 4 needs a terminal so it is not in CI.

The `make` targets run in the shell you are in, so enter a dev shell first
(`nix develop`). From a host shell, `NIX_DEV=1 make ...` wraps each command in
`nix develop $(TREN_SHELL) -c ...`. CI calls the same commands under the
default shell, so neither path changes what a gate checks.

### Layer 1 - unit tests (`make test`)

Pure Python plus `make -n` dry runs of the Makefile.

- **IR** (`tests/test_ir.py`): constructors, lossless JSON round-trip
  (`Design.read(p).to_json() == p`), fixture adapter.
- **Bit map / unmangling** (`tests/test_bits.py`): `$paramod` unmangling,
  positional port matching helper.
- **Elaborator internals** (`tests/test_elaborate.py`): slang-hier line
  parsing, ast-json src/type/default extraction, instance src spans that
  include multiline parameter overrides, the yosys constant/x-bit key
  sentinel (a real quirk surfaced by the HLS test set), and cell port
  directions (explicit map, child-module ports, an unresolved IP falling to
  `unknown` instead of a guessed direction).
- **Source syntax** (`tests/test_syntax.py`, `tests/test_colors.py`,
  `tests/test_tui.py`): comment spans for line, block, multiline and trailing
  comments; ignored markers in strings and attributes; per-file line-state
  cache; source code colour contrast on both pane backgrounds; `_render_source()`
  spans for file, fixture fallback and search preview.
- **Yank formats** (`tests/test_formats.py`): every preset + a custom format
  diverging in every dimension, and the per-segment display parts that the
  status line uses.
- **Importers** (`tests/test_importer.py` / `test_vivado.py`): filelist
  grammar, dir scans, the directory rule (one design file is used; two design
  files stop with an error), Vivado
  `.xpr` FileSets/TopModule/`$PSRCDIR` vars, `.vh` include-file exclusion,
  format autodetection.
- **Design file** (`tests/test_designfile.py`): every field round-trips
  through `write_design_file` and `read_design_file`, paths re-anchor to the
  session root, the header and the values stay ASCII, a surrogate code point
  is refused, and the bare `.tren.toml` config name is not a design file. The
  digest tests cover equal size and mtime with different bytes, hashing
  supplied bytes, and parsing supplied bytes; the top reader covers a named,
  omitted and wrongly typed top. The TUI tests assert that a live source add
  or top switch leaves the opened design file unchanged and marks
  `project modified (w to save)` in the top line, that `w` overwrites the
  opened file without a prompt and clears the mark, and that `W` opens the
  Save As screen and writes another path. A `.json` target or output name is
  rejected with an error that names the path.
- **Manifest** (`tests/test_ir.py` + `cache`): canonical bytes stable across
  dict ordering; cache key changes with source mtime/size.
- **Configuration** (`tests/test_config.py`): the four layers in precedence
  order, nearest-project discovery up to the repository root, XDG user paths,
  errors on an unknown key or a bad type or value, the project layer's ban on
  `editor.command`, an export that reloads to the same settings, and the two
  `--debug-config*` flags.
- **Release metadata** (`tests/test_release.py`): `pyproject.toml`,
  `tren.__version__`, the README install tag and `tren --version` agree. The
  command also reports the Python version and, in a source checkout, the
  short Git SHA as `dev-<sha>`. `--version-debug` adds interpreter, platform,
  package, required and optional dependency status, and configuration paths.
- **Clipboard** (`tests/test_clipboard.py`): provider selection for `auto`,
  `tmux` and `osc52`, the explicit-provider override, the missing-tmux
  fallback, and the tmux writer's argv, stdin and error paths.
- **Documentation** (`tests/test_docs.py`): the README links the three user
  guides, the guides do not name a package manager, the example directories
  exist, the text is ASCII, and each example imports and elaborates to the
  expected top and instance. The link and text checks are pure; the
  elaboration checks skip without the backends, like layer 2.

The pure tests are skipped-free by design, so they are the project's fastest
regression net - about 1s for the whole suite in the dev shell.

### Layer 2 - elaboration acceptance (`tests/test_elaborate.py`,
`ExampleElaborationTests`, `ResolveActionAcceptanceTests`)

Skipped unless `yosys && slang-hier && slang` on PATH (the dev shell provides
them). Builds the real IR from the *tracked demo RTL* and asserts:

- the exact scope tree (8 scopes: 6 modules, 2 generate, 1 black box;
  path-keyed `top.u_core.g[0]`, `module=None` for generate);
- resolved + default params at full fidelity (`W=32'd32`/default `8`/
  override; `OP` localparam), port types from slang (`logic [31:0]`);
- declared ranges on ports and nets, the generate block's `g[0].gr`
  included;
- deterministic: `elaborate` twice -> equal `Design`s;
- cache: warm hit round-trips the same `Design`.

The acceptance test creates a child with no module declaration. It checks that
yosys's connected pin names form a black-box scope with unknown directions.
The Pilot test checks that the unresolved scope uses the red hierarchy style.

The live-resolution acceptance tests, `ResolveActionAcceptanceTests` in
`tests/test_tui.py`, cover `f` and `F` end to end. Each test copies the
unresolved example, elaborates it with the real backends, and drives one key
through a Pilot session. The `f` test types the path into the batch input; the
`F` test uses a fixed picker. Both assert that `u_memory` starts unresolved
with unknown directions and ends resolved with `in`/`out` directions.

`TopSwitchAcceptanceTests` in the same file covers `t` end to end. It opens
the demo, switches to `core` through the real backends, asserts that `core`
becomes the design top with real `in`/`out` directions and its own tree, then
switches back to `top`. A non-root top makes the elaborator re-root the
scope subtree at the module name, so the design top and the tree agree.

The same class covers the read_slang path. It opens
`tests/sv/sv_constructs.sv` (the netlist falls back to read_slang), switches
to the non-root `sv_leaf`, and asserts that `sv_leaf` becomes the top with
nets of its own while `sv_constructs` stays listed. read_slang receives
`--top sv_leaf`; without it `--keep-hierarchy` names the module only under its
instance path, and `hierarchy -top sv_leaf` fails.

The elaboration test for the tracked `resolve-black-box` example,
`ExampleElaborationTests.test_resolve_black_box_example` in
`tests/test_docs.py`, pins the example's unresolved and resolved IR states. It
calls `add_sources` and `elaborate` directly, so it does not exercise the `f`
or `F` action.

A second tracked fixture, `tests/rtl/ranges.sv`, holds the ranges the demo cannot
carry - `[7:1]`, `[0:7]`, `[15:8]` - because the drives assert the demo's
line numbers. Its acceptance test asserts the IR *and* the leaf text the
hierarchy paints, so a range that stops reaching the label fails here.

`tests/rtl/generate.sv` covers the generate family: a named for array, a
named and an anonymous if, a selected case branch, an inactive else/default,
a nested if, a zero-width for and local nets. Its acceptance test asserts:

- active blocks become `module=None` scopes; inactive and zero-width branches
  do not;
- each leaf under a generate block keeps yosys's dotted cell path
  (`g_if.u_if`, `g_outer[0].g_inner.u_nested`);
- a generate scope focuses its block span, a leaf focuses its instantiation
  span, and the anonymous block carries slang's `genblk3` name;
- local nets stay on the enclosing module with the block prefix
  (`g_if.t`), because yosys flattens generate nets that way;
- the leaf parameter override resolves (`W=8`, default `4`);
- two instances of one parameterised module with different generate
  conditions each keep only their own active branch.

`slang-hier` lists only the leaf instances. The elaborator rebuilds the
generate block nodes from `GenerateBlock` and `GenerateBlockArray` members in
`slang --ast-json`; a change in that AST shape therefore reaches this test
first.

This layer is the thing that pins **tool-version behaviour**: if yosys/slang
change something, this test fails loudly instead of silently disturbing every
finding downstream.

### Layer 3 - headless UI drives (`test_drive.py`)

Drives the actual `TrenApp` in-process with textual's `Pilot`, both in a
fixture (no tools) and real-IR mode. Two flavours:

- `make drive` - `test_drive.py` (fixture): tree nav, pane routing, yank,
  l/h expand/collapse, ctrl+u, enter, `z` pane zoom, pageup/pagedown paging
  per pane, the status path following each `Y` format, and an app built with a
  `Config` that starts with its line-number, yank, editor and theme settings;
  fast, no tools.
- `make drive-real` - `test_drive.py --manifest tests/rtl/demo.tren.toml`:
  the *real* elaboration, source-pane focus/auto-follow, trace tree expansion
  with positional matching down to `$xor` (a branch keeps its siblings), cell
  rows stepping into their pins and the logic cone behind yosys intermediates,
  cell rows leading with the source net before the yosys cell (anonymous
  intermediates inherit the nearest named net above), the RTL view following
  the highlighted cell/pin line, the split geometry (source over the row
  tree), `L` mirroring the trace onto loads, `escape` restoring the single
  pane, the outward edge of a port, black-box stops, `X` cuts, yank format
  rendering + OSC payload, editor target, and the Signals pane with sections,
  scrolling, signal focus, trace, and yank. The same run then drives
  `tests/rtl/generate.sv`: the visible generate-if/case/nested tree rows,
  absent inactive/zero-width rows, and the source focus of each block and of
  a leaf under it. It also drives the chained `docs/examples/generate` design:
  a load from one generated lane output crosses to its 8-bit parent slice and
  names only the next lane input, not every load on the bus. The pure TUI
  tests also keep that slice through a cell pin, so expanding a sliced cone
  does not widen back to the whole pin net.

Both assert **observable app state** (labels, focus, traces, yanked strings)
rather than screenshots, so they are deterministic and CI-safe. Their blind
spot: they don't prove *rendering* - see layer 4.

The `f` and `F` live-resolution flows are also driven with Pilot in
`tests/test_tui.py`. `ResolveScopeTests` covers the typed `f` path, the `F`
picker path, the no-fzf fallback, the guard notices, and the keep/discard
prompt. `ResolveActionAcceptanceTests` repeats the two main flows with the
real backends. The `t` top switch is covered in `TopSwitchTests` and
`TopSwitchAcceptanceTests`. That file runs in `make test` (layer 1), not in
the two drives.

`DesignFileEditTests` in the same file covers `ctrl+e` for a saved design file
and for a session-only temporary draft. It drives unchanged, reload, keep,
read failure, backend failure, cleanup, and the missing-manifest message. It
also covers the in-flight rebuild guard, a malformed editor command, a second
edit that lands between the question and enter, and a relative source in a
temporary draft that resolves from the session root. It also proves that
`ctrl+e` leaves the end-of-line key to a focused Input. A reload adopts the
edited design file and does not rewrite it. The editor runner is injected, so
the test checks the bare path without a suspend. Layer 4 still covers the
shared suspend path through `e` and `E`; it does not drive `ctrl+e`.

The command palette (`ctrl+p`) has its own coverage. `CommandPaletteTests` in
`tests/test_tui.py` opens textual's palette, checks that a TREN row shows its
key, filters the list, runs a command with `enter`, closes with `escape`,
keeps ctrl+u off the tree, and refuses ctrl+p while the finder is open.
`CommandMapTests` asserts that every `TrenApp` binding is either a `COMMANDS`
row or a `COMMAND_EXCLUDED_ACTIONS` entry, and that each row's key is the key
of its action. `make drive` repeats those steps in the rendered app. Layer 4
does not drive the palette.

### Layer 4 - real terminal (`make roundtrip`, `make pane-cue`)

Two tools, both on a real ptty inside a **private** tmux server (never
touching the user's tmux). Each run uses its own socket path under the run's
temporary directory, so a stale or concurrent run cannot share the server.
Both start the session with `tmux -f /dev/null` and an explicit
`bash --noprofile --norc`. The gate therefore does not depend on
`~/.tmux.conf` or the user's interactive shell configuration, so a local zsh
setup cannot turn the gate red. `HOME` is inherited because configuration
discovery reads it, so both scripts set `TREN_SYSTEM_CONFIG`,
`TREN_USER_CONFIG` and `TREN_PROJECT_CONFIG` to a missing path inside the
run's temporary directory. A project `.tren.toml` therefore cannot change the
gate's yank format or theme.

#### `make roundtrip` (`-S <tmp>/tmux.sock`)

Pipe-panes the raw output bytes and asserts:

- the OSC 52 clipboard sequence actually leaves the process and encodes the
  expected yank path (`top.u_core`);
- `e` invokes a recorder `$EDITOR` with `+77 tests/rtl/demo.sv`, and `E` (cards
  241) with `+45 tests/rtl/demo.sv` - the module definition.

Why pipe-pane instead of `set-clipboard`/`show-buffer`: a client-less tmux
server relays OSC 52 to nothing (no attached `Ms`-capable terminal), so the
buffer stays empty; `pipe-pane` captures what a terminal really receives.

#### `make pane-cue` (`-S <tmp>/tmux.sock`)

`capture-pane -e` after each of `1`/`2`/`3`, decoding the SGR stream to the
background colour in effect at a column inside each pane. Asserts exactly one
pane at `PANE_BG_ACTIVE` and the other two idle, **on rows carrying tree
nodes** - the two bugs it pins both hid on precisely those rows while
`widget.styles.background` read correct:

- textual 8.2 `Tree` caches rendered line *strips* keyed on
  (line, cursor, hover, width, updates, pseudo-classes); the background is not
  in the key, so a cue change repainted only the blank region below the nodes;
- `can_focus = False` does not blur an already-focused widget, and a real
  terminal has auto-focused the Tree before `on_mount` runs - a focused Tree
  picks up `Tree:focus { background-tint: $foreground 5% }` and reads as
  highlighted even when idle.

It also asserts the top status line renders the selection's full
path in the current yank format on row 0 of a real terminal - the drives
assert the *value*, this asserts the terminal actually paints it. `Y` must
repaint that row in the vivado, yosys and vcd forms. A `y` press must paint
`[yanked]` there, and the marker must disappear after the flash window. The
default `auto` provider must choose tmux inside the private tmux server, so
the server's paste buffer must hold the yanked path. The source pane capture
also asserts that a comment row and a code row paint different foregrounds
on both the active and the idle pane background.

This layer is what caught the render-only bugs (tree root never expanded;
tree auto-focus swallowing Enter; the stale/tinted pane cue above) that layers
1-3 could not.

### Layer 5 - scale / cache profile (`make profile`)

A synthetic 1100-scope IR answers the two scale questions:

- **Lazy materialisation** - how many tree nodes exist at mount. Lazy: 100
  (9%); eager: 1100 (100%). The "does not materialize the graph" acceptance.
- **Cache** - cold elaboration invokes 3 tool subprocesses; warm invokes 0.

These numbers are recorded in the script's docstring rather than asserted (a
profile, not a test), so machine differences don't turn into false failures.

### Layer 6 - importers on real artefacts

Importers are the interface to the *outside* (Vivado, HLS, vendor
filelists), so their verification runs against real exported RTL rather than
hand-made fixtures:

- `make test-import-rtl` imports `tests/rtl/demo.sv` to
  `.cache/tests-rtl.tren.toml`;
- `make hls-import`/`hls-elaborate BLOCK=...` read the committed
  `tests/hls_examples/hls/<block>/rtl_output` sets - `test_adder_2p`,
  `test_axis_interfaces`, and `fft_wrapper` (140 scopes / ~50k bit-links /
  1763 boundaries) elaborate end-to-end with no Xilinx install;
- the Vivado import was validated against the reference Vitis HLS 2025.2
  workspace (`project.xpr` -> 50-source design file, `.vh` include-files
  excluded, `ipshared` duplicates collapsed), and against a normal Vivado
  workspace (`<name>.xpr` -> `<name>.srcs` FileSet paths resolved).

These reference workspaces live outside CI, so layer 6 is a manual gate
documented in the Makefile; the HLS workload is also what surfaced the yosys
constant/x-bit quirk now pinned by unit tests.

## 2. What each layer cannot catch

| Layer | Cannot catch | Guarded by |
|---|---|---|
| 1 | tool-version drift; global refactors; real rendering | layers 2-4; search |
| 2 | TUI navigation, rendering and autofocus; **state written by an older tren** - every cache test builds its cache in a fresh `TemporaryDirectory`, so a blob from *previous code* was unreachable by construction | `ir.schema_id()` makes the IR shape part of the key; `SchemaInvalidationTests` writes blobs from "another schema" on purpose |
| 3 | *rendered* terminal output; OSC semantics; autofocus/Enter routing to the real widget tree | SVG export is post-hoc; layer 4 exists for this |
| 4 | scale; determinism across re-runs | layers 2, 5 |
| 5 | correctness (numbers only) | layers 1-4 |

Worth saying twice: **layer 3 passes while layer 4 fails** in this project
(twice, so far). Pilot asserts on `_visible()` which reads tree state
directly, not on what the terminal draws. Any change to tree state /
expansion visibility / key routing should run `make roundtrip` - the drive
tests are necessary but *not sufficient*.

## What the strategy has actually caught

A sample of real failures the layers fired on, as evidence they are not
ceremony:

- **layer 4**: the tree root was never expanded - a real terminal rendered a
  bare `design` line while every drive passed; the same layer caught the
  Tree auto-focus swallowing Enter, and the active-pane cue leaving the tree
  column lit (stale `Tree` line cache + a `Tree:focus` background-tint that
  headless Pilot cannot even produce, since it never focuses the Tree).
- **layer 2**: slang 11 erroring on a single `.f`-style construct it
  rejects, and (as a negative result) not exposing parameter defaults, which
  drove the source-text `_decl_default` extraction.
- **no layer at all**: the slang overlay reached the IR and was asserted at
  layers 2 and 3, while the repo's own `.cache/tren` still answered every port
  with `type=None` - a blob written before `Port.type` existed, kept alive by
  a key that knew the inputs but not the IR. Found by reading the cache on
  disk, not by a gate. Every layer tested the *code*; nothing tested what was
  already on the machine.
- **layer 1**: the yosys constant/`x`-bit token that only a real 140-scope
  HLS workload could produce.
- **layer 6**: HLS-generated `.v` include-files (`.vh`) and `ipshared`
  duplicates are import hazards - now excluded/collapsed by design.

## 3. Making changes - the checklist

| Change | To do | Gate |
|---|---|---|
| pure logic / IR | unit test | `make test` |
| a new IR field | nothing to remember - `ir.schema_id()` invalidates caches from its layout. Changing what an *existing* field means is the exception: bump `ir.SCHEMA_VERSION` | `make test` |
| binding / navigation / pane | update Pilot drives, user guide, AGENTS gotchas; a key map change also runs `make guide` so the README table and the `?` cheatsheet (one list in `tren/keys.py`) cannot drift | `make check` + `make roundtrip` (tree/OSC) |
| trace split (`d` / `L`) | extend the Pilot drive with the split geometry, the boundary descent, the mirrored loads and the single-pane restore; refresh `out/shot*.svg` | `make check` + `make roundtrip` |
| top switch (`t`) | keep the declared-module order roots-first, re-check the non-root re-root with the real backends, and re-check the read_slang `--top` path on `tests/sv/sv_constructs.sv` | `make check` |
| pane styling / anything the Tree renders | assert the style in the drives **and** capture a real terminal | `make check` + `make pane-cue` |
| elaborator / CLI / importers | extend acceptance, re-run on demo + an HLS block | `make check` + `make hls-elaborate BLOCK=...` |
| a new `slang_flags` / `yosys_flags` in the design file | update argv-construction tests, re-run on the zybo reference design | `make check` + elaborate the zybo design file under `.#tren-yosys-src` |
| a design file field | it is part of `Manifest.canonical_bytes()`, so the cache invalidates itself; add the round-trip and rejection tests, and update the design file table in `docs/command_reference.md` | `make check` |
| the netlist frontend (`run_yosys`, `module_key`) | elaborate `tests/rtl/demo.tren.toml` (must stay on `read_verilog`) and `tests/sv/sv_constructs.tren.toml` (must fall back to `read_slang`); both must give the same scope tree shape | `make check` |
| inferred black boxes (`stubs.py`) | elaborate `tests/sv/missing_rtl.tren.toml`: the design opens, the boxes are `unresolved`, their port directions are `unknown`, and a design that needs no stub writes none | `make check` |
| backend flag / format claim | **verify against the tool first** (AGENTS section 4) | run tool, then encode as test |
| flake / tool versions | re-verify everything | full `make check` + update cache/version notes |

Every such change must also touch `README.md` (section User guide) in the same
commit - that is the user-facing contract for keys/CLI.
